#
# The phone path end to end, with no phone line: the REAL brain (teaport-brain, its
# SIP front-end finding the gateway's socket through TEAPORT_SIP_SOCKET, as the unit
# runs it) against the fake gateway (fake_sip_gateway.py) and a stand-in engine + LLM
# (fake_engine.py).
#
# The brain's services are the real ones -- stt.py, engine_tts.py, the OpenAI LLM
# service, VAD, Smart Turn, the session arbiter -- talking their real wire protocols to
# fake_engine; only what is at the far end of each socket is fake. So this covers what
# the unit tests around it stub out: the serializer and transport on a real SEQPACKET
# socket, the per-call bring-up and teardown, the greeting, a turn transcribed and
# answered, the STT slot handed back at hangup, and a brain restarted under a live call.
#
#   1. A call is answered and greeted, the caller's question is transcribed and
#      answered, and hanging up frees the engine's single STT slot.
#   2. A caller who hangs up in the middle of the reply: the brain stops talking, frees
#      the slot, and the next call on the same connection is greeted from scratch.
#   3. The brain is killed mid-call. The gateway keeps the call up and replays it to the
#      next brain (hello, then call.incoming + call.state with "replay": true, before any
#      audio), which resumes it with the apology rather than a fresh hello, and goes on
#      to answer the caller.
#
# Plus the fake gateway's own contract, with a bare socket for a brain (4-8): the
# brain-side tests above are only as good as the harness is faithful.
#
# Run: python test_sip_fake_gateway.py
#
import asyncio
import json
import os
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
BRAIN = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import pinned_pipecat  # noqa: F401,E402  — refuse to pass against the wrong pipecat

from fake_engine import DEFAULT_TRANSCRIPT, FakeEngine  # noqa: E402
import fake_sip_gateway  # noqa: E402
from fake_sip_gateway import (  # noqa: E402
    BYTES_PER_FRAME, MSG_AUDIO_IN, MSG_AUDIO_OUT, MSG_CONTROL, PLAYOUT_QUEUE_BYTES,
    FakeSipGateway, run_call)
from tempdirs import short_tempdir  # noqa: E402

QUESTION_WAV = os.path.join(BRAIN, "test", "question.wav")


class Rig:
    """Fake engine + fake gateway in this process, teaport-brain as a child process --
    the unit's own entry point, whose SIP front-end finds the gateway's socket and asks
    the session arbiter for the engine per call -- so a restart can be a real SIGKILL."""

    def __init__(self, **gw_kw):
        self.dir = short_tempdir("teaport-fsg-")
        self.sock = os.path.join(self.dir, "gw.sock")
        self.engine = FakeEngine()
        self.gw = FakeSipGateway(self.sock, **gw_kw)
        self.brains: list[subprocess.Popen] = []
        self.logs: list[str] = []

    async def __aenter__(self):
        await self.engine.start()
        await self.gw.start()
        return self

    async def __aexit__(self, exc_type, *exc):
        await self.gw.close()
        for p in self.brains:
            # teaport-brain outlives a gateway (it looks for the socket again), so it is
            # stopped as systemd stops it.
            if p.poll() is None:
                p.terminate()
            try:
                p.wait(timeout=15)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        await self.engine.close()
        if exc_type is not None:
            for path in self.logs:
                with open(path, encoding="utf-8", errors="replace") as f:
                    tail = f.readlines()[-60:]
                print(f"--- {path} (tail) ---\n" + "".join(tail), file=sys.stderr)
        shutil.rmtree(self.dir, ignore_errors=True)

    def start_brain(self) -> subprocess.Popen:
        env = {k: v for k, v in os.environ.items()
               if k not in ("GATEWAY_TOKEN", "TEAPORT_AUDIO_DUMP")}
        env["TEAPORT_ALLOW_NO_AUTH"] = "1"   # no token: nothing here uses /talk (#477)
        env.update(self.engine.env_for())
        with socket.socket() as s:   # a free port for /talk, which nothing here uses
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        env.update({
            "PYTHONPATH": BRAIN,
            "TEAPORT_SIP_SOCKET": self.sock,
            "BRAIN_PORT": str(port),
            "LOGURU_LEVEL": "INFO",
        })
        log = os.path.join(self.dir, f"brain-{len(self.brains) + 1}.log")
        self.logs.append(log)
        with open(log, "w") as out:
            p = subprocess.Popen([sys.executable, "-u", "-m", "teaport_brain.gateway_server",
                                  "--host", "127.0.0.1", "--port", str(port)],
                                 cwd=BRAIN, env=env, stdout=out, stderr=subprocess.STDOUT)
        self.brains.append(p)
        return p


