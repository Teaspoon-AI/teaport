#
# install.sh's side of the engine license key (teaport#474 I1): license_key runs
# license_key.py as root after the engine download and says what it got; only a factory
# box's failed provisioning (the helper's exit 3: a first issue with no link secret) stops the
# run, every other outcome (503 license_unavailable, the 403s, no answer) is said and the run
# goes on; --license-file stops the run when the engine refuses the file. The arguments:
# TEAPORT_LICENSE_MODE is off, warn or on exactly, --license-file names a file that is there
# and goes with a run that has the engine. The engine unit does not retry exit 78. The
# package ships the helper and its timer, and never an engine license file or the issuer's
# tools.
#
# As in test_install_engine_only.py, the functions are taken out of install.sh as they are and
# run by bash, here with license_key.py replaced by a fake that answers as told.
#
# Run: python test_install_license_key.py   (or via pytest test_suite.py)
#
import json
import os
import pathlib
import re
import subprocess

import appliance
from tempdirs import tempdir

REPO = pathlib.Path(__file__).resolve().parents[2]
INSTALL = REPO / "install.sh"

STUBS = r'''
set -euo pipefail
DRY_RUN="${DRY_RUN:-0}" RUN_USER=nobody ETC="$T/etc" STATE="$T/state" LICENSE_FILE="${LICENSE_FILE:-}"
log()  { printf 'LOG %s\n' "$*"; }
warn() { printf 'WARN %s\n' "$*"; }
die()  { printf 'DIE %s\n' "$*"; exit 1; }
SUDO() { printf 'SUDO %s\n' "$*" >> "$T/sudo.log"; "$@"; }
'''

# license_key.py, as told: FAKE_REPLY on stdout, exit FAKE_RC; its arguments logged.
FAKE_HELPER = r'''import json, os, sys
open(os.path.join(os.environ["T"], "helper.log"), "a").write(json.dumps(sys.argv[1:]) + "\n")
print(os.environ["FAKE_REPLY"])
sys.exit(int(os.environ.get("FAKE_RC", "0")))
'''


def _fn(name: str) -> str:
    lines = INSTALL.read_text().splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith(f"{name}() {{"))
    end = next(i for i in range(start, len(lines)) if lines[i] == "}")
    return "\n".join(lines[start:end + 1]) + "\n"


def _run(reply: dict, rc: int = 0, **env):
    tmp = pathlib.Path(tempdir("teaport-license-key-"))
    (tmp / "helper.py").write_text(FAKE_HELPER)
    body = (STUBS + f'LICENSE_KEY_PY="{tmp}/helper.py"\n' + _fn("license_key") + _fn("license_field")
            + 'license_key "$T/opt/bin/voxtral"\necho "WENT ON"\n')
    p = subprocess.run(["bash", "-c", body], capture_output=True, text=True,
                       env={**os.environ, "T": str(tmp), "FAKE_REPLY": json.dumps(reply), "FAKE_RC": str(rc), **env})
    log = tmp / "helper.log"
    calls = [json.loads(ln) for ln in log.read_text().splitlines()] if log.exists() else []
    return p.returncode, p.stdout + p.stderr, calls, tmp


def test_the_helper_runs_as_root_with_the_engine_and_its_environment():
    rc, out, calls, tmp = _run({"state": "issued", "license_id": "TPL-X", "tier": "personal", "message": "issued"})
    assert rc == 0 and "WENT ON" in out and "LOG engine license key TPL-X (personal): issued" in out, out
    assert calls == [["fetch", "--run-user", "nobody", "--engine", f"{tmp}/opt/bin/voxtral",
                      "--engine-env", f"{tmp}/etc/engine.env", "--state", f"{tmp}/state"]]
    assert (tmp / "sudo.log").read_text().startswith(f"SUDO python3 -I {tmp}/helper.py fetch ")


def test_a_failed_provisioning_stops_the_run():
    rc, out, _, _ = _run({"state": "fatal", "why": "no_link_secret",
                          "message": "issued without its link secret: provision the box again, and never seal it"}, rc=3)
    assert rc == 1 and "DIE engine license key: issued without its link secret" in out and "WENT ON" not in out, out


