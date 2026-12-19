#
# teaport — local audio bridge (USB mic array + speaker -> the brain's /talk)
#
# Talks to the agent through a sound card on the box itself, with no browser, phone or
# OpenClaw client in between. Built for the Seeed ReSpeaker XVF3800 (USB mic array with
# a 3.5 mm speaker jack and hardware echo cancellation), but any ALSA card that does
# 16 kHz stereo S16_LE both ways works.
#
#   mic --arecord--> THIS --binary PCM16 24k mono--> ws://127.0.0.1:7861/talk (brain)
#   speaker <--aplay-- THIS <--binary PCM16 24k mono-- brain (TTS)
#
# It is a /talk client exactly like the OpenClaw plugin and the Discord bridge (the wire
# format is gateway_serializer.py's), so the brain is unchanged. The brain's session
# arbiter (session_arbiter.py) gives the engine to one conversation at a time: a dial
# while another conversation is live is refused (BUSY_CLOSE_CODE; the room hears the busy
# line if it asked to talk), and only the bridge's own reconnect (?client=local-audio)
# replaces its session. Still, the bridge never dials on a timer:
#   * The card comes first. aplay and arecord are opened, and capture must deliver
#     data, BEFORE /talk is dialled: a dead or unplugged card evicts nobody. A card that
#     fails is retried with a backoff (RETRY_SECS doubling to RETRY_MAX_SECS) — but a
#     card that was unplugged is retried the moment it is plugged back in (CARD_POLL_SECS,
#     CARD_ABSENT_MIN_SECS: a card that only blinks off and on keeps its backoff).
#   * The first session after start dials at once (and so is greeted). After any session
#     ends — the brain hung up, its idle timeout, the STT-busy line — the card stays open
#     and the bridge waits for a VOICE in the room (LOCAL_AUDIO_WAKE_DB) before it dials
#     again. The last PREROLL_SECS of mic audio go out first on the new connection, so
#     the words that woke it reach the STT.
#   * With wake words (LOCAL_AUDIO_WAKE_WORDS) the room is heard, but only for them. The
#     bridge holds a /talk session ASLEEP (?wake=): the brain's own STT transcribes the
#     room, in any language the engine hears, and its wake gate (wake_gate.py) drops
#     every word until a final holds a wake phrase -- inside the STT service, so nothing
#     of it reaches the LLM, the agent, a caption or a log. A wake word wakes that
#     session; what was said after it ("hey teaport, what's the weather") is the first
#     turn. Awake, the conversation needs no wake word until nobody (user or bot) has
#     spoken for LOCAL_AUDIO_KEEPALIVE_SECS, or the user sends the box to sleep
#     (end_conversation):
#     then the session ENDS and a new asleep one opens. The conversation itself goes on:
#     a wake within LOCAL_AUDIO_CONVERSATION_SECS continues it, ungreeted (the brain
#     keeps its messages). Nothing here falls back to listening without the wake words:
#     a brain or STT that cannot be reached leaves the bridge deaf, retrying. A phone
#     call takes the engine from an asleep session (the brain's session arbiter): the
#     bridge stays off until the brain reports no call. The OLED face sleeps only while
#     nothing is live anywhere (the brain's /talk/status "live"): while another session
#     or a call has the box it stays awake, idle, and it sleeps once our asleep session
#     is up again.
#   * Unless another client has the box: a Talk session took it from an asleep mic
#     (TAKEN_CLOSE_CODE), or the brain refused our dial because another conversation is
#     live (BUSY_CLOSE_CODE). Then the box is theirs. The bridge does not listen for a
#     voice — the dashboard user talking to their own session is a voice in the room too —
#     until the brain has reported no live session (/talk/status) for
#     LOCAL_AUDIO_BACKOFF_SECS. An unused session ends on the brain's idle timeout (~5 min),
#     so this is bounded. A bridge that starts (a crash, a unit restart) while another
#     client's session is live backs off the same way instead of dialling (taken_at_start).
#     A dial refused for a phone call (YIELD_CLOSE_CODE), or a conversation a call ended
#     (CALL_CLOSE_CODE), waits the call out instead -- from the moment the call asks for
#     the engine (the brain's /talk/status says "call" from then), so the bridge never
#     dials back in between the room letting go and the call being granted.
#   * A call during an awake conversation asks the room first (the brain's call_prompt.py)
#     and, if it is to be taken, puts the conversation ON HOLD rather than ending it: the
#     session stays connected, the brain says {"type": "hold", "on": true} and later
#     false, and the keep-alive does not count the wait as a lull.
#
# Two hardware facts shape it:
#   * The XVF3800 only streams capture while a playback stream is open on the same
#     card (arecord alone dies with "Input/output error" and tegra-xusb logs buffer
#     overruns). So playback never stops: when the brain is silent we feed the card
#     digital silence at the real-time rate, which also keeps the card's AEC clocked.
#   * It speaks 16 kHz / 2 channels only. Channel 0 is the beamformed, echo-cancelled
#     conversation mix; channel 1 is the ASR-tuned beam. LOCAL_AUDIO_CAPTURE_CHANNEL
#     picks one.
#
# Playback is paced LEAD_SECS ahead of what the card has PLAYED, read from the ALSA
# status of aplay's own substream (/proc/asound/<card>/pcm<dev>p/sub*/status) when the
# device is a plain hw: one; otherwise from the wall clock since the first write.
#
# The face tap: when an OLED avatar daemon (the display on Teaspoon AI
# appliances) is listening on LOCAL_AUDIO_FACE_SOCK, the bridge drives it
# from the same /talk events it already sees: the user's transcript (listening,
# thinking), the bot's captions (speaking, the reply text for its sentiment mood) and the
# speaker going quiet (idle). The mouth follows the AUDIO, not the words: each 20 ms
# chunk handed to the card carries its loudness, sent as {"mouth": 0..1} at the moment
# that chunk becomes audible, so the jaw moves on syllables. An avatar that says it draws
# phonemes (its features file: "phonemes": 1) also gets what is said: we announce
# ?features=phonemes (always: the avatar may start, or be upgraded, after we dial), the brain
# sends each word's phonemes as the engine timed them, just ahead of their audio
# ({"type": "phonemes"}, engine_tts.py), and each is sent as {"phoneme": "a"} when it
# becomes audible, beside the level's "hiss" (how much of the chunk is s, sh, f:
# hiss_level) for a mouth that shows its teeth on them -- to an avatar that draws them. Only audio a caption has
# vouched for counts as speech: the brain's thinking sound (typing during a long
# consult) is audio too, and it shows as "thinking", jaw shut. An avatar that types
# ("typing": 1) types along: we announce ?features=typing, the brain says when a
# consult starts and ends typing ({"type": "typing"}) and sends each key press ahead
# of its click ({"type": "keys"}, thinking_sound.py) -- pinned to the typing's audio,
# or, while the typing is not heard (the bot or the user is talking), to the moment it
# arrives -- and each goes to the avatar KEY_LEAD_SECS before its click as
# {"key": "e", "in_ms": ...}, between {"typing": true, ...} and {"typing": false, ...}.
# Each {"typing": true} names who types (LOCAL_AUDIO_FACE_TYPIST: "typist": "claws") to
# an avatar that lists that typist among its "typists".
# Datagrams are fire-and-forget: no daemon, no face, nothing else changes. A daemon that
# (re)starts writes its features file anew: within FACE_RESTART_CHECK_SECS it is sent
# the face's state again, and the typing, rather than showing its own until they change.
#
# arecord/aplay (alsa-utils) rather than a Python audio binding: no new dependency in
# the brain venv, and a dead card is a dead child process we can see and restart. No
# Pipecat import either: this process should stay small on the 8 GB box.
#
# Usage:  python -m teaport_brain.local_audio            (env below)
#
import asyncio
import fcntl
import glob
import json
import math
import os
import re
import signal
import socket
import struct
import sys
import termios
import threading
import time
import urllib.parse
import urllib.request
from collections import deque
from typing import cast

import numpy as np
import soxr
from loguru import logger

from teaport_brain import conversation_log
from teaport_brain.conversation_log import quoted
from teaport_brain import display, xvf_echo
from teaport_brain.tasks import cancel_and_wait
from teaport_brain.face_mood import LEAD_WORDS, LazyVader, lead_words
from teaport_brain.wake_words import parse_phrases as wake_phrases
from teaport_brain.settings import setting

DEVICE_RATE = 16000
DEVICE_CHANNELS = 2
RELAY_RATE = 24000
CHUNK_MS = 20
CHUNK_FRAMES = DEVICE_RATE * CHUNK_MS // 1000
CHUNK_BYTES = CHUNK_FRAMES * DEVICE_CHANNELS * 2
# How far ahead of the card's playback we let the queue run. Bounds how much speech
# is still buffered, and so still audible, after a barge-in "clear".
LEAD_SECS = 0.12

DEVICE = cast(str, setting("LOCAL_AUDIO_DEVICE"))  # a string row
CAPTURE_CHANNEL = cast(int, setting("LOCAL_AUDIO_CAPTURE_CHANNEL"))  # an int row
GATEWAY_TOKEN = cast(str, setting("GATEWAY_TOKEN"))  # a secret row (text)
URL = cast(str, setting("LOCAL_AUDIO_URL",
                         default=f"ws://127.0.0.1:{setting('BRAIN_PORT')}/talk"))
