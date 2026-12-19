#
# teaport — the box's time zone (#558): set from the setup page, changed in Settings.
#
# A box ships on Etc/UTC, and nothing set it: "what time is it?" (tools.get_current_time)
# answered in UTC, and so did everything else that reads local time -- reminders, the
# journal's times the owner reads, OpenClaw's own. Now:
#   - the setup page sends the phone's own zone (Intl.DateTimeFormat().resolvedOptions()
#     .timeZone, wifi_setup.py), and the setup unit applies it before the join -- only
#     while the box's zone is still the one it shipped with (unset()): a later Wi-Fi setup
#     from a phone in another zone does not undo one the owner chose;
#   - Settings shows the zone and changes it (config_ui's /api/timezone).
# Either way through config_apply's `timezone` verb, as root (`timedatectl set-timezone`),
# behind the sudoers line that already names that helper with any argument: no new root
# helper, no new sudoers line. The helper checks the name itself (it trusts nothing the
# run user sends); here it is checked first only so the page can say so.
#
# What follows the change: this process at once (current_time calls time.tzset(), which
# reads /etc/localtime again), journalctl as it prints. A process that read the zone as it
# started (OpenClaw's gateway, Node) follows from its next start.
#
# Standard library only: the setup unit imports it, on a box short of memory.
#
import os
import re
import subprocess
import time

LOCALTIME = "/etc/localtime"
ZONEINFO = "/usr/share/zoneinfo"
# The zone names this accepts, as config_apply.ZONE_NAME does (tests hold them equal).
ZONE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_+-]{0,40}(?:/[A-Za-z0-9_+-]{1,40}){0,2}")
# What a box ships with: a zone nobody chose (unset).
SHIPPED = ("Etc/UTC", "UTC", "")
APPLY_HELPER = "/usr/lib/teaport/config_apply.py"
SYSTEM_PYTHON = "/usr/bin/python3"
# Past config_apply's own two limits (LIST_SECS + SET_SECS, 30 s) with room for sudo and
# the system python's start: the zone is never reported unset while it is being set.
APPLY_SECS = 45

_zones: list[str] | None = None


def current(localtime: str = LOCALTIME) -> str:
    """The box's zone: the name /etc/localtime links to, one link deep -- the name
    timedatectl set, not the one tzdata's own links lead to (Asia/Calcutta stays
    Calcutta, not Kolkata). A plain file names nothing: timedatectl's word then, "" when
    it cannot be told."""
    try:
        target = os.readlink(localtime)
    except OSError:
        target = ""
    marker = "zoneinfo" + os.sep
    if marker in target:
        return target.split(marker, 1)[1]
    try:
        p = subprocess.run(["timedatectl", "show", "-p", "Timezone", "--value"],
                           capture_output=True, text=True, timeout=10)
        name = p.stdout.strip() if p.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        name = ""
    return name if ZONE_NAME.fullmatch(name) else ""


def unset(localtime: str = LOCALTIME) -> bool:
    """The box's zone is still the one it shipped with: nobody chose one yet."""
    return current(localtime) in SHIPPED


def zones() -> list[str]:
    """The zone names the box knows: timedatectl's list (what set-timezone takes), else
    the zone database's own, sorted. Read once."""
    global _zones
    if _zones is None:
        try:
            p = subprocess.run(["timedatectl", "list-timezones"], capture_output=True,
                               text=True, timeout=10)
            names = [n.strip() for n in p.stdout.splitlines()] if p.returncode == 0 else []
        except (OSError, subprocess.SubprocessError):
            names = []
        if not names:
            import zoneinfo
            names = sorted(zoneinfo.available_timezones())
        _zones = [n for n in names if ZONE_NAME.fullmatch(n)]
    return _zones


def valid(name) -> bool:
    """A zone the box knows, by its name."""
    return isinstance(name, str) and bool(ZONE_NAME.fullmatch(name)) and name in zones()


# apply()'s answer when `still` says no: the zone was chosen meanwhile.
CHOSEN = "the box has a time zone already"


def apply(name: str, run=subprocess.run, still=None) -> tuple[bool, str]:
    """Set the box's zone to `name`, through config_apply as root: (done, why not).
    `still`: asked right before the helper runs, after the zone list (which can take
    seconds) -- False, and nothing is set (CHOSEN): the setup unit's "still the zone it
    shipped with", so a zone chosen in Settings meanwhile is never overwritten."""
    if not valid(name):
        return False, "not a time zone this box knows"
    if still is not None and not still():
        return False, CHOSEN
    try:
        p = run(["sudo", "-n", SYSTEM_PYTHON, APPLY_HELPER, "timezone", name],
                capture_output=True, text=True, timeout=APPLY_SECS)
    except (OSError, subprocess.SubprocessError) as e:
        return False, type(e).__name__
    if p.returncode != 0:
        return False, ((p.stderr or p.stdout or "").strip().splitlines() or ["failed"])[-1]
    return True, ""


def current_time() -> dict:
    """What get_current_time answers: the local date and time in the box's zone, read
    again now (a zone set since the brain started), and the zone's name."""
    time.tzset()
    return {"local_time": time.strftime("%A %B %d, %Y %I:%M %p"),
            "time_zone": current() or time.strftime("%Z")}
