#
# The engine's license files are out of every root helper's reach (teaport#474 F1, the
# design's section 6): on a factory box the run user, the agent included, keeps NOPASSWD sudo
# for the config page's, the Wi-Fi's, the owner's login's and the owner's license's helpers,
# and starts the update; none of them may write, rename or remove /etc/teaport/license.json,
# /etc/teaport/license-revocations.json (removing it un-revokes a key) or
# /etc/teaport/license-link.secret. What has to hold, for each helper:
#   - its PROTECTED is the one list (license_link.PROTECTED), and none of the paths it writes
#     is in it;
#   - each of its writes refuses a protected path, named or reached through a link, even if
#     its own allowlist came to name one.
#
# Run: python test_license_protected.py   (or via pytest test_suite.py)
#
import importlib.util
import json
import os
import pathlib
import stat
import time

import pytest

from teaport_brain import config_apply, license_accept, license_link, login_apply, wifi_apply

ROOT = pathlib.Path(__file__).resolve().parents[2]
FILES = ("/etc/teaport/license.json", "/etc/teaport/license-revocations.json", "/etc/teaport/license-link.secret")


def _update_apply():
    spec = importlib.util.spec_from_file_location(f"update_apply_{time.monotonic_ns()}",
                                                  ROOT / "packaging/deb/update_apply.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


HELPERS = {"config_apply": config_apply, "wifi_apply": wifi_apply, "login_apply": login_apply,
           "license_accept": license_accept, "license_link": license_link, "update_apply": _update_apply()}


def test_every_helper_carries_the_one_list():
    assert license_link.PROTECTED == FILES
    for name, mod in HELPERS.items():
        assert mod.PROTECTED == FILES, name


def test_no_path_a_helper_writes_is_a_license_file():
    written = [os.path.join(config_apply.ETC, f) for f in config_apply.FILES] + [
        wifi_apply.CREATED_PATH, wifi_apply.LOCK_PATH, login_apply.PENDING_PATH, login_apply.LOCK_PATH,
        license_accept.RECORD_PATH, license_accept.QUEUE_PATH, license_link.LINKED_PATH, license_link.GATE_PATH,
        HELPERS["update_apply"].STATUS, HELPERS["update_apply"].LOG]
    for path in written:
        assert path not in FILES, path


@pytest.fixture
def etc(tmp_path, monkeypatch):
    """/etc/teaport as a temporary directory, with the license files in it: PROTECTED, in
    every helper, names these (the checks are by path, so they are the paths here)."""
    d = tmp_path / "etc"
    d.mkdir()
    files = tuple(str(d / os.path.basename(f)) for f in FILES)
    for f in files:
        pathlib.Path(f).write_text("the engine's\n")
    for mod in HELPERS.values():
        monkeypatch.setattr(mod, "PROTECTED", files)
    return d, files


def _untouched(files):
    for f in files:
        assert pathlib.Path(f).read_text() == "the engine's\n", f


# ------------------------------------------------------------------ config_apply


@pytest.mark.parametrize("name", ["license.json", "license-revocations.json", "license-link.secret"])
def test_config_apply_never_writes_a_license_file_even_if_its_list_named_one(etc, monkeypatch, name):
    d, files = etc
    monkeypatch.setattr(config_apply, "ETC", str(d))
    with pytest.raises(SystemExit):
        config_apply.write(name, "A=1\n")                   # not one of FILES
    monkeypatch.setattr(config_apply, "FILES", config_apply.FILES + (name,))
    with pytest.raises(SystemExit, match="engine's license"):
        config_apply.write(name, "A=1\n")                   # and refused even if it were
    _untouched(files)
    assert sorted(os.listdir(d)) == sorted(os.path.basename(f) for f in files)


def test_config_apply_never_writes_through_an_env_file_that_links_to_one(etc, monkeypatch):
    d, files = etc
    monkeypatch.setattr(config_apply, "ETC", str(d))
    os.symlink(files[1], d / "brain.env")
    with pytest.raises(SystemExit, match="engine's license"):
        config_apply.write("brain.env", "A=1\n")
    _untouched(files)
    assert os.path.islink(d / "brain.env")


def test_config_apply_prunes_no_license_file(etc, monkeypatch):
    # Its backups' ring removes only names of its own shape, never a license file.
    d, files = etc
    for f in files:
        assert not config_apply.BACKUP_RE.search(os.path.basename(f))
    assert config_apply.protected(files[0]) and not config_apply.protected(str(d / "brain.env"))


# ------------------------------------------------------------------ wifi_apply


def test_wifi_apply_never_writes_its_records_or_lock_over_a_license_file(etc):
    _, files = etc
    for f in files:
        with pytest.raises(wifi_apply.Refused, match="engine's license"):
            wifi_apply.Created(f).add("uuid-1")
        with pytest.raises(wifi_apply.Refused, match="engine's license"):
            wifi_apply._lock(f)
    _untouched(files)


def test_wifi_apply_refuses_a_record_whose_temporary_file_is_one(etc, tmp_path):
    _, files = etc
    # Its record's temporary file is <path>.tmp: one that links to a license file is refused.
    os.symlink(files[2], str(tmp_path / "created.tmp"))
    with pytest.raises(wifi_apply.Refused):
        wifi_apply.Created(str(tmp_path / "created")).add("uuid-1")
    _untouched(files)


# ------------------------------------------------------------------ login_apply


def test_login_apply_never_removes_or_locks_a_license_file(etc):
    _, files = etc
    for f in files:
        with pytest.raises(login_apply.Refused, match="engine's license"):
            login_apply.Marker(f, owner=os.getuid()).remove()
        with pytest.raises(login_apply.Refused, match="engine's license"):
            login_apply._lock(f)
    _untouched(files)


def test_login_apply_refuses_a_marker_that_links_to_one(etc, tmp_path):
    _, files = etc
    os.symlink(files[1], tmp_path / "pending")
    with pytest.raises(login_apply.Refused):
        login_apply.Marker(str(tmp_path / "pending"), owner=os.getuid()).remove()
    _untouched(files)


# ------------------------------------------------------------------ the owner's license helpers


def test_license_accept_never_writes_or_removes_a_license_file(etc, tmp_path):
    _, files = etc
    for f in files:
        with pytest.raises(license_accept.Refused, match="engine's license"):
            license_accept.write_file(f, b"x", 0o600)
        with pytest.raises(license_accept.Refused):
            license_accept._remove(f)
    os.symlink(files[0], tmp_path / "eula-queued.json")
    with pytest.raises(license_accept.Refused):
        license_accept.write_file(str(tmp_path / "eula-queued.json"), b"{}", 0o600)
    _untouched(files)


def test_license_link_never_writes_or_removes_a_license_file(etc, tmp_path):
    _, files = etc
    for f in files:
        with pytest.raises(license_link.Refused, match="engine's license"):
            license_link.write_file(f, b"x", 0o600)
        with pytest.raises(license_link.Refused):
            license_link.Marker(f, owner=os.getuid()).remove()
    _untouched(files)


def _tree(root):
    """Every file under `root`: {path: (bytes, mode)}."""
    out = {}
    for d, _, names in os.walk(root):
        for n in names:
            p = os.path.join(d, n)
            out[p] = (pathlib.Path(p).read_bytes(), os.stat(p).st_mode)
    return out


def test_a_whole_setup_leaves_the_key_as_it_was_and_the_secret_only_to_the_servers_handover(tmp_path):
    # The accept helper and the link helper, end to end against pretend servers: they read
    # license.json and the secret, and write only the record, the link's record, the
    # marker's removal, and the secret the license server handed over with the link
    # (license_link.write_secret: the one write of a protected file, of the server's value).
    from test_license_accept import _accept, _box as accept_box
    from test_license_link import Rotating, _box as link_box
    abox, _ = accept_box(tmp_path / "a")
    server = Rotating()
    lbox, _ = link_box(tmp_path / "l", record=False, server=server)
    lbox.record, lbox.linked = abox.record, abox.linked
    lbox.gate = license_link.Marker(abox.gate.path, owner=os.getuid())
    etc = os.path.dirname(lbox.license_path)
    revocations = pathlib.Path(etc, "license-revocations.json")
    revocations.write_text('{"payload": {}, "signature": "x"}\n')
    secret = os.path.join(etc, "license-link.secret")
    before = {p: v for p, v in _tree(etc).items() if p != secret}
    _accept(abox)
    assert license_link.link(lbox, log=lambda line: None)["linked"] is True
    after = _tree(etc)
    assert {p: v for p, v in after.items() if p != secret} == before
    assert after[secret] == ((server.current + "\n").encode(), before_mode(after[secret]))
    assert sorted(os.listdir(abox.state_dir)) == [".eula-accept.lock", "EULA-v2.0.txt", "eula-accepted.json",
                                                  "license-link.json"]
    assert not os.path.exists(abox.gate.path)
    # A refusal, a stale answer: nothing there changes, the secret neither.
    held = _tree(etc)
    for answer in ((403, {"error": "bad_link_secret"}), (409, {"error": "eula_changed"})):
        if os.path.exists(lbox.linked):
            pathlib.Path(lbox.linked).unlink()
        lbox.net = lambda url, body, a=answer: (a[0], json.dumps(a[1]).encode())
        license_link.link(lbox, log=lambda line: None)
        assert _tree(etc) == held


def before_mode(entry):
    """The secret's mode, which must be 0600."""
    assert stat.S_IMODE(entry[1]) == 0o600
    return entry[1]


# ------------------------------------------------------------------ update_apply


def test_update_apply_never_writes_its_state_or_manifest_over_a_license_file(etc):
    _, files = etc
    ua = HELPERS["update_apply"]
    for f in files:
        with pytest.raises(RuntimeError, match="engine's license"):
            ua._write_shared(f, "{}", None)
        with pytest.raises(RuntimeError, match="engine's license"):
            ua.read_manifest("stable", f, fetch=lambda url: b'{"channel": "stable"}')
    _untouched(files)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
