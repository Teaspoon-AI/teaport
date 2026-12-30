#
# teaport — OpenClaw gateway-relay voice server
#
# The Pipecat voice brain (engine STT -> LLM -> engine TTS, with the heard-grounding
# TranscriptLedger + HeardContextCorrector) behind a plain WebSocket that the
# OpenClaw `teaport` realtime-voice provider plugin connects to.
#
#   OpenClaw Talk client --talk.session.appendAudio--> gateway --RealtimeVoiceBridge-->
#       teaport plugin --WS /talk--> THIS server (STT/LLM/TTS + barge-in grounding)
#       --WS /talk--> plugin.onAudio --talk.event--> Talk client
#
# OpenClaw drives the plugin as a bridge-only provider over transport
# "gateway-relay": it pumps the user's PCM16/24k mic audio in via bridge.sendAudio()
# and relays our audio/clear/transcript back out. Pipecat owns the whole brain
# (STT+LLM+TTS+tools) and, crucially, the heard-grounded barge-in this project is
# built around; OpenClaw is just the multi-surface front-end.
#
# Audio is PCM16 mono 24 kHz both ways (the relay fixes this format); the STT
# service resamples to the STT's 16 kHz. the engine TTS provides per-word
# playout timestamps, the sharpest heard-grounding.
#
# The brain itself — pipeline, tools, greeting — lives in agent_session.py, shared with
# the SIP front-end (sip_server.py); who may hold the engine's one STT slot is the
# session arbiter's (session_arbiter.py). This module is just the OpenClaw WebSocket
# transport + FastAPI plumbing around them.
#
# Usage:  teaport-brain [--host ADDR[,ADDR...]] [--port 7861]
#   --host defaults to BRAIN_LISTEN (127.0.0.1: the box alone, #477).
#   Requires the engine reachable at TEAPORT_URL (default ws://127.0.0.1:8000).
#
import argparse
import asyncio
import ipaddress
import json
import logging
import re
import socket
import sys
import time
from contextlib import asynccontextmanager
from typing import cast

import uvicorn
from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import JSONResponse
from loguru import logger
from starlette.websockets import WebSocketState

from pipecat.frames.frames import (
    OutputTransportMessageUrgentFrame,
)
from pipecat.workers.runner import WorkerRunner
from pipecat.transports.websocket.fastapi import FastAPIWebsocketParams

from teaport_brain.agent_session import HoldKeepAliveFrame, build_agent_session
from teaport_brain.call_prompt import CallPrompt
from teaport_brain.client_notes import ClientNotes
from teaport_brain import agent_backend, audio_dump, barge_pause, config_ui, display, reply_hold, sdnotify, wake_gate, xvf_led
from teaport_brain import agent_key, agent_ready, ai_account, conversation_log, credit, first_boot, host_context
from teaport_brain import box_voice, openrouter_connect, pairing, settings_access, wifi_voice
from teaport_brain import browser_idle, run_control, updates
from teaport_brain import sip_server
from teaport_brain.tasks import cancel_and_wait
from teaport_brain import session_arbiter as arb
from teaport_brain import thinking_sound
from teaport_brain.talk_transport import TalkWebsocketTransport
from teaport_brain.gateway_serializer import (
    PIPELINE_SAMPLE_RATE,
    RELAY_SAMPLE_RATE,
    TeaportGatewaySerializer,
)
from teaport_brain.captions import sends_every_final
from teaport_brain.engine_tts import pacing_status, prefetch_served_voices
from teaport_brain import mood_tag
from teaport_brain.tools import parse_client_features
from teaport_brain.memory_hygiene import freeze_startup_objects, turn_reclaim
from teaport_brain.services import (answers_status, make_tts, prime_model_dns,
                                    warm_first_use_imports)
from teaport_brain.settings import setting
from teaport_brain.stt import engine_seen as stt_engine_seen

LISTEN_PORT = setting("GATEWAY_PORT")
# Shared secret for /talk. A client must present it as ?token=<value> on the WebSocket
# URL (the teaport-realtime plugin sends its TEAPORT_GATEWAY_TOKEN env / provider-config
# token); a missing or wrong token is rejected BEFORE the pipeline — and before the
# session arbiter — runs. Without one, anyone who could reach this port would get a full
# agent session (memory read/write tools included) and could replace a client's session
# by claiming its ?client= id -- a page in the agent's own browser included, which
# reaches 127.0.0.1 -- so the brain refuses to start without it (#477), unless
# TEAPORT_ALLOW_NO_AUTH says it is open on purpose (a developer's).
GATEWAY_TOKEN = cast(str, setting("GATEWAY_TOKEN"))  # a secret row: str (config_schema.toml)
# The exit status of a start refused for its configuration (sysexits EX_CONFIG): the
# unit's RestartPreventExitStatus, so systemd shows one failure, not a restart loop.
EXIT_CONFIG = 78
# Where the brain listens (#477). Every client is on the box: the room's bridge, the
# plugin, Caddy, the CLI, all at 127.0.0.1. NemoClaw's sandbox is the one exception: it
# reaches the host over the docker bridge (install.sh writes its address here).
LISTEN = cast(str, setting("BRAIN_LISTEN"))  # a string row: str (config_schema.toml)
# IP_FREEBIND / IPV6_FREEBIND (Linux; the socket module has no names for them): bind an
# address no interface holds yet. The docker bridge appears after the brain starts, at
# docker's own pace; bound this way the brain needs no order and no retry for it.
_IP_FREEBIND, _IPV6_FREEBIND = 15, 78
# The close codes a /talk session ends with when the session arbiter (session_arbiter.py)
# decides; 4000-4999 is the private range. Every other end — the session's own end, the
# idle timeout, a brain shutdown — closes with 1000 or drops the socket. Clients that
# do not know a code see a plain close. The local audio bridge (local_audio.py) acts on
# each; it keeps its own copies, since importing these would pull Pipecat into it.
#
# The slot went to another session by the policy: the same client reconnected (it
# replaces its own session), or this was a sleeping room mic and a Talk session took it.
TAKEN_CLOSE_CODE = 4001
TAKEN_CLOSE_REASON = "taken by another Talk session"
REPLACED_CLOSE_REASON = "replaced by the same client's new session"
REAPED_CLOSE_REASON = "the client stopped sending"
# The mic path's asleep session (wake words, wake_gate.py) closed, or refused, for a phone
# call: the call outranks the room, and the engine has one STT slot. The bridge stays off
# until the brain reports no call (/talk/status "call").
YIELD_CLOSE_CODE = 4002
YIELD_CLOSE_REASON = "a phone call needs the speech engine"
# A wake session whose STT could not connect (the reason: "busy" or "unavailable"). It
# ends quietly -- a box asleep in a room says nothing -- and the bridge stays deaf and
# retries, never falling back to listening without its wake words.
STT_CLOSE_CODE = 4003
# Refused: another conversation is live (the reason says which kind:
# session_arbiter.Refusal.reason). A client that asked to talk heard the busy line first.
BUSY_CLOSE_CODE = 4004
# A live Talk session ended because a phone call came in; its user heard why first.
CALL_CLOSE_CODE = 4005
CALL_CLOSE_REASON = "a phone call came in"
# A room mic without wake words counts as asleep again once nobody has spoken for this
# long (the bridge sends its own LOCAL_AUDIO_KEEPALIVE_SECS as ?keepalive=).
ROOM_KEEPALIVE_SECS = 45.0
# How long a Talk session a call ends may take to say so before it is closed anyway.
CALL_LINE_MAX_SECS = 8.0
# How long a Talk connection that announced ?session_config=1 may take to send that frame
# before the session is built without it. The plugin sends it in its socket's open
# handler, ahead of any audio, so it is normally in the socket's buffer by the time the
# brain looks; this only bounds a plugin that broke its promise.
SESSION_CONFIG_WAIT_SECS = 2.0
# Set whenever the session arbiter's holder changes, so the busy lamp follows a call's
# start and end at once (_busy_lamp). Made by the lamp's own task, on the loop that
# waits on it.
_lamp_wake: asyncio.Event | None = None
LAMP_POLL_SECS = 1.0    # during a call: how soon a re-enumerated ring is lit again
LAMP_RETRY_SECS = 15.0  # after a failed write (logged once in xvf_led)


