#
# teaport — Settings from the owner's phone (#279): "open my settings" by voice, a
# one-time code, and a session the config page takes in place of its token.
#
# The config page (config_ui.py, static/config.html) is plain HTTP on the brain's port
# and asks for GATEWAY_TOKEN, which lives in /etc/teaport/brain.env: changing the AI key
# took SSH. This is the owner's way in, on the front door (Caddy, `tls internal` with the
# box's own CA, install.sh write_caddyfile), the way pairing's short links are served
# (pairing.py) -- but on an origin of its own: https://<front door>:<SETTINGS_PORT>
# (TEAPORT_SETTINGS_PORT, 8443). The front door's default port is the OpenClaw gateway's,
# whose Control UI and whatever pages the agent serves run there; sharing that origin, a
# script of theirs could read the page or change a setting while the owner's session is
# live, and neither SameSite nor an Origin check could tell it from the page. Another port
# is another origin. Plain http://<front door>/settings (a typed address, the one the
# voice reads) is redirected there by Caddy.
#
#   1. "open my settings", a fixed phrase (SettingsPhrase, heard by the session's
#      PhraseVoice, wifi_voice.py) on the owner's surfaces: the room and Talk, never a
#      phone call nor a bridge that relays someone far away (agent_session.py). It needs
#      no model.
#   2. start(): a code, pairing's kind (pairing.new_code_text: six characters a reader
#      cannot confuse, pairing.OFFER_SECS, single use, pairing.MAX_WRONG wrong ones end
#      it). One at a time: asking again replaces it. The screen shows it as a QR code of
#      https://<front door>:8443/settings/<code> (display.Screen "settings"), the code itself
#      under it; a box without a screen that draws one reads the address and the code
#      aloud (the page at /settings takes the code typed).
#   3. /settings/<code>: a GET spends nothing (a link preview, a prefetch); its button
#      (a POST) spends the code and answers with a session cookie and a redirect to the
#      page, /settings/config. The cookie (COOKIE) is HttpOnly, Secure, SameSite=Strict,
#      Path=/settings, and lasts SESSION_SECS.
#   2b. Without a voice (#558: a box with no microphone, past setup): /settings, the page
#      where a code is typed, has a button that puts a code on the box's screen
#      (POST /settings/show: show_code). It is the phrase's code, by another way in: only
#      the screen shows it, so it proves what the phrase proves -- someone can see the
#      box. Unauthenticated, as the phrase is: anyone on the LAN can make the screen show a
#      code, and learns nothing by it; a code that is live is shown again, never replaced,
#      so pressing it cannot take the owner's code away from them. And it makes few: the
#      phrase needs someone in the room for each new code, the button only a request, so
#      without a cap a host on the LAN could lock a code with pairing.MAX_WRONG wrong
#      guesses, press for a fresh one and guess on without end. The button makes at most
#      SHOW_CODES new codes in any SHOW_WINDOW_SECS, whoever presses (a locked code counts
#      as gone: its replacement is one of them), then says to try again later: at most
#      SHOW_CODES * MAX_WRONG guesses a window against 31^6 codes (#558 review). The setup page's
#      joining page links to /settings (wifi_setup.render_joining), and a box set up with
#      no voice shows a code on its screen once it is online (first_boot._follow_headless).
#   4. config_ui's routes take the session in place of the token (authorized()), under
#      the /settings prefix gateway_server mounts them at. The operator's token works
#      there too, as a bearer header (operator_token); on the brain's own port, plain
#      HTTP, the page answers only the box itself (on_box), so the token never crosses
#      the LAN in cleartext.
#
# The session is a signed expiry, not a server-side record: an HMAC under a key derived
# from GATEWAY_TOKEN (_key), so it outlives a brain restart (the page restarts the
# brain), ends when the token is changed, and is checked in constant time. A brain with
# no token runs only when open on purpose (open_without_token, a developer's); a
# per-process random key then signs.
#
# What keeps a session to the owner's phone:
#   - the code: shown on the box's screen or said aloud in the room, five minutes, once;
#   - only what came through the Settings site over HTTPS is answered here at all
#     (on_settings_site: Caddy over loopback saying https, for the Settings port; every
#     /settings route, whoever mounted it, through SettingsGuard): the brain's own port,
#     plain HTTP, gets a 404 -- the page shell too -- that is no guess, and a Secure cookie
#     is never sent to it in cleartext. That port listens on the box alone (BRAIN_LISTEN,
#     #477), but a page in a browser on the box (the agent's) can still reach it;
#   - another origin cannot use the cookie: SameSite=Strict keeps the browser from
#     sending it on any cross-site request; a request that changes anything must carry
#     the Settings origin itself as its Origin (same_origin), and one a browser marks as
#     from another origin (Sec-Fetch-Site) is refused even to read -- the gateway's pages,
#     same site but another origin, included. A browser sets both headers itself.
#
# The pages are in the phone's language (Accept-Language, i18n.py). The steps to trust
# the box's certificate are pairing's own (pairing.trust), in English for now, as on the
# pairing pages.
#
import hashlib
import hmac
import html
import math
import secrets
import time
from typing import cast

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse, RedirectResponse, Response
from loguru import logger

