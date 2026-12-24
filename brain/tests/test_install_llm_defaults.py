#!/usr/bin/env python3
# test_install_llm_defaults.py — what a fresh install writes for the LLM and TTS pacing.
#
# A box nobody named an endpoint for gets OpenRouter, the endpoint the brain's account
# features (first-run sign-in, the shared OpenClaw key, the credit checks) expect, and the
# model name OpenRouter takes (openai/gpt-oss-120b). The bare gpt-oss-120b stays the
# default for every other endpoint (Groq, Cerebras), and OpenRouter
# rejects it. Both are seeds: a repair keeps what brain.env or the config page holds.
# TTS pacing (lead / low_lead, #83) is seeded the same way.
#
# The functions are taken out of install.sh as they are and run by bash with the commands
# around them stubbed, against a temp dir. Stdin is not a terminal, so phase_credentials
# takes the unattended path. Nothing outside the temp dir is touched.
#
# Run: python test_install_llm_defaults.py   (or via pytest test_suite.py)
#
import json
import os
import pathlib
import subprocess

from tempdirs import tempdir

INSTALL = pathlib.Path(__file__).resolve().parents[2] / "install.sh"

STUBS = r'''
set -euo pipefail
DRY_RUN=0 ETC="$T/etc" SECRETS="$T/secrets" RUN_USER=nobody SANDBOX=""
ENGINE_PORT=8000 BRAIN_PORT=7861 GATEWAY_PORT=18789 SETTINGS_PORT=8443
FRONTDOOR_HOST=teaport.local FRONTDOOR_CA_NAME="teaport CA" TLS_CERT="" AGENT_MODE=""
log()  { printf 'LOG %s\n' "$*"; }
warn() { printf 'WARN %s\n' "$*"; }
die()  { printf 'DIE %s\n' "$*"; exit 1; }
run()  { "$@"; }
resolve_gateway_token() { GATEWAY_TOKEN=tok; }
render_unit() { :; }
brain_activate() { :; }
brain_prune() { :; }
brain_deb_prune() { :; }
brain_retire_old_tools() { :; }
brain_retire_old_venvs() { :; }
brain_sudoers() { :; }
PREFIX="${PREFIX:-$T/opt}"
license_key() { :; }   # the engine license key's step (test_install_license_key.py)
install_config_sudoers() { :; }
sudo() { "$@"; }
SUDO() { case "$1" in tee) command tee "$2" ;; mkdir|chmod) "$@" ;; *) : ;; esac; }
'''


def _fn(name: str) -> str:
    """One function's text out of install.sh, from `name() {` to its closing brace."""
    lines = INSTALL.read_text().splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith(f"{name}() {{"))
    end = next(i for i in range(start, len(lines)) if lines[i] == "}")
    return "\n".join(lines[start:end + 1]) + "\n"


def _line(prefix: str) -> str:
    """The one top-level line of install.sh that starts with `prefix`."""
    found = [ln for ln in INSTALL.read_text().splitlines() if ln.startswith(prefix)]
    assert len(found) == 1, (prefix, found)
    return found[0] + "\n"


def _globals() -> str:
    return "".join(_line(p) for p in ('LLM_BASE_URL=""', "LLM_DEFAULT_URL=", "TTS_PACING_SEED=",
                                      "LLM_ROUTING_GPT_OSS="))


