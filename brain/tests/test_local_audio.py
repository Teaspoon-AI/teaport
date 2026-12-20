"""local_audio: the format conversions, the real-time playback feed, the face tap and the
reconnect policy (fake aplay/arecord processes and a fake /talk; no sound card)."""
import asyncio
import json
import os
import sys
import time

import numpy as np
import pytest
import soxr

from teaport_brain import local_audio as la
from tempdirs import tempdir


@pytest.fixture(autouse=True)
def _no_wake_words(monkeypatch):
    """The bridge without wake words unless a test sets them: the box ships with the
    phrase of its voice's language (test_unset_wake_words_are_the_voices_and_empty_is_none)."""
    monkeypatch.setattr(la, "WAKE_WORDS", "")


def test_unset_wake_words_are_the_voices_and_empty_is_none():
    """Unset, the bridge is in wake mode and asks the brain for the voice language's
    phrase (#558: the brain picks it per session, tests/test_box_voice.py); set empty, none."""
    from teaport_brain.settings import setting
    assert setting("LOCAL_AUDIO_WAKE_WORDS", default=None, env={}) is None
    assert setting("LOCAL_AUDIO_WAKE_WORDS", default=None, env={"LOCAL_AUDIO_WAKE_WORDS": ""}) == ""
    assert setting("LOCAL_AUDIO_WAKE_WORDS", default=None, env={"LOCAL_AUDIO_WAKE_WORDS": " hey tea "}) == "hey tea"


def _tone(rate, secs, hz=440, amp=8000):
    t = np.arange(int(rate * secs)) / rate
    return (amp * np.sin(2 * np.pi * hz * t)).astype("<i2")


def test_capture_picks_the_configured_channel_and_upsamples():
    left, right = _tone(16000, 1.0, 440), _tone(16000, 1.0, 880)
    raw = np.stack([left, right], axis=1).tobytes()
    out = {}
    for ch in (0, 1):
        rs = soxr.ResampleStream(16000, 24000, 1, dtype="int16")
        out[ch] = np.frombuffer(la.capture_to_relay(raw, rs, ch), dtype="<i2")
        assert abs(len(out[ch]) - 24000) < 1000  # 1 s at 24 kHz, minus resampler latency
    # Different channels in -> different audio out (zero crossings ~ 2 * frequency).
    zc = lambda x: int(np.sum(np.diff(np.sign(x)) != 0))
    assert 1.8 < zc(out[1]) / zc(out[0]) < 2.2


def test_relay_to_device_is_16k_stereo_with_identical_channels():
    rs = soxr.ResampleStream(24000, 16000, 1, dtype="int16")
    dev = np.frombuffer(la.relay_to_device(_tone(24000, 1.0).tobytes(), rs), dtype="<i2")
    assert abs(len(dev) - 2 * 16000) < 1500  # minus resampler latency
    frames = dev.reshape(-1, 2)
    assert (frames[:, 0] == frames[:, 1]).all()


class _Clock:
    t = 100.0
    def __call__(self):
        return self.t


def _playback():
    clock, sunk = _Clock(), []
    return la.Playback(sunk.append, clock), clock, sunk


def test_idle_playback_feeds_silence_and_stays_ahead_of_the_clock():
    play, clock, sunk = _playback()
    play.pump()
    assert sunk and all(c == bytes(len(c)) for c in sunk)
    ahead = len(sunk) * la.CHUNK_MS / 1000
    assert la.LEAD_SECS <= ahead < la.LEAD_SECS + 0.03
    n = len(sunk)
    play.pump()  # no time passed -> nothing more to write
    assert len(sunk) == n
    clock.t += 0.5
    play.pump()
    assert len(sunk) > n


def test_speech_is_played_and_clear_drops_what_was_not_yet_handed_over():
    play, clock, sunk = _playback()
    play.pump()
    quiet = len(sunk)
    play.push(_tone(24000, 2.0).tobytes(), voiced=True)
    assert play.speaking
    clock.t += 0.5
    play.pump()
    spoken = b"".join(sunk[quiet:])
    assert any(spoken)  # real audio reached the card
    play.clear()
    assert not play.speaking
    clock.t += 0.5
    before = len(sunk)
    play.pump()
    assert all(c == bytes(len(c)) for c in sunk[before:])  # silence after the flush


def test_mouth_level_tracks_loudness():
    def mouth(pcm):
        return la.mouth_opening(la.level_db(pcm))
    assert mouth(np.zeros(640, "<i2")) == 0.0
    quiet = mouth(np.full(640, 50, "<i2"))       # ~ -56 dBFS
    mid = mouth(np.full(640, 2000, "<i2"))       # ~ -24 dBFS
    loud = mouth(np.full(640, 20000, "<i2"))     # ~ -4 dBFS
    assert quiet == 0.0 and 0.6 < mid < 1.0 and loud == 1.0


def test_mouth_levels_come_due_when_their_audio_is_heard():
    play, clock, sunk = _playback()
    play.push(np.tile(_tone(24000, 0.2), 1).tobytes(), voiced=True)   # 200 ms of speech
    play.pump()                                         # card primed LEAD_SECS ahead
    assert play.mouth_due(clock.t - 0.001) is None      # nothing heard yet
    first = play.mouth_due(clock.t)                     # the first chunk plays now
    assert first is not None and first > 0.5
    assert play.mouth_due(clock.t) is None              # each level is delivered once
    clock.t += 0.3
    play.pump()
    levels = [play.mouth_due(clock.t + i * 0.02) for i in range(20)]
    assert 0.0 in levels                                # the tail of silence closes it


def test_uncaptioned_audio_never_moves_the_mouth_until_a_caption_vouches_for_it():
    play, clock, sunk = _playback()
    play.push(_tone(24000, 0.5).tobytes())              # the thinking sound: no caption
    assert not play.speaking
    play.pump()
    assert play.mouth_due(clock.t + 0.05) == 0.0        # loud, but not speech
    play.mark_voiced()                                  # a caption: it was the reply after all
    assert play.speaking
    assert play.mouth_due(clock.t + 0.1) > 0.5          # chunks already handed to the card...
    clock.t += 0.2
    play.pump()
    assert play.mouth_due(clock.t + 0.1) > 0.5          # ...and the ones still queued then


def test_resync_follows_the_card_not_the_first_write():
    """aplay took 150 ms to start: the card has played less than the wall clock says.
    Re-anchored, the feed stops until it is LEAD_SECS ahead of the CARD again, and a
    chunk's mouth level comes due when the card plays it."""
    play, clock, sunk = _playback()
    play.push(_tone(24000, 2.0).tobytes(), voiced=True)
    play.pump()
    clock.t += 0.3
    play.pump()
    written = len(sunk)
    assert written * la.CHUNK_MS / 1000 >= 0.3 + la.LEAD_SECS
    played = int(0.15 * la.DEVICE_RATE)                 # really: started at +150 ms
    play.resync(played, clock.t)
    clock.t += 0.1
    play.pump()
    assert len(sunk) == written                         # backlog was 270 ms: nothing new
    # The chunk at 0.4 s of audio is heard 0.25 s after the resync (0.4 - 0.15), not at +0.1.
    pos = 0.4
    play.mouth_due(clock.t - 0.1 + (pos - 0.15) - 0.001)
    assert play._levels[0][0] / la.DEVICE_RATE == pos
    clock.t += 0.5
    play.pump()
    ahead = len(sunk) * la.CHUNK_MS / 1000 - (0.15 + 0.6)   # card has played 0.75 s now
    assert la.LEAD_SECS <= ahead < la.LEAD_SECS + 0.03


def test_echo_free_waits_out_the_last_sound():
    play, clock, sunk = _playback()
    assert play.echo_free(clock.t)
    play.push(_tone(24000, 0.1).tobytes())
    assert not play.echo_free(clock.t)                  # queued
    play.pump()
    assert not play.echo_free(clock.t + 0.1)            # still playing
    assert play.echo_free(clock.t + 0.12 + la.ECHO_TAIL_SECS)


RUNNING = """state: RUNNING
owner_pid   : 15188
trigger_time: 6167.636218837
tstamp      : 0.000000000
delay       : 4148
avail       : 680
avail_max   : 3840
-----
hw_ptr      : 28560
appl_ptr    : 32680
"""


def test_pcm_status_parsing():
    # RUNNING is verbatim from a 6.8 kernel (hda, aplay --buffer-time=100000).
    st = la.parse_pcm_status(RUNNING)
    assert st == {"state": "RUNNING", "owner_pid": 15188, "hw_ptr": 28560,
                  "appl_ptr": 32680, "delay": 4148}
    # Played, in our own count: written, less what is on the way (pipe) and in the card.
    assert la.played_frames(st, 40000, 960) == 40000 - 960 - 4148
    assert la.parse_pcm_status("closed\n") is None
    assert la.parse_pcm_status("error -19\n") is None
    assert la.played_frames(dict(st, state="XRUN"), 40000, 0) is None
    assert la.played_frames(dict(st, delay=10**9), 40000, 0) is None   # nonsense: no resync
    assert la.played_frames(st, 1000, 0) == 0       # never below nothing played


def test_an_underrun_does_not_send_the_timeline_hours_ahead():
    """aplay recovers from an underrun with snd_pcm_prepare, which sets hw_ptr back to 0.
    Anchored on hw_ptr, the feed then thought itself as far ahead of the card as the
    bridge had been up, wrote nothing, and the room heard nothing for hours (the box,
    11-01..02). Counted back from what we wrote, the lead stays what is really queued."""
    play, clock, sunk = _playback()
    for _ in range(3000):                               # an hour, in 1.2 s steps
        clock.t += 1.2
        play.pump()
    after_reset = dict(la.parse_pcm_status(RUNNING), hw_ptr=320, appl_ptr=1920, delay=1600)
    play.resync(la.played_frames(after_reset, play.written, 0), clock.t)
    before = len(sunk)
    clock.t += 0.1
    play.pump()
    assert len(sunk) > before                           # still feeding the card
    assert play.written / la.DEVICE_RATE - (clock.t - play._start) < la.LEAD_SECS + 0.03


def _watch(feeding, freeze=0.0, secs=0.6):
    """Card._stall_watch on a stand-in card with STALL_SECS 0.2 and no grace: a feeder
    writes and moves the card while `feeding()` is true; `freeze` blocks the whole event
    loop once, that long. Returns the CardError raised within `secs`, or None."""
    import asyncio
    from types import SimpleNamespace

    async def go():
        card = SimpleNamespace(play=SimpleNamespace(wrote_at=time.monotonic()),
                               _moved_at=time.monotonic())

        async def feeder():
            while True:
                if feeding():
                    card.play.wrote_at = card._moved_at = time.monotonic()
                await asyncio.sleep(0.01)

        async def blocker():
            await asyncio.sleep(0.1)
            time.sleep(freeze)                     # the loop itself stands still

        tasks = [asyncio.create_task(feeder()), asyncio.create_task(blocker())]
        try:
            await asyncio.wait_for(la.Card._stall_watch(card, time.monotonic()), secs)
        except la.CardError as e:
            return e
        except asyncio.TimeoutError:
            return None
        finally:
            for t in tasks:
                t.cancel()
    saved = la.STALL_SECS, la.STALL_GRACE_SECS
    la.STALL_SECS, la.STALL_GRACE_SECS = 0.2, 0.0
    try:
        return asyncio.run(go())
    finally:
        la.STALL_SECS, la.STALL_GRACE_SECS = saved


def test_the_watchdog_is_a_task_of_its_own_and_forgives_a_frozen_loop():
    # Its own task: a feed blocked in drain() cannot silence it. A healthy feed never
    # trips it; one that stops does, within STALL_SECS; and a whole event loop frozen
    # past STALL_SECS (nothing could write, aplay recovers once the feed writes again) is
    # not taken for a dead card.
    assert _watch(lambda: True) is None
    start = time.monotonic()
    err = _watch(lambda: time.monotonic() - start < 0.15)
    assert err is not None and "stalled" in str(err)
    assert _watch(lambda: True, freeze=0.3) is None


def test_a_card_that_stops_moving_or_a_feed_that_stops_writing_is_a_stall():
    S, G = la.STALL_SECS, la.STALL_GRACE_SECS
    assert la.playback_stalled(G - 0.1, 0.0, None, -100.0) is None      # still opening
    assert la.playback_stalled(G + 5, 0.0, G + 4, G + 5) is None        # moving, writing
    assert "not moved" in la.playback_stalled(G + 5, 0.0, G + 5 - S, G + 5)
    assert "nothing written" in la.playback_stalled(G + 5, 0.0, None, G + 5 - S)
    assert la.playback_stalled(G + 5, 0.0, None, G + 5 - S + 0.1) is None


def test_pcm_status_dir_from_the_device_string():
    assert la.pcm_status_dir("hw:CARD=Array,DEV=0") == "/proc/asound/Array/pcm0p"
    assert la.pcm_status_dir("hw:2,1") == "/proc/asound/card2/pcm1p"
    assert la.pcm_status_dir("hw:Array") == "/proc/asound/Array/pcm0p"
    assert la.pcm_status_dir("hw:CARD=Array") == "/proc/asound/Array/pcm0p"
    for other in ("plughw:CARD=Array,DEV=0", "default", "sysdefault:CARD=Array", "hw:../x,0"):
        assert la.pcm_status_dir(other) is None


def test_read_pcm_status_picks_our_substream():
    d = tempdir()
    for sub, text in (("sub0", RUNNING.replace("15188", "999")), ("sub1", RUNNING), ("sub2", "closed\n")):
        os.makedirs(os.path.join(d, sub))
        with open(os.path.join(d, sub, "status"), "w") as f:
            f.write(text)
    assert la.read_pcm_status(d, 15188)["owner_pid"] == 15188
    assert la.read_pcm_status(d, 4242) is None
    assert la.read_pcm_status("/nonexistent", 15188) is None


def test_voice_gate_wakes_on_speech_not_on_the_room():
    gate = la.VoiceGate(-40)
    assert not any(gate.feed(-50) for _ in range(200))          # the room, idle
    assert not any(gate.feed(-20 if i % 3 == 0 else -55) for i in range(60))  # door knocks
    gate.reset()
    hits = [gate.feed(-30 if i % 5 else -48) for i in range(20)]  # speech with dips
    assert hits[-1] and not hits[10]


def _face(clock=None):
    sent = []
    face = la.FaceTap(send=lambda b: sent.append(json.loads(b)), clock=clock or _Clock())
    return face, sent


def test_face_follows_a_turn():
    clock = _Clock()
    face, sent = _face(clock)
    face.user("what's the", False)
    face.user("what's the weather", False)  # still listening: no repeat
    face.user("what's the weather", True)
    face.audio()                             # first TTS audio: not speaking yet
    assert face.assistant("It is", False)
    assert face.voiced
    face.assistant("It is", False)           # a repeat without new words keeps it voiced
    assert face.voiced
    face.assistant("It is sunny today", False)
    face.assistant("It is sunny today.", True)
    assert face.voiced                       # the last word's audio is still to come
    face.audio()                             # ... and arrives after the final: speech
    clock.t += 1                             # heard out (no audio since)
    assert not face.voiced
    face.quiet()
    assert sent == [
        {"state": "listening"}, {"state": "thinking"}, {"state": "speaking"},
        {"text": "It is sunny today."}, {"state": "idle"},
    ]


def test_the_face_speaks_again_when_a_paused_reply_goes_on():
    """#255 review: the speaker is quiet through a barge-in pause, so the face goes idle
    (or listening to the user's words); at the pause's end it speaks again, so the
    resumed audio's mouth is drawn -- not after a cut."""
    clock = _Clock()
    face, sent = _face(clock)
    face.state("speaking")
    face.paused(True)
    face.user("hold on", False)                     # the user, over the paused reply
    face.quiet()
    face.paused(False)
    sent.clear()
    face.mouth(0.8)
    assert sent and sent[0] == {"mouth": 0.8}, sent
    face.paused(True)
    face.interrupted()                              # the reply was cut meanwhile
    face.paused(False)
    assert face._state == "listening", "a cut reply does not come back"
    face.state("speaking")
    face.paused(True)
    face.ended()                                    # the session ended paused
    face.paused(False)                              # (a stray "off" in the next)
    assert face._state == "idle", "a reply from an ended session does not come back"


def test_a_barge_in_pause_keeps_an_awake_conversation_busy():
    """The keep-alive does not end a conversation on a pause's quiet (#255)."""
    quiet, pause = _Quiet(), la.Pause()
    assert not la.conversation_busy(quiet, quiet, {}, False, pause, 0.0)
    pause.set(True)
    assert la.conversation_busy(quiet, quiet, {}, False, pause, 0.0)
    pause.set(False)
    assert la.conversation_busy(quiet, quiet, {}, True, pause, 0.0), "a call's hold"
    assert la.conversation_busy(quiet, quiet, {"c": 5.0}, False, pause, 0.0), "owed"


