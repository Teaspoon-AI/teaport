#
# The owner's login (#421) where the owner meets it: the setup page's "Create your login"
# step (wifi_setup.py) and the Settings card (config_ui.py), both through owner_login.py,
# here running the root helper in-process against pretend account tools. What has to hold:
#   - the step and the card are there only while a login is pending, in the reader's
#     language, and go away once it exists;
#   - on the setup page the step is required while a login is pending; the login is made
#     as the form arrives, before the join; a password it does not take, or a create that
#     fails, brings the page back with the reason and no join; a second tap while the
#     first is under way gets the "joining" page; a post from another site is refused;
#   - the password reaches no log line, no status file, no page and no answer.
# All passwords here are made up for the test.
#
# Run: python test_owner_login.py   (or via pytest test_suite.py)
#
import html
import http.client
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest
from loguru import logger

from teaport_brain import config_ui, i18n, login_apply, owner_login
from teaport_brain import wifi_setup as ws
from tempdirs import tempdir
from test_login_apply import FakeTools, _box
from test_wifi_setup import FakeNM, _Recorded, _run_setup
from test_config_ui import H, setup as _config_client

GOOD = "correct-horse-battery"   # a made-up password
S = owner_login.Secret
EN = i18n.get("en")


def _login(tmp_path, **kw):
    tools, ops, marker = _box(tmp_path, **kw)
    return tools, marker, owner_login.Login(ops=ops, marker=marker)


# ------------------------------------------------------------------ the setup page


def _refused(reply: str, says: str) -> bool:
    """The page (unescaped) says `says` as a refusal, on the login step. The words alone
    prove nothing: the page carries them for its own checks, in its steps' data-
    attributes (wifi_setup.render_page)."""
    step = reply.split('id="step-login"', 1)[-1].split("</section>", 1)[0]
    return f'<p class="err" role="alert">{says}</p>' in step


def test_the_step_is_on_the_page_only_while_a_login_is_pending():
    page = html.unescape(ws.render_page([], "", EN, login=True))
    assert 'name="login_password"' in page and 'name="login_again"' in page
    assert page.count('autocomplete="new-password"') == 2
    assert "Create your login" in page and "Your username is teaport." in page
    assert "Use at least 12 characters." in page and "later" not in page
    assert page.count('required minlength="12"') == 2
    # The form's button goes grey on the first tap: a second one posts nothing.
    # (and the saving line shows, and the phone's time zone goes with it: #558)
    assert "onsubmit=\"this.querySelector('button[type=submit]').disabled=true;" in page
    assert 'name="login_password"' not in ws.render_page([], "", EN)
    # A password manager saves it as the login's (#508), and the owner can see what the
    # phone suggested and is asked to keep it: the phone's setup window may save nothing.
    assert 'id="login_username" value="teaport" autocomplete="username" readonly' in page
    assert "login_password.type=login_again.type=this.checked?'text':'password'" in page
    assert "write it down, or keep it in a password manager" in page
    assert 'name="username"' not in page    # not part of the form: nothing new is posted
    ja = ws.render_page([], "", i18n.get("ja"), login=True)
    assert owner_login.say(i18n.get("ja"), owner_login.TEXT["title"]) in ja
    assert "Create your login" not in ja and "teaport" in ja


def test_the_form_carries_both_passwords_as_typed_and_hidden():
    password, again = ws.parse_login(b"ssid=home&login_password=+a+b+&login_again=x")
    assert (password.reveal(), again.reveal()) == (" a b ", "x")
    assert repr(password) == str(again) == "Secret(***)"
    assert [x.reveal() for x in ws.parse_login(b"ssid=home")] == ["", ""]


def test_a_login_made_with_the_wifi_choice_comes_before_the_join(tmp_path, capsys):
    tools, marker, login = _login(tmp_path)
    nm, pages = FakeNM([(True, "", "home")]), []
    rc, seen = _run_setup(nm, login=login, pages=pages, post=[
        {"ssid": "home", "password": "homepass1", "login_password": GOOD, "login_again": GOOD}])
    assert rc == 0 and [s["phase"] for s in seen] == ["scanning", "ap_up", "joining", "connected"]
    assert 'name="login_password"' in pages[0]
    assert "Your login is ready. Sign in as teaport" in pages[1]
    assert tools.users["teaport"] == GOOD and not marker.present()
    assert ("join", "home", "homepass1", False) in nm.events   # the Wi-Fi's own password
    # Nowhere else: not in the status file's phases, nor the unit's log.
    out = capsys.readouterr()
    assert GOOD not in json.dumps(seen) + out.out + out.err
    assert "the owner's login: created" in out.out


