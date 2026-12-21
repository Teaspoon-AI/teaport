#
# The box's voice language (#558, box_voice.py): the setup page's language becomes the
# box's default voice (TTS_VOICE in brain.env) once the join puts it online, only while
# brain.env names none; the brain takes it at once, the session that ran setup switches
# to it, and every new session opens with it. The room's wake phrase follows the voice
# while LOCAL_AUDIO_WAKE_WORDS is unset, and the owner is told it.
#
# Nothing here writes /etc or runs sudo: the env files are temporary ones and the root
# helper is faked (it writes what it is given, as config_apply's `write` does).
#
# Run: python test_box_voice.py   (or via pytest test_suite.py)
#
import asyncio
import io
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tempdirs import tempdir  # noqa: E402

from teaport_brain import box_voice, display, engine_tts, i18n, voices, wake_gate  # noqa: E402
from teaport_brain import local_audio as la  # noqa: E402
from teaport_brain import wifi_setup as ws  # noqa: E402
from teaport_brain import wifi_voice as wv  # noqa: E402

REPO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")


@pytest.fixture(autouse=True)
def _box_voice_env():
    """The voice settings as they were, after each test: the code under test writes
    os.environ itself (box_voice.set_box_voice), which monkeypatch does not undo for a
    key that was absent; and no session followed by one test is switched by the next."""
    saved = {k: os.environ.get(k) for k in ("TTS_VOICE", "TTS_LANGUAGE")}
    yield
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    box_voice._FOLLOWING.clear()
    box_voice._ADOPTED.clear()


def _env_file(text: str = "") -> str:
    path = os.path.join(tempdir(), "brain.env")
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def _helper(path: str, ran: list):
    """config_apply's `write brain.env` as the unit runs it: the new text, written whole."""
    def run(argv, input=None, **kw):
        ran.append(argv)
        with open(path, "w", encoding="utf-8") as f:
            f.write(input)
        return SimpleNamespace(returncode=0, stdout=path, stderr="")
    return run


# ------------------------------------------------------------------ the map

def test_one_map_names_each_language_its_phrase_offered_or_held():
    assert voices.OFFERED == ("en", "es", "it", "zh")
    assert {l: voices.wake_phrase(l) for l in voices.OFFERED} == {
        "en": "wake up", "es": "despierta", "it": "svegliati", "zh": "起床了"}
    for lang in voices.SETUP_LANGUAGES:
        first = voices.ENGINE_VOICES[voices.espeak_codes(lang)[0]][0]
        assert i18n.voice_lang(first) == lang and not first.startswith("zm_")


def test_engine_tts_resolves_a_voice_by_the_same_rule():
    assert engine_tts._resolve_lang is i18n.voice_espeak
    assert engine_tts._resolve_lang(None, "ef_dora") == ("e", "es")
    assert engine_tts._resolve_lang("it", "af_heart") == ("i", "it")


@pytest.mark.parametrize("page,voice,speaks,missing", [
    ("en", "af_heart", "en", False), ("es", "ef_dora", "es", False),
    ("it", "if_sara", "it", False),
    ("zh", "zf_xiaobei", "zh", False),
    ("de", None, "en", True), ("ja", None, "en", True), ("ar", None, "en", True),
])
def test_a_page_language_names_the_voice_setup_sets(page, voice, speaks, missing):
    assert box_voice.plan(page, {}) == box_voice.Plan(voice, speaks, missing)


def test_a_voice_already_in_brain_env_stays_whatever_the_page():
    for chosen, speaks in (({"TTS_VOICE": "if_sara"}, "it"), ({"TTS_VOICE": "af_heart"}, "en"),
                           ({"TTS_LANGUAGE": "it"}, "it")):
        for page in ("es", "de", "en"):
            assert box_voice.plan(page, chosen) == box_voice.Plan(None, speaks, False)
    assert box_voice.plan("es", {"TTS_VOICE": " "}).voice == "ef_dora"   # blank is unset


def test_the_page_says_what_the_box_will_speak_in_the_pages_language():
    es, de, zh = i18n.get("es"), i18n.get("de"), i18n.get("zh")
    assert box_voice.line(es, box_voice.plan("es", {})) == "Teaport hablará en español."
    assert box_voice.line(de, box_voice.plan("de", {})) == \
        "Teaport spricht Englisch: Diese Sprache gibt es noch nicht als Stimme."
    assert "英语" not in box_voice.line(zh, box_voice.plan("zh", {}))
    assert box_voice.line(de, box_voice.plan("de", {"TTS_VOICE": "ef_dora"})) == \
        "Teaport spricht Spanisch."
    # Under the picker, before the steps, where the page has no voice step to say it in...
    page = ws.render_page([], t=de, voice=box_voice.line(de, box_voice.plan("de", {})))
    assert re.search(r'</h1>\n<p class="hint" id="voice-lang">Teaport spricht Englisch[^<]*</p><div class="prog', page)
    # ...and in the voice step, under its heading, where there is one: said once.
    line = box_voice.line(es, box_voice.plan("es", {}))
    page = ws.render_page([], t=es, voice=line, voices_step=ws.render_voices(es, ["ef_dora"], line=line))
    assert page.count('id="voice-lang"') == 1
    assert re.search(r'id="step-voice"[^>]*><div class="voice"><h2>[^<]+</h2><p id="voice-lang">Teaport hablará en español\.</p>', page)


