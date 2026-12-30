#
# Unit test: the SIP per-call lifecycle — call_id-guarded teardown, a receive loop
# that keeps reading, and serialized sends on the one socket.
#
# Three concurrency findings meet on the single AF_UNIX SEQPACKET connection that
# carries both call control and caller audio. All three are modelled in
# brain/formal/ and each counterexample is a test here.
#
#   1. `disconnected` ignored call_id and tore down whatever pipeline was running, so
#      a stale disconnected for a finished call killed the call that had REPLACED it.
#      The caller on the survivor is left connected to a gateway with no brain: no
#      audio, no hangup, and no further confirmed ever coming.
#      -> SipCall.tla, MODE = "asWritten", invariant NoWrongTeardown (9 steps).
#
#   2. on_call_state is dispatched sync=True, INLINE in the connection's only receive
#      loop, and it did the whole bring-up there — model construction plus greet()'s
#      12s STT poll plus the can't-hear branch's wait_until_delivered. For that long
#      nothing was read: not caller audio, and not a disconnected sitting in the queue.
#      -> SipCall.tla, invariant NoBlockedWithPendingControl.
#
#   3. SipConnection.send() issued concurrent loop.sock_sendall() on one fd. asyncio
#      keeps at most ONE writer per fd, so the second call cancels the first's handle
#      and the first future is never resolved — the audio MediaSender blocks forever
#      and the call goes silent with nothing logged.
#
# And one that is not concurrency but lives in the same teardown:
#
#   4. The per-call teardown never ran the session-end memory reclaim the OpenClaw path
#      runs in talk()'s finally. MemoryReclaim skips empty_cache on purpose and trims
#      only at a quiet moment, so the CUDA cache is ONLY returned at session end, and so
#      are a short call's freed glibc arena pages; on a phone-dedicated box
#      (teaport-brain disabled) that made every call leak, until the 8 GB unified pool
#      OOMs. It must NOT run on a superseded teardown, where the
#      replacement call's bring-up is already starting behind it.
#
# And the brain's half of the gateway's reconnect replay:
#
#   5. A brain that connects while a call is already up is replayed that call by the
#      gateway (call.incoming + call.state, "replay": true, before any audio). A replayed
#      confirmed must build a pipeline like a live one — the caller is on the line — but
#      open with a short "sorry, I lost you" rather than a hello from scratch; a replayed
#      state short of confirmed must build nothing, and the live confirmed after it
#      greets normally.
#
# And what a call is built with:
#
#   6. No client features, so its typing bed (SIP_THINKING_SOUND, #242) types for no
#      face; whether it is half-duplex, as SIP_THINKING_SOUND types no such call; and the
#      half-duplex gate is handed the call's own bed, whose typing echoes.
#
# Run: python test_sip_call_lifecycle.py
#
import asyncio
import json
import os
import socket
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pinned_pipecat  # noqa: F401,E402  — refuse to pass against the wrong pipecat

from loguru import logger  # noqa: E402
from pipecat.frames.frames import EndFrame  # noqa: E402

from teaport_brain import display, sip_server  # noqa: E402
from teaport_brain.sip_serializer import SipProtocolSerializer, encode_control  # noqa: E402
from teaport_brain.sip_transport import SipConnection  # noqa: E402
from tempdirs import short_tempdir  # noqa: E402


# --- 3. concurrent sends on one fd ----------------------------------------------

