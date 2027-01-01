"""The config web UI: a page and three JSON routes on the Talk brain's own app.

Mounted on gateway_server's FastAPI app rather than run as its own process on
purpose — the appliance is an 8 GB Orin Nano and a second Python service is
~50 MB that the engine's reserve would rather have. On the app that already
runs, this is a static file and a few file reads.

    GET  /config             the page (teaport_brain/static/config.html)
    GET  /api/config         schema + every store's current values + what is pending
    PUT  /api/config         {store, values: {NAME: "text" | null}} — validated, then
                             written through config_apply under sudo (env files) or
                             directly (secret files, which the run user owns)
    POST /api/restart        {unit} — deferred restart through config_apply
    GET  /api/login          whether the owner's login is pending (#421) or made (#508),
                             and the words of its card
    POST /api/login          {password, again} — creates it, through owner_login
    POST /api/login/password {current, password, again} — changes its password (#508)
    GET  /api/eula           whether the owner's license step is pending (#465), the
                             license's text, and the step's words
    POST /api/eula           {email, accept, eula_sha256} — the owner accepts it, through
                             owner_license
    GET  /licenses           the open-source licenses page (static/licenses.html); its data is
                             GET /api/licenses and GET /api/licenses/{package} (licenses.py)

Auth is the same shared secret /talk uses: GATEWAY_TOKEN, as a bearer header
or ?token=. Unset opens nothing, exactly like /talk, and the brain won't start
without it (#477) unless it runs open on purpose (TEAPORT_ALLOW_NO_AUTH, a developer's).
On the brain's own port, plain HTTP, the page and its routes
answer only the box itself (_on_box_or_settings): over the LAN the token would travel
in cleartext. Other devices use the front door: the routes are mounted again under
/settings (gateway_server), on the Settings site over HTTPS, where a Settings session
from "open my settings" or the token as a bearer header gets in (settings_access.py,
#279).

Saving LLM_API_KEY checks the key with the provider first (ai_account.check_key, the
one way every page takes a key): one that is refused or cannot be checked is not saved
unless the save says so again (force_key), and the answer says why. It is saved through
ai_account.save_key, after brain.env's own changes, and OpenClaw's key file follows it
(agent_key.py, #281). GET /api/account is
the owner's "AI account" step: whether a key is set, and its words in the phone's
language.

What the routes know comes from config_schema.toml (types, bounds, tiers,
which file, which unit) — nothing here names a setting. Secrets are never
returned: the API says whether one is set, and accepts a new value.

GET shows a value as the program that reads it takes it, not as the file spells
it (_as_read), and PUT writes the brain's reading of what was typed (_accept,
settings.canonical), so the page needs no parser of its own.

"Pending": a store file newer than a unit's ActiveEnterTimestamp means that
unit runs on stale config. That is the whole restart story — nothing hot-reloads
— and it is computed from systemd's own clock, so it is right even for a save
made by hand or by another brain. A secret file counts too, for the units that
read it once at startup (the Discord bridge; the brains read the LLM key per
session, so a rotated key needs no restart there).

A secret that is ALSO set in its env file is a trap: every reader prefers the
env var, so a new file value would change nothing and the page would still say
"Saved". Writing a secret therefore drops the env-file copy of the same name
(that store's units then show as pending, which is true — their process env
still holds the old value until they restart).
"""
from __future__ import annotations

import asyncio
import hmac
import json
import os
import re
import sys
from datetime import datetime, timezone
from typing import Any, cast

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from loguru import logger

from teaport_brain.i18n import N_

from teaport_brain import agent_key, ai_account, config_apply, config_schema, credit, i18n, licenses, settings, settings_access, updates

ETC_DIR = "/etc/teaport"
# The root-owned copy of config_apply.py the sudoers line trusts: the package ships it
# (packaging/deb/sudoers-sync writes the line). One fixed path, not sys.executable or the
# module inside the venv, so what root runs is never something the brain's process picks.
APPLY_HELPER = "/usr/lib/teaport/config_apply.py"
SYSTEM_PYTHON = "/usr/bin/python3"
# Keys an operator may have added to an env file by hand that look like
# credentials; masked from the page like the schema's secrets (same glob as
# install.sh's dry-run transcript). A schema row that is not a secret is shown.
_SECRET_LOOKING = re.compile(r".*(TOKEN|KEY|SECRET|PASSWORD)$", re.IGNORECASE)
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
STORE_FILES = {"engine_env": "engine.env", "brain_env": "brain.env", "bridge_env": "bridge.env",
               "local_audio_env": "local-audio.env"}
# Shown, never written: the flashing step writes it (WIFI_SETUP_* for the paper insert).
READ_ONLY_FILES = {"wifi_setup_env": "wifi-setup.env"}
# Stores whose file IS the feature's on-switch (the unit's ConditionPathExists, and what
# makes an installer repair keep the feature): the page edits them once the installer
# has made them, and never creates one — saving a row would quietly opt the box in.
OPT_IN_STORES = ("local_audio_env",)
SIP_CONF = "~/.config/teaport/teaport-sip.conf"

# Units that run only when asked and exit by themselves: not "services" the page shows
# as up or down (an idle one is inactive by design, not broken).
ON_DEMAND_UNITS = ("teaport-wifi-setup",)


def _on_box_or_settings(request: Request) -> None:
    """Every route here, on either mount. Under /settings, SettingsGuard has already
    let only the Settings site through. On the brain's own port, plain HTTP, only the box
    itself (settings_access.on_box): the token would otherwise cross the network in
    cleartext. The port listens on the box alone (BRAIN_LISTEN, #477), but a hand-set
    --host or the NemoClaw bridge widens it, and this check holds whatever it listens on.
    Elsewhere the answer names the Settings site, where the same token works over HTTPS."""
    if request.url.path.startswith(settings_access.PREFIX) or settings_access.on_box(request):
        return
    where = (f" at {settings_access.origin()}{settings_access.PAGE_PATH}"
             if settings_access.available() else ", which this box has not set up")
    raise HTTPException(status_code=403, detail=(
        "The configuration page answers here only as http://127.0.0.1:<port>/config, "
        f"on the box itself. From another device, open Settings over HTTPS{where} (the "
        "same token works there), or tunnel to this port over SSH."))


router = APIRouter(dependencies=[Depends(_on_box_or_settings)])


# ------------------------------------------------------------------ auth

def _token() -> str:
    return cast("str", settings.setting("GATEWAY_TOKEN"))  # a secret row: a str, or its "" default


def _authorize(request: Request) -> None:
    """The token, or under /settings what Settings takes (settings_access.authorized).
    gateway_server's /talk/status asks this too, on the brain's own port."""
    url = getattr(request, "url", None)  # a bare stand-in (a test's) has none
    if getattr(url, "path", "").startswith(settings_access.PREFIX):
        # The front door's mount (gateway_server): the owner's Settings session or the
        # operator's token as a bearer header -- an unset token never opens the front
        # door, even on a brain that runs open on purpose.
        if not settings_access.authorized(request):
            raise HTTPException(status_code=401, detail="no Settings session")
        return
    want = _token()
    got = settings_access.bearer(request)
    if got is None:
        got = request.query_params.get("token", "")
    # no token set opens nothing (#477): an agent's browser page on the box reaches here too
    if not settings_access.gateway_token_ok(got, want):
        raise HTTPException(status_code=401, detail=(
            "bad or missing token" if want else
            "this box has no GATEWAY_TOKEN: run the installer again (teaport doctor)"))


