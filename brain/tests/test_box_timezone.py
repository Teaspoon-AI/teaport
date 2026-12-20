#
# The box's time zone (#558, box_timezone.py): the setup page sends the phone's, the setup
# unit applies it before the join while the box still has the zone it shipped with, and
# Settings changes it later -- each through config_apply's `timezone` verb, as root, which
# takes only a zone name timedatectl lists. get_current_time then answers in that zone.
#
# Nothing here changes this machine's zone: timedatectl and sudo are faked, and the zone
# get_current_time reads is set through TZ for the test alone. All zones are real names;
# nothing else is anyone's data.
#
# Run: python test_box_timezone.py   (or via pytest test_suite.py)
#
import asyncio
import os
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tempdirs import tempdir  # noqa: E402

from teaport_brain import box_timezone, config_apply, config_ui, i18n  # noqa: E402
from teaport_brain import wifi_setup as ws  # noqa: E402

ZONES = ["America/Argentina/Buenos_Aires", "Asia/Tokyo", "Etc/GMT+5", "Etc/UTC",
         "Europe/Rome", "UTC"]


@pytest.fixture
def zones(monkeypatch):
    monkeypatch.setattr(box_timezone, "_zones", list(ZONES))


def _localtime(zone: str) -> str:
    """An /etc/localtime of a box: a link into a zone database (a temporary one)."""
    root = tempdir("tz-")
    target = os.path.join(root, "usr", "share", "zoneinfo", *zone.split("/"))
    os.makedirs(os.path.dirname(target), exist_ok=True)
    open(target, "wb").close()
    link = os.path.join(root, "localtime")
    os.symlink(target, link)
    return link


# ------------------------------------------------------------------ what the box has

def test_the_zone_is_what_etc_localtime_links_to(monkeypatch):
    def missing(argv, **kw):
        raise FileNotFoundError(argv[0])
    monkeypatch.setattr(box_timezone.subprocess, "run", missing)  # not this machine's
    assert box_timezone.current(_localtime("Europe/Rome")) == "Europe/Rome"
    assert box_timezone.current(_localtime("America/Argentina/Buenos_Aires")) == \
        "America/Argentina/Buenos_Aires"
    assert box_timezone.current(os.path.join(tempdir(), "none")) == ""


def test_the_zone_is_the_name_set_not_where_tzdata_links_it():
    """tzdata links old names to new (Asia/Calcutta -> Kolkata, Europe/Kiev -> Kyiv): the
    zone is the name /etc/localtime names, one link deep, as timedatectl set it (#558
    review), relative or not."""
    root = tempdir("tz-")
    zi = os.path.join(root, "usr", "share", "zoneinfo")
    os.makedirs(os.path.join(zi, "Asia"))
    open(os.path.join(zi, "Asia", "Kolkata"), "wb").close()
    os.symlink("Kolkata", os.path.join(zi, "Asia", "Calcutta"))
    link = os.path.join(root, "etc", "localtime")
    os.makedirs(os.path.dirname(link))
    os.symlink("../usr/share/zoneinfo/Asia/Calcutta", link)
    assert box_timezone.current(link) == "Asia/Calcutta"


def test_a_plain_file_asks_timedatectl(monkeypatch):
    path = os.path.join(tempdir(), "localtime")
    open(path, "wb").close()
    monkeypatch.setattr(box_timezone.subprocess, "run", lambda argv, **kw: SimpleNamespace(
        returncode=0, stdout="Europe/Rome\n"))
    assert box_timezone.current(path) == "Europe/Rome"

    def missing(argv, **kw):
        raise FileNotFoundError(argv[0])
    monkeypatch.setattr(box_timezone.subprocess, "run", missing)
    assert box_timezone.current(path) == ""


def test_a_box_on_the_zone_it_shipped_with_has_none_chosen():
    assert box_timezone.unset(_localtime("Etc/UTC"))
    assert box_timezone.unset(_localtime("UTC"))
    assert not box_timezone.unset(_localtime("Europe/Rome"))


def test_only_a_zone_the_box_lists_is_valid(zones):
    assert box_timezone.valid("Europe/Rome") and box_timezone.valid("Etc/GMT+5")
    for name in ("Europe/Atlantis", "../../etc/passwd", "Europe/Rome\n", "-Europe", "", None,
                 "a" * 200, "Europe/Rome; reboot"):
        assert not box_timezone.valid(name), name