# ------------------------------------------------------------------ writing it

def test_apply_writes_the_voice_through_the_root_helper_keeping_every_line():
    path, ran = _env_file("# mine\nLLM_MODEL=x\n"), []
    assert box_voice.apply("ef_dora", path=path, run=_helper(path, ran)) == (True, "")
    assert ran == [["sudo", "-n", "/usr/bin/python3", "/usr/lib/teaport/config_apply.py",
                    "write", "brain.env", "--base", box_voice.digest("# mine\nLLM_MODEL=x\n")]]
    assert open(path).read() == "# mine\nLLM_MODEL=x\nTTS_VOICE=ef_dora\n"


@pytest.mark.parametrize("text", ["TTS_VOICE=af_heart\n", "TTS_VOICE=if_sara\n",
                                  "TTS_LANGUAGE=es\n"])
def test_a_voice_the_owner_set_is_never_overwritten(text):
    path, ran = _env_file(text), []
    assert box_voice.apply("ef_dora", path=path, run=_helper(path, ran)) == \
        (False, box_voice.CHOSEN)
    assert ran == [] and open(path).read() == text


def test_an_unreadable_brain_env_sets_nothing():
    ran = []
    ok, why = box_voice.apply("ef_dora", path=os.path.join(tempdir(), "none.env"),
                              run=lambda *a, **k: ran.append(a))
    assert not ok and "cannot be read" in why and ran == []


def test_nothing_ships_a_voice_so_a_first_setup_applies():
    """'Unset' is the factory state: af_heart is only the schema's default. No installer,
    package or unit writes TTS_VOICE or TTS_LANGUAGE (the factory's provisioning and seal,
    in teaport-factory, do not either: checked 2026-12-19)."""
    hits = []
    for top in ("install.sh", "install-bootstrap.sh", "packaging", "systemd", "cli"):
        root = os.path.join(REPO, top)
        files = [root] if os.path.isfile(root) else [
            os.path.join(d, f) for d, _, fs in os.walk(root) for f in fs]
        for f in files:
            try:
                text = open(f, encoding="utf-8").read()
            except (UnicodeDecodeError, OSError):
                continue
            if re.search(r"\bTTS_(VOICE|LANGUAGE)\b", text):
                hits.append(f)
    assert hits == []


# ------------------------------------------------------------------ the wake phrase

def test_the_wake_phrase_follows_the_voice_unless_the_owner_set_one():
    assert box_voice.wake_phrase({}, {}, "es") == "despierta"
    assert box_voice.wake_phrase({}, {}, "it") == "svegliati"
    assert box_voice.wake_phrase({}, {}, "en") == "wake up"
    assert box_voice.wake_phrase({}, {}, "zh") == "起床了"
    assert box_voice.wake_phrase({}, {}, "fr") == "wake up"     # no phrase of its own
    assert box_voice.wake_phrase({}, {"LOCAL_AUDIO_WAKE_WORDS": "Hey Tea, tea port"}, "es") == "Hey Tea"
    assert box_voice.wake_phrase({}, {"LOCAL_AUDIO_WAKE_WORDS": ""}, "es") is None   # none
    assert box_voice.wake_phrase({}, None, "es") is None        # no bridge on the box
    # The bridge's environment: brain.env, then local-audio.env over it.
    assert box_voice.wake_phrase({"LOCAL_AUDIO_WAKE_WORDS": "hola"}, {}, "es") == "hola"


def test_the_bridge_asks_for_the_voices_phrase_only_while_unset(monkeypatch):
    monkeypatch.setattr(la, "URL", "ws://h/talk")
    monkeypatch.setattr(la, "GATEWAY_TOKEN", "")
    q = lambda: urllib.parse.parse_qs(urllib.parse.urlsplit(la._url()).query)  # noqa: E731
    monkeypatch.setattr(la, "WAKE_WORDS", None)
    assert la.wake_mode() and q().get("wake_by_voice") == ["1"] and "wake" not in q()
    monkeypatch.setattr(la, "WAKE_WORDS", "hey tea")
    assert q().get("wake") == ["hey tea"] and "wake_by_voice" not in q()
    monkeypatch.setattr(la, "WAKE_WORDS", "")
    assert not la.wake_mode() and "wake" not in q() and "wake_by_voice" not in q()


def test_the_brain_picks_the_phrase_of_the_box_voice_at_each_dial(monkeypatch):
    from teaport_brain import gateway_server
    room = frozenset({"local"})
    monkeypatch.delenv("TTS_VOICE", raising=False)
    monkeypatch.delenv("TTS_LANGUAGE", raising=False)
    assert gateway_server.wake_gate_for({"wake_by_voice": "1"}, room).phrases == ["wake up"]
    monkeypatch.setenv("TTS_VOICE", "ef_dora")        # what setup's adopt() does
    gate = gateway_server.wake_gate_for({"wake_by_voice": "1"}, room)
    assert gate.phrases == ["despierta"] and gate.by_voice
    # An owner's list is never replaced, at the dial or by a later voice.
    own = gateway_server.wake_gate_for({"wake": "hey tea", "wake_by_voice": "1"}, room)
    assert own.phrases == ["hey tea"] and not own.by_voice
    own.follow_voice("if_sara")
    assert own.phrases == ["hey tea"]
    gate.follow_voice("if_sara")
    assert gate.phrases == ["svegliati"]
    assert gateway_server.wake_gate_for({}, room) is None