from teaport_brain import conversation_log, display, i18n, pairing
from teaport_brain.i18n import N_
from teaport_brain.settings import setting

PREFIX = "/settings/"
PAGE_PATH = "/settings/config"
SETTINGS_PORT = setting("TEAPORT_SETTINGS_PORT")
COOKIE = "teaport_settings"
SESSION_SECS = 3600
SCREEN_ID, SCREEN_TITLE = "settings", "Settings"
# The screen after the code was used: the QR code is of no more use.
USED_SCREEN_SECS = 10.0

_clock = time.monotonic  # the code's clock; replaced in tests (a LiveCode reads it)
_wall = time.time        # the session's (a cookie outlives the process)

# What the voice says (SettingsPhrase). The quoted words are a phrase in each catalog
# one of its own patterns hears (tests/test_i18n.py).
SHOWN_TEXT = N_("I've put a code on my screen. Open the camera app on your phone and point "
                "it at the code, then tap the link that appears to get to my settings.")
SPOKEN_TEXT = N_("In your phone's browser, go to {address}, and enter the code {code}. It "
                 "works once, for the next five minutes.")
# The same code at the end of Wi-Fi setup, offering to connect the owner's OpenRouter
# account (open(connect=True), #282): Settings, where the account step is at the top.
CONNECT_SHOWN_TEXT = N_("Now let's connect your OpenRouter account. I've put a code on my "
                        "screen. Open the camera app on your phone and point it at the code, "
                        "tap the link that appears, and follow the steps on your phone.")
CONNECT_SPOKEN_TEXT = N_("Now let's connect your OpenRouter account. In your phone's browser, "
                         "go to {address}, enter the code {code}, and follow the steps there. "
                         "The code works once, for the next five minutes.")
# No network at all (the phone reaches the box over the home network, not the internet).
OFFLINE_TEXT = N_("I need to be online for that. Say \"set up Wi-Fi\" to get me online.")
UNAVAILABLE_TEXT = N_("Sorry, my settings can't be reached from a phone on this box.")
# The code-entry page's way in without a voice (show_code, #558).
SHOW_BUTTON = N_("Show a code on Teaport's screen")
SHOW_LIMIT_TEXT = N_("Teaport has shown several codes in the last few minutes. Try again in a "
                     "few minutes.")
# The cap on new codes from the button (show_code's module note).
SHOW_CODES = 3
SHOW_WINDOW_SECS = 600.0
SHOWN_PAGE_TEXT = N_("Teaport's screen shows a code now. Point your phone's camera at it, or "
                     "type the code here.")


# The current code (pairing.LiveCode), kept with pairing's own CodeBook machinery: one
# at a time, single use, pairing.MAX_WRONG wrong guesses lock it.
_codes = pairing.CodeBook()
_live: pairing.LiveCode | None = None
_screen: display.Screen | None = None  # the screen showing the current code
# When the page's button made its last new codes (_clock): SHOW_CODES at most a window.
_show_issued: list[float] = []


# What SettingsPhrase.open did: the code on the screen, the address and code read out,
# or neither -- the box on no network, or no Settings site / no code to be had.
OPENED_SHOWN, OPENED_READ_OUT = "shown", "read out"
NOT_OFFLINE, NOT_UNAVAILABLE = "offline", "unavailable"


def heard_here() -> bool:
    """Whether "open my settings" is listened for: the box has a front door. Where its
    Settings site is not set up yet, the phrase says so (available)."""
    return bool(pairing.FRONTDOOR_HOST)


