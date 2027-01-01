#
# The owner's license helper (license_accept.py, #465) is the run user's only way to have
# the box record who accepted the Teaport Engine License, and the run user is the agent's:
# what it takes must be the owner's email, once, while setup is unfinished. What has to hold:
#   - a request that names an acceptance id (or anything else a verb does not take) is
#     refused, and the helper records only the id the license server returns to its own POST;
#   - it refuses once setup is finished (no marker, or one the run user could have made),
#     and once an acceptance is recorded or queued, unless the request says replace: then
#     only until the link is made ("Not you? Accept again", with the email masked);
#   - it sends only to the license server it has built in: a manifest naming another one,
#     or a text off its origin, is no license, and a queue's own field is never followed;
#   - one send at a time: accept and the timer's flush at once POST once;
#   - online, it sends the owner's email with the current license's version and SHA-256,
#     method "tty" and installer "setup:<revision>" (the license server takes tty or flag),
#     the box's device id (the appliance serial's hash on a factory box,
#     the machine id's on any other), personal use and no license id (the box's key is linked
#     by the link alone); the body is the fixture the Worker's tests send (worker/test/fixtures);
#     the record is install.sh's receipt, root's 0600;
#   - offline, it queues the email (root's 0600), and a later flush sends it and records the
#     returned id; one the server refuses for good is dropped and the step offered again;
#   - the text is the manifest's, checked against its SHA-256, kept on the box, and the page
#     names the one it showed;
#   - the email reaches no reply, no stdout or stderr line.
# Every email address and id here is made up for the test.
#
# Run: python test_license_accept.py   (or via pytest test_suite.py)
#
import hashlib
import io
import json
import os
import pathlib
import re

import pytest

from teaport_brain import license_accept as la
from teaport_brain import owner_license   # imported first: its HELPER_SECS reads la's limits

ROOT = pathlib.Path(__file__).resolve().parents[2]
TEXT = "Teaport Engine License 2.0\nThe terms.\n"
SHA = hashlib.sha256(TEXT.encode()).hexdigest()
API = "https://get.teaspoon.tech/api"
EMAIL = "owner@example.com"
SERIAL = "TP-20261128-0042"
AID = "Acc0123456789abcdefABCDEF"
REQUEST_ID = "Req_0123456789abcdefghijk"   # the queue's own id (send())
RUN_UID, ADMIN_UID = 1001, 1002


TERMS_TEXT = "Teaport Commercial License Terms\nVersion 1.0\n"
TERMS_SHA = hashlib.sha256(TERMS_TEXT.encode()).hexdigest()
TERMS = {"version": "1.0", "url": "https://get.teaspoon.tech/terms/t.txt", "sha256": TERMS_SHA}


def manifest(version="2.0", sha=SHA, channel="stable", terms=None):
    m = {"channel": channel, "access": {"api": API},
         "engine": {"eula": {"version": version, "url": "https://get.teaspoon.tech/eula/l.txt", "sha256": sha}}}
    if terms:
        m["engine"]["terms"] = dict(terms)   # its own: a test may change it
    return m


class Server:
    """The license server, its manifest and the text, as the helper reaches them: every
    request logged; `online` False answers nothing (status 0)."""

    def __init__(self, online=True, accept=(200, {"acceptance_id": AID, "token": "tok", "expires_at": "x"})):
        self.online, self.accept, self.calls = online, accept, []
        self.manifest, self.text = manifest(), TEXT.encode()
        self.terms_text = TERMS_TEXT.encode()

    def __call__(self, url, body=None, limit=la.MAX_MANIFEST):
        self.calls.append((url, body))
        if not self.online:
            return 0, b""
        if url.endswith("/manifest/stable.json") or url.endswith("/manifest/beta.json"):
            return 200, json.dumps(self.manifest).encode()
        if url.endswith("/eula/l.txt"):
            return 200, self.text
        if url.endswith("/terms/t.txt"):
            return 200, self.terms_text
        if url == f"{API}/accept":
            status, answer = self.accept
            return status, json.dumps(answer).encode()
        return 404, b"{}"

    def posts(self):
        return [b for u, b in self.calls if u.endswith("/accept")]


def _box(tmp_path, gate=True, factory=True, server=None, installed=None, login_pending=True, caller=None):
    """A pretend box: /var/lib/teaport, provisioning's marker (root's here = this test's
    uid), the login's pending marker, the installed manifest, its serial and machine id. As
    the run user asks (its sudoers line: the setup page, Settings, the agent), unless
    `caller` says another (ADMIN_UID: an administrator's sudo; 0: root, the timer)."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    state = tmp_path / "state"
    state.mkdir()
    owner = tmp_path / "owner"
    owner.mkdir(mode=0o700)
    if gate:
        (owner / "license-pending").write_text("")
        (owner / "license-pending").chmod(0o600)
    if login_pending:
        (owner / "pending").write_text("")
        (owner / "pending").chmod(0o600)
    (tmp_path / "manifest.json").write_text(json.dumps(installed or manifest()))
    if factory:
        (tmp_path / "appliance-id").write_text(SERIAL + "\n")
    (tmp_path / "machine-id").write_text("0123456789abcdef0123456789abcdef\n")
    (tmp_path / "build.json").write_text(json.dumps({"revision": "0123abcd"}))
    server = server or Server()
    box = la.Box(str(state), la.Marker(str(owner / "license-pending"), owner=os.getuid()),
                 str(tmp_path / "manifest.json"), str(tmp_path / "appliance-id"), str(tmp_path / "machine-id"),
                 str(tmp_path / "build.json"), net=server, now=lambda: 1764300000, token=lambda: REQUEST_ID,
                 login=la.Marker(str(owner / "pending"), owner=os.getuid()),
                 caller=RUN_UID if caller is None else caller, run_uid=RUN_UID)
    return box, server


def _offline(box, server):
    """The box with the license's text kept (as a factory install keeps it), then offline."""
    la.handle(box, "text", {})
    server.online = False


def _accept(box, email=EMAIL, sha=SHA, owner_use="personal"):
    return la.handle(box, "accept", {"email": email, "eula_sha256": sha, "owner_use": owner_use})


def _mode(path):
    return os.stat(path).st_mode & 0o777


# ------------------------------------------------------------------ what it takes


@pytest.mark.parametrize("verb, req", [
    ("accept", {"email": EMAIL, "eula_sha256": SHA, "acceptance_id": AID}),
    ("accept", {"acceptance_id": AID}),
    ("accept", {"email": EMAIL, "eula_sha256": SHA, "id": AID}),
    ("accept", {"email": EMAIL, "eula_sha256": SHA, "maker_id": "maker-" + "x" * 24}),
    ("accept", {"email": EMAIL, "eula_sha256": SHA, "device_id": "ab" * 32}),
    ("flush", {"acceptance_id": AID}),
    ("status", {"acceptance_id": AID}),
    ("text", {"url": "https://evil.example/eula.txt"}),
])
def test_an_acceptance_id_or_anything_else_it_does_not_take_is_refused(tmp_path, verb, req):
    box, server = _box(tmp_path)
    with pytest.raises(la.Refused) as e:
        la.handle(box, verb, req)
    assert e.value.why == la.REFUSED and "takes no" in str(e.value)
    assert server.calls == [] and not os.listdir(box.state_dir)


