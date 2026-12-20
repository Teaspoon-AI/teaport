#
# The config UI's JSON routes, against a temp /etc/teaport and a stubbed sudo.
#
# What has to hold:
#   - An env file round-trips: comments, blank lines and keys the schema does not
#     know stay where they were; a changed key is rewritten in place; None
#     removes it; a new key is appended; values with spaces/quotes are quoted the
#     way systemd reads them back.
#   - GET never returns a secret, even one sitting in the env file (a schema
#     secret, or a hand-added key that looks like one), and says whether each
#     is set — from the env, the file, or the store (the sip password).
#   - GET shows each value as its reader takes it: the brain's reading in one
#     spelling (settings.canonical) for what the brain and the Discord bridge read,
#     with the values the brain ignores named; the text as written for what the
#     engine, a unit's command line, a library or the SIP gateway's parser reads.
#   - A secret is written as the brain reads it (stripped), so its file and an
#     env-file copy read the same.
#   - PUT validates per row (type, bounds, enum, json, installer tier, one line,
#     finite) and refuses the cross-row constraints unless forced; then writes
#     through the privileged hook with the whole new file, and secrets to their
#     own file — dropping the env-file copy of that secret, which would
#     otherwise shadow the new value for every reader.
#   - What the UI's parser accepts, config_apply's line check accepts: an
#     untouched operator line must never make the file unsaveable.
#   - An unreadable store is reported, not a 500 for the whole page.
#   - Every route 401s without the token when GATEWAY_TOKEN is set.
#   - The token compare is constant-time (hmac.compare_digest) and total: a
#     missing or non-ASCII token, or a GATEWAY_TOKEN that is not valid UTF-8,
#     is a 401 / a closed /talk, never a 500.
#
# Run: python test_config_ui.py   (or via pytest)
#
import asyncio
import json
import os
import re
import shutil
import subprocess

from fastapi import FastAPI
from fastapi.testclient import TestClient

from teaport_brain import ai_account, config_ui, settings, settings_access, updates
import appliance
from tempdirs import tempdir

BRAIN_ENV = """# hand-written comment
BRAIN_PORT=7861
LLM_BASE_URL=https://openrouter.ai/api/v1

ENDPOINT_STOP_SECS=0.2
LLM_EXTRA_BODY={"provider":{"order":["Groq"]}}
LLM_API_KEY=sk-should-never-leak
OPERATOR_ONLY=keep me
  INDENTED_BY_HAND=1
export EXPORTED_BY_HAND = 2
OPENAI_API_KEY=sk-hand-added-must-not-leak
"""


_REAL_WIFI_SETUP_BUSY = config_ui._wifi_setup_busy

# What setup() changes outside this file (and OPENCLAW_GATEWAY_TOKEN, which
# test_a_secret_is_written_as_the_brain_reads_it clears, and the DISCORD_BOT_TOKEN row's
# file, which a bridge test points into its temp HOME), saved before the first test and
# put back after the last (#220). The suite runs this script in a process of its own, so
# it never saw the leak. One pytest process running it beside other files did:
# `pytest test_config_ui.py test_agent_key.py` handed the later tests a temp HOME, no
# LLM_API_KEY, and a key file pointed into that temp HOME. pytest calls these two
# (xunit-style); a run as a script has nothing after it to leak into.
_ENV = ("HOME", "GATEWAY_TOKEN", "LLM_API_KEY", "OPENCLAW_GATEWAY_TOKEN")
_ATTRS = ((config_ui, ("ETC_DIR", "SIP_CONF", "_privileged", "_unit_states", "_wifi_setup_busy",
                       "check_key")),)
_FILES = ("LLM_API_KEY", "OPENCLAW_GATEWAY_TOKEN", "DISCORD_BOT_TOKEN")
_SAVED: dict = {}


def setup_module():
    _SAVED["env"] = {k: os.environ.get(k) for k in _ENV}
    _SAVED["attrs"] = [(mod, name, getattr(mod, name)) for mod, names in _ATTRS for name in names]
    _SAVED["files"] = {name: config_ui._rows()[name]["file"] for name in _FILES}


def teardown_module():
    for k, v in _SAVED.pop("env").items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    for mod, name, value in _SAVED.pop("attrs"):
        setattr(mod, name, value)
    rows = config_ui._rows()
    for name, path in _SAVED.pop("files").items():
        rows[name]["file"] = path


def setup():
    etc = tempdir("teaport-etc-")
    home = tempdir("teaport-home-")
    with open(os.path.join(etc, "brain.env"), "w") as f:
        f.write(BRAIN_ENV)
    with open(os.path.join(etc, "engine.env"), "w") as f:
        f.write("KOKORO_RESERVE_FPT=12\n")
    config_ui.ETC_DIR = etc
    config_ui.SIP_CONF = os.path.join(home, "teaport-sip.conf")
    os.environ["HOME"] = home
    os.environ["GATEWAY_TOKEN"] = "t0k3n"
    os.environ.pop("LLM_API_KEY", None)

    calls = []

    async def fake_privileged(action, target, stdin=None, base=None, t=None):
        calls.append((action, target, stdin))
        if action == "write" and target.endswith(".env"):
            assert base is not None, "a save sent without the text it was made from"
        if action == "write" and base is not None:   # config_apply's --base, as it checks it
            from teaport_brain import config_apply
            try:
                now = open(os.path.join(etc, target)).read()
            except FileNotFoundError:
                now = ""
            assert config_apply.digest(now) == base, "a save made from a stale read"
        if action == "write":
            with open(os.path.join(etc, target), "w") as f:
                f.write(stdin)

    config_ui._privileged = fake_privileged

    async def fake_states(units):
        return {u: {"state": "active", "active_since": 0.0} for u in units}

    config_ui._unit_states = fake_states

    async def setup_idle():
        return False

    config_ui._wifi_setup_busy = setup_idle

    # No test talks to a provider: a saved LLM_API_KEY is "checked" here
    # (test_settings_access.py has the check's own answers).
    def works(key, base_url, timeout=None, **asked):
        return ai_account.Check(ai_account.WORKS)

    config_ui.check_key = works
    # A saved key reaches no OpenClaw on the machine running the tests: no device key file
    # in the test HOME (test_agent_key.py has that path, with a fake CLI).

    # The secret file the schema names for LLM_API_KEY, relative to $HOME.
    rows = config_ui._rows()
    rows["LLM_API_KEY"]["file"] = os.path.join(home, "llm_key")
    rows["OPENCLAW_GATEWAY_TOKEN"]["file"] = os.path.join(home, "openclaw_token")

    app = FastAPI()
    app.include_router(config_ui.router)
    return TestClient(app, client=("127.0.0.1", 50000), base_url="http://127.0.0.1:7861"), etc, home, calls  # on the box: _on_box_or_settings


H = {"authorization": "Bearer t0k3n"}


def test_env_roundtrip():
    text = BRAIN_ENV
    out = config_ui.render_env(text, {
        "ENDPOINT_STOP_SECS": "0.5", "LLM_BASE_URL": None, "TTS_VOICE": "af_bella",
        "TEAPORT_LLM_GUARD_RECOVERY": "Let me say that again, plainly.",
    })
    assert "# hand-written comment\n" in out
    assert "OPERATOR_ONLY=keep me\n" in out, out
    assert "ENDPOINT_STOP_SECS=0.5\n" in out and "ENDPOINT_STOP_SECS=0.2" not in out
    assert "LLM_BASE_URL" not in out
    assert out.endswith('TTS_VOICE=af_bella\nTEAPORT_LLM_GUARD_RECOVERY="Let me say that again, plainly."\n'), out
    # the order of untouched lines is preserved
    assert out.index("BRAIN_PORT") < out.index("ENDPOINT_STOP_SECS") < out.index("OPERATOR_ONLY")
    parsed = config_ui.parse_env(out)
    assert parsed["TEAPORT_LLM_GUARD_RECOVERY"] == "Let me say that again, plainly."
    assert parsed["LLM_EXTRA_BODY"] == '{"provider":{"order":["Groq"]}}'
    # quoting: a value with a quote inside survives a round trip
    q = config_ui.quote('say "hi" # not a comment')
    assert config_ui.unquote(q) == 'say "hi" # not a comment', q
    assert config_ui.quote("plain") == "plain"
    # duplicate keys collapse to one
    dup = config_ui.render_env("A=1\nA=2\nB=3\n", {"A": "9"})
    assert dup == "A=9\nB=3\n", dup


