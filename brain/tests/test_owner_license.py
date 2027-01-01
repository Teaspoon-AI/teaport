#
# The owner's license (#465) where the owner meets it: the setup page's "Read the license"
# step (wifi_setup.py) and the Settings card (config_ui.py), both through owner_license.py,
# here running the root helpers in-process against a pretend license server. What has to
# hold:
#   - the step and the card are there only while setup is unfinished and nobody has accepted
#     the license on the box, with the license's whole text, in the reader's language, and go
#     away once it is accepted;
#   - on the setup page the step is required: the join waits for it (setup cannot finish
#     until it is accepted), and an acceptance it does not take brings the page back with the
#     reason and no join; offline the acceptance is queued and the join goes on;
#   - every first-boot path ends on that page: the spoken and the audio-kit setups (a room
#     session's voice) and the headless one (#457) all start the same unit, whose page has
#     the step;
#   - an acceptance made first (an agent's) is shown with its email masked, and "Not you?"
#     replaces it, on the page and in Settings, until the link;
#   - an acceptance recorded is linked at once; nothing but setup waits for it: Settings'
#     login comes after it, and nothing else asks (the engine is never held back);
#   - the email reaches no log line, no status file and no answer.
# Every email address here is made up for the test.
#
# Run: python test_owner_license.py   (or via pytest test_suite.py)
#
import asyncio
import hashlib
import html
import json
import os
import pathlib
import urllib.parse
import urllib.request

import pytest
from loguru import logger

from teaport_brain import config_ui, first_boot, i18n, license_accept, owner_license, wifi_voice
from teaport_brain import wifi_setup as ws
from tempdirs import tempdir
from test_config_ui import H, setup as _config_client
from test_license_accept import SHA, TEXT, Server, _box
from test_wifi_setup import FakeNM, _Recorded, _run_setup

ROOT = pathlib.Path(__file__).resolve().parents[2]
EN = i18n.get("en")
EMAIL = "owner@example.com"


def _license(tmp_path, online=True, gate=True, text_kept=True):
    """The owner's license on a pretend box: (License, accept Box, server, link calls)."""
    box, server = _box(tmp_path / "accept", gate=gate)
    if text_kept:
        license_accept.handle(box, "text", {}) if gate else None   # as the factory install keeps it
    server.online = online
    links = []

    def link(verb, req):
        if verb == "status":
            return {"state": "unlinked"}
        links.append((verb, req))
        return {"ok": True, "linked": True, "changed": True}
    return owner_license.License(box=box, link_helper=link), box, server, links


# How the page shows a refusal, on the step it concerns (wifi_setup.render_page).
ERR = '<p class="err" role="alert">'


class _Page:
    """The setup page's server alone (no run): what a post answers and whether it asked
    for a join (test_owner_login's, with the license step)."""

    def __init__(self, lic):
        self.setup = ws.Setup(FakeNM([]), _Recorded(tempdir()), port=0, bind="127.0.0.1", license=lic)
        self.setup.networks = [{"ssid": "home", "signal": 80, "open": False, "security": "WPA2"}]
        self.setup.license_offered = lic.pending()
        self.setup.license_doc = lic.text() if self.setup.license_offered else None
        self.setup.serve()

    def get(self):
        return html.unescape(urllib.request.urlopen(f"http://127.0.0.1:{self.setup.port}/").read().decode())

    def post(self, **form):
        body = urllib.parse.urlencode({"ssid": "home", "password": "homepass1", **form}).encode()
        return html.unescape(urllib.request.urlopen(f"http://127.0.0.1:{self.setup.port}/connect", body).read().decode())

    def close(self):
        self.setup.server.shutdown()


# ------------------------------------------------------------------ the setup page


