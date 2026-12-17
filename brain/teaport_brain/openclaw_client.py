#
# teaport — OpenClaw gateway loopback client (Phase 1: persona + memory READ)
#
# The Pipecat brain calls the co-resident OpenClaw gateway over loopback to share
# the text agent's memory (and, in Phase 2, to delegate hard turns via consult).
# On loopback the bearer token grants full operator scope, so reads like
# memory_search work directly:
#
#   POST http://127.0.0.1:18789/tools/invoke
#   Authorization: Bearer <gateway-token>
#   { "tool": "memory_search", "args": { "query": "..." } }
#   -> { "ok": true, "result": {...}, "details": { "results": [...] } }
#
# EVERYTHING here is best-effort: a slow, erroring, or unreachable gateway must
# NEVER raise into the realtime pipeline. Callers get None / [] and the voice loop
# continues exactly as before. The gateway's `/tools/invoke` surface is READ-only here
# (it denies exec/shell/fs_write); memory WRITE goes a separate, scoped route —
# `remember_note()` appends to the agent's own daily memory note + a local reindex
# (NOT the gateway's fs_write, NOT a consult; see the §5.2 note below).
#
import asyncio
import datetime
import json
import os
import re
import shutil
import signal
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from typing import cast

from loguru import logger
from teaport_brain.settings import secret_file, setting

# A setting's type is its schema row's (config_schema.toml): the casts name it, where
# setting()'s own -- any row's value -- is not precise enough for the use.
GATEWAY_URL = cast(str, setting("OPENCLAW_GATEWAY_URL")).rstrip("/")  # a url row
# The last failed CLI consult's full stderr, for a postmortem (the log line is cut).
CONSULT_ERR_FILE = "/tmp/teaport-consult-last.err"

# Memory search budgets, one per caller. A search is the gateway round trip: the query
# embed (bge-m3 through OpenRouter since #525, a network round trip) plus the gateway's
# hybrid vector/text search and the envelope. Measured on the box (#539): 0.8-1.5 s warm,
# 2.6-3.6 s for the first, cold searches.
#
# RECALL_TIMEOUT is the background prefetch's (MemoryRecall). It is NOT the turn's
# wall-clock budget: MemoryRecall fires the search on INTERIM transcripts (re-firing as the
# query grows), injects whatever has completed at the FINAL transcript and cancels any
# straggler then, and never awaits in the frame path, so a generous budget adds ZERO turn
# latency. 3 s clears a warm search with margin (a cold one can still miss: no note that
# turn); the old 1.5 s, sized for the local embedder, timed out on 41 of 127 prefetches on
# rc13. Tune via TEAPORT_RECALL_TIMEOUT.
#
# MEMORY_SEARCH_TIMEOUT is the voice's own search_memory tool's, which the reply waits on.
# It clears a cold search (3.6 s the slowest measured): a search cut short is a failure
# (memory_search returns None) and the voice says it can't check its memory. No longer:
# the reply waits on it, and past "On it." (tools.LATE_FILLER_SECS, 1.6 s) the caller hears
# silence. Tune via TEAPORT_MEMORY_SEARCH_TIMEOUT.
RECALL_TIMEOUT = cast(float, setting("TEAPORT_RECALL_TIMEOUT"))  # a float row, seconds
MEMORY_SEARCH_TIMEOUT = cast(float, setting("TEAPORT_MEMORY_SEARCH_TIMEOUT"))

# Agent-consult: the rich, SLOW *delegation* primitive for hard questions (a future
# `openclaw_agent_consult` tool). Runs one full OpenClaw agent turn via the gateway — full
# tools/skills/memory on the cerebras model — by shelling out to `openclaw agent`
# (agent-run is a gateway WS protocol, not a REST endpoint, so the CLI drives it). Kept
# validated but UNUSED for memory-write: routing "remember X" through a consult proved
# heavy, non-deterministic (the agent didn't reliably save), and Cerebras-throttle-prone
# (turns hung ~180 s). Memory-write uses the sidecar (`remember_note`) instead. ~3-7 s,
# always masked by speech if/when wired for delegation; never on the hot path.
def _find_openclaw_bin() -> str:
    """The host may have no openclaw install at all (appliances run OpenClaw only
    inside the sandbox). Probe: explicit env -> a CLI on PATH -> the deployment
    shim (~/.config/teaport/openclaw-cli, e.g. a nemoclaw-exec wrapper that runs
    the CLI inside the sandbox) -> the legacy ~/node22 path."""
    env = cast(str | None, setting("OPENCLAW_BIN"))  # a path row, or None when unset
    if env:
        return env
    found = shutil.which("openclaw")
    if found:
        return found
    shim = os.path.expanduser("~/.config/teaport/openclaw-cli")
    if os.access(shim, os.X_OK):
        return shim
    return os.path.expanduser("~/node22/bin/openclaw")


OPENCLAW_BIN = _find_openclaw_bin()
# The agent this box talks to: OPENCLAW_AGENT_ID when the operator set it, else None --
# the gateway's own default agent. The consult lanes and the voice context
# (host_context.fetch, ?agent=) name it from here, so a consult and the room's profile
# are about one agent:
#   /v1/chat/completions  model "openclaw/<id>" (OpenClaw's agent model id, 2026.9.7
#                         http-utils.ts resolveAgentIdFromModel: an unconfigured id is a
#                         400), unset "openclaw" -> resolveDefaultAgentId;
#   the voice context     agent=<id>, unset nothing: the route's strict resolver, the
#                         agent the lane's "openclaw" answers with whenever it answers.
# The CLI (the consult fallback and `memory index`) is as it was before: --agent <id>, or
# --agent main when unset (with no --agent, `memory index` would index every agent, and
# the consult would fail on a box with several agents and no default marked). Memory
# and the web tools are not named at all: remember_note writes OPENCLAW_MEMORY_DIR and
# /tools/invoke carries no agent, so they stay with the gateway's default agent.
AGENT_ID = cast(str | None, setting("OPENCLAW_AGENT_ID"))  # a string row, or None unset
# With OPENCLAW_AGENT_ID unset, a gateway with several agents and none marked default has
# no default to give: the voice context answers agent_unresolved. One more agent made by
# voice ("create an agent called ...") is enough. Then this process talks to the agent
# the installer makes, FALLBACK_AGENT, from that answer on: the voice context and the
# consult lanes alike (agent_id), so the room's profile and its consults stay one agent.
FALLBACK_AGENT = "main"
_fell_back = False


