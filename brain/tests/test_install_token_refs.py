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
import os
cfg, patch = sys.argv[1:3]
os.makedirs(os.path.dirname(cfg), exist_ok=True)
c = json.load(open(cfg)) if os.path.exists(cfg) else {}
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
                                     "TALK_TOKEN_NAME=", "TALK_TOKEN_FIELDS=", "SEARCH_KEY_SECRET=")))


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
         no_chmod=False, brain_env=""):
    """agent_openclaw's part for the tokens against a stub openclaw on box t: the token refs,
    then the talk patch with what they leave for it. (rc, log, calls, config or None). The
    stub's `config patch` writes $HOME's openclaw.json, as OpenClaw's does: a run for another
    user (run_user) has a HOME of its own, t/roothome, as root's run does."""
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
                  + f'if [ "$1 $2" = "config patch" ]; then python3 "{t}/merge.py" "$HOME/.openclaw/openclaw.json" "$4" || exit 1; fi\n'
                  "exit 0\n")
    oc.chmod(0o755)
    script = (f"set -euo pipefail\nDRY_RUN={1 if dry else 0}\n" + _helpers()
              + "".join(_fn(n) for n in ("write_talk_patch", "gateway_token_setup", "put_openclaw_secret",
                                         "openclaw_token_refs", "openclaw_token_copies", "talk_ref_is_ours",
                                         "read_env_file", "env_value"))
              + f'OPENCLAW="{oc}" RUN_HOME="{t}/home" SECRETS="{t}/home/.config/teaport" ETC="{t}/etc" '
              + f'RUN_USER="{run_user or "$(id -un)"}" GATEWAY_TOKEN="{gateway_token}" FRONTDOOR_HOST=teaport.local '
              + 'PLUGIN_NPM_SPEC=@teaspoon-ai/openclaw-teaport-realtime\n'
              + f"openclaw_token_refs {plugin}\n"
              + 'if [ "$DRY_RUN" != 1 ]; then\n'
              + '  patch="$(mktemp)"; write_talk_patch "$patch" ' + URL + ' "$TALK_TOKEN_FIELDS"\n'
              + '  "$OPENCLAW" config patch --file "$patch"; rm -f "$patch"\n'
              + (f'  echo "copies: $(openclaw_token_copies "{cfg}")"\n' if copies else "")
              + "fi\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("TEAPORT_")}
    env["HOME"] = str(t / ("roothome" if run_user else "home"))
    (t / "etc").mkdir(exist_ok=True)
    (t / "etc/brain.env").write_text(brain_env)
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
    # A new token with brain.env's OPENCLAW_GATEWAY_TOKEN set, which the brain takes first:
    # said, since the brain would keep the old one.
    t = _box(onboarded(token=None))
    rc, log, calls, cfg = _run(t, brain_env="OPENCLAW_GATEWAY_TOKEN=synthetic-old-0001\n")
    assert "brain.env sets OPENCLAW_GATEWAY_TOKEN" in log, log
    rc, log, calls, cfg = _run(_box(onboarded(token=None)), brain_env="OPENCLAW_GATEWAY_TOKEN=\n")
    assert "brain.env sets" not in log, log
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


def test_a_run_for_another_user_changes_no_token():
    # Its files would be root's, which OpenClaw refuses, and its `openclaw config patch`
    # writes root's HOME, never the run user's openclaw.json: so no token, file or Talk
    # field changes, whatever the box has, and the run says how to move them.
    t = _box(legacy())
    _run(t)
    migrated = t
    for t in (_box(legacy()), _box(onboarded()), _box(onboarded(token=None)), migrated):
        before = (t / "home/.openclaw/openclaw.json").read_text()
        files = {f: f.read_bytes() for f in _files(t) if f.exists()}
        rc, log, calls, cfg = _run(t, run_user="someone-else", gateway_token="synthetic-talk-token-0006",
                                   plugin="npm" if t is migrated else "local")
        assert rc == 0 and f"run the installer as someone-else to move them" in log, log
        assert (t / "home/.openclaw/openclaw.json").read_text() == before
        assert {f: f.read_bytes() for f in _files(t) if f.exists()} == files
        # What its talk patch reached (root's own config) carries no token field at all.
        root = json.loads((t / "roothome/.openclaw/openclaw.json").read_text())
        assert root["talk"]["realtime"]["providers"]["teaport"] == {"url": URL}, root
    # A run as the user writes the user's config, never root's.
    t = _box(legacy())
    _run(t)
    assert not (t / "roothome").exists()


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
    # .last-good with the plain tokens: deleted (OpenClaw checks it against a recorded hash,
    # so it is not rewritten; it writes a fresh one at the gateway's next healthy start).
    (oc / "openclaw.json.last-good").write_text(json.dumps(legacy()))
    (oc / "other.json").write_text(json.dumps(legacy()))                 # not a copy of it
    rc, log, calls, cfg = _run(t, copies=True)
    assert rc == 0 and "copies: 5" in log, log
    assert not (oc / "openclaw.json.last-good").exists()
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
    for f in oc.glob("openclaw.json*"):
        assert GW not in f.read_text() and TALK not in f.read_text(), f
    assert not list(oc.glob("*teaport-tmp*"))
    rc, log, calls, cfg = _run(t, copies=True)   # nothing left to do
    assert rc == 0 and "copies: 0" in log, log
    # A .last-good OpenClaw wrote with the references stays as it is.
    good = json.dumps(cfg)
    (oc / "openclaw.json.last-good").write_text(good)
    rc, log, calls, cfg = _run(t, copies=True)
    assert "copies: 0" in log and (oc / "openclaw.json.last-good").read_text() == good, log
    # A gateway token the owner keeps is theirs in the copies too; the Talk one is still ours.
    own = onboarded(token="${OPENCLAW_GATEWAY_TOKEN}")
    t = _box(own)
    (t / "home/.openclaw/openclaw.json.bak").write_text(json.dumps(
        own | {"talk": legacy()["talk"]}))
    rc, log, calls, cfg = _run(t, copies=True)
    c = json.loads((t / "home/.openclaw/openclaw.json.bak").read_text())
    assert c["gateway"] == own["gateway"] and c["talk"]["realtime"]["providers"]["teaport"]["apiKey"] == TALK_REF
    assert list(c["secrets"]["providers"]) == ["teaport-talk-token"], c
    # Its .last-good: deleted for the plain Talk token, ours to move, and kept once it holds
    # only the Talk reference beside the owner's gateway token (a ${VAR} string is theirs).
    good = t / "home/.openclaw/openclaw.json.last-good"
    good.write_text(json.dumps(own | {"talk": legacy()["talk"]}))
    rc, log, calls, cfg = _run(t, copies=True)
    assert "copies: 1" in log and not good.exists(), log
    good.write_text(json.dumps(cfg))
    rc, log, calls, cfg = _run(t, copies=True)
    assert "copies: 0" in log and good.exists(), log
    # A run with the npm plugin keeps the Talk token plain: a healthy .last-good (the
    # gateway's reference, that plain token) holds no plain token of ours, and stays.
    t = _box(legacy())
    rc, log, calls, cfg = _run(t, plugin="npm")
    good = t / "home/.openclaw/openclaw.json.last-good"
    good.write_text(json.dumps(cfg))
    rc, log, calls, cfg = _run(t, plugin="npm", copies=True)
    assert "copies: 0" in log and json.loads(good.read_text()) == cfg, log
    # Nothing moved (another user's run): the copies stay as they are.
    t = _box(legacy())
    (t / "home/.openclaw/openclaw.json.bak").write_text(json.dumps(legacy()))
    rc, log, calls, cfg = _run(t, copies=True, run_user="someone-else")
    assert "copies: 0" in log and json.loads((t / "home/.openclaw/openclaw.json.bak").read_text()) == legacy()
    # Nor on a box an earlier run moved, its copies and .last-good from before then.
    t = _box(legacy())
    _run(t)
    for name in ("openclaw.json.bak", "openclaw.json.last-good"):
        (t / "home/.openclaw" / name).write_text(json.dumps(legacy()))
    rc, log, calls, cfg = _run(t, copies=True, run_user="someone-else")
    assert "copies: 0" in log, log
    for name in ("openclaw.json.bak", "openclaw.json.last-good"):
        assert json.loads((t / "home/.openclaw" / name).read_text()) == legacy(), name


SEARCH_REF = {"source": "file", "provider": "teaport-search-key", "id": "value"}


def merge(a, b):
    """b deep-merged into a copy of a."""
    out = dict(a)
    for k, v in b.items():
        out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def _memory(key, base="https://openrouter.ai/api/v1", provider="openai-compatible"):
    return {"memory": {"search": {"provider": provider, "model": "baai/bge-m3",
                                  "remote": {"baseUrl": base, "apiKey": key}}}}


def test_openclaws_copies_lose_memory_searchs_key_as_text():
    # Memory search's key moved to the search key file (openclaw_memory_embeddings): the
    # copies from before hold it as text, until the copies step takes it out.
    plain = "-".join(("sk", "or", "v1", "synthetic", "memory"))
    entry = {"source": "file", "path": "/h/.config/teaport/openclaw-search-key", "mode": "singleValue"}
    now = merge(legacy(), _memory(SEARCH_REF)) | {"secrets": {"providers": {"teaport-search-key": entry}}}
    t = _box(now)
    oc = t / "home/.openclaw"
    (oc / "openclaw.json.bak").write_text(json.dumps(merge(legacy(), _memory(plain))))
    (oc / "openclaw.json.last-good").write_text(json.dumps(merge(legacy(), _memory(plain))))
    rc, log, calls, cfg = _run(t, copies=True)
    assert rc == 0 and "copies: 2" in log, log
    c = json.loads((oc / "openclaw.json.bak").read_text())
    assert c["memory"]["search"]["remote"]["apiKey"] == SEARCH_REF, c
    assert c["secrets"]["providers"]["teaport-search-key"] == entry, c   # a working restore point
    assert not (oc / "openclaw.json.last-good").exists()
    for f in oc.glob("openclaw.json*"):
        assert plain not in f.read_text(), f
    # The installer took its setting out (the key is not shared): a copy's key as text in
    # its shape goes, setting and all; an owner's own embedding provider's stays.
    t = _box(merge(legacy(), {"memory": {"search": {}}}))
    oc = t / "home/.openclaw"
    (oc / "openclaw.json.bak").write_text(json.dumps(merge(legacy(), _memory(plain))))
    owners = merge(legacy(), _memory(plain, base="https://embed.example.com/v1"))
    (oc / "openclaw.json.bak.1").write_text(json.dumps(owners))
    rc, log, calls, cfg = _run(t, copies=True)
    assert rc == 0 and "copies: 2" in log, log   # both had the tokens as text, too
    assert json.loads((oc / "openclaw.json.bak").read_text())["memory"] == {"search": {}}
    assert json.loads((oc / "openclaw.json.bak.1").read_text())["memory"] == owners["memory"]
    # The owner's own key as text in openclaw.json: theirs, in the copies too.
    t = _box(merge(legacy(), _memory(plain)))
    (t / "home/.openclaw/openclaw.json.bak").write_text(json.dumps(merge(legacy(), _memory(plain))))
    rc, log, calls, cfg = _run(t, copies=True)
    c = json.loads((t / "home/.openclaw/openclaw.json.bak").read_text())
    assert c["memory"]["search"]["remote"]["apiKey"] == plain, c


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


def test_a_talk_file_that_cannot_be_written_takes_an_old_reference_out():
    # An earlier run's reference, its file now a directory: the plain current token, and the
    # reference out of its way (the plugin reads apiKey first).
    t = _box(legacy())
    _run(t)
    f = _files(t)[1]
    f.unlink()
    f.mkdir()
    rc, log, calls, cfg = _run(t, gateway_token="synthetic-talk-token-0008")
    assert "could not write" in log, log
    assert cfg["talk"]["realtime"]["providers"]["teaport"] == {"url": URL, "token": "synthetic-talk-token-0008"}, cfg["talk"]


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
    # The unit's plain token out after the copies, while the gateway is stopped, before its start.
    assert body.index("openclaw_token_copies") < body.index("openclaw_unit_token") < body.index("gateway install")
    assert body.index("openclaw_unit_token") < body.index("cap_openclaw_heap")
    # The copies after the talk patch and memory search's, the last writes that keep a
    # plain token or key (web search's never held one as text).
    talk = body.index('write_talk_patch "$patch" "$brain_ws" "$TALK_TOKEN_FIELDS"')
    memory = body.index("\n  openclaw_memory_embeddings\n")
    assert talk < memory < body.index("openclaw_token_copies") < body.index("gateway install")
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


def _audit(rc, findings=None, said=None, secs=None, sleep=0, run_user=None, unit=None, cfg=None,
           unit_crash=False, state_dir_env=None):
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
    home = t / "home"
    unitfile = home / ".config/systemd/user/openclaw-gateway.service"
    unitfile.parent.mkdir(parents=True)
    unitfile.write_text(unit if unit is not None else "[Service]\nExecStart=/usr/bin/node gw\n")
    (home / ".openclaw").mkdir(parents=True)
    (home / ".openclaw/openclaw.json").write_text(json.dumps(cfg if cfg is not None else onboarded(token=GW_REF)))
    _systemctl(t, unitfile)
    script = ("set -euo pipefail\n" + _helpers() + "OPENCLAW_AUDIT_SECS=120\n" + _fn("openclaw_secrets_audit")
              + _fn("gateway_unit_files") + _fn("gateway_unit_token") + _fn("gateway_token_setup")
              + ("gateway_unit_token() { echo boom >&2; return 3; }\n" if unit_crash else "")
              + f'OPENCLAW="{oc}" RUN_HOME="{home}" RUN_USER="{run_user or "$(id -un)"}"' + (f" OPENCLAW_AUDIT_SECS={secs}" if secs else "")
              + '\nopenclaw_secrets_audit\necho "rc=$?"\n')
    # Something on the installer's stdin: the audit must not read it (</dev/null).
    if state_dir_env:
        sd = home / "oc-state"
        sd.mkdir(parents=True)
        (sd / "gateway.systemd.env").write_text(state_dir_env)
    env = {k: v for k, v in os.environ.items() if k != "OPENCLAW_STATE_DIR"}
    env.update({"TMPDIR": str(t), "PATH": f"{t}/bin:{os.environ['PATH']}"})
    if state_dir_env:
        env["OPENCLAW_STATE_DIR"] = str(home / "oc-state")
    p = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env,
                       input="installer's stdin\n")
    if (t / "calls").exists():
        assert (t / "stdin").read_text() == "", "the audit read the installer's stdin"
    calls = t / "calls"
    return p.stdout + p.stderr, calls.read_text().splitlines() if calls.exists() else []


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