def test_get_masks_secrets_and_requires_token():
    client, etc, home, calls = setup()
    assert client.get("/api/config").status_code == 401
    assert client.get("/api/config", headers={"authorization": "Bearer wrong"}).status_code == 401
    assert client.put("/api/config", json={}).status_code == 401
    assert client.post("/api/restart", json={}).status_code == 401
    r = client.get("/api/config", headers=H)
    assert r.status_code == 200, r.text
    body = r.json()
    assert "sk-should-never-leak" not in r.text
    assert "LLM_API_KEY" not in body["values"]["brain_env"]
    # a hand-added key with a credential-shaped name is masked too; the schema's
    # non-secret rows that happen to end that way are not
    assert "sk-hand-added" not in r.text and "OPENAI_API_KEY" not in body["values"]["brain_env"]
    assert body["values"]["brain_env"]["EXPORTED_BY_HAND"] == "2"
    assert body["secrets"]["LLM_API_KEY"] is True  # the env-file copy counts as set
    assert body["unreadable"] == [] and body["writable"] == ["engine_env", "brain_env", "bridge_env"]
    assert body["absent"] == ["local_audio_env"]  # no local-audio.env: not set up, not writable
    assert body["values"]["brain_env"]["ENDPOINT_STOP_SECS"] == "0.2"
    assert body["values"]["brain_env"]["OPERATOR_ONLY"] == "keep me"
    assert body["secrets"]["OPENCLAW_GATEWAY_TOKEN"] is False  # env unset, file absent, not in the store
    assert body["secrets"]["password"] is False
    assert body["auth"] is True
    assert body["services"]["teaport-brain"] == "active"
    assert body["pending"] == {"teaport-brain": ["brain_env"],
                               "teaport-engine": ["engine_env"]}, body["pending"]
    assert config_ui.parse_env(open(os.path.join(etc, "brain.env")).read())["OPERATOR_ONLY"] == "keep me"
    # ?token= works too (what the page uses on first open)
    assert client.get("/api/config?token=t0k3n").status_code == 200
    assert client.get("/config", headers=H).headers["content-type"].startswith("text/html")


def test_the_page_serves_both_logos():
    """The header's <picture>: the on-light logo, and the on-dark one for dark mode."""
    client, etc, home, calls = setup()
    for path, name in (("/config/logo.svg", "teaport-logo.svg"), ("/config/logo-dark.svg", "teaport-logo-dark.svg")):
        r = client.get(path)
        assert r.status_code == 200 and r.headers["content-type"] == "image/svg+xml", path
        with open(os.path.join(config_ui.STATIC_DIR, name), "rb") as f:
            assert r.content == f.read(), path


def test_the_pages_load_their_fonts_from_the_box_not_google():
    """DM Sans and Archivo are served at /config/fonts/<name> (only the listed names), and
    neither page links Google: a browser on an EU network would otherwise tell Google who
    opened the device's page."""
    client, etc, home, calls = setup()
    for name in sorted(config_ui._FONTS):
        r = client.get("/config/fonts/" + name)
        assert r.status_code == 200 and r.headers["content-type"] == "font/woff2", name
        assert r.content[:4] == b"wOF2", name
    assert client.get("/config/fonts/config.html").status_code == 404
    assert client.get("/config/fonts/..%2fconfig.html").status_code == 404
    for page in ("config.html", "licenses.html"):
        with open(os.path.join(config_ui.STATIC_DIR, page), encoding="utf-8") as f:
            html = f.read()
        assert "googleapis" not in html and "gstatic" not in html, page
        for name in config_ui._FONTS:  # every face the page declares is one the route serves
            assert "config/fonts/" + name in html, (page, name)


def test_the_footer_names_the_release_and_the_running_build():
    """GET /api/config's build: the installed manifest's version once a release is cut (a
    placeholder or all zeros is none), and the build record of the venv this process runs
    from -- revision and date, never a revision the installer could not name."""
    client, etc, home, calls = setup()
    prefix = tempdir("teaport-prefix-")
    record = os.path.join(prefix, "teaport-build.json")
    old = (updates.PREFIX, config_ui.BUILD_RECORD)
    updates.PREFIX, config_ui.BUILD_RECORD = prefix, record

    def build(manifest=None, rec=None):
        for path, body in ((os.path.join(prefix, "manifest.json"), manifest), (record, rec)):
            if body is None:
                if os.path.exists(path):
                    os.remove(path)
            else:
                with open(path, "w") as f:
                    f.write(body if isinstance(body, str) else json.dumps(body))
        return client.get("/api/config", headers=H).json()["build"]
    try:
        assert build() == {"release": None, "revision": None, "built": None}
        rec = {"built": "2026-11-12T09:30:00+00:00", "revision": "a1b2c3d4-dirty"}
        assert build({"version": "0.0.0"}, rec) == {"release": None, "revision": "a1b2c3d4-dirty",
                                                     "built": "2026-11-12T09:30:00+00:00"}
        assert build({"version": "TODO"}, rec)["release"] is None
        assert build({"version": "1.0.0"}, rec)["release"] == "1.0.0"
        assert build({"version": "1.0.0"}, {**rec, "revision": "unknown"})["revision"] is None
        assert build("not json", "[1, 2]") == {"release": None, "revision": None, "built": None}
    finally:
        updates.PREFIX, config_ui.BUILD_RECORD = old


def test_get_shows_values_as_the_brain_reads_them():
    # A hand-edited file's spelling is not what the page shows (#136): a blank flag is
    # unset (the brain reads its default, not "off"), a padded one is its word, a blank
    # enum that lists "" is "". A key the schema does not know stays as written.
    # And the brain's reading in its one spelling, so the page's controls match it with
    # no parser of their own: TRUNCATE is the truncate option, yes and On are on (1).
    client, etc, home, calls = setup()
    with open(os.path.join(etc, "brain.env"), "w") as f:
        f.write('TEAPORT_LLM_TEXT_GUARD=\nLEDGER_TRACE=" 1 "\nLLM_REASONING_EFFORT="  "\n'
                'TTS_VOICE=" af_bella "\nOPERATOR_ONLY=" keep "\nHEARD_MODE=TRUNCATE\n'
                'TEAPORT_TRACE=yes\nTEAPORT_THINKING_SOUND=On\nENDPOINT_STOP_SECS=0.50\n'
                'GATEWAY_PORT=+7861\nLLM_EXTRA_BODY={ "a": 1 }\nVAD_SAMPLE_RATE=22050\n'
                'TEAPORT_URL=http://x\n')
    body = client.get("/api/config", headers=H).json()
    values = body["values"]["brain_env"]
    assert "TEAPORT_LLM_TEXT_GUARD" not in values, values
    assert values["LEDGER_TRACE"] == "1"
    assert values["LLM_REASONING_EFFORT"] == ""
    assert values["TTS_VOICE"] == "af_bella"
    assert values["OPERATOR_ONLY"] == " keep "
    assert (values["HEARD_MODE"], values["TEAPORT_TRACE"], values["TEAPORT_THINKING_SOUND"]) == \
        ("truncate", "1", "1"), values
    assert (values["ENDPOINT_STOP_SECS"], values["GATEWAY_PORT"], values["LLM_EXTRA_BODY"]) == \
        ("0.5", "7861", '{"a":1}'), values
    # A value the brain ignores (it reads the default) is not shown as the value; the page
    # is told why, in the brain's words.
    assert "VAD_SAMPLE_RATE" not in values and "TEAPORT_URL" not in values
    rows = config_ui._rows()
    why = {n: settings.parse(rows[n], v)[1] for n, v in (("VAD_SAMPLE_RATE", "22050"),
                                                        ("TEAPORT_URL", "http://x"))}
    assert body["ignored"] == {n: f"The value in the file is not used — {w}; the default applies."
                               for n, w in why.items()}, body["ignored"]
    # The constraint check reads the file the same way: padded is the number.
    rows = config_ui._rows()
    assert config_ui._effective(rows, {"ENDPOINT_STOP_SECS": " 0.4 "})["ENDPOINT_STOP_SECS"] == 0.4
    assert config_ui._effective(rows, {"ENDPOINT_STOP_SECS": " "})["ENDPOINT_STOP_SECS"] == \
        float(rows["ENDPOINT_STOP_SECS"]["default"])


