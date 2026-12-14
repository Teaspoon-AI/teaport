#!/usr/bin/env python3
# test_install_web_search.py — the web search install.sh gives a host OpenClaw
# (openclaw_web_search): OpenClaw's Perplexity plugin at the running OpenClaw's version, and,
# only where the owner chose no provider, Perplexity as web_search's provider with its key a
# file reference to the brain's llm_key (#533). The functions are taken out of install.sh as
# they are and run by bash against a stub `openclaw`. Keys are synthetic.
#
# Run: python test_install_web_search.py   (or via pytest test_suite.py)
#
import json
import os
import pathlib
import subprocess

import appliance
from tempdirs import tempdir

INSTALL = pathlib.Path(__file__).resolve().parents[2] / "install.sh"
OR_URL = "https://openrouter.ai/api/v1"
KEY = "sk-or-v1-synthetic0000"


def _fn(name: str) -> str:
    lines = INSTALL.read_text().splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith(f"{name}() {{"))
    end = next(i for i in range(start, len(lines)) if lines[i] == "}")
    return "\n".join(lines[start:end + 1]) + "\n"


def _helpers() -> str:
    return "".join(ln + "\n" for ln in INSTALL.read_text().splitlines()
                   if ln.startswith(("log() ", "warn() ", "WEB_SEARCH_")))


def _run(provider=None, installed=None, version="2026.10.5", key=KEY, url=OR_URL, fail=(), dry=False):
    """openclaw_web_search against a stub openclaw: (rc, log, calls, patches, tmp dir).
    provider: what tools.web.search.provider is set to (None: unset); installed: the
    perplexity plugin's version in `plugins list --json` (None: not there); version: what
    `openclaw --version` says (None: nothing); fail: openclaw subcommands that fail."""
    t = pathlib.Path(tempdir())
    secrets = t / "s"
    secrets.mkdir()
    if key is not None:
        (secrets / "llm_key").write_text(key + "\n")
    calls, patches = t / "calls", t / "patches"
    plugins = {"plugins": [{"id": "teaport-realtime", "version": "0.1.0"}]
               + ([{"id": "perplexity", "version": installed}] if installed else [])}
    fails = " ".join(f'"{f}"' for f in fail)
    oc = t / "openclaw"
    oc.write_text("#!/bin/bash\n"
                  f'echo "$*" >> "{calls}"\n'
                  f'[ -t 0 ] && echo "stdin is a terminal" >> "{calls}"\n'
                  f'for f in {fails}; do [ "$1 $2" = "$f" ] && {{ echo "npm said: 404 for key {KEY}" >&2; exit 1; }}; done\n'
                  + (f'[ "$1" = --version ] && {{ echo "OpenClaw {version} (1b58cb9)"; exit 0; }}\n' if version else
                     '[ "$1" = --version ] && exit 0\n')
                  + f"[ \"$*\" = 'plugins list --json' ] && {{ printf %s {json.dumps(json.dumps(plugins))}; exit 0; }}\n"
                  + 'if [ "$1 $2" = "config get" ]; then\n'
                  + (f'  printf %s {json.dumps(json.dumps(provider))}; exit 0\n' if provider is not None else
                     '  printf \'{"ok": false, "error": {"type": "cli_error", "message": "Config path is valid but unset"}}\'; exit 1\n')
                  + 'fi\n'
                  + f'if [ "$1 $2" = "config patch" ]; then cat "$4" >> "{patches}"; echo >> "{patches}"; fi\n'
                  + "exit 0\n")
    oc.chmod(0o755)
    script = (f"set -euo pipefail\nDRY_RUN={1 if dry else 0}\n" + _helpers()
              + "".join(_fn(n) for n in ("llm_is_openrouter", "openclaw_quiet", "openclaw_said",
                                         "write_web_search_patch", "installed_plugin_version",
                                         "openclaw_web_search"))
              + 'plugin_consent_flag() { echo --accept-capabilities; }\n'
              + f'OPENCLAW="{oc}" LLM_BASE_URL={url} SECRETS="{secrets}"\n'
              + "openclaw_web_search\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("TEAPORT_")}
    p = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env={**env, "TMPDIR": str(t)},
                       stdin=subprocess.DEVNULL)
    read = lambda f: f.read_text().splitlines() if f.exists() else []
    return p.returncode, p.stdout + p.stderr, read(calls), [json.loads(x) for x in read(patches) if x], t