def test_a_pause_message_reaches_the_restart_and_the_face():
    clock = _Clock()
    face, sent = _face(clock)
    pause = la.Pause(clock)
    face.state("speaking")
    la.paused({"type": "pause", "on": True}, pause, face)
    face.quiet()
    assert pause.on
    la.paused({"type": "pause", "on": False}, pause, face)
    assert not pause.on and face._state == "speaking"


def test_face_mouth_sends_only_real_moves_and_keeps_an_open_mouth_alive():
    clock = _Clock()
    face, sent = _face(clock)
    face.mouth(0.8)                          # not speaking: nothing
    assert sent == []
    face.state("speaking")
    sent.clear()
    for lv in (0.0, 0.02, 0.5, 0.52, 0.9, 0.3, 0.0, 0.0):
        face.mouth(lv)
    assert sent == [{"mouth": 0.5}, {"mouth": 0.9}, {"mouth": 0.3}, {"mouth": 0.0}]
    sent.clear()
    face.mouth(1.0)
    for _ in range(10):                      # a steady, clamped vowel for 0.5 s
        clock.t += 0.05
        face.mouth(1.0)
    assert len(sent) >= 3 and all(e == {"mouth": 1.0} for e in sent)
    face.interrupted()                       # barge-in shuts the mouth
    assert sent[-2:] == [{"mouth": 0.0}, {"state": "listening"}]


def test_face_barge_in_and_new_caption():
    face, sent = _face()
    face.assistant("Let me tell you", False)
    face.interrupted()
    face.assistant("Sure", False)            # a new utterance: speaking again
    assert sent == [{"state": "speaking"}, {"state": "listening"}, {"state": "speaking"}]
    face.quiet()
    assert sent[-1] == {"state": "idle"}
    n = len(sent)
    face.quiet()                             # already idle: nothing
    assert len(sent) == n


def test_face_thinking_sound_is_thinking_not_speaking():
    clock = _Clock()
    face, sent = _face(clock)
    face.user("look that up", True)
    face.assistant("I'll check.", True)      # the filler, one final
    face.quiet()                             # filler heard out, no bed yet: idle
    for _ in range(int(la.FACE_BED_SECS / 0.04) + 2):   # then the typing bed, 40 ms frames
        clock.t += 0.04
        face.audio()
        face.tick()
        face.mouth(0.0)
    assert sent[-1] == {"state": "thinking"}
    for _ in range(int(40 / 0.04)):          # a 40 s consult: still thinking
        clock.t += 0.04
        face.audio()
        face.tick()
    assert sent[-1] == {"state": "thinking"}
    assert not any(e.get("state") == "speaking" for e in sent[2:])
    clock.t += la.FACE_STALE_SECS            # it ended without a reply
    face.tick()
    assert sent[-1] == {"state": "idle"}


def test_face_stuck_states_time_out_from_the_last_activity():
    clock = _Clock()
    face, sent = _face(clock)
    face.interrupted()                       # a barge-in that led nowhere
    clock.t += la.FACE_STALE_SECS - 1
    face.tick()
    assert sent[-1] == {"state": "listening"}
    face.user("hm", False)                   # activity restarts the clock
    clock.t += la.FACE_STALE_SECS - 1
    face.tick()
    assert sent[-1] == {"state": "listening"}
    clock.t += 1
    face.tick()
    assert sent[-1] == {"state": "idle"}


def test_face_ended_resets_the_avatar():
    face, sent = _face()
    face.assistant("Hello there", False)
    face.mouth(0.7)
    face.ended()
    assert sent[-2:] == [{"mouth": 0.0}, {"state": "idle"}]
    assert not face.voiced


def test_face_without_a_daemon_is_silent():
    face = la.FaceTap(path="/nonexistent/face.sock")
    face.state("speaking")                   # must not raise
    face.mouth(0.8)


def test_token_is_url_encoded(monkeypatch):
    monkeypatch.setattr(la, "GATEWAY_TOKEN", "a+b&c=d %")
    monkeypatch.setattr(la, "URL", "ws://h/talk")
    assert la._url() == ("ws://h/talk?features=volume,restart,local,phonemes,mood,typing,pause&client=local-audio"
                         f"&keepalive={la.KEEPALIVE_SECS:g}&token=a%2Bb%26c%3Dd%20%25")


# ------------------------------------------------- the reconnect policy, end to end

APLAY = "import sys\nwhile sys.stdin.buffer.read(4096): pass\n"
# Paced 20 ms capture chunks: silence, or a loud tone while the flag file exists.
ARECORD = """import os, sys, time, math
flag = sys.argv[1]
loud = b"".join(int(8000 * math.sin(i / 3)).to_bytes(2, "little", signed=True) * 2 for i in range(320))
t = time.monotonic()
while True:
    sys.stdout.buffer.write(loud if os.path.exists(flag) else bytes(1280))
    sys.stdout.buffer.flush()
    t += 0.02
    time.sleep(max(0, t - time.monotonic()))
"""
DEAD = "import sys\nsys.stderr.write('arecord: pcm_read: Input/output error\\n')\nsys.exit(1)\n"


def _fake_card(monkeypatch, capture_script):
    """Fakes aplay and the capture; returns the flag file that makes the capture loud."""
    d = tempdir()
    flag = os.path.join(d, "speaking")

    async def spawn(*argv, **kw):
        script = APLAY if argv[0] == "aplay" else capture_script
        return await asyncio.create_subprocess_exec(sys.executable, "-c", script, flag, **kw)
    monkeypatch.setattr(la, "_spawn", spawn)
    monkeypatch.setattr(la, "DEVICE", "fake")
    monkeypatch.setattr(la, "RETRY_SECS", 0.3)
    monkeypatch.setattr(la, "FACE_SOCK", os.path.join(d, "face.sock"))
    monkeypatch.setattr(la, "VOLUME_FILE", os.path.join(d, "volume.json"))
    # No real XVF3800: run on the box, the bridge would set the live chip. A test that
    # wants a chip passes its own fake to the Card.
    monkeypatch.setattr(la, "echo_control", lambda: None)

    async def unknown():
        return None                              # a brain that cannot say (no /talk/status here)
    monkeypatch.setattr(la, "talk_active", unknown)
    monkeypatch.setattr(la, "_wanted_sync", lambda: None)   # ...nor asks for the room
    return flag


async def _talk(on_connect):
    """A fake /talk; on_connect(ws, n) runs per connection. Returns (server, url)."""
    import websockets
    count = [0]

    async def handler(ws):
        count[0] += 1
        await on_connect(ws, count[0])

    server = await websockets.serve(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, f"ws://127.0.0.1:{port}/talk", count


def test_dead_card_never_dials(monkeypatch):
    _fake_card(monkeypatch, DEAD)

    async def run():
        async def on_connect(ws, n):
            await ws.close()
        server, url, count = await _talk(on_connect)
        monkeypatch.setattr(la, "URL", url)
        bridge = asyncio.create_task(la.run_bridge())
        await asyncio.sleep(3.0)                 # three capture attempts, a retry, more
        bridge.cancel()
        await asyncio.gather(bridge, return_exceptions=True)
        server.close()
        return count[0]

    assert asyncio.run(run()) == 0


def test_first_session_dials_at_once_later_ones_wait_for_a_voice(monkeypatch):
    flag = _fake_card(monkeypatch, ARECORD)
    got = {}

    async def run():
        async def on_connect(ws, n):
            if n == 1:
                await ws.close()                 # the brain hung up (idle timeout, eviction)
                return
            first = await asyncio.wait_for(ws.recv(), 2)
            got["burst"] = len(first)
            total, t0 = len(first), asyncio.get_running_loop().time()
            while asyncio.get_running_loop().time() - t0 < 0.05:   # the pre-roll, at once
                total += len(await asyncio.wait_for(ws.recv(), 1))
            got["preroll"] = total
            await ws.close()

        server, url, count = await _talk(on_connect)
        monkeypatch.setattr(la, "URL", url)
        bridge = asyncio.create_task(la.run_bridge())
        for _ in range(100):
            await asyncio.sleep(0.05)
            if count[0]:
                break
        assert count[0] == 1                     # dialled at start, no voice needed
        await asyncio.sleep(2.0)
        assert count[0] == 1                     # ended: no redial on a timer
        open(flag, "w").close()                  # someone speaks
        for _ in range(60):
            await asyncio.sleep(0.05)
            if count[0] == 2:
                break
        os.unlink(flag)
        await asyncio.sleep(0.5)
        bridge.cancel()
        await asyncio.gather(bridge, return_exceptions=True)
        server.close()
        return count[0]

    assert asyncio.run(run()) == 2
    # >= the WAKE_SECS of voice that woke it (24 kHz mono = 48 bytes/ms), sent as a burst.
    assert got["preroll"] >= 48 * la.WAKE_SECS * 1000 * 0.9, got


def test_talk_status_carries_the_brains_ask_for_the_room(monkeypatch):
    # #457: the brain asks the room's bridge to open a session by itself
    from types import SimpleNamespace
    gs = _gateway()
    from teaport_brain import first_boot
    monkeypatch.setenv("GATEWAY_TOKEN", "secret")
    req = SimpleNamespace(query_params={}, headers={"authorization": "Bearer secret"})
    from teaport_brain import session_arbiter as arb
    monkeypatch.setattr(arb, "ARBITER", arb.SessionArbiter())
    monkeypatch.setattr(first_boot, "_wanted", None)
    ask = first_boot.want_room("first-boot")
    assert asyncio.run(gs.talk_status(req))["wanted"] == {"why": "first-boot", "id": ask}
    assert first_boot.want_room("first-boot") != ask          # each ask its own id
    # not while anything holds the engine: a room dial then is refused, and the refusal
    # spoken to the room (the busy line, to nobody)
    a = arb.SessionArbiter()
    monkeypatch.setattr(arb, "ARBITER", a)
    a._holder = arb.Claim(arb.TALK)
    assert asyncio.run(gs.talk_status(req))["wanted"] is None
    a._holder = None
    a._calls_waiting = 1                                       # a call asking for it
    assert asyncio.run(gs.talk_status(req))["wanted"] is None
    a._calls_waiting = 0
    assert asyncio.run(gs.talk_status(req))["wanted"] is not None
    first_boot.room_answered()
    assert asyncio.run(gs.talk_status(req))["wanted"] is None


def test_status_polls_stay_out_of_the_access_log():
    import logging
    gs = _gateway()
    f = gs._QuietStatusPolls()

    def rec(method, path, code):
        return logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1,
                                 '%s - "%s %s HTTP/%s" %d',
                                 ("127.0.0.1:5", method, path, "1.1", code), None)
    assert not f.filter(rec("GET", "/talk/status", 200))       # every few seconds: left out
    assert f.filter(rec("GET", "/talk/status", 401))           # a refused one is logged
    assert f.filter(rec("GET", "/health", 200))
    assert f.filter(rec("POST", "/talk/status", 200))


def test_wanted_is_read_only_when_it_names_an_ask(monkeypatch):
    for status, want in (
            (None, None),                                       # a brain that cannot say
            ({"active": False}, None),                          # one that predates it
            ({"wanted": None}, None),
            ({"wanted": "first-boot"}, None),                   # not an ask
            ({"wanted": {"why": "first-boot"}}, None),          # no id: not dialled
            ({"wanted": {"why": "first-boot", "id": ""}}, None),
            ({"wanted": {"why": "first-boot", "id": "a1"}}, {"why": "first-boot", "id": "a1"}),
            # someone has the box: an older brain may still show its ask
            ({"active": True, "wanted": {"why": "first-boot", "id": "a1"}}, None),
            ({"call": True, "wanted": {"why": "first-boot", "id": "a1"}}, None)):
        monkeypatch.setattr(la, "_talk_status_sync", lambda status=status: status)
        assert la._wanted_sync() == want, status


def test_each_ask_is_taken_once(monkeypatch):
    seq = iter([None, {"why": "first-boot", "id": "a"}, {"why": "first-boot", "id": "a"},
                {"why": "first-boot", "id": "a"}, {"id": "b"}])
    monkeypatch.setattr(la, "_wanted_sync", lambda: next(seq))

    async def run():
        asks = la.Asks(poll=0)
        return [await asks.next(), await asks.next()]

    # "a" once, though it stayed set; then the new ask, whatever it is for
    assert asyncio.run(run()) == [{"why": "first-boot", "id": "a"}, {"why": "the brain", "id": "b"}]


def test_an_ask_whose_dial_never_reached_the_brain_is_given_back(monkeypatch):
    monkeypatch.setattr(la, "_wanted_sync", lambda: {"why": "first-boot", "id": "a"})

    async def run():
        asks = la.Asks(poll=0)
        ask = await asks.next()
        asks.release(ask)
        return await asyncio.wait_for(asks.next(), 1)

    assert asyncio.run(run())["id"] == "a"


class _OneAsk:
    """Asks that hands out one ask at its first step (no await), and records what is
    given back."""
    def __init__(self):
        self.released = []

    async def next(self):
        return {"why": "first-boot", "id": "a"}

    def release(self, ask):
        self.released.append(ask["id"])


def test_a_voice_with_an_ask_is_voiced_and_still_names_the_ask(monkeypatch):
    # a voice and an ask on the same tick: the dial is pre-rolled, and the ask it spends
    # is still named, so a dial that fails can give it back
    monkeypatch.setattr(la, "DEVICE", "fake")

    async def run():
        card = la.Card(la.FaceTap(os.path.join(tempdir(), "face.sock")))
        card.voice.set()                 # someone is speaking as the wait begins
        card.voice.clear = lambda: None  # (the wait clears it first: keep it set)
        return await card.wait_for_voice_or_ask(_OneAsk())

    assert asyncio.run(run()) == (True, {"why": "first-boot", "id": "a"})


def test_a_card_that_fails_gives_its_ask_back(monkeypatch):
    monkeypatch.setattr(la, "DEVICE", "fake")

    async def run():
        card = la.Card(la.FaceTap(os.path.join(tempdir(), "face.sock")))
        asks = _OneAsk()
        card.failed.set_exception(la.CardError("unplugged"))
        with pytest.raises(la.CardError):
            await card.wait_for_voice_or_ask(asks)
        return asks.released

    assert asyncio.run(run()) == ["a"]      # nothing was dialled for it: the ask stands


def test_bridge_dials_an_ask_again_after_a_dial_error(monkeypatch):
    _fake_card(monkeypatch, ARECORD)
    monkeypatch.setattr(la, "WANTED_POLL_SECS", 0.05)
    monkeypatch.setattr(la, "_wanted_sync", lambda: {"why": "first-boot", "id": "a"})
    dials = []

    async def run_session(card, preroll, wake=False, awake=False):
        dials.append(preroll)
        if len(dials) == 2:
            raise la.DialError("refused")        # the brain restarting, say
        return None

    monkeypatch.setattr(la, "run_session", run_session)

    async def run():
        bridge = asyncio.create_task(la.run_bridge())
        await asyncio.sleep(2.0)
        bridge.cancel()
        await asyncio.gather(bridge, return_exceptions=True)

    asyncio.run(run())
    # the start dial; the ask's, which failed; the ask's again; then nothing more
    assert dials == [False, False, False], dials


def test_bridge_dials_when_the_brain_asks_for_the_room(monkeypatch):
    # #457: nobody speaks to a box fresh out of its packaging. A first session that ended
    # (the engine still loading) used to leave the bridge waiting for a voice for good.
    _fake_card(monkeypatch, ARECORD)
    monkeypatch.setattr(la, "WANTED_POLL_SECS", 0.05)
    wanted = {"v": None}
    monkeypatch.setattr(la, "_wanted_sync", lambda: wanted["v"])
    got = {}

    async def run():
        async def on_connect(ws, n):
            if n == 2:   # an asked dial carries no pre-roll: nothing woke it
                total = len(await asyncio.wait_for(ws.recv(), 2))
                t0 = asyncio.get_running_loop().time()
                while asyncio.get_running_loop().time() - t0 < 0.05:
                    total += len(await asyncio.wait_for(ws.recv(), 1))
                got["burst"] = total
            await ws.close()

        server, url, count = await _talk(on_connect)
        monkeypatch.setattr(la, "URL", url)
        bridge = asyncio.create_task(la.run_bridge())

        async def until(n):
            for _ in range(100):
                await asyncio.sleep(0.05)
                if count[0] >= n:
                    return

        await until(1)
        assert count[0] == 1                     # dialled at start; the brain hung up
        await asyncio.sleep(0.5)
        assert count[0] == 1                     # silence: no redial
        wanted["v"] = {"why": "first-boot", "id": "ask-1"}
        await until(2)
        assert count[0] == 2                     # the brain asked: dialled, no voice
        await asyncio.sleep(1.0)
        assert count[0] == 2                     # the same ask, still set: not again
        wanted["v"] = {"why": "first-boot", "id": "ask-2"}
        await until(3)
        bridge.cancel()
        await asyncio.gather(bridge, return_exceptions=True)
        server.close()
        return count[0]

    assert asyncio.run(run()) == 3               # a new ask is dialled again
    # live audio from the dial on, not a second of it from before (24 kHz mono = 48 B/ms)
    assert got["burst"] < 48 * 1000 * la.PREROLL_SECS * 0.25, got