def usable(phrases) -> bool:
    """Is "open my settings" usable where `phrases` (a session's fixed phrases) are heard:
    the phrase is among them -- the room and Talk, not a bridge, never a phone call -- and
    the Settings site is set up (available). The one test for any line that tells someone
    to say it (the no-model line, the setup-mode key line, the trial credit's)."""
    return available() and any(isinstance(p, SettingsPhrase) for p in (phrases or ()))


def available() -> bool:
    """Whether Settings can be offered: the front door's name is known, and its Settings
    site is set up -- TEAPORT_SETTINGS_PORT, which only the full installer writes, as it
    renders Caddy's site for it. An `install.sh --only brain` update of an older box
    leaves both out (it touches no system config), and a QR code to a port nothing
    listens on would be a dead end: the phrase says Settings cannot be reached instead,
    and nothing else points at it."""
    return bool(pairing.FRONTDOOR_HOST) and bool(SETTINGS_PORT)


def origin() -> str:
    """The Settings origin: https://<front door>:<SETTINGS_PORT>."""
    port = "" if SETTINGS_PORT == 443 else f":{SETTINGS_PORT}"
    return f"https://{pairing.FRONTDOOR_HOST}{port}"


def start() -> pairing.Offer:
    """A new code (the one before can no longer be used). Raises
    pairing.PairingUnavailable when the front door is unknown or no host name. A link too
    long for the screen's QR code is still made: the voice reads it out instead."""
    global _live
    pairing.check_host(pairing.FRONTDOOR_HOST, PREFIX, qr=False)
    code = _codes.issue()
    offer = pairing.Offer(code, f"{origin()}{PREFIX}{code}", _clock() + pairing.OFFER_SECS)
    _live = pairing.LiveCode(offer, clock=lambda: _clock())
    logger.info(f"settings: a code was made, {pairing.OFFER_SECS:.0f} s to use it")
    return offer


def _screen_lines(offer: pairing.Offer, connect: bool) -> list[str]:
    minutes = max(1, math.ceil(max(1.0, offer.expires_at - _clock()) / 60))
    return (["Connect OpenRouter", "Point your camera", f"Code {offer.code}"] if connect
            else ["Point your camera", f"Code {offer.code}", f"Open for {minutes} min"])


def show_code(new_screen=lambda: display.Screen(SCREEN_ID), connect: bool = False,
              again: bool = False) -> tuple[pairing.Offer, bool]:
    """A code on the box's screen, with its QR code: (the offer, whether the screen took
    it). A new code (start()), or with `again` the live one shown again while it can be
    used -- a press of the page's button must not replace the code the owner is typing.
    `connect`: for connecting the owner's OpenRouter account (SettingsPhrase.open). Raises
    pairing.PairingUnavailable as start() does. A screen that does not take it (none, or
    one that cannot draw the QR code) shows nothing: the caller reads the code out, or
    says it cannot."""
    global _screen
    live = _live if again and _live is not None and _live.code_usable() else None
    offer = live.code if live is not None else start()
    screen = _screen = _screen or new_screen()
    shown = screen.fits_qr(offer.link) and screen.show(
        SCREEN_TITLE, _screen_lines(offer, connect),
        secs=max(1.0, offer.expires_at - _clock()), qr=offer.link)
    return offer, bool(shown)


def screen_shows_codes(new_screen=lambda: display.Screen(SCREEN_ID)) -> bool:
    """Whether the box's screen can show a code: an avatar that draws screens and QR codes
    (the page offers its button only then)."""
    screen = _screen or new_screen()
    return screen.draws("screen") and screen.draws("qr")


def _find(code: str) -> str:
    return _codes.find(code, _live, "settings")


def _spend() -> None:
    _codes.spend(_live)
    logger.info("settings: the code was used; a session was opened")
    if _screen is not None:
        _screen.show(SCREEN_TITLE, ["Go on", "on your phone"], secs=USED_SCREEN_SECS)


# ------------------------------------------------------------------ the session

def _key() -> bytes:
    # GATEWAY_TOKEN is a secret row: a str, or its "" default.
    token = (cast("str", setting("GATEWAY_TOKEN")) or "").encode("utf-8", "surrogateescape")
    return hmac.new(token or _PROCESS_KEY, b"teaport settings session v1", hashlib.sha256).digest()


_PROCESS_KEY = secrets.token_bytes(32)


def _sign(payload: str) -> str:
    return hmac.new(_key(), payload.encode(), hashlib.sha256).hexdigest()


