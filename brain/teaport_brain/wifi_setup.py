#
# teaport — Wi-Fi setup: a temporary setup network and a phone page (teaport-wifi-setup).
#
# How a box with no internet gets onto one, with no LLM involved (the cloud model needs
# the internet the box does not have yet):
#
#   1. scan the networks in range (one radio: it cannot scan while it is an access point)
#   2. become an access point, teaport-ab12 (the last four hex digits of the Wi-Fi MAC),
#      WPA2 with a password -- the one written at flash time for the paper insert
#      (WIFI_SETUP_PASSWORD in /etc/teaport/wifi-setup.env), else a fresh random one each
#      time: twelve characters in three groups of four, "k7mq-x4tn-p9wr"
#      (setup_password), the hyphens part of it -- what the screen shows is what is typed
#   3. serve the setup page at 10.42.0.1 (wifi.AP_ADDRESS, pinned in the setup profile),
#      on PAGE_PORT, which the unit's iptables rule makes port 80 for that address (port
#      80 itself is the front door's — Caddy's http->https redirect). Only to the setup
#      network: binding that address is not enough (Linux takes a packet for any of its
#      addresses on any interface, so a host on the box's other networks can route
#      10.42.0.1 to it), so the server answers only clients whose address is in the
#      setup network's subnet (_Server.verify_request; a LAN host cannot complete a TCP
#      handshake from a spoofed 10.42.0.x address). The DNAT rule has no -i: the setup
#      network's interface is the code's choice at run time (NM.wifi_device), unknown to
#      the root unit that adds the rule. NM's dnsmasq answers every name with that
#      address (/etc/NetworkManager/dnsmasq-shared.d/teaport-captive.conf, put there by
#      the unit for as long as it runs), so a
#      phone's captive-portal probe lands here and the OS opens the page by itself;
#      http://teaport-ab12.local is the fallback (avahi-publish, while the network is up)
#   4. the user picks a network and types its password on the phone; the access point
#      goes down and the box joins it. Internet confirmed: done. Otherwise the network's
#      new profile is dropped, the access point comes back and the page says why.
#      The page is one form and one post, shown a step at a time (the voice, the license,
#      the login, the AI account, the network, its password: "the page", below, says how,
#      and what it is without script); everything said here of "the page" is that form's.
#      The page also takes the key of the owner's own AI account (an OpenRouter key,
#      optional: left empty, the box keeps the account it has) -- but not on a box still
#      on the starter credit it shipped with (Setup.starter): its owner is not asked for
#      an account before they have said a word to it. It goes with the Wi-Fi
#      choice, in memory only, and is checked once the box is online through the network
#      picked -- setup mode itself has no internet -- by the one way every page takes a
#      key (ai_account.adopt): saved only if the provider accepts it. How that went rides
#      in the "connected" status, and the voice says it (wifi_voice.py); a key never
#      leaves this process but to the provider and the brain's key file.
#      On a box provisioning marked for it, the page also has a "Create your login" step
#      (#421): a password, typed twice, for the box's admin account (owner_login.py).
#      Required while a login is pending (as on the DGX Spark): a step that could be
#      skipped would leave the box's login to whoever makes it first, for as long as the
#      owner has none (login_apply.py's known window). A box whose helper cannot answer
#      shows no step, and still gets online, as does one whose create failed for the
#      system's reason, not the password's (owner_login.SYSTEM): from then on in that run
#      the step may be left empty. It needs no internet, so the login is made as
#      the form arrives, through the root helper, before the join begins; a password the
#      helper does not take, or a create that fails, brings the page back with the reason
#      and no join. The form can now make the box's admin account, so the page answers
#      only under its own names (Handler._own_host: a captive probe's name is sent there,
#      which also defeats DNS rebinding -- NM's dnsmasq answers every name with the box),
#      a post must come from the page itself (Handler._cross_site), and a second tap
#      while the first is under way gets the first one's answer, not an error.
#      Beside it, on a box provisioning marked for it, a "Read the license" step (#465):
#      the Teaport Engine License's whole text, the owner's email and a box to tick
#      (owner_license.py). Required while setup is unfinished and nobody has accepted the
#      license there, as the login is: the join waits for it, as setup can finish only once
#      it is accepted. It needs no internet either: the acceptance is recorded with Teaspoon
#      AI once the box is online (license_accept.py's queue, sent as root), so it is taken
#      as the form arrives, before the join; one the helper refuses brings the page back
#      with the reason and no join. A box with no copy of the license to show (and no
#      internet to fetch one) says setup finishes once the license is accepted in
#      Settings, online, and joins without it: the join is how the box gets online to
#      fetch it, and setup stays unfinished until then (license_link.py). Only setup
#      waits: the engine runs all the while.
#      The page also sends the phone's time zone (Intl's, by its script: a hidden field,
#      tz), and the box takes it as the join begins while its own zone is still the one
#      it shipped with (box_timezone.py, #558): no internet needed, and "what time is it?"
#      answers in the owner's time from then on.
#      The page's language is also the one the box speaks from then on (box_voice.py,
#      #558): on its first step the page says which (English, said as such, for a page
#      language with no voice yet), and once the join puts the box online the unit sets
#      that language's voice in brain.env, while brain.env names none. The "connected"
#      status carries it (`voice`) for the brain to switch to at once, and the room's
#      wake phrase (`wake`), which the "connected" screen shows too.
#   5. ten minutes without success, or the unit stopped (a spoken "cancel", SIGTERM):
#      the access point goes down, a half-done join is undone, and the connection the
#      box had before is brought back up. A first-time setup (first_time: a box never
#      online, with no connection to bring back) has no ten minutes: its setup network
#      stays up until a phone joins a network through it, or it is stopped (#558). The
#      unit's hard stop is its watchdog (WatchdogSec=, pinged from the main loop: _alive),
#      not a running time, so a setup that waits is not cut short while one that hangs is.
#
# The setup network's name and password, and then how the join goes, are also on the
# box's display if it has one (display.py: the OLED avatar's screens), with a QR code
# that a phone camera joins the setup network from (wifi_qr). Its text follows display's
# one rule (#207): where the avatar says "unicode", the screen's words are in the
# reader's language and network names are as they are; elsewhere both are ASCII English
# (names folded). The reader's language is the voice's until a phone asks for a join,
# then that page's (Setup.lang); the voice and the page speak the user's language.
#
# The brain (wifi_voice.py) starts this unit, points at the screen (or, without one,
# speaks the network, the password and the address), and follows status.json in the unit's RuntimeDirectory (phase: scanning,
# ap_up, joining, connected, failed, timeout, error) to say what happened — the phone
# has left the page by then. Each run has its own run id, so a stale file is never read
# as this run's news.
#
# No Pipecat import: this runs alone, briefly, on a box that is short of memory. The
# password is never logged, and the page and status file show only what the user is
# already told aloud.
#
import argparse
import html
import json
import math
import os
import random
import re
import secrets
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import ipaddress
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import NamedTuple, cast

from teaport_brain import ai_account, box_timezone, box_voice, conversation_log, display, i18n
from teaport_brain import owner_license, owner_login, voices, wake_words
from teaport_brain import license_accept, login_apply, sdnotify
from teaport_brain.i18n import N_
from teaport_brain.settings import setting, state_dir
from teaport_brain.wifi import AP_ADDRESS, AP_PREFIX, CONNECT_WAIT_SECS, NM, logo_html
from teaport_brain.wifi import PAGE_LANG_FONTS, PAGE_TOKENS

# Where the page listens. teaport-wifi-setup.service sends AP_ADDRESS:80 here with an
# iptables DNAT rule while it runs (packaging/wifi-setup/wifi-setup-net names this port too).
PAGE_PORT = 7869
# The page is open to anyone on the setup network: a form is a few hundred bytes, a
# request that dawdles is dropped, and only so many are served at once.
MAX_FORM_BYTES = 4096
REQUEST_TIMEOUT_SECS = 10
# How long a second tap waits for the first one's answer (a login being created) before
# it says the login is still being created.
POST_WAIT_SECS = 30
MAX_CLIENTS = 32
# How long a run, as it ends, waits for the time zone it is setting (Setup._take_zone).
ZONE_WAIT_SECS = 5.0
# How long the setup network's address may take to show on the device once NM says the
# network is up (only a warning when it does not: the page is bound to it regardless).
ADDRESS_WAIT_SECS = 5.0
SSID_PREFIX = "teaport-"
# How long a setup network waits for a phone to join a network through it: MINUTES, then
# the connection the box had is put back. Not on a box's first-time setup (first_time:
# never online, and no connection to put back), which waits until a phone joins (#558).
MINUTES = 10
# The brain's marker that the box has been online (first_boot.is_new), in the state
# directory this unit shares with it: absent, the box is new.
DONE_MARKER = "setup-done"
# Read here only for first_time(): the marker is written only with it on.
FIRST_BOOT = cast("bool", setting("TEAPORT_SETUP_ON_FIRST_BOOT"))  # a flag row
# The screen's id on the box's display: the brain's "getting ready" one (first_boot) uses
# it too, so this unit's screens take its place.
SCREEN_ID = "wifi-setup"
# The default password (setup_password): GROUPS groups of GROUP_LEN characters joined by
# "-", from lowercase letters and digits a reader cannot confuse (no 0/o, no 1/l/i) nor a
# listener (no q: in Japanese it is キュー, which sounds as 9, きゅう). 30^12, about
# 2^58.9: out of reach of an offline guess at a captured WPA2 handshake, which
# eight digits (10^8) were not. Scanned from the QR code, it costs nothing to type; read
# from the screen it is three short groups, and spoken, each character and "dash".
PASSWORD_ALPHABET = "abcdefghjkmnprstuvwxyz23456789"
GROUPS, GROUP_LEN = 3, 4
STATUS_FILE = "status.json"
# The package's static files (the logo's, the fonts': FONTS).
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
# The unit's RuntimeDirectory=teaport-wifi-setup (kept after the run with
# RuntimeDirectoryPreserve=yes, so the brain reads how it ended).
STATUS_DIR = "/run/teaport-wifi-setup"
# The display's lines: what wifi_voice says aloud, for reading off the box, under the
# title "Setup mode", then "Wi-Fi" once the box has left setup mode and is on the
# user's network (Setup._run; their words are the catalogs' "screen" entries, #207).
CONNECTED_SCREEN_SECS = 10
# The voice's language, handed to this unit by the brain as it starts it (hand_language,
# from wifi_voice): the unit is started through config_apply, which passes nothing on. A
# file in the run user's state directory, which the brain and this unit share (both run
# as that user). It is good for one start, the next within LANG_FRESH_SECS, and the unit
# removes it as it reads it: a start nobody handed a language to (the config page, a
# systemctl by hand, a voice start that never ran) does not inherit an old one, and its
# screens begin in English, as does one whose file names no catalog.
LANG_FILE = "wifi-setup-lang"
# config_apply starts the unit two seconds after the brain asks; the voice gives up on a
# unit that has not reported in a minute (wifi_voice.START_TIMEOUT_SECS).
LANG_FRESH_SECS = 120.0
# How long avahi-publish must stay up before its .local name is shown.
PUBLISH_SETTLE_SECS = 0.2
# The status reason when the page's server cannot start; English only (see _run).
PAGE_FAILED = "the Wi-Fi page could not start"
# The status reason when the box has no Wi-Fi device: nothing a retry can change.
NO_WIFI_DEVICE = N_("this box has no Wi-Fi device")
# Read by the unit (EnvironmentFile=-/etc/teaport/wifi-setup.env), which the flasher
# writes so the paper insert can carry the password. Unset: a fresh one per setup.
PASSWORD = cast("str", setting("WIFI_SETUP_PASSWORD", default=""))  # a secret row: the password, or ""
SSID = cast("str", setting("WIFI_SETUP_SSID", default=""))  # a string row: the name, or ""


def log(msg: str) -> None:
    print(f"[wifi-setup] {msg}", flush=True)


def first_time(previous: dict | None, enabled: bool | None = None,
               directory: str | None = None) -> bool:
    """A first-time setup: the box has never been online (first boot's marker absent,
    with first boot on: only then is it written) and has no connection to put back. Its
    setup network waits until a phone joins: a timeout would put back nothing, and on a
    box with no microphone only a power cycle would start it again (#558)."""
    on = FIRST_BOOT if enabled is None else enabled
    return (bool(on) and previous is None
            and not os.path.exists(os.path.join(directory or state_dir(), DONE_MARKER)))


# ------------------------------------------------------------------ the screens' language

def lang_path() -> str:
    return os.path.join(state_dir(), LANG_FILE)


