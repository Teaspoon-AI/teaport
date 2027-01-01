#
# owed.py (#203): the record, the note, the evidence -- unit tests, and the ledger's
# settle feed into it.
#
# brain/formal/Owed.tla leads the code; the rows these stand in for are named on each.
# The texts are pinned to what the replay rounds measured (the #203 design notes,
# harness spec_round3..5): the judge replays through owed.render, so a reworded note
# here is a different experiment.
#
# Run: python test_owed.py   (or via pytest test_suite.py)
#
import asyncio
import json
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pinned_pipecat import require_pinned  # noqa: E402

require_pinned()

from pipecat.frames.frames import (  # noqa: E402
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    InterruptionFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    TTSAudioRawFrame,
    TTSStartedFrame,
    TTSStoppedFrame,
    TTSTextFrame,
)
from pipecat.processors.aggregators.llm_context import LLMContext  # noqa: E402
from pipecat.utils.text.base_text_aggregator import AggregationType  # noqa: E402

from teaport_brain import owed  # noqa: E402
from teaport_brain import wake_gate  # noqa: E402
from teaport_brain.followup_gate import SYSTEM_NOTICE_TAG  # noqa: E402
from teaport_brain.owed import (  # noqa: E402
    CLOSED, DROPPED, OWED, Owed, Record, Reply, clean_outcome, render, spoken_tokens,
    terms_of,
)
from teaport_brain.transcript_ledger import TranscriptLedger, _unheard  # noqa: E402

# ---- the #203 session (box .105, 2026-10-16 22:27; ctx-3263 in the design notes) ----
HN_RAW = ("Top story right now (score 1,255 · 2,253 comments):\n\n- **Title:** Tesla "
          "Roadster\n- **URL:** \n\n(Posted by `shekhar101`.)")
CAL_REQ = "Check the user's calendar for anything on Friday afternoon."
HN_REQ = "Fetch the current top story from Hacker News and give its title and URL."
# spec_round3.clean(): what every replay round handed the model as the result.
HN_CLEAN = ("Top story right now (score 1,255 · 2,253 comments):\n\n- Title: Tesla "
            "Roadster\n\n(Posted by shekhar101.)")
LEAD_IN = "The top story on Hacker News right now"      # what the caller heard (#203)
TOP5_RAW = ("Here are the current top 5 Hacker News stories:\n\n1. **Tesla Roadster** — \n"
            "2. **Ultramarine 1 Flash** — \n3. **Llama.cpp on a jailbroken PS5: run any "
            "GGUF model natively on the console** — \n4. **Claude reveals ECDSA curve "
            "origins** — \n5. **Butlerian Jihad** — \n\nPulled live from the HN "
            "Firebase API just now.")
TOP5_REQ = "Fetch the current top 5 stories from Hacker News with their titles and URLs."

# ---- the measured texts (spec_round3.final_note, round 4 S3, round 5 FIRST_C / RE_S) --
MEASURED_FOOTER = (
    "Say only what a result says. If they want something it doesn't include (a link, more "
    "detail, other items), say you don't have that and offer to look it up; never fill it "
    "in yourself, and never read out web addresses. Don't look up again what a result "
    "already answers. If they're busy with something else or asked you to wait, don't push "
    "it.")
# #387 replaced round 5's "Lead with the answer, then say what it answers (\"<answer> is …\")",
# which was read out ("That answers your request."): test_owed_note_eval.py, 2026-11-09.
MEASURED_FIRST = ("Nothing else is going on: tell them now in one or two short spoken sentences. "
                  "Start with the answer itself, in a full sentence, not with their question, "
                  "and don't talk about your reply or their request.")
MEASURED_REOFFER = (
    "They haven't heard this yet and the conversation has gone quiet. If their last words asked "
    "you to wait and they haven't come back to you, call stay_silent. Otherwise mention it once "
    "in passing, in one short sentence that says what it's about and gives the answer (\"By the "
    "way, that ... is ...\").")


def measured_note(status="They have NOT heard this yet.", run=None, run_first=False):
    """spec_round3.final_note + spec_round4.note_with, verbatim."""
    t = (SYSTEM_NOTICE_TAG + "\nResults you have for the user. Each is everything that result "
         f"contains.\n1. They asked: \"{HN_REQ}\"\n   Result: {HN_CLEAN}\n   {status}\n"
         + MEASURED_FOOTER)
    if run and run_first:
        head, rest = t.split("\n", 1)
        t = head + "\n" + run + "\n" + rest
    elif run:
        t += "\n" + run
    return t


def hn_record(**kw):
    return Record.make("call-hn", HN_REQ, clean_outcome(HN_RAW), **kw)


def tool_round(key="call-hn", request=HN_REQ, placeholder=None):
    return [
        {"role": "system", "content": "persona"},
        {"role": "user", "content": "Can you look up what the top story on Hacker News is?"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": key, "type": "function",
             "function": {"name": "openclaw_agent_consult", "arguments": json.dumps({"question": request})}}]},
        {"role": "tool", "tool_call_id": key,
         "content": placeholder or json.dumps({"status": "working_in_background"})},
    ]


# =============================================================== the outcome, cleaned


def test_the_203_answer_cleans_to_what_the_replays_measured():
    assert clean_outcome(HN_RAW) == HN_CLEAN, repr(clean_outcome(HN_RAW))


def test_a_numbered_list_becomes_dash_lines_and_loses_its_dangling_dashes():
    out = clean_outcome(TOP5_RAW)
    assert "—" not in out and "**" not in out, out
    assert "1." not in out.split("\n")[2], "the list numbering would clash with the note's"
    assert [ln for ln in out.split("\n") if ln.startswith("- ")] == [
        "- Tesla Roadster", "- Ultramarine 1 Flash",
        "- Llama.cpp on a jailbroken PS5: run any GGUF model natively on the console",
        "- Claude reveals ECDSA curve origins", "- Butlerian Jihad"], out


def test_openclaw_meta_notes_links_and_addresses_go():
    raw = ("The top story is **\"Tesla Roadster\"** — a link straight to [tesla.com/roadster]. "
           "See [the thread](https://news.ycombinator.com/item?id=1) or https://x.y/z.\n\n"
           "<details><summary>Centonote</summary>Firebase API</details>\n\n"
           "*Recollect note:* per USER.md I was told to use the \"Open Claw tool\" for HN.")
    out = clean_outcome(raw)
    for gone in ("tesla.com", "http", "ycombinator", "Recollect", "Centonote", "Firebase",
                 "USER.md", "**"):
        assert gone not in out, (gone, out)
    assert "the thread" in out and "Tesla Roadster" in out, out


# =============================================================== the spoken form, terms


def test_a_number_is_one_token_however_it_is_written():
    assert spoken_tokens("1,255") == spoken_tokens("twelve hundred fifty-five") == ["1255"]
    assert spoken_tokens("2,253") == spoken_tokens("two thousand two hundred fifty three")
    assert spoken_tokens("the one I like")[:2] == ["the", "one"], "a lone 'one' is a word"


def test_the_203_terms_are_the_answer_not_the_question():
    """DESIGN §5: terms = {tesla, roadster, shekhar101, 1255, 2253}. "top", "story",
    "hacker", "news", "title" are the request's; "score", "comments", "posted" common."""
    assert hn_record().terms == {"tesla", "roadster", "shekhar101", "1255", "2253"}


def test_a_contraction_is_no_term_and_a_possessive_is_its_word():
    """The #204 review: split on the apostrophe, "they're" and "you'll" left the terms
    "re" and "ll", so "Sorry, they're still checking -- you'll hear back" was about "They're
    open until nine tonight, and you'll find them ...". A clitic contraction is one token
    and common; "Joy's" is "joy"; a name with an apostrophe stays whole."""
    toks = spoken_tokens("They're open, you'll see; I've, I'd, I'm, don't, Toy Joy's, O'Brien")
    assert toks == ["they're", "open", "you'll", "see", "i've", "i'd", "i'm", "don't", "toy",
                    "joy", "o'brien"], toks
    rec = Record.make("k", "Is the pharmacy on Lamar open tonight?",
                      "They're open until nine tonight, and you'll find them next to the H-E-B.")
    assert not rec.about("Sorry, they're still checking -- you'll hear back in a moment.")
    assert terms_of("Got it, I'll remember that Ann is your wife.",
                    "Remember that my wife's name is Ann.") == frozenset()


def test_a_script_without_spaces_is_one_token_per_character():
    assert spoken_tokens("東京タワー") == ["東", "京", "タ", "ワ", "ー"]


# =============================================================== the about gate


def test_a_telling_and_a_lead_in_are_about_it_and_a_deferral_is_not():
    """Only a reply ABOUT a record is judged or counts toward the backstop (#210). The
    #203 lead-in restates the question: about it, and the gist judge says it gave nothing.
    "Sure, take your time." meets an outcome with "time" in it on a common word only."""
    rec = hn_record()
    assert rec.about(LEAD_IN) and rec.about("Tesla Roadster is the top story.")
    dentist = Record.make("k", "When is my dentist appointment?",
                          "Your dentist appointment is at 3 pm on Thursday; arrive in good time.")
    for line in ("Sure, take your time.", "No rush, just let me know when you're ready.",
                 "Okay, I'll wait.", None, ""):
        assert not dentist.about(line), line


def test_a_word_is_a_whole_token_not_a_substring():
    rec = Record.make("k", "Where is the parcel?", "It is in Rome.")
    assert not rec.about("Romeo called earlier.") and rec.about("It's in Rome, yes.")


def test_the_callers_words_make_a_reply_about_it_too():
    """A consult's request is the model's, its question the caller's (2026-10-23 14:06,
    a one-fact answer): a reply that answers in the caller's words is about it."""
    rec = Record.make("k", "What year was the Harborview Lighthouse first lit?",
                      "The Harborview Lighthouse was first lit in 1871.",
                      question="Sure, go find out what year that was.")
    assert rec.asked == "Sure, go find out what year that was."
    assert rec.about("1871 is the year the Harborview Lighthouse was first lit.")
    assert not rec.about("Got it—just let me know if there's anything else you'd like.")
    assert Record.make("k", "What year?", "In 1871.").asked == "What year?"


def test_a_reply_about_another_question_is_not_about_it():
    """2026-10-24 02:04-02:05: two records were closed by the backstop with replies about
    another question -- one shared the consult request's "search", the other the result's
    "not". A meta verb is a common word, and yes/no/not say what a reply is about only
    when the answer is a bare yes or no."""
    consult = Record.make("k", "Search for the professional affiliation of Dana Whitlock.",
                          "No professional affiliation for a Dana Whitlock turned up.",
                          question="Okay, keep going.")
    assert not consult.about("I don't have that information. Let me know if you'd like me "
                             "to search for it.")
    assert consult.about("No professional affiliation for a Dana Whitlock turned up.")
    sync = Record.make("k2", "Just find out where she works.",
                       "Dana Whitlock has no public profile; her role is not listed.")
    assert not sync.about("I'm not finding any details on that camera setup.")
    yes = Record.make("k3", "Is the pharmacy open?", "Yes.")
    assert yes.about("Yes, it is.") and not yes.about("Sorry, still checking.")


def test_a_billing_failure_offers_settings_where_the_tool_is():
    """A consult refused for billing (402): where open_settings is offered, the outcome
    says the owner can fix it there and to call the tool on a yes; elsewhere it doesn't."""
    _, plain = owed.failure_outcome("error", "HTTP 402 Payment Required")
    _, hint = owed.failure_outcome("error", "HTTP 402 Payment Required", settings=True)
    assert "billing" in plain and "open_settings" not in plain
    assert hint == plain + owed.BILLING_SETTINGS_HINT and "open_settings" in hint
    _, other = owed.failure_outcome("error", "boom", settings=True)
    assert "open_settings" not in other            # only a billing failure


# A consult refused for credit, as the error OpenClaw hands back carries it (synthetic).
CREDIT_402 = ('LLM request failed: 402 {"error": {"message": "This request would exceed '
              'your available credits given your current in-flight requests", "code": 402}}')


def test_a_failure_for_credit_says_the_account_ran_out():
    """The provider's words for an account with nothing left (a 402 body, or "Insufficient
    credits" alone): the outcome says the account has run out of credit -- the plain
    cause the spoken line for a failed answer gives -- with the settings hint where the
    tool is. A bare 402 keeps the billing statement; neither is "billing" by chance."""
    for detail in (CREDIT_402, "Insufficient credits"):
        _, plain = owed.failure_outcome("error", detail)
        _, hint = owed.failure_outcome("error", detail, settings=True)
        assert "run out of credit" in plain and "billing" not in plain, plain
        assert hint == plain + owed.BILLING_SETTINGS_HINT, hint
    _, bare = owed.failure_outcome("error", "HTTP 402 Payment Required")
    assert "billing" in bare and "run out of credit" not in bare
    _, limited = owed.failure_outcome("error", "403 Key limit exceeded (total limit)")
    assert "credit" not in limited and "billing" not in limited, limited


def test_a_failure_has_no_terms_its_tellings_are_judged():
    """#380: no word list says what a failure's telling is -- the four English words of
    formal audit C1 matched no telling in Spanish or Italian. Every kind's record has no
    terms; the failure judge reads the reply (Owed._failed)."""
    for kind, detail in (("timeout", ""), ("empty", ""), ("error", "boom"),
                         ("error", "HTTP 402"), ("error", CREDIT_402), ("unknown", "")):
        status, outcome = owed.failure_outcome(kind, detail, settings=True)
        assert Record.make("k", CAL_REQ, outcome, failure=status).terms == frozenset()


BILLING_REPLY = "I couldn't do that because of a billing problem. Want me to open your settings?"


# =============================================================== the note


def test_a_caller_turn_carries_the_measured_note_before_the_last_caller_message():
    rec = hn_record()
    msgs = tool_round() + [
        {"role": "assistant", "content": LEAD_IN},
        {"role": "user", "content": "Oh, wow, I just saw something cool. Hold on."},
        {"role": "assistant", "content": "No rush—just let me know when you're ready."},
        {"role": "user", "content": "I'm ready."}]
    before = [dict(m) for m in msgs]
    out = render(msgs, [rec], "caller")
    assert msgs == before, "render modified the context"
    assert out[-1] == msgs[-1] and out[-2]["content"] == measured_note(), out[-2]["content"]
    assert len(out) == len(msgs) + 1


def test_a_partial_hearing_is_quoted():
    rec = hn_record(heard_quote="It's the Tesla")
    note = render([{"role": "user", "content": "I'm ready."}], [rec], "caller")[0]["content"]
    assert note == measured_note(
        status="They heard only \"It's the Tesla\" before they spoke, which is not the "
               "whole answer."), note


def test_the_note_never_goes_before_a_notice_or_a_wake_cue():
    rec = hn_record()
    msgs = [{"role": "user", "content": "what's the weather?"},
            {"role": "assistant", "content": "Sunny."},
            {"role": "user", "content": f"{SYSTEM_NOTICE_TAG}\nReact now ..."},
            {"role": "user", "content": "(The call/session just connected. Greet me warmly "
                                        "in one short sentence.)"},
            {"role": "user", "content": "[app event, not spoken by the user] \"tap\""}]
    out = render(msgs, [rec], "caller")
    at = next(i for i, m in enumerate(out) if m["content"].startswith(SYSTEM_NOTICE_TAG + "\nResults"))
    assert out[at + 1]["content"] == "what's the weather?", out


def test_the_greeting_and_resume_cues_are_not_caller_words():
    from teaport_brain.agent_session import AgentSession
    from teaport_brain.client_notes import _TAG
    for cue in (AgentSession._GREETING, AgentSession._RESUME_GREETING, f"{_TAG} \"x\"",
                f"{SYSTEM_NOTICE_TAG}\nx"):
        assert not owed.is_caller_message({"role": "user", "content": cue}), cue
    assert owed.is_caller_message({"role": "user", "content": "I'm ready."})


def test_a_run_renders_at_the_tail_with_the_run_line_first():
    out = render(tool_round(), [hn_record()], "run")
    assert out[-1]["content"] == measured_note(run=MEASURED_FIRST, run_first=True)


def test_the_reoffer_line_goes_where_it_was_measured():
    """Round 4 and 5 appended it (spec_round4.note_with(run=RE_S)): 18-20/20."""
    out = render(tool_round(), [hn_record()], "reoffer")
    assert out[-1]["content"] == measured_note(run=MEASURED_REOFFER)


def test_the_reoffer_says_not_heard_whatever_was_quoted():
    """The confirmation round (RESULTS-confirm): after "hold on" the re-offer stayed
    silent 9/40 with the lead-in quoted, 18/40 with round 5's "They have NOT heard this
    yet.". A caller's turn keeps the quote (round 4 S3, 20/20)."""
    rec = hn_record(heard_quote=LEAD_IN)
    out = render(tool_round(), [rec], "reoffer")
    assert out[-1]["content"] == measured_note(run=MEASURED_REOFFER), out[-1]["content"]
    caller = render([{"role": "user", "content": "I'm ready."}], [rec], "caller")[0]["content"]
    assert f"They heard only \"{LEAD_IN}\"" in caller


def test_no_records_no_note():
    msgs = tool_round()
    assert render(msgs, [], "caller") == msgs and render(msgs, [], "run") == msgs


def test_several_records_are_numbered_oldest_first():
    a, b = hn_record(), Record.make("k2", TOP5_REQ, clean_outcome(TOP5_RAW))
    note = render([{"role": "user", "content": "hi"}], [a, b], "caller")[0]["content"]
    assert note.index(f"1. They asked: \"{HN_REQ}\"") < note.index(f"2. They asked: \"{TOP5_REQ}\"")


# =============================================================== the book

class FakeGate:
    def __init__(self, pending=False):
        self.caller_request_pending = pending
        self.asked = []
        self.quiet = 0.0

    def ask(self, keys, purpose, context):
        self.asked.append((list(keys), purpose))

    def quiet_for(self):
        return self.quiet

    def release_claim(self):
        pass


def book(pending=False, msgs=None, **kw):
    ctx = LLMContext(msgs if msgs is not None else tool_round())
    gate = FakeGate(pending)
    return Owed(ctx, gate=gate, **kw), ctx, gate


class FakeJudge:
    """The cut judge (Owed.judge), scripted: a verdict (True HEARD, False OWED, None),
    or an exception; held until `release` is set, when given."""

    def __init__(self, verdict=True, error=None, release=None):
        self.verdict, self.error, self.release = verdict, error, release
        self.calls = []

    async def __call__(self, question, heard, rest):
        self.calls.append((question, heard, rest))
        if self.release is not None:
            await self.release.wait()
        if self.error is not None:
            raise self.error
        return self.verdict


class FakeGist(FakeJudge):
    """The gist judge (Owed.gist), scripted as FakeJudge: called with (question,
    outcome, heard)."""

    async def __call__(self, question, outcome, heard):
        return await super().__call__(question, outcome, heard)


async def judged(b):
    """Until every verdict the book is waiting for has landed."""
    while b._judging:
        await asyncio.gather(*list(b._judging), return_exceptions=True)


def cut(b, reply, heard, text):
    """`reply` cut after `heard`, its stream ended: the settle feed, rest and all."""
    b.settle(reply, heard, cut=True, audio=True, text=text, rest=_unheard(text, heard))


def noted_reply(b, purpose, keys=("call-hn",)):
    r = Reply(purpose, keys if purpose in owed.RUNS else ())
    b.noted(r, keys)
    return r


async def test_landing_rewrites_the_placeholder_once_and_asks_the_run():
    b, ctx, gate = book()
    b.land(HN_REQ, HN_RAW, "call-hn")
    tool = ctx.get_messages()[-1]
    assert json.loads(tool["content"]) == {"status": "complete", "answer": HN_CLEAN}
    assert b.record("call-hn").state == OWED and gate.asked == [(["call-hn"], "run")]


def _tool_content(ctx, key="call-hn"):
    return next(m["content"] for m in ctx.get_messages()
                if m.get("role") == "tool" and m.get("tool_call_id") == key)


def _the_call_comes_in(ctx, content):
    """What the assistant aggregator writes for the consult's call: the call and pipecat's
    IN_PROGRESS at its FunctionCallInProgressFrame (`content` "IN_PROGRESS"), or the
    placeholder over it at its FunctionCallResultFrame."""
    msgs = ctx.get_messages()
    tool = next((m for m in msgs if m.get("role") == "tool"), None)
    if tool is None:
        ctx.add_messages(tool_round()[2:])
        tool = ctx.get_messages()[-1]
    tool["content"] = content


PLACEHOLDER = json.dumps({"status": "working_in_background"})


async def test_a_landing_before_its_placeholder_replaces_it_when_it_comes_in():
    """#386 (Owed.tla Place, ow_rewriteOnce): a consult that fails within milliseconds
    lands before the aggregator has taken its call. The landing is held: written over
    IN_PROGRESS and held on (the placeholder's result frame writes over that), and once
    the placeholder is in (its on_context_updated: Owed.placed) it replaces it for good.
    The context ends up as after a slow landing."""
    b, ctx, gate = book(msgs=tool_round()[:2])          # the question; no call in it yet
    assert b.dispatch("call-hn", HN_REQ) is None
    rec = b.land(HN_REQ, None, "call-hn", failure="timeout")
    assert rec.state == OWED and gate.asked == [(["call-hn"], "run")]
    failed = {"status": "timeout", "error": rec.outcome}
    _the_call_comes_in(ctx, owed.IN_PROGRESS)
    b.place_landed()
    assert json.loads(_tool_content(ctx)) == failed, "not written over IN_PROGRESS"
    _the_call_comes_in(ctx, PLACEHOLDER)                 # the result frame, over it
    await b.placed()
    assert json.loads(_tool_content(ctx)) == failed, _tool_content(ctx)
    _the_call_comes_in(ctx, "something later")           # let go: nothing writes it again
    b.place_landed()
    assert _tool_content(ctx) == "something later"


async def test_a_render_places_a_landing_its_placeholder_came_after():
    """The run a landing asks can render before the placeholder's on_context_updated has
    run: the render places it first, so no request goes out with "nothing has come back
    yet" beside a note saying it failed."""
    b, ctx, _ = book(msgs=tool_round()[:2])
    b.dispatch("call-hn", HN_REQ)
    rec = b.land(HN_REQ, None, "call-hn", failure="timeout")
    _the_call_comes_in(ctx, PLACEHOLDER)
    view, keys = await b.view(ctx, owed.RUN, ("call-hn",))
    tool = next(m for m in view.get_messages() if m.get("role") == "tool")
    assert json.loads(tool["content"]) == {"status": "timeout", "error": rec.outcome}
    assert keys == ("call-hn",)


async def test_a_landing_after_its_placeholder_is_written_at_once():
    """The slow landing, as before: the placeholder is in, and the rewrite is final."""
    b, ctx, _ = book()
    b.dispatch("call-hn", HN_REQ)
    b.land(HN_REQ, HN_RAW, "call-hn")
    assert json.loads(_tool_content(ctx))["status"] == "complete"
    _the_call_comes_in(ctx, "something later")           # final: not held for anything
    await b.view(ctx, "caller")
    assert _tool_content(ctx) == "something later"


async def test_a_landing_with_a_caller_request_to_render_asks_no_run():
    """Owed.tla Land: their request carries the note; the re-offer is armed instead."""
    b, _, gate = book(pending=True)
    b.land(HN_REQ, HN_RAW, "call-hn")
    assert gate.asked == [] and b.record("call-hn").missed


