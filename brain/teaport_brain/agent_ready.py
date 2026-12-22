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
#   * the room without wake words is not greeted, and not answered, until then
#     (RoomHold, #559): its session opens, and its STT hears the room, but every final is
#     dropped inside the STT as an asleep wake gate drops it -- counted, and said once in
#     the log, never quoted -- and the greeting comes once the box is ready;
#   * GET /ready (gateway_server) answers 503 until then, 200 after: the OLED face keeps
#     the boot logo up until it does (the avatar's --ready checks).
#
# And the box is not ready to talk while its boot logo shows (display.boot_logo_up): the
# logo tells the room the box is not ready yet, so nothing the box says by itself plays
# over it, and nothing said in the room is acted on. The face stops the logo about a
# second after /ready answers 200, so is_ready() -- what the wake words, the RoomHold and
# a new room session ask -- is OpenClaw up AND the logo gone; /ready itself (face_due)
# asks only the first, or the face would wait on the brain while the brain waits on the
# face. Once seen gone, the logo is not looked for again: it shows only at a boot.
#
# One thing speaks before it, and shows the face when it does (show_face): a new box's
# first-boot setup (first_boot.run), which needs no OpenClaw -- it gets the box online --
# and is for an owner who may be waiting on an offline box. Held for the latch it could
# wait out the whole BOOT_WAIT_S in silence; so it goes ahead, and the face leaves the
# boot logo as it starts, so the box never talks while it looks like it is booting. The
# latch itself stays shut: only the setup's own session hears the room (it opens its
# RoomHold, or wakes its wake gate); wake words and every other greeting still wait. And
# the setup waits for the logo to end (until_boot_logo_down) after show_face and before
# its welcome or its hold opens: the logo is stopped because /ready says 200, so a wait
# before show_face would wait for ever.
#
# Ready means both of what a conversation needs answered:
#
#   * the teaport plugin's voice context (host_context.VOICE_CONTEXT_PATH: 503 while the
#     gateway starts), within host_context.WAKE_TIMEOUT_S -- the one ask the wake's
#     refresh_host makes, so an answer here is one the wake's ask gets too. Two answers
#     say the gateway is up but no agent this box can use answers: 503 agent_unresolved
#     (several agents, none the default) and 400 agent_unknown (OPENCLAW_AGENT_ID names
#     none). Waiting fixes neither, so they count as up, and AGENT_PROBLEMS names it
#     (agent_problem, a warning, /ready's status). agent_unresolved first switches the
#     box to openclaw_client.FALLBACK_AGENT and asks again;
#   * the memory tool (POST /tools/invoke memory_search, within the search tool's own
#     MEMORY_SEARCH_TIMEOUT: the first search after a boot is the cold one): an HTTP
#     error while the agent database is still being opened, which outlasts the
#     gateway's own "ready" by seconds. Any 200 counts, an unavailable result included,
#     and so does a 404 or 403 (no memory tool for this agent, or one a policy blocks):
#     memory set up wrong, or not at all, which waiting would not fix. The probe asks
#     with a score no result reaches (PROBE_MIN_SCORE), so it finds nothing and leaves
#     no recall for OpenClaw's dreaming to count (it records only what a search found).
#
# Once per process, and only at the start: a gateway restarted later (a key change, a
# config edit) does not deafen the box; the session then built is the one host_context's
# retries are for. A gateway that never answers is waited for BOOT_WAIT_S, then the box
# is ready without it, and a warning says so; a probe that fails in any way is a "not
# yet", so nothing but that limit ends the wait. No gateway configured
# (TEAPORT_AGENT=none): ready at once.
#
import asyncio
import time
import urllib.error
import urllib.parse
import urllib.request

from loguru import logger

from teaport_brain import agent_backend, display, host_context