def test_an_ignored_value_says_what_its_reader_does_and_can_be_removed():
    # Ignored is "read as not set", which is the default only where there is one: a
    # required row is missing (LLM_BASE_URL; the bridge exits without its guild), and a
    # row with neither reads as not set.
    client, etc, home, calls = setup()
    with open(os.path.join(etc, "brain.env"), "w") as f:
        f.write("LLM_BASE_URL=ftp://x\nHEARD_MODE=loud\n")
    with open(os.path.join(etc, "bridge.env"), "w") as f:
        f.write("BRIDGE_GUILD_ID=12a\nBRIDGE_JOIN_CHANNEL_ID=12a\n")
    ignored = client.get("/api/config", headers=H).json()["ignored"]
    instead = {n: note.rsplit("; ", 1)[1] for n, note in ignored.items()}
    assert instead == {"LLM_BASE_URL": "the setting is missing.", "HEARD_MODE": "the default applies.",
                       "BRIDGE_GUILD_ID": "the setting is missing.",
                       "BRIDGE_JOIN_CHANNEL_ID": "it reads as not set."}, ignored
    # The page's "unset" on an ignored row is a real edit: it removes the line.
    r = client.put("/api/config", headers=H, json={"store": "brain_env", "values": {"HEARD_MODE": None}})
    assert r.status_code == 200, r.text
    assert "HEARD_MODE" not in open(os.path.join(etc, "brain.env")).read()
    assert "HEARD_MODE" not in client.get("/api/config", headers=H).json()["ignored"]


def test_a_renamed_setting_shows_what_the_brain_reads_under_its_former_name():
    # A box's env file from before #230 switched the consult off under its old name: the
    # brain reads it (settings.read_name), so the page shows the new row off too, says
    # why, and a value saved under the new name wins.
    client, etc, home, calls = setup()
    new, old = "TEAPORT_TOOL_OPENCLAW_AGENT_CONSULT", "TEAPORT_TOOL_ASK_OPENCLAW"
    with open(os.path.join(etc, "brain.env"), "w") as f:
        f.write(f"{old}=no\n")
    body = client.get("/api/config", headers=H).json()
    assert body["values"]["brain_env"][new] == "0" and body["values"]["brain_env"][old] == "0"
    assert old in body["renamed"][new], body["renamed"]
    from teaport_brain.settings import setting
    assert setting(new, env={old: "no"}) is False, "the page and the brain read alike"
    r = client.put("/api/config", headers=H, json={"store": "brain_env", "values": {new: "1"}})
    assert r.status_code == 200, r.text
    body = client.get("/api/config", headers=H).json()
    assert body["values"]["brain_env"][new] == "1" and new not in body["renamed"]
    assert old not in open(os.path.join(etc, "brain.env")).read(), "the old name went with it"
    # Choosing the default (unset) takes the old name too: left in the file, it would
    # still be read and the default would change nothing.
    with open(os.path.join(etc, "brain.env"), "w") as f:
        f.write(f"{old}=no\n")
    r = client.put("/api/config", headers=H, json={"store": "brain_env", "values": {new: None}})
    assert r.status_code == 200, r.text
    assert old not in open(os.path.join(etc, "brain.env")).read()
    assert new not in client.get("/api/config", headers=H).json()["values"]["brain_env"]
    # A constraint counts a renamed setting at the value read under its old name.
    with open(os.path.join(etc, "brain.env"), "w") as f:
        f.write("TEAPORT_ASK_OPENCLAW_TIMEOUT=30\n")
    r = client.put("/api/config", headers=H, json={"store": "brain_env", "values": {
        "TEAPORT_NATIVE_CONSULT_TIMEOUT": "40"}})
    assert r.status_code == 400 and r.json()["constraints"], r.text
    # An old value the brain cannot read is not shown as the new one's.
    with open(os.path.join(etc, "brain.env"), "w") as f:
        f.write(f"{old}=maybe\n")
    body = client.get("/api/config", headers=H).json()
    assert new not in body["values"]["brain_env"] and new not in body["renamed"]


def test_doctor_reads_a_blank_secret_as_not_set():
    # `teaport doctor`'s two secret checks (cli/teaport cmd_doctor) by the same rule as the
    # brain: a blank or whitespace-only llm_key and a GATEWAY_TOKEN="  " are not set. The
    # CLI's functions as they are (everything above its dispatch, as test_tts_pacing.py
    # takes them), then the key's line of cmd_doctor and the token's check. No token is a
    # failure (the brain will not start, #477) unless it runs open on purpose.
    import pathlib
    import subprocess
    text = (pathlib.Path(__file__).resolve().parents[2] / "cli" / "teaport").read_text()
    lines = ["gateway_token_check"] + [
        l for l in text.splitlines() if 'ok "LLM API key present"' in l]
    assert len(lines) == 2 and "\n    gateway_token_check\n" in text, lines
    prefix = text[:text.index('cmd="${1:-}"; shift || true')]

    def doctor(token_line, key_file, key_env=""):
        etc, secrets = tempdir("doctor-etc-"), tempdir("doctor-secrets-")
        with open(os.path.join(etc, "brain.env"), "w") as f:
            f.write(token_line + "\n")
        if key_file is not None:
            with open(os.path.join(secrets, "llm_key"), "w") as f:
                f.write(key_file)
        script = (prefix + f"ETC={etc}; SECRETS={secrets}\n"
                  'ok() { echo "OK $*"; }; warnc() { echo "WARN $*"; }; failc() { echo "FAIL $*"; }\n'
                  + "\n".join(lines) + "\n")
        env = {k: v for k, v in os.environ.items() if k != "LLM_API_KEY"}
        if key_env:
            env["LLM_API_KEY"] = key_env
        p = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env)
        return [l.split()[0] for l in p.stdout.splitlines()]

    assert doctor("GATEWAY_TOKEN=t0k3n", "sk-x\n") == ["OK", "OK"]
    assert doctor('GATEWAY_TOKEN="  "', " \n\t\n") == ["FAIL", "WARN"]
    assert doctor("GATEWAY_TOKEN=", "") == ["FAIL", "WARN"]
    assert doctor("GATEWAY_TOKEN=''", None, key_env="  ") == ["FAIL", "WARN"]
    assert doctor('GATEWAY_TOKEN="t0k3n"', None, key_env="sk-x") == ["OK", "OK"]
    # open on purpose: said, not failed; an off word is still a failure
    assert doctor("GATEWAY_TOKEN=\nTEAPORT_ALLOW_NO_AUTH=Yes", "sk-x") == ["WARN", "OK"]
    assert doctor("GATEWAY_TOKEN=\nTEAPORT_ALLOW_NO_AUTH=0", "sk-x") == ["FAIL", "OK"]


def test_get_shows_what_other_readers_get_as_written():
    # Rows the brain does not read are shown as their reader receives the text, because
    # each judges it its own way. engine.env and a unit's ${VAR}: systemd hands over a
    # quoted value's padding, and a blank is an empty argument (`--serve ""` stops the
    # engine; it does not mean the default). A library's row: HF_HUB_OFFLINE= is online.
    client, etc, home, calls = setup()
    with open(os.path.join(etc, "engine.env"), "w") as f:
        f.write('ENGINE_PORT=\nENGINE_DELAY=" 240 "\nKOKORO_RESERVE_FPT=6.0\n')
    with open(os.path.join(etc, "brain.env"), "w") as f:
        f.write("BRAIN_PORT=\nHF_HUB_OFFLINE=\nMALLOC_ARENA_MAX=0x2\n")
    # The SIP gateway's own parser: `#` starts a comment anywhere, quotes are kept, a
    # blank value is "" (its default is not used), the last of a repeated key wins, only
    # space/tab/CR/LF are trimmed, a line without `=` or a [section] is skipped.
    with open(config_ui.SIP_CONF, "w", newline="") as f:
        f.write('\ufeff[sip]\r\naec = True   # A/B\r\nrealm =\nusername = "me"\n'
                'registrar_uri = sip:a\nregistrar_uri = sip:b\nid_uri =\xa0x\xa0\nbogus\n'
                'password = # fill in\nlog_level = 4\x00\nreg_timeout = 60\n')
    body = client.get("/api/config", headers=H).json()
    assert body["values"]["engine_env"] == {"ENGINE_PORT": "", "ENGINE_DELAY": " 240 ",
                                            "KOKORO_RESERVE_FPT": "6.0"}, body["values"]["engine_env"]
    assert body["values"]["brain_env"] == {"BRAIN_PORT": "", "HF_HUB_OFFLINE": "",
                                           "MALLOC_ARENA_MAX": "0x2"}, body["values"]["brain_env"]
    assert body["values"]["sip_conf"] == {"aec": "True", "realm": "", "username": '"me"',
                                          "registrar_uri": "sip:b", "id_uri": "\xa0x\xa0"}, \
        body["values"]["sip_conf"]
    assert body["secrets"]["password"] is False  # `password = # fill in` is no password
    assert body["ignored"] == {}
    # wifi-setup.env is shown (read-only), not reported as unset.
    with open(os.path.join(etc, "wifi-setup.env"), "w") as f:
        f.write("WIFI_SETUP_SSID=teaport-box\nWIFI_SETUP_PASSWORD=12345678\n")
    body = client.get("/api/config", headers=H).json()
    assert body["values"]["wifi_setup_env"] == {"WIFI_SETUP_SSID": "teaport-box"}
    assert body["secrets"]["WIFI_SETUP_PASSWORD"] is True and "12345678" not in json.dumps(body)
    assert "wifi_setup_env" not in body["writable"]
    r = client.put("/api/config", headers=H, json={"store": "wifi_setup_env", "values": {"WIFI_SETUP_SSID": "x"}})
    assert r.status_code == 400 and calls == []


