#
# teaport — voice-agent tools
#
# A small set of fast, REAL tools (the old "Special Pesto" / Hacker-News demo tools
# are gone). Two read the box directly (host status, time); three call the co-resident
# OpenClaw gateway over loopback (openclaw_client) so the voice agent shares the
# OpenClaw agent's actual capabilities — web search, web fetch, and the shared
# long-term memory — instead of canned demo data.
#
# Handlers are async and strictly best-effort: a failure returns a small payload for
# the model to speak around, never an exception into the realtime pipeline. The
# gateway calls take ~0.5-2s; that's a brief, acceptable pause on a voice turn.
#
# THE TOOL CONTRACT. Every tool is one `Tool` record in TOOLS (bottom of the schemas):
#   - its schema (what the model sees) and its handler (bound per session);
#   - an on/off switch, TEAPORT_TOOL_<NAME>, with a per-tool default
#     (docs/src/content/docs/reference/settings.md, "Tools"; all of today's tools
#     default on, restart_session off);
#   - what it NEEDS to work: "agent" (the co-resident OpenClaw gateway,
#     TEAPORT_AGENT=openclaw, see agent_backend.py), "tts" (the session's voice),
#     "client:<feature>" (the connected client can do it, announced on /talk as
#     ?features=...), "host:<part>" (something installed on this box: HOST_CHECKS),
#     "call_prompt" (a conversation a phone call can ask to make way: call_prompt.py), or
#     "room_or_talk" (the session is the room mic or a Talk session, never a phone call
#     nor a named bridge such as Discord: ToolContext.front_end and .via);
#   - its call timeout and the phrase the system prompt names it with.
# active_tools() is the ONE place that decides which tools a session has: the schema
# the model is offered, the handlers registered on the LLM and the tools the system
# prompt names (persona.build_system_prompt) all come from it, so they cannot disagree.
# A tool switched off, or missing what it needs, is not offered, not registered and
# not named.
#
# Client tools (needs "client:<feature>") are performed by the client, not here: the
# handler sends {"type": "client_tool", "call_id", "name", "args"} and waits for the
# client's {"type": "tool_result", "call_id", "result"} (the same message, and the same
# consult_bridge registry, the plugin already answers consults with). Only a client
# that announced the feature is ever asked; the local audio bridge
# (local_audio.py) announces volume and restart. The brain calls one itself for one tool:
# end_conversation, in a room whose model said its goodbye and did not call it
# (goodbye.py, #221), or that heard "go to sleep" (goodbye.SleepPhrase), with "said": true
# beside the args -- the goodbye has played.
#
# Host-run tools (HOST_RUN_TOOLS) are OpenClaw's own, by its name and schema, and run
# by its side of a Talk session: openclaw_agent_consult (the relay runs it) and
# openclaw_agent_control (the Talk client runs it). The handler sends the call as a
# {"type": "tool_call"} the plugin hands to the relay (onToolCall), and the result comes
# back the way a client tool's does: a tool_result for the call's id (_ask_client).
# Only the plugin's session has a relay to run the consult (ToolContext.relay: it
# announced ?features=relay, or the run-control protocol only the plugin speaks); every
# other session's consult goes straight to the gateway/CLI lane, with no call sent and no
# ack waited for (#78).
#

import asyncio
import functools
import os
import re
import time
import unicodedata
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, cast

from loguru import logger

from pipecat.adapters.schemas.function_schema import FunctionSchema
from pipecat.adapters.schemas.tools_schema import ToolsSchema
from pipecat.frames.frames import (
    FunctionCallResultProperties,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    OutputTransportMessageUrgentFrame,
    TTSSpeakFrame,
)
from pipecat.processors.frame_processor import FrameDirection
from pipecat.services.llm_service import FunctionCallParams

if TYPE_CHECKING:
    from teaport_brain.run_control import ControlWords

from teaport_brain.conversation_log import quoted
from teaport_brain import browser_idle
from teaport_brain import common_words
from teaport_brain import consult_bridge
from teaport_brain import i18n
from teaport_brain import openclaw_client as oc
from teaport_brain.owed import CANCELLED_NOTE, clean_outcome
from teaport_brain.agent_backend import HAS_AGENT
from teaport_brain.captions import caption_ahead
from teaport_brain.engine_tts import ENGINE_VOICES, LANG_NAMES, VOICE_NAMES, offered_voices
from teaport_brain.settings import setting

# Agent-first mode. Defined HERE and imported by gateway_server, not parsed separately in
# both: two copies of `os.getenv(...) in ("1","true")` could disagree if either was edited
# alone, leaving the mode half-enabled — the strict router directive installed while this
# module still spoke the consult's acknowledgement the directive exists to suppress. It also
# only accepted 1/true, so `TEAPORT_AGENT_FIRST=on` silently meant off while
# docs/src/content/docs/guides/configuration.md ("Change a setting in a configuration file")
# promised otherwise; setting() reads it by the documented table.
AGENT_FIRST = setting("TEAPORT_AGENT_FIRST")
# Agent-first routes EVERY turn through openclaw_agent_consult; without a gateway that tool
# is not registered, so the directive would send every turn to a tool that does not exist.
if AGENT_FIRST and not HAS_AGENT:
    logger.warning("TEAPORT_AGENT_FIRST is on but TEAPORT_AGENT=none — ignoring it "
                   "(agent-first needs a gateway to consult)")
    AGENT_FIRST = False

# The engine's serve log (decode ms/step lives here). Override per host.
ENGINE_LOG = setting("ENGINE_LOG")

HOST_STATUS = FunctionSchema(
    name="get_host_status",
    description=(
        "Get the live status of the machine this assistant runs on (an NVIDIA "
        "Jetson Orin Nano): free memory, CPU load, and the speech engine's "
        "current decode speed. Use it whenever the user asks how you're doing, "
        "how much memory or compute you have, or how fast you're running."
    ),
    properties={},
    required=[],
)

CURRENT_TIME = FunctionSchema(
    name="get_current_time",
    description="Get the current local date and time.",
    properties={},
    required=[],
)

WEB_SEARCH = FunctionSchema(
    name="web_search",
    description=(
        "Search the web for current or factual information you don't already know — "
        "news, weather, sports, prices, recent events, definitions, or anything you're "
        "unsure about. Use it instead of guessing. Returns a few top results, or an "
        "answer with its sources, to summarize aloud in one or two sentences."
    ),
    properties={"query": {"type": "string", "description": "What to search for"}},
    required=["query"],
)

WEB_FETCH = FunctionSchema(
    name="web_fetch",
    description=(
        "Fetch and read the contents of a specific web page. Use when the user gives "
        "you a URL, or to read more detail from one of your web_search results."
    ),
    properties={"url": {"type": "string", "description": "The full URL to fetch"}},
    required=["url"],
)

SEARCH_MEMORY = FunctionSchema(
    name="search_memory",
    description=(
        "Search your shared long-term memory — things the user told you earlier, by "
        "voice or by text. Use it when they refer back to something they told you, or "
        "ask what you know or remember about them."
    ),
    properties={"query": {"type": "string", "description": "What to recall"}},
    required=["query"],
)

REMEMBER = FunctionSchema(
    name="remember",
    description=(
        "Save a fact to your shared long-term memory when the user asks you to remember, "
        "note, or save something about them — a preference, relationship, plan, or life "
        "detail (e.g. 'remember that my dog is Biscuit', 'note that I prefer tea'). It "
        "becomes recallable later, by voice or by text. Don't use it for passing chit-chat "
        "or things you'd just look up."
    ),
    properties={"fact": {
        "type": "string",
        "description": "The fact to remember, as one clear standalone sentence about the user",
    }},
    required=["fact"],
)

# The consult: OpenClaw's own tool, by its name and schema, on every front end (#230).
# OpenClaw hands it to a Talk session with the session (req.tools, the plugin's
# session_config frame), and the plugin serves it to the room mic and the phone with
# their voice context (host_context.fetch); a session given it is offered THAT schema
# (host_tool_schemas below). This is the copy for a session the host gave none to: a
# gateway that could not answer (starting, restarting, a plugin or an OpenClaw too old),
# a plugin that predates session_config. It is REALTIME_VOICE_AGENT_CONSULT_TOOL from
# OpenClaw's src/talk/agent-consult-tool.ts as 2026.9.7 has it (the appliance's version;
# exported from openclaw/plugin-sdk/realtime-voice), copied exactly: name, description,
# parameters, confirmationId included. Keep it that way; a wording of our own belongs in
# the overlay, not here, and a field of our own in CONSULT_STATUS below.
OPENCLAW_AGENT_CONSULT = FunctionSchema(
    name="openclaw_agent_consult",
    description=(
        "Delegate the caller's request to the configured OpenClaw agent for normal "
        "tool-backed work, actions, context, memory, or reasoning before speaking."
    ),
    properties={
        "question": {
            "type": "string",
            "description": "The concrete question or task the user asked.",
        },
        "context": {
            "type": "string",
            "description": "Optional relevant context or transcript summary.",
        },
        "responseStyle": {
            "type": "string",
            "description": "Optional style hint for the spoken answer.",
        },
        "confirmationId": {
            "type": "string",
            "description": ("Server-issued confirmation id from a prior "
                            "VOICE_CONFIRMATION_REQUIRED result, supplied only after the "
                            "user explicitly confirms aloud."),
        },
    },
    required=["question"],
)

# The brain's own field on the consult (#120): a few words for the LISTENER on what is
# being done, which the brain says while the consult runs: the acknowledgement when the
# model called the tool without a word ("Sure — looking up pastry shops on Burnet
# Road.", _fallback_line) and the first progress line ("Still looking up ...",
# _progress_line). Those lines used to be cut from `question`, which the model writes
# for the agent, not for the listener, and it showed (the box, 2026-10-09): "Still
# working on that — Fetch the current top story headline from Hacker News.", "... —
# Please summarize the latest news headlines for the user.", and a long one cut off
# mid-thought. The model writes this in the same tool call: no extra inference.
# Not OpenClaw's: build_tools_schema adds it to whichever consult schema is offered (the
# host's, or the copy above, which stays exactly OpenClaw's), and _consult_args leaves it
# out of the call the relay and the CLI lane are sent. Optional, and read defensively
# (_status_phrase): missing or malformed, the plain lines are said.
CONSULT_STATUS = "statusPhrase"
_CONSULT_STATUS_PROPERTY = {
    "type": "string",
    "description": (
        "A few words (ten at most) telling the listener what you are doing for them, "
        "which they hear while the agent works: \"Sure — <this>.\", later \"Still "
        "<this>.\". Say it to the listener, in the language you are speaking, never as "
        "an instruction to the agent; in English start with an -ing word, e.g. \"looking "
        "up pastry shops on Burnet Road\"."
    ),
}

# OpenClaw's run control for a consult in flight (#230): status, cancel, steer or followup,
# in any phrasing or language. It is REALTIME_VOICE_AGENT_CONTROL_TOOL from OpenClaw's
# src/talk/agent-run-control-shared.ts as 2026.9.7 has it, copied exactly like the consult
# above, for a Talk session whose host gave no definition (it always gives one today:
# req.tools is [consult, control] for an external provider). Offered on Talk only
# (needs "run_control"): the Control UI runs it (handleToolCall ->
# submitRealtimeTalkAgentControl -> talk.session.steer) and submits the result back, the
# way consult results come. The room mic and the phone have no relay and no run control.
OPENCLAW_AGENT_CONTROL = FunctionSchema(
    name="openclaw_agent_control",
    description=(
        "Control an active OpenClaw tool-backed voice run. Use this when the caller asks "
        "in any language for status/progress, cancellation, a redirect/change to the "
        "active work, or a follow-up after the current work. Do not use this for ordinary "
        "greetings or chatter unless the caller is asking about the active work."
    ),
    properties={
        "text": {
            "type": "string",
            "description": "The caller's exact spoken request or a concise semantic equivalent.",
        },
        "mode": {
            "type": "string",
            "enum": ["status", "steer", "cancel", "followup"],
            "description": ("status for progress questions, cancel for stop/abort, steer for "
                            "changing the current work, followup for work to do after the "
                            "current result."),
        },
    },
    required=["text", "mode"],
)
# The tools OpenClaw's side of a Talk session runs, by OpenClaw's contract (module
# comment): the host's schema replaces the brain's copy (host_tool_schemas), the handler
# sends the call the relay acts on. They are the only {"type": "tool_call"} the brain
# sends: the relay runs every consult it is handed and the Talk client every other call
# it is shown, so a call for any other tool would be run, or refused, by OpenClaw (_wrap).
HOST_RUN_TOOLS = frozenset({OPENCLAW_AGENT_CONSULT.name, OPENCLAW_AGENT_CONTROL.name})

LIST_VOICES = FunctionSchema(
    name="list_voices",
    description=(
        "List the speaking voices available to you, grouped by language, plus your "
        "current voice. Use it before switching if you're unsure of voice names."
    ),
    properties={},
    required=[],
)

# Every id the engine will accept, flattened from the same table
# _switch_voice checks against.
_ALL_VOICES = sorted({v for vs in ENGINE_VOICES.values() for v in vs})

SWITCH_VOICE = FunctionSchema(
    name="switch_voice",
    description=(
        "Switch your speaking voice. The voice's language becomes your speaking "
        "language, so use this when the user starts speaking a different language "
        "(pick a voice for that language, then reply in it) or when they ask for a "
        "different voice."
    ),
    properties={"voice": {
        "type": "string",
        # The valid set, not three examples. Given only examples the model has to either
        # guess the id or spend a turn on list_voices to find it, and both go wrong:
        # measured 2026-08-23, gemma-4-31b-it guessed 'nova', 'Liam' and 'en_gb_emma' for
        # three ordinary requests -- all rejected by _switch_voice, so the user heard "I
        # couldn't find a voice called Liam" -- while gpt-oss-120b and qwen3.8-27b avoided
        # guessing only by calling list_voices first, which costs a whole extra round trip
        # before anything is spoken. An enum removes the choice: providers constrain the
        # argument to it, so an invalid id cannot be produced and no lookup is needed.
        #
        # Built from ENGINE_VOICES, which is what _switch_voice validates against, so the
        # advertised set and the accepted set cannot drift apart.
        "enum": _ALL_VOICES,
        "description": "Exact voice id. The first letter is the language (a=US English, "
                       "b=British, e=Spanish, f=French, h=Hindi, i=Italian, j=Japanese, "
                       "p=Portuguese, z=Mandarin) and the second is the gender (f/m), so "
                       "the Nova voice is 'af_nova' and Liam is 'am_liam'. Mandarin voices "
                       "are their names in pinyin: 云希 is 'zm_yunxi'.",
    }},
    required=["voice"],
)

SET_VOLUME = FunctionSchema(
    name="set_volume",
    description=(
        "Change the volume of the speaker you talk through, when the user asks you to "
        "be louder, quieter, or to set a level. Give either direction or level. "
        "Returns the new level (percent) to mention in a few words."
    ),
    properties={
        "direction": {"type": "string", "enum": ["louder", "quieter"],
                      "description": "A step up or down"},
        "level": {"type": "integer", "minimum": 0, "maximum": 100,
                  "description": "An exact level in percent (0 is silent)"},
    },
    required=[],
)

RESTART_SESSION = FunctionSchema(
    name="restart_session",
    description=(
        "Start a fresh conversation: this session ends and a new one begins with an "
        "empty context and a greeting. Only when the user explicitly asks to restart, "
        "reset, or start over. Call it straight away, with no line before it; when it "
        "returns, say one short goodbye — the restart happens once that has played."
    ),
    properties={},
    required=[],
)

END_CONVERSATION = FunctionSchema(
    name="end_conversation",
    description=(
        "End this conversation and go back to sleep (back to waiting for the wake word) "
        "when the user is done with you: they say goodnight, that's all, thanks that's "
        "it, go to sleep, stop listening, or the like, in any language. Not when they "
        "merely mention sleep or ending something. Call it straight away, with no line "
        "before it; when it returns, say one short goodbye — the box sleeps once that "
        "has played. Woken again soon, you continue where you left off."
    ),
    properties={},
    required=[],
)

