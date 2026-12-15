#!/usr/bin/env python3
# test_install_web_search.py — the web search install.sh gives a host OpenClaw
# (openclaw_web_search): OpenClaw's Perplexity plugin at the running OpenClaw's version, and,
# only where the owner chose no provider, Perplexity as web_search's provider, pinned to
# OpenRouter, with its key a file reference to a private file, openclaw-search-key: the
# brain's key where OpenClaw shares it, else a placeholder the brain replaces (#533). The functions are taken out of install.sh as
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
                   if ln.startswith(("log() ", "warn() ", "WEB_SEARCH_", "SEARCH_KEY_")))


def _run(provider=None, installed=None, version="2026.10.5", key=KEY, url=OR_URL, fail=(), dry=False,
         entries=None, key_mode=0o600, link=False, plugins_list=None, run_user=None, env_extra=None,
         brain_env="", search_key=False):
    """openclaw_web_search against a stub openclaw: (rc, log, calls, patches, tmp dir).
    provider: what tools.web.search.provider is set to (None: unset); installed: the
    perplexity plugin's version in `plugins list --json` (None: not there); version: what
    `openclaw --version` says (None: nothing); fail: openclaw subcommands that fail;
    entries: plugins.entries as `config get --json` prints it (None: {}); key_mode, link:
    the key file's mode, or a symlink to it; plugins_list: `plugins list --json` verbatim."""
    t = pathlib.Path(tempdir())
    secrets = t / "s"
    secrets.mkdir()
    (t / "etc").mkdir()
    (t / "etc" / "brain.env").write_text(brain_env)
    if search_key:   # the installer's, from an earlier run
        (secrets / "openclaw-search-key").write_text(KEY + "\n")
    if key is not None:
        target = t / "real_key" if link else secrets / "llm_key"
        target.write_text(key + "\n")
        target.chmod(key_mode)
        if link:
            (secrets / "llm_key").symlink_to(target)
    calls, patches = t / "calls", t / "patches"
    plugins = plugins_list if plugins_list is not None else json.dumps(
        {"plugins": [{"id": "teaport-realtime", "version": "0.1.0"}]
         + ([{"id": "perplexity", "version": installed}] if installed else [])})
    fails = " ".join(f'"{f}"' for f in fail)
    oc = t / "openclaw"
    oc.write_text("#!/bin/bash\n"
                  f'echo "$*" >> "{calls}"\n'
                  f'[ -t 0 ] && echo "stdin is a terminal" >> "{calls}"\n'
                  f'for f in {fails}; do [ "$1 $2" = "$f" ] && {{ echo "npm said: 404 for key {KEY}" >&2; exit 1; }}; done\n'
                  + (f'[ "$1" = --version ] && {{ echo "OpenClaw {version} (1b58cb9)"; exit 0; }}\n' if version else
                     '[ "$1" = --version ] && exit 0\n')
                  + f"[ \"$*\" = 'plugins list --json' ] && {{ printf %s {json.dumps(plugins)}; exit 0; }}\n"
                  + f"[ \"$*\" = 'config get plugins.entries --json' ] && {{ printf %s {json.dumps(json.dumps(entries or {}))}; exit 0; }}\n"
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
                                         "web_search_setup", "read_env_file", "env_value", "put_openclaw_secret",
                                         "search_key_value", "put_search_key", "openclaw_web_search"))
              + 'plugin_consent_flag() { echo --accept-capabilities; }\n'
              + f'OPENCLAW="{oc}" LLM_BASE_URL={url} SECRETS="{secrets}" RUN_USER="{run_user or '$(id -un)'}" ETC="{t}/etc"\n'
              + "openclaw_web_search\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("TEAPORT_")}
    env.update(env_extra or {})
    p = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env={**env, "TMPDIR": str(t)},
                       stdin=subprocess.DEVNULL)
    read = lambda f: f.read_text().splitlines() if f.exists() else []
    return p.returncode, p.stdout + p.stderr, read(calls), [json.loads(x) for x in read(patches) if x], t


