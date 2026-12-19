#!/usr/bin/env python3
# test_install_frontdoor.py — install.sh's front-door names and certificates (#251, #249).
#
# The box's identifier (box_id), the front door's host and its local CA's name
# (resolve_frontdoor, frontdoor_name_taken), the operator's own certificate
# (check_own_cert) and the Caddyfile that serves one or the other (write_caddyfile), the
# modes of the files Caddy and apt read (write_root, install_caddy_apt: #199), and the
# box's own host name and /etc/hosts line (set_box_hostname, #507).
#
# The functions are taken out of install.sh as they are and run by bash with the commands
# around them stubbed (sudo runs the command itself, getent and hostname answer from the
# test), against a temp dir; certificates are real ones made with openssl. With a caddy
# binary on PATH (or CADDY_BIN), both Caddyfiles are also checked by `caddy adapt`.
# Nothing outside a temp dir is touched.
#
# Run: python test_install_frontdoor.py   (or via pytest test_suite.py)
#
import os
import pathlib
import shutil
import subprocess

import appliance
from tempdirs import tempdir

INSTALL = pathlib.Path(__file__).resolve().parents[2] / "install.sh"

STUBS = r'''
set -euo pipefail
DRY_RUN=0 BRAIN_PORT=7861 GATEWAY_PORT=18789 SETTINGS_PORT=8443 ETC="$T/etc" CADDY_PKI="$T/pki" CADDYFILE="$T/Caddyfile"
FRONTDOOR_HOST="${TEAPORT_HOST:-teaport.local}" FRONTDOOR_CA_NAME=""
TLS_CERT="${TEAPORT_TLS_CERT:-}" TLS_KEY="${TEAPORT_TLS_KEY:-}" REGENERATE_CA="${TEAPORT_REGENERATE_CA:-0}"
log()  { printf 'LOG %s\n' "$*"; }
warn() { printf 'WARN %s\n' "$*"; }
die()  { printf 'DIE %s\n' "$*"; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }
contains() { case "$2" in *"$1"*) return 0 ;; *) return 1 ;; esac; }
sudo() { "$@"; }
# SUDO install writes as install does, the -m mode set whatever the umask, and is kept in
# $T/installs (one whose destination is $INSTALL_FAILS fails); tee is left to the umask,
# as sudo's tee is.
SUDO() {
  case "$1" in
    tee) shift; command tee "$@" >/dev/null ;;
    install)
      printf '%s\n' "$*" >> "$T/installs"
      if [ "${@: -1}" = "${INSTALL_FAILS:-}" ]; then return 1; fi
      local src="${@: -2:1}" dest="${@: -1}" mode="" prev="" a
      for a in "$@"; do if [ "$prev" = -m ]; then mode="$a"; fi; prev="$a"; done
      mkdir -p "$(dirname "$dest")"; cat "$src" > "$dest"; chmod "$mode" "$dest" ;;
    *) "$@" ;;
  esac
}
read_env_file() { cat "$1" 2>/dev/null || true; }
timeout() { shift; "$@"; }
# mDNS: $T/mdns holds the addresses <host> resolves to, one per line; none, it does not.
getent() { [ -s "$T/mdns" ] || return 2; while read -r a; do printf "%s STREAM %s\n" "$a" "$2"; done < "$T/mdns"; }
hostname() { printf '192.168.1.105 192.168.1.234 \n'; }
# hostnamectl: the static name is $T/hostname; set-hostname is logged to $T/hostnamectl
# and fails when $T/hostnamectl-fails exists.
HOSTS_FILE="$T/hosts"
hostnamectl() {
  case "$1" in
    --static) cat "$T/hostname" 2>/dev/null || true ;;
    set-hostname) echo "$2" >> "$T/hostnamectl"; [ ! -e "$T/hostnamectl-fails" ] || return 1
                  echo "$2" > "$T/hostname" ;;
  esac
}
'''


def _fn(name: str) -> str:
    """One function's text out of install.sh, from `name() {` to its closing brace."""
    lines = INSTALL.read_text().splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith(f"{name}() {{"))
    end = next(i for i in range(start, len(lines)) if lines[i] == "}")
    return "\n".join(lines[start:end + 1]) + "\n"


FNS = ("env_value", "box_id", "frontdoor_name_taken", "resolve_frontdoor", "host_name_ok", "check_own_cert", "write_root",
       "write_caddyfile", "reissue_short_intermediate", "install_caddy_apt", "set_box_hostname")
