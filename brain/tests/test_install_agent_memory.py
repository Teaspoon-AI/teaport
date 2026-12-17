#!/usr/bin/env python3
# test_install_agent_memory.py — the embedding model install.sh gives a host OpenClaw's
# memory_search (openclaw_memory_embeddings): bge-m3 on OpenRouter, only where the owner chose
# no provider, its key the device key file's reference (openclaw_key_refs); and the rest of
# agent_openclaw's order. The functions are taken out of install.sh as they are and run by
# bash against a stub `openclaw`. No key is involved.
#
# Run: python test_install_agent_memory.py   (or via pytest test_suite.py)
#
import json
import os
import pathlib
import subprocess
import sys

import appliance
from tempdirs import tempdir

INSTALL = pathlib.Path(__file__).resolve().parents[2] / "install.sh"
BRAIN = pathlib.Path(__file__).resolve().parents[1]
OR_URL = "https://openrouter.ai/api/v1"


def _fn(name: str) -> str:
    lines = INSTALL.read_text().splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith(f"{name}() {{"))
    end = next(i for i in range(start, len(lines)) if lines[i] == "}")
    return "\n".join(lines[start:end + 1]) + "\n"


def _helpers() -> str:
    return "".join(ln + "\n" for ln in INSTALL.read_text().splitlines()
                   if ln.startswith(("log() ", "warn() ", "MEMORY_EMBED_", "OPENROUTER_KEY_")))


REF = {"source": "file", "provider": "teaport-openrouter-key", "id": "value"}
SHOWN_REF = dict(REF, id="__OPENCLAW_REDACTED__")   # as `config get --json` prints it
OURS = {"provider": "openai-compatible", "model": "baai/bge-m3",
        "remote": {"baseUrl": OR_URL, "apiKey": REF}}


def _phase(current=None, fail=(), holds="key", env_extra=None, owe_fails=False, banner=""):
    """openclaw_memory_embeddings against a stub openclaw: (rc, log, calls, patches, tmp).
    current: memory.search as `config get --json` prints it (None: unset); holds:
    OPENROUTER_KEY_HOLDS (openclaw_key_refs)."""
    t = pathlib.Path(tempdir())
    calls, patches = t / "calls", t / "patches"
    oc = t / "openclaw"
    fails = " ".join(f'"{f}"' for f in fail)
    shown = (banner + json.dumps(current, indent=2)) if current is not None else ""
    (t / "shown").write_text(shown)
    oc.write_text("#!/bin/bash\n"
                  f'echo "$*" >> "{calls}"\n'
                  f'[ -t 0 ] && echo "stdin is a terminal" >> "{calls}"\n'
                  f'for f in {fails}; do [ "$1 $2" = "$f" ] && {{ echo "Reason: the embeddings provider said 402" >&2; exit 1; }}; done\n'
                  f'if [ "$*" = "config get memory.search --json" ]; then [ -s "{t}/shown" ] && {{ cat "{t}/shown"; exit 0; }}; exit 1; fi\n'
                  f'if [ "$1 $2" = "config patch" ]; then cat "$4" >> "{patches}"; echo >> "{patches}"; fi\n'
                  "exit 0\n")
    oc.chmod(0o755)
    py = t / "brain-python"   # the brain's python: its memory check is the real one; owe-index recorded
    py.write_text(f'#!/bin/bash\n'
                  f'if [ "$4" = memory-setup ]; then shift; PYTHONPATH="{BRAIN}" exec "{sys.executable}" "$@"; fi\n'
                  f'echo "brain $*" >> "{calls}"\nexit {1 if owe_fails else 0}\n')
    py.chmod(0o755)
    script = ("set -euo pipefail\nDRY_RUN=0\n" + _helpers()
              + _fn("memory_search_setup") + _fn("openclaw_quiet") + _fn("openclaw_said")
              + _fn("openclaw_memory_embeddings")
              + f'OPENCLAW="{oc}" OPENROUTER_KEY_HOLDS="{holds}" BRAIN_PY="{py}" RUN_HOME="{t}"\n'
              + "openclaw_memory_embeddings\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("TEAPORT_")}
    env.update(env_extra or {})
    p = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env={**env, "TMPDIR": str(t)})
    read = lambda f: f.read_text().splitlines() if f.exists() else []
    return p.returncode, p.stdout + p.stderr, read(calls), [json.loads(x) for x in read(patches) if x], t


