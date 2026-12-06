# teaport — the brain's own port (#477). It listens on the box alone (BRAIN_LISTEN,
# 127.0.0.1; a NemoClaw install adds the docker bridge's address, bound before docker
# brings it up), and it refuses to start without GATEWAY_TOKEN unless it runs open on
# purpose (TEAPORT_ALLOW_NO_AUTH, a developer's). With no token, /talk admits no one.
#
# Synthetic addresses only: 192.0.2.1 is TEST-NET-1, held by no interface here, as the
# bridge's address is before docker creates it.
import os
import pathlib
import re
import socket
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pinned_pipecat import require_pinned  # noqa: E402

require_pinned()

TOKEN = "t0k3n-" + "5" * 24
os.environ["GATEWAY_TOKEN"] = TOKEN
os.environ.pop("TEAPORT_ALLOW_NO_AUTH", None)

from fastapi.testclient import TestClient  # noqa: E402
from starlette.websockets import WebSocketDisconnect  # noqa: E402

import appliance  # noqa: E402
from tempdirs import tempdir  # noqa: E402
from teaport_brain import gateway_server, settings, settings_access  # noqa: E402

REPO = pathlib.Path(__file__).resolve().parents[2]


def _raises(exc, fn, *a):
    try:
        fn(*a)
    except exc as e:
        return e
    raise AssertionError(f"{fn.__name__}{a} did not raise {exc.__name__}")


def test_the_brain_listens_on_the_box_alone_by_default():
    assert settings.setting("BRAIN_LISTEN", env={}) == "127.0.0.1"
    assert gateway_server.listen_addresses("127.0.0.1") == ["127.0.0.1"]
    # NemoClaw's: the bridge too; each address once, commas or spaces
    assert gateway_server.listen_addresses(" 127.0.0.1, 172.18.0.1 127.0.0.1 ") == [
        "127.0.0.1", "172.18.0.1"]
    assert gateway_server.listen_addresses("::1") == ["::1"]
    # a name would be resolved once, at start: refused, as is nothing at all
    # IPv6 sockets are bound IPv6-only: a scoped or IPv4-mapped address would never bind,
    # and a bind failure restarts the unit; refused at the start instead (exit 78)
    for bad in ("", " , ", "localhost", "teaport.local", "127.0.0.1,nope",
                "fe80::1%lo", "::ffff:127.0.0.1"):
        _raises(ValueError, gateway_server.listen_addresses, bad)
    # one address in two spellings is one; a wildcard beside another address of its own
    # family never binds both (EADDRINUSE, exit 3 and a restart loop): refused (exit 78)
    assert gateway_server.listen_addresses("::1, 0::1") == ["::1"]
    assert gateway_server.listen_addresses("0.0.0.0,::1") == ["0.0.0.0", "::1"]
    assert gateway_server.listen_addresses(":: 0.0.0.0") == ["::", "0.0.0.0"]
    for overlap in ("0.0.0.0,127.0.0.1", "127.0.0.1 0.0.0.0", "::,::1", "172.18.0.1,0.0.0.0,::1"):
        _raises(ValueError, gateway_server.listen_addresses, overlap)


def _nonlocal_bind() -> bool:
    """net.ipv4.ip_nonlocal_bind: set, any address binds, freely or not."""
    try:
        return pathlib.Path("/proc/sys/net/ipv4/ip_nonlocal_bind").read_text().strip() == "1"
    except OSError:
        return False


def test_the_bridge_address_is_bound_before_any_interface_holds_it():
    socks = gateway_server.listen_sockets(["127.0.0.1", "192.0.2.1"], 0)
    try:
        assert [s.getsockname()[0] for s in socks] == ["127.0.0.1", "192.0.2.1"]
    finally:
        for s in socks:
            s.close()
    # the same bind, plain, is refused: what the free bind is for. Not on a host with
    # ip_nonlocal_bind set, where every bind is free.
    if _nonlocal_bind():
        return
    plain = socket.socket()
    try:
        e = _raises(OSError, plain.bind, ("192.0.2.1", 0))
        assert e.errno == 99, e  # EADDRNOTAVAIL
    finally:
        plain.close()