# The lifetimes, as install.sh sets them.
LIFETIMES = next(ln for ln in INSTALL.read_text().splitlines() if ln.startswith("LEAF_LIFETIME="))
LOCAL_TLS = ("    tls {\n        issuer internal {\n            lifetime 365d\n        }\n    }")


def _run(tmp, script, env=None):
    body = STUBS + LIFETIMES + "\n" + "".join(_fn(f) for f in FNS) + script
    e = {**os.environ, "T": str(tmp), "SYSFS_NET": str(pathlib.Path(tmp, "net")), **(env or {})}
    for k in ("TEAPORT_HOST", "TEAPORT_TLS_CERT", "TEAPORT_TLS_KEY", "TEAPORT_REGENERATE_CA"):
        if k not in (env or {}):
            e.pop(k, None)  # unset, as on a plain re-run
    p = subprocess.run(["bash", "-c", body], capture_output=True, text=True, env=e)
    return p.returncode, p.stdout + p.stderr


def _iface(tmp, name, mac, wireless=False, device=True):
    d = pathlib.Path(tmp, "net", name)
    d.mkdir(parents=True)
    (d / "address").write_text(mac + "\n")
    if wireless:
        (d / "wireless").mkdir()
    if device:
        (d / "device").mkdir()


def _box(tmp):
    """A box like the appliance: wired, docker, and Wi-Fi ending 9e35."""
    _iface(tmp, "docker0", "02:42:ac:11:00:01", device=False)
    _iface(tmp, "enP8p1s0", "48:b0:2d:00:11:22")
    _iface(tmp, "wlP1p1s0", "F8:3D:C6:1F:9E:35", wireless=True)


def _cert(tmp, name, cn, sans=("teaport.local",), days=30, key=None):
    """A self-signed certificate (and its key unless `key` names one to reuse)."""
    crt, k = pathlib.Path(tmp, f"{name}.crt"), key or pathlib.Path(tmp, f"{name}.key")
    args = ["openssl", "req", "-x509", "-nodes", "-utf8", "-subj", f"/CN={cn}", "-out", str(crt)]
    if key:
        args += ["-key", str(k)]
    else:
        args += ["-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-keyout", str(k)]
    args += ["-days", str(days)]
    if sans:
        args += ["-addext", "subjectAltName=" + ",".join(f"DNS:{s}" for s in sans)]
    subprocess.run(args, check=True, capture_output=True)
    return crt, k


def _resolved(out):
    return dict(ln.split("=", 1) for ln in out.splitlines() if ln.startswith(("HOST=", "CA=")))


RESOLVE = 'resolve_frontdoor; echo "HOST=$FRONTDOOR_HOST"; echo "CA=$FRONTDOOR_CA_NAME"\n'


def test_the_box_id_is_the_end_of_the_wifi_mac():
    # The digits Wi-Fi setup names its network by (teaport-9e35), whatever order sysfs
    # lists the interfaces in; a box with no Wi-Fi takes a wired one, never a virtual one.
    t = tempdir()
    _box(t)
    assert _run(t, "box_id\n") == (0, "9e35\n")
    t = tempdir()
    _iface(t, "docker0", "02:42:ac:11:00:01", device=False)
    _iface(t, "can0", "", device=True)
    _iface(t, "eth0", "48:b0:2d:00:ab:CD")
    assert _run(t, "box_id\n") == (0, "abcd\n")
    t = tempdir()
    pathlib.Path(t, "net").mkdir()
    assert _run(t, "box_id\n") == (0, "0000\n")


def test_a_lone_box_is_teaport_local_and_names_a_new_ca_for_itself():
    t = tempdir()
    _box(t)
    rc, out = _run(t, RESOLVE)
    assert rc == 0, out
    assert _resolved(out) == {"HOST": "teaport.local", "CA": "Teaport 9e35 Local Authority"}
    # Its own address answering is still a lone box (a re-run on a working box).
    pathlib.Path(t, "mdns").write_text("192.168.1.234\n")
    assert _resolved(_run(t, RESOLVE)[1])["HOST"] == "teaport.local"


def test_a_second_box_on_the_network_takes_its_own_name():
    t = tempdir()
    _box(t)
    pathlib.Path(t, "mdns").write_text("192.168.1.77\n")
    rc, out = _run(t, RESOLVE)
    assert rc == 0, out
    assert _resolved(out)["HOST"] == "teaport-9e35.local"
    assert "another box already answers to teaport.local" in out