# ------------------------------------- back-off when another Talk client takes the box

def test_backoff_holds_while_a_session_is_live_and_for_the_grace_after():
    clock = _Clock()
    b = la.Backoff(60, clock=clock)
    assert not b.over(True)
    clock.t += 59
    assert not b.over(False)                    # none live, but the taker was live 59 s ago
    clock.t += 30
    assert not b.over(True)                     # live again: the grace starts over
    clock.t += 59
    assert not b.over(None)
    clock.t += 1
    assert b.over(None)                         # a brain that cannot say counts as none


def test_backoff_counts_from_the_eviction_itself():
    clock = _Clock()
    b = la.Backoff(60, clock=clock)
    clock.t += 10
    assert not b.over(False)                    # gone 10 s after it took the box: still theirs
    clock.t += 50
    assert b.over(False)


def test_only_the_taken_close_code_is_taken():
    from websockets.exceptions import ConnectionClosedError, ConnectionClosedOK
    from websockets.frames import Close

    def closed(code, cls=ConnectionClosedError):
        return cls(Close(code, ""), Close(code, ""), True)
    assert la.taken(closed(la.TAKEN_CLOSE_CODE))
    assert not la.taken(closed(1000, ConnectionClosedOK))   # ended: idle timeout, STT busy
    assert not la.taken(closed(1012))                       # brain restarting
    assert not la.taken(ConnectionClosedError(None, None))  # dropped (network, crash)
    assert not la.taken(OSError("boom"))
    assert not la.taken(None)


def test_status_is_asked_next_to_talk_with_the_token_in_a_header(monkeypatch):
    """Never ?token=: uvicorn's access log would record it on every poll."""
    import io
    import urllib.request
    sent = []

    def urlopen(req, timeout):
        sent.append(req)
        return io.BytesIO(b'{"active": true}')
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(la, "URL", "ws://127.0.0.1:7861/talk")
    monkeypatch.setattr(la, "GATEWAY_TOKEN", "")
    assert la._talk_active_sync() is True
    assert sent[-1].full_url == "http://127.0.0.1:7861/talk/status"
    assert not sent[-1].has_header("Authorization")
    monkeypatch.setattr(la, "URL", "wss://box:443/talk/?x=1")
    monkeypatch.setattr(la, "GATEWAY_TOKEN", "a+b")
    assert la._talk_active_sync() is True
    assert sent[-1].full_url == "https://box:443/talk/status"
    assert sent[-1].get_header("Authorization") == "Bearer a+b"

    def refused(req, timeout):
        raise OSError("connection refused")
    monkeypatch.setattr(urllib.request, "urlopen", refused)
    assert la._talk_active_sync() is None


def _redials(monkeypatch, close_code, active):
    """A first session the brain closes with `close_code`, then someone talking near the
    box (the flag) while the brain reports `active()` for /talk/status. Returns the
    connection count after 1 s of voice."""
    flag = _fake_card(monkeypatch, ARECORD)
    monkeypatch.setattr(la, "BACKOFF_POLL_SECS", 0.05)
    polls, conns = [0], [0]

    async def talk_active():
        if not conns[0]:
            return None                          # the start-up check: no session yet
        polls[0] += 1
        return active()
    monkeypatch.setattr(la, "talk_active", talk_active)

    async def run():
        async def on_connect(ws, n):
            conns[0] = n
            if n == 1:
                await ws.close(code=close_code)
                return
            await ws.close()

        server, url, count = await _talk(on_connect)
        monkeypatch.setattr(la, "URL", url)
        bridge = asyncio.create_task(la.run_bridge())
        for _ in range(100):
            await asyncio.sleep(0.05)
            if count[0]:
                break
        await asyncio.sleep(0.3)
        open(flag, "w").close()                  # someone speaks, and keeps speaking
        await asyncio.sleep(1.0)
        os.unlink(flag)
        bridge.cancel()
        await asyncio.gather(bridge, return_exceptions=True)
        server.close()
        return count[0]

    return asyncio.run(run()), polls[0]


def test_taken_by_another_client_no_voice_redial_while_it_is_live(monkeypatch):
    """The dashboard took the box and is in use: a voice in the room (its own user,
    say) must not take it back, and the bridge only polls the brain meanwhile."""
    monkeypatch.setattr(la, "BACKOFF_SECS", 0.2)
    count, polls = _redials(monkeypatch, la.TAKEN_CLOSE_CODE, lambda: True)
    assert count == 1 and polls >= 5


def test_taken_then_the_other_session_ends_voice_redials_after_the_grace(monkeypatch):
    monkeypatch.setattr(la, "BACKOFF_SECS", 0.2)
    count, _ = _redials(monkeypatch, la.TAKEN_CLOSE_CODE, lambda: False)
    assert count >= 2


def test_a_brain_restart_or_a_plain_end_redials_on_voice_as_before(monkeypatch):
    """Not taken: no back-off, the brain is not even asked."""
    monkeypatch.setattr(la, "BACKOFF_SECS", 3600)
    for code in (1000, 1012):
        count, polls = _redials(monkeypatch, code, lambda: True)
        assert count >= 2 and polls == 0, code


def test_backoff_zero_treats_taken_as_any_end(monkeypatch):
    """LOCAL_AUDIO_BACKOFF_SECS=0: no back-off at all, not one of 0 s — no poll, no lines."""
    monkeypatch.setattr(la, "BACKOFF_SECS", 0)
    count, polls = _redials(monkeypatch, la.TAKEN_CLOSE_CODE, lambda: True)
    assert count >= 2 and polls == 0


def test_refused_busy_backs_off_like_taken(monkeypatch):
    """The brain's arbiter refused the dial (4004: another conversation is live): the
    voice that dialled does not redial while that conversation lasts."""
    monkeypatch.setattr(la, "BACKOFF_SECS", 0.2)
    count, polls = _redials(monkeypatch, la.BUSY_CLOSE_CODE, lambda: True)
    assert count == 1 and polls >= 5
    count, _ = _redials(monkeypatch, la.BUSY_CLOSE_CODE, lambda: False)
    assert count >= 2                            # it ended: back to listening for a voice


def test_without_wake_words_a_phone_call_holds_the_mic_off_until_it_ends(monkeypatch):
    """4002 (refused for a call) or 4005 (a call ended the conversation): no voice redial
    until the brain reports the call over."""
    monkeypatch.setattr(la, "BACKOFF_SECS", 3600)
    for code in (la.YIELD_CLOSE_CODE, la.CALL_CLOSE_CODE):
        calls = []

        async def call_live():
            calls.append(1)
            return len(calls) < 1000             # the call outlasts the test
        monkeypatch.setattr(la, "call_live", call_live)
        count, polls = _redials(monkeypatch, code, lambda: False)
        assert count == 1 and calls and polls == 0, code


def _first_dials(monkeypatch, active, secs=1.5):
    """A bridge process starting while the brain reports active() (called per poll).
    Returns (connections, voice-free) after `secs`, nobody speaking."""
    _fake_card(monkeypatch, ARECORD)  # the flag is never created: nobody speaks
    monkeypatch.setattr(la, "START_SETTLE_SECS", 0.5)
    monkeypatch.setattr(la, "START_POLL_SECS", 0.05)
    monkeypatch.setattr(la, "BACKOFF_POLL_SECS", 0.05)
    monkeypatch.setattr(la, "BACKOFF_SECS", 60)
    t0 = []

    async def talk_active():
        t0 or t0.append(asyncio.get_running_loop().time())
        return active(asyncio.get_running_loop().time() - t0[0])
    monkeypatch.setattr(la, "talk_active", talk_active)

    async def run():
        async def on_connect(ws, n):
            try:
                await ws.wait_closed()
            except Exception:  # noqa: BLE001
                pass
        server, url, count = await _talk(on_connect)
        monkeypatch.setattr(la, "URL", url)
        bridge = asyncio.create_task(la.run_bridge())
        await asyncio.sleep(secs)
        bridge.cancel()
        await asyncio.gather(bridge, return_exceptions=True)
        server.close()
        return count[0]

    return asyncio.run(run())


def test_a_bridge_restart_does_not_evict_a_session_in_use(monkeypatch):
    """Started (a crash, a unit restart) while another client's session is live: no
    first dial — it backs off like an evicted bridge."""
    assert _first_dials(monkeypatch, lambda t: True) == 0


def test_our_own_dying_session_does_not_hold_a_restart_off(monkeypatch):
    """The previous process's session, still live for a moment after it died, is
    waited out (START_SETTLE_SECS): the new process dials at once, as at any start."""
    assert _first_dials(monkeypatch, lambda t: t < 0.2) == 1


def test_a_start_with_no_brain_dials_at_once(monkeypatch):
    assert _first_dials(monkeypatch, lambda t: None) == 1


# ------------------------------------------------------ the brain's half of it

def _gateway():
    for k, v in (("TEAPORT_URL", "ws://127.0.0.1:9/v1/realtime"),
                 ("LLM_BASE_URL", "http://127.0.0.1:9/v1"), ("LLM_API_KEY", "not-a-real-key")):
        os.environ.setdefault(k, v)
    from teaport_brain import gateway_server
    return gateway_server


def test_the_bridge_and_the_brain_agree_on_the_close_codes():
    """The bridge keeps its own copies (importing gateway_server pulls Pipecat in)."""
    gs = _gateway()
    assert (la.TAKEN_CLOSE_CODE, la.YIELD_CLOSE_CODE, la.STT_CLOSE_CODE, la.BUSY_CLOSE_CODE,
            la.CALL_CLOSE_CODE) == (gs.TAKEN_CLOSE_CODE, gs.YIELD_CLOSE_CODE, gs.STT_CLOSE_CODE,
                                    gs.BUSY_CLOSE_CODE, gs.CALL_CLOSE_CODE)
    assert "client=local-audio" in la._url()             # the arbiter's same-client id


def test_an_asleep_room_session_a_talk_session_takes_is_closed_with_the_taken_code():
    """The arbiter ends the sleeping mic through its front-end, which turns the
    transport's own close of that socket into the taken code."""
    gs = _gateway()
    from teaport_brain import session_arbiter as arb
    closes, order = [], []

    class _Socket:
        async def close(self, code=1000, reason=None):
            closes.append((code, reason))

    sock = _Socket()

    class _Task:
        async def cancel(self):
            order.append("cancel")
            await sock.close()                   # what pipecat does as the pipeline goes

    session = type("S", (), {"task": _Task()})()

    async def run():
        a = arb.SessionArbiter()
        room = arb.Claim(arb.ROOM, client="local-audio", asleep=lambda: True,
                         end=lambda why: gs._end_for(sock, session, why, room=True, asleep=True))
        assert await a.acquire(room) is None
        room.released.set()                      # its teardown finishes at once
        talk = arb.Claim(arb.TALK, client="openclaw:x")
        assert await a.acquire(talk) is None
        a.release(room)                          # a late release leaves the Talk slot alone
        assert a.holder is talk
        a.release(talk)
        assert not a.held()

    asyncio.run(run())
    assert order == ["cancel"]
    assert closes == [(gs.TAKEN_CLOSE_CODE, gs.TAKEN_CLOSE_REASON)]


def test_talk_status_says_who_holds_the_engine(monkeypatch):
    from types import SimpleNamespace
    from fastapi import HTTPException
    gs = _gateway()
    from teaport_brain import session_arbiter as arb

    def req(token=None, bearer=None):
        return SimpleNamespace(query_params={"token": token} if token else {},
                               headers={"authorization": f"Bearer {bearer}"} if bearer else {})
    monkeypatch.delenv("GATEWAY_TOKEN", raising=False)
    monkeypatch.delenv("TEAPORT_ALLOW_NO_AUTH", raising=False)
    a = arb.SessionArbiter()
    monkeypatch.setattr(arb, "ARBITER", a)
    # no token set: closed to everyone (#477), unless the brain runs open on purpose
    with pytest.raises(HTTPException) as e:
        asyncio.run(gs.talk_status(req()))
    assert e.value.status_code == 401
    monkeypatch.setenv("TEAPORT_ALLOW_NO_AUTH", "1")
    assert asyncio.run(gs.talk_status(req())) == {"active": False, "call": False, "live": False,
                                                  "holder": None, "asleep": False, "held": None,
                                                  "wanted": None}
    a._holder = arb.Claim(arb.TALK)
    live = {"active": True, "call": False, "live": True, "holder": "talk", "asleep": False,
            "held": None, "wanted": None}
    assert asyncio.run(gs.talk_status(req())) == live
    monkeypatch.delenv("TEAPORT_ALLOW_NO_AUTH")
    monkeypatch.setenv("GATEWAY_TOKEN", "secret")
    for bad in (req(), req(token="nope"), req(bearer="nope")):
        with pytest.raises(HTTPException) as e:
            asyncio.run(gs.talk_status(bad))
        assert e.value.status_code == 401
    assert asyncio.run(gs.talk_status(req(bearer="secret"))) == live
    assert asyncio.run(gs.talk_status(req(token="secret"))) == live
    a._holder = arb.Claim(arb.CALL)
    assert asyncio.run(gs.talk_status(req(token="secret")))["call"] is True


def test_uvicorn_request_lines_never_carry_the_token():
    """The access line of a ?token= request, the WebSocket [accepted] line of every
    Talk connect and the access line of a pairing code's /p/<code>, formatted the way
    uvicorn formats them."""
    import logging
    from uvicorn.logging import AccessFormatter, DefaultFormatter
    gs = _gateway()
    gs.redact_tokens_in_uvicorn_logs()
    gs.redact_tokens_in_uvicorn_logs()           # idempotent
    lines = []

    class _Keep(logging.Handler):
        def __init__(self, fmt):
            super().__init__()
            self.setFormatter(fmt)

        def emit(self, record):
            lines.append(self.format(record))
    access, error = logging.getLogger("uvicorn.access"), logging.getLogger("uvicorn.error")
    assert sum(type(f).__name__ == "_RedactTokens" for f in access.filters) == 1
    handlers = {access: _Keep(AccessFormatter('%(client_addr)s - "%(request_line)s" %(status_code)s',
                                              use_colors=False)),
                error: _Keep(DefaultFormatter("%(message)s", use_colors=False))}
    saved = {log: (log.level, log.propagate) for log in handlers}
    try:
        for log, h in handlers.items():
            log.addHandler(h)
            log.setLevel(logging.INFO)
            log.propagate = False
        # A refused one: a /talk/status answered 200 is not logged at all (_QuietStatusPolls).
        access.info('%s - "%s %s HTTP/%s" %d', "127.0.0.1:5", "GET",
                    "/talk/status?token=s3cr%2Bet&x=1", "1.1", 401)
        error.info('%s - "WebSocket %s" [accepted]', "127.0.0.1:6",
                   "/talk?features=volume,restart,local&token=s3cr%2Bet")
        # A pairing code is the path itself (pairing.py, /p/<code>).
        access.info('%s - "%s %s HTTP/%s" %d', "127.0.0.1:7", "GET", "/p/K7QW2M", "1.1", 302)
    finally:
        for log, h in handlers.items():
            log.removeHandler(h)
            log.setLevel(saved[log][0])
            log.propagate = saved[log][1]
    assert lines == ['127.0.0.1:5 - "GET /talk/status?token=<redacted>&x=1 HTTP/1.1" 401 Unauthorized',
                     '127.0.0.1:6 - "WebSocket /talk?features=volume,restart,local&token=<redacted>" [accepted]',
                     '127.0.0.1:7 - "GET /p/<redacted> HTTP/1.1" 302 Found'], lines


def test_face_reply_tail_audio_is_not_the_thinking_sound():
    """The final caption lands at the last word; that word's audio follows it. Those
    trailing frames must not read as the thinking sound (the face then sat in
    "thinking" for FACE_STALE_SECS after every reply)."""
    clock = _Clock()
    face, sent = _face(clock)
    face.assistant("Hey there, welcome back", False)
    face.assistant("Hey there, welcome back!", True)
    for _ in range(10):                      # 0.3 s of tail audio after the final
        face.audio()
        clock.t += 0.03
    clock.t += 0.1
    face.quiet()                             # heard out with audio only 0.1 s ago
    assert sent[-1] == {"state": "idle"}


