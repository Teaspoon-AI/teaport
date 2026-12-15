#
# The OpenRouter key this box's OpenClaw reads (#281, #546): one file, one writer.
#
# What has to hold:
#   - The file (agent_key.VIEW_NAME, beside the brain's key) holds the brain's key where the
#     brain's endpoint (brain.env's) is OpenRouter's, else a placeholder; never empty, mode
#     600, never a link. The brain writes it only where the installer made it: no file, and
#     nothing is run.
#   - A key saved through the one save (ai_account.save_key: the config page, the setup
#     page, adopt) lands in the brain's file, then the view follows and the gateway reads it
#     again (`openclaw secrets reload`); the key is in no CLI argument.
#   - A reload that fails is owed and tried again; after the last try a gateway that
#     answered owes a restart, which the Restarter makes only once nobody is talking. A
#     gateway that never answered reads the file when it starts.
#   - /health "agent_key" and `teaport status` / `teaport doctor` say where it stands,
#     including an owner's own model key in OpenClaw (look).
#   - No key reaches the journal.
#
# No test runs a real OpenClaw: the CLI is a fake script (FAKE_CLI) that records what it
# was given. Every key here is made up at runtime.
#
# Run: python test_agent_key.py   (or via pytest)
#
import asyncio
import json
import os
import secrets
import stat
import subprocess
import sys

from loguru import logger

import appliance
from tempdirs import tempdir
from teaport_brain import agent_backend, agent_key, ai_account, config_ui, openclaw_client
from test_llm_account_error import _cli  # `teaport status` / `doctor` with /health stubbed

for _name in ("LLM_API_KEY", "LLM_BASE_URL", "TEAPORT_URL"):
    os.environ.pop(_name, None)

OPENROUTER = "https://openrouter.ai/api/v1"
MODEL = "cfg.models.providers.openrouter.apiKey"
MEMORY = "cfg.memory.search.remote.apiKey"


def fake_key() -> str:
    return "-".join(("sk", "or", "v1", secrets.token_hex(24)))


# The fake `openclaw`: $d/reload says how `secrets reload` answers, $d/cfg.<path> what
# `config get <path> --json` prints (none: unset), $d/restart and $d/index how `gateway
# restart` and `memory index` answer.
FAKE_CLI = r"""#!/bin/bash
d="$FAKE_OPENCLAW_DIR"
printf '%s\n' "$*" >> "$d/argv"
case "$1 $2" in
  "secrets reload")
    case "$(cat "$d/reload" 2>/dev/null)" in
      fail) echo "Error: gateway closed (1006)" >&2; exit 1 ;;
      nogw) echo "Couldn't connect to OpenClaw." >&2; exit 1 ;;
    esac; exit 0 ;;
  "config get")
    if [ -s "$d/cfg.$3" ]; then echo "[plugins] loaded"; cat "$d/cfg.$3"; exit 0; fi
    echo '{"ok": false, "error": {"message": "Config path is valid but unset"}}' >&2; exit 1 ;;
  "memory index")
    [ "$(cat "$d/index" 2>/dev/null)" = fail ] && { echo "Error: HTTP 402" >&2; exit 1; }; exit 0 ;;
  "gateway restart")
    [ "$(cat "$d/restart" 2>/dev/null)" = fail ] && { echo "Error: busy" >&2; exit 1; }; exit 0 ;;
esac
exit 0
"""


