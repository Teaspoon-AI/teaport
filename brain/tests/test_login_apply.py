#
# The owner's login helper (login_apply.py, #421) is the run user's only way to make an
# account, and the run user is the agent's: what it takes must be one login, once, on a
# box provisioning marked for it. What has to hold:
#   - create is refused, before any account tool changes anything, without the pending
#     marker, with a marker the run user could have written, once a `teaport` user or its
#     home directory exists, when the brain itself runs as `teaport`, and for a password
#     too short, too long, not text, or with control or invisible characters;
#   - a create makes the user with a home, /bin/bash and the sudo group, sets the password
#     through chpasswd's stdin, and removes the marker: it works once;
#   - a step that fails undoes the ones before it, and the marker stays; an account a
#     create left unfinished (killed between useradd and chpasswd, or an undo that could
#     not run) is pending while the marker is there, and the next create finishes it;
#   - the password reaches chpasswd's stdin and nothing else: no command line, no reply,
#     no stdout or stderr, even when a tool or the helper itself fails;
#   - main refuses without root, takes its request on stdin, blocks every signal it can
#     (a real process, sent the ones sudo passes on, still finishes), leaves no core dump,
#     and lets one create run at a time (a second is BUSY, not a failure);
#   - change (#508) sets a new password only on a login that exists, only given its current
#     one (checked as root, against the shadow entry), costs WRONG_SECS for a wrong one,
#     leaves a locked account locked, and its current password reaches crypt() alone;
#   - the run user's side (owner_login.py) calls it through sudo with the password on
#     stdin, and the package ships it with its sudoers line.
# All passwords here are made up for the test.
#
# Run: python test_login_apply.py   (or via pytest test_suite.py)
#
import io
import json
import os
import pathlib
import re
import shutil

import pytest

from teaport_brain import i18n, login_apply, owner_login

ROOT = pathlib.Path(__file__).resolve().parents[2]
GOOD = "correct-horse-battery"   # a made-up password
S = owner_login.Secret


class FakeTools:
    """getent (passwd, shadow, group), systemctl, useradd, chpasswd, usermod,
    mkhomedir_helper and userdel as a state: the users there are (their password, ""
    for none ever set, and their GECOS), their groups, the system's groups, what each call
    was. `fail`: a tool that exits 1 (useradd's "half" makes the user and then fails, as a
    useradd that could not finish the home directory does). `killed`: the process dies in
    that tool (a power cut: nothing after it runs). A user given at the start is a
    leftover of ours: no password, our GECOS."""

    def __init__(self, home, users=(), run_user="teaspoon", fail=(), noisy=False, killed=None):
        self.home, self.users, self.run_user = home, dict.fromkeys(users, ""), run_user
        self.fail, self.noisy, self.killed = set(fail), noisy, killed
        self.gecos = dict.fromkeys(users, login_apply.GECOS)
        self.groups = {u: set() for u in users}
        self.system_groups = set(users)
        self.calls, self.stdins = [], []

    def __call__(self, argv, stdin=None):
        self.calls.append(list(argv))
        if stdin is not None:
            self.stdins.append(stdin)
        tool = argv[0]
        if tool == self.killed:
            raise Killed(tool)
        if tool == "getent":
            db, name = argv[1], argv[2]
            if db == "group":
                return (0, f"{name}:x:1001:\n", "") if name in self.system_groups else (2, "", "")
            if name not in self.users:
                return 2, "", ""
            if db == "shadow":
                # fake_crypt's hash of the password: Ops.verify can check one.
                field = "$fake$" + self.users[name] if self.users[name] else "!"
                return 0, f"{name}:{field}:20000:0:99999:7:::\n", ""
            uid = os.getuid()   # the test's own: the home directory it makes is "the account's"
            return 0, f"{name}:x:{uid}:{uid}:{self.gecos[name]}:/home/{name}:/bin/bash\n", ""
        if tool == "systemctl":
            return 0, self.run_user + "\n", ""
        if tool == "useradd":
            if "useradd" in self.fail:
                return 1, "", "useradd: cannot lock /etc/passwd"
            name = argv[-1]
            if name in self.system_groups:
                return 9, "", f"useradd: group {name} exists"
            self.users[name] = ""
            self.gecos[name] = argv[argv.index("--comment") + 1]
            self.groups[name] = {argv[argv.index("--groups") + 1]}
            self.system_groups.add(name)
            os.makedirs(self.home)
            if "useradd-half" in self.fail:
                return 12, "", "useradd: cannot create directory"
            return 0, "", ""
        if tool == "chpasswd":
            user, _, pw = stdin.decode().rstrip("\n").partition(":")
            if "chpasswd" in self.fail:
                # A chatty tool that echoes what it was given: none of it may be passed on.
                return 1, "", f"chpasswd: line 1: {pw if self.noisy else ''} refused"
            self.users[user] = pw
            return 0, "", ""
        if tool == "mkhomedir_helper":
            if "mkhomedir_helper" in self.fail:
                return 127, "", "mkhomedir_helper is not installed"
            # As the real one: the account's directory, /etc/skel's files, 0777 less umask.
            os.mkdir(self.home, 0o777 & ~int(argv[2], 8))
            os.chmod(self.home, 0o777 & ~int(argv[2], 8))
            (pathlib.Path(self.home) / ".profile").write_text("# skel\n")
            return 0, "", ""
        if tool == "usermod":
            if "usermod" in self.fail:
                return 1, "", "usermod: cannot lock /etc/group"
            self.groups[argv[-1]].add(argv[argv.index("--groups") + 1])
            return 0, "", ""
        if tool == "userdel":
            if "userdel" in self.fail:
                return 1, "", "userdel: cannot lock /etc/passwd"
            if argv[-1] not in self.users:
                return 6, "", "userdel: user 'teaport' does not exist"
            self.users.pop(argv[-1])
            self.system_groups.discard(argv[-1])
            shutil.rmtree(self.home, ignore_errors=True)
            return 0, "", ""
        raise AssertionError(argv)

    def changes(self):
        return [c for c in self.calls if c[0] in ("useradd", "chpasswd", "usermod", "userdel",
                                                   "mkhomedir_helper")]


