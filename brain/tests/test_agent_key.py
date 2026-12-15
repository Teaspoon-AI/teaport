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
import contextlib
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
MEMORY = "cfg.memory.search"
EMBED = "test/embed"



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
    case "$(cat "$d/index" 2>/dev/null)" in
      fail) echo "Error: HTTP 402" >&2; exit 1 ;;
      slow) echo $$ > "$d/index.pid"; sleep 30 ;;
    esac; exit 0 ;;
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


def _memory(box, **change):
    """memory.search as the installer sets it up (memory_setup "current"), as `config get`
    prints it, with `change` over it."""
    search = {"provider": "openai-compatible", "model": EMBED,
              "remote": {"baseUrl": agent_key.MEMORY_BASE_URL,
                         "apiKey": {"source": "file", "provider": agent_key.ALIAS,
                                    "id": "__OPENCLAW_REDACTED__"}}}
    search.update(change)
    box.answer(MEMORY, json.dumps(search))


def _owe():
    assert agent_key.main(["owe-index", "--model", EMBED]) == 0


def _builds(box):
    return [a for a in box.argv if a.startswith("memory index")]


def _passes(r, n, live=lambda: False, between=None, settle=0.3, abetween=None):
    """`n` Restarter passes in one event loop (a build is a task of the loop that started
    it), `between(i)` (or the coroutine `abetween(i)`) after each, the loop's own wait
    `settle` seconds."""
    async def go():
        for i in range(n):
            await r._pass(live)
            if between:
                between(i)
            if abetween:
                await abetween(i)
            await asyncio.sleep(settle)
        if r._build is not None and not r._build.done():   # what run()'s end does
            r._build.cancel()
            await asyncio.gather(r._build, return_exceptions=True)
    _run(go())


def test_the_index_owed_on_the_placeholder_is_built_once_a_key_arrives():
    # The installer set memory search up before the box had a key (a factory box): it owes
    # the index build (OpenClaw pauses vector search until one), which needs a real key.
    box = Box(key=None)
    _owe()
    _memory(box)
    assert _status().get("memory_index") is None    # no key: "no AI key is set" says it
    r, now, one = _idle_restarter()
    _passes(r, 2)
    assert _builds(box) == [], box.argv              # the placeholder: nothing built on it
    ai_account.store_key(fake_key())   # `teaport key set --starter`, in another process
    assert agent_key.WAITING_INDEX in _status()["memory_index"]
    _passes(r, 4)
    assert _builds(box) == ["memory index --force"], box.argv
    assert not agent_key.load().get("index") and "memory_index" not in _status()
    box.clear()
    _passes(r, 2)
    assert _builds(box) == [], box.argv              # once


def test_no_build_while_a_reload_or_restart_is_owed():
    # `openclaw memory index` resolves the key through the running gateway: one that has not
    # read the key yet would build on the placeholder (item 1 of the #552 review).
    box = Box(key=None)
    _owe()
    _memory(box)
    box.answer("reload", "fail")
    r, now, one = _idle_restarter()
    ai_account.store_key(fake_key())
    _passes(r, 3)
    assert agent_key.load().get("reload") and _builds(box) == [], box.argv
    agent_key.update(reload=None, restart=True)
    r._retry_at = now[0] + 10_000                    # the restart waits: no build meanwhile
    _passes(r, 3)
    assert _builds(box) == [], box.argv
    r._retry_at = 0.0
    box.answer("reload", "ok")
    _passes(r, 4)
    assert box.argv.count("gateway restart --safe") == 1 and _builds(box) == ["memory index --force"], box.argv


def test_a_failed_build_is_retried_for_good_with_backoff_and_said():
    box = Box(key=fake_key())
    _owe()
    _memory(box)
    box.answer("index", "fail")
    r, now, one = _idle_restarter()
    waits = []
    for _ in range(5):
        start = now[0]
        _passes(r, 2)
        waits.append(r._index_at - start)
        now[0] = r._index_at + 1
    assert len(_builds(box)) == 5, box.argv
    assert [round(w, -1) for w in waits] == [600, 1800, 3600, 3600, 3600], waits
    debt = agent_key.load()["index"]
    assert debt["fails"] == 5 and debt["error"] == "the AI account is out of credit", debt
    shown = _status()["memory_index"]
    # In the owner's words: OpenClaw's own error text stays in the journal.
    assert shown == ("memory search is waiting to build its index (the last try failed: the AI "
                     "account is out of credit; it tries again later)"), shown
    line = [ln for ln in _cli("cmd_doctor", {"ok": True, "agent_key": _status()}).splitlines()
            if "OpenClaw key:" in ln]
    assert len(line) == 1 and line[0].lstrip().startswith("!") and "waiting to build its index" in line[0], line
    # It works again (credit added): built, and the debt goes.
    box.answer("index", "ok")
    _passes(r, 2)
    assert not agent_key.load().get("index")