@pytest.mark.parametrize("verb, req", [("nope", {}), ("accept", ["a list"]), ("status", "text")])
def test_anything_else_is_refused(tmp_path, verb, req):
    box, _ = _box(tmp_path)
    with pytest.raises(la.Refused):
        la.handle(box, verb, req)


def test_the_id_recorded_is_the_one_the_license_server_returned(tmp_path):
    box, server = _box(tmp_path)
    assert _accept(box) == {"ok": True, "state": la.RECORDED}
    rec = json.loads(pathlib.Path(box.record).read_text())
    assert rec["acceptance_id"] == AID and rec["method"] == "setup" and rec["recorded_with"] == API
    # An answer with something that is not an acceptance id records nothing: it waits.
    box2, _ = _box(tmp_path / "b", server=Server(accept=(200, {"acceptance_id": "maker-" + "x" * 24})))
    assert _accept(box2) == {"ok": True, "state": la.QUEUED} and not os.path.exists(box2.record)


# ------------------------------------------------------------------ only during setup


def test_once_setup_is_finished_it_refuses(tmp_path):
    box, server = _box(tmp_path, gate=False)
    for verb, req in (("accept", {"email": EMAIL, "eula_sha256": SHA, "owner_use": "personal"}), ("text", {})):
        with pytest.raises(la.Refused) as e:
            la.handle(box, verb, req)
        assert e.value.why == la.NOT_OFFERED
    assert la.handle(box, "status", {})["state"] == la.NOT_OFFERED
    assert server.posts() == [] and not os.path.exists(box.queue)


@pytest.mark.parametrize("change", ["dir_writable", "file_writable", "link", "not_a_file"])
def test_a_marker_the_run_user_could_have_made_is_no_marker(tmp_path, change):
    box, server = _box(tmp_path)
    marker = pathlib.Path(box.gate.path)
    if change == "dir_writable":
        marker.parent.chmod(0o777)
    elif change == "file_writable":
        marker.chmod(0o666)
    elif change == "link":
        marker.unlink()
        (tmp_path / "elsewhere").write_text("")
        marker.symlink_to(tmp_path / "elsewhere")
    else:
        marker.unlink()
        marker.mkdir()
    with pytest.raises(la.Refused) as e:
        _accept(box)
    assert e.value.why == la.NOT_OFFERED and server.posts() == []


def test_a_marker_that_is_not_roots_is_no_marker(tmp_path):
    box, _ = _box(tmp_path)
    box.gate.owner = os.getuid() + 1
    with pytest.raises(la.Refused):
        _accept(box)


def test_an_acceptance_recorded_or_queued_is_never_replaced_without_replace(tmp_path):
    box, server = _box(tmp_path)
    _accept(box)
    for email in (EMAIL, "stranger@example.org"):
        with pytest.raises(la.Refused) as e:
            _accept(box, email)
        assert e.value.why == la.ACCEPTED
    assert len(server.posts()) == 1
    assert json.loads(pathlib.Path(box.record).read_text())["email"] == EMAIL
    # Queued (offline): the same.
    box2, _ = _box(tmp_path / "q", server=Server(online=False))
    pathlib.Path(box2.text_path("2.0")).write_text(TEXT)   # the copy the factory install kept
    assert _accept(box2)["state"] == la.QUEUED
    with pytest.raises(la.Refused) as e:
        _accept(box2, "stranger@example.org")
    assert e.value.why == la.ACCEPTED
    assert json.loads(pathlib.Path(box2.queue).read_text())["email"] == EMAIL


def _linked(box, aid=AID):
    """license_link.py's record of a link made (and the marker it removes)."""
    pathlib.Path(box.linked).write_text(json.dumps({"acceptance_id": aid, "license_id": "TPL-X", "linked": True}))


def test_not_you_replaces_the_acceptance_until_the_link_is_made(tmp_path):
    # The window: an agent accepted first, with its own email; the page shows it masked, and
    # the owner accepts again in its place, while setup is unfinished and nothing is linked.
    box, server = _box(tmp_path, server=Server(accept=(200, {"acceptance_id": "Mallory0000000000000001"})))
    _accept(box, "mallory@example.net")
    assert la.handle(box, "status", {}) == {"state": la.RECORDED, "email": "m*****y@example.net", "replaceable": True}
    server.accept = (200, {"acceptance_id": AID})
    with pytest.raises(la.Refused) as e:
        _accept(box)                                   # without replace: refused, as before
    assert e.value.why == la.ACCEPTED
    assert la.handle(box, "accept", {"email": EMAIL, "eula_sha256": SHA, "replace": True, "owner_use": "personal"}) == {"ok": True, "state": la.RECORDED}
    rec = json.loads(pathlib.Path(box.record).read_text())
    assert (rec["acceptance_id"], rec["email"]) == (AID, EMAIL)
    # Once linked, nothing replaces it outside a new setup: the link removes the marker, and
    # a record of the link alone (a cut before the marker went) is enough.
    _linked(box)
    assert la.handle(box, "status", {})["replaceable"] is False
    with pytest.raises(la.Refused) as e:
        la.handle(box, "accept", {"email": "mallory@example.net", "eula_sha256": SHA, "replace": True, "owner_use": "personal"})
    assert e.value.why == la.ACCEPTED
    os.unlink(box.gate.path)
    with pytest.raises(la.Refused) as e:
        la.handle(box, "accept", {"email": "mallory@example.net", "eula_sha256": SHA, "replace": True, "owner_use": "personal"})
    assert e.value.why == la.NOT_OFFERED
    assert json.loads(pathlib.Path(box.record).read_text())["email"] == EMAIL


def _as(box, caller, login_pending):
    """`box` as the run user (or an administrator) asks, with the owner's login still to
    make or made (the login's pending marker, root's here = this test's uid)."""
    owner = os.path.dirname(box.gate.path)
    login = os.path.join(owner, "pending")
    if login_pending:
        pathlib.Path(login).write_text("")
        os.chmod(login, 0o600)
    elif os.path.exists(login):
        os.unlink(login)
    box.login, box.caller, box._run_uid = la.Marker(login, owner=os.getuid()), caller, RUN_UID
    return box


def _replace(box, email):
    return la.handle(box, "accept", {"email": email, "eula_sha256": SHA, "owner_use": "personal", "replace": True})