def fake_crypt(password: bytes, setting: bytes) -> bytes:
    """crypt(3) for FakeTools' shadow entries ("$fake$" and the password); anything else
    is a setting it cannot use, answered as libxcrypt does."""
    return b"$fake$" + password if setting.startswith(b"$fake$") else b"*0"


class Killed(BaseException):
    """The helper's process dying in a tool: no finally of it runs on the box."""


def _box(tmp_path, marker=True, **kw):
    """A pretend box: its tools, its marker (root's here = this test's uid), the ops."""
    d = tmp_path / "owner"
    d.mkdir(mode=0o700)
    if marker:
        (d / "pending").write_text("")
        (d / "pending").chmod(0o600)
    tools = FakeTools(str(tmp_path / "home/teaport"), **kw)
    (tmp_path / "home").mkdir()
    ops = login_apply.Ops(tools, home=tools.home, crypt=fake_crypt)
    return tools, ops, login_apply.Marker(str(d / "pending"), owner=os.getuid())


@pytest.mark.parametrize("req, why", [
    ({"password": "short-one"}, login_apply.SHORT),
    ({"password": "x" * 257}, login_apply.LONG),
    ({"password": "パスワード" * 18}, login_apply.LONG),        # 90 characters, 270 bytes
    ({"password": "\U0001F511" * 65}, login_apply.LONG),       # 65 characters, 260 bytes
    ({"password": 123456789012}, login_apply.REFUSED),
    ({}, login_apply.REFUSED),
    ({"password": "line-one-password\nroot:x"}, login_apply.CHARACTER),
    ({"password": "nul-in-the\x00-middle"}, login_apply.CHARACTER),
    ({"password": "zero​width-password"}, login_apply.CHARACTER),
    ({"password": "direction‮mark-password"}, login_apply.CHARACTER),
    ({"password": "lone-surrogate-\ud800-pw"}, login_apply.CHARACTER),
])
def test_a_password_the_helper_does_not_set_is_refused_before_any_account_changes(tmp_path, req, why):
    tools, ops, marker = _box(tmp_path)
    with pytest.raises(login_apply.Refused) as e:
        login_apply.handle(ops, marker, "create", req)
    assert e.value.why == why
    assert not tools.changes() and marker.present()


def test_a_long_password_with_spaces_and_any_script_is_fine():
    assert login_apply.check_password("ein langes Passwort für mich") == "ein langes Passwort für mich"
    assert login_apply.check_password("パスワードはこれです、長い") == "パスワードはこれです、長い"
    # The maximum is in UTF-8 bytes, as PAM counts.
    assert login_apply.check_password("x" * 256)
    assert login_apply.check_password("パスワード" * 17)               # 255 bytes
    assert login_apply.check_password("\U0001F511" * 64)               # 256 bytes


def test_without_the_marker_nothing_is_offered_and_nothing_is_made(tmp_path):
    tools, ops, marker = _box(tmp_path, marker=False)
    assert login_apply.handle(ops, marker, "status", {}) == {"state": login_apply.NOT_OFFERED}
    with pytest.raises(login_apply.Refused) as e:
        login_apply.handle(ops, marker, "create", {"password": GOOD})
    assert e.value.why == login_apply.NOT_OFFERED and not tools.changes()


def _no_marker_with(tmp_path, change):
    tools, ops, marker = _box(tmp_path)
    change(pathlib.Path(marker.path))
    assert not marker.present()
    with pytest.raises(login_apply.Refused):
        login_apply.handle(ops, marker, "create", {"password": GOOD})
    assert not tools.changes()


@pytest.mark.parametrize("change", [
    lambda p: p.parent.chmod(0o770),            # a directory its group can write
    lambda p: p.parent.chmod(0o757),            # or anyone
    lambda p: p.chmod(0o620),                   # a marker its group could have written
    lambda p: (p.unlink(), p.symlink_to(p.parent / "elsewhere"), (p.parent / "elsewhere").write_text("")),
    lambda p: (p.unlink(), p.mkdir()),          # not a file
])
def test_a_marker_the_run_user_could_have_made_is_no_marker(tmp_path, change):
    _no_marker_with(tmp_path, change)


def test_a_marker_that_is_not_roots_is_no_marker(tmp_path):
    tools, ops, marker = _box(tmp_path)
    assert marker.present()
    assert not login_apply.Marker(marker.path, owner=os.getuid() + 1).present()
    assert login_apply.Marker().path == login_apply.PENDING_PATH and login_apply.Marker().owner == 0


def test_the_marker_lives_outside_everything_the_run_user_can_write():
    path = login_apply.PENDING_PATH
    assert not path.startswith(("/etc/teaport", "/var/lib/teaport/", "/run/", "/tmp/", "/home/"))
    assert path.startswith("/var/lib/teaport-owner/")


def test_a_create_makes_the_admin_account_once(tmp_path):
    tools, ops, marker = _box(tmp_path)
    assert login_apply.handle(ops, marker, "status", {}) == {"state": login_apply.PENDING}
    assert login_apply.handle(ops, marker, "create", {"password": GOOD}) == {"ok": True, "username": "teaport"}
    useradd = next(c for c in tools.calls if c[0] == "useradd")
    assert useradd[-1] == "teaport"
    assert useradd[useradd.index("--home-dir") + 1] == tools.home and "--create-home" in useradd
    assert useradd[useradd.index("--shell") + 1] == "/bin/bash"
    assert useradd[useradd.index("--groups") + 1] == "sudo"
    assert tools.stdins == [f"teaport:{GOOD}\n".encode()]       # chpasswd's stdin, only
    assert tools.users["teaport"] == GOOD and not marker.present()
    assert login_apply.handle(ops, marker, "status", {}) == {"state": login_apply.CREATED}
    with pytest.raises(login_apply.Refused) as e:                # once
        login_apply.handle(ops, marker, "create", {"password": "another-password-1"})
    assert e.value.why == login_apply.EXISTS and tools.users["teaport"] == GOOD
    assert not any(GOOD in " ".join(c) for c in tools.calls)    # never on a command line