class Box:
    """A run user's HOME, /etc/teaport, the fake CLI, and (view) the installer's key file."""

    def __init__(self, key=None, url=OPENROUTER, view=True, brain_env=""):
        self.home = tempdir("agent-key-home-")
        os.environ["HOME"] = self.home
        os.environ.pop("LLM_API_KEY", None)
        os.environ.pop("LLM_BASE_URL", None)
        config_ui.ETC_DIR = self.etc = tempdir("agent-key-etc-")
        with open(os.path.join(self.etc, "brain.env"), "w") as f:
            f.write((f"LLM_BASE_URL={url}\n" if url else "") + brain_env)
        self.dir = tempdir("agent-key-cli-")
        os.environ["FAKE_OPENCLAW_DIR"] = self.dir
        cli = os.path.join(self.dir, "openclaw")
        with open(cli, "w") as f:
            f.write(FAKE_CLI)
        os.chmod(cli, stat.S_IRWXU)
        openclaw_client.OPENCLAW_BIN = cli
        agent_backend.HAS_AGENT = True
        agent_key.RESTARTER = agent_key.Restarter()
        if key is not None:
            ai_account.store_key(key)
        if view:
            agent_key.write_view(None, False, create=True)   # the installer's, a placeholder

    def answer(self, name, text):
        with open(os.path.join(self.dir, name), "w") as f:
            f.write(text)

    @property
    def argv(self):
        try:
            return open(os.path.join(self.dir, "argv")).read().splitlines()
        except FileNotFoundError:
            return []

    def clear(self):
        try:
            os.remove(os.path.join(self.dir, "argv"))
        except FileNotFoundError:
            pass


def _view():
    try:
        return open(agent_key.view_path()).read()
    except FileNotFoundError:
        return None


def _run(coro):
    async def go():
        try:
            return await coro
        finally:
            await agent_key.settle()
    return asyncio.run(go())


def _save(key):
    return _run(ai_account.save_key(key))


def _status():
    return agent_key.status(*agent_key.target())


def test_a_save_writes_the_brains_key_then_the_view_and_reloads():
    box = Box(key=fake_key())
    new = fake_key()
    _save(new)
    assert open(ai_account.key_path()).read() == new + "\n"
    assert _view() == new + "\n"
    assert box.argv == ["secrets reload"], box.argv          # the key in no argument
    assert stat.S_IMODE(os.stat(agent_key.view_path()).st_mode) == 0o600
    assert _status()["state"] == agent_key.SHARED, _status()
    # The same key again: the file is in step, nothing to reload.
    box.clear()
    _run(agent_key.follow())
    assert box.argv == [], box.argv


def test_no_view_file_nothing_is_written_or_run():
    # A gateway on another host, a NemoClaw sandbox, a voice-only install: no file.
    box = Box(key=fake_key(), view=False)
    _save(fake_key())
    assert _view() is None and box.argv == [], box.argv
    assert _status()["state"] == agent_key.ABSENT, _status()
    agent_backend.HAS_AGENT = False
    assert _status()["state"] == agent_key.OFF
    agent_backend.HAS_AGENT = True


def test_the_view_holds_a_placeholder_off_openrouter_or_with_no_key():
    Box(url="https://api.example.com/v1", key=fake_key())
    _run(agent_key.follow())
    assert _view().strip() == agent_key.PLACEHOLDER and _status()["state"] == agent_key.OTHER
    Box(key=None)
    _run(agent_key.follow())
    assert _view().strip() == agent_key.PLACEHOLDER and _status()["state"] == agent_key.NONE
    # brain.env's endpoint, as the config page saves it, not this process's.
    box = Box(key=fake_key())
    os.environ["LLM_BASE_URL"] = "https://api.example.com/v1"
    try:
        _run(agent_key.follow())
        assert _view().strip() not in ("", agent_key.PLACEHOLDER), box.argv
    finally:
        os.environ.pop("LLM_BASE_URL", None)


def test_brain_envs_copy_of_the_key_is_the_one_followed():
    other = fake_key()
    Box(key=fake_key(), brain_env=f"LLM_API_KEY={other}\n")
    _run(agent_key.follow())
    assert _view() == other + "\n"


def test_the_view_is_a_private_file_of_its_own():
    Box(key=fake_key())
    path = agent_key.view_path()
    target = os.path.join(tempdir(), "elsewhere")
    with open(target, "w") as f:
        f.write("x\n")
    os.remove(path)
    os.symlink(target, path)
    _run(agent_key.follow())
    assert not os.path.islink(path) and stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert open(target).read() == "x\n"
    os.chmod(path, 0o644)                       # a mode OpenClaw refuses: written again
    assert agent_key.write_view(*agent_key.target())
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


