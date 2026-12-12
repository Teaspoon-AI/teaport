"""teaport status and teaport doctor on the engine license key (teaport#474 I1): the key's
line is the engine's own verdict (`voxtral --license-status`, run with engine.env's values and
nothing of the caller's environment); a start refused for want of a key (exit 78) is said as
such; doctor fails a VOX_LICENSE_MODE that is not off, warn or on (the engine fails closed to
on), key files with the wrong owner or mode, and an engine unit that would retry exit 78; and
the last ask of the license server (license_key.py's state) is said when it needs the owner,
a changed license above all.
(python brain/tests/test_cli_license.py, or pytest)."""

import json
import os
import pathlib
import subprocess

import appliance
from tempdirs import tempdir

CLI = pathlib.Path(__file__).resolve().parents[2] / "cli" / "teaport"
FNS = ("c", "engine_prop", "engine_refused", "unit_env_value", "engine_has", "engine_license_status", "lic_field",
       "license_renewal", "license_line", "license_check")

# The engine, as --license-status prints (voxtral_license_key.c, cmd_status): its verdict from
# $T/verdict, its enforcement from the VOX_LICENSE_MODE it was given.
FAKE_VOXTRAL = r'''#!/bin/sh
T="$(dirname "$(dirname "$0")")"
if [ "$1" = --help ]; then
  echo "Usage: voxtral -d <model_dir> [options]"
  [ -f "$T/old-engine" ] || printf '  --license-status    Print the license\n  --device-id         Print this id\n'
  exit 0
fi
[ "$1" = --license-status ] || exit 2
[ -f "$T/old-engine" ] && { touch "$T/old-engine-ran"; exit 2; }
echo "License file:   /etc/teaport/license.json (default)"
echo "Enforcement:    ${VOX_LICENSE_MODE:-warn} (seen: ${VOX_LICENSE_MODE-unset}; shell: ${SHELL_ONLY-unset})"
echo "This device:    tpdev2-abababababababababababababababab (from: gpu-uuid,dt-serial)"
if [ "$(cat "$T/verdict")" = valid ]; then
  echo "License id:     TPL-0123456789ABCDEFGHJK"
  echo "Tier:           personal"
  echo "Expires:        2027-11-29 00:00:00 UTC"
  echo "Result:         VALID"; exit 0
fi
echo "Result:         INVALID: no license file -- /etc/teaport/license.json: No such file or directory"; exit 1
'''

# systemctl show -p <prop> --value: $T/props/<prop>; systemctl cat: the unit is there.
FAKE_SYSTEMCTL = r'''#!/bin/sh
T="$(dirname "$(dirname "$0")")"
case "$1" in
  show) cat "$T/props/$3" 2>/dev/null; exit 0 ;;
  cat) exit 0 ;;
esac
exit 1
'''


def _fn(name):
    out = subprocess.run(["sed", "-n", f"/^{name}() {{/,/^}}/p", str(CLI)], capture_output=True, text=True, check=True).stdout
    if not out:   # a one-line function
        out = next(ln for ln in CLI.read_text().splitlines() if ln.startswith(f"{name}() ")) + "\n"
    return out


def _box(verdict="valid", engine_env="", props=None, state=None, old=False, files=None):
    t = pathlib.Path(tempdir("teaport-cli-license-"))
    for d in ("bin", "etc", "props", "path"):
        (t / d).mkdir()
    (t / "bin" / "voxtral").write_text(FAKE_VOXTRAL)
    (t / "bin" / "voxtral").chmod(0o755)
    (t / "path" / "systemctl").write_text(FAKE_SYSTEMCTL)
    (t / "path" / "systemctl").chmod(0o755)
    (t / "verdict").write_text(verdict)
    (t / "etc" / "engine.env").write_text(engine_env)
    if old:
        (t / "old-engine").write_text("")
    for k, v in {"RestartPreventExitStatus": "78", "User": "", **(props or {})}.items():
        (t / "props" / k).write_text(v + "\n")
    if state is not None:
        (t / "license-key.json").write_text(json.dumps(state))
    for name, mode in (files or {}).items():
        (t / name).write_text("x")
        (t / name).chmod(mode)
    return t