def test_face_thinking_sound_after_a_reply_still_shows_thinking():
    clock = _Clock()
    face, sent = _face(clock)
    face.assistant("Let me check", False)
    face.assistant("Let me check.", True)
    clock.t += 1.0                           # past the tail grace: the bed starts
    for _ in range(50):                      # 1.5 s of typing
        face.audio()
        clock.t += 0.03
    face.quiet()
    assert sent[-1] == {"state": "thinking"}


# ------------------------------------------------- client tools (tools.py's contract)

def test_volume_steps_levels_and_persists(tmp_path):
    path = str(tmp_path / "state" / "volume.json")
    v = la.Volume(path)
    assert v.percent == 100 and v.gain == 1.0                    # first run: full volume
    assert v.apply({"direction": "louder"}) == {"ok": True, "volume": 100,
                                                 "note": "already at the top"}
    assert v.apply({"direction": "quieter"})["volume"] == 90
    assert v.apply({"level": 35})["volume"] == 35
    assert v.apply({"level": 250})["volume"] == 100              # clamped
    assert v.apply({"level": 0})["volume"] == 0 and v.gain == 0.0
    assert v.apply({"level": "loud"})["ok"] is False
    assert v.apply({})["ok"] is False
    v.apply({"level": 50})
    again = la.Volume(path)                                      # a new session / reboot
    assert again.percent == 50
    assert abs(20 * np.log10(again.gain) + la.VOLUME_RANGE_DB / 2) < 1e-6


def test_volume_scales_the_card_not_the_mouth():
    clock, sunk = _Clock(), []
    play = la.Playback(sunk.append, clock, gain=lambda: 0.1)
    play.push(_tone(24000, 0.2).tobytes(), voiced=True)
    play.pump()
    out = np.frombuffer(b"".join(sunk), dtype="<i2")
    assert 0 < np.abs(out).max() <= 0.1 * 8000 * 1.05           # 20 dB down at the card
    assert play.mouth_due(clock.t) > 0.5                         # the mouth still opens fully


def test_volume_survives_bad_values(tmp_path):
    """A hand-edited state file or an odd tool argument is never an exception (one in
    Volume() would crash-loop the unit; one in apply would end the session)."""
    path = str(tmp_path / "volume.json")
    for saved, percent in (('{"volume": Infinity}', 100), ('{"volume": NaN}', 100),
                           ('[1]', 100), ('"x"', 100), ('{"volume": true}', 100),
                           ('{"volume": 1e3}', 100), ('{"volume": "40"}', 40), ('', 100)):
        with open(path, "w") as f:
            f.write(saved)
        assert la.Volume(path).percent == percent, saved
    v = la.Volume(str(tmp_path / "fresh.json"))
    for bad in ({"level": float("inf")}, {"level": float("nan")}, {"level": True},
                {"level": [50]}, {"level": "50%"}, {"direction": "up"}, ["louder"], "louder"):
        assert v.apply(bad)["ok"] is False, bad
    assert v.percent == 100                                      # none of them changed it
    assert v.apply({"level": 55.6})["volume"] == 56              # rounded, not truncated


def test_volume_level_wins_over_direction_and_the_note_says_so(tmp_path):
    v = la.Volume(str(tmp_path / "v.json"))
    v.apply({"level": 50})
    r = v.apply({"level": 50, "direction": "louder"})
    assert r["volume"] == 50 and "direction (louder) was ignored" in r["note"]
    assert "note" not in v.apply({"level": 50})                  # nothing to say
    assert v.apply({"direction": "quieter"}) == {"ok": True, "volume": 40}
    v.apply({"level": 0})
    assert v.apply({"direction": "quieter"})["note"] == "already at the bottom"


def test_volume_is_saved_by_rename(tmp_path, monkeypatch):
    """A failed save leaves the old level on disk (and no temp file), never a truncated
    file that would read back as full volume."""
    path = str(tmp_path / "v.json")
    v = la.Volume(path)
    v.apply({"level": 30})
    assert la.Volume(path).percent == 30 and os.listdir(tmp_path) == ["v.json"]

    def broken(*a, **kw):
        raise OSError("disk full")
    monkeypatch.setattr(la.os, "replace", broken)
    assert v.apply({"level": 70}) == {"ok": True, "volume": 70}  # applied, not saved
    assert la.Volume(path).percent == 30 and os.listdir(tmp_path) == ["v.json"]


def test_client_tools_dispatch():
    class Card:
        volume = la.Volume(os.path.join(tempdir(), "v.json"))
    quiet = _Quiet()
    restart = la.Restart(quiet, quiet)
    r = la.client_tool(Card, {"name": "set_volume", "args": {"level": 40}}, restart)
    assert r == {"ok": True, "volume": 40} and not restart.armed.is_set()
    r = la.client_tool(Card, {"name": "restart_session", "args": {}}, restart)
    assert r["ok"] and restart.armed.is_set() and "goodbye" in r["note"]
    r = la.client_tool(Card, {"name": "unlock_door"}, restart)
    assert r == {"ok": False, "error": "this device cannot do unlock_door"}


def test_a_bad_client_tool_request_is_an_error_result_never_an_exception():
    class Card:
        class volume:
            @staticmethod
            def apply(args):
                raise RuntimeError("boom")
    quiet = _Quiet()
    restart = la.Restart(quiet, quiet)
    for m in ({"name": "set_volume", "args": "louder"}, {"name": "set_volume", "args": [1]},
              {"name": "set_volume", "args": {"level": 10}}, {"name": None}):
        assert la.client_tool(Card, m, restart)["ok"] is False, m
    assert not restart.armed.is_set()


class _Quiet:
    """Stands in for both the Playback and the FaceTap a Restart watches."""
    speaking = voiced = False
    sounding = False                                             # audio queued or echoing

    def echo_free(self, now):
        return not self.sounding


def _restart_fired(restart, steps):
    """Run restart.wait() against `steps`: (seconds to wait, action) pairs, then report
    after which step (by index) the wait returned, or None."""
    async def run():
        waiter = asyncio.create_task(restart.wait())
        for i, (secs, action) in enumerate(steps):
            action()
            await asyncio.sleep(secs)
            if waiter.done():
                return i
        waiter.cancel()
        return None
    return asyncio.run(run())


def test_restart_waits_for_the_goodbye_not_a_line_spoken_before_the_call(monkeypatch):
    """The model said a line, then called restart_session; its goodbye (the reply to the
    tool result) comes after a gap. Ending in that gap would cut the goodbye off."""
    monkeypatch.setattr(la, "RESTART_POLL_SECS", 0.01)
    play = _Quiet()
    restart = la.Restart(play, play)
    restart.caption("u1")                                        # the line before the call

    def line_playing():
        play.speaking = play.sounding = True
        restart.arm()                                            # the tool runs meanwhile

    def line_done():
        play.speaking = play.sounding = False                    # the gap

    def goodbye():
        restart.caption("u2")
        play.speaking = play.sounding = True

    def goodbye_done():
        play.speaking = play.sounding = False

    fired = _restart_fired(restart, [(0.1, line_playing), (0.3, line_done),
                                     (0.1, goodbye), (0.1, goodbye_done)])
    assert fired == 3, f"restart fired after step {fired}, not after the goodbye"


def test_restart_waits_out_a_barge_in_pause_in_the_goodbye(monkeypatch):
    """#255: the user talks over the goodbye; the brain pauses it (the speaker goes
    quiet, {"type": "pause", "on": true}) and goes on when they stop. The quiet of the
    pause is not the goodbye's end."""
    monkeypatch.setattr(la, "RESTART_POLL_SECS", 0.01)
    play, pause = _Quiet(), la.Pause()
    restart = la.Restart(play, play, pause=pause)

    def goodbye():
        restart.arm()
        restart.caption("u2")
        play.speaking = play.sounding = True

    def paused():
        pause.set(True)
        play.speaking = play.sounding = False                    # the speaker is quiet

    def goes_on():
        pause.set(False)
        play.speaking = play.sounding = True

    def goodbye_done():
        play.speaking = play.sounding = False

    fired = _restart_fired(restart, [(0.1, goodbye), (0.3, paused), (0.1, goes_on),
                                     (0.1, goodbye_done)])
    assert fired == 3, f"restart fired after step {fired}, not after the goodbye"


def test_a_pause_the_brain_never_ends_is_believed_only_so_long():
    clock = _Clock()
    pause = la.Pause(clock)
    pause.set(True)
    assert pause.on
    clock.t += la.PAUSE_TRUST_SECS - 0.1
    assert pause.on
    clock.t += 0.2
    assert not pause.on, "a lost 'off' must not hold the restart or the idle timer for good"
    pause.set(True)
    pause.set(False)
    assert not pause.on


def test_restart_without_a_goodbye_waits_then_goes(monkeypatch):
    monkeypatch.setattr(la, "RESTART_POLL_SECS", 0.01)
    monkeypatch.setattr(la, "RESTART_SPEECH_WAIT_SECS", 0.3)
    play = _Quiet()
    restart = la.Restart(play, play)
    fired = _restart_fired(restart, [(0.1, restart.arm), (0.1, lambda: None),
                                     (0.3, lambda: None)])
    assert fired == 2                                            # after the wait, not before


def test_a_goodbye_already_said_sleeps_once_the_speaker_is_quiet(monkeypatch):
    """The brain's own end_conversation ("said": #221): the model's goodbye has played,
    and none is to come. The session ends once the speaker is quiet -- not after
    RESTART_SPEECH_WAIT_SECS of listening, nor after the next reply."""
    monkeypatch.setattr(la, "RESTART_POLL_SECS", 0.01)
    monkeypatch.setattr(la, "RESTART_SPEECH_WAIT_SECS", 30.0)
    play = _Quiet()
    restart = la.Restart(play, play)
    restart.caption("u1")                                        # the goodbye, captioned

    def tail_playing():
        play.sounding = True                                     # its last word's echo
        restart.arm("sleep", said=True)

    def quiet():
        play.sounding = False

    fired = _restart_fired(restart, [(0.1, tail_playing), (0.1, quiet), (0.1, lambda: None)])
    assert fired == 1, f"fired after step {fired}, not once the speaker was quiet"
    assert restart.kind == "sleep"


def test_a_goodbye_already_said_still_waits_out_a_barge_in_pause(monkeypatch):
    """#221 with #255: the brain's own end_conversation ("said") while the brain has the
    reply paused for the user. The pause's quiet is not the goodbye's end: the session
    ends only once the pause is over and the speaker is quiet."""
    monkeypatch.setattr(la, "RESTART_POLL_SECS", 0.01)
    monkeypatch.setattr(la, "RESTART_SPEECH_WAIT_SECS", 30.0)
    play, pause = _Quiet(), la.Pause()
    restart = la.Restart(play, play, pause=pause)

    def armed_while_paused():
        pause.set(True)
        restart.arm("sleep", said=True)

    def goes_on():
        pause.set(False)
        play.speaking = play.sounding = True

    def done():
        play.speaking = play.sounding = False

    fired = _restart_fired(restart, [(0.2, armed_while_paused), (0.1, goes_on),
                                     (0.1, done), (0.1, lambda: None)])
    assert fired == 2, f"fired after step {fired}, not once the paused goodbye played out"


def test_restart_session_redials_at_once_without_a_voice(monkeypatch):
    """restart_session: the bridge answers the tool, lets the goodbye play (none here,
    so it waits RESTART_SPEECH_WAIT_SECS), ends the session and dials a fresh one
    straight away — no voice needed, unlike a session the brain ended."""
    _fake_card(monkeypatch, ARECORD)  # the flag is never created: nobody speaks
    monkeypatch.setattr(la, "RESTART_SPEECH_WAIT_SECS", 0.3)
    got = {}

    async def run():
        async def on_connect(ws, n):
            got.setdefault("paths", []).append(ws.request.path)
            if n == 1:
                await ws.send(json.dumps({"type": "client_tool", "call_id": "teaport-client-x",
                                          "name": "restart_session", "args": {}}))
                while True:                        # skip mic audio to the tool_result
                    msg = await asyncio.wait_for(ws.recv(), 2)
                    if isinstance(msg, str):
                        got["result"] = json.loads(msg)
                        break
            try:
                await ws.wait_closed()             # the bridge hangs up, not us
            except Exception:  # noqa: BLE001
                pass

        server, url, count = await _talk(on_connect)
        monkeypatch.setattr(la, "URL", url)
        bridge = asyncio.create_task(la.run_bridge())
        for _ in range(80):
            await asyncio.sleep(0.05)
            if count[0] == 2:
                break
        bridge.cancel()
        await asyncio.gather(bridge, return_exceptions=True)
        server.close()
        return count[0]

    assert asyncio.run(run()) == 2
    assert got["result"]["type"] == "tool_result" and got["result"]["call_id"] == "teaport-client-x"
    assert got["result"]["result"]["ok"] is True
    assert all("features=volume,restart,local" in p for p in got["paths"]), got["paths"]


def test_card_present_follows_the_proc_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(la, "pcm_status_dir", lambda dev: str(tmp_path / "Array" / "pcm0p")
                        if dev.startswith("hw:") else None)
    assert la.card_present("hw:CARD=Array,DEV=0") is False
    (tmp_path / "Array").mkdir()
    assert la.card_present("hw:CARD=Array,DEV=0") is True
    assert la.card_present("plughw:Array") is None


def test_a_replugged_card_ends_the_backoff_early(monkeypatch, tmp_path):
    card_dir = tmp_path / "Array"
    monkeypatch.setattr(la, "pcm_status_dir", lambda dev: str(card_dir / "pcm0p"))
    monkeypatch.setattr(la, "CARD_POLL_SECS", 0.05)
    monkeypatch.setattr(la, "CARD_ABSENT_MIN_SECS", 0.1)

    async def run():
        async def plug_in_later():
            await asyncio.sleep(0.2)
            card_dir.mkdir()
        asyncio.get_running_loop().create_task(plug_in_later())
        t0 = asyncio.get_running_loop().time()
        early, _ = await la.wait_for_card("hw:CARD=Array,DEV=0", 30, time.monotonic())
        return early, asyncio.get_running_loop().time() - t0

    early, took = asyncio.run(run())
    assert early and took < 1.0                  # not the 30 s backoff

    async def present_but_failing():
        t0 = asyncio.get_running_loop().time()
        early, _ = await la.wait_for_card("hw:CARD=Array,DEV=0", 0.3,   # card_dir exists now
                                           time.monotonic(), gone=False)
        return early, asyncio.get_running_loop().time() - t0

    early, took = asyncio.run(present_but_failing())
    assert not early and took >= 0.29            # a card that is there waits it out


def test_a_flapping_card_keeps_its_backoff(monkeypatch, tmp_path):
    """A card that drops off and comes straight back (brownout, bad cable) is not a
    replug: it waits out the backoff, which keeps growing, instead of being retried --
    and the brain redialled between failures -- every few seconds."""
    card_dir = tmp_path / "Array"
    monkeypatch.setattr(la, "pcm_status_dir", lambda dev: str(card_dir / "pcm0p"))
    monkeypatch.setattr(la, "CARD_POLL_SECS", 0.02)
    monkeypatch.setattr(la, "CARD_ABSENT_MIN_SECS", 0.3)

    async def run():
        async def blink():
            await asyncio.sleep(0.05)
            card_dir.mkdir()                     # back after 0.05 s: a flap
        asyncio.get_running_loop().create_task(blink())
        t0 = asyncio.get_running_loop().time()
        early, _ = await la.wait_for_card("hw:CARD=Array,DEV=0", 0.6, time.monotonic())
        return early, asyncio.get_running_loop().time() - t0

    early, took = asyncio.run(run())
    assert not early and took >= 0.59


