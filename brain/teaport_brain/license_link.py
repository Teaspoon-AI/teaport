#
# teaport — the owner's acceptance put on the box's appliance key (#465): POST
# <API>/license/link, as root, behind sudo, and from teaport-license-owner.timer.
#
# The box's engine license key (/etc/teaport/license.json, #474) holds no personal data:
# the license server links it to its owner's acceptance instead, which the owner made at
# setup (license_accept.py). The link needs proof that the box itself asks, since the box's
# agent can read license.json: the link secret the license server returned with the key at
# the factory, which install.sh is to keep (teaport#475, I1) in
# /etc/teaport/license-link.secret, root's 0600 (the run user, the agent included, cannot
# read it). This helper sends it, with ids only:
#   - it takes no acceptance id, nor anything else (a request that names anything is
#     refused). It links the acceptance on the box's record (/var/lib/teaport/eula-accepted.json,
#     which only root writes: license_accept.py's, or install.sh's), the key in license.json
#     and the secret, all three read here;
#   - when the run user asks (through its sudoers line), only while setup is unfinished
#     (provisioning's marker, GATE_PATH, is there). Setup finishes when the link is made:
#     the marker goes. Not "while an owner's session from the setup page is open": the
#     session (settings_access.py) is signed with a key in brain.env, which the run user
#     reads, so the run user could make one, and no root helper can tell it from the
#     owner's. The owner's own login (`teaport`, in the sudo group) reaches it through sudo
#     with their password at any time, and root's own call (the timer) does: sudo sets
#     SUDO_UID itself, so the run user cannot pass for either;
#   - so a prompt-injected agent can at worst have the box linked to the acceptance on its
#     own record, the owner's, again: a link to the acceptance already linked changes
#     nothing (no request at all: LINKED_PATH says so), and the license server's answer for
#     one sent anyway is the same.
#
# Where: API, built in (license_accept.API), never the record's recorded_with: an older
# installer's receipt may be a file the run user could write, and the secret would go wherever
# it said. A record naming another server is not linked at all.
#
# A box without the secret file (installed before install.sh writes it, teaport#475) is
# logged and left as it is: nothing is sent, no refusal remembered, the record and the marker
# kept, so the timer links it once the secret is there. A box with no appliance key, or no
# recorded acceptance, has nothing to link. The license server's answers:
#   - linked: the link is recorded (LINKED_PATH) and the marker goes: setup is finished;
#   - the acceptance is no longer one it links (409 eula_changed: the license changed before
#     the link was made; 404 unknown_acceptance): the setup's record goes (the marker stays),
#     so the setup step is offered again and the owner accepts the current license;
#   - busy (409 conflict, 429, 5xx) or no answer: asked again, by the timer;
#   - any other refusal (the secret, the key): remembered for that acceptance, key and secret
#     (LINKED_PATH): root's own call does not ask again until one of them changes; the run
#     user or the owner may.
# Every link rotates the secret (the handover): the answer carries a new one, written here
# (write_secret: root's 0600, atomically) in place of the old, and shown to the license
# server at once with the same link (the confirm, answered with no new secret); only then
# is the link recorded and the marker gone. Until the confirm, the license server still
# takes the old secret, so a write that failed, or a confirm that was lost, is retried with
# whichever secret the box holds. After it, a copy of an older secret (a previous owner had
# root on the box) links nothing.
#
# Whoever links first wins: a copy of the secret, made by someone who had root on the box (a
# previous owner), can take the link, and rotates it away from the box. Nothing can tell the
# real box from such a copy, so a contest is made visible and recoverable (the owner's
# decision, 2026-11-28: support fixes a wrong link): a 403 bad_link_secret for a secret that
# linked before is LOST, said in status (the setup page, Settings, `teaport status`) and the
# journal, not remembered as a refusal. Support verifies the owner and sets a one-time
# recovery code as the key's secret (packaging/RELEASING.md); the owner types it on the box
# (`sudo python3 license_link.py link --recovery-code`, at a prompt), it links once, before
# it runs out, and the rotation that follows gives the box a fresh secret (a lost answer
# can be asked again with the code until the confirm, for at most a day). A secret that
# never linked, refused after an earlier try that never settled, is LOST too, its cause
# unknown (CAUSE_UNKNOWN): a handover answer lost, a key with no secret hash, a secret the
# factory wrote wrong; the box cannot tell which (an answer it got would have linked, and
# made the refusal a plain LOST). A run user that
# kills this helper mid-handover keeps the previous secret alive, which only the box (and
# root) holds: it gives a party without root nothing.
#
# One at a time with license_accept.py's sends (its lock, waited for at most LOCK_SECS, then
# BUSY): a replaced acceptance is never linked as the old one.
#
# Verbs (the only argument; the request is a JSON object on stdin, the reply one on stdout;
# a request this does not do gets {"refused": why, "why": code} and exit 2):
#   status  {state}: LINKED, UNLINKED, NO_SECRET, NO_KEY or NO_ACCEPTANCE;
#   link    {} -> {ok, linked, changed} or {ok: false, why}.
# The secret reaches the license server and nothing else: no reply, no log line, no error.
# Nothing here writes, renames or removes PROTECTED (the engine's license files, #474 F1).
#
# Run as the sudoers line (packaging/deb/sudoers-sync) names it:
#   /usr/bin/python3 /usr/lib/teaport/license_link.py <verb>
# the root-owned copy the teaport-brain package ships, on the SYSTEM python, never the
# venv's. Standard library only. Tests run it in-process (handle()) against a pretend
# license server and a temporary tree (Box).
#
import fcntl
import hashlib
import json
import os
import pwd
import re
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ORIGIN = "https://get.teaspoon.tech"   # license_accept.ORIGIN
API = ORIGIN + "/api"                  # license_accept.API
RECORD_PATH = "/var/lib/teaport/eula-accepted.json"
LINKED_PATH = "/var/lib/teaport/license-link.json"
GATE_PATH = "/var/lib/teaport-owner/license-pending"   # license_accept.GATE_PATH
LICENSE_PATH = "/etc/teaport/license.json"
SECRET_PATH = "/etc/teaport/license-link.secret"
# The engine's license files (teaport#474 F1): no root helper the run user reaches writes,
# renames or removes them, but for one write here: write_secret, the new link secret a link
# answers with (the handover). The one list: every other helper's copy must equal it (tests).
PROTECTED = ("/etc/teaport/license.json", "/etc/teaport/license-revocations.json",
             "/etc/teaport/license-link.secret")
