#
# Barge-in judge (barge_pause.BargeInJudgeGate, #224): words over a reply -- paused for
# their sound, or by the words themselves -- are shown to a one-word judge before they
# start the turn. CONTINUE drops them and the
# reply resumes as it does for a cough; STOP, ANSWER or no verdict lets them on as they
# came, and the turn starts as it always did, that much later.
#
# The gate runs in a real pipeline between two taps, with the session's real start
# strategy deciding which words it judges and a scripted judge. The ledger's view of the
# paused reply is read off the same SIP rig test_barge_pause drives.
#
# All utterances are synthetic.
#
# Run: python test_barge_judge.py   (or via pytest test_suite.py)
#
import asyncio
import inspect
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pinned_pipecat import require_pinned  # noqa: E402

require_pinned()

from pipecat.frames.frames import (  # noqa: E402
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    InterimTranscriptionFrame,
    InterruptionFrame,
    TranscriptionFrame,
    TTSAudioRawFrame,
    TTSSpeakFrame,
    TTSStartedFrame,
    TTSStoppedFrame,
    TTSTextFrame,
    UserStartedSpeakingFrame,
)
from pipecat.pipeline.pipeline import Pipeline  # noqa: E402
from pipecat.workers.runner import WorkerRunner  # noqa: E402
from pipecat.pipeline.worker import PipelineWorker  # noqa: E402
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor  # noqa: E402

from teaport_brain import barge_pause  # noqa: E402
from teaport_brain.barge_pause import (  # noqa: E402
    ANSWER,
    CONTINUE,
    STOP,
    BargeInJudgeGate,
    PauseAwareMinWordsStrategy,
    PlayoutPauseFrame,
    judge_messages,
    judge_verdict,
)
from teaport_brain.endpointing import SegmentDoneFrame, SpeechHeardFrame  # noqa: E402
from teaport_brain.stt import FinalTranscriptionFrame  # noqa: E402

import test_post_tool_under_speech as post_tool  # noqa: E402
from test_barge_pause import (  # noqa: E402
    CHUNK_S,
    N_CHUNKS,
    RESUME_S,
    SR,
    STARTUP_S,
    WORDS,
    Rig,
    Tap,
    _at,
    _pauser_rig,
    _pcm,
)

WAIT_S = 0.3


def interim(text):
    return InterimTranscriptionFrame(text, "u", "t")


def final(text, stop_n=3):
    return FinalTranscriptionFrame(text, "u", "t", finalized=True, stop_n=stop_n)


class _Judge:
    """Scripted verdicts by the words asked on, each after `delay`."""

    def __init__(self, verdicts, delay=0.05):
        self.verdicts = verdicts
        self.delay = delay
        self.asked = []

    async def __call__(self, said):
        self.asked.append(said)
        await asyncio.sleep(self.delay)
        return self.verdicts.get(said)


def _gate(strategy, judge, **kw):
    """The gate with as much of `kw` as it takes: these tests run against an older one
    (barge_pause.py checked out from before a fix) and fail there on what it does."""
    takes = inspect.signature(BargeInJudgeGate.__init__).parameters
    return BargeInJudgeGate(strategy, judge, **{k: v for k, v in kw.items() if k in takes})


class GateRig:
    """top -> gate -> bottom, the start strategy fed the bot's state by hand."""

    def __init__(self, judge, *, paused=True, min_words=1, wait=WAIT_S, pause=None):
        self.strategy = PauseAwareMinWordsStrategy(min_words=min_words)
        self.holds = []
        self.judge = judge
        self.gate = _gate(self.strategy, judge, hold_resume=self.holds.append,
                          pause=pause, wait_secs=wait)
        self.top, self.bottom = Tap(), Tap()
        self.task = PipelineWorker(Pipeline([self.top, self.gate, self.bottom]),
                                 cancel_on_idle_timeout=False)
        self._paused = paused

    async def __aenter__(self):
        self._run = asyncio.create_task(WorkerRunner(handle_sigint=False).run(self.task))
        await asyncio.sleep(STARTUP_S)
        await self.strategy.process_frame(BotStartedSpeakingFrame())
        if self._paused:
            await self.strategy.process_frame(PlayoutPauseFrame(paused=True))
        return self

    async def __aexit__(self, *exc):
        await self.task.cancel()
        await self._run

    def out(self):
        """What reached the aggregator's side: (kind, text or stop_n)."""
        got = []
        for _, d, f in self.bottom.frames:
            if d != FrameDirection.DOWNSTREAM:
                continue
            if isinstance(f, InterimTranscriptionFrame):
                got.append(("interim", f.text))
            elif isinstance(f, TranscriptionFrame):
                got.append(("final", f.text))
            elif isinstance(f, SegmentDoneFrame):
                got.append(("close", f.stop_n))
        return got


async def test_a_backchannel_is_dropped_and_its_final_becomes_a_wordless_close():
    judge = _Judge({"Okay": CONTINUE})
    async with GateRig(judge) as rig:
        await rig.task.queue_frames([interim("Okay"), final("Okay.")])
        await asyncio.sleep(0.25)
        assert judge.asked == ["Okay"], judge.asked
        assert rig.out() == [("close", 3)], (
            f"{rig.out()}: CONTINUE must keep the words from the turn strategies, and "
            "the close must still reach the stop strategy, stamped as the final was")
        assert rig.holds == [True, False], rig.holds
        assert rig.gate.verdicts[CONTINUE] == 1


async def test_a_final_after_the_verdict_is_not_asked_again_nor_cuts_the_resumed_reply():
    judge = _Judge({"Okay": CONTINUE})
    async with GateRig(judge) as rig:
        await rig.task.queue_frame(interim("Okay"))
        await asyncio.sleep(0.15)
        # The verdict resumed the reply; its final comes after that.
        await rig.strategy.process_frame(PlayoutPauseFrame(paused=False))
        await rig.task.queue_frame(PlayoutPauseFrame(paused=False),
                                   FrameDirection.UPSTREAM)
        await rig.task.queue_frame(final("Okay."))
        await asyncio.sleep(0.15)
        assert judge.asked == ["Okay"]
        assert rig.out() == [("close", 3)], rig.out()