# ------------------------------------------------------------------ the setup run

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


class _Screen:
    def __init__(self):
        self.shown = []
    def show(self, title, lines, secs=None, qr=None):
        self.shown.append((title, list(lines)))
        return True
    def draws(self, feature): return True
    def fits_qr(self, code): return True
    def clear(self): pass
    def close(self, take_down=True): pass


def _setup_run(page_lang: str, brain_env: str = "", local_audio: str | None = "",
               form: dict | None = None):
    """A setup run whose page (in `page_lang`) posts a join: (status history, brain.env
    after, the joining page, the root helper's runs, the screens shown, the setup page)."""
    status = ws.Status(tempdir(), "test")
    history = []
    record = status.set
    status.set = lambda phase, **kw: (record(phase, **kw), history.append(dict(status.data)))
    screen = _Screen()
    setup = ws.Setup(_NM(), status, port=0, minutes=1.0, bind="127.0.0.1", screen=screen)
    setup.publish = lambda name: None
    setup.unpublish = lambda: None
    setup.brain_env = _env_file(brain_env)
    setup._served_voices = lambda: None     # no engine to ask: every voice offered
    if local_audio is None:
        setup.local_audio_env = os.path.join(tempdir(), "absent.env")
    else:
        setup.local_audio_env = _env_file(local_audio)
    ran = []
    setup.set_voice = lambda voice: box_voice.apply(voice, path=setup.brain_env,
                                                    run=_helper(setup.brain_env, ran))
    result = {}
    t = threading.Thread(target=lambda: result.setdefault("rc", setup.run("teaport-9e35", "47190352")))
    t.start()
    deadline = time.time() + 10
    while status.data.get("phase") != "ap_up" and time.time() < deadline:
        time.sleep(0.02)
    page = urllib.request.urlopen(f"http://127.0.0.1:{setup.port}/?lang={page_lang}").read().decode()
    body = urllib.parse.urlencode({"ssid": "home", "password": "homepass1", **(form or {})}).encode()
    joining = urllib.request.urlopen(f"http://127.0.0.1:{setup.port}/connect?lang={page_lang}",
                                     body).read().decode()
    t.join(10)
    assert result.get("rc") == 0
    return history, open(setup.brain_env).read(), joining, ran, screen.shown, page


def test_a_spanish_setup_sets_the_spanish_voice_and_tells_the_phrase():
    history, env, joining, ran, shown, page = _setup_run("es")
    assert env == "TTS_VOICE=ef_dora\n" and len(ran) == 1
    connected = history[-1]
    assert connected["phase"] == "connected"
    assert connected["voice"] == "ef_dora" and connected["wake"] == "despierta"
    assert "Teaport hablará en español." in page
    assert "Cuando Teaport hable español, di «<strong><bdi>despierta</bdi></strong>»" in joining
    title, lines = shown[-1]
    assert lines[-1] == "Di  despierta" and display.columns(lines[-1]) <= ws.SCREEN_LINE_CHARS
    # Only once online: the "joining" status names no voice.
    assert all("voice" not in s for s in history[:-1])


def test_the_page_lists_its_languages_voices_and_takes_the_one_picked():
    history, env, _, _, _, page = _setup_run("es", form={"voice": "em_alex"})
    assert 'role="radiogroup"' in page
    assert re.findall(r'<input type="radio" name="voice" value="(\w+)"', page) == ["ef_dora", "em_alex", "em_santa"]
    assert re.search(r'name="voice" value="ef_dora"[^>]* checked>', page)   # the first, preselected
    assert page.count(" checked>") == 2    # that voice, and the first network: nothing else
    assert env == "TTS_VOICE=em_alex\n" and history[-1]["voice"] == "em_alex"


@pytest.mark.parametrize("picked", ["af_heart", "zf_xiaobei", "nope", ""])
def test_a_voice_not_of_the_pages_language_is_not_taken(picked):
    _, env, _, _, _, _ = _setup_run("es", form={"voice": picked})
    assert env == "TTS_VOICE=ef_dora\n"


def test_no_voice_list_where_setup_sets_no_voice():
    for lang, brain_env in (("de", ""), ("es", "TTS_VOICE=if_sara\n")):
        _, _, _, _, _, page = _setup_run(lang, brain_env=brain_env)
        assert 'name="voice"' not in page


def test_a_later_setup_from_another_phone_keeps_the_owners_voice():
    history, env, joining, ran, _, page = _setup_run("it", brain_env="TTS_VOICE=ef_dora\n")
    assert env == "TTS_VOICE=ef_dora\n" and ran == []
    assert "voice" not in history[-1] and history[-1]["wake"] == "despierta"
    assert "Teaport parlerà in spagnolo." in page
    assert "«<strong><bdi>despierta</bdi></strong>»" in joining


