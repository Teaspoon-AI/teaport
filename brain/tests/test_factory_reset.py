#
# The factory reset at the console (factory_reset.py, #511). What has to hold:
#   - it is offered only on a box with the seal's baseline, root's alone, in the format
#     this release knows, for the run user the brain runs as (never `teaport`, never root),
#     and only while a USB keyboard is attached (a USB audio device's buttons are not one);
#   - at the console, R and then the word RESET, exactly, start it; anything else leaves
#     the box as it was;
#   - a reset removes the owner's login, recordings and logs, the run user's teaport and
#     OpenClaw state (the baseline's copy takes its place), the settings files' owner edits
#     and backups, the owner's license records, the saved Wi-Fi networks, the front door's
#     CA and every authorized_keys; it keeps the engine's license files and the link
#     secret; it writes both pending markers again, root's alone; and it makes new tokens,
#     the same GATEWAY_TOKEN in brain.env, bridge.env and OpenClaw's talk provider, and
#     OpenClaw's gateway token in openclaw_token;
#   - a license handover that does not settle refuses the reset before anything goes;
#   - a reset cut short is finished at the next boot without asking again;
#   - the journal is emptied, and the one line logged says only that a reset happened;
#   - the package ships the helper and its unit (enabled, root's, no environment file),
#     and no sudoers line names it.
# All keys and tokens here are made up for the test.
#
# Run: python test_factory_reset.py   (or via pytest test_suite.py)
#
import io
import json
import os
import pathlib
import pwd
import re
import subprocess
import tarfile
import threading

import pytest

from teaport_brain import factory_reset as fr
from teaport_brain import login_apply

ROOT = pathlib.Path(__file__).resolve().parents[2]
RUN = "runner"
OLD_TALK, OLD_GW = "old-talk-token-0000", "old-gateway-token-0000"


class FakeOps(fr.Ops):
    """The system under `root`: the run user's home is root/home/runner, the account tools
    are a record, and as_user runs the command as this test's own user (no setpriv)."""

    def __init__(self, root, wifi=("u-1", "u-2"), owner=True, handover_clears=True):
        super().__init__(str(root))
        self.calls, self.logs = [], []
        self.users = {RUN: self._entry(RUN, str(root / "home" / RUN))}
        if owner:
            self.users[fr.USERNAME] = self._entry(fr.USERNAME, str(root / "home/teaport"))
        self.groups = set(self.users)
        self.wifi = list(wifi)
        self.handover_clears = handover_clears

    @staticmethod
    def _entry(name, home):
        return pwd.struct_passwd((name, "x", os.getuid(), os.getgid(), "", home, "/bin/bash"))

    def run_user(self):
        return RUN

    def account(self, name):
        return self.users.get(name)

    def has_group(self, name):
        return name in self.groups

    def tool(self, argv, stdin=None):
        self.calls.append(argv)
        if argv[:1] == ["userdel"]:
            self.users.pop(argv[-1], None)
        if argv[:1] == ["groupdel"]:
            self.groups.discard(argv[-1])
        if argv[:2] == ["nmcli", "connection"] and argv[2] == "delete":
            self.wifi.remove(argv[3])
        if argv == ["systemctl", "start", fr.HANDOVER_UNIT] and self.handover_clears:
            os.unlink(self.path(fr.HANDOVER))
        return 0

    def as_user(self, user, argv, stdin=None):
        self.calls.append(["as_user", *argv])
        return subprocess.run(argv, input=stdin, capture_output=True).returncode

    def wifi_profiles(self):
        return list(self.wifi)

    def log(self, text):
        self.logs.append(text)

    def chown(self, path, uid, gid):
        assert (uid, gid) == (0, 0) or uid == os.getuid()


def write(path, text, mode=0o644):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(mode)
    return path


def home_tar(files: dict) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o600
            t.addfile(info, io.BytesIO(data))
    return buf.getvalue()


SEALED_OPENCLAW = {"gateway": {"auth": {"token": OLD_GW}},
                   "talk": {"realtime": {"providers": {"teaport": {"url": "ws://x",
                                                                    "token": OLD_TALK}}}}}


