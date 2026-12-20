#
# teaport — the box's voice language (#558): set by the setup page, with its wake phrase.
#
# The voice IS the language. The brain sends the engine only the voice id, and the
# engine's G2P follows its first letter (i18n.VOICE_PREFIX_ESPEAK); the brain's own lines
# (the catalogs), its fillers and spoken patterns, and the model's "reply in" directive
# follow the voice too, and the speech recognizer hears any language by itself. So
# setting the box's language is setting TTS_VOICE:
#
#   - The setup page's language (the phone's, or the one picked on the page) names a
#     voice (voices.SETUP_LANGUAGES: English, Spanish, Italian; Mandarin held), and the
#     page lists that language's voices, named (voices.choices, voices.label; the first
#     preselected), each with a preview clip where one ships. Under the picker the
#     page says what the box will speak (line()): English, said as such, for a language
#     with no voice yet. Its screens and the page stay in the page's language either way.
#   - Once a join through the page has put the box online, the setup unit writes that
#     voice into brain.env (apply()), through config_apply's `write` verb as root (the
#     sudoers line that already names that helper with any argument) -- only while
#     brain.env sets neither TTS_VOICE nor TTS_LANGUAGE: a later setup from a phone in
#     another language does not undo the owner's choice (Settings' fields change it).
#     Not before: a setup that never connects changes nothing. A page language with no
#     voice writes nothing, so a later setup in an offered language still sets one.
#     "Unset" is the factory state: nothing ships TTS_VOICE in brain.env (install.sh,
#     the brain .deb and the factory's provisioning and seal write neither; af_heart is
#     only the schema's default), so a box's first setup sets it, and from then on the
#     line in brain.env is the choice a later setup keeps (tests/test_box_voice.py).
#   - The brain, reading the "connected" status (its `voice`), takes the voice into its
#     own environment (adopt()), which every session reads as it starts, and switches the
#     session that ran the setup to it at once (wifi_voice.py): the "connected" line and
#     all after it are in the new language. No restart: a brain started later reads
#     brain.env.
#
# The wake phrase follows the voice (wake_phrase()): while LOCAL_AUDIO_WAKE_WORDS is
# unset, the room wakes on the voice language's phrase (voices.wake_phrase; English for a
# voice of any other language). The local audio bridge reads its settings only as it
# starts, so it does not pick the phrase: it asks the brain for the voice's
# (local_audio._url's ?wake_by_voice=1), and the brain picks it for each session from the
# box's voice then (gateway_server.wake_gate_for) -- and for the session that ran the
# setup, at the switch (agent_session). So the new phrase works from the moment the box
# is connected, with no bridge restart (one would cut the "connected" line: the line is
# spoken over the bridge's session). A phrase the owner set, or none ("": the voice wake),
# is never replaced. The owner is told it: on the joining page, on the "connected" screen,
# and in the spoken "connected" line (wifi_setup.py, wifi_voice.py).
#
# Standard library only (settings' loguru aside): the setup unit imports it, on a box
# short of memory.
#
import asyncio
import hashlib
import json
import os
import subprocess
import time
import weakref
from typing import NamedTuple

from loguru import logger

from teaport_brain import box_timezone, i18n, settings, voices, wake_words

ETC = "/etc/teaport"
BRAIN_ENV = os.path.join(ETC, "brain.env")
# The bridge's own (its unit loads brain.env, then this): absent, the box has no bridge.
LOCAL_AUDIO_ENV = os.path.join(ETC, "local-audio.env")
# A voice set in brain.env: either is the owner's choice (TTS_LANGUAGE overrides a voice's).
CHOICE = ("TTS_VOICE", "TTS_LANGUAGE")
# Past config_apply's write (a few file operations) with room for sudo and the system
# python's start.
APPLY_SECS = 30
# apply()'s answer when brain.env already sets a voice.
CHOSEN = "the box has a voice already"
# How many times apply() reads again after the helper said the file changed meanwhile.
RETRIES = 3
# How often the brain's watcher looks at the setup unit's status file (watch()).
WATCH_SECS = 2.0


def read_env(path: str) -> dict[str, str] | None:
    """An env file's settings as its unit reads them (settings.parse_env), or None when it
    is absent or cannot be read: nothing can be told from it."""
    try:
        with open(path, encoding="utf-8") as f:
            return settings.parse_env(f.read())
    except (OSError, ValueError):
        return None


def chosen(brain_env: dict[str, str]) -> bool:
    """brain.env sets the box's voice (TTS_VOICE or TTS_LANGUAGE, as setting() reads them)."""
    return any(settings.normalize(settings.ROWS[n], brain_env.get(n)) is not None for n in CHOICE)