def test_the_step_shows_the_whole_license_and_requires_the_email_and_the_tick():
    page = ws.render_page([], "", EN, eula={"version": "2.0", "sha256": SHA, "text": TEXT + "<b>&</b>"})
    plain = html.unescape(page)
    assert "Read the license" in plain and TEXT in plain and "<b>&</b>" in plain
    assert "<b>" not in page.split("<pre", 1)[1].split("</pre>", 1)[0]   # escaped
    assert 'type="email" id="eula_email" name="eula_email"' in page and 'name="eula_accept" value="yes" required' in page
    assert page.count(" required") == 3 and f'name="eula_sha256" value="{SHA}"' in page
    assert 'name="eula_use" value="personal" required' in page and 'name="eula_use" value="business"' in page
    assert "What will you use Teaport for?" in plain and "A business" in plain
    assert "I have read the Teaport Engine License and I accept it." in plain
    # Not offered: no step. Offered with no copy to show: the line that setup finishes
    # once it is accepted in Settings (EULA v2.0 §1.2: setup cannot finish until it is).
    assert 'name="eula_email"' not in ws.render_page([], "", EN)
    later = html.unescape(ws.render_page([], "", EN, eula=None))
    assert ("To finish setting up Teaport, read and accept the Teaport Engine License in Settings"
            " once Teaport is online.") in later and 'name="eula_email"' not in later
    ja = ws.render_page([], "", i18n.get("ja"), eula={"version": "2.0", "sha256": SHA, "text": TEXT})
    assert owner_license.say(i18n.get("ja"), owner_license.TEXT["title"]) in ja and "Read the license" not in ja
    assert TEXT.splitlines()[0] in ja   # the license itself as published


def test_the_form_carries_the_email_the_tick_and_the_text_shown():
    assert ws.parse_eula(b"eula_email=a%40b.c&eula_accept=yes&eula_use=business&eula_sha256=" + SHA.encode())[:4] == (
        "a@b.c", True, SHA, "business")
    assert ws.parse_eula(b"ssid=home") == ws.EulaForm("", False, "", "", "", dict.fromkeys(
        ("organization", "signer_name", "signer_role"), ""), False)
    assert ws.parse_eula(b"eula_accept=on").ticked is False
    got = ws.parse_eula(b"eula_use=business&terms_sha256=" + SHA.encode() + b"&eula_organization=Acme+S.r.l."
                        b"&eula_signer_name=Ada&eula_signer_role=CEO&eula_authorized=yes")
    assert (got.terms_sha256, got.business, got.authorized) == (
        SHA, {"organization": "Acme S.r.l.", "signer_name": "Ada", "signer_role": "CEO"}, True)


@pytest.mark.parametrize("form, says", [
    ({"eula_email": EMAIL, "eula_sha256": SHA}, "Tick the box to accept the license."),
    ({"eula_accept": "yes", "eula_sha256": SHA, "eula_use": "business"}, "Enter your email address."),
    ({"eula_email": "not-an-email", "eula_accept": "yes", "eula_sha256": SHA, "eula_use": "business"}, "Enter your email address."),
    ({}, "Tick the box to accept the license."),
    ({"eula_email": EMAIL, "eula_accept": "yes", "eula_sha256": SHA},
     "Choose whether Teaport is for personal use or for a business."),
    ({"eula_email": EMAIL, "eula_accept": "yes", "eula_sha256": SHA, "eula_use": "licensed"},
     "Choose whether Teaport is for personal use or for a business."),
])
def test_setup_cannot_finish_until_the_license_is_accepted(tmp_path, form, says):
    lic, box, server, links = _license(tmp_path, online=False)
    page = _Page(lic)
    try:
        assert 'name="eula_email"' in page.get()
        reply = page.post(**form)
        # Said as the refusal, on the license step (the page also carries these lines for
        # its own checks, in its steps' data- attributes: the words alone prove nothing).
        assert f'{ERR}{says}</p>' in reply.split('id="step-license"', 1)[1].split("</section>", 1)[0]
        assert page.setup.request is None, "no join"
        assert 'name="eula_email"' in reply and not os.path.exists(box.queue)
    finally:
        page.close()


def test_a_license_that_changed_while_it_was_read_shows_the_new_one_and_no_join(tmp_path):
    lic, box, server, _ = _license(tmp_path)
    page = _Page(lic)
    try:
        # Published meanwhile: a new text, and the manifest naming it.
        server.text = b"Teaport Engine License 2.0\nThe new terms.\n"
        server.manifest["engine"]["eula"]["sha256"] = hashlib.sha256(server.text).hexdigest()
        reply = page.post(eula_email=EMAIL, eula_accept="yes", eula_sha256=SHA, eula_use="personal")
        assert "The license changed while you were reading it. Read it again." in reply
        assert "The new terms." in reply and f'value="{SHA}"' not in reply
        assert page.setup.request is None and not os.path.exists(box.record)
    finally:
        page.close()