def test_a_card_missing_since_boot_is_taken_the_moment_it_is_plugged_in(monkeypatch, tmp_path):
    """#563: a card absent through earlier waits (never seen this run, or seen long
    ago) that appears early in a wait is a replug, not a flap: the absence is measured
    from when it was last seen, not from this wait's start."""
    card_dir = tmp_path / "Array"
    monkeypatch.setattr(la, "pcm_status_dir", lambda dev: str(card_dir / "pcm0p"))
    monkeypatch.setattr(la, "CARD_POLL_SECS", 0.02)
    monkeypatch.setattr(la, "CARD_ABSENT_MIN_SECS", 0.3)

    async def run(seen_at, gone=None):
        async def plug_in_soon():
            await asyncio.sleep(0.05)            # well inside CARD_ABSENT_MIN_SECS
            card_dir.mkdir()
        asyncio.get_running_loop().create_task(plug_in_soon())
        t0 = asyncio.get_running_loop().time()
        early, seen = await la.wait_for_card("hw:CARD=Array,DEV=0", 30, seen_at, gone)
        return early, seen, asyncio.get_running_loop().time() - t0

    # an earlier wait, card absent throughout: it carries "not seen" on
    early, seen = asyncio.run(la.wait_for_card("hw:CARD=Array,DEV=0", 0.05))
    assert not early and seen is None
    early, seen, took = asyncio.run(run(seen))
    assert early and took < 1.0, took            # not the 30 s backoff
    assert seen is not None
    card_dir.rmdir()
    early, _, took = asyncio.run(run(time.monotonic() - 10, True))   # seen, but long gone
    assert early and took < 1.0, took


def test_a_blink_right_after_a_session_still_keeps_its_backoff(monkeypatch, tmp_path):
    """The flap rule holds across waits too: a card seen a moment ago (it failed mid
    session), gone, and back at once waits out its backoff."""
    card_dir = tmp_path / "Array"
    monkeypatch.setattr(la, "pcm_status_dir", lambda dev: str(card_dir / "pcm0p"))
    monkeypatch.setattr(la, "CARD_POLL_SECS", 0.02)
    monkeypatch.setattr(la, "CARD_ABSENT_MIN_SECS", 0.3)

    async def run():
        async def blink():
            await asyncio.sleep(0.05)
            card_dir.mkdir()
        asyncio.get_running_loop().create_task(blink())
        t0 = asyncio.get_running_loop().time()
        early, seen = await la.wait_for_card("hw:CARD=Array,DEV=0", 0.6, time.monotonic())
        return early, seen, asyncio.get_running_loop().time() - t0

    early, seen, took = asyncio.run(run())
    assert not early and took >= 0.59 and seen is not None


class _StopBridge(Exception):
    pass


def _bridge_card_waits(monkeypatch, opens, at_wait, waits, plugged_at_start=True):
    """run_bridge over a scripted card (#563): `opens[i](plugged)` is the i-th
    Card.open (it may sleep, change plugged["now"], and raise CardError);
    `at_wait[i](plugged)` runs as the i-th backoff wait starts. The real wait_for_card
    runs; returns what each of the first `waits` waits ended with (early or not)."""
    plugged = {"now": plugged_at_start}
    ended = []
    monkeypatch.setattr(la, "card_present", lambda dev: plugged["now"])
    monkeypatch.setattr(la, "CARD_POLL_SECS", 0.02)
    monkeypatch.setattr(la, "CARD_ABSENT_MIN_SECS", 0.3)
    monkeypatch.setattr(la, "RETRY_SECS", 0.4)
    monkeypatch.setattr(la, "RETRY_MAX_SECS", 0.4)
    monkeypatch.setattr(la, "BACKOFF_SECS", 0)
    monkeypatch.setattr(la, "wake_mode", lambda: False)
    monkeypatch.setattr(la, "echo_control", lambda: None)

    async def no_pin(card):
        return None
    monkeypatch.setattr(la, "ensure_hardware_pcm_max", no_pin)

    class Face:
        def state(self, *a, **k): pass
        def ended(self): pass
    monkeypatch.setattr(la, "FaceTap", Face)
    monkeypatch.setattr(la, "Volume", type("V", (), {"percent": 50}))

    class Card:
        n = 0

        def __init__(self, face, volume=None, echo=None):
            self.device = "hw:CARD=Array,DEV=0"

        async def open(self):
            i, Card.n = Card.n, Card.n + 1
            await opens[min(i, len(opens) - 1)](plugged)

        async def close(self):
            pass
    monkeypatch.setattr(la, "Card", Card)
    real = la.wait_for_card

    async def wait(device, secs, *a, **kw):
        i = len(ended)
        if i == waits:
            raise _StopBridge
        if i < len(at_wait) and at_wait[i] is not None:
            at_wait[i](plugged)
        t0 = time.monotonic()
        got = await real(device, secs, *a, **kw)
        ended.append((got[0], time.monotonic() - t0))
        return got
    monkeypatch.setattr(la, "wait_for_card", wait)

    async def run():
        try:
            await la.run_bridge()
        except _StopBridge:
            pass
    asyncio.run(run())
    return ended


def _later(secs, fn):
    def start(plugged):
        async def go():
            await asyncio.sleep(secs)
            fn(plugged)
        asyncio.get_running_loop().create_task(go())
    return start


def _plug(plugged):
    plugged["now"] = True


def _unplug(plugged):
    plugged["now"] = False


async def _fails(plugged):
    raise la.CardError("no capture")


def test_the_bridge_takes_a_card_missing_since_boot_the_moment_it_is_plugged_in(monkeypatch):
    """#563 through run_bridge: absent from the start, through a whole wait, plugged in
    0.05 s into the next: that wait ends early."""
    ended = _bridge_card_waits(monkeypatch, [_fails], [None, _later(0.05, _plug)],
                               waits=2, plugged_at_start=False)
    assert [e for e, _ in ended] == [False, True], ended
    assert ended[1][1] < 0.3, ended


def test_the_bridge_keeps_the_backoff_of_a_failing_card_that_blinks_late_in_a_wait(monkeypatch):
    """Review of #563, 1: a card there but failing sits out its wait, blinks off at its
    very end and is back just after the next wait starts: a flap, the backoff kept --
    it was seen until the blink, not only when the wait began."""
    ended = _bridge_card_waits(monkeypatch, [_fails],
                               [_later(0.35, _unplug), _later(0.05, _plug)], waits=2)
    assert [e for e, _ in ended] == [False, False], ended
    assert ended[1][1] >= 0.39, ended


def test_the_bridge_keeps_the_backoff_of_a_card_that_blinks_while_it_opens(monkeypatch):
    """Review of #563, 2: there at the top of the loop, gone 0.05 s into a 0.4 s open
    that then fails, back 0.05 s into the wait: a flap -- it was seen until the open
    failed, not only before it began."""
    async def blinks_while_opening(plugged):
        await asyncio.sleep(0.05)
        plugged["now"] = False
        await asyncio.sleep(0.35)
        raise la.CardError("capture never started")
    ended = _bridge_card_waits(monkeypatch, [blinks_while_opening, _fails],
                               [_later(0.05, _plug)], waits=1)
    assert [e for e, _ in ended] == [False], ended
    assert ended[0][1] >= 0.39, ended


def _present_failing_wait(monkeypatch, tmp_path, gone_at, back_at, secs=0.6):
    """A card there but failing waits `secs`; it is unplugged `gone_at` s in and
    plugged back `back_at` s in. Returns (early, how long the wait took)."""
    card_dir = tmp_path / "Array"
    card_dir.mkdir()
    monkeypatch.setattr(la, "pcm_status_dir", lambda dev: str(card_dir / "pcm0p"))
    monkeypatch.setattr(la, "CARD_POLL_SECS", 0.02)
    monkeypatch.setattr(la, "CARD_ABSENT_MIN_SECS", 0.2)

    async def run():
        async def unplug_and_back():
            await asyncio.sleep(gone_at)
            card_dir.rmdir()
            await asyncio.sleep(back_at - gone_at)
            card_dir.mkdir()
        asyncio.get_running_loop().create_task(unplug_and_back())
        t0 = asyncio.get_running_loop().time()
        early, _ = await la.wait_for_card("hw:CARD=Array,DEV=0", secs, time.monotonic())
        return early, asyncio.get_running_loop().time() - t0
    return asyncio.run(run())


def test_a_failing_card_that_only_blinks_keeps_its_backoff(monkeypatch, tmp_path):
    """Round 2 of the #563 review, 1: a card there but failing that blinks off for
    0.05 s mid-wait is a flap: the whole backoff, not a retry now."""
    early, took = _present_failing_wait(monkeypatch, tmp_path, gone_at=0.1, back_at=0.15)
    assert not early and took >= 0.59, (early, took)


def test_a_failing_card_really_replugged_is_retried_at_once(monkeypatch, tmp_path):
    """Round 2 of the #563 review, 2: a card there but failing, unplugged for longer than
    CARD_ABSENT_MIN_SECS and plugged back in, is a replug: retried at once."""
    early, took = _present_failing_wait(monkeypatch, tmp_path, gone_at=0.05, back_at=0.35,
                                        secs=3)
    assert early and took < 1.0, (early, took)


def test_the_bridge_retries_a_card_missing_since_boot_that_appears_while_it_opens(monkeypatch):
    """Round 2 of the #563 review, 3: missing since boot, plugged in while a failing
    open() runs: there when the wait starts, but it appeared during the turn -- a
    replug, retried at once, not a card there but failing."""
    async def plugged_in_while_opening(plugged):
        await asyncio.sleep(0.05)
        plugged["now"] = True
        raise la.CardError("no capture yet")
    ended = _bridge_card_waits(monkeypatch, [plugged_in_while_opening, _fails], [],
                               waits=1, plugged_at_start=False)
    assert [e for e, _ in ended] == [True], ended
    assert ended[0][1] < 0.1, ended


def test_card_present_from_real_device_strings(tmp_path, monkeypatch):
    """The /proc path from device strings as written, not a stub."""
    (tmp_path / "card0").mkdir()
    (tmp_path / "Array").mkdir()
    real = la.pcm_status_dir
    monkeypatch.setattr(la, "pcm_status_dir",
                        lambda dev: (real(dev) or "").replace("/proc/asound", str(tmp_path)) or None)
    assert la.card_present("hw:0,0") is True
    assert la.card_present("hw:CARD=Array,DEV=0") is True
    assert la.card_present("hw:CARD=Gone,DEV=0") is False
    assert la.card_present("plughw:Array") is None


# ------------------------------------------------------------------- wake words
# The brain's half (the gate, the cut, the kept conversation, the call's yield) is
# tests/test_wake_gate.py; these are the bridge's.

def test_no_wake_words_is_the_bridge_as_before(monkeypatch):
    monkeypatch.setattr(la, "WAKE_WORDS", "  ")
    monkeypatch.setattr(la, "URL", "ws://h/talk")
    monkeypatch.setattr(la, "GATEWAY_TOKEN", "")
    assert not la.wake_mode()
    assert la._url() == f"ws://h/talk?features=volume,restart,local,phonemes,mood,typing,pause&client=local-audio&keepalive={la.KEEPALIVE_SECS:g}"   # no sleep, no wake


def test_wake_words_ride_the_url_and_announce_sleep(monkeypatch):
    monkeypatch.setattr(la, "WAKE_WORDS", "hey teaport, привет чайник")
    monkeypatch.setattr(la, "URL", "ws://h/talk")
    monkeypatch.setattr(la, "GATEWAY_TOKEN", "")
    import urllib.parse
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(la._url()).query)
    assert q["features"] == ["volume,restart,local,phonemes,mood,typing,pause,sleep"]
    assert q["wake"] == ["hey teaport, привет чайник"] and "awake" not in q
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(la._url(awake=True)).query)
    assert q["awake"] == ["1"]


def test_the_face_sleeps_only_where_the_avatar_draws_it():
    sent = []
    face = la.FaceTap(send=sent.append, features=lambda: {"screen": 1, "sleep": 1})
    face.sleep()
    face.woke()
    old = la.FaceTap(send=sent.append, features=lambda: {"screen": 1})
    old.sleep()
    assert [json.loads(d) for d in sent] == [
        {"state": "sleeping"}, {"state": "listening"}, {"state": "idle"}]


def test_keep_alive_ends_on_quiet_only():
    clock = _Clock()
    alive = la.KeepAlive(45, clock=clock)
    clock.t += 44
    assert alive.over() is None
    alive.activity()                            # a transcript, a caption, bot audio
    clock.t += 44
    assert alive.over() is None
    clock.t += 1
    assert alive.over() == "keepalive"
    # A conversation that goes on is never cut off, however long since its wake word.
    alive = la.KeepAlive(45, clock=clock)
    for _ in range(360):
        clock.t += 10
        alive.activity()
    assert alive.over() is None
    clock.t += 50
    assert alive.over(busy=True) is None        # the bot still talking is speech


# What a brain that gates the room says first (gateway_server's hello).
HELLO = json.dumps({"type": "hello", "features": {}, "wake": "asleep"})


def _wake_card(monkeypatch, **status):
    """A fake card in wake mode; /talk/status answers `status` (call: bool)."""
    flag = _fake_card(monkeypatch, ARECORD)
    monkeypatch.setattr(la, "WAKE_WORDS", "hey teaport")
    monkeypatch.setattr(la, "KEEPALIVE_POLL_SECS", 0.05)
    monkeypatch.setattr(la, "BACKOFF_POLL_SECS", 0.05)
    monkeypatch.setattr(la, "SHORT_SESSION_SECS", 0.0)
    state = {"call": False, **status}
    monkeypatch.setattr(la, "_talk_status_sync", lambda: {"active": False, "call": state["call"]})
    return flag, state


async def _drain(ws, secs=None):
    """Read (and drop) the mic audio until the bridge hangs up, or for `secs`: a server
    that stops reading stalls the client's close behind its own send buffer."""
    async def read():
        try:
            async for _ in ws:
                pass
        except Exception:  # noqa: BLE001
            pass
    try:
        await asyncio.wait_for(read(), secs)
    except asyncio.TimeoutError:
        pass


def _query(ws):
    import urllib.parse
    return urllib.parse.parse_qs(urllib.parse.urlsplit(ws.request.path).query)


def test_wake_mode_holds_an_asleep_session_and_sleeps_again_after_the_keep_alive(monkeypatch):
    """Dialled at start, ASLEEP (?wake=, no awake): the brain gates the room. A wake
    message starts the keep-alive; quiet past it ENDS the session (the conversation is
    the brain's to keep) and a new asleep one opens."""
    flag, _ = _wake_card(monkeypatch)
    monkeypatch.setattr(la, "KEEPALIVE_SECS", 0.4)
    got = []

    async def run():
        async def on_connect(ws, n):
            got.append(_query(ws))
            await ws.send(HELLO)
            if n == 1:
                await _drain(ws, 0.6)                    # asleep: nothing ends it
                await ws.send(json.dumps({"type": "wake", "phrase": "hey teaport",
                                          "greeted": True, "resumed": False}))
            await _drain(ws)

        server, url, count = await _talk(on_connect)
        monkeypatch.setattr(la, "URL", url)
        bridge = asyncio.create_task(la.run_bridge())
        assert await _until(lambda: count[0] == 2, 4)    # the keep-alive ended the first
        t_second = asyncio.get_running_loop().time()
        await asyncio.sleep(0.8)
        assert count[0] == 2                             # asleep again: no timer ends it
        bridge.cancel()
        await asyncio.gather(bridge, return_exceptions=True)
        server.close()
        return t_second

    asyncio.run(run())
    assert all(q["wake"] == ["hey teaport"] and "awake" not in q for q in got), got
    assert "sleep" in got[0]["features"][0]


async def _until(cond, secs=2.0):
    for _ in range(int(secs / 0.02)):
        if cond():
            return True
        await asyncio.sleep(0.02)
    return False


class _FakeCard:
    """Enough of a Card for run_wake_sessions: waits return at once."""
    def __init__(self):
        self.face = la.FaceTap(send=lambda d: None, features=lambda: {})
        self.idled = []

    async def idle_for(self, secs):
        self.idled.append(secs)

    async def _until(self, aw):
        await aw


def _drive(monkeypatch, outcomes, status=None):
    """run_wake_sessions over `outcomes` (a value to return or an exception to raise,
    per dial); returns the `awake` flag of each dial."""
    dials = []
    outcomes = list(outcomes)

    async def run_session(card, preroll, wake=False, awake=False):
        dials.append(awake)
        if not outcomes:
            raise asyncio.CancelledError
        o = outcomes.pop(0)
        if isinstance(o, BaseException):
            raise o
        return o
    monkeypatch.setattr(la, "run_session", run_session)
    if status is not None:
        monkeypatch.setattr(la, "_talk_status_sync", status)
    monkeypatch.setattr(la, "BACKOFF_POLL_SECS", 0.01)
    card = _FakeCard()

    async def run():
        try:
            await la.run_wake_sessions(card, la.WakeState())
        except (asyncio.CancelledError, la.CardError):
            pass
    asyncio.run(run())
    return dials, card


