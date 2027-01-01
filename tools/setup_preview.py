#!/usr/bin/env python3
#
# teaport — a preview of the first-time setup page, on this machine (dev only).
#
# The setup page is served by a box on its own setup network (wifi_setup.py), which a
# desk has none of. This serves the SAME page -- wifi_setup's real handler, render
# functions, form checks, voice clips and fonts -- on 127.0.0.1, with a made-up box behind
# it: a list of networks, a license to accept, a login to create, a join that works or
# fails as asked. Nothing here is on a box, and nothing a box runs imports this.
#
#   uv run --project brain python tools/setup_preview.py          (from the repo's root)
#   then open  http://127.0.0.1:8765/_preview   (the switches, beside a phone-sized frame)
#        or    http://127.0.0.1:8765/           (the page alone: any phone-sized window)
#
# What is real: everything the phone sees and everything /connect answers (Setup.handler:
# the page, its steps, the refusals and the step each comes back on, the joining page).
# What is made up: the box. No NetworkManager, no root helper, no engine, no display, no
# status file, nothing sent anywhere:
#   - Setup is built with no NM and no status (as the tests build it) and its run loop
#     (Setup.run: the access point, the joins) is never started; a few lines here stand in
#     for it (Box._join): a join "fails" when the Wi-Fi password is WRONG_PASSWORD, else
#     "works".
#   - the license and login helpers are functions in this file (owner_license.License and
#     owner_login.Login take one), so the real checks run and nothing is recorded or made.
#     The license text is a PLACEHOLDER of about the real one's length: the license is not
#     in this repository (a box gets it from the license server). So are the Commercial
#     License Terms beside it (the "terms" switch). --license-file and --terms-file show
#     real texts instead, read from this machine.
#   - HOME is a temporary directory for the length of the run, set before teaport_brain is
#     imported: the settings, key file and state markers the page reads are that
#     directory's, never this machine's. The starter credit is a made-up key and its
#     marker there, read by the page's own rule (wifi_setup.on_starter_credit).
#
import argparse
import hashlib
import json
import html
import os
import sys
import tempfile
import threading
import time
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "brain"))

# Before any teaport_brain import: its settings read the environment, and its files are
# under HOME. An OpenRouter endpoint and a Settings site, as a factory box has.
_HOME = tempfile.TemporaryDirectory(prefix="teaport-setup-preview-")
os.environ["HOME"] = _HOME.name
for _name in [n for n in os.environ if n.startswith(("TEAPORT_", "LLM_", "TTS_", "ENGINE_", "WIFI_SETUP_"))]:
    del os.environ[_name]
os.environ["LLM_BASE_URL"] = "https://openrouter.ai/api/v1"
os.environ["TEAPORT_FRONTDOOR_HOST"] = "teaport-a1b2.local"
os.environ["TEAPORT_SETTINGS_PORT"] = "443"

from teaport_brain import ai_account, credit, i18n, license_accept, login_apply  # noqa: E402
from teaport_brain import owner_license, owner_login, wifi  # noqa: E402
from teaport_brain import wifi_setup as ws  # noqa: E402
from teaport_brain.settings import state_dir, write_secret  # noqa: E402

PORT = 8765
# The Wi-Fi password that makes the made-up join fail (any other works).
WRONG_PASSWORD = "wrong-password"
JOIN_SECS = 2.0

NETWORKS = [
    {"ssid": "Home-5G", "signal": 92, "open": False},
    {"ssid": "Home", "signal": 81, "open": False},
    {"ssid": "NETGEAR-Guest", "signal": 64, "open": True},
    {"ssid": "The Promised LAN of Milk and Honey 5", "signal": 58, "open": False},
    {"ssid": "カフェ WiFi ゲスト", "signal": 47, "open": False},
    {"ssid": "مقهى النخيل", "signal": 41, "open": True},
    {"ssid": "DIRECT-Printer-Example", "signal": 33, "open": False},
    {"ssid": "Neighbor-2G", "signal": 21, "open": False},
]