async def test_a_question_is_let_on_unchanged_once_judged():
    judge = _Judge({"Wait, what?": ANSWER}, delay=0.1)
    async with GateRig(judge) as rig:
        t0 = time.monotonic()
        await rig.task.queue_frames([interim("Wait, what?"), final("Wait, what?")])
        await asyncio.sleep(0.03)
        assert rig.out() == [], "held while the judge decides"
        await asyncio.sleep(0.2)
        assert rig.out() == [("interim", "Wait, what?"), ("final", "Wait, what?")], rig.out()
        let_on = next(t for t, d, f in rig.bottom.frames
                      if isinstance(f, InterimTranscriptionFrame))
        assert let_on - t0 >= 0.1, "let on before the verdict"
        assert rig.holds == [True, False]


async def test_a_stop_verdict_lets_the_words_on_too():
    judge = _Judge({"That's enough for now": STOP})
    async with GateRig(judge) as rig:
        await rig.task.queue_frame(final("That's enough for now"))
        await asyncio.sleep(0.2)
        assert rig.out() == [("final", "That's enough for now")], rig.out()


async def test_words_that_grow_while_judged_are_asked_on_whole():
    judge = _Judge({"Okay": CONTINUE, "Okay, and then what?": ANSWER}, delay=0.1)
    async with GateRig(judge, wait=0.6) as rig:
        await rig.task.queue_frame(interim("Okay"))
        await asyncio.sleep(0.03)
        await rig.task.queue_frames([interim("Okay, and then what?"),
                                     final("Okay, and then what?")])
        await asyncio.sleep(0.35)
        assert judge.asked == ["Okay", "Okay, and then what?"], judge.asked
        assert [k for k, _ in rig.out()] == ["interim", "interim", "final"], rig.out()


async def test_a_stop_word_while_judging_takes_the_turn_at_once():
    judge = _Judge({"Okay": CONTINUE}, delay=0.25)
    async with GateRig(judge) as rig:
        await rig.task.queue_frame(interim("Okay"))
        await asyncio.sleep(0.03)
        await rig.task.queue_frame(final("Stop.", stop_n=4))
        await asyncio.sleep(0.05)
        assert rig.out() == [("interim", "Okay"), ("final", "Stop.")], (
            f"{rig.out()}: a stop must not wait on a verdict for the words before it")
        assert rig.holds == [True, False], rig.holds
        await asyncio.sleep(0.3)
        assert judge.asked == ["Okay"] and len(rig.out()) == 2, "its verdict is dropped"


async def test_words_that_keep_growing_are_not_cut_while_each_verdict_is_in_time():
    words = ["Yeah", "Yeah, now", "Yeah, now you", "Yeah, now you found it"]
    judge = _Judge({w: CONTINUE for w in words}, delay=0.2)
    async with GateRig(judge) as rig:
        for w in words:
            await rig.task.queue_frame(interim(w))
            await asyncio.sleep(0.15)
        await asyncio.sleep(0.4)
        assert judge.asked == words, judge.asked
        assert rig.out() == [] and rig.gate.verdicts[None] == 0, (
            f"{rig.out()}: four quick CONTINUEs over {0.15 * len(words) + 0.2:.1f}s, past "
            f"one {WAIT_S}s wait in all -- a caller still talking is not a slow judge")


async def test_words_whose_segment_closed_empty_do_not_swallow_a_later_utterance():
    judge = _Judge({"Okay sure": CONTINUE})
    async with GateRig(judge) as rig:
        await rig.task.queue_frames([interim("Okay sure"), SegmentDoneFrame(stop_n=3)])
        await asyncio.sleep(0.15)
        assert rig.out() == [("close", 3)], rig.out()
        await rig.strategy.process_frame(BotStoppedSpeakingFrame())
        await rig.task.queue_frame(BotStoppedSpeakingFrame(), FrameDirection.UPSTREAM)
        await rig.task.queue_frame(final("Okay, sure.", stop_n=4))
        await asyncio.sleep(0.1)
        assert rig.out() == [("close", 3), ("final", "Okay, sure.")], (
            f"{rig.out()}: the judged segment had ended without a final; these words are "
            "a new utterance to a silent bot")


async def test_held_segments_are_judged_together_and_the_open_one_closes_on_its_final():
    judge = _Judge({"Okay": CONTINUE, "Okay. so": CONTINUE}, delay=0.1)
    async with GateRig(judge, wait=0.6) as rig:
        await rig.task.queue_frame(interim("Okay"))
        await asyncio.sleep(0.03)
        await rig.task.queue_frames([final("Okay.", stop_n=3), interim("so")])
        await asyncio.sleep(0.3)
        assert judge.asked == ["Okay", "Okay. so"], (
            f"{judge.asked}: asked again on every held word, not the newest segment's")
        await rig.task.queue_frame(final("So.", stop_n=4))
        await asyncio.sleep(0.1)
        assert judge.asked == ["Okay", "Okay. so"], "the open segment's final: no third ask"
        assert rig.out() == [("close", 3), ("close", 4)], rig.out()


async def test_a_backchannels_final_after_the_reply_ended_is_still_its_close():
    judge = _Judge({"Okay sure": CONTINUE})
    async with GateRig(judge) as rig:
        await rig.task.queue_frame(interim("Okay sure"))
        await asyncio.sleep(0.15)
        await rig.strategy.process_frame(BotStoppedSpeakingFrame())
        await rig.task.queue_frame(BotStoppedSpeakingFrame(), FrameDirection.UPSTREAM)
        await rig.task.queue_frame(final("Okay, sure."))
        await asyncio.sleep(0.1)
        assert rig.out() == [("close", 3)], (
            f"{rig.out()}: the reply ending must not turn the backchannel into a turn")


