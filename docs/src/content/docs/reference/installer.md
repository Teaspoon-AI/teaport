---
title: Installer reference
description: Every flag, environment override, file, and systemd unit the teaport installer creates or manages.
---

The installer is the `install.sh` script at the root of the teaport repository. It installs the engine, the models, the brain, and the systemd units on a Jetson Orin running JetPack 7.2 with CUDA 13, as the release manifest describes. The OpenClaw plugin is optional. The installer is idempotent: rerunning it repairs the existing installation.

<!-- source: install.sh:3-7#50b8c301 -->

For a first install, follow [Install teaport](/getting-started/installation/). This page documents the installer itself.

## Two ways to run the installer

### The one-line installer

To install teaport without a checkout, run:

```bash
bash <(curl -fsSL https://get.teaspoon.tech/teaport)
```

That URL serves a bootstrap script. A piped script arrives as a single file, and the installer needs the whole repository, so the bootstrap clones the teaport repository in a temporary directory, runs `install.sh` from the clone, and removes the clone when the installer exits. What it clones is what the release keys signed:

1. The bootstrap carries the release keys, the same lines as `manifest/allowed_signers`. It downloads the channel's release manifest and its signature, and checks them with `ssh-keygen` against those keys. The manifest must name the channel.
2. From the checked manifest, it takes the repository, the release tag, and the commit (`brain.repo`, `brain.tag`, `brain.commit`). The repository must be `Teaspoon-AI/teaport`, and the tag on the server and the clone must both be at that commit.
3. It runs the clone's `install.sh` against the manifest it checked, with the signature next to it, so the installer checks it again.