def placeholder_license(size: int = 28_000) -> str:
    """A stand-in for the license, of about the real one's length and shape (numbered
    sections, long paragraphs), saying on every section that it is not the license."""
    mark = "PLACEHOLDER — NOT THE TEAPORT ENGINE LICENSE"
    lines = [mark, "", "This text stands in for the Teaport Engine License in the setup-page "
             "preview (tools/setup_preview.py). The license itself is not in this repository: "
             "a box shows the copy it got from the license server. Nothing below is a term of "
             "any agreement, and accepting it here records nothing.", ""]
    filler = ("This paragraph is filler of a realistic length, so the step can be judged with "
              "a text as long as the real one: how the panel scrolls, how long the page "
              "takes to draw, where the email field and the box to tick end up. A real "
              "section here would set out one part of the agreement in full sentences, with "
              "defined terms, cross-references such as Section {a}.{b}, and the occasional "
              "long compound word or address like https://example.invalid/placeholder/{a}/{b} "
              "that has to wrap inside a narrow phone.")
    n = 0
    while len("\n".join(lines)) < size:
        n += 1
        lines += [f"{n}. PLACEHOLDER SECTION {n} (not a term of any license)", ""]
        for b in (1, 2, 3):
            lines += [f"{n}.{b}  " + filler.format(a=n, b=b), ""]
    return "\n".join(lines).rstrip() + "\n\n" + mark + "\n"


def _doc(text: str, version: str = "preview") -> dict:
    return {"version": version, "sha256": hashlib.sha256(text.encode()).hexdigest(), "text": text}


LICENSE_TEXT = placeholder_license()
LICENSE = _doc(LICENSE_TEXT)
# The Teaport Commercial License Terms beside it (the "terms" switch): a placeholder too, or
# the file --terms-file names (main()).
TERMS = _doc(placeholder_license(9_000).replace("TEAPORT ENGINE LICENSE", "TEAPORT COMMERCIAL LICENSE TERMS"))

# The switches: name -> (its choices, the first the default; what it is).
SWITCHES = {
    "license": (("pending", "accepted", "replace", "later"),
                "the license step: to accept (a new box) · accepted, no step · accepted by "
                "someone, \"Not you?\" · no copy on the box, comes later in Settings"),
    "terms": (("shown", "none"), "the Commercial License Terms: shown beside the license, one "
              "tick for both (a release that names them) · the license alone (a release from before)"),
    "login": (("pending", "none"), "the login step: to create (a box marked for it) · no step"),
    "credit": (("starter", "none"),
               "the AI account: the box is on its starter credit (no key field) · it has none "
               "(the optional key step shows)"),
    "voice": (("unset", "set"), "the voice step: the box has no voice yet · it has one (no step)"),
    "networks": (("some", "nothing"), "the scan: eight networks · none in range"),
}
DEFAULTS = {name: choices[0] for name, (choices, _) in SWITCHES.items()}