def _failure_record(kind="timeout", key="call-hn", detail=""):
    status, outcome = owed.failure_outcome(kind, detail)
    return Record.make(key, HN_REQ, outcome, failure=status)


def test_a_failures_note_says_it_is_over_and_its_run_says_why():
    """#387 (test_owed_note_eval.py): a failure has no answer to lead with -- told to lead
    with one, the model said "No results are available", as if nothing existed. Its run
    says to tell that it couldn't be done and why, every note says under its result that
    it is over (not "still waiting", not "nothing was found"), and its re-offer has the
    failure's own line. An answer keeps the answer lines; a note with both kinds the
    answer's run line, the failure keeping its own line under its result."""
    fail, answer = _failure_record(), hn_record()
    run = owed.note_text([fail], owed.RUN)
    assert run.split("\n")[1] == owed.FAILURE_RUN_LINE, run
    assert owed.RUN_LINE not in run and owed.FAILED_LINE in run
    for purpose in ("caller", owed.REOFFER):
        assert owed.FAILED_LINE in owed.note_text([fail], purpose)
    assert owed.note_text([fail], owed.REOFFER).endswith(owed.FAILURE_REOFFER_LINE)
    plain = owed.note_text([answer], owed.RUN)
    assert plain.split("\n")[1] == owed.RUN_LINE and owed.FAILED_LINE not in plain
    assert owed.note_text([answer], owed.REOFFER).endswith(owed.REOFFER_LINE)
    both = owed.note_text([answer, fail], owed.RUN)
    assert both.split("\n")[1] == owed.RUN_LINE and both.count(owed.FAILED_LINE) == 1


def test_a_consult_that_never_reported_back_is_over_not_failed():
    """#398 review: a consult the session's end cut off lands "unknown" -- it may have been
    done (Owed.close_session) -- so its note says it is over and brought no answer
    (ENDED_LINE), never that it "did not get done", and its run and re-offer are the
    answer's lines, not the failure's "you couldn't do it"."""
    rec = _failure_record("unknown")
    for purpose in (owed.RUN, "caller", owed.REOFFER):
        note = owed.note_text([rec], purpose)
        assert owed.ENDED_LINE in note and owed.FAILED_LINE not in note, (purpose, note)
    assert owed.note_text([rec], owed.RUN).split("\n")[1] == owed.RUN_LINE
    # Its re-offer has neither an answer to give nor a failure to tell (#398 round 2).
    assert owed.note_text([rec], owed.REOFFER).endswith(owed.ENDED_REOFFER_LINE)
    assert owed.note_text([_failure_record("timeout", key="t"), rec],
                          owed.REOFFER).endswith(owed.ENDED_REOFFER_LINE)
    assert owed.note_text([hn_record(), rec], owed.REOFFER).endswith(owed.REOFFER_LINE)
    both = owed.note_text([_failure_record("timeout", key="t"), rec], owed.RUN)
    assert both.split("\n")[1] == owed.RUN_LINE and owed.FAILED_LINE in both


def test_a_failures_outcome_never_says_not_to_say_it_failed():
    """#387: the hedge for an action that may have gone through rode on every failure as
    "ask them to check rather than saying it failed", and lookups were told as "I don't
    have the results yet". It is the action's alone now, and failure_core still drops it
    (what the judges are shown, and the failure's terms)."""
    for kind, detail in (("timeout", ""), ("empty", ""), ("error", "boom"),
                         ("error", "HTTP 402: insufficient credits"), ("unknown", "")):
        _, outcome = owed.failure_outcome(kind, detail)
        assert "rather than saying it failed" not in outcome, outcome
        assert owed._ACTION_HEDGE in outcome
        core = owed.failure_core(outcome)
        assert "send, post or change" not in core and core.startswith("No answer:"), core


async def test_a_failure_lands_as_its_record():
    b, ctx, _ = book()
    b.land(HN_REQ, None, "call-hn", failure="error", detail="HTTP 402 Payment Required")
    tool = json.loads(ctx.get_messages()[-1]["content"])
    assert tool["status"] == "error" and "billing" in tool["error"]
    assert "open_settings" not in tool["error"]          # this book has no open_settings
    bs, ctxs, _ = book()
    bs.settings = True                                   # one that has (the room, Talk)
    bs.land(HN_REQ, None, "call-hn", failure="error", detail="HTTP 402 Payment Required")
    assert "open_settings" in json.loads(ctxs.get_messages()[-1]["content"])["error"]
    b2, ctx2, _ = book()
    b2.land(HN_REQ, None, "call-hn", failure="error", detail="req-140223 failed")
    assert "billing" not in json.loads(ctx2.get_messages()[-1]["content"])["error"]
    b3, ctx3, _ = book()
    b3.land(HN_REQ, "", "call-hn")
    assert json.loads(ctx3.get_messages()[-1]["content"])["status"] == "empty"


async def test_a_heard_reply_closes_and_an_unheard_one_does_not():
    b, _, _ = book()
    b.land(HN_REQ, HN_RAW, "call-hn")
    r = noted_reply(b, "caller")
    b.settle(r, LEAD_IN, cut=True, audio=True)
    rec = b.record("call-hn")
    assert rec.state == OWED and rec.heard_quote == LEAD_IN, "a cut lead-in is quoted"
    assert rec.missed, "an audible cut arms the re-offer"
    r2 = noted_reply(b, "caller")
    b.settle(r2, "Tesla Roadster is the top story on Hacker News right now.", cut=False, audio=True)
    assert not b.is_settled(), "the reply waits for its gist verdict"
    await judged(b)
    assert rec.state == CLOSED and b.is_settled()


async def test_only_a_reply_that_carried_the_note_counts():
    """A reply rendered before the answer landed names "Tesla" from the model's own
    knowledge: not evidence (redteam-gist #4)."""
    b, _, _ = book()
    b.land(HN_REQ, HN_RAW, "call-hn")
    b.settle(Reply("caller"), "Tesla Roadster, by shekhar101.", cut=False, audio=True)
    assert b.record("call-hn").state == OWED


async def test_a_failure_the_callers_turn_told_is_not_reoffered():
    """Fable's final review (Owed.tla ow_failure_runOnly): the consult fails while the
    caller is mid-turn, so no landing run; their turn tells it in full. Closed, and the
    lull has nothing to say."""
    b, _, gate = book(pending=True, reoffer_quiet_s=0.05, failure_judge=FakeFailureJudge())
    b.land(HN_REQ, None, "call-hn", failure="timeout")
    b.settle(noted_reply(b, "caller"), "Sorry, that Hacker News lookup ran out of time, so "
             "I don't have an answer.", cut=False, audio=True)
    await judged(b)
    assert b.record("call-hn").state == CLOSED
    gate.quiet = 1.0
    await asyncio.sleep(0.3)
    assert gate.asked == [], gate.asked


async def test_a_billing_failure_the_callers_turn_told_is_closed():
    """Formal audit C1: a 402 lands (settings offered) while the caller is mid-turn; their
    turn tells it in billing words that name nothing of the request. Closed, and the lull
    has nothing to say."""
    b, _, gate = book(pending=True, reoffer_quiet_s=0.05, settings=True,
                      failure_judge=FakeFailureJudge())
    b.land(CAL_REQ, None, "call-cal", failure="error", detail="HTTP 402 Payment Required")
    assert "open_settings" in b.record("call-cal").outcome
    b.settle(noted_reply(b, "caller", ("call-cal",)), BILLING_REPLY, cut=False, audio=True)
    await judged(b)
    assert b.record("call-cal").state == CLOSED
    gate.quiet = 1.0
    await asyncio.sleep(0.3)
    assert gate.asked == [], gate.asked


async def test_a_cut_billing_telling_counts_and_reads_a_dismissal():
    """Formal audit C1: the same telling cut, then a dismissal committed: the cut counts,
    the decline check is due, and the dismissal ends the record."""
    decline = FakeDecline(True)
    b, ctx, _ = book(pending=True, settings=True, judge=FakeJudge(False),
                     gist=FakeGist(True), decline=decline,
                     failure_judge=FakeFailureJudge(False))
    b.land(CAL_REQ, None, "call-cal", failure="error", detail="HTTP 402 Payment Required")
    heard = "I couldn't do that because of a billing"
    cut(b, noted_reply(b, "caller", ("call-cal",)), heard, BILLING_REPLY)
    await judged(b)
    rec = b.record("call-cal")
    assert rec.state == OWED and rec.cuts == 1 and b.decline_due(), (rec.state, rec.cuts)
    says(ctx, "Never mind, I'll sort it out later.")
    assert (await b.view(ctx, owed.COMMIT))[1] == ()
    assert rec.state == owed.DECLINED


async def test_a_run_that_ends_without_closing_arms_the_reoffer():
    """REOFFER = "anyMiss" (ow_asWritten_live): a run with no audio."""
    b, _, _ = book()
    b.land(HN_REQ, HN_RAW, "call-hn")
    b.settle(noted_reply(b, "run"), None, cut=False, audio=False)
    assert b.record("call-hn").state == OWED and b.record("call-hn").missed


async def test_the_lull_reoffers_once():
    """Owed.tla Lull, OneReoffer: once per record, however many cuts after."""
    b, _, gate = book(reoffer_quiet_s=0.05)
    b.land(HN_REQ, HN_RAW, "call-hn")
    gate.asked.clear()
    gate.quiet = 1.0
    b.caller_turn()
    await asyncio.sleep(0.4)
    assert gate.asked == [(["call-hn"], "reoffer")], gate.asked
    b.caller_turn()
    b.settle(noted_reply(b, "reoffer"), None, cut=False, audio=False)
    await asyncio.sleep(0.4)
    assert gate.asked == [(["call-hn"], "reoffer")], "a second re-offer"
    assert b.record("call-hn").reoffers == 1


async def test_the_lull_waits_for_quiet_and_for_the_settle():
    """ow_lagSettle: the lull reads the record only once every reply has settled."""
    b, _, gate = book(reoffer_quiet_s=0.05)
    b.land(HN_REQ, HN_RAW, "call-hn")
    gate.asked.clear()
    b.caller_turn()
    gate.quiet = 0.0
    await asyncio.sleep(0.3)
    assert gate.asked == [], "re-offered on a line that is not quiet"
    r = noted_reply(b, "caller")              # a telling, still to settle
    gate.quiet = 1.0
    await asyncio.sleep(0.3)
    assert gate.asked == [], "re-offered ahead of the settle"
    b.settle(r, "It's Tesla Roadster.", cut=False, audio=True)
    await asyncio.sleep(0.3)
    assert gate.asked == [] and b.record("call-hn").state == CLOSED


async def test_readers_wait_for_a_pending_settle():
    b, ctx, _ = book()
    b.land(HN_REQ, HN_RAW, "call-hn")
    r = noted_reply(b, "caller")
    view = asyncio.ensure_future(b.view(ctx, "caller"))
    await asyncio.sleep(0.05)
    assert not view.done(), "rendered ahead of the reply's settle"
    b.settle(r, "Tesla Roadster.", cut=False, audio=True)
    out, keys = await view
    assert out is ctx and keys == (), "a closed record still rendered"


async def test_a_reply_that_never_settles_holds_one_render_not_every_one():
    """Past the bound the readers go on without the replies still pending: one lost
    reply must not make every later render wait. One the ledger never saw (unclaimed:
    never played) is settled as heard nothing; one it has still settles at its end,
    and its evidence still counts (it errs owed, never closed)."""
    b, _, _ = book()
    b.land(HN_REQ, HN_RAW, "call-hn")
    seen, lost = noted_reply(b, "caller"), noted_reply(b, "caller")
    seen.claimed = True               # the ledger has it: its end is late
    await b.settled(timeout=0.05)
    assert lost.settled and not seen.settled and b.is_settled()
    assert b.record("call-hn").state == OWED
    t0 = asyncio.get_running_loop().time()
    await b.settled(timeout=2.0)
    assert asyncio.get_running_loop().time() - t0 < 0.05, "the next render waited again"
    b.settle(seen, "Tesla Roadster, by shekhar101.", cut=False, audio=True)
    await judged(b)
    assert b.record("call-hn").state == CLOSED, "the late settle's evidence was dropped"


async def test_a_run_for_a_heard_answer_renders_nothing():
    b, ctx, _ = book()
    b.land(HN_REQ, HN_RAW, "call-hn")
    b.record("call-hn").state = CLOSED
    assert await b.view(ctx, "run", ("call-hn",)) == (None, ())


async def test_the_reoffer_view_offers_stay_silent():
    from pipecat.adapters.schemas.tools_schema import ToolsSchema
    from pipecat.adapters.schemas.function_schema import FunctionSchema
    b, _, _ = book()
    ctx = LLMContext(tool_round(), tools=ToolsSchema(standard_tools=[FunctionSchema(
        name="get_current_time", description="t", properties={}, required=[])]))
    b.context = ctx
    b.land(HN_REQ, HN_RAW, "call-hn")
    view, _ = await b.view(ctx, "reoffer", ("call-hn",))
    names = [t.name for t in view.tools.standard_tools]
    assert names == ["get_current_time", "stay_silent"], names
    assert [t.name for t in ctx.tools.standard_tools] == ["get_current_time"], "context touched"
    view, _ = await b.view(ctx, "run", ("call-hn",))
    assert "stay_silent" not in [t.name for t in view.tools.standard_tools]


async def test_at_most_three_render_and_the_oldest_is_dropped_not_closed():
    msgs = sum((tool_round(f"k{i}", f"request {i}") for i in range(4)), [])
    b, ctx, _ = book(msgs=msgs)
    for i in range(4):
        b.land(f"request {i}", f"answer {i} Zanzibar{i} Quokka{i}", f"k{i}")
    assert b.record("k0").state == DROPPED, "evicted unheard is DROPPED (DESIGN v3 #10)"
    assert [r.key for r in b.owed()] == ["k1", "k2", "k3"]
    assert "answer 0" in ctx.get_messages()[3]["content"], "its tool result is kept"


async def test_the_session_end_turns_a_running_consults_placeholder_into_its_failure():
    b, ctx, gate = book(msgs=tool_round(placeholder=json.dumps(
        {"status": "working_in_background", "instruction": "will arrive later"})))
    assert b.dispatch("call-hn", HN_REQ) is None
    b.close_session()
    tool = json.loads(ctx.get_messages()[-1]["content"])
    assert tool["status"] == "unknown" and "report back" in tool["error"], tool
    assert b.record("call-hn").state == OWED and gate.asked == [], "asked a run of a dead session"
    b.close_session()   # idempotent
    assert len(b.owed()) == 1


async def test_a_duplicate_dispatch_is_answered_by_the_original():
    msgs = tool_round("a") + tool_round("b")
    b, ctx, _ = book(msgs=msgs)
    assert b.dispatch("a", HN_REQ) is None
    assert b.dispatch("b", HN_REQ) == "a", "a duplicate was dispatched as a consult"
    b.land(HN_REQ, HN_RAW, "a")
    assert json.loads(ctx.get_messages()[3]["content"])["status"] == "complete"
    assert json.loads(ctx.get_messages()[7]["content"])["status"] == "duplicate"
    assert [r.key for r in b.owed()] == ["a"]


async def test_a_consult_openclaw_cancelled_is_owed_nothing():
    """#230: the relay's run control cancels the run when the caller calls it off, and
    says so itself. The cancellation is no "empty" answer to tell later: its placeholder
    says what happened, no record is made, and no run or re-offer is asked."""
    msgs = tool_round("a") + tool_round("b")
    b, ctx, gate = book(msgs=msgs)
    assert b.dispatch("a", HN_REQ) is None and b.dispatch("b", HN_REQ) == "a"
    assert b.land(HN_REQ, None, "a", failure="cancelled",
                  detail="Cancelled the active OpenClaw run.") is None
    tool = json.loads(ctx.get_messages()[3]["content"])
    assert tool == {"status": "cancelled", "note": owed.CANCELLED_NOTE}, tool
    assert json.loads(ctx.get_messages()[7]["content"])["status"] == "duplicate"
    assert b.owed() == [] and b.record("a") is None and gate.asked == []
    assert b._running == {}, "a cancelled consult is no longer running"
    b.close_session()
    assert b.owed() == [], "the session's end made a failure of a consult already cancelled"
    assert render(ctx.get_messages(), b.owed(), "caller") == ctx.get_messages()


async def test_cancelled_since_sees_a_cancel_before_or_within_the_grace():
    """#450: a consult's empty result asks whether OpenClaw cancelled a run in the session
    since it began. Both orders were seen live: the sibling's empty lands first (the
    cancel arrives inside the grace) or after (the cancel is already recorded)."""
    import time
    msgs = tool_round("a") + tool_round("b")
    b, _, _ = book(msgs=msgs)
    began = time.monotonic()
    assert await b.cancelled_since(began, grace=0.05) is False, "no cancel, no grace hit"
    b.dispatch("a", HN_REQ)

    async def cancel_soon():
        await asyncio.sleep(0.05)
        b.land(HN_REQ, None, "a", failure="cancelled", detail="Cancelled the active OpenClaw run.")

    t = asyncio.create_task(cancel_soon())
    assert await b.cancelled_since(began, grace=1.0) is True, "a cancel within the grace"
    await t
    assert await b.cancelled_since(began, grace=1.0) is True, "a cancel already recorded"
    later = time.monotonic()
    assert await b.cancelled_since(later, grace=0.05) is False, \
        "a cancel from before this consult began is not its sibling"
    await asyncio.sleep(0.1)
    assert await b.cancelled_since(began, grace=0.05) is False, \
        "a cancel further off than the grace is another request's"
    assert b.owed() == []


async def test_only_a_cancel_openclaw_reported_counts_for_cancelled_since():
    """An empty the brain read as a cancel's sibling lands cancelled, but is no cancel of
    OpenClaw's: another consult's genuine empty is not suppressed beside it."""
    import time
    msgs = tool_round("a") + tool_round("b")
    b, _, _ = book(msgs=msgs)
    began = time.monotonic()
    b.dispatch("a", HN_REQ)
    b.land(HN_REQ, None, "a", failure="cancelled", detail="sibling", by_openclaw=False)
    assert await b.cancelled_since(began, grace=0.05) is False
    assert b.owed() == []


async def test_a_settling_empty_is_no_dispatch_target_and_closes_with_the_session():
    """While an empty waits out the grace (settle_empty) its run is over: the same words
    asked again start a new consult, as they did when an empty landed at once -- not a
    duplicate the sibling's cancel would close too. The session's end closes a settling
    one as what it is."""
    import time
    b, _, _ = book(msgs=tool_round("a") + tool_round("b") + tool_round("c")
                   + tool_round("d"))
    b.dispatch("a", HN_REQ)
    b.dispatch("c", "something else")
    began = time.monotonic()
    waiting = asyncio.create_task(b.settle_empty(HN_REQ, "a", began, grace=5.0))
    await asyncio.sleep(0)
    assert b.dispatch("b", HN_REQ) is None, "a finished run is no fold target"
    b.land("something else", None, "c", failure="cancelled", detail="Cancelled.")
    assert await waiting is True, "the cancel's sibling, re-ask or not"
    b.close_session()
    owed = {r.key: r.failure for r in b.owed()}
    assert "a" not in owed and owed.get("b") == "unknown", owed

    b, _, _ = book(msgs=tool_round("a"))
    b.dispatch("a", HN_REQ)
    waiting = asyncio.create_task(b.settle_empty(HN_REQ, "a", time.monotonic(), grace=5.0))
    await asyncio.sleep(0)
    b.close_session()
    assert await waiting is None, "the close landed it during its grace"
    owed = {r.key: r.failure for r in b.owed()}
    assert owed == {"a": "empty"}, f"it came back empty, not 'didn't report back': {owed}"
    assert await b.settle_empty(HN_REQ, "a", began) is False, "a closed book waits for nothing"
    assert not b._settling


async def test_a_settling_sibling_of_a_cancel_closes_as_cancelled():
    """The session ends while an empty waits, after OpenClaw's cancel beside it: the close
    lands it cancelled, so the room's sleep does not carry the #450 re-offer forward."""
    import time
    b2, _, _ = book(msgs=tool_round("a") + tool_round("c"))
    b2.dispatch("a", HN_REQ)
    b2.dispatch("c", "something else")
    began = time.monotonic()
    waiting = asyncio.create_task(b2.settle_empty(HN_REQ, "a", began, grace=5.0))
    await asyncio.sleep(0)
    b2.land("something else", None, "c", failure="cancelled", detail="Cancelled.")
    assert await waiting is True
    b2.close_session()
    assert "a" not in {r.key for r in b2.owed()}


async def test_a_cancel_burst_does_not_hide_one_inside_the_window():
    """The relay cancels every open consult at once: a later cancel past the window does
    not hide the one inside it."""
    import time
    b, _, _ = book(msgs=tool_round("a") + tool_round("c"))
    b.dispatch("a", HN_REQ)
    b.dispatch("c", "something else")
    b.land("something else", None, "c", failure="cancelled", detail="Cancelled.")
    first = b._cancel_times[-1]
    await asyncio.sleep(0.01)
    for k in range(5):                           # the rest of the burst, after it
        b.dispatch(f"x{k}", f"more {k}")
        b.land(f"more {k}", None, f"x{k}", failure="cancelled", detail="Cancelled.")
    for _ in range(40):
        b.note_cancel()                          # a burst far past any count
    assert b._cancel_times[-1] > first
    assert b._cancel_in(first, first), "the first cancel is still known after the burst"


async def test_settle_empty_says_none_when_the_session_closed_it():
    """None: close_session landed it, during the grace or before the empty came, so the
    caller lands nothing more."""
    import time
    b, _, _ = book(msgs=tool_round("a") + tool_round("c"))
    b.dispatch("a", HN_REQ)
    b.dispatch("c", "something else")
    waiting = asyncio.create_task(b.settle_empty(HN_REQ, "a", time.monotonic(), grace=5.0))
    await asyncio.sleep(0)
    b.close_session()
    assert await waiting is None
    assert await b.settle_empty(HN_REQ, "a", time.monotonic()) is False


async def test_teardown_cancelling_a_settle_first_still_lands_it_as_what_it_is():
    """Production teardown order: end_with_session cancels the consult's task, THEN
    close_session runs. The settling empty still lands as a cancel's sibling (or
    empty) -- not "didn't report back" -- and a re-ask during its grace does not lose it."""
    import time
    b, _, _ = book(msgs=tool_round("a") + tool_round("b") + tool_round("c"))
    b.dispatch("a", HN_REQ)
    b.dispatch("c", "something else")
    waiting = asyncio.create_task(b.settle_empty(HN_REQ, "a", time.monotonic(), grace=5.0))
    await asyncio.sleep(0)
    assert b.dispatch("b", HN_REQ) is None        # the re-ask: a leaves _running
    b.land("something else", None, "c", failure="cancelled", detail="Cancelled.")
    waiting.cancel()
    try:
        await waiting
    except asyncio.CancelledError:
        pass
    b.close_session()
    owed = {r.key: r.failure for r in b.owed()}
    assert "a" not in owed and owed.get("b") == "unknown", owed
    assert not b._settling and not b._running

    b, _, _ = book(msgs=tool_round("a") + tool_round("c"))
    b.dispatch("a", HN_REQ)
    b.dispatch("c", "something else")
    waiting = asyncio.create_task(b.settle_empty(HN_REQ, "a", time.monotonic(), grace=5.0))
    await asyncio.sleep(0)
    waiting.cancel()
    try:
        await waiting
    except asyncio.CancelledError:
        pass
    b.close_session()
    owed = {r.key: r.failure for r in b.owed()}
    assert owed == {"a": "empty", "c": "unknown"}, owed