def make_box(tmp_path, baseline=True, **kw):
    """A box an owner has used: their data everywhere, the seal's baseline beside it."""
    root = tmp_path / "root"
    home = root / "home" / RUN
    write(home / ".openclaw/openclaw.json", json.dumps(SEALED_OPENCLAW | {"owner": 1}))
    write(home / ".openclaw/workspace/MEMORY.md", "the owner's memory")
    write(home / ".config/teaport/llm_key", "owner-key-000")
    write(home / ".config/teaport/teaport-sip.conf", "sip secret")
    write(home / ".local/state/teaport/setup-done", "")
    write(home / "teaport-recordings/call.wav", "audio")
    write(home / "dumps/a.wav", "audio")
    write(home / "teaport-engine.log", "words")
    write(home / ".ssh/authorized_keys", "ssh-ed25519 AAAA owner")
    write(home / "keep.txt", "not ours")
    write(root / "home/teaport/notes", "owner's own")
    etc = root / "etc/teaport"
    write(etc / "brain.env", f"GATEWAY_TOKEN={OLD_TALK}\nOWNER_EDIT=1\n"
                             f"TEAPORT_AUDIO_DUMP={home}/dumps\n")
    write(etc / "brain.env.bak-20261201", "GATEWAY_TOKEN=x\n")
    write(etc / "bridge.env", f"BRIDGE_GATEWAY_TOKEN={OLD_TALK}\n")
    write(etc / "engine.env", "OWNER=1\n")
    write(etc / "wifi-setup.env", "SETUP_PASSWORD=printed\n", 0o640)
    for name in ("license.json", "license-revocations.json", "license-link.secret"):
        write(etc / name, "engine's", 0o600)
    state = root / "var/lib/teaport"
    for name in fr.LICENSE_OWNER_FILES:
        write(state / name, "owner's")
    write(state / "license-key.json", "box's")
    write(state / "engine.release", "release")
    for d in fr.CADDY_CA_DIRS:
        write(root / fr.CADDY_PKI.lstrip("/") / d / "root.key", "ca")
    write(root / "root/.ssh/authorized_keys", "ssh-ed25519 AAAA owner")
    write(root / "var/lib/sudo/lectured/teaport", "")
    if baseline:
        b = root / fr.BASELINE_DIR.lstrip("/")
        b.mkdir(parents=True)
        b.chmod(0o700)
        write(b / "baseline.json", json.dumps({"format": 1, "run_user": RUN}))
        (b / "home.tar").write_bytes(home_tar({
            ".openclaw/openclaw.json": json.dumps(SEALED_OPENCLAW),
            ".config/teaport/llm_key": "starter-key-000",
            ".config/teaport/openclaw_token": OLD_GW,
            ".local/state/teaport/starter_key_sha256": "abc"}))
        write(b / "etc/brain.env", f"GATEWAY_TOKEN={OLD_TALK}\nTEAPORT_SETUP_ON_FIRST_BOOT=1\n",
              0o640)
        write(b / "etc/engine.env", "ENGINE=factory\n")
        write(b / "etc/local-audio.env", "LOCAL_AUDIO_DEVICE=hw:0\n")
    return root, FakeOps(root, **kw)


