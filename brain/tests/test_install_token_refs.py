#!/usr/bin/env python3
# test_install_token_refs.py — the two tokens install.sh gives a host OpenClaw (#544): the
# gateway's own auth token and the Talk relay's token (the brain's GATEWAY_TOKEN), each in a
# private file in the brain's secrets directory with a file SecretRef to it in openclaw.json,
# never the token itself, which the agent can read there (openclaw_token_refs), nor in
# OpenClaw's copies of the file (openclaw_token_copies). The gateway's
# file is the one the brain reads its copy from (openclaw_token). Neither file is ever empty:
# OpenClaw 2026.10.5 will not start a gateway with an empty one (#538). And phase_verify's
# OpenClaw secrets audit, a warning only (openclaw_secrets_audit).
#
# The functions are taken out of install.sh as they are and run by bash against a stub
# `openclaw` whose `config patch` merges the patch into openclaw.json the way OpenClaw does
# (a JSON merge patch: null takes a key away). Tokens are synthetic.
#
# Run: python test_install_token_refs.py   (or via pytest test_suite.py)
#
import json
import os
import pathlib
import subprocess

import appliance
from tempdirs import tempdir

INSTALL = pathlib.Path(__file__).resolve().parents[2] / "install.sh"
GW = "synthetic-gateway-token-0001"
TALK = "synthetic-talk-token-0002"
URL = "ws://127.0.0.1:7861/talk"
GW_REF = {"source": "file", "provider": "teaport-gateway-token", "id": "value"}
TALK_REF = {"source": "file", "provider": "teaport-talk-token", "id": "value"}

# The stub's config patch: OpenClaw's merge (RFC 7396), into the file.
MERGE = r'''
import json, sys
def merge(a, b):
    if not isinstance(b, dict):
        return b
    a = dict(a) if isinstance(a, dict) else {}
    for k, v in b.items():
        if v is None:
            a.pop(k, None)
        else:
            a[k] = merge(a.get(k), v)
    return a
cfg, patch = sys.argv[1:3]
c = json.load(open(cfg))
json.dump(merge(c, json.load(open(patch))), open(cfg, "w"), indent=2)
'''


def _fn(name: str) -> str:
    lines = INSTALL.read_text().splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith(f"{name}() {{"))
    end = next(i for i in range(start, len(lines)) if lines[i] == "}")
    return "\n".join(lines[start:end + 1]) + "\n"


def _helpers() -> str:
    return "".join(ln + "\n" for ln in INSTALL.read_text().splitlines()
                   if ln.startswith(("log() ", "warn() ", "GATEWAY_TOKEN_SECRET=", "TALK_TOKEN_SECRET=",
                                     "TALK_TOKEN_NAME=", "TALK_TOKEN_FIELDS=")))


def onboarded(token=GW, **auth):
    """openclaw.json as `openclaw onboard --secret-input-mode plaintext` leaves it."""
    return {"gateway": {"port": 18789, "mode": "local", "bind": "loopback",
                        "auth": {"mode": "token", **({"token": token} if token is not None else {}), **auth}}}


def legacy():
    """openclaw.json as an installer from before #544 left it: both tokens plain text."""
    cfg = onboarded()
    cfg["talk"] = {"realtime": {"provider": "teaport", "mode": "realtime", "transport": "gateway-relay",
                                "brain": "agent-consult",
                                "providers": {"teaport": {"url": URL, "token": TALK}}}}
    return cfg


def _box(cfg):
    t = pathlib.Path(tempdir())
    (t / "home/.openclaw").mkdir(parents=True)
    if cfg is not None:
        (t / "home/.openclaw/openclaw.json").write_text(cfg if isinstance(cfg, str) else json.dumps(cfg))
    return t