def test_a_login_made_first_by_someone_else_is_reported_as_existing(tmp_path):
    # The known window: whoever creates first gets it (the marker goes with it); the
    # owner is told it exists.
    tools, ops, marker = _box(tmp_path, marker=False, users=["teaport"])
    assert login_apply.handle(ops, marker, "status", {}) == {"state": login_apply.CREATED}
    with pytest.raises(login_apply.Refused) as e:
        login_apply.handle(ops, marker, "create", {"password": GOOD})
    assert e.value.why == login_apply.EXISTS and not tools.changes()


def test_the_login_is_never_the_run_users_account(tmp_path):
    tools, ops, marker = _box(tmp_path, run_user="teaport")
    with pytest.raises(login_apply.Refused, match="the brain runs as teaport"):
        login_apply.handle(ops, marker, "create", {"password": GOOD})
    assert not tools.changes() and marker.present()


@pytest.mark.parametrize("make", [
    lambda home: (os.makedirs(home), pathlib.Path(home, "notes.txt").write_text("someone's file")),
    lambda home: pathlib.Path(home).write_text("a file"),
    lambda home: os.symlink("/etc", home),
])
def test_a_home_left_without_its_account_is_refused_by_status_and_create(tmp_path, make):
    # A plain userdel, or an undo cut short, leaves it; the undo removes a home directory,
    # so one that was there first is not the helper's. Refused by status too, with its own
    # code: no page offers a step that every create would refuse.
    tools, ops, marker = _box(tmp_path)
    make(tools.home)
    for verb, req in (("status", {}), ("create", {"password": GOOD})):
        with pytest.raises(login_apply.Refused, match="already there") as e:
            login_apply.handle(ops, marker, verb, req)
        assert e.value.why == login_apply.HOME
    assert not tools.changes() and os.path.lexists(tools.home) and marker.present()
    assert owner_login.Login(ops=ops, marker=marker).state() == owner_login.NOT_OFFERED


@pytest.mark.parametrize("fail", ["useradd", "useradd-half", "chpasswd"])
def test_a_step_that_fails_undoes_the_ones_before_it(tmp_path, fail):
    tools, ops, marker = _box(tmp_path, fail=[fail])
    assert login_apply.handle(ops, marker, "create", {"password": GOOD}) == {"ok": False, "why": login_apply.FAILED}
    assert "teaport" not in tools.users and not os.path.exists(tools.home)
    assert marker.present()                                     # still pending: try again
    assert login_apply.handle(ops, marker, "status", {}) == {"state": login_apply.PENDING}
    if fail != "useradd":
        assert ["userdel", "--remove", "teaport"] in tools.calls


def test_an_account_a_killed_create_left_is_pending_and_the_next_create_finishes_it(tmp_path):
    # Killed between useradd and chpasswd (SIGKILL, a power cut): no undo ran, so the
    # account is there with no password, and the marker too.
    tools, ops, marker = _box(tmp_path, killed="chpasswd")
    with pytest.raises(Killed):
        login_apply.handle(login_apply.Ops(_no_undo(tools), home=tools.home), marker, "create", {"password": GOOD})
    assert tools.users["teaport"] == "" and marker.present()
    assert login_apply.handle(ops, marker, "status", {}) == {"state": login_apply.PENDING}
    tools.killed = None
    assert login_apply.handle(ops, marker, "create", {"password": GOOD}) == {"ok": True, "username": "teaport"}
    assert tools.users["teaport"] == GOOD and "sudo" in tools.groups["teaport"] and not marker.present()
    usermod = next(c for c in tools.calls if c[0] == "usermod")
    assert usermod == ["usermod", "--append", "--groups", "sudo", "--shell", "/bin/bash", "teaport"]
    assert login_apply.handle(ops, marker, "status", {}) == {"state": login_apply.CREATED}


def _no_undo(tools):
    """The tools as a killed process sees them: its finally, the undo, never runs."""
    def run(argv, stdin=None):
        if argv[0] == "userdel":   # the in-process finally's undo: on the box it never ran
            return 0, "", ""
        return tools(argv, stdin)
    return run


@pytest.mark.parametrize("defs, mode", [
    ("UMASK\t\t022\nHOME_MODE\t0750\n", 0o750),     # Ubuntu's own
    ("UMASK 027\n", 0o750),
    ("UMASK 077\n", 0o700),
    ("# nothing set\n", 0o750),
    (None, 0o750),                                     # no login.defs at all
])
def test_an_unfinished_account_without_its_home_gets_one_as_useradd_makes_it(tmp_path, defs, mode):
    tools, _, marker = _box(tmp_path, users=["teaport"])  # a create killed inside useradd
    login_defs = tmp_path / "login.defs"
    if defs is not None:
        login_defs.write_text(defs)
    ops = login_apply.Ops(tools, home=tools.home, login_defs=str(login_defs))
    assert login_apply.handle(ops, marker, "create", {"password": GOOD})["ok"] is True
    helper = next(c for c in tools.calls if c[0] == "mkhomedir_helper")
    assert helper == ["mkhomedir_helper", "teaport", f"{0o777 & ~mode:04o}"]
    st = os.stat(tools.home)
    assert oct(st.st_mode & 0o777) == oct(mode) and st.st_uid == os.getuid()
    assert (pathlib.Path(tools.home) / ".profile").exists() and not marker.present()


def test_an_unfinished_account_keeps_a_home_it_already_has(tmp_path):
    tools, ops, marker = _box(tmp_path, users=["teaport"])
    os.makedirs(tools.home)
    (pathlib.Path(tools.home) / "notes.txt").write_text("kept")
    assert login_apply.handle(ops, marker, "create", {"password": GOOD})["ok"] is True
    assert not any(c[0] == "mkhomedir_helper" for c in tools.calls)
    assert (pathlib.Path(tools.home) / "notes.txt").read_text() == "kept"


def _taken(tools, ops, marker):
    """With the marker there, an account that is not plainly our leftover is a login: the
    owner is told so, and nothing about it changes."""
    assert login_apply.handle(ops, marker, "status", {}) == {"state": login_apply.CREATED}
    with pytest.raises(login_apply.Refused, match="already has a login") as e:
        login_apply.handle(ops, marker, "create", {"password": GOOD})
    assert e.value.why == login_apply.EXISTS
    assert not tools.changes() and marker.present()


