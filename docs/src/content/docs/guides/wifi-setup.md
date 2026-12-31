---
title: Connect the device to Wi-Fi
description: Join the device to a Wi-Fi network through its temporary setup network, from a phone.
---

If the device has no internet connection, put it in setup mode: it opens a temporary setup network and a page that connects it to Wi-Fi. You join that network from a phone, pick your Wi-Fi network, and type its password; the device does the rest. The whole flow runs on the device, so it works with no internet and no cloud model.

<!-- source: brain/teaport_brain/wifi_setup.py:3-5#91575268 -->

## Before you begin

- The device is powered on and has no internet connection over Wi-Fi.
- A phone.
- The paper insert that shipped with the device, if you have it: it prints the setup network's name, its password, and a QR code. On a Teaspoon AI device the insert has no login for the device: you create the login on the setup page, as [Create your login](#create-your-login) describes.

<!-- source: brain/teaport_brain/provision.py:24-26#b71000d2; brain/teaport_brain/provision.py:234#64e25256 -->
- To start by voice, a microphone and a speaker on the device through the local-audio audio bridge. See [Use a microphone on the device](/guides/local-audio/).

## Put the device in setup mode

Say "set up Wi-Fi" or "connect to Wi-Fi" at the device. While the device has no internet, either phrase starts setup mode without the agent: the device asks whether to go into setup mode, and after you say yes, it opens its setup network and says that it is in setup mode.

<!-- source: brain/teaport_brain/wifi_voice.py:5-13#039c023d; brain/teaport_brain/wifi_voice.py:735-737,1071#aced4884; brain/teaport_brain/config_schema.toml:150#c71fe78e -->

With `TEAPORT_SETUP_ON_FIRST_BOOT` on, a new device does this by itself. When it has never
been online and still has no internet a minute after it starts, it goes into setup mode
without a wake word or a question, and it introduces itself first. The device says nothing
while its start-up logo shows: the logo means the device isn't ready yet, so it introduces
itself after the logo is gone, and anything said in the room while the logo shows goes
unanswered. If the logo stays on the screen, the logo ends by itself after at most 15
minutes, and the device introduces itself then. From the moment it decides to go into setup mode, a screen shows "Getting
ready" under the title "Setup mode" until the setup network's details replace it. A device with no microphone at all skips the voice: it starts the setup network
within seconds when its microphone service isn't enabled or the microphone's sound card isn't
plugged in, and otherwise about a minute later. The screen shows the way.
If you cancel, it tells you to say "set up Wi-Fi" to try again, and it starts by itself
again only at the next start-up. A setup you start by voice in the first minute counts as
that start-up's try. The first time the device is online, it stops doing this for good; if
that happens during setup mode, for example when you plug in a network cable, it leaves
setup mode by itself.

<!-- source: brain/teaport_brain/first_boot.py:28-48#253de467; brain/teaport_brain/first_boot.py:502-557#37b2bc67; brain/teaport_brain/first_boot.py:315-322#2313f429; brain/teaport_brain/agent_ready.py:20-26#ad290bf4; brain/teaport_brain/display.py:110-111#6c6b6291 -->

### How a new device gets set up

What a new device does at start-up depends on whether it has a microphone and a speaker,
and on whether it is online a minute after it starts:

