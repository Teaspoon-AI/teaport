#
# teaport — factory reset at the box's text console (#511): the way back from a forgotten
# owner password, and from anything else that leaves a box unusable. The appliance has no
# reset button, so this is its one physical way back.
#
# WHO MAY RESET. Only someone at the box. The screen, the speaker and the microphone are
# driven by the brain, the engine and the avatar, which all run as the run user, the
# agent's account: a code the box showed or said would be readable by a compromised agent,
# which could then reset the login and have sudo. Settings and the network are the run
# user's too. What the run user cannot reach is the text console: this runs as root from
# its own unit (teaport-factory-reset.service) at boot, before the sign-in prompt, and
# reads the key presses from tty1. No sudoers line names it, and none may.
#
# WHAT IT OFFERS. At boot, only while a USB keyboard is attached (usb_keyboard: a box
# without one boots with no wait at all), it switches the display to tty1 (chvt) and says
# "Press R within 10 seconds for a factory reset". R brings a plain warning that
# everything on the box will be erased; the person then types RESET, and nothing else
# goes ahead. A box the factory did not seal with a baseline (below) is not offered it.
#
# WHAT A RESET DOES. The box goes back to the state the factory seal left it in, and the
# next owner sets it up again from the setup page (Wi-Fi, a new login, the license, the AI
# account). It is a whole factory reset, not a password reset: whoever has the box in
# hand must end up with an empty box, never with sudo over the last owner's
# conversations, keys and accounts.
#   * the owner's login: the `teaport` account, its group and its home go, and the login's
#     pending marker is written again, so the setup page offers "Create your login" once
#     more (login_apply.py);
#   * the run user's whole home is emptied and replaced by the seal's copy of it (the
#     baseline): the agent's config as the factory left it, the starter key and its
#     records, first boot not done. Memory, the workspace, conversations, recordings,
#     paired phones, the owner's AI key, SIP and Discord secrets, and anything an agent
#     left there to start again (user units, shell files, programs) all go with it, and
#     so does the run user's crontab;
#   * a recordings or audio dump directory the owner set outside that home goes too;
#   * /etc/teaport's settings files (brain.env, engine.env, bridge.env, local-audio.env)
#     are the baseline's again, and the Settings backups of them (*.bak-*) go; the box's
#     voice (TTS_VOICE, TTS_LANGUAGE) is left unset whatever the baseline's copy says, so
#     the next owner's first setup chooses it (box_voice.py, #558);
#   * the time zone goes back to Etc/UTC, the one the box ships on, so the next owner's
#     first setup takes their phone's (box_timezone.py, #558);
#   * new tokens: GATEWAY_TOKEN, which also ends every Settings session (they are keyed
#     on it, settings_access.py), and OpenClaw's own gateway.auth.token, written
#     everywhere the installer writes them (brain.env, bridge.env, OpenClaw's token file
#     ~/.config/teaport/openclaw_token, which openclaw.json refers to, and the Talk token
#     in the shape openclaw.json has it: openclaw-talk-token where it refers to that file,
#     else a plain token);
#   * the license (#465): the owner's acceptance, a queued one and the link state go, and
#     the license step's pending marker is written again. The box's engine key and its
#     link secret stay (the server moves the link to the next owner's acceptance). A
#     handover that is not settled (license-handover) is finished first, or the reset is
#     refused: removing it part-way would strand the box's link;
#   * saved Wi-Fi networks, the front door's certificate authority (Caddy makes a new one
#     at its next start: every phone must trust the new one), and every authorized_keys
#     of root and the run user;
#   * the journal: rotated and emptied. One line then says a factory reset happened, and
#     when. Nothing says what it removed.
# What stays: the release (/opt/teaport, the engine, the models, /var/lib/teaport's
# release state; the agent's runtime in the home is the seal's, as the appliance's own
# updates, `--only brain`, never change it, and the docs in its wiki are written again), the box's identity and name, the printed setup password
# (wifi-setup.env), the engine's license and link secret, the signing trust anchors.
# Not undone: what an owner changed as an administrator, with sudo, outside teaport's own
# files (other accounts, packages, system settings). That needs a re-flash.
#
# THE BASELINE. The factory seal (teaport-factory) writes it, root's alone (0700), once
# the box is sealed:
#   BASELINE_DIR/baseline.json   {"format": 1, "run_user": "<the run user>"}
#   BASELINE_DIR/home.tar        the run user's home, as sealed, its paths relative to it
#   BASELINE_DIR/etc/<name>.env  each of ENV_NAMES the sealed box has
# Its tokens are not used (new ones are made), so the seal may leave them out.
#
# SAFE AGAINST THE RUN USER. The unit runs before anything of the run user's can (its
# services, its user manager, cron, at, sshd). Root empties the run user's home with GNU
# rm, which follows no link, needs no write permission and has no depth limit, so nothing
# planted there -- a link, a directory without write permission, a deep tree -- stops it
# or leads it elsewhere; it stays on the home's filesystem. The copy is then unpacked AS
# the run user (setpriv). Values read from
# brain.env (where recordings are) are used only as the run user, and only for a
# directory that user owns. Nothing runs with /etc/teaport's environment.
#
# INTERRUPTED. The in-progress marker is written before the first removal, with what the
# reset read from the old settings; a boot that finds it finishes the reset without
# asking again, so a power cut mid-way never leaves a half-reset box that looks set up.
# The login's pending marker is written right after the login goes, so a box that cannot
# finish still offers "Create your login".
#
# Run by its unit as /usr/bin/python3 /usr/lib/teaport/factory_reset.py console, on the
# SYSTEM python (the package's root-owned copy). Standard library only. Tests run Reset
# against a pretend root directory and pretend tools.
#
import grp
import json
import os
import pwd
import re
import secrets
import select
import shutil
import stat
import subprocess
import sys
import tarfile
import termios
import time