async def test_concurrent_sends_do_not_strand_each_other():
    """Without the lock the FIRST sender hangs forever: asyncio's second _add_writer
    on the same fd cancels the first's handle and its future is never resolved."""
    a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    a.setblocking(False)
    conn = SipConnection(a, None)
    # Fill the send buffer so a send must register a writer and wait.
    try:
        while True:
            a.send(b"x" * 8192)
    except OSError:
        pass

    done = []

    async def send(tag):
        await conn.send(encode_control({"type": "probe", "tag": tag}))
        done.append(tag)

    t1 = asyncio.create_task(send("audio"))
    await asyncio.sleep(0)          # let it register its writer
    t2 = asyncio.create_task(send("control"))
    await asyncio.sleep(0.05)
    # Drain the peer so the socket becomes writable again.
    b.setblocking(False)
    for _ in range(4000):
        try:
            b.recv(65536)
        except BlockingIOError:
            break
    try:
        await asyncio.wait_for(asyncio.gather(t1, t2), timeout=2.0)
    except asyncio.TimeoutError:
        for t in (t1, t2):
            t.cancel()
        raise AssertionError(
            f"a sender hung: completed={done}. Concurrent sock_sendall on one fd "
            f"strands the earlier waiter — send() must serialize.")
    finally:
        a.close()
        b.close()
    assert sorted(done) == ["audio", "control"], done


# --- 1 + 2. the call lifecycle over a real connection ----------------------------

class _FakeTask:
    def __init__(self):
        self.cancelled = False
        self.done = asyncio.Event()
        self._handlers = {}

    def event_handler(self, name):
        """PipelineWorker's decorator API — sip_server registers on_pipeline_finished."""
        def register(fn):
            self._handlers.setdefault(name, []).append(fn)
            return fn
        return register

    async def finish(self, frame=None):
        """The pipeline ending on its OWN, with no cancel behind it.

        What processor_unusable_policy=END produces when a service is written off, and
        what a start/setup timeout or the idle timeout produce. pipecat calls the
        handlers as the worker finishes and the runner returns after them, so the fake
        does the same.

        The FRAME is not decoration. pipecat dispatches this as
        `handler(worker, frame)` (BaseObject._call_event_handler -> _run_handler), and
        a handler of the wrong arity raises a TypeError that _run_handler CATCHES and
        logs — so the handler silently never runs. A fake that called `fn(self)` passed
        against exactly that bug: the hangup below was asserted, and on a real call it
        would never have been sent. Pass what pipecat passes."""
        for fn in self._handlers.get("on_pipeline_finished", []):
            await fn(self, frame if frame is not None else EndFrame())
        self.done.set()

    async def cancel(self):
        self.cancelled = True
        self.done.set()          # lets the fake runner finish, as a real one would


class _FakeGate:
    waits = []           # call ids whose last line sip_server waited out (the can't-hear branch)

    async def wait_until_delivered(self, start_timeout: float = 10.0):
        _FakeGate.waits.append(getattr(self, "call_id", None))
        return


class _FakeSession:
    """Stands in for AgentSession. `greet_delay` models the real bring-up cost —
    model construction plus greet()'s STT poll — which is what used to block the
    receive loop."""
    greet_delay = 0.0
    built = []          # call ids, in build order
    greeted = []        # call ids that finished greeting
    by_id = {}          # call id -> the session built for it
    resumed = {}        # call id -> the `resumed` greet() was called with
    prepared = {}       # call id -> the greeting greet() was handed ready-made, if any
    cannot_hear = set()  # call ids whose greet() finds the STT unavailable (should_end)
    untold = set()       # call ids whose notice (the AI disclosure) does not play out
    notices = {}        # call id -> the notice greet() was asked to say first, if any
    build_kw = {}       # call id -> what build_agent_session was given (recording=, ...)
    PREPARED = "Hello there."
    llm = object()       # a model to answer with (none: sip_server's no-model line, #277)
    thinking_sound = None  # the session's typing bed (agent_session), or None

    def __init__(self, call_id):
        self.call_id = call_id
        _FakeSession.by_id[call_id] = self
        self.task = _FakeTask()
        self.followup_gate = _FakeGate()
        self.followup_gate.call_id = call_id
        self.should_end = False
        self.end_reason = None

    async def prepare_greeting(self):
        """The ring head start's out-of-band greeting (a call the brain answers)."""
        return self.PREPARED

    async def greet(self, resumed=False, prepared=None, notice=None):
        _FakeSession.resumed[self.call_id] = resumed
        _FakeSession.prepared[self.call_id] = prepared
        _FakeSession.notices[self.call_id] = notice
        await asyncio.sleep(self.greet_delay)
        self.should_end = self.call_id in _FakeSession.cannot_hear | _FakeSession.untold
        self.end_reason = ("disclosure" if self.call_id in _FakeSession.untold
                           else "unavailable" if self.should_end else None)
        _FakeSession.greeted.append(self.call_id)