def _run(t, dry=False, run_user=None, fail=(), gateway_token=TALK, copies=False, refuse_refs=False, plugin="local",
         no_chmod=False):
    """agent_openclaw's part for the tokens against a stub openclaw on box t: the token refs,
    then the talk patch with what they leave for it. (rc, log, calls, config or None)."""
    calls = t / "calls"
    cfg = t / "home/.openclaw/openclaw.json"
    (t / "merge.py").write_text(MERGE)
    fails = " ".join(f'"{f}"' for f in fail)
    oc = t / "openclaw"
    oc.write_text("#!/bin/bash\n"
                  f'echo "$*" >> "{calls}"\n'
                  f'for f in {fails}; do [ "$1 $2" = "$f" ] && {{ echo "openclaw: refused" >&2; exit 1; }}; done\n'
                  + (f'[ "$1 $2" = "config patch" ] && grep -q secrets "$4" && {{ echo "openclaw: refused" >&2; exit 1; }}\n'
                     if refuse_refs else "")
                  + f'if [ "$1 $2" = "config patch" ]; then python3 "{t}/merge.py" "{cfg}" "$4" || exit 1; fi\n'
                  "exit 0\n")
    oc.chmod(0o755)
    script = (f"set -euo pipefail\nDRY_RUN={1 if dry else 0}\n" + _helpers()
              + "".join(_fn(n) for n in ("write_talk_patch", "gateway_token_setup", "put_openclaw_secret",
                                         "openclaw_token_refs", "openclaw_token_copies", "talk_ref_is_ours", "talk_token_is_current"))
              + f'OPENCLAW="{oc}" RUN_HOME="{t}/home" SECRETS="{t}/home/.config/teaport" '
              + f'RUN_USER="{run_user or "$(id -un)"}" GATEWAY_TOKEN="{gateway_token}" FRONTDOOR_HOST=teaport.local '
              + 'PLUGIN_NPM_SPEC=@teaspoon-ai/openclaw-teaport-realtime\n'
              + f"openclaw_token_refs {plugin}\n"
              + 'if [ "$DRY_RUN" != 1 ]; then\n'
              + '  patch="$(mktemp)"; write_talk_patch "$patch" ' + URL + ' "$TALK_TOKEN_FIELDS"\n'
              + '  "$OPENCLAW" config patch --file "$patch"; rm -f "$patch"\n'
              + (f'  echo "copies: $(openclaw_token_copies "{cfg}")"\n' if copies else "")
              + "fi\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("TEAPORT_")}
    if no_chmod:   # what a file is when it is made, with no chmod after
        (t / "bin").mkdir()
        (t / "bin/chmod").write_text("#!/bin/bash\nexit 0\n")
        (t / "bin/chmod").chmod(0o755)
        env["PATH"] = f"{t}/bin:{env['PATH']}"
    p = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                       env={**env, "TMPDIR": str(t)}, stdin=subprocess.DEVNULL)
    read = lambda f: f.read_text().splitlines() if f.exists() else []
    try:
        config = json.loads(cfg.read_text())
    except (OSError, ValueError):
        config = None   # none, or one this stub cannot merge into (JSON5)
    return p.returncode, p.stdout + p.stderr, read(calls), config


def _files(t):
    s = t / "home/.config/teaport"
    return s / "openclaw_token", s / "openclaw-talk-token"


def _private(f):
    st = f.stat()
    return not f.is_symlink() and st.st_mode & 0o777 == 0o600 and st.st_nlink == 1


def _assert_refs(t, cfg, gw=GW, talk=TALK):
    gwfile, talkfile = _files(t)
    assert gwfile.read_text() == gw + "\n" and talkfile.read_text() == talk + "\n"
    assert _private(gwfile) and _private(talkfile)
    assert oct((t / "home/.config/teaport").stat().st_mode & 0o777) == "0o700"
    assert cfg["gateway"]["auth"] == {"mode": "token", "token": GW_REF}, cfg["gateway"]
    assert cfg["talk"]["realtime"]["providers"]["teaport"] == {"url": URL, "apiKey": TALK_REF}, cfg["talk"]
    assert cfg["secrets"]["providers"] == {
        "teaport-gateway-token": {"source": "file", "path": str(gwfile), "mode": "singleValue"},
        "teaport-talk-token": {"source": "file", "path": str(talkfile), "mode": "singleValue"}}
    # Neither token anywhere in openclaw.json, and no temporary file left.
    raw = (t / "home/.openclaw/openclaw.json").read_text()
    assert gw not in raw and talk not in raw, raw
    assert not [f for f in t.rglob("*") if f.name.startswith("tmp") or f.name.endswith(".tmp")]


def _assert_plain(cfg):
    assert cfg["gateway"] == legacy()["gateway"] and "secrets" not in cfg, cfg
    assert cfg["talk"]["realtime"]["providers"]["teaport"] == {"url": URL, "token": TALK}, cfg["talk"]


def test_a_new_install_writes_both_tokens_as_file_references():
    # Onboarding leaves the gateway token plain text; it moves to the brain's file.
    t = _box(onboarded())
    rc, log, calls, cfg = _run(t)
    assert rc == 0 and "warn:" not in log, log
    _assert_refs(t, cfg)
    assert "a file reference in openclaw.json (the brain reads it too)" in log, log
    # One patch for the references and their providers, one for Talk: never a token in argv.
    assert [c for c in calls if c.startswith("config patch")] and not [c for c in calls if GW in c or TALK in c]


