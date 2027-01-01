#
# teaport — the owner accepts the Teaport Engine License at setup (#465), from the run
# user's side: what the setup page (wifi_setup.py, offline) and Settings (config_ui.py,
# online) share -- whether the step is offered, the license's text, accepting it, and the
# words the owner reads about it.
#
# The recording is license_accept.py's, as root, behind its sudoers line: it takes the
# owner's email, makes POST /api/accept itself (or queues it, offline) and records the id
# the license server returns. Then license_link.py, the same way, puts that acceptance on
# the box's appliance key. The run user is the agent's: it may ask, never decide, and it
# never names an acceptance. The email goes to the helper and nowhere else (no log line, no
# answer). Only setup is held up until the owner accepts: the engine runs all the while,
# under the appliance key the box shipped with (#474, the owner's decision 2026-11-28).
# No Pipecat import: the setup unit runs this alone on a box short of memory.
#
from teaport_brain import license_accept, license_link, root_helper
from teaport_brain.i18n import N_

# The root-owned copies the sudoers lines name (packaging/deb/sudoers-sync).
ACCEPT_HELPER = "/usr/lib/teaport/license_accept.py"
LINK_HELPER = "/usr/lib/teaport/license_link.py"
# Each helper's longest path: the wait for the send lock, then a manifest, the text and the
# POST, each to its own limit, and a margin for python's start: a caller that gave up first
# would kill the helper mid-POST.
HELPER_SECS = license_accept.LOCK_SECS + 3 * license_accept.NET_SECS + 15
HELPER_STOP_SECS = 10
PENDING, QUEUED, RECORDED, NOT_OFFERED = (license_accept.PENDING, license_accept.QUEUED,
                                          license_accept.RECORDED, license_accept.NOT_OFFERED)
# Why an acceptance did not happen, beyond the helper's codes: the box was not ticked; a
# business owner did not confirm they may accept the terms for the company.
UNTICKED, UNAUTHORIZED = "unticked", "unauthorized"

