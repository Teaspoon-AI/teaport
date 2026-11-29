#
# The engine license key's helper (license_key.py, teaport#474 I1): the one writer of
# /etc/teaport/license.json and /etc/teaport/license-link.secret. What has to hold:
#   - only {payload, signature} reaches license.json, whatever else the answer holds (the
#     link secret above all): the engine's strict parser refuses any other field;
#   - license.json is root's, the engine user's group, 0640; the secret file root's, 0600,
#     from the moment it exists (before a byte is in it); both whole or not at all;
#   - a factory first issue that answers no link secret is a failed provisioning: FATAL, and
#     nothing is written; a re-ask of the same record after a first issue that wrote its
#     secret is not;
#   - a renewal never touches the secret file;
#   - 503 license_unavailable and the 403s (device_cap, revoked, released, licensed_use, ...)
#     write nothing, say the server's message and its licensing contact, and are no failure;
#   - 409 eula_changed on a renewal keeps the key the box holds and says to accept again;
#   - a commercial key (installed by hand) is never replaced and never sent anywhere;
#   - only ids are sent: the acceptance or maker id, the license id, the device id;
#   - --license-file's file is installed only once the engine says it is valid here, and a
#     file that is not exactly {payload, signature}, or one the engine refuses, changes nothing;
#   - VOX_LICENSE_MODE: only off, warn or on are values the engine takes as written;
#   - a new key the engine refuses never replaces a key it accepts (KEPT_VALID), and goes in
#     when the box holds none it accepts; a device id that changed under a key the engine
#     accepts asks for nothing; a symbolic link at license.json is never replaced;
#   - a factory box that wrote its record's secret is never FATAL for a re-ask of it, after any
#     outcome in between, a crash before the status, or install.sh racing the timer;
#   - the root side of the engine's run (setpriv) has none of engine.env's environment.
# Every id, key and secret here is made up for the test.
#
# Run: python test_license_key.py   (or via pytest test_suite.py)
#
import base64
import json
import os
import stat

import pytest

from teaport_brain import license_accept, license_key as lk, license_link

API = "https://get.teaspoon.tech/api"
AID = "Acc0123456789abcdefABCDEF"
MAKER = "maker-" + "M" * 24
LID = "TPL-0123456789ABCDEFGHJK"
DEVICE = "tpdev2-" + "ab" * 16
OTHER_DEVICE = "tpdev2-" + "cd" * 16
SECRET = base64.urlsafe_b64encode(bytes(range(32))).decode().rstrip("=")
CONTACT = "licensing@example.com"


def _payload(tier="personal", lid=LID, device=DEVICE, **more):
    p = {"v": 2, "license_id": lid, "tier": tier, "device": device, "issued_at": 100, "engine_major": 1,
         "kid": "TEST-online-2026-12"}
    if tier == "personal":
        p["expires_at"] = 100 + 365 * 86400
    p.update(more)
    return p


def _doc(tier="personal", **kw):
    return {"payload": _payload(tier, **kw), "signature": "U1NIU0lHAAAAAQ=="}


class Server:
    """POST <API>/license as the box reaches it: each request logged, the answers in turn
    (the last one again once they run out)."""

    def __init__(self, *answers):
        self.answers, self.calls = list(answers) or [(200, _doc())], []

    def __call__(self, url, body):
        self.calls.append((url, body))
        status, answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        return status, json.dumps(answer).encode()


class Engine:
    """The engine's --device-id and --license-status, as license_key.py runs them."""

    def __init__(self, device=DEVICE, valid=True, engine_device=None, reads=None):
        # device: what --device-id prints (`reads`: one per call, in turn); engine_device: the
        # id the engine's own check sees (the device's by default); valid=False: this build
        # trusts no key (before the key ceremony). A key signed under kid FUTURE-* is one this
        # engine does not trust yet.
        self.device, self.valid, self.calls = device, valid, []
        self.engine_device, self.reads = engine_device or device, list(reads or [])

    HELP = ("Usage: voxtral -d <model_dir> [options]\n  --license-status    Print the license and whether it is "
            "valid here; exit 0/1\n  --license-file PATH\n  --device-id         Print this device's id\n")

    def __call__(self, box, argv):
        self.calls.append(argv)
        if argv[1:] == ["--help"]:
            return 0, self.HELP, ""
        if argv[1:] == ["--device-id"]:
            dev = self.reads.pop(0) if self.reads else self.device
            return (0, dev + "\n", "(from: gpu-uuid,dt-serial)\n") if dev else (1, "", "No device identity\n")
        if argv[1] == "--license-status":
            path = argv[3] if len(argv) > 3 else box.license_path
            try:
                doc = json.loads(open(path).read())
                p = doc["payload"]
            except Exception:
                return 1, "License file:   x\nResult:         INVALID: malformed license -- not JSON\n", ""
            ok = self.valid and p.get("device") == self.engine_device and not str(p.get("kid")).startswith("FUTURE")
            out = (f"License file:   {path} (--license-file)\nEnforcement:    warn (build default; VOX_LICENSE_MODE unset)\n"
                   f"This device:    {self.engine_device} (from: gpu-uuid,dt-serial)\nLicense id:     {p.get('license_id')}\n"
                   f"Tier:           {p.get('tier')}\nExpires:        never\n"
                   f"Result:         {'VALID' if ok else 'INVALID: wrong device -- issued for a different device'}\n")
            return (0 if ok else 1), out, ""
        return 2, "", "unknown option\n"


