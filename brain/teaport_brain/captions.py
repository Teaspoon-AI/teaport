#
# teaport — live transcript/caption emitters for the OpenClaw Talk UI.
#
# Two processors: user transcript streaming (UserTranscriptEmitter, before the user
# aggregator) and assistant captions (CaptionTap, after transport.output()).
#
# ── Why CaptionTap is UTTERANCE-scoped, not LLM-response-scoped ──────────────
# The previous design (three processors sharing CaptionState) finalized one bubble
# per LLM response: partials paced from TTSTextFrames, a final from the captured
# LLM text on BotStoppedSpeaking, per-reply state reset on LLMFullResponseStart.
# That assumed LLM-response boundaries align with audio-segment boundaries. They
# don't: tool-call fillers (TTSSpeakFrame) have no LLM response at all, chained
# tool turns synthesize several utterances that play as ONE continuous audio
# segment (a single BotStopped for four utterances — observed live 2026-07-05),
# and a barged reply's in-flight synthesis can land after the interruption clear
# and still play. Result: state resets mid-segment, finals carrying only the
# NEWEST reply's text replacing bubbles that showed everything spoken (the
# "heard it but it's not in chat" ghost — 'Sure thing—where should I check…'
# vanished), premature finals for not-yet-played replies, and partial buffers
# concatenating utterances ("Opening that page. He won NBA championships…" next
# to a reply-only final = the same text charted twice).
#
# The fix: pipecat's TTS gives every utterance its own audio context — one per
# LLM turn (all its sentences share it), one per standalone TTSSpeakFrame filler
# — and every word's AggregatedTextProgressFrame carries that context_id,
# released by the transport clock at the word's playout time. So playout-paced
# utterance segmentation needs NO synthesis-time state at all:
#
#   context_id changes  → previous utterance ended seamlessly: finalize it
#   BotStoppedSpeaking  → real playout silence: finalize the current utterance
#   interruption        → the client commits the active bubble itself; mark the
#                         context DEAD and drop its stragglers (no final — one
#                         would land as a second bubble after the user's turn)
#
# The final text is the utterance's OWN played segments — what was actually
# spoken, in playout order, exactly once. The invariant this enforces: every
# spoken utterance is charted in exactly one bubble, and bubbles appear in the
# order the words were heard.
#
# ── The one exception: a tool call's filler on Talk (caption_ahead) ──────────
# OpenClaw's Talk relay stores every final in the agent's session, and a consult the
# tool call starts cannot start while that session changes: the run checks the
# transcript is untouched for its first ~1 s and fails otherwise ("Persisted user turn
# changed before replay admission"). The relay waits only for the finals sent BEFORE
# the call. A filler's playout-paced final lands ~1 s after the call -- inside that
# window, and it killed 5 of 7 failed consults on the box (2026-10-25, #234). So on
# Talk the filler is charted when it is queued, ahead of the call (caption_ahead),
# and its words are not captioned again as they play. The order is the one OpenClaw expects
# of any realtime voice: what was said before a tool call is final before the call.
#

from dataclasses import dataclass

from loguru import logger
from teaport_brain.conversation_log import quoted
from teaport_brain.settings import setting

import time