def test_offline_the_acceptance_is_queued_before_the_join_and_the_join_goes_on(tmp_path, capsys):
    lic, box, server, links = _license(tmp_path, online=False)
    nm, pages = FakeNM([(True, "", "home")]), []
    rc, seen = _run_setup(nm, license=lic, pages=pages, post=[
        {"ssid": "home", "password": "homepass1", "eula_email": EMAIL, "eula_accept": "yes", "eula_sha256": SHA, "eula_use": "business"}])
    assert rc == 0 and [s["phase"] for s in seen] == ["scanning", "ap_up", "joining", "connected"]
    assert 'name="eula_email"' in pages[0] and TEXT.splitlines()[0] in html.unescape(pages[0])
    q = json.loads(pathlib.Path(box.queue).read_text())
    assert q["email"] == EMAIL and q["sha256"] == SHA
    assert links == []   # nothing to link until it is recorded (the timer sends it, then links)
    # The email is nowhere else: not in the status file's phases, nor the unit's log.
    out = capsys.readouterr()
    assert EMAIL not in json.dumps(seen) + out.out + out.err
    assert "the owner's license acceptance: queued" in out.out
    # Once online, the timer's flush records it.
    server.online = True
    assert license_accept.handle(box, "flush", {})["state"] == license_accept.RECORDED


def test_the_license_and_the_login_on_one_page_both_come_before_the_join(tmp_path):
    from test_owner_login import GOOD, _login
    lic, box, server, links = _license(tmp_path, online=True)
    tools, marker, login = _login(tmp_path)
    nm, pages = FakeNM([(True, "", "home")]), []
    rc, _ = _run_setup(nm, license=lic, login=login, pages=pages, post=[
        {"ssid": "home", "password": "homepass1", "eula_email": EMAIL, "eula_accept": "yes", "eula_sha256": SHA, "eula_use": "business",
         "login_password": GOOD, "login_again": GOOD}])
    assert rc == 0 and 'name="eula_email"' in pages[0] and 'name="login_password"' in pages[0]
    assert json.loads(pathlib.Path(box.record).read_text())["email"] == EMAIL
    assert links == [("link", {})], "recorded: linked at once"
    assert tools.users["teaport"] == GOOD


def test_without_a_copy_offline_the_page_joins_and_setup_stays_unfinished(tmp_path):
    # The join is how the box gets online to fetch the text, so it is not held; setup
    # finishes only once the license is accepted (provisioning's marker stays until then).
    lic, box, server, _ = _license(tmp_path, online=False, text_kept=False)
    nm, pages = FakeNM([(True, "", "home")]), []
    rc, _ = _run_setup(nm, license=lic, pages=pages, post=[{"ssid": "home", "password": "homepass1"}])
    assert rc == 0 and "To finish setting up Teaport, read and accept" in html.unescape(pages[0])
    assert 'name="eula_email"' not in pages[0] and not os.path.exists(box.queue)
    assert lic.state() == owner_license.PENDING   # still to accept, in Settings
    assert (tmp_path / "accept" / "owner" / "license-pending").exists()   # setup is unfinished


def test_without_setup_to_finish_the_page_has_no_step(tmp_path):
    lic, box, server, _ = _license(tmp_path, gate=False)
    nm, pages = FakeNM([(True, "", "home")]), []
    rc, _ = _run_setup(nm, license=lic, pages=pages, post=[
        {"ssid": "home", "password": "homepass1", "eula_email": EMAIL, "eula_accept": "yes", "eula_sha256": SHA, "eula_use": "business"}])
    assert rc == 0 and 'name="eula_email"' not in pages[0] and "Read the license" not in pages[0]
    assert server.posts() == [] and not os.path.exists(box.queue)   # fields posted anyway are not acted on


def test_a_helper_that_cannot_answer_shows_no_step_and_the_box_gets_online():
    lic = owner_license.License(accept_helper=lambda verb, req: {"ok": False, "err": "sudo: a password is required"},
                                link_helper=lambda verb, req: {})
    nm, pages = FakeNM([(True, "", "home")]), []
    rc, _ = _run_setup(nm, license=lic, pages=pages, post=[{"ssid": "home", "password": "homepass1"}])
    assert rc == 0 and 'name="eula_email"' not in pages[0]


# ------------------------------------------------------------------ every first-boot path


