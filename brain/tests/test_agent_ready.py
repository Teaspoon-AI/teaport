#
# The start's wait for OpenClaw (agent_ready.py): the room's wake words are not heard
# and /ready says 503 until the gateway answers both the voice context and the memory
# tool; a gateway that never answers is given up on; no gateway means ready at once.
#
# Run: python test_agent_ready.py   (or via pytest test_suite.py)
#
import asyncio
import http.server
import json
import os
import sys
import threading
import urllib.parse
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pinned_pipecat import require_pinned  # noqa: E402

require_pinned()

for k, v in (("TEAPORT_URL", "ws://127.0.0.1:9/v1/realtime"),
             ("LLM_BASE_URL", "http://127.0.0.1:9/v1"), ("LLM_API_KEY", "not-a-real-key")):
    os.environ.setdefault(k, v)

from loguru import logger  # noqa: E402
from pipecat.frames.frames import TranscriptionFrame  # noqa: E402
from pipecat.processors.aggregators.llm_context import LLMContext  # noqa: E402

from teaport_brain import agent_ready, host_context, openclaw_client, wake_gate  # noqa: E402
from teaport_brain.wake_words import parse_phrases  # noqa: E402


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def _waiter(answers, clock=None, wait_s=300.0):
    """An AgentReady whose probe gives `answers` in turn (then True), on a fake clock
    that each sleep moves on by the poll."""
    clock = clock or Clock()
    it = iter(answers)

    async def probe():
        return next(it, True)

    async def sleep(s):
        clock.t += s

    return agent_ready.AgentReady(has_agent=True, probe=probe, wait_s=wait_s,
                                  clock=clock, sleep=sleep), clock


async def test_ready_once_the_gateway_answers_and_it_stays():
    ready, clock = _waiter([False] * 38)
    assert not ready.is_ready()
    await ready.run()
    assert ready.is_ready() and not ready.gave_up and clock.t == 38.0
    assert ready.status() == {"ready": True, "gave_up": False}


async def test_a_gateway_that_never_answers_is_given_up_on():
    lines = []
    sink = logger.add(lambda m: lines.append(str(m)), level="WARNING")
    try:
        ready, clock = _waiter([False] * 10_000, wait_s=300.0)
        await ready.run()
    finally:
        logger.remove(sink)
    assert ready.is_ready() and ready.gave_up and clock.t == 300.0
    assert any("did not answer within 300s" in ln for ln in lines), lines


async def test_a_probe_that_raises_is_a_not_yet_and_the_limit_still_ends_the_wait():
    clock = Clock()

    async def probe():
        raise RuntimeError("cut short")

    async def sleep(s):
        clock.t += s

    ready = agent_ready.AgentReady(has_agent=True, probe=probe, wait_s=10.0,
                                   clock=clock, sleep=sleep)
    await ready.run()
    assert ready.is_ready() and ready.gave_up and clock.t == 10.0


def test_a_probe_that_fails_in_any_way_returns_false():
    saved = openclaw_client._token
    import http.client
    for exc in (http.client.IncompleteRead(b"x", 99), http.client.BadStatusLine("?"),
                RuntimeError("anything")):
        def boom(exc=exc):
            raise exc
        openclaw_client._token = boom
        try:
            assert agent_ready._probe_sync() is False, exc
        finally:
            openclaw_client._token = saved


async def test_no_gateway_is_ready_at_once():
    async def probe():
        raise AssertionError("nothing to ask")
    ready = agent_ready.AgentReady(has_agent=False, probe=probe)
    assert ready.is_ready()
    await ready.run()


def _room(ready):
    gate = wake_gate.WakeGate(parse_phrases("wake up"), greeting="(greet me)",
                              store=wake_gate.MicConversation(), ready=ready)
    gate.context = LLMContext([{"role": "system", "content": "persona"}])
    return gate, []


async def test_a_wake_word_before_openclaw_is_up_is_not_heard_and_one_after_is():
    ready, _ = _waiter([False])
    gate, pushed = _room(ready)
    lines = []
    sink = logger.add(lambda m: lines.append(str(m)), level="INFO")
    try:
        assert await gate.final("wake up, what's my favourite colour", push=_push(pushed)) is None
        assert await gate.final("wake up", push=_push(pushed)) is None
    finally:
        logger.remove(sink)
    assert gate.asleep and not gate.woke and pushed == []
    assert gate.context.get_messages() == [{"role": "system", "content": "persona"}]
    # Said once, and never what came after the phrase.
    assert sum("still starting" in ln for ln in lines) == 1, lines
    assert not any("colour" in ln for ln in lines), lines
    await ready.run()
    assert await gate.final("wake up, what's my favourite colour", push=_push(pushed)) == \
        "what's my favourite colour"
    assert not gate.asleep


def _push(pushed):
    async def push(frame):
        pushed.append(frame)
    return push