def _box(tmp_path, server=None, engine=None, receipt=None, key=None, secret=None, engine_env=""):
    """A pretend box: /etc/teaport, the state directory with its receipt, the engine."""
    etc, state = tmp_path / "etc", tmp_path / "state"
    etc.mkdir(parents=True, exist_ok=True)
    state.mkdir(exist_ok=True)
    (tmp_path / "voxtral").write_text("#!/bin/sh\n")
    (etc / "engine.env").write_text(engine_env)
    if receipt is not None:
        (state / "eula-accepted.json").write_text(json.dumps(receipt))
    if key is not None:
        (etc / "license.json").write_text(json.dumps(key))
    if secret is not None:
        (etc / "license-link.secret").write_text(secret + "\n")
        (etc / "license-link.secret").chmod(0o600)
    box = lk.Box(license_path=str(etc / "license.json"), secret_path=str(etc / "license-link.secret"),
                 state=str(state), engine=str(tmp_path / "voxtral"), engine_env=str(etc / "engine.env"),
                 run_user="nobody", net=server or Server(), tool=engine or Engine(),
                 root=False, log=lambda line: None)
    return box


PERSONAL = {"version": "1.0", "method": "tty", "acceptance_id": AID, "use": "personal", "recorded_with": API}
FACTORY = {"version": "1.0", "method": "factory", "acceptance_id": MAKER}
SETUP = {"version": "2.0", "method": "setup", "acceptance_id": AID, "recorded_with": API}


def _license(box):
    return json.loads(open(box.license_path).read())


def _mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


# ------------------------------------------------------------------ what reaches license.json

def test_only_payload_and_signature_reach_license_json(tmp_path):
    answer = {**_doc("appliance"), "link_secret": SECRET, "extra": "x", "error": None}
    box = _box(tmp_path, Server((200, answer)), receipt=FACTORY)
    r = lk.fetch(box)
    assert r["state"] == lk.ISSUED, r
    doc = _license(box)
    assert set(doc) == {"payload", "signature"}, doc
    assert doc == _doc("appliance")
    assert SECRET not in open(box.license_path).read()
    assert _mode(box.license_path) == 0o640
    # and the secret is in its own file, nowhere in the reply or the status
    assert open(box.secret_path).read() == SECRET + "\n"
    assert SECRET not in json.dumps(r) and SECRET not in open(box.status_path).read()
    assert SECRET not in open(box.public_path).read() and MAKER not in open(box.public_path).read()
    assert _mode(box.status_path) == 0o600 and _mode(box.public_path) == 0o644


def test_a_personal_first_key_from_the_installers_acceptance(tmp_path):
    server = Server((200, {**_doc(), "something": "else"}))
    box = _box(tmp_path, server, receipt=PERSONAL)
    r = lk.fetch(box)
    assert r["state"] == lk.ISSUED and r["license_id"] == LID and r["tier"] == "personal", r
    # ids only: the acceptance id and the device id, to the pinned server
    assert server.calls == [(f"{API}/license", {"acceptance_id": AID, "device": DEVICE})]
    assert _license(box) == _doc()
    assert not os.path.exists(box.secret_path)   # a personal key has no link secret


def test_an_answer_that_is_not_this_boxs_key_writes_nothing(tmp_path):
    for bad in (_doc(device=OTHER_DEVICE), _doc("commercial"), {"payload": "x", "signature": "y"},
                {**_doc(), "signature": "not base64!"}, {"payload": _payload(lid="bad id")}):
        box = _box(tmp_path / str(len(os.listdir(tmp_path))), Server((200, bad)), receipt=PERSONAL)
        r = lk.fetch(box)
        assert r["state"] == lk.FAILED and not os.path.exists(box.license_path), (bad, r)


# ------------------------------------------------------------------ the link secret

def test_the_secret_file_has_its_mode_when_it_is_created(tmp_path, monkeypatch):
    box = _box(tmp_path, Server((200, {**_doc("appliance"), "link_secret": SECRET})), receipt=FACTORY)
    real_write, seen = os.write, []

    def write(fd, data):
        st = os.fstat(fd)
        seen.append((stat.S_IMODE(st.st_mode), bytes(data)))
        return real_write(fd, data)
    monkeypatch.setattr(os, "write", write)
    os.umask(0o022)
    assert lk.fetch(box)["state"] == lk.ISSUED
    monkeypatch.undo()
    secret_writes = [m for m, data in seen if SECRET.encode() in data]
    assert secret_writes == [0o600], seen   # 0600 before its first byte
    assert _mode(box.secret_path) == 0o600
    # and license.json was 0640 before its first byte too
    assert [m for m, data in seen if b'"payload"' in data] == [0o640]


def test_a_factory_first_issue_with_no_secret_is_fatal_and_writes_nothing(tmp_path):
    box = _box(tmp_path, Server((200, _doc("appliance"))), receipt=FACTORY)
    r = lk.fetch(box)
    assert r["state"] == lk.FATAL and r["why"] == "no_link_secret", r
    assert not os.path.exists(box.license_path) and not os.path.exists(box.secret_path)
    # main says it with FATAL_EXIT, which install.sh dies on
    box2 = _box(tmp_path / "again", Server((200, _doc("appliance"))), receipt=FACTORY)
    assert lk.main(["fetch"], box=box2) == lk.FATAL_EXIT