def call_live() -> bool:
    return arb.ARBITER.call_live()


async def _busy_lamp() -> None:
    """The XVF3800's LED ring as the phone's busy lamp (xvf_led.py): breathing red while
    a call rings (the SIP front-end's face, sip_server.CALL_FACE: until it is answered),
    solid red while a call holds the engine and is not ringing (call_live, the session
    arbiter's call claim), the
    room's own effect otherwise -- however the call ended: hung up, torn down with the SIP
    front-end, this brain stopping (the finally, after the SIP teardown:
    _ReadyServer.shutdown) or dying (the first pass of the next one restores the ring from
    xvf_led's marker). It follows those two and nothing else, woken by their changes, so
    this is the one place the lamp is driven from. During a call it asks every pass, not
    only on a change: busy() is idempotent, and a ring that re-enumerated mid-call (a
    replug, a reset) comes back unlit."""
    global _lamp_wake
    _lamp_wake = wake = asyncio.Event()
    face = sip_server.CALL_FACE
    arb.ARBITER.listeners.append(wake.set)  # sync, on this loop (SessionArbiter._set_holder)
    face.listeners.append(wake.set)         # likewise (sip_server's handlers, on this loop)
    # "unknown": the first pass sets the ring whatever it is (a dead brain's red goes).
    shown, retry_at = "unknown", 0.0
    try:
        while True:
            # Ringing first: a call the brain answers rings for a couple of seconds
            # after it has the engine (sip_server's ring head start).
            want = ("ringing" if face.state == display.RINGING else
                    "busy" if call_live() else None)
            if (want or want != shown) and time.monotonic() >= retry_at:
                # Off the loop: a few ms of USB, up to xvf_led.TIMEOUT_MS on a wedged device.
                if await asyncio.to_thread(xvf_led.busy, want is not None,
                                           ringing=want == "ringing"):
                    shown = want
                else:
                    retry_at = time.monotonic() + LAMP_RETRY_SECS
            try:
                await asyncio.wait_for(wake.wait(), LAMP_POLL_SECS)
            except asyncio.TimeoutError:
                pass
            wake.clear()
    finally:
        arb.ARBITER.listeners.remove(wake.set)
        face.listeners.remove(wake.set)
        _lamp_wake = None
        await asyncio.to_thread(xvf_led.busy, False)  # a no-op unless it is lit


def _close_with(websocket, code: int, reason: str) -> None:
    """Make the transport's own close of `websocket` (pipecat closes it as the ending
    pipeline is cancelled, with no code) send `code`. Closing it here instead would race
    that close: the second one raises in starlette."""
    close = websocket.close

    async def close_coded(*_args, **_kwargs):
        await close(code=code, reason=reason)

    websocket.close = close_coded


async def _greet_as_response(websocket, session) -> asyncio.Task:
    """Greet a Talk client as one framed response: start, the greeting, then done once it
    is over. The greeting is said at connect, before the client's mic has sent
    anything, so OpenClaw's relay may have no turn to put it in yet, and it fails the
    session on output nobody owns ("Realtime provider output has no live response owner";
    plugin/provider.js, _onResponseMarker) -- as it did for the iPhone app, whose mic
    starts after the greeting, while the dashboard's started first and hid it. Framed the
    way the busy line is (_refuse); a start with no output yet is safe either way, since
    the relay then gives the response the turn the mic opened, or a turn of its own.
    Returns the task that sends the done, for a caller that must wait it out; it is
    cancelled when the client leaves (on_client_disconnected)."""
    await websocket.send_text(json.dumps({"type": "response", "state": "start"}))
    await session.greet()
    gate = session.followup_gate

    async def over():
        # Activity started by the greeting, then a debounced quiet window after it, not
        # the first idle moment: a failed completion speaks its error line just after
        # the reply ends (LLMErrorSpeaker), and a done before it would leave that line
        # with no owner. "Over" is sent, not played: the transport sends ahead of real
        # time, which is all the relay's rule needs (it judges output as it arrives).
        await gate.wait_until_delivered()
        while not await gate.wait_until_idle(GREETING_DONE_MAX_SECS):
            pass

    async def done():
        try:
            # Bounded: a gate whose session was torn down mid-greeting may never go idle
            # again (a cancel sends no bot-stopped), and this task holds the session.
            await asyncio.wait_for(over(), GREETING_DONE_MAX_SECS)
        except asyncio.TimeoutError:
            logger.info("greeting: no quiet window in time -- closing its response anyway")
        try:
            await websocket.send_text(json.dumps({"type": "response", "state": "done"}))
        except Exception as e:  # noqa: BLE001 -- the client left first
            logger.debug(f"greeting done not delivered: {e!r}")

    task = asyncio.create_task(done())
    _GREETINGS.add(task)        # held until it ends: the loop keeps only a weak reference
    task.add_done_callback(_GREETINGS.discard)
    return task


_GREETINGS: set[asyncio.Task] = set()
# The longest a greeting's response stays open: well past any greeting (a sentence or two),
# so it only ends one whose session can no longer say it is over.
GREETING_DONE_MAX_SECS = 60.0


async def _refuse(websocket, refusal: arb.Refusal, *, speak: bool, room: bool,
                  voice: str | None = None, language: str | None = None) -> None:
    """End a /talk connection the arbiter refused. Nothing was built for it: no STT, no
    pipeline. A client that asked to talk sees the busy line's caption at once and hears
    it (synthesized once per voice, session_arbiter.busy_line_audio) before the close; a
    sleeping room mic, which asked nothing, is closed at once. The code: YIELD for the
    room during a call (the bridge waits the call out), BUSY otherwise (it backs off)."""
    code = YIELD_CLOSE_CODE if room and refusal.holder == arb.CALL else BUSY_CLOSE_CODE
    reason = YIELD_CLOSE_REASON if code == YIELD_CLOSE_CODE else refusal.reason
    if speak:
        try:
            line = arb.busy_line(refusal.holder, getattr(arb.tts_for(voice, language),
                                                         "espeak_language", None))
            # Framed as a response of its own: it comes before any mic audio, so the
            # client's side may have no turn to put it in yet, and OpenClaw's relay fails
            # a session on output nobody owns (plugin/provider.js, _onResponseMarker).
            await websocket.send_text(json.dumps({"type": "response", "state": "start"}))
            await websocket.send_text(json.dumps(
                {"type": "transcript", "role": "assistant", "text": line, "final": True,
                 "utterance": "busy"}))
            _line, pcm = await arb.busy_line_audio(refusal.holder, voice, language)
            if pcm:
                await websocket.send_bytes(pcm)
                # Played out before the close: a client may drop what it has not played.
                await asyncio.sleep(len(pcm) / (2 * RELAY_SAMPLE_RATE) + 0.5)
            await websocket.send_text(json.dumps({"type": "response", "state": "done"}))
        except Exception as e:  # noqa: BLE001 — the client left first
            logger.debug(f"busy line not delivered: {e!r}")
    try:
        await websocket.close(code=code, reason=reason)
    except Exception:  # noqa: BLE001 — already closed
        pass