def _install(env: dict | None = None, brain_env: str | None = None,
             answers: list[str] | None = None, prelude: str = "") -> tuple[dict, str]:
    """phase_credentials then phase_services over a brain.env holding `brain_env` (None = a
    first install): unattended, or with `answers` typed at the prompts on a terminal
    (script(1) gives bash a pty, so `[ -t 0 ]` holds). Returns the brain.env it wrote, as a
    dict, and what the run printed."""
    tmp = pathlib.Path(tempdir("teaport-llm-defaults-"))
    (tmp / "etc").mkdir()
    (tmp / "secrets").mkdir()
    if brain_env is not None:
        (tmp / "etc" / "brain.env").write_text(brain_env)
    fns = ("read_env_file", "write_env", "engine_env_lines", "llm_is_openrouter", "llm_default_model",
           "llm_routing_seed",
           "phase_credentials", "phase_services")
    body = (STUBS + _globals() + "".join(_fn(f) for f in fns) + prelude
            + "phase_credentials\nphase_services\n")
    clean = {k: v for k, v in os.environ.items() if not k.startswith("TEAPORT_LLM_")}
    if answers is None:
        p = subprocess.run(["bash", "-c", body], capture_output=True, text=True,
                           env={**clean, "T": str(tmp), **(env or {})}, stdin=subprocess.DEVNULL)
    else:
        (tmp / "run.sh").write_text(body)
        p = subprocess.run(["script", "-qec", f"bash {tmp / 'run.sh'}", "/dev/null"],
                           capture_output=True, text=True, input="".join(a + "\n" for a in answers),
                           env={**clean, "T": str(tmp), **(env or {})})
    out = p.stdout + p.stderr
    assert p.returncode == 0, out
    written = {}
    for ln in (tmp / "etc" / "brain.env").read_text().splitlines():
        if "=" in ln and not ln.lstrip().startswith("#"):
            k, v = ln.split("=", 1)
            written[k] = v
    return written, out


def _model_for(url: str) -> str:
    body = _fn("llm_is_openrouter") + _fn("llm_default_model") + f'llm_default_model "{url}"\n'
    return subprocess.run(["bash", "-c", body], capture_output=True, text=True, check=True).stdout.strip()


def test_the_model_name_follows_the_endpoint():
    for url in ("https://openrouter.ai/api/v1", "https://OpenRouter.ai/api/v1/",
                "https://eu.openrouter.ai/api/v1", "https://openrouter.ai:443/api/v1"):
        assert _model_for(url) == "openai/gpt-oss-120b", url
    for url in ("https://user@openrouter.ai/api/v1", "https://openrouter.ai?x=1",
                "https://openrouter.ai#top"):
        assert _model_for(url) == "openai/gpt-oss-120b", url       # as urlsplit's hostname
    for url in ("https://api.groq.com/openai/v1", "https://api.cerebras.ai/v1",
                "https://notopenrouter.ai/v1", "openrouter.ai/api/v1",  # no scheme, no host
                "https://openrouter.ai.example.com/v1", "https://openrouter.ai@evil.example/v1"):
        assert _model_for(url) == "gpt-oss-120b", url


def test_an_unattended_install_gets_openrouter():
    env, out = _install()
    assert env["LLM_BASE_URL"] == "https://openrouter.ai/api/v1", out
    assert env["LLM_MODEL"] == "openai/gpt-oss-120b", out


def test_a_named_endpoint_gets_its_own_model_name():
    env, out = _install({"TEAPORT_LLM_BASE_URL": "https://api.groq.com/openai/v1"})
    assert env["LLM_BASE_URL"] == "https://api.groq.com/openai/v1", out
    assert env["LLM_MODEL"] == "gpt-oss-120b", out
    env, out = _install({"TEAPORT_LLM_BASE_URL": "https://openrouter.ai/api/v1"})
    assert env["LLM_MODEL"] == "openai/gpt-oss-120b", out


def test_a_named_model_wins():
    env, out = _install({"TEAPORT_LLM_MODEL": "some/model"})
    assert env["LLM_BASE_URL"] == "https://openrouter.ai/api/v1", out
    assert env["LLM_MODEL"] == "some/model", out


def _agent(host: str) -> str:
    """What phase_agent and resolve_frontdoor leave for phase_services on a box with OpenClaw."""
    return (f'AGENT_MODE=openclaw; FRONTDOOR_HOST={host}; GATEWAY_PORT=18789; SETTINGS_PORT=8443; '
            'TLS_CERT=""; FRONTDOOR_CA_NAME="Teaport ab12 Local Authority"\n')