class Plan(NamedTuple):
    """What setup does with the voice, for a page in one language."""
    voice: str | None   # the voice it sets; None: it sets none
    lang: str           # the catalog the box speaks once it is set up
    missing: bool       # the page's language has no voice: the box keeps speaking English


def plan(page_lang: str, brain_env: dict[str, str] | None, served=None) -> Plan:
    """The voice for a setup from a page in `page_lang`, given brain.env (None: it cannot
    be read, and nothing is set: the box speaks the voice it started with, its unit's
    environment). A voice already in brain.env stays; else the page language's first
    (voices.default; the page may pick another of its voices), if it has any; else the
    default, English. `served`: the voices the engine's model holds (voices.offered)."""
    if brain_env is not None and not chosen(brain_env):
        voice = voices.default(page_lang, served)
        if voice:
            return Plan(voice, i18n.voice_lang(voice), False)
    return Plan(None, speaks(brain_env), brain_env is not None and not chosen(brain_env))


def speaks(brain_env: dict[str, str] | None) -> str:
    """The catalog the box speaks now: brain.env's voice (None: it cannot be read, and
    the box speaks the one its process started with, os.environ's)."""
    env = os.environ if brain_env is None else brain_env
    return i18n.voice_lang(settings.setting("TTS_VOICE", env=env),
                           settings.setting("TTS_LANGUAGE", env=env))


def language_name(t: i18n.T, lang: str) -> str:
    """A voice's language, named in t's language (the languages a voice speaks); any
    other catalog (a TTS_LANGUAGE set by hand) by its own name."""
    names = {
        "en": t.p("language", "English"), "es": t.p("language", "Spanish"),
        "it": t.p("language", "Italian"), "zh": t.p("language", "Mandarin Chinese"),
        "fr": t.p("language", "French"), "pt_BR": t.p("language", "Portuguese"),
        "hi": t.p("language", "Hindi"), "ja": t.p("language", "Japanese"),
    }
    return names.get(lang) or i18n.ENDONYMS.get(lang, lang)


def line(t: i18n.T, p: Plan) -> str:
    """The setup page's line under its picker: what the box will speak, in t's language."""
    if p.missing:
        return t._("Teaport will speak English: this language isn't available as a voice yet.")
    return t._("Teaport will speak {language}.").format(language=language_name(t, p.lang))


def wake_phrase(brain_env: dict[str, str] | None, local_audio: dict[str, str] | None,
                lang: str) -> str | None:
    """The phrase the room wakes on, for the owner to be told, with the box speaking
    catalog `lang`: LOCAL_AUDIO_WAKE_WORDS's first phrase as written, or, unset, the
    language's (voices.wake_phrase). None without a bridge on the box (no local-audio.env),
    or with none ("": the voice wake, no phrase to say)."""
    if local_audio is None:
        return None
    # The bridge's environment: brain.env, then its own file over it (its unit's order).
    words = settings.setting("LOCAL_AUDIO_WAKE_WORDS", default=None,
                             env={**(brain_env or {}), **local_audio})
    if words is None:
        return voices.wake_phrase(lang)
    return next((p for p in wake_words.split_phrases(words) if wake_words.normalize(p)[0]), None)


