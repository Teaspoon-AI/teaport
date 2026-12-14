"""A memory search that failed is not one that found nothing (teaport#539).

memory_search went through invoke_details, which drops invoke_ok's success flag, so a
timeout or a failed envelope read as zero hits. The search_memory tool then answered
"nothing relevant remembered", and the voice told the owner their facts did not exist.
memory_search now answers None for a failure and [] for a search that found nothing;
the tool reports None as unavailable, and the background prefetch stays silent on it.

The tool and the prefetch also have separate budgets: the tool's reply waits on its
search, the prefetch's does not.
"""
import asyncio
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from teaport_brain import openclaw_client as oc  # noqa: E402
from teaport_brain import tools  # noqa: E402
from teaport_brain.memory_recall import MemoryRecall  # noqa: E402
from teaport_brain.settings import setting  # noqa: E402

QUERY = "what color is the garden shed"


class _Gateway:
    """oc.invoke_tool answering `env` for the block, recording each call's timeout."""

    def __init__(self, env):
        self.env = env
        self.timeouts = []

    def __enter__(self):
        self._saved = oc.invoke_tool

        async def fake(tool, args, *, timeout=2.0):
            self.timeouts.append((tool, timeout))
            return self.env

        oc.invoke_tool = fake
        return self

    def __exit__(self, *exc):
        oc.invoke_tool = self._saved


def _ok(details):
    return {"ok": True, "result": {"details": details}}


class _Params:
    def __init__(self, arguments):
        self.arguments = arguments
        self.result = None

    async def result_callback(self, result, **_kw):
        self.result = result


def _tool_answer(query=QUERY):
    p = _Params({"query": query})
    asyncio.run(tools._search_memory(p))
    return p.result


def _is_unavailable(result):
    return ("error" in result and "unavailable" in result["error"]
            and "memories" not in result)


def test_a_timeout_reaches_the_voice_as_unavailable():
    # The real invoke_tool, on a gateway that answers after the budget.
    saved = oc._token, oc._invoke_sync
    oc._token = lambda: "test-token"

    def slow(tool, args, token, timeout):
        time.sleep(timeout + 1.0)
        return _ok({"results": [{"path": "MEMORY.md", "snippet": "The shed is green."}]})

    oc._invoke_sync = slow
    try:
        assert asyncio.run(oc.memory_search(QUERY, timeout=0.1)) is None
    finally:
        oc._token, oc._invoke_sync = saved
    # invoke_tool's answer for a timeout (and for any transport error) is None
    with _Gateway(None):
        assert asyncio.run(oc.memory_search(QUERY)) is None
        assert _is_unavailable(_tool_answer()), _tool_answer()


def test_a_not_ok_envelope_reaches_the_voice_as_unavailable():
    with _Gateway({"ok": False, "error": {"type": "tool_error", "message": "boom"}}):
        assert asyncio.run(oc.memory_search(QUERY)) is None
        assert _is_unavailable(_tool_answer()), _tool_answer()


def test_an_error_in_an_ok_envelope_reaches_the_voice_as_unavailable():
    with _Gateway(_ok({"kind": "error", "error": "provider_error"})):
        assert asyncio.run(oc.memory_search(QUERY)) is None
        assert _is_unavailable(_tool_answer()), _tool_answer()


def test_openclaws_unavailable_answer_reaches_the_voice_as_unavailable():
    # memory-core's answer when the embedding provider fails, the search runs past its
    # deadline or the index is paused (OpenClaw 2026.10.5 buildMemorySearchUnavailable
    # Result, fields abridged): ok, no kind, an empty results list.
    unavailable = {"results": [], "disabled": True, "unavailable": True,
                   "error": "embedding request failed",
                   "warning": "Memory search is unavailable due to an embedding/provider error."}
    with _Gateway(_ok(unavailable)):
        assert asyncio.run(oc.memory_search(QUERY)) is None
        assert _is_unavailable(_tool_answer()), _tool_answer()


