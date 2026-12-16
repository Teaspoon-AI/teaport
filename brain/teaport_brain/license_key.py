#
# teaport — the box's engine license key (teaport#474 I1): asks the license server for it
# (POST <API>/license), renews it, and installs one a customer got by hand. The one writer of
# /etc/teaport/license.json, and of /etc/teaport/license-link.secret at a factory box's first
# issue. Root only: install.sh runs it from its checkout after the engine download (a full
# run, --only engine, --only license), teaport-license-renew.timer runs the package's copy
# (/usr/lib/teaport/license_key.py) every day, and teaport update starts that timer's
# service after every run. No sudoers line reaches it: the run user (the agent included)
# cannot run it as root.
#
# What it sends: ids only, never audio, transcripts or conversations (docs/engine-license-data.md):
#   - a first key: {acceptance_id, device} for an acceptance made with install.sh (a personal
#     key; a licensed acceptance is refused by the server, its key comes by hand), or
#     {maker_id, device} on a factory box, from the maker receipt (an appliance key);
#   - a renewal: {license_id, device}, from the key the box holds. A personal key gets another
#     year, an appliance key is signed again under the server's current key.
# `device` is `voxtral --device-id`, run as the engine's user with /etc/teaport/engine.env
# (CUDA_VISIBLE_DEVICES decides which GPU's UUID it hashes), as the engine computes it.
#
# What it writes:
#   - license.json: {payload, signature} and nothing else (the engine's strict parser refuses
#     any other field, link_secret above all), root:<the engine user's group> 0640, whole or
#     not at all (a temporary file beside it, synced, renamed). Every new key is staged and
#     checked first, by the engine itself (`voxtral --license-status --license-file`, as the
#     engine's user): one the engine refuses never replaces a key it accepts (KEPT_VALID: a
#     key signed under a key this engine does not trust yet, say), and goes in only when the
#     box holds no key the engine accepts (before the key ceremony no key verifies, and
#     under warn an unverified key is harmless). A symbolic link at license.json is a key
#     installed by hand, whatever it points to: never replaced here;
#   - license-link.secret: the link secret a factory first issue (or a move of the key to a
#     newer maker record) answers beside the document, root:root 0600 from the moment the
#     file exists (it is created with that mode, before a byte is written), whole or not at
#     all. A factory first issue that answers none is a failed provisioning (FATAL: install.sh
#     dies, the box is provisioned again, never sealed): no file is written. A renewal never
#     touches the file: every link rotates the secret, and license_link.py owns it after the
#     first issue. The secret is never printed, logged or put in the status;
#   - STATUS_NAME in the state directory, root's 0600: what the last ask got, and on a
#     factory box which maker record's secret this box wrote, for which key, and the
#     secret's SHA-256 (the binding), written before the secret itself: a re-ask of that
#     record (which answers no secret) is told from a failed provisioning by it, even after a
#     crash between the writes. PUBLIC_NAME beside it, 0644: the same without the binding,
#     for `teaport status` and `teaport doctor`. Both inside the lock;
#   - nothing else: no other path, whatever an answer says.
# The owner's acceptance is linked to an appliance key by license_link.py (its timer), never
# from here.
#
# What it never does: delete a key (a refused renewal keeps the key the box has, which works
# to its expiry; the engine decides), replace a commercial key (one a customer installed by
# hand: renewed by Teaspoon AI, never here), or send anything to any other server than API.
#
# The answers it handles (worker/src/index.js, license()):
#   200: written as above (the device id changed under a key the engine still accepts: nothing
#   is asked; a transient misread of the GPU never takes a personal key's device slot). 503 license_unavailable (the server cannot sign yet): nothing
#   written; the engine's build default is warn, so the box runs without a key until a later
#   ask. 409 eula_changed on a renewal: asked again with the receipt's acceptance, which
#   renews the key once it is of the current license (install.sh asked for it again); else
#   the key is kept, and `teaport status` asks for the license to be accepted again. 403 (device_cap, revoked, released, licensed_use, ...):
#   nothing written, the server's message said with its licensing contact. 404
#   unknown_license / 403 released on a renewal: a first key is asked for, from the receipt.
#   No answer, 429 or 5xx: asked again at the next run.
#
# Verbs (argv[1]); each prints one JSON object on stdout and exits 0, FATAL_EXIT for a failed
# provisioning, 2 for a refused request (install: the file is not a valid license here):
#   fetch   [--run-user U] [--engine BIN] [--engine-env FILE] [--state DIR]
#   install --file PATH [--run-user U] [--engine BIN] [--engine-env FILE] [--state DIR]
#   check   --file PATH [...]: install's check alone, nothing written (CANNOT_CHECK_EXIT when
#           this engine cannot check a license file)
#
# The SYSTEM python3, standard library only. Tests run it in-process (fetch(), install())
# against a pretend license server and a temporary tree (Box).
#
import fcntl
import hashlib
import json
import os
import pwd
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from typing import Any, cast