def _expected(secrets):
    return {"secrets": {"providers": {"teaport-search-key": {
                "source": "file", "path": f"{secrets}/openclaw-search-key", "mode": "singleValue"}}},
            "plugins": {"entries": {"perplexity": {"config": {"webSearch": {
                "apiKey": {"source": "file", "provider": "teaport-search-key", "id": "value"},
                "baseUrl": "https://openrouter.ai/api/v1", "model": "perplexity/sonar"}}}}},
            "tools": {"web": {"search": {"provider": "perplexity"}}}}


def _installs(calls):
    return [c for c in calls if c.startswith("plugins install")]


def test_a_new_box_gets_the_plugin_and_perplexity_on_the_brains_key():
    rc, log, calls, patches, t = _run()
    assert rc == 0, log
    assert _installs(calls) == ["plugins install @openclaw/perplexity-plugin@2026.10.5 --pin --force --accept-capabilities"], calls
    assert patches == [_expected(t / "s")], patches
    assert "Perplexity (perplexity/sonar)" in log, log
    # A reference to the search key file, never the key; the file a private copy of the
    # brain's, which the brain keeps in step (agent_key.follow_key).
    assert KEY not in json.dumps(patches)
    sk = t / "s" / "openclaw-search-key"
    assert sk.read_text() == KEY + "\n" and sk.stat().st_mode & 0o777 == 0o600, oct(sk.stat().st_mode)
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
    assert _installs(calls) == ["plugins install @openclaw/perplexity-plugin@2026.11.2 --pin --force --accept-capabilities"], calls


def test_the_owners_provider_stays():
    for chosen in ("duckduckgo", "brave", "perplexity"):
        rc, log, calls, patches, t = _run(provider=chosen)
        assert rc == 0 and patches == [], (chosen, patches)
        assert f"keeps its provider ({chosen})" in log, log
        # Nothing installed that would not be used (RAM), and no search key written.
        assert _installs(calls) == [], calls
        assert not (t / "s" / "openclaw-search-key").exists()


NOT_SHARED = ({"url": "https://api.example.com/v1"}, {"key": None}, {"key": ""},
              {"brain_env": "TEAPORT_AGENT_SHARES_KEY=false\n"}, {"brain_env": "TEAPORT_AGENT_SHARES_KEY='Off'\n"},
              {"brain_env": "TEAPORT_AGENT_SHARES_KEY=1\nTEAPORT_AGENT_SHARES_KEY=0\n"},
              {"key": "gsk_" + "9" * 52}, {"key": KEY, "brain_env": "LLM_API_KEY=gsk_" + "9" * 52 + "\n"},
              {"key": None, "brain_env": "TEAPORT_AGENT_SHARES_KEY=0\n"})   # no key yet, but never shared


def test_the_key_the_brain_uses_brain_envs_copy_first():
    # A key only in brain.env (LLM_API_KEY): the one the brain uses, so the one search gets.
    other = "sk-or-v1-fromenv0000"
    for kw in ({"key": None}, {"key": KEY}):
        rc, log, calls, patches, t = _run(brain_env=f'LLM_API_KEY="{other}"\n', **kw)
        assert rc == 0 and patches == [_expected(t / "s")], (kw, log)
        assert (t / "s" / "openclaw-search-key").read_text() == other + "\n"


NO_KEY_YET = ({"key": None}, {"key": ""})
WONT_SHARE = tuple(kw for kw in NOT_SHARED if kw not in NO_KEY_YET)


def test_set_up_with_the_placeholder_where_there_is_no_key_yet():
    # No key yet (an unattended install, a factory image): set up, its file the
    # placeholder, and the brain fills the key in once one is saved (agent_key.follow_key).
    for kw in NO_KEY_YET:
        rc, log, calls, patches, t = _run(**kw)
        assert rc == 0 and len(_installs(calls)) == 1 and patches == [_expected(t / "s")], (kw, calls, log)
        assert (t / "s" / "openclaw-search-key").read_text() == "teaport-search-not-shared\n", kw
        assert "waiting for the brain's OpenRouter key" in log, log
    for on in ("", "TEAPORT_AGENT_SHARES_KEY=true\n", "TEAPORT_AGENT_SHARES_KEY=\n"):
        rc, log, calls, patches, t = _run(brain_env=on)
        assert patches == [_expected(t / "s")] and (t / "s" / "openclaw-search-key").read_text() == KEY + "\n", (on, log)


