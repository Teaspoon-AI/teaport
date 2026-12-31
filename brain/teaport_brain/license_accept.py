#
# teaport — the owner's acceptance of the Teaport Engine License at setup (#465): the one
# way the run user can have the box record who accepted it. As root, behind sudo.
#
# A factory box ships with its engine installed under Teaspoon AI's maker record and its
# appliance key (#464, #474), and no one's acceptance of the license: its owner accepts it
# at setup, on the setup page (wifi_setup.py, offline) or in Settings (config_ui.py,
# online), both through owner_license.py. This helper records that acceptance, and nothing
# else. The run user is the agent's (#416, #418): it may ask, never decide. So:
#   - it takes the owner's email and nothing else that says who accepted: never an
#     acceptance id (a request that names one, or anything not listed below, is refused).
#     It makes POST <API>/accept itself and records the id the license server returns, so
#     the record can only ever name an acceptance made here, with the email the owner typed;
#   - for the run user, it works only while setup is unfinished: while provisioning's marker
#     (GATE_PATH, in the same root-only directory as the login's, login_apply.py) is there.
#     An acceptance recorded (RECORD_PATH) or queued (QUEUE_PATH) is replaced only by a
#     request that says so (replace: the page's "Not you? Accept again", shown with the
#     recorded email masked, status), only until the link is made (license_link.py removes
#     the marker then) and only while the owner's login is still to be made (the login's
#     marker, LOGIN_PENDING_PATH): the window an agent could accept first in, with any email,
#     is the login's, and the page shows the owner whose email is recorded, so they can take
#     it back (docs: security.md);
#   - an administrator (sudo with their password: SUDO_UID is not the run user's), or root,
#     may accept, and replace, at any time, after the link too: the owner holding the box
#     puts their own acceptance on it and links it (license_link.py), which is support's
#     re-link for a wrong link (the owner's decision, 2026-11-28): possession of the box
#     outranks any record. Only online then: no timer sends a queue after setup;
#   - the text the owner accepts is the one the page showed: the page names its SHA-256
#     (eula_sha256), and the helper refuses it unless it is the current license's, read
#     from the channel's manifest and checked against it (text).
# The record is install.sh's own receipt, /var/lib/teaport/eula-accepted.json (root's,
# 0600): a later `install.sh` or `teaport update` gets its download tokens with it, as from
# an acceptance made at the installer. Never the run user's $STATE: the record is what the
# link helper (license_link.py) puts on the box's license key, so the run user must not be
# able to write it. Beside it, the accepted text (EULA-v<version>.txt, 0644), as install.sh
# keeps it.
#
# Offline (the setup page has no internet: the box is not on the owner's network yet), the
# email waits in QUEUE_PATH, root's 0600, and this helper sends it itself when the box is
# next online. While setup is unfinished (the marker) and NetworkManager's own last word
# says offline (Box.quick: its cached connectivity, none, limited or portal; read at
# once, no check run), nothing
# here waits on the network: no manifest fetched, no POST tried -- each would only wait
# out NET_SECS on a setup network with no internet, and the page that waits would look
# frozen (#558). The license is then the one the page showed, by the SHA-256 it names: the
# installed manifest's, or a copy kept on the box (_shown). Queued, it is sent by `flush`,
# which teaport-license-owner.timer runs as root (OnBootSec, then every few minutes, only
# while a queue or the marker is there). A timer, not NetworkManager's
# dispatcher or the brain's own online watcher (first_boot.py): the watcher runs as the run
# user, and a dispatcher hook runs once per event while a POST can fail for a reason that
# lasts (the license server busy, a captive network): it needs a retry either way, and a
# timer is that retry, from boot, whatever brought the box online. A queued acceptance the
# server refuses for good (the license changed meanwhile: 409 eula_changed; or a request it
# does not take) is dropped, and the setup step is offered again; anything else stays queued.
#
# Where: the license server is API, built in, never the manifest's access.api nor a record's:
# the installed manifest and an older installer's receipt may be files the run user could
# write, and the email (and, through the link, the box's secret) would go wherever they said.
# A manifest naming any other server, or a text off its origin, is no license here.
#
# Which device: a factory box (/etc/appliance-id, the serial the station assigned) sends
# SHA-256 of "teaport-appliance:" and its serial, as the station's maker record does
# (docs/engine-license-data.md), so the owner's acceptance and the maker's match; any other
# box, SHA-256 of "teaport-device:" and its machine id, as install.sh sends. Which use:
# "personal", the one POST /api/accept takes without a license_id, and owner_use, what the
# owner says the box is for ("personal" or "business": the step asks; migrations/0006).
# Not "licensed" with the box's key's id: the license server cannot check that id, so it
# would be a link from an email to a key that anyone could claim; the box's key is linked
# to its owner only by the link, with the box's secret (licenses.acceptance_id). Method:
# "tty", as an acceptance read and made at the installer's prompt (the license server's
# acceptances.method takes tty or flag only, a CHECK that only a table rebuild could
# widen), and the installer field says where: "setup:" and the brain's revision. The box's
# own record says "setup".
#
# Verbs (the only argument; the request is a JSON object on stdin, the reply one on stdout;
# a request this does not do gets {"refused": why, "why": code} and exit 2):
#   status  {state, email, replaceable}: PENDING (setup unfinished, nothing accepted),
#           QUEUED, RECORDED (an acceptance is on the box, the installer's included),
#           NOT_OFFERED (no marker: a box no provisioning marked, or a setup that finished);
#           the accepted email masked (mask(): o***@e***.com), and whether accept with
#           replace may still replace it;
#   text    {version, sha256, text, terms}: the license to accept now, only while the marker
#           is there: from the channel's manifest (the installed one when offline) and the
#           text kept on the box, or downloaded and checked against the manifest's SHA-256;
#           `terms`, the Teaport Commercial License Terms the manifest names beside it
#           (engine.terms, {version, sha256, text}, the same way), accepted with it, or None;
#   accept  {email, eula_sha256, owner_use, replace, terms_sha256, organization, signer_name,
#           signer_role} -> {ok, state}: RECORDED, or QUEUED (offline). With terms, the
#           page's terms_sha256 must be theirs, and a business owner names the company, and
#           the name and role of who accepts for it (all three; a personal owner none): the
#           queue, the request and the record carry them (migrations/0007);
#   flush   {} -> {ok, state}: a queued acceptance sent, if there is one (while the marker
#           is there).
# One send at a time (LOCK_NAME, an flock in the state directory): accept and the timer's
# flush at once would each POST the queue; and each queued acceptance carries a request_id
# of its own (random), sent with every try, so one sent again after its answer was lost (a
# caller killed mid-POST) is one row at the license server, not two (migrations/0006). A request waits for it at most LOCK_SECS, well
# within the caller's own limit (owner_license.HELPER_SECS), then is refused as BUSY. The email reaches the license server, the queue
# and the record, and nothing else: no reply carries it but masked, no log line or error. Nothing here writes, renames or removes
# PROTECTED (the engine's license files, teaport#474 F1).
#
# Run as the sudoers line (packaging/deb/sudoers-sync) names it:
#   /usr/bin/python3 /usr/lib/teaport/license_accept.py <verb>
# the root-owned copy the teaport-brain package ships, on the SYSTEM python, never the
# venv's (like login_apply.py). Standard library only. Tests run it in-process (handle())
# against a pretend license server and a temporary tree (Box).
#
import fcntl
import hashlib
import json
import os
import pwd
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.request

