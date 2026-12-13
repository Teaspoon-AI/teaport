"""web_search with a provider that answers rather than lists, and other providers'
result fields (teaport#533).

OpenClaw's perplexity plugin on an OpenRouter key gives details {"content", "citations"}:
a Markdown answer with [n] citation markers, not results[]. Read as results it was zero
results, and the voice said nothing was found. Exa, Brave and Perplexity's structured
search put a result's excerpt in "description", not DuckDuckGo's "snippet".
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from teaport_brain import openclaw_client as oc  # noqa: E402
from teaport_brain import tools  # noqa: E402


class _Details:
    """oc.invoke_tool answering an ok envelope with `details` for the block."""

    def __init__(self, details):
        self.details = details

    def __enter__(self):
        self._saved = oc.invoke_tool

        async def fake(tool, args, *, timeout=2.0):
            return {"ok": True, "result": {"details": self.details}}

        oc.invoke_tool = fake
        return self

    def __exit__(self, *exc):
        oc.invoke_tool = self._saved


class _Params:
    def __init__(self, arguments):
        self.arguments = arguments
        self.result = None

    async def result_callback(self, result, **_kw):
        self.result = result


def _wrapped(text):
    # The gateway's wrapping of external content, as the plugin's payload carries it.
    return ('\n<<<EXTERNAL_UNTRUSTED_CONTENT id="0123abcd">>>\nSource: Web Search\n---\n'
            f'{text}\n<<<END_EXTERNAL_UNTRUSTED_CONTENT id="0123abcd">>>')


def _answer(content, citations=()):
    return {"query": "q", "provider": "perplexity", "model": "perplexity/sonar",
            "tookMs": 900, "content": _wrapped(content), "citations": list(citations),
            "externalContent": {"untrusted": True, "source": "web_search", "wrapped": True}}


def test_an_answer_is_one_answer_with_its_sources():
    a = _answer("The town library opened in **1921**.[1][2]",
                ["https://www.example.org/history", "https://example.org/about",
                 "https://news.example.com/a", "https://b.example.net/", "https://c.example.net/"])
    with _Details(a):
        got = asyncio.run(oc.web_search("when did the town library open"))
    assert got == [{"answer": "The town library opened in 1921.",
                    "sources": ["example.org", "news.example.com", "b.example.net"]}], got


def test_the_voice_model_gets_the_answer_not_no_results():
    with _Details(_answer("Paris is the capital of France.[1]", ["https://example.org/"])):
        p = _Params({"query": "capital of France"})
        asyncio.run(tools._web_search(p))
    assert p.result == {"answer": "Paris is the capital of France.",
                        "sources": ["example.org"]}, p.result


def test_markup_and_citation_markers_are_not_spoken():
    got = oc._spoken_answer("It is **cool and sunny**, with a *light* `north` wind.[5][6] [11]")
    assert got == "It is cool and sunny, with a light north wind.", got


def test_a_list_becomes_sentences():
    got = oc._spoken_answer("Two ways to get there:\n- **By bus** from the station[1]\n"
                            "- By train, every hour.[2]\n1. A third, on foot")
    assert got == "Two ways to get there: By bus from the station. By train, every hour. A third, on foot.", got


def test_an_offer_at_the_end_is_dropped():
    got = oc._spoken_answer("The museum opens at 10 am.[1] If you want, I can also give "
                            "you the **holiday hours**.")
    assert got == "The museum opens at 10 am.", got
    got = oc._spoken_answer("It is 9.2 million people. Would you like the metro figure?")
    assert got == "It is 9.2 million people.", got
    got = oc._spoken_answer("- City proper: 9.2 million\n- Metro area: 21.8 million\n\n"
                            "If you want, I can also break it down into city vs. metro area.")
    assert got == "City proper: 9.2 million. Metro area: 21.8 million.", got


def test_a_last_sentence_that_answers_is_kept():
    got = oc._spoken_answer("Quotes range from $47,704 to $48,609. If you want a single "
                            "figure, the exchange's closing price is the one to use")
    assert got.endswith("the one to use."), got


def test_a_long_answer_is_cut_at_a_sentence_end():
    sentence = "This is one sentence of a long news roundup about many things. "
    got = oc._spoken_answer(sentence * 30)
    assert len(got) <= oc.ANSWER_MAX_CHARS and got.endswith("things."), got


def test_an_empty_answer_is_no_results():
    with _Details(_answer("   [1]")):
        assert asyncio.run(oc.web_search("nothing")) == []


def test_a_description_is_the_snippet():
    # Exa's shape (fields abridged): the excerpt in "description".
    exa = {"provider": "exa", "results": [
        {"title": "Library hours", "url": "https://example.org/hours",
         "description": "Open Monday to Saturday, 9 to 5.", "siteName": "example.org"}]}
    with _Details(exa):
        got = asyncio.run(oc.web_search("library hours"))
    assert got == [{"title": "Library hours", "snippet": "Open Monday to Saturday, 9 to 5.",
                    "site": "example.org"}], got


def test_duckduckgo_results_are_unchanged():
    ddg = {"provider": "duckduckgo", "results": [
        {"title": "Library hours", "url": "https://example.org/hours",
         "snippet": "Open daily.", "siteName": "example.org"}]}
    with _Details(ddg):
        got = asyncio.run(oc.web_search("library hours"))
        p = _Params({"query": "library hours"})
        asyncio.run(tools._web_search(p))
    assert got == [{"title": "Library hours", "snippet": "Open daily.", "site": "example.org"}]
    assert p.result == {"results": got}, p.result


def main():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print(f"  ok {name}")


if __name__ == "__main__":
    main()
    print("ALL PASS")