def test_uvicorn_serves_on_the_sockets_bound_here():
    # serve() hands uvicorn sockets bound but not listening: asyncio listens on them. A
    # small app, as the brain's own startup needs the engine.
    import threading
    import time
    import urllib.request

    import uvicorn
    from fastapi import FastAPI

    app = FastAPI()

    @app.get("/health")
    def health():
        return {"ok": True}

    socks = gateway_server.listen_sockets(["127.0.0.1", "192.0.2.1"], 0)
    port = socks[0].getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    t = threading.Thread(target=server.run, kwargs={"sockets": socks}, daemon=True)
    t.start()
    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.05)
        assert server.started
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as r:
            assert r.status == 200
    finally:
        server.should_exit = True
        t.join(10)


def test_a_failed_bind_leaves_no_socket_open():
    held = socket.socket()
    held.bind(("127.0.0.1", 0))
    held.listen()
    made = []
    real = socket.socket

    class Recorded(real):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            made.append(self)

    socket.socket = Recorded
    try:
        port = held.getsockname()[1]
        _raises(OSError, gateway_server.listen_sockets, ["192.0.2.1", "127.0.0.1"], port)
    finally:
        socket.socket = real
        held.close()
    assert len(made) == 2 and all(s.fileno() == -1 for s in made), made


def test_no_token_refuses_to_start_unless_open_on_purpose():
    before = gateway_server.GATEWAY_TOKEN
    gateway_server.GATEWAY_TOKEN = ""
    try:
        e = _raises(SystemExit, gateway_server.refuse_without_token)
        assert e.code == gateway_server.EXIT_CONFIG == 78
        os.environ["TEAPORT_ALLOW_NO_AUTH"] = "1"
        assert gateway_server.refuse_without_token() is None
        os.environ["TEAPORT_ALLOW_NO_AUTH"] = "off"
        _raises(SystemExit, gateway_server.refuse_without_token)
    finally:
        gateway_server.GATEWAY_TOKEN = before
        os.environ.pop("TEAPORT_ALLOW_NO_AUTH", None)
    assert gateway_server.refuse_without_token() is None  # a token: nothing to refuse


def test_the_token_check_admits_no_one_when_none_is_set():
    ok = settings_access.gateway_token_ok
    assert ok(TOKEN, TOKEN) and not ok("wrong", TOKEN) and not ok(None, TOKEN)
    # an empty token matches an empty one (token_matches): never let that through
    assert settings_access.token_matches("", "")
    assert not ok("", "") and not ok(None, "") and not ok("anything", "")
    os.environ["TEAPORT_ALLOW_NO_AUTH"] = "yes"
    try:
        assert ok(None, "")
        assert not ok("wrong", TOKEN)  # open on purpose only when no token is set
    finally:
        os.environ.pop("TEAPORT_ALLOW_NO_AUTH", None)


def test_talk_is_closed_to_anyone_without_the_token():
    client = TestClient(gateway_server.app)  # no lifespan: only the socket's own check

    def closed(url):
        try:
            with client.websocket_connect(url) as ws:
                ws.receive_text()
        except WebSocketDisconnect as e:
            return e.code
        return None

    assert closed("/talk?token=wrong") == 1008
    assert closed("/talk") == 1008
    before = gateway_server.GATEWAY_TOKEN
    gateway_server.GATEWAY_TOKEN = ""   # a brain that started without one, somehow
    try:
        assert closed("/talk") == 1008
        assert closed("/talk?token=") == 1008
    finally:
        gateway_server.GATEWAY_TOKEN = before


def test_the_unit_takes_a_refused_start_as_final():
    unit = (REPO / "systemd" / "teaport-brain.service.in").read_text()
    assert f"\nRestartPreventExitStatus={gateway_server.EXIT_CONFIG}\n" in unit
    start = next(line for line in unit.splitlines() if line.startswith("ExecStart="))
    assert "--host" not in start  # BRAIN_LISTEN decides


def _install_fn(name: str) -> str:
    text = (REPO / "install.sh").read_text()
    m = re.search(rf"^{name}\(\) {{\n.*?^}}\n", text, re.S | re.M)
    assert m, name
    return m.group(0)