def test_a_plain_text_box_is_moved_to_references():
    # An installer from before #544: both tokens plain, the talk provider's in `token`.
    t = _box(legacy())
    rc, log, calls, cfg = _run(t)
    assert rc == 0 and "warn:" not in log, log
    _assert_refs(t, cfg)   # `token` is gone, apiKey is the reference
    # The brain's file from an earlier install (written without a newline) is brought in line.
    t = _box(legacy())
    gwfile, _ = _files(t)
    gwfile.parent.mkdir(parents=True)
    gwfile.write_text(GW)
    gwfile.chmod(0o644)
    rc, log, calls, cfg = _run(t)
    assert rc == 0, log
    _assert_refs(t, cfg)


def test_a_rerun_changes_nothing():
    t = _box(legacy())
    _run(t)
    before = [(f.read_text(), f.stat().st_mode) for f in _files(t)]
    cfg1 = json.loads((t / "home/.openclaw/openclaw.json").read_text())
    for _ in range(2):
        rc, log, calls, cfg = _run(t)
        assert rc == 0 and "warn:" not in log, log
        assert cfg == cfg1
        assert [(f.read_text(), f.stat().st_mode) for f in _files(t)] == before
        assert f"OpenClaw's gateway token: {_files(t)[0]}" in log, log
    _assert_refs(t, cfg)
    # A new GATEWAY_TOKEN (brain.env's was blank, #477) reaches the Talk file.
    rc, log, calls, cfg = _run(t, gateway_token="synthetic-talk-token-0003")
    assert _files(t)[1].read_text() == "synthetic-talk-token-0003\n"
    _assert_refs(t, cfg, talk="synthetic-talk-token-0003")


def test_no_token_file_is_ever_empty():
    # Ours, its file empty or gone (a hand edit, a restore): a new token, said, never an empty
    # file, which would keep the gateway from starting.
    for setup in ("empty", "blank", "gone"):
        t = _box(legacy())
        _run(t)
        gwfile, _ = _files(t)
        if setup == "gone":
            gwfile.unlink()
        else:
            gwfile.write_text("" if setup == "empty" else "  \n\n")
        rc, log, calls, cfg = _run(t)
        assert rc == 0 and "missing or empty: it gets a new token" in log, (setup, log)
        tok = gwfile.read_text().strip()
        assert len(tok) == 48 and tok != GW, (setup, tok)
        _assert_refs(t, cfg, gw=tok)
    # No token at all yet (token auth): one is made, as `gateway install` would have.
    for cfg0 in (onboarded(token=None), onboarded(token=""), {"gateway": {}}, {}):
        t = _box(cfg0)
        rc, log, calls, cfg = _run(t)
        assert rc == 0 and "warn:" not in log, (cfg0, log)
        tok = _files(t)[0].read_text().strip()
        assert len(tok) == 48, tok
        assert cfg["gateway"]["auth"]["token"] == GW_REF
        assert "a new one in" in log, log
    # And the writer itself refuses an empty value, leaving the file there as it was.
    t = pathlib.Path(tempdir())
    f = t / "tok"
    f.write_text("old\n")
    script = "set -euo pipefail\n" + _fn("put_openclaw_secret") + f'RUN_USER="$(id -un)"\nput_openclaw_secret "{f}" "" || echo "rc=$?"\n'
    p = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert p.stdout.strip() == "rc=1" and f.read_text() == "old\n", p.stdout + p.stderr
    # A file that would not be the gateway user's is taken away again (2): OpenClaw refuses it.
    f = t / "tok2"
    script = "set -euo pipefail\n" + _fn("put_openclaw_secret") + f'RUN_USER=someone-else\nput_openclaw_secret "{f}" "v" || echo "rc=$?"\n'
    p = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert p.stdout.strip() == "rc=2" and not f.exists(), p.stdout + p.stderr
    # An empty GATEWAY_TOKEN never makes an empty Talk file (resolve_gateway_token never
    # leaves one; this is the second guard).
    t = _box(onboarded())
    rc, log, calls, cfg = _run(t, gateway_token="")
    assert not _files(t)[1].exists() and "the Talk token stays plain text" in log, log


def test_a_gateway_token_the_owner_set_up_stays():
    # Another reference, ${VAR}, password auth, an unreadable config: left as they are.
    theirs = [
        (onboarded(token={"source": "env", "provider": "default", "id": "OPENCLAW_GATEWAY_TOKEN"}), "reference the owner set"),
        (onboarded(token={"source": "file", "provider": "vault", "id": "value"}), "reference the owner set"),
        (onboarded(token="${OPENCLAW_GATEWAY_TOKEN}"), "from the environment"),
        ({"gateway": {"auth": {"mode": "password", "password": "synthetic-pw"}}}, "signs in with password"),
        ("{ gateway: { auth: { token: 'json5' } } }", "does not parse"),
    ]
    for cfg0, why in theirs:
        t = _box(cfg0)
        rc, log, calls, cfg = _run(t)
        assert why in log, (cfg0, log)
        if isinstance(cfg0, dict):   # (the stub's own merge cannot read JSON5)
            assert rc == 0, log
            assert cfg["gateway"] == cfg0["gateway"], (cfg0, cfg)
            assert "teaport-gateway-token" not in cfg.get("secrets", {}).get("providers", {})
            # The Talk token is ours whatever the gateway's is.
            assert cfg["talk"]["realtime"]["providers"]["teaport"]["apiKey"] == TALK_REF
        assert not _files(t)[0].exists()
        assert "no gateway token for the brain" in log, log
    # A brain file the operator wrote by hand stays, and is not complained of.
    t = _box(theirs[0][0])
    gwfile, _ = _files(t)
    gwfile.parent.mkdir(parents=True)
    gwfile.write_text("synthetic-operator-token\n")
    rc, log, calls, cfg = _run(t)
    assert gwfile.read_text() == "synthetic-operator-token\n" and "no gateway token" not in log, log