BRAIN_UNIT = "teaport-brain.service"
MAX_REQUEST = 4096
NET_SECS = 20
# The secret as install.sh writes it: 32 bytes, base64url without padding (43 characters),
# then at most a newline.
SECRET = re.compile(r"[A-Za-z0-9_-]{43}\n?")
ACCEPTANCE_ID = re.compile(r"[A-Za-z0-9_-]{8,64}")
LICENSE_ID = re.compile(r"[A-Z0-9][A-Z0-9-]{3,39}")
TPDEV2 = re.compile(r"tpdev2-[0-9a-f]{32}")
SERVER_CODE = re.compile(r"[a-z_]{1,40}")
LINKED, UNLINKED, NO_SECRET, NO_KEY, NO_ACCEPTANCE, LOST, QUEUED = (
    "linked", "unlinked", "no_secret", "no_key", "no_acceptance", "lost", "queued")
# A lost link whose secret never linked on this box, refused after an earlier try that
# never settled: the box cannot tell why (the module comment). Shown as LOST (status), told
# apart in the reply and log, in neutral words: the link failed, ask support.
CAUSE_UNKNOWN = "cause_unknown"
QUEUE_NAME = "eula-queued.json"   # license_accept.QUEUE_PATH's
# A link's handover not yet settled: root's, written before the link, gone once it is
# confirmed or refused for good; teaport-license-owner.service runs while it is there.
HANDOVER_NAME = "license-handover"
HANDOVER_PATH = "/var/lib/teaport/" + HANDOVER_NAME
REFUSED, SETUP_DONE, UNREACHABLE, FAILED, OTHER_SERVER, ACCEPT_AGAIN = (
    "refused", "setup_done", "unreachable", "failed", "other_server", "accept_again")
