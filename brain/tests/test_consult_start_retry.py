#
# Unit test: a Talk consult whose run failed to start because its session changed while
# the run was being admitted is started again, once (#540).
#
# OpenClaw's relay stores every Talk final in the session the consult runs in, and the
# consult's run starts only if that session stays unchanged until it is admitted. A final
# stored in that window fails the consult with "Persisted user turn changed before replay
# admission", or the read fence's SessionTranscriptReadFenceError. The plugin holds the
# finals back during a start, up to a bound (plugin/provider.js, CONSULT_START_HOLD_MS);
# for a start longer than that, the brain retries: only on those errors, within 15 s of
# the call, once, never after an OpenClaw cancel or run-control words from the caller, and
# the outcome is told once.
#
# Run: python test_consult_start_retry.py   (or via the suite)
#
import asyncio
import os
import sys
import time

os.environ.setdefault("TEAPORT_URL", "ws://127.0.0.1:9/v1/realtime")
os.environ.setdefault("LLM_BASE_URL", "http://127.0.0.1:9/v1")
os.environ.setdefault("LLM_API_KEY", "not-a-real-key")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from pinned_pipecat import require_pinned  # noqa: E402

require_pinned()

from pipecat.processors.aggregators.llm_context import LLMContext  # noqa: E402

from teaport_brain import consult_bridge, run_control, tools  # noqa: E402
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


_NO_WORDS = object()


async def _consult(llm, *, relay=True, owed=None, agent=None, words=_NO_WORDS, gate=None):
    """One consult through the session's bound handler: (owed book, the outcomes it landed).
    `words`: the session's run_control.ControlWords (a fresh one by default; None: a
    session without run control)."""
    owed = owed or Owed(LLMContext([]))
    words = run_control.ControlWords() if words is _NO_WORDS else words
    landed = []
    real_land = owed.land

    def land(request, text, key, *, failure=None, detail="", **kw):
        landed.append((text, failure, detail)
                      + (("not by OpenClaw",) if kw.get("by_openclaw") is False else ()))
        return real_land(request, text, key, failure=failure, detail=detail, **kw)

    owed.land = land
    saved = (tools._NATIVE_CONSULT_ACK_TIMEOUT, tools._START_RETRY_CANCEL_GRACE_S,
             oc.agent_consult)
    tools._NATIVE_CONSULT_ACK_TIMEOUT, tools._START_RETRY_CANCEL_GRACE_S = 0.2, 0.05
    if agent is not None:
        oc.agent_consult = agent
    try:
        ctx = tools.ToolContext(owed=owed, control_words=words, gate=gate,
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
        "error", "SessionTranscriptReadFenceError: Session transcript changed during "
                 "lifecycle read")
    assert consult_bridge.start_raced(
        "error", "SessionTranscriptReadFenceError: Transcript read cursor has crossed the "
                 "current-turn admission fence")
    # As the fence failure reached the gateway log on rc13 (session key invented).
    assert consult_bridge.start_raced(
        "error", "agent run failed for agent:main:talk-0000demo: Session transcript changed "
                 "during context read")
    # The fence's errors that are not a race.
    for other in ("Session transcript is unavailable",
                  "Current-turn transcript admission belongs to a different session key",
                  "Session transcript incognito database owner is no longer current",
                  "Session transcript source was deleted, replaced, or changed lifecycle or "
                  "permissions."):
        assert not consult_bridge.start_raced("error", f"SessionTranscriptReadFenceError: {other}")
    assert not consult_bridge.start_raced("timeout", RACED)
    assert not consult_bridge.start_raced("error", "Persisted user turn replay was already consumed")
    assert not consult_bridge.start_raced("error", "")
    assert not consult_bridge.start_raced(None, "")