def test_while_a_login_is_pending_the_step_is_required(tmp_path):
    tools, marker, login = _login(tmp_path)
    page = _Page(login)
    try:
        reply = page.post()
        assert _refused(reply, "Your password needs at least 12 characters.") and page.setup.request is None
        assert not tools.changes() and marker.present()
    finally:
        page.close()


def test_a_helper_that_cannot_answer_shows_no_step_and_the_box_gets_online():
    login = owner_login.Login(helper=lambda verb, req: {"ok": False, "err": "sudo: a password is required"})
    nm, pages = FakeNM([(True, "", "home")]), []
    rc, _ = _run_setup(nm, login=login, pages=pages, post=[{"ssid": "home", "password": "homepass1"}])
    assert rc == 0 and 'name="login_password"' not in pages[0]


def test_without_a_pending_login_the_page_has_no_step(tmp_path):
    tools, marker, login = _login(tmp_path, marker=False)
    nm, pages = FakeNM([(True, "", "home")]), []
    rc, _ = _run_setup(nm, login=login, pages=pages, post=[
        {"ssid": "home", "password": "homepass1", "login_password": GOOD, "login_again": GOOD}])
    assert rc == 0 and 'name="login_password"' not in pages[0]
    assert not tools.changes()   # fields posted anyway are not acted on


class _Page:
    """The setup page's server alone (no run): what a post answers and whether it asked
    for a join."""

    def __init__(self, login):
        self.setup = ws.Setup(FakeNM([]), _Recorded(tempdir()), port=0, bind="127.0.0.1", login=login)
        self.setup.networks = [{"ssid": "home", "signal": 80, "open": False, "security": "WPA2"}]
        self.setup.login_offered = login.pending()
        self.setup.serve()

    def post(self, headers=None, **form):
        body = urllib.parse.urlencode({"ssid": "home", "password": "homepass1", **form}).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{self.setup.port}/connect", body, headers=headers or {})
        return html.unescape(urllib.request.urlopen(req).read().decode())

    def close(self):
        self.setup.server.shutdown()


@pytest.mark.parametrize("again, password, says", [
    (GOOD + "!", GOOD, "The two passwords don't match."),
    ("", GOOD, "The two passwords don't match."),
    ("short-one", "short-one", "Your password needs at least 12 characters."),
])
def test_a_password_it_does_not_take_brings_the_page_back_and_no_join(tmp_path, capsys, again, password, says):
    tools, marker, login = _login(tmp_path)
    page = _Page(login)
    try:
        reply = page.post(login_password=password, login_again=again)
        assert _refused(reply, says) and 'name="login_password"' in reply and page.setup.request is None
        assert password not in reply and not tools.changes()
        reply = page.post(login_password=GOOD, login_again=GOOD)   # fixed: on it goes
        assert "Teaport is joining" in reply and page.setup.request == ("home", "homepass1", False)
        assert tools.users["teaport"] == GOOD
    finally:
        page.close()
    out = capsys.readouterr()
    assert GOOD not in out.out + out.err and password not in out.out + out.err


def test_a_create_that_fails_keeps_the_step_and_one_that_exists_drops_it(tmp_path):
    tools, marker, login = _login(tmp_path, fail=["chpasswd"])
    page = _Page(login)
    try:
        reply = page.post(login_password=GOOD, login_again=GOOD)
        assert "Teaport couldn't create your login. You can connect now" in reply
        assert 'name="login_password"' in reply and page.setup.request is None
        assert "teaport" not in tools.users and marker.present()
        # Someone else made it meanwhile (the known window; the marker went with it): said,
        # and the step goes.
        tools.fail.clear()
        tools.users["teaport"] = "someone-elses"
        marker.remove()
        reply = page.post(login_password=GOOD, login_again=GOOD)
        assert "This Teaport already has a login." in reply and 'name="login_password"' not in reply
        assert tools.users["teaport"] == "someone-elses" and page.setup.request is None
        assert "Teaport is joining" in page.post()   # the Wi-Fi alone now
    finally:
        page.close()