def test_a_reset_erases_the_owner_and_restores_the_factory_state(tmp_path):
    root, ops = make_box(tmp_path)
    home = root / "home" / RUN
    fr.Reset(ops, say=lambda t: None).run()
    # the owner's login, and the account tools' part
    assert fr.USERNAME not in ops.users and fr.USERNAME not in ops.groups
    assert ["userdel", "--remove", "--force", fr.USERNAME] in ops.calls
    assert not (root / "home/teaport").exists()
    assert not (root / "var/lib/sudo/lectured/teaport").exists()
    # the run user's state: the baseline's, the owner's gone
    assert not (home / ".openclaw/workspace").exists()
    assert (home / ".config/teaport/llm_key").read_text() == "starter-key-000"
    assert not (home / ".config/teaport/teaport-sip.conf").exists()
    assert not (home / ".local/state/teaport/setup-done").exists()
    assert (home / ".local/state/teaport/starter_key_sha256").exists()
    for gone in ("teaport-recordings", "dumps", "teaport-engine.log", ".ssh/authorized_keys"):
        assert not (home / gone).exists(), gone
    assert (home / "keep.txt").exists()
    # settings: the baseline's, the backups and an env file it has not gone
    etc = root / "etc/teaport"
    assert sorted(p.name for p in etc.iterdir()) == sorted(
        ["brain.env", "engine.env", "local-audio.env", "wifi-setup.env", "license.json",
         "license-revocations.json", "license-link.secret"])
    assert "OWNER_EDIT" not in (etc / "brain.env").read_text()
    assert "TEAPORT_SETUP_ON_FIRST_BOOT=1" in (etc / "brain.env").read_text()
    assert (etc / "brain.env").stat().st_mode & 0o777 == 0o640
    assert (etc / "engine.env").read_text() == "ENGINE=factory\n"
    # new tokens, the same wherever the installer writes each
    talk = fr.env_value((etc / "brain.env").read_text(), "GATEWAY_TOKEN")
    cfg = json.loads((home / ".openclaw/openclaw.json").read_text())
    gw = cfg["gateway"]["auth"]["token"]
    assert talk and talk != OLD_TALK and gw and gw != OLD_GW
    assert cfg["talk"]["realtime"]["providers"]["teaport"]["token"] == talk
    assert (home / ".config/teaport/openclaw_token").read_text() == gw
    assert "owner" not in cfg
    # the license: the owner's records gone, the engine's files kept
    state = root / "var/lib/teaport"
    for name in fr.LICENSE_OWNER_FILES:
        assert not (state / name).exists(), name
    assert (state / "license-key.json").exists() and (state / "engine.release").exists()
    for name in ("license.json", "license-revocations.json", "license-link.secret"):
        assert (etc / name).read_text() == "engine's"
    # Wi-Fi, the CA, root's keys
    assert ops.wifi == []
    for d in fr.CADDY_CA_DIRS:
        assert not (root / fr.CADDY_PKI.lstrip("/") / d).exists()
    assert not (root / "root/.ssh/authorized_keys").exists()
    # setup again: both markers, root's alone
    for p in (fr.LOGIN_PENDING, fr.LICENSE_PENDING):
        f = root / p.lstrip("/")
        assert f.stat().st_mode & 0o777 == 0o600 and f.parent.stat().st_mode & 0o777 == 0o700
    # the journal emptied, one line about it, the marker gone
    assert ["journalctl", "--vacuum-time=1s"] in ops.calls
    assert ops.logs == ["factory reset done"]
    assert not (root / fr.IN_PROGRESS.lstrip("/")).exists()


def test_the_markers_are_the_ones_the_helpers_read(tmp_path):
    root, ops = make_box(tmp_path)
    fr.Reset(ops, say=lambda t: None).run()
    assert fr.USERNAME == login_apply.USERNAME and fr.LOGIN_PENDING == login_apply.PENDING_PATH
    marker = login_apply.Marker(str(root / fr.LOGIN_PENDING.lstrip("/")), owner=os.getuid())
    assert marker.present()


def test_no_baseline_means_no_reset(tmp_path):
    root, ops = make_box(tmp_path, baseline=False)
    assert not fr.Reset(ops).offered()
    with pytest.raises(fr.Refused):
        fr.Reset(ops).run()
    assert (root / "home/teaport/notes").exists()


@pytest.mark.parametrize("spoil", ["mode", "format", "run_user", "teaport", "no_tar"])
def test_a_baseline_it_cannot_trust_is_none(tmp_path, spoil):
    root, ops = make_box(tmp_path)
    b = root / fr.BASELINE_DIR.lstrip("/")
    if spoil == "mode":
        b.chmod(0o755)
    elif spoil == "format":
        write(b / "baseline.json", json.dumps({"format": 2, "run_user": RUN}))
    elif spoil == "run_user":
        write(b / "baseline.json", json.dumps({"format": 1, "run_user": "someone"}))
    elif spoil == "teaport":
        write(b / "baseline.json", json.dumps({"format": 1, "run_user": fr.USERNAME}))
        ops.run_user = lambda: fr.USERNAME
    else:
        (b / "home.tar").unlink()
    assert not fr.Reset(ops).offered()