def test_the_voice_is_told_not_to_retry_and_to_say_so():
    with _Gateway(None):
        said = _tool_answer()["error"]
    assert "Do not retry" in said and "can't check your memory" in said, said


def test_an_empty_search_still_reads_as_nothing_found():
    for details in ({"results": []}, {}, {"results": [{"path": "memory/dreaming/rem/x.md",
                                                       "snippet": "- Theme: sheds"}]}):
        with _Gateway(_ok(details)):
            assert asyncio.run(oc.memory_search(QUERY)) == [], details
            assert _tool_answer() == {"memories": [], "note": "nothing relevant remembered"}


def test_hits_still_reach_the_voice():
    found = {"results": [{"path": "MEMORY.md", "snippet": "The garden shed is green."}]}
    with _Gateway(_ok(found)):
        assert _tool_answer() == {"memories": ["The garden shed is green."]}


def test_a_short_query_is_not_a_failure():
    with _Gateway(None) as gw:
        assert asyncio.run(oc.memory_search("hi")) == []
    assert gw.timeouts == []


def test_the_tool_and_the_prefetch_have_separate_budgets():
    # Separate schema rows: setting one leaves the other at its default.
    assert setting("TEAPORT_MEMORY_SEARCH_TIMEOUT", env={"TEAPORT_RECALL_TIMEOUT": "9"}) == 4.5
    assert setting("TEAPORT_RECALL_TIMEOUT", env={"TEAPORT_MEMORY_SEARCH_TIMEOUT": "9"}) == 3.0
    assert setting("TEAPORT_MEMORY_SEARCH_TIMEOUT",
                   env={"TEAPORT_MEMORY_SEARCH_TIMEOUT": "8.5"}) == 8.5
    # and each module constant reads its own row
    assert oc.MEMORY_SEARCH_TIMEOUT == setting("TEAPORT_MEMORY_SEARCH_TIMEOUT")
    assert oc.RECALL_TIMEOUT == setting("TEAPORT_RECALL_TIMEOUT")

    saved = oc.MEMORY_SEARCH_TIMEOUT
    oc.MEMORY_SEARCH_TIMEOUT = 7.25  # distinct from RECALL_TIMEOUT whatever the env says
    try:
        with _Gateway(_ok({"results": []})) as gw:
            _tool_answer()

            async def prefetch():
                mr = MemoryRecall(context=None)
                mr._spawn(QUERY)
                await asyncio.sleep(0.05)

            asyncio.run(prefetch())
    finally:
        oc.MEMORY_SEARCH_TIMEOUT = saved
    assert gw.timeouts == [("memory_search", 7.25), ("memory_search", oc.RECALL_TIMEOUT)], \
        gw.timeouts
    assert oc.RECALL_TIMEOUT != 7.25


def main():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print(f"  ok {name}")


# ---- a slow search says a short line; a quick one stays silent -------------------------

class _Llm:
    def __init__(self, spoke=False):
        self._teaport_spoke = spoke
        self.frames = []

    async def push_frame(self, frame, *a, **k):
        self.frames.append(frame)


def _spoken(llm):
    from pipecat.frames.frames import TTSSpeakFrame
    return [f.text for f in llm.frames if isinstance(f, TTSSpeakFrame)]