def test_503_and_the_403s_are_said_and_the_run_goes_on():
    for reply in ({"state": "unavailable", "why": "license_unavailable", "message": "the license server cannot issue license keys yet"},
                  {"state": "refused", "why": "device_cap", "message": "3 other devices", "contact": "licensing@example.com"},
                  {"state": "refused", "why": "licensed_use", "message": "comes with its license"},
                  {"state": "eula_changed", "why": "eula_changed", "message": "run install.sh again to accept it"},
                  {"state": "unreachable", "message": "no answer"},
                  {"state": "failed", "why": "no_device_id", "message": "voxtral --device-id failed"}):
        rc, out, _, _ = _run(reply)
        assert rc == 0 and "WENT ON" in out, (reply, out)
        assert f"WARN engine license key: {reply['message']}" in out, out
        if reply.get("contact"):
            assert "(licensing: licensing@example.com)" in out
    # a helper that crashed says so, and the run goes on as well
    rc, out, _, _ = _run({"state": "failed", "why": "error", "message": "OSError"}, rc=1)
    assert rc == 0 and "WENT ON" in out and "WARN engine license key: OSError" in out, out


def test_a_bad_vox_license_mode_is_warned():
    rc, out, _, _ = _run({"state": "kept", "message": "a commercial license key",
                          "mode_problem": "VOX_LICENSE_MODE='enforce' is not off, warn or on: the engine fails closed to on"})
    assert rc == 0 and "WARN" in out and "fails closed" in out, out


def test_license_file_is_installed_or_stops_the_run():
    rc, out, calls, tmp = _run({"state": "installed", "message": "installed: TS-1 (commercial), expires never"},
                               LICENSE_FILE="/srv/TS-1.json")
    assert rc == 0 and "LOG engine license key: installed: TS-1" in out, out
    assert calls[0][:3] == ["install", "--file", "/srv/TS-1.json"]
    rc, out, _, _ = _run({"state": "refused", "message": "the engine refuses /srv/TS-1.json on this box: INVALID: wrong device"},
                         rc=2, LICENSE_FILE="/srv/TS-1.json")
    assert rc == 1 and "DIE the license file was not installed: the engine refuses" in out and "WENT ON" not in out, out


def _check(reply: dict, rc: int, now: bool = False, **env):
    tmp = pathlib.Path(tempdir("teaport-license-check-"))
    (tmp / "helper.py").write_text(FAKE_HELPER)
    body = (STUBS + f'LICENSE_KEY_PY="{tmp}/helper.py"\nLICENSE_FILE_CHECKED=0\n' + _fn("license_file_check")
            + _fn("license_field") + f'license_file_check "$T/opt/bin/voxtral" {"--now" if now else ""} && echo CHECKED || echo LATER\n'
            + 'echo "WENT ON"\n')
    p = subprocess.run(["bash", "-c", body], capture_output=True, text=True,
                       env={**os.environ, "T": str(tmp), "FAKE_REPLY": json.dumps(reply), "FAKE_RC": str(rc),
                            "LICENSE_FILE": "/srv/k.json", **env})
    log = tmp / "helper.log"
    return p.returncode, p.stdout + p.stderr, [json.loads(ln) for ln in log.read_text().splitlines()] if log.exists() else []


def test_license_file_is_checked_before_anything_changes():
    # The engine's verdict alone (license_key.py check, which writes nothing): valid goes on,
    # refused stops the run, and an engine that cannot check defers to the downloaded one.
    rc, out, calls = _check({"state": "valid", "message": "valid here: TS-1 (commercial)"}, 0)
    assert rc == 0 and "CHECKED" in out and calls[0][:3] == ["check", "--file", "/srv/k.json"], out
    rc, out, _ = _check({"state": "refused", "message": "the engine refuses /srv/k.json on this box: INVALID: wrong device"}, 2)
    assert rc == 1 and "DIE the license file is refused, nothing was changed: the engine refuses" in out, out
    assert "WENT ON" not in out
    rc, out, _ = _check({"state": "refused", "why": "cannot_check", "message": "this engine cannot check"}, 5)
    assert rc == 0 and "LATER" in out, out
    rc, out, _ = _check({"state": "refused", "why": "cannot_check", "message": "this engine cannot check"}, 5, now=True)
    assert rc == 1 and "DIE the license file cannot be checked" in out, out


