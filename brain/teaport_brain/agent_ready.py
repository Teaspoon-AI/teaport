#
# agent_ready.py — whether OpenClaw has come up since the brain started.
#
# After a boot the brain and the room's mic are up in seconds, the OpenClaw gateway tens
# of seconds later (about 40 s on the Orin Nano: its plugins, then its agent database).
# A wake in between got a conversation with no OpenClaw: the persona file in place of
# its voice context (the wake's refresh_host asks once, for a second), and a memory that
# refused every search. So the box is not ready to talk until the gateway is:
#
#   * the room's wake words are not heard until then (wake_gate.WakeGate, `ready`): the
#     bridge's session stays asleep, and the wake that comes after it gets OpenClaw's
#     voice context;
#   * GET /ready (gateway_server) answers 503 until then, 200 after: the OLED face keeps
#     the boot logo up until it does (the avatar's --ready checks).
#
# Ready means both of what a conversation needs answered: the teaport plugin's voice
# context (host_context.VOICE_CONTEXT_PATH: 503 while the gateway starts) and the memory
# tool (POST /tools/invoke memory_search: an HTTP error while the agent database is still
# being opened, which outlasts the gateway's own "ready" by seconds). Any 200 from the
# memory tool counts, an unavailable result included: that is a memory that is set up
# wrong, which waiting would not fix, and the search tool says so in the conversation.
#
# Once per process, and only at the start: a gateway restarted later (a key change, a
# config edit) does not deafen the box; the session then built is the one host_context's
# retries are for. A gateway that never answers is waited for BOOT_WAIT_S, then the box
# is ready without it, and a warning says so. No gateway
# configured (TEAPORT_AGENT=none): ready at once.
#
import asyncio
import json
import time
import urllib.error
import urllib.parse
import urllib.request

from loguru import logger

from teaport_brain import agent_backend, host_context

# How long the start waits for the gateway: the face's own limit on its boot logo
# (the avatar's --boot-logo-max, 300 s), so the two give up together.
BOOT_WAIT_S = 300.0
# Between two asks; each ask is a loopback request or two, bounded by ASK_TIMEOUT_S.
POLL_S = 1.0
ASK_TIMEOUT_S = 2.0
# What the memory probe searches for: it only has to run.
PROBE_QUERY = "teaport startup check"


def _voice_context_sync(timeout: float) -> bool:
    from teaport_brain import openclaw_client as oc
    token = oc._token()
    if not token:
        return False
    query = {"front_end": "room"}
    if oc.AGENT_ID:
        query["agent"] = oc.AGENT_ID
    url = f"{oc.GATEWAY_URL}{host_context.VOICE_CONTEXT_PATH}?" + urllib.parse.urlencode(query)
    status, body, _ = host_context._get_sync(url, token, timeout)
    return status == 200 and isinstance(body, dict)


def _memory_sync(timeout: float) -> bool:
    from teaport_brain import openclaw_client as oc
    token = oc._token()
    if not token:
        return False
    oc._invoke_sync("memory_search", {"query": PROBE_QUERY}, token, timeout)
    return True   # any 200 (an HTTP error raises)


def _probe_sync(timeout: float) -> bool:
    try:
        return _voice_context_sync(timeout) and _memory_sync(timeout)
    except (OSError, ValueError, urllib.error.URLError, json.JSONDecodeError):
        return False   # refused, an HTTP error, a timeout, a body that is not JSON


async def probe(timeout: float = ASK_TIMEOUT_S) -> bool:
    """Whether the gateway answers both the voice context and the memory tool."""
    loop = asyncio.get_running_loop()
    try:
        return await asyncio.wait_for(
            loop.run_in_executor(None, _probe_sync, timeout), 2 * timeout + 0.5)
    except asyncio.TimeoutError:
        return False


class AgentReady:
    """The start's wait for the gateway (see the module note). `ready` goes True once,
    and stays."""

    def __init__(self, *, has_agent: bool | None = None, probe=probe,
                 wait_s: float = BOOT_WAIT_S, poll_s: float = POLL_S,
                 clock=time.monotonic, sleep=asyncio.sleep):
        self._has_agent = agent_backend.HAS_AGENT if has_agent is None else has_agent
        self.ready = not self._has_agent
        self.gave_up = False
        self._probe, self._wait_s, self._poll_s = probe, wait_s, poll_s
        self._clock, self._sleep = clock, sleep
        self._ignored = 0   # wakes not heard while waiting

    def is_ready(self) -> bool:
        return self.ready

    def ignored_wake(self) -> None:
        """A wake word said while the gateway was still starting: counted, and said once
        in the log (the phrase is the operator's setting, not the room's words)."""
        self._ignored += 1
        if self._ignored == 1:
            logger.info("wake word heard while OpenClaw is still starting — not woken yet")

    async def run(self) -> None:
        if self.ready:
            return
        start = self._clock()
        while True:
            if await self._probe():
                logger.info(f"OpenClaw is up after {self._clock() - start:.1f}s — "
                            "the box is ready to talk"
                            + (f" ({self._ignored} wake(s) before it not heard)"
                               if self._ignored else ""))
                break
            if self._clock() - start >= self._wait_s:
                self.gave_up = True
                logger.warning(f"OpenClaw did not answer within {self._wait_s:g}s of the "
                               "start — the box talks without it (persona file, no memory)")
                break
            await self._sleep(self._poll_s)
        self.ready = True

    def status(self) -> dict:
        return {"ready": self.ready, "gave_up": self.gave_up}


# The one wait: this process is the box's one brain.
READY = AgentReady()
