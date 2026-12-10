"""The hardware PCM floor: a fresh XVF3800 boots its playback at 40/60 (-20 dB);
the bridge's own volume is software gain on top of whatever the card holds. These
pin the card to true max at bridge start (and re-pin on card reopen), so the
percent the owner sets means what it says (teaport#507)."""
import asyncio

import pytest

from teaport_brain import local_audio as la


def test_card_name_comes_from_the_device_env():
    # The real env on the box: hw:CARD=Array,DEV=0 -> the -c name is Array.
    assert la._alsa_card_name("hw:CARD=Array,DEV=0") == "Array"
    assert la._alsa_card_name("hw:CARD=Array") == "Array"
    # Anything else (a plughw alias, a plain device): no guess, no amixer.
    assert la._alsa_card_name("plughw:3,0") is None
    assert la._alsa_card_name("default") is None
    assert la._alsa_card_name("") is None


def test_bridge_pins_both_pcm_channels_to_100_percent(monkeypatch):
    seen = []

    async def spawn(*argv, **kw):
        seen.append([str(a) for a in argv])

        class P:
            returncode = 0

            async def wait(self):
                return 0

        return P()

    monkeypatch.setattr(la, "_spawn", spawn)
    asyncio.run(la.ensure_hardware_pcm_max("Array"))
    # Both stereo channels of the XVF's playback control, at the top stop.
    assert seen == [
        ["amixer", "-c", "Array", "sset", "PCM,0", "100%"],
        ["amixer", "-c", "Array", "sset", "PCM,1", "100%"],
    ]


def _recorder(rc=0):
    seen = []

    async def spawn(*argv, **kw):
        seen.append([str(a) for a in argv])

        class P:
            async def wait(self):
                return rc

        return P()

    return seen, spawn


def test_a_missing_card_never_dies_the_bridge(monkeypatch):
    calls = []

    async def spawn(*argv, **kw):
        calls.append(argv)
        raise FileNotFoundError("no such card")

    monkeypatch.setattr(la, "_spawn", spawn)
    # The bridge starts on boxes mid-reflash, cards absent: a failed pin is a
    # log line, not a crash, and the second channel isn't tried after the first fails.
    asyncio.run(la.ensure_hardware_pcm_max("Array"))
    assert len(calls) == 1


def test_a_failing_amixer_stops_at_the_first_control(monkeypatch):
    seen, spawn = _recorder(rc=1)
    monkeypatch.setattr(la, "_spawn", spawn)
    asyncio.run(la.ensure_hardware_pcm_max("Array"))
    assert seen == [["amixer", "-c", "Array", "sset", "PCM,0", "100%"]]


def test_no_card_name_spawns_nothing(monkeypatch):
    # No CARD= in the env at all: plain skip, no amixer, no error.
    seen, spawn = _recorder()
    monkeypatch.setattr(la, "_spawn", spawn)
    asyncio.run(la.ensure_hardware_pcm_max(None))
    assert seen == []


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
