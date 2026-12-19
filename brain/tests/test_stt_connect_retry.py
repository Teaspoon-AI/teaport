#
# Unit test: a connect the engine REJECTS is retried; an unreachable host is not.
#
# The engine serves ONE STT session. Both front-ends free it by cancelling the previous
# pipeline and then handing the gap to a bare `await asyncio.sleep(0.3)` — a timing
# assumption standing in for synchronization, since nothing observes that the engine has
# actually processed the close. _connect_websocket used to make a SINGLE attempt and set
# _stt_available = False on it, and greet() polls only until the tri-state RESOLVES, so a
# 503 resolved to False in milliseconds: the user was told "the voice assistant is busy
# with another session" — and on SIP hung up on — while nothing was using it at all.
#
# TLC finds that with one OpenClaw session and one SIP call: brain/formal/SttSlot.tla,
# MODE = "fixedSettle", invariant NoFalseBusy.
#
# The retry must be narrow. A refused or blackholed host will not fix itself, and each
# attempt costs the websockets open timeout (~10s), which would blow through greet()'s
# resolution window and leave the caller in silence rather than hearing the warning. So
# these tests pin BOTH directions.
#
# _is_slot_busy is duck-typed because websockets is deliberately unpinned (see
# brain/pyproject.toml) and the status field moved between releases, so the real
# exception objects from the installed version are exercised here rather than mocks.
#
# Run: python test_stt_connect_retry.py
#
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pinned_pipecat  # noqa: F401,E402  — refuse to pass against the wrong pipecat

import websockets  # noqa: E402
from websockets.datastructures import Headers  # noqa: E402
from websockets.exceptions import InvalidStatus  # noqa: E402
from websockets.http11 import Response  # noqa: E402

from teaport_brain import stt as stt_mod  # noqa: E402
from teaport_brain import agent_session  # noqa: E402
from teaport_brain.agent_session import AgentSession  # noqa: E402

# Don't sit through greet()'s real 12s resolution window in the unresolved case.
agent_session._STT_RESOLVE_POLLS = 2
agent_session._STT_RESOLVE_INTERVAL_S = 0.01
from teaport_brain.stt import _CONNECT_ATTEMPTS, TeaportSTTService, _is_slot_busy  # noqa: E402


def rejection(status=503):
    """A real rejection object from the INSTALLED websockets, not a stand-in."""
    return InvalidStatus(Response(status, "Service Unavailable", Headers(), None))


class _FakeSocket:
    def __init__(self):
        self.sent = []

    async def send(self, payload):
        self.sent.append(payload)

    async def close(self):
        pass


def _service():
    svc = TeaportSTTService(url="ws://127.0.0.1:1/none")
    svc._websocket = None
    return svc


async def _run_connect(failures, service=None):
    """Drive _connect_websocket with `failures` queued exceptions, then success.
    Returns (service, attempts, elapsed)."""
    svc = service or _service()
    queue = list(failures)
    attempts = []

    async def fake_connect(url, *a, **kw):
        attempts.append(url)
        if queue:
            raise queue.pop(0)
        return _FakeSocket()

    real, websockets.connect = websockets.connect, fake_connect
    # stt.py holds its own module-global reference to the websockets module.
    real_mod, stt_mod.websockets = stt_mod.websockets, websockets
    try:
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        await svc._connect_websocket()
        elapsed = loop.time() - t0
    finally:
        websockets.connect = real
        stt_mod.websockets = real_mod
    return svc, len(attempts), elapsed


async def test_a_rejection_is_retried_and_can_succeed():
    """The whole point: the slot frees up a moment later and the caller still gets in."""
    svc, attempts, _ = await _run_connect([rejection(), rejection()])
    assert attempts == 3, f"made {attempts} attempt(s); the retry did not happen"
    assert svc.stt_available is True, (
        "declared itself deaf even though a retry connected — this is the false-busy bug")
    # The engine has been up in this process (#559: a room's quiet boot wait ends here).
    assert stt_mod.engine_seen()


async def test_a_rejection_that_never_clears_still_gives_up():
    """A genuinely busy engine must still reach the spoken warning, not hang."""
    svc, attempts, _ = await _run_connect([rejection()] * (_CONNECT_ATTEMPTS + 2))
    assert attempts == _CONNECT_ATTEMPTS, f"made {attempts}, expected {_CONNECT_ATTEMPTS}"
    assert svc.stt_available is False, "must resolve the tri-state so greet() can warn"


