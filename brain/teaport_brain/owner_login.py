#
# teaport — the owner's login (#421), from the run user's side: what the setup page
# (wifi_setup.py, offline) and Settings (config_ui.py, online) share -- whether a login is
# pending, creating it, and the words the owner reads about it -- and, once it exists,
# changing its password from Settings with the current one (#508).
#
# The creating is login_apply.py's, as root, behind its sudoers line, and only once, on a
# box that provisioning marked (see there, and its known window). The run user is the
# agent's: it may ask, never decide. The password goes to the helper on stdin and nowhere
# else -- not into a log line, the status file, an error or an answer -- so this module
# logs nothing and its results carry codes, never the request. From the form or the API
# body to the helper's stdin it travels as a root_helper.Secret, whose repr hides it from
# a traceback that prints variables. No Pipecat import: the setup unit runs this alone on
# a box short of memory.
#
from typing import cast

from teaport_brain import login_apply, root_helper
from teaport_brain.i18n import N_
from teaport_brain.root_helper import Secret  # noqa: F401 -- the callers' wrapper

# The root-owned copy the sudoers line names (packaging/deb/sudoers-sync).
HELPER = "/usr/lib/teaport/login_apply.py"
# A create's longest path: login_apply.MAX_TOOL_CALLS account-tool calls, each to the
# helper's own limit, and a margin for the rest (python's start, the lock, the fork, a
# change's wait after a wrong current password).
HELPER_SECS = login_apply.MAX_TOOL_CALLS * login_apply.TOOL_SECS + 30
# The helper never stops part-way (it blocks the stop signals): how long a stopped caller
# waits for it to finish before it gives up on it (the create goes on regardless).
HELPER_STOP_SECS = 30
USERNAME = login_apply.USERNAME
MIN_PASSWORD = login_apply.MIN_PASSWORD
PENDING, CREATED, NOT_OFFERED = login_apply.PENDING, login_apply.CREATED, login_apply.NOT_OFFERED
EXISTS, BUSY, GROUP, HOME = login_apply.EXISTS, login_apply.BUSY, login_apply.GROUP, login_apply.HOME
WRONG, LOCKED = login_apply.WRONG, login_apply.LOCKED
# Why a create did not happen, beyond the helper's codes: the two passwords differ.
MISMATCH = "mismatch"
# The reasons that are the system's, not the password's: retyping cannot fix them.
SYSTEM = (login_apply.FAILED, login_apply.REFUSED, login_apply.GROUP, login_apply.HOME)

# What the owner reads, in their language (say()). {username} and {count} are filled in.
TEXT = {
    "title": N_("Create your login"),
    "intro": N_("You'll use this to sign in to Teaport from a computer. Your username is "
                "{username}."),
    "password": N_("Choose a password"),
    "again": N_("Type it again"),
    "username": N_("Username"),
    "rule": N_("Use at least {count} characters."),
    # The setup page (#508): opened in a phone's setup window (its captive sheet), a
    # password the phone suggests there may be saved nowhere, and nobody can read it back.
    "save": N_("Save this password now: write it down, or keep it in a password manager. "
               "A password your phone suggests on this page may not be saved."),
    "create": N_("Create login"),
    "creating": N_("Creating your login…"),
    "created": N_("Your login is ready. Sign in as {username} with the password you chose."),
    # The setup page, after a create failed for a reason the owner cannot fix (SYSTEM):
    # the step may be skipped for the rest of that run, so nobody is kept offline by it.
    "skip": N_("Teaport couldn't create your login. You can connect now and create it "
               "later in Settings."),
}
WHY = {
    MISMATCH: N_("The two passwords don't match."),
    login_apply.SHORT: N_("Your password needs at least {count} characters."),
    login_apply.LONG: N_("That password is too long."),
    login_apply.CHARACTER: N_("Your password can't contain invisible or control characters."),
    login_apply.EXISTS: N_("This Teaport already has a login."),
    login_apply.NOT_OFFERED: N_("Creating a login isn't available on this Teaport."),
    login_apply.FAILED: N_("Teaport couldn't create your login. Try again."),
    # Another create is under way (a second tap, Settings and the setup page at once): not
    # a failure, so said as the progress it is.
    BUSY: TEXT["creating"],
    login_apply.REFUSED: N_("Teaport couldn't create your login. Try again."),
    # A `teaport` group already there (useradd cannot make the login's own): nothing the
    # owner can fix; the helper's refusal says which, for the log.
    GROUP: N_("Teaport couldn't create your login. Try again."),
    # A /home/teaport with no account behind it: the same (status hides the step).
    HOME: N_("Teaport couldn't create your login. Try again."),
}