async def test_settle_empty_on_a_closed_book_lands_as_before():
    """close_session landed the running consult "unknown"; its empty arriving after is
    landed over it, as before this PR (it did report back)."""
    import time
    b, _, _ = book(msgs=tool_round("a"))
    b.dispatch("a", HN_REQ)
    b.close_session()
    assert await b.settle_empty(HN_REQ, "a", time.monotonic()) is False


async def test_a_re_ask_during_the_grace_runs_and_the_empty_lands_as_it_is():
    """The same words asked again while an empty waits out its grace: the re-ask runs as
    a consult of its own, and the settling one lands as the empty it was -- as main does
    when an empty lands at once."""
    import time
    b, _, _ = book(msgs=tool_round("a") + tool_round("b"))
    b.dispatch("a", HN_REQ)
    waiting = asyncio.create_task(b.settle_empty(HN_REQ, "a", time.monotonic(), grace=0.05))
    await asyncio.sleep(0)
    assert b.dispatch("b", HN_REQ) is None
    assert await waiting is False
    b.land(HN_REQ, None, "a", failure="empty")
    assert b.record("a").failure == "empty"


async def test_a_lone_empty_waits_for_the_run_controls_word_of_a_cancel():
    """One consult open, and "cancel that": its aborted run can return its empty final
    before any "cancelled" (OpenClaw runConsult), so none comes. The run control's
    status reaches note_cancel just after, and the empty is the cancel's."""
    import time
    b, _, _ = book(msgs=tool_round("a"))
    b.dispatch("a", HN_REQ)
    began = time.monotonic()

    async def word_soon():
        await asyncio.sleep(0.05)
        b.note_cancel()

    t = asyncio.create_task(word_soon())
    assert await b.settle_empty(HN_REQ, "a", began, grace=1.0) is True
    await t


async def test_a_cancel_landing_as_the_grace_runs_out_still_counts():
    """The wait times out, and a cancel inside the window lands before the waiter runs:
    it is read the same as close_session and dispatch would read it."""
    import time
    b, _, _ = book(msgs=tool_round("a"))
    b.dispatch("a", HN_REQ)
    began = time.monotonic()

    class Late:
        """A cancel time lands inside the window with no wake-up, as the wait runs out."""
        async def wait(self):
            b._cancel_times.append(time.monotonic())
            await asyncio.sleep(10)

    b._cancel_seen = Late()
    assert await b.cancelled_since(began, grace=0.05) is True


async def test_close_session_wakes_a_cancelled_since_waiting():
    """The session's end does not leave an empty sleeping out its grace."""
    import time
    b, _, _ = book(msgs=tool_round("a"))
    began = time.monotonic()

    async def close_soon():
        await asyncio.sleep(0.05)
        b.close_session()

    t = asyncio.create_task(close_soon())
    t0 = time.monotonic()
    assert await b.cancelled_since(began, grace=5.0) is False
    assert time.monotonic() - t0 < 1.0, "woken by the close, not the grace"
    assert b._closed
    await t

# =============================================================== a sync tool's answer (#204)

TOY = ("There's a Toy Joy store at five-five-zero-one Burnet Road in Austin. Toy Joy at "
       "five-five-zero-one Burnet Road, Austin, Texas.")
T_REQ = "Can you look if there are any toy stores on Burnett Road in Austin, Texas?"
# What web_search returned (the shape tools._web_search hands the model).
T_RESULT = json.dumps({"results": [
    {"title": "Toy Joy - Austin's Coolest Toy Store", "url": "https://toyjoy.com/",
     "snippet": "Toy Joy, 5501 Burnet Rd, Austin, TX 78756. Open daily 10am-9pm."}]})
# The 2026-10-18 17:25 weather search (ctx-172557, box journal), cut to its first result:
# titles and snippets, the untrusted-content wrapper -- and no forecast values at all.
W_REQ = "Hey, can you check what the weather is going to be in Austin tomorrow?"
W_RESULT = json.dumps({"results": [
    {"title": "Tomorrow's Weather in Austin - Hourly Forecast and Conditions",
     "snippet": "Get the latest hourly weather updates for Austin tomorrow. Detailed forecast "
                "including temperature, wind, rain, snow, and UV index. Stay informed about "
                "tomorrow's weather conditions in Austin.",
     "site": "\n<<<EXTERNAL_UNTRUSTED_CONTENT id=\"ec645b64e3d7bc48\">>>\nSource: Web Search\n"
             "---\nwww.easeweather.com\n<<<END_EXTERNAL_UNTRUSTED_CONTENT id=\"ec645b64e3d7bc48\">>>"}]})
W_TOLD = ("Tomorrow in Austin looks warm, with a high around seventy-two and a low near "
          "fifty-five.")
ANSWERS = frozenset({"web_search", "web_fetch", "get_current_time"})


def round_msgs(request=T_REQ, result=T_RESULT, cid="call-ws", tool="web_search", text=None):
    """The context of a sync tool round: the words that asked, the call (after a line,
    with `text`), its result."""
    return [{"role": "user", "content": request},
            {"role": "assistant", "content": text, "tool_calls": [
                {"id": cid, "type": "function", "function": {"name": tool, "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": cid, "content": result}]


def sync_book(**kw):
    return book(msgs=[], answer_tools=ANSWERS, **kw)


def answer_reply(b, msgs, kind=owed.POST):
    """A reply rendered from `msgs`, as the LLM service registers it at its render."""
    r = Reply(kind)
    b.noted(r, (), msgs)
    return r


async def test_a_sync_answer_cut_before_it_was_heard_is_owed():
    """OwedAnswers.tla (call 3, 2026-10-18 17:27): cut at "There's a Toy Joy store at" by
    "Hold on, hold on.". The whole text is owed to the caller's words, keyed by the
    round's call id, the cut quoted, no run asked, the re-offer armed."""
    b, _, gate = sync_book(reoffer_quiet_s=0.05)
    r = answer_reply(b, round_msgs())
    assert r.fresh == ("call-ws",)
    assert not b.is_settled(), "the next render would not wait for the cut's record"
    b.settle(r, "There's a Toy Joy store at", cut=True, audio=True, text=TOY)
    rec = b.record("call-ws")
    assert rec is not None and rec.state == OWED and rec.outcome == clean_outcome(TOY)
    assert rec.ids == ("call-ws",) and rec.request == T_REQ
    assert rec.heard_quote == "There's a Toy Joy store at" and rec.missed
    note = render([{"role": "user", "content": "Hold on, hold on."}], b.owed(), "caller")
    assert f"They asked: \"{T_REQ}\"" in note[0]["content"] and note[1]["content"] == "Hold on, hold on."
    gate.quiet = 1.0
    await asyncio.sleep(0.3)
    assert gate.asked == [(["call-ws"], "reoffer")], "no landing run, one re-offer"


async def test_a_cut_sync_answers_owed_line_holds_no_caller_words_with_logging_off():
    """#562: with TEAPORT_LOG_CONVERSATIONS off the OWED line of a cut sync answer carries
    the sizes of the caller's words and of what was heard, never the words."""
    from loguru import logger
    from teaport_brain import conversation_log
    asked = ("Could you check whether the Quillmere ferry is still running past the old "
             "lighthouse tonight?")
    told = "The Quillmere ferry runs past the lighthouse until nine tonight."
    heard = "The Quillmere ferry runs"
    old, conversation_log.LOG_WORDS = conversation_log.LOG_WORDS, False
    lines = []
    sink = logger.add(lambda m: lines.append(m.record["message"]), level="INFO")
    try:
        b, _, _ = sync_book()
        b.settle(answer_reply(b, round_msgs(asked, cid="call-qf")), heard, cut=True,
                 audio=True, text=told)
    finally:
        logger.remove(sink)
        conversation_log.LOG_WORDS = old
    assert b.record("call-qf") is not None
    line = [x for x in lines if x.startswith("OWED: call-qf") and "sync answer" in x]
    assert len(line) == 1, lines
    assert len(asked) > 60, "longer than the line's cut, so the cut is what is sized"
    assert f"<{len(asked[-60:])} chars>" in line[0] and f"<{len(heard)} chars>" in line[0], line
    for x in lines:
        assert "Quillmere" not in x and "lighthouse" not in x, x


async def test_a_round_started_by_words_that_ask_nothing_is_judged_on_the_question():
    """2026-10-24 01:21: a question, an offer to look it up, and a reply that asks nothing
    of its own ("Yeah, please go check.") started the web_search round; the telling was
    cut at its first words. Judged on that reply alone, a question that asks nothing,
    the cut was HEARD and the answer lost. The judges are shown the caller's words back
    to the turn that asked something; the record is owed to them."""
    told = ("The Lumen speech model is published by the Fernway Labs team on its model "
            "hub.")
    asked = "Who's the company behind the Lumen speech model?"
    msgs = ([{"role": "user", "content": asked},
             {"role": "assistant", "content": "I can look that up for you."}]
            + round_msgs("Yeah, please go check.", cid="call-lu"))
    judge = FakeJudge(False)
    b, _, _ = sync_book(judge=judge)
    cut(b, answer_reply(b, msgs), "The Lumen speech", told)
    await judged(b)
    assert len(judge.calls) == 1 and asked in judge.calls[0][0], judge.calls
    assert judge.calls[0][2].startswith("model is published"), judge.calls
    rec = b.record("call-lu")
    assert rec is not None and rec.state == OWED and asked in rec.asked
    # Words of their own are the question alone; a notice before them is nobody's.
    assert owed._question(round_msgs(T_REQ), 2) == T_REQ
    notice = [{"role": "user", "content": SYSTEM_NOTICE_TAG + " something"}]
    assert owed._question(notice + round_msgs("Sure.")[1:], 2) == ""


def test_a_short_follow_up_reads_back_to_the_turn_before_it():
    """A short follow-up with a word of its own ("Check the archives.", 2026-10-24 02:03)
    asks nothing alone: a turn of four words or fewer reads back to the turn before it
    (at most three turns)."""
    first = "I want to find out where she works these days."
    msgs = ([{"role": "user", "content": first},
             {"role": "assistant", "content": "I couldn't find more."}]
            + round_msgs("Check the archives.", cid="c"))
    question = owed._question(msgs, len(msgs) - 1)
    assert first in question and "Check the archives." in question, question
    one = round_msgs("Who were the original founders of Orchid Labs?")
    assert owed._question(one, 2) == "Who were the original founders of Orchid Labs?"
    many = ([{"role": "user", "content": w} for w in ("A.", "Go on.", "Sure.", "Fine.")]
            + round_msgs("Yes."))
    question = owed._question(many, len(many) - 1)
    assert "A." not in question and all(w in question for w in ("Go on.", "Fine.", "Yes."))


def test_the_question_reads_back_to_the_turn_about_the_result():
    """2026-10-24 03:02: a consult asked on a follow-up like "are you sure about that?"
    was judged on those words alone -- a term of their own, five words -- and every
    telling of it was OWED. The question reads back to the turn that shares a term with the result or the
    lookup, whatever the words in between."""
    turns = ["Are you sure about that?", "Make up your mind.",
             "So it's not Dana Whitlock running it?", "Who runs the Fernway museum?"]
    about = owed.terms_of("The Fernway museum's director is Priya Okafor; Dana Whitlock "
                          "left in March.", "")
    question = owed._question_of(turns, about)
    assert question.startswith("So it's not Dana Whitlock") and "sure about that" in question
    assert "Who runs" not in question, question
    assert owed._question_of(None, about) == "" and owed._question_of([], about) == ""


async def test_the_answers_first_reply_settles_it_by_its_position():
    """The second review's finding 1 (repro_fresh_rule (a)): the 10-18 weather search held
    no forecast values, so no reading of the reply against it could find the telling.
    By position, whatever its words: the paraphrase, a one-term telling, a clarifying
    question -- each, cut, is the record."""
    for text in (W_TOLD, "It'll be sunny.", "Which Austin -- Texas or Minnesota?"):
        b, _, _ = sync_book()
        r = answer_reply(b, round_msgs(W_REQ, W_RESULT))
        b.settle(r, text.split()[0], cut=True, audio=True, text=text)
        assert [(x.outcome, x.request) for x in b.owed()] == [(text, W_REQ)], text


async def test_a_told_answer_is_settled_and_a_later_reply_carries_nothing():
    """The second review's finding 2 (repro_fresh_rule (b)): heard in full, the answer is
    settled in the book, and a later unrelated reply, cut, is no record of it."""
    b, _, _ = sync_book()
    msgs = round_msgs(W_REQ, W_RESULT)
    b.settle(answer_reply(b, msgs), W_TOLD, cut=False, audio=True, text=W_TOLD)
    later = msgs + [{"role": "assistant", "content": W_TOLD},
                    {"role": "user", "content": "Thanks. Unrelated: can you set a timer later?"}]
    c = answer_reply(b, later, owed.COMMIT)
    assert c.fresh == () and b.is_settled()
    b.settle(c, "Sure, I can", cut=True, audio=True,
             text="Sure, I can do that from the search page content once you're ready.")
    assert b.owed() == []


def test_a_render_files_every_result_it_has_not_seen_wherever_it_lies():
    """A result is new to the book until a render files it, wherever pipecat put the
    line before its call (the third review: that line's message can land after the
    tool-call message). A dict lookup per message, nothing tokenised (the second review's
    per-render cost). A conversation continued after the room's sleep files its old
    results as history."""
    msgs = round_msgs(W_REQ, W_RESULT) + [{"role": "assistant", "content": W_TOLD}]
    late_line = [{"role": "user", "content": "What time is it?"},
                 {"role": "assistant", "content": None, "tool_calls": [
                     {"id": "t", "type": "function",
                      "function": {"name": "get_current_time", "arguments": "{}"}}]},
                 {"role": "tool", "tool_call_id": "t", "content": '{"local_time": "3:45 PM"}'},
                 {"role": "assistant", "content": "Let me double-check that for you."}]
    assert owed.new_results(msgs + late_line, {"call-ws": None}) == [
        ("t", "get_current_time", "What time is it?", f"{W_REQ} … What time is it?")]
    b, ctx, _ = book(msgs=msgs, answer_tools=ANSWERS)
    b.restore([])
    assert answer_reply(b, msgs + [{"role": "user", "content": "Hi again."}], owed.COMMIT).fresh == ()


async def test_a_sync_answer_cut_after_it_was_heard_makes_no_record():
    """The judge's HEARD: the rest held nothing the caller needed. Its question is the
    caller's words, its heard the pts prefix, its rest the words after it."""
    judge = FakeJudge(True)
    b, _, _ = sync_book(judge=judge)
    heard = "There's a Toy Joy store at five-five-zero-one Burnet Road"
    cut(b, answer_reply(b, round_msgs()), heard, TOY)
    await judged(b)
    assert judge.calls == [(T_REQ, heard, TOY[len(heard):].strip())], judge.calls
    assert b.owed() == [], "a cut after the answer was heard made a record"
    assert answer_reply(b, round_msgs()).fresh == (), "an answer heard by the cut stayed open"


async def test_the_amazon_cut_before_the_price_stays_owed():
    """2026-10-19 23:56:08 (box journal): "Amazon lists the Orin Nano developer kit at two
    hundred" -- the lexical rule on the heard prefix called it heard ("Orin", "developer",
    "kit"; the caller's "Oren" left "orin" a term), and the price, 249, was never told.
    Judged: OWED, the record (formal/Owed.tla prefixLexical)."""
    amazon = "Can you look up the price of an NVIDIA Jetson Oren Nano on Amazon?"
    told = ("Amazon lists the Orin Nano developer kit at two hundred forty-nine dollars, "
            "matching the official MSRP.")
    heard = "Amazon lists the Orin Nano developer kit at two hundred"
    judge = FakeJudge(False)
    b, _, _ = sync_book(judge=judge)
    cut(b, answer_reply(b, round_msgs(amazon)), heard, told)
    await judged(b)
    assert [r.outcome for r in b.owed()] == [told]
    assert judge.calls[0][2].startswith("forty-nine dollars")


async def test_a_verdict_still_to_come_at_the_sessions_end_errs_owed():
    """The fourth review's J-a: the session ends (the room's sleep: close_session, then
    the snapshot) while a sync cut's verdict is in flight. It applies as no verdict at
    once -- the cut answer is owed, its reply settled -- so the snapshot carries it."""
    b, _, _ = sync_book(judge=FakeJudge(False, release=asyncio.Event()))
    p = answer_reply(b, round_msgs())
    cut(b, p, "There's a", TOY)
    await asyncio.sleep(0.05)
    assert not b.is_settled() and b.owed() == []
    b.close_session()
    assert [d["key"] for d in b.snapshot()] == ["call-ws"]
    assert b.is_settled() and not b._judging
    await asyncio.sleep(0.05)
    assert [r.key for r in b.owed()] == ["call-ws"], "applied twice, or lost"


# =============================================================== a held stop (Owed.tla Hold)


async def test_a_held_stop_disarms_the_reoffer_until_their_next_turn():
    """barge_pause.py A BARE STOP -> Owed.caller_held: "Okay, wait." asks nothing, so no
    request carries the note, and the re-offer its turn armed is disarmed -- they asked
    the box to wait. The record stays owed (OwedResolvesOrWaits); their next turn arms
    the re-offer again (TurnRearms) and its request carries the note."""
    b, ctx, gate = book(reoffer_quiet_s=0.05)
    b.land(HN_REQ, HN_RAW, "call-hn")
    gate.asked.clear()                        # its run waits at the door: the turn drops it
    rec = b.record("call-hn")
    b.caller_turn()
    b.caller_held(wait=True)
    gate.quiet = 1.0
    await asyncio.sleep(0.3)
    assert gate.asked == [] and rec.state == OWED and not rec.missed, (gate.asked, rec)
    b.caller_turn()
    assert rec.missed, "their next turn did not arm it again"
    says(ctx, "Okay, I'm back.")
    assert (await b.view(ctx, owed.COMMIT))[1] == ("call-hn",)
    await asyncio.sleep(0.3)
    assert gate.asked == [(["call-hn"], "reoffer")], gate.asked


async def test_a_consult_that_lands_while_the_caller_waits_asks_no_run():
    """ow_holdLandRuns: a consult landing inside the held turn stayed quiet (a caller
    request was pending, and the hold disarmed the re-offer), while one landing a moment
    after the hold asked its run and spoke over the wait. Either side of the hold it says
    nothing now: no run, nothing armed, until their next turn."""
    b, ctx, gate = book(reoffer_quiet_s=0.05)
    b.caller_turn()
    b.caller_held(wait=True)
    b.land(HN_REQ, HN_RAW, "call-hn")
    rec = b.record("call-hn")
    gate.quiet = 1.0
    await asyncio.sleep(0.3)
    assert gate.asked == [] and rec.state == OWED and not rec.missed, (gate.asked, rec)
    b.caller_turn()
    says(ctx, "Did you find it?")
    assert rec.missed and (await b.view(ctx, owed.COMMIT))[1] == ("call-hn",)
    # The wait is over: a consult that lands now asks its run as ever.
    b.land(CAL_REQ, None, "call-cal", failure="timeout")
    assert (["call-cal"], "run") in gate.asked, gate.asked


async def test_a_cut_answer_made_after_the_hold_is_not_reoffered_over_the_wait():
    """ow_holdArmed: a sync answer cut by "Okay, wait." is made a record when its verdicts
    land (_cut_answer), which can be after the hold; armed there, it was re-offered ten
    seconds into the wait they had asked for. Whichever comes first, the hold covers it."""
    for late in (True, False):
        release = asyncio.Event()
        b, _, gate = sync_book(judge=FakeJudge(False, release=release), reoffer_quiet_s=0.05)
        b.caller_turn()
        cut(b, answer_reply(b, round_msgs()), "There's a", TOY)
        if not late:
            release.set()
            await judged(b)
        b.caller_held(wait=True)
        release.set()
        await judged(b)
        rec = b.record("call-ws")
        assert rec is not None and rec.state == OWED and not rec.missed, (late, rec)
        gate.quiet = 99.0
        await asyncio.sleep(0.3)
        assert gate.asked == [], (late, gate.asked)
        b.caller_turn()
        await asyncio.sleep(0.3)
        assert gate.asked == [(["call-ws"], "reoffer")], (late, gate.asked)


async def test_a_consult_that_lands_after_a_bare_stop_is_told():
    """ow_stopWaits (the user's ruling, 2026-12-31): "Stop." means "stop talking", not
    "don't tell me". A consult that lands after one asks its run at once, as ever; it was
    taken as a wait, and said nothing until they spoke. One that landed inside the held
    turn, or was waiting at the door when it started, keeps its re-offer."""
    b, _, gate = book(reoffer_quiet_s=0.05)
    b.caller_turn()
    b.caller_held(wait=False)
    b.land(HN_REQ, HN_RAW, "call-hn")
    assert gate.asked == [(["call-hn"], "run")], gate.asked
    for inside in (True, False):
        b, _, gate = book(reoffer_quiet_s=0.05)
        if inside:
            b.caller_turn()
            gate.caller_request_pending = True
        b.land(HN_REQ, HN_RAW, "call-hn")
        gate.caller_request_pending = False
        if not inside:
            b.caller_turn()                   # its run dropped at the door, never begun
        gate.asked.clear()
        b.caller_held(wait=False)
        gate.quiet = 1.0
        await asyncio.sleep(0.3)
        assert gate.asked == [(["call-hn"], "reoffer")], (inside, gate.asked)


async def test_the_telling_a_stop_cut_is_not_started_again_until_they_speak():
    """CutStaysQuiet: the record whose telling "Stop." cut is not re-offered ten seconds
    later, whatever could be made out of what they heard (`heard` None: no per-word
    times); another owed answer they did not stop still is. Their next turn arms it."""
    for heard in ("Tesla Roadster is", None):
        b, ctx, gate = book(judge=FakeJudge(False), gist=FakeGist(True), reoffer_quiet_s=0.05)
        b.land(HN_REQ, HN_RAW, "call-hn")
        b.land(CAL_REQ, None, "call-cal", failure="timeout")
        gate.asked.clear()
        r = noted_reply(b, "run")
        b.caller_turn()
        b.settle(r, heard, cut=True, audio=True, text=TELLING,
                 rest=_unheard(TELLING, heard) if heard else None)
        await judged(b)
        b.caller_held(wait=False)
        gate.quiet = 1.0
        await asyncio.sleep(0.3)
        assert b.record("call-hn").state == OWED
        assert gate.asked == [(["call-cal"], "reoffer")], (heard, gate.asked)
        b.caller_turn()
        await asyncio.sleep(0.3)
        assert gate.asked[1:] == [(["call-hn"], "reoffer")], (heard, gate.asked)


async def test_a_telling_in_a_callers_reply_stopped_early_is_not_started_again():
    """ow_stopCounted: the caller's own reply was telling it, and "Stop." came before a
    word was charted heard, or with no per-word times, or over its lead-in with the stream
    still open. It is what they stopped; nothing was heard, so it counts toward nothing and
    closes nothing. Their next turn arms the re-offer."""
    cases = [(None, "Tesla Roadster is", TELLING), (None, None, TELLING), (None, "", TELLING),
             (None, "So, as", None), (None, "", None),
             ("timeout", None, "The lookup timed out."), ("timeout", "", "The lookup timed out."),
             ("timeout", "So, as", None), ("timeout", "The lookup", "The lookup timed out.")]
    for kind in ("commit", "run"):
        for failure, heard, text in cases:
            case = (kind, failure, heard, text)
            b, ctx, gate = book(judge=FakeJudge(False), failure_judge=FakeFailureJudge(False),
                                gist=FakeGist(True), reoffer_quiet_s=0.05)
            b.land(HN_REQ, None if failure else HN_RAW, "call-hn", failure=failure)
            gate.asked.clear()
            ctx.add_message({"role": "user", "content": "Did you find it?"})
            r = noted_reply(b, kind)
            b.caller_turn()
            b.settle(r, heard, cut=True, audio=True, text=text,
                     rest=_unheard(text, heard) if heard and text else None)
            await judged(b)
            b.caller_held(wait=False)
            gate.quiet = 1.0
            await asyncio.sleep(0.4)
            rec = b.record("call-hn")
            assert rec.state == OWED and gate.asked == [], (case, rec.state, gate.asked)
            if not heard:
                assert (rec.cuts, rec.told, rec.heard, rec.decline) == (0, 0, [], None), case
            b.caller_turn()
            await asyncio.sleep(0.4)
            assert gate.asked == [(["call-hn"], "reoffer")], (case, gate.asked)


async def test_a_stop_to_a_reply_about_something_else_keeps_the_reoffer():
    """UntoldAfterStop: the reply they stopped carried the record's note and told something
    else, or had not begun to play. The record is still told at the lull."""
    weather = "The weather in Porto is sunny and mild all afternoon."
    for heard, text, audio in (("The weather in Porto is", weather, True), (None, weather, True),
                               ("The weather in Porto is", None, True), (None, TELLING, False)):
        b, ctx, gate = book(judge=FakeJudge(False), gist=FakeGist(True), reoffer_quiet_s=0.05)
        b.land(HN_REQ, HN_RAW, "call-hn")
        gate.asked.clear()
        r = noted_reply(b, "commit")
        b.caller_turn()
        b.settle(r, heard, cut=True, audio=audio, text=text,
                 rest=_unheard(text, heard) if heard and text else None)
        await judged(b)
        b.caller_held(wait=False)
        gate.quiet = 1.0
        await asyncio.sleep(0.4)
        assert gate.asked == [(["call-hn"], "reoffer")], (heard, text, audio, gate.asked)


async def test_an_unheard_line_or_fresh_answer_stops_no_failure():
    """A failure's reply is the failure judge's to read, which is not asked with nothing
    heard: such a cut is taken as a telling, but not a line before a call, nor the telling
    of a fresh answer. "Stop." over those leaves the failure's re-offer armed."""
    for fresh in (False, True):
        msgs = round_msgs() if fresh else None
        b, _, gate = book(msgs=msgs, answer_tools=ANSWERS, judge=FakeJudge(False),
                          failure_judge=FakeFailureJudge(False), reoffer_quiet_s=0.05)
        b.land(CAL_REQ, None, "call-cal", failure="timeout")
        gate.asked.clear()
        r = Reply(owed.POST if fresh else "commit")
        b.noted(r, ("call-cal",), msgs)
        if fresh:
            assert r.fresh == ("call-ws",)
        else:
            r.calls = 1
        b.caller_turn()
        b.settle(r, "", cut=True, audio=True, text=TOY if fresh else "Let me check that.")
        await judged(b)
        b.caller_held(wait=False)
        gate.quiet = 1.0
        await asyncio.sleep(0.4)
        assert b.record("call-cal").cut_at is None, fresh
        assert any("call-cal" in keys for keys, _ in gate.asked), (fresh, gate.asked)


async def test_a_wait_and_a_stop_held_in_one_turn_are_a_wait():
    """Two commits of one open turn, both held: whichever comes last, they asked to wait.
    Their next turn ends it, and a "Stop." there is a stop."""
    for order in ((True, False), (False, True)):
        b, _, gate = book(reoffer_quiet_s=0.05)
        b.caller_turn()
        for wait in order:
            b.caller_held(wait=wait)
        b.land(HN_REQ, HN_RAW, "call-hn")
        gate.quiet = 1.0
        await asyncio.sleep(0.4)
        assert gate.asked == [], (order, gate.asked)
        gate.quiet = 0.0
        b.caller_turn()
        b.caller_held(wait=False)
        assert b._stops and not b._waits and b.record("call-hn").missed, order


async def test_a_cut_answer_made_after_a_bare_stop_is_not_reoffered():
    """ow_stopReoffers: a sync answer cut by "Stop." is made a record when its verdicts
    land, before the hold or after it; either way it is not told again until they speak."""
    for late in (True, False):
        release = asyncio.Event()
        b, _, gate = book(msgs=round_msgs(), answer_tools=ANSWERS,
                          judge=FakeJudge(False, release=release), reoffer_quiet_s=0.05)
        b.caller_turn()
        cut(b, answer_reply(b, round_msgs()), "There's a", TOY)
        if not late:
            release.set()
            await judged(b)
        b.caller_held(wait=False)
        release.set()
        await judged(b)
        rec = b.record("call-ws")
        gate.quiet = 99.0
        await asyncio.sleep(0.3)
        assert rec.state == OWED and not rec.missed and gate.asked == [], (late, gate.asked)
        b.caller_turn()
        await asyncio.sleep(0.3)
        assert gate.asked == [(["call-ws"], "reoffer")], (late, gate.asked)


async def test_a_stop_keeps_back_only_a_telling_cut_since_they_last_spoke():
    """Owed.tla `tcut`: they cut a telling with a question, and later "Stop." another
    reply. What that stops is the other reply: the record's re-offer stays armed."""
    b, ctx, gate = book(judge=FakeJudge(False), gist=FakeGist(True), reoffer_quiet_s=0.05)
    b.land(HN_REQ, HN_RAW, "call-hn")
    gate.asked.clear()
    r = noted_reply(b, "run")
    b.caller_turn()
    cut(b, r, "Tesla Roadster is", TELLING)
    await judged(b)
    ctx.add_message({"role": "user", "content": "What about the weather?"})
    b.caller_turn()
    b.caller_held(wait=False)
    gate.quiet = 1.0
    await asyncio.sleep(0.3)
    assert gate.asked == [(["call-hn"], "reoffer")], gate.asked


def test_the_rest_the_judge_is_shown_is_aligned_by_characters():
    """One helper, the ledger's (_unheard): the heard prefix is rebuilt from per-word
    frames whose spacing is theirs ("five- five- zero-"), so the rest is found by
    characters, not by a word count; a prefix that is not one gives no rest (no
    verdict: errs owed)."""
    text = "Toy Joy is at five-five-zero-one Burnet Road, open until nine."
    assert _unheard(text, "Toy Joy is at five- five- zero-") == "one Burnet Road, open until nine."
    assert _unheard(text, "Toy Joy is at five- five- zero- one Burnet Road, open until") == "nine."
    assert _unheard(text, "Tom Joy is") is None


def test_the_rest_is_found_whatever_the_speech_path_did_to_the_text():
    """2026-10-24 05:38: a telling heard to 89% was never judged -- the model wrote its
    hyphens and spaces as U+2011 and U+202F, the engine was handed plain ones, and the
    heard prefix was no prefix of the raw text beyond spacing. Aligned by letters and
    digits, it is; a list's numbering is matched where it was said and skipped where it
    was not."""
    raw = ("Found 2 devices:\n\n1. **Desk lamp** — A4‑C1‑38\n"
           "2. Hallway sensor, it’s idle.")
    assert _unheard(raw, "Found 2 devices: Desk lamp — A4-C1-38") == "2. Hallway sensor, it’s idle."
    assert _unheard(raw, "Found 2 devices: 1. Desk lamp — A4-C1-38, 2. Hallway sensor, it's") == "idle."
    assert _unheard(raw, "Found 2 devices: Desk lamp — A4-C1-38, Hallway") == "sensor, it’s idle."
    assert _unheard(raw, "Found 3 devices") is None


async def test_a_cut_telling_that_answers_nothing_is_not_owed():
    """2026-10-24 05:29: a sync round's telling was an apology and an offer, cut by the
    caller; the cut judge said OWED, and the apology was owed as the answer for 23
    minutes -- said again unasked, and looked up again for the caller's next question.
    The gist judge on the telling's whole text (Owed._is_answer) finds no answer in it: no
    record, one of the answer's replies spent (OwedAnswers.tla, a cut "defer"), and the
    next reply that tells it, cut, is the record. A telling that answers, or no verdict,
    is the record as before."""
    sorry = "I can't open that page right now. If you'd like, I can try another source."
    for verdict, owes in ((False, False), (True, True), (None, True)):
        gist = FakeGist(verdict)
        b, _, _ = sync_book(judge=FakeJudge(False), gist=gist)
        cut(b, answer_reply(b, round_msgs()), "I can't open that page", sorry)
        await judged(b)
        assert gist.calls == [(T_REQ, clean_outcome(sorry), sorry)], gist.calls
        assert [r.outcome for r in b.owed()] == ([sorry] if owes else []), verdict
    nxt = answer_reply(b := sync_book(judge=FakeJudge(False), gist=FakeGist(False))[0],
                       round_msgs())
    cut(b, nxt, "I can't open that page", sorry)
    await judged(b)
    b.gist = FakeGist(True)
    again = answer_reply(b, round_msgs(), owed.COMMIT)
    assert again.fresh == ("call-ws",), "the answer was ended by a telling that gave none"
    found = "There's a kite shop at twelve Elm Street. It opens at nine every morning."
    cut(b, again, "There's a kite shop at", found)
    await judged(b)
    assert [r.outcome for r in b.owed()] == [clean_outcome(found)]


async def test_a_cut_is_closed_by_both_judges():
    """A cut (formal/Owed.tla Closes, CutVerdicts): a cut reply about the record that
    carried the note closes it only if the gist judge says its whole text gives the
    answer AND the cut judge says the rest held nothing they still need. OWED or no
    verdict (None, an error, a timeout) from either errs owed; no whole text (a cut
    mid-stream), no heard prefix, or a reply about something else are never judged. The
    reply stays pending until the verdicts."""
    async def cut_by(judge, gist=None, heard="Tesla Roadster is the top", text=TELLING):
        gist = gist if gist is not None else FakeGist(True)
        b, _, _ = book(judge=judge, gist=gist)
        b.land(HN_REQ, HN_RAW, "call-hn")
        r = noted_reply(b, "caller")
        b.settle(r, heard, cut=True, audio=True, text=text,
                 rest=_unheard(text, heard) if text and heard else None)
        pending = not b.is_settled()
        await judged(b)
        assert b.is_settled()
        return b.record("call-hn").state, pending

    assert await cut_by(FakeJudge(True)) == (CLOSED, True)
    assert await cut_by(FakeJudge(False)) == (OWED, True)
    assert await cut_by(FakeJudge(None)) == (OWED, True)
    assert await cut_by(FakeJudge(error=RuntimeError("503"))) == (OWED, True)
    assert (await cut_by(None))[0] == OWED, "no cut judge: errs owed"
    assert await cut_by(FakeJudge(True), FakeGist(False)) == (OWED, True), "the gate"
    assert await cut_by(FakeJudge(True), FakeGist(None)) == (OWED, True), "no gate verdict"
    for kw in ({"text": None}, {"heard": None}, {"text": "Sure, take your time."}):
        judge, gist = FakeJudge(True), FakeGist(True)
        assert await cut_by(judge, gist, **kw) == (OWED, False), kw
        assert judge.calls == [] and gist.calls == [], kw
    # A timeout: the bound is SETTLE_WAIT_S.
    old, owed.SETTLE_WAIT_S = owed.SETTLE_WAIT_S, 0.05
    try:
        assert await cut_by(FakeJudge(True, release=asyncio.Event())) == (OWED, True)
    finally:
        owed.SETTLE_WAIT_S = old
    # Played through: the gist judge alone.
    for verdict, state in ((False, OWED), (True, CLOSED)):
        judge, gist = FakeJudge(False), FakeGist(verdict)
        b, _, _ = book(judge=judge, gist=gist)
        b.land(HN_REQ, HN_RAW, "call-hn")
        b.settle(noted_reply(b, "caller"), TELLING, cut=False, audio=True, text=TELLING)
        await judged(b)
        assert b.record("call-hn").state == state and judge.calls == [], verdict


# =============================================================== the gist (#210)

LH_REQ = "What year was the Harborview Lighthouse first lit?"
LH_RAW = ("The Harborview Lighthouse was first lit in 1871 — keeper Ada Marsh lit the lamp on "
          "May 3, 1871, in Port Ellery.")
LH_ASKED = "Sure, go find out what year that was."
LH_TOLD = "1871 is the year the Harborview Lighthouse was first lit."


def lighthouse_book(gist, **kw):
    """A consult asked in words that carry the question (2026-10-23 14:06's shape)."""
    msgs = [{"role": "system", "content": "persona"},
            {"role": "user", "content": "When was the Harborview Lighthouse first lit?"},
            {"role": "assistant", "content": "I can look that up."},
            {"role": "user", "content": LH_ASKED},
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "call-lh", "type": "function", "function": {
                    "name": "openclaw_agent_consult", "arguments": json.dumps({"question": LH_REQ})}}]},
            {"role": "tool", "tool_call_id": "call-lh",
             "content": json.dumps({"status": "working_in_background"})}]
    b, ctx, gate = book(msgs=msgs, gist=gist, **kw)
    assert b.dispatch("call-lh", LH_REQ) is None
    b.land(LH_REQ, LH_RAW, "call-lh")
    return b, ctx, gate