def test_for_the_run_user_not_you_lasts_as_long_as_the_login_is_to_make(tmp_path):
    # The window is the login's: an agent's swap of the owner's acceptance (before any link:
    # every box until the key and its secret are written) is refused once the login exists.
    box, server = _box(tmp_path, server=Server(accept=(200, {"acceptance_id": AID})))
    _as(box, RUN_UID, login_pending=True)
    _accept(box)
    assert la.handle(box, "status", {})["replaceable"] is True
    server.accept = (200, {"acceptance_id": "Mallory0000000000000001"})
    assert _replace(box, "ox@ex.com")["ok"] is True                    # during setup: the owner can, so can it
    server.accept = (200, {"acceptance_id": AID})
    assert _replace(box, EMAIL)["ok"] is True                          # and the owner takes it back
    _as(box, RUN_UID, login_pending=False)                             # the owner's login is made
    assert la.handle(box, "status", {}) == {"state": la.RECORDED, "email": "o***r@example.com", "replaceable": False}
    with pytest.raises(la.Refused) as e:
        _replace(box, "ox@ex.com")
    assert e.value.why == la.ACCEPTED
    assert json.loads(pathlib.Path(box.record).read_text())["email"] == EMAIL
    # A run user that cannot be told from another counts as the run user.
    box._run_uid = None
    box.caller = ADMIN_UID
    with pytest.raises(la.Refused):
        _replace(box, "ox@ex.com")
    # An administrator (sudo with their password) still can, until the link; root too.
    box._run_uid = RUN_UID
    for caller in (ADMIN_UID, None):
        box.caller = caller
        assert la.handle(box, "status", {})["replaceable"] is True
    box.caller = ADMIN_UID
    server.accept = (200, {"acceptance_id": "Owner2000000000000000001"})
    assert _replace(box, "owner2@example.com")["ok"] is True
    _linked(box, "Owner2000000000000000001")
    os.unlink(box.gate.path)                                           # setup is finished
    # After the link: never the run user; the administrator holding the box still can
    # (support's re-link: possession outranks any record), online only.
    box.caller = RUN_UID
    for f in (lambda: _replace(box, "ox@ex.com"), lambda: _accept(box, "ox@ex.com")):
        with pytest.raises(la.Refused):
            f()
    box.caller = ADMIN_UID
    server.accept = (200, {"acceptance_id": "Owner3000000000000000001"})
    assert _replace(box, EMAIL)["ok"] is True
    assert json.loads(pathlib.Path(box.record).read_text())["acceptance_id"] == "Owner3000000000000000001"
    server.online = False
    with pytest.raises(la.Refused) as e:
        _replace(box, "owner4@example.com")
    assert e.value.why == la.UNAVAILABLE and not os.path.exists(box.queue)


@pytest.mark.parametrize("answer", [(503, {"error": "no_license"}), (429, {"error": "rate_limited"}), (0, {}),
                                    (409, {"error": "eula_changed"})])
def test_a_replace_that_is_not_recorded_leaves_the_receipt_as_it_was(tmp_path, answer):
    # During setup (queued, or dropped) and after it (an administrator's): the record install.sh
    # and `teaport update` get their tokens with is never removed before a new one is recorded.
    for gate in (True, False):
        box, server = _box(tmp_path / f"{gate}{answer[0]}", caller=ADMIN_UID)
        _accept(box)
        before = pathlib.Path(box.record).read_text()
        if not gate:
            os.unlink(box.gate.path)
        if answer[0] == 0:
            server.online = False
            la.handle(box, "text", {}) if gate else None
        server.accept = answer
        try:
            _replace(box, "owner2@example.com")
        except la.Refused:
            pass
        assert pathlib.Path(box.record).read_text() == before, (gate, answer)
        assert la.handle(box, "status", {})["state"] in (la.RECORDED, la.QUEUED)


def test_the_caller_is_sudos_word(monkeypatch):
    monkeypatch.setenv("SUDO_UID", str(RUN_UID))
    assert la.Box.real().caller == RUN_UID
    monkeypatch.delenv("SUDO_UID")
    assert la.Box.real().caller is None


def test_a_request_waits_for_a_send_at_most_lock_secs_then_hears_busy(tmp_path, monkeypatch):
    import fcntl
    box, server = _box(tmp_path)
    la.handle(box, "text", {})
    monkeypatch.setattr(la, "LOCK_SECS", 0.3)
    fd = os.open(box.lock, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)   # a send under way (the timer's, say)
    try:
        with pytest.raises(la.Refused) as e:
            _accept(box)
        assert e.value.why == la.BUSY and server.posts() == []
        with pytest.raises(la.Refused):
            la.handle(box, "flush", {})
    finally:
        os.close(fd)
    assert _accept(box)["ok"] is True
    from teaport_brain import owner_license
    assert la.LOCK_SECS < owner_license.HELPER_SECS
    assert la.BUSY in owner_license.WHY


def test_a_queued_acceptance_keeps_its_request_id_through_every_send(tmp_path):
    # Sent again after a lost answer (a caller killed mid-POST, the network), the license
    # server sees the same request_id, and records no second row (migrations/0006).
    ids = iter(["Req_first0000000000000000", "Req_second000000000000000"])
    box, server = _box(tmp_path)
    box.token = lambda: next(ids)
    _offline(box, server)
    _accept(box)
    server.online = True
    server.accept = (500, {})
    la.handle(box, "flush", {})
    server.accept = (200, {"acceptance_id": AID})
    la.handle(box, "flush", {})
    assert [b["request_id"] for b in server.posts()] == ["Req_first0000000000000000"] * 3
    # A new acceptance in its place (Not you?) is a request of its own.
    la.handle(box, "accept", {"email": "owner2@example.com", "eula_sha256": SHA, "owner_use": "personal", "replace": True})
    assert server.posts()[-1]["request_id"] == "Req_second000000000000000"


def test_the_callers_limit_outlasts_the_lock_wait_and_the_requests():
    # The page's helper timeout: the lock wait, then the manifest, the text and the POST.
    from teaport_brain import owner_license
    assert owner_license.HELPER_SECS > la.LOCK_SECS + 3 * la.NET_SECS
    assert len(la.Box().token()) >= 22


@pytest.mark.parametrize("use", [None, "", "commercial", "licensed", 1])
def test_personal_or_business_is_required_and_nothing_else(tmp_path, use):
    box, server = _box(tmp_path)
    req = {"email": EMAIL, "eula_sha256": SHA, **({} if use is None else {"owner_use": use})}
    with pytest.raises(la.Refused) as e:
        la.handle(box, "accept", req)
    assert e.value.why == la.USE and server.posts() == []


def test_a_business_owner_sends_no_license_id(tmp_path):
    box, server = _box(tmp_path)
    _accept(box, owner_use="business")
    [body] = server.posts()
    assert (body["use"], body["owner_use"], "license_id" in body) == ("personal", "business", False)
    assert json.loads(pathlib.Path(box.record).read_text())["owner_use"] == "business"


def test_not_you_replaces_a_queued_acceptance_too(tmp_path):
    box, server = _box(tmp_path)
    _offline(box, server)
    _accept(box, "mallory@example.net")
    assert la.handle(box, "status", {}) == {"state": la.QUEUED, "email": "m*****y@example.net", "replaceable": True}
    la.handle(box, "accept", {"email": EMAIL, "eula_sha256": SHA, "replace": True, "owner_use": "personal"})
    assert json.loads(pathlib.Path(box.queue).read_text())["email"] == EMAIL
    server.online = True
    la.handle(box, "flush", {})
    assert [b["email"] for b in server.posts()][-1] == EMAIL
    with pytest.raises(la.Refused):
        la.handle(box, "accept", {"email": EMAIL, "eula_sha256": SHA, "replace": "yes", "owner_use": "personal"})