async def test_a_gate_without_a_wait_wakes_as_before():
    gate, pushed = _room(None)
    assert await gate.final("wake up", push=_push(pushed)) is None
    assert not gate.asleep
    assert not any(isinstance(f, TranscriptionFrame) for f in pushed)


def test_ready_route_says_503_then_200_to_the_box_only():
    from fastapi.testclient import TestClient
    from teaport_brain import gateway_server
    saved = agent_ready.READY
    try:
        agent_ready.READY = agent_ready.AgentReady(has_agent=True)
        box = TestClient(gateway_server.app, base_url="http://127.0.0.1:7861",
                         client=("127.0.0.1", 50000))
        r = box.get("/ready")
        assert r.status_code == 503 and r.json() == {"ready": False, "gave_up": False}
        agent_ready.READY.ready = True
        assert box.get("/ready").status_code == 200
        lan = TestClient(gateway_server.app, base_url="http://192.168.1.50:7861",
                         client=("192.168.1.60", 50000))
        assert lan.get("/ready").status_code == 403
    finally:
        agent_ready.READY = saved


def test_only_the_room_s_wake_gate_waits_for_openclaw():
    from teaport_brain import gateway_server
    room = gateway_server.wake_gate_for({"wake": "wake up"}, frozenset({"local"}))
    assert room.ready is agent_ready.READY and room.store is wake_gate.MIC and room.asleep
    other = gateway_server.wake_gate_for({"wake": "wake up"}, frozenset())
    assert other.ready is None
    assert gateway_server.wake_gate_for({"awake": "1", "wake": "x"}, frozenset({"local"})).asleep is False
    assert gateway_server.wake_gate_for({}, frozenset({"local"})) is None


async def test_the_brain_s_start_runs_the_wait():
    from teaport_brain import gateway_server
    saved = agent_ready.READY
    started = asyncio.Event()

    class Waiter(agent_ready.AgentReady):
        async def run(self):
            started.set()
            await asyncio.sleep(3600)

    agent_ready.READY = Waiter(has_agent=True)
    try:
        async with gateway_server._lifespan(gateway_server.app):
            await asyncio.wait_for(started.wait(), 5)
    finally:
        agent_ready.READY = saved


class _Gateway(http.server.BaseHTTPRequestHandler):
    voice = 503
    memory = 400
    asked = []

    def _send(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._send(self.voice, {"version": 1, "instructions": "x", "tools": []}
                   if self.voice == 200 else {})

    def do_POST(self):
        _Gateway.asked.append(json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0))))
        self._send(self.memory, {"ok": True, "result": {"details": {"results": []}}}
                   if self.memory == 200 else {"error": "not yet"})

    def log_message(self, *a):
        pass


def test_the_probe_wants_the_voice_context_and_a_memory_answer():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Gateway)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    saved = (openclaw_client.GATEWAY_URL, openclaw_client._token)
    openclaw_client.GATEWAY_URL = f"http://127.0.0.1:{srv.server_address[1]}"
    openclaw_client._token = lambda: "test-token"
    try:
        for voice, memory, want in ((503, 400, False), (200, 400, False), (200, 503, False),
                                    (503, 200, False), (200, 200, True),
                                    (200, 404, True), (200, 403, True)):
            _Gateway.voice, _Gateway.memory = voice, memory
            assert agent_ready._probe_sync() is want, (voice, memory)
        # The memory ask finds nothing: a score no result reaches, so no recall is recorded.
        assert _Gateway.asked[-1] == {"tool": "memory_search", "args": {
            "query": agent_ready.PROBE_QUERY, "maxResults": 1,
            "minScore": agent_ready.PROBE_MIN_SCORE}}
        assert agent_ready.PROBE_MIN_SCORE > 1
        srv.shutdown()
        srv.server_close()
        assert agent_ready._probe_sync() is False               # refused
        openclaw_client._token = lambda: None
        assert agent_ready._probe_sync() is False               # no token
    finally:
        openclaw_client.GATEWAY_URL, openclaw_client._token = saved


class _TwoAgents(_Gateway):
    """OpenClaw with main and one more agent, neither marked default: the voice context
    names no agent for an ask that names none, answers for main, and knows no other."""
    agents = {"main"}

    def do_GET(self):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        agent = (q.get("agent") or [None])[0]
        if agent is None:
            self._send(503, {"error": "agent_unresolved"})
        elif agent in self.agents:
            self._send(200, {"version": 1, "instructions": "x", "tools": [], "agentId": agent})
        else:
            self._send(400, {"error": "agent_unknown"})