def played(b, text, purpose="caller", keys=("call-lh",)):
    r = noted_reply(b, purpose, keys)
    b.settle(r, text, cut=False, audio=True, text=text)
    return r


async def test_a_one_fact_telling_closes_on_the_gist():
    """Owed.tla ow_gist_lexical (2026-10-23 14:06): a one-fact answer told in the caller's
    words, played through, was one term of seven, stayed owed and was told five times.
    The gist judge is asked once, with what the CALLER asked (back to the turn that asked
    it), the result and what they heard."""
    gist = FakeGist(True)
    b, _, _ = lighthouse_book(gist)
    rec = b.record("call-lh")
    assert LH_ASKED in rec.asked and "Harborview" in rec.asked, rec.asked
    played(b, LH_TOLD)
    await judged(b)
    assert rec.state == CLOSED and len(gist.calls) == 1, gist.calls
    question, outcome, heard = gist.calls[0]
    assert question == rec.asked and outcome == clean_outcome(LH_RAW) and LH_TOLD in heard


async def test_owed_on_a_full_telling_costs_one_retelling():
    """The backstop (Owed.tla RetellOnce, ow_gist_noBackstop): a judge that answers OWED
    on a full telling keeps it owed once; the second reply about it played to its end
    closes it, unjudged. A reply about something else counts for nothing."""
    gist = FakeGist(False)
    b, _, _ = lighthouse_book(gist)
    rec = b.record("call-lh")
    played(b, LH_TOLD)
    await judged(b)
    assert rec.state == OWED and rec.told == 1 and rec.heard == [LH_TOLD]
    played(b, "Got it—just let me know if there's anything else you'd like.")
    await judged(b)
    assert rec.state == OWED and rec.told == 1, "chit-chat spent the backstop"
    played(b, "The Harborview Lighthouse was first lit in 1871.")
    assert rec.state == CLOSED and len(gist.calls) == 1, gist.calls


async def test_no_gist_verdict_closes_a_reply_played_through():
    """The user's choice (2026-10-23; Owed.tla ow_gist_noVerdict): None, an error or a
    timeout on a reply about the record played to its end closes it -- a repeat costs
    more than a detail, and the result stays in the context."""
    for gist in (FakeGist(None), FakeGist(error=RuntimeError("503")), None):
        b, _, _ = lighthouse_book(gist)
        played(b, LH_TOLD)
        await judged(b)
        assert b.record("call-lh").state == CLOSED, gist
    old, owed.SETTLE_WAIT_S = owed.SETTLE_WAIT_S, 0.05
    try:
        b, _, _ = lighthouse_book(FakeGist(False, release=asyncio.Event()))
        played(b, LH_TOLD)
        await judged(b)
        assert b.record("call-lh").state == CLOSED
    finally:
        owed.SETTLE_WAIT_S = old


async def test_the_judges_read_what_was_heard_of_it_so_far():
    """Owed.tla ow_gist_oneReply: a full telling judged OWED, then a re-telling the caller
    cuts because they heard it already -- both judges read the telling they heard before
    it with this reply, or the cut is OWED on its own prefix and the answer told a third
    time."""
    gist, judge = FakeGist(False), FakeJudge(True)
    b, _, _ = lighthouse_book(gist, judge=judge)
    played(b, LH_TOLD)
    await judged(b)
    gist.verdict = True
    again = "The Harborview Lighthouse was first lit in 1871."
    prefix = "The Harborview Lighthouse"
    cut(b, noted_reply(b, "caller", ("call-lh",)), prefix, again)
    await judged(b)
    assert b.record("call-lh").state == CLOSED
    assert LH_TOLD in gist.calls[-1][2] and again in gist.calls[-1][2], gist.calls
    assert len(judge.calls) == 1, judge.calls
    _, heard, rest = judge.calls[0]
    assert LH_TOLD in heard and heard.endswith(prefix) and rest == "was first lit in 1871."


async def test_the_gist_is_asked_as_the_stream_ends():
    """owed.Owed.reply_text (the ledger at LLMFullResponseEndFrame): the verdict is asked
    before the reply plays, and the settle uses it -- one call, not two."""
    gist = FakeGist(True)
    b, _, _ = lighthouse_book(gist)
    r = noted_reply(b, "caller", ("call-lh",))
    b.reply_text(r, LH_TOLD)
    b.reply_text(r, "Got it.")                   # not about it: no call
    await asyncio.sleep(0.01)
    assert len(gist.calls) == 1
    b.settle(r, LH_TOLD, cut=False, audio=True, text=LH_TOLD)
    await judged(b)
    assert b.record("call-lh").state == CLOSED and len(gist.calls) == 1


async def test_a_run_renders_only_its_own_records():
    """2026-10-24 03:02: a consult landed while an older answer was still owed; the
    landing run's note listed both, the older first, and the model told the older one in
    its place. A run's note carries the records it was asked for; a caller's turn carries
    every owed record."""
    b, ctx, _ = lighthouse_book(FakeGist(False))
    b.land(HN_REQ, HN_RAW, "call-hn")
    run, keys = await b.view(ctx, owed.RUN, ("call-hn",))
    assert keys == ("call-hn",) and "Harborview" not in run.get_messages()[-1]["content"]
    caller, keys = await b.view(ctx, "caller")
    assert set(keys) == {"call-lh", "call-hn"}, keys


async def test_a_run_counts_only_for_its_own_records():
    """A run of ours is about the records it was asked for, not every record its note
    carries: the landing run for one answer is no telling of another."""
    gist = FakeGist(False)
    b, _, _ = lighthouse_book(gist)
    b.land(HN_REQ, HN_RAW, "call-hn")
    r = noted_reply(b, "run", ("call-lh", "call-hn"))
    r.keys = ("call-hn",)
    b.settle(r, "Tesla Roadster is the top story.", cut=False, audio=True,
             text="Tesla Roadster is the top story.")
    await judged(b)
    assert b.record("call-lh").told == 0 and b.record("call-hn").told == 1


async def test_a_late_verdict_reads_the_live_book():
    """The verdict lands after the readers' wait ran out (formal/OwedAnswers.tla LATE):
    a reply rendered meanwhile with the same open answer told it in full -- the late
    OWED makes no record; or the consult record a late HEARD would close was closed by a
    reply played through meanwhile -- it stays closed, nothing reopens or re-offers."""
    release = asyncio.Event()
    b, _, gate = sync_book(judge=FakeJudge(False, release=release), reoffer_quiet_s=0.05)
    gate.quiet = 99.0
    p = answer_reply(b, round_msgs())
    cut(b, p, "There's a", TOY)
    await b.settled(timeout=0.05)                    # the readers go on
    c = answer_reply(b, round_msgs() + [{"role": "user", "content": "Sorry, go on?"}],
                     owed.COMMIT)
    assert c.fresh == ("call-ws",)
    b.settle(c, TOY, cut=False, audio=True, text=TOY)
    release.set()
    await judged(b)
    await asyncio.sleep(0.4)
    assert b.owed() == [] and gate.asked == [], "a late OWED recorded a told answer"
    release = asyncio.Event()
    b, _, gate = book(judge=FakeJudge(True, release=release), gist=FakeGist(True))
    b.land(HN_REQ, HN_RAW, "call-hn")
    cut(b, noted_reply(b, "caller"), "Tesla Roadster is the top", TELLING)
    await b.settled(timeout=0.05)
    b.settle(noted_reply(b, "caller"), TELLING, cut=False, audio=True, text=TELLING)
    await asyncio.sleep(0.02)
    assert b.record("call-hn").state == CLOSED
    release.set()
    await judged(b)
    assert b.record("call-hn").state == CLOSED and b.is_settled()
    # ...or dropped meanwhile (three newer answers): a late HEARD does not revive it.
    release = asyncio.Event()
    b, _, gate = book(judge=FakeJudge(True, release=release), gist=FakeGist(True))
    b.land(HN_REQ, HN_RAW, "call-hn")
    cut(b, noted_reply(b, "caller"), "Tesla Roadster is the top", TELLING)
    await b.settled(timeout=0.05)
    for i in range(3):
        b.land(f"Question {i}?", f"Answer {i}: Lisbon {i}.", f"call-{i}")
    assert b.record("call-hn").state == DROPPED
    release.set()
    await judged(b)
    assert b.record("call-hn").state == DROPPED


async def test_a_reply_that_does_not_settle_it_leaves_one_more_then_it_is_history():
    """OwedAnswers.tla partialRecord, noSecondChance: a telling cut before its stream ended is
    a fragment (no record, logged: the STREAMCUT residual), and one cut before its audio
    is heard by nobody; either leaves the answer ONE more reply, which settles it. Two
    replies that did not settle it, and it is history, as before #204."""
    from loguru import logger
    lines = []
    sink = logger.add(lambda m: lines.append(m.record["message"]), level="INFO")
    try:
        b, _, _ = sync_book()
        b.settle(answer_reply(b, round_msgs()), "Tomorrow in", cut=True, audio=True, text=None)
    finally:
        logger.remove(sink)
    assert b.owed() == []
    assert any("cut before its stream ended" in x and "STREAMCUT" in x for x in lines), lines
    nxt = answer_reply(b, round_msgs() + [{"role": "user", "content": "Sorry, go on."}],
                       owed.COMMIT)
    assert nxt.fresh == ("call-ws",)
    b.settle(nxt, "There's a", cut=True, audio=True, text=TOY)
    assert [r.key for r in b.owed()] == ["call-ws"]
    b, _, _ = sync_book()
    for _ in range(2):
        b.settle(answer_reply(b, round_msgs()), None, cut=True, audio=False, text=TOY)
    late = answer_reply(b, round_msgs() + [{"role": "user", "content": "Sorry, go on."}],
                        owed.COMMIT)
    assert late.fresh == ()
    b.settle(late, "There's a", cut=True, audio=True, text=TOY)
    assert b.owed() == [], "a third reply settled it"


