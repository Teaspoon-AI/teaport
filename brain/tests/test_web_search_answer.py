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
    # OpenClaw's payload gives each citation as {"url": ...}.
    return {"query": "q", "provider": "perplexity", "model": "perplexity/sonar", "kind": "answer",
            "tookMs": 900, "content": _wrapped(content),
            "citations": [{"url": u} for u in citations],
            "externalContent": {"untrusted": True, "source": "web_search", "wrapped": True}}


def test_an_answer_is_one_answer_with_its_sources():
    a = _answer("The town library opened in **1921**.[1][2]",
                ["https://www.example.org/history", "https://example.org/about",
                 "https://news.example.com/a", "https://b.example.net/", "https://c.example.net/"])
    with _Details(a):
        got = asyncio.run(oc.web_search("when did the town library open"))
    assert got == [{"answer": "The town library opened in 1921.",
                    "sources": ["example.org", "news.example.com", "b.example.net"]}], got


def test_plain_url_citations_are_read_too():
    a = _answer("Paris.")
    a["citations"] = ["https://www.example.org/x", {"url": "https://news.example.com/y"}, 7, None]
    with _Details(a):
        got = asyncio.run(oc.web_search("capital of France"))
    assert got[0]["sources"] == ["example.org", "news.example.com"], got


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
    # a line of its own, so the stop in "vs." does not hide it
    got = oc._spoken_answer("- City proper: 9.2 million\n- Metro area: 21.8 million\n\n"
                            "If you want, I can also break it down into city vs. metro area.")
    assert got == "City proper: 9.2 million. Metro area: 21.8 million.", got


def test_an_offer_with_its_own_list_is_dropped():
    got = oc._spoken_answer("Top stories: a new compiler, a space probe.\n\nIf you want, I "
                            "can also give you:\n- the top 10 with points, or\n- the stories "
                            "sorted by comments.")
    assert got == "Top stories: a new compiler, a space probe.", got


def test_what_follows_an_offer_is_kept():
    # Only the closing offer goes: an answer after one, or an opener that answers, stays.
    for text in (
            "Tomorrow will be sunny with a high of 30. If you'd like, I can give the hourly "
            "forecast. A storm warning is in effect from 6 pm.",
            "The museum opens at 10. Would you like to know more? It closes at 6 on Sundays.",
            "Rome is the capital. I can also confirm that it has 2.8 million people.",
            "It is sunny. Let me know if you plan to go out: take sunscreen, the UV index is 9.",
            "The stock fell. If you want to buy, I can't advise; consult a broker."):
        assert oc._spoken_answer(text) == text, (text, oc._spoken_answer(text))


def test_an_answer_that_is_all_offer_is_not_emptied():
    text = "If you want the short version, I can sum it up: Canberra is the capital."
    assert oc._spoken_answer(text) == text
    with _Details(_answer(text)):
        assert asyncio.run(oc.web_search("capital of Australia"))[0]["answer"] == text


def test_a_last_sentence_that_answers_is_kept():
    got = oc._spoken_answer("Quotes range from $47,704 to $48,609. If you want a single "
                            "figure, the exchange's closing price is the one to use")
    assert got.endswith("the one to use."), got


def test_numbers_years_and_names_survive():
    got = oc._spoken_answer("2023. was a good year\nsee the [2024] report on __init__ and "
                            "5*3 = 15, about $47.7K at 9:00 a.m., e.g. today.[3]")
    assert got == ("2023. was a good year. see the [2024] report on __init__ and 5*3 = 15, "
                   "about $47.7K at 9:00 a.m., e.g. today."), got


def test_headings_and_links_are_plain_text():
    got = oc._spoken_answer("## Opening hours\nSee [the library site](https://example.org/h) "
                            "for holidays.")
    assert got == "Opening hours. See the library site for holidays.", got


def test_a_long_answer_is_cut_at_a_sentence_end():
    sentence = "This is one sentence of a long news roundup about many things. "
    got = oc._spoken_answer(sentence * 30)
    assert len(got) <= oc.ANSWER_MAX_CHARS and got.endswith("things."), got


def test_a_long_mandarin_answer_is_cut_at_its_full_stop_within_the_cap():
    text = "\u5e93\u5e03\u5170\u662f\u6fb3\u5927\u5229\u4e9a\u7684\u9996\u90fd\u3002" * 100
    got = oc._spoken_answer(text)
    assert len(got) <= oc.ANSWER_MAX_CHARS and got.endswith("\u3002"), got[-10:]
    assert not got.endswith("\u3002."), got[-10:]


def test_a_long_answer_with_no_stop_or_space_stays_within_the_cap():
    got = oc._spoken_answer("x" * 2000)
    assert len(got) <= oc.ANSWER_MAX_CHARS and got.endswith(" ..."), len(got)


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
