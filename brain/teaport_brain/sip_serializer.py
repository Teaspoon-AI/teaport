# SPDX-License-Identifier: MIT
#
# teaport — teaport-sip socket wire serializer (protocol 1)
#
# Wire format between the teaport-sip GATEWAY (C++/GPL, PJSIP-linked) and this
# Pipecat brain (MIT). The gateway is the AF_UNIX SOCK_SEQPACKET *server*; the
# brain is the *client* (see sip_transport.py). SEQPACKET preserves message
# boundaries, so exactly one protocol frame rides per datagram:
#
#   +--------+----------------------------+
#   | type   | payload                    |
#   | 1 byte | 0..N bytes                 |
#   +--------+----------------------------+
#
#   0x01 MSG_CONTROL   both      UTF-8 JSON object, flat, has "type"
#   0x20 MSG_AUDIO_IN  gw->brain stream, then caller audio (S16LE PCM 16k mono, 640B/20ms)
#   0x21 MSG_AUDIO_OUT brain->gw stream, then playout audio (S16LE PCM 16k mono)
#
# `stream` is the call's stream number (uint32, little-endian), from its call.incoming.
# Every call has another one, so audio still on its way as a call ends is told from the
# next call's: the gateway drops what is not for the current call, and so do we
# (SipConnection._receive_messages). (Protocol 0 had audio as 0x10/0x11 with no stream;
# a gateway that speaks it, teaport-sip before 0.7.0, is refused at its hello.)
#
# The wire rate EQUALS the pipeline rate (16 kHz), so — unlike the OpenClaw
# gateway_serializer's 24 kHz relay — there is NO resampling here. Outbound TTS
# is 24 kHz, but the SipGatewayOutputTransport is configured with
# audio_out_sample_rate=16000, so BaseOutputTransport resamples 24k->16k and
# hands us exactly 640-byte OutputAudioRawFrames; we only tag them.
#
# Direction of conversion (mirrors gateway_serializer.py):
#   brain -> gateway (serialize):
#       OutputAudioRawFrame                 -> 0x21 + stream + raw PCM16 16k
#       OutputTransportMessage[Urgent]Frame -> 0x01 + JSON (brain->gw control only)
#       InterruptionFrame                   -> 0x01 + audio.clear (drop what is unplayed)
#   gateway -> brain (deserialize):
#       0x20 + stream + PCM -> SipInputAudioFrame(16000, 1ch, stream)
#       0x01 + JSON         -> SipControlFrame(control=<dict>)   (dispatched by the transport)
#
# This file is the SINGLE definition of that wire format, and the transport keeps it
# that way: SipGatewayOutputTransport routes audio, control and interruptions alike
# through _write_frame -> serialize(). It briefly did not — audio called encode_audio()
# directly — which made the two branches above dead code that still read as normative.
# Note the transport cuts playout into 640-byte frames BEFORE calling serialize(), because
# the type tag and stream are per datagram: the chunk-after-serialize approach pipecat
# offers (params.fixed_audio_packet_size) would leave them on the first slice only.
#
# Robustness contract (mirrors gateway_serializer.py): one malformed datagram
# from the socket must NEVER kill the session — anything we can't parse is logged
# and dropped, never raised.

import json
import struct
from dataclasses import dataclass

from loguru import logger

from pipecat.frames.frames import (
    Frame,
    InputAudioRawFrame,
    InterruptionFrame,
    OutputAudioRawFrame,
    OutputTransportMessageFrame,
    OutputTransportMessageUrgentFrame,
    SystemFrame,
)
from pipecat.serializers.base_serializer import FrameSerializer

# One-byte frame type tags (must match teaport-sip/src/ipc/protocol.h).
MSG_CONTROL = 0x01
MSG_AUDIO_IN = 0x20
MSG_AUDIO_OUT = 0x21

# The one protocol version spoken here, as in `hello`.
PROTO_VERSION = 1

# What follows the tag of an audio datagram: the call's stream number.
_STREAM = struct.Struct("<I")
STREAM_BYTES = _STREAM.size

# Media contract: S16LE PCM, 16 kHz mono, 20 ms == 320 samples == 640 bytes.
PIPELINE_SAMPLE_RATE = 16000
BYTES_PER_FRAME = 640

# brain -> gateway control types the protocol defines. Anything else a processor
# might emit (e.g. an OpenClaw-style {"type":"transcript"} / {"type":"clear"})
# is NOT part of the protocol and is dropped rather than put on the wire.
_BRAIN_CONTROL_TYPES = frozenset({"hello", "call.answer", "call.hangup", "audio.clear",
                                  "audio.mark"})