def test_a_box_that_will_not_share_gets_no_new_setting():
    # Another service, a key of one, sharing off: a provider set here would turn OpenClaw's
    # own detection off (an environment search key) and fail every search, so none is set.
    for kw in WONT_SHARE:
        rc, log, calls, patches, t = _run(**kw)
        assert rc == 0 and _installs(calls) == [] and patches == [], (kw, calls, log)
        assert "not set up" in log and not (t / "s" / "openclaw-search-key").exists(), (kw, log)
    # The installer's own setting from an earlier run: kept, its file the placeholder.
    for kw in WONT_SHARE:
        rc, log, calls, patches, t = _run(entries=OURS, provider="perplexity", search_key=True, **kw)
        assert patches == [_expected(t / "s")], (kw, patches)
        assert (t / "s" / "openclaw-search-key").read_text() == "teaport-search-not-shared\n", kw
    # Someone else's: left alone whatever is shared.
    hand = {"perplexity": {"config": {"webSearch": {"apiKey": {"source": "file", "provider": "openrouter"}}}}}
    rc, log, calls, patches, t = _run(entries=hand, provider="perplexity", url="https://api.example.com/v1")
    assert patches == [] and not (t / "s" / "openclaw-search-key").exists(), (patches, log)


def test_a_perplexity_plugin_the_owner_turned_off_is_their_choice():
    rc, log, calls, patches, t = _run(entries={"perplexity": {"enabled": False}}, installed="2026.10.5")
    assert rc == 0 and patches == [] and "keeps the settings of perplexity" in log, log


def test_empty_search_settings_are_none():
    rc, log, calls, patches, t = _run(entries={"brave": {"config": {"webSearch": {}}}})
    assert patches == [_expected(t / "s")], (log, patches)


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


OURS = {"perplexity": {"config": {"webSearch": {"apiKey": {"source": "file", "provider": "teaport-search-key",
                                                        "id": "__OPENCLAW_REDACTED__"},
                                             "model": "perplexity/sonar"}}},
        "duckduckgo": {}, "openai": {"config": {"personality": "x"}}}


def test_a_provider_set_to_null_is_none():
    # `config get` of a provider written as null prints null, exit 0.
    rc, log, calls, patches, t = _run(provider="null")
    assert rc == 0 and patches == [_expected(t / "s")], (log, patches)


def test_a_plugins_own_search_settings_are_the_owners():
    # OpenClaw picks a provider from a plugin's webSearch key with no provider named: theirs.
    brave = {"brave": {"config": {"webSearch": {"apiKey": "__OPENCLAW_REDACTED__"}}}, "duckduckgo": {}}
    rc, log, calls, patches, _ = _run(entries=brave)
    assert rc == 0 and patches == [] and "keeps the settings of brave" in log, (log, patches)
    # Perplexity set up by hand (another key reference): theirs too.
    hand = {"perplexity": {"config": {"webSearch": {"apiKey": {"source": "file", "provider": "openrouter",
                                                                "id": "__OPENCLAW_REDACTED__"}}}}}
    for provider in (None, "perplexity"):
        rc, log, calls, patches, _ = _run(entries=hand, provider=provider)
        assert rc == 0 and patches == [], (provider, log, patches)
    # Plugins with no search settings (OpenClaw lists its bundled ones): nothing chosen.
    rc, log, calls, patches, t = _run(entries={"duckduckgo": {}, "openai": {"config": {"personality": "x"}}})
    assert patches == [_expected(t / "s")], (log, patches)
    assert "environment" in log, log   # the switch from an environment key, if any, is said


def test_the_installers_own_setting_is_brought_up_to_date():
    for provider in ("perplexity", None):
        rc, log, calls, patches, t = _run(entries=OURS, provider=provider,
                                          env_extra={"TEAPORT_WEB_SEARCH_MODEL": "perplexity/sonar-pro"})
        want = _expected(t / "s")
        want["plugins"]["entries"]["perplexity"]["config"]["webSearch"]["model"] = "perplexity/sonar-pro"
        assert rc == 0 and patches == [want], (provider, log, patches)
        assert "environment" not in log, log
    # Ours, but the owner chose another provider since: theirs.
    rc, log, calls, patches, _ = _run(entries=OURS, provider="brave")
    assert rc == 0 and patches == [] and "keeps its provider (brave)" in log, log