def session_cookie() -> str:
    """A new session: "<expiry>.<nonce>.<signature>"."""
    payload = f"{int(_wall()) + SESSION_SECS}.{secrets.token_hex(8)}"
    return f"{payload}.{_sign(payload)}"


def session_ok(value: str | None) -> bool:
    """A session this box signed that has not run out."""
    try:
        expiry, nonce, sig = (value or "").split(".")
        until = int(expiry)
    except ValueError:
        return False
    if not hmac.compare_digest(sig.encode(), _sign(f"{expiry}.{nonce}").encode()):
        return False
    return 0 < until - _wall() <= SESSION_SECS


def same_origin(request: Request) -> bool:
    """The request names the Settings origin as its own: a browser sets Origin itself on
    a request that changes anything, and a page elsewhere cannot make it say ours."""
    got = (request.headers.get("origin") or "").strip().lower().rstrip("/")
    return available() and got == origin().lower()


def on_settings_site(request: Request) -> bool:
    """Through Caddy over HTTPS (pairing.via_front_door), for the Settings port: Caddy
    passes the browser's Host on, so a request the gateway's site handed over (were it
    ever routed here) names another port and is refused."""
    if not available() or not pairing.via_front_door(request):
        return False
    _, _, port = (request.headers.get("host") or "").rpartition(":")
    return (int(port) if port.isdigit() else 443) == SETTINGS_PORT


def on_box(request: Request) -> bool:
    """Sent from the box itself, straight to the brain's port: a loopback peer that no
    proxy forwarded (Caddy, the only one, always adds X-Forwarded-For). The operator's
    plain-HTTP config page answers only this (config_ui._on_box_or_settings): the token
    it asks for would otherwise cross the LAN in cleartext. From elsewhere: the Settings
    site, or an SSH tunnel to the port. The Host must name loopback too: a page in a
    browser on the box (the agent's) could otherwise rebind a name of its own to
    127.0.0.1 and reach the page with that name as its Host (DNS rebinding)."""
    peer = request.client.host if request.client else None
    host = (request.headers.get("host") or "").strip().lower()
    name = host[1:].partition("]")[0] if host.startswith("[") else host.partition(":")[0]
    return (pairing._is_loopback(peer) and "x-forwarded-for" not in request.headers
            and "x-forwarded-proto" not in request.headers and pairing._is_loopback(name))


def token_matches(got: str | None, want: str | None) -> bool:
    """Constant-time compare of a presented token against the configured one, so
    the time a wrong guess takes says nothing about how much of it was right.
    Bytes, not str: compare_digest refuses non-ASCII str. surrogateescape so an
    env value that is not valid UTF-8 (os.environ decodes it to lone surrogates)
    still compares instead of raising. None counts as empty."""
    def b(s: str | None) -> bytes:
        return (s or "").encode("utf-8", "surrogateescape")
    return hmac.compare_digest(b(got), b(want))


def open_without_token() -> bool:
    """TEAPORT_ALLOW_NO_AUTH: a developer's or a test's brain with no GATEWAY_TOKEN, open
    on purpose. Off, which every install is, no token means nothing opens (#477)."""
    return bool(setting("TEAPORT_ALLOW_NO_AUTH"))


def gateway_token_ok(got: str | None, want: str | None) -> bool:
    """The brain's own token checks (/talk, /talk/status, the config page on its port):
    the configured token, presented. With none configured, nothing passes -- an empty
    token matches an empty one (token_matches), so that is decided here, before the
    compare -- unless the brain runs open on purpose (open_without_token)."""
    if not want:
        return open_without_token()
    return token_matches(got, want)


def bearer(request: Request) -> str | None:
    """The token of an `Authorization: Bearer` header, or None."""
    auth = request.headers.get("authorization", "")
    return auth[7:].strip() if auth.lower().startswith("bearer ") else None


def operator_token(request: Request) -> bool:
    """GATEWAY_TOKEN as a bearer header: the operator's way into Settings, over HTTPS,
    beside the owner's session. A header only: a browser never attaches one on its own,
    so no other page can borrow it. An unset token opens nothing here."""
    want = cast("str", setting("GATEWAY_TOKEN"))  # a secret row: a str, or its "" default
    got = bearer(request)
    return bool(want) and got is not None and token_matches(got, want)