def test_memory_searchs_key_as_text_is_warned():
    # Memory search's key is a reference to the search key file (#546): one as text in
    # openclaw.json is a finding like any other, beside the shared key's or alone.
    log, calls = _audit(1, [MEMORY_KEY])
    assert "warn:" in log and "rc=0" in log and "memory.search.remote.apiKey" in log, log
    log, calls = _audit(1, [MEMORY_KEY, SHARED_KEY])
    assert "warn:" in log and "auth store" in log and "memory.search.remote.apiKey" in log, log
    for other in (dict(MEMORY_KEY, code="REF_UNRESOLVED"), dict(SHARED_KEY, jsonPath="profiles.openrouter:manual.token")):
        log, calls = _audit(1, [other])
        assert "warn:" in log, (other, log)


def test_no_audit_as_root_for_another_user():
    # Its openclaw would audit root's own config, and could say "clean" over the run user's
    # plain tokens: not run, and said.
    log, calls = _audit(0, run_user="someone-else")
    assert calls == [] and "secrets audit was not run" in log and "as someone-else" in log, log
    assert "clean" not in log and "rc=0" in log, log


def test_verify_says_a_token_left_in_the_gateways_unit():
    # OpenClaw's audit never reads the systemd unit, where `gateway install` put the token
    # while it was plain text.
    log, calls = _audit(0, unit=f"[Service]\nEnvironment=OPENCLAW_GATEWAY_TOKEN={GW}\n")
    assert "warn:" in log and "holds OPENCLAW_GATEWAY_TOKEN in plain text" in log, log
    assert GW not in log, log
    log, calls = _audit(0)
    assert "holds OPENCLAW_GATEWAY_TOKEN" not in log and "could not check" not in log, log
    # A line it cannot read safely is said, not passed over.
    log, calls = _audit(0, unit='[Service]\nEnvironment="OPENCLAW_GATEWAY_TOKEN=a\\tb"\n')
    assert "could not check the gateway's service" in log, log
    # A check that crashes is said, never taken as clean.
    log, calls = _audit(0, unit_crash=True)
    assert "could not check the gateway's service" in log and "rc=0" in log, log
    # OpenClaw's state dir, where its gateway.systemd.env is.
    log, calls = _audit(0, state_dir_env=f"OPENCLAW_GATEWAY_TOKEN={GW}\n")
    assert "holds OPENCLAW_GATEWAY_TOKEN in plain text" in log and "oc-state" in log, log
    # With the owner's own ${VAR} token the variable is the gateway's token source: no word.
    log, calls = _audit(0, unit=f"[Service]\nEnvironment=OPENCLAW_GATEWAY_TOKEN={GW}\n",
                        cfg=onboarded(token="${OPENCLAW_GATEWAY_TOKEN}"))
    assert "OPENCLAW_GATEWAY_TOKEN" not in log, log