def test_a_secret_that_is_not_one_is_fatal_too(tmp_path):
    box = _box(tmp_path, Server((200, {**_doc("appliance"), "link_secret": "short\nx"})), receipt=FACTORY)
    assert lk.fetch(box)["state"] == lk.FATAL
    assert not os.path.exists(box.license_path) and not os.path.exists(box.secret_path)


def test_the_same_record_asking_again_keeps_the_secret_it_wrote(tmp_path):
    server = Server((200, {**_doc("appliance"), "link_secret": SECRET}), (200, _doc("appliance")))
    box = _box(tmp_path, server, receipt=FACTORY)
    assert lk.fetch(box)["state"] == lk.ISSUED
    before = os.stat(box.secret_path)
    r = lk.fetch(box)   # a re-run of install.sh before the seal: no secret in the answer
    assert r["state"] == lk.RENEWED, r
    after = os.stat(box.secret_path)
    assert (before.st_ino, before.st_mtime_ns) == (after.st_ino, after.st_mtime_ns)
    assert server.calls[1][1] == {"maker_id": MAKER, "device": DEVICE}


def test_a_move_to_a_newer_record_writes_its_new_secret(tmp_path):
    other = base64.urlsafe_b64encode(bytes(range(1, 33))).decode().rstrip("=")
    box = _box(tmp_path, Server((200, {**_doc("appliance"), "link_secret": other})), receipt=FACTORY,
               key=_doc("appliance"), secret=SECRET)
    assert lk.fetch(box)["state"] == lk.ISSUED
    assert open(box.secret_path).read() == other + "\n"


def test_a_renewal_never_touches_the_secret(tmp_path):
    # After the seal: no receipt, the appliance key, its secret (the link helper's since).
    for receipt in (None, SETUP):
        server = Server((200, {**_doc("appliance"), "link_secret": "Z" * 43}))
        box = _box(tmp_path / str(bool(receipt)), server, receipt=receipt, key=_doc("appliance"), secret=SECRET)
        before = os.stat(box.secret_path)
        r = lk.fetch(box)
        assert r["state"] == lk.RENEWED, r
        assert server.calls == [(f"{API}/license", {"license_id": LID, "device": DEVICE})]
        assert open(box.secret_path).read() == SECRET + "\n"
        after = os.stat(box.secret_path)
        assert (before.st_ino, before.st_mtime_ns) == (after.st_ino, after.st_mtime_ns)
        assert set(_license(box)) == {"payload", "signature"}


# ------------------------------------------------------------------ renewals

def test_a_personal_key_renews_with_its_license_id(tmp_path):
    renewed = _doc(issued_at=200)
    renewed["payload"]["expires_at"] = 200 + 365 * 86400
    server = Server((200, renewed))
    box = _box(tmp_path, server, receipt=PERSONAL, key=_doc())
    r = lk.fetch(box)
    assert r["state"] == lk.RENEWED and r["expires_at"] == renewed["payload"]["expires_at"], r
    assert server.calls == [(f"{API}/license", {"license_id": LID, "device": DEVICE})]
    assert _license(box) == renewed and _mode(box.license_path) == 0o640


def test_eula_changed_keeps_the_key_and_says_to_accept_again(tmp_path):
    answer = {"error": "eula_changed", "message": "the license changed to version 2.0: read and accept it",
              "eula_version": "2.0", "eula_sha256": "ab" * 32}
    box = _box(tmp_path, Server((409, answer)), receipt=PERSONAL, key=_doc())
    before = open(box.license_path).read()
    r = lk.fetch(box)
    assert r["state"] == lk.EULA_CHANGED and r["eula_version"] == "2.0", r
    assert "accept" in r["message"] and "install.sh" in r["message"]
    assert open(box.license_path).read() == before
    st = json.loads(open(box.public_path).read())
    assert st["state"] == "eula_changed" and st["eula_version"] == "2.0"
    assert lk.main(["fetch"], box=box) == 0


def test_after_the_license_is_accepted_again_the_new_acceptance_renews_the_key(tmp_path):
    # The key's acceptance is of the old license (409 on the license id); the receipt's, made
    # since by install.sh, is of the current one and renews the same key.
    stale = {"error": "eula_changed", "message": "the license changed to version 2.0", "eula_version": "2.0"}
    renewed = _doc(issued_at=300)
    server = Server((409, stale), (200, renewed))
    box = _box(tmp_path, server, receipt={**PERSONAL, "acceptance_id": "New0123456789abcdefABCD"}, key=_doc())
    r = lk.fetch(box)
    assert r["state"] == lk.RENEWED and _license(box) == renewed, r
    assert [b for _, b in server.calls] == [{"license_id": LID, "device": DEVICE},
                                            {"acceptance_id": "New0123456789abcdefABCD", "device": DEVICE}]
    # and when that acceptance is of the old license too, the key stays, and the state says so
    server = Server((409, stale))
    box = _box(tmp_path / "old", server, receipt=PERSONAL, key=_doc())
    before = open(box.license_path).read()
    assert lk.fetch(box)["state"] == lk.EULA_CHANGED and open(box.license_path).read() == before
    assert len(server.calls) == 2