async def test_words_of_an_open_user_turn_are_not_judged():
    judge = _Judge({})
    async with GateRig(judge) as rig:
        await rig.task.queue_frame(UserStartedSpeakingFrame(), FrameDirection.UPSTREAM)
        await asyncio.sleep(0.05)
        await rig.task.queue_frame(final("Okay."))
        await asyncio.sleep(0.05)
        assert rig.out() == [("final", "Okay.")] and judge.asked == []


async def test_no_verdict_in_time_lets_the_words_on():
    judge = _Judge({"Mm-hmm": CONTINUE}, delay=WAIT_S + 0.3)
    async with GateRig(judge) as rig:
        await rig.task.queue_frame(final("Mm-hmm"))
        await asyncio.sleep(WAIT_S + 0.15)
        assert rig.out() == [("final", "Mm-hmm")], (
            "a slow judge must fall back to the rule as it was, not stall the pause")
        assert rig.gate.verdicts[None] == 1


async def test_a_failing_judge_lets_the_words_on():
    async def broken(_said):
        raise RuntimeError("403 key limit")

    async with GateRig(broken) as rig:
        await rig.task.queue_frame(final("Right."))
        await asyncio.sleep(0.1)
        assert rig.out() == [("final", "Right.")], rig.out()


class _Pause:
    """The pauser's pause_for_words, scripted: `can` pause or not; asked how often."""

    def __init__(self, can=True):
        self.can, self.asked = can, 0

    async def __call__(self):
        self.asked += 1
        return "now" if self.can else ""


async def test_stop_words_and_words_nothing_pauses_for_are_not_judged():
    judge = _Judge({})
    for paused in (True, False):
        pause = _Pause()
        async with GateRig(judge, paused=paused, pause=pause) as rig:
            await rig.task.queue_frame(final("Stop."))
            await asyncio.sleep(0.05)
            assert rig.out() == [("final", "Stop.")], "a stop word must not wait on the judge"
            assert pause.asked == 0
    # The reply's last half second, the unpausable call question: the pauser declines.
    pause = _Pause(can=False)
    async with GateRig(judge, paused=False, pause=pause) as rig:
        await rig.task.queue_frame(final("Yes."))
        await asyncio.sleep(0.05)
        assert rig.out() == [("final", "Yes.")] and pause.asked == 1 and rig.holds == []
    # An open turn's words are its own, and a silent bot has nothing to pause.
    pause = _Pause()
    async with GateRig(judge, paused=False, pause=pause) as rig:
        await rig.task.queue_frame(UserStartedSpeakingFrame(), FrameDirection.UPSTREAM)
        await asyncio.sleep(0.05)
        await rig.task.queue_frame(final("Okay."))
        await asyncio.sleep(0.05)
        assert rig.out() == [("final", "Okay.")] and pause.asked == 0
    async with GateRig(judge, paused=False, pause=pause) as rig:
        await rig.strategy.process_frame(BotStoppedSpeakingFrame())
        await rig.task.queue_frame(final("Okay."))
        await asyncio.sleep(0.05)
        assert rig.out() == [("final", "Okay.")] and pause.asked == 0
    assert judge.asked == []


async def test_words_held_before_the_pauses_notice_comes_stay_held():
    # The transport's notice of the pause climbs the pipeline after the words asked for it:
    # until it has, the strategy says "not paused". More words then are not words over a
    # finished reply, and an earlier pause's resume, still on its way up, is not this one's.
    judge = _Judge({"Okay": CONTINUE, "Okay sure": CONTINUE}, delay=0.15)
    async with GateRig(judge, paused=False, pause=_Pause(), wait=0.6) as rig:
        await rig.task.queue_frame(interim("Okay"))
        await asyncio.sleep(0.03)
        await rig.task.queue_frame(PlayoutPauseFrame(paused=False), FrameDirection.UPSTREAM)
        await asyncio.sleep(0.03)
        await rig.task.queue_frame(interim("Okay sure"))
        await asyncio.sleep(0.4)
        assert rig.out() == [] and judge.asked == ["Okay", "Okay sure"], (
            rig.out(), judge.asked)
        assert rig.holds == [True, False], rig.holds
    # Its own resume (the cap's), after its own notice, does let them on.
    judge = _Judge({"Okay": CONTINUE}, delay=0.25)
    async with GateRig(judge, paused=False, pause=_Pause(), wait=0.6) as rig:
        await rig.task.queue_frame(interim("Okay"))
        await asyncio.sleep(0.03)
        for paused in (True, False):
            await rig.task.queue_frame(PlayoutPauseFrame(paused=paused),
                                       FrameDirection.UPSTREAM)
        await asyncio.sleep(0.05)
        assert rig.out() == [("interim", "Okay")] and rig.holds == [True, False], rig.out()


async def test_words_as_the_window_resumes_the_reply_pause_it_again():
    # The quiet window has resumed the reply and its notice is still climbing: the strategy
    # says "paused", and the notice then let the words just held go on, unjudged.
    judge = _Judge({"Okay": CONTINUE}, delay=0.15)
    pause = _Pause()
    async with GateRig(judge, pause=pause) as rig:
        await rig.task.queue_frame(interim("Okay"))
        await asyncio.sleep(0.03)
        for paused in (False, True):
            await rig.task.queue_frame(PlayoutPauseFrame(paused=paused),
                                       FrameDirection.UPSTREAM)
        await asyncio.sleep(0.3)
        assert rig.out() == [] and rig.holds == [True, False], (rig.out(), rig.holds)