def test_token_compare_is_constant_time_and_total():
    import hmac
    from unittest import mock
    from fastapi.websockets import WebSocketDisconnect
    from teaport_brain import gateway_server as gs

    assert settings_access.token_matches("t0k3n", "t0k3n")
    for got in ("t0k3", "t0k3n ", "", None, "t\u00f6k3n"):
        assert not settings_access.token_matches(got, "t0k3n"), got
    assert settings_access.token_matches(None, "") and settings_access.token_matches("", None)
    seen = []
    real = hmac.compare_digest
    with mock.patch.object(hmac, "compare_digest", lambda a, b: seen.append((a, b)) or real(a, b)):
        settings_access.token_matches("x", "t0k3n")
    assert seen == [(b"x", b"t0k3n")], seen
    # a GATEWAY_TOKEN that is not valid UTF-8 (os.environ hands it over as lone
    # surrogates) compares rather than raising
    assert settings_access.token_matches("t\udcff", "t\udcff")
    assert not settings_access.token_matches("t\ufffd", "t\udcff")
    assert not settings_access.token_matches("t", "t\udcff")

    client, *_ = setup()
    # non-ASCII in the query string: a plain compare_digest(str, str) would raise
    # on it (a 500); the bytes compare makes it an ordinary 401
    assert client.get("/api/config?token=t%C3%B6k3n").status_code == 401
    assert client.get("/api/config", headers={"authorization": "Bearer "}).status_code == 401
    # a non-UTF-8 GATEWAY_TOKEN: still a 401 for a wrong token, not a 500 on every route
    os.environb[b"GATEWAY_TOKEN"] = b"t\xff"
    try:
        assert os.environ["GATEWAY_TOKEN"] == "t\udcff"
        assert client.get("/api/config?token=t%FF").status_code == 401
        assert client.get("/api/config", headers=H).status_code == 401
    finally:
        os.environ["GATEWAY_TOKEN"] = "t0k3n"

    # /talk/status and /talk on the gateway app, same token
    gw = TestClient(gs.app)
    assert gw.get("/talk/status").status_code == 401
    assert gw.get("/talk/status", headers={"authorization": "Bearer wrong"}).status_code == 401
    assert gw.get("/talk/status", headers=H).status_code == 200
    with mock.patch.object(gs, "GATEWAY_TOKEN", "t0k3n"), \
            mock.patch.object(gs, "run_relay_bot", side_effect=AssertionError("auth let it through")):
        for q in ("", "?token=wrong", "?token=t%C3%B6k3n"):
            try:
                with gw.websocket_connect("/talk" + q) as ws:
                    ws.receive_text()
                raise AssertionError(f"/talk{q} was accepted")
            except WebSocketDisconnect as e:
                assert e.code == 1008, (q, e.code)
    with mock.patch.object(gs, "GATEWAY_TOKEN", "t\udcff"), \
            mock.patch.object(gs, "run_relay_bot", side_effect=AssertionError("auth let it through")):
        for q in ("", "?token=t%FF", "?token=t0k3n"):
            try:
                with gw.websocket_connect("/talk" + q) as ws:
                    ws.receive_text()
                raise AssertionError(f"/talk{q} was accepted")
            except WebSocketDisconnect as e:
                assert e.code == 1008, (q, e.code)


def test_put_validation():
    client, etc, home, calls = setup()
    r = client.put("/api/config", headers=H, json={"store": "brain_env", "values": {
        "ENDPOINT_STOP_SECS": "abc",          # not a number
        "TTS_CLAUSE_GROWTH": "2.5",           # above max
        "VAD_SAMPLE_RATE": "22050",           # not in enum
        "LLM_EXTRA_BODY": "[1,2]",            # json but not an object
        "TEAPORT_LLM_TEXT_GUARD": "maybe",    # not a flag word
        "GATEWAY_TOKEN": "x",                 # installer tier
        "KOKORO_RESERVE_FPT": "6",            # wrong store
        "LLM_API_KEY": None,                  # secrets cannot be cleared
        "LLM_BASE_URL": "ftp://nope",         # wrong scheme
        "TTS_VOICE": "af_bella\nrm -rf /",    # a second line would reach the file unquoted
        "TEAPORT_URL": "ws://x\n",            # `$` used to match before a trailing newline
        "LLM_MODEL": "  ",                    # blank: the brain reads it as unset (#136)
        "SMARTTURN_COMPLETE_THRESHOLD": "nan",  # passes float() and every bound
    }})
    assert r.status_code == 400, r.text
    errs = r.json()["errors"]
    assert set(errs) == {"ENDPOINT_STOP_SECS", "TTS_CLAUSE_GROWTH", "VAD_SAMPLE_RATE", "LLM_EXTRA_BODY",
                         "TEAPORT_LLM_TEXT_GUARD", "GATEWAY_TOKEN", "KOKORO_RESERVE_FPT", "LLM_API_KEY",
                         "LLM_BASE_URL", "TTS_VOICE", "TEAPORT_URL", "LLM_MODEL",
                         "SMARTTURN_COMPLETE_THRESHOLD"}, errs
    assert errs["TTS_VOICE"] == "must be a single line"
    assert "clear the field" in errs["LLM_MODEL"]
    assert "finite" in errs["SMARTTURN_COMPLETE_THRESHOLD"]
    for bad in ("inf", "1e999", "-nan"):
        assert config_ui._accept({"type": "float"}, bad)[1], bad
    # every line break config_apply's splitlines() splits on, not only \n and \r
    for brk in "\v\f\x1c\x1d\x1e\x85\u2028\u2029":
        assert config_ui._accept({"type": "string"}, f"a{brk}b") == (None, "must be a single line"), repr(brk)
    r = client.put("/api/config", headers=H, json={"store": "brain_env", "values": {"TTS_LANGUAGE": "en x"}})
    assert r.status_code == 400 and r.json()["errors"]["TTS_LANGUAGE"] == "must be a single line", r.text
    assert "installer" in errs["GATEWAY_TOKEN"]
    assert calls == []
    # constraints: openclaw_agent_consult must exceed ack + native
    r = client.put("/api/config", headers=H, json={"store": "brain_env", "values": {
        "TEAPORT_OPENCLAW_AGENT_CONSULT_TIMEOUT": "30"}})
    assert r.status_code == 400 and r.json()["constraints"], r.text
    assert calls == []
    r = client.put("/api/config", headers=H, json={"store": "brain_env", "values": {
        "TEAPORT_OPENCLAW_AGENT_CONSULT_TIMEOUT": "30"}, "force": True})
    assert r.status_code == 200 and r.json()["warnings"], r.text
    assert calls[-1][0:2] == ("write", "brain.env")
    # LEDGER_TRACE only takes "1"
    r = client.put("/api/config", headers=H, json={"store": "brain_env", "values": {"LEDGER_TRACE": "true"}})
    assert r.status_code == 400 and "LEDGER_TRACE" in r.json()["errors"]
    # an explicit empty is allowed only where the code distinguishes it
    r = client.put("/api/config", headers=H, json={"store": "brain_env", "values": {"LLM_REASONING_EFFORT": ""}})
    assert r.status_code == 200, r.text
    assert 'LLM_REASONING_EFFORT=""\n' in open(os.path.join(etc, "brain.env")).read()
    r = client.put("/api/config", headers=H, json={"store": "brain_env", "values": {"TTS_VOICE": ""}})
    assert r.status_code == 400 and "TTS_VOICE" in r.json()["errors"]
    # ... and where a row's `empty` says what "" means (#127). TEAPORT_SIP_SOCKET has one
    # but is installer tier, so the page shows its "off" and never writes it.
    assert config_ui._accept({"type": "path", "empty": "off"}, "") == ("", None)
    r = client.put("/api/config", headers=H, json={"store": "brain_env", "values": {"TEAPORT_SIP_SOCKET": ""}})
    assert r.status_code == 400 and "installer" in r.json()["errors"]["TEAPORT_SIP_SOCKET"]
    from unittest import mock
    rows = config_ui._rows()
    rows["TEAPORT_SIP_SOCKET"] = {**rows["TEAPORT_SIP_SOCKET"], "tier": "tuning"}
    for blank in ("", "  "):  # blank is what the brain reads it as (#136): ""
        with mock.patch.object(config_ui, "_rows", lambda: rows):  # an editable row with `empty`
            r = client.put("/api/config", headers=H, json={"store": "brain_env", "values": {"TEAPORT_SIP_SOCKET": blank}})
        assert r.status_code == 200, r.text
        assert 'TEAPORT_SIP_SOCKET=""\n' in open(os.path.join(etc, "brain.env")).read()
    # Whatever the page writes, the brain reads back as written: stripped, as setting()
    # does, and in the one spelling GET shows it in.
    r = client.put("/api/config", headers=H, json={"store": "brain_env", "values": {
        "TTS_VOICE": " af_bella ", "ENDPOINT_STOP_SECS": " 0.50\n", "LLM_REASONING_EFFORT": "  ",
        "HEARD_MODE": "NOTE", "TEAPORT_TRACE": "yes", "TTS_CONNECT_RETRIES": "+05"}})
    assert r.status_code == 200, r.text
    env = config_ui.parse_env(open(os.path.join(etc, "brain.env")).read())
    written = {n: env[n] for n in ("TTS_VOICE", "ENDPOINT_STOP_SECS", "LLM_REASONING_EFFORT",
                                   "HEARD_MODE", "TEAPORT_TRACE", "TTS_CONNECT_RETRIES")}
    assert written == {"TTS_VOICE": "af_bella", "ENDPOINT_STOP_SECS": "0.5", "LLM_REASONING_EFFORT": "",
                       "HEARD_MODE": "note", "TEAPORT_TRACE": "1", "TTS_CONNECT_RETRIES": "5"}, written
    shown = client.get("/api/config", headers=H).json()["values"]["brain_env"]
    for name, text in written.items():
        assert settings.canonical(rows[name], text) == (text, None) and shown[name] == text, name
    # a pretty-printed JSON paste is compacted to the one line an env file can hold
    r = client.put("/api/config", headers=H, json={"store": "brain_env", "values": {
        "LLM_EXTRA_BODY": '{\n  "provider": {\n    "order": ["Cerebras"]\n  }\n}\n'}})
    assert r.status_code == 200, r.text
    new = open(os.path.join(etc, "brain.env")).read()
    assert config_ui.parse_env(new)["LLM_EXTRA_BODY"] == '{"provider":{"order":["Cerebras"]}}', new
    assert new.count("provider") == 1