# How long the start waits for the gateway: the face's own limit on its boot logo
# (the avatar's --boot-logo-max, 300 s), so the two give up together.
BOOT_WAIT_S = 300.0
# Between two asks.
POLL_S = 1.0
# What the memory probe searches for, and a score above any result's (scores are 0-1).
PROBE_QUERY = "teaport startup check"
PROBE_MIN_SCORE = 2.0
# The memory tool's answers that mean "set up wrong or not at all": not worth waiting for.
MEMORY_NOT_THERE = frozenset({403, 404})
# The voice context's answers that mean "up, but no agent this box can use": the reason
# each is reported as.
AGENT_PROBLEMS = {(503, "agent_unresolved"): "unresolved", (400, "agent_unknown"): "unknown"}
# What the last probe found wrong with the agent (an AGENT_PROBLEMS value), or None.
agent_problem: str | None = None
# Between two looks at the boot logo, while something waits for it to end.
LOGO_POLL_S = 0.5


def _voice_context_sync(token: str) -> bool:
    """Whether the gateway is up as far as the voice context says: its answer, or one of
    AGENT_PROBLEMS (recorded in agent_problem). agent_unresolved switches to the
    fallback agent and asks once more first."""
    global agent_problem
    from teaport_brain import openclaw_client as oc
    while True:
        query = {"front_end": "room"}
        if (aid := oc.agent_id()):
            query["agent"] = aid
        url = (f"{oc.GATEWAY_URL}{host_context.VOICE_CONTEXT_PATH}?"
               + urllib.parse.urlencode(query))
        status, body, _ = host_context._get_sync(url, token, host_context.WAKE_TIMEOUT_S)
        if status == 200 and isinstance(body, dict):
            agent_problem = None
            return True
        reason = body.get("error") if isinstance(body, dict) else None
        if ((status, reason) == (503, "agent_unresolved") and aid is None
                and (oc.fall_back_to_main("the start's wait") or oc.agent_id())):
            continue   # this ask's switch, or one another caller made meanwhile
        agent_problem = AGENT_PROBLEMS.get((status, reason))
        return agent_problem is not None


def _memory_sync(token: str) -> bool:
    from teaport_brain import openclaw_client as oc
    try:
        oc._invoke_sync("memory_search", {"query": PROBE_QUERY, "maxResults": 1,
                                          "minScore": PROBE_MIN_SCORE},
                        token, oc.MEMORY_SEARCH_TIMEOUT)
    except urllib.error.HTTPError as e:
        return e.code in MEMORY_NOT_THERE
    return True   # any 200


def _probe_sync() -> bool:
    from teaport_brain import openclaw_client as oc
    try:
        token = oc._token()
        return bool(token) and _voice_context_sync(token) and _memory_sync(token)
    except Exception:  # noqa: BLE001 — refused, timed out, cut short, not JSON: not yet
        return False


async def probe() -> bool:
    """Whether the gateway answers both the voice context and the memory tool."""
    from teaport_brain import openclaw_client as oc
    loop = asyncio.get_running_loop()
    try:
        return await asyncio.wait_for(
            loop.run_in_executor(None, _probe_sync),
            host_context.WAKE_TIMEOUT_S + oc.MEMORY_SEARCH_TIMEOUT + 1.0)
    except Exception:  # noqa: BLE001 — the executor's wait ran out: not yet
        return False


def seconds_since_boot() -> float:
    """Seconds since the box booted (CLOCK_BOOTTIME: suspend included), or the monotonic
    clock where there is none (on Linux it counts from boot too, suspend aside)."""
    boottime = getattr(time, "CLOCK_BOOTTIME", None)
    return time.clock_gettime(boottime) if boottime is not None else time.monotonic()


