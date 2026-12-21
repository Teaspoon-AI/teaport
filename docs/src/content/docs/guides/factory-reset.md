---
title: Reset the device to its factory state
description: Erase a Teaspoon AI device and start again, at its own console with a USB keyboard and a display. The way back from a forgotten login password.
---

A factory reset erases everything on the device and puts it back the way it came from the factory. You then set it up again, as a new device. Use it when you forgot the login's password, when you give the device to someone else, or when the device is in a state you can't repair.

The device has no reset button. Its factory reset is at the device itself: you need a USB keyboard and a display, and you start it while the device starts. Nobody can start it from the network, from the settings, or by talking to the device.

<!-- source: brain/teaport_brain/factory_reset.py:912-933#45a651be; packaging/deb/teaport-factory-reset.service:16-32#e07c444b -->

Only a Teaspoon AI device offers the reset. A device you installed yourself doesn't: to start again on it, install teaport again.

<!-- source: brain/teaport_brain/factory_reset.py:498-524#45083226 -->

## Before you begin

- A **USB keyboard** and a **display** with a cable for the device's display port. The device offers the reset only while a USB keyboard is connected. The device's microphone array doesn't count as a keyboard.
- If you still can sign in and want to keep something, such as a call recording, copy it from the device first. The reset can't be undone.
- Unplug any USB disk from the device. The device doesn't offer the reset while a disk is mounted in the storage the reset erases.

<!-- source: brain/teaport_brain/factory_reset.py:835-864#bea6041d -->

## Reset the device

1. Connect the USB keyboard and the display to the device.
2. Restart the device: unplug its power, and plug it in again.
3. When the display says **press R within 10 seconds for a factory reset**, press <kbd>R</kbd>. If you miss it, restart the device again.
4. Read the warning. To go ahead, type `RESET` in capital letters, then press <kbd>Enter</kbd>. Any other answer, or no answer for two minutes, cancels the reset, and nothing is erased.
5. Wait. The display lists each step as the reset takes it. When it says **Done**, the device restarts by itself.

<!-- source: brain/teaport_brain/factory_reset.py:912-933#45a651be; brain/teaport_brain/factory_reset.py:898-909#ffe51852; brain/teaport_brain/factory_reset.py:546-586#3324004a -->

## What the reset erases and what it keeps

The reset erases:

- the login and its files;
- the conversations, the call recordings, the agent's memory, and everything else the agent saved on the device;
- your AI account's key, and the phones you paired;
- the saved Wi-Fi networks;
- the phone line and Discord settings, and every setting you changed;
- the device's voice and language: the next first setup chooses them again;
- the time zone: the device goes back to UTC, and the next first setup sets the phone's;
- your acceptance of the license;
- the device's certificate.

The reset keeps:

- the installed release of teaport, the speech engine and its models;
- the device's name;
- the setup password printed on the card that came with the device;
- the included trial credit, with what was left of it.

The reset doesn't undo changes you made as an administrator, with `sudo`, outside teaport, such as other accounts or programs you installed. For those, the device must be installed again.

<!-- source: brain/teaport_brain/factory_reset.py:546-586#3324004a -->

## After the reset

Set the device up again as a new device: connect it to Wi-Fi, create a login, accept the license, and connect your AI account. See [Connect the device to Wi-Fi](/guides/wifi-setup/).

The device makes a new certificate for its address. Each phone and computer that trusted the old one must trust the new one, and you must pair your phones again.

<!-- source: brain/teaport_brain/factory_reset.py:546-586#3324004a -->

## If the reset doesn't go ahead

The display says why. Nothing is erased when it says **Nothing was erased**.

| The display says | What to do |
|---|---|
| the license link is in the middle of a change | Connect the device to the internet with an Ethernet cable, restart it, and try again. |
| a disk is mounted inside the device's storage | Unplug every USB disk from the device, then restart it. |
| The factory reset stopped part-way | Restart the device. The reset finishes by itself, without asking again. |

If the display never offers the reset, check that the keyboard is a USB keyboard and that it was connected before the device started.

<!-- source: brain/teaport_brain/factory_reset.py:588-601#b7cff85e; brain/teaport_brain/factory_reset.py:498-524#45083226; brain/teaport_brain/factory_reset.py:936-952#8abee8bd -->