def test_put_writes_env_and_secrets():
    client, etc, home, calls = setup()
    r = client.put("/api/config", headers=H, json={"store": "brain_env", "values": {
        "ENDPOINT_STOP_SECS": "0.5", "LLM_BASE_URL": None, "TTS_VOICE": "af_bella",
        "LLM_API_KEY": "sk-new-key", "TEAPORT_LLM_TEXT_GUARD": "off",
    }})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["written"] == ["ENDPOINT_STOP_SECS", "LLM_BASE_URL", "TEAPORT_LLM_TEXT_GUARD", "TTS_VOICE"]
    assert body["secrets"] == ["LLM_API_KEY"]
    assert len(calls) == 1 and calls[0][:2] == ("write", "brain.env")
    new = open(os.path.join(etc, "brain.env")).read()
    assert "# hand-written comment" in new and "OPERATOR_ONLY=keep me" in new
    assert "LLM_BASE_URL" not in new
    # the env-file copy would shadow the new key for every reader: it goes with the save
    assert "LLM_API_KEY" not in new and body["superseded"] == ["LLM_API_KEY"]
    assert "LLM_API_KEY" not in body["written"]
    # untouched operator lines the helper's line check must also accept
    assert "  INDENTED_BY_HAND=1\n" in new and "export EXPORTED_BY_HAND = 2\n" in new
    parsed = config_ui.parse_env(new)
    assert parsed["ENDPOINT_STOP_SECS"] == "0.5" and parsed["TTS_VOICE"] == "af_bella"
    assert parsed["TEAPORT_LLM_TEXT_GUARD"] == "0"  # the brain's reading of "off", spelled once
    key_path = os.path.join(home, "llm_key")
    assert open(key_path).read() == "sk-new-key\n"
    assert oct(os.stat(key_path).st_mode & 0o777) == "0o600"
    assert "sk-new-key" not in new
    # now GET reports the secret as set, still without the value
    r = client.get("/api/config", headers=H)
    assert r.json()["secrets"]["LLM_API_KEY"] is True and "sk-new-key" not in r.text
    # no-op write (same values) does not call sudo
    r = client.put("/api/config", headers=H, json={"store": "brain_env", "values": {"TTS_VOICE": "af_bella"}})
    assert r.status_code == 200 and len(calls) == 1
    # restart
    r = client.post("/api/restart", headers=H, json={"unit": "teaport-brain"})
    assert r.status_code == 200 and calls[-1] == ("restart", "teaport-brain", None)
    r = client.post("/api/restart", headers=H, json={"unit": "sshd"})
    assert r.status_code == 400


def test_a_secret_is_written_as_the_brain_reads_it():
    # The rule for every secret, wherever it is read from: stripped, blank is not set
    # (settings.normalize). The page writes the file by it, and the brain reads the file
    # and an env-file copy by it, so the two agree whichever one the brain finds.
    client, etc, home, calls = setup()
    r = client.put("/api/config", headers=H, json={"store": "brain_env", "values": {"LLM_API_KEY": "\t sk-padded \n"}})
    assert r.status_code == 200, r.text
    key_path = os.path.join(home, "llm_key")
    assert open(key_path).read() == "sk-padded\n"
    assert settings.secret_file("LLM_API_KEY") == "sk-padded"
    assert settings.setting("LLM_API_KEY", env={"LLM_API_KEY": "\t sk-padded \n"}) == "sk-padded"
    from teaport_brain import openclaw_client, services
    assert services.get_llm_api_key() == "sk-padded"
    for bad in ("   ", None, "sk\nx", "sk\u2028x"):
        r = client.put("/api/config", headers=H, json={"store": "brain_env", "values": {"LLM_API_KEY": bad}})
        assert r.status_code == 400 and "LLM_API_KEY" in r.json()["errors"], (bad, r.text)
    assert open(key_path).read() == "sk-padded\n"
    # OpenClaw's token: the env var, else the file, both by the same rule.
    tok = os.path.join(home, "openclaw_token")
    with open(tok, "w") as f:
        f.write("  oc-tok\n")
    os.environ.pop("OPENCLAW_GATEWAY_TOKEN", None)
    assert openclaw_client._token() == "oc-tok"
    os.environ["OPENCLAW_GATEWAY_TOKEN"] = "  "  # blank: not set, so the file
    try:
        assert openclaw_client._token() == "oc-tok"
    finally:
        os.environ.pop("OPENCLAW_GATEWAY_TOKEN")
    # The page does not save it: a host OpenClaw reads its own token from the same file only
    # when it starts, so the brain and the gateway would hold different tokens (#544).
    r = client.put("/api/config", headers=H, json={"store": "brain_env", "values": {
        "OPENCLAW_GATEWAY_TOKEN": "synthetic-new-token"}})
    assert r.status_code == 400 and "OPENCLAW_GATEWAY_TOKEN" in r.json()["errors"], r.text
    assert open(tok).read() == "  oc-tok\n"
    # GET's "is it set" uses the same rule: a blank env-file copy and a blank file are not.
    os.remove(tok)
    with open(os.path.join(etc, "brain.env"), "a") as f:
        f.write('OPENCLAW_GATEWAY_TOKEN="  "\n')
    assert client.get("/api/config", headers=H).json()["secrets"]["OPENCLAW_GATEWAY_TOKEN"] is False
    with open(tok, "w") as f:
        f.write(" \n")
    assert client.get("/api/config", headers=H).json()["secrets"]["OPENCLAW_GATEWAY_TOKEN"] is False


def test_apply_helper_rejects_junk():
    from teaport_brain import config_apply
    # every line the UI parses as KEY=value (and so preserves verbatim) passes the helper
    for line in BRAIN_ENV.splitlines() + ["KEY = spaced", "\tTAB=1", "export X=1", "# c", "   "]:
        parsed = config_ui._KV_RE.match(line) or line.strip().startswith("#") or not line.strip()
        assert bool(parsed) == bool(config_apply.LINE_RE.match(line)) == True, line
    for bad in ("rm -rf /\n", "A=1\n$(reboot)\n", "A=1\nsource /etc/x\n", "9A=1\n", "A B=1\n"):
        try:
            config_apply.write("brain.env", bad)
        except SystemExit as e:
            assert "not KEY=value" in str(e), e
        else:
            raise AssertionError(f"accepted {bad!r}")
    for name in ("../shadow", "sudoers", "brain.env.bak"):
        try:
            config_apply.write(name, "A=1\n")
        except SystemExit:
            pass
        else:
            raise AssertionError(f"accepted file {name!r}")
    try:
        config_apply.restart("sshd")
    except SystemExit:
        pass
    else:
        raise AssertionError("accepted unit sshd")