# A card that will not open, or a first dial the brain refuses, is retried this long
# after, doubling per consecutive failure up to the max; a good session resets it.
RETRY_SECS = 3.0
RETRY_MAX_SECS = 60.0
# While a card that is not plugged in waits out its backoff, look for it this often: it
# is retried as soon as it appears (a replug is noticed in seconds, not a minute).
# Looking costs nothing and dials nobody, so the backoff still protects other sessions.
CARD_POLL_SECS = 2.0
# ...but only a card gone this long counts as unplugged and plugged back in. One that
# drops off the bus and comes straight back (a brownout, a bad cable) is a flapping card:
# it keeps its backoff, or the bridge would retry it -- and, between failures, redial the
# brain -- every few seconds forever.
CARD_ABSENT_MIN_SECS = 5.0
# Capture must deliver its first byte within this, or the card counts as dead.
CAPTURE_START_SECS = 5.0
# A voice in the room, between sessions: chunks louder than WAKE_DB (dBFS RMS on the
# capture channel) for WAKE_SECS out of the last WAKE_WINDOW_SECS. The room measured
# ~-50 dBFS (rms 90-100) idle; speech at a few metres is well above -40.
WAKE_DB = cast(float, setting("LOCAL_AUDIO_WAKE_DB"))  # a float row
WAKE_SECS = 0.26
WAKE_WINDOW_SECS = 0.4
# Mic audio kept while waiting, sent first on the connection the voice opens.
PREROLL_SECS = 1.0
# Wake words: a comma-separated list of phrases, any language ("hey teaport, tea port").
# Any value at all means wake mode; the brain matches them (wake_words.py).
# Unset: the row's default ("wake up"); set empty: none (#559).
WAKE_WORDS = cast(str, setting("LOCAL_AUDIO_WAKE_WORDS"))  # a string row
# Awake, the session ends once nobody (user or bot) has spoken for KEEPALIVE_SECS. There
# is no cap on a conversation that goes on: one that slept five minutes after its wake
# word cut the user off mid-chat (2026-10-11). A TV the bot keeps answering is sent to
# sleep by saying so (end_conversation).
KEEPALIVE_SECS = cast(float, setting("LOCAL_AUDIO_KEEPALIVE_SECS"))  # a float row
KEEPALIVE_POLL_SECS = 0.25
# A wake this soon after the last mic conversation ended continues it (the brain keeps
# its messages) and is not greeted; later, a new conversation and a greeting.
CONVERSATION_SECS = cast(float, setting("LOCAL_AUDIO_CONVERSATION_SECS"))  # a float row
# A wake session that ends this soon after it opened (the brain refused it, or went
# away) is retried after a backoff, not at once.
SHORT_SESSION_SECS = 5.0
# A wake session sends no mic audio until the brain's hello says it gates the room
# ("wake": "asleep"|"awake"); one that has not said so within this is left.
HELLO_SECS = 15.0
# Taken by another Talk client: no voice wake until the brain has had no live /talk
# session for this long (Backoff), asked every BACKOFF_POLL_SECS. 0 or less: no back-off.
BACKOFF_SECS = cast(float, setting("LOCAL_AUDIO_BACKOFF_SECS"))  # a float row
BACKOFF_POLL_SECS = 5.0
# At process start a Talk session may still be our own previous process's (a crash, a
# unit restart): the brain lets it go within a second of its socket closing (the kernel
# closes it when the process dies). Only one still live after this long is another
# client's, which the first dial would evict.
START_SETTLE_SECS = 3.0
START_POLL_SECS = 0.5
# The brain's close codes (gateway_server.*_CLOSE_CODE; not imported: that pulls Pipecat
# into this process). TAKEN: our asleep session gave the box to a Talk session (or our own
# reconnect replaced it).
TAKEN_CLOSE_CODE = 4001
# ...an asleep session closed or refused for a phone call (YIELD), and a wake session
# whose STT could not connect (STT_CLOSE_CODE; the reason says why).
YIELD_CLOSE_CODE = 4002
STT_CLOSE_CODE = 4003
# ...a dial refused because another conversation is live (BUSY), and a conversation a
# phone call ended (CALL; not sent to the room: a call during an awake room conversation
# asks it and, on a yes, holds it rather than closing it -- see "hold" in run_session --
# or, with the answer_phone_call tool off, is refused; but it means "wait the call out"
# if it ever is).
BUSY_CLOSE_CODE = 4004
CALL_CLOSE_CODE = 4005
# Who we are to the brain's session arbiter (?client=): one bridge per box, so a restarted
# bridge replaces its own previous session rather than being refused by it.
CLIENT_ID = "local-audio"
# Not listening for a voice until our own playback has been silent this long (the
# card's AEC is good, not perfect: the tail of the STT-busy line must not redial).
ECHO_TAIL_SECS = 0.3
# Mic chunks queued for a slow socket before the oldest are dropped (5 s).
MIC_QUEUE_CHUNKS = 250
# How often the card's playback position is read back from ALSA.
STATUS_EVERY_SECS = 0.3
# The playback watchdog (Card._feed): a card that has not moved, or a feed that has not
# written, for STALL_SECS -- past STALL_GRACE_SECS after the card opened -- is a failed
# card, and the bridge reopens it. Pump pads with silence, so a healthy card always moves.
STALL_SECS = 2.0
STALL_GRACE_SECS = 3.0
# Lines of aplay/arecord stderr kept for the error message when one of them dies.
STDERR_TAIL_LINES = 20
# The avatar's socket; its path lives in display.py (the screens use it too).
FACE_SOCK = cast(str, setting("LOCAL_AUDIO_FACE_SOCK", default=display.SOCK))
# Assistant finals that are not speech, told apart from reply text only by these
# prefixes: TEAPORT_ENDPOINT_DEBUG's timing chips (endpoint_debug.py) and the tool-call
# bubbles (tools._wrap). Kept here rather than imported: importing either pulls Pipecat
# into this process.
DEBUG_CHIP_PREFIXES = ("🎙️ VAD:", "⏱️ turn committed", "🔊 first audio", "> 🔧", "> ⚠️")
# What this client can do, announced on /talk as ?features= (tools.py, THE TOOL
# CONTRACT): volume and restart are client tools it performs (set_volume,
# restart_session); local says someone is at the box itself, which Wi-Fi setup needs
# (the brain runs that one). Each is offered only where its TEAPORT_TOOL_* switch is on.
# phonemes asks for the words' timed phonemes with the audio, for the avatar's mouth
# (FaceTap passes them on only to an avatar that draws them). mood asks the brain to let
# the model tag a reply's mood (mood_tag.py), which FaceTap passes on to an avatar that
# takes moods. typing asks for the thinking sound's key presses (FaceTap passes them on
# to an avatar that types). pause asks to be told when a barge-in pause stops the voice
# and when it goes on ({"type": "pause", "on": ...}; Pause), so the silence of a pause
# is not taken for the reply's end.
FEATURES = ("volume", "restart", "local", "phonemes", "mood", "typing", "pause")
# ...and with wake words, end_conversation (back to sleep): with none there is no sleep.
WAKE_FEATURES = ("sleep",)
# set_volume: a percent kept across sessions and reboots. 100 is the card's own level
# (no boost: it would clip); below it, a gain on the samples over VOLUME_RANGE_DB, and
# 0 is silent. "louder"/"quieter" move it by VOLUME_STEP.
VOLUME_FILE = os.path.expanduser("~/.local/state/teaport/local-audio.json")
VOLUME_STEP = 10
VOLUME_RANGE_DB = 40.0
# restart_session: the model calls it, says one goodbye, and the session restarts once
# that has played (Restart). Wait this long for the goodbye before restarting without it.
RESTART_SPEECH_WAIT_SECS = 5.0
# The mic chip is read back this often while the card is open, and set again if it does
# not hold its tuning (xvf_echo): a write that did not take, a chip found late, or one
# reset under the open card without re-enumerating.
ECHO_CHECK_SECS = 15.0
# The speaker has been quiet this long after a reply: the face goes back to idle (or
# to thinking, while the thinking sound plays).
FACE_IDLE_SECS = 0.8
# Uncaptioned audio (the thinking sound) this long while the face is idle: thinking.
FACE_BED_SECS = 1.0
# The final caption is released AT the last word, ahead of that word's audio: audio
# arriving this soon after it is still the reply's tail, not the thinking sound.
VOICED_TAIL_SECS = 0.6
# Thinking or listening with no transcript and no audio for this long: idle. Timed
# from the last activity, not from entry: a consult thinks for ~40 s, typing all along.
FACE_STALE_SECS = 12.0
# Send each mouth level this much before its audio is heard, to cover the avatar's own
# delay (a 30 fps frame plus the I2C write of the panel).
FACE_ADVANCE_SECS = cast(int, setting("LOCAL_AUDIO_FACE_ADVANCE_MS")) / 1000
# Each key press goes to the avatar this long before its click is heard ("in_ms" says
# exactly when): the finger lifts for two 30 fps frames and strikes on the click's.
KEY_LEAD_SECS = 0.1
# While a consult types, the avatar is told so again this often; it lets the keyboard
# go after TYPING_TTL_SECS without word (a bridge that died mid-consult).
TYPING_RESEND_SECS = 4.0
TYPING_TTL_SECS = 10
# Who types ("hands" or "claws"), with each {"typing": true}, to an avatar that lists it
# among its "typists" (a keyboard already up keeps its own until the next one comes in).
FACE_TYPIST = cast(str, setting("LOCAL_AUDIO_FACE_TYPIST"))  # an enum row
# How often the avatar's features file is re-read for what it takes (FaceTap.takes:
# phonemes, moods, typing, typists).
FEATURES_RECHECK_SECS = 5.0
# How often the avatar is looked at for a restart (display.started): a new daemon shows
# its own first face until it is told ours again.
FACE_RESTART_CHECK_SECS = 1.0
# A model mood is shown when its reply's first words are heard, and re-sent this often
# while that reply speaks: the avatar relaxes a mood to neutral 4 s after the last one.
MOOD_RESEND_SECS = 2.0
# A mood the model set waits this long for its reply to be heard (a reply cut off or
# answered by a tool never is), so it cannot colour a later one.
MOOD_PENDING_SECS = 20.0
# Chunk loudness -> mouth opening: closed at or below the floor, fully open SPAN dB above.
MOUTH_FLOOR_DB = -45.0
MOUTH_SPAN_DB = 25.0
MOUTH_STEP = 0.05  # smaller changes are not worth a datagram...
# ...but an open mouth is re-sent this often, so the avatar's 0.5 s "levels have
# stopped" timeout never lapses on a steady (or clamped-at-1.0) vowel.
MOUTH_KEEPALIVE_SECS = 0.2
# hiss_level: the difference/signal energy ratio counts as no hiss up to HISS_FROM (voiced
# sound, up to ~1.5 kHz) and as all hiss HISS_SPAN above it (~3.9 kHz); chunks under
# HISS_FLOOR_RMS (int16 units, ~-50 dBFS) are not judged.
HISS_FROM = 0.08
HISS_SPAN = 0.4
HISS_FLOOR_RMS = 100.0
HISS_STEP = 0.1   # smaller hiss changes ride the next level datagram instead


def level_db(pcm: np.ndarray) -> float:
    """RMS level of int16 samples in dBFS (-180 for digital silence)."""
    if not pcm.size or not pcm.any():
        return -180.0
    x = pcm.astype(np.float32)
    return float(20 * np.log10(np.sqrt(np.mean(x * x)) / 32768 + 1e-9))


def mouth_opening(db: float) -> float:
    """A chunk's level (dBFS) as a mouth opening, 0 (closed) to 1."""
    return float(min(1.0, max(0.0, (db - MOUTH_FLOOR_DB) / MOUTH_SPAN_DB)))


def hiss_level(chunk: bytes) -> float:
    """How much of one chunk of device PCM is hiss (s, sh, f, t), 0 to 1.

    The energy of its first difference against the energy of the chunk: a difference is
    a high-pass rising 6 dB an octave, so the ratio is sin^2(pi f / rate) for a tone of
    f Hz -- 0.03 at 900 Hz, where a vowel's energy is, 0.5 at 4 kHz and 0.85 at 6 kHz,
    where a fricative's is. Two dot products over the chunk, no FFT: numpy runs them on
    the Orin's NEON units. One channel (the playback is the mono voice, duplicated)."""
    x = np.frombuffer(chunk, dtype="<i2")[::DEVICE_CHANNELS].astype(np.float32)
    if x.size < 2:
        return 0.0
    energy = float(np.dot(x, x))
    if energy < x.size * HISS_FLOOR_RMS ** 2:      # silence, or too quiet to tell
        return 0.0
    d = np.diff(x)
    ratio = float(np.dot(d, d)) / (4.0 * energy)   # 0 (DC) .. 1 (Nyquist)
    return float(min(1.0, max(0.0, (ratio - HISS_FROM) / HISS_SPAN)))


