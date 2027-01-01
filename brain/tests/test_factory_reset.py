#
# The factory reset at the console (factory_reset.py, #511). What has to hold:
#   - it is offered only on a box with the seal's baseline, root's alone, in the format
#     this release knows, for the run user the brain runs as (never `teaport`, never root),
#     and only while a USB keyboard is attached (a USB audio device's buttons are not one);
#   - at the console, R and then the word RESET, exactly, start it; anything else leaves
#     the box as it was;
#   - a reset removes the owner's login, the run user's whole home and crontab (the
#     baseline's copy takes the home's place), a data directory the owner set outside it,
#     the settings files' owner edits
#     and backups, the owner's license records, the saved Wi-Fi networks, the front door's
#     CA and every authorized_keys; it keeps the engine's license files and the link
#     secret; it writes both pending markers again, root's alone; and it makes new tokens,
#     the same GATEWAY_TOKEN in brain.env, bridge.env and OpenClaw's talk provider, and
#     OpenClaw's gateway token in openclaw_token;
#   - nothing the run user planted stops the reset or leads it elsewhere: a directory
#     without write permission, a link out of the home, a recordings path from brain.env;
#   - a license handover that does not settle refuses the reset before anything goes;
#   - a reset cut short says so, still offers "Create your login", and is finished at the
#     next boot without asking again;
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
from teaport_brain import box_timezone, login_apply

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
        if argv[:1] == ["rm"]:   # root's rm of the home: the real one, as this test's user
            return subprocess.run(argv, capture_output=True).returncode
        if argv[:1] == ["userdel"]:
            self.users.pop(argv[-1], None)
        if argv[:1] == ["groupdel"]:
            self.groups.discard(argv[-1])
        if argv[:2] == ["nmcli", "connection"] and argv[2] == "delete":
            self.wifi.remove(argv[3])
        if argv == ["systemctl", "start", "--no-block", fr.HANDOVER_UNIT] and self.handover_clears:
            os.unlink(self.path(fr.HANDOVER))
        return 0

    def as_user(self, user, argv, stdin=None, secs=None):
        self.calls.append(["as_user", *argv])
        if argv[0] == fr.DOCS_WIKI_SYNC:
            return 0
        return subprocess.run(argv, input=stdin, capture_output=True).returncode

    def wifi_profiles(self):
        return list(self.wifi)

    def log(self, text):
        self.logs.append(text)

    def sleep(self, secs):
        self.calls.append(["sleep", secs])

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


# The same box after an install from #544 on, with this checkout's plugin: the Talk token a
# file reference (install.sh openclaw_token_refs).
TALK_REF = {"source": "file", "provider": "teaport-talk-token", "id": "value"}
SEALED_REFS = {"gateway": {"auth": {"token": {"source": "file", "provider": "teaport-gateway-token", "id": "value"}}},
               "secrets": {"providers": {"teaport-talk-token": {"source": "file", "path": "/old", "mode": "singleValue"}}},
               # a stale plain token beside the reference (a hand edit): the reset takes it out
               "talk": {"realtime": {"providers": {"teaport": {"url": "ws://x", "apiKey": TALK_REF,
                                                                "token": OLD_TALK}}}}}