def test_a_run_for_another_user_changes_nothing_and_still_gives_the_brain_its_token():
    # Files root left would not be the gateway user's, which OpenClaw refuses.
    t = _box(legacy())
    rc, log, calls, cfg = _run(t, run_user="someone-else")
    assert rc == 0 and "OpenClaw reads only the gateway user's own" in log, log
    _assert_plain(cfg)   # plain text as it was, the Talk token the plain one it had
    gwfile, talkfile = _files(t)
    assert gwfile.read_text() == GW and not talkfile.exists()
    assert gwfile.stat().st_mode & 0o777 == 0o600, oct(gwfile.stat().st_mode)
    # A config with no Talk entry yet (a first install run this way) gets the plain token, as
    # before #544, never an entry with none; so does a token from before GATEWAY_TOKEN was
    # made again.
    t = _box(onboarded())
    rc, log, calls, cfg = _run(t, run_user="someone-else")
    assert cfg["talk"]["realtime"]["providers"]["teaport"] == {"url": URL, "token": TALK}, cfg["talk"]
    t = _box(legacy())
    rc, log, calls, cfg = _run(t, run_user="someone-else", gateway_token="synthetic-talk-token-0006")
    assert cfg["talk"]["realtime"]["providers"]["teaport"] == {"url": URL, "token": "synthetic-talk-token-0006"}
    # No gateway token at all: the brain has none, and that is said.
    t = _box(onboarded(token=None))
    rc, log, calls, cfg = _run(t, run_user="someone-else")
    assert rc == 0 and "no gateway token for the brain" in log and not _files(t)[0].exists(), log
    # Private from the moment it is made, not only after a chmod.
    t = _box(legacy())
    rc, log, calls, cfg = _run(t, run_user="someone-else", no_chmod=True)
    assert _files(t)[0].stat().st_mode & 0o077 == 0, oct(_files(t)[0].stat().st_mode)
    # On a box that has the references already, its Talk file holding GATEWAY_TOKEN: they
    # stay, and no plain token comes back.
    t = _box(legacy())
    _run(t)
    before = json.loads((t / "home/.openclaw/openclaw.json").read_text())
    rc, log, calls, cfg = _run(t, run_user="someone-else")
    assert rc == 0 and "OpenClaw reads only the gateway user's own" in log, log
    assert cfg["gateway"] == before["gateway"] and cfg["secrets"] == before["secrets"]
    assert cfg["talk"]["realtime"]["providers"]["teaport"] == {"url": URL, "apiKey": TALK_REF}, cfg["talk"]
    raw = (t / "home/.openclaw/openclaw.json").read_text()
    assert TALK not in raw and GW not in raw
    # The same box after GATEWAY_TOKEN was made again: the file holds the old one, which the
    # brain refuses, so the new one goes in as text and the reference goes (no file is written).
    rc, log, calls, cfg = _run(t, run_user="someone-else", gateway_token="synthetic-talk-token-0004")
    assert cfg["talk"]["realtime"]["providers"]["teaport"] == {"url": URL, "token": "synthetic-talk-token-0004"}, cfg["talk"]
    assert cfg["gateway"] == before["gateway"] and _files(t)[1].read_text() == TALK + "\n"
    # With the npm plugin, which cannot read the reference: the plain token, the reference gone.
    t = _box(legacy())
    _run(t)
    rc, log, calls, cfg = _run(t, run_user="someone-else", plugin="npm")
    assert cfg["talk"]["realtime"]["providers"]["teaport"] == {"url": URL, "token": TALK}, cfg["talk"]
    # An owner's own reference beside a stale plain token: both replaced by the current
    # token, since the plugin reads apiKey first.
    own = legacy()
    own["talk"]["realtime"]["providers"]["teaport"]["apiKey"] = {"source": "file", "provider": "vault", "id": "value"}
    t = _box(own)
    rc, log, calls, cfg = _run(t, run_user="someone-else", gateway_token="synthetic-talk-token-0007")
    assert cfg["talk"]["realtime"]["providers"]["teaport"] == {"url": URL, "token": "synthetic-talk-token-0007"}, cfg["talk"]
    # Even beside the current plain token, and with the installer's file holding the current
    # token from an earlier run: an owner's reference is not the installer's, so it goes.
    t = _box(own)
    _files(t)[1].parent.mkdir(parents=True)
    _files(t)[1].write_text(TALK + "\n")
    rc, log, calls, cfg = _run(t, run_user="someone-else")
    assert cfg["talk"]["realtime"]["providers"]["teaport"] == {"url": URL, "token": TALK}, cfg["talk"]
    # No GATEWAY_TOKEN is never a current token, whatever the config and the file hold.
    t = pathlib.Path(tempdir())
    (t / "tok").write_text("")
    script = ("set -euo pipefail\n" + _helpers() + _fn("talk_token_is_current") + "GATEWAY_TOKEN=\n"
              + f"talk_token_is_current \"{t}/tok\" local <<< '{json.dumps({'talk': {'realtime': {'providers': {'teaport': {'url': URL, 'token': ''}}}}})}'"
              + ' && echo current || echo stale\n')
    p = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert p.stdout.strip() == "stale", p.stdout + p.stderr