When a check fails, the bootstrap stops and runs nothing it downloaded. All the checks come before it fetches the repository except two: that the fetched tag is at the commit, and that the checkout is. It needs `git`, `curl`, `ssh-keygen` (the `openssh-client` package), and `python3`; without one, it prints the `apt-get` command to run and stops. The bootstrap is signed too: [Install teaport](/getting-started/installation/#check-the-installer-before-you-run-it) shows how to check it before you run it.

<!-- source: install-bootstrap.sh:7-24#fc65da45; install-bootstrap.sh:68-76,92-192#374ac4e9 -->

These environment variables apply only to the one-line form:

| Variable | Default | Purpose |
| --- | --- | --- |
| `TEAPORT_CHANNEL` | `stable` | The release channel to install, `stable` or `beta`. |
| `TEAPORT_MANIFEST_URL` | `https://get.teaspoon.tech/manifest/CHANNEL.json` | Where the bootstrap reads the manifest and its `.sig`: a URL, a `file://` URL, or a path, such as a local mirror. The bootstrap checks it all the same. |
| `TEAPORT_REPO` | `https://github.com/` followed by the manifest's `brain.repo` | The Git URL to clone, such as a mirror. The clone must still be at the manifest's commit. |
| `TEAPORT_REF` | None | For development only: install this branch or tag as the server has it, with no release signature checked. The bootstrap prints a warning when it is set. |

<!-- source: install-bootstrap.sh:26-40#caae6919; install-bootstrap.sh:78-90#564f1778 -->

Every other argument and environment variable passes through to `install.sh` unchanged:

```bash
bash <(curl -fsSL https://get.teaspoon.tech/teaport) --dry-run
```

<!-- source: install-bootstrap.sh:34,192#3ac9a34d -->

### From a checkout

Clone the repository and run the installer from the clone:

```bash
git clone https://github.com/Teaspoon-AI/teaport.git
cd teaport
./install.sh
```

<!-- source: install-bootstrap.sh:80#845aa81a -->

The checkout is the source: the brain, the plugin, and the unit templates come from the tree the script runs in.

<!-- source: install.sh:187-188#d3312094 -->

You do not need to be root. As a regular user, the installer runs each privileged command under `sudo`; as root, it runs the command directly. Either way, `/opt/teaport` and `/var/lib/teaport` belong to root, and the installer writes there only as root. When root runs it for another user, named in `TEAPORT_USER`, that user's own part of the work, such as their secrets folder, runs as them. `teaport update` runs the installer this way.

<!-- source: install.sh:242-263,329-368#3e94d774 -->

## Command-line flags

The parser exits with status 2 on an unknown argument, a missing value, `--only` together with `--rollback`, `--install-agent` together with either, a `TEAPORT_LICENSE_MODE` other than `off`, `warn` or `on`, and a `--license-file` that isn't there or that comes with `--only brain` or a rollback. The two component flags also take an equals form, for example `--only=brain`. The component of `--only` must be `brain`, `engine` or `license`, and the component of `--rollback` must be `brain` or `engine`.

<!-- source: install.sh:191-233#e1fc8112 -->

| Flag | Argument | What it does |
| --- | --- | --- |
| (none) | None | Installs or repairs everything: the engine, the models, the brain, the systemd units, and, when the install includes it, the OpenClaw plugin. |
| `--only` | `brain` | Installs the `teaport-brain` package, the one the manifest names or the file in `TEAPORT_BRAIN_DEB`, renders the units that run brain code, restarts the brain unit, and puts the previous package back on its own if the brain does not come back. No EULA prompt, no system packages beyond the package's own dependencies, no engine download, no env rewrite. |
| `--only` | `engine` | Downloads the engine files that differ from the manifest beside the live ones and checks the models, keeps the live engine for a rollback, swaps the new files in, renders the engine unit, restarts the engine, and puts the previous engine back on its own if the engine does not come back. Adds only the keys `engine.env` lacks. No system packages, no brain build, no other unit. |
| `--only` | `license` | Asks for or renews the engine license key of the installed engine, or installs the one that `--license-file` names. No manifest, no download, no restart: the engine reads a new key at its next connection. See [The engine license key](#the-engine-license-key). |
| `--rollback` | `brain` | Installs the newest other brain package kept in `/var/cache/teaport`, with the `teaport` command and root helpers that come in it, and keeps the package it replaces. |
| `--rollback` | `engine` | Puts the newest kept engine back, with the unit it ran under, and keeps the engine it replaces. |
| `--install-agent` | None | On a device with no agent, installs Node.js 24 from NodeSource and the OpenClaw release the manifest names, and sets up OpenClaw with its own unattended setup before the rest of a full install. A device that already has an agent keeps it. Not with `--only` or `--rollback`. See [Install an agent](/getting-started/installation/#install-an-agent). |
| `--dry-run` | None | Prints every action, privileged ones included, instead of running it. |
| `--accept-eula` | The license version | Accepts the engine license without the prompt. The version must be the one the license names; a bare `--accept-eula` or another version stops the installer. See [The engine's license](/reference/licenses/#the-engines-license). |
| `--email` | Your email address | Who accepts the engine license. Without a terminal, `--accept-eula` needs it; on a terminal, the installer asks for it if you leave it out. `--name` is still accepted from older scripts and ignored. |
| `--license-id` | A license ID | Accepts the engine license for use under that Teaspoon AI license. Without it, the acceptance is for personal use. |
| `--license-file` | A license key file | Installs the engine license key that Teaspoon AI sent you, after the engine checks it on this device, in place of asking the license server for one. It goes with a full run, `--only engine`, or `--only license`. See [The engine license key](#the-engine-license-key). |
| `-h`, `--help` | None | Prints the usage text from the header comment and exits. |

<!-- source: install.sh:9-73,195-206,242-249,796#a0976006; install.sh:5856-5866#f16ef6c7 -->

A full install writes every unit and env file and restarts the engine and the brain in one step. It has no automatic rollback, but `--rollback brain` and `--rollback engine` still work after it.

<!-- source: install.sh:38-40#03976d35; install.sh:57-59,1569#4a7c6879 -->

## Environment variables

The installer honors the overrides in this table; the default applies when the variable is unset. `TEAPORT_CHANNEL`, `TEAPORT_REPO`, and `TEAPORT_REF` belong to the one-line form alone.

<!-- source: install.sh:100-147,161-182,930,4139,5013,5020,5516,5524,5539#24e61a50 -->

| Variable | Default | Controls |
| --- | --- | --- |
| `TEAPORT_MANIFEST_URL` | `https://get.teaspoon.tech/manifest/stable.json` | The release manifest URL, or a local path. Its signature, the same name with `.sig` added, must verify; see [the signed release manifest](/guides/updating/#the-signed-release-manifest). |
| `TEAPORT_MANIFEST_UNSIGNED` | `0` | `1` installs from a local manifest, an absolute path or a `file://` URL, that has no signature next to it. It doesn't apply to a URL, and a signature that is there is still checked. |
| `TEAPORT_PREFIX` | `/opt/teaport` | The install root. The brain package installs only to `/opt/teaport`: an install of it with another value stops. |
| `TEAPORT_ETC` | `/etc/teaport` | The directory for the non-secret env files. |
| `TEAPORT_SECRETS_DIR` | `~/.config/teaport` | For development only: the directory where the installer and the `teaport` command keep the secrets. The brain still reads the default one, so it doesn't find a key saved elsewhere. |
| `TEAPORT_STATE` | `/var/lib/teaport` | For development only: the installer's state directory. `teaport update` always uses the default one. |
| `TEAPORT_BRAIN_DEB` | None | Install the brain from this `teaport-brain` package file instead of the one the manifest names. |
| `TEAPORT_PLUGIN_SRC` | None | Install the plugin from this local directory instead of npm. |
| `TEAPORT_INSTALL_AGENT` | None | `openclaw` does what `--install-agent` does. Any other value stops the installer. |
| `TEAPORT_ACCEPT_EULA` | None | The engine license version to accept without the prompt, as `--accept-eula`. |
| `TEAPORT_EMAIL`, `TEAPORT_LICENSE_ID` | None | Who accepts the engine license, as `--email` and `--license-id`. |
| `TEAPORT_LICENSE_FILE` | None | An engine license key file to install, as `--license-file`. |
| `TEAPORT_LICENSE_MODE` | None | `off`, `warn`, or `on`, exactly: written to `engine.env` as `VOX_LICENSE_MODE`, how strictly the engine checks its license key. Unset, `engine.env` keeps the value it has, and with none the engine uses its build default, `warn`. See [The engine license key](#the-engine-license-key). |
| `TEAPORT_LLM_BASE_URL` | The endpoint in `brain.env`, else `https://openrouter.ai/api/v1` | The address of your OpenAI-compatible LLM endpoint. Setting it also skips the three LLM questions. See [Preset the LLM answers](#preset-the-llm-answers). |
| `TEAPORT_LLM_MODEL` | The model in `brain.env` while the endpoint takes the same kind of name, else `openai/gpt-oss-120b` for OpenRouter and `gpt-oss-120b` for any other endpoint | The name of the model that the endpoint serves. |
| `TEAPORT_LLM_API_KEY` | None: a key saved earlier stays | The key for the endpoint, written to `~/.config/teaport/llm_key`. On a terminal, it counts only together with `TEAPORT_LLM_BASE_URL`. |
| `TEAPORT_ALLOW_NON_JETSON` | `0` | `1` skips the Jetson and L4T gate, for development and dry runs. |
| `TEAPORT_ENABLE_BRIDGE` | `0` | `1` installs the experimental Discord voice bridge and enables its unit. |
| `TEAPORT_BRIDGE_GUILD_ID`, `TEAPORT_BRIDGE_FOLLOW_USER_ID` | None | The bridge's Discord guild and followed user. |
| `DISCORD_BOT_TOKEN` | None: a token saved earlier stays | The Discord bot token, written to `~/.config/teaport/discord_bot_token`. Setting it also installs the bridge, as `TEAPORT_ENABLE_BRIDGE=1` does. |
| `TEAPORT_BRIDGE_SRC` | None | Install the bridge from this local directory instead of cloning. |
| `TEAPORT_ENABLE_LOCAL_AUDIO` | `0` | `1` enables the local microphone and speaker bridge, a USB mic array. |
| `TEAPORT_LOCAL_AUDIO_DEVICE` | `hw:CARD=Array,DEV=0`, the device in `/etc/teaport/local-audio.env` | The ALSA device for the local audio bridge. |
| `TEAPORT_ALLOW_STALE_SOURCE` | `0` | `1` installs from a checkout that is behind its upstream. The checkout supplies the units and rules; the brain is the package. |
| `TEAPORT_USER` | The user who runs the installer | Whose installation it is: the user the units run as. When root runs the installer for another user, that user's part of the work runs as them. |
| `TEAPORT_WAIT_IDLE_SECS` | `0` | Before `--only brain` or `--only engine` restarts anything, wait up to this many seconds for nobody to be talking to the device, then stop with nothing changed. `teaport update` sets it. |
| `TEAPORT_NEWER_ONLY` | `0` | `1` makes `--only brain` stop rather than install a brain package older than the installed one. `teaport update` sets it; going back is `--rollback brain`. |
| `TEAPORT_OPENCLAW_HEAP_MIB` | `1536` | The host OpenClaw gateway's JS heap limit. |
| `TEAPORT_MEMORY_EMBED_MODEL` | `baai/bge-m3` | The OpenRouter embedding model that the installer gives the host OpenClaw's memory search. See [OpenClaw memory search](#openclaw-memory-search). |
| `TEAPORT_WEB_SEARCH_MODEL` | `perplexity/sonar` | The OpenRouter Perplexity model that the installer gives the host OpenClaw's web search, on the first run and on later runs while the setting is the installer's. See [OpenClaw web search](#openclaw-web-search). |
| `TEAPORT_AGENT_MODEL` | `deepseek/deepseek-v4.1-flash` | The OpenRouter model that the installer gives the host OpenClaw agent while the agent has no default model of its own. When you set it, it replaces the agent's default whatever it was. See [The OpenClaw agent's model](#the-openclaw-agents-model). |
| `TEAPORT_BRAIN_PORT` | `7861` | The port the brain listens on. See [Ports and SIP paths](#ports-and-sip-paths), also for the next five variables. |
| `TEAPORT_ENGINE_PORT` | `8000` | The port the engine listens on. A different port also needs `ENGINE_TTS_URL` in `brain.env`. |
| `TEAPORT_GATEWAY_PORT` | `18789` | The port of the OpenClaw gateway on the device. The installer sets a host OpenClaw to it, but not a gateway in a NemoClaw sandbox. |
| `TEAPORT_SETTINGS_PORT` | `8443` | The front door's port for the settings site: a port number other than 443. |
| `TEAPORT_SIP_GATEWAY` | `~/teaport-sip/build/teaport-sip` | The SIP gateway binary that `teaport-sip.service` runs. |
| `TEAPORT_SIP_UDS` | `/run/teaport/teaport-sip.sock` | The socket where the brain meets the SIP gateway. |
| `TEAPORT_GATEWAY_TOKEN` | The token in `brain.env`, else a new random one | The shared secret that clients of the brain use, written to `brain.env` as `GATEWAY_TOKEN`. A re-run keeps it. |
| `TEAPORT_HOST` | `teaport.local`; `teaport-ab12.local` when another device already answers to that name | The front door's name, a host name of lowercase ASCII letters, digits, hyphens, and dots. Capitals are lowercased. A re-run keeps the name an earlier run chose, unless another device answers to it or it is not a host name. |
| `TEAPORT_TLS_CERT`, `TEAPORT_TLS_KEY` | The certificate an earlier run was given, else none | Your own certificate and key for the front door, in place of the device's own. Set both empty to go back to the device's own. See [Use your own certificate](#use-your-own-certificate). |
| `TEAPORT_CADDY_PKI` | `/var/lib/caddy/.local/share/caddy/pki/authorities/local` | Where Caddy keeps the device's own certificate authority, for a Caddy whose data directory is somewhere else. |
| `TEAPORT_REGENERATE_CA` | `0` | `1` replaces the device's own certificate authority, on every run where it is set. See [Replace the device's certificate](#replace-the-devices-certificate). |

<!-- source: install.sh:140-146,4460-4511#4e549714; install.sh:140-146,4442-4445,4460-4515#6cb2aadd; install.sh:164,171#0fee5211; install.sh:4082-4132#bb4ced33; install.sh:4051,4062-4067#0745fc66; install.sh:4136-4150#5964bcdf; install.sh:2658-2689#fa1674e0; install.sh:5009-5038#7ecc9949 -->

### Preset the LLM answers

On a terminal, the installer asks for the endpoint, the model, and the key unless `TEAPORT_LLM_BASE_URL` is set. Set all three variables together:

- With `TEAPORT_LLM_BASE_URL` set, the installer asks none of the three questions. A model you leave out gets the default in the table. A key you leave out is not asked for: the installer warns, and a key saved earlier stays.
- With only `TEAPORT_LLM_MODEL` set, the installer asks for the endpoint and the key, not the model.
- With only `TEAPORT_LLM_API_KEY` set, the installer still asks for the key on a terminal, and your answer replaces the variable, an empty answer included.

Without a terminal, the installer asks nothing, and each variable counts by itself.

<!-- source: install.sh:4082-4132#bb4ced33; install.sh:4051,4062-4067#0745fc66 -->

### Ports and SIP paths

The installer doesn't remember the ports and the two SIP paths. Set them again on every full run; a run without them goes back to the defaults.

`TEAPORT_SIP_UDS` sets only the brain's end of the SIP socket, and `--only brain` without it goes back to the default. `teaport update` runs `--only brain` and can't take the variable. To keep another path, do both of these:

- Set `TEAPORT_SIP_SOCKET` to the path in `/etc/teaport/brain.env`, and restart the brain.
- Run `teaport sip configure` with `TEAPORT_SIP_UDS` set to the same path. It writes the gateway's end.

The `teaport` command reads `TEAPORT_BRAIN_PORT`, `TEAPORT_ENGINE_PORT`, `TEAPORT_SIP_GATEWAY`, and `TEAPORT_SIP_UDS` too, with the same defaults.

`TEAPORT_ENGINE_PORT` changes the engine's port and the address the brain uses for speech recognition, but not the one for speech synthesis. For a port other than 8000, also set `ENGINE_TTS_URL=ws://127.0.0.1:PORT/v1/tts` in `/etc/teaport/brain.env`, where `PORT` is the engine's port, and restart the brain. The installer keeps that line on later runs. If a full run puts the engine back on port 8000, remove the line and restart the brain, or the device has no voice.

<!-- source: install.sh:4136-4146#3da460df; install.sh:4184-4186#9eeacdac; install.sh:2171-2172#bf9e61c7; install.sh:4847-4857#a1c6c57c; cli/teaport:27-39#1895e8cb; brain/teaport_brain/config_schema.toml:387-395#963642a6; install.sh:4209-4295#47e366b7; packaging/deb/update_apply.py:453-476#9ed43c55; systemd/teaport-brain.service.in:19-26#718eb461; cli/teaport:1803-1810#a20bf6a6 -->

## The OpenClaw agent's model

The OpenClaw agent answers with its own model, chosen apart from the voice model (`LLM_MODEL`). When the language model is on OpenRouter, the installer gives the agent `deepseek/deepseek-v4.1-flash` on OpenRouter, paid for with the same key. Without it, OpenClaw falls back to its own default, an OpenAI model, for which the device has no key, and every question that the voice hands to the agent fails.

The installer sets the model only while the agent has no default model of its own. A model that you chose with `openclaw models set` stays on later runs. To replace it from the installer, set `TEAPORT_AGENT_MODEL`. With a language model that is not on OpenRouter, the installer leaves the agent's model to you.

<!-- source: install.sh:137-139,3474,3905-3931#d78d7ca6 -->

## OpenClaw's OpenRouter key

With OpenClaw on the device, the installer gives OpenClaw the device's OpenRouter key as a file, `~/.config/teaport/openclaw-openrouter-key` beside the brain's key file, and never as text in `openclaw.json`. The path is the brain's own, so the installer writes the file where the brain looks for it. The brain's own code writes the file, `python -m teaport_brain.agent_key write`, so the installer and the brain follow one rule: the key that the brain uses (`LLM_API_KEY` in `brain.env`, or else its key file) when its language model is on OpenRouter, and otherwise a placeholder, `teaport-openrouter-not-shared`. The file is never empty, because OpenClaw does not start a gateway whose key file is empty. It belongs to the user that runs OpenClaw, with mode 600, as OpenClaw requires.

`openclaw.json` names the file one time, under `secrets.providers.teaport-openrouter-key`, and three settings refer to it: OpenClaw's model calls (`models.providers.openrouter.apiKey`), memory search, and web search. The installer sets the model calls' reference only where that setting is empty or already the installer's, and OpenClaw has no OpenRouter sign-in of its own. A key that you gave OpenClaw stays.

The installer makes no file for a gateway on another host (`gateway.mode` is `remote`), which can't read it, or when it runs as root for another user, because the file then belongs to root, which OpenClaw refuses. Only the full installer sets this up: `teaport update` and `install.sh --only brain` don't change OpenClaw's configuration.

<!-- source: install.sh:3349-3367#8abe2de9; install.sh:3402-3456#ef719aeb; brain/teaport_brain/agent_key.py:98-153#c6b901a0 -->

## OpenClaw memory search

With OpenClaw on the device, the installer gives OpenClaw's memory search an embedding model, so that the agent finds a memory from a question in other words or in another language, not only from the same words. The model is `baai/bge-m3` on OpenRouter, on the device key (see [OpenClaw's OpenRouter key](#openclaws-openrouter-key)). It sets the model only when OpenClaw's memory search has no provider and the language model is on OpenRouter. A provider that you chose, including `none` for keyword search only, stays. A key that you save later reaches memory search with no new run of the installer.

When the device has a key, the installer then rebuilds OpenClaw's memory index. If the index cannot be built, for example because the key has no credit, the installer removes the setting again and memory search stays keyword-only. The next run of the installer tries again.

A device installed without a key, such as one that gets its key later from `teaport key set --starter`, gets memory search too. OpenClaw finds nothing in memory after its search provider changes until the index is rebuilt, and the rebuild needs a key. So the brain rebuilds the index itself, one time, after the device has a key, OpenClaw has read it, and no conversation has been live for 30 seconds. A conversation that starts stops the rebuild, and the brain starts it again later. A rebuild that fails is tried again after 10 minutes, then 30 minutes, then every hour, for as long as memory search is set up as the installer set it up. Until the index is built, `teaport status` and `teaport doctor` say that memory search is waiting to build its index. A later change of key needs no rebuild.

While OpenRouter is unreachable, OpenClaw's memory search returns an error instead of results. The language model is unreachable at the same time when it also runs on OpenRouter.

<!-- source: install.sh:3458-3541#78cb878c; brain/teaport_brain/agent_key.py:384-564#5871b40b -->

## OpenClaw web search

With OpenClaw on the device, the installer sets up web search where you have not chosen a search provider: OpenClaw's `tools.web.search.provider` is not set, and no plugin has search settings of its own. It makes Perplexity the provider, with the model `perplexity/sonar` through OpenRouter, on the device key, and installs OpenClaw's Perplexity plugin at the version of the OpenClaw that runs it, replacing a plugin of another version. A provider that you chose stays, and the plugin is not installed for it.

Where the device has no key yet, the installer sets up web search all the same, and it works after you save a key. Where the brain uses another service, or OpenClaw has no key file, the installer sets nothing up. A later run brings the installer's own setting up to date, for example to a new `TEAPORT_WEB_SEARCH_MODEL`. If the plugin cannot be installed, the installer says so and goes on. See [Web search](/guides/configuration/#web-search).

<!-- source: install.sh:3543-3559#17e2329e; install.sh:3635-3711#f6418942 -->

## OpenClaw's tokens

With OpenClaw on the device, the installer keeps two tokens out of OpenClaw's configuration, `~/.openclaw/openclaw.json`, which the agent reads with its file tools. The gateway's own token goes in `openclaw_token` in the secrets directory, the file the brain reads it from. The brain's `/talk` token, `GATEWAY_TOKEN`, goes in `openclaw-talk-token` beside it. `openclaw.json` holds a reference to each file instead of the token: `gateway.auth.token` and `talk.realtime.providers.teaport.apiKey`, each with an entry under `secrets.providers`. The gateway reads both files when it starts.

The Talk token moves to its file only when the installer installs the teaport plugin from its own copy, which reads the reference. When it installs the plugin from npm instead, the Talk token stays as text in `openclaw.json`, or goes back to text where an earlier run made it a reference, and the installer says so: a published plugin that reads the reference might not exist yet.

Because the gateway reads its token only when it starts, the configuration page does not change `OPENCLAW_GATEWAY_TOKEN`. A new token in the file reaches the brain right away and the gateway only at its next start. The file must never be empty or missing: then the gateway does not start.

<!-- source: install.sh:3157-3166,3862#2ceeec44; brain/teaport_brain/config_schema.toml:1278-1286#87f92fb9 -->

<!-- source: install.sh:2730-2753#6d262028; plugin/provider.js:455-468#d72aed9f -->

On a device where `openclaw.json` holds a token as text, the installer moves the token to its file and puts the reference in its place, and does the same in OpenClaw's own copies of the file beside it, such as `openclaw.json.bak`. A copy that OpenClaw keeps for recovery, `openclaw.json.last-good`, is deleted when it holds a token as text; OpenClaw writes a new one later. OpenClaw's `openclaw gateway install` also put the gateway's token, while it was text, in the gateway's service as `OPENCLAW_GATEWAY_TOKEN`: in `~/.config/systemd/user/openclaw-gateway.service`, its drop-ins and backups, the environment files it names, or `~/.openclaw/gateway.systemd.env`. The reference wins over that variable, so when the token is a reference, the installer removes the variable from those files and reloads the user's systemd manager, before the gateway starts. It changes only a one-line assignment with no backslash. A file it can't read, or a line that names the variable in any other form, such as a continued line or one with a backslash, is left as it is and named in a warning, and the rest are still done. If the gateway's token file is missing or empty, the installer makes a new token; phones and browsers then sign in again. A gateway token that you set up yourself, such as another reference, a `${VAR}` value or password sign-in, stays as it is. Each file must belong to the user that runs OpenClaw, and a run as root for another user changes OpenClaw's configuration in root's home, not that user's. So such a run changes no token and no copy, and says to run the installer as that user to move the tokens. `teaport update` and `install.sh --only brain` don't take this step either, and run no audit: on a device installed before this change, run the full installer one time, as the user that runs OpenClaw, to move both tokens.

<!-- source: install.sh:2759-2789,3179-3187#6b609182; install.sh:2820-2830,2885-2899,3873-3877#82767d9a; install.sh:5914,5945#409780d8; install.sh:2904-2913,2917-2934,3118-3144#045078c7 -->

After the install, the check runs `openclaw secrets audit --check`, OpenClaw's own check for credentials stored as text and references that do not resolve. If it finds something, the installer shows what it found and where, never the value, and the install goes on.

Any finding is a warning.

<!-- source: install.sh:5592-5648#610250f0 -->

## The front door's certificate

The front door serves the browser page and the pairing links over HTTPS. By default
the certificate comes from the device's own certificate authority, which each phone
and laptop must trust one time. The authority is named for the device:
`Teaport ab12 Local Authority`, where `ab12` is the end of the device's Wi-Fi address.
A phone or laptop lists it with the year it was made, for example
`Teaport ab12 Local Authority - 2026 ECC Root`.

The certificate the front door serves under that authority lasts one year and is
renewed after about eight months. The OpenClaw app remembers that exact certificate,
so after each renewal it reports **Gateway certificate changed**: select
**Review certificate**, then **Trust certificate**. The authority itself does not
change, so nothing needs to be installed again.

### Use your own certificate

If you have a certificate for the front door's name, from your own domain, a
reverse proxy, or Tailscale, the installer can serve it instead. Phones and laptops
then trust the front door without a step of their own, and the pairing pages leave
that step out.

1. Put the certificate, with its full chain, and its key in PEM files on the device.
   The `caddy` user must be able to read both.
2. Run the installer with the name and both paths:

   ```bash
   TEAPORT_HOST=teaport.example.com \
   TEAPORT_TLS_CERT=/etc/teaport/tls/fullchain.pem \
   TEAPORT_TLS_KEY=/etc/teaport/tls/key.pem \
   ./install.sh
   ```

The installer stops before it installs anything if a path is not absolute, the key
does not belong to the certificate or has a passphrase, or the certificate does not
cover the name. It stops later, after it installs Caddy, if the `caddy` user cannot read
the files. It warns when the certificate expires within 7 days. The pairing link must
fit the QR code on the device's screen: with a name longer than 36 characters, the
installer warns, and the device does not offer to pair a phone or laptop by voice.

A name that does not end in `.local` is not published over mDNS. Your DNS must resolve
it to the device.

A re-run keeps the certificate, so you set the variables one time. To go back to the
device's own certificate, run the installer with both set and empty:
`TEAPORT_TLS_CERT= TEAPORT_TLS_KEY= ./install.sh`.

Renewal is up to you. Replace both files, then reload Caddy:

```bash
sudo systemctl reload caddy.service
```

<!-- source: install.sh:140-146,4460-4511,4515-4540#6f73b485; install.sh:140-146,4442-4445,4460-4515,4519-4544#dd05c827 -->

### Replace the device's certificate

The device keeps its certificate authority across re-runs, so the phones and laptops
that trust it keep working. To make a new one, under the device's current name, run
the installer one time with `TEAPORT_REGENERATE_CA=1`; each run with it set makes
another new one. The installer keeps the old authority
and its certificates beside the new ones, with a `.bak-` and date suffix.

:::caution[Every phone and laptop must trust the new certificate]
After the replacement, no phone or laptop trusts the device until it installs and
trusts the new certificate. Remove the old entry from each one.
:::

<!-- source: install.sh:4546-4556#48dc5507 -->

## The engine license key

The engine checks a license key at startup and again every 24 hours: `/etc/teaport/license.json`, a file that Teaspoon AI signs for this device's ID. The device ID is what `voxtral --device-id` prints, a hash of the GPU's ID and the Jetson module's serial number. The key holds a license ID, its tier, the device ID, its dates, and a signature, and no personal data.

<!-- source: install.sh:79-89#b287dd83 -->

After the engine download, a full run and `--only engine` ask the license server for the key, before the engine restarts. The request carries IDs only: the acceptance ID from your acceptance of the engine license, or on a device that Teaspoon AI installs, its factory record, and the device ID. A device that already holds a key renews it with the key's license ID. The installer runs `brain/teaport_brain/license_key.py` from its checkout as root for this, and it computes the device ID as the user that runs the engine, with the settings in `engine.env`. The server signs a personal key for one year when you accepted the license for personal use, and a key of the `appliance` tier on a device that Teaspoon AI installs. When it can't sign keys yet or refuses one, the installer says why, with the licensing contact that the server names, and goes on: the engine runs without a key under its default, `warn`.

Before a new or renewed key goes in, the engine checks it on this device. A key that the engine refuses never replaces a key that it accepts: the device keeps its key, and `teaport status` and `teaport doctor` say so. When the device holds no key that the engine accepts, the new key goes in even if the engine can't verify it yet. When the device ID reads differently but the engine still accepts the key that the device holds, the device keeps that key and asks for nothing. A `license.json` that is a symbolic link is a key installed by hand, and the device never replaces it.

<!-- source: brain/teaport_brain/license_key.py:20-29#c8fecb1c; brain/teaport_brain/license_key.py:423-439#5fc06822; brain/teaport_brain/license_key.py:623-654#95c19b6b -->

<!-- source: brain/teaport_brain/license_key.py:1-60#4cdc672a; install.sh:836-877#39bf4ef5; install.sh:4810-4813#3c305b83; install.sh:5842-5844#3edf53f1 -->

A key that Teaspoon AI sends you by hand, such as a commercial license key, goes in with `--license-file`:

```bash
./install.sh --only license --license-file ~/TS-2026-0042.json
```

The installer copies the file next to `license.json`, has the engine check it as the user that runs the engine (`voxtral --license-status --license-file`), and moves it into place only if the engine says that it's valid on this device. Otherwise it stops with the engine's reason, and the key on the device doesn't change. A full run and `--only engine` check the file before they change anything: with the installed engine, or, on a device without an engine that can check it, with the engine that the run downloads, right after the download. The device never replaces a commercial key, and never sends it anywhere.

<!-- source: brain/teaport_brain/license_key.py:802-849#9b57e143; brain/teaport_brain/license_key.py:633-638#2c462535 -->

| File | Owner and mode | What it is |
| --- | --- | --- |
| `/etc/teaport/license.json` | root, the group of the user that runs the engine, 640 | The key, `payload` and `signature` and nothing else. |
| `/etc/teaport/license-link.secret` | root, 600 | On a Teaspoon AI device, the link secret that came with its key from the factory, which links the key to its owner. Only root can read it. |
| `/var/lib/teaport/license-key.json` | root, 600 | What the last request for the key got and, on a device that Teaspoon AI installs, which factory record's link secret the device wrote, with the secret's hash. |
| `/var/lib/teaport/license-key-status.json` | root, 644 | The same without the factory record, for `teaport status` and `teaport doctor`. No secret and no personal data. |

<!-- source: brain/teaport_brain/license_key.py:20-45#dbecb607; brain/teaport_brain/license_key.py:441-469#6068211b -->

The installer writes each file whole: a new file next to it, created with its final mode, then renamed into place. The package never ships or owns them, so an update, a removal, or a purge of the package leaves them as they are. `teaport-license-renew.timer` renews the key every day, and so does every `teaport update`.

<!-- source: brain/teaport_brain/license_key.py:358-385#420177e1; packaging/nfpm.yaml:168-195#f9b1b163; packaging/deb/postinst:115-119#0d4ef6d9 -->

`TEAPORT_LICENSE_MODE` sets how strictly the engine checks the key, as `VOX_LICENSE_MODE` in `engine.env`:

| Value | Without a valid key |
| --- | --- |
| `warn` | The engine runs and says that it has no valid key. It's the build default. |
| `on` | The engine refuses to start and exits with status 78, which `teaport-engine.service` doesn't retry, and it refuses new sessions when its key stops being valid. |
| `off` | The engine doesn't check the key. |

The engine reads any other value as `on`, so the installer writes only these three, and `teaport doctor` reports any other value in `engine.env`. A full run writes `TEAPORT_LICENSE_MODE` over the value in `engine.env`. `--only engine` adds it only when `engine.env` has no `VOX_LICENSE_MODE`, and `--only license` never writes it.

<!-- source: install.sh:222-224#37221a18; install.sh:4399-4404#e055a2e2; systemd/teaport-engine.service.in:23-27#02f1867c -->

## Files and directories

A full install creates the paths in this section. `TEAPORT_PREFIX`, `TEAPORT_ETC`, `TEAPORT_SECRETS_DIR`, and `TEAPORT_STATE` change where the installer puts the install root, the env directory, the secrets directory, and the state directory. They are for development: `teaport update` doesn't take them, and the brain package installs only to `/opt/teaport`.

<!-- source: install.sh:161-170#4557a911; packaging/deb/update_apply.py:453-467#54f08f8a -->

**`/opt/teaport/`**

The install root. It holds the engine in `bin/`, the model directories `models/voxtral/` and `models/kokoro/`, the `bridge/` tree, and the brain's Python environment in `brain/`. `manifest.json` there is the release manifest of the last full install, with the engine and model entries of later engine updates and rollbacks. An update of the brain alone doesn't change it. Root owns it and everything the installer keeps in it; the services read it as the user that runs them. The one exception is `bridge/`, the Discord bridge's dependencies, which belongs to that user. A symbolic link or a separate mount at `/opt/teaport` or `/var/lib/teaport` is not supported: the installer stops and says so.

An older installer gave these files to the user that runs the brain. On such a device, the first run of this installer rebuilds `/opt/teaport` and `/var/lib/teaport` as root's, next to the old ones, from what it can check, swaps them in, and removes the old ones:

- The engine binary, its notices, and every file in `bin/g2p/`, `bin/watermark/`, `models/voxtral/`, and `models/kokoro/` come along when each is a regular file that belongs to that user, or is root's, readable by everyone and writable by root alone, with no special permission bits or extended attributes (root's come along unchanged), and is not a download in progress (a `.part` file); the next engine update checks the ones the manifest names against it.
- The brain package's files come along when they match the checksums that dpkg recorded for the package. Of its symbolic links, only the Python environment's own come along, each with the one target it has: `bin/python` to the system's `python3`, `bin/python3` and `bin/python3.12` to `python`, and `lib64` to `lib`. Nothing else in `brain/` comes along. If something the package needs was left out, the next `install.sh --only brain` puts it back, and until then `install.sh --only engine` and `--rollback engine` stop and say so, because the engine's restart restarts the brain too.
- The engine's kept rollback copies don't come along; the next engine update keeps a new one.
- `bridge/`, and anything else of that user's at the top of `/opt/teaport`, moves over as it is and stays theirs. Hidden entries there, whose names start with a dot, don't move over; they go with the old tree.

<!-- source: packaging/install/root_layout.py:3-37#5c63f406; packaging/install/root_layout.py:55-64,207-224#74debc26; install.sh:1585-1589#c4b52465; install.sh:1436-1441#7c4ae7ee; install.sh:1365,5846#6717dc2e; install.sh:329-368#ac60c7e4 -->

**`/var/cache/teaport/`**

The brain packages the installer has installed, one `teaport-brain_VERSION_ARCH.deb` each. It keeps the newest three, plus the installed one, and removes the rest after an install. `--rollback brain` installs the newest other package in this directory.

<!-- source: install.sh:1975,1976-1977,2091-2100#ce27d92b -->

**`/opt/teaport/engine.staged/` and `engine.rollback/`**

A run downloads the engine files and models that differ from the manifest into `engine.staged/`, moves them into place after all of them verify, and then removes the directory. A download that is interrupted stays there, and the next run continues it. Before the run moves the files in, it keeps the engine they replace in `engine.rollback/`: its files, any model it replaces, the unit it ran under, and its manifest entry, in a numbered directory that also names the time and the release. `--rollback engine` puts the newest one back. The newest two stay on the device. `engine.swapping` exists only while a run moves files in or back; if a run stops there, the next run puts the kept engine back first.

<!-- source: install.sh:1122-1137,1153-1158,1279-1284,1320-1342#7302d6e9 -->

**`/etc/teaport/`**

The non-secret configuration. The installer writes `engine.env` and `brain.env` here, `bridge.env` with the Discord bridge, and `local-audio.env` with the local audio bridge, group-readable with mode 640.

<!-- source: install.sh:163,4209,4810,4847#33a4a431; install.sh:5079,5540#c903325f -->

**`~/.config/teaport/`**

The secrets directory, created with mode 700. The installer seeds `persona.md` when it is absent and never overwrites it, and keeps the `llm_key`, `openclaw_token`, `openclaw-talk-token` and `discord_bot_token` files at mode 600. With OpenClaw on the device, `openclaw-cli` records where its command is, for the documentation pages that each brain update refreshes; it holds no secret.

<!-- source: install.sh:170,2810,3202,4084,5035#cec04072; install.sh:4862-4867#a0504365; install.sh:4127-4130#59c6680d; install.sh:3330-3346#57644f5f -->

**`/var/lib/teaport/`**

Download space: release archives and the brain package the manifest names. It also holds `engine.release`, the engine release the installer last put live, which `teaport update` reads so that it never installs an older engine. The installer creates it, owned by root. The first run on a device that an older installer set up keeps only the record and text of the engine license you accepted, and the notes on the journal and network settings; downloads are fetched again.

<!-- source: install.sh:164,2024#40b78c24; install.sh:1405#b03a764b; packaging/deb/update_apply.py:305#dd7d014b; packaging/install/root_layout.py:30-31,70-71#78e4ef3b -->

The lock that keeps a second run of the installer from starting while one is running is `/run/teaport-install.lock`.

<!-- source: install.sh:309-327#40d31441 -->

**`/var/lib/teaport-update/`**

The last `teaport update` run: `run.json`, its state, and `log`, its output. The `teaport-update` unit creates the directory; root owns it, and the files are readable by the group of the user that runs the brain.

<!-- source: packaging/deb/teaport-update.service:16-20#91e78218; packaging/deb/update_apply.py:46-51#8b1ac790 -->

**`/usr/local/lib/teaport/`**

Root-owned helpers that run outside the brain: the Wi-Fi setup helper and its captive DNS configuration. The brain package does not install anything here.

<!-- source: install.sh:5483#40276f47 -->

**`/usr/bin/teaport` and `/usr/lib/teaport/`**

The `teaport-brain` package installs the `teaport` command at `/usr/bin/teaport`, and the helpers that run as root in `/usr/lib/teaport/`: `config_apply.py`, which the configuration page runs through `sudo`; `wifi_apply.py`, through which Wi-Fi setup and the configuration page make every change to NetworkManager, and which takes only Wi-Fi requests; `login_apply.py`, through which the Wi-Fi setup page and the settings create the owner's login, one time only, on a device that ships ready to set up; `license_accept.py` and `license_link.py`, through which they record the owner's acceptance of the engine license and link it to the device's license key, while setup is unfinished; `update_apply.py`, which the `teaport-update` unit runs to install a newer release; `manifest_sig.py` and `allowed_signers`, the check of a release manifest's signature and the keys it accepts; `license_key.py`, which asks for and renews the engine license key as root, from its daily timer, and which no `sudo` rule names; `factory_reset.py`, which its own unit, `teaport-factory-reset`, runs at boot to offer the [factory reset](/guides/factory-reset/) at the device's console, and which no `sudo` rule names either; and `sudoers-sync`, which writes the grants of the user that runs the brain: the `sudo` rules for the five `sudo` helpers, and the polkit rule `/etc/polkit-1/rules.d/50-teaport-update.rules`, which lets that user start `teaport-update` and nothing else. Where the Wi-Fi setup polkit rule is installed, it also rewrites that rule from the package's copy, so that it lets the user scan for Wi-Fi networks and nothing else. The files are owned by root. The package also installs the licence texts of what it ships, with the third-party summary and where the source of the LGPL parts is, in `/usr/share/doc/teaport-brain/`. [Open-source licenses](/reference/licenses/) lists them.

<!-- source: packaging/nfpm.yaml:67-286#4fee6ae2; packaging/deb/sudoers-sync:1-36#e61891c8; packaging/deb/sudoers-sync:120-123#835838b5 -->

`sudoers-sync` writes one rule per helper into `/etc/sudoers.d/teaport-config`. Each rule lets the user that runs the brain run that one script as root, with the system Python, and nothing else:

```text
USER ALL=(root) NOPASSWD: /usr/bin/python3 /usr/lib/teaport/config_apply.py *
USER ALL=(root) NOPASSWD: /usr/bin/python3 /usr/lib/teaport/wifi_apply.py *
USER ALL=(root) NOPASSWD:NOLOG_INPUT: /usr/bin/python3 /usr/lib/teaport/login_apply.py *
USER ALL=(root) NOPASSWD:NOLOG_INPUT: /usr/bin/python3 /usr/lib/teaport/license_accept.py *
USER ALL=(root) NOPASSWD: /usr/bin/python3 /usr/lib/teaport/license_link.py *
```

Where the installed `sudo` is classic `sudo`, the login helper's rule also says `NOLOG_INPUT`: what it reads is the owner's new password, which `sudo` must not keep where its input logging is on. The license helper's rule says it too, for the owner's email address. With `sudo-rs`, which has no input logging and doesn't accept the tag, both rules leave it out, for example `USER ALL=(root) NOPASSWD: /usr/bin/python3 /usr/lib/teaport/login_apply.py *`. The package runs `sudoers-sync` after every install and upgrade, and the installer runs it again after it renders the brain's unit. [Security model](/reference/security/) describes what each helper accepts.

<!-- source: packaging/deb/sudoers-sync:33#89c77aa8; packaging/deb/sudoers-sync:87-114#d74ff054 -->

The package also installs `teaport-license-owner.timer`, enabled by the package itself on every device. Two minutes after start-up, then every 15 minutes, it runs `teaport-license-owner.service` as root, which sends an owner's acceptance that waited for the device to be online, then links it to the device's license key. The service runs only on a device whose setup is unfinished, that has an acceptance waiting to be sent, or whose last link hasn't been confirmed yet; on any other device it does nothing.

<!-- source: packaging/nfpm.yaml:147-166#f63f23ff; packaging/deb/teaport-license-owner.service:5-23#f19a3b7c; packaging/deb/teaport-license-owner.timer:11-14#1fe3ff0b -->

It also installs `teaport-license-renew.timer`, enabled the same way and started when the package is installed. Every day, and 20 minutes after start-up, it runs `teaport-license-renew.service` as root, which renews the engine license key, or asks for one when the device has none yet. See [The engine license key](#the-engine-license-key).

<!-- source: packaging/nfpm.yaml:168-195#f9b1b163; packaging/deb/teaport-license-renew.service:1-20#ad9f745e; packaging/deb/teaport-license-renew.timer:10-16#10b1215b; packaging/deb/postinst:115-119#0d4ef6d9 -->

The package also installs the user documentation, these pages as Markdown, in `/usr/share/teaport/docs/`, and `docs-wiki-sync` in `/usr/lib/teaport/`. With OpenClaw on the device, the installer turns on OpenClaw's memory wiki and runs `docs-wiki-sync`, which writes one wiki page for each section of the documentation, so that the agent can look up how to set up or fix teaport. Each update of the package refreshes those pages, as the user that runs the brain. Your own wiki pages are not changed, and a plain memory search does not return the documentation.

<!-- source: packaging/nfpm.yaml:78-284#e07ad8de; install.sh:3296-3327#5e6652e8; packaging/deb/postinst:134#34a9a5ff -->

**`/var/lib/teaport-owner/`**

The owner's login marker, `pending`, and the setup marker for the engine license, `license-pending`, in a folder only root can open. Neither the installer nor the package creates them: the step that prepares a device for shipping writes them, `login_apply.py` removes `pending` when it creates the owner's login, and `license_link.py` removes `license-pending` when the owner's acceptance of the engine license is linked to the device's license key, which finishes setup. A device that you install yourself never has it. It is outside `/var/lib/teaport`, so the installer's rebuild of that folder, an update, a rollback, and removing the package all leave it alone.

<!-- source: brain/teaport_brain/login_apply.py:39-42#71da1c1e; brain/teaport_brain/login_apply.py:102-104#2cb3dff3; packaging/install/root_layout.py:68-71#6fea8d62 -->

Smaller system configuration lands outside these trees: a journald drop-in, a systemd-resolved drop-in, a sysctl drop-in (`/etc/sysctl.d/60-teaport-multihome.conf`) so that Ethernet and Wi-Fi on one subnet each answer ARP only for their own addresses, a udev rule (`/etc/udev/rules.d/60-teaport-xvf3800.rules`) that lets the brain's user control the lights of a ReSpeaker XVF3800, `systemd-tmpfiles` entries for the lights and for Wi-Fi setup, and the polkit rule that lets the user that runs the brain scan for Wi-Fi networks, and nothing else.

The udev rule gives the lights to a system group, `teaport-hw`, and the installer adds the brain's user to it.

With an agent on the device, the installer also writes the front door's configuration, `/etc/caddy/Caddyfile`. Each full run writes the whole file again, so changes you make there don't last. It also adds Caddy's package repository: `/etc/apt/sources.list.d/caddy-stable.list` and its key in `/usr/share/keyrings/`. When the front door is a `.local` name, it sets the `host-name` line in `/etc/avahi/avahi-daemon.conf`. When `--install-agent` has to install Node.js, it adds the NodeSource repository the same way, as `nodesource.list`.

<!-- source: install.sh:1031,1059,2336,2381,5475-5480#41b1eb60; packaging/wifi-setup/50-teaport-wifi-setup.rules.in:14-19#029e8371; install.sh:2295-2324#1dc549c7; install.sh:5486#b661083e; install.sh:4947-4968#20502ad7; install.sh:4726-4735#915c1b02; install.sh:4910-4932#0862d854; install.sh:2480-2481,2538-2541,2550-2557#e1edfce4; install.sh:4971-4975#6c9d99d0 -->

## systemd units

The installer renders the templates in `systemd/*.service.in` into `/etc/systemd/system/`, as root-owned files with mode 644.

<!-- source: install.sh:1020-1026#eca2a531; install.sh:4173-4208#5225fc85 -->

**`teaport-engine.service`**

The speech engine: Voxtral for speech-to-text and Kokoro for text-to-speech. Rendered on every install and enabled. It doesn't restart a start that the engine refused for want of a valid license key, exit status 78.

<!-- source: install.sh:4878,4889#fc2fd203; systemd/teaport-engine.service.in:5#5e0b3478 -->

**`teaport-brain.service`**

The voice pipeline. The brain serves Talk and the phone line's front end. Rendered on every install and enabled.

<!-- source: install.sh:29,4879,4889#bd4f4709; systemd/teaport-brain.service.in:6#dd1fa334 -->

**`teaport-sandbox-recover.service`**

NemoClaw sandbox recovery at boot. Rendered and enabled only when the install has a NemoClaw sandbox.

<!-- source: install.sh:4880,4900#c4ac276c; systemd/teaport-sandbox-recover.service.in:6#32a2e52e -->

**`teaport-discord-bridge.service`**

The experimental Discord voice bridge. It runs on the host, owns the media leg, and pipes audio to the brain's `/talk` endpoint. The installer renders it when `TEAPORT_ENABLE_BRIDGE=1` or a bot token is already present, and enables it; the unit starts only after the guild, followed user, and token are configured.

<!-- source: install.sh:5008,5013,5083,5085-5093#fb1ef353; systemd/teaport-discord-bridge.service.in:8#f85a03b3 -->

**`teaport-sip.service`**

The SIP front end for phone calls. Rendered on every run, never enabled by the installer: the unit carries a `ConditionPathExists` on the SIP configuration, and `teaport sip configure` is what registers a trunk and turns it on. A repair re-renders the unit and leaves its enabled state alone. The gateway binary itself comes from the separate teaport-sip repository. While it renders the SIP unit, the installer also removes a leftover `teaport-sip-brain` unit from older installs.

<!-- source: install.sh:5175-5186,5391-5398,5403-5413#5faac737; systemd/teaport-sip.service.in:13,17#65131321 -->

**`teaport-local-audio.service`**

The local microphone and speaker bridge for a USB mic array, piping audio to the brain's `/talk` endpoint. Rendered on every install but inert until `/etc/teaport/local-audio.env` exists. `TEAPORT_ENABLE_LOCAL_AUDIO=1` seeds that file and enables the unit; a repair without it leaves the enabled state alone, so a bridge the operator disabled stays off.

<!-- source: install.sh:5417-5421,5522,5541#df1caeef; systemd/teaport-local-audio.service.in:14,18#e3a2bd5b -->

**`teaport-wifi-setup.service`**

The Wi-Fi setup flow: a temporary setup network and a page where a phone enters the password. The brain starts it when the user asks for setup. Rendered when NetworkManager and iptables are present; never enabled by the installer. It runs as the run user. Its changes to the Wi-Fi, such as the setup network and joining your network, go through `wifi_apply.py` under `sudo`.

<!-- source: install.sh:5463-5467,5470-5472#37beefe0; systemd/teaport-wifi-setup.service.in:31-34,38#6beef5ed; systemd/teaport-wifi-setup.service.in:14-16#43d7126a; brain/teaport_brain/wifi.py:25-27#7524bbbc -->

**`teaport-wifi-setup-net.service`**

The root side of Wi-Fi setup: the rule that sends port 80 on the setup network to the page, and the captive DNS file. It starts before `teaport-wifi-setup.service` and stops after it, however that ends. It loads no settings file: the settings in `/etc/teaport` are written on the run user's behalf, so no command that runs as root takes its environment from them. The brain package installs it in `/usr/lib/systemd/system`, and the installer also renders it into `/etc/systemd/system`.

<!-- source: systemd/teaport-wifi-setup-net.service.in:1-25#ca2eede8; install.sh:5470-5471#4a54cd32; packaging/nfpm.yaml:292-293#7b0f03ce -->

Teaspoon AI appliances come with an OLED face; this installer does not install it, and leaves one that is already on the box alone.

<!-- source: install.sh:5512-5519#6384d3ce -->

The installer also enables `avahi-daemon` and `caddy`.

<!-- source: install.sh:4976#e72e75fe -->

When the front door is a `.local` name, the installer also makes it the machine's host name and adds a `127.0.1.1` line for it to `/etc/hosts`. It does this only when the current host name is unset, `localhost`, or one the installer set, such as `teaport-ab12`. A machine with any other host name keeps it, and avahi still publishes the front door's name.

<!-- source: install.sh:4745-4768#fcfb9d36; install.sh:4973#fc49d783 -->
