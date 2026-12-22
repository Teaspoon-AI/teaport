#
# first_boot.py — a new, offline box goes into setup mode by itself (#278).
#
# An appliance is unboxed by someone with no SSH and no terminal. A box that is NEW (it
# has never been online) and OFFLINE at boot puts itself into setup mode and greets them:
# "Hi, I'm Teaport. Let's get me online. ..." then the usual setup-mode instructions --
# without a wake word and without the "do you want to set up Wi-Fi?" question (it is
# offline already: there is nothing to lose). Opt-in, TEAPORT_SETUP_ON_FIRST_BOOT (off in
# the open install; appliance provisioning turns it on). Inert without the setup unit,
# and where NetworkManager's connectivity check is not configured (wifi_voice.connectivity:
# without it nobody can tell offline from online). With the room mic (the local audio
# bridge) it runs as a room session's spoken Wi-Fi setup (wifi_voice.WifiSetupVoice);
# without one, the setup network starts with no voice and its screen shows the way (#457).
#
# NEW is a marker in the brain's state directory (~/.local/state/teaport, the XDG
# default for the run user): setup-done, written the first time the box is seen with full
# connectivity -- by the watcher below (an install or boot that is online, Ethernet
# plugged in later), or by a setup that connects. Never removed by the brain. An image
# that ships must not carry it.
#
# OFFLINE is connectivity not "full" once GRACE_SECS have passed since boot, so Ethernet
# or a remembered network gets its chance first -- and said twice, CONFIRM_SECS apart,
# each check given CHECK_SECS: taking an online box off its network for a slow answer or
# a moment of "limited" is the worst mistake here. A check that cannot answer is unknown,
# never offline. A first-boot setup that finds the box online meanwhile (Ethernet plugged
# in) leaves setup mode by itself (wifi_voice).
#
# No nagging. Each boot tries at most once: the boot's id goes in setup-tried as any
# setup starts (the owner's own, by voice, counts), held in the process too, so a brain
# restart or the next room session does not start it again; a cancel or a timeout leaves
# the box offline, says how to start it again ('say "set up Wi-Fi"'; with no voice, the
# screen says to unplug the box and plug it back in: _follow_headless), and waits for the
# next boot -- while the box is still new. A box that has never been online and has no
# connection to go back to keeps its setup network up until a phone joins: no timeout
# there (wifi_setup.first_time, #558), so a timeout happens only where the box had a
# network (a LAN without internet) to put back.
#
# WHAT THE SCREEN SAYS (#558). From the moment the look decides on setup mode the box's
# screen says setup is getting ready (_GettingReady), over the face, until the setup
# network's own screen takes its place (the unit shows the same words while it scans).
# A box with no room mic at all goes without a voice: at once when the hardware says so
# (the local audio bridge's unit is not enabled, or the sound card its LOCAL_AUDIO_DEVICE
# names is not plugged in: _no_room_mic); else, when no room session has dialled
# the brain since it started, and the bridge has not asked it for news (/talk/status)
# more than once -- the bridge asks every few seconds while its card is open and it
# waits for a voice, and a wake-word bridge dials at least once a minute even while the
# engine loads, so neither means no card, no bridge, and three asks would go unanswered.
# Given a minute and more first (_room_mic_listens).
#
# WHERE IT LIVES. In the brain: drive(), its own task from start-up (gateway_server),
# decides, then hands the setup to the room's session -- one more way into its Wi-Fi
# setup, beside the phrase and the tool -- asking the bridge for one if none is up (#457).
# Not a systemd unit: a unit could start the setup network but could not speak, and the
# spoken lines are the room session's (the voice follows only a setup it started). Not the
# local audio bridge: an audio pipe with no setup logic, which dials when it is asked. The
# marker is a plain file in the run user's state directory, the brain's own, so the
# installer and the units need nothing new.
#
import asyncio
import contextlib
import math
import os
import re
import time
from typing import cast

from loguru import logger

from teaport_brain import alsa_card, display, wifi_apply, wifi_setup, wifi_voice
from teaport_brain import settings
from teaport_brain.settings import setting

ENABLED = cast("bool", setting("TEAPORT_SETUP_ON_FIRST_BOOT"))  # a flag row: on, or off
# Since boot: how long Ethernet or a remembered network has to come up before the box
# counts as offline.
GRACE_SECS = 60.0
# Each connectivity check's time (the phrase's own, wifi_voice.ONLINE_CHECK_SECS, is
# short: someone is waiting on it), the gap between the two readings that make offline,
# and how many readings before giving up on an answer. The check is the Wi-Fi helper's
# (sudo, python, nmcli), which waits out NetworkManager's own probe: offline, that probe
# takes its full 20 s before it says "limited", so anything shorter reads every offline
# check as no answer -- 32 minutes of "unknown" on the bench, and no setup (#472).
CHECK_SECS = wifi_apply.CONNECTIVITY_SECS + 5.0
CONFIRM_SECS = 10.0
READINGS = 6
# How often the watcher looks again while the box has never been online.
WATCH_SECS = 30.0
_BOOT_ID = "/proc/sys/kernel/random/boot_id"
_clock = time.monotonic
_UPTIME = "/proc/uptime"


def state_dir() -> str:
    return settings.state_dir()  # ~/.local/state/teaport


def _path(name: str) -> str:
    return os.path.join(state_dir(), name)


def is_new() -> bool:
    """Never seen online (no setup-done marker; the setup unit reads the same one:
    wifi_setup.first_time)."""
    return not os.path.exists(_path(wifi_setup.DONE_MARKER))