def _systemctl(t, unitfile, dropins=(), reload_rc=0):
    """A stub systemctl on t/bin: the unit's FragmentPath and DropInPaths, calls recorded."""
    (t / "bin").mkdir(exist_ok=True)
    (t / "bin/systemctl").write_text(
        "#!/bin/bash\n"
        f'echo "systemctl $*" >> "{t}/systemctl.calls"\n'
        f'case "$*" in *FragmentPath*) echo "{unitfile}";; *DropInPaths*) echo "{" ".join(map(str, dropins))}";;'
        f' *daemon-reload*) exit {reload_rc};; esac\n'
        "exit 0\n")
    (t / "bin/systemctl").chmod(0o755)


UNIT = (f"[Unit]\nDescription=OpenClaw Gateway\n\n[Service]\nExecStart=/usr/bin/node /x/openclaw.mjs gateway\n"
        f"Environment=HOME=/h\nEnvironment=OPENCLAW_GATEWAY_TOKEN={GW}\n"
        f'  Environment=PATH=/usr/bin OPENCLAW_GATEWAY_TOKEN={GW} "OPENCLAW_X=a b" OPENCLAW_GATEWAY_TOKEN_X=keep\n'
        "EnvironmentFile=-%h/.openclaw/gateway.systemd.env\nEnvironmentFile=-%h/.config/extra.env\n"
        "EnvironmentFile=/etc/outside.env\n")