STATE_DIR = "/var/lib/teaport"
RECORD_PATH = STATE_DIR + "/eula-accepted.json"   # install.sh's EULA_RECEIPT
QUEUE_PATH = STATE_DIR + "/eula-queued.json"
# Setup is unfinished while this is there: provisioning writes it at seal (beside the
# login's pending marker, Teaspoon-AI/teaport-appliance#3), the link helper removes it once
# the owner's acceptance is on the box's key (license_link.py). Nothing in this package
# writes it.
GATE_PATH = "/var/lib/teaport-owner/license-pending"
INSTALLED_MANIFEST = "/opt/teaport/manifest.json"
# The license server and the files it publishes: install.sh's own (its default manifest,
# https://get.teaspoon.tech/manifest/stable.json, whose access.api this is).
ORIGIN = "https://get.teaspoon.tech"
API = ORIGIN + "/api"
MANIFEST_BASE = ORIGIN + "/manifest"
LINKED_PATH = STATE_DIR + "/license-link.json"   # license_link.LINKED_PATH
LOCK_NAME = ".eula-accept.lock"
LOCK_SECS = 30
# The owner's login is still to be made while this is there (login_apply.PENDING_PATH).
LOGIN_PENDING_PATH = "/var/lib/teaport-owner/pending"
BRAIN_UNIT = "teaport-brain.service"
TOOL_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}
OWNER_USES = ("personal", "business")
APPLIANCE_ID = "/etc/appliance-id"
MACHINE_ID = "/etc/machine-id"
BUILD_RECORD = "/opt/teaport/brain/teaport-build.json"
# The engine's license files (teaport#474 F1): no root helper the run user reaches writes,
# renames or removes them. The same tuple in every one of them (tests hold them equal).
PROTECTED = ("/etc/teaport/license.json", "/etc/teaport/license-revocations.json",
             "/etc/teaport/license-link.secret")
CHANNELS = ("stable", "beta")
MAX_REQUEST = 4096
MAX_MANIFEST = 1 << 20
MAX_TEXT = 1 << 20
NET_SECS = 20
# How long NetworkManager's cached connectivity may take to read (Box.offline).
NM_SECS = 5
# The license server's own rule for an email (worker/src/index.js accept()), so a typo is
# the page's to show, not a queued request the server later refuses.
EMAIL = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
CONTROL = re.compile(r"[\x00-\x1f\x7f]")
ACCEPTANCE_ID = re.compile(r"[A-Za-z0-9_-]{8,64}")
# status's answers.
PENDING, QUEUED, RECORDED, NOT_OFFERED = "pending", "queued", "recorded", "not_offered"
# Why a request was refused, as codes; owner_license.py turns them into the words people see.
REFUSED, ACCEPTED, EMAIL_BAD, CHANGED, UNAVAILABLE, DROPPED, FAILED, USE, BUSY, BUSINESS = (
    "refused", "accepted", "email", "changed", "unavailable", "dropped", "failed", "use", "busy",
    "business")
# A business owner's acceptance of the Commercial License Terms names the company, and the
# person who accepts them for it and their role (migrations/0007): each at most this many
# UTF-16 code units once trimmed, the license server's own limits (worker/src/index.js
# accept(), BUSINESS), so the page refuses what the server would.
BUSINESS_FIELDS = {"organization": 120, "signer_name": 80, "signer_role": 80}
# What each verb takes: nothing else, an acceptance id least of all.
FIELDS = {"status": set(), "text": set(),
          "accept": {"email", "eula_sha256", "owner_use", "replace", "terms_sha256", *BUSINESS_FIELDS},
          "flush": set()}


