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
import os
import subprocess
from typing import NamedTuple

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
    env = os.environ if brain_env is None else brain_env
    lang = i18n.voice_lang(settings.setting("TTS_VOICE", env=env),
                           settings.setting("TTS_LANGUAGE", env=env))
    return Plan(None, lang, brain_env is not None and not chosen(brain_env))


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


def apply(voice: str, path: str = BRAIN_ENV, run=subprocess.run) -> tuple[bool, str]:
    """Write TTS_VOICE=`voice` into brain.env, through config_apply as root: (done, why
    not). Read again here, right before the write: a voice chosen meanwhile (Settings)
    stays (CHOSEN), and every other line is kept as it is (settings.render_env)."""
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except (OSError, ValueError) as e:
        return False, f"brain.env cannot be read ({type(e).__name__})"
    if chosen(settings.parse_env(text)):
        return False, CHOSEN
    try:
        p = run(["sudo", "-n", box_timezone.SYSTEM_PYTHON, box_timezone.APPLY_HELPER,
                 "write", "brain.env"], input=settings.render_env(text, {"TTS_VOICE": voice}),
                capture_output=True, text=True, timeout=APPLY_SECS)
    except (OSError, subprocess.SubprocessError) as e:
        return False, type(e).__name__
    if p.returncode != 0:
        return False, ((p.stderr or p.stdout or "").strip().splitlines() or ["failed"])[-1]
    return True, ""


def adopt(status: dict, environ=os.environ) -> str | None:
    """The brain's side: the voice a "connected" setup status says it set, taken into this
    process's environment (every session reads TTS_VOICE as it starts). Only a voice setup
    sets (voices.setup_voice): the status file is the unit's, but nothing else is taken
    from it. Returns it, or None."""
    voice = status.get("voice")
    if not isinstance(voice, str) or not voices.setup_voice(voice):
        return None
    environ["TTS_VOICE"] = voice
    return voice