def _serve(handler):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_no_default_agent_falls_back_to_main_and_a_missing_agent_does_not_hold_the_box():
    srv = _serve(_TwoAgents)
    saved = (openclaw_client.GATEWAY_URL, openclaw_client._token, openclaw_client.AGENT_ID,
             openclaw_client._fell_back, agent_ready.agent_problem)
    openclaw_client.GATEWAY_URL = f"http://127.0.0.1:{srv.server_address[1]}"
    openclaw_client._token = lambda: "test-token"
    _TwoAgents.memory = 200
    try:
        # Unset: the gateway has no default to give, so the box names main from then on --
        # the voice context and the consult lane alike.
        openclaw_client.AGENT_ID, openclaw_client._fell_back = None, False
        assert openclaw_client.agent_model() == "openclaw"
        assert agent_ready._probe_sync() is True
        assert openclaw_client.agent_id() == "main" and agent_ready.agent_problem is None
        assert openclaw_client.agent_model() == "openclaw/main"
        assert openclaw_client.agent_args() == ["--agent", "main"]
        # main is gone too (an operator's OpenClaw): up all the same, the problem named.
        _TwoAgents.agents = set()
        assert agent_ready._probe_sync() is True and agent_ready.agent_problem == "unknown"
        # The operator's own choice is never switched, and one that names no agent does
        # not hold the box either.
        _TwoAgents.agents = {"main"}
        openclaw_client.AGENT_ID, openclaw_client._fell_back = "work", False
        assert agent_ready._probe_sync() is True and agent_ready.agent_problem == "unknown"
        assert openclaw_client.agent_id() == "work" and not openclaw_client._fell_back
        assert not openclaw_client.fall_back_to_main("a test")
        # The start's wait says so: ready, with the problem in /ready's status.
        ready = agent_ready.AgentReady(has_agent=True, probe=agent_ready.probe, wait_s=5)
        asyncio.run(ready.run())
        assert ready.status() == {"ready": True, "gave_up": False, "agent": "unknown"}
        # A plain 503 (starting) is still a "not yet" (and the probe forgets the problem).
        _Gateway.voice, _Gateway.memory = 503, 200
        srv2 = _serve(_Gateway)
        openclaw_client.GATEWAY_URL = f"http://127.0.0.1:{srv2.server_address[1]}"
        assert agent_ready._probe_sync() is False
        srv2.shutdown()
        srv2.server_close()
    finally:
        srv.shutdown()
        srv.server_close()
        (openclaw_client.GATEWAY_URL, openclaw_client._token, openclaw_client.AGENT_ID,
         openclaw_client._fell_back, agent_ready.agent_problem) = saved
        _TwoAgents.agents = {"main"}


def test_a_consult_refused_for_no_agent_switches_to_main_and_asks_again():
    """The consult lane meets the gateway's own "pick an agent" 400 when the agent was
    added within this session (no voice context asked since): it switches to main and
    asks once more; any other 400 keeps the gateway's default."""
    import io
    import urllib.error

    oc = openclaw_client
    saved = (oc.AGENT_ID, oc._fell_back, oc._completions_sync, oc._token)
    models = []

    def no_owner():
        return urllib.error.HTTPError(
            "http://gw/v1/chat/completions", 400, "Bad Request", {},
            io.BytesIO(b'{"error":{"message":"Multiple agents are configured, but this '
                       b'operation has no explicit owner. Select an agent explicitly."}}'))

    def once(err):
        def sync(message, token, timeout):
            models.append(oc.agent_model())
            if len(models) == 1:
                raise err()
            return "the answer"
        return sync

    try:
        oc._token = lambda: "test-token"
        oc.AGENT_ID, oc._fell_back = None, False
        oc._completions_sync = once(no_owner)
        out, answered = asyncio.run(oc._completions_consult("hello", timeout=30))
        assert out.text == "the answer" and answered
        assert models == ["openclaw", "openclaw/main"] and oc.agent_id() == "main"
        # Another 400 is the request's own: no switch, and no retry of a 4xx.
        models.clear()
        oc._fell_back = False
        oc._completions_sync = once(lambda: urllib.error.HTTPError(
            "http://gw", 400, "Bad Request", {}, io.BytesIO(b'{"error":"bad model"}')))
        out, _ = asyncio.run(oc._completions_consult("hello", timeout=30))
        assert out.text is None and models == ["openclaw"] and oc.agent_id() is None
    finally:
        oc.AGENT_ID, oc._fell_back, oc._completions_sync, oc._token = saved