# ------------------------------------------------------------------ env files

# The env-file reader is settings.py's (settings.parse_env), so a tool that loads a file
# before any setting is read (tests/appliance.load_env_file) need not import this module.
# The writer too: the setup unit, which cannot import this module, writes brain.env by
# the same rule (box_voice.py, #558).
_KV_RE = settings.ENV_LINE
unquote, parse_env = settings.unquote, settings.parse_env
quote, render_env = settings.quote, settings.render_env


def parse_conf(text: str) -> dict[str, str]:
    """The SIP gateway's conf as its own parser reads it (teaport-sip src/config.h,
    loadConfig): a `#` starts a comment anywhere in a line; a line, its key and its value
    are trimmed of space, tab, CR and LF only; the first `=` splits; quotes are part of
    the value; a blank value is the value "" (the default is not used); the last of a
    repeated key wins. A BOM before the first line is dropped, and a NUL byte ends the
    file. Lines end at LF alone, so the file is read with newline=""."""
    out: dict[str, str] = {}
    for line in text.removeprefix("\ufeff").split("\n"):
        if "\0" in line:
            break
        line = line.split("#", 1)[0].strip(" \t\r\n")
        if "=" in line and not line.startswith("["):
            key, _, value = line.partition("=")
            out[key.strip(" \t\r\n")] = value.strip(" \t\r\n")
    return out


# ------------------------------------------------------------------ schema helpers

def _rows() -> dict[str, dict]:
    return {r["name"]: r for r in config_schema.load()["settings"]}


def _store_path(store: str) -> str:
    if store in STORE_FILES or store in READ_ONLY_FILES:
        return os.path.join(ETC_DIR, {**STORE_FILES, **READ_ONLY_FILES}[store])
    if store == "sip_conf":
        return os.path.expanduser(SIP_CONF)
    raise HTTPException(status_code=400, detail=f"unknown store {store!r}")


def _read_text(path: str, newline: str | None = None) -> str | None:
    """The file's text; "" when it does not exist; None when it exists but
    cannot be read (a root:root brain.env after a plain-sudo first install —
    install.sh write_env documents the case — or not UTF-8). One unreadable store
    must not take the whole page down. `newline` is open()'s."""
    try:
        with open(path, encoding="utf-8", newline=newline) as f:
            return f.read()
    except FileNotFoundError:
        return ""
    except (OSError, ValueError) as e:
        logger.warning(f"config: cannot read {path}: {e}")
        return None


def _secret_is_set(row: dict, store_values: dict[str, str]) -> bool:
    """Set in the brain's own env (for a brain.env secret: a unit drop-in counts),
    in the row's store (an env-file copy, or the sip conf's password, which has no
    file), or in its secret file — each read by settings.normalize, so a blank one
    is not set."""
    name = row["name"]
    env = os.getenv(name) if row["store"] == "brain_env" else None
    return any(settings.normalize(row, v) for v in (env, store_values.get(name))) \
        or settings.secret_file(name) is not None


def _is_hidden(name: str, rows: dict[str, dict]) -> bool:
    """Never hand a secret to the page — a schema secret, or a hand-added key
    whose name says credential (the schema decides for the names it knows)."""
    if name in rows:
        return rows[name]["type"] == "secret"
    return bool(_SECRET_LOOKING.match(name))


# Who reads a row decides what GET shows for it. The brain (setting()) and the Discord
# bridge (bridge/discord/env.js, the same rule) read a value as settings.canonical gives
# it: stripped, blank is not set, a value not of the row's type is ignored (it reads as
# not set: _ignored says what that means for the row). Every other reader gets the text as written and judges it its own way, so GET
# shows that text, "" included:
#   - engine.env, and a `read = "unit"` row: systemd hands the text over as is (a quoted
#     " 240 " stays padded); a blank one is an empty argument, and `--serve ""` stops the
#     engine rather than meaning its default;
#   - a `consumer` row: the library reads it (HF_HUB_OFFLINE= is online, not the default);
#   - the SIP gateway's conf: its own parser (parse_conf), where a blank value is "".
AS_WRITTEN_STORES = ("engine_env", "sip_conf")


def _read_by_rule(row: dict) -> bool:
    return row["store"] not in AS_WRITTEN_STORES and row.get("read") != "unit" \
        and "consumer" not in row


def _as_read(rows: dict[str, dict], file_values: dict[str, str]
             ) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    """A store's values for the page, each as its reader takes it (_read_by_rule): the
    brain's reading in its one spelling, left out where it is not set, or the text as
    written; a key the schema does not know as written; hidden keys dropped. And
    {name: the page's note} for each value the brain ignores (_ignored), and for each
    renamed setting it reads under its former name (_renamed)."""
    out: dict[str, str] = {}
    ignored: dict[str, str] = {}
    renamed: dict[str, str] = {}
    for name, value in file_values.items():
        if _is_hidden(name, rows):
            continue
        if name in rows and _read_by_rule(rows[name]):
            value, why = settings.canonical(rows[name], value)
            if why is not None:
                ignored[name] = _ignored(rows[name], why)
            if value is None:
                continue
        out[name] = value
    # A renamed setting unset in the file is read under its former name while that one
    # is set (settings.read_name, the brain's own rule): shown with that value, so a
    # switch the old name turned off does not show on.
    for name, row in rows.items():
        if "former" in row and _read_by_rule(row) and name not in out \
                and settings.read_name(name, file_values) != name and row["former"] in out:
            out[name] = out[row["former"]]
            renamed[name] = _renamed(row)
    return out, ignored, renamed


def _renamed(row: dict) -> str:
    """The page's note for a renamed setting read under its former name."""
    return (f"Read from {row['former']}, this setting's name before it was renamed: saving "
            f"a value here writes the new name, which then wins.")


def _ignored(row: dict, why: str) -> str:
    """The page's note for a file value its reader ignores: why, and what the reader does
    instead, which is what it does with the setting unset."""
    if row.get("required"):
        instead = "the setting is missing"  # LLM_BASE_URL, the bridge's guild: it cannot run
    elif "default" in row or "default_by" in row:
        instead = "the default applies"
    else:
        instead = "it reads as not set"
    return f"The value in the file is not used — {why}; {instead}."


def _accept(row: dict, value: str | None) -> tuple[str | None, str | None]:
    """(the text to write, None) for a value typed on the page, or (None, the reason).
    The text is the brain's reading of it (settings.canonical): stripped, in its one
    spelling, so what the page writes is what the brain reads. Blank is refused where it
    means "not set" (clearing the field is how to unset; a secret cannot be). An env file
    holds one line per value, as str.splitlines() counts lines (\\v, \\f, \\x85, U+2028
    too): quote() does not escape line breaks, and config_apply, which splits the same
    way, would refuse the file — a 500 naming no field instead of this 400."""
    text, problem = settings.canonical(row, value)
    if text is None and problem is None:
        problem = ("a secret cannot be cleared from here" if row["type"] == "secret"
                   else "empty — clear the field to unset it instead")
    elif text and text.splitlines() != [text]:
        problem = "must be a single line"
    elif text and row["type"] in ("int", "float"):
        problem = settings.out_of_bounds(row, settings.parse(row, text)[0])
    return (None, problem) if problem else (text, None)