def test_only_unset_or_another_setting_drops_the_debt():
    # A check that fails for another reason (a slow CLI, a broken config read) is not
    # known: the debt stays (item 3).
    box = Box(key=fake_key())
    _owe()
    real = agent_key._cli

    async def flaky(args, t):
        if args[:3] == ["config", "get", "memory.search"]:
            return agent_key.Ran(None, detail="the openclaw command took too long")
        return await real(args, t)
    agent_key._cli = flaky
    try:
        r, now, one = _idle_restarter()
        _passes(r, 2)
    finally:
        agent_key._cli = real
    assert agent_key.load().get("index") and _builds(box) == [], box.argv
    # Unset (no provider any more): dropped, nothing built.
    now[0] = r._index_at + 1
    _passes(r, 2)
    assert not agent_key.load().get("index") and _builds(box) == []


def test_the_owners_own_memory_setting_gets_no_build():
    # The same full shape as the installer's check (item 5): another provider (local,
    # ollama), another model, another address, or a key that is not the device's.
    for change in ({"provider": "local"}, {"provider": "ollama"}, {"model": "other/embed"},
                   {"remote": {"baseUrl": "https://embed.example.com/v1",
                               "apiKey": {"source": "file", "provider": agent_key.ALIAS}}},
                   {"remote": {"baseUrl": agent_key.MEMORY_BASE_URL, "apiKey": "__OPENCLAW_REDACTED__"}}):
        box = Box(key=fake_key())
        _owe()
        _memory(box, **change)
        r, now, one = _idle_restarter()
        _passes(r, 2)
        assert _builds(box) == [] and not agent_key.load().get("index"), (change, box.argv)
    # The installer asks the same function (memory-setup), so the two never differ.
    brain = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for text, want in (("", "none"), ('{"provider": "ollama"}', "theirs ollama"),
                       ('[plugins] loaded\n{\n  "provider": "ollama"\n}\n', "theirs ollama"),
                       ('{"ok": false, "error": {"message": "Config path is valid but unset"}}', "none")):
        p = subprocess.run([sys.executable, "-m", "teaport_brain.agent_key", "memory-setup", "--model", EMBED],
                           input=text, capture_output=True, text=True,
                           env={"HOME": os.environ["HOME"], "PATH": "/usr/bin:/bin", "PYTHONPATH": brain})
        assert p.returncode == 0 and p.stdout.strip() == want, (text, p.stdout, p.stderr)


def test_a_conversation_stops_a_build_and_none_starts_during_one():
    # item 4: live() is asked again after the follow (it can take seconds), and a build
    # under way is cancelled when a conversation starts; that is no try.
    box = Box(key=fake_key())
    _owe()
    _memory(box)
    live = [False]
    real = agent_key._cli

    async def rings_during_reload(args, t):
        if args[:2] == ["secrets", "reload"]:
            live[0] = True            # a call rings while the follow reloads
        return await real(args, t)
    agent_key._cli = rings_during_reload
    try:
        r, now, one = _idle_restarter()
        agent_key.write_view(None, True)   # the file out of step: the pass follows first
        _passes(r, 1, live=lambda: live[0])
    finally:
        agent_key._cli = real
    assert "secrets reload" in box.argv and _builds(box) == [], box.argv
    # A build under way, then a conversation: stopped, not counted, built again later.
    live[0] = False
    box.answer("index", "slow")
    r, now, one = _idle_restarter()
    _passes(r, 3, live=lambda: live[0], between=lambda i: live.__setitem__(0, i >= 1))
    assert _builds(box) == ["memory index --force"] and r._build is None, box.argv
    debt = agent_key.load()["index"]
    assert debt["fails"] == 0 and not debt.get("error"), debt
    box.answer("index", "ok")
    live[0] = False
    _passes(r, 4, live=lambda: live[0],
            between=lambda i: now.__setitem__(0, now[0] + agent_key.IDLE_SECS + 1))
    assert len(_builds(box)) == 2 and not agent_key.load().get("index"), box.argv


def _gone(pid, secs=10.0):
    import time
    end = time.monotonic() + secs
    while time.monotonic() < end:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.1)
    return False