def test_the_two_checks_of_a_name_are_the_same():
    """The brain's (box_timezone, which the page asks) and the root helper's own."""
    assert box_timezone.ZONE_NAME.pattern == config_apply.ZONE_NAME.pattern


def test_the_zone_list_is_timedatectls(monkeypatch):
    monkeypatch.setattr(box_timezone, "_zones", None)
    monkeypatch.setattr(box_timezone.subprocess, "run", lambda argv, **kw: SimpleNamespace(
        returncode=0, stdout="Asia/Tokyo\nEurope/Rome\nnot a zone!\n"))
    assert box_timezone.zones() == ["Asia/Tokyo", "Europe/Rome"]


def test_without_timedatectl_the_zone_database_lists_them(monkeypatch):
    def missing(argv, **kw):
        raise FileNotFoundError(argv[0])
    monkeypatch.setattr(box_timezone, "_zones", None)
    monkeypatch.setattr(box_timezone.subprocess, "run", missing)
    assert "Europe/Rome" in box_timezone.zones()


# ------------------------------------------------------------------ setting it, as root

def test_apply_asks_the_root_helper_its_sudoers_line_names(zones):
    ran = []

    def run(argv, **kw):
        ran.append(argv)
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    assert box_timezone.apply("Asia/Tokyo", run=run) == (True, "")
    assert ran == [["sudo", "-n", "/usr/bin/python3", "/usr/lib/teaport/config_apply.py",
                    "timezone", "Asia/Tokyo"]]
    assert config_ui.APPLY_HELPER == box_timezone.APPLY_HELPER
    assert box_timezone.apply("Europe/Atlantis", run=run)[0] is False and len(ran) == 1

    def refused(argv, **kw):
        return SimpleNamespace(returncode=1, stdout="", stderr="sudo: a password is required\n")
    assert box_timezone.apply("Asia/Tokyo", run=refused) == (False, "sudo: a password is required")


def test_the_helper_sets_only_a_zone_timedatectl_lists(monkeypatch):
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="Asia/Tokyo\nEurope/Rome\n")
    monkeypatch.setattr(config_apply.subprocess, "run", run)
    assert config_apply.main(["timezone", "Europe/Rome"]) == 0
    assert calls[-1] == ["timedatectl", "set-timezone", "--", "Europe/Rome"]
    for name in ("Europe/Atlantis", "../../etc/shadow", "-h", "Europe/Rome x"):
        n = len(calls)
        with pytest.raises(SystemExit):
            config_apply.main(["timezone", name])
        assert all(c[:2] != ["timedatectl", "set-timezone"] for c in calls[n:]), name


def test_the_caller_waits_longer_than_the_helper_can_take(monkeypatch):
    """The setup unit's wait (box_timezone.APPLY_SECS) outlasts every step of the helper
    with room for sudo and the interpreter's start: it never says "not set" for a zone
    that is set a moment later (#558 review)."""
    asked = []

    def run(argv, **kw):
        asked.append(kw.get("timeout"))
        return SimpleNamespace(returncode=0, stdout="Europe/Rome\n")
    monkeypatch.setattr(config_apply.subprocess, "run", run)
    config_apply.main(["timezone", "Europe/Rome"])
    assert asked == [config_apply.LIST_SECS, config_apply.SET_SECS]
    assert box_timezone.APPLY_SECS >= sum(asked) + 10


def test_no_new_root_helper_and_no_new_sudoers_line():
    """The zone goes through config_apply, whose sudoers line already takes any argument:
    the package's list of root helpers and their lines is unchanged (#558)."""
    sync = open(os.path.join(os.path.dirname(__file__), "..", "..", "packaging", "deb",
                             "sudoers-sync"), encoding="utf-8").read()
    assert "/usr/bin/python3 $helper *" in sync
    assert "timedatectl" not in sync


# ------------------------------------------------------------------ the setup page

def test_the_page_sends_the_phones_zone():
    page = ws.render_page([])
    assert '<input type="hidden" name="tz" value="">' in page
    assert "Intl.DateTimeFormat().resolvedOptions().timeZone" in page
    assert ws.parse_tz(b"ssid=home&tz=Europe%2FRome") == "Europe/Rome"
    assert ws.parse_tz(b"ssid=home&tz=..%2F..%2Fetc") == ""
    assert ws.parse_tz(b"ssid=home") == ""