def test_an_unset_provider_gets_bge_m3_on_the_device_key_and_the_index_is_rebuilt():
    rc, log, calls, patches, t = _phase()
    assert rc == 0, log
    # The key is the device key file's reference (openclaw_key_refs), never a key.
    assert patches == [{"memory": {"search": OURS}}], patches
    assert calls[-1] == "memory index --force", calls
    assert not [f for f in t.iterdir() if f.name.startswith("tmp")], "the patch file was left behind"


def test_the_installers_own_setting_stays_and_follows_the_model():
    shown = dict(OURS, remote=dict(OURS["remote"], apiKey=SHOWN_REF))
    rc, log, calls, patches, _ = _phase(current=shown)
    assert rc == 0 and patches == [] and "memory index --force" not in calls, (log, calls)
    assert "on the device key" in log, log
    # Another model asked for (TEAPORT_MEMORY_EMBED_MODEL): ours, so rewritten and reindexed.
    rc, log, calls, patches, _ = _phase(current=shown, env_extra={"TEAPORT_MEMORY_EMBED_MODEL": "other/embed"})
    assert patches == [{"memory": {"search": dict(OURS, model="other/embed")}}], patches
    assert calls[-1] == "memory index --force" and "other/embed" in log, (log, calls)


def test_the_owners_setting_is_never_touched():
    owners = [{"provider": "none"}, {"provider": "openai", "model": "text-embedding-3-small"},
              {"provider": "local"}, {"provider": "ollama", "model": "nomic-embed-text"},
              {"provider": "openrouter", "model": "baai/bge-m3"},
              {"provider": "openai-compatible", "model": "baai/bge-m3",
               "remote": {"baseUrl": OR_URL, "apiKey": "__OPENCLAW_REDACTED__"}},
              {"provider": "openai-compatible", "model": "baai/bge-m3",
               "remote": {"baseUrl": OR_URL, "apiKey": dict(SHOWN_REF, provider="owners-file")}}]
    for cur in owners:
        rc, log, calls, patches, _ = _phase(current=cur)
        assert rc == 0 and patches == [] and "memory index --force" not in calls, (cur, calls)
        assert f"keeps its provider ({cur['provider']})" in log, log


def test_a_banner_before_the_json_still_reads_the_owners_setting():
    # OpenClaw's CLI can print plugin or proxy lines before its JSON: the brain's parser
    # (cli_json) skips them, so the owner's provider is never taken for none.
    banner = "[plugins] loaded 3 plugins\n[proxy] using http://192.0.2.1:3128\n"
    for cur in ({"provider": "ollama", "model": "nomic-embed-text"}, {"provider": "local"}):
        rc, log, calls, patches, _ = _phase(current=cur, banner=banner)
        assert rc == 0 and patches == [] and f"keeps its provider ({cur['provider']})" in log, (cur, log)
    rc, log, calls, patches, _ = _phase(current=dict(OURS, remote=dict(OURS["remote"], apiKey=SHOWN_REF)),
                                        banner=banner)
    assert patches == [] and "on the device key" in log, log


def test_no_key_yet_sets_it_up_and_owes_the_index_to_the_brain():
    # A factory box gets its key later (`teaport key set --starter`): memory search is set
    # up on the placeholder, and its index is not built on it (it would fail); the brain
    # builds it once the device has a key (agent_key owe-index).
    rc, log, calls, patches, _ = _phase(holds="none")
    assert rc == 0 and patches == [{"memory": {"search": OURS}}], (log, patches)
    assert "memory index --force" not in calls, calls
    assert calls[-1] == "brain -I -m teaport_brain.agent_key owe-index --model baai/bge-m3 --base-url https://openrouter.ai/api/v1", calls
    assert "the brain builds its index then" in log, log
    rc, log, calls, patches, _ = _phase(holds="none", owe_fails=True)
    assert rc == 0 and "warn:" in log and "openclaw memory index --force" in log, log