from pipecat.frames.frames import (
    AggregatedTextProgressFrame,
    BotStoppedSpeakingFrame,
    Frame,
    InterimTranscriptionFrame,
    LLMFullResponseEndFrame,
    OutputTransportMessageUrgentFrame,
    SystemFrame,
    TTSStartedFrame,
    TranscriptionFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

# TEAPORT_TRACE=1 keeps the [CAP] caption-pipeline traces around (they've caught
# every bubble-rendering regression so far) without spamming normal logs.
_TRACE = setting("TEAPORT_TRACE")

# While the user's interims are flowing, assistant partials are HELD (see
# CaptionTap): the Talk UI commits the active assistant bubble the moment the
# user's first interim renders, so any partial we emit during their utterance
# REOPENS a second assistant bubble ("seen twice"; a following tool card then
# renders into that stray bubble). A gap longer than this since the last user
# interim counts as quiet again — inter-interim gaps run ~0.3-0.7s. The user's
# final holds only a bubble that was open before it: a fresh reply's first audio
# can land well inside this after the final (0.8 s, live 2026-11-02), and holding
# it lost the reply's first words whenever it was then cut (CaptionTap, USER-HOLD).
_USER_HOLD_S: float = setting("TEAPORT_CAPTION_USER_HOLD_S")

# Caption text rides pipecat 1.5.0's AggregatedTextProgressFrame, NOT the bare
# TTSTextFrame word tokens: the sequencer emits one progress frame per word with
# accumulated_text SLICED from the source sentence — exact spacing, punctuation,
# and apostrophes ("Whether 'tis", not "Whether'tis") with no rejoin heuristic.
# Verified live on the appliance (2026-07-21): each progress frame is released
# by the transport clock in lockstep with its sibling word frame (same pts,
# <=1 ms apart), so pacing, the caption lead, and barge-in flush behavior are
# identical to the word frames. accumulated_text restarts at each sentence
# SEGMENT within a turn's shared audio context; CaptionTap stitches completed
# segments (their full source text) plus the live segment's accumulated text.

# The caption protocol a /talk client announces with ?captions= (the OpenClaw plugin
# sends 2, plugin/provider.js). From 2 on the client drops an assistant final that
# only repeats a bubble the user's words closed, so CaptionTap sends every final. A
# client that says nothing (an older plugin, the Discord bridge) and the SIP path get
# the old skip (see CaptionTap).
_CAPTIONS_EVERY_FINAL = 2


def sends_every_final(captions) -> bool:
    """Whether a client's ?captions= value asks for every utterance's final."""
    try:
        return int(captions) >= _CAPTIONS_EVERY_FINAL
    except (TypeError, ValueError):
        return False


@dataclass
class CaptionedAheadFrame(SystemFrame):
    """Tells CaptionTap a line about to be spoken was charted already (caption_ahead):
    the utterance that plays exactly this text gets no partials and no final. A
    SystemFrame, so it reaches CaptionTap long before the line plays."""

    text: str


async def caption_ahead(proc: FrameProcessor, text: str) -> None:
    """Chart `text` now, as one closed assistant bubble, and tell CaptionTap not to
    chart it again when it plays. Push it from `proc` BEFORE the TTSSpeakFrame that
    speaks it and before the tool call it goes with: urgent messages leave in the
    order they are pushed, so the relay has the final before it sees the call."""
    await proc.push_frame(OutputTransportMessageUrgentFrame(message={
        "type": "transcript", "role": "assistant", "text": text, "final": True}))
    await proc.push_frame(CaptionedAheadFrame(text=text))


def _same_line(a: str, b: str) -> bool:
    return " ".join(a.split()) == " ".join(b.split())


def _remember(seen: dict, key, cap: int) -> None:
    """Add `key` to `seen`, an insertion-ordered set (a dict), forgetting the oldest
    past `cap`. Not a set: set.pop() drops an arbitrary id, which can be the
    utterance playing right now."""
    seen[key] = None
    while len(seen) > cap:
        del seen[next(iter(seen))]


class VoiceActivity:
    """One shared fact: when did the USER's transcript last reach the client, and
    was it their final? UserTranscriptEmitter stamps it as it sends text (an empty
    transcript changes nothing in the Talk view, so it doesn't count); CaptionTap
    reads it to hold assistant partials while the user talks."""

    def __init__(self):
        self.user_ts = 0.0  # time.monotonic() of the last user interim/final sent
        self.user_final = False  # that last one was a final: their entry is closed

    def stamp(self, final: bool = False):
        self.user_ts = time.monotonic()
        self.user_final = final

    def user_active(self) -> bool:
        return (time.monotonic() - self.user_ts) <= _USER_HOLD_S


class UserTranscriptEmitter(FrameProcessor):
    """Stream the user transcript to the relay: each interim pushes the FULL
    partial text; the final pushes the FULL final and marks it. This is what
    OpenClaw's onTranscript(role, text, isFinal) expects — full text on every
    event, NOT deltas (a delta final reads as a 'trailing-fragment' and gets
    dropped, which breaks the turn and stalls the LLM). Placed BEFORE the user
    aggregator, which consumes TranscriptionFrame and does not forward it.

    Both interims AND the final are sent as OutputTransportMessageUrgentFrame so
    they go out IN PIPELINE ORDER. This is load-bearing for correct rendering:
    the base output transport sends urgent messages inline (base_output
    process_frame → send_message), but routes a NORMAL OutputTransportMessageFrame
    through the paced media sink queue. If interims were normal and only the final
    urgent, the urgent final would jump AHEAD of interims still draining from the
    sink queue — so on the wire a couple of that turn's own interims arrive AFTER
    its final. The final already closed the turn's bubble in the Talk UI
    (userEntryId → null), so each such trailing interim (a prefix of / equal to
    the final) opens a SECOND bubble seeded with the just-finished turn's text;
    the NEXT utterance's interims then merge into that stray bubble, so its text
    gets prepended to the next turn ("same text repeated"). Sending interims
    urgent keeps the final last for its turn, so no straggler is ever emitted."""

    def __init__(self, activity: "VoiceActivity | None" = None):
        super().__init__()
        self._activity = activity

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)
        if isinstance(frame, InterimTranscriptionFrame):
            # Full-text partial: live transcript as the user speaks (~the engine
            # --delay behind). The Talk UI REPLACES the active turn's text with this.
            # Urgent so it is sent inline and stays ordered ahead of this turn's final.
            # Strip the STT's leading-space (SentencePiece ▁) artifact from the DISPLAY
            # copy only — the forwarded frame stays verbatim for the LLM ctx / ledger /
            # heard-grounding. A whitespace-leading transcript makes OpenClaw's Talk
            # reducer APPEND instead of REPLACE, stacking partials into one bubble.
            # Mirrors CaptionTap's assistant-side .strip().
            text = (frame.text or "").strip()
            if self._activity and text:
                self._activity.stamp()
            await self.push_frame(
                OutputTransportMessageUrgentFrame(message={
                    "type": "transcript", "role": "user",
                    "text": text, "final": False,
                }),
                FrameDirection.DOWNSTREAM,
            )
        elif isinstance(frame, TranscriptionFrame):
            # The final also triggers a turn interruption that flushes the paced
            # sink queue; urgent keeps it from being dropped and keeps it ordered
            # after this turn's interims.
            text = (frame.text or "").strip()
            if self._activity and text:
                self._activity.stamp(final=True)
            await self.push_frame(
                OutputTransportMessageUrgentFrame(message={
                    "type": "transcript", "role": "user",
                    "text": text, "final": True,   # display copy only (see interim)
                }),
                FrameDirection.DOWNSTREAM,
            )