class AgentReady:
    """The start's wait for the gateway (see the module note). `ready` goes True once,
    and stays."""

    def __init__(self, *, has_agent: bool | None = None, probe=probe,
                 wait_s: float = BOOT_WAIT_S, poll_s: float = POLL_S,
                 clock=time.monotonic, sleep=asyncio.sleep, since_boot=None,
                 logo_up=None):
        self._has_agent = agent_backend.HAS_AGENT if has_agent is None else has_agent
        self.ready = not self._has_agent
        self.gave_up = False
        self._probe, self._wait_s, self._poll_s = probe, wait_s, poll_s
        self._clock, self._sleep = clock, sleep
        self._ignored = 0   # wakes not heard while waiting
        # Seconds since the box booted, for the boot bound (in_boot_window).
        self._since_boot = since_boot or seconds_since_boot
        # Why the face is shown before the box is ready (show_face), or None.
        self.face_for: str | None = None
        # Whether the boot logo shows (display.boot_logo_up), and what is_ready() has
        # seen of it: it showed after OpenClaw came up, and it has gone (for good).
        self._logo_up = logo_up  # None: display.boot_logo_up, looked up when asked
        self._logo_seen = self._logo_gone = False

    def is_ready(self) -> bool:
        """Ready to talk: OpenClaw up (or waited for long enough), and the boot logo gone
        (the module note). Asked often (each wake word, each poll of a RoomHold): no look
        at the logo before OpenClaw is up, and none once it has been seen gone."""
        if not self.ready:
            return False
        if self._logo_gone:
            return True
        if (self._logo_up or display.boot_logo_up)():
            if not self._logo_seen:
                self._logo_seen = True
                logger.info("OpenClaw is up, but the start-up logo is still showing — "
                            "not talking yet")
            return False
        self._logo_gone = True
        if self._logo_seen:
            logger.info("the start-up logo has ended — the box is ready to talk")
        return True

    def ignored_wake(self) -> None:
        """A wake word said while the gateway was still starting: counted, and said once
        in the log (the phrase is the operator's setting, not the room's words)."""
        self._ignored += 1
        if self._ignored == 1:
            logger.info("wake word heard while the box is still starting — not woken yet")

    def in_boot_window(self) -> bool:
        """Still within BOOT_WAIT_S of the box's boot (not the brain's start: a brain
        restarted by itself later meets an engine that should be up): the time the box's
        own parts (OpenClaw, the speech engine) may take to come up."""
        return self._since_boot() < self._wait_s

    def show_face(self, why: str) -> None:
        """The box is about to speak before it is ready (`why`: the first-boot setup):
        /ready answers 200 from now on, so the face leaves the boot logo as it does.
        Nothing else opens: wakes and the room's greeting still wait."""
        if self.ready or self.face_for is not None:
            return
        self.face_for = why
        logger.info(f"{why} speaks before OpenClaw is up — showing the face now")

    def face_due(self) -> bool:
        """Whether the face should be up (/ready's 200): ready, or speaking already."""
        return self.ready or self.face_for is not None

    async def run(self) -> None:
        if self.ready:
            return
        start = self._clock()
        while True:
            try:
                up = await self._probe()
            except Exception as e:  # noqa: BLE001 — a probe that fails is a "not yet"
                logger.debug(f"OpenClaw start wait: the probe failed ({e!r})")
                up = False
            if up:
                logger.info(f"OpenClaw is up after {self._clock() - start:.1f}s — "
                            "the box is ready to talk once any start-up logo is gone"
                            + (f" ({self._ignored} wake(s) before it not heard)"
                               if self._ignored else ""))
                if agent_problem:
                    logger.warning(f"OpenClaw is up, but no agent this box can use answers "
                                   f"(agent {agent_problem}) — the box talks without its "
                                   "voice context (persona file); set OPENCLAW_AGENT_ID to "
                                   "one of OpenClaw's agents")
                break
            if self._clock() - start >= self._wait_s:
                self.gave_up = True
                logger.warning(f"OpenClaw did not answer within {self._wait_s:g}s of the "
                               "start — the box talks without it (persona file, no memory)")
                break
            await self._sleep(self._poll_s)
        self.ready = True

    def status(self) -> dict:
        out = {"ready": self.ready, "gave_up": self.gave_up}
        if self.ready and agent_problem:
            out["agent"] = agent_problem
        if not self.ready and self.face_for is not None:
            out["face"] = self.face_for
        return out