async def _read_session_config(websocket) -> host_context.HostContext | None | bool:
    """The session_config frame a Talk connection promised with ?session_config=1: its
    HostContext, None when it did not come as promised (late, not a session_config, not
    JSON, audio), or False when the client left while the brain waited. Read straight off
    the socket, before the transport exists, so the pipeline never sees it; a frame that
    comes after the wait reaches the serializer, which ignores a type it does not know."""
    try:
        msg = await asyncio.wait_for(websocket.receive(), SESSION_CONFIG_WAIT_SECS)
    except asyncio.TimeoutError:
        logger.warning(f"no session_config within {SESSION_CONFIG_WAIT_SECS:g}s although "
                       "the client announced one — building without host instructions")
        return None
    if msg.get("type") == "websocket.disconnect":
        return False
    text = msg.get("text")
    if text is None:
        # Audio first: the plugin broke the frame-first promise. That chunk (a few ms of
        # the user's microphone) is lost; the session goes on.
        logger.warning("session_config announced but the first frame was audio — building "
                       "without host instructions")
        return None
    try:
        host = host_context.from_frame(json.loads(text))
    except (json.JSONDecodeError, TypeError):
        host = None
    if host is None:
        logger.warning("session_config announced but the first frame was not one — building "
                       "without host instructions")
    return host