class CaptionTap(FrameProcessor):
    """Assistant captions: playout-paced partials AND per-utterance finals.

    Every partial carries the utterance's FULL text so far, and within an
    utterance each one extends the last. Partials and finals carry the
    utterance's audio context id as "utterance". The plugin shapes these for the
    Talk view (plugin/provider.js, TalkTranscriptAdapter). OpenClaw 2026.8.1+ and
    the 2026.7.2 prereleases APPEND assistant partials, so the plugin sends the
    difference between consecutive partials. (The 2026.7.33-7.35 maintenance
    releases don't append, and get the differences anyway, which only delays a
    repeated word until the final.) When the user's words close the bubble in the view,
    the plugin ends it there, and if this utterance carries on, starts the next bubble
    after the text already shown. The id is how it tells a carry-on from a new
    reply that begins with the same words.

    Placed AFTER transport.output(): the output transport queues each word's
    AggregatedTextProgressFrame by its presentation timestamp and its clock task
    releases it DOWNSTREAM exactly when that word's audio plays (verified live:
    lockstep with the sibling TTSTextFrame, same pts), so both the partials and
    the utterance segmentation below are paced to the real voice BY CONSTRUCTION.
    accumulated_text is sliced from the source sentence, so spacing, punctuation,
    and apostrophes are exact — no token-rejoin heuristic (the "Whether'tis"
    class of bug cannot occur).

    Sending from here is the trick: outbound messages are serialized by
    transport.output(), which we sit *after*. But the transport sends an
    OutputTransportMessageUrgentFrame regardless of frame DIRECTION (its isinstance
    check precedes the direction check), so we push captions UPSTREAM and they
    reach the websocket immediately, in emit order.

    Utterance boundaries (see module docstring for why NOT LLM-response
    boundaries), in the order they can fire:
      * LLMFullResponseEndFrame carrying a pts — the TTS synthesizes one per LLM
        turn with pts = the last word's playout time, so the transport clock
        releases it right AT the last word: the earliest correct moment to
        finalize. Beating the user's next interim matters (see hold below);
        waiting for BotStopped (~0.4s+ of silence detection) loses that race.
        pts-guarded against stale Ends from wordless (pure tool-call) turns.
      * a change of the progress frame's context_id — seamless utterance switch.
      * BotStoppedSpeaking — real playout silence; the fallback that covers
        fillers (no LLM turn, no End frame) trailing a segment.

    SEGMENTS: within one audio context, pipecat tracks one sentence at a time
    (one AggregatedTextFrame slot); accumulated_text restarts at each new
    segment_id. The bubble text is completed segments' full source text plus the
    live segment's accumulated text, joined by _join. Sentence boundaries are
    whitespace in the source: a space, which pipecat strips and _join restores,
    or a line break, which pipecat leaves at the start of the next sentence
    ("\\nWhether ...") and _join keeps. Partials and the final join the same
    parts, so each extends the one before. A finalize only fires at a playout
    boundary, by which point the current segment has fully played, so finals use
    the full source text — which also covers a force-completed tail (words whose
    timestamps the engine dropped mid-segment still played as audio). A whole
    segment with NO word timestamps (engine aligner failure for a clause) has no
    progress frames at all and is absent from the bubble; the ledger and LLM
    context are unaffected — accepted trade for deleting the rejoin heuristic.

    USER-HOLD: the Talk UI commits the active assistant bubble the moment the
    user's first interim renders — 1-3 words BEFORE the turn/barge machinery
    decides anything. Any partial we emit in that window reopens a second bubble
    with near-identical text ("seen twice"), which a following tool card then
    renders into. So while user interims are active (shared VoiceActivity stamp)
    partials are HELD — the buffer keeps accumulating, and if the utterance
    survives (no barge), the next emit carries the full text so far (the plugin
    shows only what follows the committed bubble). After the user's FINAL, only a
    bubble that was already open is held (the final committed it, as an interim
    would): an utterance that starts after their final has no bubble the view
    could have committed, and its first partial opens its own, after their words.
    Holding that one too (live 2026-11-02, a reply 0.8 s after the final) showed
    nothing of a reply cut in its first second -- its opening word spoken, never charted:
    a barged utterance gets no final, so what was held is never sent.

    Finals during the hold depend on the client (every_final, from ?captions=).
    A client that speaks caption protocol 2 (the current plugin) gets every
    final: only it knows whether the user's words closed the bubble (the Talk
    view closes it only when they start a new user entry), so it decides what a
    final adds (plugin/provider.js, TalkTranscriptAdapter). Any other client gets
    the old rule: a final due during the hold is SKIPPED when it exactly matches
    the last shown partial, since an older plugin passes it through and the view
    would render it as a duplicate bubble after the user's message.

    On barge-in the interrupted utterance's context goes on the dead list: the
    committed bubble is the record of what was heard, no final is emitted, and
    straggler word frames already released by the transport clock are dropped."""

    # Barged context ids kept to reject stragglers; bounded, they're short uuids.
    # The lines charted ahead and their contexts are bounded the same way.
    _DEAD_MAX = 16
    _AHEAD_MAX = 4

    def __init__(self, activity: "VoiceActivity | None" = None, *, every_final: bool = False):
        super().__init__()
        self._activity = activity
        self._every_final = every_final  # the client drops repeated finals itself
        self._ctx = None        # context_id of the utterance currently playing
        self._seg = None        # segment_id of the sentence currently playing
        self._seg_text = ""     # that sentence's FULL source text (frame.text)
        self._done = []         # completed sentences' full source text, playout order
        self._acc = ""          # live sentence's played prefix (accumulated_text)
        self._last_sent = ""    # longest partial emitted (forward-only guard)
        self._first_pts = None  # pts of its first word (guards stale End frames)
        self._opened_ts = None  # when its bubble opened: its first partial sent
        self._dead = {}         # barged context ids: drop their late progress frames
        self._playing_ctx = None  # the context the transport is writing (its TTSStartedFrame)
        self._ahead = []        # lines charted ahead (caption_ahead), not playing yet
        self._ahead_ctx = {}    # their contexts once they play: their words chart nothing

    def _user_active(self) -> bool:
        return bool(self._activity) and self._activity.user_active()

    def _user_holds(self) -> bool:
        """Whether the user's words may have committed this utterance's bubble in the
        view, so that a partial now would reopen it (USER-HOLD): they are mid-utterance,
        or their final came while the bubble was open."""
        if not self._user_active():
            return False
        if self._activity is None or not self._activity.user_final:
            return True
        return self._opened_ts is not None and self._opened_ts <= self._activity.user_ts

    async def _start_interruption(self):
        await super()._start_interruption()
        # Barge-in: the client commits the active bubble itself; the last paced
        # partial already shows what was heard (words played during the user's
        # first words are held, so the bubble ends where they started talking —
        # matching the heard-ledger's overlap model). Emit no final and reject
        # this utterance's stragglers. This override fires out-of-band, before
        # those stragglers.
        if self._ctx is not None:
            _remember(self._dead, self._ctx, self._DEAD_MAX)
        # A line charted ahead that has not started playing is flushed with the rest
        # of the queued speech; its bubble stays, as a barged one does.
        self._ahead.clear()
        if _TRACE:
            logger.info(f"[CAP] barge → ctx {self._ctx} dead; bubble is the client's")
        self._reset()

    def _reset(self):
        self._ctx = None
        self._seg = None
        self._seg_text = ""
        self._done = []
        self._acc = ""
        self._last_sent = ""
        self._first_pts = None
        self._opened_ts = None

    @staticmethod
    def _join(parts) -> str:
        """Sentences in playout order, separated as in the source: a space where
        neither side brings its own whitespace (pipecat stripped it), nothing
        where one does (a line break a sentence starts with stays)."""
        text = ""
        for p in parts:
            if not p:
                continue
            if text and not text[-1].isspace() and not p[0].isspace():
                text += " "
            text += p
        return text.strip()

    def _snapshot(self) -> str:
        """Bubble text right now: completed sentences + the live played prefix."""
        return self._join([*self._done, self._acc])

    async def _finalize(self, reason: str):
        """Commit the current utterance's bubble.

        A finalize fires only at a playout boundary (context switch, reply-end
        pts, real silence), by which point the live sentence has fully played —
        so it contributes its FULL source text, not just the accumulated prefix
        (covers a force-completed tail whose timestamps the engine dropped)."""
        text = self._join([*self._done, self._seg_text])
        ctx, shown, committed = self._ctx, self._last_sent, self._user_holds()
        self._reset()
        if not text:
            return
        if not self._every_final and committed and text == shown:
            # An older client: the user is talking and their words already
            # committed the bubble showing exactly this text — a final now would
            # render as a duplicate bubble after their message and add nothing.
            if _TRACE:
                logger.info(f"[CAP] FINAL skipped (client committed) tail={quoted(text[-40:])}")
            return
        if _TRACE:
            logger.info(f"[CAP] FINAL ({reason}) tail={quoted(text[-40:])}")
        await self.push_frame(
            OutputTransportMessageUrgentFrame(message={
                "type": "transcript", "role": "assistant",
                "text": text, "final": True, "utterance": ctx,
            }),
            FrameDirection.UPSTREAM,
        )

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)

        if isinstance(frame, AggregatedTextProgressFrame) \
                and direction == FrameDirection.DOWNSTREAM:
            ctx = frame.context_id
            if ctx in self._dead:
                if _TRACE:
                    logger.info(f"[CAP] dropped straggler acc={quoted(frame.accumulated_text)} ctx={ctx}")
                return
            if ctx in self._ahead_ctx:
                return  # charted when it was queued (caption_ahead)
            if ctx != self._ctx and await self._starts_ahead(ctx, frame.text or ""):
                return
            if self._ctx is not None and ctx != self._ctx:
                # Seamless utterance switch (filler → reply, reply → reply with no
                # audio gap): the previous utterance is done — commit its bubble.
                await self._finalize("utterance switch")
            if self._ctx is None:
                self._first_pts = frame.pts
            self._ctx = ctx
            if self._seg is not None and frame.segment_id != self._seg:
                # New sentence slot: pipecat only advances slots after the
                # previous one completes, so its full source text is played.
                self._done.append(self._seg_text)
            self._seg = frame.segment_id
            self._seg_text = frame.text or ""
            # Unstripped, so a line break this sentence starts with shows in the
            # partial just as it will in the final (_join).
            self._acc = frame.accumulated_text or ""
            snapshot = self._snapshot()
            if len(snapshot) > len(self._last_sent):
                if self._user_holds():
                    # The client committed the active bubble at the user's interim;
                    # a partial now would reopen a second one. Keep accumulating —
                    # if this utterance survives, the next emit carries it all.
                    if _TRACE:
                        logger.info(f"[CAP] partial held (user talking) tail={quoted(snapshot[-30:])}")
                    return
                self._last_sent = snapshot
                if self._opened_ts is None:
                    self._opened_ts = time.monotonic()
                await self.push_frame(
                    OutputTransportMessageUrgentFrame(message={
                        "type": "transcript", "role": "assistant",
                        "text": snapshot, "final": False, "utterance": ctx,
                    }),
                    FrameDirection.UPSTREAM,
                )
        elif isinstance(frame, LLMFullResponseEndFrame) and frame.pts is not None:
            # Playout-paced reply end (released at the last word). Ignore stale
            # Ends from wordless turns: their pts predates this utterance's words.
            if (self._acc or self._done) and \
                    (self._first_pts is None or frame.pts >= self._first_pts):
                await self._finalize("reply end")
        elif isinstance(frame, BotStoppedSpeakingFrame):
            # Real playout silence — covers utterances with no End frame (fillers
            # trailing a segment). No-ops when a boundary already finalized.
            #
            # Since engine_tts pushes stop frames, the transport also says this at
            # the end of EACH context, 1 ms before the next queued one starts — and
            # that next one's first words can already be here, because its word
            # schedule is anchored at the previous context's last word when its
            # audio is queued behind. Live 2026-09-04 21:26: a consult delivery
            # queued behind a 44 s reply got a complete bubble the instant the reply
            # ended (this finalize, with the full source text), then a second one
            # that streamed in as it actually played. That stop was the reply's,
            # not the delivery's — leave the delivery's bubble open.
            # The transport pushes each context's TTSStartedFrame downstream as it
            # begins writing that context's audio, so _playing_ctx is the context
            # the voice is on RIGHT NOW; a bubble that has moved on to a newer one
            # is not what this stop is about.
            if (self._playing_ctx is not None and self._ctx is not None
                    and self._ctx != self._playing_ctx):
                if _TRACE:
                    logger.info(f"[CAP] bot stopped is {self._playing_ctx}'s, bubble is "
                                f"{self._ctx}'s — keep it open")
                return
            await self._finalize("bot stopped")
        elif isinstance(frame, TTSStartedFrame) and frame.context_id is not None:
            self._playing_ctx = frame.context_id
        elif isinstance(frame, CaptionedAheadFrame):
            self._ahead.append(frame.text)
            del self._ahead[:-self._AHEAD_MAX]

    async def _starts_ahead(self, ctx, text: str) -> bool:
        """Whether the utterance `ctx` starting now is a line charted ahead. If it is,
        it is a boundary like any utterance switch, and its own words chart nothing."""
        for i, line in enumerate(self._ahead):
            if _same_line(line, text):
                break
        else:
            return False
        del self._ahead[i]
        _remember(self._ahead_ctx, ctx, self._AHEAD_MAX)
        if self._ctx is not None:
            await self._finalize("utterance switch")
        if _TRACE:
            logger.info(f"[CAP] ctx {ctx} was charted ahead: {quoted(text)}")
        return True
