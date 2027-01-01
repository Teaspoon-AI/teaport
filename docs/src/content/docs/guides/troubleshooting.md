---
title: Troubleshooting
description: Find the cause when teaport does not work correctly.
---

This page lists the failures seen on real devices. Each section starts with the
symptom. Find yours, then follow the fix.

:::note[Seen on]
Every failure on this page occurred on a Jetson Orin Nano Dev Kit (8 GB) with
JetPack 7.2. If your problem is not here,
[open an issue](https://github.com/Teaspoon-AI/teaport/issues). Include the
output of `teaport status` and `teaport doctor`.
:::

## Start here

Run these three commands first. They identify most problems.

```bash
teaport status      # are the services running?
teaport doctor      # are the files, the settings, and the ports correct?
teaport logs        # what did the brain report?
```

`teaport doctor --fix` runs the same checks and restarts a service whose unit
has stopped. It prints the unit that it restarts.

<!-- source: cli/teaport:6#fcb6da6d; cli/teaport:560-683#117c8a63 -->

You can run the installer again at any time. It repairs an installation without
making a second one and keeps the settings that you added yourself.

```bash
bash <(curl -fsSL https://get.teaspoon.tech/teaport)
```

:::caution[`teaport doctor` does not test speech quality]
`doctor` tests that files exist and that services run. Two important failures
pass every test: the slow speech-recognition kernel, and the missing
pronunciation dictionary. See
[The speech sounds robotic](#the-speech-sounds-robotic) and
[Speech recognition is slow](#speech-recognition-is-slow).
:::

## The installer stops immediately

### `not an NVIDIA Jetson (/etc/nv_tegra_release missing)`

**Cause** You are not on a Jetson, or the Jetson image carries no
`/etc/nv_tegra_release`. The installer works only on Jetson devices.

<!-- source: install.sh:937,956#582f6f18 -->

**Fix**

1. Run the installer on a Jetson that runs JetPack. To set one up, see
   [Prepare the Jetson](/getting-started/prepare-the-jetson/).

### `unsupported L4T` with a version number

**Cause** The device runs a JetPack that the engine does not support. The engine
ships for JetPack 7.2 (L4T R38 or R39, CUDA 13) only.

<!-- source: install.sh:932-938,943-949#bdfac419 -->

**Fix**

1. Check the version:

   ```bash
   cat /etc/nv_tegra_release
   apt-cache policy nvidia-jetpack | head -2
   ```

2. teaport accepts Linux for Tegra (L4T) R38 and R39. JetPack 7.2 reports
   **R39**. That is correct; do not look for R38. On any other version, install
   JetPack 7.2, and then run the installer again. See
   [Prepare the Jetson](/getting-started/prepare-the-jetson/).

### `libopenblas.so.0 not installed`

**Cause** The engine links against `libopenblas.so.0`. JetPack does not include
it.

<!-- source: install.sh:988-995,1005#ce9fbe14 -->

**Fix**

1. Install it:

   ```bash
   sudo apt-get install -y libopenblas0
   ```

### `manifest has no engine.g2p_dict`

**Cause** The release manifest carries no `engine.g2p_dict` entry, with its URL
and sha256. A device installed without the pronunciation dictionary speaks with
robotic espeak prosody. The dictionary check is necessary, so keep it.

<!-- source: install.sh:1507-1517#0ba66554 -->

**Fix**

1. Wait until the manifest is republished with the entry, and then run the
   installer again. See [The speech sounds robotic](#the-speech-sounds-robotic).

### `manifest has no engine.watermark`

**Cause** The release manifest names an engine release from 1.7 on, which marks
its speech with an AI watermark, but carries no `engine.watermark` entry with
its URL and sha256. A device installed without the watermark weights speaks
without the machine-readable mark that identifies its speech as AI-generated.
The watermark check is necessary, so keep it.

<!-- source: install.sh:1214,1555-1567#348d5c16 -->

**Fix**

1. Wait until the manifest is republished with the entry, and then run the
   installer again.

### `manifest has no engine.zh_dict`

**Cause** The release manifest names an engine release from 1.7 on, which reads
Mandarin through its own dictionary, but carries no `engine.zh_dict` entry with
its URL and sha256. On a device installed without the Mandarin dictionary, the
Mandarin voices speak without their tones. The dictionary check is necessary,
so keep it.

<!-- source: install.sh:1215,1539-1547#aa0bbfbe -->

**Fix**

1. Wait until the manifest is republished with the entry, and then run the
   installer again. See [The Mandarin voices have no tones](#the-mandarin-voices-have-no-tones).

### `sha256 mismatch`

**Cause** A downloaded file does not agree with the checksum in the manifest.
The installer removes the partial download, so the next run starts it again.

<!-- source: install.sh:541-546#79c35ca0 -->

**Fix**

1. Run the installer again:

   ```bash
   bash <(curl -fsSL https://get.teaspoon.tech/teaport)
   ```

2. If the same file fails again, the published manifest and the published file
   disagree. [Open an issue](https://github.com/Teaspoon-AI/teaport/issues).

### `the release manifest is refused`

**Cause** The release manifest's signature is missing or doesn't verify against the
keys the device trusts, or the manifest names another channel than its filename. A
signed manifest is also refused when it names a release under a tag that isn't a release
tag, when the stable channel's names a release candidate (`brain-vX.Y.Z-rcN`), or when its
brain package isn't the version that its release tag builds. The
installer reads nothing from a manifest it can't verify, so it changes nothing. On a
manifest copied to a local disk or a mirror, the usual cause is a `.sig` file that wasn't
copied with it, or one from another version of the manifest. The one-line installer
stops the same way, before it downloads the repository, with `the release manifest's
signature does not verify`, `the release manifest has no signature`, or, when the release
tag no longer points at the commit the manifest names, `the tag was moved`.

<!-- source: install.sh:408-456#44445033; brain/teaport_brain/manifest_sig.py:130-278#73db9ff2; install-bootstrap.sh:120-135,167-172#60c45e71 -->

**Fix**

1. For the published manifest, wait a minute and run the installer again: the
   manifest and its signature are uploaded one after the other.
2. For a copy, copy the manifest and its `.sig` file again, together.
3. If the published manifest fails again,
   [open an issue](https://github.com/Teaspoon-AI/teaport/issues).

See [The signed release manifest](/guides/updating/#the-signed-release-manifest).

### `another install.sh is running on this box`

**Cause** A second run of the installer started while one was running. Two runs at
the same time replace the same files, so the second one stops before it changes anything.

<!-- source: install.sh:300-308,309-326#05549d41 -->

**Fix**

1. Wait for the first run to finish, and then run the installer again.

## A service is stopped

**Cause** The engine or the brain crashed, or someone stopped it. A fresh start
also needs up to a minute before the engine port listens.

**Fix**

1. Run `teaport doctor --fix`. It restarts `teaport-engine` or `teaport-brain`
   when the unit is stopped, and prints the unit that it restarts.
2. Run `teaport doctor` again. The last line reads `doctor: all good`.
3. If the same check fails again, read the log. See
   [Where the logs are](#where-the-logs-are).

<!-- source: cli/teaport:560-683#117c8a63 -->

## The brain does not start without its token

**Cause** `/etc/teaport/brain.env` has no `GATEWAY_TOKEN`, or an empty one such as
`GATEWAY_TOKEN=""`. The brain refuses to start
without it, and systemd does not restart it. `teaport doctor` shows
`GATEWAY_TOKEN unset` and `teaport-brain refused to start`. The device doesn't answer in
the room, in Talk, or on phone calls. Every installer run writes a token, so the line was
lost after the install, for example by a hand edit or a restored backup.

**Fix**

1. Run the installer again, as for the first install. It writes a new token for the
   brain, the agent's plugin, the room microphone, and the Discord bridge, and starts the brain.
2. Run `teaport doctor`. The last line reads `doctor: all good`.

Don't add a token to `brain.env` by hand. The agent's plugin and the Discord bridge must
have the same token, and the installer writes it to all of them.

<!-- source: brain/teaport_brain/gateway_server.py:1179-1195#ea7c84d6; cli/teaport:216-223#3cd7ce00; cli/teaport:596-599#bbfe2984; systemd/teaport-brain.service.in:28-32#6b7a11a0; brain/teaport_brain/config_schema.toml:2247-2256#e0f3e036; install.sh:2680-2704#eaaff6ad; install.sh:2737-2745,3224#ee5a22ed; systemd/teaport-local-audio.service.in:27#dd3ab441; brain/teaport_brain/local_audio.py:153#2261d6c0; install.sh:5100-5103#6238ca85 -->

## The browser cannot open `https://teaport.local`

**Cause** The name `teaport.local` is not published on the network, or the front
door is not listening. Most home networks carry the name. Some guest networks
and some corporate networks block it.

**Fix** Do these checks in order.

1. Test the name from a computer on the same network:

   ```bash
   getent hosts teaport.local
   ```

   If the command prints nothing, restart the mDNS service on the Jetson:

   ```bash
   sudo systemctl restart avahi-daemon
   ```

   The mDNS service reads its configuration only at startup. An installation
   that sets the name but does not restart the service leaves the device under
   the old name.

2. Use the address instead, for example `https://192.168.1.67`. The browser
   shows a stronger warning, because the certificate names `teaport.local`
   only.

3. Test the front door. On the Jetson:

   ```bash
   sudo ss -tlnp | grep -E ':(443|18789) '
   ```

   Caddy must listen on port 443, and the gateway on `127.0.0.1:18789`.

<!-- source: install.sh:4160#2ca3ef5a; install.sh:4616-4694#a844cada -->

## The page opens but nothing happens

**Cause** The gateway refuses the browser because the address carries no token.
The dashboard shows no error.

**Fix**

1. Use the address that the installer printed at the end of the install,
   `https://teaport.local/#token=` followed by the gateway's token. The installer
   prints the token only to a terminal. When its output goes anywhere else, and the
   gateway uses the token that the installer made, it prints the path of the token's
   file instead.

2. If you lost it, put it together from the token file:

   ```bash
   echo "https://teaport.local/#token=$(cat ~/.config/teaport/openclaw_token)"
   ```

   `openclaw dashboard` does not help here: the gateway's token is a reference to
   that file, and the command leaves it out of the address it prints.

<!-- source: install.sh:5716-5728#ccc86a68 -->

:::caution[The token must follow a `#`]
A `#` makes a fragment, and the browser keeps a fragment. A `?` makes a query:
the browser sends the query to the server, and the server writes it to its log.
Always use `#`.
:::

The token is also in `~/.config/teaport/openclaw_token`. `~/.openclaw/openclaw.json`
holds a reference to that file under `gateway.auth.token`, not the token.

<!-- source: install.sh:2758-2760,3176,3240,3250-3251#b7eb0266 -->

## The gateway restarts again and again

**Cause** The gateway started twice. `openclaw gateway install` installs the
service and starts it. A later `openclaw gateway start` restarts the service.
The restart stops the first process during a database migration, and the lock
stays for approximately five minutes.

**Fix**

1. Stop the gateway:

   ```bash
   openclaw gateway stop
   ```

2. Wait five minutes.
3. Start the gateway one time:

   ```bash
   openclaw gateway start
   ```

From then on, use `openclaw gateway restart`. Do not pair `stop` with `start`.

## The gateway is not running after a restart of the device

**Cause** The gateway is a systemd user service. A user service starts when the
user signs in. A device with no screen never signs in.

<!-- source: install.sh:3818-3819,3828-3831#51486645 -->

**Fix**

1. On the Jetson, enable linger for your user:

   ```bash
   sudo loginctl enable-linger $USER
   ```

2. Check it:

   ```bash
   loginctl show-user $USER --property=Linger
   ```

   The output shows `Linger=yes`. The installer enables linger.

## The device stops using your agent after you add an agent

The device answers without your agent's instructions or memory after you or the agent created another OpenClaw agent.

**Cause** OpenClaw has several agents and none is marked as its default, so it can't say which agent the device talks to. A device whose OpenClaw the installer set up itself, with `install.sh --install-agent`, names `main` in `OPENCLAW_AGENT_ID` and isn't affected. On any other device, the brain switches to `main` by itself and logs `OpenClaw has several agents and none is its default`. If OpenClaw has no agent named `main` either, the device talks without the agent and logs `OpenClaw is up, but no agent this box can use answers`.

<!-- source: brain/teaport_brain/openclaw_client.py:111-130#6821a3b4; brain/teaport_brain/agent_ready.py:241-244#9d3b1290; install.sh:4866#d9cea38b -->

**Fix** Set `OPENCLAW_AGENT_ID` to the agent the device should talk to, in the configuration page's **Agent consult and follow-ups** group or in `/etc/teaport/brain.env`. Then restart the brain:

```bash
sudo systemctl restart teaport-brain
```

<!-- source: brain/teaport_brain/config_schema.toml:1289-1295#40069168 -->

## `openclaw qr` refuses to make a code

The command prints:

```text
Error: Gateway is only bound to loopback. Set gateway.bind=lan, enable tailscale serve,
or configure plugins.entries.device-pair.config.publicUrl.
```

**Cause** The gateway listens on `127.0.0.1` only. That is correct: Caddy is the
front door. The pairing plugin does not know that the front door exists. It
needs the public URL.

<!-- source: install.sh:2720-2730,2747#119b7d3b -->

**Fix**

1. Write the configuration:

   ```bash
   cat > /tmp/oc-pair.json <<'JSON'
   { "plugins": { "entries": { "device-pair": {
     "enabled": true, "config": { "publicUrl": "wss://teaport.local" } } } } }
   JSON
   ```

2. Apply it, and restart the gateway:

   ```bash
   openclaw config patch --file /tmp/oc-pair.json
   openclaw gateway restart
   ```

The installer writes this configuration. The error occurs only with an older
installer.

:::note[`enabled` is necessary]
The plugin has `enabledByDefault` in its manifest. It is also a bundled plugin,
and a bundled plugin needs permission on this system. Configuration alone gives
you `plugin disabled (bundled (disabled by default)) but config is present`, and
pairing stays dead.
:::

## The phone does not pair

**Cause** The application cannot accept the certificate. teaport signs its own
certificate. A browser lets you accept a warning; an application does not.

**Fix**

1. On the phone, open `http://teaport.local/teaport-ca.crt` in the browser, and
   select **Allow**.
2. Open Settings. Select General. Select **VPN & Device Management**. Install
   the profile.
3. Open Settings. Select General. Select About. Select **Certificate Trust
   Settings**. Switch on the device's certificate. Its name starts with `Teaport`
   and the end of the device's Wi-Fi address, for example
   `Teaport ab12 Local Authority`; the pairing page names it.
4. Make a new code. Say "connect my phone" to the device, scan the code on its
   screen with the phone's camera app (not the OpenClaw app's scanner, which can't
   read it), and choose **Use the OpenClaw app**; that pairs the app with no approval
   step. Or make one on the Jetson, and scan that one in the OpenClaw app:

   ```bash
   openclaw qr
   ```

5. Approve the device on the Jetson:

   ```bash
   openclaw devices list
   openclaw devices approve REQUEST_ID
   ```

   `REQUEST_ID` is the request identifier from the list.

:::caution[Step 3 is a different step from step 2]
An installed certificate is not a trusted certificate. If you do step 2 but not
step 3, the application fails exactly as before. This is the most frequent
cause.
:::

Each code carries a token. The token stops after 10 minutes. Every `openclaw qr`
makes a new code. Do not scan a photograph of an old code.

<!-- source: install.sh:4616-4694#a844cada; install.sh:4482-4533#01140e93; install.sh:4464-4467,4482-4537#4ad6d148 -->

### The phone pairs, but it has no permissions

**Cause** The pairing used `ws://` instead of `wss://`. OpenClaw gives a
cleartext connection a limited profile. The profile permits speech only. It
does not permit operator commands.

**Fix** Pair again over `wss://`. Set `publicUrl` as in
[`openclaw qr` refuses to make a code](#openclaw-qr-refuses-to-make-a-code).

## The pairing code says expired or already used

**Cause** Each pairing code works one time, for 5 minutes at most. Opening the link
uses nothing; pressing **Open the dashboard here** or **Use the OpenClaw app** uses
the code up, even when the dashboard or the app then does not connect. The page says
**already used** when a choice was pressed before: on a second device, or on this
phone when the dashboard or the app did not connect the first time. That is most often
a phone that does not trust the device's certificate yet. The page says **expired**
when the 5 minutes passed, when the device restarted after it showed the code, or when
someone tried several wrong codes, which ends the code for safety.

**Fix** If the dashboard or the app did not connect, trust the device's certificate
first, as in [The phone does not pair](#the-phone-does-not-pair), steps 1 to 3 (the
page links the certificate). Then ask the device again, for example "connect my
phone", and scan the new code with the phone's camera app. Do not scan a photograph
of an old code.

If the page says that the connection could not start, the device could not make
the dashboard link or the app's setup code. The code is over and the screen clears. Ask
again; if it keeps failing, check the gateway with `openclaw gateway status`.

Pairing links work only through the front door, `https://teaport.local/p/...`. The
brain's own port, 7861, accepts connections only from the device itself.

### The pairing link does not open

**Cause** The front door on the device was set up before it served pairing links.
`./install.sh --only brain` updates the brain only. It does not rewrite the front
door's configuration or `brain.env`.

**Fix** Run the installer again without `--only`, as in
[Install teaport](/getting-started/installation/#install-teaport). A re-run repairs
the installation and keeps your settings. You do this one time.

<!-- source: install.sh:4714-4718#3c1e6011; install.sh:4857-4860#b1e28ef5 -->

## Phone calls go unanswered

**Cause** One of four things, and `teaport doctor` names which: the
`teaport-sip` gateway is not running; the brain's SIP front-end is not connected
to it (`TEAPORT_SIP_SOCKET` empty in `/etc/teaport/brain.env`); the gateway is
older than version 0.7.0, which this brain can't talk to; or the trunk
registration is missing, so calls from the provider never arrive.

<!-- source: cli/teaport:560-683#117c8a63 -->

**Fix**

1. Run `teaport doctor`. The `SIP` lines name the break: `teaport-sip is ...`,
   `the brain's SIP front-end is ...`, or `SIP trunk NOT registered`.
2. Run `teaport doctor --fix`. It restarts `teaport-sip`, and the brain
   reconnects to it. If the front-end was the fault, it restarts the brain. A
   restart of the brain ends a live Talk session.
3. Wait ten seconds after a gateway start, and run `teaport doctor` again: the
   registration appears in the journal within approximately ten seconds.
4. If `teaport doctor` says that the gateway and the brain speak different socket
   protocols, [install `teaport-sip`](/guides/phone-calls/#install-the-gateway) 0.7.0 or later,
   and run `teaport sip restart`.
5. If the trunk is still unregistered, check the account against
   [Set up phone calls](/guides/phone-calls/).

## The speech sounds robotic

**Cause** The engine did not load the pronunciation dictionary. It fell back to
plain `espeak-ng`, which has no word stress: short words sound too long, and the
rhythm is wrong.

<!-- source: install.sh:987#649012b4; install.sh:1497-1498#12d8444d -->

**Fix**

1. Check the dictionary:

   ```bash
   sudo journalctl -u teaport-engine | grep 'dict G2P'
   ```

   `dict G2P unavailable` means the dictionary is absent.
2. The dictionary must be `/opt/teaport/bin/g2p/kokoro_g2p.v2.dict`. Run the
   installer again to get it.
3. The installer writes `VOX_REQUIRE_DICT_G2P=1` into `/etc/teaport/engine.env`.
   An engine that supports this setting refuses to start without the dictionary.
   That is safer than a device that runs and sounds wrong.

:::caution[Older engines ignore this setting]
Engines before 1.4 do not know `VOX_REQUIRE_DICT_G2P`. On them the setting
does nothing: the engine starts, and it sounds robotic. Use the journal
command in step 1 to check.
:::

:::caution[`teaport doctor` passes without the dictionary]
`doctor` tests that `espeak-ng` exists. `espeak-ng` is the fallback, not the
dictionary. A device with correct speech and a device with robotic speech both
pass. Use the journal command in step 1.
:::

## The Mandarin voices have no tones

**Cause** From engine 1.7, the Mandarin voices (the `zf_` and `zm_` voices)
read Chinese through the Mandarin dictionary,
`/opt/teaport/bin/g2p/kokoro_zh.v1.dict`. Without it, the engine falls back to
`espeak-ng`, whose tones the voice model can't read, so the Mandarin voices
speak without tones. The other voices are not affected. The installer's checks
report `running WITHOUT the Mandarin dict`.

<!-- source: install.sh:1715-1720#5b5b2217; install.sh:5610-5613#3dd0b60f -->

**Fix**

1. Check the dictionary:

   ```bash
   sudo journalctl -u teaport-engine | grep 'Mandarin G2P'
   ```

   `Mandarin G2P unavailable` means the dictionary is absent or damaged.
2. Run the installer again to get it.

:::note[Engines before 1.7 have no Mandarin dictionary]
Engine 1.6 and earlier read Mandarin through `espeak-ng` and print no
`Mandarin G2P` line. This section applies from engine 1.7.
:::

## The engine stops at startup: `refusing to serve without the watermark`

**Cause** From engine 1.7, the engine puts an imperceptible AI watermark into
everything it says. It reads the watermark weights from
`/opt/teaport/bin/watermark/perth_implicit.v2.bin`. The installer writes
`VOX_REQUIRE_WATERMARK=1` into `/etc/teaport/engine.env`, so an engine that
can't load the watermark stops instead of speaking without it. It also stops
when `engine.env` sets `VOX_TTS_WATERMARK=0`. If `engine.env` sets
`VOX_REQUIRE_WATERMARK=0` instead, the engine starts and speaks without the
watermark, and the installer's checks report `running WITHOUT the AI
watermark`.

<!-- source: install.sh:1555-1557,4416-4420,5617-5619,1725-1727#41f37ed9 -->

**Fix**

1. Check the engine's journal:

   ```bash
   sudo journalctl -u teaport-engine | grep -E 'AI watermark|refusing to serve'
   ```

   `AI watermark unavailable` means the weights file is absent or damaged.
   `AI watermark off` means `engine.env` sets `VOX_TTS_WATERMARK=0`.
2. If the weights file is absent or damaged, run the installer again to get it.
3. If `engine.env` sets `VOX_TTS_WATERMARK=0`, remove that line, and then
   restart the engine:

   ```bash
   sudo systemctl restart teaport-engine
   ```

:::note[Engines before 1.7 have no watermark]
Engine 1.6 and earlier have no watermark and ignore `VOX_REQUIRE_WATERMARK`.
This section applies from engine 1.7, the published engine.
:::

## The engine doesn't start: no valid license key

**Cause** The engine checks its license key, `/etc/teaport/license.json`, at
startup. When `VOX_LICENSE_MODE=on` is in `/etc/teaport/engine.env`, an engine
without a valid key refuses to start and exits with status 78, and
`teaport-engine.service` doesn't retry it. Under the default, `warn`, the engine
runs anyway and says in its journal that it has no valid key. The engine also
reads any value other than `off`, `warn`, or `on` as `on`.

<!-- source: systemd/teaport-engine.service.in:23-27#02f1867c; cli/teaport:515-558#84efe243 -->

**Fix**

1. Run `teaport doctor`. Its license key check names the reason the engine
   gives, such as no license file or a key for another device, the device ID,
   and a `VOX_LICENSE_MODE` that isn't one of the three values.
2. To get a key, run the installer for the key alone:

   ```bash
   ./install.sh --only license
   ```

   With a key that Teaspoon AI sent you, add `--license-file` and the file's
   path. The installer says what the license server answered.
3. Start the engine:

   ```bash
   sudo systemctl restart teaport-engine
   ```

<!-- source: install.sh:5890-5900#f16ef6c7; brain/teaport_brain/license_key.py:802-849#9b57e143 -->

## The installer can't get a license key

**Cause** After the engine download, the installer asks the license server for
the engine license key and says what the server answered. Each of these
answers leaves the device without a new key, and the installer goes on:

- The license server can't issue license keys yet. The device asks again every
  day.
- The server refuses the key, for example because personal keys are already on
  three other devices for your email address, because the acceptance or the
  key was revoked, or because a key under a Teaspoon AI license comes from
  Teaspoon AI. The installer prints the server's reason and its licensing
  contact.
- The engine license changed after you accepted it.
- The engine refuses the new key, for example one signed with a key that this engine release
  doesn't trust yet. The device keeps the key it holds, which the engine accepts.

Under the engine's default, `warn`, the engine runs without a key.

<!-- source: brain/teaport_brain/license_key.py:51-60#6c3c9f91; install.sh:887-899#ac908f9c -->

**Fix** For a refused key, write to the licensing contact that the installer
printed. For a changed license, run `install.sh --only engine` in a terminal
and accept the license. `teaport status` shows the last answer under the
`license key` line.

<!-- source: cli/teaport:350-382#1b030b6f -->

### `the license server issued this box's appliance key without its link secret`

**Cause** On a device that Teaspoon AI installs, the license server returns
the device's key with a link secret the first time, and the device keeps the
secret to link the key to its owner later. When the key comes without it, the
installer stops: the device could never be linked to its owner, and it isn't
ready to ship. Nothing is written.

<!-- source: brain/teaport_brain/license_key.py:746-760#8e39c30b; install.sh:891#84c3beeb -->

**Fix** Provision the device again with a new factory record. Don't ship it.

## Speech recognition is slow

**Cause** The engine has three kernels and picked a slow one, because the model
file on the disk is not the one the manifest describes.

**Fix**

1. Check which kernel the engine chose:

   ```bash
   sudo journalctl -u teaport-engine | grep -i marlin
   ```

   The output must contain:

   ```text
   Detected Marlin INT4 model (single-file format)
   ```

2. Any other message means a slow kernel. Compare the model file against the
   manifest:

   ```bash
   sha256sum /opt/teaport/models/voxtral/consolidated.safetensors
   grep -A2 '"voxtral"' /opt/teaport/manifest.json
   ```

3. If the values differ, delete the model, and run the installer again:

   ```bash
   sudo rm -f /opt/teaport/models/voxtral/consolidated.safetensors
   bash <(curl -fsSL https://get.teaspoon.tech/teaport)
   ```

:::caution[`teaport doctor` passes on the slow kernel]
`doctor` tests that the model file exists. It does not test which kernel the
engine chose. Use the journal command in step 1.
:::

## The first sentence fails

**Cause** The model name is wrong for the endpoint. OpenRouter needs the
supplier and the model; other services need the model alone. The brain can also
miss the endpoint or the key.

| Endpoint | Model name |
|---|---|
| OpenRouter | `openai/gpt-oss-120b` |
| Groq | `gpt-oss-120b` |
| Cerebras | `gpt-oss-120b` |

**Fix**

1. Correct `LLM_MODEL` in `/etc/teaport/brain.env`.
2. To apply the change, restart the brain:

   ```bash
   sudo systemctl restart teaport-brain
   ```

3. Run `teaport doctor`. It prints `LLM_BASE_URL unset in
   /etc/teaport/brain.env` when the endpoint is missing, and
   `no LLM key - set LLM_API_KEY or write ~/.config/teaport/llm_key` when the
   key is missing.

The installer's model question offers the name the endpoint takes:
`openai/gpt-oss-120b` for OpenRouter, `gpt-oss-120b` for any other endpoint. A
model you type yourself is written as you typed it.

<!-- source: install.sh:4073-4103,4130-4136#aa77a67d; install.sh:4150-4153#cefd034b -->

A re-run that names an endpoint and no model keeps the model the device has while
the endpoint takes the same kind of name, and writes the new endpoint's name when it
moves between OpenRouter and any other endpoint. A move between two other endpoints,
Groq and Cerebras for example, keeps a model you chose yourself; if the new endpoint
doesn't serve that name, give the model too, at the prompt or in `TEAPORT_LLM_MODEL`.

<!-- source: install.sh:4140-4148#b3851890 -->

## teaport says it can't answer questions yet

**Cause** No model is configured: `LLM_BASE_URL` is not set, or there is no key in
`LLM_API_KEY` or `~/.config/teaport/llm_key`. teaport still listens, and spoken
Wi-Fi setup still works. Anything else you say gets one fixed line, at most once in
`TEAPORT_LLM_ERROR_SPEECH_DEBOUNCE` seconds. The greeting says it too. On the room microphone
without wake words, the device greets the room when it starts, maybe to nobody, so the
first thing you say there hears the line again, even right after that greeting. Which line it says depends on where you talk to it:

<!-- source: brain/teaport_brain/llm_error_speaker.py:89-99#0a81755c -->


- On the room microphone, while teaport is offline and spoken Wi-Fi setup is on:
  "I can't answer questions until I'm set up. Say "set up Wi-Fi" to get me online."
  Saying "set up Wi-Fi" then starts setup mode, online or not.
- Where "open my settings" works (the room microphone or a Talk conversation, on a
  device with a front door), the line says that the account it uses for its answers
  is not set up, and to say "open my settings" to set it up.
- Anywhere else, the line says that the account it uses for its answers is not set
  up.
- A phone caller hears a short line that teaport can't take calls now, and then the
  call ends. A caller never hears setup instructions.

<!-- source: brain/teaport_brain/llm_error_speaker.py:189-202#aeaad70d -->

**Fix**

1. Run `teaport status`. The `answers (brain)` line reads `not set up`, with what is
   missing: `no endpoint address`, `the endpoint address isn't valid`, or `no key`.
   `teaport doctor` reports the same line as a failure.
2. If only the key is missing, say "open my settings" and paste the key on your
   phone, as [Open the settings from your phone](/guides/configuration/#open-the-settings-from-your-phone)
   shows, type it on the setup page in setup mode, or run `teaport key set` on the
   device. Otherwise enter the endpoint and the key on the configuration page, or follow
   [The first sentence fails](#the-first-sentence-fails).
3. Talk to teaport again. teaport reads the key for each conversation. A
   conversation that was already open says that teaport is ready, and ends: on the
   room microphone the next conversation starts at once and listens, so ask again; in
   a Talk client, start a new conversation.

<!-- source: cli/teaport:96-103#b8312c4d -->

## teaport says the account it uses for answers needs attention

**Cause** The model provider refused the key, or the key has no allowance left.
For example, a key that reached its spending limit. When the account itself has
run out of credit, teaport says that instead: see
[teaport says its AI account has run out of credit](#teaport-says-its-ai-account-has-run-out-of-credit).
Every request fails until you change the key or the account, so asking again
does not help. teaport says this once, and on later failed turns it says that
it still can't answer. In the room and in Talk, on a device whose settings site is
set up, it also tells you to say "open my settings" to fix it. On a phone call it only says that the account can be fixed on
its configuration page. For other failures, such as a provider that is busy or slow,
teaport says "Sorry, I couldn't get an answer just then" instead, and those
failures usually pass.

<!-- source: brain/teaport_brain/llm_error_speaker.py:147-167#f77d34f2 -->

**Fix**

1. Run `teaport status`. The `answers (brain)` line shows when the refusals
   started, when the last one happened, and the provider's reason, for example
   `refused since 02:56, last at 03:10, 4 time(s) (Key limit exceeded (total
   limit))`. `teaport doctor` reports the same line as a failure. The line stays
   until the provider accepts a request, even after you fix the key.
2. Check the account on the provider's site: its credit, and the limit of the
   key.
3. If the key changed, enter the new key in `LLM_API_KEY` on the configuration
   page, or run `teaport key set` on the device.
4. Ask teaport something. The `answers (brain)` line reads `working` after the
   provider accepts a request.

<!-- source: cli/teaport:69-122#2518b0e2 -->

## teaport says its AI account has run out of credit

**Cause** The model provider refused the request because the account behind the
key has no credit left. OpenRouter answers with HTTP 402, for example "Insufficient
credits" or "This request would exceed your available credits". Every request
fails until credit is added, so asking again does not help. The first time,
teaport says "Sorry, I can't answer: my AI account has run out of credit." When the account is on
OpenRouter, it adds that credit can be added on OpenRouter's website. In the room and in Talk,
on a device whose settings site is set up, it also tells you to say "open my
settings" for help. On later failed turns it says that it still can't answer because
the account is out of credit. A request OpenClaw runs for teaport fails the same way,
and teaport tells you that the AI account has run out of credit.

On the device's included trial credit, teaport says instead that its trial credit has
run out, and asks you to connect your own account.

<!-- source: brain/teaport_brain/llm_error_speaker.py:171-187#83953e0c; brain/teaport_brain/llm_error_speaker.py:476-481#6694ea6f; brain/teaport_brain/owed.py:447-453#d2fd4910 -->

**Fix**

1. Run `teaport status`. The `answers (brain)` line reads `out of credit since
   ...`, with the provider's reason. `teaport doctor` reports the same line as a
   failure. The AI account step on the configuration page shows that the account ran out of
   credit.
2. Add credit to the account. On OpenRouter, that is
   [openrouter.ai/settings/credits](https://openrouter.ai/settings/credits).
3. Ask teaport something. The `answers (brain)` line reads `working`, and the
   note on the configuration page goes away, after the provider accepts a request.

<!-- source: cli/teaport:104-107#5e2e8c16; brain/teaport_brain/config_ui.py:943-949#b2285852 -->

## teaport says it can't search the web right now

**Cause** The search ran, and the search provider failed. teaport tells you that it
can't search at the moment, not that nothing was found. It does not try again by itself. Common causes:

- OpenClaw has no search provider, or its plugin is not loaded.
- OpenClaw's key file, `~/.config/teaport/openclaw-openrouter-key`, holds the placeholder `teaport-openrouter-not-shared`, because the brain does not use OpenRouter or has no key yet. See [One key for OpenClaw too](/guides/configuration/#one-key-for-openclaw-too).
- The OpenRouter account does not allow the Perplexity provider.
- The account behind the key is out of credit.
- The provider blocks the device's network. DuckDuckGo, which needs no key, does this on some networks.

<!-- source: brain/teaport_brain/tools.py:508-517#b330f880 -->

**Fix**

1. Run `openclaw plugins list` and check that `perplexity` is `enabled`.
2. Run `openclaw config get tools.web.search.provider`. It reads `perplexity` on a
   device that the installer set up. If it reads nothing, run the installer again.
3. In your OpenRouter account's settings, check the allowed providers. If the list
   is limited, add Perplexity.
4. After you install a search plugin by hand, restart the gateway with
   `openclaw gateway restart`. A running gateway does not load a new plugin.
5. If you saved a new OpenRouter key and search still fails, run `teaport status`.
   While `OpenClaw key` says that OpenClaw has not read the new key yet, the brain
   tries `openclaw secrets reload` again while nobody is talking, and after the last
   try restarts the gateway itself. To do it now, run `openclaw secrets reload`.
6. To see what failed, run `journalctl -u teaport-brain | grep "failed in an ok envelope"`.
   Each failed search logs the provider and the HTTP status, at the brain's default
   log level. `http=-` means that the provider sent no status, for example when it
   is blocked or has no key.

<!-- source: install.sh:3657-3733#f6418942; brain/teaport_brain/agent_key.py:228-264#3b265dc1; brain/teaport_brain/agent_key.py:297-346#51fe85bd; brain/teaport_brain/openclaw_client.py:222-226#410cd2d9 -->

## The gateway does not start: required secrets are unavailable

`openclaw gateway status --deep` or the gateway's log says:

```text
Gateway failed to start: Startup failed: required secrets are unavailable.
```

**Cause** The gateway reads its own token from `~/.config/teaport/openclaw_token`
when it starts, and the file is missing or empty. Without its token the gateway
does not start, so Talk, the agent and memory recall are all down. An empty
`~/.config/teaport/openclaw-openrouter-key` stops it the same way; the brain never
writes it empty, and saving the key again on the configuration page writes it again.

**Fix**

Run the installer again, as the user that runs OpenClaw. It writes the file with
a new token and starts the gateway. Phones and browsers then sign in again with
the new token: open the address that the installer prints at the end, with
`#token=`.

<!-- source: brain/teaport_brain/config_schema.toml:1282-1286#6ce42e5f; install.sh:2754-2756#e763059e -->

Don't write the file by hand with a new token while the brain runs: the brain
reads the file right away, and the gateway only when it starts.

## teaport does not remember anything

**Cause** The brain calls the gateway for memory, and it lacks the gateway's own
token. It then skips the memory tools, and logs
`no gateway token; skipping tool`.

<!-- source: brain/teaport_brain/openclaw_client.py:187#d3cc622a; install.sh:2758-2760,3176,3240#a775366c -->

**Fix**

1. Check the token file, and the brain log:

   ```bash
   ls -l ~/.config/teaport/openclaw_token
   teaport logs brain | grep -i 'gateway token'
   ```

2. `no gateway token; skipping tool 'memory_search'` means the file is absent.
   The gateway reads its own token from the same file, so it does not start
   either; see [The gateway does not start: required secrets are
   unavailable](#the-gateway-does-not-start-required-secrets-are-unavailable).

:::note[teaport uses three different secrets]
Do not confuse them.

| Secret | Purpose | Location |
|---|---|---|
| `GATEWAY_TOKEN` | the agent connects to the brain's `/talk` | `/etc/teaport/brain.env` |
| `openclaw_token` | the brain calls the gateway for memory and tools; the gateway reads its own token from it | `~/.config/teaport/openclaw_token` |
| `llm_key` | the brain calls your large language model (LLM) | `~/.config/teaport/llm_key` |
:::

## teaport stops speaking in the middle of a reply

**Cause** A fault in the engine. The engine keeps two audio slots, and releases
a slot only after it finishes the abandoned sentence. That takes approximately
1.5 seconds. Two interruptions within that time use both slots, and the next
sentence gets no slot.

**Fix** Leave approximately two seconds between interruptions.

:::caution[The correction is not in the published engine yet]
The correction exists. The engine that `teaport update` installs today does not
carry it.
:::

## teaport does not answer quiet speech

**Cause** Speech recognition returns an empty result for quiet audio. It does
not report a fault.

**Fix** Speak closer to the microphone. Raise the input level of the browser
device.

Tests confirm it: 16% of a standard test set peaks below −30 dBFS, and
24 of 2600 files returned an empty result.

## You can't sign in to the device

### There is no login yet

**Cause** A device that ships ready to set up has no login until you create one. On a
Teaspoon AI device, the service account, the user the brain runs as, has no password
and no SSH key, so nobody can sign in before then. A device that you installed yourself
has the login of the user you installed it as, and never offers this step.

<!-- source: brain/teaport_brain/login_apply.py:361-370#5640328f; brain/teaport_brain/static/config.html:913#4105a4f1 -->

**Fix**

1. Say "open my settings" at the device, and open the settings on your phone. While no
   login exists, a **Create your login** card is at the top.
2. Create the login there, as
   [Create your login in the settings](/guides/configuration/#create-your-login-in-the-settings)
   shows. In setup mode, the setup page offers the same step, as
   [Create your login](/guides/wifi-setup/#create-your-login) shows.
3. Sign in as `teaport`, with SSH or at the device itself.

If neither the settings nor the setup page shows the step, one of these is true:

- A login already exists. Sign in as `teaport`, or see
  [The device already has a login](#the-device-already-has-a-login).
- The helper that creates the login isn't installed or can't run, for example because
  its `sudo` rule is missing from `/etc/sudoers.d/teaport-config`. The pages then show no
  step rather than one that can't work. Installing the brain package again writes the
  rule; see [Update teaport](/guides/updating/). On a Teaspoon AI device without a login,
  ask the seller of the device.
- A group named `teaport`, or a home folder `/home/teaport`, exists without the
  account, for example after the account was removed by hand. The login's account can't
  be made over it, so the helper refuses, and the pages show no step. The device then
  needs a reflash, as
  [The device already has a login](#the-device-already-has-a-login) describes, or the
  seller of the device can do it.

<!-- source: brain/teaport_brain/login_apply.py:361-370#5640328f -->

<!-- source: brain/teaport_brain/owner_login.py:140-144#3acb30a5; packaging/deb/sudoers-sync:33#89c77aa8; packaging/deb/sudoers-sync:106#d4ce799b -->

### The device already has a login

**Cause** The device creates its login one time only. Someone created it before you,
on the setup page or in the settings, or a `teaport` account is there that the device
doesn't recognize as an unfinished one of its own: one with a password already set, or
with SSH keys in its home folder. For as long as the device has no login, not only
until it is set up, software running on the device, such as a compromised agent, could
create it first. The setup page and the settings run as that same service account, so
software that was compromised before you typed your password could also have read it.

<!-- source: brain/teaport_brain/login_apply.py:44-51#01fb9b96; brain/teaport_brain/login_apply.py:376-383#c7e4a1ad -->

**Fix**

- If you created the login, sign in as `teaport` with the password you chose.
- If a try to create it stopped partway, for example because the device restarted, the
  next try usually finishes it. If the device still says that it already has a login, or
  the step never comes back, the device can't finish that try by itself: reflash it and
  install teaport again, as
  [Prepare the Jetson](/getting-started/prepare-the-jetson/) and
  [Install teaport](/getting-started/installation/) describe, or ask the seller of the
  device to do it.
- If you didn't create it, you can't know who did or what they changed. Don't keep
  private data on the device. Reflash it and install teaport again, as
  [Prepare the Jetson](/getting-started/prepare-the-jetson/) and
  [Install teaport](/getting-started/installation/) describe, or ask the seller of the
  device to do it.

### You forgot the login's password

**Cause** The **Your login** card in the settings changes the password only when you type the current one, so that nobody who reaches the settings can take over the login.

<!-- source: brain/teaport_brain/login_apply.py:398-419#7ddc2ad9 -->

**Fix**

- If you saved the password in a password manager, look for it under the device's name, for example `teaport.local`, or under the username `teaport`.
- If you can't find it, [reset the device to its factory state](/guides/factory-reset/). The reset erases everything on the device, and you then set it up again.

### Reset the device to its factory state

**Cause** You forgot the login's password, or the device is in a state you can't repair.

**Fix** Reset the device to its factory state, at the device itself, with a USB keyboard and a display. The reset erases everything on the device, and you then set it up again. The steps are in [Reset the device to its factory state](/guides/factory-reset/).

### Sign in at the device itself

**Cause** The device is not on your network, or SSH does not answer, so you can't reach
it from a computer.

**Fix**

1. Connect a USB keyboard and a display to the device. The device starts to a text
   console, with a sign-in prompt. On a Teaspoon AI device, the display first offers a
   factory reset for 10 seconds: don't press any key until the sign-in prompt appears.
2. Sign in as `teaport` with your login's password. On a device you installed yourself,
   sign in as the user you installed teaport as.
3. Run `teaport status` to see what is wrong. Administrator commands, such as
   `sudo systemctl restart teaport-brain`, ask for the same password.

<!-- source: brain/teaport_brain/login_apply.py:98-101#d31172cc; brain/teaport_brain/login_apply.py:309-313#57a7a7ce -->

## Where the logs are

| Command | Contents |
|---|---|
| `teaport logs brain` | the conversation, the LLM, the tools |
| `teaport logs engine` | model loading, kernel choice, the dictionary |
| `journalctl --user -u openclaw-gateway` | pairing, browser connections, authentication |
| `sudo journalctl -u caddy` | the front door and the certificate |
| `sudo journalctl -u avahi-daemon` | the `teaport.local` name |

Add `-f` to follow a log. Add `-n 200` to see more lines.

The gateway also writes a file. `openclaw gateway status` prints its path. The
path changes each day:

```text
File logs: /tmp/openclaw/openclaw-2026-08-07.log
```

:::note
`openclaw gateway` has no `logs` command. Its commands are `install`, `start`,
`stop`, `restart`, and `status`.
:::

## Related

- [Installation](/getting-started/installation/)
- [Configuration](/guides/configuration/)
- [Set up phone calls](/guides/phone-calls/)
- [Use a microphone on the device](/guides/local-audio/)
- [teaport CLI reference](/reference/cli/)