def make_box(tmp_path, baseline=True, sealed=SEALED_OPENCLAW, **kw):
    """A box an owner has used: their data everywhere, the seal's baseline beside it."""
    root = tmp_path / "root"
    home = root / "home" / RUN
    write(home / ".openclaw/openclaw.json", json.dumps(sealed | {"owner": 1}))
    write(home / ".openclaw/workspace/MEMORY.md", "the owner's memory")
    write(home / ".config/teaport/llm_key", "owner-key-000")
    write(home / ".config/teaport/teaport-sip.conf", "sip secret")
    write(home / ".local/state/teaport/setup-done", "")
    write(home / "teaport-recordings/call.wav", "audio")
    write(home / "dumps/a.wav", "audio")
    write(home / "teaport-engine.log", "words")
    write(home / ".ssh/authorized_keys", "ssh-ed25519 AAAA owner")
    write(home / "keep.txt", "the agent's")
    write(home / ".bashrc", "agent's start-up\n")
    write(home / ".config/systemd/user/agent.service", "[Service]\nExecStart=/bin/true\n")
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
    # A business owner's acceptance with the Commercial License Terms: the company and who
    # accepted for it, in the receipt and the queue (license_accept.py)
    for name in ("eula-accepted.json", "eula-queued.json"):
        write(state / name, '{"email": "owner@example.com", "terms_version": "1.0", "organization": "Acme",'
                            ' "signer_name": "Ada Rossi", "signer_role": "Director"}')
    write(state / "EULA-v2.0.txt", "the license")
    write(state / "Terms-v1.0.txt", "the terms")
    write(state / "license-key.json", "box's")
    write(state / "engine.release", "release")
    for d in fr.CADDY_CA_DIRS:
        write(root / fr.CADDY_DATA.lstrip("/") / d / "x", "ca")
    write(root / "root/.ssh/authorized_keys", "ssh-ed25519 AAAA owner")
    write(root / "var/lib/sudo/lectured/teaport", "")
    if baseline:
        b = root / fr.BASELINE_DIR.lstrip("/")
        b.mkdir(parents=True)
        b.chmod(0o700)
        write(b / "baseline.json", json.dumps({"format": 1, "run_user": RUN}))
        (b / "home.tar").write_bytes(home_tar({
            "./.openclaw/openclaw.json": json.dumps(sealed),
            "./.config/teaport/llm_key": "starter-key-000",
            "./.config/teaport/openclaw_token": OLD_GW,
            "./.config/systemd/user/openclaw-gateway.service":
                f"[Service]\nEnvironment=OPENCLAW_GATEWAY_TOKEN={OLD_GW}\n"
                f'Environment=HOME=/h OPENCLAW_GATEWAY_TOKEN={OLD_GW} "OPENCLAW_X=a b"\n'
                "EnvironmentFile=-%h/.openclaw/gateway.systemd.env\n",
            "./.config/systemd/user/openclaw-gateway.service.d/override.conf":
                f"[Service]\nEnvironment=OPENCLAW_GATEWAY_TOKEN={OLD_GW}\n",
            "./.openclaw/gateway.systemd.env": f"OPENCLAW_GATEWAY_TOKEN={OLD_GW}\nOPENCLAW_Y=1\n",
            "./.local/state/teaport/starter_key_sha256": "abc",
            "./.bashrc": "factory\n"}))
        write(b / "etc/brain.env", f"GATEWAY_TOKEN={OLD_TALK}\nTEAPORT_SETUP_ON_FIRST_BOOT=1\n",
              0o640)
        write(b / "etc/engine.env", "ENGINE=factory\n")
        write(b / "etc/local-audio.env", "LOCAL_AUDIO_DEVICE=hw:0\n")
    return root, FakeOps(root, **kw)


def test_the_reset_keeps_the_units_mode_and_takes_the_tokens_on_stdin(tmp_path):
    home = tmp_path / "home"
    unit = home / ".config/systemd/user/openclaw-gateway.service"
    write(home / ".openclaw/openclaw.json", json.dumps(SEALED_OPENCLAW))
    write(unit, f"[Service]\nEnvironment=OPENCLAW_GATEWAY_TOKEN={OLD_GW}\nEnvironment=A=1\n")
    unit.chmod(0o644)
    p = subprocess.run(["python3", "-I", "-c", fr._SET_TOKENS, str(home / ".openclaw/openclaw.json"),
                        str(home / ".config/teaport/openclaw_token"), str(unit),
                        str(home / ".config/teaport/openclaw-talk-token")],
                       input=b"synthetic-talk-0001\nsynthetic-gw-0001\n", capture_output=True)
    assert p.returncode == 0, p.stderr
    assert unit.read_text() == "[Service]\nEnvironment=A=1\n" and unit.stat().st_mode & 0o777 == 0o644
    assert (home / ".config/teaport/openclaw_token").read_text() == "synthetic-gw-0001\n"