ANSWER_PHONE_CALL = FunctionSchema(
    name="answer_phone_call",
    description=(
        "The user's answer when you have just asked whether to step away for a phone "
        "call that is coming in (\"Someone's calling me … Should I step away for a "
        "moment?\"). take=true when they want you to take it (yes, sure, go ahead, take "
        "it), take=false when they don't (no, let it ring, stay, not now), in any "
        "language. Call it straight away, with no line before it. Only for that question: "
        "if what they said does not answer it, reply as usual and don't call it."
    ),
    properties={"take": {"type": "boolean",
                         "description": "true: take the call; false: let it ring"}},
    required=["take"],
)

WIFI_SETUP = FunctionSchema(
    name="wifi_setup",
    description=(
        "Connect this box to a different Wi-Fi network when the user asks to set up, "
        "change, or switch its Wi-Fi (for example to a phone hotspot). It takes over "
        "the conversation, asks the user to confirm and talks them through it on their "
        "phone; say nothing yourself."
    ),
    properties={},
    required=[],
)

PAIR_DEVICE = FunctionSchema(
    name="pair_device",
    description=(
        "Connect the user's laptop, phone or tablet to you, when they ask to add, pair or "
        "connect one. It shows a code on the box's screen for the device's own camera app "
        "to scan (never the OpenClaw app's scanner: it can't read this code); the code is "
        "never read out. cancel=true takes the code off the screen again, "
        "when the user says to stop or never mind, or says their device is now "
        "connected (not merely that they scanned it)."
    ),
    properties={"cancel": {"type": "boolean",
                           "description": "true: stop showing the code"}},
    required=[],
)

OPEN_SETTINGS = FunctionSchema(
    name="open_settings",
    description=(
        "Open this box's settings for the user on their phone: it shows a code on the "
        "box's screen to scan (or reads out an address where there is no screen) and tells "
        "the user what to do itself. Call it, with no line before it, when the user asks, "
        "in any words, for the settings to be opened or for something in them to be "
        "changed: your settings, their AI account or their key (for example 'I need to "
        "change my AI key', 'open my settings'). Not for a question about them ('How do I "
        "open my settings?', 'Where do I change my key?'): answer that in words, and say "
        "they can ask you to open them. Not for their phone's settings, and not for Wi-Fi "
        "(wifi_setup does that)."
    ),
    properties={},
    required=[],
)

_BG: set = set()  # background tasks (reindexes, _run_to_its_end) kept from GC mid-flight

# Return a tool result WITHOUT triggering another inference pass. Pipecat runs the
# LLM after every function-call result by default, which is right when the result
# carries an answer and wrong when it carries a placeholder: the model has nothing
# to say, so it invents something. Used by the async openclaw_agent_consult path, whose real
# answer lands later (owed.py rewrites the tool result, and its run asks the model
# then, so inference happens once, on real data).
#
# A FUNCTION, not a module-level constant. FunctionCallResultProperties is a plain
# mutable dataclass carrying an on_context_updated callback field; one shared instance
# handed to every result path in every concurrent session is a single assignment away
# from leaking one turn's callback into an unrelated turn.
def no_inference() -> FunctionCallResultProperties:
    return FunctionCallResultProperties(run_llm=False)


def placeholder_properties(owed) -> FunctionCallResultProperties:
    """An async consult's placeholder result: no inference (no_inference), and once the
    assistant aggregator has put it in the context, a landing that came before it
    replaces it (owed.Owed.placed, #386: a consult that fails within milliseconds lands
    ahead of its own placeholder)."""
    return FunctionCallResultProperties(run_llm=False, on_context_updated=owed.placed)


def _mem_available_mb() -> int | None:
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except OSError:
        return None
    return None


def _load_1min() -> float | None:
    try:
        return round(os.getloadavg()[0], 2)
    except OSError:
        return None


def _decode_ms_per_step() -> float | None:
    """Latest 'NN.N ms/step' from the engine serve log, if present."""
    try:
        with open(ENGINE_LOG, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 65536))
            tail = f.read().decode("utf-8", "ignore")
    except OSError:
        return None
    matches = re.findall(r"([\d.]+)\s*ms/step", tail)
    return float(matches[-1]) if matches else None


async def _get_host_status(params: FunctionCallParams):
    status = {
        "device": "NVIDIA Jetson Orin Nano 8GB",
        "memory_available_mb": _mem_available_mb(),
        "cpu_load_1min": _load_1min(),
        "decode_ms_per_step": _decode_ms_per_step(),
    }
    logger.debug(f"get_host_status -> {status}")
    await params.result_callback(status)


async def _get_current_time(params: FunctionCallParams):
    # In the box's zone, read again now: one set since the brain started counts (#558).
    from teaport_brain import box_timezone
    # On a thread: the zone may be timedatectl's word, which can take seconds.
    await params.result_callback(await asyncio.to_thread(box_timezone.current_time))


async def _web_search(params: FunctionCallParams):
    query = (params.arguments or {}).get("query", "")
    results = await oc.web_search(query)
    if results is None:
        # Backend FAILURE (provider down / bot-blocked / timeout) — distinct from a
        # real empty result. Report it as an error so the LLM says "I can't search
        # right now" instead of a false "no results" (which reads as silence, or
        # tempts it to answer from memory / hallucinate). Not a retry hint.
        logger.debug(f"web_search({quoted(query)}) -> FAILED (search backend unavailable)")
        await params.result_callback(
            {"error": "web search is unavailable right now — the search service did "
                      "not respond. Do not retry; tell the user you can't search at "
                      "the moment."})
        return
    if len(results) == 1 and "answer" in results[0]:
        # A provider that answers (openclaw_client.web_search, #533): the answer is the
        # result, said in a sentence or two like a summary of results.
        logger.debug(f"web_search({quoted(query)}) -> answer ({len(results[0]['answer'])} chars)")
        await params.result_callback(results[0])
        return
    logger.debug(f"web_search({quoted(query)}) -> {len(results)} result(s)")
    await params.result_callback(
        {"results": results} if results else {"results": [], "note": "no results found"}
    )


async def _web_fetch(params: FunctionCallParams):
    url = (params.arguments or {}).get("url", "")
    text = await oc.web_fetch(url)
    if text is None:
        logger.debug(f"web_fetch({quoted(url)}) -> FAILED (unreachable/blocked)")
        await params.result_callback(
            {"error": "couldn't reach that page — it may be blocking automated access"})
        return
    logger.debug(f"web_fetch({quoted(url)}) -> {len(text)} chars")
    await params.result_callback(
        {"content": text} if text else {"error": "that page had no readable content"}
    )


async def _search_memory(params: FunctionCallParams):
    query = (params.arguments or {}).get("query", "")
    hits = await oc.memory_search(query, max_results=3, timeout=oc.MEMORY_SEARCH_TIMEOUT)
    if hits is None:
        # The search FAILED (timeout, gateway error, embedding provider down), which is
        # not "nothing remembered": told that, the voice says the owner's facts don't
        # exist (#539). Report it as an error, as _web_search does. Not a retry hint.
        logger.debug(f"search_memory({quoted(query)}) -> FAILED (memory search unavailable)")
        await params.result_callback(
            {"error": "memory search is unavailable right now — the memory service did "
                      "not respond. Do not retry; tell the user you can't check your "
                      "memory at the moment."})
        return
    logger.debug(f"search_memory({quoted(query)}) -> {len(hits)} hit(s)")
    await params.result_callback(
        {"memories": hits} if hits else {"memories": [], "note": "nothing relevant remembered"}
    )


# Native consults ride the relay's in-process agent machinery: we emit an
# openclaw_agent_consult tool_call over /talk, the relay runs the agent turn in
# the gateway process (no CLI/node startup — the ~5-8s tax of the fallback) and
# returns the result via the plugin's submitToolResult -> consult_bridge. The
# timeout covers the case where no relay-side runner completes the consult
# (config-dependent) — then we degrade to the proven CLI path. Two phases: the
# relay acks a live consult with a "working" notice within moments, so no ack
# inside ACK_TIMEOUT means no runner — fall back fast instead of burning the
# full window.
# How long to wait on an ACKED native consult before giving up. The useful
# consults return in ~15-30s; past ~45s the voice wait degrades faster than the
# answer improves (and the slow tail is usually an impossible query making the
# agent churn), so we cut it with an honest "taking too long" rather than dead air.
_NATIVE_CONSULT_TIMEOUT = setting("TEAPORT_NATIVE_CONSULT_TIMEOUT")
# 1.5s, not 5: a live relay acks a native consult within moments. Only a session with
# a relay (ToolContext.relay) waits at all: the phone, the room and the Discord bridge
# have none and never acked, so they used to spend this whole wait on every consult
# before the CLI fallback started (#78). Now it covers only a Talk relay that does not
# take the call.
_NATIVE_CONSULT_ACK_TIMEOUT = setting("TEAPORT_NATIVE_CONSULT_ACK_TIMEOUT")
# The pipecat function-call timeout for openclaw_agent_consult MUST exceed the handler's own
# worst case (ACK 5s + native 45s = 50s) or pipecat abandons the call and drops the
# late-arriving answer. Kept as one knob so the two can't drift. (Only bounds the
# SYNC path; the ASYNC path returns in <1s — its wait is off the turn.)
# (Named TEAPORT_ASK_OPENCLAW_TIMEOUT before #230: still read under that name, with a
# warning, while the new one is unset; its schema row's `former`, settings.py.)
_OPENCLAW_AGENT_CONSULT_TIMEOUT = setting("TEAPORT_OPENCLAW_AGENT_CONSULT_TIMEOUT")
# ASYNC path: the consult runs off the turn as a background task, so it can wait far
# longer than a voice turn ever could — the answer is told by a run of ours whenever
# it lands (or an honest "couldn't get it" past this ceiling; owed.py).
#
# ONE budget for every lane, sized to the slowest one we cannot change. A Talk consult
# runs in OpenClaw's Control UI, which gives up at a hard-coded 120 s and submits "OpenClaw
# tool call timed out" (ui/src/pages/chat/talk/shared.ts, 2026.9.7) — nothing can
# arrive after that, so the old 180 s only meant a minute of waiting on a result that
# was never coming. 130 s = that 120 s plus room for its submission to land. The same
# budget now goes to the gateway/CLI lane (SIP, or a relay that never acks), which used
# to get CONSULT_TIMEOUT's 45 s: 11 of 13 SIP consults on 2026-09-30..10-02 died there,
# on the same kinds of request (local search, news) that took 45-100 s on Talk (#80).
_ASYNC_CONSULT_TIMEOUT = setting("TEAPORT_ASYNC_CONSULT_TIMEOUT")


# What the model is told while a consult is still running. The placeholder stays in
# the context, as this tool's result, on EVERY turn until the outcome replaces it --
# not just the turn that started the consult -- so it has to cover the turns the caller
# takes in the meantime. "Do not respond now" alone covered only the first one: asked
# "did you get any news on that?" mid-consult, the model filled the gap from its own
# knowledge and presented it as the finding. Live twice: 2026-10-03 04:33, an invented
# RX 580 framework list ("here's what I found: ROCm 5.7 with vLLM..."); 19:08, a 60 s
# "rundown" of French rioting news quoting a prime minister out of office since 2024,
# while that consult was still running and later timed out (#80). Replaying the 04:33
# contexts against the live model: 5/12 invented results with the old wording, 0/12
# with this. It does not forbid general knowledge -- only passing it off as results.
#
# It promises no "separate notice" any more (#203): when the outcome lands it REPLACES
# this result (owed.Owed.land), and until the caller has heard it a note listing it rides
# on every request (owed.render). Nothing else arrives.
_PENDING_RULE = (
    "Until its outcome comes back, you have NO results for this request: if the user "
    "asks about it, say you're still waiting on it, and never present your own knowledge "
    "as something you found.")


def _consult_outcome(result) -> oc.ConsultOutcome:
    """The outcome of a resolved native consult (see consult_bridge.classify)."""
    from teaport_brain import consult_bridge

    return oc.ConsultOutcome(*consult_bridge.classify(result))


def _describe(outcome: oc.ConsultOutcome) -> str:
    """One log phrase for an outcome."""
    if outcome.text:
        return f"answered ({len(outcome.text)} chars)"
    return f"{outcome.failure}: {outcome.detail}" if outcome.detail else str(outcome.failure)


# How long past each line's moment the narrator will wait for a conversational gap
# before giving up on that line. Short: a status update is worth saying in a lull,
# never worth cutting in for -- the answer itself is told when it lands regardless.
_PROGRESS_GAP_WAIT = 6.0
# WHEN each line is due, in seconds from the start of the consult. Wall-clock
# instants, not countdowns between lines: a gap wait for one line counts against the
# next line's moment instead of pushing it out, so a conversation with no gaps (every
# line skipped) still ends the narration on time rather than 2 x 6s late. Named so
# tests can shorten it.
_PROGRESS_SCHEDULE = (9.0, 22.0)
# The status phrase (CONSULT_STATUS) is said whole or not at all: the old echo of the
# request, cut at nine words or sixty characters, still ended mid-thought ("...pastry
# shops on Burnet Rd in"). Longer than this, the plain lines are said instead.
_STATUS_MAX_WORDS = 12
_STATUS_MAX_CHARS = 80
# Words ending in -ing that do not open a verb phrase ("Sure — something about the
# shop."). A noun such as "meeting" can still pass: the schema asks for a verb, and a
# slip is one odd line, never a cut one.
_NOT_GERUNDS = frozenset(
    "thing something anything nothing everything bring string spring sting swing cling "
    "fling sling wring morning evening during ceiling".split()
    # Names that open a phrase as a gerund would ("Wyoming weather this weekend").
    # Others can still pass, lowercased ("Sure — lansing weather."): the schema asks for
    # a verb, and the slip is one odd line, as for "meeting".
    + "wyoming beijing nanjing chongqing kunming peking boeing viking sterling stirling "
      "lansing redding fleming ewing corning irving kipling darjeeling kettering woking "
      "ealing epping".split()
    # Spanish and Italian words that end as a gerund does: words that open a clause,
    # names, and first persons of the present ("Claro, estoy entiendo ...": Spanish
    # e>ie verbs, Italian -endere verbs). Looked up with the accents taken off
    # ("cuándo").
    + "cuando quando mando comando orlando fernando armando rolando".split()
    + "entiendo atiendo extiendo tiendo defiendo enciendo desciendo recomiendo".split()
    + "attendo comprendo prendo intendo vendo spendo pretendo rendo scendo accendo tendo "
      "difendo offendo dipendo sospendo appendo stendo estendo sorprendo riprendo "
      "apprendo domando raccomando rimando tremendo nintendo".split())
# The verb form a status phrase starts with, in each language whose frames take one
# (#300): the English -ing word ("Sure — looking up ..."), and the gerund the Spanish
# and Italian frames put after "estoy" / "sigo" and "sto" / "sto ancora" ("Claro, estoy
# buscando ...", "Sto ancora cercando ..."), up to two pronouns joined on included
# ("buscándoselo", "cercandoglielo"). Another language gets the plain lines.
_GERUND = {
    "en": re.compile(r"[a-z]+(?:-[a-z]+)*ing"),
    "es": re.compile(r"[a-záéíóúüñ]+(?:[aá]ndo|i[eé]ndo|y[eé]ndo)"
                     r"(?:me|te|se|nos|os|l[eoa]s?){0,2}"),
    "it": re.compile(r"[a-zàèéìíòóù]+(?:ando|endo)"
                     r"(?:(?:me|te|se|ce|ve|glie)(?:l[oaie]|ne)|mi|ti|si|ci|vi|ne|l[oaie]|gli)?"),
}


def _unaccented(word: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", word)
                   if not unicodedata.combining(c))


# Not prose: a URL, markup or code, or a search operator ("site:example.com"). Neither a
# status phrase nor a search query like that is said aloud.
_NOT_PROSE = re.compile(r"://|[{}\[\]<>=`*#|\\_]|\b[a-z]+:\S", re.I)
# Scripts written without spaces (Chinese, Japanese): each character is about a word's
# worth of speech, so a phrase in them is counted by characters.
_UNSPACED = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]")