class _Aggregator(FrameProcessor):
    """The user aggregator's part here, in its order: a frame goes on first, then the
    strategy reads it; a turn it starts interrupts."""

    def __init__(self, strategy):
        super().__init__()
        self.strategy, self.turns = strategy, 0
        strategy.add_event_handler("on_user_turn_started", self._started)

    async def _started(self, *_a, **_k):
        self.turns += 1
        await self.strategy.handle_user_turn_started()
        await self.broadcast_interruption()

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)
        await self.strategy.process_frame(frame)


class SessionRig(Rig):
    """Rig with the judge's gate and the start strategy above its pauser, wired as a
    session is: words in at the top, one reply playing on the real SIP output."""

    def __init__(self, judge, max_secs=3.0):
        super().__init__()
        p = self.pauser = barge_pause.BargeInPauser(self.out, resume_secs=RESUME_S,
                                                    max_secs=max_secs)
        self.call_out = False           # a tool call waits for its result
        self.strategy = PauseAwareMinWordsStrategy(
            min_words=1, on_final_without_turn=p.on_final_without_turn,
            on_speech_heard=p.on_speech_heard)
        self.gate = _gate(
            self.strategy, judge, pause=getattr(p, "pause_for_words", None),
            hold_resume=lambda on: p.hold_resume(on, words=True), tool_line=self._tool_line)
        p.tool_line = self._tool_line
        p.on_words_capped = getattr(self.gate, "pause_capped", None)
        self.agg = _Aggregator(self.strategy)
        self.task = PipelineWorker(
            Pipeline([self.top, self.gate, self.agg, p, self.out, self.bottom]),
            observers=[self.ledger], cancel_on_idle_timeout=False)


    def _tool_line(self):
        return self.call_out and self.ledger.filler_playing()

    async def say(self, secs, filler=False):
        """`secs` of one line, fully synthesized: a reply's, or a filler's."""
        started = TTSStartedFrame(context_id="s")
        started.append_to_context = not filler
        word = TTSTextFrame("Checking.", aggregated_by="word", context_id="s")
        word.append_to_context = not filler
        n = round(secs / CHUNK_S)
        await self.task.queue_frames(
            [started, word]
            + [TTSAudioRawFrame(_pcm(i % 200), SR, 1, context_id="s") for i in range(n)]
            + [TTSStoppedFrame(context_id="s")])
        while not self.wire.times:
            await asyncio.sleep(0.002)
        self.t0 = self.wire.times[0]


async def test_a_continue_after_the_reply_would_be_over_leaves_the_answer_its_turn():
    # "Yes." near the end of a 2 s reply that asks something; the judge's CONTINUE comes
    # once the reply would have ended without the pause. Dropped then, the answer was
    # lost. Paused by the word, and by its sound; and in time, a CONTINUE still holds.
    for onset, at, delay, turns in ((None, 1.3, 0.9, 1), (1.2, 1.6, 0.6, 1),
                                    (None, 1.0, 0.1, 0)):
        judge = _Judge({"Yes.": CONTINUE}, delay=delay)
        async with SessionRig(judge) as rig:
            await rig.say(2.0)
            if onset is not None:
                await _at(rig, onset)
                await rig.pauser.on_onset(True)
            await _at(rig, at)
            await rig.task.queue_frame(final("Yes."))
            await asyncio.sleep(delay + 0.3)
            assert judge.asked == ["Yes."] and rig.agg.turns == turns, (
                onset, judge.asked, rig.agg.turns)


async def test_the_end_of_a_tools_line_is_no_place_for_an_answer():
    # 2 s of "Looking up X." with its call out. With 0.4 s left, and past where it would
    # have ended (paused by the sound before that), an "Okay" is judged, a late CONTINUE
    # stands, and no turn cancels the tool; a question still takes one. With no call out
    # (a notice) or in a reply, the last half second is the answer's, as ever.
    for verdict, onset, at, call_out, filler, turns, asked in (
            (CONTINUE, None, 1.6, True, True, 0, 1),
            (ANSWER, None, 1.6, True, True, 1, 1),
            (CONTINUE, 1.7, 2.3, True, True, 0, 1),
            (CONTINUE, None, 1.6, False, True, 1, 0),
            (CONTINUE, None, 1.6, True, False, 1, 0)):
        case = (verdict, onset, at, call_out, filler)
        judge = _Judge({"Okay.": verdict}, delay=0.5)
        async with SessionRig(judge) as rig:
            rig.call_out = call_out
            await rig.say(2.0, filler=filler)
            if onset is not None:
                await _at(rig, onset)
                await rig.pauser.on_onset(True)
            await _at(rig, at)
            await rig.task.queue_frame(final("Okay."))
            await asyncio.sleep(0.8)
            assert (rig.agg.turns, len(judge.asked)) == (turns, asked), (
                case, rig.agg.turns, judge.asked)
            assert not rig.gate._held, case


async def test_words_that_never_stop_do_not_hold_the_reply_past_the_cap():
    # A TV, or someone talking on: a new interim every 0.2 s, each judged CONTINUE before
    # the window can resume. The cap resumes the reply; the rest of that segment may not
    # pause it again -- it goes on and takes the turn, as with nothing to pause.
    class _Always(_Judge):
        async def __call__(self, said):
            self.asked.append(said)
            await asyncio.sleep(0.05)
            return CONTINUE

    judge = _Always({})
    async with SessionRig(judge, max_secs=1.0) as rig:
        await rig.say(8.0)
        await _at(rig, 0.2)
        said = ""
        for i in range(15):
            said = f"{said} word{i}".strip()
            await rig.task.queue_frame(interim(said))
            await asyncio.sleep(0.2)
            if rig.agg.turns:
                break
        assert rig.agg.turns == 1 and rig.pauser.pauses == 1, (
            rig.agg.turns, rig.pauser.pauses, len(judge.asked))
        assert i <= 7, f"held {0.2 * i:.1f}s with a cap of 1 s"