def test_a_page_language_with_no_voice_stays_english_and_says_so():
    history, env, joining, ran, shown, page = _setup_run("de")
    assert env == "" and ran == [] and "voice" not in history[-1]
    assert "Teaport spricht Englisch: Diese Sprache gibt es noch nicht als Stimme." in page
    assert "„<strong><bdi>wake up</bdi></strong>“" in joining     # the page stays German
    assert history[-1]["wake"] == "wake up" and shown[-1][1][-1] == "Sag  wake up"


def test_a_box_without_a_bridge_or_wake_words_tells_no_phrase():
    for local_audio in (None, "LOCAL_AUDIO_WAKE_WORDS=\n"):
        history, env, joining, _, shown, _ = _setup_run("es", local_audio=local_audio)
        assert env == "TTS_VOICE=ef_dora\n"
        assert "wake" not in history[-1] and 'id="wake"' not in joining
        assert len(shown[-1][1]) == 2


def test_a_phrase_too_long_or_not_drawable_is_not_on_the_screen():
    assert ws.say_line("despierta", display.ScreenText(True, i18n.get("es"))) == "Di  despierta"
    assert ws.say_line("醒醒", display.ScreenText(False)) is None       # folded: wrong words
    assert ws.say_line("hey teaport are you there", display.ScreenText(False)) is None
    assert ws.say_line(None) is None


# ------------------------------------------------------------------ the brain's side

class _TTS:
    """The session's voice: set_voice moves its language, as EngineTTSService's does."""

    def __init__(self, voice="af_heart"):
        self.voice = voice
        self.switched = []

    @property
    def espeak_language(self):
        return i18n.voice_espeak(None, self.voice)[1]

    def set_voice(self, voice):
        self.switched.append(voice)
        self.voice = voice
        return {"ok": True, "voice": voice, "language_name": "Spanish"}


class _Follower:
    """A session on the box's voice, as box_voice.follow holds one (AgentSession's
    follow_box_voice): its TTS and wake gate switch."""

    def __init__(self, tts, gate=None):
        self.tts, self.gate = tts, gate

    def follow_box_voice(self, voice):
        self.tts.set_voice(voice)
        if self.gate is not None:
            self.gate.follow_voice(voice)


class _Voice(wv.WifiSetupVoice):
    def __init__(self, tts, gate=None):
        self.said = []
        self.follower = _Follower(tts, gate)   # held here: box_voice holds it weakly
        box_voice.follow(self.follower)

        async def offline():
            return False
        super().__init__(run=lambda *a: None, status_path=os.path.join(tempdir(), "s.json"),
                         online=offline, lang_fn=lambda: tts.espeak_language,
                         hand_language=lambda lang: None)

    async def say(self, text):
        self.said.append(text)

    async def _offer_account(self, line):
        return False


def test_connected_switches_the_live_session_and_says_the_line_in_it(monkeypatch):
    monkeypatch.delenv("TTS_VOICE", raising=False)
    tts = _TTS()
    gate = wake_gate.WakeGate(wake_gate.voice_phrases("af_heart", None), by_voice=True)
    v = _Voice(tts, gate)
    asyncio.run(v._announce(_connected("ef_dora", wake="despierta")))
    assert tts.switched == ["ef_dora"] and os.environ["TTS_VOICE"] == "ef_dora"
    assert gate.phrases == ["despierta"]
    es = i18n.get("es")
    assert v.said == [es._("I'm connected to {network}, and I'm online again.").format(network="home")
                      + " Para hablar conmigo, di «despierta»."]


def test_a_connected_status_without_a_voice_changes_nothing(monkeypatch):
    monkeypatch.setenv("TTS_VOICE", "if_sara")
    tts = _TTS("if_sara")
    v = _Voice(tts)
    asyncio.run(v._announce(_connected(voice=None, wake="svegliati")))
    assert tts.switched == [] and os.environ["TTS_VOICE"] == "if_sara"
    assert "svegliati" not in v.said[0]       # not new to the owner: not said again


def test_only_a_setup_voice_is_taken_from_the_status():
    env = {}
    assert box_voice.adopt(_connected("ff_siwis"), env) is None and env == {}   # not offered
    assert box_voice.adopt(_connected("hf_alpha"), env) is None        # not offered either
    assert box_voice.adopt({**_connected("ef_dora"), "phase": "joining"}, env) is None
    assert box_voice.adopt(_connected("ef_dora"), env) == "ef_dora" and env == {"TTS_VOICE": "ef_dora"}


def test_from_the_spanish_post_to_the_voice_a_new_session_opens_with(monkeypatch):
    """End to end: the setup page posted in Spanish, the unit set brain.env and said so
    in its status, the brain took it; a NEW session's TTS (services.make_tts, as
    build_agent_session makes it for the room, a phone call and a Talk client that names
    no voice) speaks Spanish, and its catalog is Spanish."""
    from teaport_brain import services
    monkeypatch.delenv("TTS_VOICE", raising=False)
    monkeypatch.delenv("TTS_LANGUAGE", raising=False)
    history, env, _, _, _, _ = _setup_run("es")
    assert box_voice.adopt(history[-1]) == "ef_dora"
    tts = services.make_tts()
    assert tts._voice == "ef_dora" and tts.espeak_language == "es"
    assert i18n.for_espeak(tts.espeak_language).lang == "es"
    # A client that names its own voice keeps it (OpenClaw's providers.teaport.voice,
    # a Discord bridge's TEAPORT_VOICE): the owner chose that one.
    assert services.make_tts(voice="am_onyx")._voice == "am_onyx"
    # And a brain started later reads it from brain.env.
    assert box_voice.read_env(_env_file(env)) == {"TTS_VOICE": "ef_dora"}