def _call(t, what):
    body = ("set -euo pipefail\n"
            f'PREFIX="{t}" ETC="{t}/etc" GREEN=32 RED=31 YEL=33\n'
            f'LICENSE_KEY_STATE="{t}/license-key.json" LICENSE_JSON="{t}/license.json" LICENSE_SECRET="{t}/license-link.secret"\n'
            "RC=0\n"
            "ok()    { printf 'OK %s\\n' \"$*\"; }\n"
            "warnc() { printf 'WARN %s\\n' \"$*\"; }\n"
            "failc() { printf 'FAIL %s\\n' \"$*\"; RC=1; }\n"
            + "".join(_fn(f) for f in FNS) + what + "\n")
    p = subprocess.run(["bash", "-c", body], capture_output=True, text=True,
                       env={**os.environ, "PATH": f"{t}/path:{os.environ['PATH']}", "SHELL_ONLY": "leaked",
                            "VOX_LICENSE_MODE": "off"})
    assert p.returncode == 0, p.stdout + p.stderr
    return p.stdout.replace("\x1b[", "<").replace("\x1b", "")


def test_a_valid_key_in_status_and_doctor():
    t = _box("valid")
    assert "TPL-0123456789ABCDEFGHJK (personal), expires 2027-11-29 00:00:00 UTC" in _call(t, "license_line")
    assert "OK engine license key: TPL-0123456789ABCDEFGHJK (personal)" in _call(t, "license_check")


def test_no_valid_key_warns_under_warn_and_fails_under_on():
    out = _call(_box("invalid"), "license_line")
    assert "no valid key: no license file" in out and "runs anyway (enforcement: warn)" in out, out
    assert "WARN no valid engine license key: INVALID: no license file" in _call(_box("invalid"), "license_check")
    out = _call(_box("invalid", "VOX_LICENSE_MODE=on\n"), "license_check")
    assert "FAIL no valid engine license key" in out and "enforces keys" in out, out


def test_the_engine_sees_engine_env_and_not_the_callers_environment():
    # the caller's VOX_LICENSE_MODE=off and SHELL_ONLY never reached the engine
    out = _call(_box("valid"), "engine_license_status")
    assert "seen: unset; shell: unset" in out, out
    out = _call(_box("valid", 'VOX_LICENSE_MODE=warn\nVOX_LICENSE_MODE = "on" \n'), "engine_license_status")
    assert "Enforcement:    on (seen: on;" in out, out


def test_engine_env_values_are_on_no_command_line():
    # The engine sees engine.env's values in its environment; no process's argv holds one (the
    # fake engine reads its parent's command line, python's, which is the CLI's child).
    t = _box("valid", "CUDA_VISIBLE_DEVICES=sekrit-value-42\n")
    probe = t / "bin" / "voxtral"
    probe.write_text(FAKE_VOXTRAL.replace('[ "$1" = --license-status ] || exit 2',
        '[ "$1" = --license-status ] || exit 2\n'
        'tr "\\0" " " < /proc/$PPID/cmdline > "$T/parent-argv"; tr "\\0" " " < /proc/$$/cmdline > "$T/argv"\n'
        'printf %s "$CUDA_VISIBLE_DEVICES" > "$T/seen-env"'))
    _call(t, "engine_license_status")
    assert (t / "seen-env").read_text() == "sekrit-value-42"
    for f in ("argv", "parent-argv"):
        assert "sekrit" not in (t / f).read_text(), (f, (t / f).read_text())
    # and none on the way there: an `env -i KEY=VALUE ...` or a setpriv would hold them in its
    # argv until it execs the engine, which the engine cannot see
    fn = _fn("engine_license_status")
    assert "env -i" not in fn and "setpriv" not in fn and '"${envs[@]}"' in fn.split("| python3")[0], fn