def agent_id() -> str | None:
    """The agent this box names: OPENCLAW_AGENT_ID, else FALLBACK_AGENT once
    fall_back_to_main ran, else None (the gateway's own default)."""
    return AGENT_ID or (FALLBACK_AGENT if _fell_back else None)


def fall_back_to_main(where: str) -> bool:
    """The gateway has no default agent (agent_unresolved, seen at `where`): name
    FALLBACK_AGENT from now on. True when this call made the switch, so its caller asks
    again; False with OPENCLAW_AGENT_ID set or the switch already made."""
    global _fell_back
    if AGENT_ID or _fell_back:
        return False
    _fell_back = True
    logger.warning(f"OpenClaw has several agents and none is its default ({where}) -- this "
                   f"box talks to {FALLBACK_AGENT!r}; set OPENCLAW_AGENT_ID to choose another")
    return True


def agent_model() -> str:
    """The /v1/chat/completions model that reaches the agent this box talks to."""
    aid = agent_id()
    return f"openclaw/{aid}" if aid else "openclaw"


def agent_args() -> list[str]:
    """The `openclaw` CLI arguments naming the agent: agent_id(), else FALLBACK_AGENT."""
    return ["--agent", agent_id() or FALLBACK_AGENT]


# 45 s, not 30: the sandbox-exec shim adds ~14 s of spawn tax (nemoclaw + docker
# exec + CLI node startup, measured) before the agent turn even starts, and a
# Discord-action turn needs real time after that. Callers cap the voice wait
# separately (TEAPORT_OPENCLAW_AGENT_CONSULT_TIMEOUT must stay above ack+consult). This is the
# SYNC path's budget only: the async path (SIP, or a relay that never acks) passes its
# own, TEAPORT_ASYNC_CONSULT_TIMEOUT, since its wait is off the turn (#80).
CONSULT_TIMEOUT = cast(float, setting("TEAPORT_CONSULT_TIMEOUT"))  # a float row, seconds

# Memory WRITE goes the sidecar/direct route (NOT the consult — that proved heavy,
# non-deterministic, and Cerebras-throttle-prone, see docs/UNIFIED_AGENT_PLAN.md §5.2):
# append the fact to the SAME daily note the OpenClaw text agent writes, then reindex.
# Shared store → a voice-saved memory is recalled by both voice and text. Deterministic,
# ~instant write + ~7 s background reindex, zero-egress (no LLM call to save a fact).
MEMORY_DIR = cast(str, setting("OPENCLAW_MEMORY_DIR"))  # a dir row: always a path


def _token() -> str | None:
    """Gateway bearer token: OPENCLAW_GATEWAY_TOKEN, else ~/.config/teaport/openclaw_token."""
    return (cast(str | None, setting("OPENCLAW_GATEWAY_TOKEN"))  # a secret row: text or unset
            or secret_file("OPENCLAW_GATEWAY_TOKEN"))


