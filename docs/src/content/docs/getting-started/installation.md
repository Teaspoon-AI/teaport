---
title: Install teaport
description: Install teaport on a Jetson Orin Nano (8 GB).
---

This page walks you through installing teaport on a Jetson Orin Nano Dev Kit (8 GB). When you finish, the device answers you from the browser of a phone or a laptop. Allow 30 to 45 minutes. Downloading the engine and its models, about 15 GB, takes most of that time.

## Before you begin

- A **Jetson Orin Nano, NX, or AGX**, flashed with **JetPack 7.2**. JetPack 7.2 ships Linux for Tegra (L4T) R39.2 with CUDA 13.2; the installer accepts L4T R38 or R39. The Orin Nano with 8 GB of memory is the reference device.
- SSH access or a screen, and a home network.
- An **agent**: OpenClaw on the device, or NemoClaw, which is NVIDIA's OpenClaw package. The agent gives you the browser interface, the Talk session, and the tools. You can skip the agent, but then nothing can talk to the device. See [Install an agent](#install-an-agent).
- Your own **large language model (LLM)**. Use a cloud key from OpenRouter, the installer's default; for `gpt-oss-120b`, the installer has OpenRouter send requests to BaseTen first. Other OpenAI-compatible endpoints work too; see [Set up the language model](/guides/configuration/#set-up-the-language-model).
- A **phone or laptop with a browser** on the same network. Its microphone and speaker carry the audio. Nothing to plug in: the device is already powered and on the network.
- About **15 GB** of free disk space for the engine and its models. The installer warns when it finds less.

<!-- source: install.sh:932-938,943-949,963-964,4108-4148#e7a81f24; install.sh:4073,4090-4095#2f60885b -->

## Install JetPack 7.2

This step is necessary. The engine ships for JetPack 7.2 on L4T R38 or R39 with CUDA 13. On any other release, the installer stops.

<!-- source: install.sh:932-938,943-949,1492-1494#9a803670 -->

Use NVIDIA SDK Manager or the Jetson Linux flashing tools, and follow NVIDIA's flashing guide. Teaspoon AI does not host a copy of JetPack. Do not use the JetPack 7.2 ISO: NVIDIA records a known problem where the ISO does not make the 25 W and MAXN SUPER power modes available.

## Prepare the Jetson

Set the power mode and the swap file, and stop the desktop. See
[Prepare the Jetson](/getting-started/prepare-the-jetson/). This step is optional but
recommended.

## Install an agent

Choose **one** of the two agents. If both are present, the installer uses NemoClaw.

<!-- source: install.sh:2449-2451#5ef59d03 -->

### Option A — OpenClaw on the device