@pytest.mark.parametrize("email, masked", [("owner@example.com", "o***r@example.com"), ("a@b.co.uk", "*@b.co.uk"),
                                           ("ox@ex.com", "o*@ex.com"), ("mallory@example.net", "m*****y@example.net"),
                                           ("nope", None), (None, None)])
def test_the_email_is_shown_masked(email, masked):
    assert la.mask(email) == masked


@pytest.mark.parametrize("email", ["owner@ex\uff41mple.com", "\u212aelvin@example.com", "owner\u2161@example.com",
                                   "ow\u200bner@example.com", "owner@\u202emoc.elpmaxe", "owner@example.com\u200b",
                                   "own\u2060er@example.com", "own\ufeffer@example.com", "own\u0085er@example.com",
                                   "own\x07er@example.com", "\u202downer@example.com"])
def test_an_email_with_a_control_or_format_character_is_refused(tmp_path, email):
    box, server = _box(tmp_path)
    with pytest.raises(la.Refused) as e:
        _accept(box, email)
    assert e.value.why == la.EMAIL_BAD and server.posts() == []


def test_the_length_is_254_bytes_of_utf8_as_the_worker_counts_it():
    # A 4-byte emoji counts 4 (worker/test: the same boundary).
    at = lambda n, pad: "\U0001F600" * n + "a" * pad + "@example.com"
    ok = at(10, 254 - 40 - len("@example.com"))
    assert len(ok.encode()) == 254 and la.valid_email(ok)
    assert not la.valid_email(at(10, 254 - 40 - len("@example.com") + 1))
    # Code points would have taken it: 10 emoji are 10, not 40.
    assert len(at(10, 254 - 40 - len("@example.com") + 1)) < 254


def test_zwnj_and_zwj_domains_are_refused_a_trade_off():
    # Some Persian and Indic domains need them; refused all the same (docs: security.md).
    for email in ("owner@\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645.example", "owner@\u0915\u094d\u200d\u0937.example"):
        assert not la.valid_email(email)


def test_an_international_domain_is_masked_in_its_ascii_form():
    # A lookalike letter from another script (a Cyrillic a) shows as punycode, not as an a.
    assert la.mask("owner@bücher.example") == "o***r@xn--bcher-kva.example"
    assert la.mask("owner@ex\u0430mple.com") == "o***r@xn--exmple-4nf.com"
    assert la.mask("owner@ex\u0430mple.com") != la.mask("owner@example.com")
    assert la.valid_email("owner@bücher.example")


def test_the_mask_is_a_hint_not_a_proof():
    # Same first and last character, length and domain: the same mask (support is the remedy).
    assert la.mask("owner@example.com") == la.mask("oxxxr@example.com")


def test_a_lookalike_does_not_look_like_the_owners_address():
    # The first mask (o***@e***.com) showed ox@ex.com and owner@example.com alike.
    owner = la.mask("owner@example.com")
    for lookalike in ("ox@ex.com", "oxxxr@ex.com", "oxxxr@example.co", "o1234r@example.com", "oxxr@example.com",
                      "owner@exаmple.com"):
        assert la.mask(lookalike) != owner, lookalike
    assert "wne" not in owner, "the whole address is never shown to the run user"


def test_one_send_at_a_time_accept_and_the_timers_flush_post_once(tmp_path):
    import threading
    import time as _time
    box, server = _box(tmp_path)
    la.handle(box, "text", {})
    real = server.__call__
    posts = []

    def slow(url, body=None, limit=la.MAX_MANIFEST):
        if url == f"{API}/accept":
            posts.append(body["email"])
            _time.sleep(0.4)   # the license server's round trip
        return real(url, body, limit)
    box.net = slow
    other = la.Box(box.state_dir, box.gate, box.installed_manifest, box.appliance_id, box.machine_id,
                   box.build_record, net=slow)   # the timer's own process
    out = {}
    t1 = threading.Thread(target=lambda: out.setdefault("accept", _accept(box)))
    t1.start()
    _time.sleep(0.1)
    t2 = threading.Thread(target=lambda: out.setdefault("flush", la.handle(other, "flush", {})))
    t2.start()
    t1.join(5)
    t2.join(5)
    assert posts == [EMAIL], posts
    assert out["accept"] == {"ok": True, "state": la.RECORDED}
    assert out["flush"] == {"ok": True, "state": la.RECORDED, "sent": False}
    assert json.loads(pathlib.Path(box.record).read_text())["acceptance_id"] == AID


def test_an_installers_acceptance_on_the_box_is_one_and_a_factory_receipt_is_none(tmp_path):
    box, server = _box(tmp_path)
    pathlib.Path(box.record).write_text(json.dumps({"method": "factory", "acceptance_id": "maker-" + "x" * 24}))
    assert la.handle(box, "status", {})["state"] == la.PENDING
    assert _accept(box)["state"] == la.RECORDED   # the owner's replaces the maker's
    assert json.loads(pathlib.Path(box.record).read_text())["method"] == "setup"
    box2, _ = _box(tmp_path / "i")
    pathlib.Path(box2.record).write_text(json.dumps({"version": "2.0", "method": "tty", "acceptance_id": AID}))
    assert la.handle(box2, "status", {})["state"] == la.RECORDED
    for replace in (False, True):   # an installer's acceptance is not the setup's to replace
        with pytest.raises(la.Refused) as e:
            la.handle(box2, "accept", {"email": EMAIL, "eula_sha256": SHA, "replace": replace})
        assert e.value.why == la.ACCEPTED


# ------------------------------------------------------------------ what it sends and keeps


def test_online_it_records_the_owners_acceptance_with_teaspoon_ai(tmp_path):
    box, server = _box(tmp_path)
    assert la.handle(box, "status", {}) == {"state": la.PENDING, "email": None, "replaceable": False}
    assert _accept(box, "  " + EMAIL + " ") == {"ok": True, "state": la.RECORDED}
    [body] = server.posts()
    assert body == {"channel": "stable", "eula_version": "2.0", "eula_sha256": SHA, "email": EMAIL,
                    "use": "personal", "owner_use": "personal",
                    "device_id": hashlib.sha256(f"teaport-appliance:{SERIAL}".encode()).hexdigest(),
                    "method": "tty", "installer": "setup:git:0123abcd", "request_id": REQUEST_ID}
    assert "acceptance_id" not in body and "license_id" not in body
    rec = json.loads(pathlib.Path(box.record).read_text())
    assert rec == {"version": "2.0", "sha256": SHA, "date": rec["date"], "method": "setup", "acceptance_id": AID,
                   "recorded_with": API, "email": EMAIL, "use": "personal", "owner_use": "personal",
                   "channel": "stable"}
    assert _mode(box.record) == 0o600 and not os.path.exists(box.queue)
    assert pathlib.Path(box.text_path("2.0")).read_text() == TEXT and _mode(box.text_path("2.0")) == 0o644
    assert la.handle(box, "status", {}) == {"state": la.RECORDED, "email": "o***r@example.com", "replaceable": True}