def authorized(request: Request) -> bool:
    """Is this the owner's phone or the operator on Settings: on the Settings site, a
    valid session cookie or the operator's token (operator_token), nothing a browser
    marks as from another origin, and for anything but a read, from the Settings page
    itself."""
    if not on_settings_site(request):
        return False
    if not (session_ok(request.cookies.get(COOKIE)) or operator_token(request)):
        return False
    if (request.headers.get("sec-fetch-site") or "same-origin").lower() not in (
            "same-origin", "none"):
        return False
    return request.method in ("GET", "HEAD") or same_origin(request)


# ------------------------------------------------------------------ the pages

def _t(request: Request) -> i18n.T:
    return i18n.for_accept_language(request.headers.get("accept-language"))


def _page(t: i18n.T, heading: str, body: str, status: int = 200, **kw) -> Response:
    return pairing.page(heading, body, status, lang=t.lang.replace("_", "-"), dir=t.dir, **kw)


def _trust(t: i18n.T) -> str:
    """How to trust the box first (nothing once devices trust its certificate)."""
    before, _, after = t._("If your phone warns that the connection is not private, install "
                           "{certificate} first, then ask Teaport for a new code.").partition(
        "{certificate}")
    return pairing.trust(before, pairing.ca_link(t._("Teaport's certificate")), after)


def _again(t: i18n.T) -> str:
    return pairing.para(t._("Ask Teaport for a new one: say \"open my settings\"."))


def _form(t: i18n.T, action: str, typed: bool) -> str:
    field = (f'<label class="f" for="code">{html.escape(t._("Code"))}</label>'
             '<input type="text" id="code" name="code" autocomplete="one-time-code" '
             'autocapitalize="characters" spellcheck="false" maxlength="12">') if typed else ""
    return (f'<form method="post" action="{html.escape(action, quote=True)}">{field}'
            f'<button type="submit">{html.escape(t._("Continue"))}</button></form>')


def _enter(t: i18n.T, error: str = "", shown: bool = False, status: int = 200) -> Response:
    """/settings with no session: the code read aloud (or under the QR code) typed in --
    and, where the box's screen can show one, a button that puts a code there (#558).
    `shown`: the button was just pressed, and the screen shows the code."""
    show = (f'<form method="post" action="/settings/show"><button type="submit">'
            f'{html.escape(t._(SHOW_BUTTON))}</button></form>'
            if not shown and screen_shows_codes() else "")
    return _page(t, t._("Settings"), "".join((
        f'<p class="err">{html.escape(error)}</p>' if error else "",
        pairing.para(t._(SHOWN_PAGE_TEXT) if shown
                     else t._("Enter the code Teaport gave you. It works once.")),
        _form(t, "/settings", typed=True), show, _trust(t))), status)


def _landing(t: i18n.T, code: str) -> Response:
    return _page(t, t._("Settings"), "".join((
        pairing.para(t._("Tap Continue to get to Teaport's settings on this phone. The code "
                         "works once.")),
        _form(t, PREFIX + code, typed=False), _trust(t))))


def _used(t: i18n.T) -> Response:
    return _page(t, t._("This code was already used"), _again(t) + _trust(t), 410)


def _expired(t: i18n.T) -> Response:
    return _page(t, t._("This code has expired"), _again(t) + _trust(t), 410)


def keep_session(answer: Response) -> Response:
    """`answer` with a new session cookie, SESSION_SECS from now: a code spent, or a
    sign-in started (openrouter_connect.py), which must not outlast the session."""
    answer.set_cookie(COOKIE, session_cookie(), max_age=SESSION_SECS, path="/settings",
                      secure=True, httponly=True, samesite="strict")
    return answer


def _signed_in() -> Response:
    """The code is spent: the session, and on to the page."""
    return keep_session(RedirectResponse(PAGE_PATH, status_code=303, headers=pairing.NO_STORE))


_NOT_FOUND = PlainTextResponse("Not Found", status_code=404)
router = APIRouter()

# No page may frame Settings (clickjacking): the gateway's pages are same-site, so a frame
# of theirs would carry the Strict cookie and its fetches would pass the origin checks --
# a click on Restart, "Set up Wi-Fi" or "Save anyway" under someone else's page.
FRAME_GUARD = ((b"content-security-policy", b"frame-ancestors 'none'"),
               (b"x-frame-options", b"DENY"))