def test_an_unknown_or_released_key_asks_for_a_new_one_from_the_receipt(tmp_path):
    for status, code in ((404, "unknown_license"), (403, "released")):
        new = _doc(lid="TPL-ZZZZZZZZZZZZZZZZZZZZ")
        server = Server((status, {"error": code, "message": "run the installer again"}), (200, new))
        box = _box(tmp_path / code, server, receipt=PERSONAL, key=_doc())
        r = lk.fetch(box)
        assert r["state"] == lk.ISSUED and _license(box) == new, r
        assert server.calls[1][1] == {"acceptance_id": AID, "device": DEVICE}


def test_a_key_for_another_device_is_replaced_by_one_for_this_one(tmp_path):
    server = Server((200, _doc()))
    box = _box(tmp_path, server, receipt=PERSONAL, key=_doc(device=OTHER_DEVICE))
    assert lk.fetch(box)["state"] == lk.ISSUED
    assert server.calls == [(f"{API}/license", {"acceptance_id": AID, "device": DEVICE})]


def test_a_commercial_key_is_kept_and_nothing_is_sent(tmp_path):
    server = Server()
    box = _box(tmp_path, server, receipt=PERSONAL, key=_doc("commercial"))
    before = open(box.license_path).read()
    r = lk.fetch(box)
    assert r["state"] == lk.KEPT and server.calls == [] and open(box.license_path).read() == before


def test_a_factory_record_the_server_no_longer_takes_renews_the_key_the_box_holds(tmp_path):
    server = Server((409, {"error": "maker_expired", "message": "accept"}), (200, _doc("appliance")))
    box = _box(tmp_path, server, receipt=FACTORY, key=_doc("appliance"), secret=SECRET)
    r = lk.fetch(box)
    assert r["state"] == lk.RENEWED, r
    assert server.calls[1][1] == {"license_id": LID, "device": DEVICE}
    assert open(box.secret_path).read() == SECRET + "\n"


# ------------------------------------------------------------------ refusals go on

REFUSALS = [
    (503, {"error": "license_unavailable", "message": "the license server cannot issue license keys now: try again later"}, lk.UNAVAILABLE),
    (403, {"error": "device_cap", "message": f"this email address holds personal license keys on 3 other devices: contact {CONTACT}", "contact": CONTACT}, lk.REFUSED),
    (403, {"error": "revoked", "message": f"this acceptance was revoked: contact {CONTACT}"}, lk.REFUSED),
    (403, {"error": "released", "message": "this license key's device was released"}, lk.REFUSED),
    (403, {"error": "licensed_use", "message": f"a licensed acceptance's license key comes with its Teaspoon AI license: contact {CONTACT}", "contact": CONTACT}, lk.REFUSED),
    (403, {"error": "maker_serial", "message": f"another box's record: contact {CONTACT}"}, lk.REFUSED),
    (409, {"error": "conflict", "message": "try again"}, lk.UNREACHABLE),
    (500, {}, lk.UNREACHABLE),
    (0, {}, lk.UNREACHABLE),
]


@pytest.mark.parametrize("status,answer,state", REFUSALS)
def test_503_and_the_403s_write_nothing_and_go_on(tmp_path, status, answer, state):
    receipt = FACTORY if answer.get("error") == "maker_serial" else PERSONAL
    box = _box(tmp_path, Server((status, answer)), receipt=receipt)
    r = lk.fetch(box)
    assert r["state"] == state, r
    assert not os.path.exists(box.license_path) and not os.path.exists(box.secret_path)
    if status == 403:
        assert r["why"] == answer["error"], r
        if CONTACT in answer["message"]:
            assert r.get("contact") == CONTACT, r
        assert answer["message"] in r["message"]
    assert lk.main(["fetch"], box=_box(tmp_path / "m", Server((status, answer)), receipt=receipt)) == 0


def test_a_refused_renewal_keeps_the_key(tmp_path):
    box = _box(tmp_path, Server((403, {"error": "revoked", "message": f"revoked: contact {CONTACT}"})),
               receipt=PERSONAL, key=_doc())
    before = open(box.license_path).read()
    r = lk.fetch(box)
    assert r["state"] == lk.REFUSED and r["contact"] == CONTACT and open(box.license_path).read() == before


def test_no_device_id_and_no_acceptance_ask_nothing(tmp_path):
    server = Server()
    box = _box(tmp_path, server, Engine(device=None), receipt=PERSONAL)
    assert lk.fetch(box)["state"] == lk.FAILED and server.calls == []
    # the owner's acceptance from setup is never a personal key's: an appliance's comes from the factory
    for receipt in (None, SETUP):
        box = _box(tmp_path / str(bool(receipt)), server, receipt=receipt)
        assert lk.fetch(box)["state"] == lk.NONE and server.calls == []


def test_the_device_id_is_the_engines_with_engine_env(tmp_path):
    engine = Engine()
    box = _box(tmp_path, engine=engine, receipt=PERSONAL, engine_env="CUDA_VISIBLE_DEVICES=0\n")
    lk.fetch(box)
    assert engine.calls[:2] == [[box.engine, "--help"], [box.engine, "--device-id"]]
    assert lk.env_file(box.engine_env) == {"CUDA_VISIBLE_DEVICES": "0"}


# ------------------------------------------------------------------ --license-file

