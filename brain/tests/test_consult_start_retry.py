#
# Unit test: a Talk consult whose run failed to start because its session changed while
# the run was being admitted is started again, once (#540).
#
# OpenClaw's relay stores every Talk final in the session the consult runs in, and the
# consult's run starts only if that session stays unchanged until it is admitted. A final
# stored in that window fails the consult with "Persisted user turn changed before replay
# admission", or the read fence's SessionTranscriptReadFenceError. The plugin holds the
# finals back during a start, up to a bound (plugin/provider.js, CONSULT_START_HOLD_MS);
# for a start longer than that, the brain retries: only on those errors, once, never after
# an OpenClaw cancel, and the outcome is told once.
#
# Run: python test_consult_start_retry.py   (or via the suite)
#
import asyncio
import os
import sys

os.environ.setdefault("TEAPORT_URL", "ws://127.0.0.1:9/v1/realtime")
os.environ.setdefault("LLM_BASE_URL", "http://127.0.0.1:9/v1")
os.environ.setdefault("LLM_API_KEY", "not-a-real-key")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from pinned_pipecat import require_pinned  # noqa: E402

require_pinned()

from pipecat.processors.aggregators.llm_context import LLMContext  # noqa: E402

from teaport_brain import consult_bridge, tools  # noqa: E402
from teaport_brain import openclaw_client as oc  # noqa: E402
from teaport_brain.owed import Owed  # noqa: E402

RACED = "Persisted user turn changed before replay admission"
FENCE = "SessionTranscriptReadFenceError: Session transcript changed during context read"
QUESTION = "When is high tide in Brest tomorrow?"


class _Relay:
    """The LLM the consult tool pushes through, with the plugin and relay behind it: each
    consult call is acked at once (the relay's working notice) and then answered with the
    next scripted result, a moment later. `before_result(n)` runs just before the n-th
    result goes back (0-based)."""

    def __init__(self, *results, before_result=None):
        self.results = list(results)
        self.before_result = before_result
        self.sent = []
        self.tasks = []
        self.answered = 0

    def create_task(self, coro, *a, **k):
        task = asyncio.get_running_loop().create_task(coro)
        self.tasks.append(task)
        return task

    async def push_frame(self, frame, *a, **k):
        msg = getattr(frame, "message", None)
        if not isinstance(msg, dict):
            return
        self.sent.append(msg)
        if msg.get("type") == "tool_call" and msg.get("name") == "openclaw_agent_consult":
            loop = asyncio.get_running_loop()
            loop.call_soon(consult_bridge.resolve, msg["call_id"], {"status": "working"}, True)
            if self.results:
                loop.call_later(0.01, self._answer, msg["call_id"], self.results.pop(0))

    def _answer(self, call_id, result):
        if self.before_result is not None:
            self.before_result(self.answered)
        self.answered += 1
        consult_bridge.resolve(call_id, result)

    def calls(self):
        return [m for m in self.sent if m.get("type") == "tool_call"]

    def working(self):
        return [m for m in self.sent if m.get("type") == "working"]


class _Params:
    def __init__(self, llm):
        self.llm, self.arguments, self.tool_call_id = llm, {"question": QUESTION}, "tc-1"
        self.results = []

    async def result_callback(self, result, properties=None):
        self.results.append(result)


async def _consult(llm, *, relay=True, owed=None, agent=None):
    """One consult through the session's bound handler: (owed book, the outcomes it landed)."""
    owed = owed or Owed(LLMContext([]))
    landed = []
    real_land = owed.land

    def land(request, text, key, *, failure=None, detail="", **kw):
        landed.append((text, failure, detail))
        return real_land(request, text, key, failure=failure, detail=detail, **kw)

    owed.land = land
    saved = (tools._NATIVE_CONSULT_ACK_TIMEOUT, tools._START_RETRY_CANCEL_GRACE_S,
             oc.agent_consult)
    tools._NATIVE_CONSULT_ACK_TIMEOUT, tools._START_RETRY_CANCEL_GRACE_S = 0.2, 0.05
    if agent is not None:
        oc.agent_consult = agent
    try:
        ctx = tools.ToolContext(owed=owed,
                                client_features=frozenset({"relay"} if relay else ()))
        await tools._bind_openclaw_agent_consult(ctx)(_Params(llm))
        await asyncio.wait_for(asyncio.gather(*llm.tasks), 5)
    finally:
        (tools._NATIVE_CONSULT_ACK_TIMEOUT, tools._START_RETRY_CANCEL_GRACE_S,
         oc.agent_consult) = saved
    return owed, landed