def test_the_search_key_file_is_one_openclaw_will_read():
    # Whatever the brain's key file looks like (a hand-written 644 one, a link), the search
    # key is a private file of its own: OpenClaw reads only such a file.
    for kw in ({"key_mode": 0o644}, {"link": True}):
        rc, log, calls, patches, t = _run(**kw)
        sk = t / "s" / "openclaw-search-key"
        assert rc == 0 and patches == [_expected(t / "s")], (kw, log)
        assert not sk.is_symlink() and sk.stat().st_mode & 0o777 == 0o600 and sk.stat().st_nlink == 1
    assert (t / "real_key").stat().st_mode & 0o777 == 0o600   # the brain's own is left as it is
    # A run whose files would not be the gateway user's (root for another user): not set up.
    rc, log, calls, patches, t = _run(run_user="someone-else")
    assert rc == 0 and patches == [] and _installs(calls) == [], (log, calls)
    assert "OpenClaw reads only the gateway user's own" in log and not (t / "s" / "openclaw-search-key").exists(), log
    # A key file the user has from an earlier run stays as it was.
    rc, log, calls, patches, t = _run(run_user="someone-else", search_key=True, entries=OURS, provider="perplexity")
    assert patches == [] and (t / "s" / "openclaw-search-key").read_text() == KEY + "\n", log


def test_a_plugin_list_that_cannot_be_read_still_installs_and_sets_up():
    for listed in ("", "not json", "[plugins] loaded\n{}", json.dumps({"plugins": [{"id": "perplexity"}]})):
        rc, log, calls, patches, t = _run(plugins_list=listed)
        assert rc == 0, log
        assert _installs(calls) == ["plugins install @openclaw/perplexity-plugin@2026.10.5 --pin --force --accept-capabilities"], (listed, calls)
        assert patches == [_expected(t / "s")], (listed, patches)


def test_installed_plugin_version_reads_both_list_forms():
    fn = "set -euo pipefail\n" + _fn("installed_plugin_version")
    def ver(listed):
        p = subprocess.run(["bash", "-c", fn + 'installed_plugin_version perplexity'], input=listed,
                           capture_output=True, text=True)
        assert p.returncode == 0, p.stderr
        return p.stdout.strip()
    assert ver(json.dumps({"plugins": [{"id": "perplexity", "version": "2026.10.5"}]})) == "2026.10.5"
    assert ver(json.dumps([{"id": "x", "version": "1"}, {"id": "perplexity", "version": "2026.9.1"}])) == "2026.9.1"
    assert ver(json.dumps({"plugins": [{"id": "perplexity", "version": 5}]})) == ""
    assert ver(json.dumps({"plugins": "x"})) == "" and ver("[]") == ""


def test_a_plugin_list_past_the_argument_limit_is_read():
    # `plugins list --json` is ~110 KB on 2026.10.5 and grows with each release; one
    # argument holds 128 KiB. Read on stdin, a 300 KB list is fine.
    big = {"plugins": [{"id": f"p{i}", "version": "1", "description": "x" * 400} for i in range(700)]
           + [{"id": "perplexity", "version": "2026.10.5"}]}
    listed = json.dumps(big)
    assert len(listed) > 256 * 1024
    rc, log, calls, patches, t = _run(plugins_list=listed)
    assert rc == 0 and _installs(calls) == [] and patches == [_expected(t / "s")], log
    entries = {f"p{i}": {"config": {"note": "x" * 400}} for i in range(400)}
    rc, log, calls, patches, t = _run(entries=entries)
    assert rc == 0 and patches == [_expected(t / "s")], log


def test_a_failed_update_of_a_plugin_that_is_there_still_sets_up():
    rc, log, calls, patches, t = _run(installed="2026.9.1", fail=("plugins install",))
    assert rc == 0 and patches == [_expected(t / "s")], (log, patches)
    assert "stays at 2026.9.1" in log, log


def test_the_plugin_install_is_bounded_in_time():
    body = _fn("openclaw_web_search")
    assert 'openclaw_quiet "$log" timeout --kill-after=30 600 "$OPENCLAW" plugins install' in body, body


if __name__ == "__main__":
    appliance.run_tests([fn for name, fn in list(globals().items()) if name.startswith("test_")])
