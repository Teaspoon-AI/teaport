#
# teaport — which ALSA card a device string names, and whether it is plugged in: shared by
# the local audio bridge (local_audio.py: its card's clock, its replug wait) and first
# boot (first_boot.py: a box whose room mic card is not there at all goes into setup
# mode without a voice at once, #558). Standard library only: the brain imports it, and
# must not import the bridge (numpy, soxr).
#
import os
import re
from collections.abc import Callable

# How often a card that is not plugged in is looked for, and how long one must be gone to
# count as unplugged rather than flapping (a brownout, a bad cable, a USB re-enumeration):
# the bridge's replug wait (local_audio.wait_for_card) and first boot's second look
# (first_boot.CARD_RECHECK_SECS) both go by them.
CARD_POLL_SECS = 2.0
CARD_ABSENT_MIN_SECS = 5.0


def pcm_status_dir(device: str) -> str | None:
    """`hw:` ALSA device string -> its playback PCM's /proc dir; None for anything else
    (plughw:, default, a pipewire alias...), which keeps the wall-clock timeline."""
    if not device.startswith("hw:"):
        return None
    card = dev = None
    positional = []
    for arg in device[3:].split(","):
        key, eq, val = arg.partition("=")
        if not eq:
            positional.append(arg)
        elif key.upper() == "CARD":
            card = val
        elif key.upper() == "DEV":
            dev = val
    if card is None and positional:
        card = positional.pop(0)
    if dev is None:
        dev = positional.pop(0) if positional else "0"
    card, dev = (card or "").strip("\"'"), dev.strip("\"'")
    if not card or not dev.isdigit() or not re.fullmatch(r"[A-Za-z0-9_-]+", card):
        return None
    return f"/proc/asound/{'card' + card if card.isdigit() else card}/pcm{dev}p"



def card_present(device: str, pcm_dir: Callable[[str], str | None] = pcm_status_dir) -> bool | None:
    """Is the card `device` names plugged in? None when the device string does not name
    one card (plughw:, default, a pipewire alias...): then nobody can tell. `pcm_dir`:
    how the string becomes its playback PCM's /proc dir (the bridge passes its own name
    for it, which its tests replace)."""
    path = pcm_dir(device)
    return None if path is None else os.path.isdir(os.path.dirname(path))