ORIGIN = "https://get.teaspoon.tech"   # license_accept.ORIGIN, license_link.ORIGIN
API = ORIGIN + "/api"                  # license_accept.API, license_link.API
LICENSE_PATH = "/etc/teaport/license.json"
SECRET_PATH = "/etc/teaport/license-link.secret"
STATE_DIR = "/var/lib/teaport"
RECEIPT_NAME = "eula-accepted.json"     # install.sh's EULA_RECEIPT
STATUS_NAME = "license-key.json"          # root's 0600: with the factory binding
PUBLIC_NAME = "license-key-status.json"   # 0644: the same without it
LOCK_NAME = ".license-key.lock"
ENGINE = "/opt/teaport/bin/voxtral"
ENGINE_ENV = "/etc/teaport/engine.env"
ENGINE_UNIT = "teaport-engine.service"
MAX_LICENSE = 64 * 1024                 # the engine's own limit
NET_SECS = 30
TOOL_SECS = 60
LOCK_SECS = 120
FATAL_EXIT = 3
CANNOT_CHECK_EXIT = 5
TOOL_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}
# The only values the engine takes as written (anything else fails closed: on).
MODES = ("off", "warn", "on")
LICENSE_ID = re.compile(r"[A-Z0-9][A-Z0-9-]{3,39}")
TPDEV2 = re.compile(r"tpdev2-[0-9a-f]{32}")
ACCEPTANCE_ID = re.compile(r"[A-Za-z0-9_-]{8,64}")
MAKER_ID = re.compile(r"maker-[A-Za-z0-9_-]{24}")
SECRET = re.compile(r"[A-Za-z0-9_-]{43}")          # license_link.SECRET, without its newline
SIGNATURE = re.compile(r"[A-Za-z0-9+/]+={0,2}")
SERVER_CODE = re.compile(r"[a-z_]{1,40}")
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
TIERS = ("personal", "commercial", "appliance")
# Who may be named in a message: the server's licensing contact, an email address of its own.
CONTACT = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,255}")

# States (the reply's and STATUS_NAME's "state").
ISSUED, RENEWED, KEPT, KEPT_VALID, NONE, UNAVAILABLE, REFUSED, EULA_CHANGED, UNREACHABLE, FAILED, FATAL, \
    INSTALLED, VALID = ("issued", "renewed", "kept", "kept_valid", "none", "unavailable", "refused",
                        "eula_changed", "unreachable", "failed", "fatal", "installed", "valid")
# The factory binding (STATUS_NAME): kept from run to run, whatever a run's outcome.
BINDING = ("maker_id", "secret_for", "secret_sha256")
PUBLIC = ("state", "why", "message", "contact", "license_id", "tier", "expires_at", "eula_version", "mode_problem")


class Refused(Exception):
    """A request this does not do, or a file that is not a license here."""


class CannotCheck(Refused):
    """This engine cannot check a license file (one before license keys, or none)."""


class Box:
    """Where this reads and writes, as whom the engine runs, and how it reaches the license
    server and the engine (a test's own)."""

    def __init__(self, license_path: str = LICENSE_PATH, secret_path: str = SECRET_PATH,
                 state: str = STATE_DIR, engine: str = ENGINE, engine_env: str = ENGINE_ENV,
                 run_user: str | None = None, net=None, tool=None, now=time.time,
                 root: bool | None = None, log=None):
        self.license_path, self.secret_path, self.state = license_path, secret_path, state
        self.engine, self.engine_env, self.now = engine, engine_env, now
        self.run_user = run_user if run_user is not None else engine_user()
        self.net = net or post
        self.tool = tool or run_tool
        self.root = (os.geteuid() == 0) if root is None else root
        self.log = log or (lambda line: sys.stderr.write(f"license_key: {line}\n"))

    @property
    def receipt(self) -> str:
        return os.path.join(self.state, RECEIPT_NAME)

    @property
    def status_path(self) -> str:
        return os.path.join(self.state, STATUS_NAME)

    @property
    def public_path(self) -> str:
        return os.path.join(self.state, PUBLIC_NAME)

    def gid(self) -> int:
        """The engine user's primary group: license.json's group (0 for root, or a user that
        is not there)."""
        try:
            return pwd.getpwnam(self.run_user).pw_gid
        except (KeyError, TypeError):
            return 0


def engine_user(run=subprocess.run) -> str:
    """teaport-engine.service's User= ("root" when it names none, or cannot be read)."""
    try:
        p = run(["systemctl", "show", "-p", "User", "--value", ENGINE_UNIT],
                capture_output=True, text=True, timeout=10, env=TOOL_ENV)
        return (p.stdout.strip() if p.returncode == 0 else "") or "root"
    except (OSError, subprocess.SubprocessError):
        return "root"


# ------------------------------------------------------------------------- the engine

def env_file(path: str) -> dict:
    """An EnvironmentFile as systemd reads it, for what the engine's checks see: KEY=VALUE
    lines, the last assignment winning, whitespace around the key, the = and the value
    dropped, and one pair of surrounding quotes removed. {} when it cannot be read."""
    out = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read(1 << 20)
    except OSError:
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line or line[0] in "#;" or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip()
        if not ENV_NAME.fullmatch(k):
            continue
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        out[k] = v
    return out


