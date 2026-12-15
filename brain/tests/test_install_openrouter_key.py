#!/usr/bin/env python3
# test_install_openrouter_key.py — the device's OpenRouter key for a host OpenClaw
# (install.sh openclaw_key_refs, #281/#546): one private file beside the brain's key,
# written by the brain's own writer (python -m teaport_brain.agent_key write), its alias in
# secrets.providers, and the model calls' reference where models.providers.openrouter.apiKey
# is unset or already ours and OpenClaw has no OpenRouter sign-in of its own. Nothing for a
# gateway on another host. The function is taken out of install.sh as it is and run by bash
# against a stub `openclaw`; the brain's writer is the real one. Keys are made up at runtime.
#
# Run: python test_install_openrouter_key.py   (or via pytest test_suite.py)
#
import json
import os
import pathlib
import secrets
import subprocess
import sys

import appliance
from tempdirs import tempdir

INSTALL = pathlib.Path(__file__).resolve().parents[2] / "install.sh"
BRAIN = pathlib.Path(__file__).resolve().parents[1]
OR_URL = "https://openrouter.ai/api/v1"
REF = {"source": "file", "provider": "teaport-openrouter-key", "id": "value"}
UNSET = '{"ok": false, "error": {"type": "cli_error", "message": "Config path is valid but unset"}}'


def fake_key() -> str:
    return "-".join(("sk", "or", "v1", secrets.token_hex(24)))


def _fn(name: str) -> str:
    lines = INSTALL.read_text().splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith(f"{name}() {{"))
    end = next(i for i in range(start, len(lines)) if lines[i] == "}")
    return "\n".join(lines[start:end + 1]) + "\n"


def _helpers() -> str:
    return "".join(ln + "\n" for ln in INSTALL.read_text().splitlines()
                   if ln.startswith(("log() ", "warn() ", "contains() ", "OPENROUTER_KEY_")))


def _run(key=None, url=OR_URL, brain_env="", model_key=None, profiles=None, mode=None,
         fail=(), dry=False, run_user=None, view=None, installer_url=None):
    """openclaw_key_refs: (rc, log, calls, patches, holds, home). key: the brain's key file
    (None: none); url: brain.env's LLM_BASE_URL; model_key: models.providers.openrouter.
    apiKey as `config get --json` prints it (None: unset); profiles: auth.profiles; mode:
    gateway.mode; view: what the device key file is before the run ("link", "644", None);
    brain_env None: no brain.env at all (a first install: phase_services writes it later);
    installer_url: the endpoint phase_credentials chose (LLM_BASE_URL in the installer)."""
    t = pathlib.Path(tempdir())
    home, etc = t / "home", t / "etc"
    sec = home / ".config" / "teaport"
    sec.mkdir(parents=True)
    etc.mkdir()
    if brain_env is not None:
        (etc / "brain.env").write_text((f"LLM_BASE_URL={url}\n" if url else "") + brain_env)
    if key is not None:
        (sec / "llm_key").write_text(key + "\n")
    if view == "link":
        (t / "elsewhere").write_text("x\n")
        (sec / "openclaw-openrouter-key").symlink_to(t / "elsewhere")
    elif view == "644":
        (sec / "openclaw-openrouter-key").write_text("x\n")
        (sec / "openclaw-openrouter-key").chmod(0o644)
    calls, patches = t / "calls", t / "patches"
    fails = " ".join(f'"{f}"' for f in fail)
    answers = {"models.providers.openrouter.apiKey": model_key, "auth.profiles": profiles,
               "gateway.mode": mode}
    oc = t / "openclaw"
    lines = ["#!/bin/bash", f'echo "$*" >> "{calls}"',
             f'for f in {fails}; do [ "$1 $2" = "$f" ] && {{ echo "Error: nope" >&2; exit 1; }}; done',
             f'if [ "$1 $2" = "config patch" ]; then cat "$4" >> "{patches}"; echo >> "{patches}"; exit 0; fi']
    for path, value in answers.items():
        out = UNSET if value is None else json.dumps(value)
        rc = 1 if value is None else 0
        lines.append(f'if [ "$1 $2 $3" = "config get {path}" ]; then printf "%s\\n" {json.dumps(out)}; exit {rc}; fi')
    lines.append("exit 0")
    oc.write_text("\n".join(lines) + "\n")
    oc.chmod(0o755)
    # The brain's python as the package's would run it: -I, so PYTHONPATH comes from here.
    py = t / "brain-python"
    py.write_text(f'#!/bin/bash\nargs=(); for a in "$@"; do [ "$a" = -I ] || args+=("$a"); done\n'
                  f'PYTHONPATH="{BRAIN}" exec "{sys.executable}" "${{args[@]}}"\n')
    py.chmod(0o755)
    script = (f"set -euo pipefail\nDRY_RUN={1 if dry else 0}\n" + _helpers()
              + _fn("openclaw_field_owner") + _fn("openclaw_has_openrouter_profile") + _fn("openclaw_key_refs")
              + f'OPENCLAW="{oc}" SECRETS="{sec}" RUN_HOME="{home}" ETC="{etc}" BRAIN_PY="{py}" '
              + f'RUN_USER="{run_user or "$(id -un)"}" LLM_BASE_URL="{installer_url or ""}"\n'
              + 'openclaw_key_refs\necho "holds=$OPENROUTER_KEY_HOLDS"\n')
    env = {k: v for k, v in os.environ.items() if not k.startswith(("TEAPORT_", "LLM_"))}
    p = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env={**env, "TMPDIR": str(t)})
    out = p.stdout + p.stderr
    holds = next((ln.split("=", 1)[1] for ln in p.stdout.splitlines() if ln.startswith("holds=")), None)
    read = lambda f: f.read_text().splitlines() if f.exists() else []
    return p.returncode, out, read(calls), [json.loads(x) for x in read(patches) if x], holds, home