async def test_an_unreachable_host_is_not_retried():
    """Each attempt would cost the websockets open timeout (~10s) for nothing, and
    greet() would stop waiting before the warning could be spoken."""
    for exc, label in [(ConnectionRefusedError(), "refused"),
                       (OSError("no route to host"), "unreachable"),
                       (TimeoutError(), "blackhole")]:
        svc, attempts, _ = await _run_connect([exc] * 5)
        assert attempts == 1, f"{label}: retried {attempts} times; must not retry"
        assert svc.stt_available is False, label


async def test_the_retry_fits_inside_the_greeting_window():
    """greet() waits ~12s for the tri-state to resolve. If the retry budget outran that,
    the caller would hear nothing at all instead of the busy line."""
    _, _, elapsed = await _run_connect([rejection()] * (_CONNECT_ATTEMPTS + 2))
    assert elapsed < 10.0, f"retry budget took {elapsed:.1f}s; greet() gives up at ~12s"


async def test_a_failed_handshake_does_not_leak_the_slot():
    """An OPEN socket abandoned after a failed handshake holds the engine's single slot
    until TCP notices — 'talks but can't hear' for every later session."""
    closed = []

    class _RefusingSocket(_FakeSocket):
        async def send(self, payload):
            raise OSError("handshake write failed")

        async def close(self):
            closed.append(True)

    svc = _service()

    async def fake_connect(url, *a, **kw):
        return _RefusingSocket()

    real, websockets.connect = websockets.connect, fake_connect
    real_mod, stt_mod.websockets = stt_mod.websockets, websockets
    try:
        await svc._connect_websocket()
    finally:
        websockets.connect = real
        stt_mod.websockets = real_mod
    assert closed, "the half-open socket was dropped without closing — leaks the slot"
    assert svc._websocket is None
    assert svc.stt_available is False


def test_is_slot_busy_against_the_installed_websockets():
    assert _is_slot_busy(rejection(503)) is True, "a real 503 must be retryable"
    assert _is_slot_busy(rejection(500)) is True
    for exc in (ConnectionRefusedError(), OSError("no route"), TimeoutError(),
                Exception("unrecognised")):
        assert _is_slot_busy(exc) is False, f"{type(exc).__name__} must NOT be retryable"


# --- what the caller is TOLD -----------------------------------------------------
#
# "busy with another session" and "the engine is down" are different problems with
# different remedies, and greet() used to speak the first for both. A caller whose
# engine service is dead was sent to the FAQ's "stop the local brain so the line wins
# the slot" — a fix for a problem they do not have. slot_busy exists to tell them
# apart, and it is exactly the distinction the connect retry already has to make.


class _FakeStt:
    def __init__(self, available, slot_busy):
        self.stt_available = available
        self.slot_busy = slot_busy


class _FakeTask:
    def __init__(self):
        self.spoken = []

    async def queue_frames(self, frames):
        for f in frames:
            self.spoken.append(getattr(f, "text", None))


def _session(available, slot_busy, tts=None):
    task = _FakeTask()
    # tts/llm are carried by AgentSession but untouched by greet(), which is all this
    # file drives; passed rather than defaulted so the constructor keeps saying that a
    # real session has all three services.
    return AgentSession(task=task, context=None, stt=_FakeStt(available, slot_busy),
                        tts=tts, llm=None, ledger=None, followup_gate=None), task


async def test_a_held_slot_says_busy():
    session, task = _session(False, True)
    await session.greet()
    assert session.should_end is True
    assert any("busy with another session" in (t or "") for t in task.spoken), task.spoken


async def test_an_unreachable_engine_does_not_blame_another_session():
    session, task = _session(False, False)
    await session.greet()
    assert session.should_end is True
    said = " ".join(t or "" for t in task.spoken)
    assert "speech recognition isn't available" in said, said
    assert "busy with another session" not in said, (
        "an unreachable engine was reported as another session holding the slot — "
        "that sends the user to the wrong remedy entirely")


async def test_an_unresolved_tristate_is_not_reported_as_busy():
    """still-None after the poll window means we never got an answer, which is a
    down/unreachable engine, not a contended slot."""
    session, task = _session(None, None)
    await session.greet()
    assert session.should_end is True
    said = " ".join(t or "" for t in task.spoken)
    assert "busy with another session" not in said, said


async def test_both_warnings_are_said_in_the_voices_language():
    """The warnings are the pipeline's own lines, so they follow the TTS language."""
    class _Voice:
        espeak_language = "fr-fr"
    for slot_busy, want in ((True, "occupé avec une autre session"),
                            (False, "reconnaissance vocale")):
        session, task = _session(False, slot_busy, tts=_Voice())
        await session.greet()
        said = " ".join(t or "" for t in task.spoken)
        assert want in said, (slot_busy, said)
        assert "Sorry" not in said, said