class FaceTap:
    """Conversation events -> the OLED avatar's datagram protocol.

    {"state": idle|listening|thinking|speaking}, {"mouth": 0..1} (jaw opening, from
    the played audio), {"text": t} (VADER mood), {"mood": m} (the model's own). States are sent only on change
    (and again to an avatar that restarted), mouth levels when they move (and every MOUTH_KEEPALIVE_SECS while open), and only while
    speaking: leaving "speaking" shuts the mouth. {"typing": ...} and {"key": ...} while
    a consult types, to an avatar that types.
    """

    def __init__(self, path: str | None = None, send=None, clock=time.monotonic,
                 features=None, started=None, typist: str | None = None):
        self._path = path or FACE_SOCK
        self._typist = typist or FACE_TYPIST
        self._features = features or (lambda: display.features(self._path))
        self._started = started or (lambda: display.started(self._path))
        self._daemon = self._started()    # the avatar's start we last saw (and when)
        self._daemon_t = clock()
        self._sock = None
        self._send = send or self._sendto
        self._clock = clock
        self._state = None
        self._caption = ""
        self._mouth = 0.0
        self._mouth_t = 0.0
        self._hiss = 0.0
        # Where the face's mood comes from (TEAPORT_FACE_MOOD, said in the brain's hello):
        # "tag" the model's, and the reply's words (VADER) when it gave none; "text" the
        # words only; "off" neither.
        self._mood_source = "tag"
        self._vader = LazyVader()
        self._warmed = False
        self._utt = None         # the utterance the last caption belonged to
        # (mood, the first words of its reply, when) the model set, not yet heard; and the
        # utterance still being matched to one (until it has LEAD_WORDS of them)
        self._moods = deque(maxlen=4)
        self._matching = None
        self._cut = None         # the utterance a barge-in cut off
        self._paused_speaking = False  # speaking when a barge-in pause stopped the voice
        self._mood_now: list | None = None    # [mood, utterance, last sent] of the reply being heard
        self._drawn_at = {}      # feature -> when the avatar's features were last read for it
        self._drawn = {}         # feature -> whether it said it takes it
        self._active_t = clock()
        self._bed_since = None
        self._audio_t = None
        # True from a caption with new words until the utterance's final (plus
        # VOICED_TAIL_SECS): the audio arriving meanwhile is speech.
        self._voiced = False
        self._voiced_until = 0.0
        # A consult is typing, as the brain says; the avatar was told so (and when, last:
        # TYPING_RESEND_SECS). One that comes up during it (a restart) is told then.
        self._typing_wanted = False
        self._typing = False
        self._typing_t = 0.0

    def _sendto(self, data: bytes) -> None:
        try:
            if self._sock is None:
                self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
                self._sock.setblocking(False)
            self._sock.sendto(data, self._path)
        except OSError:
            pass  # no daemon, or its queue is full: the face is optional

    def _emit(self, ev: dict) -> None:
        self._send(json.dumps(ev).encode())

    @property
    def voiced(self) -> bool:
        return self._voiced or self._clock() < self._voiced_until

    def _activity(self) -> None:
        self._active_t = self._clock()

    def _shut(self) -> None:
        if self._mouth:
            self._mouth = 0.0
            self._emit({"mouth": 0.0})

    def state(self, s: str) -> None:
        if s != "speaking":
            self._shut()
        if s != self._state:
            self._state = s
            self._emit({"state": s})

    def user(self, text: str, final: bool) -> None:
        self._activity()
        if final:
            if text.strip():
                self.state("thinking")
        elif text:
            self.state("listening")

    def assistant(self, text: str, final: bool, utterance=None) -> bool:
        """A caption. True when it brought new words: the audio still queued is speech.
        `utterance` is the reply it belongs to (captions carry their TTS context id)."""
        self._activity()
        if utterance is not None and utterance == self._cut:
            return False                # (a reply the user cut off: its late words show nothing)
        text = text or ""
        prev = self._caption
        new = text[len(prev):] if text.startswith(prev) else text
        self._caption = "" if final else text
        fresh = bool(new.strip())
        if fresh:
            self._bed_since = None
            self.state("speaking")
        if final:
            if self._voiced:
                self._voiced_until = self._clock() + VOICED_TAIL_SECS
            self._voiced = False
        elif fresh:
            self._voiced = True
        new = utterance is not None and utterance != self._utt
        if utterance is not None:
            self._utt = utterance
        if fresh or (final and text and self._matching is not None
                     and self._matching == utterance):
            self._show_mood(new, utterance, text, final)    # (a final that adds no words
        #                                                     still decides a held pick)
        if final and text and not (self._mood_now and self._mood_now[1] == utterance):
            self._score(text)       # (a reply with a mood of the model's is not scored)
        if final:
            self._mood_now = None
        return fresh

    def audio(self) -> None:
        """A chunk of bot audio arrived (speech, or the uncaptioned thinking sound)."""
        now = self._clock()
        self._active_t = now
        if self.voiced:
            self._bed_since = None
        elif self._bed_since is None or now - (self._audio_t or 0) > 0.5:
            self._bed_since = now
        self._audio_t = now

    def _mood_name(self, name: str) -> str:
        """The face to send for a mood: "concerned" is new to the avatar, so an avatar that
        does not list it (features "moods") is sent sad, the nearest it has."""
        return name if name != "concerned" or self.takes("moods", name) else "sad"

    def takes(self, feature: str, value=None) -> bool:
        """The avatar says it takes `feature` (its key in the features file) -- or, given
        `value`, lists that value under it -- read at most every FEATURES_RECHECK_SECS: it
        may start, stop or be updated meanwhile."""
        key = feature if value is None else (feature, value)
        now = self._clock()
        at = self._drawn_at.get(key)
        if at is None or now - at >= FEATURES_RECHECK_SECS:
            self._drawn_at[key] = now
            found = self._features().get(feature)
            self._drawn[key] = (bool(found) if value is None
                                else isinstance(found, (list, tuple)) and value in found)
        return self._drawn[key]

    @property
    def draws_phonemes(self) -> bool:
        return self.takes("phonemes")

    def set_mood_source(self, source) -> None:
        """TEAPORT_FACE_MOOD, as the brain's hello says it (an older brain says nothing,
        which is "tag": it sends no tags, and the words are scored)."""
        self._mood_source = source if source in ("tag", "text", "off") else "tag"
        if self._mood_source != "off" and not self._warmed:
            self._warmed = True      # (the lexicon is read off the loop, before a reply needs it)
            threading.Thread(target=self._vader.mood, args=("ok",), daemon=True).start()

    def _show_mood(self, new: bool, utterance, text: str, final: bool = False) -> None:
        """Words of `utterance` are heard: bring up the mood the model set for the reply that
        starts with them (the replies before it had none), or keep up the one it is showing."""
        now = self._clock()
        while self._moods and now - self._moods[0][2] > MOOD_PENDING_SECS:
            self._moods.popleft()
        if new:
            self._matching = utterance
        words = lead_words(text)
        if self._matching is not None and self._matching == utterance and self._moods:
            hits = []
            for i, (_, starts, _) in enumerate(self._moods):
                k = min(len(words), len(starts))
                if k and words[:k] == starts[:k]:
                    hits.append((len(starts) != len(words), -k, i))
            # One or two words fit a stale entry as well as the right one: wait for more of
            # the reply to tell them apart. With all four, or when the reply is over (it was
            # shorter than four): the entry of just those words, else the longest agreement
            # (oldest first).
            if hits and (len(hits) == 1 or len(words) >= LEAD_WORDS or final):
                i = min(hits)[2]
                mood = self._moods[i][0]
                del self._moods[i]       # (the others wait for their own, or expire)
                self._mood_now = [mood, utterance, now]
                self._matching = None
                self._emit({"mood": self._mood_name(mood)})
                return
        if len(words) >= LEAD_WORDS:
            self._matching = None       # its first words are all in: it had no tag
        if (self._mood_now and utterance == self._mood_now[1]
                and now - self._mood_now[2] >= MOOD_RESEND_SECS):
            self._mood_now[2] = now
            self._emit({"mood": self._mood_name(self._mood_now[0])})

    def _score(self, text: str) -> None:
        """The mood the words of a reply show, to the avatar: as {"mood"}, or as {"text"}
        (which it scores itself) when it does not list moods yet."""
        if self._mood_source == "off":
            return
        if self.takes("moods"):
            self._emit({"mood": self._mood_name(self._vader.mood(text))})
        else:
            self._emit({"text": text})

    def mood(self, name: str, starts=None) -> None:
        """The model's own mood for the reply it is giving (mood_tag.py), with that reply's
        first words. It arrives as the reply starts, ahead of its audio, so it waits until
        a reply that starts with those words is heard (assistant), and is kept up while it
        speaks. With no words (a reply of only the mood, #383: "show me an angry face")
        there is no reply to wait for: it is shown at once, on an idle face unless another
        reply is speaking, and the avatar holds it for its usual time. Only to an avatar that lists moods in its features (an older one would
        not know it)."""
        if name and self._mood_source == "tag" and self.takes("moods"):
            self._activity()
            words = [w for w in (starts or []) if isinstance(w, str)][:LEAD_WORDS]
            if words:
                self._moods.append((name, words, self._clock()))
            else:
                if self._state != "speaking":
                    # Nothing will speak for it: the face leaves "thinking" (its gaze is
                    # layered over the mood) and shows the mood as the answer it is.
                    self.state("idle")
                self._emit({"mood": self._mood_name(name)})

    def mouth(self, level: float, hiss: float | None = None) -> None:
        if self._state != "speaking":
            return self._shut()
        level = round(level, 2)
        now = self._clock()
        hiss = round(hiss, 1) if hiss is not None and self.draws_phonemes else None
        if (abs(level - self._mouth) >= MOUTH_STEP or (level == 0 and self._mouth)
                or (level and self._mouth and now - self._mouth_t >= MOUTH_KEEPALIVE_SECS)
                or (hiss is not None and level and abs(hiss - self._hiss) >= HISS_STEP)):
            self._mouth = level
            self._mouth_t = now
            ev = {"mouth": level}
            if hiss is not None:
                self._hiss = hiss
                ev["hiss"] = hiss
            self._emit(ev)

    def phoneme(self, symbol: str) -> None:
        """A phoneme of the reply becomes audible: the avatar shapes the mouth for it."""
        if self._state == "speaking" and self.draws_phonemes:
            self._emit({"phoneme": symbol})

    def typing(self, on: bool, first_key_ms=None, done: bool = False) -> None:
        """A consult starts typing (the brain's {"type": "typing", "on": true}: its first
        click is heard no sooner than first_key_ms from now) or ends ("done": its answer
        arrived; else it was cut short). Only to an avatar that types."""
        self._typing_wanted = on
        if on and not self._typing and self.takes("typing"):
            self._typing = True
            self._typing_on(first_key_ms)
        elif not on and self._typing:
            self._typing = False
            self._emit({"typing": False, "done": True} if done else {"typing": False})

    def _typing_on(self, first_key_ms=None) -> None:
        """{"typing": true}: a span starts (with first_key_ms) or goes on (a re-send, without),
        for another ttl, typed by our typist where the avatar has it."""
        self._typing_t = self._clock()
        ev: dict[str, str | int | bool] = {"typing": True}
        if isinstance(first_key_ms, (int, float)) and math.isfinite(first_key_ms):
            ev["first_key_ms"] = max(0, round(first_key_ms))
        ev["ttl"] = TYPING_TTL_SECS
        if self.takes("typists", self._typist):
            ev["typist"] = self._typist
        self._emit(ev)

    def key(self, letter: str, in_ms: int) -> None:
        """A key press of the typing: its click is heard in_ms from now."""
        if self._typing:
            self._emit({"key": letter, "in_ms": in_ms})

    def interrupted(self) -> None:
        self._activity()
        self._moods.clear()
        self._matching = self._mood_now = None
        self._cut = self._utt
        self._paused_speaking = False
        self._caption = ""
        self._voiced, self._voiced_until = False, 0.0
        self.state("listening")

    def paused(self, on: bool) -> None:
        """A barge-in pause (#255): the voice stops mid-reply, and the speaker's quiet or
        the user's words may take the face off speaking meanwhile. At its end the face
        speaks again, so the resumed audio's mouth and phonemes are drawn -- unless the
        reply was cut meanwhile (interrupted)."""
        if on:
            self._paused_speaking = self._paused_speaking or self._state == "speaking"
            return
        if self._paused_speaking:
            self._activity()
            self.state("speaking")
        self._paused_speaking = False

    def quiet(self) -> None:
        """The speech has been heard out: idle, or thinking while the thinking sound plays."""
        if self._state == "speaking":
            self._caption = ""
            # Only a sustained run of uncaptioned audio is the thinking sound; a stray
            # tail frame is not (the 1 s idle -> thinking rule catches a bed that starts
            # right after the speech).
            now = self._clock()
            bed = (self._bed_since is not None and self._audio_t is not None
                   and now - self._audio_t < 0.5 and now - self._bed_since >= FACE_BED_SECS)
            self.state("thinking" if bed else "idle")

    def _restarted(self) -> None:
        """A new avatar is serving: it shows its own first state, not ours, and may take
        other features. Tell it our state again, and the typing if a consult types and
        it types (one that has seen no typing brings its keyboard in on any send)."""
        self._drawn_at.clear()            # (its features are read afresh)
        if self._state is not None:
            self._emit({"state": self._state})
        self._typing = self._typing_wanted and self.takes("typing")
        if self._typing:
            self._typing_t = -math.inf    # (sent now, by tick)

    def tick(self) -> None:
        now = self._clock()
        if now - self._daemon_t >= FACE_RESTART_CHECK_SECS:
            self._daemon_t = now
            daemon = self._started()
            if daemon != self._daemon:
                self._daemon = daemon
                if daemon is not None:
                    self._restarted()
        if self._typing and now - self._typing_t >= TYPING_RESEND_SECS:
            self._typing_on()                 # (no first_key_ms: no new intro)
        if (self._state == "idle" and self._bed_since is not None
                and self._audio_t is not None and now - self._audio_t < 0.5
                and now - self._bed_since >= FACE_BED_SECS):
            self.state("thinking")
        elif self._state in ("thinking", "listening") and now - self._active_t >= FACE_STALE_SECS:
            self.state("idle")

    def ended(self) -> None:
        """The session is over: idle, mouth shut, no typing, whatever we thought it was."""
        self.typing(False)
        self._caption = ""
        self._voiced, self._voiced_until = False, 0.0
        self._bed_since = self._audio_t = None
        self._paused_speaking = False
        self._mouth = 0.0
        self._emit({"mouth": 0.0})
        self._state = "idle"
        self._emit({"state": "idle"})

    def sleep(self) -> None:
        """Waiting for a wake word: "sleeping" (closed eyes) where the avatar draws it --
        it says so in its features file, read now, as display.py reads it -- else idle."""
        self.state("sleeping" if self._features().get("sleep") else "idle")

    def woke(self) -> None:
        """A wake word: listening."""
        self._activity()
        self.state("listening")


class Volume:
    """The set_volume level: a percent, saved to `path` so it outlives the session."""

    def __init__(self, path: str | None = None):
        self._path = path or VOLUME_FILE
        self.percent = 100
        try:
            with open(self._path) as f:
                saved = json.load(f)
        except (OSError, ValueError):
            return  # first run, or a file we cannot read: full volume
        percent = _percent(saved.get("volume") if isinstance(saved, dict) else None)
        if percent is not None:
            self.percent = percent  # anything else in the file: full volume

    @property
    def gain(self) -> float:
        return 10 ** (self.gain_db / 20)  # 0 at -inf: silent

    @property
    def gain_db(self) -> float:
        if self.percent <= 0:
            return -math.inf
        return -VOLUME_RANGE_DB * (1 - self.percent / 100)

    def apply(self, args) -> dict:
        """The set_volume tool: {"direction": "louder"|"quieter"} or {"level": 0..100}.
        Given both, the level wins (it is the exact one) and the note says so."""
        if not isinstance(args, dict):
            return {"ok": False, "error": "give a direction (louder or quieter) or a level"}
        direction, level = args.get("direction"), args.get("level")
        note = None
        if level is not None:
            target = _percent(level)
            if target is None:
                return {"ok": False, "error": f"level must be 0 to 100, not {level!r}"}
            if direction is not None:
                note = f"set to the level given; the direction ({direction}) was ignored"
        elif direction in ("louder", "quieter"):
            target = max(0, min(100, self.percent
                                + (VOLUME_STEP if direction == "louder" else -VOLUME_STEP)))
            if target == self.percent:
                note = f"already at the {'top' if direction == 'louder' else 'bottom'}"
        else:
            return {"ok": False, "error": "give a direction (louder or quieter) or a level"}
        result = {"ok": True, "volume": target}
        if note:
            result["note"] = note
        self.percent = target
        self._save()
        logger.info(f"volume -> {target}%")
        return result

    def _save(self) -> None:
        # Written aside and renamed over the old file: a kill or a power cut mid-write
        # leaves the old level, never an empty file (which would read back as 100%).
        tmp = f"{self._path}.{os.getpid()}.tmp"
        try:
            os.makedirs(os.path.dirname(self._path), exist_ok=True)
            with open(tmp, "w") as f:
                json.dump({"volume": self.percent}, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self._path)
        except OSError as e:
            logger.warning(f"volume {self.percent}% applied but not saved ({e})")
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _percent(value) -> int | None:
    """A volume level, 0..100 (clamped), from a number or a numeric string; None for
    anything else (a bool, NaN, infinity, a list, ...)."""
    if isinstance(value, bool):
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(f):
        return None
    return max(0, min(100, round(f)))


def capture_to_relay(raw: bytes, resampler: "soxr.ResampleStream", channel: int) -> bytes:
    """One chunk of device capture (16 kHz stereo S16_LE) -> relay audio (24 kHz mono)."""
    mono = capture_channel(raw, channel)
    return resampler.resample_chunk(mono).astype("<i2").tobytes()


def capture_channel(raw: bytes, channel: int) -> np.ndarray:
    """One channel of device capture, as contiguous int16 samples."""
    pcm = np.frombuffer(raw, dtype="<i2")
    pcm = pcm[: len(pcm) - len(pcm) % DEVICE_CHANNELS].reshape(-1, DEVICE_CHANNELS)
    return np.ascontiguousarray(pcm[:, channel])


def relay_to_device(raw: bytes, resampler: "soxr.ResampleStream") -> bytes:
    """One chunk of brain audio (24 kHz mono S16_LE) -> device playback (16 kHz stereo)."""
    pcm = np.frombuffer(raw[: len(raw) - len(raw) % 2], dtype="<i2")
    mono = resampler.resample_chunk(pcm).astype("<i2")
    return np.repeat(mono[:, None], DEVICE_CHANNELS, axis=1).tobytes()