def _effective(rows: dict[str, dict], values: dict[str, str]) -> dict[str, float]:
    """Numeric view of the settings a constraint may name: the value in the
    file as the brain reads it (a renamed one under its former name while that is the
    one set: settings.read_name), else (unset, or not a value) the row default."""
    out: dict[str, float] = {}
    for name, row in rows.items():
        read = settings.read_name(name, values) if "former" in row else name
        raw, _ = settings.canonical(row, values.get(read))
        raw = row.get("default") if raw is None else raw
        if raw is None:
            continue    # the row default is unset too: nothing to float
        try:
            out[name] = float(raw)
        except (TypeError, ValueError):
            pass
    return out


def _constraint_names(c: dict) -> set[str]:
    names: set[str] = set()
    for k in ("lhs", "rhs", "names"):
        v = c.get(k, [])
        names |= {v} if isinstance(v, str) else set(v)
    return names


def check_constraints(rows: dict[str, dict], values: dict[str, str],
                      touched: set[str] | None = None) -> list[str]:
    """Messages of the cross-row constraints `values` violates. With `touched`,
    only constraints naming one of those settings are checked: a violation
    already in the file must not block an unrelated edit."""
    num = _effective(rows, values)
    failed: list[str] = []
    for c in config_schema.load().get("constraints", []):
        if touched is not None and not (_constraint_names(c) & touched):
            continue
        kind = c["kind"]
        try:
            if kind == "sum_lt":
                ok = sum(num[n] for n in c["lhs"]) < num[c["rhs"]]
            elif kind == "lt":
                ok = num[c["lhs"]] < num[c["rhs"]]
            elif kind == "le_chain":
                seq = [num[n] for n in c["names"]]
                ok = all(a <= b for a, b in zip(seq, seq[1:]))
            else:
                continue  # "follows" is advice, not a check
        except KeyError:
            continue
        if not ok:
            failed.append(c["message"])
    return failed


# ------------------------------------------------------------------ systemd

async def _run(*argv: str, stdin: str | None = None) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    out, err = await proc.communicate(stdin.encode() if stdin is not None else None)
    return proc.returncode or 0, out.decode(errors="replace"), err.decode(errors="replace")


# A save made from a text the file no longer has (config_apply's --base): the owner's
# words for the 409.
CHANGED_TEXT = N_("Someone else changed the settings just now. Reload the page and try again.")


async def _privileged(action: str, target: str, stdin: str | None = None,
                      base: str | None = None, t: i18n.T | None = None) -> None:
    """config_apply under sudo — the root-owned copy, on the system python,
    byte-for-byte the command the sudoers line names. Replaced in tests. `base`: a write's
    --base, the digest of the text it was made from; the file changed since is a 409,
    said in t's language (CHANGED_TEXT)."""
    extra = ("--base", base) if base is not None else ()
    rc, out, err = await _run("sudo", "-n", SYSTEM_PYTHON, APPLY_HELPER, action, target, *extra,
                              stdin=stdin)
    if rc == config_apply.CHANGED and base is not None:
        logger.warning(f"config_apply {action} {target}: the file changed while saving")
        raise HTTPException(status_code=409,
                            detail=(t or i18n.get(i18n.SOURCE_LANG))._(CHANGED_TEXT))
    if rc != 0:
        detail = (err or out).strip().splitlines()[-1:] or ["unknown error"]
        logger.warning(f"config_apply {action} {target} failed rc={rc}: {detail[0]}")
        raise HTTPException(status_code=500, detail=f"{action} {target}: {detail[0]}")


async def _unit_states(units: list[str]) -> dict[str, dict[str, Any]]:
    """{unit: {state, active_since}} from systemctl show; active_since is a
    wall-clock float or None.

    The realtime stamp, not the monotonic one: a file mtime is the wall clock
    at the moment of the write, and systemd's realtime stamp is the wall clock
    at the moment of activation — the same frame. Reconstructing it from the
    monotonic stamp is off by every clock step in between (NTP settling after
    a boot without an RTC battery, which is every Jetson), and BOOTTIME vs
    MONOTONIC differ by suspend on top. `--timestamp=us+utc` is the one fixed,
    locale-proof spelling systemd 249 (Ubuntu 22.04 / JetPack 6) offers:
    `Fri 2026-09-11 13:00:47.411058 UTC`; `unix` only arrived in 251."""
    if not units:
        return {}
    rc, out, _ = await _run("systemctl", "show", "--timestamp=us+utc",
                            "-p", "Id,ActiveState,ActiveEnterTimestamp", "--", *units)
    states: dict[str, dict[str, Any]] = {u: {"state": "unknown", "active_since": None} for u in units}
    if rc != 0:
        return states
    for block in out.strip().split("\n\n"):
        props = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        unit = props.get("Id", "").removesuffix(".service")
        if unit not in states:
            continue
        states[unit]["state"] = props.get("ActiveState", "unknown")
        states[unit]["active_since"] = _parse_stamp(props.get("ActiveEnterTimestamp", ""))
    return states


def _parse_stamp(stamp: str) -> float | None:
    """`Fri 2026-09-11 13:00:47.411058 UTC` → epoch seconds; None for `n/a`
    (a unit that never activated) or anything else."""
    try:
        _, rest = stamp.split(" ", 1)
        return datetime.strptime(rest, "%Y-%m-%d %H:%M:%S.%f UTC").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def _mtime(path: str) -> float | None:
    try:
        return os.stat(path).st_mtime
    except OSError:
        return None


# ------------------------------------------------------------------ routes

@router.get("/config", include_in_schema=False)
async def config_page():
    return FileResponse(os.path.join(STATIC_DIR, "config.html"), media_type="text/html")


@router.get("/config/logo.svg", include_in_schema=False)
async def config_logo():
    return FileResponse(os.path.join(STATIC_DIR, "teaport-logo.svg"), media_type="image/svg+xml")


@router.get("/config/logo-dark.svg", include_in_schema=False)
async def config_logo_dark():  # the page's <picture> source in dark mode
    return FileResponse(os.path.join(STATIC_DIR, "teaport-logo-dark.svg"), media_type="image/svg+xml")


# The page fonts (DM Sans, Archivo), self-hosted: the pages load nothing from Google, which
# a browser on an EU network would otherwise tell about the device's visitor. Only these
# names are served; each is static/font-<name>, flat so package-data "static/*" ships it.
_FONTS = {
    "dm-sans-latin-opsz-normal.woff2", "dm-sans-latin-ext-opsz-normal.woff2",
    "dm-sans-latin-opsz-italic.woff2", "dm-sans-latin-ext-opsz-italic.woff2",
    "archivo-latin-700-normal.woff2", "archivo-latin-ext-700-normal.woff2",
}