def _view(home):
    return home / ".config" / "teaport" / "openclaw-openrouter-key"


def _expected(home, model=True):
    patch = {"secrets": {"providers": {"teaport-openrouter-key": {
        "source": "file", "path": str(_view(home)), "mode": "singleValue"}}}}
    if model:
        patch["models"] = {"providers": {"openrouter": {"apiKey": REF}}}
    return patch


def test_a_new_box_gets_the_key_file_and_the_model_reference():
    key = fake_key()
    rc, log, calls, patches, holds, home = _run(key=key)
    assert rc == 0 and holds == "key", log
    assert patches == [_expected(home)], patches
    v = _view(home)
    assert v.read_text() == key + "\n" and v.stat().st_mode & 0o777 == 0o600, oct(v.stat().st_mode)
    assert key not in log and key not in json.dumps(patches)
    assert "its model calls too" in log, log


def test_the_file_holds_a_placeholder_until_there_is_an_openrouter_key():
    for kw, want in (({"key": None}, "none"), ({"key": fake_key(), "url": "https://api.example.com/v1"}, "other"),
                     ({"key": fake_key(), "url": ""}, "other")):
        rc, log, calls, patches, holds, home = _run(**kw)
        assert rc == 0 and holds == want and patches == [_expected(home)], (kw, log)
        text = _view(home).read_text().strip()
        assert text == "teaport-openrouter-not-shared", (kw, text)   # never empty
        assert "placeholder" in log, log


def test_a_first_install_with_no_brain_env_yet_uses_the_installers_endpoint():
    # phase_agent runs before phase_services writes brain.env: the endpoint is the one
    # phase_credentials chose, judged by the brain's rule.
    key = fake_key()
    rc, log, calls, patches, holds, home = _run(key=key, brain_env=None, installer_url=OR_URL)
    assert rc == 0 and holds == "key" and _view(home).read_text() == key + "\n", log
    assert patches == [_expected(home)], patches
    for url, want in (("https://eu.openrouter.ai/api/v1", "key"), ("https://api.example.com/v1", "other")):
        rc, log, calls, patches, holds, home = _run(key=fake_key(), brain_env=None, installer_url=url)
        assert holds == want, (url, log)
    # No key yet (a factory box, keyed later by `teaport key set --starter`): the placeholder.
    rc, log, calls, patches, holds, home = _run(key=None, brain_env=None, installer_url=OR_URL)
    assert holds == "none" and _view(home).read_text().strip() == "teaport-openrouter-not-shared", log
    # The installer's endpoint wins over brain.env's older one (it is about to write it).
    rc, log, calls, patches, holds, home = _run(key=fake_key(), url="https://api.example.com/v1",
                                                installer_url=OR_URL)
    assert holds == "key", log