def _log_time(line: str) -> float:
    """Seconds of the day of a loguru line ("2026-11-03 11:15:02.249 | ..."), colours
    or not (loguru colours its lines on CI)."""
    h, m, sec = re.search(r"(\d{2}):(\d{2}):(\d{2}\.\d+)", line).groups()
    return int(h) * 3600 + int(m) * 60 + float(sec)


async def wait_until(pred, timeout=10.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if pred():
            return True
        await asyncio.sleep(0.05)
    return pred()


def user_texts(engine):
    """Every user message the LLM was asked to answer, newest request last."""
    return [m.get("content") for req in engine.llm_requests for m in req[-1:]
            if m.get("role") == "user"]


# --- 1-3. the real brain ----------------------------------------------------------

async def test_a_sigterm_right_after_a_call_the_brain_ended_stops_it_at_once():
    # #284: a brain with no model answers a call with its "not set up" line and hangs up
    # itself; a SIGTERM straight after (a deploy, `teaport sip restart`) used to be eaten
    # by the call's teardown, and the brain ran on until systemd's SIGKILL. It must stop
    # as promptly as an idle brain does.
    async with Rig() as rig:
        env_for = rig.engine.env_for
        rig.engine.env_for = lambda: {k: v for k, v in env_for().items()
                                      if k not in ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL")}
        p = rig.start_brain()
        assert await rig.gw.wait_brain(60), "teaport-brain never connected to the gateway"

        def log() -> str:
            with open(rig.logs[-1], encoding="utf-8", errors="replace") as f:
                return f.read()

        # First, left alone: the call's own teardown runs to its end (the runner waited
        # out, the settle, the session-end reclaim) though the gateway's `disconnected`
        # for the hangup cancels the bring-up that started it.
        call = await rig.gw.place_call()
        await asyncio.wait_for(call.ended.wait(), 60)
        assert call.ended_by == "brain", call.ended_by
        assert await wait_until(lambda: "session-end reclaim" in log(), 15), \
            "the brain-ended call's teardown was cut short: no session-end reclaim"
        # And its claim on the box goes only at the end of that teardown (runner waited
        # out, then the 0.3 s settle), not at the `disconnected` that cut the bring-up:
        # a conversation on hold for the call would come back onto the STT slot early.
        stamps = {}
        for line in log().splitlines():
            for key, needle in (("down", "tearing down the per-call pipeline (no model"),
                                ("free", f"call {call.call_id}: lets the box go")):
                if needle in line and key not in stamps:
                    stamps[key] = _log_time(line)
        assert set(stamps) == {"down", "free"}, stamps
        assert stamps["free"] - stamps["down"] >= 0.25, \
            f"the claim went {stamps['free'] - stamps['down']:.3f}s into the teardown"
        # Then a SIGTERM straight after the next one's hangup.
        call = await rig.gw.place_call()
        await asyncio.wait_for(call.ended.wait(), 60)
        assert call.ended_by == "brain", call.ended_by
        t0 = time.monotonic()
        p.terminate()
        while p.poll() is None and time.monotonic() - t0 < 30:
            await asyncio.sleep(0.05)
        took = time.monotonic() - t0
        assert p.poll() is not None, f"teaport-brain still running {took:.1f}s after SIGTERM"
        assert took < 5.0, f"teaport-brain took {took:.1f}s to stop after SIGTERM"
        # Stopped through its shutdown, not killed: uvicorn re-raises the SIGTERM it took.
        assert p.returncode == -signal.SIGTERM, p.returncode
        assert "Shutting down" in log(), "uvicorn's shutdown never ran"


async def test_a_call_is_greeted_transcribed_and_answered():
    async with Rig() as rig:
        rig.start_brain()
        assert await rig.gw.wait_brain(60), "teaport-brain never connected to the gateway"
        rec = os.path.join(rig.dir, "bot.wav")
        s = await run_call(rig.gw, caller="+15551234567", wav=QUESTION_WAV,
                           hangup="done", hangup_after=60, record=rec)

        assert {"type": "hello", "proto": 1, "role": "brain"} in s["controls"], s["controls"]
        assert s["greeting_onset"] is not None and s["greeting_onset"] < 8, (
            f"no greeting within 8 s of answer: {s}")
        cue = user_texts(rig.engine)[0]
        assert cue.startswith("(") and "lost" not in cue, (
            f"the first completion was not the greeting cue: {cue!r}")
        assert rig.engine.stt_finals == [DEFAULT_TRANSCRIPT], rig.engine.stt_finals
        assert DEFAULT_TRANSCRIPT in user_texts(rig.engine), (
            f"the caller's words never reached the LLM: {user_texts(rig.engine)}")
        assert s["reply_onset"] is not None and s["reply_onset"] > s["wav_end"] - 0.5, s
        assert s["reply_latency"] < 4, f"answer took {s['reply_latency']} s: {s}"
        assert s["reply_end"] is not None, f"the answer never finished: {s}"
        assert s["ended_by"] == "caller", s
        assert s["violations"] == [] and s["playout_dropped"] == 0, s
        # The caller's turn is an interruption, told to the gateway for this call.
        assert {"type": "audio.clear", "call_id": s["call_id"]} in s["controls"], s["controls"]
        assert os.path.getsize(rec) > 44 + 16000 * 2, "nothing recorded"
        assert await wait_until(lambda: rig.engine.stt_active == 0), (
            "the engine's STT slot is still held after the hangup")


async def test_a_hangup_mid_reply_stops_the_bot_and_the_next_call_starts_fresh():
    async with Rig() as rig:
        brain = rig.start_brain()
        assert await rig.gw.wait_brain(60), "teaport-brain never connected to the gateway"
        s = await run_call(rig.gw, wav=QUESTION_WAV, hangup="mid-reply", mid_reply_s=0.8,
                           hangup_after=60)
        assert s["reply_onset"] is not None, s
        assert s.get("bot_talking_at_hangup") is True, f"hung up after the reply, not in it: {s}"
        assert s["ended_by"] == "caller", s

        # The brain stops sending for the dead call (a few in-flight frames at most).
        stray = rig.gw.stray_audio_out
        await asyncio.sleep(1.0)
        assert rig.gw.stray_audio_out - stray <= 5, (
            f"the brain kept playing to a hung-up call ({rig.gw.stray_audio_out} frames)")
        assert await wait_until(lambda: rig.engine.stt_active == 0), "STT slot still held"

        # Same connection, next caller: a fresh pipeline that greets from scratch.
        cues_before = len(user_texts(rig.engine))
        s2 = await run_call(rig.gw, caller="+15559876543", hangup_after=30)
        assert s2["greeting_onset"] is not None, f"the next call was not greeted: {s2}"
        cue = user_texts(rig.engine)[cues_before]
        assert cue.startswith("(") and "lost" not in cue, cue
        assert rig.gw.connects == 1 and brain.poll() is None, "the connection did not survive"
        assert rig.gw.violations == [], rig.gw.violations


async def test_a_brain_killed_mid_call_is_replayed_the_call_and_resumes_it():
    async with Rig() as rig:
        first = rig.start_brain()
        assert await rig.gw.wait_brain(60), "teaport-brain never connected to the gateway"
        call = await rig.gw.place_call("+15551234567")
        assert await call.wait_bot_speech(0, 20) is not None, "no greeting"
        assert await call.wait_bot_quiet(1.0, 20) is not None

        first.send_signal(signal.SIGKILL)
        first.wait(timeout=10)
        assert await wait_until(lambda: rig.gw.brain_gone.is_set()), "EOF never seen"
        assert not call.ended.is_set(), "the gateway dropped the call with the brain"
        heard_before = len(call.bot_onsets)
        texts_before = len(user_texts(rig.engine))

        rig.start_brain()
        assert await rig.gw.wait_brain(60), "the restarted teaport-brain never reconnected"
        # The handshake, exactly: hello, then the call as it stands, all flagged.
        second = [m for n, m in rig.gw.sent if n == 2][:3]
        assert [m["type"] for m in second] == ["hello", "call.incoming", "call.state"], second
        assert all(m.get("replay") is True for m in second), second
        assert second[1]["call_id"] == call.call_id and second[1]["from"] == call.from_uri
        assert second[2]["state"] == "confirmed", second[2]

        # Resumed: the AI disclosure first (ai_disclosure.py: every call, resumed too),
        # then the apology, not a hello from scratch.
        assert await call.wait_bot_speech(call.t, 30) is not None, (
            "the restarted brain never spoke to the replayed call")
        assert await wait_until(lambda: len(user_texts(rig.engine)) > texts_before, 30), (
            "the restarted brain never asked for its greeting")
        assert "lost" in user_texts(rig.engine)[-1], (
            f"the resumed call was greeted from scratch: {user_texts(rig.engine)[-1]!r}")
        assert len(call.bot_onsets) > heard_before
        await call.wait_bot_quiet(1.0, 20)

        # ...and it is an ordinary call from there: the caller is heard and answered.
        await call.play_wav(QUESTION_WAV)
        assert await call.wait_bot_speech(call.wav_end - 0.5, 30) is not None, (
            "the resumed call did not answer the caller")
        assert DEFAULT_TRANSCRIPT in user_texts(rig.engine)
        await call.hangup()
        assert await wait_until(lambda: rig.engine.stt_active == 0), "STT slot still held"
        assert rig.gw.violations == [], rig.gw.violations


# --- 4-8. the fake gateway itself, against a bare socket --------------------------

class _Client:
    def __init__(self, path):
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.s.connect(path)
        self.s.setblocking(False)

    async def recv(self, timeout=2.0):
        loop = asyncio.get_running_loop()
        data = await asyncio.wait_for(loop.sock_recv(self.s, 4096), timeout)
        if data and data[0] == MSG_CONTROL:
            return json.loads(data[1:])
        return data

    async def controls_until_audio(self, timeout=2.0):
        out = []
        while True:
            m = await self.recv(timeout)
            if isinstance(m, dict):
                out.append(m)
            elif m and m[0] == MSG_AUDIO_IN:
                assert len(m) == 5 + BYTES_PER_FRAME
                return out
            else:
                raise AssertionError(f"unexpected datagram {m[:8]!r}")

    def send(self, obj):
        self.s.send(bytes([MSG_CONTROL]) + json.dumps(obj).encode())

    def play(self, stream, pcm):
        self.s.send(struct.pack("<BI", MSG_AUDIO_OUT, stream) + pcm)

    async def control(self, *types):
        """The next control message of one of `types`, past audio and other controls."""
        while True:
            m = await self.recv()
            if isinstance(m, dict) and m["type"] in types:
                return m

    def close(self):
        self.s.close()


async def test_the_fake_replays_a_live_call_before_any_audio():
    d = short_tempdir("teaport-fsg-")
    try:
        async with FakeSipGateway(os.path.join(d, "gw.sock")) as gw:
            a = _Client(gw.path)
            assert await gw.wait_brain(2)
            call = await gw.place_call("+15550001111", ring_s=0)
            got = await a.controls_until_audio()
            assert [m["type"] for m in got] == ["hello", "call.incoming", "call.state",
                                                "call.state", "call.state"], got
            assert [m["state"] for m in got[2:]] == ["incoming", "connecting", "confirmed"]
            assert got[0]["replay"] is True and "replay" not in got[1]
            a.close()
            assert await wait_until(lambda: gw.brain_gone.is_set(), 2)
            assert not call.ended.is_set()

            b = _Client(gw.path)
            got = await b.controls_until_audio()
            assert [(m["type"], m.get("state"), m.get("replay")) for m in got] == [
                ("hello", None, True), ("call.incoming", None, True),
                ("call.state", "confirmed", True)], got
            b.send({"type": "call.hangup", "call_id": call.call_id})
            m = await b.control("call.state")
            assert m == {"type": "call.state", "call_id": call.call_id,
                         "state": "disconnected"}, m
            assert call.ended_by == "brain"
            b.close()
            assert await wait_until(lambda: gw.brain_gone.is_set(), 2)

            # A call that has ended is not replayed.
            c = _Client(gw.path)
            assert (await c.recv())["type"] == "hello"
            try:
                extra = await c.recv(0.3)
            except asyncio.TimeoutError:
                extra = None
            assert extra is None, f"an ended call was replayed: {extra}"
            c.close()
    finally:
        shutil.rmtree(d, ignore_errors=True)


async def test_the_fake_as_an_older_gateway_does_not_replay():
    d = short_tempdir("teaport-fsg-")
    try:
        async with FakeSipGateway(os.path.join(d, "gw.sock"), replay=False) as gw:
            a = _Client(gw.path)
            assert await gw.wait_brain(2)
            await gw.place_call(ring_s=0)
            await a.controls_until_audio()
            a.close()
            assert await wait_until(lambda: gw.brain_gone.is_set(), 2)
            b = _Client(gw.path)
            hello = await b.recv()
            assert hello["type"] == "hello" and "replay" not in hello, hello
            m = await b.recv()   # straight to audio: the call is stranded, as it was
            assert isinstance(m, bytes) and m[0] == MSG_AUDIO_IN, m
            b.close()
    finally:
        shutil.rmtree(d, ignore_errors=True)


async def test_the_fake_waits_for_call_answer_without_auto_answer():
    d = short_tempdir("teaport-fsg-")
    try:
        async with FakeSipGateway(os.path.join(d, "gw.sock"), auto_answer=False) as gw:
            a = _Client(gw.path)
            assert await gw.wait_brain(2)
            placing = asyncio.ensure_future(gw.place_call(answer_timeout=5))
            got = [await a.recv() for _ in range(4)]   # hello, call.incoming, incoming, early
            assert [m.get("state") for m in got[2:]] == ["incoming", "early"], got
            await asyncio.sleep(0.3)
            assert not placing.done(), "answered without a call.answer"
            a.send({"type": "call.answer", "call_id": "another-call"})   # ignored
            await asyncio.sleep(0.3)
            assert not placing.done(), "answered by a call.answer for another call"
            # A brain that connects now is replayed the ringing state: early.
            a.close()
            assert await wait_until(lambda: gw.brain_gone.is_set(), 2)
            a = _Client(gw.path)
            got = [await a.recv() for _ in range(3)]
            assert [(m["type"], m.get("state"), m.get("replay")) for m in got] == [
                ("hello", None, True), ("call.incoming", None, True),
                ("call.state", "early", True)], got
            a.send({"type": "call.answer", "call_id": gw.call.call_id})
            call = await asyncio.wait_for(placing, 2)
            assert call.confirmed.is_set()
            # One call at a time: a second one is turned away, and this one goes on.
            second = await gw.place_call("+15550002222", answer_timeout=5)
            assert second.busy and second.ended.is_set() and not second.confirmed.is_set()
            assert call.active and not any(m.get("call_id") == second.call_id
                                           for _, m in gw.sent)
            await call.hangup()

            # A brain that declines the ringing call: it ends there, unanswered, at
            # once -- not as a TimeoutError once the caller would have given up.
            placing = asyncio.ensure_future(gw.place_call(answer_timeout=5))
            assert await wait_until(
                lambda: gw.call is not call and gw.call.state == "early", 2)
            a.send({"type": "call.hangup", "call_id": gw.call.call_id})
            declined = await asyncio.wait_for(placing, 2)
            assert declined.ended.is_set() and not declined.confirmed.is_set()
            assert declined.ended_by == "brain", declined.ended_by
            a.close()
    finally:
        shutil.rmtree(d, ignore_errors=True)


async def test_the_fake_refuses_what_the_real_gateway_does():
    """Told as an `error`, and kept as a violation when it is the brain's fault."""
    d = short_tempdir("teaport-fsg-")
    try:
        async with FakeSipGateway(os.path.join(d, "gw.sock")) as gw:
            a = _Client(gw.path)
            assert await gw.wait_brain(2)
            await gw.place_call(ring_s=0)
            await a.controls_until_audio()
            call_id, stream = gw.call.call_id, gw.call.stream
            for send, code in (
                    (lambda: a.play(stream, bytes(65536)), "too_long"),
                    (lambda: a.play(stream, b"\0"), "bad_audio"),
                    (lambda: a.s.send(bytes([MSG_AUDIO_OUT, 1, 0])), "bad_audio"),
                    (lambda: a.play(stream + 1, bytes(640)), "wrong_stream"),
                    (lambda: a.s.send(b"\x11" + bytes(640)), "unknown_frame"),
                    (lambda: a.s.send(bytes([MSG_CONTROL]) + b"{not json"), "bad_message"),
                    (lambda: a.send({"type": "hello", "proto": 0}), "wrong_proto"),
                    (lambda: a.send({"type": "transcript"}), "unknown_type"),
                    (lambda: a.send({"type": "call.hangup"}), "bad_message"),
                    (lambda: a.send({"type": "audio.mark", "call_id": call_id}), "bad_message")):
                before = len(gw.violations)
                send()
                e = await a.control("error")
                assert e["code"] == code, (code, e)
                assert len(gw.violations) == before + 1, (code, gw.violations)
            assert gw.call.audio_out_frames == 0 and gw.call.active
            # A control for a call that never was is a fault; for one that has ended, not.
            before = len(gw.violations)
            a.send({"type": "audio.clear", "call_id": "never"})
            assert (await a.control("error"))["code"] == "no_such_call"
            assert len(gw.violations) == before + 1, gw.violations
            await gw.call.hangup()
            a.send({"type": "audio.clear", "call_id": call_id})
            assert (await a.control("error"))["code"] == "no_such_call"
            assert len(gw.violations) == before + 1, gw.violations
            a.close()
    finally:
        shutil.rmtree(d, ignore_errors=True)


async def test_the_fake_queues_marks_and_clears_the_playout():
    """Pieces of any size, faster than they play; a mark once what is before it has
    played; audio.clear drops the rest at once, and its marks come back `cleared`."""
    d = short_tempdir("teaport-fsg-")
    loud = struct.pack("<h", 8000) * 1600   # 100 ms
    try:
        async with FakeSipGateway(os.path.join(d, "gw.sock")) as gw:
            a = _Client(gw.path)
            assert await gw.wait_brain(2)
            call = await gw.place_call(ring_s=0)
            t0 = time.monotonic()
            for i in range(2):
                a.play(call.stream, loud)
            a.send({"type": "audio.mark", "call_id": call.call_id, "name": "said"})
            for i in range(20):
                a.play(call.stream, loud)
            a.send({"type": "audio.mark", "call_id": call.call_id, "name": "more"})
            m = await a.control("audio.mark")
            assert (m["name"], m["cleared"]) == ("said", False), m
            assert 0.1 < time.monotonic() - t0 < 1.5, time.monotonic() - t0
            a.send({"type": "audio.clear", "call_id": call.call_id})
            m = await a.control("audio.mark")
            assert (m["name"], m["cleared"]) == ("more", True), m
            assert call.cleared > 0
            heard = call.bot_speech_s
            await asyncio.sleep(0.2)
            assert call.bot_speech_s - heard <= 0.021, "still audible after audio.clear"
            # 60 s fit; what does not is dropped, and said once.
            for i in range(PLAYOUT_QUEUE_BYTES // 64000 + 3):
                a.play(call.stream, bytes(64000))
                await asyncio.sleep(0)
            assert (await a.control("error"))["code"] == "audio_full"
            assert call.playout_dropped >= 1
            a.close()
    finally:
        shutil.rmtree(d, ignore_errors=True)


async def test_the_fake_will_not_take_over_a_socket_in_use():
    """Not by its own path, and not through a symlink to it (/var/run is /run)."""
    d = short_tempdir("teaport-fsg-")
    live = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    try:
        real = os.path.join(d, "real")
        os.mkdir(real)
        os.symlink(real, os.path.join(d, "alias"))
        live.bind(os.path.join(real, "gw.sock"))
        live.listen(1)
        for path in (os.path.join(real, "gw.sock"), os.path.join(d, "alias", "gw.sock")):
            try:
                await FakeSipGateway(path).start()
            except RuntimeError as e:
                assert "already listening" in str(e), e
            else:
                raise AssertionError(f"bound over a listening socket via {path}")
        live.close()

        # The live gateway's own path needs allow_live_path, whatever it is called.
        saved = fake_sip_gateway.LIVE_SOCKET
        fake_sip_gateway.LIVE_SOCKET = os.path.join(real, "live.sock")
        try:
            try:
                await FakeSipGateway(os.path.join(d, "alias", "live.sock")).start()
            except RuntimeError as e:
                assert "live gateway's socket" in str(e), e
            else:
                raise AssertionError("bound the live path through a symlink")
            gw = FakeSipGateway(os.path.join(d, "alias", "live.sock"), allow_live_path=True)
            await gw.start()
            await gw.close()
        finally:
            fake_sip_gateway.LIVE_SOCKET = saved
    finally:
        live.close()
        shutil.rmtree(d, ignore_errors=True)


def main():
    aio = [v for k, v in sorted(globals().items())
           if k.startswith("test_") and asyncio.iscoroutinefunction(v)]

    async def run():
        for fn in aio:
            t0 = time.monotonic()
            await fn()
            print(f"  ok {fn.__name__} ({time.monotonic() - t0:.1f}s)", flush=True)
    asyncio.run(run())


if __name__ == "__main__":
    main()
    print("ALL PASS")
