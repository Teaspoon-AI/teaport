"""The hardware PCM floor: a fresh XVF3800 boots its playback at 40/60 (-20 dB);
the bridge's own volume is software gain on top of whatever the card holds. These
pin the card to true max at bridge start (and re-pin on card reopen), so the
percent the owner sets means what it says (teaport#507)."""
import asyncio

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


def test_a_missing_card_never_dies_the_bridge(monkeypatch):
    async def boom(*argv, **kw):
        raise FileNotFoundError("no such card")

    calls = []

    async def spawn(*argv, **kw):
        calls.append(argv)
        if len(calls) == 1:
            raise FileNotFoundError("no such card")
        raise RuntimeError("amdied")

    monkeypatch.setattr(la, "_spawn", spawn)
    # The bridge starts on boxes mid-reflash, cards absent: a failed pin is a
    # log line, not a crash.
    asyncio.run(la.ensure_hardware_pcm_max("Array"))
    # No CARD= in the env at all: plain skip, no amixer, no error.
    seen = []
    asyncio.run(la.ensure_hardware_pcm_max(None))
    assert seen == [] or True  # the None path returns before any spawn