def test_a_reset_keeps_a_talk_token_reference(tmp_path):
    # A box whose installer wrote the Talk token as a reference (with the plugin that reads
    # it): the new token goes into its file, and openclaw.json holds no token at all.
    root, ops = make_box(tmp_path, sealed=SEALED_REFS)
    home = root / "home" / RUN
    fr.Reset(ops, say=lambda t: None).run()
    talk = fr.env_value((root / "etc/teaport/brain.env").read_text(), "GATEWAY_TOKEN")
    cfg = json.loads((home / ".openclaw/openclaw.json").read_text())
    tokfile, talkfile = home / ".config/teaport/openclaw_token", home / ".config/teaport/openclaw-talk-token"
    gw = tokfile.read_text().removesuffix("\n")
    assert talk and talk != OLD_TALK and talkfile.read_text() == talk + "\n"
    for f in (tokfile, talkfile):
        assert f.stat().st_mode & 0o777 == 0o600, f
    assert cfg["talk"]["realtime"]["providers"]["teaport"] == {"url": "ws://x", "apiKey": TALK_REF}
    assert cfg["secrets"]["providers"] == {
        "teaport-gateway-token": {"source": "file", "path": str(tokfile), "mode": "singleValue"},
        "teaport-talk-token": {"source": "file", "path": str(talkfile), "mode": "singleValue"}}
    raw = (home / ".openclaw/openclaw.json").read_text()
    assert gw not in raw and talk not in raw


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
    for gone in ("teaport-recordings", "dumps", "teaport-engine.log", ".ssh/authorized_keys",
                 "keep.txt", ".config/systemd/user/agent.service"):
        assert not (home / gone).exists(), gone
    assert (home / ".bashrc").read_text() == "factory\n"
    assert ["as_user", fr.DOCS_WIKI_SYNC, "--if-present"] in ops.calls
    assert (home).stat().st_mode & 0o777 == 0o700
    assert ["crontab", "-r", "-u", RUN] in ops.calls
    unit = (home / ".config/systemd/user/openclaw-gateway.service").read_text()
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
    # The gateway's in a file of its own, openclaw.json holding a file reference to it
    # (#544), named as install.sh names it, so a later install takes it as its own. The Talk
    # token keeps this box's shape, a plain `token` (the plugin it has may read only that):
    # test_a_reset_keeps_a_talk_token_reference has the other one.
    tokfile, talkfile = home / ".config/teaport/openclaw_token", home / ".config/teaport/openclaw-talk-token"
    gw = tokfile.read_text().removesuffix("\n")
    assert talk and talk != OLD_TALK and gw and gw != OLD_GW
    assert tokfile.stat().st_mode & 0o777 == 0o600
    assert cfg["gateway"]["auth"]["token"] == {"source": "file", "provider": "teaport-gateway-token", "id": "value"}
    assert cfg["talk"]["realtime"]["providers"]["teaport"] == {"url": "ws://x", "token": talk}
    assert cfg["secrets"]["providers"] == {
        "teaport-gateway-token": {"source": "file", "path": str(tokfile), "mode": "singleValue"}}
    assert not talkfile.exists()
    assert gw not in (home / ".openclaw/openclaw.json").read_text()
    install = (pathlib.Path(__file__).resolve().parents[2] / "install.sh").read_text()
    assert '\nGATEWAY_TOKEN_SECRET="teaport-gateway-token"\n' in install
    assert '\nTALK_TOKEN_SECRET="teaport-talk-token"\n' in install
    assert '\nTALK_TOKEN_NAME="openclaw-talk-token"\n' in install
    # The gateway's service loses the token rather than getting the new one (the reference
    # wins over it, and the agent can read the unit), keeping the rest of each line.
    assert unit == ('[Service]\nEnvironment=HOME=/h "OPENCLAW_X=a b"\n'
                    "EnvironmentFile=-%h/.openclaw/gateway.systemd.env\n"), unit
    assert (home / ".config/systemd/user/openclaw-gateway.service.d/override.conf").read_text() == "[Service]\n"
    # Its mode kept, as install.sh's strip keeps it (the same block).
    assert (home / ".config/systemd/user/openclaw-gateway.service").stat().st_mode & 0o777 == 0o600
    assert (home / ".openclaw/gateway.systemd.env").read_text() == "OPENCLAW_Y=1\n"
    # And the tokens reached it on stdin, never in a process listing.
    for call in ops.calls:
        assert not any(talk in str(a) or gw in str(a) or OLD_GW in str(a) for a in call), call
    assert "owner" not in cfg
    # the license: the owner's records gone, the engine's files kept
    state = root / "var/lib/teaport"
    for name in fr.LICENSE_OWNER_FILES:
        assert not (state / name).exists(), name
    # with them the company and its signer; the texts stay, for the next owner's setup offline
    assert (state / "EULA-v2.0.txt").exists() and (state / "Terms-v1.0.txt").exists()
    assert (state / "license-key.json").exists() and (state / "engine.release").exists()
    for name in ("license.json", "license-revocations.json", "license-link.secret"):
        assert (etc / name).read_text() == "engine's"
    # Wi-Fi, the CA, root's keys
    assert ops.wifi == []
    for d in fr.CADDY_CA_DIRS:
        assert not (root / fr.CADDY_DATA.lstrip("/") / d).exists()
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