UNIT_STRIPPED = ("[Unit]\nDescription=OpenClaw Gateway\n\n[Service]\nExecStart=/usr/bin/node /x/openclaw.mjs gateway\n"
                 'Environment=HOME=/h\n  Environment=PATH=/usr/bin "OPENCLAW_X=a b" OPENCLAW_GATEWAY_TOKEN_X=keep\n'
                 "EnvironmentFile=-%h/.openclaw/gateway.systemd.env\nEnvironmentFile=-%h/.config/extra.env\n"
                 "EnvironmentFile=/etc/outside.env\n")


def _unit_box(cfg=None):
    t = _box(cfg if cfg is not None else onboarded(token=GW_REF))
    home = t / "home"
    unit = home / ".config/systemd/user/openclaw-gateway.service"
    unit.parent.mkdir(parents=True)
    unit.write_text(UNIT)
    unit.chmod(0o664)   # a mode the run's umask (077 in _unit_token) would change
    drop = home / ".config/systemd/user/openclaw-gateway.service.d/teaport.conf"
    drop.parent.mkdir()
    drop.write_text(f"[Service]\nEnvironment=OPENCLAW_GATEWAY_TOKEN={GW}\n")
    bak = home / ".config/systemd/user/openclaw-gateway.service.bak"
    bak.write_text(f"[Service]\nEnvironment=OPENCLAW_GATEWAY_TOKEN={GW}\n")
    (home / ".openclaw").mkdir(parents=True, exist_ok=True)
    (home / ".openclaw/gateway.systemd.env").write_text(f"OPENCLAW_GATEWAY_TOKEN={GW}\nOPENCLAW_Y=1\n")
    (home / ".config/extra.env").write_text(f"export OPENCLAW_GATEWAY_TOKEN={GW}\nOPENCLAW_GATEWAY_TOKEN_X=k\n")
    _systemctl(t, unit)   # the drop-in found beside the unit, not named by the manager
    return t, unit, drop


