#
# Unit test: the STT's sliced turn text (stt.py TURN TEXT, TEAPORT_STT_TURN_TEXT=slice):
# one continuous engine transcript, each turn the main words that END before its commit,
# pushed at the commit's preview, settled once the engine's bound passes the commit.
#
# What these pin, in order:
#
#   * the handshake: slice asks for the preview stream (and the progress report its bounds
#     ride on) before any audio; segment mode's handshake is exactly what it was. Slices
#     are taken only where session.created offers "transcription.preview": an engine
#     without it runs on segments, its dones as before;
#   * the slicing: words that end before the commit are its turn's, whenever they arrive;
#     one that arrives after the commit is never an interim (it would start a turn over
#     the reply to its own words); one that ends at or after the commit is the next
#     turn's, even ahead of the commit's preview;
#   * the provisional text (the words in hand at the preview, then the preview's text) is
#     the turn's final, stamped with the commit's VAD stop, as a done's would be;
#   * the final: settled once its preview has come AND end_through_ms has passed the
#     commit, oldest turn first; equal -> nothing goes down; different -> a
#     TurnTextFinalFrame naming what the final added ("adds": the trailing "stop" a
#     preview stopped short of), dropped, or changed;
#   * words are never lost: an empty provisional (a wordless close) whose final has words
#     pushes them as a final of their own, stamped NO_STOP, through the echo guard and
#     the wake gate; over the bot an empty preview closes nothing, and the turn closes on
#     its final, stamped with its stop;
#   * a word ending just past the cut is the turn's when its preview vouched for it;
#   * what slice mode turns off: the carry, and the wait for the caller's pause -- a
#     COMPLETE verdict commits at once over voice the analyzer has heard; what it keeps:
#     the hint, on every commit;
#   * the speculation's report rides on end_through_ms, not decoded_through_ms;
#   * a closed session takes its unsettled turns with it.
#
# Run: python test_stt_turn_text.py   (or via pytest test_suite.py)
#
import asyncio
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pinned_pipecat import require_pinned  # noqa: E402

require_pinned()