FORMAT = 1
BASELINE_DIR = "/var/lib/teaport-reset"
IN_PROGRESS = BASELINE_DIR + "/in-progress"
ETC = "/etc/teaport"
ENV_NAMES = ("brain.env", "engine.env", "bridge.env", "local-audio.env")
USERNAME = "teaport"                                   # login_apply.USERNAME
LOGIN_PENDING = "/var/lib/teaport-owner/pending"       # login_apply.PENDING_PATH
LICENSE_PENDING = "/var/lib/teaport-owner/license-pending"   # license_accept.GATE_PATH
STATE = "/var/lib/teaport"
# The owner's license records (license_accept.py, license_link.py). The engine's own
# files (license_accept.PROTECTED, license-key*.json) are not listed: they stay.
LICENSE_OWNER_FILES = ("eula-accepted.json", "eula-queued.json", "license-link.json",
                       ".eula-accept.lock")
HANDOVER = STATE + "/license-handover"                 # license_link.HANDOVER_PATH
HANDOVER_UNIT = "teaport-license-owner.service"
HANDOVER_SECS = 60
# Caddy's data (install.sh's CADDY_PKI and CADDY_LEAVES): the CA, and the leaf
# certificates it signed, which would otherwise be served on, chained to the old CA.
CADDY_DATA = "/var/lib/caddy/.local/share/caddy"
CADDY_CA_DIRS = ("pki/authorities/local", "certificates/local")
BRAIN_UNIT = "teaport-brain.service"
# What runs as the run user or reads its files; stopped before anything is removed (at
# boot the unit runs before them, so this matters only to a resumed or a manual run).
RUN_UNITS = ("teaport-brain.service", "teaport-local-audio.service", "teaport-sip.service",
             "teaport-discord-bridge.service", "teaport-engine.service",
             "teaport-wifi-setup.service", "teaport-oled-avatar.service", "caddy.service")
# Settings naming a directory of the owner's data, which may be outside the home.
DATA_DIRS = ("TEAPORT_CALL_RECORDING_DIR", "TEAPORT_AUDIO_DUMP")
# The docs in OpenClaw's memory wiki are the release's: the restored home has the seal's,
# so they are written again (as the package's postinst does).
DOCS_WIKI_SYNC = "/usr/lib/teaport/docs-wiki-sync"
DOCS_SYNC_SECS = 300   # postinst's own limit for it
# If an update ever writes into the run user's home (the plugin, the SIP gateway, ~/.local
# -- today's appliance update, install.sh --only brain, does not), a reset would put back
# the seal's older copy of it: such an update must be followed here.
# OpenClaw's gateway unit, where its own token may also be set (Environment=).
OPENCLAW_UNIT = ".config/systemd/user/openclaw-gateway.service"
TOOL_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}
TOOL_SECS = 120
# The console.
PROMPT_SECS = 10
CONFIRM_SECS = 120
WORD = "RESET"
# Linux input key codes a keyboard has (a USB audio device's buttons do not): R and Enter.
KEY_R, KEY_ENTER = 19, 28
_ENV_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$")   # settings.ENV_LINE


class Refused(Exception):
    """A reset this box cannot do, or a step it could not take; said on the console."""


def run_tool(argv: list[str], stdin: bytes | None = None, secs: float = TOOL_SECS) -> int:
    try:
        return subprocess.run(argv, input=stdin, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=secs,
                              env=TOOL_ENV).returncode
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return 127


def tool_output(argv: list[str]) -> str:
    try:
        return subprocess.run(argv, capture_output=True, timeout=TOOL_SECS,
                              env=TOOL_ENV).stdout.decode(errors="replace")
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return ""


def env_value(text: str, key: str) -> str:
    """`key`'s value in an env file's text, as systemd reads it (quotes dropped)."""
    value = ""
    for line in text.splitlines():
        m = _ENV_LINE.match(line)
        if m and m.group(1) == key:
            value = m.group(2).strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
    return value


# The box's voice (brain.env): never restored from the seal's copy (restore_etc).
VOICE_KEYS = ("TTS_VOICE", "TTS_LANGUAGE")
# The zone a box ships on (box_timezone.SHIPPED): the next owner's first setup sets the
# phone's zone only while the box is still on it (box_timezone.unset, #558).
SHIPPED_ZONE = "Etc/UTC"
LOCALTIME = "/etc/localtime"
ZONEINFO = "/usr/share/zoneinfo"


def without_env_keys(text: str, keys) -> str:
    """`text` without its lines for `keys` (every other line as it was)."""
    lines = [ln for ln in text.splitlines()
             if not ((m := _ENV_LINE.match(ln)) and m.group(1) in keys)]
    return "\n".join(lines) + ("\n" if lines else "")


def set_env_value(text: str, key: str, value: str) -> str:
    """`text` with `key` set to `value`: its lines for `key` dropped, one appended."""
    return without_env_keys(text, (key,)) + f"{key}={value}\n"