def test_after_a_system_failure_the_step_can_be_skipped_for_this_run(tmp_path):
    tools, marker, login = _login(tmp_path, fail=["chpasswd"])
    page = _Page(login)
    try:
        # A password the owner can fix keeps the step required.
        reply = page.post(login_password="short-one", login_again="short-one")
        assert _refused(reply, "Your password needs at least 12 characters.") and 'required minlength' in reply
        # A failure that is the system's: said, and the fields are no longer required.
        reply = page.post(login_password=GOOD, login_again=GOOD)
        assert ("Teaport couldn't create your login. You can connect now and create it later "
                "in Settings.") in reply
        assert 'name="login_password"' in reply and "required" not in reply
        # Empty now connects; the login waits for the settings (still pending).
        reply = page.post()
        assert "Teaport is joining" in reply and "Your login is ready" not in reply
        assert page.setup.request == ("home", "homepass1", False) and marker.present()
    finally:
        page.close()


def test_after_a_system_failure_a_typed_password_is_still_checked_and_tried(tmp_path):
    tools, marker, login = _login(tmp_path, fail=["chpasswd"])
    page = _Page(login)
    try:
        page.post(login_password=GOOD, login_again=GOOD)                 # the failure
        reply = page.post(login_password=GOOD, login_again=GOOD + "x")   # a typo: said
        assert _refused(reply, "The two passwords don't match.") and page.setup.request is None
        tools.fail.clear()
        reply = page.post(login_password=GOOD, login_again=GOOD)         # works this time
        assert "Your login is ready" in reply and tools.users["teaport"] == GOOD
    finally:
        page.close()


class _SlowLogin(owner_login.Login):
    """A login whose create waits for `go`, then answers `result` (a helper reply)."""

    def __init__(self, result):
        self.go, self.started, self.creates = threading.Event(), threading.Event(), 0

        def helper(verb, req):
            if verb == "status":
                return {"state": "pending"}
            self.creates += 1
            self.started.set()
            self.go.wait(10)
            return result
        super().__init__(helper=helper)


def _two_taps(page, login):
    """The first tap in a thread, held in its create; the second tap meanwhile. Both
    answers, once the first is let go."""
    first = {}
    thread = threading.Thread(target=lambda: first.update(
        reply=page.post(login_password=GOOD, login_again=GOOD)))
    thread.start()
    assert login.started.wait(5)
    second = {}
    tap = threading.Thread(target=lambda: second.update(reply=page.post(login_password=GOOD, login_again=GOOD)))
    tap.start()
    time.sleep(0.3)
    assert "reply" not in second            # it waits for the first one's answer
    login.go.set()
    thread.join(10)
    tap.join(10)
    return first["reply"], second["reply"]


def test_a_second_tap_gets_the_first_ones_failure_and_nothing_joins(tmp_path):
    login = _SlowLogin({"ok": False, "why": "failed"})
    page = _Page(login)
    try:
        first, second = _two_taps(page, login)
        assert "couldn't create your login" in first and "couldn't create your login" in second
        assert "Teaport is joining" not in second and page.setup.request is None
        assert login.creates == 1
    finally:
        page.close()


def test_a_second_tap_gets_the_first_ones_success(tmp_path):
    login = _SlowLogin({"ok": True, "username": "teaport"})
    page = _Page(login)
    try:
        first, second = _two_taps(page, login)
        for reply in (first, second):
            assert "Teaport is joining" in reply and "Your login is ready" in reply
        assert page.setup.request == ("home", "homepass1", False) and login.creates == 1
        # A tap after the join is asked for: the joining page, and nothing made again.
        assert "Teaport is joining" in page.post(login_password=GOOD, login_again=GOOD)
        assert login.creates == 1
    finally:
        page.close()