def _qp_float(value, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def wake_gate_for(qp, features) -> "wake_gate.WakeGate | None":
    """The session's wake gate from its query (?wake=, ?awake=, ?conversation_secs=), or
    None without ?wake= or ?wake_by_voice=1. ?wake_by_voice=1 (the bridge with
    LOCAL_AUDIO_WAKE_WORDS unset, #558): the phrase of the language the session's voice
    speaks, picked now -- the box's voice as it is at this dial (TTS_VOICE, which Wi-Fi
    setup may have set since the bridge started), or the session's own (?voice=).
    Only the room (?features=local) shares the mic conversation, and only its wake waits
    for OpenClaw after a boot (agent_ready.py)."""
    by_voice = qp.get("wake") is None and qp.get("wake_by_voice") == "1"
    if qp.get("wake") is None and not by_voice:
        return None
    room = "local" in features
    phrases = (wake_gate.voice_phrases(qp.get("voice") or setting("TTS_VOICE"),
                                       qp.get("language") or setting("TTS_LANGUAGE"))
               if by_voice else wake_gate.parse_phrases(qp.get("wake") or ""))
    return wake_gate.WakeGate(
        phrases, asleep=qp.get("awake") != "1",
        conversation_secs=_qp_float(qp.get("conversation_secs"), 7200.0),
        store=wake_gate.MIC if room else wake_gate.MicConversation(),
        ready=agent_ready.READY if room else None, by_voice=by_voice)


async def run_relay_bot(websocket: WebSocket):
    # OpenClaw selects the TTS voice/language per session: the teaport provider forwards
    # talk.realtime.providers.teaport.{voice,language} as WS URL query params. A
    # voice's prefix implies its language (ef_*→Spanish, …), so `voice` alone is enough;
    # `language` can override the phonemizer. Missing/unknown → defaults (af_heart/en-us).
    # `captions` is the caption protocol the plugin speaks (captions.sends_every_final).
    qp = websocket.query_params
    features = parse_client_features(qp.get("features"))
    # The mic path's wake words (?wake=, the local audio bridge; wake_gate.py): the
    # session opens asleep, and nothing it hears goes anywhere before one is said.
    # ?awake=1 is restart_session's fresh conversation, awake from the start. Only a
    # client at the box (?features=local) keeps its conversation between sessions; any
    # other gets a store of its own, so no client is ever handed another's context.
    awake = qp.get("awake") == "1"
    gate = wake_gate_for(qp, features)
    # Who is asking for the engine (session_arbiter.py): the box's own mic (?features=
    # local, the local audio bridge) is the room, any other client a Talk session, and
    # ?client= is the id it keeps across its own reconnects. A room session is asleep
    # while its wake gate is; without wake words, while nobody in the room has spoken yet
    # and again once nobody (user or bot) has for the bridge's keep-alive (?keepalive=,
    # its LOCAL_AUDIO_KEEPALIVE_SECS) -- the bridge greets an empty room at start, and
    # that must not hold the box against a Talk client for the idle timeout.
    room = "local" in features
    if room:
        first_boot.room_dialled()  # a room mic is there, whatever comes of this dial
    client = (qp.get("client") or "").strip()[:128] or None
    keepalive = _qp_float(qp.get("keepalive"), ROOM_KEEPALIVE_SECS)
    # The plugin (and only it) announces run control; only its notes may be OpenClaw's.
    run_controlled = qp.get("run_control") == run_control.PROTOCOL
    serializer = TeaportGatewaySerializer(host_notes=run_controlled)
    session_holder: dict = {}

    def asleep() -> bool:
        return session_asleep(session_holder.get("s"), gate, room=room, keepalive=keepalive)

    # A call during this conversation asks it first (session_arbiter PROMPT, issue #111):
    # the session's CallPrompt puts the question and, on a yes, the hold. A session
    # without one (answer_phone_call switched off) cannot be asked.
    def prompt():
        # The arbiter asks/holds/resumes only once can_ask() has passed (below): the
        # session has its CallPrompt then, so it is not None here.
        return cast(CallPrompt, getattr(session_holder.get("s"), "call_prompt", None))

    async def ask(call):
        return await prompt().ask(call.caller)

    async def hold():
        await prompt().hold()

    async def resume():
        await prompt().resume()

    claim = arb.Claim(
        arb.ROOM if room else arb.TALK, client=client,
        label=("room mic" if room else "Talk session") + (f" ({client})" if client else ""),
        asleep=asleep,
        gone=lambda: _client_gone(websocket, serializer),
        end=lambda why: _end_for(websocket, session_holder.get("s"), why, room=room,
                                 asleep=asleep()),
        ask=ask, can_ask=lambda: session_can_be_asked(session_holder.get("s")), hold=hold,
        resume=resume)
    # A sleeping wake-word room asked nothing; a dial without wake words is a voice in the
    # room, and is told.
    speak_refusal = not (gate is not None and gate.asleep)
    refusal = arb.ARBITER.would_refuse(claim)
    if refusal is not None:
        await _refuse(websocket, refusal, speak=speak_refusal, room=room,
                      voice=qp.get("voice"), language=qp.get("language"))
        return
    # What OpenClaw tells this voice session (host_context.py) is in hand BEFORE
    # build_agent_session: its instructions start the system prompt, and its consult
    # schema is the one the model gets. So the order is read, build, hello. The hello
    # carries the session's note limits, so it cannot go before the build, and the build
    # cannot go before the context; what its early send is for -- going out before the
    # arbiter's grant and the pipeline start, the waits that could hold it past the
    # client's deadline -- is kept.
    #   Talk: the session_config frame the plugin sends in its open handler, ahead of any
    #     audio, when it announces ?session_config=1, so normally already buffered;
    #     SESSION_CONFIG_WAIT_SECS bounds it well inside the plugin's 15 s wait for the
    #     hello (plugin/context.js). Without the flag nothing is waited for.
    #   everyone else -- the room mic, the Discord bridge (?client=discord), a plugin
    #     before #230 -- sends no frame: the plugin's voice-context route on the gateway
    #     (host_context.fetch: loopback, milliseconds, bounded by its FETCH_TIMEOUT_S), the
    #     agent paragraph and profile the phone gets too, under the front end's name
    #     ("discord", any other client "talk": host_context.front_end_of). A
    #     gateway not up yet is asked again for as long as the session can wait: a few
    #     seconds for a wake session opening asleep, about two for anyone else
    #     (host_context.PATIENCE_*). The room's bridge sends no mic audio until the hello,
    #     so nothing is lost meanwhile.
    # A refused connection never gets here.
    if qp.get("session_config") == host_context.PROTOCOL and not room:
        host = await _read_session_config(websocket)
        if host is False:
            logger.info("Talk client left before its session_config arrived")
            return
    else:
        host = await host_context.fetch(
            "room" if room else host_context.front_end_of(client),
            patience=(host_context.PATIENCE_ASLEEP_S if gate is not None and gate.asleep
                      else host_context.PATIENCE_S))
    if gate is not None and awake:
        gate.store.clear()  # a fresh conversation, by request
    # Pipecat's websocket transport with a playout pause (talk_transport.py), so a
    # barge-in stops the voice at the caller's first syllable here as on the phone.
    transport = TalkWebsocketTransport(
        websocket=websocket,
        # On Talk and in the room each by its own switch (barge_pause.talk_pauses):
        # pipecat's own output when off.
        pausable=barge_pause.talk_pauses(room),
        params=FastAPIWebsocketParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            audio_in_sample_rate=PIPELINE_SAMPLE_RATE,
            audio_out_sample_rate=RELAY_SAMPLE_RATE,
            add_wav_header=False,
            serializer=serializer,
        ),
    )
    # The caller-audio tap, as on the phone path (sip_server): first in the pipeline, so
    # it records the PCM the VAD and STT go on to see. Off unless TEAPORT_AUDIO_DUMP
    # names a directory. Talk sessions have no call id, so the UTC start time stands in,
    # prefixed so they are told apart from phone calls (caller-talk-<time>.wav). Never on
    # a wake session: the room before a wake word is not to be kept, in any form.
    input_procs = None
    if audio_dump.ENABLED and gate is None:
        input_procs = [audio_dump.CallerAudioTap(
            "talk-" + time.strftime("%Y%m%d%H%M%S", time.gmtime()) + f"{time.time() % 1:.6f}"[2:],
            sample_rate=PIPELINE_SAMPLE_RATE)]
    # A box just started on its trial credit: its first read decides whether this
    # session gets a model (credit.py, #280; at most a few seconds, once).
    await credit.MONITOR.settled()
    # The room without wake words waits for the box to be ready to talk, as the wake
    # words do (agent_ready.RoomHold, #559): until then its STT drops what the room says,
    # and it is greeted once the latch opens (on_client_connected). A first-boot setup
    # opens it too (first_boot.run).
    room_hold = (agent_ready.RoomHold() if room and gate is None
                 and not agent_ready.READY.is_ready() else None)
    session = build_agent_session(
        transport, voice=qp.get("voice"), language=qp.get("language"),
        caption_every_final=sends_every_final(qp.get("captions")),
        context_notes=True,
        # The plugin answers whether OpenClaw's spoken run control took a final said
        # while a consult runs (run_control.py, #230): only it, and only on Talk.
        run_control=run_controlled,
        # What the client can do itself (the local audio bridge: volume, restart);
        # the client tools that need it are offered only then (tools.py, THE TOOL CONTRACT).
        client_features=features,
        input_processors=input_procs,
        # Off by default on Talk until measured there (reply_hold.TALK_ENABLED).
        # A flag row (config_schema.toml); setting() is typed by its row at run time.
        reply_hold_enabled=cast(bool, reply_hold.TALK_ENABLED),
        wake_gate=gate,
        room_hold=room_hold,
        # A wake session asleep for hours is not idle: the bridge ends it (keep-alive).
        cancel_on_idle_timeout=False if gate is not None else None,
        # Talk's own turn-taking (TALK_* over the shared knobs; endpointing.turn_settings),
        # or the room's (ROOM_*): across a room people pause mid-sentence (issue #159).
        front_end="room" if room else "talk",
        # The Discord bridge (?client=discord) is Talk too, but relays someone far away.
        via=client if not room and client in host_context.NAMED_CLIENTS else None,
        host=host,
    )
    session_holder["s"] = session

    # What this brain accepts beyond audio, so the plugin can tell a Talk client
    # (teaport.talk.capabilities) before it sends anything. It goes out at once, on the
    # raw socket: before the arbiter's grant (up to ~5 s waiting out a session it ends)
    # and the pipeline start, which could otherwise hold it past the plugin's
    # wait for a hello and have a working brain taken for one without context notes.
    # It does not mean notes can be sent yet; "ready" says that (below). Nothing else
    # writes to the socket until the pipeline runs. A plugin that predates context
    # notes ignores both types. The brain and the plugin ship together: a plugin from
    # before "ready" took the hello for it and sent notes into a session not yet up.
    # "wake": a wake session says it is gating (asleep or awake). The local audio bridge
    # sends no mic audio until it reads this, so a brain that predates wake words --
    # which would greet the room and hear everything -- is never fed the room.
    hello = {"type": "hello", "features": {
        # Talk is always built with context_notes: the ClientNotes is there
        # (build_agent_session's context_notes).
        "context": cast(ClientNotes, session.client_notes).limits()}}
    if run_controlled:
        # How long this brain waits for a run-control answer: the plugin holds the words
        # said while a consult starts only for a brain that waits past that hold
        # (run_control.CLAIM_WAIT_S, plugin/provider.js CONSULT_START_HOLD_MS, #540).
        hello["features"]["run_control"] = {
            "claim_wait_ms": int(run_control.CLAIM_WAIT_S * 1000)}
    if gate is not None:
        hello["wake"] = "asleep" if gate.asleep else "awake"
    if "mood" in features:
        hello["face_mood"] = mood_tag.MODE   # where the client's face takes its mood from
    await websocket.send_text(json.dumps(hello))

    @transport.event_handler("on_client_connected")
    async def on_client_connected(_transport, _client):
        if gate is not None:
            logger.info("local audio bridge connected — " + (
                f"asleep, listening for {len(gate.phrases)} wake word(s)" if gate.asleep
                else "awake (a fresh conversation), greeting"))
            await session.greet(speak=False, hello=not gate.asleep)
            if session.should_end:
                # Quietly (see STT_CLOSE_CODE): the bridge stays deaf and retries.
                _close_with(websocket, STT_CLOSE_CODE, session.end_reason or "unavailable")
                await session.task.cancel()
                return
            await session.task.queue_frames(
                [OutputTransportMessageUrgentFrame(message={"type": "ready"})])
            _first_boot(session)
            return
        if room:
            # Its own task, cancelled with the session (on_client_disconnected, and the
            # end below): pipecat runs this handler as a task nobody cancels, and the
            # transport's cleanup waits for it, so a boot wait in here would outlive the
            # session and hold up its end (#559).
            start = session_holder["start"] = asyncio.ensure_future(_room_start())
            start.add_done_callback(_said_if_failed)
            return
        await _greet_and_tell()

    def _said_if_failed(task) -> None:
        """The room's start is a task nobody awaits: what went wrong in it is logged, as
        pipecat logs a handler's error."""
        if not task.cancelled() and (e := task.exception()) is not None:
            logger.opt(exception=e).error(f"room: the session's start failed ({e!r})")

    def _ended() -> bool:
        """The session is over: its pipeline finished, or its client is gone."""
        return (bool(getattr(session.task, "has_finished", lambda: False)())
                or WebSocketState.DISCONNECTED in (getattr(websocket, "client_state", None),
                                                   getattr(websocket, "application_state", None)))

    async def _room_start():
        """The room's start: the engine and OpenClaw waited for after a boot (both
        bounded by it), then the greeting. Kept alive meanwhile: pipecat's idle timeout
        counts only speech, and the room may be quiet throughout."""
        alive = asyncio.ensure_future(_keep_alive(session, _ended))
        try:
            await _room_engine_wait(session, ended=_ended)
            told = False
            if (room_hold is not None and room_hold.asleep
                    and session.stt.stt_available is True and not _ended()):
                # Past its STT check, the session is first boot's to take while it
                # waits (first_boot.run opens the hold then: its welcome is the
                # greeting). One whose STT cannot hear goes on to greet(), which says so.
                await session.task.queue_frames(
                    [OutputTransportMessageUrgentFrame(message={"type": "ready"})])
                _first_boot(session)
                told = True
                logger.info("room mic connected — waiting for OpenClaw before greeting")
                if not await room_hold.until_ready(ended=_ended):
                    # A first-boot setup took the session; its welcome was the
                    # greeting. Once OpenClaw is up it still gets the voice context.
                    if await room_hold.until_box_ready(ended=_ended):
                        await room_hold.refresh_context()
                    return
                if not await room_hold.reopen("the box is ready to talk"):
                    return  # the setup took it while the context was asked for
            if _ended():
                return
        finally:
            alive.cancel()
        await _greet_and_tell(told)

    async def _greet_and_tell(told: bool = False):
        logger.info("OpenClaw relay client connected — greeting")
        greeted = session_holder["greeting"] = await _greet_as_response(websocket, session)
        if session.should_end:
            # greet() spoke the can't-hear line instead of greeting. Nothing read this
            # before, so the session stayed up: the client saw a connected assistant
            # that answered once and then never again, while holding the slot.
            # The session ends here, as the SIP path already ends it (hangs the caller
            # up). Let the line play, then end the pipeline — the client sees a clean
            # disconnect. It never says "ready", so the plugin keeps notes out of a
            # session being torn down.
            logger.info("STT unavailable — ending the session after the warning plays")
            await greeted
            await session.task.cancel()
            return
        # The plugin sends notes only after this: the pipeline is running and the STT
        # works, so a note is answered at once and lands in a session that will last.
        if not told:
            await session.task.queue_frames(
                [OutputTransportMessageUrgentFrame(message={"type": "ready"})])
            _first_boot(session)

    def _first_boot(session):
        """The room's session: a new box offline at boot goes into setup mode by itself,
        and this session is where it goes (first_boot.run; first_boot.drive decides). A
        task: it waits for the hand-over. Cancelled with the session, however it ends."""
        if room and first_boot.listening():
            session_holder["first_boot"] = asyncio.ensure_future(first_boot.run(session))

    @transport.event_handler("on_client_disconnected")
    async def on_client_disconnected(_transport, _client):
        logger.info("OpenClaw relay client disconnected — stopping")
        if (pending := session_holder.get("first_boot")) is not None:
            pending.cancel()        # not tried: this boot's try is marked only when due
        if (start := session_holder.get("start")) is not None:
            start.cancel()          # the room's boot wait, or its greeting
        if (greeting := session_holder.get("greeting")) is not None:
            greeting.cancel()       # nobody to tell the greeting is over; frees the session
        await session.task.cancel()

    # --- The session arbiter -------------------------------------------------
    # One conversation at a time (session_arbiter.py). The grant waits out a session it
    # ends (a sleeping room mic, or this client's own previous connection -- a frozen
    # one leaves its pipeline running and on_client_disconnected never fires), so our
    # STT finds the engine free. A refusal here means the box got busy while this
    # session was being built: nothing has run yet, so it is refused like any other.
    refusal = await arb.ARBITER.acquire(claim)
    if refusal is not None:
        await _refuse(websocket, refusal, speak=speak_refusal, room=room,
                      voice=qp.get("voice"), language=qp.get("language"))
        return
    try:
        await WorkerRunner(handle_sigint=False).run(session.task)
    finally:
        # Ended by the brain (on_client_disconnected never fires): first boot's wait too,
        # and the room's start.
        for name in ("first_boot", "start"):
            if (pending := session_holder.get(name)) is not None:
                pending.cancel()
        arb.ARBITER.release(claim)
        credit.MONITOR.poke()  # after each conversation: read the trial credit again
        if gate is not None:
            gate.ended()  # the mic conversation, kept for the next wake (wake_gate.py)