async def test_a_start_that_raced_its_session_is_started_again_and_told_once():
    for error in (RACED, FENCE, "Session transcript changed during context read"):
        llm = _Relay({"error": error}, {"text": "High tide is at 14:05."})
        _, landed = await _consult(llm)
        calls = llm.calls()
        assert len(calls) == 2, (error, calls)
        assert calls[0]["args"] == calls[1]["args"], "the same call again"
        assert calls[0]["call_id"] != calls[1]["call_id"], "under an id of its own"
        assert landed == [("High tide is at 14:05.", None, "")], (error, landed)
        # The client hears of one consult: working, then done with an answer, one id.
        working = llm.working()
        assert [w.get("done", False) for w in working] == [False, True], working
        assert working[0]["call_id"] == working[1]["call_id"] == calls[0]["call_id"]
        assert working[1]["answered"] is True


async def test_only_once():
    llm = _Relay({"error": RACED}, {"error": RACED}, {"text": "never asked for"})
    _, landed = await _consult(llm)
    assert len(llm.calls()) == 2, llm.calls()
    assert landed == [(None, "error", RACED)], landed


async def test_other_failures_are_not_retried():
    for result in ({"error": "Realtime agent consult failed before the run started."},
                   {"error": "OpenClaw tool call timed out"},
                   {"error": "provider returned 403"},
                   "OpenClaw finished with no text.",
                   {"status": "cancelled", "message": "Cancelled the active OpenClaw run."}):
        llm = _Relay(result, {"text": "never asked for"})
        _, landed = await _consult(llm)
        assert len(llm.calls()) == 1, (result, llm.calls())
        assert len(landed) == 1 and landed[0][0] is None, (result, landed)


async def test_never_after_an_openclaw_cancel():
    # A cancel OpenClaw reported since the consult began (the run control's status in a
    # host note, a consult's cancelled result, the model's control call): the caller called
    # it off, and their "cancel that" may be what broke the start.
    owed = Owed(LLMContext([]))
    llm = _Relay({"error": RACED}, {"text": "never asked for"},
                 before_result=lambda n: owed.note_cancel())
    _, landed = await _consult(llm, owed=owed)
    assert len(llm.calls()) == 1, llm.calls()
    assert landed == [(None, "error", RACED)], landed

    # One that comes just after the failure, within the grace, counts too.
    owed = Owed(LLMContext([]))

    def cancel_soon(n):
        asyncio.get_running_loop().call_later(0.01, owed.note_cancel)

    llm = _Relay({"error": RACED}, {"text": "never asked for"}, before_result=cancel_soon)
    _, landed = await _consult(llm, owed=owed)
    assert len(llm.calls()) == 1, llm.calls()
    assert landed == [(None, "error", RACED)], landed


async def test_a_cancel_from_before_the_consult_does_not_count():
    owed = Owed(LLMContext([]))
    owed.note_cancel()  # an earlier request's
    await asyncio.sleep(0.01)
    llm = _Relay({"error": RACED}, {"text": "High tide is at 14:05."})
    _, landed = await _consult(llm, owed=owed)
    assert len(llm.calls()) == 2, llm.calls()
    assert landed == [("High tide is at 14:05.", None, "")], landed


async def test_without_a_relay_nothing_is_sent_or_retried():
    # The room and the phone have no relay: their consult goes to the agent directly, and
    # whatever it returns is landed as it is, once.
    asked = []

    async def agent(message, *, timeout=None, session_key=None):
        asked.append(message)
        return oc.ConsultOutcome(None, "error", RACED)

    llm = _Relay()
    _, landed = await _consult(llm, relay=False, agent=agent)
    assert llm.calls() == [] and len(asked) == 1, (llm.calls(), asked)
    assert landed == [(None, "error", RACED)], landed


def test_start_raced_reads_only_those_errors():
    assert consult_bridge.start_raced("error", RACED)
    assert consult_bridge.start_raced("error", FENCE)
    assert consult_bridge.start_raced(
        "error", "SessionTranscriptReadFenceError: Transcript read cursor has crossed the "
                 "current-turn admission fence")
    assert not consult_bridge.start_raced("timeout", RACED)
    assert not consult_bridge.start_raced("error", "Persisted user turn replay was already consumed")
    assert not consult_bridge.start_raced("error", "")
    assert not consult_bridge.start_raced(None, "")


def main():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and not asyncio.iscoroutinefunction(fn):
            fn()
            print(f"  ok {name}")

    async def run():
        for name, fn in sorted(globals().items()):
            if name.startswith("test_") and asyncio.iscoroutinefunction(fn):
                await fn()
                print(f"  ok {name}")
    asyncio.run(run())


if __name__ == "__main__":
    main()
    print("ALL PASS")