def _too_long(text: str) -> bool:
    """Longer than a status phrase or a search query is said: _STATUS_MAX_WORDS words (a
    character of an unspaced script counting as one), or _STATUS_MAX_CHARS characters."""
    words = len(_UNSPACED.sub(" ", text).split()) + len(_UNSPACED.findall(text))
    return words > _STATUS_MAX_WORDS or len(text) > _STATUS_MAX_CHARS
# A quote is taken off only as a pair around the whole phrase: one closing a quotation
# inside it stays ('searching for "best tacos"', which goes out as a caption on Talk).
_STATUS_QUOTE_PAIRS = {'"': '"', "'": "'", "\u201c": "\u201d", "\u2018": "\u2019",
                       "\u00ab": "\u00bb"}
_STATUS_STOPS = " .!?…,;:—–-"
_STATUS_QUOTE_MARKS = "\"'()[]\u201c\u201d\u2018\u2019\u00ab\u00bb"
# A phrase ending where a word should follow stops mid-thought: on a preposition or a
# particle that needs an object ("Looking up…", "looking into", "looking up flights
# to"), or on an article or a possessive ("looking up the…"). "Sure — looking up the."
# sounds finished and is broken. Not the particles a whole phrasal verb ends on
# ("logging in", "checking out", "calling back"), nor "up", "on" or "in" after a verb
# they complete ("signing up", "holding on", "checking in"). Not "this", "that" or
# "her" either: they end a phrase as pronouns ("looking into that", "calling her").
_DANGLING = frozenset(
    "into for at about through with to from of by a an the my your his their our its"
    .split())
_UP_TAKES_AN_OBJECT = frozenset(
    "looking pulling picking digging bringing calling ringing".split())
_WHOLE_WITH_ON = frozenset("logging holding moving carrying hanging going".split())
# "on" wants its object after the verb itself ("checking on", "working on"), after
# another particle ("catching up on") or a "what's" ("checking what's on"); after the
# verb's own object it is whole ("turning the lights on", "putting the kettle on").
_ON_WANTS_MORE_AFTER = frozenset(
    "what what's is it's that's was are up out back down over off".split())
# "in" is whole after an object pronoun ("logging you in", "letting them in").
_PRONOUN_OBJECTS = frozenset("you him her them me us it".split())
_WHOLE_WITH_THROUGH = frozenset("following pulling getting going coming".split())
_WHOLE_WITH_IN = frozenset(
    "logging checking signing plugging filling joining dropping breaking settling "
    "tuning".split())
# The listener named in the third person, as an instruction to the agent names them
# ("informing the user", "near the caller", "the user's calendar"). Refused wherever it
# stands, except before a word that makes "user" or "caller" part of a thing's name
# ("the user manual", "the caller ID"), and that only where no verb aimed at the
# listener comes first: "showing the user names of nearby cafes" is the listener.
_LISTENER_AS_A_NAME = (
    "manual manuals guide guides id ids interface interfaces name names agreement "
    "agreements forum forums group groups base documentation docs experience list lists")
# The machinery behind the line, which the listener never asked about: a phrase that
# names the agent, OpenClaw or the model is written for the agent, as a tool's name is
# ("running web_search", refused as not prose by its underscore).
_ABOUT_THE_MACHINERY = re.compile(
    r"\b(?:agents?|agentes?|agenti|subagents?|openclaw|llm|gateway|relay|tool\s+calls?)\b",
    re.I)
_ABOUT_THE_LISTENER = re.compile(
    r"\b(?:giving|showing|sending|telling|emailing|texting|messaging|asking)\s+the\s+"
    r"(?:user|caller)s?\b"
    r"|\bthe\s+(?:user|caller)s?\b(?!\s+(?:" + "|".join(_LISTENER_AS_A_NAME.split())
    + r")\b)"
    # Spanish and Italian: the user named at all ("para el usuario", "per l'utente").
    r"|\busuari[oa]s?\b|\butent[ei]\b", re.I)


def _dangling(before: str, last: str) -> bool:
    """A phrase ending `before last` stops where a word should follow ("looking up",
    "flights to", "up the")."""
    if last == "up":
        return before in _UP_TAKES_AN_OBJECT
    if last == "on":
        return ((before.endswith("ing") and before not in _WHOLE_WITH_ON)
                or before in _ON_WANTS_MORE_AFTER)
    if last == "in":
        return before not in _WHOLE_WITH_IN and before not in _PRONOUN_OBJECTS
    if last == "through":
        return before not in _WHOLE_WITH_THROUGH
    return last in _DANGLING


def _unquoted(text: str) -> str:
    """`text` without one pair of quotes around all of it, and without its closing stop."""
    text = text.strip(_STATUS_STOPS)
    if len(text) > 1 and _STATUS_QUOTE_PAIRS.get(text[0]) == text[-1]:
        inner, opening, closing = text[1:-1], text[0], text[-1]
        # Not a pair if either mark is inside again ('"x" and "y"'); an apostrophe
        # between letters is no quote ("'checking Joe's calendar'").
        marks = re.sub(r"(?<=[^\W\d_])['\u2019](?=[^\W\d_])", "", inner)
        if opening not in marks and closing not in marks:
            text = inner.strip(_STATUS_STOPS)
    return text