def test_brain_envs_copy_of_the_key_is_the_one_the_brain_uses():
    key, other = fake_key(), fake_key()
    rc, log, calls, patches, holds, home = _run(key=key, brain_env=f'LLM_API_KEY="{other}"\n')
    assert rc == 0 and holds == "key" and _view(home).read_text() == other + "\n", log


def test_a_model_key_of_the_owners_stays():
    # Pasted into OpenClaw (`models auth paste-api-key` writes the profile's id there), set
    # by hand, or an OpenRouter sign-in in auth.profiles with nothing in the field: the model
    # reference is not written; the key file and its alias are, for memory and web search.
    for kw in ({"model_key": "__OPENCLAW_REDACTED__"},
               {"model_key": {"source": "env", "provider": "default", "id": "OPENROUTER_API_KEY"}},
               {"profiles": {"openrouter:manual": {"provider": "openrouter", "mode": "api_key"}}}):
        rc, log, calls, patches, holds, home = _run(key=fake_key(), **kw)
        assert rc == 0 and holds == "key" and patches == [_expected(home, model=False)], (kw, patches)
        assert "keeps its own OpenRouter key" in log, log
    # Another provider's sign-in is not OpenRouter's.
    rc, log, calls, patches, holds, home = _run(key=fake_key(), profiles={"anthropic:x": {"provider": "anthropic"}})
    assert patches == [_expected(home)], patches


def test_the_installers_own_reference_is_kept_up_to_date():
    rc, log, calls, patches, holds, home = _run(key=fake_key(), model_key=dict(REF, id="__OPENCLAW_REDACTED__"))
    assert rc == 0 and patches == [_expected(home)], patches


def test_a_gateway_on_another_host_gets_no_key_file():
    rc, log, calls, patches, holds, home = _run(key=fake_key(), mode="remote")
    assert rc == 0 and holds == "" and patches == [] and not _view(home).exists(), log
    assert "another host" in log, log


def test_a_run_as_another_user_writes_nothing():
    rc, log, calls, patches, holds, home = _run(key=fake_key(), run_user="someone-else")
    assert rc == 0 and holds == "" and calls == [] and not _view(home).exists(), log
    assert "OpenClaw reads only the gateway user's own" in log, log


def test_a_failed_patch_leaves_no_setting_to_follow():
    # No reference to it: a file this run made goes again (the brain would follow and
    # reload it for nothing, and status would say OpenClaw reads it).
    rc, log, calls, patches, holds, home = _run(key=fake_key(), fail=("config patch",))
    assert rc == 0 and holds == "" and "warn" in log.lower(), log
    assert not _view(home).exists(), log
    # One from an earlier run stays: openclaw.json still refers to it.
    rc, log, calls, patches, holds, home = _run(key=fake_key(), fail=("config patch",), view="644")
    assert _view(home).exists(), log


def test_the_file_is_one_openclaw_will_read():
    # OpenClaw's readSecureFile: the owner's, mode 600, no link, one name.
    for view in ("link", "644"):
        key = fake_key()
        rc, log, calls, patches, holds, home = _run(key=key, view=view)
        v = _view(home)
        assert rc == 0 and not v.is_symlink() and v.stat().st_mode & 0o777 == 0o600, (view, log)
        assert v.stat().st_nlink == 1 and v.read_text() == key + "\n", view
        if view == "link":
            assert (home.parent / "elsewhere").read_text() == "x\n"   # what it pointed at is left


def test_a_dry_run_changes_nothing():
    rc, log, calls, patches, holds, home = _run(key=fake_key(), dry=True)
    assert rc == 0 and calls == [] and patches == [] and not _view(home).exists(), log
    assert "[dry-run]" in log and holds == "key", log


def test_the_writer_is_the_brains():
    # One writer of the file: install.sh runs the brain's, never a copy of its rule in bash.
    body = _fn("openclaw_key_refs")
    assert '-m teaport_brain.agent_key write --etc "$ETC" --base-url "${LLM_BASE_URL:-}" --create' in body, body
    assert "llm_key" not in body
    # The endpoint is the one rule: no key-prefix test anywhere in the installer.
    assert '#sk-or-' not in INSTALL.read_text()


if __name__ == "__main__":
    appliance.run_tests([fn for name, fn in list(globals().items()) if name.startswith("test_")])