@router.get("/config/fonts/{name}", include_in_schema=False)
async def config_font(name: str):
    if name not in _FONTS:
        raise HTTPException(status_code=404)
    return FileResponse(os.path.join(STATIC_DIR, "font-" + name), media_type="font/woff2",
                        headers={"Cache-Control": "public, max-age=86400"})  # a day: the names carry no version


@router.get("/licenses", include_in_schema=False)
async def licenses_page():
    return FileResponse(os.path.join(STATIC_DIR, "licenses.html"), media_type="text/html")


@router.get("/api/licenses")
async def get_licenses(request: Request):
    """The license documents this device has and the Python packages in the brain with
    their licenses (licenses.py). Read off the disk each time, off the event loop."""
    _authorize(request)
    return {"documents": await asyncio.to_thread(licenses.documents),
            "packages": await asyncio.to_thread(licenses.packages)}


@router.get("/api/licenses/{package}")
async def get_package_license(package: str, request: Request):
    _authorize(request)
    got = await asyncio.to_thread(licenses.package_text, package)
    if got is None:
        raise HTTPException(status_code=404, detail=f"no Python package named {package!r}")
    return got


# The running brain's build record, a file in the venv's root: the git revision it was built
# from and when. packaging/build-deb.sh writes it into the package (a brain installed before
# the package has one too, from the old installer; one run from a source checkout has none).
# sys.prefix names the venv that is serving.
BUILD_RECORD = os.path.join(sys.prefix, "teaport-build.json")


def _build() -> dict:
    """What the page's footer says this box runs: {"release": the installed manifest's
    version, or None before a release is cut (absent, a placeholder, or all zeros),
    "revision": the brain's git revision from its build record (8 hex digits, "-dirty"
    for a build from uncommitted changes), "built": when that venv was built (ISO)}."""
    release = updates.component(updates.read_installed(), "version")
    if not updates.released(release) or not re.search(r"[1-9]", release or ""):
        release = None
    try:
        with open(BUILD_RECORD, encoding="utf-8") as f:
            record = json.load(f)
    except (OSError, ValueError):
        record = {}
    if not isinstance(record, dict):
        record = {}
    revision = record.get("revision")
    built = record.get("built")
    return {"release": release,
            "revision": revision if isinstance(revision, str) and revision not in ("", "unknown") else None,
            "built": built if isinstance(built, str) and built else None}


@router.get("/api/config")
async def get_config(request: Request):
    _authorize(request)
    schema = config_schema.load()
    rows = _rows()

    values: dict[str, dict[str, str]] = {}
    ignored: dict[str, str] = {}
    renamed: dict[str, str] = {}
    parsed: dict[str, dict[str, str]] = {}
    mtimes: dict[str, float | None] = {}
    unreadable: list[str] = []
    for store in [*STORE_FILES, *READ_ONLY_FILES, "sip_conf"]:
        path = _store_path(store)
        conf = store == "sip_conf"
        text = await asyncio.to_thread(_read_text, path, "" if conf else None)
        if text is None:
            unreadable.append(store)
            text = ""
        parsed[store] = parse_conf(text) if conf else parse_env(text)
        values[store], why, was = _as_read(rows, parsed[store])
        ignored.update(why)
        renamed.update(was)
        mtimes[store] = _mtime(path)

    absent = [s for s in OPT_IN_STORES if not os.path.exists(_store_path(s))]
    secrets = {name: _secret_is_set(row, parsed.get(row["store"], {}))
               for name, row in rows.items() if row["type"] == "secret"}

    units = sorted({u for st in schema["stores"].values() for u in st["services"]}
                   - set(ON_DEMAND_UNITS))
    states = await _unit_states(units)
    pending: dict[str, list[str]] = {}

    def _stale(mtime: float | None, unit: str) -> bool:
        since = states.get(unit, {}).get("active_since")
        return mtime is not None and since is not None and mtime > since

    for store, st in schema["stores"].items():
        for unit in st["services"]:
            if _stale(mtimes.get(store), unit):
                pending.setdefault(unit, []).append(store)
    # A secret file read once at startup is config that unit runs stale on too.
    for name, row in rows.items():
        if row["type"] != "secret" or not row.get("file") or row.get("read") != "startup":
            continue
        for unit in row.get("services") or schema["stores"][row["store"]]["services"]:
            if _stale(_mtime(os.path.expanduser(row["file"])), unit):
                pending.setdefault(unit, []).append(name)

    return {
        "schema": {"groups": schema["groups"], "stores": schema["stores"],
                   "settings": schema["settings"], "constraints": schema.get("constraints", [])},
        "values": values,
        "ignored": ignored,
        "renamed": renamed,
        "secrets": secrets,
        "services": {u: s["state"] for u, s in states.items()},
        "pending": pending,
        "auth": bool(_token()),
        "writable": [s for s in STORE_FILES if s not in unreadable and s not in absent],
        "unreadable": unreadable,
        "absent": absent,
        "build": await asyncio.to_thread(_build),
    }


@router.put("/api/config")
async def put_config(request: Request):
    _authorize(request)
    status, content = await save_values(request, await request.json())
    return content if status == 200 else JSONResponse(status_code=status, content=content)