def test_a_leftover_is_one_only_while_no_password_was_ever_set(tmp_path):
    # A create cut short after chpasswd (the attacker's own password in it) is a login.
    tools, ops, marker = _box(tmp_path, users=["teaport"])
    tools.users["teaport"] = "an-attackers-password"
    _taken(tools, ops, marker)


@pytest.mark.parametrize("field", ["", "!", "!!", "*", "!*"])
def test_every_never_set_password_field_is_a_leftover(tmp_path, field):
    tools, _, marker = _box(tmp_path, users=["teaport"])
    real = tools.__call__

    def shadow(argv, stdin=None):
        if argv[:2] == ["getent", "shadow"]:
            return 0, f"teaport:{field}:20000:0:99999:7:::\n", ""
        return real(argv, stdin)
    ops = login_apply.Ops(shadow, home=tools.home)
    assert login_apply.handle(ops, marker, "status", {}) == {"state": login_apply.PENDING}


@pytest.mark.parametrize("field", ["!$y$j9T$fakehash", "$y$j9T$fakehash", "!$6$salt$hash"])
def test_a_locked_password_with_a_hash_behind_it_is_a_login(tmp_path, field):
    tools, _, marker = _box(tmp_path, users=["teaport"])
    real = tools.__call__

    def shadow(argv, stdin=None):
        if argv[:2] == ["getent", "shadow"]:
            return 0, f"teaport:{field}:20000:0:99999:7:::\n", ""
        return real(argv, stdin)
    _taken(tools, login_apply.Ops(shadow, home=tools.home), marker)


def test_a_shadow_that_cannot_be_read_is_not_a_leftover(tmp_path):
    tools, _, marker = _box(tmp_path, users=["teaport"])
    real = tools.__call__

    def no_shadow(argv, stdin=None):
        return (2, "", "") if argv[:2] == ["getent", "shadow"] else real(argv, stdin)
    _taken(tools, login_apply.Ops(no_shadow, home=tools.home), marker)


def test_an_account_with_another_gecos_is_a_login(tmp_path):
    tools, ops, marker = _box(tmp_path, users=["teaport"])
    tools.gecos["teaport"] = "Someone else"
    _taken(tools, ops, marker)


@pytest.mark.parametrize("make", [
    lambda home: pathlib.Path(home).write_text("a file"),
    lambda home: os.symlink("/etc", home),
    lambda home: (os.makedirs(os.path.join(home, ".ssh")),
                  pathlib.Path(home, ".ssh/authorized_keys").write_text("ssh-ed25519 AAAA planted")),
    lambda home: (os.makedirs(home), os.symlink("/tmp", os.path.join(home, ".ssh"))),
])
def test_an_account_whose_home_is_not_a_clean_one_of_its_own_is_a_login(tmp_path, make):
    tools, ops, marker = _box(tmp_path, users=["teaport"])
    make(tools.home)
    _taken(tools, ops, marker)


def test_a_home_directory_owned_by_someone_else_is_a_login(tmp_path):
    tools, _, marker = _box(tmp_path, users=["teaport"])
    os.makedirs(tools.home)
    real = tools.__call__

    def other_uid(argv, stdin=None):   # the account's uid is not the directory's owner
        rc, out, err = real(argv, stdin)
        return (rc, out.replace(f":{os.getuid()}:", f":{os.getuid() + 1}:", 1), err) if argv[:2] == ["getent", "passwd"] else (rc, out, err)
    _taken(tools, login_apply.Ops(other_uid, home=tools.home), marker)


def test_a_teaport_group_without_the_account_is_refused_with_its_reason(tmp_path):
    # useradd --user-group cannot make the login's own group: it would fail forever.
    tools, ops, marker = _box(tmp_path)
    tools.system_groups.add("teaport")
    for verb, req in (("status", {}), ("create", {"password": GOOD})):
        with pytest.raises(login_apply.Refused, match="a teaport group already exists") as e:
            login_apply.handle(ops, marker, verb, req)
        assert e.value.why == login_apply.GROUP
    assert not tools.changes() and marker.present()
    assert owner_login.Login(ops=ops, marker=marker).state() == owner_login.NOT_OFFERED


def test_the_longest_paths_make_the_counted_tool_calls(tmp_path):
    # A new account whose chpasswd fails (then undone), and a leftover with no home.
    tools, ops, marker = _box(tmp_path, fail=["chpasswd"])
    login_apply.handle(ops, marker, "create", {"password": GOOD})
    assert len(tools.calls) == login_apply.MAX_TOOL_CALLS, tools.calls
    (tmp_path / "b").mkdir()
    tools, ops, marker = _box(tmp_path / "b", users=["teaport"])
    assert login_apply.handle(ops, marker, "create", {"password": GOOD})["ok"] is True
    assert len(tools.calls) == login_apply.MAX_TOOL_CALLS, tools.calls


def test_without_mkhomedir_helper_the_finish_fails_and_stays_pending(tmp_path):
    tools, ops, marker = _box(tmp_path, users=["teaport"], fail=["mkhomedir_helper"])
    assert login_apply.handle(ops, marker, "create", {"password": GOOD}) == {"ok": False, "why": login_apply.FAILED}
    assert tools.users["teaport"] == "" and marker.present()
    # And a tool that is not there at all is a failed step, not an error.
    assert login_apply.run_tool(["/nonexistent/mkhomedir_helper"])[0] == 127


def test_the_package_needs_mkhomedir_helper():
    assert "  - libpam-modules-bin\n" in (ROOT / "packaging/nfpm.yaml").read_text()


def test_an_unfinished_account_that_cannot_be_finished_stays_pending(tmp_path):
    tools, ops, marker = _box(tmp_path, users=["teaport"], fail=["usermod"])
    assert login_apply.handle(ops, marker, "create", {"password": GOOD}) == {"ok": False, "why": login_apply.FAILED}
    assert "teaport" in tools.users and marker.present()        # not undone: not this run's
    assert not any(c[0] == "userdel" for c in tools.calls)
    tools.fail.clear()
    assert login_apply.handle(ops, marker, "create", {"password": GOOD})["ok"] is True