def test_install_writes_the_box_alone_and_for_nemoclaw_the_bridge():
    text = (REPO / "install.sh").read_text()
    fn = "BRAIN_BRIDGE_ADDR=172.18.0.1\n" + _install_fn("brain_listen")
    # (AGENT_MODE, a sandbox-recover unit on the box) -> the brain.env line
    for mode, unit, want in (
            ("", False, "BRAIN_LISTEN=127.0.0.1"),
            ("openclaw", False, "BRAIN_LISTEN=127.0.0.1"),
            ("nemoclaw", True, "BRAIN_LISTEN=127.0.0.1,172.18.0.1"),
            # moved to host OpenClaw, the old recover unit still there: it follows
            ("openclaw", True, "BRAIN_LISTEN=127.0.0.1"),
            # a repair run that can't see the sandbox (root's home): seeded, so it stays
            ("", True, "?BRAIN_LISTEN=127.0.0.1,172.18.0.1")):
        stub = f"systemctl() {{ {'true' if unit else 'false'}; }}\n"
        out = subprocess.run(["bash", "-c", f"{stub}{fn}AGENT_MODE={mode}; brain_listen"],
                             capture_output=True, text=True, check=True).stdout.strip()
        assert out == want, (mode, unit, out)
        assert gateway_server.listen_addresses(out.split("=", 1)[1])  # the brain takes it
    assert '"BRAIN_PORT=$BRAIN_PORT" "$(brain_listen)"' in text
    assert 'brain_ws="ws://$BRAIN_BRIDGE_ADDR:${BRAIN_PORT}/talk"' in text
    assert "\nBRAIN_BRIDGE_ADDR=172.18.0.1\n" in text
    # --only brain: a NemoClaw box keeps its sandbox's way in, seeded before the new brain
    only = _install_fn("main_brain_only")
    calls = [only.index(f"\n  {c}") for c in ("brain_listen_seed\n", "brain_deb_keep\n",
                                                "brain_swap \"$BRAIN_DEB_CACHED\"")]
    assert calls == sorted(calls), calls
    seed = _install_fn("brain_listen_seed")
    assert "teaport-sandbox-recover.service" in seed
    assert '"?BRAIN_LISTEN=127.0.0.1,$BRAIN_BRIDGE_ADDR"' in seed


def test_install_mints_a_token_where_brain_env_has_an_empty_one():
    """GATEWAY_TOKEN="", '' or blanks is no token to the brain, which refuses to start
    (#477 review). The installer reads it the same way and mints one, rather than handing
    the quotes to the plugin and the bridge and then failing the brain's restart."""
    fns = (_install_fn("read_env_file") + _install_fn("env_value")
           + _install_fn("resolve_gateway_token"))

    def resolved(brain_env: str, preset: str = "") -> str:
        etc = pathlib.Path(tempdir("install-token-"))
        (etc / "brain.env").write_text(brain_env)
        script = (fns + f'ETC={etc}; GATEWAY_TOKEN={preset}; unset TEAPORT_GATEWAY_TOKEN\n'
                  'set -euo pipefail; resolve_gateway_token; printf %s "$GATEWAY_TOKEN"')
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                               check=True).stdout

    for empty in ('GATEWAY_TOKEN=""\n', "GATEWAY_TOKEN=''\n", "GATEWAY_TOKEN= \n",
                  'GATEWAY_TOKEN=" "\n', "GATEWAY_TOKEN=\n", "BRAIN_PORT=7861\n",
                  "GATEWAY_TOKEN=made-up-1\nGATEWAY_TOKEN=\"\"\n"):  # the last one wins
        got = resolved(empty)
        assert re.fullmatch(r"[0-9a-f]{36}", got), (empty, got)  # a new one
    for kept, want in (("GATEWAY_TOKEN=made-up-1\n", "made-up-1"),
                       ('GATEWAY_TOKEN="made-up-1"\n', "made-up-1"),
                       ("GATEWAY_TOKEN='made-up-1' \n", "made-up-1"),
                       ("GATEWAY_TOKEN=\"\"\nGATEWAY_TOKEN=made-up-1\n", "made-up-1")):
        assert resolved(kept) == want, kept
    assert resolved('GATEWAY_TOKEN=""\n', preset="made-up-2") == "made-up-2"
    # wait_for_idle reads the token and the port with the same reader
    idle = _install_fn("wait_for_idle")
    assert 'token="$(env_value "$envtxt" GATEWAY_TOKEN)"' in idle
    assert 'port="$(env_value "$envtxt" BRAIN_PORT)"' in idle