class Refused(Exception):
    """A request this helper does not do. `why` is one of the codes above."""

    def __init__(self, text: str, why: str = REFUSED):
        super().__init__(text)
        self.why = why


def guard(path: str) -> str:
    """`path`, unless it is one of PROTECTED, by name or through a link (teaport#474 F1)."""
    if os.path.abspath(path) in PROTECTED or os.path.realpath(path) in PROTECTED:
        raise Refused(f"{path} is the engine's license, which this helper never writes")
    return path


class Marker:
    """Provisioning's marker: there, and root's alone (login_apply.Marker's rule): one in a
    directory the run user can write, or a file that is not root's or is a link, is none."""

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


def _no_redirect():
    """An opener that follows no redirect: every URL here is https and named by the
    manifest, and a redirect would let whoever answers send the email elsewhere."""
    class Refuse(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    return urllib.request.build_opener(Refuse)


def fetch(url: str, body: dict | None = None, limit: int = MAX_MANIFEST) -> tuple[int, bytes]:
    """GET `url`, or POST `body` as JSON: (status, at most `limit` bytes of the answer);
    status 0 when there is no answer (offline, a timeout, a URL that is not https)."""
    if not url.startswith("https://"):
        return 0, b""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data is not None else "GET",
                                 headers={"content-type": "application/json",
                                          "user-agent": "teaport-license-accept"})
    try:
        with _no_redirect().open(req, timeout=NET_SECS) as r:  # noqa: S310 -- https only
            return r.status, r.read(limit + 1)[:limit]
    except urllib.error.HTTPError as e:
        try:
            return e.code, e.read(limit)
        except OSError:
            return e.code, b""
    except (OSError, ValueError):
        return 0, b""


class Box:
    """Where this helper reads and writes, and how it reaches the network (a test's own)."""

    def __init__(self, state_dir: str = STATE_DIR, gate: Marker | None = None,
                 installed_manifest: str = INSTALLED_MANIFEST, appliance_id: str = APPLIANCE_ID,
                 machine_id: str = MACHINE_ID, build_record: str = BUILD_RECORD,
                 net=fetch, now=time.time, login: Marker | None = None,
                 caller: int | None = None, run_uid=None, token=lambda: secrets.token_urlsafe(18),
                 connectivity=lambda: "unknown"):
        """`login`: the login's pending marker; `caller`: SUDO_UID as sudo set it (None:
        root's own call); `run_uid`: the brain's user's uid, or a function giving it (None:
        it cannot be told); `connectivity`: NetworkManager's word for the box's (Box.offline).
        The defaults are a test's: root's own call, connectivity that cannot be told."""
        self.state_dir, self.gate = state_dir, gate or Marker()
        self.login = login or Marker(LOGIN_PENDING_PATH)
        self.caller, self._run_uid = caller, run_uid
        self.token = token   # a queued acceptance's own request_id (send())
        self.record = os.path.join(state_dir, os.path.basename(RECORD_PATH))
        self.queue = os.path.join(state_dir, os.path.basename(QUEUE_PATH))
        self.installed_manifest, self.appliance_id = installed_manifest, appliance_id
        self.machine_id, self.build_record = machine_id, build_record
        self.linked = os.path.join(state_dir, os.path.basename(LINKED_PATH))
        self.lock = os.path.join(state_dir, LOCK_NAME)
        self.net, self.now = net, now
        self._connectivity = connectivity
        self._offline: bool | None = None

    def offline(self) -> bool:
        """The box has no internet, as NetworkManager last found (asked once per request):
        none, limited or portal. Anything else -- full, unknown, no answer -- is not
        offline, and the network is tried as ever."""
        if self._offline is None:
            self._offline = self._connectivity() in ("none", "limited", "portal")
        return self._offline

    def quick(self) -> bool:
        """Nothing waits on the network: setup is unfinished (the marker) and the box is
        offline. Only during setup: after it, NetworkManager's limited or portal can be a
        network that works with its probe host blocked (a Pi-hole, a corporate proxy), and
        an administrator's acceptance goes through the network as ever (#558 review)."""
        return self.gate.present() and self.offline()

    def text_path(self, version: str) -> str:
        return os.path.join(self.state_dir, f"EULA-v{version}.txt")

    def terms_path(self, version: str) -> str:
        """The Commercial License Terms' text, kept as install.sh keeps it (terms_keep_text)."""
        return os.path.join(self.state_dir, f"Terms-v{version}.txt")

    def run_uid(self) -> int | None:
        return self._run_uid() if callable(self._run_uid) else self._run_uid

    def by_run_user(self) -> bool:
        """The request is the run user's (its sudoers line), or cannot be told from one:
        SUDO_UID is set, not root's, and is the brain's user's or that cannot be told."""
        if self.caller is None or self.caller == 0:
            return False
        run = self.run_uid()
        return run is None or self.caller == run

    @classmethod
    def real(cls) -> "Box":
        raw = os.environ.get("SUDO_UID")   # sudo sets it itself: the run user cannot
        return cls(caller=int(raw) if raw and raw.isdigit() else None, run_uid=_run_uid,
                   connectivity=_nm_connectivity)