def test_the_name_an_earlier_run_settled_on_stays_unless_taken_and_teaport_host_wins():
    # Devices already use the box's name: a re-run keeps it, unless another box answers to
    # it, when it never reached this box anyway (two boxes installed before #251 both saved
    # teaport.local). TEAPORT_HOST, said out loud, always wins.
    t = tempdir()
    _box(t)
    pathlib.Path(t, "etc").mkdir()
    pathlib.Path(t, "etc", "brain.env").write_text(
        "BRAIN_PORT=7861\nTEAPORT_FRONTDOOR_HOST=teaport-9e35.local\n")
    assert _resolved(_run(t, RESOLVE)[1])["HOST"] == "teaport-9e35.local"
    pathlib.Path(t, "mdns").write_text("192.168.1.77\n")
    assert _resolved(_run(t, RESOLVE)[1])["HOST"] == "teaport-9e35.local"
    pathlib.Path(t, "etc", "brain.env").write_text("TEAPORT_FRONTDOOR_HOST=teaport.local\n")
    assert _resolved(_run(t, RESOLVE)[1])["HOST"] == "teaport-9e35.local"
    pathlib.Path(t, "mdns").write_text("192.168.1.234\n")
    assert _resolved(_run(t, RESOLVE)[1])["HOST"] == "teaport.local"
    out = _run(t, RESOLVE, {"TEAPORT_HOST": "kitchen.local"})[1]
    assert _resolved(out)["HOST"] == "kitchen.local"
    out = _run(t, RESOLVE, {"TEAPORT_HOST": "Kitchen.LOCAL"})[1]
    assert _resolved(out)["HOST"] == "kitchen.local"
    # A saved name written with capitals is lowercased too, so it stays an mDNS name.
    pathlib.Path(t, "etc", "brain.env").write_text("TEAPORT_FRONTDOOR_HOST=Teaport.LOCAL\n")
    assert _resolved(_run(t, RESOLVE)[1])["HOST"] == "teaport.local"  # this box answers
    # A DNS name is not second-guessed: it may resolve to a proxy, not to this box.
    pathlib.Path(t, "etc", "brain.env").write_text("TEAPORT_FRONTDOOR_HOST=box.example.com\n")
    assert _resolved(_run(t, RESOLVE)[1])["HOST"] == "box.example.com"


def test_a_saved_name_is_read_as_systemd_reads_it_quotes_and_all():
    # The factory writes TEAPORT_FRONTDOOR_HOST='teaport-ab12.local' (single-quoted, as
    # systemd's EnvironmentFile= takes it). Read with the quotes on, the name was "not a
    # host name": avahi went on publishing teaport.local while the Caddyfile and the
    # pairing QR code said teaport-ab12.local, a name nothing answered to.
    t = tempdir()
    _box(t)
    pathlib.Path(t, "etc").mkdir()
    for line in ("TEAPORT_FRONTDOOR_HOST='teaport-ab12.local'", 'TEAPORT_FRONTDOOR_HOST="teaport-ab12.local"',
                 "TEAPORT_FRONTDOOR_HOST= 'Teaport-AB12.local' ",
                 "TEAPORT_FRONTDOOR_HOST=teaport.local\nTEAPORT_FRONTDOOR_HOST='teaport-ab12.local'"):
        pathlib.Path(t, "etc", "brain.env").write_text(line + "\n")
        rc, out = _run(t, RESOLVE)
        assert rc == 0 and _resolved(out)["HOST"] == "teaport-ab12.local", (line, out)
        assert "ignoring" not in out, (line, out)


def test_a_saved_name_that_is_not_a_host_name_is_ignored_and_teaport_host_refused():
    # brain.env is the config page's to write, on the run user's behalf; the name goes into
    # root's sed (avahi) and the Caddyfile. Whatever the locale sudo passes on.
    t = tempdir()
    _box(t)
    pathlib.Path(t, "etc").mkdir()
    for loc in ("en_US.UTF-8", "C.UTF-8"):
        for bad in ("x;id>/tmp/p|e;s|a|b.local", "bøx.local", "a b.local", "x}.local"):
            pathlib.Path(t, "etc", "brain.env").write_text(f"TEAPORT_FRONTDOOR_HOST={bad}\n")
            rc, out = _run(t, RESOLVE, {"LC_ALL": loc})
            assert rc == 0 and _resolved(out)["HOST"] == "teaport.local", (loc, bad, out)
            assert "ignoring TEAPORT_FRONTDOOR_HOST" in out, (loc, bad, out)
        pathlib.Path(t, "etc", "brain.env").write_text("")
        rc, out = _run(t, RESOLVE, {"LC_ALL": loc, "TEAPORT_HOST": "bøx.local"})
        assert rc != 0 and "HOST=" not in out, (loc, out)