def test_license_file_installs_a_valid_one(tmp_path):
    box = _box(tmp_path)
    f = tmp_path / "TS-2026-0042.json"
    f.write_text(json.dumps(_doc("commercial", lid="TS-2026-0042")))
    r = lk.install(box, str(f))
    assert r["state"] == lk.INSTALLED and r["license_id"] == "TS-2026-0042", r
    assert open(box.license_path).read() == f.read_text() and _mode(box.license_path) == 0o640
    assert not [n for n in os.listdir(os.path.dirname(box.license_path)) if n.startswith(".")]


@pytest.mark.parametrize("content", [
    "not json", json.dumps([1]), json.dumps({"payload": _payload("commercial")}),
    json.dumps({**_doc("commercial"), "link_secret": SECRET}), json.dumps(_doc("commercial", device=OTHER_DEVICE)),
    "x" * (65 * 1024)])
def test_license_file_refuses_an_invalid_one_and_changes_nothing(tmp_path, content):
    box = _box(tmp_path, key=_doc())
    before = open(box.license_path).read()
    f = tmp_path / "bad.json"
    f.write_text(content)
    with pytest.raises(lk.Refused):
        lk.install(box, str(f))
    assert open(box.license_path).read() == before
    assert not [n for n in os.listdir(os.path.dirname(box.license_path)) if n.startswith(".")]
    assert lk.main(["install", "--file", str(f)], box=box) == 2


def test_an_engine_before_license_keys_is_never_handed_their_flags(tmp_path):
    # Its --help lists neither flag: nothing but --help is run, and nothing is asked.
    seen, server = [], Server()

    def old_engine(box, argv):
        seen.append(argv)
        return 0, "Usage: voxtral -d <model_dir> [options]\n  --serve PORT\n", ""
    box = _box(tmp_path, server, engine=old_engine, receipt=PERSONAL)
    r = lk.fetch(box)
    assert r["state"] == lk.NONE and r["why"] == "no_license_keys", r
    assert seen == [[box.engine, "--help"]] and server.calls == []


def test_license_file_needs_an_engine_that_checks_keys(tmp_path):
    seen = []

    def old_engine(box, argv):
        seen.append(argv)
        return 0, "Usage: voxtral -d <model_dir> [options]\n", ""
    box = _box(tmp_path, engine=old_engine)
    f = tmp_path / "k.json"
    f.write_text(json.dumps(_doc("commercial")))
    with pytest.raises(lk.Refused, match="cannot check"):
        lk.install(box, str(f))
    assert not os.path.exists(box.license_path)
    assert all(a[1:] == ["--help"] for a in seen), seen


# ------------------------------------------------------------------ VOX_LICENSE_MODE

def test_only_off_warn_and_on_are_modes():
    for ok in (None, "", "off", "warn", "on"):
        assert lk.mode_problem(ok) is None, ok
    for bad in ("ON", "On", "true", "1", "enforce", "on ", " warn", "of"):
        assert "fails closed" in lk.mode_problem(bad), bad


def test_a_bad_mode_in_engine_env_is_said(tmp_path):
    box = _box(tmp_path, receipt=PERSONAL, engine_env="VOX_LICENSE_MODE=enforce\n")
    assert "fails closed" in lk.fetch(box)["mode_problem"]
    # read as systemd reads it: the last assignment, one pair of quotes dropped
    box = _box(tmp_path / "q", receipt=PERSONAL, engine_env='VOX_LICENSE_MODE=bad\nVOX_LICENSE_MODE="on"\n')
    assert "mode_problem" not in lk.fetch(box)


# ------------------------------------------------------------------ the one server, the one list

def test_the_server_is_the_helpers_own():
    assert lk.API == license_accept.API == license_link.API == API
    assert lk.LICENSE_PATH in license_link.PROTECTED and lk.SECRET_PATH in license_link.PROTECTED
    assert lk.LICENSE_PATH == license_link.LICENSE_PATH and lk.SECRET_PATH == license_link.SECRET_PATH
    assert lk.RECEIPT_NAME == os.path.basename(license_accept.RECORD_PATH)


def test_the_secret_file_is_one_the_link_helper_reads(tmp_path):
    box = _box(tmp_path, Server((200, {**_doc("appliance"), "link_secret": SECRET})), receipt=FACTORY)
    lk.fetch(box)
    lbox = license_link.Box(secret=box.secret_path, secret_owner=os.getuid())
    assert license_link.link_secret(lbox) == SECRET


def test_main_refuses_unknown_arguments_and_non_root():
    assert lk.main(["fetch", "--nope", "x"], box=lk.Box(run_user="root", root=False)) == 2
    assert lk.main(["remove"], box=lk.Box(run_user="root", root=False)) == 2
    if os.geteuid() != 0:
        assert lk.main(["fetch"]) == 2



# ------------------------------------------------------------------ the engine checks every new key

