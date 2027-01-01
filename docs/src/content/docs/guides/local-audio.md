---
title: Use a microphone on the device
description: Talk to the agent through a microphone and speaker on the device itself, with no phone, browser, or app.
---

The local-audio audio bridge pipes a microphone and speaker on the device straight into the brain's conversation endpoint, with no phone, browser, or app in between. It is built for the Seeed ReSpeaker XVF3800, a USB microphone array with a speaker jack and hardware echo cancellation; any sound card that carries 16 kHz stereo in both directions works.

<!-- source: brain/teaport_brain/local_audio.py:3-9#bb671baa -->

## Turn the bridge on

The bridge ships switched off. Run the installer with the bridge flag:

```bash
sudo TEAPORT_ENABLE_LOCAL_AUDIO=1 ./install.sh
```

The installer writes `/etc/teaport/local-audio-env` and enables the `teaport-local-audio` service. To use a card other than the default ReSpeaker (`hw:CARD=Array,DEV=0`), also set `TEAPORT_LOCAL_AUDIO_DEVICE` to that card's ALSA name. To turn the bridge off later, run this on the device:

```bash
sudo systemctl disable --now teaport-local-audio
```

A bridge you disabled stays off when the installer runs again without the flag.

<!-- source: install.sh:123-124,5430-5433#22836ff1; systemd/teaport-local-audio.service.in:6-7,18#65fb5796 -->

## Talk to the agent