def _write(name: str, text: str) -> None:
    os.makedirs(state_dir(), exist_ok=True)
    tmp = _path(name) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, _path(name))


def reached_online(why: str) -> None:
    """The box is online, for the first time or not: it is not new any more. Only with
    the setting on (otherwise nothing reads the marker, and nothing is written)."""
    if not ENABLED or not is_new():
        return
    try:
        _write(wifi_setup.DONE_MARKER, time.strftime("%Y-%m-%dT%H:%M:%S%z") + f" {why}\n")
        logger.info(f"first boot: online ({why}) — this box is set up; it will not go "
                    "into setup mode by itself again")
    except OSError as e:
        logger.warning(f"first boot: could not write {_path(wifi_setup.DONE_MARKER)}: {e}")


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def boot_id() -> str:
    return _read(_BOOT_ID)


# Tried in this process. setup-tried carries the try across brain restarts; this holds it
# whatever became of that file (not writable, no boot id to compare), so a wake-word room
# that opens a session after every sleep is never set up again on a loop.
_tried_here = False


def tried_this_boot() -> bool:
    if _tried_here:
        return True
    bid = boot_id()
    return bool(bid) and _read(_path("setup-tried")) == bid


def _mark_tried() -> None:
    global _tried_here
    _tried_here = True
    try:
        _write("setup-tried", boot_id() + "\n")
    except OSError as e:
        logger.warning(f"first boot: could not write {_path('setup-tried')}: {e} — "
                       "tried once in this process all the same")


def setup_started() -> None:
    """A Wi-Fi setup is starting, however it began (the phrase or the tool too): this
    boot's try is spent, so a setup the owner started and cancelled during the grace
    period is not followed by one nobody asked for."""
    if ENABLED and is_new() and not tried_this_boot():
        _mark_tried()


def uptime() -> float:
    try:
        return float(_read(_UPTIME).split()[0])
    except (IndexError, ValueError):
        return GRACE_SECS  # cannot tell: no wait


def could_be_due() -> bool:
    """Cheap, no waiting: on, new, and not tried this boot."""
    return ENABLED and is_new() and not tried_this_boot()




_last_why = ""


async def _check() -> str | None:
    """NetworkManager's connectivity, given longer than the phrase's check: a first look
    that is merely slow must not read as offline (wifi_voice.connectivity). A reading
    that is not an answer says which step it came from, once per reason (#472)."""
    global _last_why
    wifi_voice.last_why = ""
    state = await wifi_voice.connectivity(timeout=CHECK_SECS)
    why = wifi_voice.last_why
    # why is always set: every connectivity reading names the step that gave it.
    if (state is None or state == "") and why != _last_why:
        logger.info(f"first boot: no connectivity answer yet — {why}")
    _last_why = why
    return state


async def _reading(connectivity, sleep, still=lambda: True) -> str | None:
    """What the box is, once the boot's grace period is over: "full"; "offline" -- two
    readings that say so (not full, and an answer), CONFIRM_SECS apart, so a moment of
    "limited" while a network comes up is not enough; None -- no connectivity check
    configured; "unknown" -- no two such readings within READINGS tries (a check that
    timed out, "", is read again, never taken for offline); "gone" -- `still()` turned
    False meanwhile."""
    left = GRACE_SECS - uptime()
    if left > 0:
        await sleep(left)
    offline = 0
    for _ in range(READINGS):
        if not still():
            return "gone"
        state = await connectivity()
        if state is None or state == "full":
            return state
        if state:
            offline += 1
            if offline >= 2:
                return "offline"
        await sleep(CONFIRM_SECS)
    return "unknown"


async def due(connectivity=None, sleep=asyncio.sleep, still=lambda: True) -> bool:
    """Should the box go into setup mode by itself now? On, new, not tried this boot, and
    offline (_reading) once the grace period is over. Online: the marker is written
    instead. Due: this boot is marked tried before anything is said, so nothing starts it
    twice."""
    return await _look(connectivity, sleep, still) == DUE


# What a look saw (_look): DUE -- go into setup mode (this boot marked tried); DECIDED --
# not now, and not this boot (online: the marker; set up, or tried, meanwhile); UNDECIDED
# -- it could not tell yet (no check configured, or no two readings that agree), which
# drive() looks at again later (#472).
DUE, DECIDED, UNDECIDED = "due", "decided", "undecided"


async def _look(connectivity=None, sleep=asyncio.sleep, still=lambda: True) -> str:
    if not could_be_due():
        return DECIDED
    state = await _reading(connectivity or _check, sleep, still)
    if state == "full":
        reached_online("online at boot")
        return DECIDED
    if state is None:
        logger.warning("first boot: NetworkManager has no connectivity check configured, "
                       "so offline cannot be told from online — not going into setup mode "
                       "for now")
        return UNDECIDED
    if state == "gone":
        return DECIDED
    if state != "offline":
        logger.info(f"first boot: connectivity {state} — not going into setup mode for now")
        return UNDECIDED
    if not could_be_due() or not still():  # set up, or tried, while it waited
        return DECIDED
    _mark_tried()
    logger.info(f"first boot: a new box, still offline {GRACE_SECS:g} s after boot — "
                "going into setup mode")
    return DUE