class _Harness:
    """Runs the real sip_server.run() against a real SEQPACKET socket, with the
    pipeline itself stubbed out."""

    def __init__(self):
        self.dir = short_tempdir("teaport-sip-test-")
        self.path = os.path.join(self.dir, "gw.sock")
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.listener.bind(self.path)
        self.listener.listen(1)
        self.peer = None
        self.run_task = None
        self._pending = []
        self._rang = set()   # calls that rang here (built at call.incoming)
        self._streams = {}   # call id -> its stream number, once announced
        # (was_on_the_event_loop_thread,) per reclaim, newest last.
        self.reclaims = []
        # Control messages the brain sent the gateway, in order (call.hangup, ...).
        self.controls = []

    async def start(self):
        _FakeSession.built = []
        _FakeSession.greeted = []
        _FakeSession.by_id = {}
        _FakeSession.resumed = {}
        _FakeSession.prepared = {}
        _FakeSession.cannot_hear = set()
        _FakeSession.untold = set()
        _FakeGate.waits = []
        _FakeSession.notices = {}
        _FakeSession.build_kw = {}
        self.reclaims = []
        self.controls = []
        self._patch()
        self.run_task = asyncio.create_task(sip_server.run(self.path))
        loop = asyncio.get_running_loop()
        self.peer, _ = await loop.run_in_executor(None, self.listener.accept)
        self.peer.setblocking(False)
        await asyncio.sleep(0.05)

    def _patch(self):
        self._orig_build = sip_server.build_agent_session
        self._orig_runner = sip_server.WorkerRunner
        self._orig_transport = sip_server.SipGatewayTransport
        self._orig_reclaim = sip_server.turn_reclaim
        self._orig_face = sip_server.CALL_FACE
        # No phone on a real face: run on the appliance, these calls would ring its OLED.
        sip_server.CALL_FACE = display.CallFace(features=lambda path: {})

        def reclaim():
            self.reclaims.append(threading.current_thread() is threading.main_thread())
        sip_server.turn_reclaim = reclaim

        def build(transport, **kw):
            # Record the ATTEMPT before taking an id. A build nobody queued an id for
            # (a regression that builds on a state other than confirmed) must land in
            # `built` where a test can see it, not die as an IndexError inside the
            # background bring-up task, which is only logged -- that let a test
            # asserting "nothing was built" pass against exactly that regression.
            call_id = self._pending.pop(0) if self._pending else "<unexpected>"
            _FakeSession.built.append(call_id)
            _FakeSession.build_kw[call_id] = kw
            return _FakeSession(call_id)
        sip_server.build_agent_session = build

        class _Runner:
            def __init__(self, **kw):
                pass

            async def run(self, task):
                await task.done.wait()      # the pipeline runs until its task is cancelled
        sip_server.WorkerRunner = _Runner

        controls = self.controls

        class _Transport:
            def __init__(self, connection, params):
                pass

            async def send_control(self, msg):
                controls.append(msg)
        sip_server.SipGatewayTransport = _Transport

    def restore(self):
        sip_server.build_agent_session = self._orig_build
        sip_server.WorkerRunner = self._orig_runner
        sip_server.SipGatewayTransport = self._orig_transport
        sip_server.turn_reclaim = self._orig_reclaim
        sip_server.CALL_FACE = self._orig_face

    async def call_state(self, call_id, state, replay=False):
        # `confirmed` builds a pipeline for a call that did not ring here first (the
        # gateway answered it, or replays one answered long ago).
        if state == "confirmed" and call_id not in self._rang:
            self._pending.append(call_id)
            if call_id not in self._streams:
                # The gateway always names a call first: replayed, for one this brain did
                # not see ring.
                await self.send_raw({"type": "call.incoming", "call_id": call_id,
                                     "from": "", "to": "", "replay": True})
        msg = {"type": "call.state", "call_id": call_id, "state": state}
        if replay:
            msg["replay"] = True
        await self.send_raw(msg)

    async def send_raw(self, msg):
        # A call that rings is built while it rings (the brain answers it): its id is
        # queued for the build stub here, and its `confirmed` (call_state) adds none.
        ringing = (msg.get("type") == "call.incoming" and msg.get("replay") is not True
                   or msg.get("type") == "call.state" and msg.get("replay") is True
                   and msg.get("state") in ("incoming", "early"))
        if ringing and msg.get("call_id") not in self._rang:
            self._rang.add(msg.get("call_id"))
            self._pending.append(msg.get("call_id"))
        if msg.get("type") == "call.incoming":
            stream = self._streams.setdefault(msg.get("call_id"), len(self._streams) + 1)
            msg = {"stream": stream, **msg}
        self.peer.send(encode_control(msg))

    async def stop(self):
        if self.peer:
            self.peer.close()
        if self.run_task:
            self.run_task.cancel()
            try:
                await self.run_task
            except (asyncio.CancelledError, Exception):
                pass
        self.listener.close()
        self.restore()
        try:
            os.remove(self.path)
        except OSError:
            pass
        os.rmdir(self.dir)