def _invoke_sync(tool: str, args: dict, token: str, timeout: float) -> dict | None:
    body = json.dumps({"tool": tool, "args": args}).encode()
    req = urllib.request.Request(
        f"{GATEWAY_URL}/tools/invoke",
        data=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


async def invoke_tool(tool: str, args: dict, *, timeout: float = 2.0) -> dict | None:
    """POST /tools/invoke on loopback. Returns the parsed {ok, result, details}
    envelope, or None on any failure (never raises into the pipeline)."""
    token = _token()
    if not token:
        logger.warning("openclaw_client: no gateway token; skipping tool '{}'", tool)
        return None
    loop = asyncio.get_running_loop()
    try:
        return await asyncio.wait_for(
            loop.run_in_executor(None, _invoke_sync, tool, args, token, timeout),
            timeout=timeout + 0.5,
        )
    except Exception as e:  # noqa: BLE001 — best-effort; the voice loop must not break
        logger.debug("openclaw_client.invoke_tool('{}') failed: {}", tool, e)
        return None


async def invoke_ok(tool: str, args: dict, *, timeout: float = 2.0) -> tuple[bool, dict]:
    """invoke_tool + envelope unwrap, ALSO reporting whether the call succeeded.
    Returns (ok, details). ok=False means the call itself failed — transport error,
    timeout, or a not-ok envelope (e.g. the search provider is down / bot-blocked) —
    which callers MUST tell apart from a genuine empty result (ok=True, empty
    details). invoke_details is the ok-discarding shorthand.

    A tool can also fail inside an ok envelope: OpenClaw 2026.10.5's web_search answers
    any provider failure (bot-blocked, misconfigured, no API key: normalizeWebSearchOutput
    folds each into one shape) with ok true and details {"kind": "error", "provider": ...,
    "error": "provider_error", "message": ...}. That is a failure too (#530): taken as
    details, it read as zero results, and the voice said nothing was found instead of
    that search is unavailable. The rule is the envelope's, for every tool; in 2026.10.5
    only web_search uses it. Logged: the provider and the HTTP status when the provider
    failed with one (a 401/403 from a 429; "-" is a bot challenge, a missing key or a
    misconfiguration alike, and the error code is always "provider_error"), never the
    message, which can be the provider's own text."""
    env = await invoke_tool(tool, args, timeout=timeout)
    if not env or not env.get("ok"):
        return False, {}
    result = env.get("result") or {}
    details = result.get("details") or env.get("details") or {}
    if isinstance(details, dict) and details.get("kind") == "error":
        status = re.search(r"\bHTTP ([0-9]{3})\b", str(details.get("message", "")))
        logger.debug("openclaw_client: '{}' failed in an ok envelope: provider={} http={}",
                     tool, details.get("provider"), status.group(1) if status else "-")
        return False, {}
    return True, details


async def invoke_details(tool: str, args: dict, *, timeout: float = 2.0) -> dict:
    """invoke_tool + envelope unwrap in one step. The gateway nests the structured
    payload under result.details (a JSON copy is also stringified in
    result.content[0].text); tolerate a top-level details too. Returns {} on any
    failure or a not-ok envelope — callers can chain .get() safely. Use invoke_ok
    when you must distinguish a failure from a genuine empty result."""
    _ok, details = await invoke_ok(tool, args, timeout=timeout)
    return details


def _snippet(item) -> str:
    """Pull a human-readable chunk out of a memory_search result item, tolerating
    the gateway's field-name variations (text / snippet / content / chunk / body)."""
    if isinstance(item, str):
        return item.strip()
    if isinstance(item, dict):
        for k in ("text", "snippet", "content", "chunk", "body", "excerpt"):
            v = item.get(k)
            if isinstance(v, str) and v.strip():
                return v.strip()
    return ""


# Where OpenClaw's dreaming keeps its working notes, which memory_search indexes with the
# memory: the light and REM sweeps stage whole past turns as "Candidate: Assistant: ..."
# lines with a confidence and "status: staged", and the deep sweep promotes what it keeps
# into MEMORY.md. They are not memories. Recalled, they handed the voice model earlier
# sessions' answers as things it remembers about the user: on 2026-10-24 it told the
# previous day's top stories as today's before its own lookup came back. Every hit on
# five test queries that morning was one of them.
_NOT_MEMORY = ("memory/dreaming/", "memory/.dreams/")


def _is_memory(item) -> bool:
    """A memory_search hit that is the agent's memory, not its dreaming's notes."""
    path = item.get("path") if isinstance(item, dict) else None
    return not (isinstance(path, str) and path.startswith(_NOT_MEMORY))


async def memory_search(query: str, *, max_results: int = 3,
                        timeout: float = RECALL_TIMEOUT) -> list[str] | None:
    """Semantic memory recall via the gateway. Returns up to `max_results` snippet
    strings from the memory itself (_is_memory); [] if the search RAN but found nothing;
    or None if the search itself FAILED, so the caller can tell 'memory unavailable' from
    'nothing remembered' (#539). A failure is a timeout, a not-ok envelope, an error in an
    ok envelope (invoke_ok), or OpenClaw's own unavailable answer: memory-core gives
    {"results": [], "unavailable": true, "error": ...} when the embedding provider fails,
    the search runs past its own deadline or the index is paused (2026.10.5
    buildMemorySearchUnavailableResult). `timeout` is the search budget: the default,
    RECALL_TIMEOUT, is the background prefetch's; the search_memory tool passes
    MEMORY_SEARCH_TIMEOUT."""
    query = (query or "").strip()
    if len(query) < 4:
        return []
    ok, details = await invoke_ok("memory_search", {"query": query}, timeout=timeout)
    if not ok or details.get("unavailable"):
        return None
    results = details.get("results") or []
    out = []
    for item in results:
        s = _snippet(item) if _is_memory(item) else ""
        if s:
            out.append(s)
            if len(out) == max_results:
                break
    return out


# The gateway wraps external tool output in <<<EXTERNAL_UNTRUSTED_CONTENT id=...>>>
# markers (prompt-injection hygiene) and appends "Source: <url>" trailers. The voice
# model only needs clean prose to speak a one-sentence summary, so strip both.
_UNTRUSTED = re.compile(r"<<<[^>]*>>>")


def _clean(text: str) -> str:
    if not isinstance(text, str):
        return ""
    # web_fetch prepends a fixed multi-line "SECURITY NOTICE: ..." block before the
    # wrapped content — drop it up to the first wrapper marker.
    text = re.sub(r"SECURITY NOTICE:.*?(?=<<<EXTERNAL_UNTRUSTED)", "", text, flags=re.DOTALL)
    # drop the <<<...>>> wrapper markers and the "Source: ..." / "---" scaffolding.
    text = _UNTRUSTED.sub(" ", text)
    text = re.sub(r"(?m)^\s*Source:.*$", " ", text)
    text = text.replace("---", " ")
    return " ".join(text.split()).strip()


# A search provider that answers rather than lists (OpenClaw's perplexity plugin on an
# OpenRouter key, #533) gives details {"kind": "answer", "content": <answer>,
# "citations": [{"url": ...}, ...]}: Markdown with [n] citation markers, sometimes a
# list or a table, 100-1600 characters measured on the bench box. The voice model is to
# say it in a sentence or two, so it gets the answer as prose: links and web addresses
# out as owed.clean_outcome takes them (its _MD_LINK, _BRACKET_ADDR and
# tts_text.strip_urls_for_speech, so an address with http or www; and on a line that
# lost one as its label's value, the emptied label or a dangling dash, with owed's
# _EMPTY_LABEL and _DANGLING but stricter than owed: a line ending ":" is otherwise a
# list's lead-in, and stays), markup, headings, citation markers and tables
# out, list items as sentences, and a long answer cut, marked " ...". Nothing is cut
# for its words: an answer can end with an offer of more ("If you'd like, I can also list the late
# openings."), and ANSWER_NOTE asks the voice model not to repeat it.
# Telling an offer from an answer by its words lost answers (an offer and a warning on
# one line).
ANSWER_MAX_CHARS = 900
ANSWER_NOTE = ("Sum this answer up in a sentence or two in your own words. Do not repeat "
               "its own offers of more; offer only what you can do yourself.")
_CITE = re.compile(r"\s*\[\d{1,3}\](?:\s*\[\d{1,3}\])*")          # [1][12], not [2024]
# **bold**, *it*, `code`; not __: Perplexity bolds with **, and __init__ is a name
_MARKUP = re.compile(r"\*\*|`|(?<!\w)\*(?=\S)|(?<=\S)\*(?!\w)")
# A list item or heading opens its own line; a number that starts a line is an item's
# only up to two digits ("2023. was ..." is a year).
_LIST_ITEM = re.compile(r"(?m)^\s*(?:[-*+\u2022]|\d{1,2}[.)]|#{1,6})\s+")
_RULE = re.compile(r"^[-_*=]{3,}$")                        # ---, ___, ***
_TABLE_RULE = re.compile(r":?-+:?")                         # a separator row's cell: ---, :-:
_ENDS = ".!?:;,\u2026\u3002\uff01\uff1f\uff1b\uff0c\uff1a"   # incl. …。！？；，：
# A list item that runs on into the next takes no stop: "..., or" (and es/it: o, y, e).
# After a comma only, and a one-letter conjunction in lower case: "Vitamin E" and
# "vitamins A, C, E" end their items.
_RUNS_ON = re.compile(r",\s*(?:(?i:or|and|ed|oppure)|o|u|y|e)$")
# Where a sentence ends: a stop and a space, or a Chinese stop. Not one that looks like
# an abbreviation's ("U.S.", "vs.", "Dec. 3"): there the text would read whole. A guess
# (a list cannot hold every language's), so a cut prefers a line's end, and is marked.
_STOP = re.compile(r"(\S*)[.!?](?= )|[\u3002\uff01\uff1f]")
_ABBREVIATIONS = {"vs", "etc", "approx", "aprox", "incl", "no", "st", "mr", "mrs", "ms",
                  "dr", "sept", "corp", "prof", "ca", "tel"}
_CUT = " ..."


def _sentence_end(head: str) -> int:
    """The index of the last sentence-ending stop in `head`, or -1 (_STOP)."""
    end = -1
    for m in _STOP.finditer(head):
        word = m.group(1) or ""
        bare = word.strip("([\"'")
        if (m.group(0)[-1:] == "." and bare
                and ("." in bare or bare.lower() in _ABBREVIATIONS
                     or (bare.isalpha() and len(bare) <= 3 and bare[0].isupper()))):
            continue
        end = m.end() - 1
    return end


def _spoken_answer(text: str, cap: int = ANSWER_MAX_CHARS) -> str:
    """A provider's Markdown answer as prose for the voice model (the note above)."""
    # owed is heavy; only answers need it
    from teaport_brain.owed import _BRACKET_ADDR, _DANGLING, _EMPTY_LABEL, _MD_LINK
    from teaport_brain.tts_text import strip_urls_for_speech

    text = _UNTRUSTED.sub(" ", text or "")
    text = re.sub(r"(?m)^\s*Source: Web Search\s*$", " ", text)
    text = _MARKUP.sub("", _LIST_ITEM.sub("\n", _MD_LINK.sub(r"\1", _CITE.sub("", text))))
    lines = []
    for ln in text.splitlines():
        bare = _BRACKET_ADDR.sub("", strip_urls_for_speech(ln))
        if bare != ln:                  # an address went: so do a label or dash it left
            bare = _DANGLING.sub("", bare.rstrip())
            label, colon, value = ln.partition(":")
            # the address was the label's value ("Website: https://..."), not inside a
            # lead-in ("The library (www.example.org) hours:")
            if (_EMPTY_LABEL.match(bare.strip()) and colon and value.strip()
                    and not strip_urls_for_speech(_BRACKET_ADDR.sub("", value)).strip()):
                continue
        ln = " ".join(bare.split())
        if not ln or _RULE.match(ln):
            continue
        if ln.startswith("|") and ln.endswith("|"):        # a table row: its cells, listed
            cells = [c.strip() for c in ln.strip("|").split("|") if c.strip()]
            if all(_TABLE_RULE.fullmatch(c) for c in cells):   # |---|:--:|
                continue
            ln = ", ".join(cells)
        if ln:
            # a stop after a line that has none, so the joined text does not run on
            lines.append(ln if ln[-1] in _ENDS or _RUNS_ON.search(ln) else ln + ".")
    text = " ".join(lines)
    if len(text) <= cap:
        return text
    # Cut: after the last whole line (a list item, a paragraph) that fits, else at the
    # last sentence end, else at a word; past the first third. Marked, so the voice
    # model knows it has not got all of it.
    room = cap - len(_CUT)
    kept, size = [], 0
    for ln in lines:
        if size + len(ln) + (1 if kept else 0) > room:
            break
        kept.append(ln)
        size += len(ln) + (1 if len(kept) > 1 else 0)
    if size > cap // 3:
        return " ".join(kept) + _CUT
    head = text[:room]
    end = _sentence_end(head)
    if end > cap // 3:
        return head[:end + 1].rstrip() + _CUT
    return (head.rsplit(" ", 1)[0] if " " in head[cap // 2:] else head) + _CUT


def _site(citation) -> str:
    """A citation's site. OpenClaw 2026.10.5 gives {"url": ...}; a plain URL (a gateway
    that passes the plugin's own payload on) is read too."""
    url = citation.get("url") if isinstance(citation, dict) else citation
    try:
        host = urllib.parse.urlsplit(url).hostname if isinstance(url, str) else None
    except ValueError:                  # "http://[::1": no site
        host = None
    return (host or "").removeprefix("www.")


async def web_search(query: str, *, max_results: int = 4, timeout: float = 8.0) -> list[dict] | None:
    """Web search via the gateway's configured provider. Returns up to `max_results`
    {title, snippet, site} dicts (cleaned), or for a provider that answers (the note
    above) one {answer, sources, note} dict: the answer as prose, up to three of its
    sources' sites, and ANSWER_NOTE; [] if the search RAN but found nothing; or None if
    the search itself FAILED (provider down / bot-blocked / timeout), so the caller can
    surface 'search unavailable' rather than a false 'no results'."""
    query = (query or "").strip()
    if len(query) < 2:
        return []
    ok, details = await invoke_ok("web_search", {"query": query}, timeout=timeout)
    if not ok:
        return None
    results = details.get("results")
    if not results and isinstance(details.get("content"), str):
        answer = _spoken_answer(details["content"])
        if not answer:
            return []
        # the citations the answer cites, in the order it first cites them, then the
        # rest: a voice model that names a source names one the answer rests on
        citations = details.get("citations") or []
        order = [int(n) - 1 for n in re.findall(r"\[(\d{1,3})\]", details["content"])]
        order = list(dict.fromkeys(i for i in order if 0 <= i < len(citations)))
        order += [i for i in range(len(citations)) if i not in order]
        sources = []
        for i in order:
            site = _site(citations[i])
            if site and site not in sources:
                sources.append(site)
        return [{"answer": answer, "sources": sources[:3], "note": ANSWER_NOTE}]
    out = []
    for r in (results or [])[:max_results]:
        if not isinstance(r, dict):
            continue
        # OpenClaw's normalizeWebSearchOutput gives every provider's rows as {title, url,
        # snippet, siteName} (a provider's "description" is its snippet), each wrapped
        # as external content.
        out.append({
            "title": _clean(r.get("title", ""))[:140],
            "snippet": _clean(r.get("snippet", ""))[:320],
            "site": _clean(r.get("siteName", ""))[:80],
        })
    return out


async def web_fetch(url: str, *, max_chars: int = 1600, timeout: float = 10.0) -> str | None:
    """Fetch + extract the readable text of a web page via the gateway. Returns cleaned
    text (truncated to `max_chars`); '' if the page was reached but had no readable
    text; or None if the fetch FAILED (unreachable / blocked / timeout / bad URL), so
    the caller can say 'couldn't reach it' rather than 'no content'."""
    url = (url or "").strip()
    if not url.startswith("http"):
        return None
    ok, det = await invoke_ok("web_fetch", {"url": url}, timeout=timeout)
    if not ok:
        return None
    return _clean(det.get("text", ""))[:max_chars]


def _not_voice(pid: int):
    """The brain's unit puts the voice path last in line for the OOM killer
    (OOMScoreAdjust in teaport-brain.service), and a child inherits that. The cold CLI is
    a whole OpenClaw, not voice: it goes back to the default, so memory pressure takes it
    before the call."""
    try:
        with open(f"/proc/{pid}/oom_score_adj", "w") as f:
            f.write("0")
    except OSError:
        pass  # not Linux, or the child has already exited


# How long a CLI run that is being stopped gets for its own teardown (SIGTERM) before
# what is left of it is SIGKILLed. openclaw.mjs's respawn bridge passes a SIGTERM on to
# its child's tree after about 1 s and SIGKILLs that tree a second later; this is past it.
_END_GRACE_S = 2.5
# The ends still under way (_end_cli), held so the event loop keeps them until they run.
_ENDING: set = set()


def _proc_start(pid: int) -> int | None:
    """Process `pid`'s start time (/proc/<pid>/stat field 22, clock ticks since boot),
    which tells it from a later process given the same pid. None: no such process."""
    try:
        with open(f"/proc/{pid}/stat") as f:
            return int(f.read().rsplit(") ", 1)[1].split()[19])
    except (OSError, IndexError, ValueError):
        return None


def _tree(pid: int) -> list[tuple[int, int]]:
    """Process `pid` and every descendant, as (pid, start time), parents first."""
    children: dict[int, list[int]] = {}
    try:
        entries = os.listdir("/proc")
    except OSError:
        return []            # no /proc (not Linux)
    for d in entries:
        if not d.isdigit():
            continue
        try:
            with open(f"/proc/{d}/stat") as f:
                ppid = int(f.read().rsplit(") ", 1)[1].split()[1])
        except (OSError, IndexError, ValueError):
            continue
        children.setdefault(ppid, []).append(int(d))
    out, todo = [], [pid]
    while todo:
        p = todo.pop(0)
        start = _proc_start(p)
        if start is not None:
            out.append((p, start))
            todo.extend(children.get(p, ()))
    return out


def _signal_tree(tree: list[tuple[int, int]], sig: int) -> None:
    """`sig` to each process of `tree` still the one walked (same start time), and to
    the process group each leads -- the CLI's own (it is a session leader:
    _run_openclaw's start_new_session) and any its children set up -- so what joined a
    group after the walk is reached too."""
    for pid, start in tree:
        if _proc_start(pid) != start:
            continue  # gone, or the pid is another process's now
        try:
            if os.getpgid(pid) == pid:
                os.killpg(pid, sig)
            else:
                os.kill(pid, sig)
        except (ProcessLookupError, PermissionError):
            pass


def _end_cli(proc) -> None:
    """Stop a CLI run that timed out or was cancelled, all of it (#246). Not
    proc.kill(): the direct child is often not the process doing the work. A host
    install's openclaw.mjs respawns itself on Linux (to add --disable-warning), and
    off a terminal it starts that child in a session of its own (detachForProcessTree),
    so neither a SIGKILL of the parent nor of its process group reaches it: the
    respawned CLI ran on -- a cold Node OpenClaw, a few hundred MB, until it finished.

    So the whole tree, walked from /proc (_tree) while the launcher still holds it --
    it waits on its child, so the tree stands until it is signalled: SIGTERM (what the
    respawn bridge itself passes on, and what lets Node shut down), then, after
    _END_GRACE_S, SIGKILL to whatever of it is left. All of it in the background, the
    walk too, off the event loop (it reads every process's stat): the consult's
    timeout or a barge-in returns at once, and the voice pipeline is not held up at
    the moment it has to cut the reply and listen."""
    if proc.returncode is not None:
        return  # exited and reaped already: its pid may be another process's now

    async def end():
        if proc.returncode is not None:
            return  # reaped meanwhile (the child watcher's thread reaps before it tells)
        tree = await asyncio.to_thread(_tree, proc.pid)
        if not tree:
            if proc.returncode is None:
                try:
                    proc.kill()  # no /proc to walk (not Linux): the child, as before
                except ProcessLookupError:
                    pass
            return
        _signal_tree(tree, signal.SIGTERM)
        await asyncio.sleep(_END_GRACE_S)
        _signal_tree(tree, signal.SIGKILL)

    t = asyncio.get_running_loop().create_task(end())
    _ENDING.add(t)
    t.add_done_callback(_ENDING.discard)


def child_env(environ=None, uid: int | None = None) -> dict:
    """The environment every `openclaw` CLI run gets (_run_openclaw): this process's,
    without OPENCLAW_GATEWAY_URL, with the CLI's own directory first on PATH, and
    XDG_RUNTIME_DIR=/run/user/<uid> when it is unset and that directory exists."""
    env = {k: v for k, v in (os.environ if environ is None else environ).items()
           if k != "OPENCLAW_GATEWAY_URL"}
    env["PATH"] = os.path.dirname(OPENCLAW_BIN) + os.pathsep + env.get("PATH", "")
    if not env.get("XDG_RUNTIME_DIR"):
        run_dir = f"/run/user/{os.getuid() if uid is None else uid}"
        if os.path.isdir(run_dir):
            env["XDG_RUNTIME_DIR"] = run_dir
    return env


async def _run_openclaw(args: list[str], *, timeout: float, capture: bool,
                        stdin: bytes | None = None) -> tuple[int, bytes, bytes]:
    """Run the `openclaw` CLI as a subprocess, returning (returncode, stdout, stderr).
    Every openclaw CLI run in the brain comes through here (the cold consult, the memory
    reindex, pairing's device and setup-code calls, the device key's reload: agent_key.py).
    `stdin`: what the CLI reads on its standard input -- a secret goes this way, never as
    an argument (an argument is in every process listing).
    Adds the CLI's dir to PATH (it needs its sibling node). Cancellable — on
    CancelledError, as on the timeout, it stops the CLI's whole process tree, the
    respawned CLI with it, so a barge-in can abort an in-flight consult (_end_cli).
    Raises on spawn/timeout. A deployment shim that runs the CLI inside a sandbox (the
    NemoClaw exec wrapper) is stopped the same way; what the sandbox's own exec leaves
    running inside it is the shim's to end.
    OPENCLAW_GATEWAY_URL is left out of the child's environment: here it is the brain's
    own setting (the HTTP lane, brain.env), but the CLI reads the same name as a gateway
    override and then refuses its configured credentials ("gateway url override requires
    explicit credentials", rc 1). Without it the CLI talks to the gateway its own config
    names, as it does when an operator runs it.
    XDG_RUNTIME_DIR is set to the run user's /run/user/<uid> when it is missing and that
    directory exists (child_env): the brain is a system unit with no user session, and
    the user's runtime directory is where a user-session tool looks for it (on the box,
    `systemctl --user` from the brain's environment fails without it)."""
    proc = await asyncio.create_subprocess_exec(
        OPENCLAW_BIN, *args,
        # stdin=None is create_subprocess_exec's own default: the same run either way.
        stdin=asyncio.subprocess.PIPE if stdin is not None else None,
        stdout=asyncio.subprocess.PIPE if capture else asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
        env=child_env(),
        start_new_session=True,  # its own process group (_signal_tree)
    )
    _not_voice(proc.pid)
    try:
        out, err = await asyncio.wait_for(proc.communicate(stdin), timeout=timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        _end_cli(proc)
        raise
    # communicate() has waited for the exit, so the code is set (its wait() at the end).
    return cast(int, proc.returncode), (out or b""), (err or b"")


async def settle() -> None:
    """Wait out the ends of stopped CLI runs (_end_cli) still under way: for a caller
    whose event loop is about to close (asyncio.run in a thread), which would otherwise
    cancel an end before it signalled anything."""
    while _ENDING:
        await asyncio.gather(*list(_ENDING), return_exceptions=True)


def _completions_sync(message: str, token: str, timeout: float) -> str | None:
    body = json.dumps({"model": agent_model(),
                       "messages": [{"role": "user", "content": message}]}).encode()
    req = urllib.request.Request(
        f"{GATEWAY_URL}/v1/chat/completions", data=body,
        headers={"Authorization": f"Bearer {token}",
                 "Content-Type": "application/json"},
        method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.load(r)
    choices = d.get("choices") or []
    text = ((choices[0].get("message") or {}).get("content") if choices else "") or ""
    return text.strip() or None


@dataclass(frozen=True)
class ConsultOutcome:
    """What one consult produced. `text` is the agent's answer, or None, and then
    `failure` says why: "timeout" (the budget ran out first), "error" (the gateway,
    the agent or its model provider failed or refused), or "empty" (the agent finished
    with nothing to say). `detail` is for the log line and the follow-up's wording."""
    text: str | None
    failure: str | None = None
    detail: str = ""


def _warm_lane_error(e: BaseException) -> tuple[str, str, bool, bool]:
    """(failure, detail, gateway_answered, worth_retrying) for one warm-lane exception.

    `gateway_answered` decides the fallback: a gateway that answered at all is up and
    owns the state directory, so the cold `--local` CLI cannot run beside it (it exits
    rc=1, "A Gateway is running for this state directory"). `worth_retrying` is false
    for the answers a second attempt cannot change: a timeout means the budget is gone,
    and a 4xx such as 402 Payment Required (seen live twice on 2026-10-01: the model
    provider out of credit) refuses the retry exactly as it refused the first."""
    if isinstance(e, urllib.error.HTTPError):
        retry = e.code in (408, 429) or e.code >= 500
        return "error", f"HTTP {e.code} {e.reason}", True, retry
    if isinstance(e, urllib.error.URLError):
        if isinstance(e.reason, TimeoutError):
            return "timeout", "the gateway did not answer in time", True, False
        return "error", f"gateway unreachable ({e.reason})", False, True
    if isinstance(e, TimeoutError):
        return "timeout", "the agent did not finish in time", True, False
    return "error", repr(e), True, True


async def _completions_consult(message: str, *,
                               timeout: float) -> tuple[ConsultOutcome, bool | None]:
    """WARM-LANE consult: one full agent turn on the already-running gateway
    daemon via its OpenAI-compatible endpoint — ~7s including Discord channel
    actions, vs ~25s for the cold --local CLI spawn. Requires exactly ONE thing:
    gateway.http.endpoints.chatCompletions.enabled=true in the OpenClaw config.
    That endpoint is a STOCK OpenClaw feature but ships DISABLED ("default:
    false"), so teaport's installer turns it on (install.sh agent_openclaw /
    agent_nemoclaw); on an already-set-up box the manual form is
    `openclaw config set gateway.http.endpoints.chatCompletions.enabled true`
    + a gateway restart. A box where it is off 404s here and the caller falls
    back to the CLI lane.

    The openshell-dialback-locality dist-patch (NemoClaw fork commit 1e72408)
    is NOT a requirement for this call — an earlier version of this note wrongly
    bundled it in. It is gated on OPENSHELL_SANDBOX=1 and only matters when a
    warm-lane turn drives a CHANNEL action THROUGH the NemoClaw sandbox egress
    proxy (the device-pairing dial-back loop). On bare OpenClaw (no sandbox) the
    config flag alone makes this lane work.

    Returns (outcome, gateway_answered); never raises. gateway_answered is None
    when there is no token to ask with, so nothing is known about the gateway."""
    token = _token()
    if not token:
        return ConsultOutcome(None, "error", "no gateway token"), None
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    outcome = ConsultOutcome(None, "timeout", "no budget for the warm lane")
    answered = True
    # Deliberately stdlib, not tenacity: the nontrivial part is the deadline
    # budget below, which a retry library doesn't provide. If retry policy
    # ever appears in a second/third caller (web_search backoff, engine
    # reconnects), migrate them all to one shared library then.
    for attempt in (1, 2):
        remaining = deadline - loop.time()
        if remaining < 5:
            break
        try:
            text = await asyncio.wait_for(
                loop.run_in_executor(None, _completions_sync, message, token, remaining),
                timeout=remaining + 0.5)
        except Exception as e:  # noqa: BLE001 — warm lane is best-effort by design
            if (attempt == 1 and _needs_an_agent(e)
                    and (fall_back_to_main("a consult") or agent_id())):
                continue   # the same turn, asked again at once of the fallback agent (this
                # consult's switch, or another caller's made while it was in flight)
            failure, detail, answered, retry = _warm_lane_error(e)
            outcome = ConsultOutcome(None, failure, detail)
            logger.info("warm-lane consult attempt {} failed: {} ({})",
                        attempt, failure, detail)
            if attempt == 1 and retry:
                # Sporadic gateway faults happen (observed: one HTTP 408 seven
                # seconds into a healthy turn; a concurrency probe cleared the
                # busy-lane theory). One short retry is far cheaper than
                # surrendering to the ~30s cold-CLI fallback.
                await asyncio.sleep(3)
                continue
            break
        if text is None:
            # The turn ran and ended with no text. Asking again would rerun the
            # whole turn (and repeat any action it took) for the same nothing.
            return ConsultOutcome(None, "empty", "the agent finished with no text"), True
        return ConsultOutcome(text), True
    return outcome, answered


# The /v1/chat/completions refusal for "openclaw" with several agents and none default
# (OpenClaw 2026.10.5 AgentSelectionRequiredError, sent as a 400 invalid request):
# "Multiple agents are configured, but <surface> has no explicit owner. ..."
_NO_OWNER = re.compile(r"Multiple agents are configured, but .* has no explicit owner")


def _needs_an_agent(e: BaseException) -> bool:
    """This warm-lane failure is the gateway's own "pick an agent" 400, and nothing else:
    any other 400 is the request's own fault, and keeps the box on the gateway's default."""
    if not (isinstance(e, urllib.error.HTTPError) and e.code == 400):
        return False
    try:
        return bool(_NO_OWNER.search(e.read().decode("utf-8", "replace")))
    except Exception:  # noqa: BLE001 -- an unreadable body is not that refusal
        return False


# HTTP answers that mean the warm lane itself is missing (the chat-completions
# endpoint is disabled), not that the turn failed: only these are worth the CLI.
_LANE_MISSING = ("HTTP 404", "HTTP 405")


async def agent_consult(message: str, *, session_key: str | None = None,
                        timeout: float = CONSULT_TIMEOUT) -> ConsultOutcome:
    """Run ONE OpenClaw agent turn via the gateway (the 'consult') and return its
    outcome. The rich, slow path: full agent context/tools/skills/memory on the agent's
    model — used for delegated questions. Best-effort: never raises into the realtime
    pipeline; cancellable (kills the child)."""
    message = (message or "").strip()
    if not message:
        return ConsultOutcome(None, "error", "empty request")
    # Warm lane first: the gateway daemon is already running, so a consult
    # there skips the entire CLI/plugin cold start.
    _loop = asyncio.get_running_loop()
    _deadline = _loop.time() + timeout
    warm, answered = await _completions_consult(message, timeout=timeout)
    if warm.text is not None:
        return warm
    # The CLI is a fallback for a MISSING warm lane, not a second try at a failed
    # turn. A timeout, an empty turn, a 402 or a 5xx came from the same gateway and
    # model the CLI would use, so rerunning the request there only doubles the wait
    # before the same failure (observed live: 45s warm + 60s cold = 105s of "hang
    # tight"; and 2026-10-01, 402 twice and then a CLI that could not even start).
    if answered and not warm.detail.startswith(_LANE_MISSING):
        return warm
    timeout = _deadline - _loop.time()
    # Under ~20s the CLI cannot finish anyway.
    if timeout < 20:
        logger.debug("agent_consult: no budget left after warm lane; giving up")
        return ConsultOutcome(None, "timeout", f"no budget left for the CLI ({warm.detail})")
    # One fresh session per consult. A shared key ("voice:main") proved doubly
    # broken: rapid consecutive consults collide on one session file ("session
    # file changed while embedded prompt", rc=1), and old failure turns poison
    # the context so the agent answers from memory instead of acting. The
    # brain sends self-contained requests, so no cross-consult context is lost.
    if session_key is None:
        session_key = f"voice:consult-{uuid.uuid4().hex[:10]}"
    args = ["agent", *agent_args(), "--session-key", session_key,
            "-m", message, "--json"]
    if not answered:
        # --local only when no gateway answered: it runs the agent embedded in the
        # CLI process, which the CLI refuses while a gateway owns the state directory
        # ("A Gateway is running for this state directory ... Run without --local to
        # use it"). With the gateway up but its chat-completions endpoint disabled,
        # the plain CLI dispatches the turn through the gateway instead.
        #
        # On NemoClaw appliances the embedded run is also what completes channel tool
        # calls (gateway dispatch lands in an endless device-pairing loop, NemoClaw
        # #4616 family); the installer enables the warm lane there, so this path is
        # only reached when that gateway is down.
        args.insert(1, "--local")
    try:
        rc, out, err = await _run_openclaw(args, timeout=timeout, capture=True)
    except asyncio.CancelledError:
        raise  # barge-in: propagate so the task actually cancels
    except TimeoutError:
        return ConsultOutcome(None, "timeout", "the CLI agent did not finish in time")
    except Exception as e:  # noqa: BLE001 — best-effort
        logger.debug("agent_consult failed: {}", e)
        return ConsultOutcome(None, "error", f"CLI failed to run ({e!r})")
    text = _consult_payload_text(out)
    if rc != 0:
        # Keep the full stderr for postmortem — the log line is truncated.
        try:
            with open(CONSULT_ERR_FILE, "wb") as f:
                f.write(err)
        except OSError:
            pass
        tail = err.decode("utf-8", "ignore").strip()[-300:]
        if text:
            # Observed live: the --local run can complete the work (message
            # posted, receipt in stdout) and STILL exit nonzero on teardown.
            # Trust the payload — reporting failure after a successful action
            # is worse than tolerating a noisy exit.
            logger.warning("agent_consult: nonzero exit rc={} but payload present — "
                           "using it ({})", rc, tail[:120] or "(no stderr)")
            return ConsultOutcome(text)
        logger.warning("agent_consult: openclaw exited rc={}: {}", rc, tail or "(no stderr)")
        return ConsultOutcome(None, "error", f"CLI exited rc={rc}: {tail[-120:]}")
    if not text:
        return ConsultOutcome(None, "empty", "the CLI agent finished with no text")
    return ConsultOutcome(text)


def cli_json(out: bytes, want=lambda d: True) -> dict | None:
    """The CLI's --json result: the last top-level JSON object on stdout that `want`
    accepts. Plugin and proxy banners can come before it (and, from a --local run,
    after it), so stdout is not one document; each object starts on a line of its own,
    one line (dashboard) or pretty-printed (devices list, agent). Objects nested inside
    one already read are not candidates. None when no object qualifies: a caller that
    needs a key says so in `want` rather than reading a banner's object as an empty
    result."""
    raw = out.decode("utf-8", "ignore")
    decoder = json.JSONDecoder()
    found, pos = None, 0
    for m in re.finditer(r"^[ \t]*\{", raw, re.M):
        start = m.end() - 1
        if start < pos:
            continue  # inside an object already read
        try:
            obj, end = decoder.raw_decode(raw, start)
        except ValueError:
            continue
        pos = end
        if isinstance(obj, dict) and want(obj):
            found = obj
    return found


def _consult_payload_text(out: bytes) -> str | None:
    # --local runs interleave plugin/proxy banners on stdout ahead of the payload;
    # strict whole-stdout json.loads broke on those banners and silently ate every
    # consult. cli_json skips them.
    d = cli_json(out, lambda d: "payloads" in d or isinstance(d.get("result"), dict))
    if d is None:
        return None
    try:
        payloads = d.get("payloads") or (d.get("result") or {}).get("payloads") or []
        text = (payloads[0].get("text") if payloads else "") or ""
        return text.strip() or None
    except Exception:  # noqa: BLE001
        return None


async def reindex_memory(*, timeout: float = 30.0) -> bool:
    """Reindex the memory store so a freshly-written note is *semantically* recallable —
    a write is keyword-recallable at once, but the bge-m3 vector index is stale until this
    runs. Subprocess `openclaw memory index`; best-effort, returns whether it succeeded."""
    try:
        rc, _, _ = await _run_openclaw(
            ["memory", "index", *agent_args()], timeout=timeout, capture=False)
        return rc == 0
    except Exception as e:  # noqa: BLE001
        logger.debug("reindex_memory failed: {}", e)
        return False


def remember_note(fact: str) -> bool:
    """Append a fact to TODAY's shared memory note (`memory/YYYY-MM-DD.md`) — the same
    file the OpenClaw text agent writes — matching its `[Wed YYYY-MM-DD HH:MM TZ] …`
    line format. The store is shared, so a voice-saved memory is recalled by voice AND
    text. Synchronous + deterministic; the append is ~instant (keyword-recallable at
    once). Call `reindex_memory()` after (in the background) to make it *semantically*
    recallable. Best-effort: returns False on any failure, never raises."""
    fact = " ".join((fact or "").split())  # collapse whitespace/newlines to one line
    if not fact:
        return False
    try:
        os.makedirs(MEMORY_DIR, exist_ok=True)
        now = datetime.datetime.now().astimezone()  # tz-aware local time (for %Z)
        stamp = now.strftime("[%a %Y-%m-%d %H:%M %Z]")
        path = os.path.join(MEMORY_DIR, now.strftime("%Y-%m-%d") + ".md")
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{stamp} {fact}\n")
        return True
    except OSError as e:  # best-effort
        logger.debug("remember_note failed: {}", e)
        return False