# ------------------------------------------------------------ the card's own clock
# /proc/asound/<card>/pcm<dev>p/sub<n>/status (sound/core/pcm.c,
# snd_pcm_substream_proc_status_read) is "closed" while nobody has the substream open,
# else "state: RUNNING" (PREPARED before the start threshold, XRUN after an underrun)
# followed by owner_pid, trigger_time, tstamp, delay, avail, avail_max, a "-----" line,
# hw_ptr and appl_ptr. hw_ptr counts the frames the hardware has taken; appl_ptr those
# the application has written; delay = (appl_ptr - hw_ptr) plus what the driver still
# holds past hw_ptr (snd-usb-audio's URBs in flight).

def card_present(device: str) -> bool | None:
    """Is the card `device` names plugged in? None when the device string does not name
    one card (plughw:, default, a pipewire alias...): then nobody can tell."""
    pcm_dir = pcm_status_dir(device)
    return None if pcm_dir is None else os.path.isdir(os.path.dirname(pcm_dir))


async def wait_for_card(device: str, secs: float, seen_at: float | None = None,
                        gone: bool | None = None) -> tuple[bool, float | None]:
    """Wait out a card backoff of `secs`, ending early (True) if the card is plugged back
    in after being gone at least CARD_ABSENT_MIN_SECS (a replug, whether the card had
    failed while there or not). A card that stays there but failed, or one that only
    blinked off and on (flapping), waits the whole backoff.

    `seen_at` is when the card was last seen plugged in (time.monotonic()), carried
    across waits by run_bridge; None: not seen this run, so gone all along (#563). The
    absence is measured from it, not from this wait's start: a card missing since boot
    and plugged in a second into a wait is a replug, not a flap. `gone`: the caller's
    last look found it unplugged (default: when it was never seen), so a card there
    as the wait starts was plugged in since -- a replug too, if gone long enough.
    Returns (early, when the card was last seen plugged in) for the next wait.

    The card is looked at every CARD_POLL_SECS. One there at a look counts as there
    until the next look, so an absence is dated from the first look that missed it and
    is under-counted by up to one poll, never over-counted: a replug is taken once the
    card has been gone CARD_ABSENT_MIN_SECS to CARD_ABSENT_MIN_SECS + CARD_POLL_SECS
    (5-7 s), and a blink shorter than CARD_ABSENT_MIN_SECS never is."""
    now = time.monotonic()
    there = card_present(device)
    if there is None:
        await asyncio.sleep(secs)
        return False, seen_at
    was = not (seen_at is None if gone is None else gone)
    deadline = now + secs
    while True:
        if was:
            seen_at = now  # there at the last look: gone, if it is, from this one
        elif there:
            if seen_at is None or now - seen_at >= CARD_ABSENT_MIN_SECS:
                return True, now
            # back too soon: a flap, not a replug (seen from the next look on)
        if now >= deadline:
            return False, seen_at
        await asyncio.sleep(min(CARD_POLL_SECS, max(0.0, deadline - now)))
        now = time.monotonic()
        was, there = there, card_present(device)


def pcm_status_dir(device: str) -> str | None:
    """`hw:` ALSA device string -> its playback PCM's /proc dir; None for anything else
    (plughw:, default, a pipewire alias...), which keeps the wall-clock timeline."""
    if not device.startswith("hw:"):
        return None
    card = dev = None
    positional = []
    for arg in device[3:].split(","):
        key, eq, val = arg.partition("=")
        if not eq:
            positional.append(arg)
        elif key.upper() == "CARD":
            card = val
        elif key.upper() == "DEV":
            dev = val
    if card is None and positional:
        card = positional.pop(0)
    if dev is None:
        dev = positional.pop(0) if positional else "0"
    card, dev = (card or "").strip("\"'"), dev.strip("\"'")
    if not card or not dev.isdigit() or not re.fullmatch(r"[A-Za-z0-9_-]+", card):
        return None
    return f"/proc/asound/{'card' + card if card.isdigit() else card}/pcm{dev}p"


def parse_pcm_status(text: str) -> dict | None:
    """The fields of one substream status file; None when closed or unparsable."""
    fields = {}
    for line in text.splitlines():
        key, sep, val = line.partition(":")
        if sep:
            fields[key.strip()] = val.strip()
    try:
        return {"state": fields["state"], "owner_pid": int(fields["owner_pid"]),
                "hw_ptr": int(fields["hw_ptr"]), "appl_ptr": int(fields["appl_ptr"]),
                "delay": int(fields["delay"])}
    except (KeyError, ValueError):
        return None


def played_frames(status: dict, written: int, queued: int) -> int | None:
    """Frames the card has played of the `written` we handed it, from a RUNNING status:
    what we wrote, less what still waits -- `queued` frames on the way to aplay (the pipe
    and the transport's buffer) and the status's delay (in the ring, and in flight in
    the driver). Never hw_ptr itself: aplay recovers from an underrun with
    snd_pcm_prepare, which sets hw_ptr back to 0, and the timeline re-anchored on that
    ran as far ahead of the card as the bridge's uptime -- the feed stopped writing, the
    card sat in XRUN, and the room heard nothing for hours (the box, 11-01..02)."""
    if status["state"] != "RUNNING" or not 0 <= status["delay"] < DEVICE_RATE:
        return None
    return min(written, max(0, written - queued - status["delay"]))


def playback_stalled(now: float, opened: float, moved_at: float | None,
                     wrote_at: float) -> str | None:
    """Why playback has stalled, or None. Pump pads with silence, so a healthy card always
    moves (moved_at: its hw_ptr last changed, None when no status is read) and the feed
    always writes (wrote_at). Either standing still for STALL_SECS, once STALL_GRACE_SECS
    have passed since the card opened, is a stall whatever caused it (one held the room
    silent for hours: played_frames), and the card is reopened."""
    if now - opened < STALL_GRACE_SECS:
        return None
    if moved_at is not None and now - moved_at >= STALL_SECS:
        return f"the card has not moved for {now - moved_at:.1f} s"
    if now - wrote_at >= STALL_SECS:
        return f"nothing written for {now - wrote_at:.1f} s"
    return None


def read_pcm_status(pcm_dir: str, pid: int) -> dict | None:
    """The status of the substream `pid` (our aplay) has open under pcm_dir, if any."""
    for path in sorted(glob.glob(os.path.join(pcm_dir, "sub*", "status"))):
        try:
            with open(path) as f:
                status = parse_pcm_status(f.read())
        except OSError:
            continue
        if status and status["owner_pid"] == pid:
            return status
    return None


class Playback:
    """Real-time paced feed to the card, silence when the brain has nothing to say.

    `write` is the sink (aplay's stdin in production). The timeline maps a frame
    position to the moment it is heard: _start + position / rate. It starts at the first
    write and is re-anchored by `resync` whenever the card reports what it has played,
    so aplay's start-up time, an underrun or a drifting card clock cannot leave the
    queue (and the mouth) running ahead. The clock is injectable so the pacing and the
    barge-in flush can be tested without sleeping.
    """

    def __init__(self, write, clock=time.monotonic, gain=lambda: 1.0):
        self._write = write
        self._clock = clock
        self._gain = gain  # the set_volume level, read per chunk
        # [device bytes, voiced]: voiced audio is speech a caption has vouched for.
        self._pending: deque[list] = deque()
        self._pending_bytes = 0
        self._resampler = soxr.ResampleStream(RELAY_RATE, DEVICE_RATE, 1, dtype="int16")
        # relay samples into the resampler and device frames out of it: what it still
        # holds, for where pushed audio will land (phonemes)
        self._rs_in = self._rs_out = 0
        self._start: float | None = None
        self._written = 0      # frames handed to the card
        self.wrote_at = clock()  # when pump() last handed the card a chunk (the watchdog)
        # The brain's audio as a stream: frames of it handed to the card (not counting the
        # silence _take pads with), and the padding so far as breakpoints -- (stream
        # position, padding frames before it) -- so a stream position maps to the card
        # (_card_pos). Phonemes and played key presses are pinned on the stream: a
        # barge-in pause (the brain stops sending, #255) or an underrun that pads the card
        # in the middle of a clause then moves them with the audio they belong to,
        # instead of leaving them on the silence.
        self._streamed = 0
        self._pad = 0
        self._pads: list[tuple[int, int]] = []
        self._sound_end = 0    # frame position just past the last non-silent chunk
        # [frame position, mouth level, voiced, hiss] for every chunk not yet heard.
        self._levels: deque[list] = deque()
        # (stream position, symbol) of every phoneme not yet heard, in order; and the
        # hiss of the chunks the last mouth_due delivered.
        self._phones: deque[tuple[int, str]] = deque()
        self.hiss = 0.0
        # (stream position, (letter, True, pin order)) of every key press of the thinking
        # sound played and not yet heard; and (card frame position, (letter, False, pin
        # order)) of every press of typing not being played (anchor "now": on the card's
        # clock)
        self._keys: deque[tuple[int, tuple[str, bool, int]]] = deque()
        self._keys_now: deque[tuple[int, tuple[str, bool, int]]] = deque()
        self._key_seq = 0      # pin order: two presses due at once come in it
        self.synced = False

    def push(self, relay_audio: bytes, voiced: bool = False) -> None:
        data = relay_to_device(relay_audio, self._resampler)
        self._rs_in += len(relay_audio) // 2
        self._rs_out += len(data) // (DEVICE_CHANNELS * 2)
        if not data:
            return
        if self._pending and self._pending[-1][1] == voiced:
            self._pending[-1][0] += data
        else:
            self._pending.append([bytearray(data), voiced])
        self._pending_bytes += len(data)

    def mark_voiced(self) -> None:
        """A caption with new words: the audio it belongs to is speech — what is still
        queued here and what the card has not played yet (captions trail their audio)."""
        for seg in self._pending:
            seg[1] = True
        for lv in self._levels:
            lv[2] = True

    def phonemes(self, at_ms, phones) -> None:
        """A {"type": "phonemes"} message: the phonemes of the audio that comes next.

        at_ms is the sentence time (the engine's) of the next audio's first sample, and
        each phoneme [symbol, start_ms, end_ms] is in that time too: it is heard where the
        next audio lands in our timeline, plus its offset. One that ended before that
        point (its audio came before the message) is dropped; one that began before it
        (the sentence's lead trim cut into it) starts there."""
        if not isinstance(phones, list):
            return
        try:
            at = float(at_ms)
        except (TypeError, ValueError):
            return
        if not math.isfinite(at):
            return
        marks = []
        for p in phones:
            try:
                sym, start, end = str(p[0]), float(p[1]), float(p[2])
            except (TypeError, ValueError, IndexError):
                continue
            if not sym or not (math.isfinite(start) and math.isfinite(end)) or end <= at:
                continue
            marks.append((max(start, at) - at, sym))
        self._pin(self._phones, self._landing(), marks)

    def keys(self, keys, anchor=None) -> None:
        """A {"type": "keys"} message: key presses of the thinking sound, [letter, ms]
        each. ms is after the first sample of the audio that comes next (the typing that
        carries their clicks), or, with anchor "now", after the message: typing that is
        not being played (the bot or the user is talking) is still seen -- as if it
        played: where it would land with nothing queued ahead of it, the lead the played
        typing has too (not after the speech queued, nor ahead of the typing just played).
        Pinned on the card's clock, such a press is not moved by a gap the brain's audio
        has later (a pause, an underrun): played presses pinned before it, which are,
        can then come after it."""
        if not isinstance(keys, list):
            return
        played = anchor != "now"
        if played:
            base = self._landing()
        elif self._start is None:
            return
        else:
            base = max(self._landing(queued=False) + self._pad,
                       round((self._clock() - self._start) * DEVICE_RATE))
        marks = []
        for k in keys:
            try:
                letter, ms = str(k[0]), float(k[1])
            except (TypeError, ValueError, IndexError):
                continue
            if letter and math.isfinite(ms) and ms >= 0:
                self._key_seq += 1
                marks.append((ms, (letter, played, self._key_seq)))
        self._pin(self._keys if played else self._keys_now, base, marks)

    def _landing(self, queued: bool = True) -> int:
        """Where the next pushed audio lands on the stream: after what is written, what
        is queued (or, not `queued`, where it would with nothing queued ahead of it), and
        what the resampler still holds of earlier pushes."""
        held = max(0, round(self._rs_in * DEVICE_RATE / RELAY_RATE) - self._rs_out)
        ahead = self._pending_bytes // (DEVICE_CHANNELS * 2) if queued else 0
        return self._streamed + ahead + held

    def _card_pos(self, pos: int) -> int:
        """The card frame a stream position plays at: plus the padding written before it
        -- all of it so far, for audio not written yet."""
        pad = 0
        for at, total in self._pads:
            if at > pos:
                break
            pad = total
        return pos + pad

    @staticmethod
    def _pin(queue: deque, base: int, marks) -> None:
        """Queue (ms after `base`, value) marks at their frame positions, in order."""
        last = queue[-1][0] if queue else 0
        for ms, value in marks:
            pos = max(last, base + round(ms * DEVICE_RATE / 1000))
            queue.append((pos, value))
            last = pos

    def _due(self, queue: deque, by: float, stream: bool = True) -> list[tuple[str, float]]:
        """The marks heard by `by` since the last call, in order, each with when.
        `stream`: the queue is pinned on the stream (else on the card's frames)."""
        out = []
        # What has come of the stream: written or queued. Not the resampler's held tail,
        # which a pause can pad the card before.
        landed = self._streamed + self._pending_bytes // (DEVICE_CHANNELS * 2)
        while queue and self._start is not None:
            if stream and queue[0][0] >= landed:
                # Its audio has not come: where it plays is not known yet (a pause may
                # pad the card before it). Audio that has come plays with no pad ahead.
                break
            pos = self._card_pos(queue[0][0]) if stream else queue[0][0]
            heard = self._start + pos / DEVICE_RATE
            if heard > by:
                break
            out.append((queue.popleft()[1], heard))
        return out

    def phonemes_due(self, now: float) -> list[str]:
        """The phonemes heard by `now` since the last call, in order."""
        return [sym for sym, _ in self._due(self._phones, now)]

    def keys_due(self, by: float) -> list[tuple[str, float]]:
        """The key presses heard by `by` since the last call: (letter, when heard)."""
        due = self._due(self._keys, by) + self._due(self._keys_now, by, stream=False)
        due.sort(key=lambda d: (d[1], d[0][2]))
        return [(letter, heard) for (letter, _, _), heard in due]

    def end_stream(self) -> None:
        """The session is over: what it sent still plays, but no more of its audio comes.
        A phoneme or key press pinned past all of it would wait for the next session's
        audio, and hold that one's marks behind it: they go."""
        end = self._landing()
        while self._phones and self._phones[-1][0] >= end:
            self._phones.pop()
        while self._keys and self._keys[-1][0] >= end:
            self._keys.pop()

    def clear(self) -> None:
        """Barge-in: drop what has not been handed to the card yet."""
        self._pending.clear()
        self._pending_bytes = 0
        # ...and the phonemes and key presses of that audio (what the card already has
        # still plays; the presses of typing not played belong to no audio, and stay)
        while self._phones and self._phones[-1][0] >= self._streamed:
            self._phones.pop()
        while self._keys and self._keys[-1][0] >= self._streamed:
            self._keys.pop()
        # A fresh resampler: the old one holds the tail of the interrupted speech.
        self._resampler = soxr.ResampleStream(RELAY_RATE, DEVICE_RATE, 1, dtype="int16")
        self._rs_in = self._rs_out = 0

    @property
    def speaking(self) -> bool:
        """Speech is still queued for the card."""
        return any(seg[1] for seg in self._pending)

    def echo_free(self, now: float) -> bool:
        """Nothing queued, and the last sound played out ECHO_TAIL_SECS ago."""
        if self._pending_bytes:
            return False
        return self._start is None or now >= self._start + self._sound_end / DEVICE_RATE + ECHO_TAIL_SECS

    def _take(self) -> tuple[bytes, bool]:
        out, voiced = bytearray(), False
        while self._pending and len(out) < CHUNK_BYTES:
            seg = self._pending[0]
            n = CHUNK_BYTES - len(out)
            out += seg[0][:n]
            voiced = voiced or seg[1]
            del seg[0][:n]
            if not seg[0]:
                self._pending.popleft()
        self._pending_bytes -= len(out)
        self._streamed += len(out) // (DEVICE_CHANNELS * 2)
        # Short tail of a reply, or nothing: pad with silence so the card's clock never
        # stops (the capture side dies without it). The stream after it plays that much
        # later on the card.
        if len(out) < CHUNK_BYTES:
            self._pad += (CHUNK_BYTES - len(out)) // (DEVICE_CHANNELS * 2)
            if self._pads and self._pads[-1][0] == self._streamed:
                self._pads[-1] = (self._streamed, self._pad)
            else:
                self._pads.append((self._streamed, self._pad))
            self._prune_pads()
        return bytes(out.ljust(CHUNK_BYTES, b"\0")), voiced

    def _prune_pads(self) -> None:
        """Keep the breakpoints a pinned mark can still need: the last one at or before
        the earliest mark, and every one after it."""
        marks = [q[0][0] for q in (self._phones, self._keys) if q]
        first = min(marks) if marks else self._streamed
        while len(self._pads) > 1 and self._pads[1][0] <= first:
            self._pads.pop(0)

    @property
    def written(self) -> int:
        """Frames handed to the card so far (played_frames counts back from it)."""
        return self._written

    def pump(self) -> None:
        """Hand the card as many chunks as keep it LEAD_SECS ahead of what it has played."""
        now = self._clock()
        if self._start is None:
            self._start = now
        while self._written / DEVICE_RATE - (now - self._start) < LEAD_SECS:
            chunk, voiced = self._take()
            # The mouth follows the voice as synthesized, not the volume knob; the
            # hiss too, voiced or not: a caption can vouch for it after it was pumped
            db = level_db(np.frombuffer(chunk, dtype="<i2"))
            self._levels.append([self._written, mouth_opening(db), voiced, hiss_level(chunk)])
            gain = self._gain()
            if gain != 1.0 and chunk.strip(b"\0"):
                pcm = np.frombuffer(chunk, dtype="<i2").astype(np.float32) * gain
                self._write(np.clip(pcm, -32768, 32767).astype("<i2").tobytes())
            else:
                self._write(chunk)
            self._written += CHUNK_FRAMES
            self.wrote_at = now
            if chunk.strip(b"\0"):
                self._sound_end = self._written

    def resync(self, played: int, now: float | None = None) -> None:
        """The card has played `played` frames by `now`: re-anchor the timeline on it.

        `played` is in our own frame count (played_frames), so an underrun and aplay's
        recovery from it cannot move the anchor more than the audio really queued."""
        now = self._clock() if now is None else now
        self._start = now - played / DEVICE_RATE
        self.synced = True

    def mouth_due(self, now: float) -> float | None:
        """The loudest speech chunk heard by `now` since the last call (0 for a chunk
        that is not speech), None if no chunk came due."""
        level = None
        while self._levels and self._start + self._levels[0][0] / DEVICE_RATE <= now:
            _, lv, voiced, hiss = self._levels.popleft()
            lv, hiss = (lv, hiss) if voiced else (0.0, 0.0)
            if level is None or lv >= level:
                self.hiss = hiss   # the hiss of the chunk whose level is sent
            level = lv if level is None else max(level, lv)
        return level