def test_a_switch_another_caller_made_meanwhile_is_still_asked_for():
    """Two callers ask with no agent at once (the start's wait and a phone call): the one
    that loses the switch still asks again naming main, and records no problem."""
    class Racer(_TwoAgents):
        def do_GET(self):
            if "agent=" not in self.path:
                openclaw_client._fell_back = True   # the other caller's switch, made now
            super().do_GET()

    srv = _serve(Racer)
    saved = (openclaw_client.GATEWAY_URL, openclaw_client._token, openclaw_client.AGENT_ID,
             openclaw_client._fell_back, agent_ready.agent_problem)
    openclaw_client.GATEWAY_URL = f"http://127.0.0.1:{srv.server_address[1]}"
    openclaw_client._token = lambda: "test-token"
    Racer.memory = 200
    try:
        openclaw_client.AGENT_ID, openclaw_client._fell_back = None, False
        assert agent_ready._probe_sync() is True and agent_ready.agent_problem is None
        openclaw_client._fell_back = False
        from teaport_brain import host_context
        saved_has = host_context.HAS_AGENT
        host_context.HAS_AGENT = True
        try:
            assert asyncio.run(host_context.fetch("sip")) is not None
        finally:
            host_context.HAS_AGENT = saved_has
    finally:
        srv.shutdown()
        srv.server_close()
        (openclaw_client.GATEWAY_URL, openclaw_client._token, openclaw_client.AGENT_ID,
         openclaw_client._fell_back, agent_ready.agent_problem) = saved


# ---- the room without wake words (#559) -------------------------------------------------

async def test_a_held_room_drops_and_counts_what_it_hears_and_never_logs_the_words():
    ready, _ = _waiter([False])
    hold = agent_ready.RoomHold(ready)
    lines = []
    sink = logger.add(lambda m: lines.append(str(m)), level="INFO")
    try:
        assert hold.asleep and hold.phrases == []
        assert await hold.final("what's the weather in synthetic town", _push([])) is None
        assert await hold.final("hello?", _push([])) is None
        hold.open("the box is ready to talk")
        assert await hold.final("and now?", _push([])) == "and now?"
        hold.open("again")   # once
    finally:
        logger.remove(sink)
    assert not hold.asleep and hold.dropped == 2 and hold.opened_for == "the box is ready to talk"
    assert sum("still starting" in ln for ln in lines) == 1, lines
    assert any("2 thing(s) said before it not answered" in ln for ln in lines), lines
    assert not any("weather" in ln or "hello" in ln for ln in lines), lines


async def test_a_held_room_waits_for_the_latch_or_a_setup_that_opens_it():
    ready, _ = _waiter([False] * 3)
    slept = []

    async def sleep(s):
        slept.append(s)
        if len(slept) == 4:
            await ready.run()   # OpenClaw comes up while the room waits
    hold = agent_ready.RoomHold(ready, poll_s=10.0, sleep=sleep)
    assert await hold.until_ready() is True
    assert hold.asleep, "the caller opens it, after the voice context is asked again"
    asked = []

    async def refresh():
        asked.append(1)
    hold.refresh = refresh
    assert await hold.reopen("the box is ready to talk") is True
    assert asked == [1] and not hold.asleep
    assert await hold.reopen("again") is False
    # A session that ended stops the wait.
    hold = agent_ready.RoomHold(_waiter([False])[0], poll_s=0.01)
    assert await asyncio.wait_for(hold.until_ready(ended=lambda: True), 2) is False

    other, _ = _waiter([False])
    hold = agent_ready.RoomHold(other, poll_s=0.01)

    async def setup():
        await asyncio.sleep(0.02)
        hold.open("first-boot setup")
    asyncio.ensure_future(setup())
    assert await asyncio.wait_for(hold.until_ready(), 2) is False


def test_the_face_shows_for_a_setup_before_the_box_is_ready():
    from fastapi.testclient import TestClient
    from teaport_brain import gateway_server
    saved = agent_ready.READY
    try:
        agent_ready.READY = agent_ready.AgentReady(has_agent=True)
        box = TestClient(gateway_server.app, base_url="http://127.0.0.1:7861",
                         client=("127.0.0.1", 50000))
        assert box.get("/ready").status_code == 503
        agent_ready.READY.show_face("first-boot setup")
        r = box.get("/ready")
        assert r.status_code == 200 and r.json() == {"ready": False, "gave_up": False,
                                                     "face": "first-boot setup"}
        assert not agent_ready.READY.is_ready(), "the latch stays shut"
    finally:
        agent_ready.READY = saved


def test_the_boot_window_counts_from_the_box_s_boot_not_the_brain_s_start():
    """#559 review D: a brain restarted by itself long after the boot is past the window
    at once (a down engine is said so), however recently its process started."""
    ready = agent_ready.AgentReady(has_agent=True, wait_s=300.0, since_boot=lambda: 3600.0)
    assert not ready.in_boot_window()
    assert agent_ready.seconds_since_boot() > 0


def test_the_boot_clock_falls_back_to_the_monotonic_one():
    """#559 review 5: where time has no CLOCK_BOOTTIME, seconds since boot read as the
    monotonic clock (on Linux that is since boot too, suspend aside)."""
    import time as real_time
    fake = SimpleNamespace(monotonic=lambda: 42.0, clock_gettime=real_time.clock_gettime)
    saved, agent_ready.time = agent_ready.time, fake
    try:
        assert agent_ready.seconds_since_boot() == 42.0
    finally:
        agent_ready.time = saved