async def test_never_over_the_callers_run_control_words():
    """A "cancel that" held through a long start reaches the relay, breaks the start, and
    is acted on by no one (the relay has no run counted yet): no cancel is ever reported.
    The plugin's verdict on the words is what says the caller called it off."""
    # A cancel closes the consult as cancelled, the caller's and not OpenClaw's; words it
    # cannot tell stop the retry too, and the failure is told as what it was.
    CALLED_OFF = (None, "cancelled", "called off by the caller during its start",
                  "not by OpenClaw")
    for verdict, mode, lands in ((True, "cancel", CALLED_OFF),
                                 (True, None, (None, "error", RACED)),
                                 (None, None, (None, "error", RACED))):
        words = run_control.ControlWords()

        def said_during_start(n, words=words, verdict=verdict, mode=mode):
            words.asked("r1")
            words.decided("r1", verdict, mode)

        llm = _Relay({"error": RACED}, {"text": "never asked for"},
                     before_result=said_during_start)
        owed, landed = await _consult(llm, words=words)
        assert len(llm.calls()) == 1, (verdict, llm.calls())
        assert landed == [lands], landed
        if lands is CALLED_OFF:
            assert owed.owed() == [], "nothing is owed for a request called off"


async def test_status_and_followup_words_do_not_stop_the_retry_but_cancel_and_steer_do():
    # "Is it done yet?" during a long start is not the caller calling it off; "actually
    # make it Sunday" changes the request, and "cancel that" ends it.
    for mode, retried in (("status", True), ("followup", True), ("cancel", False),
                          ("steer", False), (None, False)):
        words = run_control.ControlWords()

        def said(n, words=words, mode=mode):
            words.asked("r1")
            words.decided("r1", True, mode)

        llm = _Relay({"error": RACED}, {"text": "High tide is at 14:05."}, before_result=said)
        _, landed = await _consult(llm, words=words)
        assert len(llm.calls()) == (2 if retried else 1), (mode, llm.calls())
        assert len(landed) == 1, landed


async def test_a_cancel_the_model_sent_stops_the_retry_whatever_came_of_it():
    # "never mind, don't look that up": plain words to the classifier, and the model calls
    # openclaw_agent_control mode=cancel, which aborts nothing while the run is not counted.
    for mode, retried in (("cancel", False), ("steer", False), (None, False),
                          ("status", True)):
        words = run_control.ControlWords()
        llm = _Relay({"error": RACED}, {"text": "High tide is at 14:05."},
                     before_result=lambda n, words=words, mode=mode: words.controlled(mode))
        _, landed = await _consult(llm, words=words)
        assert len(llm.calls()) == (2 if retried else 1), (mode, llm.calls())
        # Called off: closed as the caller's cancel. A steer or no mode: told as it failed.
        assert [x[1] for x in landed] == [{"cancel": "cancelled", "status": None}.get(
            mode, "error")], (mode, landed)


async def test_a_model_cancel_during_the_cancel_wait_stops_the_retry():
    # "wait, stop": plain to the classifier, and the model's control for it comes a moment
    # after the failure, inside the wait for an OpenClaw cancel.
    words = run_control.ControlWords()

    def said(n):
        words.asked("r1")
        words.decided("r1", False)
        asyncio.get_running_loop().call_later(0.03, words.controlled, "cancel")

    llm = _Relay({"error": RACED}, {"text": "never asked for"}, before_result=said)
    _, landed = await _consult(llm, words=words)
    assert len(llm.calls()) == 1, llm.calls()
    assert landed == [(None, "cancelled", "called off by the caller during its start",
                       "not by OpenClaw")], landed


class _Gate:
    """The session's FollowupGate, as far as the consult reads it: its count of consults
    running, with `others` more besides the one under test."""

    def __init__(self, others=0):
        self.consults_running = others


async def _retry_with(during, gate=None):
    """A raced start retried, with `during(words)` run while the retry waits on its result
    (due 10 ms after the call): (llm, what landed)."""
    words = run_control.ControlWords()
    llm = _Relay({"error": RACED}, {"text": "High tide is at 14:05."})
    real_push = llm.push_frame

    async def push(frame, *a, **k):
        await real_push(frame, *a, **k)
        msg = getattr(frame, "message", None)
        if isinstance(msg, dict) and msg.get("type") == "tool_call" and len(llm.calls()) == 2:
            asyncio.get_running_loop().call_later(0.004, during, words)

    llm.push_frame = push
    _, landed = await _consult(llm, words=words, gate=gate)
    assert len(llm.calls()) == 2, llm.calls()
    return llm, landed