FIXTURE = ROOT / "worker/test/fixtures/setup-accept.json"


def test_the_body_it_sends_is_the_fixture_the_workers_tests_send():
    # worker/test/license.test.mjs POSTs this fixture to the Worker's own /api/accept and links
    # the acceptance it returns; this holds send()'s body to it, byte for byte as JSON.
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        box, server = _box(pathlib.Path(d) / "box")
        _accept(box, owner_use="business")
        [body] = server.posts()
    assert body == json.loads(FIXTURE.read_text()), "regenerate the fixture from send()'s body"


def test_a_box_that_is_not_a_factory_one_sends_what_install_sh_sends(tmp_path):
    box, server = _box(tmp_path, factory=False)
    _accept(box)
    [body] = server.posts()
    assert body["device_id"] == hashlib.sha256(b"teaport-device:0123456789abcdef0123456789abcdef").hexdigest()
    assert body["use"] == "personal" and "license_id" not in body
    # The same hash install.sh's device_id() makes.
    sh = (ROOT / "install.sh").read_text()
    assert "printf 'teaport-device:%s' \"$(tr -d '[:space:]' </etc/machine-id)\" | sha256sum" in sh


def test_the_appliance_serial_hash_is_the_stations(tmp_path):
    # As docs/engine-license-data.md and the station compute it: the serial without its
    # trailing newline, after "teaport-appliance:".
    box, _ = _box(tmp_path)
    assert la.device_id(box) == hashlib.sha256(f"teaport-appliance:{SERIAL}".encode()).hexdigest()
    pathlib.Path(box.appliance_id).write_text("bad serial\n")   # not one: the machine id's instead
    assert la.device_id(box) == hashlib.sha256(b"teaport-device:0123456789abcdef0123456789abcdef").hexdigest()


def test_the_text_accepted_is_the_one_shown(tmp_path):
    box, server = _box(tmp_path)
    doc = la.handle(box, "text", {})
    assert doc == {"version": "2.0", "sha256": SHA, "text": TEXT, "terms": None}
    with pytest.raises(la.Refused) as e:
        _accept(box, sha="0" * 64)
    assert e.value.why == la.CHANGED and server.posts() == [] and not os.path.exists(box.queue)


def test_the_text_is_checked_against_the_manifest_and_kept(tmp_path):
    box, server = _box(tmp_path)
    server.text = b"Not the license.\n"
    with pytest.raises(la.Refused) as e:
        la.handle(box, "text", {})
    assert e.value.why == la.UNAVAILABLE and not os.path.exists(box.text_path("2.0"))
    server.text = TEXT.encode()
    la.handle(box, "text", {})
    # A copy changed on the box is fetched again.
    pathlib.Path(box.text_path("2.0")).write_text("tampered\n")
    assert la.handle(box, "text", {})["text"] == TEXT
    # Offline, the copy kept is shown, against the installed manifest.
    server.online = False
    assert la.handle(box, "text", {})["text"] == TEXT


def test_offline_without_a_copy_there_is_nothing_to_show_or_accept(tmp_path):
    box, server = _box(tmp_path, server=Server(online=False))
    with pytest.raises(la.Refused) as e:
        la.handle(box, "text", {})
    assert e.value.why == la.UNAVAILABLE
    with pytest.raises(la.Refused):
        _accept(box)
    assert not os.path.exists(box.queue)


@pytest.mark.parametrize("api", ["http://get.teaspoon.tech/api", "https://attacker.example/api",
                                 "https://get.teaspoon.tech.attacker.example/api", "https://get.teaspoon.tech/api/x"])
def test_a_manifest_naming_another_license_server_is_no_license_and_gets_nothing(tmp_path, api):
    # The installed manifest (offline) and the fetched one alike: the email goes to API only.
    bad = manifest()
    bad["access"]["api"] = api
    box, server = _box(tmp_path, installed=bad)
    server.manifest = bad
    with pytest.raises(la.Refused) as e:
        la.handle(box, "text", {})
    assert e.value.why == la.UNAVAILABLE
    with pytest.raises(la.Refused):
        _accept(box)
    assert all(u.startswith(la.ORIGIN + "/") for u, _ in server.calls) and server.posts() == []
    assert not os.path.exists(box.queue)


def test_a_license_text_off_the_origin_is_no_license(tmp_path):
    bad = manifest()
    bad["engine"]["eula"]["url"] = "https://attacker.example/eula/l.txt"
    box, server = _box(tmp_path, installed=bad)
    server.manifest = bad
    with pytest.raises(la.Refused):
        la.handle(box, "text", {})
    assert not any("attacker" in u for u, _ in server.calls)


def test_a_tainted_queue_never_takes_the_email_elsewhere(tmp_path):
    # A queue written by an older helper, or by hand, naming its own server: sent to API all the same.
    box, server = _box(tmp_path)
    _offline(box, server)
    _accept(box)
    q = json.loads(pathlib.Path(box.queue).read_text())
    q["api"] = "https://attacker.example/api"
    pathlib.Path(box.queue).write_text(json.dumps(q))
    server.online = True
    la.handle(box, "flush", {})
    assert [u for u, b in server.calls if b is not None] == [f"{API}/accept"] * 2
    assert json.loads(pathlib.Path(box.record).read_text())["recorded_with"] == la.API == API


def test_the_built_in_server_is_install_shs():
    # install.sh's default manifest, and the published manifests' access.api.
    sh = (ROOT / "install.sh").read_text()
    assert 'MANIFEST_URL="${TEAPORT_MANIFEST_URL:-https://get.teaspoon.tech/manifest/stable.json}"' in sh
    assert la.MANIFEST_BASE + "/stable.json" == "https://get.teaspoon.tech/manifest/stable.json"
    for ch in ("stable", "beta"):
        assert json.loads((ROOT / f"manifest/{ch}.json").read_text())["access"]["api"] == la.API


@pytest.mark.parametrize("email", ["", "  ", "not-an-email", "a@b", "two@at@example.com",
                                   "line@example.com\nx", "x" * 250 + "@example.com"])
def test_what_is_not_an_email_is_refused_before_anything_is_sent(tmp_path, email):
    box, server = _box(tmp_path)
    with pytest.raises(la.Refused) as e:
        _accept(box, email)
    assert e.value.why == la.EMAIL_BAD and server.posts() == []


# ------------------------------------------------------------------ offline


def test_offline_it_queues_the_email_and_a_flush_once_online_sends_and_records_it(tmp_path):
    box, server = _box(tmp_path)
    la.handle(box, "text", {})                 # the copy the factory install kept (install.sh)
    server.online = False
    assert _accept(box) == {"ok": True, "state": la.QUEUED}
    q = json.loads(pathlib.Path(box.queue).read_text())
    assert q["email"] == EMAIL and q["sha256"] == SHA and _mode(box.queue) == 0o600
    assert la.handle(box, "status", {})["state"] == la.QUEUED
    assert not os.path.exists(box.record)
    # Still offline: it waits.
    assert la.handle(box, "flush", {}) == {"ok": True, "state": la.QUEUED, "sent": True}
    server.online = True
    assert la.handle(box, "flush", {}) == {"ok": True, "state": la.RECORDED, "sent": True}
    assert json.loads(pathlib.Path(box.record).read_text())["acceptance_id"] == AID
    assert not os.path.exists(box.queue)
    assert server.posts()[-1]["email"] == EMAIL and server.posts()[-1]["installer"] == "setup:git:0123abcd"
    # Nothing more to send.
    n = len(server.posts())
    assert la.handle(box, "flush", {})["sent"] is False and len(server.posts()) == n