def test_a_key_the_engine_refuses_never_replaces_one_it_accepts(tmp_path):
    # A renewal signed under a key this engine does not trust yet (a rotation ahead of the
    # release that trusts it): the valid key stays, loudly, and the status says so.
    ahead = _doc(issued_at=200, kid="FUTURE-online-2027-12")
    logs = []
    box = _box(tmp_path, Server((200, ahead)), receipt=PERSONAL, key=_doc())
    box.log = logs.append
    before = open(box.license_path).read()
    r = lk.fetch(box)
    assert r["state"] == lk.KEPT_VALID and r["license_id"] == LID, r
    assert open(box.license_path).read() == before
    assert any("kept the key this box holds" in ln for ln in logs), logs
    assert json.loads(open(box.public_path).read())["state"] == "kept_valid"
    assert not [n for n in os.listdir(os.path.dirname(box.license_path)) if n.startswith(".")]
    # an appliance's re-sign the same way, its secret untouched
    box = _box(tmp_path / "a", Server((200, {**ahead, "payload": {**ahead["payload"], "tier": "appliance"}})),
               key=_doc("appliance"), secret=SECRET)
    assert lk.fetch(box)["state"] == lk.KEPT_VALID
    assert _license(box) == _doc("appliance") and open(box.secret_path).read() == SECRET + "\n"


def test_with_no_valid_key_held_the_new_one_goes_in_unverified(tmp_path):
    # Before the key ceremony this build trusts no key: every key is unverifiable, and one is
    # still better than none (harmless under warn).
    box = _box(tmp_path, Server((200, _doc())), Engine(valid=False), receipt=PERSONAL)
    assert lk.fetch(box)["state"] == lk.ISSUED and _license(box) == _doc()
    # a held key the engine refuses (expired, say) is renewed by one it cannot verify either
    renewed = _doc(issued_at=300)
    box = _box(tmp_path / "r", Server((200, renewed)), Engine(valid=False), receipt=PERSONAL, key=_doc())
    assert lk.fetch(box)["state"] == lk.RENEWED and _license(box) == renewed
    # and a factory first issue, its secret with it
    box = _box(tmp_path / "f", Server((200, {**_doc("appliance"), "link_secret": SECRET})), Engine(valid=False),
               receipt=FACTORY)
    assert lk.fetch(box)["state"] == lk.ISSUED and _license(box) == _doc("appliance")


def test_a_device_id_misread_under_a_valid_key_asks_nothing(tmp_path):
    # --device-id reads another id this time (the GPU not ready), the engine accepts the held
    # key: nothing is asked, so no personal device slot is taken.
    server = Server((200, _doc(device=OTHER_DEVICE)))
    box = _box(tmp_path, server, Engine(device=OTHER_DEVICE, engine_device=DEVICE), receipt=PERSONAL, key=_doc())
    before = open(box.license_path).read()
    r = lk.fetch(box)
    assert r["state"] == lk.KEPT and r["why"] == "device_id_misread", r
    assert server.calls == [] and open(box.license_path).read() == before


def test_a_new_device_is_asked_for_only_when_its_id_reads_the_same_twice(tmp_path):
    server = Server((200, _doc(device=OTHER_DEVICE)))
    third = "tpdev2-" + "ef" * 16
    box = _box(tmp_path, server, Engine(engine_device=OTHER_DEVICE, reads=[OTHER_DEVICE, third]),
               receipt=PERSONAL, key=_doc())
    assert lk.fetch(box)["state"] == lk.FAILED and server.calls == []
    box = _box(tmp_path / "2", server, Engine(device=OTHER_DEVICE), receipt=PERSONAL, key=_doc())
    assert lk.fetch(box)["state"] == lk.ISSUED and server.calls == [(f"{API}/license", {"acceptance_id": AID, "device": OTHER_DEVICE})]


def test_a_symlinked_license_json_is_never_replaced(tmp_path):
    server = Server((200, _doc(lid="TPL-NEWNEWNEWNEWNEWNEWNE")))
    box = _box(tmp_path, server, receipt=PERSONAL)
    real = tmp_path / "commercial.json"
    real.write_text(json.dumps(_doc("commercial", lid="TS-2026-0042")))
    os.symlink(real, box.license_path)
    r = lk.fetch(box)
    assert r["state"] == lk.KEPT and r["why"] == "symlink", r
    assert os.path.islink(box.license_path) and server.calls == []
    assert json.loads(real.read_text())["payload"]["tier"] == "commercial"


# ------------------------------------------------------------------ a factory box's record, day after day

DAY1 = (200, {**_doc("appliance"), "link_secret": SECRET})


@pytest.mark.parametrize("day2", [(502, {}), (503, {"error": "license_unavailable"}),
                                  (409, {"error": "conflict"}), (0, {})])
def test_a_factory_box_survives_a_failed_day_then_a_reask(tmp_path, day2):
    # day 1 issues with the secret; day 2 the server fails (the maker ask and the fallback
    # renewal both); day 3 the same record answers without a secret, as it always does.
    server = Server(DAY1, day2, day2, (200, _doc("appliance")))
    box = _box(tmp_path, server, receipt=FACTORY)
    assert lk.fetch(box)["state"] == lk.ISSUED
    assert lk.fetch(box)["state"] in (lk.UNREACHABLE, lk.UNAVAILABLE)
    r = lk.fetch(box)
    assert r["state"] == lk.RENEWED, r
    assert open(box.secret_path).read() == SECRET + "\n"


def test_a_factory_box_survives_the_fallback_renewal(tmp_path):
    # day 2 the record is refused (past its time) and the held key renews by its id; day 3 the
    # record answers again, without a secret.
    server = Server(DAY1, (409, {"error": "maker_expired", "message": "x"}), (200, _doc("appliance")),
                    (200, _doc("appliance")))
    box = _box(tmp_path, server, receipt=FACTORY)
    lk.fetch(box)
    assert lk.fetch(box)["state"] == lk.RENEWED
    assert lk.fetch(box)["state"] == lk.RENEWED