def test_a_second_tap_that_waits_too_long_hears_the_login_is_still_being_made(tmp_path, monkeypatch):
    monkeypatch.setattr(ws, "POST_WAIT_SECS", 0.3)
    login = _SlowLogin({"ok": True, "username": "teaport"})
    page = _Page(login)
    try:
        thread = threading.Thread(target=lambda: page.post(login_password=GOOD, login_again=GOOD))
        thread.start()
        assert login.started.wait(5)
        reply = page.post(login_password=GOOD, login_again=GOOD)
        assert "Creating your login…" in reply and "Teaport is joining" not in reply
        login.go.set()
        thread.join(10)
    finally:
        page.close()


def test_a_join_begins_even_when_its_answer_never_reaches_the_phone(tmp_path, monkeypatch):
    # The phone left while the login was made (the sheet closed, the screen locked): the
    # answer fails to go out, and the join must begin all the same, or every later tap
    # would hear "joining" while nothing joins.
    tools, marker, login = _login(tmp_path)
    page = _Page(login)

    def gone(*a, **kw):
        raise BrokenPipeError("the phone left")
    monkeypatch.setattr(ws, "render_joining", gone)
    try:
        with pytest.raises((urllib.error.URLError, ConnectionError, http.client.HTTPException)):
            page.post(login_password=GOOD, login_again=GOOD)
        assert page.setup.request == ("home", "homepass1", False) and page.setup.wake.is_set()
        assert tools.users["teaport"] == GOOD
    finally:
        page.close()


def _from(page, source, method):
    """A request from `source` (an address of this machine) to the page: its status, or
    None when the connection was dropped unanswered."""
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(5)
        s.bind((source, 0))
        s.connect(("127.0.0.1", page.setup.port))
        form = urllib.parse.urlencode({"ssid": "home", "password": "homepass1",
                                       "login_password": GOOD, "login_again": GOOD}).encode()
        s.sendall((f"{method} /connect HTTP/1.1\r\nHost: 10.42.0.1\r\n"
                   "Content-Type: application/x-www-form-urlencoded\r\n"
                   f"Content-Length: {len(form) if method == 'POST' else 0}\r\n\r\n").encode()
                  + (form if method == "POST" else b""))
        try:
            reply = s.recv(64)
        except ConnectionResetError:
            return None
        return int(reply.split()[1]) if reply else None


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_only_a_client_on_the_setup_network_is_answered(tmp_path, method):
    # Linux takes a packet for any of its addresses on any interface: a host on the box's
    # LAN can route 10.42.0.1 to it. The page answers only its own subnet (on the box the
    # setup network's, 10.42.0.0/24; here, bound to 127.0.0.1, 127.0.0.0/24).
    tools, marker, login = _login(tmp_path)
    page = _Page(login)
    try:
        assert _from(page, "127.0.1.7", method) is None          # another subnet: dropped
        assert not tools.changes() and page.setup.request is None
        assert _from(page, "127.0.0.9", method) == 200           # on the setup network
    finally:
        page.close()


def test_the_page_answers_the_setup_networks_subnet_on_the_box():
    server = ws._Server.__new__(ws._Server)   # its subnet, without binding 10.42.0.1 here
    server._clients = ws.ipaddress.ip_network(f"{ws.AP_ADDRESS}/{ws.AP_PREFIX}", strict=False)
    assert str(server._clients) == "10.42.0.0/24"
    assert server.verify_request(None, ("10.42.0.57", 51000))
    for outside in ("192.168.1.20", "10.42.1.5", "127.0.0.1", "not-an-address"):
        assert not server.verify_request(None, (outside, 51000))


def _raw(page, method, host, headers=(), body=b""):
    conn = http.client.HTTPConnection("127.0.0.1", page.setup.port, timeout=5)
    try:
        conn.putrequest(method, "/connect" if method == "POST" else "/hotspot-detect.html", skip_host=True)
        conn.putheader("Host", host)
        for k, v in headers:
            conn.putheader(k, v)
        conn.putheader("Content-Length", str(len(body)))
        conn.endheaders(body)
        r = conn.getresponse()
        return r.status, r.getheader("Location"), r.read().decode()
    finally:
        conn.close()