def _model(mode, acted, ran_as=None):
    """The model's control with `mode`, its result saying whether it `acted` (None: no
    result yet) and the mode OpenClaw ran it as (`ran_as`)."""
    def during(words):
        key = words.controlled(mode)
        if acted is not None:
            words.control_result(key, acted, ran_as)
    return during


def _verdict(control, mode, claimed):
    def during(words):
        words.asked("r9")
        words.decided("r9", control, mode, claimed=claimed)
    return during


async def test_after_the_resend_a_cancel_or_untold_words_stop_the_retry_at_the_relay():
    # Every cancel, claimed or not, acted or not, from the moment the model sends it:
    # "claimed" only means the relay spoke, and during the retry's own start it answers
    # "There is no active OpenClaw run to cancel." Words it cannot tell that nothing acted
    # on too. The relay is told to stop the retry (which aborts its run, counted or not),
    # and its answer is never told.
    for during in (_model("cancel", False), _model("cancel", True), _model("cancel", None),
                   _model(None, False), _model(None, False, "cancel"),
                   _verdict(True, "cancel", False), _verdict(True, "cancel", True),
                   _verdict(None, None, False), _verdict(True, "pause", False)):
        llm, landed = await _retry_with(during)
        calls = llm.calls()
        cancels = [m for m in llm.sent if m.get("type") == "tool_cancel"]
        assert cancels == [{"type": "tool_cancel", "call_id": calls[1]["call_id"]}], cancels
        # The brain's own stop, not a cancel OpenClaw reported (no cancel for settle_empty).
        assert landed == [(None, "cancelled", "called off while its start was retried",
                           "not by OpenClaw")], landed
        assert calls[1]["call_id"] not in consult_bridge._pending


async def test_after_the_resend_steers_and_questions_leave_the_retry_and_its_answer_is_told():
    # A steer ("can you make it shorter?" reads as one), a status question or a follow-up:
    # the relay acts on them once the run is counted, and one said in the retry's own start
    # is lost by design. Untold words that something acted on, and a model control with no
    # mode that has no result yet or ran as a steer, leave it too.
    for during in (_verdict(True, "steer", True),     # a claimed steer
                   _verdict(True, "steer", False),
                   _verdict(True, "status", False), _verdict(True, "followup", False),
                   _verdict(False, None, False), _verdict(None, None, True),
                   _model("steer", True), _model("steer", False), _model("status", False),
                   _model(None, None), _model(None, True), _model(None, False, "steer")):
        llm, landed = await _retry_with(during)
        assert [m for m in llm.sent if m.get("type") == "tool_cancel"] == [], llm.sent
        assert landed == [("High tide is at 14:05.", None, "")], landed


async def test_with_another_consult_open_a_cancel_that_acted_leaves_the_retry():
    # "cancel the weather one" while consult A's start is retried and the weather consult
    # runs too: the relay (or the model's control) cancelled that one. A is answered. A
    # cancel nothing acted on still stops it, and a model cancel waits for its result.
    two = lambda: _Gate(others=1)
    for during in (_verdict(True, "cancel", True), _model("cancel", True),
                   _model("cancel", None)):
        llm, landed = await _retry_with(during, gate=two())
        assert [m for m in llm.sent if m.get("type") == "tool_cancel"] == [], llm.sent
        assert landed == [("High tide is at 14:05.", None, "")], landed
    for during in (_verdict(True, "cancel", False), _model("cancel", False)):
        llm, landed = await _retry_with(during, gate=two())
        assert landed[0][1] == "cancelled", landed
    # The session's only consult: every cancel stops it, as before.
    for during in (_verdict(True, "cancel", True), _model("cancel", True),
                   _model("cancel", None)):
        llm, landed = await _retry_with(during, gate=_Gate())
        assert landed[0][1] == "cancelled", landed


async def test_an_earlier_requests_cancel_does_not_stop_the_retry():
    words = run_control.ControlWords()
    words.controlled("cancel")   # about an earlier request
    await asyncio.sleep(0.01)
    llm = _Relay({"error": RACED}, {"text": "High tide is at 14:05."})
    _, landed = await _consult(llm, words=words)
    assert len(llm.calls()) == 2 and landed == [("High tide is at 14:05.", None, "")], landed