def test_off_openrouter_or_without_the_key_file_no_embeddings():
    for holds, why in (("other", "not OpenRouter"), ("", "does not read the device key file")):
        rc, log, calls, patches, _ = _phase(holds=holds)
        assert rc == 0 and patches == [] and "keyword-only" in log and why in log, (holds, log)
        assert not [c for c in calls if c.startswith("brain ")], calls


def test_a_failure_never_fails_the_install():
    rc, log, calls, patches, _ = _phase(fail=("config patch",))
    assert rc == 0 and "memory index --force" not in calls and "warn:" in log, log
    # An index that cannot be built (a dead key, no credit) takes the provider back out: a
    # remote provider fails closed, so leaving it would break memory_search altogether.
    rc, log, calls, patches, _ = _phase(fail=("memory index",))
    assert rc == 0 and "stays keyword-only" in log, log
    assert patches[-1] == {"memory": {"search": {"provider": None, "model": None, "remote": None}}}, patches


def test_it_runs_with_the_credentials_known():
    main = INSTALL.read_text()
    assert "\n  phase_credentials   # before phase_agent" in main and "\n  phase_agent\n" in main
    assert main.index("\n  phase_credentials   #") < main.index("\n  phase_agent\n")
    assert "phase_agent_memory" not in main


def _agent(state, fail="", start_then_fail=False, extra_env=""):
    """agent_openclaw with every step it calls stubbed: (rc, log, the ordered calls). state:
    the gateway unit's ActiveState at the start (systemctl stop/start change it); fail: an
    openclaw subcommand ("plugins install") that fails; start_then_fail: `gateway start`
    starts the unit and then fails (slow to report ready), else a failing one starts nothing."""
    t = pathlib.Path(tempdir())
    calls = t / "calls"
    bin_ = t / "bin"
    bin_.mkdir()
    st = t / "state"
    st.write_text(state + "\n")
    for name, body in (("systemctl", f'echo "systemctl $*" >> "{calls}"\n'
                                     f'case "$2" in show) cat "{st}";; stop) echo inactive > "{st}";; start) echo active > "{st}";; esac\n'
                                     'exit 0\n'),
                       ("loginctl", "echo Linger=yes\n")):
        (bin_ / name).write_text("#!/bin/bash\n" + body)
        (bin_ / name).chmod(0o755)
    oc = t / "openclaw"
    oc.write_text(f'#!/bin/bash\necho "openclaw $*" >> "{calls}"\n'
                  + (f'[ "$1 $2" = "gateway start" ] && echo active > "{st}"\n' if start_then_fail or not fail else "")
                  # `config get --json` as OpenClaw 2026.10.5 answers it: an unset key exits 1 with
                  # an error object on stdout; a set one prints its value
                  + 'if [ "$1 $2" = "config get" ]; then\n'
                  + '  if [ -n "${OC_MODEL:-}" ]; then printf "%s\\n" "$OC_MODEL"; exit 0; fi\n'
                  + '  printf \'{\\n  "ok": false,\\n  "error": {\\n    "type": "cli_error",\\n    "message": "Config path is valid but unset: agents.defaults.model."\\n  }\\n}\\n\'; exit 1\n'
                  + 'fi\n'
                  + f'[ "$1 $2" = {json.dumps(fail)} ] && exit 7\nexit 0\n')
    oc.chmod(0o755)
    stubs = "".join(f'{fn}() {{ echo "{fn}" >> "{calls}"; }}\n' for fn in (
        "resolve_gateway_token", "write_talk_patch", "add_docs_to_openclaw_wiki",
        "openclaw_key_refs", "openclaw_memory_embeddings", "openclaw_web_search", "user_manager", "openclaw_token_refs",
        "openclaw_token_copies", "openclaw_unit_token"))
    stubs += ('plugin_tgz() { :; }\nplugin_consent_flag() { echo --accept-capabilities; }\n'
              'cap_openclaw_heap() { return 1; }\nas_user() { "$@"; }\ncontains() { case "$2" in *"$1"*) return 0;; esac; return 1; }\n')
    script = ("set -euo pipefail\nDRY_RUN=0\n" + _helpers()
              + "".join(ln + "\n" for ln in INSTALL.read_text().splitlines() if ln.startswith("run()  "))
              + _fn("agent_openclaw") + _fn("llm_is_openrouter") + stubs
              + f'OPENCLAW="{oc}" BRAIN_PORT=7861 GATEWAY_PORT=18789 FRONTDOOR_HOST=x.local '
              + f'PLUGIN_NPM_SPEC=p RUN_USER=u RUN_HOME="{t}" SECRETS="{t}/s" OPENCLAW_HEAP_MIB=1536 '
              + 'AGENT_MODEL=deepseek/deepseek-v4.1-flash TALK_TOKEN_FIELDS= '
              + f"{extra_env}\n"
              + "export OC_MODEL\n"  # what the stub's `config get` prints, when set
              + "agent_openclaw\n")
    p = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                       env={**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "TMPDIR": str(t)})
    return p.returncode, p.stdout + p.stderr, calls.read_text().splitlines()