async def run(session) -> bool:
    """For a room session past its STT check (its WifiSetupVoice: session.wifi): it is
    where first boot's setup can go (_room), until drive() hands it over -- then take the
    room's first words from any greeting (AgentSession.claim_first_words: what is in flight
    is cut, and none comes after), show the face (agent_ready.show_face: the setup speaks
    before OpenClaw may be up) and wait for the boot logo to end
    (agent_ready.until_boot_logo_down: nothing is said over it), open a room
    held for OpenClaw (agent_ready.RoomHold), wake it if it sleeps (WakeGate.wake, as a
    wake word would, without the greeting: the welcome is it) and go into setup mode
    with the welcome. True when it started. Runs as a task
    nobody awaits, cancelled with the session, so whatever goes wrong is logged here;
    drive() hears how it went (_Room.answer) whatever happens."""
    wifi = getattr(session, "wifi", None)
    if wifi is None:
        return False
    room = _Room(session)
    _offer(room)
    began = False
    try:
        await room.turn
        if _finished(session):
            return False
        if wifi.state != "idle":
            # The owner's own setup is asking or running here (begin_first_boot would
            # refuse it): drive() leaves it to them, the boot's try spent as by any setup
            # they start -- and nothing of theirs is cut (#559).
            logger.info("first boot: the room's own Wi-Fi setup is under way — leaving "
                        "it to the owner")
            room.answered(BUSY)
            return False
        # The setup outranks the greeting (#559): a greeting or reply in flight is cut,
        # none comes after, and the brain's cut is held until the welcome is in, so the
        # welcome is the room's only first words.
        claim = getattr(session, "claim_first_words", None)
        async with (claim("first-boot setup", still=lambda: wifi.state == "idle")
                    if claim is not None else contextlib.nullcontext(True)) as claimed:
            if not claimed:
                # The owner's own setup began while the claim waited for a line being
                # put in: theirs, as above, and nothing cut.
                logger.info("first boot: the room's own Wi-Fi setup began meanwhile — "
                            "leaving it to the owner")
                room.answered(BUSY)
                return False
            # It speaks before OpenClaw may be up (it needs none): the face leaves the
            # boot logo now, and a room held for OpenClaw hears the owner's answers.
            from teaport_brain import agent_ready
            agent_ready.READY.show_face("first-boot setup")
            # Not a word while the logo still shows (the face takes a second or so to
            # see /ready say 200 and stop it): the logo says the box is not ready yet.
            # Only after show_face, which is what ends the logo; still before the hold
            # opens or the gate wakes, so the room is not heard meanwhile either.
            # Within the claim: no greeting comes in between.
            if not await agent_ready.until_boot_logo_down(
                    "first-boot setup", ended=lambda: _finished(session)):
                return False
            hold = getattr(session, "room_hold", None)
            if hold is not None:
                hold.open("first-boot setup")
            gate = getattr(session, "wake_gate", None)
            if gate is not None and gate.asleep:
                async def push(frame):
                    await session.task.queue_frames([frame])
                await gate.wake(push, None, why="first-boot setup", greet=False)
            # False: the owner's own setup began meanwhile: drive() leaves it to them.
            began = True
            started = await wifi.begin_first_boot()
        room.answered(STARTED if started else BUSY)
        return started
    except asyncio.CancelledError:
        # The session ended mid-start: the start runs on (WifiSetupVoice._shielded), so
        # the unit is on its way up -- not a session that went before it began.
        if began:
            room.answered(STARTED)
        raise
    except Exception:  # noqa: BLE001 — a task nobody awaits: say what went wrong
        logger.exception("first boot: could not go into setup mode")
        room.answered(FAILED)
        return False
    finally:
        room.answered(GONE)  # a no-op once answered
        _withdraw(room)


def _finished(session) -> bool:
    """The session ended while the grace period ran out: its try is left to the next."""
    return bool(getattr(session.task, "has_finished", lambda: False)())


async def watch(connectivity=None, sleep=asyncio.sleep) -> None:
    """While the box has never been online: look after the grace period and every
    WATCH_SECS, and write the marker the first time it is. Covers an install or a boot
    that is online, and Ethernet plugged in later, with no room session involved. Gives
    up when no connectivity check is configured (nobody can tell) RETRY_FOR_SECS after
    it started, as drive() does: the install may configure the check after the brain
    starts (#472), and a box that is online then must still be seen to be."""
    if not ENABLED:
        return
    check = connectivity or _check
    start = _clock()
    while is_new():
        state = await _reading(check, sleep)
        if state == "full":
            reached_online("online")
            return
        if state is None and _clock() - start >= RETRY_FOR_SECS:
            return
        await sleep(WATCH_SECS)


# The brain asking for the room (#457). Without wake words the local audio bridge
# dials once at start and then only when it hears a voice, and nobody talks to a box
# fresh out of its packaging -- so a first session that ended early (the engine still
# loading at boot) left it waiting, and setup mode never began. While this is set, the
# brain wants the bridge to open a session by itself: /talk/status carries it as
# "wanted" ({"why": ..., "id": ...}) while nothing holds the engine, and the bridge,
# waiting for a voice, dials once per id (local_audio.Asks), with no voice. Its rules:
#   * Each want_room() is a new ask, dialled once more: call it once per attempt, not
#     on every tick of a loop (each would be a dial).
#   * The bridge takes an ask as it dials. A dial the brain refused (a Talk session or a
#     call took the box meanwhile), or a session that ended before it began (its STT
#     was not up), spends it: the brain asks again (a new id) if it still wants the
#     room. Only a dial that never reached the brain is retried by the bridge itself.
#   * room_answered() once a room session has really started (past its STT check), or
#     the brain no longer wants one; a brain restart starts from none.
_wanted: dict | None = None