class _NM:
    def wifi_device(self): return "wlan0"
    def scan(self, dev): return [{"ssid": "home", "signal": 80, "open": False, "security": "WPA2"}]
    def active(self, dev): return {"name": "old", "uuid": "u-old"}
    def addresses(self, dev): return [ws.AP_ADDRESS]
    def ap_up(self, dev, ssid, pw): return True, ""
    def ap_down(self): pass
    def ap_delete(self): pass
    def up(self, profile, wait=45): return True
    def keep(self, profile): pass
    def delete(self, profile): pass
    def undo(self): pass
    def online(self, dev): return True
    def join(self, dev, ssid, pw, hidden): return True, "", "home"


def _join_with_zone(unset: bool, tz: str = "Europe/Rome") -> list:
    """A setup run whose page posts the Wi-Fi choice with `tz`: the zones it set."""
    set_to = []
    status = ws.Status(tempdir(), "test")
    setup = ws.Setup(_NM(), status, port=0, minutes=1.0, bind="127.0.0.1")
    setup.publish = lambda name: None
    setup.unpublish = lambda: None
    setup.set_zone = lambda zone, still=None: set_to.append(zone) or (True, "")
    setup.zone_unset = lambda: unset
    result = {}
    t = threading.Thread(target=lambda: result.setdefault("rc", setup.run("teaport-9e35", "47190352")))
    t.start()
    deadline = time.time() + 10
    while status.data.get("phase") != "ap_up" and time.time() < deadline:
        time.sleep(0.02)
    body = urllib.parse.urlencode({"ssid": "home", "password": "homepass1", "tz": tz}).encode()
    urllib.request.urlopen(f"http://127.0.0.1:{setup.port}/connect", body).read()
    t.join(10)
    assert result.get("rc") == 0
    return set_to


def test_the_box_takes_the_phones_zone_as_the_join_begins():
    assert _join_with_zone(unset=True) == ["Europe/Rome"]


def test_a_zone_that_hangs_does_not_hold_the_join_back():
    """timedatectl hanging (the helper's own limit is box_timezone.APPLY_SECS, 45 s): the
    join goes on at once; the run, ending, waits for the zone ZONE_WAIT_SECS at most."""
    joined, release = [], threading.Event()

    class NM(_NM):
        def join(self, dev, ssid, pw, hidden):
            joined.append(time.monotonic())
            return True, "", "home"
    status = ws.Status(tempdir(), "test")
    setup = ws.Setup(NM(), status, port=0, minutes=1.0, bind="127.0.0.1")
    setup.publish = lambda name: None
    setup.unpublish = lambda: None
    setup.zone_unset = lambda: True

    def hangs(zone, still=None):
        release.wait(30)
        return True, ""
    setup.set_zone = hangs
    t0 = []
    result = {}
    t = threading.Thread(target=lambda: result.setdefault("rc", setup.run("teaport-9e35", "47190352")))
    t.start()
    deadline = time.time() + 10
    while status.data.get("phase") != "ap_up" and time.time() < deadline:
        time.sleep(0.02)
    body = urllib.parse.urlencode({"ssid": "home", "password": "homepass1", "tz": "Asia/Tokyo"}).encode()
    t0.append(time.monotonic())
    urllib.request.urlopen(f"http://127.0.0.1:{setup.port}/connect", body).read()
    t.join(ws.ZONE_WAIT_SECS + 10)
    release.set()
    assert result.get("rc") == 0 and joined
    assert joined[0] - t0[0] < 4.0, joined[0] - t0[0]   # the 1.5 s pause, not the zone