def test_the_boot_window_is_boot_wait_s_from_the_start():
    clock = Clock()
    ready = agent_ready.AgentReady(has_agent=True, wait_s=300.0, since_boot=clock)
    assert ready.in_boot_window()
    clock.t = 299.0
    assert ready.in_boot_window()
    clock.t = 300.0
    assert not ready.in_boot_window()


class _Stt:
    """An STT whose connects answer `answers` in turn (True: an engine session)."""

    def __init__(self, answers, busy=False):
        self.answers = list(answers)
        self.stt_available = self.answers.pop(0)
        self.slot_busy = busy if self.stt_available is False else None
        self.reconnects = 0
        self.wake_gate = None

    async def reconnect(self, why, quiet=False):
        self.reconnects += 1
        self.stt_available = self.answers.pop(0) if self.answers else True


def _engine_session(stt):
    async def resolved():
        pass
    return SimpleNamespace(stt=stt, _stt_resolved=resolved)


async def test_a_room_before_the_engine_is_up_retries_quietly_within_the_boot_bound():
    from teaport_brain import gateway_server as gs
    saved = (agent_ready.READY, gs.stt_engine_seen)
    slept = []

    async def sleep(s):
        slept.append(s)
    try:
        agent_ready.READY = agent_ready.AgentReady(has_agent=True, since_boot=lambda: 10.0)
        gs.stt_engine_seen = lambda: False
        stt = _Stt([False, False, False, True])
        await gs._room_engine_wait(_engine_session(stt), sleep=sleep)
        assert stt.stt_available is True and stt.reconnects == 3
        assert slept == [gs.ENGINE_RETRY_S] * 3
        # An engine that was up and went away is not waited for: greet() says so.
        gs.stt_engine_seen = lambda: True
        stt = _Stt([False, True])
        await gs._room_engine_wait(_engine_session(stt), sleep=sleep)
        assert stt.stt_available is False and stt.reconnects == 0
        # Nor a held slot (another session has the engine), nor past the boot bound.
        gs.stt_engine_seen = lambda: False
        stt = _Stt([False, True], busy=True)
        await gs._room_engine_wait(_engine_session(stt), sleep=sleep)
        assert stt.reconnects == 0
        clock = Clock()
        agent_ready.READY = agent_ready.AgentReady(has_agent=True, since_boot=clock)
        clock.t = agent_ready.BOOT_WAIT_S
        stt = _Stt([False, True])
        await gs._room_engine_wait(_engine_session(stt), sleep=sleep)
        assert stt.reconnects == 0
    finally:
        agent_ready.READY, gs.stt_engine_seen = saved