# ------------------------------------------------------------------ review (#558)

def _connected(voice="ef_dora", run_id="r1", **kw):
    return {"run_id": run_id, "time": 1.0, "phase": "connected", "target": "home",
            **({"voice": voice} if voice else {}), **kw}


def test_a_failed_write_reports_no_voice_and_keeps_the_old_phrase():
    """A write the helper refuses: the status names no voice (nothing for the brain to
    take), and the phrase told is the one of the voice the box still has."""
    status = ws.Status(tempdir(), "test")
    history = []
    record = status.set
    status.set = lambda phase, **kw: (record(phase, **kw), history.append(dict(status.data)))
    setup = ws.Setup(_NM(), status, port=0, minutes=1.0, bind="127.0.0.1", screen=_Screen())
    setup.publish = setup.unpublish = lambda *a: None
    setup.brain_env = _env_file("")
    setup.local_audio_env = _env_file("")
    setup._served_voices = lambda: None
    setup.set_voice = lambda voice: (False, "sudo: a password is required")
    t = threading.Thread(target=lambda: setup.run("teaport-9e35", "47190352"))
    t.start()
    deadline = time.time() + 10
    while status.data.get("phase") != "ap_up" and time.time() < deadline:
        time.sleep(0.02)
    body = urllib.parse.urlencode({"ssid": "home", "password": "homepass1"}).encode()
    urllib.request.urlopen(f"http://127.0.0.1:{setup.port}/connect?lang=es", body).read()
    t.join(10)
    assert history[-1]["phase"] == "connected" and "voice" not in history[-1]
    assert history[-1]["wake"] == "wake up"
    assert box_voice.adopt(history[-1]) is None and "TTS_VOICE" not in os.environ


def test_the_joining_page_tells_the_phrase_as_the_plan_until_the_voice_is_written():
    """The voice is written once the box is online, after the joining page: there the
    phrase is said for once the box speaks the language, never as a fact."""
    _, _, joining, _, _, _ = _setup_run("es")
    assert "Cuando Teaport hable español, di «<strong><bdi>despierta</bdi></strong>»" in joining
    _, _, joining, _, _, _ = _setup_run("es", brain_env="TTS_VOICE=ef_dora\n")   # nothing to write
    assert "Para hablar con Teaport, di «<strong><bdi>despierta</bdi></strong>»." in joining


def _room_session(voice=None, by_voice=True):
    from teaport_brain.agent_session import build_agent_session
    from test_post_tool_under_speech import TalkTransport
    gate = wake_gate.WakeGate(wake_gate.voice_phrases(voice or "af_heart", None),
                              by_voice=by_voice)
    return build_agent_session(TalkTransport(), front_end="room", voice=voice, wake_gate=gate,
                               client_features=frozenset({"local"}))


def test_an_open_room_session_follows_the_box_voice():
    """The bridge keeps one asleep session open for hours: a voice set for the box (by
    setup or Settings) switches it, and its wake gate, at once."""
    async def run():
        followed, own = _room_session(), _room_session(voice="am_onyx")
        assert box_voice.set_box_voice("ef_dora") >= 1
        assert followed.tts._voice == "ef_dora" and followed.wake_gate.phrases == ["despierta"]
        assert own.tts._voice == "am_onyx"              # chose its own: left alone
        assert os.environ["TTS_VOICE"] == "ef_dora"
    asyncio.run(run())


def test_the_connected_status_is_adopted_once_by_the_watcher(monkeypatch):
    """One watcher sees every setup's "connected" (a spoken one, the headless one, one
    started from Settings): the voice is taken once per run, never again from the same
    file, and a status already there when the brain starts is not taken at all."""
    path = os.path.join(tempdir(), "status.json")
    with open(path, "w") as f:
        json.dump(_connected(run_id="before"), f)
    taken = []
    monkeypatch.setattr(box_voice, "set_box_voice", lambda v, environ=os.environ: taken.append(v) or 0)

    async def run():
        task = asyncio.create_task(box_voice.watch(path, poll=0.01))
        await asyncio.sleep(0.05)
        assert taken == []                               # an old run's: not taken
        with open(path, "w") as f:
            json.dump({**_connected("em_alex", run_id="now"), "time": time.time()}, f)
        await asyncio.sleep(0.05)
        assert taken == ["em_alex"]
        assert box_voice.adopt({**_connected("em_alex", run_id="now"),
                                "time": json.load(open(path))["time"]}) == "em_alex"
        await asyncio.sleep(0.05)
        assert taken == ["em_alex"]                      # once: a later Settings save stands
        task.cancel()
    asyncio.run(run())


def test_the_brain_watches_for_setups_it_did_not_start():
    src = open(os.path.join(REPO, "brain", "teaport_brain", "gateway_server.py")).read()
    assert "box_voice.watch(wifi_voice.STATUS_PATH)" in src
    first = open(os.path.join(REPO, "brain", "teaport_brain", "first_boot.py")).read()
    assert "box_voice.adopt" not in first                # the watcher's, not a copy


