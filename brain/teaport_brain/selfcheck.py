#
# selfcheck.py — "does this venv actually run the brain?", asked before it ships.
#
# CI's brain-deb job builds the package and runs this against the installed tree
# (python -m teaport_brain.selfcheck, by the package's own interpreter). A clean
# `uv sync` proves the lock resolved, not that the result works on this box: the risk
# pyproject.toml names is a compiled extension (onnxruntime, loudness) breaking under a
# numpy major, which only shows up when those extensions actually run. So this does more
# than import them — it pushes audio through the two ONNX models the pipeline loads in
# process (Silero VAD, which also measures loudness, and Smart Turn v3).
#
# Both models are built through onnx_sessions.install() first, as build_agent_session
# builds them: the check runs the sessions the brain runs (shared, CPU arena off), not
# pipecat's stock ones.
#
# Hermetic on purpose: no engine, no LLM, no network, no services touched. It is safe to
# run against a venv that is not live yet, and on a box whose engine is busy with a call.
# Exit 0 = pass; anything else names the check that failed.
#
import importlib
import sys

import numpy as np

SAMPLE_RATE = 16000


def _check_imports():
    # Both front-ends of teaport-brain: the /talk relay and the SIP listener. Importing
    # each pulls in the shared pipeline and every service
    # module, so a missing or ABI-broken dependency anywhere in the tree fails here.
    for mod in ("teaport_brain.gateway_server", "teaport_brain.sip_server"):
        importlib.import_module(mod)
    # And what the server loads at startup beyond its imports (jiter, a compiled
    # extension, comes in only with openai's chat API).
    from teaport_brain.services import warm_first_use_imports
    warm_first_use_imports()


def _install_onnx_sessions():
    # Not a pass/fail on the sharing itself: a site that did not take still builds a
    # working (per-session) model, and tests/test_onnx_sessions.py is what fails on the
    # pipecat bump that would cause it. This only has to run before the two checks below.
    from teaport_brain import onnx_sessions
    onnx_sessions.install()