def test_apply_helper_backup_ring_spares_operator_backups():
    from teaport_brain import config_apply
    etc = tempdir("teaport-apply-")
    config_apply.ETC = etc
    mine = ["brain.env.bak-20260805", "brain.env.bak-gptoss", "brain.env.bak-20260901-154338-stopsecs"]
    for name in mine + ["brain.env"]:
        with open(os.path.join(etc, name), "w") as f:
            f.write("A=1\n")
    for i in range(config_apply.BACKUPS + 3):
        config_apply.write("brain.env", f"A={i}\n")
    names = sorted(os.listdir(etc))
    ours = [n for n in names if config_apply.BACKUP_RE.search(n)]
    assert len(ours) == config_apply.BACKUPS, names
    assert all(n in names for n in mine), names
    assert open(os.path.join(etc, "brain.env")).read() == f"A={config_apply.BACKUPS + 2}\n"


def test_unreadable_store_is_reported_not_fatal():
    appliance.require_modes_bind()   # root reads anything: skipped, by name
    client, etc, home, calls = setup()
    os.chmod(os.path.join(etc, "brain.env"), 0)
    try:
        r = client.get("/api/config", headers=H)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["unreadable"] == ["brain_env"] and "brain_env" not in body["writable"]
        assert body["values"]["brain_env"] == {} and body["values"]["engine_env"]["KOKORO_RESERVE_FPT"] == "12"
        r = client.put("/api/config", headers=H, json={"store": "brain_env", "values": {"TTS_VOICE": "af_bella"}})
        assert r.status_code == 500 and "not readable" in r.text
        assert calls == []
    finally:
        os.chmod(os.path.join(etc, "brain.env"), 0o600)


def test_secret_file_pending_for_startup_readers():
    client, etc, home, calls = setup()
    rows = config_ui._rows()
    rows["DISCORD_BOT_TOKEN"]["file"] = os.path.join(home, "discord_bot_token")
    with open(os.path.join(etc, "bridge.env"), "w") as f:
        f.write("DISCORD_BOT_TOKEN=old-token\nBRAIN_URL=ws://127.0.0.1:7861/talk\n")
    r = client.put("/api/config", headers=H, json={"store": "bridge_env", "values": {"DISCORD_BOT_TOKEN": "new-token"}})
    assert r.status_code == 200, r.text
    assert r.json()["superseded"] == ["DISCORD_BOT_TOKEN"]
    assert calls[-1][:2] == ("write", "bridge.env") and "old-token" not in calls[-1][2]
    r = client.get("/api/config", headers=H)
    body = r.json()
    assert "new-token" not in r.text and "old-token" not in r.text
    # the bridge reads its token once at login: the secret file itself is pending config
    assert body["pending"]["teaport-discord-bridge"] == ["bridge_env", "DISCORD_BOT_TOKEN"], body["pending"]
    # the brains read the LLM key per session: a rotated key is not pending for them
    assert "LLM_API_KEY" not in body["pending"].get("teaport-brain", [])


def test_opt_in_store_is_never_created_from_the_page():
    client, etc, home, calls = setup()
    r = client.put("/api/config", headers=H, json={"store": "local_audio_env", "values": {"LOCAL_AUDIO_CAPTURE_CHANNEL": "1"}})
    assert r.status_code == 409 and "not set up" in r.text
    assert calls == [] and not os.path.exists(os.path.join(etc, "local-audio.env"))
    with open(os.path.join(etc, "local-audio.env"), "w") as f:
        f.write("LOCAL_AUDIO_DEVICE=hw:CARD=Array,DEV=0\n")
    body = client.get("/api/config", headers=H).json()
    assert "local_audio_env" in body["writable"] and body["absent"] == []
    r = client.put("/api/config", headers=H, json={"store": "local_audio_env", "values": {"LOCAL_AUDIO_CAPTURE_CHANNEL": "1"}})
    assert r.status_code == 200, r.text
    assert calls[-1][:2] == ("write", "local-audio.env") and "LOCAL_AUDIO_CAPTURE_CHANNEL=1" in calls[-1][2]


class _WifiNM:
    """NetworkManager as the config page sees it (wifi.NM's methods)."""

    def __init__(self, join=(True, "", None), online=True):
        self._join, self._online, self.events = join, online, []

    def wifi_device(self): return "wlan0"
    def mac(self, dev): return "48:8f:4c:01:9e:35"
    def active(self, dev): return {"name": "home", "uuid": "u-home"}
    def active_wifi(self, dev): return "home"
    def online(self, dev): self.events.append(("online", dev)); return self._online
    def scan(self, dev): return [{"ssid": "cafe", "signal": 70, "open": False, "security": "WPA2"}]
    def up(self, profile, wait=45): self.events.append(("up", profile)); return True
    def delete(self, profile): self.events.append(("delete", profile))
    def keep(self, profile): self.events.append(("keep", profile))

    def join(self, dev, ssid, pw, hidden):
        self.events.append(("join", ssid, pw, hidden))
        return self._join


def test_wifi_section(monkeypatch=None):
    client, etc, home, calls = setup()
    from teaport_brain import wifi_setup, wifi_voice
    status_dir = tempdir()
    with open(os.path.join(status_dir, wifi_setup.STATUS_FILE), "w") as f:
        json.dump({"phase": "ap_up", "ssid": "teaport-9e35", "password": "47190352"}, f)
    old = (config_ui._wifi_nm, wifi_setup.STATUS_DIR, wifi_voice.available)
    nm = _WifiNM()
    config_ui._wifi_nm = lambda: nm
    wifi_setup.STATUS_DIR = status_dir
    wifi_voice.available = lambda: True
    try:
        assert client.get("/api/wifi").status_code == 401
        state = client.get("/api/wifi", headers=H).json()
        assert state["available"] and state["connection"] == "home" and state["online"]
        assert ("online", "wlan0") in nm.events   # through the Wi-Fi, not any uplink
        assert state["setup_last"]["phase"] == "ap_up" and "password" not in state["setup_last"]
        # The setup network's name, as the setup unit makes it: from the MAC, or the
        # flash-time name in wifi-setup.env (the brain does not load that file).
        assert state["setup_ssid"] == "teaport-9e35"
        with open(os.path.join(etc, "wifi-setup.env"), "w") as f:
            f.write("WIFI_SETUP_SSID='Teaport Kitchen'\nWIFI_SETUP_PASSWORD=k7mq-x4tn-p9wr\n")
        state = client.get("/api/wifi", headers=H).json()
        assert state["setup_ssid"] == "Teaport Kitchen" and "k7mq" not in json.dumps(state)
        os.remove(os.path.join(etc, "wifi-setup.env"))
        assert client.post("/api/wifi/scan", headers=H).json()["networks"][0]["ssid"] == "cafe"
        r = client.post("/api/wifi/connect", headers=H, json={"ssid": "cafe", "password": "short"})
        assert r.status_code == 400
        # The reason reads on after "Could not switch to <name>: " on the page.
        r = client.post("/api/wifi/connect", headers=H, json={"ssid": "é" * 17, "password": ""})
        assert r.status_code == 400 and r.json()["detail"] == "that network name is too long for Wi-Fi"
        r = client.post("/api/wifi/connect", headers=H, json={"ssid": " ", "password": ""})
        assert r.status_code == 400 and r.json()["detail"] == "enter the network's name"
        r = client.post("/api/wifi/connect", headers=H, json={"ssid": "cafe", "password": "cafepass1"})
        assert r.json() == {"ok": True, "ssid": "cafe", "error": None}
        # A switch that does not work: the new profile goes, the old network comes back.
        nm2 = _WifiNM(join=(False, "the password did not work", "u-cafe"))
        config_ui._wifi_nm = lambda: nm2
        r = client.post("/api/wifi/connect", headers=H, json={"ssid": "cafe", "password": "wrongpass"}).json()
        assert r["ok"] is False and "password" in r["error"]
        assert ("delete", "u-cafe") in nm2.events
        # Starting the offline setup network goes through the sudo helper.
        assert client.post("/api/wifi/setup", headers=H).json() == {"ok": True}
        assert ("restart", "teaport-wifi-setup", None) in calls
        wifi_voice.available = lambda: False
        assert client.post("/api/wifi/setup", headers=H).status_code == 404
        # The on-demand unit is not shown as a service that is up or down.
        assert "teaport-wifi-setup" not in client.get("/api/config", headers=H).json()["services"]
        # While the setup unit has the radio, the page neither scans, switches, nor
        # restarts it (a restart would throw away the setup in progress).
        wifi_voice.available = lambda: True

        async def setup_busy():
            return True
        config_ui._wifi_setup_busy = setup_busy
        n = len(calls)
        assert client.post("/api/wifi/scan", headers=H).status_code == 409
        assert client.post("/api/wifi/connect", headers=H, json={"ssid": "cafe", "password": "cafepass1"}).status_code == 409
        assert client.post("/api/wifi/setup", headers=H).status_code == 409
        assert len(calls) == n
    finally:
        config_ui._wifi_nm, wifi_setup.STATUS_DIR, wifi_voice.available = old