def test_a_failed_patch_leaves_the_tokens_working():
    # The config keeps its plain tokens; the brain's file holds the gateway's token all the
    # same, and the talk patch writes the plain one.
    t = _box(legacy())
    rc, log, calls, cfg = _run(t, fail=("config patch",))
    assert "OpenClaw's tokens stay as they were" in log, log
    _assert_plain(cfg)
    assert _files(t)[0].read_text() == GW + "\n"
    # Only the references' patch refused: the talk patch that follows keeps the plain token,
    # never a reference to a provider OpenClaw does not have.
    t = _box(legacy())
    rc, log, calls, cfg = _run(t, refuse_refs=True)
    assert rc == 0 and "OpenClaw's tokens stay as they were" in log, log
    _assert_plain(cfg)
    # A token made for a config with none is not left behind for a gateway that never got it.
    t = _box(onboarded(token=None))
    rc, log, calls, cfg = _run(t, fail=("config patch",))
    assert not _files(t)[0].exists(), log


def test_openclaws_copies_of_its_config_lose_the_plain_tokens_too():
    # Each OpenClaw config write keeps the file before it (openclaw.json.bak, .bak.1-4,
    # .pre-update, ...): after the move they hold the plain tokens, which the agent can read.
    t = _box(legacy())
    oc = t / "home/.openclaw"
    for name in ("openclaw.json.bak", "openclaw.json.bak.4", "openclaw.json.pre-update"):
        (oc / name).write_text(json.dumps(legacy()))
    (oc / "openclaw.json.bak.1").write_text(json.dumps(onboarded()))   # before the talk provider
    (oc / "openclaw.json.bak.2").write_text("{ json5: 'not for us' }")
    (oc / "openclaw.json.bak.3").symlink_to(oc / "openclaw.json.pre-update")
    # OpenClaw checks .last-good against a recorded hash: never touched.
    (oc / "openclaw.json.last-good").write_text(json.dumps(legacy()))
    (oc / "other.json").write_text(json.dumps(legacy()))                 # not a copy of it
    rc, log, calls, cfg = _run(t, copies=True)
    assert rc == 0 and "copies: 4" in log, log
    for name in ("openclaw.json.bak", "openclaw.json.bak.4", "openclaw.json.pre-update"):
        c = json.loads((oc / name).read_text())
        assert c["gateway"]["auth"]["token"] == GW_REF and c["talk"]["realtime"]["providers"]["teaport"] == {
            "url": URL, "apiKey": TALK_REF}, (name, c)
        # A working restore point: the references' providers come with them.
        assert c["secrets"]["providers"] == cfg["secrets"]["providers"], c
        assert (oc / name).stat().st_mode & 0o777 == 0o600
    c = json.loads((oc / "openclaw.json.bak.1").read_text())
    assert c["gateway"]["auth"]["token"] == GW_REF and "talk" not in c
    assert list(c["secrets"]["providers"]) == ["teaport-gateway-token"], c
    assert (oc / "openclaw.json.bak.2").read_text() == "{ json5: 'not for us' }"
    assert (oc / "openclaw.json.bak.3").is_symlink()
    assert json.loads((oc / "other.json").read_text()) == legacy()
    assert json.loads((oc / "openclaw.json.last-good").read_text()) == legacy()
    for f in oc.glob("openclaw.json*"):
        if f.name.endswith(".last-good"):
            continue
        assert GW not in f.read_text() and TALK not in f.read_text(), f
    assert not list(oc.glob("*teaport-tmp*"))
    rc, log, calls, cfg = _run(t, copies=True)   # nothing left to do
    assert rc == 0 and "copies: 0" in log, log
    # A gateway token the owner keeps is theirs in the copies too; the Talk one is still ours.
    own = onboarded(token="${OPENCLAW_GATEWAY_TOKEN}")
    t = _box(own)
    (t / "home/.openclaw/openclaw.json.bak").write_text(json.dumps(
        own | {"talk": legacy()["talk"]}))
    rc, log, calls, cfg = _run(t, copies=True)
    c = json.loads((t / "home/.openclaw/openclaw.json.bak").read_text())
    assert c["gateway"] == own["gateway"] and c["talk"]["realtime"]["providers"]["teaport"]["apiKey"] == TALK_REF
    assert list(c["secrets"]["providers"]) == ["teaport-talk-token"], c
    # Nothing moved (another user's run): the copies stay as they are.
    t = _box(legacy())
    (t / "home/.openclaw/openclaw.json.bak").write_text(json.dumps(legacy()))
    rc, log, calls, cfg = _run(t, copies=True, run_user="someone-else")
    assert "copies: 0" in log and json.loads((t / "home/.openclaw/openclaw.json.bak").read_text()) == legacy()