def _unit_token(t, run_user=None, dry=False, env=None):
    script = (f"set -euo pipefail\numask 077\nDRY_RUN={1 if dry else 0}\n" + _helpers()
              + "".join(_fn(n) for n in ("gateway_token_setup", "gateway_unit_files", "gateway_unit_token",
                                         "openclaw_unit_token"))
              + f'RUN_HOME="{t}/home" RUN_USER="{run_user or "$(id -un)"}"\nopenclaw_unit_token\n')
    e = {k: v for k, v in os.environ.items() if k != "OPENCLAW_STATE_DIR"}
    p = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                       env={**e, "PATH": f"{t}/bin:{os.environ['PATH']}", "HOME": str(t / "home"), **(env or {})})
    calls = t / "systemctl.calls"
    return p.returncode, p.stdout + p.stderr, calls.read_text().splitlines() if calls.exists() else []


def test_the_gateways_unit_loses_a_plain_token_once_it_is_a_reference():
    # `gateway install` wrote OPENCLAW_GATEWAY_TOKEN into the service while the token was
    # plain text; the reference wins over it, so it only leaks the token to the agent.
    t, unit, drop = _unit_box()
    home = t / "home"
    rc, log, calls = _unit_token(t)
    assert rc == 0, log
    assert unit.read_text() == UNIT_STRIPPED, unit.read_text()
    assert unit.stat().st_mode & 0o777 == 0o664   # its mode kept, whatever the umask
    assert drop.read_text() == "[Service]\n"
    assert (home / ".config/systemd/user/openclaw-gateway.service.bak").read_text() == "[Service]\n"
    assert (home / ".openclaw/gateway.systemd.env").read_text() == "OPENCLAW_Y=1\n"
    assert (home / ".config/extra.env").read_text() == "OPENCLAW_GATEWAY_TOKEN_X=k\n"   # named by the unit
    assert "systemctl --user daemon-reload" in calls, calls   # so OpenClaw reads it back as it is
    assert GW not in log and "warn:" not in log, log
    rc, log, calls2 = _unit_token(t)   # nothing left: no reload
    assert calls2.count("systemctl --user daemon-reload") == 1, calls2
    # Not while the token is plain text (it is the gateway's then), nor the owner's own, nor
    # as root for another user, nor in a dry run.
    for cfg, kw in ((onboarded(), {}), (onboarded(token="${OPENCLAW_GATEWAY_TOKEN}"), {}),
                    (None, {"run_user": "someone-else"}), (None, {"dry": True})):
        t, unit, drop = _unit_box(cfg)
        rc, log, calls = _unit_token(t, **kw)
        assert rc == 0 and unit.read_text() == UNIT and GW in drop.read_text(), (cfg, kw, log)
        assert "systemctl --user daemon-reload" not in calls, calls


def test_the_unit_strip_goes_on_past_a_file_it_cannot_change():
    # A named environment file it cannot read: said, the rest done, the manager reloaded.
    t, unit, drop = _unit_box()
    extra = t / "home/.config/extra.env"
    extra.chmod(0)
    try:
        rc, log, calls = _unit_token(t)
    finally:
        extra.chmod(0o600)
    if os.geteuid() != 0:
        assert "could not check for OPENCLAW_GATEWAY_TOKEN in" in log and "extra.env" in log, log
    assert unit.read_text() == UNIT_STRIPPED and "systemctl --user daemon-reload" in calls, (log, calls)
    assert (t / "home/.openclaw/gateway.systemd.env").read_text() == "OPENCLAW_Y=1\n"
    # One with bytes that are not UTF-8: kept as they are, the token out.
    t, unit, drop = _unit_box()
    raw = t / "home/.openclaw/gateway.systemd.env"
    raw.write_bytes(b"OPENCLAW_Z=\xff\xfe\n" + f"OPENCLAW_GATEWAY_TOKEN={GW}\n".encode())
    rc, log, calls = _unit_token(t)
    assert raw.read_bytes() == b"OPENCLAW_Z=\xff\xfe\n", raw.read_bytes()
    # A reload that fails is said.
    t, unit, drop = _unit_box()
    _systemctl(t, unit, reload_rc=1)
    rc, log, calls = _unit_token(t)
    assert rc == 0 and "daemon-reload failed" in log, log