@pytest.mark.parametrize("answer", [(500, {}), (503, {"error": "no_license"}), (429, {"error": "rate_limited"}),
                                    (200, {"acceptance_id": "maker-" + "x" * 24}), (200, {})])
def test_an_answer_that_may_change_keeps_it_queued(tmp_path, answer):
    box, server = _box(tmp_path, server=Server(accept=answer))
    assert _accept(box) == {"ok": True, "state": la.QUEUED}
    assert os.path.exists(box.queue) and not os.path.exists(box.record)


@pytest.mark.parametrize("answer", [(409, {"error": "eula_changed"}), (400, {"error": "bad_request"})])
def test_one_refused_for_good_is_dropped_and_the_step_offered_again(tmp_path, answer):
    box, server = _box(tmp_path)
    _offline(box, server)
    _accept(box)
    server.online, server.accept = True, answer
    assert la.handle(box, "flush", {}) == {"ok": False, "state": la.DROPPED, "sent": True, "why": la.DROPPED}
    assert not os.path.exists(box.queue) and la.handle(box, "status", {})["state"] == la.PENDING
    server.accept = (200, {"acceptance_id": AID})
    assert _accept(box)["state"] == la.RECORDED


def _no_internet(box, state="none"):
    """NetworkManager says the box has no internet (the setup network: none or limited)."""
    box._connectivity, box._offline = (lambda: state), None


@pytest.mark.parametrize("state", ["none", "limited", "portal"])
def test_offline_it_queues_at_once_and_waits_on_no_network(tmp_path, state):
    """On the setup network (#558): no manifest fetched, no POST tried -- each would wait
    out NET_SECS, twice, while the page looks frozen. The copy the page showed is queued."""
    box, server = _box(tmp_path)
    la.handle(box, "text", {})                 # the copy the factory install kept
    server.calls.clear()
    _no_internet(box, state)
    assert la.handle(box, "text", {})["sha256"] == SHA
    _no_internet(box, state)
    assert _accept(box) == {"ok": True, "state": la.QUEUED}
    assert server.calls == [], "offline, it reached for the network"
    assert json.loads(pathlib.Path(box.queue).read_text())["sha256"] == SHA
    # Online again, the timer's flush sends it.
    _no_internet(box, "full")
    assert la.handle(box, "flush", {})["state"] == la.RECORDED


def test_offline_the_license_shown_is_found_by_its_sha_among_the_copies_kept(tmp_path):
    """The page showed a newer license than the installed manifest names (fetched while
    the box was online, and kept): offline, that copy is the one queued, by its SHA-256."""
    old_text = "Teaport Engine License 1.0\nOld terms.\n"
    old = hashlib.sha256(old_text.encode()).hexdigest()
    box, server = _box(tmp_path, installed=manifest(version="1.0", sha=old))
    assert la.handle(box, "text", {})["sha256"] == SHA       # online: the channel's, kept
    _no_internet(box)
    assert _accept(box) == {"ok": True, "state": la.QUEUED}   # the installed names 1.0
    q = json.loads(pathlib.Path(box.queue).read_text())
    assert (q["version"], q["sha256"]) == ("2.0", SHA)
    # A SHA-256 no copy on the box has: nothing to accept offline (the installed
    # manifest's 1.0 is not kept here either).
    os.unlink(box.queue)
    _no_internet(box)
    with pytest.raises(la.Refused) as e:
        _accept(box, sha="f" * 64)
    assert e.value.why == la.UNAVAILABLE


@pytest.mark.parametrize("state", ["limited", "portal"])
def test_after_setup_nms_word_is_not_taken_for_offline(tmp_path, state):
    """NetworkManager can say limited or portal for good on a network that works (its
    probe host blocked: a Pi-hole, a corporate proxy). The quick queue is setup's alone
    (the marker): an administrator's acceptance after setup still fetches and sends."""
    box, server = _box(tmp_path, gate=False, caller=ADMIN_UID)
    _no_internet(box, state)
    assert _accept(box) == {"ok": True, "state": la.RECORDED}
    assert server.posts() and any(u.endswith("/manifest/stable.json") for u, _ in server.calls)


def test_connectivity_that_cannot_be_told_tries_the_network():
    assert not la.Box(connectivity=lambda: "unknown").offline()
    assert not la.Box(connectivity=lambda: "full").offline()
    assert la.Box(connectivity=lambda: "limited").offline()


def test_a_queue_without_the_marker_is_not_sent(tmp_path):
    box, server = _box(tmp_path)
    _offline(box, server)
    _accept(box)
    os.unlink(box.gate.path)
    server.online, sent = True, len(server.posts())
    assert la.handle(box, "flush", {}) == {"ok": True, "state": la.NOT_OFFERED, "sent": False}
    assert len(server.posts()) == sent and not os.path.exists(box.record)


# ------------------------------------------------------------------ main


def _main(monkeypatch, capsys, box, verb, req):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(req)))
    rc = la.main([verb], box=box)
    out = capsys.readouterr()
    return rc, json.loads(out.out), out.err


def test_main_takes_its_request_on_stdin_and_the_email_reaches_no_output(monkeypatch, capsys, tmp_path):
    box, server = _box(tmp_path)
    rc, reply, err = _main(monkeypatch, capsys, box, "accept", {"email": EMAIL, "eula_sha256": SHA, "owner_use": "personal"})
    assert rc == 0 and reply == {"ok": True, "state": la.RECORDED}
    assert EMAIL not in json.dumps(reply) + err
    rc, reply, err = _main(monkeypatch, capsys, box, "accept", {"email": "stranger@example.org", "eula_sha256": SHA, "owner_use": "personal"})
    assert rc == 2 and reply["why"] == la.ACCEPTED and "stranger" not in json.dumps(reply) + err
    # An error nobody expected, by its type alone.
    def boom(*a, **k):
        raise RuntimeError(f"failed for {EMAIL}")
    box2, _ = _box(tmp_path / "x", server=boom)
    rc, reply, err = _main(monkeypatch, capsys, box2, "accept", {"email": EMAIL, "eula_sha256": SHA, "owner_use": "personal"})
    assert rc == 1 and reply == {"ok": False, "why": la.FAILED} and err == "license_accept: RuntimeError\n"


def test_main_refuses_without_root(monkeypatch, capsys):
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    assert la.main(["status"]) == 2
    assert json.loads(capsys.readouterr().out)["why"] == la.REFUSED