async def test_after_the_cap_the_next_segments_words_pause_again():
    judge = _Judge({"Okay": CONTINUE, "Right": CONTINUE})
    pause = _Pause()
    async with GateRig(judge, paused=False, pause=pause) as rig:
        await rig.task.queue_frame(interim("Okay"))
        await asyncio.sleep(0.1)
        rig.gate.pause_capped()
        await rig.task.queue_frames([interim("Okay so"), final("Okay so.")])
        await asyncio.sleep(0.05)
        assert rig.out() == [("interim", "Okay so"), ("final", "Okay so.")]
        assert pause.asked == 1, "the capped segment's words, its final's too, pause nothing"
        await rig.task.queue_frame(interim("Right"))
        await asyncio.sleep(0.1)
        assert pause.asked == 2 and judge.asked == ["Okay", "Right"]
        # A cap with every segment closed was on words already decided.
        await rig.task.queue_frame(final("Right."))
        await asyncio.sleep(0.05)
        rig.gate.pause_capped()
        assert not rig.gate._capped


async def test_a_backchannel_over_a_playing_reply_pauses_it_and_it_carries_on():
    # Words no onset nor VAD start came for: they used to cut the reply, unjudged.
    judge = _Judge({"Mm-hmm.": CONTINUE})
    async with SessionRig(judge) as rig:
        await rig.speak()
        await _at(rig, 0.4)
        assert not rig.pauser.paused
        await rig.task.queue_frame(final("Mm-hmm."))
        await asyncio.sleep(0.03)
        assert rig.pauser.paused and rig.out.playout_paused, "the words must pause it"
        await asyncio.sleep(0.05 + barge_pause._FINAL_GRACE_S + 0.1)
        assert not rig.out.playout_paused, "resumed a grace after the close"
        assert judge.asked == ["Mm-hmm."] and rig.agg.turns == 0, (judge.asked, rig.agg.turns)
        assert (rig.pauser.pauses, rig.pauser.resumes, rig.pauser.cancels) == (1, 1, 0)


async def test_an_interim_alone_carries_on_too():
    judge = _Judge({"Mm-hmm": CONTINUE})
    async with SessionRig(judge) as rig:
        await rig.speak()
        await _at(rig, 0.4)
        await rig.task.queue_frame(interim("Mm-hmm"))
        await asyncio.sleep(0.05 + RESUME_S + 0.15)
        assert rig.pauser.pauses == 1 and not rig.out.playout_paused and rig.agg.turns == 0


async def test_a_question_over_a_playing_reply_still_takes_the_turn():
    judge = _Judge({"Which one?": ANSWER}, delay=0.1)
    async with SessionRig(judge) as rig:
        await rig.speak()
        await _at(rig, 0.4)
        await rig.task.queue_frame(final("Which one?"))
        await asyncio.sleep(0.05)
        assert rig.pauser.paused and rig.agg.turns == 0, "paused while it is judged"
        await asyncio.sleep(0.2)
        assert rig.agg.turns == 1 and rig.pauser.cancels == 1
        assert not rig.pauser.paused and not rig.out.playout_paused


async def test_words_after_the_noword_limit_are_judged_and_the_noise_does_not_hold_the_pause():
    # Two pauses with no words stood the pauser down, and the sound (a TV) goes on: its
    # source never falls quiet. The words lift the limit and pause the reply; carried on
    # over, it resumes on the window, not at the cap.
    for words in (interim("Right"), final("Right")):
        judge = _Judge({"Right": CONTINUE})
        async with SessionRig(judge) as rig:
            await rig.speak()
            await _at(rig, 0.2)
            rig.pauser._noisy, rig.pauser._noisy_at = True, time.monotonic()
            await rig.pauser.on_onset(True)
            assert not rig.pauser.paused and rig.pauser.skipped_noisy == 1
            await rig.task.queue_frame(words)
            await asyncio.sleep(0.03)
            assert rig.pauser.paused and not rig.pauser._noisy
            await asyncio.sleep(0.05 + RESUME_S + 0.15)
            assert not rig.out.playout_paused and rig.agg.turns == 0, "held by the noise"


async def test_words_in_the_last_half_second_or_over_an_unpausable_line_go_straight_on():
    for held_off in (False, True):
        judge = _Judge({})
        async with SessionRig(judge) as rig:
            await rig.speak()
            if held_off:
                rig.pauser.hold_off(True)
            else:
                while rig.out.playout_tail_secs() > 0.4:
                    await asyncio.sleep(0.01)
            await rig.task.queue_frame(final("Yes."))
            await asyncio.sleep(0.1)
            assert rig.agg.turns == 1 and judge.asked == [] and rig.pauser.pauses == 0, (
                held_off, rig.agg.turns, judge.asked)


async def test_words_under_the_guard_are_not_judged():
    judge = _Judge({})
    async with GateRig(judge, min_words=3) as rig:
        await rig.task.queue_frame(final("Okay."))
        await asyncio.sleep(0.05)
        assert rig.out() == [("final", "Okay.")], "no turn either way: nothing to decide"
    assert judge.asked == []


async def test_an_interruption_while_judging_lets_the_words_on():
    judge = _Judge({"Okay": CONTINUE}, delay=0.2)
    async with GateRig(judge) as rig:
        await rig.task.queue_frame(final("Okay"))
        await asyncio.sleep(0.03)
        await rig.task.queue_frame(InterruptionFrame(), FrameDirection.UPSTREAM)
        await asyncio.sleep(0.3)
        assert rig.out() == [("final", "Okay")], (
            "the turn opened some other way: the words belong in it")