async def _dial_room(ready, query, *, stt=None, setup=False, leave=False, refresh=None,
                     open_latch=True, greet_fails=False):
    """One room /talk connection through run_relay_bot, the pipeline stubbed as pipecat
    runs it: on_client_connected is a task of its own, and the transport's cleanup waits
    for it before the pipeline's run returns. The bridge connects; then the latch opens
    (`open_latch`), a first-boot setup takes the session (`setup`), or the bridge leaves
    (`leave`). `refresh`: the hold's voice-context ask. Returns a namespace: the hold, what
    was queued, the greetings before the latch opened and in all, the refreshes, and
    whether the handler had finished when cleanup waited for it."""
    from teaport_brain import first_boot, gateway_server as gs, session_arbiter as arb
    handlers, built, greeted, queued, refreshed = {}, [], [], [], []
    connected, ended = asyncio.Event(), asyncio.Event()
    out = SimpleNamespace(handler_done=None)

    class Transport:
        def __init__(self, **kw):
            pass

        def event_handler(self, name):
            def register(fn):
                handlers[name] = fn
                return fn
            return register

    class Task:
        def __init__(self):
            self.finished = False

        async def queue_frames(self, frames):
            queued.extend(frames)

        async def cancel(self):
            self.finished = True

        def has_finished(self):
            return self.finished

    class Runner:
        def __init__(self, **kw):
            pass

        async def run(self, task):
            handler = asyncio.ensure_future(handlers["on_client_connected"](None, None))
            connected.set()
            await ended.wait()
            if leave:
                await handlers["on_client_disconnected"](None, None)
            task.finished = True
            # The transport's cleanup: it waits for its running event handlers.
            try:
                await asyncio.wait_for(asyncio.shield(handler), 2)
                out.handler_done = True
            except asyncio.TimeoutError:
                out.handler_done = False
                handler.cancel()

    async def resolved():
        pass

    def build(transport, **kw):
        built.append(kw)
        hold = kw.get("room_hold")
        if hold is not None:
            async def ask():
                refreshed.append(1)
                if refresh is not None:
                    await refresh(hold)
            hold.refresh = ask
        out.session = SimpleNamespace(task=Task(), tts=SimpleNamespace(espeak_language="en-us"),
                               followup_gate=SimpleNamespace(user_heard=False),
                               client_notes=SimpleNamespace(limits=lambda: {}),
                               should_end=False, stt=stt or _Stt([True]),
                               _stt_resolved=resolved, room_hold=hold)
        return out.session

    async def greet_as_response(ws, session):
        if greet_fails:
            raise RuntimeError("the socket went away")
        greeted.append(session.room_hold.asleep if session.room_hold else None)
        return asyncio.ensure_future(asyncio.sleep(0))

    async def first_boot_run(session):
        if setup:
            session.room_hold.open("first-boot setup")

    class WS:
        def __init__(self):
            self.query_params, self.sent, self.closed = query, [], []

        async def send_text(self, text):
            self.sent.append(json.loads(text))

        async def close(self, code=1000, reason=None):
            self.closed.append((code, reason))

    saved = (gs.TalkWebsocketTransport, gs.build_agent_session, gs.WorkerRunner,
             gs._greet_as_response, agent_ready.READY, first_boot.run, first_boot.listening,
             host_context.fetch, arb.ARBITER)
    gs.TalkWebsocketTransport, gs.build_agent_session, gs.WorkerRunner = Transport, build, Runner
    gs._greet_as_response, agent_ready.READY = greet_as_response, ready
    first_boot.run, first_boot.listening = first_boot_run, lambda: True
    arb.ARBITER = arb.SessionArbiter()

    async def no_context(*a, **k):
        return None
    host_context.fetch = no_context
    try:
        dial = asyncio.ensure_future(gs.run_relay_bot(WS()))
        await asyncio.wait_for(connected.wait(), 5)
        await asyncio.sleep(0.2)
        out.before = list(greeted)
        if leave:
            ended.set()
            await asyncio.wait_for(dial, 5)
            await ready.run()               # OpenClaw comes up after the bridge left
            await asyncio.sleep(0.6)
        else:
            if open_latch:
                await ready.run()
            await asyncio.sleep(0.6)
            ended.set()
            await asyncio.wait_for(dial, 5)
    finally:
        (gs.TalkWebsocketTransport, gs.build_agent_session, gs.WorkerRunner,
         gs._greet_as_response, agent_ready.READY, first_boot.run, first_boot.listening,
         host_context.fetch, arb.ARBITER) = saved
    out.hold, out.queued, out.greeted, out.refreshed = (built[0].get("room_hold"), queued,
                                                        greeted, refreshed)
    return out


async def test_a_room_without_wake_words_is_greeted_only_once_openclaw_is_up():
    ready = agent_ready.AgentReady(has_agent=True, probe=_true, poll_s=0.0)
    r = await _dial_room(ready, {"features": "volume,restart,local", "client": "local-audio"})
    assert isinstance(r.hold, agent_ready.RoomHold)
    assert r.before == [], "greeted before OpenClaw was up"
    assert r.greeted == [False], "greeted once, the hold open by then"
    assert r.hold.opened_for == "the box is ready to talk" and r.refreshed == [1]
    # The bridge is told the session is ready while it waits (first boot may take it).
    assert sum(1 for f in r.queued if getattr(f, "message", None) == {"type": "ready"}) == 1
    assert r.handler_done


async def test_a_room_start_that_fails_says_so():
    """#559 review B: the room's start is a task of its own; what goes wrong in it is
    logged as an error, not left to "Task exception was never retrieved"."""
    lines = []
    sink = logger.add(lambda m: lines.append((m.record["level"].name, str(m))), level="ERROR")
    try:
        ready = agent_ready.AgentReady(has_agent=True, probe=_true)
        await _dial_room(ready, {"features": "volume,restart,local", "client": "local-audio"},
                         greet_fails=True)
    finally:
        logger.remove(sink)
    assert any(lvl == "ERROR" and "the socket went away" in m for lvl, m in lines), lines


async def test_a_first_boot_setup_that_takes_the_held_room_is_its_greeting():
    ready = agent_ready.AgentReady(has_agent=True, probe=_true)
    r = await _dial_room(ready, {"features": "volume,restart,local", "client": "local-audio"},
                         setup=True, open_latch=False)
    assert r.hold.opened_for == "first-boot setup"
    assert r.greeted == [] and not ready.is_ready()


async def test_a_setup_room_gets_the_voice_context_once_openclaw_is_up():
    """#559 review 5: the setup opened the hold before OpenClaw was up; the session asks
    for the voice context once it is, so it stops answering from the persona file."""
    ready = agent_ready.AgentReady(has_agent=True, probe=_true)
    r = await _dial_room(ready, {"features": "volume,restart,local", "client": "local-audio"},
                         setup=True)
    assert r.hold.opened_for == "first-boot setup"
    assert r.greeted == [] and r.refreshed == [1]