async def test_an_action_tools_cut_confirmation_is_never_owed():
    """oa_actionOwed (round 1, the reviewer's repro): set_volume, remember and
    switch_voice are no answer tools (tools.Tool.answers), so their confirmation, cut by
    "perfect, thanks", is no record and nothing is re-offered."""
    from teaport_brain.tools import ANSWER_TOOLS
    assert not ANSWER_TOOLS & {"set_volume", "remember", "switch_voice", "end_conversation",
                               "restart_session", "answer_phone_call", "wifi_setup"}
    assert {"web_search", "web_fetch", "search_memory", "get_current_time"} <= ANSWER_TOOLS
    for req, tool, result, text, heard in [
            ("Turn it down to five.", "set_volume", '{"ok": true, "level": 5}',
             "Okay, I've turned the volume down to five.", "Okay, I've"),
            ("Remember that my wife's name is Ann.", "remember",
             '{"saved": true, "fact": "The user\'s wife is named Ann."}',
             "Got it, I'll remember that Ann is your wife.", "Got it,"),
            ("Switch to the British voice.", "switch_voice", '{"ok": true, "voice": "bf_emma"}',
             "Sure, switching to Emma now.", "Sure,")]:
        b, _, gate = book(msgs=[], answer_tools=ANSWER_TOOLS, reoffer_quiet_s=0.05)
        r = answer_reply(b, round_msgs(req, result, tool=tool))
        assert r.fresh == () and b.is_settled(), tool
        b.settle(r, heard, cut=True, audio=True, text=text)
        gate.quiet = 1.0
        await asyncio.sleep(0.4)
        assert b.owed() == [] and gate.asked == [], (tool, b.owed(), gate.asked)


async def test_the_callers_turn_that_reads_a_fresh_result_and_is_cut_is_owed():
    """oa_postOnly (round 1's finding 4): the result landed under the caller's speech,
    their turn dropped the held post-tool request, and the turn's own reply (a COMMIT) is
    the answer's first: its cut is owed like the post-tool reply's."""
    b, _, _ = sync_book()
    msgs = round_msgs() + [{"role": "user", "content": "Oh, and are they open today?"}]
    r = answer_reply(b, msgs, owed.COMMIT)
    assert r.fresh == ("call-ws",)
    b.settle(r, "There's a Toy Joy", cut=True, audio=True,
             text="There's a Toy Joy at 5501 Burnet Road, open today until nine.")
    rec = b.record("call-ws")
    assert rec is not None and rec.state == OWED and rec.request == T_REQ, "who asked is the round's caller"


async def test_a_reply_with_nothing_of_its_own_settles_nothing():
    """The fifth review's J1 (OwedAnswers.tla fillerSettles): the post-tool request
    dropped by "Hold on.", the turn's reply defers. A reply with no terms of its own
    settles nothing -- cut, no record of "Sure, take your time."; heard, the answer is
    not told -- and the reply after it tells the answer: cut, its record. ctx-172525
    (2026-10-18 17:25): "Understood -- let me know when you'd like me to continue.",
    then "Oh, continue." got the telling."""
    for defer, cut in [("Sure, take your time.", True),
                       ("Understood—let me know when you'd like me to continue.", False)]:
        b, _, gate = sync_book(reoffer_quiet_s=0.05)
        gate.quiet = 99.0
        msgs = round_msgs() + [{"role": "user", "content": "Hold on."}]
        b.settle(answer_reply(b, msgs, owed.COMMIT), defer.split()[0] if cut else defer,
                 cut=cut, audio=True, text=defer)
        await asyncio.sleep(0.4)
        assert b.owed() == [] and gate.asked == [], (defer, b.owed())
        msgs += [{"role": "assistant", "content": defer},
                 {"role": "user", "content": "Oh, continue."}]
        told = answer_reply(b, msgs, owed.COMMIT)
        assert told.fresh == ("call-ws",), defer
        b.settle(told, "There's a Toy Joy", cut=True, audio=True, text=TOY)
        assert [r.key for r in b.owed()] == ["call-ws"], defer


async def test_a_caller_turn_in_words_of_their_own_moves_on():
    """The fifth review's J2 (OwedAnswers.tla ownWordsKeep): the weather's post-tool
    reply went unheard; "Never mind. What's the capital of Australia?" moves on. The
    answer to it, cut or heard, is no record of the weather, nor its telling."""
    for cut in (True, False):
        b, _, _ = sync_book()
        msgs = round_msgs(W_REQ, W_RESULT)
        b.settle(answer_reply(b, msgs), None, cut=True, audio=False, text=None)
        msgs += [{"role": "user", "content": "Never mind. What's the capital of Australia?"}]
        c = answer_reply(b, msgs, owed.COMMIT)
        assert c.fresh == ()
        text = "The capital of Australia is Canberra, not Sydney."
        b.settle(c, "The capital" if cut else text, cut=cut, audio=True, text=text)
        assert b.owed() == []


async def test_restating_the_question_does_not_move_on():
    """The final review: words of their own are judged against the open answer's own
    question. Restating it ("Wait, Austin tomorrow?") is no new question, so the answer
    stays open and the reply that tells it, cut, is its record; "Hold on." and "Hello?"
    carry nothing at all (the controls)."""
    for words in ["The weather in Austin, go on.", "Sorry, what about tomorrow's weather?",
                  "Wait, Austin tomorrow?", "Hold on.", "Hello?"]:
        b, _, _ = sync_book()
        msgs = round_msgs(W_REQ, W_RESULT)
        b.settle(answer_reply(b, msgs), None, cut=True, audio=False, text=None)
        c = answer_reply(b, msgs + [{"role": "user", "content": words}], owed.COMMIT)
        assert c.fresh == ("call-ws",), words
        b.settle(c, "Tomorrow in Austin", cut=True, audio=True, text=W_TOLD)
        assert [r.key for r in b.owed()] == ["call-ws"], words


async def test_what_is_still_misread():
    """The residuals left (formal/README.md, OwedAnswers.tla ASIDE), pinned so a change
    is seen: a deferral that says something of its own is taken for the telling (heard:
    told, and the telling after it is no record); a caller turn in words of their own
    that dropped the post-tool request, answered with something else and cut, is the
    dropped answer's record."""
    b, _, _ = sync_book()
    msgs = round_msgs(W_REQ, W_RESULT) + [{"role": "user", "content": "Hold on."}]
    defer = "Got it, I'll keep the Austin forecast handy for when you're ready."
    b.settle(answer_reply(b, msgs, owed.COMMIT), defer, cut=False, audio=True, text=defer)
    msgs += [{"role": "assistant", "content": defer}, {"role": "user", "content": "Go on."}]
    told = answer_reply(b, msgs, owed.COMMIT)
    assert told.fresh == ()
    b, _, _ = sync_book()
    msgs = round_msgs(W_REQ, W_RESULT) + [{"role": "user", "content": "What time is it?"}]
    c = answer_reply(b, msgs, owed.COMMIT)
    assert c.fresh == ("call-ws",)
    b.settle(c, "It's three", cut=True, audio=True, text="It's three fifteen in the afternoon.")
    assert [r.outcome for r in b.owed()] == ["It's three fifteen in the afternoon."]


async def test_a_later_rounds_reply_never_settles_an_older_answer():
    """The third review's cases A and C (OwedAnswers.tla keepOpen): a new round ends an
    older open answer at once. The weather's post-tool reply went unheard (one reply
    spent); the caller asks for the volume -- set_volume's round -- and its
    confirmation, cut, is no record of the weather. Or the caller asks about toy stores
    over the weather's dropped post-tool request: the toy answer's cut is the toy
    record, the weather's none."""
    b, _, gate = sync_book(reoffer_quiet_s=0.05)
    gate.quiet = 99.0
    msgs = round_msgs(W_REQ, W_RESULT, cid="w1")
    b.settle(answer_reply(b, msgs), None, cut=True, audio=False, text=None)
    msgs += round_msgs("Turn it down to five.", '{"ok": true, "volume": 5}', cid="v1",
                       tool="set_volume")
    p = answer_reply(b, msgs)
    assert p.fresh == ()
    b.settle(p, "Done, the", cut=True, audio=True, text="Done, the volume is at five now.")
    await asyncio.sleep(0.2)
    assert b.owed() == [] and gate.asked == [], "(A) a confirmation recorded as the weather"
    b, _, _ = sync_book()
    msgs = round_msgs(W_REQ, W_RESULT, cid="w1") + round_msgs(cid="t1")
    p = answer_reply(b, msgs)
    assert p.fresh == ("t1",)
    b.settle(p, "There's a", cut=True, audio=True, text=TOY)
    assert [(r.key, r.request) for r in b.owed()] == [("t1", T_REQ)]


async def test_a_new_question_asked_while_an_answer_is_owed_is_its_own():
    """The third review's case C (OwedAnswers.tla relookAll): the weather record is owed
    and every request carries its note; the caller asks about toy stores, a new question.
    Its round is its own, and its cut telling a record of its own."""
    b, _, _ = sync_book()
    msgs = round_msgs(W_REQ, W_RESULT, cid="w1")
    b.settle(answer_reply(b, msgs), "Tomorrow in Austin looks", cut=True, audio=True, text=W_TOLD)
    t_req = "Can you look if there are any toy stores on Burnett Road?"
    msgs += [{"role": "assistant", "content": "Tomorrow in Austin looks"}]
    msgs += round_msgs(t_req, '{"results": [{"title": "Toy Joy - 5501 Burnet Rd"}]}', cid="t1")
    p = Reply(owed.POST)
    b.noted(p, ("w1",), msgs)
    assert p.fresh == ("t1",)
    b.settle(p, "There's a Toy", cut=True, audio=True,
             text="There's a Toy Joy store at fifty-five oh one Burnet Road.")
    assert [(r.key, r.request) for r in b.owed()] == [("w1", W_REQ), ("t1", t_req)]


async def _owed_weather(b):
    """The weather telling cut ("Tomorrow in Austin looks"): its record owed."""
    msgs = round_msgs(W_REQ, W_RESULT, cid="w1")
    b.settle(answer_reply(b, msgs), "Tomorrow in Austin looks", cut=True, audio=True, text=W_TOLD)
    return msgs + [{"role": "assistant", "content": "Tomorrow in Austin looks"}]


def _commit_calls(b, msgs, words, cid):
    """The caller's turn `words` whose reply calls a tool (`cid`), as the LLM service
    registers it: its render, its call."""
    msgs = msgs + [{"role": "user", "content": words}]
    c = Reply(owed.COMMIT)
    b.noted(c, tuple(r.key for r in b.owed()), msgs)
    c.calls = 1
    b.called(c, [cid])
    b.settle(c, None, cut=False, audio=False, text="")
    return msgs


async def test_short_follow_ups_while_a_record_is_owed_are_their_own_questions():
    """The fourth review's N1 (OwedAnswers.tla vagueConsent): while the weather record is
    owed, the caller asks about Toy Joy, the bot offers to check, and the caller answers
    in a few words -- consent, or a short question. Each round is its own: its cut
    telling is a record of its own, for the rest of the session."""
    for words in ["Yes, please.", "Sure, go ahead.", "Please do.", "When do they close?",
                  "What time is it?", "And the day after?"]:
        b, _, _ = sync_book()
        msgs = await _owed_weather(b)
        msgs += [{"role": "user", "content": "Also, is Toy Joy on Burnet open today?"}]
        ask = Reply(owed.COMMIT)
        b.noted(ask, ("w1",), msgs)
        offer = "I'm not sure of their hours. Want me to check?"
        b.settle(ask, offer, cut=False, audio=True, text=offer)
        msgs = _commit_calls(b, msgs + [{"role": "assistant", "content": offer}], words, "h1")
        msgs += round_msgs(words, '{"results": [{"snippet": "Toy Joy hours 10-7"}]}', cid="h1")[1:]
        p = Reply(owed.POST)
        b.noted(p, ("w1",), msgs)
        b.settle(p, "So,", cut=True, audio=True, text="So, Toy Joy is open today from ten to seven.")
        assert sorted(r.key for r in b.owed()) == ["h1", "w1"], words


async def test_a_re_lookup_is_the_turn_right_after_the_records_cut():
    """The second review's finding 5 (ctx-172607): the weather telling was cut by "Hold
    on, hold on.", and the reply to that very turn called web_fetch; the fetched
    answer's telling was cut too. A turn right after the cut, in words with no terms of
    their own: the round is the weather record's re-lookup -- no second record with
    "Hold on, hold on." as its question, its cut evidence for the first. Under two owed
    records, of the one cut last. One turn only: the same words a turn later are their
    own question. (Cut twice -- the weather telling, then the re-lookup's -- the weather
    record ends dropped: Owed.tla BoundedTellings, #231.)"""
    b, _, _ = sync_book()
    msgs = await _owed_weather(b)
    msgs = _commit_calls(b, msgs, "Hold on, hold on.", "call-wf")
    msgs += round_msgs(result='{"content": "Tomorrow: high 72."}', cid="call-wf",
                       tool="web_fetch", text="I'm still pulling the details.")[1:]
    told = Reply(owed.POST)
    b.noted(told, ("w1",), msgs)
    assert told.fresh == (), "the re-lookup's result was an answer of its own"
    b.settle(told, "Tomorrow in Austin should be warm and", cut=True, audio=True,
             text="Tomorrow in Austin should be warm and dry, high near seventy-two.")
    assert [(k, r.request, r.state) for k, r in b._records.items()] == [
        ("w1", W_REQ, DROPPED)], "a second record, or the re-lookup's cut not the weather's"
    # Two owed records: the turn right after the second's cut re-looks it up.
    b, _, _ = sync_book()
    msgs = await _owed_weather(b)
    msgs += round_msgs(cid="t1")
    b.settle(answer_reply(b, msgs), "There's a", cut=True, audio=True, text=TOY)
    msgs = _commit_calls(b, msgs + [{"role": "assistant", "content": "There's a"}], "Hold on.", "f1")
    msgs += round_msgs(result='{"content": "Toy Joy, 5501 Burnet."}', cid="f1", tool="web_fetch")[1:]
    p = Reply(owed.POST)
    b.noted(p, ("w1", "t1"), msgs)
    assert p.fresh == () and [r.key for r in b.owed()] == ["w1", "t1"]
    # Right after the cut, words of their own are a question of their own (case C).
    b, _, _ = sync_book()
    msgs = await _owed_weather(b)
    msgs = _commit_calls(b, msgs, T_REQ, "t1")
    msgs += round_msgs(T_REQ, T_RESULT, cid="t1")[1:]
    p = Reply(owed.POST)
    b.noted(p, ("w1",), msgs)
    assert p.fresh == ("t1",)
    # A turn later the same words are a question of their own.
    b, _, _ = sync_book()
    msgs = await _owed_weather(b)
    msgs += [{"role": "user", "content": "Thanks."}]
    thanks = Reply(owed.COMMIT)
    b.noted(thanks, ("w1",), msgs)
    b.settle(thanks, "Sure!", cut=False, audio=True, text="Sure!")
    msgs = _commit_calls(b, msgs + [{"role": "assistant", "content": "Sure!"}], "Hold on.", "f1")
    msgs += round_msgs(result='{"content": "Toy Joy, 5501 Burnet."}', cid="f1", tool="web_fetch")[1:]
    p = Reply(owed.POST)
    b.noted(p, ("w1",), msgs)
    assert p.fresh == ("f1",)


async def test_a_re_lookups_chain_stays_the_re_lookup():
    """The fifth review's J3: "Hold on, hold on." right after the weather's cut starts a
    re-lookup (web_search), whose reply calls web_fetch. The re-lookup is passed on to
    the call its reply chains: the fetch is no answer to "Hold on, hold on.", and its
    telling, cut, is evidence for the weather record, not a second record (its second cut
    telling: dropped, #231)."""
    b, _, _ = sync_book()
    msgs = await _owed_weather(b)
    msgs = _commit_calls(b, msgs, "Hold on, hold on.", "s2")
    msgs += round_msgs(result='{"results": []}', cid="s2")[1:]
    p2 = Reply(owed.POST)
    b.noted(p2, ("w1",), msgs)
    p2.calls = 1
    b.called(p2, ["f3"])
    b.settle(p2, None, cut=False, audio=False, text="")
    msgs += round_msgs(result='{"content": "Tomorrow: high 74."}', cid="f3", tool="web_fetch")[1:]
    p3 = Reply(owed.POST)
    b.noted(p3, ("w1",), msgs)
    assert p3.fresh == ()
    b.settle(p3, "Tomorrow in", cut=True, audio=True,
             text="Tomorrow in Austin should be warm and dry, with a high near seventy-four.")
    assert [(k, r.request, r.state) for k, r in b._records.items()] == [("w1", W_REQ, DROPPED)]


async def test_a_late_settle_opens_no_re_lookup_turn():
    """The fifth review's J8: the post-tool reply's settle is late, and the caller's turn
    right after its cut ("Hold on.") rendered before it. The window opens only if no
    caller turn has rendered since the cut, so the NEXT turn's round ("What time is
    it?" -- or any words) is its own question."""
    b, _, _ = sync_book()
    msgs = round_msgs(W_REQ, W_RESULT, cid="w1")
    p = answer_reply(b, msgs)
    p.claimed = True
    await b.settled(timeout=0.05)
    msgs += [{"role": "assistant", "content": "Tomorrow in"}, {"role": "user", "content": "Hold on."}]
    c = answer_reply(b, msgs, owed.COMMIT)
    b.settle(c, None, cut=False, audio=False, text="")
    b.settle(p, "Tomorrow in", cut=True, audio=True, text=W_TOLD)
    assert [r.key for r in b.owed()] == ["w1"]
    msgs += [{"role": "assistant", "content": "Sure."}, {"role": "user", "content": "Okay."}]
    c2 = Reply(owed.COMMIT)
    b.noted(c2, ("w1",), msgs)
    assert c2.relook is None, "a late settle opened the re-lookup turn a turn late"


async def test_a_telling_that_calls_again_is_no_record_and_its_chain_is_one_answer():
    """Position only (formal/README.md, the accepted degradations): "There's a Toy Joy at
    5501 Burnet. Let me get their hours." + web_fetch calls again, so it settles
    nothing -- cut, no record; the answer's next reply settles it. "Let me get their
    hours." + web_fetch heard: the chain's result comes next, and the reply after it
    settles both results as one answer."""
    b, _, _ = sync_book()
    told = answer_reply(b, round_msgs())
    told.calls = 1
    b.settle(told, "There's a", cut=True, audio=True,
             text="There's a Toy Joy at 5501 Burnet Road. Let me get their hours.")
    assert b.owed() == []
    again = answer_reply(b, round_msgs() + [{"role": "user", "content": "Sorry, go on."}],
                         owed.COMMIT)
    b.settle(again, "There's a", cut=True, audio=True, text=TOY)
    assert [r.key for r in b.owed()] == ["call-ws"]
    b, _, _ = sync_book()
    msgs = round_msgs()
    line = answer_reply(b, msgs)
    line.calls = 1
    b.called(line, ["call-wf"])
    b.settle(line, "Let me get their hours.", cut=False, audio=True, text="Let me get their hours.")
    assert b.owed() == []
    msgs += round_msgs(result='{"content": "Hours: 10am to 9pm daily."}', cid="call-wf",
                       tool="web_fetch", text="Let me get their hours.")[1:]
    both = answer_reply(b, msgs)
    assert both.fresh == ("call-ws", "call-wf"), both.fresh
    b.settle(both, "Toy Joy", cut=True, audio=True,
             text="Toy Joy on Burnet Road is open from ten to nine every day.")
    rec = b.owed()[0]
    assert rec.ids == ("call-ws", "call-wf") and rec.key == "call-ws"


async def test_two_sync_answers_asked_with_the_same_words_are_two_records():
    """Round 1's finding 5 (repro case C): keyed by the round's call ids, not the words --
    two answers to "Yes, please." were one record, the second silently replacing the
    first."""
    b, _, _ = sync_book()
    for cid, result, text, heard in [
            ("call-1", '{"results": [{"snippet": "The pharmacy on Lamar closes at 9pm."}]}',
             "The pharmacy on Lamar closes at nine tonight.", "The pharmacy"),
            ("call-2", '{"results": [{"snippet": "Austin tomorrow: warm, high 72, low 55."}]}',
             "Tomorrow looks warm with highs near seventy-two.", "Tomorrow")]:
        r = answer_reply(b, round_msgs("Yes, please.", result, cid=cid))
        b.settle(r, heard, cut=True, audio=True, text=text)
    assert [r.key for r in b.owed()] == ["call-1", "call-2"], [r.key for r in b.owed()]


async def test_a_round_nobody_asked_for_is_no_record_of_theirs():
    """Round 1's finding 6: the request is the latest user message of the round, and ""
    when the brain's own notice or a wake cue started it (a client note's reaction, the
    greeting) -- never an older, unrelated caller line. A caller's round after it ends
    it, and its own cut is the caller's record (the third review's finding 4)."""
    notice = ([{"role": "user", "content": "What's the weather like?"},
               {"role": "assistant", "content": "It's sunny and warm."},
               {"role": "user", "content": f"{SYSTEM_NOTICE_TAG}\nThe user opened the map."}]
              + round_msgs()[1:])
    assert owed.new_results(notice, {}) == [("call-ws", "web_search", "", "")]
    b, _, _ = sync_book()
    b.settle(answer_reply(b, notice), "There's a", cut=True, audio=True, text=TOY)
    assert b.owed() == []
    b, _, _ = sync_book()
    b.settle(answer_reply(b, notice), None, cut=True, audio=False, text=None)
    msgs = notice + round_msgs(W_REQ, W_RESULT, cid="w1")
    p = answer_reply(b, msgs)
    assert p.fresh == ("w1",)
    b.settle(p, "Tomorrow in Austin looks", cut=True, audio=True, text=W_TOLD)
    assert [(r.key, r.request) for r in b.owed()] == [("w1", W_REQ)]


async def test_a_late_settle_reads_the_live_book():
    """The second review's finding 4 (repro_late_settle; OwedAnswers.tla lateReplace,
    lateNoEvidence): the post-tool reply P is cut, the readers' wait runs out, and the
    caller's turn C renders with the same open answer. (a) C tells it in full: P's late
    cut makes no record. (b) C is cut too and makes the record, its re-offer spent: P's
    late cut neither replaces it nor resets its re-offer. (c) P's late settle makes the
    record while C plays: C's full telling closes it."""
    async def scenario(c_end, p_first=False):
        b, _, gate = sync_book(reoffer_quiet_s=0.05)
        b.gate.quiet = 99.0
        p = answer_reply(b, round_msgs())
        p.claimed = True
        await b.settled(timeout=0.05)
        ctx2 = round_msgs() + [{"role": "assistant", "content": "There's a"},
                               {"role": "user", "content": "Sorry, go on?"}]
        c = answer_reply(b, ctx2, owed.COMMIT)
        assert c.fresh == ("call-ws",)
        if p_first:
            b.settle(p, "There's a", cut=True, audio=True, text=TOY)
        c_end(b, c)
        await asyncio.sleep(0.4)
        if not p_first:
            b.settle(p, "There's a", cut=True, audio=True, text=TOY)
            await asyncio.sleep(0.4)
        return b, gate

    b, gate = await scenario(lambda b, c: b.settle(c, TOY, cut=False, audio=True, text=TOY))
    assert b.owed() == [] and gate.asked == [], "(a) a told answer was recorded late"
    b, gate = await scenario(lambda b, c: b.settle(c, "There's a Toy", cut=True, audio=True,
                                                   text=TOY))
    assert [(r.key, r.reoffers) for r in b.owed()] == [("call-ws", 1)]
    assert gate.asked == [(["call-ws"], "reoffer")], "(b) a second re-offer"
    b, gate = await scenario(lambda b, c: b.settle(c, TOY, cut=False, audio=True, text=TOY),
                             p_first=True)
    assert b.owed() == [] and b.record("call-ws").state == CLOSED and gate.asked == [], "(c)"