# Run as the run user: OpenClaw's config gets the new tokens, the way install.sh writes them
# (openclaw_token_refs, #544): each in a private file of its own, openclaw.json holding a
# file reference to it, never the token; the Talk token only where it is one already. The
# files first, so no reference ever points at a missing one. The providers' names are install.sh's (GATEWAY_TOKEN_SECRET,
# TALK_TOKEN_SECRET), so a later install sees the references as its own. The file is
# OpenClaw's own JSON; one that does not parse is left alone (and said so: exit 3).
_SET_TOKENS = r"""
import json, os, re, shlex, sys
path, tokfile, unit, talkfile = sys.argv[1:5]
talk, gw = sys.stdin.read().split("\n")[:2]   # on stdin: never in a process listing
if not os.path.exists(path):
    sys.exit(0)          # no host OpenClaw on this box: nothing to give a token
try:
    with open(path) as f:
        cfg = json.load(f)
except (OSError, ValueError):
    sys.exit(3)
def put(p, text):
    tmp = p + ".reset-tmp"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.write(text)
    os.replace(tmp, p)
def ref(alias, file):
    cfg.setdefault("secrets", {}).setdefault("providers", {})[alias] = {
        "source": "file", "path": file, "mode": "singleValue"}
    return {"source": "file", "provider": alias, "id": "value"}
for f in (tokfile, talkfile):
    os.makedirs(os.path.dirname(f), mode=0o700, exist_ok=True)
put(tokfile, gw + "\n")
cfg.setdefault("gateway", {}).setdefault("auth", {})["token"] = ref("teaport-gateway-token", tokfile)
prov = cfg.get("talk", {}).get("realtime", {}).get("providers", {}).get("teaport")
# The Talk token keeps the shape the box has: a reference only where the installer wrote
# one, with the plugin that reads it. A box updated through the brain package alone keeps
# the plugin it had, which may read only a plain `token`.
if isinstance(prov, dict):
    key = prov.get("apiKey")
    if isinstance(key, dict) and key.get("provider") == "teaport-talk-token":
        put(talkfile, talk + "\n")
        prov.pop("token", None)
        prov["apiKey"] = ref("teaport-talk-token", talkfile)
    else:
        prov["token"] = talk
put(path, json.dumps(cfg, indent=2))
# The gateway's service: OPENCLAW_GATEWAY_TOKEN taken out, never a new plain token put in
# (the reference wins over it, and the agent can read the unit). install.sh's block, as it is.
# --- gateway unit token: shared by install.sh and the brain's factory reset ---
# OPENCLAW_GATEWAY_TOKEN out of the gateway's systemd service: its unit, the unit's drop-ins
# (<unit>.d/*.conf and any the caller names), the unit's backups beside it (<unit>.bak*),
# the environment files they name, and OpenClaw's own <state dir>/gateway.systemd.env.
# Only regular files under the home, never a link. Each file on its own: one that cannot be
# read or written is reported and the rest go on. Nothing is rewritten that systemd might
# read differently: only a one-line Environment= assignment with no backslash anywhere in
# it (systemd's continuations, comments in them and escapes, also in single quotes, are not
# shlex's), or a one-line KEY= in an environment file. Any other line that names the key,
# a continued one, a comment or another directive included, is left exactly as it is and
# reported, so a check never calls a file clean that may still load the token: also the
# key spelled with an escape, a continued EnvironmentFile= (whose path is not guessed), a
# file that is there but not a regular one under the home and may hold the key or cannot
# be read, an environment file whose quotes
# do not close on each line, and a file with a carriage return alone. Lines without the key
# are never touched. Results: (kind, path, why), kind "unit" or "env" for a
# file whose assignments were (with "strip") or would be taken out, "skipped" for one that
# could not be checked or holds the key where it is not changed.
_glob = __import__("glob")
KEY = "OPENCLAW_GATEWAY_TOKEN"
LEFT = "OPENCLAW_GATEWAY_TOKEN on a line left as it is (take it out by hand)"
def _escaped_key(text):
    # A backslash that might spell the key some other way: as an escape reads it, as a
    # continuation joins it, or as a shell-like quote drops it. Any of them: reported.
    if "\\" not in text:
        return False
    joined = re.sub(r"\\\r?\n", "", text)
    if KEY in joined or KEY in re.sub(r"\\(.)", r"\1", joined) or KEY in text.replace("\\", ""):
        return True
    try:
        return KEY in joined.encode("utf-8", "surrogateescape").decode("unicode_escape")
    except (UnicodeError, ValueError):
        return True
def _quotes_close(line):
    bare = re.sub(r"\\.", "", line)
    return bare.count('"') % 2 == 0 and bare.count("'") % 2 == 0
def _quote(a):
    return a if re.fullmatch(r"[^\s\"'\\]+", a) else '"' + a.replace('"', '\\"') + '"'
def _groups(text):
    # Physical lines grouped as continued lines; a line goes on when it ends (before a
    # carriage return) in an odd run of backslashes. Wider than systemd on purpose: a
    # group of several lines is never rewritten, only reported.
    groups, cur = [], []
    for raw in text.split("\n"):
        cur.append(raw)
        body = raw.rstrip("\r")
        if (len(body) - len(body.rstrip("\\"))) % 2 == 1:
            continue
        groups.append(cur)
        cur = []
    if cur:
        groups.append(cur)
    return groups
def _doubtful(groups, i):
    # After a line that ends in a backslash and then blanks, which some readers take as a
    # continuation and systemd does not: not rewritten either.
    if i == 0:
        return False
    body = groups[i - 1][-1].rstrip()
    return (len(body) - len(body.rstrip("\\"))) % 2 == 1
def _strip_unit(text):
    out, changed, files, odd = [], False, [], []
    groups = _groups(text)
    for i, group in enumerate(groups):
        if len(group) == 1:
            k, eq, v = group[0].strip().partition("=")
            k = k.strip()
            if eq and k == "EnvironmentFile":
                files.append(v.strip())
        elif any(g.strip().startswith("EnvironmentFile") for g in group):
            odd.append("a continued EnvironmentFile= line, not followed (check its file by hand)")
        if not any(KEY in g for g in group):
            if _escaped_key("\n".join(group)):
                odd.append(LEFT)
            out.extend(group)
            continue
        line = group[0]
        k, eq, v = line.strip().partition("=")
        parts = None
        if (len(group) == 1 and eq and k.strip() == "Environment" and "\\" not in line
                and not _doubtful(groups, i)):
            try:
                parts = shlex.split(v)
            except ValueError:
                parts = None
        if parts is None:
            odd.append(LEFT)
            out.extend(group)
            continue
        kept = [a for a in parts if a.split("=", 1)[0] != KEY]
        if len(kept) == len(parts):   # the key only in another name or in a value
            if any(KEY + "=" in a.split("=", 1)[1] for a in parts if "=" in a):
                odd.append(LEFT)   # a value that carries KEY=...: maybe the token itself
            out.append(line)
            continue
        changed = True
        if kept:   # never an empty Environment=, which resets the ones before it
            lead = line[:len(line) - len(line.lstrip())]
            cr = "\r" if line.endswith("\r") else ""
            out.append(lead + "Environment=" + " ".join(_quote(a) for a in kept) + cr)
    return "\n".join(out), changed, files, odd
def _strip_env(text):
    out, changed, odd = [], False, []
    groups = _groups(text)
    for i, group in enumerate(groups):
        if not any(KEY in g for g in group):
            if _escaped_key("\n".join(group)):
                odd.append(LEFT)
            out.extend(group)
            continue
        m = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", group[0])
        if len(group) == 1 and m and m.group(1) == KEY and "\\" not in group[0] and not _doubtful(groups, i):
            changed = True
            continue
        if not (len(group) == 1 and m and m.group(1) != KEY and "\\" not in group[0]
                and KEY + "=" not in group[0][m.end():]):   # another name, or a value
            odd.append(LEFT)
        out.extend(group)
    return "\n".join(out), changed, [], odd
def _ours(path, home):
    return (os.path.isfile(path) and not os.path.islink(path)
            and os.path.realpath(path).startswith(os.path.realpath(home) + os.sep))
def _put_keep(path, text):
    st = os.stat(path)
    tmp = path + ".teaport-tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, st.st_mode & 0o7777)   # the file's own mode, whatever the umask
    with open(fd, "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
        f.write(text)
    os.replace(tmp, path)
def gateway_unit_token(mode, home, unit, dropins, state_dir):
    results = []
    units = [unit, *sorted(_glob.glob(_glob.escape(unit) + ".d/*.conf")), *dropins,
             *sorted(_glob.glob(_glob.escape(unit) + ".bak*"))] if unit else list(dropins)
    envs = [os.path.join(state_dir, "gateway.systemd.env")]
    def one(kind, path, fn):
        try:
            with open(path, encoding="utf-8", errors="surrogateescape", newline="") as f:
                text = f.read()
            if re.search(r"\r(?!\n)", text):
                results.append(("skipped", path, "a carriage return without a line feed, left as it is"))
                return []
            if (kind == "env" and (KEY in text or _escaped_key(text))
                    and not all(_quotes_close(ln) for ln in text.split("\n"))):
                results.append(("skipped", path, "a quoted value across lines, left as it is"))
                return []
            new, changed, files, odd = fn(text)
            for why in dict.fromkeys(odd):
                results.append(("skipped", path, why))
            if changed:
                if mode == "strip":
                    _put_keep(path, new)
                results.append((kind, path, ""))
            return files
        except (OSError, UnicodeError) as e:
            results.append(("skipped", path, type(e).__name__))
            return []
    def other(path):
        # There, but not ours to change: said when it may hold the key (a system-wide
        # drop-in that names no token, say, is no news), or cannot be read.
        if not os.path.lexists(path):
            return
        try:
            with open(path, encoding="utf-8", errors="surrogateescape", newline="") as f:
                text = f.read()
        except (OSError, UnicodeError):
            text = None
        if text is None or KEY in text or _escaped_key(text):
            results.append(("skipped", path, "not a regular file under the home"))
    for u in dict.fromkeys(p for p in units if p):
        if _ours(u, home):
            envs += one("unit", u, _strip_unit)
        else:
            other(u)
    for e in dict.fromkeys(envs):
        e = e.lstrip("-").replace("%h", home)
        if "%" in e or any(c in e for c in "*?["):
            results.append(("skipped", e, "a pattern"))
        elif _ours(e, home):
            one("env", e, _strip_env)
        else:
            other(e)
    return results
# --- end gateway unit token ---
home = os.path.dirname(os.path.dirname(path))   # path is <home>/.openclaw/openclaw.json
gateway_unit_token("strip", home, unit, [], os.path.join(home, ".openclaw"))
"""