# How often a room session retries an engine that is not up yet at the brain's start.
ENGINE_RETRY_S = 5.0


async def _keep_alive(session, ended, sleep=asyncio.sleep) -> None:
    """Tell the session's pipeline it is in use, at once and every
    agent_ready.KEEP_ALIVE_S, until cancelled or `ended()`."""
    while not ended():
        await session.task.queue_frames([HoldKeepAliveFrame()])
        await sleep(agent_ready.KEEP_ALIVE_S)


async def _room_engine_wait(session, sleep=asyncio.sleep, ended=lambda: False) -> None:
    """A room session whose STT could not reach the engine, while the engine has never
    been up since the brain started and the box booted less than the boot bound ago
    (agent_ready.in_boot_window): the engine is still loading after a boot, which is no
    news to the room. Retried quietly, every ENGINE_RETRY_S, instead of greet()'s spoken
    "my speech recognition isn't available" and an end -- after which a room without wake
    words would wait for a voice before it dialled again. An engine that was up and went
    away is said so as before, and so is a held slot (another session has it)."""
    stt = getattr(session, "stt", None)
    if stt is None:
        return
    await session._stt_resolved()
    tries = 0
    while (stt.stt_available is False and stt.slot_busy is not True and not ended()
           and not stt_engine_seen() and agent_ready.READY.in_boot_window()):
        if not tries:
            logger.info("room mic connected before the speech engine is up (the box is "
                        f"starting) — retrying every {ENGINE_RETRY_S:g}s, not warning")
        await sleep(ENGINE_RETRY_S)
        if ended():
            return
        tries += 1
        await stt.reconnect("the box is starting", quiet=True)
        await session._stt_resolved()
    if tries:
        logger.info(f"speech engine {'up' if stt.stt_available is True else 'still not up'} "
                    f"after {tries} quiet retries"
                    + ("" if stt.stt_available is True or ended()
                       else " — the room is told it cannot be heard"))


def in_setup(session) -> bool:
    """The session's Wi-Fi setup asks or runs (wifi_voice.WifiSetupVoice.state)."""
    return getattr(getattr(session, "wifi", None), "state", "idle") != "idle"


def session_can_be_asked(session) -> bool:
    """Can this conversation be asked whether to take a phone call (the claim's can_ask:
    session_arbiter PROMPT)? Where it has a call prompt -- and not in setup mode: while
    setup asks or runs it takes every word said (wifi_voice), so the question would
    never get its answer, and its default would put the room on hold mid-setup, its
    setup network up with nobody following it. Not askable, the caller hears busy."""
    return getattr(session, "call_prompt", None) is not None and not in_setup(session)


def session_asleep(session, gate, *, room: bool, keepalive: float) -> bool:
    """Does this /talk session count as asleep for the session arbiter (the claim's
    asleep): a wake-word room per its gate, a room without wake words while nobody uses
    it (room_idle), a Talk session never.

    A room in setup mode -- asked (the question lapses on its own, wifi_voice
    CONFIRM_SECS) or begun, by voice or a new box by itself (first_boot) -- is live, not
    a room nobody uses: a Talk client is refused as by any live conversation, and a
    caller hears busy (session_can_be_asked). Asleep, the newcomer would end it without
    a word, its setup network up with nobody following it."""
    if room and in_setup(session):
        return False
    if gate is not None:
        return gate.asleep
    if not room:
        return False
    return session is None or room_idle(session.followup_gate, keepalive)