class VoiceGate:
    """Someone talking in the room: WAKE_SECS of loud chunks within WAKE_WINDOW_SECS."""

    def __init__(self, db: float = WAKE_DB):
        self._db = db
        self._need = round(WAKE_SECS * 1000 / CHUNK_MS)
        self._hits: deque[bool] = deque(maxlen=round(WAKE_WINDOW_SECS * 1000 / CHUNK_MS))

    def feed(self, db: float) -> bool:
        self._hits.append(db >= self._db)
        return sum(self._hits) >= self._need

    def reset(self) -> None:
        self._hits.clear()


class CardError(RuntimeError):
    """The sound card failed (would not open, or a stream died)."""


class DialError(RuntimeError):
    """The brain's /talk could not be reached."""


async def _spawn(*argv: str, **kw) -> asyncio.subprocess.Process:
    return await asyncio.create_subprocess_exec(*argv, **kw)


class Card:
    """The sound card, held across /talk sessions: aplay fed paced silence (or the
    brain's speech), arecord read continuously into the session or, between sessions,
    a pre-roll ring and the voice gate. `failed` resolves with a CardError once any of
    it dies; the owner then closes the card and opens a new one."""

    FMT = ["-f", "S16_LE", "-r", str(DEVICE_RATE), "-c", str(DEVICE_CHANNELS), "-q", "-t", "raw"]

    def __init__(self, face: FaceTap, device: str | None = None, volume: Volume | None = None,
                 echo: "xvf_echo.EchoSuppression | None" = None):
        self.face = face
        self.volume = volume or Volume()
        # The mic chip's tuning (xvf_echo.py), kept on it while the card is open.
        self.echo = echo
        self._echo_check = 0.0
        self.device = device = device or DEVICE
        self.play: Playback | None = None
        self.failed: asyncio.Future = asyncio.get_running_loop().create_future()
        self.preroll: deque[bytes] = deque(maxlen=round(PREROLL_SECS * 1000 / CHUNK_MS))
        self.gate = VoiceGate()
        self.voice = asyncio.Event()
        # The live session's mic queue; None between sessions.
        self.sink: asyncio.Queue | None = None
        self._aplay = None
        self._procs: list[asyncio.subprocess.Process] = []
        self._tails: dict[int, tuple[asyncio.Task, deque]] = {}
        self._tasks: list[asyncio.Task] = []
        self._pcm_dir = pcm_status_dir(device)

    # -- processes
    async def _start_proc(self, *argv: str, **kw) -> asyncio.subprocess.Process:
        try:
            p = await _spawn(*argv, stderr=asyncio.subprocess.PIPE, **kw)
        except OSError as e:  # alsa-utils missing: a card we cannot use, retried like one
            raise CardError(f"cannot run {argv[0]}: {e}") from None
        self._procs.append(p)
        tail: deque[str] = deque(maxlen=STDERR_TAIL_LINES)
        # spawned with stderr=PIPE (above): the tail reads it
        self._tails[p.pid] = (asyncio.create_task(
            self._drain(cast(asyncio.StreamReader, p.stderr), tail)), tail)
        return p

    @staticmethod
    async def _drain(stream: asyncio.StreamReader, tail: deque) -> None:
        # Read continuously: an unread stderr pipe (an underrun line per xrun) would
        # fill and block the child. Only the last lines are kept, for the error message.
        rest = b""
        while data := await stream.read(4096):
            *lines, rest = (rest + data).split(b"\n")
            rest = rest[-1024:]
            tail.extend(ln.decode(errors="replace").strip() for ln in lines if ln.strip())
        if rest.strip():
            tail.append(rest.decode(errors="replace").strip())

    async def _stderr_of(self, p: asyncio.subprocess.Process) -> str:
        task, tail = self._tails[p.pid]
        try:
            await asyncio.wait_for(asyncio.shield(task), 1.0)
        except Exception:  # noqa: BLE001 — best effort, for a message (timeout included)
            pass
        return " | ".join(tail) or "no output"

    def _run(self, coro) -> None:
        t = asyncio.create_task(coro)
        t.add_done_callback(self._task_done)
        self._tasks.append(t)

    def _task_done(self, t: asyncio.Task) -> None:
        if t.cancelled() or self.failed.done():
            return
        e = t.exception()
        if not isinstance(e, CardError):
            e = CardError(f"audio task ended: {e!r}")
        self.failed.set_exception(e)

    def _check(self) -> None:
        if self.failed.done():
            e = self.failed.exception()
            if e is not None:  # failed() set it (see failed); the checker needs it said
                raise e

    # -- lifecycle
    async def open(self) -> None:
        """Playback first, then capture, which must deliver data; raises CardError."""
        # aplay starts the stream only once its buffer is full, and capture opened before
        # that fails at once. A buffer smaller than the LEAD_SECS we prime it with means
        # the first pump() starts playback.
        period_us, buffer_us = CHUNK_MS * 1000, int(LEAD_SECS * 1e6) - CHUNK_MS * 1000
        self._aplay = await self._start_proc(
            "aplay", *self.FMT, "-D", self.device,
            f"--period-time={period_us}", f"--buffer-time={buffer_us}",
            stdin=asyncio.subprocess.PIPE)
        # aplay runs with stdin=PIPE (the kw above); its writer is the playback's feed
        self.play = Playback(cast(asyncio.StreamWriter, self._aplay.stdin).write,
                             gain=lambda: self.volume.gain)
        self._run(self._watch(self._aplay, "playback"))
        self._moved_at = None  # when the card's hw_ptr last moved (_feed), None: no status
        self._run(self._feed())
        self._run(self._stall_watch(time.monotonic()))
        if self._pcm_dir is None:
            logger.info(f"playback timeline: wall clock ({self.device} is not a hw: device)")
        arecord, first = await self._open_capture()
        self._run(self._capture(arecord, first))
        if self.echo is not None:
            # A card (re)opened may be a chip replugged or reset to its own settings,
            # under the same node or a new one: read it back, write what differs.
            self._echo_check = time.monotonic() + ECHO_CHECK_SECS
            await asyncio.to_thread(self.echo.apply)

    async def _open_capture(self) -> tuple[asyncio.subprocess.Process, bytes]:
        # Playback is running by now; give it a moment, and retry a capture that
        # still lost the race rather than failing the whole card.
        for attempt in range(1, 4):
            await asyncio.sleep(0.2 * attempt)
            self._check()
            arecord = await self._start_proc(
                "arecord", *self.FMT, "-D", self.device, stdout=asyncio.subprocess.PIPE)
            try:
                first = await asyncio.wait_for(
                    cast(asyncio.StreamReader, arecord.stdout).read(1),
                    CAPTURE_START_SECS)
            except asyncio.TimeoutError:
                first = b""
            if first:
                return arecord, first
            if arecord.returncode is None:
                try:
                    arecord.terminate()
                except ProcessLookupError:
                    pass
            logger.warning(f"capture did not start (attempt {attempt}): {await self._stderr_of(arecord)}")
        self._check()
        raise CardError(f"capture on {self.device} would not start")

    async def close(self) -> None:
        for t in self._tasks:
            t.cancel()
        if self._aplay is not None:
            # stdin=PIPE, open() above
            cast(asyncio.StreamWriter, self._aplay.stdin).close()
        for p in self._procs:
            if p.returncode is None:
                try:
                    p.terminate()
                except ProcessLookupError:
                    pass
        await asyncio.gather(*self._tasks, return_exceptions=True)
        for p in self._procs:
            try:
                await asyncio.wait_for(p.wait(), 2.0)
            except asyncio.TimeoutError:
                p.kill()
                try:
                    await asyncio.wait_for(p.wait(), 2.0)
                except asyncio.TimeoutError:
                    logger.warning(f"pid {p.pid} would not die; leaving it")
        for task, _ in self._tails.values():
            task.cancel()
        await asyncio.gather(*(t for t, _ in self._tails.values()), return_exceptions=True)
        if self.failed.done():
            self.failed.exception()  # retrieved: no "never retrieved" noise
        else:
            self.failed.cancel()

    # -- tasks
    async def _watch(self, p: asyncio.subprocess.Process, what: str) -> None:
        rc = await p.wait()
        raise CardError(f"{what} exited ({rc}): {await self._stderr_of(p)}")

    def _queued_frames(self) -> int:
        """Device frames written to aplay's stdin that aplay has not read yet: the pipe's
        content (FIONREAD) and what the transport still buffers."""
        # The feeder calls this only while the card is open; aplay's stdin is its PIPE.
        transport = cast(asyncio.StreamWriter,
                         cast(asyncio.subprocess.Process, self._aplay).stdin).transport
        queued = transport.get_write_buffer_size()
        pipe = transport.get_extra_info("pipe")
        try:
            queued += struct.unpack("i", fcntl.ioctl(pipe.fileno(), termios.FIONREAD,
                                                     b"\0\0\0\0"))[0]
        except (AttributeError, OSError, ValueError):
            pass
        return queued // (DEVICE_CHANNELS * 2)

    async def _stall_watch(self, opened: float) -> None:
        """The playback watchdog (playback_stalled), a task of its own: the feed can block
        in drain() on an aplay that stopped reading, and a check inside it would stop with
        it. A tick that comes late (the whole event loop froze: nothing here could run,
        nothing could write) restarts the clocks instead of judging: the card may well
        underrun meanwhile, and aplay recovers as soon as the feed writes again."""
        tick = STALL_SECS / 4
        last = time.monotonic()
        play = cast("Playback", self.play)  # the watchdog is open()'s; the card is open
        while True:
            await asyncio.sleep(tick)
            now = time.monotonic()
            if now - last >= STALL_SECS / 2:
                if self._moved_at is not None:
                    self._moved_at = now
                play.wrote_at = max(play.wrote_at, now)
            last = now
            stalled = playback_stalled(now, opened, self._moved_at, play.wrote_at)
            if stalled:
                raise CardError(f"playback stalled: {stalled}")

    async def _feed(self) -> None:
        play, face = cast("Playback", self.play), self.face  # open()'s; the card is open
        quiet_since, next_status, logged = None, 0.0, False
        opened = time.monotonic()
        hw_ptr = None   # the last hw_ptr a RUNNING status showed (the watchdog's)
        while True:
            now = time.monotonic()
            if self._pcm_dir and now >= next_status:
                next_status = now + STATUS_EVERY_SECS
                status = read_pcm_status(
                    self._pcm_dir, cast(asyncio.subprocess.Process, self._aplay).pid)
                if status and status["state"] == "RUNNING" and status["hw_ptr"] != hw_ptr:
                    hw_ptr, self._moved_at = status["hw_ptr"], now
                played = (played_frames(status, play.written, self._queued_frames())
                          if status else None)
                if played is not None:
                    play.resync(played, now)
                    if not logged:
                        logger.info(f"playback timeline: following the card ({self._pcm_dir})")
                        logged = True
                elif not logged and now - opened > 3:
                    logger.info(f"playback timeline: wall clock (no running status under {self._pcm_dir})")
                    logged = True
            play.pump()
            try:
                await cast(asyncio.StreamWriter,
                           cast(asyncio.subprocess.Process, self._aplay).stdin).drain()
            except ConnectionError:
                await asyncio.sleep(1)  # aplay is gone; _watch says why
                raise CardError("playback pipe closed") from None
            fed = time.monotonic()
            heard = fed + FACE_ADVANCE_SECS
            level = play.mouth_due(heard)
            if level is not None:
                face.mouth(level, play.hiss)
            phones = play.phonemes_due(heard)
            if phones:
                face.phoneme(phones[-1])   # several at once (a stall): the latest shape
            for letter, at in play.keys_due(fed + KEY_LEAD_SECS):
                face.key(letter, max(0, round((at - fed) * 1000)))
            if play.speaking:
                quiet_since = None
            else:
                quiet_since = quiet_since or now
                if now - quiet_since >= FACE_IDLE_SECS:
                    face.quiet()
            face.tick()
            await asyncio.sleep(CHUNK_MS / 2000)

    async def _capture(self, arecord: asyncio.subprocess.Process, buf: bytes) -> None:
        resampler = soxr.ResampleStream(DEVICE_RATE, RELAY_RATE, 1, dtype="int16")
        logger.info("capture running")
        while True:
            try:
                buf += await cast(asyncio.StreamReader, arecord.stdout).readexactly(
                    CHUNK_BYTES - len(buf))
            except asyncio.IncompleteReadError:
                raise CardError(f"capture stopped: {await self._stderr_of(arecord)}") from None
            mono = capture_channel(buf, CAPTURE_CHANNEL)
            relay = resampler.resample_chunk(mono).astype("<i2").tobytes()
            buf = b""
            if self.echo is not None and time.monotonic() >= self._echo_check:
                # The chip read back, and set again if it reset under the open card.
                self._echo_check = time.monotonic() + ECHO_CHECK_SECS
                asyncio.get_running_loop().run_in_executor(None, self.echo.apply)
            if self.sink is not None:
                if relay:
                    if self.sink.full():
                        self.sink.get_nowait()
                    self.sink.put_nowait(relay)
                continue
            if relay:
                self.preroll.append(relay)
            # the capture is open()'s; the card is open
            if not cast("Playback", self.play).echo_free(time.monotonic()):
                self.gate.reset()
            elif self.gate.feed(level_db(mono)):
                self.voice.set()

    # -- waiting
    async def _until(self, aw) -> None:
        """Await `aw`, or raise the card's failure if that comes first."""
        task = asyncio.ensure_future(aw)
        try:
            await asyncio.wait([task, self.failed], return_when=asyncio.FIRST_COMPLETED)
        finally:
            if not task.done():
                task.cancel()
        self._check()

    async def wait_for_voice(self) -> None:
        self.gate.reset()
        self.voice.clear()
        await self._until(self.voice.wait())

    async def wait_for_voice_or_ask(self, asks: "Asks") -> tuple[bool, dict | None]:
        """Until a voice in the room or the brain asking for the room (Asks.next):
        (voiced, the ask or None). Both may come on the same tick: the dial is then
        pre-rolled (a voice), and the ask it spends is still named, so a dial that never
        reaches the brain gives it back. A card that fails meanwhile gives a taken ask
        back too: nothing was dialled for it."""
        self.gate.reset()
        self.voice.clear()
        voice = asyncio.ensure_future(self.voice.wait())
        ask = asyncio.ensure_future(asks.next())
        try:
            await self._until(asyncio.wait([voice, ask], return_when=asyncio.FIRST_COMPLETED))
        except CardError:
            if ask.done() and not ask.cancelled() and ask.exception() is None:
                asks.release(ask.result())
            raise
        finally:
            for t in (voice, ask):
                if not t.done():
                    t.cancel()
            await asyncio.gather(voice, ask, return_exceptions=True)
        voiced = voice.done() and not voice.cancelled()
        got = ask.result() if ask.done() and not ask.cancelled() else None
        return voiced, got

    async def idle_for(self, secs: float) -> None:
        await self._until(asyncio.sleep(secs))