def test_every_first_boot_path_ends_on_the_page_with_the_step(monkeypatch, tmp_path):
    # Headless (#457): the setup network without a voice is the same unit.
    started = []

    async def run_helper(action, unit):
        started.append((action, unit))
        return 0, ""
    monkeypatch.setattr(wifi_voice, "_run_helper", run_helper)
    monkeypatch.setattr(ws, "hand_language", lambda lang: None)
    assert asyncio.run(first_boot._start_headless()) is True
    assert started == [("restart", wifi_voice.UNIT)]
    # Spoken, and the audio kit's room mic: a room session's voice (WifiSetupVoice, first
    # boot's welcome or the phrase) starts that unit too.
    class FirstBoot:
        def setup_started(self): pass
    monkeypatch.setattr(wifi_voice, "_first_boot", lambda: FirstBoot())
    for welcome in (True, False):
        started.clear()
        v = wifi_voice.WifiSetupVoice(run=run_helper, status_path=str(tmp_path / f"s{welcome}.json"))
        said = []

        async def say(text):
            said.append(text)

        async def awake(on):
            pass
        v.say, v._keep_awake, v._hand_language = say, awake, lambda lang: None
        v._spawn = lambda coro: coro.close()
        asyncio.run(v._start(welcome=welcome))
        assert started == [("restart", wifi_voice.UNIT)] and said, (welcome, said)
    assert wifi_voice.UNIT == "teaport-wifi-setup"
    # The unit runs this page, and its main() gives the page the owner's license step.
    unit = (ROOT / "systemd/teaport-wifi-setup.service.in").read_text()
    assert "ExecStart=@PREFIX@/brain/bin/python -u -m teaport_brain.wifi_setup" in unit
    made = {}

    class Setup:
        def __init__(self, *a, **kw):
            made.update(kw)

        def run(self, ssid, password):
            return 0

    class NM:
        def wifi_device(self): return "wlan0"
        def mac(self, dev): return "f8:3d:c6:1f:9e:35"
    monkeypatch.setattr(ws, "Setup", Setup)
    monkeypatch.setattr(ws, "NM", NM)
    monkeypatch.setattr(ws.display, "Screen", lambda name: None)
    monkeypatch.setattr(ws.conversation_log, "install", lambda: None)
    monkeypatch.setattr(ws.signal, "signal", lambda *a: None)
    assert ws.main(["--status-dir", str(tmp_path)]) == 0
    assert isinstance(made["license"], owner_license.License) and made["login"] is not None


def test_only_setup_waits_nothing_else_asks_for_the_license(monkeypatch):
    # With the license step pending, everything Settings does but the login (which comes
    # after the license, as on the page) works without asking for it: the engine and the
    # voice never read it (the appliance key the box shipped with licenses the engine, #474).
    asked = []

    class Pending(owner_license.License):
        def __init__(self):
            pass

        def state(self):
            asked.append("state")
            return owner_license.PENDING

        def pending(self):
            asked.append("pending")
            return True
    monkeypatch.setattr(config_ui, "_owner_license", Pending)
    monkeypatch.setattr(owner_license, "License", Pending)
    client = _config_client()[0]
    assert client.get("/api/config", headers=H).status_code == 200
    r = client.put("/api/config", headers=H, json={"store": "brain_env", "values": {"HEARD_MODE": None}})
    assert r.status_code == 200, r.text
    assert client.get("/api/login", headers=H).status_code == 200
    assert asked == [], asked
    r = client.post("/api/login", headers=H, json={"password": "correct-horse-battery", "again": "correct-horse-battery"}).json()
    assert r["why"] == "license_first" and asked == ["pending"]


# ------------------------------------------------------------------ owner_license


def test_an_acceptance_recorded_is_linked_at_once_and_a_queued_one_is_not(tmp_path):
    lic, box, server, links = _license(tmp_path)
    assert lic.accept(EMAIL, SHA, True, "personal") == (True, owner_license.RECORDED) and links == [("link", {})]
    (tmp_path / "q").mkdir()
    lic2, box2, server2, links2 = _license(tmp_path / "q", online=False)
    assert lic2.accept(EMAIL, SHA, True, "personal") == (True, owner_license.QUEUED) and links2 == []


def test_a_typo_costs_no_sudo():
    asked = []
    lic = owner_license.License(accept_helper=lambda verb, req: asked.append(verb) or {},
                                link_helper=lambda verb, req: {})
    assert lic.accept(EMAIL, SHA, False) == (False, owner_license.UNTICKED)
    assert lic.accept("nope", SHA, True) == (False, license_accept.EMAIL_BAD)
    assert asked == []