@pytest.mark.parametrize("host, own", [
    ("10.42.0.1", True), ("10.42.0.1:80", True), ("Teaport-9E35.local", True),
    ("captive.apple.com", False),            # a captive probe: sent to the page's own name
    ("connectivitycheck.gstatic.com", False),
    ("evil.example", False),                 # a name rebound to the box (dnsmasq answers all)
    ("", False),
])
def test_the_page_answers_only_under_its_own_names(tmp_path, host, own):
    tools, marker, login = _login(tmp_path)
    page = _Page(login)
    page.setup.avahi_name = "teaport-9e35"
    try:
        status, location, _ = _raw(page, "GET", host)
        assert (status, location) == ((200, None) if own else (302, "http://10.42.0.1/"))
    finally:
        page.close()


@pytest.mark.parametrize("host, headers, refused", [
    ("10.42.0.1", {"Origin": "http://evil.example"}, True),
    ("10.42.0.1", {"Origin": "https://evil.example:8443"}, True),
    ("10.42.0.1", {"Origin": "http://10.42.0.1.evil.example"}, True),
    ("10.42.0.1", {"Sec-Fetch-Site": "cross-site"}, True),
    ("10.42.0.1", {"Origin": "http://10.42.0.1", "Sec-Fetch-Site": "cross-site"}, True),
    # DNS rebinding: evil.example's page, rebound to the box, posts as its own origin.
    ("evil.example", {"Origin": "http://evil.example"}, True),
    ("evil.example", {}, True),
    # A captive probe's name is not the page's: the sheet was sent to 10.42.0.1 first.
    ("captive.apple.com", {"Origin": "http://captive.apple.com"}, True),
    ("10.42.0.1", {}, False),                                    # no Origin at all
    # "null": some captive browsers -- and a sandboxed frame on any site (old iOS), so only
    # with a Sec-Fetch-Site that says the post is the page's own.
    ("10.42.0.1", {"Origin": "null"}, True),
    ("10.42.0.1", {"Origin": "null", "Sec-Fetch-Site": "same-site"}, True),
    ("10.42.0.1", {"Origin": "null", "Sec-Fetch-Site": "cross-site"}, True),
    ("10.42.0.1", {"Origin": "null", "Sec-Fetch-Site": "same-origin"}, False),
    ("10.42.0.1", {"Origin": "null", "Sec-Fetch-Site": "none"}, False),
    ("10.42.0.1", {"Origin": "http://10.42.0.1"}, False),
    ("10.42.0.1:80", {"Origin": "http://10.42.0.1:80"}, False),
    ("teaport-9e35.local", {"Origin": "http://Teaport-9E35.local"}, False),
    ("10.42.0.1", {"Origin": "http://10.42.0.1", "Sec-Fetch-Site": "same-origin"}, False),
])
def test_a_post_that_is_not_the_pages_own_is_refused(tmp_path, host, headers, refused):
    tools, marker, login = _login(tmp_path)
    page = _Page(login)
    page.setup.avahi_name = "teaport-9e35"
    form = urllib.parse.urlencode({"ssid": "" if not refused else "home", "password": "homepass1",
                                   "login_password": GOOD, "login_again": GOOD}).encode()
    try:
        status, _, body = _raw(page, "POST", host, [*headers.items(),
                               ("Content-Type", "application/x-www-form-urlencoded")], form)
        if refused:
            assert status == 403 and not tools.changes() and page.setup.request is None
        else:   # through to the form's own checks: a missing network is said, nothing made
            assert status == 200 and not tools.changes()
            assert ('<p class="err" role="alert">Pick a network, or type its name under Other.</p>'
                    in html.unescape(body))
    finally:
        page.close()


def test_the_ios_captive_sheet_gets_the_page_and_posts_to_it(tmp_path):
    # captive.apple.com is sent to the page's own name; the sheet then posts there.
    tools, marker, login = _login(tmp_path)
    page = _Page(login)
    try:
        status, location, _ = _raw(page, "GET", "captive.apple.com")
        assert status == 302 and location == "http://10.42.0.1/"
        status, _, body = _raw(page, "GET", "10.42.0.1")
        assert status == 200 and 'action="/connect' in body
        form = urllib.parse.urlencode({"ssid": "home", "password": "homepass1",
                                       "login_password": GOOD, "login_again": GOOD}).encode()
        status, _, body = _raw(page, "POST", "10.42.0.1", [("Origin", "http://10.42.0.1"),
                               ("Content-Type", "application/x-www-form-urlencoded")], form)
        assert status == 200 and "Your login is ready" in html.unescape(body)
    finally:
        page.close()