def test_a_baseline_copy_with_paths_outside_the_home_is_refused(tmp_path):
    root, ops = make_box(tmp_path)
    (root / fr.BASELINE_DIR.lstrip("/") / "home.tar").write_bytes(
        home_tar({".openclaw/x": "", "../evil": "x"}))
    with pytest.raises(fr.Refused):
        fr.Reset(ops, say=lambda t: None).run()


def test_an_unsettled_license_handover_refuses_before_anything_goes(tmp_path):
    root, ops = make_box(tmp_path, handover_clears=False)
    write(root / fr.HANDOVER.lstrip("/"), "")
    with pytest.raises(fr.Refused):
        fr.Reset(ops, say=lambda t: None).run()
    assert ["systemctl", "start", "--no-block", fr.HANDOVER_UNIT] in ops.calls
    assert ops.calls.count(["sleep", 1]) == fr.HANDOVER_SECS
    assert fr.USERNAME in ops.users and (root / "home/teaport/notes").exists()
    assert not (root / fr.IN_PROGRESS.lstrip("/")).exists()


def test_a_handover_that_settles_lets_the_reset_go_ahead(tmp_path):
    root, ops = make_box(tmp_path)
    write(root / fr.HANDOVER.lstrip("/"), "")
    fr.Reset(ops, say=lambda t: None).run()
    assert fr.USERNAME not in ops.users


def test_a_data_directory_outside_the_home_goes_only_if_it_is_the_run_users(tmp_path):
    root, ops = make_box(tmp_path)
    home = root / "home" / RUN
    mine = root / "media/usb/calls"
    write(mine / "a.wav", "audio")
    other = root / "srv/shared"
    other.mkdir(parents=True)
    os.symlink(str(other), str(root / "media/link"))
    user = ops.account(RUN)
    for value, want in (("/media/usb/calls", ["/media/usb/calls"]), ("/", []), (str(home), []),
                        ("~/calls", []), (str(home / "x"), []), ("rel/x", []),
                        ("/media/link", []), ("/nowhere", [])):
        write(root / "etc/teaport/brain.env", f"TEAPORT_CALL_RECORDING_DIR={value}\n")
        assert fr.Reset(ops).data_dirs(user) == want, value
    write(root / "etc/teaport/brain.env", "TEAPORT_AUDIO_DUMP=/media/usb/calls\n")
    fr.Reset(ops, say=lambda t: None).run()
    assert not mine.exists() and other.exists()
    st = os.lstat(other)
    assert st.st_uid == os.getuid()   # owned, but a link to it is not followed


