"""web_search with a provider that answers rather than lists (teaport#533).

OpenClaw's perplexity plugin on an OpenRouter key gives details {"kind": "answer",
"content", "citations"}: a Markdown answer with [n] citation markers, not results[]. Read
as results it was zero results, and the voice said nothing was found. All text here is
invented: places, figures and wording (no captured web text in the repo).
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
    # OpenClaw's wrapping of external content (normalizeWebSearchOutput).
    return ('\n<<<EXTERNAL_UNTRUSTED_CONTENT id="0123abcd">>>\nSource: Web Search\n---\n'
            f'{text}\n<<<END_EXTERNAL_UNTRUSTED_CONTENT id="0123abcd">>>')


def _answer(content, urls=()):
    # The gateway's answer shape: each citation {"url": ...}.
    return {"kind": "answer", "query": "q", "provider": "perplexity", "tookMs": 900,
            "content": _wrapped(content), "citations": [{"url": u} for u in urls],
            "externalContent": {"untrusted": True, "source": "web_search", "wrapped": True}}


def test_an_answer_is_one_answer_with_its_sources_and_the_note():
    a = _answer("The Larkfield footbridge opened in **1911**.[1][2]",
                ["https://www.example.org/history", "https://example.org/about",
                 "https://news.example.com/a", "https://b.example.net/", "https://c.example.net/"])
    with _Details(a):
        got = asyncio.run(oc.web_search("when did the larkfield footbridge open"))
    assert got == [{"answer": "The Larkfield footbridge opened in 1911.",
                    "sources": ["example.org", "news.example.com", "b.example.net"],
                    "note": oc.ANSWER_NOTE}], got


def test_the_sources_are_the_cited_ones_first():
    a = _answer("Quillbury is the capital[3], on the river[1][3].",
                ["https://one.example/", "https://two.example/", "https://three.example/",
                 "https://four.example/"])
    with _Details(a):
        got = asyncio.run(oc.web_search("capital of Norvale"))
    assert got[0]["sources"] == ["three.example", "one.example", "two.example"], got


def test_a_marker_out_of_range_names_no_source():
    # [0] and [9] name no citation: [0] is not the last one.
    a = _answer("Quillbury[0] is on the river[1][9].",
                ["https://one.example/", "https://two.example/", "https://three.example/"])
    with _Details(a):
        got = asyncio.run(oc.web_search("capital of Norvale"))
    assert got[0]["sources"] == ["one.example", "two.example", "three.example"], got


def test_plain_url_citations_are_read_too():
    a = _answer("Quillbury.")
    a["citations"] = ["https://www.example.org/x", {"url": "https://news.example.com/y"}, 7, None,
                      "http://[::1"]
    with _Details(a):
        got = asyncio.run(oc.web_search("capital of the made-up land"))
    assert got[0]["sources"] == ["example.org", "news.example.com"], got


def test_the_voice_model_gets_the_answer_not_no_results():
    with _Details(_answer("Quillbury is the capital of Norvale.[1]", ["https://example.org/"])):
        p = _Params({"query": "capital of Norvale"})
        asyncio.run(tools._web_search(p))
    assert p.result == {"answer": "Quillbury is the capital of Norvale.",
                        "sources": ["example.org"], "note": oc.ANSWER_NOTE}, p.result


def test_markup_and_citation_markers_are_not_spoken():
    got = oc._spoken_answer("It will be **mild and dry**, with a *gentle* `east` breeze.[5][6] [11]")
    assert got == "It will be mild and dry, with a gentle east breeze.", got


def test_a_list_becomes_sentences():
    got = oc._spoken_answer("Two ways across:\n- **By ferry** from the quay[1]\n"
                            "- By bus, every half hour.[2]\n1. A third, on foot")
    assert got == "Two ways across: By ferry from the quay. By bus, every half hour. A third, on foot.", got
    got = oc._spoken_answer("Pick one:\n- the early ferry, or\n- the late bus")
    assert got == "Pick one: the early ferry, or the late bus.", got
    got = oc._spoken_answer("Puede ir:\n- en el ferry temprano, o\n- en el autobús")
    assert got == "Puede ir: en el ferry temprano, o en el autobús.", got
    got = oc._spoken_answer("Si va:\n- col traghetto delle 9, e\n- col bus")
    assert got == "Si va: col traghetto delle 9, e col bus.", got
    got = oc._spoken_answer("- \u4e00\uff0c\n- \u4e8c")
    assert got == "\u4e00\uff0c \u4e8c.", got
    got = oc._spoken_answer("- Vitamin C\n- Vitamin E\n- Type O")
    assert got == "Vitamin C. Vitamin E. Type O.", got
    got = oc._spoken_answer("- Rich in vitamins A, C, E\n- Types A, B, O\n- Low in salt")
    assert got == "Rich in vitamins A, C, E. Types A, B, O. Low in salt.", got
    got = oc._spoken_answer("- il treno, ed\n- il bus, oppure\n- a piedi")
    assert got == "il treno, ed il bus, oppure a piedi.", got
    # without a comma, a last word "or" / "e" ends its item
    got = oc._spoken_answer("- Trade or\n- Lago di Como e\n- Fine")
    assert got == "Trade or. Lago di Como e. Fine.", got
    got = oc._spoken_answer("- It may rain\u2026\n- or not")
    assert got == "It may rain\u2026 or not.", got
    got = oc._spoken_answer("\u5f00\u653e\u65f6\u95f4\uff1a\n- \u5468\u4e00 9\u70b9")
    assert got == "\u5f00\u653e\u65f6\u95f4\uff1a \u5468\u4e00 9\u70b9.", got


def test_nothing_is_cut_for_its_words():
    # An offer, a sentence after one, an opener that answers: all kept. ANSWER_NOTE asks
    # the voice model not to pass an offer on; telling one from an answer by its words
    # lost answers.
    for text in ("The gallery opens at 11. If you’d like, I can also list the late openings.",
                 "Mostly dry, highs of 14.\n\nIf you'd like, I can give the hourly forecast. "
                 "A flood warning is in effect from 6 pm.",
                 "Here is what I found.\nIf you want the short version, I can sum it up:\n"
                 "Quillbury is the capital.",
                 "Shares fell 3%. If you want to buy, I can’t advise; ask a broker."):
        got = oc._spoken_answer(text)
        for part in ("list the late openings", "flood warning", "Quillbury is the capital",
                     "ask a broker"):
            if part in text:
                assert part in got, (text, got)


def test_numbers_years_and_names_survive():
    got = oc._spoken_answer("1998. was a dry year\nsee the [2031] survey and "
                            "6*7 = 42, about $12.5K at 7:30 a.m., e.g. today, -4 °C.[3]")
    assert got == ("1998. was a dry year. see the [2031] survey and 6*7 = 42, "
                   "about $12.5K at 7:30 a.m., e.g. today, -4 °C."), got


def test_web_addresses_are_not_spoken():
    # owed.clean_outcome's rule: an address read aloud is noise.
    got = oc._spoken_answer("Tickets are on https://tickets.example.org/larkfield today.")
    assert "http" not in got and "example.org" not in got and got.startswith("Tickets are on"), got
    got = oc._spoken_answer("Tickets are sold at [tickets.example.org] from Monday.")
    assert got == "Tickets are sold at from Monday.", got
    # a label or dash an address leaves goes with it; a lead-in with no address stays
    got = oc._spoken_answer("Phone: 555-0100\nWebsite: https://larkfield.example.org\n"
                            "**Larkfield Hall** \u2014 https://hall.example.org\nHours:\n- 9 to 5")
    assert got == "Phone: 555-0100. Larkfield Hall. Hours: 9 to 5.", got
    # an address inside a lead-in: the lead-in stays
    got = oc._spoken_answer("Larkfield Library (www.larkfield.example.org) hours:\n- Mon: 9-5")
    assert got == "Larkfield Library hours: Mon: 9-5.", got
    got = oc._spoken_answer("Opening hours (https://lark.example.org/hours):\n- Mon: 9-5")
    assert got == "Opening hours: Mon: 9-5.", got
    got = oc._spoken_answer("Site: [larkfield.example.org]\nOpen daily.")
    assert got == "Open daily.", got


def test_headings_links_tables_and_rules_are_plain_text():
    got = oc._spoken_answer("## Opening times\nSee [the town page](https://example.org/h) "
                            "or [Larkfield](https://example.org/wiki/Larkfield_(village)).\n\n"
                            "| Day | Open |\n|---|:--:|\n| Mon | 9-5 |\n___\n===\nEnd")
    assert got == ("Opening times. See the town page or Larkfield. Day, Open. Mon, 9-5. End."), got


def test_a_long_answer_is_cut_at_a_sentence_end():
    sentence = "This is one sentence of a long roundup about many things. "
    got = oc._spoken_answer(sentence * 30)
    assert len(got) <= oc.ANSWER_MAX_CHARS and got.endswith("things. ..."), got[-30:]


def test_a_long_answer_is_cut_after_its_last_whole_line():
    # A list item or a paragraph is a cut no guess makes: preferred to a stop inside one.
    lines = ["Item number %d is about one thing, and a second, and a third." % i
             for i in range(40)]
    got = oc._spoken_answer("\n".join("- " + ln for ln in lines))
    assert len(got) <= oc.ANSWER_MAX_CHARS and got.endswith("a third. ..."), got[-30:]
    assert got.count("Item number") * len(lines[0]) > oc.ANSWER_MAX_CHARS * 0.8


def test_an_abbreviation_is_not_where_it_is_cut():
    # "U.S." / "vs." / "Dec." end no sentence: cut there, the text would read whole.
    filler = "Filler words go here for a while. " * 25
    for tail in ("Prices in the U.S. rose by four percent this year and more after that.",
                 "The town proper vs. the wider county differ by a lot in every count.",
                 "The newest item is from Dec. 3 and covers the upgrade in full detail.",
                 "It reopens on Sept. 14 with a new wing and a cafe on the top floor.",
                 "El museo abre aprox. a las 10 y cierra a las 18 todos los martes.",
                 "The desk is staffed (approx. 9 to 5) on most weekdays of the year."):
        got = oc._spoken_answer(filler + tail * 3)
        assert got.endswith(". ..."), got[-60:]
        for abbreviation in ("U.S. ...", "vs. ...", "Dec. ...", "Sept. ...", "aprox. ...",
                             "approx. ..."):
            assert not got.endswith(abbreviation), got[-60:]
        assert len(got) <= oc.ANSWER_MAX_CHARS


def test_a_stop_too_early_is_not_where_it_is_cut():
    # The only stop in the first third: cut at a word instead, not after two words.
    text = "Short one. " + "word " * 400
    got = oc._spoken_answer(text)
    assert len(got) > oc.ANSWER_MAX_CHARS // 2 and got.endswith("word ..."), got[-20:]
    assert len(got) <= oc.ANSWER_MAX_CHARS


def test_a_whole_line_is_preferred_to_a_sentence_end():
    # Each item holds a stop that looks like a sentence end and is not ("U.S."): the cut
    # is after the last whole item, not inside one.
    got = oc._spoken_answer("\n".join("- Item %d is a fine thing made by the old works in "
                                      "the U.S." % i for i in range(30)))
    assert got.endswith("in the U.S. ...") and len(got) <= oc.ANSWER_MAX_CHARS, got[-40:]


def test_whole_lines_just_over_a_third_are_kept():
    # Whole lines past a third of the cap are where it is cut, not a later stop.
    first = "Alpha " * 52 + "end."                  # 316 characters, just over a third
    got = oc._spoken_answer(first + "\n" + "This long paragraph goes on. " * 40)
    assert got == first + " ...", (len(got), got[-30:])


def test_short_whole_lines_give_way_to_a_sentence_end():
    # Whole lines that fit come to under a third of the cap: cut at a sentence end in the
    # long line after them instead, not after a few words.
    text = "Intro.\n" + "This long paragraph goes on and on about many things. " * 40
    got = oc._spoken_answer(text)
    assert got.endswith("many things. ...") and len(got) > oc.ANSWER_MAX_CHARS // 2, got[-30:]


def test_many_short_lines_stay_within_the_cap():
    # Each joining space counts: 120 short items come to more than the cap.
    got = oc._spoken_answer("\n".join("- Item abc" for _ in range(120)))
    assert len(got) <= oc.ANSWER_MAX_CHARS and got.endswith("Item abc. ..."), (len(got), got[-20:])


def test_a_line_one_over_the_room_is_not_kept():
    # The second line would fit but for the space that joins it: it is not kept, and the
    # answer stays within the cap.
    room = oc.ANSWER_MAX_CHARS - len(" ...")
    first = "a" * 399 + "."
    second = "b" * (room - len(first) - 1) + "."        # one over, with the joining space
    got = oc._spoken_answer(first + "\n" + second + "\n" + "c" * 50)
    assert got == first + " ...", (len(got), got[-10:])


def test_a_long_answer_with_no_stop_is_cut_at_a_word():
    got = oc._spoken_answer("word " * 400)
    assert len(got) <= oc.ANSWER_MAX_CHARS and got.endswith("word ..."), got[-20:]


def test_a_space_only_near_the_start_is_not_where_it_is_cut():
    got = oc._spoken_answer("word " + "x" * 1000)
    assert len(got) == oc.ANSWER_MAX_CHARS and got.endswith("x ..."), (len(got), got[:12])


def test_a_long_answer_with_no_stop_or_space_stays_within_the_cap():
    got = oc._spoken_answer("x" * 2000)
    assert len(got) == oc.ANSWER_MAX_CHARS and got.endswith("x ..."), len(got)


def test_a_long_mandarin_answer_is_cut_at_its_full_stop_within_the_cap():
    text = "库布兰是小镇的名字。" * 100
    got = oc._spoken_answer(text)
    assert len(got) <= oc.ANSWER_MAX_CHARS and got.endswith("。 ..."), got[-10:]
    assert "。." not in got, got[-10:]


def test_an_empty_answer_is_no_results():
    with _Details(_answer("   [1]")):
        assert asyncio.run(oc.web_search("nothing at all")) == []


def test_results_rows_are_unwrapped():
    # Every provider's rows as OpenClaw gives them: title, snippet and siteName wrapped.
    rows = {"kind": "results", "provider": "duckduckgo", "results": [
        {"title": _wrapped("Gallery hours"), "url": "https://example.org/hours",
         "snippet": _wrapped("Open daily."), "siteName": _wrapped("example.org")}]}
    with _Details(rows):
        got = asyncio.run(oc.web_search("gallery hours"))
        p = _Params({"query": "gallery hours"})
        asyncio.run(tools._web_search(p))
    assert got == [{"title": "Gallery hours", "snippet": "Open daily.", "site": "example.org"}], got
    assert p.result == {"results": got}, p.result


def main():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print(f"  ok {name}")


if __name__ == "__main__":
    main()
    print("ALL PASS")