def mode_problem(value: str | None) -> str | None:
    """Why VOX_LICENSE_MODE's value is not one the engine takes as written; None when it is
    (unset or empty is the build default)."""
    if value is None or value == "" or value in MODES:
        return None
    return (f"VOX_LICENSE_MODE={value!r} is not off, warn or on: the engine fails closed to on, "
            "and refuses to start without a valid license key")


def run_tool(box: Box, argv: list[str]) -> tuple[int, str, str]:
    """`argv` as the engine's user, with the engine's environment (engine.env's values over
    TOOL_ENV, nothing of this process's own). Python's own switch (subprocess's user, group
    and extra_groups: the user's groups from the group database, as initgroups gives them,
    video and render among them for the GPU) in the child, after the fork: engine.env (which
    the run user's config page writes) reaches the engine through execve's environment
    alone, never a root process's environment, and never an argv (/proc/<pid>/cmdline)."""
    env = {**TOOL_ENV, **env_file(box.engine_env)}
    switch: dict[str, Any] = {}
    if box.root and box.run_user != "root":
        try:
            pw = pwd.getpwnam(box.run_user)
        except KeyError:
            return 127, "", f"the engine's user {box.run_user!r} does not exist"
        switch = {"user": pw.pw_uid, "group": pw.pw_gid,
                  "extra_groups": os.getgrouplist(box.run_user, pw.pw_gid)}
    try:
        p = subprocess.run(list(argv), capture_output=True, text=True, timeout=TOOL_SECS, env=env,
                           stdin=subprocess.DEVNULL, cwd="/", **switch)
    except (OSError, subprocess.SubprocessError) as e:
        return 127, "", type(e).__name__
    return p.returncode, p.stdout, p.stderr


def engine_has(box: Box, flag: str) -> bool:
    """The engine's --help lists `flag`. Asked first, every time: an engine release before
    license keys is never handed a flag it does not know (one that took it for a run would
    load its models beside the live engine's, on a box with no memory to spare)."""
    rc, out, err = box.tool(box, [box.engine, "--help"])
    return re.search(rf"(?m)^\s+{re.escape(flag)}(\s|$)", out + err) is not None


NO_KEYS = "this engine release has no license keys (it predates them): there is no key to ask for"


def device_id(box: Box) -> tuple[str | None, str]:
    """(this box's tpdev2 id, why not), as the engine computes it."""
    if not os.path.isfile(box.engine):
        return None, f"no engine at {box.engine}"
    if not engine_has(box, "--device-id"):
        return None, NO_KEYS
    rc, out, err = box.tool(box, [box.engine, "--device-id"])
    dev = out.strip()
    if rc == 0 and TPDEV2.fullmatch(dev):
        return dev, ""
    last = "".join(ch for ch in (err.strip().splitlines() or [""])[-1] if ch.isprintable())[:200]
    return None, (f"voxtral --device-id failed (exit {rc}){': ' + last if last else ''}: "
                  "an engine before license keys, or one that cannot read this box's identity")


def engine_status(box: Box, path: str | None = None) -> tuple[int, dict]:
    """`voxtral --license-status [--license-file path]`: (exit status, its fields by name:
    "Result", "Tier", ...). No "Result" field: an engine without license keys."""
    if not engine_has(box, "--license-status"):
        return 2, {}
    argv = [box.engine, "--license-status"] + (["--license-file", path] if path else [])
    rc, out, _ = box.tool(box, argv)
    fields = {}
    for line in out.splitlines():
        k, sep, v = line.partition(":")
        if sep and k and not k.startswith(" ") and k not in fields:
            fields[k.strip()] = v.strip()
    return rc, fields


def verdict(box: Box, path: str) -> tuple[str, dict]:
    """The engine's verdict on the license file at `path`, on this box: ("valid" | "invalid"
    | "unknown", its fields); unknown for an engine that cannot say."""
    rc, fields = engine_status(box, path)
    if "Result" not in fields:
        return "unknown", fields
    return ("valid" if rc == 0 and fields["Result"].startswith("VALID") else "invalid"), fields


# ------------------------------------------------------------------------- files

