---
title: Set up phone calls
description: Set up experimental phone calls on your teaport device over a SIP trunk, through the teaport-sip gateway and the brain's SIP front-end.
---

With a Session Initiation Protocol (SIP) trunk or a session border controller
(SBC) account, the device answers real phone calls. The brain's SIP front-end
answers the call, taking it from a separate gateway service, `teaport-sip`.

<!-- source: systemd/teaport-sip.service.in:1-7,18-19#4ef18c92; brain/teaport_brain/sip_server.py:3-5#e39af618 -->

:::caution[Phone calls are experimental: callers can use your agent's tools and memory]
Anyone who calls the number talks to the same agent that you do. A caller can ask it
to tell them what it remembers about you, to remember something new, to fetch web pages, and to
do tasks through OpenClaw with the tools that you gave it, such as files or a shell.
teaport doesn't check who is calling, and a caller ID can be faked.

Phone calls suit a hobby project or a test. Give the number only to people whom you
trust with the device, and turn the line off with `teaport sip disable` when you don't
use it. teaport has no separate limits for callers;
[issue 520](https://github.com/Teaspoon-AI/teaport/issues/520) tracks them.
:::

<!-- source: brain/teaport_brain/tools.py:2299-2300#066c1298; brain/teaport_brain/tools.py:2309-2315#99db7d6a -->

## Before you begin

You need:

- A device with teaport installed. See [Install teaport](/getting-started/installation/).
- A SIP trunk or SBC account, with its host, domain,
  username, and password.
- Access to the device as the user the teaport services run as.

## Install the gateway

The installer creates the `teaport-sip` service, but it doesn't install the gateway.
The gateway is a separate program with
[its own repository](https://github.com/Teaspoon-AI/teaport-sip) and its own license,
GPL-2.0-or-later. Devices sold by Teaspoon AI don't include it.

Run these commands on the device, as the user the teaport services run as:

1. Install the two libraries that the gateway needs:

   ```bash
   sudo apt install libopus0 libuuid1
   ```

2. Download the gateway and its checksums to an empty directory:

   ```bash
   cd "$(mktemp -d)"
   NAME="teaport-sip-0.7.1-linux-$(uname -m)"
   URL=https://github.com/Teaspoon-AI/teaport-sip/releases/download/v0.7.1
   curl -fLO "$URL/$NAME.tar.gz" -fLO "$URL/SHA256SUMS"
   ```

3. Check the download:

   ```bash
   sha256sum --check --ignore-missing SHA256SUMS
   ```

   The command prints the name of the archive and `OK`. If it prints anything else,
   delete the files and download them again.

4. Put the gateway where the service looks for it:

   ```bash
   tar -xzf "$NAME.tar.gz"
   mkdir -p ~/teaport-sip/build
   install -m 755 "$NAME/teaport-sip" ~/teaport-sip/build/teaport-sip
   ~/teaport-sip/build/teaport-sip --version
   ```

   The last command prints `teaport-sip v0.7.1`.

To update a gateway that is already running, follow the same steps, and then run
`teaport sip restart`. The restart ends a call in progress.

<!-- source: install.sh:5423-5424#439739d4; cli/teaport:37-39#8d57683f -->

## Turn on telephony

Telephony ships off. The installer lays down the `teaport-sip` service, gated on
a configuration file that does not exist, so nothing starts and no SIP port is
bound. The `teaport sip configure` wizard turns it on.

<!-- source: systemd/teaport-sip.service.in:4,17#5cf62ce5 -->

To configure the line, follow these steps:

1. On the device, start the wizard:

   ```bash
   teaport sip configure
   ```

2. Answer its prompts: the registrar or SBC host, the domain, the username, and
   the password.

3. Wait for the test registration. The wizard registers from a throwaway port,
   never port 5060, so it leaves a running gateway untouched. When the
   trunk answers `200 OK`, the wizard writes
   `~/.config/teaport/teaport-sip.conf` with mode `600`, which holds the SIP
   password, and enables the service. If the registration fails, the wizard
   writes nothing and telephony stays off.

<!-- source: cli/teaport:964-972#27174433; cli/teaport:30,37#80224d4c; cli/teaport:1894-1903#938e530e; cli/teaport:2095-2096#fed8b523 -->

Run the wizard as the user the services run as. As root, add `sudo -E`: a plain
`sudo` resets `HOME`, so the wizard writes a configuration the gateway never
reads, and it refuses to.

<!-- source: cli/teaport:1402-1408,1423#f979126a -->

### Turn it on without prompts

To pass the answers on the command line, for example from a script:

```bash
teaport sip configure --host SBC_HOST --domain SIP_DOMAIN --user SIP_USER \
    --password SIP_PASSWORD --yes
```

Replace the following:

- `SBC_HOST`: the registrar or SBC host.
- `SIP_DOMAIN`: the SIP domain of the trunk.
- `SIP_USER`: the username the trunk assigns you.
- `SIP_PASSWORD`: the trunk password.

<!-- source: cli/teaport:1850-1857#3a2472e8 -->

### Use an existing gateway configuration

To adopt a gateway `.conf` that a device ran by hand, or one carried over from
another device:

```bash
teaport sip configure --conf CONF_PATH
```

Replace `CONF_PATH` with the file to adopt. The wizard test-registers through
the same path, then installs the file as it is, except for four keys the
services own: `sip_port` becomes 5060, `uds_path` becomes the socket the brain
listens on, `register` becomes true, and `auto_answer` becomes false, because
the brain answers the call, after a couple of rings. If a gateway or SIP
front-end launched by hand is still running, the command refuses and names it:
the service it is about to enable needs port 5060 and the socket.

<!-- source: cli/teaport:1711-1714#bafef1f1; cli/teaport:1929-1939#f6ff2e6c; cli/teaport:1961-1964#e22022c1 -->

### Change the trunk later

A re-run, for a new password or a new registrar, rewrites only the keys the
wizard owns: the trunk's `id_uri`, `registrar_uri`, `username`, `password`, and
`realm`, and the four service keys. Every other line of the installed
configuration survives: the source filter, `sip_source_filter` with its
`sip_source_allow` list, `nameserver`, `aec`, comments, and keys the wizard
does not know. Before the test registration, the wizard lists by name the
settings it keeps. To keep nothing and write a fresh template, run
`teaport sip configure --fresh`.

<!-- source: cli/teaport:981-984#c26fec26; cli/teaport:985-1002#e3a362d0; cli/teaport:1112-1118#b5bd2dd5 -->

## Check the line

`teaport sip status` reports the gateway service, the brain's SIP front-end, the
configuration, including whether the running gateway confirms the source filter
in it, and the registration from this run:

```bash
teaport sip status
```

<!-- source: cli/teaport:2041-2068#e661c53b; cli/teaport:1224-1232#9fceb4c7 -->

To follow the gateway's journal:

```bash
teaport logs sip -f
```

The call's own lines are in the brain's journal, `teaport logs brain`.

If the agent can't hear the caller, look in the gateway's journal for a line that starts
with `[rtp]`. The gateway accepts a call's audio only from the address that the provider
names for it. If your provider sends audio from another address, add the line
`rtp_source = any` to `~/.config/teaport/teaport-sip.conf`, and run `teaport sip restart`.

<!-- source: cli/teaport:19,950-954#0ac45871; brain/teaport_brain/sip_server.py:546#f51c16f8 -->

## Keep the line running

The line survives reboots and crashes on its own. The service is enabled and
restarts with a backoff that does not hammer the registrar, and the brain
reconnects to the gateway whenever the gateway comes back. The two restart
independently: a brain restart, from an update or a configuration change, leaves
the call at the gateway, which hands it to the restarted brain, and the caller
hears a short "sorry, I lost you for a moment". The brain picks up a restarted
gateway within a couple of seconds.

<!-- source: systemd/teaport-sip.service.in:38,47,49#9bb6f61f; systemd/teaport-sip.service.in:18-24#ae006ccc; brain/teaport_brain/sip_server.py:16-18,45-52#a8cd7d23; brain/teaport_brain/config_schema.toml:2002-2011#52b15746 -->

To restart the gateway, for example after editing its configuration by hand:

```bash
teaport sip restart
```

The command waits for the trunk's `200 OK`; the brain reconnects on its own.

<!-- source: cli/teaport:2006-2012,2103#a48b0483 -->

The gateway cancels echo for the caller. `teaport sip aec` prints the current
acoustic echo cancellation (AEC) setting:

```bash
teaport sip aec
```

The flags `teaport sip aec off` and `teaport sip aec on` flip `aec=` in the
configuration and restart the gateway:

```bash
teaport sip aec off
teaport sip aec on
```

<!-- source: cli/teaport:2014-2029,2037-2038,2102#6acaab27 -->

To turn telephony off:

```bash
teaport sip disable
```

The command stops and disables the gateway. The configuration stays at
`~/.config/teaport/teaport-sip.conf`; add `--purge` to remove it too. Run the
wizard again to turn telephony back on.

<!-- source: cli/teaport:2071-2078,2104#4454f6b2 -->

The configuration is the gateway's own `key=value` format: `registrar_uri`,
`id_uri`, `username`, `password`, `uds_path`, `aec`, `auto_answer`, and more.
Editing it by hand is fine; run `teaport sip restart` afterwards. Until you do,
`teaport sip status` and `teaport doctor` don't show the source filter as
confirmed, because the gateway still runs the configuration it started with.
Nothing about the line lives in `/tmp`: the configuration is in
`~/.config/teaport`, the socket in `/run/teaport`, and the logs in journald.

<!-- source: cli/teaport:37,39#1bfec8de; cli/teaport:1029-1048#50069afa; systemd/teaport-sip.service.in:9-11,30-36#29a2dda2; cli/teaport:981-984#c26fec26; cli/teaport:1261-1273#399f6773 -->

## A call during a conversation

The brain runs every front-end in one process, and the engine serves one
conversation at a time; the session arbiter decides which one. A phone call and
a Talk session are peers there. See [Architecture](/reference/architecture/).

<!-- source: brain/teaport_brain/sip_server.py:5-6#c9cb1fdf; brain/teaport_brain/session_arbiter.py:5-7,9-14#0b291a8e -->

The brain answers the call, not the gateway. The delay is a setting,
`SIP_ANSWER_AFTER_SECS`, a couple of rings, and the brain builds the call's
pipeline and words its greeting during the ring, so the greeting plays as
soon as the caller is connected. See [the settings reference](/reference/settings/#sip-front-end).

<!-- source: brain/teaport_brain/sip_server.py:27-34#aa05fcee; brain/teaport_brain/config_schema.toml:1964-1974#a986d676; cli/teaport:1935-1937#ba0dcf82 -->

While the call rings, the agent asks the live conversation, in the
conversation's language: *"Someone's calling me — Ann Smith. Should I step away
for a moment?"* The agent uses the caller's name when the call carries a real
one. A placeholder such as "WIRELESS CALLER" does not count. Otherwise the agent
says the last four digits of the number: *"Someone's calling me — a number
ending in 8 5 0 0…"*. The device's screen shows the whole number. When the call
carries no name or number, the agent asks *"Someone's calling me. Should I step
away…"*.

The question has three outcomes:

- **Yes**: the agent says *"I'll take the call — back in a moment."* The
  conversation goes on hold: its connection and everything said in it are kept,
  and it hears nothing while the call is up. After the call, the conversation
  resumes with *"Sorry about that — where were we?"*
- **No**: the call is never answered. The caller hears it ring until they give
  up.
- **No answer**: `TEAPORT_CALL_PROMPT_SECS`, 8 seconds by default, after the
  question starts, and at least 3 seconds after it ends, the call is taken by
  default (`TEAPORT_CALL_PROMPT_DEFAULT`); it can instead keep ringing. If someone
  is still talking at that point, the agent waits up to 5 seconds more. The
  caller hears it ring the whole time, and many carriers send an unanswered call
  to voicemail after 20 to 30 seconds. With nobody answering, the call is
  picked up about 12 to 14 seconds after it rings.

An answer counts only after the question has been heard: played to the end, or
cut after the user heard at least half of *"Should I step away for a
moment?"*. While the question is still being said, the agent takes no answer.
If talk in the room cuts the question before its last part, the agent takes no
answer yet. When the user stops speaking, the agent asks the question again,
one time only. After that second time, the agent takes the user's answer even
if the question was cut again. Without an answer, the no-answer default
applies. The waiting time still counts from the ring, so with the question
asked twice and nobody answering, the call is picked up about 16 to 18 seconds
after it rings.

<!-- source: brain/teaport_brain/session_arbiter.py:25-31,625-699#68c78975; brain/teaport_brain/call_prompt.py:25-56,72-97#30e6e2b2; brain/teaport_brain/config_schema.toml:1977-1999#1d703178 -->

With `TEAPORT_TOOL_ANSWER_PHONE_CALL=0`, nobody is asked. A Talk session hears
*"Sorry, a phone call is coming in and I have to take it…"* and closes; a
conversation at the device keeps it, and the caller hears the busy line.

<!-- source: brain/teaport_brain/config_schema.toml:1769-1776#20ccb9f2; brain/teaport_brain/session_arbiter.py:40-43,584-587#56213afb -->

A call that is already connected is not asked about, because the caller waits on
a silent line: a configuration with `auto_answer=true`, or a call that was up
when the brain restarted. The brain takes the call and holds the conversation.

<!-- source: brain/teaport_brain/session_arbiter.py:365-370#6c992cf1; brain/teaport_brain/sip_server.py:39-43,45-49#510dd7f2 -->

While a call is live, the brain refuses a Talk client with
*"Sorry, I'm on a phone call right now…"*, and the gateway turns away a
second call with `486 Busy Here`; the caller's phone handles that, as voicemail
or a busy tone.

<!-- source: brain/teaport_brain/session_arbiter.py:32-34,526-530#f32279bb; brain/tests/fake_sip_gateway.py:19-20#704657fc -->

To dedicate a device to the phone, turn off the other front-ends, not the
brain, which is what answers calls: the local audio bridge, the Discord bridge,
and Talk in OpenClaw.

<!-- source: brain/teaport_brain/session_arbiter.py:9-14#90d2cb37; systemd/teaport-sip.service.in:18-19#4470ffc5 -->

## Play typing while the agent works

A question that goes to the agent can take 15 to 35 seconds to answer, and
sometimes minutes. Talk sessions and conversations at the device play a typing
sound through the wait. A phone call plays none unless you turn the typing on
for calls with `SIP_THINKING_SOUND`. To change the setting and apply it, see
[Configure teaport](/guides/configuration/).

<!-- source: brain/teaport_brain/thinking_sound.py:4-5#9004854f; brain/teaport_brain/config_schema.toml:1527-1536#d88774b0 -->

Three other settings decide the typing on calls as well:

- `TEAPORT_THINKING_SOUND=0` turns the typing off everywhere, calls included.
- With `SIP_HALF_DUPLEX` on, `SIP_THINKING_SOUND` has no effect. That setting
  drops the caller's audio while the typing plays, so a caller who keeps
  talking through the wait couldn't stop it.
- In agent-first mode, `TEAPORT_AGENT_FIRST`, calls play the typing whatever
  `SIP_THINKING_SOUND` and `SIP_HALF_DUPLEX` say.

<!-- source: brain/teaport_brain/thinking_sound.py:445-458#d998c996; brain/teaport_brain/agent_session.py:1712-1714#d7433986; brain/teaport_brain/sip_server.py:943,964#79c52b1b -->

On a call, the typing plays only after the line has been quiet for
`TEAPORT_THINKING_GRACE_S`, 1.5 seconds by default, and it stops when the
caller speaks. The exception is agent-first mode with `SIP_HALF_DUPLEX` on:
there the brain doesn't hear the caller while the typing plays, the same as
while the agent speaks. An OLED face on the device doesn't type along to a
call.

<!-- source: brain/teaport_brain/thinking_sound.py:503-512#a874901e; brain/teaport_brain/config_schema.toml:1538-1548#82e31268; brain/teaport_brain/config_schema.toml:1926-1934#ac57e09d; brain/teaport_brain/sip_server.py:230-232,255-257#56c85e58; brain/teaport_brain/thinking_sound.py:19#bc22d5e4 -->

Before you turn the typing on for calls, listen to it on a call. The typing is
made at 24 kHz, and a phone line carries 8 kHz audio, which keeps little of the
typing's click.

<!-- source: brain/teaport_brain/thinking_sound.py:87,126-127#0585ca7c; brain/teaport_brain/config_schema.toml:862#311309fd -->

## Callers are told they're talking to an AI

Every call starts with *"You're speaking with an AI assistant."* in the call's
language, before the greeting. The agent doesn't listen until the line has
played, so the caller can't talk over it. If the brain restarts during a call,
the caller hears the line again. A call the device answers only to turn away,
because it's busy or can't answer, hears the line before the reason.

No setting turns this line off. A caller can't see what they're talking to, and
the EU AI Act (Article 50) requires that they be told. Teaspoon AI ships the line
built in. If you change the code to remove it, you are responsible for your
modified version. If the line can't be played to the end, the call is hung up
instead of greeted, and nothing of it is recorded.

If a caller asks whether they're talking to a person, the agent says it's an AI.
This holds in Talk and in the room too, whatever persona you give the agent.

<!-- source: brain/teaport_brain/ai_disclosure.py:9-26#1e6f88ac; brain/teaport_brain/ai_disclosure.py:27-35#94f0ce3b; brain/teaport_brain/config_schema.toml:186#ad48651e -->

## Record calls

Phone calls are not recorded unless you turn recording on. One setting,
`TEAPORT_CALL_RECORDING`, decides what a call leaves behind:

- `off`, the default: nothing of the call is kept.
- `audio`: both sides of the call in one stereo WAV file, the caller on the left
  channel and the agent on the right.
- `transcript`: a text file of the caller's and the agent's lines, timed from
  the start of the call. A reply the caller cut off is written as far as they
  heard it.
- `both`: the two files.

Talk sessions and the room mic are never recorded by this setting.

Recording-consent law differs by place. Most states in the United States need the
consent of one party to the call, California and about a dozen others need everyone's, and
other countries have their own rules. You choose the setting and are
responsible for it; this page is not legal advice.

<!-- source: brain/teaport_brain/call_recording.py:4-9#26b6c6b3; brain/teaport_brain/config_schema.toml:2026-2079#f8d0c8d5 -->

Each call's files are named by the time the call started and its call id, for
example `20261102-141503-abc123.wav`, in `TEAPORT_CALL_RECORDING_DIR`
(`~/teaport-recordings` by default). Recording starts when the caller is told,
before the greeting; a call the brain can't hear isn't recorded. If the brain
restarts during a call, the rest of the call goes to files beside the first ones
(`.r1.wav`, `.r1.txt`), and the caller hears the notice again.

<!-- source: brain/teaport_brain/call_recording.py:11-34,36-52#3d63b1ae -->

With recording on, the AI disclosure is followed by *"This call is being
recorded."* in the call's language, before the greeting. The agent doesn't listen while the notice
plays, so the caller can't talk over it. To turn the notice off, set
`TEAPORT_CALL_RECORDING_NOTICE=0`. Either way, the agent knows the call is
recorded and says so if the caller asks.

Recordings older than `TEAPORT_CALL_RECORDING_KEEP_DAYS` (30 by default) are
deleted, and then the oldest until the directory fits in
`TEAPORT_CALL_RECORDING_MAX_MB` (2048 by default). The check runs as each call
starts. See [the settings reference](/reference/settings/#call-recording).

<!-- source: brain/teaport_brain/call_recording.py:54-64#2a0f95c0 -->

## Test the phone path without a line

`brain/tests/fake_sip_gateway.py` stands in for the gateway on the brain's side
of the socket. It binds the socket, rings and answers a call from a caller ID
you choose, plays a WAV as the caller in real time, records what the caller
hears, and hangs up when the bot has answered, partway through the answer, or
after a number of seconds. A brain that drops mid-call is handed the call again
when it reconnects, as the real gateway does. Nothing registers and no SIP port
is bound, so it works on a device whose trunk account is registered somewhere
else. It needs only the system `python3`, run from a checkout that contains it.

<!-- source: brain/tests/fake_sip_gateway.py:3-10,13-34,40-42#97aa5b2b; brain/tests/fake_sip_gateway.py:869-879,906#464b24cc -->

The brain needs nothing: its SIP front-end looks for the socket every 2 seconds,
`TEAPORT_SIP_SOCKET`, `/run/teaport/teaport-sip.sock` by default, and takes
calls from whatever serves it.

<!-- source: systemd/teaport-brain.service.in:22#3f95ac55; brain/teaport_brain/sip_server.py:5-7,267#de2d5741; brain/teaport_brain/config_schema.toml:2002-2011#52b15746 -->

To test the phone path, follow these steps:

1. From a checkout that contains `tools/sip-line-guard` and
   `brain/tests/fake_sip_gateway.py`, guard the real gateway for the session; it
   must not start and register while the fake is up:

   ```bash
   sudo tools/sip-line-guard on
   ```

   The guard is a runtime drop-in whose condition cannot hold, so the service
   skips every start of it, and the drop-in is gone at the next boot. The
   command ends with `GUARDED: teaport-sip.service cannot start`.

   <!-- source: tools/sip-line-guard:11-19#f808a444; tools/sip-line-guard:58,66-69#540d6738 -->

2. Prove that the guard holds, without starting anything. The check exits 0
   when the drop-in is loaded, the guard condition fails, and the gateway is not
   running:

   ```bash
   tools/sip-line-guard status
   ```

   <!-- source: tools/sip-line-guard:8-9,36-59#35d88e94 -->

3. Create the socket directory and a directory for the recordings. The socket
   directory is the gateway's runtime directory, absent while the service is
   off:

   ```bash
   sudo install -d -o teaspoon -g teaspoon -m 0750 /run/teaport
   install -d -m 0700 ~/fake-sip
   ```

   <!-- source: systemd/teaport-sip.service.in:30-36#fd95366a; brain/tests/fake_sip_gateway.py:102-103#38682664 -->

4. Start the fake gateway. It waits up to 120 seconds for the brain, which
   connects within about 2 seconds:

   ```bash
   python3 brain/tests/fake_sip_gateway.py --socket /run/teaport/teaport-sip.sock \
       --allow-live-path --from +15551234567 --wav brain/test/question.wav \
       --record ~/fake-sip/bot.wav --record-stereo ~/fake-sip/both.wav \
       --summary-json ~/fake-sip/summary.json
   ```

   The call rings in from `+15551234567`; replace it with any caller ID. The
   caller's audio, `question.wav`, asks: "What is the capital of France, and is
   it a large city?"

   <!-- source: brain/tests/fake_sip_gateway.py:869-879,902-903,906#afda3533; brain/test/make_question_wav.py:9-15,105#0a163423 -->

5. Follow the call from the brain's side, in a second shell:

   ```bash
   journalctl -u teaport-brain -f
   ```

   The front-end logs `SIP front-end: connected to the gateway at ...` when it
   connects.

   <!-- source: brain/teaport_brain/sip_server.py:546#f51c16f8 -->

6. End the fake; it removes the socket when it exits. Then clean up:

   ```bash
   sudo rmdir /run/teaport
   sudo tools/sip-line-guard off
   ```

   <!-- source: tools/sip-line-guard:10,70-75#305b0032; brain/tests/fake_sip_gateway.py:485-489#0d9312d7 -->

The recordings and the result land in `~/fake-sip`:

- `bot.wav`: what the caller heard.
- `both.wav`: the caller on the left channel and the bot on the right.
- `summary.json`: whether the call was answered, when the greeting and the
  answer started and ended, the answer's latency measured from the end of the
  WAV, who hung up, and the control messages the brain sent.

<!-- source: brain/tests/fake_sip_gateway.py:808-859#a62558d7; brain/tests/fake_sip_gateway.py:877-879,906#2f32c326 -->

The fake exits 1 when the call was not answered, there was no greeting, there
was no answer to the WAV, or the brain sent something that the real gateway
refuses: an audio frame without a whole stream number, a datagram over 65,536
bytes, or a control message that it cannot parse or that names no call.

<!-- source: brain/tests/fake_sip_gateway.py:655-657,670-672,689-694,710-711,737-745#789c0f27; brain/tests/fake_sip_gateway.py:944-954,963#572fbd98 -->

If `brain.env` sets `TEAPORT_SIP_SOCKET` to another path, serve that path
instead; it must not be empty, because empty turns the SIP front-end off. The
fake refuses to bind a path that something already listens on, compares real
paths, so a symlink such as `/var/run` does not pass, and without
`--allow-live-path` it refuses the default path as well.

<!-- source: brain/teaport_brain/config_schema.toml:2002-2011#52b15746; brain/tests/fake_sip_gateway.py:189-192,444-455,871-872#63009a0e -->

Any 16-bit WAV works as the caller's audio; other sample rates and stereo are
converted to the 16 kHz mono the gateway speaks. For a call that exercises a
tool, `question_host_status.wav` asks for the host status.

<!-- source: brain/tests/fake_sip_gateway.py:125-128,132-133#006a271e; brain/test/run_sip_tools_test.sh:4,14#f5fbaa7a -->

## What's next

These pages cover the rest:

- [CLI reference](/reference/cli/), for every `teaport` command and option.
- [Settings reference](/reference/settings/), for the settings that tune a
  call, such as `SIP_ANSWER_AFTER_SECS`.
- [Architecture](/reference/architecture/), for the session arbiter.
