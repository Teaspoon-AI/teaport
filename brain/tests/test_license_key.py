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
#   - VOX_LICENSE_MODE: only off, warn or on are values the engine takes as written.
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

    def __init__(self, device=DEVICE, valid=True):
        self.device, self.valid, self.calls = device, valid, []

    HELP = ("Usage: voxtral -d <model_dir> [options]\n  --license-status    Print the license and whether it is "
            "valid here; exit 0/1\n  --license-file PATH\n  --device-id         Print this device's id\n")

    def __call__(self, box, argv):
        self.calls.append(argv)
        if argv[1:] == ["--help"]:
            return 0, self.HELP, ""
        if argv[1:] == ["--device-id"]:
            return (0, self.device + "\n", "(from: gpu-uuid,dt-serial)\n") if self.device else (1, "", "No device identity\n")
        if argv[1] == "--license-status":
            path = argv[3] if len(argv) > 3 else box.license_path
            try:
                doc = json.loads(open(path).read())
                p = doc["payload"]
            except Exception:
                return 1, "License file:   x\nResult:         INVALID: malformed license -- not JSON\n", ""
            ok = self.valid and p.get("device") == self.device
            out = (f"License file:   {path} (--license-file)\nEnforcement:    warn (build default; VOX_LICENSE_MODE unset)\n"
                   f"This device:    {self.device} (from: gpu-uuid,dt-serial)\nLicense id:     {p.get('license_id')}\n"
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
    links = []
    box = lk.Box(license_path=str(etc / "license.json"), secret_path=str(etc / "license-link.secret"),
                 state=str(state), engine=str(tmp_path / "voxtral"), engine_env=str(etc / "engine.env"),
                 run_user="nobody", net=server or Server(), tool=engine or Engine(),
                 link=lambda b: links.append(b) or "linked", root=False, log=lambda line: None)
    box.links = links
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
        assert box.links == []   # nothing new to link: no first issue


def test_a_first_issue_on_a_box_with_its_owners_acceptance_links_it(tmp_path):
    # The record holds the owner's acceptance (setup's) when the key arrives: linked at once.
    box = _box(tmp_path, Server((200, {**_doc("appliance"), "link_secret": SECRET})), receipt=FACTORY)
    lk.fetch(box)
    assert box.links == []   # a factory record is no owner's acceptance
    real = lk.owner_acceptance
    try:
        lk.owner_acceptance = lambda b: True
        box2 = _box(tmp_path / "2", Server((200, {**_doc("appliance"), "link_secret": SECRET})), receipt=FACTORY)
        r = lk.fetch(box2)
    finally:
        lk.owner_acceptance = real
    assert len(box2.links) == 1 and r["linked"] == "linked"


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
    st = json.loads(open(box.status_path).read())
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
        assert r["why"] == answer["error"] and r.get("contact") == CONTACT if CONTACT in answer["message"] else True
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


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