def test_an_undo_that_fails_never_hides_the_result_and_a_retry_finishes(tmp_path):
    tools, ops, marker = _box(tmp_path, fail=["chpasswd", "userdel"])
    assert login_apply.handle(ops, marker, "create", {"password": GOOD}) == {"ok": False, "why": login_apply.FAILED}
    assert tools.users["teaport"] == "" and marker.present()    # left unfinished, pending
    assert login_apply.handle(ops, marker, "status", {}) == {"state": login_apply.PENDING}
    tools.fail.clear()
    assert login_apply.handle(ops, marker, "create", {"password": GOOD})["ok"] is True
    assert tools.users["teaport"] == GOOD


def test_the_undo_needs_no_lookup(tmp_path):
    # A getent that stops answering after useradd must not turn the result into an error.
    tools, ops, marker = _box(tmp_path, fail=["chpasswd"])
    real = tools.__call__

    def flaky(argv, stdin=None):
        if argv[0] == "getent" and "teaport" in tools.users:
            return 1, "", "getent: nss down"
        return real(argv, stdin)
    ops = login_apply.Ops(flaky, home=tools.home)
    assert login_apply.handle(ops, marker, "create", {"password": GOOD}) == {"ok": False, "why": login_apply.FAILED}
    assert "teaport" not in tools.users


def test_a_marker_that_cannot_be_removed_undoes_the_login(tmp_path, monkeypatch):
    # Left behind, it would open the gate again for whoever later removes the account.
    tools, ops, marker = _box(tmp_path)

    def stuck():
        raise PermissionError("read-only")
    monkeypatch.setattr(marker, "remove", stuck)
    with pytest.raises(PermissionError):
        login_apply.handle(ops, marker, "create", {"password": GOOD})
    assert "teaport" not in tools.users and ["userdel", "--remove", "teaport"] in tools.calls


@pytest.mark.parametrize("verb, req", [("bogus", {}), ("create", ["not", "an", "object"])])
def test_anything_else_is_refused(tmp_path, verb, req):
    tools, ops, marker = _box(tmp_path)
    with pytest.raises(login_apply.Refused):
        login_apply.handle(ops, marker, verb, req)
    assert not tools.changes()


# ------------------------------------------------------------------ main


def _main(monkeypatch, capsys, verb, stdin, ops=None, marker=None, euid=0):
    """main() as sudo runs it, on a pretend box; (exit, reply, stderr, the masks set)."""
    masks = []
    monkeypatch.setattr(login_apply.os, "geteuid", lambda: euid)
    monkeypatch.setattr(login_apply.sys, "stdin", io.StringIO(stdin))
    monkeypatch.setattr(login_apply.signal, "pthread_sigmask", lambda how, sigs: masks.append((how, set(sigs))))
    monkeypatch.setattr(login_apply, "_harden", lambda: masks.append("hardened"))
    monkeypatch.setattr(login_apply, "_lock", lambda: 0)
    monkeypatch.setattr(login_apply, "_detached", lambda work: work())   # no fork in pytest
    if ops is not None:
        monkeypatch.setattr(login_apply, "Ops", lambda: ops)
        monkeypatch.setattr(login_apply, "Marker", lambda: marker)
    rc = login_apply.main([verb] if isinstance(verb, str) else verb)
    out = capsys.readouterr()
    return rc, json.loads(out.out), out.err, masks


def test_main_refuses_without_root_and_reads_its_request_from_stdin(monkeypatch, capsys):
    rc, reply, _, _ = _main(monkeypatch, capsys, "status", "{}", euid=1000)
    assert rc == 2 and "root" in reply["refused"]
    for stdin, why in (("x" * (login_apply.MAX_REQUEST + 1), "too long"), ("{nope", "not JSON")):
        rc, reply, _, _ = _main(monkeypatch, capsys, "create", stdin)
        assert rc == 2 and why in reply["refused"]
    rc, reply, _, _ = _main(monkeypatch, capsys, ["create", GOOD], "{}")
    assert rc == 2 and "usage" in reply["refused"]


def test_main_creates_with_every_signal_held_off_and_no_core(monkeypatch, capsys, tmp_path):
    tools, ops, marker = _box(tmp_path)
    rc, reply, err, masks = _main(monkeypatch, capsys, "create", json.dumps({"password": GOOD}), ops, marker)
    assert rc == 0 and reply == {"ok": True, "username": "teaport"} and err == ""
    sig = login_apply.signal
    assert masks == [(sig.SIG_BLOCK, set(sig.valid_signals())), "hardened"]
    # What sudo passes on, which the run user can send from another process group.
    assert {sig.SIGTERM, sig.SIGINT, sig.SIGHUP, sig.SIGUSR1, sig.SIGUSR2, sig.SIGALRM,
            sig.SIGQUIT} <= masks[0][1]
    rc, reply, _, _ = _main(monkeypatch, capsys, "create", json.dumps({"password": GOOD}), ops, marker)
    assert rc == 2 and reply["why"] == login_apply.EXISTS


def test_the_password_reaches_no_reply_and_no_output_however_it_fails(monkeypatch, capsys, tmp_path):
    # A chpasswd that echoes it, then an error nobody expected whose text quotes it.
    tools, ops, marker = _box(tmp_path, fail=["chpasswd"], noisy=True)
    rc, reply, err, _ = _main(monkeypatch, capsys, "create", json.dumps({"password": GOOD}), ops, marker)
    assert rc == 0 and reply == {"ok": False, "why": login_apply.FAILED}
    assert GOOD not in json.dumps(reply) + err

    def blows_up(ops_, marker_, verb, req):
        raise ValueError(f"cannot handle {req['password']}")
    monkeypatch.setattr(login_apply, "handle", blows_up)
    rc, reply, err, _ = _main(monkeypatch, capsys, "create", json.dumps({"password": GOOD}), ops, marker)
    assert rc == 1 and reply == {"ok": False, "why": login_apply.FAILED}
    assert err == "login_apply: ValueError\n" and GOOD not in json.dumps(reply)
    # Not UTF-8: the decoder's error would quote a byte of it.
    monkeypatch.setattr(login_apply.sys, "stdin", io.TextIOWrapper(io.BytesIO(b'{"password": "\xff\xfe"}'), encoding="utf-8"))
    monkeypatch.setattr(login_apply.os, "geteuid", lambda: 0)
    assert login_apply.main(["create"]) == 1
    assert capsys.readouterr().err == "login_apply: UnicodeDecodeError\n"