class SettingsGuard:
    """ASGI middleware (gateway_server adds it), for everything under /settings, whichever
    router mounted it (this one, config_ui's routes and its page shell, /settings/health):
    a request that did not come through the Settings site (on_settings_site) gets a 404 --
    the brain's own port, open to the LAN, serves nothing there, the page shell included
    (operators have /config on the box itself); and every answer carries FRAME_GUARD, whatever Caddyfile
    fronts it (Caddy's Settings site adds them too)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "") if scope["type"] == "http" else ""
        if not (path == "/settings" or path.startswith(PREFIX)):
            return await self.app(scope, receive, send)
        if not on_settings_site(Request(scope)):
            return await _NOT_FOUND(scope, receive, send)

        async def guarded(message):
            if message["type"] == "http.response.start":
                message["headers"] = [h for h in message.get("headers", [])
                                      if h[0].lower() not in dict(FRAME_GUARD)] + list(FRAME_GUARD)
            await send(message)

        await self.app(scope, receive, guarded)


async def _gate(request: Request, post: bool, limit: int = 0) -> tuple[Response | None, dict]:
    """pairing's checks for a code page (front door, small form: at most `limit` bytes,
    pairing.MAX_FORM_BYTES by default), on the Settings site."""
    if not on_settings_site(request):
        return _NOT_FOUND, {}
    return await pairing.front_door_request(request, post, limit)


def _redeemed(t: i18n.T, state: str, wrong: Response) -> Response:
    """A code looked at for spending: the session, or why not (`wrong` for a live-less
    "expired")."""
    if state == "live":
        _spend()
        return _signed_in()
    return _used(t) if state == "used" else wrong


@router.get("/settings")
@router.get("/settings/")
async def enter(request: Request) -> Response:
    refused, _ = await _gate(request, post=False)
    if refused is not None:
        return refused
    if session_ok(request.cookies.get(COOKIE)):
        return RedirectResponse(PAGE_PATH, status_code=303, headers=pairing.NO_STORE)
    return _enter(_t(request))


@router.post("/settings")
@router.post("/settings/")
async def enter_code(request: Request) -> Response:
    """A code read aloud (or under the QR code), typed in."""
    refused, form = await _gate(request, post=True)
    if refused is not None:
        return refused
    t = _t(request)
    typed = "".join((form.get("code") or [""])[0].split())
    if not typed:
        return _enter(t)
    return _redeemed(t, _find(typed), _enter(
        t, t._("That code didn't work. Check it, or ask Teaport for a new one.")))


@router.post("/settings/show")
async def show(request: Request) -> Response:
    """The page's "Show a code on Teaport's screen" (#558): the code on the box's screen,
    never on the page; the live one again while it can be used (show_code). From the
    Settings page itself only: another site's page cannot make the box show codes."""
    refused, _ = await _gate(request, post=True)
    if refused is not None:
        return refused
    t = _t(request)
    if not same_origin(request):
        return _NOT_FOUND
    if not screen_shows_codes():
        return _enter(t)
    # The cap is this button's alone: "open my settings" and the screen's QR after a
    # voiceless setup prove someone is at the box, and are never counted (#558 review).
    now = _clock()
    _show_issued[:] = [at for at in _show_issued if now - at < SHOW_WINDOW_SECS]
    counted = False
    if not (_live is not None and _live.code_usable()):
        if len(_show_issued) >= SHOW_CODES:
            logger.warning(f"settings: {SHOW_CODES} codes from the page's button in "
                           f"{SHOW_WINDOW_SECS:g} s — no new one until the window moves on")
            return _enter(t, t._(SHOW_LIMIT_TEXT), status=429)
        _show_issued.append(now)
        counted = True
    try:
        _, shown = show_code(again=True)
    except pairing.PairingUnavailable as e:
        logger.warning(f"settings: no code to show: {e.reason}")
        if counted:
            _show_issued.remove(now)  # no code was made: its slot back
        shown = False
    if shown:
        logger.info("settings: a code was put on the screen from the Settings page")
    return _enter(t, shown=shown)


@router.get("/settings/trust")
async def trust_steps(request: Request) -> Response:
    """How to trust the box's certificate on each kind of device (pairing's steps), for
    the Settings page to link to: no code needed, nothing spent."""
    refused, _ = await _gate(request, post=False)
    if refused is not None:
        return refused
    if pairing.TRUSTED_CERT:  # nothing to trust: devices already do
        return RedirectResponse(PAGE_PATH, status_code=303, headers=pairing.NO_STORE)
    t = _t(request)
    return _page(t, t._("Settings"), _trust(t))