async def test_a_cancel_well_before_the_failure_still_counts():
    # Verdicts are kept long past a start: a cancel said, a plain final more than a second
    # later, then the raced failure (within 15 s of the call).
    words = run_control.ControlWords()
    llm = _Relay({"error": RACED}, {"text": "never asked for"})
    real = llm._answer

    def late_answer(call_id, result):
        # The cancel at once, the plain words 1.2 s on, the failure just after.
        loop = asyncio.get_running_loop()
        words.asked("r1")
        words.decided("r1", True, "cancel")

        def plain():
            words.asked("r2")
            words.decided("r2", False)
            loop.call_later(0.01, real, call_id, result)
        loop.call_later(1.2, plain)

    llm._answer = late_answer
    _, landed = await _consult(llm, words=words)
    assert len(llm.calls()) == 1, llm.calls()
    assert landed == [(None, "cancelled", "called off by the caller during its start",
                       "not by OpenClaw")], landed


async def test_an_earlier_requests_cancel_does_not_make_this_failure_a_cancel():
    # This start was stopped by words the plugin could not tell, not by a cancel: told as
    # the failure it was, whatever an earlier request's cancel said.
    words = run_control.ControlWords()
    words.controlled("cancel")
    await asyncio.sleep(0.01)

    def said(n):
        words.asked("r1")
        words.decided("r1", None)

    llm = _Relay({"error": RACED}, {"text": "never asked for"}, before_result=said)
    _, landed = await _consult(llm, words=words)
    assert len(llm.calls()) == 1 and landed == [(None, "error", RACED)], landed


async def test_a_cancel_that_acted_elsewhere_leaves_the_failure_told():
    # "cancel the weather one": the relay (or the model's control) cancelled another run.
    # This consult is not started again, but its failure is told as what it was -- the
    # caller still wanted it -- not closed as their cancel.
    for during in ((lambda w: (w.asked("r1"), w.decided("r1", True, "cancel", claimed=True))),
                   (lambda w: w.control_result(w.controlled("cancel"), True))):
        words = run_control.ControlWords()
        llm = _Relay({"error": RACED}, {"text": "never asked for"},
                     before_result=lambda n, words=words, during=during: during(words))
        _, landed = await _consult(llm, words=words)
        assert len(llm.calls()) == 1 and landed == [(None, "error", RACED)], landed


async def test_an_open_question_is_waited_for():
    # The start failed before the plugin answered about the words that broke it.
    words = run_control.ControlWords()

    def asked(n):
        words.asked("r1")
        asyncio.get_running_loop().call_later(0.05, words.decided, "r1", False)

    llm = _Relay({"error": RACED}, {"text": "High tide is at 14:05."}, before_result=asked)
    _, landed = await _consult(llm, words=words)
    assert len(llm.calls()) == 2, llm.calls()
    assert landed == [("High tide is at 14:05.", None, "")], landed

    # Never answered within the wait: not started again.
    words = run_control.ControlWords()
    saved = run_control.CLAIM_WAIT_S
    run_control.CLAIM_WAIT_S = 0.05
    try:
        llm = _Relay({"error": RACED}, {"text": "never asked for"},
                     before_result=lambda n: words.asked("r1"))
        _, landed = await _consult(llm, words=words)
    finally:
        run_control.CLAIM_WAIT_S = saved
    assert len(llm.calls()) == 1 and landed[0][1] == "error", (llm.calls(), landed)


async def test_plain_words_said_during_the_start_do_not_stop_the_retry():
    words = run_control.ControlWords()

    def said(n):
        words.asked("r1")
        words.decided("r1", False)

    llm = _Relay({"error": RACED}, {"text": "High tide is at 14:05."}, before_result=said)
    _, landed = await _consult(llm, words=words)
    assert len(llm.calls()) == 2 and landed[0][0] == "High tide is at 14:05.", landed


async def test_without_run_control_nothing_is_retried():
    llm = _Relay({"error": RACED}, {"text": "never asked for"})
    _, landed = await _consult(llm, words=None)
    assert len(llm.calls()) == 1 and landed == [(None, "error", RACED)], landed