def _nm_connectivity() -> str:
    """NetworkManager's cached connectivity (no check run: that waits out its own probe),
    "unknown" when it cannot say."""
    try:
        p = subprocess.run(["nmcli", "-t", "-f", "CONNECTIVITY", "general"], capture_output=True,
                           text=True, timeout=NM_SECS, env=TOOL_ENV)
        return p.stdout.strip() if p.returncode == 0 else "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def _run_uid() -> int | None:
    """The brain's User='s uid (as sudoers-sync reads it), None when it cannot be told."""
    try:
        p = subprocess.run(["systemctl", "show", "-p", "User", "--value", BRAIN_UNIT],
                           capture_output=True, text=True, timeout=10, env=TOOL_ENV)
        return pwd.getpwnam(p.stdout.strip()).pw_uid if p.returncode == 0 and p.stdout.strip() else None
    except (OSError, KeyError, subprocess.SubprocessError):
        return None


# ------------------------------------------------------------------ files

def _read_json(path: str, limit: int = MAX_MANIFEST) -> dict | None:
    """A JSON object from a regular file (not a link), else None."""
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


def _read_text(path: str) -> str | None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as f:
            return f.read(MAX_TEXT + 1)[:MAX_TEXT].decode("utf-8") if stat.S_ISREG(os.fstat(f.fileno()).st_mode) else None
    except (OSError, ValueError):
        return None


def write_file(path: str, data: bytes, mode: int) -> None:
    """`data` into `path`, whole or not at all: a temporary file of root's own in the same
    directory (made root's 0755 if it is not there), at `mode` before a byte is written,
    synced, renamed into place, and the directory synced."""
    guard(path)
    directory = os.path.dirname(path)
    os.makedirs(directory, mode=0o755, exist_ok=True)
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


# ------------------------------------------------------------------ what the box is

def device_id(box: Box) -> str:
    """Which device the acceptance names (the module comment): the appliance serial's hash
    on a factory box, the machine id's elsewhere; "" when the box has neither."""
    serial = _read_text(box.appliance_id)
    if serial is not None:
        serial = serial[:-1] if serial.endswith("\n") else serial
        if serial and not re.search(r"\s", serial) and not CONTROL.search(serial):
            return hashlib.sha256(f"teaport-appliance:{serial}".encode()).hexdigest()
    machine = re.sub(r"\s", "", _read_text(box.machine_id) or "")
    return hashlib.sha256(f"teaport-device:{machine}".encode()).hexdigest() if machine else ""


def installer(box: Box) -> str:
    """Where the acceptance was made, for its `installer` (the license server's rule: at
    most 64 of [A-Za-z0-9._:+-]): the setup page, and the brain's revision."""
    rev = (_read_json(box.build_record) or {}).get("revision")
    if isinstance(rev, str) and re.fullmatch(r"[0-9a-f]{7,40}(-dirty)?", rev):
        return f"setup:git:{rev}"[:64]
    return "setup:unknown"


