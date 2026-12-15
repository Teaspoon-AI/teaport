#!/usr/bin/env bash
#
# teaport installer — served as:  bash <(curl -fsSL https://get.teaspoon.tech/teaport)
#
# Idempotent, re-runnable (re-run == repair). Installs the closed engine + models +
# the brain + (optionally) the OpenClaw plugin + systemd units on a JetPack 7.2 /
# CUDA 13 Jetson Orin, driven by the release manifest.
#
#   ./install.sh                   install / repair the whole appliance
#   ./install.sh --only brain      update just the brain: install its .deb (see below)
#   ./install.sh --rollback brain  put the previous brain package back
#   ./install.sh --only engine     update just the engine from the manifest (see below)
#   ./install.sh --rollback engine put the previous engine back
#   ./install.sh --install-agent   also install the agent (OpenClaw) when the box has none (see below)
#   ./install.sh --dry-run         print what would happen; touch nothing
#   ./install.sh --accept-eula=<version> --email <email> [--license-id <id>]
#                                  accept the engine license without a terminal (see below)
#   ./install.sh --license-file PATH  install the engine license key Teaspoon AI sent you (a
#                                  commercial key), checked by the engine first (see below)
#   ./install.sh --only license    ask for (or renew) this box's engine license key, or with
#                                  --license-file install that one; nothing else is touched
#   ./install.sh --help
#
# --only brain is how a brain change reaches an appliance that is already installed. The
# brain is a package, teaport-brain, built in CI (packaging/build-deb.sh) and never on the
# box: this installs the .deb the manifest names (brain.deb), or the one in
# TEAPORT_BRAIN_DEB, with apt (--allow-downgrades), keeps it in /var/cache/teaport (the
# newest three), renders the units that run brain code, restarts the one brain unit
# (teaport-brain: Talk and the phone line's front-end both live in it) and checks it
# comes back -- putting the package that was installed before back if it does not. The
# package carries the venv (/opt/teaport/brain), the teaport CLI and the config page's
# helper, so a rollback puts all of them back together. No EULA, no system packages beyond its dependencies, no
# engine download, no credential prompts: engine, agent, front door, bridge and SIP are
# left as they are.
# (One exception, once: a box that still has the retired teaport-sip-brain unit has it
# stopped before the swap and removed after it -- sip_brain_detach / sip_brain_retire --
# since the new brain serves the phone line itself; its drop-in tuning moves to brain.env.)
# A full install installs the same package, then -- once every unit and env file is
# written -- restarts the engine and the brain in one step and checks them. No automatic
# rollback there, since a full run changes far more than the brain (`--rollback brain`
# still works). The first package is the oldest a box can go back to: once the package's
# brain is up, the pre-package venvs under /opt/teaport are removed (brain_retire_old_venvs).
#
# --only engine does the same for an engine release (#158): `./install.sh --only engine`,
# from a checkout or the one-liner. Of the engine's files (binary, G2P dict, POS tagger,
# Mandarin dict, watermark weights, THIRD_PARTY_NOTICES.txt) and its two models it downloads the ones whose sha256 differs
# from the manifest's beside the live ones, and checks them as a full run does (ldd, and
# cuDNN, OpenBLAS and espeak-ng on the system). Then it keeps the live engine for a
# rollback (with any model it replaces), moves the new files in, renders
# teaport-engine.service from this checkout and restarts the engine (the brain goes down
# and comes back with it, and reconnects), and checks it listens and stays up with its G2P
# dict loaded, putting the previous engine back on its own if it does not.
# engine.env only gains the keys it lacks: a value already there stays as it is (a full
# run still rewrites them; who owns them is #264). The EULA gate runs (silent when this
# license version is accepted already); no brain build, no system packages, no other unit.
# A run that changes nothing restarts nothing.
# `--rollback engine` puts the previous engine back, its unit with it, and keeps the one
# it replaces, so a second run undoes it. Two are kept, in $PREFIX/engine.rollback/; a full
# run that changes the engine keeps one there too. Every run that changes anything holds
# $STATE/install.lock, so a second one started meanwhile stops at once (installer_lock).
#
# The engine license: every run that installs or updates the engine shows it and asks for
# it to be accepted (typing "accept" after reading it), once per license version. The
# engine's files and models download only after that: the manifest's access.api records
# the acceptance with Teaspoon AI (who accepted it: an email, and personal use or the id
# of a Teaspoon AI license; no name) and returns a token the gated downloads
# (access.gated) carry, good for a day. The acceptance's id is kept in
# $STATE/eula-accepted.json, so a later run gets a new token without asking again until the
# license changes. Without a terminal, --accept-eula=<version> accepts it: the version must
# be the one the license's title names, and --email (and --license-id for licensed use)
# says who accepts it. A box the factory installed (teaport#464) has a receipt its factory
# provisioning wrote instead ("method": "factory"): Teaspoon AI's record for installing its own
# box, no one's acceptance. Its downloads need no prompt while the license server still
# takes that record; after, the box's owner accepts as above. A factory install keeps the
# license's text in $STATE all the same, for its owner's setup (teaport#465), which records
# their acceptance in the same receipt ("method": "setup", brain/teaport_brain/license_accept.py):
# later runs get their tokens from it, as from an acceptance made here.
#
# The engine license key (teaport#474): /etc/teaport/license.json, a signed file bound to this
# box's device id (`voxtral --device-id`), which the engine checks at start and once a day
# (VOX_LICENSE_MODE: off, warn or on; the engine's build default is warn). After the engine
# download, a full run and --only engine ask the license server for it with ids only: the
# acceptance id (a personal key) or, on a factory box, the maker record (an appliance key,
# with its link secret, /etc/teaport/license-link.secret); a box that holds one renews it.
# brain/teaport_brain/license_key.py does the asking and the writing, as root. No key yet
# (the server cannot issue them yet, or refuses this box): the run goes on, says why, and the
# daily teaport-license-renew.timer asks again. --license-file PATH installs a key Teaspoon AI
# signed by hand instead, once the engine has checked it on this box (--license-status), and
# no server is asked. The key files are never the package's: upgrades and removal keep them.
#
# The agent: a box with OpenClaw (or a NemoClaw sandbox) set up gets Talk, the phone apps,
# the front door (Caddy, HTTPS, a .local name) and pairing; without one it is voice-only.
# The installer finds an agent, it does not install one -- unless --install-agent (or
# TEAPORT_INSTALL_AGENT=openclaw) says to: then a box with none gets Node.js (the manifest's
# openclaw.node, from NodeSource), the OpenClaw release the manifest pins (npm install -g),
# and OpenClaw's own unattended onboarding as the run user (no model key: the owner's is
# shared with it once saved), before the rest of the run. A box that has an agent keeps it.
# Needs the internet (NodeSource, npm), as the rest of a full run does.
#
# Env overrides (mainly for dev/testing):
#   TEAPORT_MANIFEST_URL   manifest URL or local path (default get.teaspoon.tech/manifest/stable.json);
#                          its signature, <url>.sig or <path>.sig, must verify (see fetch_manifest)
#   TEAPORT_MANIFEST_UNSIGNED=1  install from a LOCAL manifest that has no signature beside it
#                          (a dev box's own manifest; a URL is always verified)
#   TEAPORT_PREFIX         install root (default /opt/teaport; the brain package only installs there)
#   TEAPORT_ETC            non-secret env dir (default /etc/teaport)
#   TEAPORT_BRAIN_DEB      install the brain from this teaport-brain .deb (default: the manifest's)
#   TEAPORT_PLUGIN_SRC     install the plugin from this local dir instead of npm
#   TEAPORT_ACCEPT_EULA=<version>  accept the engine license non-interactively: as
#                          --accept-eula=<version>, the version its title names
#   TEAPORT_EMAIL / TEAPORT_LICENSE_ID  who accepts it (--email, --license-id); asked on
#                          a terminal when not given
#   TEAPORT_LICENSE_FILE   as --license-file
#   TEAPORT_LICENSE_MODE   off, warn or on, exactly: written to engine.env as VOX_LICENSE_MODE
#                          by a full run (unset: engine.env keeps what it has, the build default
#                          when nothing); --only engine adds it only when engine.env has none
#                          (env_add_missing), --only license never writes it
#   TEAPORT_INSTALL_AGENT=openclaw  as --install-agent
#   TEAPORT_ALLOW_NON_JETSON=1   skip the Jetson/L4T gate (dev only; no real install)
#   TEAPORT_ENABLE_BRIDGE=1      install + enable the opt-in Discord voice bridge
#   TEAPORT_BRIDGE_GUILD_ID / TEAPORT_BRIDGE_FOLLOW_USER_ID   bridge guild + followed user
#   TEAPORT_BRIDGE_SRC     install the bridge from this local dir instead of cloning
#   TEAPORT_ENABLE_LOCAL_AUDIO=1  enable the opt-in local mic+speaker bridge (USB mic array)
#   TEAPORT_LOCAL_AUDIO_DEVICE    its ALSA device (default hw:CARD=Array,DEV=0, a ReSpeaker XVF3800;
#                                 set, it overrides the device already in local-audio.env)
#   TEAPORT_ALLOW_STALE_SOURCE=1  install from a checkout that is behind its upstream
#   TEAPORT_USER           whose appliance it is (default: who runs this). Run as root for
#                          another user, the run user's part of the work is done as them (as_user)
#   TEAPORT_NEWER_ONLY=1   --only brain installs no package older than the installed one
#                          (set by teaport update's teaport-update.service)
#   TEAPORT_WAIT_IDLE_SECS before --only brain/engine restart anything, wait up to this long
#                          for nobody to be talking to the box (default 0: no wait; set by
#                          teaport update's teaport-update.service)
#   TEAPORT_OPENCLAW_HEAP_MIB     the host OpenClaw gateway's JS heap limit (default 1536)
#   TEAPORT_MEMORY_EMBED_MODEL    the embedding model a host OpenClaw's memory search gets on
#                          OpenRouter, where it has no provider yet (default baai/bge-m3)
#   TEAPORT_AGENT_MODEL    the OpenRouter model a host OpenClaw agent gets while it has no
#                          default of its own (default deepseek/deepseek-v4.1-flash); given,
#                          it replaces the agent's default whatever it was
#   TEAPORT_HOST           the front door's name (default teaport.local, or teaport-<id>.local
#                          when another box already answers to teaport.local)
#   TEAPORT_TLS_CERT / TEAPORT_TLS_KEY  a certificate (full chain, PEM) and key for that name,
#                          served instead of the box's own; renewing them is up to you: replace
#                          both files, then `sudo systemctl reload caddy.service`
#   TEAPORT_REGENERATE_CA=1  replace the box's own certificate authority (every phone and
#                          laptop that trusts the box must install and trust the new one)
#
set -euo pipefail

# teaport update (packaging/deb/update_apply.py) runs a release's installer as root only when
# it says this: it keeps the install trees root's and takes the run user's home as data.
# shellcheck disable=SC2034  # read by update_apply.py, not here
UPDATE_PROTOCOL=1
# And this: it reads the manifest's access (the engine license gate) and downloads the gated
# files with a token. manifest/check.py refuses a manifest with access whose brain.tag is a
# release tag without it: `teaport update` would run that tag's installer, and its gated
# downloads would all fail.
# shellcheck disable=SC2034  # read by manifest/check.py, not here
ACCESS_PROTOCOL=1

MANIFEST_URL="${TEAPORT_MANIFEST_URL:-https://get.teaspoon.tech/manifest/stable.json}"
PREFIX="${TEAPORT_PREFIX:-/opt/teaport}"
ETC="${TEAPORT_ETC:-/etc/teaport}"
STATE="${TEAPORT_STATE:-/var/lib/teaport}"
RUN_USER="${TEAPORT_USER:-$(id -un)}"
# The run user's home: where their agent's config lives (NemoClaw, OpenClaw), their secrets
# and the SIP gateway's build. Never this script's own $HOME: run as root for them
# (teaport update), $HOME stays root's, so no tool root runs here reads its configuration
# from a home the run user writes (a ~/.curlrc, a Python user site, a ~/.gitconfig).
RUN_HOME="$(getent passwd "$RUN_USER" 2>/dev/null | cut -d: -f6 || true)"; RUN_HOME="${RUN_HOME:-$HOME}"
SECRETS="${TEAPORT_SECRETS_DIR:-$RUN_HOME/.config/teaport}"
ACCEPT_EULA="${TEAPORT_ACCEPT_EULA:-}"   # the license version accepted without a terminal
ACCEPT_EMAIL="${TEAPORT_EMAIL:-}"
ACCEPT_LICENSE_ID="${TEAPORT_LICENSE_ID:-}"
ALLOW_NON_JETSON="${TEAPORT_ALLOW_NON_JETSON:-0}"
BRAIN_DEB_SRC="${TEAPORT_BRAIN_DEB:-}"
PLUGIN_SRC="${TEAPORT_PLUGIN_SRC:-}"
BRIDGE_SRC="${TEAPORT_BRIDGE_SRC:-}"
ALLOW_STALE_SOURCE="${TEAPORT_ALLOW_STALE_SOURCE:-0}"
LICENSE_FILE="${TEAPORT_LICENSE_FILE:-}"   # a license key file to install (--license-file)
LICENSE_MODE="${TEAPORT_LICENSE_MODE:-}"   # VOX_LICENSE_MODE to write: off, warn or on, or nothing
INSTALL_AGENT="${TEAPORT_INSTALL_AGENT:-}"   # openclaw: install the agent when there is none (install_agent)
DRY_RUN=0
ONLY=""       # --only <component>: "" = the whole appliance
ROLLBACK=""   # --rollback <component>
ARGS=("$@")   # as given: installer_lock runs this script again with them
# Where this script lives — lets a checkout install its own brain/plugin/systemd.
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

usage_err() { printf '%s (see --help)\n' "$*" >&2; exit 2; }
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1 ;;
    --install-agent) INSTALL_AGENT=openclaw ;;
    --accept-eula) usage_err "--accept-eula needs the license's version: --accept-eula=<version>, the version its title names" ;;
    --accept-eula=*) ACCEPT_EULA="${1#*=}"; [ -n "$ACCEPT_EULA" ] || usage_err "--accept-eula needs the license's version: --accept-eula=<version>" ;;
    --email|--license-id|--license-file)
      [ $# -ge 2 ] && [ -n "$2" ] || usage_err "$1 needs a value"
      case "$1" in --email) ACCEPT_EMAIL="$2" ;; --license-id) ACCEPT_LICENSE_ID="$2" ;; *) LICENSE_FILE="$2" ;; esac; shift ;;
    --license-file=*) LICENSE_FILE="${1#*=}"; [ -n "$LICENSE_FILE" ] || usage_err "--license-file needs a path" ;;
    # No name is recorded any more. Scripts written for the installers that asked for one
    # still pass it: take it and drop it (noted once: installer_lock runs us twice).
    --name) [ $# -ge 2 ] && shift; [ -n "${TEAPORT_INSTALL_LOCKED:-}" ] || printf 'note: --name is no longer used; ignored\n' >&2 ;;
    --name=*) [ -n "${TEAPORT_INSTALL_LOCKED:-}" ] || printf 'note: --name is no longer used; ignored\n' >&2 ;;
    --email=*) ACCEPT_EMAIL="${1#*=}" ;;
    --license-id=*) ACCEPT_LICENSE_ID="${1#*=}" ;;
    --only|--rollback)
      [ $# -ge 2 ] && [ -n "$2" ] || usage_err "$1 needs a component (brain or engine)"
      if [ "$1" = --only ]; then ONLY="$2"; else ROLLBACK="$2"; fi; shift ;;
    --only=*) ONLY="${1#*=}"; [ -n "$ONLY" ] || usage_err "--only needs a component (brain or engine)" ;;
    --rollback=*) ROLLBACK="${1#*=}"; [ -n "$ROLLBACK" ] || usage_err "--rollback needs a component (brain or engine)" ;;
    -h|--help) awk 'NR==1{next} /^#/{sub(/^# ?/,"");print;next} {exit}' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) usage_err "unknown arg: $1" ;;
  esac
  shift
done
# brain and engine are the components with an incremental path so far, and the license key;
# name the rest when they get one.
case "$ONLY" in ''|brain|engine|license) ;; *) usage_err "--only: unknown component '$ONLY' (supported: brain, engine, license)" ;; esac
case "$ROLLBACK" in ''|brain|engine) ;; *) usage_err "--rollback: unknown component '$ROLLBACK' (supported: brain, engine)" ;; esac
[ -z "$ONLY" ] || [ -z "$ROLLBACK" ] || usage_err "--only and --rollback are separate runs"
# The engine reads VOX_LICENSE_MODE as off, warn or on, exactly; anything else fails closed (on),
# so nothing else is ever written.
case "$LICENSE_MODE" in ''|off|warn|on) ;; *) usage_err "TEAPORT_LICENSE_MODE: off, warn or on, exactly (not '$LICENSE_MODE')" ;; esac
# A license file is installed where the engine is: with a full run, --only engine or --only license.
if [ -n "$LICENSE_FILE" ]; then
  [ "$ONLY" != brain ] && [ -z "$ROLLBACK" ] || usage_err "--license-file goes with a full run, --only engine or --only license"
  # Checked before anything is downloaded, and made absolute: the run goes on in other directories.
  [ -f "$LICENSE_FILE" ] || usage_err "--license-file: no such file: $LICENSE_FILE"
  LICENSE_FILE="$(CDPATH='' cd -- "$(dirname -- "$LICENSE_FILE")" && pwd -P)/$(basename -- "$LICENSE_FILE")"
fi
case "$INSTALL_AGENT" in ''|openclaw) ;; *) usage_err "TEAPORT_INSTALL_AGENT: unknown agent '$INSTALL_AGENT' (supported: openclaw)" ;; esac
[ -z "$INSTALL_AGENT" ] || [ -z "$ONLY$ROLLBACK" ] || usage_err "--install-agent is part of a full run, not --only or --rollback"
# The run user's name goes into units, sudoers and polkit rules: a plain login name only.
case "$RUN_USER" in ''|-*|*[!A-Za-z0-9._-]*) usage_err "TEAPORT_USER: not a plain user name: '$RUN_USER'" ;; esac

# --- output helpers ----------------------------------------------------------
log()  { printf '\033[1;36m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33mwarn:\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31merror:\033[0m %s\n' "$*" >&2; exit 1; }
todo() { printf '\033[1;35mTODO:\033[0m %s\n' "$*"; }
# run: execute a command as the run user (as_user), or just print it under --dry-run.
run()  { if [ "$DRY_RUN" = 1 ]; then printf '\033[2m  [dry-run] %s\033[0m\n' "$*"; else as_user "$@"; fi; }
# SUDO: privileged op (root when not already root). Honors --dry-run as run() does.
SUDO() {
  if [ "$(id -u)" != 0 ]; then run sudo "$@"
  elif [ "$DRY_RUN" = 1 ]; then printf '\033[2m  [dry-run] %s\033[0m\n' "$*"
  else "$@"; fi
}
# as_user <cmd...> -- <cmd> as the run user. A run as root for another user (TEAPORT_USER:
# the updater's teaport-update.service, or sudo with TEAPORT_USER set) does the run user's
# part of the work as them, exactly as a run by that user would: what lands in their home
# (the secrets directory) and the Discord bridge's npm tree are theirs. The install trees
# are root's (own_install_trees), and every write there is SUDO's, in any run. ldd goes
# through here too: it can run the program it is asked about. setpriv, not runuser: no PAM
# session per command.
as_user() {
  if [ "$(id -u)" = 0 ] && [ "$RUN_USER" != root ]; then
    setpriv --reuid="$RUN_USER" --regid="$(id -g "$RUN_USER")" --init-groups -- "$@"
  else
    "$@"
  fi
}
have() { command -v "$1" >/dev/null 2>&1; }
# contains <needle> <haystack> — substring test that replaces `cmd | grep -q needle`.
# Under `set -o pipefail` that idiom is a trap: grep -q exits at the first match, the writer
# takes SIGPIPE (141), and pipefail reports the pipeline as failed *because* it matched.
# Capture the output first, then test it — no pipe, no race.
contains() { case "$2" in *"$1"*) return 0 ;; *) return 1 ;; esac; }
# read_env_file <path> [--lenient] — print an env file, read privileged when the plain read
# fails. Ours are usually group-readable by RUN_USER (write_env's chgrp/chmod 640), but a
# first install under plain sudo leaves them root:root, and TEAPORT_USER may differ from
# whoever runs the repair. Plain `sudo`, not SUDO: a read, so --dry-run does it too.
# Fails when the read does; --lenient prints nothing instead, for a caller that can carry
# on without the file. The one copy: resolve_gateway_token, write_env and brain_verify
# each had their own, and a fix to one would have missed the others (#59).
read_env_file() {
  if [ -r "$1" ]; then cat "$1"
  elif [ "${2:-}" = --lenient ]; then sudo cat "$1" 2>/dev/null || true
  else sudo cat "$1"; fi
}

# The value key $2 has in env-file text $1, as systemd's EnvironmentFile= and the brain
# read it: the last assignment wins, and surrounding blanks and one pair of matching
# quotes are dropped. So GATEWAY_TOKEN="" or ' ' reads as no token, which is how the
# brain reads it (#477). Parsed in-shell, with no `sed | tail` (see resolve_gateway_token).
# Always returns 0, since it runs inside $( ) under set -e; prints nothing when the key
# is unset.
env_value() {
  local line v=""
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in "$2"=*) v="${line#"$2"=}" ;; esac
  done <<<"$1"
  v="${v#"${v%%[![:space:]]*}"}"; v="${v%"${v##*[![:space:]]}"}"
  case "$v" in \"*\"|\'*\') [ "${#v}" -lt 2 ] || v="${v:1:${#v}-2}" ;; esac
  v="${v#"${v%%[![:space:]]*}"}"; v="${v%"${v##*[![:space:]]}"}"
  printf '%s' "$v"
}

# --- one run at a time ---------------------------------------------------------
# Two runs at once trample each other: a full run's phase_engine stages and swaps the same
# engine files an --only engine run has staged (#158), and either can be half way through
# the brain's link. So a run holds an exclusive lock on $INSTALL_LOCK from main's first
# step to its last, and a second run stops at once and says so. flock(1) holds it, and runs
# this script again as its child with the lock's descriptor closed (-o): a process the run
# starts and leaves running (a gateway, say) inherits nothing, so the lock ends with the
# run. The lock file is root's (0644), which every user can open to lock. A dry run takes
# no lock; it says when a real run would stop.
# In /run, root's (and never part of $STATE, which own_install_trees may rebuild while the
# lock is held). TEAPORT_INSTALL_LOCK moves it, for tests.
INSTALL_LOCK="${TEAPORT_INSTALL_LOCK:-/run/teaport-install.lock}"
installer_lock() {
  local me="$HERE/${BASH_SOURCE[0]##*/}" rc=0
  [ -z "${TEAPORT_INSTALL_LOCKED:-}" ] || return 0   # the child: flock(1) holds it for us
  if ! have flock; then warn "flock is missing: nothing stops a second install.sh from running beside this one"; return 0; fi
  if [ "$DRY_RUN" = 1 ]; then
    if [ -e "$INSTALL_LOCK" ]; then flock -n -E 75 "$INSTALL_LOCK" true 2>/dev/null || rc=$?; fi
    if [ "$rc" = 75 ]; then warn "another install.sh is running on this box now ($INSTALL_LOCK) — a real run stops here"; fi
    return 0
  fi
  if [ ! -f "$me" ]; then warn "not run from a file, so not locked: nothing stops a second install.sh from running beside this one"; return 0; fi
  if [ -L "$INSTALL_LOCK" ] || { [ -e "$INSTALL_LOCK" ] && [ ! -f "$INSTALL_LOCK" ]; }; then SUDO rm -f "$INSTALL_LOCK"; fi
  if [ ! -e "$INSTALL_LOCK" ]; then SUDO touch "$INSTALL_LOCK"; SUDO chmod 0644 "$INSTALL_LOCK"; fi
  TEAPORT_INSTALL_LOCKED=1 flock -n -o -E 75 "$INSTALL_LOCK" bash "$me" ${ARGS[@]+"${ARGS[@]}"} || rc=$?
  if [ "$rc" = 75 ]; then die "another install.sh is running on this box (it holds $INSTALL_LOCK) — let it finish, then run this again"; fi
  exit "$rc"
}

# --- root owns the install ------------------------------------------------------
# /opt/teaport ($PREFIX) and /var/lib/teaport ($STATE) are root's, and so is everything an
# install keeps in them; the units run as the run user and only read there. `teaport
# update` runs this installer as root, and the run user may start that without a password
# (the polkit rule packaging/deb/sudoers-sync writes): a tree they could write would let
# them aim its root writes anywhere. Installers before this one gave both trees to the run
# user, and a tree that was theirs cannot be made root's in place (an ACL, an open handle,
# a plant would survive), so own_install_trees has packaging/install/root_layout.py
# REBUILD them once, from what can be checked, and swap them in (the script says what it
# carries over and why). From then on its marker, $PREFIX/.root-layout, makes this a check.
# own_dir <dir> -- the directory itself root's and 0755 (never a symlink: its parent is root's).
own_dir() {
  if [ -L "$1" ]; then die "$1 is a symlink — the installer's trees must be directories; remove it and run again"; fi
  SUDO mkdir -p "$1"; SUDO chown root:root "$1"; SUDO chmod 0755 "$1"
}
BRAIN_TREE_INCOMPLETE=0   # the rebuild left brain package files out; an install of the package puts them back
own_install_trees() {
  if [ "$DRY_RUN" = 1 ]; then printf '  [dry-run] make sure %s and %s are root'"'"'s (rebuilt once, on a box an older installer set up)\n' "$PREFIX" "$STATE"; return 0; fi
  sudo_ready "make sure the install trees are root's"
  local rc=0
  SUDO python3 -I "$HERE/packaging/install/root_layout.py" migrate "$PREFIX" "$STATE" "$BRAIN_PKG" || rc=$?
  case "$rc" in
    0) ;;
    3) BRAIN_TREE_INCOMPLETE=1 ;;
    *) die "could not make $PREFIX and $STATE root's (packaging/install/root_layout.py) — nothing was installed" ;;
  esac
}
# brain_tree_complete -- the brain package was installed: its tree is whole again, which the
# rebuild's marker records (root_layout.py's COMPLETE).
brain_tree_complete() {
  [ "$DRY_RUN" != 1 ] || return 0
  printf "rebuilt as root's\n" | SUDO tee "$PREFIX/.root-layout" >/dev/null || true
  BRAIN_TREE_INCOMPLETE=0
}
# brain_tree_needed <what> -- stop a run that would restart the brain on a tree the rebuild
# could not bring over whole.
brain_tree_needed() {
  [ "$BRAIN_TREE_INCOMPLETE" = 1 ] || return 0
  die "the brain's files are not all in place since $PREFIX was rebuilt as root's — run install.sh --only brain first (it puts them back), then $1 again"
}

# --- manifest ----------------------------------------------------------------
# A release manifest is trusted for its signature, not for where it was read: <manifest>.sig
# must verify against the release keys (brain/teaport_brain/manifest_sig.py, which runs
# ssh-keygen -Y verify) before anything is read out of it, and a manifest named
# <channel>.json must say it is that channel's. The keys are the brain package's
# ($MANIFEST_SIGNERS_PKG), else, on a box with no package yet (a first install), this
# checkout's manifest/allowed_signers. A URL, a file:// URL and a path are treated alike: the
# signature is read from beside the manifest (<url>.sig, <path>.sig), so a local mirror that
# copies both verifies as the download host does. Only a LOCAL manifest with no .sig beside
# it can be let through, and only when the person running this asks for it on purpose:
# TEAPORT_MANIFEST_UNSIGNED=1 (a dev box's own manifest). teaport update never sets it: it
# hands this run its own copy of the manifest it verified, the signature beside it, and that
# pair is verified again here.
MANIFEST_SIGNERS_PKG=/usr/lib/teaport/allowed_signers
# The download host: every artifact, and the license gate's api and gated prefixes, are on it
# (manifest/check.py's HOST).
DOWNLOAD_HOST=get.teaspoon.tech
MANIFEST_CHECK_PY="$HERE/brain/teaport_brain/manifest_sig.py"
MANIFEST_UNSIGNED="${TEAPORT_MANIFEST_UNSIGNED:-0}"
MF=""      # local path to the fetched manifest (its signature, when it has one, at $MF.sig)
GATED=()     # the verified manifest's access.gated: URL prefixes that download only with DL_TOKEN
DL_TOKEN=""  # eula_gate's: the download token for this run's acceptance
MF_DIR=""  # the private directory (mktemp -d) both are in, removed when the run exits
manifest_cleanup() {
  if [ -n "${MF_DIR:-}" ]; then rm -rf "$MF_DIR"; fi
}
# exit_trap_base — the run's standing EXIT trap: the manifest's cleanup, and the old SIP
# brain put back while it is detached. A trap set for a while (the OpenClaw gateway's) runs
# its own command and then this, and goes back to this when it is done, never clearing it.
# Each cleanup runs on its own (|| true): one that fails, under set -e, does not skip the
# next.
exit_trap_base() {
  if [ "${SIP_BRAIN_DETACHED:-0}" = 1 ]; then echo 'sip_brain_restore || true; manifest_cleanup || true'
  else echo 'manifest_cleanup || true'; fi
}
manifest_signers() {
  if [ -f "$MANIFEST_SIGNERS_PKG" ]; then echo "$MANIFEST_SIGNERS_PKG"; else echo "$HERE/manifest/allowed_signers"; fi
}
fetch_manifest() {
  # A directory of the run's own: a name beside a mktemp file in /tmp ($MF.sig) is one
  # another user could create first.
  manifest_cleanup
  MF_DIR="$(mktemp -d)" || die "cannot make a temporary directory for the manifest"
  # The run's EXIT trap; sip_brain_detach's, when that came first, is kept in it.
  trap "$(exit_trap_base)" EXIT
  MF="$MF_DIR/manifest.json"
  local src="${MANIFEST_URL#file://}" said rc=0 unsigned=()
  case "$MANIFEST_URL" in
    /*|file://*)
      cp "$src" "$MF" || die "cannot read manifest: $src"
      if [ -f "$src.sig" ]; then cp "$src.sig" "$MF.sig" || die "cannot read the manifest's signature: $src.sig"; fi
      # Local: an absolute path or file:// only (manifest_sig.is_local says the same).
      [ "$MANIFEST_UNSIGNED" != 1 ] || unsigned=(--unsigned-ok) ;;
    *)
      curl -q -fsSL --retry 3 -o "$MF" "$MANIFEST_URL" || die "cannot fetch manifest: $MANIFEST_URL"
      # No signature there: none here, and the check below refuses the manifest.
      curl -q -fsSL --retry 3 -o "$MF.sig" "$MANIFEST_URL.sig" 2>/dev/null || rm -f "$MF.sig" ;;
  esac
  said="$(python3 -I "$MANIFEST_CHECK_PY" check "$MF" "$MF.sig" "$(manifest_signers)" \
            --source "$MANIFEST_URL" ${unsigned[@]+"${unsigned[@]}"} 2>&1)" || rc=$?
  [ "$rc" = 0 ] || die "the release manifest is refused, nothing was installed: $said"
  if [ -f "$MF.sig" ]; then log "manifest $MANIFEST_URL: $said"; else warn "manifest: $said (TEAPORT_MANIFEST_UNSIGNED=1)"; fi
  # Read only from the verified copy: which downloads carry the license gate's token, and
  # where who accepts the license (and later the acceptance id) is sent. Both must be https
  # on the download host, as manifest/check.py and the signing helper require: a backstop,
  # so a manifest that names another host for them is refused here too.
  local gated
  gated="$(python3 -I - "$MF" "$DOWNLOAD_HOST" <<'PY'
import json, re, sys
access = json.load(open(sys.argv[1])).get("access")
if access is None:
    sys.exit(0)
url = re.compile(r"https://" + re.escape(sys.argv[2]) + r"((?:/(?!\.\.?(?:/|$))[A-Za-z0-9._~-]+)+)(/?)")
def ok(value, prefix):
    m = url.fullmatch(value) if isinstance(value, str) else None
    return bool(m) and (m.group(2) == "/" or not prefix)
gated = access.get("gated") if isinstance(access, dict) else None
if not (isinstance(access, dict) and ok(access.get("api"), False) and isinstance(gated, list)
        and all(ok(p, True) for p in gated)):
    sys.exit(f"the release manifest's access (api, gated) is not https on {sys.argv[2]}")
for p in gated:
    print(p)
PY
)" || die "the release manifest is refused, nothing was installed: its license gate is not on $DOWNLOAD_HOST"
  GATED=()
  if [ -n "$gated" ]; then mapfile -t GATED <<<"$gated"; fi
}
# mget <dotted.key.path> — read a string leaf out of the manifest (python3 = always present).
mget() { python3 -I - "$MF" "$1" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
for k in sys.argv[2].split("."):
    d = d[k]
print(d)
PY
}

# voxtral_aux <aux|aux_sha256> <file name> — one entry of models.voxtral's aux maps ("" when
# there is none); the names have dots in them, which mget's dotted path cannot say.
voxtral_aux() { python3 -I - "$MF" "$1" "$2" <<'PY'
import json, sys
node = (json.load(open(sys.argv[1])).get("models") or {}).get("voxtral") or {}
value = (node.get(sys.argv[2]) or {}).get(sys.argv[3], "")
print(value if isinstance(value, str) else "")
PY
}

# sha256_ok <sha256> <what> -- die unless <sha256> is exactly 64 lowercase hex characters.
# sha256sum -c reads a value with a newline in it as several lines, and passes once one of them
# checks out ("<sha of anything>  /dev/null\nx" would accept any file): every manifest sha256
# goes through this before it reaches sha256sum.
sha256_ok() {
  [[ "$1" =~ ^[0-9a-f]{64}$ ]] \
    || die "the manifest's sha256 for $2 is not 64 lowercase hex characters — nothing is installed unchecked; republish the manifest"
}

# gated <url> — whether <url> downloads only with the license gate's token (access.gated).
gated() {
  local p
  for p in "${GATED[@]}"; do case "$1" in "$p"*) return 0 ;; esac; done
  return 1
}

# download <url> <dest> <sha256> — resumable, verified, idempotent.
download() {
  local url="$1" dest="$2" sha="$3"
  if [[ "$url" == *TODO* || "$sha" == TODO ]]; then
    [ "$DRY_RUN" = 1 ] && { warn "placeholder artifact $(basename "$dest") — a real install is blocked until artifacts publish"; return 0; }
    die "artifact not published yet: $(basename "$dest") — the manifest has a placeholder url/sha"
  fi
  # Nothing is installed unchecked: a manifest that names no sha256 for an artifact (a key
  # left out) would let whoever serves the url choose its bytes.
  if [ -z "$sha" ]; then
    [ "$DRY_RUN" = 1 ] && { warn "the manifest names no sha256 for $(basename "$dest") — a real install stops here"; return 0; }
    die "the manifest names no sha256 for $(basename "$dest") ($url) — nothing is installed unchecked; republish the manifest"
  fi
  sha256_ok "$sha" "$(basename "$dest")"
  if [ -f "$dest" ] && echo "$sha  $dest" | sha256sum -c --status 2>/dev/null; then
    log "have $(basename "$dest") (sha ok)"; return
  fi
  if [ "$DRY_RUN" = 1 ]; then
    log "download $(basename "$dest")"
    SUDO curl -q -fL --retry 3 -C - -o "$dest.part" "$url"
    return
  fi
  # A .part a stopped run left whole (curl had finished, the check had not): asking for the
  # bytes after its end is refused (416), so it is taken as it is.
  if [ -f "$dest.part" ] && echo "$sha  $dest.part" | sha256sum -c --status 2>/dev/null; then
    SUDO mv "$dest.part" "$dest"; log "have $(basename "$dest") (sha ok)"; return
  fi
  log "download $(basename "$dest")"
  if gated "$url" && [ -z "$DL_TOKEN" ]; then dl_token "$url"; fi
  local code rc attempt
  for attempt in 1 2; do
    rc=0
    if gated "$url"; then
      # The token goes in on curl's stdin, never its arguments: those show in ps.
      code="$(printf 'Authorization: Bearer %s\n' "$DL_TOKEN" \
                | SUDO curl -q -fL --retry 3 -H @- -C - -w '%{http_code}' -o "$dest.part" "$url")" || rc=$?
    else
      code="$(SUDO curl -q -fL --retry 3 -C - -w '%{http_code}' -o "$dest.part" "$url")" || rc=$?
    fi
    [ "$rc" != 0 ] || break
    # 416: the .part is as long as the file or longer, yet not it (checked above), so no
    # resume can finish it: start again, once.
    if [ "$code" = 416 ] && [ "$attempt" = 1 ]; then SUDO rm -f "$dest.part"; continue; fi
    case "$code" in
      401|403) die "download refused (HTTP $code): $url — run the installer again (a download token lasts a day)" ;;
      *) die "download failed${code:+ (HTTP $code)} (is get.teaspoon.tech live?): $url" ;;
    esac
  done
  # A bad .part is removed: `curl -C -` would resume it on every later run (the engine's
  # stage is kept across runs, #158), and fail the same way each time.
  # Every download is checked against the signed manifest's sha256 (gated ones too: the token
  # opens the gate, the sha256 decides what is installed).
  echo "$sha  $dest.part" | sha256sum -c --status || { SUDO rm -f "$dest.part"; die "sha256 mismatch: $dest (the download is removed; the next run starts it again)"; }
  SUDO mv "$dest.part" "$dest"
}

# --- EULA --------------------------------------------------------------------
# Manifest-driven license gate. The manifest pins the license version + text
# (engine.eula.{version,url,sha256}); acceptance is recorded per version in
# $STATE/eula-accepted.json, so re-runs repair silently and a changed license
# re-gates. The full text is displayed and explicitly accepted (clickwrap) —
# a URL pointer alone shows nobody anything on a headless box. With access.api in the
# manifest, the acceptance is also recorded with Teaspoon AI, and the gated downloads
# (access.gated) need the token that returns (see the header).
EULA_RECEIPT="$STATE/eula-accepted.json"

# receipt_get <field> — a field of the receipt, "" when it has none. The receipt is root's
# and 0600 (it holds the acceptance's id): read privileged when the plain read fails.
# Plain `sudo`, not SUDO: a read, so --dry-run does it too.
receipt_get() {
  [ -e "$EULA_RECEIPT" ] || return 0
  local py='import json,sys
v = json.load(open(sys.argv[1])).get(sys.argv[2])
print(v if isinstance(v, str) else "")'
  if [ -r "$EULA_RECEIPT" ]; then python3 -I -c "$py" "$EULA_RECEIPT" "$1" 2>/dev/null || true
  else sudo python3 -I -c "$py" "$EULA_RECEIPT" "$1" 2>/dev/null || true; fi
}

# api_post <url> <json> <out> — POST <json> to <url>, the response body into <out>; prints
# the HTTP status (000: no answer).
api_post() {
  local code
  code="$(printf '%s' "$2" | curl -q -sS --retry 3 --max-time 30 -o "$3" -w '%{http_code}' \
            -H 'content-type: application/json' --data-binary @- "$1" 2>/dev/null)" || true
  printf '%s\n' "${code:-000}"
}

# api_field <file> <field> — a string field of a JSON response, "" when absent.
api_field() {
  python3 -I -c 'import json,sys
try: v = json.load(open(sys.argv[1])).get(sys.argv[2])
except Exception: v = None
print(v if isinstance(v, str) else "")' "$1" "$2"
}

# device_id — a hash of this machine's id (not the id itself): which box an acceptance was
# made on, "" when it has none.
device_id() {
  [ -r /etc/machine-id ] || return 0
  printf 'teaport-device:%s' "$(tr -d '[:space:]' </etc/machine-id)" | sha256sum | cut -d' ' -f1
}

# eula_identity — who accepts: ACCEPT_EMAIL, and ACCEPT_USE (personal, or licensed with
# ACCEPT_LICENSE_ID). Asked on a terminal for what --email and --license-id did not give;
# without one, they must be given. No name is asked for: counsel's advice (2026-11-23).
ACCEPT_USE=""
eula_identity() {
  if [ -n "$ACCEPT_LICENSE_ID" ]; then ACCEPT_USE=licensed; fi
  if [ ! -t 0 ]; then
    [ -n "$ACCEPT_EMAIL" ] \
      || die "accepting the engine license without a terminal needs who accepts it: --email (and --license-id for licensed use)"
    ACCEPT_USE="${ACCEPT_USE:-personal}"
    return
  fi
  printf '\n  Teaspoon AI records who accepted the license.\n'
  while [ -z "$ACCEPT_EMAIL" ]; do read -r -p '  Your email address: ' ACCEPT_EMAIL || die "license not accepted — aborting"; done
  if [ -z "$ACCEPT_USE" ]; then
    local ans=""
    printf '  How will the engine be used?\n'
    printf '    1) personal use by an individual (free)\n'
    printf '    2) under a Teaspoon AI license (organizations, commercial use)\n'
    while :; do
      read -r -p '  1 or 2: ' ans || die "license not accepted — aborting"
      case "$ans" in 1) ACCEPT_USE=personal; break ;; 2) ACCEPT_USE=licensed; break ;; esac
    done
    if [ "$ACCEPT_USE" = licensed ]; then
      while [ -z "$ACCEPT_LICENSE_ID" ]; do read -r -p '  Your license id: ' ACCEPT_LICENSE_ID || die "license not accepted — aborting"; done
    fi
  fi
}

# eula_token <api> <acceptance id> [factory] — a new download token for an acceptance
# recorded earlier, or with "factory" for a factory install record (into DL_TOKEN). Returns
# 1 when the server will not give one for it any more (the license changed, it has no such
# acceptance, or the factory record is past its time or revoked): accept; 2 when it cannot
# be asked now (no answer, busy, failing). Dies for a revoked acceptance: a revoked factory
# record says nothing about the box's owner, who may still accept. The id gets tokens, so
# it goes to python in its environment, never its arguments.
eula_token() {
  local out code why; out="$(mktemp)"
  code="$(api_post "$1/token" "$(TEAPORT_ACCEPTANCE_ID="$2" python3 -I -c 'import json,os
print(json.dumps({"acceptance_id": os.environ["TEAPORT_ACCEPTANCE_ID"]}))')" "$out")"
  why="$(api_field "$out" message)"
  if [ "$code" = 200 ]; then DL_TOKEN="$(api_field "$out" token)"; fi
  rm -f "$out"
  case "$code" in
    200) [ -n "$DL_TOKEN" ] || die "the license server answered without a download token ($1/token)" ;;
    409|404|400|403)
      if [ "${3:-}" = factory ]; then
        warn "the license server no longer gives downloads for this box's factory install record (HTTP $code${why:+: $why}): the engine license is to be accepted"; return 1
      fi
      [ "$code" != 403 ] || die "the license server refuses this box's acceptance of the engine license${why:+: $why}"
      warn "the license server asks for the engine license to be accepted again: $why"; return 1 ;;
    *) warn "cannot get a download token from $1/token now (HTTP $code${why:+: $why})"; return 2 ;;
  esac
}

# dl_token <url> — the download token, got when the first gated download needs it: the
# license server could not be asked when eula_gate ran (EULA_API, EULA_ID).
EULA_API="" EULA_ID="" EULA_FACTORY=""
dl_token() {
  [ -n "$EULA_API" ] && [ -n "$EULA_ID" ] || die "no download token for $1: the engine license gate did not run"
  local rc=0
  eula_token "$EULA_API" "$EULA_ID" "$EULA_FACTORY" || rc=$?
  [ "$rc" = 0 ] || die "cannot download $1 without a token from the license server: run the installer again"
}

# eula_record <api> <version> <sha256> <method> — record this acceptance with Teaspoon AI:
# sets ACCEPTANCE_ID and DL_TOKEN. No record, no download: dies when it cannot.
ACCEPTANCE_ID=""
# installer_revision — this checkout's commit, for the acceptance record: git:<12 hex>, or
# unknown (no git, or a copy that is not a checkout).
installer_revision() {
  # Only this installer's own checkout: an install.sh copied into another repository is
  # "unknown", not that repository's commit.
  local r top
  top="$(git_read -C "$HERE" rev-parse --show-toplevel 2>/dev/null)" \
    && [ "$(cd "$top" && pwd -P)" = "$(cd "$HERE" && pwd -P)" ] \
    && r="$(git_read -C "$HERE" rev-parse --short=12 HEAD 2>/dev/null)" && [ -n "$r" ] \
    && { printf 'git:%s' "$r"; return; }
  printf unknown
}

eula_record() {
  local out code body why
  # Who accepts goes to python in its environment, not its arguments (ps shows those).
  body="$(TEAPORT_EMAIL="$ACCEPT_EMAIL" TEAPORT_LICENSE_ID="$ACCEPT_LICENSE_ID" \
          python3 -I -c 'import json,os,sys
a, e = sys.argv[1:], os.environ
d = {"channel": a[0], "eula_version": a[1], "eula_sha256": a[2], "method": a[3],
     "email": e["TEAPORT_EMAIL"], "use": a[4], "device_id": a[5], "installer": a[6]}
if a[4] == "licensed":
    d["license_id"] = e["TEAPORT_LICENSE_ID"]
print(json.dumps(d))' "$(mget channel 2>/dev/null || echo stable)" "$2" "$3" "$4" "$ACCEPT_USE" "$(device_id)" \
          "$(installer_revision)")"
  out="$(mktemp)"
  code="$(api_post "$1/accept" "$body" "$out")"
  why="$(api_field "$out" message)"
  if [ "$code" != 200 ]; then rm -f "$out"; die "the license server did not record the acceptance (HTTP $code${why:+: $why})"; fi
  ACCEPTANCE_ID="$(api_field "$out" acceptance_id)"; DL_TOKEN="$(api_field "$out" token)"; rm -f "$out"
  [ -n "$ACCEPTANCE_ID" ] && [ -n "$DL_TOKEN" ] || die "the license server answered without an acceptance id or download token"
}

# eula_keep_text <url> <sha256> <version> — a factory install (teaport#464) accepts no
# license, but keeps its text, checked against the manifest's SHA-256, as
# $STATE/EULA-v<version>.txt (0644, as an acceptance keeps it): the setup page shows it to the
# box's owner, who accepts it there (teaport#465), and the setup page has no internet. Best
# effort: without it, the owner reads it in Settings once the box is online.
eula_keep_text() {
  [ "$DRY_RUN" != 1 ] || return 0
  if [[ -z "$1" || "$1" == *TODO* || -z "$2" || "$2" == TODO ]]; then return 0; fi
  [ -e "$STATE/EULA-v$3.txt" ] && echo "$2  $STATE/EULA-v$3.txt" | sha256sum -c --status && return 0
  local txt; txt="$(mktemp)"
  if curl -q -fsSL --retry 3 -o "$txt" "$1" && echo "$2  $txt" | sha256sum -c --status; then
    own_dir "$STATE"
    SUDO install -m 0644 "$txt" "$STATE/EULA-v$3.txt"
  else
    warn "could not keep the engine license's text for the owner's setup ($1): they read it in Settings once the box is online"
  fi
  rm -f "$txt"
}

eula_gate() {
  local ver url sha api
  ver="$(mget engine.eula.version 2>/dev/null || echo 1.0)"
  url="$(mget engine.eula.url 2>/dev/null || echo "")"
  sha="$(mget engine.eula.sha256 2>/dev/null || echo "")"
  api="$(mget access.api 2>/dev/null || echo "")"; api="${api%/}"   # <api>/accept, not <api>//accept

  # Idempotent re-run: this license version is already accepted -> no prompt; with a
  # license server, a new token for that acceptance.
  local prev; prev="$(receipt_get version)"

  # A box the factory installed (teaport#464): the receipt holds the station's maker
  # acceptance ("method": "factory"), no one's acceptance of any license version, so its
  # version never counts as accepted. The license server says whether the record still
  # gets downloads (for MAKER_MAX_DAYS after the box was provisioned); when it does not, or
  # there is no license server to ask, or --accept-eula says someone accepts now, the
  # license is accepted below, as on any box.
  if [ "$(receipt_get method)" = factory ]; then
    local mid; mid="$(receipt_get acceptance_id)"
    if [ -n "$ACCEPT_EULA" ]; then
      log "a factory install record is here, but --accept-eula (TEAPORT_ACCEPT_EULA) was given: the license is accepted instead"
    elif [ -n "$api" ] && [ -n "$mid" ]; then
      if [ "$DRY_RUN" = 1 ]; then
        printf '  [dry-run] factory install record: get a download token from %s\n' "$api"; return
      fi
      local mrc=0
      eula_token "$api" "$mid" factory || mrc=$?
      if [ "$mrc" = 0 ] || [ "$mrc" = 2 ]; then
        EULA_API="$api" EULA_ID="$mid" EULA_FACTORY=factory
        log "factory install: the engine's files download under Teaspoon AI's record for this box (its owner accepts engine license v$ver later)"
        eula_keep_text "$url" "$sha" "$ver"
        return
      fi
    fi
    prev=""
  fi
  if [ -n "$prev" ] && [ "$prev" = "$ver" ]; then
    if [ -z "$api" ]; then log "engine license v$ver already accepted"; return; fi
    local id; id="$(receipt_get acceptance_id)"
    if [ -n "$id" ]; then
      if [ "$DRY_RUN" = 1 ]; then
        printf '  [dry-run] engine license v%s already accepted: get a download token from %s\n' "$ver" "$api"; return
      fi
      local rc=0
      eula_token "$api" "$id" || rc=$?
      # 2: the server cannot be asked now. Nothing may need downloading (a repair); the
      # first download that does asks again (dl_token).
      if [ "$rc" = 0 ] || [ "$rc" = 2 ]; then
        EULA_API="$api" EULA_ID="$id"; log "engine license v$ver already accepted"; return
      fi
    else
      warn "this box's acceptance of engine license v$ver is not recorded with Teaspoon AI — accept it again"
    fi
  elif [ -n "$prev" ]; then
    warn "engine license changed (accepted: v$prev, current: v$ver) — re-acceptance required"
  fi

  if [ "$DRY_RUN" = 1 ]; then
    printf '  [dry-run] display engine license v%s and require acceptance (type "accept")%s\n' "$ver" \
      "${api:+, then record it with $api}"
    return
  fi
  if [[ -z "$url" || "$url" == *TODO* ]]; then
    die "the engine license text is not published yet (manifest engine.eula.url is a placeholder)"
  fi

  # Fetch + verify the text. Fail closed: a license you cannot read cannot be accepted, and one
  # the manifest names no checksum for is not shown as the license (like every download).
  [ -n "$sha" ] && [ "$sha" != TODO ] \
    || die "the manifest names no sha256 for the engine license (engine.eula.sha256) — republish the manifest"
  sha256_ok "$sha" "the engine license"
  local txt; txt="$(mktemp)"
  curl -q -fsSL --retry 3 -o "$txt" "$url" || die "cannot fetch the engine license: $url"
  echo "$sha  $txt" | sha256sum -c --status || die "engine license text failed sha256 verification"

  local method="tty"
  if [ -n "$ACCEPT_EULA" ]; then
    # The version, not a yes: whoever accepts this way names the license they read. A
    # mismatch does not say the current version, which is in the text's title.
    [ "$ACCEPT_EULA" = "$ver" ] \
      || die "--accept-eula=$ACCEPT_EULA does not name the current engine license: read $url, then pass the version its title names"
    log "engine license v$ver accepted non-interactively (--accept-eula=$ver — you confirm you have read it: $url)"
    method="flag"
  else
    [ -t 0 ] || die "the engine license needs acceptance — re-run on a TTY, or read $url and pass --accept-eula=<its version>"
    printf '\n  Teaport Engine License v%s — summary (the full text below governs):\n' "$ver"
    printf '    - personal use by individuals: free\n'
    printf '    - any organizational or commercial use: requires a written license (stefano@teaspoon.tech)\n\n'
    read -r -p '  Press Enter to read the license... ' _ || true
    if have less; then less "$txt"; elif have more; then more "$txt"; else cat "$txt"; fi
    printf '\n'
    read -r -p '  Type "accept" to accept the Teaport Engine License v'"$ver"' (anything else aborts): ' ans
    [ "$ans" = "accept" ] || die "license not accepted — aborting"
  fi
  local actual_sha; actual_sha="$(sha256sum "$txt" | cut -d' ' -f1)"
  if [ -n "$api" ]; then
    eula_identity
    eula_record "$api" "$ver" "$actual_sha" "$method"
  fi

  # Record the acceptance + keep the exact accepted text (both sides get a durable record).
  # The receipt is root's and 0600: its acceptance id gets download tokens.
  own_dir "$STATE"
  SUDO install -m 0644 "$txt" "$STATE/EULA-v$ver.txt"
  local rec; rec="$(TEAPORT_ACCEPTANCE_ID="$ACCEPTANCE_ID" TEAPORT_EMAIL="$ACCEPT_EMAIL" \
    TEAPORT_LICENSE_ID="$ACCEPT_LICENSE_ID" python3 -I -c 'import json,os,sys
a, e = sys.argv[1:], os.environ
d = {"version": a[0], "sha256": a[1], "date": a[2], "user": a[3], "method": a[4]}
if e["TEAPORT_ACCEPTANCE_ID"]:
    d.update(acceptance_id=e["TEAPORT_ACCEPTANCE_ID"], recorded_with=a[5],
             email=e["TEAPORT_EMAIL"], use=a[6])
    if a[6] == "licensed":
        d["license_id"] = e["TEAPORT_LICENSE_ID"]
print(json.dumps(d))' "$ver" "$actual_sha" "$(date -Is)" "$RUN_USER" "$method" "$api" "$ACCEPT_USE")"
  # 0600 before the id is written into it: tee keeps the mode of the file it truncates.
  SUDO install -m 0600 /dev/null "$EULA_RECEIPT"
  printf '%s\n' "$rec" | SUDO tee "$EULA_RECEIPT" >/dev/null
  log "engine license v$ver accepted (recorded in $EULA_RECEIPT${api:+ and with Teaspoon AI})"
}

# --- the engine license key (teaport#474 I1) ------------------------------------
# license_key <engine binary> — after the engine download: this box's license key asked for
# (or renewed), or with --license-file the customer's installed, by license_key.py as root
# (its header says what it sends and writes). <engine binary> is the one that will run: it
# computes the device id (as RUN_USER, with engine.env) and checks a license file. The
# helper prints one JSON object: what it did, and why. Only a factory box's failed
# provisioning stops the run (exit 3: its key came without its link secret, so its owner
# could never be linked); every other outcome is said and the run goes on, the engine
# running without a key under its build default (warn).
LICENSE_KEY_PY="$HERE/brain/teaport_brain/license_key.py"
license_key() {
  local bin="$1" out rc=0 state msg contact problem
  local args=(--run-user "$RUN_USER" --engine "$bin" --engine-env "$ETC/engine.env" --state "$STATE")
  if [ "$DRY_RUN" = 1 ]; then
    if [ -n "$LICENSE_FILE" ]; then
      printf '  [dry-run] check %s with %s --license-status as %s, then install it as /etc/teaport/license.json (root, its group %s, 0640)\n' \
        "$LICENSE_FILE" "$bin" "$RUN_USER" "$RUN_USER"
    else
      printf '  [dry-run] ask the license server for this device'"'"'s engine license key, or renew it (ids only: the acceptance or factory record, %s --device-id), into /etc/teaport/license.json\n' "$bin"
    fi
    return 0
  fi
  [ -f "$LICENSE_KEY_PY" ] || die "missing $LICENSE_KEY_PY (an incomplete checkout?)"
  if [ -n "$LICENSE_FILE" ]; then
    out="$(SUDO python3 -I "$LICENSE_KEY_PY" install --file "$LICENSE_FILE" "${args[@]}")" || rc=$?
    msg="$(license_field "$out" message)"
    [ "$rc" = 0 ] || die "the license file was not installed: ${msg:-license_key.py failed (exit $rc)}"
    log "engine license key: $msg"
    return 0
  fi
  out="$(SUDO python3 -I "$LICENSE_KEY_PY" fetch "${args[@]}")" || rc=$?
  state="$(license_field "$out" state)"; msg="$(license_field "$out" message)"
  contact="$(license_field "$out" contact)"; problem="$(license_field "$out" mode_problem)"
  if [ -n "$problem" ]; then warn "$ETC/engine.env: $problem — write off, warn or on (or remove it)"; fi
  if [ "$rc" = 3 ]; then die "engine license key: $msg"; fi
  case "$state" in
    issued|renewed) log "engine license key $(license_field "$out" license_id) ($(license_field "$out" tier)): $msg" ;;
    kept) log "engine license key: $msg" ;;
    refused|eula_changed)
      warn "engine license key: $msg${contact:+ (licensing: $contact)} — the engine runs without a new key under its default (warn)" ;;
    *) warn "engine license key: ${msg:-license_key.py failed (exit $rc)} — the engine runs without a new key under its default (warn)" ;;
  esac
}
# license_file_check <engine binary> [--now] — --license-file's file checked by that engine,
# before the run changes anything; nothing is written. A file the engine refuses stops the
# run there. An engine that cannot check one (none yet, or one before license keys) returns
# 1, and the run checks again with the engine it downloads; with --now, it stops instead.
LICENSE_FILE_CHECKED=0
license_file_check() {
  [ -n "$LICENSE_FILE" ] && [ "$LICENSE_FILE_CHECKED" = 0 ] || return 0
  if [ "$DRY_RUN" = 1 ]; then
    printf '  [dry-run] check %s with %s --license-status before anything changes\n' "$LICENSE_FILE" "$1"
    return 0
  fi
  [ -f "$LICENSE_KEY_PY" ] || die "missing $LICENSE_KEY_PY (an incomplete checkout?)"
  local out rc=0 msg
  out="$(SUDO python3 -I "$LICENSE_KEY_PY" check --file "$LICENSE_FILE" --run-user "$RUN_USER" --engine "$1" \
           --engine-env "$ETC/engine.env" --state "$STATE")" || rc=$?
  msg="$(license_field "$out" message)"
  case "$rc" in
    0) LICENSE_FILE_CHECKED=1; log "license file $LICENSE_FILE: $msg" ;;
    5) if [ "${2:-}" = --now ]; then die "the license file cannot be checked, nothing was changed: $msg"; fi
       return 1 ;;
    *) die "the license file is refused, nothing was changed: ${msg:-license_key.py failed (exit $rc)}" ;;
  esac
}
# license_field <json> <field> — a string field of license_key.py's reply, "" when absent.
license_field() {
  python3 -I -c 'import json,sys
try: v = json.loads(sys.argv[1]).get(sys.argv[2])
except Exception: v = None
print(v if isinstance(v, str) else "")' "$1" "$2"
}

# --- phases ------------------------------------------------------------------
# The "l4t38" in the asset name predates JetPack 7.2 shipping L4T R39 (7.2-b187 installs an
# R39.2 rootfs with CUDA 13.2). The binary is CUDA-13 based and resolves its deps on both R38
# and R39, so the name is a stale label rather than a real target. Renaming it would mean
# republishing the artifact and the manifest, so the key stays put.
ASSET_KEY="l4t38-cu13"   # JetPack 7.2 / CUDA 13 — L4T R38 or R39
NV_TEGRA_RELEASE=/etc/nv_tegra_release   # there on a Jetson only (also install_arp_multihome)
L4T_RELEASE=""           # R-number from $NV_TEGRA_RELEASE; empty off-Jetson (dev/dry-run)

# l4t_gate [--plan] — the Jetson/L4T gate; sets L4T_RELEASE. --plan (--only engine): a dry
# run off a Jetson warns and goes on, so `--only engine --dry-run` shows its plan anywhere,
# as --only brain's does. The full run's dry run still asks for TEAPORT_ALLOW_NON_JETSON.
l4t_gate() {
  if [ -f "$NV_TEGRA_RELEASE" ]; then
    local l4t; l4t="$(sed -n 's/.*# R\([0-9]\+\).*/\1/p' "$NV_TEGRA_RELEASE" | head -1)"
    L4T_RELEASE="$l4t"
    case "$l4t" in
      38|39) log "Jetson L4T R$l4t (JetPack 7.2) — engine asset: $ASSET_KEY" ;;
      *) die "unsupported L4T R${l4t:-?} — the engine ships for JetPack 7.2 (L4T R38/R39, CUDA 13) only" ;;
    esac
  elif [ "$ALLOW_NON_JETSON" = 1 ]; then
    warn "not a Jetson — continuing because TEAPORT_ALLOW_NON_JETSON=1 (dev/dry-run only)"
  elif [ "${1:-}" = --plan ] && [ "$DRY_RUN" = 1 ]; then
    warn "not an NVIDIA Jetson ($NV_TEGRA_RELEASE missing) — showing the plan; a real run stops here"
  else
    die "not an NVIDIA Jetson ($NV_TEGRA_RELEASE missing)"
  fi
}

phase_preflight() {
  log "preflight"
  l4t_gate
  local freegb; freegb="$(df -Pk "$(dirname "$PREFIX")" 2>/dev/null | awk 'NR==2{print int($4/1048576)}')" || true
  [ -n "$freegb" ] && [ "$freegb" -lt 15 ] && warn "only ${freegb}GB free near $PREFIX (need ~15GB for engine + models)"
  check_brain_source
  have curl || die "curl is required"
  # Look at the status code rather than using -f: the bare host root serves 404 (only /dl,
  # /manifest, /eula exist), so -f would warn "downloads will fail" on every healthy install —
  # but ignoring the code entirely calls a 502 from the edge "reachable" and defers the outage
  # to the download, an EULA prompt and ~15GB later. So 404 is the ONE healthy error shape;
  # anything else — 5xx, 000 (curl's code for a DNS/TCP/TLS failure), or another 4xx (a WAF's
  # 403, a proxy's 429) — deserves the early warning, because it is exactly the blocked-network
  # case that otherwise surfaces at the first download.
  if [ "$DRY_RUN" != 1 ]; then
    local code; code="$(curl -q -sS -o /dev/null -w '%{http_code}' --max-time 8 https://get.teaspoon.tech 2>/dev/null || true)"
    case "$code" in
      2*|3*|404) ;;
      *) warn "get.teaspoon.tech is not serving normally (HTTP ${code:-no response} — downloads will fail)" ;;
    esac
  fi
}

phase_sysdeps() {
  log "system deps: espeak-ng (engine G2P fallback), libopenblas0 (engine BLAS), libcudnn9-cuda-13 (engine TTS convs), logrotate (logs)"
  # espeak-ng is a hard runtime dep of the GPL-clean engine (arm's-length CLI child) —
  # but ONLY as the OOV + non-English fallback. The en-us G2P is the misaki-derived dict
  # that phase_engine installs to bin/g2p/; espeak-only en-us speaks robotic prosody.
  # libopenblas0 provides libopenblas.so.0, which the engine links against. JetPack does not
  # ship it, so without this the engine binary fails to load at first start.
  # libcudnn9-cuda-13 provides libcudnn.so.9: engine 1.5 on runs the Kokoro convs on
  # cuDNN (~2x TTS throughput, teagram-engine README). Full JetPack has it, the bare L4T
  # BSP does not; NVIDIA's Jetson apt repo, which L4T configures, carries it.
  SUDO apt-get update -qq
  SUDO apt-get install -y espeak-ng libopenblas0 libcudnn9-cuda-13 logrotate
  if [ "$DRY_RUN" != 1 ]; then engine_libs_check ""; fi
  setup_logs
}
# engine_libs_check <hint> — what the engine needs from the system at run time (see
# phase_sysdeps): espeak-ng, libopenblas.so.0, and libcudnn.so.9 (engine 1.5 on). The one
# copy: phase_sysdeps checks that its packages took, --only engine (which installs none)
# that the release it is about to start will find them. <hint> ends each message.
engine_libs_check() {
  local libs; libs="$(ldconfig -p 2>/dev/null || true)"
  have espeak-ng || die "espeak-ng not installed$1"
  contains 'libopenblas.so.0' "$libs" || die "libopenblas.so.0 not installed$1"
  contains 'libcudnn.so.9' "$libs" || die "libcudnn.so.9 not installed$1"
}

# --- logs: one store, capped -----------------------------------------------------------
# The L4T image keeps logs twice: journald's journal in RAM (volatile, capped at 10% of
# /run, gone at every reboot) and, forwarded from it, rsyslog's /var/log/syslog on disk,
# which nothing capped or rotated: the image ships without logrotate. One appliance had a
# 901 MB syslog grown since first boot, ~50 MB a day (two thirds of it the brain), and a
# component logging in a loop would have filled the disk.
# teaport reads its logs through journalctl only (teaport logs, doctor, this installer), so
# the journal becomes the one store: persistent, so the last boot's logs survive the next
# one; capped at JOURNAL_MAX_USE by journald itself, which also keeps 15% of the disk free
# (at most 4G: SystemKeepFree's default); and no longer forwarded to rsyslog. A journal
# entry takes several times its text on disk, so 2G is days to a couple of weeks at the
# box's rate, not a month: `journalctl --disk-usage` says how much it holds.
# /var/log/syslog then gets only what rsyslog reads itself (the kernel's messages), and
# logrotate, installed with the system packages, rotates that and the rest of /var/log with
# Ubuntu's own rules. (An old, big syslog takes about two weeks to free its space: logrotate's
# first run only records it, the weekly rule moves it to syslog.1, and delaycompress gzips
# that a week later. `sudo logrotate -f /etc/logrotate.conf` does it now.) Anything
# that read /var/log/syslog or auth.log for the services' lines (remote forwarding,
# fail2ban's file backend) reads the journal instead from here on.
# The journal config is install.sh's, like the units: $JOURNAL_DROPIN is rewritten on every
# run and wins, and the directory it lives in is kept at systemd's 0755, so it can be read
# back without sudo. An operator who wants something else puts it in a drop-in of their own
# named to sort after ours (zz-*.conf): journald reads the drop-ins in name order and the
# last one wins. (Setting Storage there? Set ForwardToSyslog too: with a volatile journal
# and no forwarding, nothing would be kept on disk.)
# Ours is named to sort after Ubuntu's journald.conf.d/syslog.conf (ForwardToSyslog=yes),
# so it wins over that; a "99-teaport.conf" would lose to it (digits sort before letters).
# journald is restarted only when the settings themselves are new to it: they differ from
# what it last took ($JOURNAL_APPLIED, written once a restart has worked) or from what the
# file on disk held (a deleted drop-in and a reboot). A comment-only change restarts
# nothing, and a restart that failed is tried again by the next run.
# Not covered here: logs that skip both journald and rsyslog (a container runtime's own
# files, say).
# write_root <path> <text>: a root-owned 0644 file holding <text>. The mode is set, not left
# to sudo's umask (a 0600 file would read back empty below, so every run would rewrite it
# and restart journald); install -D makes missing parents and leaves existing ones be.
write_root() {
  if [ "$DRY_RUN" = 1 ]; then printf '  [dry-run] write %s\n' "$1"; return 0; fi
  printf '%s\n' "$2" | SUDO install -D -m 0644 -o root -g root /dev/stdin "$1"
}
# journal_settings: the drop-in's text without comments and blank lines (what journald reads)
journal_settings() {
  grep -v -e '^[[:space:]]*[#;]' -e '^[[:space:]]*$' "$JOURNAL_DROPIN" 2>/dev/null || true
}
JOURNAL_CONF_D=/etc/systemd/journald.conf.d
JOURNAL_DROPIN=$JOURNAL_CONF_D/teaport.conf
JOURNAL_DIR=/var/log/journal
JOURNAL_APPLIED="$STATE/journald.applied"
JOURNAL_MAX_USE=2G
LOGROTATE_BIN=/usr/sbin/logrotate
setup_logs() {
  local settings target want have current applied timer skip=0 dir_ok=1
  # the journal config is the whole host's: a dev machine running this off-Jetson
  # (TEAPORT_ALLOW_NON_JETSON) keeps its own; a dry run still shows what a box would get
  if [ -z "${L4T_RELEASE:-}" ] && [ "$DRY_RUN" != 1 ]; then
    log "logs: not a Jetson — this machine's journald and logrotate setup are left as they are"
    return 0
  fi
  log "logs: the journal is the one store: persistent, capped at $JOURNAL_MAX_USE, no copy to /var/log/syslog; logrotate for the rest of /var/log"
  settings="$(printf '%s\n' "Storage=persistent" "SystemMaxUse=$JOURNAL_MAX_USE" "ForwardToSyslog=no")"
  target="$(printf '%s\n' "[Journal]" "$settings")"
  want="$(printf '%s\n' \
    "# teaport (install.sh setup_logs): the journal is the one log store. install.sh owns this" \
    "# file and rewrites it on every run. To change a setting, put it in a drop-in of your own" \
    "# that sorts after this one (zz-local.conf, say); if you set Storage there, set" \
    "# ForwardToSyslog too." \
    "$target")"
  have="$(cat "$JOURNAL_DROPIN" 2>/dev/null || true)"
  # what the file on disk sets: if it isn't $target, journald can't have these settings now
  # (a deleted or edited drop-in, then a reboot)
  current="$(journal_settings)"
  if [ "$want" != "$have" ]; then
    if ! { SUDO install -d -m 0755 "$JOURNAL_CONF_D" && write_root "$JOURNAL_DROPIN" "$want"; }; then
      warn "logs: could not write $JOURNAL_DROPIN — the journal stays as it was (logs are not capped)"
      # nothing to apply, unless the file there holds the settings journald lacks: read
      # again, since a write that failed half-way may have left it truncated
      current="$(journal_settings)"
      [ "$current" = "$target" ] || skip=1
    fi
  fi
  applied="$(cat "$JOURNAL_APPLIED" 2>/dev/null || true)"
  if [ "$skip" != 1 ] && [ "$settings" = "$applied" ] && [ "$current" = "$target" ]; then
    log "logs: journald has these settings already"
  elif [ "$skip" != 1 ]; then
    # $JOURNAL_DIR, made before journald needs it when it isn't there (setgid
    # systemd-journal), then systemd's own tmpfiles rules for it (its mode, owner and the
    # ACLs that let adm read it; they only adjust a directory that exists). Left to
    # journald, it would be root's alone until the next boot, and `teaport logs` as the
    # operator would lose lines.
    { { [ -d "$JOURNAL_DIR" ] || SUDO install -d -m 2755 -o root -g systemd-journal "$JOURNAL_DIR"; } &&
      SUDO systemd-tmpfiles --create --prefix "$JOURNAL_DIR"; } \
      || { warn "logs: could not set up $JOURNAL_DIR — it is set up at the next boot (or the next run)"; dir_ok=0; }
    # The restart applies the drop-in now (services' stdout streams survive it: journald
    # keeps them in systemd's fd store); the flush moves this boot's journal to disk. Neither
    # fails the install: both happen at the next boot, and the next run tries again.
    if SUDO systemctl restart systemd-journald; then
      SUDO journalctl --flush || warn "logs: journalctl --flush failed — this boot's journal moves at the next boot"
      # recorded only when all of it worked, so the next run retries what didn't
      if [ "$dir_ok" = 1 ]; then
        write_root "$JOURNAL_APPLIED" "$settings" \
          || warn "logs: could not record the journal settings in $JOURNAL_APPLIED — the next run restarts journald again"
      fi
    else
      warn "logs: systemd-journald did not restart — the new journal settings apply at the next boot (or the next run)"
    fi
  fi
  [ "$DRY_RUN" = 1 ] && return 0
  # The package enables and starts its timer; anything else is an operator's choice or a
  # box mid-setup: said, with what would fix it, not overridden.
  timer="$(systemctl is-enabled logrotate.timer 2>/dev/null || true)"
  case "$timer" in
    enabled|generated)
      systemctl is-active --quiet logrotate.timer \
        || warn "logs: logrotate.timer is not running — /var/log is not rotated until it is (systemctl start logrotate.timer)" ;;
    static) warn "logs: logrotate.timer is static — something else must start it at boot, or /var/log stops being rotated (systemctl status logrotate.timer)" ;;
    enabled-runtime|linked|linked-runtime|indirect|alias|transient)
      warn "logs: logrotate.timer is $timer — it does not start at boot, so /var/log may stop being rotated (systemctl enable logrotate.timer)" ;;
    masked|masked-runtime) warn "logs: logrotate.timer is $timer — /var/log is not rotated (systemctl unmask $([ "$timer" = masked-runtime ] && echo '--runtime ')logrotate.timer && systemctl enable --now logrotate.timer)" ;;
    disabled) warn "logs: logrotate.timer is disabled — /var/log is not rotated (systemctl enable --now logrotate.timer)" ;;
    ""|not-found) warn "logs: there is no logrotate.timer — /var/log is not rotated (apt-get install --reinstall logrotate)" ;;
    *) warn "logs: logrotate.timer is $timer — /var/log may not be rotated (systemctl status logrotate.timer)" ;;
  esac
}

# --- engine: staged, swapped in whole, one rollback away ---------------------------------
# The engine is a binary and the files of its own release (the manifest's g2p_dict note:
# "Must be the same engine release as the binary"): the G2P dict and POS tagger it reads
# from <exe_dir>/g2p/, from 1.7 on the Mandarin dict beside them and the AI watermark's
# weights it reads from <exe_dir>/watermark/, and the THIRD_PARTY_NOTICES.txt for what it is built from. Its two
# models go with it here too: a release that changes one changes what the binary loads.
# phase_engine used to download each over the live one in turn, so a run that failed half
# way (the dict's download, the binary's ldd) left a box whose next engine start mixed two
# releases, and nothing kept the one before: every rollback copy on the box was made by
# hand (#158). Now:
#
#   $PREFIX/engine.staged/<file>    the downloads: only the files whose sha256 differs
#                                   from the live one's. Kept across runs, each beside a
#                                   <file>.sha256 naming the file it is a download of, so
#                                   an interrupted download resumes (models are GBs) and
#                                   one of another release is never resumed into this one.
#                                   Gone once they are live.
#   $PREFIX/engine.rollback/<n>-<when>-<release>/
#                                   the engine as it was before a run changed it: its
#                                   files, the models the run replaced, the unit it ran
#                                   under (teaport-engine.service) and its manifest entry
#                                   (engine.json). <n> counts up, so the newest is the one
#                                   with the highest <n> whatever the clock says (a box
#                                   with no RTC can boot in another year; <when> is UTC,
#                                   for people). The newest $ENGINE_KEEP are kept.
#   $PREFIX/engine.swapping         there only while the staged files are moved in
#                                   (engine_swap_recover).
#
# A staged file goes live by rename (engine_swap_in): an engine that is running keeps the
# file it has open, and each path names a whole file throughout. --rollback engine renames
# a kept engine back in (engine_restore) after keeping the live one the same way, so a
# second rollback undoes the first. A file the run is about to replace is kept by a hard
# link, free even for a model: the rename that follows leaves the copy the only name of
# the old file. Every other engine file is copied, never linked: a hand deploy that cp's a
# binary over bin/voxtral writes into its inode, and would rewrite a linked copy with it.
# A model the run does not replace is not kept (it is the same in both). So a copy made by
# a run that changed a model holds the old model (the Voxtral one is ~4.4 GB) until it is
# pruned. The models' tekken.json/params.json are fetched in place (checked against their
# sha256 in models.voxtral.aux_sha256), and are not kept.
# Swapping a release directory behind one symlink would make the swap one rename; it would
# move the engine out of bin/ (which uv shares) and THIRD_PARTY_NOTICES.txt out of
# $PREFIX, where the unit, doctor and the docs name them: a follow-up, not this.
ENGINE_STAGE="$PREFIX/engine.staged"
ENGINE_ROLLBACKS="$PREFIX/engine.rollback"
ENGINE_SWAP_MARK="$PREFIX/engine.swapping"
ENGINE_KEEP=2
ENGINE_FILES=(bin/voxtral bin/g2p/kokoro_g2p.v2.dict bin/g2p/kokoro_pos.bin bin/g2p/kokoro_zh.v1.dict bin/watermark/perth_implicit.v2.bin THIRD_PARTY_NOTICES.txt)
ENGINE_MODELS=(models/voxtral/consolidated.safetensors models/kokoro/Kokoro_espeak_F16.gguf)
ENGINE_UNIT=/etc/systemd/system/teaport-engine.service   # where render_unit writes it
ENGINE_CHANGED=""   # the files this run staged (engine_fetch), as " <file> <file>..."
ENGINE_KEPT=""      # the rollback copy this run made (engine_keep_live)

# engine_fetch <url> <file> <sha256> — one engine file (a path under $PREFIX): left alone
# when the live one already matches <sha256>, else downloaded into $ENGINE_STAGE and
# added to ENGINE_CHANGED. download() resumes a partial one and skips a whole one.
engine_fetch() {
  local url="$1" rel="$2" sha="$3" dest="$ENGINE_STAGE/$2"
  # Checked before it is compared with the live file too (download() checks it again).
  if [ -n "$sha" ] && [[ "$url" != *TODO* ]] && [ "$sha" != TODO ]; then sha256_ok "$sha" "$rel"; fi
  if [ -f "$PREFIX/$rel" ] && echo "$sha  $PREFIX/$rel" | sha256sum -c --status 2>/dev/null; then
    log "have ${rel##*/} (sha ok)"
    if [ -e "$dest" ] || [ -e "$dest.part" ]; then SUDO rm -f "$dest" "$dest.part" "$dest.sha256"; fi
    return 0
  fi
  SUDO mkdir -p "$(dirname "$dest")"
  if [ "$(cat "$dest.sha256" 2>/dev/null || true)" != "$sha" ]; then
    if [ -e "$dest" ] || [ -e "$dest.part" ]; then SUDO rm -f "$dest" "$dest.part"; fi
    if [ "$DRY_RUN" != 1 ]; then printf '%s\n' "$sha" | SUDO tee "$dest.sha256" >/dev/null; fi
  fi
  download "$url" "$dest" "$sha"
  ENGINE_CHANGED="$ENGINE_CHANGED $rel"
}

# engine_release_from <release> <first> — whether that engine release is <first> or later,
# and so cannot be installed without the files that release on reads. One that is not a
# dotted number (a placeholder, "unknown", empty) counts as later: the check fails closed.
#   ENGINE_WATERMARK_FROM  engine.watermark: the release puts the AI watermark on its
#                          speech (the first cut from teagram-engine main@bd5974a or later)
#   ENGINE_ZH_FROM         engine.zh_dict: the release reads the Mandarin dict
#                          (teagram-engine #122)
# manifest/check.py holds the same lines (WATERMARK_FROM, ZH_FROM); keep the two in step.
ENGINE_WATERMARK_FROM=1.7
ENGINE_ZH_FROM=1.7
engine_release_from() {
  python3 -I - "$1" "$2" <<'PY'
import re, sys
rel, first = sys.argv[1], sys.argv[2]
num = lambda v: tuple(int(x) for x in v.split("."))
sys.exit(0 if not re.fullmatch(r"[0-9]+(\.[0-9]+)*", rel) or num(rel) >= num(first) else 1)
PY
}

# engine_describe <binary> — what the installed manifest says <binary> is. Sets
# ENGINE_RELEASE, its release ("unknown" when the manifest names another binary: a hand
# deploy's, say), and ENGINE_ENTRY, the manifest's engine entry for it as JSON, kept with a
# rollback copy so that `teaport update` names the right release after a rollback.
ENGINE_RELEASE="" ENGINE_ENTRY=""
engine_entry_py() { python3 -I - "$@" <<'PY'
import json, sys
try:
    e = json.load(open(sys.argv[1])).get("engine") or {}
except (OSError, ValueError, AttributeError):
    e = {}
if not sys.argv[3] or (e.get("assets") or {}).get(sys.argv[2], {}).get("sha256") != sys.argv[3]:
    e = {"release": "unknown"}
print("%s\t%s" % (e.get("release") or "unknown", json.dumps({"engine": e})))
PY
}
engine_describe() {
  local sha out
  sha="$(sha256sum "$1" 2>/dev/null | cut -d' ' -f1)" || sha=""
  out="$(engine_entry_py "$PREFIX/manifest.json" "$ASSET_KEY" "$sha" 2>/dev/null)" || out=""
  ENGINE_RELEASE="${out%%$'\t'*}" ENGINE_ENTRY="${out#*$'\t'}"
  # one plain path component: it names the rollback copy's directory
  case "$ENGINE_RELEASE" in ''|*[!A-Za-z0-9._-]*) ENGINE_RELEASE=unknown ;; esac
  case "$out" in *$'\t'*) ;; *) ENGINE_ENTRY='{"engine": {"release": "unknown"}}' ;; esac
}

# engine_copies — the rollback copies, newest first, NUL-separated: the directories whose
# name starts with the six-digit count engine_keep_live gives them. Anything else in there
# is not this installer's, and is neither a target nor pruned.
engine_copies() {
  local d
  while IFS= read -r -d '' d; do
    case "${d##*/}" in [0-9][0-9][0-9][0-9][0-9][0-9]-*) printf '%s\0' "$d" ;; esac
  done < <(find "$ENGINE_ROLLBACKS" -mindepth 1 -maxdepth 1 -type d -print0 2>/dev/null | sort -rz)
}

# engine_keep_live <files> — keep the live engine (ENGINE_FILES, the models among <files>,
# the unit it runs under, its manifest entry) as a new rollback copy, and set ENGINE_KEPT.
# <files> are the ones about to be replaced: linked, not copied (see above). Built under a
# .partial name and renamed once complete, so an interrupted copy is never taken for a
# rollback target. A copy that fails (a full disk) stops the run before anything moved.
engine_keep_live() {
  local replacing=" ${1:-} " rel snap fail d n=0
  ENGINE_KEPT=""
  if [ ! -f "$PREFIX/bin/voxtral" ]; then log "no live engine — nothing to keep for --rollback engine"; return 0; fi
  engine_describe "$PREFIX/bin/voxtral"
  while IFS= read -r -d '' d; do d="${d##*/}"; d="${d%%-*}"; if [ "$((10#$d))" -gt "$n" ]; then n="$((10#$d))"; fi; done < <(engine_copies)
  snap="$ENGINE_ROLLBACKS/$(printf '%06d' $((n + 1)))-$(date -u +%Y%m%dT%H%M%SZ)-$ENGINE_RELEASE"
  if [ "$DRY_RUN" = 1 ]; then
    printf '  [dry-run] keep the live engine (%s) for --rollback engine: %s\n' "$ENGINE_RELEASE" "$snap"; return 0
  fi
  fail="could not keep the live engine for a rollback in $snap (disk full?) — nothing was swapped"
  log "keeping the live engine ($ENGINE_RELEASE) for --rollback engine: $snap"
  SUDO rm -rf "$snap.partial"
  SUDO mkdir -p "$snap.partial" || die "$fail"
  for rel in "${ENGINE_FILES[@]}" "${ENGINE_MODELS[@]}"; do
    [ -f "$PREFIX/$rel" ] || continue
    SUDO mkdir -p "$(dirname "$snap.partial/$rel")" || { SUDO rm -rf "$snap.partial"; die "$fail"; }
    if contains " $rel " "$replacing"; then
      SUDO ln "$PREFIX/$rel" "$snap.partial/$rel" 2>/dev/null || SUDO cp -p "$PREFIX/$rel" "$snap.partial/$rel" \
        || { SUDO rm -rf "$snap.partial"; die "$fail"; }
    elif contains " $rel " " ${ENGINE_FILES[*]} "; then
      SUDO cp -p "$PREFIX/$rel" "$snap.partial/$rel" || { SUDO rm -rf "$snap.partial"; die "$fail"; }
    fi
  done
  if [ -f "$ENGINE_UNIT" ]; then
    SUDO tee "$snap.partial/teaport-engine.service" < "$ENGINE_UNIT" >/dev/null || { SUDO rm -rf "$snap.partial"; die "$fail"; }
  fi
  printf '%s\n' "$ENGINE_ENTRY" | SUDO tee "$snap.partial/engine.json" >/dev/null || { SUDO rm -rf "$snap.partial"; die "$fail"; }
  if SUDO test -f "$ENGINE_RECORD"; then
    SUDO cp "$ENGINE_RECORD" "$snap.partial/engine.release" || { SUDO rm -rf "$snap.partial"; die "$fail"; }
  fi
  SUDO mv "$snap.partial" "$snap"
  ENGINE_KEPT="$snap"
}

# engine_swap_in — make the staged files live: keep the live engine first (engine_keep_live),
# then rename each staged file over its live one. Nothing staged: nothing changes.
# The renames are one per file, so the engine is whole only before and after them. A rename
# that fails, or a run stopped in between (Ctrl-C, a kill), puts the kept engine back at
# once (engine_swap_abort); for what nothing can catch (SIGKILL, a power cut), the marker
# stays, and the next run puts the kept engine back first (engine_swap_recover).
engine_swap_in() {
  local rel
  if [ -z "$ENGINE_CHANGED" ]; then
    log "engine files: the live ones are the manifest's"
    if [ -e "$ENGINE_STAGE" ]; then SUDO rm -rf "$ENGINE_STAGE"; fi
    return 0
  fi
  engine_keep_live "$ENGINE_CHANGED"
  if [ "$DRY_RUN" = 1 ]; then printf '  [dry-run] move the new%s into %s\n' "$ENGINE_CHANGED" "$PREFIX"; return 0; fi
  printf '%s\n' "$ENGINE_KEPT" | SUDO tee "$ENGINE_SWAP_MARK" >/dev/null || die "cannot write $ENGINE_SWAP_MARK — nothing was swapped"
  trap 'engine_swap_abort "the run was stopped while it moved the engine files in"' INT TERM HUP
  for rel in $ENGINE_CHANGED; do
    { SUDO mkdir -p "$(dirname "$PREFIX/$rel")" && SUDO mv -f "$ENGINE_STAGE/$rel" "$PREFIX/$rel"; } \
      || engine_swap_abort "could not move $rel into place"
  done
  trap - INT TERM HUP
  SUDO rm -f "$ENGINE_SWAP_MARK"
  SUDO rm -rf "$ENGINE_STAGE"
  log "engine files live:$ENGINE_CHANGED"
  engine_prune
}

# engine_swap_abort <why> — a swap stopped half way: put the kept engine back, whole, and
# stop. With nothing kept (no engine before this run), say what to do instead.
engine_swap_abort() {
  trap - INT TERM HUP
  if [ -n "$ENGINE_KEPT" ] && [ -f "$ENGINE_KEPT/bin/voxtral" ]; then
    warn "$1 — putting the engine before this run back (${ENGINE_KEPT##*/})"
    engine_restore "$ENGINE_KEPT"
    SUDO rm -f "$ENGINE_SWAP_MARK"
    die "$1; the engine is back as it was before this run — run this again"
  fi
  die "$1; the engine files may be a mix of two releases — run this again to finish"
}

# engine_swap_recover — the marker of a swap that something uncatchable stopped (SIGKILL, a
# power cut): the live engine may be two releases at once, and starts that way. Put the
# engine kept before that swap back, whole, before this run looks at what is live; the
# run then stages and swaps as usual. Called by phase_engine and --rollback engine.
engine_swap_recover() {
  local kept
  [ -f "$ENGINE_SWAP_MARK" ] || return 0
  kept="$(cat "$ENGINE_SWAP_MARK" 2>/dev/null || true)"
  # Only ever one of ours: a direct child of $ENGINE_ROLLBACKS named as engine_keep_live names them.
  case "$kept" in "$ENGINE_ROLLBACKS"/[0-9][0-9][0-9][0-9][0-9][0-9]-*) ;; *) kept="" ;; esac
  case "$kept" in "$ENGINE_ROLLBACKS"/*/*|*..*) kept="" ;; esac
  if [ "$DRY_RUN" = 1 ]; then
    warn "an engine swap was stopped half way ($ENGINE_SWAP_MARK): a real run puts ${kept:+${kept##*/}, }the engine before it, back first"
    return 0
  fi
  if [ -n "$kept" ] && [ -f "$kept/bin/voxtral" ]; then
    warn "an engine swap was stopped half way — putting the engine before it back first (${kept##*/})"
    engine_restore "$kept"
  else
    warn "an engine swap was stopped half way, and nothing was kept from before it: this run replaces what is live"
  fi
  SUDO rm -f "$ENGINE_SWAP_MARK"
}

# engine_restore <copy> — rename a rollback copy's files back over the live ones (its models
# too, when it kept any), put its unit back (systemd reads it at the caller's daemon-reload)
# and its manifest entry, and remove the copy: it is the live engine now. A file the copy
# lacks (one its release did not have, or a model it did not replace) stays as it is.
# A copy without its binary is no engine: refused, loudly, before anything moves.
engine_restore() {
  local snap="$1" rel models=""
  if [ "$DRY_RUN" = 1 ]; then
    printf '  [dry-run] move the engine in %s back into %s, with its unit and manifest entry\n' "$snap" "$PREFIX"; return 0
  fi
  [ -f "$snap/bin/voxtral" ] || die "cannot put the engine in $snap back: it is gone or has no bin/voxtral — the live engine files were left as they are"
  for rel in "${ENGINE_FILES[@]}" "${ENGINE_MODELS[@]}"; do
    [ -f "$snap/$rel" ] || continue
    # The copy keeps a file as a hard link (engine_keep_live): one a stopped swap never
    # replaced is still the live file, and GNU mv refuses to move a file onto itself.
    if [ "$snap/$rel" -ef "$PREFIX/$rel" ]; then SUDO rm -f "$snap/$rel"; continue; fi
    { SUDO mkdir -p "$(dirname "$PREFIX/$rel")" && SUDO mv -f "$snap/$rel" "$PREFIX/$rel"; } \
      || die "could not move $rel back from $snap — the engine files may be a mix of two releases (what is left to move back is in $snap)"
    if contains " $rel " " ${ENGINE_MODELS[*]} "; then models="$models ${rel##*/}"; fi
  done
  if [ -f "$snap/teaport-engine.service" ]; then write_root "$ENGINE_UNIT" "$(cat "$snap/teaport-engine.service")"; fi
  if [ -f "$snap/engine.json" ]; then manifest_take "$snap/engine.json" engine; fi
  engine_record "$(SUDO head -n 1 "$snap/engine.release" 2>/dev/null || true)"
  SUDO rm -rf "$snap"
  log "engine files back from ${snap##*/}${models:+, with the model(s)$models}"
}

# engine_rollback_target — print the newest complete rollback copy; fail when there is none.
engine_rollback_target() {
  local d
  while IFS= read -r -d '' d; do
    case "$d" in *.partial) continue ;; esac
    if [ -f "$d/bin/voxtral" ]; then printf '%s\n' "$d"; return 0; fi
  done < <(engine_copies)
  return 1
}

# engine_prune — keep the newest $ENGINE_KEEP rollback copies and remove the rest, and any
# copy left incomplete (.partial, or without a binary). The live engine is not in there, so
# a count is all it takes; the copy this run made is never removed, whatever its place.
# Never fails the run. The hand-made bin/voxtral.rollback-* copies on some boxes are not
# this installer's, and stay.
engine_prune() {
  local d n=0
  while IFS= read -r -d '' d; do
    if [ -n "$ENGINE_KEPT" ] && [ "$d" -ef "$ENGINE_KEPT" ]; then n=$((n + 1)); continue; fi
    case "$d" in
      *.partial) ;;
      *) if [ -f "$d/bin/voxtral" ] && [ "$n" -lt "$ENGINE_KEEP" ]; then n=$((n + 1)); continue; fi ;;
    esac
    log "removing old engine rollback copy $d"
    SUDO rm -rf "$d" || warn "could not remove $d — harmless; remove it by hand"
  done < <(engine_copies)
}

# engine_record <release> — what teaport update's engine floor reads (update_apply.py
# box_engine): the release this installer itself put live, written by root from the release
# manifest it fetched and checked (phase_engine), or put back with a rollback copy
# (engine_restore; "" when the copy had none: no floor until the next engine install). Not
# $PREFIX/manifest.json: an older installer let the run user write that, and the rebuild
# (root_layout.py) carries it over as it was; this file it does not carry.
ENGINE_RECORD="$STATE/engine.release"
engine_record() {
  if [ -n "$1" ]; then write_root "$ENGINE_RECORD" "$1"
  elif [ "$DRY_RUN" != 1 ]; then SUDO rm -f "$ENGINE_RECORD"
  fi
}

# manifest_take <from.json> <key...> — set those top-level keys of the installed manifest
# ($PREFIX/manifest.json, what `teaport update` compares) to <from.json>'s, and leave the
# rest as it is: --only engine installs the engine and checks the models, not the brain or
# the plugin a new manifest may also name; a rollback puts back one engine entry.
manifest_take_py() { SUDO python3 -I - "$@" <<'PY'
import json, os, sys, tempfile
dest, src, keys = sys.argv[1], sys.argv[2], sys.argv[3:]
try:
    d = json.load(open(dest))
except (OSError, ValueError):
    d = {}
s = json.load(open(src))
for k in keys:
    if k in s:
        d[k] = s[k]
# A fresh name (O_EXCL), never a fixed one a symlink could stand in for.
fd, tmp = tempfile.mkstemp(prefix=".manifest.", dir=os.path.dirname(dest))
with os.fdopen(fd, "w") as f:
    json.dump(d, f, indent=2)
    f.write("\n")
os.chmod(tmp, 0o644)
os.replace(tmp, dest)
PY
}
manifest_take() {
  local from="$1"; shift
  if [ "$DRY_RUN" = 1 ]; then printf '  [dry-run] record the new "%s" in %s, and leave the rest of it\n' "$*" "$PREFIX/manifest.json"; return 0; fi
  manifest_take_py "$PREFIX/manifest.json" "$from" "$@" \
    || warn "could not record $* in $PREFIX/manifest.json — teaport update may name the wrong release"
}

# Every url + sha256 entry read here (and eula_gate's) is listed in manifest/check.py's
# REQUIRED, which the publish workflow checks before a manifest goes up: add one there
# when adding one here. models.voxtral.aux is optional (a file it does not name is skipped);
# one it names needs its sha256 in models.voxtral.aux_sha256.
phase_engine() {
  log "engine + models -> $PREFIX"
  # Root's (own_install_trees, at the start of the run); the engine reads them as the run user.
  SUDO mkdir -p "$PREFIX/bin/g2p" "$PREFIX/models/voxtral" "$PREFIX/models/kokoro"
  # The engine's own files and its models are staged, not downloaded over the live ones
  # (engine_fetch), and go live together once all of them have verified (engine_swap_in,
  # below). A swap a power cut stopped is put right first (engine_swap_recover).
  engine_swap_recover
  ENGINE_CHANGED=""
  engine_fetch "$(mget engine.assets.$ASSET_KEY.url)" bin/voxtral "$(mget engine.assets.$ASSET_KEY.sha256)"
  # The binary that will run: the staged one when it is new, the live one when it matched.
  local bin="$PREFIX/bin/voxtral" kept=""
  if contains " bin/voxtral " "$ENGINE_CHANGED "; then
    bin="$ENGINE_STAGE/bin/voxtral"; kept="; nothing was swapped: the live engine is untouched"
  fi
  SUDO chmod 0755 "$bin"
  # The preflight gate accepts R38 *and* R39 on the claim that this CUDA-13 binary resolves its
  # deps on both (see ASSET_KEY). Check the claim instead of trusting the label: an unresolved
  # .so is a crisp message here rather than a crash-looping unit after the ~15GB of models
  # below. phase_sysdeps already installed libopenblas0, so a miss now is a real ABI gap.
  if [ "$DRY_RUN" != 1 ]; then
    local unresolved; unresolved="$(as_user ldd "$bin" 2>/dev/null | grep 'not found' || true)"
    if [ -n "$unresolved" ]; then
      die "engine binary has unresolved libraries on this L4T (R${L4T_RELEASE:-?}):
$unresolved
the engine ships for JetPack 7.2 (L4T R38/R39, CUDA 13) — report this with the lines above$kept"
    fi
  fi
  # The en-us G2P dict MUST land at bin/g2p/ — the engine probes
  # <exe_dir>/g2p/kokoro_g2p.v2.dict (v2 header; an older binary keeps reading its own kokoro_g2p.dict, so a binary-only rollback works) and, if absent, silently degrades to
  # espeak-only English: every function word gets its stressed citation form,
  # the duration predictor doubles it, and speech goes robotic with no error
  # anywhere (shipped exactly so, 2026-08-05). espeak-ng (phase_sysdeps) is
  # only the OOV + non-English fallback, NOT the en-us G2P.
  # The dict is GENERATED FROM the misaki en-US gold/silver lexicons (Apache-2.0,
  # hexgrad and the misaki contributors) by teagram-engine tools/g2p_dict_convert.py —
  # flattened and merged, not a file copied from misaki. Attribution for it and for the
  # Apache-2.0 model weights below lives in the engine's THIRD_PARTY_NOTICES.txt.
  local g2p_url g2p_sha
  g2p_url="$(mget engine.g2p_dict.url 2>/dev/null)" || g2p_url=""
  g2p_sha="$(mget engine.g2p_dict.sha256 2>/dev/null)" || g2p_sha=""
  if [ -z "$g2p_url" ] || [ -z "$g2p_sha" ]; then
    # Fail-fast on a real install: shipping without the dict reproduces the 2026-08-05
    # incident. A preview must not abort mid-plan though — an operator pointing --dry-run
    # at an older (pre-g2p) manifest gets the full plan plus this heads-up.
    local g2p_msg="manifest has no engine.g2p_dict (url+sha256) — a box installed without the dict speaks robotic en-us prosody; republish the manifest"
    if [ "$DRY_RUN" = 1 ]; then warn "$g2p_msg"; else die "$g2p_msg"; fi
  else
    engine_fetch "$g2p_url" bin/g2p/kokoro_g2p.v2.dict "$g2p_sha"
  fi
  # The part-of-speech tagger beside the dict (kokoro_pos.bin, distilled from spaCy
  # en_core_web_sm tags; sources/licenses in the engine's NOTICE). The engine probes
  # <exe_dir>/g2p/kokoro_pos.bin; without it the dict still works but every homograph
  # (read/lead/live/content/...) reads its default form, with one journal line saying so.
  # Fail-fast like the dict: that is a silent quality regression, not an error.
  local pos_url pos_sha
  pos_url="$(mget engine.pos_model.url 2>/dev/null)" || pos_url=""
  pos_sha="$(mget engine.pos_model.sha256 2>/dev/null)" || pos_sha=""
  if [ -z "$pos_url" ] || [ -z "$pos_sha" ]; then
    local pos_msg="manifest has no engine.pos_model (url+sha256) — a box installed without the POS tagger reads every homograph in its default form; republish the manifest"
    if [ "$DRY_RUN" = 1 ]; then warn "$pos_msg"; else die "$pos_msg"; fi
  else
    engine_fetch "$pos_url" bin/g2p/kokoro_pos.bin "$pos_sha"
  fi
  # The Mandarin dict beside them (kokoro_zh.v1.dict: jieba's dictionary and HMM
  # probabilities, pypinyin's readings and misaki's spelling of each syllable, built by
  # teagram-engine tools/g2p_zh_build.py; attribution in the engine's THIRD_PARTY_NOTICES.txt). From engine 1.7 the zf_/zm_ voices read Mandarin
  # through it (teagram-engine #122); the engine probes <exe_dir>/g2p/kokoro_zh.v1.dict, and
  # without it those voices fall back to espeak, whose tones Kokoro cannot read, with one
  # journal line saying so. Fail-fast like the tagger for a release that reads it.
  local zh_url zh_sha zh_rel
  zh_rel="$(mget engine.release 2>/dev/null)" || zh_rel=""
  zh_url="$(mget engine.zh_dict.url 2>/dev/null)" || zh_url=""
  zh_sha="$(mget engine.zh_dict.sha256 2>/dev/null)" || zh_sha=""
  if [ -n "$zh_url" ] && [ -n "$zh_sha" ]; then
    engine_fetch "$zh_url" bin/g2p/kokoro_zh.v1.dict "$zh_sha"
  elif engine_release_from "$zh_rel" "$ENGINE_ZH_FROM"; then
    local zh_msg="manifest has no engine.zh_dict (url+sha256) for engine ${zh_rel:-?} — a box installed without it speaks Mandarin in tones Kokoro cannot read; republish the manifest"
    if [ "$DRY_RUN" = 1 ]; then warn "$zh_msg"; else die "$zh_msg"; fi
  else
    log "engine $zh_rel predates the Mandarin dict: no Mandarin dict to install"
  fi
  # The AI watermark's weights (perth_implicit.v2.bin: the embedder of Resemble AI's Perth
  # implicit watermarker, MIT, converted by teagram-engine tools/wm_convert.py; attribution
  # in the engine's THIRD_PARTY_NOTICES.txt). From engine 1.7 every TTS output carries
  # Perth's imperceptible watermark, the machine-readable mark EU AI Act Art. 50(2) asks of
  # synthetic audio (teagram-engine #125). The engine probes
  # <exe_dir>/watermark/perth_implicit.v2.bin; without it, it speaks UNMARKED with one
  # banner on stderr, or with VOX_REQUIRE_WATERMARK=1 (engine.env) refuses to serve.
  # Fail-fast like the dict for a release that marks; a release before 1.7 has no use for it.
  local wm_url wm_sha wm_rel
  wm_rel="$(mget engine.release 2>/dev/null)" || wm_rel=""
  wm_url="$(mget engine.watermark.url 2>/dev/null)" || wm_url=""
  wm_sha="$(mget engine.watermark.sha256 2>/dev/null)" || wm_sha=""
  if [ -n "$wm_url" ] && [ -n "$wm_sha" ]; then
    engine_fetch "$wm_url" bin/watermark/perth_implicit.v2.bin "$wm_sha"
  elif engine_release_from "$wm_rel" "$ENGINE_WATERMARK_FROM"; then
    local wm_msg="manifest has no engine.watermark (url+sha256) for engine ${wm_rel:-?} — a box installed without it speaks synthetic audio with no AI watermark; republish the manifest"
    if [ "$DRY_RUN" = 1 ]; then warn "$wm_msg"; else die "$wm_msg"; fi
  else
    log "engine $wm_rel predates the AI watermark: no watermark weights to install"
  fi
  # THIRD_PARTY_NOTICES.txt — the MIT/BSD/Apache-2.0 attributions (misaki, Marlin, Voxtral,
  # Kokoro, civetweb, fvad, ggml, …) for the engine binary and the dict above, per the engine
  # repo's own check-third-party gate. Three docs (this repo's THIRD_PARTY_LICENSES.md, this
  # manifest's g2p_dict._note, teagram-engine's README) all say this file "ships with the
  # engine download" — nothing downloaded it until now (#50). Fail-fast like the dict: a box
  # installed without it is out of compliance with every license it names, silently.
  local notices_url notices_sha
  notices_url="$(mget engine.notices.url 2>/dev/null)" || notices_url=""
  notices_sha="$(mget engine.notices.sha256 2>/dev/null)" || notices_sha=""
  if [ -z "$notices_url" ] || [ -z "$notices_sha" ]; then
    local notices_msg="manifest has no engine.notices (url+sha256) — a box installed without THIRD_PARTY_NOTICES.txt has no attribution text for its third-party components; republish the manifest"
    if [ "$DRY_RUN" = 1 ]; then warn "$notices_msg"; else die "$notices_msg"; fi
  else
    engine_fetch "$notices_url" THIRD_PARTY_NOTICES.txt "$notices_sha"
  fi
  engine_fetch "$(mget models.voxtral.url)" models/voxtral/consolidated.safetensors "$(mget models.voxtral.sha256)"
  engine_fetch "$(mget models.kokoro.url)"  models/kokoro/Kokoro_espeak_F16.gguf     "$(mget models.kokoro.sha256)"
  # A full run makes them live now (its restart is phase_services'). --only engine does it
  # itself, right before its restart, so that it can check the result and put the previous
  # engine back, models included (engine_swap).
  if [ "$ONLY" != engine ]; then engine_swap_in; fi
  # tekken.json / params.json ride alongside the voxtral model: their urls in
  # models.voxtral.aux, their sha256s in models.voxtral.aux_sha256 (a sibling, so the
  # {name: url} shape older installers read stays as it is). One the manifest names
  # without a sha256 is refused, as every other artifact is.
  local aux u sha
  for aux in tekken.json params.json; do
    u="$(voxtral_aux aux "$aux")"; sha="$(voxtral_aux aux_sha256 "$aux")"
    if [ -z "$u" ] || [ "$u" = TODO ]; then continue; fi
    if [ -z "$sha" ]; then
      local aux_msg="manifest has no sha256 for models.voxtral.aux $aux (models.voxtral.aux_sha256) — nothing is installed unchecked; republish the manifest"
      if [ "$DRY_RUN" = 1 ]; then warn "$aux_msg"; continue; fi
      die "$aux_msg"
    fi
    download "$u" "$PREFIX/models/voxtral/$aux" "$sha"
  done
  # --only engine records what it installed once the engine has come up on it (main_engine_only).
  if [ "$ONLY" != engine ]; then
    SUDO install -m 0644 "$MF" "$PREFIX/manifest.json"
    engine_record "$(mget engine.release)"
  fi
}

# sudo_ready <what> — sudo usable now, before anything moves: a password prompt in the
# middle of a swap would leave it half done for as long as it waits, or for good on
# Ctrl-C. (Why `sudo -n true` before `sudo -v`: see brain_swap.)
sudo_ready() {
  if [ "$(id -u)" != 0 ] && ! sudo -n true 2>/dev/null; then
    sudo -v || die "sudo is needed to $1 — nothing was swapped"
  fi
}

# wait_for_idle -- with TEAPORT_WAIT_IDLE_SECS set (teaport update's runs), the restart that
# would cut a conversation waits until nobody is talking to the box: the brain's
# /talk/status "live" (a call, a Talk session, a room conversation; a sleeping room mic is
# not one), asked with brain.env's token. Up to that long, then the run stops with nothing
# swapped; what it downloaded is kept, so the next try is quick. Only the restart waits:
# the downloads before it go on meanwhile. A brain that does not answer has no conversation
# to cut; one that answers but cannot be read is said, and does not hold the update.
WAIT_IDLE_SECS="${TEAPORT_WAIT_IDLE_SECS:-0}"
WAIT_IDLE_POLL_SECS=10
wait_for_idle() {
  case "$WAIT_IDLE_SECS" in ''|*[!0-9]*) return 0 ;; esac
  [ "$WAIT_IDLE_SECS" -gt 0 ] && [ "$DRY_RUN" != 1 ] || return 0
  local envtxt port token body code live said=0 deadline=$((SECONDS + WAIT_IDLE_SECS))
  envtxt="$(read_env_file "$ETC/brain.env" --lenient)"
  port="$(env_value "$envtxt" BRAIN_PORT)"; port="${port:-$BRAIN_PORT}"
  case "$port" in ''|*[!0-9]*) port="$BRAIN_PORT" ;; esac   # a port, never a host to send the token to
  token="$(env_value "$envtxt" GATEWAY_TOKEN)"
  body="$(mktemp)"
  while :; do
    # The token on curl's stdin (-K -), not its command line, where every user can read it.
    code="$(printf 'header = "Authorization: Bearer %s"\n' "${token//\\/}" \
      | curl -q -s -K - -o "$body" -w '%{http_code}' --max-time 5 "http://127.0.0.1:$port/talk/status" 2>/dev/null)" || true
    if [ "$code" = 000 ] || [ -z "$code" ]; then rm -f "$body"; return 0; fi
    if [ "$code" != 200 ]; then
      warn "cannot tell whether anyone is talking to the box (the brain's /talk/status answered $code) — going ahead"
      rm -f "$body"; return 0
    fi
    live="$(python3 -I -c 'import json,sys; print(1 if json.load(open(sys.argv[1])).get("live") else 0)' "$body" 2>/dev/null || echo 0)"
    if [ "$live" != 1 ]; then
      [ "$said" = 0 ] || log "nobody is talking now — going ahead"
      rm -f "$body"; return 0
    fi
    if [ "$said" = 0 ]; then
      log "someone is talking to the box — waiting for the conversation to end before restarting (up to $((WAIT_IDLE_SECS / 60)) min)"
      said=1
    fi
    if [ "$SECONDS" -ge "$deadline" ]; then
      rm -f "$body"
      die "someone was still talking to the box after $((WAIT_IDLE_SECS / 60)) min — nothing was swapped in; what was downloaded is kept, so the next try is quick"
    fi
    sleep "$WAIT_IDLE_POLL_SECS"
  done
}

# engine_verify — did the engine come up, and STAY up? It must listen on its port (ENGINE_PORT
# in engine.env, read privileged when the plain read fails, as brain_verify reads brain.env):
# the signal phase_verify and `teaport doctor` go by, since the engine binds it once its
# models are loaded, about a minute after it starts. It must do so in the invocation it
# started in: a new InvocationID, or a unit that is no longer active, is a crash its
# Restart= would otherwise hide. Then it must stay up through a settle window. Last, this
# start's own journal must not say the G2P dict failed to load (phase_verify's check, here
# scoped to the one invocation): that engine speaks robotic en-us (2026-08-05). A missing
# POS tagger only reads homographs in their default form, and a missing Mandarin dict only
# degrades the zf_/zm_ voices; each is said, and does not fail.
# Not a live turn: the engine serves one session at a time, and a real one may hold it.
engine_verify() {
  local port envtxt id now st i up=0 line sel
  envtxt="$(read_env_file "$ETC/engine.env" --lenient)"
  port="$(env_value "$envtxt" ENGINE_PORT)"; port="${port:-$ENGINE_PORT}"
  id="$(systemctl show -p InvocationID --value teaport-engine.service 2>/dev/null || true)"
  # Up to three minutes: the load takes about one, longer from a cold page cache, and
  # rolling back an engine that was only slow would cost another load.
  for i in $(seq 1 60); do
    st="$(systemctl is-active teaport-engine.service 2>/dev/null || true)"
    now="$(systemctl show -p InvocationID --value teaport-engine.service 2>/dev/null || true)"
    if [ "$st" != active ]; then warn "teaport-engine is ${st:-not active} while it loads"; return 1; fi
    if [ "$now" != "$id" ]; then warn "teaport-engine restarted while it loaded (crash-looping)"; return 1; fi
    if contains ":$port " "$(ss -ltn 2>/dev/null || true)"; then up=1; break; fi
    sleep 3
  done
  [ "$up" = 1 ] || { warn "teaport-engine did not listen on :$port within 3 minutes"; return 1; }
  for i in $(seq 1 15); do
    sleep 1
    st="$(systemctl is-active teaport-engine.service 2>/dev/null || true)"
    now="$(systemctl show -p InvocationID --value teaport-engine.service 2>/dev/null || true)"
    if [ "$st" != active ]; then warn "teaport-engine is ${st:-not active} after it came up"; return 1; fi
    if [ "$now" != "$id" ]; then warn "teaport-engine restarted after it came up (crash-looping)"; return 1; fi
  done
  sel=(-u teaport-engine.service --since '-10 min')
  if [ -n "$id" ]; then sel=("_SYSTEMD_INVOCATION_ID=$id"); fi
  # Each check reads the engine's own status line ("TTS: dict G2P ready|unavailable ..."),
  # not every line that names the thing: the warning banner a degraded engine prints after
  # it ("* TTS: en-us dict G2P or its POS tagger is NOT loaded", "* TTS: the AI watermark is
  # NOT loaded") names it too, and as the last match would hide the status line.
  line="$(SUDO journalctl "${sel[@]}" 2>/dev/null | grep -E 'TTS: dict G2P (ready|unavailable)' | tail -1 || true)"
  if contains "dict G2P unavailable" "$line"; then
    warn "the engine is running WITHOUT the en-us G2P dict (espeak-only fallback — robotic prosody): $line"; return 1
  fi
  line="$(SUDO journalctl "${sel[@]}" 2>/dev/null | grep -E 'TTS: POS tagger (ready|unavailable)' | tail -1 || true)"
  if contains "POS tagger unavailable" "$line"; then
    warn "the engine is running WITHOUT the POS tagger (homographs read in their default form): $line"
  fi
  # From 1.7 the engine says where its Mandarin dict is ("TTS: Mandarin G2P at <path>"), or
  # that it has none ("unavailable"); an older one says nothing.
  line="$(SUDO journalctl "${sel[@]}" 2>/dev/null | grep -E 'TTS: Mandarin G2P (at|ready|unavailable)' | tail -1 || true)"
  if contains "Mandarin G2P unavailable" "$line"; then
    warn "the engine is running WITHOUT the Mandarin dict (the zf_/zm_ voices fall back to espeak, whose tones Kokoro cannot read): $line"
  fi
  # From 1.7 the engine says whether it marks its speech (an older one says nothing): "AI
  # watermark on", "off" (VOX_TTS_WATERMARK=0), "unavailable", or "watermark needs <rate>"
  # (a model at another sample rate). VOX_REQUIRE_WATERMARK=1 makes one that does not mark
  # exit, which fails above; this catches an engine.env that sets it to 0.
  line="$(SUDO journalctl "${sel[@]}" 2>/dev/null | grep -E 'TTS: (AI watermark (on|off|unavailable)|watermark needs)' | tail -1 || true)"
  if contains "AI watermark unavailable" "$line" || contains "watermark needs" "$line"; then
    warn "the engine is running WITHOUT the AI watermark (its speech goes out unmarked): $line"; return 1
  fi
  if contains "AI watermark off" "$line"; then
    warn "the AI watermark is turned off in engine.env (VOX_TTS_WATERMARK=0): its speech goes out unmarked"
  fi
  log "teaport-engine is listening on :$port and stayed up"
}

# engine_restart — restart the engine on what is in place now and verify it. Only the engine
# is asked; the brain goes down and comes back with it (its Requires= on the engine, the
# engine's Upholds= on it) and reconnects. A restart that FAILS is a failed verify,
# returned, not a `set -e` exit that would skip engine_swap's rollback (see brain_restart).
engine_restart() {
  log "restarting teaport-engine (no speech for the minute its models take to load: a Talk session or a phone call in progress loses the engine, and the brain reconnects)"
  if ! SUDO systemctl restart teaport-engine.service; then warn "systemctl restart teaport-engine failed"; return 1; fi
  engine_verify || return 1
  # The brain is not judged (this path deploys the engine, and putting the engine back is
  # no fix for a brain), but a run that ends with the brain down must say so.
  if systemctl is-enabled --quiet teaport-brain.service 2>/dev/null && ! systemctl is-active --quiet teaport-brain.service 2>/dev/null; then
    warn "teaport-brain is $(systemctl is-active teaport-brain.service 2>/dev/null || true) after the engine restart — see: journalctl -u teaport-brain -n 50"
  fi
}

# engine_dropins_note — a drop-in changes the unit just rendered, and the engine runs with
# it: say so. A hand deploy can leave one in /run (shipping engine 1.5 by hand meant
# removing one, #158), and an ExecStart= in it runs another binary than the one this run
# installed, which the check after the restart would then vouch for. Not removed: it is
# not this installer's, and it may be there on purpose.
engine_dropins_note() {
  local d; d="$(systemctl show -p DropInPaths --value teaport-engine.service 2>/dev/null || true)"
  if [ -n "$d" ]; then
    warn "teaport-engine.service has drop-ins, which change the unit just rendered: $d — remove any a hand deploy left (then sudo systemctl daemon-reload)"
  fi
}

# engine_swap — --only engine's way live, once phase_engine has staged what differs from the
# manifest and env_add_missing has filled in engine.env: keep the live engine and move the
# staged files in (engine_swap_in), render the unit from this checkout, restart the engine
# and verify it (engine_restart). An engine that does not come back gets what ran before
# put back, its files and its unit, and the run fails. When nothing changed and the engine
# is running, it is checked but not restarted: a restart costs a minute without speech.
engine_swap() {
  local before after why="" journal="journalctl -u teaport-engine -n 100"
  if [ "$DRY_RUN" = 1 ]; then
    engine_swap_in
    render_unit teaport-engine.service.in teaport-engine.service
    printf '  [dry-run] systemctl daemon-reload; restart teaport-engine.service if any of the above changed it (or it is not running), verify it listens on :%s and stays up, and put the previous engine back if it does not\n' "$ENGINE_PORT"
    return 0
  fi
  sudo_ready "update and restart the engine"
  before="$(cat "$ENGINE_UNIT" 2>/dev/null || true)"
  engine_swap_in
  render_unit teaport-engine.service.in teaport-engine.service
  after="$(cat "$ENGINE_UNIT" 2>/dev/null || true)"
  SUDO systemctl daemon-reload
  engine_dropins_note
  if [ -n "$ENGINE_CHANGED" ]; then why="new engine files"; fi
  if [ "$before" != "$after" ]; then why="${why:+$why, }a new unit"; fi
  if [ "$ENV_ADDED" != 0 ]; then why="${why:+$why, }new engine.env keys"; fi
  if [ -z "$why" ] && systemctl is-active --quiet teaport-engine.service; then
    log "the engine's files, unit and engine.env have not changed — checking it, not restarting it"
    engine_verify || die "the engine is not healthy, and this run changed nothing it could put back — see: $journal"
    return 0
  fi
  log "teaport-engine: ${why:-it is not running}"
  if engine_restart; then return 0; fi
  # Put back all this run changed: the engine's files and models with its unit (the kept
  # copy), or the unit alone; and the keys it added to engine.env.
  local back=""
  if [ -n "$ENGINE_KEPT" ]; then
    engine_restore "$ENGINE_KEPT"; back="the engine files, models and unit (${ENGINE_KEPT##*/})"
  elif [ -n "$before" ] && [ "$before" != "$after" ]; then
    write_root "$ENGINE_UNIT" "$before"; back="the unit"
  fi
  if [ "$ENV_ADDED" != 0 ]; then env_put_back; back="${back:+$back, and }engine.env"; fi
  [ -n "$back" ] || die "the engine did not come back, and this run changed nothing it could put back — see: $journal"
  warn "the engine did not come back — put back as they were before this run: $back"
  SUDO systemctl daemon-reload
  if engine_restart; then
    die "rolled back: the engine is running on what it had before this run. The failed start is in: $journal"
  fi
  die "rolled back, but the engine is not healthy there either — see: $journal"
}

# check_brain_source — the checks that can run before anything is touched, on the checkout
# this installer runs from (it holds the unit templates, the udev rule and the installer
# itself; the brain is the .deb, not the checkout).
#
# Freshness: a checkout installs whatever it holds, so one that is behind its upstream
# installs OLDER units and rules than the branch it tracks -- an update that silently
# reverts merged work, with nothing failing and nothing logged. Operators' own checkouts
# do fall behind, so refuse it. A checkout with no upstream (CI, a detached tag) has
# nothing to be behind.
#
# git here only READS the checkout, with one exception: a fetch, so "behind" is judged
# against the remote as it is now. The fetch is skipped under root (`sudo ./install.sh`):
# it would leave root-owned objects and refs in the operator's .git, and root usually
# has no key for the remote anyway -- that run is judged against the last fetch, and says
# so. --no-optional-locks keeps `status` from rewriting .git/index (git's own flag for
# read-only callers like this one).
#
# What --only brain installs from the checkout, and so all its freshness check looks at:
# the units it renders (systemd), the busy lamp's udev rule (install_busy_lamp), the
# resolver's serve-stale drop-in (install_dns_resilience) -- and install.sh itself, which
# holds how the package is installed and verified, the ARP sysctl drop-in, and
# sip_brain_detach's and migrate_brain_dropins' unit edits. The price: a commit that
# touches install.sh for the engine or SIP alone also asks for a git pull first.
# Keep in step with those functions (test_install_brain_only.py checks the paths).
BRAIN_ONLY_PATHS=(systemd packaging/xvf3800 packaging/resolved packaging/install install.sh)
# The same for --only engine: the engine's unit template (render_unit) and install.sh, which
# holds how the engine is installed and the engine.env keys it adds. The engine itself
# comes from the manifest, not the checkout. (test_install_engine_only.py checks the paths.)
ENGINE_ONLY_PATHS=(systemd/teaport-engine.service.in packaging/install install.sh)
# brain_src_fetch -- fetch the checkout's upstream without ever stopping at a prompt:
# GIT_TERMINAL_PROMPT for https, ssh BatchMode for ssh, and a timeout for anything else.
# BatchMode only when neither the environment nor the repo names its own ssh command --
# overriding a deploy key's core.sshCommand would make every fetch fail.
brain_src_fetch() {
  local ssh=()
  if [ -z "${GIT_SSH_COMMAND:-}" ] && [ -z "$(git -C "$HERE" config core.sshCommand 2>/dev/null)" ]; then
    ssh=(GIT_SSH_COMMAND="ssh -o BatchMode=yes")
  fi
  env GIT_TERMINAL_PROMPT=0 "${ssh[@]}" timeout 30 git -C "$HERE" fetch --quiet 2>/dev/null
}
# git_read <args> -- git on the checkout, never configured by anything but the checkout
# itself: no global or system config, and no fsmonitor (a command `git status` would run).
git_read() { GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 git -c core.fsmonitor=false "$@"; }
check_brain_source() {
  have git && [ -e "$HERE/.git" ] || return 0
  local up behind
  # A checkout git refuses to read (a "dubious ownership" refusal, say, under `su -`) must
  # say so: returning quietly would skip the freshness check with nothing on screen.
  if ! git_read -C "$HERE" rev-parse --git-dir >/dev/null 2>&1; then
    warn "git cannot read $HERE as this user — its freshness is NOT checked: $(git_read -C "$HERE" rev-parse --git-dir 2>&1 | head -1)"
    return 0
  fi
  up="$(git_read -C "$HERE" rev-parse --abbrev-ref --symbolic-full-name '@{u}' 2>/dev/null)" || return 0
  # --dry-run touches nothing, .git included: judge against the last fetch.
  if [ "$DRY_RUN" = 1 ]; then :
  elif [ "$(id -u)" = 0 ]; then warn "running as root: not fetching $up into $HERE — checking against its last fetch"
  elif ! brain_src_fetch; then
    warn "cannot fetch $up — checking this checkout against the last fetch instead"
  fi
  # A full install consumes the whole checkout, so any upstream commit counts. --only brain
  # consumes only BRAIN_ONLY_PATHS (--only engine, ENGINE_ONLY_PATHS), so upstream commits
  # that touch none of them (the engine's, the plugin's, docs) do not make it stale and are
  # not refused.
  local scope=() what="" paths=("${BRAIN_ONLY_PATHS[@]}")
  if [ "$ONLY" = engine ]; then paths=("${ENGINE_ONLY_PATHS[@]}"); fi
  if [ -n "$ONLY" ]; then scope=(-- "${paths[@]}"); what=" in what --only $ONLY installs (${paths[*]})"; fi
  behind="$(git_read -C "$HERE" rev-list --count "HEAD..$up" "${scope[@]}" 2>/dev/null)" || behind=0
  if [ "$behind" -gt 0 ]; then
    local msg="this checkout ($HERE) is $behind commit(s) behind $up$what — it would install older code than $up holds. git pull first"
    if [ "$ALLOW_STALE_SOURCE" = 1 ]; then warn "$msg (installing anyway: TEAPORT_ALLOW_STALE_SOURCE=1)"
    elif [ "$DRY_RUN" = 1 ]; then warn "$msg (a real run stops here)"
    else die "$msg, or set TEAPORT_ALLOW_STALE_SOURCE=1 to install it anyway"; fi
  fi
  local p dirty=""
  for p in "${paths[@]}"; do
    if [ -n "$(git_read -C "$HERE" --no-optional-locks status --porcelain -- "$p" 2>/dev/null)" ]; then dirty="$dirty $p"; fi
  done
  if [ -n "$dirty" ]; then warn "uncommitted changes in $HERE are used too:$dirty"; fi
}

# brain_units — which units a --only brain swap (or --rollback brain) restarts. Sets
# SWAP_JUDGE, the brain processes whose health decides the swap, and SWAP_ALSO, units
# restarted with them but never judged. Only brain processes are judged: this path
# deploys the brain, and a failure anywhere else is not something swapping the brain
# back can fix — blaming it on the brain rolled good packages back.
#   teaport-brain: when it is active OR enabled. Enabled catches a brain crash-looping at
#     update time ("activating (auto-restart)", not active) — the run most likely to be
#     fixing it. Active catches one running although disabled (teaport-engine Upholds= it).
#     It is the ONE brain unit: Talk and the phone line's SIP front-end both run in it.
#   The SIP gateway (teaport-sip) is not restarted: the brain reconnects to it, and it
#   replays a call in progress to the restarted brain (teaport-sip#3).
SWAP_JUDGE=""; SWAP_ALSO=""
brain_units() {
  SWAP_JUDGE=""; SWAP_ALSO=""
  if systemctl is-active --quiet teaport-brain.service 2>/dev/null \
     || systemctl is-enabled --quiet teaport-brain.service 2>/dev/null; then
    SWAP_JUDGE="teaport-brain.service"
  fi
  # The local audio bridge runs brain code from the venv too, but it is a /talk client, not
  # a brain: restarted onto the new venv, never judged (a missing card is not a bad brain).
  if systemctl is-active --quiet teaport-local-audio.service 2>/dev/null; then
    SWAP_ALSO="${SWAP_ALSO:+$SWAP_ALSO }teaport-local-audio.service"
  fi
}

# brain_verify <units...> — did the units just restarted on the swapped-in venv come up
# and STAY up? teaport-brain must answer /health, which it only does once the app has
# imported everything and bound its port; then every unit must stay active, in the SAME
# invocation, through a settle window — a crash a few seconds in (the SIP front-end
# starts once the port is bound) shows as a restart, not as a failed start.
#
# The invocation, not NRestarts: systemd resets NRestarts on every start it did not make
# itself (teaport-engine's Upholds= makes such starts). InvocationID changes on every
# start however it came about, and the window is polled throughout. A crash inside it
# shows either as a new InvocationID or as a unit that is not active; the window
# outlasts the few seconds an import failure takes to kill the process.
#
# Not a live turn: the brain holds one conversation at a time, so a turn driven from
# here would be refused while a real one is live, or hold the box against one.
# The pipeline's in-process models were exercised by the package's self-check in CI.
FAILED_UNIT=""
brain_verify() {
  local u i n port now up=0 ids=()
  FAILED_UNIT=teaport-brain.service
  # brain.env can be root-only (a first install under plain sudo — see read_env_file). A
  # port read that fell back to the default would poll the wrong port and roll back a
  # healthy brain, so it is read privileged when the plain read fails.
  local envtxt=""
  envtxt="$(read_env_file "$ETC/brain.env" --lenient)"
  port="$(env_value "$envtxt" BRAIN_PORT)"; port="${port:-$BRAIN_PORT}"
  if contains teaport-brain.service "$*"; then
    local deadline=$((SECONDS + 90))
    while [ "$SECONDS" -lt "$deadline" ]; do
      if curl -q -fsS -o /dev/null --max-time 2 "http://127.0.0.1:$port/health" 2>/dev/null; then up=1; break; fi
      sleep 2
    done
    [ "$up" = 1 ] || { warn "teaport-brain did not answer http://127.0.0.1:$port/health within 90 s"; return 1; }
  fi
  for u in "$@"; do ids+=("$(systemctl show -p InvocationID --value "$u" 2>/dev/null || true)"); done
  for i in $(seq 1 15); do
    sleep 1; n=0
    for u in "$@"; do
      FAILED_UNIT="$u"
      if ! systemctl is-active --quiet "$u"; then warn "$u is $(systemctl is-active "$u" 2>/dev/null || true) after the swap"; return 1; fi
      now="$(systemctl show -p InvocationID --value "$u" 2>/dev/null || true)"
      if [ "$now" != "${ids[$n]}" ]; then warn "$u restarted after the swap (crash-looping)"; return 1; fi
      n=$((n + 1))
    done
  done
}

# brain_restart <extra> <units...> — restart <units> (and <extra>, a word list of units to
# restart alongside but not judge, or "") and verify <units>. A restart that FAILS is a
# failed verify, returned — not a `set -e` exit that would skip brain_swap's rollback and
# leave the link on a venv nothing has vouched for (a dependency job failing or the start
# rate limit make systemctl return non-zero).
brain_restart() {
  local extra="$1" u; shift
  log "restarting $extra${extra:+ }$* (a live Talk session is dropped; a phone call is held by the gateway and resumed)"
  # shellcheck disable=SC2086  # $extra is a word list of unit names
  if ! SUDO systemctl restart $extra "$@"; then
    warn "systemctl restart failed"
    FAILED_UNIT="$1"
    for u in "$@"; do if ! systemctl is-active --quiet "$u"; then FAILED_UNIT="$u"; break; fi; done
    return 1
  fi
  brain_verify "$@"
}

# --- the brain: the teaport-brain .deb (#60) -----------------------------------------
# The brain is a package, built in CI from brain/uv.lock against the system python3.12
# (packaging/build-deb.sh) and installed here with apt: /opt/teaport/brain (the venv),
# /usr/bin/teaport, /usr/lib/teaport/{config_apply.py,sudoers-sync}. Nothing is built on
# the box. Where the .deb comes from:
#   TEAPORT_BRAIN_DEB=<file>   a package you have (CI's brain-deb artifact, or one built
#                              with packaging/build-deb.sh on a build host)
#   the manifest's brain.deb   {url, sha256}: downloaded and verified
# Installing it is the whole update: its postinst writes the config page's sudoers line,
# links the old /opt/teaport/venv path, and restarts the brain's units; teaport-brain is
# Type=notify, so a brain that never becomes ready fails the install.
#
# Every package that is installed is kept in $BRAIN_DEBS (the newest $BRAIN_DEB_KEEP, and
# the installed one): the way back is `apt-get install --allow-downgrades` of the one
# before it, which is what --rollback brain and a failed --only brain do. The first
# release of the package is the oldest a box can go back to: a box that still has the
# pre-package venv has no earlier package to return to.
BRAIN_PKG=teaport-brain
BRAIN_DEBS=/var/cache/teaport
BRAIN_DEB_KEEP=3
BRAIN_DEB=""          # the file to install (brain_deb_fetch)
BRAIN_DEB_NEW=""      # its version
BRAIN_DEB_CACHED=""   # its copy in $BRAIN_DEBS (brain_deb_keep)
BRAIN_DEB_SHA=""      # its sha256 when the manifest names it (the root copy is checked against it)
BRAIN_DEB_DOWNLOADED=0  # 1 when BRAIN_DEB is a download of ours: removed once kept
BRAIN_DEB_ADDED=0     # 1 when this run put BRAIN_DEB_CACHED in the cache (it was not there before)
SUDOERS_FILE=/etc/sudoers.d/teaport-config   # the config page's line (packaging/deb/sudoers-sync)
# Where the pre-package installer put the CLI and the config helper (retired once the
# package's are in place: /usr/local/bin precedes /usr/bin on PATH).
OLD_TOOLS_DIR=/usr/local/lib/teaport
OLD_TOOLS_CLI=/usr/local/bin/teaport

brain_deb_arch() { dpkg --print-architecture; }
# The installed package's version; empty when it is not installed (or half-configured).
brain_installed_version() {
  { dpkg-query -W -f='${db:Status-Status} ${Version}\n' "$BRAIN_PKG" 2>/dev/null || true; } | awk '$1=="installed"{print $2; exit}'
}
# The package's version in any state that leaves files on the box, a half-configured one
# included (a postinst that failed), and one waiting on triggers: what --rollback, the cache
# pruning and TEAPORT_NEWER_ONLY must not treat as gone. brain_installed_version is only a
# package that is fully there.
brain_package_version() {
  { dpkg-query -W -f='${db:Status-Status} ${Version}\n' "$BRAIN_PKG" 2>/dev/null || true; } \
    | awk 'NF==2 && $1!="not-installed" && $1!="config-files"{print $2; exit}'
}
brain_deb_path() { printf '%s/%s_%s_%s.deb\n' "$BRAIN_DEBS" "$BRAIN_PKG" "$1" "$(brain_deb_arch)"; }

# brain_deb_fetch -- choose the package to install and check it is one: BRAIN_DEB, with
# BRAIN_DEB_NEW its version.
brain_deb_fetch() {
  [ "$PREFIX" = /opt/teaport ] || die "the brain package installs to /opt/teaport; TEAPORT_PREFIX=$PREFIX cannot hold it"
  if [ -n "$BRAIN_DEB_SRC" ]; then
    [ -f "$BRAIN_DEB_SRC" ] || die "TEAPORT_BRAIN_DEB=$BRAIN_DEB_SRC is not a file"
    BRAIN_DEB="$BRAIN_DEB_SRC"
  else
    [ -n "$MF" ] || fetch_manifest
    local url sha
    url="$(mget brain.deb.url 2>/dev/null || true)"; sha="$(mget brain.deb.sha256 2>/dev/null || true)"
    # An unset entry and a "TODO" one (a channel with nothing released yet) say the same.
    if [ -z "$url" ] || [ -z "$sha" ] || [[ "$url" == *TODO* || "$sha" == TODO ]]; then
      if [ "$DRY_RUN" = 1 ]; then
        warn "the release manifest names no brain package yet (brain.deb) — a real run stops here unless TEAPORT_BRAIN_DEB names one"
        BRAIN_DEB="" BRAIN_DEB_NEW="(none named)"; return 0
      fi
      die "the release manifest names no brain package (brain.deb.url, brain.deb.sha256). Take one from CI (the brain-deb artifact) or build it with packaging/build-deb.sh on a build host, then: TEAPORT_BRAIN_DEB=/path/to/teaport-brain_<version>_$(brain_deb_arch).deb ./install.sh"
    fi
    own_dir "$STATE"; SUDO mkdir -p "$STATE/brain-deb"
    BRAIN_DEB="$STATE/brain-deb/$(basename "$url")"
    BRAIN_DEB_SHA="$(printf '%s' "$sha" | tr 'A-F' 'a-f')" BRAIN_DEB_DOWNLOADED=1
    download "$url" "$BRAIN_DEB" "$sha"
  fi
  if [ ! -f "$BRAIN_DEB" ]; then   # a dry run that did not download
    BRAIN_DEB_NEW="(not downloaded in a dry run)"; return 0
  fi
  brain_deb_verify "$BRAIN_DEB"
  BRAIN_DEB_NEW="$(dpkg-deb -f "$BRAIN_DEB" Version)"
  # teaport update (TEAPORT_NEWER_ONLY=1): never an older package than the one on the box.
  # The run user picks the channel, and the other one may name an older release, one a
  # newer has fixed; going back is --rollback brain, by hand. Any state that leaves files
  # counts: the brain runs as the run user, who can keep it from coming up, and a
  # half-configured package must not hide its version.
  # It runs only from teaport-update.service, which the package ships, so a version dpkg
  # cannot say, or one it cannot order, stops the run rather than slipping past.
  if [ "${TEAPORT_NEWER_ONLY:-0}" = 1 ]; then
    local cur rc=0; cur="$(brain_package_version)"
    [ -n "$cur" ] || die "cannot read the $BRAIN_PKG version on this box (dpkg-query) — an update installs no brain it cannot compare"
    dpkg --compare-versions "$BRAIN_DEB_NEW" lt "$cur" || rc=$?
    case "$rc" in
      1) ;;
      0) die "the release names $BRAIN_PKG $BRAIN_DEB_NEW, older than the installed $cur — an update installs no older brain (go back with install.sh --rollback brain)" ;;
      *) die "cannot compare $BRAIN_PKG $BRAIN_DEB_NEW with the installed $cur — an update installs no brain it cannot compare" ;;
    esac
  fi
}

# brain_deb_verify <file> -- dies unless <file> is a $BRAIN_PKG package for this machine.
brain_deb_verify() {
  [ "$(dpkg-deb -f "$1" Package 2>/dev/null)" = "$BRAIN_PKG" ] || die "$1 is not a $BRAIN_PKG package"
  [ "$(dpkg-deb -f "$1" Architecture)" = "$(brain_deb_arch)" ] || die "$1 is for $(dpkg-deb -f "$1" Architecture), this machine is $(brain_deb_arch)"
}

# brain_deb_keep -- BRAIN_DEB into $BRAIN_DEBS under its canonical name; sets
# BRAIN_DEB_CACHED. The file apt installs as root is a root-owned COPY, and it is the copy
# that is checked: its sha256 against the manifest's, its package fields against the ones
# read from the original. The download is root's too ($STATE), but TEAPORT_BRAIN_DEB can
# name a file anyone wrote: nothing done to the original afterwards reaches the install.
brain_deb_keep() {
  BRAIN_DEB_CACHED="$(brain_deb_path "$BRAIN_DEB_NEW")"
  if [ "$DRY_RUN" = 1 ]; then printf '  [dry-run] keep %s as %s\n' "$BRAIN_DEB" "$BRAIN_DEB_CACHED"; return 0; fi
  SUDO install -d -m 0755 -o root -g root "$BRAIN_DEBS"
  if ! [ "$BRAIN_DEB" -ef "$BRAIN_DEB_CACHED" ]; then
    [ -e "$BRAIN_DEB_CACHED" ] || BRAIN_DEB_ADDED=1
    local tmp="$BRAIN_DEBS/incoming.partial" ok=1
    SUDO install -m 0644 -o root -g root "$BRAIN_DEB" "$tmp"
    if [ -n "$BRAIN_DEB_SHA" ] && [ "$(sha256sum "$tmp" | awk '{print $1}')" != "$BRAIN_DEB_SHA" ]; then
      warn "the copy of $BRAIN_DEB changed after it was checked (sha256 differs from the manifest's)"; ok=0
    fi
    if [ "$ok" = 1 ] && ! ( brain_deb_verify "$tmp" && [ "$(dpkg-deb -f "$tmp" Version)" = "$BRAIN_DEB_NEW" ] ); then ok=0; fi
    if [ "$ok" != 1 ]; then SUDO rm -f "$tmp"; die "$BRAIN_DEB did not check out when it was copied to $BRAIN_DEBS — nothing was installed"; fi
    SUDO mv -f "$tmp" "$BRAIN_DEB_CACHED"
  fi
  if [ "$BRAIN_DEB_DOWNLOADED" = 1 ]; then SUDO rm -f "$BRAIN_DEB" || true; fi
}

# brain_deb_apply <file> -- apt installs <file>, over any version (--allow-downgrades: a
# rollback; --reinstall: a repair puts the files back). Its postinst restarts the units;
# a failure there is a failure here.
brain_deb_apply() {
  SUDO env DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=120 install -y --reinstall --allow-downgrades "$1"
}

# brain_deb_prune -- keep the newest $BRAIN_DEB_KEEP packages, and the installed one
# whatever its age. Never fails the run.
brain_deb_prune() {
  [ "$DRY_RUN" = 1 ] && return 0
  local cur f n=0; cur="$(brain_package_version)"
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    n=$((n + 1))
    if [ -n "$cur" ] && [ "$f" = "$(brain_deb_path "$cur")" ]; then continue; fi
    if [ "$n" -gt "$BRAIN_DEB_KEEP" ]; then SUDO rm -f "$f" || true; fi
  done < <(ls -1t "$BRAIN_DEBS/${BRAIN_PKG}"_*.deb 2>/dev/null || true)
}

# brain_sudoers -- the run user's grants (the config page's sudoers line, the update's
# polkit rule), for $RUN_USER. The package's postinst
# writes it too, from the brain unit's User=; this is for a first install, where the unit
# did not exist yet when the package was configured. One writer: the package's own script.
brain_sudoers() {
  if [ "$DRY_RUN" = 1 ]; then printf '  [dry-run] /usr/lib/teaport/sudoers-sync %s\n' "$RUN_USER"; return 0; fi
  SUDO /usr/lib/teaport/sudoers-sync "$RUN_USER" || warn "the sudoers lines for the config page, Wi-Fi and the owner's login, or the update's polkit rule, were not written (/usr/lib/teaport/sudoers-sync failed)"
}

# brain_retire_old_tools -- the pre-package installer's CLI and config helper, once the
# package's are in place and the brain has come back on them: its releases, `current`,
# the helper link and the CLI link/file. /usr/local/lib/teaport itself stays (the wifi
# setup keeps its own files there).
brain_retire_old_tools() {
  local f found=0 target
  for f in "$OLD_TOOLS_CLI" "$OLD_TOOLS_DIR/config_apply.py" "$OLD_TOOLS_DIR/current" "$OLD_TOOLS_DIR/releases"; do
    if [ -e "$f" ] || [ -L "$f" ]; then found=1; fi
  done
  [ "$found" = 1 ] || return 0
  if [ "${DRY_RUN:-0}" = 1 ]; then
    printf '  [dry-run] retire the pre-package CLI and config helper (%s, %s/{releases,current,config_apply.py}) once the package'"'"'s are in place and the brain is back\n' "$OLD_TOOLS_CLI" "$OLD_TOOLS_DIR"
    return 0
  fi
  [ -x /usr/bin/teaport ] && [ -f /usr/lib/teaport/config_apply.py ] || { warn "the package's CLI and config helper are not in place — the old ones at $OLD_TOOLS_DIR are left"; return 0; }
  # The config page's sudoers line must name the package's helper first: with the old
  # helper gone and the line still naming it, saving a setting would fail.
  SUDO grep -qs /usr/lib/teaport/config_apply.py "$SUDOERS_FILE" || { warn "$SUDOERS_FILE does not name the package's config helper — the old ones at $OLD_TOOLS_DIR are left"; return 0; }
  log "retiring the pre-package CLI and config helper ($OLD_TOOLS_CLI, $OLD_TOOLS_DIR/{releases,current,config_apply.py}); /usr/bin/teaport is the package's"
  SUDO rm -rf "$OLD_TOOLS_DIR/config_apply.py" "$OLD_TOOLS_DIR/current" "$OLD_TOOLS_DIR/releases"
  # The old CLI was a symlink into those releases. Anything else at that path is the
  # operator's own (a wrapper, a dev link) and stays.
  if [ -L "$OLD_TOOLS_CLI" ]; then
    target="$(readlink "$OLD_TOOLS_CLI" || true)"
    case "$target" in "$OLD_TOOLS_DIR"/*) SUDO rm -f "$OLD_TOOLS_CLI" ;; *) warn "$OLD_TOOLS_CLI is not the pre-package CLI's link ($target) — left" ;; esac
  elif [ -e "$OLD_TOOLS_CLI" ]; then
    warn "$OLD_TOOLS_CLI is not the pre-package CLI's link — left"
  fi
}

# brain_retire_old_venvs -- the pre-package brain venvs (each a few GB), once the package's
# brain has come back: $PREFIX/venvs/*, the rollback link venv.previous and the pip-era
# venv.pre-uv. A rollback now means a cached package, so nothing returns to them. "Come
# back" is checked, not assumed: a brain the operator stopped (brain_swap restarts nothing
# then) has not shown that the package runs, and on a first migration these venvs are the
# only way back. $PREFIX/venv itself stays: the package's link for a path older units and
# scripts name.
brain_retire_old_venvs() {
  local f found=0
  for f in "$PREFIX/venvs" "$PREFIX/venv.previous" "$PREFIX/venv.pre-uv"; do
    if [ -e "$f" ] || [ -L "$f" ]; then found=1; fi
  done
  if [ -d "$PREFIX/venv" ] && [ ! -L "$PREFIX/venv" ]; then
    warn "$PREFIX/venv is a directory, not the package's link — an old venv; if nothing uses it, remove it (sudo rm -rf $PREFIX/venv) and the package's next install puts the link there"
  fi
  [ "$found" = 1 ] || return 0
  if [ "${DRY_RUN:-0}" = 1 ]; then
    printf '  [dry-run] remove the pre-package brain venvs (%s/{venvs,venv.previous,venv.pre-uv}) once the package'"'"'s brain is running\n' "$PREFIX"
    return 0
  fi
  [ -x "$PREFIX/brain/bin/teaport-brain" ] || { warn "the package's brain is not in place — the old venvs under $PREFIX are left"; return 0; }
  systemctl is-active --quiet teaport-brain.service \
    || { warn "teaport-brain is not running, so the package's brain has not shown it works — the old venvs under $PREFIX are left; run the installer again once it is up"; return 0; }
  log "removing the pre-package brain venvs ($PREFIX/{venvs,venv.previous,venv.pre-uv}); the package's brain is $PREFIX/brain"
  SUDO rm -rf "$PREFIX/venvs" "$PREFIX/venv.previous" "$PREFIX/venv.pre-uv"
}

# brain_render_units -- the units that run brain code, rendered from this checkout: a
# package install changes what they name (the venv's path) and how the brain unit waits
# (Type=notify). The audio bridge and the wifi setup only when the box has them.
brain_render_units() {
  render_unit teaport-brain.service.in teaport-brain.service
  [ ! -e /etc/systemd/system/teaport-local-audio.service ] || render_unit teaport-local-audio.service.in teaport-local-audio.service
  if [ -e /etc/systemd/system/teaport-wifi-setup.service ]; then
    # With its root side, which it Requires= (a unit rendered before that split has none).
    render_unit teaport-wifi-setup-net.service.in teaport-wifi-setup-net.service
    render_unit teaport-wifi-setup.service.in teaport-wifi-setup.service
  fi
  SUDO systemctl daemon-reload
  [ ! -e /etc/systemd/system/teaport-wifi-setup.service ] || wifi_setup_split_done
}

# brain_swap <deb> <mode> -- install <deb> over the brain, render the units, restart and
# verify them (brain_units, brain_verify). <mode> --auto-rollback: brain units that do not
# come back get the package that was installed before back (same restart, same checks) and
# the run fails; "" = just fail. Used by --only brain and --rollback brain; a full install
# installs the package in phase_brain and leaves the restart to phase_services.
brain_swap() {
  local deb="$1" auto="$2" prev prevdeb="" journal oldvenv=""
  prev="$(brain_installed_version)"
  if [ -n "$prev" ] && [ -f "$(brain_deb_path "$prev")" ]; then prevdeb="$(brain_deb_path "$prev")"; fi
  # A box still on the pre-package venv: where its link points, before the package's
  # postinst repoints it (named if the first package does not come up).
  if [ -z "$prev" ] && [ -L "$PREFIX/venv" ]; then oldvenv="$(readlink "$PREFIX/venv" || true)"; fi
  brain_units
  # shellcheck disable=SC2086  # word lists of unit names
  set -- $SWAP_JUDGE
  if [ "$DRY_RUN" = 1 ]; then
    printf '  [dry-run] apt-get install %s (%s, was %s); render the brain units; restart %s, verify %s%s\n' \
      "$deb" "$BRAIN_DEB_NEW" "${prev:-no package}" "$SWAP_ALSO${SWAP_ALSO:+ }${*:-nothing}" "${*:-nothing}" \
      "${auto:+ (back to ${prevdeb:-the previous package -- none is kept} if they do not come up)}"
    return 0
  fi
  # sudo ready BEFORE anything changes: a password prompt between the install and the
  # restart would keep the old units running on files that are already the new ones for as
  # long as it waits -- or for good, if it is answered with Ctrl-C. `sudo -n true` first:
  # `sudo -v` wants a password unless EVERY sudoers rule for the user is NOPASSWD, so on a
  # box with a NOPASSWD rule beside a password one -- the appliance's own -- it would
  # prompt although the restart itself never would.
  sudo_ready "install the brain package and restart its units"
  log "teaport-brain ${prev:-(none)} -> $BRAIN_DEB_NEW"
  if brain_deb_apply "$deb" && brain_render_units; then
    brain_tree_complete
    brain_sudoers
    brain_units
    # shellcheck disable=SC2086
    set -- $SWAP_JUDGE
    if [ $# = 0 ]; then return 0; fi   # no brain unit to restart: the operator starts it
    if brain_restart "$SWAP_ALSO" "$@"; then log "brain units back up on $BRAIN_DEB_NEW: $*"; return 0; fi
  else
    warn "installing or configuring $deb failed (the package's postinst restarts the brain, and a brain that does not become ready fails it)"
    FAILED_UNIT=teaport-brain.service
    # apt that never got as far as the package (dpkg's lock held by an unattended upgrade,
    # a broken index): the installed package is the one that was there, so nothing changed
    # and there is nothing to put back. Restarting a healthy brain would only end a Talk
    # session, and the new package is not at fault.
    if [ -n "$prev" ] && [ "$(brain_installed_version)" = "$prev" ]; then
      # Out of the cache only if this run put it there: a package that was kept before
      # (a rollback target being installed again) stays.
      if [ "$BRAIN_DEB_ADDED" = 1 ] && [ "$deb" != "$prevdeb" ]; then SUDO rm -f "$deb" || true; fi
      die "apt could not install $BRAIN_DEB_NEW and left the box as it was: the brain still runs $prev, and nothing was restarted"
    fi
  fi
  journal="journalctl -u ${FAILED_UNIT%.service} -n 50"
  if [ "$auto" != --auto-rollback ]; then
    die "the brain did not come back on $BRAIN_DEB_NEW — see: $journal"
  fi
  if [ -z "$prevdeb" ]; then
    local back=""
    if [ -n "$oldvenv" ]; then
      back=". The pre-package venv ($oldvenv) is still on the box; to run on it again: sudo ln -sfn $oldvenv $PREFIX/venv && sudo systemctl restart teaport-brain"
    fi
    die "the brain did not come back on $BRAIN_DEB_NEW, and no earlier package is kept to go back to ($BRAIN_DEBS)$back — see: $journal"
  fi
  warn "the brain did not come back on $BRAIN_DEB_NEW — putting ${prev} back"
  sip_brain_restore
  if brain_deb_apply "$prevdeb"; then brain_tree_complete; fi
  brain_units
  # shellcheck disable=SC2086
  set -- $SWAP_JUDGE
  if [ $# -gt 0 ] && brain_restart "$SWAP_ALSO" "$@"; then
    if [ "$deb" = "$prevdeb" ]; then
      # The same version reinstalled (a repair) and it failed: the installed package and the
      # rollback target are one file, which stays.
      die "the brain did not come back on the reinstall of $prev; it runs on $prev again — see: $journal"
    fi
    # The package that failed is not a rollback target: out of the cache, or the next
    # --rollback would pick it as the newest. A file given with TEAPORT_BRAIN_DEB stays.
    SUDO rm -f "$deb" || true
    local from=""
    if [ "$BRAIN_DEB_DOWNLOADED" != 1 ]; then from=" ($BRAIN_DEB stays)"; fi
    die "rolled back: the brain is running on $prev again. $BRAIN_DEB_NEW failed and is no longer kept in $BRAIN_DEBS$from — see: $journal"
  fi
  # The package that failed is no rollback target, whatever happened after it.
  if [ "$deb" != "$prevdeb" ]; then SUDO rm -f "$deb" || true; fi
  die "rolled back to $prev, but the brain is not healthy there either — see: $journal"
}

# phase_brain -- install the brain package. It restarts nothing the caller does not (a
# unit that is already running is restarted by the package's postinst); the full install's
# own restart is phase_services'.
phase_brain() {
  log "brain -> the $BRAIN_PKG package ($BRAIN_PKG in /opt/teaport/brain)"
  brain_deb_fetch
  brain_deb_keep
  if [ "$DRY_RUN" = 1 ]; then printf '  [dry-run] apt-get install %s\n' "$BRAIN_DEB_CACHED"; return 0; fi
  brain_deb_apply "$BRAIN_DEB_CACHED" || die "installing $BRAIN_DEB_CACHED failed — see: journalctl -u teaport-brain -n 50; dpkg -s $BRAIN_PKG"
  brain_tree_complete
}

# The phone busy lamp (brain/teaport_brain/xvf_led.py): the brain turns a ReSpeaker
# XVF3800's LED ring red during a call, with USB control transfers on the device's
# usbfs node -- root's alone unless a udev rule hands it to the teaport-hw group, which
# the run user is put in (teaport-brain.service.in names it too). A group of its own,
# not plugdev: the node reaches every interface of the device, its DFU one included.
# Laid down whether or not one is plugged in (the rule matches only its 2886:001a); here
# rather than in phase_local_audio so that --only brain, which ships the lamp, ships its
# access too. The trigger re-applies the rule to a device already plugged in, without a
# replug: a "change" event on the USB device only, which leaves its audio driver bound.
# The tmpfiles.d line makes the lamp's marker directory on /run (xvf_led.MARKER): kept
# across a brain crash, cleared by a reboot.
BUSY_LAMP_GROUP=teaport-hw
# packaging_src <path under packaging/> — that file beside this installer.
packaging_src() { printf '%s\n' "$HERE/packaging/$1"; }
install_busy_lamp() {
  local rule=/etc/udev/rules.d/60-teaport-xvf3800.rules src
  local tmpfiles=/etc/tmpfiles.d/teaport-busy-lamp.conf tmp
  src="$(packaging_src xvf3800/60-teaport-xvf3800.rules)"
  # The group first, and whatever else is skipped: the brain unit names it
  # (SupplementaryGroups=), and a unit naming a group that does not exist will not start.
  if ! getent group "$BUSY_LAMP_GROUP" >/dev/null; then SUDO groupadd --system "$BUSY_LAMP_GROUP"; fi
  if ! contains " $BUSY_LAMP_GROUP " " $(id -nG "$RUN_USER" 2>/dev/null) "; then
    SUDO usermod -aG "$BUSY_LAMP_GROUP" "$RUN_USER"
    warn "busy lamp: added $RUN_USER to $BUSY_LAMP_GROUP — the brain picks it up at its next restart (systemctl restart teaport-brain)"
  fi
  if [ ! -f "$src" ] || ! have udevadm; then
    log "busy lamp: no udev rule source or no udevadm — skipped (the ring stays the room's)"
    return 0
  fi
  log "busy lamp: udev rule -> $rule (group $BUSY_LAMP_GROUP may set the XVF3800's LED ring)"
  SUDO install -D -m 0644 -o root -g root "$src" "$rule"
  SUDO udevadm control --reload \
    || warn "busy lamp: udevadm control --reload failed — the rule applies from the next boot"
  SUDO udevadm trigger --action=change --subsystem-match=usb \
    --attr-match=idVendor=2886 --attr-match=idProduct=001a \
    || warn "busy lamp: udevadm trigger failed — replug the XVF3800 or reboot for the rule to apply"
  tmp="$(mktemp)"
  printf '%s\n' "# teaport busy lamp: the ring's look to restore after a brain crash (xvf_led.MARKER)" \
    "d /run/teaport-busy-lamp 0700 $RUN_USER $RUN_USER -" > "$tmp"
  SUDO install -D -m 0644 -o root -g root "$tmp" "$tmpfiles"
  rm -f "$tmp"
  SUDO systemd-tmpfiles --create "$tmpfiles" \
    || warn "busy lamp: systemd-tmpfiles failed — /run/teaport-busy-lamp appears at the next boot"
}

# DNS that keeps answering through a stalled router. The brain opens connections to
# its language model by name, and a home router's DNS can stop answering for tens of
# seconds: each new connection then waits on a lookup, and the caller hears nothing
# (live 2026-10-15, three turns lost). systemd-resolved's serve-stale answers a name it
# resolved within the last day from the cache once the router's first attempt times
# out. The network's DNS server stays the one asked first: nothing here overrides it.
# Written, and the resolver reloaded, only when the drop-in changes, so a brain update
# does not flush the cache every time. Only where it does something: systemd-resolved
# running, the system's lookups going through it (/etc/resolv.conf its stub), and
# systemd 254 or later (StaleRetentionSec; older resolvers ignore the key).
RESOLVED_DROPIN=/etc/systemd/resolved.conf.d/60-teaport-serve-stale.conf
RESOLV_CONF=/etc/resolv.conf
install_dns_resilience() {
  local src why="" ver
  src="$(packaging_src resolved/60-teaport-serve-stale.conf)"
  ver="$(systemctl --version 2>/dev/null | awk 'NR==1 {print $2}' || true)"   # no systemctl: no version, a skip
  if [ ! -f "$src" ]; then why="no drop-in source"
  elif ! systemctl is-active --quiet systemd-resolved 2>/dev/null; then why="systemd-resolved is not running"
  elif ! grep -qs '^nameserver 127\.0\.0\.53' "$RESOLV_CONF"; then why="$RESOLV_CONF does not use systemd-resolved's stub"
  elif ! [ "${ver:-0}" -ge 254 ] 2>/dev/null; then why="systemd ${ver:-?} predates serve-stale (254)"
  fi
  if [ -n "$why" ]; then
    log "dns: $why — serve-stale skipped (lookups go to the network's DNS as before)"
    return 0
  fi
  if cmp -s "$src" "$RESOLVED_DROPIN" 2>/dev/null; then
    return 0
  fi
  log "dns: serve-stale drop-in -> $RESOLVED_DROPIN (a stalled router's DNS is answered from the last good lookup once its first attempt times out)"
  SUDO install -D -m 0644 -o root -g root "$src" "$RESOLVED_DROPIN"
  SUDO systemctl try-reload-or-restart systemd-resolved \
    || warn "dns: reloading systemd-resolved failed — the drop-in applies from the next boot"
}

# ARP on a box with Ethernet and Wi-Fi on one subnet (#225). With the kernel's defaults
# (arp_ignore=0, arp_announce=0) any interface answers ARP for any of the host's addresses,
# so after a cable re-plug the Wi-Fi card answers the Ethernet link's duplicate-address
# probe and NetworkManager logs a "conflict detected" with the box itself; both times the
# wired connection came back with no IPv4 routes (2026-10-20 and 10-24). That the false
# conflict is what drops the routes is the hypothesis #225 still has to prove on a box.
# arp_ignore=1: answer only for addresses on the interface the request came in on;
# arp_announce=2: send from the outgoing interface's own address. Only `all` is set: the
# kernel uses the larger of conf/all and conf/<interface> for both keys, so `all` already
# covers every interface, including ones that appear later, and `default` would add
# nothing. The settings are the whole host's, so a machine that is not a Jetson keeps its
# own (a dry run still shows them). Written only when the file differs, and applied only
# then or while $ARP_APPLIED is missing: the apply is `sysctl --system`, which reads every
# sysctl.d file in order as boot does, so an operator's drop-in that sorts after this one
# (99-local.conf) keeps winning, and a run with both in place touches nothing. The apply is
# judged by the live values in $ARP_PROC first: --system also fails on another file's key
# the kernel lacks (net.bridge.* without br_netfilter) after applying ours. Values that are
# ours, or not ours after a clean --system (a later drop-in setting them on purpose, said in
# one log line), are recorded in $ARP_APPLIED (as setup_logs' JOURNAL_APPLIED); values
# that are not ours after a failed --system are not, so the next run tries again. Rides
# --only brain too, like the resolver's drop-in: boxes are updated that way.
ARP_SYSCTL_DROPIN=/etc/sysctl.d/60-teaport-multihome.conf
ARP_APPLIED="$STATE/arp-multihome.applied"
ARP_PROC=/proc/sys/net/ipv4/conf/all
install_arp_multihome() {
  local want have ignore announce rc=0
  if [ ! -f "$NV_TEGRA_RELEASE" ] && [ "$DRY_RUN" != 1 ]; then
    log "network: not a Jetson — this machine's ARP settings are left as they are"
    return 0
  fi
  want="$(printf '%s\n' \
    "# teaport (install.sh install_arp_multihome, #225): with Ethernet and Wi-Fi on one subnet," \
    "# each interface answers ARP only for its own addresses and sends from them. install.sh" \
    "# owns this file and puts it back when it differs; to override, use a drop-in that sorts" \
    "# after it (99-local.conf, say)." \
    "net.ipv4.conf.all.arp_ignore = 1" \
    "net.ipv4.conf.all.arp_announce = 2")"
  have="$(cat "$ARP_SYSCTL_DROPIN" 2>/dev/null || true)"
  if [ "$want" = "$have" ] && [ "$(cat "$ARP_APPLIED" 2>/dev/null || true)" = "$want" ]; then
    return 0
  fi
  log "network: ARP drop-in -> $ARP_SYSCTL_DROPIN (each interface answers ARP only for its own addresses: Ethernet and Wi-Fi on one subnet)"
  if [ "$want" != "$have" ]; then
    # A new file is a new apply: the record of an earlier one goes first, so an apply of
    # this file that fails below leaves none, and the next run tries again.
    if ! SUDO rm -f "$ARP_APPLIED" || ! write_root "$ARP_SYSCTL_DROPIN" "$want"; then
      warn "network: could not write $ARP_SYSCTL_DROPIN — ARP stays as it was"
      return 0
    fi
  fi
  SUDO sysctl -q --system || rc=$?   # judged below, with what the kernel holds
  [ "$DRY_RUN" = 1 ] && return 0
  ignore="$(cat "$ARP_PROC/arp_ignore" 2>/dev/null || true)"
  announce="$(cat "$ARP_PROC/arp_announce" 2>/dev/null || true)"
  if ! { [ "$ignore" = 1 ] && [ "$announce" = 2 ]; }; then
    if [ "$rc" != 0 ]; then
      warn "network: ARP is arp_ignore=${ignore:-?} arp_announce=${announce:-?} after a failed sysctl --system, not 1 and 2 — the next run tries again"
      return 0
    fi
    # Every file applied cleanly and the values are still not ours: a drop-in sorting
    # after this one sets them on purpose. Said once, recorded, not fought.
    log "network: a sysctl.d drop-in after $ARP_SYSCTL_DROPIN sets ARP to arp_ignore=${ignore:-?} arp_announce=${announce:-?} — left as it is"
  fi
  write_root "$ARP_APPLIED" "$want" \
    || warn "network: could not record the ARP settings in $ARP_APPLIED — the next run applies them again"
}

# Which agent hosts the realtime-voice plugin: "nemoclaw" (OpenClaw inside NVIDIA's docker
# sandbox), "openclaw" (OpenClaw installed directly on the host), or "" (voice-only).
# NemoClaw wins when both are present: its sandbox is the packaged, supported arrangement.
AGENT_MODE=""
# NemoClaw sandbox name (empty if none) + the nemoclaw binary + the /talk auth token,
# resolved once so the brain (brain.env) and the plugin config share the same token.
SANDBOX=""; NEMOCLAW=""; GATEWAY_TOKEN=""; OPENCLAW=""
detect_sandbox() {
  local sj="$RUN_HOME/.nemoclaw/sandboxes.json"
  { have nemoclaw || [ -x "$RUN_HOME/.local/bin/nemoclaw" ]; } || return 0
  [ -f "$sj" ] || return 0
  # sandboxes.json = {defaultSandbox, sandboxes:{<name>:...}} — prefer the default.
  # A timeout: the file is the run user's, and a special file there must not hold the run.
  SANDBOX="$(timeout 10 python3 -I -c 'import json,sys;d=json.load(open(sys.argv[1]));print(d.get("defaultSandbox") or (list(d.get("sandboxes",{})) or [""])[0])' "$sj" 2>/dev/null || true)"
  # A name from a file the run user writes, which goes into units root writes (render_unit):
  # a plain sandbox name, or none.
  case "$SANDBOX" in *[!A-Za-z0-9._-]*|-*) warn "ignoring the NemoClaw sandbox name in $sj: not a plain name"; SANDBOX="" ;; esac
}
# A host OpenClaw counts only once it has written its config — `openclaw` on PATH with no
# ~/.openclaw/openclaw.json means it was installed but never set up, and `config patch`
# would be writing into a config the user has not chosen the shape of yet.
detect_openclaw() {
  have openclaw || return 0
  [ -f "$RUN_HOME/.openclaw/openclaw.json" ] || return 0
  OPENCLAW="$(command -v openclaw)"
}
detect_agent() {
  detect_sandbox
  if [ -n "$SANDBOX" ]; then AGENT_MODE=nemoclaw; return 0; fi
  detect_openclaw
  [ -n "$OPENCLAW" ] && AGENT_MODE=openclaw
  return 0
}
resolve_nemoclaw() { NEMOCLAW="$(command -v nemoclaw || echo "$RUN_HOME/.local/bin/nemoclaw")"; }
# openclaw_spec — what to `npm install -g`: the OpenClaw release this one is tested with
# (manifest openclaw.version), or plain openclaw from a manifest that names none.
openclaw_spec() {
  local v; v="$(mget openclaw.version 2>/dev/null || true)"
  if [ -n "$v" ]; then printf 'openclaw@%s\n' "$v"; else printf 'openclaw\n'; fi
}

# --- installing the agent (--install-agent, teaport#479) ---------------------
# Without it the installer only finds an agent (detect_agent); a box with none is
# voice-only. With it, a box with no agent gets the host OpenClaw this release is tested
# with, set up the way its own unattended onboarding sets it up, before detect_agent looks:
# from there on the run is the same as on a box where someone installed OpenClaw by hand,
# and phase_agent wires it (plugin, Talk, gateway unit, linger) and phase_frontdoor puts
# Caddy and the .local name in front of it. A box that already has an agent is left as it
# is, so a re-run is still a repair.

# Node.js from NodeSource's apt repo: OpenClaw needs a newer Node than Ubuntu ships
# (openclaw.node in the manifest, OpenClaw's own engines field). Key and list root's and 0644,
# as for Caddy (install_caddy_apt): apt reads both as its _apt user.
NODESOURCE_KEYRING=/usr/share/keyrings/nodesource.gpg
NODESOURCE_APT_LIST=/etc/apt/sources.list.d/nodesource.list
# The key's fingerprint, as NodeSource publishes it: a key served with any other is not
# theirs, and is refused before apt ever trusts it.
NODESOURCE_KEY_FPR=6F71F525282841EEDAF851B42F59B5F99B1BE0B4
# OpenClaw's engines.node for openclaw.version (2026.10.5: >=24.16.0 <25 || >=26.1.0), as
# "low-high" pairs, high exclusive and empty for none: its own start-up check refuses any
# other Node (onboard exits 1). Look again when openclaw.version moves, as for
# OPENCLAW_ALLOW_SCRIPTS.
OPENCLAW_NODE_RANGES="24.16.0-25 26.1.0-"
# ver_lt <a> <b> — version a sorts before b (sort -V). No head in a pipe: see contains.
ver_lt() {
  local first; first="$(printf '%s\n%s\n' "$1" "$2" | sort -V)"
  [ "$1" != "$2" ] && [ "${first%%$'\n'*}" = "$1" ]
}
# node_version — the node on PATH, without its v; empty when there is none.
node_version() { local v; v="$(node --version 2>/dev/null || true)"; printf '%s' "${v#v}"; }
# node_fits [version] — the node on PATH (or <version>) is one OpenClaw runs on.
node_fits() {
  local v="${1-$(node_version)}" r lo hi
  case "$v" in ''|*[!0-9.]*) return 1 ;; esac
  for r in $OPENCLAW_NODE_RANGES; do
    lo="${r%-*}"; hi="${r#*-}"
    ver_lt "$v" "$lo" && continue
    [ -z "$hi" ] || ver_lt "$v" "$hi" || continue
    return 0
  done
  return 1
}
# fetch_nodesource_key <out> — NodeSource's repo key, dearmored into <out>, only when it is
# the one key with NODESOURCE_KEY_FPR. gpg reads it in a throwaway home: nothing is imported.
fetch_nodesource_key() {
  local out="$1" gh asc colons line pubs=0 fpr="" want_fpr=""
  gh="$(mktemp -d)"; asc="$gh/key.asc"
  if ! curl -q -1sLf 'https://deb.nodesource.com/gpgkey/nodesource-repo.gpg.key' -o "$asc"; then
    rm -rf "$gh"; rm -f "$out"; die "cannot fetch the NodeSource repo key"
  fi
  colons="$(GNUPGHOME="$gh" gpg --batch --show-keys --with-colons "$asc" 2>/dev/null || true)"
  # The primary key's fingerprint is the fpr line right after its pub line (a subkey's
  # follows its sub line); one pub only, so no second key rides in with it.
  while IFS= read -r line; do
    case "$line" in
      pub:*) pubs=$((pubs + 1)); want_fpr=1 ;;
      sub:*) want_fpr="" ;;
      fpr:*) if [ -n "$want_fpr" ]; then fpr="$(printf '%s' "$line" | cut -d: -f10)"; want_fpr=""; fi ;;
    esac
  done <<< "$colons"
  if [ "$pubs" != 1 ] || [ "$fpr" != "$NODESOURCE_KEY_FPR" ]; then
    rm -rf "$gh"; rm -f "$out"
    die "the NodeSource repo key is not the expected one (fingerprint ${fpr:-none}, $pubs key(s); expected $NODESOURCE_KEY_FPR): not trusting it"
  fi
  GNUPGHOME="$gh" gpg --batch --dearmor < "$asc" > "$out" || { rm -rf "$gh"; rm -f "$out"; die "cannot read the NodeSource repo key"; }
  rm -rf "$gh"
}
install_node_apt() {
  local want tmp got
  want="$(mget openclaw.node 2>/dev/null || true)"; want="${want:-24}"
  case "$want" in ''|*[!0-9]*) die "the manifest's openclaw.node is not a Node.js major version: $(printf '%q' "$want")" ;; esac
  got="$(node_version)"
  if node_fits "$got" && have npm; then
    log "Node.js v$got is here (OpenClaw runs on it: $OPENCLAW_NODE_RANGES)"; return 0
  fi
  if [ "$DRY_RUN" = 1 ]; then printf '  [dry-run] add the NodeSource apt repo for Node.js %s.x (key %s, key and list root:root 0644) + apt-get install -y nodejs\n' "$want" "$NODESOURCE_KEY_FPR"; return; fi
  log "Node.js $want.x from NodeSource (OpenClaw needs it; this box has $(if [ -n "$got" ]; then printf 'Node v%s' "$got"; else printf 'no Node.js'; fi))"
  # Before phase_sysdeps' update: a fresh box may have no package lists yet.
  SUDO apt-get update -qq
  SUDO apt-get install -y ca-certificates curl gnupg
  if [ ! -f "$NODESOURCE_KEYRING" ]; then
    tmp="$(mktemp)"
    fetch_nodesource_key "$tmp"
    SUDO install -D -m 0644 -o root -g root "$tmp" "$NODESOURCE_KEYRING" || { rm -f "$tmp"; die "cannot install the NodeSource repo key"; }
    rm -f "$tmp"
  fi
  # Written every run: a box moving to a newer openclaw.node needs the list to say so.
  write_root "$NODESOURCE_APT_LIST" "deb [signed-by=$NODESOURCE_KEYRING] https://deb.nodesource.com/node_$want.x nodistro main" \
    || die "cannot write the NodeSource repo list"
  { SUDO chown root:root "$NODESOURCE_KEYRING" "$NODESOURCE_APT_LIST" && SUDO chmod 0644 "$NODESOURCE_KEYRING" "$NODESOURCE_APT_LIST"; } \
    || die "cannot set $NODESOURCE_KEYRING and $NODESOURCE_APT_LIST to root:root 0644"
  SUDO apt-get update -qq
  SUDO apt-get install -y nodejs
  hash -r
  got="$(node_version)"
  if ! node_fits "$got" || ! have npm; then
    die "Node.js $want.x did not install as OpenClaw needs it (node on PATH: ${got:+v$got}${got:-none}$(have node && printf ' at %s' "$(command -v node)"); OpenClaw runs on $OPENCLAW_NODE_RANGES)"
  fi
}

# npm 11 (Node 24's) runs no package's install scripts unless they are allowed, and says so
# only in a warning: without these OpenClaw installs without its postinstall (its bundled
# plugins). The packages of openclaw.version that have them, as npm's warning lists them, so
# none is left to a check that is not there: koffi's (a build from source only where its
# prebuilt package has no binary; linux arm64 has one) and esbuild's (a check of its binary)
# are allowed with it. Look again when openclaw.version moves.
OPENCLAW_ALLOW_SCRIPTS=openclaw,@google/genai,esbuild,koffi,protobufjs
# install_agent — run before detect_agent when the agent is asked for.
install_agent() {
  detect_agent
  if [ -n "$AGENT_MODE" ]; then
    log "agent: $AGENT_MODE is already set up here — left as it is"; return 0
  fi
  log "agent: installing OpenClaw ($(openclaw_spec)) — --install-agent"
  install_node_apt
  # Global, as root: the same `npm install -g` the voice-only hint names, so a box set up
  # either way looks the same. Kept if already there (detect_openclaw also wants a config).
  if have openclaw; then
    log "  openclaw is installed ($(command -v openclaw)); setting it up"
  else
    SUDO npm install -g "$(openclaw_spec)" "--allow-scripts=$OPENCLAW_ALLOW_SCRIPTS"
    if [ "$DRY_RUN" != 1 ]; then have openclaw || die "npm installed $(openclaw_spec), but no openclaw command is on PATH"; fi
  fi
  # OpenClaw's own unattended onboarding writes the config, as the run user and into their
  # home (as_user keeps the caller's HOME, so it is set): the shape `config patch` later
  # merges into is the one OpenClaw made, never one written here. What each flag is for:
  #   --auth-choice skip   no model key yet: the owner's key, saved at setup, is shared with
  #                        OpenClaw by the brain (TEAPORT_AGENT_SHARES_KEY)
  #   --gateway-bind loopback, --gateway-port   Caddy (phase_frontdoor) is its way in from the LAN
  #   --secret-input-mode plaintext   gateway.auth.token in openclaw.json, from where
  #                        agent_openclaw moves it to a file the brain reads too, and puts a
  #                        reference to that file in its place before the gateway first
  #                        starts (openclaw_token_refs); ref mode would keep it in OpenClaw's
  #                        own store, which the brain cannot read
  #   --skip-daemon        agent_openclaw installs the gateway unit itself, once it is wired
  #                        (installing it here would start a gateway it then restarts mid
  #                        startup: see agent_openclaw)
  #   --skip-health        no gateway yet, so nothing to wait for
  #   --skip-channels/-skills/-search/-ui/-hooks   the owner's choices, made later
  [ -f "$RUN_HOME/.openclaw/openclaw.json" ] && { log "  $RUN_HOME/.openclaw/openclaw.json is there; not onboarding again"; return 0; }
  run env HOME="$RUN_HOME" openclaw onboard --non-interactive --accept-risk --mode local \
    --auth-choice skip --gateway-bind loopback --gateway-port "$GATEWAY_PORT" \
    --secret-input-mode plaintext --skip-daemon --skip-health \
    --skip-channels --skip-skills --skip-search --skip-ui --skip-hooks \
    || die "openclaw onboard failed (re-run to retry; or set it up by hand: openclaw onboard)"
  if [ "$DRY_RUN" = 1 ]; then
    log "  (dry run: nothing was installed, so the rest of this plan is for a voice-only box)"
  else
    [ -f "$RUN_HOME/.openclaw/openclaw.json" ] || die "openclaw onboard wrote no $RUN_HOME/.openclaw/openclaw.json"
  fi
}
# check_openclaw_version — the box's OpenClaw (on the host, or in the NemoClaw sandbox)
# against the release this one is tested with. teaport leans on OpenClaw's own behaviour
# (the Talk relay's response ownership, the realtime brain, pairing and setup codes), read
# from that release's source, and the guide's `npm install -g openclaw` would otherwise
# take whatever is newest. A warning, not a stop: an operator may run another on purpose.
check_openclaw_version() {
  local want got=""
  want="$(mget openclaw.version 2>/dev/null || true)"
  if [ -z "$want" ]; then return 0; fi
  case "$AGENT_MODE" in
    openclaw) got="$("$OPENCLAW" --version 2>/dev/null || true)" ;;
    nemoclaw)
      resolve_nemoclaw
      # </dev/null: a prompt (a stopped sandbox, a login) fails fast into the warning.
      got="$(timeout 60 "$NEMOCLAW" "$SANDBOX" exec --no-tty -- openclaw --version </dev/null 2>/dev/null || true)" ;;
    *) return 0 ;;
  esac
  got="$(printf '%s\n' "$got" | grep -oE '[0-9]{4}\.[0-9]+\.[0-9]+' | head -1 || true)"
  if [ -z "$got" ]; then
    warn "could not read the OpenClaw version; this release is tested with OpenClaw $want"
  elif [ "$got" != "$want" ]; then
    warn "OpenClaw $got is installed; this release of teaport is tested with OpenClaw $want"
    if [ "$AGENT_MODE" = openclaw ]; then
      warn "to match it: back up ~/.openclaw, then sudo npm install -g $(openclaw_spec) and openclaw doctor --fix"
    else
      warn "the sandbox's OpenClaw comes with NemoClaw: use the NemoClaw release that ships OpenClaw $want"
    fi
  else
    log "OpenClaw $got (the release this one is tested with)"
  fi
}
resolve_gateway_token() {
  [ -n "$GATEWAY_TOKEN" ] && return 0
  if [ -n "${TEAPORT_GATEWAY_TOKEN:-}" ]; then GATEWAY_TOKEN="$TEAPORT_GATEWAY_TOKEN"; return 0; fi
  # idempotent re-run: reuse the token already in brain.env instead of re-minting.
  #
  # This read has to survive an UNREADABLE brain.env, for the same reason write_env's does:
  # a first install under plain sudo leaves the file root:root, and then a repair run by the
  # operator cannot read it. The old one-liner did not survive it. `sed` exits non-zero on a
  # file it cannot open, `set -o pipefail` promotes that to the pipeline, and the installer
  # died right here — exit 2, no message, before any phase that could have explained it, and
  # before write_env's privileged read ever ran (measured with a root:root brain.env,
  # 2026-08-12). Read privileged when the plain read fails (read_env_file), and parse
  # in-shell: `sed | head` also risks SIGPIPE killing sed under pipefail, which is the same
  # class of bug.
  # A token that is empty once read as the brain reads it (GATEWAY_TOKEN="", '' or blanks)
  # is none. Reused, it went into the plugin's and the bridge's configs while the brain
  # refused to start without one, and the installer's restart of the brain then failed
  # (#477). A new one is minted instead, and write_env puts it in brain.env.
  if [ -f "$ETC/brain.env" ]; then
    GATEWAY_TOKEN="$(env_value "$(read_env_file "$ETC/brain.env" --lenient)" GATEWAY_TOKEN)"
  fi
  [ -n "$GATEWAY_TOKEN" ] && return 0
  GATEWAY_TOKEN="$( (head -c18 /dev/urandom 2>/dev/null || echo "teaport-$$") | od -An -tx1 | tr -d ' \n')"
  return 0
}

# The OpenClaw config both agent paths share; only the brain URL differs.
#
# talk.realtime — brain=agent-consult: the teaport brain orchestrates the turn and asks
# OpenClaw only through its consult tool, which is what agent-consult means. It is also the
# only brain OpenClaw (2026.9.x) runs a realtime session with ("realtime talk.session.create
# requires ... brain=\"agent-consult\""; none is for transcription sessions), and the iOS
# app's Talk falls back to on-device speech for any other value, so brain=none -- written
# here before -- kept the OpenClaw app off the teaport voice entirely. The token matches
# brain.env's GATEWAY_TOKEN so the brain accepts the relayed session.
#
# device-pair — what `openclaw qr` advertises to a phone. Two non-obvious parts:
#   * `enabled` must be explicit. The plugin ships enabledByDefault, but as a *bundled* plugin
#     it still needs opt-in on this platform; config alone gets "plugin disabled ... but config
#     is present" and the pairing methods never load.
#   * publicUrl must be set at all. The gateway is loopback-only by design with Caddy as the
#     front door (see phase_frontdoor), and nothing else tells device-pair the front door
#     exists — so `openclaw qr` fails with "Gateway is only bound to loopback" and there is no
#     way to pair a phone. Pointing it at Caddy is what makes the QR resolvable.
# wss, not ws: OpenClaw hands a cleartext LAN pairing only a read+talk profile, so a phone
# paired over ws:// silently comes up without operator scope.
#
# teaport-realtime hooks.allowConversationAccess — OpenClaw lets a non-bundled plugin register
# before_prompt_build only with it. The teaport plugin uses that hook for one static
# system-prompt paragraph saying where the teaport docs are (plugin/docs-hint.js); it reads
# nothing from the conversation.
#
# write_talk_patch OUT URL [TOKEN] — TOKEN is the JSON of the provider's token fields; the
# default is the token as plain text (the NemoClaw sandbox's), and "-" leaves them out, so
# the token stays as openclaw.json has it. A host OpenClaw's is a file reference
# (openclaw_token_refs: TALK_TOKEN_FIELDS).
write_talk_patch() {
  local token="${3:-}"
  case "$token" in
    -) token="" ;;
    "") token="\"token\": \"$GATEWAY_TOKEN\"" ;;
  esac
  cat > "$1" <<JSON
{ "talk": { "realtime": {
  "provider": "teaport", "mode": "realtime", "transport": "gateway-relay", "brain": "agent-consult",
  "providers": { "teaport": { "url": "$2"${token:+, $token} } } } },
  "plugins": { "entries": {
  "device-pair": { "enabled": true, "config": { "publicUrl": "wss://$FRONTDOOR_HOST" } },
  "teaport-realtime": { "hooks": { "allowConversationAccess": true } } } } }
JSON
}

# A host OpenClaw's two tokens as file SecretRefs (#544), never plain text in openclaw.json,
# which the agent reads with its ordinary file tools: a token it reads goes into the session
# and to the model provider. Each is a private file in $SECRETS with a reference to it, the
# form of #538's search key (a secrets.providers entry {source:"file", mode:"singleValue"},
# the reference {source:"file", provider, id:"value"}), in a field OpenClaw 2026.10.5
# resolves one in:
#   * gateway.auth.token, the gateway's own token: $SECRETS/openclaw_token, the file the
#     brain reads it from for memory recall and tools (openclaw_client._token:
#     OPENCLAW_GATEWAY_TOKEN, else this file), so the brain and the gateway read one file.
#     Onboarding has no file reference (its ref mode keeps the token in OpenClaw's own
#     store, where the brain cannot read it), so it writes the token as plain text and it
#     is moved here, before the gateway first starts. Neither GATEWAY_TOKEN nor the LLM key.
#   * talk.realtime.providers.teaport.apiKey, the brain's /talk token (GATEWAY_TOKEN):
#     $SECRETS/openclaw-talk-token. OpenClaw resolves a reference in a Talk provider's
#     apiKey (and in no other field of it) before the provider sees its config, so the
#     plugin reads the token there (plugin/provider.js, brainToken). The plain `token` field
#     written before is dropped.
# A file must never be empty: OpenClaw 2026.10.5 will not start a gateway with an empty one
# (#538), and the gateway's token is its ingress auth, which fails closed. It must be the
# gateway user's own, with no group or other bits and no link (OpenClaw's readSecureFile).
# The gateway reads both when it starts.
GATEWAY_TOKEN_SECRET="teaport-gateway-token"
TALK_TOKEN_SECRET="teaport-talk-token"
TALK_TOKEN_NAME="openclaw-talk-token"
TALK_TOKEN_FIELDS=""   # set by openclaw_token_refs: the talk patch's token fields

# gateway_token_setup — what openclaw.json (on stdin) holds as gateway.auth.token: "plain"
# and, on the next line, the token; "ours" (this installer's reference); "none" (token auth,
# no token yet); or "theirs <why>" (anything else, which stays as it is).
gateway_token_setup() {
  python3 -I -c '
import json, sys
try:
    cfg = json.load(sys.stdin)
except ValueError:
    print("theirs openclaw.json does not parse as JSON")
    sys.exit(0)
gw = cfg.get("gateway") if isinstance(cfg, dict) else None
auth = gw.get("auth") if isinstance(gw, dict) else None
auth = auth if isinstance(auth, dict) else {}
mode, tok = auth.get("mode"), auth.get("token")
if mode not in (None, "token"):
    print("theirs the gateway signs in with", mode)
elif isinstance(tok, dict):
    if tok.get("source") == "file" and tok.get("provider") == sys.argv[1]:
        print("ours")
    else:
        print("theirs its token is a reference the owner set")
elif isinstance(tok, str) and tok.strip():
    if "${" in tok or "\n" in tok.strip():
        print("theirs its token is read from the environment")
    else:
        print("plain")
        print(tok.strip())
elif tok in (None, ""):
    print("none")
else:
    print("theirs its token is not text")
' "$GATEWAY_TOKEN_SECRET"
}

# talk_ref_is_ours — whether openclaw.json (on stdin) has this installer's reference as the
# teaport Talk provider's apiKey.
talk_ref_is_ours() {
  python3 -I -c '
import json, sys
try:
    c = json.load(sys.stdin)
    k = c["talk"]["realtime"]["providers"]["teaport"]["apiKey"]
except (ValueError, KeyError, TypeError):
    sys.exit(1)
sys.exit(0 if isinstance(k, dict) and k.get("provider") == sys.argv[1] else 1)
' "$TALK_TOKEN_SECRET"
}

# put_openclaw_secret PATH VALUE — VALUE (never empty) into PATH, one line, private to the
# gateway's user (umask 077, a temporary file moved over it). 1: not written; 2: written,
# but the file is not the run user's (so taken away again).
put_openclaw_secret() {
  [ -n "$2" ] || return 1
  if ! ( umask 077; mkdir -p "$(dirname "$1")" && printf '%s\n' "$2" > "$1.tmp" && mv -fT "$1.tmp" "$1" ); then
    rm -f "$1.tmp"
    return 1
  fi
  if [ "$(stat -c %U "$1")" != "$RUN_USER" ]; then
    rm -f "$1"
    return 2
  fi
}

# openclaw_token_copies — OpenClaw's own copies of openclaw.json beside it (its .bak ring of
# five, the .pre-update, .clobbered.* and .rejected.* ones) given the references
# openclaw.json now holds in place of a plain token or key: each config write keeps the one
# before it, so after a move the plain ones stay in the copies, which the agent can read as
# well, until five more writes push them out. Run after the last config write that keeps
# one: the talk patch for the tokens, memory search's for its key. A copy stays a working
# restore point: it gets the references' providers too. Memory search's key as text, where
# openclaw.json has no key there at all (the installer took its setting out), goes with
# the setting of the installer's shape it is in. A .last-good holding one is deleted
# instead (see below). Prints how many copies changed.
openclaw_token_copies() {
  # Not as root for another user: it moved nothing, and a copy it rewrote would be root's.
  if [ "$(id -un)" != "$RUN_USER" ]; then echo 0; return 0; fi
  python3 -I - "$1" "$GATEWAY_TOKEN_SECRET" "$TALK_TOKEN_SECRET" "$SEARCH_KEY_SECRET" <<'PY'
import glob, json, os, re, sys
path, gw_alias, talk_alias, search_alias = sys.argv[1:5]
OR_URL = "https://openrouter.ai/api/v1"
def get(d, *keys):
    for k in keys:
        d = d.get(k) if isinstance(d, dict) else None
    return d
def ours(ref, alias):
    return ref if isinstance(ref, dict) and ref.get("provider") == alias else None
try:
    with open(path) as f:
        cur = json.load(f)
except (OSError, ValueError):
    print(0)
    sys.exit(0)
gwref = ours(get(cur, "gateway", "auth", "token"), gw_alias)
talkref = ours(get(cur, "talk", "realtime", "providers", "teaport", "apiKey"), talk_alias)
memkey = get(cur, "memory", "search", "remote", "apiKey")
memref = ours(memkey, search_alias)
memgone = memkey is None   # no key there now: one as text in a copy is a leftover
def plain_memkey(c):
    """A copy's memory search key as text that goes: any, where openclaw.json has the
    reference; where it has no key, one in the installer's shape (OpenRouter's endpoint)."""
    search = get(c, "memory", "search")
    if not isinstance(get(search, "remote", "apiKey"), str):
        return False
    return bool(memref) or (memgone and search.get("provider") == "openai-compatible"
                            and get(search, "remote", "baseUrl") == OR_URL)
providers = get(cur, "secrets", "providers") or {}
n = 0
# The copies OpenClaw keeps of it, by name. Never .last-good: OpenClaw checks it against a
# hash it recorded, and a changed one turns its last-known-good recovery off.
COPY = re.compile(r"(bak(\.[0-9]+)?|pre-update|clobbered\..+|rejected\..+)")
for copy in sorted(glob.glob(glob.escape(path) + ".*")):
    if not COPY.fullmatch(copy[len(path) + 1:]):
        continue
    if os.path.islink(copy) or not os.path.isfile(copy):
        continue
    try:
        with open(copy) as f:
            c = json.load(f)
    except (OSError, ValueError):
        continue
    if not isinstance(c, dict):
        continue
    changed = []
    auth = get(c, "gateway", "auth")
    if gwref and isinstance(auth, dict) and isinstance(auth.get("token"), str):
        auth["token"] = gwref
        changed.append(gw_alias)
    prov = get(c, "talk", "realtime", "providers", "teaport")
    if talkref and isinstance(prov, dict) and isinstance(prov.get("token"), str):
        del prov["token"]
        prov["apiKey"] = talkref
        changed.append(talk_alias)
    if plain_memkey(c):
        search = c["memory"]["search"]
        if memref:
            search["remote"]["apiKey"] = memref
            changed.append(search_alias)
        else:
            for k in ("provider", "model", "remote"):
                search.pop(k, None)
            changed.append(None)
    if not changed:
        continue
    for alias in changed:
        if alias and alias in providers:
            c.setdefault("secrets", {}).setdefault("providers", {})[alias] = providers[alias]
    tmp = copy + ".teaport-tmp"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(c, f, indent=2)
    os.replace(tmp, copy)
    n += 1
# .last-good with a plain token or key where openclaw.json now has its reference (or, for
# memory search's, none): deleted. Changed,
# it would fail OpenClaw's recorded hash; kept, it holds the token. OpenClaw writes a fresh
# one at the gateway's next healthy start (and healthy hot reload). One that holds the
# references stays.
good = path + ".last-good"
try:
    with open(good) as f:
        c = json.load(f)
except (OSError, ValueError):
    c = None
if isinstance(c, dict) and not os.path.islink(good) and (
        (gwref and isinstance(get(c, "gateway", "auth", "token"), str))
        or (talkref and isinstance(get(c, "talk", "realtime", "providers", "teaport", "token"), str))
        or plain_memkey(c)):
    os.unlink(good)
    n += 1
print(n)
PY
}

# gateway_unit_token check|strip HOME STATE_DIR UNIT [DROPIN...] — OPENCLAW_GATEWAY_TOKEN in
# the gateway's systemd service (the shared block's rules, below). OpenClaw 2026.10.5's
# `gateway install` writes the token into the service's environment while gateway.auth.token
# is plain text (gateway-install-token: none for a reference), and the agent can read the
# unit there. The token's reference wins over that variable (OpenClaw's own precedence,
# checked on 2026.10.5), so once it is ours the variable only leaks the token. `strip`
# takes it out of every assignment, keeping the rest of its line; `check` changes nothing.
# Prints "unit PATH" or "env PATH" for each file that holds it (changed, with strip) and
# "skipped PATH (why)" for one it could not check. The brain's factory reset runs the same
# block (a test holds the two equal).
gateway_unit_token() {
  python3 -I - "$@" <<'PY'
import os, re, shlex, sys
# --- gateway unit token: shared by install.sh and the brain's factory reset ---
# OPENCLAW_GATEWAY_TOKEN out of the gateway's systemd service: its unit, the unit's drop-ins
# (<unit>.d/*.conf and any the caller names), the unit's backups beside it (<unit>.bak*),
# the environment files they name, and OpenClaw's own <state dir>/gateway.systemd.env.
# Only regular files under the home, never a link. Each file on its own: one that cannot be
# read or written is reported and the rest go on. Nothing is rewritten that systemd might
# read differently: only a one-line Environment= assignment with no backslash anywhere in
# it (systemd's continuations, comments in them and escapes, also in single quotes, are not
# shlex's), or a one-line KEY= in an environment file. Any other line that names the key,
# a continued one, a comment or another directive included, is left exactly as it is and
# reported, so a check never calls a file clean that may still load the token: also the
# key spelled with an escape, a continued EnvironmentFile= (whose path is not guessed), a
# file that is there but not a regular one under the home and may hold the key or cannot
# be read, an environment file whose quotes
# do not close on each line, and a file with a carriage return alone. Lines without the key
# are never touched. Results: (kind, path, why), kind "unit" or "env" for a
# file whose assignments were (with "strip") or would be taken out, "skipped" for one that
# could not be checked or holds the key where it is not changed.
_glob = __import__("glob")
KEY = "OPENCLAW_GATEWAY_TOKEN"
LEFT = "OPENCLAW_GATEWAY_TOKEN on a line left as it is (take it out by hand)"
def _escaped_key(text):
    # A backslash that might spell the key some other way: as an escape reads it, as a
    # continuation joins it, or as a shell-like quote drops it. Any of them: reported.
    if "\\" not in text:
        return False
    joined = re.sub(r"\\\r?\n", "", text)
    if KEY in joined or KEY in re.sub(r"\\(.)", r"\1", joined) or KEY in text.replace("\\", ""):
        return True
    try:
        return KEY in joined.encode("utf-8", "surrogateescape").decode("unicode_escape")
    except (UnicodeError, ValueError):
        return True
def _quotes_close(line):
    bare = re.sub(r"\\.", "", line)
    return bare.count('"') % 2 == 0 and bare.count("'") % 2 == 0
def _quote(a):
    return a if re.fullmatch(r"[^\s\"'\\]+", a) else '"' + a.replace('"', '\\"') + '"'
def _groups(text):
    # Physical lines grouped as continued lines; a line goes on when it ends (before a
    # carriage return) in an odd run of backslashes. Wider than systemd on purpose: a
    # group of several lines is never rewritten, only reported.
    groups, cur = [], []
    for raw in text.split("\n"):
        cur.append(raw)
        body = raw.rstrip("\r")
        if (len(body) - len(body.rstrip("\\"))) % 2 == 1:
            continue
        groups.append(cur)
        cur = []
    if cur:
        groups.append(cur)
    return groups
def _doubtful(groups, i):
    # After a line that ends in a backslash and then blanks, which some readers take as a
    # continuation and systemd does not: not rewritten either.
    if i == 0:
        return False
    body = groups[i - 1][-1].rstrip()
    return (len(body) - len(body.rstrip("\\"))) % 2 == 1
def _strip_unit(text):
    out, changed, files, odd = [], False, [], []
    groups = _groups(text)
    for i, group in enumerate(groups):
        if len(group) == 1:
            k, eq, v = group[0].strip().partition("=")
            k = k.strip()
            if eq and k == "EnvironmentFile":
                files.append(v.strip())
        elif any(g.strip().startswith("EnvironmentFile") for g in group):
            odd.append("a continued EnvironmentFile= line, not followed (check its file by hand)")
        if not any(KEY in g for g in group):
            if _escaped_key("\n".join(group)):
                odd.append(LEFT)
            out.extend(group)
            continue
        line = group[0]
        k, eq, v = line.strip().partition("=")
        parts = None
        if (len(group) == 1 and eq and k.strip() == "Environment" and "\\" not in line
                and not _doubtful(groups, i)):
            try:
                parts = shlex.split(v)
            except ValueError:
                parts = None
        if parts is None:
            odd.append(LEFT)
            out.extend(group)
            continue
        kept = [a for a in parts if a.split("=", 1)[0] != KEY]
        if len(kept) == len(parts):   # the key only in another name or in a value
            if any(KEY + "=" in a.split("=", 1)[1] for a in parts if "=" in a):
                odd.append(LEFT)   # a value that carries KEY=...: maybe the token itself
            out.append(line)
            continue
        changed = True
        if kept:   # never an empty Environment=, which resets the ones before it
            lead = line[:len(line) - len(line.lstrip())]
            cr = "\r" if line.endswith("\r") else ""
            out.append(lead + "Environment=" + " ".join(_quote(a) for a in kept) + cr)
    return "\n".join(out), changed, files, odd
def _strip_env(text):
    out, changed, odd = [], False, []
    groups = _groups(text)
    for i, group in enumerate(groups):
        if not any(KEY in g for g in group):
            if _escaped_key("\n".join(group)):
                odd.append(LEFT)
            out.extend(group)
            continue
        m = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", group[0])
        if len(group) == 1 and m and m.group(1) == KEY and "\\" not in group[0] and not _doubtful(groups, i):
            changed = True
            continue
        if not (len(group) == 1 and m and m.group(1) != KEY and "\\" not in group[0]
                and KEY + "=" not in group[0][m.end():]):   # another name, or a value
            odd.append(LEFT)
        out.extend(group)
    return "\n".join(out), changed, [], odd
def _ours(path, home):
    return (os.path.isfile(path) and not os.path.islink(path)
            and os.path.realpath(path).startswith(os.path.realpath(home) + os.sep))
def _put_keep(path, text):
    st = os.stat(path)
    tmp = path + ".teaport-tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, st.st_mode & 0o7777)   # the file's own mode, whatever the umask
    with open(fd, "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
        f.write(text)
    os.replace(tmp, path)
def gateway_unit_token(mode, home, unit, dropins, state_dir):
    results = []
    units = [unit, *sorted(_glob.glob(_glob.escape(unit) + ".d/*.conf")), *dropins,
             *sorted(_glob.glob(_glob.escape(unit) + ".bak*"))] if unit else list(dropins)
    envs = [os.path.join(state_dir, "gateway.systemd.env")]
    def one(kind, path, fn):
        try:
            with open(path, encoding="utf-8", errors="surrogateescape", newline="") as f:
                text = f.read()
            if re.search(r"\r(?!\n)", text):
                results.append(("skipped", path, "a carriage return without a line feed, left as it is"))
                return []
            if (kind == "env" and (KEY in text or _escaped_key(text))
                    and not all(_quotes_close(ln) for ln in text.split("\n"))):
                results.append(("skipped", path, "a quoted value across lines, left as it is"))
                return []
            new, changed, files, odd = fn(text)
            for why in dict.fromkeys(odd):
                results.append(("skipped", path, why))
            if changed:
                if mode == "strip":
                    _put_keep(path, new)
                results.append((kind, path, ""))
            return files
        except (OSError, UnicodeError) as e:
            results.append(("skipped", path, type(e).__name__))
            return []
    def other(path):
        # There, but not ours to change: said when it may hold the key (a system-wide
        # drop-in that names no token, say, is no news), or cannot be read.
        if not os.path.lexists(path):
            return
        try:
            with open(path, encoding="utf-8", errors="surrogateescape", newline="") as f:
                text = f.read()
        except (OSError, UnicodeError):
            text = None
        if text is None or KEY in text or _escaped_key(text):
            results.append(("skipped", path, "not a regular file under the home"))
    for u in dict.fromkeys(p for p in units if p):
        if _ours(u, home):
            envs += one("unit", u, _strip_unit)
        else:
            other(u)
    for e in dict.fromkeys(envs):
        e = e.lstrip("-").replace("%h", home)
        if "%" in e or any(c in e for c in "*?["):
            results.append(("skipped", e, "a pattern"))
        elif _ours(e, home):
            one("env", e, _strip_env)
        else:
            other(e)
    return results
# --- end gateway unit token ---
mode, home, state_dir, unit = sys.argv[1:5]
for kind, path, why in gateway_unit_token(mode, home, unit, sys.argv[5:], state_dir):
    print(kind, path + (" (" + why + ")" if why else ""))
PY
}

# gateway_unit_files — the gateway unit's file, then its drop-ins, as its user manager has
# them (the unit's usual place when the manager has none loaded).
gateway_unit_files() {
  local unit drop d
  unit="$(systemctl --user show -p FragmentPath --value openclaw-gateway.service 2>/dev/null || true)"
  [ -n "$unit" ] || unit="$RUN_HOME/.config/systemd/user/openclaw-gateway.service"
  drop="$(systemctl --user show -p DropInPaths --value openclaw-gateway.service 2>/dev/null || true)"
  printf '%s\n' "$unit"
  for d in $drop; do printf '%s\n' "$d"; done
}

# openclaw_unit_token — once gateway.auth.token is this installer's reference, the plain
# token out of the gateway's systemd unit (gateway_unit_token). As the run user only, with
# the gateway stopped (agent_openclaw), and reloaded so OpenClaw, which reads the loaded unit
# back when it rewrites it, does not put the old one back.
openclaw_unit_token() {
  if [ "$DRY_RUN" = 1 ]; then
    printf '  [dry-run] remove OPENCLAW_GATEWAY_TOKEN from the gateway'"'"'s systemd unit and its environment files, where the token is a reference\n'
    return 0
  fi
  [ "$(id -un)" = "$RUN_USER" ] || return 0
  [ "$(gateway_token_setup < "$RUN_HOME/.openclaw/openclaw.json" 2>/dev/null || true)" = ours ] || return 0
  local files out changed skipped
  mapfile -t files < <(gateway_unit_files)
  out="$(gateway_unit_token strip "$RUN_HOME" "${OPENCLAW_STATE_DIR:-$RUN_HOME/.openclaw}" "${files[@]}" 2>/dev/null)" \
    || warn "could not check all of the gateway's systemd service for a plain token"
  changed="$(printf '%s\n' "$out" | grep -E '^(unit|env) ' || true)"
  skipped="$(printf '%s\n' "$out" | grep -E '^skipped ' | sed 's/^skipped //' || true)"
  if [ -n "$changed" ]; then
    log "  OPENCLAW_GATEWAY_TOKEN out of the gateway's service: ${changed//$'\n'/, } (the token's reference wins over it)"
  fi
  # Reloaded whenever a unit file changed, whatever else failed: OpenClaw reads the loaded
  # unit back when it rewrites it, and would put the old token back.
  case "$changed" in
    *unit\ *) systemctl --user daemon-reload || warn "systemctl --user daemon-reload failed: the gateway's unit may still carry the old token" ;;
  esac
  [ -z "$skipped" ] || warn "could not check for OPENCLAW_GATEWAY_TOKEN in: ${skipped//$'\n'/, } (take it out by hand if it is there)"
}

# openclaw_token_refs PLUGIN — the two tokens into their files and openclaw.json's gateway
# token a reference to its file, a plain token there moved out; sets TALK_TOKEN_FIELDS for
# the talk patch. PLUGIN is where this run's teaport plugin comes from: "local" (packed from
# this checkout, plugin_tgz, which reads apiKey) or "npm" (PLUGIN_NPM_SPEC, whose published
# release may read only `token`: the Talk token then stays plain text). Run by agent_openclaw
# while the gateway is stopped. A gateway token that is not plain text or ours (another
# reference, ${VAR}, password auth) stays the owner's; the brain's file then keeps what it has.
openclaw_token_refs() {
  local cfg="$RUN_HOME/.openclaw/openclaw.json" gwfile="$SECRETS/openclaw_token" talkfile="$SECRETS/$TALK_TOKEN_NAME"
  local talkref=1
  TALK_TOKEN_FIELDS="\"token\": null, \"apiKey\": {\"source\": \"file\", \"provider\": \"$TALK_TOKEN_SECRET\", \"id\": \"value\"}"
  if [ "${1:-}" != local ]; then
    talkref=""
    TALK_TOKEN_FIELDS=""
    # A reference from an earlier run with this checkout's plugin goes, or the plugin would
    # read it before the plain token.
    if [ "$DRY_RUN" != 1 ] && talk_ref_is_ours < "$cfg" 2>/dev/null; then
      TALK_TOKEN_FIELDS="\"token\": \"$GATEWAY_TOKEN\", \"apiKey\": null"
    fi
    warn "the Talk token stays plain text in openclaw.json: this run installs the teaport plugin from npm ($PLUGIN_NPM_SPEC), and one that reads it from a file reference (0.1.1 or later) may not be published yet"
  fi
  if [ "$DRY_RUN" = 1 ]; then
    printf '  [dry-run] write %s (the gateway token, from openclaw.json or its file)%s, mode 600\n' "$gwfile" "${talkref:+ and $talkfile (the Talk token)}"
    printf '  [dry-run] openclaw config patch: gateway.auth.token%s = file references (secrets.providers %s%s); the same in OpenClaw'"'"'s copies of openclaw.json (.bak and the like)\n' "${talkref:+ and talk.realtime.providers.teaport.apiKey}" "$GATEWAY_TOKEN_SECRET" "${talkref:+, $TALK_TOKEN_SECRET}"
    return 0
  fi
  local setup kind why gwtok=""
  setup="$(gateway_token_setup < "$cfg" 2>/dev/null)" || setup="theirs openclaw.json could not be read"
  kind="${setup%%$'\n'*}"; why="${kind#theirs }"; kind="${kind%% *}"
  case "$kind" in
    plain) gwtok="${setup#*$'\n'}" ;;
    ours) gwtok="$(sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' "$gwfile" 2>/dev/null | head -n 1 || true)" ;;
  esac
  # A run for another user (root with TEAPORT_USER) changes no token: its files would be
  # root's, which OpenClaw refuses (and a gateway token it refuses stops the gateway), and
  # its `openclaw config patch` runs with root's HOME, so it would not reach the run user's
  # openclaw.json at all. The talk patch leaves the token fields out ("-").
  if [ "$(id -un)" != "$RUN_USER" ]; then
    TALK_TOKEN_FIELDS="-"
    warn "OpenClaw's tokens are left as they are: their files would not be $RUN_USER's, and OpenClaw reads only the gateway user's own; run the installer as $RUN_USER to move them out of openclaw.json"
    return 0
  fi
  if [ "$kind" = none ] || { [ "$kind" = ours ] && [ -z "$gwtok" ]; }; then
    [ "$kind" = none ] || warn "the gateway's token file $gwfile is missing or empty: it gets a new token (paired phones and open dashboards sign in again)"
    gwtok="$( (head -c24 /dev/urandom 2>/dev/null || echo "teaport-$$-$RANDOM") | od -An -tx1 | tr -d ' \n')"
    kind=new
    # brain.env's OPENCLAW_GATEWAY_TOKEN wins over the file for the brain
    # (openclaw_client._token): it would keep the old token.
    if [ -n "$(env_value "$(read_env_file "$ETC/brain.env" --lenient)" OPENCLAW_GATEWAY_TOKEN)" ]; then
      warn "brain.env sets OPENCLAW_GATEWAY_TOKEN, which the brain takes over $gwfile: it keeps the old token, and memory recall and OpenClaw tools fail until it goes (remove OPENCLAW_GATEWAY_TOKEN from $ETC/brain.env and restart the brain)"
    fi
  fi
  mkdir -p "$SECRETS"; chmod 700 "$SECRETS"
  local refs="" rc=0
  if [ -z "$talkref" ]; then
    :   # the npm plugin's: plain text, said above
  elif ! put_openclaw_secret "$talkfile" "$GATEWAY_TOKEN"; then
    TALK_TOKEN_FIELDS=""
    # A reference from an earlier run would be read before the plain token, and its file
    # is the one that could not be written.
    if talk_ref_is_ours < "$cfg" 2>/dev/null; then
      TALK_TOKEN_FIELDS="\"token\": \"$GATEWAY_TOKEN\", \"apiKey\": null"
    fi
    warn "could not write $talkfile: the Talk token stays plain text in openclaw.json"
  else
    refs="\"$TALK_TOKEN_SECRET\": {\"source\": \"file\", \"path\": \"$talkfile\", \"mode\": \"singleValue\"}"
  fi
  local gwref=""
  if [ "$kind" = theirs ]; then
    log "OpenClaw's gateway token stays as it is ($why)"
    [ -s "$gwfile" ] || warn "no gateway token for the brain in $gwfile — memory recall and OpenClaw tools will be skipped"
  else
    put_openclaw_secret "$gwfile" "$gwtok" || rc=$?
    if [ "$rc" != 0 ]; then
      if [ "$kind" = plain ]; then
        warn "could not write $gwfile: OpenClaw's gateway token stays plain text in openclaw.json, and the brain has none (memory recall and OpenClaw tools will be skipped)"
      else
        # Ours with no file, or none at all: a reference to a file that is not there would
        # keep the gateway from starting.
        warn "could not write $gwfile: the gateway has no token it can read, and will not start (re-run the installer as $RUN_USER)"
      fi
    else
      refs="${refs:+$refs, }\"$GATEWAY_TOKEN_SECRET\": {\"source\": \"file\", \"path\": \"$gwfile\", \"mode\": \"singleValue\"}"
      gwref=", \"gateway\": { \"auth\": { \"token\": {\"source\": \"file\", \"provider\": \"$GATEWAY_TOKEN_SECRET\", \"id\": \"value\"} } }"
    fi
  fi
  [ -n "$refs" ] || return 0
  local patch; patch="$(mktemp)"
  printf '{ "secrets": { "providers": { %s } }%s }\n' "$refs" "$gwref" > "$patch"
  if "$OPENCLAW" config patch --file "$patch" >/dev/null; then
    [ -z "$gwref" ] || case "$kind" in
      plain) log "OpenClaw's gateway token -> $gwfile, a file reference in openclaw.json (the brain reads it too)" ;;
      new) log "OpenClaw's gateway token: a new one in $gwfile, a file reference in openclaw.json (the brain reads it too)" ;;
      ours) log "OpenClaw's gateway token: $gwfile (memory recall + tools)" ;;
    esac
  else
    TALK_TOKEN_FIELDS=""
    warn "openclaw config patch failed: OpenClaw's tokens stay as they were in openclaw.json"
    # The brain's file holds the token the gateway now has (plain, its file's own, or none).
    [ "$kind" = new ] && rm -f "$gwfile"
  fi
  rm -f "$patch"
}

# The user docs the brain package ships (packaging/nfpm.yaml), for the host OpenClaw's agent:
# they go into OpenClaw's memory wiki, one page per section (docs-wiki-sync, which the
# package also ships and re-runs on every upgrade, so the pages follow the installed version).
# The wiki, not memory.search.extraPaths: a plain memory_search never searches the wiki, so
# the docs cannot push the owner's own memories out of recall. The teaport plugin tells the
# agent the docs are there (plugin/docs-hint.js).
TEAPORT_DOCS_DIR=/usr/share/teaport/docs
DOCS_WIKI_SYNC=/usr/lib/teaport/docs-wiki-sync

# openclaw_quiet <log> <command...> — an OpenClaw command with no terminal: stdin from
# /dev/null and all its output in <log>. Run from a terminal, OpenClaw's progress spinner
# touches the tty; under timeout, which puts it in a process group of its own, that stops it
# (SIGTTOU) for good, and timeout cannot end a stopped process: the rc11 bench sat 37 minutes
# in `memory index` (#507 bench, 2026-12-13). OPENCLAW_DEBUG=1 makes a failure say why: without
# it OpenClaw prints only "The CLI command failed". The caller shows <log> when it fails
# (openclaw_said).
openclaw_quiet() {
  local log="$1"; shift
  OPENCLAW_DEBUG=1 "$@" </dev/null >"$log" 2>&1
}

# openclaw_said <log> — the end of a failed OpenClaw command's output, for the warning. Any
# OpenRouter key and Bearer token in it are masked: 2026.10.5's debug output names neither
# (a failed `memory index` with a canary key, 2026-12-13), but a later OpenClaw may.
openclaw_said() {
  tail -n 15 "$1" 2>/dev/null \
    | sed -E -e 's/sk-or-[A-Za-z0-9_-]+/sk-or-<hidden>/g' -e 's/([Bb][Ee][Aa][Rr][Ee][Rr]) [^ "]+/\1 <hidden>/g' \
           -e 's/^/    /' >&2 || true
}

# openclaw_agent — the OpenClaw agent the box consults: OPENCLAW_AGENT_ID in brain.env, else
# main, the brain's own rule (openclaw_client.cli_agent). OpenClaw 2026.10.5's memory-wiki
# commands need one named when the config lists no agents (a config from before its agent
# roster: "No default memory-wiki agent is configured"), and the vault is the global one
# whichever is named (vault.scope "global", the plugin's default: ~/.openclaw/wiki/main).
openclaw_agent() {
  local id
  id="$(env_value "$(read_env_file "$ETC/brain.env" --lenient)" OPENCLAW_AGENT_ID)"
  printf '%s\n' "${id:-main}"
}

# add_docs_to_openclaw_wiki — enable the bundled memory-wiki plugin, create its vault when
# there is none, and write the docs into it. Before the gateway (re)start that follows in
# agent_openclaw, which loads the plugin. Enabling an enabled plugin and initialising an
# existing vault change nothing; an owner's own wiki pages are never touched. Any failure
# here is said and the install goes on: the docs are a help, not a part of the voice.
add_docs_to_openclaw_wiki() {
  if [ "$DRY_RUN" = 1 ]; then
    printf '  [dry-run] openclaw plugins enable memory-wiki; openclaw wiki init; %s (teaport docs -> memory wiki)\n' "$DOCS_WIKI_SYNC"
    printf '  [dry-run] openclaw config patch: plugins.teaport-realtime config.docsInWiki=<whether the docs went in> (docs hint)\n'
    return 0
  fi
  local ok=false log agent; log="$(mktemp)"; agent="$(openclaw_agent)"
  if [ ! -d "$TEAPORT_DOCS_DIR" ] || [ ! -x "$DOCS_WIKI_SYNC" ]; then
    warn "no teaport docs at $TEAPORT_DOCS_DIR (a brain package from before they shipped): the agent will not have them"
  # An owner who turned the wiki off keeps it off (unset reads as a failure: not false).
  elif [ "$("$OPENCLAW" config get plugins.entries.memory-wiki.enabled --json 2>/dev/null || true)" = false ]; then
    log "OpenClaw's memory wiki is turned off: the teaport docs were not added (openclaw plugins enable memory-wiki, then reinstall)"
  elif ! openclaw_quiet "$log" "$OPENCLAW" plugins enable memory-wiki \
       || ! openclaw_quiet "$log" "$OPENCLAW" wiki init --agent "$agent"; then
    openclaw_said "$log"
    warn "could not set up OpenClaw's memory wiki (OpenClaw said the above): the teaport docs were not added"
  else
    write_openclaw_cli_record
    if OPENCLAW="$OPENCLAW" OPENCLAW_AGENT_ID="$agent" "$DOCS_WIKI_SYNC" --docs "$TEAPORT_DOCS_DIR" </dev/null; then
      ok=true
    else
      warn "the teaport docs were not written into OpenClaw's memory wiki ($DOCS_WIKI_SYNC)"
    fi
  fi
  # The plugin's docs hint goes out only where the docs are (plugin/docs-hint.js): told here,
  # every install, so a wiki turned off or a sync that failed takes the hint away too.
  local patch; patch="$(mktemp)"
  printf '{ "plugins": { "entries": { "teaport-realtime": { "config": { "docsInWiki": %s } } } } }\n' "$ok" > "$patch"
  "$OPENCLAW" config patch --file "$patch" >/dev/null \
    || warn "could not tell the teaport plugin whether the docs are in the wiki: its docs hint stays as it was"
  rm -f "$patch" "$log"
}

# write_openclaw_cli_record — the openclaw this install used, for the package's postinst: it
# re-runs docs-wiki-sync on every upgrade with a plain PATH, where an OpenClaw installed
# under nvm or ~/.npm-global (and the node beside it) is not found. In the run user's own
# ~/.config/teaport (OPENCLAW_CLI_RECORD), the path docs-wiki-sync reads, whatever
# TEAPORT_SECRETS_DIR says; read only by docs-wiki-sync running as that user. OpenClaw's
# state and config locations go with it when this install had them set.
OPENCLAW_CLI_RECORD="$RUN_HOME/.config/teaport/openclaw-cli"
write_openclaw_cli_record() {
  local node dirs dir; node="$(command -v node 2>/dev/null || true)"
  dirs="$(dirname "$OPENCLAW")"
  [ -n "$node" ] && [ "$(dirname "$node")" != "$dirs" ] && dirs="$dirs:$(dirname "$node")"
  dir="$(dirname "$OPENCLAW_CLI_RECORD")"
  { mkdir -p "$dir" && chmod 700 "$dir" && {
      printf 'cli=%s\npath=%s\nagent=%s\n' "$OPENCLAW" "$dirs" "$(openclaw_agent)"
      if [ -n "${OPENCLAW_STATE_DIR:-}" ]; then printf 'OPENCLAW_STATE_DIR=%s\n' "$OPENCLAW_STATE_DIR"; fi
      if [ -n "${OPENCLAW_CONFIG_PATH:-}" ]; then printf 'OPENCLAW_CONFIG_PATH=%s\n' "$OPENCLAW_CONFIG_PATH"; fi
    } > "$OPENCLAW_CLI_RECORD"; } \
    || warn "could not record the openclaw path in $dir: package upgrades may not refresh the docs"
}

# OpenClaw's search key: the one key file both of a host OpenClaw's searches that run on the
# brain's OpenRouter key read through a file SecretRef (secrets.providers.<SEARCH_KEY_SECRET>,
# the reference {source:"file", provider, id:"value"}), never the key as text in
# openclaw.json, which the agent reads with its ordinary file tools (#538, #546): web
# search's Perplexity key and memory search's embedding key. One rule for both, the brain's
# for sharing its key with OpenClaw (agent_key.skipped: an OpenRouter endpoint,
# TEAPORT_AGENT_SHARES_KEY on, an OpenRouter key): $SECRETS/openclaw-search-key holds the
# brain's key where OpenClaw shares it, else the placeholder. The brain keeps it in step on
# every save and at its start (agent_key.follow_key) and has the gateway read it again
# (`openclaw secrets reload`). Never empty: OpenClaw 2026.10.5 will not start a gateway with
# an empty one ("required secrets are unavailable"), memory search's included; a missing
# one leaves that search without a key. Private to the gateway's user, which OpenClaw
# requires of a key file (readSecureFile: owner, no group or other bits, no link).
SEARCH_KEY_SECRET="teaport-search-key"
SEARCH_KEY_NAME="openclaw-search-key"   # agent_key.SEARCH_KEY_NAME
SEARCH_KEY_OFF="teaport-search-not-shared"   # agent_key.SEARCH_KEY_OFF
SEARCH_KEY=""        # set by search_key_value: what the file is to hold
SEARCH_KEY_WHY=""    # set by search_key_value: why it is not the brain's key ("" when it is)

# search_key_value — SEARCH_KEY and SEARCH_KEY_WHY from the key the brain uses (brain.env's
# LLM_API_KEY, else its key file: ai_account.current_key) and its endpoint, as the brain
# judges them (agent_key._sync_search_key).
search_key_value() {
  local shares benv key why=""
  benv="$(read_env_file "$ETC/brain.env" --lenient)"
  shares="$(env_value "$benv" TEAPORT_AGENT_SHARES_KEY)"
  key="$(env_value "$benv" LLM_API_KEY)"
  [ -n "$key" ] || key="$(sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' "$SECRETS/llm_key" 2>/dev/null | head -n 1 || true)"
  # Sharing off first: with it off, a key saved later never reaches the file either.
  if ! llm_is_openrouter "${LLM_BASE_URL:-}"; then why="the brain's AI service is not OpenRouter"
  else
    case "${shares,,}" in 0|false|no|n|off) why="the brain's key is not shared with OpenClaw (TEAPORT_AGENT_SHARES_KEY)" ;; esac
    if [ -z "$why" ]; then
      if [ -z "$key" ]; then why="there is no OpenRouter key yet"
      elif [ "${key#sk-or-}" = "$key" ]; then why="the brain's key is not an OpenRouter key"; fi
    fi
  fi
  [ -z "$why" ] || key="$SEARCH_KEY_OFF"
  SEARCH_KEY="$key" SEARCH_KEY_WHY="$why"
}

# put_search_key — SEARCH_KEY (search_key_value) into the search key file. put_openclaw_secret's
# answers; 2 too, with nothing written, for a run as another user (root with TEAPORT_USER),
# whose file would be its own, which OpenClaw refuses.
put_search_key() {
  [ "$(id -un)" = "$RUN_USER" ] || return 2
  put_openclaw_secret "$SECRETS/$SEARCH_KEY_NAME" "$SEARCH_KEY"
}

# Memory embeddings for a host OpenClaw: semantic memory_search (paraphrases, other languages)
# on top of the keyword index. bge-m3 on OpenRouter: multilingual, 1024 dims, $0.01 per
# million tokens; a box's whole memory is cents to index. Set only where the owner chose no
# provider (memory.search.provider unset), so an explicit choice, "none" included, stays.
# A remote embedding provider fails closed: while OpenRouter is unreachable or out of credit,
# memory_search errors instead of falling back to keyword search. On a box whose voice and
# agent already run on OpenRouter that is the same outage, which is why the key comes from
# there, never from anywhere else. The brain's key is used only where OpenClaw shares it, as
# the search key file (search_key_value), the same file as web search's.
MEMORY_EMBED_MODEL="${TEAPORT_MEMORY_EMBED_MODEL:-baai/bge-m3}"
AGENT_MODEL="${TEAPORT_AGENT_MODEL:-deepseek/deepseek-v4.1-flash}"

# write_memory_embed_patch OUT CURRENT PROVIDERS SHARED KEYFILE RECORD CONFIG — the
# memory.search patch, from what is there: CURRENT is OpenClaw's memory.search and PROVIDERS
# its models.providers (`config get --json`, keys redacted; "" when unset), SHARED 1 where
# the search key file holds the brain's key (search_key_value), KEYFILE that file, RECORD
# an older installer's note that it wrote the setting with the brain's key as text (the
# key's sha256: MEMORY_EMBED_RECORD), CONFIG openclaw.json, for the key as written there
# (`config get` has already put a ${VAR}'s value in its place). The brain's key goes in only
# as a file reference to KEYFILE (alias SEARCH_KEY_SECRET), never as text. Prints the
# provider id, then "key" when the patch refers to KEYFILE (written before the patch goes
# in). Exits
#   0  a new setting: an OpenClaw provider on openrouter.ai by its id, so OpenClaw resolves
#      its own key (a literal, a profile); else, where SHARED, an openai-compatible entry on
#      OpenRouter with the reference;
#   3  nothing written: no OpenRouter to use;
#   4  nothing written: the owner's provider. Ours is only the openai-compatible entry on
#      OpenRouter whose key is this installer's reference, or the key as text that RECORD
#      says an older installer wrote: a ${VAR}, another SecretRef or a key of the owner's
#      own is theirs;
#   5  ours, its key the reference (a key as text moved to it; the provider entry up to
#      date): the embeddings do not change, so the index stands (OpenClaw leaves the key
#      out of its index's provider identity);
#   6  ours, where the brain's key is not shared: the setting taken out, so memory search
#      is keyword-only instead of failing on the placeholder.
write_memory_embed_patch() {
  ( umask 077; python3 -I - "$@" "$SEARCH_KEY_SECRET" "$MEMORY_EMBED_MODEL" <<'PY'
import hashlib, json, sys, urllib.parse
out, current, providers, shared, keyfile, record, config, alias, model = sys.argv[1:10]
OR_URL = "https://openrouter.ai/api/v1"
REF = {"source": "file", "provider": alias, "id": "value"}
def openrouter(url):
    host = urllib.parse.urlsplit(url if isinstance(url, str) else "").hostname or ""
    return host == "openrouter.ai" or host.endswith(".openrouter.ai")
def parse(text):
    try:
        v = json.loads(text) if text.strip() else {}
    except ValueError:
        return {}
    return v if isinstance(v, dict) else {}
def write(search, ref=True):
    patch = {"memory": {"search": search}}
    if ref:
        patch["secrets"] = {"providers": {alias: {"source": "file", "path": keyfile, "mode": "singleValue"}}}
    with open(out, "w") as f:
        json.dump(patch, f)
def digest(key):
    return hashlib.sha256(key.encode()).hexdigest()
try:
    recorded = open(record).read().strip()
except OSError:
    recorded = ""
def written():
    """memory.search.remote.apiKey as openclaw.json has it (None: not there)."""
    try:
        return json.load(open(config))["memory"]["search"]["remote"]["apiKey"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
current, providers = parse(current), parse(providers)
shared = shared == "1"
if current.get("provider"):
    remote = current.get("remote") if isinstance(current.get("remote"), dict) else {}
    key = written()
    ref = isinstance(key, dict) and key.get("provider") == alias
    plain = (bool(recorded) and isinstance(key, str) and bool(key) and "${" not in key
             and digest(key) == recorded and current.get("model") == model)
    ours = (current["provider"] == "openai-compatible" and remote.get("baseUrl") == OR_URL
            and (ref or plain))
    print(current["provider"])
    if not ours:
        sys.exit(4)
    if not shared:
        write({"provider": None, "model": None, "remote": None}, ref=False)
        sys.exit(6)
    write({"remote": {"apiKey": REF}})
    print("key")
    sys.exit(5)
search = None
for pid, p in sorted(providers.items()):
    if isinstance(p, dict) and openrouter(p.get("baseUrl")):
        search = {"provider": pid, "model": model}
        break
if search is None and shared:
    search = {"provider": "openai-compatible", "model": model,
              "remote": {"baseUrl": OR_URL, "apiKey": REF}}
if search is None:
    sys.exit(3)
write(search, ref="remote" in search)
print(search["provider"])
if "remote" in search:
    print("key")
PY
  )
}

# openclaw_memory_embeddings — give a host OpenClaw's memory_search the embedding model,
# then rebuild its index (a changed provider pauses vector search until then). Called by
# agent_openclaw while the gateway is stopped, before its one start: OpenClaw applies a
# memory.search change by restarting the gateway. Needs the brain's endpoint and key, so
# phase_credentials runs before phase_agent. A setting with the brain's key refers to the
# search key file, which the brain keeps in step with its key: a key saved later reaches
# memory search with no new run, and with no new index. An older install's key as text is
# moved to the file (openclaw_token_copies takes it out of OpenClaw's copies of the file).
# An index that cannot be built takes the setting back out. Any failure is said and the
# install goes on.
MEMORY_EMBED_RECORD="$SECRETS/openclaw-memory-embeddings"   # an older installer's; read once, then removed
openclaw_memory_embeddings() {
  if [ "$DRY_RUN" = 1 ]; then
    printf '  [dry-run] openclaw config patch: memory.search provider=<OpenRouter> model=%s (when unset), key = file %s where it is the brain'"'"'s; openclaw memory index --force\n' "$MEMORY_EMBED_MODEL" "$SECRETS/$SEARCH_KEY_NAME"
    return 0
  fi
  local current providers patch rc=0 out pid wants
  current="$("$OPENCLAW" config get memory.search --json 2>/dev/null || true)"
  providers="$("$OPENCLAW" config get models.providers --json 2>/dev/null || true)"
  patch="$(mktemp)"
  # The config file the CLI reads (OPENCLAW_CONFIG_PATH, OPENCLAW_STATE_DIR, ...), as it says;
  # unreadable, the setting is not taken for ours.
  local config_file
  config_file="$("$OPENCLAW" config file 2>/dev/null | tail -n 1 || true)"
  search_key_value
  out="$(write_memory_embed_patch "$patch" "$current" "$providers" "$([ -z "$SEARCH_KEY_WHY" ] && echo 1 || echo 0)" \
    "$SECRETS/$SEARCH_KEY_NAME" "$MEMORY_EMBED_RECORD" "${config_file:-$RUN_HOME/.openclaw/openclaw.json}")" || rc=$?
  pid="$(printf '%s\n' "$out" | sed -n 1p)"; wants="$(printf '%s\n' "$out" | sed -n 2p)"
  case "$rc" in
    3) log "OpenClaw memory search stays keyword-only: no OpenRouter account to embed with${SEARCH_KEY_WHY:+ ($SEARCH_KEY_WHY)}"
       rm -f "$patch"; return 0 ;;
    4) log "OpenClaw memory search keeps its provider ($pid)"
       rm -f "$patch"; return 0 ;;
    0|5|6) ;;
    *) warn "OpenClaw memory search was not given an embedding model"
       rm -f "$patch"; return 0 ;;
  esac
  # The key file before the reference to it: a gateway with a reference to an empty file
  # does not start.
  if [ "$wants" = key ]; then
    local krc=0
    put_search_key || krc=$?
    if [ "$krc" != 0 ]; then
      rm -f "$patch"
      if [ "$krc" = 2 ]; then
        warn "OpenClaw memory search is left as it is: its key file would not be $RUN_USER's, and OpenClaw reads only the gateway user's own (run the installer as $RUN_USER)"
      else
        warn "could not write $SECRETS/$SEARCH_KEY_NAME: OpenClaw memory search is left as it is"
      fi
      return 0
    fi
  fi
  if ! "$OPENCLAW" config patch --file "$patch" >/dev/null; then
    warn "OpenClaw memory search was not given an embedding model"
    rm -f "$patch"; return 0
  fi
  rm -f "$patch"
  rm -f "$MEMORY_EMBED_RECORD"   # the reference now says the setting is the installer's
  case "$rc" in
    5) log "OpenClaw memory search: $MEMORY_EMBED_MODEL via OpenRouter, its key the file $SECRETS/$SEARCH_KEY_NAME (the brain's, kept in step)"
       return 0 ;;
    6) log "OpenClaw memory search stays keyword-only: $SEARCH_KEY_WHY (the installer's embedding model was taken out)"
       return 0 ;;
  esac
  log "OpenClaw memory search embeds with $MEMORY_EMBED_MODEL via $pid; rebuilding its index"
  local log; log="$(mktemp)"
  # --kill-after: a command that ignores the TERM is killed 30 s later. With no gateway
  # running, the CLI reads the key file itself.
  if openclaw_quiet "$log" timeout --kill-after=30 900 "$OPENCLAW" memory index --force; then
    rm -f "$log"
    return 0
  fi
  openclaw_said "$log"; rm -f "$log"
  # The embedding provider fails closed: left set, a key or account that cannot embed would
  # make every memory_search fail, not fall back. So it goes again, and memory search stays
  # keyword-only until the next install finds the account working.
  patch="$(mktemp)"
  printf '{ "memory": { "search": { "provider": null, "model": null, "remote": null } } }\n' > "$patch"
  "$OPENCLAW" config patch --file "$patch" >/dev/null || true
  rm -f "$patch"
  warn "OpenClaw's memory index could not be built with $MEMORY_EMBED_MODEL (OpenClaw said the above): memory search stays keyword-only. Check the OpenRouter key and credit, then run the installer again"
}

# Web search for a host OpenClaw: its Perplexity plugin, model sonar, on the brain's OpenRouter
# key, so web_search works out of the box (OpenClaw ships with no search provider; its
# keyless DuckDuckGo is bot-blocked on some networks, #530). OpenRouter's Perplexity models
# answer with a short summary and its sources, about $0.005 a search (#533). The plugin is
# OpenClaw's own, at the version of the OpenClaw that runs it, installed only where the
# installer's setting is used. The provider is set only where the owner chose none, so an
# explicit choice stays. Search spends the brain's key only where OpenClaw shares it, so its
# key is the search key file (SEARCH_KEY_NAME, above), which the gateway reads when it
# starts or on `openclaw secrets reload` (which the brain runs when it changes the file).
# baseUrl pins it to OpenRouter:
# the plugin otherwise sends a key that is not an OpenRouter one to Perplexity's own API.
# The setting is this installer's while its key is that file (the reference's provider
# alias): a later run brings it up to date (TEAPORT_WEB_SEARCH_MODEL). Where the box
# has no key yet it is set up all the same (the file then holds the placeholder), so a key
# saved later reaches search with no new run; where it will not share by itself (another
# service, sharing off), it is not, and a later run sets it up once it does. The OpenRouter account must allow the Perplexity provider
# (its settings' allowed providers), or every search fails; OpenClaw says only
# "provider_error" then.
WEB_SEARCH_PLUGIN="@openclaw/perplexity-plugin"
WEB_SEARCH_MODEL="${TEAPORT_WEB_SEARCH_MODEL:-perplexity/sonar}"
WEB_SEARCH_BASE_URL="https://openrouter.ai/api/v1"

# write_web_search_patch OUT KEYFILE — the patch that makes Perplexity the search provider,
# its key a file reference to KEYFILE (the search key file), pinned to OpenRouter.
write_web_search_patch() {
  python3 -I - "$1" "$2" "$SEARCH_KEY_SECRET" "$WEB_SEARCH_MODEL" "$WEB_SEARCH_BASE_URL" <<'PY'
import json, sys
out, keyfile, alias, model, base = sys.argv[1:6]
patch = {
    "secrets": {"providers": {alias: {"source": "file", "path": keyfile, "mode": "singleValue"}}},
    "plugins": {"entries": {"perplexity": {"config": {"webSearch": {
        "apiKey": {"source": "file", "provider": alias, "id": "value"},
        "baseUrl": base, "model": model}}}}},
    "tools": {"web": {"search": {"provider": "perplexity"}}}}
with open(out, "w") as f:
    json.dump(patch, f)
PY
}

# installed_plugin_version ID — the version `plugins list --json`, on stdin, gives plugin ID,
# or nothing. On stdin: the list is ~110 KB, near the 128 KiB a single argument may hold.
installed_plugin_version() {
  python3 -I -c '
import json, sys
try:
    d = json.load(sys.stdin)
except ValueError:
    sys.exit(0)
ps = d.get("plugins", []) if isinstance(d, dict) else d
for p in ps if isinstance(ps, list) else []:
    if isinstance(p, dict) and p.get("id") == sys.argv[1] and isinstance(p.get("version"), str):
        print(p["version"])
        break
' "$1"
}

# web_search_setup — whose web search setting plugins.entries (`config get plugins.entries
# --json`, on stdin) holds: "ours" (Perplexity on this installer's key reference), "theirs
# <id>" (a plugin's webSearch settings the owner wrote, Perplexity's included), or "none".
web_search_setup() {
  python3 -I -c '
import json, sys
try:
    entries = json.load(sys.stdin)
except ValueError:
    entries = {}
entries = entries if isinstance(entries, dict) else {}
def search(pid):
    e = entries.get(pid)
    c = e.get("config") if isinstance(e, dict) else None
    w = c.get("webSearch") if isinstance(c, dict) else None
    return w if isinstance(w, dict) and w else None
mine = search("perplexity")
key = mine.get("apiKey") if mine else None
p = entries.get("perplexity")
if isinstance(p, dict) and p.get("enabled") is False:
    print("theirs perplexity")   # turned off by the owner
    sys.exit(0)
if isinstance(key, dict) and key.get("provider") == sys.argv[1]:
    print("ours")
    sys.exit(0)
for pid in (["perplexity"] if mine else []) + sorted(entries):
    if search(pid):
        print("theirs", pid)
        sys.exit(0)
print("none")
' "$SEARCH_KEY_SECRET"
}

# openclaw_web_search — where no provider is chosen, make OpenClaw's Perplexity plugin
# web_search's provider, installing it. Called by agent_openclaw while the gateway is
# stopped, before its one start: a running gateway applies a new plugin only on a full
# restart. Needs the brain's endpoint and key (phase_credentials). Any failure is said and
# the install goes on. "No provider chosen" is tools.web.search.provider unset (or null)
# and no plugin's own webSearch settings. OpenClaw also detects a provider from a search key
# in the gateway's environment (BRAVE_API_KEY and the like); that one is not seen here, so
# the switch is said.
openclaw_web_search() {
  local searchkey="$SECRETS/$SEARCH_KEY_NAME"
  if [ "$DRY_RUN" = 1 ]; then
    printf '  [dry-run] openclaw config patch: tools.web.search provider=perplexity model=%s on OpenRouter, key = file %s (when no provider is chosen, or the setting is ours)\n' "$WEB_SEARCH_MODEL" "$searchkey"
    printf '  [dry-run] openclaw plugins install %s@<OpenClaw version> --pin --force (then, when not there at that version)\n' "$WEB_SEARCH_PLUGIN"
    return 0
  fi
  local setup current
  setup="$("$OPENCLAW" config get plugins.entries --json 2>/dev/null | web_search_setup)" || setup=none
  current="$("$OPENCLAW" config get tools.web.search.provider --json 2>/dev/null)" || current=""
  current="$(printf '%s' "$current" | tr -d '[:space:]"')"
  [ "$current" != null ] || current=""
  # The key the brain uses, where OpenClaw shares it; else the placeholder, which the brain
  # replaces with the key once that changes (search_key_value, agent_key.follow_key).
  search_key_value
  local why="$SEARCH_KEY_WHY"
  # A box that will not share by itself (another service, a key of one, sharing off) gets no
  # new setting: a provider set here turns OpenClaw's own detection off (a search key in the
  # gateway's environment) and fails every search. No key yet is different: one saved later
  # fills the placeholder in. The installer's own setting stays, with the placeholder.
  case "$why" in
    ""|"there is no OpenRouter key yet") ;;
    *) if [ "$setup" != ours ]; then
         log "OpenClaw web search is not set up: $why"
         return 0
       fi ;;
  esac
  if [ "$setup" = ours ] && { [ -z "$current" ] || [ "$current" = perplexity ]; }; then
    :   # this installer's: brought up to date (the model, the key file's path)
  elif [ -n "$current" ]; then
    log "OpenClaw web search keeps its provider ($current)"
    return 0
  elif [ "$setup" != none ]; then
    log "OpenClaw web search keeps the settings of ${setup#theirs }"
    return 0
  fi
  # A run for another user (root with TEAPORT_USER) would leave a file of its own there,
  # which OpenClaw refuses: nothing is written, and a key file the user has stays.
  if [ "$(id -un)" != "$RUN_USER" ]; then
    warn "OpenClaw web search is not set up: its key file would not be $RUN_USER's, and OpenClaw reads only the gateway user's own (run the installer as $RUN_USER)"
    return 0
  fi
  local rc=0
  put_search_key || rc=$?
  if [ "$rc" = 2 ]; then
    warn "OpenClaw web search is not set up: its key file would not be $RUN_USER's, and OpenClaw reads only the gateway user's own (run the installer as $RUN_USER)"
    return 0
  elif [ "$rc" != 0 ]; then
    warn "could not write $searchkey: web search is not set up"
    return 0
  fi
  local version have="" caps log
  version="$("$OPENCLAW" --version 2>/dev/null | grep -oE '[0-9]{4}\.[0-9]+\.[0-9]+' | head -1 || true)"
  if [ -z "$version" ]; then
    warn "could not read the OpenClaw version: web search is not set up"
    return 0
  fi
  have="$("$OPENCLAW" plugins list --json 2>/dev/null | installed_plugin_version perplexity)" || have=""
  if [ "$have" != "$version" ]; then
    caps="$(plugin_consent_flag "$OPENCLAW")"
    log="$(mktemp)"
    # --force: one of another version (an OpenClaw upgrade), or one the list did not show,
    # is replaced; without it OpenClaw refuses a plugin that is there.
    if ! openclaw_quiet "$log" timeout --kill-after=30 600 "$OPENCLAW" plugins install \
        "$WEB_SEARCH_PLUGIN@$version" --pin --force ${caps:+"$caps"}; then
      openclaw_said "$log"; rm -f "$log"
      if [ -z "$have" ]; then
        warn "OpenClaw's Perplexity plugin was not installed (OpenClaw said the above): web search is not set up"
        return 0
      fi
      warn "OpenClaw's Perplexity plugin stays at $have (installing $version failed: OpenClaw said the above)"
    else
      rm -f "$log"
      log "OpenClaw's Perplexity plugin $version installed, for web search"
    fi
  fi
  local patch; patch="$(mktemp)"
  write_web_search_patch "$patch" "$searchkey"
  if "$OPENCLAW" config patch --file "$patch" >/dev/null; then
    if [ -n "$why" ]; then
      log "OpenClaw web search: Perplexity ($WEB_SEARCH_MODEL), waiting for the brain's OpenRouter key ($why); the brain gives it the key once OpenClaw shares one"
    else
      log "OpenClaw web search: Perplexity ($WEB_SEARCH_MODEL) on the brain's OpenRouter key"
    fi
    [ "$setup" = ours ] || log "  (a search key in the gateway's environment, if any, is no longer used: tools.web.search.provider=<id> chooses another)"
  else
    warn "OpenClaw web search was not given a provider"
  fi
  rm -f "$patch"
}

# The published plugin, when there is no local source to pack.
PLUGIN_NPM_SPEC="@teaspoon-ai/openclaw-teaport-realtime"
# plugin_tgz — echo the path of a packed local plugin tarball, or nothing when there is no
# local source (install from PLUGIN_NPM_SPEC instead). Both agent paths resolve and pack
# identically; only how the tgz reaches OpenClaw differs (direct vs sandbox upload), so only
# that part stays in the callers. Progress goes to stderr — stdout is the return value.
plugin_tgz() {
  local psrc="${PLUGIN_SRC:-}"; if [ -z "$psrc" ] && [ -d "$HERE/plugin" ]; then psrc="$HERE/plugin"; fi
  [ -n "$psrc" ] || return 0
  if [ "$DRY_RUN" = 1 ]; then
    printf '\033[2m  [dry-run] (cd %s && npm pack) -> /tmp/<pkg>.tgz\033[0m\n' "$psrc" >&2
    printf '/tmp/teaport-plugin.tgz'; return 0
  fi
  have npm || die "npm is required to package the plugin from $psrc"
  local tgz; tgz="$(cd "$psrc" && npm pack --silent --pack-destination /tmp)" || die "npm pack failed in $psrc"
  printf '/tmp/%s' "$tgz"
}

phase_agent() {
  case "$AGENT_MODE" in
    nemoclaw) agent_nemoclaw ;;
    openclaw) agent_openclaw ;;
    *)
      log "no agent detected — voice-only install"
      warn "to add the agent later: re-run this installer with --install-agent (it installs OpenClaw: $(openclaw_spec))"
      warn "or install NemoClaw (bash <(curl -fsSL https://www.nvidia.com/nemoclaw.sh)), then re-run this installer"
      ;;
  esac
}

# --- host OpenClaw -----------------------------------------------------------
# OpenClaw sizes the gateway's JS heap at half the RAM it sees (3773 MiB on an 8 GB Orin),
# and on this box the speech engine holds ~4.3 GB of that RAM in GPU buffers that never
# swap: a gateway allowed to grow that far would crowd out the voice path. The flag lives
# in the --max-old-space-size of the unit OpenClaw generates, and OpenClaw keeps a heap
# flag it finds there whenever it rewrites the unit (an update, `gateway install
# --force`), so setting it there is enough. 1536 MiB is about 4x the heap the gateway
# used on the appliance (380 MB, 2026-10-14); past it the gateway restarts, as it does on
# any crash. Returns 0 when it changed the unit, so the caller knows a restart is due.
cap_openclaw_heap() {
  local unit; unit="$(systemctl --user show -p FragmentPath --value openclaw-gateway.service 2>/dev/null || true)"
  [ -n "$unit" ] && [ -f "$unit" ] || { warn "no openclaw-gateway unit file: its heap limit stays OpenClaw's"; return 1; }
  local want="--max-old-space-size=$OPENCLAW_HEAP_MIB"
  if grep -qE -- "^ExecStart=.* $want( |$)" "$unit"; then return 1; fi
  # Called from an && / || list, where set -e does not reach: each step checks for itself.
  if grep -qE -- '^ExecStart=.*--max-old-space-size=[0-9]+' "$unit"; then
    sed -i -E "/^ExecStart=/s/--max-old-space-size=[0-9]+/$want/" "$unit" \
      || { warn "could not edit $unit: the gateway heap limit stays OpenClaw's"; return 1; }
  elif grep -qE '^ExecStart=([^ "]*/)?node ' "$unit"; then
    # No flag of its own (OpenClaw found no capacity, or NODE_OPTIONS carried one) and node
    # runs the script directly: a flag right after it is a node option.
    sed -i -E "s#^(ExecStart=([^ \"]*/)?node) #\\1 $want #" "$unit" \
      || { warn "could not edit $unit: the gateway heap limit stays OpenClaw's"; return 1; }
  else
    # A wrapper or bun runs it (OpenClaw leaves the heap out for both), or a quoted path:
    # a flag after the first word would be an argument to something else.
    warn "the gateway unit does not run node directly ($unit): its heap limit stays OpenClaw's"
    return 1
  fi
  # OpenClaw reads the loaded unit back when it rewrites it: an edit systemd never loaded
  # would be overwritten with the old flag.
  systemctl --user daemon-reload \
    || { warn "systemctl --user daemon-reload failed: the gateway heap limit may not hold"; return 1; }
  log "OpenClaw gateway heap limit -> ${OPENCLAW_HEAP_MIB} MiB ($unit)"
}

# plugin_consent_flag OPENCLAW... — "--accept-capabilities" when this OpenClaw has it, else
# nothing. OpenClaw (2026.9.x) installs and enables a third-party plugin only once its
# declared capabilities are accepted, and asks again when an update declares more (the docs
# hint's before_prompt_build hook did); without a terminal it refuses outright ("requires
# capability consent. The plugin was not installed."). Ours, so accepted. An OpenClaw from
# before the consent (2026.7.x) refuses the flag as an unknown option, which under set -e
# would end the install: so it is passed only where the help lists it. The arguments are
# the command that runs openclaw (the host's, or the sandbox's through nemoclaw exec).
plugin_consent_flag() {
  if [ "$DRY_RUN" = 1 ]; then printf -- '--accept-capabilities\n'; return 0; fi   # as on the pinned release
  # Read whole, then matched: grep -q on a pipe would stop at the first match, and under
  # pipefail the help's SIGPIPE would read as "not there".
  local help; help="$(timeout 60 "$@" plugins install --help </dev/null 2>/dev/null || true)"
  case "$help" in *--accept-capabilities*) printf -- '--accept-capabilities\n' ;; esac
}

# user_manager — the run user's systemd manager, which the gateway (a user unit) and every
# systemctl --user below need. Linger first: without it the user manager runs only while
# the user is logged in, so a headless box would reboot into no gateway and no front door,
# and enabling it starts the manager now. Then XDG_RUNTIME_DIR, which is how systemctl --user
# (and `openclaw gateway install`, which calls it) finds that manager: a run with no login
# session has none -- factory-firstboot is a system unit with User= and no PAM session --
# and there they fail ("systemctl --user unavailable"), stopping the run before the
# gateway is installed (#479). A run as root for another user (TEAPORT_USER) talks to
# root's own manager, as before.
USER_MANAGER_WAIT_SECS=30
user_manager() {
  if ! contains '=yes' "$(loginctl show-user "$RUN_USER" --property=Linger 2>/dev/null || true)"; then
    log "enabling systemd linger for $RUN_USER (user gateway must survive reboot)"
    SUDO loginctl enable-linger "$RUN_USER"
  fi
  [ "$DRY_RUN" != 1 ] || return 0
  local uid dir i=0; uid="$(id -u "$RUN_USER")"
  [ "$(id -u)" = "$uid" ] || return 0
  dir="/run/user/$uid"
  # The manager's own socket: up a moment after linger starts user@$uid.service.
  while [ ! -S "$dir/systemd/private" ] && [ "$i" -lt $((USER_MANAGER_WAIT_SECS * 2)) ]; do
    sleep 0.5; i=$((i + 1))
  done
  [ -S "$dir/systemd/private" ] \
    || die "no systemd user manager for $RUN_USER after ${USER_MANAGER_WAIT_SECS} s ($dir/systemd/private): the OpenClaw gateway is a user unit (check: systemctl status user@$uid.service)"
  if [ -z "${XDG_RUNTIME_DIR:-}" ]; then
    export XDG_RUNTIME_DIR="$dir"
    log "  no login session: using $RUN_USER's user manager at $dir"
  fi
}

agent_openclaw() {
  resolve_gateway_token
  log "host OpenClaw — installing the plugin + wiring talk.realtime"
  user_manager
  # Loopback, not the docker bridge: OpenClaw runs on the host, beside the brain.
  local brain_ws="ws://127.0.0.1:${BRAIN_PORT}/talk"

  local tgz caps; tgz="$(plugin_tgz)"
  caps="$(plugin_consent_flag "$OPENCLAW")"
  # A running gateway applies most of what follows (the plugin, gateway.*, memory.search) by
  # restarting itself, a moment after each change, and the restart below would then land on
  # one of those mid startup (see below). So it is stopped for the changes, and started
  # once at the end; if the run stops on the way, the EXIT trap starts it again.
  local gw_stopped=""
  if [ "$DRY_RUN" = 1 ]; then
    printf '  [dry-run] systemctl --user stop openclaw-gateway.service (when running), for the changes below\n'
  elif case "$(systemctl --user show -p ActiveState --value openclaw-gateway.service 2>/dev/null || true)" in
         active|activating|reloading|deactivating) true ;; *) false ;; esac; then
    # activating too: a gateway on its way up, or waiting to restart after a crash; and
    # deactivating, one mid restart.
    if systemctl --user stop openclaw-gateway.service; then
      gw_stopped=1
      trap "systemctl --user start openclaw-gateway.service || true; $(exit_trap_base)" EXIT
    else
      warn "could not stop the OpenClaw gateway: it may restart itself while it is set up"
    fi
  fi
  if [ -n "$tgz" ]; then
    run "$OPENCLAW" plugins install "$tgz" --force ${caps:+"$caps"}
  else
    run "$OPENCLAW" plugins install "$PLUGIN_NPM_SPEC" --pin ${caps:+"$caps"}
  fi
  run "$OPENCLAW" plugins enable teaport-realtime ${caps:+"$caps"}

  # The gateway's token and the Talk token: files, with references to them (#544). The
  # Talk token's only with this checkout's plugin, which reads it there.
  openclaw_token_refs "$([ -n "$tgz" ] && echo local || echo npm)"
  if [ "$DRY_RUN" = 1 ]; then
    printf '  [dry-run] openclaw config patch: talk.realtime provider=teaport brain=agent-consult url=%s (+token, a file reference)\n' "$brain_ws"
    printf '  [dry-run] openclaw config patch: plugins.device-pair enabled=true publicUrl=wss://%s (phone pairing)\n' "$FRONTDOOR_HOST"
    printf '  [dry-run] openclaw config patch: plugins.teaport-realtime hooks.allowConversationAccess=true (docs hint)\n'
    printf '  [dry-run] openclaw config patch: gateway.port=%s trustedProxies=[127.0.0.1, ::1] (Caddy front door)\n' "$GATEWAY_PORT"
    printf '  [dry-run] openclaw config patch: gateway.http.endpoints.chatCompletions.enabled=true (warm-lane consult; ships off)\n'
  else
    local patch; patch="$(mktemp)"
    write_talk_patch "$patch" "$brain_ws" "$TALK_TOKEN_FIELDS"
    "$OPENCLAW" config patch --file "$patch"
    # phase_frontdoor puts Caddy in front of the gateway on the same host. Caddy injects
    # X-Forwarded-* headers, and the gateway refuses to treat a forwarded connection as local
    # unless the proxy is trusted — logging "Proxy headers detected from untrusted address" on
    # every browser hit. Loopback entries are valid here precisely for same-host reverse
    # proxies. This does not weaken auth: gateway.auth.mode stays as configured.
    # gateway.port must be pinned too: Caddy proxies to 127.0.0.1:$GATEWAY_PORT and brain.env
    # points OPENCLAW_GATEWAY_URL at the same port, but nothing else tells a host OpenClaw to
    # LISTEN there — its own default (and any TEAPORT_GATEWAY_PORT override) would otherwise
    # leave Caddy proxying to a dead port that phase_verify never checks.
    # http.endpoints.chatCompletions.enabled: turn on the warm-lane consult endpoint the brain
    # prefers for openclaw_agent_consult (openclaw_client._completions_consult -> POST /v1/chat/completions).
    # It is a STOCK endpoint but ships DISABLED ("default: false"), so without this every consult
    # 404s the fast lane and falls back to the ~25s cold `openclaw agent --local` spawn (which then
    # tends to blow the 45s budget and fail silently). config patch deep-merges, so this only adds
    # the key. (Bare OpenClaw needs nothing more; the NemoClaw sandbox additionally needs the
    # 1e72408 dial-back patch for CHANNEL actions — a sandbox-image concern, see agent_nemoclaw.)
    cat > "$patch" <<JSON
{ "gateway": {
    "port": $GATEWAY_PORT,
    "trustedProxies": ["127.0.0.1", "::1"],
    "http": { "endpoints": { "chatCompletions": { "enabled": true } } }
} }
JSON
    "$OPENCLAW" config patch --file "$patch"
    rm -f "$patch"
    # The agent's default model: onboarding ran --auth-choice skip, so OpenClaw falls back
    # to its built-in openai/gpt-6-astra, which has no credentials on a teaport box: every
    # agent consult 401s the warm lane (bench 2026-12-04). The keyed route is OpenRouter,
    # the brain's shared profile, so the agent gets its own OpenRouter model there
    # ($AGENT_MODEL, not the brain's LLM_MODEL: the voice and the agent are chosen apart).
    # Only while OpenClaw has no default of its own: one the owner chose stays, unless
    # TEAPORT_AGENT_MODEL says otherwise. Other endpoints are left to the owner (no guess at
    # OpenClaw's form for them). OpenClaw names a model provider-first, hence openrouter/.
    # `config get --json` of an unset key exits 1 and prints an error object on stdout
    # (OpenClaw 2026.10.5), so its output counts only when it succeeds; a set one prints
    # {"primary": "<provider>/<model>", ...}. The built-in default written out by hand is
    # still the unkeyed route, so it counts as none.
    local cur primary
    if llm_is_openrouter "${LLM_BASE_URL:-}"; then
      cur="$("$OPENCLAW" config get agents.defaults.model --json 2>/dev/null)" || cur=""
      cur="$(printf '%s' "$cur" | tr -d '[:space:]')"
      case "$cur" in
        \"*\") primary="${cur#\"}"; primary="${primary%\"}" ;;
        *) primary="$(printf '%s' "$cur" | sed -n 's/.*"primary":"\([^"]*\)".*/\1/p')" ;;
      esac
      case "$primary" in openai/gpt-6-astra|gpt-6-astra) primary="" ;; esac
      if [ -z "$primary" ] || [ -n "${TEAPORT_AGENT_MODEL:-}" ]; then
        run "$OPENCLAW" models set "openrouter/$AGENT_MODEL"
      else
        log "the agent keeps its default model ($primary); TEAPORT_AGENT_MODEL=<model> sets another"
      fi
    fi
  fi
  add_docs_to_openclaw_wiki
  openclaw_memory_embeddings
  openclaw_web_search
  if [ "$DRY_RUN" != 1 ]; then
    # After the last write that keeps a token or key as text (the talk patch, memory search's).
    local copies; copies="$(openclaw_token_copies "$RUN_HOME/.openclaw/openclaw.json" 2>/dev/null)" || copies=""
    case "$copies" in
      ""|0) ;;
      *) log "  OpenClaw's copies of openclaw.json: $copies had a token or key in plain text, now its reference" ;;
    esac
    # And from the gateway's unit, while the gateway is stopped, before its one start.
    openclaw_unit_token
  fi

  # `openclaw gateway install` installs AND starts the unit. Calling `gateway start` after
  # it restarts the service, killing that first process mid startup-migration and orphaning
  # a ~5 minute lease in ~/.openclaw/state/openclaw.sqlite — which crash-loops the gateway
  # until the lease expires. So: install when the unit is absent, restart when it is there.
  if [ "$DRY_RUN" = 1 ]; then
    printf '  [dry-run] openclaw gateway install (unit absent) or gateway restart (unit present)\n'
    printf '  [dry-run] gateway unit: --max-old-space-size=%s (cap_openclaw_heap)\n' "$OPENCLAW_HEAP_MIB"
  elif systemctl --user cat openclaw-gateway.service >/dev/null 2>&1; then
    cap_openclaw_heap || true
    if [ -n "$gw_stopped" ]; then
      # OpenClaw's own start, not systemctl's: it repairs a unit whose --port or program no
      # longer matches the config (gateway.port was just set) and waits for it to be up. It
      # fails both when the gateway is slower than that wait (45 s; started, so it is said and
      # the install goes on) and when it refuses before starting anything (a state dir of
      # its own, a config it finds invalid): then systemd starts the unit as it is, as the
      # EXIT trap would, and phase_verify checks the gateway's port.
      if ! "$OPENCLAW" gateway start; then
        case "$(systemctl --user show -p ActiveState --value openclaw-gateway.service 2>/dev/null || true)" in
          active|activating) ;;
          *) systemctl --user start openclaw-gateway.service || true ;;
        esac
        warn "openclaw gateway start failed (it did not start or report ready): check it with openclaw gateway status --deep"
      fi
      trap "$(exit_trap_base)" EXIT
    else
      "$OPENCLAW" gateway restart
    fi
  else
    "$OPENCLAW" gateway install
    # Not restarted for it: see above. The limit takes effect at its next start.
    cap_openclaw_heap && log "  ... from the gateway's next start (a reboot or the next install)" || true
  fi

  log "host OpenClaw wired — verify with: openclaw gateway status"
}

# --- NemoClaw sandbox --------------------------------------------------------
agent_nemoclaw() {
  resolve_nemoclaw; resolve_gateway_token
  log "NemoClaw sandbox '$SANDBOX' — installing the plugin + wiring talk.realtime"
  local brain_ws="ws://$BRAIN_BRIDGE_ADDR:${BRAIN_PORT}/talk"   # sandbox -> host brain over the docker bridge

  # 1. Plugin into the sandbox. Published -> npm spec; otherwise npm-pack a tgz (honors the
  #    files allowlist), upload it, and `openclaw plugins install <tgz>` copies it into
  #    .openclaw/extensions/ — the pack itself is shared with the host path (plugin_tgz).
  local tgz caps; tgz="$(plugin_tgz)"
  caps="$(plugin_consent_flag "$NEMOCLAW" "$SANDBOX" exec --no-tty -- openclaw)"   # see plugin_consent_flag
  if [ -n "$tgz" ]; then
    run "$NEMOCLAW" "$SANDBOX" upload "$tgz" "$tgz"
    run "$NEMOCLAW" "$SANDBOX" exec --no-tty -- openclaw plugins install "$tgz" --force ${caps:+"$caps"}
  else
    run "$NEMOCLAW" "$SANDBOX" exec --no-tty -- openclaw plugins install "$PLUGIN_NPM_SPEC" --pin ${caps:+"$caps"}
  fi
  run "$NEMOCLAW" "$SANDBOX" exec --no-tty -- openclaw plugins enable teaport-realtime ${caps:+"$caps"}

  # 2. talk.realtime + device-pair — one validated merge (openclaw config patch). The token
  #    matches brain.env. Caddy fronts the *sandbox's* gateway through the same host port, so
  #    the pairing URL is the host front door, exactly as on the host-OpenClaw path.
  if [ "$DRY_RUN" = 1 ]; then
    printf '  [dry-run] openclaw config patch: talk.realtime provider=teaport brain=agent-consult url=%s (+token)\n' "$brain_ws"
    printf '  [dry-run] openclaw config patch: plugins.device-pair enabled=true publicUrl=wss://%s (phone pairing)\n' "$FRONTDOOR_HOST"
    printf '  [dry-run] openclaw config patch: plugins.teaport-realtime hooks.allowConversationAccess=true (docs hint)\n'
    printf '  [dry-run] openclaw config patch: gateway.trustedProxies=[127.0.0.1, ::1, 172.18.0.1] (Caddy front door)\n'
    printf '  [dry-run] openclaw config patch: gateway.http.endpoints.chatCompletions.enabled=true (warm-lane consult; ships off)\n'
  else
    local patch; patch="$(mktemp)"
    write_talk_patch "$patch" "$brain_ws"
    "$NEMOCLAW" "$SANDBOX" upload "$patch" /tmp/teaport-talk.json
    "$NEMOCLAW" "$SANDBOX" exec --no-tty -- openclaw config patch --file /tmp/teaport-talk.json
    # Same reason as the host path: Caddy injects X-Forwarded-* into the proxied hop, and an
    # untrusted proxy gets every phone/browser hit refused as non-local — device-pair through
    # the front door needs this HERE too, not just on the host. The hop reaches the sandbox
    # gateway either from its own loopback (an in-sandbox forward) or from the docker-bridge
    # host address (the same 172.18.0.1 the brain URL uses) — trust both; the forward is
    # host-loopback-bound, so this adds no reachability an attacker didn't already have.
    # Also enable the warm-lane consult endpoint (POST /v1/chat/completions) the brain prefers
    # for openclaw_agent_consult — a stock endpoint that ships DISABLED ("default: false"). NOTE: inside the
    # sandbox this makes NON-channel consults fast, but a warm-lane turn that drives a CHANNEL
    # action still needs the openshell-dialback-locality patch (NemoClaw 1e72408) to escape the
    # device-pairing dial-back loop; without it the brain falls back to `openclaw agent --local`
    # (which loads channel plugins in-process) for those. Enabling the flag is still strictly
    # better than leaving every consult 404 the fast lane.
    cat > "$patch" <<'JSON'
{ "gateway": {
    "trustedProxies": ["127.0.0.1", "::1", "172.18.0.1"],
    "http": { "endpoints": { "chatCompletions": { "enabled": true } } }
} }
JSON
    "$NEMOCLAW" "$SANDBOX" upload "$patch" /tmp/teaport-proxies.json
    "$NEMOCLAW" "$SANDBOX" exec --no-tty -- openclaw config patch --file /tmp/teaport-proxies.json
    rm -f "$patch"
  fi

  # 3. Reload the sandbox gateway + snapshot the wired state.
  run "$NEMOCLAW" "$SANDBOX" gateway restart
  run "$NEMOCLAW" "$SANDBOX" snapshot create --name teaport-installed
  # NemoClaw egress-locks the sandbox by default; the brain is on the host docker bridge
  # (172.18.0.1), reachable without an egress exception. Verify with: nemoclaw $SANDBOX doctor.
  log "sandbox wired — verify with: $NEMOCLAW $SANDBOX doctor"
}

# LLM config gathered by phase_credentials, consumed by phase_services (brain.env).
# LLM_URL_SEED / LLM_MODEL_SEED are "?" when the operator gave no endpoint / model (no env
# var, no prompt answer) and the value is only the default: written as a write_env seed,
# so a repair keeps whatever the config page set rather than snapping back to the default.
# An explicit answer is written plain, and wins.
LLM_BASE_URL=""; LLM_MODEL=""; LLM_URL_SEED="?"; LLM_MODEL_SEED="?"
# The endpoint a box gets when nobody names one: OpenRouter, which the appliance runs and
# the brain's account features expect (first-run sign-in, the shared OpenClaw key and the
# credit checks all test ai_account.is_openrouter).
LLM_DEFAULT_URL="https://openrouter.ai/api/v1"
# llm_is_openrouter <url> — true when <url> is OpenRouter. The host test is
# ai_account.is_openrouter's (urlsplit's hostname): openrouter.ai or a subdomain of it; no
# scheme, no host; userinfo, port, query and fragment dropped.
llm_is_openrouter() {
  local host=""
  case "$1" in *://*) host="${1#*://}" ;; esac
  host="${host%%[/?#]*}"; host="${host##*@}"; host="${host%%:*}"; host="${host,,}"
  case "$host" in openrouter.ai|*.openrouter.ai) return 0 ;; esac
  return 1
}
# llm_default_model <url> — the model name to offer for <url>: OpenRouter names a model
# with its maker (openai/gpt-oss-120b) and rejects the bare name that Groq and Cerebras
# take.
llm_default_model() {
  if llm_is_openrouter "$1"; then printf 'openai/gpt-oss-120b\n'; else printf 'gpt-oss-120b\n'; fi
}
# Who serves gpt-oss-120b on OpenRouter (the user's decision, 2026-12-06): BaseTen first, then
# Groq, then OpenRouter's own pick among the rest; never Cerebras (#384: mid-reply breakdowns
# after a tool call). Measured from a box (2026-12-06): with an order, "sort": "latency" changes
# nothing, neither within the list nor after it, so there is none. Slugs, as OpenRouter's
# provider routing takes them.
LLM_ROUTING_GPT_OSS='{"provider":{"order":["baseten","groq"],"allow_fallbacks":true,"ignore":["cerebras"]}}'
# llm_routing_seed — the LLM_EXTRA_BODY seed for brain.env: the routing above for
# openai/gpt-oss-120b on OpenRouter, as a write_env seed (?), so a value the owner set, or
# took out by setting it empty, stays; nothing for any other endpoint or model.
llm_routing_seed() {
  if llm_is_openrouter "$LLM_BASE_URL" && [ "$LLM_MODEL" = openai/gpt-oss-120b ]; then
    printf '?LLM_EXTRA_BODY=%s\n' "$LLM_ROUTING_GPT_OSS"
  fi
}
phase_credentials() {
  log "credentials -> $SECRETS (secrets never baked into units)"
  run mkdir -p "$SECRETS"; run chmod 700 "$SECRETS"
  # Bring-your-own OpenAI-compatible LLM (item-2 model): endpoint + key + model.
  LLM_BASE_URL="${TEAPORT_LLM_BASE_URL:-}"; LLM_MODEL="${TEAPORT_LLM_MODEL:-}"
  [ -n "$LLM_BASE_URL" ] && LLM_URL_SEED=""
  [ -n "$LLM_MODEL" ] && LLM_MODEL_SEED=""
  local key="${TEAPORT_LLM_API_KEY:-}" m=""
  # A repair offers what brain.env already holds (a seed keeps it), and a fresh install
  # the defaults. A model goes with its provider: an endpoint named without a model keeps
  # brain.env's model while llm_default_model gives both endpoints the same name (the
  # same provider, however the URL is written), and otherwise gets the new one's, written
  # plain (a repair moving to OpenRouter would keep a bare name OpenRouter rejects).
  # A dry run reads brain.env only when it can without sudo, as write_env does.
  local had_env="" had_url had_model
  if [ "$DRY_RUN" != 1 ] || [ -r "$ETC/brain.env" ]; then
    had_env="$(read_env_file "$ETC/brain.env" --lenient)"
  fi
  had_url="$(printf '%s\n' "$had_env" | tr -d '\r' | sed -n 's/^LLM_BASE_URL=//p' | tail -n 1)"
  had_model="$(printf '%s\n' "$had_env" | tr -d '\r' | sed -n 's/^LLM_MODEL=//p' | tail -n 1)"
  had_url="${had_url#[\"\']}"; had_url="${had_url%[\"\']}"
  had_model="${had_model#[\"\']}"; had_model="${had_model%[\"\']}"
  local url_default="${had_url:-$LLM_DEFAULT_URL}"
  if [ -z "$LLM_BASE_URL" ] && [ -t 0 ] && [ "$DRY_RUN" != 1 ]; then
    read -r -p "LLM base URL (OpenAI-compatible) [$url_default]: " LLM_BASE_URL
    [ -n "$LLM_BASE_URL" ] && LLM_URL_SEED=""
    if [ -z "$LLM_MODEL" ]; then
      m="$(llm_default_model "${LLM_BASE_URL:-$url_default}")"
      if [ -n "$had_model" ] && [ -n "$had_url" ] &&
         [ "$m" = "$(llm_default_model "$had_url")" ]; then m="$had_model"; fi
      read -r -p "LLM model [$m]: " LLM_MODEL
      [ -n "$LLM_MODEL" ] && LLM_MODEL_SEED=""
    fi
    read -r -s -p 'LLM API key: ' key; echo
  fi
  [ -z "$LLM_BASE_URL" ] && LLM_BASE_URL="$url_default"   # nobody named one: kept, or the default
  if [ -z "$LLM_MODEL" ]; then
    LLM_MODEL="$(llm_default_model "$LLM_BASE_URL")"
    if [ -n "$had_model" ] && [ -n "$had_url" ] &&
       [ "$LLM_MODEL" = "$(llm_default_model "$had_url")" ]; then
      LLM_MODEL="$had_model"                                   # the same provider: its model stays
    elif [ -n "$had_url" ]; then
      LLM_MODEL_SEED=""                                        # a new provider: its model, plain
    fi
  fi
  if [ -n "$key" ]; then
    if [ "$DRY_RUN" = 1 ]; then printf '  [dry-run] write %s/llm_key (mode 600)\n' "$SECRETS";
    else printf '%s' "$key" > "$SECRETS/llm_key"; chmod 600 "$SECRETS/llm_key"; fi
  else
    warn "no LLM API key given — set LLM_API_KEY or write $SECRETS/llm_key before starting the brain"
  fi
}

# Ports + tunables (observed on the reference appliance).
BRAIN_PORT="${TEAPORT_BRAIN_PORT:-7861}"
ENGINE_PORT="${TEAPORT_ENGINE_PORT:-8000}"
GATEWAY_PORT="${TEAPORT_GATEWAY_PORT:-18789}"     # OpenClaw gateway (sandbox -> host forward)
OPENCLAW_HEAP_MIB="${TEAPORT_OPENCLAW_HEAP_MIB:-1536}"   # its JS heap limit (cap_openclaw_heap)
# Checked here, before anything is installed: a value node refuses ("2G") would crash-loop
# the gateway, and found at the agent phase it would stop the install halfway.
[[ $OPENCLAW_HEAP_MIB =~ ^[1-9][0-9]*$ ]] || die "TEAPORT_OPENCLAW_HEAP_MIB must be a whole number of MiB, not '$OPENCLAW_HEAP_MIB'"
FRONTDOOR_HOST="${TEAPORT_HOST:-teaport.local}"   # mDNS name the browser opens over HTTPS (resolve_frontdoor)
SETTINGS_PORT="${TEAPORT_SETTINGS_PORT:-8443}"    # the owner's Settings, an origin of its own (#279)
[[ $SETTINGS_PORT =~ ^[1-9][0-9]{0,4}$ ]] && [ "$SETTINGS_PORT" -le 65535 ] && [ "$SETTINGS_PORT" != 443 ] \
  || die "TEAPORT_SETTINGS_PORT must be a port number other than 443, not '$SETTINGS_PORT'"
# Where 'tls internal' keeps its CA. The Debian caddy package runs the daemon with
# HOME=/var/lib/caddy, so its data dir is the XDG default underneath that. Its leaf
# certificates are cached beside it, under certificates/local.
CADDY_PKI="${TEAPORT_CADDY_PKI:-/var/lib/caddy/.local/share/caddy/pki/authorities/local}"
CADDY_LEAVES="${CADDY_PKI%/pki/authorities/local}/certificates/local"
# The local CA's certificate lifetimes (write_caddyfile says why they are long).
LEAF_LIFETIME=365d INTERMEDIATE_LIFETIME=1095d
CADDYFILE=/etc/caddy/Caddyfile   # ours (write_caddyfile); resolve_frontdoor reads it back
HOSTS_FILE=/etc/hosts            # its 127.0.1.1 line names the box (set_box_hostname)
# The operator's own certificate for the front door (#249), in place of 'tls internal'.
# Unset on a re-run, the one the Caddyfile already serves stays (resolve_frontdoor); set
# but empty, the front door goes back to the box's own.
TLS_CERT="${TEAPORT_TLS_CERT:-}" TLS_KEY="${TEAPORT_TLS_KEY:-}"
if [ -n "$TLS_CERT$TLS_KEY" ] && { [ -z "$TLS_CERT" ] || [ -z "$TLS_KEY" ]; }; then
  die "TEAPORT_TLS_CERT and TEAPORT_TLS_KEY go together: set both, or neither"
fi
REGENERATE_CA="${TEAPORT_REGENERATE_CA:-0}"
# The name of the box's own certificate authority, as devices list it (resolve_frontdoor).
FRONTDOOR_CA_NAME=""
# sed_value <value> -- <value> for the replacement of a s#...#...# command, with \, # and &
# taken literally. render_unit checks first that each value is one line (a newline would add
# a line to the unit): a die in here would only end the command substitution.
sed_value() {
  local v="${1//\\/\\\\}"; v="${v//#/\\#}"; v="${v//&/\\&}"
  printf '%s' "$v"
}
render_unit() {  # render_unit <template.in> <dest-name>
  local tpl="$HERE/systemd/$1" out="$2"
  [ -f "$tpl" ] || die "missing unit template: $tpl"
  local nemoclaw_bin; nemoclaw_bin="$(command -v nemoclaw || echo /usr/local/bin/nemoclaw)"
  # Absolute node path for the bridge unit's ExecStart — systemd services get a minimal PATH
  # and node may live outside it (nvm/NodeSource), so resolve it at render time like @NEMOCLAW@.
  local node_bin; node_bin="$(command -v node || echo /usr/bin/node)"
  # SIP telephony unit substitutions (opt-in — see phase_sip). The GPL gateway binary lives
  # in its own repo/build tree (NOT $PREFIX); @SIP_CONF@ is the credentials .conf the CLI
  # (`teaport sip configure`) writes into the secrets dir and both SIP units gate on
  # (ConditionPathExists); @SIP_UDS@ is the AF_UNIX socket the gateway and brain meet on.
  local sip_gateway="${TEAPORT_SIP_GATEWAY:-$RUN_HOME/teaport-sip/build/teaport-sip}"
  local sip_conf="$SECRETS/teaport-sip.conf"
  local sip_uds="${TEAPORT_SIP_UDS:-/run/teaport/teaport-sip.sock}"
  # Each value is one line, escaped for sed's replacement (\, # and &): some come from the
  # run user's home (the sandbox, the gateway path), and root writes the unit.
  local v
  for v in "$RUN_USER" "$PREFIX" "$ETC" "$nemoclaw_bin" "$SANDBOX" "$node_bin" "$sip_gateway" "$sip_conf" "$sip_uds"; do
    case "$v" in *$'\n'*|*$'\r'*) die "a value for $out spans lines: $(printf '%q' "$v")" ;; esac
  done
  local body; body="$(sed -e "s#@USER@#$(sed_value "$RUN_USER")#g" -e "s#@PREFIX@#$(sed_value "$PREFIX")#g" \
                          -e "s#@ETC@#$(sed_value "$ETC")#g" \
                          -e "s#@NEMOCLAW@#$(sed_value "$nemoclaw_bin")#g" -e "s#@SANDBOX@#$(sed_value "$SANDBOX")#g" \
                          -e "s#@NODE@#$(sed_value "$node_bin")#g" \
                          -e "s#@SIP_GATEWAY@#$(sed_value "$sip_gateway")#g" -e "s#@SIP_CONF@#$(sed_value "$sip_conf")#g" \
                          -e "s#@SIP_UDS@#$(sed_value "$sip_uds")#g" "$tpl")"
  # Through write_root, so the unit is root's and 0644 whatever sudo's umask (#199). systemd
  # reads a 0600 unit as root all the same, but `systemctl cat` reads it as whoever runs it,
  # and that is how the CLI (installed) and --only brain tell an installed unit from none.
  # A unit masked here (a link to /dev/null) stays masked: install would replace the link with
  # the unit, where tee wrote through it into /dev/null and kept the operator's mask.
  if [ "$(readlink "/etc/systemd/system/$out" 2>/dev/null)" = /dev/null ]; then
    warn "$out is masked on this machine; left masked (systemctl unmask $out, then re-run, to install it)"
  elif [ "$DRY_RUN" = 1 ]; then printf '  [dry-run] render %s -> /etc/systemd/system/%s\n' "$1" "$out";
  else write_root "/etc/systemd/system/$out" "$body"; fi
}
write_env() {  # write_env <path> <lines...>  (SUDO, mode 640)
  # Keys passed here are OURS: rewritten every run so a repair restores them. Everything
  # else already in the file is an operator edit and is carried forward. Re-running the
  # installer is the documented repair action (README, FAQ, Troubleshooting all say so), and
  # a plain overwrite silently deleted hand-tuned settings — LLM_EXTRA_BODY provider routing,
  # TTS_SEAM_KEEP_*, ENDPOINT_STOP_SECS/SMARTTURN_COMPLETE_THRESHOLD. The box came back
  # "installed fine" and quietly sounded different, with nothing in the output saying why.
  # Comments and blank lines are not preserved: the file is generated, and re-emitting a
  # user's comment against a value we may have just changed would be worse than dropping it.
  #
  # A line given as `?KEY=value` is a SEED: written on a first install, but an existing
  # KEY in the file wins over it on a repair. That is for the values the config page
  # (https://<box>:$SETTINGS_PORT/settings/config) lets the operator change and the installer merely
  # defaults — LLM_BASE_URL/LLM_MODEL when nobody answered the prompt or set the env var.
  # Without it the documented repair action put the box back on the installer's default endpoint
  # with nothing in the page saying why. An explicit answer is passed plain, and wins.
  local path="$1"; shift
  local keep=() ours=() overwritten=() managed=" " existing_keys=" " line
  # The read must not silently degrade to a clobber. The rewrite below is privileged (SUDO
  # tee), so when the plain read fails, read privileged too (read_env_file) — and stop if
  # even that fails. A dry run does not sudo: it says what a real run would read.
  local existing=""
  if [ -e "$path" ] && [ ! -r "$path" ] && [ "$DRY_RUN" = 1 ]; then
    warn "$path is not readable by $(id -un) — a real run reads it with sudo to preserve operator settings"
  elif [ -e "$path" ]; then
    existing="$(read_env_file "$path")" || die "cannot read $path — refusing to overwrite it blind and lose operator settings"
  fi
  # `|| [ -n "$line" ]`: without it, read's non-zero at EOF drops a final line that lacks a
  # trailing newline — silently deleting that operator setting.
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in ''|'#'*) ;; *=*) existing_keys="$existing_keys${line%%=*} " ;; esac
  done <<< "$existing"
  # Which of our lines are written this run: every plain one, and a seed whose key the
  # file does not already hold. A seed that IS in the file drops out here, so the loop
  # below carries the file's line the way it carries any operator setting.
  for line in "$@"; do
    case "$line" in
      '?'*) line="${line#?}"; case "$existing_keys" in *" ${line%%=*} "*) continue ;; esac ;;
      *)
        # A plain key is OURS unconditionally (see the function header) — but if the file
        # already held a DIFFERENT value for it, that was an operator or config-page
        # setting, and overwriting it without a word is the "silently reverted my change"
        # bug reports look like. grep the old value and, if it differs, name the key below.
        # `|| true`: under `set -o pipefail` a key the file does not hold makes grep exit 1,
        # and `set -e` then kills the script inside this assignment with no message at all
        # — which is every key on a FIRST install (the file is empty), so the installer
        # died at "systemd units + env files" on any fresh box (and in CI's dry-run).
        local _k="${line%%=*}" _old
        _old="$(printf '%s\n' "$existing" | grep -E "^${_k}=" | tail -1 || true)"
        if [ -n "$_old" ] && [ "$_old" != "$line" ]; then overwritten+=("$_k"); fi
        ;;
    esac
    ours+=("$line"); managed="$managed${line%%=*} "
  done
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in
      ''|'#'*) continue ;;
      *=*) case "$managed" in *" ${line%%=*} "*) ;; *) keep+=("$line") ;; esac ;;
    esac
  done <<< "$existing"
  # NB: `[ cond ] && cmd` as a statement returns non-zero when cond is false, which under
  # `set -e` aborts the installer on a first install (empty keep array). Use if-blocks.
  if [ "$DRY_RUN" = 1 ]; then
    # --dry-run output is the transcript operators paste into bug reports and CI logs (see
    # usage_footer) — show secret-bearing managed keys and preserved operator lines by NAME
    # only, never the value.
    printf '  [dry-run] write %s:\n' "$path"
    for line in "${ours[@]}"; do
      case "${line%%=*}" in
        *TOKEN|*KEY|*SECRET|*PASSWORD) printf '    %s=<redacted>\n' "${line%%=*}" ;;
        *) printf '    %s\n' "$line" ;;
      esac
    done
    if [ ${#keep[@]} -gt 0 ]; then printf '    %s=…   (preserved operator setting)\n' "${keep[@]%%=*}"; fi
    if [ ${#overwritten[@]} -gt 0 ]; then printf '    %s=…   (changing a previously-set value)\n' "${overwritten[@]}"; fi
    return
  fi
  # Name the carried keys: a preserved-but-broken operator setting is invisible otherwise,
  # and "repair ran fine" + a box that still misbehaves points here.
  if [ ${#keep[@]} -gt 0 ]; then log "preserving ${#keep[@]} operator setting(s) in $path: ${keep[*]%%=*}"; fi
  # Same for a plain (non-seed) key that already held a DIFFERENT value: that value came
  # from an operator edit or the config page, and changing it out from under them without
  # saying so is exactly the "repair silently reverted my setting" failure mode.
  if [ ${#overwritten[@]} -gt 0 ]; then warn "changing ${#overwritten[@]} previously-set value(s) in $path: ${overwritten[*]}"; fi
  { printf '%s\n' "${ours[@]}"
    if [ ${#keep[@]} -gt 0 ]; then printf '%s\n' "${keep[@]}"; fi
  } | SUDO tee "$path" >/dev/null
  SUDO chmod 640 "$path"; SUDO chgrp "$RUN_USER" "$path" 2>/dev/null || true
}

# env_add_missing <path> <KEY=value...> — add to <path> the keys it does not have yet, with
# the values given, and leave everything already in it as it is: each key with its value,
# the comments, the order. --only engine's engine.env (#158), where write_env would not do:
# write_env rewrites every plain key it is given, so what is only an engine update would
# put an operator's KOKORO_RESERVE_FPT back to the installer's 8 or 12. Whether
# a full run should keep rewriting those values, and so who owns them, is #264; this path
# only fills gaps, so that a key a new engine release needs reaches a box without it.
# Read as write_env reads (privileged when the plain read fails; a file that cannot be read
# is not rewritten) and written as it writes (root:$RUN_USER 0640). Nothing to add: the
# file is not written. Sets ENV_ADDED to the number of keys added, and keeps the file as it
# was for env_put_back (engine_swap's rollback takes the keys back out).
ENV_ADDED=0 ENV_FILE="" ENV_BEFORE="" ENV_EXISTED=0
env_add_missing() {
  local path="$1"; shift
  local existing="" have=" " line key add=() kept=()
  ENV_ADDED=0
  if [ -e "$path" ] && [ ! -r "$path" ] && [ "$DRY_RUN" = 1 ]; then
    warn "$path is not readable by $(id -un) — a real run reads it with sudo to see which keys it has"
  elif [ -e "$path" ]; then
    existing="$(read_env_file "$path")" || die "cannot read $path — refusing to rewrite it blind and lose operator settings"
  fi
  # The keys the file sets, as systemd reads them: blank lines and #/; comments skipped,
  # whitespace around a key ignored. A key missed here would be appended again, and the
  # last assignment wins, so a miss would override the operator's value: the one failure
  # this function exists to rule out. `|| [ -n "$line" ]`: a last line without a newline.
  while IFS= read -r line || [ -n "$line" ]; do
    line="${line#"${line%%[![:space:]]*}"}"
    case "$line" in
      ''|'#'*|';'*) ;;
      *=*) key="${line%%=*}"; key="${key%"${key##*[![:space:]]}"}"; have="$have$key " ;;
    esac
  done <<< "$existing"
  for line in "$@"; do
    case "$have" in *" ${line%%=*} "*) kept+=("${line%%=*}") ;; *) add+=("$line") ;; esac
  done
  if [ ${#add[@]} = 0 ]; then log "$path has every key already — left as it is"; return 0; fi
  ENV_ADDED=${#add[@]}
  if [ "$DRY_RUN" = 1 ]; then
    # By name only for a secret-bearing key, as write_env's dry run shows them.
    printf '  [dry-run] add to %s the keys it lacks:\n' "$path"
    for line in "${add[@]}"; do
      case "${line%%=*}" in
        *TOKEN|*KEY|*SECRET|*PASSWORD) printf '    %s=<redacted>\n' "${line%%=*}" ;;
        *) printf '    %s\n' "$line" ;;
      esac
    done
    if [ ${#kept[@]} -gt 0 ]; then printf '    %s=…   (kept as it is)\n' "${kept[@]}"; fi
    return 0
  fi
  log "adding ${#add[@]} key(s) $path lacks: ${add[*]%%=*}"
  ENV_FILE="$path" ENV_BEFORE="$existing" ENV_EXISTED=0
  if [ -e "$path" ]; then ENV_EXISTED=1; fi
  { if [ -n "$existing" ]; then printf '%s\n' "$existing"; fi
    printf '%s\n' "${add[@]}"
  } | SUDO tee "$path" >/dev/null
  SUDO chmod 640 "$path"; SUDO chgrp "$RUN_USER" "$path" 2>/dev/null || true
}

# env_put_back — undo env_add_missing's last write: the file as it was, or no file.
env_put_back() {
  [ "$ENV_ADDED" != 0 ] && [ -n "$ENV_FILE" ] || return 0
  if [ "$ENV_EXISTED" = 1 ]; then
    { if [ -n "$ENV_BEFORE" ]; then printf '%s\n' "$ENV_BEFORE"; fi; } | SUDO tee "$ENV_FILE" >/dev/null
  else
    SUDO rm -f "$ENV_FILE"
  fi
  ENV_ADDED=0
}

# engine_env_lines — the installer's engine.env keys and values, as ENGINE_ENV: what
# phase_services writes on every run, and what --only engine adds when engine.env lacks one.
ENGINE_ENV=()
engine_env_lines() {
  # KOKORO_RESERVE_FPT: 8 when an agent coexists (RAM shared), 12 voice-only. The code
  # default (50) OOMs an 8GB box — the installer must always set it.
  # Any agent counts, not just a NemoClaw sandbox: a host OpenClaw gateway is resident too,
  # so reserving the voice-only amount alongside it is the direction that OOMs.
  # 8 is what the appliance (8 GB Orin Nano, host OpenClaw gateway resident) runs, by the
  # owner's choice (#158). The installer wrote 6 here before, the first release's sandbox
  # figure, so each full install put the box back on 6 and it was restored to 8 by hand
  # (2026-10-15, 10-31, 11-01; #264). #167's survey of the box's RAM (2026-10-14, while
  # it ran 8 per #158) found nothing leaking: the engine holds ~4.3 GB of GPU buffers that
  # never swap, leaving ~3.2 GB for everything else, kernel included. #167 also capped the
  # gateway's JS heap at 1536 MiB (cap_openclaw_heap; it used ~380 MB, ~1 GB RSS) instead
  # of OpenClaw's half of RAM (3773 MiB), and put the voice path last for the OOM killer
  # (OOMScoreAdjust=-500 in its units). The heap cap is the host gateway's; a NemoClaw
  # sandbox is an agent too and gets 8 the same way.
  local fpt=12; [ -n "$AGENT_MODE" ] && fpt=8
  # VOX_REQUIRE_DICT_G2P: refuse to serve if the en-us G2P dict failed to load
  # rather than silently fall back to espeak-only prosody (see phase_engine).
  # Engine 1.3 ignores it; from 1.5 it turns a degraded box into a loud restart
  # loop that `teaport doctor` / journalctl names.
  # ENGINE_DELAY 480: the appliance's value since 2026-09-30 and the one engine 1.5 is
  # validated at (its batched decode is bit-identical to the unbatched one only there;
  # at 240 it scored a point worse, and --reprime's measurements are all at 480).
  # VOX_REQUIRE_WATERMARK: refuse to serve if the AI watermark is not loaded (its weights
  # missing, or VOX_TTS_WATERMARK=0) rather than speak unmarked (see phase_engine). Engines
  # before 1.7 ignore it.
  ENGINE_ENV=("KOKORO_RESERVE_FPT=$fpt" "ENGINE_PORT=$ENGINE_PORT" "ENGINE_DELAY=480" "TTS_CTX=192"
              "VOX_REQUIRE_DICT_G2P=1" "VOX_REQUIRE_WATERMARK=1")
  # VOX_LICENSE_MODE only when TEAPORT_LICENSE_MODE asks for it, and only as off, warn or on
  # (checked when the arguments are read): the engine fails closed (on) on any other value.
  # Unset, engine.env keeps whatever it holds (teaport doctor checks it).
  if [ -n "${LICENSE_MODE:-}" ]; then
    ENGINE_ENV+=("VOX_LICENSE_MODE=$LICENSE_MODE")
  fi
}

# box_id — four hex digits that tell boxes apart: the end of the Wi-Fi MAC, the same digits
# Wi-Fi setup names its network by (teaport-ab12, wifi_setup.setup_ssid), so a box goes by
# one name on its screen, on the network and in a phone's certificate list. A box with no
# Wi-Fi takes its first wired interface's.
box_id() {
  local net="${SYSFS_NET:-/sys/class/net}" d mac="" kind
  for kind in wireless device; do
    for d in "$net"/*; do
      if [ -z "$mac" ] && [ -e "$d/$kind" ] && [ -r "$d/address" ]; then
        mac="$(tr -cd '0-9a-fA-F' < "$d/address" | tr 'A-F' 'a-f')"
        case "$mac" in ''|000000000000) mac="" ;; esac
      fi
    done
  done
  if [ ${#mac} -ge 4 ]; then printf '%s\n' "${mac: -4}"; else printf '0000\n'; fi
}

# frontdoor_name_taken <host> — another machine already answers to <host> over mDNS: it
# resolves to an address that is not one of this box's own.
frontdoor_name_taken() {
  local addrs mine a
  addrs="$(timeout 5 getent ahostsv4 "$1" 2>/dev/null | awk '{print $1}' | sort -u || true)"
  mine=" $(hostname -I 2>/dev/null || true) 127.0.0.1 127.0.1.1 "
  for a in $addrs; do
    case "$mine" in *" $a "*) ;; *) return 0 ;; esac
  done
  return 1
}

# host_name_ok <name> -- a DNS host name: dot-separated labels of ASCII letters, digits and
# inner hyphens. The name goes into root's files (avahi-daemon.conf through sed, the
# Caddyfile, run by caddy, which holds the local CA's key); a saved one comes from
# brain.env, which the config page writes on the run user's behalf, so anything else in it
# could be a sed command or a Caddyfile line. LC_ALL=C: under a UTF-8 locale bash's [a-z]
# follows its collation and takes ø, é, ² and over a thousand more.
host_name_ok() {
  local LC_ALL=C
  [ "${#1}" -le 253 ] && [[ "$1" =~ ^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$ ]]
}

# resolve_frontdoor — settle the front door's name, its local CA's name, and the operator's
# certificate if one is given, before phase_agent hands the name to OpenClaw (publicUrl)
# and phase_services writes them into brain.env (#251, #249).
#
# The host: TEAPORT_HOST when set; otherwise the name an earlier run settled on (brain.env),
# since the phones that already trust or bookmark the box use it; otherwise teaport.local,
# unless another box already answers to that, when this one becomes teaport-<id>.local. A
# second box keeping teaport.local would have avahi rename it on the wire (teaport-2.local)
# while its QR links still said teaport.local, so a phone opened the other box's page.
#
# The CA name: the existing root's, read back from it (Caddy never renames a root), or
# "Teaport <id> Local Authority" for a root Caddy has yet to make. Devices list the root as
# "<name> - <year> ECC Root"; the pages tell people to look for <name>.
resolve_frontdoor() {
  local id; id="$(box_id)"
  # Host names are case-insensitive; avahi and the QR link get one spelling.
  FRONTDOOR_HOST="$(printf '%s' "$FRONTDOOR_HOST" | tr 'A-Z' 'a-z')"
  host_name_ok "$FRONTDOOR_HOST" || die "TEAPORT_HOST is not a host name: $(printf '%q' "$FRONTDOOR_HOST")"
  have openssl || die "openssl is needed to read the front door's certificates: sudo apt-get install openssl"
  # The operator's certificate is kept across re-runs the way the name is: a repair run
  # without TEAPORT_TLS_CERT must not quietly put every device back on an untrusted one.
  # The Caddyfile is ours, so its tls line is the record of what an earlier run was given.
  if [ -z "${TEAPORT_TLS_CERT+set}${TEAPORT_TLS_KEY+set}" ]; then
    local tl
    tl="$(sudo cat "$CADDYFILE" 2>/dev/null | sed -n 's/^    tls "\([^"]*\)" "\([^"]*\)"$/\1 \2/p' | head -1 || true)"
    if [ -n "$tl" ]; then
      TLS_CERT="${tl%% *}" TLS_KEY="${tl#* }"
      log "keeping the front door's certificate $TLS_CERT (TEAPORT_TLS_CERT= with no value goes back to the box's own)"
    fi
  fi
  if [ -z "${TEAPORT_HOST:-}" ]; then
    # Read as systemd and the brain read it: the factory writes the value single-quoted.
    local had; had="$(env_value "$(read_env_file "$ETC/brain.env" --lenient)" TEAPORT_FRONTDOOR_HOST)"
    had="$(printf '%s' "$had" | tr 'A-Z' 'a-z')"   # lowercased like TEAPORT_HOST above
    if [ -n "$had" ] && ! host_name_ok "$had"; then
      warn "ignoring TEAPORT_FRONTDOOR_HOST in $ETC/brain.env: not a host name ($(printf '%q' "$had"))"
      had=""
    fi
    if [ -n "$had" ]; then FRONTDOOR_HOST="$had"; fi
    # A .local name another machine answers to does not reach this box at all (avahi
    # renamed it on the wire), so keeping it only keeps phones on the other box: a saved
    # name too, such as two boxes installed before #251 that both wrote teaport.local.
    # Any other name is DNS, which may well resolve to an address not on this box (a
    # proxy, NAT): not ours to second-guess.
    if [ -z "$TLS_CERT" ] && [ "$FRONTDOOR_HOST" != "teaport-$id.local" ] \
       && [ "${FRONTDOOR_HOST%.local}" != "$FRONTDOOR_HOST" ] \
       && frontdoor_name_taken "$FRONTDOOR_HOST"; then
      log "another box already answers to $FRONTDOOR_HOST — this one is teaport-$id.local"
      FRONTDOOR_HOST="teaport-$id.local"
    fi
  fi
  # pairing.py's limit: https://<host>/p/<6 chars> in the screen's 53-byte QR code.
  if [ ${#FRONTDOOR_HOST} -gt 36 ]; then
    warn "front door name $FRONTDOOR_HOST is longer than 36 characters: its pairing link does not fit the QR code on the box's screen, so pairing a device by voice is not offered"
  fi
  if [ -n "$TLS_CERT" ]; then check_own_cert; fi
  FRONTDOOR_CA_NAME="Teaport $id Local Authority"
  if [ "$REGENERATE_CA" != 1 ]; then
    # A read, so a dry run does it too (plain sudo, as read_env_file).
    local cn
    cn="$(sudo cat "$CADDY_PKI/root.crt" 2>/dev/null | openssl x509 -noout -subject -nameopt multiline,utf8,-esc_msb 2>/dev/null \
          | sed -n 's/^ *commonName *= //p' | head -1 | tr -d '"\\' || true)"
    if [ -n "$cn" ]; then FRONTDOOR_CA_NAME="${cn% - [0-9][0-9][0-9][0-9] ECC Root}"; fi
  fi
}

# check_own_cert — refuse a certificate Caddy could not serve for $FRONTDOOR_HOST before
# anything is installed: a wrong file here takes the whole front door down at the reload.
check_own_cert() {
  local f
  for f in "$TLS_CERT" "$TLS_KEY"; do
    case "$f" in
      /*) ;; *) die "TEAPORT_TLS_CERT and TEAPORT_TLS_KEY must be absolute paths, not '$f'" ;;
    esac
    case "$f" in *[[:space:]\"{}]*) die "'$f': a certificate path with spaces, quotes or braces cannot go in the Caddyfile" ;; esac
    sudo test -f "$f" || die "$f does not exist (to go back to the box's own certificate: TEAPORT_TLS_CERT= TEAPORT_TLS_KEY= ./install.sh)"
  done
  local pem pub key out
  pem="$(sudo cat "$TLS_CERT")"
  pub="$(printf '%s\n' "$pem" | openssl x509 -noout -pubkey 2>/dev/null || true)"
  [ -n "$pub" ] || die "$TLS_CERT is not a PEM certificate"
  # -passin pass: : a passphrase-protected key fails here instead of prompting mid-install.
  key="$(sudo cat "$TLS_KEY" | openssl pkey -pubout -passin pass: 2>/dev/null || true)"
  if [ -z "$key" ] || [ "$pub" != "$key" ]; then
    die "$TLS_KEY is not the private key of $TLS_CERT, or it has a passphrase (Caddy needs it without one)"
  fi
  out="$(printf '%s\n' "$pem" | openssl x509 -noout -checkhost "$FRONTDOOR_HOST" 2>/dev/null || true)"
  contains "does match" "$out" || die "$TLS_CERT is not issued for $FRONTDOOR_HOST — set TEAPORT_HOST to the name it covers"
  if ! printf '%s\n' "$pem" | openssl x509 -noout -checkend 0 >/dev/null 2>&1; then
    warn "$TLS_CERT has expired: browsers will refuse the front door until it is replaced"
  elif ! printf '%s\n' "$pem" | openssl x509 -noout -checkend 604800 >/dev/null 2>&1; then
    warn "$TLS_CERT expires within 7 days"
  fi
}

# regenerate_ca — TEAPORT_REGENERATE_CA=1: set the box's CA aside so Caddy makes a new one
# under the current name. The cached leaf certificates go too: they are signed by the old
# CA, and Caddy would keep serving them to devices that trust only the new one. Kept, not
# deleted, so the old CA can be put back.
regenerate_ca() {
  local stamp d; stamp="$(date +%Y%m%d-%H%M%S)"
  warn "replacing the box's certificate authority (TEAPORT_REGENERATE_CA=1): every phone and laptop that trusts the box must install and trust the new one, \"$FRONTDOOR_CA_NAME\""
  SUDO systemctl stop caddy.service
  for d in "$CADDY_PKI" "$CADDY_LEAVES"; do
    if sudo test -e "$d"; then
      SUDO mv "$d" "$d.bak-$stamp"
      log "  the old one is kept at $d.bak-$stamp"
    fi
  done
}

# reissue_short_intermediate — a box whose local CA still has Caddy's 7-day intermediate
# (installed before the lifetimes above) keeps it, and every leaf under it, until it runs
# out: Caddy reads a lifetime only when it makes one. Set both aside once, keeping the
# root, so Caddy makes the long-lived ones at its start: devices that trust the root go on
# trusting the box, and the app asks to trust the new leaf one last time.
reissue_short_intermediate() {
  local dates nb na; dates="$(sudo cat "$CADDY_PKI/intermediate.crt" 2>/dev/null \
        | openssl x509 -noout -startdate -enddate 2>/dev/null || true)"
  nb="$(printf '%s\n' "$dates" | sed -n 's/^notBefore=//p')"; na="$(printf '%s\n' "$dates" | sed -n 's/^notAfter=//p')"
  if [ -z "$nb" ] || [ -z "$na" ]; then return 0; fi
  # Unparsed dates leave it alone: an empty epoch would read as a short lifetime.
  local from to; from="$(date -d "$nb" +%s 2>/dev/null || true)"; to="$(date -d "$na" +%s 2>/dev/null || true)"
  if [ -z "$from" ] || [ -z "$to" ]; then return 0; fi
  if [ $(( to - from )) -ge $(( 30 * 86400 )) ]; then return 0; fi
  local stamp f; stamp="$(date +%Y%m%d-%H%M%S)"
  log "front door: re-issuing the local CA's short-lived intermediate and site certificate (the root stays)"
  SUDO systemctl stop caddy.service
  for f in "$CADDY_PKI/intermediate.crt" "$CADDY_PKI/intermediate.key" "$CADDY_LEAVES"; do
    if sudo test -e "$f"; then SUDO mv "$f" "$f.bak-$stamp"; fi
  done
}

# write_caddyfile <path> — the front-door reverse proxy. 'tls internal' is a self-signed
# cert (offline, one-time trust on each device); TEAPORT_TLS_CERT/KEY serve a real one
# instead, for a name that resolves to the LAN IP. WebSocket upgrades (the /talk stream)
# pass through reverse_proxy automatically.
#
# The plain-HTTP block exists for phones. A browser can click through an untrusted cert; the
# OpenClaw mobile app cannot, so pairing over wss:// needs Caddy's local root installed on the
# device first — and that download cannot itself sit behind the cert it is meant to fix. Hence
# exactly one path on :80, everything else redirected. The same path is served over HTTPS
# too (the teaport_ca snippet, imported by both blocks): browsers that upgrade http:// links
# on their own (Brave by default, Chrome's and Safari's HTTPS upgrades) otherwise land on
# https://<host>/teaport-ca.crt, which the catch-all below handed to the dashboard -- an
# HTML page where the certificate should be (seen on the box, 2026-11-01).
#
# It is served straight out of Caddy's PKI directory rather than copied: a copy would go stale
# silently if the CA were ever regenerated. The path matcher is
# exact and rewrites to a fixed file, so root.key next to it stays unreachable.
#
# Two brain prefixes go through the front door: /p/*, the short pairing links the OLED
# shows as a QR code (#243), which redirect to OpenClaw's one-time owner handoff; and
# /settings and /settings/*, the owner's Settings (#279): the code links "open my
# settings" shows, and the config page with its routes, which take the session a code
# opens in place of the token (settings_access.py). Settings is served on a port of its
# own, $SETTINGS_PORT (TEAPORT_SETTINGS_PORT, written to brain.env): another origin than
# the gateway's, whose pages must not share the session; /settings on 80 and 443 only
# redirects there. Only those, and only over HTTPS (a
# code is a bearer secret until used, and the session cookie is Secure); the rest of the
# brain (/talk, the config page at /config) stays off the front door, and the http block
# above never matches them, so a cleartext hit is just redirected to https first. The
# brain's own port is open to the LAN (/talk), so the brain itself answers
# these only to a loopback peer that says X-Forwarded-Proto https -- this proxy, which
# sets that header itself -- and gives anything else a 404 (pairing.py via_front_door).
#
# The global block names the local CA for this box (#251): every Caddy root is otherwise
# "Caddy Local Authority", and a phone that trusts two boxes lists two identical entries.
# Caddy uses the name only when it creates a root; an existing root keeps its own
# (resolve_frontdoor reads it back so the pages name what the device shows), and
# TEAPORT_REGENERATE_CA=1 makes a new one. With the operator's own certificate (#249) the
# site serves that instead of the local CA's; the local CA and its download stay for a
# device that reaches the box some other way.
#
# Lifetimes: the site certificate lasts LEAF_LIFETIME under an intermediate of
# INTERMEDIATE_LIFETIME, not Caddy's 12 hours under 7 days. The OpenClaw apps pin the
# site certificate itself (a SHA-256 of the leaf, trust on first use), so every renewal
# stopped the iPhone app with "Gateway certificate changed" until someone trusted the new
# one -- with Caddy's defaults, every 8 hours. Caddy renews at a third of the lifetime left,
# so a year-long leaf changes about every 8 months. A year also stays inside what Apple
# accepts from a root a user installed (825 days).
#
# Written through write_root: root's and 0644, not whatever sudo's umask makes it (#199).
# The package's caddy.service runs Caddy as User=caddy, and a 0600 Caddyfile stops it from
# starting or reloading. Nothing in it needs hiding: the operator's certificate and key go
# in by path only (phase_frontdoor checks that the caddy user can read them).
write_caddyfile() {
  local path="$1" tls=("    tls {" "        issuer internal {" "            lifetime $LEAF_LIFETIME"
                       "        }" "    }")
  if [ -n "$TLS_CERT" ]; then tls=("    tls \"$TLS_CERT\" \"$TLS_KEY\""); fi
  if [ "$DRY_RUN" = 1 ]; then
    local how="local CA, leaf $LEAF_LIFETIME"; if [ -n "$TLS_CERT" ]; then how="own certificate $TLS_CERT"; fi
    printf '  [dry-run] write %s  (%s -> 127.0.0.1:%s, /p/* -> brain 127.0.0.1:%s, Settings on :%s, %s, local CA "%s", + /teaport-ca.crt over http and https)\n' "$path" "$FRONTDOOR_HOST" "$GATEWAY_PORT" "$BRAIN_PORT" "$SETTINGS_PORT" "$how" "$FRONTDOOR_CA_NAME"; return
  fi
  write_root "$path" "$(printf '%s\n' \
    "# teaport front door — rendered by install.sh. Edit the tls/upstream here, then:" \
    "#   sudo systemctl reload caddy.service" \
    "" \
    "{" \
    "    # The box's own certificate authority, named for this box. Caddy names a root only" \
    "    # when it creates one: an existing root keeps its name." \
    "    pki {" \
    "        ca local {" \
    "            name \"$FRONTDOOR_CA_NAME\"" \
    "            intermediate_lifetime $INTERMEDIATE_LIFETIME" \
    "        }" \
    "    }" \
    "}" \
    "" \
    "# The local CA, so a phone can trust us before it connects: served by both blocks." \
    "(teaport_ca) {" \
    "    handle /teaport-ca.crt {" \
    "        root * $CADDY_PKI" \
    "        rewrite * /root.crt" \
    "        file_server" \
    "        header Content-Type application/x-x509-ca-cert" \
    "        header Content-Disposition \"attachment; filename=teaport-ca.crt\"" \
    "    }" \
    "}" \
    "" \
    "# Cleartext, one path only: the CA above; everything else goes to https -- the" \
    "# owner's Settings to its own port (the address the box reads out has no port)." \
    "http://$FRONTDOOR_HOST {" \
    "    import teaport_ca" \
    "    @settings path /settings /settings/*" \
    "    handle @settings {" \
    "        redir https://{host}:$SETTINGS_PORT{uri}" \
    "    }" \
    "    handle {" \
    "        redir https://{host}{uri} permanent" \
    "    }" \
    "}" \
    "" \
    "$FRONTDOOR_HOST {" \
    "${tls[@]}" \
    "    import teaport_ca" \
    "    # Pairing short links (#243) go to the brain; nothing else of the brain is exposed" \
    "    # here. The owner's Settings (#279) has an origin of its own, below." \
    "    handle /p/* {" \
    "        reverse_proxy 127.0.0.1:$BRAIN_PORT" \
    "    }" \
    "    @settings path /settings /settings/*" \
    "    handle @settings {" \
    "        redir https://{host}:$SETTINGS_PORT{uri}" \
    "    }" \
    "    handle {" \
    "        reverse_proxy 127.0.0.1:$GATEWAY_PORT" \
    "    }" \
    "}" \
    "" \
    "# The owner's Settings (#279): another port, another origin, so no page the gateway" \
    "# serves above shares it. Only /settings; the brain checks the port too." \
    "$FRONTDOOR_HOST:$SETTINGS_PORT {" \
    "${tls[@]}" \
    "    import teaport_ca" \
    "    # Nothing may frame Settings (the brain says so too)." \
    "    header Content-Security-Policy \"frame-ancestors 'none'\"" \
    "    header X-Frame-Options DENY" \
    "    @settings path /settings /settings/*" \
    "    handle @settings {" \
    "        reverse_proxy 127.0.0.1:$BRAIN_PORT" \
    "    }" \
    "    handle {" \
    "        respond 404" \
    "    }" \
    "}")"
}

# set_avahi_hostname <name> — publish <name>.local over mDNS. Best-effort: if avahi's conf
# isn't where we expect, the box still answers to its default $(hostname).local.
set_avahi_hostname() {
  local name="$1" conf=/etc/avahi/avahi-daemon.conf
  if [ "$DRY_RUN" = 1 ]; then printf '  [dry-run] set avahi host-name=%s in %s\n' "$name" "$conf"; return; fi
  [ -f "$conf" ] || { warn "avahi conf not found ($conf) — mDNS name left at default"; return; }
  if grep -qE '^[[:space:]]*#?[[:space:]]*host-name=' "$conf"; then
    SUDO sed -i -E "s|^[[:space:]]*#?[[:space:]]*host-name=.*|host-name=$name|" "$conf"
  else
    SUDO sed -i -E "s|^\[server\]|[server]\nhost-name=$name|" "$conf"
  fi
}

# set_box_hostname <name> — the machine's own host name, to the name avahi publishes (#507).
# The factory image ships localhost.localdomain, and a box whose own name is not the one its
# pages, QR codes and certificate use was the bench's dead end at the setup flow's account
# step: teaport-<id>.local unresolved until the name was set by hand. Only a name nobody
# chose is replaced (empty, localhost[.*]) or one of ours (teaport, teaport-<4 hex>): a
# machine its operator named keeps that name, and its front door is published by avahi
# all the same. /etc/hosts gets its 127.0.1.1 line first, so nothing (sudo among them)
# meets a host name that does not resolve. A hostnamectl that fails is a warning.
set_box_hostname() {
  local name="$1" cur
  cur="$(hostnamectl --static 2>/dev/null || cat /etc/hostname 2>/dev/null || true)"
  case "$cur" in
    ''|localhost|localhost.*|teaport|teaport-[0-9a-f][0-9a-f][0-9a-f][0-9a-f]) ;;
    "$name")
      # Already the box's name, and its 127.0.1.1 line names it: nothing to do, and an
      # operator's aliases on that line stay.
      if grep -qE "^127\.0\.1\.1[[:space:]](.*[[:space:]])?$name([[:space:]]|\$)" "$HOSTS_FILE"; then return 0; fi ;;
    *) log "host name: $cur is left as it is (the front door is still $name.local over mDNS)"; return 0 ;;
  esac
  if [ "$DRY_RUN" = 1 ]; then
    printf '  [dry-run] set host name %s (was %s) and its 127.0.1.1 line in %s\n' "$name" "${cur:-unset}" "$HOSTS_FILE"; return
  fi
  if grep -qE '^127\.0\.1\.1[[:space:]]' "$HOSTS_FILE"; then
    SUDO sed -i -E "s|^127\.0\.1\.1[[:space:]].*|127.0.1.1\t$name|" "$HOSTS_FILE"
  else
    printf '127.0.1.1\t%s\n' "$name" | SUDO tee -a "$HOSTS_FILE" >/dev/null
  fi
  if [ "$cur" != "$name" ]; then
    SUDO hostnamectl set-hostname "$name" || { warn "could not set the host name to $name — the front door is still $name.local over mDNS"; return 0; }
    log "host name: $name (was ${cur:-unset})"
  fi
}

# TTS pacing (#83): what the appliance runs. Synthesis keeps a lead over playout instead of
# running ahead of it (lead), and the next clause synthesizes eagerly only while the queued
# audio is shorter than it takes to make (low_lead). A barge-in then throws away 3-5 s of
# made audio instead of 14-20 s, with no underruns and the same time to first audio (the
# 2026-10-04 A/B, 80 replies on the live brain). Seeds: a new install gets them, a repair
# keeps whatever brain.env or the config page holds. The code defaults (greedy, always)
# stay what an install that never ran this line has.
TTS_PACING_SEED=("?TTS_PACING=lead" "?TTS_EAGER=low_lead")

# Where the brain listens (BRAIN_LISTEN, #477): the box alone, since every client of it is
# on the box. NemoClaw's sandbox is the exception: it reaches the host's brain over the
# docker bridge (agent_nemoclaw's brain_ws), so its address too. Written plain every run
# (a box that changes agents follows), but for a repair run that can't see the sandbox.
BRAIN_BRIDGE_ADDR=172.18.0.1
brain_listen() {
  if [ "$AGENT_MODE" = nemoclaw ]; then printf 'BRAIN_LISTEN=127.0.0.1,%s\n' "$BRAIN_BRIDGE_ADDR"
  # A repair run as root or another account sees no sandbox (detect_agent looks in its own
  # home; see TEAPORT_AGENT below), so a box with one (its recover unit) only SEEDS it: an
  # existing value stays, and the sandbox keeps its way to the brain.
  elif [ -z "$AGENT_MODE" ] && systemctl cat teaport-sandbox-recover.service >/dev/null 2>&1; then
    printf '?BRAIN_LISTEN=127.0.0.1,%s\n' "$BRAIN_BRIDGE_ADDR"
  else echo BRAIN_LISTEN=127.0.0.1; fi
}
# --only brain writes no brain.env. A brain from before #477 listened everywhere, so a
# NemoClaw box's sandbox reached it on the bridge with nothing written; the new one listens
# on BRAIN_LISTEN, 127.0.0.1 when unset. Such a box (its sandbox-recover unit says so)
# gets the bridge address too, before the new brain starts. A seed: one already set stays.
brain_listen_seed() {
  systemctl cat teaport-sandbox-recover.service >/dev/null 2>&1 || return 0
  write_env "$ETC/brain.env" "?BRAIN_LISTEN=127.0.0.1,$BRAIN_BRIDGE_ADDR"
}

phase_services() {
  log "systemd units + env files"
  SUDO mkdir -p "$ETC"
  # GATEWAY_TOKEN protects the local /talk port; the same value is wired into the plugin
  # config (phase_agent) — resolve it once for both sides.
  resolve_gateway_token

  engine_env_lines
  write_env "$ETC/engine.env" "${ENGINE_ENV[@]}"
  # The license key, before the engine restarts below: the engine is live (phase_engine),
  # engine.env is written, so the device id is the one the unit will see.
  license_key "$PREFIX/bin/voxtral"
  # TEAPORT_AGENT tells the brain what this fork already knows: with a gateway (host
  # OpenClaw or the sandbox) it advertises the gateway tools, runs memory recall and takes
  # OpenClaw's voice context (identity and profile); voice-only it advertises the local
  # tools alone and reads
  # TEAPORT_PERSONA_FILE. Before this the brain assumed a gateway on every box and a
  # voice-only one spent every turn on tools and a recall that had nothing to answer.
  #
  # Asymmetric on purpose. A detected gateway is positive evidence and is written plain,
  # so installing OpenClaw later and re-running is all it takes to turn the tools on. NOT
  # detecting one is not evidence of anything: detect_agent looks in $HOME, and a repair
  # run as root or as another account (both supported — see write_env) sees a different
  # home, would write `none`, and the next restart would silently strip a working box of
  # its tools. So the voice-only path only SEEDS `none` — a first install gets it, an
  # existing value (the installer's or the config page's) survives, and a box that truly
  # loses its gateway is switched on the page.
  local agent=("?TEAPORT_AGENT=none")
  if [ -n "$AGENT_MODE" ]; then
    # TEAPORT_FRONTDOOR_HOST: the name the pairing links (#243) are built on; phase_frontdoor
    # fronts exactly these installs (any agent), so it is written exactly here, with what
    # the pairing pages say about trusting the box (resolve_frontdoor).
    local cert=local; if [ -n "$TLS_CERT" ]; then cert=trusted; fi
    agent=("TEAPORT_AGENT=openclaw" "OPENCLAW_GATEWAY_URL=http://127.0.0.1:$GATEWAY_PORT"
           "TEAPORT_FRONTDOOR_HOST=$FRONTDOOR_HOST" "TEAPORT_SETTINGS_PORT=$SETTINGS_PORT"
           "TEAPORT_FRONTDOOR_CERT=$cert"
           "TEAPORT_FRONTDOOR_CA_NAME=$FRONTDOOR_CA_NAME")
  fi
  local routing=(); mapfile -t routing < <(llm_routing_seed)
  write_env "$ETC/brain.env" \
    "BRAIN_PORT=$BRAIN_PORT" "$(brain_listen)" \
    "${LLM_URL_SEED}LLM_BASE_URL=$LLM_BASE_URL" "${LLM_MODEL_SEED}LLM_MODEL=$LLM_MODEL" \
    "${routing[@]}" \
    "TEAPORT_URL=ws://127.0.0.1:$ENGINE_PORT/v1/realtime" \
    "${agent[@]}" \
    "TEAPORT_PERSONA_FILE=$SECRETS/persona.md" \
    "GATEWAY_TOKEN=$GATEWAY_TOKEN" "MALLOC_ARENA_MAX=2" "HF_HUB_OFFLINE=1" \
    "${TTS_PACING_SEED[@]}"

  # TEAPORT_PERSONA_FILE points here, but nothing else ever creates it: without this a
  # voice-only box (and a gateway box whose gateway cannot answer) reads a file that
  # does not exist, load_persona() silently falls through to the baked-in
  # FALLBACK_PERSONA, and the box quietly ships the generic assistant instead of the
  # editable one the docs say it reads (docs/src/content/docs/guides/configuration.md,
  # "Where secrets live"; reference/settings.md, TEAPORT_PERSONA_FILE). Seed it once
  # with that same text — never overwrite an existing file, so an operator's persona
  # edit survives every repair.
  if [ "$DRY_RUN" = 1 ]; then
    printf '  [dry-run] write %s if absent (starter persona text)\n' "$SECRETS/persona.md"
  elif [ ! -f "$SECRETS/persona.md" ]; then
    printf '%s\n' \
      "You are a friendly voice assistant that runs on a small local device: a" \
      "local speech engine hears the user, a language model thinks, and a local" \
      "voice speaks. You are warm, concise, and genuinely helpful — the same" \
      "assistant whether the user reaches you by voice or text." \
      > "$SECRETS/persona.md"
    chmod 600 "$SECRETS/persona.md"
    log "starter persona -> $SECRETS/persona.md (edit it any time; a repair never overwrites it)"
  fi

  render_unit teaport-engine.service.in teaport-engine.service
  render_unit teaport-brain.service.in  teaport-brain.service
  if [ -n "$SANDBOX" ]; then render_unit teaport-sandbox-recover.service.in teaport-sandbox-recover.service; fi

  SUDO systemctl daemon-reload
  # `enable --now` starts a stopped unit but does NOT restart a running one (see the avahi
  # note in phase_frontdoor) — and a repair run exists precisely to change what a running
  # engine/brain loaded at startup: the bin/g2p dict, engine.env/brain.env, the brain code.
  # Without the restart, the repair "succeeds" and changes nothing until the next reboot —
  # and phase_verify's journal check reads the OLD startup's lines and passes. `restart`
  # also starts a stopped unit, so a first install behaves the same.
  SUDO systemctl enable teaport-engine.service teaport-brain.service
  # The brain package is installed (phase_brain); here, with everything it needs on disk
  # (units and env above, the SIP unit in phase_sip, which main runs first), the engine and
  # teaport-brain -- the phone line's front-end included -- restart together. The brain
  # unit is Type=notify, so the restart returns once the brain serves. A running SIP
  # gateway is not restarted: the brain reconnects to it (teaport-sip#3 replays a call in
  # progress).
  SUDO systemctl restart teaport-engine.service teaport-brain.service
  brain_deb_prune
  brain_retire_old_tools
  brain_retire_old_venvs
  if [ -n "$SANDBOX" ]; then SUDO systemctl enable --now teaport-sandbox-recover.service; fi
  brain_sudoers
}

# Caddy isn't in the stock Ubuntu repos — add its official Cloudsmith apt repo (idempotent),
# then install. Keeps the TLS front door patched by apt instead of a frozen, sha-pinned R2 binary.
# The key and the list are root's and 0644, set rather than left to sudo's umask (#199): apt
# checks the repo's signature as its _apt user, which a 0600 key shuts out (the repo reads
# as unsigned, and apt-get update fails), and apt run by anyone but root cannot open a 0600
# list. Caddy's own instructions chmod o+r both for the same reason.
CADDY_KEYRING=/usr/share/keyrings/caddy-stable-archive-keyring.gpg   # the list's signed-by= names it
CADDY_APT_LIST=/etc/apt/sources.list.d/caddy-stable.list
install_caddy_apt() {
  local tmp repo
  if [ "$DRY_RUN" = 1 ]; then printf '  [dry-run] add Caddy apt repo (key and list root:root 0644) + apt-get install -y caddy\n'; return; fi
  SUDO apt-get install -y debian-keyring debian-archive-keyring apt-transport-https curl
  if [ ! -f "$CADDY_KEYRING" ]; then
    # Dearmored into a temp and installed from there (it is binary: no write_root), so the
    # key is there only when the whole fetch worked.
    tmp="$(mktemp)"
    if ! curl -q -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | SUDO gpg --dearmor > "$tmp"; then
      rm -f "$tmp"; die "cannot fetch the Caddy repo key"
    fi
    SUDO install -D -m 0644 -o root -g root "$tmp" "$CADDY_KEYRING" || { rm -f "$tmp"; die "cannot install the Caddy repo key"; }
    rm -f "$tmp"
  fi
  if [ ! -f "$CADDY_APT_LIST" ]; then
    repo="$(curl -q -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt')" || die "cannot fetch the Caddy repo list"
    write_root "$CADDY_APT_LIST" "$repo" || die "cannot write the Caddy repo list"
  fi
  # The modes are set again on every run, not only when the files are written: a run before
  # #199 under umask 077 left both 0600, and the -f checks above skip them on the re-run
  # that is meant to repair the box. (The units and the Caddyfile need no such step:
  # write_root's install replaces the file and sets its mode each time.)
  { SUDO chown root:root "$CADDY_KEYRING" "$CADDY_APT_LIST" && SUDO chmod 0644 "$CADDY_KEYRING" "$CADDY_APT_LIST"; } \
    || die "cannot set $CADDY_KEYRING and $CADDY_APT_LIST to root:root 0644"
  SUDO apt-get update -qq
  SUDO apt-get install -y caddy
  command -v caddy >/dev/null || die "caddy not installed after apt"
}

# The browser front door: HTTPS + mDNS so a LAN browser reaches the gateway in a secure
# context — getUserMedia (mic) and the gateway's WebCrypto device identity only work over
# HTTPS or localhost, so plain http://<ip> loads the page but the mic and pairing are dead.
# Only meaningful when a gateway exists to front (a sandbox was wired in phase_agent); a
# voice-only install has no gateway, so skip.
phase_frontdoor() {
  # Any agent means an OpenClaw gateway on 127.0.0.1:$GATEWAY_PORT — sandboxed or on the
  # host, the Caddy config is the same. Only a voice-only install has nothing to front.
  if [ -z "$AGENT_MODE" ]; then log "front door: skipped (no gateway — voice-only install)"; return 0; fi
  log "front door: Caddy TLS (:443 -> gateway :$GATEWAY_PORT) + mDNS $FRONTDOOR_HOST"
  # Caddy is third-party and network-facing: install from its official apt repo so security
  # fixes flow through the package manager. The deb ships its own caddy.service (runs as user
  # caddy, reads /etc/caddy/Caddyfile) — we just drop our config there and reload.
  install_caddy_apt
  # The caddy user exists only from here, so whether it can read the operator's files is
  # checked here and not in check_own_cert. Unreadable, Caddy would not start at all.
  if [ -n "$TLS_CERT" ] && [ "$DRY_RUN" != 1 ]; then
    local f
    for f in "$TLS_CERT" "$TLS_KEY"; do
      SUDO runuser -u caddy -- test -r "$f" || die "Caddy (user caddy) cannot read $f: give the caddy user or group read access, then re-run"
    done
  fi
  # The operator's own certificate (#249) uses no intermediate of ours: nothing to reissue.
  if [ "$REGENERATE_CA" = 1 ]; then regenerate_ca
  elif [ -z "$TLS_CERT" ]; then reissue_short_intermediate; fi
  # mDNS: publish $FRONTDOOR_HOST so LAN browsers resolve it with no DNS setup.
  SUDO apt-get install -y avahi-daemon
  write_caddyfile "$CADDYFILE"
  # mDNS publishes single-label .local names only (avahi refuses a dotted host-name and
  # does not start): any other name is the operator's DNS to resolve.
  case "$FRONTDOOR_HOST" in
    .local|*.*.local|*..*) warn "$FRONTDOOR_HOST is not a name mDNS can publish — make your DNS resolve it to this box" ;;
    *.local) set_avahi_hostname "${FRONTDOOR_HOST%.local}"; set_box_hostname "${FRONTDOOR_HOST%.local}" ;;
    *) log "front door name $FRONTDOOR_HOST is not .local: your DNS must resolve it to this box" ;;
  esac
  SUDO systemctl enable --now avahi-daemon caddy.service
  # `enable --now` starts a stopped unit but does NOT restart a running one, and avahi reads
  # host-name only at startup. The apt-get above tends to leave avahi already running, so
  # without an explicit restart it keeps publishing its default name and $FRONTDOOR_HOST
  # never resolves — the documented browser entry point silently does not exist.
  SUDO systemctl restart avahi-daemon
  SUDO systemctl reload caddy.service 2>/dev/null || SUDO systemctl restart caddy.service
  # Confirm the CA is actually downloadable. A 404 here is the same silent dead end as the
  # avahi case above: everything looks installed, and pairing a phone is simply impossible.
  # Poll — 'tls internal' provisions the CA when caddy first loads the site, which can trail
  # the reload by a moment.
  # Skip under --dry-run: nothing above actually ran, so this would probe whatever the box
  # already has and report on that instead of on the install being previewed.
  # (Written as an if, not `[ ] && return`: under set -e that construct returns non-zero when
  # the test fails, which is how write_env aborted a real install once.)
  if [ "$DRY_RUN" = 1 ]; then return 0; fi
  local ca_ok=0 i
  for i in $(seq 1 10); do
    if curl -q -fsS -o /dev/null -H "Host: $FRONTDOOR_HOST" http://127.0.0.1/teaport-ca.crt 2>/dev/null; then ca_ok=1; break; fi
    sleep 1
  done
  if [ "$ca_ok" = 1 ]; then
    log "front door up — root cert at http://$FRONTDOOR_HOST/teaport-ca.crt"
  else
    warn "http://$FRONTDOOR_HOST/teaport-ca.crt does not serve (looked in $CADDY_PKI)"
    warn "browsers still work; phones cannot install the root, so app pairing over wss:// will fail"
  fi
}

# The Discord voice bridge (opt-in). The repo ships bridge/discord but nothing runs it, so a
# plain voice/browser install stays Discord-free. Enable when TEAPORT_ENABLE_BRIDGE=1 or a bot
# token is already present. Discord voice is RTP/UDP and the NemoClaw sandbox is TCP-only, so
# the bridge runs on the host and owns only the media leg, piping audio to the brain's /talk WS.
phase_bridge() {
  local tokfile="$SECRETS/discord_bot_token"
  local have_token=0
  { [ -n "${DISCORD_BOT_TOKEN:-}" ] || [ -f "$tokfile" ]; } && have_token=1
  if [ "${TEAPORT_ENABLE_BRIDGE:-0}" != 1 ] && [ "$have_token" = 0 ]; then
    log "discord bridge: not configured — skipped (TEAPORT_ENABLE_BRIDGE=1 to add it)"
    return 0
  fi
  log "discord bridge: install + enable (host media leg -> brain /talk)"
  have node || die "the Discord bridge needs Node >= 22 on the host (not found)"

  local guild="${TEAPORT_BRIDGE_GUILD_ID:-}" follow="${TEAPORT_BRIDGE_FOLLOW_USER_ID:-}"
  local token="${DISCORD_BOT_TOKEN:-}"
  # Idempotent re-run: reuse guild/follow already in bridge.env when not re-supplied via env,
  # so a plain repair run doesn't blank a previously-configured bridge (same as the gateway token).
  if [ -f "$ETC/bridge.env" ]; then
    [ -z "$guild" ]  && guild="$(sed -n 's/^BRIDGE_GUILD_ID=//p' "$ETC/bridge.env" 2>/dev/null | head -1)"
    [ -z "$follow" ] && follow="$(sed -n 's/^BRIDGE_FOLLOW_USER_ID=//p' "$ETC/bridge.env" 2>/dev/null | head -1)"
  fi
  if [ -t 0 ] && [ "$DRY_RUN" != 1 ]; then
    [ -z "$guild" ]  && read -r -p 'Discord server (guild) id: ' guild
    [ -z "$follow" ] && read -r -p 'Discord user id to follow into voice: ' follow
    [ -z "$token" ] && [ ! -f "$tokfile" ] && { read -r -s -p 'Discord bot token: ' token; echo; }
  fi
  # Token -> secrets dir (mode 600), never in the unit or env file; the env file only points
  # the bridge at it via DISCORD_BOT_TOKEN_FILE.
  if [ -n "$token" ]; then
    if [ "$DRY_RUN" = 1 ]; then printf '  [dry-run] write %s (mode 600)\n' "$tokfile";
    else run mkdir -p "$SECRETS"; printf '%s' "$token" > "$tokfile"; chmod 600 "$tokfile"; fi
  fi

  # Source: a local checkout, else the manifest-pinned clone (same repo/tag as the brain).
  local src="$BRIDGE_SRC"
  [ -z "$src" ] && [ -d "$HERE/bridge/discord" ] && src="$HERE/bridge/discord"
  if [ -z "$src" ]; then
    local repo tag work; repo="$(mget brain.repo)"; tag="$(mget brain.tag)"
    # The one repository a release names (update_apply.REPO, the bootstrap's RELEASE_REPO).
    [ "$repo" = Teaspoon-AI/teaport ] \
      || die "the release manifest names $repo, not Teaspoon-AI/teaport: the Discord bridge is not fetched from another repository"
    work="$STATE/bridge-src"; own_dir "$STATE"
    # Same re-run == repair fix as resolve_brain_src: `git init` + fetch wants a fresh destination.
    # This checkout is pure staging too — index.js/env.js/package.json are copied out below.
    if [ -e "$work" ] || [ -L "$work" ]; then SUDO rm -rf "$work"; fi
    # The commit the signed manifest names for that tag: the tag by its full ref (a branch of
    # the same name is not it), every object checked as it arrives, then that commit by its
    # id; a tag moved since is not used. A manifest that names no commit names nothing to
    # fetch (a checkout has the bridge's source itself, above).
    local commit head; commit="$(mget brain.commit 2>/dev/null || true)"
    [[ "$commit" =~ ^[0-9a-f]{40}$ ]] \
      || die "the release manifest names no brain.commit, so the Discord bridge's source cannot be fetched; run install.sh from a checkout of the release (it has bridge/discord), or set TEAPORT_BRIDGE_SRC"
    SUDO git init --quiet "$work"
    SUDO git -C "$work" -c transfer.fsckObjects=true fetch --quiet --depth 1 --no-tags \
      "https://github.com/$repo.git" "+refs/tags/$tag:refs/tags/$tag" \
      || die "cannot fetch $tag from github.com/$repo — the bridge was not installed"
    SUDO git -C "$work" -c advice.detachedHead=false checkout --quiet "$commit" \
      || die "github.com/$repo's $tag does not have the commit the release manifest names ($commit) — the bridge was not installed"
    if [ "$DRY_RUN" != 1 ]; then
      head="$(SUDO git -C "$work" rev-parse HEAD)"
      [ "$head" = "$commit" ] && [ "$(SUDO git -C "$work" rev-parse "refs/tags/$tag^{commit}")" = "$commit" ] \
        || die "github.com/$repo at $tag is $head, not the commit the release manifest names ($commit) — the bridge was not installed"
    fi
    src="$work/bridge/discord"
  fi
  SUDO mkdir -p "$PREFIX/bridge"; SUDO chown -R -h -P "$RUN_USER" "$PREFIX/bridge"
  run cp "$src/index.js" "$src/env.js" "$src/package.json" "$PREFIX/bridge/"
  # --omit=dev; the host toolchain builds @discordjs/opus from source (JetPack ships gcc/make/python3).
  run npm install --omit=dev --no-audit --no-fund --prefix "$PREFIX/bridge"

  # the brain's token: /talk admits no one without it (#477)
  resolve_gateway_token
  write_env "$ETC/bridge.env" \
    "BRIDGE_GUILD_ID=$guild" "BRIDGE_FOLLOW_USER_ID=$follow" \
    "BRAIN_URL=ws://127.0.0.1:$BRAIN_PORT/talk" "BRIDGE_GATEWAY_TOKEN=$GATEWAY_TOKEN" \
    "DISCORD_BOT_TOKEN_FILE=$tokfile"
  render_unit teaport-discord-bridge.service.in teaport-discord-bridge.service
  SUDO systemctl daemon-reload
  # Enable + start only when fully configured; otherwise install the unit inert so the operator
  # can fill $ETC/bridge.env + the token and start it, with no crash-loop on missing config.
  if [ -n "$guild" ] && [ -n "$follow" ] && { [ -n "$token" ] || [ -f "$tokfile" ]; }; then
    # restart, not `enable --now`: a repair updates bridge code + env (see phase_services).
    SUDO systemctl enable teaport-discord-bridge.service
    SUDO systemctl restart teaport-discord-bridge.service
  else
    SUDO systemctl enable teaport-discord-bridge.service
    warn "bridge installed but not started — set BRIDGE_GUILD_ID/BRIDGE_FOLLOW_USER_ID in $ETC/bridge.env + the token in $tokfile, then: systemctl start teaport-discord-bridge"
  fi
}

# --- one brain process (issue #58): retiring teaport-sip-brain -----------------------
# The SIP front-end now runs inside teaport-brain, so the separate teaport-sip-brain unit
# goes. In three steps, so a failed --only brain swap can put the old pair back:
#   sip_brain_detach   before the swap: the per-path tuning the box kept in drop-ins is
#                      carried into brain.env (migrate_brain_dropins: the new brain must
#                      start with it, and must not start with the Talk-only drop-in, which
#                      would now reach calls too); the gateway unit loses its Upholds=/
#                      PartOf= on the old unit (first: PartOf= would otherwise stop the
#                      gateway with it and drop a call); the old unit is stopped. Its file,
#                      its drop-ins and the gateway's unit as it was are all kept.
#   sip_brain_retire   once the new brain is verified: the old unit is disabled and
#                      removed, and its drop-in dir renamed *.retired-<date>.
#   sip_brain_restore  on an automatic rollback: the gateway unit and the Talk drop-ins as
#                      they were, the old unit started again if it was running. Loudly.
# A running gateway stays up throughout; the restarted brain connects to it (a call in
# progress is replayed to it, teaport-sip#3). Nothing to do once the unit is gone. The full
# install runs detach + retire in phase_sip (it has no automatic rollback).
SIP_BRAIN_UNIT=/etc/systemd/system/teaport-sip-brain.service
SIP_GW_UNIT=/etc/systemd/system/teaport-sip.service
SIP_BRAIN_DETACHED=0 SIP_BRAIN_WAS_ACTIVE=0 SIP_GW_SAVED=""
DROPINS_PARKED=()   # Talk drop-ins renamed by migrate_brain_dropins (sip_brain_restore undoes)
sip_brain_detach() {
  [ -e "$SIP_BRAIN_UNIT" ] || return 0
  log "one brain process: detaching teaport-sip-brain (phone calls become teaport-brain's own)"
  warn "rolling the brain back past this release by hand (--rollback brain) leaves the phone line without a brain: the old release needs the old units, from that release's install.sh"
  # An earlier run that stopped half-way (killed, or from before this trap) may have left
  # Talk drop-ins parked and the gateway unit stripped: put both back first, so this run
  # starts from the pair as it was. (A dry run cannot move them; the migration step is
  # told to read the parked ones as if they were back.)
  local f
  for f in /etc/systemd/system/teaport-brain.service.d/*.conf.retired-pending; do
    [ -e "$f" ] || continue
    log "  putting back $f, left parked by an earlier run that stopped half-way"
    SUDO mv "$f" "${f%.retired-pending}"
  done
  if [ -f "$SIP_GW_UNIT.pre-detach" ]; then
    log "  putting back $SIP_GW_UNIT as an earlier run that stopped half-way had it"
    SUDO mv "$SIP_GW_UNIT.pre-detach" "$SIP_GW_UNIT"
  fi
  if systemctl is-active --quiet teaport-sip-brain.service 2>/dev/null; then SIP_BRAIN_WAS_ACTIVE=1; fi
  # From the first change on, whatever ends this run before sip_brain_retire (a die,
  # Ctrl-C, a kill while the old unit stops, a failed swap's own rollback) puts the old
  # pair back; retire clears it.
  SIP_BRAIN_DETACHED=1
  trap "$(exit_trap_base)" EXIT
  migrate_brain_dropins || die "the drop-in tuning could not be carried into $ETC/brain.env — nothing was swapped, the old SIP brain is untouched"
  if [ "$DRY_RUN" = 1 ]; then
    printf '  [dry-run] drop Upholds=/PartOf=teaport-sip-brain from %s; stop %s (kept until the new brain is verified)\n' "$SIP_GW_UNIT" "$SIP_BRAIN_UNIT"
    return 0
  fi
  if [ -f "$SIP_GW_UNIT" ] && grep -Eq '^(Upholds|PartOf)=teaport-sip-brain\.service' "$SIP_GW_UNIT"; then
    # Kept beside the unit, not in /tmp: a run killed after this finds it (above).
    SUDO cp -p "$SIP_GW_UNIT" "$SIP_GW_UNIT.pre-detach"
    SIP_GW_SAVED="$SIP_GW_UNIT.pre-detach"
    SUDO sed -i -E '/^(Upholds|PartOf)=teaport-sip-brain\.service/d' "$SIP_GW_UNIT"
  fi
  SUDO systemctl daemon-reload
  SUDO systemctl stop teaport-sip-brain.service 2>/dev/null || true
}

sip_brain_restore() {
  [ "$SIP_BRAIN_DETACHED" = 1 ] || return 0
  warn "putting the old SIP brain and the Talk drop-ins back (this run did not finish moving to one brain process, and the brain before it has no phone line of its own)"
  if [ "$DRY_RUN" = 1 ]; then return 0; fi
  if [ -n "$SIP_GW_SAVED" ] && [ -f "$SIP_GW_SAVED" ]; then
    SUDO mv "$SIP_GW_SAVED" "$SIP_GW_UNIT"; SIP_GW_SAVED=""
  fi
  local f
  for f in "${DROPINS_PARKED[@]}"; do SUDO mv "$f.retired-pending" "$f" || warn "could not put $f back"; done
  DROPINS_PARKED=()
  SUDO systemctl daemon-reload
  if [ "$SIP_BRAIN_WAS_ACTIVE" = 1 ]; then
    SUDO systemctl start teaport-sip-brain.service \
      || warn "teaport-sip-brain did not start again — the phone line answers into silence: systemctl status teaport-sip-brain"
  fi
  SIP_BRAIN_DETACHED=0
}

sip_brain_retire() {
  # From here the old pair is not put back (the new brain is verified): the standing trap
  # without it.
  SIP_BRAIN_DETACHED=0
  trap "$(exit_trap_base)" EXIT
  [ -e "$SIP_BRAIN_UNIT" ] || return 0
  local stamp f d=/etc/systemd/system/teaport-sip-brain.service.d
  stamp="$(date +%Y%m%d)"
  log "retiring teaport-sip-brain: removing its unit"
  SUDO systemctl disable --now teaport-sip-brain.service 2>/dev/null || true
  SUDO rm -f "$SIP_BRAIN_UNIT"
  if [ -d "$d" ]; then log "  $d -> $d.retired-$stamp"; SUDO mv "$d" "$d.retired-$stamp"; fi
  for f in "${DROPINS_PARKED[@]}"; do SUDO mv "$f.retired-pending" "$f.retired-$stamp"; done
  DROPINS_PARKED=()
  SUDO systemctl daemon-reload
  SUDO systemctl reset-failed teaport-sip-brain.service 2>/dev/null || true
  if [ -n "$SIP_GW_SAVED" ]; then SUDO rm -f "$SIP_GW_SAVED"; SIP_GW_SAVED=""; fi
}

# migrate_brain_dropins — the per-path tuning an appliance kept in systemd drop-ins, carried
# into brain.env as per-front-end settings, once, when the two brain processes become one:
#   teaport-sip-brain.service.d/*.conf  (the phone path): SIP_* keys as they are; the
#     per-front-end turn-taking knobs (endpointing.turn_settings) as their SIP_ forms
#     (ENDPOINT_STOP_SECS -> SIP_ENDPOINT_STOP_SECS, TEAPORT_INTERRUPT_MIN_WORDS ->
#     SIP_INTERRUPT_MIN_WORDS, ...). sip_brain_retire renames the dir afterwards.
#   teaport-brain.service.d/*.conf  (until now the Talk path only): the same knobs as their
#     TALK_ forms, since the drop-in would now reach phone calls too. A drop-in that holds
#     nothing but such settings is parked (renamed *.retired-pending, then *.retired-<date>
#     by sip_brain_retire) so it stops applying; the env file it loaded is left on disk,
#     unused. One that holds anything else stays, with a warning naming it.
# What took effect is what moves, as systemd resolved it: across drop-ins and within one
# the last value wins; an EnvironmentFile= value beats an Environment= one; and an
# Environment= value whose key brain.env (the unit's EnvironmentFile) also sets was never
# in effect, so it is not moved. A key brain.env already has is left as it is; an empty
# value is not moved. Anything without a per-front-end form is named, not moved. One
# brain.env key is copied too: a VAD_SAMPLE_RATE there reached phone calls, which now have
# SIP_VAD_SAMPLE_RATE (default 8000) instead, so it is written as that when brain.env has
# no SIP_VAD_SAMPLE_RATE and no drop-in gave the phone one (issue #215). The log
# names keys and files only, never values (a drop-in can hold a secret).
# The whole brain.env update is one privileged Python step: read, append the missing keys
# (after a newline if the file lacks a final one), write a temp file beside it and
# os.replace it in, with the mode and owner kept and a timestamped backup left. Any
# failure there (a file that cannot be read, sudo refused) fails the step, and with it the
# detach: --only brain then stops before the swap.
migrate_brain_dropins() {
  local plan sep=$'\x1f'
  plan="$(sudo_python - /etc/systemd/system/teaport-sip-brain.service.d \
            /etc/systemd/system/teaport-brain.service.d "$ETC/brain.env" "$DRY_RUN" <<'PY'
import glob, os, shlex, sys, time
os.umask(0o077)  # nothing this step creates is readable by others, even half-written
PER = {"ENDPOINT_STOP_SECS": "ENDPOINT_STOP_SECS", "SMARTTURN_STOP_SECS": "SMARTTURN_STOP_SECS",
       "SMARTTURN_COMPLETE_THRESHOLD": "SMARTTURN_COMPLETE_THRESHOLD",
       "TEAPORT_INTERRUPT_MIN_WORDS": "INTERRUPT_MIN_WORDS", "VAD_SAMPLE_RATE": "VAD_SAMPLE_RATE"}
SEP = "\x1f"
sipd, talkd, env_path, dry = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4] == "1"
brain_env = os.path.realpath(env_path)

def say(*fields):
    print(SEP.join(fields))

def env_file(path):
    out = {}
    for l in open(path, encoding="utf-8", errors="replace"):
        l = l.strip()
        if l and not l.startswith("#") and "=" in l:
            k, v = l.split("=", 1)
            out[k.strip()] = v.strip().strip("\"'")
    return out

existing_text = open(env_path, encoding="utf-8").read() if os.path.exists(env_path) else ""
existing = env_file(env_path) if existing_text else {}

def read(conf):
    """(Environment= values, EnvironmentFile= values, only_env), last value winning."""
    plain, files, only_env = {}, {}, True
    for n, line in enumerate(open(conf, encoding="utf-8", errors="replace"), 1):
        line = line.strip()
        if not line or line.startswith(("#", ";")) or line == "[Service]":
            continue
        if line.startswith("Environment="):
            try:
                toks = shlex.split(line[len("Environment="):])
            except ValueError:
                say("BAD", f"{conf}:{n}")
                only_env = False
                continue
            for tok in toks:
                if "=" in tok:
                    k, v = tok.split("=", 1)
                    plain[k] = (v, conf)
        elif line.startswith("EnvironmentFile="):
            path = line[len("EnvironmentFile="):].strip().lstrip("-")
            if os.path.realpath(path) == brain_env:
                only_env = False
            elif os.path.isfile(path):
                for k, v in env_file(path).items():
                    files[k] = (v, path)
        else:
            only_env = False
    return plain, files, only_env

add = {}
for prefix, d in (("SIP", sipd), ("TALK", talkd)):
    merged = {}        # key -> (value, source, from_file), systemd's precedence
    convs = []
    confs = glob.glob(os.path.join(d, "*.conf"))
    if dry:
        # A dry run cannot put back what an earlier run left parked (sip_brain_detach
        # does that for real): read those as the drop-ins they are about to be again.
        confs += [c[:-len(".retired-pending")]
                  for c in glob.glob(os.path.join(d, "*.conf.retired-pending"))]
    for conf in sorted(set(confs)):
        plain, files, only_env = read(conf if os.path.exists(conf)
                                      else conf + ".retired-pending")
        for k, (v, src) in plain.items():
            if k not in merged or not merged[k][2]:
                merged[k] = (v, src, False)
        for k, (v, src) in files.items():
            merged[k] = (v, src, True)
        convs.append((conf, set(plain) | set(files), only_env))
    moved, rest = set(), set()
    for k, (v, src, from_file) in merged.items():
        if prefix == "SIP" and k.startswith("SIP_"):
            target = k
        elif k in PER:
            target = f"{prefix}_{PER[k]}"
        else:
            say("SKIP", k, src); rest.add(k); continue
        if not from_file and k in existing:
            say("SHADOWED", k, src); moved.add(k); continue    # brain.env won in systemd
        if v == "":
            say("EMPTY", k, src); moved.add(k); continue
        if target in existing or target in add:
            say("HAVE", target, src); moved.add(k); continue
        add[target] = v
        say("SET", target, f"{src} ({k})" if target != k else src)
        moved.add(k)
    if prefix == "TALK":
        for conf, keys, only_env in convs:
            if keys and keys <= moved and only_env:
                say("PARK", conf)
            elif keys & moved:
                say("KEEP", conf)

# Silero's rate (#215) is the one shared knob whose brain.env value reached phone calls
# and now does not: SIP_VAD_SAMPLE_RATE has a default of its own (8000), which beats the
# shared VAD_SAMPLE_RATE. Written as the phone's own, so calls keep the rate they ran at;
# a drop-in's own value for the phone, carried above, comes first.
shared_rate = existing.get("VAD_SAMPLE_RATE", "")
if shared_rate and "SIP_VAD_SAMPLE_RATE" not in existing and "SIP_VAD_SAMPLE_RATE" not in add:
    add["SIP_VAD_SAMPLE_RATE"] = shared_rate
    say("PHONE", "SIP_VAD_SAMPLE_RATE", "VAD_SAMPLE_RATE")

def write_new(path, text, mode, uid, gid):
    """Create `path` (never an existing file) holding `text`, private while it is written,
    synced, then given its final mode and owner. Gone again if anything fails."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chown(path, uid, gid)
        os.chmod(path, mode)
    except BaseException:
        try:
            os.unlink(path)
        except OSError:
            pass
        raise

if add and not dry:
    st = os.stat(env_path)
    mode, uid, gid = st.st_mode & 0o777, st.st_uid, st.st_gid
    backup = f"{env_path}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
    tmp = f"{env_path}.tmp-{os.getpid()}"
    text = existing_text
    if text and not text.endswith("\n"):
        text += "\n"
    text += "".join(f"{k}={v}\n" for k, v in add.items())
    write_new(backup, existing_text, mode, uid, gid)
    try:
        write_new(tmp, text, mode, uid, gid)
        os.replace(tmp, env_path)
    except BaseException:
        # brain.env is as it was: no backup of a change that did not happen.
        try:
            os.unlink(backup)
        except OSError:
            pass
        raise
    say("BACKUP", backup)
PY
)" || { warn "migrating the drop-in tuning failed (above) — nothing was changed"; return 1; }
  local kind key src
  while IFS="$sep" read -r kind key src; do
    case "$kind" in
      SET) log "  drop-in tuning: $key -> $ETC/brain.env (from $src)" ;;
      HAVE) log "  drop-in tuning: $key already in $ETC/brain.env — left as it is (not taking the value in $src)" ;;
      SHADOWED) log "  drop-in tuning: $key in $src was never in effect (brain.env sets it, and wins) — not moved" ;;
      EMPTY) log "  drop-in tuning: $key in $src is empty — not moved" ;;
      PHONE) log "  $src in $ETC/brain.env reached phone calls too, and now does not: copied to $key so they keep their rate" ;;
      SKIP) warn "  drop-in setting $key in $src has no per-front-end form — not moved" ;;
      BAD) warn "  unreadable Environment= line at $key — skipped; check it by hand" ;;
      BACKUP) log "  $ETC/brain.env backed up to $key" ;;
      PARK)
        log "  $key: all it set is in $ETC/brain.env now — parked (it would reach phone calls too)"
        SUDO mv "$key" "$key.retired-pending"
        if [ "$DRY_RUN" != 1 ]; then DROPINS_PARKED+=("$key"); fi ;;
      KEEP) warn "  $key stays: it does more than the per-front-end settings, and now for phone calls too" ;;
    esac
  done <<< "$plan"
  SUDO systemctl daemon-reload
}
sudo_python() { if [ "$(id -u)" = 0 ]; then python3 -I "$@"; else sudo python3 -I "$@"; fi; }

# teaport-sip telephony (opt-in). The GPL C++ gateway (separate teaport-sip repo, NOT
# built or installed here — the binary is expected at $HOME/teaport-sip/build/teaport-sip).
# The calls themselves are teaport-brain's: its SIP front-end connects to the gateway's
# socket whenever the gateway is up. The unit is laid down but left INERT: it carries
# ConditionPathExists on the SIP config that `teaport sip configure` writes, so a default
# box never starts it. Configuring — which test-registers, writes the .conf (mode 600),
# then enables and starts the gateway — is what turns telephony on. This mirrors the
# Discord bridge's opt-in shape, minus the env/token wiring the CLI owns for SIP.
phase_sip() {
  log "sip telephony: installing the gateway unit (opt-in — 'teaport sip configure' turns it on)"
  sip_brain_detach
  sip_brain_retire
  render_unit teaport-sip.service.in teaport-sip.service
  SUDO systemctl daemon-reload
  # Deliberately NOT enabled/started here: the unit is gated on the SIP config, and
  # `teaport sip configure` registers a trunk, writes that config, then enables it. A
  # re-run on an already-configured box re-renders the unit but leaves its enabled
  # state alone, so repairing never silently turns telephony off.
  if systemctl is-active --quiet teaport-sip.service 2>/dev/null; then
    log "sip telephony: on — the restarted brain reconnects to the running gateway"
  else
    log "sip telephony: unit installed but inert — run 'teaport sip configure' (or --conf FILE for an existing gateway .conf) to register a SIP trunk and start it"
  fi
}

# The local audio bridge (opt-in): talk to the agent through a sound card on the box — a
# USB mic array with a speaker on its jack (brain/teaport_brain/local_audio.py). The unit is
# always laid down but INERT (ConditionPathExists on local-audio.env). Only
# TEAPORT_ENABLE_LOCAL_AUDIO=1 seeds that file and enables the unit. A repair without it
# leaves the enabled state alone: an enabled bridge is restarted onto the new brain venv,
# and one the operator turned off (systemctl disable --now teaport-local-audio) stays off.
# Wi-Fi setup (always laid down, started only on request): when the user says "set up
# Wi-Fi" at the box, the brain starts teaport-wifi-setup (brain/teaport_brain/
# wifi_setup.py), a temporary setup network teaport-ab12 with a page where a phone picks
# the network and types its password. Three system pieces make that work as the run user:
#   - the unit (never enabled; exits by itself) and its root-side steps, a small sh
#     script in /usr/local/lib/teaport (wifi-setup-net), so they do not need the venv;
#   - a polkit rule letting the run user scan for Wi-Fi networks, and nothing else: every
#     change goes through wifi_apply.py under sudo (packaging/wifi-setup/
#     50-teaport-wifi-setup.rules.in, packaging/deb/sudoers-sync);
#   - NM shared-mode DNS that answers every name with the box, so phones open the page.
#     Kept here in /usr/local/lib/teaport (root-owned: dnsmasq runs what a conf names) and
#     copied into /etc/NetworkManager/dnsmasq-shared.d only while the unit runs — NM gives
#     that directory to EVERY shared-mode dnsmasq, and dnsmasq cannot scope an option to
#     one connection. A tmpfiles.d line removes a copy a power cut left behind. Known
#     limit: another shared network started while setup runs answers 10.42.0.1 too.
# The setup network's password is the flash-time one in $ETC/wifi-setup.env
# (WIFI_SETUP_PASSWORD=<password>, printed on the paper insert; 8-63 letters, digits and
# a few symbols, e.g. k7mq-x4tn-p9wr) — written by the image / flashing step, never by
# this installer, so a repair leaves it alone. Without that file each setup makes a fresh
# random one, twelve characters in three groups of four like that example
# (wifi_setup.setup_password).
# wifi_setup_split_done -- after the two units are rendered (and systemd reloaded): the
# package's stopgap drop-in, which pointed the old unit at teaport-wifi-setup-net in place
# of its own root steps (postinst), has nothing left to do; and a setup run going on now
# may have been started by the old unit, whose root
# steps went with it, so its root side is brought up to take the rule and the captive DNS
# file down when it ends (up first clears what the old run put in, then puts it back).
# The package's other drop-in (WIFI_SETUP_HELPER_DROPIN) lifted the old unit's
# NoNewPrivileges= for sudo (wifi_apply.py); the new unit has none, so it goes too.
WIFI_SETUP_STOPGAP=/etc/systemd/system/teaport-wifi-setup.service.d/60-teaport-no-root-steps.conf
WIFI_SETUP_HELPER_DROPIN=/etc/systemd/system/teaport-wifi-setup.service.d/61-teaport-wifi-helper.conf
wifi_setup_split_done() {
  local f gone=
  for f in "$WIFI_SETUP_STOPGAP" "$WIFI_SETUP_HELPER_DROPIN"; do
    if [ -e "$f" ]; then SUDO rm -f "$f"; gone=1; fi
  done
  if [ -n "$gone" ]; then SUDO systemctl daemon-reload; fi
  if systemctl is-active --quiet teaport-wifi-setup.service 2>/dev/null; then
    SUDO systemctl start teaport-wifi-setup-net.service || warn "teaport-wifi-setup-net did not start: the port-80 rule of the setup running now stays until it is next run or the box restarts"
  fi
}
phase_wifi_setup() {
  if ! have nmcli || [ ! -x /usr/sbin/iptables ]; then
    log "wifi setup: needs NetworkManager (nmcli) and iptables (/usr/sbin/iptables) — skipped"
    return 0
  fi
  log "wifi setup: unit + polkit rule + captive DNS (runs only when asked)"
  have pkaction || warn "wifi setup: polkit not found — the run user cannot scan for Wi-Fi networks without it"
  # The root side in its own unit, which loads no /etc/teaport environment (see the unit).
  render_unit teaport-wifi-setup-net.service.in teaport-wifi-setup-net.service
  render_unit teaport-wifi-setup.service.in teaport-wifi-setup.service
  SUDO systemctl daemon-reload
  wifi_setup_split_done
  local rules=/etc/polkit-1/rules.d/50-teaport-wifi-setup.rules pkg="$HERE/packaging/wifi-setup" tmp
  if [ "$DRY_RUN" = 1 ]; then printf '  [dry-run] render %s -> %s\n' 50-teaport-wifi-setup.rules.in "$rules"
  else
    tmp="$(mktemp)"
    sed -e "s#@USER@#$RUN_USER#g" "$pkg/50-teaport-wifi-setup.rules.in" > "$tmp"
    SUDO install -D -m 0644 -o root -g root "$tmp" "$rules"
    rm -f "$tmp"
  fi
  SUDO install -D -m 0644 -o root -g root "$pkg/teaport-captive.conf" /usr/local/lib/teaport/teaport-captive.conf
  # The unit's root-side steps (port-80 rule, captive DNS, clean-up): sh, not the venv.
  SUDO install -D -m 0755 -o root -g root "$pkg/wifi-setup-net" /usr/local/lib/teaport/wifi-setup-net
  SUDO install -D -m 0644 -o root -g root "$pkg/teaport-wifi-setup.tmpfiles" /etc/tmpfiles.d/teaport-wifi-setup.conf
  # An earlier version of this phase installed the captive DNS file for good.
  if ! systemctl is-active --quiet teaport-wifi-setup 2>/dev/null; then
    SUDO rm -f /etc/NetworkManager/dnsmasq-shared.d/teaport-captive.conf
  fi
  # The setup page's teaport-ab12.local name; the captive page works without it.
  if ! have avahi-publish; then
    SUDO apt-get install -y avahi-utils \
      || warn "avahi-utils did not install — Wi-Fi setup works, but only via the captive page / 10.42.0.1"
  fi
  # NM's connectivity check, which tells the brain whether the box is online (the spoken
  # "set up Wi-Fi" works only offline: wifi_voice._box_online). Without one NM calls any
  # default route "full" and the brain treats the box as offline for good; Ubuntu ships
  # the check as its own package, which a minimal image can lack.
  local probe=network-manager-config-connectivity-ubuntu status
  status="$(dpkg-query -W -f='${Status}' "$probe" 2>/dev/null || true)"
  if ! contains "ok installed" "$status"; then
    if SUDO apt-get install -y "$probe"; then
      SUDO nmcli general reload conf || warn "NetworkManager did not reload its config — the connectivity check starts at the next reboot"
    else
      warn "$probe did not install — the box counts as offline, so \"set up Wi-Fi\" always starts setup instead of going to the assistant"
    fi
  fi
  SUDO systemctl daemon-reload
}

# The OLED face is not part of this installer: Teaspoon AI appliances come with it. A box
# that already has it keeps it (nothing here touches its files or units); the brain drives
# any display that serves the face socket (LOCAL_AUDIO_FACE_SOCK).
note_oled_face() {
  if [ "${TEAPORT_ENABLE_OLED_AVATAR:-0}" = 1 ]; then
    log "the OLED face is installed with the appliance, not by this installer — carrying on without it"
  fi
}

phase_local_audio() {
  render_unit teaport-local-audio.service.in teaport-local-audio.service
  SUDO systemctl daemon-reload
  if [ "${TEAPORT_ENABLE_LOCAL_AUDIO:-0}" != 1 ]; then
    if systemctl is-enabled --quiet teaport-local-audio.service 2>/dev/null; then
      log "local audio: on — restarting it onto the new brain"
      SUDO systemctl restart teaport-local-audio.service \
        || warn "teaport-local-audio did not restart — journalctl -u teaport-local-audio -n 30"
    else
      log "local audio: not enabled — skipped (TEAPORT_ENABLE_LOCAL_AUDIO=1 to talk through a USB mic array)"
    fi
    return 0
  fi
  { have arecord && have aplay; } || die "local audio needs alsa-utils (arecord/aplay): sudo apt install alsa-utils"
  log "local audio: enable (sound card -> brain /talk)"
  # The default device is a seed, so a device changed by hand or on the config page
  # survives a repair; one named in TEAPORT_LOCAL_AUDIO_DEVICE is an explicit answer and wins.
  local device="?LOCAL_AUDIO_DEVICE=hw:CARD=Array,DEV=0"
  if [ -n "${TEAPORT_LOCAL_AUDIO_DEVICE:-}" ]; then device="LOCAL_AUDIO_DEVICE=$TEAPORT_LOCAL_AUDIO_DEVICE"; fi
  write_env "$ETC/local-audio.env" "$device" "?LOCAL_AUDIO_CAPTURE_CHANNEL=0"
  SUDO systemctl enable teaport-local-audio.service
  # The unit does not fail on a missing card (the bridge retries the card itself): look
  # at its log for "card ready".
  SUDO systemctl restart teaport-local-audio.service \
    || warn "teaport-local-audio did not start — journalctl -u teaport-local-audio -n 30"
}

phase_verify() {
  log "verify"
  if [ "$DRY_RUN" = 1 ]; then log "(dry-run) would check engine :$ENGINE_PORT, brain :$BRAIN_PORT$([ -n "$AGENT_MODE" ] && echo ', front door :443, gateway->brain')"; return; fi
  # Engine loads its model in ~1 min (the --delay window); poll before giving up.
  local ok=1
  for i in $(seq 1 40); do contains ":$ENGINE_PORT " "$(ss -ltn 2>/dev/null || true)" && break; sleep 3; done
  contains ":$ENGINE_PORT " "$(ss -ltn 2>/dev/null || true)" || { warn "engine :$ENGINE_PORT not listening"; ok=0; }
  contains ":$BRAIN_PORT "  "$(ss -ltn 2>/dev/null || true)" || { warn "brain :$BRAIN_PORT not listening";  ok=0; }
  # Front door only exists when a gateway was fronted (phase_frontdoor).
  if [ -n "$AGENT_MODE" ]; then
    contains ":443 " "$(ss -ltn 2>/dev/null || true)" || { warn "front door :443 not listening — browser access is down"; ok=0; }
  fi
  # A host OpenClaw's gateway, behind that front door: Caddy listens on :443 whether or not
  # it is up. (agent_openclaw started it last; it can take a while to listen.)
  if [ "$AGENT_MODE" = openclaw ]; then
    for i in $(seq 1 20); do contains ":$GATEWAY_PORT " "$(ss -ltn 2>/dev/null || true)" && break; sleep 3; done
    contains ":$GATEWAY_PORT " "$(ss -ltn 2>/dev/null || true)" \
      || { warn "OpenClaw gateway :$GATEWAY_PORT not listening — Talk, the agent and memory recall are down (openclaw gateway status --deep)"; ok=0; }
  fi
  # A listening engine can still be prosody-degraded: without bin/g2p/ it runs
  # espeak-only G2P and only says so in one journal line. Check that line.
  local g2p_log; g2p_log="$(SUDO journalctl -u teaport-engine.service --since '-10 min' 2>/dev/null | grep -E 'TTS: dict G2P (ready|unavailable)' | tail -1 || true)"
  if contains "dict G2P unavailable" "$g2p_log"; then
    warn "engine is running WITHOUT the en-us G2P dict (espeak-only fallback — robotic prosody): $g2p_log"; ok=0
  fi
  local pos_log; pos_log="$(SUDO journalctl -u teaport-engine.service --since '-10 min' 2>/dev/null | grep -E 'TTS: POS tagger (ready|unavailable)' | tail -1 || true)"
  if contains "POS tagger unavailable" "$pos_log"; then
    warn "engine is running WITHOUT the POS tagger (homographs read in their default form): $pos_log"; ok=0
  fi
  local zh_log; zh_log="$(SUDO journalctl -u teaport-engine.service --since '-10 min' 2>/dev/null | grep -E 'TTS: Mandarin G2P (at|ready|unavailable)' | tail -1 || true)"
  if contains "Mandarin G2P unavailable" "$zh_log"; then
    warn "engine is running WITHOUT the Mandarin dict (the zf_/zm_ voices fall back to espeak, whose tones Kokoro cannot read): $zh_log"; ok=0
  fi
  # And unmarked: from 1.7, without bin/watermark/ (and with VOX_REQUIRE_WATERMARK=0 in
  # engine.env, or it would not be listening) it speaks with no AI watermark. The status
  # lines only, as engine_verify reads them (a banner follows a missing one).
  local wm_log; wm_log="$(SUDO journalctl -u teaport-engine.service --since '-10 min' 2>/dev/null | grep -E 'TTS: (AI watermark (on|off|unavailable)|watermark needs)' | tail -1 || true)"
  if contains "AI watermark unavailable" "$wm_log" || contains "AI watermark off" "$wm_log" || contains "watermark needs" "$wm_log"; then
    warn "engine is running WITHOUT the AI watermark (its speech goes out unmarked): $wm_log"; ok=0
  fi
  [ "$ok" = 1 ] && log "engine + brain$([ "$AGENT_MODE" = openclaw ] && echo ' + gateway') are up" || warn "something is not up — 'teaport doctor' / journalctl -u teaport-brain"
  [ "$AGENT_MODE" != openclaw ] || openclaw_secrets_audit
}

# openclaw_secrets_audit — OpenClaw's own check that no credential it knows of is plain text
# in its config or stores, and that every reference resolves (#544). A warning, never a
# stop: what it finds is said with where it is, never its value. One finding is known and
# only said: the brain's OpenRouter key in OpenClaw's auth store (an api-key profile), which
# is how OpenClaw keeps it when the brain shares it (agent_key, #281, `openclaw models auth
# paste-api-key`), with no reference for it there.
OPENCLAW_AUDIT_SECS=120
openclaw_secrets_audit() {
  local out rc=0 verdict
  # As root for another user, OpenClaw would audit root's own config, not the run user's.
  if [ "$(id -un)" != "$RUN_USER" ]; then
    warn "OpenClaw's secrets audit was not run: as $(id -un) it checks that user's OpenClaw, not $RUN_USER's (run openclaw secrets audit as $RUN_USER)"
    return 0
  fi
  # OpenClaw's audit reads openclaw.json, its stores and ~/.openclaw/.env, never the
  # gateway's systemd unit: a token left there (gateway_unit_token) is said here.
  # Only where the token is the installer's reference: with the owner's own ${VAR}, the
  # variable is where the gateway's token comes from.
  if [ "$(gateway_token_setup < "$RUN_HOME/.openclaw/openclaw.json" 2>/dev/null || true)" = ours ]; then
    local unitfiles out held skipped
    mapfile -t unitfiles < <(gateway_unit_files)
    out="$(gateway_unit_token check "$RUN_HOME" "${OPENCLAW_STATE_DIR:-$RUN_HOME/.openclaw}" "${unitfiles[@]}" 2>/dev/null)" \
      || out="skipped the gateway's systemd service (the check failed)"
    held="$(printf '%s\n' "$out" | grep -E '^(unit|env) ' | sed -E 's/^(unit|env) //' || true)"
    skipped="$(printf '%s\n' "$out" | grep -E '^skipped ' | sed 's/^skipped //' || true)"
    if [ -n "$held" ]; then
      warn "the gateway's service holds OPENCLAW_GATEWAY_TOKEN in plain text, which the agent can read and OpenClaw's audit does not check: ${held//$'\n'/, } (run the installer again as $RUN_USER, which takes it out where the token is a reference)"
    fi
    [ -z "$skipped" ] || warn "could not check the gateway's service for OPENCLAW_GATEWAY_TOKEN: ${skipped//$'\n'/, }"
  fi
  out="$(mktemp)"
  timeout --kill-after=10 "$OPENCLAW_AUDIT_SECS" "$OPENCLAW" secrets audit --check --json </dev/null >"$out" 2>/dev/null || rc=$?
  if [ "$rc" = 0 ]; then
    log "OpenClaw secrets audit: clean"
  elif [ "$rc" = 124 ] || [ "$rc" = 137 ]; then
    warn "OpenClaw's secrets audit did not finish in ${OPENCLAW_AUDIT_SECS} s: run it by hand (openclaw secrets audit)"
  else
    verdict="$(python3 -I -c '
import json, sys
try:
    d = json.load(open(sys.argv[1]))
    found = d["findings"]
except (OSError, ValueError, KeyError, TypeError):
    print("unreadable")
    sys.exit(0)
store = 0
for f in found if isinstance(found, list) else []:
    if not isinstance(f, dict):
        continue
    path = str(f.get("jsonPath", ""))
    plain = f.get("code") == "PLAINTEXT_FOUND"
    if (plain and f.get("provider") == "openrouter"
            and path.startswith("profiles.openrouter:") and path.endswith(".key")):
        store += 1
    else:
        print("-", f.get("code", "?"), "%s:%s" % (f.get("file", "?"), path), f.get("message", ""))
print("store", store)
' "$out" 2>/dev/null)" || verdict="unreadable"
    local others; others="$(printf '%s\n' "$verdict" | grep '^- ' || true)"
    if [ "$verdict" = unreadable ]; then
      warn "OpenClaw's secrets audit failed and its answer could not be read (openclaw secrets audit)"
    else
      local known=""
      case "$verdict" in
        *"store 0"*) ;;
        *) known=1; log "OpenClaw secrets audit: the OpenRouter key in OpenClaw's own auth store is plain text there, which the agent can read: OpenClaw keeps a key shared with it that way (TEAPORT_AGENT_SHARES_KEY)" ;;
      esac
      if [ -n "$others" ]; then
        printf '%s\n' "$others" | sed -e 's/^/    /' >&2
        warn "OpenClaw's secrets audit found the above (openclaw secrets audit): a credential the agent can read in plain text, or a reference that does not resolve"
      elif [ -z "$known" ]; then
        warn "OpenClaw's secrets audit failed with no finding (openclaw secrets audit)"
      fi
    fi
  fi
  rm -f "$out"
}

usage_footer() {
  log "done."
  if [ -n "$AGENT_MODE" ]; then
    # The Control UI needs the *gateway's* auth token — a different secret from GATEWAY_TOKEN,
    # which guards the brain's /talk. Without it the browser's WS connect is refused at
    # phase=auth_credentials_received ("gateway token missing") and no pairing request is ever
    # created, so the user lands on a page that silently never connects. Print the
    # authenticated URL rather than leaving them to find the token in openclaw.json.
    local url="https://$FRONTDOOR_HOST" octok=""
    # Read the token agent_openclaw already resolved and wrote, rather than re-parsing
    # openclaw.json here — one site owns where the token lives, so the two cannot drift.
    # NemoClaw keeps its gateway (and its token) inside the sandbox: nothing to fill in there.
    if [ "$AGENT_MODE" = openclaw ]; then
      if [ "$DRY_RUN" = 1 ]; then
        # --dry-run changes nothing, so its output is the transcript operators paste into bug
        # reports and CI logs. Show the URL's shape only: a real run's token at least reaches
        # just the operator who installed the box, while a pasted preview travels.
        octok="<gateway-token>"
      else
        octok="$(cat "$SECRETS/openclaw_token" 2>/dev/null || true)"
      fi
    fi
    # With the operator's certificate (#249) nothing needs accepting or installing.
    local accept=" (accept the one-time cert)"; if [ -n "$TLS_CERT" ]; then accept=""; fi
    if [ -n "$octok" ]; then
      printf '  browser: open %s/#token=%s from a LAN device%s.\n' "$url" "$octok" "$accept"
      printf '           the #token fragment authenticates you; it is never sent to the proxy.\n'
    else
      printf '  browser: open %s from a LAN device%s.\n' "$url" "$accept"
      if [ "$AGENT_MODE" = nemoclaw ]; then
        # The sandbox owns the OpenClaw CLI; there is no `openclaw` on the host to run.
        printf '           you will need the gateway auth token — see: %s %s exec -- openclaw dashboard --no-open\n' "$NEMOCLAW" "$SANDBOX"
      else
        # openclaw dashboard prints no token for a gateway whose token is a reference.
        # Only where the gateway reads it from that file: an owner's own token is not there.
        if [ "$(gateway_token_setup < "$RUN_HOME/.openclaw/openclaw.json" 2>/dev/null || true)" = ours ]; then
          printf '           you will need the gateway auth token: open %s/#token=<token>, the token in %s\n' "$url" "$SECRETS/openclaw_token"
          printf '           (missing or empty, the gateway does not start: run the installer again as %s)\n' "$RUN_USER"
        else
          printf '           you will need the gateway auth token: open %s/#token=<token>, with the token the gateway signs in with\n' "$url"
        fi
      fi
    fi
    # Phones need saying out loud. The mobile app cannot click through 'tls internal' the way
    # a browser can, so scanning the QR before installing the root just fails the TLS
    # handshake with nothing on screen to explain why. Order matters: cert, then scan.
    if [ -n "$TLS_CERT" ]; then
      printf '  phone:   '
    else
      printf '  phone:   install http://%s/teaport-ca.crt, then Settings > General > About >\n' "$FRONTDOOR_HOST"
      printf '           Certificate Trust Settings and switch on "%s"\n' "$FRONTDOOR_CA_NAME"
      printf '           (a separate step from installing it). then '
    fi
    if [ "$AGENT_MODE" = nemoclaw ]; then
      printf 'pair: %s %s exec -- openclaw qr\n' "$NEMOCLAW" "$SANDBOX"
    else
      printf 'pair: openclaw qr   (the code expires in 10 minutes)\n'
    fi
    printf '  next:    start a Talk session from the dashboard.\n'
  else
    # Voice-only has no gateway, so no dashboard and no front door to point at.
    printf '  next:    voice-only install — the brain listens on ws://127.0.0.1:%s/talk and nothing fronts it.\n' "$BRAIN_PORT"
    printf '           to add Talk: re-run with --install-agent (installs OpenClaw %s), or install NemoClaw and re-run.\n' "$(openclaw_spec)"
  fi
  cat <<EOF
  ops:     teaport status | teaport doctor | teaport logs [engine|brain]
EOF
}

# --only brain: the brain package, and nothing else (see the header). An appliance must
# already exist -- this updates one.
main_brain_only() {
  log "teaport installer — brain only  (prefix=$PREFIX$([ "$DRY_RUN" = 1 ] && echo ', DRY-RUN'))"
  if [ ! -d "$PREFIX" ] || ! systemctl cat teaport-brain.service >/dev/null 2>&1; then
    local msg="no installed appliance here ($PREFIX, teaport-brain.service) — --only brain updates one; run install.sh without it first"
    if [ "$DRY_RUN" = 1 ]; then warn "$msg"; else die "$msg"; fi
  fi
  # --only brain installs no system packages, and of the box's setup it touches only the
  # busy lamp's udev rule, the resolver's serve-stale drop-in and the ARP sysctl drop-in
  # (after the swap, below). The logs are not among them: a box no full run has set up
  # since setup_logs (no logrotate, or no journal drop-in) keeps its unrotated, uncapped
  # logs, so say so.
  if [ ! -x "$LOGROTATE_BIN" ] || [ ! -e "$JOURNAL_DROPIN" ] || [ ! -e "$JOURNAL_APPLIED" ]; then
    warn "logs may not be rotated or capped on this box yet (no logrotate, or no record of journald taking $JOURNAL_DROPIN): run install.sh without --only once"
  fi
  check_brain_source
  brain_deb_fetch
  wait_for_idle
  # Before the swap, never after: the new brain is the phone line's front-end itself, and
  # the old SIP brain must not be left running beside it. Its unit goes only once the swap
  # is verified; a rollback puts it back (see sip_brain_detach).
  sip_brain_detach
  # Before the new brain starts: a NemoClaw box's sandbox keeps its way to it (#477). An
  # old brain left in place ignores the line.
  brain_listen_seed
  # Kept right before the swap, nothing in between: a run that stops earlier (a wait that
  # gives up, a drop-in that cannot move) leaves the cache --rollback brain picks from as it
  # was, and the download stays in $STATE for the next try. brain_swap takes a package that
  # fails back out of the cache itself.
  brain_deb_keep
  brain_swap "$BRAIN_DEB_CACHED" --auto-rollback
  sip_brain_retire
  brain_retire_old_tools
  brain_retire_old_venvs
  install_busy_lamp   # only now: the swap has been verified
  install_dns_resilience
  install_arp_multihome
  brain_deb_prune
  log "done — brain updated to $BRAIN_DEB_NEW$([ "$DRY_RUN" = 1 ] && echo ' (dry-run: nothing changed)')"
  printf '  undo:    install.sh --rollback brain\n'
  printf '  check:   teaport doctor\n'
}

# --rollback brain: the package kept before the installed one (the newest other one in
# $BRAIN_DEBS), installed over it. The package being replaced stays kept, so a second
# --rollback goes back again.
main_rollback_brain() {
  log "teaport installer — brain rollback  (prefix=$PREFIX$([ "$DRY_RUN" = 1 ] && echo ', DRY-RUN'))"
  local cur target f
  cur="$(brain_package_version)"
  [ -n "$cur" ] || die "$BRAIN_PKG is not installed — there is nothing to roll back"
  target=""
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    if [ "$f" != "$(brain_deb_path "$cur")" ]; then target="$f"; break; fi
  done < <(ls -1t "$BRAIN_DEBS/${BRAIN_PKG}"_*.deb 2>/dev/null || true)
  [ -n "$target" ] || die "no earlier brain package is kept in $BRAIN_DEBS to roll back to (installed: $cur)"
  BRAIN_DEB="$target"
  BRAIN_DEB_NEW="$(dpkg-deb -f "$target" Version)"
  BRAIN_DEB_CACHED="$target"
  # A release from before the SIP front-end moved into teaport-brain (#58) has no phone
  # line of its own; no package predates it, so there is nothing to warn about here.
  # Not --auto-rollback: rolling back a rollback is what the next --rollback is for, and
  # doing it unasked would hide the failure.
  brain_swap "$target" ""
  log "done — brain rolled back to $BRAIN_DEB_NEW (run --rollback brain again to undo)"
}

# --only engine: the engine's files from the manifest and its unit from this checkout, and
# nothing else (see the header). An engine must already be installed: this updates one.
main_engine_only() {
  log "teaport installer — engine only  (prefix=$PREFIX, manifest=$MANIFEST_URL$([ "$DRY_RUN" = 1 ] && echo ', DRY-RUN'))"
  brain_tree_needed "--only engine"   # the engine's restart takes the brain with it
  if [ ! -f "$PREFIX/bin/voxtral" ] || ! systemctl cat teaport-engine.service >/dev/null 2>&1; then
    local msg="no installed engine here ($PREFIX/bin/voxtral, teaport-engine.service) — --only engine updates one; run install.sh without --only first"
    if [ "$DRY_RUN" = 1 ]; then warn "$msg"; else die "$msg"; fi
  fi
  # A masked unit stays masked (render_unit, #199), so the restart and check that decide the
  # swap could not run: say so before anything is downloaded.
  if [ "$(readlink "$ENGINE_UNIT" 2>/dev/null || true)" = /dev/null ]; then
    local masked="teaport-engine.service is masked on this machine — --only engine would install an engine nothing starts; systemctl unmask teaport-engine.service first"
    if [ "$DRY_RUN" = 1 ]; then warn "$masked"; else die "$masked"; fi
  fi
  # Before anything is downloaded: render_unit would only find it missing after the swap.
  [ -f "$HERE/systemd/teaport-engine.service.in" ] || die "missing unit template: $HERE/systemd/teaport-engine.service.in"
  check_brain_source   # this checkout's freshness, in what --only engine installs (ENGINE_ONLY_PATHS)
  license_file_check "$PREFIX/bin/voxtral" || true   # before anything changes (as a full run)
  fetch_manifest
  eula_gate
  l4t_gate --plan
  if [ "$DRY_RUN" = 1 ]; then
    printf '  [dry-run] check espeak-ng, libopenblas.so.0 and libcudnn.so.9 are installed (--only engine installs no packages)\n'
  else
    engine_libs_check " — --only engine installs no system packages; run install.sh without --only, which does"
  fi
  # A changed model stages beside the live one (Voxtral is ~4.4GB) and a kept copy can
  # hold the old one: warned before anything is fetched, as the full run warns at 15GB.
  local freegb; freegb="$(df -Pk "$PREFIX" 2>/dev/null | awk 'NR==2{print int($4/1048576)}')" || true
  [ -n "$freegb" ] && [ "$freegb" -lt 10 ] && warn "only ${freegb}GB free at $PREFIX (a new model stages beside the live one, ~4.4GB for Voxtral; an old copy in $ENGINE_ROLLBACKS can go to make room)"
  phase_engine
  # The binary that will run: the staged one when it is new (its license checks below too).
  local next="$PREFIX/bin/voxtral"
  if contains " bin/voxtral " "$ENGINE_CHANGED "; then next="$ENGINE_STAGE/bin/voxtral"; LICENSE_FILE_CHECKED=0; fi
  license_file_check "$next" --now
  # engine.env before the swap: a key added now changes nothing for the engine that is
  # running (it read its environment when it started), and a file that cannot be read stops
  # the run before anything has moved. The value for a missing KOKORO_RESERVE_FPT depends
  # on the agent, as in phase_services.
  detect_agent
  engine_env_lines
  # Before anything changes: a wait that gives up leaves engine.env as it was too.
  wait_for_idle
  log "engine.env: only the keys it lacks are added; a value already there stays"
  env_add_missing "$ETC/engine.env" "${ENGINE_ENV[@]}"
  # The key before the swap, so an engine that enforces it starts with it: computed and checked
  # by the binary that will run.
  license_key "$next"
  engine_swap
  manifest_take "$MF" engine models
  engine_record "$(mget engine.release)"
  log "done — engine $(mget engine.release 2>/dev/null || echo '?') from $MANIFEST_URL$([ "$DRY_RUN" = 1 ] && echo ' (dry-run: nothing changed)')"
  if [ -n "$ENGINE_KEPT" ] || [ "$DRY_RUN" = 1 ]; then printf '  undo:    install.sh --rollback engine\n'; fi
  printf '  check:   teaport doctor\n'
}

# --only license: the license key alone (license_key), for the installed engine: asked for or
# renewed, or with --license-file the customer's installed. No manifest, no download, no
# restart: a running engine reads a replaced license.json at its next connection.
main_license_only() {
  log "teaport installer — engine license key  (prefix=$PREFIX$([ "$DRY_RUN" = 1 ] && echo ', DRY-RUN'))"
  if [ ! -f "$PREFIX/bin/voxtral" ]; then
    local msg="no installed engine here ($PREFIX/bin/voxtral) — run install.sh without --only first"
    if [ "$DRY_RUN" = 1 ]; then warn "$msg"; else die "$msg"; fi
  fi
  if [ "$DRY_RUN" != 1 ]; then sudo_ready "install the engine license key"; fi
  license_key "$PREFIX/bin/voxtral"
  log "done$([ "$DRY_RUN" = 1 ] && echo ' (dry-run: nothing changed)')"
  printf '  check:   teaport status\n'
}

# --rollback engine: the newest engine kept in $ENGINE_ROLLBACKS goes live again, with the
# unit it ran under. The one it replaces is kept the same way first, so the next
# --rollback engine undoes this one. No automatic rollback of the rollback (as with the
# brain): a failure is said, and the next --rollback is how to go back.
main_rollback_engine() {
  log "teaport installer — engine rollback  (prefix=$PREFIX$([ "$DRY_RUN" = 1 ] && echo ', DRY-RUN'))"
  brain_tree_needed "--rollback engine"
  local target="" rel replacing=""
  # A swap that was stopped half way: putting back the engine before it IS the rollback.
  if [ -f "$ENGINE_SWAP_MARK" ]; then
    target="$(cat "$ENGINE_SWAP_MARK" 2>/dev/null || true)"; target="${target:-the engine before an interrupted swap}"
  else
    target="$(engine_rollback_target)" || die "no previous engine to roll back to (nothing kept in $ENGINE_ROLLBACKS)"
  fi
  log "rolling the engine back to ${target##*/}"
  if [ "$DRY_RUN" != 1 ]; then sudo_ready "roll the engine back"; fi
  # Renames into bin/, models/ and $PREFIX: theirs to own, as phase_engine leaves them.
  if [ -f "$ENGINE_SWAP_MARK" ]; then
    engine_swap_recover
  else
    # Keep what the rollback replaces (a model the kept engine has, too), so that a second
    # --rollback engine undoes this one whole.
    for rel in "${ENGINE_FILES[@]}" "${ENGINE_MODELS[@]}"; do [ ! -f "$target/$rel" ] || replacing="$replacing $rel"; done
    engine_keep_live "$replacing"
    # The renames back are one per file, as in a swap: marked the same way, so a run stopped
    # among them is put back whole (to the engine kept just now) by the next one.
    if [ "$DRY_RUN" != 1 ] && [ -n "$ENGINE_KEPT" ]; then printf '%s\n' "$ENGINE_KEPT" | SUDO tee "$ENGINE_SWAP_MARK" >/dev/null; fi
    engine_restore "$target"
    if [ "$DRY_RUN" != 1 ]; then SUDO rm -f "$ENGINE_SWAP_MARK"; fi
  fi
  SUDO systemctl daemon-reload
  if [ "$DRY_RUN" = 1 ]; then
    printf '  [dry-run] restart teaport-engine.service, verify it listens on :%s and stays up\n' "$ENGINE_PORT"
  else
    engine_dropins_note
    engine_restart || die "the engine did not come back on ${target##*/} — see: journalctl -u teaport-engine -n 100 (run --rollback engine again to undo)"
  fi
  engine_prune
  log "done — engine rolled back to ${target##*/} (run --rollback engine again to undo)"
}

main() {
  installer_lock
  own_install_trees
  if [ "$ROLLBACK" = brain ]; then main_rollback_brain; return; fi
  if [ "$ROLLBACK" = engine ]; then main_rollback_engine; return; fi
  if [ "$ONLY" = brain ]; then main_brain_only; return; fi
  if [ "$ONLY" = engine ]; then main_engine_only; return; fi
  if [ "$ONLY" = license ]; then main_license_only; return; fi
  log "teaport installer  (prefix=$PREFIX, manifest=$MANIFEST_URL$([ "$DRY_RUN" = 1 ] && echo ', DRY-RUN'))"
  # A --license-file the installed engine refuses stops the run before anything changes; with
  # no engine yet (or one before license keys) the one phase_engine downloads checks it.
  if [ -f "$PREFIX/bin/voxtral" ]; then license_file_check "$PREFIX/bin/voxtral" || true; fi
  # The manifest pins the license version/text, so fetch it first; the gate
  # still runs before any phase touches the system.
  fetch_manifest
  eula_gate
  phase_preflight
  if [ "$INSTALL_AGENT" = openclaw ]; then install_agent; fi
  # Which agent is here (no phase after this installs one: install_agent did, if asked), then the
  # front door's names, and the operator's certificate checked, before anything is
  # installed: phase_agent gives the name to OpenClaw, phase_services writes brain.env.
  # Only an install with an agent has a front door (phase_frontdoor).
  detect_agent
  check_openclaw_version
  if [ -n "$AGENT_MODE" ]; then resolve_frontdoor
  elif [ -n "$TLS_CERT" ]; then warn "TEAPORT_TLS_CERT is ignored: a voice-only install has no front door"; fi
  phase_sysdeps
  phase_engine
  # A new engine checks the license file again, whatever the old one said of it.
  if contains " bin/voxtral " "$ENGINE_CHANGED "; then LICENSE_FILE_CHECKED=0; fi
  license_file_check "$PREFIX/bin/voxtral" --now
  phase_brain
  install_busy_lamp
  install_dns_resilience
  install_arp_multihome
  phase_credentials   # before phase_agent: a host OpenClaw's memory embeddings use the brain's key
  phase_agent
  phase_sip        # renders the SIP units only; before phase_services, whose one restart uses them
  phase_services
  phase_frontdoor
  phase_bridge
  phase_local_audio
  phase_wifi_setup
  note_oled_face
  phase_verify
  usage_footer
}

main "$@"