async def test_the_pauser_holds_its_resume_while_judging():
    out, p, task, run = await _pauser_rig()
    try:
        from pipecat.frames.frames import BotStartedSpeakingFrame as BS, TTSAudioRawFrame
        await p.process_frame(BS(), FrameDirection.UPSTREAM)
        await p.process_frame(TTSAudioRawFrame(b"\0\0" * 160, 16000, 1, context_id="r"),
                              FrameDirection.DOWNSTREAM)
        await p.on_onset(True)
        assert p.paused
        p.hold_resume(True)
        await asyncio.sleep(0.3)
        await p.on_onset(False)
        await asyncio.sleep(RESUME_S + 0.2)
        assert p.paused, "the quiet window must not resume while the words are judged"
        p.hold_resume(False)
        await asyncio.sleep(RESUME_S + 0.1)
        assert not p.paused, "carried on: the quiet line resumes on the usual window"
    finally:
        await task.cancel()
        await run


async def test_the_stt_s_notice_is_held_behind_the_words_being_judged():
    # Review F3: the notice says every word of the speech is in. Held with the words the
    # judge decides, it reaches the start strategy only after them -- on a CONTINUE,
    # after their carried-over close -- never ahead of a STOP's words.
    for verdict in (CONTINUE, STOP):
        judge = _Judge({"Okay": verdict}, delay=0.2)
        async with GateRig(judge) as rig:
            await rig.task.queue_frames([interim("Okay"), SpeechHeardFrame(watch=1)])
            await asyncio.sleep(0.1)
            assert not any(isinstance(f, SpeechHeardFrame) for _, _, f in rig.bottom.frames), (
                "the notice overtook the words the judge holds")
            await asyncio.sleep(0.3)
            kinds = [type(f).__name__ for _, d, f in rig.bottom.frames
                     if d == FrameDirection.DOWNSTREAM
                     and isinstance(f, (InterimTranscriptionFrame, SpeechHeardFrame))]
            assert kinds == (["SpeechHeardFrame"] if verdict == CONTINUE
                             else ["InterimTranscriptionFrame", "SpeechHeardFrame"]), kinds


class _StrategyTap(FrameProcessor):
    """The aggregator's side of the gate: the start strategy reads what the gate lets on."""

    def __init__(self, strategy):
        super().__init__()
        self.strategy = strategy

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if direction == FrameDirection.DOWNSTREAM:
            await self.strategy.process_frame(frame)
        await self.push_frame(frame, direction)


async def test_a_word_the_engine_returns_after_the_quiet_window_is_still_judged():
    # #275, the live shape (2026-11-02): a short backchannel over a story trips only the
    # onset test, and its first interim comes after the pause's quiet window. Where the
    # STT reports, the pause waits for its notice, the word is judged over the paused
    # reply and the reply carries on; on the window alone it resumes first, and the word
    # then cuts the playing reply with no judge to ask.
    for reports in (True, False):
        out, p, ptask, prun = await _pauser_rig(max_secs=3.0)
        judge = _Judge({"Right.": CONTINUE})
        started = []

        async def heard(watch):
            await p.on_speech_heard(watch)

        async def on_started(*_a, **_k):
            started.append(True)

        strategy = PauseAwareMinWordsStrategy(min_words=1, on_speech_heard=heard)
        strategy.add_event_handler("on_user_turn_started", on_started)
        gate = BargeInJudgeGate(strategy, judge, hold_resume=p.hold_resume, wait_secs=WAIT_S)
        top, bottom = Tap(), Tap()
        task = PipelineWorker(Pipeline([top, gate, _StrategyTap(strategy), bottom]),
                            cancel_on_idle_timeout=False)
        run = asyncio.create_task(WorkerRunner(handle_sigint=False).run(task))
        asked = []

        async def watch_heard(watch):
            asked.append(watch)
            return reports

        async def set_paused(paused, _set=out.set_playout_paused):
            await _set(paused)                    # the transport tells the strategy
            await strategy.process_frame(PlayoutPauseFrame(paused=paused))
        out.set_playout_paused = set_paused
        p.watch_heard = watch_heard
        try:
            await asyncio.sleep(STARTUP_S)
            await strategy.process_frame(BotStartedSpeakingFrame())
            await ptask.queue_frames([TTSAudioRawFrame(b"\0\0" * 160, 16000, 1,
                                                       context_id="r")])
            await ptask.queue_frame(BotStartedSpeakingFrame(), FrameDirection.UPSTREAM)
            await asyncio.sleep(0.05)
            await p.on_onset(True)
            await asyncio.sleep(0.3)
            await p.on_onset(False)
            await asyncio.sleep(RESUME_S + 0.15)   # the word's first interim only now
            frames = [interim("Right.")]
            if reports:
                frames.append(SpeechHeardFrame(watch=asked[-1]))   # the STT's order
            await task.queue_frames(frames)
            await asyncio.sleep(0.4)
            if reports:
                assert judge.asked == ["Right."] and not started, (judge.asked, started)
                assert not p.paused and p.resumes == 1, "carried on: the reply resumed"
            else:
                assert started and judge.asked == [], (
                    "the window alone: the word cut the resumed reply, unjudged")
        finally:
            await task.cancel()
            await run
            await ptask.cancel()
            await prun


FILLER = "Looking up the opening hours."


async def _speak_filler(rig, words=FILLER.split()):
    """A line said while a tool runs, as engine_tts hands it on (append_to_context off)."""
    started = TTSStartedFrame(context_id="f1")
    started.append_to_context = False
    frames = [TTSSpeakFrame(FILLER, append_to_context=False), started]
    for w in words:
        f = TTSTextFrame(w, aggregated_by="word", context_id="f1")
        f.append_to_context = False
        frames.append(f)
    frames += [TTSAudioRawFrame(_pcm(i), SR, 1, context_id="f1") for i in range(N_CHUNKS)]
    await rig.task.queue_frames(frames + [TTSStoppedFrame(context_id="f1")])
    while not rig.wire.times:
        await asyncio.sleep(0.002)
    rig.t0 = rig.wire.times[0]


