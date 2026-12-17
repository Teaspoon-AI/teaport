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

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pinned_pipecat import require_pinned  # noqa: E402

require_pinned()

for k, v in (("TEAPORT_URL", "ws://127.0.0.1:9/v1/realtime"),
             ("LLM_BASE_URL", "http://127.0.0.1:9/v1"), ("LLM_API_KEY", "not-a-real-key")):
    os.environ.setdefault(k, v)

from loguru import logger  # noqa: E402
from pipecat.frames.frames import TranscriptionFrame  # noqa: E402
from pipecat.processors.aggregators.llm_context import LLMContext  # noqa: E402

from teaport_brain import agent_ready, openclaw_client, wake_gate  # noqa: E402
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
