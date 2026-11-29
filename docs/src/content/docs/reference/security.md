---
title: Security model
description: Which accounts teaport runs as, what each root helper may do, and how the owner's login is created once.
---

teaport's services run as an ordinary user, the run user, not as root. The agent runs as
that user too. So anything the run user can do, a compromised agent can do as well. This
page describes the few things the run user can ask root to do, and how the device's
administrator login comes to exist.

## The run user and root

The brain, the engine, Wi-Fi setup, and the agent run as the run user. That user can't
change system files or other users by itself. For the few changes it needs, it calls a
root helper through `sudo`, one rule per helper. Each helper is a small script, owned by
root, in `/usr/lib/teaport/`. It runs on the system Python, never the brain's own
environment. The `teaport-brain` package installs the helpers, and
`/usr/lib/teaport/sudoers-sync` writes their rules into `/etc/sudoers.d/teaport-config`.

<!-- source: packaging/deb/sudoers-sync:5-14#eb622997; packaging/deb/sudoers-sync:87-114#d74ff054; packaging/nfpm.yaml:86,95,104,115,122#a3ce367d -->

| Helper | What the run user can ask it to do |
| --- | --- |
| `config_apply.py` | Write one of the settings files in `/etc/teaport/`, and restart or stop a teaport service. |
| `wifi_apply.py` | Change the Wi-Fi: the setup network, joining a Wi-Fi network, and putting the old one back. It takes Wi-Fi requests only. |
| `login_apply.py` | Create the owner's login, one time only, on a device that ships ready to set up. |
| `license_accept.py` | Record the owner's acceptance of the engine license, from the email address they typed, while setup is unfinished: one time, or again in place of the first until it is linked. |
| `license_link.py` | Link the recorded acceptance to the device's license key, while setup is unfinished. |

Each helper refuses any request outside that list. A helper that takes a password reads
it on standard input, never on a command line, where any user could read it.

<!-- source: brain/teaport_brain/login_apply.py:43-45#5955915f; brain/teaport_brain/wifi_apply.py:28-30#b0c60a6e -->

The settings in `/etc/teaport/` are written on the run user's behalf, so no command
that runs as root takes its environment from them.

<!-- source: systemd/teaport-wifi-setup-net.service.in:9-13#e760f30b; brain/teaport_brain/config_apply.py:37-41#cd855526 -->

The run user's only other rights come through polkit: it can scan for Wi-Fi networks,
and it can start `teaport-update.service`, the root unit that `teaport update` starts.
That unit takes no arguments and reads from the release manifest what to install, so
the run user decides when an update runs, never what it installs. An update doesn't
need the run user to have `sudo`.

<!-- source: packaging/wifi-setup/50-teaport-wifi-setup.rules.in:9-19#a6b65275; packaging/deb/sudoers-sync:15-20#2bf6c0cf; packaging/deb/sudoers-sync:64-79#dd65fc86 -->

## The owner's login

The run user must never be able to make itself an administrator. So a device that
ships ready to set up has no login at all, and the owner creates it during setup: an
account named `teaport` with a home folder, a Bash shell, and `sudo` rights. It is
never the run user's own account.

<!-- source: brain/teaport_brain/login_apply.py:104-105#1c1c90ab; brain/teaport_brain/login_apply.py:314-315#5f08f622; brain/teaport_brain/login_apply.py:250-254#57a7a7ce -->

`login_apply.py` creates it one time only, and only on a device that asked for it:

- The step that prepares a device for shipping writes a pending marker,
  `/var/lib/teaport-owner/pending`, in a folder only root can open. The marker means
  that the device has no owner login yet. It is outside every folder the run user can
  write, including `/etc/teaport` and teaport's state folder. Neither the installer nor
  the package writes it.
- Without the marker, the helper creates nothing. A device that you install yourself
  never has one, so it never offers the step.
- A marker that the run user could have written, in a folder it can write or owned by
  another user, counts as no marker.
- Without the marker, an existing `teaport` account is the owner's, and the helper
  refuses. It removes the marker when it creates the login.
- If a step fails, the helper undoes the steps before it. While the marker is there, a
  `teaport` account that is plainly what a create left behind, for example after a
  power cut between its steps, is finished by the next create: no password was ever set
  on it, its full name is `Teaport owner`, and its home folder is missing or is its own
  folder with no `.ssh` in it. The next create makes the home folder if it has none (as
  a new account gets one, from `/etc/skel`, with the mode that `/etc/login.defs` sets),
  gives the account its `sudo` rights, sets the password last, and removes the marker.