async def test_a_stale_disconnected_does_not_tear_down_the_live_call():
    """The NoWrongTeardown counterexample: confirm A, confirm B (superseding A), then
    A's late disconnected arrives. It must not touch B."""
    h = _Harness()
    try:
        await h.start()
        await h.call_state("A", "confirmed")
        assert await wait_until(lambda: "A" in _FakeSession.built), "call A never built"
        await h.call_state("B", "confirmed")
        assert await wait_until(lambda: "B" in _FakeSession.built), "call B never built"
        assert _FakeSession.built == ["A", "B"], _FakeSession.built
        assert torn_down("A"), "confirming B should have superseded A"
        assert not torn_down("B"), "B was torn down before the stale event even arrived"

        # A's disconnected, arriving late — the exact stale event.
        await h.send_raw({"type": "call.state", "call_id": "A", "state": "disconnected"})
        await asyncio.sleep(0.5)   # asserting a NEGATIVE: give it room to misbehave

        assert not torn_down("B"), (
            "a stale disconnected for call A tore down call B — B's caller is left on a "
            "gateway with no brain: no audio, no hangup, no further confirmed")
    finally:
        await h.stop()


async def test_the_matching_disconnected_does_tear_the_call_down():
    """The guard must not become a no-op: the RIGHT disconnected still works."""
    h = _Harness()
    try:
        await h.start()
        await h.call_state("A", "confirmed")
        assert await wait_until(lambda: "A" in _FakeSession.built), "call A never built"
        assert not torn_down("A")
        await h.send_raw({"type": "call.state", "call_id": "A", "state": "disconnected"})
        assert await wait_until(lambda: torn_down("A")), (
            "the call's own disconnected did not tear it down")
    finally:
        await h.stop()