def test_the_wake_line_is_said_on_a_first_setup_without_a_voice_change():
    tts = _TTS()
    v = _Voice(tts)
    v._first_boot = True
    asyncio.run(v._announce(_connected(voice=None, wake="wake up")))
    assert v.said[0].endswith('To talk to me, say "wake up".')


def test_the_network_fallback_is_in_the_new_language():
    tts = _TTS()
    v = _Voice(tts)
    asyncio.run(v._announce({"run_id": "x", "time": 2.0, "phase": "connected",
                             "voice": "ef_dora"}))
    assert i18n.get("es")._("your network") in v.said[0]


def test_a_write_is_refused_when_the_file_changed_since_it_was_read(monkeypatch):
    """config_apply's write takes the text it was read from (--base): a write from a
    stale read (a Settings save racing setup's) is refused under the helper's lock, and
    setup reads again -- finding the owner's voice there, it writes nothing."""
    from teaport_brain import config_apply
    etc = tempdir()
    monkeypatch.setattr(config_apply, "ETC", etc)
    path = os.path.join(etc, "brain.env")
    with open(path, "w") as f:
        f.write("A=1\n")
    base = box_voice.digest("A=1\n")
    with open(path, "w") as f:
        f.write("A=1\nTTS_VOICE=if_sara\n")          # Settings saved meanwhile
    with pytest.raises(SystemExit) as e:
        config_apply.write("brain.env", "A=1\nTTS_VOICE=ef_dora\n", base=base)
    assert e.value.code == config_apply.CHANGED
    assert open(path).read() == "A=1\nTTS_VOICE=if_sara\n"
    config_apply.write("brain.env", "A=2\n", base=box_voice.digest(open(path).read()))
    assert open(path).read() == "A=2\n"

    reads = iter(["A=1\n", "A=1\nTTS_VOICE=if_sara\n"])
    ran = []

    def run(argv, input=None, **kw):
        ran.append(argv)
        return SimpleNamespace(returncode=config_apply.CHANGED, stdout="", stderr="changed")
    monkeypatch.setattr(box_voice, "_read", lambda p: next(reads))
    assert box_voice.apply("ef_dora", path=path, run=run) == (False, box_voice.CHOSEN)
    assert ran[0][-2:] == ["--base", box_voice.digest("A=1\n")] and len(ran) == 1



# ------------------------------------------------------------------ review, round 2

def _directives(session) -> list[str]:
    return [m["content"] for m in session.context.get_messages()
            if m.get("role") == "system" and str(m.get("content", "")).startswith("Always reply")]


@pytest.mark.parametrize("start,new,want", [
    ("af_heart", "ef_dora", ["Always reply to the user in Spanish."]),
    ("ef_dora", "af_heart", ["Always reply to the user in English."]),   # a conversation in Spanish
    ("ef_dora", "if_sara", ["Always reply to the user in Italian."]),
])
def test_the_reply_language_follows_the_voice_in_an_open_session(start, new, want, monkeypatch):
    """An open (asleep, hours-long) room session told the model its reply language once,
    at its build: the box's new voice changes that line in place, or adds or drops it
    (English needs none), so the words and the voice agree."""
    monkeypatch.setenv("TTS_VOICE", start)

    async def run():
        s = _room_session()
        s.context.add_message({"role": "user", "content": "hola"})   # a conversation since
        before = len(s.context.get_messages())
        s.heard._mark = mark = before                # as a reconcile leaves it
        box_voice.set_box_voice(new)
        assert _directives(s) == want
        grew = len(s.context.get_messages()) - before
        assert s.heard._mark == mark + grew          # the corrector's window stays true
    asyncio.run(run())


def test_phone_calls_and_sessions_with_their_own_language_do_not_follow():
    async def run():
        from teaport_brain.agent_session import build_agent_session
        from test_post_tool_under_speech import TalkTransport
        phone = build_agent_session(TalkTransport(), front_end="sip")
        own_lang = build_agent_session(TalkTransport(), front_end="talk", language="it")
        talk = build_agent_session(TalkTransport(), front_end="talk")
        box_voice.set_box_voice("ef_dora")
        assert phone.tts._voice != "ef_dora" and own_lang.tts._voice != "ef_dora"
        assert talk.tts._voice == "ef_dora"
    asyncio.run(run())


def test_a_box_voice_drops_the_language_override():
    env = {"TTS_VOICE": "af_heart", "TTS_LANGUAGE": "it"}
    box_voice.set_box_voice("ef_dora", env)
    assert env == {"TTS_VOICE": "ef_dora"}


def test_a_setup_that_connects_as_the_brain_starts_is_taken(monkeypatch):
    """A status written after this process started (os.environ was read at its exec) is
    news even when it is there at the watcher's first look; one from before is not."""
    path = os.path.join(tempdir(), "status.json")
    taken = []
    monkeypatch.setattr(box_voice, "set_box_voice", lambda v, environ=os.environ: taken.append(v) or 0)

    async def run(status, started):
        with open(path, "w") as f:
            json.dump(status, f)
        task = asyncio.create_task(box_voice.watch(path, poll=0.01, started=started))
        await asyncio.sleep(0.05)
        task.cancel()
    asyncio.run(run({**_connected("ef_dora", run_id="a"), "time": 100.0}, started=99.0))
    asyncio.run(run({**_connected("em_alex", run_id="b"), "time": 98.0}, started=99.0))
    assert taken == ["ef_dora"]
    assert box_voice.process_started() <= time.time()