def test_restart_is_one_shot_whatever_its_dial_does(monkeypatch):
    """restart_session's fresh conversation dials awake ONCE: a DialError or a dead card
    on that dial must not leave a live dial pending -- the next one is asleep."""
    dials, _ = _drive(monkeypatch, ["restart", la.DialError("refused"), None])
    assert dials == [False, True, False, False]
    dials, _ = _drive(monkeypatch, ["restart", la.CardError("unplugged")])
    assert dials == [False, True]
    st = la.WakeState()
    assert st.restart is False


def test_ending_by_keep_alive_or_voice_reopens_asleep(monkeypatch):
    monkeypatch.setattr(la, "SHORT_SESSION_SECS", 0.0)
    dials, card = _drive(monkeypatch, ["keepalive", "sleep", None])
    assert dials == [False] * 4 and card.idled == []


def test_fail_closed_a_brain_or_stt_that_will_not_take_us_leaves_the_box_deaf(monkeypatch):
    """Never a level wake, never a dial without the wake words: retry, backing off."""
    monkeypatch.setattr(la, "SHORT_SESSION_SECS", 5.0)
    dials, card = _drive(monkeypatch, [la.DialError("refused"), "stt:busy", "stt:unavailable",
                                       la.DialError("refused")])
    assert dials == [False] * 5
    assert card.idled == [la.RETRY_SECS, 2 * la.RETRY_SECS, 4 * la.RETRY_SECS, 8 * la.RETRY_SECS]


def test_a_phone_call_holds_the_room_off_until_it_ends(monkeypatch):
    polls = []

    def status():
        polls.append(1)
        return {"active": False, "call": len(polls) < 4}   # the call ends at the 4th poll
    dials, _ = _drive(monkeypatch, ["yield", None], status=status)
    assert dials == [False, False, False] and len(polls) >= 4


def test_a_refused_wake_session_backs_off_and_never_hammers(monkeypatch):
    """Refused (another conversation is live): back off while the brain reports a live
    session; with no back-off configured, retry on the doubling wait -- never at once."""
    monkeypatch.setattr(la, "BACKOFF_SECS", 0.05)
    monkeypatch.setattr(la, "SHORT_SESSION_SECS", 0.0)
    polls = []

    def status():
        polls.append(1)
        return {"active": len(polls) < 4, "call": False}
    dials, card = _drive(monkeypatch, ["busy", None], status=status)
    assert dials == [False, False, False] and len(polls) >= 4 and card.idled == []
    monkeypatch.setattr(la, "BACKOFF_SECS", 0)
    dials, card = _drive(monkeypatch, ["busy", "busy", "busy"])
    assert card.idled == [la.RETRY_SECS, 2 * la.RETRY_SECS, 4 * la.RETRY_SECS]


def _face_while_another_is_live(monkeypatch, code):
    """Wake mode: the first session ends with `code` while another session (or a call)
    is live for LIVE_S; the next dial is granted (hello + ready). Returns the face states
    as (seconds since the first close, state), and when the brain stopped reporting live."""
    flag, _ = _wake_card(monkeypatch)
    import time
    monkeypatch.setattr(la, "BACKOFF_SECS", 0.1)
    live_s, states, t = 0.6, [], {}

    class Face(la.FaceTap):
        """An avatar that draws sleeping; every state it is sent, timed from the close."""
        def __init__(self, *a, **kw):
            super().__init__(send=lambda d: None, features=lambda: {"sleep": True})

        def state(self, st):
            states.append((time.monotonic() - t.get("closed", time.monotonic()), st))
            super().state(st)
    monkeypatch.setattr(la, "FaceTap", Face)

    def status():
        live = "closed" in t and time.monotonic() - t["closed"] < live_s
        return {"active": live, "call": live and code == la.YIELD_CLOSE_CODE, "live": live,
                "asleep": False}
    monkeypatch.setattr(la, "_talk_status_sync", status)

    async def talk_active():
        return status()["active"]
    monkeypatch.setattr(la, "talk_active", talk_active)

    async def run():
        async def on_connect(ws, n):
            await ws.send(HELLO)
            if n == 1:
                await ws.close(code=code)
                t["closed"] = time.monotonic()
                return
            await ws.send(json.dumps({"type": "ready"}))
            await _drain(ws)

        server, url, count = await _talk(on_connect)
        monkeypatch.setattr(la, "URL", url)
        bridge = asyncio.create_task(la.run_bridge())
        assert await _until(lambda: count[0] >= 2 and any(s == "sleeping" and d > 0
                                                          for d, s in states), 6)
        bridge.cancel()
        await asyncio.gather(bridge, return_exceptions=True)
        server.close()

    asyncio.run(run())
    return states, live_s


def test_the_face_stays_awake_while_another_session_or_a_call_has_the_box(monkeypatch):
    """A sleeping face means the voice loop is not active anywhere: after a yield (a
    call), taken or busy end, the face is idle -- awake -- while that lasts, and sleeps
    only once our next asleep session holds the engine (nothing else is live then)."""
    for code in (la.YIELD_CLOSE_CODE, la.TAKEN_CLOSE_CODE, la.BUSY_CLOSE_CODE):
        states, live_s = _face_while_another_is_live(monkeypatch, code)
        after = [(d, s) for d, s in states if d >= 0]
        assert after and after[0][1] == "idle", (code, states)
        assert not any(s == "sleeping" and d < live_s for d, s in after), (code, states)
        assert any(s == "sleeping" for d, s in after), (code, states)


def test_between_sessions_the_face_sleeps_only_when_nothing_is_live(monkeypatch):
    sent = []
    face = la.FaceTap(send=lambda d: sent.append(json.loads(d)), features=lambda: {"sleep": True})
    for status, want in (({"live": True}, "idle"), ({"live": False}, "sleeping"),
                         (None, "sleeping"),                     # a brain that cannot say
                         ({"active": True, "asleep": False}, "idle"),   # one without "live"
                         ({"active": True, "asleep": True}, "sleeping"),
                         ({"active": False, "call": True}, "idle")):
        monkeypatch.setattr(la, "_talk_status_sync", lambda status=status: status)
        asyncio.run(la.rest_face(face))
        assert [m for m in sent if "state" in m][-1] == {"state": want}, status


def test_end_conversation_sleeps_after_the_goodbye(monkeypatch):
    """The model calls end_conversation: the bridge answers, lets the goodbye play,
    ends the session and opens an asleep one."""
    flag, _ = _wake_card(monkeypatch)
    monkeypatch.setattr(la, "RESTART_SPEECH_WAIT_SECS", 0.3)
    got = {}

    async def run():
        async def on_connect(ws, n):
            await ws.send(HELLO)
            if n == 1:
                await ws.send(json.dumps({"type": "wake", "phrase": "hey teaport"}))
                await ws.send(json.dumps({"type": "client_tool", "call_id": "teaport-client-y",
                                          "name": "end_conversation", "args": {}}))
                while True:
                    msg = await asyncio.wait_for(ws.recv(), 2)
                    if isinstance(msg, str):
                        got["result"] = json.loads(msg)["result"]
                        break
            else:
                got["second"] = _query(ws)
            await _drain(ws)

        server, url, count = await _talk(on_connect)
        monkeypatch.setattr(la, "URL", url)
        bridge = asyncio.create_task(la.run_bridge())
        assert await _until(lambda: count[0] == 2, 3)
        bridge.cancel()
        await asyncio.gather(bridge, return_exceptions=True)
        server.close()

    asyncio.run(run())
    assert got["result"]["ok"] is True
    assert "awake" not in got["second"]                 # asleep: no wake word, no mic


def test_a_brain_that_does_not_gate_is_never_sent_the_room(monkeypatch):
    """A brain older than wake words ignores ?wake= and would hear everything: its hello
    lacks "wake", and the bridge sends it no audio, leaves, and stays deaf."""
    flag, _ = _wake_card(monkeypatch)
    monkeypatch.setattr(la, "RETRY_SECS", 5.0)
    got = {"audio": 0}

    async def run():
        async def on_connect(ws, n):
            await ws.send(json.dumps({"type": "hello", "features": {}}))   # no "wake"
            try:
                async for msg in ws:
                    if isinstance(msg, bytes):
                        got["audio"] += 1
            except Exception:  # noqa: BLE001
                pass

        server, url, count = await _talk(on_connect)
        monkeypatch.setattr(la, "URL", url)
        open(flag, "w").close()                          # the room is talking
        bridge = asyncio.create_task(la.run_bridge())
        await asyncio.sleep(1.5)
        bridge.cancel()
        await asyncio.gather(bridge, return_exceptions=True)
        server.close()
        return count[0]

    assert asyncio.run(run()) == 1                       # left, and backing off
    assert got["audio"] == 0
    dials, card = _drive(monkeypatch, ["ungated", None])
    assert card.idled and card.idled[0] == la.RETRY_SECS


def test_a_consult_still_on_its_way_keeps_the_conversation_awake(monkeypatch):
    """The keep-alive must not put a conversation to sleep while the agent's answer is
    still coming (openclaw_agent_consult's async consult: the brain's "working")."""
    flag, _ = _wake_card(monkeypatch)
    monkeypatch.setattr(la, "KEEPALIVE_SECS", 0.3)
    ends = []

    async def run():
        async def on_connect(ws, n):
            await ws.send(HELLO)
            if n == 1:
                await ws.send(json.dumps({"type": "wake", "phrase": "hey teaport"}))
                await ws.send(json.dumps({"type": "working", "call_id": "c1", "secs": 30}))
                await _drain(ws, 1.0)                   # 3x the keep-alive, answer pending
                ends.append(("still up", asyncio.get_running_loop().time()))
                await ws.send(json.dumps({"type": "working", "call_id": "c1", "done": True}))
            await _drain(ws)

        server, url, count = await _talk(on_connect)
        monkeypatch.setattr(la, "URL", url)
        bridge = asyncio.create_task(la.run_bridge())
        assert await _until(lambda: ends, 3)
        assert count[0] == 1                            # not slept while it was owed
        assert await _until(lambda: count[0] == 2, 2)   # delivered: then it sleeps
        bridge.cancel()
        await asyncio.gather(bridge, return_exceptions=True)
        server.close()

    asyncio.run(run())


def test_a_conversation_on_hold_for_a_call_does_not_sleep(monkeypatch):
    """A call the room said yes to holds its conversation (the brain's {"type": "hold"}):
    the keep-alive must not end it while the call lasts -- the brain brings it back."""
    flag, _ = _wake_card(monkeypatch)
    monkeypatch.setattr(la, "KEEPALIVE_SECS", 0.3)
    ends = []

    async def run():
        async def on_connect(ws, n):
            await ws.send(HELLO)
            if n == 1:
                await ws.send(json.dumps({"type": "wake", "phrase": "hey teaport"}))
                await ws.send(json.dumps({"type": "hold", "on": True}))
                await _drain(ws, 1.0)                   # 3x the keep-alive, on hold
                ends.append("still up")
                await ws.send(json.dumps({"type": "hold", "on": False}))
            await _drain(ws)

        server, url, count = await _talk(on_connect)
        monkeypatch.setattr(la, "URL", url)
        bridge = asyncio.create_task(la.run_bridge())
        assert await _until(lambda: ends, 3)
        assert count[0] == 1                            # not slept while it was held
        assert await _until(lambda: count[0] == 2, 2)   # back, then quiet: it sleeps
        bridge.cancel()
        await asyncio.gather(bridge, return_exceptions=True)
        server.close()

    asyncio.run(run())


def test_a_call_that_takes_the_engine_is_waited_out_without_a_wasted_dial(monkeypatch):
    """#111 item 4, seen live 2026-10-08 01:11:09: the brain closed the asleep room
    session for a call (YIELD), the bridge asked /talk/status at once, heard "no call"
    -- the arbiter was still between the room letting go and granting the call -- and
    dialled straight back in, to be refused. Against the real arbiter: no dial between
    the yield and the end of the call."""
    from teaport_brain import session_arbiter as arb
    arbiter = arb.SessionArbiter()
    monkeypatch.setattr(la, "_talk_status_sync", arbiter.status)
    monkeypatch.setattr(la, "BACKOFF_POLL_SECS", 0.01)
    dials = []

    async def run():
        yielded = asyncio.Event()

        async def end(_why):
            yielded.set()
            arbiter.release(room)
        room = arb.Claim(arb.ROOM, client="local-audio", asleep=lambda: True, end=end)
        assert await arbiter.acquire(room) is None
        call = arb.Claim(arb.CALL, client="sip")
        calling = asyncio.ensure_future(arbiter.acquire(call))

        async def run_session(card, preroll, wake=False, awake=False):
            dials.append({**arbiter.status(), "call_over": call.released.is_set()})
            if len(dials) == 1:
                await yielded.wait()
                return "yield"                          # closed for the call
            raise asyncio.CancelledError                # the dial after: what it saw is enough
        monkeypatch.setattr(la, "run_session", run_session)

        async def hang_up_later():
            await calling
            await asyncio.sleep(0.2)                    # the call goes on a while
            arbiter.release(call)
        ending = asyncio.ensure_future(hang_up_later())
        try:
            await la.run_wake_sessions(_FakeCard(), la.WakeState())
        except asyncio.CancelledError:
            pass
        await ending

    asyncio.run(run())
    assert len(dials) == 2, dials
    assert dials[1]["call_over"] and not dials[1]["call"], (
        f"the bridge dialled back before the call was over: {dials[1]}")


def test_end_conversation_without_wake_words_is_refused():
    class Card:
        volume = None
    restart = la.Restart(_Quiet(), _Quiet())
    assert la.client_tool(Card, {"name": "end_conversation"}, restart)["ok"] is False
    assert not restart.armed.is_set()


def test_the_brains_own_end_conversation_arms_a_goodbye_already_said(monkeypatch):
    class Card:
        volume = None
    monkeypatch.setattr(la, "WAKE_WORDS", "hey teaport")
    for said in (True, False, "true", None):
        restart = la.Restart(_Quiet(), _Quiet())
        m = {"name": "end_conversation", "args": {}}
        if said is not None:
            m["said"] = said
        r = la.client_tool(Card, m, restart)
        assert r["ok"] and restart.armed.is_set() and restart.kind == "sleep", (said, r)
        assert restart.goodbye is (said is True), said         # only the brain's flag
        assert ("goodbye" in r["note"]) is (said is not True), r


def test_a_goodbye_the_model_said_without_the_tool_sleeps_once_heard_out(monkeypatch):
    """#221: the model said its goodbye and did not call end_conversation; once it has
    played, the brain calls it on the bridge with "said". The bridge answers and sleeps
    when its speaker is quiet, without waiting for a goodbye still to come."""
    flag, _ = _wake_card(monkeypatch)
    monkeypatch.setattr(la, "RESTART_SPEECH_WAIT_SECS", 30.0)
    got = {}

    async def run():
        async def on_connect(ws, n):
            await ws.send(HELLO)
            if n == 1:
                await ws.send(json.dumps({"type": "wake", "phrase": "hey teaport"}))
                await ws.send(json.dumps({"type": "transcript", "role": "assistant",
                                          "text": "Going to sleep now. Good night.",
                                          "final": True, "utterance": "ctx-goodbye"}))
                await ws.send(json.dumps({"type": "client_tool", "call_id": "teaport-client-z",
                                          "name": "end_conversation", "args": {},
                                          "said": True}))
                while True:
                    msg = await asyncio.wait_for(ws.recv(), 2)
                    if isinstance(msg, str):
                        got["result"] = json.loads(msg)["result"]
                        break
            else:
                got["second"] = _query(ws)
            await _drain(ws)

        server, url, count = await _talk(on_connect)
        monkeypatch.setattr(la, "URL", url)
        bridge = asyncio.create_task(la.run_bridge())
        assert await _until(lambda: count[0] == 2, 3), "still awake after the goodbye"
        bridge.cancel()
        await asyncio.gather(bridge, return_exceptions=True)
        server.close()

    asyncio.run(run())
    assert got["result"]["ok"] is True
    assert "awake" not in got["second"]                 # asleep: no wake word, no mic


def _device(mono):
    """Mono int16 -> one chunk of device PCM (stereo, the channel duplicated)."""
    return np.repeat(mono[:, None], la.DEVICE_CHANNELS, axis=1).tobytes()


def test_hiss_level_tells_a_hiss_from_a_vowel():
    n = la.CHUNK_FRAMES
    assert la.hiss_level(_device(np.zeros(n, "<i2"))) == 0.0                     # silence
    assert la.hiss_level(_device(_tone(16000, 0.02, 300)[:n])) == 0.0            # a voiced hum
    assert la.hiss_level(_device(_tone(16000, 0.02, 900)[:n])) < 0.1             # a vowel's formant
    s = la.hiss_level(_device(_tone(16000, 0.02, 6000)[:n]))                     # an "s"
    rng = np.random.default_rng(1)
    noise = la.hiss_level(_device((rng.standard_normal(n) * 3000).astype("<i2")))  # "sh"/"f"
    assert s == 1.0 and noise > 0.8
    assert la.hiss_level(_device(_tone(16000, 0.02, 6000, amp=50)[:n])) == 0.0   # too quiet