def test_nothing_planted_in_the_home_stops_the_reset_or_leads_it_out(tmp_path):
    root, ops = make_box(tmp_path)
    home = root / "home" / RUN
    outside = tmp_path / "outside"
    write(outside / "precious", "keep")
    deep = home / "deep"
    deep.mkdir()
    fd = os.open(deep, os.O_RDONLY)
    for _ in range(1200):   # deeper than Python's recursion and a service's open files
        os.mkdir("d", dir_fd=fd)
        nfd = os.open("d", os.O_RDONLY, dir_fd=fd)
        os.close(fd)
        fd = nfd
    os.close(fd)
    os.symlink(str(outside), str(home / "out"))
    os.symlink(str(outside), str(home / ".config/teaport/llm_key.link"))
    fr.Reset(ops, say=lambda t: None).run()
    assert (outside / "precious").read_text() == "keep"
    assert not (home / "out").exists() and not (home / "deep").exists()
    # the home is emptied by root's rm (a directory without write permission is no
    # obstacle to root, which this test cannot be)
    assert ["rm", "-rf", "--one-file-system", "--"] == \
        [c for c in ops.calls if c[:1] == ["rm"]][0][:4]


def test_without_openclaw_the_reset_still_finishes(tmp_path):
    root, ops = make_box(tmp_path)
    b = root / fr.BASELINE_DIR.lstrip("/")
    (b / "home.tar").write_bytes(home_tar({"./.config/teaport/llm_key": "starter"}))
    fr.Reset(ops, say=lambda t: None).run()
    assert not (root / fr.IN_PROGRESS.lstrip("/")).exists()
    assert not (root / "home" / RUN / ".openclaw").exists()


def test_the_real_ops_drop_to_the_run_user_with_a_clean_environment(monkeypatch):
    seen = []
    monkeypatch.setattr(fr, "run_tool", lambda argv, stdin=None, secs=None: seen.append(argv) or 0)
    user = pwd.struct_passwd((RUN, "x", 1001, 1002, "", "/home/runner", "/bin/bash"))
    fr.Ops().as_user(user, ["tar", "-x"])
    assert seen == [["setpriv", "--reuid=1001", "--regid=1002", "--init-groups", "--",
                     "env", "-i", "HOME=/home/runner", f"USER={RUN}", f"LOGNAME={RUN}",
                     "PATH=/usr/bin:/bin", "tar", "-x"]]


def test_a_reset_cut_short_says_so_offers_the_login_and_finishes_at_the_next_boot(tmp_path):
    root, ops = make_box(tmp_path)
    boom = fr.Reset.clear_license
    fr.Reset.clear_license = lambda self: (_ for _ in ()).throw(OSError("cut"))
    try:
        rc, _, _, text = drive_ops(tmp_path, ops, ["r", "RESET\n"])
    finally:
        fr.Reset.clear_license = boom
    assert rc == 1 and "stopped part-way" in text and "Nothing was erased" not in text
    assert (root / fr.IN_PROGRESS.lstrip("/")).exists()
    assert login_apply.Marker(str(root / fr.LOGIN_PENDING.lstrip("/")), owner=os.getuid()).present()
    rc, _, _, text = drive_ops(tmp_path, ops, [], keyboard=False)
    assert rc == 0 and "interrupted" in text and "press R" not in text
    assert not (root / fr.IN_PROGRESS.lstrip("/")).exists()
    assert not (root / "var/lib/teaport/eula-accepted.json").exists()