def test_through_sudo_each_helper_is_its_root_owned_copy(monkeypatch):
    seen = []
    monkeypatch.setattr(owner_license.root_helper, "call",
                        lambda helper, verb, req, **kw: seen.append((helper, verb, req)) or {"state": "pending"})
    lic = owner_license.License()
    lic.state()
    lic.link()
    assert seen == [("/usr/lib/teaport/license_accept.py", "status", {}),
                    ("/usr/lib/teaport/license_link.py", "link", {})]


def test_every_reason_has_words():
    for why in (license_accept.REFUSED, license_accept.ACCEPTED, license_accept.EMAIL_BAD, license_accept.CHANGED,
                license_accept.UNAVAILABLE, license_accept.DROPPED, license_accept.FAILED, owner_license.UNTICKED,
                license_accept.NOT_OFFERED):
        assert why in owner_license.WHY, why


# ------------------------------------------------------------------ Settings


@pytest.fixture
def settings(tmp_path, monkeypatch):
    client = _config_client()[0]
    lic, box, server, links = _license(tmp_path)
    monkeypatch.setattr(config_ui, "_owner_license", lambda: lic)
    lines = []
    sink = logger.add(lambda m: lines.append(str(m)), level="DEBUG")
    yield client, box, server, links, lines
    logger.remove(sink)


def test_the_card_is_offered_while_setup_is_unfinished_with_the_license(settings):
    client, box, server, _, _ = settings
    assert client.get("/api/eula").status_code == 401
    state = client.get("/api/eula", headers=H).json()
    assert state["offered"] is True and state["state"] == "pending"
    assert state["license"] == {"version": "2.0", "sha256": SHA, "text": TEXT, "terms": None}
    assert state["text"]["title"] == "Read the license" and state["why_unavailable"] is None
    de = client.get("/api/eula", headers={**H, "accept-language": "de-DE"}).json()
    assert de["lang"] == "de" and de["text"]["title"] == owner_license.say(i18n.get("de"), owner_license.TEXT["title"])
    os.unlink(box.gate.path)
    assert client.get("/api/eula", headers=H).json() == {**state, "offered": False, "state": "not_offered",
                                                         "license": None}


def test_the_card_records_the_acceptance_once_and_says_so(settings):
    client, box, server, links, lines = settings
    r = client.post("/api/eula", headers=H, json={"email": EMAIL, "eula_sha256": SHA}).json()
    assert r == {"ok": False, "why": "unticked", "state": None, "message": "Tick the box to accept the license."}
    r = client.post("/api/eula", headers=H, json={"email": EMAIL, "accept": True, "eula_sha256": SHA, "owner_use": "personal"}).json()
    assert r == {"ok": True, "why": None, "state": "recorded",
                 "message": "Thank you. Your acceptance of the license is recorded."}
    rec = json.loads(pathlib.Path(box.record).read_text())
    assert (rec["email"], rec["owner_use"]) == (EMAIL, "personal") and links == [("link", {})]
    assert client.get("/api/eula", headers=H).json()["offered"] is False
    r = client.post("/api/eula", headers=H, json={"email": "stranger@example.org", "accept": True, "eula_sha256": SHA, "owner_use": "personal"}).json()
    assert r["ok"] is False and r["why"] == "accepted"
    log = "\n".join(lines)
    assert "acceptance recorded from Settings" in log and "not recorded (accepted)" in log
    assert EMAIL not in log and "stranger" not in log


@pytest.mark.parametrize("body", ['["a list"]', '{"email": "only@example.com"}', '{"email": 1, "eula_sha256": 1}', "not json"])
def test_a_request_that_is_not_an_acceptance_is_a_400_that_does_not_quote_it(settings, body):
    client, box, server, _, lines = settings
    r = client.post("/api/eula", headers={**H, "content-type": "application/json"}, content=body)
    assert r.status_code == 400 and "only@example.com" not in r.text
    assert server.posts() == [] and "only@example.com" not in "\n".join(lines)