# The license server's answers that mean the acceptance is no longer one it links: the setup
# step is offered again (the module comment).
STALE = {(409, "eula_changed"), (404, "unknown_acceptance")}
LOCK_NAME = ".eula-accept.lock"   # license_accept.LOCK_NAME
LOCK_SECS = 30                     # license_accept.LOCK_SECS
# A link and its confirm, and a retry of each: the handover (the module comment).
HANDOVERS = 4
BUSY = "busy"
TOOL_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}


class Refused(Exception):
    def __init__(self, text: str, why: str = REFUSED):
        super().__init__(text)
        self.why = why


def guard(path: str) -> str:
    """`path`, unless it is one of PROTECTED, by name or through a link (teaport#474 F1)."""
    if os.path.abspath(path) in PROTECTED or os.path.realpath(path) in PROTECTED:
        raise Refused(f"{path} is the engine's license, which this helper never writes")
    return path


class Marker:
    """Provisioning's marker (license_accept.Marker): there, and root's alone."""

    def __init__(self, path: str = GATE_PATH, owner: int = 0):
        self.path, self.owner = path, owner

    def _roots(self, st: os.stat_result, kind) -> bool:
        return kind(st.st_mode) and st.st_uid == self.owner and not st.st_mode & 0o022

    def present(self) -> bool:
        try:
            directory = os.lstat(os.path.dirname(self.path))
            marker = os.lstat(self.path)
        except FileNotFoundError:
            return False
        return self._roots(directory, stat.S_ISDIR) and self._roots(marker, stat.S_ISREG)

    def remove(self) -> None:
        guard(self.path)
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass


def _no_redirect():
    class Refuse(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    return urllib.request.build_opener(Refuse)


def post(url: str, body: dict) -> tuple[int, bytes]:
    """POST `body` as JSON to an https `url`: (status, the answer); 0 for no answer. No
    redirect is followed: one would take the secret wherever it said."""
    if not url.startswith("https://"):
        return 0, b""
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"content-type": "application/json",
                                          "user-agent": "teaport-license-link"})
    try:
        with _no_redirect().open(req, timeout=NET_SECS) as r:  # noqa: S310 -- https only
            return r.status, r.read(65536)
    except urllib.error.HTTPError as e:
        try:
            return e.code, e.read(65536)
        except OSError:
            return e.code, b""
    except (OSError, ValueError):
        return 0, b""


def run_user(run=subprocess.run) -> str:
    """The brain's User= (as sudoers-sync reads it): "" when it cannot be told."""
    try:
        p = run(["systemctl", "show", "-p", "User", "--value", BRAIN_UNIT],
                capture_output=True, text=True, timeout=10, env=TOOL_ENV)
        return p.stdout.strip() if p.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def uid_of(name: str) -> int | None:
    try:
        return pwd.getpwnam(name).pw_uid
    except (KeyError, TypeError):
        return None


class Box:
    """Where this helper reads and writes, who asks, and how it reaches the network (a
    test's own). `caller`: SUDO_UID as sudo set it (None: root's own call, the timer);
    `run_uid`: the brain's user's uid (None when it cannot be told)."""

    def __init__(self, record: str = RECORD_PATH, linked: str = LINKED_PATH,
                 gate: Marker | None = None, license_path: str = LICENSE_PATH,
                 secret: str = SECRET_PATH, net=post, caller: int | None = None,
                 run_uid=None, now=time.time, secret_owner: int = 0):
        self.record, self.linked, self.gate = record, linked, gate or Marker()
        self.license_path, self.secret, self.net, self.now = license_path, secret, net, now
        self.caller, self.secret_owner = caller, secret_owner
        self.recovery_prompt = _prompt   # main()'s for --recovery-code (a test's own)
        self._run_uid = run_uid

    def run_uid(self) -> int | None:
        if callable(self._run_uid):
            return self._run_uid()
        return self._run_uid

    def by_run_user(self) -> bool:
        """The request is the run user's (its sudoers line), or cannot be told from one
        (license_accept.Box.by_run_user's rule)."""
        if self.caller is None or self.caller == 0:
            return False
        run = self.run_uid()
        return run is None or self.caller == run

    @classmethod
    def real(cls) -> "Box":
        raw = os.environ.get("SUDO_UID")
        caller = int(raw) if raw and raw.isdigit() else None
        return cls(caller=caller, run_uid=lambda: uid_of(run_user()))


