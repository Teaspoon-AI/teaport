# teaport-brain

The teaport voice brain, packaged for install: the Pipecat pipeline (engine STT →
your LLM → engine TTS) with heard-grounded barge-in, memory recall, and tools.

```
uv sync --locked                     # in brain/ — venv from uv.lock, the validated closure
GATEWAY_TOKEN=<token> uv run teaport-brain --port 7861   # serves the OpenClaw plugin at ws://127.0.0.1:7861/talk
```

Needs the engine reachable at `TEAPORT_URL` (STT + TTS); it is not started here.
Without `GATEWAY_TOKEN` it refuses to start; `TEAPORT_ALLOW_NO_AUTH=1` runs it open, for
development. It listens on `BRAIN_LISTEN`, 127.0.0.1 by default.
Config lives in the environment — see the [Settings reference](https://docs.teaspoon.tech/reference/settings/).

## Layout

`teaport_brain/` is the import closure of the entry point, `gateway_server` (the
`teaport-brain` console script) — nothing in it is reachable only from tests or dev
harnesses. Some highlights:

- `gateway_server` — the `/talk` WebSocket + `/health` app, `main()`; starts the SIP front-end.
- `sip_server` — the SIP front-end: phone calls from the `teaport-sip` gateway's socket, in
  the same process and event loop.
- `session_arbiter` — one conversation at a time: who gets the engine's single STT slot
  (Talk, the box's mic, a phone call), and what the others are told.
- `services` — the LLM/STT/TTS factories (provider selection reads the env at call time).
- `endpointing` — the endpointing policy: VAD gates, Smart Turn v3 threshold, barge-in guard.
- `transcript_ledger` / `heard_context` — heard-grounding: what the user actually *heard*.
- `reply_hold` / `speech_onset` — hold a fresh reply while the caller is talking again; a
  faster "speech has begun" read off the VAD's own confidences.
- `barge_pause` / `playout_pause` — pause playout the moment the user talks over the bot
  (the phone, Talk and the room; TEAPORT_BARGE_PAUSE_TALK and _ROOM turn the last two off),
  cancel on their words, resume on none.
- `tools` / `openclaw_client` / `memory_recall` — tool calls, memory read/write, consults.

A WebRTC dev-harness entry is deliberately **not** part of this package: it would drag
the SmallWebRTC transport + its prebuilt frontend into a product install. `services.py`
is the shared factory, so nothing is lost.

## Tests

```
uv sync --locked --project brain
uv run --project brain python -m pytest brain/tests/test_suite.py -q
```

From the lock, not `pip install pytest`: the suite stops at the start in a venv that
does not hold what `uv.lock` installs (`brain/tests/README.md`, "Setting up a dev box").

`tests/test_suite.py` is the gate. The `test_*.py` files are standalone scripts (each
exits nonzero on failure); the suite runs them one per subprocess, which is why pytest
is configured to collect only the aggregate.

Two of them need the box, not just a venv: `test_engine_text_stream.py` needs a **live
engine** on `ENGINE_TTS_STREAM_URL`, and `test_remember_tool.py` calls a **live LLM** (it
asserts the model emits the `remember` tool call, so it can flake on model behavior).
The rest are hermetic — see `brain/tests/README.md` for the current count and the
mechanism that keeps this list from going stale again.