def test_a_running_gateway_is_stopped_for_the_changes_and_started_once():
    # OpenClaw applies the plugin, gateway.* and memory.search changes by restarting a running
    # gateway, each a moment after the change: so none of them may meet a running gateway,
    # and the one start comes after the last of them.
    for state in ("active", "activating", "deactivating"):   # on its way up or down, or about to restart
        rc, log, calls = _agent(state)
        assert rc == 0, log
        i = lambda c: next(n for n, x in enumerate(calls) if x.startswith(c))
        # OpenClaw's own start: it repairs a unit whose --port no longer matches gateway.port.
        stop, start = i("systemctl --user stop openclaw-gateway.service"), i("openclaw gateway start")
        for change in ("openclaw plugins install", "openclaw plugins enable", "openclaw config patch",
                       "add_docs_to_openclaw_wiki", "openclaw_memory_embeddings", "openclaw_web_search",
                       "openclaw_token_refs"):
            assert stop < i(change) < start, (state, change, calls)
        assert not [c for c in calls if "gateway restart" in c or c.startswith("systemctl --user start")], calls
    # Not running: nothing stopped, and the unit is restarted as before.
    rc, log, calls = _agent("inactive")
    assert rc == 0 and not [c for c in calls if " stop " in c] and "openclaw gateway restart" in calls, calls


def test_the_agents_default_model_is_its_own_on_the_keyed_route():
    # Onboarding runs --auth-choice skip, so OpenClaw falls back to its built-in
    # openai/gpt-6-astra, which has no credentials on a teaport box: every agent consult
    # 401s the warm lane (bench 2026-12-04). The agent gets its own model on OpenRouter, the
    # route the shared key keys: not the brain's voice model.
    orr = "LLM_MODEL=openai/gpt-oss-120b LLM_BASE_URL=https://openrouter.ai/api/v1"
    rc, log, calls = _agent("inactive", extra_env=orr)
    assert rc == 0, log
    assert "openclaw models set openrouter/deepseek/deepseek-v4.1-flash" in calls, calls
    assert not [c for c in calls if "gpt-oss" in c], calls
    # after the last config patch, before the gateway comes back (started or restarted:
    # the inactive path restarts the unit, a stopped running one starts it)
    i = lambda c: next(n for n, x in enumerate(calls) if x.startswith(c))
    gw = next(n for n, x in enumerate(calls)
              if "gateway start" in x or "gateway restart" in x)
    assert i("openclaw config patch") < i("openclaw models set") < gw, calls
    # OpenClaw printing an empty default is no default either; nor is its own built-in
    # default written out by hand, which is still the unkeyed route
    for empty in ("null", '""', "{}", '{"fallbacks": []}', '{"primary": "openai/gpt-6-astra"}',
                  '"openai/gpt-6-astra"'):
        rc, log, calls = _agent("inactive", extra_env=f"{orr} OC_MODEL='{empty}'")
        assert rc == 0 and "openclaw models set openrouter/deepseek/deepseek-v4.1-flash" in calls, (empty, calls)
    # a default the owner chose stays, as OpenClaw prints it (an object) or as a bare string,
    # and the log says how to replace it
    for chosen in ('{\n  "primary": "openrouter/anthropic/claude-x"\n}', '"openrouter/anthropic/claude-x"'):
        rc, log, calls = _agent("inactive", extra_env=f"{orr} OC_MODEL='{chosen}'")
        assert rc == 0 and not [c for c in calls if "models set" in c], (chosen, calls)
        assert "keeps its default model (openrouter/anthropic/claude-x)" in log, log
        assert "TEAPORT_AGENT_MODEL=" in log, log
    # unless TEAPORT_AGENT_MODEL is given: then it replaces whatever was there
    rc, log, calls = _agent("inactive", extra_env=(
        f"{orr} OC_MODEL='{{\"primary\": \"openrouter/anthropic/claude-x\"}}' "
        "TEAPORT_AGENT_MODEL=z-ai/glm-5 AGENT_MODEL=z-ai/glm-5"))
    assert rc == 0 and "openclaw models set openrouter/z-ai/glm-5" in calls, calls
    # an endpoint the installer has no OpenClaw form for: nothing is read or set, no guess
    rc, log, calls = _agent("inactive", extra_env=(
        "LLM_MODEL=gpt-oss-120b LLM_BASE_URL=https://api.deepseek.com/v1"))
    assert rc == 0 and not [c for c in calls if "models set" in c or "config get" in c], calls
    # and no endpoint known: OpenClaw's default stays, still no call
    rc, log, calls = _agent("inactive")
    assert rc == 0 and not [c for c in calls if "models set" in c], calls