async def save_values(request: Request, body: dict, issued: bool = False) -> tuple[int, dict]:
    """A save, as PUT /api/config's body says it ({store, values, force, force_key}):
    (200, what was written) or (400, why not: "errors", "constraints" or "key_check", in
    the reader's language). Raises HTTPException where the page cannot help (a store
    that is not there, a write that failed). The one save for a key from any page on
    the brain: the owner's paste, the operator's row, and the key OpenRouter's sign-in
    gives (openrouter_connect.py, #282). The caller has authorized the request.
    `issued`: the provider gave this key seconds ago (the sign-in), so a check that got
    no answer (UNKNOWN) does not stop it; one that says it is refused still does, after
    the check has asked again (ai_account.check_key's `issued`: a key just given can be
    refused for a moment). A key that works on an account with no credit is saved, and
    the answer's "notice" says so (ai_account.NO_ACCOUNT_CREDIT)."""
    store = body.get("store") if isinstance(body, dict) else None
    updates = body.get("values") if isinstance(body, dict) else None
    if store not in STORE_FILES or not isinstance(updates, dict) or not updates:
        raise HTTPException(status_code=400, detail="body must be {store: <env store>, values: {NAME: text|null}}")
    rows = _rows()

    errors: dict[str, str] = {}
    env_updates: dict[str, str | None] = {}
    secret_updates: dict[str, str] = {}
    for name, value in updates.items():
        row = rows.get(name)
        if row is None or row["store"] != store:
            errors[name] = f"not a {store} setting"
            continue
        if row["tier"] == "installer":
            errors[name] = "set by the installer; re-run install.sh to change it"
            continue
        if value is not None and not isinstance(value, str):
            errors[name] = "must be text"
            continue
        if value is None and row["type"] != "secret":
            env_updates[name] = None
            continue
        text, err = _accept(row, value)
        if err:
            errors[name] = err
        elif row["type"] != "secret":
            env_updates[name] = text
        elif not row.get("file"):
            errors[name] = "has no secret file"
        else:
            secret_updates[name] = cast("str", text)  # no reason: the value as text (or "")
    if errors:
        return 400, {"errors": errors}

    path = _store_path(store)
    if store in OPT_IN_STORES and not os.path.exists(path):
        raise HTTPException(status_code=409, detail=f"{STORE_FILES[store]} is not set up on this box — the installer creates it when the feature is turned on")
    current = await asyncio.to_thread(_read_text, path)
    if current is None:
        raise HTTPException(status_code=500, detail=f"{STORE_FILES[store]} is not readable by the brain")
    merged = parse_env(current)
    # The env-file copy of a secret shadows its file for every reader: a new
    # file value must take the copy with it, or the save changes nothing.
    superseded = [n for n in secret_updates if n in merged]
    for n in superseded:
        env_updates[n] = None
    # A renamed setting written or unset here takes its former name with it: left in the
    # file, the former name would still be read while the new one is unset
    # (settings.read_name), so choosing the default would change nothing.
    for n in [n for n in env_updates if rows[n].get("former") in merged]:
        env_updates.setdefault(rows[n]["former"], None)
    for k, v in env_updates.items():
        if v is None:
            merged.pop(k, None)
        else:
            merged[k] = v
    failed = check_constraints(rows, merged, touched=set(env_updates))
    if failed and not body.get("force"):
        return 400, {"constraints": failed}
    # The endpoint a key is checked and saved for: this save's, else the file's.
    base = endpoint(merged)
    check = None
    if "LLM_API_KEY" in secret_updates:
        # A copy brain.env does not hold cannot be dropped from here (ai_account.shadowed):
        # saving the file would change nothing, so nothing is saved.
        if ai_account.shadowed(parse_env(current)) == ai_account.ELSEWHERE:
            check = ai_account.Check(ai_account.REFUSED, ai_account.SET_ELSEWHERE)
            return 400, {"key_check": check.public(_reader(request))}
        check = await asyncio.to_thread(check_key, secret_updates["LLM_API_KEY"], base,
                                        issued=issued, account=True)
        logger.info(f"config: the new LLM key: {check.state}")
        if check.state != ai_account.WORKS and not body.get("force_key") and not (
                issued and check.state == ai_account.UNKNOWN):
            return 400, {"key_check": check.public(_reader(request))}

    # brain.env first, a copy of the key it held dropped with it: then the key file, through
    # the one save (ai_account.save_key), is the key every reader takes.
    if env_updates:
        new_text = render_env(current, env_updates)
        if new_text != current:
            # Made from `current`: written only if the file is still that (config_apply's
            # --base, under its lock), so a save racing another writer drops nothing.
            await _privileged("write", STORE_FILES[store], stdin=new_text,
                              base=config_apply.digest(current), t=_reader(request))
            logger.info(f"config: {STORE_FILES[store]} updated — {', '.join(sorted(env_updates))}")
    if "LLM_API_KEY" in superseded:
        ai_account.forget_env_copy()  # this brain reads the new file from the next session
    if "LLM_API_KEY" in secret_updates:
        await ai_account.save_key(secret_updates["LLM_API_KEY"])
    elif "LLM_BASE_URL" in env_updates or "LLM_API_KEY" in superseded:
        agent_key.follow_soon()   # OpenClaw's key file follows brain.env as it is now
    for name, value in secret_updates.items():
        if name == "LLM_API_KEY":
            continue  # saved above
        spath = os.path.expanduser(rows[name]["file"])
        await asyncio.to_thread(settings.write_secret, spath, value)
        logger.info(f"config: secret {name} written to {spath}")

    if superseded:
        logger.info(f"config: {STORE_FILES[store]} copy of {', '.join(superseded)} dropped — the file wins now")
    answer = {"ok": True, "written": sorted(n for n in env_updates if n not in superseded),
              "secrets": sorted(secret_updates), "superseded": superseded, "warnings": failed}
    if check is not None and check.note:
        answer["notice"] = _reader(request)._(check.note)
    return 200, answer


def _reader(request: Request) -> i18n.T:
    """The language of whoever reads the answer: their browser's."""
    return i18n.for_accept_language(request.headers.get("accept-language"))


# The key check (ai_account.check_key); replaced in tests: none talks to a provider.
check_key = ai_account.check_key

# The owner's "AI account" step, in the reader's language (GET /api/account).
ACCOUNT_TEXT = {
    "settings": N_("Settings"),
    "title": N_("AI account"),
    "intro": N_("Teaport uses an OpenRouter account for its answers. To use your own, "
                "paste a key from your OpenRouter account."),
    "connected": N_("An account is connected."),
    "none": N_("No account is connected yet."),
    "key": N_("OpenRouter key"),
    "save": N_("Test and save"),
    "checking": N_("Checking the key…"),
    "works": N_("The key works, and it's saved. Teaport uses it from your next "
                "conversation."),
    "refused": N_("This key didn't work: {reason}."),
    "unknown": N_("Teaport couldn't check this key: {reason}."),
    "force": N_("Save anyway"),
    "advanced": N_("Show advanced"),
    "trust": N_("If your phone warns that this page is not private, here is how to trust "
                "Teaport."),
    # OpenRouter's sign-in (openrouter_connect.py, #282), above the paste field.
    "intro_connect": N_("Teaport uses an OpenRouter account for its answers. To use your "
                        "own, connect it here, or paste a key from it."),
    "connect": N_("Connect your OpenRouter account"),
    # The sign-in returns through Teaspoon's page (a Finish button), or, without that
    # page, OpenRouter shows a code to bring back here (openrouter_connect.start).
    "connect_note": N_("You sign in to OpenRouter on this phone and approve Teaport. Then a "
                       "Teaport page asks you to tap Finish."),
    "connect_note_code": N_("You sign in to OpenRouter on this phone and approve Teaport. "
                            "OpenRouter then shows a code: copy it, come back to Teaport's "
                            "settings, and paste it into Code from OpenRouter."),
    "code_help": N_("If OpenRouter showed you a code, paste it here."),
    "code": N_("Code from OpenRouter"),
    "code_send": N_("Connect"),
    "connecting": N_("Connecting…"),
    # A key the sign-in gave that could not be saved (openrouter_connect.HELD_SECS).
    "retry_help": N_("Teaport still has the key from your OpenRouter sign-in. Tap Save it "
                     "again to try once more."),
    "retry": N_("Save it again"),
}


# The box's time zone, in the reader's language (GET /api/timezone, #558).
TIMEZONE_TEXT = {
    "title": N_("Time zone"),
    "intro": N_("Teaport tells the time in this time zone."),
    "phone": N_("Use this phone's time zone"),
    "save": N_("Save"),
    "saved": N_("Saved. Teaport tells the time in this time zone now."),
    "unknown": N_("That isn't a time zone Teaport knows."),
}


@router.get("/api/timezone")
async def timezone_state(request: Request):
    """The box's time zone and the zones it knows, with the card's words in the reader's
    language (box_timezone.py)."""
    from teaport_brain import box_timezone
    _authorize(request)
    t = _reader(request)
    # On threads: either may wait on timedatectl.
    return {"zone": await asyncio.to_thread(box_timezone.current),
            "zones": await asyncio.to_thread(box_timezone.zones),
            "text": {k: t._(v) for k, v in TIMEZONE_TEXT.items()}}


