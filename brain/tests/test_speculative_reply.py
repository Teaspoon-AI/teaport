#
# Unit tests: the speculative reply (teaport_brain.speculate, TEAPORT_SPECULATIVE_REPLY).
#
# Three parts. The Speculator itself, against the real BoundedOpenAILLMService with its
# stream-opening seam faked: a hit hands the buffered-then-live chunks to the service's
# ordinary path and opens no second request; a context that changed under the snapshot,
# a text that grew or differs by a word, a comma or a capital, a cancelled, failed or
# empty speculation each fall back to a fresh request, while whitespace at the ends of
# the user message does not; a start for what is already being asked keeps its stream;
# the candidate is what the REAL user aggregator writes at the commit; a stale stream's
# teardown never sits on the turn's path; the session's end closes what is live.
#
# Then the trigger, against a real UserTurnController: LateStartTurnStopStrategy opens a
# speculation on the SETTLED INTERIM of a turn under an INCOMPLETE verdict -- not before
# the settle window, not on a COMPLETE verdict, not with the bot still speaking -- cancels
# and re-arms when the interim changes, cancels when the caller resumes or a new turn
# opens, and closes at the session's end. With the engine's transcription report
# (SttProgressFrame) "settled" is the report's to say: asked on SpeechDecodedFrame for
# the stop the INCOMPLETE verdict answered, never on the window while the deltas are
# still catching up, whichever of the report and the verdict comes second; words after
# the report fall back to the window, as does an engine without it. The final-triggered paths that the verdict
# hold still produces (the over-the-bot flush, the engine's own close before the stop,
# a final under the wait) keep asking, a final that confirms the interim keeps its
# stream, and the final that opens the turn over the bot asks too (the Speculator waits
# for the reply it cut: test_barge_commit_order).
#
# Then the whole path over a real pipeline -- the real aggregator, the real strategy,
# the real Speculator -- to the commit: the ceiling's final equal to the interim (modulo
# the engine's leading space) is a hit; one that differs in its punctuation is a miss.
#
# Last, #119: a start that cannot keep the live speculation names on its [SPEC] miss line
# which clause of the already-asked check failed and where, with no words in it, and the
# same words get the reason the commit would have missed with (ctx-changed, ...), not
# "superseded". The live shape over a pipeline -- the engine's report asks, then the
# engine's own close confirms the same words -- keeps its stream with nothing between;
# MemoryRecall's search landing between, or the heard-context corrector's pass at the
# second start, each fails the context clause, a restart the commit would have needed.
#
# Run: python test_speculative_reply.py  (or via pytest test_suite.py)
#
import asyncio
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pinned_pipecat import require_pinned  # noqa: E402

require_pinned()

from types import SimpleNamespace  # noqa: E402