def _strip_one(text, home, mode="strip", env=False):
    """gateway_unit_token on one synthetic unit (or, with env, one named environment file)."""
    u = home / "u.service"
    if env:
        (home / "e.env").write_bytes(text.encode())
        u.write_text(f"[Service]\nEnvironmentFile={home}/e.env\n")
        f = home / "e.env"
    else:
        u.write_bytes(text.encode())
        f = u
    script = ("set -euo pipefail\n" + _fn("gateway_unit_token")
              + f'gateway_unit_token {mode} "{home}" "{home}/none" "{u}"\n')
    p = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    return f.read_bytes().decode(), p.stdout


# What systemd (249, real units) reads differently from a shell split, or across lines: a
# token there is never rewritten, only reported, so a check never calls the file clean.
LEFT_AS_IS = (
    f'Environment=A=1 \\ \nEnvironment=OPENCLAW_GATEWAY_TOKEN={GW} B=2\n',      # "\ " at the end: no continuation
    f'Environment=A=1 \\\n# a comment\n OPENCLAW_GATEWAY_TOKEN={GW} B=2\n',     # a comment inside a continuation
    f'# a comment \\\nEnvironment=OPENCLAW_GATEWAY_TOKEN={GW} B=2\n',             # a comment ending in a backslash
    f'Environment=OPENCLAW_A=1 \\\n  OPENCLAW_GATEWAY_TOKEN={GW}\n',              # a plain continuation
    f"Environment='B=x\\\\y' OPENCLAW_GATEWAY_TOKEN={GW}\n",                     # \\ in single quotes
    f"Environment='B=x\\\"y' OPENCLAW_GATEWAY_TOKEN={GW}\n",                      # \" in single quotes
    f'Environment="A=a\\tb" OPENCLAW_GATEWAY_TOKEN={GW}\n',                      # a C escape
    f'Environment="A=x\\\\y" OPENCLAW_GATEWAY_TOKEN={GW}\n',                     # even \\ in double quotes
    f'Environment="A=b OPENCLAW_GATEWAY_TOKEN={GW}\n',                            # a quote that does not close
    f'Environment=A=1 \\\\\nEnvironment=OPENCLAW_GATEWAY_TOKEN={GW}\\\n',     # a backslash at the token's end
    f'# Environment=OPENCLAW_GATEWAY_TOKEN={GW}\n',                               # in a comment
    f'ExecStartPre=/bin/true OPENCLAW_GATEWAY_TOKEN={GW}\n',                      # another directive
)


def test_a_unit_line_systemd_might_read_differently_is_left_and_reported():
    home = pathlib.Path(tempdir())
    for body in LEFT_AS_IS:
        text = "[Service]\nExecStart=/bin/true\n" + body
        for mode in ("check", "strip"):
            new, out = _strip_one(text, home, mode)
            assert new == text, (body, mode, new)
            assert "skipped" in out and "left as it is" in out, (body, mode, out)
    # An even run of backslashes ends the line: the next one is a line of its own, and its
    # plain assignment comes out.
    new, out = _strip_one(f"[Service]\nExecStart=/bin/true \\\\\nEnvironment=OPENCLAW_GATEWAY_TOKEN={GW}\n", home)
    assert new == "[Service]\nExecStart=/bin/true \\\\\n" and out.startswith("unit "), (new, out)
    # A line with no key is never touched, backslashes and all.
    plain = "[Service]\nEnvironment='A=x\\\\y' B=\\\n  C=1\n"
    assert _strip_one(plain, home) == (plain, "")
    # Lines that keep the key in another name or a value are no token: kept, no word.
    keep = "[Service]\nEnvironment=OPENCLAW_GATEWAY_TOKEN_X=1 A=OPENCLAW_GATEWAY_TOKEN\n"
    assert _strip_one(keep, home) == (keep, "")
    # A value that carries KEY=...: maybe the token itself, so said (and left).
    for body in (f"[Service]\nEnvironment=A=OPENCLAW_GATEWAY_TOKEN={GW}\n",):
        new, out = _strip_one(body, home)
        assert new == body and "left as it is" in out, out
    new, out = _strip_one(f"A=OPENCLAW_GATEWAY_TOKEN={GW}\n", home, env=True)
    assert "left as it is" in out, out
    # A pattern or another specifier in EnvironmentFile=: not guessed at, said.
    for ef in ("%h/*.env", "%t/x.env"):
        new, out = _strip_one(f"[Service]\nEnvironmentFile={ef}\n", home)
        assert "skipped" in out and "a pattern" in out, (ef, out)