async def test_a_session_that_is_ending_never_reconnects():
    """#559 review: a room's boot wait retrying after its session ended must not open an
    engine session nobody will close (it would hold the engine's one STT slot)."""
    svc = _service()
    calls = []

    async def connect():
        calls.append("connect")
        svc._websocket = _FakeSocket()

    async def disconnect():
        calls.append("disconnect")
        svc._websocket = None
    svc._connect, svc._disconnect = connect, disconnect
    svc._ending = True
    await svc.reconnect("the box is starting")
    assert calls == [], calls
    # One that began before the end and finished after it lets the engine go again.
    svc._ending = False

    async def connect_then_end():
        calls.append("connect")
        svc._websocket = _FakeSocket()
        svc._ending = True                  # the session's cancel landed meanwhile
    svc._connect = connect_then_end
    await svc.reconnect("the box is starting")
    assert calls == ["connect", "disconnect"], calls


async def test_a_quiet_retry_is_not_logged_as_an_error():
    """#559 review: the room's quiet boot wait (gateway_server._room_engine_wait) logs one
    line and a count, not "the brain will warn the user" every retry."""
    from loguru import logger
    from types import SimpleNamespace
    from teaport_brain import agent_ready, gateway_server as gs
    svc = _service()
    svc._stt_available, svc._slot_busy = False, False

    class Clock:
        t = 0.0

        def __call__(self):
            return self.t
    clock = Clock()

    async def sleep(s):
        clock.t += s

    async def refused(url, *a, **kw):
        raise ConnectionRefusedError(111, "Connection refused")

    async def resolved():
        pass
    lines = []
    sink = logger.add(lambda m: lines.append((m.record["level"].name, m.record["message"])),
                      level="DEBUG")
    saved = (agent_ready.READY, gs.stt_engine_seen, websockets.connect, stt_mod.websockets)
    agent_ready.READY = agent_ready.AgentReady(has_agent=True, wait_s=20.0, since_boot=clock)
    gs.stt_engine_seen = lambda: False
    websockets.connect, stt_mod.websockets = refused, websockets
    try:
        await gs._room_engine_wait(SimpleNamespace(stt=svc, _stt_resolved=resolved),
                                   sleep=sleep)
    finally:
        logger.remove(sink)
        agent_ready.READY, gs.stt_engine_seen, websockets.connect, stt_mod.websockets = saved
    assert svc.stt_available is False
    assert not [m for lvl, m in lines if lvl == "ERROR"], lines
    assert any("4 quiet retries" in m for lvl, m in lines if lvl == "INFO"), lines


async def test_a_handshake_cancelled_half_way_does_not_keep_its_socket():
    """#559 review C: a cancel landing on the handshake's send, after the socket is the
    service's, closes it: nothing else would, and it holds the engine's one slot."""
    closed = []

    class Sock(_FakeSocket):
        async def send(self, payload):
            raise asyncio.CancelledError()

        async def close(self):
            closed.append(1)
    svc = _service()

    async def fake_connect(url, *a, **kw):
        return Sock()
    real, websockets.connect = websockets.connect, fake_connect
    real_mod, stt_mod.websockets = stt_mod.websockets, websockets
    raised = False
    try:
        try:
            await svc._connect_websocket()
        except asyncio.CancelledError:
            raised = True
    finally:
        websockets.connect, stt_mod.websockets = real, real_mod
    assert raised, "the cancel was swallowed: whoever cancelled it never hears"
    assert svc._websocket is None and closed == [1], (svc._websocket, closed)


async def test_overlapping_connects_never_close_the_winner_s_socket():
    """#559 review 4: two connects overlap (a reconnect while the start's is still out).
    The one that fails or is cancelled closes its own socket only; the winner's stays
    the service's."""
    for how in ("cancelled", "failed"):
        svc = _service()
        closed = []

        class Sock(_FakeSocket):
            def __init__(self, name):
                super().__init__()
                self.name = name

            async def close(self):
                closed.append(self.name)
        gate = asyncio.Event()
        calls = []

        async def fake_connect(url, *a, **kw):
            calls.append(url)
            if len(calls) == 1:              # the first connect: slow, then fails
                await gate.wait()
                raise OSError("refused")
            return Sock("winner")
        real, websockets.connect = websockets.connect, fake_connect
        real_mod, stt_mod.websockets = stt_mod.websockets, websockets
        try:
            first = asyncio.ensure_future(svc._connect_websocket())
            await asyncio.sleep(0.01)
            await svc._connect_websocket()                    # the second wins
            assert svc._websocket is not None and svc._websocket.name == "winner"
            if how == "cancelled":
                first.cancel()
            else:
                gate.set()
            await asyncio.gather(first, return_exceptions=True)
        finally:
            websockets.connect, stt_mod.websockets = real, real_mod
        assert closed == [], (how, closed)
        assert svc._websocket is not None and svc._websocket.name == "winner", how