class Ops:
    """The tools a reset uses; tests replace them. `root` prefixes every system path."""

    def __init__(self, root: str = "/"):
        self.root = root

    def path(self, p: str) -> str:
        return os.path.join(self.root, p.lstrip("/"))

    def run_user(self) -> str:
        return tool_output(["systemctl", "show", "-p", "User", "--value", BRAIN_UNIT]).strip()

    def account(self, name: str):
        try:
            return pwd.getpwnam(name)
        except KeyError:
            return None

    def has_group(self, name: str) -> bool:
        try:
            grp.getgrnam(name)
            return True
        except KeyError:
            return False

    def tool(self, argv: list[str], stdin: bytes | None = None) -> int:
        return run_tool(argv, stdin)

    def as_user(self, user, argv: list[str], stdin: bytes | None = None,
                secs: float = TOOL_SECS) -> int:
        """`argv` as the run user (`user` a pwd entry), with nothing of root's environment."""
        return run_tool(["setpriv", f"--reuid={user.pw_uid}", f"--regid={user.pw_gid}",
                         "--init-groups", "--", "env", "-i", f"HOME={user.pw_dir}",
                         f"USER={user.pw_name}", f"LOGNAME={user.pw_name}",
                         "PATH=/usr/bin:/bin", *argv], stdin, secs)

    def wifi_profiles(self) -> list[str]:
        out = tool_output(["nmcli", "-t", "-f", "UUID,TYPE", "connection", "show"])
        return [ln.split(":")[0] for ln in out.splitlines()
                if ln.endswith(":802-11-wireless")]

    def log(self, text: str) -> None:
        run_tool(["logger", "-t", "teaport-factory-reset", text])

    def sleep(self, secs: float) -> None:
        time.sleep(secs)

    def chown(self, path: str, uid: int, gid: int) -> None:
        os.chown(path, uid, gid)