@router.get("/settings/{code}")
async def landing(code: str, request: Request) -> Response:
    """Unauthenticated: the phone has no session yet; the code is the grant. A GET
    spends nothing."""
    refused, _ = await _gate(request, post=False)
    if refused is not None:
        return refused
    t = _t(request)
    state = _find(code)
    if state == "live" and _live is not None:  # a live code is the holder's own
        return _landing(t, _live.code.code)
    return _used(t) if state == "used" else _expired(t)


@router.post("/settings/{code}")
async def redeem(code: str, request: Request) -> Response:
    refused, _ = await _gate(request, post=True)
    if refused is not None:
        return refused
    t = _t(request)
    return _redeemed(t, _find(code), _expired(t))


# ------------------------------------------------------------------ the phrase

def phrase_heard(text: str, t) -> bool:
    """Is `text` "open my settings", in English or t's language, said as a request of its
    own (wifi_voice.request_heard, which the sleep phrase shares)?"""
    from teaport_brain import wifi_voice
    return wifi_voice.request_heard("settings", text, t)


class SettingsPhrase:
    """ "open my settings", heard by the session's PhraseVoice (wifi_voice.py) while
    nothing else holds the user's words. `screen`: makes the box's screen (display)."""

    def __init__(self, screen=lambda: display.Screen(SCREEN_ID)):
        self._new_screen = screen

    async def heard(self, voice, text: str) -> bool:
        if not phrase_heard(text, voice.t):
            return False
        await self.open(voice)
        return True

    async def open(self, voice, lead: str = "", connect: bool = False) -> str:
        """Show a code (or say how to get there without a screen), and say so; returns
        what happened (OPENED_SHOWN, OPENED_READ_OUT, NOT_OFFLINE, NOT_UNAVAILABLE), which
        the open_settings tool tells the model (the phrase needs none). `lead`: said first,
        in the same breath. `connect`: the code is for connecting the owner's OpenRouter
        account (the end of Wi-Fi setup, wifi_voice, #282): the screen and the voice say
        so (CONNECT_SHOWN_TEXT, CONNECT_SPOKEN_TEXT); where no code can be made, only
        `lead` is said -- the caller checked usable() first."""
        from teaport_brain import wifi_voice
        t = voice.t

        async def say(text: str) -> None:
            await voice.say(f"{lead} {text}".strip() if text else lead)

        on_network = getattr(voice, "box_on_network", None)
        if on_network is not None and not await on_network():
            # Spoken Wi-Fi setup is here and the box is on no network at all: no phone
            # reaches it. (No internet is no reason: the phone needs the home network.)
            logger.info("settings: asked for, but the box is on no network")
            await say("" if connect else t._(OFFLINE_TEXT))
            return NOT_OFFLINE
        from teaport_brain import credit
        credit.MONITOR.poke()  # the owner is at the account (a top-up): read again soon
        if not available():
            logger.warning("settings: no Settings site on this box (TEAPORT_SETTINGS_PORT "
                           "unset) -- run install.sh without --only to set it up")
            await say("" if connect else t._(UNAVAILABLE_TEXT))
            return NOT_UNAVAILABLE
        try:
            offer, shown = show_code(self._new_screen, connect=connect)
        except pairing.PairingUnavailable as e:
            logger.warning(f"settings: no code: {e.reason}")
            await say("" if connect else t._(UNAVAILABLE_TEXT))
            return NOT_UNAVAILABLE
        if shown:
            logger.info("settings: code shown" + (" to connect OpenRouter" if connect else ""))
            await say(t._(CONNECT_SHOWN_TEXT if connect else SHOWN_TEXT))
            return OPENED_SHOWN
        logger.info("settings: no screen draws the code -- reading it out")
        address = (wifi_voice.spoken_address(pairing.FRONTDOOR_HOST, t) + " "
                   + t.p("spell", "slash") + " settings")
        code = wifi_voice.spell(offer.code.lower(), t)
        # The code is the owner's access until used: never in the journal, whatever
        # TEAPORT_LOG_CONVERSATIONS says (pipecat's "Generating TTS [...]", the ledger).
        conversation_log.never_log(code, sep=t.p("spell", ", "),
                                   secs=max(0.0, offer.expires_at - _clock()) + 60)
        await say(t._(CONNECT_SPOKEN_TEXT if connect else SPOKEN_TEXT).format(
            address=address, code=code))
        return OPENED_READ_OUT