def test_a_rerun_keeps_the_agent_and_the_front_door_name():
    # The bench (2026-12-04, rc8) reported a re-run that put TEAPORT_FRONTDOOR_HOST back to
    # teaport.local and lost TEAPORT_AGENT. The name was rc8's resolve_frontdoor reading the
    # factory's quoted value (#495, test_install_frontdoor); this pins the rest: whatever a
    # re-run detects, the agent's lines stay.
    claimed = "TEAPORT_SETUP_ON_FIRST_BOOT=1\nTEAPORT_FRONTDOOR_HOST='teaport-ab12.local'\n"
    first, out = _install(brain_env=claimed, prelude=_agent("teaport-ab12.local"))
    assert first["TEAPORT_AGENT"] == "openclaw" and first["TEAPORT_FRONTDOOR_HOST"] == "teaport-ab12.local", out
    assert first["TEAPORT_SETUP_ON_FIRST_BOOT"] == "1", out
    as_text = "".join(f"{k}={v}\n" for k, v in first.items())
    same = lambda env: {k: v for k, v in env.items() if k != "TEAPORT_PERSONA_FILE"}  # per-run tmp
    again, out = _install(brain_env=as_text, prelude=_agent("teaport-ab12.local"))
    assert same(again) == same(first), out
    # run as root or another account: OpenClaw not found in that $HOME, so no agent is
    # detected; that is not evidence of none, and the box keeps its agent and its name
    blind, out = _install(brain_env=as_text, prelude='AGENT_MODE=""\n')
    assert same(blind) == same(first), out


def test_the_agent_this_installer_onboarded_is_named_and_an_operators_choice_stays():
    # An agent the owner adds later (by voice, too) must not move the box off the one the
    # installer made: when this run onboarded OpenClaw (install_agent) the box names main;
    # an OpenClaw set up some other way keeps its own default (the brain falls back to main
    # only when it has none), also on an --install-agent run that found it already there.
    made, out = _install(prelude="AGENT_ONBOARDED=1; " + _agent("teaport-ab12.local"))
    assert made.get("OPENCLAW_AGENT_ID") == "main", out
    chosen = "".join(f"{k}={v}\n" for k, v in dict(made, OPENCLAW_AGENT_ID="work").items())
    kept, out = _install(brain_env=chosen,
                         prelude="AGENT_ONBOARDED=1; " + _agent("teaport-ab12.local"))
    assert kept["OPENCLAW_AGENT_ID"] == "work", out
    theirs, out = _install(prelude="INSTALL_AGENT=openclaw; AGENT_ONBOARDED=; "
                           + _agent("teaport-ab12.local"))
    assert "OPENCLAW_AGENT_ID" not in theirs, out
    # A later run (no onboarding this time) keeps what the first one named.
    again = "".join(f"{k}={v}\n" for k, v in made.items())
    later, out = _install(brain_env=again, prelude=_agent("teaport-ab12.local"))
    assert later["OPENCLAW_AGENT_ID"] == "main", out


def _onboard(*, marked: bool, found: bool) -> tuple[str, bool]:
    """install_agent as it is, its commands stubbed: (AGENT_ONBOARDED after it, whether
    the mark is there after it). `found`: an OpenClaw is already set up here."""
    t = pathlib.Path(tempdir("teaport-onboard-"))
    mark = t / "openclaw-onboarded"
    if marked:
        mark.write_text("")
    home = t / "home"
    (home / ".openclaw").mkdir(parents=True)
    body = (f'set -euo pipefail\nDRY_RUN=0 RUN_HOME="{home}" GATEWAY_PORT=18789 STATE="{t}"\n'
            + _line("AGENT_ONBOARDED=") + _line("AGENT_ONBOARDED_MARK=")
            + "log() { :; }; die() { echo DIE \"$*\"; exit 1; }; install_node_apt() { :; }\n"
            + "openclaw_spec() { echo openclaw@x; }; have() { return 0; }\n"
            + "SUDO() { if [ \"$1\" = install ]; then shift; command install \"$@\"; fi; }\n"
            + f'run() {{ : > "{home}/.openclaw/openclaw.json"; }}\n'
            + ("detect_agent() { AGENT_MODE=openclaw; }\n" if found
               else "detect_agent() { AGENT_MODE=; }\n")
            + _fn("install_agent") + 'install_agent\necho "onboarded=${AGENT_ONBOARDED}"\n')
    out = subprocess.run(["bash", "-c", body], capture_output=True, text=True, check=True).stdout
    return out.strip().rsplit("onboarded=", 1)[-1], mark.exists()


