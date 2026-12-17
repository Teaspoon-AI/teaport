#
# MemoryRecall §4A free-wins, headless (no gateway needed): patches
# recall_mod.memory_search with a controllable fake and asserts the three new
# behaviors —
#   1. single-flight: a fresher interim cancels the in-flight (shorter-query) search;
#   2. cancel-at-final: a search still running at the final transcript is cancelled;
#   3. freshness-rank (§4A.1): a stale short-prefix result completing LATE must not
#      clobber a fresher long-prefix result that already landed;
#   4. pending_messages() before the final is exactly what the final injects (the
#      speculative reply's snapshot relies on it), and nothing once it has;
#   5. the search itself skips OpenClaw's dreaming notes (staged past turns), and its
#      limit counts the memory's own hits;
#   6. a failed search (memory_search -> None, #539) is silent: nothing injected, and it
#      never clears a hit an earlier search of the turn found.
#
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from teaport_brain import memory_recall as recall_mod  # noqa: E402
from teaport_brain.memory_recall import MemoryRecall  # noqa: E402

from pipecat.frames.frames import (  # noqa: E402
    Frame,
    InterimTranscriptionFrame,
    StartFrame,
    TranscriptionFrame,
)
from pipecat.pipeline.pipeline import Pipeline  # noqa: E402
from pipecat.workers.runner import WorkerRunner  # noqa: E402
from pipecat.pipeline.worker import PipelineWorker  # noqa: E402
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor  # noqa: E402


class StubContext:
    def __init__(self):
        self.messages = []

    def add_message(self, m):
        self.messages.append(m)


def make_fake(delays, record, default=0.01):
    """A fake memory_search: returns ['hit-len-N'] after a per-length delay, recording
    which query lengths started / completed / were cancelled."""
    async def fake(query, max_results=3):
        qlen = len(query)
        record.setdefault("started", []).append(qlen)
        try:
            await asyncio.sleep(delays.get(qlen, default))
        except asyncio.CancelledError:
            record.setdefault("cancelled", []).append(qlen)
            raise
        record.setdefault("completed", []).append(qlen)
        return [f"hit-len-{qlen}"]
    return fake


def _interim(text):
    return InterimTranscriptionFrame(text, "", "")


def _final(text):
    return TranscriptionFrame(text, "", "")


class _Sink(FrameProcessor):
    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)


def _make_source(steps, started):
    """Source that, once the pipeline starts, runs a list of (delay, frame) steps.

    `started` is set when the StartFrame arrives, which is what _drive waits on."""
    class _Src(FrameProcessor):
        async def process_frame(self, frame: Frame, direction: FrameDirection):
            await super().process_frame(frame, direction)
            await self.push_frame(frame, direction)
            if isinstance(frame, StartFrame):
                started.set()
                self.create_task(self._go())

        async def _go(self):
            for delay, f in steps:
                await asyncio.sleep(delay)
                if callable(f):      # a probe, run between frames
                    f()
                else:
                    await self.push_frame(f)
    return _Src()


async def _drive(mr, steps, settle=0.6):
    """Run `steps` through `mr`, then cancel. `settle` is measured from the StartFrame.

    Waiting for the start rather than sleeping a flat 0.6 s from launch is not a
    refinement: starting a pipeline costs 1.26 s on the appliance (Jetson Orin Nano,
    measured 2026-09-06) against near-zero on a desktop, so the flat sleep cancelled the
    pipeline BEFORE its StartFrame had even arrived. No step ever ran, nothing was
    injected, and all three scenarios failed there with an empty context -- reading
    exactly like a MemoryRecall regression on the one platform that ships. `settle` now
    budgets only what it is named for: the steps and the searches they start."""
    started = asyncio.Event()
    task = PipelineWorker(Pipeline([_make_source(steps, started), mr, _Sink()]))
    run = asyncio.create_task(WorkerRunner(handle_sigint=False).run(task))
    try:
        await asyncio.wait_for(started.wait(), timeout=30)
        await asyncio.sleep(settle)
    finally:
        await task.cancel()
        try:
            await asyncio.wait_for(run, timeout=10)
        except Exception:
            pass


async def scenario_single_flight():
    ctx = StubContext()
    record = {}
    recall_mod.memory_search = make_fake({}, record)  # all fast
    mr = MemoryRecall(ctx)
    short = "what's the weather"                              # len 18
    long = "what's the weather in paris this weekend please"  # len 47 (+29 -> re-fires)
    await _drive(mr, [
        (0.05, _interim(short)),
        (0.0, _interim(long)),
        (0.1, _final(long)),
    ])
    injected = [m for m in ctx.messages if "hit-len" in m.get("content", "")]
    assert len(injected) == 1, f"expected 1 injection, got: {ctx.messages}"
    assert "hit-len-47" in injected[0]["content"], injected[0]["content"]
    assert 47 in record.get("completed", []), record
    assert 18 not in record.get("completed", []), f"len-18 should have been superseded: {record}"
    print("OK single-flight: freshest (len-47) injected; len-18 search superseded")


async def scenario_cancel_at_final():
    ctx = StubContext()
    record = {}
    recall_mod.memory_search = make_fake({}, record, default=0.5)  # slow: still running
    mr = MemoryRecall(ctx)
    q = "tell me a story about cats"  # len 26
    await _drive(mr, [
        (0.05, _interim(q)),
        (0.05, _final(q)),   # final arrives long before the 0.5s search completes
    ])
    assert not any("hit-len" in m.get("content", "") for m in ctx.messages), ctx.messages
    assert 26 in record.get("cancelled", []), record
    assert 26 not in record.get("completed", []), record
    assert mr._inflight is None
    print("OK cancel-at-final: in-flight search cancelled, nothing injected")