def test_an_environment_file_line_with_a_backslash_or_a_continuation_is_left():
    home = pathlib.Path(tempdir())
    for body in (f"OPENCLAW_GATEWAY_TOKEN={GW}\\\nB=1\n", f"A=1\\\nOPENCLAW_GATEWAY_TOKEN={GW}\n",
                 f'OPENCLAW_GATEWAY_TOKEN="{GW}\\n"\n', f"# OPENCLAW_GATEWAY_TOKEN={GW}\n",
                 f"A=1 \\ \nOPENCLAW_GATEWAY_TOKEN={GW}\n"):
        new, out = _strip_one(body, home, env=True)
        assert new == body and "left as it is" in out, (body, out)
    new, out = _strip_one(f"export OPENCLAW_GATEWAY_TOKEN={GW}\nOPENCLAW_GATEWAY_TOKEN_X=1\n", home, env=True)
    assert new == "OPENCLAW_GATEWAY_TOKEN_X=1\n" and out.startswith("env "), (new, out)


def test_a_continued_environment_file_line_is_reported_not_followed():
    home = pathlib.Path(tempdir())
    (home / "e.env").write_text(f"OPENCLAW_GATEWAY_TOKEN={GW}\n")
    for ef in (f"EnvironmentFile=\\\n  {home}/e.env\n", f"EnvironmentFile=\\\n# a comment\n  {home}/e.env\n"):
        for mode in ("check", "strip"):
            new, out = _strip_one("[Service]\n" + ef, home, mode)
            assert "continued EnvironmentFile=" in out, (ef, out)
            assert (home / "e.env").read_text() == f"OPENCLAW_GATEWAY_TOKEN={GW}\n"   # its path not guessed


def test_the_key_spelled_with_an_escape_is_reported():
    home = pathlib.Path(tempdir())
    for body in ("Environment=OPENCLAW_GATEWAY_\\x54OKEN=x\n", 'Environment="OPENCLAW_GATEWAY_\\u0054OKEN=x"\n',
                 "Environment=A=\\xZZ\n"):   # the last does not decode: reported all the same
        new, out = _strip_one("[Service]\n" + body, home)
        assert new == "[Service]\n" + body and "left as it is" in out, (body, out)
    # In an environment file: an escape, a backslash systemd drops, a key split by a continuation.
    for body in ("OPENCLAW_GATEWAY_\\x54OKEN=x\n", "OPENCLAW_GATEWAY_TOK\\EN=x\n", "OPENCLAW_GATEWAY_\\\nTOKEN=x\n"):
        new, out = _strip_one(body, home, env=True)
        assert new == body and "left as it is" in out, (body, out)
    # And in a unit, the key split across a continuation.
    body = "[Service]\nEnvironment=OPENCLAW_GATEWAY_\\\nTOKEN=x\n"
    assert _strip_one(body, home)[1].startswith("skipped"), body
    # A backslash that spells nothing of the kind, off an Environment= line: no word.
    plain = "[Service]\nExecStart=/bin/echo \\x41\n"
    assert _strip_one(plain, home) == (plain, "")


def test_an_env_file_with_a_quote_across_lines_is_left_whole():
    home = pathlib.Path(tempdir())
    body = f'A="first\nOPENCLAW_GATEWAY_TOKEN={GW}\nlast"\nOPENCLAW_GATEWAY_TOKEN={GW}\n'
    new, out = _strip_one(body, home, env=True)
    assert new == body and "a quoted value across lines" in out, out
    # Quotes that close on each line: rewritten as usual.
    new, out = _strip_one(f"A='x' B=\"y\"\nOPENCLAW_GATEWAY_TOKEN={GW}\n", home, env=True)
    assert new == "A='x' B=\"y\"\n" and out.startswith("env "), (new, out)


def test_a_lone_carriage_return_leaves_the_file_and_crlf_still_works():
    home = pathlib.Path(tempdir())
    body = f"[Service]\rEnvironment=OPENCLAW_GATEWAY_TOKEN={GW}\n"
    new, out = _strip_one(body, home)
    assert new == body and "carriage return" in out, out
    crlf = f"[Service]\r\nEnvironment=A=1 OPENCLAW_GATEWAY_TOKEN={GW}\r\nEnvironment=OPENCLAW_GATEWAY_TOKEN={GW}\r\n"
    new, out = _strip_one(crlf, home)
    assert new == "[Service]\r\nEnvironment=A=1\r\n" and out.startswith("unit "), repr(new)
    new, out = _strip_one(f"B=1\r\nOPENCLAW_GATEWAY_TOKEN={GW}\r\n", home, env=True)
    assert new == "B=1\r\n" and out.startswith("env "), repr(new)


def test_a_kept_value_with_quotes_is_quoted_back_as_systemd_reads_it():
    home = pathlib.Path(tempdir())
    new, out = _strip_one(f"[Service]\nEnvironment='A=\"x\" y' OPENCLAW_GATEWAY_TOKEN={GW}\n", home)
    assert new == '[Service]\nEnvironment="A=\\"x\\" y"\n', new