async def test_a_settle_timeout_still_records_a_cut_sync_answer():
    """Round 1's finding 7 (repro case D): past the bound the readers go on, and the sync
    reply the ledger has still settles at its end -- its cut is still a record (errs
    owed). Before, the timeout settled it as heard nothing and its answer was lost."""
    b, _, _ = sync_book()
    r = answer_reply(b, round_msgs())
    r.claimed = True
    await b.settled(timeout=0.05)
    assert b.is_settled() and not r.settled and b.owed() == []
    b.settle(r, "There's a Toy Joy store at", cut=True, audio=True, text=TOY)
    assert [x.key for x in b.owed()] == ["call-ws"]


async def test_a_reply_that_put_a_call_out_holds_no_render():
    """Round 1's finding 9 (repro case B): the next round's request waited up to
    SETTLE_WAIT_S for a reply that called again, though its round's answer comes after
    it and a cut of it cancels the call. One whose request carried the note is still
    waited for: its telling is evidence."""
    b, ctx, _ = sync_book()
    r = answer_reply(b, round_msgs())
    r.calls = 1
    b.called(r, ["call-wf"])
    assert b.is_settled(), "the next round's render would wait for the line"
    b2, ctx2, _ = book()
    b2.land(HN_REQ, HN_RAW, "call-hn")
    noted = noted_reply(b2, "caller")
    noted.calls = 1
    b2.called(noted, ["call-x"])
    assert not b2.is_settled(), "a reply carrying the note stopped being evidence"


async def test_only_an_open_answer_is_owed():
    """A reply with no open answer in the book (a commit's own exchange) is no record;
    one that played through is none either."""
    b, _, _ = sync_book()
    commit = answer_reply(b, [{"role": "user", "content": "Tell me about Toy Joy."}], owed.COMMIT)
    b.settle(commit, "There's a", cut=True, audio=True, text=TOY)
    assert b.owed() == []
    played = answer_reply(b, round_msgs())
    b.settle(played, TOY, cut=False, audio=True, text=TOY)
    assert b.owed() == [], "an answer that played through was made a record"


# =============================================================== the room's sleep


async def test_the_records_sleep_and_wake_with_the_conversation():
    store = wake_gate.MicConversation()
    b, ctx, _ = book()
    b.land(HN_REQ, HN_RAW, "call-hn")
    b.record("call-hn").heard_quote = LEAD_IN
    g = wake_gate.WakeGate(["hey teaport"], asleep=False, store=store)
    g.context, g.owed = ctx, b
    g.ended()
    assert store.records and store.records[0]["key"] == "call-hn"

    b2, ctx2, _ = book(msgs=[{"role": "system", "content": "persona"}])
    g2 = wake_gate.WakeGate(["hey teaport"], asleep=True, store=store)
    g2.context, g2.owed = ctx2, b2
    pushed = []

    async def push(f):
        pushed.append(f)
    await g2.final("hey teaport, I'm ready", push)
    rec = b2.record("call-hn")
    assert rec is not None and rec.state == OWED and rec.heard_quote == LEAD_IN
    note = render(ctx2.get_messages() + [{"role": "user", "content": "I'm ready"}],
                  b2.owed(), "caller")
    assert any("Tesla Roadster" in (m.get("content") or "") for m in note
               if isinstance(m.get("content"), str) and m["content"].startswith(SYSTEM_NOTICE_TAG))


# =============================================================== the settle feed

def _audio(secs, sr=24000):
    return TTSAudioRawFrame(b"\x00\x00" * int(secs * sr), sr, 1)


def _word(s, pts_s):
    f = TTSTextFrame(s, aggregated_by=AggregationType.WORD)
    f.pts = int(pts_s * 1e9)
    return f


TTS = object()   # the session's TTS, as the ledger is built with it: frames sighted there


async def _ledger(seq, reply, tts=None):
    """A ledger fed `seq`; with `tts`, built as the session builds it and every frame
    sighted at the TTS (a reply's synthesis is over only at its own TTSStoppedFrame)."""
    ledger = TranscriptLedger(tts=tts)
    got = []
    ledger.on_reply_end = lambda r, heard, *, cut, audio, text, rest: got.append(
        (r, heard, cut, audio, text, rest))
    start = LLMFullResponseStartFrame()
    start.owed_reply = reply
    ledger.feed = lambda more: _feed_ledger(ledger, more, tts)
    await ledger.feed([(start, 0.0)] + seq)
    return ledger, got


async def _feed_ledger(ledger, seq, tts):
    for f, t in seq:
        await ledger.on_process_frame(SimpleNamespace(frame=f, timestamp=int(t * 1e9),
                                                      processor=tts))


TELLING = "Tesla Roadster is the top story on Hacker News right now, posted by shekhar101."


async def test_the_feed_reads_the_pts_prefix_not_the_ledgers_heard_text():
    """ow_ledgerMax: the ledger's heard_text is the LONGER of the pts prefix and an
    audio-fraction estimate; the record must read the pts prefix only."""
    reply = Reply("caller")
    ledger, got = await _ledger([
        (LLMTextFrame(TELLING), 0.0), (LLMFullResponseEndFrame(), 0.0),
        (TTSStartedFrame(), 1.0), (_audio(3.0), 1.0), (BotStartedSpeakingFrame(), 1.0),
        (_word("Tesla", 1.1), 1.05), (_word("Roadster", 1.6), 1.05), (_word("is", 1.9), 1.05),
        (InterruptionFrame(), 1.7)], reply)
    u = [e for e in ledger.events if e.speaker == "assistant"][-1]
    assert "Roadster" in u.heard_text, f"the control: the estimate reads more ({u.heard_text!r})"
    assert got == [(reply, "Tesla", True, True, TELLING, TELLING[len("Tesla "):])], got


async def test_a_reply_that_played_through_settles_at_its_own_window_close():
    """ow_lagSettle: at the BotStopped its own audio played out in, not at the next bot
    activity (the 2026-09-11 14:23 loss)."""
    reply = Reply("caller")
    _, got = await _ledger([
        (LLMTextFrame(TELLING), 0.0), (LLMFullResponseEndFrame(), 0.0),
        (TTSStartedFrame(), 1.0), (_audio(3.0), 1.0), (TTSStoppedFrame(), 1.0),
        (BotStartedSpeakingFrame(), 1.0), (BotStoppedSpeakingFrame(), 4.0)], reply)
    assert got == [(reply, TELLING, False, True, TELLING, None)], got


def _ctx(frame, ctx):
    frame.context_id = ctx
    return frame


async def test_a_bot_stop_mid_reply_settles_nothing():
    """The transport's 3 s idle fallback sends BotStoppedSpeaking when the TTS stalls
    mid-reply: the reply is not over until its synthesis is done and all of it played.
    Settled there, it would close on words not yet spoken (ClosedOnEvidence)."""
    reply = Reply("caller")
    ledger, got = await _ledger([
        (LLMTextFrame(TELLING), 0.0), (LLMFullResponseEndFrame(), 0.0),
        (TTSStartedFrame(context_id="r"), 1.0), (_ctx(_audio(1.0), "r"), 1.0),
        (BotStartedSpeakingFrame(), 1.0), (BotStoppedSpeakingFrame(), 5.0)], reply, TTS)
    assert got == [], f"settled on a stall: {got}"
    await ledger.feed([(_ctx(_audio(1.0), "r"), 6.0), (TTSStoppedFrame(context_id="r"), 6.0),
                       (BotStartedSpeakingFrame(), 6.0), (BotStoppedSpeakingFrame(), 7.0)])
    assert got == [(reply, TELLING, False, True, TELLING, None)], got


async def test_a_filler_lines_end_settles_nothing():
    """A tool-ack (append_to_context=False) plays first, the reply queued behind it: the
    transport's stop at the filler's end is not the reply's (the gate's one-context
    watch this replaced took whatever context came last)."""
    reply = Reply("caller")
    ledger, got = await _ledger([
        (LLMTextFrame(TELLING), 0.0), (LLMFullResponseEndFrame(), 0.0),
        (TTSStartedFrame(context_id="f", append_to_context=False), 1.0),
        (_ctx(_audio(1.0), "f"), 1.0), (TTSStoppedFrame(context_id="f"), 1.0),
        (TTSStartedFrame(context_id="r"), 1.0), (_ctx(_audio(1.0), "r"), 1.0),
        (BotStartedSpeakingFrame(), 1.0), (BotStoppedSpeakingFrame(), 2.0)], reply, TTS)
    assert got == [], f"the filler's end settled the reply: {got}"
    await ledger.feed([(TTSStoppedFrame(context_id="r"), 2.0),
                       (BotStoppedSpeakingFrame(), 3.0)])
    assert got == [(reply, TELLING, False, True, TELLING, None)], got


async def test_a_reply_cut_after_its_last_word_was_heard_to_its_end():
    """Every word's pts before the cut: the reply heard to its end (Owed.tla g = "all"
    for a cut), which closes a failure the way playing through does."""
    reply = Reply("run")
    _, got = await _ledger([
        (LLMTextFrame("It timed out."), 0.0), (LLMFullResponseEndFrame(), 0.0),
        (TTSStartedFrame(), 1.0), (_audio(3.0), 1.0), (BotStartedSpeakingFrame(), 1.0),
        (_word("It", 1.1), 1.05), (_word("timed", 1.3), 1.05), (_word("out.", 1.5), 1.05),
        (InterruptionFrame(), 2.5)], reply)
    assert got == [(reply, "It timed out.", False, True, "It timed out.", None)], got


async def test_a_reply_with_no_text_settles_as_no_audio():
    reply = Reply("run")
    _, got = await _ledger([(LLMFullResponseEndFrame(), 0.0)], reply)
    assert got == [(reply, None, False, False, "", None)]


async def test_a_reply_cut_before_its_tts_opened_was_heard_nothing():
    """#79: the cut came while the TTS was still gathering its first clause."""
    reply = Reply("run")
    _, got = await _ledger([(LLMTextFrame("Tesla Roadster is"), 0.0),
                            (InterruptionFrame(), 0.5)], reply)
    assert got == [(reply, None, True, False, None, None)], got


async def test_a_reply_cut_mid_stream_settles_its_heard_prefix_and_no_text():
    """The ledger's `text` is the reply's whole text once its stream ended, and None when
    it was cut before that, its audio already playing (Owed.tla STREAMCUT): the parts so
    far are a fragment, not the answer a cut telling is owed as (partialRecord)."""
    reply = Reply(owed.POST)
    _, got = await _ledger([
        (LLMTextFrame("Tomorrow in Austin looks warm "), 0.0),
        (TTSStartedFrame(), 0.5), (_audio(3.0), 0.5), (BotStartedSpeakingFrame(), 0.5),
        (_word("Tomorrow", 0.6), 0.55), (_word("in", 1.0), 0.55),
        (LLMTextFrame("with highs near"), 0.7), (InterruptionFrame(), 0.9)], reply)
    assert got == [(reply, "Tomorrow", True, True, None, None)], got


async def test_a_reply_whose_end_reached_the_tts_before_the_cut_is_no_fragment():
    """2026-10-24 00:24:26 (#211): a one-sentence answer's End was pushed to the TTS 0.5 s
    before a one-word thank-you cut it at its first word, but the TTS, synthesizing, had
    not read it: the ledger read a cut mid-stream, no record, and the answer was lost. The End at the
    TTS's door ends the stream: the cut has its whole text and its rest; and the gist
    judge is asked then, not when the TTS gets there."""
    tts, reply, told = TTS, Reply(owed.POST), []
    text = "The museum's director is Priya Okafor, who took over in March."
    ledger = TranscriptLedger(tts=tts)
    got = []
    ledger.on_reply_end = lambda r, heard, *, cut, audio, text, rest: got.append(
        (r, heard, cut, audio, text, rest))
    ledger.on_reply_text = lambda r, t: told.append((r, t))
    start = LLMFullResponseStartFrame()
    start.owed_reply = reply
    parts = [LLMTextFrame("The museum's director is Priya Okafor, "),
             LLMTextFrame("who took over in March.")]
    for f in [start, *parts, LLMFullResponseEndFrame()]:     # the guard pushes it all
        await ledger.on_push_frame(SimpleNamespace(frame=f, source=None, destination=tts))
    assert told == [(reply, text)], told
    await _feed_ledger(ledger, [
        (start, 0.0), (parts[0], 0.0),                       # the TTS has read this far
        (TTSStartedFrame(context_id="r"), 0.5), (_ctx(_audio(3.0), "r"), 0.5),
        (BotStartedSpeakingFrame(), 0.5), (_ctx(_word("The", 0.6), "r"), 0.55),
        (_ctx(_word("museum's", 1.0), "r"), 0.55), (InterruptionFrame(), 0.9)], tts)
    assert got == [(reply, "The", True, True, text, text[len("The "):])], got
    # Cut while it was still being pushed: a fragment, as before.
    ledger2 = TranscriptLedger(tts=tts)
    got2 = []
    ledger2.on_reply_end = lambda r, heard, *, cut, audio, text, rest: got2.append(text)
    start2 = LLMFullResponseStartFrame()
    start2.owed_reply = Reply(owed.POST)
    for f in (start2, parts[0]):
        await ledger2.on_push_frame(SimpleNamespace(frame=f, source=None, destination=tts))
    await _feed_ledger(ledger2, [
        (start2, 0.0), (parts[0], 0.0), (TTSStartedFrame(context_id="s"), 0.5),
        (_ctx(_audio(3.0), "s"), 0.5), (BotStartedSpeakingFrame(), 0.5),
        (_ctx(_word("The", 0.6), "s"), 0.55), (InterruptionFrame(), 0.9)], tts)
    assert got2 == [None], got2


# =============================================================== the ledger into the book (#79)
#
# The two halves above and in the book's tests pin a cut before the TTS opened one at a
# time (test_a_reply_cut_before_its_tts_opened_was_heard_nothing, the ledger's call;
# test_a_run_that_ends_without_closing_arms_the_reoffer, a settle by hand). These chain
# the real ledger into the real book, so neither half can drift from the other (#313).

async def landing_run():
    """A consult landed and its landing run rendered, the ledger wired to the book as the
    session wires them. The wiring is inline in build_agent_session, not factored out, so
    this mirrors it:
      - agent_session.build_agent_session: `ledger = TranscriptLedger(tts=tts,
        output=transport_output)`, `owed = Owed(context, gate=followup_gate, ...)` (the
        gate here is book()'s FakeGate), `ledger.on_reply_text = owed.reply_text` and
        `ledger.on_reply_end = owed.settle`;
      - services.BoundedOpenAILLMService, the run's request: process_frame's
        `owed_mod.Reply(frame.purpose, frame.keys)` for the gate's RunFrame,
        _open_stream's `self.owed.view(...)`, _rendered's `self.owed.noted(reply, noted,
        context.get_messages())`, and push_frame's `frame.owed_reply = reply` on the
        completion's Start.
    Returns (book, ctx, gate, ledger, start): `start` is the run's Start, its reply on it."""
    b, ctx, gate = book(reoffer_quiet_s=0.05)
    ledger = TranscriptLedger(tts=TTS)
    ledger.on_reply_text = b.reply_text
    ledger.on_reply_end = b.settle
    b.land(HN_REQ, HN_RAW, "call-hn")
    assert gate.asked == [(["call-hn"], owed.RUN)], gate.asked
    gate.asked.clear()
    reply = Reply(owed.RUN, ("call-hn",))
    _, noted = await b.view(ctx, reply.kind, reply.keys)
    b.noted(reply, noted, ctx.get_messages())
    assert noted == ("call-hn",) and not b.is_settled(), "the run carries the note, unsettled"
    start = LLMFullResponseStartFrame()
    start.owed_reply = reply
    return b, ctx, gate, ledger, start


# What the session's TTS is handed: the LLM stream and the interruption.
_INTO_TTS = (LLMFullResponseStartFrame, LLMTextFrame, LLMFullResponseEndFrame,
             InterruptionFrame)


async def pushed_to_tts(ledger, frames):
    """`frames` handed to the TTS (the ledger's on_push_frame), not yet read by it."""
    for f in frames:
        await ledger.on_push_frame(SimpleNamespace(frame=f, source=None, destination=TTS))


async def at_the_tts(ledger, seq):
    """`seq` as the session's ledger sights it: a frame bound for the TTS (the LLM
    stream, an interruption) pushed to it and then read there, once; the TTS's own frames
    as they pass."""
    for f, t in seq:
        if isinstance(f, _INTO_TTS):
            await pushed_to_tts(ledger, [f])
        await _feed_ledger(ledger, [(f, t)], TTS)


async def owed_and_reoffered_once(b, ctx, gate, status=owed.NOT_HEARD, cuts=0):
    """Once the run's reply has settled (any verdict it waits for in): the record is still
    owed with its re-offer armed, the caller's next request carries the note saying
    `status`, and the quiet line asks for the re-offer exactly once (the lull, waited on
    until it ends: once it has asked, nothing is due)."""
    rec = b.record("call-hn")
    await judged(b)
    assert b.is_settled(), "the run's reply never settled"
    assert (rec.state, rec.missed, rec.cuts) == (OWED, True, cuts), (rec.state, rec.missed,
                                                                     rec.cuts)
    ctx.add_message({"role": "user", "content": "Sorry, what was that?"})
    view, keys = await b.view(ctx, owed.COMMIT)
    note = view.get_messages()[-2]["content"]
    assert keys == ("call-hn",) and note == measured_note(status), note
    # Neither the cut nor the render asked for a run itself (a second landing run, an early
    # re-offer). This runs before the lull's first tick, so it does not test the lull's
    # wait for quiet: test_the_lull_waits_for_quiet_and_for_the_settle does.
    assert gate.asked == [], f"the cut or the render asked for a run: {gate.asked}"
    gate.quiet = 1.0
    done, _ = await asyncio.wait({b._lull}, timeout=10.0)
    assert done, f"the lull still running after 10 s, asked {gate.asked}"
    assert gate.asked == [(["call-hn"], owed.REOFFER)], gate.asked
    assert rec.state == OWED and rec.reoffers == 1, (rec.state, rec.reoffers)


async def test_a_run_cut_before_its_tts_opened_stays_owed_and_is_reoffered_once():
    """#79 end to end (Owed.tla CutGot(s, "gen") = {"nothing"}): the landing run is cut
    after its first token, while the TTS is still gathering its first clause -- no
    context opened. The ledger settles it heard nothing, and the book keeps the record
    owed and unquoted, with no cut telling counted: the caller's next request says they
    have NOT heard it, and the quiet line re-offers it once."""
    b, ctx, gate, ledger, start = await landing_run()
    await at_the_tts(ledger, [(start, 0.0), (LLMTextFrame("Tesla Roadster is"), 0.0),
                              (InterruptionFrame(), 0.12)])
    assert b.record("call-hn").heard_quote == "", b.record("call-hn").heard_quote
    await owed_and_reoffered_once(b, ctx, gate)


async def test_a_run_cut_while_queued_for_its_tts_context_stays_owed_and_is_reoffered_once():
    """#79's other branch (_interrupt's queue): the run's whole stream reached the TTS, its
    End read there, but no context had opened for it when the cut came. The ledger
    settles it heard nothing, with its whole text, and the book keeps the record owed,
    unquoted, with no cut telling: the same outcome as a run cut while streaming."""
    b, ctx, gate, ledger, start = await landing_run()
    await at_the_tts(ledger, [(start, 0.0), (LLMTextFrame(TELLING), 0.0),
                              (LLMFullResponseEndFrame(), 0.05), (InterruptionFrame(), 0.12)])
    assert b.record("call-hn").heard_quote == "", b.record("call-hn").heard_quote
    await owed_and_reoffered_once(b, ctx, gate)


async def test_a_run_whose_start_the_cut_overtook_is_settled_at_the_readers_bound():
    """#79, the interruption overtaking the run's Start: the Start and its first token
    were handed to the TTS, which never read them, so the ledger never claims the reply.
    The readers' bounded wait (Owed.settled) gives up and settles it heard nothing: the
    same outcome as a cut the ledger saw. The bound is settled()'s `timeout` (its
    default, SETTLE_WAIT_S, is bound at its def), shortened here as
    test_a_reply_that_never_settles_holds_one_render_not_every_one does."""
    b, ctx, gate, ledger, start = await landing_run()
    await pushed_to_tts(ledger, [start, LLMTextFrame("Tesla Roadster is")])
    await at_the_tts(ledger, [(InterruptionFrame(), 0.12)])
    assert not b.is_settled(), "the ledger settled a reply it never read"
    await b.settled(timeout=0.05)
    assert b.record("call-hn").heard_quote == "", b.record("call-hn").heard_quote
    await owed_and_reoffered_once(b, ctx, gate)


async def test_a_run_cut_after_its_first_words_keeps_what_was_heard():
    """The control: the same run, but its TTS context opened and played "Tesla Roadster"
    before the cut. The ledger settles that prefix, audible, and the book follows the
    heard-prefix rules: still owed, quoted, one cut telling (#231), the caller's next
    request says what they heard, and the quiet line re-offers it once."""
    b, ctx, gate, ledger, start = await landing_run()
    await at_the_tts(ledger, [
        (start, 0.0), (LLMTextFrame("Tesla Roadster is"), 0.0),
        (TTSStartedFrame(context_id="r"), 0.05), (_ctx(_audio(2.0), "r"), 0.05),
        (BotStartedSpeakingFrame(), 0.05), (_ctx(_word("Tesla", 0.1), "r"), 0.06),
        (_ctx(_word("Roadster", 0.4), "r"), 0.06), (_ctx(_word("is", 0.9), "r"), 0.06),
        (InterruptionFrame(), 0.7)])
    assert b.record("call-hn").heard_quote == "Tesla Roadster", b.record("call-hn").heard_quote
    await owed_and_reoffered_once(
        b, ctx, gate, cuts=1,
        status="They heard only \"Tesla Roadster\" before they spoke, which is not the whole "
               "answer.")



# =============================================================== the decline, cut tellings (#231)

class FakeDecline(FakeJudge):
    """The decline check (Owed.decline), scripted as FakeJudge: called with (question,
    heard, rest, words); True DECLINED, False WANTED."""

    async def __call__(self, question, heard, rest, words):
        self.calls.append((question, heard, rest, words))
        if self.release is not None:
            await self.release.wait()
        if self.error is not None:
            raise self.error
        return self.verdict


CUT_AT = "Tesla Roadster is the top"


def cut_telling(decline, judge=None, heard=CUT_AT):
    """A record told by the caller's turn and cut after `heard`: the cut judge keeps it
    owed (OWED), so the words that cut it are what decides."""
    b, ctx, gate = book(judge=judge or FakeJudge(False), gist=FakeGist(True), decline=decline)
    b.land(HN_REQ, HN_RAW, "call-hn")
    text = TELLING if TELLING.startswith(heard) else f"{heard} {TELLING}"
    cut(b, noted_reply(b, "caller"), heard, text)
    return b, ctx, gate