def digest(text: str) -> str:
    """A file text's SHA-256, as config_apply's --base takes it (config_apply.digest)."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


# config_apply's exit for a --base write whose file changed (config_apply.CHANGED; the
# helper is not imported here: it is the root-owned copy that runs).
_CHANGED = 3


def apply(voice: str, path: str = BRAIN_ENV, run=subprocess.run) -> tuple[bool, str]:
    """Write TTS_VOICE=`voice` into brain.env, through config_apply as root: (done, why
    not). Read again here, right before the write: a voice chosen meanwhile (Settings)
    stays (CHOSEN), and every other line is kept as it is (settings.render_env). The write
    names the text it was made from (--base): a Settings save that lands between this read
    and the write is not overwritten -- the helper refuses, under its lock, and this reads
    again (RETRIES)."""
    why = "the file kept changing"
    for _ in range(RETRIES):
        try:
            text = _read(path)
        except (OSError, ValueError) as e:
            return False, f"brain.env cannot be read ({type(e).__name__})"
        if chosen(settings.parse_env(text)):
            return False, CHOSEN
        try:
            p = run(["sudo", "-n", box_timezone.SYSTEM_PYTHON, box_timezone.APPLY_HELPER,
                     "write", "brain.env", "--base", digest(text)],
                    input=settings.render_env(text, {"TTS_VOICE": voice}),
                    capture_output=True, text=True, timeout=APPLY_SECS)
        except (OSError, subprocess.SubprocessError) as e:
            return False, type(e).__name__
        if p.returncode == 0:
            return True, ""
        why = ((p.stderr or p.stdout or "").strip().splitlines() or ["failed"])[-1]
        if p.returncode != _CHANGED:
            return False, why
    return False, why


# ------------------------------------------------------------------ the brain's side
#
# A voice set for the box -- by a setup's "connected" status (adopt), or by Settings'
# Voice card -- is the box's at once (set_box_voice): this process's environment, which
# every session reads as it starts, and every open session that speaks the box's voice
# (follow): the room's above all, which the bridge keeps open, asleep, for hours, so its
# replies and its wake phrase would otherwise stay the old ones until it ends. A session
# that named a voice of its own (?voice=, a bridge's TEAPORT_VOICE) is not one of them.

_FOLLOWING: "weakref.WeakSet" = weakref.WeakSet()
# The setup runs whose voice was taken ((run_id, time)): each is taken once.
_ADOPTED: set = set()


def follow(session) -> None:
    """`session` (its follow_box_voice(voice)) speaks the box's voice: a voice set for the
    box switches it. Held weakly: a session gone is forgotten."""
    _FOLLOWING.add(session)


def set_box_voice(voice: str, environ=os.environ) -> int:
    """`voice` is the box's from now on, in this process: its environment (TTS_VOICE, and
    no TTS_LANGUAGE to override it) and each open session that follows it. How many
    sessions switched."""
    environ["TTS_VOICE"] = voice
    environ.pop("TTS_LANGUAGE", None)
    switched = 0
    for session in list(_FOLLOWING):
        try:
            session.follow_box_voice(voice)
            switched += 1
        except Exception as e:  # noqa: BLE001 -- one session's trouble is not the others'
            logger.warning(f"box voice: a session did not follow {voice} ({type(e).__name__}: "
                           f"{e})")
    return switched


def adopt(status: dict, environ=os.environ, brain_env: str = BRAIN_ENV) -> str | None:
    """The voice a setup's "connected" status says it set: the box's (set_box_voice), once
    per run -- whoever sees the status first (the watcher, or the session that ran the
    setup, before its "connected" line), never again from the same status. Not when
    brain.env (`brain_env`, read now) no longer names it: a voice chosen in Settings
    since stands. Only a voice setup sets (voices.setup_voice): the status file is the
    unit's, but nothing else is taken from it. Returns it, or None."""
    voice = status.get("voice")
    if status.get("phase") != "connected" or not isinstance(voice, str) \
            or not voices.setup_voice(voice):
        return None
    now = read_env(brain_env)
    if now is not None and settings.normalize(settings.ROWS["TTS_VOICE"], now.get("TTS_VOICE")) != voice:
        return None
    run = (status.get("run_id"), status.get("time"))
    if run not in _ADOPTED:
        _ADOPTED.add(run)
        set_box_voice(voice, environ)
    return voice


def _status(path: str) -> dict | None:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def process_started() -> float:
    """When this process started (wall clock): /proc's start time after boot, else this
    module's import -- what os.environ (brain.env at exec) is as old as."""
    try:
        with open("/proc/self/stat", encoding="ascii") as f:
            ticks = int(f.read().rsplit(")", 1)[1].split()[19])
        with open("/proc/stat", encoding="ascii") as f:
            boot = next(int(line.split()[1]) for line in f if line.startswith("btime "))
        return boot + ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError, StopIteration):
        return _IMPORTED


_IMPORTED = time.time()


async def watch(path: str, poll: float = WATCH_SECS, started: float | None = None) -> None:
    """The brain's one watcher of the setup unit's status (wifi_voice.STATUS_PATH): every
    run's "connected" with a voice is adopted, whoever started the run -- a spoken setup
    (whose session may end before it connects), the headless first boot, Settings' Wi-Fi
    card. A status written before this process `started` (process_started) is not taken:
    the process read brain.env as it started, so it has that voice already, and
    Settings may have changed it since; one written after is news even if it is there
    at the first look. A stat every `poll` seconds; the file is read only when it
    changed."""
    started = process_started() if started is None else started
    seen = None
    while True:
        try:
            stamp = os.stat(path).st_mtime_ns
        except OSError:
            stamp = None
        if stamp is not None and stamp != seen:
            seen = stamp
            status = _status(path)
            fresh = status is not None and isinstance(status.get("time"), (int, float)) \
                and status["time"] >= started
            if fresh:
                adopt(status)
        await asyncio.sleep(poll)
