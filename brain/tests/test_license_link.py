#
# The link helper (license_link.py, #465) puts the owner's acceptance on the box's appliance
# key, with the box's link secret, which only root can read. The run user is the agent's, so
# what has to hold:
#   - it takes no acceptance id, nor anything else: it links the acceptance on the box's
#     record, the key in license.json and the secret, all read here;
#   - the run user may ask only while setup is unfinished (no verified owner's session from
#     the setup page exists: its key is in brain.env, which the run user reads); root's own
#     call (the timer) and another administrator's (the owner's login, through sudo with
#     their password) may always; a brain's user that cannot be told counts as the run user;
#   - a re-link to the acceptance already linked is a no-op, with no request at all;
#   - a link made removes provisioning's marker: setup is finished;
#   - without the secret file it logs that and does nothing; a secret file anyone else can
#     read or write is refused; the secret reaches no reply and no log line;
#   - the secret goes only to the license server built in: a record naming another gets
#     nothing sent;
#   - a refusal from the license server is not asked again by the timer for the same
#     acceptance, key and secret, but is by an explicit call; a busy one (409 conflict) is;
#     one that says the acceptance is no longer one it links (409 eula_changed, 404
#     unknown_acceptance) clears the setup's record and keeps the marker, so the setup step
#     is offered again; no secret yet keeps both, and links once the secret is there.
# Every id and secret here is made up for the test.
#
# Run: python test_license_link.py   (or via pytest test_suite.py)
#
import base64
import io
import json
import os
import pathlib
import re

import pytest

from teaport_brain import license_link as ll

ROOT = pathlib.Path(__file__).resolve().parents[2]
API = "https://get.teaspoon.tech/api"
AID = "Acc0123456789abcdefABCDEF"
LID = "TPL-0123456789ABCDEFGHJK"
DEVICE = "tpdev2-" + "ab" * 16
SECRET = base64.urlsafe_b64encode(bytes(range(32))).decode().rstrip("=")
RUN_UID, OWNER_UID = 1001, 1002


class Server:
    """POST <api>/license/link as the box reaches it: each request logged."""

    def __init__(self, answer=(200, {"license_id": LID, "linked": True, "changed": True})):
        self.answer, self.calls = answer, []

    def __call__(self, url, body):
        self.calls.append((url, body))
        status, answer = self.answer
        return status, json.dumps(answer).encode()