def room_idle(followup_gate, keepalive: float) -> bool:
    """A room session without wake words counts as asleep: nobody has taken a turn yet,
    or nobody (user or bot) has spoken for `keepalive` seconds and nothing is under way
    -- no turn, and no consult still running (as the bridge's own keep-alive)."""
    if not getattr(followup_gate, "user_heard", False):
        return True
    return (followup_gate.is_clear() and not getattr(followup_gate, "consults_running", 0)
            and time.monotonic() - followup_gate.last_active >= keepalive)


def _client_gone(websocket, serializer) -> bool:
    """Has this session's client already left? Its socket is closed, or it has sent
    nothing (not even its mic's silence) for session_arbiter.STALE_SECS."""
    if WebSocketState.DISCONNECTED in (getattr(websocket, "client_state", None),
                                       getattr(websocket, "application_state", None)):
        return True
    return time.monotonic() - serializer.last_rx >= arb.STALE_SECS


async def _end_for(websocket, session, why: str, *, room: bool, asleep: bool) -> None:
    """A /talk session's end when the arbiter gives its slot to another (Claim.end).
    Silent only where nothing is lost: a client replacing its own session, one already
    gone, or a room mic that was asleep. A live Talk session a phone call ends is told
    first. One that said yes to a call and could not be put on hold (HOLD_FAILED) is told
    too, unless the hold's own line already was."""
    if why == arb.REPLACED:
        _close_with(websocket, TAKEN_CLOSE_CODE, REPLACED_CLOSE_REASON)
    elif why == arb.REAPED:
        logger.info("session arbiter: the client of the session holding the engine is gone "
                    "— ending it")
        _close_with(websocket, TAKEN_CLOSE_CODE, REAPED_CLOSE_REASON)
    elif why == arb.CALL_IN and (room or asleep):
        logger.info("phone call — closing the asleep mic session to free the speech engine")
        _close_with(websocket, YIELD_CLOSE_CODE, YIELD_CLOSE_REASON)
    elif why == arb.HOLD_FAILED:
        # It said yes to the call and could not be put on hold. A room that has gone back to
        # sleep since it was asked closes silently. A live one is told, unless the hold's
        # own "back in a moment" already played: no second goodbye. The close and the
        # cancel below happen even if the telling fails (the pipeline may be what broke).
        if asleep:
            logger.info("phone call — the asleep mic session could not be held, closing it")
        elif session is not None and not getattr(session, "hold_line_said", False):
            logger.info("phone call — the session could not be put on hold, telling it, "
                        "then ending it")
            try:
                await session.say_last_line(arb.call_line(
                    getattr(session.tts, "espeak_language", None)), CALL_LINE_MAX_SECS)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"could not tell the session it is being ended: {e!r}")
        else:
            logger.info("phone call — the session could not be put on hold after it said "
                        "so, ending it")
        if room:
            _close_with(websocket, YIELD_CLOSE_CODE, YIELD_CLOSE_REASON)
        else:
            _close_with(websocket, CALL_CLOSE_CODE, CALL_CLOSE_REASON)
    elif why == arb.CALL_IN:
        logger.info("phone call — telling the Talk session, then ending it")
        if session is not None:
            await session.say_last_line(arb.call_line(
                getattr(session.tts, "espeak_language", None)), CALL_LINE_MAX_SECS)
        _close_with(websocket, CALL_CLOSE_CODE, CALL_CLOSE_REASON)
    else:  # TAKEN: a sleeping room, and a Talk session wants to talk
        _close_with(websocket, TAKEN_CLOSE_CODE, TAKEN_CLOSE_REASON)
    if session is not None:
        await session.task.cancel()
    else:
        try:
            await websocket.close()
        except Exception:  # noqa: BLE001
            pass


@asynccontextmanager
async def _lifespan(_app):
    lamp = asyncio.create_task(_busy_lamp())
    # While a new box has never been online: write the marker the first time it is
    # (first_boot.watch; nothing without TEAPORT_SETUP_ON_FIRST_BOOT).
    watcher = asyncio.create_task(first_boot.watch())
    # ... and while it is offline, the setup it goes into by itself (first_boot.drive).
    driver = asyncio.create_task(first_boot.drive())
    # The trial credit's reader (credit.py, #280): beside the sessions, never in a turn.
    monitor = asyncio.create_task(credit.MONITOR.run())
    # Whether a newer release is out (updates.py): one small read a day, never in a turn.
    updater = asyncio.create_task(updates.MONITOR.run())
    # OpenClaw's browser, stopped once idle (browser_idle.py, #385): a look every few
    # minutes, never in a turn.
    browser = asyncio.create_task(browser_idle.MONITOR.run())
    # The voices the engine's model holds (engine_tts.served_voices), asked here so no
    # session blocks on the question: a few seconds' asks until the engine is up.
    voices = asyncio.create_task(prefetch_served_voices())
    # The voice every Wi-Fi setup sets (box_voice.py, #558), taken when its "connected"
    # status appears, whoever started the setup: one watcher for them all.
    box_voices = asyncio.create_task(box_voice.watch(wifi_voice.STATUS_PATH))
    # The start's wait for OpenClaw (agent_ready.py): until it answers, the room's wake
    # words are not heard, a room without them is not greeted or answered, and /ready
    # says 503, which keeps the face's boot logo up.
    waiter = asyncio.create_task(agent_ready.READY.run())
    # OpenClaw's key file kept in step with the brain's key, and its reload or restart when
    # one is owed (agent_key.py, #281): a CLI only while nothing is live -- a call asking
    # for the engine counts as live already.
    restarter = asyncio.create_task(agent_key.RESTARTER.run(
        live=lambda: arb.ARBITER.anything_live() or arb.ARBITER.status()["call"],
        listeners=arb.ARBITER.listeners))
    try:
        yield
    finally:
        for name, t in (("busy lamp", lamp), ("first-boot watcher", watcher),
                        ("first-boot setup", driver),
                        ("credit monitor", monitor), ("update check", updater),
                        ("browser idle stop", browser), ("engine voice list", voices),
                        ("box voice watcher", box_voices),
                        ("agent key restarter", restarter), ("OpenClaw start wait", waiter)):
            err = await cancel_and_wait(t)
            if err is not None:  # it had ended on its own, with this
                logger.warning(f"{name} had stopped: {err!r}")


app = FastAPI(lifespan=_lifespan)
# The config page + its JSON routes ride this app rather than a process of their
# own: on the 8 GB box a second Python service is memory the engine reserve
# wants. They share /talk's GATEWAY_TOKEN. See config_ui.py.
app.include_router(config_ui.router)
# The same page and routes for the owner's phone on the front door, which routes
# /settings/* here (settings_access.py, #279): a Settings session stands in for the
# token there. First, so /settings/config is the page and not a code.
app.include_router(config_ui.router, prefix="/settings")
app.add_middleware(settings_access.SettingsGuard)  # /settings only via the Settings site; nothing frames it
# /p/<code>, the short link a pairing QR code holds (pairing.py): unauthenticated, as a
# fresh browser has no token; Caddy routes /p/* here.
app.include_router(pairing.router)