# The "Your login" card in Settings, once the login exists (#508): its password changed,
# given the current one.
CHANGE_TEXT = {
    "title": N_("Your login"),
    "intro": N_("You sign in to Teaport from a computer as {username}, and use the same "
                "password for admin commands. To change it, type your current password "
                "and a new one."),
    "username": TEXT["username"],
    "current": N_("Current password"),
    "password": N_("New password"),
    "again": N_("Type the new password again"),
    "rule": TEXT["rule"],
    "change": N_("Change password"),
    "changing": N_("Changing your password…"),
    "changed": N_("Your password is changed. Sign in as {username} with the new one."),
}
CHANGE_WHY = {
    MISMATCH: N_("The two new passwords don't match."),
    login_apply.SHORT: WHY[login_apply.SHORT],
    login_apply.LONG: WHY[login_apply.LONG],
    login_apply.CHARACTER: WHY[login_apply.CHARACTER],
    WRONG: N_("That isn't your current password."),
    login_apply.NOT_OFFERED: N_("This Teaport has no login to change."),
    BUSY: N_("Your login is being changed somewhere else. Try again in a moment."),
    LOCKED: N_("Teaport couldn't change your password."),
    login_apply.FAILED: N_("Teaport couldn't change your password. Try again."),
    login_apply.REFUSED: N_("Teaport couldn't change your password. Try again."),
}


def say(t, msgid: str) -> str:
    """`msgid` (one of TEXT's or WHY's) in t's language, its placeholders filled in."""
    return t._(msgid).format(username=USERNAME, count=login_apply.MIN_PASSWORD)


def sudo_helper(verb: str, req: dict) -> dict:
    return root_helper.call(HELPER, verb, req, timeout=HELPER_SECS,
                            stop_secs=HELPER_STOP_SECS, name="the login helper")


class Login:
    """The owner's login. `helper(verb, req) -> reply` is injectable; given `ops` and
    `marker` (tests), the requests run in-process through login_apply.handle()."""

    def __init__(self, helper=None, ops: login_apply.Ops | None = None,
                 marker: login_apply.Marker | None = None):
        if helper is None:
            helper = self._in_process if ops is not None else sudo_helper
        self._helper, self._ops, self._marker = helper, ops, marker

    def _in_process(self, verb: str, req: dict) -> dict:
        req = {k: v.reveal() if isinstance(v, Secret) else v for k, v in req.items()}
        try:
            # The in-process helper is chosen only when __init__ was given both (its docstring).
            return login_apply.handle(cast("login_apply.Ops", self._ops),
                                      cast("login_apply.Marker", self._marker), verb, req)
        except login_apply.Refused as e:
            return {"ok": False, "err": str(e), "why": e.why}

    def state(self) -> str:
        """PENDING, CREATED or NOT_OFFERED. A helper that cannot answer (no sudoers line,
        an install without it) offers nothing: the step is only shown when it can work."""
        state = self._helper("status", {}).get("state")
        return state if state in (PENDING, CREATED) else NOT_OFFERED

    def pending(self) -> bool:
        return self.state() == PENDING

    def create(self, password: Secret, again: Secret) -> tuple[bool, str]:
        """(True, "") once the login exists, else (False, a WHY code). The password rule
        is checked here first (the helper's own, so the two never disagree), so a typo
        costs no sudo; the helper checks it again."""
        if password != again:
            return False, MISMATCH
        try:
            login_apply.check_password(password.reveal())
        except login_apply.Refused as e:
            return False, e.why
        r = self._helper("create", {"password": password})
        if r.get("ok") is True:
            return True, ""
        why = r.get("why")
        return False, why if why in WHY else login_apply.FAILED

    def change(self, current: Secret, password: Secret, again: Secret) -> tuple[bool, str]:
        """(True, "") once the password is the new one, else (False, a CHANGE_WHY code).
        As create: a typo in the new one costs no sudo. The current one is the helper's to
        check, never this side's (the run user must not decide it)."""
        if password != again:
            return False, MISMATCH
        try:
            login_apply.check_password(password.reveal())
        except login_apply.Refused as e:
            return False, e.why
        r = self._helper("change", {"current": current, "password": password})
        if r.get("ok") is True:
            return True, ""
        why = r.get("why")
        return False, why if why in CHANGE_WHY else login_apply.FAILED
