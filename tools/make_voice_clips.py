#!/usr/bin/env python3
#
# teaport — make the voice preview clips the setup page and Settings play (#558).
#
# One short clip per setup voice (brain/teaport_brain/voices.py: every voice of every
# language in SETUP_LANGUAGES, held ones too, so offering one needs no new clips), saying
# its language's greeting (voices.CLIP_TEXT), as MP3 mono at 32 kbps (every phone browser
# plays MP3, iOS Safari included), into brain/teaport_brain/voice_clips/, with the
# manifest naming the model they were made with and each clip's SHA-256.
#
# Who runs it, and when: the maintainer, on a GPU host with the teaport engine (jetson06
# or any box with the engine running), whenever tests/test_voices.py fails because the
# Kokoro pin (manifest/stable.json models.kokoro) moved. Then commit the clips and the
# manifest.
#
# The clips are the engine's own speech: they go through its ordinary synthesis
# (POST /v1/audio/speech), so each carries the engine's AI watermark like any other
# speech it makes. Nothing here strips or bypasses it; the only step after the engine is
# the MP3 encode.
#
#   PYTHONPATH=brain python3 tools/make_voice_clips.py --engine http://127.0.0.1:8000
#
# The engine does not say which model it runs (no endpoint names it), so the model file
# is hashed here and must be the pinned one. On a box, it is the one the engine unit
# loads (teaport-engine's --tts-model, read with systemctl); elsewhere --model must name
# the file the engine at --engine loaded, and it is on whoever runs this to make sure it
# is. Needs ffmpeg (with libmp3lame).
#
import argparse
import hashlib
import json
import os
import subprocess
import sys
import urllib.request
import wave
import io

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "brain"))

from teaport_brain import voices  # noqa: E402

PIN = os.path.join(REPO, "manifest", "stable.json")
BITRATE = "32k"
# The page wants a short clip; a longer one is said, not refused.
MAX_SECS = 4.5


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def unit_model(show=None) -> str | None:
    """The Kokoro model teaport-engine loads (its ExecStart's --tts-model), or None
    without that unit."""
    try:
        line = (show or (lambda: subprocess.run(
            ["systemctl", "show", "-p", "ExecStart", "--value", "teaport-engine"],
            capture_output=True, text=True, timeout=10).stdout))()
    except (OSError, subprocess.SubprocessError):
        return None
    words = line.replace(";", " ").split()
    return words[words.index("--tts-model") + 1] if "--tts-model" in words[:-1] else None


def pinned() -> dict:
    with open(PIN, encoding="utf-8") as f:
        return json.load(f)["models"]["kokoro"]


def setup_voices() -> list[tuple[str, str]]:
    """(voice, catalog language) for every voice of every setup language."""
    return [(v, lang) for lang in voices.SETUP_LANGUAGES
            for code in voices.espeak_codes(lang) for v in voices.ENGINE_VOICES[code]]


def synthesize(engine: str, voice: str, text: str, timeout: float = 60.0) -> bytes:
    """WAV bytes from the engine's ordinary synthesis (its watermark included)."""
    req = urllib.request.Request(
        engine.rstrip("/") + "/v1/audio/speech",
        data=json.dumps({"input": text, "voice": voice, "response_format": "wav"}).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def seconds(wav_bytes: bytes) -> float:
    with wave.open(io.BytesIO(wav_bytes)) as w:
        return w.getnframes() / float(w.getframerate())


def to_mp3(wav_bytes: bytes, out: str) -> None:
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", "pipe:0",
                    "-ac", "1", "-codec:a", "libmp3lame", "-b:a", BITRATE,
                    "-map_metadata", "-1", out], input=wav_bytes, check=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="make the voice preview clips (teaport #558)")
    ap.add_argument("--engine", required=True, help="the engine's HTTP base, e.g. http://127.0.0.1:8000")
    ap.add_argument("--model", help="the Kokoro GGUF the engine loaded (hashed); default: "
                    "teaport-engine's --tts-model on this box")
    ap.add_argument("--out", default=voices.CLIPS_DIR)
    args = ap.parse_args(argv)
    pin = pinned()
    model = args.model or unit_model()
    if not model:
        print("no --model, and no teaport-engine unit here to read it from", file=sys.stderr)
        return 1
    args.model = model
    have = sha256_file(args.model)
    if have != pin["sha256"]:
        print(f"{args.model} is not the pinned model ({have} != {pin['sha256']})", file=sys.stderr)
        return 1
    served = voices.fetch_served(args.engine.rstrip("/"))
    os.makedirs(args.out, exist_ok=True)
    clips = {}
    for voice, lang in setup_voices():
        if voice not in served:
            print(f"{voice}: not in the engine's model, skipped")
            continue
        text = voices.CLIP_TEXT[lang]
        wav_bytes = synthesize(args.engine, voice, text)
        secs = seconds(wav_bytes)
        path = os.path.join(args.out, voice + ".mp3")
        to_mp3(wav_bytes, path)
        clips[voice] = {"text": text, "sha256": sha256_file(path), "secs": round(secs, 2)}
        print(f"{voice}: {secs:.2f} s, {os.path.getsize(path)} bytes"
              + ("  (longer than the page wants)" if secs > MAX_SECS else ""))
    for name in os.listdir(args.out):   # clips of voices no longer made
        if name.endswith(".mp3") and name[:-4] not in clips:
            os.unlink(os.path.join(args.out, name))
    manifest = voices.manifest(args.out)
    manifest.update({"model": pin["url"].rsplit("/", 1)[-1], "model_sha256": pin["sha256"],
                     "bitrate": BITRATE, "clips": clips})
    with open(os.path.join(args.out, voices.CLIPS_MANIFEST), "w", encoding="utf-8") as f:
        f.write(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
    total = sum(os.path.getsize(os.path.join(args.out, v + ".mp3")) for v in clips)
    print(f"{len(clips)} clips, {total} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