def _run_with_zone(set_zone, unset=lambda: True, tz="Asia/Tokyo"):
    """A setup run that joins once with `tz`, its zone set by `set_zone`: (setup, rc,
    seconds from the join's post to run()'s return)."""
    status = ws.Status(tempdir(), "test")
    setup = ws.Setup(_NM(), status, port=0, minutes=1.0, bind="127.0.0.1")
    setup.publish = lambda name: None
    setup.unpublish = lambda: None
    setup.zone_unset = unset
    setup.set_zone = set_zone
    result = {}
    t = threading.Thread(target=lambda: result.setdefault("rc", setup.run("teaport-9e35", "47190352")))
    t.start()
    deadline = time.time() + 10
    while status.data.get("phase") != "ap_up" and time.time() < deadline:
        time.sleep(0.02)
    body = urllib.parse.urlencode({"ssid": "home", "password": "homepass1", "tz": tz}).encode()
    t0 = time.monotonic()
    urllib.request.urlopen(f"http://127.0.0.1:{setup.port}/connect", body).read()
    t.join(ws.ZONE_WAIT_SECS + 15)
    return setup, result.get("rc"), time.monotonic() - t0


def test_the_run_waits_a_little_for_a_zone_being_set():
    """A zone a second slow is set before the run ends (the close's bounded wait), on a
    daemon thread: one that hangs never keeps the unit's process alive."""
    done = []

    def slow(zone, still=None):
        time.sleep(1.0)
        done.append(zone)
        return True, ""
    setup, rc, _ = _run_with_zone(slow)
    assert rc == 0 and done == ["Asia/Tokyo"], "the run ended before the zone was set"
    assert setup.zone_thread.daemon


def test_a_zone_still_being_set_as_the_run_ends_is_said(monkeypatch, capsys):
    monkeypatch.setattr(ws, "ZONE_WAIT_SECS", 0.3)
    release = threading.Event()

    def hangs(zone, still=None):
        release.wait(20)
        return True, ""
    try:
        setup, rc, secs = _run_with_zone(hangs)
    finally:
        release.set()
    assert rc == 0 and secs < 10, secs
    assert "time zone: not set yet, still waiting on the system" in capsys.readouterr().out


def test_a_zone_chosen_meanwhile_is_not_overwritten(zones):
    """Still the zone it shipped with as the thread starts, chosen in Settings by the
    time the helper would run: box_timezone.apply asks again, and sets nothing."""
    ran = []
    looks = iter([True, False])

    def run(argv, **kw):
        ran.append(argv)
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    setup, rc, _ = _run_with_zone(lambda zone, still=None: box_timezone.apply(zone, run=run, still=still),
                                  unset=lambda: next(looks))
    assert rc == 0 and ran == [], "the owner's zone was overwritten"
    assert box_timezone.apply("Asia/Tokyo", run=run, still=lambda: False) == (False, box_timezone.CHOSEN)


def test_a_second_join_does_not_orphan_the_zone_being_set():
    """A join that failed, then another: the zone of the first is still being set -- no
    second thread beside it."""
    setup = ws.Setup(_NM(), ws.Status(tempdir(), "test"), port=0, minutes=1.0, bind="127.0.0.1")
    release = threading.Event()
    calls = []

    def hangs(zone, still=None):
        calls.append(zone)
        release.wait(10)
        return True, ""
    setup.set_zone, setup.zone_unset = hangs, lambda: True
    setup.tz = "Asia/Tokyo"
    setup._take_zone()
    first = setup.zone_thread
    setup.tz = "Europe/Rome"
    setup._take_zone()
    release.set()
    first.join(5)
    assert setup.zone_thread is first and calls == ["Asia/Tokyo"]


def test_a_zone_the_owner_chose_is_not_undone_by_a_later_setup():
    assert _join_with_zone(unset=False) == []


# ------------------------------------------------------------------ Settings

def _client():
    app = FastAPI()
    app.include_router(config_ui.router)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 40000)),
                             base_url="http://127.0.0.1:7861",
                             headers={"authorization": "Bearer t0k3n", "Accept-Language": "es"})