async def test_a_call_is_built_for_no_face_and_hands_its_bed_to_the_half_duplex_gate():
    """With SIP_THINKING_SOUND on (#242), or in agent-first, a call's session has a typing
    bed. The call is built with no client features, so not "typing": its bed types for
    no face (the OLED face types along to the room bridge's session alone). The session
    is told whether the call is half-duplex: SIP_THINKING_SOUND types no such call. And
    the half-duplex gate, when on, is handed the call's own bed (agent-first's): the
    typing is no bot speech, but echoes on the line all the same."""
    saved = sip_server.HALF_DUPLEX
    for half_duplex in (False, True):
        sip_server.HALF_DUPLEX = half_duplex
        _FakeSession.thinking_sound = bed = object()
        h = _Harness()
        try:
            await h.start()
            await h.call_state("A", "confirmed")
            assert await wait_until(lambda: "A" in _FakeSession.greeted), "call A never came up"
            kw = _FakeSession.build_kw["A"]
        finally:
            await h.stop()
            sip_server.HALF_DUPLEX, _FakeSession.thinking_sound = saved, None
        assert kw["front_end"] == "sip", kw
        assert "typing" not in kw.get("client_features", ()), kw
        # The session is told, so SIP_THINKING_SOUND types no half-duplex call.
        assert kw.get("half_duplex", False) is half_duplex, kw
        gates = [p for p in kw.get("input_processors") or ()
                 if isinstance(p, sip_server.HalfDuplexInputGate)]
        assert [g.thinking_sound for g in gates] == ([bed] if half_duplex else []), gates


async def test_a_slow_bring_up_does_not_block_the_receive_loop():
    """greet() can take ~12s. While the handler ran inline, nothing was read from the
    socket for that whole time — no control, no caller audio."""
    _FakeSession.greet_delay = 1.0
    h = _Harness()
    try:
        await h.start()
        await h.call_state("A", "confirmed")
        assert await wait_until(lambda: "A" in _FakeSession.built), "call A never built"
        assert "A" not in _FakeSession.greeted, "greet finished too early to test this"

        # Mid-bring-up, the gateway reports the caller hung up. A blocked loop would not
        # read this until greet() returned ~1s later; the timeout here is well inside
        # greet_delay, so passing it means the loop really did keep reading.
        await h.send_raw({"type": "call.state", "call_id": "A", "state": "disconnected"})
        assert await wait_until(lambda: torn_down("A"), timeout=0.5), (
            "the disconnected was not acted on while the bring-up was still running — "
            "the receive loop is blocked inside on_call_state for the whole bring-up")
        assert "A" not in _FakeSession.greeted, (
            "the bring-up ran to completion for a call that had already hung up")
    finally:
        _FakeSession.greet_delay = 0.0
        await h.stop()


# --- 4. the session-end reclaim --------------------------------------------------

async def test_a_finished_call_reclaims_its_memory_off_the_loop():
    """A call IS a session, so its teardown is the session end — the only point where
    empty_cache ever runs (MemoryReclaim skips it), and the only reclaim at all for a call
    too short to reach one of MemoryReclaim's quiet moments. Without
    this the phone-only box ratchets RSS/VRAM every call until it OOMs."""
    h = _Harness()
    try:
        await h.start()
        await h.call_state("A", "confirmed")
        assert await wait_until(lambda: "A" in _FakeSession.built), "call A never built"
        await h.send_raw({"type": "call.state", "call_id": "A", "state": "disconnected"})
        assert await wait_until(lambda: len(h.reclaims) == 1), (
            "the per-call teardown never reclaimed: the call's arena pages and CUDA "
            "cache are held until the process dies")
        assert h.reclaims == [False], (
            "the reclaim ran ON the event loop thread — gc + malloc_trim there stalls "
            "the receive loop, which is also the caller-audio path")
    finally:
        await h.stop()


async def test_a_pipeline_that_ends_on_its_own_hangs_the_caller_up():
    """A pipeline can end with no call-control event behind it, and the caller does not
    know. pipecat 1.8.0 ends it when a processor can no longer do its job — an STT that
    gave up reconnecting, a TTS written off — and a start/setup or idle timeout does the
    same. The socket is persistent, so none of that reaches the gateway: without a
    hangup the caller sits on a live line with no brain, which is the dead end
    NoWrongTeardown was written about, reached from the other direction.

    Also pins that the teardown still runs: the handler fires INSIDE the runner task
    that cancel_active_call waits on, so it has to hand that off rather than await it —
    a reclaim that never arrives means it awaited itself and only escaped on the 5s
    timeout."""
    h = _Harness()
    try:
        await h.start()
        await h.call_state("A", "confirmed")
        assert await wait_until(lambda: "A" in _FakeSession.greeted), "call A never greeted"
        await _FakeSession.by_id["A"].task.finish()
        assert await wait_until(
            lambda: any(m.get("type") == "call.hangup" for m in h.controls)), (
            "the pipeline ended and the caller was left connected to nothing: no "
            "call.hangup reached the gateway")
        assert await wait_until(lambda: len(h.reclaims) == 1), (
            "the call was never torn down after its pipeline ended — the STT slot and "
            "the call's memory stay held")
    finally:
        await h.stop()