class RoomHold:
    """A room session without wake words while the box is not ready to talk (the module
    note, #559). Its STT asks it before every push, as it asks a wake gate (stt.py's
    wake_gate: `asleep`, `phrases`, `final`): while it holds, every final is a wordless
    close and no interim goes anywhere, so nothing the room says reaches the model, the
    agent, a caption or the ledger. open() ends it: the latch opened (the session greets
    then), or a first-boot setup took the session (its welcome is the greeting)."""

    # No phrase wakes it: only open() does.
    phrases: list = []

    def __init__(self, ready: AgentReady | None = None, poll_s: float = 0.25,
                 sleep=asyncio.sleep):
        self._ready = ready
        self._poll_s, self._sleep = poll_s, sleep
        self.opened_for: str | None = None
        self.dropped = 0   # finals with words, not answered while it held
        # Asks for OpenClaw's voice context again, for a session built without it
        # (build_agent_session's refresh_host); None: nothing to ask.
        self.refresh = None

    def ready(self) -> AgentReady:
        return self._ready if self._ready is not None else READY

    @property
    def asleep(self) -> bool:
        return self.opened_for is None

    async def final(self, text: str, push) -> str | None:
        """The text to push, or None (a wordless close) while it holds -- counted, and
        said once in the log, never the words."""
        if not self.asleep:
            return text
        self.dropped += 1
        if self.dropped == 1:
            logger.info("the room spoke while the box is still starting — not answered yet")
        return None

    def open(self, why: str) -> None:
        if self.opened_for is not None:
            return
        self.opened_for = why
        logger.info(f"room: listening ({why})"
                    + (f" — {self.dropped} thing(s) said before it not answered"
                       if self.dropped else ""))

    async def refresh_context(self) -> None:
        """Ask for OpenClaw's voice context again, once (a session built without it:
        build_agent_session's refresh_host), bounded by its own short timeout; a failure
        keeps the persona."""
        refresh, self.refresh = self.refresh, None
        if refresh is not None:
            try:
                await refresh()
            except Exception as e:  # noqa: BLE001 — the session must go on
                logger.warning(f"room: the voice context could not be asked again ({e!r})")

    async def reopen(self, why: str) -> bool:
        """The box is ready: the voice context asked for again, then open -- before the
        greeting. False when something else opened it meanwhile (a first-boot setup took
        the session while the context was asked for: its welcome is the greeting)."""
        await self.refresh_context()
        if not self.asleep:
            return False
        self.open(why)
        return True

    async def until_ready(self, ended=lambda: False) -> bool:
        """Until the box is ready (True) or not, because something else opened the hold
        meanwhile (a first-boot setup took the session) or the session `ended()`
        (False)."""
        while self.asleep and not ended() and not self.ready().is_ready():
            await self._sleep(self._poll_s)
        return self.asleep and not ended()

    async def until_box_ready(self, ended=lambda: False) -> bool:
        """Until the box is ready (True), whatever opened the hold, or the session
        `ended()` (False)."""
        while not ended() and not self.ready().is_ready():
            await self._sleep(self._poll_s)
        return not ended()


# How often a room session waiting out the boot tells its pipeline it is still in use
# (gateway_server._keep_alive): well inside pipecat's idle timeout (300 s), which counts
# only speech.
KEEP_ALIVE_S = 30.0


async def until_boot_logo_down(why: str, ended=lambda: False, logo_up=None,
                               poll_s: float = LOGO_POLL_S, sleep=asyncio.sleep) -> bool:
    """Before `why` speaks in the room on its own while the box is not ready (the
    first-boot setup, after show_face): wait while the boot logo shows
    (display.boot_logo_up). True once it is gone (at once when it is not there), False
    when `ended()` meanwhile. Said once in the log when it waits, once when it goes on. A
    sleep between looks, so the event loop runs on and a cancel ends it; no limit of its
    own: the player exits at its own limit (up to 15 minutes)."""
    up = logo_up or display.boot_logo_up
    if not up():
        return not ended()
    logger.info(f"{why}: the start-up logo is showing — saying nothing until it ends")
    while up():
        if ended():
            logger.info(f"{why}: the session ended while the start-up logo showed")
            return False
        await sleep(poll_s)
    logger.info(f"{why}: the start-up logo has ended — going on")
    return not ended()


# The one wait: this process is the box's one brain.
READY = AgentReady()
