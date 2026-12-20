#
# teaport — the engine's voices, and the ones the box can be set up to speak (#558).
#
# One place for the voice inventory (ENGINE_VOICES: the list_voices / switch_voice tools
# read it through engine_tts), for the languages setup offers (SETUP_LANGUAGES), and for
# the voice list the setup page and Settings' Voice card both show (choices(), with
# label() for each voice's name in the reader's language). Standard library only (with
# i18n): the setup unit imports it, on a box short of memory, and engine_tts, which keeps
# the brain's cached answer to "which voices does the engine's model hold" (its
# served_voices; the setup unit asks once itself, fetch_served()).
#
# A voice's preview is a short clip of it (preview(): static files in voice_clips/, made
# by tools/make_voice_clips.py through an engine running the pinned model, so each carries
# the engine's AI watermark like any other speech it makes; its manifest names that model,
# and tests/test_voices.py fails when the pin moves, which is when the maintainer runs the
# script again on a GPU host). A voice with no clip has no play button.
#
import json
import os
import urllib.request

from teaport_brain import i18n

# Voice inventory of the engine GGUF (all 54 upstream voices; the four male-Mandarin
# zm_* packs were added with teaport-engine PR #122). Grouped by the language the
# prefix letter implies.
ENGINE_VOICES = {
    "en-us": ["af_heart", "af_alloy", "af_aoede", "af_bella", "af_jessica",
              "af_kore", "af_nicole", "af_nova", "af_river", "af_sarah", "af_sky",
              "am_adam", "am_echo", "am_eric", "am_fenrir", "am_liam",
              "am_michael", "am_onyx", "am_puck", "am_santa"],
    "en-gb": ["bf_alice", "bf_emma", "bf_isabella", "bf_lily",
              "bm_daniel", "bm_fable", "bm_george", "bm_lewis"],
    "es": ["ef_dora", "em_alex", "em_santa"],
    "fr-fr": ["ff_siwis"],
    "hi": ["hf_alpha", "hf_beta", "hm_omega", "hm_psi"],
    "it": ["if_sara", "im_nicola"],
    "ja": ["jf_alpha", "jf_gongitsune", "jf_nezumi", "jf_tebukuro", "jm_kumo"],
    "pt-br": ["pf_dora", "pm_alex", "pm_santa"],
    "cmn": ["zf_xiaobei", "zf_xiaoni", "zf_xiaoxiao", "zf_xiaoyi",
            "zm_yunjian", "zm_yunxi", "zm_yunxia", "zm_yunyang"],
}

# Names a voice is called by in conversation, where its id would be read out as letters.
# Mandarin only for now: in a Mandarin reply the model spoke "zf_xiaobei" as a garbled
# run of letter sounds and the caller could not tell the voices apart (teaport#415).
# These are the Azure neural voices the packs are named after (the Kokoro voice list
# gives no names); to confirm with a native speaker.
VOICE_NAMES = {
    "zf_xiaobei": "晓北", "zf_xiaoni": "晓妮", "zf_xiaoxiao": "晓晓", "zf_xiaoyi": "晓伊",
    "zm_yunjian": "云健", "zm_yunxi": "云希", "zm_yunxia": "云夏", "zm_yunyang": "云扬",
}

LANG_NAMES = {
    "en-us": "English (US)", "en-gb": "English (UK)", "es": "Spanish",
    "fr-fr": "French", "hi": "Hindi", "it": "Italian", "ja": "Japanese",
    "pt-br": "Portuguese", "cmn": "Chinese (Mandarin)",
}

# The languages the box can be set up to speak (box_voice.py): (the room's wake phrases
# while LOCAL_AUDIO_WAKE_WORDS is unset, a comma list as that setting takes; offered). One entry each; a language is offered,
# or held back, by its last field alone. A page in a held language, as in any language
# not here (de, fr, ja, ...), leaves the voice as it is and says the box speaks English,
# and a voice of a held language set by hand wakes on the English phrase. Its voices are
# ENGINE_VOICES' for it (choices(): the first is the one preselected), less those the
# engine's model lacks.
#   es: "despierta" also wakes the box on "está despierta" (matching is on whole words).
#   zh: offered from engine 1.7.1, whose realtime transcripts no longer split a UTF-8
#   character (engine#147; 1.7 lost Mandarin finals). It wakes on either phrase, the
#   owner's choice of 2026-12-20: 你好你好 (heard 8/8 across the voices) or 起床了 (4/8:
#   heard right in two voices, misspoken by the other two); the owner is told the first
#   (box_voice.wake_phrase). Simplified characters: the recognizer writes no others.
SETUP_LANGUAGES = {
    "en": ("wake up", True),
    "es": ("despierta", True),
    "it": ("svegliati", True),
    "zh": ("你好你好, 起床了", True),
}
OFFERED = tuple(lang for lang, (_, on) in SETUP_LANGUAGES.items() if on)