def says(ctx, words):
    ctx.add_message({"role": "user", "content": words})


async def test_a_dismissal_at_the_cut_declines_the_record():
    """Owed.tla Decline, NoNoteAfterDecline (ow_noDecline: 10-25, \"Great, that's all I
    needed\" and the rest re-told into unrelated turns): the caller's words when they cut
    a telling are read before the next render; DECLINED ends the record, and that render
    and every one after carry no note. Its tool result stays."""
    decline = FakeDecline(True)
    b, ctx, _ = cut_telling(decline)
    await judged(b)
    rec = b.record("call-hn")
    assert rec.state == OWED and rec.cuts == 1 and rec.decline is not None
    says(ctx, "Great, that's all I needed.")
    view, keys = await b.view(ctx, owed.COMMIT)
    assert rec.state == owed.DECLINED and keys == () and view is ctx, (rec.state, keys)
    question, heard, rest, words = decline.calls[0]
    assert question == rec.asked and heard == CUT_AT and words == "Great, that's all I needed."
    assert rest == _unheard(TELLING, CUT_AT), rest
    assert "Tesla Roadster" in json.dumps(ctx.get_messages()), "the tool result went"
    says(ctx, "How does a heat pump work?")
    assert (await b.view(ctx, owed.COMMIT))[1] == () and len(decline.calls) == 1


async def test_words_that_want_the_rest_keep_it_owed():
    """WANTED -- or no verdict, an error, a timeout (DECMISS: errs owed, as before #231)
    -- keeps the record owed, and the render carries the note."""
    for decline in (FakeDecline(False), FakeDecline(None), FakeDecline(error=RuntimeError("x")),
                    None):
        b, ctx, _ = cut_telling(decline)
        await judged(b)
        says(ctx, "Wait, what was that?")
        _, keys = await b.view(ctx, owed.COMMIT)
        assert keys == ("call-hn",) and b.record("call-hn").state == OWED, decline
        assert b.record("call-hn").decline is None, "read once"


async def test_the_render_waits_for_the_decline_check():
    """The user's choice (2026-10-27; ow_declineAfter): the reply to a dismissal must not
    carry the note, so the render holds until the check answers -- bounded by
    SETTLE_WAIT_S."""
    release = asyncio.Event()
    b, ctx, _ = cut_telling(FakeDecline(True, release=release))
    await judged(b)
    says(ctx, "Never mind, I'll look it up myself.")
    render = asyncio.create_task(b.view(ctx, owed.COMMIT))
    await asyncio.sleep(0.05)
    assert not render.done(), "rendered before the check answered"
    release.set()
    assert (await render)[1] == () and b.record("call-hn").state == owed.DECLINED
    old, owed.SETTLE_WAIT_S = owed.SETTLE_WAIT_S, 0.05
    try:
        b, ctx, _ = cut_telling(FakeDecline(True, release=asyncio.Event()))
        await judged(b)
        says(ctx, "Forget it.")
        assert (await b.view(ctx, owed.COMMIT))[1] == ("call-hn",), "past the bound: owed"
    finally:
        owed.SETTLE_WAIT_S = old


async def test_the_check_reads_only_what_was_said_after_the_cut():
    """The words are the caller's messages after the cut -- counted, not matched by
    identity: a speculative reply renders a deep copy of the context with the words it
    was started on, and its render is the one the commit adopts."""
    import copy
    decline = FakeDecline(True)
    b, ctx, _ = cut_telling(decline)
    await judged(b)
    spec = LLMContext(copy.deepcopy(ctx.get_messages())
                      + [{"role": "user", "content": "No, I mean the one on Elm Street."}])
    assert (await b.view(spec, owed.COMMIT))[1] == ()
    assert decline.calls[0][3] == "No, I mean the one on Elm Street.", decline.calls


async def test_with_no_words_after_the_cut_the_next_words_are_read():
    """Owed.tla Commit: the turn that cut it committed nothing (an empty final), so the
    check stays due -- a render with no words reads nothing, a run of ours included --
    and the next words the caller commits are read in their place."""
    decline = FakeDecline(False)
    b, ctx, _ = cut_telling(decline)
    await judged(b)
    rec = b.record("call-hn")
    assert (await b.view(ctx, owed.COMMIT))[1] == ("call-hn",)
    assert (await b.view(ctx, owed.RUN, ("call-hn",)))[1] == ("call-hn",)
    assert rec.decline is not None and decline.calls == []
    says(ctx, "Okay, what's the weather tomorrow?")
    await b.view(ctx, owed.COMMIT)
    assert [c[3] for c in decline.calls] == ["Okay, what's the weather tomorrow?"]
    assert rec.decline is None and rec.state == OWED


async def test_a_sync_answer_cut_by_a_dismissal_is_declined():
    """Owed.tla ORIGIN "cut", ow_cutRecordUnread (the review's first finding): a web_search
    answer's record is made AT the cut of its first telling -- the issue's own two cases --
    so that cut is its first cut telling, and the words that made it are read too."""
    decline = FakeDecline(True)
    b, ctx, _ = book(msgs=round_msgs(), answer_tools=ANSWERS, judge=FakeJudge(False),
                     decline=decline)
    r = answer_reply(b, ctx.get_messages())
    heard = "There's a Toy Joy store at"
    b.settle(r, heard, cut=True, audio=True, text=TOY, rest=_unheard(TOY, heard))
    await judged(b)
    rec = b.record("call-ws")
    assert rec is not None and rec.cuts == 1 and rec.decline is not None
    says(ctx, "Great, that's all I needed.")
    assert (await b.view(ctx, owed.COMMIT))[1] == ()
    assert rec.state == owed.DECLINED and decline.calls[0][3] == "Great, that's all I needed."


async def test_a_speculative_render_reads_no_words():
    """The review's second finding: a speculation renders on interim words; read there,
    a verdict on "Great." would stand for the commit's "Great. That's all I needed,
    thanks." So it reads nothing and leaves the check due, and the LLM service adopts no
    speculation while one is due (decline_due): the commit renders and reads."""
    import copy
    decline = FakeDecline(False)
    b, ctx, _ = cut_telling(decline)
    await judged(b)
    spec = LLMContext(copy.deepcopy(ctx.get_messages()) + [{"role": "user", "content": "Great."}])
    assert (await b.view(spec, owed.COMMIT, speculative=True))[1] == ("call-hn",)
    assert decline.calls == [] and b.decline_due()
    says(ctx, "Great. That's all I needed, thanks.")
    decline.verdict = True
    assert (await b.view(ctx, owed.COMMIT))[1] == () and not b.decline_due()
    assert decline.calls[0][3] == "Great. That's all I needed, thanks."


async def test_the_brains_own_cut_counts_nothing():
    """The review's third finding: say_last_line cuts the reply in flight itself (a call
    going on hold): no caller cut it, so it is no cut telling and has no words to read."""
    b, _, _ = book(judge=FakeJudge(False), gist=FakeGist(True), decline=FakeDecline(True))
    b.land(HN_REQ, HN_RAW, "call-hn")
    b.own_cut = True
    cut(b, noted_reply(b, "caller"), CUT_AT, TELLING)
    b.own_cut = False
    await judged(b)
    rec = b.record("call-hn")
    assert rec.state == OWED and rec.cuts == 0 and rec.decline is None


async def test_the_words_after_the_cut_are_counted_from_its_render():
    """The review's fourth finding: the ledger charts the cut on its own task, and the
    cutting words may be committed first. The caller messages are counted when the cut
    reply was rendered, so they still come after."""
    decline = FakeDecline(True)
    b, ctx, _ = book(judge=FakeJudge(False), gist=FakeGist(True), decline=decline)
    b.land(HN_REQ, HN_RAW, "call-hn")
    r = Reply("caller")
    b.noted(r, ("call-hn",), ctx.get_messages())
    says(ctx, "Never mind.")                       # committed before the cut is charted
    cut(b, r, CUT_AT, TELLING)
    await judged(b)
    assert (await b.view(ctx, owed.COMMIT))[1] == ()
    assert decline.calls[0][3] == "Never mind."


async def test_the_lull_reads_a_dismissal_its_request_never_rendered():
    """Owed.tla Decline (the model's counterexample before every reader waited): the
    dismissal is committed, a new turn drops its request and commits nothing, and the
    line goes quiet -- the lull reads the words before its re-offer, and offers nothing."""
    b, ctx, gate = cut_telling(FakeDecline(True))
    await judged(b)
    b._reoffer_quiet_s, gate.quiet = 0.0, 1.0
    rec = b.record("call-hn")
    assert rec.missed, "the cut armed the re-offer"
    says(ctx, "That's fine, you can stop there.")
    b._arm([rec])
    await asyncio.wait_for(b._lull, 2.0)
    assert rec.state == owed.DECLINED, rec.state
    assert [p for _, p in gate.asked if p == owed.REOFFER] == [], gate.asked


async def test_a_telling_cut_twice_is_dropped():
    """Owed.tla `cuts`, BoundedTellings (ow_cutsUncounted: 10-25, five tellings in five
    minutes, four of them cut): a noted telling cut after its audio began counts, and the
    second ends the record dropped -- after the judges' verdicts (they may close it), or
    at once when there is nothing to judge (cut mid-stream). Its tool result stays."""
    b, ctx, _ = cut_telling(FakeDecline(False))
    await judged(b)
    says(ctx, "Uh-huh, go on.")
    await b.view(ctx, owed.COMMIT)
    rec = b.record("call-hn")
    cut(b, noted_reply(b, "caller"), "Tesla Roadster", TELLING)
    await judged(b)
    assert rec.state == DROPPED and rec.cuts == 2, rec.state
    assert (await b.view(ctx, owed.COMMIT))[1] == ()
    # Cut mid-stream (no whole text): no judges, dropped at the settle.
    b, ctx, _ = cut_telling(FakeDecline(False))
    await judged(b)
    rec = b.record("call-hn")
    b.settle(noted_reply(b, "caller"), "Tesla Roadster", cut=True, audio=True, text=None,
             rest=None)
    assert rec.state == DROPPED
    # Heard at the second cut: the judges close it, as before.
    b, ctx, _ = cut_telling(FakeDecline(False))
    await judged(b)
    b.judge = FakeJudge(True)
    cut(b, noted_reply(b, "caller"), "Tesla Roadster is the top story", TELLING)
    await judged(b)
    assert b.record("call-hn").state == CLOSED


async def test_a_cut_before_any_audio_or_about_something_else_counts_nothing():
    """Only a telling of the record whose audio began counts: cut before its audio, or a
    reply about something else, leaves `cuts` as it was and nothing to read."""
    b, _, _ = book(judge=FakeJudge(False), gist=FakeGist(True), decline=FakeDecline(True))
    b.land(HN_REQ, HN_RAW, "call-hn")
    rec = b.record("call-hn")
    b.settle(noted_reply(b, "caller"), None, cut=True, audio=False)
    cut(b, noted_reply(b, "caller"), "Sure, I can set", "Sure, I can set a timer for ten minutes.")
    await judged(b)
    assert rec.cuts == 0 and rec.decline is None and rec.state == OWED


async def test_a_repeat_cut_at_its_lead_in_counts():
    """The re-review's finding A: a re-telling is cut as soon as the caller recognises it
    -- during its lead-in ("So, as I mentioned,"), before any term of the record was
    heard. Its whole text is about the record, so the cut counts and its words are read;
    the second such cut drops it."""
    decline = FakeDecline(False)
    b, ctx, _ = cut_telling(decline, heard="So, as I mentioned,")
    await judged(b)
    rec = b.record("call-hn")
    assert rec.cuts == 1 and rec.decline is not None
    says(ctx, "Why are you telling me this now?")
    await b.view(ctx, owed.COMMIT)
    assert decline.calls[0][3] == "Why are you telling me this now?"
    cut(b, noted_reply(b, "caller"), "Oh, and like I said earlier,", TELLING)
    await judged(b)
    assert rec.state == DROPPED


async def test_an_open_answer_hides_no_re_telling_of_an_older_record():
    """The re-review's fourth finding: a web_search answer still open after a reply that
    settled nothing, a "Yeah.", and the reply re-tells the older record and is cut at its
    lead-in. Position alone would take it for the open answer's telling; it is about the
    older record, so the cut counts for it and the words are read."""
    dec = FakeDecline(True)
    b, ctx, _ = book(msgs=[], answer_tools=ANSWERS, judge=FakeJudge(False),
                     gist=FakeGist(True), decline=dec)
    b.land(HN_REQ, HN_RAW, "call-hn")
    rec = b.record("call-hn")
    for m in round_msgs():
        ctx.add_message(m)
    r1 = Reply(owed.POST)
    b.noted(r1, ("call-hn",), ctx.get_messages())
    b.settle(r1, "Sure, take your time.", cut=False, audio=True, text="Sure, take your time.")
    await judged(b)
    ctx.add_message({"role": "assistant", "content": "Sure, take your time."})
    says(ctx, "Yeah.")
    r2 = Reply(owed.COMMIT)
    b.noted(r2, ("call-hn",), ctx.get_messages())
    assert r2.fresh == ("call-ws",)
    cut(b, r2, "So, as I mentioned,", f"So, as I mentioned, {TELLING}")
    await judged(b)
    assert rec.cuts == 1 and rec.decline is not None, (rec.cuts, rec.decline)
    says(ctx, "Why are you telling me this now?")
    await b.view(ctx, owed.COMMIT)
    assert rec.state == owed.DECLINED


def test_the_cut_count_survives_the_rooms_sleep():
    rec = hn_record()
    rec.cuts = 1
    b, _, _ = book()
    b.restore([rec.to_saved()])
    assert b.record("call-hn").cuts == 1


async def test_a_reply_sharing_a_word_with_a_record_is_no_telling_of_it():
    """The PR review's finding 4: a reply on another subject that shares one term with an
    owed record (a Tesla charger, with a Tesla headline owed) is about it -- the judges
    still read it and keep it owed -- but no telling of it (Record.tells): its cut counts
    nothing, and a dismissal of that reply is not read against the record."""
    dec = FakeDecline(True)
    b, ctx, _ = book(judge=FakeJudge(False), gist=FakeGist(True), decline=dec)
    b.land(HN_REQ, HN_RAW, "call-hn")
    rec = b.record("call-hn")
    other = "A Tesla charger at home takes about eight hours to fill the battery."
    assert rec.about(other) and not rec.tells(other)
    cut(b, noted_reply(b, "caller"), "A Tesla charger at home", other)
    await judged(b)
    assert rec.cuts == 0 and rec.decline is None and rec.state == OWED
    says(ctx, "Okay, got it, thanks.")
    await b.view(ctx, owed.COMMIT)
    assert dec.calls == [] and rec.state == OWED


def test_a_telling_is_two_of_its_terms_or_the_rest_alone():
    """The PR re-review's B: a re-telling is often the rest alone, one fact ("Also,
    tomorrow it closes at six.") -- a telling, as the result's term is most of what it
    says beyond the question. A reply on another subject with one of its terms among its
    own is not."""
    w = Record.make("w", "What's the weather in Denver this weekend?",
                    "Saturday in Denver looks sunny with a high around sixty-eight, and "
                    "Sunday turns cloudy with a high near fifty-nine.")
    p = Record.make("p", "When does the pharmacy close today and tomorrow?",
                    "The Main Street pharmacy closes at nine tonight, and tomorrow it closes "
                    "at six in the evening.")
    for rec, text in [(w, "And Sunday turns cloudy."), (w, "Like I said, it'll be sunny."),
                      (p, "Also, tomorrow it closes at six."),
                      (p, "Oh, and like I said, it closes at nine.")]:
        assert rec.tells(text), text
    for rec, text in [(w, "A heat pump moves heat from outside air even on sunny days, "
                          "using a compressor and refrigerant."),
                      (w, "Sure, let me pull that up again."),
                      (p, "The pharmacy on Main Street is a CVS with a drive-through and a "
                          "photo counter.")]:
        assert not rec.tells(text), text
    # The accepted residual: a short reply on another subject whose one term of its own
    # is one of the result's (a number, often) passes for the rest alone. It must carry
    # the note and be cut; the check should read words about it as WANTED; a wrong drop
    # needs two (formal/README.md, What the code adds).
    assert p.tells("Sure, I can set a timer for six minutes.")


async def test_a_re_lookups_own_line_before_its_call_is_no_telling():
    """The PR re-review's A: the turn right after the weather's cut ("Hold on, hold on.")
    is its re-lookup, and its reply says a line and calls the fetch. That line, cut, is
    no telling of the weather -- nothing of it was said -- so it counts no second cut and
    the record stays owed for the fetched answer to tell."""
    b, _, _ = sync_book(judge=FakeJudge(False), gist=FakeGist(False),
                        decline=FakeDecline(False))
    msgs = await _owed_weather(b)
    await judged(b)
    assert b.record("w1").cuts == 1
    msgs = msgs + [{"role": "user", "content": "Hold on, hold on."}]
    _, keys = await b.view(LLMContext(msgs), owed.COMMIT)
    c = Reply(owed.COMMIT)
    b.noted(c, keys, msgs)
    assert c.relook == "w1"
    c.calls = 1
    b.called(c, ["wf"])
    b.settle(c, "Sure, let me", cut=True, audio=True, text="Sure, let me pull that up again.")
    await judged(b)
    rec = b.record("w1")
    assert rec.state == OWED and rec.cuts == 1, (rec.state, rec.cuts)
    # Cut before its stream ended: the call is not out yet (pipecat runs it at the end).
    b, _, _ = sync_book(judge=FakeJudge(False), gist=FakeGist(False),
                        decline=FakeDecline(False))
    msgs = await _owed_weather(b)
    await judged(b)
    msgs = msgs + [{"role": "user", "content": "Hold on, hold on."}]
    _, keys = await b.view(LLMContext(msgs), owed.COMMIT)
    c = Reply(owed.COMMIT)
    b.noted(c, keys, msgs)
    b.settle(c, "Sure, let me", cut=True, audio=True, text=None, rest=None)
    await judged(b)
    rec = b.record("w1")
    assert rec.state == OWED and rec.cuts == 1, (rec.state, rec.cuts)


async def test_a_correction_with_no_words_of_its_own_owes_the_corrected_answer():
    """The PR review's finding 2: a web_search answer for the wrong place, cut by "No,
    the other one." -- no terms of its own. The check declines the first answer, so the
    turn is no re-lookup of it: the new search is an answer of its own, and its cut
    telling is owed (before, it was filed under the declined record and nothing was)."""
    b, _, _ = sync_book(judge=FakeJudge(False), gist=FakeGist(False),
                        decline=FakeDecline(True))
    msgs = round_msgs(W_REQ, W_RESULT, cid="w1")
    b.settle(answer_reply(b, msgs), "Tomorrow in Austin looks", cut=True, audio=True,
             text=W_TOLD)
    await judged(b)
    assert b.record("w1").decline is not None
    msgs = msgs + [{"role": "assistant", "content": "Tomorrow in Austin looks"},
                   {"role": "user", "content": "No, the other one."}]
    c = Reply(owed.COMMIT)
    _, keys = await b.view(LLMContext(msgs), owed.COMMIT)
    b.noted(c, keys, msgs)
    assert b.record("w1").state == owed.DECLINED and c.relook is None
    c.calls = 1
    b.called(c, ["w2"])
    b.settle(c, None, cut=False, audio=False, text="")
    msgs = msgs + round_msgs("No, the other one.",
                             '{"results": [{"snippet": "Round Rock: high 80"}]}', cid="w2")[1:]
    p = Reply(owed.POST)
    _, keys = await b.view(LLMContext(msgs), owed.POST)
    b.noted(p, keys, msgs)
    assert p.fresh == ("w2",)
    b.settle(p, "In Round Rock tomorrow it", cut=True, audio=True,
             text="In Round Rock tomorrow it should reach a high of eighty.")
    await judged(b)
    assert [r.key for r in b.owed()] == ["w2"]


async def test_the_lull_asks_only_from_a_window_still_quiet():
    """The PR review's finding 3: the lull reads a due check before its re-offer, which
    may take SETTLE_WAIT_S; the caller who starts talking meanwhile is not re-offered to
    (Owed.tla Lull is one step)."""
    saved = owed._LULL_TICK_S
    owed._LULL_TICK_S = 0.01
    try:
        release = asyncio.Event()
        b, ctx, gate = cut_telling(FakeDecline(False, release=release))
        b._reoffer_quiet_s = 0.05
        await judged(b)
        says(ctx, "Hmm, okay.")
        gate.quiet = 1.0
        await asyncio.sleep(0.1)
        reoffers = lambda: [k for k, purpose in gate.asked if purpose == owed.REOFFER]
        assert reoffers() == [] and b.decline_due(), "the check is being read"
        gate.quiet = 0.0
        release.set()
        await asyncio.sleep(0.1)
        assert reoffers() == [], "re-offered into the caller's turn"
        # Quiet again: the re-offer goes, from a window that is.
        gate.quiet = 1.0
        await asyncio.sleep(0.1)
        assert reoffers() == [["call-hn"]]
        b.close_session()
    finally:
        owed._LULL_TICK_S = saved


async def test_a_decline_check_survives_the_rooms_sleep():
    """The PR review's finding 5: a check due at the sleep (no words yet) reads the next
    words after the wake; one being read at the sleep is read again from the saved
    book, its words with it. The mark is not kept: the kept conversation is capped."""
    b, ctx, _ = cut_telling(FakeDecline(False))
    await judged(b)
    b.close_session()
    saved = b.snapshot()
    assert saved[0]["decline"] is not None
    b2, ctx2, _ = book(decline=FakeDecline(True))
    b2.restore(saved)
    says(ctx2, "Never mind that, it's fine.")
    await b2.view(ctx2, owed.COMMIT)
    assert b2.record("call-hn").state == owed.DECLINED
    # Being read when the session ends.
    release = asyncio.Event()
    b, ctx, _ = cut_telling(FakeDecline(False, release=release))
    await judged(b)
    says(ctx, "Great, that's all I needed.")
    reading = asyncio.ensure_future(b.view(ctx, owed.COMMIT))
    await asyncio.sleep(0.05)
    assert b.record("call-hn").decline is None and b.decline_due()
    b.close_session()
    saved = b.snapshot()
    release.set()
    await reading
    assert b.record("call-hn").state == OWED, "a verdict on the closed book"
    dec = FakeDecline(True)
    b2, ctx2, _ = book(decline=dec)
    b2.restore(saved)
    await b2.view(ctx2, owed.COMMIT)
    assert b2.record("call-hn").state == owed.DECLINED
    assert dec.calls[0][3] == "Great, that's all I needed."


def test_the_decline_checks_request_is_the_measured_one():
    """The text the eval measured (2026-10-30, 286 cuts: 10/770 false DECLINED)."""
    msgs = owed.decline_judge_messages("Q?", "heard", "rest", "words")
    assert msgs[0]["content"] == owed.DECLINE_JUDGE_PROMPT
    assert msgs[1]["content"] == ('Their question: Q?\n\nWhat they heard:\n"heard"\n\n'
                                  'The rest, which they did not hear:\n"rest"\n\n'
                                  'What they said when they cut in:\n"words"')
    assert [owed.decline_verdict(t) for t in ("DECLINED", " wanted.", "maybe", None)] == [
        True, False, None, None]



# =============================================================== a cut failure (C1, #312)