def health_body() -> dict:
    # "sip": the SIP front-end's state (sip_server.status): off, waiting for a gateway,
    # connected to one, or incompatible (one of another protocol version). `teaport sip
    # status` and `teaport doctor` read it.
    # "tts_pacing": TTS_PACING as set and as run, which differ when the value is not a
    # pacing ("invalid") or this pipecat lacks what "lead" needs ("missing"; issue
    # #138); engine_tts.pacing_status has the fields. `teaport doctor` warns on that,
    # and the config page shows it beside the setting.
    # "answers": what the last requests for a reply met (llm_error_speaker.AnswerHealth,
    # #205): ok, untried, failing (passes on its own) or account (a refused key or a
    # spent account), with since/reason -- or unconfigured: no model can be made at all,
    # no key or no endpoint address (services.answers_status, #277). `teaport status`
    # and `teaport doctor` print it.
    # "credit": the box's included trial credit (credit.MONITOR.status, #280): none (no
    # key), own (the owner's key), unknown, ok, half, low or empty, with what is left.
    # "update": whether a newer release is out on the box's channel (updates.MONITOR.status):
    # off, unknown, current or available, with the channel, when it was last read, and
    # which components differ. `teaport status` prints it.
    # "agent_key": whether OpenClaw uses the device key (agent_key.status, #281): off,
    # absent (it reads no key file of the box's), other, none, own (its answers on a key of
    # its own; its searches on the device key), shared, reload or restart (owed, once
    # nobody is talking), with a reason; and "memory_index" while memory search waits to
    # build its index (a factory box's, owed until the device has a key).
    return {"ok": True, "tts": "engine", "sip": sip_server.status(),
            "tts_pacing": pacing_status(), "answers": answers_status(),
            "credit": credit.MONITOR.status(), "update": updates.MONITOR.status(),
            "agent_key": ai_account.agent_key_status()}


@app.get("/health")
async def health(request: Request):
    """For the box itself, with no token: the CLI, the installer and the config page at
    /config ask it over 127.0.0.1. Anyone else gets a 403, as at /config
    (settings_access.on_box): on NemoClaw the port also listens on the docker bridge,
    which a LAN machine that routes 172.18.0.1 via the box reaches, and this names the
    key's credit, the agent's key state and the update channel. Elsewhere it is
    /settings/health, behind the owner's login."""
    if not settings_access.on_box(request):
        return JSONResponse({"detail": "/health answers the box itself only; from another "
                             "device it is /settings/health, behind Settings"}, status_code=403)
    return health_body()


@app.get("/ready")
async def ready(request: Request):
    """200 once the box is ready to talk -- the brain up and OpenClaw answering since the
    start, or given up on after agent_ready.BOOT_WAIT_S -- or once it speaks before that
    (a first-boot setup: "face" in the body), else 503 (agent_ready.py). The OLED face
    holds its boot logo until this answers 200. Says nothing else, and only to
    the box itself, as /health."""
    if not settings_access.on_box(request):
        return JSONResponse({"detail": "/ready answers the box itself only"}, status_code=403)
    body = agent_ready.READY.status()
    return JSONResponse(body, status_code=200 if agent_ready.READY.face_due() else 503)


@app.get("/settings/health")
async def settings_health(request: Request):
    """The same, for the page on the front door, which the LAN reaches: only with the
    owner's Settings session or the operator's token, as every other /settings route.
    It names the key's credit, the agent's key state and the update channel."""
    config_ui._authorize(request)
    return health_body()


# "Connect your OpenRouter account" (openrouter_connect.py, #282): its start and code
# routes under /settings/api, and /settings/openrouter, where the sign-in comes back.
app.include_router(openrouter_connect.router)

# /settings/<code>, the short link "open my settings" shows, and /settings, where a code
# read aloud is typed: unauthenticated, as a fresh phone has no session yet. After every
# other /settings/ route (the page's, /settings/health): a code is whatever is left.
app.include_router(settings_access.router)


@app.get("/talk/status")
async def talk_status(request: Request):
    """Who holds the speech engine now (session_arbiter.ARBITER.status): "active" while
    any session does, "call" while a phone call does, "live" while any conversation is
    (anything but a sleeping room mic), "holder" its kind (talk, room or call),
    "asleep" for a sleeping room mic and "held" the kind of a conversation on hold for a
    call (or null). "call" is true from the moment a call asks for the engine, not only
    once it has it. The local audio bridge, refused or
    ended, polls it to stay off the box while that lasts. "wanted": the brain asking the
    room's bridge to open a session by itself ({"why", "id"}, first_boot.want_room, #457),
    or null; the bridge, waiting for a voice, polls it too. Same token as /talk (and the
    config page, whose check this is): who is talking is nobody else's business. The
    bridge sends it as a bearer header, out of the access log."""
    config_ui._authorize(request)
    # The bridge is listening for asks (first boot goes without a voice at once if not).
    first_boot.bridge_asked()
    status = arb.ARBITER.status()
    # The ask only while nothing holds the engine: the arbiter refuses a room dial against
    # a live Talk session or a call, and without wake words it speaks the refusal -- the
    # busy line, to a room nobody asked it in.
    status["wanted"] = (first_boot.room_wanted()
                        if not (status["active"] or status["call"]) else None)
    return status


@app.websocket("/talk")
async def talk(websocket: WebSocket):
    # Auth BEFORE anything else: an unauthenticated socket must never reach the session
    # arbiter — otherwise any host that can reach this port can use the agent (and its
    # memory read/write tools), or claim a client's id and replace its session.
    # No configured token admits no one (#477): main() refuses to start without one, and
    # this holds should that ever be bypassed (a test's app, an import elsewhere).
    if not settings_access.gateway_token_ok(websocket.query_params.get("token"), GATEWAY_TOKEN):
        logger.warning("rejected /talk client: missing or bad token")
        await websocket.close(code=1008)
        return
    await websocket.accept()
    try:
        await run_relay_bot(websocket)
    except Exception as e:  # noqa: BLE001
        logger.exception(f"relay session error: {e}")
    finally:
        # Skip the reclaim when another session already holds the engine: it may be
        # mid-greeting on this same event loop, and gc+malloc_trim+empty_cache here
        # would stall its audio — and empty_cache can contend the CUDA allocator
        # lock against its in-flight synth (the hazard MemoryReclaim's docstring
        # documents). The replacement's own session-end reclaim covers the memory.
        if not arb.ARBITER.held():
            turn_reclaim()
        else:
            logger.info("session-end reclaim skipped — another session holds the engine")


class _ReadyServer(uvicorn.Server):
    """uvicorn.Server that tells systemd it is ready once the port is bound.

    Not an app startup hook: uvicorn runs the ASGI lifespan startup BEFORE it creates
    the listening socket (Server.startup), so a hook would report ready while /talk and
    /health still refuse connections, and before a port already in use fails the start.
    `started` is set only once every listener is up; a bind failure exits instead."""

    async def startup(self, sockets=None):
        await super().startup(sockets=sockets)
        if self.started:
            # Before any session: load what the first session and reply would otherwise
            # load at first use, then freeze what is alive now (it lives as long as the
            # process).
            warm_first_use_imports()
            thinking_sound.warm()
            prime_model_dns()
            freeze_startup_objects()
            # The phone line's front-end, in this same event loop (sip_server.serve): it
            # waits for the gateway's socket, and its calls go through the same session
            # arbiter as /talk. A failure in it is contained there; Talk goes on.
            self.sip = asyncio.create_task(sip_server.serve())
            sdnotify.ready()

    async def shutdown(self, sockets=None):
        sip = getattr(self, "sip", None)
        if sip is not None:
            # A live call is torn down (the gateway keeps the caller and replays the call
            # to the next brain that connects).
            sip.cancel()
            await asyncio.gather(sip, return_exceptions=True)
        await super().shutdown(sockets=sockets)