def test_a_refused_start_is_said():
    t = _box("invalid", "VOX_LICENSE_MODE=on\n", props={"Result": "exit-code", "ExecMainStatus": "78"})
    assert "the engine refused to start: no valid license key (exit 78)" in _call(t, "license_line")
    out = _call(t, "license_check")
    assert "FAIL the engine refused to start: no valid license key (exit 78)" in out and "install.sh --only license" in out, out


def test_doctor_fails_a_vox_license_mode_the_engine_does_not_take():
    for value in ("enforce", "ON", "true", "1"):
        out = _call(_box("valid", f"VOX_LICENSE_MODE={value}\n"), "license_check")
        assert f"FAIL VOX_LICENSE_MODE='{value}'" in out and "fails closed to on" in out, (value, out)
    for value, shown in (("off", "off"), ("warn", "warn"), ("on", "on"), ('"on"', "on")):
        out = _call(_box("valid", f"VOX_LICENSE_MODE={value}\n"), "license_check")
        assert f"OK VOX_LICENSE_MODE={shown}" in out and "FAIL" not in out, (value, out)
    # the last assignment is the one the engine gets, as systemd reads the file
    out = _call(_box("valid", "VOX_LICENSE_MODE=on\nVOX_LICENSE_MODE=bogus\n"), "license_check")
    assert "FAIL VOX_LICENSE_MODE='bogus'" in out, out
    out = _call(_box("valid"), "license_check")
    assert "VOX_LICENSE_MODE" not in out, out   # unset: the build default, nothing to say


def test_doctor_checks_the_key_files_owner_and_mode():
    import pwd
    me = pwd.getpwuid(os.getuid()).pw_name
    out = _call(_box("valid", files={"license.json": 0o644, "license-link.secret": 0o644}), "license_check")
    if me != "root":   # not root's here: both fail
        assert out.count("FAIL ") == 2 and "mode 0640" in out and "mode 0600" in out, out


def test_doctor_warns_of_a_symlinked_license_json():
    t = _box("valid")
    (t / "elsewhere.json").write_text("{}")
    os.symlink(t / "elsewhere.json", t / "license.json")
    out = _call(t, "license_check")
    assert "WARN " in out and "is a symbolic link" in out and "FAIL" not in out, out


def test_doctor_warns_of_a_unit_that_retries_exit_78():
    out = _call(_box("valid", props={"RestartPreventExitStatus": ""}), "license_check")
    assert "WARN teaport-engine.service retries a start refused for want of a license key" in out, out
    assert "retries" not in _call(_box("valid"), "license_check")


def test_an_engine_without_license_keys_says_nothing_in_status():
    t = _box(old=True)
    assert _call(t, "license_line").strip() == ""
    assert "OK engine license key: not used by this engine release" in _call(t, "license_check")
    assert not (t / "old-engine-ran").exists()   # only its --help was run


def test_a_changed_license_is_said_with_the_key():
    st = {"state": "eula_changed", "why": "eula_changed", "eula_version": "2.0",
          "message": "the engine license changed to v2.0: run install.sh again to read and accept it; the key the box holds works until it expires"}
    t = _box("valid", state=st)
    out = _call(t, "license_line")
    assert "TPL-0123456789ABCDEFGHJK" in out and "run install.sh again to read and accept it" in out, out
    assert "WARN license key: the engine license changed to v2.0" in _call(t, "license_check")
    st = {"state": "refused", "why": "device_cap", "message": "3 other devices", "contact": "licensing@example.com"}
    assert "(licensing: licensing@example.com)" in _call(_box("valid", state=st), "license_check")
    st = {"state": "kept_valid", "why": "new_key_refused_here",
          "message": "the license server's renewed key is not one this engine accepts (INVALID: unknown key): kept the key this box holds, which it accepts"}
    t = _box("valid", state=st)
    assert "kept the key this box holds" in _call(t, "license_line")
    assert "WARN license key: the license server's renewed key" in _call(t, "license_check")
    st = {"state": "renewed", "message": "renewed"}
    assert "renewed" not in _call(_box("valid", state=st), "license_line")


if __name__ == "__main__":
    appliance.run_tests([v for k, v in sorted(globals().items()) if k.startswith("test_")])