@router.put("/api/timezone")
async def timezone_set(request: Request):
    """{zone}: the box's time zone, set through config_apply as root (its `timezone` verb).
    {ok, zone, message}; a zone the box does not know is a 200 with ok false, said in the
    card."""
    from teaport_brain import box_timezone
    _authorize(request)
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="the request is not JSON") from None
    zone = body.get("zone") if isinstance(body, dict) else None
    t = _reader(request)
    if not await asyncio.to_thread(box_timezone.valid, zone):
        return {"ok": False, "zone": await asyncio.to_thread(box_timezone.current),
                "message": t._(TIMEZONE_TEXT["unknown"])}
    await _privileged("timezone", cast(str, zone))
    logger.info(f"config: the box's time zone is {zone} now")
    return {"ok": True, "zone": zone, "message": t._(TIMEZONE_TEXT["saved"])}


# The box's voice, in the reader's language (GET /api/voice, #558).
VOICE_TEXT = {
    "title": N_("Voice"),
    "intro": N_("The voice Teaport speaks with. It sets the language Teaport speaks, too."),
    "language": N_("Language"),
    "voice": N_("Choose how Teaport sounds"),
    "listen": N_("Listen"),
    "save": N_("Save"),
    "saved": N_("Saved. Teaport speaks with this voice now (on phone calls, from the next call)."),
    "unknown": N_("That isn't a voice Teaport can speak."),
}


def _voice_card(t: i18n.T, env: dict[str, str]) -> dict:
    """The Voice card's data: the languages and their voices (voices.choices, the list
    the setup page shows), named in t's language, which have a preview clip, the voice
    the box speaks now and the room's wake phrase with it (box_voice.wake_phrase)."""
    from teaport_brain import box_voice, engine_tts, voices
    served = engine_tts.served_voices(quiet=True)
    merged = {**os.environ, **env}
    current = settings.setting("TTS_VOICE", env=merged)
    lang = i18n.voice_lang(current, settings.setting("TTS_LANGUAGE", env=merged))
    langs = [{"lang": code, "name": box_voice.language_name(t, code),
              "voices": [{"id": v, "label": voices.label(t, v),
                          "clip": voices.preview(v) is not None}
                         for v in voices.choices(code, served)]}
             for code in voices.OFFERED]
    wake = box_voice.wake_phrase(env, box_voice.read_env(box_voice.LOCAL_AUDIO_ENV), lang)
    return {"voice": current, "lang": lang, "languages": [x for x in langs if x["voices"]],
            "wake": t._(WAKE_LINE).format(phrase=wake) if wake else "",
            "text": {k: t._(v) for k, v in VOICE_TEXT.items()}}


# The wake phrase's line (the setup page's joining line says the same).
WAKE_LINE = N_('To talk to Teaport, say "{phrase}".')


@router.get("/api/voice")
async def voice_state(request: Request):
    """The box's voice and the voices it can speak with (#558)."""
    _authorize(request)
    return await asyncio.to_thread(_voice_card, _reader(request), await brain_env())


@router.put("/api/voice")
async def voice_set(request: Request):
    """{voice}: the box's voice, saved in brain.env like any setting (save_values: as
    root, through config_apply), TTS_LANGUAGE dropped so the voice's own language is the
    box's. This brain takes it at once (box_voice.set_box_voice): its environment, which
    each new session reads, and every open session on the box's voice -- the room's,
    asleep or not, with its wake phrase -- switches now, no restart. {ok, voice, message,
    wake}."""
    from teaport_brain import box_voice, engine_tts, voices
    _authorize(request)
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="the request is not JSON") from None
    voice = body.get("voice") if isinstance(body, dict) else None
    t = _reader(request)
    served = await asyncio.to_thread(engine_tts.served_voices, 1.0, True)
    if not (isinstance(voice, str) and any(voice in voices.choices(code, served)
                                           for code in voices.OFFERED)):
        return {"ok": False, "message": t._(VOICE_TEXT["unknown"])}
    status, content = await save_values(request, {"store": "brain_env", "values": {
        "TTS_VOICE": voice, "TTS_LANGUAGE": None}})
    if status != 200:
        return JSONResponse(status_code=status, content=content)
    switched = box_voice.set_box_voice(voice)
    logger.info(f"config: the box's voice is {voice} now ({switched} open session(s) switched)")
    card = await asyncio.to_thread(_voice_card, t, await brain_env())
    return {"ok": True, "voice": voice, "message": t._(VOICE_TEXT["saved"]), "wake": card["wake"]}


@router.get("/config/voices/{name}", include_in_schema=False)
async def voice_clip(name: str):
    """A voice's preview clip (voices.preview): static, like the fonts."""
    from teaport_brain import voices
    path = voices.preview(name.removesuffix(".mp3")) if name.endswith(".mp3") else None
    if path is None:
        raise HTTPException(status_code=404)
    return FileResponse(path, media_type="audio/mpeg",
                        headers={"Cache-Control": "public, max-age=86400"})


async def brain_env() -> dict[str, str]:
    """brain.env's values as the file has them now ({} when it cannot be read)."""
    return parse_env(await asyncio.to_thread(_read_text, _store_path("brain_env")) or "")


def endpoint(brain_env: dict[str, str]) -> str | None:
    """The AI endpoint a key is for: brain.env's LLM_BASE_URL as the file has it now
    (a save on this page changes it before any restart), else this process's."""
    return brain_env.get("LLM_BASE_URL") or os.getenv("LLM_BASE_URL")


@router.get("/api/account")
async def account(request: Request):
    """The owner's AI account step: whether it is offered here (the box's endpoint is
    OpenRouter's: OpenRouter keys only, #283), whether a key is set, how the trial
    credit stands (credit.py, #280) -- or, while answers are refused for it, that the
    account ran out of credit (ai_account.RAN_OUT_OF_CREDIT) --, whether OpenRouter's
    sign-in is offered (#282), and the step's words. The key itself is never returned."""
    from teaport_brain import openrouter_connect  # it builds on this module
    _authorize(request)
    credit.MONITOR.poke()  # the owner looks at the account: read the credit again, soon
    t = _reader(request)
    rows = _rows()
    stored = await brain_env()
    base = endpoint(stored)
    state = credit.MONITOR.state()
    line = credit.MONITOR.page_line(t)
    # Answers refused for credit on an account of the owner's (not the trial credit, whose
    # own line says so): the page says it too, as the voice does (llm_error_speaker).
    # Imported here, as openrouter_connect is: that module is the brain's pipeline's.
    from teaport_brain.llm_error_speaker import ANSWERS
    out = state == credit.OWN and ANSWERS.out_of_credit()
    if out:
        line = t._(ai_account.RAN_OUT_OF_CREDIT)
    try:
        connect = await openrouter_connect.status(request, stored)
    except Exception as e:  # noqa: BLE001 -- the paste field never depends on the sign-in
        logger.warning(f"config: the sign-in's state could not be read ({e!r})")
        connect = {"offered": False}
    return {"offered": ai_account.is_openrouter(base),
            "key_set": _secret_is_set(rows["LLM_API_KEY"], stored),
            "connect": connect,
            # The trial credit (#280): its state, and the page's line about it (None off
            # it); or, with "out", the line that the account ran out of credit.
            "credit": {"state": state, "line": line, **({"out": True} if out else {})},
            "trusted_cert": settings_access.pairing.TRUSTED_CERT,
            "lang": t.lang.replace("_", "-"), "dir": t.dir,
            "text": {k: t._(v) for k, v in ACCOUNT_TEXT.items()}}