The installer can install OpenClaw for you. Add `--install-agent` when you
[install teaport](#install-teaport):

```bash
./install.sh --install-agent
```

On a device with no agent, the installer then installs Node.js 24 from NodeSource and the
OpenClaw release this teaport release is tested with, 2026.10.5. A Node.js that OpenClaw
runs on stays: 24.16 or later in 24, or 26.1 or later. It sets up OpenClaw for
your user with OpenClaw's own unattended setup, and continues as if you had installed
OpenClaw yourself. OpenClaw gets no key of its own at this step: it reads the key you save
during setup from a file the brain writes. A device that already has an agent keeps it. The setting
`TEAPORT_INSTALL_AGENT=openclaw` does the same as the option.

When the installer sets up OpenClaw itself, it also sets `OPENCLAW_AGENT_ID=main`, the agent that OpenClaw's setup makes. An agent you add to OpenClaw later doesn't change which agent the device talks to. To point the device at another agent, change the setting.

<!-- source: install.sh:4866#d9cea38b -->

<!-- source: install.sh:182,194,2490-2497#4fd8625e; install.sh:2595#a6f97eca; install.sh:2511#56ffc0a3 -->

To install OpenClaw yourself instead, read the rest of this section. OpenClaw runs on
Node.js. JetPack 7.2 does not include Node.js. Install Node.js 24.16 or later and the OpenClaw release
this teaport release is tested with, 2026.10.5:

```bash
curl -fsSL https://deb.nodesource.com/setup_24.x | sudo -E bash -
sudo apt-get install -y nodejs
sudo npm install -g openclaw@2026.10.5 --allow-scripts=openclaw,@google/genai,esbuild,koffi,protobufjs
```

The npm that comes with Node.js 24 runs a package's install scripts only when
`--allow-scripts` names the package. Without the option, OpenClaw installs without its
bundled plugins.

The installer warns when the OpenClaw on the device is another release.

<!-- source: manifest/stable.json:87-88#3c72090e; install.sh:2654-2679#c117c11e -->

Give OpenClaw a minimal configuration and start its gateway:

```bash
cat > /tmp/oc-init.json <<'JSON'
{ "gateway": { "mode": "local", "bind": "loopback", "port": 18789 } }
JSON
openclaw config patch --file /tmp/oc-init.json
openclaw gateway install
```

:::caution[Do not run `gateway start` after `gateway install`]
`openclaw gateway install` installs the service **and starts it**. If you then run
`openclaw gateway start`, OpenClaw restarts the service. This stops the first process while
it migrates its database, and the process keeps its lock for about five minutes. The
gateway then restarts in a loop and refuses every connection.

If this happens: run `openclaw gateway stop`, wait five minutes, then run
`openclaw gateway start` once.
:::

Check the gateway:

```bash
openclaw gateway status
```

The line `Runtime:` must say `running`, and `Connectivity probe:` must say `ok`. The gateway listens on `127.0.0.1:18789`; the installer fronts it with Caddy.

<!-- source: install.sh:3907,4160#9ad55e01 -->

### Option B — NemoClaw

NemoClaw is NVIDIA's installer. It runs OpenClaw inside a container. Run it in your own terminal and give your own consent:

```bash
bash <(curl -fsSL https://www.nvidia.com/nemoclaw.sh)
```

Run NemoClaw as your own user. Do not use `sudo`. The installer looks for `~/.nemoclaw/sandboxes.json` in your home folder. If NemoClaw installs into another user's home folder, the installer does not find it.

<!-- source: install.sh:2453-2460#ef800633 -->

You can skip both. The installer then finishes in voice-only mode. To add an agent later, run the installer again with `--install-agent`, or install NemoClaw and run the installer again.

<!-- source: install.sh:3753-3761#a2e03485 -->

## Install teaport

On the Jetson, run:

```bash
bash <(curl -fsSL https://get.teaspoon.tech/teaport)
```

The address serves a small bootstrap script. The bootstrap carries the public keys that
sign teaport releases. It downloads the release manifest and its signature, checks the
signature with those keys, and clones the teaport repository at the release tag that the
manifest names, checking that the tag and the clone are at the commit the manifest names.
Then it runs the installer from that checkout. The installer downloads the engine and the
models that the manifest names, and checks each against the checksum in the manifest. When
one of its own checks fails, the bootstrap stops and runs nothing it downloaded.

<!-- source: install-bootstrap.sh:12-24#e5bfa566; install-bootstrap.sh:118-192#1fa1c5b2 -->

This command trusts the download server for one thing: the bootstrap script itself, which
arrives over HTTPS and runs as it is. From there on, it trusts only the release keys that
the script carries. To check the script before you run it, use the next section.

### Check the installer before you run it

This path trusts the two public keys on this page. The page is built from the teaport
repository, so step 3 compares the keys with fingerprints published apart from it; after
that comparison, the path trusts only the keys.

1. Download the bootstrap and its signature:

   ```bash
   curl -fsSLo teaport https://get.teaspoon.tech/teaport
   curl -fsSLo teaport.sig https://get.teaspoon.tech/teaport.sig
   ```

2. Save the release keys, the main key and the backup key, to a file:

   ```bash
   cat > teaport-signers <<'EOF'
   release-main namespaces="teaport-manifest,teaport-bootstrap" ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAILUlqQfwjEurrD+gG0X4Sr4sGtphQ0ZsyxAvsA7V5NCg
   release-backup namespaces="teaport-manifest,teaport-bootstrap" ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIHiLJ/TxdvljEAHDJLR9kE6MYzMrcesNV/lshL6ssDCu
   EOF
   ```

   <!-- source: manifest/allowed_signers:10-13#42af18ed -->

3. Compare the keys' fingerprints with the ones published at [https://www.teaspoon.tech/release-keys/](https://www.teaspoon.tech/release-keys/):

   ```bash
   cut -d' ' -f3,4 teaport-signers | ssh-keygen -lf -
   ```

   Each line it prints starts with `256 SHA256:`. If either fingerprint differs from the
   published one, stop: don't run the script.

4. Check the signature:

   ```bash
   ssh-keygen -Y verify -f teaport-signers -n teaport-bootstrap \
     -I "$(ssh-keygen -Y find-principals -f teaport-signers -s teaport.sig)" \
     -s teaport.sig < teaport
   ```

   The command prints `Good "teaport-bootstrap" signature for release-main`, or for
   `release-backup`. If it prints anything else, don't run the script.

5. Run the script you checked:

   ```bash
   bash teaport
   ```

<!-- source: install-bootstrap.sh:21-24#afc5fdd7; .github/workflows/publish.yml:286-288#226580e7 -->

### The installer's questions

The installer asks you:

1. **The engine license.** Press Enter to read it, then type `accept`. The installer
   then asks your email address, and whether the engine is for your personal
   use or under a Teaspoon AI license, and records your acceptance with Teaspoon AI. The
   engine and its models download only after that.
2. **Your LLM endpoint, model, and API key.** The endpoint question offers OpenRouter,
   `https://openrouter.ai/api/v1`, as the default. The model question then offers the
   name that endpoint takes: `openai/gpt-oss-120b` for OpenRouter, `gpt-oss-120b` for
   any other endpoint, such as Groq or Cerebras.
3. **Your Discord server and user IDs, and the bot token.** The installer asks these only
   when you add the experimental Discord bridge, with `TEAPORT_ENABLE_BRIDGE=1` or a bot token.

<!-- source: install.sh:109-112,172-174,599-622,820-830,4073-4103,4126-4148#4a83d009; install.sh:5031-5052#7388edd3 -->

:::caution[OpenRouter needs the full model name]
OpenRouter names a model with its maker, `openai/gpt-oss-120b`. The bare `gpt-oss-120b`
works with Groq and with Cerebras but not with OpenRouter: with it, the installation
completes and then fails at the first sentence you speak. Accept the model question's
default, or type the full name.
:::

For `gpt-oss-120b`, OpenRouter routed to BaseTen is the steadier choice; on Groq and Cerebras the model sometimes breaks down in the middle of a reply, most often after it uses a tool. With OpenRouter and that model, the installer routes it to BaseTen first, then Groq, and never Cerebras. [Set up the language model](/guides/configuration/#set-up-the-language-model) shows the setting.

<!-- source: brain/teaport_brain/config_schema.toml:302-309#6340934a -->

Every question has an environment variable, so you can also run the installer unattended:
`TEAPORT_ACCEPT_EULA=<version>` with `TEAPORT_EMAIL` accepts the license,
naming the version the license names, and `TEAPORT_LLM_BASE_URL`, `TEAPORT_LLM_MODEL`,
and `TEAPORT_LLM_API_KEY` preset the LLM answers. On a terminal, set
`TEAPORT_LLM_BASE_URL` with the other two: without it, the installer still asks for the
endpoint and the key. The flags and variables are in
[Installer reference](/reference/installer/).

<!-- source: install.sh:109-112,172-174,4108-4111#1f7afc52; install.sh:4128-4138#8947abed -->

You can run the installer again at any time. A re-run repairs the existing installation; it
does not create a second one. It keeps settings that you added to `/etc/teaport/brain.env`
yourself.

<!-- source: install.sh:5,163,4235,4260-4287#49c391aa -->

The installer does these tasks:

- It downloads the engine, release 1.7.1, with its models and the pronunciation dictionary
  into `/opt/teaport`.
- It installs the brain: the `teaport-brain` package, which carries the Python 3.12 environment, the `teaport` command, and the helpers that run as root.
- It installs the plugin into your agent and connects the agent to the brain.
- With OpenClaw on the device, it adds the teaport documentation to OpenClaw's memory
  wiki, so that you can ask your agent how to set up or fix teaport.
- It installs the Caddy reverse proxy and Avahi, and serves the browser page at
  `https://teaport.local`. If another device on the network already uses that name,
  the installer names this one `teaport-ab12.local` instead, where `ab12` is the end of
  its Wi-Fi address, the same name as its Wi-Fi setup network.
- It starts the services and checks the installation.

<!-- source: install.sh:162,984,2295,4002,4016,5581,5981,5987,4165,4748#50e075ca; manifest/stable.json:13-29#c936d678 -->
<!-- source: install.sh:4433-4444,4482-4533#8a545f5c; install.sh:4437-4448,4464-4467,4482-4537#b3f0a18e -->

## Optional components

teaport has three optional components. The installer sets up none of them by default:

- **Phone calls (experimental).** teaport can take calls on a phone line over SIP (Session Initiation
  Protocol). Phone calls are off by default; `teaport sip configure` turns them on. Anyone
  who calls can use your agent's tools and memory. See
  [Set up phone calls](/guides/phone-calls/).
- **The Discord bridge (experimental).** The bridge joins a Discord voice channel and follows one user
  into the conversation. Turn it on with `TEAPORT_ENABLE_BRIDGE=1` when you install. See
  [Set up the Discord bridge](/guides/discord-bridge/).
- **A microphone on the device.** A ReSpeaker XVF3800 microphone array on the Jetson hears
  and speaks without a phone. Turn it on with `TEAPORT_ENABLE_LOCAL_AUDIO=1`. See
  [Use a microphone on the device](/guides/local-audio/).

<!-- source: install.sh:120,123,5554#2f2e05c5; cli/teaport:625#2b50b5c9; systemd/teaport-local-audio.service.in:14#c9bc2a05 -->

## Check the installation

1. On the Jetson, run this command:

   ```bash
   teaport status
   ```

   All three services show `active`, with the engine and brain ports and the memory use.

   <!-- source: cli/teaport:5,384,2115#678e2a72 -->

2. Run the health check:

   ```bash
   teaport doctor
   ```

   The doctor checks the install root, the engine and its models, the brain, the LLM
   configuration, the services, and the ports. Every check prints `ok`, or a warning that
   says what to fix.

   <!-- source: cli/teaport:6,567-605#fc3936b3 -->

3. Optional: to confirm that speech recognition uses the fast path, read the engine's first
   messages:

   ```bash
   sudo journalctl -u teaport-engine | grep -i marlin
   ```

   You must see `Detected Marlin INT4 model (single-file format)`. Any other message means
   the engine uses a slower path.

If a check fails, see [Troubleshooting](/guides/troubleshooting/).

## Start your first conversation

The installer printed a web address at the end, similar to the following:

```text
browser: open https://teaport.local/#token=a-long-token from a LAN device (accept the one-time cert).
```

<!-- source: install.sh:5714-5715#561957fe -->

The installer prints the token only to a terminal. When its output goes anywhere else,
such as a pipe, a file or the journal of a systemd service, and the gateway uses the token
that the installer made, the installer prints the path of the token's file instead. Put the
address together as described in the following caution.

<!-- source: install.sh:5684#40982ca5 -->

Open that address on the phone or laptop. Accept the certificate warning once: the device
signs its own certificate, and the browser needs HTTPS before it allows the microphone.

:::caution[The token is necessary, and it must follow a `#`]
The gateway refuses the connection without the token. The browser shows the page, then does
nothing.

The token must follow a `#` (a fragment), not a `?`. A fragment stays in your browser. A
query goes to the server and into its logs.

If you lose the address, put it together on the Jetson from the token file:
`https://teaport.local/#token=` followed by the token in `~/.config/teaport/openclaw_token`.
On a NemoClaw device, run the sandbox command that the installer printed instead.
:::

<!-- source: install.sh:5719-5721,3176,3240#18c30a9c -->

Start a Talk session in the page and speak. The device answers through the phone or the
laptop's microphone and speaker.

## Pair another laptop or phone

You can add a browser, or the OpenClaw app on a phone, to the device without the
token or a terminal.

1. In a conversation with the device, say "add my laptop" or "connect my phone". The
   request works in the room and in a Talk session. It does not work on a phone call.
2. The device shows a QR code on its screen. Open the camera app on the laptop or the
   phone, point it at the screen, and open the link. Use the camera app even to add the
   OpenClaw app: the app's own QR scanner can't read this code.
3. The page in the browser offers two choices. Nothing is used until you press one.
   - **Open the dashboard here** opens the dashboard in this browser and pairs it.
   - **Use the OpenClaw app** shows a setup code for the app. Press **Copy code**, open
     the OpenClaw app, open **Add Gateway** from its menu (or **Settings**, then
     **Gateway**, if the app already has a gateway), paste the code, and connect. Paste
     it within a few minutes: it works one time.
4. After you choose, the screen shows **Finish on your device**. When the new device is
   connected, the screen shows **Paired**, and the device says so.
   The app gets limited access: everything except the administrator's settings.

The code stays on the screen when the conversation that asked for it ends: you can ask
from the OpenClaw app or a Talk page on the same phone, then switch to the camera to
scan it. Say "never mind" to take it down.

The code works one time, and for 5 minutes at most. If you need a new code, ask again:
the screen shows a new code, the old one stops working, and a device that is still
connecting with the old code is still recognized.
Either choice can take a few seconds to start.

The link opens over HTTPS. A phone that has not trusted the device's certificate yet
must do that first: see [The phone does not pair](/guides/troubleshooting/#the-phone-does-not-pair),
steps 1 to 3. The OpenClaw app always needs that; a browser can sometimes go past the
warning. Pressing a choice uses the code up even when the dashboard or the app then does
not connect, so after you trust the certificate, ask the device for a new code.

The certificate is named for the device, for example `Teaport ab12 Local Authority`, so
a phone that trusts two devices lists two entries you can tell apart. The page in the
browser names it and has the steps for an iPhone, Android, Windows, and a Mac. If the
installer was given your own certificate (see
[Use your own certificate](/reference/installer/#use-your-own-certificate)), there is
nothing to trust, and the page leaves the step out.

<!-- source: install.sh:4714-4718#3c1e6011 -->
<!-- source: install.sh:4482-4533#01140e93; brain/teaport_brain/pairing.py:134-137,917-920#3e75e7f4; install.sh:4464-4467,4482-4537#4ad6d148 -->

## What's next

The installation is done. From here:

- [Configure teaport](/guides/configuration/): every setting, including the LLM credentials.
- [teaport CLI reference](/reference/cli/): every `teaport` command.
- [Architecture](/reference/architecture/): how the engine, the brain, and the agent fit
  together.