def test_a_key_saved_while_a_build_runs_is_followed_and_the_build_goes_on():
    box = Box(key=fake_key())
    _owe()
    _memory(box)
    box.answer("index", "slow")
    r, now, one = _idle_restarter()
    new = fake_key()

    async def save(i):
        if i == 0:
            await ai_account.save_key(new)   # the page saves; the save follows the key itself
    _passes(r, 3, abetween=save)
    assert _view() == new + "\n" and "secrets reload" in box.argv, box.argv
    assert _builds(box) == ["memory index --force"], box.argv   # the one build, not restarted
    # (the helper cancels the slow build at its end, as run()'s end does: still owed)
    assert agent_key.load()["index"]["fails"] == 0


def test_a_brain_stopping_during_a_build_stops_at_once_and_ends_the_cli():
    # The Restarter's own cancellation (the brain stopping) passes through a build it
    # cancels, and the CLI's process goes with it (the real _run_openclaw, a fake CLI that
    # sleeps): #552 review 3, item 2.
    box = Box(key=fake_key())
    _owe()
    _memory(box)
    box.answer("index", "slow")
    saved = (agent_key.IDLE_SECS, agent_key.POLL_SECS, agent_key.BUILD_POLL_SECS)
    agent_key.IDLE_SECS, agent_key.POLL_SECS, agent_key.BUILD_POLL_SECS = 0.2, 0.2, 0.1
    pidfile = os.path.join(box.dir, "index.pid")

    async def go():
        r = agent_key.Restarter()
        r._look = False
        task = asyncio.get_running_loop().create_task(r.run(lambda: False))
        for _ in range(200):
            if os.path.exists(pidfile) and os.path.getsize(pidfile):
                break
            await asyncio.sleep(0.05)
        assert r._build is not None and not r._build.done(), box.argv
        task.cancel()
        done, _ = await asyncio.wait({task}, timeout=10)
        assert done and task.cancelled(), "the Restarter did not stop"
    try:
        _run(go())
    finally:
        agent_key.IDLE_SECS, agent_key.POLL_SECS, agent_key.BUILD_POLL_SECS = saved
    assert _gone(int(open(pidfile).read())), "the build's CLI kept running"
    assert agent_key.load()["index"]["fails"] == 0   # a stop is no try


def test_a_conversation_cancelling_a_build_through_the_real_cli_ends_its_process():
    box = Box(key=fake_key())
    _owe()
    _memory(box)
    box.answer("index", "slow")
    pidfile = os.path.join(box.dir, "index.pid")
    live = [False]
    r, now, one = _idle_restarter()

    async def wait_started(i):
        for _ in range(200):
            if os.path.exists(pidfile) and os.path.getsize(pidfile):
                break
            await asyncio.sleep(0.05)
        live[0] = True
    _passes(r, 2, live=lambda: live[0], abetween=wait_started)
    assert r._build is None and _gone(int(open(pidfile).read())), box.argv


def test_a_build_whose_state_write_fails_backs_off_all_the_same():
    # #552 review 4, item 1 (hot_loop.py): a build that went through, then a full disk when
    # its debt is cleared, did not set the next try, and the passes rebuilt back to back.
    box = Box(key=None)
    _owe()
    _memory(box)
    ai_account.store_key(fake_key())
    r, now, one = _idle_restarter()
    real = agent_key.update

    def full_disk(**v):
        if "index" in v and v["index"] is None:
            raise OSError(28, "No space left on device")
        return real(**v)
    agent_key.update = full_disk
    try:
        _passes(r, 8)
    finally:
        agent_key.update = real
    assert len(_builds(box)) == 1, box.argv
    assert r._index_at >= now[0] + agent_key.INDEX_BACKOFF_SECS[0] - 1


def test_a_look_that_cannot_tell_is_taken_again_later():
    # #552 review 4, item 4: a first look that failed left "not checked yet" until a save.
    box = Box(key=fake_key())
    _run(agent_key.follow())
    real = agent_key._cli
    calls = []

    async def slow_once(args, t):
        if args[:3] == ["config", "get", "models.providers.openrouter.apiKey"]:
            calls.append(args)
            if len(calls) == 1:
                return agent_key.Ran(None, detail="the openclaw command took too long")
        return await real(args, t)
    agent_key._cli = slow_once
    try:
        now = [1000.0]
        r = agent_key.Restarter(clock=lambda: now[0])
        r._was_live = False
        now[0] += agent_key.IDLE_SECS + 1
        _passes(r, 2)
        assert len(calls) == 1 and r._look and "not checked yet" in _status()["reason"], calls
        now[0] += agent_key.LOOK_RETRY_SECS + 1
        _passes(r, 1)
    finally:
        agent_key._cli = real
    assert len(calls) == 2 and not r._look and agent_key.load()["model"] == "unset", calls
    assert _status()["state"] == agent_key.OWN