def want_room(why: str) -> str:
    """Ask the room's bridge to open a session (a new ask, dialled once); returns the
    ask's id."""
    import uuid
    global _wanted
    _wanted = {"why": why, "id": uuid.uuid4().hex}
    return _wanted["id"]


def room_answered() -> None:
    """A room session came, or nobody needs one any more: the ask is over."""
    global _wanted
    _wanted = None


def room_wanted() -> dict | None:
    """The brain's ask for the room (/talk/status "wanted"), or None."""
    return dict(_wanted) if _wanted else None


# When the local audio bridge last asked the brain for news (/talk/status, which only it
# polls): gateway_server.talk_status notes each ask. -inf: never, in this process.
_bridge_asked = -math.inf
_bridge_polls = 0
# When a room session (the local audio bridge's /talk) last dialled the brain: -inf, never.
_room_dialled_at = -math.inf


def bridge_asked() -> None:
    """The room's bridge asked /talk/status now (gateway_server.talk_status)."""
    global _bridge_asked, _bridge_polls
    _bridge_asked, _bridge_polls = _clock(), _bridge_polls + 1


def room_dialled() -> None:
    """A room session dialled the brain (gateway_server.run_relay_bot), however it ends."""
    global _room_dialled_at
    _room_dialled_at = _clock()


def _bridge_heard() -> bool:
    return (_room_dialled_at > -math.inf or _bridge_polls >= 2
            or _clock() - _bridge_asked <= BRIDGE_SEEN_SECS)


LOCAL_AUDIO_UNIT = "teaport-local-audio.service"
# How a unit that may run says so (systemctl is-enabled): any other word -- disabled,
# masked, not-found -- is a box without the room mic's bridge.
_ENABLED = ("enabled", "enabled-runtime", "static", "linked", "linked-runtime", "alias",
            "indirect", "generated", "transient")


def _local_audio_device() -> str | None:
    """The room mic's device as its bridge sees it: its unit loads brain.env, then
    local-audio.env (the later wins), and the row's default where neither sets it -- the
    brain's own unit loads only the first, so both are read here. None when either file
    is there but cannot be read: then nobody can tell, and the bridge's activity decides."""
    from teaport_brain import config_ui
    from teaport_brain.settings import parse_env
    env: dict[str, str] = {}
    for store in ("brain_env", "local_audio_env"):
        text = config_ui._read_text(config_ui._store_path(store))
        if text is None:
            return None
        env.update(_as_systemd_reads(parse_env, text))
    return cast("str", setting("LOCAL_AUDIO_DEVICE", env=env))


# A quoted value with a comment after it: systemd keeps the quoted part.
_QUOTED_THEN_COMMENT = re.compile(r"""^\s*(["'])(.*?)\1\s+#.*$""")


def _as_systemd_reads(parse_env, text: str) -> dict[str, str]:
    """`text`'s assignments as systemd's EnvironmentFile takes them, where that differs
    from settings.parse_env (left as it is for its other callers; measured on systemd
    249): an `export K=v` line is ignored, and a quoted value followed by a ` # comment`
    is the quoted part. Values unquoted as systemd does (settings.unquote): what the
    bridge's process finds in its environment."""
    from teaport_brain.settings import unquote
    out: dict[str, str] = {}
    for line in text.splitlines():
        if re.match(r"\s*export\s", line):
            continue
        for key, value in parse_env(line).items():
            m = _QUOTED_THEN_COMMENT.match(value)
            out[key] = unquote(f"{m.group(1)}{m.group(2)}{m.group(1)}" if m else value)
    return out