def _read_json(path: str, limit: int = MAX_LICENSE):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        with os.fdopen(fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                return None
            data = f.read(limit + 1)
    except OSError:
        return None
    if len(data) > limit:
        return None
    try:
        return json.loads(data)
    except ValueError:
        return None


def held_key(box: Box) -> dict | None:
    """The payload of the key the box holds ({} fields checked as the engine names them), or
    None for no key, or a file that is not one."""
    doc = _read_json(box.license_path)
    if not isinstance(doc, dict) or set(doc) != {"payload", "signature"}:
        return None
    p = doc["payload"]
    if not isinstance(p, dict) or p.get("tier") not in TIERS:
        return None
    if not (isinstance(p.get("license_id"), str) and LICENSE_ID.fullmatch(p["license_id"])):
        return None
    if not (isinstance(p.get("device"), str) and TPDEV2.fullmatch(p["device"])):
        return None
    return p


def receipt(box: Box) -> tuple[str, str] | None:
    """What a first key is asked with, from the box's receipt: ("maker_id", id) on a factory
    box, ("acceptance_id", id) for an acceptance made with install.sh; None for none (no
    receipt, or the owner's acceptance from setup: an appliance's key comes from its maker
    record, never from its owner's personal acceptance)."""
    r = _read_json(box.receipt)
    if not isinstance(r, dict):
        return None
    aid = r.get("acceptance_id")
    if not isinstance(aid, str):
        return None
    if r.get("method") == "factory":
        return ("maker_id", aid) if MAKER_ID.fullmatch(aid) else None
    if r.get("method") == "setup" or aid.startswith("maker-") or not ACCEPTANCE_ID.fullmatch(aid):
        return None
    return "acceptance_id", aid


def _sync_dir(directory: str) -> None:
    dfd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def _write_new(path: str, data: bytes, mode: int, uid: int, gid: int, root: bool) -> None:
    """`data` as `path`, whole or not at all: a new file beside it, created with `mode` (so it
    has it before a byte is in it), given its owner, written, synced, renamed over `path`;
    the directory synced."""
    directory = os.path.dirname(path)
    tmp = os.path.join(directory, f".{os.path.basename(path)}.{os.getpid()}.{time.monotonic_ns()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    try:
        os.fchmod(fd, mode)   # the umask took nothing from it
        if root:
            os.fchown(fd, uid, gid)
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
        os.fsync(fd)
        os.close(fd)
        fd = -1
        os.replace(tmp, path)
    except BaseException:
        if fd >= 0:
            os.close(fd)
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    _sync_dir(directory)


STAGED = ".license.json.check"


def _staged(box: Box, data: bytes, directory: str | None = None) -> str:
    """`data` as a new file beside license.json (root:<engine group> 0640, so the engine's user
    reads it as the engine will), for the engine to check before it goes in place; in
    `directory` instead for a check alone."""
    staged = os.path.join(directory or os.path.dirname(box.license_path), STAGED)
    _unstage(staged)   # a stale one; _write_new's rename replaces it anyway
    _write_new(staged, data, 0o640, 0, box.gid(), box.root)
    return staged


def _unstage(staged: str) -> None:
    """Best effort, in a finally: never masks the error the block raised."""
    try:
        os.unlink(staged)
    except OSError:
        pass


SCRATCH_PREFIX = ".license-check."


def _sweep_scratch(box: Box) -> None:
    """Remove check directories a killed run left in the state directory. Called under the
    lock, which every check holds while its directory exists: any one there now is stale."""
    try:
        names = os.listdir(box.state)
    except OSError:
        return
    for name in names:
        if name.startswith(SCRATCH_PREFIX):
            shutil.rmtree(os.path.join(box.state, name), ignore_errors=True)


def put_license(box: Box, doc: dict, held_ok: bool) -> tuple[bool, dict]:
    """{payload, signature}, nothing else, as license.json (root:<engine group> 0640), once the
    engine has checked it: in place when the engine accepts it, or when the box holds no key
    it accepts (`held_ok` False); else not, the held key kept. (written, the engine's fields)."""
    data = (json.dumps({"payload": doc["payload"], "signature": doc["signature"]}, indent=2, sort_keys=True)
            + "\n").encode()
    staged = _staged(box, data)
    try:
        v, fields = verdict(box, staged)
        if v != "valid" and held_ok:
            return False, fields
        os.replace(staged, box.license_path)
        _sync_dir(os.path.dirname(box.license_path))
        return True, fields
    finally:
        _unstage(staged)


def write_secret(box: Box, secret: str) -> None:
    """The link secret, as license-link.secret: root:root 0600 from its creation."""
    _write_new(box.secret_path, (secret + "\n").encode("ascii"), 0o600, 0, 0, box.root)


def _secret_sha256(box: Box) -> str | None:
    """SHA-256 of the secret the box holds (its file as written), None for none."""
    try:
        fd = os.open(box.secret_path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return None
    with os.fdopen(fd, "rb") as f:
        return hashlib.sha256(f.read(256)).hexdigest()


def write_status(box: Box, reply: dict, binding: dict | None = None) -> None:
    """The run's outcome: STATUS_NAME (0600) with the factory binding, the one given or the
    one recorded before (every outcome carries it forward), and PUBLIC_NAME (0644) without."""
    public = {k: reply[k] for k in PUBLIC if reply.get(k) is not None}
    public["at"] = int(box.now())
    prev = last_status(box)
    bind = binding if binding is not None else {k: prev[k] for k in BINDING if isinstance(prev.get(k), str)}
    try:
        _write_new(box.status_path, (json.dumps({**public, **bind}) + "\n").encode(), 0o600, 0, 0, box.root)
        _write_new(box.public_path, (json.dumps(public) + "\n").encode(), 0o644, 0, 0, box.root)
    except OSError as e:
        box.log(f"could not record the license key's state in {box.status_path}: {type(e).__name__}")


def last_status(box: Box) -> dict:
    s = _read_json(box.status_path)
    return s if isinstance(s, dict) else {}


class _Locked:
    """One ask at a time (install.sh and the timer): an flock on root's file in the state dir."""

    def __init__(self, box: Box):
        self.path, self.fd = os.path.join(box.state, LOCK_NAME), None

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
                    raise Refused("another ask for the license key is still running") from None
                time.sleep(0.5)

    def __exit__(self, *exc):
        if self.fd is not None:
            os.close(self.fd)


# ------------------------------------------------------------------------- the server

def _no_redirect():
    class Refuse(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    return urllib.request.build_opener(Refuse)


def post(url: str, body: dict) -> tuple[int, bytes]:
    """POST `body` as JSON to an https `url`: (status, the answer); 0 for no answer. No
    redirect is followed: the answer may carry the link secret."""
    if not url.startswith("https://"):
        return 0, b""
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"content-type": "application/json",
                                          "user-agent": "teaport-license-key"})
    try:
        with _no_redirect().open(req, timeout=NET_SECS) as r:  # noqa: S310 -- https only
            return r.status, r.read(MAX_LICENSE + 4096)
    except urllib.error.HTTPError as e:
        try:
            return e.code, e.read(65536)
        except OSError:
            return e.code, b""
    except (OSError, ValueError):
        return 0, b""


def ask(box: Box, body: dict) -> tuple[int, dict]:
    status_code, data = box.net(f"{API}/license", body)
    try:
        answer = json.loads(data) if status_code else {}
    except ValueError:
        answer = {}
    return status_code, answer if isinstance(answer, dict) else {}


def _said(answer: dict) -> dict:
    """The server's refusal, as this says it: its code, its message (printable, cut short) and
    its licensing contact (its own field, else the address its message names)."""
    code = answer.get("error") if isinstance(answer.get("error"), str) and SERVER_CODE.fullmatch(answer["error"]) else None
    raw = answer.get("message")
    msg = raw if isinstance(raw, str) else ""
    msg = "".join(ch for ch in msg if ch.isprintable())[:500]
    contact = answer.get("contact") if isinstance(answer.get("contact"), str) else None
    if not (contact and CONTACT.fullmatch(contact)):
        found = CONTACT.search(msg)
        contact = found.group(0) if found else None
    out = {"why": code, "message": msg}
    if contact:
        out["contact"] = contact
    ver = answer.get("eula_version")
    if isinstance(ver, str) and re.fullmatch(r"[0-9A-Za-z._-]{1,32}", ver):
        out["eula_version"] = ver
    return out


def _document(answer: dict, device: str, tier: str, license_id: str | None = None) -> dict | None:
    """{payload, signature} out of an answer, when it is a key of `tier` for `device` (and of
    `license_id`, for a renewal); None when it is not."""
    p, sig = answer.get("payload"), answer.get("signature")
    if not isinstance(p, dict) or not (isinstance(sig, str) and len(sig) < MAX_LICENSE and SIGNATURE.fullmatch(sig)):
        return None
    if p.get("tier") != tier or p.get("device") != device:
        return None
    if not (isinstance(p.get("license_id"), str) and LICENSE_ID.fullmatch(p["license_id"])):
        return None
    if license_id is not None and p["license_id"] != license_id:
        return None
    return {"payload": p, "signature": sig}


def _summary(doc: dict) -> dict:
    p = doc["payload"]
    return {"license_id": p["license_id"], "tier": p["tier"], "expires_at": p.get("expires_at")}


def _refusal(status_code: int, answer: dict, what: str) -> dict:
    said = _said(answer)
    if status_code == 503 and said["why"] == "license_unavailable":
        return {"state": UNAVAILABLE, **said,
                "message": "the license server cannot issue license keys yet: the engine runs without one "
                           "(its default is warn), and the box asks again every day"}
    if status_code == 409 and said["why"] == "eula_changed":
        return {"state": EULA_CHANGED, **said}
    if status_code in (400, 403, 404, 409) and said["why"] not in (None, "conflict"):
        return {"state": REFUSED, **said}
    return {"state": UNREACHABLE, "why": said["why"] or (str(status_code) if status_code else "no_answer"),
            "message": f"the license server could not be asked for {what} now "
                       f"(HTTP {status_code or 'none'}): the box asks again every day"}


# ------------------------------------------------------------------------- fetch

def fetch(box: Box) -> dict:
    """Ask for this box's key, or renew the one it holds (the module comment). The outcome is
    recorded inside the lock: a run that follows sees it."""
    os.makedirs(box.state, exist_ok=True)
    with _Locked(box):
        reply = _fetch(box)
        problem = mode_problem(env_file(box.engine_env).get("VOX_LICENSE_MODE"))
        if problem:
            reply["mode_problem"] = problem
        write_status(box, reply)
    if reply["state"] in (KEPT_VALID, FATAL):
        box.log(reply["message"])
    return reply


def _kept_valid(held: dict, fields: dict, what: str) -> dict:
    return {"state": KEPT_VALID, "why": "new_key_refused_here", "license_id": held["license_id"],
            "tier": held["tier"], "expires_at": held.get("expires_at"),
            "message": f"the license server's {what} is not one this engine accepts "
                       f"({fields.get('Result', 'no verdict')}): kept the key this box holds, which it accepts"}


def _write(box: Box, doc: dict, held: dict | None, held_ok: bool, ok: dict, what: str) -> dict:
    """put_license, said: `ok` when the new key went in, KEPT_VALID when the held one stayed."""
    written, fields = put_license(box, doc, held_ok)
    # written False is put_license's `v != "valid" and held_ok`: held_ok, so held is a key.
    return ok if written else _kept_valid(cast(dict, held), fields, what)


def _fetch(box: Box) -> dict:
    if os.path.islink(box.license_path):
        # Installed by hand, as a link to wherever: whatever it points to is the owner's.
        return {"state": KEPT, "why": "symlink",
                "message": f"{box.license_path} is a symbolic link (a key installed by hand): never replaced here"}
    device, why = device_id(box)
    if not device:
        if why == NO_KEYS:
            return {"state": NONE, "why": "no_license_keys", "message": why}
        return {"state": FAILED, "why": "no_device_id", "message": why}
    held = held_key(box)
    if held and held["tier"] == "commercial":
        # A customer's key, installed by hand: Teaspoon AI renews it, by hand.
        return {"state": KEPT, "why": "commercial", "license_id": held["license_id"], "tier": "commercial",
                "expires_at": held.get("expires_at"),
                "message": "a commercial license key, installed by hand: Teaspoon AI renews it"}
    held_ok = bool(held) and verdict(box, box.license_path)[0] == "valid"
    if held and held["device"] != device:
        if held_ok:
            # The engine accepts it here: this read of the device id was the odd one out (a GPU
            # not ready, say). Nothing is asked: a misread never takes a device slot.
            return {"state": KEPT, "why": "device_id_misread", "license_id": held["license_id"],
                    "tier": held["tier"], "expires_at": held.get("expires_at"),
                    "message": f"the device id read {device} this time, but the engine accepts the key this box "
                               "holds: kept, nothing asked"}
        # The engine refuses it here too: a new device (a module or GPU swap). Read once more:
        # only an id that reads the same twice is asked for.
        again, _ = device_id(box)
        if again != device:
            return {"state": FAILED, "why": "device_id_unstable", "license_id": held["license_id"],
                    "message": "this box's device id read differently twice: nothing asked; the box asks again next time"}
        held = None
    first = receipt(box)
    # A factory box asks with its maker record, a key or none: the first issue, a re-ask of
    # the same record, or the move of the box's key to a newer record of it (provisioned again).
    # A refusal of the record (past its time, revoked) leaves a box that holds its key to renew it.
    if first and first[0] == "maker_id":
        out = _appliance(box, first[1], device, held, held_ok)
        if out["state"] in (ISSUED, RENEWED, KEPT_VALID, FATAL) or not held:
            return out
        box.log(f"the factory record gets no key now ({out.get('why')}): renewing the key the box holds")
        first = None
    if held:
        status_code, answer = ask(box, {"license_id": held["license_id"], "device": device})
        if status_code == 200:
            doc = _document(answer, device, held["tier"], held["license_id"])
            if doc is None:
                return {"state": FAILED, "why": "bad_answer", "license_id": held["license_id"],
                        "message": "the license server answered something that is not this box's key: kept the one it has"}
            return _write(box, doc, held, held_ok, {"state": RENEWED, **_summary(doc), "message": "renewed"},
                          "renewed key")
        said = _said(answer)
        if status_code == 409 and said["why"] == "eula_changed" and first and first[0] == "acceptance_id":
            # The key's own acceptance is of an older license; the box's receipt may hold the
            # acceptance of the current one (install.sh asked again), which renews it (the
            # Worker's personalLicense: the key the device holds under that person, another year).
            status_code, answer = ask(box, {"acceptance_id": first[1], "device": device})
            if status_code == 200:
                doc = _document(answer, device, "personal")
                if doc is None:
                    return {"state": FAILED, "why": "bad_answer", "license_id": held["license_id"],
                            "message": "the license server answered something that is not this box's key: kept the one it has"}
                return _write(box, doc, held, held_ok, {"state": RENEWED, **_summary(doc),
                              "message": "renewed under the acceptance of the current license"}, "renewed key")
            said = _said(answer)
        if not ((status_code == 404 and said["why"] == "unknown_license")
                or (status_code == 403 and said["why"] == "released")):
            out = _refusal(status_code, answer, "a renewal")
            out.update(license_id=held["license_id"], tier=held["tier"], expires_at=held.get("expires_at"))
            if out["state"] == EULA_CHANGED:
                out["message"] = (f"the engine license changed{' to v' + out['eula_version'] if out.get('eula_version') else ''}: "
                                  "run install.sh again to read and accept it; the key the box holds works until it expires")
            elif out["state"] == REFUSED:
                out["message"] = f"the license server refuses to renew this box's key: {out['message']}"
            return out
        box.log(f"the license server has no key {held['license_id']} for this box any more ({said['why']}): asking for a new one")
    if not first:
        return {"state": NONE, "why": "no_acceptance",
                "message": "this box has no acceptance to ask for a key with (an appliance's key comes from "
                           "the factory; a commercial one is installed with install.sh --license-file)"}
    status_code, answer = ask(box, {"acceptance_id": first[1], "device": device})
    if status_code == 200:
        doc = _document(answer, device, "personal")
        if doc is None:
            return {"state": FAILED, "why": "bad_answer",
                    "message": "the license server answered something that is not a personal key for this box: nothing written"}
        return _write(box, doc, held, held_ok, {"state": ISSUED, **_summary(doc), "message": "issued"}, "new key")
    out = _refusal(status_code, answer, "a key")
    if out["state"] == EULA_CHANGED:
        out["message"] = (f"the engine license changed{' to v' + out['eula_version'] if out.get('eula_version') else ''} "
                          "since it was accepted on this box: run install.sh again to read and accept it")
    return out


def _bind(box: Box, maker_id: str, lid: str, secret: str) -> None:
    """Record, before the secret is written, that this box writes `maker_id`'s secret for key
    `lid` (the binding, STATUS_NAME): what a later re-ask of the record is checked against.
    Raises when it cannot be recorded: the secret is then not written either."""
    prev = last_status(box)
    rec = {k: prev[k] for k in PUBLIC if prev.get(k) is not None}
    rec.update(at=int(box.now()), maker_id=maker_id, secret_for=lid,
               secret_sha256=hashlib.sha256((secret + "\n").encode("ascii")).hexdigest())
    _write_new(box.status_path, (json.dumps(rec) + "\n").encode(), 0o600, 0, 0, box.root)


def _bound(box: Box, maker_id: str, lid: str) -> bool:
    """This box wrote `maker_id`'s secret for key `lid`, and holds it still, unchanged."""
    b = last_status(box)
    return (b.get("maker_id") == maker_id and b.get("secret_for") == lid
            and isinstance(b.get("secret_sha256"), str) and b["secret_sha256"] == _secret_sha256(box))


def _appliance(box: Box, maker_id: str, device: str, held: dict | None, held_ok: bool) -> dict:
    """A factory box's key, with its maker record (worker/src/index.js, applianceLicense)."""
    status_code, answer = ask(box, {"maker_id": maker_id, "device": device})
    if status_code != 200:
        return _refusal(status_code, answer, "this box's appliance key")
    doc = _document(answer, device, "appliance")
    if doc is None:
        return {"state": FATAL, "why": "bad_answer",
                "message": "the license server answered something that is not this box's appliance key: "
                           "nothing written; provision the box again"}
    lid = doc["payload"]["license_id"]
    secret = answer.get("link_secret")
    if secret is None:
        # Only the first issue (or a move) answers a secret. Without one, this is the same
        # record asking again, which is fine only when this box wrote that record's secret
        # for this key before and holds it still (the binding); anything else (someone asked
        # with the maker id first, a key issued before the server kept secrets) is a box
        # that cannot link its owner: a failed provisioning.
        if _bound(box, maker_id, lid):
            return _write(box, doc, held, held_ok, {"state": RENEWED, **_summary(doc),
                          "message": "signed again for this factory record (its link secret is the one already on the box)"},
                          "re-signed key")
        return {"state": FATAL, "why": "no_link_secret", "license_id": lid,
                "message": "the license server issued this box's appliance key without its link secret "
                           "(the maker record had asked before): nothing written; this is a failed "
                           "provisioning: provision the box again, and never seal it"}
    if not (isinstance(secret, str) and SECRET.fullmatch(secret)):
        return {"state": FATAL, "why": "bad_link_secret", "license_id": lid,
                "message": "the license server answered a link secret that is not one: nothing written; "
                           "provision the box again"}
    # The binding, then the secret, then the key: a box holding the key without its secret
    # could never link its owner, while a secret without the key is put right by asking
    # again (the binding says it is this record's). The secret goes in whatever the engine
    # says of the key: the server now knows only it.
    try:
        _bind(box, maker_id, lid, secret)
        write_secret(box, secret)
    except OSError as e:
        # The server has minted the secret (and keeps only its hash): this box cannot link
        # its owner without it, and the record answers no other. A failed provisioning.
        return {"state": FATAL, "why": "secret_not_written", "license_id": lid,
                "message": f"the license server minted this box's link secret, but it could not be written "
                           f"({type(e).__name__}: {e.strerror or 'error'}): this is a failed provisioning: "
                           "provision the box again, and never seal it"}
    return _write(box, doc, held, held_ok, {"state": ISSUED, **_summary(doc), "message": "issued, with its link secret"},
                  "appliance key")


# ------------------------------------------------------------------------- install

def _read_file(path: str) -> bytes:
    try:
        with open(path, "rb") as f:
            data = f.read(MAX_LICENSE + 1)
    except OSError as e:
        raise Refused(f"cannot read {path}: {e.strerror or type(e).__name__}") from None
    if len(data) > MAX_LICENSE:
        raise Refused(f"{path} is larger than 64 KiB: not a license file")
    try:
        doc = json.loads(data)
    except ValueError:
        raise Refused(f"{path} is not JSON: not a license file") from None
    if not isinstance(doc, dict) or set(doc) != {"payload", "signature"}:
        raise Refused(f"{path} is not a license file: it must hold exactly payload and signature")
    return data


def install(box: Box, path: str, apply: bool = True) -> dict:
    """A license file a customer got by hand (a commercial key), installed only once this
    box's engine says it is valid here: copied as license.json beside it first (0640, so the
    engine's user reads it as the engine will), checked with `voxtral --license-status
    --license-file`, then renamed into place. A file the engine refuses changes nothing.
    `apply` False: the check alone (install.sh's, before a run changes anything)."""
    data = _read_file(path)
    if not os.path.isfile(box.engine):
        raise CannotCheck(f"no engine at {box.engine} to check the license file with")
    os.makedirs(box.state, exist_ok=True)
    with _Locked(box):
        # A check alone stages in a directory of its own in the state directory (root's,
        # 0750 to the engine's group), never in /etc/teaport: on a fresh box a run checks
        # before anything has made /etc/teaport, and an aborted run leaves it as it was.
        # A run killed with its directory in place (SIGKILL, a power cut) left it: gone now.
        _sweep_scratch(box)
        scratch = staged = None
        try:
            if not apply:
                scratch = tempfile.mkdtemp(prefix=SCRATCH_PREFIX, dir=box.state)
                os.chmod(scratch, 0o750)
                if box.root:
                    os.chown(scratch, 0, box.gid())
            staged = _staged(box, data, scratch)
            v, fields = verdict(box, staged)
            if v == "unknown":
                raise CannotCheck("this engine cannot check a license file (an engine before license keys): "
                                  "update the engine first (install.sh --only engine)")
            if v != "valid":
                raise Refused(f"the engine refuses {path} on this box: {fields['Result']}"
                              + (f" (this device: {fields['This device']})" if fields.get("This device") else ""))
            if apply:
                os.replace(staged, box.license_path)
                _sync_dir(os.path.dirname(box.license_path))
        finally:
            # Whatever failed, and however: nothing left behind, and the error raised stays
            # the one this says (a refusal is exit 2, not an OSError of the clean-up's).
            if staged:
                _unstage(staged)
            if scratch:
                shutil.rmtree(scratch, ignore_errors=True)
        what = f"{fields.get('License id', '?')} ({fields.get('Tier', '?')}), expires {fields.get('Expires', '?')}"
        if not apply:
            return {"state": VALID, "license_id": fields.get("License id"), "message": f"valid here: {what}"}
        reply = {"state": INSTALLED, "license_id": fields.get("License id"), "tier": fields.get("Tier"),
                 "message": f"installed: {what}"}
        write_status(box, reply)
    return reply


# ------------------------------------------------------------------------- main

def _args(argv: list[str]) -> dict:
    out, i = {}, 0
    names = {"--run-user": "run_user", "--engine": "engine", "--engine-env": "engine_env",
             "--state": "state", "--file": "file"}
    while i < len(argv):
        if argv[i] not in names or i + 1 >= len(argv) or not argv[i + 1]:
            raise Refused(f"unknown argument {argv[i]!r}")
        out[names[argv[i]]] = argv[i + 1]
        i += 2
    return out


def main(argv: list[str] | None = None, box: Box | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    def reply(obj, rc):
        sys.stdout.write(json.dumps(obj) + "\n")
        sys.stdout.flush()
        return rc
    if box is None and os.geteuid() != 0:
        return reply({"state": FAILED, "why": "not_root", "message": "run as root"}, 2)
    try:
        if not argv or argv[0] not in ("fetch", "install", "check"):
            raise Refused("usage: license_key.py fetch|install|check [--file PATH] [--run-user U] [--engine BIN] "
                          "[--engine-env FILE] [--state DIR]")
        a = _args(argv[1:])
        if box is None:
            box = Box(**{k: v for k, v in a.items() if k != "file"})
        if argv[0] in ("install", "check"):
            if not a.get("file"):
                raise Refused(f"{argv[0]} needs --file PATH")
            return reply(install(box, a["file"], apply=argv[0] == "install"), 0)
        r = fetch(box)
        return reply(r, FATAL_EXIT if r["state"] == FATAL else 0)
    except CannotCheck as e:
        return reply({"state": REFUSED, "why": "cannot_check", "message": str(e)}, CANNOT_CHECK_EXIT)
    except Refused as e:
        return reply({"state": REFUSED, "why": "refused", "message": str(e)}, 2)
    except Exception as e:  # noqa: BLE001 -- by its type alone: an answer may hold the secret
        return reply({"state": FAILED, "why": "error", "message": type(e).__name__}, 1)


if __name__ == "__main__":
    sys.exit(main())