async def _overlap(loser):
    """A connect still out when another one wins; then the first ends as `loser` says
    (an exception to raise, or None: it connects too). The service, the sockets closed,
    and the receive tasks started (by _connect)."""
    svc = _service()
    gate = asyncio.Event()
    calls, closed, receivers = [], [], []

    class Sock(_FakeSocket):
        def __init__(self, name):
            super().__init__()
            self.name = name

        async def close(self):
            closed.append(self.name)

    async def fake_connect(url, *a, **kw):
        calls.append(url)
        if len(calls) == 2:
            return Sock("winner")
        if len(calls) == 1:
            await gate.wait()
        if loser is None:
            return Sock("loser")
        raise loser()

    def create_task(coro, *a, **kw):
        coro.close()
        receivers.append(1)
        return asyncio.get_running_loop().create_future()
    svc.create_task = create_task
    real, websockets.connect = websockets.connect, fake_connect
    real_mod, stt_mod.websockets = stt_mod.websockets, websockets
    try:
        first = asyncio.ensure_future(svc._connect())
        await asyncio.sleep(0.01)
        await svc._connect()
        gate.set()
        await asyncio.gather(first, return_exceptions=True)
    finally:
        websockets.connect, stt_mod.websockets = real, real_mod
    return svc, closed, receivers


async def test_a_loser_turned_away_by_the_winner_s_slot_leaves_the_service_hearing():
    """#559 review 3: the overlapping connect gets the engine's 503 (the winner holds its
    one slot): the service still hears -- no "busy", no "cannot hear"."""
    svc, closed, _ = await _overlap(lambda: rejection(503))
    assert svc.stt_available is True and svc.slot_busy is not True, (svc.stt_available,
                                                                     svc.slot_busy)
    assert svc._websocket.name == "winner" and "winner" not in closed


async def test_a_loser_that_connects_too_closes_its_own_and_starts_no_receiver():
    """#559 review 4 and 8: a connect that finishes after the winner closes its own socket,
    leaves the winner's, and _connect starts one receive task, the winner's."""
    svc, closed, receivers = await _overlap(None)
    assert svc._websocket.name == "winner" and closed == ["loser"], closed
    assert receivers == [1], receivers



def _receivers(svc):
    started = []

    def create_task(coro, *a, **kw):
        coro.close()
        started.append(1)
        return asyncio.get_running_loop().create_future()

    async def cancel_task(task, *a, **kw):
        task.cancel()
    svc.create_task, svc.cancel_task = create_task, cancel_task
    return started


async def test_a_connect_that_lands_during_a_hold_lets_the_slot_go_and_resume_reconnects():
    """#559: the start's connect was still out when the session went on hold (a phone
    call), and landed meanwhile. It is closed at once -- the call the hold made room for
    must not meet "slot busy" -- and resume() connects afresh: one live socket, one
    receiver, and the service hears."""
    for when in ("connect", "handshake"):
        svc = _service()
        receivers = _receivers(svc)
        gate = asyncio.Event()
        socks = []

        class Sock(_FakeSocket):
            state = None    # websockets' State: not CLOSED

            def __init__(self):
                super().__init__()
                self.closed = False
                socks.append(self)

            async def send(self, payload):
                if when == "handshake" and len(socks) == 1:
                    await gate.wait()
                self.sent.append(payload)

            async def close(self):
                self.closed = True

        async def fake_connect(url, *a, **kw):
            if when == "connect" and not socks:
                await gate.wait()
            return Sock()
        real, websockets.connect = websockets.connect, fake_connect
        real_mod, stt_mod.websockets = stt_mod.websockets, websockets
        try:
            start = asyncio.ensure_future(svc._connect())
            await asyncio.sleep(0.01)
            await svc.hold()
            gate.set()
            await start
            # During the hold: no socket holds the engine's slot.
            assert svc._websocket is None, when
            assert all(s.closed for s in socks) and receivers == [], (when, receivers)
            await svc.resume()
        finally:
            websockets.connect, stt_mod.websockets = real, real_mod
        live = [s for s in socks if not s.closed]
        assert svc.stt_available is True and live == [svc._websocket], (when, live)
        assert receivers == [1], (when, receivers)