def _box(tmp_path, gate=True, record=True, key=True, secret=True, caller=None, run_uid=RUN_UID, server=None,
         tier="appliance", method="setup"):
    """A pretend box: the record, provisioning's marker, license.json and the secret file
    (root's here = this test's uid). `caller`: SUDO_UID (None: root's own call)."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    owner = tmp_path / "owner"
    owner.mkdir(mode=0o700)
    if gate:
        (owner / "license-pending").write_text("")
        (owner / "license-pending").chmod(0o600)
    state = tmp_path / "state"
    state.mkdir()
    if record:
        (state / "eula-accepted.json").write_text(json.dumps({
            "version": "2.0", "method": method, "acceptance_id": AID if method != "factory" else "maker-" + "x" * 24,
            "recorded_with": API, "email": "owner@example.com"}))
    etc = tmp_path / "etc"
    etc.mkdir()
    if key:
        (etc / "license.json").write_text(json.dumps({"payload": {
            "v": 2, "license_id": LID, "tier": tier, "device": DEVICE, "issued_at": 1, "engine_major": 1, "kid": "k"},
            "signature": "x"}))
    if secret:
        (etc / "license-link.secret").write_text(SECRET + "\n")
        (etc / "license-link.secret").chmod(0o600)
    server = server or Server()
    box = ll.Box(str(state / "eula-accepted.json"), str(state / "license-link.json"),
                 ll.Marker(str(owner / "license-pending"), owner=os.getuid()), str(etc / "license.json"),
                 str(etc / "license-link.secret"), net=server, caller=caller, run_uid=run_uid,
                 now=lambda: 1764300000, secret_owner=os.getuid())
    return box, server


def _link(box, log=None):
    lines = [] if log is None else log
    return ll.link(box, log=lines.append)


# ------------------------------------------------------------------ what it takes


@pytest.mark.parametrize("req", [{"acceptance_id": AID}, {"acceptance_id": "Stranger0123456789"},
                                 {"license_id": LID}, {"link_secret": SECRET}, {"device": DEVICE}, {"x": 1}])
@pytest.mark.parametrize("verb", ["link", "status"])
def test_an_acceptance_argument_or_any_other_is_refused(tmp_path, verb, req):
    box, server = _box(tmp_path, caller=RUN_UID)
    with pytest.raises(ll.Refused) as e:
        ll.handle(box, verb, req)
    assert e.value.why == ll.REFUSED and "takes nothing" in str(e.value)
    assert server.calls == [] and os.path.exists(box.gate.path)


def test_it_links_the_acceptance_on_the_record_with_the_key_and_the_secret(tmp_path):
    box, server = _box(tmp_path, caller=RUN_UID)
    lines = []
    assert _link(box, lines) == {"ok": True, "linked": True, "changed": True}
    assert server.calls == [(f"{API}/license/link",
                             {"acceptance_id": AID, "license_id": LID, "device": DEVICE, "link_secret": SECRET})]
    done = json.loads(pathlib.Path(box.linked).read_text())
    assert done == {"acceptance_id": AID, "license_id": LID, "linked": True, "worked": True, "at": 1764300000}
    assert os.stat(box.linked).st_mode & 0o777 == 0o600
    # Setup is finished: the marker is gone.
    assert not os.path.exists(box.gate.path)
    assert ll.handle(box, "status", {}) == {"state": ll.LINKED}
    assert SECRET not in "\n".join(lines) + json.dumps(done)


# ------------------------------------------------------------------ who may ask


def test_outside_setup_the_run_user_is_refused(tmp_path):
    box, server = _box(tmp_path, gate=False, caller=RUN_UID)
    with pytest.raises(ll.Refused) as e:
        _link(box)
    assert e.value.why == ll.SETUP_DONE and server.calls == []
    # A brain's user that cannot be told counts as the run user.
    box2, server2 = _box(tmp_path / "u", gate=False, caller=RUN_UID, run_uid=None)
    with pytest.raises(ll.Refused):
        _link(box2)
    assert server2.calls == []


def test_outside_setup_root_and_the_owners_own_login_may(tmp_path):
    for i, caller in enumerate((None, 0, OWNER_UID)):
        box, server = _box(tmp_path / str(i), gate=False, caller=caller)
        assert _link(box)["linked"] is True and len(server.calls) == 1


def test_during_setup_the_run_user_may_and_only_links_the_record(tmp_path):
    box, server = _box(tmp_path, caller=RUN_UID)
    assert _link(box)["linked"] is True
    assert server.calls[0][1]["acceptance_id"] == AID


def test_the_caller_is_sudos_word_not_the_run_users(monkeypatch):
    monkeypatch.setenv("SUDO_UID", str(RUN_UID))
    assert ll.Box.real().caller == RUN_UID
    monkeypatch.delenv("SUDO_UID")
    assert ll.Box.real().caller is None
    monkeypatch.setenv("SUDO_UID", "not a number")
    assert ll.Box.real().caller is None


# ------------------------------------------------------------------ a no-op, and nothing to link


def test_a_relink_to_the_same_acceptance_is_a_no_op(tmp_path):
    box, server = _box(tmp_path, caller=RUN_UID)
    _link(box)
    pathlib.Path(box.gate.path).write_text("")   # a cut before the marker went
    os.chmod(box.gate.path, 0o600)
    before = pathlib.Path(box.linked).read_text()
    assert _link(box) == {"ok": True, "linked": True, "changed": False}
    assert len(server.calls) == 1, "no second request"
    assert pathlib.Path(box.linked).read_text() == before and not os.path.exists(box.gate.path)
    # The server's own answer for one sent anyway (another box state): the same.
    box2, server2 = _box(tmp_path / "s", server=Server((200, {"license_id": LID, "linked": True, "changed": False})))
    lines = []
    assert _link(box2, lines) == {"ok": True, "linked": True, "changed": False}
    assert "(it was already)" in lines[-1]


def test_a_new_acceptance_on_the_record_is_linked_again(tmp_path):
    box, server = _box(tmp_path)
    _link(box)
    rec = json.loads(pathlib.Path(box.record).read_text())
    rec["acceptance_id"] = "NewOwner0123456789abcdef"   # a resale: the next owner's setup
    pathlib.Path(box.record).write_text(json.dumps(rec))
    assert _link(box)["linked"] is True and server.calls[-1][1]["acceptance_id"] == "NewOwner0123456789abcdef"


def test_without_the_secret_file_it_logs_that_and_does_nothing(tmp_path):
    box, server = _box(tmp_path, secret=False, caller=RUN_UID)
    lines = []
    assert _link(box, lines) == {"ok": True, "linked": False, "why": ll.NO_SECRET}
    assert server.calls == [] and os.path.exists(box.gate.path) and not os.path.exists(box.linked)
    assert len(lines) == 1 and "no link secret on this box" in lines[0] and "teaport#475" in lines[0]
    assert ll.handle(box, "status", {}) == {"state": ll.NO_SECRET}


@pytest.mark.parametrize("what", ["no_key", "personal_key", "no_record", "factory_record"])
def test_with_nothing_to_link_it_sends_nothing(tmp_path, what):
    kw = {"no_key": {"key": False}, "personal_key": {"tier": "personal"}, "no_record": {"record": False},
          "factory_record": {"method": "factory"}}[what]
    box, server = _box(tmp_path, **kw)
    r = _link(box)
    assert r["ok"] is True and r["linked"] is False and r["why"] in (ll.NO_KEY, ll.NO_ACCEPTANCE)
    assert server.calls == [] and os.path.exists(box.gate.path)


@pytest.mark.parametrize("mode", [0o640, 0o644, 0o604, 0o660])
def test_a_secret_file_anyone_else_can_read_or_write_is_refused(tmp_path, mode):
    box, server = _box(tmp_path)
    os.chmod(box.secret, mode)
    with pytest.raises(ll.Refused) as e:
        _link(box)
    assert e.value.why == ll.FAILED and server.calls == []
    assert SECRET not in str(e.value)


@pytest.mark.parametrize("text", ["short\n", SECRET + "=\n", SECRET + "\n\n", " " + SECRET, SECRET[:-1] + "!"])
def test_a_file_that_is_not_a_secret_is_refused(tmp_path, text):
    box, server = _box(tmp_path)
    pathlib.Path(box.secret).write_text(text)
    with pytest.raises(ll.Refused):
        _link(box)
    assert server.calls == []


def test_a_secret_that_is_a_link_is_refused(tmp_path):
    box, server = _box(tmp_path)
    real = pathlib.Path(tmp_path, "elsewhere")
    real.write_text(SECRET)
    real.chmod(0o600)
    os.unlink(box.secret)
    os.symlink(real, box.secret)
    with pytest.raises(ll.Refused):
        _link(box)
    assert server.calls == []


# ------------------------------------------------------------------ the license server's answers


@pytest.mark.parametrize("code, why", [("device_mismatch", "device_mismatch"), ("bad_link_secret", ll.CAUSE_UNKNOWN)])
def test_a_refusal_is_not_asked_again_by_the_timer_but_is_by_an_explicit_call(tmp_path, code, why):
    # An ordinary refusal, remembered; and bad_link_secret, said as a failed link, the same way.
    box, server = _box(tmp_path, server=Server((403, {"error": code, "message": "no"})))
    lines = []
    assert _link(box, lines) == {"ok": False, "why": why}
    assert (f"HTTP 403, {code}" if code != "bad_link_secret" else "license link failed") in lines[-1]
    assert SECRET not in "\n".join(lines)
    assert _link(box) == {"ok": False, "why": why} and len(server.calls) == 1   # the timer: not again
    box.caller = OWNER_UID
    _link(box)
    assert len(server.calls) == 2                                                            # the owner: again
    assert os.path.exists(box.gate.path)
    # A new secret (the box provisioned again) is asked at once, even by the timer.
    box.caller = None
    other = base64.urlsafe_b64encode(bytes(range(1, 33))).decode().rstrip("=")
    pathlib.Path(box.secret).write_text(other)
    server.answer = (200, {"license_id": LID, "linked": True, "changed": True})
    assert _link(box)["linked"] is True and server.calls[-1][1]["link_secret"] == other


@pytest.mark.parametrize("status", [0, 500, 503, 429])
def test_no_answer_or_a_busy_server_is_asked_again_and_keeps_setup_open(tmp_path, status):
    box, server = _box(tmp_path, server=Server((status, {"error": "busy"})))
    assert _link(box) == {"ok": False, "why": ll.UNREACHABLE}
    assert _link(box)["why"] == ll.UNREACHABLE and len(server.calls) == 2
    assert os.path.exists(box.gate.path) and not os.path.exists(box.linked)


def test_a_server_code_that_is_not_one_is_not_passed_on(tmp_path):
    box, _ = _box(tmp_path, server=Server((403, {"error": "<script>" + SECRET})))
    assert _link(box) == {"ok": False, "why": ll.REFUSED}


@pytest.mark.parametrize("api", ["https://attacker.example/api", "http://get.teaspoon.tech/api", "",
                                 "https://get.teaspoon.tech.attacker.example/api"])
def test_a_record_naming_another_server_never_gets_the_secret(tmp_path, api):
    box, server = _box(tmp_path)
    rec = json.loads(pathlib.Path(box.record).read_text())
    rec["recorded_with"] = api
    pathlib.Path(box.record).write_text(json.dumps(rec))
    lines = []
    assert _link(box, lines) == {"ok": False, "why": ll.OTHER_SERVER}
    assert server.calls == [] and SECRET not in "\n".join(lines)
    assert os.path.exists(box.gate.path)


def test_the_secret_goes_to_the_built_in_server_only(tmp_path):
    box, server = _box(tmp_path)
    _link(box)
    assert [u for u, _ in server.calls] == [f"{ll.API}/license/link"] and ll.API == "https://get.teaspoon.tech/api"
    from teaport_brain import license_accept
    assert (ll.API, ll.ORIGIN, ll.LOCK_NAME) == (license_accept.API, license_accept.ORIGIN, license_accept.LOCK_NAME)


@pytest.mark.parametrize("answer", [(409, {"error": "eula_changed", "eula_version": "3.0"}), (404, {"error": "unknown_acceptance"})])
def test_an_acceptance_the_server_no_longer_links_is_accepted_again_at_setup(tmp_path, answer):
    from teaport_brain import license_accept
    from test_license_accept import _box as _accept_box
    abox, _ = _accept_box(tmp_path / "a")
    box, server = _box(tmp_path / "l", server=Server(answer))
    # One box: the link helper's paths are the accept helper's.
    box.record, box.linked, box.gate = abox.record, abox.linked, abox.gate
    pathlib.Path(box.record).write_text(json.dumps({"version": "2.0", "method": "setup", "acceptance_id": AID,
                                                    "recorded_with": API, "email": "owner@example.com"}))
    assert license_accept.handle(abox, "status", {})["state"] == license_accept.RECORDED
    assert _link(box) == {"ok": False, "why": ll.ACCEPT_AGAIN}
    assert not os.path.exists(box.record) and os.path.exists(box.gate.path)
    assert license_accept.handle(abox, "status", {})["state"] == license_accept.PENDING   # offered again
    # The timer then has nothing to link, and asks nothing.
    assert _link(box)["why"] == ll.NO_ACCEPTANCE and len(server.calls) == 1


def test_an_installers_receipt_is_not_cleared_by_a_stale_answer(tmp_path):
    box, server = _box(tmp_path, method="tty", server=Server((409, {"error": "eula_changed"})))
    assert _link(box)["why"] == ll.ACCEPT_AGAIN
    assert os.path.exists(box.record)


def test_a_busy_server_conflict_is_asked_again_by_the_timer(tmp_path):
    box, server = _box(tmp_path, server=Server((409, {"error": "conflict"})))
    assert _link(box) == {"ok": False, "why": ll.UNREACHABLE}
    server.answer = (200, {"license_id": LID, "linked": True, "changed": True})
    assert _link(box)["linked"] is True and len(server.calls) == 2


def test_no_secret_yet_keeps_the_record_and_the_marker_and_links_once_it_is_there(tmp_path):
    box, server = _box(tmp_path, secret=False)
    for _ in range(2):
        assert _link(box)["why"] == ll.NO_SECRET
    assert server.calls == [] and os.path.exists(box.record) and os.path.exists(box.gate.path)
    assert not os.path.exists(box.linked), "no refusal remembered"
    pathlib.Path(box.secret).write_text(SECRET + "\n")   # install.sh (I1) writes it
    os.chmod(box.secret, 0o600)
    assert _link(box)["linked"] is True and not os.path.exists(box.gate.path)


class Rotating:
    """The license server's handover (worker/src/index.js link()): a link with the current
    secret and none pending answers a new one, keeping the presented one as the previous; the
    current one with one pending confirms (no new secret); the previous one again mints
    another. Each request logged; `drop`: the requests (by number) whose answer is lost."""

    def __init__(self, current=SECRET, drop=()):
        self.current, self.previous, self.calls, self.drop, self.n = current, None, [], set(drop), 0
        self.pending = False    # link_secret_prev_expires set: a handover to confirm
        self.recovery = False   # the current secret is a recovery code: not kept after its link

    def __call__(self, url, body):
        self.n += 1
        self.calls.append(body["link_secret"])
        given = body["link_secret"]
        if given == self.current and not self.pending:
            new = base64.urlsafe_b64encode(os.urandom(32)).decode().rstrip("=")
            self.previous, self.current = self.current, new   # a recovery code too: until the confirm
            self.pending, self.recovery = True, False
            answer = {"license_id": LID, "linked": True, "changed": True, "link_secret": new}
        elif given == self.current:
            self.previous, self.pending = None, False
            answer = {"license_id": LID, "linked": True, "changed": False}
        elif given == self.previous:
            new = base64.urlsafe_b64encode(os.urandom(32)).decode().rstrip("=")
            self.current = new
            answer = {"license_id": LID, "linked": True, "changed": False, "link_secret": new}
        else:
            return 403, json.dumps({"error": "bad_link_secret"}).encode()
        if self.n in self.drop:
            return 0, b""
        return 200, json.dumps(answer).encode()


def _secret(box):
    return pathlib.Path(box.secret).read_text().strip()


def test_a_link_writes_the_new_secret_and_shows_it_before_it_is_done(tmp_path):
    server = Rotating()
    box, _ = _box(tmp_path, server=server)
    assert _link(box) == {"ok": True, "linked": True, "changed": True}
    assert server.calls[0] == SECRET and server.calls[1] == _secret(box) == server.current, "the confirm"
    assert len(server.calls) == 2 and server.previous is None
    assert os.stat(box.secret).st_mode & 0o777 == 0o600 and _secret(box) != SECRET
    assert not os.path.exists(box.gate.path) and json.loads(pathlib.Path(box.linked).read_text())["linked"] is True


def test_a_secret_the_box_could_not_write_is_minted_again_and_nothing_is_locked_out(tmp_path, monkeypatch):
    server = Rotating()
    box, _ = _box(tmp_path, server=server)
    real = ll.write_secret
    monkeypatch.setattr(ll, "write_secret", lambda box, secret: (_ for _ in ()).throw(OSError(28, "No space left")))
    with pytest.raises(OSError):
        _link(box)
    assert _secret(box) == SECRET and os.path.exists(box.gate.path) and not os.path.exists(box.linked)
    monkeypatch.setattr(ll, "write_secret", real)
    assert _link(box)["linked"] is True            # the old one again: another, written, confirmed
    assert server.calls[:2] == [SECRET, SECRET] and _secret(box) == server.current and server.previous is None


def test_a_lost_confirm_is_sent_again_with_the_new_secret(tmp_path):
    server = Rotating(drop={2})
    box, _ = _box(tmp_path, server=server)
    assert _link(box) == {"ok": False, "why": ll.UNREACHABLE}
    assert _secret(box) == server.current and os.path.exists(box.gate.path), "written, not yet confirmed"
    assert _link(box)["linked"] is True and server.previous is None
    assert server.calls[-1] == _secret(box)


def test_a_new_secret_that_is_not_one_is_not_written(tmp_path):
    box, server = _box(tmp_path, server=Server((200, {"linked": True, "changed": True, "link_secret": "../../etc/passwd"})))
    assert _link(box) == {"ok": False, "why": ll.FAILED}
    assert _secret(box) == SECRET and os.path.exists(box.gate.path)


def test_the_owner_holding_the_box_re_links_it_through_the_endpoint(tmp_path):
    # Support's primary re-link: after the link, the administrator (sudo, their password) puts
    # their own acceptance on the box and links it; the server checks the box's secret.
    server = Rotating()
    box, _ = _box(tmp_path, server=server, caller=RUN_UID)
    _link(box)
    rec = json.loads(pathlib.Path(box.record).read_text())
    rec["acceptance_id"] = "TheRealOwner000000000001"      # license_accept.py, as the admin
    pathlib.Path(box.record).write_text(json.dumps(rec))
    with pytest.raises(ll.Refused):                         # the run user cannot, setup being done
        _link(box)
    box.caller = OWNER_UID
    assert _link(box) == {"ok": True, "linked": True, "changed": True}
    assert json.loads(pathlib.Path(box.linked).read_text())["acceptance_id"] == "TheRealOwner000000000001"


def test_a_copy_that_took_the_link_makes_it_lost_and_said_and_a_recovery_code_takes_it_back(tmp_path):
    server = Rotating()
    box, _ = _box(tmp_path, server=server)
    _link(box)                                        # the setup's link; someone with root copies it
    copy = _secret(box)
    # A copy holder links with it (rotating it away), and the box's next link gets 403.
    server(None, {"link_secret": copy})
    server(None, {"link_secret": server.current})
    rec = json.loads(pathlib.Path(box.record).read_text())
    rec["acceptance_id"] = "NewOwner0123456789abcdef"     # the new owner's setup
    pathlib.Path(box.record).write_text(json.dumps(rec))
    lines = []
    assert _link(box, lines) == {"ok": False, "why": ll.LOST}
    assert ll.handle(box, "status", {}) == {"state": ll.LOST, "why": ll.LOST}
    assert "license link lost" in lines[-1] and "contact Teaspoon AI support" in lines[-1]
    assert copy not in "\n".join(lines)
    # Said, not silently remembered as a refusal: the timer says LOST, and asks nothing more.
    n = len(server.calls)
    assert _link(box) == {"ok": False, "why": ll.LOST} and len(server.calls) == n
    # Support sets a recovery code; the owner types it, as their login (sudo, password).
    code = base64.urlsafe_b64encode(os.urandom(32)).decode().rstrip("=")
    server.current, server.previous, server.pending, server.recovery = code, None, False, True
    box.caller = RUN_UID
    with pytest.raises(ll.Refused):                       # never the run user's
        ll.link(box, log=lambda line: None, recovery=code)
    box.caller = OWNER_UID
    assert ll.link(box, log=lambda line: None, recovery=code) == {"ok": True, "linked": True, "changed": True}
    assert _secret(box) == server.current != code, "a fresh secret, the code never written"
    assert ll.handle(box, "status", {}) == {"state": ll.LINKED}
    # The copy links nothing now.
    assert server(None, {"link_secret": copy})[0] == 403


def test_a_first_link_refused_bad_link_secret_is_a_failed_link_not_unlinked(tmp_path):
    # Its very first try: the secret does not match (a factory write error, a key issued
    # before 0005, a copy's holder who linked first). Only support fixes any of them, so it
    # is said as lost, cause unknown, not as "unlinked". Other refusals keep their own ways.
    box, server = _box(tmp_path, server=Server((403, {"error": "bad_link_secret"})))
    assert _link(box) == {"ok": False, "why": ll.CAUSE_UNKNOWN}
    assert ll.handle(box, "status", {}) == {"state": ll.LOST, "why": ll.CAUSE_UNKNOWN}
    for answer, why in [((409, {"error": "eula_changed"}), ll.ACCEPT_AGAIN),
                        ((404, {"error": "unknown_acceptance"}), ll.ACCEPT_AGAIN),
                        ((409, {"error": "conflict"}), ll.UNREACHABLE),
                        ((403, {"error": "device_mismatch"}), "device_mismatch")]:
        other, _ = _box(tmp_path / answer[1]["error"], server=Server(answer))
        assert _link(other)["why"] == why, answer
        assert ll.handle(other, "status", {})["state"] != ll.LOST, answer


@pytest.mark.parametrize("code", ["", "short", "x" * 43 + "\n", "!" * 43, SECRET + "A"])
def test_a_recovery_code_that_is_not_one_is_refused_before_anything_is_sent(tmp_path, code):
    box, server = _box(tmp_path, caller=OWNER_UID)
    with pytest.raises(ll.Refused):
        ll.link(box, log=lambda line: None, recovery=code)
    assert server.calls == []


def test_main_takes_the_recovery_code_at_its_prompt_never_its_arguments(monkeypatch, capsys, tmp_path):
    server = Rotating()
    box, _ = _box(tmp_path, server=server, caller=OWNER_UID)
    code = base64.urlsafe_b64encode(os.urandom(32)).decode().rstrip("=")
    server.current, server.recovery = code, True
    box.recovery_prompt = lambda: code + "\n"
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert ll.main(["link", "--recovery-code"], box=box) == 0
    out = capsys.readouterr()
    assert json.loads(out.out)["linked"] is True and code not in out.out + out.err
    assert ll.main(["link", "--recovery-code", code], box=box) == 2   # never on the command line


def test_a_waiting_acceptance_is_never_linked_as_the_one_it_replaces(tmp_path):
    box, server = _box(tmp_path)
    pathlib.Path(os.path.dirname(box.record), "eula-queued.json").write_text("{}")
    assert _link(box) == {"ok": True, "linked": False, "why": ll.QUEUED} and server.calls == []


def test_a_confirm_lost_after_setup_is_sent_by_the_timer(tmp_path):
    # An administrator's re-link after setup (no setup marker), whose confirm is lost: the
    # handover marker keeps the timer running, and its next link confirms.
    server = Rotating(drop={2})
    box, _ = _box(tmp_path, server=server, caller=OWNER_UID)
    os.unlink(box.gate.path)
    handover = os.path.join(os.path.dirname(box.record), ll.HANDOVER_NAME)
    assert _link(box) == {"ok": False, "why": ll.UNREACHABLE}
    assert os.path.exists(handover) and os.stat(handover).st_mode & 0o777 == 0o600
    unit = (ROOT / "packaging/deb/teaport-license-owner.service").read_text()
    assert f"ConditionPathExists=|{ll.HANDOVER_PATH}" in unit.splitlines()
    box.caller = None                                   # the timer: root's own
    assert _link(box)["linked"] is True and not server.pending
    assert not os.path.exists(handover), "settled: the timer stops"


def test_a_recovery_code_retries_a_lost_answer_and_dies_with_the_confirm(tmp_path):
    # The first answer lost (the license server rotated, the box never heard): the code, kept
    # as the previous until the confirm or its day, links again; after the confirm, never.
    server = Rotating(drop={1})
    box, _ = _box(tmp_path, server=server, caller=OWNER_UID)
    code = base64.urlsafe_b64encode(os.urandom(32)).decode().rstrip("=")
    server.current, server.recovery = code, True
    assert ll.link(box, log=lambda line: None, recovery=code) == {"ok": False, "why": ll.UNREACHABLE}
    assert server.previous == code and _secret(box) == SECRET, "nothing written"
    assert ll.link(box, log=lambda line: None, recovery=code)["linked"] is True
    assert _secret(box) == server.current and server.previous is None
    assert server(None, {"link_secret": code})[0] == 403, "the code: dead after the confirm"


def test_a_refusal_for_good_settles_the_handover(tmp_path):
    box, server = _box(tmp_path, server=Server((403, {"error": "revoked"})))
    _link(box)
    assert not os.path.exists(os.path.join(os.path.dirname(box.record), ll.HANDOVER_NAME))


@pytest.mark.parametrize("cause", ["answer_lost", "timeout"])   # the first try: above
def test_a_secret_that_never_linked_refused_after_a_timeout_is_a_failed_link_cause_unknown(tmp_path, cause):
    # A first try that never settled (the marker stays), then the secret refused: the box
    # never linked, so it cannot tell why (an answer lost and its day gone, a key with no
    # secret hash, a secret the factory wrote wrong). Said in neutral words, to ask support;
    # never as a handover lost.
    if cause == "answer_lost":
        server = Rotating(drop={1})
        box, _ = _box(tmp_path, server=server)
        assert _link(box)["why"] == ll.UNREACHABLE
        server.previous = None                  # its day is over: the box's secret is refused
    else:
        # A timeout, then the refusal (a key with no secret hash, a secret the factory wrote
        # wrong: the box sees the same).
        box, server = _box(tmp_path, server=Server((0, {})))
        assert _link(box)["why"] == ll.UNREACHABLE
        server.answer = (403, {"error": "bad_link_secret"})
    lines = []
    assert _link(box, lines) == {"ok": False, "why": ll.CAUSE_UNKNOWN}
    assert ll.handle(box, "status", {}) == {"state": ll.LOST, "why": ll.CAUSE_UNKNOWN}
    assert "license link failed" in lines[-1] and "cause unknown" in lines[-1] and "handover" not in lines[-1]
    assert not os.path.exists(os.path.join(os.path.dirname(box.record), ll.HANDOVER_NAME))


def test_a_stale_handover_marker_goes_when_the_link_is_confirmed(tmp_path):
    # A crash after the confirm left the marker: the already-linked shortcut removes it, and
    # asks nothing, so the timer stops.
    box, server = _box(tmp_path, server=Rotating())
    _link(box)
    handover = os.path.join(os.path.dirname(box.record), ll.HANDOVER_NAME)
    pathlib.Path(handover).write_text("{}")
    n = len(server.calls)
    assert _link(box) == {"ok": True, "linked": True, "changed": False}
    assert not os.path.exists(handover) and len(server.calls) == n


# ------------------------------------------------------------------ main


def test_main_reads_nothing_but_an_empty_request_and_never_prints_the_secret(monkeypatch, capsys, tmp_path):
    box, server = _box(tmp_path, caller=RUN_UID)
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert ll.main(["link"], box=box) == 0
    out = capsys.readouterr()
    assert json.loads(out.out) == {"ok": True, "linked": True, "changed": True}
    assert SECRET not in out.out + out.err
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"acceptance_id": AID})))
    assert ll.main(["link"], box=box) == 2
    assert json.loads(capsys.readouterr().out)["why"] == ll.REFUSED


def test_main_refuses_without_root(monkeypatch, capsys):
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    assert ll.main(["link"]) == 2


def test_the_package_ships_the_helper_on_the_system_python_with_its_sudoers_line():
    nfpm = (ROOT / "packaging/nfpm.yaml").read_text()
    assert "  - src: brain/teaport_brain/license_link.py\n    dst: /usr/lib/teaport/license_link.py\n" in nfpm
    from teaport_brain import owner_license
    assert owner_license.LINK_HELPER == "/usr/lib/teaport/license_link.py"
    imports = set(re.findall(r"^(?:import|from) ([\w.]+)", (ROOT / "brain/teaport_brain/license_link.py").read_text(), re.M))
    assert imports <= {"fcntl", "hashlib", "json", "os", "pwd", "re", "stat", "subprocess", "sys", "tempfile", "time",
                       "urllib.error", "urllib.request"}, imports
    sync = (ROOT / "packaging/deb/sudoers-sync").read_text()
    assert "link=/usr/lib/teaport/license_link.py" in sync
    assert '"$user ALL=(root) NOPASSWD: /usr/bin/python3 $link *"' in sync
    # brain-deb-check's composite action (ci.yml's brain-deb-check job and release-deb.yml use it)
    assert "/usr/lib/teaport/license_link.py" in (ROOT / ".github/actions/brain-deb-check/action.yml").read_text()
    assert ll.SECRET_PATH == "/etc/teaport/license-link.secret" and ll.GATE_PATH == "/var/lib/teaport-owner/license-pending"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