def test_a_refusal_before_the_marker_says_nothing_was_erased(tmp_path):
    root, ops = make_box(tmp_path, handover_clears=False)
    write(root / fr.HANDOVER.lstrip("/"), "")
    rc, _, _, text = drive_ops(tmp_path, ops, ["r", "RESET\n"])
    assert rc == 1 and "Nothing was erased" in text and fr.USERNAME in ops.users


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
    root, ops = make_box(tmp_path, **kw)
    return drive_ops(tmp_path, ops, typed, keyboard)


def drive_ops(tmp_path, ops, typed, keyboard=True):
    """The console on a pty; `typed`: what is typed, R at the prompt and the rest at the
    warning."""
    root = pathlib.Path(ops.root)
    sysroot = tmp_path / ("sys" if keyboard else "nosys")
    if keyboard and not sysroot.exists():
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
    assert ["chvt", "1"] in ops.calls and "Everything on this device will be erased" in text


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
    before = " ".join(re.findall(r"^Before=(.*)$", unit, re.M)).split()
    for u in ("systemd-user-sessions.service", "getty@tty1.service", "cron.service",
              "atd.service", "ssh.service", "teaport-brain.service"):
        assert u in before, u
    # No socket: sockets start before basic.target, and this unit is After= NetworkManager
    # (after basic.target), so Before=ssh.socket was an ordering cycle that systemd broke by
    # dropping sockets.target: no SSH after a reboot (the rc11 bench, 2026-12-13).
    after = " ".join(re.findall(r"^After=(.*)$", unit, re.M)).split()
    assert "NetworkManager.service" in after
    assert not [u for u in before if u.endswith(".socket")], before
    assert "TTYPath=/dev/tty1" in unit
    for f in ("packaging/deb/sudoers-sync", "install.sh", "cli/teaport"):
        assert "factory_reset" not in (ROOT / f).read_text(), f
    imports = set(re.findall(r"^(?:import|from) (\w+)",
                             (ROOT / "brain/teaport_brain/factory_reset.py").read_text(), re.M))
    assert imports <= {"grp", "io", "json", "os", "pwd", "re", "secrets", "select", "shutil",
                       "stat", "subprocess", "sys", "tarfile", "termios", "time"}, imports


def test_a_home_the_run_user_made_unwritable_is_still_restored(tmp_path):
    root, ops = make_box(tmp_path)
    home = root / "home" / RUN
    home.chmod(0o500)
    fr.Reset(ops, say=lambda t: None).run()
    assert (home / ".bashrc").read_text() == "factory\n"


def test_a_disk_mounted_in_the_home_refuses_before_anything_goes(tmp_path):
    root, ops = make_box(tmp_path)
    home = root / "home" / RUN
    write(root / "proc/self/mountinfo",
          f"36 35 98:0 / / rw - ext4 /dev/root rw\n"
          f"40 36 8:1 / {home}/my\\040disk rw - vfat /dev/sda1 rw\n")
    assert fr.Reset(ops).mounts_under(str(home)) == [f"{home}/my disk"]
    with pytest.raises(fr.Refused):
        fr.Reset(ops, say=lambda t: None).run()
    assert not (root / fr.IN_PROGRESS.lstrip("/")).exists() and fr.USERNAME in ops.users


def test_a_voice_set_before_the_seal_is_not_restored(tmp_path):
    """A voice set on the bench (setup or Settings) and baked into the seal's copy of
    brain.env: the reset leaves the voice unset, so the next owner's setup chooses it."""
    root, ops = make_box(tmp_path)
    b = root / fr.BASELINE_DIR.lstrip("/")
    write(b / "etc/brain.env", f"GATEWAY_TOKEN={OLD_TALK}\nTTS_VOICE=ef_dora\n"
                               "TTS_LANGUAGE=es\nTEAPORT_SETUP_ON_FIRST_BOOT=1\n", 0o640)
    fr.Reset(ops, say=lambda t: None).run()
    env = (root / "etc/teaport/brain.env").read_text()
    assert "TTS_VOICE" not in env and "TTS_LANGUAGE" not in env
    assert "TEAPORT_SETUP_ON_FIRST_BOOT=1" in env