def wake_mode() -> bool:
    """LOCAL_AUDIO_WAKE_WORDS set at all: wake words, and nothing heard without one."""
    return bool(WAKE_WORDS.strip())


def _url(awake: bool = False) -> str:
    query = {"features": ",".join(FEATURES + (WAKE_FEATURES if wake_mode() else ())),
             "client": CLIENT_ID}
    if not wake_mode():
        # Without wake words the brain counts our session as asleep (a Talk client may take
        # it) until someone speaks, and again after this long with nobody speaking.
        query["keepalive"] = f"{KEEPALIVE_SECS:g}"
    if wake_mode():
        # The phrases ride the URL (they are settings, not speech); the brain parses them.
        query["wake"] = WAKE_WORDS
        query["conversation_secs"] = f"{CONVERSATION_SECS:g}"
        if awake:
            query["awake"] = "1"
    if GATEWAY_TOKEN:
        query["token"] = GATEWAY_TOKEN
    return URL + ("&" if "?" in URL else "?") + urllib.parse.urlencode(
        query, safe=",", quote_via=urllib.parse.quote)


def _status_url() -> str:
    """/talk/status next to the /talk we dial (gateway_server.talk_status). No query:
    the token goes as a header, where uvicorn's access log does not record it."""
    parts = urllib.parse.urlsplit(URL)
    return urllib.parse.urlunsplit(("https" if parts.scheme == "wss" else "http", parts.netloc,
                                    parts.path.rstrip("/") + "/status", "", ""))


def _talk_status_sync() -> dict | None:
    headers = {"Authorization": f"Bearer {GATEWAY_TOKEN}"} if GATEWAY_TOKEN else {}
    try:
        with urllib.request.urlopen(urllib.request.Request(_status_url(), headers=headers),
                                    timeout=3) as r:
            status = json.load(r)
            return status if isinstance(status, dict) else None
    except Exception:  # noqa: BLE001 — brain down or restarting, a brain without it: unknown
        return None


def _talk_active_sync() -> bool | None:
    # "active": any session holds the engine (a call included), not just a /talk one.
    status = _talk_status_sync()
    return None if status is None else bool(status.get("active"))


# Without wake words the bridge, waiting for a voice, also dials when the brain asks for
# the room (/talk/status "wanted"): a new box going into setup mode by itself
# (first_boot.py, #457), which nobody has spoken to yet. It asks the brain this often;
# each ask is dialled once (its id), with no voice and no pre-roll.
WANTED_POLL_SECS = 3.0


def _wanted_sync() -> dict | None:
    """The brain's ask for the room (/talk/status "wanted"), or None (none, or a brain
    that cannot say or predates it)."""
    status = _talk_status_sync()
    if not status or status.get("active") or status.get("call"):
        # Someone has the box (a Talk session, a call): a dial now is refused, and the
        # refusal spoken to the room. The brain says so too; an older one may not.
        return None
    wanted = status.get("wanted")
    if isinstance(wanted, dict) and isinstance(wanted.get("id"), str) and wanted["id"]:
        return wanted
    return None


class Asks:
    """The brain's asks for the room (#457), each taken once: an ask is dialled by its id,
    so one still set when its session has ended (or was refused) is not dialled again on
    a loop; the brain makes a new one to be dialled again (first_boot.want_room). A dial
    that never reached the brain gives its ask back (release): it is dialled again once
    the brain answers. Outlives a card reopen."""

    def __init__(self, poll: float | None = None):
        self._poll = WANTED_POLL_SECS if poll is None else poll
        self._taken: set[str] = set()

    async def next(self) -> dict:
        """Until the brain asks for the room anew: the ask ({"why", "id"})."""
        while True:
            wanted = await asyncio.to_thread(_wanted_sync)
            if wanted is not None and wanted["id"] not in self._taken:
                self._taken.add(wanted["id"])
                return {"why": str(wanted.get("why") or "the brain"), "id": wanted["id"]}
            await asyncio.sleep(self._poll)

    def release(self, ask: dict) -> None:
        """The dial for `ask` never reached the brain: it may be taken again."""
        self._taken.discard(ask["id"])


async def talk_active() -> bool | None:
    """Does a /talk session hold the brain's slot? None when the brain cannot say."""
    return await asyncio.to_thread(_talk_active_sync)


def _live_sync() -> bool | None:
    """Is a conversation live anywhere on the box (Talk, a call, the room awake)? None
    when the brain cannot say. A brain without "live" is read from what it does report."""
    status = _talk_status_sync()
    if status is None:
        return None
    if "live" in status:
        return bool(status["live"])
    return bool(status.get("call") or (status.get("active") and not status.get("asleep")))


async def anything_live() -> bool | None:
    return await asyncio.to_thread(_live_sync)


async def rest_face(face: "FaceTap") -> None:
    """The face between sessions. Sleeping means the voice loop is not active anywhere
    (the user's rule): so idle -- awake -- while another session or a call is live, and
    sleeping only once the brain reports nothing live. A brain that cannot say: sleeping,
    as before."""
    if await anything_live():
        face.state("idle")
    else:
        face.sleep()


async def call_live() -> bool:
    """Is a phone call up (/talk/status "call")? A brain that cannot
    say: no -- an asleep session it then refuses says so with YIELD_CLOSE_CODE."""
    status = await asyncio.to_thread(_talk_status_sync)
    return bool(status and status.get("call"))


async def wait_out_call() -> None:
    while await call_live():
        await asyncio.sleep(BACKOFF_POLL_SECS)


class Backoff:
    """Another Talk client took the box: it is theirs while the brain reports a live
    /talk session, and for BACKOFF_SECS after it last did. A brain that cannot say
    (down, restarting) counts as none: its sessions went with it."""

    def __init__(self, secs: float | None = None, clock=time.monotonic):
        self._secs = BACKOFF_SECS if secs is None else secs
        self._clock = clock
        self._last_active = clock()  # the taker was live at the eviction itself

    def over(self, active: bool | None) -> bool:
        now = self._clock()
        if active:
            self._last_active = now
        return now - self._last_active >= self._secs

    async def wait(self) -> None:
        while not self.over(await talk_active()):
            await asyncio.sleep(BACKOFF_POLL_SECS)


async def taken_at_start() -> bool:
    """Is the box another client's when this process starts? A Talk session still live
    after START_SETTLE_SECS (see there); a brain that cannot say: no."""
    deadline = time.monotonic() + START_SETTLE_SECS
    while await talk_active():
        if time.monotonic() >= deadline:
            return True
        await asyncio.sleep(START_POLL_SECS)
    return False


def close_code(e: BaseException | None) -> int | None:
    """The code the brain closed our socket with, if that is how the session ended."""
    import websockets

    if isinstance(e, websockets.ConnectionClosed) and e.rcvd is not None:
        return e.rcvd.code
    return None