def test_one_create_at_a_time(tmp_path):
    # Two at once would each find no user, and the second's undo would remove the first's;
    # a change holds it too, so wrong current passwords are tried one at a time (#508).
    path = str(tmp_path / "run/lock")
    held = login_apply._lock(path)
    try:
        with pytest.raises(login_apply.Refused, match="another create or change") as e:
            login_apply._lock(path)
        assert e.value.why == login_apply.BUSY     # under way, not failed
    finally:
        os.close(held)
    os.close(login_apply._lock(path))
    assert oct(os.stat(path).st_mode & 0o777) == oct(0o600)
    assert oct(os.stat(os.path.dirname(path)).st_mode & 0o777) == oct(0o700)


def test_the_real_tools_get_a_path_of_their_own_and_the_password_as_bytes(monkeypatch):
    seen = {}

    def run(argv, input, capture_output, timeout, env):
        seen.update(argv=argv, input=input, env=env)

        class P:
            returncode, stdout, stderr = 0, b"", b""
        return P()
    monkeypatch.setattr(login_apply.subprocess, "run", run)
    assert login_apply.Ops().chpasswd(GOOD) is True
    assert seen["argv"] == ["chpasswd"] and seen["input"] == f"teaport:{GOOD}\n".encode()
    assert seen["env"] == {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}


# A real helper process, as sudo runs it, and what the run user can do to it while it is
# between useradd and chpasswd: send it what sudo passes on, or have sudo end it (SIGALRM
# to sudo: HUP, TERM, then SIGKILL to its process group). The tools keep their state in a
# file: the work happens in a child of the process that started.
_REAL = """
import json, os, resource, signal, sys, time
from teaport_brain import login_apply
import test_login_apply as t
home, pending, state, mode = sys.argv[1:5]
Ops, Marker = login_apply.Ops, login_apply.Marker
tools = t.FakeTools(home)
real = tools.__call__
def run(argv, stdin=None):
    if argv[0] == "chpasswd":
        if mode == "signals":   # everything sudo passes on, to whoever does the work
            for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGUSR1,
                      signal.SIGUSR2, signal.SIGALRM, signal.SIGQUIT):
                os.kill(os.getpid(), s)
        else:                   # sudo ends its command: its whole process group, killed
            os.killpg(os.getpgid(os.getppid()), signal.SIGKILL)
            time.sleep(0.5)
    out = real(argv, stdin)
    with open(state, "w") as f:
        json.dump({"users": tools.users, "pgid_differs": os.getpgid(0) != os.getpgid(os.getppid())
                   if mode == "signals" else True}, f)
    return out
os.makedirs(os.path.dirname(pending), mode=0o700)
open(pending, "w").close()
os.chmod(os.path.dirname(pending), 0o700)   # root's alone (the umask may say otherwise)
os.chmod(pending, 0o600)
os.geteuid = lambda: 0
login_apply.Ops = lambda: Ops(run, home=home)
login_apply.Marker = lambda: Marker(pending, owner=os.getuid())
login_apply._lock = lambda: 0
rc = login_apply.main(["create"])
dumpable = __import__("ctypes").CDLL(None).prctl(3, 0, 0, 0, 0)   # PR_GET_DUMPABLE
print(json.dumps({"rc": rc, "core": resource.getrlimit(resource.RLIMIT_CORE), "dumpable": dumpable}))
"""


def _real_helper(tmp_path, mode):
    import subprocess
    import sys
    script = tmp_path / "real.py"
    script.write_text(_REAL)
    (tmp_path / "home").mkdir()
    pending, state = tmp_path / "owner" / "pending", tmp_path / "state.json"
    p = subprocess.run([sys.executable, str(script), str(tmp_path / "home/teaport"), str(pending), str(state), mode],
                       input=json.dumps({"password": GOOD}), capture_output=True, text=True, timeout=60,
                       start_new_session=True,   # its process group is not pytest's
                       env={**os.environ, "PYTHONPATH": f"{ROOT / 'brain'}:{ROOT / 'brain/tests'}"})
    return p, pending, state


def test_a_real_helper_signalled_between_the_steps_finishes_and_dumps_no_core(tmp_path):
    p, pending, state = _real_helper(tmp_path, "signals")
    assert p.returncode == 0, p.stderr
    lines = p.stdout.strip().splitlines()
    assert json.loads(lines[0]) == {"ok": True, "username": "teaport"}      # the reply, relayed
    assert json.loads(lines[-1]) == {"rc": 0, "core": [0, 0], "dumpable": 0}
    done = json.loads(state.read_text())
    assert done["users"] == {"teaport": GOOD} and done["pgid_differs"] and not pending.exists()


def test_a_helper_that_sudo_kills_still_finishes_its_create(tmp_path):
    import time
    p, pending, state = _real_helper(tmp_path, "killed")
    assert p.returncode == -9 and p.stdout == ""          # the process sudo started: gone
    deadline = time.monotonic() + 15
    while pending.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    # The detached child went on: the password is set and the marker gone, all of it.
    assert not pending.exists() and json.loads(state.read_text())["users"] == {"teaport": GOOD}


# ------------------------------------------------------------------ the run user's side


def _fake_sudo(tmp_path, reply, rc=0):
    tool = tmp_path / "sudo"
    tool.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" > {tmp_path}/argv\ncat > {tmp_path}/stdin\n'
                    f"printf '%s\\n' '{reply}'\nexit {rc}\n")
    tool.chmod(0o755)
    return f"{tmp_path}:{os.environ['PATH']}"