def test_a_voice_line_with_blanks_before_the_equals_goes_too(tmp_path):
    root, ops = make_box(tmp_path)
    b = root / fr.BASELINE_DIR.lstrip("/")
    write(b / "etc/brain.env", f"GATEWAY_TOKEN={OLD_TALK}\nTTS_VOICE = ef_dora\n"
                               "export TTS_LANGUAGE =es\nTTS_VOICE_SPEED=1.1\n", 0o640)
    fr.Reset(ops, say=lambda t: None).run()
    env = (root / "etc/teaport/brain.env").read_text()
    assert "TTS_VOICE " not in env and "TTS_LANGUAGE" not in env
    assert "TTS_VOICE_SPEED=1.1" in env


def test_the_zone_is_the_one_the_box_ships_on_again(tmp_path):
    """A zone the last owner's setup set (#558): the next owner's first setup takes the
    phone's only while the box is on the shipped one, so the reset puts that back."""
    assert fr.SHIPPED_ZONE in box_timezone.SHIPPED
    assert (fr.LOCALTIME, fr.ZONEINFO) == (box_timezone.LOCALTIME, box_timezone.ZONEINFO)
    root, ops = make_box(tmp_path)
    lt = root / "etc/localtime"
    lt.parent.mkdir(parents=True, exist_ok=True)
    lt.symlink_to("../usr/share/zoneinfo/Europe/Rome")
    write(root / "etc/timezone", "Europe/Rome\n")
    fr.Reset(ops, say=lambda t: None).run()
    assert ["timedatectl", "set-timezone", "--", "Etc/UTC"] in ops.calls
    # timedated did nothing here (a fake), so the reset made the link itself
    assert os.readlink(lt) == "/usr/share/zoneinfo/Etc/UTC"
    assert box_timezone.current(str(lt)) == "Etc/UTC" and box_timezone.unset(str(lt))
    assert (root / "etc/timezone").read_text() == "Etc/UTC\n"
    assert not (root / "etc/localtime.teaport-reset").exists()


def test_a_zone_timedated_already_set_is_left_as_it_made_it(tmp_path):
    """timedated made the link (a relative one): kept. Ubuntu 24.04's leaves /etc/timezone
    as it was, so the reset writes that itself; a link there is no file of its."""
    root, ops = make_box(tmp_path)
    lt = root / "etc/localtime"
    lt.parent.mkdir(parents=True, exist_ok=True)
    lt.symlink_to("../usr/share/zoneinfo/Etc/UTC")
    write(root / "etc/timezone", "America/Chicago\n")
    fr.Reset(ops, say=lambda t: None).run()
    assert ["timedatectl", "set-timezone", "--", "Etc/UTC"] in ops.calls
    assert os.readlink(lt) == "../usr/share/zoneinfo/Etc/UTC"
    assert (root / "etc/timezone").read_text() == "Etc/UTC\n"
    assert (root / "etc/timezone").stat().st_mode & 0o777 == 0o644
    assert not (root / "etc/timezone.teaport-reset").exists()


@pytest.mark.parametrize("localtime", ["plain", "missing"])
def test_a_localtime_that_names_no_zone_becomes_the_link(tmp_path, localtime):
    root, ops = make_box(tmp_path)
    lt = root / "etc/localtime"
    if localtime == "plain":
        write(lt, "TZif")
    elsewhere = write(tmp_path / "elsewhere", "Europe/Rome\n")
    (root / "etc/timezone").parent.mkdir(parents=True, exist_ok=True)
    (root / "etc/timezone").symlink_to(elsewhere)
    fr.Reset(ops, say=lambda t: None).run()
    assert os.readlink(lt) == "/usr/share/zoneinfo/Etc/UTC"
    # a link, even to a file, is not its to write
    assert os.readlink(root / "etc/timezone") == str(elsewhere)
    assert elsewhere.read_text() == "Europe/Rome\n"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