# What the owner reads, in their language (say()).
TEXT = {
    "title": N_("Read the license"),
    "intro": N_("Teaport's speech engine comes with the Teaport Engine License. Read it, "
                "then accept it to finish setting up Teaport."),
    "email": N_("Your email address"),
    "email_note": N_("Teaspoon AI records who accepted the license, with this address."),
    # What the owner uses the box for (license_accept.OWNER_USES): recorded with the
    # acceptance, never with a license id.
    "use": N_("What will you use Teaport for?"),
    "use_personal": N_("Personal use"),
    "use_business": N_("A business"),
    "tick": N_("I have read the Teaport Engine License and I accept it."),
    # With the Teaport Commercial License Terms (the manifest's engine.terms): both documents
    # shown, one box to tick for both (the owner's decision, 2026-12-29).
    "title_terms": N_("Read the license and terms"),
    "intro_terms": N_("Teaport comes with the Teaport Engine License and the Teaport Commercial "
                      "License Terms. Read both, then accept them to finish setting up Teaport."),
    "doc_license": N_("Teaport Engine License"),
    "doc_terms": N_("Teaport Commercial License Terms"),
    "refund": N_("If you don't want to accept them, you can return a Teaport you bought from "
                 "Teaspoon AI within 21 days after delivery for a full refund."),
    "tick_terms": N_("I accept the Teaport Engine License and the Commercial License Terms."),
    # A business owner's acceptance of the terms names the company and who accepts for it.
    "business_intro": N_("For a business, Teaspoon AI records the company and who accepted the "
                         "terms for it."),
    "organization": N_("Company name"),
    "signer_name": N_("Your name"),
    "signer_role": N_("Your role"),
    "authorized": N_("I'm authorized to accept these terms for this company."),
    "accept": N_("I accept"),
    "accepting": N_("Recording your acceptance…"),
    "recorded": N_("Thank you. Your acceptance of the license is recorded."),
    "queued": N_("Thank you. Teaport records your acceptance with Teaspoon AI once it's online."),
    # The setup page, offline, on a box that has no copy of the license yet.
    # Setup finishes only once it is accepted (license_link.py), so the line says so.
    "later": N_("To finish setting up Teaport, read and accept the Teaport Engine License in "
                "Settings once Teaport is online."),
    # The acceptance on the box, its email masked (license_accept.mask), while it may still be
    # replaced: an agent could have accepted first (license_accept.py's module comment).
    "accepted_as": N_("The license is accepted as {email}."),
    "not_you": N_("Not you? Read the license and accept it again with your own email address."),
    "again": N_("Accept again"),
    # The box's secret no longer links its key (license_link.LOST): someone linked it with a
    # copy; support gives the owner a recovery code.
    "link_lost": N_("This Teaport's license link was lost: its license key was linked with a copy "
                    "of the Teaport's secret. Contact Teaspoon AI support to get it back."),
    # A secret that never linked, refused, its cause unknown (license_link.CAUSE_UNKNOWN):
    # neutral words, the cause is support's to find.
    "link_failed": N_("This Teaport's license link failed. Contact Teaspoon AI support."),
    # Settings' login card while the license waits (the login comes after it, as on the page).
    "login_first": N_("Accept the license first, then create your login."),
}
WHY = {
    UNTICKED: N_("Tick the box to accept the license."),
    UNAUTHORIZED: N_("Tick the box to confirm you're authorized to accept the terms for this "
                     "company."),
    license_accept.BUSINESS: N_("Enter the company's name, your name and your role."),
    license_accept.EMAIL_BAD: N_("Enter your email address."),
    license_accept.ACCEPTED: N_("The license is already accepted on this Teaport."),
    license_accept.NOT_OFFERED: N_("Accepting the license isn't available on this Teaport."),
    license_accept.CHANGED: N_("The license changed while you were reading it. Read it again."),
    license_accept.UNAVAILABLE: N_("Teaport can't show the license right now. Try again "
                                   "once it's online."),
    license_accept.DROPPED: N_("Teaspoon AI didn't take this acceptance. Read the license "
                               "again and accept it."),
    license_accept.FAILED: N_("Teaport couldn't record your acceptance. Try again."),
    license_accept.USE: N_("Choose whether Teaport is for personal use or for a business."),
    license_accept.BUSY: N_("Teaport is busy recording an acceptance. Try again in a moment."),
    license_accept.REFUSED: N_("Teaport couldn't record your acceptance. Try again."),
}


def say(t, msgid: str, **fill) -> str:
    """`msgid` (one of TEXT's or WHY's) in t's language, its placeholders ({email}) filled in."""
    text = t._(msgid)
    return text.format(**fill) if fill else text


def sudo_helper(helper: str, verb: str, req: dict) -> dict:
    return root_helper.call(helper, verb, req, timeout=HELPER_SECS,
                            stop_secs=HELPER_STOP_SECS, name="the license helper")