def test_hiss_rides_the_level_of_the_chunk_it_was_heard_in():
    play, clock, sunk = _playback()
    rng = np.random.default_rng(2)
    hiss = (rng.standard_normal(4800) * 6000).astype("<i2")      # 0.2 s at 24 kHz
    play.push(hiss.tobytes(), voiced=True)
    play.pump()
    assert play.mouth_due(clock.t) is not None and play.hiss > 0.8
    play, clock, sunk = _playback()
    play.push(_tone(24000, 0.2, 200).tobytes(), voiced=True)   # a hum: no hiss
    play.pump()
    assert play.mouth_due(clock.t) is not None and play.hiss == 0.0


def test_phonemes_come_due_where_their_audio_lands():
    """The message says where the audio after it starts (at_ms, in the engine's
    sentence time): a phoneme at sentence time t is heard (t - at_ms) after that
    audio's first frame, wherever the queue has put it."""
    play, clock, sunk = _playback()
    play.push(_tone(24000, 0.3).tobytes(), voiced=True)     # 300 ms already queued
    play.phonemes(1000, [["h", 1000, 1060], ["a", 1060, 1200], ["ɪ", 1200, 1300],
                         ["x", 900, 950],                    # ended before: dropped
                         ["y", 990, 1000],                   # ends right there: dropped
                         ["z", 900, float("inf")], [None], "q"])   # malformed: skipped
    play.push(_tone(24000, 0.5).tobytes(), voiced=True)     # the audio they belong to
    play.pump()
    t0 = clock.t                                             # the first frame is heard now
    assert play.phonemes_due(t0 + 0.299) == []
    assert play.phonemes_due(t0 + 0.301) == ["h"]            # 300 ms in: the second push
    assert play.phonemes_due(t0 + 0.4) == ["a"]              # 360 ms in
    assert play.phonemes_due(t0 + 0.499) == []
    assert play.phonemes_due(t0 + 0.501) == ["ɪ"]            # 500 ms in
    assert play.phonemes_due(t0 + 1.0) == []


def test_a_phoneme_the_lead_trim_cut_into_starts_at_the_anchor():
    play, clock, sunk = _playback()
    play.phonemes(1000, [["ˈ", 980, 1040], ["a", 1040, 1200]])
    play.push(_tone(24000, 0.5).tobytes(), voiced=True)
    play.pump()
    t0 = clock.t
    assert play.phonemes_due(t0) == ["ˈ"]                     # clamped to the audio's start
    assert play.phonemes_due(t0 + 0.041) == ["a"]
    for bad in (float("nan"), float("inf"), None, "x"):
        play.phonemes(bad, [["a", 0, 10]])                   # an unusable anchor: nothing
    assert play.phonemes_due(t0 + 10) == []


def test_key_presses_come_due_on_the_typing_they_ride_or_after_their_message():
    """{"type": "keys"}: ms after the first frame of the audio that comes next (the
    typing that carries the clicks), or, with anchor "now", after the message (typing
    that is not being played) -- as if played, so the two line up. A barge-in drops the
    presses of audio not yet played, and only those."""
    play, clock, sunk = _playback()
    play.push(_tone(24000, 0.3).tobytes())                   # 300 ms already queued
    play.keys([["e", 60], ["t", 200], [None], "q", ["x", float("nan")], ["y", -5]])
    play.push(_tone(24000, 0.5).tobytes())                   # the typing they belong to
    play.pump()
    t0 = clock.t
    assert play.keys_due(t0 + 0.359) == []
    assert play.keys_due(t0 + 0.361) == [("e", t0 + 0.36)]   # 300 ms in, + 60
    assert play.keys_due(t0 + 0.6) == [("t", t0 + 0.5)]
    assert play.keys_due(t0 + 10) == []                      # malformed ones: skipped
    clock.t += 1.0
    play.pump()                                              # all played: nothing queued
    play.keys([["a", 50]], anchor="now")                     # typing not played...
    play.keys([["b", 50]])                                   # ...and the same press played
    play.push(_tone(24000, 0.2).tobytes())                   # (the typing it rides)
    (a, at), (b, bt) = play.keys_due(clock.t + 1)
    assert (a, b) == ("a", "b") and abs(at - bt) < 0.002     # line up
    # (after the card's lead, and what the resampler still holds: its ~35 ms of delay)
    assert clock.t + 0.05 + la.LEAD_SECS - 0.002 < at < clock.t + 0.05 + la.LEAD_SECS + 0.06
    play.push(_tone(24000, 0.5).tobytes())                   # typing played again...
    play.keys([["o", 100]])                                  # ...its press, not on the card yet
    play.keys([["n", 200]], anchor="now")                    # a press of typing not played
    play.clear()                                             # barge-in
    assert [k for k, _ in play.keys_due(clock.t + 10)] == ["n"]


def _typing_face(clock=None, typing=True):
    sent = []
    face = la.FaceTap(send=lambda b: sent.append(json.loads(b)), clock=clock or _Clock(),
                      features=lambda: {"typing": 1} if typing else {})
    return face, sent


def test_the_face_types_from_the_consult_start_to_its_answer():
    clock = _Clock()
    face, sent = _typing_face(clock)
    face.key("e", 90)                                        # no typing yet: nothing
    face.typing(True, 1500)
    face.typing(True, 1500)                                  # already told
    face.key("e", 90)
    clock.t += la.TYPING_RESEND_SECS
    face.tick()                                              # its ttl, renewed (no new intro)
    face.typing(False, done=True)
    face.typing(False, done=True)                            # already told
    assert sent == [{"typing": True, "first_key_ms": 1500, "ttl": la.TYPING_TTL_SECS},
                    {"key": "e", "in_ms": 90},
                    {"typing": True, "ttl": la.TYPING_TTL_SECS},
                    {"typing": False, "done": True}]


def test_typing_cut_short_or_a_session_end_lets_the_keyboard_go_without_the_finish():
    face, sent = _typing_face()
    face.typing(True, 1500)
    face.typing(False)
    face.typing(True, None)                                  # (no first key time: none sent)
    face.ended()
    assert sent[:4] == [{"typing": True, "first_key_ms": 1500, "ttl": la.TYPING_TTL_SECS},
                        {"typing": False},
                        {"typing": True, "ttl": la.TYPING_TTL_SECS},
                        {"typing": False}]


def test_an_avatar_that_does_not_type_is_never_told():
    face, sent = _typing_face(typing=False)
    face.typing(True, 1500)
    face.key("e", 90)
    face.typing(False, done=True)
    assert sent == []


def test_the_typist_goes_with_every_typing_send_to_an_avatar_that_has_it():
    clock = _Clock()
    feats = {"typing": 1, "typists": ["hands", "claws"]}
    sent = []
    face = la.FaceTap(send=lambda b: sent.append(json.loads(b)), clock=clock,
                      features=lambda: feats, typist="claws")
    face.typing(True, 1500)
    clock.t += la.TYPING_RESEND_SECS
    face.tick()                                              # the re-send names it too
    face.typing(False, done=True)
    assert sent == [{"typing": True, "first_key_ms": 1500, "ttl": la.TYPING_TTL_SECS,
                     "typist": "claws"},
                    {"typing": True, "ttl": la.TYPING_TTL_SECS, "typist": "claws"},
                    {"typing": False, "done": True}]
    for older in ({"typing": 1}, {"typing": 1, "typists": ["hands"]},
                  {"typing": 1, "typists": "claws"}):        # none, not this one, garbled
        sent.clear()
        face = la.FaceTap(send=lambda b: sent.append(json.loads(b)), clock=clock,
                          features=lambda older=older: older, typist="claws")
        face.typing(True, 1500)
        assert sent == [{"typing": True, "first_key_ms": 1500, "ttl": la.TYPING_TTL_SECS}]


def test_the_hands_type_unless_the_setting_says_claws():
    from teaport_brain.settings import setting
    assert la.FACE_TYPIST == "hands"                         # (the schema's default)
    assert la.FaceTap(send=lambda b: None)._typist == "hands"
    read = lambda value: setting("LOCAL_AUDIO_FACE_TYPIST", env={"LOCAL_AUDIO_FACE_TYPIST": value})
    assert (read("claws"), read("Claws"), read(""), read("paws")) == ("claws", "claws", "hands", "hands")


def _restarting_face(feats):
    """A face whose avatar restarts (a new start id) when the test says, with the
    features `feats` holds."""
    sent, clock, daemon = [], _Clock(), ["a"]
    face = la.FaceTap(send=lambda b: sent.append(json.loads(b)), clock=clock,
                      features=lambda: feats, started=lambda: daemon[0])
    return face, sent, clock, daemon


def test_a_restarted_avatar_is_told_the_state_again():
    face, sent, clock, daemon = _restarting_face({"sleep": 1})
    face.sleep()
    clock.t += la.FACE_RESTART_CHECK_SECS
    face.tick()                                              # the same avatar: nothing
    daemon[0] = None                                         # it stops...
    clock.t += la.FACE_RESTART_CHECK_SECS
    face.tick()
    daemon[0] = "b"                                          # ...and a new one starts
    face.tick()                                              # (not looked at yet)
    assert sent == [{"state": "sleeping"}]
    clock.t += la.FACE_RESTART_CHECK_SECS
    face.tick()
    assert sent == [{"state": "sleeping"}, {"state": "sleeping"}]


def test_a_restarted_avatar_is_typed_to_at_once_if_it_still_types():
    feats = {"typing": 1}
    face, sent, clock, daemon = _restarting_face(feats)
    face.typing(True, 1500)
    daemon[0] = "b"
    clock.t += la.FACE_RESTART_CHECK_SECS                    # (well inside the re-send's 4 s)
    face.tick()
    face.key("e", 90)
    assert sent[1:] == [{"typing": True, "ttl": la.TYPING_TTL_SECS}, {"key": "e", "in_ms": 90}]
    feats.clear()                                            # one that does not type: no
    daemon[0] = "c"                                          # keys, no end of typing
    clock.t += la.FACE_RESTART_CHECK_SECS
    face.tick()
    face.key("e", 90)
    face.typing(False, done=True)
    assert len(sent) == 3


def test_an_avatar_that_comes_up_during_a_consult_types_for_the_rest_of_it():
    feats = {}
    face, sent, clock, daemon = _restarting_face(feats)
    daemon[0] = None                                         # not serving (a restart, the boot)
    clock.t += la.FACE_RESTART_CHECK_SECS
    face.tick()
    face.typing(True, 1500)                                  # the consult starts typing: unseen
    feats["typing"] = 1
    daemon[0] = "b"                                          # it comes up
    clock.t += la.FACE_RESTART_CHECK_SECS
    face.tick()
    face.key("e", 90)
    face.typing(False, done=True)
    assert sent == [{"typing": True, "ttl": la.TYPING_TTL_SECS}, {"key": "e", "in_ms": 90},
                    {"typing": False, "done": True}]


def test_hiss_of_audio_pumped_before_its_caption_counts_once_vouched_for():
    play, clock, sunk = _playback()
    rng = np.random.default_rng(3)
    play.push((rng.standard_normal(4800) * 6000).astype("<i2").tobytes())   # no caption yet
    play.pump()
    play.mark_voiced()                                       # the caption comes after
    assert play.mouth_due(clock.t) is not None and play.hiss > 0.8
    play, clock, sunk = _playback()
    play.push((rng.standard_normal(4800) * 6000).astype("<i2").tobytes())   # never vouched for
    play.pump()
    assert play.mouth_due(clock.t) == 0.0 and play.hiss == 0.0


def test_phonemes_after_a_pause_in_their_clause_come_with_their_audio():
    """A barge-in pause (#255: the brain stops sending) or an underrun stops the audio
    partway into a clause whose phonemes are already pinned; the card plays padded
    silence meanwhile. The phonemes of the clause's rest are heard when that audio
    plays, not on the silence."""
    play, clock, sunk = _playback()
    t0 = clock.t
    play.phonemes(0, [["h", 0, 50], ["a", 300, 350]])         # 0 ms and 300 ms in
    play.push(_tone(24000, 0.2).tobytes(), voiced=True)       # the first 200 ms of it
    for _ in range(int(0.9 / 0.02)):                          # 0.9 s: 200 ms play, then
        play.pump()                                           # 700 ms of padded silence
        clock.t += 0.02
    play.push(_tone(24000, 0.3).tobytes(), voiced=True)       # the rest, after the pause
    play.pump()
    # When the rest started on the card: the first sound after the run of silence.
    silent = [c == bytes(len(c)) for c in sunk]
    first_gap = silent.index(True)
    rest = first_gap + silent[first_gap:].index(False)
    resumed = t0 + rest * la.CHUNK_MS / 1000
    assert play.phonemes_due(t0 + 0.01) == ["h"]
    # 300 ms of audio in: ~100 ms into the rest, plus the resampler's ~16 ms it held back
    # of the first part and played after the pause.
    assert play.phonemes_due(resumed + 0.09) == [], "the pause's silence moved no mouth"
    assert play.phonemes_due(resumed + 0.13) == ["a"]
    assert resumed - t0 >= 0.85, f"the rest played {resumed - t0:.2f}s in"


def test_key_presses_of_played_typing_after_a_gap_come_with_their_clicks():
    """The same for the thinking sound's key presses pinned on its audio; a press of
    typing not being played (anchor "now") stays on the card's clock, and two due at
    once come in the order they were pinned."""
    play, clock, sunk = _playback()
    t0 = clock.t
    play.keys([["a", 0], ["b", 300]])                         # on the typing that comes
    play.push(_tone(24000, 0.2).tobytes())
    for _ in range(int(0.9 / 0.02)):
        play.pump()
        clock.t += 0.02
    play.push(_tone(24000, 0.3).tobytes())
    play.pump()
    silent = [c == bytes(len(c)) for c in sunk]
    first_gap = silent.index(True)
    resumed = t0 + (first_gap + silent[first_gap:].index(False)) * la.CHUNK_MS / 1000
    assert [k for k, _ in play.keys_due(t0 + 0.01)] == ["a"]
    assert play.keys_due(resumed + 0.09) == [], "the gap's silence typed nothing"
    assert [k for k, _ in play.keys_due(resumed + 0.13)] == ["b"]
    play.keys([["n", 0]], anchor="now")                       # not played: as if now
    assert [k for k, _ in play.keys_due(clock.t + 0.3)] == ["n"]


def test_a_mark_is_not_due_before_its_audio_is_on_the_card():
    """#255 review: LOCAL_AUDIO_FACE_ADVANCE_MS may reach past the card's lead: a phoneme
    of audio not written yet would come due on a pause's silence. It waits for its
    audio."""
    play, clock, sunk = _playback()
    play.phonemes(0, [["h", 0, 50]])                # its audio has not come
    for _ in range(10):
        play.pump()
        clock.t += 0.02
    assert play.phonemes_due(clock.t + 0.3) == [], "due on silence"
    play.push(_tone(24000, 0.2).tobytes(), voiced=True)
    play.pump()
    assert play.phonemes_due(clock.t + 0.3) == ["h"]


def test_phonemes_across_two_gaps_in_a_clause_keep_their_audio():
    """Two pauses in one clause: the pad breakpoints a pinned mark still needs are kept
    (_prune_pads), so the third part's phoneme lands on the third part's audio."""
    play, clock, sunk = _playback()
    t0 = clock.t
    play.phonemes(0, [["h", 0, 50], ["a", 300, 350], ["o", 500, 550]])
    for secs in (0.2, 0.2, 0.2):                    # three parts, a gap after the first two
        play.push(_tone(24000, secs).tobytes(), voiced=True)
        for _ in range(int(0.6 / 0.02)):
            play.pump()
            clock.t += 0.02
    starts, prev = [], True
    for i, c in enumerate(sunk):
        silent = c == bytes(len(c))
        if prev and not silent:
            starts.append(t0 + i * la.CHUNK_MS / 1000)
        prev = silent
    assert len(starts) == 3, starts
    got = {}
    for t in [t0 + k * 0.005 for k in range(400)]:
        for sym in play.phonemes_due(t):
            got[sym] = t
    # Each part leaves the resampler's ~16 ms to play at the start of the next, so "a"
    # (300 ms in) is ~116 ms into the second part and "o" (500 ms in) ~116 into the third.
    assert abs(got["a"] - (starts[1] + 0.116)) <= 0.03, (got, starts)
    assert abs(got["o"] - (starts[2] + 0.116)) <= 0.03, (got, starts)