def test_settings_shows_the_zone_and_changes_it(zones, monkeypatch):
    monkeypatch.setenv("GATEWAY_TOKEN", "t0k3n")
    monkeypatch.setattr(box_timezone, "current", lambda localtime=None: "Etc/UTC")
    done = []

    async def privileged(action, target, stdin=None, base=None, t=None):
        done.append((action, target))
    monkeypatch.setattr(config_ui, "_privileged", privileged)
    es = i18n.get("es")

    async def run():
        async with _client() as c:
            got = (await c.get("/api/timezone")).json()
            assert got["zone"] == "Etc/UTC" and got["zones"] == ZONES
            assert got["text"]["title"] == es._("Time zone")
            put = (await c.put("/api/timezone", json={"zone": "Asia/Tokyo"})).json()
            assert put["ok"] and put["message"] == es._(config_ui.TIMEZONE_TEXT["saved"])
            assert done == [("timezone", "Asia/Tokyo")]
            bad = (await c.put("/api/timezone", json={"zone": "Europe/Atlantis"})).json()
            assert bad["ok"] is False and done == [("timezone", "Asia/Tokyo")]
            assert (await c.put("/api/timezone", content=b"not json")).status_code == 400
        async with httpx.AsyncClient(transport=httpx.ASGITransport(
                app=c._transport.app, client=("127.0.0.1", 40000)),
                base_url="http://127.0.0.1:7861") as anon:
            assert (await anon.put("/api/timezone", json={"zone": "Asia/Tokyo"})).status_code == 401
        assert done == [("timezone", "Asia/Tokyo")]
    asyncio.run(run())


def test_the_settings_page_has_the_card():
    page = open(os.path.join(os.path.dirname(config_ui.__file__), "static", "config.html"),
                encoding="utf-8").read()
    assert 'id="timezone"' in page and "renderTimezone()" in page and "/api/timezone" in page


# ------------------------------------------------------------------ the time it tells

def test_get_current_time_answers_in_the_boxs_zone_read_again_now(monkeypatch):
    monkeypatch.setattr(box_timezone, "current", lambda localtime=None: "Asia/Tokyo")
    old = os.environ.get("TZ")
    try:
        os.environ["TZ"] = "Asia/Tokyo"
        got = box_timezone.current_time()
        assert got["time_zone"] == "Asia/Tokyo"
        assert got["local_time"] == time.strftime("%A %B %d, %Y %I:%M %p",
                                                  time.gmtime(time.time() + 9 * 3600))
    finally:
        if old is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old
        time.tzset()


def test_the_tool_answers_with_it(monkeypatch):
    from teaport_brain import tools
    monkeypatch.setattr(box_timezone, "current_time",
                        lambda: {"local_time": "Friday December 18, 2026 11:00 PM",
                                 "time_zone": "Europe/Rome"})
    got = []

    async def result(value):
        got.append(value)
    asyncio.run(tools._get_current_time(SimpleNamespace(result_callback=result)))
    assert got == [{"local_time": "Friday December 18, 2026 11:00 PM", "time_zone": "Europe/Rome"}]


def _ticks_while(coro_fn):
    """Run coro_fn() beside a 10 ms ticker: the longest the ticker was kept waiting, in
    seconds -- each slow read (0.3 s) made on the event loop shows as a gap that long."""
    async def run():
        ticks = [time.monotonic()]

        async def tick():
            while True:
                await asyncio.sleep(0.01)
                ticks.append(time.monotonic())
        t = asyncio.ensure_future(tick())
        await asyncio.sleep(0)
        try:
            await coro_fn()
        finally:
            ticks.append(time.monotonic())
            t.cancel()
        return max(b - a for a, b in zip(ticks, ticks[1:]))
    return asyncio.run(run())


def test_the_slow_zone_reads_stay_off_the_event_loop(zones, monkeypatch):
    """current() may wait on timedatectl (up to 10 s, a plain /etc/localtime): the async
    callers -- the tool, Settings' card -- run it on a thread (#558 review)."""
    from teaport_brain import tools
    monkeypatch.setenv("GATEWAY_TOKEN", "t0k3n")

    def slow(*a, **kw):
        time.sleep(0.3)
        return "Etc/UTC"
    monkeypatch.setattr(box_timezone, "current", slow)
    # The list and the check can wait on timedatectl too (its list, read once).
    monkeypatch.setattr(box_timezone, "zones", lambda: slow() and ZONES)
    monkeypatch.setattr(box_timezone, "valid", lambda name: bool(slow()) and False)

    async def result(value):
        pass
    assert _ticks_while(lambda: tools._get_current_time(SimpleNamespace(result_callback=result))) < 0.2

    # Each read on its own: either one back on the loop fails here (#558 review).
    async def get():
        async with _client() as c:
            await c.get("/api/timezone")

    async def put():
        async with _client() as c:
            await c.put("/api/timezone", json={"zone": "Europe/Atlantis"})
    assert _ticks_while(get) < 0.2
    assert _ticks_while(put) < 0.2


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