def test_with_the_npm_plugin_the_talk_token_stays_plain():
    # The published plugin may read only `token`: the Talk token stays plain text, said; the
    # gateway's moves all the same.
    t = _box(legacy())
    rc, log, calls, cfg = _run(t, plugin="npm")
    assert rc == 0 and "the Talk token stays plain text" in log and "0.1.1 or later" in log, log
    assert cfg["gateway"]["auth"]["token"] == GW_REF
    assert cfg["talk"]["realtime"]["providers"]["teaport"] == {"url": URL, "token": TALK}
    assert list(cfg["secrets"]["providers"]) == ["teaport-gateway-token"]
    assert not _files(t)[1].exists()
    # A box an earlier run gave the reference: it goes, so the plain token is the only one.
    t = _box(legacy())
    _run(t)
    rc, log, calls, cfg = _run(t, plugin="npm", gateway_token="synthetic-talk-token-0005")
    assert cfg["talk"]["realtime"]["providers"]["teaport"] == {"url": URL, "token": "synthetic-talk-token-0005"}, cfg["talk"]
    assert cfg["gateway"]["auth"]["token"] == GW_REF
    # Only this installer's reference goes: one the owner set (another provider) stays.
    own = legacy()
    own["talk"]["realtime"]["providers"]["teaport"]["apiKey"] = {"source": "file", "provider": "vault", "id": "value"}
    t = _box(own)
    rc, log, calls, cfg = _run(t, plugin="npm")
    assert cfg["talk"]["realtime"]["providers"]["teaport"]["apiKey"] == {"source": "file", "provider": "vault", "id": "value"}
    rc, log, calls, cfg = _run(t, plugin="npm", dry=True)
    assert "openclaw-talk-token" not in log and "apiKey" not in log, log


def test_a_talk_file_that_cannot_be_written_leaves_no_dangling_reference():
    # The talk patch must never refer to a provider OpenClaw was not given.
    t = _box(legacy())
    _files(t)[1].mkdir(parents=True)   # a directory where the file goes
    rc, log, calls, cfg = _run(t)
    assert rc == 0 and "could not write" in log and "the Talk token stays plain text" in log, log
    prov = cfg["talk"]["realtime"]["providers"]["teaport"]
    assert prov == {"url": URL, "token": TALK}, prov
    assert "teaport-talk-token" not in cfg["secrets"]["providers"]
    assert cfg["gateway"]["auth"]["token"] == GW_REF   # the gateway's moves all the same


def test_the_talk_patch_takes_the_token_fields_it_is_given():
    t = pathlib.Path(tempdir())
    out = t / "patch.json"
    for fields, want in (("", {"url": URL, "token": "tok"}), ("-", {"url": URL}),
                         ('"token": null, "apiKey": {"source": "file", "provider": "teaport-talk-token", "id": "value"}',
                          {"url": URL, "token": None, "apiKey": TALK_REF})):
        script = ("set -euo pipefail\nGATEWAY_TOKEN=tok FRONTDOOR_HOST=teaport.local\n"
                  + _fn("write_talk_patch") + f"write_talk_patch \"{out}\" {URL} '{fields}'\n")
        subprocess.run(["bash", "-c", script], check=True)
        assert json.loads(out.read_text())["talk"]["realtime"]["providers"]["teaport"] == want


def test_a_dry_run_writes_nothing():
    t = _box(legacy())
    rc, log, calls, cfg = _run(t, dry=True)
    assert rc == 0 and calls == [] and cfg == legacy(), (log, calls)
    assert not (t / "home/.config/teaport").exists()
    assert "[dry-run] write" in log and "file references" in log, log
    assert GW not in log and TALK not in log


