#
# The voices setup and Settings offer (#558, voices.py), their names, and the preview
# clips: one list for both pages, the first of each language preselected, voices the
# engine's model lacks hidden, and clips made from the pinned model (the manifest test
# below fails when the pin moves: the maintainer then runs tools/make_voice_clips.py on
# a GPU host and commits what it makes).
#
# No engine here: the clip script runs against a fake one, and ffmpeg encodes its tone.
#
# Run: python test_voices.py   (or via pytest test_suite.py)
#
import asyncio
import hashlib
import importlib.util
import io
import json
import math
import os
import re
import shutil
import struct
import sys
import threading
import time
import urllib.parse
import urllib.error
import urllib.request
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
from fastapi import FastAPI

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tempdirs import tempdir  # noqa: E402

from teaport_brain import config_ui, engine_tts, i18n, tools, voices, wake_words  # noqa: E402
from teaport_brain import wifi_setup as ws  # noqa: E402

REPO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")


# ------------------------------------------------------------------ the list

def test_every_voice_of_an_offered_language_is_listed_the_first_preselected():
    en = voices.choices("en")
    assert len(en) == 28 and en[0] == "af_heart"
    assert set(en) == set(engine_tts.ENGINE_VOICES["en-us"] + engine_tts.ENGINE_VOICES["en-gb"])
    assert voices.choices("es") == ["ef_dora", "em_alex", "em_santa"]
    assert voices.choices("it") == ["if_sara", "im_nicola"]
    assert [voices.default(l) for l in ("en", "es", "it")] == ["af_heart", "ef_dora", "if_sara"]
    assert voices.default("zh") == "zf_xiaobei"
    assert voices.choices("fr") == [] and voices.choices("de") == []


def test_voices_the_model_lacks_are_hidden():
    served = frozenset({"af_heart", "bm_lewis", "ef_dora"})
    assert voices.choices("en", served) == ["af_heart", "bm_lewis"]
    assert voices.choices("it", served) == []
    assert voices.choices("en", None) == voices.choices("en")     # unknown: nothing hidden


def test_mandarin_offers_the_pinned_models_voices_and_wakes_on_qichuangle():
    assert voices.choices("zh", frozenset({"zf_xiaobei", "zf_xiaoni", "zf_xiaoxiao",
                                           "zf_xiaoyi"})) == [
        "zf_xiaobei", "zf_xiaoni", "zf_xiaoxiao", "zf_xiaoyi"]   # no zm_* in the pin
    assert wake_words.parse_phrases(voices.wake_phrase("zh")) == ["起床了"]
    assert wake_words.told(voices.wake_phrase("zh")) == "起床了"
    assert wake_words.told("你好你好, 起床了") == "你好你好"       # a list: told the first
    assert wake_words.told("，起床了") == "起床了" and wake_words.told(" , ") is None


def test_an_engine_that_could_not_be_asked_offers_only_the_pinned_models_voices():
    # The pin has no zm_ voice: offered with the engine unreachable, one picked would be
    # written and the engine would refuse every reply in it.
    assert voices.choices("zh") == ["zf_xiaobei", "zf_xiaoni", "zf_xiaoxiao", "zf_xiaoyi"]
    assert voices.choices("zh", frozenset({"zf_xiaoyi", "zm_yunxi"})) == [
        "zf_xiaoyi", "zm_yunxi"]                       # an engine that answers decides
    assert len(voices.choices("en")) == 28


def test_the_engine_and_the_tools_read_the_one_inventory():
    assert engine_tts.ENGINE_VOICES is voices.ENGINE_VOICES
    assert engine_tts.VOICE_NAMES is voices.VOICE_NAMES and tools.VOICE_NAMES is voices.VOICE_NAMES
    assert engine_tts.offered_voices(frozenset({"af_heart"})) == {"en-us": ["af_heart"]}


@pytest.mark.parametrize("lang,voice,shown", [
    ("en", "af_heart", "Heart (female, American)"),
    ("en", "bm_george", "George (male, British)"),
    ("es", "em_alex", "Alex (hombre)"),
    ("it", "if_sara", "Sara (donna)"),
    ("ja", "af_heart", "Heart（女性、アメリカ英語）"),
    ("zh", "zf_xiaobei", "晓北（女声）"),
])
def test_a_voice_is_named_in_the_readers_language(lang, voice, shown):
    assert voices.label(i18n.get(lang), voice) == shown


