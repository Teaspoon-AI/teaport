# SPDX-License-Identifier: MIT
#
# teaport — Pipecat transport over the teaport-sip AF_UNIX SOCK_SEQPACKET socket.
#
# The SIP-over-UDS equivalent of pipecat's FastAPIWebsocketTransport, but split so a
# FRESH per-call pipeline can be built and torn down WITHOUT disturbing the socket or
# the gateway's call-control stream:
#
#   * SipConnection  — PERSISTENT. Owns the connected SEQPACKET socket, runs the one
#     receive loop for the whole process, dispatches call-control events (hello /
#     call.incoming / call.state / dtmf) to the server's handlers, routes inbound
#     caller audio (audio.in) to the CURRENTLY-ACTIVE call's input transport (a
#     settable sink; None between calls -> audio is dropped, and so is audio of another
#     call's stream), and exposes send() for audio.out. It lives until the gateway hangs up (socket EOF) or the process ends.
#
#   * SipGatewayTransport — PER CALL. Lightweight: built when a call is confirmed and
#     torn down when it disconnects. Its INPUT registers itself as the connection's
#     current audio sink on start and deregisters on stop/cancel; its OUTPUT writes
#     playout via connection.send(). NEITHER side closes the socket nor touches the
#     receive loop, so a pipeline ending between calls leaves the connection (and thus
#     the next call) alive. This mirrors the OpenClaw path's fresh-pipeline-per-socket.
#
# The brain is the socket CLIENT: the server (sip_server.py) connect()s to the
# gateway's socket, then hands the connected socket to a SipConnection. SEQPACKET
# preserves message boundaries, so each recv() yields exactly one protocol datagram.
#
# Two things differ from a media WebSocket and shape this transport:
#   1. Call control. hello / call.incoming / call.state / dtmf arrive as 0x01
#      control datagrams; SipConnection peels them (via the serializer) and dispatches
#      to call-control EVENT HANDLERS (on_call_state, ...) that the server registers —
#      mirroring how gateway_server registers on_client_*.
#   2. Playout pacing. The gateway owns the RTP clock and queues up to 60 s of what it is
#      sent, but the output side still paces at ~REAL TIME (one 20 ms frame per 20 ms): a
#      playout pause (barge_pause.py) and the heard-grounding both rest on nearly nothing
#      waiting in the gateway (see _write_audio_sleep). pipecat's BaseOutputTransport does NO pacing of its own — MediaSender
#      hands write_audio_frame whatever the audio queue yields, as fast as it yields it
#      (base_output.py:896-923 at the pin) — so every transport that writes to a socket
#      itself hand-rolls a send clock (the WebRTC ones let their SDK pace instead), and
#      so do we (see _write_audio_sleep). Without it the whole utterance goes out in a
#      burst.
#      pipecat 1.8.0 changed what a slow write COSTS. 1.7.0 already bounded one write —
#      _send_silence wrapped its own call in asyncio.wait_for(timeout=secs + 1), i.e.
#      3 s for our 2 s of silence — and a timeout there was a logged warning and nothing
#      more. 1.8.0 moved the bound into MediaSender._internal_write_audio_frame
#      (base_output.py:925), so it now covers EVERY audio write; it no longer scales
#      with the buffer (one flat audio_out_write_timeout_secs, default 10 s, where the
#      old bound grew with audio_out_end_silence_secs); and a timeout is reported
#      PERMANENT — is_usable goes False and every later write is dropped, i.e. the call
#      is silenced rather than one buffer lost. Our longest single write is still the
#      end-of-call silence (audio_out_end_silence_secs=2 -> 64000 B -> 100 paced 20 ms
#      frames -> ~2 s), so there is 8 s of headroom; raising that param, or slowing
#      _send_interval, eats into it. Note the DTMF tone does not run under that
#      deadline: _write_dtmf_audio calls BaseOutputTransport.write_audio_frame directly
#      (base_output.py:303-316), so it reaches us the same way but outside both the
#      wait_for and the is_usable gate.

import asyncio
import os
import socket
import struct
import time
from typing import cast

from loguru import logger