class Box:
    """One made-up box in one state (SWITCHES), and the real Setup serving its page."""

    def __init__(self, state: dict, port: int):
        self.state = {**DEFAULTS, **{k: v for k, v in state.items()
                                     if k in SWITCHES and v in SWITCHES[k][0]}}
        self.log: list[str] = []      # what the box would do, for the preview's panel
        self.connected = ""           # the network a made-up join reached
        self.alive = True
        s = self.state
        # The made-up helpers' state.
        self.license_state = {"pending": "pending", "later": "pending",
                              "replace": "queued"}.get(s["license"], "none")
        self.license_email = "o***r@example.com" if s["license"] == "replace" else None
        self.login_state = "pending" if s["login"] == "pending" else "none"
        # The files the page reads, in this run's HOME.
        self.dir = tempfile.mkdtemp(dir=_HOME.name, prefix="box-")
        brain_env = os.path.join(self.dir, "brain.env")
        with open(brain_env, "w", encoding="utf-8") as f:
            f.write("TTS_VOICE=af_heart\n" if s["voice"] == "set" else "")
        local_audio = os.path.join(self.dir, "local-audio.env")
        open(local_audio, "w", encoding="utf-8").close()
        self._starter_files(s["credit"] == "starter")
        base_url = os.environ["LLM_BASE_URL"]
        self.setup = setup = ws.Setup(
            nm=None, status=None, port=port, bind="127.0.0.1",
            account=base_url if ai_account.is_openrouter(base_url) else None,
            login=owner_login.Login(helper=self._login_helper),
            license=owner_license.License(accept_helper=self._license_helper,
                                          link_helper=lambda verb, req: {"state": "unlinked"}),
            starter=ws.on_starter_credit())
        setup.names = lambda: {"127.0.0.1", "localhost"}
        setup.address = f"127.0.0.1:{port}"   # where a request under another name is sent
        setup.brain_env, setup.local_audio_env = brain_env, local_audio
        setup.networks = [] if s["networks"] == "nothing" else [dict(n) for n in NETWORKS]
        # As Setup._run asks, as a run begins.
        lic = setup.license
        setup.login_offered = setup.login.pending()
        setup.license_offered = lic.pending()
        accepted = lic.accepted() if not setup.license_offered else None
        setup.license_accepted = accepted if accepted and accepted["replaceable"] else None
        setup.license_doc = (lic.text() if setup.license_offered or setup.license_accepted else None)
        threading.Thread(target=self._join, daemon=True, name="made-up-join").start()

    @staticmethod
    def _starter_files(starter: bool) -> None:
        """A made-up key in the key file, and its marker (credit.MARKER) on a box with its
        starter credit: what wifi_setup.on_starter_credit reads."""
        key = "sk-or-v1-preview-not-a-key"
        write_secret(ai_account.key_path(), key)
        marker = os.path.join(state_dir(), credit.MARKER)
        os.makedirs(os.path.dirname(marker), mode=0o700, exist_ok=True)
        if starter:
            with open(marker, "w", encoding="utf-8") as f:
                f.write(credit.key_hash(key) + "\n")
        elif os.path.exists(marker):
            os.unlink(marker)

    # -- the made-up helpers (the real ones run as root on a box)
    def _license_helper(self, verb: str, req: dict) -> dict:
        if verb == "status":
            return {"state": self.license_state, "email": self.license_email, "replaceable": True}
        terms = self.state["terms"] == "shown"
        if verb == "text":
            if self.state["license"] == "later":
                return {}
            return {**LICENSE, "terms": dict(TERMS) if terms else None}
        if verb == "accept":
            if req.get("eula_sha256") != LICENSE["sha256"]:
                return {"ok": False, "why": license_accept.CHANGED}
            if req.get("terms_sha256") != (TERMS["sha256"] if terms else None):
                return {"ok": False, "why": license_accept.CHANGED}
            business = {k: req.get(k) for k in license_accept.BUSINESS_FIELDS}
            if terms and req.get("owner_use") == "business" and not all(
                    license_accept.valid_field(business[k], n) for k, n in license_accept.BUSINESS_FIELDS.items()):
                return {"ok": False, "why": license_accept.BUSINESS}
            self.license_state = "queued"
            self.license_email = license_accept.mask(req.get("email")) or "?"
            who = (f", for {business['organization']!r} by {business['signer_name']!r} ({business['signer_role']!r})"
                   if terms and req.get("owner_use") == "business" else "")
            self.log.append(f"license{' and terms' if terms else ''}: acceptance queued for {self.license_email} "
                            f"({req.get('owner_use')}{who}); a box sends it once online")
            return {"ok": True, "state": "queued"}
        return {"ok": False}

    def _login_helper(self, verb: str, req: dict) -> dict:
        if verb == "status":
            return {"state": self.login_state}
        if verb == "create":
            try:   # the root helper's own rule
                login_apply.check_password(req["password"].reveal())
            except login_apply.Refused as e:
                return {"ok": False, "why": e.why}
            self.login_state = "created"
            self.log.append("login: created for user teaport (the password is not kept here)")
            return {"ok": True}
        return {"ok": False}

    # -- the made-up join (Setup._run's part, without a radio)
    def _join(self) -> None:
        setup = self.setup
        while self.alive:
            if not setup.wake.wait(0.2):
                continue
            target, password, hidden = setup.request
            self.log.append(f"join: asked for {target!r}" + (" (hidden)" if hidden else "")
                            + (f", voice {setup.voice_pick}" if setup.voice_pick else "")
                            + (f", time zone {setup.tz}" if setup.tz else "")
                            + (", with an AI key" if setup.key else ""))
            time.sleep(JOIN_SECS)
            if password == WRONG_PASSWORD:
                setup.failure = (target, wifi.WHY[wifi.wifi_apply.BAD_PASSWORD])
                self.log.append("join: failed; the setup network is back, the page says why")
                setup.request = None
                setup.wake.clear()
                continue
            self.connected = target
            self.log.append(f"join: connected to {target!r}; the setup network is gone, the "
                            "box says so out loud, and a phone sees no more pages")
            return