def test_a_traceback_that_prints_its_variables_never_shows_the_password(monkeypatch):
    # loguru's diagnose (TEAPORT_LOG_CONVERSATIONS=1) prints the variables of each frame.
    lines = []
    sink = logger.add(lambda m: lines.append(str(m)), level="DEBUG", diagnose=True, backtrace=True)

    class Popen:
        def __init__(self, *a, **kw):
            self.returncode = None

        def communicate(self, *a, **kw):
            raise RuntimeError("the pipe broke")

        def wait(self, timeout=None):
            return 0
    monkeypatch.setattr(owner_login.root_helper.subprocess, "Popen", Popen)
    password, again = owner_login.Secret(GOOD), owner_login.Secret(GOOD)
    try:
        try:
            owner_login.Login().create(password, again)
        except RuntimeError:
            logger.exception("the login failed")
    finally:
        logger.remove(sink)
    out = "\n".join(lines)
    assert "the pipe broke" in out and "Secret(***)" in out and GOOD not in out


# ------------------------------------------------------------------ Settings


@pytest.fixture
def settings(tmp_path, monkeypatch):
    client = _config_client()[0]
    tools, marker, login = _login(tmp_path)
    monkeypatch.setattr(config_ui, "_owner_login", lambda: login)
    lines = []
    sink = logger.add(lambda m: lines.append(str(m)), level="DEBUG")
    yield client, tools, marker, lines
    logger.remove(sink)


def test_the_card_is_offered_while_a_login_is_pending(settings):
    client, tools, marker, _ = settings
    assert client.get("/api/login").status_code == 401
    state = client.get("/api/login", headers=H).json()
    assert state["offered"] is True and state["username"] == "teaport"
    assert state["text"]["title"] == "Create your login"
    assert state["text"]["intro"].endswith("Your username is teaport.")
    es = client.get("/api/login", headers={**H, "accept-language": "es-MX"}).json()
    assert es["lang"] == "es" and es["text"]["title"] == owner_login.say(i18n.get("es"), owner_login.TEXT["title"])
    marker.remove()
    assert client.get("/api/login", headers=H).json()["offered"] is False


def test_the_card_creates_the_login_once_and_says_so(settings):
    client, tools, marker, lines = settings
    r = client.post("/api/login", headers=H, json={"password": GOOD, "again": GOOD + "x"}).json()
    assert r == {"ok": False, "why": "mismatch", "message": "The two passwords don't match."}
    r = client.post("/api/login", headers=H, json={"password": GOOD, "again": GOOD}).json()
    assert r["ok"] is True and r["message"].startswith("Your login is ready. Sign in as teaport")
    assert tools.users["teaport"] == GOOD
    assert client.get("/api/login", headers=H).json()["offered"] is False
    r = client.post("/api/login", headers=H, json={"password": GOOD, "again": GOOD}).json()
    assert r["ok"] is False and r["why"] == "exists" and r["message"] == "This Teaport already has a login."
    # The log has the outcomes, and never the password.
    log = "\n".join(lines)
    assert "the owner's login created from Settings" in log and "not created (exists)" in log
    assert GOOD not in log


@pytest.mark.parametrize("body", ['["a list"]', '{"password": "only-one-of-them"}',
                                  '{"password": 1, "again": 1}', "not json"])
def test_a_request_that_is_not_two_passwords_is_a_400_that_does_not_quote_it(settings, body):
    client, tools, _, lines = settings
    r = client.post("/api/login", headers={**H, "content-type": "application/json"}, content=body)
    assert r.status_code == 400 and "only-one-of-them" not in r.text
    assert not tools.changes() and "only-one-of-them" not in "\n".join(lines)


def test_a_create_already_under_way_is_said_as_progress(settings, monkeypatch):
    client = settings[0]
    busy = owner_login.Login(helper=lambda verb, req: {"ok": False, "err": "another", "why": "busy"})
    monkeypatch.setattr(config_ui, "_owner_login", lambda: busy)
    r = client.post("/api/login", headers=H, json={"password": GOOD, "again": GOOD}).json()
    assert r == {"ok": False, "why": "busy", "message": "Creating your login…"}