async def test_a_resume_that_overlaps_the_hold_s_close_connects_after_it():
    """#559 review 3: resume() while hold() still waits on its close does not take the
    closing socket for a session: it connects once the close is through."""
    svc = _service()
    _receivers(svc)
    release = asyncio.Event()

    class Slow(_FakeSocket):
        state = None

        async def close(self):
            await release.wait()
    made = []

    async def fake_connect(url, *a, **kw):
        made.append(1)
        return _FakeSocket()
    svc._websocket, svc._stt_available = Slow(), True
    real, websockets.connect = websockets.connect, fake_connect
    real_mod, stt_mod.websockets = stt_mod.websockets, websockets
    try:
        hold = asyncio.ensure_future(svc.hold())
        await asyncio.sleep(0.01)
        resume = asyncio.ensure_future(svc.resume())
        await asyncio.sleep(0.01)
        release.set()
        await asyncio.gather(hold, resume)
    finally:
        websockets.connect, stt_mod.websockets = real, real_mod
    assert made == [1] and svc._websocket is not None and svc.stt_available is True, (
        made, svc._websocket, svc.stt_available)


async def test_a_loser_that_fails_otherwise_after_the_winner_leaves_the_service_hearing():
    """#559 review 4: refused (not a 503) after the winner connected: still hearing."""
    svc, closed, _ = await _overlap(lambda: OSError("refused"))
    assert svc.stt_available is True and svc.slot_busy is not True
    assert svc._websocket.name == "winner" and "winner" not in closed


async def test_a_loser_turned_away_on_its_last_attempt_leaves_the_service_hearing():
    """#559 review 4: the loser's 503s come before the winner, its LAST attempt after:
    that failure is not the service's."""
    svc = _service()
    _receivers(svc)
    gate, calls = asyncio.Event(), []

    async def fake_connect(url, *a, **kw):
        calls.append(url)
        if len(calls) < _CONNECT_ATTEMPTS:
            raise rejection(503)                 # the loser's early attempts
        if len(calls) == _CONNECT_ATTEMPTS:
            await gate.wait()                    # its last, out while the winner connects
            raise rejection(503)
        return _FakeSocket()                     # the winner
    real, websockets.connect = websockets.connect, fake_connect
    real_mod, stt_mod.websockets = stt_mod.websockets, websockets
    try:
        loser = asyncio.ensure_future(svc._connect_websocket())
        while len(calls) < _CONNECT_ATTEMPTS:
            await asyncio.sleep(0.05)
        await svc._connect_websocket()
        gate.set()
        await loser
    finally:
        websockets.connect, stt_mod.websockets = real, real_mod
    assert svc.stt_available is True and svc.slot_busy is not True, (svc.stt_available,
                                                                     svc.slot_busy)


async def test_a_loser_does_not_try_again_once_a_winner_holds_the_session():
    """#559 review 4: turned away, the loser waits to retry; the winner connects meanwhile:
    the loser makes no further attempt (it would only take a 503 from the winner's slot)."""
    svc = _service()
    calls = []

    async def fake_connect(url, *a, **kw):
        calls.append(url)
        if len(calls) == 1:
            raise rejection(503)
        return _FakeSocket()
    real, websockets.connect = websockets.connect, fake_connect
    real_mod, stt_mod.websockets = stt_mod.websockets, websockets
    try:
        loser = asyncio.ensure_future(svc._connect_websocket())
        await asyncio.sleep(0.05)                # turned away; now sleeping to retry
        await svc._connect_websocket()           # the winner (calls[1])
        await loser
    finally:
        websockets.connect, stt_mod.websockets = real, real_mod
    assert len(calls) == 2 and svc.stt_available is True, (len(calls), svc.stt_available)


def main():
    sync = [v for k, v in sorted(globals().items())
            if k.startswith("test_") and not asyncio.iscoroutinefunction(v)]
    aio = [v for k, v in sorted(globals().items())
           if k.startswith("test_") and asyncio.iscoroutinefunction(v)]
    for fn in sync:
        fn()
        print(f"  ok {fn.__name__}")

    async def run():
        for fn in aio:
            await fn()
            print(f"  ok {fn.__name__}")
    asyncio.run(run())


if __name__ == "__main__":
    main()
    print("ALL PASS")