def _page_js(page: str, head: str) -> str:
    """The block of config.html's script that starts with `head`: to the `};` that closes
    it at the same indent, or the one line when `head` ends in `;`."""
    tail = r")\n" if head.endswith(";") else r"\n.*?\n\1\};)\n"
    m = re.search(r"\n( +)(" + re.escape(head) + tail, page, re.S)
    assert m, f"config.html has no {head!r}"
    return m.group(1) + m.group(2)


def _page_submits(cases: list) -> dict:
    """The config page's Connect, run under node: renderWifi's form.onsubmit with its own
    switchWifi and api(), and stubs for the rest of the section (the picked network
    "cafe", the password field, the message line, renderWifi, the confirm dialog,
    location). Each case is [BASE, answer], the answer [status, status text, content
    type, body text] or None for a fetch that rejects. {"got": [{out, pw, rendered, href}]
    -- the message line, the password field, renderWifi's message, where the page went --
    "sent": [{url, body, timeout}]}."""
    node = shutil.which("node")
    if not node:
        raise appliance.Unavailable("node is not installed")
    with open(os.path.join(config_ui.STATIC_DIR, "config.html"), encoding="utf-8") as f:
        page = f.read()
    script = (
        "(async () => {\n"
        "  let BASE = '', a = null, rendered = null;\n"
        "  const token = 't0k3n', sent = [], got = [];\n"
        "  const fetch = async (url, opts) => {\n"
        "    sent.push({ url, body: JSON.parse(opts.body), timeout: opts.signal instanceof AbortSignal });\n"
        "    if (!a) throw new TypeError('Failed to fetch');\n"
        "    return new Response(a[3], { status: a[0], statusText: a[1], headers: a[2] ? { 'content-type': a[2] } : {} });\n"
        "  };\n"
        "  const form = {}, nets = {}, other = { value: '' }, pw = { value: '' }, out = { textContent: '' };\n"
        "  const location = { href: '' };\n"
        "  const $ = () => ({ value: 'cafe' });\n"
        "  const confirmDialog = async () => true;\n"
        "  const renderWifi = (msg) => { rendered = msg; };\n"
        + _page_js(page, "const api = async (path, opts = {}) => {") + "\n"
        + _page_js(page, "const SWITCH_TIMEOUT_MS = 300000;") + "\n"
        + _page_js(page, "const switchWifi = async (ssid, password, hidden) => {") + "\n"
        + _page_js(page, "form.onsubmit = async (e) => {") + "\n"
        f"  for (const [base, answer] of {json.dumps(cases)}) {{\n"
        "    BASE = base; a = answer; rendered = null; location.href = ''; pw.value = 'cafepass1'; out.textContent = '';\n"
        "    await form.onsubmit({ preventDefault() {} });\n"
        "    got.push({ out: out.textContent, pw: pw.value, rendered, href: location.href });\n"
        "  }\n"
        "  console.log(JSON.stringify({ got, sent }));\n"
        "})();\n")
    r = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def _page_consts(names: list) -> str:
    """The config page's one-line `const NAME = ...;` definitions for `names`, as source."""
    with open(os.path.join(config_ui.STATIC_DIR, "config.html"), encoding="utf-8") as f:
        page = f.read()
    out = []
    for name in names:
        m = re.search(r"^ *(const " + re.escape(name) + r" = .*;)$", page, re.M)
        assert m, f"config.html has no one-line const {name}"
        out.append(m.group(1))
    return "\n".join(out)


def _node(script: str):
    node = shutil.which("node")
    if not node:
        raise appliance.Unavailable("node is not installed")
    r = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_the_none_box_writes_empty_and_unticking_puts_the_value_back():
    """A text row whose `empty` makes "" a value (LOCAL_AUDIO_WAKE_WORDS): its "none" box,
    as the page runs it under node with a stand-in DOM. Ticked, the edit is "" and the
    field greyed; unticked, the value in the file comes back, so a save keeps the owner's
    own wake words instead of falling back to the default (#559 review 6)."""
    with open(os.path.join(config_ui.STATIC_DIR, "config.html"), encoding="utf-8") as f:
        page = f.read()
    script = (
        "const h = (tag, attrs = {}, ...kids) => ({ tag, ...attrs, kids,\n"
        "  disabled: !!attrs.disabled, checked: !!attrs.checked, value: attrs.value });\n"
        "const edits = {};\n"
        "const file = { LOCAL_AUDIO_WAKE_WORDS: 'hey tea, tea port' };\n"
        "const original = (name) => name in file ? file[name] : null;\n"
        "const current = (name) => name in edits ? edits[name] : original(name);\n"
        "const setEdit = (name, value) => { if (value === original(name)) delete edits[name]; else edits[name] = value; };\n"
        "const data = { secrets: {} };\n"
        + _page_js(page, "const control = (row, writable) => {") + "\n"
        "const row = { name: 'LOCAL_AUDIO_WAKE_WORDS', type: 'string', tier: 'setup', default: 'wake up',\n"
        "  empty: 'none: listen without a wake word (the voice wake)' };\n"
        "const [input, label] = control(row, true);\n"
        "const tick = label.kids[0];\n"
        "const out = [{ value: input.value, disabled: input.disabled, checked: tick.checked }];\n"
        "tick.onchange({ target: { checked: true } });\n"
        "out.push({ edit: edits.LOCAL_AUDIO_WAKE_WORDS, has: 'LOCAL_AUDIO_WAKE_WORDS' in edits, value: input.value, disabled: input.disabled });\n"
        "tick.onchange({ target: { checked: false } });\n"
        "out.push({ has: 'LOCAL_AUDIO_WAKE_WORDS' in edits, value: input.value, disabled: input.disabled });\n"
        "file.LOCAL_AUDIO_WAKE_WORDS = ''; delete edits.LOCAL_AUDIO_WAKE_WORDS;\n"
        "const [input2, label2] = control(row, true);\n"
        "out.push({ value: input2.value, disabled: input2.disabled, checked: label2.kids[0].checked });\n"
        "label2.kids[0].onchange({ target: { checked: false } });\n"
        "out.push({ edit: edits.LOCAL_AUDIO_WAKE_WORDS, has: 'LOCAL_AUDIO_WAKE_WORDS' in edits, value: input2.value });\n"
        "file.LOCAL_AUDIO_WAKE_WORDS = 'hey tea, tea port'; delete edits.LOCAL_AUDIO_WAKE_WORDS;\n"
        "const [input3, label3] = control(row, true);\n"
        "input3.value = 'hey kettle'; input3.oninput({ target: input3 });\n"
        "label3.kids[0].onchange({ target: { checked: true } });\n"
        "label3.kids[0].onchange({ target: { checked: false } });\n"
        "out.push({ edit: edits.LOCAL_AUDIO_WAKE_WORDS, value: input3.value, disabled: input3.disabled });\n"
        "console.log(JSON.stringify(out));\n")
    got = _node(script)
    assert got[0] == {"value": "hey tea, tea port", "disabled": False, "checked": False}, got
    assert got[1] == {"edit": "", "has": True, "value": "", "disabled": True}, got
    assert got[2] == {"has": False, "value": "hey tea, tea port", "disabled": False}, got
    # Set to none in the file: ticked; unticked, the field is unset (the default).
    assert got[3] == {"value": "", "disabled": True, "checked": True}, got
    assert got[4] == {"edit": None, "has": True, "value": ""}, got
    # Words typed and not yet saved come back too (review nit), not the file's.
    assert got[5] == {"edit": "hey kettle", "value": "hey kettle", "disabled": False}, got