def test_a_failed_reload_is_tried_again_then_owes_a_restart():
    box = Box(key=fake_key())
    box.answer("reload", "fail")
    _save(fake_key())
    assert agent_key.load()["reload"] == agent_key.RELOAD_RETRIES - 1
    assert _status()["state"] == agent_key.RELOAD
    # Not retried while someone is talking (retry False); a changed file is reloaded anyway.
    box.clear()
    _run(agent_key.follow(retry=False))
    assert box.argv == []
    for _ in range(agent_key.RELOAD_RETRIES - 1):
        _run(agent_key.follow())
    state = agent_key.load()
    assert not state.get("reload") and state.get("restart"), state
    assert _status()["state"] == agent_key.RESTART
    # A reload that goes through clears what is owed.
    box.answer("reload", "ok")
    _save(fake_key())
    assert not agent_key.load().get("reload")


def test_no_gateway_owes_nothing():
    # A stopped gateway reads the file when it starts: nothing owed, at once (status and
    # doctor do not say "reload" for minutes).
    box = Box(key=fake_key())
    box.answer("reload", "nogw")
    _save(fake_key())
    state = agent_key.load()
    assert not state.get("reload") and not state.get("restart"), state
    assert _status()["state"] == agent_key.SHARED, _status()


def _idle_restarter():
    """A Restarter that has been quiet long enough, its look taken."""
    now = [1000.0]
    r = agent_key.Restarter(clock=lambda: now[0])
    r._was_live, r._look = False, False
    now[0] += agent_key.IDLE_SECS + 1

    def one():
        return _run(r._pass(lambda: False))
    return r, now, one


def test_the_index_owed_on_the_placeholder_is_built_once_a_key_arrives():
    # The installer set memory search up before the box had a key (a factory box): it owes
    # the index build (OpenClaw pauses vector search until one), which needs a real key.
    box = Box(key=None)
    assert agent_key.main(["owe-index"]) == 0 and agent_key.load()["index"] == agent_key.INDEX_TRIES
    box.answer(MEMORY, json.dumps({"source": "file", "provider": agent_key.ALIAS, "id": "x"}))
    r, now, one = _idle_restarter()
    one()
    assert not [a for a in box.argv if a.startswith("memory index")], box.argv   # the placeholder
    ai_account.store_key(fake_key())   # `teaport key set --starter`, in another process
    one()
    assert box.argv[-1] == "memory index --force", box.argv
    assert not agent_key.load().get("index")
    box.clear()
    one()
    assert not [a for a in box.argv if a.startswith("memory")], box.argv          # once


def test_an_owed_index_that_fails_is_tried_a_few_times_then_left():
    box = Box(key=fake_key())
    agent_key.main(["owe-index"])
    box.answer(MEMORY, json.dumps({"source": "file", "provider": agent_key.ALIAS, "id": "x"}))
    box.answer("index", "fail")
    r, now, one = _idle_restarter()
    for _ in range(agent_key.INDEX_TRIES):
        one()
        now[0] += agent_key.RETRY_SECS + 1
    assert [a for a in box.argv if a.startswith("memory index")] == ["memory index --force"] * agent_key.INDEX_TRIES
    assert not agent_key.load().get("index")
    # Memory search changed hands since (the owner's provider): nothing built.
    box = Box(key=fake_key())
    agent_key.main(["owe-index"])
    r, now, one = _idle_restarter()
    one()
    assert not [a for a in box.argv if a.startswith("memory index")] and not agent_key.load().get("index")


