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

# The shape OpenClaw 2026.10.5's web_search gave for a bot-blocked DuckDuckGo search
# (normalizeWebSearchOutput: the message wrapped as external content, a docs link).
PROVIDER_ERROR = {"kind": "error", "provider": "duckduckgo", "error": "provider_error",
                  "message": '\n<<<EXTERNAL_UNTRUSTED_CONTENT id="0123abcd">>>\nSource: Web '
                             "Search\n---\nprovider_error: Search failed. Check this search "
                             "provider's configuration and connection, or choose another "
                             'provider.\n<<<END_EXTERNAL_UNTRUSTED_CONTENT id="0123abcd">>>',
                  "docs": "https://docs.openclaw.ai/tools/web"}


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


def test_the_log_gives_the_http_status_and_never_the_message():
    # OpenClaw's message for a provider that failed with an HTTP status (WebSearchProvider
    # Error.toResult): the status is logged, the provider's text is not.
    from loguru import logger
    lines = []
    sink = logger.add(lambda m: lines.append(str(m)), level="DEBUG", format="{message}")
    failed = dict(PROVIDER_ERROR, message='\n<<<EXTERNAL_UNTRUSTED_CONTENT id="0123abcd">>>\n'
                  "Source: Web Search\n---\nprovider_error: Search failed (HTTP 403). Check "
                  "this search provider's credentials SECRET-WORDS\n"
                  '<<<END_EXTERNAL_UNTRUSTED_CONTENT id="0123abcd">>>')
    try:
        with _Envelope(_ok(failed)):
            assert asyncio.run(oc.web_search("anything here")) is None
        with _Envelope(_ok(PROVIDER_ERROR)):
            asyncio.run(oc.web_search("anything here"))
    finally:
        logger.remove(sink)
    said = [ln for ln in lines if "failed in an ok envelope" in ln]
    assert len(said) == 2 and "http=403" in said[0] and "http=-" in said[1], said
    assert all("provider=duckduckgo" in ln for ln in said), said
    assert not any("SECRET-WORDS" in ln or "credentials" in ln for ln in lines), lines


def test_only_a_three_digit_ascii_status_is_logged():
    # A provider's own text can reach the message (OpenClaw folds "<error>: <message>"):
    # nothing of it is logged but an ASCII three-digit status.
    from loguru import logger
    lines = []
    sink = logger.add(lambda m: lines.append(str(m)), level="DEBUG", format="{message}")
    try:
        for message in ("HTTP SECRET", "HTTP 4031 here", "(HTTP \u0664\u0660\u0663)"):
            with _Envelope(_ok(dict(PROVIDER_ERROR, message=message))):
                asyncio.run(oc.web_search("anything here"))
    finally:
        logger.remove(sink)
    said = [ln for ln in lines if "failed in an ok envelope" in ln]
    assert len(said) == 3 and all(ln.rstrip().endswith("http=-") for ln in said), said


def test_an_answer_is_not_a_failure():
    # OpenClaw 2026.10.5's answer shape (a provider that answers): kind "answer".
    answer = {"kind": "answer", "provider": "perplexity", "content": "Quillbury.",
              "citations": [{"url": "https://example.org/"}]}
    with _Envelope(_ok(answer)):
        assert asyncio.run(oc.invoke_ok("web_search", {"query": "x"})) == (True, answer)


def test_a_real_empty_search_is_still_no_results():
    with _Envelope(_ok({"kind": "results", "provider": "duckduckgo", "results": []})):
        assert asyncio.run(oc.web_search("zzqx nothing matches")) == []
        p = _Params({"query": "zzqx nothing matches"})
        asyncio.run(tools._web_search(p))
    assert p.result == {"results": [], "note": "no results found"}, p.result


def test_results_pass_through():
    hit = {"title": "Ford Motor Company", "url": "https://ford.com/", "snippet": "Founded in 1903.",
           "siteName": "ford.com"}
    with _Envelope(_ok({"kind": "results", "provider": "duckduckgo", "results": [hit]})):
        assert asyncio.run(oc.web_search("ford")) == [
            {"title": "Ford Motor Company", "snippet": "Founded in 1903.", "site": "ford.com"}]


def test_any_tool_failing_in_an_ok_envelope_is_a_failure():
    # invoke_ok serves every tool, so the rule is the envelope's, not web_search's. (A
    # real web_fetch failure is a not-ok envelope: OpenClaw's web_fetch throws.)
    with _Envelope(_ok({"kind": "error", "error": "provider_error"})):
        assert asyncio.run(oc.web_fetch("https://example.com/")) is None


def test_an_error_field_without_kind_is_not_a_failure():
    # Only kind "error" counts: memory_search's unavailable answer (OpenClaw 2026.10.5,
    # memory-core tools.shared.ts) carries an "error" field but no kind, and invoke_ok
    # passes it. memory_search reads its "unavailable" itself, as a failure (#539).
    unavailable = {"results": [], "disabled": True, "unavailable": True,
                   "error": "memory search unavailable"}
    with _Envelope(_ok(unavailable)):
        assert asyncio.run(oc.invoke_ok("memory_search", {"query": "milk"})) == (True, unavailable)
        assert asyncio.run(oc.memory_search("where is the milk")) is None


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