PANEL = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Teaport setup page — preview</title><style>
:root{color-scheme:light dark}
body{margin:0;font:14px/1.5 system-ui,sans-serif;display:flex;flex-wrap:wrap;gap:24px;padding:20px;
background:Canvas;color:CanvasText}
.panel{flex:1 1 340px;max-width:520px}.phone{flex:none}
h1{font-size:18px;margin:0 0 4px}h2{font-size:14px;margin:20px 0 6px}
p,li{margin:0 0 8px}small,.dim{opacity:.7}
fieldset{border:1px solid color-mix(in srgb,CanvasText 25%,transparent);border-radius:8px;margin:0 0 10px;padding:8px 12px}
legend{font-weight:600}label{margin-right:12px;white-space:nowrap}
button,select{font:inherit;padding:6px 10px;margin:0 6px 6px 0}
iframe{display:block;border:1px solid color-mix(in srgb,CanvasText 35%,transparent);border-radius:18px;background:#fff;overflow:hidden}
pre{white-space:pre-wrap;font:12px/1.5 ui-monospace,monospace;padding:8px 10px;border-radius:8px;
background:color-mix(in srgb,CanvasText 8%,transparent);min-height:3em}
code{font:12px ui-monospace,monospace}
</style></head><body>
<div class="panel">
<h1>Teaport setup page — preview</h1>
<p class="dim">The frame shows the real page (wifi_setup.py) served for a made-up box. Nothing here
touches this machine's network, and nothing is sent anywhere. The license text is a placeholder.</p>
<form method="get" action="/_preview/box" id="box">
__SWITCHES__
<p><label>Language <select name="lang">__LANGS__</select></label>
<label>Frame <select name="w"><option value="390x844"__W390__>390 × 844</option>
<option value="320x568"__W320__>320 × 568</option><option value="430x932"__W430__>430 × 932</option></select></label></p>
<p><button type="submit">Start a fresh box in this state</button></p>
</form>
<h2>What the server refuses (each on a fresh box in this state, posted straight to /connect, past the page's own checks)</h2>
<p>__CASES__</p>
<p class="dim">On the page itself: a Wi-Fi password of <code>__WRONG__</code> makes the join fail
(the frame then reloads, as a phone does when the setup network comes back); any other joins.
To see the page without script, turn JavaScript off in the browser and open
<a href="/" target="_blank">the page alone</a>. Light and dark follow this machine's setting
(or DevTools &rarr; Rendering &rarr; prefers-color-scheme).</p>
<h2>What the made-up box did</h2>
<pre id="log">…</pre>
</div>
<div class="phone"><iframe name="phone" id="phone" src="/?lang=__LANG__" width="__W__" height="__H__"
title="The setup page"></iframe>
<p class="dim" style="text-align:center;margin-top:8px"><a href="/?lang=__LANG__" target="_blank">open the page alone</a></p></div>
<script>
var phone=document.getElementById('phone'),seen=0;
function poll(){var x=new XMLHttpRequest();x.open('GET','/_preview/log');x.onload=function(){
var r=JSON.parse(x.responseText);document.getElementById('log').textContent=r.log.join('\\n')||'(nothing yet)';
if(r.failures<seen)seen=r.failures;
if(r.failures>seen){seen=r.failures;phone.src='/?lang=__LANG__&r='+Date.now()}};x.send()}
setInterval(poll,700);poll();
</script></body></html>"""

# The posts the panel's buttons make to /connect, past the page's own checks: (label,
# fields). The license and login fields a state does not have are simply ignored by the
# server, as on a box.
GOOD_LOGIN = "correct horse battery"


def cases() -> list[tuple[str, dict]]:
    ok_license = {"eula_email": "owner@example.com", "eula_accept": "yes", "eula_use": "personal",
                  "eula_sha256": LICENSE["sha256"], "terms_sha256": TERMS["sha256"]}
    business = {**ok_license, "eula_use": "business", "eula_organization": "Acme Widgets",
                "eula_signer_name": "Ada Rossi", "eula_signer_role": "Director", "eula_authorized": "yes"}
    ok_login = {"login_password": GOOD_LOGIN, "login_again": GOOD_LOGIN}
    ok_wifi = {"ssid": "Home-5G", "password": "homepass1"}
    return [
        ("No network picked", {"ssid": "", "other": "", **ok_license, **ok_login}),
        ("Wi-Fi password too short", {"ssid": "Home-5G", "password": "short", **ok_license, **ok_login}),
        ("License: box not ticked", {**ok_wifi, **{**ok_license, "eula_accept": ""}, **ok_login}),
        ("License: no email", {**ok_wifi, **{**ok_license, "eula_email": ""}, **ok_login}),
        ("License: use not chosen", {**ok_wifi, **{**ok_license, "eula_use": ""}, **ok_login}),
        ("Terms: business without a role", {**ok_wifi, **{**business, "eula_signer_role": ""}, **ok_login}),
        ("Terms: business not authorized", {**ok_wifi, **{**business, "eula_authorized": ""}, **ok_login}),
        ("Terms: business, all right: joins", {**ok_wifi, **business, **ok_login}),
        ("Login: passwords differ", {**ok_wifi, **ok_license, "login_password": GOOD_LOGIN,
                                     "login_again": GOOD_LOGIN + "!"}),
        ("Login: password too short", {**ok_wifi, **ok_license, "login_password": "short-one",
                                       "login_again": "short-one"}),
        ("Join fails: wrong Wi-Fi password", {"ssid": "Home-5G", "password": WRONG_PASSWORD,
                                              **ok_license, **ok_login}),
        ("Everything right: joins", {**ok_wifi, **ok_license, **ok_login}),
    ]


class Preview:
    """The server: the real page's handler for the box of the moment, and /_preview."""

    def __init__(self, port: int):
        self.port = port
        self.lang, self.frame = "en", "390x844"
        self.lock = threading.Lock()
        self.box = Box({}, port)
        self.server = ws._Server(("127.0.0.1", port), self._handler())

    def fresh(self, state: dict) -> None:
        with self.lock:
            self.box.alive = False
            self.box = Box(state, self.port)
            self.server.RequestHandlerClass = self._handler()

    def panel(self) -> str:
        state = self.box.state
        switches = "".join(
            f'<fieldset><legend>{name}</legend>'
            + "".join(f'<label><input type="radio" name="{name}" value="{c}"'
                      f'{" checked" if state[name] == c else ""}> {c}</label>' for c in choices)
            + f'<br><small>{html.escape(what)}</small></fieldset>'
            for name, (choices, what) in SWITCHES.items())
        langs = "".join(f'<option value="{code}"{" selected" if code == self.lang else ""}>'
                        f'{html.escape(name)} ({code})</option>'
                        for code, name in i18n.ENDONYMS.items() if i18n.chosen(code))
        posts = "".join(
            f'<form method="get" action="/_preview/case" target="phone" style="display:inline">'
            f'<input type="hidden" name="i" value="{i}">'
            f'<button type="submit">{html.escape(label)}</button></form>'
            for i, (label, _) in enumerate(cases()))
        w, h = self.frame.split("x")
        out = PANEL
        for mark, text in (("__SWITCHES__", switches), ("__LANGS__", langs), ("__CASES__", posts),
                           ("__WRONG__", WRONG_PASSWORD), ("__LANG__", self.lang),
                           ("__W__", w), ("__H__", h),
                           ("__W390__", " selected" if w == "390" else ""),
                           ("__W320__", " selected" if w == "320" else ""),
                           ("__W430__", " selected" if w == "430" else "")):
            out = out.replace(mark, text)
        return out

    def case(self, i: int) -> str:
        """One of cases(), for the frame: a fresh box in the same state, then the post, made
        by a page that sends itself (so the answer is the real /connect's, in the frame)."""
        label, fields = cases()[i]
        self.fresh(self.box.state)
        return ('<!doctype html><meta charset="utf-8"><title>preview</title>'
                f'<body onload="document.forms[0].submit()"><form method="post" action="/connect?lang={self.lang}">'
                + "".join(f'<input type="hidden" name="{k}" value="{html.escape(v, quote=True)}">'
                          for k, v in fields.items())
                + f'<noscript><button type="submit">{html.escape(label)}</button></noscript></form>')

    def gone(self, t: i18n.T) -> str:
        """In the page's place once a made-up join worked: a box serves nothing by then."""
        box = self.box
        return ('<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                '<title>preview</title><body style="font:16px/1.5 system-ui,sans-serif;padding:24px;max-width:28rem;margin:auto">'
                f'<p><strong>Preview only.</strong> The made-up box joined <bdi>{html.escape(box.connected)}</bdi>. '
                'A real box has left its setup network by now, so a phone sees no page here: the box '
                'says out loud that it is connected, and how to talk to it.</p>'
                '<p><a href="/_preview" target="_top">Back to the preview\'s switches</a> · '
                f'<a href="/_preview/box?{urllib.parse.urlencode(box.state)}&amp;lang={t.lang}" target="_top">'
                'start the same box again</a></p>')

    def _handler(self):
        preview, real = self, self.box.setup.handler()

        class Handler(real):
            def do_GET(self):
                url = urllib.parse.urlsplit(self.path)
                query = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
                if url.path == "/_preview":
                    return self._send(200, preview.panel())
                if url.path == "/_preview/box":
                    preview.lang = (i18n.chosen(query.get("lang")) or i18n.get("en")).lang
                    if query.get("w") in ("390x844", "320x568", "430x932"):
                        preview.frame = query["w"]
                    preview.fresh(query)
                    return self._send(302, "", extra=[("Location", "/_preview")])
                if url.path == "/_preview/case" and query.get("i", "").isdigit() and int(query["i"]) < len(cases()):
                    return self._send(200, preview.case(int(query["i"])))
                if url.path == "/_preview/log":
                    box = preview.box
                    return self._send(200, json.dumps(
                        {"log": box.log, "failures": sum("join: failed" in x for x in box.log)}),
                        ctype="application/json")
                if preview.box.connected and not url.path.startswith(("/voice/", "/font/")):
                    return self._send(200, preview.gone(self._t()[0]))
                return super().do_GET()

        return Handler


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Preview teaport's setup page on this machine (dev only).")
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--license-file", help="show this file as the license instead of the placeholder")
    ap.add_argument("--terms-file", help="show this file as the Commercial License Terms instead of the placeholder")
    args = ap.parse_args(argv)
    global LICENSE, TERMS
    if args.license_file:
        LICENSE = _doc(open(args.license_file, encoding="utf-8").read())
    if args.terms_file:
        TERMS = _doc(open(args.terms_file, encoding="utf-8").read())
    preview = Preview(args.port)
    print(f"the setup page, for a made-up box:  http://127.0.0.1:{args.port}/\n"
          f"the switches, beside a phone frame: http://127.0.0.1:{args.port}/_preview\n"
          f"(Ctrl-C to stop; on the page, the Wi-Fi password {WRONG_PASSWORD!r} makes the join fail)",
          flush=True)
    try:
        preview.server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        preview.server.server_close()
        _HOME.cleanup()
    return 0


if __name__ == "__main__":
    sys.exit(main())