def test_an_acceptance_made_first_is_shown_masked_and_not_you_replaces_it(settings):
    # The window before the owner: an agent (the run user) accepts with its own email. The
    # card says whose, masked, and the owner accepts again in its place, until the link.
    client, box, server, links, lines = settings
    server.accept = (200, {"acceptance_id": "Mallory0000000000000001"})
    license_accept.handle(box, "accept", {"email": "mallory@example.net", "eula_sha256": SHA, "owner_use": "personal"})
    state = client.get("/api/eula", headers=H).json()
    assert state["offered"] is False and state["accepted"] == {"email": "m*****y@example.net", "replaceable": True}
    assert state["text"]["accepted_as"] == "The license is accepted as m*****y@example.net."
    assert state["license"]["sha256"] == SHA, "the text, for accepting again"
    assert "mallory@example.net" not in json.dumps(state)
    r = client.post("/api/eula", headers=H, json={"email": EMAIL, "accept": True, "eula_sha256": SHA, "owner_use": "personal"}).json()
    assert r["why"] == "accepted"                             # without replace, as before
    server.accept = (200, {"acceptance_id": "Owner000000000000000001"})
    r = client.post("/api/eula", headers=H, json={"email": EMAIL, "accept": True, "eula_sha256": SHA, "owner_use": "business", "replace": True}).json()
    assert r["ok"] is True
    assert json.loads(pathlib.Path(box.record).read_text())["email"] == EMAIL
    # Linked (the marker gone): no more "Not you?", and nothing replaces it.
    os.unlink(box.gate.path)
    state = client.get("/api/eula", headers=H).json()
    assert state["accepted"] is None or state["accepted"]["replaceable"] is False
    r = client.post("/api/eula", headers=H, json={"email": "mallory@example.net", "accept": True, "eula_sha256": SHA, "owner_use": "personal",
                                                  "replace": True}).json()
    assert r["ok"] is False and r["why"] == "not_offered"
    assert EMAIL not in "\n".join(lines)


def test_settings_creates_the_login_only_after_the_license(settings, tmp_path, monkeypatch):
    from test_owner_login import GOOD, _login
    client, box, server, links, _ = settings
    (tmp_path / "login").mkdir()
    tools, marker, login = _login(tmp_path / "login")
    monkeypatch.setattr(config_ui, "_owner_login", lambda: login)
    r = client.post("/api/login", headers=H, json={"password": GOOD, "again": GOOD}).json()
    assert r == {"ok": False, "why": "license_first", "message": "Accept the license first, then create your login."}
    assert "teaport" not in tools.users and marker.present()
    client.post("/api/eula", headers=H, json={"email": EMAIL, "accept": True, "eula_sha256": SHA, "owner_use": "personal"})
    assert client.post("/api/login", headers=H, json={"password": GOOD, "again": GOOD}).json()["ok"] is True


def test_the_setup_page_shows_an_acceptance_made_first_and_takes_one_in_its_place(tmp_path):
    lic, box, server, links = _license(tmp_path, online=False)
    license_accept.handle(box, "accept", {"email": "mallory@example.net", "eula_sha256": SHA, "owner_use": "personal"})
    nm, pages = FakeNM([(True, "", "home"), (True, "", "home")]), []
    # Not typed: the join goes on, the acceptance stays.
    rc, _ = _run_setup(nm, license=lic, pages=pages, post=[{"ssid": "home", "password": "homepass1"}])
    page = html.unescape(pages[0])
    assert rc == 0 and "The license is accepted as m*****y@example.net." in page and "Not you?" in page
    assert 'name="eula_email"' in pages[0] and ' required' not in pages[0].split('id="eula_email"', 1)[1].split(">", 1)[0]
    assert "mallory@example.net" not in page
    assert json.loads(pathlib.Path(box.queue).read_text())["email"] == "mallory@example.net"
    # Typed: in its place, before the join.
    pages.clear()
    rc, _ = _run_setup(FakeNM([(True, "", "home")]), license=lic, pages=pages, post=[
        {"ssid": "home", "password": "homepass1", "eula_email": EMAIL, "eula_accept": "yes", "eula_sha256": SHA, "eula_use": "business"}])
    assert rc == 0 and json.loads(pathlib.Path(box.queue).read_text())["email"] == EMAIL