def test_a_failed_gateway_start_is_said_and_never_leaves_it_stopped():
    # `gateway start` waits for the gateway to report ready (45 s): slower, it has started it,
    # so that is said and the install goes on (the token, the services, the front door).
    rc, log, calls = _agent("active", fail="gateway start", start_then_fail=True)
    assert rc == 0 and "did not start or report ready" in log, log
    assert "systemctl --user start openclaw-gateway.service" not in calls, calls
    # It can also refuse before starting anything (a state dir of its own, a config it finds
    # invalid): then systemd starts the unit as it is, and the install goes on.
    rc, log, calls = _agent("active", fail="gateway start")
    assert rc == 0 and "did not start or report ready" in log, log
    assert calls.index("openclaw gateway start") < calls.index("systemctl --user start openclaw-gateway.service"), calls


def test_verify_checks_a_host_gateway_is_listening():
    # Caddy listens on :443 whether or not the gateway behind it is up.
    verify = _fn("phase_verify")
    assert 'if [ "$AGENT_MODE" = openclaw ]; then' in verify and ':$GATEWAY_PORT ' in verify, verify
    assert "OpenClaw gateway :$GATEWAY_PORT not listening" in verify and "ok=0" in verify.split("not listening — Talk")[1][:80]


def test_a_run_that_stops_on_the_way_starts_the_gateway_again():
    rc, log, calls = _agent("active", fail="plugins install")
    assert rc != 0, log
    assert calls.index("systemctl --user stop openclaw-gateway.service") < \
        calls.index("systemctl --user start openclaw-gateway.service"), calls   # the EXIT trap


def test_the_user_manager_comes_before_anything_that_needs_it():
    # A run with no login session (factory-firstboot: a system unit with User=, no PAM
    # session) has no XDG_RUNTIME_DIR, and systemctl --user and `openclaw gateway install`
    # fail without it; linger came after the gateway step, so every retry stopped there
    # (#479). user_manager (linger, the manager, XDG_RUNTIME_DIR) is the first thing done.
    for state in ("active", "inactive"):
        rc, log, calls = _agent(state)
        assert rc == 0, log
        first = next(n for n, c in enumerate(calls) if c.startswith("systemctl --user") or c.startswith("openclaw "))
        assert calls.count("user_manager") == 1 and calls.index("user_manager") < first, (state, calls)
    body = _fn("agent_openclaw")
    assert "enable-linger" not in body, "linger is user_manager's, ahead of the gateway step"