def _local_audio_enabled() -> bool | None:
    """Is the room mic's bridge enabled (install.sh enables it with
    TEAPORT_ENABLE_LOCAL_AUDIO=1, and only then)? None when systemctl cannot say."""
    import subprocess
    try:
        p = subprocess.run(["systemctl", "is-enabled", LOCAL_AUDIO_UNIT],
                           capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    word = (p.stdout or "").strip().splitlines()[-1:] or [""]
    if word[0] in _ENABLED:
        return True
    if word[0] in ("disabled", "masked", "masked-runtime", "not-found", "bad") or \
            "No such file" in (p.stderr or "") or "not found" in (p.stderr or ""):
        return False
    return None


def _no_room_mic() -> bool | None:
    """The hardware's own word (#558 review): True when the box has no room mic at all --
    its bridge's unit not enabled (no kit installed), or the card its LOCAL_AUDIO_DEVICE
    names not plugged in (alsa_card.card_present) -- False when both are there, None when
    it cannot be told (a device string that names no single card: plughw:, default, a
    pipewire alias; a settings file that cannot be read; systemctl not answering). Why
    it said True is kept for the log (_no_mic_why)."""
    global _no_mic_why
    from teaport_brain import alsa_card
    enabled = _local_audio_enabled()
    if enabled is False:
        _no_mic_why = f"{LOCAL_AUDIO_UNIT} is not enabled"
        return True
    device = _local_audio_device()
    present = None if device is None else alsa_card.card_present(device)
    if present is False:
        _no_mic_why = f"the room mic's sound card ({device}) is not plugged in"
        return True
    return None if enabled is None or present is None else False


# Why the last look said there is no room mic, for the log line that says so.
_no_mic_why = ""
# The hardware said no room mic: looked at once more this much later before it counts --
# longer than a card may blink off the bus and still count as there (the bridge's own
# flap bound, alsa_card.CARD_ABSENT_MIN_SECS, plus one of its looks): a card a moment off
# USB, the XVF3800 re-enumerating. The bridge's word is asked again before and after.
CARD_RECHECK_SECS = alsa_card.CARD_ABSENT_MIN_SECS + alsa_card.CARD_POLL_SECS


async def _room_mic_listens(sleep) -> bool:
    """Could a room session answer an ask for the room? The bridge's word first: a room
    session has dialled, or the bridge has asked for news more than once or lately (the
    constants' note), or a session holds the engine -- whatever the hardware says (a
    bridge started by hand, a card that was a moment away). Then the hardware's
    (_no_room_mic, on a thread: it runs systemctl): no room mic, said twice
    CARD_RECHECK_SECS apart, is False with no more wait. Otherwise the bridge is given
    BRIDGE_WAIT_SECS more. False: nobody to take an ask, and three would only keep the
    box waiting (#558)."""
    global _no_mic_why
    from teaport_brain import session_arbiter as arb

    def bridge() -> bool:
        return _bridge_heard() or arb.ARBITER.status()["active"]
    _no_mic_why = ""
    if bridge():
        return True
    if await asyncio.to_thread(_no_room_mic):
        await sleep(CARD_RECHECK_SECS)
        if bridge():
            return True
        gone = await asyncio.to_thread(_no_room_mic)
        if bridge():  # a dial during the second look still wins
            return True
        if gone:
            return False  # no card, no bridge, said twice: nothing to wait for
    _no_mic_why = ""
    waited = 0.0
    while True:
        if bridge():
            return True
        if waited >= BRIDGE_WAIT_SECS:
            return False
        await sleep(BRIDGE_POLL_SECS)
        waited += BRIDGE_POLL_SECS


# Who starts first boot (#457). drive() -- a task of the brain's own from start-up
# (gateway_server's lifespan) -- is the only one that decides (due()). Once it is due, it
# waits for the engine (a room session needs its STT: the bridge's first session at boot
# ended for want of it), then hands the setup to the room's session: the one up already
# (a wake-word room asleep, a room nobody has spoken to yet), or one it asks the bridge
# for (want_room), up to ROOM_ASKS asks of ROOM_WAIT_SECS each. The session takes it in
# its own task (run: the setup's lines are that session's), so drive() only hands over.
# No room session took it: the box has no room mic that answers (no card, no bridge, a
# room without spoken setup), and the setup network starts without a voice
# (_start_headless): its screen shows the network's name, password and code
# (wifi_setup.py), and its own time limit puts things back -- unless a conversation or a
# call holds the box at that moment (a LAN with no internet reads as offline too), which
# it would cut off its network unannounced: then not before the brain starts again. Still
# one try a boot: due() marked this one tried before
# any of this. A look that cannot tell yet -- no setup unit (a factory box's claim writes
# it seconds after the brain starts), no connectivity check configured, or no two
# readings that agree (NetworkManager not answering as the brain starts) -- is looked at
# again, RETRY_SECS apart, for RETRY_FOR_SECS after the brain started (#472); before,
# once-a-start latches took the first, transient answer for the boot's.
RETRY_SECS = (30.0, 60.0, 120.0, 300.0)
# Since the driver started, by the clock (a look's own readings count too): no new look
# begins after it.
RETRY_FOR_SECS = 1800.0
ENGINE_WAIT_SECS = 300.0
ENGINE_POLL_SECS = 5.0
ROOM_WAIT_SECS = 45.0
ROOM_ASKS = 3
# What says a room mic is there (_room_mic_listens): a room session has dialled the brain
# since it started (a wake-word bridge dials again after each session its STT ended, at
# most local_audio.RETRY_MAX_SECS, 60 s, apart: the engine still loading at boot, a brain
# restart's redial), or the bridge has asked for news (/talk/status) more than once, or
# within BRIDGE_SEEN_SECS (it polls every local_audio.WANTED_POLL_SECS, 3 s, while its
# card is open and it waits for a voice). One ask at its start and nothing since is a
# bridge with no card (it waits for one, asking nothing). None of these: waited for at
# most BRIDGE_WAIT_SECS more, past the bridge's longest retry wait, then no room mic.
BRIDGE_SEEN_SECS = 15.0
BRIDGE_WAIT_SECS = 75.0
BRIDGE_POLL_SECS = 1.0
# How long a room session may take to say the welcome and start the unit
# (begin_first_boot) before drive() stops waiting -- and stops: it may have started.
HANDOVER_SECS = 120.0
# How long drive() waits out the slot changing hands before it looks (_settled): an end
# takes up to session_arbiter.END_WAIT_SECS, a resume its "where were we?".
SETTLE_WAIT_SECS = 30.0
SETTLE_POLL_SECS = 0.25
# How a room session answered the hand-over (_Room.answer).
STARTED, BUSY, GONE, FAILED = "started", "busy", "gone", "failed"


class _Room:
    """A room session first boot's setup can go to (run), and the hand-over: drive()
    resolves `turn`, the session `answer`."""

    def __init__(self, session):
        loop = asyncio.get_running_loop()
        self.session = session
        self.turn: asyncio.Future = loop.create_future()
        self.answer: asyncio.Future = loop.create_future()

    def live(self) -> bool:
        return not self.answer.done() and not _finished(self.session)

    def answered(self, how: str) -> None:
        if not self.answer.done():
            self.answer.set_result(how)


_room: _Room | None = None
_room_came: asyncio.Event | None = None  # drive()'s, while it waits for a room session
_driving = False
# drive() has been, in this process: it decided this boot, or gave up looking
# (RETRY_FOR_SECS); not looked at again before the next start of the brain.
_driven = False


def _offer(room: _Room) -> None:
    global _room
    _room = room
    room_answered()  # a room session came: an ask for one is answered
    if _room_came is not None:
        _room_came.set()


def _withdraw(room: _Room) -> None:
    global _room
    if _room is room:
        _room = None


def listening() -> bool:
    """Should a room session offer itself to first boot (run)? While first boot could be
    due, and while drive() is at work (which has marked this boot tried by then): not
    once it is done, so no room session that comes after waits on a hand-over that will
    not come (one that came before waits until it ends, cancelled with it)."""
    return ENABLED and is_new() and (_driving or not (_driven or tried_this_boot()))


async def drive(connectivity=None, sleep=asyncio.sleep, engine_up=None,
                headless=None, busy=None, taken=None, mic=None) -> bool:
    """drive_once(), then -- a voiceless setup started -- its end followed (_follow_headless:
    the screen's "try again" after a timeout), in this task, so the brain's stop cancels
    it with the driver. The driver is done (listening() says so) while it follows."""
    started = await drive_once(connectivity, sleep, engine_up, headless, busy, taken, mic)
    global _headless_run
    run, _headless_run = _headless_run, None
    if started and run is not None:
        await _follow_headless(run["before"], sleep)
    return started


async def drive_once(connectivity=None, sleep=asyncio.sleep, engine_up=None,
                     headless=None, busy=None, taken=None, mic=None) -> bool:
    """First boot, from the brain's start-up: when due, hand the setup to a room session,
    or start it with no voice (above) -- never under a conversation or a call: the setup
    network would take the box off the network they are on. The voiceless start needs
    no conversation at all on the box (`busy`); the room session's, none but its own
    (`taken`): a room in its own conversation says the welcome itself, while one on hold
    for a call would play it into the hold and start the network under the call. Each
    looks once, after the slot has stopped changing hands (_settled), and a busy box
    means not before the brain starts again. A look that could not tell yet is taken
    again (RETRY_SECS, _attempt). True when this started setup mode, either way. Runs as a task nobody awaits, so whatever
    goes wrong is logged here. `mic`: an async callable of `sleep`, whether a room mic
    could answer an ask (_room_mic_listens)."""
    global _driving, _room_came, _driven
    if not could_be_due():
        return False
    _driving, _room_came = True, asyncio.Event()
    try:
        start, tries = _clock(), 0
        while True:
            outcome = await _attempt(connectivity, sleep, engine_up, headless, busy, taken, mic)
            if outcome is not None:
                return outcome
            if not could_be_due():
                return False  # online, set up or tried meanwhile
            took = _clock() - start
            if took >= RETRY_FOR_SECS:
                logger.warning(f"first boot: could not tell for {took:.0f} s — not going "
                               "into setup mode before the brain starts again")
                return False
            delay = min(RETRY_SECS[min(tries, len(RETRY_SECS) - 1)], RETRY_FOR_SECS - took)
            tries += 1
            logger.info(f"first boot: looking again in {delay:.0f} s")
            await sleep(delay)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 — a task nobody awaits: say what went wrong
        logger.exception("first boot: could not go into setup mode")
        return False
    finally:
        _driving, _room_came, _driven = False, None, True
        room_answered()


async def _attempt(connectivity, sleep, engine_up, headless, busy, taken, mic=None) -> bool | None:
    """One look, and what follows it when due: True when setup mode started, False when
    this boot is decided without it, None when it could not tell yet (drive looks again).
    The rules for a call, a hold or a changing slot are #467's: any of them decides. Due,
    the screen says setup is getting ready until the setup network's own screen takes
    over, or is cleared when setup mode does not start after all (_GettingReady)."""
    gone = wifi_voice.missing()
    if gone:
        logger.info(f"first boot: no Wi-Fi setup unit yet ({', '.join(gone)} missing)")
        return None
    look = await _look(connectivity, sleep)
    if look != DUE:
        return None if look == UNDECIDED else False
    ready = _GettingReady()
    started = False
    try:
        started = await _set_up(sleep, engine_up, headless, busy, taken, mic)
        return started
    finally:
        ready.done(started)


async def _set_up(sleep, engine_up, headless, busy, taken, mic) -> bool:
    """Due: the room session's setup, or the voiceless one (_attempt)."""
    if _room is None and not await (mic or _room_mic_listens)(sleep):
        # Nobody to ask: no engine to wait for either (the setup network needs none).
        logger.info("first boot: no room mic is listening ("
                    + (_no_mic_why or "no room session has dialled the brain, and the local "
                       "audio bridge has not asked it for news but once: no sound card, or "
                       "no bridge") + ") — not asking it for a session")
        return await _headless_now(sleep, busy, headless)
    await _engine(engine_up or _engine_answers, sleep)
    for _ in range(ROOM_ASKS):
        if not is_new():
            return False  # online meanwhile (watch() wrote the marker)
        room = await _a_room()
        if room is None:
            continue
        if not await _settled(sleep):
            return False
        if not is_new():
            return False  # online while the room session came, or the slot settled
        if (taken or _taken_by_another)():
            logger.info("first boot: a call or another conversation has the box — not "
                        "handing the room session the setup")
            return False
        how = await _hand_over(room)
        if how != GONE:
            return how == STARTED
    return await _headless_now(sleep, busy, headless)


async def _headless_now(sleep, busy, headless) -> bool:
    """No room session takes the setup: the setup network with no voice -- unless the
    box is in a conversation or a call, or online meanwhile."""
    room_answered()  # no more asks: a late dial would open a session nobody waits for
    if not await _settled(sleep) or not is_new():
        return False
    if (busy or _box_busy)():
        logger.info("first boot: no room session took the setup, and the box is in a "
                    "conversation or a call — not taking it off its network")
        return False
    return await (headless or _start_headless)()


def _box_busy() -> bool:
    """A conversation is live (a room session in use, Talk, a call on hold) or a call is
    in or asking (session_arbiter)."""
    from teaport_brain import session_arbiter as arb
    status = arb.ARBITER.status()
    return bool(status["live"] or status["call"])


async def _settled(sleep) -> bool:
    """Wait out the slot changing hands (session_arbiter's settling: a sleeping room being
    ended for Talk, a conversation going on hold or coming back from it), when status()
    shows the before or the after. False when it has not within SETTLE_WAIT_SECS."""
    waited = 0.0
    while _settling():
        if waited >= SETTLE_WAIT_SECS:
            logger.info(f"first boot: the box is still changing conversations after "
                        f"{SETTLE_WAIT_SECS:g} s — taking it as busy")
            return False
        await sleep(SETTLE_POLL_SECS)
        waited += SETTLE_POLL_SECS
    return True


def _settling() -> bool:
    from teaport_brain import session_arbiter as arb
    return arb.ARBITER.settling()


def _taken_by_another() -> bool:
    """Something other than the room's own session has the box: a call in or asking, a
    conversation on hold for one, or a live Talk session (session_arbiter)."""
    from teaport_brain import session_arbiter as arb
    status = arb.ARBITER.status()
    return bool(status["call"] or status["held"]
                or (status["live"] and status["holder"] != arb.ROOM))


async def _engine(up, sleep) -> bool:
    """Wait for the speech engine to answer: ENGINE_WAIT_SECS of waiting between looks at
    most (each look takes up to a second more). A room session without its STT ends
    before it begins. Late, it goes on all the same (a box without a room mic needs no
    engine for its setup network)."""
    waited = 0.0
    while not await up():
        if waited >= ENGINE_WAIT_SECS:
            logger.warning(f"first boot: the speech engine is not answering after "
                           f"{ENGINE_WAIT_SECS:g} s — going on without it")
            return False
        await sleep(ENGINE_POLL_SECS)
        waited += ENGINE_POLL_SECS
    return True


async def _engine_answers() -> bool:
    """The engine answers its voice list (engine_tts.served_voices: kept once it has)."""
    from teaport_brain import engine_tts
    return await asyncio.to_thread(engine_tts.served_voices, 1.0, True) is not None


async def _a_room() -> _Room | None:
    """The room session that is up, or the one the bridge opens when asked (want_room)
    within ROOM_WAIT_SECS; None when none came, or it went again at once."""
    assert _room_came is not None
    _room_came.clear()
    if _room is not None and _room.live():
        return _room
    want_room("first-boot setup")
    logger.info("first boot: asking the room mic for a session")
    try:
        await asyncio.wait_for(_room_came.wait(), ROOM_WAIT_SECS)
    except asyncio.TimeoutError:
        logger.info(f"first boot: no room session came within {ROOM_WAIT_SECS:g} s")
        return None
    return _room if _room is not None and _room.live() else None


async def _hand_over(room: _Room) -> str:
    """Give the room session the setup (run) and hear how it went (STARTED, BUSY, GONE,
    FAILED). One that does not say within HANDOVER_SECS counts as FAILED: it may have
    started, and a second start would only fight it. The HANDOVER_SECS count from when the
    boot logo is gone: the session says nothing while it shows (run), and a long logo must
    not have the driver give up -- clearing "Getting ready" -- while the session goes on."""
    if not room.turn.done():
        room.turn.set_result(None)
    from teaport_brain import agent_ready
    while not room.answer.done() and display.boot_logo_up():
        await asyncio.wait([room.answer], timeout=agent_ready.LOGO_POLL_S)
    try:
        how = await asyncio.wait_for(asyncio.shield(room.answer), HANDOVER_SECS)
    except asyncio.TimeoutError:
        logger.warning("first boot: the room session has not said how its setup went — "
                       "leaving it to it")
        return FAILED
    if how == GONE:
        logger.info("first boot: the room session ended before its setup began")
    return how


def _box_language() -> str:
    """The catalog the box's own voice speaks (TTS_LANGUAGE, else its TTS_VOICE): the
    language the setup network's screens begin in when no session hands them one."""
    from teaport_brain import i18n
    return i18n.voice_lang(setting("TTS_VOICE"), setting("TTS_LANGUAGE"))


async def _start_headless() -> bool:
    """The setup network with no voice to go with it: its screen shows the way
    (wifi_setup.py). True when it started; drive() then follows it to its end
    (_follow_headless)."""
    global _headless_run
    logger.info("first boot: no room session took the setup — starting the setup "
                "network without a voice; the screen shows the way")
    from teaport_brain.wifi_setup import hand_language
    try:
        await asyncio.to_thread(hand_language, _box_language())
    except OSError as e:
        logger.warning(f"first boot: could not hand the screens their language: {e}")
    before = _status_mark()
    rc, err = await wifi_voice._run_helper("restart", wifi_voice.UNIT)
    if rc != 0:
        logger.warning(f"first boot: could not start {wifi_voice.UNIT}: {err}")
        return False
    _headless_run = {"before": before}
    return True


# ---- the screen while setup gets ready, and after a voiceless one ends (#558) -----------

def _new_screen(screen_id: str) -> display.Screen:
    return display.Screen(screen_id)


def _screen_text(screen: display.Screen) -> display.ScreenText:
    """display's rule for a screen of the brain's own, in the box's voice's language."""
    from teaport_brain import i18n
    return display.ScreenText(screen.draws("unicode"), i18n.get(_box_language()))


class _GettingReady:
    """ "Setup mode / Getting ready", from the decision on (_attempt), held over the face
    under the setup unit's own screen id (wifi_setup.SCREEN_ID) until done(): left to the
    unit when setup mode started (it shows the same words while it scans, then the
    network's details, in this screen's place), else taken down. A screen that cannot be
    shown changes nothing else."""

    def __init__(self):
        self.screen: display.Screen | None = None
        try:
            screen = _new_screen(wifi_setup.SCREEN_ID)
            s = _screen_text(screen)
            screen.show(s.p("screen", "Setup mode"), [s.p("screen", "Getting ready")])
            self.screen = screen
        except Exception as e:  # noqa: BLE001 — the screen is a courtesy, setup goes on
            logger.warning(f"first boot: could not show that setup is getting ready: {e!r}")

    def done(self, started: bool) -> None:
        if self.screen is not None:
            self.screen.close(take_down=not started)
            self.screen = None


# A voiceless setup started by _start_headless: {"before": the status file's (run id,
# time) before it, None for no file}, which drive() takes to follow the run
# (_follow_headless). None: none to follow.
_headless_run: dict | None = None
# How often the follower reads the status file, how long it waits for the run's first
# word, and how often it asks whether the unit is still there.
FOLLOW_POLL_SECS = 2.0
FOLLOW_START_SECS = 120.0
FOLLOW_ALIVE_SECS = 30.0
# The screen after a voiceless setup timed out on a box still new: the next boot starts
# setup again (one try a boot), and with no voice, unplugging it is the way (#558).
AGAIN_SCREEN_ID = "first-boot"


def _status_mark() -> tuple | None:
    """What the setup unit's status file says before a run: its (run id, time), so the
    follower takes only this run's news (wifi_voice reads it the same way)."""
    old = wifi_voice.read_status()
    return (old.get("run_id"), old.get("time")) if old else None


async def _follow_headless(before, sleep=asyncio.sleep, alive=None) -> str | None:
    """Follow a voiceless setup to its end: its last phase (connected, timeout, stopped,
    error), or None when the unit never said or went without a word. A timeout on a box
    still new puts the "try again" screen up (_again); connected, a Settings code
    (_settings_on_screen)."""
    alive = alive or wifi_voice._unit_active
    started = checked = _clock()
    seen = False
    while True:
        await sleep(FOLLOW_POLL_SECS)
        status = wifi_voice.read_status()
        if status is not None and (status.get("run_id"), status.get("time")) != before:
            seen = True
            phase = status.get("phase")
            if phase in ("connected", "timeout", "stopped", "error"):
                logger.info(f"first boot: the voiceless setup ended: {phase}")
                if phase == "timeout" and is_new():
                    await _again(sleep)
                elif phase == "connected":
                    # The voice the setup page set is taken by the brain's one watcher of
                    # this status (box_voice.watch, #558), as for every setup.
                    await _settings_on_screen(sleep)
                return phase
        now = _clock()
        if not seen and now - started > FOLLOW_START_SECS:
            logger.warning(f"first boot: the voiceless setup said nothing in "
                           f"{FOLLOW_START_SECS:g} s — not following it")
            return None
        if seen and now - checked >= FOLLOW_ALIVE_SECS:
            checked = now
            if await alive() is False:
                status = wifi_voice.read_status()
                if (status is None or status.get("phase") not in
                        ("connected", "timeout", "stopped", "error")):
                    logger.warning("first boot: the voiceless setup's unit is gone without "
                                   "a word")
                    return None


async def _settings_on_screen(sleep) -> None:
    """A voiceless setup connected: once the unit's "Connected to" has had its seconds,
    the screen shows a Settings code (settings_access.show_code) -- the QR code the
    phrase "open my settings" would show, for an owner who has no voice to say it, to add
    an AI account or pair Talk (#558). Where the box has a Settings site and a screen that
    draws the code; the code is the phrase's, five minutes, once -- one live already (asked
    for in the seconds before) shown again, never replaced."""
    from teaport_brain import pairing, settings_access
    await sleep(wifi_setup.CONNECTED_SCREEN_SECS)
    if not settings_access.available() or not settings_access.screen_shows_codes():
        return
    try:
        _, shown = settings_access.show_code(again=True)
    except pairing.PairingUnavailable as e:
        logger.info(f"first boot: no Settings code after setup: {e.reason}")
        return
    if shown:
        logger.info("first boot: setup connected with no voice — a Settings code is on "
                    "the screen")


async def _again(sleep) -> None:
    """The voiceless setup timed out (it had a network to put back, so it had a time
    limit): the screen says how to try again -- the next boot does, while the box is new
    -- until the box is online after all (the watcher writes the marker)."""
    logger.info("first boot: setup timed out with no voice — the screen says to unplug "
                "the box and plug it back in to try again")
    screen = _new_screen(AGAIN_SCREEN_ID)
    try:
        while is_new():
            s = _screen_text(screen)
            screen.show(s.p("screen", "Setup mode"),
                        [s.p("screen", "Timed out"), s.p("screen", "Unplug Teaport,"),
                         s.p("screen", "plug it back in")])
            await sleep(WATCH_SECS)
    finally:
        screen.close()