async def test_a_superseded_call_leaves_the_reclaim_to_its_replacement():
    """The teardown that has a next call pending must skip it: the bring-up starts on
    this same loop right behind it, and empty_cache can contend the CUDA allocator lock
    against the greeting's synth. gateway_server spells this `if not ARBITER.held()`,
    which reads False at that moment here (the old call has let go, the new one has
    not taken it yet)."""
    h = _Harness()
    try:
        await h.start()
        await h.call_state("A", "confirmed")
        assert await wait_until(lambda: "A" in _FakeSession.built), "call A never built"
        await h.call_state("B", "confirmed")
        assert await wait_until(lambda: "B" in _FakeSession.built), "call B never built"
        assert torn_down("A"), "confirming B should have superseded A"
        await asyncio.sleep(0.3)   # asserting a NEGATIVE: give it room to misbehave
        assert h.reclaims == [], (
            f"a superseded teardown reclaimed ({len(h.reclaims)}x) — that stalls the "
            f"new caller's setup for a reclaim their own hangup would have done")

        # ...and the replacement still reclaims when IT ends, so nothing is lost.
        await h.send_raw({"type": "call.state", "call_id": "B", "state": "disconnected"})
        assert await wait_until(lambda: len(h.reclaims) == 1), (
            "the surviving call did not reclaim at its own teardown, so the memory of "
            "BOTH calls is now held")
    finally:
        await h.stop()


async def test_a_teardown_the_call_id_guard_rejects_does_not_reclaim():
    """A stale disconnected tears nothing down, so it must not reclaim either: the
    live call is mid-conversation and a gc + malloc_trim would stall its audio."""
    h = _Harness()
    try:
        await h.start()
        await h.call_state("A", "confirmed")
        assert await wait_until(lambda: "A" in _FakeSession.built), "call A never built"
        await h.call_state("B", "confirmed")
        assert await wait_until(lambda: "B" in _FakeSession.built), "call B never built"
        await h.send_raw({"type": "call.state", "call_id": "A", "state": "disconnected"})
        await asyncio.sleep(0.3)   # asserting a NEGATIVE
        assert not torn_down("B"), "the stale disconnected tore down the live call"
        assert h.reclaims == [], (
            "a stale disconnected reclaimed on top of the live call — audio stall for "
            "a teardown that did not happen")
    finally:
        await h.stop()


# --- 5. a brain that (re)connects mid-call ----------------------------------------

async def test_a_replayed_call_is_resumed_not_greeted_from_scratch():
    """The brain restarted under a live call. The gateway kept the caller on the line
    and replays the call to the new process before any audio; without a pipeline for it
    the caller would wait for a bot that never answers. It is brought up like any call,
    but opens with the apology, and from there it is an ordinary call: its own live
    disconnected tears it down, and the NEXT caller is greeted from scratch."""
    h = _Harness()
    try:
        await h.start()
        await h.send_raw({"type": "call.incoming", "call_id": "A",
                          "from": "sip:caller@example.invalid",
                          "to": "sip:svc@example.invalid", "replay": True})
        await h.call_state("A", "confirmed", replay=True)
        assert await wait_until(lambda: "A" in _FakeSession.greeted), (
            "no pipeline for the replayed call — the caller is on a line with no brain")
        assert _FakeSession.resumed["A"] is True, (
            "a caller who was mid-call was greeted from scratch, as if they had just "
            "dialled in")

        await h.send_raw({"type": "call.state", "call_id": "A", "state": "disconnected"})
        assert await wait_until(lambda: torn_down("A")), (
            "the replayed call's own disconnected did not tear it down")

        await h.call_state("B", "confirmed")
        assert await wait_until(lambda: "B" in _FakeSession.greeted), "call B never built"
        assert _FakeSession.resumed["B"] is False, (
            "a live confirmed after a replayed one was treated as a resume")
    finally:
        await h.stop()