def test_a_baseline_copy_with_paths_outside_its_trees_is_refused(tmp_path):
    root, ops = make_box(tmp_path)
    (root / fr.BASELINE_DIR.lstrip("/") / "home.tar").write_bytes(
        home_tar({".openclaw/x": "", ".bashrc": "evil"}))
    with pytest.raises(fr.Refused):
        fr.Reset(ops, say=lambda t: None).run()


def test_an_unsettled_license_handover_refuses_before_anything_goes(tmp_path):
    root, ops = make_box(tmp_path, handover_clears=False)
    write(root / fr.HANDOVER.lstrip("/"), "")
    with pytest.raises(fr.Refused):
        fr.Reset(ops, say=lambda t: None).run()
    assert ["systemctl", "start", fr.HANDOVER_UNIT] in ops.calls
    assert fr.USERNAME in ops.users and (root / "home/teaport/notes").exists()
    assert not (root / fr.IN_PROGRESS.lstrip("/")).exists()


def test_a_handover_that_settles_lets_the_reset_go_ahead(tmp_path):
    root, ops = make_box(tmp_path)
    write(root / fr.HANDOVER.lstrip("/"), "")
    fr.Reset(ops, say=lambda t: None).run()
    assert fr.USERNAME not in ops.users


@pytest.mark.parametrize("value", ["{home}", "{home}/.openclaw", "/etc", "{home}/../x", "rel"])
def test_a_recordings_path_from_brain_env_never_reaches_beyond_its_own_directory(tmp_path, value):
    root, ops = make_box(tmp_path)
    home = root / "home" / RUN
    write(root / "etc/teaport/brain.env", f"TEAPORT_CALL_RECORDING_DIR={value.format(home=home)}\n")
    fr.Reset(ops, say=lambda t: None).erase_extras(ops.account(RUN))
    rm = [c for c in ops.calls if c[:2] == ["as_user", "rm"]][0]
    targets = rm[rm.index("--") + 1:]
    assert sorted(targets) == sorted([str(home / "teaport-recordings"),
                                      str(home / "teaport-engine.log")])


def test_a_reset_cut_short_is_finished_at_the_next_boot_without_asking(tmp_path):
    root, ops = make_box(tmp_path)
    boom = fr.Reset.clear_license
    fr.Reset.clear_license = lambda self: (_ for _ in ()).throw(OSError("cut"))
    try:
        with pytest.raises(OSError):
            fr.Reset(ops, say=lambda t: None).run()
    finally:
        fr.Reset.clear_license = boom
    assert (root / fr.IN_PROGRESS.lstrip("/")).exists()
    master, slave = os.openpty()
    try:
        assert fr.console(slave, ops, sysroot=str(tmp_path / "nosys"), reboot=False) == 0
    finally:
        os.close(master)
        os.close(slave)
    assert not (root / fr.IN_PROGRESS.lstrip("/")).exists()
    assert not (root / "var/lib/teaport/eula-accepted.json").exists()


# -- the keyboard and the console -----------------------------------------------------------
def fake_input(sysroot, n, usb, keys):
    dev = sysroot / ("devices/platform/usb1/1-1/input" if usb else "devices/platform/i8042") / f"in{n}"
    bits = 0
    for k in keys:
        bits |= 1 << k
    write(dev / "capabilities/key", " ".join(f"{(bits >> s) & (2**64 - 1):x}"
                                             for s in (192, 128, 64, 0)))
    ev = sysroot / "class/input" / f"event{n}"
    ev.mkdir(parents=True, exist_ok=True)
    (ev / "device").symlink_to(dev)


def test_only_a_usb_keyboard_counts(tmp_path):
    sysroot = tmp_path / "sys"
    fake_input(sysroot, 0, usb=True, keys=[114, 115, 164])        # a USB audio device's buttons
    fake_input(sysroot, 1, usb=False, keys=[fr.KEY_R, fr.KEY_ENTER])   # not USB
    assert not fr.usb_keyboard(str(sysroot))
    fake_input(sysroot, 2, usb=True, keys=list(range(1, 100)))     # a keyboard
    assert fr.usb_keyboard(str(sysroot))
    assert not fr.usb_keyboard(str(tmp_path / "none"))


