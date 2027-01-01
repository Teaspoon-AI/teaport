# SPDX-License-Identifier: MIT
#
# teaport — shared agent-session factory.
#
# The teaport brain has two front-ends — gateway_server.py (OpenClaw WebSocket
# relay) and sip_server.py (SIP over an AF_UNIX socket) — that used to build the
# SAME Pipecat pipeline separately, and drifted. This module is the single source
# of truth for the agent: build_agent_session() constructs the whole brain (VAD + engine STT
# -> LLM -> engine TTS, the heard-grounding TranscriptLedger + HeardContextCorrector, memory
# recall/reclaim, captions, turn-timing taps, the degenerate-text guards, tools + the async
# openclaw_agent_consult consult's owed answers) and returns an AgentSession the front-end
# drives. A front-end supplies only its transport and, optionally, its own input-side
# processors (SIP's HalfDuplexInputGate).
#
# Extracted from gateway_server.py (the more-complete of the two) so the OpenClaw
# path is byte-for-byte the same processor sequence it was before; the SIP path
# GAINS the full stack by adopting the factory.
#
import asyncio
import contextlib
import dataclasses
import functools
from collections.abc import Callable
from typing import NotRequired, TypedDict, cast

from loguru import logger

from pipecat.audio.turn.smart_turn.base_smart_turn import SmartTurnParams
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.frames.frames import (
    BotSpeakingFrame,
    Frame,
    InputAudioRawFrame,
    InterimTranscriptionFrame,
    InterruptionWorkerFrame,
    OutputTransportMessageUrgentFrame,
    SystemFrame,
    TranscriptionFrame,
    LLMRunFrame,
    TTSSpeakFrame,
    UserSpeakingFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.pipeline.worker import ProcessorUnusablePolicy
from pipecat.observers.base_observer import BaseObserver
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.turns.user_turn_strategies import UserTurnStrategies

from teaport_brain.captions import (
    CaptionTap,
    UserTranscriptEmitter,
    VoiceActivity,
)
from teaport_brain.client_notes import SYSTEM_LINE as CONTEXT_NOTES_LINE, ClientNotes
from teaport_brain.endpointing import (
    CutReplyFence,
    EagerSmartTurnAnalyzer,
    LateStartTurnStopStrategy,
    NarrowbandSileroMixin,
    SegmentDoneSink,
    TurnSettings,
    VAD_CONFIDENCE,
    VAD_MIN_VOLUME,
    keep_barge_in_reachable,
    turn_settings,
)
from teaport_brain import ai_disclosure, call_recording, credit, echo_guard, goodbye
from teaport_brain import box_voice, endpoint_debug
from teaport_brain import i18n
from teaport_brain.i18n import N_
from teaport_brain import llm_error_speaker
from teaport_brain import llm_text_guard, mood_tag
from teaport_brain import onnx_sessions
from teaport_brain import agent_backend
from teaport_brain import barge_pause
from teaport_brain import call_prompt
from teaport_brain import host_context
from teaport_brain import raw_llm_capture
from teaport_brain import reply_hold
from teaport_brain import speculate
from teaport_brain.speech_onset import SpeechOnsetMixin
from teaport_brain import thinking_sound
from teaport_brain.engine_tts import LANG_NAMES
from teaport_brain.settings import setting
from teaport_brain.followup_gate import FollowupGate, FollowupTrigger, TurnCommitMark
from teaport_brain.owed import Owed, caller_asked
from teaport_brain.heard_context import (HeardContextCorrector, append_to_last_turn,
                                         drop_overtaken_tool_calls)
from teaport_brain.llm_error_speaker import LLMErrorSpeaker
from teaport_brain.llm_text_guard import LLMTextGuard
from teaport_brain.mood_tag import MoodTag
from teaport_brain.memory_hygiene import MemoryReclaim
from teaport_brain.memory_recall import MemoryRecall
from teaport_brain.persona import HOST_CONTEXT, HOST_RULES, build_system_prompt, load_persona
from teaport_brain.raw_llm_capture import RawLLMCapture
# Built from the shared service factories (services.py) — no transport/demo imports,
# so the module stays cheap to import.
from teaport_brain.services import NoModel, make_llm, make_stt, make_tts, model_missing
from teaport_brain.stt import CONNECT_BUDGET_S as _STT_CONNECT_BUDGET_S
from teaport_brain.thinking_sound import ThinkingSound
from teaport_brain.run_control import ControlWords, RunControlClaims
from teaport_brain.taken_turn import TakenTurnCloser, TakenWords
from teaport_brain.settings_access import SettingsPhrase
from teaport_brain import settings_access
from teaport_brain.wifi_voice import PhraseVoice, WifiSetupVoice
from teaport_brain.pair_device import SessionPairing
from teaport_brain.tools import (
    AGENT_FIRST,
    ANSWER_TOOLS,
    ToolContext,
    active_tools,
    build_tools_schema,
    host_tool_schemas,
    register_tools,
)
from teaport_brain.transcript_ledger import TranscriptLedger
from teaport_brain.tts_text import strip_urls_for_speech
from teaport_brain.turn_text import TurnTextCorrector
from teaport_brain.turn_timing import TurnTimer


def _vad_cls(sample_rate: int) -> Callable[..., SpeechOnsetMixin]:
    # Opt-in (TEAPORT_ENDPOINT_DEBUG=1): instrumented VAD logs volume/confidence
    # per state transition; otherwise the stock analyzer.
    base = (endpoint_debug.InstrumentedSileroVAD if endpoint_debug.ENABLED
            else SileroVADAnalyzer)
    # `sample_rate` is the session's front-end's (TurnSettings.vad_sample_rate: 8000 for
    # the phone by default, the shared 16000 for /talk and the room mic; issue #215).
    # 8000 runs Silero on the true narrowband signal rather than the gateway's upsample
    # of it. Composed rather than hardcoded so it stacks with the debug analyzer instead
    # of excluding it — the two answer different questions and the session that needs
    # one usually wants the other.
    if sample_rate == 8000:
        base = type("NarrowbandSileroVAD", (NarrowbandSileroMixin, base), {})
    elif sample_rate != 16000:
        # Only 8000 selects the narrowband mixin; 16000 is the stock rate. Anything
        # else is a typo (a bare 800, say) that would otherwise silently run the stock
        # analyzer with no hint the setting did nothing. (The schema's enum refuses one
        # at the setting() read already; this guards a caller passing its own.)
        logger.warning(f"VAD sample rate {sample_rate} is neither 16000 (stock) nor "
                       "8000 (narrowband); using the stock 16 kHz analyzer")
    # Outermost, so it reads the confidence whichever of the above produced it: the
    # faster speech-onset signal reply_hold.py listens to. It changes nothing the VAD
    # decides (speech_onset.py). The class is composed here, so its real type -- the
    # analyzer's constructor behind a SpeechOnsetMixin -- has no name to give; the
    # cast says what its users read it as.
    return cast(Callable[..., SpeechOnsetMixin],
                type(f"Onset{base.__name__}", (SpeechOnsetMixin, base), {}))


# Agent-first experiment (TEAPORT_AGENT_FIRST=1): the sandboxed OpenClaw agent owns
# every conversational turn — openclaw_agent_consult runs SYNCHRONOUSLY (no owed records,
# so tools.py takes its sync path) and a strict system directive makes
# the brain LLM a thin router/phraser instead of the mind. Bridge-is-brain is the
# default; set TEAPORT_AGENT_FIRST=1 to enable. (AGENT_FIRST is defined once, in
# tools.py — imported here so both front-ends share the same switch.)
AGENT_FIRST_DIRECTIVE = (
    "AGENT-FIRST MODE — this overrides earlier tool guidance. For EVERY user "
    "message, immediately call openclaw_agent_consult with the user's request as one "
    "self-contained sentence (add brief context from the conversation when "
    "needed). Call it SILENTLY: no preamble sentence, no other tools, and never "
    "answer from your own knowledge. When the result arrives, speak its answer "
    "naturally in one or two short spoken sentences."
)


def agent_first_directive(tools) -> str:
    """AGENT_FIRST_DIRECTIVE for a session's active tools: the ones the model may still
    call itself are the session's own controls (tools.Tool.direct — the voice tools and
    the device's), named from what this session has. With the default tools that is
    "Only list_voices and switch_voice may be called directly.", the tuned wording."""
    direct = [t.name for t in tools if t.direct]
    if not direct:
        return AGENT_FIRST_DIRECTIVE
    names = direct[0] if len(direct) == 1 else ", ".join(direct[:-1]) + " and " + direct[-1]
    return AGENT_FIRST_DIRECTIVE + " Only " + names + " may be called directly."

# How long pipecat may spend setting the pipeline up, and how long a StartFrame may
# take to cross it, before it gives up and tears the pipeline down (1.8.0; 1.7.0 waited
# forever). The STT's engine connect happens inside that StartFrame and is by far the
# long pole, so the budget is its worst case plus room for the ~20 processors behind it.
# Generous on purpose: too long only delays the give-up on a pipeline that was never
# going to start, while too short KILLS one that would have — including the deliberate
# "start anyway and speak the can't-hear warning" path stt.py takes on a failed connect.
_PIPELINE_PHASE_TIMEOUT_S = _STT_CONNECT_BUDGET_S + 20.0


# Non-English TTS languages → the name to steer the LLM to reply in, so a selected
# Spanish/Italian/… voice speaks coherent text rather than mispronounced English.
# Derived from the single voice-inventory source (engine_tts.LANG_NAMES); English
# needs no directive — the shared persona is already English.
_TTS_LANG_NAMES = {k: v for k, v in LANG_NAMES.items() if not k.startswith("en-")}


def user_aggregator_params(**kwargs) -> LLMUserAggregatorParams:
    """The user aggregator's params with the choices every brain session makes, the
    rest (VAD analyzer, turn strategies, timeouts) from the caller. The test rigs that
    build a real aggregator build it here too, so they run the turn shape production
    runs rather than pipecat's defaults.

    - user_mute_strategies=[]: barge-in is the whole point of this surface (the OpenClaw
      Talk client does its own echo cancellation), so the user is NOT muted while the
      bot speaks -- smart-turn endpointing handles turn-taking instead.
    - empty_user_turn=None: pipecat 1.12 answers a user turn that ends with no words by
      default: when it cut the bot off, it adds an "ask them to repeat" developer
      message and runs the LLM. Here a wordless turn is often deliberate -- the closer
      ends the turn that words Wi-Fi setup or OpenClaw's run control took opened,
      emptied (taken_turn.py) --
      and a noise barge-in is the pauser's to resume (barge_pause.py), so off."""
    return LLMUserAggregatorParams(user_mute_strategies=[], empty_user_turn=None, **kwargs)


# Who may hold the engine's single STT slot is not decided here: every front-end asks
# the session arbiter (session_arbiter.py) before it runs the pipeline built below.


# How long greet() waits for the STT tri-state to resolve before treating it as
# can't-hear. The loopback engine answers in well under a second and a 503 now
# resolves within the connect retry budget, but an unreachable HOST (SYN blackhole —
# box off) takes the websockets ~10s open timeout to fail, so the window has to
# outlast that. Named so tests can shorten it instead of sitting through it.
_STT_RESOLVE_POLLS = 120
_STT_RESOLVE_INTERVAL_S = 0.1


def reply_language_line(lang_name: str) -> str:
    """The system line that has the model reply in a non-English voice's language."""
    return f"Always reply to the user in {lang_name}."


def _build_initial_messages(system_prompt: str, lang_name: str | None, *,
                            context_notes: bool = False, tools=(),
                            recorded: str | None = None) -> list:
    """The context's starting messages: the shared persona system prompt, the line that
    it is an AI and says so if asked (ai_disclosure.PROMPT_LINE), the
    AGENT-FIRST directive when that mode is on (naming the session's direct `tools`), a
    reply-language directive when a non-English TTS voice/language was selected, and,
    where the front-end takes client
    context notes (/talk), the line that says they are never instructions, and on a
    recorded phone call the line that says so (call_recording.CallRecording.prompt_line).
    Used both at
    build time and for the SIP per-call reset so a reset restores the exact starting
    context."""
    msgs = [{"role": "system", "content": system_prompt},
            # Every session, whatever the persona: it is an AI and says so (ai_disclosure).
            {"role": "system", "content": ai_disclosure.PROMPT_LINE}]
    if AGENT_FIRST:
        msgs.append({"role": "system", "content": agent_first_directive(tools)})
    if lang_name:
        msgs.append({"role": "system", "content": reply_language_line(lang_name)})
    if context_notes:
        msgs.append({"role": "system", "content": CONTEXT_NOTES_LINE})
    if recorded:
        msgs.append({"role": "system", "content": recorded})
    return msgs


class StartNotice:
    """The conversation-start notice (#280): one fixed line, heard in full when a
    conversation starts on the owner's surface -- a Talk connect, the room's first
    greeting, a wake that starts a new conversation (AgentSession.say_start_notice) --
    and not without a model (whose line says it all). Today: the room's optional AI
    greeting (`ai_greeting`: TEAPORT_ROOM_AI_GREETING, ai_disclosure.py, each new room
    conversation) and the trial credit's warnings (credit.MONITOR.notice; told() once
    one has played), the two as one line when both are due."""

    def __init__(self, voice_lang, phrases, settings_phrase, ai_greeting: bool = False):
        self.voice_lang = voice_lang
        self.phrases = phrases
        self.settings_phrase = settings_phrase
        self.ai_greeting = ai_greeting
        self.msgid = None

    def line(self) -> str | None:
        self.msgid = credit.MONITOR.notice(
            settings=settings_access.usable([self.settings_phrase]))
        parts = [ai_disclosure.room_line(self.voice_lang())] if self.ai_greeting else []
        if self.msgid is not None:
            text = i18n.for_espeak(self.voice_lang())._(self.msgid)
            if self.phrases is not None:
                self.phrases.note_said(text)  # it quotes "open my settings": heard back, ours
            parts.append(text)
        return " ".join(parts) or None

    def told(self) -> None:
        if self.msgid is not None:
            credit.MONITOR.told(self.msgid)


class AgentSession:
    """Everything a front-end drives after build_agent_session(): the PipelineWorker to
    run, the LLMContext, the STT service (for the greeting's tri-state check), the
    TranscriptLedger observer, and the FollowupGate. greet() is the shared lifecycle
    helper both front-ends call.

    tts and llm are carried for the same reason stt is — so the session's own services
    are reachable without taking the pipeline apart. No front-end drives them today;
    the tests use them to check the wiring the factory does around them."""

    # The robust greeting: a USER-role stage direction (NOT a system-only note). At
    # connect the context is otherwise system-only, and strict OpenAI-compatible
    # providers (observed: OpenRouter->qwen3) reject a system-only completion with
    # "No user query found in messages". The parenthetical reads as a call-connected
    # cue, so the persona still generates the wording.
    _GREETING = "(The call/session just connected. Greet me warmly in one short sentence.)"
    # The same cue for a session RESUMED mid-call: the brain was restarted while a
    # caller stayed on the line, and the gateway replayed the call to the new process
    # (teaport-sip's reconnect replay, `"replay": true`). The caller has been sitting in
    # silence for a few seconds, and everything said before is gone with the old
    # process, so a warm hello from scratch reads as a bot that forgot them. A short
    # apology and "where were we?" is what a person would say -- neutral on purpose, since
    # the gap may have come while the caller was talking, while the bot was, or in silence.
    _RESUME_GREETING = (
        "(The line dropped out for a moment and has just come back, and you lost the "
        "conversation before that. In one short sentence, say sorry, you lost me for a "
        "moment, and ask where we were.)"
    )
    # Spoken when the engine's single STT slot is already held by another process (the
    # session arbiter keeps this brain's own front-ends from ever meeting there; this is
    # for anything else on the engine, a standalone test rig say: whoever connects first
    # holds it, the second hears this). Unified wording for both front-ends: the
    # SIP side hangs the caller up after it plays, the OpenClaw side lets its own client
    # disconnect — so a neutral "busy, try again" reads right on a phone and in the app.
    _BUSY_MESSAGE = N_(
        "Sorry, the voice assistant is busy with another session right now — "
        "please try again in a moment."
    )
    # Spoken when STT is unavailable for any OTHER reason — engine service dead, box
    # off, wrong host. These are NOT the same failure and must not read the same:
    # "busy with another session" sends the user to the FAQ's "stop the local brain so
    # the line wins the slot" remedy for what is actually a down engine. The STT
    # service distinguishes them (stt.slot_busy) because a REJECTION is exactly what it
    # retries and an unreachable host is what it does not.
    _UNAVAILABLE_MESSAGE = N_(
        "Sorry, I can't hear you right now — my speech recognition isn't available. "
        "Please try again in a moment."
    )

    def __init__(self, *, task, context, stt, tts, llm, ledger, followup_gate,
                 client_notes=None, input_mute=None):
        self.task = task
        self.context = context
        self.stt = stt
        self.tts = tts
        # None: no model could be made (#277). The session runs on without one: its
        # requests for a reply get a fixed line (llm_error_speaker.py, NO MODEL AT ALL);
        # a phone call is told so and hung up instead (sip_server).
        self.llm = llm
        self.ledger = ledger
        self.followup_gate = followup_gate
        # Takes the Talk client's context notes into the LLM context (client_notes.py);
        # None unless built with context_notes. The OpenClaw front-end reads its limits
        # for the /talk hello.
        self.client_notes = client_notes
        # Stops the user's audio reaching the pipeline (say_last_line).
        self.input_mute = input_mute
        # Set by greet() when the STT slot is busy: the front-end reads it to end the
        # session cleanly after the busy line plays (SIP hangs up; OpenClaw lets its
        # client disconnect). False on a normal greeting.
        self.should_end = False
        # Why it should end: "busy" (the engine's slot is held), "unavailable", or
        # "disclosure" (a call's AI disclosure was not heard in full: hang up).
        self.end_reason: str | None = None
        # On hold for a phone call (hold / resume), and what keeps it alive meanwhile.
        self.held = False
        self.hold_line_said = False   # hold() played its step-away line (a failed hold adds no goodbye)
        self._keeper = None
        # Asks this conversation whether to take a phone call (call_prompt.CallPrompt);
        # None where it cannot be asked (build_agent_session decides).
        self.call_prompt: call_prompt.CallPrompt | None = None
        # The barge-in pauser (barge_pause.BargeInPauser), where playout can pause: held
        # off for a line said unpausable (own_line).
        self.barge_pauser: barge_pause.BargeInPauser | None = None
        # Fixed phrases' lines said in place of a reply (say_in_place), still playing.
        self._lines: set = set()
        # own_line's lines not queued yet (claim_first_words waits for them).
        self._placing: set = set()
        # The brain's own cuts open now (_own_cut): owed.own_cut holds while any is.
        self._own_cuts = 0

    # Set by build_agent_session, not here: the session's thinking-sound bed (the
    # typing keys that echo like speech), or None where the front-end has none.
    thinking_sound: ThinkingSound | None

    # The rest of the factory's wiring, likewise -- each None where the session has
    # none: the turn-taking knobs it was built for (endpointing.TurnSettings), spoken
    # Wi-Fi setup and the fixed phrases (wifi_voice.PhraseVoice), the book of what the
    # caller is owed (owed.Owed), the room's goodbye backstop and its "go to sleep"
    # phrase (goodbye), and the VAD analyzer, the Onset... composite _vad_cls builds.
    turns: TurnSettings | None = None
    wifi: WifiSetupVoice | None = None
    phrases: PhraseVoice | None = None
    owed: Owed | None = None
    goodbye_sleep: goodbye.GoodbyeSleep | None = None
    sleep_phrase: goodbye.SleepPhrase | None = None
    vad_analyzer: SpeechOnsetMixin | None = None
    # The heard corrector (heard_context.py): what puts in or takes out a context line
    # without shifting its window (follow_box_voice).
    heard: HeardContextCorrector

    def follow_box_voice(self, voice: str) -> None:
        """The box's voice is `voice` now (box_voice.set_box_voice, #558): this session
        speaks it from its next line, the model is told to reply in its language (the
        line its build put in, changed in place, added, or dropped for English: an
        asleep room session lives for hours), and its wake gate, on the voice language's
        phrase, listens for the new language's."""
        self.tts.set_voice(voice)
        # The wake phrase before the context: an edit that fails leaves it switched.
        if self.wake_gate is not None:
            self.wake_gate.follow_voice(voice)
        self._set_reply_language(_TTS_LANG_NAMES.get(getattr(self.tts, "espeak_language", "en-us")))

    # The reply-language line this session's context holds (the dict itself, never found
    # by its words: a persona can open with the same ones), or None.
    reply_line: dict | None = None

    def _set_reply_language(self, lang_name: str | None) -> None:
        """The context's reply-language line to `lang_name`'s. English (None) needs none
        in a session with nothing said yet (the line goes); once there is a conversation
        -- in the old language, maybe with a note to keep to it -- the line says English
        outright.
        Through the heard corrector, whose positional window an insert or a removal would
        otherwise shift; a change of language is one change in place. Never the first
        message (the persona, which refresh_host rewrites in place)."""
        msgs = self.context.get_messages()
        line = self.reply_line if any(m is self.reply_line for m in msgs) else None
        talked = any(not (isinstance(m, dict) and m.get("role") == "system") for m in msgs)
        name = lang_name or ("English" if talked else None)
        if name is not None and line is not None:
            line["content"] = reply_language_line(name)
        elif line is not None:
            self.heard.drop_messages([line])
            self.reply_line = None
        elif name is not None:
            # After the leading system lines (the persona, the AI line, agent-first),
            # where the build puts it: before the notes line and the conversation.
            at = 1
            while (at < len(msgs) and msgs[at].get("role") == "system"
                   and msgs[at].get("content") != CONTEXT_NOTES_LINE):
                at += 1
            self.reply_line = {"role": "system", "content": reply_language_line(name)}
            self.heard.insert_message(at, self.reply_line)

    async def greet(self, resumed: bool = False, *, speak: bool = True, hello: bool = True,
                    prepared: str | None = None, notice: str | None = None):
        """Greet the user with an LLM turn — but only through a working STT.

        `resumed` is for a session that picks up a call already in progress (the SIP
        gateway replayed it to a restarted brain): it cues a short "sorry, I lost you
        for a moment, where were we?" instead of the from-scratch greeting. Everything else — the STT
        wait, the busy/unavailable lines — is the same either way.

        If STT didn't connect (e.g. the single-session engine's STT slot is already
        held → 503), speak a busy message and flag the session to END instead of
        greeting, otherwise the bot 'talks but can't hear'. STT connect fires on
        StartFrame; the loopback engine resolves the tri-state in well under a second,
        but an unreachable engine HOST (SYN blackhole — box off) takes the websockets
        ~10s open timeout to fail, so wait out the full resolution window. The healthy
        path still resolves fast, so this adds no latency when things work; still-None
        after the window is treated as can't-hear too, not greeted through.

        On the busy path this sets self.should_end and queues the busy line but does NOT
        block: the front-end decides how to end (SIP waits for the line to play, then
        hangs up; OpenClaw leaves it to its existing client-disconnect path). The normal
        (STT-available) greeting is unchanged.

        The mic path's wake sessions (wake_gate.py) pass speak=False: a box asleep in a
        room must not announce a busy engine to it, so the line is not spoken and the
        front-end ends the session quietly (end_reason says why). hello=False: the STT
        check alone, no greeting (one asleep, or a conversation continued, is not
        greeted).

        A recorded call (self.recording, call_recording.py) starts recording here.

        `notice`: a line said first, heard in full, before the greeting and outside the
        context (a phone call's AI disclosure, with the recording notice after it on a
        recorded call: ai_disclosure.call_notice). The caller is not listened to while it
        plays, so a "hello?" over it cannot cut it, and the greeting is queued only once
        it has played: queued behind it, the two could play as one span and the caller
        would stay unheard through the greeting too. Only when the greeting is: a call
        that cannot be heard is not recorded talking to anyone. A notice that does not
        play to its end (NOTICE_MAX_SECS on, or cut) means the caller was not told they
        are talking to an AI: no greeting, nothing recorded, and the session should end
        (should_end, end_reason "disclosure": the front-end hangs up)."""
        await self._stt_resolved()
        if self.stt.stt_available is not True:
            # Say WHICH failure it was. slot_busy is True only when the engine actively
            # rejected us (503 — its one session is taken, after the connect retry gave
            # the previous session's close time to land); False for an unreachable host
            # and None when the tri-state never resolved at all, both of which mean the
            # engine, not another session, is the problem.
            busy = self.stt.slot_busy is True
            logger.warning(
                ("STT slot held by another session at connect — " if busy else
                 "STT engine unavailable at connect (not a busy slot) — ")
                + ("speaking the warning and ending this session instead of greeting" if speak
                   else "ending this session quietly (a mic session asleep: nobody asked)")
            )
            self.should_end = True
            self.end_reason = "busy" if busy else "unavailable"
            if not speak:
                return
            # append_to_context=False: the pipeline talking, not the model -- never
            # an assistant message, and a marked filler for TranscriptLedger.
            lang = getattr(self.tts, "espeak_language", "en-us")
            t = i18n.for_espeak(lang)
            said = t._(self._BUSY_MESSAGE) if busy else t._(self._UNAVAILABLE_MESSAGE)
            if notice:
                # A phone call (only a call has a notice): told it is an AI first, as
                # every answered call is (ai_disclosure.py).
                said = ai_disclosure.before(lang, said)
            await self.task.queue_frames([TTSSpeakFrame(said, append_to_context=False)])
            return
        if not hello:
            return
        if not self.may_greet():
            return  # a first-boot setup has the room: its welcome is the first words
        # A recorded call is armed here, never on a call that cannot be heard (above):
        # it starts as the notice plays (call_recording.py), or the greeting with the
        # notice off.
        rec = self.recording if self.recording is not None and self.recording.active else None
        if notice:
            if rec is not None:
                rec.arm("notice")
            heard = await self._say_notice(notice)
            if not heard:
                # Not told they are talking to an AI (ai_disclosure.py): no conversation,
                # and nothing of it kept -- a notice cut part-way may have started the
                # recording. The caller stays unheard until the hangup (_say_notice).
                if rec is not None:
                    rec.arm(None)
                    if rec.started:
                        rec.discard()
                logger.warning("the call's notice (AI disclosure) was not heard in full "
                               "-- ending the call instead of greeting")
                self.should_end = True
                self.end_reason = "disclosure"
                return
            if rec is not None and not rec.started:
                # Played to its end, but no word of it reached the recorder (a voice
                # without word timings): the caller has been told, so start now.
                await self.task.queue_frames([call_recording.start_frame()])
        elif rec is not None:
            rec.arm("any")
        elif not resumed:
            # The conversation-start notice (#280), heard in full ahead of the greeting
            # the way the recording notice is (the two never meet: that one is a phone
            # call's, this one never is).
            await self.say_start_notice()
            if self.on_hold:
                return  # a phone call put it on hold while the notice played: no greeting
            if not self.may_greet():
                return  # a first-boot setup took the room while the notice played
        # Without a model the cue goes in the same way: its request is the one the
        # no-model line answers (llm_error_speaker.py), so a greeting says it.
        self.context.add_message(
            {"role": "user", "content": self._RESUME_GREETING if resumed else self._GREETING})
        if prepared:
            # Asked of the model already (prepare_greeting, a phone call's ring head
            # start): spoken at once, as the agent's words -- the assistant aggregator
            # puts it in the context after the cue, as if the completion had run now.
            await self.task.queue_frames([TTSSpeakFrame(prepared)])
            return
        await self.task.queue_frames([LLMRunFrame()])

    # How long greet() waits for the call's notice (the AI disclosure, and the recording
    # notice on a recorded call: ~4 s of speech) to play before ending the call. Counted
    # from when the line is queued (_hold_line, after own_line's settle), so it covers the
    # voice's first audio and the speech, not the bring-up.
    NOTICE_MAX_SECS = 12.0
    # The owner's recording of this call (call_recording.CallRecording); None off a call.
    recording = None
    # The conversation-start notice (build_agent_session, #280): an object whose line()
    # gives the line due (or None) and told() records it as heard; None where there is
    # no such notice (a phone call, a bridge, no model).
    start_notice: StartNotice | None = None
    # The mic path's wake gate (wake_gate.WakeGate), or None (build_agent_session sets it).
    wake_gate = None
    # A room without wake words held until the box is ready to talk (agent_ready.RoomHold;
    # gateway_server sets it), or None.
    room_hold = None
    # Who took this session's first words from the greeting (claim_first_words: a
    # first-boot setup), or None: the greeting has them.
    first_words: str | None = None
    # hold() has begun (set before its first await) and resume() has not run: with held,
    # what a line that ends meanwhile must read (say_start_notice).
    holding = False

    @property
    def on_hold(self) -> bool:
        """On hold for a phone call, or being put on hold now."""
        return self.held or self.holding
    # How long say_start_notice() waits for its line to play.
    START_NOTICE_MAX_SECS = 15.0

    async def say_start_notice(self) -> bool:
        """The conversation-start notice, if one is due: heard in full, the user unheard
        while it plays (_say_notice's way, the recording notice's), and recorded as told
        only once it played to its end -- one cut short is due again next time. True when
        a line was said."""
        notice = self.start_notice
        line = notice.line() if notice is not None else None
        if not line:
            return False
        try:
            played = await self._say_whole(line, self.START_NOTICE_MAX_SECS,
                                           name="the conversation-start notice")
        finally:
            # Listening again -- unless a phone call is putting this conversation on hold
            # (holding: set before hold() awaits anything): it stays unheard until resume().
            if self.input_mute is not None and not self.on_hold:
                self.input_mute.muted = False
        if played and notice is not None:
            notice.told()
        return True

    async def start_with_notice(self) -> None:
        """A wake's new conversation (WakeGate.wake): the notice heard in full, then the
        greeting asked for -- queued from here, not pushed from inside the STT, which
        must not wait on a line that has to pass it."""
        if not self.may_greet():
            return
        await self.say_start_notice()
        if self.on_hold or getattr(self.task, "has_finished", lambda: False)():
            return  # on hold for a call, or over: no greeting into it
        if not self.may_greet():
            return  # a first-boot setup took the room while the notice played
        await self.task.queue_frames([LLMRunFrame()])

    async def _say_notice(self, notice: str) -> bool:
        """Play `notice` heard in full (_say_whole: the pipeline talking, not the model),
        then listen to the caller again -- only once it has played to its end (True): a
        call whose notice did not is ended unheard (greet)."""
        heard = False
        try:
            heard = await self._say_whole(notice, self.NOTICE_MAX_SECS,
                                          name="the call's notice")
            return heard
        finally:
            if heard and self.input_mute is not None:
                self.input_mute.muted = False

    async def _stt_resolved(self) -> None:
        """Until the STT has connected or failed to (stt_available is not None), within
        greet()'s resolution window."""
        for _ in range(_STT_RESOLVE_POLLS):
            if self.stt.stt_available is not None:
                return
            await asyncio.sleep(_STT_RESOLVE_INTERVAL_S)

    async def prepare_greeting(self) -> str | None:
        """The greeting's words, asked of the model before anyone can hear them: the
        phone's ring head start (sip_server), so the answered caller hears it at once
        instead of after a completion. Out of the pipeline -- llm.run_inference on a copy
        of the context with the greeting cue, without tools -- so nothing is said or kept
        until greet(prepared=...) speaks it. None when the STT cannot hear (greet() says
        so instead), or the model gave no usable words (greet() asks it again, the usual
        way). None with no model (#277): greet() has its line said."""
        await self._stt_resolved()
        if self.stt.stt_available is not True or self.llm is None:
            return None
        ctx = LLMContext(list(self.context.get_messages())
                         + [{"role": "user", "content": self._GREETING}])
        text = await self.llm.run_inference(ctx)
        if not isinstance(text, str):
            return None
        # Judged RAW, as the guard's counter judges the stream (#70): the fold erases
        # zero-width characters and collapses a dot run to "...", so a verdict on the
        # folded text passed "Hello, thanks for calling, how can" + 895 U+200B as its
        # truncated prefix, and a 2340-dot run as "Hi there...".
        if llm_text_guard.is_degenerate(text):
            return None
        text = strip_urls_for_speech(llm_text_guard.fold_degenerate_chars(text)).strip()
        return text or None

    # How long own_line lets the interruption clear the way before the line goes in; and
    # how much longer, at most, it waits for the interruption to reach the FollowupGate
    # (a pipeline that never passes it on) before the line goes in all the same.
    _OWN_LINE_SETTLE_S = 0.2
    _OWN_LINE_SETTLE_MAX_S = 5.0

    @contextlib.asynccontextmanager
    async def own_line(self, line: str, *, append_to_context: bool, unpausable: bool = False):
        """Stop whatever is being said and put `line` in its place, yielding the watch on
        its delivery (FollowupGate.watch_delivery): the session's last line
        (say_last_line), the phone ringing over a sentence (call_prompt.CallPrompt.ask).
        `unpausable`: the box's own urgent line -- no barge-in pause stops it for as long
        as the block runs (BargeInPauser.hold_off); the user is still heard, and words
        over it still barge in.
        The cut is the brain's, not the caller's: the owed book counts no cut telling and
        reads no words for it (owed.Owed.own_cut, #231) -- for as long as the block runs,
        not a timer the ledger's charting of the cut could lose to."""
        # Until the line is queued: a first-boot claim waits for it, then cuts it too
        # (claim_first_words), rather than cut before it and let it play after.
        placed = asyncio.get_running_loop().create_future()
        self._placing.add(placed)
        try:
            async with self._own_cut(unpausable=unpausable):
                gate = self.followup_gate
                delivery = gate.watch_delivery()
                await self.task.queue_frames([TTSSpeakFrame(line,
                                                            append_to_context=append_to_context)])
                if not placed.done():
                    placed.set_result(None)
                yield delivery
        finally:
            if not placed.done():
                placed.set_result(None)
            self._placing.discard(placed)

    def may_greet(self) -> bool:
        """Whether a greeting may still be said: not once a first-boot setup took the
        room's first words (claim_first_words). Every greeting path asks it: greet(),
        start_with_notice() and a wake word's greeting (wake_gate.WakeGate.may_greet)."""
        if self.first_words is None:
            return True
        logger.info(f"greeting dropped: {self.first_words} has the room")
        return False

    @contextlib.asynccontextmanager
    async def claim_first_words(self, why: str, still=lambda: True):
        """A first-boot setup takes the room (#559): it outranks the greeting. Whatever is
        in flight -- the greeting asked of the model and not back yet, its speech, a reply,
        a line of the brain's own being put in (own_line: once it is queued, so it is cut
        too) -- is cut, the brain's own cut, held while the block puts the welcome in, as
        own_line holds it for its line. Every greeting after this is dropped (may_greet),
        and the greeting cue goes from the context (_drop_greeting_cue), so the first real
        turn is not answered as a greeting. Yields True. `still()`, asked once the lines
        being put in are in: False when the claim is no longer wanted (the owner's own
        setup began meanwhile) -- then nothing is cut, greetings are allowed again, and the
        block gets False."""
        self.first_words = why
        placing = [f for f in self._placing if not f.done()]
        if placing:
            await asyncio.wait(placing, timeout=self._OWN_LINE_SETTLE_S
                               + self._OWN_LINE_SETTLE_MAX_S + 1.0)
        if not still():
            self.first_words = None
            logger.info(f"{why} no longer takes the room — nothing cut")
            yield False
            return
        logger.info(f"{why} takes the room's first words — cutting whatever is in flight")
        async with self._own_cut():
            self._drop_greeting_cue()
            yield True

    def _drop_greeting_cue(self) -> None:
        """The greeting cue at the context's end taken out, with every assistant message
        after it -- a greeting cut part-way, or one played in full: either way no greeting
        is owed any more, and the setup's words are the conversation's start
        (claim_first_words). A greeting that called a tool keeps its cue, its call and the
        call's result: they are one exchange, and the model is owed the pairing."""
        messages = list(self.context.get_messages())
        cues = (self._GREETING, self._RESUME_GREETING)
        for i in range(len(messages) - 1, -1, -1):
            m = messages[i]
            if m.get("role") == "user":
                if m.get("content") in cues and all(
                        n.get("role") == "assistant" and not n.get("tool_calls")
                        for n in messages[i + 1:]):
                    self.context.set_messages(messages[:i])
                    logger.info("the greeting cue (and any greeting said) taken out of the "
                                "context")
                return

    @contextlib.asynccontextmanager
    async def _own_cut(self, *, unpausable: bool = False):
        """Stop whatever is being said or on its way (an interruption), the brain's own
        cut, and hold it while the block puts its own words in (own_line,
        claim_first_words): the owed book counts the cut as the brain's until the block
        ends."""
        # Counted, not a flag: a claim that cuts an own line it waited for holds the cut
        # past that line's end, until its own block is over.
        owed = getattr(self.llm, "owed", None)
        self._own_cuts += 1
        if owed is not None:
            owed.own_cut = True
        pauser = self.barge_pauser
        if pauser is not None and unpausable:
            pauser.hold_off(True)
        # The barge-in pauser hears of the cut until the interruption has gone through:
        # a reply it paused is ended by the box's own line, not by the caller's words.
        cutting = pauser is not None
        if pauser is not None:
            pauser.own_cut(True)
        try:
            gate = self.followup_gate
            seen = gate.interruptions
            await self.task.queue_frames([InterruptionWorkerFrame()])
            await asyncio.sleep(self._OWN_LINE_SETTLE_S)
            # Armed after the interruption has gone through (it settles every watched
            # reply as cut) and before the line is queued. Waited for, not assumed of the
            # settle: on a starved CPU it can take longer, and the line queued ahead of it
            # was cut by it, its watch settled as cut with it -- the call prompt's answer
            # time ran out on a question nobody heard, and the call was taken (#293).
            # The count can't tell this interruption from another's: one that reaches the
            # gate inside the settle (the room's user starting a turn as the phone rings)
            # lets the line go ahead of a late own one, as on main. Two coincidences, and
            # waiting on the line's own interruption needs the task's flush probe, a
            # change to every own line (#340). A pipeline that has ended passes nothing
            # on: the gate says so, and the line goes in at once, with no warning.
            if gate.interruptions == seen:
                try:
                    await asyncio.wait_for(gate.interrupted_since(seen),
                                           self._OWN_LINE_SETTLE_MAX_S)
                except asyncio.TimeoutError:
                    logger.warning("own line: the interruption did not reach the follow-up "
                                   f"gate within {self._OWN_LINE_SETTLE_MAX_S:g} s more — "
                                   "the line goes in anyway")
            if cutting and pauser is not None:
                cutting = False
                pauser.own_cut(False)
            yield
        finally:
            self._own_cuts -= 1
            if owed is not None:
                owed.own_cut = self._own_cuts > 0
            if cutting and pauser is not None:
                pauser.own_cut(False)
            if pauser is not None and unpausable:
                pauser.hold_off(False)

    async def say_last_line(self, line: str, max_secs: float, *,
                            append_to_context: bool = False) -> bool:
        """Say `line` as this session's last words, heard in full: stop whatever is being
        said, stop listening (so the user talking over it cannot barge in and cut it), say
        the line, and wait -- up to max_secs -- until it has played. The pipeline
        talking, not the model: never an assistant message, unless `append_to_context`
        (a conversation going on hold: the model should know it said it). True when it
        played to the end. The caller ends the session after (the session arbiter, for a
        phone call), or puts it on hold (hold())."""
        return await self._say_whole(line, max_secs, append_to_context=append_to_context,
                                     name="the session's last line")

    async def _say_whole(self, line: str, max_secs: float, *, name: str,
                         append_to_context: bool = False) -> bool:
        """Say `line` heard in full: stop listening (so talking over it cannot cut it),
        put it in place of whatever is being said (own_line), and wait -- up to max_secs
        -- until it has played. True when it played to the end. The caller is left
        unheard: the caller of this decides when to listen again."""
        if self.input_mute is not None:
            self.input_mute.muted = True
        return await self._hold_line(line, max_secs, name=name,
                                     append_to_context=append_to_context)

    async def _hold_line(self, line: str, max_secs: float, *, name: str,
                         append_to_context: bool = False,
                         placed: asyncio.Future | None = None) -> bool:
        """Put `line` in place of whatever is being said (own_line) and hold the block --
        the brain's own cut -- until it has played or been cut, up to max_secs, and never
        past the session's end. True when it played to the end. `placed` gets True once
        the line is queued (what was being said is gone by then), False if it never was."""
        try:
            async with self.own_line(line, append_to_context=append_to_context) as delivery:
                if placed is not None and not placed.done():
                    placed.set_result(True)
                gate = self.followup_gate
                done = asyncio.ensure_future(delivery.done.wait())
                ended = asyncio.ensure_future(gate.until_ended())
                try:
                    await asyncio.wait({done, ended}, timeout=max_secs,
                                       return_when=asyncio.FIRST_COMPLETED)
                finally:
                    done.cancel()
                    ended.cancel()
                if delivery.done.is_set():
                    return not delivery.interrupted
                gate.drop_delivery(delivery)
                if not gate.ended:
                    logger.info(f"{name} did not finish within {max_secs:g} s — going on")
                return False
        finally:
            if placed is not None and not placed.done():
                placed.set_result(False)

    async def say_in_place(self, line: str, max_secs: float) -> bool:
        """A fixed phrase's answer to the caller (wifi_voice.PhraseVoice.say), heard while
        the bot is replying -- speaking, paused over the caller's words, or about to: stop
        that reply the way a barge-in does, its queued audio and all, and say `line` in
        its place (own_line), the caller still heard. Returns True once the line is in;
        the block is held in the background until it has played (or max_secs, or the
        session's end). False when there is nothing to stop, or the line could not be put
        in: the phrase says its line as usual.

        Without it, the words a phrase took are no turn to the barge-in pauser, which
        resumed the reply, and the line waited behind the rest of it (#389)."""
        if not self.followup_gate.replying:
            return False
        placed = asyncio.get_running_loop().create_future()
        task = asyncio.ensure_future(self._hold_line(line, max_secs, name="a fixed phrase's line",
                                                     placed=placed))
        self._lines.add(task)
        task.add_done_callback(self._line_done)
        return await placed

    def _line_done(self, task: asyncio.Task) -> None:
        self._lines.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.opt(exception=task.exception()).warning(
                "a fixed phrase's line could not be put in place of the reply")

    # --- On hold for a phone call (the session arbiter's PROMPT, issue #111) ------------
    # While held, the pipeline runs on with nothing to do: the engine's STT session is
    # closed (the call has it), the user's audio is dropped before it, nothing waiting
    # to be said goes in (FollowupGate.set_held), and its client is told ({"type":
    # "hold"}, which the local audio bridge reads so its own keep-alive does not end the
    # room conversation). HoldKeepAliveFrame keeps pipecat's idle timeout from ending a
    # session the user is only waiting in: a call can outlast it.
    HOLD_KEEPALIVE_SECS = 60.0
    # How long resume() waits for its "where were we?" to play.
    RESUME_LINE_MAX_SECS = 6.0

    async def hold(self, line: str | None, max_secs: float) -> None:
        """Put this conversation on hold: say `line` (heard in full, and into the context:
        the model knows it stepped away), stop listening, and let the engine's STT
        session go. The pipeline, the client and the context stay; resume() brings it
        back. A wake's conversation-start notice still waiting to play is dropped."""
        # First, before any await: a conversation-start notice playing now (greet()'s,
        # or a wake's) reads this when it ends -- it must not listen again, nor greet.
        self.holding = True
        self.hold_line_said = False
        if self.wake_gate is not None:
            self.wake_gate.cancel_start()
        if line:
            # Played: a hold that fails after this has already told the user, and its end
            # adds no second goodbye. (Not played to the end: the end tells them.)
            self.hold_line_said = await self.say_last_line(line, max_secs,
                                                           append_to_context=True)
        elif self.input_mute is not None:
            self.input_mute.muted = True
        self.followup_gate.set_held(True)
        await self.stt.hold()
        self.held = True
        await self._tell_client({"type": "hold", "on": True})
        if self._keeper is None or self._keeper.done():
            self._keeper = asyncio.ensure_future(self._keep_alive_on_hold())

    async def resume(self, line: str) -> bool:
        """Back from hold: take an engine session again, listen again, and say `line`
        (into the context). False when the STT cannot connect: the session says it cannot
        hear and ends, as greet() would have it."""
        self.holding = False
        if self._keeper is not None:
            self._keeper.cancel()
            self._keeper = None
        await self.stt.resume()
        await self._stt_resolved()
        self.held = False
        self.followup_gate.set_held(False)
        await self._tell_client({"type": "hold", "on": False})
        if self.stt.stt_available is not True:
            logger.warning("back from hold, but the speech engine cannot hear -- saying so "
                           "and ending this session")
            self.should_end = True
            self.end_reason = "busy" if self.stt.slot_busy is True else "unavailable"
            t = i18n.for_espeak(getattr(self.tts, "espeak_language", "en-us"))
            spoken = t._(self._BUSY_MESSAGE) if self.end_reason == "busy" \
                else t._(self._UNAVAILABLE_MESSAGE)
            await self.task.queue_frames([TTSSpeakFrame(
                spoken, append_to_context=False)])
            await self.followup_gate.wait_until_delivered()
            await self.task.cancel()
            return False
        if self.input_mute is not None:
            self.input_mute.muted = False
        # Back once the line has been heard (or RESUME_LINE_MAX_SECS on): the session
        # arbiter waits this resume out before anyone else's question goes in, and a
        # question queued behind a line still playing would cut it off.
        delivery = self.followup_gate.watch_delivery()
        await self.task.queue_frames([TTSSpeakFrame(line)])
        try:
            await asyncio.wait_for(delivery.done.wait(), self.RESUME_LINE_MAX_SECS)
        except asyncio.TimeoutError:
            self.followup_gate.drop_delivery(delivery)
        return True

    async def _tell_client(self, message: dict) -> None:
        try:
            await self.task.queue_frames([OutputTransportMessageUrgentFrame(message=message)])
        except Exception as e:  # noqa: BLE001 — a pipeline already ending
            logger.debug(f"could not tell the client a {message.get('type')!r}: {e!r}")

    async def _keep_alive_on_hold(self) -> None:
        while True:
            await asyncio.sleep(self.HOLD_KEEPALIVE_SECS)
            if getattr(self.task, "has_finished", lambda: False)():
                return
            await self.task.queue_frames([HoldKeepAliveFrame()])

    # There is no reset_context() here any more. It existed for the pre-2612baf
    # persistent SIP pipeline, which reset the context between calls; the per-call
    # design builds a fresh pipeline (and a fresh context) each time, so nothing
    # called it. It also reached into HeardContextCorrector._done, a private write
    # that would have broken silently on a rename. If a persistent pipeline ever
    # comes back, give HeardContextCorrector a public reset() rather than restoring
    # this.


class HoldKeepAliveFrame(SystemFrame):
    """Sent through a pipeline on hold now and then (AgentSession.hold): one of the frames
    its idle timeout counts as activity, so a conversation waiting out a long phone call
    is not ended as idle. Every processor passes it on untouched."""


class InputMute(FrameProcessor):
    """Drops the user's audio while `muted`: nothing reaches the STT or the VAD, so
    nothing can barge in. Set for a session's last line (AgentSession.say_last_line).
    `follow`: a second one, below the STT, muted with the first, that drops the
    transcripts of audio the STT already had -- a final landing mid-line would otherwise
    start a turn and cut it."""

    def __init__(self, follow: "InputMute | None" = None,
                 kinds: tuple = (InputAudioRawFrame,)):
        super().__init__()
        self._muted = False
        self._follow = follow
        self._kinds = kinds

    @property
    def muted(self) -> bool:
        return self._follow.muted if self._follow is not None else self._muted

    @muted.setter
    def muted(self, value: bool) -> None:
        self._muted = value

    async def process_frame(self, frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if (self.muted and direction == FrameDirection.DOWNSTREAM
                and isinstance(frame, self._kinds)):
            return
        await self.push_frame(frame, direction)


def _end_session_when_unusable(service, what: str, task):
    """End the session if `service` is written off, and say what was lost.

    pipecat 1.8.0 gave every processor an is_usable flag that a permanent error clears
    FOR GOOD, and the services then enforce it themselves: an STT that gave up
    reconnecting is no longer handed audio and will not reconnect
    (stt_service.py `if not self.is_usable: return`, websocket_service.py "not
    reconnecting: the service is no longer usable"); a TTS written off is no longer
    handed text ("service is no longer usable, not speaking"); an output transport that
    timed out on a write drops every write after it. None of that ends anything — at
    1.7.0 there was no such flag and these all self-healed, so the pipeline is now
    perfectly happy to run deaf, mute, or unable to reach the caller for as long as they
    stay on the line, logging one "<processor> can no longer do its job" as it goes.
    Nothing else here would catch it: LLMErrorSpeaker answers only LLMService errors,
    and sip_server's teardown is driven by call-state events, not ErrorFrames.

    So: end the session. stop_when_done() is what ProcessorUnusablePolicy.END would do,
    applied to the three processors a session genuinely cannot do without rather than to
    every processor — see the policy note in build_agent_session for why not the policy.
    It drains first, so a reply already in flight still plays; the front-ends take it
    from there (OpenClaw's talk() falls into its finally, sip_server hangs the caller
    up — see the on_pipeline_finished handler in its _bring_up).

    Handlers registered on this event run as their own task (BaseObject only runs
    `sync=True` ones inline), so ending from here cannot block the frame that reported
    the error."""
    @service.event_handler("on_usable_changed")
    async def _on_usable_changed(svc, is_usable):
        if is_usable:
            # Only reachable if something calls set_usable(True) explicitly; pipecat
            # never brings a service back on its own.
            logger.info(f"{svc} can {what} again")
            return
        logger.error(f"{svc} can no longer {what}, and pipecat will not hand it any "
                     "more work — ending this session rather than leaving the user "
                     "with a half-dead one")
        await task.stop_when_done()


# The kwargs build_agent_session hands PipelineWorker, exactly as this site builds them
# (typed so the splat below checks against pipecat's signature).
class _PipelineWorkerKwargs(TypedDict):
    observers: list[BaseObserver]
    idle_timeout_frames: tuple[type[Frame], ...]
    cancel_on_idle_timeout: NotRequired[bool]


def build_agent_session(transport, *, voice: str | None = None,
                        language: str | None = None,
                        input_processors: list | None = None,
                        cancel_on_idle_timeout: bool | None = None,
                        stt_makeup_db: float = 0.0,
                        caption_every_final: bool = False,
                        context_notes: bool = False,
                        reply_hold_enabled: bool = False,
                        client_features: frozenset = frozenset(),
                        wake_gate=None,
                        room_hold=None,
                        front_end: str | None = None,
                        via: str | None = None,
                        host=None,
                        run_control: bool = False,
                        recording=None,
                        half_duplex: bool = False) -> AgentSession:
    """Build the shared teaport brain around `transport` and return an AgentSession.

    This is the single source of truth for the pipeline both front-ends run — the
    OpenClaw path gets exactly the sequence gateway_server built inline, and the SIP
    path gets the same full stack.

    The model is optional (#277). With no key or no endpoint address (services.NoModel)
    the session is built all the same, with no LLM and nothing that needs one (tools,
    speculation, the barge-in judge, recall): speech recognition, the fixed-phrase
    processors (Wi-Fi setup) and the fixed lines still run, and LLMErrorSpeaker answers
    every request for a reply in the LLM's place (llm_error_speaker.py, NO MODEL AT ALL).
    The next session made once a key exists has a model; this one ends when it finds
    one could be made.

    - voice / language: TTS selection (OpenClaw forwards them as WS query params). A
      voice's prefix implies its language; language can override the phonemizer.
      Missing/unknown → engine defaults (af_heart/en-us).
    - input_processors: optional processors inserted right after transport.input()
      (before the debug ep_in tap) — the ONLY place a front-end injects its own
      processors. SIP passes [HalfDuplexInputGate()]; OpenClaw passes nothing.
    - half_duplex: the call drops the caller's audio while anything plays (sip_server's
      HalfDuplexInputGate, SIP_HALF_DUPLEX): SIP_THINKING_SOUND types no such call
      (thinking_sound.enabled_for).
    - caption_every_final: the client drops a repeated assistant final itself, so
      CaptionTap sends every one (OpenClaw's plugin announces it with ?captions=2;
      see captions.sends_every_final). SIP leaves it off.
    - context_notes: the front-end takes a Talk client's context notes (/talk, the
      teaport.talk.context method): ClientNotes joins the pipeline and the system
      prompt gets its one line (client_notes.py). SIP leaves it off.
    - client_features: what the connected client can do itself (a /talk client's
      ?features=, tools.parse_client_features): offers the client tools that need
      them (set_volume, restart_session), and "phonemes" makes the TTS send each word's
      timed phonemes with the audio (the OLED face's mouth). SIP passes none. A client
      at the box ("local": the room mic's bridge) also gets the echo guard (echo_guard.py).
    - reply_hold_enabled: hold a reply's first audio while the caller is talking
      (reply_hold.py). Per front-end: sip_server passes reply_hold.SIP_ENABLED (on by
      default), gateway_server reply_hold.TALK_ENABLED (off by default).
    - wake_gate: the mic path's wake words (wake_gate.WakeGate; /talk ?wake=, from the
      local audio bridge). The STT consults it before it pushes any transcript, and it
      gets this session's context, to continue the mic conversation in and greet into.
    - room_hold: a room without wake words held until the box is ready to talk
      (agent_ready.RoomHold, #559). The STT consults it as it would a wake gate; its
      refresh asks for OpenClaw's voice context again before the greeting.
    - front_end: "sip", "talk" or "room" (the box's own mic, a /talk client) -- whose
      turn-taking knobs the session uses (endpointing.turn_settings: SIP_*/TALK_*/ROOM_*
      over the shared values). Only the turn-taking and a tool call's filler caption
      (charted ahead on "talk": captions.caption_ahead) tell "room" from "talk"; the
      call prompt below is offered to both.
    - via: the named bridge a "talk" session comes through ("discord":
      host_context.NAMED_CLIENTS, its ?client=), None for the plugin and the room. A
      bridge relays someone far from the box: no tool that needs someone at it
      (pair_device) is offered.
    - host: what the OpenClaw host composed for this session (host_context.HostContext:
      a Talk session's session_config frame, or what the plugin's voice-context route
      gives every other front end, host_context.fetch). Its instructions start the
      system prompt in place of the persona, and its consult schema replaces the brain's
      copy (tools.host_tool_schemas). None (no gateway, or one that could not answer):
      the persona and the brain's own schema; a wake session built so asks again when
      it wakes (refresh_host below).
    - run_control: the client answers whether OpenClaw's spoken run control took a final
      said while a consult runs (the teaport plugin's ?run_control=1): RunControlClaims
      joins the pipeline, below the transcript emitter (run_control.py), and the model is
      offered openclaw_agent_control, which the Talk client runs (tools.py, run control).
      Talk only.
    - recording: the owner's recording of this phone call (call_recording.CallRecording),
      or None. Its processors go directly below the output transport (and the guard's
      word tap), it writes the ledger's lines as its transcript, and the model is told
      the call is recorded. SIP only.
    - cancel_on_idle_timeout: forwarded to PipelineWorker only when set. NEITHER
      front-end sets it today: the OpenClaw pipeline is per-connection and the SIP one
      is per-CALL (sip_server._bring_up builds a fresh session for every caller), so
      neither has an idle brain to keep alive between sessions. It stays a parameter
      for the pre-2612baf persistent-SIP shape, which passed False so pipecat's
      idle-timeout could not cancel the brain between callers.
    """
    # pipecat 1.0 moved VAD off the transport onto the user aggregator
    # (LLMUserAggregatorParams.vad_analyzer); it drives endpointing + barge-in.
    turns = turn_settings(front_end)
    if front_end is not None:
        logger.info(f"turn-taking ({front_end}): stop {turns.endpoint_stop_secs}s, smart-turn "
                    f"ceiling {turns.smartturn_stop_secs}s, threshold "
                    f"{turns.smartturn_complete_threshold}, barge-in "
                    f"{turns.interrupt_min_words} word(s), VAD at "
                    f"{turns.vad_sample_rate} Hz")
    # Every session's VAD and Smart Turn run on ONE ONNX session per model, built with
    # the CPU arena off (onnx_sessions.py); before the analyzers are built, every time
    # (it is idempotent), so no front-end can build one ahead of it.
    onnx_sessions.install()
    vad_analyzer = _vad_cls(turns.vad_sample_rate)(
        params=VADParams(
            confidence=VAD_CONFIDENCE, min_volume=VAD_MIN_VOLUME,
            stop_secs=turns.endpoint_stop_secs,
        )
    )

    stt = make_stt(makeup_db=stt_makeup_db)
    stt.smartturn_stop_secs = turns.smartturn_stop_secs
    # Where the analyzer last heard the caller, so a commit is never drawn over their
    # resumed words (stt.py, THE CALLER'S VOICE).
    stt.vad_analyzer = vad_analyzer
    if room_hold is not None and wake_gate is None:
        stt.wake_gate = room_hold
    if wake_gate is not None:
        stt.wake_gate = wake_gate
        # TEAPORT_ENDPOINT_DEBUG's census, asleep and awake apart (endpoint_debug.py).
        if isinstance(vad_analyzer, endpoint_debug.InstrumentedSileroVAD):
            vad_analyzer.census_phase = lambda: "asleep" if wake_gate.asleep else "awake"
    # The room mic hears the box's own speaker: the bot's words it transcribes are not
    # the user's (echo_guard.py). The tap that tells it what played joins the pipeline.
    guard = echo_guard.EchoGuard() if echo_guard.ENABLED and "local" in client_features else None
    stt.echo_guard = guard
    try:
        llm = make_llm()
    except NoModel as e:
        # Not a model that fails (LLMErrorSpeaker's) but none at all: the session runs on
        # without one (the docstring; #277).
        logger.warning(f"no model for this session ({model_missing() or e}) — it runs "
                       "without one: speech recognition, Wi-Fi setup and fixed lines only")
        llm = None
    tts = make_tts(voice=voice, language=language, phonemes="phonemes" in client_features)
    # The voice's language, read at each use (a voice switch is followed): what the lines
    # the pipeline makes up itself are spoken in (llm_text_guard.recovery_text).
    voice_lang = lambda: getattr(tts, "espeak_language", None)  # noqa: E731
    if llm is not None:
        llm.lang_fn = voice_lang

    # A Talk session or the room mic can be asked whether to take a phone call (the session
    # arbiter's PROMPT; call_prompt.py), through the answer_phone_call tool: only where
    # that tool is on, and a model to call it. A call itself is never asked.
    prompt = (call_prompt.CallPrompt() if front_end in ("talk", "room") and llm is not None
              else None)
    # One tool set for the schema, the prompt and (below) the handlers: tools.active_tools.
    tool_ctx = ToolContext(tts=tts, client_features=frozenset(client_features),
                           call_prompt=prompt,
                           host_schemas=host_tool_schemas(host.tools) if host else (),
                           run_control=run_control, front_end=front_end, via=via)
    session_tools = active_tools(tool_ctx)
    if prompt is not None and not any(t.name == "answer_phone_call" for t in session_tools):
        prompt = None
    logger.info(f"tools: {', '.join(t.name for t in session_tools) or 'none'}"
                + (" (offered to no model: there is none)" if llm is None else ""))
    # Wi-Fi setup's voice half: only where its tool is active (switched on, a local
    # client, the unit installed). It also answers the spoken phrase with no LLM --
    # online too when there is none (wifi_voice.py).
    # It speaks the voice's language, read live (a switch_voice switches it too).
    # "open my settings" (settings_access.py, #279): the owner's surfaces only -- the room
    # and Talk, not a bridge relaying someone far away, never a phone call -- and only
    # where the front door is known. With or without a model.
    settings_phrase = (SettingsPhrase() if front_end in ("talk", "room") and via is None
                       and settings_access.heard_here() else None)
    # "go to sleep" (goodbye.SleepPhrase): the room's own way back to sleep, with or
    # without a model -- where end_conversation is offered there (the bridge with wake
    # words: client:sleep), as the goodbye backstop below. Talk has no sleep, and a phone
    # call ends by hanging up.
    sleep_phrase = (goodbye.SleepPhrase() if front_end == "room"
                    and any(t.name == goodbye.TOOL for t in session_tools) else None)
    fixed = [p for p in (settings_phrase, sleep_phrase) if p is not None]
    voice_lang = lambda: getattr(tts, "espeak_language", "en-us")  # noqa: E731
    wifi = (WifiSetupVoice(lang_fn=voice_lang, model=llm is not None, phrases=fixed)
            if any(t.name == "wifi_setup" for t in session_tools) else None)
    # The session's fixed phrases, one processor (wifi_voice.PhraseVoice): Wi-Fi setup's
    # where it is on, else one for the phrases above alone.
    phrases = wifi or (PhraseVoice(lang_fn=voice_lang, phrases=fixed) if fixed else None)
    # The pair_device tool's offer, screen and outcome note (pair_device.py): only where
    # that tool is active (switched on, a gateway, the room or a Talk session) and a model
    # can call it.
    pairing = (SessionPairing()
               if llm is not None and any(t.name == "pair_device" for t in session_tools)
               else None)
    # Words something else answers -- Wi-Fi setup's, OpenClaw's run control's (built below
    # once the gate exists) -- go on emptied, and this ends the turn they opened
    # (taken_turn.py: otherwise the stop strategy waits on words that never come, barge-in
    # dead).
    taken_closer = TakenTurnCloser() if phrases is not None or run_control else None
    # Where the caller's finals went when not to the model -- taken (Wi-Fi setup, run
    # control), judged a backchannel, dropped by the barge-in guard: what a sliced turn's
    # correction reads when its words are nowhere (turn_text.py), and what stands the
    # speculation asked on them down (below). Only where the setting asks for slices.
    taken_words = TakenWords() if stt.slices_asked else None
    if phrases is not None:
        phrases.taken_words = taken_words
    moods = mood_tag.ENABLED and "mood" in client_features

    def compose(host) -> str:
        """The system prompt for `host`. Identity: the host's instructions where the host
        composed them (OpenClaw's text: a Talk session's req.instructions, its voice rules
        included; the room's and the phone's agent paragraph and profile), else the shared
        persona; build_system_prompt falls back to the baked-in persona if that is
        unreadable, so the loop never hard-fails on a persona lookup. What the host text
        covers decides the overlay after it (persona.HOST_RULES / HOST_CONTEXT)."""
        covers = None
        if host is not None and host.instructions.strip():
            persona = host.instructions
            covers = HOST_RULES if host.voice_rules else HOST_CONTEXT
            logger.info(f"host instructions from OpenClaw ({len(persona)} chars, {covers}) "
                        "start the prompt")
        else:
            if host is not None:
                logger.info("the host sent no instructions — using the brain's own persona")
            persona = load_persona()
            logger.info(f"loaded the persona file ({len(persona)} chars)")
        prompt = build_system_prompt(persona, tools=session_tools, host=covers)
        return prompt + " " + mood_tag.PARAGRAPH if moods else prompt

    system_prompt = compose(host)
    # If a non-English voice/language was selected, tell the LLM to reply in it too
    # (the voice only changes pronunciation; the words still come from the LLM).
    lang_name = _TTS_LANG_NAMES.get(getattr(tts, "espeak_language", "en-us"))
    initial = _build_initial_messages(system_prompt, lang_name, context_notes=context_notes,
                                      tools=session_tools,
                                      recorded=recording.prompt_line if recording else None)
    context = LLMContext(initial, tools=build_tools_schema(tool_ctx))
    # The owner's own surface: the room or Talk, not a bridge relaying someone far away,
    # never a phone call. Only there is the box's trial credit told (#280).
    owner = front_end in ("talk", "room") and via is None
    # The conversation-start notice (StartNotice, #280), on the owner's surface only.
    # `owner` is front_end being one of the two literals above; the cast names it.
    start_notice = (StartNotice(voice_lang, phrases, settings_phrase,
                                ai_greeting=ai_disclosure.room_greeting(cast(str, front_end)))
                    if owner and llm is not None else None)
    if wake_gate is not None:
        wake_gate.context = context
        wake_gate.greeting = AgentSession._GREETING
        # With no model the room conversation is not this session's to keep or continue
        # (#277): turns nobody answered, restored into the next session that has a model,
        # would be answered there out of nowhere, its greeting skipped.
        wake_gate.remembers = llm is not None
    # The one that asks for the voice context again: the wake gate, or the room's hold.
    reopens = wake_gate if wake_gate is not None else room_hold
    if reopens is not None and host is None and agent_backend.HAS_AGENT:
        # A room session opened while the gateway could not answer (starting or
        # restarting: teaport-brain is not ordered after it) was built from the persona
        # file, and would keep it for the whole conversation. Its wake asks once more
        # (wake_gate.WakeGate.refresh, with a short timeout: the user is about to be
        # answered), as does a held room before its greeting (agent_ready.RoomHold),
        # and puts OpenClaw's text in place: the system message's content,
        # mutated in place -- the context holds that dict, so nothing shifts under the
        # corrector's positional window, and the conversation a wake restores carries
        # no system message (wake_gate.MicConversation) -- and the consult's schema.
        # Nothing else keeps a copy: every request reads the context's messages.
        async def refresh_host():
            fresh = await host_context.fetch("room", timeout=host_context.WAKE_TIMEOUT_S)
            if fresh is None or not fresh.instructions.strip():
                return
            initial[0]["content"] = compose(fresh)
            context.set_tools(build_tools_schema(dataclasses.replace(
                tool_ctx, host_schemas=host_tool_schemas(fresh.tools))))
            logger.info("woke with OpenClaw's voice context in place of the persona file")

        reopens.refresh = refresh_host
    if AGENT_FIRST:
        logger.info("AGENT-FIRST mode active: every turn delegates to the OpenClaw agent")
    if lang_name:
        logger.info(f"TTS language selected → instructing the LLM to reply in {lang_name}")
    # register_tools is deferred until after the PipelineWorker exists, with the owed
    # records the async openclaw_agent_consult path lands its outcomes in.

    # The stock TurnAnalyzerUserTurnStopStrategy, keeping its verdict across the late
    # turn start every barge-in has here -- see endpointing.py. Named because the
    # speculative reply hooks onto it below.
    stop_strategy = LateStartTurnStopStrategy(
        turn_analyzer=EagerSmartTurnAnalyzer(
            complete_threshold=turns.smartturn_complete_threshold,
            # The CEILING on an INCOMPLETE verdict, not the VAD's floor -- see
            # endpointing.py.
            params=SmartTurnParams(stop_secs=turns.smartturn_stop_secs),
        )
    )

    # The pauser below is built after the aggregator (it needs the transport's output);
    # the start strategy tells it when the caller's speech came back with no turn in it,
    # and when the STT has heard that speech out (barge_pause.py HEARD OUT).
    pause_link: dict = {}

    async def _final_without_turn(words=False):
        pauser = pause_link.get("pauser")
        if pauser is not None:
            await pauser.on_final_without_turn(words)

    async def _speech_heard(watch):
        pauser = pause_link.get("pauser")
        if pauser is not None:
            await pauser.on_speech_heard(watch)

    # Words nobody was heard saying, after a committed turn and before its reply plays,
    # are that turn's: into its message, not a turn that cuts the reply at 0% (#22,
    # barge_pause.py WORDS NOBODY SPOKE). Whether anyone was heard is the VAD's start,
    # and where the reply hold is, its onset test too: the hold holds the reply for
    # onset-only words and merges the turn they start (THE ONSET). Without it (Talk and
    # the room as shipped) such words are a tail as well -- the owner's call, 2026-11-06.
    start_strategy = barge_pause.PauseAwareMinWordsStrategy(
        min_words=turns.interrupt_min_words, on_final_without_turn=_final_without_turn,
        on_speech_heard=_speech_heard,
        on_tail_words=lambda words: append_to_last_turn(context, words),
        onset_is_speech=reply_hold_enabled)
    start_strategy.taken_words = taken_words
    vad_analyzer.onset_listeners.append(start_strategy.on_onset)

    context_aggregator = LLMContextAggregatorPair(
        context,
        user_params=user_aggregator_params(
            vad_analyzer=vad_analyzer,
            user_turn_strategies=UserTurnStrategies(
                # Gate interruptions on a min word count so short STT garble can't
                # cut the bot mid-reply (self-relaxes to 1 word when the bot is
                # silent, so normal turns are unaffected). Replaces the default
                # [VAD, Transcription] start — VAD-start would interrupt on any
                # sound, defeating the guard.
                #
                # PauseAware: the same rule, plus an utterance of stop words at any
                # length, paused or not (#216), and the paused-reply rules of the
                # barge-in pauser below (barge_pause.py).
                start=[start_strategy],
                # The closer FIRST: it ends the turn before the brain's strategy could
                # speculate on the turn's earlier words; that one still sees the frame.
                stop=[s for s in (taken_closer, stop_strategy) if s is not None],
            ),
        ),
    )
    # Barge-in is a user turn START, and pipecat will not start one while a turn is
    # already open — so a turn left open by a finalization refused mid-flight makes the
    # bot uninterruptible for as long as the user keeps talking, which is exactly as
    # long as someone being talked over does. See endpointing.py for the whole path.
    #
    # The private reach is the point rather than an accident: the controller is built
    # INSIDE the aggregator (no injection point), and there is nowhere else that owns
    # both the refusal and the frame that lifts it. It raises AttributeError here, at
    # session build, if a pipecat bump moves any of it.
    keep_barge_in_reachable(context_aggregator.user()._user_turn_controller)
    # And the turn a barge-in opens is not committed ahead of the reply it cut
    # (endpointing.CutReplyFence). Its head and tail go around the two aggregators below.
    cut_fence = CutReplyFence()
    cut_fence.hold_commits(context_aggregator.user())
    # A turn that cut a reply and says only "wait" (or "okay, stop", "hold on") is held
    # at its commit: nothing is asked, the box listens (barge_pause.py A BARE STOP).
    cut_fence.holds = start_strategy.hold_bare_stop
    # A barge-in's tool-call cancel can overtake the call's in-progress frame on its way
    # to the assistant aggregator, which then writes the call IN_PROGRESS for good (#185):
    # it drops that frame, in the order the aggregator itself handles them.
    drop_overtaken_tool_calls(context_aggregator.assistant())
    if taken_closer is not None:
        taken_closer.aggregator = context_aggregator.user()

    # The ledger reads the LLM stream at the TTS's sighting (the text the TTS is
    # actually handed, after the guard); naming the transport says the pipeline tags
    # its TTS frames. One instance, used three times below (pipeline, ledger, unusable handler) —
    # transport.output() caches, but naming it says so rather than relying on it.
    transport_output = transport.output()
    ledger = TranscriptLedger(tts=tts, output=transport_output)
    if recording is not None:
        recording.attach(ledger)
    # Holds a fresh reply while the caller is talking over its start, and has the
    # corrector fold the caller's next turn into the one it then drops (reply_hold.py).
    turn_merge = reply_hold.TurnMerge() if reply_hold_enabled else None
    reply_gate = reply_hold.ReplyHoldGate(merge=turn_merge) if reply_hold_enabled else None
    # One clock for when the bot's words play: the pausable transport's voice clock
    # (playout_pause.py, THE VOICE CLOCK). The TTS stamps every pts on it, the gate
    # measures its holds on it, and the ledger cuts on it (reading it off the transport).
    voice_clock = getattr(transport_output, "voice_clock", None)
    tts.voice_clock = voice_clock
    if reply_gate is not None:
        reply_gate.voice_clock = voice_clock
    if voice_clock is not None and "pause" in client_features \
            and hasattr(transport_output, "pause_notice"):
        # Told when a barge-in pause stops the voice and when it goes on
        # (talk_transport.TalkOutputTransport.pause_notice: the room bridge asks).
        transport_output.pause_notice = True
    heard_corrector = HeardContextCorrector(ledger, context, merge=turn_merge)
    if reply_gate is not None:
        # A commit that finds the gate still armed continues the turn whose reply it
        # holds (the refused finalize's second commit): the fence drops that reply
        # first, and the corrector merges the two (CutReplyFence.hold_commits).
        cut_fence.unplayed_reply = lambda: reply_gate.armed
    # Fires memory_search on the interim and injects the hit before the LLM (placed in
    # the pipeline below). Only with a gateway: without one every search returns None
    # after its full timeout, for nothing.
    memory_recall = (MemoryRecall(context) if agent_backend.HAS_AGENT and llm is not None
                     else None)
    speculator = None
    if speculate.ENABLED and llm is not None:
        # Ask the LLM on the settled interim (or a final) of a turn the stop strategy
        # has not concluded on; the service adopts the stream at the commit if the
        # context is still what was asked. The corrector's rewrite of a cut reply is
        # applied before the snapshot so it cannot be what changed in between, and the
        # snapshot waits for a cut reply still on its way (the fence). See speculate.py.
        # MemoryRecall's note, injected on the final, is put in the snapshot taken on the
        # interim before it.
        speculator = speculate.Speculator(
            llm=llm, aggregator=context_aggregator.user(),
            before_snapshot=heard_corrector.reconcile_for_snapshot,
            pending=memory_recall.pending_messages if memory_recall is not None else None,
            cut_fence=cut_fence)
        stop_strategy.speculator = speculator
        start_strategy.speculator = speculator    # a held bare stop's stands down
        llm.speculator = speculator
        # The engine's transcription report is asked for only when it will be used (here,
        # or by the barge-in judge's session below: whichever asks, it is asked).
        stt.transcription_progress = stt.transcription_progress or speculator.on_decode
        settle = f"{speculator.settle_secs * 1000:.0f} ms"
        logger.info("speculative reply ON (TEAPORT_SPECULATIVE_REPLY): the LLM is asked "
                    "once the words of a turn Smart Turn has not concluded on are complete "
                    + ("-- by the engine's report where it gives one, else after they stop "
                       f"changing for {settle}" if speculator.on_decode
                       else f"-- after they stop changing for {settle}"))
    # A sliced turn's final words, where they differ from those it was asked on
    # (stt.py TURN TEXT, turn_text.py): only where the setting asks for slices.
    turn_text = None
    if stt.slices_asked:
        turn_text = TurnTextCorrector(
            context_aggregator.user(),
            speculator=speculator, taken_words=taken_words)
        if speculator is not None and taken_words is not None:
            # Words that went elsewhere are no turn's: a speculation asked on them -- on
            # the stop's preview, maybe with no turn open (stt.py THE PEEK) -- stands down.
            async def _stand_down(why):
                await speculator.cancel(f"the words were {why}")
            taken_words.listeners.append(_stand_down)
        logger.info("turn text: SLICED from the engine's continuous transcript "
                    "(TEAPORT_STT_TURN_TEXT=slice), where the engine offers it")
    # Pauses playout the moment the caller starts talking over the bot, and resumes it
    # if no words follow (barge_pause.py). Wherever the transport can pause without
    # losing audio (playout_pause.PausablePlayout): the SIP transport, and /talk's when
    # TEAPORT_BARGE_PAUSE_TALK (the room mic: TEAPORT_BARGE_PAUSE_ROOM) makes it pausable,
    # as both do by default. Both send at real time, a frame ahead at most, so the
    # unplayed reply is still here.
    barge_pauser = (barge_pause.BargeInPauser(transport_output)
                    if barge_pause.ENABLED
                    and getattr(transport_output, "supports_playout_pause", False)
                    else None)
    if barge_pauser is not None:
        pause_link["pauser"] = barge_pauser
        vad_analyzer.onset_listeners.append(barge_pauser.on_onset)
        # A sliced barge-in turn waiting on its final holds the pause, and is closed on the
        # words in hand at its cap, before it resumes (stt.py TURN TEXT).
        stt.barge_hold = lambda on: barge_pauser.hold_resume(on, who="the turn's final")
        barge_pauser.before_cap = stt.close_held
        # A quiet line resumes once the STT has heard the speech out, where its engine
        # reports how far it has transcribed (barge_pause.py HEARD OUT, #275).
        barge_pauser.watch_heard = stt.watch_heard
        logger.info("barge-in pause ON (TEAPORT_BARGE_PAUSE): playout pauses on caller "
                    "speech and resumes if no words follow")
    # Words over a reply go to a one-word judge before they start the turn (barge_pause.py,
    # #224), pausing it first if nothing has: the reply carries on over a backchannel.
    # Shown the line as the ledger has it at the pause, and the caller's words that asked
    # for it.
    barge_judge = None
    if barge_pauser is not None and barge_pause.JUDGE and llm is not None:
        # Where the words over a paused reply are judged, a late one must still find the
        # reply paused: the pause waits for the engine's report to pass the speech, so it
        # is asked for, whatever the speculative reply wants (audit A2: asked by the
        # speculation alone, a session with the judge and segment turn text resumed on
        # the window, and the late word cut the playing reply unjudged). Without the
        # judge the wait buys nothing -- the word cuts the reply paused or not -- and
        # only holds a cough longer: not asked for that.
        stt.transcription_progress = True
        async def _judge_barge(said):
            # The reply -- or the line said while a tool runs, which the turn these words
            # would start cancels: an "Okay." over "Looking up X." is judged as over any.
            line = ledger.playing_line()
            if line is None:
                # No text to judge them against: they go on as they came, and start the
                # turn. A line cut for nothing costs less than a question dropped unread.
                logger.info("BARGE-JUDGE: the line under these words is not known")
                return None
            reply, heard = line
            messages = context.get_messages()
            return await llm.judge_barge(caller_asked(messages, len(messages)), reply,
                                         heard, said)

        def _tool_line():
            # The turn a word starts would cancel the tool, and no word is an answer to:
            #  - the model's own lead-in to its call ("Let me look that up.", which the
            #    persona asks it for). Not by calls_out: the call's in-progress frame is
            #    queued behind the line's audio, so no call is out yet while it plays;
            #  - the filler said when it gave none ("Looking up X."), its call still out.
            #    One with no call out is a notice.
            return ledger.lead_in_playing() or (
                followup_gate.calls_out and ledger.filler_playing())

        barge_judge = barge_pause.BargeInJudgeGate(
            start_strategy, _judge_barge,
            hold_resume=lambda on: barge_pauser.hold_resume(on, words=True),
            pause=barge_pauser.pause_for_words, tool_line=_tool_line)
        barge_pauser.on_words_capped = barge_judge.pause_capped
        barge_pauser.tool_line = _tool_line
        barge_judge.taken_words = taken_words
        logger.info("barge-in judge ON (TEAPORT_BARGE_JUDGE): words over a reply pause "
                    "it and are judged before they interrupt it")
    if reply_gate is not None:
        vad_analyzer.onset_listeners.append(reply_gate.on_onset)

        @context_aggregator.user().event_handler("on_user_turn_message_added")
        async def _arm_reply_gate(_aggregator, _message):
            # Every user-turn commit that carried words (push_aggregation fires this only
            # for a non-empty aggregation): the reply it asks for is checked before it
            # plays. Not on_user_turn_inference_triggered, which also fires for an empty
            # one and armed the gate for whatever spoke next.
            await reply_gate.arm()

    # The caller started speaking: open the model's connection now if it is not open, so
    # the request carrying their words does not wait on a lookup and a handshake after
    # they stop (services.warm_connection; nothing happens while it is open).
    if llm is not None:
        @context_aggregator.user().event_handler("on_user_turn_started")
        async def _warm_llm(_aggregator, _strategy):
            llm.warm_connection()

    activity = VoiceActivity()  # shared: user-interim stamps gate assistant partials (captions.py)
    turn_marks: dict = {}  # shared by the three TurnTimer taps (per-session, see TurnTimer)
    # Opt-in live endpointing probe (TEAPORT_ENDPOINT_DEBUG=1): two taps sharing
    # one dict emit real-time bubbles for the VAD-stop → turn-commit → first-audio
    # cascade; no-ops when disabled.
    ep_marks: dict = {}
    ep_in = endpoint_debug.EndpointDebug(ep_marks, "in") if endpoint_debug.ENABLED else None
    ep_out = endpoint_debug.EndpointDebug(ep_marks, "out") if endpoint_debug.ENABLED else None
    # The door for what the brain says or adds on its own (owed.py's runs, ClientNotes),
    # and the hold for the answer after a tool.
    followup_gate = FollowupGate()
    # Every commit of the caller's words tells the gate, which stops waiting for the words
    # of speech that had stopped by then (the answer after a tool, followup_gate.py).
    cut_fence.on_words_committed = followup_gate.words_committed
    cut_fence.close_owed = stop_strategy.close_owed
    # What the caller is still owed of the async consults and of the sync answer tools'
    # cut tellings (owed.py, #203/#204): the LLM renders its note into every request, the
    # ledger settles each reply into it -- judged by the session's own model for the gist
    # (llm.judge_gist, asked as the reply's stream ends) and, cut, for the rest
    # (llm.judge_cut; a failure's, llm.judge_failure_cut) and for whether the caller
    # still wants it (llm.judge_decline, #231) --, the gate is the door its runs go through, and a room's sleep keeps it
    # with the conversation. With no model nothing is ever owed (no tool runs), and it
    # has no judges: a room's restored records still travel on with the conversation.
    owed = Owed(context, gate=followup_gate, answer_tools=ANSWER_TOOLS,
                judge=llm.judge_cut if llm is not None else None,
                failure_judge=llm.judge_failure_cut if llm is not None else None,
                gist=llm.judge_gist if llm is not None else None,
                decline=llm.judge_decline if llm is not None else None,
                settings=any(t.name == "open_settings" for t in session_tools)
                and settings_access.usable([settings_phrase]))
    if llm is not None:
        llm.owed = owed
    # A held bare stop. A wait: no re-offer at the lull and no landing run until the
    # caller's next turn. A stop: not the telling it cut (barge_pause.py;
    # owed.Owed.caller_held).
    start_strategy.on_held = owed.caller_held
    if prompt is not None:
        # "No, wait." to "Should I step away?" is the answer, for answer_phone_call.
        start_strategy.never_holds = lambda: prompt.pending
    ledger.on_reply_text = owed.reply_text
    ledger.on_reply_end = owed.settle
    # The room said goodbye but did not sleep (#221): a reply that is only a goodbye,
    # heard out, in a turn that did not call end_conversation, sends the room back to
    # sleep the tool's own way (goodbye.py), once the book has settled it. Only where that
    # tool is offered -- the room's bridge with wake words (client:sleep) -- and so never
    # on a phone call.
    goodbye_sleep = None
    if (front_end == "room" and llm is not None
            and any(t.name == goodbye.TOOL for t in session_tools)):
        goodbye_sleep = goodbye.GoodbyeSleep(context=context, owed=owed, gate=followup_gate,
                                             lang_fn=voice_lang, llm=llm)

        def _reply_end(reply, heard, **kw):
            owed.settle(reply, heard, **kw)
            goodbye_sleep.reply_end(reply, heard, **kw)
        ledger.on_reply_end = _reply_end
    if wake_gate is not None:
        wake_gate.owed = owed
    if sleep_phrase is not None:
        # A goodbye of the caller's own stands down while an answer is owed (goodbye.py).
        sleep_phrase.gate, sleep_phrase.owed = followup_gate, owed
    if goodbye_sleep is not None and phrases is not None:
        # A greeting back to the caller's first-words hello is no goodbye (goodbye.py).
        goodbye_sleep.first_words = phrases.first_words
    if phrases is not None and guard is not None:
        # What the speaker played: a goodbye heard back alone is no sleep (tail_echo).
        phrases.bot_words = guard.bot
    # Retires ClientNotes' reaction order at the completion that reads it. Must sit
    # directly below the LLM — see FollowupTrigger's placement note.
    followup_trigger = FollowupTrigger() if context_notes else None
    # Client context notes (teaport.talk.context; /talk only). Removals go through the
    # corrector so its positional window survives them.
    # With no model, notes go in as context only: a reaction would be a request for a
    # reply nobody asked for, and its answer the not-set-up line.
    client_notes = (ClientNotes(context, followup_gate, followup_trigger,
                                drop_messages=heard_corrector.drop_messages,
                                reactions=llm is not None,
                                on_cancel=owed.note_cancel)
                    if context_notes else None)
    if wifi is not None:
        # How a setup ended reaches the model the notes' way (wifi_voice._ended). No
        # notes (no /talk), no line: the tool needs a local /talk client anyway.
        wifi.notes = client_notes
    if pairing is not None:
        pairing.notes = client_notes  # how an offer ended (pair_device._watch)
    # A final said while a consult runs waits for the plugin to say whether OpenClaw's
    # spoken run control took it (run_control.py, #230); what it took leaves a notice.
    claims = (RunControlClaims(lambda: followup_gate.consults_running, notes=client_notes)
              if run_control else None)
    if claims is not None:
        claims.taken_words = taken_words
        # Its verdicts, for a consult whose start failed (tools._consult_and_land, #540).
        claims.verdicts = ControlWords()
    # Type through a long openclaw_agent_consult consult, heard while the line is quiet; the
    # room's face types along (its bridge announces "typing"). A phone call types with
    # SIP_THINKING_SOUND on and no half-duplex gate (#242), and in agent-first whatever
    # they say: there it is all that covers the wait (tools._fallback_line). A call's
    # features have no "typing", so its bed never types for the face; its typing echoes
    # on the line like speech (sip_server's half-duplex).
    bed = (ThinkingSound(consults_async=not AGENT_FIRST, keys="typing" in client_features,
                         gate=followup_gate)
           if thinking_sound.enabled_for(front_end, AGENT_FIRST, half_duplex) else None)
    # Says something when a completion fails, in the voice's language (read live, as
    # WifiSetupVoice reads it). With no model it is always there: it answers every
    # request for a reply in the LLM's place (llm_error_speaker.py, NO MODEL AT ALL) --
    # the room with how to get online where spoken Wi-Fi setup is on -- and ends the
    # session (`end`, set below) once it finds a model could be made: through the
    # client's restart where it has one (the room's bridge then opens the next session
    # awake), else as any session ends. (A phone call never gets this far: sip_server
    # says its line and hangs up.)
    error_speaker = (LLMErrorSpeaker(lang_fn=lambda: getattr(tts, "espeak_language", "en-us"),
                                     no_model=llm is None, wifi=wifi, phrases=phrases,
                                     settings=settings_access.usable([settings_phrase]), owner=owner,
                                     why=model_missing, gate=followup_gate,
                                     model_back=lambda: model_missing() is None,
                                     restarts="restart" in client_features,
                                     greetings=(AgentSession._GREETING,
                                                AgentSession._RESUME_GREETING),
                                     # The room's start greeting, no wake words: it may
                                     # play to an empty room (llm_error_speaker.py).
                                     greeting_unheard=front_end == "room" and wake_gate is None)
                     if llm_error_speaker.ENABLED or llm is None else None)

    input_mute = InputMute()
    if front_end == "sip":
        # A phone call is unheard until its AI disclosure has played (ai_disclosure.py):
        # a caller's "hello?" before greet() mutes it for the notice could otherwise
        # start a reply ahead of the disclosure. greet() listens again once the notice
        # has played to its end (_say_notice); a call that never gets there ends.
        input_mute.muted = True
    pipeline = Pipeline([p for p in [
        transport.input(),
        # Front-end input-side processors (SIP's HalfDuplexInputGate); none for OpenClaw.
        *(input_processors or []),
        input_mute,
        ep_in,  # tap (debug): VAD-stop / turn-commit bubbles
        stt,
        InputMute(follow=input_mute, kinds=(TranscriptionFrame, InterimTranscriptionFrame)),
        # This tap owns the silent-turn watchdog (see TurnTimer): it is the first to
        # see the turn begin, and only one of the three may arm it.
        TurnTimer(turn_marks, watchdog=True,  # tap: user-stopped + stt-final
                  deliberately_silent=start_strategy.deliberately_silent),
        UserTranscriptEmitter(activity),
        # DIRECTLY below the emitter: the final has gone to the relay, whose run control
        # reads it, and the turn has not ended on it yet (run_control.py). None off Talk.
        claims,
        # Below the caption emitter (the user still sees their words), above everything
        # that feeds the LLM: the fixed phrases ("open my settings"), and while Wi-Fi
        # setup runs, every word -- the user's words are theirs, not the model's
        # (wifi_voice.py).
        phrases,
        # fire memory_search on interim, inject before the LLM (built above, for the
        # speculator; None without a gateway).
        memory_recall,
        # DIRECTLY above the aggregator: it holds the STT's frames for the turn
        # strategies while the judge decides (barge_pause.py); None without it.
        barge_judge,
        context_aggregator.user(),
        # DIRECTLY below the aggregator: it is called inside the aggregator's own push of
        # an interruption, so the frame is on record before the commit can look for it.
        cut_fence.head,
        # Below the aggregator, whose words and context it corrects, and above the sink
        # that drops the STT's bookkeeping, the corrections among it; None on segments.
        turn_text,
        # The STT's wordless segment closes are for the stop strategy, which the
        # aggregator has just handed them to; the stock aggregator forwards every
        # other data frame, so they are dropped here rather than ride to the transport.
        SegmentDoneSink(),
        heard_corrector,
        # Notes join the context here, just before the turn being answered or at a
        # quiet moment -- never mid-turn. Below the corrector: see ClientNotes.
        client_notes,
        # The commit, as the gate learns of it: holds the window shut until this
        # completion starts. Below everything that edits the context on the way.
        TurnCommitMark(followup_gate),
        # A failed completion must be HEARD, not just logged (see the module). ABOVE the
        # LLM on purpose: ErrorFrames travel UPSTREAM, so below the LLM this never saw a
        # single LLM error and only ever caught the TTS's, which it then blamed on the
        # model.
        # With no model it is also what answers in the LLM's place (built above).
        error_speaker,
        llm,
        # Retires ClientNotes' reaction order the moment the model starts answering from
        # it. HERE and nowhere else: LLMTextFrame is consumed by the TTS
        # (push_text_frames=False), so no position below it ever sees one — and
        # LLMFullResponseStartFrame is pushed BEFORE the context is serialized, so it
        # cannot be the signal. See FollowupTrigger.
        followup_trigger,
        # tap: llm-start + llm-first-token. Must sit ABOVE the guard: downstream of it
        # this would time the first token that SURVIVES the guard, and a completion the
        # guard trips on immediately would set no llm_first_token mark at all — which
        # turn_timing drops silently from the TURN-TIMING line, making a swallowed turn
        # look like a missing log field.
        TurnTimer(turn_marks),
        # tap (debug): log the raw completion verbatim when it degenerates into
        # ellipsis/markdown runs. Must sit HERE — upstream of the guard and the TTS
        # aggregator, where the model's own bytes are still visible.
        RawLLMCapture() if raw_llm_capture.ENABLED else None,
        # fold no-break/zero-width unicode out of the deltas and cut a runaway
        # ellipsis collapse — the TTS and the committed context both read what
        # this forwards, so it cleans speech and history in one place.
        # the reply's leading [mood: x] tag, off before the guard or the TTS see it
        MoodTag(lang_fn=voice_lang) if moods else None,
        LLMTextGuard(lang_fn=voice_lang) if llm_text_guard.ENABLED else None,
        # DIRECTLY above the TTS, below what edits the text: a reply that ends with
        # nothing to say ends the wait in which words nobody spoke join its turn
        # (barge_pause.py, THE WAIT). Its End, held by the TTS, is seen only here.
        barge_pause.UnspokenReplyTap(start_strategy.reply_unspoken),
        tts,
        # DIRECTLY below the TTS: the first processor to handle the TTS's frames is
        # where the ledger charts them, and a held reply must not be charted until it
        # plays. Everything below it (the taps, the bed, the transport) sees the reply
        # only once it is going to the caller.
        reply_gate,
        ep_out,  # tap (debug): first-audio bubble
        TurnTimer(turn_marks),  # tap: tts-first-audio (logs the turn line)
        bed,  # the thinking sound's typing (above), pushed as plain audio to the transport
        # Directly above the transport: it reads the transport's upstream
        # Bot{Started,Stopped}SpeakingFrames and pauses the transport itself.
        barge_pauser,
        transport_output,
        # Directly below the transport: each word's text frame passes here as it plays.
        guard.tap(voice_clock) if guard is not None else None,
        # The owner's call recording (call_recording.py): below the transport, where
        # the bot's audio passes as it plays and the caller's on its way down.
        *(recording.processors if recording is not None else []),
        followup_gate,  # track user/bot/LLM activity → the door for the brain's own runs (owed.py)
        CaptionTap(activity, every_final=caption_every_final),  # AFTER the transport: playout-paced partials + per-utterance finals
        MemoryReclaim(followup_gate),  # glibc arena pages back to the OS at a quiet moment (CUDA at session end)
        context_aggregator.assistant(),
        # Last: an interruption that gets here has had its cut reply committed above.
        cut_fence.tail,
    ] if p is not None])

    # The idle timeout counts speech -- the bot's, and the user's as the local VAD hears
    # it -- and a held conversation's keep-alive. Not pipecat's default since 1.9, which
    # adds transcripts and turn starts for pipelines that take their turns from a
    # provider instead of a local VAD: here the engine decodes noise the VAD rejects
    # into interims (its auto-segment fires hundreds of times a day on the box), and
    # those would keep a session that nobody speaks in from idling out of the engine's
    # one STT slot. (Speech the VAD hears -- a TV's included -- counts as before.)
    task_kwargs: _PipelineWorkerKwargs = {"observers": [ledger],
                                          "idle_timeout_frames": (BotSpeakingFrame,
                                                                  UserSpeakingFrame,
                                                                  HoldKeepAliveFrame)}
    if endpoint_debug.ENABLED:
        # What the STT's trailing-silence hint leaves on the table, per VAD stop.
        task_kwargs["observers"].append(endpoint_debug.VadStopSkew(stt))
    if cancel_on_idle_timeout is not None:
        task_kwargs["cancel_on_idle_timeout"] = cancel_on_idle_timeout
    task = PipelineWorker(
        pipeline,
        # barge-in is governed by the turn-start strategy's enable_interruptions (default
        # True on MinWordsUserTurnStartStrategy); pipecat 1.0 removed the
        # PipelineParams.allow_interruptions global switch.
        #
        # CONTINUE is 1.8.1's default; it is passed EXPLICITLY because it is a decision
        # now, not an omission. The policy is pipeline-wide, and END would also end the
        # session on a permanent LLM error — and pipecat calls 400/401/403/404/422
        # permanent (utils/errors.py), so a context that outgrew the window would hang
        # the caller up. LLMErrorSpeaker exists precisely because that case must be
        # SPOKEN and survived; it cost three debugging sessions to get there and is not
        # given up to a framework default.
        #
        # What END would have bought is applied per service instead, to the three a
        # session cannot do without: see _end_session_when_unusable below, wired to the
        # STT, the TTS and the output transport just after this task is built. Between
        # them, that and max_consecutive_zero_audio_contexts=0 in engine_tts.py cover
        # every door 1.8.0 opened — the transient failures stay self-healing, and the
        # permanent ones end the session instead of running it deaf or mute.
        processor_unusable_policy=ProcessorUnusablePolicy.CONTINUE,
        # 1.8.0 also bounded the two phases 1.7.0 left unbounded — and an overrun is not
        # a warning, the pipeline is torn down. Both defaults are 20 s, which is under
        # this brain's own worst case: TeaportSTTService.start() connects to the engine
        # INSIDE the StartFrame, deliberately (stt.py returns rather than raises on a
        # failed connect, so the pipeline starts and the brain can SPEAK "I can't hear
        # you" instead of silently talking) — and at the default a slow engine turns
        # that design into a dead session with no warning spoken and one logger.error.
        # So the budget is the STT's own connect budget plus room for the StartFrame's
        # trip through the rest of the pipeline, and the same figure covers a cold
        # first-call setup on the Jetson.
        start_timeout_secs=_PIPELINE_PHASE_TIMEOUT_S,
        setup_timeout_secs=_PIPELINE_PHASE_TIMEOUT_S,
        **task_kwargs,
    )

    # The three whose loss IS the loss of the session (see the policy note above). The
    # LLM is deliberately absent: its failures are spoken and survived by LLMErrorSpeaker.
    _end_session_when_unusable(stt, "hear the user", task)
    _end_session_when_unusable(tts, "speak", task)
    _end_session_when_unusable(transport_output, "reach the user", task)
    if client_notes is not None:
        client_notes.task = task  # a reaction is an LLMRunFrame queued on it
    if error_speaker is not None:
        # After "I'm ready now" (no model, #277) or the trial credit running out (#280)
        # the session ends (drained, so the line plays), and the front-end's next one is
        # built anew: with the model, or without it.
        error_speaker.end = task.stop_when_done

    @task.event_handler("on_setup_timeout")
    async def _on_setup_timeout(_task):
        logger.error(f"pipeline setup did not finish within {_PIPELINE_PHASE_TIMEOUT_S}s "
                     "— pipecat is tearing it down; this session never starts")

    @task.event_handler("on_pipeline_timeout")
    async def _on_pipeline_timeout(_task, frame):
        logger.error(f"{frame} did not reach the end of the pipeline within "
                     f"{_PIPELINE_PHASE_TIMEOUT_S}s — pipecat is tearing the pipeline "
                     "down. A processor is blocked in start(); the STT engine connect "
                     "is the long pole (see stt.CONNECT_BUDGET_S)")

    # Now that the task exists, wire the tools — openclaw_agent_consult goes ASYNC: it hands
    # the consult to a background waiter, and when it lands its outcome is a record
    # owed to the caller until they hear it (owed.py): rendered into every request as a
    # note, told by one run as it lands, and re-offered once at a long lull.
    # Agent-first runs consults SYNCHRONOUSLY on the turn (nothing owed);
    # the ThinkingSound bed covers the wait and TURN-TIMING measures to the answer.
    # No model, no tools: nothing would call them.
    if llm is not None:
        register_tools(llm, lang=getattr(tts, "espeak_language", "en-us"), tts=tts,
                       owed=None if AGENT_FIRST else owed,
                       # Lets the consult narrator fit its progress lines into a gap
                       # rather than talking over the user (see _consult_progress).
                       gate=followup_gate,
                       client_features=tool_ctx.client_features,
                       wifi_voice=wifi,
                       call_prompt=prompt,
                       run_control=tool_ctx.run_control,
                       control_words=claims.verdicts if claims is not None else None,
                       notes=client_notes,
                       # OpenClaw's Talk relay stores every final in the session a
                       # consult starts from (captions.py, caption_ahead).
                       captions_ahead=front_end == "talk",
                       front_end=front_end, via=via, pairing=pairing,
                       # "open my settings"'s own opening (settings_access.SettingsPhrase.open),
                       # spoken by the session's PhraseVoice: the tool and the phrase are one.
                       open_settings=(functools.partial(settings_phrase.open, phrases)
                                      if settings_phrase is not None and phrases is not None
                                      else None))

    if pairing is not None:
        @task.event_handler("on_pipeline_finished")
        async def _close_pairing(_task, _frame):
            # Ended or disconnected: this session stops listening. The code stays up to its
            # usual end (pair_device.py: the phone that asked over Talk scans it next).
            pairing.close()

    session = AgentSession(
        task=task,
        context=context,
        stt=stt,
        tts=tts,
        llm=llm,
        ledger=ledger,
        followup_gate=followup_gate,
        client_notes=client_notes,
        input_mute=input_mute,
    )
    session.barge_pauser = barge_pauser
    session.turns = turns  # the turn-taking knobs it was built with (per front-end)
    session.wifi = wifi    # spoken Wi-Fi setup, or None (first_boot.run starts it unasked)
    session.phrases = phrases  # the fixed phrases (Wi-Fi setup's, or the settings phrase's)
    if phrases is not None:
        # A phrase's answer heard over a reply stops the reply first (#389).
        phrases.say_in_place = session.say_in_place
    session.start_notice = start_notice  # the conversation-start notice, or None
    if wake_gate is not None and start_notice is not None:
        wake_gate.notice_due = lambda: start_notice.line() is not None
        wake_gate.start_with_notice = session.start_with_notice
    if wake_gate is not None:
        wake_gate.may_greet = session.may_greet   # a first-boot setup outranks it (#559)
    session.wake_gate = wake_gate
    session.heard = heard_corrector   # what changes the context's lines in place (follow_box_voice)
    # The build's own reply-language line, by identity (never the persona, initial[0]).
    session.reply_line = (next((m for m in initial[1:] if m.get("content")
                                == reply_language_line(lang_name)), None) if lang_name else None)
    if wifi is not None:
        # The session that runs a setup speaks its voice once it connects, followed or
        # not (wifi_voice.WifiSetupVoice._take_voice).
        wifi.follow = session.follow_box_voice
    # A session on the box's own voice (none named: TTS_VOICE) follows it when setup or
    # Settings sets a new one (box_voice.follow, #558): the room's above all, which stays
    # open asleep for hours. Not a phone call: its caller keeps the voice they answered.
    if voice is None and language is None and front_end in ("room", "talk"):
        box_voice.follow(session)
    session.room_hold = room_hold
    session.owed = owed    # what the caller is still owed (owed.py)
    session.goodbye_sleep = goodbye_sleep  # the room's goodbye backstop (goodbye.py), or None
    session.sleep_phrase = sleep_phrase    # the room's "go to sleep" (goodbye.py), or None
    session.thinking_sound = bed   # (its typing echoes like speech: sip_server's half-duplex)
    if prompt is not None:
        prompt.session = session
        session.call_prompt = prompt
    session.vad_analyzer = vad_analyzer
    session.recording = recording   # the owner's recording of this call, or None
    return session