# ------------------------------------------------------------------ the owner's login
# The "Create your login" card (#421): offered while a login is pending on this box, for
# an owner whose box got online without the setup page (Ethernet, voice-only Wi-Fi setup).
# Once the login exists, the "Your login" card changes its password, given the current
# one (#508). The creating and the changing are owner_login's, through login_apply as
# root; the passwords go there and nowhere else (no log line, no answer).


def _owner_login():
    """Replaced in tests."""
    from teaport_brain import owner_login
    return owner_login.Login()


def _login_body(body, keys=("password", "again")) -> tuple:
    """The `keys` of the body ({password, again}) as owner_login.Secrets; a 400 for
    anything else."""
    from teaport_brain import owner_login
    fields = [body.get(k) if isinstance(body, dict) else None for k in keys]
    if not all(isinstance(f, str) for f in fields):
        raise HTTPException(status_code=400, detail=" and ".join(keys) + " must be text")
    return tuple(owner_login.Secret(f) for f in fields if isinstance(f, str))


@router.get("/api/login")
async def login_state(request: Request):
    """Which card is offered -- "Create your login" (offered: one is pending) or "Your
    login" (change: one exists) -- and its words in the reader's language."""
    from teaport_brain import owner_login
    _authorize(request)
    t = _reader(request)
    state = await asyncio.to_thread(_owner_login().state)
    pending = state == owner_login.PENDING
    table = owner_login.TEXT if pending else owner_login.CHANGE_TEXT
    return {"offered": pending, "change": state == owner_login.CREATED,
            "username": owner_login.USERNAME,
            "lang": t.lang.replace("_", "-"), "dir": t.dir,
            "text": {k: owner_login.say(t, v) for k, v in table.items()}}


@router.post("/api/login")
async def login_create(request: Request):
    """{password, again}: the login, made once. {ok, message}: the message in the reader's
    language; a refusal is a 200 with ok false, as the card shows it in place."""
    from teaport_brain import owner_login
    _authorize(request)
    try:
        # Straight into Secrets: no variable of this frame holds the password as text, for
        # a traceback that prints them (loguru's diagnose).
        password, again = _login_body(await request.json())
    except ValueError:
        raise HTTPException(status_code=400, detail="the request is not JSON") from None
    t = _reader(request)
    # Setup is unfinished until the license is accepted, as on the setup page, where it comes
    # first (#465): while it waits, the login waits for it too.
    from teaport_brain import owner_license
    if await asyncio.to_thread(_owner_license().pending):
        logger.info("config: the owner's login not created (the license first) from Settings")
        return {"ok": False, "why": "license_first",
                "message": owner_license.say(t, owner_license.TEXT["login_first"])}
    ok, why = await asyncio.to_thread(_owner_login().create, password, again)
    logger.info("config: the owner's login " + ("created" if ok else f"not created ({why})")
                + " from Settings")
    msgid = owner_login.TEXT["created"] if ok else owner_login.WHY[why]
    return {"ok": ok, "why": why or None, "message": owner_login.say(t, msgid)}


@router.post("/api/login/password")
async def login_change(request: Request):
    """{current, password, again}: the login's new password. {ok, why, message}, as
    POST /api/login: a refusal is a 200 with ok false, said in the card."""
    from teaport_brain import owner_login
    _authorize(request)
    try:
        current, password, again = _login_body(await request.json(),
                                               ("current", "password", "again"))
    except ValueError:
        raise HTTPException(status_code=400, detail="the request is not JSON") from None
    ok, why = await asyncio.to_thread(_owner_login().change, current, password, again)
    logger.info("config: the owner's login password " + ("changed" if ok else f"not changed ({why})")
                + " from Settings")
    t = _reader(request)
    msgid = owner_login.CHANGE_TEXT["changed"] if ok else owner_login.CHANGE_WHY[why]
    return {"ok": ok, "why": why or None, "message": owner_login.say(t, msgid)}
# ------------------------------------------------------------------ the owner's license
# The "Read the license" card (#465), beside "Create your login": offered while setup is
# unfinished on a box provisioning marked for it and nobody has accepted the license there
# yet, for an owner whose box got online without the setup page (or whose setup page had no
# copy of the license to show). Setup finishes only once it is accepted, and the login card
# waits for it (login_create); nothing else on the box does (the engine runs under the box's
# appliance key). An acceptance made, while it may still be replaced, shows its email masked,
# with "Not you? Accept again". The recording is
# owner_license's, through license_accept and license_link as root; the email goes there
# and nowhere else (no log line, no answer).


def _owner_license():
    """Replaced in tests."""
    from teaport_brain import owner_license
    return owner_license.License()


@router.get("/api/eula")
async def eula_state(request: Request):
    """Whether the card is offered, the license's text when it is, and the card's words in
    the reader's language. The text is the helper's (the channel's manifest, checked)."""
    from teaport_brain import owner_license
    _authorize(request)
    t = _reader(request)
    lic = _owner_license()
    state = await asyncio.to_thread(lic.state)
    # Accepted while setup is unfinished: whose email (masked), and whether it may still be
    # replaced ("Not you? Accept again"; license_accept.py says why it is shown).
    accepted = await asyncio.to_thread(lic.accepted) if state in (owner_license.QUEUED, owner_license.RECORDED) else None
    wanted = state == owner_license.PENDING or bool(accepted and accepted["replaceable"])
    doc = await asyncio.to_thread(lic.text) if wanted else None
    words = {k: owner_license.say(t, v) for k, v in owner_license.TEXT.items() if k != "accepted_as"}
    if accepted:
        words["accepted_as"] = owner_license.say(t, owner_license.TEXT["accepted_as"], email=accepted["email"])
    lost = await asyncio.to_thread(lic.link_lost)
    if lost:
        words["link_lost"] = owner_license.say(t, owner_license.TEXT[lost])
    return {"offered": state == owner_license.PENDING, "state": state, "accepted": accepted, "link_lost": bool(lost),
            "license": doc, "lang": t.lang.replace("_", "-"), "dir": t.dir, "text": words,
            "why_unavailable": (owner_license.say(t, owner_license.WHY["unavailable"])
                                if wanted and doc is None else None)}