def _status_phrase(value, lang: str) -> tuple[str, str]:
    """The consult's status phrase (CONSULT_STATUS) as the brain's lines say it, or ""
    and why not (a word for the log), for a session speaking `lang`. Never cut: missing,
    not a string, over the caps, not prose (a URL, JSON, markup), not starting with an
    -ing word, or naming the listener in the third person ("... for the user": written
    for the agent, the register #120 is about), it is "" and the plain lines are said.
    Only the edges are tidied: spacing, a pair of quotes around all of it, the closing
    stop the frames add, and the first capital. A phrase that stops where a word should
    follow ("Looking up…", "looking up the…") is plain lines too.

    English, Spanish and Italian (#300): the verb form first (_GERUND) is what tells a
    phrase that fits the frames from one that does not, and it is also what tells a
    phrase in the session's language from one in English (an English fragment inside a
    translated sentence is what #290 took out of these lines). In Spanish and Italian a
    phrase that ends on one of the language's function words (common_words.BY_LANGUAGE)
    stops mid-thought; English has its own finer test (_dangling). Another language gets
    the plain lines, which its catalog translates, until a check for that language and a
    native review of its frames exist."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return "", "none"
    if not isinstance(value, str):
        return "", "not text"
    gerund = _GERUND.get(lang)
    if gerund is None:
        return "", f"a {lang} session"
    text = _unquoted(" ".join(value.split()))
    words = text.split()
    if not words:
        return "", "none"
    if _NOT_PROSE.search(text):
        return "", "not prose"
    if _too_long(text):
        return "", "too long"
    first = words[0].rstrip(",;:")
    if (not gerund.fullmatch(first.lower()) or len(first) < 5
            or _unaccented(first.lower()) in _NOT_GERUNDS):
        return "", "no -ing word first" if lang == i18n.SOURCE_LANG else "no gerund first"
    # A one-word phrase is a gerund ("checking"), whole; anything longer may stop short.
    if len(words) >= 2:
        before, last = (w.lower().strip(_STATUS_QUOTE_MARKS) for w in words[-2:])
        if lang == i18n.SOURCE_LANG:
            cut = _dangling(before, last)
        else:
            # Or an article cut short before the noun it joins ("cercando l'", "dell'").
            # Not "po'" ("un po'", a word cut short that ends a phrase well).
            cut = (last in common_words.BY_LANGUAGE[lang]
                   or (words[-1].endswith(("'", "\u2019")) and last != "po"))
        if cut:
            return "", "ends mid-thought"
    if _ABOUT_THE_LISTENER.search(text) or _ABOUT_THE_MACHINERY.search(text):
        return "", "not said to the listener"
    # The gerund opens a sentence's second half ("Sure — looking ..."): lowercased when
    # it is written as a word that opens one ("Looking"), not in capitals ("LOOKING").
    if first[1:] == first[1:].lower():
        text = text[0].lower() + text[1:]
    return text, ""


def _progress_line(status_phrase, n, t):
    """The nth (0-based) progress line. The first names what is being done, in the
    model's own words for the listener (_status_phrase), so a line heard a minute later,
    after unrelated turns, still has a referent: "Still looking up pastry shops on
    Burnet Road."; without a phrase that can be said, "Still on it." The second claims
    nothing it does not know: it was "Almost there", a guess with nothing behind it,
    said of consults that were nowhere near done (#120)."""
    if n == 0:
        phrase, _ = _status_phrase(status_phrase, t.lang)
        return t._("Still {phrase}.").format(phrase=phrase) if phrase else t._("Still on it.")
    return t._("This one's taking a bit longer.")


def _log_status_phrase(value, tts) -> None:
    """One line per consult on the model's status phrase: said, or why the plain lines
    are said instead. What the box check counts (#120: does the model fill the field
    with a phrase for the listener?). The phrase itself only with
    TEAPORT_LOG_CONVERSATIONS on (quoted), like every other word of the conversation."""
    lang = i18n.for_espeak(getattr(tts, "espeak_language", None)).lang
    _, why = _status_phrase(value, lang)
    if why == "none":
        logger.info("openclaw_agent_consult: no status phrase: the plain lines")
        return
    shown = quoted(value) if isinstance(value, str) else f"of type {type(value).__name__}"
    logger.info(f"openclaw_agent_consult: status phrase {shown} "
                + (f"not said ({why}): the plain lines" if why else "said"))


async def _consult_progress(llm, status_phrase=None, gate=None, tts=None):
    """'Still alive' narration for the silent background stretch. The ack ends within
    ~2s but the CLI consult takes 15-30s, and dead air reads as a hang.

    Two things make it read like a person rather than a countdown clock. It NAMES
    what it's working on (the model's status phrase: see _status_phrase), so a
    late line still has a referent. And when a `gate` is given it waits for a
    conversational gap before speaking, up to _PROGRESS_GAP_WAIT past the line's
    moment: if the user is mid-conversation it stays quiet and skips that line rather
    than talking over them — under- is better than over-communicating here, because
    the answer is told when it lands either way. That means a conversation with no
    gap at all hears NO lines (every session built by build_agent_session, SIP
    included, passes a gate); only a caller that passes gate=None keeps the
    unconditional schedule. The lines are due at wall-clock instants from the
    consult's start (_PROGRESS_SCHEDULE), so a gap wait never delays the next line.

    The graceful COMPLETION (the answer, reattached to what was asked) is not here: it
    is owed.py's run, which the LLM writes grounded in the real answer, so it already
    fits task/research/action without hardcoding.

    Singleton per session: overlapping consults share ONE narrator — two narrators
    doubled every line audibly (observed live)."""
    if getattr(llm, "_teaport_progress_active", False):
        return
    llm._teaport_progress_active = True
    try:
        t0 = time.monotonic()
        # The session's language is read live at each line (a switch_voice moves it).
        for n, due in enumerate(_PROGRESS_SCHEDULE):
            await asyncio.sleep(max(0.0, t0 + due - time.monotonic()))
            # Fit it into a lull the way a person waits for a gap. wait_until_idle
            # returns False if no gap opened within the window — then skip this line
            # rather than force it over whoever is talking.
            if gate is not None and not await gate.wait_until_idle(max_wait=_PROGRESS_GAP_WAIT):
                continue
            # Nor while a tool call waits: a control call's result is held behind any
            # audio playing (CONTROL_TIMEOUT_S's comment).
            if gate is not None and gate.calls_out:
                continue
            # append_to_context=False: a filler is audio-only UX. Committed to the
            # LLM context it becomes the tail assistant message, which is exactly
            # where HeardContextCorrector's positional anchor looks for a cut
            # reply — a barge-in then deleted or rewrote the filler line instead
            # of the reply. The flag also marks the TTS context as a filler for
            # TranscriptLedger (stamped onto its TTSStartedFrame by tts_service).
            t = i18n.for_espeak(getattr(tts, "espeak_language", None))
            await llm.push_frame(TTSSpeakFrame(
                _progress_line(status_phrase, n, t), append_to_context=False))
    except asyncio.CancelledError:
        pass
    finally:
        llm._teaport_progress_active = False


def _count_consult(gate, delta: int) -> None:
    """The session's own count of consults running (FollowupGate.consults_running), async
    and agent-first alike: while one runs, a no-wake room session is not idle
    (gateway_server.room_idle) and a Talk session asks the plugin about each final, which
    the relay's spoken run control may take (run_control.py). The brain's count too
    (browser_idle.MONITOR), session or none."""
    if gate is not None:
        gate.consults_running = max(0, getattr(gate, "consults_running", 0) + delta)
    # And the brain's: OpenClaw's browser is not stopped while one runs (browser_idle).
    browser_idle.MONITOR.consult(delta)


async def _run_to_its_end(consult):
    """Await the agent's run `consult` (oc.agent_consult), which goes on to its end even if
    this wait is cancelled. The session's end cancels the consult waiting on it
    (end_with_session, #122), but the owner's call is that an agent run, once started,
    finishes: "text my wife I'm late" is sent though the caller hung up, as it was before.
    Only its answer is dropped. Shielded, the cancel ends the wait and not the run: the
    warm lane's request stays open (its client disconnecting would abort the run) and the
    CLI's child is not stopped (_run_openclaw stops it on a cancel). _BG holds the run."""
    run = _held(consult)
    try:
        return await asyncio.shield(run)
    except asyncio.CancelledError:
        run.add_done_callback(_ran_on)
        raise


def _run_detached(consult) -> None:
    """The agent's run `consult`, started with nothing waiting on it: one called as its
    session ended (_openclaw_agent_consult). It finishes; its outcome is logged and dropped."""
    _held(consult).add_done_callback(_ran_on)


def _held(consult) -> asyncio.Task:
    """The agent's run `consult`, held in _BG until it ends, and counted meanwhile as the
    brain's use of the agent (browser_idle): it goes on past its session's wait, and one
    called as its session ended has no wait at all (_run_detached)."""
    run = asyncio.ensure_future(consult)
    _BG.add(run)
    run.add_done_callback(_BG.discard)
    browser_idle.MONITOR.consult(1)
    run.add_done_callback(lambda _run: browser_idle.MONITOR.consult(-1))
    return run


def _ran_on(run) -> None:
    """A run whose session ended first: its outcome, logged and dropped -- or its error,
    logged as the consult's own `except` logged it."""
    if run.cancelled():
        return
    error = run.exception()
    if error is not None:
        logger.warning(f"openclaw_agent_consult(async) failed after its session ended: "
                       f"{error!r}")
        return
    outcome = run.result()
    (logger.info if outcome.text else logger.warning)(
        f"openclaw_agent_consult(async): the agent's run ended after its session did -- "
        f"{_describe(outcome)}; dropped")


# A relayed consult whose run failed to start because its session changed while the run
# was being admitted (consult_bridge.start_raced, #540) is started again, once. The plugin
# holds the Talk finals back during a start (CONSULT_START_HOLD_MS in plugin/provider.js),
# but only up to its bound, and a start can run longer than that. Not started again:
#   * when the failure came more than _START_RETRY_WITHIN_S after the call: no start
#     measured took that long (10.5 s at most on rc13), so the run may have got going,
#     tools and all, and is not repeated;
#   * when, since the consult began, the caller said words OpenClaw's classifier reads as a
#     cancel or a steer, or words the plugin has not judged or gave no mode for, or the
#     model called openclaw_agent_control to cancel or steer, or with no mode, unless its
#     result shows OpenClaw ran it as a status question or a follow-up
#     (run_control.ControlWords, its open questions waited on up to
#     run_control.CLAIM_WAIT_S): a "cancel that" held through a long start reaches the
#     relay, breaks the start, and is acted on by no one, the relay having no run counted
#     yet, so no cancel is ever reported for it. "How's it going?" and "also ..." (status,
#     followup) do not stop it;
#   * when OpenClaw cancelled a run in this session since the consult began, or within
#     this grace after its failure (the relay's cancel status can come just after;
#     Owed.cancelled_since).
_START_RETRY_CANCEL_GRACE_S = 1.0
# The detail of a retry the brain stopped (_consult_and_land's retried).
_RETRY_STOPPED = "called off while its start was retried"
_START_RETRY_WITHIN_S = 15.0


class _NeverAcked(Exception):
    """The relay never acknowledged a consult call: it did not take it."""


async def _consult_and_land(call_id, fut, request, owed, tool_call_id, llm=None, gate=None,
                            message=None, tts=None, status_phrase=None, started=None,
                            args=None, control_words=None):
    """Background waiter for the ASYNC openclaw_agent_consult path. `request` is the
    caller's question, `message` the whole call for the CLI lane (_consult_message; the
    question when not given), `status_phrase` the model's CONSULT_STATUS, which the
    progress lines say. The turn already ended, so
    there's no tight voice deadline: wait out the consult, then land its outcome in
    `owed` (the session's owed.Owed): the placeholder tool result is rewritten to it,
    and it is owed to the caller until they hear it. Runs as a session-lifecycle
    task (params.llm.create_task) — a barge-in or the user moving on to another topic
    does NOT cancel the in-flight consult; the session's end does (#122, end_with_session
    in services.py), though not the agent's run (_run_to_its_end). `fut` is the relay's
    answer (consult_bridge), None when the session has no relay: then the consult goes
    straight to the agent. `args`: the call the relay was sent (_for_the_agent), and
    `control_words` the session's run_control.ControlWords, for the one retry of a start
    that raced its session (_START_RETRY_CANCEL_GRACE_S); either None retries nothing."""
    from teaport_brain import consult_bridge

    # For owed.settle_empty: a cancel after this is ours too. From when the relay call was
    # sent (`started`, _openclaw_agent_consult), not when this task first runs.
    if started is None:
        started = time.monotonic()
    progress = (asyncio.create_task(_consult_progress(llm, status_phrase=status_phrase,
                                                      gate=gate, tts=tts))
                if llm is not None else None)

    answered = False    # the outcome landed is an answer (not a timeout, error or nothing)
    closed_out = False  # the book closed this consult while its empty waited (settle_empty)

    async def working(done: bool) -> None:
        # Tell the client an answer is still owed (and, at the end, that it no longer
        # is, and whether it got one): the local audio bridge must not put the
        # conversation to sleep while one is on its way (local_audio.KeepAlive), and
        # the typing ends on it (thinking_sound.py: the face finishes only an answer).
        # `secs` bounds the wait. Best effort: a client that ignores it loses nothing,
        # and a torn-down pipeline cannot take it.
        _count_consult(gate, -1 if done else 1)
        if llm is None:
            return
        message = {"type": "working", "call_id": call_id}
        message.update({"done": True, "answered": answered} if done
                       else {"secs": _ASYNC_CONSULT_TIMEOUT + 15})
        try:
            await llm.push_frame(OutputTransportMessageUrgentFrame(message=message))
        except Exception:  # noqa: BLE001
            pass

    async def deliver(outcome: oc.ConsultOutcome, relayed: bool = False,
                      by_openclaw: bool = True):
        """Land the outcome (owed.Owed), narrator first. `relayed`: the relay ran it, so
        OpenClaw's run control could have cancelled a run beside it (settle_empty);
        the direct lane has no relay and never hears a cancel, and does not wait for one.
        `by_openclaw` False: a cancelled outcome that is the brain's own reading (the
        caller's cancel that broke a start, _consult_and_land), not one OpenClaw
        reported."""
        # Stop the narrator BEFORE the answer is told, not in the finally below. It is a
        # countdown against dead air, and there is no dead air once the outcome is
        # known. Observed live 2026-08-26 09:44, when the follow-up waited for its
        # delivery to play: the shop list was spoken at :25.0 and "Almost there — hang
        # tight." landed at :37.3.
        nonlocal answered
        if progress is not None:
            progress.cancel()
        sibling = False
        settle_empty = getattr(owed, "settle_empty", None)
        # Empty as land() will read it: no answer, or one that cleans to nothing (only an
        # address, say), which a lane abort can leave as well. Every relayed empty waits
        # up to EMPTY_CANCEL_GRACE_S (settle_empty), and meanwhile the consult still
        # counts as running (_count_consult) and the client's "done" waits.
        empty = outcome.failure == "empty" or (outcome.text and not clean_outcome(outcome.text))
        if relayed and empty and settle_empty is not None:
            sibling = await settle_empty(request, tool_call_id, started,
                                         detail=outcome.detail)
            if sibling is None:
                nonlocal closed_out
                closed_out = True
                # The session ended during the grace: close_session already landed this
                # consult as what it was by then (empty, or a cancel's sibling), and the
                # room's sleep may have saved the book.
                logger.info("openclaw_agent_consult(async): an empty result as the session "
                            "ended -- dropped, the session closed it")
                return
        if sibling:
            # OpenClaw cancelled a run in this session within the grace of this empty,
            # since this consult began: this empty is that cancel's sibling (#450), not a
            # request that came back with nothing. Landed as cancelled, nothing is owed.
            # A warning: the read is by timing alone, and if it ever closes a genuine
            # empty, this line is how that is traced.
            logger.warning(f"openclaw_agent_consult(async): {tool_call_id}'s empty result "
                           f"came beside OpenClaw cancelling a run in this session -- "
                           f"landed as cancelled, nothing owed")
            outcome = oc.ConsultOutcome(None, "cancelled",
                                        "empty beside an OpenClaw cancel in this session")
        answered = bool(outcome.text) and not empty  # an answer that cleans to nothing is none
        owed.land(request, outcome.text, tool_call_id, failure=outcome.failure,
                  detail=outcome.detail,
                  **({"by_openclaw": False} if sibling or not by_openclaw else {}))

    loop = asyncio.get_running_loop()
    deadline = loop.time() + _ASYNC_CONSULT_TIMEOUT
    # The relay's call now: call_id, or the retry's own id once its start is retried. The
    # client's "working" messages keep call_id, from start to "done".
    relay_id = call_id

    async def relay_answer(f):
        """The relay's result for the call `f` waits on: acked within the ack wait, then
        within what is left of the budget (TimeoutError past it); _NeverAcked when no ack
        came."""
        try:
            return await asyncio.wait_for(asyncio.shield(f), timeout=_NATIVE_CONSULT_ACK_TIMEOUT)
        except asyncio.TimeoutError:
            if not getattr(f, "working", False):
                raise _NeverAcked from None
            return await asyncio.wait_for(f, timeout=deadline - loop.time())

    # The caller's own cancel is what stopped the retry (may_retry): a verdict or a model
    # control with mode cancel since the consult began.
    called_off = False

    async def may_retry(outcome) -> bool:
        """A start that raced its session (consult_bridge.start_raced), with no OpenClaw
        cancel in this session since the consult began or within the grace. Asked of the
        first outcome only: a retry's outcome is landed as it is."""
        if args is None or llm is None or control_words is None:
            return False
        if getattr(llm, "session_over", False) is True:
            return False  # nothing more goes into an ending session (#122)
        if not consult_bridge.start_raced(outcome.failure, outcome.detail):
            return False
        if time.monotonic() - started > _START_RETRY_WITHIN_S:
            logger.info("openclaw_agent_consult(async): the consult's start failed too long "
                        "after its call to be only a start -- not started again")
            return False
        nonlocal called_off
        if await control_words.called_off_since(started):
            called_off = control_words.cancelled_since(started)
            logger.info("openclaw_agent_consult(async): the caller may have called it off "
                        "or changed it since the consult began (a cancel or steer, or words "
                        "not judged yet) -- not started again")
            return False
        cancelled_since = getattr(owed, "cancelled_since", None)
        if cancelled_since is None:
            return False  # no record of cancels to go by: not started again
        now = time.monotonic()
        if await cancelled_since(started, window=(started, now + _START_RETRY_CANCEL_GRACE_S)):
            logger.info("openclaw_agent_consult(async): the consult's start failed beside an "
                        "OpenClaw cancel in this session -- not started again")
            return False
        # Read again after that wait: the model's control for plain words ("wait, stop")
        # comes a moment after them, and may have come during it.
        if await control_words.called_off_since(started, timeout=0):
            called_off = control_words.cancelled_since(started)
            logger.info("openclaw_agent_consult(async): the caller called it off while the "
                        "retry waited -- not started again")
            return False
        return True

    async def retried(f):
        """The retry's outcome; or, when the caller calls the consult off before it comes
        (ControlWords.until_called_off: a model control or a verdict that lands after the
        resend), the relay is told to stop the retry -- which aborts its run, counted or
        not -- and it is landed as cancelled, its answer never told."""
        answer = asyncio.ensure_future(relay_answer(f))
        # This consult counts itself in the session's (_count_consult). may_retry() has
        # passed, its first guard: control_words is set -- the cast says so, the guard
        # being another function's.
        off = asyncio.ensure_future(cast("ControlWords", control_words).until_called_off(
            started, others_open=lambda: getattr(gate, "consults_running", 1) > 1))
        try:
            await asyncio.wait({answer, off}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in (answer, off):
                if not t.done():
                    t.cancel()
            await asyncio.gather(answer, off, return_exceptions=True)
        if not off.done() or off.cancelled():
            return _consult_outcome(answer.result())
        logger.info("openclaw_agent_consult(async): the caller called it off while its start "
                    "was retried -- the retry is stopped at the relay")
        await _cancel_at_relay(llm, relay_id)
        return oc.ConsultOutcome(None, "cancelled", _RETRY_STOPPED)

    async def direct(why: str) -> None:
        # The gateway/CLI lane (oc.agent_consult: the gateway's warm lane first, the CLI
        # after), still async w.r.t. the turn, which already ended. Logged on both sides:
        # this branch once returned in silence, and a consult that took it left no trace
        # at all. Live 2026-09-10: two consults produced zero openclaw_agent_consult(async)
        # lines while the caller heard "I haven't heard back yet", and the real cause --
        # DuckDuckGo serving a bot-detection challenge to the box, so every web_search
        # 500'd and the consult burned its budget retrying -- took a dig through the
        # gateway journal to find. One line here would have pointed straight at it.
        logger.info(f"openclaw_agent_consult(async): {why}; asking the agent directly")
        outcome = await _run_to_its_end(
            oc.agent_consult(message or request, timeout=deadline - loop.time()))
        (logger.info if outcome.text else logger.warning)(
            f"openclaw_agent_consult(async): direct consult {_describe(outcome)}")
        await deliver(outcome)

    try:
        # Inside the try: a session ending while this is said still stops the narrator.
        await working(False)
        if fut is None:
            # No relay on this session (ToolContext.relay): nothing was sent, so nothing
            # can ack. Straight to the agent, with the whole budget (#78).
            await direct("no relay on this session")
            return
        try:
            outcome = _consult_outcome(await relay_answer(fut))
            if await may_retry(outcome):
                # Its run never started: the same call again, under an id of its own, and
                # waited on in this task, so its outcome is the one landed and told.
                logger.warning(f"openclaw_agent_consult(async): the consult's start raced its "
                               f"session ({outcome.detail}); starting it again, once")
                relay_id = f"{consult_bridge.CALL_ID_PREFIX}{uuid.uuid4().hex[:12]}"
                fut = consult_bridge.create(relay_id)
                # may_retry() has passed, its first guard: args (and control_words) are
                # set -- the cast says so, the guard being another function's.
                await _send_call(llm, "tool_call", relay_id, OPENCLAW_AGENT_CONSULT.name,
                                 cast("Mapping[str, Any]", args))
                outcome = await retried(fut)
                # Stopped by the brain (tool_cancel), not reported by OpenClaw: no cancel
                # for settle_empty (_cancel_at_relay).
                called_off = outcome.failure == "cancelled" and outcome.detail == _RETRY_STOPPED
            elif called_off:
                # Not an error the caller is to hear of: their own cancel broke the start.
                outcome = oc.ConsultOutcome(None, "cancelled",
                                            "called off by the caller during its start")
        except _NeverAcked:
            # Never acked -- the relay didn't take it.
            await direct(f"relay never acked in {_NATIVE_CONSULT_ACK_TIMEOUT:.1f}s")
            return
        if outcome.text:
            logger.info(f"openclaw_agent_consult(async): follow-up ready "
                        f"({len(outcome.text)} chars)")
        elif outcome.failure == "cancelled":
            # OpenClaw's run control stopped it; owed.land closes it silently.
            logger.info(f"openclaw_agent_consult(async): consult {_describe(outcome)}")
        else:
            logger.warning(f"openclaw_agent_consult(async): consult {_describe(outcome)}")
        await deliver(outcome, relayed=True, by_openclaw=not called_off)
    except asyncio.TimeoutError:
        logger.warning(f"openclaw_agent_consult(async): consult unfinished after "
                       f"{_ASYNC_CONSULT_TIMEOUT:.0f}s")
        if getattr(fut, "working", False):
            await _cancel_at_relay(llm, relay_id)
        await deliver(oc.ConsultOutcome(
            None, "timeout", f"no result within {_ASYNC_CONSULT_TIMEOUT:.0f}s"))
    except asyncio.CancelledError:
        raise  # session teardown (end_with_session): no outcome, and nothing lands
    except Exception as e:  # noqa: BLE001
        logger.warning(f"openclaw_agent_consult(async) failed: {e!r}")
        try:
            await deliver(oc.ConsultOutcome(None, "error", repr(e)))
        except Exception:  # noqa: BLE001
            pass
    finally:
        if progress is not None:
            progress.cancel()
        consult_bridge.cancel(call_id)
        consult_bridge.cancel(relay_id)
        ending = asyncio.current_task()
        if (ending is not None and ending.cancelling()) or closed_out:
            # The session is ending (#122), or its book closed this consult while its
            # empty waited (settle_empty): nothing more goes into its pipeline, not even
            # the "done", since the client is gone or going. The owed book closes the
            # consult with the session (Owed.close_session), as it did one that ran on.
            _count_consult(gate, -1)
        else:
            await working(True)


def _consult_args(arguments) -> dict | None:
    """The consult's arguments as OpenClaw reads them (parseRealtimeVoiceAgentConsultArgs,
    src/talk/agent-consult-tool.ts, 2026.9.7): `question`, or the first of its aliases a
    model may write instead (prompt, query, task), trimmed; `context`, `responseStyle` and
    `confirmationId` when they are non-empty strings. None without a question. What the
    relay is sent, so it reads the same call the brain does. Not the brain's own
    CONSULT_STATUS: it is for the listener, and the agent is not asked to read it.

    `confirmationId` is how a risky action goes through on Talk: the relay's consult
    answers one with "VOICE_CONFIRMATION_REQUIRED:<id> ... Ask the user for explicit
    spoken confirmation, then call openclaw_agent_consult again with this confirmationId"
    (src/talk/client-voice-confirmation.ts). That text is the consult's answer, so the
    model reads it like any (owed.py), asks, and on a yes calls again with the id; dropped
    here, the relay would only ask again. The room's and the phone's consults never see
    one: their /v1/chat/completions lane runs no voice confirmation, and the CLI message
    (_consult_message) leaves the id out as OpenClaw's own chat rendering does."""
    record = arguments if isinstance(arguments, dict) else {}
    question = next((v.strip() for k in ("question", "prompt", "query", "task")
                     if isinstance(v := record.get(k), str) and v.strip()), "")
    if not question:
        return None
    args = {"question": question}
    for key in ("context", "responseStyle", "confirmationId"):
        value = record.get(key)
        if isinstance(value, str) and value.strip():
            args[key] = value.strip()
    return args


# Asked of the agent on every lane (#388): plain lookups browsed are slow and RAM-heavy, and
# parallel consults share one browser. In `context`, the one free text every lane passes on.
_CONSULT_LOOKUP_NOTE = (
    "Lookups: for a plain lookup (a place, opening hours, a price, a fact), use "
    "web_search and web_fetch. Open the browser only when a page needs clicking, typing "
    "or signing in, or when search and fetch could not answer: it is slow on this "
    "device.")


def _for_the_agent(args: dict) -> dict:
    """`args` (_consult_args) as the agent is sent them: with _CONSULT_LOOKUP_NOTE at the
    end of `context`."""
    context = args.get("context")
    return {**args, "context": (f"{context}\n\n{_CONSULT_LOOKUP_NOTE}" if context
                                else _CONSULT_LOOKUP_NOTE)}


def _consult_message(args: dict) -> str:
    """The consult as one plain message, for the CLI lane: OpenClaw's own rendering for a
    chat-forwarded consult (buildRealtimeVoiceAgentConsultChatMessage)."""
    return "\n\n".join(part for part in (
        args["question"],
        f"Context:\n{args['context']}" if args.get("context") else None,
        f"Spoken style:\n{args['responseStyle']}" if args.get("responseStyle") else None,
    ) if part)


async def _openclaw_agent_consult(params: FunctionCallParams, owed=None, gate=None,
                                  relay=False, tts=None, control_words=None):
    """`relay`: the session has a relay that runs the consult (ToolContext.relay). Without
    one no tool_call is sent and no ack is waited for: the consult goes straight to the
    gateway/CLI lane (#78). `control_words`: ToolContext's, for the retry of a start that
    raced its session (_consult_and_land)."""
    import uuid

    from teaport_brain import consult_bridge

    args = _consult_args(params.arguments)
    if args is None:
        await params.result_callback({"error": "question required"})
        return
    # The question is what the caller asked, as the model put it: the key duplicate
    # dispatches fold on and what owed.py anchors the outcome on. The CLI lane gets the
    # whole call as one message. What the progress lines name is not the question,
    # which is written for the agent, but the model's status phrase (CONSULT_STATUS).
    request = args["question"]

    # Fold duplicate dispatches BEFORE creating any consult machinery: gpt-oss
    # sometimes emits the same openclaw_agent_consult twice a few seconds apart (observed
    # live), which doubled every ack, progress line, and follow-up. One
    # in-flight consult per exact request text (owed.Owed.dispatch); the duplicate
    # resolves silently and the original's record answers for both.
    if owed is not None and owed.dispatch(params.tool_call_id, request) is not None:
        # A placeholder result: no inference, and a landing that came first replaces
        # it -- see placeholder_properties() and the comment below.
        await params.result_callback(
            {"status": "duplicate",
             "instruction": ("This exact request is already in progress. Do not "
                             "respond now. " + _PENDING_RULE)},
            properties=placeholder_properties(owed))
        return

    # From here on the call is the agent's: the relay's and the CLI lane's (_for_the_agent).
    args = _for_the_agent(args)
    call_id = f"{consult_bridge.CALL_ID_PREFIX}{uuid.uuid4().hex[:12]}"
    # Called as its session ends (#122): the completion that called it was still streaming
    # when the session's EndFrame reached the LLM, behind it. Nothing goes to the relay:
    # its call would be one more push into the ending session, behind the EndFrame. The
    # agent is asked directly, as it is when a relay does not ack.
    over = owed is not None and getattr(params.llm, "session_over", False) is True
    fut = None
    sent_at = time.monotonic()
    if relay and not over:
        fut = consult_bridge.create(call_id)
        # The call the relay runs (and shows as the consult's card): OpenClaw's tool, by
        # its own name, with the arguments as OpenClaw reads them.
        await _send_call(params.llm, "tool_call", call_id, OPENCLAW_AGENT_CONSULT.name, args)

    # ASYNC path (the session's owed records are wired: every session but agent-first).
    # A full agent turn can take 30-60s+, which can't block a voice turn (that was the
    # whole timeout-race that dropped answers). So hand the consult to a background
    # waiter, acknowledge NOW so the turn ends and the user can keep talking, and tell
    # the answer when it lands (owed.py). This is the pattern mature voice platforms use
    # for slow sub-agent delegation.
    if over:
        # The agent's run starts all the same, as it did, and finishes: the owner's call is
        # that an action asked for is done. With no waiter, no narrator and nothing pushed;
        # its answer is dropped (_ran_on), and the owed book has closed it with the session.
        logger.info("openclaw_agent_consult(async): called as the session ended; asking the "
                    "agent directly, its answer to be dropped")
        _run_detached(oc.agent_consult(_consult_message(args), timeout=_ASYNC_CONSULT_TIMEOUT))
    elif owed is not None:
        # The model's words for the listener (CONSULT_STATUS), said by the progress
        # lines as they are due, in the session's language then (_progress_line).
        status_phrase = (params.arguments.get(CONSULT_STATUS)
                         if isinstance(params.arguments, dict) else None)
        _log_status_phrase(status_phrase, tts)
        consult = params.llm.create_task(_consult_and_land(
            call_id, fut, request, owed, params.tool_call_id, llm=params.llm, gate=gate,
            message=_consult_message(args), tts=tts, status_phrase=status_phrase,
            started=sent_at, args=args, control_words=control_words))
        # Cancelled when the session ends, not left running into its teardown (#122).
        end_with_session = getattr(params.llm, "end_with_session", None)
        if end_with_session is not None:
            end_with_session(consult)
    if owed is not None:
        # Run NO inference on this placeholder (placeholder_properties(): run_llm=False,
        # and its on_context_updated places a landing that came first, #386). There is
        # nothing for the model to say: the user already heard the acknowledgement (the
        # model's own line, or _fallback_line's), and the real outcome lands later (owed.py),
        # rewriting this tool result, and a run of ours tells it then. Asking the model to
        # respond here and discarding what it says is what produced fabricated
        # answers — prompt-level "don't claim it's done" failed three times live
        # (it announced "posted!" ~4s in), and a speech mute over the discarded
        # completion failed too (2026-08-12: a fully invented Hacker News headline
        # and item id reached the speaker).
        await params.result_callback({
            "status": "working_in_background",
            "instruction": ("The task is running in the background and nothing has "
                            "come back yet. Do not respond now. " + _PENDING_RULE)},
            properties=placeholder_properties(owed))
        return

    # SYNC path (nothing to land into — agent-first, a dev client): ack-gated wait,
    # CLI fallback if the consult is never acked, and straight to it with no relay.
    # Counted as running for as long as the turn waits on it (_count_consult), so the
    # relay's spoken run control on a final said meanwhile -- one that did not start a
    # turn, held by the barge-in judge or with no interim before it -- is asked about and
    # not answered twice.
    async def direct(why: str, log) -> None:
        # The gateway/CLI lane (oc.agent_consult), on the turn.
        log(f"openclaw_agent_consult: {why}; asking the agent directly")
        outcome = await oc.agent_consult(_consult_message(args))
        await params.result_callback(
            {"answer": outcome.text} if outcome.text
            else {"error": "the desktop agent did not answer in time"
                  if outcome.failure == "timeout"
                  else "the desktop agent returned no answer"})

    _count_consult(gate, 1)
    try:
        if fut is None:
            await direct("no relay on this session", logger.info)
            return
        try:
            result = await asyncio.wait_for(asyncio.shield(fut),
                                            timeout=_NATIVE_CONSULT_ACK_TIMEOUT)
        except asyncio.TimeoutError:
            if not getattr(fut, "working", False):
                await direct(f"relay never acked in {_NATIVE_CONSULT_ACK_TIMEOUT:.1f}s",
                             logger.warning)
                return
            try:
                result = await asyncio.wait_for(fut, timeout=_NATIVE_CONSULT_TIMEOUT)
            except asyncio.TimeoutError:
                logger.warning(f"openclaw_agent_consult: acked consult unfinished after "
                               f"{_NATIVE_CONSULT_TIMEOUT:.0f}s")
                await _cancel_at_relay(params.llm, call_id)
                await params.result_callback(
                    {"error": "the desktop agent is taking too long — try a narrower request"})
                return
        outcome = _consult_outcome(result)
        if outcome.text:
            logger.info(f"openclaw_agent_consult: native consult ok "
                        f"({len(outcome.text)} chars)")
            await params.result_callback({"answer": outcome.text})
        elif outcome.failure == "empty":
            await params.result_callback({"error": "the desktop agent returned no answer"})
        elif outcome.failure == "cancelled":
            # Said once, not twice. The cancellation is already being told: by the relay
            # when its spoken run control took "cancel that" (its host note, which the
            # brain words, client_notes.py), or by the model's own openclaw_agent_control
            # call when the model cancelled it, whose result the model answers. A run here
            # as well made the user hear it twice, so this result asks for none.
            logger.info(f"openclaw_agent_consult: native consult {_describe(outcome)}")
            await params.result_callback({"status": "cancelled", "note": CANCELLED_NOTE},
                                         properties=no_inference())
        else:
            logger.warning(f"openclaw_agent_consult: native consult {_describe(outcome)}")
            await params.result_callback({"error": outcome.detail or "the desktop agent failed"})
    except asyncio.CancelledError:
        consult_bridge.cancel(call_id)
        raise  # barge-in: propagate so the task actually cancels
    finally:
        _count_consult(gate, -1)
        consult_bridge.cancel(call_id)


async def _remember(params: FunctionCallParams):
    fact = (params.arguments or {}).get("fact", "").strip()
    if not fact:
        await params.result_callback({"saved": False, "note": "nothing to remember"})
        return
    # Direct/sidecar write: append the fact to the shared daily memory note — instant and
    # deterministic, so it's saved (and keyword-recallable) before we even reply. Then
    # reindex in the background so it's *semantically* recallable too (~7 s, off the turn).
    # Zero-egress; no LLM/consult call. The `saved` flag reflects the real write result.
    saved = oc.remember_note(fact)
    if saved:
        task = asyncio.create_task(oc.reindex_memory())
        _BG.add(task)
        task.add_done_callback(_BG.discard)
        logger.info(f"remember: saved + reindexing in background: {quoted(fact[:60])}")
        await params.result_callback({"saved": True, "fact": fact})
    else:
        logger.warning(f"remember: write failed for: {quoted(fact[:60])}")
        await params.result_callback({"saved": False, "note": "couldn't save that"})


async def _list_voices(params: FunctionCallParams, tts=None):
    offered = offered_voices()
    await params.result_callback({
        "current_voice": getattr(tts, "_voice", None),
        "current_language": LANG_NAMES.get(
            getattr(tts, "espeak_language", ""), getattr(tts, "espeak_language", "?")),
        "voices_by_language": {LANG_NAMES.get(k, k): v for k, v in offered.items()},
        "voice_names": {v: n for v, n in VOICE_NAMES.items()
                        if any(v in vs for vs in offered.values())},
        "note": ("Japanese voices use a lower-quality phonemizer. When you speak "
                 "Mandarin, call a voice in voice_names by its name rather than reading "
                 "out its id."),
    })


async def _switch_voice(params: FunctionCallParams, tts=None):
    voice = str((params.arguments or {}).get("voice", "")).strip()
    lang = next((k for k, vs in offered_voices().items() if voice in vs), None)
    if lang is None or tts is None:
        await params.result_callback(
            {"ok": False, "error": f"unknown voice {voice!r}",
             "hint": "call list_voices for the available names"})
        return
    result = tts.set_voice(voice)
    if result.get("ok"):
        name = VOICE_NAMES.get(voice)
        said = f"{name} ({voice}; in Mandarin, call it {name})" if name else voice
        result["note"] = (f"You now speak with {said}. From now on reply only in "
                          f"{result['language_name']}.")
        logger.info(f"switch_voice: {voice} ({result['language_name']})")
    await params.result_callback(result)


# ---------------------------------------------------------------- client tools
# How long a client gets to answer a client_tool request. They are local and instant
# (a volume change, arming a restart); a client that does not answer in this time is
# treated as not having done it, and the model is told so.
CLIENT_TOOL_TIMEOUT_S = 3.0
# Every client_tool call_id starts with this (consult_bridge routes tool_results by id).
CLIENT_CALL_PREFIX = "teaport-client-"


async def _send_call(llm, kind: str, call_id: str, name: str, args: Mapping[str, Any],
                     extra: dict | None = None) -> None:
    """A call the client runs, as the message the plugin or the local bridge reads:
    {"type": "client_tool"} for a client tool, {"type": "tool_call"} for a host-run tool
    (HOST_RUN_TOOLS), which the plugin hands to the relay's onToolCall. `extra`: fields
    of the brain's own beside the model's arguments (call_client_tool)."""
    await llm.push_frame(OutputTransportMessageUrgentFrame(message={
        **(extra or {}), "type": kind, "call_id": call_id, "name": name, "args": args}))


async def _cancel_at_relay(llm, call_id: str) -> None:
    """The brain stopped waiting on a consult the relay acknowledged: have the relay stop it
    too (plugin: onEvent tool.call.cancelled, which aborts the run the consult started and
    retires the call). Otherwise the run went on without a waiter, and OpenClaw's spoken run
    control still acted on it -- a "cancel that" the brain no longer asked the plugin about
    (no consult running, run_control.py) was answered by the model and acted on by the
    relay. Best effort: a torn-down pipeline cannot send it.

    It aborts that run only, by its id (OpenClaw 2026.10.5
    cancelTalkRealtimeRelayProviderToolCall -> abortChatRunById), not the session's lane:
    no sibling comes back empty from it, so it is no cancel for Owed.settle_empty."""
    if llm is None:
        return
    try:
        await llm.push_frame(OutputTransportMessageUrgentFrame(
            message={"type": "tool_cancel", "call_id": call_id}))
    except Exception as e:  # noqa: BLE001
        logger.debug(f"tool_cancel for {call_id} not sent: {e!r}")


async def _ask_client(llm, kind: str, prefix: str, name: str, args: Mapping[str, Any],
                      timeout: float, *, after_cancel=None, after_lost=None,
                      extra: dict | None = None) -> tuple:
    """Send a call the client runs (_send_call) and wait for its tool_result:
    (result, None), or (None, "timeout") when none came in `timeout`, or (None,
    "unreachable") when the call could not be sent. A cancel of the call itself propagates
    with no result; with `after_cancel`, a call already sent is still waited for, to the
    end of `timeout`, by a task of the session's (llm.create_task), which hands a result
    that comes to `await after_cancel(result)`; `after_lost()`, when given, is called
    instead if none comes by then, or at once if the call was cancelled before it went
    out. The one call-and-wait path for client
    tools and host-run tools: their results come back as tool_results for their own call
    ids, which consult_bridge routes to this future and to no other (a consult's future
    is keyed by its own id)."""
    call_id = prefix + uuid.uuid4().hex[:12]
    fut = consult_bridge.create(call_id)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    sent = kept = False
    try:
        await _send_call(llm, kind, call_id, name, args, extra)
        sent = True
        # Shielded: a cancel of this wait leaves the future to the task below.
        return await asyncio.wait_for(asyncio.shield(fut), timeout), None
    except asyncio.TimeoutError:
        logger.warning(f"{name}: no answer within {timeout:g}s")
        return None, "timeout"
    except asyncio.CancelledError:
        if after_cancel is not None and sent:
            llm.create_task(_outlive(name, call_id, fut, deadline - loop.time(), after_cancel,
                                     after_lost))
            kept = True
        elif after_lost is not None:
            after_lost()
        raise
    except Exception as e:  # noqa: BLE001 — the request never reached the client
        logger.warning(f"{name}: could not ask the client ({e!r})")
        return None, "unreachable"
    finally:
        # Every way out, a cancel (the call itself was cancelled: no result) among
        # them, unless a task waits on. A no-op once the client answered: resolve
        # already took the entry.
        if not kept:
            consult_bridge.cancel(call_id)


async def _outlive(name: str, call_id: str, fut, left: float, then, lost=None) -> None:
    """_ask_client's wait for a call whose own wait was cancelled (after_cancel); `lost()`
    when no result comes in time (after_lost)."""
    try:
        result = await asyncio.wait_for(fut, max(left, 0.0))
    except asyncio.TimeoutError:
        logger.info(f"{name}: no answer within the call's time after its cancel")
        if lost is not None:
            lost()
        return
    finally:
        consult_bridge.cancel(call_id)
    try:
        await then(result)
    except Exception as e:  # noqa: BLE001 — best effort: the session may be ending
        logger.warning(f"{name}: its late result was not passed on ({e!r})")


async def call_client_tool(llm, name: str, args: Mapping[str, Any],
                          extra: dict | None = None) -> dict:
    """Ask the client to perform `name` and return what it answers, as a dict: what a
    client tool's handler hands the model (_client_tool), and what the brain gets when it
    calls one itself, as the goodbye backstop and the sleep phrase call end_conversation
    (goodbye.py, #221; `llm` is then whichever processor pushes the call).
    `extra`: fields of the brain's own in the message, beside the arguments (that one's
    "said")."""
    result, failure = await _ask_client(llm, "client_tool", CLIENT_CALL_PREFIX, name, args,
                                        CLIENT_TOOL_TIMEOUT_S, extra=extra)
    if failure == "timeout":
        result = {"ok": False, "error": "the device did not respond"}
    elif failure:
        result = {"ok": False, "error": "the device could not be reached"}
    if not isinstance(result, dict):
        result = {"ok": True, "result": result}
    logger.info(f"{name}: {quoted(str(result))}")
    return result


def _client_tool(name: str):
    """The handler for a tool the client performs: ask it, return what it answers.
    The model gets exactly one result for every call that is not itself cancelled."""
    async def handler(params: FunctionCallParams):
        await params.result_callback(
            await call_client_tool(params.llm, name, params.arguments or {}))
    return handler


# ---------------------------------------------------------------- run control
# openclaw_agent_control (#230), the model's way to ask about, cancel, redirect or add to a
# consult in flight on a Talk session, in any phrasing and language: OpenClaw's own design
# (its realtime rules tell the model to call it). The relay does not run it; it shows the
# call to the Talk client (a toolCall event), and the client runs it -- the Control UI's
# handleToolCall -> submitRealtimeTalkAgentControl -> talk.session.steer, 2026.9.7 -- and
# submits the result back through the relay, the path consult results take.
#
# What the relay's spoken run control already acts on (its classifier on the final
# transcript: "cancel that", "how's it going?", "actually ...") never reaches the model:
# run_control.py holds it, the plugin claims it, and the relay answers it (a host note).
# So the model sees only what that classifier misses -- "scratch that", "how much
# longer?", another language -- and the two never act on the same words.
#
# A cancel goes through on both halves: the relay submits {"status": "cancelled"} as the
# consult's own final result (forced-consults.ts, submitRelayAgentControlProviderResults),
# which owed.Owed.land closes silently, and this call gets the control's result, which the
# model says. The control's result comes back for the control's own call id
# (CONTROL_CALL_PREFIX), so it is never read as the consult's.
#
# A barge-in during the wait cancels the call, as it does every tool's (pipecat's
# cancel_on_interruption; the turn models in brain/formal assume no call outlives the
# turn that made it). The steer has usually gone through by then, so the wait goes on
# off the turn (_ask_client's after_cancel), as an async consult's does, and a result
# that says something changed reaches the model the way the relay's own replies do: a
# host note (ClientNotes.add_host_update), said at the next quiet moment or folded into
# the user's turn. Nothing comes of one that changed nothing.
#
# The wait is bounded: the Control UI holds a tool result until the audio it is playing
# has finished (gateway-relay.ts submitToolResult: outputPlaybackDelayMs, re-checked when
# it runs out), the steer itself waits on the run's queue, and a relay that is cancelling
# a response drops the result outright. What can play meanwhile is short: the run's door
# and ClientNotes stay shut while a call is out (followup_gate._calls_out), and the
# consult narrator skips its line then (FollowupGate.calls_out), so no landed answer,
# progress line or host note starts; a line the model said before the call (its rules
# say call straight away) is a sentence; and the typing bed, which would keep the queue
# busy for as long as it types, goes unheard while a control call waits (thinking_sound,
# _CONTROL). Past the bound the steer may still have acted -- it runs before the result
# is held -- so the model is told it could not be confirmed, not that nothing changed;
# only a call that never went out, or one the client refused, changed nothing. All of
# that is the call's own wait: once a barge-in has cancelled it, the wait off the turn
# keeps nothing quiet (the call is no longer out, and the typing may be heard again),
# and a result held past its end says nothing.
CONTROL_TIMEOUT_S = 10.0
CONTROL_CALL_PREFIX = "teaport-control-"
_CONTROL_MODES = ("status", "steer", "cancel", "followup")
# A control result carries OpenClaw's message as the update and the brain's order to say
# it in plain words (client_notes.PLAIN_UPDATE, as for the relay's own replies: OpenClaw's
# statuses are an operator's). Three updates are the brain's own: no answer in time, the
# call not run, and nothing in progress (_control_result).
_CONTROL_UNCONFIRMED = ("It couldn't be confirmed whether that went through for the request "
                        "that is being worked on in the background.")
_CONTROL_UNREACHED = ("The request that is being worked on in the background could not be "
                      "reached just now, so nothing about it changed.")
_NOTHING_IN_PROGRESS = ("No request was being worked on, so nothing was stopped or changed. If "
                        "the user was asking for something new, such as cancelling a meeting, "
                        "that has not been done: call openclaw_agent_consult for it now, and "
                        "never say it is done. Otherwise answer them as usual. Never say "
                        "OpenClaw, run, or the name of any tool.")


def _control_args(arguments) -> dict | None:
    """The control's arguments as OpenClaw reads them (parseRealtimeVoiceAgentControlToolArgs,
    2026.9.7): `text`, or the first of its aliases (message, request, query), trimmed, and
    `mode` when it is one of the four. None without text. The Control UI parses them again;
    the relay classifies a missing mode from the text."""
    record = arguments if isinstance(arguments, dict) else {}
    text = next((v.strip() for k in ("text", "message", "request", "query")
                 if isinstance(v := record.get(k), str) and v.strip()), "")
    if not text:
        return None
    args = {"text": text}
    mode = record.get("mode")
    if isinstance(mode, str) and mode.strip().lower() in _CONTROL_MODES:
        args["mode"] = mode.strip().lower()
    return args


def _control_aborted(result) -> bool:
    """A control result for a cancel that aborted the run, read from its fields
    (RealtimeVoiceAgentControlResult: mode "cancel", aborted true), not its wording."""
    return (isinstance(result, dict) and result.get("mode") == "cancel"
            and result.get("aborted") is True)


def _control_acted(result, out) -> bool:
    """Whether a control's result shows it acted on a run: a cancel that aborted it
    (_control_aborted), or any control that went through with a run to act on."""
    return _control_aborted(result) or (out.get("ok") is True
                                        and not out.get("nothing_in_progress"))


def _control_result(result, failure) -> dict:
    """What the model gets for a control call: whether it went through, the mode, and the
    update (OpenClaw's message, RealtimeVoiceAgentControlResult.message), with the order to
    say it in plain words. Never the session key, ids or timings the result also carries."""
    from teaport_brain.client_notes import PLAIN_UPDATE
    message = result.get("message") if isinstance(result, dict) else None
    if failure == "timeout":
        # The client may have acted and its result been held (CONTROL_TIMEOUT_S above).
        return {"ok": False, "update": _CONTROL_UNCONFIRMED, "instruction": PLAIN_UPDATE + "."}
    if failure or not isinstance(result, dict) or (result.get("error")
                                                   and not isinstance(message, str)):
        # Never sent, or the client could not run it (talk.session.steer refused, "text
        # required"): {"error": ...}, which is the client's, not the user's.
        return {"ok": False, "update": _CONTROL_UNREACHED, "instruction": PLAIN_UPDATE + "."}
    out: dict[str, str | bool] = {"ok": result.get("ok") is True}
    if result.get("mode") in _CONTROL_MODES:
        out["mode"] = result["mode"]
    out["update"] = (" ".join(message.split()) if isinstance(message, str) and message.strip()
                     else "Done." if out["ok"] else "That did not go through.")
    out["instruction"] = PLAIN_UPDATE + "."
    if result.get("active") is False:
        # Nothing was running (OpenClaw: "There is no active OpenClaw run to cancel.", "I'm
        # not working on an active request right now."). The model called it on words that
        # were not about a request in progress -- in the #230 eval, "cancel my two o'clock"
        # with nothing running, 6 to 9 times in 10 -- and those words still need an answer:
        # a new request is to be done, not reported as "nothing to cancel" (told only to
        # handle it, the model said it had cleared the slot 7 times in 10; with this order,
        # 2 in 20).
        out["nothing_in_progress"] = True
        out["instruction"] = _NOTHING_IN_PROGRESS
    return out


async def _openclaw_agent_control(params: FunctionCallParams, notes=None, owed=None,
                                  control_words=None):
    args = _control_args(params.arguments)
    if args is None:
        await params.result_callback({"ok": False, "error": "text required"})
        return
    # On record before it is sent, whatever comes of it: a cancel sent while a consult's run
    # is not counted yet aborts nothing and reports no cancel, and the consult whose start
    # then fails must not be started again (_consult_and_land). Its result says whether it
    # acted on a run, which a retried start's watch goes by.
    key = control_words.controlled(args.get("mode")) if control_words is not None else None

    def settle(result, out):
        # key is set only beside control_words (the ternary above): both, or neither.
        if key is not None and control_words is not None:
            mode = result.get("mode") if isinstance(result, dict) else None
            control_words.control_result(key, _control_acted(result, out),
                                         mode if mode in _CONTROL_MODES else None)

    def lost():
        # No result will come (a barge-in cancelled the call, and none came in its time,
        # or it never went out): it acted on nothing, as far as is known. As in settle:
        # key non-None is control_words non-None.
        if key is not None and control_words is not None:
            control_words.control_result(key, False)

    async def told_late(result):
        # The call was cancelled (a barge-in) and its result came after: said as the
        # host's update when it changed or reported something (module comment above).
        out = _control_result(result, None)
        settle(result, out)
        if notes is not None and out["ok"] and not out.get("nothing_in_progress"):
            logger.info(f"openclaw_agent_control: result after its cancel -- "
                        f"{quoted(out['update'][:80])}")
            notes.add_host_update(out["update"])

    result, failure = await _ask_client(params.llm, "tool_call", CONTROL_CALL_PREFIX,
                                        OPENCLAW_AGENT_CONTROL.name, args, CONTROL_TIMEOUT_S,
                                        after_cancel=told_late, after_lost=lost)
    out = _control_result(result, failure)
    settle(result, out)   # a timeout or no reply: acted on nothing, as far as is known
    logger.info(f"openclaw_agent_control({args.get('mode', '?')}): "
                f"{'ok' if out['ok'] else failure or 'not ok'} -- {quoted(out['update'][:80])}")
    if owed is not None and _control_aborted(result):
        # The model's cancel aborted the session's lane: a consult whose run returned its
        # empty final first gets no "cancelled" of its own (Owed.settle_empty). Noted as
        # its result reaches the brain; one that comes past the grace, or after a barge-in
        # cancelled the call (told_late, not counted), is the follow-up's (#456).
        owed.note_cancel()
    await params.result_callback(out)


# ---------------------------------------------------------------- the contract
@dataclass(frozen=True)
class ToolContext:
    """What a session can offer its tools. The availability of a tool depends only on
    tts, client_features, call_prompt, run_control, front_end and via, so a context built
    before the PipelineWorker exists (for the schema and the prompt) and the one
    register_tools builds later agree."""
    tts: object = None
    has_tts: bool = False
    client_features: frozenset = frozenset()
    # The session's owed records (owed.Owed): openclaw_agent_consult's consults are
    # dispatched and landed there. None: openclaw_agent_consult consults synchronously on
    # the turn.
    owed: object = None
    gate: object = None
    # The session's WifiSetupVoice (wifi_voice.py), which the wifi_setup tool hands to.
    wifi_voice: object = None
    # The session's CallPrompt (call_prompt.py): it can be asked whether to take a call.
    call_prompt: object = None
    # The schemas the host gave for this session's tools (host_tool_schemas): offered in
    # place of the brain's copy of the same name. Schema only, so register_tools needs none.
    host_schemas: tuple = ()
    # The client is the teaport plugin on OpenClaw's Talk relay, which answers run-control
    # questions (?run_control=1, run_control.py) and whose Talk client runs
    # openclaw_agent_control: the need "run_control". Talk only.
    run_control: bool = False
    # The session's ClientNotes (client_notes.py): a control result that came after its
    # call was cancelled is said through it, as a host note.
    notes: object = None
    # "sip", "talk" or "room" (agent_session's front_end), None when unknown, and the
    # named bridge a Talk session comes through ("discord": host_context.NAMED_CLIENTS),
    # None for the plugin or the room: the need "room_or_talk" (never a phone call, and
    # never someone a bridge relays from far away).
    front_end: str | None = None
    via: str | None = None
    # The session's SessionPairing (pair_device.py), which the pair_device tool hands to.
    pairing: object = None
    # The session's way to open Settings: the settings phrase's own (settings_access
    # SettingsPhrase.open, bound to the session's PhraseVoice), which open_settings calls.
    open_settings: object = None
    # The session's run_control.ControlWords: the plugin's verdicts on the finals said
    # while a consult ran. None without run control (not a Talk session with the plugin):
    # then a consult whose start raced its session is not started again (#540).
    control_words: object = None

    @property
    def relay(self) -> bool:
        """The client hands openclaw_agent_consult's calls to a relay that runs them and
        acks them: the teaport plugin on OpenClaw's Talk relay, which says so with
        ?features=relay. Opt-in, so a client that cannot -- the room's bridge, the phone,
        the Discord bridge, any future one -- never gets a call it would leave unanswered,
        and its consults skip the ack wait (#78). The one place this is decided.

        Or run_control: only the plugin announces it (gateway_server), every plugin since
        #236 does, and it hands the relay the consult's calls as it hands it the control's.
        A box deploy can update the brain without the plugin (install.sh --only brain); an
        older plugin keeps its relay that way, and openclaw_agent_control (offered on
        run_control) is never offered against a consult the relay does not run.
        `or self.run_control` is that compatibility shim: drop it once no supported
        plugin predates features=relay."""
        return "relay" in self.client_features or self.run_control


@dataclass(frozen=True)
class Tool:
    schema: FunctionSchema
    # ctx -> the async handler(params) for this session.
    bind: Callable
    # The TEAPORT_TOOL_<NAME> switch, read at import (a literal setting() per tool, so
    # the config-schema drift test sees every one).
    enabled: bool
    needs: frozenset = frozenset()
    timeout_secs: float | None = None
    # How the system prompt names the tool when it composes the tools paragraph
    # (persona.build_system_prompt). The default sets keep their tuned paragraphs.
    hint: str = ""
    # Its result is information the caller asked for -- an answer -- not the
    # confirmation of something done: a telling of it cut before the caller heard it
    # is owed to them (owed.Owed._resolve, #204). An action's (the volume, the voice,
    # a fact remembered) never is: they asked for it, and its effect or its "done" is
    # nothing still to hear (formal/OwedAnswers.tla, actionOwed).
    answers: bool = False

    @property
    def name(self) -> str:
        return self.schema.name

    @property
    def client(self) -> bool:
        """Performed by the client (the prompt names these in their own sentence)."""
        return any(n.startswith("client:") for n in self.needs)

    @property
    def direct(self) -> bool:
        """One of the session's own controls — its voice, the device it speaks
        through, or the consult it has running — not a source of answers: agent-first mode
        lets the model call these itself rather than through openclaw_agent_consult
        (agent_session.agent_first_directive)."""
        return (self.client or "tts" in self.needs or "call_prompt" in self.needs
                or "run_control" in self.needs or "room_or_talk" in self.needs)


def _plain(handler):
    return lambda ctx: handler


async def _wifi_setup(params: FunctionCallParams, voice=None):
    if voice is None:
        await params.result_callback({"ok": False, "error": "Wi-Fi setup is not available here"})
        return
    await voice.begin(by_model=True)
    # The setup flow speaks from here on; a model turn would talk over it.
    await params.result_callback(
        {"ok": True, "note": "Wi-Fi setup has taken over and is asking the user to confirm. "
                             "It tells the user itself how it goes; you get a notice when it ends."},
        properties=no_inference())


async def _answer_phone_call(params: FunctionCallParams, prompt=None):
    from teaport_brain import call_prompt as cp
    take = _flag((params.arguments or {}).get("take"))
    outcome = cp.NONE if prompt is None else prompt.answer(take)
    logger.info(f"answer_phone_call(take={take}) -> {outcome}")
    if outcome == cp.TAKEN:
        # The brain says it is stepping away and puts the conversation on hold itself; a
        # model turn now would talk over that line.
        await params.result_callback(
            {"ok": True, "note": "You are stepping away to take the call; say nothing now."},
            properties=no_inference())
    elif outcome == cp.DECLINED:
        await params.result_callback(
            {"ok": True, "note": "The call is left ringing and you stay in this "
                                 "conversation. In a few words, say you'll let it ring, and "
                                 "carry on where you were."})
    elif outcome == cp.CLOSED_TAKEN:
        await params.result_callback(
            {"ok": False, "error": "too late: the question had already closed, and you are "
                                   "taking the call (no answer came in time, or the caller "
                                   "was already connected). Say nothing about letting it "
                                   "ring."},
            properties=no_inference())
    elif outcome == cp.CLOSED_RINGING:
        await params.result_callback(
            {"ok": False, "error": "too late: the question had already closed, and the call "
                                   "was left ringing; you are not taking it. If the user "
                                   "wanted you to, say in a few words that it is too late "
                                   "for this one."})
    elif outcome == cp.ASKING:
        # The question is still being said: an answer now comes from a turn under way
        # before it (a new one over it cuts it), not from the user's answer to it.
        await params.result_callback(
            {"ok": False, "error": "the question is still being asked — wait for the "
                                   "user's answer; say nothing now."},
            properties=no_inference())
    elif outcome == cp.UNHEARD:
        # The question was cut before its ask (call_prompt.CallPrompt.heard): the brain
        # asks it again once the user has finished, and a reply now would talk into that.
        await params.result_callback(
            {"ok": False, "error": "the user has not heard the question yet (it was cut "
                                   "off): don't answer it for them. It is asked again; "
                                   "say nothing now."},
            properties=no_inference())
    elif outcome == cp.GONE:
        await params.result_callback(
            {"ok": False, "error": "the caller hung up before you answered; nothing to do"})
    else:
        await params.result_callback(
            {"ok": False, "error": "no phone call is waiting for an answer"})


def _flag(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("true", "1", "yes")


async def _open_settings(params: FunctionCallParams, open_settings=None):
    """The settings phrase's own path ("open my settings", settings_access.py): the code on
    the screen, or the address read out, and the line that says what to do -- spoken by
    the session's PhraseVoice, so the model says nothing after it."""
    from teaport_brain import settings_access as sa
    if open_settings is None:
        await params.result_callback({"ok": False, "error": "settings can't be opened here"})
        return
    outcome = await open_settings()
    if outcome in (sa.OPENED_SHOWN, sa.OPENED_READ_OUT):
        how = ("a code on your screen for their phone's camera app" if outcome == sa.OPENED_SHOWN
               else "an address and a code, read out, for their phone's browser")
        result = {"ok": True, "note": f"Done: you gave the user {how}, and told them what "
                                      "to do. Never repeat a code or an address. Say "
                                      "nothing more now."}
    else:
        why = ("you are on no network, so no phone can reach you; you told the user how to "
               "get you online" if outcome == sa.NOT_OFFLINE
               else "settings can't be reached from a phone on this box right now; you told "
                    "the user so")
        result = {"ok": False, "error": f"Settings did not open: {why}. Say nothing more now."}
    await params.result_callback(result, properties=no_inference())


async def _pair_device(params: FunctionCallParams, pairing=None, front_end=None):
    from teaport_brain import pair_device as pd
    args = params.arguments or {}
    if pairing is None:
        await params.result_callback({"ok": False, "error": "pairing is not available here"})
        return
    if _flag(args.get("cancel", False)):
        stopped = pairing.cancel()
        await params.result_callback(
            {"ok": True, "note": "The code is off the screen; nothing was paired. Say so in "
                                 "a few words."} if stopped == pd.GONE else
            {"ok": True, "note": "The code is off the screen, but it was already opened on a "
                                 "device, which may still connect; you get a notice if it "
                                 "does. Say so in a few words."} if stopped == pd.CONFIRMING else
            {"ok": True, "note": "No code was on the screen; nothing to stop."})
        return
    outcome, info = await pairing.start()
    if outcome == pd.SHOWN:
        note = (f"Your screen on the box is showing a code for the next {info['minutes']} "
                "minutes. Tell the user, in plain words, to open the camera app on their "
                "phone or laptop, point it at your screen, and tap the link it finds. Even "
                "to add the OpenClaw app, they start with the camera app, not the OpenClaw "
                "app's own scanner, which can't read this code; the page that opens gives "
                "them what to put in the app. Never read out a code or a link, and use no "
                "technical words.")
        if front_end == "talk":
            note += (" The user is talking to you from elsewhere: say that whoever scans "
                     "has to be at the box.")
        note += " You get a notice when it is used or runs out."
        await params.result_callback({"ok": True, "note": note})
    elif outcome == pd.STOPPED:
        await params.result_callback(
            {"ok": False, "error": "the code was stopped before it was shown; nothing is on "
                                   "the screen. Say nothing more about it unless asked."},
            properties=no_inference())
    elif outcome == pd.NO_SCREEN:
        await params.result_callback(
            {"ok": False, "error": "this box has no screen that can show the code, and the "
                                   "code is never read out. Say in plain words that you "
                                   "can't connect a device this way here."})
    else:
        await params.result_callback(
            {"ok": False, "error": f"no code could be made right now ({info.get('reason')}). "
                                   "Say in plain words that you couldn't start it and to "
                                   "try again in a little while; don't repeat the reason."})


def _bind_openclaw_agent_consult(ctx: ToolContext):
    # ASYNC consult (its outcome lands later, owed.py) when the session gave us its
    # owed records; agent-first passes none and consults synchronously on the turn.
    # Through the relay only on a session that has one (ToolContext.relay).
    if ctx.owed is not None:
        return functools.partial(_openclaw_agent_consult, owed=ctx.owed, gate=ctx.gate,
                                 relay=ctx.relay, tts=ctx.tts,
                                 control_words=ctx.control_words)
    return functools.partial(_openclaw_agent_consult, gate=ctx.gate, relay=ctx.relay,
                             tts=ctx.tts)


# In the order the model is offered them.
TOOLS: tuple[Tool, ...] = (
    Tool(HOST_STATUS, _plain(_get_host_status),
         setting("TEAPORT_TOOL_GET_HOST_STATUS"),
         answers=True,
         hint="get_host_status (this machine's live free memory, CPU load, decode speed)"),
    Tool(CURRENT_TIME, _plain(_get_current_time),
         setting("TEAPORT_TOOL_GET_CURRENT_TIME"),
         answers=True,
         hint="get_current_time"),
    Tool(WEB_SEARCH, _plain(_web_search),
         setting("TEAPORT_TOOL_WEB_SEARCH"), frozenset({"agent"}),
         answers=True,
         hint="web_search (search the web for anything current, factual, or that you don't know)"),
    Tool(WEB_FETCH, _plain(_web_fetch),
         setting("TEAPORT_TOOL_WEB_FETCH"), frozenset({"agent"}),
         answers=True,
         hint="web_fetch (read a specific web page)"),
    Tool(SEARCH_MEMORY, _plain(_search_memory),
         setting("TEAPORT_TOOL_SEARCH_MEMORY"), frozenset({"agent"}),
         answers=True,
         hint="search_memory (recall what the user told you before, by voice or text)"),
    Tool(REMEMBER, _plain(_remember),
         setting("TEAPORT_TOOL_REMEMBER"), frozenset({"agent"}),
         hint="remember (save a fact the user asks you to remember)"),
    # openclaw_agent_consult runs a full agent turn (~15-35s); pipecat's default 10s
    # function-call timeout abandons it mid-flight and discards the answer that
    # arrives later (the "weather never came back" bug). Its ceiling sits above the
    # handler's own consult caps; the fast tools keep pipecat's 10s.
    Tool(OPENCLAW_AGENT_CONSULT, _bind_openclaw_agent_consult,
         # TEAPORT_TOOL_ASK_OPENCLAW before #230 (its schema row's `former`,
         # settings.py: a box that switched it off keeps it off).
         setting("TEAPORT_TOOL_OPENCLAW_AGENT_CONSULT"),
         frozenset({"agent"}),
         answers=True, timeout_secs=_OPENCLAW_AGENT_CONSULT_TIMEOUT,
         hint="openclaw_agent_consult (your full desktop agent — every tool, deeper "
              "thinking; for multi-step or open-ended requests your quick tools can't "
              "handle)"),
    # Talk only ("run_control"), and only with the consult it controls ("consult"). Its
    # ceiling sits above the handler's own wait (CONTROL_TIMEOUT_S).
    Tool(OPENCLAW_AGENT_CONTROL,
         lambda ctx: functools.partial(_openclaw_agent_control, notes=ctx.notes,
                                       owed=ctx.owed, control_words=ctx.control_words),
         setting("TEAPORT_TOOL_OPENCLAW_AGENT_CONTROL"),
         frozenset({"agent", "consult", "run_control"}),
         timeout_secs=CONTROL_TIMEOUT_S + 5,
         hint="openclaw_agent_control (ask about, cancel, change or add to a request "
              "openclaw_agent_consult is still working on)"),
    Tool(LIST_VOICES, lambda ctx: functools.partial(_list_voices, tts=ctx.tts),
         setting("TEAPORT_TOOL_LIST_VOICES"), frozenset({"tts"}),
         answers=True,
         hint="list_voices (your speaking voices)"),
    Tool(SWITCH_VOICE, lambda ctx: functools.partial(_switch_voice, tts=ctx.tts),
         setting("TEAPORT_TOOL_SWITCH_VOICE"), frozenset({"tts"}),
         hint="switch_voice (change your speaking voice; if the user starts speaking a "
              "different language, switch to a voice for that language and reply in it)"),
    Tool(WIFI_SETUP, lambda ctx: functools.partial(_wifi_setup, voice=ctx.wifi_voice),
         setting("TEAPORT_TOOL_WIFI_SETUP"),
         frozenset({"client:local", "host:wifi_setup"}),
         hint="wifi_setup (connect this box to a different Wi-Fi network when the user asks)"),
    Tool(SET_VOLUME, _plain(_client_tool("set_volume")),
         setting("TEAPORT_TOOL_SET_VOLUME"), frozenset({"client:volume"}),
         hint="set_volume (make your speaker louder or quieter when the user asks)"),
    # Off by default: a testing aid. On, the model can wipe a conversation on a request
    # it misheard.
    Tool(RESTART_SESSION, _plain(_client_tool("restart_session")),
         setting("TEAPORT_TOOL_RESTART_SESSION"), frozenset({"client:restart"}),
         hint="restart_session (start a fresh conversation, only when the user explicitly "
              "asks to restart or start over; once it returns, say one short goodbye)"),
    # call_prompt -- a conversation a phone call can ask (a Talk session, the room mic;
    # never a call itself). Off, a call ends a Talk session with a spoken line and an
    # awake room keeps the box (the caller hears busy), as before issue #111.
    Tool(ANSWER_PHONE_CALL, lambda ctx: functools.partial(_answer_phone_call,
                                                          prompt=ctx.call_prompt),
         setting("TEAPORT_TOOL_ANSWER_PHONE_CALL"), frozenset({"call_prompt"}),
         hint="answer_phone_call (the user's yes or no when you have asked whether to step "
              "away for an incoming phone call)"),
    # room_or_talk -- someone can be at the box to scan its screen; never on a phone call.
    Tool(PAIR_DEVICE, lambda ctx: functools.partial(_pair_device, pairing=ctx.pairing,
                                                    front_end=ctx.front_end),
         setting("TEAPORT_TOOL_PAIR_DEVICE"), frozenset({"agent", "room_or_talk", "host:pairing"}),
         hint="pair_device (connect the user's laptop or phone to you: it shows a code on "
              "your screen for its camera app)"),
    # room_or_talk + host:settings -- where "open my settings" is usable (the owner's
    # surfaces, the Settings site set up): the same opening, for any wording.
    Tool(OPEN_SETTINGS, lambda ctx: functools.partial(_open_settings,
                                                      open_settings=ctx.open_settings),
         setting("TEAPORT_TOOL_OPEN_SETTINGS"), frozenset({"room_or_talk", "host:settings"}),
         hint="open_settings (open your settings, their AI account or key on their phone, "
              "when they ask to open or change them)"),
    # client:sleep -- the local audio bridge announces it only with wake words set: with
    # none there is no sleep to go back to.
    Tool(END_CONVERSATION, _plain(_client_tool("end_conversation")),
         setting("TEAPORT_TOOL_END_CONVERSATION"), frozenset({"client:sleep"}),
         hint="end_conversation (go back to sleep when the user says they are done, "
              "goodnight or go to sleep; once it returns, say one short goodbye)"),
)
TOOLS_BY_NAME = {t.name: t for t in TOOLS}
# The tools whose result is an answer (Tool.answers): owed.Owed reads which replies tell one.
ANSWER_TOOLS = frozenset(t.name for t in TOOLS if t.answers)
# The same guard for the switch: agent-first with openclaw_agent_consult switched off would
# route every turn to a tool the model is not offered.
if AGENT_FIRST and not TOOLS_BY_NAME["openclaw_agent_consult"].enabled:
    logger.warning("TEAPORT_AGENT_FIRST is on but TEAPORT_TOOL_OPENCLAW_AGENT_CONSULT is off — "
                   "ignoring it (agent-first routes every turn through openclaw_agent_consult)")
    AGENT_FIRST = False
# The client features a /talk client may announce (?features=): one per client tool,
# and "phonemes": the client draws a mouth from what is said (local_audio.py, for the
# OLED face), so the session's TTS sends each word's timed phonemes with the audio;
# "mood": the client shows a mood, so the model may tag its replies with one (mood_tag.py);
# and "typing": the client types along to the thinking sound, so it is sent the typing's
# start, end and key presses (thinking_sound.py); "relay": the client hands
# openclaw_agent_consult's calls to a relay that runs them (ToolContext.relay, #78);
# "pause": the client is told when a barge-in pause stops the voice and when it goes on
# (talk_transport.TalkOutputTransport.pause_notice), so it does not take the silence for
# the reply's end.
CLIENT_FEATURES = frozenset(n.split(":", 1)[1] for t in TOOLS for n in t.needs
                            if n.startswith("client:")) | {"phonemes", "mood", "typing",
                                                           "relay", "pause"}


def parse_client_features(raw: str | None) -> frozenset:
    """?features=volume,restart -> the known ones (an unknown name is ignored)."""
    names = {f.strip().lower() for f in (raw or "").split(",") if f.strip()}
    unknown = names - CLIENT_FEATURES
    if unknown:
        logger.warning(f"client announced unknown features {sorted(unknown)} — ignored")
    return frozenset(names & CLIENT_FEATURES)


def _pairing_set_up() -> bool:
    # The front door the QR link points at (TEAPORT_FRONTDOOR_HOST, written by
    # install.sh): a box upgraded without it has nowhere to send a phone.
    from teaport_brain import pairing
    return pairing.available()


def _settings_available() -> bool:
    # The Settings site is set up (settings_access.available: the front door and its
    # Settings port). Stricter than where the phrase is heard (heard_here), which also
    # answers "Settings can't be reached here": the model is never offered a dead end.
    from teaport_brain import settings_access
    return settings_access.available()


def _wifi_setup_installed() -> bool:
    from teaport_brain import wifi_voice
    return wifi_voice.available()


# "host:<part>" needs: is that part installed on this box. Checked per session.
HOST_CHECKS: dict[str, Callable[[], bool]] = {"wifi_setup": _wifi_setup_installed,
                                              "pairing": _pairing_set_up,
                                              "settings": _settings_available}


def _has(need: str, ctx: ToolContext) -> bool:
    if need.startswith("host:"):
        check = HOST_CHECKS.get(need.split(":", 1)[1])
        return bool(check and check())
    if need == "agent":
        return HAS_AGENT
    if need == "tts":
        return ctx.has_tts or ctx.tts is not None
    if need == "call_prompt":
        return ctx.call_prompt is not None
    if need == "run_control":
        return ctx.run_control
    if need == "room_or_talk":
        return ctx.front_end in ("room", "talk") and ctx.via is None
    if need == "consult":
        # The consult switched on: a control with nothing it could control is not offered.
        return any(t.name == OPENCLAW_AGENT_CONSULT.name and t.enabled for t in TOOLS)
    if need.startswith("client:"):
        return need.split(":", 1)[1] in ctx.client_features
    raise ValueError(f"unknown tool need {need!r}")


def active_tools(ctx: ToolContext | None = None) -> list[Tool]:
    """THE tools this session has: switched on, with everything they need. Without a
    context: no voice and a client that announced nothing — what register_tools(llm)
    registers when it is given no tts, so the bare defaults agree too. A session passes
    its own (agent_session: its tts and the client's features)."""
    ctx = ctx or ToolContext()
    return [t for t in TOOLS if t.enabled and all(_has(n, ctx) for n in t.needs)]


def build_tools_schema(ctx: ToolContext | None = None) -> ToolsSchema:
    """The schema the model is offered: active_tools(ctx), each with the host's schema
    for it where the host gave one (ctx.host_schemas), the consult's with the brain's
    status phrase (_with_status_phrase)."""
    ctx = ctx or ToolContext()
    host = {s.name: s for s in ctx.host_schemas}
    return ToolsSchema(standard_tools=[_with_offered_voices(
        _with_status_phrase(host.get(t.name, t.schema))) for t in active_tools(ctx)])


def _with_offered_voices(schema: FunctionSchema) -> FunctionSchema:
    """switch_voice's schema with its enum cut to the voices the engine's model holds
    (engine_tts.offered_voices), asked as each session's schema is built: _switch_voice
    accepts exactly these, and a voice the model lacks would be refused by the engine on
    every request after the switch. Any other schema as it is."""
    if schema.name != SWITCH_VOICE.name or "voice" not in schema.properties:
        return schema
    offered = sorted({v for vs in offered_voices().values() for v in vs})
    if offered == schema.properties["voice"].get("enum"):
        return schema
    return FunctionSchema(name=schema.name, description=schema.description,
                          properties={**schema.properties,
                                      "voice": {**schema.properties["voice"], "enum": offered}},
                          required=list(schema.required))


def _with_status_phrase(schema: FunctionSchema) -> FunctionSchema:
    """The consult's schema, the host's or the brain's copy of OpenClaw's, with the
    brain's optional CONSULT_STATUS added (#120); any other schema as it is. Not in
    agent-first, where nothing says it (no acknowledgement, no progress lines: the turn
    waits for the consult) and every turn would spend words on it. Nor over a field of
    the host's by that name: the host's schema is the contract its relay reads."""
    if (schema.name != OPENCLAW_AGENT_CONSULT.name or AGENT_FIRST
            or CONSULT_STATUS in schema.properties):
        return schema
    return FunctionSchema(name=schema.name, description=schema.description,
                          properties={**schema.properties,
                                      CONSULT_STATUS: _CONSULT_STATUS_PROPERTY},
                          required=list(schema.required))


def host_tool_schemas(host_tools) -> tuple:
    """The FunctionSchemas from the host's tool definitions (OpenClaw's RealtimeVoiceTool:
    type "function", name, description, JSON-schema parameters) that replace the brain's
    own copy of a tool by name (build_tools_schema). Only the host-run tools'
    (HOST_RUN_TOOLS: the consult and, on Talk, the control): they are OpenClaw's, and the
    brain runs them by OpenClaw's contract (_consult_args, _control_args). Whether a
    session has one is still active_tools' call (the control needs a Talk session). Any
    other host tool is dropped and logged, even one that shares a brain tool's name: the
    brain's handler reads the brain's schema, and a host's web_search with other
    parameters would hand it arguments it does not read. A malformed host-run definition
    is dropped too, and the brain's copy stands."""
    out = []
    for tool in host_tools or ():
        name = tool.get("name") if isinstance(tool, dict) else None
        if name not in HOST_RUN_TOOLS:
            logger.warning(f"host tool {name!r} not offered: only the host's own consult "
                           "and control schemas are taken")
            continue
        params = tool.get("parameters")
        if (tool.get("type", "function") != "function" or not isinstance(params, dict)
                or not isinstance(params.get("properties", {}), dict)
                or not isinstance(params.get("required", []), list)):
            logger.warning(f"host tool {name}: malformed definition — offering the "
                           "brain's copy")
            continue
        out.append(FunctionSchema(name=name, description=str(tool.get("description") or ""),
                                  properties=params.get("properties", {}),
                                  required=params.get("required", [])))
    return tuple(out)


# "Working on it" speech is primarily the MODEL's job: VOICE_OVERLAY tells it to say
# one short, request-specific line before a web search/fetch, so the wording varies
# naturally with context. But gpt-oss often goes straight to the tool call with no
# text (observed live) — so a deterministic NET below speaks a contextual line built
# from the tool's own arguments whenever the model stayed silent. Each completion in
# a tool CHAIN resets the tracker, so a silent multi-step chain produces audible
# progress ("Looking up X." ... "Opening that page.") instead of a minute of dead air.


def _args_summary(args: Mapping[str, Any], cap: int = 60) -> str:
    """One short human-readable value (query, url, fact, ...)."""
    for v in (args or {}).values():
        s = str(v).strip()
        if s:
            return s if len(s) <= cap else s[: cap - 3] + "..."
    return ""


def _fallback_line(name: str, args: Mapping[str, Any], t) -> str | None:
    """Deterministic-but-contextual 'working on it' line, per tool; `t` is i18n.T."""
    if name == "web_search":
        # The query said whole or not at all, as the status phrase is: it was cut at 40
        # characters with "...", and the voice said "... la biblioteca centr....". The
        # model writes it in the session's language (#300: all but one Spanish and
        # Italian query of the eval), as keywords, which "Looking up" frames as they are.
        # Not a URL or an operator ("site:"), which no one would say aloud either.
        q = " ".join(str((args or {}).get("query") or "").split()).strip(
            _STATUS_STOPS + "¿¡")
        if not q:
            return None
        if _NOT_PROSE.search(q) or _too_long(q):
            return t._("On it.")
        return t._("Looking up {q}.").format(q=q)
    if name == "web_fetch":
        return t._("Opening that page.")
    if name == "openclaw_agent_consult":
        # Agent-first: every turn is a consult — a stock ack per turn would be
        # noise (ThinkingSound covers the wait) and would corrupt TURN-TIMING's
        # tts_first_audio, which must mark the ANSWER in this mode.
        if AGENT_FIRST:
            return None
        # The model's own words for the listener when they can be said (CONSULT_STATUS,
        # _status_phrase): the same phrase the first progress line repeats. Else a
        # plain "On it.": it was "I'll work on that — give me a moment." for every
        # consult alike (#120).
        phrase, _ = _status_phrase(
            args.get(CONSULT_STATUS) if isinstance(args, dict) else None, t.lang)
        return t._("Sure — {phrase}.").format(phrase=phrase) if phrase else t._("On it.")
    if name == "pair_device":
        # The code takes a few seconds to come up (pairing reads the device list first),
        # and the model mostly calls this without a word, leaving the room in silence.
        # A plain "one moment" that promises nothing: the outcome (a code up, no screen,
        # unavailable, stopped) is not known yet, and the tool's result has the model
        # say what to do. A cancel is instant and says its own line.
        if _flag(args.get("cancel", False)):
            return None
        return t._("One moment, let me set that up.")
    return None  # instant tools: speaking would take longer than the call


def _install_spoke_tracker(llm) -> None:
    """Track whether the CURRENT completion emitted any real text. Patched at the
    service level (not a pipeline processor) so the flag is guaranteed set before
    function handlers run — downstream processors race the handler, this doesn't."""
    if getattr(llm, "_teaport_spoke_patched", False):
        return
    llm._teaport_spoke_patched = True
    llm._teaport_spoke = False
    llm._teaport_filled = False   # a filler line of the brain's went out for this completion
    orig_push = llm.push_frame

    async def push_frame(frame, direction=FrameDirection.DOWNSTREAM):
        if isinstance(frame, LLMFullResponseStartFrame):
            llm._teaport_spoke = False
            llm._teaport_filled = False
        elif isinstance(frame, LLMTextFrame):
            if any(c.isalnum() for c in getattr(frame, "text", "")):
                llm._teaport_spoke = True
        return await orig_push(frame, direction)

    llm.push_frame = push_frame


async def _bubble(llm, text: str) -> None:
    """A closed, display-only assistant bubble in the Talk view (never spoken).
    The view renders markdown, so these are styled like the native chat's tool
    cards: blockquote + bold tool name + code-span argument."""
    await llm.push_frame(OutputTransportMessageUrgentFrame(
        message={"type": "transcript", "role": "assistant", "final": True,
                 "text": text}))


# Tools that are quick as a rule but can be slow: their "working on it" line is said only
# once the call has run this long with no result, so a quick call stays silent. Memory
# search embeds remotely since #525: 0.8-1.5 s warm on the device, 2.6-3.6 s cold, and up
# to TEAPORT_MEMORY_SEARCH_TIMEOUT when the embedder is down (#539). The cost: a search
# that ends while the line still plays (about 1.6-2.4 s in) is answered once it has
# played, up to ~0.5 s later than with no line (pipecat runs the next completion after the
# bot stops speaking); warm and cold searches fall outside that window.
LATE_FILLER_SECS = {"search_memory": 1.6}


async def _late_filler(llm, secs: float, lang_fn, captions_ahead: bool) -> None:
    """The slow call's line, after `secs`; cancelled when its result comes (or it fails).
    One line per completion: none when the model or another filler has spoken since
    (parallel calls: two searches, or a search beside a web_search's "Looking up X.")."""
    await asyncio.sleep(secs)
    if getattr(llm, "_teaport_spoke", False) or getattr(llm, "_teaport_filled", False):
        return
    llm._teaport_filled = True
    line = i18n.for_espeak(lang_fn())._("On it.")
    if captions_ahead:
        await caption_ahead(llm, line)
    await llm.push_frame(TTSSpeakFrame(line, append_to_context=False))


def _wrap(name, handler, lang_fn, captions_ahead: bool = False):
    async def wrapped(params: FunctionCallParams):
        late = None
        # Best-effort UX around the call — a display/speech failure must never
        # break the tool itself.
        try:
            args = params.arguments or {}
            # The bubble is the card: the only display of a tool the brain runs itself.
            # No {"type": "tool_call"} goes for it. The plugin hands those to the relay's
            # onToolCall, and OpenClaw has no display-only tool call: the relay shows
            # every call to the Talk client as one to RUN (OpenClaw 2026.9.7 to main).
            # The Control UI and Android answered the brain's web_search with an error
            # result, and the Apple app sent it to talk.client.toolCall, which rejected it,
            # with "Thinking…" shown meanwhile; no client drew a card. Only a host-run
            # tool's handler sends one (HOST_RUN_TOOLS: _send_call), the call OpenClaw runs.
            summary = _args_summary(args)
            await _bubble(params.llm,
                          f"> 🔧 **{name}**" + (f" · `{summary}`" if summary else ""))
            if not getattr(params.llm, "_teaport_spoke", True):
                line = _fallback_line(name, args, i18n.for_espeak(lang_fn()))
                if line:
                    setattr(params.llm, "_teaport_filled", True)
                    # append_to_context=False — same as the consult narrator's
                    # lines: audio-only, never an assistant message the heard
                    # corrector could misanchor on, and marked as a filler
                    # context for the ledger.
                    if captions_ahead:
                        # Talk: charted now, before the handler sends the call, or its
                        # playout-paced final lands while OpenClaw starts the consult
                        # and fails it (captions.py, caption_ahead).
                        await caption_ahead(params.llm, line)
                    await params.llm.push_frame(
                        TTSSpeakFrame(line, append_to_context=False))

            # Mirror the native card's status dimension: intercept the result to
            # post a failure bubble (with duration) when the tool errors. Success
            # stays silent — the spoken answer is the success signal, and a ✓ per
            # call would just clutter the transcript.
            orig_cb = params.result_callback
            t0 = time.monotonic()
            # Not agent-first: a stock line there would be the turn's first audio, which
            # TURN-TIMING's tts_first_audio keeps for the answer (as _fallback_line's consult).
            if (name in LATE_FILLER_SECS and not AGENT_FIRST
                    and not getattr(params.llm, "_teaport_spoke", True)):
                late = asyncio.create_task(_late_filler(
                    params.llm, LATE_FILLER_SECS[name], lang_fn, captions_ahead))

            async def result_cb(result, **kwargs):
                if late is not None:
                    late.cancel()
                try:
                    failed = isinstance(result, dict) and (
                        result.get("error") or result.get("ok") is False)
                    if failed:
                        detail = str(result.get("error") or "failed")
                        await _bubble(params.llm,
                                      f"> ⚠️ **{name}** — {detail} "
                                      f"· {time.monotonic() - t0:.1f}s")
                except Exception:  # noqa: BLE001
                    pass
                await orig_cb(result, **kwargs)

            params.result_callback = result_cb
        except Exception as e:  # noqa: BLE001
            logger.debug(f"tool-call display skipped for {name}: {e!r}")
        try:
            await handler(params)
        finally:
            if late is not None:
                late.cancel()   # a handler that failed or was cancelled says nothing late
    return wrapped


def register_tools(llm, lang: str = "en-us", tts=None, owed=None, gate=None,
                   client_features: frozenset = frozenset(), wifi_voice=None,
                   call_prompt=None, run_control: bool = False, notes=None,
                   captions_ahead: bool = False, front_end: str | None = None,
                   via: str | None = None, pairing=None, open_settings=None,
                   control_words=None) -> None:
    """Wire the handlers of active_tools() onto `llm` — exactly the tools
    build_tools_schema offered for the same tts and client_features. `owed`, if given,
    is the session's owed records (owed.Owed), which a background consult is dispatched
    to and lands in; providing it switches openclaw_agent_consult to the ASYNC path. `gate` (a
    FollowupGate), if given, lets the consult narrator wait for a conversational gap
    before speaking its progress lines. `run_control`: a Talk session whose plugin answers
    run-control questions (ToolContext.run_control), where openclaw_agent_control is
    offered. `notes`: the session's ClientNotes (ToolContext.notes). `captions_ahead`
    charts a tool call's filler before the call (Talk: captions.caption_ahead).
    `front_end`, `via`, `pairing`, `open_settings` and `control_words`: ToolContext's."""
    _install_spoke_tracker(llm)
    # Live language: read the TTS service at call time, so a mid-session
    # switch_voice also switches the fallback lines' language; without one, the
    # registered session language. One function either way: `tts` is fixed once
    # registration ran.
    def lang_fn():
        if tts is not None:
            return getattr(tts, "espeak_language", lang).split("-")[0]
        return (lang or "en-us").split("-")[0]
    ctx = ToolContext(tts=tts, client_features=frozenset(client_features),
                      owed=owed if HAS_AGENT else None, gate=gate,
                      wifi_voice=wifi_voice, call_prompt=call_prompt,
                      run_control=run_control, notes=notes, front_end=front_end,
                      via=via, pairing=pairing, open_settings=open_settings,
                      control_words=control_words)
    for tool in active_tools(ctx):
        kw = {"timeout_secs": tool.timeout_secs} if tool.timeout_secs else {}
        llm.register_function(tool.name, _wrap(tool.name, tool.bind(ctx), lang_fn,
                                               captions_ahead), **kw)
