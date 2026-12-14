#
# teaport — pending-call registry (the brain half of the calls the client runs).
#
# The consult tool, openclaw_agent_consult (tools.py), sends its call as a tool_call over /talk
# with a call_id and parks a future here; the teaport plugin's submitToolResult
# forwards the relay's result back as a {"type":"tool_result"} message, which
# the serializer resolves through this module. Single event loop, no locking.
# openclaw_agent_control (its result comes back the same way, from the Talk client) and
# the client tools (set_volume, ...: the local bridge answers) park theirs here too
# (tools._ask_client). Every call has its own id, and its own prefix by kind
# (CALL_ID_PREFIX, tools.CONTROL_CALL_PREFIX, tools.CLIENT_CALL_PREFIX), so a result only
# ever resolves the call it answers: a control's result is never read as a consult's.
#
# Results follow the relay's speakable-result convention: a string, or a dict
# carrying one of text / result / output / error. Working notices arrive with
# will_continue=True and must NOT resolve the future.
#
import asyncio
import re

from loguru import logger

_pending: dict = {}

# Every consult call_id starts with this (tools._openclaw_agent_consult mints them). A
# tool_result for an id not of ours is dropped without a log line: a brain before the
# echo was removed sent a tool_call for each of its OWN tools (pipecat's "fc_..." ids),
# and the Talk client answered each with an error result. Only one of our ids that
# matches nothing (a result landing after its waiter gave up) is worth a line. All of
# ours start with _OURS.
CALL_ID_PREFIX = "teaport-consult-"
_OURS = "teaport-"

# What the Control UI's consult runner submits when the run ended with no text
# (ui/src/pages/chat/talk/shared.ts, OpenClaw 2026.9.7) and when its own 120 s wait
# ran out. The first is an empty result dressed as an answer -- spoken as one, the
# caller heard "OpenClaw finished with no text" as the reply (#80).
_NO_TEXT_RESULTS = frozenset({"OpenClaw finished with no text."})
# Matched loosely, not as that one string: the runner's own wait is not the only
# timeout it reports. A run that times out inside the agent comes back as the agent's
# own message ("preflight setup timed out", "agent runtime timeout" -- the cases in
# OpenClaw's realtime-talk-consult tests), and the iOS client says "OpenClaw realtime
# tool call timed out". All of them mean time ran out, not that the request broke.
_TIMEOUT_ERROR = re.compile(r"timed out|timeout", re.IGNORECASE)
# The errors of a consult whose run could not start because the session it runs in
# changed while the run was being admitted (#234, #540): OpenClaw's relay stores every
# Talk final in that session, and a final stored in the start's window fails the run with
# "Persisted user turn changed before replay admission", or with one of the transcript
# read fence's errors that say the transcript moved under the read (OpenClaw 2026.10.5,
# SessionTranscriptReadFenceError). Nothing about the request itself, so its start is
# worth one retry (tools._consult_and_land). The fence's other errors -- the transcript
# unavailable, another session key or store, its source deleted -- are not a race, and
# are not retried.
_START_RACE_ERROR = re.compile(
    r"Persisted user turn changed before replay admission"
    r"|Session transcript changed during (?:context|lifecycle) read"
    r"|Transcript read cursor has crossed the current-turn admission fence")


def create(call_id: str) -> asyncio.Future:
    fut = asyncio.get_running_loop().create_future()
    _pending[call_id] = fut
    return fut


def cancel(call_id: str) -> None:
    fut = _pending.pop(call_id, None)
    if fut is not None and not fut.done():
        fut.cancel()


def resolve(call_id: str, result, will_continue: bool = False) -> bool:
    """Route a tool_result message. Returns True if it matched a pending consult."""
    fut = _pending.get(call_id)
    if fut is None:
        if call_id.startswith(_OURS):
            logger.debug(f"consult_bridge: tool_result for unknown call_id {call_id!r}")
        return False
    if will_continue:
        # Interim "working" notice — the relay's agent run is underway. Mark the
        # future so the tool's ack-phase timeout knows the native path is alive.
        fut.working = True
        logger.debug(f"consult_bridge: working notice for {call_id}")
        return True
    _pending.pop(call_id, None)
    if not fut.done():
        fut.set_result(result)
    return True


def extract_text(result) -> str:
    """Speakable text from a relay consult result (string or keyed dict)."""
    if isinstance(result, str):
        return result.strip()
    if isinstance(result, dict):
        for key in ("text", "result", "output", "error"):
            v = result.get(key)
            if isinstance(v, str) and v.strip():
                return v.strip()
    return ""


def classify(result) -> tuple[str | None, str | None, str]:
    """(text, failure, detail) for a relay consult result: the speakable answer, or
    None with why -- "error", "timeout" (the runner's own wait ran out), "empty"
    (no answer, including the runner's no-text placeholder), or "cancelled". Same
    vocabulary as openclaw_client.ConsultOutcome, plus "cancelled", which only the relay
    reports.

    "cancelled" is OpenClaw stopping the run (buildRealtimeVoiceAgentCancelProviderResult,
    {"status": "cancelled", "message": ...}): the relay's spoken run control heard the
    user call it off ("cancel that", "never mind") and submits it as the final result of
    every open consult (relay/forced-consults.ts, 2026.9.7); an aborted run reports it
    too. It carries no text/result/output/error, so it used to read as "empty" and the
    caller was later told the request "came back empty". Nothing is owed for it
    (owed.Owed.land), and the relay speaks the cancellation itself (TeaportBridge.
    sendUserMessage, plugin/provider.js)."""
    if isinstance(result, dict) and result.get("status") == "cancelled":
        message = result.get("message")
        return None, "cancelled", (message.strip() if isinstance(message, str)
                                   and message.strip() else "cancelled")
    if isinstance(result, dict) and result.get("error") \
            and not any(result.get(k) for k in ("text", "result", "output")):
        err = str(result["error"]).strip()
        return None, ("timeout" if _TIMEOUT_ERROR.search(err) else "error"), err
    text = extract_text(result)
    if not text or text in _NO_TEXT_RESULTS:
        return None, "empty", text or "no text in the result"
    return text, None, ""


def start_raced(failure: str | None, detail: str) -> bool:
    """Whether a consult outcome (classify's failure and detail) is one whose run failed to
    start because its session changed during admission (_START_RACE_ERROR): an "error"
    with one of those messages, and nothing else."""
    return failure == "error" and bool(_START_RACE_ERROR.search(detail or ""))