def test_the_status_file_is_read_only_when_it_changes(monkeypatch):
    path = os.path.join(tempdir(), "status.json")
    with open(path, "w") as f:
        json.dump(_connected(run_id="x"), f)
    reads = []
    real = box_voice._status
    monkeypatch.setattr(box_voice, "_status", lambda p: reads.append(p) or real(p))

    async def run():
        task = asyncio.create_task(box_voice.watch(path, poll=0.01, started=0.0))
        await asyncio.sleep(0.1)
        task.cancel()
    asyncio.run(run())
    assert len(reads) <= 2      # the first look, and the one stat that differs from none


def test_a_voice_chosen_since_the_setup_connected_stands():
    """Settings saved a voice between "connected" and the watcher's look: brain.env no
    longer names the status's voice, so it is not taken (the owner's choice stands)."""
    env = {}
    chosen = _env_file("TTS_VOICE=if_sara\n")
    assert box_voice.adopt(_connected("ef_dora", run_id="s"), env, brain_env=chosen) is None
    assert env == {}
    same = _env_file("TTS_VOICE=ef_dora\n")
    assert box_voice.adopt(_connected("ef_dora", run_id="t"), env, brain_env=same) == "ef_dora"


def test_the_session_that_ran_setup_speaks_its_voice_even_with_its_own(monkeypatch):
    """A setup session that named its own voice (?voice=) does not follow the box's, but
    it ran the setup: "connected" switches it too, so its line and its notice agree."""
    tts = _TTS("am_onyx")
    v = _Voice(tts)
    box_voice._FOLLOWING.discard(v.follower)          # its own voice: not a follower
    v.follow = v.follower.follow_box_voice
    asyncio.run(v._announce(_connected("ef_dora", run_id="own", wake="despierta")))
    assert tts.voice == "ef_dora"
    assert v.said[0].endswith("Para hablar conmigo, di «despierta».")


def test_the_helper_takes_base_only_as_a_digest_after_the_file(monkeypatch, capsys):
    from teaport_brain import config_apply
    etc = tempdir()
    monkeypatch.setattr(config_apply, "ETC", etc)
    with open(os.path.join(etc, "brain.env"), "w") as f:
        f.write("A=1\n")
    monkeypatch.setattr(sys, "stdin", io.StringIO("A=2\n"))
    assert config_apply.main(["write", "brain.env", "--base", "nothex"]) == 2
    assert config_apply.main(["write", "--base", "a" * 64, "brain.env"]) == 2
    assert open(os.path.join(etc, "brain.env")).read() == "A=1\n"
    assert config_apply.main(["write", "brain.env", "--base", box_voice.digest("A=1\n")]) == 0
    assert open(os.path.join(etc, "brain.env")).read() == "A=2\n"