def test_a_retry_after_onboarding_still_names_the_agent_this_installer_made():
    # A first boot that onboarded and then stopped is retried: the retry finds the OpenClaw
    # it made (no onboarding again), and the mark says it is this installer's.
    assert _onboard(marked=True, found=True) == ("1", True)
    # An OpenClaw already there that this installer did not make: not named.
    assert _onboard(marked=False, found=True) == ("", False)
    # Onboarded now: named, and marked for a retry.
    assert _onboard(marked=False, found=False) == ("1", True)


ROUTING = {"provider": {"order": ["baseten", "groq"], "allow_fallbacks": True, "ignore": ["cerebras"]}}


def _routing(env: dict) -> dict | None:
    """LLM_EXTRA_BODY as the brain reads it (settings.parse_env: systemd's rules)."""
    from teaport_brain import settings
    raw = env.get("LLM_EXTRA_BODY")
    if raw is None:
        return None
    v = settings.parse_env(f"LLM_EXTRA_BODY={raw}\n")["LLM_EXTRA_BODY"]
    return json.loads(v) if v else {}


def test_gpt_oss_on_openrouter_is_routed_to_baseten_then_groq_never_cerebras():
    # The user's decision (2026-12-06): BaseTen first, Groq second, then OpenRouter's pick
    # among the rest, never Cerebras (#384's mid-reply breakdowns).
    env, out = _install()
    assert _routing(env) == ROUTING, out
    env, out = _install({"TEAPORT_LLM_BASE_URL": "https://openrouter.ai/api/v1"})
    assert _routing(env) == ROUTING, out
    # A repair of a box installed before this gets it too: the key was never there.
    env, out = _install(brain_env="LLM_BASE_URL=https://openrouter.ai/api/v1\nLLM_MODEL=openai/gpt-oss-120b\n")
    assert _routing(env) == ROUTING, out


def test_routing_is_only_for_gpt_oss_on_openrouter():
    env, out = _install({"TEAPORT_LLM_BASE_URL": "https://api.groq.com/openai/v1"})
    assert "LLM_EXTRA_BODY" not in env, out
    env, out = _install({"TEAPORT_LLM_MODEL": "deepseek/deepseek-v4.1-flash"})
    assert "LLM_EXTRA_BODY" not in env, out
    # a model the owner moved to on the configuration page: no gpt-oss routing on a repair
    env, out = _install(brain_env="LLM_BASE_URL=https://openrouter.ai/api/v1\nLLM_MODEL=other/model\n")
    assert "LLM_EXTRA_BODY" not in env, out


def test_the_owners_routing_stays_even_empty():
    mine = '{"provider":{"order":["deepinfra"]}}'
    env, out = _install(brain_env=("LLM_BASE_URL=https://openrouter.ai/api/v1\n"
                                   f"LLM_MODEL=openai/gpt-oss-120b\nLLM_EXTRA_BODY={mine}\n"))
    assert env["LLM_EXTRA_BODY"] == mine, out
    # set empty: no routing at all, and a repair does not put it back
    env, out = _install(brain_env=("LLM_BASE_URL=https://openrouter.ai/api/v1\n"
                                   "LLM_MODEL=openai/gpt-oss-120b\nLLM_EXTRA_BODY=\n"))
    assert env["LLM_EXTRA_BODY"] == "" and _routing(env) == {}, out


def test_a_repair_keeps_the_llm_it_has():
    # Nobody named an endpoint this run: the defaults are seeds, and lose to brain.env.
    env, out = _install(brain_env="LLM_BASE_URL=https://api.groq.com/openai/v1\nLLM_MODEL=custom\n")
    assert env["LLM_BASE_URL"] == "https://api.groq.com/openai/v1", out
    assert env["LLM_MODEL"] == "custom", out