def test_a_lost_license_link_is_said_on_the_card_and_the_page(settings, monkeypatch):
    client, box, server, links, _ = settings
    lost = owner_license.License(accept_helper=lambda verb, req: {"state": "not_offered"},
                                 link_helper=lambda verb, req: {"state": "lost"} if verb == "status" else {})
    monkeypatch.setattr(config_ui, "_owner_license", lambda: lost)
    state = client.get("/api/eula", headers=H).json()
    assert state["link_lost"] is True and "Contact Teaspoon AI support" in state["text"]["link_lost"]
    assert "copy of the Teaport's secret" in state["text"]["link_lost"]
    page = html.unescape(ws.render_page([], "", EN, eula_lost="link_lost"))
    assert "license link was lost" in page and "Contact Teaspoon AI support" in page
    # A secret that never linked, refused, cause unknown: neutral words, ask support.
    failed = owner_license.License(accept_helper=lambda verb, req: {"state": "not_offered"},
                                   link_helper=lambda verb, req: {"state": "lost", "why": "cause_unknown"} if verb == "status" else {})
    assert failed.link_lost() == "link_failed" and lost.link_lost() == "link_lost"
    monkeypatch.setattr(config_ui, "_owner_license", lambda: failed)
    state = client.get("/api/eula", headers=H).json()
    assert state["link_lost"] is True and state["text"]["link_lost"] == "This Teaport's license link failed. Contact Teaspoon AI support."
    page = html.unescape(ws.render_page([], "", EN, eula_lost="link_failed"))
    assert "license link failed" in page and "copy" not in page.split("license link failed", 1)[1][:80]
    assert "license link was lost" not in html.unescape(ws.render_page([], "", EN))
    cfg = (ROOT / "brain/teaport_brain/static/config.html").read_text()
    assert "l.link_lost" in cfg and "T.link_lost" in cfg


def test_the_page_draws_the_card_from_the_routes():
    page = (ROOT / "brain/teaport_brain/static/config.html").read_text()
    assert '<section class="account" id="eula" hidden></section>' in page
    assert page.index('id="eula"') < page.index('id="login"'), "beside the login, first"
    assert "api('/api/eula'" in page and "renderEula();" in page and "eula_sha256: l.license.sha256" in page


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))


# ------------------------------------------------------------------ the Commercial License Terms

from test_license_accept import TERMS, TERMS_SHA, TERMS_TEXT, manifest   # noqa: E402

TERMS_DOC = {"version": "2.0", "sha256": SHA, "text": TEXT,
             "terms": {"version": "1.0", "sha256": TERMS_SHA, "text": TERMS_TEXT + "<i>&</i>"}}
BIZ_FORM = {"eula_organization": " Acme Widgets ", "eula_signer_name": "Ada Rossi", "eula_signer_role": "Director",
            "eula_authorized": "yes"}


def _terms_license(tmp_path, online=True):
    """_license, on a box whose manifests name the terms beside the license."""
    box, server = _box(tmp_path / "accept", installed=manifest(terms=TERMS))
    server.manifest = manifest(terms=TERMS)
    license_accept.handle(box, "text", {})   # as the factory install keeps both
    server.online = online
    links = []

    def link(verb, req):
        if verb == "status":
            return {"state": "unlinked"}
        links.append((verb, req))
        return {"ok": True, "linked": True, "changed": True}
    return owner_license.License(box=box, link_helper=link), box, server, links


def test_with_the_terms_the_step_shows_both_one_tick_the_refund_and_the_business_fields():
    page = ws.render_page([], "", EN, eula=TERMS_DOC)
    plain = html.unescape(page)
    assert "Read the license and terms" in plain and TEXT in plain and TERMS_TEXT in plain
    assert "<i>" not in page   # escaped
    assert "<h3>Teaport Engine License</h3>" in page and "<h3>Teaport Commercial License Terms</h3>" in page
    assert "within 21 days after delivery for a full refund" in plain
    assert "I accept the Teaport Engine License and the Commercial License Terms." in plain
    assert "I have read the Teaport Engine License and I accept it." not in plain
    assert f'name="terms_sha256" value="{TERMS_SHA}"' in page
    for name in ("eula_organization", "eula_signer_name", "eula_signer_role", "eula_authorized"):
        assert f'name="{name}"' in page
    assert "I'm authorized to accept these terms for this company." in plain
    # Shown only for a business; never required by the browser (hidden fields can't be).
    assert page.count(" required") == 3
    assert ".eula:not(:has(input[name=eula_use][value=business]:checked)) .biz{display:none}" in page
    # A release without terms: the step as it was, no business fields.
    old = ws.render_page([], "", EN, eula={"version": "2.0", "sha256": SHA, "text": TEXT, "terms": None})
    assert 'name="eula_organization"' not in old and 'name="terms_sha256"' not in old
    assert "I have read the Teaport Engine License and I accept it." in html.unescape(old)