def test_a_mark_in_the_resamplers_held_tail_waits_for_it():
    """Review round 2, A: the resampler holds back the tail of what was pushed until
    the next push; a pause pads the card before it. A phoneme in that tail, asked for
    early (a large face advance), is not shown on the pause's silence."""
    play, clock, sunk = _playback()
    play.phonemes(0, [["h", 0, 50], ["e", 195, 240]])     # "e" in the held tail
    play.push(_tone(24000, 0.2).tobytes(), voiced=True)
    for _ in range(int(0.8 / 0.02)):                       # the clause, then a pause
        play.pump()
        clock.t += 0.02
    assert play.phonemes_due(clock.t + 0.3) == ["h"], "the tail's phoneme on silence"
    play.push(_tone(24000, 0.2).tobytes(), voiced=True)   # it goes on
    for _ in range(10):
        play.pump()
        clock.t += 0.02
    assert play.phonemes_due(clock.t) == ["e"]


def test_a_session_s_end_ends_its_stream(monkeypatch):
    """run_session drops what its marks were waiting for once it is over."""
    _fake_card(monkeypatch, ARECORD)
    ended = []
    monkeypatch.setattr(la.Playback, "end_stream", lambda self: ended.append(True))

    async def run():
        async def on_connect(ws, n):
            await ws.send(HELLO)
            if n == 1:
                await ws.close()                           # the brain ends the session
            else:
                await _drain(ws)

        server, url, count = await _talk(on_connect)
        monkeypatch.setattr(la, "URL", url)
        bridge = asyncio.create_task(la.run_bridge())
        assert await _until(lambda: ended, 3)
        bridge.cancel()
        await asyncio.gather(bridge, return_exceptions=True)
        server.close()

    asyncio.run(run())


def test_the_end_of_a_session_drops_marks_past_its_audio():
    play, clock, sunk = _playback()
    play.phonemes(0, [["h", 0, 50], ["a", 900, 950]])  # "a" past the audio that comes
    play.push(_tone(24000, 0.2).tobytes(), voiced=True)
    play.end_stream()
    for _ in range(30):
        play.pump()
        clock.t += 0.02
    assert play.phonemes_due(clock.t) == ["h"]
    play.phonemes(0, [["n", 0, 50]])                 # the next session's first
    play.push(_tone(24000, 0.2).tobytes(), voiced=True)
    for _ in range(10):
        play.pump()
        clock.t += 0.02
    assert play.phonemes_due(clock.t) == ["n"], "held behind the last session's mark"


def test_a_barge_in_drops_the_phonemes_of_the_audio_it_drops():
    play, clock, sunk = _playback()
    play.phonemes(0, [["h", 0, 50], ["a", 2000, 2100]])      # at 0 ms and at 2 s
    play.push(_tone(24000, 3.0).tobytes(), voiced=True)
    play.pump()                                              # the card has LEAD_SECS of it
    play.clear()
    assert play.phonemes_due(clock.t + 5) == ["h"]           # handed to the card: still heard


def test_face_sends_phonemes_and_hiss_only_to_an_avatar_that_draws_them():
    clock = _Clock()
    feats = {}
    sent = []
    face = la.FaceTap(send=lambda b: sent.append(json.loads(b)), clock=clock,
                      features=lambda: feats)
    face.state("speaking")
    sent.clear()
    face.mouth(0.5, 0.9)
    face.phoneme("s")
    assert sent == [{"mouth": 0.5}]                          # an older avatar: as before
    feats["phonemes"] = 1
    clock.t += la.FEATURES_RECHECK_SECS                         # the avatar was updated
    sent.clear()
    face.mouth(0.9, 0.9)
    face.phoneme("s")
    face.mouth(0.9, 0.0)                                     # same level, hiss gone: sent
    assert sent == [{"mouth": 0.9, "hiss": 0.9}, {"phoneme": "s"}, {"mouth": 0.9, "hiss": 0.0}]
    face.state("idle")
    sent.clear()
    face.phoneme("a")                                        # not speaking: no shapes
    assert sent == []


def test_a_reply_s_phonemes_reach_the_face_as_they_are_heard(monkeypatch):
    """End to end through the bridge: a caption, a phonemes message and the audio it
    describes come in on /talk; the avatar (one that draws phonemes) gets each phoneme
    in order, around when it plays, and the levels carry their hiss."""
    import socket as _socket
    _fake_card(monkeypatch, ARECORD)
    face_sock = la.FACE_SOCK
    with open(face_sock + ".features", "w") as f:
        json.dump({"phonemes": 1}, f)
    rx = _socket.socket(_socket.AF_UNIX, _socket.SOCK_DGRAM)
    rx.bind(face_sock)
    rx.setblocking(False)
    got, dialled = [], []

    def collect():
        while True:
            try:
                got.append(json.loads(rx.recv(4096)))
            except BlockingIOError:
                return

    async def run():
        async def on_connect(ws, n):
            dialled.append(ws.request.path)
            await ws.send(json.dumps({"type": "ready"}))
            await ws.send(json.dumps({"type": "transcript", "role": "assistant",
                                      "text": "Hi there", "final": False}))
            await ws.send(json.dumps({"type": "phonemes", "at_ms": 0, "phonemes": [
                ["h", 0, 60], ["a", 60, 250], ["ɪ", 250, 400], ["s", 400, 600]]}))
            await ws.send(_tone(24000, 0.6).tobytes())
            await _drain(ws, 3.0)

        server, url, count = await _talk(on_connect)
        monkeypatch.setattr(la, "URL", url)
        bridge = asyncio.create_task(la.run_bridge())

        def phones():
            collect()
            return [e["phoneme"] for e in got if "phoneme" in e]
        assert await _until(lambda: phones() == ["h", "a", "ɪ", "s"], 5), got
        bridge.cancel()
        await asyncio.gather(bridge, return_exceptions=True)
        server.close()

    try:
        asyncio.run(run())
    finally:
        rx.close()
    assert "phonemes" in dialled[0]
    assert any("hiss" in e for e in got if "mouth" in e), got


# ------------------------------------------------- the mic's echo suppression (xvf_echo)

def test_opening_the_card_reads_the_chip_back_and_sets_it(monkeypatch):
    """A card (re)opened writes the mic tuning to the chip, and finds a chip that reset
    to its saved settings without re-enumerating (logged)."""
    from test_xvf_echo import FakePP, MEASURED, _echo, _reset_in_place, _Lines
    _fake_card(monkeypatch, ARECORD)
    dev = FakePP()
    echo = _echo(dev)

    async def opened():
        card = la.Card(la.FaceTap(send=lambda d: None, features=lambda: {}), echo=echo)
        try:
            t0 = time.monotonic()
            await card.open()
            return card._echo_check - t0
        finally:
            await card.close()

    asyncio.run(opened())
    assert dev.state() == MEASURED and dev.agc()[0] == 0
    _reset_in_place(dev)                       # factory settings, AGC on, same node
    with _Lines("WARNING") as lines:
        next_check = asyncio.run(opened())
    assert dev.state() == MEASURED and dev.agc()[0] == 0
    assert any("reset" in ln for ln in lines), lines
    # Just read back: the next check is a whole ECHO_CHECK_SECS away, not at once.
    assert la.ECHO_CHECK_SECS - 5 < next_check <= la.ECHO_CHECK_SECS + 5, next_check


def _mood_face(source="tag", features=None):
    sent, clock = [], _Clock()
    face = la.FaceTap(send=lambda b: sent.append(json.loads(b)), clock=clock,
                      features=lambda: {"moods": ["sad"]} if features is None else features)
    face.set_mood_source(source)
    return face, sent, clock


def _moods(sent):
    return [e["mood"] for e in sent if "mood" in e]


def test_the_models_mood_reaches_only_an_avatar_that_lists_moods():
    face, sent, _ = _mood_face()
    face.mood("sad", ["oh", "no"])
    face.mood("", ["x"])
    face.assistant("Oh no", False, "u1")      # shown when its reply is heard
    old, old_sent, _ = _mood_face(features={"screen": 1})
    old.mood("sad", ["oh", "no"])
    old.assistant("Oh no", False, "u1")
    assert _moods(sent) == ["sad"] and _moods(old_sent) == []


def test_a_mood_with_no_words_is_shown_at_once():
    # #383: a reply of only the mood ("show me an angry face" -> the emoji alone) has no
    # words to be heard by: the face shows it now, and the avatar holds it its usual time.
    face, sent, _ = _mood_face(features={"moods": ["sad", "angry"]})
    face.user("show me an angry face", True)
    assert [e["state"] for e in sent if "state" in e] == ["thinking"]
    face.mood("angry", [])
    assert _moods(sent) == ["angry"]
    # nothing will speak for it: the thinking gaze is not left over the angry eyes
    assert [e["state"] for e in sent if "state" in e] == ["thinking", "idle"]
    assert sent.index({"state": "idle"}) < sent.index({"mood": "angry"})
    face.assistant("Done.", True, "u2")                # the next reply is its own:
    assert _moods(sent) == ["angry", "neutral"]        # scored, not given the shown mood
    old, old_sent, _ = _mood_face(features={"screen": 1})
    old.mood("angry", [])                               # an avatar without moods: nothing
    text, text_sent, _ = _mood_face("text")
    text.mood("sad", [])                                # nor with the model's moods off
    assert _moods(old_sent) == [] and _moods(text_sent) == []
    talking, talking_sent, _ = _mood_face(features={"moods": ["sad", "angry"]})
    talking.assistant("Well, let me", False, "u1")      # a reply is speaking: its state stays
    talking.mood("angry", [])
    assert [e["state"] for e in talking_sent if "state" in e] == ["speaking"]
    assert _moods(talking_sent)[-1] == "angry"


def test_the_models_mood_follows_the_reply_it_was_tagged_for():
    face, sent, clock = _mood_face()
    face.assistant("so", False, "u1")                  # reply 1 is captioning...
    face.mood("disgusted", ["ugh", "gross"])          # ...when reply 2's mood arrives
    face.assistant("so far", False, "u1")             # reply 1's tail: not this mood's
    face.assistant("so far.", True, "u1")
    assert _moods(sent) == ["neutral"]                # (reply 1 untagged: scored: "neutral")
    face.assistant("ugh", False, "u2")                # reply 2's first word is heard
    assert _moods(sent) == ["neutral", "disgusted"]
    clock.t += la.MOOD_RESEND_SECS + 0.1
    face.assistant("ugh, gross", False, "u2")         # kept up while it speaks
    face.assistant("ugh, gross", True, "u2")          # its words must not replace the mood
    assert _moods(sent) == ["neutral", "disgusted", "disgusted"]
    face.assistant("what a lovely day", True, "u3")   # an untagged reply is scored again
    assert _moods(sent)[-1] == "happy"


def test_a_one_shot_reply_keeps_its_mood():
    face, sent, _ = _mood_face()
    face.mood("sad", ["oh", "no"])
    face.assistant("Oh no.", True, "u1")               # first caption is also the final
    assert _moods(sent) == ["sad"]


def test_a_mood_is_matched_by_words_not_by_order():
    face, sent, _ = _mood_face()
    face.mood("sad", ["i", "am", "sorry"])
    face.mood("angry", ["that", "is", "wrong"])
    face.assistant("Let me check on that.", True, "u0")   # a filler: no mood of its own
    face.assistant("That is wrong, and", False, "u1")      # the SECOND tagged reply first
    face.assistant("That is wrong, and I", True, "u1")
    assert _moods(sent) == ["neutral", "angry"]            # the filler was scored; no steal
    face.assistant("I am sorry", True, "u2")               # the older mood is still its own
    assert _moods(sent) == ["neutral", "angry", "sad"]


def test_a_stale_mood_does_not_colour_an_untagged_reply():
    face, sent, clock = _mood_face()
    face.mood("sad", ["i", "am", "sorry"])             # its reply was never heard
    face.assistant("Done.", True, "u9")
    assert _moods(sent) == ["neutral"]
    clock.t += la.MOOD_PENDING_SECS + 1
    face.assistant("I am sorry", True, "u10")           # same words, long after: expired
    assert _moods(sent) == ["neutral", "neutral"]


def test_a_mood_is_matched_as_the_words_arrive():
    face, sent, _ = _mood_face()
    face.mood("calm", ["well", "now", "then", "here"])
    face.assistant("Well", False, "u1")                # one word: it could be this reply
    assert _moods(sent) == ["calm"]
    face2, sent2, _ = _mood_face()
    face2.mood("calm", ["well", "now", "then", "here"])
    face2.assistant("Oh", False, "u1")                  # it is not
    face2.assistant("Oh dear me", True, "u1")
    assert _moods(sent2) == ["neutral"]


def test_a_short_caption_prefix_does_not_take_a_stale_moods_place():
    face, sent, _ = _mood_face()
    face.mood("sad", ["sure", "thing", "i", "can"])     # its reply was never heard
    face.mood("happy", ["sure", "happy", "to", "help"])
    face.assistant("Sure", False, "u1")                  # fits both: wait
    assert _moods(sent) == []
    face.assistant("Sure happy to help", False, "u1")
    assert _moods(sent) == ["happy"]


def test_a_short_reply_gets_its_own_mood_not_a_stale_ones():
    face, sent, _ = _mood_face()
    face.mood("sad", ["sure", "thing", "i", "can"])     # its reply was never heard
    face.mood("happy", ["sure"])                         # the reply "Sure." (one word)
    face.assistant("Sure", True, "u1")
    assert _moods(sent) == ["happy"]


def test_a_final_that_repeats_the_last_partial_still_picks_the_mood():
    face, sent, _ = _mood_face()
    face.mood("sad", ["sure", "thing", "i", "can"])
    face.mood("happy", ["sure", "thing"])
    face.assistant("Sure", False, "u1")
    face.assistant("Sure thing", False, "u1")
    assert _moods(sent) == []
    face.assistant("Sure thing", True, "u1")             # no new words: it is over
    assert _moods(sent) == ["happy"]


def test_a_late_caption_of_a_cut_off_reply_shows_nothing():
    face, sent, _ = _mood_face()
    face.mood("sad", ["oh", "no"])
    face.assistant("Oh no", False, "u1")
    face.interrupted()
    face.assistant("Oh no and more", True, "u1")
    assert _moods(sent) == ["sad"]                       # not scored (neutral) after the cut


def test_a_cut_off_replys_late_final_leaves_the_next_replys_mood_alone():
    face, sent, _ = _mood_face()
    face.assistant("Let me think about", False, "uA")
    face.interrupted()
    face.mood("happy", ["great", "news", "today", "folks"])
    face.assistant("Great news today folks", False, "uB")
    face.assistant("Let me think about it", True, "uA")   # late, from the cut reply
    face.assistant("Great news today folks, all", True, "uB")
    assert _moods(sent) == ["happy"]                         # B was not scored over it


def test_concerned_is_sent_as_sad_to_an_avatar_without_that_face():
    old, old_sent, _ = _mood_face("text")                       # (lists only "sad")
    old.assistant("This is terrible.", True, "u1")
    assert _moods(old_sent) == ["sad"]
    new, new_sent, _ = _mood_face("text", features={"moods": ["sad", "concerned"]})
    new.assistant("This is terrible.", True, "u1")
    assert _moods(new_sent) == ["concerned"]
    tag, tag_sent, _ = _mood_face("tag", features={"moods": ["sad", "concerned"]})
    tag.mood("concerned", ["oh", "no"])
    tag.assistant("Oh no, I am sorry", True, "u1")
    assert _moods(tag_sent) == ["concerned"]


def test_the_face_mood_setting_picks_the_source():
    text, sent, _ = _mood_face("text")
    text.mood("sad", ["this", "is"])                    # (the brain sends none, but if one came)
    text.assistant("This is terrible.", True, "u1")
    assert _moods(sent) == ["sad"]       # (negative: concerned, which this avatar sees as sad)
    off, sent, _ = _mood_face("off")
    off.mood("sad", ["this", "is"])
    off.assistant("This is terrible.", True, "u1")
    assert _moods(sent) == [] and not any("text" in e for e in sent)


def test_an_avatar_without_moods_still_scores_the_text_itself():
    face, sent, _ = _mood_face(features={"screen": 1})
    face.assistant("All fixed now.", True, "u1")
    assert {"text": "All fixed now."} in sent and _moods(sent) == []


def test_the_hello_says_where_the_mood_comes_from():
    face, _, _ = _mood_face()
    face.set_mood_source("off")
    assert face._mood_source == "off"
    face.set_mood_source(None)                         # an older brain says nothing: the default
    assert face._mood_source == "tag"


if __name__ == "__main__":
    # test_suite.py runs this file as a script: without this it would pass having run nothing.
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