def drive(tmp_path, typed, keyboard=True, **kw):
    """The console on a pty; `typed`: what is typed, R at the prompt and the rest at the
    warning."""
    root, ops = make_box(tmp_path, **kw)
    sysroot = tmp_path / "sys"
    if keyboard:
        fake_input(sysroot, 0, usb=True, keys=list(range(1, 100)))
    master, slave = os.openpty()
    out, todo = [], list(typed)
    cues = ["press R", "Type RESET"]

    def reader():
        while True:
            try:
                chunk = os.read(master, 4096)
            except OSError:
                return
            if not chunk:
                return
            out.append(chunk.decode(errors="replace"))
            while todo and cues and cues[0] in "".join(out):
                cues.pop(0)
                os.write(master, todo.pop(0).encode())

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    old = fr.PROMPT_SECS, fr.CONFIRM_SECS
    fr.PROMPT_SECS, fr.CONFIRM_SECS = 2, 2
    try:
        rc = fr.console(slave, ops, sysroot=str(sysroot), reboot=False)
    finally:
        fr.PROMPT_SECS, fr.CONFIRM_SECS = old
        os.close(slave)
        t.join(2)
        os.close(master)
    return rc, root, ops, "".join(out)


def test_r_then_reset_erases_the_box(tmp_path):
    rc, root, ops, text = drive(tmp_path, ["r", "RESET\n"])
    assert rc == 0 and fr.USERNAME not in ops.users
    assert ["chvt", "1"] in ops.calls and "Everything on this box will be erased" in text


@pytest.mark.parametrize("typed", [["x"], [], ["r", "reset\n"], ["r", "\n"], ["r", "RESET NOW\n"]])
def test_anything_else_leaves_the_box_as_it_was(tmp_path, typed):
    rc, root, ops, text = drive(tmp_path, typed)
    assert rc == 0 and fr.USERNAME in ops.users and (root / "home/teaport/notes").exists()


def test_without_a_keyboard_or_a_baseline_nothing_is_shown(tmp_path):
    rc, root, ops, text = drive(tmp_path, ["r", "RESET\n"], keyboard=False)
    assert rc == 0 and "press R" not in text and ["chvt", "1"] not in ops.calls
    rc, root, ops, text = drive(tmp_path / "b", ["r", "RESET\n"], baseline=False)
    assert rc == 0 and "press R" not in text and fr.USERNAME in ops.users


# -- the package -----------------------------------------------------------------------------
def test_the_package_ships_it_root_only_and_enabled_with_no_sudo_way_in():
    nfpm = (ROOT / "packaging/nfpm.yaml").read_text()
    assert "dst: /usr/lib/teaport/factory_reset.py" in nfpm
    assert "dst: /usr/lib/systemd/system/teaport-factory-reset.service" in nfpm
    assert "multi-user.target.wants/teaport-factory-reset.service" in nfpm
    unit = (ROOT / "packaging/deb/teaport-factory-reset.service").read_text()
    assert "ExecStart=/usr/bin/python3 /usr/lib/teaport/factory_reset.py console" in unit
    assert not re.search(r"^\s*(EnvironmentFile|User|Group)=", unit, re.M)
    assert re.search(r"^Before=.*systemd-user-sessions\.service", unit, re.M)
    assert "TTYPath=/dev/tty1" in unit
    for f in ("packaging/deb/sudoers-sync", "install.sh", "cli/teaport"):
        assert "factory_reset" not in (ROOT / f).read_text(), f
    imports = set(re.findall(r"^(?:import|from) (\w+)",
                             (ROOT / "brain/teaport_brain/factory_reset.py").read_text(), re.M))
    assert imports <= {"grp", "io", "json", "os", "pwd", "re", "secrets", "select", "shutil",
                       "stat", "subprocess", "sys", "tarfile", "termios", "time"}, imports


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