# What a request line uvicorn logs must not carry: a ?token= or any ?<name>token=
# (access_token, gateway_token, auth_token...: the access line of an
# HTTP request, the "WebSocket /talk?...&token=..." [accepted] line of every Talk
# connect), and a pairing code, the path segment after /p/ (pairing.py: a live one is
# the owner's access until it is used), or a Settings code after /settings/
# (settings_access.py) -- not the page's own paths there -- and OpenRouter's sign-in code
# and its state, ?code=..&state=.. on /settings/openrouter (openrouter_connect.py).
_SECRETS_IN_URL = re.compile(r"((?<=[?&])(?:\w*token|code|state)=|(?:^|(?<=[\s\"']))/(?:p|"
                             r"settings(?!/(?:config|api|health|trust|openrouter)\b))/)"
                             r"[^&/?#\s\"']+")


def _redact(text: str) -> str:
    return _SECRETS_IN_URL.sub(r"\1<redacted>", text)


class _RedactTokens(logging.Filter):
    """Blank the token and the pairing code in uvicorn's request lines, so the journal
    never holds them. Only the arguments are rewritten: uvicorn's access formatter
    unpacks them by position."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(_redact(a) if isinstance(a, str) else a for a in record.args)
        if isinstance(record.msg, str):
            record.msg = _redact(record.msg)
        return True


class _QuietStatusPolls(logging.Filter):
    """Leave out the access lines of /talk/status answered 200: the local audio bridge,
    waiting for a voice, asks it every few seconds (local_audio.WANTED_POLL_SECS), which
    would bury the journal in identical lines. A refused one (401) is still logged."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) == 5:  # uvicorn: addr, method, path, http, status
            _addr, method, path, _http, code = args
            if method == "GET" and str(path).split("?")[0] == "/talk/status" and code == 200:
                return False
        return True


def redact_tokens_in_uvicorn_logs() -> None:
    """After uvicorn.Config, which (re)configures these loggers. Also quiets the bridge's
    /talk/status polls (_QuietStatusPolls)."""
    for name in ("uvicorn.access", "uvicorn.error"):
        log = logging.getLogger(name)
        if not any(isinstance(f, _RedactTokens) for f in log.filters):
            log.addFilter(_RedactTokens())
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, _QuietStatusPolls) for f in access.filters):
        access.addFilter(_QuietStatusPolls())


def listen_addresses(text: str | None) -> list[str]:
    """BRAIN_LISTEN's (or --host's) addresses: IP literals, comma- or space-separated,
    each once (by value: ::1 and 0::1 are one). A name is refused: it would be resolved
    once, at start, to whatever it said then. So are addresses that could never all bind,
    here rather than in a restart loop: a wildcard (0.0.0.0, ::) beside another address of
    its family takes the port there first. ValueError says what is wrong."""
    ips: dict[ipaddress.IPv4Address | ipaddress.IPv6Address, str] = {}
    for a in re.split(r"[\s,]+", text or ""):
        if not a:
            continue
        try:
            ip = ipaddress.ip_address(a)
        except ValueError:
            raise ValueError(f"{a!r} is not an IP address") from None
        # bound IPv6-only, these two never bind
        if ip.version == 6 and (ip.scope_id or ip.ipv4_mapped):
            raise ValueError(f"{a!r}: an IPv6 scoped or IPv4-mapped address; give it plainly")
        ips.setdefault(ip, a)
    if not ips:
        raise ValueError("no address to listen on")
    for ip, a in ips.items():
        if ip.is_unspecified and (other := next((b for o, b in ips.items()
                                                 if o.version == ip.version and o != ip), None)):
            raise ValueError(f"{a!r} is every address already, so {other!r} beside it "
                             "would not bind: give one or the other")
    return list(ips.values())


def listen_sockets(addrs: list[str], port: int) -> list[socket.socket]:
    """One bound socket per address (uvicorn listens on them: Server.run(sockets=)).
    One that isn't loopback is bound free (_IP_FREEBIND), so the docker bridge's address
    may come up after the brain. OSError if any bind fails, none left open."""
    socks: list[socket.socket] = []
    try:
        for a in addrs:
            ip = ipaddress.ip_address(a)
            family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
            sock = socket.socket(family, socket.SOCK_STREAM)
            socks.append(sock)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # as uvicorn's own
            if family == socket.AF_INET6:
                sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            if not ip.is_loopback:
                if family == socket.AF_INET6:
                    sock.setsockopt(socket.IPPROTO_IPV6, _IPV6_FREEBIND, 1)
                else:
                    sock.setsockopt(socket.IPPROTO_IP, _IP_FREEBIND, 1)
            sock.bind((a, port))
    except OSError:
        for sock in socks:
            sock.close()
        raise
    return socks


def serve(addrs: list[str], port: int) -> None:
    """uvicorn.run(app, ...) on these addresses, with a readiness notification after the
    bind."""
    # host only names the server in uvicorn's own lines: it listens on the sockets
    config = uvicorn.Config(app, host=addrs[0], port=port)
    redact_tokens_in_uvicorn_logs()
    server = _ReadyServer(config)
    try:
        socks = listen_sockets(addrs, port)
    except OSError as e:
        logger.error(f"cannot listen on {', '.join(addrs)} port {port}: {e}")
        sys.exit(3)  # uvicorn.run's own exit status for a server that never started
    try:
        server.run(sockets=socks)
    except KeyboardInterrupt:  # as uvicorn.run: it re-raises a Ctrl-C after shutting down
        pass
    if not server.started:
        sys.exit(3)


def refuse_without_token() -> None:
    """No GATEWAY_TOKEN: exit EXIT_CONFIG, unless the brain is open on purpose
    (TEAPORT_ALLOW_NO_AUTH, a developer's), which is said loudly instead (#477)."""
    if GATEWAY_TOKEN:
        return
    if not settings_access.open_without_token():
        logger.error(
            "GATEWAY_TOKEN is not set in brain.env, so the brain will not start: without "
            "it anyone who reaches /talk gets a full agent session (memory tools included). "
            "Run the installer again: it writes the token for the brain and every client "
            "of it ('teaport doctor' says more). A developer's brain can run open on "
            "purpose with TEAPORT_ALLOW_NO_AUTH=1.")
        sys.exit(EXIT_CONFIG)
    logger.warning(
        "GATEWAY_TOKEN is not set and TEAPORT_ALLOW_NO_AUTH=1: /talk is OPEN. Anyone who "
        "reaches this port can use the agent (and its memory tools) and replace a "
        "client's session.")


def main():
    parser = argparse.ArgumentParser(
        description="teaport OpenClaw gateway-relay voice server"
    )
    parser.add_argument("--host", default=None,
                        help="address(es) to listen on, comma-separated (default: "
                             "BRAIN_LISTEN, 127.0.0.1)")
    parser.add_argument("--port", type=int, default=LISTEN_PORT)
    args = parser.parse_args()
    conversation_log.install()
    refuse_without_token()
    try:
        addrs = listen_addresses(args.host or LISTEN)
    except ValueError as e:
        logger.error(f"{'--host' if args.host else 'BRAIN_LISTEN'}: {e}")
        sys.exit(EXIT_CONFIG)
    wider = [a for a in addrs if not ipaddress.ip_address(a).is_loopback]
    if wider:
        logger.info(f"listening beyond the box too, on {', '.join(wider)}: /talk takes "
                    "only GATEWAY_TOKEN there")
    logger.info(agent_backend.startup_line())
    logger.info("Priming TTS service...")
    make_tts()  # warm the engine TTS client once at startup (G2P/synthesis are engine-side)
    for a in addrs:
        shown = f"[{a}]" if ":" in a else a
        logger.info(f"teaport OpenClaw relay server on ws://{shown}:{args.port}/talk")
    serve(addrs, args.port)


if __name__ == "__main__":
    main()