def test_the_unit_strip_never_leaves_home_or_follows_a_link():
    t, unit, drop = _unit_box()
    home = t / "home"
    outside = t / "outside.env"
    outside.write_text(f"OPENCLAW_GATEWAY_TOKEN={GW}\n")
    unit.write_text(UNIT.replace("/etc/outside.env", str(outside)))
    # A unit under a system directory (not the home), and a linked one: never changed.
    sysunit = t / "etc-systemd-user/openclaw-gateway.service"
    sysunit.parent.mkdir()
    sysunit.write_text(UNIT)
    linked = home / ".config/systemd/user/linked.service"
    linked.symlink_to(sysunit)
    linkenv = home / "linked.env"
    linkenv.symlink_to(outside)
    script = ("set -euo pipefail\n" + _fn("gateway_unit_token")
              + f'gateway_unit_token check "{home}" "{home}/.openclaw" "{unit}"\n')
    p = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    lines = p.stdout.splitlines()
    # One that is there but not ours (outside the home, or a link) is said, never passed over.
    assert f"skipped {outside} (not a regular file under the home)" in lines, lines
    assert f"unit {unit}" in lines and f"unit {drop}" in lines and f"env {home}/.openclaw/gateway.systemd.env" in lines, lines
    assert GW in unit.read_text() and GW in drop.read_text()   # check changes nothing
    for target in (sysunit, linked):
        script = ("set -euo pipefail\n" + _fn("gateway_unit_token")
                  + f'gateway_unit_token strip "{home}" "{home}/.openclaw" "{target}" "{linkenv}"\n')
        subprocess.run(["bash", "-c", script], check=True, capture_output=True)
    assert sysunit.read_text() == UNIT and outside.read_text() == f"OPENCLAW_GATEWAY_TOKEN={GW}\n"
    # One outside the home that names no token (a system-wide drop-in, say): no word.
    quiet = t / "quiet.conf"
    quiet.write_text("[Service]\nTimeoutStopSec=5\n")
    script = ("set -euo pipefail\n" + _fn("gateway_unit_token")
              + f'gateway_unit_token check "{home}" "{home}/.openclaw" "" "{quiet}"\n')
    assert subprocess.run(["bash", "-c", script], capture_output=True, text=True).stdout == ""
    for target in (sysunit, linked, linkenv):   # each said as it is passed over
        script = ("set -euo pipefail\n" + _fn("gateway_unit_token")
                  + f'gateway_unit_token check "{home}" "{home}/.openclaw" "{target}"\n')
        out = subprocess.run(["bash", "-c", script], capture_output=True, text=True).stdout
        assert f"skipped {target} (not a regular file under the home)" in out, (target, out)
    subprocess.run(["bash", "-c", script.replace(f'"{linked}"', f'"{unit}"')], check=True, capture_output=True)
    assert outside.read_text() == f"OPENCLAW_GATEWAY_TOKEN={GW}\n"   # not under the home: not ours


def test_a_link_inside_the_home_is_not_followed_and_manager_drop_ins_are_read():
    t, unit, drop = _unit_box()
    home = t / "home"
    real = home / "real.conf"
    real.write_text(f"[Service]\nEnvironment=OPENCLAW_GATEWAY_TOKEN={GW}\n")
    link = home / ".config/systemd/user/openclaw-gateway.service.d/link.conf"
    link.symlink_to(real)
    # Two drop-ins the manager names elsewhere in the home (DropInPaths, space-separated).
    other = home / ".config/systemd/user.control/openclaw-gateway.service.d"
    other.mkdir(parents=True)
    d1, d2 = other / "10-a.conf", other / "20-b.conf"
    for d in (d1, d2):
        d.write_text(f"[Service]\nEnvironment=OPENCLAW_GATEWAY_TOKEN={GW} A=1\n")
    _systemctl(t, unit, [d1, d2])
    rc, log, calls = _unit_token(t)
    assert rc == 0, log
    assert real.read_text() == f"[Service]\nEnvironment=OPENCLAW_GATEWAY_TOKEN={GW}\n"   # behind a link: untouched
    for d in (d1, d2):
        assert d.read_text() == "[Service]\nEnvironment=A=1\n", d


def test_the_unit_strip_follows_openclaws_state_dir():
    t, unit, drop = _unit_box()
    sd = t / "home/oc-state"
    sd.mkdir()
    (sd / "gateway.systemd.env").write_text(f"OPENCLAW_GATEWAY_TOKEN={GW}\n")
    rc, log, calls = _unit_token(t, env={"OPENCLAW_STATE_DIR": str(sd)})
    assert (sd / "gateway.systemd.env").read_text() == "", log


def test_the_factory_reset_strips_the_unit_with_the_same_block():
    reset = (INSTALL.parent / "brain/teaport_brain/factory_reset.py").read_text()
    def block(text):
        a = text.index("# --- gateway unit token: shared by install.sh and the brain's factory reset ---")
        b = text.index("# --- end gateway unit token ---", a)
        return text[a:b]
    assert block(INSTALL.read_text()) == block(reset)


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