async def test_a_setup_that_opens_the_hold_while_the_context_is_asked_is_not_greeted_over():
    """#559 review 2: the latch opened, and while the voice context was being asked for
    the first-boot setup took the session (its welcome is the greeting): no greeting."""
    async def setup_meanwhile(hold):
        hold.open("first-boot setup")
    ready = agent_ready.AgentReady(has_agent=True, probe=_true)
    r = await _dial_room(ready, {"features": "volume,restart,local", "client": "local-audio"},
                         refresh=setup_meanwhile)
    assert r.hold.opened_for == "first-boot setup"
    assert r.greeted == [], r.greeted


async def test_a_room_that_leaves_during_the_boot_wait_lets_its_session_go():
    """#559 review 1: the bridge left while the room waited for OpenClaw. The wait ends
    with the session: the transport's cleanup is not held, and OpenClaw coming up later
    greets nobody."""
    ready = agent_ready.AgentReady(has_agent=True, probe=_true)
    r = await _dial_room(ready, {"features": "volume,restart,local", "client": "local-audio"},
                         leave=True)
    assert r.handler_done, "the pipeline's cleanup waited on the boot wait"
    assert r.greeted == [] and r.refreshed == []


async def test_a_room_whose_engine_never_comes_stops_retrying_when_it_leaves():
    """#559 review 1: an engine retried quietly at boot is not retried for a session
    that has ended."""
    ready = agent_ready.AgentReady(has_agent=True, probe=_true, since_boot=lambda: 10.0)
    stt = _Stt([False] * 10_000)
    from teaport_brain import gateway_server as gs
    saved = (gs.stt_engine_seen, gs.ENGINE_RETRY_S)
    gs.stt_engine_seen, gs.ENGINE_RETRY_S = (lambda: False), 0.01
    try:
        r = await _dial_room(ready, {"features": "volume,restart,local",
                                     "client": "local-audio"}, stt=stt, leave=True)
        n = stt.reconnects
        await asyncio.sleep(0.2)
    finally:
        gs.stt_engine_seen, gs.ENGINE_RETRY_S = saved
    assert r.handler_done and n > 0 and stt.reconnects == n, (n, stt.reconnects)


async def test_a_held_room_is_kept_alive_from_its_start():
    """#559 review 3: pipecat's idle timeout counts only speech, so a quiet room waiting
    for the engine and OpenClaw is told it is in use from the start, not after 30 s."""
    from teaport_brain.agent_session import HoldKeepAliveFrame
    ready = agent_ready.AgentReady(has_agent=True, probe=_true)
    r = await _dial_room(ready, {"features": "volume,restart,local", "client": "local-audio"},
                         open_latch=False)
    assert any(isinstance(f, HoldKeepAliveFrame) for f in r.queued), r.queued


async def test_a_room_that_connects_once_the_box_is_ready_is_not_held():
    ready = agent_ready.AgentReady(has_agent=False)
    r = await _dial_room(ready, {"features": "volume,restart,local", "client": "local-audio"})
    assert r.hold is None and r.greeted == [None]
    # Nor is a Talk session, ever.
    ready = agent_ready.AgentReady(has_agent=True, probe=_true)
    r = await _dial_room(ready, {"client": "web"})
    assert r.hold is None and r.greeted == [None]


# ---- the boot logo ----------------------------------------------------------------------

class Logo:
    """The boot logo, up until `down()`; counts the looks."""

    def __init__(self, up=True):
        self.up, self.looks = up, 0

    def __call__(self):
        self.looks += 1
        return self.up

    def down(self):
        self.up = False


async def test_the_box_is_not_ready_to_talk_while_its_boot_logo_shows():
    """OpenClaw up is not enough: the logo says the box is not ready yet. The logo is not
    looked at before OpenClaw is up, nor once it has been seen gone; each change is said
    once in the log."""
    logo = Logo()
    ready = agent_ready.AgentReady(has_agent=True, probe=_true, logo_up=logo)
    assert not ready.is_ready() and logo.looks == 0, "no look before OpenClaw is up"
    lines = []
    sink = logger.add(lambda m: lines.append(str(m)), level="INFO")
    try:
        await ready.run()
        assert ready.ready and not ready.is_ready() and not ready.is_ready()
        logo.down()
        assert ready.is_ready()
        looks = logo.looks
        logo.up = True   # it shows only at a boot: not looked for again
        assert ready.is_ready() and logo.looks == looks
    finally:
        logger.remove(sink)
    assert sum("start-up logo is still showing" in ln for ln in lines) == 1, lines
    assert sum("start-up logo has ended" in ln for ln in lines) == 1, lines