# The preview clips (preview()): voice_clips/<voice>.mp3, and the manifest naming the
# model they were made with and each clip's SHA-256 (tools/make_voice_clips.py).
CLIPS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "voice_clips")
CLIPS_MANIFEST = "manifest.json"
# What each language's clip says: a short greeting, under about four seconds.
CLIP_TEXT = {
    "en": "Hi, I'm Teaport. This is how I sound.",
    "es": "Hola, soy Teaport. Así es como sueno.",
    "it": "Ciao, sono Teaport. Ecco come suono.",
    "zh": "你好，我是 Teaport。这就是我的声音。",
}


def engine_http(tts_url: str) -> str:
    """The engine's HTTP base from its TTS URL (ENGINE_TTS_URL: ws://host:port/v1/...)."""
    base = tts_url.rsplit("/v1/", 1)[0]
    return "http" + base[2:] if base.startswith("ws") else base


def espeak_codes(lang: str) -> list[str]:
    """The engine languages a catalog language's voices are under ('en' -> en-us, en-gb)."""
    return [code for code in ENGINE_VOICES if i18n.ESPEAK_TO_LANG.get(code) == lang]


def offered(served=None) -> dict[str, list[str]]:
    """ENGINE_VOICES without the voices the engine's model lacks (`served`: the ids it
    holds; None or empty: it could not be asked, and nothing is withheld), by engine
    language; a language left with none is dropped."""
    if not served:
        return ENGINE_VOICES
    kept = {code: [v for v in vs if v in served] for code, vs in ENGINE_VOICES.items()}
    return {code: vs for code, vs in kept.items() if vs}


def pinned() -> frozenset[str]:
    """The setup voices the pinned model holds: those its preview clips' manifest lists
    (tools/make_voice_clips.py makes one for each it serves). What setup and Settings
    go by when the engine could not be asked, so a voice the model lacks (the zm_ ones)
    is never offered: the engine would refuse to speak in it. Empty without a manifest.
    It holds every voice of an offered language the pin serves: the script makes a clip
    for each, from the pinned model (tests/test_voices.py checks the clips are the pin's)."""
    return frozenset(manifest().get("clips") or {})


def choices(lang: str, served=None) -> list[str]:
    """The voices setup and Settings offer for catalog language `lang`, in order (the
    first is preselected): none for a language not offered. `served` unknown (None or
    empty): the pinned model's (pinned())."""
    if lang not in OFFERED:
        return []
    have = offered(served or pinned())
    return [v for code in espeak_codes(lang) for v in have.get(code, [])]


def default(lang: str, served=None) -> str | None:
    """The voice setup gives the box for a page in `lang` that picks none: the first."""
    return next(iter(choices(lang, served)), None)


def setup_voice(voice) -> bool:
    """`voice` is one setup or Settings may set: a voice of an offered language. Which of
    them the engine's model holds is choices()' to say, for the pages' lists."""
    return isinstance(voice, str) and any(voice in ENGINE_VOICES[code]
                                          for lang in OFFERED for code in espeak_codes(lang))


def wake_phrase(lang: str) -> str:
    """The room's default wake phrases for a voice speaking catalog `lang`, a comma list
    (wake_words.parse_phrases; the owner is told the first): an offered language's own,
    else the English one."""
    return SETUP_LANGUAGES[lang][0] if lang in OFFERED else SETUP_LANGUAGES[i18n.SOURCE_LANG][0]


def label(t: i18n.T, voice: str) -> str:
    """A voice's name for a reader, in t's language: its pack's name and whether it is a
    woman's or a man's voice (and, in English, an American or a British one) -- "Heart
    (female, American)". A voice id's second letter is f or m."""
    name = VOICE_NAMES.get(voice) or voice.split("_", 1)[-1].capitalize()
    details = [t.p("voice", "female") if voice[1:2] == "f" else t.p("voice", "male")]
    if voice[:1] == "a":
        details.append(t.p("voice", "American"))
    elif voice[:1] == "b":
        details.append(t.p("voice", "British"))
    return t.p("voice", "{name} ({details})").format(
        name=name, details=t.p("voice", ", ").join(details))


def fetch_served(http_base: str, timeout: float = 1.0) -> frozenset:
    """The voice ids the engine at `http_base` holds (GET /v1/audio/voices). Raises when
    it cannot say: no answer, no list, or a list naming none of ENGINE_VOICES (not a
    teaport engine's, which would offer no voice at all)."""
    with urllib.request.urlopen(http_base + "/v1/audio/voices", timeout=timeout) as r:
        listed = json.load(r).get("voices")
    served = (frozenset(v for v in listed if isinstance(v, str))
              if isinstance(listed, list) else frozenset())
    if not any(v in served for vs in ENGINE_VOICES.values() for v in vs):
        raise ValueError(f"no known voice in {str(listed)[:80]}")
    return served


def manifest(directory: str = CLIPS_DIR) -> dict:
    """The clips' manifest ({} without one)."""
    try:
        with open(os.path.join(directory, CLIPS_MANIFEST), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def preview(voice: str, directory: str = CLIPS_DIR) -> str | None:
    """The path of `voice`'s preview clip, or None: only a voice setup offers, whose clip
    the manifest lists and is there."""
    if not setup_voice(voice) or voice not in (manifest(directory).get("clips") or {}):
        return None
    path = os.path.join(directory, voice + ".mp3")
    return path if os.path.isfile(path) else None