def test_through_sudo_the_password_goes_on_stdin_never_on_the_command_line(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", _fake_sudo(tmp_path, '{"ok": true, "username": "teaport"}'))
    assert owner_login.Login().create(S(GOOD), S(GOOD)) == (True, "")
    argv = (tmp_path / "argv").read_text().split()
    assert argv == ["-n", "/usr/bin/python3", "/usr/lib/teaport/login_apply.py", "create"], argv
    assert json.loads((tmp_path / "stdin").read_text()) == {"password": GOOD}
    # A refusal keeps its code; a helper that could not run, or said nothing, is a failure.
    monkeypatch.setenv("PATH", _fake_sudo(tmp_path, '{"refused": "this box already has a login", "why": "exists"}', rc=2))
    assert owner_login.Login().create(S(GOOD), S(GOOD)) == (False, owner_login.EXISTS)
    monkeypatch.setenv("PATH", _fake_sudo(tmp_path, '{"refused": "another login is being created", "why": "busy"}', rc=2))
    assert owner_login.Login().create(S(GOOD), S(GOOD)) == (False, owner_login.BUSY)
    assert owner_login.say(i18n.get("en"), owner_login.WHY[owner_login.BUSY]) == "Creating your login…"
    monkeypatch.setenv("PATH", _fake_sudo(tmp_path, "sudo: a password is required", rc=1))
    assert owner_login.Login().create(S(GOOD), S(GOOD)) == (False, login_apply.FAILED)
    assert owner_login.Login().state() == owner_login.NOT_OFFERED     # no line: nothing offered
    monkeypatch.setenv("PATH", _fake_sudo(tmp_path, '{"state": "pending"}'))
    assert owner_login.Login().pending() is True
    assert json.loads((tmp_path / "stdin").read_text()) == {}


def test_a_typo_costs_no_sudo(tmp_path, monkeypatch):
    asked = []
    login = owner_login.Login(helper=lambda verb, req: asked.append(verb) or {"ok": True})
    assert login.create(S(GOOD), S(GOOD + "x")) == (False, owner_login.MISMATCH)
    assert login.create(S("short-one"), S("short-one")) == (False, login_apply.SHORT)
    assert login.create(S("tab\tin-the-password"), S("tab\tin-the-password")) == (False, login_apply.CHARACTER)
    assert asked == []


def test_every_reason_has_words():
    codes = {login_apply.SHORT, login_apply.LONG, login_apply.CHARACTER, login_apply.EXISTS,
             login_apply.FAILED, login_apply.REFUSED, login_apply.NOT_OFFERED, login_apply.BUSY,
             login_apply.GROUP, login_apply.HOME, owner_login.MISMATCH}
    assert set(owner_login.WHY) == codes


# ------------------------------------------------------------------ change (#508)

NEW = "a-brand-new-passphrase"   # made up, as GOOD


def _created(tmp_path, **kw):
    """A box whose login was made (through create, as on a real one)."""
    tools, ops, marker = _box(tmp_path, **kw)
    assert login_apply.handle(ops, marker, "create", {"password": GOOD})["ok"] is True
    tools.calls.clear(), tools.stdins.clear()
    return tools, ops, marker


def test_a_change_with_the_current_password_sets_the_new_one(tmp_path):
    tools, ops, marker = _created(tmp_path)
    waits = []
    r = login_apply.change(ops, marker, {"current": GOOD, "password": NEW}, wait=waits.append)
    assert r == {"ok": True, "username": "teaport"} and tools.users["teaport"] == NEW
    assert waits == [] and tools.stdins == [f"teaport:{NEW}\n".encode()]
    # Within the caller's timeout (owner_login.HELPER_SECS): the most calls a change makes.
    assert len(tools.calls) <= login_apply.MAX_TOOL_CALLS
    # The current password went nowhere but crypt(): no command line, no stdin, no reply.
    assert GOOD not in json.dumps(tools.calls) and all(GOOD.encode() not in x for x in tools.stdins)
    assert GOOD not in json.dumps(r)


@pytest.mark.parametrize("current", ["not-the-password-at-all", GOOD + " ", "", None, 12,
                                     "lone-\ud800-surrogate", "nul\x00" + GOOD, "x" * 300])
def test_a_wrong_current_password_changes_nothing_and_costs_the_wait(tmp_path, current):
    tools, ops, marker = _created(tmp_path)
    waits = []
    r = login_apply.change(ops, marker, {"current": current, "password": NEW}, wait=waits.append)
    assert r == {"ok": False, "why": login_apply.WRONG}
    assert waits == [login_apply.WRONG_SECS] and tools.users["teaport"] == GOOD
    assert not tools.changes()


@pytest.mark.parametrize("password, why", [("short-one", login_apply.SHORT), ("x" * 257, login_apply.LONG),
                                           ("tab\tin-the-password", login_apply.CHARACTER), (None, login_apply.REFUSED)])
def test_a_new_password_the_helper_does_not_set_is_refused_before_anything(tmp_path, password, why):
    tools, ops, marker = _created(tmp_path)
    with pytest.raises(login_apply.Refused) as e:
        login_apply.handle(ops, marker, "change", {"current": GOOD, "password": password})
    assert e.value.why == why and tools.calls == []   # not even a lookup


@pytest.mark.parametrize("kw", [{}, {"marker": False}, {"users": ["teaport"]}],
                         ids=["pending", "no-login", "a-create-leftover"])
def test_there_is_nothing_to_change_before_the_login_exists(tmp_path, kw):
    tools, ops, marker = _box(tmp_path, **kw)
    with pytest.raises(login_apply.Refused) as e:
        login_apply.change(ops, marker, {"current": GOOD, "password": NEW}, wait=pytest.fail)
    assert e.value.why == login_apply.NOT_OFFERED and not tools.changes()


def test_a_locked_login_stays_locked(tmp_path):
    # No marker and an account with no usable hash ("!"): someone locked it; a new password
    # would unlock it, so the change is refused.
    tools, ops, marker = _box(tmp_path, marker=False, users=["teaport"])
    with pytest.raises(login_apply.Refused) as e:
        login_apply.change(ops, marker, {"current": GOOD, "password": NEW}, wait=pytest.fail)
    assert e.value.why == login_apply.LOCKED and not tools.changes()


def test_the_brain_running_as_the_login_changes_nothing(tmp_path):
    tools, ops, marker = _created(tmp_path)
    tools.run_user = "teaport"
    with pytest.raises(login_apply.Refused):
        login_apply.change(ops, marker, {"current": GOOD, "password": NEW}, wait=pytest.fail)
    assert tools.users["teaport"] == GOOD and not tools.changes()


def test_a_change_that_chpasswd_refuses_is_a_failure_that_quotes_nothing(tmp_path):
    tools, ops, marker = _created(tmp_path)
    tools.fail, tools.noisy = {"chpasswd"}, True
    r = login_apply.change(ops, marker, {"current": GOOD, "password": NEW}, wait=pytest.fail)
    assert r == {"ok": False, "why": login_apply.FAILED} and NEW not in json.dumps(r)


def test_change_is_a_verb_and_takes_the_lock(tmp_path, monkeypatch):
    tools, ops, marker = _created(tmp_path)
    monkeypatch.setattr(login_apply.time, "sleep", lambda s: None)
    assert login_apply.handle(ops, marker, "change", {"current": "wrong-password-here", "password": NEW}) == \
        {"ok": False, "why": login_apply.WRONG}
    locked = []
    monkeypatch.setattr(login_apply, "_lock", lambda: locked.append(True))
    monkeypatch.setattr(login_apply, "handle", lambda ops, marker, verb, req: {"ok": True})
    assert login_apply._serve("change", {}) == (0, {"ok": True}) and locked == [True]
    assert login_apply._serve("status", {}) == (0, {"ok": True}) and locked == [True]


def test_a_box_that_cannot_check_a_password_says_so_not_wrong(tmp_path):
    # No libcrypt to load: a failure of the box's, said as one (not "that isn't your
    # current password"), and no wait, since nothing was guessed.
    tools, ops, marker = _created(tmp_path)
    ops._crypt = lambda password, setting: None
    r = login_apply.change(ops, marker, {"current": GOOD, "password": NEW}, wait=pytest.fail)
    assert r == {"ok": False, "why": login_apply.FAILED} and tools.users["teaport"] == GOOD


def test_a_change_runs_detached_as_a_create_does(monkeypatch):
    # Out of reach of sudo's SIGKILL to its process group: the wait after a wrong password
    # and the chpasswd are never cut short.
    detached = []
    monkeypatch.setattr(login_apply.os, "geteuid", lambda: 0)
    monkeypatch.setattr(login_apply.signal, "pthread_sigmask", lambda how, mask: None)
    monkeypatch.setattr(login_apply, "_harden", lambda: None)
    monkeypatch.setattr(login_apply, "_detached", lambda work: detached.append(True) or (0, {"ok": True}))
    monkeypatch.setattr(login_apply, "_serve", lambda verb, req: (0, {"state": "created"}))
    monkeypatch.setattr(login_apply.sys, "stdin", io.StringIO("{}"))
    monkeypatch.setattr(login_apply.sys, "stdout", io.StringIO())
    for verb, want in (("change", [True]), ("create", [True, True]), ("status", [True, True])):
        assert login_apply.main([verb]) == 0 and detached == want, verb


def test_the_real_crypt_checks_a_real_shadow_hash():
    # libxcrypt, as on the box: SHA-512 (login.defs' ENCRYPT_METHOD) and yescrypt.
    for setting in (b"$6$madeupsalt$", b"$y$j9T$zjL7z8sKqcwm0bNgGpdNZ0$"):
        hashed = login_apply.libcrypt(GOOD.encode(), setting)
        assert hashed and hashed.startswith(setting[:3]), setting
        ops = login_apply.Ops()
        assert ops.verify(GOOD, hashed.decode()) is True
        assert ops.verify(GOOD + "x", hashed.decode()) is False
        assert ops.verify("", hashed.decode()) is False
    assert login_apply.Ops().verify(GOOD, "!") is False   # a setting crypt cannot use


# ------------------------------------------------------------------ packaging


def test_the_package_ships_the_helper_on_the_system_python():
    nfpm = (ROOT / "packaging/nfpm.yaml").read_text()
    assert ("  - src: brain/teaport_brain/login_apply.py\n    dst: /usr/lib/teaport/login_apply.py\n") in nfpm
    assert owner_login.HELPER == "/usr/lib/teaport/login_apply.py"
    # Standard library only: it runs on the system python, outside the venv.
    imports = set(re.findall(r"^(?:import|from) (\w+)", (ROOT / "brain/teaport_brain/login_apply.py").read_text(), re.M))
    assert imports <= {"ctypes", "fcntl", "hmac", "json", "os", "resource", "signal", "stat",
                       "subprocess", "sys", "time", "unicodedata"}, imports
    # compiled on the installed package, by the checks ci.yml and release-deb.yml share
    ci = (ROOT / ".github/actions/brain-deb-check/action.yml").read_text()
    assert "/usr/lib/teaport/login_apply.py" in ci
    assert "./.github/actions/brain-deb-check" in (ROOT / ".github/workflows/ci.yml").read_text()


def test_nothing_that_installs_or_updates_touches_the_marker():
    # The marker is provisioning's alone: no install, update, rollback or removal writes or
    # removes it (an update that did would reopen, or close, the owner's login), and dpkg
    # never owns it. The updater (#417) runs install.sh as root, and root_layout.py rebuilds
    # /var/lib/teaport -- a sibling, not the marker's directory.
    marker_dir = os.path.dirname(login_apply.PENDING_PATH)
    assert marker_dir != "/var/lib/teaport" and not marker_dir.startswith("/var/lib/teaport/")
    for rel in ("install.sh", "packaging/deb/update_apply.py", "packaging/install/root_layout.py",
                "packaging/deb/postinst", "packaging/deb/postrm", "packaging/deb/sudoers-sync",
                "packaging/nfpm.yaml", "cli/teaport"):
        assert "teaport-owner" not in (ROOT / rel).read_text(), rel
    # The rebuild names its own siblings only (<base>.new-*, <base>.pre-root-*).
    layout = (ROOT / "packaging/install/root_layout.py").read_text()
    assert 'base + ".new-"' in layout and 'base + ".pre-root-"' in layout


def test_the_caller_waits_for_a_whole_create():
    # Every account-tool call of the longest path (counted in the helper, and held to its
    # real paths by test_the_longest_paths_make_the_counted_tool_calls), each to its limit:
    # a caller that gave up first would not hear how it ended.
    assert owner_login.HELPER_SECS > login_apply.MAX_TOOL_CALLS * login_apply.TOOL_SECS


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