def _read_json(path: str, limit: int = 65536) -> dict | None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        with os.fdopen(fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                return None
            data = json.loads(f.read(limit + 1)[:limit])
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _handover(box: Box) -> str:
    """The marker of a handover not yet settled (HANDOVER_NAME, beside the record)."""
    return os.path.join(os.path.dirname(box.record), HANDOVER_NAME)


def write_secret(box: Box, secret: str) -> None:
    """The new link secret a link answered with (the handover), in place of the box's: root's
    alone (0600), whole or not at all (a temporary file beside it, synced, renamed, the
    directory synced). The one write of a PROTECTED file any helper the run user reaches
    makes, and only of what the license server answered over its own TLS to API: the run
    user names nothing in it. Never through write_file, whose guard() refuses it."""
    directory = os.path.dirname(box.secret)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".license-link.secret.")
    try:
        os.fchmod(fd, 0o600)
        if os.geteuid() == 0:
            os.fchown(fd, box.secret_owner, 0)
        with os.fdopen(fd, "wb") as f:
            f.write((secret + "\n").encode("ascii"))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, box.secret)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    dfd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def _remove(path: str) -> None:
    guard(path)
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def write_file(path: str, data: bytes, mode: int) -> None:
    """Whole or not at all, as license_accept.write_file."""
    guard(path)
    directory = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix="." + os.path.basename(path) + ".")
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ------------------------------------------------------------------ what there is to link

def acceptance(box: Box) -> tuple[str, str] | None:
    """(acceptance id, the license server it was recorded with) from the box's record: an
    acceptance's, not the factory's maker record; None when there is none. The server is
    whatever the record says: link() sends nothing unless it is API."""
    r = _read_json(box.record)
    if not r or r.get("method") == "factory":
        return None
    aid, api = r.get("acceptance_id"), r.get("recorded_with")
    if not (isinstance(aid, str) and ACCEPTANCE_ID.fullmatch(aid) and not aid.startswith("maker-")):
        return None
    return aid, api.rstrip("/") if isinstance(api, str) else ""


def appliance_key(box: Box) -> tuple[str, str] | None:
    """(license_id, device) of the box's appliance key, read only; None for no key, or one
    of another tier (a personal key's acceptance is the one it was issued under)."""
    doc = _read_json(box.license_path) or {}
    p = doc.get("payload") if isinstance(doc.get("payload"), dict) else {}
    lid, device = p.get("license_id"), p.get("device")
    if p.get("tier") != "appliance" or not (isinstance(lid, str) and LICENSE_ID.fullmatch(lid)) \
            or not (isinstance(device, str) and TPDEV2.fullmatch(device)):
        return None
    return lid, device