class FakeFailureJudge(FakeJudge):
    """The failure judge (Owed.failure_judge), scripted as FakeJudge: called with
    (question, outcome, heard, rest) on a cut (`verdict`, recorded in `calls`), and with
    no rest on a reply's whole text (`whole`: a verdict, or a function of the text;
    recorded in `wholes`)."""

    def __init__(self, verdict=True, error=None, release=None, whole=True):
        super().__init__(verdict, error, release)
        self.whole, self.wholes = whole, []

    async def __call__(self, question, outcome, heard, rest=None):
        if rest is None:
            self.wholes.append(heard)
            if self.error is not None:
                raise self.error
            return self.whole(heard) if callable(self.whole) else self.whole
        self.calls.append((question, outcome, heard, rest))
        if self.error is not None:
            raise self.error
        return self.verdict


# A synthetic telling of an out-of-credit failure, cut once the caller has heard only that
# it could not be done: what happened is in the rest.
CREDIT_REPLY = ("Sorry, I can't check your calendar right now because your AI account has "
                "run out of credit. Want me to open your settings?")
CREDIT_CUT = "Sorry, I can't check your calendar right now"


def credit_cut(failure_judge, judge=None, decline=None, heard=CREDIT_CUT):
    """An out-of-credit failure told by the caller's turn and cut after `heard`."""
    b, ctx, gate = book(pending=True, settings=True, judge=judge or FakeJudge(True),
                        failure_judge=failure_judge, gist=FakeGist(True),
                        decline=decline or FakeDecline(False))
    b.land(CAL_REQ, None, "call-cal", failure="error", detail=CREDIT_402)
    cut(b, noted_reply(b, "caller", ("call-cal",)), heard, CREDIT_REPLY)
    return b, ctx, gate


def _note_of(view) -> str:
    notes = [m["content"] for m in view.get_messages() if m.get("role") == "user"
             and str(m.get("content", "")).startswith(SYSTEM_NOTICE_TAG)]
    assert len(notes) == 1, notes
    return notes[0]


def test_the_failure_judges_request_is_the_measured_one():
    """The text the eval measured (2026-11-08: 2/43 false closes, 5/56 false owes by majority
    of 5), with the failure's own statement as what happened."""
    msgs = owed.failure_cut_judge_messages("Q?", "It failed.", "heard", "rest")
    assert msgs[0]["content"] == owed.FAILURE_CUT_JUDGE_PROMPT
    assert msgs[1]["content"] == ('What they asked: Q?\n\nWhat happened: It failed.\n\n'
                                  'What they heard:\n"heard"\n\n'
                                  'The rest, which they did not hear:\n"rest"')


def test_a_whole_reply_goes_to_the_told_judge_without_the_no_answer_lead():
    """#380: a reply heard to its end (no rest) is asked whether it tells them it failed
    (FAILURE_TOLD_JUDGE_PROMPT), shown what happened without failure_outcome's "No answer:"
    lead -- which a reply that only has nothing to give matched."""
    _, outcome = owed.failure_outcome("timeout")
    msgs = owed.failure_cut_judge_messages("Q?", owed.failure_core(outcome), "heard")
    assert msgs[0]["content"] == owed.FAILURE_TOLD_JUDGE_PROMPT
    assert msgs[1]["content"] == ('What they asked: Q?\n\nWhat happened: It ran out of time '
                                  'before it finished.\n\nWhat they heard:\n"heard"\n\n'
                                  'They heard all of it.'), msgs[1]["content"]


def test_a_failures_core_is_its_statement_without_the_instructions():
    """failure_core: what the failure judge is shown, and the words its terms come from."""
    _, outcome = owed.failure_outcome("error", "out of credit", settings=True)
    assert owed.failure_core(outcome) == ("No answer: it couldn't be done because the AI "
                                          "account has run out of credit."), outcome
    _, outcome = owed.failure_outcome("timeout")
    assert owed.failure_core(outcome) == "No answer: it ran out of time before it finished."


async def test_a_cut_failure_is_judged_against_its_own_statement():
    """A cut telling of a failure goes to the failure judge, shown the record's own
    statement -- not to the cut judge, which looks for a name or a number and finds the
    rest of a failure has none (40/43 false closes on 11-08). OWED keeps it owed: the cut
    counts, what they heard is quoted and the rest they did not hear is kept for the note."""
    fj, judge = FakeFailureJudge(False), FakeJudge(True)
    b, _, _ = credit_cut(fj, judge)
    await judged(b)
    rec = b.record("call-cal")
    rest = _unheard(CREDIT_REPLY, CREDIT_CUT)
    assert judge.calls == [], "the cut judge was asked about a failure"
    assert fj.wholes == [CREDIT_REPLY], "its whole text: a telling of it at all?"
    assert fj.calls == [(rec.asked, owed.failure_core(rec.outcome), CREDIT_CUT, rest)], fj.calls
    assert "open_settings" not in fj.calls[0][1], "the settings hint is no part of what happened"
    assert rec.state == OWED and rec.cuts == 1, (rec.state, rec.cuts)
    assert rec.heard_quote == CREDIT_CUT and rec.unheard == rest, (rec.heard_quote, rec.unheard)


async def test_a_cut_failure_the_judge_finds_heard_is_closed():
    fj, judge = FakeFailureJudge(True), FakeJudge(False)
    b, _, _ = credit_cut(fj, judge, heard="Sorry, I can't check your calendar right now "
                         "because your AI account has run out of credit.")
    await judged(b)
    assert b.record("call-cal").state == CLOSED and judge.calls == [] and len(fj.calls) == 1


async def test_a_cut_failure_owed_is_retold_with_what_they_missed_and_closed_when_heard():
    """User's design (11-08): the cut failure found OWED is re-told on the next turn through
    the note -- what they heard (PART_HEARD) and the rest they did not (NOT_HEARD_REST) --
    after the decline check reads their words; the next telling heard to its end closes it."""
    decline = FakeDecline(False)
    b, ctx, _ = credit_cut(FakeFailureJudge(False), decline=decline)
    await judged(b)
    rec = b.record("call-cal")
    says(ctx, "Wait, why not?")
    view, keys = await b.view(ctx, owed.COMMIT)
    assert keys == ("call-cal",) and rec.state == OWED and len(decline.calls) == 1
    note = _note_of(view)
    rest = _unheard(CREDIT_REPLY, CREDIT_CUT)
    status = owed.PART_HEARD.format(quote=CREDIT_CUT)
    assert f"   {status}\n   They did not hear: \"{rest}\"\n" in note, note
    b.settle(noted_reply(b, "caller", ("call-cal",)), CREDIT_REPLY, cut=False, audio=True)
    await judged(b)
    assert rec.state == CLOSED and rec.unheard == "", (rec.state, rec.unheard)


async def test_the_reoffer_note_says_not_heard_without_the_rest_line():
    """The re-offer's note says NOT heard whatever was quoted (note_text): the rest line, like
    PART_HEARD, stays out of it, and in the caller's note it follows PART_HEARD only."""
    b, _, _ = credit_cut(FakeFailureJudge(False))
    await judged(b)
    rec = b.record("call-cal")
    assert rec.unheard and rec.heard_quote
    reoffer = owed.note_text([rec], owed.REOFFER)
    assert "They did not hear" not in reoffer and owed.NOT_HEARD in reoffer, reoffer
    caller = owed.note_text([rec], "caller")
    assert caller.count("They did not hear") == 1 and owed.PART_HEARD.split("{")[0] in caller


async def test_a_cut_failure_is_declined_by_a_dismissal():
    b, ctx, _ = credit_cut(FakeFailureJudge(False), decline=FakeDecline(True))
    await judged(b)
    says(ctx, "Never mind, I'll sort it out later.")
    assert (await b.view(ctx, owed.COMMIT))[1] == ()
    assert b.record("call-cal").state == owed.DECLINED


async def test_a_failure_told_and_cut_twice_is_dropped():
    """BoundedTellings: the second cut telling the failure judge finds OWED ends it."""
    fj = FakeFailureJudge(False)
    b, ctx, _ = credit_cut(fj)
    await judged(b)
    says(ctx, "Wait, why not?")
    await b.view(ctx, owed.COMMIT)
    cut(b, noted_reply(b, "caller", ("call-cal",)), CREDIT_CUT, CREDIT_REPLY)
    await judged(b)
    assert b.record("call-cal").state == owed.DROPPED and len(fj.calls) == 2


async def test_a_cut_failure_with_no_verdict_counts_and_is_not_read_as_a_telling():
    """No failure judge, or one that errs: no verdict that the reply told it. It stays
    owed and counts toward the bound (Owed.tla Unjudged) -- but it is no telling anyone
    found: nothing of it is quoted, the caller's words are not read against it, and the
    cut judge, which looks for a name or a number, is never asked about a failure."""
    for fj in (None, FakeFailureJudge(error=RuntimeError("x"))):
        judge = FakeJudge(True)
        b, _, _ = credit_cut(fj, judge)
        await judged(b)
        rec = b.record("call-cal")
        assert rec.state == OWED and rec.cuts == 1 and judge.calls == [], (fj, rec.cuts)
        assert rec.heard_quote == "" and rec.heard == [] and not b.decline_due()


async def test_a_failure_cut_twice_with_no_verdict_is_dropped():
    """ow_failure_nvCutFree: with the judge down, a failure told in the caller's turns and
    cut each time counted for nothing and was told again on every turn. The second such
    cut ends it, as the second cut telling does (BoundedTellings): dropped, not closed --
    nothing says they heard it."""
    b, ctx, _ = credit_cut(FakeFailureJudge(error=RuntimeError("down")))
    await judged(b)
    says(ctx, "Sorry, go on.")
    assert (await b.view(ctx, owed.COMMIT))[1] == ("call-cal",)
    cut(b, noted_reply(b, "caller", ("call-cal",)), CREDIT_CUT, CREDIT_REPLY)
    await judged(b)
    assert b.record("call-cal").state == owed.DROPPED
    says(ctx, "And the weather?")
    assert (await b.view(ctx, owed.COMMIT))[1] == ()


async def test_an_own_cut_with_no_verdict_counts_for_nothing():
    """The brain's own cut of a reply (own_cut: a call going on hold) is no caller's cut:
    with no verdict it counts for nothing, as a telling's own cut does."""
    b, _, _ = failure_book(FakeFailureJudge(error=RuntimeError("down")))
    b.own_cut = True
    cut(b, noted_reply(b, "caller", ("call-cal",)), CREDIT_CUT, CREDIT_REPLY)
    await judged(b)
    rec = b.record("call-cal")
    assert rec.state == OWED and rec.cuts == 0 and rec.told == 0, rec


# =============================================================== a failure, judged (#380)

ES_TOLD = ("Lo siento, no pude mirar tu calendario porque la cuenta de IA se quedó sin "
           "crédito. ¿Abro los ajustes?")
NOT_YET = "I don't have your calendar for tomorrow yet. Want me to look it up?"


def failure_book(fj, **kw):
    b, ctx, gate = book(pending=True, settings=True, failure_judge=fj, **kw)
    b.land(CAL_REQ, None, "call-cal", failure="error", detail=CREDIT_402)
    return b, ctx, gate


async def test_a_failure_told_in_spanish_closes_on_the_judge():
    """#380: a telling in Spanish shares no word with the request or the four English
    words that stood for a failure; the judge reads it, and a played-through HEARD
    closes the record."""
    fj = FakeFailureJudge(whole=lambda heard: "crédito" in heard)
    b, _, _ = failure_book(fj)
    reply = noted_reply(b, "caller", ("call-cal",))
    b.reply_text(reply, ES_TOLD)                    # asked at the stream's end
    assert "call-cal" in reply.gist, "the failure judge was not asked at the stream's end"
    b.settle(reply, ES_TOLD, cut=False, audio=True, text=ES_TOLD)
    await judged(b)
    assert b.record("call-cal").state == CLOSED and fj.wholes == [ES_TOLD]


async def test_a_played_through_reply_that_does_not_tell_the_failure_keeps_it_owed():
    """#387's optional item: "I don't have it yet" names the request and, by its words,
    closed a timed-out lookup as heard. The judge's OWED keeps it owed; the note says so
    on the next turn."""
    fj = FakeFailureJudge(whole=lambda heard: "credit" in heard)
    b, ctx, _ = failure_book(fj)
    b.settle(noted_reply(b, "caller", ("call-cal",)), NOT_YET, cut=False, audio=True,
             text=NOT_YET)
    await judged(b)
    rec = b.record("call-cal")
    assert rec.state == OWED and rec.heard == [], rec.heard
    says(ctx, "Okay, and what about tomorrow?")
    assert (await b.view(ctx, owed.COMMIT))[1] == ("call-cal",)


async def test_a_failures_own_run_closes_on_no_verdict_a_caller_reply_does_not():
    """No verdict (the judge errs or is not wired): the failure's own run, which tells it
    by its line (FAILURE_RUN_LINE), closes it played through; any other reply leaves it
    owed, and counts."""
    for kind, closes in ((owed.RUN, True), ("caller", False)):
        b, _, _ = failure_book(FakeFailureJudge(error=RuntimeError("down")))
        b.settle(noted_reply(b, kind, ("call-cal",)), CREDIT_REPLY, cut=False, audio=True,
                 text=CREDIT_REPLY)
        await judged(b)
        rec = b.record("call-cal")
        assert (rec.state == CLOSED) is closes, kind
        assert rec.told == (0 if closes else 1), (kind, rec)
        assert closes or rec.heard == [], "words nobody judged, taken as heard of it"


async def test_a_failure_told_twice_with_no_verdict_is_closed():
    """Audit O2 (ow_failure_noBackstop): the failure judge is one LLM call with two seconds
    to answer, and with it down every verdict is none. A failure told in the caller's turn
    then stayed owed, the next note said "NOT heard", and it was told again on every turn.
    No verdict is no evidence either way, so the reply counts, and the second closes the
    record as an answer's second about-reply does (the backstop). No judge at all is the
    same."""
    for fj in (FakeFailureJudge(error=RuntimeError("down")), None):
        b, ctx, _ = failure_book(fj)
        b.settle(noted_reply(b, "caller", ("call-cal",)), CREDIT_REPLY, cut=False,
                 audio=True, text=CREDIT_REPLY)
        await judged(b)
        rec = b.record("call-cal")
        assert rec.state == OWED and rec.told == 1, rec
        says(ctx, "Okay. What about tomorrow?")
        view, keys = await b.view(ctx, owed.COMMIT)
        assert keys == ("call-cal",) and owed.NOT_HEARD in _note_of(view)
        b.settle(noted_reply(b, "caller", ("call-cal",)), CREDIT_REPLY, cut=False,
                 audio=True, text=CREDIT_REPLY)
        await judged(b)
        assert rec.state == CLOSED, rec
        says(ctx, "And the day after?")
        assert (await b.view(ctx, owed.COMMIT))[1] == (), "told again on a third turn"


async def test_an_owed_verdict_on_a_failure_is_believed_and_counts_for_nothing():
    """The other side: an explicit OWED says the reply told nothing of it (0/22 and 0/84
    false OWED measured), so it is no telling to count -- a vague reply on every turn
    never closes a failure unheard (ow_failure_ptOwes is what a false OWED costs)."""
    b, ctx, _ = failure_book(FakeFailureJudge(whole=False))
    for _ in range(3):
        b.settle(noted_reply(b, "caller", ("call-cal",)), NOT_YET, cut=False, audio=True,
                 text=NOT_YET)
        await judged(b)
    rec = b.record("call-cal")
    assert rec.state == OWED and rec.told == 0 and rec.cuts == 0, rec


async def test_a_reply_with_no_audio_is_not_judged_and_counts_for_nothing():
    """Only a reply that played is one the caller could have heard: with no audio the
    failure judge is not asked, and nothing counts (Owed.tla FailVerdicts "skip")."""
    fj = FakeFailureJudge(error=RuntimeError("down"))
    b, _, _ = failure_book(fj)
    for _ in range(2):
        b.settle(noted_reply(b, "caller", ("call-cal",)), None, cut=False, audio=False)
        await judged(b)
    rec = b.record("call-cal")
    assert rec.state == OWED and rec.told == 0 and fj.wholes == [], rec


async def test_a_failures_unjudged_replies_and_cut_tellings_are_one_count():
    """ow_failure_splitCount: counted apart, a reply played through with no verdict and
    then a cut telling left the failure owed for a third telling. On one count the second
    of either ends it -- dropped when it was a cut, closed when it played through."""
    # No verdict on a reply played through, then a telling the judge finds and they cut.
    down = RuntimeError("down")
    fj = FakeFailureJudge(False, error=down)
    b, ctx, _ = failure_book(fj, judge=FakeJudge(True), decline=FakeDecline(False))
    b.settle(noted_reply(b, "caller", ("call-cal",)), CREDIT_REPLY, cut=False, audio=True,
             text=CREDIT_REPLY)
    await judged(b)
    fj.error = None
    cut(b, noted_reply(b, "caller", ("call-cal",)), CREDIT_CUT, CREDIT_REPLY)
    await judged(b)
    rec = b.record("call-cal")
    assert rec.state == owed.DROPPED and (rec.told, rec.cuts) == (1, 1), rec
    # A cut telling, then no verdict on the reply played through after it.
    fj = FakeFailureJudge(False)
    b, ctx, _ = credit_cut(fj)
    await judged(b)
    fj.error = down
    says(ctx, "Wait, why not?")
    await b.view(ctx, owed.COMMIT)
    b.settle(noted_reply(b, "caller", ("call-cal",)), CREDIT_REPLY, cut=False, audio=True,
             text=CREDIT_REPLY)
    await judged(b)
    rec = b.record("call-cal")
    assert rec.state == CLOSED and (rec.told, rec.cuts) == (1, 1), rec


async def test_a_failure_verdict_still_to_come_at_the_sessions_end_counts_as_none():
    """close_session applies a verdict still in flight as none: a caller's reply played
    through counts toward the backstop (and the second closes), the run's own closes."""
    async def never(question, outcome, heard, rest=None):
        await asyncio.Event().wait()

    for kind, told, state in (("caller", 1, OWED), (owed.RUN, 0, CLOSED)):
        b, _, _ = failure_book(never)
        b.settle(noted_reply(b, kind, ("call-cal",)), CREDIT_REPLY, cut=False, audio=True,
                 text=CREDIT_REPLY)
        await asyncio.sleep(0.05)
        assert not b.is_settled()
        rec = b.record("call-cal")
        b.close_session()
        assert b.is_settled() and (rec.state, rec.told) == (state, told), (kind, rec)


async def test_a_cut_reply_that_tells_nothing_of_the_failure_is_no_cut_telling():
    """A cut reply on something else -- its whole text judged no telling -- neither counts
    toward the two cuts that drop the record nor is quoted as what they heard of it, and
    the cut's prefix verdict (asked beside the first) is set aside: HEARD closes nothing."""
    other = "Tomorrow looks sunny, with a high around seventy."
    fj = FakeFailureJudge(True, whole=False)
    b, _, _ = failure_book(fj)
    cut(b, noted_reply(b, "caller", ("call-cal",)), "Tomorrow looks sunny,", other)
    await judged(b)
    rec = b.record("call-cal")
    assert rec.state == OWED and rec.cuts == 0 and rec.heard_quote == "", rec
    assert fj.wholes == [other] and not b.decline_due() and rec.heard == []


async def test_a_telling_cut_before_its_stream_ended_counts_by_what_they_heard():
    """#403 review: cut before its stream ended there is no whole text -- the told judge
    reads what they heard of it, and a prefix that already tells it counts as a cut
    telling (it never closes: no rest to judge)."""
    fj = FakeFailureJudge(True, whole=lambda heard: "credit" in heard)
    b, _, _ = failure_book(fj)
    heard = "I couldn't check your calendar: the AI account is out of credit"
    b.settle(noted_reply(b, "caller", ("call-cal",)), heard, cut=True, audio=True,
             text=None, rest=None)
    await judged(b)
    rec = b.record("call-cal")
    assert fj.wholes == [heard] and rec.state == OWED and rec.cuts == 1, (fj.wholes, rec)
    b2, _, _ = failure_book(FakeFailureJudge(True, whole=False))
    b2.settle(noted_reply(b2, "caller", ("call-cal",)), "Sorry, I", cut=True, audio=True,
              text=None, rest=None)
    await judged(b2)
    assert b2.record("call-cal").cuts == 0


async def test_a_run_played_through_and_judged_owed_adds_nothing_heard():
    """#403 review: the failure's own run, played through and judged OWED (it said only
    that nothing came back), stays out of what they heard of it -- the next verdict reads
    only what told it."""
    fj = FakeFailureJudge(whole=False)
    b, _, _ = failure_book(fj)
    b.settle(noted_reply(b, owed.RUN, ("call-cal",)), NOT_YET, cut=False, audio=True,
             text=NOT_YET)
    await judged(b)
    rec = b.record("call-cal")
    assert rec.state == OWED and rec.heard == [], rec.heard


async def test_an_answer_cut_keeps_the_cut_judge_and_its_measured_note():
    """A record with an answer: the cut judge, never the failure judge, and the note the
    replay rounds measured -- no rest line."""
    fj, judge = FakeFailureJudge(True), FakeJudge(False)
    b, ctx, _ = book(judge=judge, failure_judge=fj, gist=FakeGist(True),
                     decline=FakeDecline(False))
    b.land(HN_REQ, HN_RAW, "call-hn")
    cut(b, noted_reply(b, "caller"), CUT_AT, TELLING)
    await judged(b)
    rec = b.record("call-hn")
    assert fj.calls == [] and len(judge.calls) == 1 and rec.state == OWED
    assert rec.heard_quote == CUT_AT and rec.unheard == ""
    says(ctx, "Wait, what was that?")
    view, _ = await b.view(ctx, owed.COMMIT)
    assert _note_of(view) == owed.note_text([rec], owed.COMMIT)
    assert "They did not hear" not in _note_of(view)


def test_a_cut_failures_rest_survives_the_rooms_sleep():
    status, outcome = owed.failure_outcome("error", CREDIT_402)
    rec = Record.make("call-cal", CAL_REQ, outcome, failure=status, heard_quote=CREDIT_CUT,
                      unheard="because it ran out of credit.")
    b, _, _ = book()
    b.restore([rec.to_saved()])
    got = b.record("call-cal")
    assert got.unheard == rec.unheard and got.heard_quote == CREDIT_CUT


def test_clean_outcome_takes_a_link_whose_address_holds_parentheses():
    # [text](url) with one level of parentheses in the address (an encyclopaedia's
    # "_(village)" page) leaves the text, no stray ")".
    got = clean_outcome("See [Larkfield](https://example.org/wiki/Larkfield_(village)) for more.")
    assert got == "See Larkfield for more.", repr(got)
    # an unbalanced "(" (a cut-off address): to the first ")", as before
    got = clean_outcome("See [Larkfield](https://example.org/a(b) now.")
    assert got == "See Larkfield now.", repr(got)


def main():
    sync = [v for k, v in sorted(globals().items())
            if k.startswith("test_") and not asyncio.iscoroutinefunction(v)]
    for fn in sync:
        fn()
        print(f"  ok {fn.__name__}")
    tests = [v for k, v in sorted(globals().items())
             if k.startswith("test_") and asyncio.iscoroutinefunction(v)]

    async def run():
        for fn in tests:
            await fn()
            print(f"  ok {fn.__name__}")
    asyncio.run(run())


if __name__ == "__main__":
    main()
    print("ALL PASS")