def test_a_repair_that_moves_endpoint_takes_the_new_endpoint_s_model():
    # The old endpoint's model name would be rejected by the new one.
    env, out = _install({"TEAPORT_LLM_BASE_URL": "https://openrouter.ai/api/v1"},
                        brain_env="LLM_BASE_URL=https://api.groq.com/openai/v1\nLLM_MODEL=gpt-oss-120b\n")
    assert env["LLM_BASE_URL"] == "https://openrouter.ai/api/v1", out
    assert env["LLM_MODEL"] == "openai/gpt-oss-120b", out
    env, out = _install({"TEAPORT_LLM_BASE_URL": "https://api.groq.com/openai/v1"},
                        brain_env="LLM_BASE_URL=https://openrouter.ai/api/v1\nLLM_MODEL=openai/gpt-oss-120b\n")
    assert env["LLM_MODEL"] == "gpt-oss-120b", out
    # The same provider named again, however the URL is written, keeps its model.
    for had, named in (("https://api.groq.com/openai/v1", "https://api.groq.com/openai/v1"),
                       ("https://openrouter.ai/api/v1", "https://openrouter.ai/api/v1/"),
                       ('"https://openrouter.ai/api/v1"', "https://openrouter.ai/api/v1"),
                       ("https://openrouter.ai/api/v1\r", "https://OpenRouter.ai/api/v1"),
                       ("https://openrouter.ai/api/v1", "https://eu.openrouter.ai/api/v1")):
        env, out = _install({"TEAPORT_LLM_BASE_URL": named},
                            brain_env=f"LLM_BASE_URL={had}\nLLM_MODEL=custom/x\n")
        assert env["LLM_MODEL"] == "custom/x", (had, named, out)


def test_the_prompts_offer_what_the_box_has_and_a_new_endpoint_s_model():
    groq = "LLM_BASE_URL=https://api.groq.com/openai/v1\nLLM_MODEL=custom\n"
    env, out = _install(brain_env=groq, answers=["", "", "k"])        # Enter, Enter
    assert "[https://api.groq.com/openai/v1]" in out and "[custom]" in out, out
    assert env["LLM_BASE_URL"] == "https://api.groq.com/openai/v1" and env["LLM_MODEL"] == "custom", out
    env, out = _install(brain_env=groq, answers=["https://openrouter.ai/api/v1", "", "k"])
    assert "[openai/gpt-oss-120b]" in out, out
    assert env["LLM_BASE_URL"] == "https://openrouter.ai/api/v1", out
    assert env["LLM_MODEL"] == "openai/gpt-oss-120b", out
    env, out = _install(brain_env=groq, answers=["https://api.groq.com/openai/v1/", "", "k"])
    assert "[custom]" in out and env["LLM_MODEL"] == "custom", out        # same provider
    env, out = _install(answers=["", "", "k"])                          # a fresh install
    assert "[https://openrouter.ai/api/v1]" in out and "[openai/gpt-oss-120b]" in out, out
    assert env["LLM_MODEL"] == "openai/gpt-oss-120b", out


def test_both_engine_addresses_follow_the_engine_port():
    # The brain hears through TEAPORT_URL and speaks through ENGINE_TTS_URL: an install on
    # another port that wrote only the first left the device without a voice.
    def urls(env: dict) -> tuple:
        return env.get("TEAPORT_URL"), env.get("ENGINE_TTS_URL")
    at = lambda port: (f"ws://127.0.0.1:{port}/v1/realtime", f"ws://127.0.0.1:{port}/v1/tts")
    env, out = _install()
    assert urls(env) == at(8000), out
    moved, out = _install(prelude="ENGINE_PORT=9100\n")
    assert urls(moved) == at(9100), out
    # back on the default port, over what the other port's run (or a hand edit) left
    env, out = _install(brain_env="".join(f"{k}={v}\n" for k, v in moved.items()))
    assert urls(env) == at(8000), out


def test_a_fresh_install_paces_tts():
    env, out = _install()
    assert env["TTS_PACING"] == "lead" and env["TTS_EAGER"] == "low_lead", out


def test_a_repair_keeps_the_pacing_it_has():
    env, out = _install(brain_env="TTS_PACING=greedy\nTTS_EAGER=always\n")
    assert env["TTS_PACING"] == "greedy" and env["TTS_EAGER"] == "always", out


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