def _expected(secrets):
    return {"secrets": {"providers": {"teaport-llm-key": {
                "source": "file", "path": f"{secrets}/llm_key", "mode": "singleValue"}}},
            "plugins": {"entries": {"perplexity": {"config": {"webSearch": {
                "apiKey": {"source": "file", "provider": "teaport-llm-key", "id": "value"},
                "model": "perplexity/sonar"}}}}},
            "tools": {"web": {"search": {"provider": "perplexity"}}}}


def _installs(calls):
    return [c for c in calls if c.startswith("plugins install")]


def test_a_new_box_gets_the_plugin_and_perplexity_on_the_brains_key():
    rc, log, calls, patches, t = _run()
    assert rc == 0, log
    assert _installs(calls) == ["plugins install @openclaw/perplexity-plugin@2026.10.5 --pin --accept-capabilities"], calls
    assert patches == [_expected(t / "s")], patches
    assert "Perplexity (perplexity/sonar)" in log, log
    # A reference to the key file, never the key: a new key needs no new install.
    assert KEY not in json.dumps(patches)
    assert "stdin is a terminal" not in calls, calls
    assert not [f for f in t.iterdir() if f.name.startswith("tmp")], "a temp file was left behind"


def test_the_plugin_follows_the_openclaw_that_runs_it():
    # There at this version: not fetched again.
    rc, log, calls, patches, t = _run(installed="2026.10.5")
    assert rc == 0 and _installs(calls) == [] and patches == [_expected(t / "s")], (log, calls)
    # Another version (OpenClaw was upgraded): replaced with this one.
    rc, log, calls, patches, _ = _run(installed="2026.9.1", version="2026.10.5")
    assert _installs(calls) == ["plugins install @openclaw/perplexity-plugin@2026.10.5 --pin --force --accept-capabilities"], calls
    rc, log, calls, patches, _ = _run(version="2026.11.2")
    assert _installs(calls) == ["plugins install @openclaw/perplexity-plugin@2026.11.2 --pin --accept-capabilities"], calls


def test_the_owners_provider_stays():
    for chosen in ("duckduckgo", "brave", "perplexity"):
        rc, log, calls, patches, _ = _run(provider=chosen)
        assert rc == 0 and patches == [], (chosen, patches)
        assert f"keeps its provider ({chosen})" in log, log
        # The plugin is still there for them to choose.
        assert len(_installs(calls)) == 1, calls


def test_no_openrouter_key_no_search_setup():
    for kw in ({"url": "https://api.example.com/v1"}, {"key": None}, {"key": ""}):
        rc, log, calls, patches, _ = _run(**kw)
        assert rc == 0 and calls == [] and patches == [], (kw, calls)
        assert "not set up" in log, log


def test_a_failure_is_said_and_never_fails_the_install():
    rc, log, calls, patches, _ = _run(fail=("plugins install",))
    assert rc == 0 and patches == [] and "warn" in log.lower() and "not installed" in log, log
    assert KEY not in log and "sk-or-<hidden>" in log, log
    rc, log, calls, patches, _ = _run(fail=("config patch",))
    assert rc == 0 and "was not given a provider" in log, log
    rc, log, calls, patches, _ = _run(version=None)
    assert rc == 0 and _installs(calls) == [] and patches == [] and "OpenClaw version" in log, log


def test_a_dry_run_changes_nothing():
    rc, log, calls, patches, _ = _run(dry=True)
    assert rc == 0 and calls == [] and patches == [], calls
    assert "[dry-run] openclaw plugins install @openclaw/perplexity-plugin" in log, log


def test_it_runs_while_the_gateway_is_stopped_after_the_credentials():
    main = INSTALL.read_text()
    body = _fn("agent_openclaw")
    assert body.index("openclaw_memory_embeddings") < body.index("openclaw_web_search") \
        < body.index('"$OPENCLAW" gateway start'), "openclaw_web_search must run before the gateway's one start"
    assert main.index("\n  phase_credentials   #") < main.index("\n  phase_agent\n")


if __name__ == "__main__":
    appliance.run_tests([fn for name, fn in list(globals().items()) if name.startswith("test_")])