def _doc_of(d) -> dict | None:
    """{version, url, sha256} of a manifest's document entry (engine.eula, engine.terms), when
    it is a released one with its text on ORIGIN; else None."""
    if not isinstance(d, dict):
        return None
    version, url, sha = d.get("version"), d.get("url"), d.get("sha256")
    if not (isinstance(version, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,32}", version)
            and isinstance(url, str) and url.startswith(ORIGIN + "/") and "TODO" not in url
            and isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{64}", sha)):
        return None
    return {"version": version, "url": url, "sha256": sha}


def _eula_of(manifest: dict) -> dict | None:
    """{channel, version, url, sha256, terms} of a manifest's license; None when it has no
    released license, or names a license server other than API or a text off ORIGIN. `terms`:
    the Teaport Commercial License Terms the setup shows with it ({version, url, sha256},
    engine.terms), or None when the manifest names none (a release from before them: the
    step is the license alone, as it was)."""
    engine = manifest.get("engine") if isinstance(manifest.get("engine"), dict) else {}
    api = (manifest.get("access") or {}).get("api") if isinstance(manifest.get("access"), dict) else None
    if not isinstance(api, str) or api.rstrip("/") != API:
        return None   # another license server, whoever wrote the manifest: no license here
    eula = _doc_of(engine.get("eula"))
    if eula is None:
        return None
    channel = manifest.get("channel") if manifest.get("channel") in CHANNELS else "stable"
    return {"channel": channel, **eula, "terms": _doc_of(engine.get("terms"))}


def current(box: Box) -> dict | None:
    """The license to accept now (_eula_of): the channel's manifest, else (offline, or no
    answer) the installed one's."""
    installed = _read_json(box.installed_manifest) or {}
    channel = installed.get("channel") if installed.get("channel") in CHANNELS else "stable"
    if box.quick():
        return _eula_of(installed)
    status, data = box.net(f"{MANIFEST_BASE}/{channel}.json")
    if status == 200:
        try:
            fresh = _eula_of(json.loads(data))
        except ValueError:
            fresh = None
        if fresh:
            return fresh
    return _eula_of(installed)


def _doc_text(box: Box, doc: dict, path: str) -> str | None:
    """The text of `doc` ({url, sha256}), checked against its SHA-256: the copy at `path`,
    else downloaded and kept there (0644, as install.sh keeps it); None when neither can be
    had."""
    try:
        with open(path, "rb") as f:
            data = f.read(MAX_TEXT + 1)
    except OSError:
        data = None
    if data is None or hashlib.sha256(data).hexdigest() != doc["sha256"]:
        if box.quick() or not doc.get("url"):
            return None
        status, data = box.net(doc["url"], limit=MAX_TEXT)
        if status != 200 or hashlib.sha256(data).hexdigest() != doc["sha256"]:
            return None
        write_file(path, data, 0o644)
    try:
        return data.decode("utf-8")
    except ValueError:
        return None


def license_text(box: Box, eula: dict) -> str | None:
    """The license's text (_doc_text), as EULA-v<version>.txt."""
    return _doc_text(box, eula, box.text_path(eula["version"]))


def terms_text(box: Box, terms: dict) -> str | None:
    """The Commercial License Terms' text (_doc_text), as Terms-v<version>.txt."""
    return _doc_text(box, terms, box.terms_path(terms["version"]))


def _shown(box: Box, sha256) -> dict | None:
    """Offline, the license the page showed, by the SHA-256 it names: the installed
    manifest's when that is the one, else a copy kept on the box (EULA-v<version>.txt,
    written by this helper or install.sh, root's) whose text has that SHA-256 -- one the
    page fetched online and showed before the box went offline. None for neither. Whether
    it is still the current license, the license server says when the queue is sent: if
    not, the queue is dropped and the step offered again (send)."""
    if not (isinstance(sha256, str) and re.fullmatch(r"[0-9a-f]{64}", sha256)):
        return None
    installed = _read_json(box.installed_manifest) or {}
    eula = _eula_of(installed)
    if eula and eula["sha256"] == sha256 and license_text(box, eula) is not None:
        return eula
    channel = installed.get("channel") if installed.get("channel") in CHANNELS else "stable"
    try:
        names = sorted(os.listdir(box.state_dir))
    except OSError:
        return None
    for name in names:
        m = re.fullmatch(r"EULA-v([A-Za-z0-9._-]{1,32})\.txt", name)
        if not m:
            continue
        data = _read_text(os.path.join(box.state_dir, name))
        if data is not None and hashlib.sha256(data.encode("utf-8")).hexdigest() == sha256:
            # A copy alone says nothing of the terms that went with it: the page's (_shown_terms)
            return {"channel": channel, "version": m.group(1), "url": None, "sha256": sha256, "terms": None}
    return None


def _shown_terms(box: Box, sha256) -> dict | None:
    """Offline, the Commercial License Terms the page showed, by the SHA-256 it names, as
    _shown finds the license: the installed manifest's, or a copy kept on the box
    (Terms-v<version>.txt) with that SHA-256. None for neither."""
    if not (isinstance(sha256, str) and re.fullmatch(r"[0-9a-f]{64}", sha256)):
        return None
    terms = (_eula_of(_read_json(box.installed_manifest) or {}) or {}).get("terms")
    if terms and terms["sha256"] == sha256 and terms_text(box, terms) is not None:
        return terms
    try:
        names = sorted(os.listdir(box.state_dir))
    except OSError:
        return None
    for name in names:
        m = re.fullmatch(r"Terms-v([A-Za-z0-9._-]{1,32})\.txt", name)
        if not m:
            continue
        data = _read_text(os.path.join(box.state_dir, name))
        if data is not None and hashlib.sha256(data.encode("utf-8")).hexdigest() == sha256:
            return {"version": m.group(1), "url": None, "sha256": sha256}
    return None


# ------------------------------------------------------------------ the record

def recorded(box: Box) -> dict | None:
    """The acceptance on the box: a receipt with an acceptance id that is not the factory's
    (install.sh's, or this helper's), else None."""
    r = _read_json(box.record)
    if not r or r.get("method") == "factory":
        return None
    aid = r.get("acceptance_id")
    return r if isinstance(aid, str) and ACCEPTANCE_ID.fullmatch(aid) and not aid.startswith("maker-") else None


def valid_email(email) -> bool:
    """An address the license server takes (its own rule, worker/src/index.js accept()): at
    most 254 bytes of UTF-8 (both count bytes); no control or format character anywhere
    (Unicode Cc, Cf: a zero-width space, a right-to-left override; also ZWNJ and ZWJ, which
    some Persian and Indic domains need: refused all the same, a trade-off accepted); and as
    NFKC leaves it (a fullwidth letter, a Kelvin sign, a Roman numeral would read as another
    address's, and the mask's IDNA step would fold them): what would make one address look
    like another."""
    if not isinstance(email, str):
        return False
    e = email.strip()
    return (len(e.encode("utf-8", "surrogatepass")) <= 254 and bool(EMAIL.match(e))
            and not any(unicodedata.category(c) in ("Cc", "Cf", "Cs") for c in email)
            and unicodedata.normalize("NFKC", email) == email)


def mask(email) -> str | None:
    """An email as the page shows it, to tell the owner whose it is without saying it whole
    to the run user: the whole domain, in its ASCII form (IDNA, punycode: a lookalike letter
    from another script shows as xn--), and of the part before it the first and last
    character, with one * for each in between, so its length shows (owner@example.com:
    o***r@example.com; ox@ex.com: o*@ex.com). A hint, not a proof: another address with the
    same first and last character, length and domain looks the same, and support re-links
    a box whose acceptance is not its owner's (docs: security.md)."""
    if not isinstance(email, str) or "@" not in email:
        return None
    local, _, domain = email.strip().rpartition("@")
    try:
        domain = domain.encode("idna").decode("ascii")
    except UnicodeError:
        domain = "".join(c if c.isascii() else "?" for c in domain)
    if len(local) == 1:
        return f"*@{domain}"   # its one character would be all of it
    if len(local) == 2:
        return f"{local[0]}*@{domain}"
    return f"{local[0]}{'*' * (len(local) - 2)}{local[-1]}@{domain}"


# What a company, a name or a role may not hold (the license server's NAME_BAD, beside its
# text() rule, CONTROL): any control character (Cc, C1 too), a line or paragraph separator, the
# bidirectional marks, embeddings, overrides and isolates. ZWNJ and ZWJ stay: names need them.
NAME_BAD = re.compile("[\u0000-\u001f\u007f-\u009f\u2028\u2029\u202a-\u202e\u2066-\u2069"
                      "\u200e\u200f\u061c]")


# What JavaScript's String.prototype.trim() takes off (its WhiteSpace and LineTerminator),
# which is not str.strip()'s: that also strips U+0085 and U+001C-U+001F, which the license
# server then refuses as control characters.
JS_BLANK = "\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"


def js_trim(value: str) -> str:
    """`value` trimmed as the license server trims it (JS_BLANK)."""
    return value.strip(JS_BLANK)


def valid_field(value, limit: int) -> bool:
    """A company, a person's name or a role the license server takes: text, not blank, with
    nothing NAME_BAD refuses, and at most `limit` UTF-16 code units once trimmed as it trims
    (js_trim; JavaScript counts a string's length in those units)."""
    if not isinstance(value, str):
        return False
    v = js_trim(value)
    return (bool(v) and not NAME_BAD.search(v)
            and not any(unicodedata.category(c) == "Cs" for c in v)   # a lone surrogate (from JSON)
            and len(v.encode("utf-16-le", "surrogatepass")) // 2 <= limit)


def linked(box: Box, aid: str) -> bool:
    """`aid` is on the box's key already (license_link.py's record of the link)."""
    done = _read_json(box.linked) or {}
    return done.get("linked") is True and done.get("acceptance_id") == aid


def state(box: Box) -> str:
    """QUEUED while an acceptance waits to be sent during setup, even one in place of the
    record (the newer one), else RECORDED, PENDING or NOT_OFFERED."""
    if box.gate.present() and _read_json(box.queue):
        return QUEUED
    if recorded(box):
        return RECORDED
    return PENDING if box.gate.present() else NOT_OFFERED


def open_to(box: Box) -> bool:
    """Who asks may accept here now: anyone while setup is unfinished (the marker), and an
    administrator (sudo with their password, or root) at any time: the owner holding the box
    puts their own acceptance on it (support's re-link: possession outranks any record)."""
    return box.gate.present() or not box.by_run_user()


def replaceable(box: Box) -> bool:
    """The acceptance on the box may still be replaced (accept with replace), by whoever asks:
    this helper's, recorded or queued. For the run user, only while setup is unfinished,
    before its link is made and while the owner's login is still to be made; for an
    administrator, at any time (open_to)."""
    rec = recorded(box)
    if not box.by_run_user():
        return rec is None or rec.get("method") == "setup"
    if not box.gate.present() or not box.login.present():
        return False
    if rec:
        return rec.get("method") == "setup" and not linked(box, rec["acceptance_id"])
    return _read_json(box.queue) is not None


def status(box: Box) -> dict:
    got = state(box)
    who = (recorded(box) or {}).get("email") if got == RECORDED else (_read_json(box.queue) or {}).get("email")
    return {"state": got, "email": mask(who) if got in (QUEUED, RECORDED) else None,
            "replaceable": got in (QUEUED, RECORDED) and replaceable(box)}


class _Locked:
    """One send at a time (the module comment): an flock on root's own file in the state
    directory, held until the block ends. A second one waits for the first, at most `wait`
    seconds: then BUSY, said as "busy, try again"."""

    def __init__(self, box: Box, wait: float | None = None):
        self.path, self.fd, self.wait = guard(box.lock), None, LOCK_SECS if wait is None else wait

    def __enter__(self):
        os.makedirs(os.path.dirname(self.path), mode=0o755, exist_ok=True)
        self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        deadline = time.monotonic() + self.wait
        while True:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    os.close(self.fd)
                    raise Refused("another acceptance is being sent: try again in a moment", BUSY) from None
                time.sleep(0.2)

    def __exit__(self, *exc):
        if self.fd is not None:
            os.close(self.fd)   # the lock goes with it


def send(box: Box) -> str:
    """The queued acceptance, sent to API: RECORDED (the record written, the queue gone),
    QUEUED (no answer, or one that may change: it waits), or DROPPED (refused for good: the
    queue goes, and the step is offered again). The caller holds _Locked."""
    q = _read_json(box.queue)
    if not q:
        return RECORDED if recorded(box) else PENDING
    body = {"channel": q.get("channel"), "eula_version": q.get("version"), "eula_sha256": q.get("sha256"),
            "email": q.get("email"), "use": "personal", "owner_use": q.get("owner_use"),
            "device_id": q.get("device_id") or None, "method": "tty", "installer": q.get("installer")}
    # The Commercial License Terms shown with the license, and a business owner's company, name
    # and role: only those the queue holds (an acceptance from before the terms holds none, and
    # is sent as it was).
    body.update(_terms_fields(q))
    # The queue's own id, the same at every send of it: a send whose answer was lost (the
    # caller killed mid-POST, the network) and is sent again records no second row.
    if isinstance(q.get("request_id"), str):
        body["request_id"] = q["request_id"]
    status, data = box.net(f"{API}/accept", body)
    try:
        answer = json.loads(data) if status else {}
    except ValueError:
        answer = {}
    aid = answer.get("acceptance_id") if isinstance(answer, dict) else None
    if status == 200 and isinstance(aid, str) and ACCEPTANCE_ID.fullmatch(aid) and not aid.startswith("maker-"):
        rec = {"version": q["version"], "sha256": q["sha256"],
               "date": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(box.now())),
               "method": "setup", "acceptance_id": aid, "recorded_with": API,
               "email": q["email"], "use": "personal", "owner_use": q.get("owner_use"),
               "channel": q["channel"], **_terms_fields(q)}
        # The record first, then the queue: a cut between the two leaves both, and the next
        # flush sends the queue again, which its request_id makes the same acceptance.
        write_file(box.record, (json.dumps(rec) + "\n").encode(), 0o600)
        _remove(box.queue)
        return RECORDED
    if status in (400, 404, 409):   # the license changed meanwhile, or a request it refuses
        _remove(box.queue)
        return DROPPED
    return QUEUED


def _terms_fields(q: dict) -> dict:
    """The queue's terms and business fields that are set, as POST /api/accept names them."""
    return {k: q[k] for k in ("terms_version", "terms_sha256", *BUSINESS_FIELDS) if isinstance(q.get(k), str)}


def text(box: Box) -> dict:
    if not open_to(box):
        raise Refused("setup is finished on this box: the license is accepted through it no more", NOT_OFFERED)
    eula = current(box)
    body = license_text(box, eula) if eula else None
    if not eula or body is None:
        raise Refused("the license text is not on this box, and it cannot be fetched now", UNAVAILABLE)
    # The Commercial License Terms its manifest names, shown and accepted with it: both or
    # neither (a step that shows the license alone, for terms it names but cannot show,
    # would take an acceptance the license server then refuses).
    terms = eula.get("terms")
    terms_body = terms_text(box, terms) if terms else None
    if terms and terms_body is None:
        raise Refused("the terms' text is not on this box, and it cannot be fetched now", UNAVAILABLE)
    return {"version": eula["version"], "sha256": eula["sha256"], "text": body,
            "terms": {"version": terms["version"], "sha256": terms["sha256"], "text": terms_body} if terms else None}


def accept(box: Box, req: dict) -> dict:
    with _Locked(box):
        if not open_to(box):
            raise Refused("setup is finished on this box: the license is accepted through it no more", NOT_OFFERED)
        replace = req.get("replace", False)
        if replace not in (True, False):
            raise Refused("replace is true or false")
        if recorded(box) or _read_json(box.queue):
            if not replace:
                raise Refused("the license is already accepted on this box", ACCEPTED)
            if not replaceable(box):
                raise Refused("the license's acceptance on this box is no longer replaced from here: "
                              "it is linked to the box's key, or the owner's login is made", ACCEPTED)
        email = req.get("email")
        # the isinstance is valid_email's own first check: it narrows email for the strip
        if not isinstance(email, str) or not valid_email(email):
            raise Refused("that is not an email address", EMAIL_BAD)
        if req.get("owner_use") not in OWNER_USES:
            raise Refused("owner_use: personal or business", USE)
        # Offline, the copy the page showed (by its SHA-256): no manifest to fetch (#558).
        shown = _shown(box, req.get("eula_sha256")) if box.quick() else None
        eula = shown or current(box)
        if not eula or license_text(box, eula) is None:
            raise Refused("the license text is not on this box, and it cannot be fetched now", UNAVAILABLE)
        if req.get("eula_sha256") != eula["sha256"]:
            raise Refused("the license shown is not the current one: read it again", CHANGED)
        terms = _accepted_terms(box, eula, req, offline_copy=shown is not None)
        q = {"email": email.strip(), "channel": eula["channel"], "version": eula["version"],
             "sha256": eula["sha256"], "owner_use": req["owner_use"], "device_id": device_id(box),
             "installer": installer(box), "request_id": box.token(),
             "queued_at": int(box.now())}
        if terms:
            q.update({"terms_version": terms["version"], "terms_sha256": terms["sha256"]})
            q.update(_business(req))
        elif any(req.get(k) for k in BUSINESS_FIELDS):
            raise Refused("a company, a name and a role go only with the terms", BUSINESS)
        # Replaced (checked above): the queue takes its place, and the record stays until the
        # new one is recorded (send() writes it over then): a send that fails, waits or is
        # dropped leaves the box's receipt as it was, which install.sh and `teaport update`
        # get their tokens with.
        write_file(box.queue, (json.dumps(q) + "\n").encode(), 0o600)
        # Offline: queued at once, for the timer to send once the box is online -- a POST
        # now would only wait out NET_SECS on a network with no internet (#558).
        got = QUEUED if box.quick() else send(box)
        if got == QUEUED and not box.gate.present():
            # An administrator's, after setup: no timer sends a queue then (flush()), so it
            # is sent now or not at all.
            _remove(box.queue)
            raise Refused("the license server cannot be reached now: try again online", UNAVAILABLE)
    if got == DROPPED:
        return {"ok": False, "why": DROPPED}
    return {"ok": True, "state": got}


def _accepted_terms(box: Box, eula: dict, req: dict, offline_copy: bool) -> dict | None:
    """The Commercial License Terms accepted with `eula`: the ones its manifest names (the
    page showed them: text), by the SHA-256 the page names, else None when it names none.
    Offline, from a kept copy of the license (`offline_copy`, no manifest that names terms),
    the copy of the terms the page names, if any (_shown_terms). Refused when the page's
    terms are not the ones to accept (CHANGED) or not on the box (UNAVAILABLE)."""
    sent = req.get("terms_sha256")
    if sent is not None and not isinstance(sent, str):
        raise Refused("terms_sha256 is the SHA-256 of the terms shown")
    want = eula.get("terms")
    if offline_copy and want is None and eula.get("url") is None:
        # A kept copy of the license: which terms went with it, only the page can say. A box
        # that keeps a copy of any terms showed them with it (text() shows both or neither),
        # so an acceptance that names none is not of what was shown.
        if not sent:
            if _kept_terms(box):
                raise Refused("the terms shown were not accepted: read them again", CHANGED)
            return None
        found = _shown_terms(box, sent)
        if found is None:
            raise Refused("the terms' text is not on this box", UNAVAILABLE)
        return found
    if want is None:
        if sent:
            raise Refused("the terms shown are not the current ones: read them again", CHANGED)
        return None
    if sent != want["sha256"]:
        # Offline, the page may have shown newer terms than the installed manifest's, fetched
        # while it was online: those, when their copy is on the box (the license server says
        # whether they are still the current ones when the queue is sent).
        found = _shown_terms(box, sent) if box.quick() and isinstance(sent, str) else None
        if found is None:
            raise Refused("the terms shown are not the current ones: read them again", CHANGED)
        return found
    if terms_text(box, want) is None:
        raise Refused("the terms' text is not on this box, and it cannot be fetched now", UNAVAILABLE)
    return want


def _kept_terms(box: Box) -> bool:
    """A copy of some Commercial License Terms is kept on the box (Terms-v<version>.txt)."""
    try:
        return any(re.fullmatch(r"Terms-v[A-Za-z0-9._-]{1,32}\.txt", n) for n in os.listdir(box.state_dir))
    except OSError:
        return False


def _business(req: dict) -> dict:
    """A business owner's company, name and role, trimmed (BUSINESS when one is missing or one
    the license server would refuse); {} for a personal owner, who names no one (a personal
    owner's request that names any is refused too: the page sends none)."""
    if req["owner_use"] != "business":
        if any(req.get(k) for k in BUSINESS_FIELDS):
            raise Refused("a company, a name and a role go only with a business", BUSINESS)
        return {}
    out = {}
    for k, limit in BUSINESS_FIELDS.items():
        if not valid_field(req.get(k), limit):
            raise Refused("a business names the company, and the name and role of who accepts for it", BUSINESS)
        out[k] = js_trim(req[k])
    return out


def flush(box: Box) -> dict:
    """The queued acceptance, sent; only while setup is unfinished, as a queue is written only
    then (and the marker goes only once its acceptance is recorded and linked): a queue found
    without it was not this helper's."""
    with _Locked(box):
        if not box.gate.present():
            return {"ok": True, "state": RECORDED if recorded(box) else NOT_OFFERED, "sent": False}
        queued = _read_json(box.queue) is not None
        got = send(box)
    return {"ok": got != DROPPED, "state": got, "sent": queued,
            **({"why": DROPPED} if got == DROPPED else {})}


def handle(box: Box, verb: str, req) -> dict:
    """One request: check it, do it, say how it went. Raises Refused for anything else."""
    if not isinstance(req, dict):
        raise Refused("the request must be a JSON object")
    if verb not in FIELDS:
        raise Refused(f"unknown request {verb!r}")
    extra = set(req) - FIELDS[verb]
    if extra:
        # An acceptance id above all: this helper records the one the license server
        # returns, never one it is given.
        raise Refused(f"{verb} takes no {', '.join(sorted(extra))}")
    if verb == "status":
        return status(box)
    if verb == "text":
        return text(box)
    if verb == "accept":
        return accept(box, req)
    return flush(box)


def _reply(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def main(argv: list[str] | None = None, box: Box | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if box is None and os.geteuid() != 0:
        _reply({"refused": "run as root, through the sudoers line", "why": REFUSED})
        return 2
    if len(argv) != 1:
        _reply({"refused": "usage: license_accept.py <verb> (the request as JSON on stdin)", "why": REFUSED})
        return 2
    try:
        data = sys.stdin.read(MAX_REQUEST + 1) if not sys.stdin.isatty() else ""
        if len(data) > MAX_REQUEST:
            raise Refused("the request is too long")
        try:
            req = json.loads(data) if data.strip() else {}
        except ValueError:
            raise Refused("the request is not JSON") from None
        reply = handle(box or Box.real(), argv[0], req)
    except Refused as e:
        _reply({"refused": str(e), "why": e.why})
        return 2
    except Exception as e:  # noqa: BLE001 -- by its type alone: an exception's text can quote the email
        sys.stderr.write(f"license_accept: {type(e).__name__}\n")
        _reply({"ok": False, "why": FAILED})
        return 1
    if argv[0] == "flush" and reply.get("sent"):
        sys.stderr.write(f"license_accept: the queued acceptance: {reply.get('state')}\n")   # the timer's journal
    _reply(reply)
    return 0


if __name__ == "__main__":
    sys.exit(main())