async def test_a_box_without_a_logo_is_ready_with_openclaw_and_says_nothing_of_it():
    logo = Logo(up=False)
    ready = agent_ready.AgentReady(has_agent=False, logo_up=logo)
    lines = []
    sink = logger.add(lambda m: lines.append(str(m)), level="INFO")
    try:
        assert ready.is_ready() and ready.is_ready() and logo.looks == 1
    finally:
        logger.remove(sink)
    assert not any("logo" in ln for ln in lines), lines


def test_ready_route_says_200_while_the_logo_shows_or_the_face_would_wait_for_ever():
    """/ready is what the face waits on before it stops the logo: it must not wait on
    the logo itself."""
    from fastapi.testclient import TestClient
    from teaport_brain import gateway_server
    saved = agent_ready.READY
    try:
        agent_ready.READY = agent_ready.AgentReady(has_agent=False, logo_up=Logo())
        box = TestClient(gateway_server.app, base_url="http://127.0.0.1:7861",
                         client=("127.0.0.1", 50000))
        assert box.get("/ready").status_code == 200
        assert not agent_ready.READY.is_ready()
        agent_ready.READY = agent_ready.AgentReady(has_agent=True, logo_up=Logo())
        agent_ready.READY.show_face("first-boot setup")
        assert box.get("/ready").status_code == 200
    finally:
        agent_ready.READY = saved


async def test_a_wake_word_while_the_logo_shows_is_not_heard():
    logo = Logo()
    ready = agent_ready.AgentReady(has_agent=False, logo_up=logo)
    gate, pushed = _room(ready)
    assert await gate.final("wake up, what's the time", push=_push(pushed)) is None
    assert gate.asleep and pushed == []
    logo.down()
    assert await gate.final("wake up, what's the time", push=_push(pushed)) == "what's the time"


async def test_a_held_room_stays_held_until_the_logo_ends():
    logo = Logo()
    ready = agent_ready.AgentReady(has_agent=False, logo_up=logo)
    slept = []

    async def sleep(s):
        slept.append(s)
        if len(slept) == 3:
            logo.down()
    hold = agent_ready.RoomHold(ready, poll_s=10.0, sleep=sleep)
    assert await hold.final("hello?", _push([])) is None
    assert await hold.until_ready() is True and len(slept) == 3


async def test_the_wait_for_the_logo_sleeps_between_looks_and_says_so_once_each_way():
    logo, slept = Logo(), []

    async def sleep(s):
        slept.append(s)
        if len(slept) == 4:
            logo.down()
    lines = []
    sink = logger.add(lambda m: lines.append(str(m)), level="INFO")
    try:
        assert await agent_ready.until_boot_logo_down("a synthetic line", logo_up=logo,
                                                      poll_s=0.5, sleep=sleep) is True
    finally:
        logger.remove(sink)
    assert slept == [0.5] * 4
    assert sum("start-up logo is showing" in ln for ln in lines) == 1, lines
    assert sum("start-up logo has ended" in ln for ln in lines) == 1, lines
    # No logo: on at once, nothing said, no sleep.
    lines.clear()
    sink = logger.add(lambda m: lines.append(str(m)), level="INFO")
    try:
        assert await agent_ready.until_boot_logo_down("x", logo_up=Logo(up=False),
                                                      sleep=sleep) is True
    finally:
        logger.remove(sink)
    assert len(slept) == 4 and not any("logo" in ln for ln in lines), lines


async def test_the_wait_for_the_logo_ends_with_the_session_or_a_cancel():
    ended = []

    async def sleep(s):
        ended.append(1)
    assert await agent_ready.until_boot_logo_down("x", ended=lambda: bool(ended),
                                                  logo_up=Logo(), sleep=sleep) is False
    # The real sleep: the loop runs on meanwhile, and a cancel ends the wait.
    waiting = asyncio.ensure_future(agent_ready.until_boot_logo_down(
        "x", logo_up=Logo(), poll_s=0.01))
    ticks = 0
    for _ in range(5):
        await asyncio.sleep(0.01)
        ticks += 1
    assert ticks == 5 and not waiting.done()
    waiting.cancel()
    try:
        await waiting
        raise AssertionError("the cancel was swallowed")
    except asyncio.CancelledError:
        pass


async def test_a_room_is_not_greeted_while_the_logo_shows():
    logo = Logo()
    ready = agent_ready.AgentReady(has_agent=False, logo_up=logo)
    r = await _dial_room(ready, {"features": "volume,restart,local", "client": "local-audio"})
    assert isinstance(r.hold, agent_ready.RoomHold), "held: the logo shows"
    assert r.greeted == [], "greeted over the logo"
    logo.down()
    r = await _dial_room(ready, {"features": "volume,restart,local", "client": "local-audio"})
    assert r.hold is None and r.greeted == [None]


async def _true():
    return True


def main():
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        if asyncio.iscoroutinefunction(fn):
            asyncio.run(fn())
        else:
            fn()
        print(f"  ok {fn.__name__}")


if __name__ == "__main__":
    main()
    print("ALL PASS")