def test_the_installer_wires_it_in_once():
    text = INSTALL.read_text()
    body = _fn("agent_openclaw")
    # Before the talk patch, which takes its fields, and before the gateway starts.
    assert body.index("openclaw_token_refs") < body.index('write_talk_patch "$patch" "$brain_ws" "$TALK_TOKEN_FIELDS"')
    assert body.index("openclaw_token_refs") < body.index("gateway install")
    # The reference for the Talk token only with this checkout's plugin (plugin_tgz).
    assert 'openclaw_token_refs "$([ -n "$tgz" ] && echo local || echo npm)"' in body
    assert body.index('tgz="$(plugin_tgz)"') < body.index("openclaw_token_refs")
    pkg = json.loads((INSTALL.parent / "plugin/package.json").read_text())
    assert pkg["version"] != "0.1.0", "the published 0.1.0 reads only `token`"
    # The copies after the talk patch, the last write that keeps a plain token.
    talk = body.index('write_talk_patch "$patch" "$brain_ws" "$TALK_TOKEN_FIELDS"')
    assert talk < body.index("openclaw_token_copies") < body.index("gateway install")
    # openclaw.json is no longer where the brain's copy comes from.
    assert 'get("token","")' not in text and "auth\",{}).get(\"token\"" not in text
    # The sandbox keeps writing its own plain token.
    assert 'write_talk_patch "$patch" "$brain_ws"\n' in _fn("agent_nemoclaw")
    assert "openclaw_secrets_audit" in _fn("phase_verify")
    # openclaw dashboard prints no token for a gateway whose token is a reference: the
    # footer's hint for a host OpenClaw names the token's file instead.
    footer = _fn("usage_footer")
    assert footer.count("dashboard --no-open") == 1 and "exec -- openclaw dashboard --no-open" in footer
    assert '/#token=<token>, the token in %s' in footer


SHARED_KEY = {"code": "PLAINTEXT_FOUND", "severity": "warn", "file": "/h/.openclaw/state/openclaw.sqlite",
              "jsonPath": "profiles.openrouter:manual.key", "message": "Auth profile API key is stored as plaintext.",
              "provider": "openrouter", "profileId": "openrouter:manual"}
MEMORY_KEY = {"code": "PLAINTEXT_FOUND", "severity": "warn", "file": "/h/.openclaw/openclaw.json",
              "jsonPath": "memory.search.remote.apiKey", "message": "memory.search.remote.apiKey is stored as plaintext.",
              "provider": None}
OTHER = {"code": "PLAINTEXT_FOUND", "severity": "warn", "file": "/h/.openclaw/openclaw.json",
         "jsonPath": "channels.discord.token", "message": "channels.discord.token is stored as plaintext."}


def _footer(cfg, secrets_token=None):
    """usage_footer for a host OpenClaw, its token file absent unless given: the output."""
    t = _box(cfg)
    sec = t / "home/.config/teaport"
    if secrets_token is not None:
        sec.mkdir(parents=True)
        (sec / "openclaw_token").write_text(secrets_token)
    script = ("set -euo pipefail\n" + _helpers() + _fn("gateway_token_setup") + _fn("usage_footer")
              + 'openclaw_spec() { echo openclaw; }\n'
              + f'DRY_RUN=0 AGENT_MODE=openclaw FRONTDOOR_HOST=teaport.local TLS_CERT= SECRETS="{sec}" '
              + f'RUN_HOME="{t}/home" RUN_USER=someone FRONTDOOR_CA_NAME=x BRAIN_PORT=7861 NEMOCLAW= SANDBOX=\n'
              + "usage_footer\n")
    p = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    return p.stdout + p.stderr


def test_the_footers_hint_follows_where_the_token_is():
    ref = onboarded(token=GW_REF)
    out = _footer(ref)   # the file is gone: the gateway does not start, and that is said
    assert "the token in" in out and "the gateway does not start" in out, out
    out = _footer(onboarded(token="${OPENCLAW_GATEWAY_TOKEN}"))   # the owner's own
    assert "with the token the gateway signs in with" in out and "does not start" not in out, out
    out = _footer(ref, secrets_token=GW)
    assert f"#token={GW}" in out, out


