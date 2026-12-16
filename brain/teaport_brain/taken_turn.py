#
# teaport — words something other than the model answers: a taken transcript, and the
# stop strategy that ends the turn it opened.
#
# Two parts of the brain take the user's final transcript away from the model: Wi-Fi
# setup, while it asks or runs (wifi_voice.py), and OpenClaw's spoken run control, for an
# utterance about a consult in flight that the relay acts on and answers itself
# (run_control.py, #230). A transcript taken is not dropped: it goes on with its text
# emptied and marked (taken()), so the turn it opened still closes -- TakenTurnCloser, a
# stop strategy in the user aggregator, ends that turn with nothing to answer. Dropped,
# the turn's stop strategy would wait for words that never come (and for the segment
# close the final carries, endpointing.py), and the turn would hang open for the
# aggregator's 5 s inactivity timeout with barge-in dead -- the wedge stt.py describes for
# empty finals.
#
import dataclasses
from collections import deque
from typing import Optional

from loguru import logger

from pipecat.frames.frames import Frame, TranscriptionFrame
from pipecat.processors.aggregators.llm_response_universal import LLMUserAggregator
from pipecat.turns.types import ProcessFrameResult
from pipecat.turns.user_stop.base_user_turn_stop_strategy import BaseUserTurnStopStrategy

_TAKEN = "teaport_taken"


def taken(frame: TranscriptionFrame) -> TranscriptionFrame:
    """The transcript, as it goes on once it was taken: a new frame of the same class
    (FinalTranscriptionFrame stays uninterruptible and keeps the VAD stop it answers, so
    the stop strategy still gets its segment close), with no words for the aggregator to
    commit, marked for TakenTurnCloser."""
    out = dataclasses.replace(frame, text="")
    setattr(out, _TAKEN, True)
    return out


def is_taken(frame: Frame) -> bool:
    return isinstance(frame, TranscriptionFrame) and getattr(frame, _TAKEN, False)


def handed_back(frame: TranscriptionFrame, text: str) -> TranscriptionFrame:
    """A transcript held and taken, given back to the model ahead of `frame`: same class
    and speaker, its own words, and no VAD stop stamp -- it closes no segment (its own was
    closed when it was taken), so it cannot end the turn it joins."""
    fields = {f.name for f in dataclasses.fields(frame)}
    return dataclasses.replace(frame, text=text, **({"stop_n": None} if "stop_n" in fields else {}))


class TakenWords:
    """The caller's latest finals that went somewhere other than the model, and why: Wi-Fi
    setup or OpenClaw's run control took them (taken() above), the barge-in judge let
    the reply carry on over them (barge_pause.BargeInJudgeGate), the barge-in guard
    dropped them as too few to cut the bot (barge_pause.PauseAwareMinWordsStrategy).
    One per session (agent_session builds it and hands it to each).

    Read by turn_text.TurnTextCorrector: a sliced turn's correction that finds its words
    nowhere says where they went, and never pushes them again -- they were decided once,
    under the state they came in. Told to its listeners: the speculative reply asked on
    those words (the stop's preview, stt.py THE PEEK, possibly with no turn open) stands
    down."""

    def __init__(self, keep: int = 16):
        self._recent: deque = deque(maxlen=keep)
        self.listeners: list = []

    async def took(self, text: str, why: str) -> None:
        text = (text or "").strip()
        if not text:
            return
        self._recent.append((text, why))
        for listener in list(self.listeners):
            try:
                await listener(why)
            except Exception as e:  # noqa: BLE001 -- a listener must not lose the words
                logger.warning(f"taken words: a listener failed ({e!r})")

    def why(self, text: str) -> Optional[str]:
        """Why the newest final reading `text` went elsewhere, or None."""
        text = (text or "").strip()
        return next((w for t, w in reversed(self._recent) if t == text), None)


class TakenTurnCloser(BaseUserTurnStopStrategy):
    """A user-turn stop strategy (agent_session.py lists it first): a taken transcript
    ends the turn it opened, with nothing to answer. The words of the turn's earlier
    segments are dropped with it ("hey can you... set up the Wi-Fi": the "hey can you" is
    not a question for the model). The strategies after it still see the frame, so the
    brain's own pays the segment close the frame carries."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.aggregator: LLMUserAggregator | None = None  # set once it exists

    async def process_frame(self, frame: Frame) -> ProcessFrameResult:
        await super().process_frame(frame)
        if is_taken(frame):
            if self.aggregator is not None:
                await self.aggregator.reset()  # its text so far: empty, no inference
            await self.trigger_user_turn_stopped()
        return ProcessFrameResult.CONTINUE