def test_a_crash_before_the_status_is_recoverable(tmp_path, monkeypatch):
    # Both files written, the run killed before its final status: the binding was recorded
    # before the secret, so the re-ask is told from a failed provisioning.
    server = Server(DAY1, (200, _doc("appliance")))
    box = _box(tmp_path, server, receipt=FACTORY)
    monkeypatch.setattr(lk, "write_status", lambda *a, **k: None)
    assert lk.fetch(box)["state"] == lk.ISSUED
    monkeypatch.undo()
    assert os.path.exists(box.license_path) and os.path.exists(box.secret_path)
    assert lk.fetch(box)["state"] == lk.RENEWED
    # killed after the binding but before the secret went in: that is a failed provisioning
    server = Server(DAY1, (200, _doc("appliance")))
    box = _box(tmp_path / "2", server, receipt=FACTORY)

    def killed(*a):
        raise KeyboardInterrupt
    monkeypatch.setattr(lk, "write_secret", killed)
    with pytest.raises(KeyboardInterrupt):
        lk.fetch(box)
    monkeypatch.undo()
    assert lk.fetch(box)["state"] == lk.FATAL and not os.path.exists(box.license_path)


def test_a_secret_from_another_life_does_not_pass_for_this_records(tmp_path):
    # A box provisioned again whose new record someone else asked with first: the old secret
    # and a key of the same license_id are on it, but no binding to this record.
    box = _box(tmp_path, Server((200, _doc("appliance"))), receipt=FACTORY, key=_doc("appliance"), secret=SECRET)
    assert lk.fetch(box)["state"] == lk.FATAL