def _audit(rc, findings=None, said=None, secs=None, sleep=0):
    """openclaw_secrets_audit against a stub: its JSON answer (`findings`, or `said`
    verbatim) and exit code. (log, calls)."""
    t = pathlib.Path(tempdir())
    if said is None:
        said = json.dumps({"version": 1, "status": "findings" if findings else "clean", "findings": findings or []})
    (t / "answer").write_text(said)
    oc = t / "openclaw"
    oc.write_text(f'#!/bin/bash\necho "$*" >> "{t}/calls"\ncat > "{t}/stdin"\n' + (f"sleep {sleep}\n" if sleep else "")
                  + f'cat "{t}/answer"\nexit {rc}\n')
    oc.chmod(0o755)
    script = ("set -euo pipefail\n" + _helpers() + "OPENCLAW_AUDIT_SECS=120\n" + _fn("openclaw_secrets_audit")
              + f'OPENCLAW="{oc}"' + (f" OPENCLAW_AUDIT_SECS={secs}" if secs else "")
              + '\nopenclaw_secrets_audit\necho "rc=$?"\n')
    # Something on the installer's stdin: the audit must not read it (</dev/null).
    p = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env={**os.environ, "TMPDIR": str(t)},
                       input="installer's stdin\n")
    assert (t / "stdin").read_text() == "", "the audit read the installer's stdin"
    return p.stdout + p.stderr, (t / "calls").read_text().splitlines()


def test_verify_runs_openclaws_secrets_audit_and_only_warns():
    log, calls = _audit(0)
    assert calls == ["secrets audit --check --json"] and "secrets audit: clean" in log and "rc=0" in log, log
    log, calls = _audit(1, [OTHER])
    assert "rc=0" in log and "warn:" in log and "channels.discord.token" in log, log
    # An answer that is not JSON is a warning too.
    log, calls = _audit(1, said="Error: something broke")
    assert "rc=0" in log and "could not be read" in log, log


def test_the_shared_openrouter_key_is_said_not_warned():
    # With TEAPORT_AGENT_SHARES_KEY on (the default), OpenClaw keeps the brain's key in plain
    # text in its auth store: every default box has this one finding.
    log, calls = _audit(1, [SHARED_KEY])
    assert "warn:" not in log and "rc=0" in log, log
    assert "OpenRouter key in OpenClaw's own auth store is plain text there" in log, log
    # Beside another finding: the other is warned, the key only said.
    log, calls = _audit(1, [SHARED_KEY, OTHER])
    assert "warn:" in log and "channels.discord.token" in log and "openrouter:manual" not in log, log
    # Only an OpenRouter api-key profile counts: another provider's key is warned, as is a
    # profile named like one for another provider, an OpenRouter key in openclaw.json, and
    # any other finding on the shared key's profile.
    for other in (dict(SHARED_KEY, provider="anthropic", jsonPath="profiles.anthropic:manual.key"),
                  dict(SHARED_KEY, provider="custom"),
                  dict(SHARED_KEY, file="/h/.openclaw/openclaw.json", jsonPath="models.providers.openrouter.apiKey"),
                  dict(SHARED_KEY, code="REF_UNRESOLVED")):
        log, calls = _audit(1, [other])
        assert "warn:" in log, (other, log)


def test_memory_searchs_key_is_said_not_warned():
    # openclaw_memory_embeddings writes the brain's key as memory.search.remote.apiKey in
    # openclaw.json: every box with memory embeddings has this finding.
    log, calls = _audit(1, [MEMORY_KEY])
    assert "warn:" not in log and "rc=0" in log, log
    assert "memory.search.remote.apiKey, the brain's key) is plain text in openclaw.json" in log, log
    assert "auth store" not in log, log
    log, calls = _audit(1, [MEMORY_KEY, SHARED_KEY])
    assert "warn:" not in log and "auth store" in log and "memory.search.remote.apiKey" in log, log
    # Only that path, only in openclaw.json; any other key there warns, OpenRouter's included.
    for other in (dict(MEMORY_KEY, file="/h/.openclaw/.env"),
                  dict(MEMORY_KEY, jsonPath="agents.entries.main.memory.search.remote.apiKey"),
                  dict(MEMORY_KEY, jsonPath="models.providers.openrouter.apiKey", provider="openrouter"),
                  dict(MEMORY_KEY, code="REF_UNRESOLVED"),
                  dict(SHARED_KEY, jsonPath="profiles.openrouter:manual.token")):
        log, calls = _audit(1, [other])
        assert "warn:" in log, (other, log)


def test_an_audit_that_fails_with_no_finding_warns():
    log, calls = _audit(1, [])
    assert "failed with no finding" in log and "rc=0" in log, log


def test_the_audit_is_bounded_in_time():
    assert "OPENCLAW_AUDIT_SECS=120" in INSTALL.read_text().splitlines()
    log, calls = _audit(0, secs=1, sleep=30)
    assert "did not finish in 1 s" in log and "rc=0" in log, log
    # Killed after its grace (timeout's 137) is the same.
    log, calls = _audit(137)
    assert "did not finish in 120 s" in log and "rc=0" in log, log


if __name__ == "__main__":
    appliance.run_tests([fn for name, fn in list(globals().items()) if name.startswith("test_")])