def test_the_runs_check_a_license_file_before_they_change_anything():
    main = _fn("main")
    assert main.index('license_file_check "$PREFIX/bin/voxtral" || true') < main.index("fetch_manifest") \
        < main.index("eula_gate")
    assert main.index("phase_engine") < main.index('license_file_check "$PREFIX/bin/voxtral" --now') \
        < main.index("phase_brain")
    only = _fn("main_engine_only")
    assert only.index('license_file_check "$PREFIX/bin/voxtral" || true') < only.index("fetch_manifest")
    assert only.index("phase_engine") < only.index('license_file_check "$next" --now') < only.index("env_add_missing")


def test_a_new_engine_checks_the_license_file_again():
    # The old engine accepted it before the run; the downloaded one must too, before anything
    # is configured.
    main = _fn("main")
    i = main.index("  phase_engine\n")
    after = main[i:main.index("phase_brain")]
    assert 'if contains " bin/voxtral " "$ENGINE_CHANGED "; then LICENSE_FILE_CHECKED=0; fi' in after
    assert after.index("LICENSE_FILE_CHECKED=0") < after.index('license_file_check "$PREFIX/bin/voxtral" --now')
    only = _fn("main_engine_only")
    assert 'next="$ENGINE_STAGE/bin/voxtral"; LICENSE_FILE_CHECKED=0; fi' in only
    # and the function does check again once reset: run twice, the helper asked twice
    tmp = pathlib.Path(tempdir("teaport-license-recheck-"))
    (tmp / "helper.py").write_text(FAKE_HELPER)
    body = (STUBS + f'LICENSE_KEY_PY="{tmp}/helper.py"\nLICENSE_FILE_CHECKED=0\nENGINE_CHANGED=" bin/voxtral"\n'
            + _fn("license_file_check") + _fn("license_field") + _fn_line("contains")
            + 'license_file_check "$T/old" || true\nlicense_file_check "$T/old" || true\n'
            + 'if contains " bin/voxtral " "$ENGINE_CHANGED "; then LICENSE_FILE_CHECKED=0; fi\n'
            + 'license_file_check "$T/new" --now\n')
    p = subprocess.run(["bash", "-c", body], capture_output=True, text=True,
                       env={**os.environ, "T": str(tmp), "LICENSE_FILE": "/srv/k.json",
                            "FAKE_REPLY": json.dumps({"state": "valid", "message": "valid here"}), "FAKE_RC": "0"})
    assert p.returncode == 0, p.stdout + p.stderr
    engines = [c[c.index("--engine") + 1] for c in map(json.loads, (tmp / "helper.log").read_text().splitlines())]
    assert engines == [f"{tmp}/old", f"{tmp}/new"], engines


def _fn_line(name: str) -> str:
    return next(ln for ln in INSTALL.read_text().splitlines() if ln.startswith(f"{name}() ")) + "\n"


FAKE_ENGINE = r'''#!/bin/sh
# --help lists the license flags; --license-status says VALID for a file holding TS-2026-0042.
case "$1" in
  --help) printf '  --license-status    Print the license\\n  --device-id         Print this id\\n' ;;
  --license-status) grep -q TS-2026-0042 "$3" && { echo "License id:     TS-2026-0042"; echo "Tier:           commercial";
                    echo "Expires:        never"; echo "Result:         VALID"; exit 0; }
                    echo "Result:         INVALID: wrong device"; exit 1 ;;
esac
'''