from pipecat.audio.turn.smart_turn.base_smart_turn import (  # noqa: E402
    BaseSmartTurn,
    SmartTurnParams,
)
from loguru import logger  # noqa: E402
from pipecat.adapters.schemas.function_schema import FunctionSchema  # noqa: E402
from pipecat.adapters.schemas.tools_schema import ToolsSchema  # noqa: E402
from pipecat.frames.frames import (  # noqa: E402
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    CancelFrame,
    EndFrame,
    InputAudioRawFrame,
    InterimTranscriptionFrame,
    LLMContextFrame,
    TranscriptionFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.pipeline.pipeline import Pipeline  # noqa: E402
from pipecat.workers.runner import WorkerRunner  # noqa: E402
from pipecat.pipeline.worker import PipelineWorker  # noqa: E402
from pipecat.processors.aggregators.llm_context import LLMContext  # noqa: E402
from pipecat.processors.aggregators.llm_response_universal import (  # noqa: E402
    LLMContextAggregatorPair,
    LLMUserAggregator,
)
from teaport_brain.agent_session import user_aggregator_params  # noqa: E402
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor  # noqa: E402
from pipecat.services.openai.llm import OpenAILLMService  # noqa: E402
from pipecat.utils.string import TextPartForConcatenation  # noqa: E402
from pipecat.turns.user_start import MinWordsUserTurnStartStrategy  # noqa: E402
from pipecat.turns.user_turn_controller import UserTurnController  # noqa: E402
from pipecat.turns.user_turn_strategies import UserTurnStrategies  # noqa: E402

from stt_harness import WireRecorder  # noqa: E402
from turn_harness import running_controller  # noqa: E402

from teaport_brain.endpointing import (  # noqa: E402
    ENDPOINT_STOP_SECS,
    INTERRUPT_MIN_WORDS,
    SMARTTURN_STOP_SECS,
    NO_STOP,
    LateStartTurnStopStrategy,
    SegmentDoneFrame,
    NoSpeechReportFrame,
    SegmentResetFrame,
    SpeechDecodedFrame,
    SttProgressFrame,
    TurnVerdictFrame,
)
from teaport_brain import memory_recall as recall_mod  # noqa: E402
from teaport_brain.heard_context import HeardContextCorrector  # noqa: E402
from teaport_brain.memory_recall import MemoryRecall  # noqa: E402
from teaport_brain.services import BoundedOpenAILLMService  # noqa: E402
from teaport_brain.speculate import Speculator  # noqa: E402
from teaport_brain.stt import FinalTranscriptionFrame, TeaportSTTService  # noqa: E402
from teaport_brain.transcript_ledger import Utterance  # noqa: E402

# ---------------------------------------------------------------- the Speculator

_END = object()


class FakeStream:
    """What _open_stream hands back: chunks fed by the test, closed by the consumer."""

    def __init__(self, close_gate: asyncio.Event | None = None):
        self.q: asyncio.Queue = asyncio.Queue()
        self.closed = False
        self.close_gate = close_gate  # when set, close() blocks until it is released

    def feed(self, *chunks):
        for c in chunks:
            self.q.put_nowait(c)

    def end(self):
        self.q.put_nowait(_END)

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        while True:
            item = await self.q.get()
            if item is _END:
                return
            yield item

    async def close(self):
        if self.close_gate is not None:
            await self.close_gate.wait()
        self.closed = True


class FakeAggregator:
    """What the Speculator reads off the user aggregator -- the context, the pending
    finals -- and the controller flag it reaches for."""

    def __init__(self, context, parts=(), turn_open=True):
        self.context = context
        self.parts = list(parts)
        self._user_turn_controller = SimpleNamespace(_user_turn=turn_open)

    @property
    def _aggregation(self):
        return [TextPartForConcatenation(p, includes_inter_part_spaces=False)
                for p in self.parts]

    def add_event_handler(self, name, handler):
        """The aggregator's events, which nothing here fires (turn_text.py listens for
        the commits)."""


def _llm(opened, fail=False, close_gate=None):
    """A real BoundedOpenAILLMService whose request-opening seam records and fakes."""
    llm = BoundedOpenAILLMService(
        api_key="test", base_url="http://127.0.0.1:9/v1",
        settings=OpenAILLMService.Settings(model="m"),
    )

    async def open_stream(context):
        opened.append(context)
        if fail:
            raise RuntimeError("provider down")
        return FakeStream(close_gate)

    llm._open_stream = open_stream
    return llm


async def _settle():
    for _ in range(5):
        await asyncio.sleep(0)


async def _drain(stream, n):
    it = stream.__aiter__()
    return [await it.__anext__() for _ in range(n)], it


class _SpecLines:
    """The [SPEC] journal lines, which are the feature's only account of itself."""

    def __init__(self):
        self.lines: list[str] = []

    def __enter__(self):
        self._id = logger.add(lambda m: self.lines.append(m.record["message"]),
                              filter=lambda r: r["message"].startswith("[SPEC]"),
                              format="{message}")
        return self

    def __exit__(self, *exc):
        logger.remove(self._id)


def _rig(parts=("what time is it",), turn_open=True, fail=False, close_gate=None):
    opened = []
    ctx = LLMContext([{"role": "system", "content": "be brief"}])
    agg = FakeAggregator(ctx, parts, turn_open=turn_open)
    llm = _llm(opened, fail=fail, close_gate=close_gate)
    spec = Speculator(llm=llm, aggregator=agg)
    llm.speculator = spec
    return ctx, agg, llm, spec, opened


async def test_a_hit_hands_over_the_buffered_then_live_stream_and_opens_nothing_new():
    ctx, agg, llm, spec, opened = _rig()
    assert await spec.start(spec.candidate(), "test")
    await _settle()
    assert len(opened) == 1, "the speculation opens the request"
    # The speculation was asked against the snapshot: system + the candidate user turn.
    assert opened[0].messages[-1] == {"role": "user", "content": "what time is it"}
    assert ctx.messages == [{"role": "system", "content": "be brief"}], \
        "the live context is never written by the speculation"
    # Two chunks arrive before the turn commits.
    live = spec._current
    stream_in = live._stream
    stream_in.feed("c1", "c2")
    await _settle()
    assert live.chunks == ["c1", "c2"]

    # The commit: the aggregator writes exactly that user message and the service asks.
    ctx.add_message({"role": "user", "content": "what time is it"})
    out = await llm.get_chat_completions(ctx)
    assert len(opened) == 1, "a hit must not open a second request"
    assert spec.hits == 1 and spec.misses == 0
    got, it = await _drain(out, 2)
    assert got == ["c1", "c2"], "buffered chunks replay first, in order"
    stream_in.feed("c3")
    assert await it.__anext__() == "c3", "then the stream continues live"
    stream_in.end()
    try:
        await it.__anext__()
        raise AssertionError("the adopted stream must end when the real one does")
    except StopAsyncIteration:
        pass
    await out.close()
    assert stream_in.closed, "closing the adopted stream releases the real one"


async def test_a_context_written_after_the_snapshot_is_a_miss():
    """A memory note (or a follow-up, or the heard-context truncation) landing between
    the snapshot and the commit makes the speculated reply stale: fresh request."""
    ctx, agg, llm, spec, opened = _rig()
    await spec.start(spec.candidate())
    await _settle()
    real = spec._current._stream
    ctx.add_message({"role": "system", "content": "You remember: the user likes tea"})
    ctx.add_message({"role": "user", "content": "what time is it"})
    out = await llm.get_chat_completions(ctx)
    assert len(opened) == 2, "a miss opens the ordinary request"
    assert opened[1] is ctx
    assert spec.misses == 1 and spec.hits == 0
    await _settle()
    assert real.closed, "the stale speculation's stream is released"
    assert out is not None


async def test_the_before_snapshot_hook_puts_its_write_inside_the_snapshot():
    """HeardContextCorrector rewrites a cut reply on the LLMContextFrame, i.e. at the
    commit -- after a snapshot taken at the final. Live 2026-09-16 that was the one
    ctx-changed miss. Wired as before_snapshot, its rewrite is what the model is asked
    against, and the same rewrite at the commit changes nothing: a hit."""
    ctx, agg, llm, spec, opened = _rig()
    ctx.add_message({"role": "assistant", "content": "a long reply that was cut"})

    def reconcile():
        # Idempotent, like the corrector: truncate once, then nothing to do.
        last = ctx.messages[-1]
        if last["role"] == "assistant" and last["content"] != "a long":
            last["content"] = "a long"

    spec._before_snapshot = reconcile
    await spec.start(spec.candidate())
    await _settle()
    assert opened[0].messages[1] == {"role": "assistant", "content": "a long"}, \
        "the speculation was asked against the reconciled context"
    reconcile()  # the corrector runs again at the commit, as it does live
    ctx.add_message({"role": "user", "content": "what time is it"})
    out = await llm.get_chat_completions(ctx)
    assert spec.hits == 1 and len(opened) == 1
    await out.close()


async def test_text_that_grew_is_a_miss():
    ctx, agg, llm, spec, opened = _rig(parts=("how would a DGX",))
    await spec.start(spec.candidate())
    await _settle()
    ctx.add_message({"role": "user", "content": "how would a DGX compare"})
    await llm.get_chat_completions(ctx)
    assert len(opened) == 2 and spec.misses == 1


async def test_cancel_releases_the_stream_and_the_commit_asks_fresh():
    ctx, agg, llm, spec, opened = _rig()
    await spec.start(spec.candidate())
    await _settle()
    real = spec._current._stream
    await spec.cancel("resumed")
    await _settle()
    assert real.closed and spec.misses == 1
    ctx.add_message({"role": "user", "content": "what time is it"})
    await llm.get_chat_completions(ctx)
    assert len(opened) == 2, "nothing left to adopt: the ordinary request"
    assert spec.misses == 1, "a cancelled speculation is counted once"


async def test_a_new_speculation_supersedes_the_old_one():
    ctx, agg, llm, spec, opened = _rig(parts=("hello",))
    await spec.start(spec.candidate())
    await _settle()
    first = spec._current._stream
    agg.parts.append("there")
    await spec.start(spec.candidate())
    await _settle()
    assert first.closed and len(opened) == 2 and spec.misses == 1
    assert spec._current._stream is not first
    ctx.add_message({"role": "user", "content": "hello there"})
    out = await llm.get_chat_completions(ctx)
    assert len(opened) == 2 and spec.hits == 1
    await out.close()


async def test_a_failed_speculation_falls_back_to_a_fresh_request():
    ctx, agg, llm, spec, opened = _rig(fail=True)
    await spec.start(spec.candidate())
    await _settle()
    assert spec._current.error is not None
    ctx.add_message({"role": "user", "content": "what time is it"})
    llm._open_stream = _llm(opened)._open_stream  # the provider is back
    out = await llm.get_chat_completions(ctx)
    assert len(opened) == 2 and spec.misses == 1 and out is not None


async def test_no_speculation_without_an_open_turn_or_text():
    ctx, agg, llm, spec, opened = _rig(turn_open=False)
    assert not await spec.start(spec.candidate())
    ctx2, agg2, llm2, spec2, opened2 = _rig(parts=())
    assert not await spec2.start(spec2.candidate())
    assert not opened and not opened2


async def test_a_speculation_in_flight_is_adopted_before_its_first_chunk():
    """The commit can come before the provider has sent anything (the ceiling is only
    ~0.2 s behind the final on the appliance): the adopted stream waits, then flows."""
    ctx, agg, llm, spec, opened = _rig()
    await spec.start(spec.candidate())
    await _settle()
    real = spec._current._stream
    ctx.add_message({"role": "user", "content": "what time is it"})
    out = await llm.get_chat_completions(ctx)
    assert spec.hits == 1
    it = out.__aiter__()
    first = asyncio.ensure_future(it.__anext__())
    await _settle()
    assert not first.done(), "nothing to yield yet"
    real.feed("late")
    assert await first == "late"
    await out.close()


async def test_no_speculation_is_adopted_while_a_decline_check_is_due():
    """owed.py (#231): the words that cut a telling of an owed answer are read before the
    commit renders, and a speculation's render read none (its words were interim). While
    a check is due the speculation is cancelled and the commit renders itself; with none
    due it is adopted as ever."""
    for due, hits, opens in ((True, 0, 2), (False, 1, 1)):
        ctx, agg, llm, spec, opened = _rig()

        class Book:
            async def settled(self):
                pass

            def decline_due(self):
                return due

            gate = None

            def noted(self, *args):
                pass

        llm.owed = Book()
        await spec.start(spec.candidate())
        await _settle()
        ctx.add_message({"role": "user", "content": "what time is it"})
        out = await llm.get_chat_completions(ctx)
        assert spec.hits == hits and len(opened) == opens, (due, spec.hits, len(opened))
        await out.close()


async def test_an_empty_completed_speculation_is_a_miss():
    """A 200 whose body closed at once: nothing buffered, no error. Adopting it would be
    a turn that says nothing; the ordinary request is made instead."""
    ctx, agg, llm, spec, opened = _rig()
    await spec.start(spec.candidate())
    await _settle()
    spec._current._stream.end()
    await _settle()
    assert spec._current.done and spec._current.chunks == [] and spec._current.error is None
    ctx.add_message({"role": "user", "content": "what time is it"})
    with _SpecLines() as journal:
        out = await llm.get_chat_completions(ctx)
    assert len(opened) == 2 and spec.misses == 1 and out is not None
    assert any("reason=empty" in line for line in journal.lines), journal.lines


async def test_a_request_that_is_not_the_commit_is_named_as_such():
    """A tool-result re-run (or an LLMRunFrame on a context whose tail is not the
    caller's words) while a speculation is live: the speculation is over -- the reply
    will write the context -- but the journal must not call it a text mismatch."""
    ctx, agg, llm, spec, opened = _rig()
    await spec.start(spec.candidate())
    await _settle()
    ctx.add_message({"role": "tool", "tool_call_id": "c1", "content": "{}"})
    with _SpecLines() as journal:
        out = await llm.get_chat_completions(ctx)
    assert len(opened) == 2 and spec.misses == 1 and out is not None
    assert any("reason=other-request" in line for line in journal.lines), journal.lines
    assert not any("text-differs" in line for line in journal.lines)


async def test_a_stale_stream_is_released_off_the_turn_path():
    """The provider is slow to close its socket. A cancel (the aggregator's VAD-start
    handling) and a miss (ahead of the ordinary request) both return without waiting
    for it; the close completes on its own."""
    gate = asyncio.Event()
    ctx, agg, llm, spec, opened = _rig(close_gate=gate)
    await spec.start(spec.candidate())
    await _settle()
    first = spec._current._stream
    await asyncio.wait_for(spec.cancel("resumed"), timeout=0.5)
    assert not first.closed, "the close is still pending -- and cancel() has returned"

    await spec.start(spec.candidate())
    await _settle()
    second = spec._current._stream
    ctx.add_message({"role": "user", "content": "what time is it, please"})
    out = await asyncio.wait_for(llm.get_chat_completions(ctx), timeout=0.5)
    assert out is not None and len(opened) == 3, "the ordinary request was opened"
    assert not second.closed, "without waiting on the stale stream's teardown"

    gate.set()
    await _settle()
    assert first.closed and second.closed, "both closes completed in the background"


async def test_close_at_session_end_stops_a_live_speculation_and_waits_for_its_teardown():
    gate = asyncio.Event()
    ctx, agg, llm, spec, opened = _rig(close_gate=gate)
    await spec.start(spec.candidate())
    await _settle()
    live = spec._current
    stream, reader = live._stream, live.task
    closing = asyncio.ensure_future(spec.close())
    await _settle()
    assert not closing.done(), "close() waits for the HTTP teardown, unlike cancel()"
    assert reader.done(), "but the reader is already stopped"
    gate.set()
    await asyncio.wait_for(closing, timeout=0.5)
    assert stream.closed and spec._current is None and spec.misses == 1
    assert not spec._tasks, "nothing is left pending for the loop to complain about"
    with _SpecLines() as journal:
        await spec.close()
    assert journal.lines == [], "a second close has nothing to do and says nothing"


async def test_whitespace_at_the_ends_of_the_user_message_is_forgiven():
    """The interim carries the engine's leading space; the final is stripped. The words
    are the same, so the reply is the reply to them: a hit, whichever side the space
    is on."""
    for asked, committed in ((" what time is it", "what time is it"),
                             ("what time is it", " what time is it \n")):
        ctx, agg, llm, spec, opened = _rig(parts=())
        assert await spec.start(asked)
        await _settle()
        ctx.add_message({"role": "user", "content": committed})
        out = await llm.get_chat_completions(ctx)
        assert spec.hits == 1 and len(opened) == 1, (asked, committed)
        await out.close()


async def test_a_word_a_comma_or_a_capital_that_differs_is_a_miss():
    """The 2026-10-09 measurement says the interim equals the final; the check does not
    take that on trust. Any difference past whitespace is other words, and the reply
    was generated for the ones asked: the ordinary request is made."""
    for asked, committed in (("what time is it", "what time is it?"),
                             ("what time is it", "What time is it"),
                             ("so what time", "so, what time"),
                             ("what time is it", "what time it is")):
        ctx, agg, llm, spec, opened = _rig(parts=())
        await spec.start(asked)
        await _settle()
        ctx.add_message({"role": "user", "content": committed})
        with _SpecLines() as journal:
            await llm.get_chat_completions(ctx)
        assert len(opened) == 2 and spec.misses == 1 and spec.hits == 0, (asked, committed)
        assert any("reason=text-differs" in line for line in journal.lines), journal.lines


async def test_a_start_for_what_is_already_asked_keeps_the_stream():
    """The final confirming the interim a speculation was started on: restarting would
    throw the head start away. A context written in between is a new snapshot."""
    ctx, agg, llm, spec, opened = _rig(parts=())
    await spec.start("tell me a story")
    await _settle()
    first = spec._current
    assert await spec.start("tell me a story")
    assert spec._current is first and len(opened) == 1 and spec.misses == 0
    ctx.add_message({"role": "system", "content": "You remember: the user likes tea"})
    await spec.start("tell me a story")
    await _settle()
    assert spec._current is not first and len(opened) == 2 and spec.misses == 1, \
        "the context moved: the old snapshot would miss at the commit"
    await spec.close()
    # Nor is a stream kept that has nothing to give: failed, or ended empty.
    ctx, agg, llm, spec, opened = _rig(parts=(), fail=True)
    await spec.start("tell me a story")
    await _settle()
    assert spec._current.error is not None
    llm._open_stream = _llm(opened)._open_stream  # the provider is back
    await spec.start("tell me a story")
    await _settle()
    assert spec._current.error is None and len(opened) == 2 and spec.misses == 1
    spec._current._stream.end()
    await _settle()
    await spec.start("tell me a story")
    await _settle()
    assert len(opened) == 3 and spec.misses == 2, "an empty stream is asked again"
    await spec.close()


_NOTE = {"role": "system", "content": "You remember these things about the user: tea"}
_FRESHER = {"role": "system", "content": "You remember these things about the user: coffee"}


async def test_memory_recalls_pending_note_is_in_the_snapshot_and_the_commit_hits():
    """MemoryRecall injects its note on the FINAL -- after a snapshot taken on the
    interim. Its pending note goes into the snapshot where the final will put it, so the
    commit that carries it is the context that was asked: a hit."""
    pending = [_NOTE]
    ctx, agg, llm, spec, opened = _rig(parts=())
    spec._pending = lambda: list(pending)
    await spec.start("what do I like")
    await _settle()
    assert opened[0].messages == [{"role": "system", "content": "be brief"}, _NOTE,
                                  {"role": "user", "content": "what do I like"}]
    assert ctx.messages == [{"role": "system", "content": "be brief"}], \
        "the note is the final's to inject, not the snapshot's"
    ctx.add_message(dict(_NOTE))                     # the final's injection
    pending.clear()                                  # ... which spends it
    assert await spec.start("what do I like"), "the final confirms: the stream is kept"
    assert len(opened) == 1
    ctx.add_message({"role": "user", "content": "what do I like"})
    out = await llm.get_chat_completions(ctx)
    assert spec.hits == 1 and spec.misses == 0 and len(opened) == 1
    await out.close()


async def test_a_note_that_changes_after_the_snapshot_is_a_miss():
    """A fresher search lands between the snapshot and the final: the final injects a
    note the speculation was not asked with. Whole-context equality makes that a miss."""
    ctx, agg, llm, spec, opened = _rig(parts=())
    spec._pending = lambda: [_NOTE]
    await spec.start("what do I like")
    await _settle()
    ctx.add_message(dict(_FRESHER))
    ctx.add_message({"role": "user", "content": "what do I like"})
    with _SpecLines() as journal:
        await llm.get_chat_completions(ctx)
    assert len(opened) == 2 and spec.misses == 1 and spec.hits == 0
    assert any("reason=ctx-changed" in line for line in journal.lines), journal.lines
    # And a note that never came (the search was cancelled at the final) is a miss too.
    ctx, agg, llm, spec, opened = _rig(parts=())
    spec._pending = lambda: [_NOTE]
    await spec.start("what do I like")
    await _settle()
    ctx.add_message({"role": "user", "content": "what do I like"})
    await llm.get_chat_completions(ctx)
    assert len(opened) == 2 and spec.misses == 1 and spec.hits == 0


async def test_the_candidate_is_what_the_real_aggregator_writes():
    """The candidate is built as push_aggregation builds the user message: the pending
    finals, then the interim as the segment's final -- joined by pipecat's own
    concatenation, with the final's includes_inter_frame_spaces. Checked against the
    real LLMUserAggregator taking the real finals."""
    agg = LLMUserAggregator(LLMContext([{"role": "system", "content": "s"}]))
    spec = Speculator(llm=_llm([]), aggregator=agg)
    assert spec.candidate(" so I was thinking") == "so I was thinking"
    await agg._handle_transcription(TranscriptionFrame("So I was", "u", "t"))
    interim = " thinking about tea, maybe."           # as the STT pushes it
    candidate = spec.candidate(interim)
    await agg._handle_transcription(TranscriptionFrame(interim.strip(), "u", "t"))
    assert candidate == agg.aggregation_string() == "So I was thinking about tea, maybe."


# ---------------------------------------------------------------- the trigger

SAMPLE_RATE = 16000
CHUNK_MS = 20
CHUNK = b"\x00\x02" * int(SAMPLE_RATE * CHUNK_MS / 1000)
UTTERANCE = "tell me a story"
SETTLE = 0.06   # the window, shortened so the suite stays quick
STEP_LIMIT_S = 5.0   # the most _over_a_pipeline waits for any one step under load


class Complete(BaseSmartTurn):
    def _predict_endpoint(self, audio_array):
        return {"prediction": 1, "probability": 0.98}


class Incomplete(BaseSmartTurn):
    def _predict_endpoint(self, audio_array):
        return {"prediction": 0, "probability": 0.02}


class RecordingSpeculator:
    """Records the strategy's calls, with the real Speculator's state: the pending
    finals the candidate is built on, the one live speculation's words, a start for the
    words already asked kept, a cancel with nothing live a no-op."""

    def __init__(self):
        self.calls = []
        self.live = None
        self.finals = []
        self.settle_secs = SETTLE
        self.on_decode = True
        self.triggers = []

    def candidate(self, interim=""):
        return " ".join(self.finals + ([interim.strip()] if interim.strip() else []))

    @property
    def text(self):
        return self.live

    async def start(self, text, why="", trigger=""):
        if text == self.live:
            return True
        await self.cancel("superseded")
        self.calls.append(("start", why, text))
        self.triggers.append(trigger)
        self.live = text
        return True

    async def cancel(self, reason):
        if self.live is not None:
            self.calls.append(("cancel", reason))
            self.live = None

    async def close(self):
        await self.cancel("session-end")
        self.calls.append(("close",))


class Rig:
    def __init__(self, analyzer_cls, min_words: int = INTERRUPT_MIN_WORDS):
        analyzer = analyzer_cls(sample_rate=SAMPLE_RATE,
                                params=SmartTurnParams(stop_secs=SMARTTURN_STOP_SECS))
        analyzer.set_sample_rate(SAMPLE_RATE)
        self.speculator = RecordingSpeculator()
        self.strategy = LateStartTurnStopStrategy(turn_analyzer=analyzer,
                                                  speculator=self.speculator)
        self.controller = UserTurnController(
            user_turn_strategies=UserTurnStrategies(
                start=[MinWordsUserTurnStartStrategy(min_words=min_words)],
                stop=[self.strategy],
            ),
            user_turn_stop_timeout=3600,
        )
        self.inferences = 0
        self.stopped = False

        async def ignore(*args, **kwargs):
            pass

        for event in ("on_push_frame", "on_broadcast_frame", "on_reset_aggregation",
                      "on_user_turn_started", "on_user_turn_stop_timeout"):
            self.controller.add_event_handler(event, ignore)

        async def on_inference(_c, _s, _speculation):
            # The aggregator's push_aggregation: the pending finals are spent.
            self.inferences += 1
            self.speculator.finals.clear()

        async def on_stopped(_c, _s, _p):
            self.stopped = True

        self.controller.add_event_handler("on_user_turn_inference_triggered", on_inference)
        self.controller.add_event_handler("on_user_turn_stopped", on_stopped)

    async def audio(self, ms):
        for _ in range(ms // CHUNK_MS):
            await self.controller.process_frame(
                InputAudioRawFrame(audio=CHUNK, sample_rate=SAMPLE_RATE, num_channels=1))

    async def interim(self, text):
        await self.controller.process_frame(InterimTranscriptionFrame(text, "u", "t", None))

    async def final(self, text):
        # The aggregator takes the final's words before the strategies see the frame.
        self.speculator.finals.append(text.strip())
        await self.controller.process_frame(
            TranscriptionFrame(text, "u", "t", None, finalized=True))

    async def speech(self, interim=" " + UTTERANCE):
        """The caller speaks; an interim opens the turn; they stop. Under the verdict
        hold no final follows until the ceiling's commit."""
        c = self.controller
        await c.process_frame(VADUserStartedSpeakingFrame(start_secs=0.2))
        await self.audio(400)
        await self.interim(interim)
        await c.process_frame(VADUserStoppedSpeakingFrame(stop_secs=ENDPOINT_STOP_SECS))

    async def wait(self, secs):
        """Real time passes with silence flowing, as it does under the ceiling."""
        deadline = asyncio.get_running_loop().time() + secs
        while asyncio.get_running_loop().time() < deadline and not self.stopped:
            await self.audio(CHUNK_MS)
            await asyncio.sleep(CHUNK_MS / 1000)


START = "interim settled, verdict INCOMPLETE"


async def test_an_incomplete_verdict_speculates_on_the_settled_interim():
    rig = Rig(Incomplete)
    async with running_controller(rig.controller):
        await rig.speech()
        assert rig.inferences == 0, "INCOMPLETE: nothing commits at the stop"
        await rig.wait(SETTLE + 0.1)
        assert rig.speculator.calls == [("start", START, UTTERANCE)], \
            "the interim, its leading space dropped, once the window has passed"
        # The ceiling, then the final its commit brings: the turn ends on the final, and
        # the commit is where the LLM service adopts the stream (not the strategy).
        await rig.wait(SMARTTURN_STOP_SECS + 0.1)
        assert rig.inferences == 0, "the ceiling waits for the final the commit returns"
        await rig.final(UTTERANCE)
        assert rig.stopped and rig.inferences == 1
        assert rig.speculator.calls == [("start", START, UTTERANCE)], \
            "the final confirming the interim keeps the speculation"


async def test_nothing_is_asked_before_the_interim_has_settled():
    rig = Rig(Incomplete)
    async with running_controller(rig.controller):
        await rig.speech()
        await asyncio.sleep(SETTLE / 3)
        await rig.interim(" " + UTTERANCE + " about")   # a lagging delta
        await asyncio.sleep(SETTLE * 2 / 3)
        assert rig.speculator.calls == [], "the window restarts at each change"
        await rig.wait(SETTLE + 0.1)
        assert rig.speculator.calls == [("start", START, UTTERANCE + " about")]


async def test_the_window_counts_from_the_interim_not_the_stop():
    """Words that stopped changing before the VAD stop are settled already: the window
    that was running before the stop is not restarted by it."""
    rig = Rig(Incomplete)
    async with running_controller(rig.controller):
        c = rig.controller
        await c.process_frame(VADUserStartedSpeakingFrame(start_secs=0.2))
        await rig.audio(400)
        await rig.interim(" " + UTTERANCE)
        await asyncio.sleep(SETTLE + 0.02)              # still "speaking" per the VAD
        assert rig.speculator.calls == [], "the caller has not stopped: nothing to ask"
        await c.process_frame(VADUserStoppedSpeakingFrame(stop_secs=ENDPOINT_STOP_SECS))
        await asyncio.sleep(0.01)
        assert rig.speculator.calls == [("start", START, UTTERANCE)]


async def test_a_changed_interim_supersedes_the_speculation_and_rearms():
    rig = Rig(Incomplete)
    async with running_controller(rig.controller):
        await rig.speech()
        await rig.wait(SETTLE + 0.1)
        assert rig.speculator.calls == [("start", START, UTTERANCE)]
        await rig.interim(" " + UTTERANCE + " about tea")
        assert rig.speculator.calls[-1] == ("cancel", "superseded"), \
            "the words moved: stop the stream now, not at the mismatch"
        await rig.interim(" " + UTTERANCE + " about tea")    # the same words again
        assert rig.speculator.calls[-1] == ("cancel", "superseded")
        await rig.wait(SETTLE + 0.1)
        assert rig.speculator.calls[-1] == ("start", START, UTTERANCE + " about tea")
        assert len(rig.speculator.calls) == 3


async def test_the_caller_resuming_cancels_the_speculation_and_the_window():
    rig = Rig(Incomplete)
    async with running_controller(rig.controller):
        await rig.speech()
        await rig.wait(SETTLE + 0.1)
        await rig.controller.process_frame(VADUserStartedSpeakingFrame(start_secs=0.2))
        assert rig.speculator.calls[-1] == ("cancel", "resumed")
    rig = Rig(Incomplete)
    async with running_controller(rig.controller):
        await rig.speech()
        await rig.controller.process_frame(VADUserStartedSpeakingFrame(start_secs=0.2))
        await asyncio.sleep(SETTLE + 0.05)
        assert rig.speculator.calls == [], "a resume inside the window asks nothing"


async def test_a_complete_verdict_speculates_nothing():
    """COMPLETE commits at once: the final trails the last interim by ~0.01 s, so a
    speculation would only race the real request."""
    rig = Rig(Complete)
    async with running_controller(rig.controller):
        await rig.speech()
        await rig.wait(SETTLE + 0.1)
        assert rig.speculator.calls == []
        await rig.final(UTTERANCE)
        assert rig.inferences == 1 and rig.speculator.calls == []


async def test_the_settled_interim_waits_for_the_bot_to_stop():
    """Over the bot the STT commits at the stop (the flush is the barge-in); the
    interruption has not reached the transport while the bot is still speaking, so the
    cut reply is not in the context. The barge-in's own final asks instead."""
    rig = Rig(Incomplete)
    async with running_controller(rig.controller):
        c = rig.controller
        await c.process_frame(BotStartedSpeakingFrame())
        await c.process_frame(VADUserStartedSpeakingFrame(start_secs=0.2))
        await rig.audio(400)
        await c.process_frame(VADUserStoppedSpeakingFrame(stop_secs=ENDPOINT_STOP_SECS))
        await rig.interim(" okay stop there")     # two words: opens the turn
        assert c._user_turn
        await rig.wait(SETTLE + 0.1)
        assert rig.speculator.calls == [], "the bot is still speaking"
        await c.process_frame(BotStoppedSpeakingFrame())
        await rig.final("Okay, stop there.")
        assert rig.speculator.calls == [
            ("start", "verdict INCOMPLETE, ceiling running", "Okay, stop there.")]


async def test_the_session_end_closes_the_speculator():
    rig = Rig(Incomplete)
    async with running_controller(rig.controller):
        await rig.speech()
        await rig.wait(SETTLE + 0.1)
        assert rig.speculator.live
    assert rig.speculator.calls[-2:] == [("cancel", "session-end"), ("close",)]
    assert rig.speculator.live is None


async def test_the_session_end_stops_a_running_window():
    rig = Rig(Incomplete)
    async with running_controller(rig.controller):
        await rig.speech()
    await asyncio.sleep(SETTLE + 0.05)
    assert rig.speculator.calls == [("close",)], "nothing asked after the hangup"


async def test_a_new_turn_cancels_a_speculation_left_from_the_last():
    """A turn that opens from a transcript with no VAD start before it (speech under
    the VAD gate) is the one shape the resume hook does not cover."""
    rig = Rig(Incomplete)
    async with running_controller(rig.controller):
        await rig.speech()
        await rig.wait(SETTLE + 0.1)
        await rig.wait(SMARTTURN_STOP_SECS + 0.1)
        await rig.final(UTTERANCE)
        assert rig.stopped and rig.speculator.live
        await rig.final("and another thing")
        assert ("cancel", "new-turn") in rig.speculator.calls


# -- the final-triggered paths the verdict hold still produces

async def test_a_final_under_the_wait_speculates_at_once():
    """A final lands with the ceiling running: the over-the-bot flush's (with the bot
    gone quiet by then), or the engine closing a segment on its own under the hold. The
    segment is closed, so there is nothing to settle."""
    rig = Rig(Incomplete)
    async with running_controller(rig.controller):
        await rig.speech()
        await rig.final(UTTERANCE)
        assert rig.inferences == 0, "INCOMPLETE: the final must not commit the turn"
        assert rig.speculator.calls == [("start", "verdict INCOMPLETE, ceiling running",
                                         UTTERANCE)]
        await rig.wait(SETTLE + 0.1)
        assert len(rig.speculator.calls) == 1, "the cancelled window asks nothing more"
        await rig.wait(SMARTTURN_STOP_SECS + 0.5)
        assert rig.stopped and rig.inferences == 1, "the ceiling still ends the turn"


async def test_a_final_that_beat_the_vad_stop_speculates_at_the_stop():
    """The engine's segmenter finalizes on shorter silences than the VAD floor, so its
    final can land BEFORE the VAD stop. The verdict is only reached at the stop; an
    INCOMPLETE one then has a finalized transcript in hand and the ceiling running --
    the exact wait the feature is for. (The STT commits the tail at that stop, so the
    stop's own close follows at once; the turn waits for the ceiling as before.)"""
    rig = Rig(Incomplete)
    async with running_controller(rig.controller):
        c = rig.controller
        await c.process_frame(VADUserStartedSpeakingFrame(start_secs=0.2))
        await rig.audio(400)
        await rig.interim(" " + UTTERANCE)
        await rig.final(UTTERANCE)
        assert rig.speculator.calls == [], "still audible: nothing yet"
        await c.process_frame(VADUserStoppedSpeakingFrame(stop_secs=ENDPOINT_STOP_SECS))
        assert rig.inferences == 0
        assert rig.speculator.calls == [
            ("start", "final before the VAD stop, verdict INCOMPLETE", UTTERANCE)]
        await rig.wait(SMARTTURN_STOP_SECS + 0.5)
        assert rig.stopped and rig.inferences == 1, "the ceiling still ends the turn"
        assert len(rig.speculator.calls) == 1, "no interim since the final: no window"


async def test_a_final_that_beat_a_complete_verdict_commits_at_the_stop_and_speculates_nothing():
    rig = Rig(Complete)
    async with running_controller(rig.controller):
        c = rig.controller
        await c.process_frame(VADUserStartedSpeakingFrame(start_secs=0.2))
        await rig.audio(400)
        await rig.interim(" " + UTTERANCE)
        await rig.final(UTTERANCE)
        await c.process_frame(VADUserStoppedSpeakingFrame(stop_secs=ENDPOINT_STOP_SECS))
        assert rig.inferences == 1, "COMPLETE at the stop, final in hand: commits now"
        assert rig.speculator.calls == []


async def test_a_final_while_the_caller_is_still_audible_speculates_nothing():
    """The engine closed a segment on its own (or the backstop did) mid-speech: more
    text is coming, so the request would be wasted."""
    rig = Rig(Incomplete)
    async with running_controller(rig.controller):
        c = rig.controller
        await c.process_frame(VADUserStartedSpeakingFrame(start_secs=0.2))
        await rig.audio(400)
        await rig.interim(" " + UTTERANCE)
        await rig.final(UTTERANCE)
        assert rig.speculator.calls == []


async def _barge_in(rig, interim, final_text):
    """The barge-in shape on this brain: the bot is speaking, the transcriber returns
    nothing until the VAD stop flushes the segment, then the interim, then the final."""
    c = rig.controller
    await c.process_frame(VADUserStartedSpeakingFrame(start_secs=0.2))
    await rig.audio(400)
    await c.process_frame(VADUserStoppedSpeakingFrame(stop_secs=ENDPOINT_STOP_SECS))
    await rig.audio(200)
    if interim is not None:
        await rig.interim(interim)
    await rig.final(final_text)


async def test_the_final_that_opens_the_turn_over_the_bot_speculates():
    """'Okay, stop.' spoken over the bot with a guard of 2 (TEAPORT_INTERRUPT_MIN_WORDS=2;
    the default is 1): the interim is one word, under the guard, so the FINAL opens the
    turn -- and broadcasts the interruption -- in the same controller call that
    speculates on it. The cut reply is not in the context yet;
    the Speculator's snapshot waits for it (CutReplyFence, test_barge_commit_order),
    so this is asked like any final under the wait, and so is the next one."""
    rig = Rig(Incomplete, min_words=2)
    async with running_controller(rig.controller):
        await rig.controller.process_frame(BotStartedSpeakingFrame())
        await _barge_in(rig, "Okay", "Okay, stop.")
        assert rig.controller._user_turn, "the final opened the turn"
        assert rig.inferences == 0, "INCOMPLETE was kept across the late start"
        assert rig.speculator.calls == [("start", "verdict INCOMPLETE, ceiling running",
                                         "Okay, stop.")]
        await rig.final("And tell me a story.")
        assert rig.speculator.calls[1:] == [
            ("cancel", "superseded"),
            ("start", "verdict INCOMPLETE, ceiling running", "Okay, stop. And tell me a story.")]


async def test_a_final_that_opens_the_turn_with_the_bot_quiet_speculates():
    """The same shape with nothing to interrupt: the context is stable, so the
    speculation is worth having."""
    rig = Rig(Incomplete)
    async with running_controller(rig.controller):
        await _barge_in(rig, None, "Okay, stop.")
        assert rig.controller._user_turn
        assert rig.speculator.calls == [("start", "verdict INCOMPLETE, ceiling running",
                                         "Okay, stop.")]


# -- with the real STT on the other side: the verdict hold still delivers these finals

class SttRig(Rig):
    """The real STT service wired to the strategy as the pipeline wires them: the VAD
    edges reach it first, its transcripts and wordless closes go down to the
    controller, the strategy's verdicts come back up to it. The service commits on the
    verdict -- the only rule it has -- so whatever speculates here does so under it."""

    def __init__(self, analyzer_cls):
        super().__init__(analyzer_cls)
        controller = self.controller

        class Stt(TeaportSTTService):
            def __init__(self):
                super().__init__(url="ws://127.0.0.1:1/none")
                self._websocket = WireRecorder()
                self.whys = []

            async def push_frame(self, frame, direction=FrameDirection.DOWNSTREAM):
                if isinstance(frame, (InterimTranscriptionFrame, TranscriptionFrame,
                                      SegmentDoneFrame, SegmentResetFrame,
                                      SttProgressFrame, SpeechDecodedFrame,
                                      NoSpeechReportFrame)):
                    await controller.process_frame(frame)

            async def stop_processing_metrics(self):
                pass

            def create_task(self, coro, name=None):
                return asyncio.get_running_loop().create_task(coro)

            async def cancel_task(self, task, timeout=None):
                task.cancel()

            async def _send_commit(self, final=True, why="other"):
                self.whys.append(why)
                await super()._send_commit(final=final, why=why)

        self.stt = Stt()

        async def verdict_up(_c, frame, direction=FrameDirection.DOWNSTREAM):
            if isinstance(frame, TurnVerdictFrame):
                await self.stt.process_frame(frame, FrameDirection.UPSTREAM)

        controller.add_event_handler("on_push_frame", verdict_up)

    async def both(self, frame):
        await self.stt.process_frame(frame, FrameDirection.DOWNSTREAM)
        await self.controller.process_frame(frame)

    async def delta(self, text):
        await self.stt._handle_message({"type": "transcription.delta", "delta": text})

    async def done(self, text, reason):
        await self.stt._handle_message({"type": "transcription.done", "text": text,
                                        "reason": reason})


async def test_with_the_real_stt_the_flush_over_the_bot_speculates_on_its_final():
    """Over the bot the STT commits at the VAD stop -- not on the verdict -- so the
    barge-in's final lands while the strategy's INCOMPLETE stands: a final under the
    wait, asked on at once. (The interim it follows opened the turn over the bot, and
    the settled-interim trigger left it alone.)"""
    rig = SttRig(Incomplete)
    async with running_controller(rig.controller):
        await rig.both(BotStartedSpeakingFrame())
        await rig.both(VADUserStartedSpeakingFrame(start_secs=0.2))
        await rig.audio(400)
        await rig.both(VADUserStoppedSpeakingFrame(stop_secs=ENDPOINT_STOP_SECS))
        assert rig.stt.whys == ["bot-speaking"], "the flush is the barge-in"
        await rig.delta(" okay stop there")
        assert rig.controller._user_turn
        await rig.wait(SETTLE + 0.1)
        assert rig.speculator.calls == []
        await rig.both(BotStoppedSpeakingFrame())
        rig.speculator.finals.append("Okay, stop there.")   # the aggregator's take
        await rig.done("Okay, stop there.", "commit")
        assert rig.inferences == 0
        assert rig.speculator.calls == [("start", "verdict INCOMPLETE, ceiling running",
                                         "Okay, stop there.")]
        assert rig.stt.whys == ["bot-speaking"], "the INCOMPLETE verdict held nothing"


async def test_with_the_real_stt_the_engines_own_close_before_the_stop_speculates_at_it():
    """The engine's segmenter closed the utterance before the VAD stop (its own close,
    marked "vad"); the stop then commits the tail at once rather than hold it, and the
    INCOMPLETE verdict reached there has the final in hand: asked on at the stop."""
    rig = SttRig(Incomplete)
    async with running_controller(rig.controller):
        await rig.both(VADUserStartedSpeakingFrame(start_secs=0.2))
        await rig.audio(400)
        await rig.delta(" " + UTTERANCE)
        rig.speculator.finals.append(UTTERANCE)
        await rig.done(UTTERANCE, "vad")
        assert rig.speculator.calls == [], "still audible"
        await rig.both(VADUserStoppedSpeakingFrame(stop_secs=ENDPOINT_STOP_SECS))
        assert rig.stt.whys == ["tail"]
        assert rig.speculator.calls == [
            ("start", "final before the VAD stop, verdict INCOMPLETE", UTTERANCE)]


async def test_with_the_real_stt_the_held_segment_speculates_on_its_settled_interim():
    """The ordinary fallthrough under the hold: the segment stays open, the interim
    settles, and the speculation is asked on it long before the ceiling's commit."""
    rig = SttRig(Incomplete)
    async with running_controller(rig.controller):
        await rig.both(VADUserStartedSpeakingFrame(start_secs=0.2))
        await rig.audio(400)
        await rig.delta(" tell me")
        await rig.both(VADUserStoppedSpeakingFrame(stop_secs=ENDPOINT_STOP_SECS))
        await rig.delta(" a story")                      # the decoder's lagging tail
        assert rig.stt.whys == [] and rig.stt._commit_pending, "held for the ceiling"
        await rig.wait(SETTLE + 0.1)
        assert rig.speculator.calls == [("start", START, UTTERANCE)]
        assert rig.stt.whys == [], "asked while the segment is still held"


async def test_a_reconnect_voids_the_interim_it_dropped():
    """The engine session goes (a reconnect, a hold) with a segment open: its words go
    with it, and no final or wordless close will come. The STT says so with a
    SegmentResetFrame; without it the strategy kept the dead interim, and the next
    INCOMPLETE stop found it "settled" long ago and asked at once on words the turn
    will never carry."""
    rig = SttRig(Incomplete)
    async with running_controller(rig.controller):
        await rig.both(VADUserStartedSpeakingFrame(start_secs=0.2))
        await rig.audio(400)
        await rig.delta(" tell me a")
        await asyncio.sleep(SETTLE + 0.02)                # "settled" well before the stop
        rig.stt._websocket = None          # the recorder has no close handshake to run
        await rig.stt._disconnect_websocket()             # the reconnect's first half
        assert rig.strategy._interim == ""
        await rig.both(VADUserStoppedSpeakingFrame(stop_secs=ENDPOINT_STOP_SECS))
        await rig.wait(SETTLE + 0.1)
        assert rig.speculator.calls == [], "nothing to ask: the words are gone"
        # The new session's words arm it as usual.
        await rig.delta(" story")
        await rig.wait(SETTLE + 0.1)
        assert rig.speculator.calls == [("start", START, "story")]


async def test_a_reset_cancels_a_speculation_asked_on_the_dropped_words():
    rig = Rig(Incomplete)
    async with running_controller(rig.controller):
        await rig.speech()
        await rig.wait(SETTLE + 0.1)
        assert rig.speculator.live == UTTERANCE
        await rig.controller.process_frame(SegmentResetFrame(stop_n=rig.strategy._stops))
        assert rig.speculator.calls[-1] == ("cancel", "segment-reset")


async def test_the_session_end_pushes_no_reset():
    """The session's end drops the open segment too, but there is no next turn to
    mislead: neither the real stop(EndFrame) nor cancel(CancelFrame) pushes a reset.
    (pipecat's own stop()/cancel() disconnect, so the flag must be up before them.)"""
    for end in (EndFrame(), CancelFrame()):
        rig = SttRig(Incomplete)
        pushed = []

        async def record(frame, direction=FrameDirection.DOWNSTREAM):
            pushed.append(frame)

        rig.stt.push_frame = record
        rig.stt._websocket = None          # the recorder has no close handshake to run
        await rig.delta(" tell me a")
        if isinstance(end, EndFrame):
            await rig.stt.stop(end)
        else:
            await rig.stt.cancel(end)
        assert not any(isinstance(f, SegmentResetFrame) for f in pushed), \
            (type(end).__name__, pushed)


async def test_a_turn_stop_forgets_the_interim():
    """A final the follow-mute dropped (the session's last line) never clears the
    interim; the turn's close does, so no later stop finds it settled."""
    from pipecat.turns.user_stop import UserTurnStoppedParams

    rig = Rig(Incomplete)
    async with running_controller(rig.controller):
        await rig.speech()
        assert rig.strategy._interim == UTTERANCE
        await rig.controller._trigger_user_turn_stop(
            None, UserTurnStoppedParams(enable_user_speaking_frames=True))
        assert not rig.controller._user_turn and rig.strategy._interim == ""


# -- with the engine's transcription report: asked when the speech is transcribed through

DECODED = "interim transcribed through, verdict INCOMPLETE"


async def test_with_the_report_the_interim_is_asked_on_when_its_speech_is_decoded():
    rig = Rig(Incomplete)
    async with running_controller(rig.controller):
        await rig.controller.process_frame(SttProgressFrame(reported=True))
        await rig.speech()
        await rig.wait(SETTLE + 0.1)
        assert rig.speculator.calls == [], "no window: the report says when"
        await rig.controller.process_frame(SpeechDecodedFrame(stop_n=1))
        assert rig.speculator.calls == [("start", DECODED, UTTERANCE)]
        await rig.controller.process_frame(SpeechDecodedFrame(stop_n=1))
        assert len(rig.speculator.calls) == 1, "the same report again asks nothing new"
        # The [SPEC] start line says which trigger fired and how long after the stop
        trigger = rig.speculator.triggers[0]
        assert trigger.startswith("trigger=report +") and "after the VAD stop" in trigger
        after = float(trigger.split("+")[1].split("s")[0])
        assert SETTLE + 0.1 <= after < SETTLE + 1.0, trigger


async def test_a_stop_with_no_report_to_come_falls_back_to_the_window():
    """The STT could not place the stop's speech end (audio passed unsent), so no
    report will speak for it (NoSpeechReportFrame): the window decides that stop --
    whether the frame lands after the verdict or before it -- and the next stop is the
    report's again."""
    for before_words in (False, True):
        rig = Rig(Incomplete)
        async with running_controller(rig.controller):
            c = rig.controller
            await c.process_frame(SttProgressFrame(reported=True))
            await c.process_frame(VADUserStartedSpeakingFrame(start_secs=0.2))
            await rig.audio(400)
            if before_words:
                await rig.interim(" " + UTTERANCE)
            await c.process_frame(VADUserStoppedSpeakingFrame(stop_secs=ENDPOINT_STOP_SECS))
            await c.process_frame(NoSpeechReportFrame(stop_n=1))
            if not before_words:
                await rig.interim(" " + UTTERANCE)       # the deltas after the stop
            await rig.wait(SETTLE + 0.1)
            assert rig.speculator.calls == [("start", START, UTTERANCE)], before_words
            assert rig.speculator.triggers[0].startswith("trigger=window +")
            # the caller goes on; their next stop is the report's again
            await c.process_frame(VADUserStartedSpeakingFrame(start_secs=0.2))
            await rig.audio(200)
            await rig.interim(" " + UTTERANCE + " please")
            await c.process_frame(VADUserStoppedSpeakingFrame(stop_secs=ENDPOINT_STOP_SECS))
            await rig.wait(SETTLE + 0.1)
            assert rig.speculator.calls[-1] == ("cancel", "resumed")
            await c.process_frame(SpeechDecodedFrame(stop_n=2))
            assert rig.speculator.calls[-1] == ("start", DECODED, UTTERANCE + " please")


async def test_no_start_while_the_deltas_are_still_catching_up():
    """After the VAD stop the engine is still working through its delay window, and its
    deltas pause longer than any window between words: live 2026-10-10, 0.23-0.56 s.
    Under the report nothing is asked in those pauses, and the speculation asked at the
    report has every word."""
    rig = Rig(Incomplete)
    async with running_controller(rig.controller):
        await rig.controller.process_frame(SttProgressFrame(reported=True))
        await rig.speech(" what time")
        for words in (" what time is", " what time is it", " what time is it in Paris"):
            await rig.wait(SETTLE * 3)                  # well past the window
            assert rig.speculator.calls == [], words
            await rig.interim(words)
        await rig.controller.process_frame(SpeechDecodedFrame(stop_n=1))
        assert rig.speculator.calls == [("start", DECODED, "what time is it in Paris")]


async def test_a_report_for_another_stop_asks_nothing():
    rig = Rig(Incomplete)
    async with running_controller(rig.controller):
        await rig.controller.process_frame(SttProgressFrame(reported=True))
        await rig.speech()                                   # VAD stop 1
        await rig.controller.process_frame(VADUserStartedSpeakingFrame(start_secs=0.2))
        await rig.audio(200)
        await rig.interim(" " + UTTERANCE + " please")
        await rig.controller.process_frame(VADUserStoppedSpeakingFrame(
            stop_secs=ENDPOINT_STOP_SECS))                   # VAD stop 2
        await rig.controller.process_frame(SpeechDecodedFrame(stop_n=1))
        assert rig.speculator.calls == [], "stop 1's speech is not stop 2's"
        await rig.controller.process_frame(SpeechDecodedFrame(stop_n=2))
        assert rig.speculator.calls == [("start", DECODED, UTTERANCE + " please")]


async def test_words_after_the_report_supersede_and_fall_back_to_the_window():
    """The speech end is Silero's: noise after it can still decode to a word. Those are
    words the report did not vouch for -- the speculation asked on the report is
    superseded, and the window decides the new words."""
    rig = Rig(Incomplete)
    async with running_controller(rig.controller):
        await rig.controller.process_frame(SttProgressFrame(reported=True))
        await rig.speech()
        await rig.controller.process_frame(SpeechDecodedFrame(stop_n=1))
        await rig.interim(" " + UTTERANCE + " uh")
        assert rig.speculator.calls[-1] == ("cancel", "superseded")
        await rig.wait(SETTLE + 0.1)
        assert rig.speculator.calls[-1] == ("start", START, UTTERANCE + " uh")


async def test_the_report_waits_for_the_verdict_and_asks_when_it_lands():
    """The report and the verdict race: the model runs in an executor, and a data frame
    is handled meanwhile. A report before the verdict is kept, and asked on only once
    the verdict is known to be INCOMPLETE -- never on a COMPLETE one."""
    import threading

    gate = threading.Event()

    class SlowIncomplete(BaseSmartTurn):
        def _predict_endpoint(self, audio_array):
            gate.wait(5)
            return {"prediction": 0, "probability": 0.02}

    class SlowComplete(BaseSmartTurn):
        def _predict_endpoint(self, audio_array):
            gate.wait(5)
            return {"prediction": 1, "probability": 0.98}

    for analyzer, asked in ((SlowIncomplete, [("start", DECODED, UTTERANCE)]),
                            (SlowComplete, [])):
        gate.clear()
        rig = Rig(analyzer)
        async with running_controller(rig.controller):
            c = rig.controller
            await c.process_frame(SttProgressFrame(reported=True))
            await c.process_frame(VADUserStartedSpeakingFrame(start_secs=0.2))
            await rig.audio(400)
            await rig.interim(" " + UTTERANCE)
            stop = asyncio.create_task(c.process_frame(
                VADUserStoppedSpeakingFrame(stop_secs=ENDPOINT_STOP_SECS)))
            await asyncio.sleep(0.05)                       # the model is running
            await c.process_frame(SpeechDecodedFrame(stop_n=1))
            assert rig.speculator.calls == [], "the verdict is not known yet"
            gate.set()
            await stop
            assert rig.speculator.calls == asked, analyzer.__name__


async def test_without_the_report_the_window_decides():
    """An engine session without the report, or the speculator set not to use it
    (TEAPORT_SPECULATE_ON_DECODE off): the settle window, and a stray report is
    ignored."""
    for reported, on_decode in ((False, True), (True, False)):
        rig = Rig(Incomplete)
        rig.speculator.on_decode = on_decode
        async with running_controller(rig.controller):
            await rig.controller.process_frame(SttProgressFrame(reported=reported))
            await rig.speech()
            await rig.controller.process_frame(SpeechDecodedFrame(stop_n=1))
            assert rig.speculator.calls == [], (reported, on_decode)
            await rig.wait(SETTLE + 0.1)
            assert rig.speculator.calls == [("start", START, UTTERANCE)], (reported, on_decode)


async def test_the_report_with_the_bot_speaking_leaves_it_to_the_barge_ins_final():
    rig = Rig(Incomplete)
    async with running_controller(rig.controller):
        await rig.controller.process_frame(SttProgressFrame(reported=True))
        await rig.controller.process_frame(BotStartedSpeakingFrame())
        await rig.speech()
        await rig.controller.process_frame(SpeechDecodedFrame(stop_n=1))
        assert rig.speculator.calls == []


async def test_with_the_real_stt_the_held_segment_speculates_when_the_engine_is_through():
    """The whole chain on the STT's clock: the session offers the report, the caller's
    last words decode after the VAD stop with pauses longer than any window, and the
    speculation is asked once -- when the engine's report passes the speech end the STT
    placed for the stop, with every word in."""
    rig = SttRig(Incomplete)
    stt = rig.stt
    stt.transcription_progress = True        # as build_agent_session sets it
    async with running_controller(rig.controller):
        await stt._handle_message({"type": "session.created", "id": "s", "created": 1,
                                   "capabilities": ["transcription.progress"]})
        await rig.both(VADUserStartedSpeakingFrame(start_secs=0.2))
        stt._sent_samples += 16000 * 2                       # 2 s of audio on the wire,
        stt._passed_samples += 16000 * 2                     # and passed down to the VAD
        await rig.audio(400)
        await rig.delta(" tell me")
        await rig.both(VADUserStoppedSpeakingFrame(stop_secs=ENDPOINT_STOP_SECS))
        assert stt._commit_pending, "held for the ceiling"
        end_ms = 2000 - int(ENDPOINT_STOP_SECS * 1000)       # where the speech ended
        await stt._handle_message({"type": "transcription.progress",
                                   "decoded_through_ms": end_ms - 400})
        await rig.wait(SETTLE * 3)
        await rig.delta(" a")
        await rig.wait(SETTLE * 3)
        await rig.delta(" story")
        await stt._handle_message({"type": "transcription.progress",
                                   "decoded_through_ms": end_ms})
        await rig.wait(SETTLE * 2)
        assert rig.speculator.calls == [], "within the margin of the speech end: not yet"
        await stt._handle_message({"type": "transcription.progress",
                                   "decoded_through_ms": end_ms + 200})
        assert rig.speculator.calls == [("start", DECODED, UTTERANCE)]
        assert stt.whys == [], "asked while the segment is still held"


# ---------------------------------------------------------------- the whole path

class TakeAtCommit(FrameProcessor):
    """Stands where the LLM service does: at the commit's LLMContextFrame it asks the
    Speculator for the stream, as BoundedOpenAILLMService.get_chat_completions does
    (that half is tested against the real service above)."""

    def __init__(self, speculator):
        super().__init__()
        self.speculator = speculator
        self.taken = []

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMContextFrame):
            adopted = await self.speculator.take(frame.context)
            self.taken.append((frame.context.messages[-1], adopted is not None))
            if adopted is not None:
                await adopted.close()
        await self.push_frame(frame, direction)


async def _over_a_pipeline(final_text):
    """VAD start, the interim (the engine's leading space and all), the VAD stop, the
    model's INCOMPLETE, silence through the settle window and the ceiling, then the
    final the ceiling's commit returns.

    Synchronised on events, not on windows (#188): the Smart Turn analyzer runs on its
    own thread (pipecat's model executor), so under load its verdict, and with it the
    speculation and the commit, can land after any fixed window of loop time. Silence
    is fed until each step is seen, bounded by STEP_LIMIT_S."""
    ceiling = 0.3
    opened = []
    analyzer = Incomplete(sample_rate=SAMPLE_RATE, params=SmartTurnParams(stop_secs=ceiling))
    strategy = LateStartTurnStopStrategy(turn_analyzer=analyzer)
    context = LLMContext([{"role": "system", "content": "be brief"}])
    pair = LLMContextAggregatorPair(
        context,
        user_params=user_aggregator_params(
            user_turn_strategies=UserTurnStrategies(
                start=[MinWordsUserTurnStartStrategy(min_words=INTERRUPT_MIN_WORDS)],
                stop=[strategy],
            ),
            user_turn_stop_timeout=3600,
        ),
    )
    llm = _llm(opened)
    speculator = Speculator(llm=llm, aggregator=pair.user())
    speculator.settle_secs = SETTLE
    strategy.speculator = speculator
    commit = TakeAtCommit(speculator)
    task = PipelineWorker(Pipeline([pair.user(), commit]), observers=[])
    started = asyncio.Event()

    @task.event_handler("on_pipeline_started")
    async def _started(_task, _frame):
        started.set()

    runner = WorkerRunner(handle_sigint=False)
    running = asyncio.create_task(runner.run(task))
    agg = pair.user()

    async def silence(secs, until=None):
        """Silence for `secs` -- or, with `until`, until it holds (at most STEP_LIMIT_S)."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + (STEP_LIMIT_S if until else secs)
        while loop.time() < deadline and not (until and until()):
            await agg.queue_frame(InputAudioRawFrame(audio=CHUNK, sample_rate=SAMPLE_RATE,
                                                     num_channels=1))
            await asyncio.sleep(CHUNK_MS / 1000)

    try:
        await asyncio.wait_for(started.wait(), STEP_LIMIT_S)
        await agg.queue_frame(VADUserStartedSpeakingFrame(start_secs=0.2))
        for _ in range(400 // CHUNK_MS):                 # the speech the analyzer judges
            await agg.queue_frame(InputAudioRawFrame(audio=CHUNK, sample_rate=SAMPLE_RATE,
                                                     num_channels=1))
        await agg.queue_frame(InterimTranscriptionFrame(" " + UTTERANCE, "u", "t", None))
        await agg.queue_frame(VADUserStoppedSpeakingFrame(stop_secs=ENDPOINT_STOP_SECS))
        # The verdict comes from the analyzer's thread, and the ceiling counts the
        # silence fed to it: fed on through a slow verdict, the ceiling would commit
        # first and this would be another scenario. So no audio until the INCOMPLETE
        # has opened the speculation (the settle window is loop time, not audio).
        loop = asyncio.get_running_loop()
        deadline = loop.time() + STEP_LIMIT_S
        while not opened and loop.time() < deadline:
            await asyncio.sleep(CHUNK_MS / 1000)
        assert len(opened) == 1 and speculator.text == UTTERANCE, (opened, speculator.text)
        assert opened[0].messages == [{"role": "system", "content": "be brief"},
                                      {"role": "user", "content": UTTERANCE}]
        await silence(ceiling + 0.1)
        assert not commit.taken, "the ceiling waits for the final its commit returns"
        await agg.queue_frame(TranscriptionFrame(final_text, "u", "t", None, finalized=True))
        await silence(0.1, until=lambda: commit.taken)
        assert len(commit.taken) == 1, commit.taken
        return commit.taken[0], speculator, opened
    finally:
        await task.cancel()
        await running


async def test_over_a_pipeline_the_final_equal_to_the_interim_is_a_hit():
    (message, adopted), speculator, opened = await _over_a_pipeline(UTTERANCE)
    assert message == {"role": "user", "content": UTTERANCE}
    assert adopted and speculator.hits == 1 and speculator.misses == 0
    assert len(opened) == 1, "the commit opened nothing of its own"


async def test_over_a_pipeline_a_final_with_other_punctuation_is_a_miss():
    (message, adopted), speculator, opened = await _over_a_pipeline("Tell me a story.")
    assert message == {"role": "user", "content": "Tell me a story."}
    assert not adopted and speculator.hits == 0 and speculator.misses == 1


# ---------------------------------------------------------------- #119: what a restart says

# The prefix every [SPEC] miss line had before #119, which is what the journal is read
# for on the box (by hand, or with ad-hoc scripts): the new fields only follow it.
_MISS_SHAPE = re.compile(r"\[SPEC\] miss reason=(\S+(?: \(\w+\))?) (?:after \d+\.\d\ds )?"
                         r".+ hits=\d+ misses=\d+(?P<fields>(?: \S+)*)$")


def _miss(lines, reason):
    """The one [SPEC] miss line among `lines`, checked against the old shape, with
    `reason`; returns the fields after the tally."""
    misses = [line for line in lines if line.startswith("[SPEC] miss")]
    assert len(misses) == 1, lines
    shape = _MISS_SHAPE.match(misses[0])
    assert shape is not None, misses[0]
    assert shape.group(1) == reason, (reason, misses[0])
    return shape.group("fields").strip()


async def test_a_restart_names_the_clause_that_failed():
    """start()'s already-asked check has five clauses. A restart used to say
    "superseded" whichever failed, so the final confirming the interim word for word
    and restarted for another reason read, in a line that shows 40 characters at most,
    like one with new words (live 2026-10-10). Now every failed clause is named, with
    where it failed -- lengths, the first index, the role of the message there, no
    words -- and for the same words the reason is the miss the old stream would have
    been at the commit."""
    words = "what time is it"
    # Other words: "superseded", as ever, and where they part.
    ctx, agg, llm, spec, opened = _rig(parts=())
    await spec.start(words)
    await _settle()
    with _SpecLines() as journal:
        await spec.start(words + "?")
    assert _miss(journal.lines, "superseded") == "differs=text chars=15->16 text-at=15"
    await spec.close()
    # The same words on a context a note has joined since: ctx-changed, and which message.
    ctx, agg, llm, spec, opened = _rig(parts=())
    await spec.start(words)
    await _settle()
    ctx.add_message(dict(_NOTE))
    with _SpecLines() as journal:
        await spec.start(words)
    assert (_miss(journal.lines, "ctx-changed")
            == "differs=context chars=15->15 msgs=1->2 msg-at=1:system")
    await _settle()
    assert len(opened) == 2, "the restart is still made: the old snapshot lacks the note"
    await spec.close()
    # ... and the tools replaced (LLMSetToolsFrame gives the context a new object).
    ctx, agg, llm, spec, opened = _rig(parts=())
    await spec.start(words)
    await _settle()
    ctx.set_tools(ToolsSchema(standard_tools=[FunctionSchema(
        name="clock", description="the time", properties={}, required=[])]))
    with _SpecLines() as journal:
        await spec.start(words)
    assert _miss(journal.lines, "tools-changed") == "differs=tools chars=15->15"
    await spec.close()
    # A stream that failed, or ended with nothing in it: take() would only miss it.
    ctx, agg, llm, spec, opened = _rig(parts=(), fail=True)
    await spec.start(words)
    await _settle()
    llm._open_stream = _llm(opened)._open_stream  # the provider is back
    with _SpecLines() as journal:
        await spec.start(words)
    assert _miss(journal.lines, "spec-failed (RuntimeError)") == "differs=failed chars=15->15"
    await _settle()
    spec._current._stream.end()
    await _settle()
    with _SpecLines() as journal:
        await spec.start(words)
    assert _miss(journal.lines, "empty") == "differs=empty chars=15->15"
    await spec.close()
    # Kept: nothing said at all.
    ctx, agg, llm, spec, opened = _rig(parts=())
    await spec.start(words)
    await _settle()
    with _SpecLines() as journal:
        assert await spec.start(" " + words + " ")
    assert journal.lines == [] and len(opened) == 1
    await spec.close()


async def test_a_miss_at_the_commit_names_what_moved():
    """take()'s ctx-changed and text-differs lines carry the same fields: which message
    moved, or where the words part."""
    ctx, agg, llm, spec, opened = _rig(parts=())
    spec._pending = lambda: [_NOTE]
    await spec.start("what do I like")
    await _settle()
    ctx.add_message(dict(_FRESHER))
    ctx.add_message({"role": "user", "content": "what do I like"})
    with _SpecLines() as journal:
        await llm.get_chat_completions(ctx)
    assert (_miss(journal.lines, "ctx-changed")
            == "chars=14->14 msgs=2->2 msg-at=1:system"), journal.lines
    ctx, agg, llm, spec, opened = _rig(parts=())
    await spec.start("so what time")
    await _settle()
    ctx.add_message({"role": "user", "content": " so, what time "})
    with _SpecLines() as journal:
        await llm.get_chat_completions(ctx)
    assert _miss(journal.lines, "text-differs") == "chars=12->13 text-at=2", journal.lines


ASKED = "What year was the Ford Motor Company founded?"   # 2026-10-10's words
RECALLED = "the user collects old Fords"


async def _report_then_the_engines_own_close(*, landed="never"):
    """#119's shape, live 2026-10-10, over a real pipeline with MemoryRecall above the
    aggregator as agent_session places it, in the journal's order: an interim opens the
    turn and fires a memory search; the VAD stop is judged INCOMPLETE; the interim that
    lands after it has grown enough to fire the search again (23.042, 0.58 s after the
    stop); the engine's report (SpeechDecodedFrame) asks the speculation. Then the engine closes the segment on its own with the same words: a
    final stamped NO_STOP (stt.py _close), which pays no stop, so the turn stays open
    and the final-triggered path asks again (_maybe_speculate). Then the ceiling, and
    the wordless close its commit returns, stamped with the stop, ends the turn.

    `landed`: when the search returns its hit -- "never", "first" (before the report's
    start, so its note is in that snapshot) or "between" (after it, before the final,
    which injects it). Returns the [SPEC] and MemoryRecall lines, the commit's
    (message, adopted), the Speculator, the requests opened and the starts made."""
    ceiling = 0.3
    opened, starts, lines = [], [], []
    go = asyncio.Event()

    async def search(query, max_results=3):
        await go.wait()
        return [RECALLED]

    analyzer = Incomplete(sample_rate=SAMPLE_RATE, params=SmartTurnParams(stop_secs=ceiling))
    strategy = LateStartTurnStopStrategy(turn_analyzer=analyzer)
    context = LLMContext([{"role": "system", "content": "be brief"}])
    pair = LLMContextAggregatorPair(
        context,
        user_params=user_aggregator_params(
            user_turn_strategies=UserTurnStrategies(
                start=[MinWordsUserTurnStartStrategy(min_words=INTERRUPT_MIN_WORDS)],
                stop=[strategy],
            ),
            user_turn_stop_timeout=3600,
        ),
    )
    recall = MemoryRecall(context)
    speculator = Speculator(llm=_llm(opened), aggregator=pair.user(),
                            pending=recall.pending_messages)
    speculator.on_decode = True
    real_start = speculator.start

    async def start(text, why="", **kwargs):
        kept = speculator._current
        asked = await real_start(text, why, **kwargs)
        starts.append((why, asked, kept is not None and speculator._current is kept))
        return asked

    speculator.start = start
    strategy.speculator = speculator
    commit = TakeAtCommit(speculator)
    task = PipelineWorker(Pipeline([recall, pair.user(), commit]), observers=[])
    started = asyncio.Event()

    @task.event_handler("on_pipeline_started")
    async def _started(_task, _frame):
        started.set()

    sink = logger.add(lambda m: lines.append(m.record["message"]),
                      filter=lambda r: r["message"].startswith(("[SPEC]", "MemoryRecall")),
                      format="{message}")
    real_search, recall_mod.memory_search = recall_mod.memory_search, search
    running = asyncio.create_task(WorkerRunner(handle_sigint=False).run(task))
    loop = asyncio.get_running_loop()

    async def until(holds, audio=False):
        """Until `holds` (at most STEP_LIMIT_S), with silence flowing if `audio`."""
        deadline = loop.time() + STEP_LIMIT_S
        while not holds() and loop.time() < deadline:
            if audio:
                await recall.queue_frame(InputAudioRawFrame(
                    audio=CHUNK, sample_rate=SAMPLE_RATE, num_channels=1))
            await asyncio.sleep(CHUNK_MS / 1000)
        assert holds(), "a step did not happen within the limit"

    try:
        await asyncio.wait_for(started.wait(), STEP_LIMIT_S)
        await recall.queue_frame(SttProgressFrame(reported=True))
        await recall.queue_frame(VADUserStartedSpeakingFrame(start_secs=0.2))
        for _ in range(400 // CHUNK_MS):
            await recall.queue_frame(InputAudioRawFrame(audio=CHUNK, sample_rate=SAMPLE_RATE,
                                                        num_channels=1))
        await recall.queue_frame(InterimTranscriptionFrame(" What year was", "u", "t", None))
        await until(lambda: recall._inflight is not None)          # the first search
        await recall.queue_frame(VADUserStoppedSpeakingFrame(stop_secs=ENDPOINT_STOP_SECS))
        # No audio until the report has asked (see _over_a_pipeline): the ceiling counts it.
        await until(lambda: strategy._incomplete_n == 1)
        # The decoder's lagging tail, after the stop: 44 characters re-fire the search
        # (cancelling the first), the question mark does not.
        await recall.queue_frame(InterimTranscriptionFrame(" " + ASKED[:-1], "u", "t", None))
        await until(lambda: recall._fired_len == len(ASKED) - 1)
        await recall.queue_frame(InterimTranscriptionFrame(" " + ASKED, "u", "t", None))
        await until(lambda: strategy._interim == ASKED)
        if landed == "first":
            go.set()
            await until(lambda: recall.pending_messages())
        await recall.queue_frame(SpeechDecodedFrame(stop_n=1))
        await until(lambda: len(opened) == 1)
        if landed == "between":
            go.set()
            await until(lambda: recall.pending_messages())
        await recall.queue_frame(FinalTranscriptionFrame(ASKED, "u", "t", finalized=True,
                                                         stop_n=NO_STOP))
        await until(lambda: len(starts) == 2)
        await until(lambda: strategy._turn_complete, audio=True)   # the ceiling
        assert not commit.taken, "the engine's own close paid no stop: the turn waits"
        await recall.queue_frame(SegmentDoneFrame(stop_n=1))       # the ceiling's commit
        await until(lambda: commit.taken, audio=True)
        assert len(commit.taken) == 1, commit.taken
        return lines, commit.taken[0], speculator, opened, starts
    finally:
        await task.cancel()
        await running
        recall_mod.memory_search = real_search
        logger.remove(sink)


REPORTED = "interim transcribed through, verdict INCOMPLETE"
CONFIRMED = "verdict INCOMPLETE, ceiling running"


async def test_the_engines_own_close_with_the_same_words_keeps_the_reports_stream():
    """Nothing written between the two starts: the final's start keeps the stream, and
    the commit adopts the request the report opened -- the head start kept."""
    for landed in ("never", "first"):
        lines, (message, adopted), speculator, opened, starts = \
            await _report_then_the_engines_own_close(landed=landed)
        assert [(why, kept) for why, _, kept in starts] == [(REPORTED, False),
                                                            (CONFIRMED, True)], starts
        assert message == {"role": "user", "content": ASKED}
        assert adopted and len(opened) == 1 and speculator.misses == 0, (landed, lines)
        # A hit before the report's start is in its snapshot, where the final puts it.
        assert (any(m.get("content", "").endswith(RECALLED) for m in opened[0].messages)
                == (landed == "first")), opened[0].messages


async def test_a_memory_hit_landing_between_the_starts_fails_the_context_clause():
    """The search fired on the interim returns after the report's start and before the
    final: the final injects its note (and says so), and the final's start finds the
    same words on a context that has moved. That is the context clause, at the note --
    a restart the commit would have needed (the old snapshot lacks the note), so it is
    made, and named."""
    lines, (message, adopted), speculator, opened, starts = \
        await _report_then_the_engines_own_close(landed="between")
    assert [(why, asked, kept) for why, asked, kept in starts] == [
        (REPORTED, True, False), (CONFIRMED, True, False)], starts
    assert "MemoryRecall injected 1 snippet(s)" in lines, lines
    assert (_miss(lines, "ctx-changed")
            == "differs=context chars=45->45 msgs=1->2 msg-at=1:system"), lines
    assert adopted and len(opened) == 2 and speculator.hits == 1, lines
    assert opened[1].messages[1]["content"].endswith(RECALLED)


async def test_a_cut_reconciled_between_the_starts_fails_the_context_clause():
    """HeardContextCorrector's pass before the final's snapshot (reconcile_for_snapshot)
    consumes a cut that landed on the ledger after the report's: a note added ("note"
    mode), or the cut reply rewritten to what was heard ("truncate": only a reply
    committed since its last pass, which here is the reply itself landing between). The
    words are the same and the context clause fails at that message; the commit's own
    pass changes nothing more, so the restarted request is adopted."""
    reply, heard = "Ford was founded in 1903 by Henry Ford and twelve investors.", \
        "Ford was founded in 1903"
    for mode, moved in (("note", "msgs=3->4 msg-at=3:system"),
                        ("truncate", "msgs=2->3 msg-at=2:assistant")):
        ctx, agg, llm, spec, opened = _rig(parts=())
        ctx.add_message({"role": "user", "content": "tell me about Ford"})
        if mode == "note":
            ctx.add_message({"role": "assistant", "content": reply})
        ledger = SimpleNamespace(events=[])
        corrector = HeardContextCorrector(ledger, ctx, mode=mode)
        spec._before_snapshot = corrector.reconcile_for_snapshot
        await spec.start(ASKED)
        await _settle()
        if mode == "truncate":
            ctx.add_message({"role": "assistant", "content": reply})
        ledger.events.append(Utterance(speaker="assistant", text=reply, t_start=0.0,
                                       t_end=1.0, interrupted=True, heard_fraction=0.4,
                                       heard_text=heard))
        with _SpecLines() as journal:
            assert await spec.start(ASKED)
        assert (_miss(journal.lines, "ctx-changed")
                == f"differs=context chars=45->45 {moved}"), (mode, journal.lines)
        await _settle()
        corrector._reconcile()                      # the commit's pass: nothing left to do
        ctx.add_message({"role": "user", "content": ASKED})
        out = await llm.get_chat_completions(ctx)
        assert spec.hits == 1 and spec.misses == 1 and len(opened) == 2, mode
        await out.close()


def main():
    tests = [v for k, v in sorted(globals().items())
             if k.startswith("test_") and asyncio.iscoroutinefunction(v)]

    async def run():
        for fn in tests:
            await fn()
            print(f"  ok {fn.__name__}")
    asyncio.run(run())


if __name__ == "__main__":
    main()
    print("ALL PASS")