def _check_vad():
    from pipecat.audio.utils import calculate_audio_volume
    from pipecat.audio.vad.silero import SileroVADAnalyzer

    vad = SileroVADAnalyzer(sample_rate=SAMPLE_RATE)
    vad.set_sample_rate(SAMPLE_RATE)  # what the transport does at StartFrame
    # Straight to the model and the loudness meter, NOT through voice_confidence() or
    # analyze_audio(): voice_confidence catches every exception, logs it and returns 0 —
    # a valid-looking confidence — so an ONNX session that throws on every frame would
    # pass through it. And analyze_audio only measures loudness once its window holds a
    # 400 ms BS.1770 gating block, so a handful of frames never runs the extension at all.
    # A 440 Hz tone at speech level: silence can short-circuit either.
    t = np.arange(SAMPLE_RATE // 2) / SAMPLE_RATE  # 0.5 s, more than one gating block
    tone = (np.sin(2 * np.pi * 440 * t) * 8000).astype(np.int16)
    n = vad.num_frames_required()
    for i in range(4):
        conf = float(np.asarray(vad._model(tone[i * n:(i + 1) * n].astype(np.float32) / 32768.0, SAMPLE_RATE)).ravel()[0])
        if not 0.0 <= conf <= 1.0:  # also rejects NaN
            raise RuntimeError(f"Silero VAD returned an out-of-range confidence: {conf!r}")
    volume = calculate_audio_volume(tone.tobytes(), SAMPLE_RATE)
    # A tone this loud measures well above the absolute gate; 0 means the meter is broken.
    if not 0.0 < volume <= 1.0:
        raise RuntimeError(f"loudness measured a speech-level tone as {volume!r}")


class _ModelSpy:
    """Stands in front of Silero's model and records what it was really given, and
    whether it raised: pipecat's voice_confidence swallows the exception into a 0."""

    def __init__(self, model):
        self.model, self.calls, self.raised = model, [], []

    def __call__(self, x, sr):
        self.calls.append((int(np.shape(x)[-1]), sr))
        try:
            return self.model(x, sr)
        except Exception as e:  # noqa: BLE001 — recorded, then pipecat's to swallow
            self.raised.append(e)
            raise

    def __getattr__(self, name):
        return getattr(self.model, name)


def _check_narrowband_vad():
    # The analyzer phone calls run (SIP_VAD_SAMPLE_RATE=8000, the default since #215):
    # agent_session's own class, so the mixin is composed the way sessions compose it.
    # Its 8 kHz conversion depends on a pipecat private (the _sample_rate behind a
    # read-only sample_rate property), and when that assumption broke on 2026-09-10
    # nothing failed: every frame raised inside voice_confidence, which logs and returns
    # 0, and calls simply had no VAD. So this goes through voice_confidence -- the path
    # that hides the break -- and asks the model itself what it ran at.
    from teaport_brain.agent_session import _vad_cls
    from teaport_brain.endpointing import NarrowbandSileroMixin
    from pipecat.audio.vad.silero import SileroOnnxModel, SileroVADAnalyzer
    from typing import cast

    # _vad_cls builds the analyzer with type(): a SileroVADAnalyzer subclass whose bases
    # the dynamic construction erases; the cast names it for the constructor's signature.
    cls = cast(type[SileroVADAnalyzer], _vad_cls(8000))
    vad = cls(sample_rate=SAMPLE_RATE)
    if not isinstance(vad, NarrowbandSileroMixin):
        raise RuntimeError("the 8000 analyzer is not the narrowband one")
    vad.set_sample_rate(SAMPLE_RATE)
    # The spy stands in for the model duck-typed (__call__ plus attribute pass-through,
    # _ModelSpy): pipecat declares the slot SileroOnnxModel, so name it for pyright.
    spy = _ModelSpy(vad._model)
    vad._model = cast(SileroOnnxModel, spy)
    t = np.arange(SAMPLE_RATE // 2) / SAMPLE_RATE
    tone = (np.sin(2 * np.pi * 440 * t) * 8000).astype(np.int16)
    n = vad.num_frames_required()
    for i in range(4):
        conf = float(np.asarray(vad.voice_confidence(tone[i * n:(i + 1) * n].tobytes())).ravel()[0])
        if not 0.0 <= conf <= 1.0:  # also rejects NaN
            raise RuntimeError(f"the narrowband VAD returned an out-of-range confidence: {conf!r}")
    if spy.raised or spy.calls != [(n // 2, 8000)] * 4:
        raise RuntimeError(f"the narrowband VAD did not run Silero at 8 kHz: model calls "
                           f"{spy.calls}, raised {spy.raised[:1]!r}")
    if vad.sample_rate != SAMPLE_RATE:
        raise RuntimeError(f"the narrowband VAD left the analyzer at {vad.sample_rate} Hz")


def _check_smart_turn():
    from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3

    st = LocalSmartTurnAnalyzerV3(sample_rate=SAMPLE_RATE)
    st.set_sample_rate(SAMPLE_RATE)
    rng = np.random.default_rng(0)
    audio = (rng.standard_normal(SAMPLE_RATE) * 0.05).astype(np.float32)
    result = st._predict_endpoint(audio)
    prob = result.get("probability")
    if prob is None or not 0.0 <= prob <= 1.0:
        raise RuntimeError(f"Smart Turn v3 returned no usable probability: {result!r}")


def main() -> int:
    checks = [
        ("import both front-ends + the first-use warm-up", _check_imports),
        ("shared ONNX sessions (onnx_sessions)", _install_onnx_sessions),
        ("Silero VAD (onnxruntime) + loudness", _check_vad),
        ("Silero VAD at 8 kHz (the phone's narrowband analyzer)", _check_narrowband_vad),
        ("Smart Turn v3 (onnxruntime)", _check_smart_turn),
    ]
    for name, fn in checks:
        try:
            fn()
        except Exception as e:  # noqa: BLE001 — every failure is reported, by name
            print(f"selfcheck FAILED: {name}: {type(e).__name__}: {e}", file=sys.stderr)
            return 1
        print(f"selfcheck ok: {name}")
    print(f"selfcheck passed (python {sys.version.split()[0]}, numpy {np.__version__})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