# ------------------------------------------------------------------ Settings: change (#508)

NEW = "a-brand-new-passphrase"   # made up


def test_once_the_login_exists_the_card_changes_its_password(settings):
    client, tools, marker, lines = settings
    assert client.post("/api/login", headers=H, json={"password": GOOD, "again": GOOD}).json()["ok"]
    state = client.get("/api/login", headers=H).json()
    assert state["offered"] is False and state["change"] is True
    assert state["text"]["title"] == "Your login" and state["text"]["current"] == "Current password"
    r = client.post("/api/login/password", headers=H,
                    json={"current": GOOD, "password": NEW, "again": NEW + "x"}).json()
    assert r == {"ok": False, "why": "mismatch", "message": "The two new passwords don't match."}
    r = client.post("/api/login/password", headers=H,
                    json={"current": "not-the-password", "password": NEW, "again": NEW}).json()
    assert r == {"ok": False, "why": "wrong", "message": "That isn't your current password."}
    assert tools.users["teaport"] == GOOD
    r = client.post("/api/login/password", headers=H,
                    json={"current": GOOD, "password": NEW, "again": NEW}).json()
    assert r["ok"] is True and r["message"] == "Your password is changed. Sign in as teaport with the new one."
    assert tools.users["teaport"] == NEW
    log = "\n".join(lines)
    assert "password changed from Settings" in log and "not changed (wrong)" in log
    assert GOOD not in log and NEW not in log and "not-the-password" not in log


def test_the_change_card_needs_the_token_and_three_passwords(settings):
    client, tools, _, lines = settings
    body = {"current": GOOD, "password": NEW, "again": NEW}
    assert client.post("/api/login/password", json=body).status_code == 401
    for bad in ({"password": NEW, "again": NEW}, {**body, "current": 1}, ["a list"]):
        r = client.post("/api/login/password", headers=H, json=bad)
        assert r.status_code == 400 and NEW not in r.text
    assert not tools.changes() and NEW not in "\n".join(lines)


def test_before_the_login_exists_there_is_no_change_card(settings):
    client, _, marker, _ = settings
    assert client.get("/api/login", headers=H).json()["change"] is False   # pending
    marker.remove()
    state = client.get("/api/login", headers=H).json()                     # none at all
    assert state["offered"] is False and state["change"] is False


def test_a_change_never_asks_the_helper_for_a_typo_and_keeps_its_codes():
    asked = []
    login = owner_login.Login(helper=lambda verb, req: asked.append(verb) or {"ok": True})
    assert login.change(S(GOOD), S(NEW), S(NEW + "x")) == (False, owner_login.MISMATCH)
    assert login.change(S(GOOD), S("short-one"), S("short-one")) == (False, login_apply.SHORT)
    assert asked == []
    sent = []
    login = owner_login.Login(helper=lambda verb, req: sent.append((verb, req)) or {"ok": False, "why": "group"})
    assert login.change(S(GOOD), S(NEW), S(NEW)) == (False, login_apply.FAILED)   # not a change's
    assert sent[0][0] == "change" and isinstance(sent[0][1]["current"], owner_login.Secret)


def test_every_change_reason_has_words():
    assert set(owner_login.CHANGE_WHY) == {
        owner_login.MISMATCH, login_apply.SHORT, login_apply.LONG, login_apply.CHARACTER,
        login_apply.WRONG, login_apply.NOT_OFFERED, login_apply.BUSY, login_apply.LOCKED,
        login_apply.FAILED, login_apply.REFUSED}


def test_the_page_draws_the_card_from_the_routes():
    page = open(os.path.join(config_ui.STATIC_DIR, "config.html"), encoding="utf-8").read()
    assert '<section class="account" id="login" hidden></section>' in page
    assert "api('/api/login'" in page and "renderLogin();" in page
    assert "autocomplete: 'new-password'" in page
    # The change card (#508): the current password as such, and the username for a manager.
    assert "api('/api/login/password'" in page and "'current-password'" in page
    assert "autocomplete: 'username'" in page


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