def test_a_flush_says_in_the_journal_only_what_it_sent(monkeypatch, capsys, tmp_path):
    box, server = _box(tmp_path)
    rc, reply, err = _main(monkeypatch, capsys, box, "flush", {})
    assert rc == 0 and err == ""
    _offline(box, server)
    _accept(box)
    server.online = True
    rc, reply, err = _main(monkeypatch, capsys, box, "flush", {})
    assert err == "license_accept: the queued acceptance: recorded\n" and EMAIL not in err


# ------------------------------------------------------------------ packaging


def test_the_package_ships_the_helper_on_the_system_python_with_its_sudoers_line():
    nfpm = (ROOT / "packaging/nfpm.yaml").read_text()
    assert "  - src: brain/teaport_brain/license_accept.py\n    dst: /usr/lib/teaport/license_accept.py\n" in nfpm
    from teaport_brain import owner_license
    assert owner_license.ACCEPT_HELPER == "/usr/lib/teaport/license_accept.py"
    imports = set(re.findall(r"^(?:import|from) ([\w.]+)", (ROOT / "brain/teaport_brain/license_accept.py").read_text(), re.M))
    assert imports <= {"fcntl", "hashlib", "json", "os", "pwd", "re", "secrets", "stat", "subprocess", "sys", "tempfile", "time", "unicodedata",
                       "urllib.error", "urllib.request"}, imports
    sync = (ROOT / "packaging/deb/sudoers-sync").read_text()
    assert "accept=/usr/lib/teaport/license_accept.py" in sync
    assert '"$user ALL=(root) NOPASSWD:$login_tags /usr/bin/python3 $accept *"' in sync   # NOLOG_INPUT: the email
    assert 'for h in "$helper" "$wifi" "$login" "$accept" "$link"; do' in sync
    # brain-deb-check's composite action (ci.yml's brain-deb-check job and release-deb.yml use it)
    assert "/usr/lib/teaport/license_accept.py" in (ROOT / ".github/actions/brain-deb-check/action.yml").read_text()


def test_the_timer_sends_a_queue_and_links_as_root_only_where_there_is_something_to_do():
    unit = (ROOT / "packaging/deb/teaport-license-owner.service").read_text()
    lines = [ln for ln in unit.splitlines() if ln and not ln.startswith("#")]
    assert "ConditionPathExists=|/var/lib/teaport/eula-queued.json" in lines
    assert "ConditionPathExists=|/var/lib/teaport-owner/license-pending" in lines
    assert [ln for ln in lines if ln.startswith("ExecStart=")] == [
        "ExecStart=/usr/bin/python3 -I /usr/lib/teaport/license_accept.py flush",
        "ExecStart=/usr/bin/python3 -I /usr/lib/teaport/license_link.py link"]
    assert not any(ln.startswith(("User=", "EnvironmentFile=")) for ln in lines)   # root, no run-user env
    assert la.QUEUE_PATH == "/var/lib/teaport/eula-queued.json" and la.GATE_PATH == "/var/lib/teaport-owner/license-pending"
    timer = (ROOT / "packaging/deb/teaport-license-owner.timer").read_text()
    assert "OnBootSec=2min" in timer and "OnUnitInactiveSec=15min" in timer
    nfpm = (ROOT / "packaging/nfpm.yaml").read_text()
    assert ("  - src: /usr/lib/systemd/system/teaport-license-owner.timer\n"
            "    dst: /usr/lib/systemd/system/timers.target.wants/teaport-license-owner.timer\n"
            "    type: symlink\n") in nfpm
    assert "systemctl start teaport-license-owner.timer" in (ROOT / "packaging/deb/postinst").read_text()


def test_the_record_is_the_receipt_install_sh_reads():
    sh = (ROOT / "install.sh").read_text()
    assert 'EULA_RECEIPT="$STATE/eula-accepted.json"' in sh and 'STATE="${TEAPORT_STATE:-/var/lib/teaport}"' in sh
    assert la.RECORD_PATH == "/var/lib/teaport/eula-accepted.json"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))


# ------------------------------------------------------------------ the Commercial License Terms

def _terms_box(tmp_path, **kw):
    """A box whose manifests (installed and the channel's) name the terms beside the license."""
    box, server = _box(tmp_path, installed=manifest(terms=TERMS), **kw)
    server.manifest = manifest(terms=TERMS)
    return box, server


BIZ = {"organization": "  Acme Widgets S.r.l. ", "signer_name": "Ada Rossi", "signer_role": "Director"}


def _accept_terms(box, owner_use="personal", terms_sha=TERMS_SHA, **extra):
    return la.handle(box, "accept", {"email": EMAIL, "eula_sha256": SHA, "owner_use": owner_use,
                                     "terms_sha256": terms_sha, **extra})


def test_the_text_comes_with_the_terms_the_manifest_names_and_keeps_them(tmp_path):
    box, server = _terms_box(tmp_path)
    doc = la.handle(box, "text", {})
    assert doc["terms"] == {"version": "1.0", "sha256": TERMS_SHA, "text": TERMS_TEXT}
    assert pathlib.Path(box.terms_path("1.0")).read_text() == TERMS_TEXT and _mode(box.terms_path("1.0")) == 0o644
    # Terms it names but cannot show: no step that shows the license alone.
    pathlib.Path(box.terms_path("1.0")).unlink()
    server.manifest["engine"]["terms"]["sha256"] = "0" * 64
    with pytest.raises(la.Refused) as e:
        la.handle(box, "text", {})
    assert e.value.why == la.UNAVAILABLE


def test_a_home_owner_accepts_both_and_names_no_one(tmp_path):
    box, server = _terms_box(tmp_path)
    assert _accept_terms(box) == {"ok": True, "state": la.RECORDED}
    [body] = server.posts()
    assert (body["terms_version"], body["terms_sha256"]) == ("1.0", TERMS_SHA)
    assert not set(body) & set(la.BUSINESS_FIELDS)
    rec = json.loads(pathlib.Path(box.record).read_text())
    assert (rec["terms_version"], rec["terms_sha256"]) == ("1.0", TERMS_SHA)
    assert not set(rec) & set(la.BUSINESS_FIELDS)


TERMS_FIXTURE = ROOT / "worker/test/fixtures/setup-accept-terms.json"


def test_a_business_sends_the_company_and_who_accepts_for_it_as_the_workers_tests_send(tmp_path):
    box, server = _terms_box(tmp_path)
    _accept_terms(box, owner_use="business", **BIZ)
    [body] = server.posts()
    assert body == json.loads(TERMS_FIXTURE.read_text()), "regenerate the fixture from send()'s body"
    assert body["organization"] == "Acme Widgets S.r.l."   # trimmed
    rec = json.loads(pathlib.Path(box.record).read_text())
    assert {k: rec[k] for k in la.BUSINESS_FIELDS} == {"organization": "Acme Widgets S.r.l.",
                                                       "signer_name": "Ada Rossi", "signer_role": "Director"}