- Any other `teaport` account, marker or not, is someone's login: the helper refuses,
  and the owner sees that the device already has a login. An account that someone
  prepared, with a password or SSH keys of their own, is never handed to the owner.
- The helper also refuses when a group named `teaport`, or a `/home/teaport` folder,
  exists without the account: the new account can't get a group of its own name, and a
  folder it didn't make isn't its to take over. The device then doesn't offer the step.

<!-- source: brain/teaport_brain/login_apply.py:16-28#47ab3ecd; brain/teaport_brain/login_apply.py:175-196#84310eeb; brain/teaport_brain/login_apply.py:218-245#5edb85ef; brain/teaport_brain/login_apply.py:302-357#f0dd833c -->

The helper finishes what it starts. It blocks every signal it can, and it runs the
create in a process of its own session, apart from the one that `sudo` started. `sudo`
can end its command, for example when the run user sends `sudo` an alarm signal, and
then stops the command's whole process group with `SIGKILL`; the create goes on
regardless, through to removing the marker. The create still belongs to the service
that asked for it, though, and takes about a second: stopping that service (after its
stop timeout), the out-of-memory killer, a restart of the device, or a power cut can
stop it partway. The next create usually finishes what it left, when that is plainly a
leftover; see [The device already has a login](/guides/troubleshooting/#the-device-already-has-a-login)
for when it doesn't. The helper leaves no core dump that could hold the password.

<!-- source: brain/teaport_brain/login_apply.py:51-63#e5e125ca; brain/teaport_brain/login_apply.py:411-446#57ad4d30; brain/teaport_brain/login_apply.py:385-390#e61abdcf; brain/teaport_brain/login_apply.py:457-460#701bd93e -->

The password goes from the setup page or the settings to the helper, and from the
helper to `chpasswd` on standard input. It is never written to a log, the journal,
the Wi-Fi setup status file, an error message, or a command line. Where `sudo` can log what its commands read
(classic `sudo`, with input logging on), the helper's `sudo` rule says `NOLOG_INPUT`, so
`sudo` doesn't keep the password. `sudo-rs`, which newer Ubuntu releases use, has no such
logging and doesn't accept the tag, so the rule leaves it out there. On its way it is held in a wrapper that hides it from an error report
that prints variables. A password is at
least 12 characters and at most 256 bytes, without control or invisible characters.

<!-- source: brain/teaport_brain/login_apply.py:43-49#5f5b4325; brain/teaport_brain/owner_login.py:6-13#c2bc1e2d; brain/teaport_brain/root_helper.py:16-38#8e6425a9; packaging/deb/sudoers-sync:94-106#b51d41a8; brain/teaport_brain/login_apply.py:105-109#831554ec; brain/teaport_brain/login_apply.py:149-160#020cf4bc -->

The setup page's form can create the administrator account, so the page answers only
under its own names: the setup network's address and its `.local` name. A request for
any other name, such as a captive-portal check (`captive.apple.com`) or a name that a
site has pointed at the device, is sent to the setup address instead, which is the
usual captive-portal redirect. The page accepts the form only under those names, and
only from its own pages: it refuses a post that a page from another site sends, for
example from a tab that the phone loaded over its mobile data. A post that names no
origin is accepted. One whose origin is `null`, which some captive browsers send but so
does a sandboxed frame on any site, is accepted only when the browser also says the post
comes from the page itself.

<!-- source: brain/teaport_brain/wifi_setup.py:755-770#362b2378; brain/teaport_brain/wifi_setup.py:844-852#b08542fe -->

The setup page answers only devices on the setup network itself, whose addresses are in
its subnet (`10.42.0.0/24`). Listening on the setup address alone isn't enough: a device
on your home network could route that address to the device and reach the page
over the home network, for example while the device is online over Ethernet and in setup
mode. The page drops any connection from outside the subnet before it reads anything.
The rule that sends port 80 to the page doesn't name the setup network's interface,
because the code picks the Wi-Fi device when setup runs.

<!-- source: brain/teaport_brain/wifi_setup.py:13-21#1be8f012; brain/teaport_brain/wifi_setup.py:597-616#30298a1c -->

Teaspoon AI's provisioning, which runs outside this repository when it prepares a
Teaspoon AI device for shipping, writes the marker, refuses a device that already has a
`teaport` account, group, or home folder, removes the run user from the `sudo` group and sets aside
its other `sudo` rules (only the helpers' rules in `/etc/sudoers.d/teaport-config`
stay), locks the run user's password, removes its SSH keys, and makes sure that SSH
accepts passwords. The paper insert carries no login. So on such a device, until the
owner creates the login, nobody can sign in. This repository's code doesn't enforce
these steps; the helper only relies on the marker.

## The owner's acceptance of the engine license

A device that ships ready to set up has its engine license key, but no one's acceptance of the engine license: the owner accepts it during setup. The run user must not be able to put an acceptance on the device that the owner didn't see, so neither helper takes an acceptance ID, and both talk only to Teaspoon AI's license server at `https://get.teaspoon.tech/api`, which is built into them. They ignore any other address in the installed release manifest or in a record on the device, and send nothing to it.

<!-- source: brain/teaport_brain/license_accept.py:46-49#649cfed7; brain/teaport_brain/license_link.py:29-31#1cffbc65 -->

- `license_accept.py` takes the owner's email address and the hash of the license text that the page showed. It sends the acceptance to Teaspoon AI itself, and records the ID that Teaspoon AI returns in `/var/lib/teaport/eula-accepted.json`, which only root can write. Offline, it keeps the email address in `/var/lib/teaport/eula-queued.json`, also root's, and sends it after the device is online. It works only while the setup marker `/var/lib/teaport-owner/license-pending` is there. It replaces an acceptance that is recorded or waiting only when the request asks for that, and only until the acceptance is linked.
- `license_link.py` takes nothing. It reads the recorded acceptance, the license key `/etc/teaport/license.json`, and the link secret `/etc/teaport/license-link.secret`, which only root can read, and asks Teaspoon AI to link the acceptance to the key. The key file holds no secret, and the run user can read it, so the secret is what proves that the request comes from the device. For the run user, the helper works only while the setup marker is there; linking removes it. The settings' phone session can't stand in: it is signed with a key that the run user can read. Root, and an administrator who signs in and runs it with `sudo`, can always run it.

Only that link records who owns the device: Teaspoon AI takes an acceptance from anyone, so the acceptance names no license key, and the device's owner is the acceptance that the device itself linked to its key, with its secret. No helper that the run user reaches writes, renames, or removes the license key, the revocation list `/etc/teaport/license-revocations.json`, or the link secret.

<!-- source: brain/teaport_brain/license_accept.py:9-27#80d9d278; brain/teaport_brain/license_accept.py:54-63#9e4a5bc0; brain/teaport_brain/license_link.py:12-27#097421cb; brain/teaport_brain/license_link.py:82-85#1144ddfe -->

### The window before the link

Until the device links an acceptance to its key, software that runs as the run user, such as a compromised agent, can accept the license first, with any email address. While the owner's login doesn't exist yet, it can also put its own acceptance in place of the owner's, as the owner can put theirs in place of it: the window is the login's (see [The known window](#the-known-window)). After the login exists, only an administrator who signs in and runs the helper with `sudo`, giving their password, can replace an acceptance, and only until the link. After the link, nothing on the device replaces it.

The setup page and the settings show whose acceptance is recorded until setup finishes, with the part before the `@` hidden except for its first and last character, one `*` for each character in between, and the whole domain: `owner@example.com` shows as `o***r@example.com`, and a look-alike such as `ox@ex.com` shows as `o*@ex.com`. A domain with letters from another script shows in its ASCII form (`xn--...`), and an address with an invisible or control character is refused. The run user never sees the whole address there. The masked address is a hint, not a proof: another address with the same first and last character, the same length, and the same domain looks the same. When in doubt, the remedy is support.

<!-- source: brain/teaport_brain/license_accept.py:14-24#2226f63f; brain/teaport_brain/license_accept.py:425-481#8bf99495 -->

The link needs the license key file and its link secret on the device. While a device doesn't hold both, nothing links and the setup marker stays: an acceptance recorded before the owner's login exists can be replaced until then, and after that only with `sudo`.

<!-- source: brain/teaport_brain/license_link.py:33-35#d6d5b1b6 -->

The owner's decision is to accept this window. A device whose acceptance is someone else's, after the link or after only `sudo` can change it, is fixed by Teaspoon AI support by hand. The owner sees the other acceptance in the setup page or the settings, with its email address partly hidden, and contacts support, with the email address they want on record, the device's serial number, and its license ID (`sudo cat /etc/teaport/license.json`).

A license ID alone proves nothing, because the run user can read the key file. Support ties the key to the owner's device in one of two ways: through Teaspoon AI's records of installing that device at the factory, or, when those records are gone, through the device's link secret, which only root can read. For the second, the owner signs in with their login and runs this command, which asks their password and prints a hash of the secret, not the secret:

```bash
sudo python3 -c 'import base64,hashlib; s=open("/etc/teaport/license-link.secret").read().strip(); print(hashlib.sha256(base64.urlsafe_b64decode(s+"="*(-len(s)%4))).hexdigest())'
```

Support compares it with the hash that Teaspoon AI keeps for the key. Support then finds the owner's acceptance by their email address and the device's serial number, checks that it is of the current license, and links it, in place of the other one. If the owner has no acceptance on record, support unlinks the device and sends it back through setup, where the owner accepts the license. Teaspoon AI staff run these statements on Teaspoon AI's license database, never the device; the link is:

```sql
UPDATE licenses SET acceptance_id = '<the owner's acceptance ID>'
WHERE license_id = '<the device's license ID>' AND tier = 'appliance'
  AND revoked_at IS NULL AND released_at IS NULL
  AND (maker_id IN (SELECT id FROM maker_acceptances WHERE device_id = '<serial hash>')
       OR first_maker_id IN (SELECT id FROM maker_acceptances WHERE device_id = '<serial hash>'))
  AND EXISTS (SELECT 1 FROM acceptances a WHERE a.id = '<the owner's acceptance ID>'
              AND a.revoked_at IS NULL AND a.eula_version = '<current version>'
              AND a.eula_sha256 = '<current SHA-256>');
```

With the second proof, `AND link_secret_hash = '<the hash the owner sent>'` takes the place of the `maker_id` condition. `packaging/RELEASING.md` in the teaport repository has the full procedure.

<!-- source: worker/src/index.js:659-664#682b54cb -->

## The known window

The window lasts until the owner creates the login, not only until the device is set
up. For as long as the marker is there, software that runs as the run user, such as a
compromised agent, could create the login first. The owner then sees that the device
already has a login, in place of the step. Because the setup page and the settings run
as the run user, software that was compromised before the owner typed the password
could also read the password as it is typed.

Anyone who can reach the setup page or the settings can create the login first, too:

- On the setup network: anyone who knows its password. That password is on the paper
  insert, on the device's screen during setup, and spoken aloud by the device when it
  has no screen or you say "repeat".
- The setup page is plain HTTP over the setup network's WPA2 password. Someone who knows
  that password and recorded the phone joining the network can read what the phone
  sends, including the login password.
- On a device without a gateway token (`GATEWAY_TOKEN`), the configuration page on the
  device itself, `http://127.0.0.1:7861/config`, needs no token, so any user or program
  on the device can create the login there.

<!-- source: brain/teaport_brain/wifi_setup.py:7-13#5369985c; brain/teaport_brain/wifi_setup.py:755-770#362b2378; brain/teaport_brain/config_ui.py:106-122#6e4abba8; brain/teaport_brain/config_ui.py:142-144#7c7d40df -->

The setup page makes the step required, so on a device set up through that page the
window ends at setup. The exception is a create that fails because of the device, not
the password: the owner can then connect without a login, and the window stays open
until they create it in the settings. The same holds when the page can't ask the helper
at the start of setup and shows no step. A device that went online another way offers the
step in the settings until the owner creates the login. The marker limits the window to a device
whose owner has no login yet; it doesn't prevent it. See
[The device already has a login](/guides/troubleshooting/#the-device-already-has-a-login).

<!-- source: brain/teaport_brain/login_apply.py:34-41#01fb9b96; brain/teaport_brain/wifi_setup.py:37-51#de9e3f82 -->

## Related

- [Create your login](/guides/wifi-setup/#create-your-login)
- [Create your login in the settings](/guides/configuration/#create-your-login-in-the-settings)
- [Installer reference](/reference/installer/)