def taken(e: BaseException | None) -> bool:
    """Did the brain end the session because another client took the slot?"""
    return close_code(e) == TAKEN_CLOSE_CODE


class Ungated(RuntimeError):
    """The brain did not say it gates the room (a brain older than wake words)."""


def wake_note(m: dict) -> str:
    """The log's words for the brain's {"type": "wake"}: the wake phrase heard, or why the
    brain woke the session itself with none (a new box's setup, first_boot.py)."""
    if m.get("phrase") is None and m.get("why"):
        return f"woken for {m['why']}"
    return f'wake word "{m.get("phrase")}" heard'


class KeepAlive:
    """An awake wake-word conversation: over once nobody (user or bot) has spoken for
    KEEPALIVE_SECS."""

    def __init__(self, secs: float | None = None, clock=time.monotonic):
        self._secs = KEEPALIVE_SECS if secs is None else secs
        self._clock = clock
        self._last = clock()

    def activity(self) -> None:
        self._last = self._clock()

    def over(self, busy: bool = False) -> str | None:
        """"keepalive" once it is over, else None. `busy`: the bot is still being
        heard -- that is speech."""
        now = self._clock()
        if busy:
            self._last = now
            return None
        if now - self._last >= self._secs:
            return "keepalive"
        return None


# How often Restart looks at the speaker while it waits.
RESTART_POLL_SECS = 0.05
# A pause the brain said is on and has not said is over is believed this long: past the
# brain's own guard on a pause (barge_pause.PAUSE_GUARD_S, 8 s), so a lost "off" cannot
# hold a restart or the idle timer for good.
PAUSE_TRUST_SECS = 10.0