| | Online at start-up | Offline at start-up |
|---|---|---|
| **With a microphone and a speaker** | It never goes into setup mode by itself. To add your AI account, say "open my settings". | It goes into setup mode, introduces itself, and tells you what to do. The screen shows the setup network. |
| **Without a microphone** | It never goes into setup mode by itself. To add your AI account, open the settings from your phone, as [Open the settings without your voice](/guides/configuration/#open-the-settings-without-your-voice) shows. | It starts the setup network without a voice, within seconds when the microphone's sound card isn't plugged in or its service isn't enabled. The screen shows "Getting ready", then the setup network's name, its password, and a QR code. |

How each one recovers:

- **Online at start-up**: nothing needs recovering. To move the device to a Wi-Fi network
  later, say "set up Wi-Fi", or use the Wi-Fi section of the settings.
- **Offline, the first time**: a device that has never been online and has no network to
  go back to keeps its setup network up until a phone joins a network through it. There is
  no time limit to miss.
- **Offline, with a network to go back to** (for example, a network with no internet): the
  10-minute limit applies, as [If nothing has connected after 10
  minutes](#if-nothing-has-connected-after-10-minutes) describes. A device with a microphone
  then tells you to say "set up Wi-Fi". A device without one shows "Timed out" on its
  screen, and to unplug it and plug it back in: it tries again at its next start-up, for as
  long as it has never been online.

<!-- source: brain/teaport_brain/wifi_setup.py:210-218#9fc1802f; brain/teaport_brain/first_boot.py:28-48#253de467; brain/teaport_brain/first_boot.py:502-557#37b2bc67 -->

<!-- source: brain/teaport_brain/wifi_voice.py:141-145#3b3a158c; brain/teaport_brain/first_boot.py:243-265#09ec2e2b; brain/teaport_brain/wifi_voice.py:771-779#4eeee6c0 -->

If the device is already online, the phrase is ordinary speech. The agent hears it and can start the same procedure with its Wi-Fi setup tool; ask the agent to run it. If no model is set up yet, there is no agent to ask, so the phrase starts setup mode online too.

<!-- source: brain/teaport_brain/config_schema.toml:1802-1809#389fa64a; brain/teaport_brain/wifi_voice.py:1194-1198#e2d218b7 -->

## Join the setup network

A device with a screen shows, under the title "Setup mode", the setup network's name, its password, and an address to open, with a QR code beside them when the screen can draw one. The device tells you what to do in the same order:

1. Join the setup network from your phone. With a QR code on the screen, open the phone's camera app and point it at the code. Otherwise, join the network shown on the screen, named `teaport-XXXX` (`teaport` plus the last four characters of the device's Wi-Fi MAC address, for example `teaport-ab12`), and type the password shown on the screen.
2. In the phone's browser, go to the address on the screen. It is usually `http://teaport-XXXX.local`, or `http://10.42.0.1`, which always works.
3. Go through the steps on the setup page, and tap **Connect** on the last one. The setup network goes down and the device joins yours.

Say "repeat" to hear the network's name, the password, and the address read out. A device without a screen reads them out when setup mode starts. On a new device, the screen can come on a little after the setup network, so the device first waits up to 20 seconds for it, counted from when the start-up logo is gone; say "repeat" to hear the details without waiting. If the screen comes on later than that, it still shows the details, with the QR code when the screen can draw one, and the device tells you, one time, to look at it. Some phones open the page on their own after they join the setup network; if yours does not, use the address.

<!-- source: brain/teaport_brain/wifi_voice.py:368-416#ee53e5c4; brain/teaport_brain/wifi_voice.py:1228#d902fb7c; brain/teaport_brain/wifi_setup.py:1625-1637#5198d7ad; brain/teaport_brain/wifi_setup.py:1893-1894,1714-1722#9e65e696; brain/teaport_brain/wifi_setup.py:1895-1915#59a30196; brain/teaport_brain/wifi_voice.py:91-103,952-1003,1228-1229#4058c5e7; brain/teaport_brain/wifi_setup.py:179-181#4b966a03; brain/teaport_brain/wifi_setup.py:22-26#8149162a -->

If you start setup by voice, the screen shows its words in the language that the device speaks; if you start it another way, in English. After you tap **Connect** on the setup page, the screens that follow are in the page's language. Network names appear as they are written. This depends on fonts for other scripts on the device: a device without them shows the words in English and drops the characters outside ASCII from a network's name, for example "Cafe" for "Café". If that changes the setup network's name and a QR code is on the screen, the screen shows "(scan the code)" in place of the name.

<!-- source: brain/teaport_brain/wifi_setup.py:1250-1254#ccf7af71; brain/teaport_brain/wifi_setup.py:1457#3f54bcf1; brain/teaport_brain/wifi_setup.py:1739-1743#14cffbaa; brain/teaport_brain/wifi_setup.py:1714-1722#3fac10d1; brain/teaport_brain/display.py:185-198,217-218#f3e8f797; brain/teaport_brain/wifi_setup.py:183-190#f5be084a; brain/teaport_brain/wifi_voice.py:818-823#cebe7db2 -->

The setup network uses WPA2. Its password is the one printed on the paper insert, stored on the device as `WIFI_SETUP_PASSWORD` in `/etc/teaport/wifi-setup.env`. Without that stored password, the device makes a fresh random one for each run: twelve characters in three groups of four, for example `k7mq-x4tn-p9wr`, lowercase letters and digits without look-alikes or sound-alikes (no 0 or o, no 1, l or i, no q). The hyphens are part of the password; type it as the screen shows it. The screen shows it, and the device reads it out, character by character with "dash" between the groups, when it has no screen or you say "repeat". A password for the paper insert should use the same grouped form: `teaport setup-card --new-password` makes one, stores it, and prints what goes on the insert (see [teaport setup-card](/reference/cli/#teaport-setup-card)).

<!-- source: brain/teaport_brain/wifi_setup.py:7-12,165-172#e06919a7; brain/teaport_brain/config_schema.toml:98-101#61c30a35; install.sh:5471-5475#0fa4dad8 -->

## Go through the setup page

The setup page shows one step per screen, with a "Step n of N" counter at the top and **Back** and **Continue** buttons at the bottom. The steps come in this order, and the page shows only the ones the device needs:

1. The device's voice, as [Choose the device's language and voice](#choose-the-devices-language-and-voice) describes.
2. **Read the license**, as [Accept the license](#accept-the-license) describes.
3. **Create your login**, as [Create your login](#create-your-login) describes.
4. **AI account**, an optional step, as [Connect your AI account](#connect-your-ai-account) describes.
5. Your Wi-Fi network: pick it from the list, or tap **Other (hidden) network** and type its name.
6. Your Wi-Fi password. If the network you picked is open, the step says so and has no password field. The last step has **Connect** in place of **Continue**.

If a step is missing something, such as a password that is too short, the step says what, and **Continue** doesn't move on. The steps are parts of one form: the page sends your choices to the device only when you tap **Connect**. In a browser without JavaScript, the page shows all the steps on one long form.

<!-- source: brain/teaport_brain/wifi_setup.py:30-32#4c80392d; brain/teaport_brain/wifi_setup.py:429-433#d75b28f6; brain/teaport_brain/wifi_setup.py:536-576#94cce87a; brain/teaport_brain/wifi_setup.py:924-958#2ba10b0b; brain/teaport_brain/wifi_setup.py:633#a7a87164; brain/teaport_brain/wifi_setup.py:638#0b369915; brain/teaport_brain/wifi_setup.py:971-978#3500c419 -->

## Choose the device's language and voice

The setup page opens in your phone's language; the menu at the top of the first step changes it. The page's language is also the language the device speaks after setup: English, Spanish, Italian, or Chinese (Mandarin). A line on the first step names it. For a language the device can't speak yet, the page and the screens stay in that language, the device speaks English, and the line says so.

The voice step lists the voices of that language, by name: 28 for English, American and British, women's and men's; 3 for Spanish; 2 for Italian; 4 for Chinese. The first is chosen unless you pick another. Tap the play button next to a voice to hear a short sample on your phone, and tap it again to stop. A voice without a sample has no play button.

The device takes the voice when it's online through the network you picked. It switches to it straight away, so it tells you it's connected in that language, and it keeps the voice after a restart. It does this only while no voice has been chosen on the device, the case on a new device. The page has no voice step when a voice is already chosen, when the page's language has no voices, or when the device can't read its settings file. Setting up Wi-Fi again later, from a phone in another language, doesn't change the voice. To change it later, use **Voice** in the settings, as [Change the device's voice](/guides/configuration/#change-the-devices-voice) shows.

<!-- source: brain/teaport_brain/box_voice.py:10-31#a1e3fe1b; brain/teaport_brain/voices.py:60-78#d4b5a680; brain/teaport_brain/wifi_setup.py:566#7126c359; brain/teaport_brain/wifi_setup.py:982-1001#3bf1699f; brain/teaport_brain/wifi_setup.py:597-606#faba5e2a; brain/teaport_brain/box_voice.py:100-110#a7044877 -->

## Accept the license

On a device that ships ready to set up, such as a Teaspoon AI device, the setup page has a **Read the license** step before **Create your login**. It shows the full text of the engine license, the license of the device's speech engine. On a release that comes with the commercial license terms, the step is called **Read the license and terms**: it shows the engine license and then the commercial license terms, and you accept both with one checkbox. The step also says that if you don't want to accept them, you can return a device that you bought from Teaspoon AI within 21 days after delivery for a full refund. Setup finishes only after you accept: the page doesn't connect to your Wi-Fi network until you do. Nothing else waits for it: the speech engine works from the start, under the license key that the device shipped with. A device that you installed yourself never shows this step, because you accepted the license when you ran the installer.

<!-- source: brain/teaport_brain/wifi_setup.py:57-68#1db5d864; brain/teaport_brain/wifi_setup.py:750-832#b030d335; brain/teaport_brain/owner_license.py:12-13#cd6cbfcb -->

To accept the license on the setup page, follow these steps:

1. Read the license under **Read the license**, or the license and the commercial license terms under **Read the license and terms**. Each text scrolls.
2. Under **Your email address**, type your email address. Teaspoon AI records who accepted the license with it.
3. Choose **Personal use** or **A business**, for what you use the device for. With the commercial license terms, a business also types **Company name**, **Your name** and **Your role**, and selects the checkbox that says you're authorized to accept these terms for the company.
4. Select the checkbox that says you accept the engine license and the commercial license terms, or, on a release without the terms, that you have read the engine license and accept it.
5. Tap **Continue**, go through the other steps, and tap **Connect** on the last one.

The setup network has no internet, so the device keeps your acceptance and sends it to Teaspoon AI itself after it is online, within about 15 minutes. Teaspoon AI records your email address, whether the device is for personal use or for a business, the license version and the exact text that you accepted, and a hash of the device's serial number. With the commercial license terms, it also records their version and exact text, and for a business, the company's name and your name and role. For personal use, it records no name. The device keeps its own copy of the record, readable only by root, as [The engine's license](/reference/licenses/#the-engines-license) describes.

<!-- source: brain/teaport_brain/license_accept.py:10-13,31-36,38-54,61-64#b9bde398; packaging/deb/teaport-license-owner.timer:12-13#8d460fc9 -->

Then the device links your acceptance to its license key, which records you with Teaspoon AI as the device's owner. It can do that only when it holds its license key file and the link secret that came with it. While a device doesn't hold both, your acceptance stays recorded but not linked, and the device links it as soon as it has them. Setup is finished when the link is made.

<!-- source: brain/teaport_brain/license_link.py:5-15#9af1cd84; brain/teaport_brain/license_link.py:34-37#7fc5e06d -->

After you tap **Connect**, the page says that it is saving your login and license, and then that the device is joining your network. The setup network has no internet, so the device keeps your acceptance right away, from the copy of the license that the page showed you, and doesn't wait for Teaspoon AI's license server.

<!-- source: brain/teaport_brain/license_accept.py:38-47#ddf1ecef -->

If the device doesn't accept the form, it doesn't start the join: the setup page opens again on the **Read the license** step, with the reason on that step. The page keeps the network that you picked, but not what you typed: type the rest again, including your Wi-Fi password, and pick your voice again if you chose another one. Then go through the steps to **Connect**:

- If the page asks you to select the checkbox, to enter your email address, or to choose personal use or a business: do that.
- If the page asks for the company's name, your name and your role, or to confirm that you're authorized to accept the terms for the company: do that.
- If the page says that the license changed while you were reading it: it shows the new text, with the current commercial license terms. Read them, and accept them again.
- If the page says that the license is already accepted on the device, and that acceptance can still be replaced, as it can while the device has no login: the step stays, and shows whose acceptance is recorded, as [If the license is accepted with someone else's email address](#if-the-license-is-accepted-with-someone-elses-email-address) describes. Its fields are optional now: leave them empty to keep that acceptance, or fill them in to put yours in its place.
- If the page says that the license is already accepted, and the acceptance can't be replaced: the step goes away, and the page opens on its first step with the reason. Go through the steps for the Wi-Fi alone.

If the device has no copy of the license to show, the step says that setup finishes when you accept the license in the settings, after the device is online. The device connects to your Wi-Fi network without it, because it needs the internet to get the license, and setup stays unfinished until you accept it. See [Accept the license in the settings](/guides/configuration/#accept-the-license-in-the-settings).

<!-- source: brain/teaport_brain/wifi_setup.py:1470-1487#022701db; brain/teaport_brain/wifi_setup.py:1549-1570#c73c8c2c; brain/teaport_brain/wifi_setup.py:960-967,975#8a9ab6fc; brain/teaport_brain/owner_license.py:86-103#b7c71dd6 -->

### If the license is accepted with someone else's email address

Until setup finishes, the step shows whose acceptance is recorded. It shows the email address with the part before the `@` hidden, except for its first and last character, one `*` for each character in between: `owner@example.com` shows as `o***r@example.com`. If that isn't your address, someone or something on the device accepted the license before you. The hidden address is only a hint: a different address can look the same. If you're unsure, contact support.

<!-- source: brain/teaport_brain/license_accept.py:564-601#96d21c2b; brain/teaport_brain/wifi_setup.py:750-823#47b0bd8d -->

While the device has no login yet, you can put your own acceptance in its place: type your email address in the step, choose personal use or a business (for a business, with the company's name, your name and role, and the checkbox that you're authorized), select the checkbox, and tap **Connect** on the last step. After you create your login, only that login can replace it, through `sudo`, as the next section shows; nothing that runs without your password can. [Security model](/reference/security/#the-window-before-the-link) describes this window.

<!-- source: brain/teaport_brain/license_accept.py:14-27#28616033; brain/teaport_brain/license_accept.py:647-668#40b09503; brain/teaport_brain/wifi_setup.py:1476-1487#418c7055 -->

If the acceptance on a linked device isn't yours, contact Teaspoon AI. Support sends you the commands that you run on the device with your login, to accept the license in place of the other acceptance and link yours to the device's key, as [Security model](/reference/security/#the-window-before-the-link) shows. The device's link secret proves that you hold the device: holding the device outranks any record.

If the setup page or the settings say that the device's license link was lost, someone linked its license key with a copy of the device's secret. If they say that the link failed, the device's secret never linked, for a reason that only support can see. Either way, contact Teaspoon AI support: after checking that the device is yours, support gives you a recovery code, which you type on the device with your login, as [Security model](/reference/security/#the-window-before-the-link) shows.

To change the email address after the link, contact Teaspoon AI the same way. When the device changes owners, the new owner accepts the license during their own setup.

## Create your login

On a device that ships ready to set up, such as a Teaspoon AI device, the setup page has a **Create your login** step, after **Read the license**. The login lets you sign in to the device from a computer, with SSH, and run administrator commands with `sudo`. Its username is always `teaport`; you choose only the password. On a Teaspoon AI device, nobody can sign in until you create it. A device that you installed yourself never shows this step.

<!-- source: brain/teaport_brain/wifi_setup.py:42-56#de9e3f82; brain/teaport_brain/wifi_setup.py:723-749#ded1e117; brain/teaport_brain/wifi_setup.py:1851#ad104058 -->

The step is required while the device has no login: the page doesn't connect to your Wi-Fi network until the login is created. If the device can't reach the helper that creates the login, the page shows no step, and the device still connects. If the helper fails because of a problem on the device, not with your password, the page says that you can connect now: from then on, until setup mode ends, you can leave the login fields empty and go on to **Connect**. After a failure like that, the settings offer the step later, as [Create your login in the settings](/guides/configuration/#create-your-login-in-the-settings) shows. If the step appears in neither place, see [You can't sign in to the device](/guides/troubleshooting/#you-cant-sign-in-to-the-device).

<!-- source: brain/teaport_brain/wifi_setup.py:1488-1500#117a58ee; brain/teaport_brain/wifi_setup.py:937-940#cde78010; brain/teaport_brain/wifi_setup.py:552-556#d0e643c0; brain/teaport_brain/owner_login.py:140-144#3acb30a5 -->

To create your login on the setup page, follow these steps:

1. Under **Choose a password**, type a password of at least 12 characters. Spaces and letters from any language are fine; invisible or control characters are not. The longest password is 256 bytes: 256 unaccented letters, for example, or 85 Chinese, Japanese, or Korean characters. An accented letter, such as é, takes 2 bytes.
2. Under **Type it again**, type the same password.
3. Save the password now: write it down, or keep it in a password manager. To see what you typed, select **Show password** under the login fields. If your phone suggested the password, save it yourself: the window a phone opens for a setup page might not save passwords, and the device can't show the password again later.
4. Tap **Continue**, go through the other steps, and tap **Connect** on the last one.

<!-- source: brain/teaport_brain/wifi_setup.py:736-747#aac34606; brain/teaport_brain/owner_login.py:50-53#b0c38e9f -->

When you tap **Connect**, the page also sends your phone's time zone. The device takes it while it still has the time zone it shipped with, so it tells the time in your time zone after setup. See [Set the time zone](/guides/configuration/#set-the-time-zone).

<!-- source: brain/teaport_brain/wifi_setup.py:69-72#b5a153d2 -->

The device creates the login as soon as you tap **Connect**, before it leaves the setup network, because this needs no internet. The page that says the device is joining your network also says that your login is ready. After the device is online, sign in from a computer on the same network:

```bash
ssh teaport@DEVICE_NAME.local
```

Replace `DEVICE_NAME` with the device's name, for example `teaport`. `sudo` asks for the same password.

<!-- source: brain/teaport_brain/wifi_setup.py:1488-1501#805833b3; brain/teaport_brain/wifi_setup.py:1038-1059#0a1b70d5; brain/teaport_brain/wifi_setup.py:1572-1587#a5691f6b; brain/teaport_brain/login_apply.py:98-101,122-123#1dd88d3a; brain/teaport_brain/login_apply.py:174-185#020cf4bc; brain/teaport_brain/login_apply.py:309-313#57a7a7ce -->

If the device can't create the login, it doesn't start the join: the setup page opens again on the **Create your login** step, with the reason on that step, and the device stays in setup mode. The page keeps the network that you picked. Type both login passwords and your Wi-Fi password again, paste your AI account key again if you pasted one, pick your voice again if you chose another one, and go through the steps to **Connect**:

- If the passwords don't match, or the password is too short or too long, or it has a character that isn't allowed: fix the password.
- If the page says that the device already has a login: the step goes away, and the page opens on its first step with the reason. Go through the steps for the Wi-Fi alone. If you didn't create that login, see [The device already has a login](/guides/troubleshooting/#the-device-already-has-a-login).
- If the page says that it couldn't create your login and that you can connect now: try again, or leave the login fields empty and go on to **Connect**, and create the login later in the settings. The next try usually finishes one that stopped partway. If the device then says that it already has a login, or the step doesn't come back, see [The device already has a login](/guides/troubleshooting/#the-device-already-has-a-login).

<!-- source: brain/teaport_brain/wifi_setup.py:1470-1501#446b9f2b; brain/teaport_brain/wifi_setup.py:867-874#1feecdae; brain/teaport_brain/owner_login.py:62-79#622d193b; brain/teaport_brain/login_apply.py:26-38#47ab3ecd -->

## Connect your AI account

When the device's language model endpoint is OpenRouter, the setup page also has an optional **AI account** step. To keep the account the device has now, leave the key empty and tap **Continue**. To use your own OpenRouter account, paste a key from that account under **OpenRouter key**.

A device that still runs on the trial credit it shipped with has no AI account step, and doesn't offer the OpenRouter sign-in after setup either. The credit answers you first, and the device tells you to connect your own account as the credit runs low, as [The included trial credit](/guides/configuration/#the-included-trial-credit) describes.

The setup network has no internet, so the device checks the key after it joins your network and is online. It saves the key only if OpenRouter accepts it, and on a device with OpenClaw, OpenClaw uses it too, as [One key for OpenClaw too](/guides/configuration/#one-key-for-openclaw-too) describes. When it says that it is connected, it also says whether your AI account is connected, and, if your OpenRouter account has no credit yet, that you need to add some on OpenRouter's website before it can answer. If the key did not work, the device keeps the account it had; say "open my settings" to try again from your phone, as [Open the settings from your phone](/guides/configuration/#open-the-settings-from-your-phone) shows.

Signing in to OpenRouter instead of pasting a key does not work in setup mode: neither the phone nor the device can reach the internet there. When the device offers the sign-in afterwards (it has a settings site, its endpoint is OpenRouter, and it has no key at all), the step says so: leave the key empty, and when the device is online it offers the sign-in by itself, or you can say "open my settings", as [Connect your OpenRouter account](/guides/configuration/#connect-your-openrouter-account) shows.

<!-- source: brain/teaport_brain/wifi_setup.py:675-695#a13d1f32; brain/teaport_brain/ai_account.py:685-699#7a77b405 -->

<!-- source: brain/teaport_brain/wifi_setup.py:669-672#85aa669c; brain/teaport_brain/wifi_setup.py:1753-1766#3ae9aa03; brain/teaport_brain/wifi_setup.py:1258-1263#259655e3; brain/teaport_brain/wifi_setup.py:1538#e6d51788; brain/teaport_brain/wifi_setup.py:1972-1983#b1348e6a; brain/teaport_brain/wifi_setup.py:2009-2012#91a8d6c9; brain/teaport_brain/wifi_voice.py:146-157#457019ed; systemd/teaport-wifi-setup.service.in:39-43#ddd3d10e -->

## If the device connects

The page tells you that the device is joining your network, so switch your phone back to it. On a device with a settings site, the page also gives the address where you can open the device's settings later, without your voice, as [Open the settings without your voice](/guides/configuration/#open-the-settings-without-your-voice) shows. The device leaves setup mode and says that it is connected to your network and online again; a screen shows "Connected to" and the network's name under the title "Wi-Fi" for a few seconds.

On a device with a microphone kit, the screen also shows the phrase that wakes the device, for example "despierta" for Spanish, under the network's name, if the screen can draw the phrase as it is written and it fits on one line. A phrase in a script that the device has no font for doesn't show. On a new device, or one whose language setup has set, the device says it too: "To talk to me, say …". The phrase is the one for the language that the device speaks after setup; see [Wake words](/guides/local-audio/#wake-words).

<!-- source: brain/teaport_brain/wifi_setup.py:1032-1035#cf0249a1; brain/teaport_brain/wifi_setup.py:1038-1059#0a1b70d5; brain/teaport_brain/wifi_setup.py:1156-1165#2a12edee; brain/teaport_brain/wifi_setup.py:1940-1951#dcb82a3c; brain/teaport_brain/wifi_voice.py:1099-1109#13164b7b -->

## If the join fails

The device drops the network profile it tried, the setup network comes back, and the page says what failed. Pick the network and type its password again.

<!-- source: brain/teaport_brain/wifi_setup.py:28-29#50476f67 -->

## If nothing has connected after 10 minutes

The device leaves setup mode on its own, undoes a half-finished join, and restores the connection it had before. This limit applies only when the device had a connection to go back to. A device that has never been online, with `TEAPORT_SETUP_ON_FIRST_BOOT` on and no connection to go back to, keeps its setup network up until a phone joins a network through it, however long that takes: nothing else ends it but a cancel. If the setup service stops responding for 10 minutes, systemd stops it, and the device restores the previous connection the same way.

<!-- source: brain/teaport_brain/wifi_setup.py:79-85#d4ac659c; systemd/teaport-wifi-setup.service.in:85-92#24052372 -->

## Leave setup mode

Say "cancel" at the device while it is in setup mode, stop it from the configuration page, or run this on the device:

```bash
sudo systemctl stop teaport-wifi-setup
```

The device takes the setup network down, undoes a half-finished join, and restores the previous connection.

<!-- source: systemd/teaport-wifi-setup.service.in:73-75#70ebb3ad; brain/teaport_brain/wifi_setup.py:1831#21bb505f -->

## What's next

- [Use a microphone on the device](/guides/local-audio/), for the spoken phrase.
- [Settings reference](/reference/settings/), for the Wi-Fi setup settings, including the setup-network password.
- [Troubleshooting](/guides/troubleshooting/), if the device does not come online.