class License:
    """The owner's acceptance. `accept_helper` and `link_helper` (verb, req) -> reply are
    injectable; given `box` (and `link_box`, tests), the requests run in-process through
    the helpers' handle()."""

    def __init__(self, accept_helper=None, link_helper=None, box=None, link_box=None):
        if accept_helper is None:
            accept_helper = (self._in_process(license_accept, box) if box is not None
                             else lambda verb, req: sudo_helper(ACCEPT_HELPER, verb, req))
        if link_helper is None:
            link_helper = (self._in_process(license_link, link_box) if link_box is not None
                           else lambda verb, req: sudo_helper(LINK_HELPER, verb, req))
        self._accept, self._link = accept_helper, link_helper

    @staticmethod
    def _in_process(module, box):
        def call(verb: str, req: dict) -> dict:
            try:
                return module.handle(box, verb, req)
            except module.Refused as e:
                return {"ok": False, "err": str(e), "why": e.why}
        return call

    def state(self) -> str:
        """PENDING, QUEUED, RECORDED or NOT_OFFERED. A helper that cannot answer (no sudoers
        line, an install without it) offers nothing: the step is only shown when it can work."""
        state = self._accept("status", {}).get("state")
        return state if state in (PENDING, QUEUED, RECORDED) else NOT_OFFERED

    def pending(self) -> bool:
        return self.state() == PENDING

    def accepted(self) -> dict | None:
        """{email: masked, replaceable} of the acceptance on the box, while setup is
        unfinished (queued or recorded); None for none, or a helper that cannot answer."""
        r = self._accept("status", {})
        if r.get("state") not in (QUEUED, RECORDED) or not isinstance(r.get("email"), str):
            return None
        return {"email": r["email"], "replaceable": r.get("replaceable") is True}

    def text(self) -> dict | None:
        """{version, sha256, text, terms} of the license to accept now, or None (no copy on
        the box and no way to fetch one, or nothing offered). `terms`: the Teaport Commercial
        License Terms shown and accepted with it ({version, sha256, text}), or None for a
        release that names none."""
        r = self._accept("text", {})
        if not (isinstance(r.get("text"), str) and isinstance(r.get("sha256"), str)):
            return None
        t = r.get("terms")
        if t is not None and not (isinstance(t, dict) and isinstance(t.get("text"), str)
                                  and isinstance(t.get("sha256"), str)):
            return None   # terms it names but cannot say: no step that shows the license alone
        terms = {"version": t.get("version"), "sha256": t["sha256"], "text": t["text"]} if t else None
        return {"version": r.get("version"), "sha256": r["sha256"], "text": r["text"], "terms": terms}

    def accept(self, email: str, sha256: str, ticked: bool, owner_use: str | None = None,
               replace: bool = False, terms_sha256: str | None = None,
               business: dict | None = None, authorized: bool = False) -> tuple[bool, str]:
        """(True, QUEUED or RECORDED) once the acceptance is on the box, else (False, a WHY
        code). `owner_use`: personal or business, as the owner chose. `replace`: in place of
        the one on the box ("Not you? Accept again", while the
        helper says it may). `terms_sha256`: the Commercial License Terms shown with the
        license, accepted with it (None: the page showed none); with them, a business owner's
        `business` ({organization, signer_name, signer_role}) and `authorized`, their tick that
        they may accept the terms for the company. Recorded: linked to the box's key at once
        (link(); a link that fails is retried by the timer, and never undoes the acceptance)."""
        if not ticked:
            return False, UNTICKED
        if not license_accept.valid_email(email):
            return False, license_accept.EMAIL_BAD
        if owner_use not in license_accept.OWNER_USES:
            return False, license_accept.USE
        req = {"email": email.strip(), "eula_sha256": sha256, "owner_use": owner_use,
               "replace": replace is True}
        if terms_sha256:
            req["terms_sha256"] = terms_sha256
            if owner_use == "business":
                business = business or {}
                if not all(license_accept.valid_field(business.get(k), limit)
                           for k, limit in license_accept.BUSINESS_FIELDS.items()):
                    return False, license_accept.BUSINESS
                if authorized is not True:
                    return False, UNAUTHORIZED
                req.update({k: business[k] for k in license_accept.BUSINESS_FIELDS})
        r = self._accept("accept", req)
        if r.get("ok") is True and r.get("state") in (QUEUED, RECORDED):
            if r["state"] == RECORDED:
                self.link()
            return True, r["state"]
        why = r.get("why")
        return False, why if why in WHY else license_accept.FAILED

    def link_lost(self) -> str | None:
        """The box's secret no longer links its key (license_link.LOST): the TEXT that says
        why ("link_lost", or "link_failed" for a secret that never linked, cause unknown)."""
        r = self._link("status", {})
        if r.get("state") != license_link.LOST:
            return None
        return "link_failed" if r.get("why") == license_link.CAUSE_UNKNOWN else "link_lost"

    def link(self) -> bool:
        """The recorded acceptance on the box's key, through the link helper: whether it is."""
        return self._link("link", {}).get("linked") is True