# ------------------------------------------------------------------ one source, two pages

def _clips(*names) -> str:
    """A test-sized clip set: a manifest and a few bytes per clip."""
    d = tempdir()
    for n in names:
        with open(os.path.join(d, n + ".mp3"), "wb") as f:
            f.write(b"ID3fake")
    with open(os.path.join(d, voices.CLIPS_MANIFEST), "w") as f:
        json.dump({"model_sha256": "x", "clips": {n: {"sha256": "x"} for n in names}}, f)
    return d


def test_the_setup_page_and_settings_list_the_same_voices(monkeypatch):
    t = i18n.get("es")
    page = ws.render_voices(t, voices.choices("es"))
    listed = re.findall(r'<input type="radio" name="voice" value="(\w+)"', page)
    assert listed
    monkeypatch.setattr(engine_tts, "served_voices", lambda timeout=1.0, quiet=False: None)
    card = config_ui._voice_card(t, {})
    assert {x["lang"]: [v["id"] for v in x["voices"]] for x in card["languages"]} == {
        lang: voices.choices(lang) for lang in voices.OFFERED}
    assert listed == [v["id"] for v in next(x for x in card["languages"] if x["lang"] == "es")["voices"]]
    labels = [v["label"] for x in card["languages"] for v in x["voices"] if x["lang"] == "es"]
    assert all(l in page for l in labels)


def test_a_voice_without_a_clip_has_no_play_button():
    t = i18n.get("en")
    d = _clips("af_heart")
    page = ws.render_voices(t, voices.choices("en"), d)
    # data-clip is what the page's script makes a play button from (wifi_setup.SETUP_SCRIPT).
    assert '<input type="radio" name="voice" value="af_heart" data-clip checked>' in page
    assert '<input type="radio" name="voice" value="af_bella">' in page   # no clip: no button
    assert "querySelectorAll('input[data-clip]')" in ws.SETUP_SCRIPT
    assert voices.preview("af_heart", d) and voices.preview("af_bella", d) is None
    assert voices.preview("../manifest", d) is None and voices.preview("ff_siwis", _clips("ff_siwis")) is None
    assert voices.preview("af_heart", tempdir()) is None      # no manifest: nothing


def test_the_setup_page_serves_a_clip_and_nothing_else():
    status = ws.Status(tempdir(), "test")
    setup = ws.Setup(object(), status, port=0, bind="127.0.0.1")
    setup.clips = _clips("ef_dora")
    setup.serve()
    try:
        base = f"http://127.0.0.1:{setup.port}"
        r = urllib.request.urlopen(base + "/voice/ef_dora.mp3")
        assert r.headers["Content-Type"] == "audio/mpeg" and r.read() == b"ID3fake"
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(base + "/voice/em_alex.mp3")   # no clip
        assert e.value.code == 404
        other = urllib.request.urlopen(base + "/voice/..%2Fmanifest.mp3")   # not a clip: the page
        assert other.headers["Content-Type"].startswith("text/html")
    finally:
        setup.server.shutdown()


# ------------------------------------------------------------------ Settings' card

def _client(token="t0k3n"):
    app = FastAPI()
    app.include_router(config_ui.router)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 40000)),
                             base_url="http://127.0.0.1:7861",
                             headers={"Accept-Language": "es", **(
                                 {"authorization": "Bearer " + token} if token else {})})


