---
title: Configure teaport
description: Change teaport settings in the configuration page or in the configuration files over SSH.
---

Each teaport service reads its settings once, at startup. To change a setting, edit it, then restart the service that reads it. Nothing hot-reloads.

<!-- source: brain/teaport_brain/config_ui.py:51-52#433b1e87 -->

You can make the edit in two places: the brain's configuration page, or the configuration files over SSH. The page edits the same files you edit by hand; the two paths differ only in convenience. For every setting, its default, and the file that holds it, see the [Settings reference](/reference/settings/).

## Before you begin

- The IP address of the device on your network. The steps call it `DEVICE_IP`.
- The gateway token `GATEWAY_TOKEN`: the shared secret that clients use at `/talk`. The installer writes it to `/etc/teaport/brain.env`. You enter it on the page once, and the browser remembers it after that. The installer writes the same token into the plugin configuration.
- An SSH connection to the device, for the procedure that edits files. On a device that ships ready to set up, sign in as `teaport`, the login you created during setup; see [Create your login in the settings](#create-your-login-in-the-settings) if you have none yet.

<!-- source: brain/teaport_brain/config_ui.py:25-33#6f064266; brain/teaport_brain/config_schema.toml:2247-2256#e0f3e036; install.sh:4827#31d4462b -->

## Change a setting in the configuration page

The brain serves the page at `https://DEVICE_NAME.local:8443/settings/config`, on the device's settings site (see [Open the settings from your phone](/guides/configuration/#open-the-settings-from-your-phone)). On the device itself it also serves the page at `http://127.0.0.1:7861/config` (port 7861 is the default; if you changed `BRAIN_PORT`, the page moves with it). That plain-HTTP address answers only the device itself, so the token never crosses the network unencrypted; from another computer without the settings site, tunnel to it over SSH, for example `ssh -L 7861:127.0.0.1:7861 DEVICE_IP`, and open `http://127.0.0.1:7861/config`. The page edits the env files and the secret files where the settings live, and shows each value as the running services read it. It never displays a secret: for a secret it shows whether one is set, and it accepts a new value.

<!-- source: brain/teaport_brain/config_ui.py:109-126#bd8be0ba; brain/teaport_brain/settings_access.py:283-295#82127577; brain/teaport_brain/config_ui.py:8-12,43-49#a24a491a; brain/teaport_brain/config_schema.toml:2222-2232#39346419; brain/teaport_brain/static/config.html:451-461#2b63b6f7 -->

To change a setting there:

1. Open `https://DEVICE_NAME.local:8443/settings/config#token` and enter `GATEWAY_TOKEN`. The browser remembers it. Over the SSH tunnel, open `http://127.0.0.1:7861/config`, which asks for the same token. The installer always writes a token, and the brain does not start without one; the settings site never opens without a token or a phone session.
2. Find the setting: type its name or words from its description in the search field, or open the group that covers it. At first the page shows the settings most devices need. Turn on **Show tuning & diagnostics** to list the rest, along with the groups for parts the device has not set up. The page shows each value as the services read it, which is not always the way the file spells it.

   <!-- source: brain/teaport_brain/static/config.html:394,396,1190,1194#316e5355 -->
3. Enter the new value and save. The page checks the value against the schema, its type and its bounds, before it writes anything.
4. The page then lists every service that still runs the old values: a service whose configuration file changed after the unit started. Restart each one from the page, or apply the restarts yourself as [Apply the change](/guides/configuration/#apply-the-change) describes.

Each save also writes a timestamped copy of the previous file next to the original, and keeps a bounded ring of those backups.

<!-- source: brain/teaport_brain/config_apply.py:32-35,185-193#8ee46374 -->

## Open the settings from your phone

On a device with a front door, the owner can reach the same page from a phone without the token. Say "open my settings" at the device, or in a Talk conversation. You can also ask it as a question, such as "Can you open my settings?". A sentence that only mentions the settings, such as "How do I open my settings?", or one that goes on after the request, goes to the assistant as usual, which, with a model set up, answers it in words. Said while the assistant is talking, the phrase stops the answer, and the device shows the code and tells you so straight away, at the device and in Talk. The phrase works without the agent and without a model, so it also works before an AI account is set up. A phone call never hears it.

<!-- source: brain/teaport_brain/settings_access.py:16-20#8a2ca8e8; brain/teaport_brain/wifi_voice.py:483-501#c2e5be2a; brain/teaport_brain/agent_session.py:1251-1255#abcad8a7; brain/teaport_brain/wifi_voice.py:294-303#58fd5ac9 -->

When a model is set up, you can also ask in your own words, for example "I need to change my AI key". The model then opens the settings the same way the phrase does, with the same code on the screen. This works in the room and in Talk on a device whose settings site is set up, never on a phone call or through the Discord bridge, and `TEAPORT_TOOL_OPEN_SETTINGS` turns it off.

<!-- source: brain/teaport_brain/tools.py:2214-2220#c2a8ba3d -->

1. The device shows a QR code under the title "Settings", with the code itself under it. Open the phone's camera app and point it at the QR code, then tap the link that the camera shows. A device without a screen that draws QR codes reads out an address, `DEVICE_NAME.local/settings` for example, and a six-character code instead: open the address in the phone's browser and enter the code there.
2. Tap **Continue**. You can use the code one time, within five minutes. Asking again replaces it.
3. The phone shows the **AI account** step at the top, under a **Create your login** card while the device has no login yet (see [Create your login in the settings](#create-your-login-in-the-settings)): tap **Connect your OpenRouter account**, or paste a key from your OpenRouter account and tap **Test and save**. Tap **Show advanced** for every other setting on the page.

<!-- source: brain/teaport_brain/settings_access.py:21-30#aa6588f4; brain/teaport_brain/settings_access.py:106-109#d19881e9; brain/teaport_brain/pairing.py:146-147#a83a8487 -->

The settings open at `https://DEVICE_NAME.local:8443/settings/config`: a port of their own, set by `TEAPORT_SETTINGS_PORT`, so that no page the gateway serves on the usual HTTPS port shares an origin with them. The plain address that the device reads out redirects there. Phones on your network must be able to reach TCP port 8443 on the device. The full installer sets this site up; an `install.sh --only brain` update does not touch Caddy, so on a device last fully installed before it, the device says that its settings can't be reached from a phone until you run the installer without `--only`. The phone stays signed in for an hour, in a cookie the browser sends only to that address over HTTPS. Without a session or the token nothing on that port opens, and an unset `GATEWAY_TOKEN` opens nothing there.

<!-- source: brain/teaport_brain/settings_access.py:96#2e08b20b; brain/teaport_brain/settings_access.py:414-424#8831dd56; brain/teaport_brain/settings_access.py:331-352#5de4fc69 -->

Until the phone trusts the device's certificate, the browser warns that the connection is not private. The pages link to the steps that install the device's certificate on each kind of phone and computer.

<!-- source: brain/teaport_brain/settings_access.py:544-553#35429dc2 -->

### Open the settings without your voice

A device without a microphone can't hear "open my settings". If it has a screen that draws QR codes, open the settings from your phone instead:

1. With your phone on the same network as the device, go to `https://DEVICE_NAME.local:8443/settings` in the phone's browser. The setup page shows this address at its end, after you tap **Connect**.
2. Tap the button that shows a code on the device's screen. The device's screen shows a QR code under the title "Settings", with the code under it. The page never shows the code.
3. Point the phone's camera at the QR code and tap the link, or type the code on the page. Then tap **Continue**, as in [Open the settings from your phone](#open-the-settings-from-your-phone).

Only someone who can see the device's screen can use the code, as with the spoken phrase. While a code can still be used, tapping the button again shows the same code, so nobody else on your network can replace the code that you are typing. The button makes at most three new codes in 10 minutes; after that, the page asks you to try again in a few minutes. A device that joined Wi-Fi through the setup page without a voice also shows a settings code on its screen by itself, a few seconds after it connects.

<!-- source: brain/teaport_brain/settings_access.py:31-45#36020cd7; brain/teaport_brain/first_boot.py:1009-1015#0be9d73a -->

If the device is on no network at all and spoken Wi-Fi setup is on, the device asks you to get it online first: a phone cannot reach it yet. A home network without internet is enough. In setup mode the setup page takes the key too, as [Connect the device to Wi-Fi](/guides/wifi-setup/#connect-your-ai-account) shows.

<!-- source: brain/teaport_brain/settings_access.py:119#fd6140cc -->

## Set the time zone

The device tells the time, for example when you ask "What time is it?", in its time zone. The setup page sends your phone's time zone when you tap **Connect**, and the device takes it while it still has the time zone it shipped with, UTC. A later Wi-Fi setup doesn't change a time zone that you chose.

To change it, open the settings from your phone, as [Open the settings from your phone](#open-the-settings-from-your-phone) shows. Under **Time zone**, pick one from the list, or tap **Use this phone's time zone**, and tap **Save**. The device's answers use the new time zone right away. OpenClaw uses it from its next start.

The time zone is set with `timedatectl set-timezone`, through the same root helper, `config_apply.py`, that writes the settings files. The helper accepts only a time zone name that `timedatectl list-timezones` lists.

<!-- source: brain/teaport_brain/box_timezone.py:4-19#83bc00e9; brain/teaport_brain/config_apply.py:53-56#b5f18bc8 -->

## Change the device's voice

The device's voice also sets the language it speaks. Setup chooses it from the setup page's language and the voice you pick there; see [Choose the device's language and voice](/guides/wifi-setup/#choose-the-devices-language-and-voice).

To change it, open the settings from your phone, as [Open the settings from your phone](#open-the-settings-from-your-phone) shows. Under **Voice**, pick a language, English, Spanish, Italian, or Chinese (Mandarin), and one of its voices. Tap **Listen** to hear a sample, and tap **Save**. The device speaks with the new voice straight away, with no restart, in a conversation already going too: it also replies in the new language, and the room listens for the new language's wake phrase. A phone call already under way keeps its voice; the next call uses the new one. If someone else saved a setting at the same moment, the page asks you to reload it and try again. The card also shows the phrase that wakes the device; unless you set your own wake words, it follows the language. See [Wake words](/guides/local-audio/#wake-words).

The voice is saved as `TTS_VOICE` in `/etc/teaport/brain.env`, through the same root helper that writes the other settings, and `TTS_LANGUAGE` is cleared so the voice's own language applies.

The samples are short recordings of each voice that the engine made with the voice model the release ships. Like any speech the engine makes, they carry its AI watermark. They come with the brain package. The teaport maintainers make them again, on a machine with a GPU running the engine, with `tools/make_voice_clips.py`, whenever a release changes the voice model; a test fails until they do. The engine doesn't say which model it runs, so the script hashes the model file: on a device it reads the file from the engine's service, and elsewhere its `--model` must be the file the engine loaded.

<!-- source: brain/teaport_brain/config_ui.py:832-899#2e97571c; brain/teaport_brain/voices.py:12-16#5cade0aa -->

## Create your login in the settings

On a device that ships ready to set up, such as a Teaspoon AI device, you create the device's login yourself: an administrator account named `teaport` that signs in with SSH and runs commands with `sudo`. The Wi-Fi setup page offers this step (see [Create your login](/guides/wifi-setup/#create-your-login)). A device that went online another way, over Ethernet or with Wi-Fi setup by voice, never shows that page, so the settings offer the same step instead: a **Create your login** card at the top, until a login exists. A device that you installed yourself never shows the card.

<!-- source: brain/teaport_brain/config_ui.py:974-1031#a82259db; brain/teaport_brain/static/config.html:382#aad8baf1; brain/teaport_brain/static/config.html:903-942#181ce55e -->

To create your login in the settings, follow these steps:

1. Say "open my settings", and open the settings on your phone, as [Open the settings from your phone](#open-the-settings-from-your-phone) shows.
2. In the **Create your login** card, type a password of at least 12 characters, and type it again in the second field. Spaces and letters from any language are fine; invisible or control characters are not. The longest password is 256 bytes: 256 unaccented letters, for example, or 85 Chinese, Japanese, or Korean characters. An accented letter, such as é, takes 2 bytes.
3. Tap **Create login**. The card says that your login is ready, and the next time you open the settings the card is gone.

<!-- source: brain/teaport_brain/login_apply.py:98,122-123#e21145c0; brain/teaport_brain/login_apply.py:174-185#020cf4bc -->

The device creates the login one time only. If the card says that the device already has a login, someone created it before you; see [The device already has a login](/guides/troubleshooting/#the-device-already-has-a-login). If it says that it couldn't create your login, try again: the next try usually finishes one that stopped partway. If the card then says that the device already has a login, or the card doesn't come back, see [The device already has a login](/guides/troubleshooting/#the-device-already-has-a-login). If it says that it is creating your login, another try is already under way; open the settings again in a moment.

<!-- source: brain/teaport_brain/login_apply.py:26-38#47ab3ecd; brain/teaport_brain/login_apply.py:361-397,425-443#f0dd833c; brain/teaport_brain/owner_login.py:62-79#622d193b -->

## Change your login's password

After your login exists, the settings show a **Your login** card in its place. It changes the login's password, which you use for SSH and for `sudo`. You need the current password: the device checks it before it sets the new one, and each wrong try takes a few seconds.

To change the password, follow these steps:

1. Say "open my settings" at the device, and open the settings on your phone or computer.
2. In the **Your login** card, type your current password, then the new one twice. The new one follows the same rules as when you created the login.
3. Tap **Change password**. The card says that your password is changed. A password manager can save the new password for the device, with the username `teaport`.

If you forgot the current password, the settings can't change it; see [You forgot the login's password](/guides/troubleshooting/#you-forgot-the-logins-password).

<!-- source: brain/teaport_brain/owner_login.py:83-107#3c50b4ec; brain/teaport_brain/login_apply.py:398-422#f34e5f0d; brain/teaport_brain/static/config.html:909-920#c1f74473 -->

## Accept the license in the settings

On a device that ships ready to set up, you accept the engine license, the license of the device's speech engine, during setup. The Wi-Fi setup page offers this step (see [Accept the license](/guides/wifi-setup/#accept-the-license)). A device that went online another way, or whose setup page had no copy of the license to show, offers the same step in the settings: a **Read the license** card at the top (**Read the license and terms** on a release that comes with the commercial license terms), before **Create your login**, until the license is accepted. Setup finishes only after that, and the **Create your login** card says to accept the license first; the speech engine works all the while. A device that you installed yourself never shows the card.

<!-- source: brain/teaport_brain/config_ui.py:1050-1123#f90bdfb9; brain/teaport_brain/config_ui.py:1019-1025#7c51670f; brain/teaport_brain/static/config.html:381#d26e338c; brain/teaport_brain/static/config.html:943-1020#42d565d0 -->

To accept the license in the settings, follow these steps:

1. Say "open my settings", and open the settings on your phone, as [Open the settings from your phone](#open-the-settings-from-your-phone) shows.
2. In the **Read the license** card, read the license, and the commercial license terms if the card shows them, type your email address, and choose **Personal use** or **A business**. With the terms, a business also types the company's name, your name and your role, and selects the checkbox that says you're authorized to accept these terms for the company. Then select the checkbox that says you accept the engine license and the commercial license terms, or, without the terms, that you have read the engine license and accept it.
3. Tap **I accept**. The card says that your acceptance is recorded.

<!-- source: brain/teaport_brain/owner_license.py:34-85#e0b9f236; brain/teaport_brain/license_accept.py:10-30#c8bf822f -->

Until setup finishes, the card shows whose acceptance is recorded, with part of the email address hidden. If it isn't yours and the device has no login yet, open **Not you?**, and accept the license with your own email address: tap **Accept again**. After the login exists, only the login can replace it, through `sudo`. See [If the license is accepted with someone else's email address](/guides/wifi-setup/#if-the-license-is-accepted-with-someone-elses-email-address).

<!-- source: brain/teaport_brain/static/config.html:943-1020#42d565d0; brain/teaport_brain/license_accept.py:647-675#d03d93c6 -->

## Connect your OpenRouter account

In the **AI account** step, **Connect your OpenRouter account** signs you in to OpenRouter instead of pasting a key:

1. Tap **Connect your OpenRouter account**. The phone goes to OpenRouter. Sign in, or create an account, and approve the connection.
2. OpenRouter sends the phone to a Teaspoon page, which sends it on to the device's settings. The phone must be on the same network as the device.
3. Tap **Finish**. The device gets a key for your account from OpenRouter, checks it, and saves it the way it saves a pasted key, so OpenClaw gets it too and the trial credit warnings stop. A new key can be refused for a few seconds after OpenRouter makes it, so the device keeps asking for up to 6 more seconds before it treats the key as refused. If your OpenRouter account has no credit yet, the device still saves the key and says to add credit on OpenRouter before it can answer.

<!-- source: brain/teaport_brain/openrouter_connect.py:34-57#ae88208c; brain/teaport_brain/ai_account.py:436-445#576c7858; brain/teaport_brain/ai_account.py:505-540#c7fe96e5 -->

The Teaspoon page is set by `TEAPORT_OPENROUTER_CONNECT_URL`. When that page does not answer, the sign-in works without it: OpenRouter shows a code at the end instead of sending the phone on. Copy the code, go back to the settings, and paste it into **Code from OpenRouter**. The Teaspoon page also shows the code when it cannot send the phone on. You can finish a sign-in one time, within 20 minutes of tapping the button, and OpenRouter's code expires 10 minutes after you approve. When anything fails, the page says why in plain words and the paste field stays. If the device gets a key but cannot save it, for example because its key file can't be written, the settings offer **Save it again** for that key for 10 minutes.

<!-- source: brain/teaport_brain/openrouter_connect.py:18-32#acc5ebd9; brain/teaport_brain/openrouter_connect.py:63-69#438cc844 -->

The button shows only on the settings site, at the port `TEAPORT_SETTINGS_PORT` sets (8443 by default), only when the device's endpoint is OpenRouter, and not when `LLM_API_KEY` is set somewhere the settings cannot change. The Teaspoon page keeps no secret: the code is useless without a verifier that only the device holds. The page sends the phone only to an HTTPS address on a home network, a `.local` name or a private IP address.

<!-- source: brain/teaport_brain/openrouter_connect.py:225-230#9f8c7080 -->

Setup mode can't use the sign-in, because neither the phone nor the device has internet there. When Wi-Fi setup ends without a key on the setup page, and the device has no key at all, the device offers it: it says so out loud and shows the settings QR code on its screen, the same code that "open my settings" shows. A device without a screen that draws it reads out the address and the code instead. A device that runs on its trial credit doesn't offer it: the trial credit's own warnings tell you when to connect your account, as [The included trial credit](#the-included-trial-credit) describes.

<!-- source: brain/teaport_brain/openrouter_connect.py:233-248#4ad57aee; brain/teaport_brain/settings_access.py:112-117#529ed769; brain/teaport_brain/ai_account.py:685-699#7a77b405 -->

## Change a setting in a configuration file

The [Settings reference](/reference/settings/) names the file that holds each setting. Except for the SIP configuration and the secret files, that is one of the env files in `/etc/teaport/`: `engine.env`, `brain.env`, `bridge.env`, `local-audio.env`, and `wifi-setup.env`. The SIP line keeps its own file, `~/.config/teaport/teaport-sip.conf`; [Set up phone calls](/guides/phone-calls/) covers what goes in it.

<!-- source: brain/teaport_brain/config_schema.toml:61-102#bddd0583 -->

The env files are root-owned, so edit them with sudo. Keep one `KEY=value` line per setting; comments and blank lines are fine. A boolean reads `0`, `false`, `no`, or `off` as off, and `1`, `true`, `yes`, or `on` as on. An empty value means the setting is unset, and the default applies; space around the value is not part of it. A flag that is off says so in the journal at startup. A few settings treat an empty value as a value in its own right, off for example; the Settings reference marks them.

<!-- source: brain/teaport_brain/settings.py:26-44#2c73b0c4; install.sh:4318#f2ca1efb -->

To change a setting this way:

1. Sign in to the device:

   ```bash
   ssh USER@DEVICE_IP
   ```

   Replace the following:

   - `USER`: your user name on the device: `teaport` on a device that ships ready to set up, otherwise the user you installed teaport as.
   - `DEVICE_IP`: the IP address of the device.

2. Open the file that holds the setting. The brain's settings, for example:

   ```bash
   sudo nano /etc/teaport/brain.env
   ```

3. Change the value. The format rules earlier on this page apply.
4. Apply the change: restart the service that reads the file, as [Apply the change](/guides/configuration/#apply-the-change) describes.

One engine setting takes no other value than the ones it names: `VOX_LICENSE_MODE`, how strictly the engine checks its license key, must be exactly `off`, `warn`, or `on`. The engine reads any other value as `on`, and then doesn't start without a valid license key. Leave it out to use the engine's default, `warn`. `teaport doctor` fails a value that isn't one of the three. [The engine license key](/reference/installer/#the-engine-license-key) says what each one does.

<!-- source: brain/teaport_brain/config_schema.toml:2379-2388#76a70acd; cli/teaport:515-524#e4628fc3 -->

## Where secrets live

The secret files live in `~/.config/teaport/`: `llm_key`, `openclaw_token`, `openclaw-talk-token`, `discord_bot_token`, `persona.md`, and `teaport-sip.conf`. The installer creates the directory with mode 700 and writes each secret with mode 600, and it keeps the secrets out of the units and images.

<!-- source: install.sh:4875,5032#999850dd; brain/teaport_brain/config_schema.toml:76,104-105#74b8d898; install.sh:2832-2834,4105-4106,4150-4152#ff1a95ff -->

You edit `persona.md` whenever you like. A repair writes the starter persona only when the file is missing, so your changes to it survive.

<!-- source: install.sh:4885-4898#7403c329 -->

For every secret, an environment variable that is set wins over the file: every reader checks the environment first. A secret that is also set in an env file is a trap, because a new value in the file changes nothing while the variable is set. If you edit the file, remove the matching line from the env file too, or empty its value. The configuration page does this for you: saving a secret writes the file and drops the env-file copy of the same name. The units that read the secret at startup then show as pending, because their environment holds the old value until the restart.

<!-- source: brain/teaport_brain/config_ui.py:57-62#bb168482; brain/teaport_brain/settings.py:45#e8179f7f -->

A new value in a secret file takes hold on its own schedule. The brain reads the large language model (LLM) key once per session, so the next conversation uses it and no restart is needed; the Discord bridge reads its token once at startup, so a new token there needs the usual restart.

<!-- source: brain/teaport_brain/config_ui.py:53-56#b15d56cc -->

## Apply the change

Restart the service that reads the file you changed. The table lists each configuration file, the service that reads it, and what the restart does.

| File | Restart it with | What the restart does |
| --- | --- | --- |
| `/etc/teaport/engine.env` | `sudo systemctl restart teaport-engine` | Reloads the models on the GPU; the brain loses its engine session, a Talk session, and a phone call alike. |
| `/etc/teaport/brain.env` | `sudo systemctl restart teaport-brain` | Ends the live Talk session. A phone call stays up at the gateway; the restarted brain takes the call back and says it lost you for a moment. |
| `~/.config/teaport/teaport-sip.conf` | `teaport sip restart` | Restarts the gateway process; `teaport sip configure` test-registers before it writes a new conf. |
| `/etc/teaport/bridge.env` | `sudo systemctl restart teaport-discord-bridge` | Restarts the bridge. |
| `/etc/teaport/local-audio.env` | `sudo systemctl restart teaport-local-audio` | Ends the local audio session, and the bridge dials the brain again at once. |

<!-- source: brain/teaport_brain/config_schema.toml:61-102#bddd0583; brain/teaport_brain/sip_server.py:45-52#9213415f; install.sh:1969#38ebb95b -->

A change to `wifi-setup.env` needs no restart: the Wi-Fi setup unit reads the file each time it runs, and the unit runs only on request. To fix a new setup password in it and print it for a card, run `teaport setup-card --new-password`; see [teaport setup-card](/reference/cli/#teaport-setup-card).

<!-- source: brain/teaport_brain/config_schema.toml:98-102#a13e1c84; cli/teaport:898-944#8760cc59 -->

On the configuration page, the restart runs the same command two seconds later. The delay gives the brain time to answer the page before it replaces itself, and the timer survives the brain exiting.

<!-- source: brain/teaport_brain/config_apply.py:58-64#77a7cfcd -->

## Set up the language model

Three settings point the brain at its LLM: `LLM_BASE_URL`, the address of an OpenAI-compatible endpoint, which is required; `LLM_API_KEY`, the key for that endpoint; and `LLM_MODEL`, the name of the served model. The installer writes the name the endpoint takes: `openai/gpt-oss-120b` for OpenRouter, `gpt-oss-120b` for any other endpoint. The installer's default endpoint is OpenRouter, `https://openrouter.ai/api/v1`. Groq, `https://api.groq.com/openai/v1`, and Cerebras, `https://api.cerebras.ai/v1`, work too.

<!-- source: brain/teaport_brain/config_schema.toml:232-263#c8ffd4ac; install.sh:4073#286a01da -->

:::caution[gpt-oss-120b: pick who serves it]
On Groq and on Cerebras, `gpt-oss-120b` sometimes breaks down in the middle of a reply, most often right after it used a tool (looked something up, checked the time), and the device says it lost its train of thought. BaseTen serves the same model without that. With OpenRouter as the endpoint and `openai/gpt-oss-120b` as the model, the installer sends OpenRouter to BaseTen first with `LLM_EXTRA_BODY`:

```ini
LLM_BASE_URL=https://openrouter.ai/api/v1
LLM_MODEL=openai/gpt-oss-120b
LLM_EXTRA_BODY={"provider":{"order":["baseten","groq"],"allow_fallbacks":true,"ignore":["cerebras"]}}
```

Groq is second, for when BaseTen does not answer. After those two, OpenRouter picks among the other providers of the model, never Cerebras. The installer writes this only when `brain.env` has no `LLM_EXTRA_BODY`: a value of your own stays, and so does an empty one, which sends no routing. To write it by hand, put it in `brain.env` exactly as shown, on one line.
:::

<!-- source: brain/teaport_brain/config_schema.toml:302-309#6340934a -->

### With the configuration page

1. Open the configuration page as [Change a setting in the configuration page](/guides/configuration/#change-a-setting-in-the-configuration-page) shows.
2. In the language model section, enter your endpoint in `LLM_BASE_URL`.
3. Enter the key in `LLM_API_KEY`. Before it saves the key, the page first sends one request with it: for OpenRouter, the key's own record at `/api/v1/key`, and for any other endpoint, its `/models` list. If the endpoint refuses the key or does not answer, the page says why and saves the key only when you choose **Save anyway**. For an OpenRouter key that works, the page also reads the account's credit at `/api/v1/credits`, or, when OpenRouter does not answer that for the key, the key's own record, where an account that has never paid for credit, with a key that has no limit of its own, counts as having none. When the account has no credit, it saves the key and says that the device can't answer until you add credit on OpenRouter. The page writes the key to `~/.config/teaport/llm_key` and drops any `LLM_API_KEY` copy from the env file, so the new key is the one that applies.
4. Enter the model name in `LLM_MODEL`: `openai/gpt-oss-120b` for OpenRouter. Don't leave it empty with OpenRouter: the default, `gpt-oss-120b`, is a name OpenRouter rejects.
5. Turn on **Show tuning & diagnostics** and check `LLM_EXTRA_BODY`. For `openai/gpt-oss-120b` on OpenRouter, enter the JSON that follows `LLM_EXTRA_BODY=` in the caution in [Set up the language model](/guides/configuration/#set-up-the-language-model) if the field is empty. For any other endpoint, clear the field: the brain sends its value to whichever endpoint you set.
6. Save. The page lists the brain as still running the old values; restart it from the page, or as [Apply the change](/guides/configuration/#apply-the-change) describes.

<!-- source: brain/teaport_brain/config_ui.py:57-62#bb168482; brain/teaport_brain/config_schema.toml:244-263#4b586e90; brain/teaport_brain/ai_account.py:173-183#7532ad3d; brain/teaport_brain/config_ui.py:686-703#3511862a; brain/teaport_brain/ai_account.py:505-540#c7fe96e5; install.sh:4084-4089#6317998f; brain/teaport_brain/services.py:67-79#575eab1f -->

### From the command line

On the device, `teaport key set` takes the key the way the setup page does: it checks the key with the endpoint in `brain.env`, and saves it only if the endpoint accepts it: for the brain and, on a device with OpenClaw and an OpenRouter endpoint, for OpenClaw too, as [One key for OpenClaw too](/guides/configuration/#one-key-for-openclaw-too) describes. Run it as the user the brain runs as:

```bash
teaport key set
```

In a terminal on the device, the command asks for the key without showing it. It also reads the key from standard input, for example `teaport key set < key.txt`; over SSH, use that form, because without a terminal there is no prompt, and your own terminal shows the key as you type it. The next conversation uses the new key; the brain needs no restart. The [teaport key set](/reference/cli/#teaport-key-set) reference lists its options and exit statuses.

<!-- source: brain/teaport_brain/provision.py:139-143,146-195#4d4c2267; cli/teaport:876-896#591dde97 -->

### In the configuration files

1. On the device, set the endpoint and the model in `/etc/teaport/brain.env`:

   ```ini
   # the address of your endpoint
   LLM_BASE_URL=https://openrouter.ai/api/v1
   # the model, by the name the endpoint takes
   LLM_MODEL=openai/gpt-oss-120b
   # OpenRouter only: who serves the model
   LLM_EXTRA_BODY={"provider":{"order":["baseten","groq"],"allow_fallbacks":true,"ignore":["cerebras"]}}
   ```

   Don't leave `LLM_MODEL` unset with OpenRouter: the default, `gpt-oss-120b`, is a name OpenRouter rejects.

2. If you use another endpoint, set `LLM_BASE_URL` to its address and `LLM_MODEL` to the name of the model it serves, and remove the `LLM_EXTRA_BODY` line if there is one.

   <!-- source: brain/teaport_brain/config_schema.toml:254-263#13f1c0f2; brain/teaport_brain/config_schema.toml:302-309#6340934a; install.sh:4084-4089#6317998f; brain/teaport_brain/services.py:67-79#575eab1f -->

3. Write the key to the secret file:

   ```bash
   printf '%s' 'API_KEY' > ~/.config/teaport/llm_key
   chmod 600 ~/.config/teaport/llm_key
   ```

   Replace the following:

   - `API_KEY`: the key your endpoint gave you.

   The mode keeps the file readable only by you, as the installer writes it. A key written this way is not checked, and OpenClaw doesn't get it; [teaport key set](/reference/cli/#teaport-key-set) checks it and, where OpenClaw shares the brain's key, gives it to OpenClaw too.

   <!-- source: install.sh:4150-4152#37da8b7d -->

4. If `brain.env` also sets `LLM_API_KEY`, remove that line or empty its value; the environment wins over the file.
5. Restart the brain as [Apply the change](/guides/configuration/#apply-the-change) describes.

## The included trial credit

A device can ship with a starter key: an OpenRouter key with a small spending limit, so that the device answers before you connect your own account. Provisioning gives the device that key with `teaport key set --starter`, which saves it and then marks it as the starter key in `~/.local/state/teaport/starter_key_sha256`, the run user's state directory: the SHA-256 of the key in hexadecimal, alone on one line. The file holds the hash only, never the key. To mark a key by hand instead, write the file with `printf %s "$KEY" | sha256sum | cut -d' ' -f1 > ~/.local/state/teaport/starter_key_sha256`, where `$KEY` holds the key without a newline; the hash of the key followed by one newline, which `sha256sum` of a key file gives, also counts. Any other key that you save later is your own, and everything in this section stops.

<!-- source: brain/teaport_brain/credit.py:5-14#fc01df58; brain/teaport_brain/credit.py:60#cb5b8dc8; brain/teaport_brain/provision.py:146-195#4e21552e -->

While the device runs on the starter key, the brain reads the key's limit and what is left from OpenRouter, `GET /api/v1/key`, every 30 minutes and after each conversation. The read never holds up a reply, and a read that fails changes nothing. The device warns you at three points:

- When half of the credit is used, set by `TEAPORT_STARTER_HALF_USED`.
- When $1 or less is left, set by `TEAPORT_STARTER_LOW_USD`.
- When nothing is left.

When OpenRouter's answer also has an `effective_budget` with a limit and what is left, the brain judges by whichever has less left, the key's own limit or that budget. Saving a key reads it the same way: a key whose budget is used up is not saved, as with a key that has no credit left.

<!-- source: brain/teaport_brain/credit.py:16-32#673997c1; brain/teaport_brain/ai_account.py:249-255#1b6deadd; brain/teaport_brain/config_schema.toml:1822-1858#3b64f06d -->

The first two are said one time, at the start of a conversation in the room or in Talk, and again at most once a day while they last. They tell you to say "open my settings" and connect your own account. The device does not listen while one plays, and a line that you interrupt anyway is said again at the next conversation. A phone call or the Discord bridge never hears about the trial credit. The configuration page shows the same state as a line in the **AI account** step, and `teaport status` shows it as `trial credit (brain)`.

<!-- source: brain/teaport_brain/credit.py:32-42#bd581a1c; brain/teaport_brain/credit.py:99-102#5b43489c -->

When nothing is left, the device stops answering questions. It does not switch to another model. It says that its trial credit has run out and how to connect your own account; "open my settings" and setup mode still work by voice. After you save your own key, the next conversation answers again.

<!-- source: brain/teaport_brain/credit.py:105-106#58343f27; brain/teaport_brain/services.py:1431-1435#1508a36d -->

## One key for OpenClaw too

On a device with OpenClaw beside the brain, OpenClaw also pays at OpenRouter: for its answers, for memory search, and for web search. All three use the device's key, so the device has one key and one balance. OpenClaw reads the key from its own file, `openclaw-openrouter-key`, beside the brain's key file in `~/.config/teaport`. Its configuration holds only a reference to that file, never the key. The brain writes the file: the key that the brain uses when the language model is on OpenRouter, and otherwise a placeholder that is not a key.

<!-- source: brain/teaport_brain/agent_key.py:1-39#249ab857; brain/teaport_brain/agent_key.py:98-153#c6b901a0 -->

When you save a key on the configuration page, on the setup page, or with `teaport key set`, the brain writes its own key file, then OpenClaw's, and then runs `openclaw secrets reload`, so OpenClaw uses the new key with no restart. If the reload fails, the brain tries again while nobody is talking. After the last try, it restarts the gateway with `openclaw gateway restart --safe`, but only after no conversation has been live for 30 seconds: not in the room, in Talk, or on a phone call. A gateway that is not running reads the file when it starts. The brain also brings the file up to date while nobody is talking, so a change of `LLM_BASE_URL` in `brain.env`, or a key written while the brain was stopped, reaches OpenClaw too.

<!-- source: brain/teaport_brain/ai_account.py:620-635#7d09adc5; brain/teaport_brain/agent_key.py:228-264#3b265dc1; brain/teaport_brain/agent_key.py:384-564#5871b40b -->

To give OpenClaw a key of its own for its answers, save it in OpenClaw, for example with `openclaw models auth paste-api-key --provider openrouter`. That replaces the reference for OpenClaw's answers only. Memory search and web search stay on the device key, because another account might not offer them. `teaport status` shows where OpenClaw stands as `OpenClaw key`.

<!-- source: brain/teaport_brain/agent_key.py:297-346#51fe85bd; cli/teaport:184-208#8329aa39 -->

The file exists only where the installer set up OpenClaw on the same device. A gateway on another host (`gateway.mode` is `remote`) or a NemoClaw sandbox can't read the device's files, so it gets no file, and it keeps its own keys.

<!-- source: install.sh:3424-3478#ef719aeb -->

## Web search

On a device with OpenClaw beside the brain, the installer sets up web search for you. It makes Perplexity's `perplexity/sonar` model OpenClaw's search provider, through OpenRouter, on the device key, and installs OpenClaw's Perplexity plugin for it, at the version of the OpenClaw that runs it. Perplexity answers a search with a short summary and its sources, at about half a cent a search on that key's balance.

<!-- source: install.sh:3565-3581#17e2329e -->

The installer sets the provider only when you have not chosen one: OpenClaw has no search provider set, and no plugin has search settings of its own. A provider that you chose stays, and the installer does not install the plugin for it. A device installed without a key gets web search and memory search too: they work after you save a key, and the brain then builds the memory index one time, while nobody is talking. Where the brain uses another service, the installer leaves OpenClaw's search as it is. A later run of the installer keeps its own setting up to date.

<!-- source: install.sh:3657-3733#f6418942; brain/teaport_brain/agent_key.py:384-564#5871b40b -->

Your OpenRouter account must allow the Perplexity provider. When you limit the account to some providers in OpenRouter's settings, add Perplexity, or every search fails. See [teaport says it can't search the web right now](/guides/troubleshooting/#teaport-says-it-cant-search-the-web-right-now).

## What's next

- [Settings reference](/reference/settings/), for every setting, its default, and the file it lives in.
- [Set up phone calls](/guides/phone-calls/), for the SIP line and its configuration file.
- [Troubleshooting](/guides/troubleshooting/), when a change does not behave as you expected.