def test_a_plain_apt_install_keeps_the_nemoclaw_sandboxs_way_in():
    """A NemoClaw device set up before #477 has no BRAIN_LISTEN, and the new brain would
    listen on 127.0.0.1 alone: the package's postinst seeds the bridge address before it
    restarts the brain, as install.sh --only brain does. A line already there stays."""
    from test_wifi_root_env import SHOW_BRAIN_ENV, _postinst
    tmp = tempdir("teaport-postinst-listen-")
    _unit, _stopgap, script, env = _postinst(tmp, systemd=True)
    brain_env = pathlib.Path(tmp, "brain.env")
    stub = pathlib.Path(tmp, "bin", "systemctl")
    stub.write_text(f'#!/bin/sh\necho "$*" >> {tmp}/systemctl.log\n' + SHOW_BRAIN_ENV.format(tmp=tmp)
                    + f'case "$1 $2" in "cat teaport-sandbox-recover.service") [ -e {tmp}/nemoclaw ] ;; esac\n')

    def run() -> list[str]:
        p = subprocess.run(["sh", str(script), "configure"], capture_output=True, text=True, env=env)
        assert p.returncode == 0, p.stderr
        log = pathlib.Path(tmp, "systemctl.log").read_text().splitlines()
        pathlib.Path(tmp, "systemctl.log").unlink()
        return log

    brain_env.write_text("GATEWAY_TOKEN=made-up-1")  # no newline at the end
    run()
    assert brain_env.read_text() == "GATEWAY_TOKEN=made-up-1"  # not NemoClaw: nothing
    pathlib.Path(tmp, "nemoclaw").touch()
    log = run()
    assert brain_env.read_text() == "GATEWAY_TOKEN=made-up-1\nBRAIN_LISTEN=127.0.0.1,172.18.0.1\n"
    assert log.index("cat teaport-sandbox-recover.service") < log.index("try-restart teaport-brain.service"), log
    assert gateway_server.listen_addresses(
        settings.parse_env(brain_env.read_text())["BRAIN_LISTEN"]) == ["127.0.0.1", "172.18.0.1"]
    run()  # once only
    assert brain_env.read_text().count("BRAIN_LISTEN=") == 1
    brain_env.write_text("BRAIN_LISTEN=127.0.0.1\n")  # the operator's, kept
    run()
    assert brain_env.read_text() == "BRAIN_LISTEN=127.0.0.1\n"
    # an empty line is a hand edit, not a choice: the seed goes after it, and wins (#492)
    brain_env.write_text("BRAIN_LISTEN=\n")
    run()
    assert brain_env.read_text() == "BRAIN_LISTEN=\nBRAIN_LISTEN=127.0.0.1,172.18.0.1\n"
    assert settings.parse_env(brain_env.read_text())["BRAIN_LISTEN"] == "127.0.0.1,172.18.0.1"
    # quoted empty is empty too (settings.unquote, install.sh's env_value), and it is the
    # last assignment that counts: a value earlier in the file is overridden by it
    for empty in ('BRAIN_LISTEN=""\n', "BRAIN_LISTEN=' '\n", "BRAIN_LISTEN=127.0.0.1\nBRAIN_LISTEN=\n"):
        brain_env.write_text(empty)
        run()
        assert brain_env.read_text() == empty + "BRAIN_LISTEN=127.0.0.1,172.18.0.1\n", empty
        assert settings.parse_env(brain_env.read_text())["BRAIN_LISTEN"] == "127.0.0.1,172.18.0.1"
    # and a quoted value is a value
    brain_env.write_text('BRAIN_LISTEN="127.0.0.1"\n')
    run()
    assert brain_env.read_text() == 'BRAIN_LISTEN="127.0.0.1"\n'
    # the file the brain's unit reads, wherever install.sh put it (TEAPORT_ETC, #492);
    # /etc/teaport's is never touched
    elsewhere = pathlib.Path(tmp, "srv-teaport", "brain.env")
    elsewhere.parent.mkdir()
    elsewhere.write_text("GATEWAY_TOKEN=made-up-2\n")
    pathlib.Path(tmp, "brain-env-path").write_text(str(elsewhere))
    brain_env.write_text("GATEWAY_TOKEN=made-up-1\n")
    run()
    assert elsewhere.read_text() == "GATEWAY_TOKEN=made-up-2\nBRAIN_LISTEN=127.0.0.1,172.18.0.1\n"
    assert brain_env.read_text() == "GATEWAY_TOKEN=made-up-1\n"
    # no brain unit loaded: no path, nothing seeded anywhere
    pathlib.Path(tmp, "no-brain-unit").touch()
    elsewhere.write_text("GATEWAY_TOKEN=made-up-2\n")
    run()
    assert elsewhere.read_text() == "GATEWAY_TOKEN=made-up-2\n"
    assert brain_env.read_text() == "GATEWAY_TOKEN=made-up-1\n"