The device listens for the wake phrase of its language, "wake up" in English, unless you change it (see [Wake words](#wake-words)). Without wake words, the bridge connects when it starts, and the agent greets you; from then on it behaves like any Talk session. When a conversation ends, the microphone sleeps: the bridge connects again only when someone is louder than the `LOCAL_AUDIO_WAKE_DB` level, and it sends the sound from right before you spoke, so the words that woke it are the ones the agent hears.

The brain runs one conversation at a time. A dashboard Talk session can take the device only while the bridge sleeps; while any conversation is live the brain refuses the bridge, and the bridge waits the conversation out (`LOCAL_AUDIO_BACKOFF_SECS`) before it listens for a voice again.

<!-- source: brain/teaport_brain/local_audio.py:14-27#01d06bc5; brain/teaport_brain/config_schema.toml:226#ad2708f2; brain/teaport_brain/config_schema.toml:2770-2775#f2e45988 -->

Right after the device starts, it waits for the agent before it greets you, which takes about 40 seconds on the device. It also says nothing while its start-up logo shows, because the logo means the device isn't ready yet. Anything said before then goes unanswered. A conversation started earlier wouldn't have the agent's instructions or its memory. If the agent hasn't come up after five minutes, the device greets you without it. If the speech engine is still starting when the bridge connects, the device waits for it quietly instead of saying that it can't hear you. It says so only when the engine stops answering after it has been up.

<!-- source: brain/teaport_brain/agent_ready.py:13-16#4a15cc77; brain/teaport_brain/agent_ready.py:77#28b8b117; brain/teaport_brain/gateway_server.py:691-697#a7c5230e; brain/teaport_brain/agent_ready.py:20-26#ad290bf4 -->

## Wake words

Unless you set `LOCAL_AUDIO_WAKE_WORDS`, the wake phrase follows the language the device speaks (its voice, `TTS_VOICE`):

| Language | Wake phrase |
|---|---|
| English | wake up |
| Spanish | despierta |
| Italian | svegliati |
| Chinese (Mandarin) | 起床了 |

A voice in any other language wakes on "wake up". A phrase also wakes the device when it's said inside a sentence: "despierta" in "está despierta", and 起床了 in "我起床了". When Wi-Fi setup or the settings change the device's language, the new phrase works straight away, with no restart, even while the microphone sleeps. When Wi-Fi setup connects, the device's screen shows the phrase if it can draw it as it is written and it fits on one line, and on a new device, or one whose language setup has set, the device's "connected" line says it too. A phrase you set, or **none**, is never replaced.

<!-- source: brain/teaport_brain/box_voice.py:33-44#fa89fb13; brain/teaport_brain/voices.py:73-78#90ae8133; brain/teaport_brain/gateway_server.py:329-348#504a18f7; brain/teaport_brain/wifi_setup.py:1102-1111#2a12edee; brain/teaport_brain/wifi_voice.py:1099-1109#13164b7b -->

Set it to your own phrases, separated by commas, or tick **none** on the configuration page to listen without a wake word. With one or more phrases set, the bridge holds its session asleep: the brain's speech-to-text keeps transcribing the room, in any language the engine hears, but nothing it hears goes anywhere, not the model's context, not the agent, not a caption, not a log, until a transcript contains one of the phrases.

Matching is exact, on whole words: "teapot" does not wake a device listening for "teaport" unless you list it too.

Right after the device starts, the wake words aren't heard until the agent is up, which takes about 40 seconds on the device, and while the start-up logo shows. Saying a wake word before then does nothing. A conversation started earlier wouldn't have the agent's instructions or its memory. If the agent hasn't come up after five minutes, the wake words work without it.

To send the bridge back to sleep when you are done, say "go to sleep". The device answers "Okay, going to sleep." and the microphone sleeps after that has played. This works even when the agent can't answer, for example with no AI account set up or one that has run out of credit. Plain variants work too: "okay, go to sleep", "you can go back to sleep now", "can you go to sleep?", "stop listening". The phrase is understood in English and in the voice's language. A question about sleep, such as "how do I make you go to sleep?", is passed to the agent as usual. Said while the agent is talking, the phrase stops the answer, and the device says its line straight away. Saying "go to sleep" again while the line plays still sends it to sleep; if you say something else before the line ends, the device stays awake.

Saying only a goodbye works the same way: "good night", "okay, bye", "see you tomorrow". The device answers "Okay, going to sleep." without asking the agent, and the microphone sleeps after that has played. It has to be the whole sentence. "Good night, and remind me at seven" or "how do I say good night in French?" goes to the agent. In Spanish and Italian, "buenas noches" and "ciao" also mean hello, so they don't send the device to sleep if they are the first thing you say after waking it. Unlike "go to sleep", a goodbye doesn't end the conversation while the device still owes you an answer or is still putting a reply together. The agent hears your words instead.

You can also say "that's all"; the agent says a short goodbye and the microphone sleeps immediately. If the agent answers with only a goodbye but doesn't go back to sleep, the microphone sleeps after that goodbye has played, unless you have started talking again. Goodbyes are understood in English, Spanish and Italian; in the other voice languages, only English goodbyes count for now. An answer the device still owes you keeps it awake, unless all that is owed is a request that failed and you said goodbye yourself. Anything still owed is kept with the conversation for the next time you wake the device.

All of this works only while wake words are set, and only on the device's own microphone: a Talk session has no sleep, and a phone call ends when you hang up.

<!-- source: brain/teaport_brain/wake_gate.py:3-12#609ddef1; brain/teaport_brain/wake_words.py:5-12#63146d8a; brain/teaport_brain/config_schema.toml:1766#a4e8fb74; brain/teaport_brain/goodbye.py:13-19#bace4f09; brain/teaport_brain/goodbye.py:43-50#8ab45d2d; brain/teaport_brain/goodbye.py:53-58#76a042d2; brain/teaport_brain/goodbye.py:63-81#4363c977; brain/teaport_brain/goodbye.py:87-107#afe96c7b; brain/teaport_brain/goodbye.py:568#ffd4f075; brain/teaport_brain/agent_session.py:1256-1261#0a35e83a -->

## Tell visitors it's an AI

Talking to a device in the room, it's plain that you're talking to a machine, so
the device doesn't announce that it's an AI. Where people who didn't set the
device up talk to it, such as at a front desk or in a shop, turn on
`TEAPORT_ROOM_AI_GREETING`. Each new conversation then starts with *"I'm an AI
assistant."* in the voice's language, before the greeting. The line plays when a
conversation starts with the wake word alone; words straight after the wake word
are answered right away.

Whether or not the greeting is on, if someone asks whether they're talking to a
person, the agent says it's an AI.

<!-- source: brain/teaport_brain/ai_disclosure.py:27-35#94f0ce3b; brain/teaport_brain/config_schema.toml:2023#9a082601 -->

## The ring during a phone call

On an XVF3800, the LED ring shows phone-call state: breathing red while a call rings, solid red while you are on it, and back to the ring's normal look after. The installer sets up the permissions this needs, a udev rule and the `teaport-hw` group, and a setting turns the behavior off.

<!-- source: brain/teaport_brain/xvf_led.py:3-8#57bcea8d; install.sh:2281-2292#d37a478f; brain/teaport_brain/config_schema.toml:1903-1915#44d773d1 -->

## Talk over the device

You can talk while the device is answering. Its voice stops within about half a second of you starting, and what happens next depends on what you said:
- A cough, a breath, or a sound with no words: the answer carries on from where it stopped.
- Words such as "okay", "mm-hmm" or "what about Tuesday?": the device checks with the AI model whether you need an answer. If you don't, the answer carries on; if you do, it stops and the device listens to you. Each check is a short request on the AI account.
- "Wait", "stop", "hold on" and the other stop words: the answer stops straight away, without a check.

This also holds, to its last word, for what the device says while it looks something up ("Let me check that."), unless that line ends with a question, which your words can answer. The answer doesn't pause in its last half second: words then stop it without a check. After it has paused twice within 10 seconds for sounds with no words, only words pause it. One word is enough to interrupt. `ROOM_INTERRUPT_MIN_WORDS` raises that in the room, and left empty it follows `TEAPORT_INTERRUPT_MIN_WORDS`. At 2, a lone word resumes the answer without a check. `TEAPORT_BARGE_PAUSE_ROOM` turns the pause off, so the voice keeps playing until the device has understood your words. `TEAPORT_BARGE_JUDGE` turns the check off, so any words that interrupt always stop the answer.

<!-- source: brain/teaport_brain/barge_pause.py:18-31#45d653a5; brain/teaport_brain/barge_pause.py:153-154#5f9e31f2; brain/teaport_brain/barge_pause.py:45-54#6aa6bfdc; brain/teaport_brain/barge_pause.py:289-290#b6f995b9; brain/teaport_brain/barge_pause.py:314-318#a321a0c4; brain/teaport_brain/barge_pause.py:667-672#76d32a4c; brain/teaport_brain/barge_pause.py:1357-1373#e03a0b13; brain/teaport_brain/config_schema.toml:800-808#1c0d3391; brain/teaport_brain/config_schema.toml:953-960#87be238e; brain/teaport_brain/config_schema.toml:1086-1094#6f58f951; brain/teaport_brain/config_schema.toml:1123-1130#31208b2c; brain/teaport_brain/barge_pause.py:81-91#93c10309; brain/teaport_brain/barge_pause.py:64-75#fa33b51d; brain/teaport_brain/config_schema.toml:1135-1140#93ac184e -->

## Echo

The XVF3800 cancels echo in hardware. The bridge replaces the chip's automatic gain with a fixed gain, and sets the chip's echo suppression to remove the device's own voice from the microphone while still letting your voice through when you talk over it. `LOCAL_AUDIO_ECHO_CONTROL` and `LOCAL_AUDIO_MIC_GAIN_DB` adjust the behavior.

<!-- source: brain/teaport_brain/xvf_echo.py:2-3,73-77#37dc7dcc; brain/teaport_brain/config_schema.toml:2724-2731,2744-2754#208b84d6 -->

## What's next

- [Settings reference](/reference/settings/), for every `LOCAL_AUDIO_` setting and the busy-lamp setting.
- [Set up phone calls](/guides/phone-calls/), for the calls the ring reports.
- [Troubleshooting](/guides/troubleshooting/), when the device does not hear you or the bridge does not start.