async def scenario_freshness_guard():
    ctx = StubContext()
    record = {}
    # Short query completes LATE; long query completes EARLY. Bypass single-flight
    # (null _inflight) so BOTH run uncancelled — exactly the out-of-order completion
    # that imperfect cancellation produces in production with real executor threads.
    recall_mod.memory_search = make_fake({13: 0.3, 40: 0.02}, record)
    mr = MemoryRecall(ctx)
    mr._spawn("x" * 13)
    mr._inflight = None          # short search is no longer the single-flight handle
    mr._spawn("y" * 40)
    await asyncio.sleep(0.5)      # long lands at ~0.02, stale short lands at ~0.3
    assert set(record.get("completed", [])) == {13, 40}, f"both should complete: {record}"
    assert mr._latest == ["hit-len-40"], f"stale short clobbered fresh long: {mr._latest}"
    assert mr._latest_len == 40, mr._latest_len
    print("OK freshness-rank: late stale (len-13) did not clobber fresh (len-40)")


async def scenario_pending_is_what_the_final_injects():
    ctx = StubContext()
    record = {}
    recall_mod.memory_search = make_fake({}, record)  # fast
    mr = MemoryRecall(ctx)
    q = "remind me what I like to drink"
    seen = {}
    await _drive(mr, [
        (0.0, lambda: seen.__setitem__("before", mr.pending_messages())),
        (0.05, _interim(q)),
        (0.1, lambda: seen.__setitem__("pending", mr.pending_messages())),
        (0.0, _final(q)),
        (0.05, lambda: seen.__setitem__("after", mr.pending_messages())),
    ])
    assert seen["before"] == [], seen
    injected = [m for m in ctx.messages if "hit-len" in m.get("content", "")]
    assert len(injected) == 1 and seen["pending"] == injected, (seen, ctx.messages)
    assert seen["after"] == [], "the final spent it: nothing pending for the next turn"
    print("OK pending: pending_messages() before the final == what the final injected")


async def scenario_a_failed_search_is_silent():
    # memory_search answers None when the search failed (a timeout, a gateway error).
    async def failing(query, max_results=3):
        await asyncio.sleep(0.01)
        return None

    ctx = StubContext()
    recall_mod.memory_search = failing
    mr = MemoryRecall(ctx)
    q = "what was the name of the bakery on elm street"
    await _drive(mr, [(0.05, _interim(q)), (0.1, _final(q))])
    assert ctx.messages == [], ctx.messages
    assert mr._latest == [] and mr._inflight is None, (mr._latest, mr._inflight)

    # A failure after a hit leaves the hit: the longer query failed, it found nothing.
    record = {}
    found = make_fake({}, record)

    async def mixed(query, max_results=3):
        return await (failing if len(query) == 50 else found)(query, max_results)

    recall_mod.memory_search = mixed
    mr = MemoryRecall(StubContext())
    mr._spawn("y" * 40)
    await asyncio.sleep(0.05)
    mr._spawn("z" * 50)
    await asyncio.sleep(0.05)
    assert mr._latest == ["hit-len-40"] and mr._latest_len == 40, (mr._latest, mr._latest_len)
    print("OK failed search: nothing injected, an earlier hit kept")


async def scenario_dreaming_notes_are_not_memories():
    """The search itself (openclaw_client.memory_search, which the search_memory tool
    shares): OpenClaw's dreaming stages past turns under memory/dreaming/ and the gateway
    indexes them with the memory. Recalled, they were earlier sessions' answers told as
    today's (2026-10-24). They are skipped, and the limit counts the memory's hits."""
    from teaport_brain import openclaw_client as oc

    def hit(path, text):
        return {"path": path, "snippet": text, "source": "memory"}

    results = [hit("memory/dreaming/light/2026-10-24.md", "- Candidate: Assistant: The top story is ..."),
               hit("memory/dreaming/rem/2026-10-24.md", "- Theme: lookups"),
               hit("memory/.dreams/session-corpus/2026-10-23.txt", "User: ..."),
               hit("MEMORY.md", "Prefers metric units."),
               hit("memory/2026-10-23.md", "Has a sister named Lena."),
               hit("memory/2026-10-20.md", "Plays the cello.")]
    calls = []

    async def fake_invoke(tool, args, timeout=None):
        calls.append((tool, args))
        return True, {"results": results}

    orig = oc.invoke_ok
    oc.invoke_ok = fake_invoke
    try:
        got = await oc.memory_search("what do you remember about me", max_results=2)
    finally:
        oc.invoke_ok = orig
    assert calls and calls[0][0] == "memory_search", calls
    assert got == ["Prefers metric units.", "Has a sister named Lena."], got
    print("OK dreaming: staged notes skipped, the limit counts the memory's own hits")


async def main():
    orig = recall_mod.memory_search
    try:
        await scenario_single_flight()
        await scenario_cancel_at_final()
        await scenario_freshness_guard()
        await scenario_pending_is_what_the_final_injects()
        await scenario_a_failed_search_is_silent()
        await scenario_dreaming_notes_are_not_memories()
    finally:
        recall_mod.memory_search = orig
    print("\nALL OK")


if __name__ == "__main__":
    asyncio.run(main())