def test_an_existing_ca_keeps_its_name_unless_it_is_regenerated():
    # Caddy names a root only when it makes one: the pages must name the root the box
    # has, and a regenerate makes a new one under this box's name.
    t = tempdir()
    _box(t)
    pki = pathlib.Path(t, "pki")
    pki.mkdir()
    crt, _ = _cert(t, "root", "Caddy Local Authority - 2026 ECC Root", sans=())
    shutil.copy(crt, pki / "root.crt")
    assert _resolved(_run(t, RESOLVE)[1])["CA"] == "Caddy Local Authority"
    out = _run(t, RESOLVE, {"TEAPORT_REGENERATE_CA": "1"})[1]
    assert _resolved(out)["CA"] == "Teaport 9e35 Local Authority"
    # A root named some other way is named as it is, commas and all.
    _cert(t, "root", "B\u00fcro box\\, 2nd floor CA", sans=())
    shutil.copy(pathlib.Path(t, "root.crt"), pki / "root.crt")
    assert _resolved(_run(t, RESOLVE)[1])["CA"] == "B\u00fcro box, 2nd floor CA"


def test_a_name_too_long_for_the_qr_code_is_warned_about():
    t = tempdir()
    _box(t)
    out = _run(t, RESOLVE, {"TEAPORT_HOST": "a" * 31 + ".local"})[1]
    assert "longer than 36 characters" in out
    assert "longer than" not in _run(t, RESOLVE, {"TEAPORT_HOST": "a" * 30 + ".local"})[1]


def test_the_operators_certificate_is_checked_before_anything_is_installed():
    t = tempdir()
    _box(t)
    crt, key = _cert(t, "good", "box.example.com", sans=("box.example.com",))
    good = {"TEAPORT_HOST": "box.example.com", "TEAPORT_TLS_CERT": str(crt),
            "TEAPORT_TLS_KEY": str(key)}
    rc, out = _run(t, RESOLVE, good)
    assert rc == 0 and "WARN" not in out, out
    # Given a certificate, the name comes from it: no mDNS rename.
    pathlib.Path(t, "mdns").write_text("192.168.1.77\n")
    rc, out = _run(t, RESOLVE, {**good, "TEAPORT_HOST": ""})
    assert rc == 1 and "is not issued for teaport.local" in out, out
    _, other_key = _cert(t, "other", "x")
    cases = {
        "relative": ({**good, "TEAPORT_TLS_CERT": "good.crt"}, "must be absolute paths"),
        "spaces": ({**good, "TEAPORT_TLS_CERT": "/a b/c.crt"}, "with spaces"),
        "missing": ({**good, "TEAPORT_TLS_KEY": str(key) + ".gone"}, "does not exist"),
        "not a cert": ({**good, "TEAPORT_TLS_CERT": str(key)}, "is not a PEM certificate"),
        "wrong key": ({**good, "TEAPORT_TLS_KEY": str(other_key)}, "is not the private key"),
        "wrong host": ({**good, "TEAPORT_HOST": "teaport.example.com"}, "is not issued for"),
    }
    for name, (env, says) in cases.items():
        rc, out = _run(t, RESOLVE, env)
        assert rc == 1 and says in out, (name, out)
    crt, _ = _cert(t, "soon", "box.example.com", sans=("box.example.com",), days=3, key=key)
    rc, out = _run(t, RESOLVE, {**good, "TEAPORT_TLS_CERT": str(crt)})
    assert rc == 0 and "expires within 7 days" in out, out


def test_a_rerun_keeps_the_operators_certificate_until_told_otherwise():
    # Re-running is the repair action: without TEAPORT_TLS_CERT it keeps the certificate the
    # Caddyfile serves (and checks it again); TEAPORT_TLS_CERT= (empty) goes back to the
    # box's own.
    t = tempdir()
    _box(t)
    crt, key = _cert(t, "good", "box.example.com", sans=("box.example.com",))
    pathlib.Path(t, "etc").mkdir()
    pathlib.Path(t, "etc", "brain.env").write_text("TEAPORT_FRONTDOOR_HOST=box.example.com\n")
    _caddyfile(t, {"TEAPORT_TLS_CERT": str(crt), "TEAPORT_TLS_KEY": str(key)})
    show = 'echo "CERT=$TLS_CERT KEY=$TLS_KEY"\n'
    rc, out = _run(t, RESOLVE + show)
    assert rc == 0 and f"CERT={crt} KEY={key}" in out, out
    assert "keeping the front door's certificate" in out
    rc, out = _run(t, RESOLVE + show, {"TEAPORT_TLS_CERT": "", "TEAPORT_TLS_KEY": ""})
    assert rc == 0 and "CERT= KEY=" in out, out
    # Either one set, even empty, is the operator speaking: nothing is read back.
    rc, out = _run(t, RESOLVE + show, {"TEAPORT_TLS_KEY": ""})
    assert rc == 0 and "CERT= KEY=" in out, out
    key.unlink()  # kept, so checked again: a vanished key stops the re-run
    rc, out = _run(t, RESOLVE)
    assert rc == 1 and "does not exist" in out and "TEAPORT_TLS_CERT= TEAPORT_TLS_KEY=" in out, out