def hand_language(lang: str, path: str | None = None) -> None:
    """The brain, about to start this unit: its screens begin in `lang` (a catalog's
    name, i18n.T.lang: the voice's). Written whole or not at all (a temporary file of its
    own, renamed into place); raises OSError when it cannot be."""
    path = path or lang_path()
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=os.path.basename(path) + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(lang + "\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def handed_language(path: str | None = None, now=time.time) -> i18n.T:
    """The language the brain handed over for this start (hand_language), taken: the file
    goes as it is read. English without one, or with one older than LANG_FRESH_SECS."""
    path = path or lang_path()
    try:
        with open(path, encoding="utf-8") as f:
            age = now() - os.fstat(f.fileno()).st_mtime
            lang = f.read(64).strip() if abs(age) <= LANG_FRESH_SECS else ""
    except (OSError, ValueError):
        lang = ""
    try:
        os.unlink(path)
    except OSError:
        pass
    return i18n.chosen(lang) or i18n.get(i18n.SOURCE_LANG)


# ------------------------------------------------------------------ the box's identity

def setup_ssid(mac: str, override: str = "", quiet: bool = False) -> str:
    """teaport-ab12 from the Wi-Fi MAC's last four hex digits (two boxes never clash).
    An override that is all hex digits ("12345678", "cafe") is refused: ZXing-based
    scanners (many Android camera apps) read such an SSID in the QR code as raw bytes,
    and join a network that does not exist. `quiet`: the refusal is not logged (the
    config page asks on every load; the setup unit, which logs it, is what uses it)."""
    name = override.strip()[:32]
    if re.fullmatch(r"[0-9A-Fa-f]+", name):
        if not quiet:
            log(f"WIFI_SETUP_SSID {name!r} is all hex digits, which some phones read as bytes "
                "— using the MAC-based name")
        name = ""
    if name:
        return name
    hexdigits = re.sub(r"[^0-9a-f]", "", mac.lower())
    return SSID_PREFIX + (hexdigits[-4:] if len(hexdigits) >= 4 else "0000")


# The symbols the voice can name when it spells the password (wifi_voice._SYMBOLS; kept
# apart because this module must not import Pipecat). Any other symbol would reach the
# voice bare, and a comma or a slash read aloud is a pause or nothing.
PASSWORD_SYMBOLS = frozenset("-_.@!#&* ")


def valid_password(password: str) -> bool:
    """A flash-time password this unit uses as given: 8 to 63 characters (WPA2), every one
    an ASCII letter, a digit or one of PASSWORD_SYMBOLS, so the voice can spell it."""
    return 8 <= len(password) <= 63 and all(
        (c.isascii() and c.isalnum()) or c in PASSWORD_SYMBOLS for c in password)


def new_password() -> str:
    """A fresh password from the system's CSPRNG (secrets): GROUPS groups of GROUP_LEN
    characters of PASSWORD_ALPHABET, joined by "-" (also what `teaport setup-card
    --new-password` writes for a printed insert, provision.py)."""
    return "-".join("".join(secrets.choice(PASSWORD_ALPHABET) for _ in range(GROUP_LEN))
                    for _ in range(GROUPS))


def setup_password(fixed: str = "") -> str:
    """The flash-time password if valid (valid_password), else a fresh one
    (new_password)."""
    fixed = fixed.strip()
    if fixed:
        if valid_password(fixed):
            return fixed
        log("WIFI_SETUP_PASSWORD is not 8-63 letters, digits and - _ . @ ! # & * or space "
            "— using a random one")
    return new_password()


# ------------------------------------------------------------------ status for the brain

class Status:
    """status.json in the RuntimeDirectory, replaced atomically per phase."""

    def __init__(self, directory: str, run_id: str):
        self._path = os.path.join(directory, STATUS_FILE)
        self.run_id = run_id
        self.data: dict = {}

    def set(self, phase: str, **fields) -> None:
        self.data = {"run_id": self.run_id, "phase": phase, "time": time.time(), **fields}
        tmp = self._path + ".tmp"
        try:
            with open(tmp, "w") as f:
                json.dump(self.data, f)
            os.replace(tmp, self._path)
        except OSError as e:
            log(f"status not written ({e})")
        log(f"phase: {phase}" + (f" ({fields.get('target') or fields.get('reason')})"
                                 if fields.get("target") or fields.get("reason") else ""))


# ------------------------------------------------------------------ the page
#
# One form, one post to /connect, shown a step at a time (the owner, 2026-12-21: "still a
# long scroll"). The steps are sections of the one form, in the order render_page gives
# them: the voice, the license, the login, the AI account, the network, its password --
# each only where this run offers it. Wi-Fi comes last because the button that ends the
# page is its own: Connect posts everything, and the phone then loses the page.
#   The page's script (SETUP_SCRIPT) only shows one section at a time, with Back and
#   Continue, and checks a step before leaving it; what it checks, it checks by the
#   server's own numbers and says in the server's own words, both written into the
#   step's data- attributes here, so the two cannot disagree. The server still checks
#   everything (Handler._answer), and what it refuses comes back on the step it concerns
#   (render_page's error_step).
#   Without script (or when the script fails: it then takes its own class off <html>),
#   every section shows, one under the other, and the page is the long form it was.
#   Nothing is kept on the phone: no cookie, no storage. The step's name is also put in
#   the address's fragment (#wifi; not an element's id, so the browser scrolls nowhere),
#   only so that a phone's Back gesture goes a step back instead of closing the page; the
#   page works the same where that does nothing.
#   Conservative on purpose (a captive-portal sheet may be an old WebView): the script is
#   ES5, the CSS has no grid, no flex gap, no logical properties without their -webkit-
#   forms, and what an old browser lacks (:has, :focus-visible, masks) only costs polish.

# The steps' names: a section's id is "step-" + the name, and render_page's `error_step`
# is one of them.
STEP_VOICE, STEP_LICENSE, STEP_LOGIN, STEP_ACCOUNT = "voice", "license", "login", "account"
STEP_WIFI, STEP_PASSWORD = "wifi", "password"

# The page's headings in the config page's Archivo (static/, served by this unit at
# FONTS' paths: the box is offline, so the font is the box's own copy or the phone's
# system font, which is what shows until it loads, and for good if it does not).
FONTS = {"/font/archivo-700.woff2": "font-archivo-latin-700-normal.woff2",
         "/font/archivo-700-ext.woff2": "font-archivo-latin-ext-700-normal.woff2"}
_LATIN = ("U+0000-00FF,U+0131,U+0152-0153,U+02BB-02BC,U+02C6,U+02DA,U+02DC,U+0304,U+0308,"
          "U+0329,U+2000-206F,U+20AC,U+2122,U+2191,U+2193,U+2212,U+2215,U+FEFF,U+FFFD")
_LATIN_EXT = ("U+0100-02BA,U+02BD-02C5,U+02C7-02CC,U+02CE-02D7,U+02DD-02FF,U+0304,U+0308,"
              "U+0329,U+1D00-1DBF,U+1E00-1E9F,U+1EF2-1EFF,U+2020,U+20A0-20AB,U+20AD-20C0,"
              "U+2113,U+2C60-2C7F,U+A720-A7FF")
_LOCK = ("url(\"data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 12 14'>"
         "<path fill-rule='evenodd' d='M3 6V4a3 3 0 016 0v2h1a1 1 0 011 1v6a1 1 0 01-1 1H2a1 1 0 01-1-1V7a1 1 0 011-1zm1.5 "
         "0h3V4a1.5 1.5 0 00-3 0z'/></svg>\")")
_CHEVRON = ("url(\"data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='12' height='8' "
            "viewBox='0 0 12 8'><path d='M1 1l5 5 5-5' fill='none' stroke='%23{ink}' stroke-width='1.6'/></svg>\")")

# The setup page's look, and the joining page's: the config page's tokens (wifi.PAGE_TOKENS)
# and its shapes -- the slate ground, white controls with an 8px radius, the navy primary
# button, the cyan highlight, Archivo headings -- sized for a phone held in one hand.
# _BASE_CSS is what both pages share; SETUP_CSS adds the steps, JOINING_CSS the last page.
_BASE_CSS = PAGE_TOKENS + f"""
@font-face{{font-family:Archivo;font-style:normal;font-weight:700;font-display:swap;
src:url(/font/archivo-700.woff2) format("woff2");unicode-range:{_LATIN}}}
@font-face{{font-family:Archivo;font-style:normal;font-weight:700;font-display:swap;
src:url(/font/archivo-700-ext.woff2) format("woff2");unicode-range:{_LATIN_EXT}}}
:root{{color-scheme:light dark;--display:Archivo,var(--sans);--wash:rgba(8,145,178,.12);
--bg0:rgba(241,245,249,0);--on-accent:#FFFFFF;--ok-ink:#178347;
--chev:{_CHEVRON.format(ink="64748B")}}}
@media (prefers-color-scheme:dark){{:root{{--wash:rgba(34,211,238,.14);--bg0:rgba(2,6,23,0);
--on-accent:#020617;--ok-ink:#4ADE80;--chev:{_CHEVRON.format(ink="94A3B8")}}}}}
""" + """
*{box-sizing:border-box}
[hidden]{display:none!important}
html{-webkit-text-size-adjust:100%;scroll-padding-bottom:150px}
body{margin:0;background:var(--bg);color:var(--text);font:16px/1.55 var(--sans);-webkit-font-smoothing:antialiased}
main{max-width:30rem;margin:0 auto;padding:16px 16px 0}
.sr{position:absolute;width:1px;height:1px;margin:-1px;padding:0;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap;border:0}
.top{display:flex;align-items:center;justify-content:space-between;min-height:44px;margin:0 0 18px}
.logo img{display:block;height:44px;width:auto}
.lang{display:flex;align-items:center;margin:0}
.lang select{height:40px;max-width:11rem;margin:0;padding:0 34px 0 14px;border:1px solid var(--border-strong);
border-radius:20px;background:var(--surface) var(--chev) no-repeat right 14px center;color:inherit;
font:inherit;-webkit-appearance:none;appearance:none}
[dir=rtl] .lang select{padding:0 14px 0 34px;background-position:left 14px center}
.lang button{height:40px;margin:0 6px;padding:0 12px;border:1px solid var(--border-strong);border-radius:20px;
background:var(--surface);color:inherit;font:inherit}
h1,h2{font:700 26px/1.15 var(--display);letter-spacing:-.01em;margin:0 0 10px;word-wrap:break-word;overflow-wrap:anywhere}
h2:focus{outline:0}
p{margin:0 0 16px;color:var(--muted)}
a{color:var(--accent)}
.hint{font-size:14px;line-height:1.5;color:var(--faint)}
a:focus{outline:2px solid var(--accent);outline-offset:2px}
a:focus:not(:focus-visible){outline:0}
@media (prefers-reduced-motion:reduce){*{animation:none!important}}
"""

SETUP_CSS = _BASE_CSS + """
.prog{margin:0 0 22px}
.prog p{margin:0 0 8px;font-size:13px;line-height:1.3;font-weight:600;color:var(--faint)}
.bar{display:flex;margin:0 -2px}
.bar i{flex:1;height:4px;margin:0 2px;border-radius:2px;background:var(--border-strong)}
.bar i.on{background:var(--accent)}
.step{margin:0 0 36px}
.only-js{display:none}
.js .only-js{display:block}
.js .step{display:none;margin:0}
.js .step.cur{display:block;animation:rise .18s ease-out}
@keyframes rise{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:none}}
.err{margin:0 0 16px;padding:12px 14px;border-radius:var(--radius);background:var(--err-bg);color:var(--err-ink);
font-weight:600;word-wrap:break-word;overflow-wrap:anywhere}
.opt{display:flex;align-items:center;min-height:52px;margin:0 0 8px;padding:8px 14px;background:var(--surface);
border:1px solid var(--border-strong);border-radius:var(--radius);cursor:pointer}
.opt input,.show input{flex:none;width:20px;height:20px;margin:0;-webkit-margin-end:12px;margin-inline-end:12px;
accent-color:var(--accent)}
.opt span{flex:1;min-width:0;font-weight:500;word-wrap:break-word;overflow-wrap:anywhere}
.opt small{flex:none;display:flex;align-items:center;-webkit-margin-start:10px;margin-inline-start:10px;
color:var(--faint);font-size:13px}
.opt:has(input:checked){border-color:var(--accent);box-shadow:inset 0 0 0 1px var(--accent);
background:linear-gradient(var(--wash),var(--wash)),var(--surface)}
.opt:has(input:focus-visible){outline:2px solid var(--accent);outline-offset:2px}
.lock{display:inline-block;width:12px;height:14px;background:currentColor;
-webkit-mask:""" + _LOCK + """ center/contain no-repeat;mask:""" + _LOCK + """ center/contain no-repeat}
.sig{display:inline-block;width:18px;height:14px;-webkit-margin-start:8px;margin-inline-start:8px;
--b1:var(--muted);--b2:var(--border-strong);--b3:var(--border-strong);--b4:var(--border-strong);
background:linear-gradient(var(--b1),var(--b1)) 0 100%/3px 5px no-repeat,
linear-gradient(var(--b2),var(--b2)) 5px 100%/3px 8px no-repeat,
linear-gradient(var(--b3),var(--b3)) 10px 100%/3px 11px no-repeat,
linear-gradient(var(--b4),var(--b4)) 15px 100%/3px 14px no-repeat}
.s2{--b2:var(--muted)}.s3{--b2:var(--muted);--b3:var(--muted)}
.s4{--b2:var(--muted);--b3:var(--muted);--b4:var(--muted)}
.v{padding:0;cursor:default}
.v label{flex:1;min-width:0;display:flex;align-items:center;align-self:stretch;min-height:50px;padding:8px 14px;cursor:pointer}
.play{position:relative;flex:none;display:flex;align-items:center;justify-content:center;width:40px;height:40px;
margin:0 6px;padding:0;border:1px solid var(--border-strong);border-radius:50%;background:var(--bg);
color:var(--text);cursor:pointer}
.play:after{content:"";position:absolute;top:-6px;right:-6px;bottom:-6px;left:-6px}
.play i{width:0;height:0;margin:0 0 0 3px;border-style:solid;border-width:7px 0 7px 11px;
border-color:transparent transparent transparent currentColor}
.play.on{background:var(--accent);border-color:var(--accent);color:var(--on-accent)}
.play.on i{width:11px;height:11px;margin:0;border:0;border-radius:2px;background:currentColor}
input[type=text],input[type=password],input[type=email]{display:block;width:100%;height:52px;margin:0;padding:0 14px;
border:1px solid var(--border-strong);border-radius:var(--radius);background:var(--surface);color:inherit;
font:inherit;-webkit-appearance:none;appearance:none}
input[type=text]:focus,input[type=password]:focus,input[type=email]:focus,.lang select:focus{outline:0;
border-color:var(--accent);box-shadow:0 0 0 3px var(--wash)}
input[readonly]{background:transparent;color:var(--muted)}
input::placeholder{color:var(--faint);opacity:1}
button:focus,pre:focus,input[type=radio]:focus,input[type=checkbox]:focus{outline:2px solid var(--accent);outline-offset:2px}
button:focus:not(:focus-visible),pre:focus:not(:focus-visible){outline:0}
label.f,p.f{display:block;margin:20px 0 6px;font-weight:600;color:var(--text)}
#otherrow{margin:0 0 8px}
.show{display:flex;align-items:center;min-height:44px;margin:4px 0 0;color:var(--muted);cursor:pointer}
.pill{display:inline-block;vertical-align:middle;padding:2px 10px;border-radius:12px;background:var(--border);
color:var(--muted);font:600 13px/1.5 var(--sans);letter-spacing:0}
.eula pre{max-height:46vh;min-height:9rem;overflow:auto;-webkit-overflow-scrolling:touch;margin:12px 0 4px;padding:12px 14px;
white-space:pre-wrap;word-wrap:break-word;overflow-wrap:anywhere;font:14px/1.55 var(--sans);color:var(--text);
background:var(--surface);border:1px solid var(--border-strong);border-radius:var(--radius)}
.eula .show{align-items:flex-start;min-height:0;padding:10px 0;color:var(--text)}
.eula .show input{margin-top:2px}
.eula .hint,.login .hint{margin:8px 0 0}
.eula h3{margin:20px 0 0;font-size:16px}
.eula .biz{margin:4px 0 8px;padding:0 0 0 14px;border-left:3px solid var(--border-strong)}
.eula:not(:has(input[name=eula_use][value=business]:checked)) .biz{display:none}
.save{margin:16px 0 0;padding:12px 14px;border-radius:var(--radius);color:var(--text);font-size:15px;line-height:1.5;
background:linear-gradient(var(--wash),var(--wash)),var(--surface)}
.foot{margin:20px 0 0;padding:0 0 28px}
.foot p{margin:0 0 12px}
.js .foot{position:-webkit-sticky;position:sticky;bottom:0;z-index:2;margin:20px -16px 0;padding:12px 16px 16px;
padding-bottom:calc(16px + env(safe-area-inset-bottom));background:var(--bg)}
.js .foot:before{content:"";position:absolute;left:0;right:0;bottom:100%;height:20px;pointer-events:none;
background:linear-gradient(to top,var(--bg),var(--bg0))}
.nav{display:flex}
.nav button{min-height:52px;margin:0;padding:8px 18px;border-radius:var(--radius);font:inherit;line-height:1.2;
font-weight:700;cursor:pointer}
#next,#go{flex:1;min-width:0;border:1px solid transparent;background:var(--btn-bg);color:var(--btn-fg)}
#back{flex:none;-webkit-margin-end:10px;margin-inline-end:10px;border:1px solid var(--border-strong);
background:var(--surface);color:var(--text);font-weight:600}
button[disabled]{opacity:.55;cursor:default}
""" + PAGE_LANG_FONTS

JOINING_CSS = _BASE_CSS + """
.dots{display:flex;margin:10px 0 24px}
.dots i{width:10px;height:10px;margin:0 4px;border-radius:50%;background:var(--accent);animation:dot 1.2s ease-in-out infinite both}
.dots i:nth-child(2){animation-delay:.15s}.dots i:nth-child(3){animation-delay:.3s}
@keyframes dot{0%,80%,100%{opacity:.25;transform:scale(.8)}40%{opacity:1;transform:none}}
.done{padding-bottom:40px}
.done a{word-wrap:break-word;overflow-wrap:anywhere}
.ok{color:var(--ok-ink);font-weight:600}
""" + PAGE_LANG_FONTS

# The page's script (the section's comment says what it does and does not do). ES5, and
# nothing here names a field the page may not have: a step that is not on the page has
# no check. On any error it takes its class off <html>, and the page is the long form.
SETUP_SCRIPT = r"""
(function(){
var d=document,root=d.documentElement;
try{
var form=d.getElementById('setup'),steps=[].slice.call(form.querySelectorAll('.step')),
back=d.getElementById('back'),next=d.getElementById('next'),go=d.getElementById('go'),
why=d.getElementById('why'),prog=d.getElementById('prog'),count=d.getElementById('count'),
bar=d.getElementById('bar'),lang=d.querySelector('.lang'),line=d.getElementById('voice-lang'),
clip=d.getElementById('clip'),
cur=0,init,playing=null,plays,nets,fields,i,k,bad=0;
function name(i){return steps[i].getAttribute('data-step')}
function said(i,k){return steps[i].getAttribute('data-'+k)}
function trim(s){return s.replace(/^\s+|\s+$/g,'')}
function len(s){return s.replace(/[\uD800-\uDBFF][\uDC00-\uDFFF]/g,'_').length}
function picked(n){var r=form.querySelectorAll('input[name="'+n+'"]'),k;
for(k=0;k<r.length;k++)if(r[k].checked)return r[k];return null}
var checks={
wifi:function(){var r=picked('ssid'),o=form.other;
if((r&&r.value)||trim(o.value))return null;
return [o.offsetParent?o:r,'pick']},
password:function(i){var p=form.password,n=len(p.value);
if(p.disabled||!n)return null;
return n<+said(i,'min')||n>+said(i,'max')?[p,'length']:null},
license:function(i){var e=form.eula_email,t=form.eula_accept;
if(!e||(said(i,'need')===null&&!trim(e.value)))return null;
if(!trim(e.value)||(e.checkValidity&&!e.checkValidity()))return [e,'email'];
if(!picked('eula_use'))return [form.querySelector('input[name="eula_use"]'),'use'];
var u=form.querySelector('input[name="eula_use"]:checked'),o=form.eula_organization;
if(o&&u&&u.value==='business'){var f=[o,form.eula_signer_name,form.eula_signer_role];
for(var k=0;k<f.length;k++)if(!trim(f[k].value))return [f[k],'business'];
if(!form.eula_authorized.checked)return [form.eula_authorized,'authorized']}
return t.checked?null:[t,'tick']},
login:function(i){var p=form.login_password,a=form.login_again;
if(!p||(said(i,'need')===null&&!p.value&&!a.value))return null;
if(len(p.value)<+said(i,'min'))return [p,'short'];
return p.value===a.value?null:[a,'mismatch']}
};
function halt(){if(clip)clip.pause();
if(playing){playing.className='play';playing.setAttribute('aria-pressed','false');playing=null}}
function other(){var r=picked('ssid');d.getElementById('otherrow').hidden=!!(r&&r.value)}
function network(){var r=picked('ssid'),open=!!(r&&r.value&&r.hasAttribute('data-open'));
d.getElementById('net').textContent=r&&r.value?r.value:trim(form.other.value);
d.getElementById('isopen').hidden=!open;d.getElementById('pwrow').hidden=open;form.password.disabled=open}
function show(i,quiet,first){var k,h;
halt();steps[cur].className='step';cur=i;steps[i].className='step cur';
why.hidden=true;back.hidden=!i;next.hidden=i==steps.length-1;go.hidden=!next.hidden;
if(lang)lang.style.visibility=i?'hidden':'';if(line&&line.className)line.hidden=!!i;
count.textContent=prog.getAttribute('data-label').replace('{n}',i+1).replace('{total}',steps.length);
for(k=0;k<bar.children.length;k++)bar.children[k].className=k<=i?'on':'';
if(name(i)=='password')network();
if(first)return;
if(!quiet)try{location.hash=name(i)}catch(e){}
window.scrollTo(0,0);
h=steps[i].querySelector('h2');if(h){h.tabIndex=-1;h.focus()}}
function fail(b){why.textContent=said(cur,b[1]);why.hidden=false;if(b[0])try{b[0].focus()}catch(e){}}
function sound(){var c=checks[name(cur)],b=c?c(cur):null;if(b)fail(b);return !b}
function forward(quiet){if(!sound())return false;show(cur+1,quiet);return true}
for(i=0;i<steps.length;i++){bar.appendChild(d.createElement('i'));if(/\bcur\b/.test(steps[i].className))cur=i;
fields=steps[i].querySelectorAll('input[type=text],input[type=password],input[type=email]');
for(k=0;k<fields.length;k++)fields[k].setAttribute('enterkeyhint',i<steps.length-1?'next':'go')}
init=cur;prog.hidden=steps.length<2;
next.onclick=function(){forward()};
back.onclick=function(){show(cur-1)};
go.onclick=function(e){
if(cur<steps.length-1){e.preventDefault();forward();return}
if(!sound())e.preventDefault()};
form.addEventListener('keydown',function(e){var t=e.target;
if((e.key=='Enter'||e.keyCode==13)&&t.tagName=='INPUT'&&!/^(checkbox|radio)$/.test(t.type)&&cur<steps.length-1){
e.preventDefault();forward()}});
form.addEventListener('input',function(){why.hidden=true});
form.addEventListener('change',function(){why.hidden=true});
form.addEventListener('submit',function(){back.disabled=true});
form.addEventListener('invalid',function(e){var k;if(bad)return;bad=1;setTimeout(function(){bad=0},0);
for(k=0;k<steps.length;k++)if(steps[k].contains(e.target)&&k!=cur)show(k)},true);
nets=form.querySelectorAll('input[name="ssid"]');
for(i=0;i<nets.length;i++)nets[i].onchange=other;
other();
function listen(r){var b=d.createElement('button'),p;
b.type='button';b.className='play';b.appendChild(d.createElement('i'));
b.setAttribute('aria-pressed','false');
b.setAttribute('aria-label',d.getElementById('voices').getAttribute('data-listen')+': '+r.parentNode.textContent);
b.onclick=function(){var was=playing===b;
halt();if(was)return;
r.checked=true;playing=b;b.className='play on';b.setAttribute('aria-pressed','true');
clip.src='/voice/'+encodeURIComponent(r.value)+'.mp3';p=clip.play();
if(p&&p['catch'])p['catch'](function(){if(playing===b)halt()})};
r.parentNode.parentNode.appendChild(b)}
plays=form.querySelectorAll('input[data-clip]');
for(i=0;i<plays.length;i++)listen(plays[i]);
if(clip)clip.onended=clip.onerror=function(){halt()};
window.onhashchange=function(){var id=location.hash.slice(1),j=id?-1:init,k;
for(k=0;k<steps.length;k++)if(name(k)==id)j=k;
if(j<0||j==cur)return;
if(j<cur){show(j,1);return}
while(cur<j&&forward(1)){}
if(cur!=j)try{location.replace('#'+name(cur))}catch(e){}};
if(location.hash)try{history.replaceState(null,'',location.pathname+location.search)}catch(e){}
show(cur,1,1);
}catch(e){root.className=''}
})();
"""

# The inline handler stays as it was (a second tap posts nothing, the "saving" line shows,
# the phone's zone goes with the form: #558); the steps' script runs before it and never
# in its place.
PAGE = """<!doctype html><html lang="{lang}" dir="{dir}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#F1F5F9" media="(prefers-color-scheme: light)">
<meta name="theme-color" content="#020617" media="(prefers-color-scheme: dark)">
<title>{title}</title><style>{css}</style>
<script>document.documentElement.className='js'</script></head><body><main>
<div class="top"><div class="logo">{logo}</div>{picker}</div>
<h1 class="sr">{title}</h1>
{notices}<div class="prog only-js" id="prog" data-label="{step_label}" hidden><p id="count"></p><div class="bar" id="bar" aria-hidden="true"></div></div>
<form id="setup" method="post" action="/connect?lang={lang_q}" onsubmit="this.querySelector('button[type=submit]').disabled=true;var p=document.getElementById('saving');if(p)p.hidden=false;try{{this.tz.value=Intl.DateTimeFormat().resolvedOptions().timeZone||''}}catch(e){{}}">
<input type="hidden" name="tz" value="">
{steps}
<div class="foot"><p class="err" id="why" role="alert" hidden></p>{saving}
<div class="nav"><button type="button" id="back" hidden>{back}</button><button type="button" id="next" hidden>{next}</button><button type="submit" id="go">{connect}</button></div></div>
</form></main><script>{script}</script></body></html>"""

JOINING = """<!doctype html><html lang="{lang}" dir="{dir}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#F1F5F9" media="(prefers-color-scheme: light)">
<meta name="theme-color" content="#020617" media="(prefers-color-scheme: dark)">
<title>{title}</title>
<style>{css}</style></head><body><main class="done">
<div class="top"><div class="logo">{logo}</div></div>
<div class="dots" aria-hidden="true"><i></i><i></i><i></i></div>
<h1>{heading}</h1>
<p>{body}</p>{login}</main></body></html>"""


def _lang_attr(t: i18n.T) -> str:
    return t.lang.replace("_", "-")


def render_picker(t: i18n.T) -> str:
    """The language picker: the phone's language is the default, this the override.
    A GET form, so it works without script; the script only saves the button press."""
    options = "".join(
        f'<option value="{code}"{" selected" if code == t.lang else ""}>{html.escape(name)}</option>'
        for code, name in i18n.ENDONYMS.items() if i18n.chosen(code))
    label = html.escape(t._("Language"), quote=True)
    return (f'<form class="lang" method="get" action="/">'
            f'<select name="lang" aria-label="{label}" onchange="this.form.submit()">{options}</select>'
            f'<noscript><button type="submit">→</button></noscript></form>')


# What the account step says (render_account).
ACCOUNT_HELP = N_("Leave this empty to keep the account Teaport has now. To use your own "
                  "OpenRouter account, paste its key here. Teaport checks the key once it's "
                  "online, and says out loud whether it worked.")


# Signing in with OpenRouter instead (#282) cannot happen here: the phone on the setup
# network has no internet to reach OpenRouter, and the box none to finish the sign-in.
# Settings can, once both are back on the home network: with no key typed here, the box
# offers it by itself once it is online (wifi_voice, openrouter_connect.offer_after_setup),
# where "open my settings" is heard -- which this page cannot know, so the line names the
# phrase as the other way. The quoted words are the phrase (tests/test_i18n.py).
SIGN_IN_LATER = N_("To connect your OpenRouter account by signing in instead, leave this "
                   "empty and finish setting up Wi-Fi. Then Teaport shows you how, or you "
                   "can say \"open my settings\".")


def sign_in_later() -> bool:
    """Whether the account step says the sign-in comes after setup: the rule the offer
    itself follows (ai_account.sign_in_after_setup), with what this unit can read -- its
    environment (brain.env loaded by the unit), and the Settings site's two settings
    (settings_access.available's, read here without its import, which this unit cannot
    afford)."""
    # TEAPORT_FRONTDOOR_HOST (a string row) and LLM_BASE_URL (a url row): the value, or unset.
    site = (bool((cast("str | None", setting("TEAPORT_FRONTDOOR_HOST")) or "").strip())
            and bool(setting("TEAPORT_SETTINGS_PORT")))
    return ai_account.sign_in_after_setup(cast("str | None", setting("LLM_BASE_URL")), None, site)


def settings_link() -> str | None:
    """Where the owner opens the box's settings from their phone once it is on their
    Wi-Fi: https://<front door>:<TEAPORT_SETTINGS_PORT>/settings, the page that takes a
    code and, where the screen can show one, puts it there (settings_access.origin, read
    here without its import, which this unit cannot afford). None without a Settings site."""
    host = (cast("str | None", setting("TEAPORT_FRONTDOOR_HOST")) or "").strip()
    port = setting("TEAPORT_SETTINGS_PORT")
    if not host or not port:
        return None
    return f"https://{host}{'' if port == 443 else f':{port}'}/settings"


def render_account(t: i18n.T) -> str:
    """The AI account step: the owner's own key, optional. OpenRouter's sign-in is for
    later, in Settings (SIGN_IN_LATER). Not on the page of a box on its starter credit
    (Setup.starter): that owner has nothing to connect yet."""
    later = f'<p>{html.escape(t._(SIGN_IN_LATER))}</p>' if sign_in_later() else ""
    return (f'<div class="acct"><h2>{html.escape(t._("AI account (optional)"))}</h2>'
            f'<p>{html.escape(t._(ACCOUNT_HELP))}</p>{later}'
            f'<label class="f" for="ai_key">{html.escape(t._("OpenRouter key"))}</label>'
            '<input type="password" id="ai_key" name="ai_key" autocomplete="off" '
            f'autocapitalize="none" spellcheck="false" maxlength="{ai_account.KEY_MAX_CHARS}">'
            '</div>')


def render_login(t: i18n.T, required: bool = True) -> str:
    """The "Create your login" step (#421): the password for the box's admin account,
    typed twice. Required (the module comment says why) unless a create failed for the
    system's reason in this run (`required` False: it can be left empty).
    The username, read-only, is there for a password manager (it saves the password as
    the `teaport` login, not as the Wi-Fi's). A phone's setup window may suggest a
    password and save it nowhere (#508), so the step can show what was typed and asks the
    owner to save it. The field carries no name: the username is not part of the form."""
    def say(key):
        return html.escape(owner_login.say(t, owner_login.TEXT[key]))
    field = ('<input type="password" id="{id}" name="{id}" autocomplete="new-password" '
             'autocapitalize="none" spellcheck="false"'
             + (f' required minlength="{owner_login.MIN_PASSWORD}">' if required else '>'))
    show = ("login_password.type=login_again.type=this.checked?'text':'password'")
    return (f'<div class="login"><h2>{say("title")}</h2><p>{say("intro")}</p>'
            f'<label class="f" for="login_username">{say("username")}</label>'
            f'<input type="text" id="login_username" value="{html.escape(owner_login.USERNAME, quote=True)}" '
            'autocomplete="username" readonly>'
            f'<label class="f" for="login_password">{say("password")}</label>'
            + field.format(id="login_password")
            + f'<label class="f" for="login_again">{say("again")}</label>'
            + field.format(id="login_again")
            + f'<label class="show"><input type="checkbox" onclick="{show}"> '
            f'{html.escape(t._("Show password"))}</label>'
            + f'<p class="hint">{say("rule")}</p><p class="save">{say("save")}</p></div>')


def render_eula(t: i18n.T, doc: dict | None, accepted: dict | None = None) -> str:
    """The "Read the license" step (#465): the license's whole text (`doc`, {version,
    sha256, text, terms}: as published, in English), the owner's email and the box to tick,
    all required, and the text's SHA-256, so the acceptance is of what was shown. With the
    Teaport Commercial License Terms (doc["terms"]: the manifest names them), both texts, the
    21-day refund line, one box to tick for both, and, for a business (shown once it is
    picked: the script's check and the helper require them then), the company, the person's
    name and role and their tick that they may accept for it. With no `doc` (no copy on the
    box, no internet), the line that setup finishes once it is accepted in Settings. With
    `accepted` ({email: masked}: an acceptance on the box that may still be replaced), whose
    it is and "Not you?": the same fields, none required, to accept again in its place."""
    def say(key, **fill):
        return html.escape(owner_license.say(t, owner_license.TEXT[key], **fill))
    if doc is None:
        return f'<div class="eula"><h2>{say("title")}</h2><p class="hint">{say("later")}</p></div>'
    terms = doc.get("terms")
    need = "" if accepted else " required"
    head = (f'<p>{say("accepted_as", email=accepted["email"])}</p><p class="hint">{say("not_you")}</p>'
            if accepted else f'<p>{say("intro_terms" if terms else "intro")}</p>')

    def text_of(body):
        return f'<pre lang="en" dir="ltr" tabindex="0">{html.escape(body)}</pre>'
    if terms:
        texts = (f'<h3>{say("doc_license")}</h3>{text_of(doc["text"])}'
                 f'<h3>{say("doc_terms")}</h3>{text_of(terms["text"])}'
                 f'<p class="hint">{say("refund")}</p>')
    else:
        texts = text_of(doc["text"])

    def field(name, key, limit, complete):
        return (f'<label class="f" for="eula_{name}">{say(key)}</label>'
                f'<input type="text" id="eula_{name}" name="eula_{name}" maxlength="{limit}" '
                f'autocomplete="{complete}">')
    business = ""
    if terms:
        limits = license_accept.BUSINESS_FIELDS
        business = ('<div class="biz">'
                    f'<p class="hint">{say("business_intro")}</p>'
                    + field("organization", "organization", limits["organization"], "organization")
                    + field("signer_name", "signer_name", limits["signer_name"], "name")
                    + field("signer_role", "signer_role", limits["signer_role"], "organization-title")
                    + f'<label class="show"><input type="checkbox" name="eula_authorized" value="yes"> '
                    f'<span>{say("authorized")}</span></label></div>')
    terms_sha = (f'<input type="hidden" name="terms_sha256" value="{html.escape(terms["sha256"], quote=True)}">'
                 if terms else "")
    return (f'<div class="eula"><h2>{say("title_terms" if terms else "title")}</h2>{head}{texts}'
            f'<label class="f" for="eula_email">{say("email")}</label>'
            '<input type="email" id="eula_email" name="eula_email" autocomplete="email" '
            f'autocapitalize="none" spellcheck="false"{need} maxlength="254">'
            f'<p class="hint">{say("email_note")}</p>'
            f'<p class="f">{say("use")}</p>'
            f'<label class="show"><input type="radio" name="eula_use" value="personal"{need}> '
            f'<span>{say("use_personal")}</span></label>'
            f'<label class="show"><input type="radio" name="eula_use" value="business"> '
            f'<span>{say("use_business")}</span></label>'
            f'{business}'
            f'<label class="show"><input type="checkbox" name="eula_accept" value="yes"{need}> '
            f'<span>{say("tick_terms" if terms else "tick")}</span></label>'
            f'<input type="hidden" name="eula_sha256" value="{html.escape(doc["sha256"], quote=True)}">'
            f'{terms_sha}</div>')


class EulaForm(NamedTuple):
    """The license step's fields as posted (parse_eula)."""
    email: str
    ticked: bool
    sha256: str
    use: str                  # personal or business ("" for none)
    terms_sha256: str         # the Commercial License Terms shown ("" for none)
    business: dict            # {organization, signer_name, signer_role}, as typed
    authorized: bool          # a business owner's tick that they may accept for the company


def parse_eula(body: bytes) -> EulaForm:
    """The license step's fields from the posted form."""
    form = urllib.parse.parse_qs(body.decode("utf-8", "replace"), keep_blank_values=True)

    def one(name):
        return (form.get(name) or [""])[0]
    return EulaForm(one("eula_email"), one("eula_accept") == "yes", one("eula_sha256"), one("eula_use"),
                    one("terms_sha256"), {k: one(f"eula_{k}") for k in license_accept.BUSINESS_FIELDS},
                    one("eula_authorized") == "yes")


# The license step's place on the page (render_page's `eula`): not offered.
NO_EULA = object()

# What the page says once Connect is tapped, while the login is made and the license
# acceptance recorded (both before the join, as the form arrives): without it the page
# looked frozen for as long as they took (#558). Then the "joining" page says the rest.
SAVING = {(True, True): N_("Saving your login and license…"),
          (True, False): N_("Saving your login…"),
          (False, True): N_("Saving your license…")}


def render_saving(t: i18n.T, login: bool, eula: bool) -> str:
    """The line shown after Connect (SAVING), hidden until then; "" with neither step."""
    msgid = SAVING.get((login, eula))
    return (f'<p class="hint" id="saving" role="status" hidden>{html.escape(t._(msgid))}</p>'
            if msgid else "")


def _said(need: bool = False, **words) -> str:
    """A step's data- attributes for the page's script: `need` (the step's fields are
    required), and what it checks by and says (numbers, and lines in the page's language)."""
    return (' data-need="1"' if need else "") + "".join(
        f' data-{k}="{html.escape(str(v), quote=True)}"' for k, v in words.items())


def _bars(signal) -> int:
    """A network's signal as one to four bars."""
    try:
        return max(1, min(4, int(signal) // 25 + 1))
    except (TypeError, ValueError):
        return 1


def render_networks(networks: list[dict], t: i18n.T, picked: tuple[str, str] = ("", "")) -> str:
    """The network step's list: the networks in range, then "Other" and the field for a
    hidden network's name (shown with it, by the script). Preselected: the one `picked`
    (parse_pick: a refused post's choice, which the page reopens past), else the first."""
    chosen, typed = picked
    if chosen and any(n["ssid"] == chosen for n in networks):
        at = next(i for i, n in enumerate(networks) if n["ssid"] == chosen)
    elif (typed and not chosen) or not networks:
        at, chosen = -1, ""
    else:
        at, typed = 0, ""
    rows = []
    for i, n in enumerate(networks):
        lock = (html.escape(t._("open")) if n["open"]
                else '<i class="lock" aria-hidden="true"></i><span class="sr">🔒</span>')
        rows.append(
            f'<label class="opt"><input type="radio" name="ssid" value="{html.escape(n["ssid"], quote=True)}"'
            f'{" data-open" if n["open"] else ""}{" checked" if i == at else ""}>'
            f'<span><bdi>{html.escape(n["ssid"])}</bdi></span>'
            f'<small dir="ltr">{lock}<i class="sig s{_bars(n["signal"])}" aria-hidden="true"></i>'
            f'<span class="sr">{html.escape(str(n["signal"]))}%</span></small></label>')
    name = html.escape(t._("Network name"), quote=True)
    return (("\n".join(rows) or f"<p>{html.escape(t._('No networks found — use Other.'))}</p>")
            + f'\n<label class="opt"><input type="radio" name="ssid" value=""{" checked" if at < 0 else ""}>'
            f'<span>{html.escape(t._("Other (hidden) network"))}</span></label>'
            f'<div id="otherrow"><input type="text" name="other" placeholder="{name}" aria-label="{name}" '
            f'value="{html.escape(typed if at < 0 else "", quote=True)}" autocomplete="off" autocapitalize="none" spellcheck="false"></div>')


def render_page(networks: list[dict], error: str = "", t: i18n.T | None = None,
                account: bool = False, login: bool = False, login_required: bool = True,
                eula=NO_EULA, eula_accepted: dict | None = None, eula_lost: str | None = None,
                voice: str = "", voices_step: str = "", error_step: str = STEP_WIFI,
                picked: tuple[str, str] = ("", "")) -> str:
    """The page, in t's language: its steps, each a section of the one form (the section's
    comment). `error` is already in that language, and is shown on the step it concerns,
    `error_step` (one of the STEP_ names; a step not on the page: the first), where the
    page then opens. `account`: the AI account step is offered (the box's endpoint is
    OpenRouter's, and the box is not on its starter credit: Setup.page). `login`: the
    "Create your login" step is (a login is pending here: Setup.login_offered). `eula`: the
    "Read the license" step's text (render_eula), None for its line that it comes later,
    NO_EULA for no step; `eula_accepted`: the acceptance it may replace (render_eula);
    `eula_lost`: the box's license link was lost (license_link.LOST): the owner_license.TEXT
    key saying why ("link_lost" or "link_failed"), with whom to ask. `voice`: the line
    saying what the box will speak (box_voice.line), in t's language, shown under the
    picker unless the voice step carries it (render_voices' `line`); `voices_step`: the
    voice list (render_voices), "" for none. `picked`: the network a refused post chose
    (render_networks)."""
    t = t or i18n.get(i18n.SOURCE_LANG)

    def lic(key):
        return owner_license.say(t, owner_license.WHY[key])

    def log(key):
        return owner_login.say(t, owner_login.WHY[key])
    lost = (f'<p class="err">{html.escape(owner_license.say(t, owner_license.TEXT[eula_lost]))}</p>'
            if eula_lost else "")
    steps: list[tuple[str, str, str]] = []   # (name, what it shows, its data- attributes)
    if voices_step:
        steps.append((STEP_VOICE, voices_step, ""))
    if eula is not NO_EULA:
        # Not NO_EULA (checked above): the step's license text, or None for its "later" line.
        doc = cast("dict | None", eula)
        steps.append((STEP_LICENSE, render_eula(t, doc, eula_accepted) + lost,
                      "" if doc is None else _said(
                          not eula_accepted, email=lic(license_accept.EMAIL_BAD),
                          use=lic(license_accept.USE), tick=lic(owner_license.UNTICKED),
                          business=lic(license_accept.BUSINESS),
                          authorized=lic(owner_license.UNAUTHORIZED))))
        lost = ""
    if login:
        steps.append((STEP_LOGIN, render_login(t, login_required), _said(
            login_required, min=owner_login.MIN_PASSWORD, short=log(login_apply.SHORT),
            mismatch=log(owner_login.MISMATCH))))
    if account:
        steps.append((STEP_ACCOUNT, render_account(t), ""))
    intro = t._("Pick your network and type its password. Teaport will leave this setup "
                "network and join yours, and say out loud whether that worked.")
    steps.append((STEP_WIFI, (
        f'<div class="wifi"><h2>{html.escape(t._("Connect to Wi-Fi"))}</h2>'
        f'<p>{html.escape(intro)}</p>\n' + render_networks(networks, t, picked) + '</div>'),
        _said(pick=t._(PICK_NETWORK))))
    # The network's name over its password is the script's (it knows which is picked);
    # without script this section just follows the list.
    steps.append((STEP_PASSWORD, (
        '<div class="pw"><h2 class="only-js"><bdi id="net"></bdi> '
        f'<span class="pill" id="isopen" hidden>{html.escape(t._("open"))}</span></h2>'
        f'<div id="pwrow"><label class="f" for="pw">{html.escape(t._("Password"))}</label>\n'
        '<input type="password" id="pw" name="password" autocomplete="off" autocapitalize="none" spellcheck="false">\n'
        '<label class="show"><input type="checkbox" onclick="pw.type=this.checked?\'text\':\'password\'"> '
        f'{html.escape(t._("Show password"))}</label></div></div>'),
        _said(min=WIFI_PASSWORD_MIN, max=WIFI_PASSWORD_MAX, length=t._(PASSWORD_LENGTH))))
    names = [name for name, _, _ in steps]
    opens = error_step if error and error_step in names else names[0]
    said = _isolate(error, [n["ssid"] for n in networks]) if error else ""
    notices = lost
    if voice and 'id="voice-lang"' not in voices_step:
        notices += f'<p class="hint" id="voice-lang">{html.escape(voice)}</p>'   # the first step's
    if said:   # without script the step may be far down the page: said on top as well
        notices += f'<noscript><p class="err">{said}</p></noscript>'
    return PAGE.format(
        lang=_lang_attr(t), dir=t.dir, css=SETUP_CSS, script=SETUP_SCRIPT, logo=logo_html(),
        picker=render_picker(t), lang_q=t.lang, notices=notices,
        title=html.escape(t._("Connect Teaport to Wi-Fi")),
        step_label=html.escape(t._("Step {n} of {total}"), quote=True),
        steps="\n".join(
            f'<section class="step{" cur" if name == opens else ""}" id="step-{name}" '
            f'data-step="{name}"{attrs}>'
            + (f'<p class="err" role="alert">{said}</p>' if said and name == opens else "")
            + f'{body}</section>' for name, body, attrs in steps),
        back=html.escape(t._("Back")), next=html.escape(t._("Continue")),
        connect=html.escape(t._("Connect")),
        saving=render_saving(t, login, eula is not NO_EULA and eula is not None))


def render_voices(t: i18n.T, choices: list[str], clips: str = voices.CLIPS_DIR,
                  selected: str | None = None, line: str = "") -> str:
    """The voice step (#558): the page language's voices, named in it (voices.label), the
    first (or `selected`) preselected; a voice whose clip ships (voices.preview, marked
    data-clip) gets a button that plays it on the phone, made by the page's script (it
    plays one at a time, a second tap stops it), which also picks that voice. Without script the list still
    works; there is just no preview. `line`: what the box will speak (box_voice.line),
    under the heading. "" without voices (a language not offered, a voice already set)."""
    if not choices:
        return ""
    selected = selected if selected in choices else choices[0]
    rows = "".join(
        f'<div class="opt v"><label><input type="radio" name="voice" value="{html.escape(v, quote=True)}"'
        f'{" data-clip" if voices.preview(v, clips) else ""}{" checked" if v == selected else ""}>'
        f'<span>{html.escape(voices.label(t, v))}</span></label></div>' for v in choices)
    return (f'<div class="voice"><h2>{html.escape(t._("Choose how Teaport sounds"))}</h2>'
            + (f'<p id="voice-lang">{html.escape(line)}</p>' if line else "")
            + f'<div id="voices" role="radiogroup" aria-label="{html.escape(t._("Voice"), quote=True)}" '
            f'data-listen="{html.escape(t._("Listen"), quote=True)}">{rows}</div>'
            '<audio id="clip" preload="none"></audio></div>')


def parse_voice(body: bytes) -> str:
    """The voice picked on the page ("" for none)."""
    form = urllib.parse.parse_qs(body.decode("utf-8", "replace"), keep_blank_values=True)
    return (form.get("voice") or [""])[0].strip()


def _isolate(text: str, names: list[str]) -> str:
    """Escape `text`, wrapping each network name in it in <bdi>: a Latin name inside
    Arabic (right-to-left) text keeps its own direction instead of being reordered.
    One pass over the plain text, longest name first, whole occurrences only (a network
    called "a" is not every "a" in the sentence), escaping as it goes — so a name never
    lands inside an entity or a tag this put in."""
    names = sorted({n for n in names if n}, key=len, reverse=True)
    if not names:
        return html.escape(text)
    # "Whole" by ASCII letters and digits only: a name runs straight into Japanese or
    # Chinese text, which has no spaces, and must still be found there.
    edge = re.compile(r"[A-Za-z0-9]")
    pattern = re.compile("|".join(
        ("(?<![A-Za-z0-9])" if edge.match(n[0]) else "") + re.escape(n)
        + ("(?![A-Za-z0-9])" if edge.match(n[-1]) else "") for n in names))
    out, pos = [], 0
    for m in pattern.finditer(text):
        out += [html.escape(text[pos:m.start()]), f"<bdi>{html.escape(m.group())}</bdi>"]
        pos = m.end()
    return "".join(out) + html.escape(text[pos:])


# The joining page's last line, where the box has a Settings site (#558): the way back
# into Settings that needs no voice.
SETTINGS_LATER = N_("To open Teaport's settings later, go to {link} on your phone once it's "
                    "back on your Wi-Fi.")


def render_joining(ssid: str, t: i18n.T, login: bool = False,
                   settings: str | None = None) -> str:
    """`login`: the owner's login was just created with this form; the page says so.
    `settings`: the Settings page's address (settings_link), said last, as a link.
    No wake phrase here (the owner, 2026-12-21): the room is awake when setup ends. The
    box says the phrase itself as it connects, where it is new to the owner: a first
    setup, or a voice this setup set (wifi_voice.py)."""
    strong = f"<strong><bdi>{html.escape(ssid)}</bdi></strong>"
    ready = (f'<p class="ok">{html.escape(owner_login.say(t, owner_login.TEXT["created"]))}</p>'
             if login else "")
    if settings:
        a = (f'<a href="{html.escape(settings, quote=True)}" dir="ltr">'
             f'{html.escape(settings)}</a>')
        ready += f'<p>{html.escape(t._(SETTINGS_LATER)).format(link=a)}</p>'
    return JOINING.format(
        lang=_lang_attr(t), dir=t.dir, css=JOINING_CSS, logo=logo_html(), login=ready,
        title=html.escape(t._("Teaport is joining")),
        heading=html.escape(t._("Joining {network}…")).format(network=f"<bdi>{html.escape(ssid)}</bdi>"),
        body=html.escape(t._("Teaport is leaving this setup network now. Switch your phone "
                             "back to {network}. Teaport will say out loud whether it "
                             "connected; if it could not, the setup network comes back and "
                             "you can try again.")).format(network=strong))


def parse_tz(body: bytes) -> str:
    """The phone's time zone from the posted form (its script fills it in), "" for none or
    one that is not a zone's name."""
    form = urllib.parse.parse_qs(body.decode("utf-8", "replace"), keep_blank_values=True)
    tz = (form.get("tz") or [""])[0].strip()
    return tz if box_timezone.ZONE_NAME.fullmatch(tz) else ""


def parse_key(body: bytes) -> str:
    """The AI account key from the posted form, stripped; "" for none."""
    form = urllib.parse.parse_qs(body.decode("utf-8", "replace"), keep_blank_values=True)
    return (form.get("ai_key") or [""])[0].strip()


def parse_login(body: bytes) -> tuple[owner_login.Secret, owner_login.Secret]:
    """The login step's two passwords from the posted form, as typed ("" for none), as
    Secrets from here on (their repr hides them)."""
    form = urllib.parse.parse_qs(body.decode("utf-8", "replace"), keep_blank_values=True)
    return (owner_login.Secret((form.get("login_password") or [""])[0]),
            owner_login.Secret((form.get("login_again") or [""])[0]))


# The form's own refusals (parse_form), and the Wi-Fi password's length they go by: the
# page's script checks the same, by these, before the form is sent (render_page).
PICK_NETWORK = N_("Pick a network, or type its name under Other.")
PASSWORD_LENGTH = N_("Wi-Fi passwords are 8 to 63 characters.")
WIFI_PASSWORD_MIN, WIFI_PASSWORD_MAX = 8, 63


def parse_pick(body: bytes) -> tuple[str, str]:
    """The network the posted form chose, as its two fields say it: (the list's radio, ""
    for Other; the hidden name typed, stripped) -- for a refused post's page to keep
    (render_networks), since the network step is no longer in sight from the later ones."""
    form = urllib.parse.parse_qs(body.decode("utf-8", "replace"), keep_blank_values=True)
    return (form.get("ssid") or [""])[0], (form.get("other") or [""])[0].strip()


def parse_form(body: bytes) -> tuple[str, str, bool, str]:
    """(ssid, password, hidden, error) from the posted form."""
    form = urllib.parse.parse_qs(body.decode("utf-8", "replace"), keep_blank_values=True)
    ssid = (form.get("ssid") or [""])[0]
    other = (form.get("other") or [""])[0].strip()
    password = (form.get("password") or [""])[0]
    hidden = not ssid and bool(other)
    ssid = ssid or other
    if not ssid:
        return "", "", False, PICK_NETWORK
    if len(ssid.encode()) > 32:
        return "", "", False, N_("That network name is too long.")
    if password and not WIFI_PASSWORD_MIN <= len(password) <= WIFI_PASSWORD_MAX:
        return "", "", False, PASSWORD_LENGTH
    return ssid, password, hidden, ""


# The screen's line for the password: "Password  <it>" while that stays inside the panel's
# width (about 21 characters of the avatar's 10 px font: "Network  teaport-ab12" is 111
# of its 124 px; display.columns counts other scripts in the same units), else
# "Pass  <it>" -- the default's 14 characters with "Password" would scroll sideways,
# which a password must not.
SCREEN_LINE_CHARS = 21
# How many columns (display.columns) each of the screen's own words may take, in every
# language (#207): what keeps its line inside SCREEN_LINE_CHARS. Each catalog's
# translator comment gives the same number, and tests/test_i18n.py holds every
# translation to it. A word on a line of its own, a title too, gets three columns less
# than the line: the fallback fonts' letters (DejaVu Sans: Cyrillic, accented Latin) are
# wider than the avatar's own. A word before a value gets what the value leaves.
_ALONE = SCREEN_LINE_CHARS - 3
SCREEN_WORD_COLUMNS = {
    "Setup mode": _ALONE,
    "Wi-Fi": _ALONE,                                               # the "connected" title
    "Network": SCREEN_LINE_CHARS - 2 - len(SSID_PREFIX + "ab12"),  # 7: the setup name
    "Password": SCREEN_LINE_CHARS - 2 - 8,                         # 11: the shortest password
    "Pass": SCREEN_LINE_CHARS - 2 - (GROUPS * GROUP_LEN + GROUPS - 1),  # 5: the default
    # In the name's place after "Network": no longer than the English, whose line fits
    # (narrow parentheses and spaces: the columns overcount it).
    "(scan the code)": 15,
    "Joining": _ALONE,
    "Connected to": _ALONE,
    "Could not join": _ALONE,
    # Before the setup network is up (wifi_setup._run, first_boot._GettingReady), and the
    # three lines after a setup with no voice timed out (first_boot._again, #558).
    "Getting ready": _ALONE,
    "Timed out": _ALONE,
    "Unplug Teaport,": _ALONE,
    "plug it back in": _ALONE,
    # Before the room's wake phrase on the "connected" screen (#558): what the longest
    # default phrase the owner is told (wake_words.told: a language's first;
    # voices.SETUP_LANGUAGES', held ones too: the budget does not move when one is
    # offered) leaves. A longer phrase (the owner's) is not shown.
    "Say": SCREEN_LINE_CHARS - 2 - max(display.columns(wake_words.told(w) or "")
                                       for w, _ in voices.SETUP_LANGUAGES.values()),
}


def say_line(wake: str | None, text: display.ScreenText | None = None) -> str | None:
    """The "connected" screen's line with the room's wake phrase, "Say  <it>": only a
    phrase the screen draws as it is (folded, it would be the wrong words) on a line that
    fits the panel (a long one would scroll). None for none."""
    s = text or display.ScreenText(False)
    if not wake or s.text(wake) != wake:
        return None
    said = f"{s.p('screen', 'Say')}  {wake}"
    return said if display.columns(said) <= SCREEN_LINE_CHARS else None


def password_line(password: str, text: display.ScreenText | None = None) -> str:
    """The password's line, its word in `text`'s language (English without one)."""
    s = text or display.ScreenText(False)
    line = f"{s.p('screen', 'Password')}  {password}"
    return (line if display.columns(line) <= SCREEN_LINE_CHARS
            else f"{s.p('screen', 'Pass')}  {password}")


# What the Wi-Fi join string escapes with a backslash: the backslash itself, ; , : and ".
_QR_SPECIAL = re.compile(r'([\\;,:"])')


def wifi_qr(ssid: str, password: str) -> str:
    """The Wi-Fi join string a phone camera reads off a QR code (the iPhone camera, and
    Android's, offer "Join network ..."), for the WPA setup network."""
    ssid, password = (_QR_SPECIAL.sub(r"\\\1", x) for x in (ssid, password))
    return f"WIFI:T:WPA;S:{ssid};P:{password};;"


class Stopped(Exception):
    """SIGTERM: systemctl stop (a spoken "cancel"), a restart, or the unit's watchdog."""


def _on_sigterm(signum, frame):
    # Python's default for SIGTERM is to die on the spot, past every finally: the box
    # would stay off its old network. Raise instead, once — the clean-up must not be
    # interrupted by a second one.
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise Stopped()


class _Server(ThreadingHTTPServer):
    """The page's server: bound to one address that comes and goes (the setup network is
    down while the box tries a join), answering only clients in that address's subnet
    (the setup network's: AP_PREFIX), with a cap on connections served at once."""

    daemon_threads = True

    def __init__(self, address, handler):
        self._slots = threading.BoundedSemaphore(MAX_CLIENTS)
        self._clients = ipaddress.ip_network(f"{address[0]}/{AP_PREFIX}", strict=False)
        super().__init__(address, handler)

    def verify_request(self, request, client_address):
        """Only a client on the setup network: another is dropped before a byte is read
        (the module comment says why binding the address is not enough)."""
        try:
            return ipaddress.ip_address(client_address[0]) in self._clients
        except ValueError:
            return False

    def server_bind(self):
        # IP_FREEBIND (15 on Linux; not in the socket module): bind even while the
        # address is not on any interface. No getfqdn() either, as HTTPServer would do:
        # a reverse lookup on a box with no network is just a wait.
        self.socket.setsockopt(socket.IPPROTO_IP, getattr(socket, "IP_FREEBIND", 15), 1)
        socketserver.TCPServer.server_bind(self)
        # An AF_INET bind (host, port), as serve() made it: the names these have.
        self.server_name, self.server_port = cast("tuple[str, int]", self.server_address[:2])

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)  # full: this one is dropped, not queued
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


class Setup:
    """One run: the access point, the page, and the join attempts."""

    def __init__(self, nm: NM, status: Status, port: int = PAGE_PORT, minutes: float = MINUTES,
                 bind: str | None = None, screen: display.Screen | None = None,
                 account: str | None = None, lang: i18n.T | None = None,
                 login: owner_login.Login | None = None,
                 license: owner_license.License | None = None, starter: bool = False):
        self.nm, self.status, self.port = nm, status, port
        self.screen = screen
        # The language of whoever reads the screen (_text): the voice's to begin with
        # (`lang`, handed_language), then that of the page a phone last asked for a join
        # from -- its holder reads the screens that follow, and chose that language, or
        # their phone did. The details shown before then have only the voice's to go by.
        self.lang = lang or i18n.get(i18n.SOURCE_LANG)
        # The AI endpoint the account step's key is for (LLM_BASE_URL), when the step is
        # offered (an OpenRouter endpoint: main); None, and the page has no such step.
        self.account = account
        # The box is on its starter credit (credit.on_starter, asked in main): the page
        # shows no account step -- the owner has just unboxed it, and the credit it came
        # with answers them; the nudge to connect an account is the credit notices', later
        # (credit.py: half used, almost used up, run out). A key posted all the same is
        # still taken as before: only the page changes.
        self.starter = starter
        self.key = ""  # the key posted with the last Wi-Fi choice (never logged)
        self.tz = ""   # the phone's time zone, posted with it (box_timezone, #558)
        self.zone_thread: threading.Thread | None = None  # setting it (_take_zone)
        # How the zone is set (box_timezone.apply), and whether the box has one yet; tests'.
        self.set_zone, self.zone_unset = box_timezone.apply, box_timezone.unset
        # The box's voice (box_voice.py, #558): set from the page's language once a join
        # puts the box online (_take_voice), told on the page; the env files it is read
        # from and the write, tests'.
        self.set_voice = box_voice.apply
        self.brain_env, self.local_audio_env = box_voice.BRAIN_ENV, box_voice.LOCAL_AUDIO_ENV
        self.clips = voices.CLIPS_DIR
        # The voices the engine's model holds (voices.fetch_served), asked as the run
        # begins (_run); None: it could not be asked, and every voice is offered.
        self.served: frozenset | None = None
        self.voice_pick = ""  # the voice the page posted with the join ("" for none)
        # The owner's login (#421): asked once, as the run begins (_run), whether one is
        # pending here; the page offers the step while it is. Only a create from this
        # page changes that (and a login made elsewhere meanwhile is the helper's
        # refusal, which takes the step away).
        self.login = login
        self.login_offered = False
        # A create failed for the system's reason in this run: the step may be left empty.
        self.login_skippable = False
        # The owner's license (#465): asked once, as the run begins (_run), whether the step
        # is pending here, and the text to show (None: no copy, and no internet). Only an
        # acceptance from this page changes that (or one made elsewhere meanwhile, which
        # the helper's refusal says, and which takes the step away).
        self.license = license
        self.license_offered = False
        self.license_doc: dict | None = None
        # An acceptance on the box that may still be replaced ({email: masked, ...}), shown
        # with "Not you?" (license_accept.py's module comment says why).
        self.license_accepted: dict | None = None
        # The box's license link was lost (license_link.LOST): said on the page.
        self.license_lost: str | None = None   # the TEXT key saying why (OwnerLicense.link_lost)
        # Held by the post that is creating the login or asking for the join: a second
        # one (a second tap) meanwhile is answered as the first will be, never as an error.
        self.posting = threading.Lock()
        # The answer the last post that got through gave, for its second tap: a callable
        # of the reader's language to the page (Handler.do_POST).
        self.outcome: Callable[[i18n.T], str] | None = None
        # Where the page listens: the setup network's own address (AP_ADDRESS, pinned in
        # its profile), never 0.0.0.0 — the box's other networks must not reach a page
        # that changes its Wi-Fi without a password. `bind` is for tests (127.0.0.1).
        self.bind = bind
        self.address = AP_ADDRESS
        self.previous: dict | None = None  # the profile to put back, {"name", "uuid"}
        self.created: str | None = None    # a profile the last join made, until dropped
        self.deadline = time.monotonic() + minutes * 60
        # A first-time setup (first_time): no deadline, the setup network waits for a phone.
        self.unlimited = False
        self.networks: list[dict] = []
        # The last failed join: (network, reason) — the reason an English msgid, put in
        # the reader's language per request (error_text). "" in the status file for none.
        self.error = ""
        self.failure: tuple[str, str] | None = None
        self.request: tuple[str, str, bool] | None = None
        self.wake = threading.Event()
        self.server: ThreadingHTTPServer | None = None
        self.avahi: subprocess.Popen | None = None
        self.avahi_name = ""  # the name avahi-publish was started for

    # -- the web side (server threads)
    def handler(self):
        setup = self

        class Handler(BaseHTTPRequestHandler):
            timeout = REQUEST_TIMEOUT_SECS  # a socket timeout per request

            def log_message(self, format, *a):  # no request log: paths are noise, bodies secret
                pass

            def _send(self, code: int, body: str, ctype="text/html; charset=utf-8", extra=()):
                data = body.encode()
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                for k, v in extra:
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def _send_file(self, path: str | None, ctype: str):
                """One of the page's own files (a voice's clip, a font), or a 404."""
                try:
                    with open(path or "", "rb") as f:
                        data = f.read()
                except OSError:
                    return self.send_error(404)
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "max-age=3600")
                self.end_headers()
                self.wfile.write(data)

            def _send_clip(self, voice: str):
                """A voice's preview clip (voices.preview), or a 404."""
                self._send_file(voices.preview(voice, setup.clips), "audio/mpeg")

            def _t(self) -> tuple[i18n.T, list]:
                """The reader's language: a choice made on the picker (?lang=, then kept
                in a cookie), else the phone's own (Accept-Language). Returns it and the
                headers that remember a new choice."""
                query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                picked = i18n.chosen((query.get("lang") or [None])[0])
                if picked:
                    return picked, [("Set-Cookie", f"teaport_lang={picked.lang}; Path=/; SameSite=Lax")]
                # Only a catalog's name gets through: chosen() checks it against them.
                cookie = re.search(r"(?:^|;\s*)teaport_lang=([A-Za-z_-]+)", self.headers.get("Cookie") or "")
                kept = i18n.chosen(cookie.group(1)) if cookie else None
                return kept or i18n.for_accept_language(self.headers.get("Accept-Language")), []

            def _own_host(self) -> bool:
                """The request names the page by one of its own names (setup.names): the
                setup address, its .local name, on any port. Not a captive probe's name
                (captive.apple.com), nor one rebound to the box: NM's dnsmasq answers
                every name with it, so a page from evil.example, rebound, would otherwise
                be same-origin with this one."""
                host = urllib.parse.urlsplit("//" + (self.headers.get("Host") or "").strip()).hostname
                return (host or "").lower() in setup.names()

            def do_GET(self):
                # Every path is the page, under its own name: anything else (a captive
                # probe's name, a rebound one) is sent there -- the captive portal's own
                # redirect, which the phone follows into its sign-in sheet. The probes
                # expect something else than the page, so the phone shows it as a sign-in.
                if not self._own_host():
                    return self._send(302, "", extra=[("Location", f"http://{setup.address}/")])
                if self.path.startswith("/generate_204") or self.path.startswith("/gen_204"):
                    return self._send(302, "", extra=[("Location", f"http://{setup.address}/")])
                clip = re.fullmatch(r"/voice/([a-z]{2}_[a-z]{1,20})\.mp3", urllib.parse.urlsplit(self.path).path)
                if clip:
                    return self._send_clip(clip.group(1))
                font = FONTS.get(urllib.parse.urlsplit(self.path).path)
                if font:   # the headings' font (FONTS): the box's own copy, two fixed names
                    return self._send_file(os.path.join(STATIC_DIR, font), "font/woff2")
                t, remember = self._t()
                self._send(200, setup.page(setup.error_text(t), t), extra=remember)

            def _cross_site(self) -> bool:
                """A post from another site's page: a phone on the setup network often keeps
                its mobile data, and a tab there could post the form. The page's own posts
                carry no Origin, one of its own names, or "null" (some captive browsers) --
                which a sandboxed frame on any site sends too (old iOS), so "null" only with
                a Sec-Fetch-Site that says the post is the page's own (same-origin, or none:
                typed or followed by the user)."""
                fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
                if fetch_site == "cross-site":
                    return True
                origin = (self.headers.get("Origin") or "").strip()
                if not origin:
                    return False
                if origin == "null":
                    return fetch_site not in ("same-origin", "none")
                return (urllib.parse.urlsplit(origin).hostname or "").lower() not in setup.names()

            def do_POST(self):
                raw = (self.headers.get("Content-Length") or "0").strip()
                if not (raw.isascii() and raw.isdigit()):
                    return self.send_error(400)  # read(-1) would read until the client stops
                if int(raw) > MAX_FORM_BYTES:
                    return self.send_error(413)
                try:
                    body = self.rfile.read(int(raw))
                except OSError:  # the timeout, or the phone left
                    return
                if not self._own_host() or self._cross_site():
                    return self.send_error(403)
                ssid, password, hidden, error = parse_form(body)
                t, remember = self._t()
                if not setup.posting.acquire(blocking=False):
                    # A second tap while the first is under way: the first one's answer,
                    # once it has one -- a create can still fail, and then nothing joins.
                    if not setup.posting.acquire(timeout=POST_WAIT_SECS):
                        return self._send(200, setup.page(owner_login.say(t, owner_login.TEXT["creating"]), t,
                                                          STEP_LOGIN, parse_pick(body)), extra=remember)
                    try:
                        outcome = setup.outcome
                    finally:
                        setup.posting.release()
                    return self._send(200, outcome(t) if outcome else setup.page("", t, STEP_WIFI, parse_pick(body)),
                                      extra=remember)
                try:
                    if setup.request is not None:   # the join is already asked for
                        return self._send(200, setup.joining(setup.request[0], t),
                                          extra=remember)
                    setup.outcome, join = self._answer(body, ssid, error)
                    if join:   # asked for before the answer goes out; begun (wake) after it
                        setup.key = parse_key(body) if setup.account is not None else ""
                        setup.tz = parse_tz(body)
                        setup.voice_pick = parse_voice(body)
                        setup.lang = t  # the screens from here on (_text)
                        setup.request = (ssid, password, hidden)
                    try:
                        self._send(200, setup.outcome(t), extra=remember)
                    finally:
                        # Whether or not the answer reached the phone (it can have left
                        # while the login was made): the join is asked for, so it begins,
                        # or every later tap would hear "joining" and nothing would.
                        if join:
                            setup.wake.set()
                finally:
                    setup.posting.release()

            def _answer(self, body: bytes, ssid: str, error: str):
                """What this post comes to: (the page it answers with, a function of the
                reader's language kept for its second tap; whether to join)."""
                picked = parse_pick(body)

                def page(said, step):
                    return (lambda t: setup.page(said(t), t, step, picked)), False
                if error:
                    return page(lambda t: t._(error),
                                STEP_PASSWORD if error == PASSWORD_LENGTH else STEP_WIFI)
                if setup.license_doc is not None and (setup.license_offered or setup.license_accepted):
                    got = parse_eula(body)
                    # Required while nothing is accepted; to replace one, only when typed.
                    if setup.license_offered or got.email.strip():
                        why = setup.accept_license(got.email, got.ticked, got.sha256, got.use,
                                                   replace=not setup.license_offered,
                                                   terms_sha256=got.terms_sha256, business=got.business,
                                                   authorized=got.authorized)
                        if why:
                            return page(lambda t: owner_license.say(t, owner_license.WHY[why]),
                                        STEP_LICENSE)
                made = False
                login_password, login_again = parse_login(body)
                skipped = setup.login_skippable and not (login_password.reveal() or login_again.reveal())
                if setup.login_offered and not skipped:   # required: empty is "too short"
                    why = setup.create_login(login_password, login_again)
                    if why:
                        said = (owner_login.TEXT["skip"] if why in owner_login.SYSTEM
                                else owner_login.WHY[why])
                        return page(lambda t: owner_login.say(t, said), STEP_LOGIN)
                    made = True
                return (lambda t: setup.joining(ssid, t, login=made)), True

        return Handler

    def names(self) -> set[str]:
        """The page's own host names: the setup address, the address it is bound to (a
        test's 127.0.0.1), and the .local name avahi announces."""
        names = {self.address.lower()}
        if self.bind:
            names.add(self.bind.lower())
        if self.avahi_name:
            names.add(f"{self.avahi_name}.local".lower())
        return names

    def voice_plan(self, t: i18n.T) -> box_voice.Plan:
        """What a join from a page in t's language does with the box's voice, brain.env
        read now."""
        return box_voice.plan(t.lang, box_voice.read_env(self.brain_env), self.served)

    def wake_phrase(self, lang: str) -> str | None:
        """The room's wake phrase with the box speaking catalog `lang`, the env files read
        now (box_voice.wake_phrase)."""
        return box_voice.wake_phrase(box_voice.read_env(self.brain_env),
                                     box_voice.read_env(self.local_audio_env), lang)

    def joining(self, ssid: str, t: i18n.T, login: bool = False) -> str:
        """The joining page, in t's language, with the Settings address."""
        return render_joining(ssid, t, login=login, settings=settings_link())

    def page(self, error: str, t: i18n.T, step: str = STEP_WIFI,
             picked: tuple[str, str] = ("", "")) -> str:
        """The setup page as this run offers it, `error` (in t's language) on the step it
        concerns (`step`, one of the STEP_ names: a failed join's is the network's), where
        the page then opens; `picked`, the network a refused post chose (parse_pick)."""
        plan = self.voice_plan(t)
        line = box_voice.line(t, plan)
        return render_page(self.networks, error, t, error_step=step,
                           account=self.account is not None and not self.starter,
                           voice=line,
                           voices_step=render_voices(
                               t, voices.choices(t.lang, self.served) if plan.voice else [],
                               self.clips, line=line),
                           login=self.login_offered, login_required=not self.login_skippable,
                           eula=self.license_doc if self.license_offered or (
                               self.license_accepted and self.license_doc is not None) else NO_EULA,
                           eula_accepted=None if self.license_offered else self.license_accepted,
                           eula_lost=self.license_lost, picked=picked)

    def accept_license(self, email: str, ticked: bool, sha256: str, owner_use: str = "",
                       replace: bool = False, terms_sha256: str = "", business: dict | None = None,
                       authorized: bool = False) -> str:
        """The owner's acceptance from the page's step: "" once it is on the box (queued
        until the box is online, or recorded), else the WHY code. One made elsewhere
        meanwhile, or a step no longer offered, takes the step off the page; a license that
        changed meanwhile shows the new text. Logged by outcome only: the email stays here."""
        if self.license is None:  # the page offers the step only when a license is known
            # Refused, not "": "" is this step's success, and the page would join as if
            # an acceptance were on the box.
            return license_accept.NOT_OFFERED
        ok, why = self.license.accept(email, sha256, ticked, owner_use, replace,
                                      terms_sha256=terms_sha256 or None, business=business,
                                      authorized=authorized)
        if ok or why in (license_accept.ACCEPTED, license_accept.NOT_OFFERED):
            self.license_offered = False
            accepted = self.license.accepted()
            self.license_accepted = accepted if accepted and accepted["replaceable"] else None
        elif why in (license_accept.CHANGED, license_accept.DROPPED):
            self.license_doc = self.license.text()
        log("the owner's license acceptance: " + (why if ok else f"not recorded ({why})"))
        return "" if ok else why

    def create_login(self, password: owner_login.Secret, again: owner_login.Secret) -> str:
        """The owner's login from the page's two passwords: "" once it exists, else the
        WHY code. A login that already exists, or that is no longer pending, takes the step
        off the page. Logged by outcome only: the password stays in this call."""
        if self.login is None:  # the step is offered only while a login is pending
            # Refused, not "": "" is this step's success, and the joining page would say
            # a login was made.
            return owner_login.NOT_OFFERED
        ok, why = self.login.create(password, again)
        if ok or why in (owner_login.EXISTS, owner_login.NOT_OFFERED):
            self.login_offered = False
        if why in owner_login.SYSTEM:
            self.login_skippable = True
        log("the owner's login: " + ("created" if ok else f"not created ({why})"))
        return why

    def serve(self) -> None:
        self.server = _Server((self.bind or self.address, self.port), self.handler())
        self.port = self.server.server_address[1]  # the real one when asked for port 0
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def error_text(self, t: i18n.T) -> str:
        if not self.failure:
            return ""
        network, reason = self.failure
        return t._("Could not join {network}: {reason}. Try again.").format(
            network=network, reason=t._(reason))

    # -- the network side (main thread)
    def publish(self, name: str) -> None:
        """Announce name.local for the page, best effort. Whether it is being announced
        is asked live each time the address is shown (page_url)."""
        self.avahi_name = name
        exe = shutil.which("avahi-publish")
        if not exe:
            log("avahi-publish not installed — only the captive page and 10.42.0.1 work")
            return
        try:
            self.avahi = subprocess.Popen([exe, "-a", "-R", f"{name}.local", self.address],
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as e:
            log(f"avahi-publish failed ({e})")
            return
        # Without avahi-daemon it exits within milliseconds -- after page_url's poll()
        # would already have counted it as running. A short wait catches that; past it,
        # the live poll() takes over (avahi dying later).
        try:
            rc = self.avahi.wait(timeout=PUBLISH_SETTLE_SECS)
        except subprocess.TimeoutExpired:
            return
        log(f"avahi-publish exited at once ({rc}) — only the captive page and 10.42.0.1 work")
        self.avahi = None

    def page_url(self, ssid: str) -> str:
        """The page's address, the one the screen shows, the status carries and the voice
        reads -- decided here only, each time it is shown, so the three never disagree.
        http://teaport-ab12.local while avahi-publish is running for exactly that name
        and it is a host name anyone can type (a teaport-... name of ASCII letters,
        digits and hyphens); otherwise the bare address, which always works (avahi
        missing or gone, a custom name). Not display's rule (#207): the address is typed
        on a phone and spelled by the voice, so it is ASCII whatever the screen draws."""
        published = (self.avahi is not None and self.avahi.poll() is None
                     and self.avahi_name == ssid)
        if published and re.fullmatch(re.escape(SSID_PREFIX) + r"[A-Za-z0-9-]+", ssid):
            return f"http://{ssid}.local"
        return f"http://{self.address}"

    def unpublish(self) -> None:
        if self.avahi and self.avahi.poll() is None:
            self.avahi.terminate()
        self.avahi = None

    def run(self, ssid: str, password: str) -> int:
        """0 connected, 1 an error, 2 timed out, 3 stopped. A stop (SIGTERM) can land
        anywhere in here, never as a traceback: before there is a result it is 3, and
        during the clean-up the clean-up still finishes and the result stands."""
        rc = 3
        try:
            rc = self._start(ssid, password)
        except Stopped:
            log("stopped before setup began")  # nothing changed yet: nothing to put back
            self.status.set("stopped")
        finally:
            try:
                self._close()
            except Stopped:
                self._close()  # once more, whole: _on_sigterm ignores a second stop
        return rc

    def _start(self, ssid: str, password: str) -> int:
        dev = self.nm.wifi_device()
        if not dev:
            self.status.set("error", reason=NO_WIFI_DEVICE)
            return 1
        self.previous = self.nm.active(dev)
        if first_time(self.previous):
            self.unlimited, self.deadline = True, math.inf
            log("first-time setup (never online, no connection to put back): no time "
                "limit, the setup network stays up until a phone joins")
        try:
            return self._run(dev, ssid, password)
        except Stopped:
            log("stopped — putting the previous connection back")
            self.status.set("stopped")
            self._put_back(quick=True)
            return 3

    def _close(self) -> None:
        if self.zone_thread is not None:
            self.zone_thread.join(ZONE_WAIT_SECS)  # a zone being set, a few seconds more
            if self.zone_thread.is_alive():
                log("time zone: not set yet, still waiting on the system — the run ends "
                    "without it, and the box keeps the zone it has")
        if self.screen:
            self.screen.close()  # a "connected" screen stays its few seconds
        self.unpublish()
        if self.server:
            self.server.shutdown()
        self.nm.ap_delete()

    def _show(self, title: str, lines: list[str], secs: float | None = None,
              qr: str | None = None) -> bool:
        return bool(self.screen and self.screen.show(title, lines, secs, qr=qr))

    def _details_look(self, ssid: str, password: str) -> tuple:
        """What the avatar there now makes of the setup network's details (_ap_up):
        whether it draws screens, their code, and every script."""
        if not self.screen:
            return False, False, False
        return (self.screen.draws("screen"), self.screen.fits_qr(wifi_qr(ssid, password)),
                self.screen.draws("unicode"))

    def _ap_up(self, ssid: str, password: str, url: str) -> tuple[tuple, tuple]:
        """The setup network's details on the display, then the "ap_up" status: it says
        whether they got there, and with a code to scan, and the voice points at the
        screen only then. The code carries the real name, whatever the font can draw --
        and is sent only to an avatar that draws one that long at a size a phone scans
        (fits_qr). A name the screen does not draw as it is (folded, it would read wrong)
        points at the code when there is one. The status carries "unicode" too: the voice
        works out what the screen shows by the same rule (display.screen_text). Returns
        what the held screen was made with, (a code, every script), and what the status
        says the screen shows, (screen, qr, unicode)."""
        s = self._text()
        code = wifi_qr(ssid, password)
        code = code if self.screen and self.screen.fits_qr(code) else None
        name = s.text(ssid, "your network")
        if name != ssid and code:
            name = s.p("screen", "(scan the code)")
        shown = self._show(s.p("screen", "Setup mode"),
                           [f"{s.p('screen', 'Network')}  {name}", password_line(password, s),
                            url], qr=code)
        told = (shown, shown and code is not None, shown and s.unicode)
        self._ap_up_status(ssid, password, url, told)
        return (code is not None, s.unicode), told

    def _ap_up_status(self, ssid: str, password: str, url: str, told: tuple) -> None:
        screen, qr, unicode = told
        self.status.set("ap_up", ssid=ssid, password=password, url=url,
                        address=self.address, error=self.error, screen=screen, qr=qr,
                        unicode=unicode, time_limit=not self.unlimited)

    @staticmethod
    def _alive() -> None:
        """The unit's watchdog (WatchdogSec=): this run's main loop is still turning. A
        no-op outside the unit (no $NOTIFY_SOCKET)."""
        sdnotify.notify("WATCHDOG=1")

    def _text(self) -> display.ScreenText:
        """display's rule for the next screen, asked of the avatar now (it can restart
        between screens): the reader's words and names as they are where it says
        "unicode", else English and ASCII."""
        return display.ScreenText(bool(self.screen and self.screen.draws("unicode")), self.lang)

    def _address_arrives(self, dev: str) -> bool:
        deadline = time.monotonic() + ADDRESS_WAIT_SECS
        while AP_ADDRESS not in self.nm.addresses(dev):
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.2)
        return True

    def _adopt_key(self) -> dict | None:
        """The key typed with the Wi-Fi choice, checked now that the box is online and
        saved if it works (ai_account.adopt): {"result": "saved" | "refused" | "unknown",
        "reason": English, "ours": the reason is a msgid, "no_credit": saved, but its
        OpenRouter account has no credit yet}, or None when none was typed.
        The key is forgotten here either way."""
        key, self.key = self.key, ""
        if not key or self.account is None:
            return None
        check = ai_account.adopt_blocking(key, self.account)
        log(f"the AI account key: {check.state}")
        return {"result": "saved" if check.state == ai_account.WORKS else check.state,
                "reason": check.reason, "ours": check.ours,
                "no_credit": check.note == ai_account.NO_ACCOUNT_CREDIT}

    def _take_zone(self) -> None:
        """The phone's time zone, posted with the join, for the box -- while the box's own
        is still the one it shipped with (box_timezone.unset): a later setup from a phone
        elsewhere does not undo a zone the owner chose. On a thread of its own: the helper
        may take up to box_timezone.APPLY_SECS, and the join does not wait on it (#558
        review); the run waits for it at most ZONE_WAIT_SECS as it closes."""
        tz, self.tz = self.tz, ""
        if not tz:
            return
        if self.zone_thread is not None and self.zone_thread.is_alive():
            # A join after a failed one: the last zone is still being set (the same
            # phone's, as a rule). One at a time, never an orphan.
            log("time zone: the last one is still being set — this one left alone")
            return
        self.zone_thread = threading.Thread(target=self._set_zone_now, args=(tz,),
                                            daemon=True, name="time-zone")
        self.zone_thread.start()

    def _set_zone_now(self, tz: str) -> None:
        """Best effort: a zone that cannot be set is logged, and nothing else changes.
        "Still the zone it shipped with" is asked twice: now, and right before the helper
        runs (box_timezone.apply's `still`), seconds later -- the box may be online by
        then, and a zone chosen in Settings meanwhile stays."""
        try:
            if not self.zone_unset():
                log("time zone: the box has one already — the phone's left alone")
                return
            ok, why = self.set_zone(tz, still=self.zone_unset)
        except Exception as e:  # noqa: BLE001 — never in the join's way
            ok, why = False, type(e).__name__
        log(f"time zone: {tz}" if ok else f"time zone {tz!r} not set: {why}")

    def _take_voice(self) -> tuple[str | None, str]:
        """The box online through the page's join: the voice of the page's language
        (self.lang, the page that asked) set in brain.env while it names none
        (box_voice.plan, apply). Best effort: a voice that cannot be set is logged, and
        nothing else changes. (the voice set or None, the catalog the box speaks now)."""
        voice = self.voice_plan(self.lang).voice
        if voice is not None and self.voice_pick in voices.choices(self.lang.lang, self.served):
            voice = self.voice_pick   # the page's pick: one of its language's voices
        if voice is not None:
            try:
                ok, why = self.set_voice(voice)
            except Exception as e:  # noqa: BLE001 — never in the "connected" news's way
                ok, why = False, type(e).__name__
            log(f"voice: {voice} ({self.lang.lang})" if ok else f"voice {voice} not set: {why}")
            voice = voice if ok else None
        # Read again: what brain.env names now (the voice just set, or the one it had: a
        # failed write leaves the box speaking that one, and its phrase is the one told).
        return voice, box_voice.speaks(box_voice.read_env(self.brain_env))

    @staticmethod
    def _served_voices() -> frozenset | None:
        """The voices the engine's model holds, asked once (voices.fetch_served): the
        engine is the box's own. None when it cannot say (every voice is offered then)."""
        try:
            return voices.fetch_served(voices.engine_http(cast("str", setting("ENGINE_TTS_URL"))))
        except Exception as e:  # noqa: BLE001 — a list to filter by, never in the way
            log(f"engine voice list unavailable, offering every voice: {type(e).__name__}")
            return None

    def _put_back(self, quick: bool = False) -> None:
        """The way out without a new network (the timeout, a stop, an error): the setup
        network down, a half-done join undone, and the old connection back up. `quick`
        (a stop: systemd is waiting) asks NM for the old connection without waiting.
        The screen goes first: the password must not stay up while NM takes its time."""
        if self.screen:
            self.screen.clear()
        self.unpublish()
        self.nm.ap_down()
        self.nm.undo()
        if self.created:
            self.nm.delete(self.created)
            self.created = None
        if self.previous:
            self.nm.up(self.previous["uuid"], wait=0 if quick else CONNECT_WAIT_SECS)

    def _run(self, dev: str, ssid: str, password: str) -> int:
        self.status.set("scanning")
        # Until the network's own details: the words the brain's screen said already on
        # a first boot (first_boot._GettingReady, under the same id).
        s = self._text()
        self._show(s.p("screen", "Setup mode"), [s.p("screen", "Getting ready")])
        self.login_offered = self.login is not None and self.login.pending()
        self.license_offered = self.license is not None and self.license.pending()
        accepted = self.license.accepted() if self.license is not None and not self.license_offered else None
        self.license_accepted = accepted if accepted and accepted["replaceable"] else None
        self.license_doc = (self.license.text() if self.license is not None
                            and (self.license_offered or self.license_accepted) else None)
        self.license_lost = self.license.link_lost() if self.license is not None else None
        self.served = self._served_voices()
        self.networks = [n for n in self.nm.scan(dev) if n["ssid"] != ssid]
        log(f"{len(self.networks)} networks in range; previous connection: "
            f"{self.previous['name'] if self.previous else 'none'}")
        while True:
            # A request left from before (a second tap while the last join began) is
            # dropped now, while the setup network is down and no new one can come: from
            # here on every request is kept. Not after "ap_up" is written -- that is when
            # phones are told the network is back, and one asking at once would be lost.
            self.request = None
            self.wake.clear()
            ok, err = self.nm.ap_up(dev, ssid, password)
            if not ok:
                log(f"setup network failed: {err}")
                self.status.set("error", reason=N_("the setup network would not start"))
                self._put_back()
                return 1
            if not self.server:
                # The page binds AP_ADDRESS, which the setup profile pins: IP_FREEBIND
                # lets it bind before the address is on the device. Not whatever address
                # NM lists first right after the network comes up — that can still be the
                # old network's, and then no phone reaches the page (seen 2026-10-07: it
                # bound the home address and the captive page never opened).
                if not self._address_arrives(dev):
                    log(f"{AP_ADDRESS} is not on {dev} after {ADDRESS_WAIT_SECS:.0f} s: "
                        "phones may not reach the page")
                try:
                    self.serve()
                except OSError as e:
                    log(f"the Wi-Fi page could not start: {e}")
                    # Not spoken (the voice says it could not go into setup mode and
                    # to try again): the reason is for the log and the model's notice.
                    self.status.set("error", reason=PAGE_FAILED)
                    self._put_back()
                    return 1
            self.publish(ssid)
            url = self.page_url(ssid)  # asked again at every (re-)show: avahi can die
            made, told = self._ap_up(ssid, password, url)
            while not self.wake.wait(timeout=1.0):
                self._alive()
                # The avatar can come up after the setup network (on a first boot its unit
                # starts late) or be upgraded: its held screen is re-sent as it was made
                # (display.Screen), so the details are made again for it -- with the code
                # it now draws -- and the status says so, for the voice to point at the
                # screen after all. Only when it draws what the held screen was made
                # without (`made`: a code, every script): a restart (its features file gone
                # a moment, then back) gets the held screen at the next refresh. Otherwise
                # the status alone follows what the held screen shows on it now -- what
                # it was made with, as far as the avatar draws it -- so after a loss (an
                # avatar gone, or back without its code) the voice spells the details.
                screen, fits, unicode = self._details_look(ssid, password)
                if (fits and not made[0]) or (unicode and not made[1]):
                    url = self.page_url(ssid)
                    made, told = self._ap_up(ssid, password, url)
                elif (now := (screen, screen and fits and made[0],
                              screen and unicode and made[1])) != told:
                    told = now
                    self._ap_up_status(ssid, password, url, told)
                if time.monotonic() >= self.deadline:
                    self.status.set("timeout")
                    self._put_back()
                    return 2
            # The wake is set only once the request is (do_POST): the tuple is there.
            target, pw, hidden = cast("tuple[str, str, bool]", self.request)
            time.sleep(1.5)  # let the "joining" page reach the phone first
            self._take_zone()
            self.status.set("joining", target=target)
            s = self._text()  # in the language of the page that asked (self.lang)
            self._show(s.p("screen", "Setup mode"),
                       [s.p("screen", "Joining"), s.text(target, "your network")])
            self.unpublish()
            self.nm.ap_down()
            self._alive()  # the join takes up to wifi.HELPER_SECS, inside the watchdog's
            ok, why, self.created = self.nm.join(dev, target, pw, hidden)
            self._alive()
            if ok and self.nm.online(dev):
                if self.created:     # kept: it is the box's network now, and not deletable
                    self.nm.keep(self.created)
                self.created = None
                self._alive()  # the key's check, online: its own deadline, inside the watchdog's
                account = self._adopt_key()
                self._alive()
                voice, speaks = self._take_voice()
                wake = self.wake_phrase(speaks)
                self.status.set("connected", target=target,
                                **({"account": account} if account else {}),
                                **({"voice": voice} if voice else {}),
                                **({"wake": wake} if wake else {}))
                s = self._text()
                say = say_line(wake, s)
                self._show(s.p("screen", "Wi-Fi"),
                           [s.p("screen", "Connected to"), s.text(target, "your network")]
                           + ([say] if say else []),
                           secs=CONNECTED_SCREEN_SECS)
                return 0
            if ok:
                why = N_("it joined but there is no internet through it")
            if self.created:
                self.nm.delete(self.created)
                self.created = None
            self.failure = (target, why)
            self.error = self.error_text(i18n.get(i18n.SOURCE_LANG))
            self.status.set("failed", target=target, reason=why)
            # Held until the setup network is back and its details replace it (or the
            # way out takes it down).
            s = self._text()
            self._show(s.p("screen", "Setup mode"),
                       [s.p("screen", "Could not join"), s.text(target, "your network")])
            if time.monotonic() >= self.deadline:
                self.status.set("timeout")
                self._put_back()
                return 2


def on_starter_credit() -> bool:
    """Whether the box runs on the starter credit it shipped with (credit.on_starter: the
    key in use is the one provisioning marked, a comparison of two local files, no
    network); a box on it is not offered the sign-in after setup either
    (ai_account.sign_in_after_setup). False when it cannot
    be told (no marker: an install of one's own), and the page is as it was."""
    try:
        from teaport_brain import credit  # as ai_account does: it imports that module
        return bool(credit.on_starter(ai_account.current_key()))
    except Exception as e:  # noqa: BLE001 — a page with one step more, never no page
        log(f"starter credit unknown, the account step stays: {type(e).__name__}")
        return False


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="teaport Wi-Fi setup (run by teaport-wifi-setup.service)")
    ap.add_argument("--port", type=int, default=PAGE_PORT)
    ap.add_argument("--minutes", type=float, default=MINUTES)
    ap.add_argument("--status-dir", default=STATUS_DIR)
    ap.add_argument("--run-id", default="")
    args = ap.parse_args(argv)
    conversation_log.install()
    nm = NM()
    dev = nm.wifi_device()
    ssid = setup_ssid(nm.mac(dev) if dev else "", SSID)
    password = setup_password(PASSWORD)
    run_id = args.run_id or f"{int(time.time())}-{random.randrange(1 << 16):04x}"
    os.makedirs(args.status_dir, exist_ok=True)
    status = Status(args.status_dir, run_id)
    lang = handed_language()
    log(f"run {run_id}: setup network {ssid}, page on port {args.port}, "
        f"{'flash-time' if PASSWORD.strip() == password else 'random'} password, "
        f"screens in {lang.lang}")
    # The account step only for an OpenRouter endpoint (OpenRouter keys only, #283); the
    # unit reads brain.env for it (teaport-wifi-setup.service).
    base_url = cast("str | None", setting("LLM_BASE_URL"))  # a url row: the value, or unset
    setup = Setup(nm, status, port=args.port, minutes=args.minutes,
                  screen=display.Screen(SCREEN_ID),
                  account=base_url if ai_account.is_openrouter(base_url) else None,
                  lang=lang, login=owner_login.Login(), license=owner_license.License(),
                  starter=on_starter_credit())
    signal.signal(signal.SIGTERM, _on_sigterm)
    return setup.run(ssid, password)


if __name__ == "__main__":
    sys.exit(main())