def _run_wrapped(secs, spoke=False, fail=False, lang="en", captions_ahead=False, llm=None,
                 calls=1, beside=None):
    """tools._wrap around a search_memory handler that answers after `secs` (`calls` of them
    at once, and `beside`: another tool's name called alongside)."""
    from types import SimpleNamespace
    llm = llm or _Llm(spoke)
    answered = []

    async def handler(params):
        await asyncio.sleep(secs)
        if fail:
            raise RuntimeError("the gateway went away")
        await params.result_callback({"memories": []})

    async def cb(result, **kw):
        answered.append(result)
    def call(name, n):
        params = SimpleNamespace(arguments={"query": "an invented query"}, llm=llm, result_callback=cb,
                                 function_name=name, tool_call_id=f"t{n}", context=None)
        return tools._wrap(name, handler, lambda: lang, captions_ahead=captions_ahead)(params)

    async def go():
        names = ["search_memory"] * calls + ([beside] if beside else [])
        try:
            await asyncio.gather(*(call(nm, i) for i, nm in enumerate(names)))
        except RuntimeError:
            pass
        await asyncio.sleep(0.15)   # past the filler's time, had it not been cancelled
    real = dict(tools.LATE_FILLER_SECS)
    tools.LATE_FILLER_SECS["search_memory"] = 0.05
    try:
        asyncio.run(go())
    finally:
        tools.LATE_FILLER_SECS.clear()
        tools.LATE_FILLER_SECS.update(real)
    return _spoken(llm), answered


def test_a_slow_search_says_a_short_line_and_a_quick_one_nothing():
    spoken, answered = _run_wrapped(0.2)
    assert spoken == ["On it."] and answered, spoken
    spoken, _ = _run_wrapped(0.0)
    assert spoken == [], spoken
    # The model spoke first: no line of the brain's on top.
    spoken, _ = _run_wrapped(0.2, spoke=True)
    assert spoken == [], spoken
    # A handler that fails before the line is due says nothing late.
    spoken, _ = _run_wrapped(0.01, fail=True)
    assert spoken == [], spoken
    # In the session's language.
    spoken, _ = _run_wrapped(0.2, lang="es")
    assert spoken == ["Me pongo con ello."], spoken


def test_one_cover_line_for_parallel_calls():
    # Two searches at once: one "On it.", not two.
    spoken, _ = _run_wrapped(0.2, calls=2)
    assert spoken == ["On it."], spoken
    # A search beside a web_search, whose "Looking up ..." went out first: nothing more.
    spoken, _ = _run_wrapped(0.2, beside="web_search")
    assert spoken == ["Looking up an invented query."], spoken


def test_the_late_line_is_captioned_ahead_on_talk_and_kept_out_of_the_context():
    from pipecat.frames.frames import TTSSpeakFrame
    from teaport_brain.captions import CaptionedAheadFrame
    llm = _Llm()
    _run_wrapped(0.2, captions_ahead=True, llm=llm)
    kinds = [type(f).__name__ for f in llm.frames]
    speak = [f for f in llm.frames if isinstance(f, TTSSpeakFrame)]
    assert len(speak) == 1 and speak[0].append_to_context is False, kinds
    i_cap = next(i for i, f in enumerate(llm.frames) if isinstance(f, CaptionedAheadFrame))
    assert i_cap < llm.frames.index(speak[0]), kinds   # the caption before the audio


def test_one_line_per_completion_and_the_next_completion_may_say_its_own():
    """Through the real spoke tracker: a completion's web_search filler blocks the late
    line in that completion only; the next completion (LLMFullResponseStartFrame) resets."""
    from pipecat.frames.frames import LLMFullResponseStartFrame
    llm = _Llm()
    tools._install_spoke_tracker(llm)
    asyncio.run(llm.push_frame(LLMFullResponseStartFrame()))
    _run_wrapped(0.2, beside="web_search", llm=llm)
    asyncio.run(llm.push_frame(LLMFullResponseStartFrame()))   # the model answers, then calls again
    _run_wrapped(0.2, llm=llm)
    assert _spoken(llm) == ["Looking up an invented query.", "On it."], _spoken(llm)


def test_no_late_line_in_agent_first():
    real = tools.AGENT_FIRST
    tools.AGENT_FIRST = True
    try:
        spoken, _ = _run_wrapped(0.2)
    finally:
        tools.AGENT_FIRST = real
    assert spoken == [], spoken


def test_the_late_line_comes_after_a_warm_search():
    # 0.8-1.5 s warm on the device (#539): those stay silent.
    assert tools.LATE_FILLER_SECS["search_memory"] > 1.5


if __name__ == "__main__":
    main()
    print("ALL PASS")
