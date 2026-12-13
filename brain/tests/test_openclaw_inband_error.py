"""A tool that fails inside an ok envelope is a failure (teaport#530).

OpenClaw 2026.10.5 answers a web_search provider failure with ok true and details
{"kind": "error", ...}. Taken as details it read as zero results, and the voice was told
"no results found" instead of that search is unavailable.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from teaport_brain import openclaw_client as oc  # noqa: E402
from teaport_brain import tools  # noqa: E402

# The shape OpenClaw 2026.10.5's duckduckgo provider gave for a bot-blocked search.
PROVIDER_ERROR = {"kind": "error", "provider": "duckduckgo", "error": "provider_error",
                  "message": "provider_error: Search failed. Check this search "
                             "provider's configuration and connection, or choose "
                             "another provider."}


class _Envelope:
    """oc.invoke_tool answering `env` for the block."""

    def __init__(self, env):
        self.env = env

    def __enter__(self):
        self._saved = oc.invoke_tool

        async def fake(tool, args, *, timeout=2.0):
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


def test_an_error_in_an_ok_envelope_is_a_failure():
    with _Envelope(_ok(PROVIDER_ERROR)):
        assert asyncio.run(oc.invoke_ok("web_search", {"query": "x"})) == (False, {})
        assert asyncio.run(oc.web_search("ford motor company founded")) is None


def test_the_voice_hears_search_is_unavailable_not_no_results():
    with _Envelope(_ok(PROVIDER_ERROR)):
        p = _Params({"query": "ford motor company founded"})
        asyncio.run(tools._web_search(p))
    assert "error" in p.result and "unavailable" in p.result["error"], p.result
    assert "results" not in p.result, p.result


def test_a_real_empty_search_is_still_no_results():
    with _Envelope(_ok({"results": []})):
        assert asyncio.run(oc.web_search("zzqx nothing matches")) == []
        p = _Params({"query": "zzqx nothing matches"})
        asyncio.run(tools._web_search(p))
    assert p.result == {"results": [], "note": "no results found"}, p.result


def test_results_pass_through():
    hit = {"title": "Ford Motor Company", "snippet": "Founded in 1903.", "siteName": "ford.com"}
    with _Envelope(_ok({"results": [hit]})):
        assert asyncio.run(oc.web_search("ford")) == [
            {"title": "Ford Motor Company", "snippet": "Founded in 1903.", "site": "ford.com"}]


def test_web_fetch_error_in_an_ok_envelope_is_a_failure():
    with _Envelope(_ok({"kind": "error", "error": "fetch_failed"})):
        assert asyncio.run(oc.web_fetch("https://example.com/")) is None


def test_a_missing_key_error_without_kind_is_a_failure():
    # A provider plugin with no key configured (OpenClaw's perplexity plugin's shape).
    missing = {"error": "missing_perplexity_api_key",
               "message": "web_search (perplexity) needs an API key.",
               "docs": "https://docs.openclaw.ai/tools/web"}
    with _Envelope(_ok(missing)):
        assert asyncio.run(oc.web_search("ford motor company founded")) is None


def test_an_error_field_of_a_success_is_not_a_failure():
    # Only kind "error" and the missing-key code count: another tool's success may
    # carry an "error" field of its own (invoke_ok serves every tool).
    with _Envelope(_ok({"running": False, "error": "no page open"})):
        assert asyncio.run(oc.invoke_ok("browser", {"action": "status"})) == (
            True, {"running": False, "error": "no page open"})


def test_a_web_fetch_success_still_passes():
    # The shape OpenClaw 2026.10.5's web_fetch gave for a page (fields abridged).
    page = {"url": "https://example.com/", "finalUrl": "https://example.com/",
            "contentType": "text/html", "status": 200, "title": "Example Domain",
            "extractMode": "markdown", "extractor": "readability",
            "text": "Example Domain. This domain is for use in examples.",
            "externalContent": {"untrusted": True, "source": "web_fetch", "wrapped": True},
            "truncated": False}
    with _Envelope(_ok(page)):
        assert asyncio.run(oc.web_fetch("https://example.com/")).startswith("Example Domain")


def test_a_memory_search_success_still_passes():
    # The shape OpenClaw 2026.10.5's memory_search gave (fields abridged).
    found = {"results": [{"path": "memory/notes.md", "snippet": "Buy oat milk.",
                          "score": 0.7, "source": "memory", "startLine": 1, "endLine": 2}],
             "provider": "openai-compatible", "model": "baai/bge-m3", "citations": "auto"}
    with _Envelope(_ok(found)):
        assert asyncio.run(oc.invoke_details("memory_search", {"query": "milk"})) == found


def test_details_without_kind_are_unchanged():
    with _Envelope(_ok({"sessions": [{"key": "a"}]})):
        assert asyncio.run(oc.invoke_ok("sessions_list", {})) == (True, {"sessions": [{"key": "a"}]})


def main():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print(f"  ok {name}")


if __name__ == "__main__":
    main()
    print("ALL PASS")