async def test_the_ledger_reads_a_filler_and_not_the_reply_queued_behind_it():
    async with Rig() as rig:
        assert rig.ledger.playing_line() is None, "nothing is playing"
        await _speak_filler(rig)
        await rig.speak()                       # queued: the filler plays first
        await _at(rig, 0.65)
        for paused in (False, True):
            if paused:
                await rig.pauser.on_onset(True)
                await asyncio.sleep(0.05)
            line, heard = rig.ledger.playing_line()
            assert line == FILLER, (paused, line)
            assert FILLER.startswith(heard) and 0 < len(heard) < len(FILLER), heard
        await rig.task.queue_frame(InterruptionFrame())
        await asyncio.sleep(0.05)
        assert rig.ledger.playing_line() is None, "cut"


async def test_the_ledger_has_no_line_for_a_filler_whose_words_it_never_saw():
    async with Rig() as rig:
        await _speak_filler(rig, words=())
        await _at(rig, 0.4)
        assert rig.ledger.playing_line() is None


async def test_an_okay_over_a_filler_is_judged_and_starts_no_turn():
    # The turn it would start cancels the tool the filler speaks for. The session's own
    # judge, over the rig's ledger: it had no verdict over a filler, and let the word on.
    for verdict, turns in ((CONTINUE, 0), (ANSWER, 1)):
        asked = []

        async def judge_barge(_asked, reply, heard, said, _verdict=verdict):
            asked.append((reply, heard, said))
            return _verdict

        async def judge(said):
            return await session_judge(said)

        async with SessionRig(judge) as rig:
            session_judge = _the_sessions_judge(rig.ledger, judge_barge)
            await _speak_filler(rig)
            await _at(rig, 0.5)
            await rig.pauser.on_onset(True)     # paused for its sound, as shipped
            await asyncio.sleep(0.05)
            await rig.task.queue_frame(final("Okay."))
            await asyncio.sleep(0.1)
            assert rig.agg.turns == turns, (verdict, rig.agg.turns)
            assert [(r, s) for r, _, s in asked] == [(FILLER, "Okay.")], asked
            assert FILLER.startswith(asked[0][1])


class _LeadInRig(post_tool.Rig):
    """A whole session, its judge's gate included: the first completion says `parts` (a
    number is a wait) and calls web_search, in one response, as the persona asks."""

    def __init__(self, parts, verdict, fails=False, judge_secs=0.0):
        super().__init__("sip", above=1)
        assert isinstance(self.procs[0], BargeInJudgeGate), self.procs[0]
        self.judged, self.cancelled = [], False

        async def judge_barge(_asked, reply, _heard, said):
            self.judged.append((reply, said))
            await asyncio.sleep(judge_secs)
            return verdict
        self.llm.judge_barge = judge_barge
        open_stream = self.llm._open_stream

        async def with_lead_in(context):
            calls = await open_stream(context)
            if self.completions > 1:
                return calls

            async def stream():
                for part in parts:
                    if isinstance(part, str):
                        yield post_tool._chunk(content=part)
                    else:
                        await asyncio.sleep(part)
                async for chunk in calls:
                    yield chunk
            return stream()
        self.llm._open_stream = with_lead_in

        async def handler(params):
            self._fire("tool called")
            try:
                await self.release_result.wait()
            except asyncio.CancelledError:
                self.cancelled = True
                raise
            if fails:
                raise RuntimeError("the search failed")
            await params.result_callback({"result": "Lima: about 10 million people"})
        self.llm.register_function(
            "web_search", post_tool.tools._wrap("web_search", handler, lambda: "en-us"))

    def tool_line(self):
        return self.session.barge_pauser.tool_line()

    async def near_the_end(self, left=0.3):
        await post_tool._until(
            lambda: self.event("tool called").is_set()
            and 0 < (self.output.playout_tail_secs() or 0) <= left)


async def test_an_okay_over_the_models_own_lead_in_does_not_cancel_its_tool():
    # Through pipecat's own runner: no call is out yet while the lead-in plays (its
    # in-progress frame waits behind the audio). In the line's last 0.3 s an "Okay" is
    # judged, unless the line ends by asking something: then it is the answer.
    lead, asks = "Let me look that up.", "I can look that up. Which city\uff1f"
    for text, verdict, fails, judged, turn in (
            (lead, CONTINUE, False, True, False),
            (lead, CONTINUE, True, True, False),
            (lead, ANSWER, False, True, True),
            ("Which city? " + lead, CONTINUE, False, True, False),
            (asks, CONTINUE, False, False, True)):
        case = (text, verdict, fails)
        async with _LeadInRig([text + " "], verdict, fails) as rig:
            await rig.ask_the_question()
            await rig.near_the_end()
            assert not rig.gate.calls_out, case
            assert rig.tool_line() is judged, case
            rig.clear("UserStartedSpeakingFrame")
            await rig.say("Okay.")
            await asyncio.sleep(0.5)
            assert rig.judged == ([(text, "Okay.")] if judged else []), (case, rig.judged)
            assert rig.event("UserStartedSpeakingFrame").is_set() is turn, case
            assert rig.cancelled is turn, case
            if turn:
                continue
            # The result comes: its answer is a reply like any other, failed call or not.
            rig.release_result.set()
            await rig.wait_for(f"word:{post_tool.POST}")
            assert not rig.tool_line(), case