def test_a_look_that_raises_waits_like_one_that_cannot_tell():
    # #552 review 5: a look whose state write fails (a full disk) retried every pass error
    box = Box(key=fake_key())
    _run(agent_key.follow())
    real, tries = agent_key.look, []

    async def broken():
        tries.append(1)
        raise OSError("disk is full")
    agent_key.look = broken
    try:
        now = [1000.0]
        r = agent_key.Restarter(clock=lambda: now[0])
        r._was_live = False
        now[0] += agent_key.IDLE_SECS + 1
        for _ in range(3):
            with contextlib.suppress(OSError):
                _run(r._pass(lambda: False))
            now[0] += agent_key.ERROR_BACKOFF_SECS + 1
        assert len(tries) == 1, tries          # no new try before LOOK_RETRY_SECS
        assert r._look_at >= 1000.0 + agent_key.IDLE_SECS + agent_key.LOOK_RETRY_SECS
    finally:
        agent_key.look = real
    del box


def test_status_words_are_the_owners():
    from teaport_brain import agent_backend as ab
    Box(key=fake_key(), view=False)
    assert _status()["reason"].startswith("OpenClaw keeps its own keys here")
    ab.HAS_AGENT = False
    try:
        assert _status()["reason"] == "this device has no OpenClaw agent"
    finally:
        ab.HAS_AGENT = True
    for text in (_status()["reason"],):
        assert "TEAPORT_" not in text and "NemoClaw" not in text and "brain" not in text, text
    ran = agent_key.Ran(1, err=b"Error: HTTP 401 Unauthorized for sk-or-v1-x")
    assert agent_key.plain_failure(ran) == "the AI service refused the key"
    assert agent_key.plain_failure(agent_key.Ran(1, err=b"fetch failed: ECONNREFUSED")) == \
        "the AI service could not be reached"
    assert agent_key.plain_failure(agent_key.Ran(1, err=b"something odd")) == "the agent reported an error"
    pf = lambda err: agent_key.plain_failure(agent_key.Ran(1, err=err))  # noqa: E731
    refused, credit = "the AI service refused the key", "the AI account is out of credit"
    unreachable, busy = "the AI service could not be reached", "the AI service is busy"
    other = "the agent reported an error"
    # a status is one only where it is said to be: after HTTP, status, code or error
    for err in (b"HTTP 401", b"status 403", b"Error: 403", b'{"error":{"code":401}}', b"status=401",
                b"status-403", b"error_401", b"error_code: 401", b'"statusCode": 403', b"403: Forbidden", b"Error: 401 Unauthorized"):
        assert pf(err) == refused, err
    for err in (b"HTTP/1.1 503", b"status:503", b"error 503.", b"Service Unavailable"):
        assert pf(err) == unreachable, err
    # OpenRouter's spent key is a 403 with its limit: credit, not a refused key
    for err in (b"Error: 403 Key limit exceeded (total limit)", b"HTTP 402 Payment Required",
                b"insufficient credits"):
        assert pf(err) == credit, err
    # a rate limit is not an empty account, even OpenRouter's free-model one that names credits
    for err in (b"429 Rate limit exceeded: free-models-per-day. Add 10 credits to unlock 1000 "
                b"free model requests per day", b"HTTP 429 Too Many Requests", b"rate_limit_exceeded", b"rate-limited"):
        assert pf(err) == busy, err
    assert pf(b"request timed out after 30000ms") == unreachable
    # numbers that are no status: line numbers, ports, pids, counts, versions, times
    for err in (b"SQLITE_FULL: disk is full\n    at memory-4a1.js:1401:17", b"127.0.0.1:4030",
                b'File "x.py", line 401, in f', b"at f (/opt/x.js:401)", b"connect localhost:403",
                b"took 402 ms", b"5,503 tokens", b"pid 403", b"/api/503", b"v1.403 build",
                b"context length limit exceeded", b"sk-or-v1-403abc"):
        assert pf(err) == other, err


def test_a_debt_of_a_shape_this_code_never_wrote_is_cleared():
    box = Box(key=fake_key())
    agent_key.update(index=3)
    r, now, one = _idle_restarter()
    _passes(r, 1)
    assert agent_key.load().get("index") is None and _builds(box) == [], box.argv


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
        ({"state": "absent", "reason": "OpenClaw keeps its own keys here"},
         "not using the device key: OpenClaw keeps its own keys here", None),
        ({"state": "none", "reason": "x"}, "no AI key is set on this device yet", None),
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