def link_secret(box: Box) -> str | None:
    """The secret, from a regular file of root's that nobody else can read or write; None
    when there is no file. Refused when it is there but not so (it may have been read), or
    not one."""
    try:
        fd = os.open(box.secret, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    except OSError:
        raise Refused(f"{box.secret} cannot be read", FAILED) from None
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != box.secret_owner or st.st_mode & 0o077:
            raise Refused(f"{box.secret} must be a file of root's, mode 0600", FAILED)
        data = f.read(64).decode("ascii", "replace")
    if not SECRET.fullmatch(data):
        raise Refused(f"{box.secret} is not a link secret", FAILED)
    return data.rstrip("\n")


def _fingerprint(aid: str, lid: str, secret: str) -> str:
    """What a remembered refusal was for: the acceptance, the key and the secret's hash."""
    return hashlib.sha256(f"{aid}\0{lid}\0{secret}".encode()).hexdigest()


def status(box: Box) -> dict:
    acc, key = acceptance(box), appliance_key(box)
    if not key:
        return {"state": NO_KEY}
    done = _read_json(box.linked) or {}
    if done.get("lost") is True and done.get("license_id") == key[0]:
        return {"state": LOST, "why": done.get("why") or LOST}
    if not acc:
        return {"state": NO_ACCEPTANCE}
    if not os.path.lexists(box.secret):
        return {"state": NO_SECRET}
    ok = done.get("acceptance_id") == acc[0] and done.get("license_id") == key[0] and done.get("linked") is True
    return {"state": LINKED if ok else UNLINKED}


def _allowed(box: Box) -> None:
    """The run user asks only while setup is unfinished (the module comment). Who asks is
    sudo's SUDO_UID: none is root's own call; one that is not the brain's user is another
    administrator's, who gave sudo a password. A brain's user that cannot be told counts as
    the caller's: refused unless setup is unfinished."""
    if box.caller is None or box.caller == 0:
        return
    run = box.run_uid()
    if (run is None or box.caller == run) and not box.gate.present():
        raise Refused("setup is finished on this box: its owner's acceptance is linked through it no more",
                      SETUP_DONE)


class _Busy(Exception):
    """The lock was held past LOCK_SECS."""


class _Locked:
    """license_accept's lock (the module comment): an flock on root's file beside the record."""

    def __init__(self, box: Box):
        self.path, self.fd = guard(os.path.join(os.path.dirname(box.record), LOCK_NAME)), None

    def __enter__(self):
        self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        deadline = time.monotonic() + LOCK_SECS
        while True:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    os.close(self.fd)
                    raise _Busy from None
                time.sleep(0.2)

    def __exit__(self, *exc):
        os.close(self.fd)


def link(box: Box, log=lambda line: sys.stderr.write(f"license_link: {line}\n"),
         recovery: str | None = None) -> dict:
    """The recorded acceptance on the box's key. `recovery`: a one-time recovery code support
    gave the box's verified owner (the module comment), presented in place of the secret;
    only an administrator's or root's (it was typed at their prompt, main)."""
    _allowed(box)
    if recovery is not None:
        if box.by_run_user():
            raise Refused("a recovery code is an administrator's: run it with sudo, as your login")
        if not (isinstance(recovery, str) and SECRET.fullmatch(recovery) and not recovery.endswith("\n")):
            raise Refused("that is not a recovery code: 43 letters, digits, - and _", FAILED)
    if not os.path.isdir(os.path.dirname(box.record)):
        return {"ok": True, "linked": False, "why": NO_ACCEPTANCE}
    try:
        with _Locked(box):
            return _link(box, log, recovery)
    except _Busy:
        # Held by a send or a link that takes its time: the next call (the timer's) links.
        return {"ok": False, "why": BUSY}


def _link(box: Box, log, recovery: str | None = None) -> dict:
    acc, key = acceptance(box), appliance_key(box)
    if not key:
        return {"ok": True, "linked": False, "why": NO_KEY}
    if not acc:
        return {"ok": True, "linked": False, "why": NO_ACCEPTANCE}
    if os.path.lexists(os.path.join(os.path.dirname(box.record), QUEUE_NAME)):
        # A newer acceptance waits to be sent (one in place of this record's): never link
        # the one it replaces. The timer sends it, then links it.
        return {"ok": True, "linked": False, "why": QUEUED}
    secret = recovery or link_secret(box)
    if secret is None:
        log(f"no link secret on this box ({box.secret}, written by install.sh since teaport#475): "
            "nothing is linked; Teaspoon AI links the owner by hand")
        return {"ok": True, "linked": False, "why": NO_SECRET}
    (aid, api), (lid, device) = acc, key
    if api != API:
        log("the box's record names another license server than this helper's: nothing is sent")
        return {"ok": False, "why": OTHER_SERVER}
    done = _read_json(box.linked) or {}
    if recovery is None and done.get("acceptance_id") == aid and done.get("license_id") == lid \
            and done.get("linked") is True:
        box.gate.remove()   # linked already: setup is finished, if a cut left the marker
        _remove(_handover(box))   # and the handover with it: a crash cannot keep the timer on
        return {"ok": True, "linked": True, "changed": False}
    # The secret has linked before (a link answered 200 for this key): a 403 for it now is a
    # lost link, not a refusal (the module comment).
    worked = done.get("license_id") == lid and done.get("worked") is True
    mark = _fingerprint(aid, lid, secret)
    if box.caller is None and recovery is None and mark in (done.get("refused_for"), done.get("lost_for")):
        return {"ok": False, "why": done.get("why") or (LOST if done.get("lost_for") == mark else REFUSED)}
    changed = False
    # A handover marker from an earlier try that never settled: if the secret is refused now,
    # something went wrong that only support can see (CAUSE_UNKNOWN), said as a failed link,
    # not as an ordinary refusal.
    unsettled = os.path.exists(_handover(box))
    # Until the handover settles (confirmed, or refused for good), the timer runs whatever
    # setup's state (teaport-license-owner.service's conditions): a confirm lost after setup,
    # or after an administrator's re-link, is sent again, before the license server lets the
    # previous secret go (link_secret_prev_expires).
    write_file(_handover(box), (json.dumps({"license_id": lid, "at": int(box.now())}) + "\n").encode(), 0o600)
    for _ in range(HANDOVERS):
        status_code, data = box.net(f"{API}/license/link",
                                    {"acceptance_id": aid, "license_id": lid, "device": device, "link_secret": secret})
        try:
            answer = json.loads(data) if status_code else {}
        except ValueError:
            answer = {}
        answer = answer if isinstance(answer, dict) else {}
        if not (status_code == 200 and answer.get("linked") is True):
            break
        changed = changed or answer.get("changed") is not False
        worked = True
        new = answer.get("link_secret")
        if new is None:
            # No new secret: the handover is confirmed (the one sent is the current one), so
            # the link is made and setup is finished.
            write_file(box.linked, (json.dumps({"acceptance_id": aid, "license_id": lid, "linked": True,
                                                "worked": True, "at": int(box.now())}) + "\n").encode(), 0o600)
            box.gate.remove()
            _remove(_handover(box))
            log("the owner's acceptance is linked to this box's license key"
                + ("" if changed else " (it was already)"))
            return {"ok": True, "linked": True, "changed": changed}
        # The handover (the module comment): the new secret written, then shown at once. A
        # write that fails leaves the old one, which the license server still takes.
        if not (isinstance(new, str) and SECRET.fullmatch(new) and not new.endswith("\n")):
            log("the license server answered a link secret that is not one: nothing written")
            return {"ok": False, "why": FAILED}
        write_secret(box, new)
        secret = new
        # The secret has linked: a later 403 for it is a lost link (said, not remembered as a
        # refusal), whatever comes of the confirm.
        write_file(box.linked, (json.dumps({"license_id": lid, "acceptance_id": aid, "worked": True,
                                            "at": int(box.now())}) + "\n").encode(), 0o600)
    else:
        log("the license server's handover did not settle: the timer asks again")
        return {"ok": False, "why": UNREACHABLE}
    code = answer.get("error") if isinstance(answer.get("error"), str) and SERVER_CODE.fullmatch(answer["error"]) else None
    if (status_code, code) in STALE:
        # Accepted again from the setup step: the setup's record goes, the marker stays. An
        # installer's receipt is the installer's to ask again for.
        rec = _read_json(box.record) or {}
        if rec.get("method") == "setup" and rec.get("acceptance_id") == aid:
            _remove(box.record)
        write_file(box.linked, (json.dumps({"license_id": lid, "worked": worked,
                                            "at": int(box.now())}) + "\n").encode(), 0o600)
        _remove(_handover(box))
        log(f"the license server no longer links this acceptance (HTTP {status_code}, {code}): "
            "the owner accepts the license again at setup")
        return {"ok": False, "why": ACCEPT_AGAIN}
    if status_code == 403 and code == "bad_link_secret" and (worked or unsettled) and recovery is None:
        # Another link was made with a copy of this box's secret (someone who had root on it),
        # and rotated it away from the box; or, a secret that never linked, a cause the box
        # cannot tell (CAUSE_UNKNOWN). Either way only support can put it right.
        why = LOST if worked else CAUSE_UNKNOWN
        write_file(box.linked, (json.dumps({"license_id": lid, "worked": worked, "lost": True, "lost_for": mark,
                                            "why": why, "at": int(box.now())}) + "\n").encode(), 0o600)
        _remove(_handover(box))
        log("license link lost: this box's secret no longer links its license key (someone linked it "
            "with a copy of the secret): contact Teaspoon AI support" if worked else
            "license link failed: this box's secret, which never linked, is refused after an earlier "
            "try that never settled (cause unknown): contact Teaspoon AI support")
        return {"ok": False, "why": why}
    if status_code in (400, 403, 404, 409) and code != "conflict":
        write_file(box.linked, (json.dumps({"license_id": lid, "worked": worked, "refused_for": mark,
                                            "why": code or REFUSED, "status": status_code,
                                            "at": int(box.now())}) + "\n").encode(), 0o600)
        _remove(_handover(box))
        log(f"the license server refused the link (HTTP {status_code}{', ' + code if code else ''})")
        return {"ok": False, "why": code or REFUSED}
    log(f"the license server could not be asked now (HTTP {status_code or 'none'}): the timer asks again")
    return {"ok": False, "why": UNREACHABLE}


def handle(box: Box, verb: str, req, recovery: str | None = None) -> dict:
    if not isinstance(req, dict):
        raise Refused("the request must be a JSON object")
    if verb not in ("status", "link"):
        raise Refused(f"unknown request {verb!r}")
    if req:
        # An acceptance id above all: this links the one on the box's record, never one given.
        raise Refused(f"{verb} takes nothing: not {', '.join(sorted(map(str, req)))}")
    return status(box) if verb == "status" else link(box, recovery=recovery)


def _prompt() -> str:
    import getpass
    return getpass.getpass("Recovery code from Teaspoon AI support: ")


def _reply(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def main(argv: list[str] | None = None, box: Box | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if box is None and os.geteuid() != 0:
        _reply({"refused": "run as root, through the sudoers line", "why": REFUSED})
        return 2
    recovering = argv == ["link", "--recovery-code"]
    if len(argv) != 1 and not recovering:
        _reply({"refused": "usage: license_link.py <verb> (nothing on stdin, or {}) | link --recovery-code",
                "why": REFUSED})
        return 2
    try:
        data = sys.stdin.read(MAX_REQUEST + 1) if not sys.stdin.isatty() else ""
        if len(data) > MAX_REQUEST:
            raise Refused("the request is too long")
        try:
            req = json.loads(data) if data.strip() else {}
        except ValueError:
            raise Refused("the request is not JSON") from None
        # The code is typed at a prompt on the terminal, never a command line (ps shows those)
        # nor stdin a caller could have filled.
        code = (box.recovery_prompt if box is not None else _prompt)() if recovering else None
        reply = handle(box or Box.real(), argv[0], req, recovery=code.strip() if code else None)
    except Refused as e:
        _reply({"refused": str(e), "why": e.why})
        return 2
    except Exception as e:  # noqa: BLE001 -- by its type alone: never the secret
        sys.stderr.write(f"license_link: {type(e).__name__}\n")
        _reply({"ok": False, "why": FAILED})
        return 1
    _reply(reply)
    return 0


if __name__ == "__main__":
    sys.exit(main())