def _user_manager(run_user, env=None):
    """user_manager with loginctl answering Linger=no and SUDO recorded: (rc, log, sudo calls)."""
    t = pathlib.Path(tempdir())
    bin_ = t / "bin"
    bin_.mkdir()
    (bin_ / "loginctl").write_text("#!/bin/bash\necho Linger=no\n")
    (bin_ / "loginctl").chmod(0o755)
    sudo = t / "sudo"
    script = ("set -euo pipefail\nDRY_RUN=0\n" + _helpers()
              + "".join(ln + "\n" for ln in INSTALL.read_text().splitlines() if ln.startswith("die()  "))
              + 'contains() { case "$2" in *"$1"*) return 0;; esac; return 1; }\n'
              + f'SUDO() {{ echo "$*" >> "{sudo}"; }}\n'
              + _fn("user_manager")
              + f'USER_MANAGER_WAIT_SECS=0 RUN_USER={run_user}\n'
              + 'user_manager\necho "XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-<unset>}"\n')
    e = {k: v for k, v in os.environ.items() if k != "XDG_RUNTIME_DIR"}
    p = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                       env={**e, **(env or {}), "PATH": f"{bin_}:{os.environ['PATH']}"})
    return p.returncode, p.stdout + p.stderr, sudo.read_text().splitlines() if sudo.exists() else []


def test_user_manager_enables_linger_and_finds_the_manager():
    import pwd
    me = pwd.getpwuid(os.getuid()).pw_name
    rc, log, sudo = _user_manager(me)
    assert sudo == [f"loginctl enable-linger {me}"], (sudo, log)
    sock = pathlib.Path(f"/run/user/{os.getuid()}/systemd/private")
    if sock.is_socket():   # a manager is up here: it is used when the run has no session
        assert rc == 0 and f"XDG_RUNTIME_DIR=/run/user/{os.getuid()}" in log, log
    else:                  # none: the run stops, naming the unit to look at
        assert rc != 0 and f"user@{os.getuid()}.service" in log, log
    # Somebody else's (a run as root for TEAPORT_USER): linger for them, and the run keeps the
    # manager it has; nothing is waited for.
    other = "root" if os.getuid() != 0 else "nobody"
    rc, log, sudo = _user_manager(other)
    assert rc == 0 and sudo == [f"loginctl enable-linger {other}"] and "XDG_RUNTIME_DIR=<unset>" in log, (sudo, log)


def test_the_index_runs_with_no_terminal_and_a_failure_shows_why():
    # Run from a terminal under timeout, OpenClaw's spinner got the index stopped (SIGTTOU)
    # for good (the rc11 bench, 37 minutes): it never sees a terminal now, and a failure
    # prints what OpenClaw said, its output being captured.
    rc, log, calls, patches, _ = _phase()
    assert rc == 0 and calls[-1] == "memory index --force" and "stdin is a terminal" not in calls, (log, calls)
    rc, log, calls, patches, _ = _phase(fail=("memory index",))
    assert rc == 0 and "    Reason: the embeddings provider said 402" in log, log
    assert "(OpenClaw said the above)" in log, log
    text = INSTALL.read_text()
    assert 'openclaw_quiet "$log" timeout --kill-after=30 900 "$OPENCLAW" memory index --force' in text


def test_what_openclaw_said_never_shows_a_key():
    # Defensive: OpenClaw's debug output names no key today, but a later one may.
    t = pathlib.Path(tempdir())
    (t / "log").write_text("Reason: HTTP 401 for sk-or-v1-CANARY0123_ab-cd\n"
                           'headers: {"authorization": "Bearer sk-CANARY-token", "x": 1}\n'
                           "AUTHORIZATION: bearer CANARYTOKEN2 more\n")
    script = "set -euo pipefail\n" + _fn("openclaw_said") + f'openclaw_said "{t}/log"\n'
    p = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert p.returncode == 0 and "CANARY" not in p.stderr, p.stderr
    assert "    Reason: HTTP 401 for sk-or-<hidden>" in p.stderr, p.stderr
    assert '"Bearer <hidden>"' in p.stderr and "bearer <hidden> more" in p.stderr, p.stderr


if __name__ == "__main__":
    appliance.run_tests([fn for name, fn in list(globals().items()) if name.startswith("test_")])