def test_a_fresh_install_checks_its_license_file_with_no_etc_teaport():
    # The real chain on a box with nothing installed: install.sh's license_file_check, the real
    # license_key.py check as root (here a user namespace's), a stand-in engine, and no
    # /etc/teaport (phase_services makes it later). It passes, and makes nothing in /etc.
    import shutil
    if not shutil.which("unshare") or subprocess.run(["unshare", "-r", "true"], capture_output=True).returncode:
        # This script runs under appliance.run_tests, not pytest: a pytest skip would end it
        # as a failure. Unavailable is the harness's own skip, the other cases still run.
        raise appliance.Unavailable("no user namespaces here (unshare -r)")
    tmp = pathlib.Path(tempdir("teaport-fresh-license-"))
    (tmp / "state").mkdir()
    (tmp / "opt/bin").mkdir(parents=True)
    (tmp / "opt/bin/voxtral").write_text(FAKE_ENGINE)
    (tmp / "opt/bin/voxtral").chmod(0o755)
    (tmp / "TS.json").write_text(json.dumps({"payload": {"license_id": "TS-2026-0042"}, "signature": "x"}))
    helper = REPO / "brain/teaport_brain/license_key.py"
    for name, want in (("TS.json", 0), ("bad.json", 1)):
        if name == "bad.json":
            (tmp / name).write_text(json.dumps({"payload": {"license_id": "TS-2026-9999"}, "signature": "x"}))
        body = (STUBS.replace("RUN_USER=nobody", "RUN_USER=root") + f'LICENSE_KEY_PY="{helper}"\nLICENSE_FILE_CHECKED=0\n'
                + _fn("license_file_check") + _fn("license_field") + 'license_file_check "$T/opt/bin/voxtral" --now\n')
        p = subprocess.run(["unshare", "-r", "bash", "-c", body], capture_output=True, text=True,
                           env={**os.environ, "T": str(tmp), "LICENSE_FILE": str(tmp / name)})
        assert p.returncode == want, (name, p.stdout + p.stderr)
        assert not (tmp / "etc").exists()
        assert not [n for n in os.listdir(tmp / "state") if n.startswith(".license-check")]
    assert "valid here: TS-2026-0042" in subprocess.run(
        ["unshare", "-r", "bash", "-c", STUBS.replace("RUN_USER=nobody", "RUN_USER=root") + f'LICENSE_KEY_PY="{helper}"\nLICENSE_FILE_CHECKED=0\n'
         + _fn("license_file_check") + _fn("license_field") + 'license_file_check "$T/opt/bin/voxtral" --now\n'],
        capture_output=True, text=True, env={**os.environ, "T": str(tmp), "LICENSE_FILE": str(tmp / "TS.json")}).stdout


def test_a_dry_run_asks_nothing():
    rc, out, calls, _ = _run({"state": "issued"}, DRY_RUN="1")
    assert rc == 0 and calls == [] and "[dry-run] ask the license server" in out, out
    rc, out, calls, _ = _run({"state": "installed"}, DRY_RUN="1", LICENSE_FILE="/srv/k.json")
    assert rc == 0 and calls == [] and "[dry-run] check /srv/k.json" in out, out


# ------------------------------------------------------------------ the arguments

def _install(*args, **env):
    e = {k: v for k, v in os.environ.items() if not k.startswith("TEAPORT_")}
    p = subprocess.run(["bash", str(INSTALL), *args], capture_output=True, text=True, env={**e, **env},
                       stdin=subprocess.DEVNULL, timeout=60)
    return p.returncode, p.stdout + p.stderr


def test_teaport_license_mode_is_off_warn_or_on_exactly():
    for bad in ("ON", "true", "enforce", "on ", "1"):
        rc, out = _install("--dry-run", TEAPORT_LICENSE_MODE=bad)
        assert rc == 2 and "off, warn or on, exactly" in out, (bad, out)