def test_the_timer_racing_install_sh(tmp_path):
    # Two runs at once on one box: the lock orders them, and the second reads the first's
    # binding (recorded inside the lock).
    import threading
    server = Server(DAY1, (200, _doc("appliance")))
    a, b = _box(tmp_path, server, receipt=FACTORY), None
    b = lk.Box(license_path=a.license_path, secret_path=a.secret_path, state=a.state, engine=a.engine,
               engine_env=a.engine_env, run_user="nobody", net=server, tool=Engine(), root=False, log=lambda line: None)
    out = []
    ts = [threading.Thread(target=lambda bx=bx: out.append(lk.fetch(bx)["state"])) for bx in (a, b)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert sorted(out) == sorted([lk.ISSUED, lk.RENEWED]), out


# ------------------------------------------------------------------ the root side of the engine's run

def test_engine_env_never_reaches_a_root_process_nor_an_argv(tmp_path, monkeypatch):
    # Python's own switch to the engine's user: engine.env's values go only into the child's
    # execve environment, never into an argv, and no setpriv or env runs as root.
    env_path = tmp_path / "engine.env"
    env_path.write_text("PATH=/tmp/evil\nGLIBC_TUNABLES=glibc.malloc.check=3\nCUDA_VISIBLE_DEVICES=0\n")
    seen = {}

    class P:
        returncode, stdout, stderr = 0, "", ""

    def run(cmd, **kw):
        seen["cmd"], seen["kw"] = cmd, kw
        return P()
    monkeypatch.setattr(lk.subprocess, "run", run)
    import grp
    import pwd
    user = "nobody" if pwd.getpwuid(os.getuid()).pw_name != "nobody" else "daemon"
    pw = pwd.getpwnam(user)
    box = lk.Box(engine_env=str(env_path), run_user=user, root=True, state=str(tmp_path))
    lk.run_tool(box, ["/opt/teaport/bin/voxtral", "--help"])
    assert seen["cmd"] == ["/opt/teaport/bin/voxtral", "--help"], seen["cmd"]
    kw = seen["kw"]
    assert kw["env"] == {"PATH": "/tmp/evil", "LC_ALL": "C", "GLIBC_TUNABLES": "glibc.malloc.check=3",
                         "CUDA_VISIBLE_DEVICES": "0"}, kw["env"]
    # the user's groups, as setpriv --init-groups (initgroups) gave them
    want = sorted(os.getgrouplist(user, pw.pw_gid))
    assert kw["user"] == pw.pw_uid and kw["group"] == pw.pw_gid and sorted(kw["extra_groups"]) == want
    assert set(want) >= {g.gr_gid for g in grp.getgrall() if user in g.gr_mem}


def test_no_engine_env_value_is_in_a_childs_argv(tmp_path):
    # For real: the child sees engine.env in its environment and in nothing else.
    import sys as _sys
    env_path = tmp_path / "engine.env"
    env_path.write_text("CUDA_VISIBLE_DEVICES=sekrit-value-42\n")
    out = tmp_path / "seen.json"
    probe = ("import json,os,sys; json.dump({'argv': open('/proc/self/cmdline','rb').read().decode(errors='replace'),"
             " 'env': os.environ.get('CUDA_VISIBLE_DEVICES')}, open(sys.argv[1], 'w'))")
    box = lk.Box(engine_env=str(env_path), run_user="root", root=False, state=str(tmp_path))
    rc, _, err = lk.run_tool(box, [_sys.executable, "-c", probe, str(out)])
    assert rc == 0, err
    seen = json.loads(out.read_text())
    assert seen["env"] == "sekrit-value-42" and "sekrit" not in seen["argv"], seen


def test_a_secret_minted_but_not_written_is_fatal(tmp_path, monkeypatch):
    # The server minted the secret (it keeps only the hash): a binding or a secret that cannot
    # be written is a failed provisioning, said as one.
    for what in ("_bind", "write_secret"):
        box = _box(tmp_path / what, Server(DAY1), receipt=FACTORY)

        def full(*a, **k):
            raise OSError(28, "No space left on device")
        monkeypatch.setattr(lk, what, full)
        r = lk.fetch(box)
        monkeypatch.undo()
        assert r["state"] == lk.FATAL and r["why"] == "secret_not_written", r
        assert "provision the box again" in r["message"] and not os.path.exists(box.license_path)
        box2 = _box(tmp_path / (what + "2"), Server(DAY1), receipt=FACTORY)
        monkeypatch.setattr(lk, what, full)
        assert lk.main(["fetch"], box=box2) == lk.FATAL_EXIT
        monkeypatch.undo()


# ------------------------------------------------------------------ check, before a run changes anything

def test_check_on_a_fresh_box_needs_no_etc_teaport(tmp_path):
    # install.sh checks a --license-file right after the engine download, before anything has
    # made /etc/teaport: the check stages in the state directory, and makes nothing there.
    import shutil
    box = _box(tmp_path)
    shutil.rmtree(os.path.dirname(box.license_path))
    f = tmp_path / "TS.json"
    f.write_text(json.dumps(_doc("commercial", lid="TS-2026-0042")))
    assert lk.main(["check", "--file", str(f)], box=box) == 0
    assert not os.path.exists(os.path.dirname(box.license_path))
    assert not [n for n in os.listdir(box.state) if n.startswith(".license-check")]


@pytest.mark.parametrize("where", ["chmod", "_staged"])
def test_a_failing_check_leaves_no_directory(tmp_path, monkeypatch, where):
    # A failure anywhere after mkdtemp (ENOSPC, I/O) leaves no .license-check.* behind, and
    # is said as the error it is (exit 1).
    box = _box(tmp_path)
    f = tmp_path / "k.json"
    f.write_text(json.dumps(_doc("commercial")))
    if where == "chmod":
        real = os.chmod

        def chmod(path, mode, *a, **k):
            if os.path.basename(str(path)).startswith(lk.SCRATCH_PREFIX):
                raise OSError(28, "No space left on device")
            return real(path, mode, *a, **k)
        monkeypatch.setattr(lk.os, "chmod", chmod)
    else:
        def staged(*a, **k):
            raise OSError(5, "Input/output error")
        monkeypatch.setattr(lk, "_staged", staged)
    rc = lk.main(["check", "--file", str(f)], box=box)
    monkeypatch.undo()
    assert rc == 1, rc
    assert not [n for n in os.listdir(box.state) if n.startswith(lk.SCRATCH_PREFIX)]


def test_a_refusal_keeps_exit_2_when_the_clean_up_fails(tmp_path, monkeypatch):
    # The staged copy cannot be removed (EIO): the refusal is still exit 2; the directory it
    # could not empty is swept by the next check.
    box = _box(tmp_path)
    f = tmp_path / "k.json"
    f.write_text(json.dumps(_doc("commercial", device=OTHER_DEVICE)))
    real = os.unlink

    def unlink(path, *a, **k):
        if os.path.basename(str(path)) == lk.STAGED:
            raise OSError(5, "Input/output error")
        return real(path, *a, **k)
    monkeypatch.setattr(lk.os, "unlink", unlink)
    rc = lk.main(["check", "--file", str(f)], box=box)
    monkeypatch.undo()
    assert rc == 2
    assert lk.main(["check", "--file", str(f)], box=box) == 2
    assert [n for n in os.listdir(box.state) if n.startswith(lk.SCRATCH_PREFIX)] == []


def test_a_stale_check_directory_is_swept(tmp_path):
    box = _box(tmp_path)
    stale = os.path.join(box.state, lk.SCRATCH_PREFIX + "abc123")
    os.makedirs(stale)
    open(os.path.join(stale, lk.STAGED), "w").write("{}")
    f = tmp_path / "k.json"
    f.write_text(json.dumps(_doc("commercial")))
    assert lk.main(["check", "--file", str(f)], box=box) == 0
    assert not [n for n in os.listdir(box.state) if n.startswith(lk.SCRATCH_PREFIX)]


def test_check_writes_nothing(tmp_path):
    box = _box(tmp_path)
    f = tmp_path / "k.json"
    f.write_text(json.dumps(_doc("commercial", lid="TS-2026-0042")))
    assert lk.main(["check", "--file", str(f)], box=box) == 0
    assert not os.path.exists(box.license_path)
    assert not [n for n in os.listdir(os.path.dirname(box.license_path)) if n.startswith(".")]
    f.write_text(json.dumps(_doc("commercial", device=OTHER_DEVICE)))
    assert lk.main(["check", "--file", str(f)], box=box) == 2

    def old_engine(box, argv):
        return 0, "Usage: voxtral\n", ""
    assert lk.main(["check", "--file", str(f)], box=_box(tmp_path / "o", engine=old_engine)) == lk.CANNOT_CHECK_EXIT

if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