def test_the_discord_bridge_sends_the_token():
    # /talk admits no one without the token (#477): the bridge gets it from install.sh
    bridge = _install_fn("phase_bridge")
    assert bridge.index("resolve_gateway_token") < bridge.index('"BRIDGE_GATEWAY_TOKEN=$GATEWAY_TOKEN"')
    js = (REPO / "bridge" / "discord" / "index.js").read_text()
    assert 'const GATEWAY_TOKEN = setting("BRIDGE_GATEWAY_TOKEN") || "";' in js
    url = js[js.index("function brainUrl()"):]
    url = url[:url.index("\n}\n")]
    assert 'q.push("token=" + encodeURIComponent(GATEWAY_TOKEN))' in url
    # and never into a log line: those show BRAIN_URL, not brainUrl()
    assert not [ln for ln in js.splitlines() if "log(" in ln and "brainUrl()" in ln]


def _doctor_listen(ss_lines: list[str], *, nemoclaw: bool, listen: str) -> list[str]:
    """cmd_doctor's brain_listen_check, with ss and systemctl stood in for."""
    text = (REPO / "cli" / "teaport").read_text()
    prefix = text[:text.index('cmd="${1:-}"; shift || true')]
    etc = pathlib.Path(tempdir("doctor-listen-"))
    (etc / "brain.env").write_text(f"BRAIN_LISTEN={listen}\n")
    (etc / "ss.out").write_text("".join(line + "\n" for line in ss_lines))
    script = (prefix + f"ETC={etc}; BRAIN_PORT=7861\n"
              'warnc() { echo "WARN $*"; }\n'
              f'ss() {{ cat "{etc}/ss.out"; }}\n'
              f"systemctl() {{ return {0 if nemoclaw else 1}; }}\n"
              "brain_listen_check\n")
    p = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    return [line for line in p.stdout.splitlines() if line]


def test_doctor_reads_the_token_as_the_brain_does():
    """systemd and the brain take the LAST line for a key: doctor too, or it says "set"
    over a later empty line the brain refuses to start on, and fails a device that runs."""
    text = (REPO / "cli" / "teaport").read_text()
    prefix = text[:text.index('cmd="${1:-}"; shift || true')]
    etc = pathlib.Path(tempdir("doctor-token-"))
    for env, want in (("GATEWAY_TOKEN=made-up-1\nGATEWAY_TOKEN=\n", "FAIL"),
                      ("GATEWAY_TOKEN=\nGATEWAY_TOKEN=made-up-1\n", "OK"),
                      ('GATEWAY_TOKEN=""\n', "FAIL"), ("GATEWAY_TOKEN=made-up-1\n", "OK"),
                      ("LLM_BASE_URL=x\n", "FAIL")):
        (etc / "brain.env").write_text(env)
        script = (prefix + f"ETC={etc}\n" 'ok() { echo "OK $*"; }; failc() { echo "FAIL $*"; }\n'
                  'warnc() { echo "WARN $*"; }\ngateway_token_check\n')
        p = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
        assert p.returncode == 0 and p.stdout.split()[0] == want, (env, p.stdout, p.stderr)


def test_doctor_says_when_the_port_answers_beyond_the_box():
    box = "LISTEN 0 2048 127.0.0.1:7861 0.0.0.0:*"
    bridge = "LISTEN 0 2048 172.18.0.1:7861 0.0.0.0:*"
    assert _doctor_listen([box], nemoclaw=False, listen="127.0.0.1") == []
    assert _doctor_listen([box, bridge], nemoclaw=True, listen="127.0.0.1,172.18.0.1") == []
    for wide in ("LISTEN 0 2048 0.0.0.0:7861 0.0.0.0:*", "LISTEN 0 2048 [::]:7861 [::]:*",
                 "LISTEN 0 2048 192.168.1.50:7861 0.0.0.0:*"):
        out = _doctor_listen([wide], nemoclaw=False, listen="127.0.0.1")
        assert len(out) == 1 and "beyond the box" in out[0], out
    # a NemoClaw box whose brain left the bridge out: its sandbox can't reach it
    out = _doctor_listen([box], nemoclaw=True, listen="127.0.0.1")
    assert len(out) == 1 and "NemoClaw sandbox cannot reach" in out[0], out
    # the two copies of the bridge's address agree
    cli = (REPO / "cli" / "teaport").read_text()
    assert "\nBRAIN_BRIDGE_ADDR=172.18.0.1\n" in cli


if __name__ == "__main__":
    appliance.run_tests([fn for name, fn in list(globals().items()) if name.startswith("test_")])