def test_license_file_is_checked_before_anything_runs():
    rc, out = _install("--license-file", "/nonexistent/k.json", "--dry-run")
    assert rc == 2 and "no such file" in out, out
    tmp = pathlib.Path(tempdir("teaport-license-file-"))
    (tmp / "k.json").write_text("{}")
    for args in (["--only", "brain"], ["--rollback", "engine"]):
        rc, out = _install("--license-file", str(tmp / "k.json"), *args, "--dry-run")
        assert rc == 2 and "goes with a full run" in out, (args, out)


def test_only_license_dry_run_shows_its_plan():
    rc, out = _install("--only", "license", "--dry-run", TEAPORT_PREFIX="/nonexistent/teaport")
    assert rc == 0, out
    assert "engine license key" in out and "[dry-run] ask the license server" in out, out


def test_only_engine_asks_with_the_binary_that_will_run_before_the_swap():
    text = INSTALL.read_text()
    body = _fn("main_engine_only")
    assert body.index("license_key \"$next\"") < body.index("engine_swap\n")
    assert 'next="$ENGINE_STAGE/bin/voxtral"' in body
    services = _fn("phase_services")
    assert services.index('write_env "$ETC/engine.env"') < services.index('license_key "$PREFIX/bin/voxtral"') \
        < services.index("systemctl restart teaport-engine.service")
    assert "LICENSE_KEY_PY=\"$HERE/brain/teaport_brain/license_key.py\"" in text


# ------------------------------------------------------------------ the unit and the package

def test_the_engine_unit_does_not_retry_a_refused_start():
    unit = (REPO / "systemd/teaport-engine.service.in").read_text()
    service = unit.split("[Service]", 1)[1].split("\n[", 1)[0]
    lines = [ln.strip() for ln in service.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    assert "RestartPreventExitStatus=78" in lines and "Restart=on-failure" in lines, lines


def test_the_package_ships_the_helper_and_its_timer_and_no_license_file():
    nfpm = (REPO / "packaging/nfpm.yaml").read_text()
    entries = re.findall(r"^  - src: (\S+)\n    dst: (\S+)(?:\n    type: (\S+))?", nfpm, re.M)
    by_dst = {dst: (src, kind) for src, dst, kind in entries}
    assert by_dst["/usr/lib/teaport/license_key.py"][0] == "brain/teaport_brain/license_key.py"
    assert by_dst["/usr/lib/systemd/system/teaport-license-renew.service"][0] == "packaging/deb/teaport-license-renew.service"
    assert by_dst["/usr/lib/systemd/system/timers.target.wants/teaport-license-renew.timer"] == \
        ("/usr/lib/systemd/system/teaport-license-renew.timer", "symlink")
    for src, dst, kind in entries:
        assert not dst.startswith("/etc/teaport/license"), dst
        assert "tools/license" not in src and "license_keys" not in src, src
        assert kind not in ("config", "config|noreplace") or "license" not in dst, dst
    assert "license" not in "".join(re.findall(r"type: config[^\n]*\n", nfpm))
    # and the renewal unit runs the package's copy, as root
    unit = (REPO / "packaging/deb/teaport-license-renew.service").read_text()
    assert "ExecStart=/usr/bin/python3 -I /usr/lib/teaport/license_key.py fetch" in unit
    assert "User=" not in unit
    # hardened: the system read-only but for its two directories, no PrivateDevices (the GPU)
    lines = [ln for ln in unit.splitlines() if ln and not ln.startswith("#")]
    for want in ("ProtectSystem=strict", "ReadWritePaths=-/etc/teaport -/var/lib/teaport", "ProtectHome=yes",
                 "PrivateTmp=yes", "NoNewPrivileges=yes"):
        assert want in lines, want
    assert not any(ln.startswith("PrivateDevices") for ln in lines)
    # started at install, not only at the next boot
    assert "systemctl start teaport-license-renew.timer" in (REPO / "packaging/deb/postinst").read_text()
    # no sudoers line names it: the run user cannot run it as root
    assert "license_key" not in (REPO / "packaging/deb/sudoers-sync").read_text()


if __name__ == "__main__":
    appliance.run_tests([v for k, v in sorted(globals().items()) if k.startswith("test_")])