class Pause:
    """A barge-in pause in the brain (#255): the speaker is quiet, but the reply is not
    over -- it goes on from where it stopped. From {"type": "pause"} messages; a "clear"
    (the barge-in that cut the reply) ends it."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._since = None

    def set(self, on: bool) -> None:
        self._since = self._clock() if on else None

    @property
    def on(self) -> bool:
        return self._since is not None and self._clock() - self._since < PAUSE_TRUST_SECS


def conversation_busy(play: "Playback", face: "FaceTap", owed: dict, hold: bool,
                      pause: Pause, now: float) -> bool:
    """Whether an awake conversation is still going, for its keep-alive: the bot being
    heard (or its echo dying away), an answer owed, a call holding it, or a barge-in
    pause in its reply (#255)."""
    waiting = any(deadline > now for deadline in owed.values())
    return (play.speaking or face.voiced or waiting or hold or pause.on
            or not play.echo_free(now))


def paused(m: dict, pause: Pause, face: "FaceTap") -> None:
    """A {"type": "pause", "on": ...} message: the brain's barge-in pause began or ended
    (#255). The restart and the idle timer read it off `pause`; the face speaks again at
    its end."""
    on = bool(m.get("on"))
    pause.set(on)
    face.paused(on)


class Restart:
    """restart_session on this side: armed by the tool, it ends the session once the
    goodbye has been heard out.

    The goodbye is the model's reply to the tool result, so it is a NEW utterance
    (captions carry their TTS context id as "utterance", and are released as their words
    play). A line the model spoke before calling the tool, still playing when the result
    goes back, is not it: the goodbye can queue right behind that line, and ending at
    the gap between the two would cut it off. So: wait for an utterance that started
    after the restart was armed (up to RESTART_SPEECH_WAIT_SECS — the model may say
    nothing), then for the speaker to go quiet -- not paused for the user (Pause: the
    goodbye goes on from where it stopped, #255).

    Armed `said`, the goodbye has played already: the brain's own end_conversation, sent
    once the model's goodbye was heard out without the model calling it (goodbye.py,
    #221). There is no goodbye to come, so only the speaker going quiet is waited for --
    waiting on "a newer utterance" would keep the room listening for
    RESTART_SPEECH_WAIT_SECS after the box said it was going to sleep, and take the next
    reply, to words said meanwhile, for the goodbye."""

    def __init__(self, play: "Playback", face: FaceTap, clock=time.monotonic,
                 pause: Pause | None = None):
        self._play, self._face, self._clock = play, face, clock
        self._pause = pause
        self._seen: set = set()            # assistant utterances captioned so far
        self._before: set | None = None    # ... those seen when the restart was armed
        self.goodbye = False               # an utterance newer than that was captioned
        self.armed = asyncio.Event()
        # What the session ends for: "restart" (a fresh one at once) or "sleep"
        # (end_conversation: back to waiting for a wake word).
        self.kind = "restart"

    def arm(self, kind: str = "restart", said: bool = False) -> None:
        if self._before is None:
            self._before = set(self._seen)
            self.kind = kind
            self.goodbye = said
            self.armed.set()

    def caption(self, utterance) -> None:
        """An assistant caption (partial or final) of `utterance` arrived."""
        if utterance is None:
            return
        self._seen.add(utterance)
        if self._before is not None and utterance not in self._before:
            self.goodbye = True

    def _heard_out(self) -> bool:
        play, face = self._play, self._face
        if self._pause is not None and self._pause.on:
            return False                    # paused for the user: the goodbye goes on
        return not (play.speaking or face.voiced) and play.echo_free(self._clock())

    async def wait(self) -> None:
        await self.armed.wait()
        deadline = self._clock() + RESTART_SPEECH_WAIT_SECS
        while not self.goodbye and self._clock() < deadline:
            await asyncio.sleep(RESTART_POLL_SECS)
        while not self._heard_out():
            await asyncio.sleep(RESTART_POLL_SECS)


def client_tool(card: "Card", m: dict, restart: Restart) -> dict:
    """Perform one client_tool request from the brain (tools.py, THE TOOL CONTRACT);
    the result goes back as a tool_result for the model to speak around. Never raises:
    a request this bridge cannot carry out is an error result, not a dead session."""
    name, args = m.get("name"), m.get("args")
    try:
        if args is not None and not isinstance(args, dict):
            return {"ok": False, "error": f"{name}: args must be an object, not {args!r}"}
        args = args or {}
        if name == "set_volume":
            return card.volume.apply(args)
        if name == "restart_session":
            restart.arm()
            return {"ok": True, "note": "Now say one short goodbye; the session restarts "
                                        "with a fresh conversation once it has played."}
        if name == "end_conversation" and wake_mode():
            if m.get("said") is True:
                # The brain's own call, not the model's: the goodbye has played (#221).
                restart.arm("sleep", said=True)
                return {"ok": True, "note": "The box goes back to sleep now."}
            restart.arm("sleep")
            return {"ok": True, "note": "Now say one short goodbye; the box goes back to "
                                        "sleep once it has played."}
        return {"ok": False, "error": f"this device cannot do {name}"}
    except Exception as e:  # noqa: BLE001 — one bad request must not end the session
        logger.warning(f"client_tool {name}: {e!r}")
        return {"ok": False, "error": f"{name} failed on the device"}


async def run_session(card: Card, preroll: bool, wake: bool = False,
                      awake: bool = False) -> str | None:
    """One /talk connection over an open card. Raises DialError when the brain cannot be
    reached, CardError when the card dies; returns (or raises the socket's error) when
    the session ends — "restart" when the model asked for a fresh one, "taken" when
    another client took the slot, "busy" when the brain refused us (another
    conversation is live), "yield" when a phone call has the engine.

    `wake`: a wake-word session, opened asleep (or `awake`: restart_session's fresh
    conversation). It also ends "sleep" (end_conversation), "keepalive" (KeepAlive)
    or "stt:<reason>" (its STT could not connect)."""
    import websockets

    face, play = card.face, cast("Playback", card.play)  # the card is open (Card.open)
    try:
        ws = await websockets.connect(_url(awake=wake and awake), max_size=None, open_timeout=10)
    except Exception as e:  # noqa: BLE001 — refused, timed out, 403: all "not reachable"
        raise DialError(repr(e)) from e
    logger.info(f"connected to {URL}")
    early = list(card.preroll) if preroll else []
    card.preroll.clear()
    card.sink = asyncio.Queue(maxsize=MIC_QUEUE_CHUNKS)
    # Wake mode: None while asleep, the conversation's KeepAlive once awake.
    alive = KeepAlive() if wake and awake else None
    # Wake mode: no mic audio until the brain's hello says it gates the room.
    gated = asyncio.Event()
    if not wake:
        gated.set()
    # Answers still owed (an async consult: the brain's "working"): call_id -> deadline.
    # The conversation does not sleep on one.
    owed: dict = {}
    # On hold for a phone call (the brain's {"type": "hold"}): the conversation does not
    # sleep while it waits the call out; the brain brings it back when the call is over.
    hold = {"on": False}
    if wake and awake:
        face.woke()

    async def send_mic():
        await gated.wait()
        # The words that woke us first (they are ~1 s behind; the STT takes them as a burst).
        for chunk in early:
            await ws.send(chunk)
        while True:
            await ws.send(await cast("asyncio.Queue", card.sink).get())

    async def receive():
        nonlocal alive
        async for msg in ws:
            if isinstance(msg, bytes):
                play.push(msg, voiced=face.voiced)
                face.audio()
                if alive is not None:
                    alive.activity()
                continue
            try:
                m = json.loads(msg)
            except ValueError:
                continue
            if not isinstance(m, dict):
                continue
            kind = m.get("type")
            if kind == "clear":
                play.clear()
                face.interrupted()
                pause.set(False)
            elif kind == "pause":
                paused(m, pause, face)
            elif kind == "phonemes":
                play.phonemes(m.get("at_ms"), m.get("phonemes"))
            elif kind == "keys":
                play.keys(m.get("keys"), m.get("anchor"))
            elif kind == "typing":
                face.typing(bool(m.get("on")), m.get("first_key_ms"), bool(m.get("done")))
            elif kind == "ready":
                logger.info("session ready")
                if wake and alive is None:
                    # Our asleep session has the engine, so nothing else is live: the face
                    # may sleep now (not at the dial, which the brain may refuse).
                    face.sleep()
            elif kind == "hello":
                face.set_mood_source(m.get("face_mood"))
                if wake:
                    if m.get("wake") not in ("asleep", "awake"):
                        raise Ungated("the brain's hello does not say it gates the room")
                    gated.set()
            elif kind == "hold":
                hold["on"] = bool(m.get("on"))
                logger.info("on hold: a phone call has the box — the conversation waits"
                            if hold["on"] else "back from hold: the call is over")
                if alive is not None:
                    alive.activity()
            elif kind == "working":
                if m.get("done"):
                    owed.pop(m.get("call_id"), None)
                else:
                    try:
                        secs = float(m.get("secs") or 0)
                    except (TypeError, ValueError):
                        secs = 0.0
                    owed[m.get("call_id")] = time.monotonic() + max(0.0, min(secs, 600.0))
            elif kind == "wake" and wake:
                # The brain's wake gate heard a wake phrase (wake_gate.py). Only its name
                # is logged, never what was said around it.
                if alive is None:
                    alive = KeepAlive()
                    face.woke()
                    logger.info(wake_note(m) + " — "
                                + ("continuing the conversation" if m.get("resumed")
                                   else "a new conversation"))
                else:
                    alive.activity()
                    logger.info(wake_note(m) + " again")
            elif kind == "client_tool":
                result = client_tool(card, m, restart)
                await ws.send(json.dumps({"type": "tool_result", "call_id": m.get("call_id"),
                                          "result": result}))
            elif kind == "mood":
                face.mood(str(m.get("mood") or ""), m.get("starts"))
            elif kind == "transcript":
                role, text, final = m.get("role"), m.get("text") or "", bool(m.get("final"))
                if role == "assistant" and text.startswith(DEBUG_CHIP_PREFIXES):
                    continue
                if alive is not None and (role == "assistant" or text.strip()):
                    alive.activity()
                if role == "assistant":
                    restart.caption(m.get("utterance"))
                if role == "user":
                    face.user(text, final)
                elif role == "assistant" and face.assistant(text, final, m.get("utterance")):
                    play.mark_voiced()
                if final:
                    logger.info(f"{role}: {quoted(text)}")

    pause = Pause()
    restart = Restart(play, face, pause=pause)

    async def restart_when_heard_out():
        await restart.wait()
        logger.info("going to sleep, as asked — ending this session"
                    if restart.kind == "sleep" else
                    "restart requested — ending this session for a fresh one")

    async def keep_alive():
        # Awake wake-word conversations only: their end (see KeepAlive). And the hello's
        # deadline: a brain that has not said it gates the room is left.
        opened = time.monotonic()
        while True:
            await asyncio.sleep(KEEPALIVE_POLL_SECS)
            now = time.monotonic()
            if not gated.is_set() and now - opened >= HELLO_SECS:
                raise Ungated(f"no hello from the brain in {HELLO_SECS:g} s")
            if alive is None:
                continue
            why = alive.over(busy=conversation_busy(play, face, owed, hold["on"], pause, now))
            if why:
                logger.info(f"no speech for {KEEPALIVE_SECS:g} s — the conversation sleeps")
                return why

    restarter = asyncio.create_task(restart_when_heard_out())
    tasks = [asyncio.create_task(send_mic()), asyncio.create_task(receive()), restarter]
    sleeper = asyncio.create_task(keep_alive()) if wake else None
    if sleeper is not None:
        tasks.append(sleeper)
    try:
        done, _ = await asyncio.wait([*tasks, card.failed], return_when=asyncio.FIRST_COMPLETED)
        card._check()
        codes = [close_code(t.exception()) for t in done if not t.cancelled()]
        if TAKEN_CLOSE_CODE in codes:
            return "taken"
        if BUSY_CLOSE_CODE in codes:
            return "busy"
        if YIELD_CLOSE_CODE in codes or CALL_CLOSE_CODE in codes:
            return "yield"
        if wake:
            if any(isinstance(t.exception(), Ungated) for t in done if not t.cancelled()):
                return "ungated"
            for t in done:
                e = None if t.cancelled() else t.exception()
                if close_code(e) == STT_CLOSE_CODE:
                    # close_code said 4003: e is the socket's close, reason in hand
                    # (close_code); the checker needs it said.
                    closed = cast("websockets.exceptions.ConnectionClosed", e)
                    # close_code's check had rcvd in hand, too; the checker needs it said
                    reason = closed.rcvd.reason if closed.rcvd else None
                    return f"stt:{reason or 'unavailable'}"
            if sleeper is not None and sleeper in done:
                return sleeper.result()
        for t in done:
            t.result()
        if restarter in done:
            return "sleep" if restart.kind == "sleep" else "restart"
        return None
    finally:
        card.sink = None
        play.end_stream()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await ws.close()
        face.ended()


class WakeState:
    """What a wake-word bridge carries from one session (and one card) to the next."""

    def __init__(self, backoff: "Backoff | None" = None):
        self.backoff = backoff     # another Talk client has the box (#95)
        self.restart = False       # restart_session: the next dial is awake -- ONCE
        self.wait = RETRY_SECS     # backoff for a brain or STT that will not take us


async def run_wake_sessions(card: Card, st: WakeState) -> None:
    """Wake words: an asleep session on the open card, again and again; forever, or
    until the card fails (CardError). Fail closed: whatever goes wrong, the bridge is
    deaf until a session is up again -- it never listens without its wake words."""
    face = card.face
    while True:
        if st.backoff is not None:
            await card._until(st.backoff.wait())
            st.backoff = None
            logger.info(f"no other Talk session for {BACKOFF_SECS:g} s — back-off over, "
                        "asleep again")
        # One-shot: whatever this dial does -- a session, a DialError, a CardError --
        # the next one is asleep, so nothing reopens the room without a wake word.
        awake, st.restart = st.restart, False
        opened = time.monotonic()
        try:
            ended = await run_session(card, preroll=False, wake=True, awake=awake)
        except DialError as e:
            logger.warning(f"brain not reachable ({e}) — not listening; retrying in {st.wait:g} s")
            face.sleep()  # a brain that cannot be reached: nothing to say otherwise
            await card.idle_for(st.wait)
            st.wait = min(st.wait * 2, RETRY_MAX_SECS)
            continue
        except CardError:
            raise
        except Exception as e:  # noqa: BLE001 — the socket broke: as good as ended
            logger.warning(f"session ended ({e!r})")
            ended = None
        if ended in ("yield", "taken", "busy"):
            # Another session or a call has the box: awake (idle) while it lasts; the
            # face sleeps once our next asleep session is up (run_session, "ready").
            face.state("idle")
        else:
            await rest_face(face)
        if ended == "restart":
            st.restart = True
            st.wait = RETRY_SECS
            continue
        if ended in ("taken", "busy") and BACKOFF_SECS > 0:
            st.backoff = Backoff()
            logger.info(("session taken by another Talk client" if ended == "taken" else
                         "refused: another conversation has the box")
                        + " — backing off (asleep, no wake) until no session has been live "
                        f"for {BACKOFF_SECS:g} s")
            continue
        if ended == "busy":
            # No back-off configured, but a refusal is not to be redialled at once: the
            # brain would only refuse again.
            logger.info(f"refused: another conversation has the box — retrying in {st.wait:g} s")
            await card.idle_for(st.wait)
            st.wait = min(st.wait * 2, RETRY_MAX_SECS)
            continue
        if ended == "yield":
            logger.info("a phone call needs the speech engine — not listening until it ends")
            await card._until(wait_out_call())
            logger.info("the phone call is over — asleep again")
            continue
        if ended == "ungated":
            logger.error("the brain does not gate wake words (a release older than this "
                         "bridge?) — not listening, so the room is not sent to it; retrying "
                         f"in {st.wait:g} s")
            await card.idle_for(st.wait)
            st.wait = min(st.wait * 2, RETRY_MAX_SECS)
            continue
        if ended and ended.startswith("stt:"):
            logger.warning(f"speech recognition {ended[4:]} — not listening; retrying in "
                           f"{st.wait:g} s")
            await card.idle_for(st.wait)
            st.wait = min(st.wait * 2, RETRY_MAX_SECS)
            continue
        if ended in ("sleep", "keepalive"):
            st.wait = RETRY_SECS
            continue
        # The brain ended it (a restart of its own, an error): open the next one, but
        # not in a tight loop against a brain that keeps refusing.
        if time.monotonic() - opened < SHORT_SESSION_SECS:
            logger.warning(f"session ended at once — retrying in {st.wait:g} s")
            await card.idle_for(st.wait)
            st.wait = min(st.wait * 2, RETRY_MAX_SECS)
        else:
            st.wait = RETRY_SECS


def echo_control() -> "xvf_echo.EchoSuppression | None":
    """The mic chip's tuning (xvf_echo.py): a fixed gain and the suppression that lets
    the user through over the bot; None with LOCAL_AUDIO_ECHO_CONTROL off, or when the
    bridge captures a channel other than 0. The chip's AGC and suppressor act on channel
    0, its post-processed conversation mix (DUPLEX was measured there): a bridge on
    channel 1 would change what it does not hear."""
    echo = xvf_echo.EchoSuppression()
    if not echo.enabled:
        return None
    if CAPTURE_CHANNEL != 0:
        logger.info(f"mic echo: the chip's echo suppression is left as it is: the bridge "
                    f"captures channel {CAPTURE_CHANNEL} (LOCAL_AUDIO_CAPTURE_CHANNEL), and the "
                    "suppressor and AGC act on channel 0")
        return None
    return echo


def _alsa_card_name(device: str) -> str | None:
    """The `amixer -c` name for DEVICE ('hw:CARD=Array,DEV=0' -> 'Array').

    None for anything the regex can't name a card by: the pin below is worth
    exactly one guess, never a wrong card's controls.
    """
    m = re.search(r"CARD=([^,]+)", device or "")
    return m.group(1) if m else None


async def ensure_hardware_pcm_max(card: str | None) -> None:
    """Pin the card's hardware playback to true max (teaport#507).

    A fresh XVF3800 boots PCM at 40/60, -20 dB: the bridge's own volume is
    software gain ON TOP of that, so the owner's 100% was quiet by 20 dB on
    every fresh image. Idempotent; re-run on card reopen; a missing card or
    a failed amixer is a log line, never a bridge death (the box must come
    up talking even mid-reflash).
    """
    if not card:
        return
    for ctrl in ("PCM,0", "PCM,1"):
        try:
            p = await _spawn("amixer", "-c", card, "sset", ctrl, "100%",
                             stdout=asyncio.subprocess.DEVNULL,
                             stderr=asyncio.subprocess.DEVNULL)
            rc = await p.wait()
        except Exception as exc:  # noqa: BLE001 - volume is best effort
            logger.warning(f"hardware volume: could not pin {ctrl} on {card}: {exc}")
            return
        if rc != 0:
            logger.warning(f"hardware volume: amixer could not pin {ctrl} on {card} (exit {rc})")
            return
    logger.info(f"hardware volume: {card} PCM pinned to 100% (0 dB)")


async def run_bridge() -> None:
    """Open the card, dial, and after every session wait for a voice (or, with wake
    words, hold an asleep session: run_wake_sessions); forever."""
    face = FaceTap()
    face.state("idle")
    volume = Volume()
    logger.info(f"volume: {volume.percent}%")
    # The card's own playback level is a separate lever from the software gain
    # above: pin it to true max once, and again on every reopen (teaport#507).
    pcm_card = _alsa_card_name(DEVICE)
    await ensure_hardware_pcm_max(pcm_card)
    # Outlives a card reopen: what it knows of the chip is the chip's, not the card's.
    echo = echo_control()
    connect_now = True  # the first session dials at once (and is greeted)
    backoff = None  # another client took the box: a Backoff to wait out (kept across card reopens)
    card_wait = dial_wait = RETRY_SECS
    asks = Asks()  # the brain's asks for the room, each dialled once (#457)
    if BACKOFF_SECS > 0 and await taken_at_start():
        # A restart (a crash, the config page) must not evict a session in use either.
        connect_now, backoff = False, Backoff()
        logger.info("a Talk session is live at start — backing off (no voice wake) until "
                    f"no Talk session has been live for {BACKOFF_SECS:g} s")
    wake = WakeState(backoff) if wake_mode() else None
    if wake is not None:
        phrases = wake_phrases(WAKE_WORDS)
        logger.info(f"wake words: {', '.join(phrases) or 'NONE usable'} (keep-alive "
                    f"{KEEPALIVE_SECS:g} s, "
                    f"conversation kept {CONVERSATION_SECS:g} s)")
        if not phrases:
            logger.warning(f"LOCAL_AUDIO_WAKE_WORDS={WAKE_WORDS!r} holds no word to listen "
                           "for: the box will never wake (set it empty to listen without one)")
        await rest_face(face)
    seen_at = None  # when the card was last seen plugged in; None: not this run (#563)
    try:
        while True:
            card = Card(face, volume=volume, echo=echo)
            await ensure_hardware_pcm_max(pcm_card)  # a reopen re-pins (#507)
            seen = card_present(card.device)
            if seen:
                seen_at = time.monotonic()
            try:
                await card.open()
                seen = True
                logger.info(f"card ready: {card.device}")
                if wake is not None:
                    await run_wake_sessions(card, wake)
                while True:
                    if backoff is not None:
                        await card._until(backoff.wait())
                        backoff = None
                        logger.info(f"no other Talk session for {BACKOFF_SECS:g} s — "
                                    "back-off over, waiting for voice")
                    voiced, asked = False, None
                    if not connect_now:
                        # Or the brain asks for the room: a new box going into setup mode
                        # by itself (#457), which nobody would ever have spoken to.
                        voiced, asked = await card.wait_for_voice_or_ask(asks)
                        logger.info("voice detected — connecting" if voiced else
                                    # no voice: the brain's ask, why in hand, is here
                                    f"the brain asks for the room "
                                    f"({cast(dict, asked)['why']}) — connecting")
                    try:
                        ended = await run_session(card, preroll=voiced)
                        if ended == "restart":
                            # Dial straight back: a fresh context and a greeting, no voice wait.
                            connect_now = True
                            card_wait = dial_wait = RETRY_SECS
                            continue
                        if ended in ("taken", "busy") and BACKOFF_SECS > 0:
                            backoff = Backoff()
                            logger.info(("session taken by another Talk client"
                                         if ended == "taken" else
                                         "refused: another conversation has the box")
                                        + " — backing off (no voice wake) until no session "
                                        f"has been live for {BACKOFF_SECS:g} s")
                        elif ended == "yield":
                            logger.info("a phone call has the speech engine — not listening "
                                        "until it ends")
                            await card._until(wait_out_call())
                            logger.info("the phone call is over — waiting for voice")
                        else:
                            logger.info("session ended — waiting for voice")
                    except DialError as e:
                        if connect_now:
                            logger.warning(f"brain not reachable ({e}) — retrying in {dial_wait:g} s")
                            await card.idle_for(dial_wait)
                            dial_wait = min(dial_wait * 2, RETRY_MAX_SECS)
                        elif asked is not None:
                            # The ask never reached the brain: give it back, to be dialled
                            # once the brain answers -- not in a tight loop meanwhile.
                            asks.release(asked)
                            logger.warning(f"brain not reachable ({e}) — its ask stands; "
                                           f"waiting {dial_wait:g} s")
                            await card.idle_for(dial_wait)
                            dial_wait = min(dial_wait * 2, RETRY_MAX_SECS)
                        else:
                            logger.warning(f"brain not reachable ({e}) — waiting for voice")
                        continue
                    except CardError:
                        raise
                    except Exception as e:  # noqa: BLE001 — the socket broke: as good as ended
                        logger.warning(f"session ended ({e!r}) — waiting for voice")
                    connect_now = False
                    card_wait = dial_wait = RETRY_SECS  # a good session
            except CardError as e:
                logger.warning(f"sound card {card.device}: {e} — retrying in {card_wait:g} s "
                               "(sooner if it is unplugged and plugged back in)")
            finally:
                await card.close()
            if seen:
                # There when this turn began, or opened: counted as there until it
                # failed just now, wherever in the turn it went (a blink in open()).
                seen_at = time.monotonic()
            # Not there when this turn began and never opened: if it is there now, it
            # was plugged in during the turn (a failing open()), a replug.
            early, seen_at = await wait_for_card(card.device, card_wait, seen_at,
                                                 gone=not seen)
            if early:
                logger.info(f"sound card {card.device} plugged in — retrying now")
                card_wait = RETRY_SECS
            else:
                card_wait = min(card_wait * 2, RETRY_MAX_SECS)
    finally:
        face.ended()


async def main() -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for s in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(s, stop.set)
    wake = "wake words" if wake_mode() else f"wake={WAKE_DB:g} dBFS"
    logger.info(f"local audio bridge: device={DEVICE} channel={CAPTURE_CHANNEL} {wake} url={URL}")
    bridge = asyncio.create_task(run_bridge())
    stopper = asyncio.create_task(stop.wait())
    await asyncio.wait({bridge, stopper}, return_when=asyncio.FIRST_COMPLETED)
    stopper.cancel()
    # The bridge's own failure is raised, as `await bridge` did; a stop of this task is
    # never eaten on the way (tasks.py).
    ended = (await cancel_and_wait(bridge) if not bridge.done()
             else None if bridge.cancelled() else bridge.exception())
    if ended is not None:
        raise ended


if __name__ == "__main__":
    conversation_log.install(level="INFO")
    asyncio.run(main())
