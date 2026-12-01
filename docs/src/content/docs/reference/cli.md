---
title: teaport CLI reference
description: Reference for the teaport command and its status, doctor, update, licenses, key, setup-card, logs, and sip commands, with every option and exit behavior.
---

`teaport` is the operator command for a teaport device. It is a thin wrapper around systemd
and the release manifest, and it reads the layout the installer creates: `/opt/teaport`,
`/etc/teaport/*.env`, and `~/.config/teaport`.

<!-- source: cli/teaport:3-24#01204536 -->

The `teaport-brain` package installs the command at `/usr/bin/teaport`. Run `teaport` with no arguments, or `teaport help`, to print the
command summary. An unknown command or option prints an error and exits 1.

<!-- source: install.sh:1955#9d1a0148; cli/teaport:43,2091-2105#c36cc6ea -->

The paths and ports in this reference are the defaults that the command reads at startup.
`TEAPORT_PREFIX`, `TEAPORT_ETC`, `TEAPORT_SECRETS_DIR`,
`TEAPORT_ENGINE_PORT`, and `TEAPORT_BRAIN_PORT` override them. The `TEAPORT_SIP_*` variables appear
in [teaport sip](#teaport-sip).

<!-- source: cli/teaport:27-39#1895e8cb -->

## teaport status

```text
teaport status
```

`teaport status` prints the state of the device at a glance. It shows the engine and brain
services, the `teaport-sandbox-recover` service when it is installed, what the brain's
recent requests for a reply met at the model provider, whether a newer release is out, the service ports, memory, and the
load average, and, on a device with OpenClaw, whether OpenClaw uses the brain's key. Its `license key` line is the engine's own check of the engine license key, run as the user that runs the engine with the settings in `engine.env`: the key's license ID, tier and expiry when it's valid, otherwise why not and whether the engine runs anyway, and a start that the engine refused for want of a valid key. A second line after it says when the last renewal needs you, for example after the engine license changed. An engine without license keys shows no such line. On a device with a license key from the factory, it shows whether the key is linked to the device's owner, and says when that link was lost. When the Session Initiation Protocol (SIP) gateway unit is enabled, it also shows the
`teaport-sip` service and the brain's SIP front-end. It takes no options.

<!-- source: cli/teaport:388-409#69bcd4d5; cli/teaport:291-386#c589a762 -->

Example:

```bash
teaport status
```

The output is similar to the following:

```text
teaport — status
  teaport-engine               active
  teaport-brain                active
  answers (brain)              working
  port :8000 (engine)          listening
  port :7861 (brain /talk)     listening
  memory                       6.2Gi used, 1.1Gi avail / 7.4Gi
  load                         0.03 0.19 0.20
```

<!-- source: cli/teaport:389#a5805e19; cli/teaport:407-408#df9a8b07; cli/teaport:117-122#936558b1 -->

## teaport doctor

```text
teaport doctor [--fix]
```

`teaport doctor` runs the health sweep. It checks the install root, the engine binary and
models, the third-party notices file, the brain package against the checksums it shipped with (`dpkg -V`),
the `espeak-ng` dependency, the settings in `engine.env` and `brain.env`, the LLM API key,
both services, both service ports, the engine license key, the TTS pacing, and what the brain's recent requests for
a reply met. A key that the provider refused, or an account with no credit left, fails that
last check until a request goes through again. So does a brain with no endpoint or no key
at all, which says `not set up`. On the device's included trial credit, it also checks
what is left: a warning from half used on, and a failure after it has run out. Where OpenClaw shares the brain's key, it warns while OpenClaw waits for a restart to use a new key, and fails when a key change left OpenClaw and the brain on different keys. When telephony is on, it also checks
the SIP gateway binary and service, the brain's SIP front-end, the SIP source filter, and
the trunk registration. When it finds a NemoClaw sandbox record, it names the configured
sandbox. It fails when `brain.env` has no `GATEWAY_TOKEN`, because the brain does not start
without one, and warns when the brain's port answers beyond the device. Each check prints
one line: a check mark for pass, `!` for warning, and a cross for failure.

<!-- source: cli/teaport:565-678#2b594a12; cli/teaport:222-250#51509d7d; cli/teaport:69-116,495-502#cf26bf6b; cli/teaport:484-493#06ca79b5 -->

The license key check fails a `VOX_LICENSE_MODE` in `engine.env` that isn't `off`, `warn`, or `on`, because the engine reads any other value as `on` and then doesn't start without a valid key. It also fails when `license.json` isn't root's with mode 640, or 600, or the link secret isn't root's with mode 600, and when the engine refused to start for want of a valid key. Without a valid key, it warns under `warn` and fails under `on`. It warns when the last renewal was refused, when the engine refused a new key and the device kept the key it holds, when the engine license changed and needs your acceptance again, and when `license.json` is a symbolic link, which the device never renews.

<!-- source: cli/teaport:520-563#84efe243 -->

Option:

| Option | Description |
| --- | --- |
| `--fix` | Restarts what failed: a service that is not active, the SIP gateway when it is down or has not registered, and the brain when its SIP front-end is not connected. |

<!-- source: cli/teaport:607,665-670#b03ef28b -->

The final line is `doctor: all good` when every check passed, otherwise
`doctor: issues above`. The command exits 0 in the first case and 1 in the second; a warning
does not change the exit status.

<!-- source: cli/teaport:569-570,679-680#4c8069a5 -->

Example:

```bash
teaport doctor --fix
```

## teaport update

```text
teaport update --check [--json] [--channel {stable|beta}]
teaport update [--yes]
teaport update --status [--json]
```

`teaport update --check` tells you whether a newer release is out. It reads the installed
manifest from `/opt/teaport/manifest.json`, downloads the manifest of the release channel,
and prints the installed value and the channel's value for the version, the engine
release, the brain package, the plugin version, the OpenClaw version, and the model files.
A part the channel hasn't released yet (an empty value or `TODO`) isn't an update, and a
new version name on its own isn't one either. The brain counts as changed only when the
channel's `teaport-brain` package is newer than the installed one, in the order `apt` uses,
or when the device has no package. A channel that names an older brain or engine than the
device has, or no brain package at all, offers nothing: the check says so, and
`teaport update` installs nothing from it.

<!-- source: brain/teaport_brain/updates.py:64,169-202,232-245,264-320#66490518 -->

| Option | Description |
| --- | --- |
| `--check` | Prints the comparison and stops. It changes nothing. |
| `--json` | With `--check`, prints the result as one JSON object: the channel, the address, when it was read, each part, and the steps `teaport update` runs to install it. With `--status`, prints the last run as JSON. |
| `--channel` | With `--check`, looks at `stable` or `beta` for this run. |
| `--yes` | Installs without asking. Without it, the command asks first, and when it isn't run in a terminal it stops and names this option. |
| `--status` | Prints how the last update went. It changes nothing. |

<!-- source: cli/teaport:790-843#cdc96203; brain/teaport_brain/updates.py:535-574#8078c9b0 -->

Without `--channel`, the command uses the `TEAPORT_UPDATE_CHANNEL` setting in
`/etc/teaport/brain.env`. When that is empty, it uses the channel the installed manifest
came from, and `stable` when that names none. `TEAPORT_MANIFEST_URL` replaces the address
for either channel. When nothing differs, the check prints `up to date.`. Otherwise it
prints `changed:` and the names of the parts, then `teaport update installs:` with the
parts the command installs by itself and the release tag and commit of the installer it
runs, and `needs a full install.sh run:` with the rest. A release whose installer is not the
teaport repository's, at a release tag and its commit, is `not offered:`, and the command
installs nothing from it. It exits 1 when the installed
manifest is missing or the channel's manifest can't be read, which includes a manifest
whose signature doesn't verify.

<!-- source: brain/teaport_brain/updates.py:104-117,350-384,494-531,562-574#d34f211c -->

Without `--check`, the command installs the update. It prints the same comparison and,
when the engine, the models, or the brain changed, asks `Install it now?`. Then it starts
the `teaport-update` service and prints the service's output until the update ends. The
service runs as root: it fetches the release's installer, runs `install.sh --only engine`
when the engine or the models changed, and then `install.sh --only brain` when the brain
changed. Each restart waits until nobody is talking to the device. A change to the plugin
or to the OpenClaw version is left for a full installer run. The command installs from the
device's own channel, so `--channel` goes with `--check` only. It exits 0 when the update
is installed or there is nothing it installs, and 1 when the update fails.
[Update teaport](/guides/updating/#apply-an-update) has the details.

<!-- source: cli/teaport:695-705,727-768,790-843#7cef04d8; brain/teaport_brain/updates.py:66-71,323-328#7903fe49 -->

Press Ctrl+C to stop following: the update goes on. `teaport update --status` prints the
last run's state, `running`, `done`, `failed`, or `interrupted` for a run that a power cut
stopped, with the step it is on and its message. The full output is in
`/var/lib/teaport-update/log`, which the user that runs the brain can read, and in
`journalctl -u teaport-update`.

<!-- source: cli/teaport:706-707,769-788#8393ae64 -->

The brain also does the check by itself every day (the `TEAPORT_UPDATE_CHECK_SECS`
setting; `0` turns it off), and `teaport status` shows the result on a `release` line, or
`an update is being installed now` while one is. A release that `teaport update` does not
install is not shown as a new one.

<!-- source: brain/teaport_brain/updates.py:389-425,471-486#d2ea8768; cli/teaport:157-183#f0b393cc -->

Example:

```bash
teaport update --check
teaport update
```

## teaport licenses

```text
teaport licenses [PACKAGE | --notices] [--json]
```

`teaport licenses` shows the licenses of the software on the device. With no argument it
lists the Python packages in the brain with each one's version and license, and marks the
ones that are under the LGPL or bundle an LGPL library. With a package name it prints that package's license text, and
the name matches the way `pip` matches names, so case, `-`, `_`, and `.` do not matter.
`--notices` prints the notices instead: the third-party components and their licenses,
teaport's own license, the engine's notices, and the licenses of the DM Sans and Archivo fonts the
configuration page uses, for each of those that is on the device.
`--json` prints the list, or with `--notices` the documents, as JSON.

<!-- source: cli/teaport:11-13#c09ac9dc; brain/teaport_brain/licenses.py:163-224#8ed4bd6e; brain/teaport_brain/licenses.py:22-32#c3bc2c75; brain/teaport_brain/licenses.py:118-160#a42773ed; brain/teaport_brain/licenses.py:38-41#09adb1b8 -->

The command runs under the brain's own Python environment, so it reads the same files as the
open-source licenses page that the configuration page links to (see [Open-source licenses](/reference/licenses/)). A package's text is the
license files in its `.dist-info` directory. A file longer than 256 KB is cut.

<!-- source: cli/teaport:845-853#b0c7a666; brain/teaport_brain/licenses.py:34,43-50#8b2f47ba -->

The command exits with 0 when it shows something. It exits with 1, and says why, when the
brain has no package of that name, or when `--notices` finds no document. A brain installed from
the package always has the font licenses, which travel inside it. A package name together with `--notices`
is a usage error and exits with 2.

<!-- source: brain/teaport_brain/licenses.py:186-194,202-207#dea379cf; brain/teaport_brain/licenses.py:22-23#3311553a; brain/pyproject.toml:119-120#e59aebe7 -->

## teaport key set

```text
teaport key set [--starter] [--new-key] [--json]
```

`teaport key set` gives the device an AI key from a terminal. It reads the key on standard
input, or asks for it without showing it when standard input is a terminal, so the key never
appears in a process listing. It checks the key with the model provider and saves it only if
the provider accepts it, the same way the setup page saves one: in the brain's key file and,
on a device with OpenClaw and an OpenRouter endpoint, in OpenClaw too. If OpenClaw doesn't
take the key, the brain keeps the key it had. In the rare case where OpenClaw might have taken
the key before it failed, `teaport status` says that the two might be on different keys until
the next save.

<!-- source: cli/teaport:873-893#591dde97; brain/teaport_brain/provision.py:145-194#4e21552e -->

The command runs with the brain's environment: the settings in `/etc/teaport/brain.env`,
your user's home directory from the system's user database, and systemd's default `PATH`.
It ignores the settings and `PATH` in your shell. If `brain.env` sets `LLM_API_KEY`, the brain
reads that copy first, so the command saves nothing and tells you to remove the line. Run the
command as the user the brain runs as, not as root. A running brain uses the new key from
the next conversation, without a restart.

<!-- source: brain/teaport_brain/provision.py:73-78,100-113#37151763; cli/teaport:855-871#7e82c962 -->

| Option | Description |
| --- | --- |
| `--starter` | Marks the key as the device's included trial key, after the key is saved. The device then watches the key's credit and says when it runs low, until the owner connects an account of their own. Only for an OpenRouter endpoint. |
| `--new-key` | The provider made the key a moment ago. A refusal is asked again for a few seconds, because a new OpenRouter key can be refused briefly. |
| `--json` | Prints the result as one JSON object, with the credit left on the key when the provider says. The key is never printed. |

<!-- source: brain/teaport_brain/provision.py:145-194#4e21552e -->

The command exits with 0 when it saved the key, and with 3 when the provider refused it. A
key whose own credit limit is used up counts as refused. A key that works on an OpenRouter
account with no credit is saved, and the result's note says so. It exits with 2 when
it saved nothing for another reason: no answer from the provider, OpenClaw didn't take the
key, an empty line or text that isn't a key, `LLM_API_KEY` in `brain.env`, or a usage error.
It exits with 1 when it can't run (as root, as another user than the brain's, or with no
brain installed) or meets an error it doesn't expect.

A stop signal (`SIGTERM` or `SIGHUP`, for example when the SSH session drops) also exits with
2, and the message says whether the key was saved. A stop during the check with the provider
takes effect when the check ends, after at most about 10 seconds, or 16 with `--new-key`.
With `--starter`, exit 2 can also mean that the key was saved but couldn't be marked as the
trial key. In each of these cases, running the command again finishes the job.

<!-- source: brain/teaport_brain/provision.py:48-53,82-86,239-298#0574ef8b; cli/teaport:43,863-871#95298e84 -->

Example, with the key in a file:

```bash
teaport key set --starter < trial-key.txt
```

## teaport setup-card

```text
teaport setup-card [--new-password] [--json]
```

`teaport setup-card` prints the name of the device's setup network, its password, and the
text of its QR code, exactly as setup mode shows them, so you can print them on a card that
ships with the device. Without options, the password is the one fixed by
`WIFI_SETUP_PASSWORD` in `/etc/teaport/wifi-setup.env`. When no password is fixed, each setup
makes a new one, so there is nothing to print. The command exits with 0 when it prints a
card, and with 1 when it prints none: no password is fixed, setup mode doesn't accept the
fixed one, the device has no Wi-Fi, or `--new-password` couldn't install the new
file. Stopped by a signal, it prints no card and exits with another nonzero status.

<!-- source: cli/teaport:895-941#8760cc59; brain/teaport_brain/provision.py:212-234#2bf0bf62; brain/teaport_brain/wifi_setup.py:213-228#73a41f3c -->

The card has no login for the device. On a device that ships ready to set up, the owner
creates the login during setup, on the Wi-Fi setup page or in the settings, as
[Create your login](/guides/wifi-setup/#create-your-login) describes.

<!-- source: brain/teaport_brain/provision.py:24-26#b71000d2; brain/teaport_brain/login_apply.py:29-32#71da1c1e -->

| Option | Description |
| --- | --- |
| `--new-password` | Makes a new password, in the same format as the ones setup mode makes, and fixes it in `wifi-setup.env`. The command keeps the file's other setup settings and comments, installs the file owned by root and readable by the group of the user who runs the command (mode 640, like the installer's other settings files), and prints the card only after the file is in place. It uses `sudo`. If the file holds a line that isn't a setup setting (`WIFI_SETUP_...`) or a comment, or a carriage return, the command changes nothing and exits 1; fix the file by hand. |
| `--json` | Prints the name, the password, and the QR code text as one JSON object. |

<!-- source: brain/teaport_brain/provision.py:199-209#f749e8ed; brain/teaport_brain/wifi_setup.py:237-249#67817dfa; cli/teaport:895-941#8760cc59 -->

Example:

```bash
teaport setup-card --new-password
```

The output is similar to the following:

```text
Network   teaport-9e35
Password  k7mq-x4tn-p9wr
QR code   WIFI:T:WPA;S:teaport-9e35;P:k7mq-x4tn-p9wr;;
```

## teaport logs

```text
teaport logs [{engine|brain|sip|sip-brain}] [JOURNALCTL_OPTIONS]
```

`teaport logs` shows the systemd journal of one service. The first argument selects the
unit: `engine`, `brain` (the default), `sip`, or `sip-brain`, which also selects the brain
because the SIP front-end runs inside it. Every further argument is passed to `journalctl`
unchanged, so `-f`, `-n LINES`, and `--since` work directly. With no further arguments it
passes `-b`, so a bare `teaport logs` shows this boot's entries instead of the whole
journal.

<!-- source: cli/teaport:944-958#ec2c88d8 -->

The command exits with the exit status of `journalctl`.

<!-- source: cli/teaport:958#2240fe1f -->

Example:

```bash
teaport logs engine -f
```

## teaport sip

`teaport sip` controls the opt-in telephony: phone calls over SIP. Telephony is off on a
fresh install; `teaport sip configure` turns it on and `teaport sip disable` turns it off.

<!-- source: cli/teaport:2072-2085#41b599bf -->

The wizard writes the gateway configuration to `~/.config/teaport/teaport-sip.conf`. The
gateway binary is `~/teaport-sip/build/teaport-sip`, and the gateway and the brain's SIP
front-end meet on the `/run/teaport/teaport-sip.sock` socket.
`TEAPORT_SIP_CONF`, `TEAPORT_SIP_GATEWAY`, and `TEAPORT_SIP_UDS` override those paths.

<!-- source: cli/teaport:37-39#8d57683f -->

The subcommands are `configure`, `status`, `aec`, `restart`, and `disable`. For a walk
through of the setup, see [Set up phone calls](/guides/phone-calls/).

<!-- source: cli/teaport:2065-2088#f2927b40 -->

### teaport sip configure

```text
teaport sip configure [--host H --domain D --user U --password P] [--yes|-y] [--fresh]
teaport sip configure --conf FILE
```

The wizard that turns telephony on. It asks for the registrar or session border controller
(SBC) host, the SIP domain, the username, and the password, and the domain defaults to the
host. A re-run keeps the settings of the installed configuration that it does not set;
`--fresh` keeps nothing and writes the template. It test-registers before it writes
anything: if the registration fails, the configuration is not written and the units are
left as they were.

<!-- source: cli/teaport:1828-1895#135300db -->

On success it writes the configuration with mode 600, enables and restarts the gateway, and
prints `SIP enabled — telephony is on. Check: teaport sip status`. It then waits up to
20 seconds for the first registration; a missing registration does not fail the command.

<!-- source: cli/teaport:1822-1825,1894#30407607 -->

With `--conf FILE` it adopts an existing gateway configuration instead of asking. The file
must be readable and must set `id_uri`, `registrar_uri`, `username`, and `password`. The
`sip_port`, `uds_path`, `register`, and `auto_answer` keys are forced to the values the
services need, each change prints a note, and the result is test-registered exactly like
the wizard.

<!-- source: cli/teaport:1910-1920,1942-1962#db00ef74 -->

| Option | Description |
| --- | --- |
| `--host H` | The registrar or SBC host. Prompts for it when missing; required with `--yes`. |
| `--domain D` | The SIP domain. Defaults to the host. |
| `--user U` | The SIP username. Prompts for it when missing; required with `--yes`. |
| `--password P` | The SIP password. Prompts, without echo, when missing; required with `--yes`. |
| `--yes`, `-y` | Headless mode: no prompts. Requires `--host`, `--user`, and `--password`. |
| `--fresh` | Wizard only: keep none of the installed configuration and write the template. |
| `--conf FILE` | Adopt this gateway configuration instead of running the wizard. |
| `-h`, `--help` | Print the usage. |

<!-- source: cli/teaport:1829-1848,1856-1873#a33788a9 -->

The command exits 1 and leaves the installed configuration, if any, unchanged when a flag
is unknown, an argument is missing, a check refuses the install, the gateway can't finish
its check of the configuration, the test registration fails, or the configuration file
changes while the test runs.

<!-- source: cli/teaport:1816-1821,1843,1864-1890#b5fa4053 -->

Example:

```bash
teaport sip configure --host SIP_HOST --user SIP_USER --password SIP_PASSWORD --yes
```

`SIP_HOST` is the registrar or SBC host, and `SIP_USER` and `SIP_PASSWORD` are the trunk
credentials. The domain defaults to the host; add `--domain` to set it.

### teaport sip status

```text
teaport sip status
```

Prints the telephony picture: the `teaport-sip` service state, the brain's SIP front-end
state, and, when the configuration exists, its path, the registrar and username it names,
the `aec` and `aec_tail_ms` values, the source filter state, the `auto_answer` value, and
this run's registration outcome. Without a configuration it prints `config` as `absent`
with the configure command, and it still reports the gateway's registration attempt from
the journal. It takes no options.

<!-- source: cli/teaport:2022-2049#e661c53b -->

Example:

```bash
teaport sip status
```

### teaport sip aec

```text
teaport sip aec [on|off]
```

Shows or flips the gateway's echo canceller. With no argument it prints the current `aec`
and `aec_tail_ms` values and exits. `on` (or `true`, or `1`) and `off` (or `false`, or `0`)
rewrite the `aec` key in place, print the old and new value, and restart the gateway, which
reads the setting at startup. The restart preconditions are checked before the file is
touched.

<!-- source: cli/teaport:1995-2019#2fb69cec -->

The command exits 1 when the argument is none of the accepted values, the telephony
preconditions fail, or the rewrite fails; a failed rewrite leaves `aec` as it was.

<!-- source: cli/teaport:1982-1986,2010,2014-2016#8a3e62a5 -->

Example:

```bash
teaport sip aec off
```

### teaport sip restart

```text
teaport sip restart
```

Restarts the gateway. It requires the configuration, the installed units, and telephony
on, and exits with an error that names the missing piece otherwise. The brain's SIP
front-end reconnects to the gateway on its own; the brain service, and any Talk session,
is not touched. The command then waits up to 20 seconds for a fresh registration, and a
missing one does not fail it. It takes no options.

<!-- source: cli/teaport:1976-1993,2083#3bec60db -->

Example:

```bash
teaport sip restart
```

### teaport sip disable

```text
teaport sip disable [--purge]
```

Stops and disables the `teaport-sip` service and prints
`SIP gateway disabled + stopped`; the brain's SIP front-end then waits, idle. The
configuration is kept and the command says where. Afterwards, `teaport status` and
`teaport doctor` report telephony as off by choice.

<!-- source: cli/teaport:629-630,2052-2061#2f9df694 -->

| Option | Description |
| --- | --- |
| `--purge` | Also deletes the configuration file and prints its path. |

<!-- source: cli/teaport:2053,2056-2057#15f03923 -->

A failing `systemctl` call does not fail the command.

<!-- source: cli/teaport:2054#adf95939 -->

Example:

```bash
teaport sip disable --purge
```