def test_the_restarter_follows_retries_and_restarts_only_while_idle():
    box = Box(key=fake_key())
    agent_key.update(restart=True)
    now = [1000.0]
    r = agent_key.Restarter(clock=lambda: now[0])
    r._was_live = False
    live = [True]

    async def one():
        return await r._pass(lambda: live[0])

    _run(one())
    assert "gateway restart --safe" not in box.argv          # someone is talking
    live[0] = False
    _run(one())                                              # idle again: counted from now
    assert box.argv == [], box.argv
    now[0] += agent_key.IDLE_SECS + 1
    _run(one())                                              # in step, and the look first
    assert box.argv[-1] == "config get models.providers.openrouter.apiKey --json", box.argv
    assert agent_key.load()["model"] == "unset"
    _run(one())
    assert box.argv[-1] == "gateway restart --safe", box.argv
    assert not agent_key.load().get("restart")
    # A key changed by another process (the setup unit) is followed on the next pass.
    new = fake_key()
    ai_account.store_key(new)
    _run(one())
    assert _view() == new + "\n" and "secrets reload" in box.argv


def test_status_says_when_openclaw_answers_on_a_key_of_its_own():
    box = Box(key=fake_key())
    _run(agent_key.follow())
    assert "not checked yet" in _status()["reason"]
    box.answer(MODEL, json.dumps({"source": "file", "provider": agent_key.ALIAS, "id": "__OPENCLAW_REDACTED__"}))
    assert _run(agent_key.look()) == "ours" and _status()["state"] == agent_key.SHARED
    box.answer(MODEL, '"__OPENCLAW_REDACTED__"\n')          # the owner's paste
    assert _run(agent_key.look()) == "theirs"
    s = _status()
    assert s["state"] == agent_key.OWN and "web and memory search use the device key" in s["reason"], s


def test_the_installers_writer_prints_what_it_holds_never_the_key():
    Box(key=fake_key(), view=False)
    key = open(ai_account.key_path()).read().strip()
    brain = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    p = subprocess.run([sys.executable, "-m", "teaport_brain.agent_key", "write", "--etc",
                        config_ui.ETC_DIR, "--create"], capture_output=True, text=True,
                       env={"HOME": os.environ["HOME"], "PATH": "/usr/bin:/bin", "PYTHONPATH": brain})
    assert p.returncode == 0 and p.stdout.splitlines() == [agent_key.KEY, agent_key.view_path()], p.stderr
    assert key not in p.stdout + p.stderr and _view() == key + "\n"


def test_no_key_reaches_the_journal():
    box = Box(key=fake_key())
    box.answer("reload", "fail")
    lines = []
    sink = logger.add(lambda m: lines.append(str(m)), level="DEBUG")
    new = fake_key()
    try:
        _save(new)
    finally:
        logger.remove(sink)
    assert lines and new not in "\n".join(lines)


def test_health_status_and_doctor_say_where_it_stands():
    Box(key=fake_key())
    from teaport_brain import gateway_server
    shown = gateway_server.health_body()["agent_key"]
    label = "OpenClaw key"
    cases = (
        (shown, "OpenClaw uses the device key", "✓"),
        ({"state": "own", "reason": "OpenClaw answers with a key of its own; its web and memory "
                                    "search use the device key"}, "a key of its own", "✓"),
        ({"state": "reload", "reason": "OpenClaw has not read the new key yet"}, "not read the new key", "!"),
        ({"state": "restart", "reason": "OpenClaw restarts to use the key", "last_error": "Error: busy"},
         "restarts to use the key (last try: Error: busy)", "!"),
        ({"state": "absent", "reason": "this box's OpenClaw does not read Teaport's key file"},
         "not on the device key: this box's OpenClaw", None),
    )
    for health, words, mark in cases:
        status = [ln for ln in _cli("cmd_status", {"ok": True, "agent_key": health}).splitlines()
                  if label in ln]
        assert len(status) == 1 and words in status[0], (health, status)
        doctor = [ln for ln in _cli("cmd_doctor", {"ok": True, "agent_key": health}).splitlines()
                  if "OpenClaw key:" in ln]
        if mark is None:
            assert doctor == [], doctor
        else:
            assert len(doctor) == 1 and doctor[0].lstrip().startswith(mark), doctor
    assert label not in _cli("cmd_status", {"ok": True})  # a brain that does not say


if __name__ == "__main__":
    appliance.run_tests([fn for name, fn in list(globals().items()) if name.startswith("test_")])