@router.post("/api/eula")
async def eula_accept(request: Request):
    """{email, accept: true, eula_sha256 (of the text shown), owner_use (personal or
    business), replace, terms_sha256 (the Commercial License Terms shown, if any),
    organization, signer_name, signer_role, authorized (a business owner's, with the
    terms)}: the owner's acceptance, recorded (or queued) and linked; with replace, in place
    of the one on the box while it may still be replaced. {ok, why, state, message}: a
    refusal is a 200 with ok false, as the card shows it in place."""
    from teaport_brain import owner_license
    _authorize(request)
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="the request is not JSON") from None
    if not isinstance(body, dict) or not isinstance(body.get("email"), str) \
            or not isinstance(body.get("eula_sha256"), str):
        raise HTTPException(status_code=400, detail="email and eula_sha256 must be text")
    terms_sha = body.get("terms_sha256")
    business = {k: body.get(k) for k in ("organization", "signer_name", "signer_role")}
    ok, why = await asyncio.to_thread(_owner_license().accept, body["email"], body["eula_sha256"],
                                      body.get("accept") is True, body.get("owner_use"),
                                      body.get("replace") is True,
                                      terms_sha256=terms_sha if isinstance(terms_sha, str) and terms_sha else None,
                                      business=business, authorized=body.get("authorized") is True)
    logger.info("config: the owner's license acceptance " + (why if ok else f"not recorded ({why})")
                + " from Settings")
    t = _reader(request)
    msgid = owner_license.TEXT[why] if ok else owner_license.WHY[why]
    return {"ok": ok, "why": None if ok else why, "state": why if ok else None,
            "message": owner_license.say(t, msgid)}


@router.post("/api/restart")
async def restart(request: Request):
    _authorize(request)
    body = await request.json()
    unit = body.get("unit")
    units = {u for st in config_schema.load()["stores"].values() for u in st["services"]}
    if unit not in units:
        raise HTTPException(status_code=400, detail=f"unit must be one of {sorted(units)}")
    await _privileged("restart", unit)
    logger.info(f"config: restart of {unit} requested from the config page")
    return {"ok": True, "unit": unit, "in_seconds": 2}


# ------------------------------------------------------------------ Wi-Fi
# The online half of Wi-Fi setup (wifi.py): see the box's network, scan, switch — a
# switch that fails puts the old connection back — or start the offline setup network
# (teaport-wifi-setup, wifi_setup.py), which takes the box off its current network.
# Behind the page's token like everything else here; the setup network's own page is
# the unauthenticated one, and it is a separate, short-lived process.

_wifi_lock = asyncio.Lock()
_SETUP_BUSY = "this box is already in setup mode"


def _wifi_nm():
    from teaport_brain.wifi import NM
    return NM()


async def _wifi_setup_busy() -> bool:
    """The setup unit has the radio: running, starting, stopping, or about to start
    (config_apply's restart runs it from a two-second timer). Replaced in tests."""
    from teaport_brain import config_apply, wifi_voice
    _, out, _ = await _run("systemctl", "show", "-p", "ActiveState", "--value", "--",
                           wifi_voice.UNIT + ".service")
    if out.strip() in ("active", "activating", "deactivating", "reloading"):
        return True
    _, out, _ = await _run("systemctl", "list-units", "--plain", "--no-legend", "--state=waiting",
                           "--", config_apply._restart_timer(wifi_voice.UNIT))
    return bool(out.strip())


def _wifi_state(nm) -> dict:
    dev = nm.wifi_device()
    if not dev:
        return {"available": False}
    from teaport_brain import wifi_setup, wifi_voice
    connection = nm.active_wifi(dev)
    setup = None
    try:
        with open(os.path.join(wifi_setup.STATUS_DIR, wifi_setup.STATUS_FILE)) as f:
            setup = {k: v for k, v in json.load(f).items() if k != "password"}
    except (OSError, ValueError):
        pass
    # The network setup mode opens, named as the setup unit names it: the flash-time
    # WIFI_SETUP_SSID from wifi-setup.env (which the brain does not load), else teaport-
    # and the MAC's last four hex digits. The page shows it in the Wi-Fi card, in place
    # of a section of its own for two values it cannot change.
    setup_ssid = None
    if wifi_voice.available():
        text = _read_text(_store_path("wifi_setup_env")) or ""
        setup_ssid = wifi_setup.setup_ssid(nm.mac(dev), parse_env(text).get("WIFI_SETUP_SSID", ""),
                                           quiet=True)
    # Online through the Wi-Fi itself: on Ethernet the box is online whatever the Wi-Fi does.
    return {"available": True, "device": dev, "connection": connection,
            "online": nm.online(dev) if connection else False,
            "setup_installed": wifi_voice.available(), "setup_last": setup,
            "setup_ssid": setup_ssid}


@router.get("/api/wifi")
async def wifi_state(request: Request):
    _authorize(request)
    return await asyncio.to_thread(_wifi_state, _wifi_nm())


@router.post("/api/wifi/scan")
async def wifi_scan(request: Request):
    _authorize(request)
    if await _wifi_setup_busy():  # the radio is an access point: it cannot scan
        raise HTTPException(status_code=409, detail=_SETUP_BUSY)
    nm = _wifi_nm()
    dev = await asyncio.to_thread(nm.wifi_device)
    if not dev:
        raise HTTPException(status_code=404, detail="this box has no Wi-Fi device")
    return {"networks": await asyncio.to_thread(nm.scan, dev)}


@router.post("/api/wifi/connect")
async def wifi_connect(request: Request):
    _authorize(request)
    body = await request.json()
    ssid = str(body.get("ssid") or "").strip()
    password = str(body.get("password") or "")
    hidden = bool(body.get("hidden"))
    # Shown after "Could not switch to <name>: " on the settings page (config.html).
    if not ssid:
        raise HTTPException(status_code=400, detail="enter the network's name")
    if len(ssid.encode()) > 32:
        raise HTTPException(status_code=400, detail="that network name is too long for Wi-Fi")
    if password and not 8 <= len(password) <= 63:
        raise HTTPException(status_code=400, detail="Wi-Fi passwords are 8 to 63 characters")
    if _wifi_lock.locked():
        raise HTTPException(status_code=409, detail="a Wi-Fi change is already in progress")
    async with _wifi_lock:
        # Its timeout would put back the network it found, undoing this switch.
        if await _wifi_setup_busy():
            raise HTTPException(status_code=409, detail=_SETUP_BUSY)
        from teaport_brain.wifi import switch
        nm = _wifi_nm()
        dev = await asyncio.to_thread(nm.wifi_device)
        if not dev:
            raise HTTPException(status_code=404, detail="this box has no Wi-Fi device")
        ok, why = await asyncio.to_thread(switch, nm, dev, ssid, password, hidden)
    logger.info(f"config: Wi-Fi switch to {ssid!r} from the config page: {'ok' if ok else why}")
    return {"ok": ok, "ssid": ssid, "error": why or None}


@router.post("/api/wifi/setup")
async def wifi_setup_start(request: Request):
    _authorize(request)
    from teaport_brain import wifi_voice
    if not wifi_voice.available():
        raise HTTPException(status_code=404, detail="Wi-Fi setup is not installed on this box")
    if _wifi_lock.locked():
        raise HTTPException(status_code=409, detail="a Wi-Fi change is already in progress")
    async with _wifi_lock:
        # "restart" on a running unit would stop it mid-setup and start it over.
        if await _wifi_setup_busy():
            raise HTTPException(status_code=409, detail=_SETUP_BUSY)
        await _privileged("restart", wifi_voice.UNIT)
    logger.info("config: Wi-Fi setup network started from the config page")
    return {"ok": True}