def test_the_card_saves_the_voice_and_switches_the_open_session(monkeypatch):
    """Settings' Voice card: the list, the current voice and wake phrase; a save writes
    brain.env through the one save path (config_apply as root, faked to write the file)
    and this brain takes it at once, so the next session opens with it."""
    from teaport_brain import services
    monkeypatch.setenv("GATEWAY_TOKEN", "t0k3n")
    monkeypatch.setattr(engine_tts, "served_voices", lambda timeout=1.0, quiet=False: None)
    monkeypatch.setenv("TTS_VOICE", "af_heart")
    monkeypatch.setenv("TTS_LANGUAGE", "en")          # popped by the save
    etc = tempdir()
    with open(os.path.join(etc, "brain.env"), "w") as f:
        f.write("TTS_VOICE=af_heart\nTTS_LANGUAGE=en\n")
    monkeypatch.setattr(config_ui, "ETC_DIR", etc)
    written = []

    async def privileged(action, target, stdin=None, base=None, t=None):
        written.append((action, target))
        with open(os.path.join(etc, target), "w") as f:
            f.write(stdin)
    monkeypatch.setattr(config_ui, "_privileged", privileged)

    from teaport_brain import box_voice
    heard = []

    class Room:                                            # the open room session
        follow_box_voice = staticmethod(heard.append)
    room = Room()
    box_voice.follow(room)

    async def run():
        async with _client() as c:
            card = (await c.get("/api/voice")).json()
            assert card["voice"] == "af_heart" and card["lang"] == "en"
            assert [x["lang"] for x in card["languages"]] == ["en", "es", "it", "zh"]
            assert card["text"]["title"] == "Voz"
            bad = (await c.put("/api/voice", json={"voice": "ff_siwis"})).json()
            assert bad["ok"] is False and written == []
            ok = (await c.put("/api/voice", json={"voice": "em_alex"})).json()
            assert ok["ok"] and ok["voice"] == "em_alex"
            assert ok["message"] == i18n.get("es")._(config_ui.VOICE_TEXT["saved"])
            assert "llamada" in ok["message"]          # phone calls: from the next call
        async with _client(token="") as anon:
            assert (await anon.put("/api/voice", json={"voice": "ef_dora"})).status_code == 401
            assert (await anon.get("/api/voice")).status_code == 401
    asyncio.run(run())
    assert written == [("write", "brain.env")]
    assert open(os.path.join(etc, "brain.env")).read() == "TTS_VOICE=em_alex\n"
    assert os.environ["TTS_VOICE"] == "em_alex" and "TTS_LANGUAGE" not in os.environ
    assert services.make_tts()._voice == "em_alex"        # the next session's voice
    assert heard == ["em_alex"]                           # and the open one's, now
    box_voice._FOLLOWING.discard(room)


def test_settings_has_the_card_and_its_clip_route():
    page = open(os.path.join(os.path.dirname(config_ui.__file__), "static", "config.html"),
                encoding="utf-8").read()
    assert 'id="voice"' in page and "renderVoice()" in page and "/api/voice" in page
    assert "/config/voices/" in page

    async def run():
        async with _client() as c:
            assert (await c.get("/config/voices/af_heart.mp3")).status_code in (200, 404)
            assert (await c.get("/config/voices/manifest.json")).status_code == 404
            assert (await c.get("/config/voices/nope.mp3")).status_code == 404
    asyncio.run(run())


# ------------------------------------------------------------------ the clips

def _pin() -> dict:
    with open(os.path.join(REPO, "manifest", "stable.json"), encoding="utf-8") as f:
        return json.load(f)["models"]["kokoro"]


def test_the_shipped_clips_were_made_from_the_pinned_model():
    """Fails when the Kokoro pin moves: run tools/make_voice_clips.py on a GPU host
    (its header says how) and commit the clips and the manifest it writes."""
    m = voices.manifest()
    assert m.get("model_sha256") == _pin()["sha256"], (
        "the voice clips were made from another Kokoro model: regenerate them with "
        "tools/make_voice_clips.py")
    clips = m.get("clips") or {}
    files = {n[:-4] for n in os.listdir(voices.CLIPS_DIR) if n.endswith(".mp3")}
    assert files == set(clips), "clips and manifest disagree"
    total = 0
    for voice, info in clips.items():
        path = os.path.join(voices.CLIPS_DIR, voice + ".mp3")
        data = open(path, "rb").read()
        total += len(data)
        assert hashlib.sha256(data).hexdigest() == info["sha256"], voice
        lang = i18n.voice_lang(voice)
        assert info["text"] == voices.CLIP_TEXT[lang], voice
    assert total < 2 * 1024 * 1024