from pipecat.frames.frames import (  # noqa: E402
    BotStartedSpeakingFrame,
    InputAudioRawFrame,
    InterimTranscriptionFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection  # noqa: E402

from stt_harness import WireRecorder  # noqa: E402

import teaport_brain.stt as stt_mod  # noqa: E402
from teaport_brain.endpointing import (  # noqa: E402
    NO_STOP,
    SegmentDoneFrame,
    SpeechDecodedFrame,
    SpeechPreviewFrame,
    SttProgressFrame,
    TurnVerdictFrame,
)
from teaport_brain.stt import FinalTranscriptionFrame, TeaportSTTService  # noqa: E402
from teaport_brain.endpointing import TurnTextFinalFrame  # noqa: E402

SAMPLE_RATE = 16000
CHUNK_MS = 20
CHUNK = b"\x00\x02" * int(SAMPLE_RATE * CHUNK_MS / 1000)

DOWN = FrameDirection.DOWNSTREAM
UP = FrameDirection.UPSTREAM


class Service(TeaportSTTService):
    """The real service, built with the setting given, its wire recorded and its pushed
    frames kept."""

    def __init__(self, turn_text="slice", progress=False, peeks=False, **kwargs):
        was = stt_mod.TURN_TEXT, stt_mod.PREVIEW_AT_STOP
        stt_mod.TURN_TEXT, stt_mod.PREVIEW_AT_STOP = turn_text, peeks
        try:
            super().__init__(url="ws://127.0.0.1:1/none", **kwargs)
        finally:
            stt_mod.TURN_TEXT, stt_mod.PREVIEW_AT_STOP = was
        self._websocket = WireRecorder()
        self.pushed = []
        self.transcription_progress = progress

    async def push_frame(self, frame, direction=DOWN):
        self.pushed.append(frame)

    async def start_processing_metrics(self):
        pass

    async def stop_processing_metrics(self):
        pass

    def create_task(self, coro, name=None):
        return asyncio.get_running_loop().create_task(coro)

    async def cancel_task(self, task, timeout=None):
        task.cancel()

    def of(self, kind):
        return [f for f in self.pushed if isinstance(f, kind)]

    def finals(self):
        return [(f.text, f.stop_n) for f in self.of(FinalTranscriptionFrame)]

    def interims(self):
        return [f.text for f in self.of(InterimTranscriptionFrame)]

    def corrections(self):
        return self.of(TurnTextFinalFrame)


async def created(s, preview=True):
    caps = ["transcription.progress"] + (["transcription.preview"] if preview else [])
    await s._handle_message({"type": "session.created", "id": "sess_1", "created": 1,
                             "capabilities": caps})


async def audio(s, ms):
    for _ in range(ms // CHUNK_MS):
        await s.process_frame(InputAudioRawFrame(audio=CHUNK, sample_rate=SAMPLE_RATE,
                                                 num_channels=1), DOWN)


async def vad_start(s):
    await s.process_frame(VADUserStartedSpeakingFrame(start_secs=0.2), UP)


async def vad_stop(s, stop_secs=0.5):
    await s.process_frame(VADUserStoppedSpeakingFrame(stop_secs=stop_secs), UP)


async def complete(s):
    await s.process_frame(TurnVerdictFrame(complete=True, source="verdict",
                                           stop_n=s._vad_stops), UP)


async def turn(s, speech_ms=1000, quiet_ms=0):
    """An utterance and its stop, answered COMPLETE: the commit goes out."""
    await vad_start(s)
    await audio(s, speech_ms)
    await vad_stop(s)
    await audio(s, quiet_ms)
    await complete(s)


async def delta(s, text, end, start=None):
    await s._handle_message({"type": "transcription.delta", "delta": text,
                             "timestamp": 0.0,
                             "audio_ms": max(0, end - 200) if start is None else start,
                             "end_ms": end})


async def preview(s, through, text=""):
    await s._handle_message({"type": "transcription.preview", "through_ms": through,
                             "delta": text, "main_through_ms": 0, "credited_ms": 0})


async def progress(s, end_through, decoded=None, audio=None):
    await s._handle_message({"type": "transcription.progress",
                             "decoded_through_ms": end_through if decoded is None else decoded,
                             "audio_through_ms": end_through if audio is None else audio,
                             "end_through_ms": end_through})


async def connected(s):
    """A connect as _connect_websocket makes it, onto a recorder instead of a socket."""
    async def connect(url, **kwargs):
        return WireRecorder()
    real, stt_mod.websockets.connect = stt_mod.websockets.connect, connect
    try:
        s._websocket = None
        await s._connect_websocket()
    finally:
        stt_mod.websockets.connect = real


def commits(s):
    return s._websocket.commits()


# ---- the handshake and the session's answer -------------------------------------------

async def test_slice_asks_for_the_preview_stream_and_segment_mode_asks_as_before():
    s = Service()
    await connected(s)
    assert s._websocket.sent[0] == {"type": "session.update", "model": s._model,
                                    "transcription_progress": True, "preview": True,
                                    "continuous": True}
    s = Service(turn_text="segment")
    await connected(s)
    assert s._websocket.sent[0] == {"type": "session.update", "model": s._model}
    s = Service(turn_text="segment", progress=True)
    await connected(s)
    assert s._websocket.sent[0] == {"type": "session.update", "model": s._model,
                                    "transcription_progress": True}
    # never to the streaming backend, which validates its session
    s = Service(streaming_backend=True)
    await connected(s)
    assert "preview" not in s._websocket.sent[0] and not s._slicing


async def test_an_engine_without_the_preview_runs_on_segments():
    s = Service()
    await connected(s)
    assert s._slicing, "taken at the connect, until the session says otherwise"
    await created(s, preview=False)
    assert not s._slicing
    await turn(s)
    await s._handle_message({"type": "transcription.delta", "delta": " hello"})
    await s._handle_message({"type": "transcription.done", "text": "hello",
                             "reason": "commit"})
    assert s.finals() == [("hello", 1)] and s.corrections() == []
    assert not s._turns


async def test_segment_mode_ignores_end_ms_and_closes_on_the_done():
    s = Service(turn_text="segment")
    await created(s)
    assert not s._slicing
    await turn(s)
    await delta(s, " what", 400)
    await delta(s, " time", 1200)
    assert s.interims() == [" what", " what time"]
    await s._handle_message({"type": "transcription.done", "text": "what time",
                             "reason": "commit"})
    assert s.finals() == [("what time", 1)]


# ---- slicing --------------------------------------------------------------------------

async def test_a_turn_is_the_words_that_end_before_its_commit():
    s = Service()
    await created(s)
    await vad_start(s)
    await audio(s, 1000)
    await delta(s, " what", 400)
    await delta(s, " time", 700)
    assert s.interims() == [" what", " what time"]
    await vad_stop(s)
    await complete(s)                      # the commit, at 1000 ms
    assert len(commits(s)) == 1 and s._turns[0].at_ms == 1000
    await delta(s, " is", 900)             # after the commit, ends before it: the turn's
    assert s.interims() == [" what", " what time"], "never an interim"
    await audio(s, 300)
    await delta(s, " it", 1100)            # ends after the commit: the next turn's
    assert s.interims()[-1] == " it"
    await preview(s, 1000, "")
    assert s.finals() == [("what time is", 1)]
    await progress(s, 1000)
    assert s.corrections() == [], "the final is what was asked"
    assert s._interim_buffer == " it" and [w for w, *_ in s._open_words] == [" it"]


async def test_the_provisional_is_the_words_in_hand_then_the_preview():
    s = Service()
    await created(s)
    await vad_start(s)
    await audio(s, 1000)
    await delta(s, " I'd", 300)
    await delta(s, " like", 500)
    await vad_stop(s)
    await complete(s)
    await preview(s, 1000, " to know.")
    assert s.finals() == [("I'd like to know.", 1)]
    # the main transcript then sends the same words: nothing to correct, case and
    # punctuation aside
    await delta(s, " to", 700)
    await delta(s, " know", 950)
    await progress(s, 1200)
    assert s.corrections() == []
    assert s._turn_same == 1 and s._turn_differs == 0


async def test_the_final_waits_for_its_preview_and_for_the_bound():
    s = Service()
    await created(s)
    await turn(s)                           # commit at 1000
    await delta(s, " okay", 800)
    await progress(s, 900)                  # bound short of the commit
    await preview(s, 1000, "")
    assert s.finals() == [("okay", 1)] and s._turns, "not final yet"
    await delta(s, " stop", 990)
    await progress(s, 1000)
    [c] = s.corrections()
    assert (c.kind, c.added, c.dropped, c.asked, c.final, c.stop_n) == (
        "adds", ("stop",), (), "okay", "okay stop", 1)
    # a bound past the commit before its preview settles it at the preview
    s = Service()
    await created(s)
    await turn(s)
    await delta(s, " yes", 800)
    await progress(s, 1500)
    assert s._turns and not s.corrections()
    await preview(s, 1000, " please")
    assert s.finals() == [("yes please", 1)]
    [c] = s.corrections()
    assert (c.kind, c.dropped) == ("drops", ("please",))


async def test_what_the_final_changes_is_named():
    cases = [
        ("I like to know", "I'd like to know if", "changes", ("i'd", "if"), ("i",)),
        ("yeah let's go ahead and", "yeah let's go ahead", "drops", (), ("and",)),
        ("stop", "okay stop", "adds", ("okay",), ()),
        ("Paris.", "paris", "same", (), ()),
    ]
    for asked, final, kind, added, dropped in cases:
        assert stt_mod.compare_turn_text(asked, final) == (kind, added, dropped), asked


async def test_turns_settle_in_order_and_words_go_to_their_own():
    s = Service()
    await created(s)
    await turn(s)                           # commit 1 at 1000
    await turn(s)                           # commit 2 at 2000
    assert [t.at_ms for t in s._turns] == [1000, 2000]
    await delta(s, " one", 900)
    await delta(s, " two", 1900)
    await delta(s, " three", 2100)          # after both: open
    await preview(s, 1000, "")
    await preview(s, 2000, "")
    assert s.finals() == [("one", 1), ("two", 2)]
    assert s._interim_buffer == " three"
    await progress(s, 1500)
    assert len(s._turns) == 1 and s._turns[0].at_ms == 2000
    await progress(s, 2500)
    assert not s._turns and s.corrections() == []


async def test_a_word_below_a_settled_turn_is_kept_for_the_open_one():
    s = Service()
    await created(s)
    await turn(s)
    await preview(s, 1000, " hi")
    await progress(s, 1000 + stt_mod._VOUCH_MS)    # " hi" never came: final at the margin
    lines, sink = _lines()
    try:
        await delta(s, " late", 500)            # the engine's bound did not hold
    finally:
        stt_mod.logger.remove(sink)
    assert s._interim_buffer == " late" and s.interims()[-1] == " late"
    assert not s._early and any("was settled" in m for m in lines), lines


# ---- words are never lost -------------------------------------------------------------

async def test_an_empty_provisional_whose_final_has_words_goes_on_as_new_words():
    s = Service()
    await created(s)
    await turn(s)
    await preview(s, 1000, "")
    assert s.finals() == [] and [f.stop_n for f in s.of(SegmentDoneFrame)] == [1]
    await delta(s, " okay", 600)
    await delta(s, " stop", 900)
    await progress(s, 1000)
    assert s.finals() == [("okay stop", NO_STOP)], "asked on the final, as words of their own"
    assert s.corrections() == []
    # and an empty one whose final is empty too is just a wordless close
    s = Service()
    await created(s)
    await turn(s)
    await preview(s, 1000, "")
    await progress(s, 1000)
    assert s.finals() == [] and s.corrections() == []


async def test_the_wake_turn_is_corrected_on_what_follows_the_phrase():
    from teaport_brain import wake_gate
    from teaport_brain.wake_words import parse_phrases
    s = Service()
    await created(s)
    s.wake_gate = wake_gate.WakeGate(parse_phrases("hey teaport"),
                                     store=wake_gate.MicConversation())
    await turn(s)
    await delta(s, " Hey", 300)
    await delta(s, " Teaport.", 600)
    await preview(s, 1000, "")              # the phrase alone: the gate wakes, no words
    assert not s.wake_gate.asleep and s.finals() == []
    await delta(s, " What", 800)
    await delta(s, " time?", 990)
    await progress(s, 1000)
    assert s.finals() == [("What time?", NO_STOP)], s.finals()
    # asleep, no phrase anywhere: nothing goes on, and the final changes nothing
    s = Service()
    await created(s)
    s.wake_gate = wake_gate.WakeGate(parse_phrases("hey teaport"),
                                     store=wake_gate.MicConversation())
    await turn(s)
    await delta(s, " the", 300)
    await preview(s, 1000, " tv")
    await delta(s, " news", 990)
    await progress(s, 1000)
    assert s.finals() == [] and s.corrections() == [] and s.wake_gate.asleep


# ---- the peek: the preview asked at the VAD stop ----------------------------------------

async def verdict(s, complete=True, source="verdict"):
    await s.process_frame(TurnVerdictFrame(complete=complete, source=source,
                                           stop_n=s._vad_stops), UP)


async def test_a_peek_asks_at_the_stop_and_the_verdict_adopts_it():
    s = Service(peeks=True)
    await created(s)
    await vad_start(s)
    await audio(s, 1000)
    await delta(s, " okay", 500)
    await vad_stop(s)                          # the peek, at the stop: 1000 ms
    [c] = commits(s)
    assert c.get("trailing_silence_ms"), "the hint at the stop: the stop's window"
    assert s._peek is not None and s._peek.at_ms == 1000 and not s._turns
    await audio(s, 200)
    await delta(s, " stop", 950)               # no turn is closed: still an interim
    assert s.interims()[-1] == " okay stop"
    await preview(s, 1000, "")
    assert [(p.stop_n, p.text) for p in s.of(SpeechPreviewFrame)] == [(1, "okay stop")]
    assert s.finals() == [], "nothing is closed on a peek"
    await verdict(s)                           # adopted: no second commit
    assert len(commits(s)) == 1 and s.finals() == [("okay stop", 1)]
    await progress(s, 1000)                    # final once the bound passes the STOP
    assert s.corrections() == [] and not s._turns


async def test_a_verdict_before_the_preview_pushes_the_turn_when_it_lands():
    s = Service(peeks=True)
    await created(s)
    await vad_start(s)
    await audio(s, 1000)
    await delta(s, " yes", 700)
    await vad_stop(s)
    await verdict(s)
    assert len(commits(s)) == 1 and s.finals() == [] and s._turns
    await delta(s, " please", 990)             # the adopted turn's: never an interim
    assert s.interims()[-1] == " yes"
    await preview(s, 1000, "")
    assert s.finals() == [("yes please", 1)] and s.of(SpeechPreviewFrame) == []


async def test_a_peek_then_incomplete_then_the_caller_resuming_is_one_turn():
    s = Service(peeks=True)
    await created(s)
    await vad_start(s)
    await audio(s, 1000)
    await delta(s, " so", 400)
    await vad_stop(s)                          # peek 1, at 1000
    await verdict(s, complete=False)
    await vad_start(s)                         # they go on: peek 1 is no one's
    await preview(s, 1000, " I was")
    assert s.of(SpeechPreviewFrame) == [] and s.finals() == []
    await audio(s, 1000)
    for w, e in ((" I", 1100), (" was", 1300), (" thinking", 1700)):
        await delta(s, w, e)
    await vad_stop(s)                          # peek 2, at 2000
    assert len(commits(s)) == 2 and s._peek.at_ms == 2000
    await preview(s, 2000, "")
    await verdict(s)
    assert s.finals() == [("so I was thinking", 2)], "one turn, every word once"
    await progress(s, 2000)
    assert s.corrections() == []


async def test_an_incomplete_verdict_then_the_ceiling_reuses_the_peek():
    s = Service(peeks=True)
    await created(s)
    await vad_start(s)
    await audio(s, 1000)
    await delta(s, " well", 600)
    await vad_stop(s)
    await preview(s, 1000, " maybe")
    assert [p.text for p in s.of(SpeechPreviewFrame)] == ["well maybe"]
    await verdict(s, complete=False)
    await audio(s, 800)                        # the ceiling's silence, no VAD start
    await verdict(s, complete=True, source="ceiling")
    assert len(commits(s)) == 1, "the ceiling closes the turn on the peek: no commit"
    assert s.finals() == [("well maybe", 1)]
    await delta(s, " maybe", 980)              # the main transcript's own: the turn's
    await progress(s, 1000)
    assert s.corrections() == [] and s.interims() == [" well"]


async def test_an_empty_peek_then_complete_asks_on_the_final_and_loses_nothing():
    s = Service(peeks=True)
    await created(s)
    await vad_start(s)
    await audio(s, 1000)
    await vad_stop(s)
    await preview(s, 1000, "")
    assert s.of(SpeechPreviewFrame) == [], "nothing to speculate on"
    await verdict(s)
    assert s.finals() == [] and [f.stop_n for f in s.of(SegmentDoneFrame)] == [1]
    await delta(s, " yes", 900)
    await progress(s, 1000)
    assert s.finals() == [("yes", NO_STOP)], "asked on the final, as words of their own"


async def test_a_peek_the_caller_talks_past_is_not_counted_by_the_empty_rate():
    # #29 (THE EMPTY RATE): a peek is no turn until it is adopted, and an empty one the
    # caller resumes past ("um..." then the sentence) is no miss -- as a segment held
    # over a resume is not counted in segment mode. Its preview may land before the
    # resume or after it; neither counts. Counted, three of these warned "dropping
    # speech" over a call in which every word arrived.
    from loguru import logger

    lines = []
    logger.remove()
    logger.add(lambda m: lines.append(m.record["message"]), level="WARNING")
    try:
        s = Service(peeks=True)
        await created(s)
        for i in range(4):
            await vad_start(s)
            await audio(s, 1000)
            await vad_stop(s)                  # peek 1, over the filler
            if i % 2:
                await preview(s, s._peek.at_ms, "")    # answered before the resume
            at = s._peek.at_ms
            await verdict(s, complete=False)
            await vad_start(s)                 # they go on: peek 1 is no one's
            if not i % 2:
                await preview(s, at, "")       # answered after it
            await audio(s, 1000)
            end = s._sent_samples * 1000 // 16000
            await delta(s, " I was thinking", end - 100)
            await vad_stop(s)                  # peek 2, adopted
            await preview(s, s._peek.at_ms, "")
            await verdict(s)
            await progress(s, end)
        assert [t for t, _ in s.finals()] == ["I was thinking"] * 4
        assert list(s._seg_window) == [""] * 4, list(s._seg_window)
        assert not [m for m in lines if "caller was heard in" in m], lines
        # An adopted peek does count, on what its preview said (the line's call).
        s = Service(peeks=True)
        await created(s)
        await vad_start(s)
        await audio(s, 1000)
        await vad_stop(s)
        await preview(s, 1000, "")
        assert list(s._seg_window) == [], "not yet a turn"
        await verdict(s)
        assert list(s._seg_window) == ["vad"], list(s._seg_window)
    finally:
        logger.remove()


async def test_a_turn_whose_final_brings_its_words_is_no_miss_for_the_empty_rate():
    # #29 review: a preview that came back with nothing in hand is counted as the line
    # calls it ("audio in, no words out"), but the turn's final can still bring every
    # word. Then the caller was heard: the miss is taken back out of the window. Kept,
    # four such turns warned "dropping speech" over a call that lost nothing.
    from loguru import logger

    lines = []
    logger.remove()
    logger.add(lambda m: lines.append(m.record["message"]), level="WARNING")
    try:
        # A peek's preview may land before its adoption (the verdict) or after it.
        for peeks, adopted_first in ((True, False), (True, True), (False, False)):
            lines.clear()
            s = Service(peeks=peeks)
            await created(s)
            for word in ("yes", "yes", "yes", "yes", "sure"):
                if peeks:
                    await vad_start(s)
                    await audio(s, 1000)
                    await vad_stop(s)
                    end = s._peek.at_ms
                    if adopted_first:
                        await verdict(s)
                    await preview(s, end, "" if word == "yes" else " sure")
                    if not adopted_first:
                        await verdict(s)
                else:
                    await turn(s)
                    end = s._sent_samples * 1000 // 16000
                    await preview(s, end, "" if word == "yes" else " sure")
                if word == "yes":
                    await delta(s, " yes", end - 100)
                await progress(s, end)
            assert [t for t, _ in s.finals()] == ["yes"] * 4 + ["sure"], (peeks, s.finals())
            assert list(s._seg_window) == [""] * 5, (peeks, list(s._seg_window))
            assert not [m for m in lines if "caller was heard in" in m], (peeks, lines)
    finally:
        logger.remove()


async def test_a_late_final_takes_back_its_own_miss_and_no_other():
    # The turn's final settles after later segments were counted: what it takes back
    # is its own entry -- not the newest, not the oldest miss in the window.
    s = Service(peeks=True)
    await created(s)
    ats = []
    for _ in range(3):              # a miss that stays, the turn, a miss counted after it
        await vad_start(s)
        await audio(s, 1000)
        await vad_stop(s)
        ats.append(s._peek.at_ms)
        await verdict(s)
        await preview(s, ats[-1], "")
        if len(ats) == 1:
            await progress(s, ats[0])          # settles with no words: stays a miss
    assert list(s._seg_window) == ["vad"] * 3, list(s._seg_window)
    await delta(s, " yes", ats[1] - 100)       # the second turn's word, late
    await progress(s, ats[1])
    assert s.finals() == [("yes", NO_STOP)], s.finals()
    assert list(s._seg_window) == ["vad", "", "vad"], list(s._seg_window)
    await progress(s, ats[2])
    assert list(s._seg_window) == ["vad", "", "vad"], list(s._seg_window)


async def test_a_miss_gone_from_the_window_has_nothing_to_take_back():
    # Its entry aged out of the window, or the window started over (a reconnect, the
    # wake gate): nothing is cleared -- above all not the newest entry, where a
    # negative place would land.
    s = Service()
    t = SimpleNamespace(noted=s._note_segment("vad"))
    for _ in range(12):
        s._note_segment("vad")
    s._unmiss(t)
    assert list(s._seg_window) == ["vad"] * 12, list(s._seg_window)
    s = Service()
    t = SimpleNamespace(noted=s._note_segment("vad"))
    s._reset_empty_rate()
    s._note_segment("vad")
    s._unmiss(t)
    assert list(s._seg_window) == ["vad"], list(s._seg_window)


async def test_a_warning_stands_but_its_episode_counts_what_stayed_missed():
    # A final can settle after a segment with words judged the window: the warning is
    # logged and stays so, but the episode's count is corrected, and its recovery line
    # does not report as lost what was heard after all.
    from loguru import logger

    lines = []
    logger.remove()
    logger.add(lambda m: lines.append(m.record["message"]), level="INFO")
    try:
        s = Service()
        turns = [SimpleNamespace(noted=s._note_segment("vad")) for _ in range(3)]
        s._note_segment("")
        assert ["3 of the last 4" in m for m in lines if "caller was heard in" in m] == [True]
        for t in turns[:2]:
            s._unmiss(t)
        assert s._rate_episode == [1, 4], s._rate_episode
        s._unmiss(turns[0])                    # once only
        assert s._rate_episode == [1, 4], s._rate_episode
        s._note_segment("")
        back = [m for m in lines if "coming back with words again" in m]
        assert len(back) == 1 and "1 of the last 5 empty, 1 of 5 over the episode" in back[0], back
    finally:
        logger.remove()


async def test_one_commit_in_flight_a_flapping_stop_waits_for_the_answer():
    s = Service(peeks=True)
    await created(s)
    await vad_start(s)
    await audio(s, 600)
    await vad_stop(s)                          # peek 1, at 600, unanswered
    await vad_start(s)
    await audio(s, 300)
    await vad_stop(s)                          # waits: an answer is outstanding
    assert len(commits(s)) == 1 and s._peek is None
    await preview(s, 600, "")                  # peek 1's (no one's); now peek 2 goes
    assert len(commits(s)) == 2 and s._peek.at_ms == 900 and s._peek.n == 2
    # and a stop the caller resumed after before the answer came asks nothing
    await vad_start(s)
    await audio(s, 200)
    await vad_stop(s)
    await vad_start(s)
    await preview(s, 900, "")
    assert len(commits(s)) == 2 and s._peek is None


async def test_the_stop_over_the_bot_commits_a_turn_not_a_peek():
    s = Service(peeks=True)
    await created(s)
    await s.process_frame(BotStartedSpeakingFrame(), UP)
    await vad_start(s)
    await audio(s, 600)
    await vad_stop(s)
    assert s._peek is None and s._turns and s._turns[0].at_ms == 600


async def test_the_strategy_is_told_the_session_peeks():
    for peeks in (True, False):
        s = Service(peeks=peeks)
        await created(s)
        [f] = s.of(SttProgressFrame)
        assert f.peeks is peeks
    s = Service(peeks=True)
    await created(s, preview=False)
    assert s.of(SttProgressFrame)[0].peeks is False, "an engine without the preview"


# ---- the 2026-10-27 review --------------------------------------------------------------

async def test_a_word_the_preview_vouches_for_stays_in_its_turn():
    # The peek slices at the stop; the main stream's last word ends a little past it (an
    # end estimate late by tens of ms). The preview has the word: it is the turn's, not
    # the open turn's -- no interim, no correction dropping it, no backstop committing it
    # as a turn of its own.
    s = Service(peeks=True)
    await created(s)
    await vad_start(s)
    await audio(s, 1000)
    await delta(s, " what's", 300)
    await delta(s, " the", 600)
    await vad_stop(s, stop_secs=0.2)
    at = s._peek.at_ms
    await preview(s, at, " weather")
    await complete(s)
    assert s.finals() == [("what's the weather", 1)]
    interims = list(s.interims())
    await delta(s, " weather", at + 10)
    await audio(s, 200)
    assert s.interims() == interims, "the turn's own word announced as an interim"
    await progress(s, at + 300)
    assert s.corrections() == [] and not s._open_words and not s._turns
    await asyncio.sleep(stt_mod._STRANDED_INTERIM_SECS + 0.1)
    assert len(commits(s)) == 1, "a backstop committed the turn's own word"


async def test_the_cut_s_margin_and_the_correction_hold_in_any_script():
    # Cyrillic, as the Latin test above: the word the preview vouched for stays in its
    # turn; and a final that differs is seen to (Cyrillic, Devanagari with its vowel
    # signs, a run of Han characters).
    s = Service(peeks=True)
    await created(s)
    await vad_start(s)
    await audio(s, 1000)
    await delta(s, " какая", 300)
    await delta(s, " сегодня", 600)
    await vad_stop(s, stop_secs=0.2)
    at = s._peek.at_ms
    await preview(s, at, " погода")
    await complete(s)
    await delta(s, " погода", at + 10)
    await progress(s, at + 300)
    assert s.finals() == [("какая сегодня погода", 1)]
    assert s.corrections() == [] and not s._open_words, s._open_words
    assert stt_mod.compare_turn_text("Привет друг", "Привет") == ("drops", (), ("друг",))
    assert stt_mod.compare_turn_text("नमस्ते दुनिया", "नमस्ते") == ("drops", (), ("दुनिया",))
    assert stt_mod.compare_turn_text("你好世界", "你好")[0] == "changes"
    assert stt_mod.compare_turn_text("Привет друг", "привет, друг!")[0] == "same"
    assert stt_mod.compare_turn_text("ＳＴＯＰ， ｐｌｅａｓｅ", "stop please")[0] == "same"


async def test_a_barge_in_in_another_script_goes_on_at_its_preview():
    s = Service()
    await created(s)
    await s.process_frame(BotStartedSpeakingFrame(), UP)
    await vad_start(s)
    await audio(s, 600)
    await vad_stop(s)
    await preview(s, 600, " Стоп.")
    assert s.finals() == [("Стоп.", 1)], "a barge-in with words, deferred as if it had none"


async def test_a_vouched_word_in_before_the_verdict_is_taken_back_from_the_open_turn():
    # The same word, arriving between the peek's preview and the verdict that adopts it:
    # the open turn had it (as every word of a turn not yet closed), and the turn takes it
    # back -- it is in the provisional already, through the preview.
    s = Service(peeks=True)
    await created(s)
    await vad_start(s)
    await audio(s, 1000)
    await delta(s, " what's", 300)
    await delta(s, " the", 600)
    await vad_stop(s, stop_secs=0.2)
    at = s._peek.at_ms
    await preview(s, at, " weather")
    await delta(s, " weather", at + 10)
    await complete(s)
    assert s.finals() == [("what's the weather", 1)]
    assert not s._open_words and s._interim_buffer == "", s._open_words
    await progress(s, at + 300)
    assert s.corrections() == [] and not s._turns
    await asyncio.sleep(stt_mod._STRANDED_INTERIM_SECS + 0.1)
    assert len(commits(s)) == 1, "a backstop committed the turn's own word"


async def test_a_word_the_cut_falls_inside_is_the_turns_when_the_preview_has_it():
    # A commit with no pause behind it (the backstop) cuts inside a word: it starts before
    # the cut and ends well past it. The preview, decoded to the cut, has it whole. The
    # turn takes it -- and its later pieces, which share its positions -- and is not final
    # until no word starting before the cut can still come (audio_through_ms).
    s = Service()
    await created(s)
    await turn(s)                                  # at 1000
    await delta(s, " vertically", 700, start=300)
    await preview(s, 1000, " horizontally.")
    await progress(s, 1250, audio=900)
    assert s._turns, "final while a word starting before the cut could still come"
    await delta(s, " horizontally", 1400, start=800)
    await delta(s, ".", 1400, start=800)
    await progress(s, 1400, audio=1000)
    assert not s._turns and s.corrections() == [], s.corrections()
    assert not s._open_words and s._interim_buffer == ""


async def test_a_words_later_pieces_follow_it_into_its_turn():
    s = Service(peeks=True)
    await created(s)
    await vad_start(s)
    await audio(s, 1000)
    await delta(s, " to", 700)
    await vad_stop(s, stop_secs=0.2)
    at = s._peek.at_ms
    await preview(s, at, " 1300.")
    await complete(s)
    for piece in (" 1", "3", "0", "0", "."):
        await delta(s, piece, at + 60, start=at - 300)
    await progress(s, at + 300)
    assert not s._turns and s.corrections() == [], s.corrections()
    assert not s._open_words


async def test_a_preview_soon_after_a_commit_does_not_ask_the_turn_befores_word_again():
    # A commit inside a word (the backstop), then the VAD stop's commit half a second
    # later: the second preview is answered with the word the first turn's preview
    # vouched for, which the main stream has not sent yet. It is the first turn's: the
    # second turn is not asked on it again.
    s = Service()
    await created(s)
    await turn(s)                                  # at 1000
    await turn(s)                                  # at 2000
    await preview(s, 1000, " further?")
    await preview(s, 2000, " further? Okay.")
    assert s.finals() == [("further?", 1), ("Okay.", 2)], s.finals()
    await delta(s, " further", 1150, start=800)
    await delta(s, "?", 1150, start=800)
    await delta(s, " Okay", 1800, start=1500)
    await delta(s, ".", 1800, start=1500)
    await progress(s, 2000)
    assert not s._turns and s.corrections() == [], s.corrections()


async def _settled_early(s):
    """The oldest turn waiting on its final settles now on the words in hand: the
    backstop's wall clock (the pause's cap, close_held, takes the same path)."""
    was, stt_mod._FINAL_BACKSTOP_SECS = stt_mod._FINAL_BACKSTOP_SECS, 0.0
    try:
        await progress(s, 0)
    finally:
        stt_mod._FINAL_BACKSTOP_SECS = was


async def test_a_turn_settled_early_keeps_its_vouched_word_from_the_next_turn():
    # Audit A3 (2026-11-05): the backstop (or the pause's cap) settled the first turn
    # before the word its preview vouched for came. Its provisional delivered that word.
    # The next commit's preview has it at its front, and the word, late, ends inside the
    # first turn's margin: neither may deliver it again.
    s = Service()
    await created(s)
    await turn(s)                                  # at 1000
    await preview(s, 1000, " further?")
    assert s.finals() == [("further?", 1)]
    await _settled_early(s)
    assert not s._turns, "settled"
    await turn(s)                                  # at 2000
    await preview(s, 2000, " further? Okay.")
    assert s.finals() == [("further?", 1), ("Okay.", 2)], s.finals()
    await delta(s, " further", 1150, start=800)
    await delta(s, "?", 1150, start=800)
    await delta(s, " Okay", 1800, start=1500)
    await delta(s, ".", 1800, start=1500)
    await progress(s, 2000 + stt_mod._VOUCH_MS)
    assert not s._turns and s.corrections() == [], s.corrections()
    assert not s._early, "forgotten once the bounds passed it"


async def test_a_turn_settled_early_corrects_a_late_word_the_preview_spelled_otherwise():
    # Review F2: the late word comes back spelled otherwise than the preview had it. It is
    # still the settled turn's (it ends in its stretch), not the open turn's, and its
    # final, once the bounds pass, corrects it -- once.
    s = Service()
    await created(s)
    await turn(s)                                  # at 1000
    await preview(s, 1000, " further?")
    await _settled_early(s)
    await delta(s, " farther?", 950, start=700)
    assert not s._open_words and s.interims() == [], (s._open_words, s.interims())
    await turn(s)                                  # at 2000
    await preview(s, 2000, " further? Okay.")      # the trim reads its vouching yet
    assert s.finals() == [("further?", 1), ("Okay.", 2)], s.finals()
    await delta(s, " Okay.", 1800, start=1500)
    counted = s._turn_same + s._turn_differs
    await progress(s, 2000 + stt_mod._VOUCH_MS)
    fixes = [(c.stop_n, c.final) for c in s.corrections()]
    assert fixes == [(1, "farther?")], fixes
    assert not s._early and not s._turns
    # Counted once, at its timeout: its late final is no second turn (review round 2).
    assert s._turn_same + s._turn_differs == counted + 1, "the second turn alone"


async def test_a_turn_the_decoder_s_clock_settled_is_not_kept():
    # Review F1: settled by the decoder's timeout, every word of the turn has been sent
    # (the engine's premise): what its preview still vouches for will never come, and
    # must not trim a later preview's own words.
    s = Service()
    await created(s)
    await turn(s)                                  # at 1000
    await preview(s, 1000, " further")
    await delta(s, " farther", 950, start=700)
    await progress(s, 900, decoded=1000 + stt_mod._FINAL_TIMEOUT_MS + stt_mod._VOUCH_MS)
    assert not s._turns and not s._early, "settled on the decoder's clock, not kept"
    await turn(s)                                  # at 2000
    await preview(s, 2000, " Further, I said.")
    assert s.finals()[-1] == ("Further, I said.", 2), s.finals()


async def test_a_late_word_a_later_preview_vouched_for_is_that_turn_s():
    # Review round 1 (the model, lossy previews): the first turn's preview missed its
    # word, and the turn settled early with nothing to keep; the next turn's preview has
    # the word and delivered it. Late, below the settled turn, it is the next turn's --
    # spent -- not the open turn's, which would deliver it again.
    s = Service()
    await created(s)
    await turn(s)                                  # at 1000
    await preview(s, 1000, "")
    await _settled_early(s)
    assert not s._early, "nothing it delivered to keep"
    await turn(s)                                  # at 2000
    await preview(s, 2000, " hi Okay.")
    assert s.finals()[-1] == ("hi Okay.", 2), s.finals()
    interims = list(s.interims())
    await delta(s, " hi", 900, start=700)          # late, below the settled turn
    assert not s._open_words and s.interims() == interims, s._open_words
    await delta(s, " Okay.", 1800, start=1500)
    await progress(s, 2000 + stt_mod._VOUCH_MS)
    assert s.corrections() == [] and not s._turns, s.corrections()


async def test_a_kept_turn_takes_only_its_own_stretch_and_a_word_s_pieces():
    # The turn before it settled on its bounds: a late word below that one is not the
    # kept turn's (the open turn takes it, as ever). And the rest of a word the kept turn
    # took follows it there.
    s = Service()
    await created(s)
    await turn(s)                                  # at 1000
    await preview(s, 1000, " hi")
    await delta(s, " hi", 900, start=700)
    await progress(s, 1000 + stt_mod._VOUCH_MS)    # final on its bounds
    await turn(s)                                  # at 2000
    await preview(s, 2000, " further?")
    await _settled_early(s)
    kept = s._early[0]
    assert kept.lo_ms == 1000 and s._last_drop is None, (kept.lo_ms, s._last_drop)
    await delta(s, " fur", 1900, start=1600)
    await delta(s, "ther?", 1900, start=1600)      # the same word's second piece
    assert [w for w, *_ in kept.words] == [" fur", "ther?"], kept.words
    await delta(s, " late", 500)                   # below the turn before it
    assert [w for w, *_ in s._open_words] == [" late"], s._open_words
    s._websocket = None                            # the session drops
    await s._disconnect_websocket()
    assert not s._early, "a new session's clock is not the kept turn's"


async def test_a_late_word_claims_only_a_later_turn_s_front_vouched_word():
    # Review round 2: below a settled turn, a late " a" is no later preview's "about":
    # only the first vouched word of the first turn that has any is claimed, whole. Taken,
    # "about." -- vouched for past that turn's position -- would come unvouched and be
    # delivered again.
    s = Service()
    await created(s)
    await turn(s)                                  # at 1000
    await preview(s, 1000, "")
    await _settled_early(s)
    await turn(s)                                  # at 2000
    await preview(s, 2000, " so about.")
    await delta(s, " a", 900, start=800)           # late, below the settled turn
    assert [w for w, *_ in s._open_words] == [" a"], s._open_words
    await delta(s, " so", 1500, start=1300)
    await delta(s, " about.", 2100, start=1900)    # past the cut, vouched for
    await progress(s, 2000 + stt_mod._VOUCH_MS)
    assert s.corrections() == [] and [w for w, *_ in s._open_words] == [" a"], (
        s.corrections(), s._open_words)


async def test_a_late_word_below_a_kept_turn_s_stretch_is_not_its_vouched_word():
    # Review round 3: a late " a" below a kept turn's stretch is not that turn's
    # "about" (vouched for past its position) by prefix. The front-word rule decides it:
    # " so", not " a" -- the open turn has it; "about." stays vouched, and comes once.
    s = Service()
    await created(s)
    await turn(s)                                  # at 1000
    await preview(s, 1000, "")
    await _settled_early(s)                        # nothing delivered: not kept
    await turn(s)                                  # at 2000
    await preview(s, 2000, " so about.")
    await _settled_early(s)                        # kept: its stretch from 1000
    assert len(s._early) == 1 and s._early[0].lo_ms == 1000
    await delta(s, " a", 900, start=800)           # below its stretch
    assert [w for w, *_ in s._open_words] == [" a"], s._open_words
    await delta(s, " so", 1500, start=1300)
    await delta(s, " about.", 2100, start=1900)    # past its position, vouched for
    assert [w for w, *_ in s._open_words] == [" a"], s._open_words
    await progress(s, 2000 + stt_mod._VOUCH_MS)
    assert s.corrections() == [] and not s._early, s.corrections()


async def test_a_late_word_at_the_front_of_a_kept_turn_s_preview_is_that_turn_s():
    # The genuine case of the front-word rule, for a kept turn: the settled turn's
    # preview missed its word, the next turn's has it first and delivered it, then
    # settled early too (kept). Late, below that turn's stretch, the word is its own --
    # not the open turn's, which would deliver it again.
    s = Service()
    await created(s)
    await turn(s)                                  # at 1000
    await preview(s, 1000, "")
    await _settled_early(s)
    await turn(s)                                  # at 2000
    await preview(s, 2000, " hi Okay.")
    await _settled_early(s)
    assert len(s._early) == 1
    await delta(s, " hi", 900, start=700)          # below its stretch, its front word
    assert not s._open_words, s._open_words
    await delta(s, " Okay.", 1800, start=1500)
    await progress(s, 2000 + stt_mod._VOUCH_MS)
    assert s.corrections() == [] and not s._early, s.corrections()


async def test_a_late_word_is_the_turn_s_at_whose_front_it_is_not_the_first_vouching_turn_s():
    # Audit S1 (the model at three commits, a lossy preview): the settled turn's preview
    # missed its word, and so did the next turn's, which vouches for a word of its own;
    # the third turn's preview has the late word and delivered it. Late, below the
    # settled turn, it is the third turn's -- the turn at whose front it is -- though the
    # second, asked first, waits on another word. Asked of the second alone, the open
    # turn took it and the next commit delivered it again.
    s = Service()
    await created(s)
    await turn(s)                                  # at 1000
    await preview(s, 1000, "")
    await _settled_early(s)
    await turn(s)                                  # at 2000
    await preview(s, 2000, " Okay.")
    await turn(s)                                  # at 3000
    await preview(s, 3000, " hi Okay.")            # "Okay." is the second turn's: trimmed
    assert s.finals() == [("Okay.", 2), ("hi", 3)], s.finals()
    interims = list(s.interims())
    await delta(s, " hi", 900, start=700)          # late, below the settled turn
    assert not s._open_words and s.interims() == interims, s._open_words
    assert [t.expect for t in s._turns] == [["okay"], []], [t.expect for t in s._turns]
    await delta(s, " Okay.", 1800, start=1500)
    await progress(s, 3000 + stt_mod._VOUCH_MS)
    assert s.corrections() == [] and not s._turns, s.corrections()
    await turn(s)                                  # at 4000: nothing left to deliver again
    await preview(s, 4000, "")
    assert s.finals() == [("Okay.", 2), ("hi", 3)], s.finals()


async def test_a_word_a_kept_turn_takes_unvouched_is_spent_from_the_later_turn_s_front():
    # Audit S1, the spend the front-word rule reads (the model's "waitSpend"): the kept
    # turn takes a late word of its stretch that its preview missed and a later turn's
    # had. That turn will not be sent it: left at the front of what it expects, it hid
    # the turn's next word, which -- late, below a turn settled since -- went to the
    # open turn, delivered already. The later turn waiting on its final, or kept too.
    for third_kept in (False, True):
        s = Service()
        await created(s)
        await turn(s)                              # at 1000
        await preview(s, 1000, " so")
        await _settled_early(s)
        kept = s._early[0]
        # _settled_early zeroes the backstop, a kept turn's wall-clock exit too: not
        # this one's.
        kept.kept_at += 60
        await turn(s)                              # at 2000
        await preview(s, 2000, "")
        await _settled_early(s)                    # nothing delivered: not kept
        assert s._early == [kept] and s._final_through == 2000
        await turn(s)                              # at 3000
        await preview(s, 3000, " we went")
        assert s.finals()[-1] == ("we went", 3), s.finals()
        if third_kept:
            await _settled_early(s)
        third = s._early[1] if third_kept else s._turns[0]
        await delta(s, " so", 500, start=300)
        await delta(s, " we", 800, start=600)      # the kept turn's stretch, unvouched
        await delta(s, " went", 1500, start=900)   # below the second turn, the third's
        assert not s._open_words, (third_kept, s._open_words)
        assert [w for w, *_ in kept.words] == [" so", " we"], kept.words
        assert [w for w, *_ in third.words] == [" went"] and not third.expect, third
        await progress(s, 3000)
        # Each turn's final says where the word is: the kept turn's adds it, the
        # third's drops it. Once each.
        fixes = [(c.stop_n, c.final) for c in s.corrections()]
        assert fixes == [(1, "so we"), (3, "went")], (third_kept, fixes)
        assert not s._early and not s._turns


async def test_a_word_a_kept_turn_takes_unvouched_is_spent_from_a_peek_s_preview():
    # The same beside the stop's peek (the shipped default; audit S3): the peek's
    # preview, held for its adoption, has the kept turn's late word at its front. The
    # kept turn takes it, and the turn that adopts the peek does not vouch for it.
    s = Service(peeks=True)
    await created(s)
    await vad_start(s)
    await audio(s, 1000)
    await s._send_commit(final=True, why="backstop")        # at 1000, the VAD stuck
    await preview(s, 1000, " so")
    await _settled_early(s)
    kept = s._early[0]
    await audio(s, 1000)
    await vad_stop(s)                                         # the peek at 2000
    at = s._peek.at_ms
    await preview(s, at, " we went")
    await delta(s, " so", 500, start=300)
    await delta(s, " we", 800, start=600)                    # the kept turn's stretch
    await delta(s, " went", at - 200, start=at - 500)        # the open turn's, to adopt
    assert s._peek.msg["delta"] == " went", s._peek.msg
    assert [w for w, *_ in kept.words] == [" so", " we"], kept.words
    await complete(s)                                         # adopts the peek
    assert not s._open_words and not s._turns[0].expect, s._turns[0].expect
    await progress(s, at)
    assert [c.final for c in s.corrections()] == ["so we", "went"], s.corrections()
    assert not s._early and not s._turns


async def test_a_kept_turn_whose_bounds_never_move_goes_after_the_backstop_s_wait():
    s = Service()
    await created(s)
    await turn(s)                                  # at 1000
    await preview(s, 1000, " further?")
    await _settled_early(s)
    assert len(s._early) == 1
    s._early[0].kept_at -= stt_mod._FINAL_BACKSTOP_SECS + 1
    await progress(s, 0)                           # the engine stopped reporting
    assert not s._early and s.corrections() == []


async def test_a_late_word_below_a_turn_settled_early_is_not_delivered_again():
    s = Service()
    await created(s)
    await turn(s)                                  # at 1000
    await preview(s, 1000, " so")
    assert s.finals() == [("so", 1)]
    await _settled_early(s)
    interims = list(s.interims())
    await delta(s, " so", 900)                     # late, below the settled turn
    assert s.interims() == interims and not s._open_words, (
        "a word its provisional delivered, announced again for the open turn")
    await delta(s, " later", 1500)                 # the caller's next word: the open turn's
    assert s._open_words and s._open_words[0][0] == " later"


async def test_the_turn_before_s_words_are_trimmed_past_one_its_preview_missed():
    # The earlier preview missed its turn's first word but had its second; the later
    # preview has both. The second is the earlier turn's and is not asked again; the
    # first, which the earlier turn never vouched for, stays (its final adds it there).
    s = Service()
    await created(s)
    await turn(s)                                  # at 1000
    await delta(s, " so", 300, start=100)
    await turn(s)                                  # at 2000
    await preview(s, 1000, " true.")
    await preview(s, 2000, " very true. Thanks.")
    assert s.finals() == [("so true.", 1), ("very Thanks.", 2)], s.finals()


async def test_the_turn_before_s_words_are_trimmed_past_one_the_later_preview_lacks():
    # The earlier preview vouched for two words; the later preview lacks the first (a
    # lossy drain) and has the second: it is still the earlier turn's, not asked again.
    s = Service()
    await created(s)
    await turn(s)                                  # at 1000
    await turn(s)                                  # at 2000
    await preview(s, 1000, " very true.")
    await preview(s, 2000, " true. Thanks.")
    assert s.finals() == [("very true.", 1), ("Thanks.", 2)], s.finals()


async def test_a_reclaimed_word_s_later_pieces_follow_it_into_the_turn():
    # Its first pieces came in between the peek's preview and the verdict, and the
    # adopted turn took them back from the open turn; the rest come after: they follow.
    s = Service(peeks=True)
    await created(s)
    await vad_start(s)
    await audio(s, 1000)
    await delta(s, " to", 700)
    await vad_stop(s, stop_secs=0.2)
    at = s._peek.at_ms
    await preview(s, at, " 1300.")
    for piece in (" 1", "3"):
        await delta(s, piece, at + 60, start=at - 300)
    await complete(s)                              # adopts the peek, takes them back
    for piece in ("0", "0", "."):
        await delta(s, piece, at + 60, start=at - 300)
    await progress(s, at + 300)
    assert not s._open_words and s.corrections() == [], (s._open_words, s.corrections())


async def test_a_word_past_the_cut_the_preview_did_not_have_is_the_next_turns():
    s = Service(peeks=True)
    await created(s)
    await vad_start(s)
    await audio(s, 1000)
    await delta(s, " last", 400)
    await delta(s, " week", 700)
    await vad_stop(s)
    at = s._peek.at_ms
    await preview(s, at, "")
    await complete(s)
    await delta(s, " I", at + 50)              # the next utterance's first word
    assert s.interims()[-1] == " I" and [w for w, *_ in s._open_words] == [" I"]
    await progress(s, at + 300)
    assert s.corrections() == []


async def test_a_barge_in_with_an_empty_preview_closes_on_its_final():
    # Over the bot the preview can be empty while the main stream has the words: the
    # turn closes on the final, stamped with its stop, so the words are decided as the
    # barge-in they are (the pause still holding the reply) -- not a wordless close now
    # and the words later, unpaused, as words of no stop.
    s = Service(peeks=True)
    await created(s)
    await s.process_frame(BotStartedSpeakingFrame(), UP)
    await vad_start(s)
    await audio(s, 600)
    await vad_stop(s)
    await preview(s, 600, "")
    assert s.finals() == [] and s.of(SegmentDoneFrame) == [], "closed on the empty preview"
    await delta(s, " Stop.", 450)
    await progress(s, 600)
    assert s.finals() == [("Stop.", 1)]


async def test_a_barge_in_heard_only_as_the_bots_own_words_closes_on_its_final():
    # The room mic over the bot: the provisional is the bot's reply heard back, which the
    # echo guard takes off whole. As with an empty preview, the turn closes on its final,
    # stamped with its stop -- the caller's "stop" is the barge-in, not new words after it.
    from teaport_brain import echo_guard
    class Clock:
        t = 100.0

        def __call__(self):
            return self.t
    clock = Clock()
    s = Service()
    await created(s)
    s.echo_guard = echo_guard.EchoGuard(clock=clock)
    for w in "the weather today is sunny and warm".split():
        s.echo_guard.bot.played(w)              # a word every 0.3 s
        clock.t += 0.3
    clock.t = 100.5                             # its echo starts arriving 0.5 s in
    await s.process_frame(BotStartedSpeakingFrame(), UP)
    await vad_start(s)
    await audio(s, 1000)
    for w, e in ((" the", 200), (" weather", 400), (" today", 600), (" is", 700)):
        await delta(s, w, e)
    await vad_stop(s)
    await preview(s, 1000, " sunny")
    assert s.finals() == [] and s.of(SegmentDoneFrame) == [], "closed on the bot's words"
    await delta(s, " sunny", 800)
    await delta(s, " stop", 950)
    await progress(s, 1000)
    assert s.finals() == [("stop", 1)], s.finals()


async def test_a_barge_in_waiting_on_its_final_holds_the_reply_s_pause():
    # The pause resumes TEAPORT_BARGE_PAUSE_RESUME_S after the caller stops; a barge-in
    # whose final comes later (the decoder behind, ~2 s on the box) holds it until its
    # close, so a lone "Stop." is decided with the reply paused -- the unpaused guard
    # would drop it as one word.
    import time
    import test_barge_pause as tbp
    from pipecat.frames.frames import (TTSAudioRawFrame, VADUserStartedSpeakingFrame,
                                       VADUserStoppedSpeakingFrame)
    out, p, task, run = await tbp._pauser_rig()           # resumes 0.3 s after a stop
    try:
        await task.queue_frames([TTSAudioRawFrame(tbp._pcm(0), tbp.SR, 1, context_id="r")])
        await task.queue_frame(BotStartedSpeakingFrame(), UP)
        await asyncio.sleep(0.05)
        s = Service()
        await created(s)
        s.barge_hold = lambda on: p.hold_resume(on, who="the turn's final")
        await s.process_frame(BotStartedSpeakingFrame(), UP)
        await task.queue_frame(VADUserStartedSpeakingFrame())
        await vad_start(s)
        await audio(s, 600)
        await asyncio.sleep(0.4)                          # 0.4 s of speech: no blip
        await task.queue_frame(VADUserStoppedSpeakingFrame())
        await vad_stop(s)
        await preview(s, 600, "")                         # over the bot: deferred
        await asyncio.sleep(tbp.RESUME_S + 0.4)           # past the resume window
        assert [c[1] for c in out.calls] == [True], f"resumed under the deferral {out.calls}"
        await delta(s, " Stop.", 450)
        await progress(s, 600)
        assert s.finals() == [("Stop.", 1)]
        assert [c[1] for c in out.calls] == [True], "resumed before the close went out"
        # Its close out, the hold is let go: a quiet line resumes on the window.
        await asyncio.sleep(tbp.RESUME_S + 0.2)
        assert [c[1] for c in out.calls] == [True, False], out.calls
        # And the judge letting go does not let go a turn's hold, nor the other way.
        p._paused, p._holds = True, set()
        p.hold_resume(True, who="the turn's final")
        p.hold_resume(True)
        p.hold_resume(False)
        assert p._held and p._resume_task is None
    finally:
        await task.cancel()
        await run


async def test_the_pause_s_cap_closes_a_held_barge_in_before_it_resumes():
    # The decoder far behind, the end bound frozen: the barge-in's final never comes
    # before the pause's cap. At the cap it closes on the words in hand, and the start
    # strategy sees that close with the reply still paused -- though the close goes down
    # through seven processors' queues as data and the resume would come up past every
    # queue, as a system frame, from right below the aggregator: the cap gives the close
    # its grace. "Stop." then takes the turn, as a stop word over a paused reply does.
    from pipecat.audio.turn.smart_turn.base_smart_turn import SmartTurnParams
    from pipecat.frames.frames import TTSAudioRawFrame
    from pipecat.pipeline.pipeline import Pipeline
    from pipecat.workers.runner import WorkerRunner
    from pipecat.pipeline.worker import PipelineParams, PipelineWorker
    from pipecat.processors.aggregators.llm_context import LLMContext
    from pipecat.processors.aggregators.llm_response_universal import (
        LLMContextAggregatorPair)
    from pipecat.processors.frame_processor import FrameProcessor
    from pipecat.turns.user_turn_strategies import UserTurnStrategies
    from test_turn_text_peek import Gated
    from teaport_brain.agent_session import user_aggregator_params
    from teaport_brain.barge_pause import (BargeInPauser, PauseAwareMinWordsStrategy,
                                           PlayoutPauseFrame)
    from teaport_brain.endpointing import LateStartTurnStopStrategy
    from teaport_brain.taken_turn import TakenWords

    class Hop(FrameProcessor):
        async def process_frame(self, frame, direction):
            await super().process_frame(frame, direction)
            await self.push_frame(frame, direction)

    class Transport(Hop):
        """The output transport: announces a pause change both ways."""
        def __init__(self):
            super().__init__()
            self.calls = []

        def playout_tail_secs(self):
            return None

        async def set_playout_paused(self, paused):
            self.calls.append(paused)
            await self.push_frame(PlayoutPauseFrame(paused=paused))
            await self.push_frame(PlayoutPauseFrame(paused=paused), UP)

    was = stt_mod.TURN_TEXT, stt_mod.PREVIEW_AT_STOP
    stt_mod.TURN_TEXT, stt_mod.PREVIEW_AT_STOP = "slice", False
    try:
        stt = TeaportSTTService(url="ws://127.0.0.1:1/none")
    finally:
        stt_mod.TURN_TEXT, stt_mod.PREVIEW_AT_STOP = was
    start = PauseAwareMinWordsStrategy(min_words=2)
    start.taken_words = TakenWords()
    analyzer = Gated(sample_rate=SAMPLE_RATE, params=SmartTurnParams(stop_secs=0.3))
    analyzer.gate.set()
    pair = LLMContextAggregatorPair(
        LLMContext([{"role": "system", "content": "be brief"}]),
        user_params=user_aggregator_params(
            user_turn_strategies=UserTurnStrategies(
                start=[start], stop=[LateStartTurnStopStrategy(turn_analyzer=analyzer)]),
            user_turn_stop_timeout=3600))
    out = Transport()
    p = BargeInPauser(out, resume_secs=0.8, max_secs=1.5)
    stt.barge_hold = lambda on: p.hold_resume(on, who="the turn's final")
    p.before_cap = stt.close_held
    seen = []
    strategy_frame = start.process_frame

    async def spy(frame):
        if isinstance(frame, PlayoutPauseFrame):
            seen.append("paused" if frame.paused else "resumed")
        elif isinstance(frame, FinalTranscriptionFrame):
            seen.append(frame.text)
        return await strategy_frame(frame)
    start.process_frame = spy
    task = PipelineWorker(Pipeline([stt] + [Hop() for _ in range(7)] + [pair.user(), p, out]),
                        params=PipelineParams(audio_in_sample_rate=SAMPLE_RATE),
                        cancel_on_idle_timeout=False)
    started = asyncio.Event()

    @task.event_handler("on_pipeline_started")
    async def _started(_task, _frame):
        started.set()
    run = asyncio.create_task(WorkerRunner(handle_sigint=False).run(task))
    try:
        await asyncio.wait_for(started.wait(), 5)
        stt._websocket = WireRecorder()
        stt._session_origin = stt._sent_samples
        await created(stt)
        await task.queue_frames([TTSAudioRawFrame(b"\0" * 640, SAMPLE_RATE, 1, context_id="r")])
        await out.push_frame(BotStartedSpeakingFrame(), UP)
        await asyncio.sleep(0.1)
        await task.queue_frame(VADUserStartedSpeakingFrame(start_secs=0.2))
        for _ in range(600 // CHUNK_MS):
            await task.queue_frame(InputAudioRawFrame(audio=CHUNK, sample_rate=SAMPLE_RATE,
                                                      num_channels=1))
        await asyncio.sleep(0.4)
        await task.queue_frame(VADUserStoppedSpeakingFrame(stop_secs=0.2))
        for _ in range(50):
            if commits(stt):
                break
            await asyncio.sleep(0.02)
        assert len(commits(stt)) == 1 and stt._turns, "the stop over the bot commits a turn"
        await preview(stt, stt._turns[-1].at_ms, "")      # held
        await delta(stt, " Stop.", 400, start=100)        # in hand; the final never comes
        assert p.paused and p._holds == {"the turn's final"}
        await asyncio.sleep(2.0)                          # past the cap
        assert seen[:2] == ["paused", "Stop."], f"the close came after the resume: {seen}"
        assert p.cancels == 1 and p.resumes == 0, (p.cancels, p.resumes)
        assert start.taken_words.why("Stop.") is None and not stt._turns
    finally:
        await task.cancel()
        await run


async def test_the_cap_s_close_says_what_became_of_a_turn_before_the_barge_in():
    # A turn before the held barge-in, its final still to come: finals settle in order,
    # so at the cap it settles as its provisional text, ahead of its final -- and its log
    # line says so, not that it held the pause.
    s = Service()
    await created(s)
    s.barge_hold = lambda on: None
    assert await s.close_held() is False, "nothing held, nothing closed"
    await turn(s)                                     # at 1000
    await preview(s, 1000, " hi there")
    await s.process_frame(BotStartedSpeakingFrame(), UP)
    await vad_start(s)
    await audio(s, 600)
    await vad_stop(s)                                 # the barge-in, at 1600
    await preview(s, 1600, "")                        # held
    await delta(s, " Stop.", 1400)
    lines, sink = _lines()
    try:
        assert await s.close_held() is True
    finally:
        stt_mod.logger.remove(sink)
    first = next(line for line in lines if "VAD stop 1:" in line)
    assert ("its final not waited for: a barge-in after it closes at the reply's pause "
            "cap" in first and "settled as its provisional text; its late words stay "
            "its own, and its final, once the bounds pass it, still corrects it"
            in first), first
    second = next(line for line in lines if "VAD stop 2:" in line)
    assert "the reply's pause at its cap" in second and "closed on the 1 word" in second
    assert s.finals() == [("hi there", 1), ("Stop.", 2)] and not s._turns, s.finals()
    # Audit A3 at the cap: the first turn's words, late, are its own -- not the open
    # turn's, nor delivered again -- and its final, once the bounds pass, matches.
    await delta(s, " hi", 600, start=300)
    await delta(s, " there", 900, start=650)
    assert not s._open_words, s._open_words
    await progress(s, 1600 + stt_mod._VOUCH_MS)
    assert s.corrections() == [] and not s._early, s.corrections()


async def test_two_held_barge_ins_hold_the_pause_until_the_last_one_closes():
    s = Service()
    await created(s)
    held = []
    s.barge_hold = held.append
    await s.process_frame(BotStartedSpeakingFrame(), UP)
    for _ in range(2):
        await vad_start(s)
        await audio(s, 600)
        await vad_stop(s)
    await preview(s, 600, "")
    await preview(s, 1200, "")
    assert held == [True, True], held                 # each holds (the pause may be new)
    await delta(s, " Stop.", 450)
    await progress(s, 600)                            # the first closes
    assert held == [True, True], f"the first of two let go the pause: {held}"
    await delta(s, " now.", 1000)
    await progress(s, 1200)
    assert held == [True, True, False] and s.finals() == [("Stop.", 1), ("now.", 2)], (
        held, s.finals())


async def test_a_held_barge_in_after_an_interruption_ended_the_pause_holds_the_new_one():
    # The first barge-in waits on its final, holding the pause; the reply is interrupted
    # some other way, and the pauser ends the pause and forgets its holds. The caller
    # barges in again over the next reply, and that turn waits on its final too: it
    # holds the new pause, whose quiet window must not resume it meanwhile.
    import test_barge_pause as tbp
    from pipecat.frames.frames import InterruptionFrame, TTSAudioRawFrame
    out, p, task, run = await tbp._pauser_rig(max_secs=5.0)
    try:
        s = Service()
        await created(s)
        s.barge_hold = lambda on: p.hold_resume(on, who="the turn's final")
        await s.process_frame(BotStartedSpeakingFrame(), UP)
        await task.queue_frames([TTSAudioRawFrame(tbp._pcm(0), tbp.SR, 1, context_id="r")])
        await task.queue_frame(BotStartedSpeakingFrame(), UP)
        await asyncio.sleep(0.05)
        for n, at in ((1, 600), (2, 1200)):
            await p.on_onset(True)                        # the pause
            await vad_start(s)
            await audio(s, 600)
            await vad_stop(s)
            await p.on_onset(False)
            await preview(s, at, "")                      # held, its final to come
            assert p.paused and p._holds == {"the turn's final"}, (n, p.paused, p._holds)
            if n == 1:
                await task.queue_frame(InterruptionFrame())   # the reply cut another way
                await asyncio.sleep(0.05)
                assert not p.paused and not p._holds
        await asyncio.sleep(tbp.RESUME_S + 0.2)
        assert p.paused, "the quiet window resumed the pause a held barge-in waits on"
        await delta(s, " Stop.", 450)
        await progress(s, 600)                            # the first closes
        assert p._holds == {"the turn's final"}, p._holds
        await delta(s, " now.", 1000)
        await progress(s, 1200)                           # the second: the pause let go
        assert not p._holds and s.finals() == [("Stop.", 1), ("now.", 2)], (
            p._holds, s.finals())
    finally:
        await task.cancel()
        await run


async def test_a_lost_session_closes_a_deferred_turn_on_the_words_in_hand():
    from teaport_brain.endpointing import SegmentResetFrame
    s = Service()
    await created(s)
    held = []
    s.barge_hold = held.append
    await s.process_frame(BotStartedSpeakingFrame(), UP)
    await vad_start(s)
    await audio(s, 600)
    await vad_stop(s)
    await preview(s, 600, "")                         # deferred, the pause held
    await delta(s, " Stop.", 450)                     # its word in hand, no final yet
    s._websocket = None                               # the session goes
    await s._disconnect_websocket()
    assert s.finals() == [("Stop.", 1)] and held == [True, False], (s.finals(), held)
    order = [type(f).__name__ for f in s.pushed
             if isinstance(f, (FinalTranscriptionFrame, SegmentResetFrame))]
    assert order == ["FinalTranscriptionFrame", "SegmentResetFrame"], order


async def test_a_turn_after_one_still_owing_its_words_waits_on_its_own_final():
    # The earlier turn put nothing with words on at its preview -- deferred over the bot,
    # cut short, or an empty provisional -- and the next commit comes before its final:
    # the next preview has its words too (unsent then). Each turn delivers its own words,
    # in order, once.
    s = Service()                                     # deferred over the bot
    await created(s)
    await s.process_frame(BotStartedSpeakingFrame(), UP)
    for _ in range(2):
        await vad_start(s)
        await audio(s, 600)
        await vad_stop(s)
    await preview(s, 600, "")
    await preview(s, 1200, " Stop. Go back.")
    assert s.finals() == [], s.finals()
    await delta(s, " Stop.", 450)
    await delta(s, " Go", 900)
    await delta(s, " back.", 1100)
    await progress(s, 1400)
    assert s.finals() == [("Stop.", 1), ("Go back.", 2)] and s.corrections() == []

    s = Service()                                     # cut short
    await created(s)
    await turn(s)
    await s._handle_message({"type": "transcription.preview", "through_ms": 1000,
                             "delta": " wea", "complete": False})
    await turn(s)
    await preview(s, 2000, " weather today?")
    await delta(s, " weather", 900)
    await delta(s, " today?", 1800)
    await progress(s, 2200)
    assert s.finals() == [("weather", 1), ("today?", 2)] and s.corrections() == []

    s = Service()                                     # an empty provisional
    await created(s)
    await turn(s)
    await preview(s, 1000, "")
    await turn(s)
    await preview(s, 2000, " Yes. And also tea.")
    await delta(s, " Yes.", 900)
    for w, e in ((" And", 1300), (" also", 1500), (" tea.", 1800)):
        await delta(s, w, e)
    await progress(s, 2200)
    assert s.finals() == [("Yes.", NO_STOP), ("And also tea.", 2)], s.finals()
    assert s.corrections() == []


async def test_a_peek_previewed_while_a_turn_owed_words_waits_even_once_that_settled():
    # The backstop's turn has an empty preview; the VAD stop's peek is answered with that
    # turn's unsent word; then that turn's final delivers it, and only then the verdict
    # adopts the peek. The peek's text was taken while the word was owed: the turn waits
    # on its own final and does not deliver the word again.
    s = Service(peeks=True)
    await created(s)
    await vad_start(s)
    await audio(s, 1000)
    await s._send_commit(final=True, why="backstop")        # at 1000, the VAD stuck
    await preview(s, 1000, "")
    await audio(s, 300)
    await vad_stop(s)                                         # the peek at 1300
    at = s._peek.at_ms
    await preview(s, at, " Yes. Please.")
    await delta(s, " Yes.", 900)
    await progress(s, 1000)                                   # the first turn's final
    assert s.finals() == [("Yes.", NO_STOP)], s.finals()
    await complete(s)                                         # adopts the peek
    await delta(s, " Please.", 1250)
    await progress(s, at)        # final at its position: "Yes.", the first turn's, is spent
    assert s.finals() == [("Yes.", NO_STOP), ("Please.", 1)], s.finals()


async def test_a_word_said_again_past_the_next_cut_stays_the_next_turn_s():
    # The earlier preview has the word; the later one has it too, trimmed as the earlier
    # turn's, then the later turn's own, the same word again past its cut. The earlier
    # turn's arriving is not spent from the later one: that was its own.
    s = Service()
    await created(s)
    await turn(s)                                  # at 1000
    await delta(s, " so", 300, start=100)
    await turn(s)                                  # at 2000
    await preview(s, 1000, " true.")
    await preview(s, 2000, " true. True.")
    assert s.finals() == [("so true.", 1), ("True.", 2)], s.finals()
    await delta(s, " true.", 1100, start=900)     # the first turn's, past its cut
    await delta(s, " True.", 2100, start=1900)    # the second's own, past its cut
    await progress(s, 2300, audio=2100)
    assert not s._turns and s.corrections() == [], s.corrections()
    assert not s._open_words and s._interim_buffer == ""


async def test_a_late_word_is_spent_from_a_later_preview_only_as_a_whole_word():
    # The earlier turn's word its preview lacked arrives: "the" is not the later turn's
    # "there", which it still vouches for past its cut.
    s = Service()
    await created(s)
    await turn(s)                                  # at 1000
    await delta(s, " so", 300, start=100)
    await turn(s)                                  # at 2000
    await preview(s, 1000, "")
    await preview(s, 2000, " there.")
    await delta(s, " the", 900, start=700)        # the first turn's, its preview lacked it
    await delta(s, " there.", 2100, start=1900)   # the second's own, past its cut
    await progress(s, 2300, audio=2100)
    assert [(c.stop_n, c.kind) for c in s.corrections()] == [(1, "adds")], s.corrections()
    assert not s._turns and not s._open_words and s._interim_buffer == ""


async def test_a_word_in_pieces_is_spent_from_a_later_preview_once_whole():
    # The turn before's preview was empty: the later one has its word at the front. It
    # comes in two pieces; once whole it is spent there, and the later turn is final at
    # its position.
    s = Service()
    await created(s)
    await turn(s)                                  # at 1000
    await turn(s)                                  # at 2000
    await preview(s, 1000, "")
    await preview(s, 2000, " 1300. Thanks.")
    assert s.finals() == [], s.finals()
    for piece in (" 13", "00."):
        await delta(s, piece, 950, start=600)
    await delta(s, " Thanks.", 1800, start=1500)
    await progress(s, 2000)
    assert s.finals() == [("1300.", NO_STOP), ("Thanks.", 2)], s.finals()


async def test_a_late_word_is_spent_before_the_bound_that_follows_it():
    # The same, the turn before's word the last to come: the progress after it ends it,
    # and the later turn, whose preview had only that word, is final at its position.
    s = Service()
    await created(s)
    await turn(s)                                  # at 1000
    await turn(s)                                  # at 2000
    await preview(s, 1000, "")
    await preview(s, 2000, " 1300.")
    for piece in (" 13", "00."):
        await delta(s, piece, 950, start=600)
    await progress(s, 2000)
    assert s.finals() == [("1300.", NO_STOP)] and not s._turns, (s.finals(), s._turns)


async def test_a_late_word_is_spent_from_the_first_later_turn_only():
    # Three turns: the first's preview empty, the second's with the first's word at its
    # front, the third's trimmed of it and ending in its own same word past its cut. The
    # first's word, when it comes, is spent from the second only.
    s = Service()
    await created(s)
    await turn(s)                                  # at 1000
    await turn(s)                                  # at 2000
    await turn(s)                                  # at 3000
    await preview(s, 1000, "")
    await preview(s, 2000, " Yes. Go.")
    await preview(s, 3000, " Yes. Go. Yes.")
    await delta(s, " Yes.", 900)                   # the first turn's, late
    await delta(s, " Go.", 1800)                   # the second's
    await delta(s, " Yes.", 3100, start=2900)     # the third's own, past its cut
    await progress(s, 3300, audio=3100)
    assert s.finals() == [("Yes.", NO_STOP), ("Go.", 2), ("Yes.", 3)], s.finals()
    assert not s._turns and not s._open_words and s.corrections() == []


async def test_a_late_word_is_spent_from_the_first_later_turn_that_has_it():
    # The second turn's preview lacks the first turn's word (a lossy drain); the third's
    # has it, untrimmed, at its front. The word is spent there, and the third turn is
    # final at its position.
    s = Service()
    await created(s)
    for _ in range(3):
        await turn(s)                              # at 1000, 2000, 3000
    await preview(s, 1000, "")
    await preview(s, 2000, " Go.")
    await preview(s, 3000, " Yes. Go. Now.")
    await delta(s, " Yes.", 900)                   # the first turn's, late
    await delta(s, " Go.", 1800)                   # the second's
    await delta(s, " Now.", 2800)                  # the third's
    await progress(s, 3000)
    assert s.finals() == [("Yes.", NO_STOP), ("Go.", 2), ("Now.", 3)], s.finals()
    assert not s._turns and not s._open_words


async def test_a_late_word_a_turn_was_spent_is_not_spent_from_the_peek_too():
    # Two backstop turns, the first's preview empty, the second's the first's word; the
    # stop's peek has it trimmed, then its own same word. The first's word, when it
    # comes, is the second's to spend: the peek keeps its own.
    s = Service(peeks=True)
    await created(s)
    await vad_start(s)
    await audio(s, 1000)
    await s._send_commit(final=True, why="backstop")        # at 1000, the VAD stuck
    await preview(s, 1000, "")
    await audio(s, 1000)
    await s._send_commit(final=True, why="backstop")        # at 2000
    await preview(s, 2000, " Yes.")
    await audio(s, 300)
    await vad_stop(s)                                         # the peek at 2300
    at = s._peek.at_ms
    await preview(s, at, " Yes. Yes.")
    await delta(s, " Yes.", 900)                              # the first turn's, late
    await progress(s, 2000)
    await complete(s)                                         # adopts the peek
    await delta(s, " Yes.", at + 100, start=at - 200)        # its own, past its cut
    await progress(s, at + 300, audio=at + 100)
    assert s.finals() == [("Yes.", NO_STOP), ("Yes.", 1)], s.finals()
    assert not s._turns and not s._open_words, s._open_words


async def test_two_late_words_in_a_row_are_each_spent():
    # The turn before's preview was empty; both its words come late, one after the
    # other: each is spent from the later preview's front, and that turn is final at its
    # position.
    s = Service()
    await created(s)
    await turn(s)                                  # at 1000
    await turn(s)                                  # at 2000
    await preview(s, 1000, "")
    await preview(s, 2000, " Yes, please. Go.")
    await delta(s, " Yes,", 700, start=500)
    await delta(s, " please.", 900, start=700)
    await delta(s, " Go.", 1800, start=1500)
    await progress(s, 2000)
    assert s.finals() == [("Yes, please.", NO_STOP), ("Go.", 2)], s.finals()


async def test_a_late_word_is_spent_from_a_peek_s_preview_only_as_a_whole_word():
    # The backstop's turn has an empty preview; its late "the" is not the peek's own
    # "there", which the adopted turn still vouches for past its cut.
    s = Service(peeks=True)
    await created(s)
    await vad_start(s)
    await audio(s, 1000)
    await s._send_commit(final=True, why="backstop")        # at 1000, the VAD stuck
    await preview(s, 1000, "")
    await audio(s, 300)
    await vad_stop(s)                                         # the peek at 1300
    at = s._peek.at_ms
    await preview(s, at, " there.")
    await delta(s, " the", 900, start=700)                    # the first turn's
    await progress(s, 1000)                                   # the first turn's final
    await complete(s)                                         # adopts the peek
    await delta(s, " there.", at + 100, start=at - 200)      # its own, past its cut
    await progress(s, at + 300, audio=at + 100)
    assert s.finals() == [("the", NO_STOP), ("there.", 1)], s.finals()
    assert not s._turns and not s._open_words, s._open_words


async def test_no_speculation_on_a_peek_while_an_earlier_turn_owes_words():
    s = Service(peeks=True)
    await created(s)
    await vad_start(s)
    await audio(s, 1000)
    await s._send_commit(final=True, why="backstop")        # at 1000: an empty preview
    await preview(s, 1000, "")
    await audio(s, 300)
    await vad_stop(s)
    await preview(s, s._peek.at_ms, " Yes. Please.")
    assert s.of(SpeechPreviewFrame) == [], "speculated on words an earlier turn owes"


async def test_a_turn_after_one_of_only_the_bot_s_words_waits_on_its_final():
    # Only the bot's own words heard back went on (a wordless close): that turn's final
    # may still deliver the caller's words, so the next turn goes after them.
    from teaport_brain import echo_guard

    class Clock:
        t = 100.0

        def __call__(self):
            return self.t
    clock = Clock()
    s = Service()
    await created(s)
    s.echo_guard = echo_guard.EchoGuard(clock=clock)
    for w in "the weather today is sunny and warm".split():
        s.echo_guard.bot.played(w)
        clock.t += 0.3
    clock.t = 100.5
    await vad_start(s)
    await audio(s, 1000)
    for w, e in ((" the", 200), (" weather", 400), (" today", 600), (" is", 700)):
        await delta(s, w, e)
    await vad_stop(s)
    await complete(s)                                         # at 1000, not over the bot
    await preview(s, 1000, " sunny")
    assert s.finals() == [] and [f.stop_n for f in s.of(SegmentDoneFrame)] == [1]
    await turn(s)                                             # at 2000
    await preview(s, 2000, " stop now.")
    assert s.finals() == [], "went on ahead of the turn before's words"


async def test_a_wake_turn_after_room_talk_the_gate_kept_does_not_wait():
    # The gate asleep keeps the room's words (nothing goes on, and the final is left as
    # it went): a turn after it owes it nothing and goes on at its preview.
    from teaport_brain import wake_gate
    from teaport_brain.wake_words import parse_phrases
    s = Service()
    await created(s)
    s.wake_gate = wake_gate.WakeGate(parse_phrases("hey teaport"),
                                     store=wake_gate.MicConversation())
    await turn(s)                                  # at 1000: the room talking
    await delta(s, " nice", 400)
    await preview(s, 1000, " weather")
    await turn(s)                                  # at 2000: the wake
    await preview(s, 2000, " Hey Teaport, what time?")
    assert not s.wake_gate.asleep and s.finals() == [("what time?", 2)], s.finals()


async def test_an_empty_provisionals_words_go_through_the_wake_gate():
    from teaport_brain import wake_gate
    from teaport_brain.wake_words import parse_phrases
    s = Service(peeks=True)
    await created(s)
    s.wake_gate = wake_gate.WakeGate(parse_phrases("hey teaport"),
                                     store=wake_gate.MicConversation())
    await turn(s)
    await preview(s, 1000, "")
    for w, e in ((" Hey", 300), (" Teaport,", 500), (" what", 700), (" time?", 900)):
        await delta(s, w, e)
    await progress(s, 1000)
    assert not s.wake_gate.asleep and s.finals() == [("what time?", NO_STOP)], s.finals()


async def test_an_engine_with_the_preview_but_no_progress_runs_on_segments():
    s = Service(peeks=True)
    await s._handle_message({"type": "session.created", "id": "s", "created": 1,
                             "capabilities": ["transcription.preview"]})
    assert not s._slicing


async def test_a_dropped_word_then_a_backstop_is_counted():
    s = Service()
    await created(s)
    lines = []
    sink = stt_mod.logger.add(lambda m: lines.append(m.record["message"]), level="INFO")
    try:
        await vad_start(s)
        await audio(s, 1000)
        await delta(s, " capital", 500)
        await vad_stop(s)
        await complete(s)
        await preview(s, 1000, " cities")
        await delta(s, " cities", 1500)        # past the cut by more than the margin
        await progress(s, 1000 + stt_mod._VOUCH_MS)
        assert [c.kind for c in s.corrections()] == ["drops"]
        await asyncio.sleep(stt_mod._STRANDED_INTERIM_SECS + 0.1)
        assert any("[TURN]" in m and "backstop" in m and "dropped" in m for m in lines), lines
    finally:
        stt_mod.logger.remove(sink)


# ---- nothing waits on a final (the 2026-10-27 engine review) ----------------------------

def _lines():
    lines = []
    return lines, stt_mod.logger.add(lambda m: lines.append(m.record["message"]), level="INFO")


async def test_a_final_that_never_comes_times_out_on_the_decoded_clock():
    # end_through_ms freezes through the pause (the engine's 03e4223 prototype): it settles
    # as its provisional text once the decoder is _FINAL_TIMEOUT_MS past its position (and
    # the margin, its preview vouching for a word still to come).
    s = Service()
    await created(s)
    lines, sink = _lines()
    due = 1000 + stt_mod._FINAL_TIMEOUT_MS + stt_mod._VOUCH_MS
    try:
        await turn(s)
        await delta(s, " hi", 500)
        await preview(s, 1000, " there")
        assert s.finals() == [("hi there", 1)]
        await progress(s, 520, decoded=due - 100)
        assert len(s._turns) == 1, "settled before its timeout"
        await progress(s, 520, decoded=due)
        assert not s._turns and s.corrections() == []
        assert any("[TURN]" in m and "final timeout" in m and "provisional" in m
                   for m in lines), lines
    finally:
        stt_mod.logger.remove(sink)


async def test_a_vouched_turn_s_timeout_allows_for_the_margin():
    # The engine sends a word before it has decoded 2 s past the word's start, and a word
    # the preview vouched for may start up to the margin past the cut.
    s = Service()
    await created(s)
    await turn(s)                                  # at 1000
    await preview(s, 1000, " there")               # vouches for a word still to come
    await progress(s, 1100, decoded=1000 + 2000 + stt_mod._VOUCH_MS - 1, audio=900)
    assert s._turns, "timed out inside the margin"
    await progress(s, 1100, decoded=1000 + 2000 + stt_mod._VOUCH_MS, audio=900)
    assert not s._turns


async def test_the_next_turn_is_not_held_behind_a_final_that_never_came():
    s = Service()
    await created(s)
    await turn(s)                           # at 1000
    await turn(s)                           # at 2000
    await delta(s, " one", 900)
    await preview(s, 1000, "")
    await preview(s, 2000, " two")
    await progress(s, 500, decoded=3000)    # the first's final is overdue, not the second's
    assert [t.at_ms for t in s._turns] == [2000]
    await delta(s, " two", 1900)
    await progress(s, 2000, decoded=3100)
    assert not s._turns and s.corrections() == []


async def test_a_decoder_behind_real_time_does_not_time_a_final_out():
    # Live 2026-10-31 on the Orin Nano: the end bound past the cut, the start bound not
    # yet (a word the preview vouched for, begun before the cut, still to come), and the
    # decoder 2 s behind real time. The turn waits for the word, on the decoder's clock.
    s = Service()
    await created(s)
    lines, sink = _lines()
    try:
        await turn(s)                                  # at 1000
        await delta(s, " in", 400, start=200)
        await delta(s, " the", 600, start=400)
        await preview(s, 1000, " kitchen.")
        await progress(s, 1250, decoded=1089, audio=700)
        await asyncio.sleep(2.2)                       # 2 s of wall clock past the commit
        assert s._turns, "timed out on the wall clock with the decoder behind"
        await delta(s, " kitchen", 1300, start=800)
        await delta(s, ".", 1300, start=800)
        await progress(s, 1400, decoded=1500, audio=1100)
        assert not s._turns and s.corrections() == [] and not s._open_words
        assert not any("final timeout" in m for m in lines), lines
    finally:
        stt_mod.logger.remove(sink)


async def test_a_timeout_says_what_it_waited_for_and_a_backstop_after_it_is_counted():
    s = Service()
    await created(s)
    lines, sink = _lines()
    try:
        await turn(s)                                  # at 1000
        await delta(s, " in", 400, start=200)
        await preview(s, 1000, " the kitchen.")
        due = 1000 + stt_mod._FINAL_TIMEOUT_MS + stt_mod._VOUCH_MS
        await progress(s, 1250, decoded=due, audio=700)
        [line] = [m for m in lines if "final timeout" in m]
        assert "audio_through_ms 700" in line and "2 its preview still vouches for" in line
        await delta(s, " kitchen", 3100, start=3000)   # late: the open turn's now
        await asyncio.sleep(stt_mod._STRANDED_INTERIM_SECS + 0.1)
        assert any("[TURN]" in m and "timed out without" in m and "backstop" in m
                   for m in lines), lines
    finally:
        stt_mod.logger.remove(sink)


async def test_a_timed_out_turn_s_late_words_are_its_own_not_the_next_or_the_open():
    # After the wall-clock backstop (an engine that stopped reporting), the timed-out
    # turn's words come at last, with the next turn not yet final: they are not that
    # turn's (they end before its stretch) and its correction must not add them. Nor are
    # they the open turn's (audit A3): the timed-out turn's provisional, "in the
    # kitchen.", delivered them, and a later commit would deliver them again.
    saved = stt_mod._FINAL_BACKSTOP_SECS
    stt_mod._FINAL_BACKSTOP_SECS = 0.3
    lines, sink = _lines()
    try:
        s = Service()
        await created(s)
        await turn(s)                              # at 1000
        await delta(s, " in", 400, start=200)
        await preview(s, 1000, " the kitchen.")
        await asyncio.sleep(0.2)
        await turn(s)                              # at 2000
        await preview(s, 2000, " Thanks.")
        await asyncio.sleep(0.15)                  # the first's final: the backstop
        assert [t.at_ms for t in s._turns] == [2000]
        await delta(s, " the", 600, start=450)
        await delta(s, " kitchen.", 900, start=650)
        await delta(s, " Thanks.", 1700, start=1500)
        await progress(s, 2000)
        assert s.corrections() == [], [(c.kind, c.final) for c in s.corrections()]
        assert s._open_words == [], s._open_words
    finally:
        stt_mod._FINAL_BACKSTOP_SECS = saved
        stt_mod.logger.remove(sink)


async def test_a_final_times_out_on_the_wall_clock_too(monkeypatch=None):
    saved = stt_mod._FINAL_BACKSTOP_SECS
    stt_mod._FINAL_BACKSTOP_SECS = 0.2
    try:
        s = Service()
        await created(s)
        await turn(s)
        await preview(s, 1000, " hello")
        await asyncio.sleep(0.35)               # no progress at all: the engine stalled
        assert not s._turns and s.corrections() == []
        # And a barge-in waiting on its final closes on the words in hand, stamped.
        s = Service()
        await created(s)
        await s.process_frame(BotStartedSpeakingFrame(), UP)
        await vad_start(s)
        await audio(s, 600)
        await vad_stop(s)
        await preview(s, 600, "")
        await delta(s, " Stop.", 450)
        assert s.finals() == [] and s.of(SegmentDoneFrame) == []
        await asyncio.sleep(0.35)
        assert s.finals() == [("Stop.", 1)]
    finally:
        stt_mod._FINAL_BACKSTOP_SECS = saved


async def test_an_empty_peek_preview_says_audio_in_no_words_out():
    # The double-talk diagnostic: speech the VAD heard, and the preview at its stop has
    # no words. With the peek (slice mode's default) that commit is the peek's.
    s = Service(peeks=True)
    await created(s)
    lines, sink = _lines()
    try:
        await vad_start(s)
        await audio(s, 1000)
        await vad_stop(s)
        await preview(s, s._peek.at_ms, "")
        assert any("audio in, no words out" in m for m in lines), lines
    finally:
        stt_mod.logger.remove(sink)


async def test_a_cut_short_preview_is_no_preview_the_turn_closes_on_its_final():
    s = Service(peeks=True)
    await created(s)
    lines, sink = _lines()
    try:
        await vad_start(s)
        await audio(s, 1000)
        await delta(s, " what's", 300)
        await delta(s, " the", 600)
        await vad_stop(s, stop_secs=0.2)
        at = s._peek.at_ms
        await s._handle_message({"type": "transcription.preview", "through_ms": at,
                                 "delta": " wea", "complete": False, "main_through_ms": 0,
                                 "credited_ms": 0})
        assert s.of(SpeechPreviewFrame) == [], "speculated on a cut-short preview"
        await complete(s)
        assert s.finals() == [] and s.of(SegmentDoneFrame) == [], "closed on its pieces"
        await delta(s, " weather", at - 50)
        await progress(s, at)
        assert s.finals() == [("what's the weather", 1)] and s.corrections() == []
        assert any("cut short" in m for m in lines), lines
        # A turn's (the preview at the verdict) the same.
        s = Service()
        await created(s)
        await turn(s)
        await delta(s, " so", 400)
        await s._handle_message({"type": "transcription.preview", "through_ms": 1000,
                                 "delta": " ye", "complete": False, "main_through_ms": 0,
                                 "credited_ms": 0})
        assert s.finals() == []
        await delta(s, " yes", 900)
        await progress(s, 1000)
        assert s.finals() == [("so yes", 1)] and s.corrections() == []
    finally:
        stt_mod.logger.remove(sink)


# ---- what slice mode turns off, and keeps ---------------------------------------------

async def test_no_carry_and_the_hint_stays():
    s = Service()
    await created(s)
    await vad_start(s)
    await audio(s, 1000)
    await vad_stop(s)
    await audio(s, 200)
    await complete(s)
    sent = s._websocket.sent
    at = max(i for i, m in enumerate(sent) if m["type"] == "input_audio_buffer.commit")
    assert sent[at].get("trailing_silence_ms"), "the hint shortens the preview's pad"
    assert at == len(sent) - 1, "nothing re-sent behind the commit"
    assert s._tail == bytearray()


class _Marks:
    """An analyzer whose marks say the caller's voice is back since the stop."""

    def __init__(self, s):
        self.s = s
        self.voice_heard = asyncio.Event()

    def voice_marks(self):
        p = self.s._passed_samples
        return SimpleNamespace(received=p, speech_end=p - 8000, stop_at=p - 1600,
                               onset_end=p, voice_end=p, paused=False, in_run=True)


async def test_a_complete_verdict_commits_at_once_over_the_callers_voice():
    for mode, held in (("segment", True), ("slice", False)):
        s = Service(turn_text=mode)
        await created(s)
        s.vad_analyzer = _Marks(s)
        await vad_start(s)
        await audio(s, 1000)
        await vad_stop(s)
        await audio(s, 100)
        await complete(s)
        assert (len(commits(s)) == 0) == held, mode
        await s._cancel_hold_expiry()


async def test_the_barge_in_commit_is_immediate_too():
    s = Service()
    await created(s)
    await s.process_frame(BotStartedSpeakingFrame(), UP)
    await vad_start(s)
    await audio(s, 600)
    await vad_stop(s)
    assert [c.get("final") for c in commits(s)] == [True]
    assert s._turns[0].at_ms == 600


# ---- the report, and the session's end ------------------------------------------------

async def test_the_report_rides_on_end_through():
    stt_mod._REPORT_MARGIN_MS, was = 100, stt_mod._REPORT_MARGIN_MS
    try:
        s = Service(progress=True)
        await created(s)
        await vad_start(s)
        await audio(s, 1000)
        await vad_stop(s, stop_secs=0.5)     # speech end at 500 ms
        await progress(s, end_through=550, decoded=900)
        assert s.of(SpeechDecodedFrame) == []
        await progress(s, end_through=600, decoded=900)
        assert [f.stop_n for f in s.of(SpeechDecodedFrame)] == [1]
        # asked for by the slices alone (speculation not on the report): nothing pushed
        s = Service(progress=False)
        await created(s)
        await vad_start(s)
        await audio(s, 1000)
        await vad_stop(s, stop_secs=0.5)
        await progress(s, end_through=900)
        assert s.of(SpeechDecodedFrame) == []
    finally:
        stt_mod._REPORT_MARGIN_MS = was


async def test_a_closed_session_takes_its_unsettled_turns():
    s = Service()
    await created(s)
    await turn(s)
    await delta(s, " hi", 800)
    await preview(s, 1000, "")
    await audio(s, 200)
    await delta(s, " there", 1150)
    s._websocket = None                     # a socket already gone, as a reconnect finds it
    await s._disconnect_websocket()
    assert not s._turns and not s._open_words and s._interim_buffer == ""
    assert s.finals() == [("hi", 1)]


def main():
    stt_mod._HINT_MARGIN_MS = 100
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]

    async def run():
        for fn in tests:
            await fn()
            print(f"  ok {fn.__name__}")
    asyncio.run(run())


if __name__ == "__main__":
    main()
    print("ALL PASS")