def test_a_passphrase_key_is_refused_without_a_prompt():
    t = tempdir()
    _box(t)
    crt, key = _cert(t, "good", "box.example.com", sans=("box.example.com",))
    enc = pathlib.Path(t, "enc.key")
    subprocess.run(["openssl", "pkey", "-in", str(key), "-out", str(enc), "-aes256",
                    "-passout", "pass:secret"], check=True, capture_output=True)
    p = subprocess.run(["bash", "-c", STUBS + "".join(_fn(f) for f in FNS) + RESOLVE],
                       capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30,
                       env={**os.environ, "T": str(t), "SYSFS_NET": str(pathlib.Path(t, "net")),
                            "TEAPORT_HOST": "box.example.com", "TEAPORT_TLS_CERT": str(crt),
                            "TEAPORT_TLS_KEY": str(enc)})
    assert p.returncode == 1 and "has a passphrase" in p.stdout, p.stdout + p.stderr


def _caddyfile(t, env=None):
    rc, out = _run(t, 'FRONTDOOR_CA_NAME="Teaport 9e35 Local Authority"; '
                      'write_caddyfile "$T/Caddyfile"\n', env)
    assert rc == 0, out
    return pathlib.Path(t, "Caddyfile").read_text()


def _adapt(path):
    caddy = os.environ.get("CADDY_BIN") or shutil.which("caddy")
    if not caddy:
        return None
    p = subprocess.run([caddy, "adapt", "--config", str(path), "--adapter", "caddyfile"],
                       capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    return p.stdout


def test_the_caddyfile_names_the_ca_and_serves_one_certificate_or_the_other():
    t = tempdir()
    local = _caddyfile(t)
    lines = [ln for ln in local.splitlines() if ln.strip() and not ln.startswith("#")]
    assert lines[0] == "{"  # Caddy's global options come first or not at all
    assert '            name "Teaport 9e35 Local Authority"' in local
    # Long-lived: the OpenClaw apps pin the site certificate itself, and Caddy's 12-hour
    # leaves stopped the iPhone app with "Gateway certificate changed" every 8 hours.
    assert LOCAL_TLS in local and "tls internal" not in local
    assert "            intermediate_lifetime 1095d" in local
    # The box never trusts its own CA (#561): installing it takes root, which User=caddy
    # lacks -- a refused sudo and an error at every boot.
    assert "    skip_install_trust" in local
    # The owner's Settings (#279) on an origin of its own: its own site on its own port,
    # and only a redirect to it from the gateway's site and from plain http.
    settings_site = local[local.index("teaport.local:8443 {"):]
    assert "reverse_proxy 127.0.0.1:7861" in settings_site and "respond 404" in settings_site
    assert local.count("redir https://{host}:8443{uri}") == 2
    adapted = _adapt(pathlib.Path(t, "Caddyfile"))
    if adapted is not None:
        assert '"name":"Teaport 9e35 Local Authority"' in adapted
        assert '"intermediate_lifetime":' in adapted and '"lifetime":' in adapted
        assert '"install_trust":false' in adapted
    own = _caddyfile(t, {"TEAPORT_TLS_CERT": "/etc/teaport/tls/fullchain.pem",
                         "TEAPORT_TLS_KEY": "/etc/teaport/tls/key.pem"})
    assert '    tls "/etc/teaport/tls/fullchain.pem" "/etc/teaport/tls/key.pem"' in own
    assert "issuer internal" not in own
    # Everything else is the same: /p/*, the CA download on both blocks.
    assert own.replace('    tls "/etc/teaport/tls/fullchain.pem" "/etc/teaport/tls/key.pem"',
                       LOCAL_TLS) == local
    adapted = _adapt(pathlib.Path(t, "Caddyfile"))
    if adapted is not None:
        assert "/etc/teaport/tls/fullchain.pem" in adapted


INSTALL_0644 = "install -D -m 0644 -o root -g root"


def test_the_caddyfile_is_roots_and_0644_whatever_the_umask():
    # The package's caddy.service runs Caddy as User=caddy. Through tee, sudo's umask set
    # the mode, and under 077 a new Caddyfile was 0600: Caddy could not read it (#199).
    t = tempdir()
    rc, out = _run(t, 'umask 077; write_caddyfile "$T/Caddyfile"\n')
    assert rc == 0, out
    caddyfile = pathlib.Path(t, "Caddyfile")
    assert oct(caddyfile.stat().st_mode & 0o777) == "0o644" and "reverse_proxy" in caddyfile.read_text()
    assert pathlib.Path(t, "installs").read_text() == f"{INSTALL_0644} /dev/stdin {caddyfile}\n"
    # One left 0600 by an earlier run is put right by the next: install replaces the file
    # and sets its mode (tee into it kept the 0600).
    caddyfile.chmod(0o600)
    rc, out = _run(t, 'umask 077; write_caddyfile "$T/Caddyfile"\n')
    assert rc == 0 and oct(caddyfile.stat().st_mode & 0o777) == "0o644", out
    # A dry run says what it would write in a line of its own (none from write_root), and
    # writes nothing.
    t = tempdir()
    rc, out = _run(t, 'DRY_RUN=1; write_caddyfile "$T/Caddyfile"\n')
    assert rc == 0 and out.count("[dry-run]") == 1 and "Settings on :8443" in out, out
    assert not pathlib.Path(t, "Caddyfile").exists() and not pathlib.Path(t, "installs").exists()


# install_caddy_apt with the network and apt stubbed: curl serves an armored key and a
# list naming it, each fetch kept in $T/fetched (KEY_FAILS=1: the key's fetch fails);
# gpg --dearmor turns ARMORED into BINARY; chown is kept in $T/owners (a test cannot give
# files to root). The key and the list go under $T, temps under $T/tmp.
CADDY_APT = r'''
CADDY_KEYRING="$T/keyrings/caddy.gpg" CADDY_APT_LIST="$T/sources.list.d/caddy.list"; umask 077
export TMPDIR="$T/tmp"; mkdir -p "$TMPDIR"
apt-get() { :; }; caddy() { :; }
chown() { printf '%s\n' "$*" >> "$T/owners"; }
gpg() { [ "$1" = --dearmor ] && sed s/ARMORED/BINARY/; }
curl() {
  printf '%s\n' "${*: -1}" >> "$T/fetched"
  case "${*: -1}" in
    *gpg.key) [ "${KEY_FAILS:-0}" = 0 ] && echo ARMORED ;;
    *.deb.txt) printf 'deb [signed-by=%s] https://repo any-version main\n' "$CADDY_KEYRING" ;;
  esac
}
install_caddy_apt
'''


def _caddy_apt(t, env=None):
    rc, out = _run(t, CADDY_APT, env)
    files = {n: pathlib.Path(t, n) for n in ("installs", "owners", "fetched")}
    return rc, out, {n: p.read_text().splitlines() if p.exists() else [] for n, p in files.items()}


def _mode(path):
    return oct(path.stat().st_mode & 0o777)


def test_the_caddy_repo_key_and_list_are_roots_and_0644_whatever_the_umask():
    # apt checks the repo's signature as its _apt user, and apt run by anyone but root reads
    # the list itself: under umask 077, gpg -o and tee made both 0600 (#199).
    t = tempdir()
    key, lst = pathlib.Path(t, "keyrings", "caddy.gpg"), pathlib.Path(t, "sources.list.d", "caddy.list")
    rc, out, calls = _caddy_apt(t)
    assert rc == 0, out
    assert key.read_text() == "BINARY\n" and f"signed-by={key}" in lst.read_text()
    assert _mode(key) == "0o644" and _mode(lst) == "0o644"
    installs = calls["installs"]
    assert len(installs) == 2 and installs[1] == f"{INSTALL_0644} /dev/stdin {lst}", installs
    # The key is dearmored into a temp first, and the temp is gone after.
    src = installs[0].removeprefix(INSTALL_0644 + " ").removesuffix(f" {key}")
    assert installs[0] == f"{INSTALL_0644} {src} {key}" and not pathlib.Path(src).exists(), installs
    assert calls["owners"] == [f"root:root {key} {lst}"], calls
    # A dry run names the modes in its one line, and touches nothing.
    t = tempdir()
    rc, out = _run(t, "DRY_RUN=1\n" + CADDY_APT)
    assert rc == 0 and out.count("[dry-run]") == 1 and "root:root 0644" in out, out
    assert sorted(os.listdir(t)) == ["tmp"], os.listdir(t)


def test_a_rerun_puts_right_a_caddy_repo_key_and_list_an_earlier_run_left_0600():
    # A box that ran the installer before #199 under umask 077 has both at 0600, and its
    # apt-get update fails. The re-run that is meant to repair it finds both there and
    # fetches neither again, so it sets their owner and mode itself.
    t = tempdir()
    key, lst = pathlib.Path(t, "keyrings", "caddy.gpg"), pathlib.Path(t, "sources.list.d", "caddy.list")
    for f in (key, lst):
        f.parent.mkdir()
        f.write_text("OLD\n")
        f.chmod(0o600)
    rc, out, calls = _caddy_apt(t)
    assert rc == 0, out
    assert _mode(key) == "0o644" and _mode(lst) == "0o644", out
    assert key.read_text() == "OLD\n" and lst.read_text() == "OLD\n"
    assert calls["owners"] == [f"root:root {key} {lst}"] and calls["fetched"] == [] and calls["installs"] == [], calls


def test_a_caddy_repo_key_that_failed_is_not_left_behind():
    # Neither a fetch nor an install that failed leaves a key for the next run to take as
    # there, nor the temp it was dearmored into; each stops the run with what failed.
    t = tempdir()
    key = pathlib.Path(t, "keyrings", "caddy.gpg")
    rc, out, calls = _caddy_apt(t, {"KEY_FAILS": "1"})
    assert rc == 1 and "DIE cannot fetch the Caddy repo key" in out, out
    assert not key.exists() and calls["installs"] == [] and os.listdir(pathlib.Path(t, "tmp")) == []
    t = tempdir()
    key = pathlib.Path(t, "keyrings", "caddy.gpg")
    rc, out, calls = _caddy_apt(t, {"INSTALL_FAILS": str(key)})
    assert rc == 1 and "DIE cannot install the Caddy repo key" in out, out
    assert not key.exists() and len(calls["installs"]) == 1 and os.listdir(pathlib.Path(t, "tmp")) == []


def test_a_short_lived_intermediate_is_reissued_once_and_the_root_kept():
    # A box installed with Caddy's 7-day intermediate keeps it and its 12-hour leaves until
    # it runs out: set aside once (Caddy makes the long-lived ones at its start), and the
    # root stays, so devices that trust the box go on trusting it.
    t = tempdir()
    pki, leaves = pathlib.Path(t, "pki"), pathlib.Path(t, "certificates", "local")
    pki.mkdir()
    leaves.mkdir(parents=True)
    (pki / "root.crt").write_text("root")
    crt, key = _cert(t, "inter", "x Intermediate", sans=(), days=7)
    shutil.copy(crt, pki / "intermediate.crt")
    shutil.copy(key, pki / "intermediate.key")
    run = ('CADDY_LEAVES="$T/certificates/local"; systemctl() { echo "systemctl $*"; }\n'
           "reissue_short_intermediate\n")
    rc, out = _run(t, run)
    assert rc == 0 and "systemctl stop caddy.service" in out, out
    assert sorted(p.name.split(".bak-")[0] for p in pki.iterdir()) == [
        "intermediate.crt", "intermediate.key", "root.crt"]
    assert (pki / "root.crt").read_text() == "root" and not (pki / "intermediate.crt").exists()
    assert not leaves.exists() and any(p.name.startswith("local.bak-") for p in leaves.parent.iterdir())
    # A long-lived one (or none at all) is left alone, without stopping Caddy.
    crt, _ = _cert(t, "long", "x Intermediate", sans=(), days=1095)
    shutil.copy(crt, pki / "intermediate.crt")
    rc, out = _run(t, run)
    assert rc == 0 and "systemctl" not in out and (pki / "intermediate.crt").exists(), out
    (pki / "intermediate.crt").unlink()
    rc, out = _run(t, run)
    assert rc == 0 and "systemctl" not in out, out
    # A date it cannot read leaves it alone (an empty epoch is not a short lifetime).
    shutil.copy(pki.parent / "inter.crt", pki / "intermediate.crt")
    rc, out = _run(t, 'date() { return 1; }\n' + run)
    assert rc == 0 and "systemctl" not in out and (pki / "intermediate.crt").exists(), out


def _hostname_box(hostname, hosts):
    t = tempdir()
    if hostname is not None:
        pathlib.Path(t, "hostname").write_text(hostname + "\n")
    pathlib.Path(t, "hosts").write_text(hosts)
    return t


def _set_calls(t):
    f = pathlib.Path(t, "hostnamectl")
    return f.read_text().split() if f.exists() else []


IMAGE_HOSTS = "127.0.0.1\tlocalhost\n::1\tlocalhost ip6-localhost ip6-loopback\n"


def test_an_image_default_host_name_becomes_the_front_doors_and_a_rerun_changes_nothing():
    # #507: the factory image ships localhost.localdomain, and teaport-<id>.local did not
    # resolve until the name was set by hand. The 127.0.1.1 line is written too, so sudo
    # resolves the new name.
    t = _hostname_box("localhost.localdomain", IMAGE_HOSTS)
    rc, out = _run(t, "set_box_hostname teaport-9e35\n")
    assert rc == 0 and "LOG host name: teaport-9e35 (was localhost.localdomain)" in out, out
    assert pathlib.Path(t, "hostname").read_text() == "teaport-9e35\n"
    assert pathlib.Path(t, "hosts").read_text() == IMAGE_HOSTS + "127.0.1.1\tteaport-9e35\n"
    rc, out = _run(t, "set_box_hostname teaport-9e35\n")
    assert rc == 0 and out == "", out
    assert _set_calls(t) == ["teaport-9e35"]
    assert pathlib.Path(t, "hosts").read_text() == IMAGE_HOSTS + "127.0.1.1\tteaport-9e35\n"
    # No static name at all is the same as the image's.
    t = _hostname_box(None, IMAGE_HOSTS)
    rc, out = _run(t, "set_box_hostname teaport-9e35\n")
    assert rc == 0 and _set_calls(t) == ["teaport-9e35"], out


def test_an_old_127_0_1_1_line_is_replaced_not_added_to():
    t = _hostname_box("localhost", IMAGE_HOSTS + "127.0.1.1\tlocalhost.localdomain\n")
    rc, out = _run(t, "set_box_hostname teaport-9e35\n")
    assert rc == 0, out
    assert pathlib.Path(t, "hosts").read_text() == IMAGE_HOSTS + "127.0.1.1\tteaport-9e35\n"
    # A box that moved from teaport.local to its own name follows it.
    t = _hostname_box("teaport", IMAGE_HOSTS + "127.0.1.1\tteaport\n")
    rc, out = _run(t, "set_box_hostname teaport-9e35\n")
    assert rc == 0 and _set_calls(t) == ["teaport-9e35"], out
    assert pathlib.Path(t, "hosts").read_text() == IMAGE_HOSTS + "127.0.1.1\tteaport-9e35\n"


def test_a_machine_its_operator_named_keeps_its_name_and_hosts():
    hosts = IMAGE_HOSTS + "127.0.1.1\tjetson06.lan jetson06\n"
    for name in ("jetson06", "teaport-dev"):
        t = _hostname_box(name, hosts)
        rc, out = _run(t, "set_box_hostname teaport-9e35\n")
        assert rc == 0 and f"LOG host name: {name} is left as it is" in out, out
        assert _set_calls(t) == [] and pathlib.Path(t, "hosts").read_text() == hosts
    # Already the front door's name, with the operator's aliases on its line: left as is.
    hosts = IMAGE_HOSTS + "127.0.1.1\tmybox.lan mybox\n"
    t = _hostname_box("mybox", hosts)
    rc, out = _run(t, "set_box_hostname mybox\n")
    assert rc == 0 and out == "" and _set_calls(t) == [], out
    assert pathlib.Path(t, "hosts").read_text() == hosts


def test_a_dry_run_sets_nothing_and_a_failed_hostnamectl_is_a_warning():
    t = _hostname_box("localhost.localdomain", IMAGE_HOSTS)
    rc, out = _run(t, "DRY_RUN=1; set_box_hostname teaport-9e35\n")
    assert rc == 0 and "[dry-run] set host name teaport-9e35 (was localhost.localdomain)" in out, out
    assert _set_calls(t) == [] and pathlib.Path(t, "hosts").read_text() == IMAGE_HOSTS
    pathlib.Path(t, "hostnamectl-fails").touch()
    rc, out = _run(t, "set_box_hostname teaport-9e35\n")
    assert rc == 0 and "WARN could not set the host name to teaport-9e35" in out, out


def test_the_front_door_sets_the_host_name_beside_avahis():
    # phase_frontdoor: a single-label .local front door is avahi's host-name and the box's.
    text = INSTALL.read_text()
    assert ('*.local) set_avahi_hostname "${FRONTDOOR_HOST%.local}"; '
            'set_box_hostname "${FRONTDOOR_HOST%.local}" ;;') in text


if __name__ == "__main__":
    appliance.run_tests([fn for name, fn in list(globals().items()) if name.startswith("test_")])