async def test_a_reply_becomes_a_tools_line_when_its_call_comes():
    # The first sentence plays before the model has got to its call: a reply until then,
    # a lead-in for the rest of it. A turn cuts it, and the next reply starts unmarked.
    parts = ["Lima is the capital of Peru, on the coast. Let ", 0.8, "me check the number. "]
    async with _LeadInRig(parts, ANSWER) as rig:
        await rig.ask_the_question()
        assert not rig.event("tool called").is_set() and not rig.tool_line()
        await rig.wait_for("tool called")
        assert rig.tool_line() and not rig.gate.calls_out
        rig.clear("UserStartedSpeakingFrame")
        await rig.say("What about the metro area?")
        await rig.wait_for("UserStartedSpeakingFrame")
        await asyncio.sleep(0.05)
        assert rig.cancelled and not rig.tool_line()
        await rig.stop.commit()
        await rig.wait_for(f"word:{post_tool.TURN}")
        assert not rig.tool_line()


async def test_a_call_that_comes_while_the_judge_decides_makes_it_a_tools_line():
    # "Okay." is held before the model has got to its call, and the CONTINUE lands once
    # the line would have ended: late for a reply, but this one is a tool's line by then.
    async with _LeadInRig(["Let me look. Now ", 0.5], CONTINUE, judge_secs=1.15) as rig:
        await rig.ask_the_question()
        await asyncio.sleep(0.1)
        assert not rig.event("tool called").is_set() and not rig.tool_line()
        rig.clear("UserStartedSpeakingFrame")
        await rig.say("Okay.")
        await asyncio.sleep(1.6)
        assert rig.event("tool called").is_set() and len(rig.judged) == 1, rig.judged
        assert not rig.event("UserStartedSpeakingFrame").is_set()
        assert not rig.cancelled


def _the_sessions_judge(ledger, judge_barge):
    """build_agent_session's own judge, its ledger and its model's request replaced."""
    from pipecat.processors.aggregators.llm_response_universal import LLMUserAggregator
    from teaport_brain.agent_session import build_agent_session
    from teaport_brain.sip_transport import SipGatewayTransport, make_sip_params
    from test_sip_output_framing import _Wire
    import test_service_unusable  # noqa: F401 -- the LLM env a session needs to build
    wire = _Wire()
    p = build_agent_session(
        SipGatewayTransport(wire.connection, make_sip_params(wire.serializer))).tts
    while not isinstance(p, LLMUserAggregator):
        p = p.previous
    judge = p.previous._judge
    cells = dict(zip(judge.__code__.co_freevars, judge.__closure__))
    cells["llm"].cell_contents.judge_barge = judge_barge
    cells["ledger"].cell_contents = ledger
    wire.connection.close()
    wire.gw_sock.close()
    return judge


async def test_the_ledger_reads_the_paused_reply_and_what_was_heard():
    async with Rig() as rig:
        await rig.speak()
        await _at(rig, 0.65)
        # Not paused, or its notice not here yet: what is playing now.
        reply, heard = rig.ledger.playing_line()
        assert reply == " ".join(WORDS) and 2 <= len(heard.split()) <= 4, heard
        await rig.pauser.on_onset(True)
        await asyncio.sleep(0.05)
        reply, heard = rig.ledger.playing_line()
        assert reply == " ".join(WORDS)
        n = len(heard.split())
        assert heard.split() == WORDS[:n] and 2 <= n <= 4, heard
        await rig.task.queue_frame(InterruptionFrame())


def test_the_judges_request_and_its_verdicts():
    m = judge_messages("Count to ten.", "One, two, three, four.", "One, two,", "Mm-hmm.")
    assert m[0]["content"] == barge_pause.JUDGE_PROMPT
    assert ('caller had asked: "Count to ten."' in m[1]["content"]
            and 'was answering it: "One, two, three, four."' in m[1]["content"]
            and 'heard up to: "One, two,"' in m[1]["content"]
            and 'said: "Mm-hmm."' in m[1]["content"]), m[1]["content"]
    long = judge_messages("", "x", " ".join(f"w{i}" for i in range(20)), "Yeah.")
    assert 'heard up to: "…w8 w9' in long[1]["content"], "only the last 12 heard words"
    assert judge_verdict(" CONTINUE") == CONTINUE and judge_verdict("stop.") == STOP
    assert judge_verdict("ANSWER") == ANSWER and judge_verdict("maybe") is None


async def test_the_session_builds_the_gate_above_the_aggregator_only_when_asked():
    from pipecat.processors.aggregators.llm_response_universal import LLMUserAggregator
    from teaport_brain.agent_session import build_agent_session
    from teaport_brain.sip_transport import SipGatewayTransport, make_sip_params
    from test_sip_output_framing import _Wire
    import test_service_unusable  # noqa: F401 -- the LLM env a session needs to build

    def above_aggregator(session):
        p = session.tts
        while not isinstance(p, LLMUserAggregator):
            p = p.previous
        return p.previous, p._params.user_turn_strategies.start[0]

    saved = barge_pause.JUDGE
    try:
        for on in (False, True):
            barge_pause.JUDGE = on
            wire = _Wire()
            session = build_agent_session(
                SipGatewayTransport(wire.connection, make_sip_params(wire.serializer)))
            gate, start = above_aggregator(session)
            if on:
                assert isinstance(gate, BargeInJudgeGate), gate
                assert gate._strategy is start, "it must ask the session's own strategy"
                pauser = gate._pause.__self__
                assert gate._pause == pauser.pause_for_words
                assert pauser.on_words_capped == gate.pause_capped
                assert pauser.tool_line is gate._tool_line and gate._tool_line() is False
            else:
                assert not isinstance(gate, BargeInJudgeGate), gate
            wire.connection.close()
            wire.gw_sock.close()
    finally:
        barge_pause.JUDGE = saved


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in tests:
        if not asyncio.iscoroutinefunction(fn):
            fn()
            print(f"  ok {fn.__name__}")

    async def run_aio():
        for fn in tests:
            if asyncio.iscoroutinefunction(fn):
                await fn()
                print(f"  ok {fn.__name__}")
    asyncio.run(run_aio())


if __name__ == "__main__":
    main()
    print("ALL PASS")