@dataclass
class SipInputAudioFrame(InputAudioRawFrame):
    """Caller audio, with the stream number (the call) it came under."""

    stream: int = 0


@dataclass
class SipControlFrame(SystemFrame):
    """Carries a decoded gateway->brain control message (0x01 payload).

    Returned by ``deserialize`` and consumed by the input transport's receive
    loop, which dispatches it to the transport's call-control event handlers. It
    is never pushed through the pipeline, so it needs no special handling
    downstream — but it subclasses SystemFrame so an accidental push is benign.
    """

    control: dict | None = None


def encode_control(msg: dict) -> bytes:
    """0x01 + UTF-8 JSON. Raises only on a non-serializable dict (caller guards)."""
    return bytes([MSG_CONTROL]) + json.dumps(msg, ensure_ascii=False).encode("utf-8")


def valid_stream(stream) -> bool:
    """Whether `stream` is a stream number an audio datagram can carry."""
    return type(stream) is int and 0 < stream <= 0xFFFFFFFF


def encode_audio(stream: int, pcm: bytes) -> bytes:
    """0x21 + the call's stream + raw PCM16, in whole samples. The gateway takes any size
    up to a 65,536-byte datagram and drops a longer one; the transport sends 20 ms
    (BYTES_PER_FRAME) at a time, which is what lets a playout pause stop it that fast."""
    return bytes([MSG_AUDIO_OUT]) + _STREAM.pack(stream) + bytes(pcm)


class SipProtocolSerializer(FrameSerializer):
    """teaport-sip protocol 1 <-> Pipecat frames, at 16 kHz, no resampling.

    One per call for the way out: everything a call's pipeline sends names that call, its
    audio by `stream` and its audio.clear by `call_id`. Without them (the connection's own,
    which only deserializes) there is no call, and audio and interruptions go nowhere."""

    def __init__(self, sample_rate: int = PIPELINE_SAMPLE_RATE, *,
                 stream: int | None = None, call_id: str | None = None):
        super().__init__()
        self._sample_rate = sample_rate
        self.stream = stream
        self.call_id = call_id

    # ---- brain -> gateway --------------------------------------------------

    async def serialize(self, frame: Frame):
        if isinstance(frame, OutputAudioRawFrame):
            # Already 16 kHz by now (audio_out_sample_rate=16000) and already cut to
            # exactly BYTES_PER_FRAME by the transport. Tag as playout.
            return None if self.stream is None else encode_audio(self.stream, frame.audio)
        if isinstance(frame, InterruptionFrame):
            # Reached on every barge-in (the output transport's process_frame routes
            # it here): the gateway drops what it has not played yet. That is a frame or
            # two at the transport's real-time pace.
            if self.call_id is None:
                return None
            return encode_control({"type": "audio.clear", "call_id": self.call_id})
        if isinstance(frame, (OutputTransportMessageUrgentFrame, OutputTransportMessageFrame)):
            if self.should_ignore_frame(frame):  # drop RTVI protocol messages
                return None
            msg = frame.message
            if not isinstance(msg, dict) or msg.get("type") not in _BRAIN_CONTROL_TYPES:
                # Not a brain->gateway control message — don't put it on the wire (the
                # gateway would only answer with an `error`).
                return None
            try:
                return encode_control(msg)
            except (TypeError, ValueError):
                return None
        return None

    # ---- gateway -> brain --------------------------------------------------

    async def deserialize(self, data):
        # SEQPACKET always delivers bytes; never let one bad datagram raise.
        if not isinstance(data, (bytes, bytearray)) or len(data) == 0:
            return None
        tag = data[0]
        payload = bytes(data[1:])

        if tag == MSG_AUDIO_IN:
            if len(payload) < STREAM_BYTES or (len(payload) - STREAM_BYTES) % 2 != 0:
                # No whole stream number, or half a sample — drop rather than corrupt.
                logger.warning(
                    f"sip serializer: dropping malformed audio datagram ({len(data)} bytes)"
                )
                return None
            return SipInputAudioFrame(
                audio=payload[STREAM_BYTES:], sample_rate=self._sample_rate, num_channels=1,
                stream=_STREAM.unpack_from(payload)[0],
            )

        if tag == MSG_CONTROL:
            try:
                msg = json.loads(payload)
            except (json.JSONDecodeError, TypeError, UnicodeDecodeError):
                logger.warning("sip serializer: dropping unparseable control datagram")
                return None
            if not isinstance(msg, dict):
                logger.warning(f"sip serializer: ignoring non-object control: {msg!r}")
                return None
            return SipControlFrame(control=msg)

        logger.warning(f"sip serializer: dropping datagram with unknown tag 0x{tag:02x}")
        return None