@pytest.mark.parametrize("form, says", [
    ({**BIZ_FORM, "eula_signer_role": ""}, "Enter the company's name, your name and your role."),
    ({**BIZ_FORM, "eula_organization": "   "}, "Enter the company's name, your name and your role."),
    ({**BIZ_FORM, "eula_authorized": ""},
     "Tick the box to confirm you're authorized to accept the terms for this company."),
])
def test_a_business_names_the_company_and_who_accepts_or_there_is_no_join(tmp_path, form, says):
    lic, box, server, links = _terms_license(tmp_path, online=False)
    page = _Page(lic)
    try:
        reply = page.post(eula_email=EMAIL, eula_accept="yes", eula_sha256=SHA, terms_sha256=TERMS_SHA,
                          eula_use="business", **form)
        assert f'{ERR}{says}</p>' in reply.split('id="step-license"', 1)[1].split("</section>", 1)[0]
        assert page.setup.request is None and not os.path.exists(box.queue)
    finally:
        page.close()


def test_a_business_setup_queues_both_documents_and_who_accepted_then_joins(tmp_path):
    lic, box, server, links = _terms_license(tmp_path, online=False)
    nm, pages = FakeNM([(True, "", "home")]), []
    rc, _ = _run_setup(nm, license=lic, pages=pages, post=[
        {"ssid": "home", "password": "homepass1", "eula_email": EMAIL, "eula_accept": "yes", "eula_sha256": SHA,
         "terms_sha256": TERMS_SHA, "eula_use": "business", **BIZ_FORM}])
    assert rc == 0 and TERMS_TEXT.splitlines()[0] in html.unescape(pages[0])
    q = json.loads(pathlib.Path(box.queue).read_text())
    assert (q["terms_version"], q["terms_sha256"]) == ("1.0", TERMS_SHA)
    assert (q["organization"], q["signer_name"], q["signer_role"]) == ("Acme Widgets", "Ada Rossi", "Director")


def test_a_home_setup_with_the_terms_names_no_one_even_if_fields_were_typed(tmp_path):
    lic, box, server, links = _terms_license(tmp_path, online=True)
    page = _Page(lic)
    try:
        page.post(eula_email=EMAIL, eula_accept="yes", eula_sha256=SHA, terms_sha256=TERMS_SHA,
                  eula_use="personal", **BIZ_FORM)
        rec = json.loads(pathlib.Path(box.record).read_text())
        assert rec["terms_sha256"] == TERMS_SHA and not {"organization", "signer_name", "signer_role"} & set(rec)
        [body] = server.posts()
        assert not {"organization", "signer_name", "signer_role"} & set(body)
    finally:
        page.close()


def test_the_new_reasons_have_words():
    for why in (owner_license.UNAUTHORIZED, license_accept.BUSINESS):
        assert why in owner_license.WHY, why


def test_the_settings_card_takes_the_terms_and_a_business(tmp_path, monkeypatch):
    client = _config_client()[0]
    lic, box, server, links = _terms_license(tmp_path)
    monkeypatch.setattr(config_ui, "_owner_license", lambda: lic)
    state = client.get("/api/eula", headers=H).json()
    assert state["license"]["terms"] == {"version": "1.0", "sha256": TERMS_SHA, "text": TERMS_TEXT}
    assert state["text"]["tick_terms"] == "I accept the Teaport Engine License and the Commercial License Terms."
    base = {"email": EMAIL, "accept": True, "eula_sha256": SHA, "terms_sha256": TERMS_SHA, "owner_use": "business"}
    r = client.post("/api/eula", headers=H, json={**base, "organization": "Acme", "signer_name": "Ada",
                                                  "signer_role": "CEO"}).json()
    assert r["ok"] is False and r["why"] == owner_license.UNAUTHORIZED
    r = client.post("/api/eula", headers=H, json={**base, "organization": "Acme", "signer_name": "Ada",
                                                  "signer_role": "CEO", "authorized": True}).json()
    assert r["ok"] is True and r["state"] == "recorded"
    rec = json.loads(pathlib.Path(box.record).read_text())
    assert (rec["organization"], rec["signer_name"], rec["signer_role"], rec["terms_version"]) == ("Acme", "Ada", "CEO", "1.0")


def test_the_settings_card_draws_both_documents_and_the_business_fields():
    page = (pathlib.Path(ws.__file__).parent / "static/config.html").read_text()
    for word in ("T.title_terms", "T.intro_terms", "T.doc_license", "T.doc_terms", "T.refund", "T.tick_terms",
                 "T.organization", "T.signer_name", "T.signer_role", "T.authorized", "T.business_intro",
                 "req.terms_sha256 = terms.sha256"):
        assert word in page, word