def _tone_wav(secs=1.0, rate=24000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"".join(struct.pack("<h", int(8000 * math.sin(i / 10)))
                               for i in range(int(secs * rate))))
    return buf.getvalue()


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_the_clip_script_makes_clips_through_the_engines_synthesis(monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "make_voice_clips", os.path.join(REPO, "tools", "make_voice_clips.py"))
    mk = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mk)
    asked = []

    class Engine(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            body = json.dumps({"voices": ["af_heart", "ef_dora"]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            asked.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            body = _tone_wav()
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Engine)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    model = os.path.join(tempdir(), "model.gguf")
    with open(model, "wb") as f:
        f.write(b"a model")
    monkeypatch.setattr(mk, "pinned", lambda: {"sha256": hashlib.sha256(b"a model").hexdigest(),
                                               "url": "https://x/Kokoro.gguf"})
    out = tempdir()
    try:
        engine = f"http://127.0.0.1:{server.server_address[1]}"
        with open(os.path.join(out, "bm_lewis.mp3"), "wb") as f:   # a clip no longer made
            f.write(b"old")
        assert mk.main(["--engine", engine, "--model", model, "--out", out]) == 0
    finally:
        server.shutdown()
    m = voices.manifest(out)
    assert set(m["clips"]) == {"af_heart", "ef_dora"}          # the rest: not in the model
    assert not os.path.exists(os.path.join(out, "bm_lewis.mp3"))
    assert {"input": voices.CLIP_TEXT["es"], "voice": "ef_dora", "response_format": "wav"} in asked
    assert voices.preview("ef_dora", out) is not None
    assert open(voices.preview("ef_dora", out), "rb").read()[:3] in (b"ID3", b"\xff\xfb", b"\xff\xf3")


def test_the_clip_script_refuses_a_model_that_is_not_the_pin(monkeypatch, capsys):
    spec = importlib.util.spec_from_file_location(
        "make_voice_clips", os.path.join(REPO, "tools", "make_voice_clips.py"))
    mk = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mk)
    model = os.path.join(tempdir(), "other.gguf")
    with open(model, "wb") as f:
        f.write(b"not the pin")
    assert mk.main(["--engine", "http://127.0.0.1:9", "--model", model, "--out", tempdir()]) == 1
    assert "not the pinned model" in capsys.readouterr().err



def test_a_settings_save_names_the_text_it_was_made_from(monkeypatch):
    """config_ui's writes carry --base (config_apply refuses one made from a stale read,
    under its lock): the file changed meanwhile is a 409, not a lost write (#558 review)."""
    from fastapi import HTTPException
    from teaport_brain import config_apply
    ran = []

    async def run(*argv, stdin=None, **kw):
        ran.append(argv)
        return config_apply.CHANGED, "", "brain.env changed since it was read: not written"
    monkeypatch.setattr(config_ui, "_run", run)
    with pytest.raises(HTTPException) as e:
        asyncio.run(config_ui._privileged("write", "brain.env", stdin="A=1\n", base="abc"))
    assert e.value.status_code == 409 and ran[0][-3:] == ("brain.env", "--base", "abc")
    assert config_apply.digest("A=1\n") == __import__("teaport_brain.box_voice").box_voice.digest("A=1\n")


def test_the_clip_script_reads_the_model_the_engine_unit_loads():
    spec = importlib.util.spec_from_file_location(
        "make_voice_clips", os.path.join(REPO, "tools", "make_voice_clips.py"))
    mk = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mk)
    shown = ("{ path=/opt/teaport/bin/voxtral ; argv[]=/opt/teaport/bin/voxtral -d m --serve 8000 "
             "--tts-model /opt/teaport/models/kokoro/Kokoro_espeak_F16.gguf --vad ; }")
    assert mk.unit_model(lambda: shown) == "/opt/teaport/models/kokoro/Kokoro_espeak_F16.gguf"
    assert mk.unit_model(lambda: "") is None


def test_a_conflict_is_said_to_the_owner_in_their_words(monkeypatch):
    from fastapi import HTTPException
    from teaport_brain import config_apply

    async def run(*argv, stdin=None, **kw):
        return config_apply.CHANGED, "", "changed"
    monkeypatch.setattr(config_ui, "_run", run)
    with pytest.raises(HTTPException) as e:
        asyncio.run(config_ui._privileged("write", "brain.env", stdin="A=1\n", base="a" * 64,
                                          t=i18n.get("es")))
    assert e.value.detail == i18n.get("es")._(config_ui.CHANGED_TEXT)
    assert "Reload" in config_ui.CHANGED_TEXT and "Recarga" in e.value.detail


def test_the_card_does_not_promise_the_next_conversation():
    page = open(os.path.join(os.path.dirname(config_ui.__file__), "static", "config.html"),
                encoding="utf-8").read()
    assert "The next conversation speaks the new voice" not in page

if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