def test_two_writers_take_turns_under_the_helpers_lock(monkeypatch):
    """The flock is what makes --base safe: a second writer waits for the first."""
    import fcntl
    import subprocess as sp
    from teaport_brain import config_apply
    etc = tempdir()
    with open(os.path.join(etc, "brain.env"), "w") as f:
        f.write("A=1\n")
    lock = os.open(os.path.join(etc, config_apply.LOCK), os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(lock, fcntl.LOCK_EX)
    code = ("import sys; from teaport_brain import config_apply as c; c.ETC=sys.argv[1]; "
            "c.write('brain.env', 'A=2\\n', base=sys.argv[2])")
    writer = sp.Popen([sys.executable, "-c", code, etc, box_voice.digest("A=1\n")],
                      env={**os.environ, "PYTHONPATH": os.path.join(REPO, "brain")})
    try:
        time.sleep(0.5)
        assert writer.poll() is None, "wrote without the lock"
        with open(os.path.join(etc, "brain.env"), "w") as f:
            f.write("A=1\nTTS_VOICE=if_sara\n")      # the first writer's change
    finally:
        os.close(lock)
    assert writer.wait(10) == config_apply.CHANGED     # then refused: it read the old text
    assert open(os.path.join(etc, "brain.env")).read() == "A=1\nTTS_VOICE=if_sara\n"


# ------------------------------------------------------------------ review, round 3

LOOKALIKE = "Always reply to the user in Spanish. You are Kettlebot, the family assistant."


@pytest.mark.parametrize("new", ["af_heart", "if_sara"])
def test_a_persona_that_opens_like_the_line_is_never_taken_for_it(new, monkeypatch):
    """The line is the one the build (or a switch) made, by identity: a persona or host
    text that opens with the same words stays whole, first, and the very dict
    refresh_host writes OpenClaw's text into."""
    monkeypatch.setenv("TTS_VOICE", "ef_dora")

    async def run():
        s = _room_session()
        persona = s.context.get_messages()[0]
        persona["content"] = LOOKALIKE
        box_voice.set_box_voice(new)
        msgs = s.context.get_messages()
        assert msgs[0] is persona and persona["content"] == LOOKALIKE
        assert sum(1 for m in msgs if m["content"] == LOOKALIKE) == 1
        box_voice.set_box_voice("ef_dora")
        assert s.context.get_messages()[0] is persona and persona["content"] == LOOKALIKE
    asyncio.run(run())


def test_english_with_no_conversation_needs_no_line(monkeypatch):
    monkeypatch.setenv("TTS_VOICE", "ef_dora")

    async def run():
        s = _room_session()                     # built Spanish, nothing said yet
        box_voice.set_box_voice("af_heart")
        assert _directives(s) == []
    asyncio.run(run())


def test_the_talk_layout_keeps_the_line_before_the_notes_line(monkeypatch):
    from teaport_brain.agent_session import CONTEXT_NOTES_LINE, build_agent_session
    from test_post_tool_under_speech import TalkTransport
    monkeypatch.setenv("TTS_VOICE", "af_heart")

    async def run():
        s = build_agent_session(TalkTransport(), front_end="talk", context_notes=True)
        box_voice.set_box_voice("ef_dora")
        contents = [m["content"] for m in s.context.get_messages()]
        assert contents.index("Always reply to the user in Spanish.") < contents.index(CONTEXT_NOTES_LINE)
        assert contents.index("Always reply to the user in Spanish.") > 0
    asyncio.run(run())


def test_the_wake_gate_switches_even_if_the_context_edit_fails(monkeypatch):
    """The wake phrase first: a context edit that raises leaves the phrase switched,
    and set_box_voice logs it (no words of the conversation) and goes on."""
    from loguru import logger
    monkeypatch.setenv("TTS_VOICE", "af_heart")
    logged = []
    sink = logger.add(lambda m: logged.append(str(m)), level="WARNING")

    async def run():
        s = _room_session()

        def boom(*a):
            raise RuntimeError("context edit failed")
        s._set_reply_language = boom
        box_voice.set_box_voice("ef_dora")
        assert s.tts._voice == "ef_dora" and s.wake_gate.phrases == ["despierta"]
    try:
        asyncio.run(run())
    finally:
        logger.remove(sink)
    assert any("did not follow" in m and "RuntimeError" in m for m in logged), logged


def test_a_line_edit_during_a_completion_is_not_the_context_moving_on(monkeypatch):
    """#15's retry asks whether anything came in after the words being answered: a
    reply-language line put in or taken out among the leading system lines is not that."""
    from teaport_brain import services
    monkeypatch.setenv("TTS_VOICE", "af_heart")

    async def run():
        s = _room_session()
        s.context.add_message({"role": "user", "content": "hola"})
        tail = services._tail(s.context)
        box_voice.set_box_voice("ef_dora")              # a line put in
        me = SimpleNamespace(owed=None)
        assert services.BoundedOpenAILLMService._moved_on(me, s.context, tail) is None
        s.context.add_message({"role": "user", "content": "y otra cosa"})
        assert services.BoundedOpenAILLMService._moved_on(me, s.context, tail)
    asyncio.run(run())


def _corrector(msgs, mark):
    from teaport_brain.heard_context import HeardContextCorrector
    from test_heard_truncate import FakeContext
    c = HeardContextCorrector.__new__(HeardContextCorrector)
    c._ledger, c._context, c._mode, c._done = SimpleNamespace(events=[]), FakeContext(msgs), "truncate", 0
    c._mark, c._merge, c._last_user = mark, None, None
    return c


def test_insert_message_keeps_the_mark_true():
    line = {"role": "system", "content": "Always reply to the user in Spanish."}
    c = _corrector([{"role": "system", "content": "p"}], mark=0)
    c.insert_message(1, dict(line))
    assert c._mark == 0                                   # nothing reconciled yet
    msgs = [{"role": "system", "content": "p"}, {"role": "user", "content": "a"},
            {"role": "assistant", "content": "b"}]
    c = _corrector(list(msgs), mark=3)
    c.insert_message(3, dict(line))                       # at the mark: after it
    assert c._mark == 3
    c = _corrector(list(msgs), mark=3)
    c.insert_message(1, dict(line))                       # below the mark
    assert c._mark == 4


@pytest.mark.parametrize("edit", ["insert", "drop"])
def test_a_cut_reply_is_still_found_after_a_line_edit(edit):
    from test_heard_truncate import ROME_FULL, ROME_HEARD, U
    line = {"role": "system", "content": "Always reply to the user in Italian."}
    msgs = [{"role": "system", "content": "p"}] + ([line] if edit == "drop" else []) + [
        {"role": "user", "content": "rome?"}]
    c = _corrector(msgs, mark=len(msgs))                  # the turn reconciled
    c._context.add_message({"role": "assistant", "content": ROME_FULL})
    c._context.add_message({"role": "user", "content": "what?"})
    if edit == "insert":
        c.insert_message(1, line)
    else:
        c.drop_messages([line])
    c._ledger = SimpleNamespace(events=[U(ROME_FULL, ROME_HEARD)])
    c._reconcile()
    spoken = [m["content"] for m in c._context.get_messages() if m["role"] == "assistant"]
    assert spoken == ["Ancient Rome began as a small city-state"]

if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