async def test_a_replay_during_setup_waits_for_the_live_confirmed():
    """A brain that connects during call SETUP is replayed the state the call is in
    (here `connecting`) and then receives `confirmed` live, without the flag. The
    replayed state must build nothing, and the live confirmed greets normally: that
    caller has not heard a word yet."""
    h = _Harness()
    try:
        await h.start()
        await h.send_raw({"type": "call.incoming", "call_id": "A",
                          "from": "sip:caller@example.invalid",
                          "to": "sip:svc@example.invalid", "replay": True})
        await h.call_state("A", "connecting", replay=True)
        await asyncio.sleep(0.3)   # asserting a NEGATIVE: give it room to misbehave
        assert _FakeSession.built == [], (
            f"a replayed pre-confirmed state built a pipeline: {_FakeSession.built}")

        await h.call_state("A", "confirmed")
        assert await wait_until(lambda: "A" in _FakeSession.greeted), "call A never built"
        assert _FakeSession.resumed["A"] is False, (
            "a caller who had heard nothing yet got the 'sorry, I lost you' line")
    finally:
        await h.stop()


async def test_a_call_with_no_stream_number_is_hung_up():
    """No gateway of protocol 1 does this; one that did would leave the caller on a line
    that carries nothing either way."""
    h = _Harness()
    try:
        await h.start()
        await h.send_raw({"type": "call.incoming", "call_id": "A", "stream": None,
                          "from": "", "to": "", "replay": True})
        await h.send_raw({"type": "call.state", "call_id": "A", "state": "confirmed"})
        loop = asyncio.get_running_loop()
        got = json.loads((await asyncio.wait_for(loop.sock_recv(h.peer, 4096), 3))[1:])
        assert got == {"type": "call.hangup", "call_id": "A"}, got
        assert _FakeSession.built == [], _FakeSession.built
    finally:
        await h.stop()


class _Sink:
    def __init__(self, stream):
        self.stream, self.heard = stream, []

    async def push_audio_frame(self, frame):
        self.heard.append(bytes(frame.audio))


async def test_a_call_hears_only_its_own_stream():
    """The last audio of a call can arrive after the next one's call.incoming."""
    a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    a.setblocking(False)
    conn = SipConnection(a, SipProtocolSerializer())
    conn.set_audio_sink(sink := _Sink(8))
    run = asyncio.create_task(conn.run())
    try:
        b.send(encode_control({"type": "hello", "proto": 1}))
        for call_id, stream in (("old", 7), ("new", 8)):
            b.send(encode_control({"type": "call.incoming", "call_id": call_id,
                                   "stream": stream}))
        b.send(encode_control({"type": "call.state", "call_id": "old",
                               "state": "disconnected"}))
        b.send(b"\x20\x07\0\0\0old!")
        b.send(b"\x20\x08\0\0\0new!")
        assert await wait_until(lambda: sink.heard), "the call's own audio never arrived"
        assert sink.heard == [b"new!"], sink.heard
        assert (conn.stream_of("old"), conn.stream_of("new")) == (None, 8)
    finally:
        b.close()
        await asyncio.wait_for(run, 3)
        conn.close()