@pytest.mark.parametrize("bad", [
    {"organization": None}, {"signer_name": ""}, {"signer_role": "   "}, {"signer_name": 7},
    {"organization": "x" * 121}, {"signer_name": "y" * 81}, {"signer_role": "\U0001F600" * 41},
    {"signer_name": "Ada\nRossi"}, {"signer_name": "Bob\u202e rotceriD"}, {"signer_role": "CEO\u0085"},
])
def test_a_business_must_name_the_company_the_person_and_the_role(tmp_path, bad):
    box, server = _terms_box(tmp_path)
    with pytest.raises(la.Refused) as e:
        _accept_terms(box, owner_use="business", **{**BIZ, **bad})
    assert e.value.why == la.BUSINESS and server.posts() == [] and not os.path.exists(box.queue)


def test_names_at_the_limits_and_with_a_joiner_are_names():
    assert la.valid_field("x" * 120, 120) and la.valid_field("é" * 80, 80)
    assert la.valid_field("\U0001F600" * 40, 80) and not la.valid_field("\U0001F600" * 41, 80)
    # Trimmed as JavaScript trims: U+0085 is no blank there, and a control character
    assert not la.valid_field("CEO\u0085", 80) and la.valid_field("\u3000CEO\u00a0", 80)
    assert not la.valid_field("Ada\ud800", 80)   # a lone surrogate, as JSON can carry
    assert la.valid_field("\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645", 80)


def test_the_business_fields_go_only_with_a_business_and_the_terms(tmp_path):
    box, server = _terms_box(tmp_path)
    with pytest.raises(la.Refused) as e:
        _accept_terms(box, owner_use="personal", **BIZ)
    assert e.value.why == la.BUSINESS
    box2, server2 = _box(tmp_path / "b")   # a manifest with no terms
    with pytest.raises(la.Refused) as e:
        la.handle(box2, "accept", {"email": EMAIL, "eula_sha256": SHA, "owner_use": "business", **BIZ})
    assert e.value.why == la.BUSINESS
    assert server.posts() == [] and server2.posts() == []


@pytest.mark.parametrize("sent", [None, "0" * 64])
def test_the_terms_accepted_are_the_ones_shown(tmp_path, sent):
    box, server = _terms_box(tmp_path)
    with pytest.raises(la.Refused) as e:
        _accept_terms(box, terms_sha=sent)
    assert e.value.why == la.CHANGED and server.posts() == []


def test_terms_named_for_a_release_that_has_none_are_refused(tmp_path):
    box, server = _box(tmp_path)
    with pytest.raises(la.Refused) as e:
        _accept_terms(box)
    assert e.value.why == la.CHANGED and server.posts() == []


def test_without_terms_in_the_manifest_the_step_is_as_it_was(tmp_path):
    box, server = _box(tmp_path)
    _accept(box, owner_use="business")
    [body] = server.posts()
    assert not {"terms_version", "terms_sha256", *la.BUSINESS_FIELDS} & set(body)


def test_offline_the_queue_holds_the_terms_and_names_and_the_flush_sends_them(tmp_path):
    box, server = _terms_box(tmp_path)
    _offline(box, server)
    box._offline = None
    box._connectivity = lambda: "none"
    assert _accept_terms(box, owner_use="business", **BIZ) == {"ok": True, "state": la.QUEUED}
    q = json.loads(pathlib.Path(box.queue).read_text())
    assert (q["terms_version"], q["terms_sha256"], q["signer_name"]) == ("1.0", TERMS_SHA, "Ada Rossi")
    assert _mode(box.queue) == 0o600 and server.posts() == []
    server.online = True
    box._offline = None
    box._connectivity = lambda: "full"
    assert la.handle(box, "flush", {})["state"] == la.RECORDED
    [body] = server.posts()
    assert body == json.loads(TERMS_FIXTURE.read_text())


def test_offline_from_kept_copies_the_page_names_the_terms(tmp_path):
    # The installed manifest is from before the terms; the page showed copies kept on the box.
    box, server = _box(tmp_path)
    la.handle(box, "text", {})
    pathlib.Path(box.terms_path("1.0")).write_text(TERMS_TEXT)
    server.online = False
    box._offline = None
    box._connectivity = lambda: "none"
    # The installed manifest moved on since (another license): the copy kept is what was shown.
    pathlib.Path(box.installed_manifest).write_text(json.dumps(manifest(version="2.1", sha="1" * 64)))
    assert _accept_terms(box)["state"] == la.QUEUED
    q = json.loads(pathlib.Path(box.queue).read_text())
    assert (q["version"], q["terms_version"], q["terms_sha256"]) == ("2.0", "1.0", TERMS_SHA)
    # Terms kept on the box, and an acceptance naming none: not of what the page showed.
    pathlib.Path(box.queue).unlink()
    with pytest.raises(la.Refused) as e:
        la.handle(box, "accept", {"email": EMAIL, "eula_sha256": SHA, "owner_use": "personal"})
    assert e.value.why == la.CHANGED and not os.path.exists(box.queue)
    # A copy of terms that is not on the box: nothing to accept.
    with pytest.raises(la.Refused) as e:
        _accept_terms(box, terms_sha="2" * 64)
    assert e.value.why == la.UNAVAILABLE


def test_offline_newer_terms_the_page_showed_are_the_ones_accepted(tmp_path):
    # Installed: the license and older terms. The page, online, showed the channel's newer ones.
    newer = TERMS_TEXT + "Section 9 changed.\n"
    newer_sha = hashlib.sha256(newer.encode()).hexdigest()
    old_terms = {**TERMS, "version": "0.9", "sha256": "a" * 64}
    box, server = _box(tmp_path, installed=manifest(terms=old_terms))
    server.manifest = manifest(terms={**TERMS, "version": "1.1", "sha256": newer_sha})
    server.terms_text = newer.encode()
    assert la.handle(box, "text", {})["terms"]["sha256"] == newer_sha   # the page, online, shows them
    assert pathlib.Path(box.terms_path("1.1")).read_text() == newer      # and keeps their copy
    server.online = False
    box._offline = None
    box._connectivity = lambda: "none"
    assert _accept_terms(box, terms_sha=newer_sha)["state"] == la.QUEUED
    q = json.loads(pathlib.Path(box.queue).read_text())
    assert (q["terms_version"], q["terms_sha256"]) == ("1.1", newer_sha)
    # Terms that are on the box nowhere: still refused.
    pathlib.Path(box.queue).unlink()
    with pytest.raises(la.Refused) as e:
        _accept_terms(box, terms_sha="b" * 64)
    assert e.value.why == la.CHANGED


def test_a_queue_for_terms_that_changed_meanwhile_is_dropped_and_the_step_offered_again(tmp_path):
    box, server = _terms_box(tmp_path)
    _offline(box, server)
    box._offline = None
    box._connectivity = lambda: "none"
    _accept_terms(box)
    server.online = True
    server.accept = (409, {"error": "terms_changed", "terms_version": "1.1", "terms_sha256": "f" * 64})
    box._offline = None
    box._connectivity = lambda: "full"
    assert la.handle(box, "flush", {}) == {"ok": False, "state": la.DROPPED, "sent": True, "why": la.DROPPED}
    assert not os.path.exists(box.queue) and la.handle(box, "status", {})["state"] == la.PENDING