def test_the_page_shows_only_cards_with_something_on_show():
    """The filter, as the page runs it: a row shows if it is a setup row, the tuning switch
    is on, it is being edited, or a search finds it (then whatever its tier); a card is
    drawn when a row in it shows, except one for a part the box has not set up, which
    waits for the switch or a search."""
    cases = [
        # rowShown(tier, edited, text, showAll, q)
        ["row", "setup", False, "llm_model", False, ""],
        ["row", "tuning", False, "tts_pacing", False, ""],
        ["row", "tuning", True, "tts_pacing", False, ""],     # an edit keeps it (and its card)
        ["row", "tuning", False, "tts_pacing", True, ""],
        ["row", "diag", False, "ledger_trace", False, "ledger"],
        ["row", "setup", False, "llm_model", False, "ledger"],
        # cardShown(visible, absent, showAll, q)
        ["card", 0, False, False, ""],                          # a tuning-only card, switch off
        ["card", 3, False, False, ""],
        ["card", 2, True, False, ""],                           # not set up on this box
        ["card", 2, True, True, ""],
        ["card", 1, True, False, "volume"],
        ["card", 0, True, True, ""],
    ]
    got = _node(_page_consts(["rowShown", "cardShown"]) + "\n"
                f"console.log(JSON.stringify({json.dumps(cases)}.map(([k, ...a]) =>"
                " k === 'row' ? rowShown(...a) : cardShown(...a))));")
    assert got == [True, False, True, True, True, False,
                   False, True, False, True, True, False], got


def test_every_section_links_to_its_heading_in_the_settings_reference():
    """Each card's Docs link (docsUrl) lands on its group's heading in the generated
    Settings reference: the title is a heading there, and the anchor is the one Starlight
    makes of it (github-slugger: lowercased, punctuation but - and _ dropped, spaces to -)."""
    from teaport_brain import config_schema
    titles = [g["title"] for g in config_schema.load()["groups"]]
    urls = _node(_page_consts(["DOCS", "docsUrl"]) + "\n"
                 f"console.log(JSON.stringify({json.dumps(titles)}.map(docsUrl)));")
    ref = os.path.join(os.path.dirname(config_ui.STATIC_DIR), "..", "..", "docs", "src",
                       "content", "docs", "reference", "settings.md")
    with open(ref, encoding="utf-8") as f:
        headings = {line[3:].strip() for line in f if line.startswith("## ")}
    for title, url in zip(titles, urls):
        assert title in headings, f"{title!r} is no heading in settings.md"
        slug = re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-")
        assert url == "https://docs.teaspoon.tech/reference/settings/#" + slug, (title, url)


def test_the_page_shows_why_the_brain_did_not_switch():
    """#271: a switch the brain refuses -- 409, the box is already in setup mode; 400, the
    password's length -- shows the brain's reason (its `detail`) as it gave it, and keeps
    the form as it was. "Lost the box" is only for a fetch with no answer, the box gone
    mid-switch. The page's own Connect runs under node, against the brain's own answers."""
    client, etc, home, calls = setup()
    front = FastAPI()  # the same routes on the front door (gateway_server), for its 401
    front.include_router(config_ui.router, prefix="/settings")
    old = (config_ui._wifi_nm, config_ui._wifi_setup_busy)

    def answer(r):
        return [r.status_code, r.reason_phrase, r.headers.get("content-type"), r.text]

    def connect(password="cafepass1", **kw):
        return client.post("/api/wifi/connect", json={"ssid": "cafe", "password": password}, **kw)

    cases = {}
    try:
        config_ui._wifi_nm = lambda: _WifiNM()
        cases["joined"] = ["", answer(connect(headers=H))]
        config_ui._wifi_nm = lambda: _WifiNM(join=(False, "the password did not work", "u-cafe"))
        cases["undone"] = ["", answer(connect(headers=H))]
        r = connect("short", headers=H)
        assert r.status_code == 400 and r.json() == {"detail": "Wi-Fi passwords are 8 to 63 characters"}
        cases["short"] = ["", answer(r)]

        async def setup_busy():
            return True
        config_ui._wifi_setup_busy = setup_busy
        # The reason is in `detail`, the field the page reads.
        r = connect(headers=H)
        assert r.status_code == 409 and r.json() == {"detail": config_ui._SETUP_BUSY}
        assert r.headers["content-type"] == "application/json"
        cases["busy"] = ["", answer(r)]
        r = connect()
        assert r.status_code == 401 and r.json() == {"detail": "bad or missing token"}
        cases["no token"] = ["", answer(r)]
        # The front door's Settings session runs out after an hour (SESSION_SECS).
        r = TestClient(front).post("/settings/api/wifi/connect", json={"ssid": "cafe", "password": "cafepass1"})
        assert r.status_code == 401 and r.json() == {"detail": "no Settings session"}
        cases["session over"] = ["/settings", answer(r)]
    finally:
        config_ui._wifi_nm, config_ui._wifi_setup_busy = old
    # What else can come back: Caddy's 502 with the brain down, over HTTP/2 (no status
    # text, no body); SettingsGuard's plain-text 404; a reason that looks like markup; a
    # 200 cut off before its body; and no answer at all.
    cases["proxy"] = ["/settings", [502, "", None, ""]]
    cases["guard"] = ["", [404, "Not Found", "text/plain; charset=utf-8", "Not Found"]]
    cases["markup"] = ["", [409, "Conflict", "application/json", json.dumps({"detail": "<b>x</b> & y"})]]
    cases["cut off"] = ["", [200, "OK", "application/json", ""]]
    cases["gone"] = ["", None]
    ran = _page_submits(list(cases.values()))
    got = dict(zip(cases, ran["got"]))
    # What the page sends, with its timeout (a hung request ends as "lost").
    assert ran["sent"] == [{"url": base + "/api/wifi/connect", "timeout": True,
                            "body": {"ssid": "cafe", "password": "cafepass1", "hidden": False}}
                           for base, _ in cases.values()]

    switching = "Switching to cafe… this can take a few minutes."

    def refused(text, href=""):  # the form as it was: the password still in its field
        return {"out": text, "pw": "cafepass1", "rendered": None, "href": href}

    def tried(text):  # the section read again, the password field cleared
        return {"out": switching, "pw": "", "rendered": text, "href": ""}

    lost = refused("Lost the box while it switched networks. If it joined cafe, find it there "
                   "(teaport.local); if not, it went back to its old network.")
    assert got == {
        "joined": tried("Connected to cafe."),
        "undone": tried("Could not switch to cafe: the password did not work. "
                        "The box went back to its previous network."),
        "short": refused("Could not switch to cafe: Wi-Fi passwords are 8 to 63 characters."),
        "busy": refused("Could not switch to cafe: this box is already in setup mode."),
        "no token": refused("Could not switch to cafe: bad or missing token."),
        # As load() does: to the code page.
        "session over": refused("Could not switch to cafe: no Settings session.", href="/settings"),
        "proxy": refused("Could not switch to cafe: the box answered 502."),
        "guard": refused("Could not switch to cafe: the box answered 404 Not Found."),
        # As text: the message line's textContent, markup and all.
        "markup": refused("Could not switch to cafe: <b>x</b> & y."),
        "cut off": lost,
        "gone": lost,
    }, got
    # renderWifi's message goes in as text too: h() makes a text node of it.
    with open(os.path.join(config_ui.STATIC_DIR, "config.html"), encoding="utf-8") as f:
        assert "h('p', { class: 'wifi-msg', 'aria-live': 'polite' }, msg || '')" in f.read()


def test_wifi_setup_busy_reads_the_unit_and_its_pending_start():
    import asyncio
    seen, answers = [], {}

    async def fake_run(*argv, stdin=None):
        seen.append(argv)
        return 0, answers.get(argv[1], ""), ""
    old = config_ui._run
    config_ui._run = fake_run
    busy = _REAL_WIFI_SETUP_BUSY  # setup() replaces the module's
    try:
        answers.update({"show": "inactive\n", "list-units": ""})
        assert asyncio.run(busy()) is False
        assert seen[-1][-1] == "teaport-config-restart-teaport-wifi-setup-*.timer"
        assert "--state=waiting" in seen[-1]
        answers["list-units"] = "teaport-config-restart-teaport-wifi-setup-1.timer loaded active waiting x\n"
        assert asyncio.run(busy()) is True
        answers.update({"show": "activating\n", "list-units": ""})
        assert asyncio.run(busy()) is True
    finally:
        config_ui._run = old


def test_apply_helper_stop_also_cancels_a_scheduled_start():
    from teaport_brain import config_apply
    seen = []
    old = config_apply.subprocess.run
    config_apply.subprocess.run = lambda argv, check: seen.append(argv)
    try:
        config_apply.stop("teaport-wifi-setup")
        try:
            config_apply.stop("teaport-brain")
            raise AssertionError("stop accepted a unit outside STOPPABLE")
        except SystemExit:
            pass
    finally:
        config_apply.subprocess.run = old
    assert seen == [["systemctl", "stop", "--no-block", "--",
                     "teaport-config-restart-teaport-wifi-setup-*.timer", "teaport-wifi-setup"]]


if __name__ == "__main__":
    # Every test_ function, in the order it is defined: a hand-kept list left
    # test_wifi_setup_busy_reads_the_unit_and_its_pending_start unrun from 1f8840e on.
    appliance.run_tests([fn for name, fn in list(globals().items()) if name.startswith("test_")])