from pipecat.frames.frames import (
    CancelFrame,
    ClientConnectedFrame,
    EndFrame,
    Frame,
    InterruptionFrame,
    OutputTransportMessageFrame,
    OutputTransportMessageUrgentFrame,
    StartFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessorSetup
from pipecat.serializers.base_serializer import FrameSerializer
from pipecat.transports.base_input import BaseInputTransport
from pipecat.transports.base_output import BaseOutputTransport
from pipecat.transports.base_transport import BaseTransport, TransportParams
from pipecat.utils.base_object import BaseObject

from teaport_brain.playout_pause import PausablePlayout
from teaport_brain.sip_serializer import (
    BYTES_PER_FRAME,
    PIPELINE_SAMPLE_RATE,
    PROTO_VERSION,
    SipControlFrame,
    SipInputAudioFrame,
    SipProtocolSerializer,
    encode_control,
    valid_stream,
)


class SipGatewayParams(TransportParams):
    """TransportParams plus the SIP wire serializer. The base TransportParams has
    no serializer field (that lives on the WebSocket params), so we add it here."""

    serializer: SipProtocolSerializer | None = None

# Largest datagram we will read: the gateway never sends a longer one (its
# docs/PROTOCOL.md, "Framing"); recv() truncates beyond this.
MAX_FRAME_BYTES = 2048

# Default gateway socket path (the LIVE appliance gateway). It lives in the systemd
# units' RuntimeDirectory (/run/teaport, mode 0750) — NOT world-writable /tmp — so no
# other local user can pre-bind it to hijack the session. The offline test points at a
# separate fake-gateway socket instead.
DEFAULT_UDS_PATH = "/run/teaport/teaport-sip.sock"


def _verify_peer_uid(s: socket.socket, path: str) -> None:
    """Refuse a gateway socket whose PEER isn't us or root.

    Defense-in-depth against a squatted rendezvous socket. The primary control is that
    the gateway binds inside a non-world-writable RuntimeDirectory (see DEFAULT_UDS_PATH),
    so no other user can create the path at all. But if an operator points
    TEAPORT_SIP_SOCKET/@SIP_UDS@ back into a shared dir, a stranger's socket there could
    be handed a live brain session (inject audio.in / read every audio.out frame). We
    check the CONNECTED peer's uid via SO_PEERCRED — race-free, unlike stat'ing the path
    (TOCTOU) — and accept only our own euid or root. Best-effort: if the platform has no
    SO_PEERCRED (non-Linux dev), skip; the RuntimeDirectory is the real guard."""
    peercred = getattr(socket, "SO_PEERCRED", None)
    if peercred is None:
        return
    try:
        raw = s.getsockopt(socket.SOL_SOCKET, peercred, struct.calcsize("iII"))
        _pid, uid, _gid = struct.unpack("iII", raw)
    except OSError:
        return  # couldn't read creds — fall back to the directory guard
    if uid not in (os.geteuid(), 0):
        raise PermissionError(
            f"refusing gateway socket {path}: peer uid {uid} is not us "
            f"({os.geteuid()}) or root — possible squatted socket")


def connect_seqpacket(path: str, timeout: float = 5.0) -> socket.socket:
    """Connect to the gateway's SOCK_SEQPACKET socket as the client.

    Returns a NON-BLOCKING socket ready for asyncio loop.sock_recv/sock_sendall.
    Raises (ConnectionRefusedError / FileNotFoundError / socket.timeout) if the
    gateway isn't listening, or PermissionError if the peer isn't us/root (see
    _verify_peer_uid) — the caller decides how to surface that.
    """
    s = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    s.settimeout(timeout)
    try:
        s.connect(path)
        _verify_peer_uid(s, path)
    except Exception:
        s.close()
        raise
    s.settimeout(None)
    s.setblocking(False)
    return s


class SipConnection(BaseObject):
    """Persistent gateway connection: the socket, the receive loop, and control
    dispatch — all decoupled from any one call's pipeline.

    A BaseObject so it carries pipecat's event-handler machinery. The server
    registers call-control handlers on it (register with @connection.event_handler):
      - on_client_connected(connection)              socket is up (once, at start)
      - on_client_disconnected(connection)           gateway hung up / socket EOF
      - on_hello(connection, msg)                    gateway hello {proto,rate,...}
      - on_call_incoming(connection, msg)            {call_id, stream, from, to[, replay]}
      - on_call_state(connection, call_id, state, replay)
                                                     state transition; `replay` is True
                                                     when the gateway is re-describing a
                                                     call already in progress because this
                                                     brain just (re)connected, False for a
                                                     live transition
      - on_dtmf(connection, call_id, digit)          DTMF digit

    The control handlers are dispatched SYNCHRONOUSLY (is_sync=True) so they run
    inline in the receive loop, IN WIRE ORDER. That ordering is load-bearing: a
    call.state=confirmed builds the per-call pipeline and a following
    call.state=disconnected tears it down, and if the two ran as concurrent tasks
    the teardown could race ahead of the build and orphan the pipeline.

    Inbound caller audio (audio.in) is routed to the current call's input transport
    via a settable sink; between calls the sink is None and the audio is dropped. So is
    audio whose stream number is not the sink's: the last of a call can arrive after the
    next one's call.incoming.

    A gateway that speaks another protocol version cannot be talked to at all (its audio
    frames are others), so its hello ends run(), with `unsupported_proto` saying which.
    """

    def __init__(self, sock: socket.socket, serializer: FrameSerializer):
        super().__init__()
        self._sock = sock
        self._serializer = serializer
        self._connected = True
        self._closing = False
        self._hello_acked = False
        # The gateway's `proto` when it is not ours (see the class docstring), else None.
        self.unsupported_proto: str | None = None
        # The stream number of each call the gateway has announced and not yet ended.
        self._streams: dict[str, int] = {}
        # One writer at a time on this fd — see send(). Concurrent sock_sendall calls
        # strand each other; audio and control both go out through here.
        self._send_lock = asyncio.Lock()
        # The CURRENTLY-ACTIVE call's input transport (its push_audio_frame sink), or
        # None between calls. Set by SipGatewayInputTransport.start, cleared on its
        # stop/cancel. Inbound audio for a None sink is dropped.
        self._audio_sink = None
        for ev in ("on_client_connected", "on_client_disconnected", "on_hello",
                   "on_call_incoming", "on_call_state", "on_dtmf"):
            # sync=True: dispatch inline in the receive loop, preserving wire order.
            self._register_event_handler(ev, sync=True)

    # ---- audio sink registration (the per-call input transport wires itself here) --

    def set_audio_sink(self, sink):
        """Point inbound caller audio at `sink` (an input transport) or None."""
        self._audio_sink = sink

    @property
    def current_sink(self):
        return self._audio_sink

    def stream_of(self, call_id) -> int | None:
        """The stream number of a call in progress, from its call.incoming."""
        return self._streams.get(call_id)

    # ---- socket status + send ----------------------------------------------

    @property
    def is_connected(self) -> bool:
        return self._connected

    @property
    def is_closing(self) -> bool:
        return self._closing

    async def send(self, data: bytes):
        """Send one datagram (audio.out or a brain->gateway control).
        Guarded so a dead peer can't raise into a pipeline.

        SERIALIZED, and the lock is not optional. SEQPACKET makes each datagram atomic
        ON THE WIRE, but that says nothing about two coroutines calling sock_sendall on
        one fd: asyncio registers at most ONE writer per fd, so the second call's
        _add_writer cancels the first's handle and the first future is never resolved.
        Its awaiting coroutine then blocks forever.

        That is not theoretical here. The output transport's MediaSender calls this via
        write_audio_frame continuously, while the receive loop calls send_control() for
        the hello ack and sip_server for call.hangup. Whenever the UDS send buffer is
        full (gateway stalled), the audio sender is the one left hanging — the call goes
        silent with nothing logged, because no exception is ever raised."""
        if not (self._connected and not self._closing):
            return
        async with self._send_lock:
            # Re-check: close() can land while we waited for the lock.
            if not (self._connected and not self._closing):
                return
            try:
                loop = asyncio.get_event_loop()
                await loop.sock_sendall(self._sock, data)
            except Exception as e:  # noqa: BLE001 — dead peer must not kill the pipeline
                logger.warning(f"{self}: send failed: {e!r}")

    async def send_control(self, msg: dict):
        """Send a brain->gateway control message (e.g. call.hangup). send() serializes
        it against the output side's audio."""
        try:
            await self.send(encode_control(msg))
        except (TypeError, ValueError) as e:
            logger.warning(f"send_control: undeliverable message {msg!r}: {e}")

    def close(self):
        """Close the socket for good (process shutdown / EOF cleanup). Idempotent."""
        if self._connected and not self._closing:
            self._closing = True
            try:
                self._sock.close()
            except Exception:  # noqa: BLE001
                pass
            self._connected = False

    # ---- the one persistent receive loop -----------------------------------

    async def run(self):
        """Own the connection for the whole process: announce it, pump datagrams
        until EOF, then announce the disconnect. Returns when the gateway hangs up.

        The server awaits this as its top-level coroutine; per-call pipelines are
        launched from the on_call_state handler as background tasks, so this loop
        keeps dispatching control + routing audio across the lifetime of every call.
        """
        await self._call_event_handler("on_client_connected")
        try:
            await self._receive_messages()
        finally:
            if not self._closing and self.unsupported_proto is None:   # else we leave
                await self._call_event_handler("on_client_disconnected")

    async def _receive_messages(self):
        loop = asyncio.get_event_loop()
        try:
            while True:
                data = await loop.sock_recv(self._sock, MAX_FRAME_BYTES)
                if not data:  # EOF: gateway closed the socket
                    break
                frame = await self._serializer.deserialize(data)
                if frame is None:
                    continue
                if isinstance(frame, SipControlFrame):
                    await self._handle_control(frame.control or {})
                    if self.unsupported_proto is not None:
                        break
                elif isinstance(frame, SipInputAudioFrame):
                    sink = self._audio_sink
                    if sink is not None and frame.stream == sink.stream:
                        await sink.push_audio_frame(frame)
                    # else: no active call, or not its audio -> drop it.
                else:
                    logger.debug(f"{self}: dropping non-audio/control frame {frame}")
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            logger.error(f"{self}: receive loop error: {e.__class__.__name__} ({e})")

    async def _handle_control(self, msg: dict):
        mtype = msg.get("type")
        if mtype == "hello":
            # Ours back: a gateway of another version logs that it is talking to us.
            if not self._hello_acked:
                self._hello_acked = True
                await self.send(encode_control(
                    {"type": "hello", "proto": PROTO_VERSION, "role": "brain"}))
            await self._call_event_handler("on_hello", msg)
            if msg.get("proto") != PROTO_VERSION:
                self.unsupported_proto = repr(msg.get("proto"))
        elif mtype == "call.incoming":
            call_id, stream = msg.get("call_id"), msg.get("stream")
            if isinstance(call_id, str) and valid_stream(stream):
                self._streams[call_id] = cast(int, stream)
            await self._call_event_handler("on_call_incoming", msg)
        elif mtype == "call.state":
            # `replay` is strictly the JSON literal true: a gateway that predates the
            # reconnect replay never sends it, and anything else is a live event.
            await self._call_event_handler("on_call_state", msg.get("call_id"),
                                           msg.get("state"), msg.get("replay") is True)
            if msg.get("state") == "disconnected":
                self._streams.pop(msg.get("call_id"), None)
        elif mtype == "dtmf":
            await self._call_event_handler("on_dtmf", msg.get("call_id"), msg.get("digit"))
        elif mtype == "error":
            # Something we sent was not acted on; the call goes on. Ordinary as a call
            # ends (we had not heard yet), a fault of ours otherwise.
            late = msg.get("code") in ("no_such_call", "wrong_stream")
            logger.log("DEBUG" if late else "WARNING",
                       f"gateway error {msg.get('code')!r}: {msg.get('message')!r}")
        else:
            logger.debug(f"{self}: ignoring control type {mtype!r}")


class SipGatewayInputTransport(BaseInputTransport):
    """Per-call input side. Does NOT own the socket or a receive loop: it just wires
    itself in as the persistent connection's current audio sink while the pipeline
    runs, and out again on teardown. The connection's receive loop pushes caller
    audio into this transport's queue (via push_audio_frame) from there."""

    def __init__(self, transport: BaseTransport, connection: SipConnection,
                 params: SipGatewayParams, **kwargs):
        super().__init__(params, **kwargs)
        self._transport = transport
        self._connection = connection
        self._params: SipGatewayParams = params  # the base types it TransportParams; ours carries the serializer
        self._started = False

    @property
    def stream(self) -> int | None:
        """The stream number of this transport's call: whose audio it takes."""
        return self._params.serializer.stream if self._params.serializer else None

    async def start(self, frame: StartFrame):
        await super().start(frame)
        if self._started:
            return
        self._started = True
        # set_transport_ready creates the audio-in queue + consumer task; do it
        # BEFORE registering as the sink so the queue exists for the first datagram.
        await self.set_transport_ready(frame)
        self._connection.set_audio_sink(self)
        # Pipeline-internal parity with the WebSocket transport (nothing consumes it
        # today, but pipecat convention emits it when a client's media is available).
        await self.push_frame(ClientConnectedFrame())

    def _deregister(self):
        # Only clear the sink if it is still us — a replacement call may already have
        # claimed it (the server cancels-then-builds, so this is belt-and-braces).
        if self._connection.current_sink is self:
            self._connection.set_audio_sink(None)

    async def stop(self, frame: EndFrame):
        self._deregister()
        await super().stop(frame)

    async def cancel(self, frame: CancelFrame):
        self._deregister()
        await super().cancel(frame)

    async def cleanup(self):
        self._deregister()
        await super().cleanup()
        await self._transport.cleanup()


class SipGatewayOutputTransport(PausablePlayout, BaseOutputTransport):
    """Per-call output side. Cuts playout into 640-byte protocol frames, hands each to
    the serializer, and paces the result at real time over the persistent connection.
    Structured like FastAPIWebsocketOutputTransport minus the WAV-header path. Its
    teardown does NOT close the socket.

    Every brain->gateway frame — audio, control, interruptions — leaves through
    _write_frame, so SipProtocolSerializer is the ONE definition of the wire format."""

    def __init__(self, transport: BaseTransport, connection: SipConnection,
                 params: SipGatewayParams, **kwargs):
        super().__init__(params, **kwargs)
        self._transport = transport
        self._connection = connection
        self._params: SipGatewayParams = params  # the base types it TransportParams; ours carries the serializer
        # Real-time media clock, computed on StartFrame: one 640-byte frame per 20 ms.
        #
        # This used to say "FastAPI uses interval/2 (2x realtime) because a WS client
        # buffers". That is FALSE, and the /2 is what made it tempting: pipecat writes
        # `(self.audio_chunk_size / self.sample_rate) / 2` (fastapi.py:456) where
        # audio_chunk_size is in BYTES (base_output.py:136), so the /2 is the S16LE
        # bytes->samples correction, NOT a burst. At 640 B / 16 kHz that is
        # (640/16000)/2 = 0.02 s — the same 20 ms our spelling below produces.
        #
        # The clock itself is still ours to keep: BaseOutputTransport paces nothing
        # (base_output.py:896-923), so fastapi/websocket-server/websocket-client/tavus
        # each hand-roll exactly this. And we keep OUR spelling because the two agree
        # only while audio_out_10ms_chunks == 2: pipecat's interval is per INCOMING
        # chunk, ours is per OUTGOING 640-byte datagram, and write_audio_frame sleeps
        # once per datagram. At audio_out_10ms_chunks=4 pipecat's formula would sleep
        # 40 ms per 20 ms datagram — half real time — while ours stays right.
        self._send_interval = 0.0
        self._next_send_time = 0.0
        # Re-packetization remainder. NOT a duplicate of the base class's chunking:
        # MediaSender.handle_audio_frame cuts the TTS path to audio_chunk_size = 640 B
        # (base_output.py:595-621), but two base-class paths call write_audio_frame
        # DIRECTLY with a whole unchunked buffer:
        #   * _send_silence on EndFrame (base_output.py:885-894) — one frame of
        #     sample_rate * 2 * audio_out_end_silence_secs bytes, i.e. 64000 B here with
        #     the default 2 s (base_transport.py:75). Every graceful teardown hits this.
        #   * _write_dtmf_audio (base_output.py:303-316) — one whole 16000 B tone.
        # Without the loop below either becomes a single datagram the pause cannot stop
        # in, seconds of audio ahead of the send clock -- and one over 65,536 bytes (a
        # longer audio_out_end_silence_secs) the gateway drops whole.
        self._audio_send_buffer = bytearray()
        self._started = False
        # The playout pause (barge_pause.BargeInPauser) is PausablePlayout's: the write
        # loop below holds between two 640-byte datagrams, so what has not been written
        # stays where it is -- this frame's remainder in _audio_send_buffer, the rest in
        # MediaSender's queue -- and plays from that sample on resume. The gateway's
        # playout queue holds about one frame of what was written (the send clock runs at
        # real time, one frame ahead), so the caller hears the stop within ~40 ms; it has
        # no pause control and needs none.

    async def setup(self, setup: FrameProcessorSetup):
        await super().setup(setup)
        # setup(), not start(), and the FrameProcessorSetup rather than the StartFrame:
        # FrameSerializer.setup takes a FrameProcessorSetup since 1.8.0 and every one of
        # pipecat's own serializers now reads it (twilio/plivo/vonage/genesys/exotel/
        # telnyx all do `self._params.sample_rate or setup.audio_in_sample_rate`).
        # Handing it a StartFrame was silent only because neither of OUR serializers
        # overrides setup at all — the inherited `pass` swallowed the wrong type — so the
        # first serializer written to the documented contract would have raised on
        # setup.task_manager/.clock/.pipeline_worker, or worse, read
        # setup.audio_out_sample_rate and got the TASK's 24000 instead of this
        # transport's 16000. Mirrors fastapi.py:448-461.
        #
        # The INPUT transport deliberately does not do this too: both directions of a
        # call share ONE SipProtocolSerializer (sip_server builds it per call), so
        # setting it up twice would be setting up the same object twice. pipecat's transports each own their instance, which is why fastapi
        # calls it on both sides.
        if self._params.serializer:
            await self._params.serializer.setup(setup)

    async def start(self, frame: StartFrame):
        await super().start(frame)
        if self._started:
            return
        self._started = True
        # One 20 ms frame every 20 ms (BYTES_PER_FRAME/2 samples / sample_rate).
        # Left here rather than moved up with the serializer: sample_rate is already
        # final in setup(), but arming the send clock belongs beside
        # set_transport_ready — the transport starts pacing from the same instant it
        # declares itself ready to write.
        self._send_interval = (BYTES_PER_FRAME / 2) / self.sample_rate
        await self.set_transport_ready(frame)

    # stop/cancel/cleanup must NOT close the socket or touch the receive loop — the
    # connection outlives this per-call transport. stop/cancel are the base teardown plus
    # PausablePlayout's (it lifts a pause).

    async def cleanup(self):
        await super().cleanup()
        await self._transport.cleanup()

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        # PausablePlayout (next in line) tracks the reply's tail and drops a pause on
        # an interruption.
        await super().process_frame(frame, direction)
        if isinstance(frame, InterruptionFrame):
            # Barge-in. Drop any partially buffered playout so stale PCM isn't replayed
            # (the media sender already dropped its queued chunks), reset the clock, and
            # hand the interruption to the serializer, which makes it an audio.clear — the
            # hook pipecat's Twilio serializer uses for {"event":"clear"} and
            # fastapi.py:508-515 wires up.
            self._audio_send_buffer.clear()
            await self._write_frame(frame)
            self._next_send_time = 0.0

    async def send_message(
        self, frame: "OutputTransportMessageFrame | OutputTransportMessageUrgentFrame"
    ):
        await self._write_frame(frame)

    async def _write_frame(self, frame: Frame):
        """The ONE brain->gateway path: serialize the frame, put the datagram on the
        socket. Audio, control and interruptions all come through here.

        Audio used to call encode_audio() directly and skip the serializer entirely,
        which left SipProtocolSerializer.serialize's audio and InterruptionFrame
        branches unreachable while still LOOKING authoritative. There is no performance
        case for the shortcut either: one extra frame object and coroutine per 20 ms is
        nothing beside the sleep and the sendall it sits next to.

        The serializer must return bytes here (the protocol is binary-only); a str would
        only surface as a per-datagram send warning."""
        if self._connection.is_closing or not self._connection.is_connected:
            return
        if not self._params.serializer:
            return
        try:
            # The protocol is binary-only (above): the serializer's declared str|bytes
            # is a bytes here -- a str would only surface as a send warning.
            datagram = cast(bytes, await self._params.serializer.serialize(frame))
        except Exception as e:  # noqa: BLE001 — one bad frame must not kill the call
            logger.error(f"{self}: serializing {frame}: {e.__class__.__name__} ({e})")
            return
        if datagram:
            await self._connection.send(datagram)

    async def write_audio_frame(self, frame) -> bool:
        if self._connection.is_closing or not self._connection.is_connected:
            return False
        self._audio_send_buffer.extend(bytes(frame.audio))
        # One bound for every pause this write waits on, datagram after datagram: the
        # whole call is what MediaSender's write timeout measures.
        deadline = self.write_deadline()
        while len(self._audio_send_buffer) >= BYTES_PER_FRAME:
            if not await self._wait_if_paused(deadline) \
                    or len(self._audio_send_buffer) < BYTES_PER_FRAME:
                # An interruption dropped the pause and cleared the buffer: what this
                # frame had left was not written. (Unlike /talk, the buffer goes whole,
                # an uninterruptible frame's included: at most one datagram's worth.)
                return False
            chunk = bytes(self._audio_send_buffer[:BYTES_PER_FRAME])
            del self._audio_send_buffer[:BYTES_PER_FRAME]
            # Cut BEFORE tagging: the tag and stream are per datagram, so pipecat's own
            # fixed_audio_packet_size trick (chunk the SERIALIZED payload,
            # fastapi.py:578-587) would slice them off every frame but the first.
            # Re-wrap in the class we were handed, as base_output.py:610-618 does, so the
            # serializer sees the same frame type the pipeline produced.
            await self._write_frame(type(frame)(
                chunk, sample_rate=frame.sample_rate, num_channels=frame.num_channels))
            self._wrote(self._send_interval, frame)
            await self._write_audio_sleep()
        return True

    async def _write_audio_sleep(self):
        """Pace the playout to the real-time media clock (drift-corrected).

        One frame ahead at most, and barge_pause.py depends on it: after the first two
        go back to back, each datagram goes out in its own 20 ms slot, so the gateway's
        playout queue never holds more than about one frame beyond the one playing, and
        a playout pause is audible within ~40 ms with no pause control at the gateway.
        The gateway would queue a burst (up to 60 s), but it has no pause: a send clock
        that kept a lead there (the SIP stutter fix that was held off) would play that
        lead through every pause. audio.clear is no way out, since what it drops is gone
        and a pause has to resume from that sample."""
        now = time.monotonic()
        sleep_duration = max(0.0, self._next_send_time - now)
        await asyncio.sleep(sleep_duration)
        if sleep_duration == 0.0:
            self._next_send_time = time.monotonic() + self._send_interval
        else:
            self._next_send_time += self._send_interval


class SipGatewayTransport(BaseTransport):
    """teaport-sip PER-CALL transport: one SipGatewayInputTransport + one
    SipGatewayOutputTransport bound to a persistent SipConnection. Built when a call
    is confirmed, torn down when it disconnects — the connection is untouched.

    Call-control event handlers live on the SipConnection (persistent), NOT here, so
    they survive across the per-call transports coming and going."""

    def __init__(self, connection: SipConnection, params: SipGatewayParams,
                 input_name: str | None = None, output_name: str | None = None):
        super().__init__(input_name=input_name, output_name=output_name)
        self._connection = connection
        self._params = params
        self._input = SipGatewayInputTransport(
            self, self._connection, self._params, name=self._input_name
        )
        self._output = SipGatewayOutputTransport(
            self, self._connection, self._params, name=self._output_name
        )

    def input(self) -> SipGatewayInputTransport:
        return self._input

    def output(self) -> SipGatewayOutputTransport:
        return self._output

    async def send_control(self, msg: dict):
        """Delegate a brain->gateway control message to the connection's socket."""
        await self._connection.send_control(msg)


def make_sip_params(serializer: SipProtocolSerializer | None = None) -> SipGatewayParams:
    """SipGatewayParams for the SIP media contract: 16 kHz mono both ways, 20 ms
    output frames (audio_out_10ms_chunks=2 -> 640-byte writes), no WAV header.

    `serializer` covers the WHOLE brain->gateway wire format — audio, control and
    interruptions all reach it via SipGatewayOutputTransport._write_frame — so
    substituting one here really does swap the protocol. It also says whose call this is
    (its stream and call_id): one made without them hears and says nothing."""
    return SipGatewayParams(
        audio_in_enabled=True,
        audio_out_enabled=True,
        audio_in_sample_rate=PIPELINE_SAMPLE_RATE,
        audio_out_sample_rate=PIPELINE_SAMPLE_RATE,
        audio_out_channels=1,
        audio_out_10ms_chunks=2,  # 2 * 320 B = 640 B = one 20 ms protocol frame
        serializer=serializer or SipProtocolSerializer(),
    )