class Reset:
    def __init__(self, ops: Ops, say=print):
        self.ops, self.say = ops, say
        self.started = False   # the in-progress marker is written: the box is part-way

    # -- what the box has -----------------------------------------------------------
    def baseline(self) -> dict:
        """The seal's baseline, checked; Refused when the box has none it can use."""
        d = self.ops.path(BASELINE_DIR)
        try:
            st = os.lstat(d)
            with open(os.path.join(d, "baseline.json")) as f:
                meta = json.load(f)
        except (OSError, ValueError):
            raise Refused("this device has no factory baseline to go back to") from None
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077:
            raise Refused("the factory baseline is not root's alone")
        if not isinstance(meta, dict) or meta.get("format") != FORMAT:
            raise Refused("the factory baseline is in a format this release does not know")
        run = meta.get("run_user")
        if not isinstance(run, str) or run != self.ops.run_user():
            raise Refused("the factory baseline is for another run user")
        user = self.ops.account(run)
        if user is None or run == USERNAME or user.pw_uid == 0:
            raise Refused("the run user the baseline names is not an account here")
        if not os.path.isfile(os.path.join(d, "home.tar")):
            raise Refused("the factory baseline has no home copy")
        if self.mounts_under(user.pw_dir):
            # said so it can be done at the console, with no login: also when a reset
            # part-way finds a disk that was not there before
            raise Refused("a disk is mounted inside the device's storage: unplug every USB "
                          "disk from the device, then restart it")
        return {"dir": d, "user": user}

    def mounts_under(self, home: str) -> list[str]:
        """Mount points inside `home` (mountinfo's fifth field, octal escapes undone)."""
        home = os.path.normpath(home)
        out = []
        for line in _read(self.ops.path("/proc/self/mountinfo")).splitlines():
            f = line.split()
            if len(f) > 4:
                mp = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), f[4])
                if mp.startswith(home + "/"):
                    out.append(mp)
        return out

    def offered(self) -> bool:
        try:
            self.baseline()
            return True
        except Refused:
            return False

    # -- the reset ------------------------------------------------------------------
    def run(self) -> None:
        base = self.baseline()
        user = base["user"]
        marker = self.ops.path(IN_PROGRESS)
        if os.path.exists(marker):
            try:
                with open(marker) as f:
                    saved = json.load(f).get("extra", [])
            except (OSError, ValueError, AttributeError):
                saved = []
            # checked again: what the first run read, if it is still such a directory
            extra = [p for p in (saved if isinstance(saved, list) else [])
                     if isinstance(p, str) and self._owned_dir(user, p)]
        else:
            self.settle_handover()
            extra = self.data_dirs(user)
            with open(os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
                json.dump({"started": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "extra": extra}, f)
        self.started = True
        steps = (("Stopping teaport", lambda: self.stop_units(user)),
                 ("Removing the owner's login", self.remove_login),
                 ("Opening setup for the next owner", self.reopen_setup),
                 ("Erasing recordings", lambda: self.erase_dirs(user, extra)),
                 ("Restoring the agent and teaport as the factory left them",
                  lambda: self.restore_home(base)),
                 ("Restoring the settings", lambda: self.restore_etc(base)),
                 ("Putting the time zone back", self.reset_zone),
                 ("Making new access tokens", lambda: self.new_tokens(user)),
                 ("Bringing the agent's copy of the docs up to date",
                  lambda: self.ops.as_user(user, [DOCS_WIKI_SYNC, "--if-present"],
                                           secs=DOCS_SYNC_SECS)),
                 ("Clearing the license acceptance", self.clear_license),
                 ("Forgetting Wi-Fi networks", self.forget_wifi),
                 ("Removing the front door's certificates", self.remove_ca),
                 ("Removing SSH keys", self.remove_ssh_keys),
                 ("Emptying the journal", self.empty_journal))
        for text, step in steps:
            self.say(f"  {text}...")
            step()
        os.unlink(marker)
        self.ops.log("factory reset done")

    def settle_handover(self) -> None:
        """A license handover part-way (license_link.py) is finished first: its unit is
        started without waiting on it (it may be ordered after this one), then watched
        for HANDOVER_SECS."""
        h = self.ops.path(HANDOVER)
        if not os.path.lexists(h):
            return
        self.ops.tool(["systemctl", "start", "--no-block", HANDOVER_UNIT])
        for _ in range(HANDOVER_SECS):
            if not os.path.lexists(h):
                return
            self.ops.sleep(1)
        raise Refused("the license link is in the middle of a change: connect the device "
                      "to the internet, restart it, and try again")

    def data_dirs(self, user) -> list[str]:
        """The owner's data directories the settings name outside the run user's home
        (inside it, the home's own reset takes them): only a real directory the run user
        owns, never the root directory, read before the settings are put back."""
        brain = _read(self.ops.path(ETC + "/brain.env"))
        home = os.path.normpath(user.pw_dir)
        out = []
        for key in DATA_DIRS:
            v = env_value(brain, key)
            if v == "~" or v.startswith("~/"):
                v = home + v[1:]
            if not os.path.isabs(v):
                continue
            if self._owned_dir(user, v):
                out.append(os.path.normpath(v))
        return out

    def _owned_dir(self, user, v: str) -> bool:
        home = os.path.normpath(user.pw_dir)
        v = os.path.normpath(v)
        if not os.path.isabs(v) or v == "/" or v == home or v.startswith(home + "/"):
            return False
        try:
            st = os.lstat(self.ops.path(v))
        except OSError:
            return False
        return stat.S_ISDIR(st.st_mode) and st.st_uid == user.pw_uid

    def stop_units(self, user) -> None:
        self.ops.tool(["systemctl", "stop", *RUN_UNITS])
        self.ops.tool(["systemctl", "stop", f"user@{user.pw_uid}.service"])
        self.ops.tool(["crontab", "-r", "-u", user.pw_name])

    def remove_login(self) -> None:
        if self.ops.account(USERNAME) is not None:
            self.ops.tool(["crontab", "-r", "-u", USERNAME])
            self.ops.tool(["userdel", "--remove", "--force", USERNAME])
            if self.ops.account(USERNAME) is not None:
                raise Refused("the owner's login could not be removed")
        if self.ops.has_group(USERNAME):
            self.ops.tool(["groupdel", USERNAME])
        for p in ("/home/" + USERNAME, "/var/lib/sudo/lectured/" + USERNAME,
                  "/var/spool/mail/" + USERNAME):
            _remove(self.ops.path(p))

    def erase_dirs(self, user, dirs: list[str]) -> None:
        if dirs:
            self.ops.as_user(user, ["rm", "-rf", "--one-file-system", "--",
                                    *(self.ops.path(d) for d in dirs)])
        _remove(self.ops.path("/tmp/teaport-consult-last.err"))

    def restore_home(self, base) -> None:
        user = base["user"]
        with open(os.path.join(base["dir"], "home.tar"), "rb") as f:
            data = f.read()
        _check_tar(data)
        home = user.pw_dir
        st = os.lstat(home)   # /home is root's: the run user cannot swap the home itself
        if not stat.S_ISDIR(st.st_mode):
            raise Refused("the run user's home is not a directory")
        # the home is the run user's, which could have taken its own write permission away
        # (tar, as that user, could then write nothing): root's, through a descriptor
        fd = os.open(home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if os.geteuid() == 0:
                os.fchown(fd, user.pw_uid, user.pw_gid)
            os.fchmod(fd, 0o700)   # the copy's own "." entry then sets the sealed mode
        finally:
            os.close(fd)
        # a top-level name on another filesystem (rm would empty it) is not ours to take;
        # baseline() refuses a home with mounts before anything is erased
        names = [n for n in os.listdir(home)
                 if os.lstat(os.path.join(home, n)).st_dev == st.st_dev]
        if names:
            # GNU rm as root: no depth limit, never follows a link, needs no write
            # permission, and stays on the home's filesystem (a disk mounted inside it is
            # left alone, and so is its mount point)
            self.ops.tool(["rm", "-rf", "--one-file-system", "--",
                           *(os.path.join(home, n) for n in names)])
        left = [n for n in os.listdir(home)
                if os.lstat(os.path.join(home, n)).st_dev == st.st_dev
                and not os.path.ismount(os.path.join(home, n))]
        if left:
            raise Refused("the run user's home could not be emptied")
        if self.ops.as_user(user, ["tar", "-x", "--no-same-owner", "-C", user.pw_dir, "-f", "-"],
                            data) != 0:
            raise Refused("the factory copy could not be restored")

    def restore_etc(self, base) -> None:
        etc = self.ops.path(ETC)
        for name in os.listdir(etc):
            if any(name.startswith(e + ".bak-") for e in ENV_NAMES):
                _remove(os.path.join(etc, name))
        for name in ENV_NAMES:
            src = os.path.join(base["dir"], "etc", name)
            dst = os.path.join(etc, name)
            if not os.path.isfile(src):
                _remove(dst)
                continue
            st = os.stat(src)
            tmp = dst + ".reset-tmp"
            _remove(tmp)
            shutil.copyfile(src, tmp)
            if name == "brain.env":
                # The box's voice is the next owner's to choose, at their first setup
                # (box_voice.py, #558): one set on the bench before the seal is not kept.
                with open(tmp, encoding="utf-8") as f:
                    text = f.read()
                with open(tmp, "w", encoding="utf-8") as f:
                    f.write(without_env_keys(text, VOICE_KEYS))
            os.chmod(tmp, stat.S_IMODE(st.st_mode))
            self.ops.chown(tmp, st.st_uid, st.st_gid)
            os.replace(tmp, dst)

    def reset_zone(self) -> None:
        """The zone the box ships on, through timedated as setup set it (config_apply's
        `timezone`); if that left /etc/localtime naming another, the link is made here.
        Debian's name file, /etc/timezone, is written too where it is a file: Ubuntu
        24.04's timedated no longer keeps it, and tzlocal and the like read it."""
        self.ops.tool(["timedatectl", "set-timezone", "--", SHIPPED_ZONE])
        lt = self.ops.path(LOCALTIME)
        try:
            target = os.readlink(lt)
        except OSError:
            target = ""
        if not target.endswith("/zoneinfo/" + SHIPPED_ZONE):
            tmp = lt + ".teaport-reset"
            _remove(tmp)
            os.symlink(f"{ZONEINFO}/{SHIPPED_ZONE}", tmp)
            os.replace(tmp, lt)
        legacy = self.ops.path("/etc/timezone")
        if os.path.isfile(legacy) and not os.path.islink(legacy) \
                and _read(legacy) != SHIPPED_ZONE + "\n":
            tmp = legacy + ".teaport-reset"
            _remove(tmp)
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            os.fchmod(fd, 0o644)   # whatever the umask
            with open(fd, "w") as f:
                f.write(SHIPPED_ZONE + "\n")
            os.replace(tmp, legacy)

    def new_tokens(self, user) -> None:
        talk = secrets.token_hex(18)   # install.sh's resolve_gateway_token: 18 bytes, hex
        gw = secrets.token_hex(24)
        for name, key in (("brain.env", "GATEWAY_TOKEN"), ("bridge.env", "BRIDGE_GATEWAY_TOKEN"),
                          ("brain.env", "OPENCLAW_GATEWAY_TOKEN")):
            p = self.ops.path(f"{ETC}/{name}")
            text = _read(p)
            if os.path.isfile(p) and (key != "OPENCLAW_GATEWAY_TOKEN" or env_value(text, key)):
                st = os.stat(p)
                tmp = p + ".reset-tmp"
                with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
                    f.write(set_env_value(text, key, gw if key == "OPENCLAW_GATEWAY_TOKEN" else talk))
                os.chmod(tmp, stat.S_IMODE(st.st_mode))
                self.ops.chown(tmp, st.st_uid, st.st_gid)
                os.replace(tmp, p)
        home = user.pw_dir
        rc = self.ops.as_user(user, ["/usr/bin/python3", "-I", "-c", _SET_TOKENS,
                                     os.path.join(home, ".openclaw/openclaw.json"),
                                     os.path.join(home, ".config/teaport/openclaw_token"),
                                     os.path.join(home, OPENCLAW_UNIT),
                                     os.path.join(home, ".config/teaport/openclaw-talk-token")],
                              stdin=f"{talk}\n{gw}\n".encode())
        if rc != 0:
            # not a reason to stop: a box that cannot finish is worse than an agent to pair
            # again (teaport's install repairs it)
            self.say("  (OpenClaw's config did not take its new token: talking through the "
                     "OpenClaw app may not work; ask the seller of the device)")

    def clear_license(self) -> None:
        for name in LICENSE_OWNER_FILES:
            _remove(self.ops.path(f"{STATE}/{name}"))

    def forget_wifi(self) -> None:
        for uuid in self.ops.wifi_profiles():
            self.ops.tool(["nmcli", "connection", "delete", uuid])

    def remove_ca(self) -> None:
        for d in CADDY_CA_DIRS:
            _remove(self.ops.path(f"{CADDY_DATA}/{d}"))

    def remove_ssh_keys(self) -> None:   # the run user's went with its home
        _remove(self.ops.path("/root/.ssh/authorized_keys"))

    def reopen_setup(self) -> None:
        for p in (LOGIN_PENDING, LICENSE_PENDING):
            path = self.ops.path(p)
            d = os.path.dirname(path)
            os.makedirs(d, mode=0o700, exist_ok=True)
            os.chmod(d, 0o700)
            self.ops.chown(d, 0, 0)
            _remove(path)
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
            self.ops.chown(path, 0, 0)

    def empty_journal(self) -> None:
        self.ops.tool(["journalctl", "--rotate"])
        self.ops.tool(["journalctl", "--vacuum-time=1s"])


def _read(path: str) -> str:
    try:
        with open(path, errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def _remove(path: str) -> None:
    """`path` gone, a link as a link (never followed), a directory with what is in it."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    if stat.S_ISDIR(st.st_mode):
        shutil.rmtree(path)
    else:
        os.unlink(path)


def _check_tar(data: bytes) -> None:
    """The baseline's home copy: a tar archive of relative paths that stay inside the
    home, with no device or pipe. tar runs as the run user, so a link in it reaches
    nothing that user could not already; this is a sanity check."""
    import io
    try:
        with tarfile.open(fileobj=io.BytesIO(data)) as t:
            members = t.getmembers()
    except tarfile.TarError:
        raise Refused("the factory copy is not a tar archive") from None
    for m in members:
        name = os.path.normpath(m.name)
        if name.startswith("/") or name == ".." or name.startswith("../"):
            raise Refused("the factory copy holds a path outside the home")
        if m.isdev() or m.isfifo():
            raise Refused("the factory copy holds a device")


# -- the console ---------------------------------------------------------------------
def usb_keyboard(sysroot: str = "/sys") -> bool:
    """A USB device with letter keys is attached: a keyboard, not a USB audio device's
    buttons (they have no R and no Enter)."""
    base = os.path.join(sysroot, "class/input")
    try:
        names = os.listdir(base)
    except OSError:
        return False
    for name in names:
        if not name.startswith("event"):
            continue
        dev = os.path.join(base, name, "device")
        if "/usb" not in os.path.realpath(dev):
            continue
        try:
            with open(os.path.join(dev, "capabilities/key")) as f:
                words = f.read().split()
        except OSError:
            continue
        bits = 0
        width = 64 if sys.maxsize > 2**32 else 32
        for w in words:
            try:
                bits = (bits << width) | int(w, 16)
            except ValueError:
                bits = 0
                break
        if bits >> KEY_R & 1 and bits >> KEY_ENTER & 1:
            return True
    return False


def _read_key(fd: int, secs: float) -> str:
    """One key press within `secs`, or ""."""
    old = termios.tcgetattr(fd)
    new = termios.tcgetattr(fd)
    new[3] &= ~(termios.ICANON | termios.ECHO)
    termios.tcsetattr(fd, termios.TCSANOW, new)
    try:
        r, _, _ = select.select([fd], [], [], secs)
        return os.read(fd, 1).decode(errors="replace") if r else ""
    finally:
        termios.tcsetattr(fd, termios.TCSANOW, old)


def _read_line(fd: int, secs: float) -> str:
    """A line within `secs` (echoed: it is a word, not a secret), or ""."""
    end = time.monotonic() + secs
    buf = b""
    while b"\n" not in buf:
        left = end - time.monotonic()
        if left <= 0:
            return ""
        r, _, _ = select.select([fd], [], [], left)
        if not r:
            return ""
        chunk = os.read(fd, 64)
        if not chunk:
            return ""
        buf += chunk
    return buf.split(b"\n")[0].decode(errors="replace").strip()


WARNING = """
FACTORY RESET

Everything on this device will be erased: the owner's login, the conversations,
recordings and memory, the AI account, the paired phones, the saved Wi-Fi
networks, and the phone and Discord settings. The device then starts again as it
came from the factory, ready to be set up from the setup page.

This cannot be undone.

Type RESET and press Enter to erase everything, or just press Enter to cancel.
> """


def console(fd: int = 0, ops: Ops | None = None, sysroot: str = "/sys",
            reboot=True) -> int:
    ops = ops or Ops()
    out = os.fdopen(os.dup(fd), "w", buffering=1)
    reset = Reset(ops, say=lambda t: print(t, file=out))
    if os.path.exists(ops.path(IN_PROGRESS)):
        print("\nteaport: finishing a factory reset that was interrupted.", file=out)
        return _go(reset, out, ops, reboot)
    if not reset.offered():
        return 0
    if not usb_keyboard(sysroot):   # looked at once: a box without one boots with no wait
        return 0
    ops.tool(["chvt", "1"])
    termios.tcflush(fd, termios.TCIFLUSH)   # keys pressed during boot are not an answer
    print(f"\nteaport: press R within {PROMPT_SECS} seconds for a factory reset.", file=out)
    if _read_key(fd, PROMPT_SECS).lower() != "r":
        return 0
    print(WARNING, end="", file=out)
    if _read_line(fd, CONFIRM_SECS) != WORD:
        print("Cancelled. Nothing was erased.", file=out)
        return 0
    return _go(reset, out, ops, reboot)


def _go(reset: Reset, out, ops: Ops, reboot: bool) -> int:
    try:
        reset.run()
    except Exception as e:   # noqa: BLE001 -- said by its type alone; the next boot resumes
        why = str(e) if isinstance(e, Refused) else type(e).__name__
        if reset.started:
            print(f"\nThe factory reset stopped part-way ({why}). Restart the device to "
                  "finish it.", file=out)
        else:
            print(f"\nThe factory reset did not go ahead: {why}. Nothing was erased.",
                  file=out)
        ops.sleep(10)
        return 1
    print("\nDone. The device restarts now, ready to be set up.", file=out)
    if reboot:
        ops.tool(["systemctl", "--no-block", "reboot"])
    return 0


def main(argv: list[str]) -> int:
    if argv[1:] != ["console"]:
        print("usage: factory_reset.py console", file=sys.stderr)
        return 2
    if os.geteuid() != 0:
        print("factory_reset.py runs as root, from teaport-factory-reset.service",
              file=sys.stderr)
        return 2
    return console()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