async def test_a_gateway_error_is_logged_and_the_call_goes_on():
    """As a warning when the fault is ours, quietly when a call has only just ended."""
    a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    a.setblocking(False)
    conn = SipConnection(a, SipProtocolSerializer())
    said = []
    sink = logger.add(lambda m: said.append((m.record["level"].name, m.record["message"])),
                      level="DEBUG")
    run = asyncio.create_task(conn.run())
    try:
        for code in ("bad_message", "no_such_call", "wrong_stream"):
            b.send(encode_control({"type": "error", "code": code, "message": "why"}))
        assert await wait_until(lambda: len([x for x in said if "gateway error" in x[1]]) == 3), said
        got = [(level, text.split("'")[1]) for level, text in said if "gateway error" in text]
        assert got == [("WARNING", "bad_message"), ("DEBUG", "no_such_call"),
                       ("DEBUG", "wrong_stream")], got
        assert not run.done(), "an error ended the connection"
    finally:
        logger.remove(sink)
        b.close()
        await asyncio.wait_for(run, 3)
        conn.close()


async def test_only_a_json_true_marks_a_replay():
    """`replay` counts only as the JSON literal true. A gateway bug or a hand-rolled
    test client sending "true", 1 or "false" must not flip a live call into the
    'sorry, I lost you' opening -- nor must anything but true."""
    h = _Harness()
    try:
        await h.start()
        for i, val in enumerate(["true", 1, "false", "yes"]):
            cid = f"X{i}"
            h._pending.append(cid)
            await h.send_raw({"type": "call.incoming", "call_id": cid, "from": "", "to": "",
                              "replay": True})
            await h.send_raw({"type": "call.state", "call_id": cid, "state": "confirmed",
                              "replay": val})
            assert await wait_until(lambda: cid in _FakeSession.greeted), f"{cid} never built"
            assert _FakeSession.resumed[cid] is False, (
                f"replay={val!r} was taken as a replay; only the JSON literal true is one")
    finally:
        await h.stop()


async def test_resumed_greet_cues_the_apology_through_the_same_llm_turn():
    """AgentSession.greet(resumed=True) swaps the stage direction and nothing else:
    same user-role cue (a system-only context is rejected by strict providers), same
    LLMRunFrame, same STT gate in front of it."""
    from pipecat.frames.frames import LLMRunFrame
    from teaport_brain.agent_session import AgentSession

    class _Ctx:
        def __init__(self):
            self.messages = []

        def add_message(self, m):
            self.messages.append(m)

    class _Stt:
        stt_available = True
        slot_busy = False

    class _Task:
        def __init__(self):
            self.queued = []

        async def queue_frames(self, frames):
            self.queued.extend(frames)

    said = {}
    for resumed in (False, True):
        ctx, task = _Ctx(), _Task()
        session = AgentSession(task=task, context=ctx, stt=_Stt(), tts=None, llm=None,
                               ledger=None, followup_gate=None)
        await session.greet(resumed=resumed)
        assert session.should_end is False
        assert [m["role"] for m in ctx.messages] == ["user"], ctx.messages
        assert [type(f) for f in task.queued] == [LLMRunFrame], task.queued
        said[resumed] = ctx.messages[0]["content"]
    assert said[False] == AgentSession._GREETING, said
    assert said[True] == AgentSession._RESUME_GREETING, said
    assert said[True] != said[False]


async def wait_until(pred, timeout=3.0, what=""):
    """Poll `pred` rather than guessing a sleep. Superseding a call costs
    cancel_active_call's runner wait plus its 0.3s engine settle, so fixed sleeps here
    are a flake waiting to happen."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if pred():
            return True
        await asyncio.sleep(0.02)
    return False


def torn_down(call_id) -> bool:
    """Was the pipeline built for `call_id` cancelled? Observed on the stub itself
    rather than by reaching into run()'s frame locals — that returned None whether or
    not it found anything, so `assert ... is None` passed for the wrong reason."""
    session = _FakeSession.by_id.get(call_id)
    assert session is not None, f"no pipeline was ever built for call {call_id}"
    return session.task.cancelled


def main():
    aio = [v for k, v in sorted(globals().items())
           if k.startswith("test_") and asyncio.iscoroutinefunction(v)]

    async def run():
        for fn in aio:
            await fn()
            print(f"  ok {fn.__name__}")
    asyncio.run(run())


if __name__ == "__main__":
    main()
    print("ALL PASS")