async def test_a_failure_long_after_the_call_is_not_a_start():
    saved = tools._START_RETRY_WITHIN_S
    tools._START_RETRY_WITHIN_S = 0.0   # the result (10 ms after the call) is past it
    try:
        llm = _Relay({"error": RACED}, {"text": "never asked for"})
        _, landed = await _consult(llm)
    finally:
        tools._START_RETRY_WITHIN_S = saved
    assert len(llm.calls()) == 1 and landed == [(None, "error", RACED)], landed
    assert tools._START_RETRY_WITHIN_S == 15.0


async def test_nothing_is_retried_into_an_ending_session():
    llm = _Relay({"error": RACED}, {"text": "never asked for"},
                 before_result=lambda n: setattr(llm, "session_over", True))
    _, landed = await _consult(llm)
    assert len(llm.calls()) == 1, llm.calls()


async def _land_directly(llm, owed):
    """_consult_and_land itself, with its first relay call already sent: (what it landed,
    its task). `owed`: the book; None for one that keeps no record of cancels."""
    landed = []

    class Bare:   # lands, and has no cancelled_since
        pass

    book = owed if owed is not None else Bare()
    book.land = lambda request, text, key, *, failure=None, detail="", **kw: \
        landed.append((text, failure))
    args = {"question": QUESTION, "context": "Spoken style: brief."}
    call_id = f"{consult_bridge.CALL_ID_PREFIX}first"
    fut = consult_bridge.create(call_id)
    started = time.monotonic()
    await tools._send_call(llm, "tool_call", call_id, "openclaw_agent_consult", args)
    task = asyncio.ensure_future(tools._consult_and_land(
        call_id, fut, QUESTION, book, "tc-1", llm=llm, args=args,
        control_words=run_control.ControlWords(), started=started))
    return landed, task


async def test_a_book_that_keeps_no_cancels_retries_nothing():
    llm = _Relay({"error": RACED}, {"text": "never asked for"})
    saved = tools._NATIVE_CONSULT_ACK_TIMEOUT
    tools._NATIVE_CONSULT_ACK_TIMEOUT = 0.2
    try:
        landed, task = await _land_directly(llm, None)
        await asyncio.wait_for(task, 5)
    finally:
        tools._NATIVE_CONSULT_ACK_TIMEOUT = saved
    assert len(llm.calls()) == 1 and landed == [(None, "error")], landed


async def test_the_retry_is_the_call_cancelled_or_dropped():
    # The retry is acked and never answered: past the budget the relay is told to stop
    # the retry's call, not the first one, which it already answered.
    llm = _Relay({"error": RACED})   # no second result
    saved = (tools._NATIVE_CONSULT_ACK_TIMEOUT, tools._ASYNC_CONSULT_TIMEOUT,
             tools._START_RETRY_CANCEL_GRACE_S)
    tools._NATIVE_CONSULT_ACK_TIMEOUT, tools._ASYNC_CONSULT_TIMEOUT = 0.05, 0.3
    tools._START_RETRY_CANCEL_GRACE_S = 0.01
    try:
        landed, task = await _land_directly(llm, Owed(LLMContext([])))
        await asyncio.wait_for(task, 5)
        calls = llm.calls()
        assert len(calls) == 2, calls
        cancels = [m for m in llm.sent if m.get("type") == "tool_cancel"]
        assert cancels == [{"type": "tool_cancel", "call_id": calls[1]["call_id"]}], cancels
        assert landed == [(None, "timeout")], landed
        assert calls[1]["call_id"] not in consult_bridge._pending

        # The session ends while the retry runs: its call is dropped from the registry.
        llm = _Relay({"error": RACED})
        tools._ASYNC_CONSULT_TIMEOUT = 30.0
        landed, task = await _land_directly(llm, Owed(LLMContext([])))
        for _ in range(100):
            if len(llm.calls()) == 2:
                break
            await asyncio.sleep(0.01)
        retry = llm.calls()[1]["call_id"]
        assert retry in consult_bridge._pending
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert retry not in consult_bridge._pending and landed == []
    finally:
        (tools._NATIVE_CONSULT_ACK_TIMEOUT, tools._ASYNC_CONSULT_TIMEOUT,
         tools._START_RETRY_CANCEL_GRACE_S) = saved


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
