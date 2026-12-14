// OpenClaw's spoken run control (#230): the relay's spoken replies reach the brain
// (sendUserMessage, as a host note); the bridge answers the brain's question whether the
// relay's run control took a final said while a consult runs (run_control), claiming it
// only once the relay acts; and the model's own openclaw_agent_control calls go to the
// relay with their results routed back. No OpenClaw and no brain: a fake WebSocket plays
// the brain, and stand-ins play the SDK's shouldAutoControlRealtimeVoiceAgentText and
// isLikelyRealtimeVoiceAssistantEchoTranscript.
//
//   node --test test/run-control.test.mjs

import assert from "node:assert/strict";
import { afterEach, beforeEach, test } from "node:test";

import { CONFIRM_MS, CONSULT_START_HOLD_MS, ECHO_LOOKBACK_MS, buildTeaportRealtimeProvider } from "../provider.js";

class FakeWebSocket {
  static last = null;
  constructor(url) {
    this.url = url;
    this.sent = [];
    this.listeners = {};
    FakeWebSocket.last = this;
    queueMicrotask(() => this.emit("open", {}));
  }
  addEventListener(type, fn) {
    (this.listeners[type] ||= []).push(fn);
  }
  emit(type, ev) {
    for (const fn of this.listeners[type] || []) fn(ev);
  }
  send(data) {
    this.sent.push(typeof data === "string" ? JSON.parse(data) : data);
  }
  close() {
    queueMicrotask(() => this.emit("close", {}));
  }
  reply(msg) {
    this.emit("message", { data: JSON.stringify(msg) });
  }
}

let realWebSocket;
beforeEach(() => {
  realWebSocket = globalThis.WebSocket;
  globalThis.WebSocket = FakeWebSocket;
});
afterEach(() => {
  globalThis.WebSocket = realWebSocket;
});

// A brain that waits 7.5 s for a run-control answer (run_control.CLAIM_WAIT_S), which the
// hold for a consult's start needs.
const HELLO = {
  type: "hello",
  features: {
    context: { max_chars: 2000, max_notes: 20, respond_interval_s: 15 },
    run_control: { claim_wait_ms: 7500 },
  },
};
// What the relay hands sendUserMessage (buildRealtimeVoiceAgentControlSpeechMessage).
const STATUS = [
  "Internal OpenClaw voice control result.",
  "Do not delegate this message or call any tools.",
  "Speak this exact OpenClaw status to the voice call, without adding, removing, or rephrasing words.",
  'Status: "Cancelled the active OpenClaw run."',
].join("\n");
// A stand-in for the SDK's classifier, over a few synthetic phrasings.
const isControl = (text) => /^(cancel that|never mind|how's it going\??|actually\b.*)$/i.test(text);
// And for classifyRealtimeVoiceAgentControlText, over the same phrasings.
const controlMode = (text) =>
  /^(cancel that|never mind)$/i.test(text) ? "cancel" : /^actually\b/i.test(text) ? "steer" : "status";

// setImmediate, not setTimeout: the confirmation tests mock the timers.
const tick = () => new Promise((r) => setImmediate(r));
const noEcho = () => false;

// `hold`: the bridge's hold on transcripts while a consult starts (CONSULT_START_HOLD_MS).
// Off by default here: these tests are about a consult the relay has under way; the
// start's hold has its own section below.
async function session({
  runControl = async () => ({ isControl, mode: controlMode, isEcho: noEcho }),
  hello = true,
  ready = true,
  hold = 0,
  helloMsg = HELLO,
} = {}) {
  const logs = [];
  const toolCalls = [];
  const events = [];
  const transcripts = [];
  const provider = buildTeaportRealtimeProvider({
    url: "ws://brain/talk",
    hostVersion: "2026.9.7",
    log: (m) => logs.push(m),
    runControl,
    consultStartHoldMs: hold,
  });
  const bridge = provider.createBridge({
    providerConfig: {},
    onToolCall: (c) => toolCalls.push(c),
    onEvent: (e) => events.push(e),
    onTranscript: (role, text, final) => transcripts.push([role, text, final]),
  });
  await bridge.connect();
  const ws = FakeWebSocket.last;
  if (hello) ws.reply(helloMsg);
  if (hello && ready) ws.reply({ type: "ready" });
  return { bridge, ws, logs, toolCalls, events, transcripts };
}

const notes = (ws) => ws.sent.filter((m) => m?.type === "context");

// The answers to question `id`, without the classifier's verdict and mode (verdicts() and
// modes() have them).
const results = (ws, id) =>
  ws.sent
    .filter((m) => m?.type === "run_control_result" && m.id === id)
    .map(({ control, mode, ...answer }) => answer);
const verdicts = (ws, id) =>
  ws.sent.filter((m) => m?.type === "run_control_result" && m.id === id).map((m) => m.control);
const modes = (ws, id) =>
  ws.sent.filter((m) => m?.type === "run_control_result" && m.id === id).map((m) => m.mode);

async function ask(ws, text, id = "r1") {
  ws.reply({ type: "run_control", id, text });
  for (let i = 0; i < 5; i += 1) await tick();
  return results(ws, id);
}

// The brain's user final, as UserTranscriptEmitter sends it; the bridge forwards it to the
// relay, which reads it for run control.
function said(ws, text) {
  ws.reply({ type: "transcript", role: "user", text, final: true });
}

function startConsult(ws, bridge, callId = "teaport-consult-a1", { acked = true } = {}) {
  ws.reply({ type: "tool_call", call_id: callId, name: "openclaw_agent_consult", args: { question: "q" } });
  if (acked) bridge.submitToolResult(callId, { status: "working" }, { willContinue: true });
}

// ── sendUserMessage ─────────────────────────────────────────────────────────────

test("the relay's spoken reply goes to the brain as a host note it answers", async () => {
  const { bridge, ws } = await session();
  bridge.sendUserMessage(`  ${STATUS}  `);
  const [note] = notes(ws);
  assert.deepEqual(
    { text: note.text, respond: note.respond, kind: note.kind, source: note.source },
    { text: STATUS, respond: true, kind: "openclaw-voice", source: "host" },
  );
  ws.reply({ type: "context_result", id: note.id, ok: true, status: "queued" });
});

test("a host note the brain cannot take is dropped with a log line, never queued", async () => {
  const early = await session({ ready: false });
  early.bridge.sendUserMessage(STATUS);
  assert.equal(notes(early.ws).length, 0, "a note went out before ready");
  assert.match(early.logs.join("\n"), /dropped/);

  const old = await session({ hello: false });
  old.bridge.sendUserMessage(STATUS);
  assert.equal(notes(old.ws).length, 0);

  const refused = await session();
  refused.bridge.sendUserMessage(STATUS);
  const [note] = notes(refused.ws);
  refused.ws.reply({ type: "context_result", id: note.id, ok: false, error: "too_long", message: "x" });
  await tick();
  assert.match(refused.logs.join("\n"), /refused an OpenClaw voice message \(too_long\)/);

  const blank = await session();
  blank.bridge.sendUserMessage("   ");
  assert.equal(notes(blank.ws).length, 0);
});

test("a client's note never passes for the host's", async () => {
  // sendContext is what teaport.talk.context calls (context.js); only sendUserMessage
  // marks a note as the host's.
  const { bridge, ws } = await session();
  const pending = bridge.sendContext({ text: "tap", respond: true, kind: "ui-event" });
  const [note] = notes(ws);
  assert.equal("source" in note, false);
  ws.reply({ type: "context_result", id: note.id, ok: true, status: "applied" });
  await pending;
});

// ── run control ─────────────────────────────────────────────────────────────────

test("control words are claimed once the relay acts on them, and its reply follows the claim", async () => {
  const { bridge, ws, toolCalls } = await session();
  startConsult(ws, bridge);
  assert.equal(toolCalls.length, 1, "the consult still reaches the relay");
  said(ws, "cancel that");
  assert.deepEqual(await ask(ws, "cancel that", "r1"), [], "nothing until the relay acts");
  bridge.sendUserMessage(STATUS);
  const order = ws.sent.filter((m) => m?.type === "run_control_result" || m?.type === "context").map((m) => m.type);
  assert.deepEqual(order, ["run_control_result", "context"], "the claim reaches the brain before the relay's reply");
  assert.deepEqual(results(ws, "r1"), [{ type: "run_control_result", id: "r1", claimed: true }]);
  // Other words are the model's at once.
  assert.deepEqual(await ask(ws, "What's the weather like?", "r2"), [
    { type: "run_control_result", id: "r2", claimed: false },
  ]);
});

test("a consult the relay cancelled confirms the claim, and the transcript and question may cross", async () => {
  const { bridge, ws } = await session();
  startConsult(ws, bridge);
  // The question first, the transcript after: the relay acts once it reads the words.
  assert.deepEqual(await ask(ws, "never mind", "r1"), []);
  said(ws, "never mind");
  bridge.submitToolResult("teaport-consult-a1", { status: "cancelled", message: "Cancelled the active OpenClaw run." });
  assert.deepEqual(results(ws, "r1"), [{ type: "run_control_result", id: "r1", claimed: true }]);
  // The relay already acted when the question comes (the transcript went first): at once.
  startConsult(ws, bridge, "teaport-consult-a2");
  said(ws, "how's it going?");
  bridge.sendUserMessage(STATUS);
  assert.deepEqual(await ask(ws, "how's it going?", "r2"), [{ type: "run_control_result", id: "r2", claimed: true }]);
});

test("a cancel that wins the race is claimed with no consult left open", async () => {
  // The transcript goes first, the relay cancels the only consult, and the question
  // comes after: no consult is open any more -- closed by the very act it asks about.
  const { bridge, ws } = await session();
  startConsult(ws, bridge);
  said(ws, "cancel that");
  bridge.submitToolResult("teaport-consult-a1", { status: "cancelled", message: "Cancelled the active OpenClaw run." });
  assert.deepEqual(await ask(ws, "cancel that", "r1"), [{ type: "run_control_result", id: "r1", claimed: true }]);
  // Said again with nothing running, the act on the first claims nothing.
  said(ws, "cancel that");
  assert.deepEqual(await ask(ws, "cancel that", "r2"), [{ type: "run_control_result", id: "r2", claimed: false }]);
});

test("words said again are not confirmed by the act on the first time", async (t) => {
  // "cancel that" twice, the second asked about before its own transcript reaches the
  // bridge: matched with the first final, the relay's act on the first would claim it.
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const { bridge, ws } = await session();
  startConsult(ws, bridge);
  said(ws, "cancel that");
  assert.deepEqual(await ask(ws, "cancel that", "r1"), []);
  bridge.sendUserMessage(STATUS);
  assert.deepEqual(results(ws, "r1"), [{ type: "run_control_result", id: "r1", claimed: true }]);
  startConsult(ws, bridge, "teaport-consult-a2");
  assert.deepEqual(await ask(ws, "cancel that", "r2"), [], "the first act claims nothing new");
  said(ws, "cancel that");
  bridge.sendUserMessage(STATUS);
  assert.deepEqual(results(ws, "r2"), [{ type: "run_control_result", id: "r2", claimed: true }]);
  // Asked ahead again, and this time the relay does not act: the model's words.
  assert.deepEqual(await ask(ws, "cancel that", "r3"), []);
  said(ws, "cancel that");
  t.mock.timers.tick(CONFIRM_MS);
  await tick();
  assert.deepEqual(results(ws, "r3"), [{ type: "run_control_result", id: "r3", claimed: false }]);
});

test("a plain question said before the relay acts on earlier control words stays the model's", async () => {
  // A steer, then a question said before the relay's act on the steer lands (the brain
  // holds the question behind the steer's, and asks about it once that is answered).
  const { bridge, ws } = await session();
  startConsult(ws, bridge);
  said(ws, "actually make it tomorrow");
  assert.deepEqual(await ask(ws, "actually make it tomorrow", "r1"), []);
  said(ws, "what's the capital of France?");
  bridge.sendUserMessage(STATUS);
  assert.deepEqual(results(ws, "r1"), [{ type: "run_control_result", id: "r1", claimed: true }]);
  assert.deepEqual(await ask(ws, "what's the capital of France?", "r2"), [
    { type: "run_control_result", id: "r2", claimed: false },
  ]);
  // The same with a cancel, whose cancelled result closes the consult first.
  startConsult(ws, bridge, "teaport-consult-a2");
  said(ws, "cancel that");
  assert.deepEqual(await ask(ws, "cancel that", "r3"), []);
  said(ws, "what's the weather in Oslo?");
  bridge.submitToolResult("teaport-consult-a2", { status: "cancelled", message: "Cancelled the active OpenClaw run." });
  assert.deepEqual(results(ws, "r3"), [{ type: "run_control_result", id: "r3", claimed: true }]);
  assert.deepEqual(await ask(ws, "what's the weather in Oslo?", "r4"), [
    { type: "run_control_result", id: "r4", claimed: false },
  ]);
});

test("words the relay does not act on within CONFIRM_MS are the model's", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const { bridge, ws, logs } = await session();
  startConsult(ws, bridge);
  // An act from before the words reached the relay does not count for them.
  bridge.sendUserMessage(STATUS);
  said(ws, "actually make it tomorrow");
  assert.deepEqual(await ask(ws, "actually make it tomorrow", "r1"), []);
  t.mock.timers.tick(CONFIRM_MS - 1);
  await tick();
  assert.deepEqual(results(ws, "r1"), []);
  t.mock.timers.tick(1);
  await tick();
  assert.deepEqual(results(ws, "r1"), [{ type: "run_control_result", id: "r1", claimed: false }]);
  assert.match(logs.join("\n"), /did not act within 2000 ms/);
  // A late act confirms nothing any more.
  bridge.sendUserMessage(STATUS);
  assert.equal(results(ws, "r1").length, 1);
});

test("what the relay takes for the assistant's echo is never claimed", async () => {
  // The relay drops a final that overlaps the assistant's recent speech before its run
  // control reads it (isLikelyAssistantEchoTranscript): mirrored with the SDK's check, on
  // the finals this bridge forwarded, as they stood when the words reached the relay.
  const seen = [];
  const isEcho = (params) => {
    seen.push(params);
    return params.text === "cancel that check on the inbox";
  };
  const { bridge, ws } = await session({ runControl: async () => ({ isControl: () => true, isEcho }) });
  startConsult(ws, bridge);
  ws.reply({ type: "transcript", role: "assistant", text: "I'll cancel that check on the inbox.", final: true, utterance: "u1" });
  said(ws, "cancel that check on the inbox");
  assert.deepEqual(await ask(ws, "cancel that check on the inbox", "r1"), [
    { type: "run_control_result", id: "r1", claimed: false },
  ]);
  const [params] = seen;
  assert.equal(params.lookbackMs, ECHO_LOOKBACK_MS);
  assert.equal(ECHO_LOOKBACK_MS, 12_000);
  assert.deepEqual(
    params.transcript.map(({ role, text }) => [role, text]),
    [
      ["assistant", "I'll cancel that check on the inbox."],
      ["user", "cancel that check on the inbox"],
    ],
  );
  assert.ok(params.transcript.every((e) => !Number.isNaN(Date.parse(e.at))), "entries carry ISO times, as the SDK reads them");
  // Not an echo: claimed once the relay acts, as usual.
  said(ws, "stop it");
  assert.deepEqual(await ask(ws, "stop it", "r2"), []);
  bridge.sendUserMessage(STATUS);
  assert.equal(results(ws, "r2")[0].claimed, true);
});

test("nothing is claimed with no consult the relay is running", async () => {
  const { bridge, ws } = await session();
  assert.equal((await ask(ws, "cancel that", "r1"))[0].claimed, false, "no consult at all");
  // Asked for, but the relay never acknowledged it (the brain's CLI lane runs it).
  startConsult(ws, bridge, "teaport-consult-b", { acked: false });
  assert.equal((await ask(ws, "cancel that", "r2"))[0].claimed, false, "not acknowledged");
  // Acknowledged, then answered: over.
  bridge.submitToolResult("teaport-consult-b", { status: "working" }, { willContinue: true });
  bridge.submitToolResult("teaport-consult-b", { text: "Sunny." });
  assert.equal((await ask(ws, "cancel that", "r3"))[0].claimed, false, "answered");
  // A tool result for an id the plugin never handed the relay (an old brain's own-tool
  // call, fc_…) is no consult.
  bridge.submitToolResult("fc_1", { ok: true }, { willContinue: true });
  assert.equal((await ask(ws, "cancel that", "r4"))[0].claimed, false);
});

test("without the SDK's classifier, or when it throws, nothing is claimed, and every question is answered", async () => {
  for (const runControl of [
    async () => ({}),
    async () => undefined,
    async () => {
      throw new Error("no realtime-voice SDK");
    },
    async () => ({
      isControl: () => {
        throw new Error("classifier bug");
      },
    }),
    null, // nothing given at all
  ]) {
    const { bridge, ws } = await session({ runControl });
    startConsult(ws, bridge);
    assert.deepEqual(await ask(ws, "cancel that"), [{ type: "run_control_result", id: "r1", claimed: false }]);
  }
  // Without the echo check (or with one that throws), the claim still waits for the relay.
  const { bridge, ws } = await session({
    runControl: async () => ({
      isControl,
      isEcho: () => {
        throw new Error("echo bug");
      },
    }),
  });
  startConsult(ws, bridge);
  assert.deepEqual(await ask(ws, "cancel that"), []);
  bridge.sendUserMessage(STATUS);
  assert.equal(results(ws, "r1")[0].claimed, true);
});

test("the SDK pieces are loaded once, when the session is made", async () => {
  let loads = 0;
  const { bridge, ws } = await session({
    runControl: async () => {
      loads += 1;
      return { isControl, isEcho: noEcho };
    },
  });
  assert.equal(loads, 1);
  startConsult(ws, bridge);
  await ask(ws, "cancel that", "r1");
  bridge.sendUserMessage(STATUS);
  await ask(ws, "never mind", "r2");
  assert.equal(loads, 1);
});

test("the plugin tells the brain it answers run-control questions", async () => {
  const { ws } = await session();
  assert.equal(new URL(ws.url).searchParams.get("run_control"), "1");
});

// ── the model's openclaw_agent_control ─────────────────────────────────────────

test("a control call goes to the relay, and its result back to the brain, never as a consult's", async () => {
  const { bridge, ws, toolCalls } = await session();
  startConsult(ws, bridge);
  const args = { text: "scratch that", mode: "cancel" };
  ws.reply({ type: "tool_call", call_id: "teaport-control-c1", name: "openclaw_agent_control", args });
  assert.deepEqual(toolCalls.at(-1), {
    itemId: "teaport-control-c1",
    callId: "teaport-control-c1",
    name: "openclaw_agent_control",
    args,
  });
  // A claim is waiting when the control's own result comes back (the Control UI's
  // talk.session.steer result: a cancel carries providerResult {status: "cancelled"}).
  said(ws, "cancel that");
  assert.deepEqual(await ask(ws, "cancel that", "r1"), []);
  const result = {
    ok: true,
    mode: "cancel",
    active: true,
    aborted: true,
    message: "Cancelled the active OpenClaw run.",
    providerResult: { status: "cancelled", message: "Cancelled the active OpenClaw run." },
  };
  bridge.submitToolResult("teaport-control-c1", result);
  assert.deepEqual(ws.sent.at(-1), { type: "tool_result", call_id: "teaport-control-c1", result, will_continue: false });
  assert.deepEqual(results(ws, "r1"), [], "a control's result is not the relay's spoken run control acting");
  // The consult is still open: its own cancelled result is what closes it.
  bridge.submitToolResult("teaport-consult-a1", { status: "cancelled", message: "Cancelled the active OpenClaw run." });
  assert.equal(results(ws, "r1")[0].claimed, true);
  assert.equal((await ask(ws, "cancel that", "r2"))[0].claimed, false, "no consult open any more");
});

test("only OpenClaw's own tools go to the relay; a brain tool's call is dropped", async () => {
  // onToolCall has no display-only call: every client runs or refuses what it is shown
  // (the Apple app's talk.client.toolCall rejects web_search). A brain from before the
  // echo was removed still sends a tool_call for its own tools.
  const { ws, toolCalls } = await session();
  ws.reply({ type: "tool_call", call_id: "fc_1", name: "web_search", args: { query: "q" } });
  ws.reply({ type: "tool_call", call_id: "fc_2", name: "get_current_time", args: {} });
  ws.reply({ type: "tool_call", call_id: "fc_3", name: "", args: {} });
  ws.reply({ type: "tool_call", call_id: "fc_4", args: {} });
  assert.deepEqual(toolCalls, []);
  ws.reply({ type: "tool_call", call_id: "teaport-consult-x1", name: "openclaw_agent_consult", args: { question: "q" } });
  ws.reply({ type: "tool_call", call_id: "teaport-control-x1", name: "openclaw_agent_control", args: { text: "t", mode: "status" } });
  assert.deepEqual(toolCalls.map((c) => c.name), ["openclaw_agent_consult", "openclaw_agent_control"]);
});

test("a consult the brain gave up on is cancelled at the relay", async () => {
  const { bridge, ws, events } = await session();
  startConsult(ws, bridge);
  ws.reply({ type: "tool_cancel", call_id: "teaport-consult-a1" });
  assert.deepEqual(events, [{ direction: "server", type: "tool.call.cancelled", itemId: "teaport-consult-a1" }]);
  assert.equal((await ask(ws, "cancel that"))[0].claimed, false, "no consult open any more");
  // Only a consult the relay has: anything else is ignored.
  ws.reply({ type: "tool_cancel", call_id: "teaport-consult-gone" });
  ws.reply({ type: "tool_cancel" });
  assert.equal(events.length, 1);
});

// ── a consult's start (#540) ────────────────────────────────────────────────────
// The relay stores every final in the session the consult runs in, and the consult's run
// fails to start if that session changes before the run is admitted. So from the consult
// call on, the bridge holds the transcripts for the relay: until the consult has its
// result or is cancelled, or CONSULT_START_HOLD_MS have passed. Delayed, never dropped.

const HOLD = CONSULT_START_HOLD_MS;

// The brain's assistant caption, as CaptionTap sends it.
function voiced(ws, text, final, utterance = "u1") {
  ws.reply({ type: "transcript", role: "assistant", text, final, utterance });
}

test("the hold is short, so a spoken cancel waits little", () => {
  assert.ok(HOLD > 0 && HOLD <= 5000, `CONSULT_START_HOLD_MS ${HOLD}`);
});

test("finals said while a consult starts reach the relay in order once its start is over", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const { bridge, ws, transcripts, logs } = await session({ hold: HOLD });
  said(ws, "Look up the tide times in Brest.");
  startConsult(ws, bridge);
  ws.reply({ type: "transcript", role: "user", text: " And the", final: false });
  assert.deepEqual(transcripts.at(-1), ["user", "And the", false], "a partial before any final goes on: nothing stores it");
  const before = transcripts.length;
  ws.reply({ type: "transcript", role: "user", text: "And the weather.", final: true });
  voiced(ws, "Sure.", false);
  voiced(ws, "Sure.", true);
  ws.reply({ type: "transcript", role: "user", text: " Thanks", final: false });
  assert.equal(transcripts.length, before, "the final and all after it wait");
  // The consult comes back: its start is over, admitted or not.
  bridge.submitToolResult("teaport-consult-a1", { text: "High tide at 14:05." });
  assert.deepEqual(transcripts.slice(before), [
    ["user", "And the weather.", true],
    ["assistant", "Sure.", false],
    ["assistant", "Sure.", true],
    ["user", "Thanks", false],
  ]);
  assert.match(logs.join("\n"), /4 transcript event\(s\) held for a consult's start go to the relay \(result\)/);
  assert.doesNotMatch(logs.join("\n"), /weather|Thanks/, "no words in the log");
  // Over, nothing more is held.
  said(ws, "Great.");
  assert.deepEqual(transcripts.at(-1), ["user", "Great.", true]);
});

test("held finals go at the bound when the start says nothing", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const { bridge, ws, transcripts, logs } = await session({ hold: HOLD });
  startConsult(ws, bridge);
  said(ws, "Make it Saturday.");
  voiced(ws, "Okay.", true);
  t.mock.timers.tick(HOLD - 1);
  assert.deepEqual(transcripts, []);
  t.mock.timers.tick(1);
  assert.deepEqual(transcripts, [
    ["user", "Make it Saturday.", true],
    ["assistant", "Okay.", true],
  ]);
  assert.match(logs.join("\n"), /\(bound\)/);
});

test("a cancel said while a consult starts reaches the relay after the hold, and is claimed then", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const { bridge, ws, transcripts } = await session({ hold: HOLD });
  startConsult(ws, bridge);
  // The brain's question can come before its transcript, or after: both wait.
  assert.deepEqual(await ask(ws, "cancel that", "r1"), []);
  said(ws, "cancel that");
  t.mock.timers.tick(CONFIRM_MS + 100);
  await tick();
  assert.deepEqual(results(ws, "r1"), [], "not given up while the words have not reached the relay");
  assert.deepEqual(transcripts, []);
  t.mock.timers.tick(HOLD - CONFIRM_MS - 100);
  await tick();
  assert.deepEqual(transcripts, [["user", "cancel that", true]], "the relay reads the words");
  // The relay acts on them: claimed.
  bridge.submitToolResult("teaport-consult-a1", { status: "cancelled", message: "Cancelled the active OpenClaw run." });
  assert.deepEqual(results(ws, "r1"), [{ type: "run_control_result", id: "r1", claimed: true }]);
  assert.deepEqual(modes(ws, "r1"), ["cancel"], "the mode survives the hold");
});

test("a cancel asked about after its held final is judged when it goes", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const { bridge, ws } = await session({ hold: HOLD });
  startConsult(ws, bridge);
  said(ws, "never mind");
  assert.deepEqual(await ask(ws, "never mind", "r1"), []);
  t.mock.timers.tick(HOLD);
  await tick();
  assert.deepEqual(results(ws, "r1"), [], "the relay has the words now, and has not acted yet");
  bridge.sendUserMessage(STATUS);
  assert.deepEqual(results(ws, "r1"), [{ type: "run_control_result", id: "r1", claimed: true }]);
  // Words the relay leaves alone are the model's, CONFIRM_MS after they went, and the
  // brain hears the classifier called them control.
  startConsult(ws, bridge, "teaport-consult-a2");
  said(ws, "how's it going?");
  assert.deepEqual(await ask(ws, "how's it going?", "r2"), []);
  t.mock.timers.tick(HOLD);
  await tick();
  t.mock.timers.tick(CONFIRM_MS - 1);
  await tick();
  assert.deepEqual(results(ws, "r2"), []);
  t.mock.timers.tick(1);
  await tick();
  assert.deepEqual(results(ws, "r2"), [{ type: "run_control_result", id: "r2", claimed: false }]);
  assert.deepEqual(verdicts(ws, "r2"), [true]);
});

test("plain words said while a consult starts are answered at once, and said not to be control", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const { bridge, ws, transcripts } = await session({ hold: HOLD });
  startConsult(ws, bridge);
  said(ws, "Thanks.");
  assert.deepEqual(await ask(ws, "Thanks.", "r1"), [{ type: "run_control_result", id: "r1", claimed: false }]);
  assert.deepEqual(verdicts(ws, "r1"), [false]);
  // Asked before their transcript, the same.
  assert.deepEqual(await ask(ws, "What's the capital of Peru?", "r2"), [
    { type: "run_control_result", id: "r2", claimed: false },
  ]);
  assert.deepEqual(transcripts, [], "the words themselves still wait for the start");
});

test("without a classifier the brain is told the verdict is unknown", async () => {
  const { bridge, ws } = await session({ runControl: async () => ({}) });
  startConsult(ws, bridge);
  said(ws, "cancel that");
  assert.deepEqual(await ask(ws, "cancel that", "r1"), [{ type: "run_control_result", id: "r1", claimed: false }]);
  assert.deepEqual(verdicts(ws, "r1"), [undefined]);
  // A throwing one, too.
  const broken = await session({ runControl: async () => ({ isControl: () => { throw new Error("x"); } }) });
  startConsult(broken.ws, broken.bridge);
  assert.deepEqual(await ask(broken.ws, "cancel that", "r1"), [
    { type: "run_control_result", id: "r1", claimed: false },
  ]);
  assert.deepEqual(verdicts(broken.ws, "r1"), [undefined]);
});

test("a held question is judged on the relay's view, with its words in it", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const seen = [];
  const isEcho = ({ transcript, text }) => {
    seen.push({ text, log: transcript.map((f) => f.text) });
    return false;
  };
  const { bridge, ws } = await session({ hold: HOLD, runControl: async () => ({ isControl, isEcho }) });
  startConsult(ws, bridge);
  said(ws, "cancel that");
  await ask(ws, "cancel that", "r1");
  assert.deepEqual(seen, [], "not judged while held");
  t.mock.timers.tick(HOLD);
  assert.deepEqual(seen, [{ text: "cancel that", log: ["cancel that"] }]);
});

test("the hold is bounded from its first start, however many consults join it", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const { bridge, ws, transcripts } = await session({ hold: HOLD });
  startConsult(ws, bridge, "teaport-consult-a1");
  t.mock.timers.tick(HOLD - 1000);
  startConsult(ws, bridge, "teaport-consult-a2");
  said(ws, "One more thing.");
  // The first is answered: the second still starts, so the words wait...
  bridge.submitToolResult("teaport-consult-a1", { text: "Done." });
  assert.deepEqual(transcripts, [], "the second consult is still starting");
  // ...but only to the hold's own bound, not the second start's.
  t.mock.timers.tick(1000);
  assert.deepEqual(transcripts, [["user", "One more thing.", true]]);
  // The brain giving up on a starting consult (tool_cancel) ends its start too.
  startConsult(ws, bridge, "teaport-consult-a3");
  said(ws, "And another.");
  ws.reply({ type: "tool_cancel", call_id: "teaport-consult-a3" });
  assert.deepEqual(transcripts.at(-1), ["user", "And another.", true]);
});

test("a brain that does not wait past the hold gets nothing held", async () => {
  // An older brain gives up on a run-control answer after 2.5 s: holding control words
  // longer would have its model answer what the relay then acts on too.
  for (const helloMsg of [
    { type: "hello", features: { context: { max_chars: 2000 } } },
    { type: "hello", features: { context: { max_chars: 2000 }, run_control: { claim_wait_ms: 2500 } } },
    // Past the hold, but not by CONFIRM_MS: a held cancel could still be answered too late.
    { type: "hello", features: { context: { max_chars: 2000 }, run_control: { claim_wait_ms: HOLD + CONFIRM_MS - 1 } } },
  ]) {
    const { bridge, ws, transcripts } = await session({ hold: HOLD, helloMsg });
    startConsult(ws, bridge);
    said(ws, "cancel that");
    assert.deepEqual(transcripts, [["user", "cancel that", true]]);
    bridge.close();
  }
});

test("the brain closing the socket mid-start still sends what was held", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const { bridge, ws, transcripts } = await session({ hold: HOLD });
  startConsult(ws, bridge);
  said(ws, "Bye now.");
  ws.close();
  await tick();
  assert.deepEqual(transcripts, [["user", "Bye now.", true]]);
  t.mock.timers.tick(HOLD);
  assert.equal(transcripts.length, 1, "sent once");
  assert.equal(bridge.isConnected(), false);
});

test("a consult call after the session ended holds nothing", async () => {
  const { bridge, ws, transcripts } = await session({ hold: HOLD });
  bridge.close();
  ws.reply({ type: "tool_call", call_id: "teaport-consult-late", name: "openclaw_agent_consult", args: { question: "q" } });
  said(ws, "Late words.");
  assert.deepEqual(transcripts, [["user", "Late words.", true]]);
});

test("a session ending mid-start sends what was held before it closes the voice", async () => {
  const { bridge, ws, transcripts } = await session({ hold: HOLD });
  startConsult(ws, bridge);
  voiced(ws, "Checking", false);
  said(ws, "Bye.");
  voiced(ws, "Checking now", false);
  bridge.close();
  // The user's words cut the open bubble (TalkTranscriptAdapter), and the session's end
  // closes the next one, after everything held.
  assert.deepEqual(transcripts, [
    ["assistant", "Checking", false],
    ["assistant", "Checking", true],
    ["user", "Bye.", true],
    ["assistant", "now", false],
    ["assistant", "now", true],
  ]);
});

test("nothing is held without a relay consult: no relay, a control call, or no call", async () => {
  // No onToolCall: the room, the phone and Discord never reach this bridge, and a Talk
  // session without a relay sends the relay no consult.
  const provider = buildTeaportRealtimeProvider({ url: "ws://brain/talk", hostVersion: "2026.9.7" });
  const transcripts = [];
  const bridge = provider.createBridge({ providerConfig: {}, onTranscript: (...e) => transcripts.push(e) });
  await bridge.connect();
  const ws = FakeWebSocket.last;
  ws.reply({ type: "tool_call", call_id: "teaport-consult-n1", name: "openclaw_agent_consult", args: { question: "q" } });
  said(ws, "Hello there.");
  assert.deepEqual(transcripts, [["user", "Hello there.", true]]);
  bridge.close();

  const s = await session({ hold: HOLD });
  s.ws.reply({ type: "tool_call", call_id: "teaport-control-n2", name: "openclaw_agent_control", args: { text: "t", mode: "status" } });
  said(s.ws, "Still there?");
  assert.deepEqual(s.transcripts, [["user", "Still there?", true]]);
  s.bridge.close();
});

test("the hold starts for a brain that waits the hold plus CONFIRM_MS", async () => {
  const helloMsg = { type: "hello", features: { context: { max_chars: 2000 }, run_control: { claim_wait_ms: HOLD + CONFIRM_MS } } };
  const { bridge, ws, transcripts } = await session({ hold: HOLD, helloMsg });
  startConsult(ws, bridge);
  said(ws, "cancel that");
  assert.deepEqual(transcripts, []);
  bridge.close();
  assert.deepEqual(transcripts, [["user", "cancel that", true]]);
});

test("the answer names the control the words read as", async () => {
  const { bridge, ws } = await session();
  startConsult(ws, bridge);
  for (const [id, text, mode] of [
    ["r1", "how's it going?", "status"],
    ["r2", "actually make it Sunday", "steer"],
    ["r3", "cancel that", "cancel"],
    ["r4", "What's the weather?", undefined],
  ]) {
    said(ws, text);
    await ask(ws, text, id);
    bridge.sendUserMessage(STATUS);
    assert.deepEqual(modes(ws, id), [mode], text);
  }
  // A mode reader that throws, or says nothing: left out.
  for (const mode of [() => { throw new Error("x"); }, () => 7]) {
    const s2 = await session({ runControl: async () => ({ isControl, mode, isEcho: noEcho }) });
    startConsult(s2.ws, s2.bridge);
    said(s2.ws, "cancel that");
    await ask(s2.ws, "cancel that", "r1");
    s2.bridge.sendUserMessage(STATUS);
    assert.deepEqual(verdicts(s2.ws, "r1"), [true]);
    assert.deepEqual(modes(s2.ws, "r1"), [undefined]);
  }
});

test("nothing is held while the relay may wait on a spoken confirmation", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout", "Date"] });
  const { bridge, ws, transcripts } = await session({ hold: HOLD });
  // A consult comes back asking the caller to confirm a risky action.
  startConsult(ws, bridge, "teaport-consult-a1");
  bridge.submitToolResult("teaport-consult-a1", {
    text: "VOICE_CONFIRMATION_REQUIRED:c-123 Ask the user for explicit spoken confirmation.",
  });
  // Another consult meanwhile, a call carrying some other (older) confirmation, and the
  // confirming call: none holds, and only the matching id ends the window.
  startConsult(ws, bridge, "teaport-consult-a2");
  said(ws, "Yes, go ahead.");
  assert.deepEqual(transcripts.at(-1), ["user", "Yes, go ahead.", true]);
  ws.reply({ type: "tool_call", call_id: "teaport-consult-a2b", name: "openclaw_agent_consult", args: { question: "q", confirmationId: "c-old" } });
  startConsult(ws, bridge, "teaport-consult-a2c");
  said(ws, "Still waiting.");
  assert.deepEqual(transcripts.at(-1), ["user", "Still waiting.", true], "an old id does not end it");
  ws.reply({ type: "tool_call", call_id: "teaport-consult-a3", name: "openclaw_agent_consult", args: { question: "q", confirmationId: "c-123" } });
  said(ws, "Thanks.");
  assert.deepEqual(transcripts.at(-1), ["user", "Thanks.", true]);
  // The confirming call settled it: the next consult holds again.
  startConsult(ws, bridge, "teaport-consult-a4");
  said(ws, "One more.");
  assert.deepEqual(transcripts.at(-1), ["user", "Thanks.", true]);
  bridge.submitToolResult("teaport-consult-a4", { text: "ok" });
  assert.deepEqual(transcripts.at(-1), ["user", "One more.", true]);
  // A confirmation left unanswered stops holding only for the relay's 120 s.
  startConsult(ws, bridge, "teaport-consult-a5");
  bridge.submitToolResult("teaport-consult-a5", { text: "VOICE_CONFIRMATION_REQUIRED:c-9 Ask first." });
  startConsult(ws, bridge, "teaport-consult-a6");
  said(ws, "Hmm.");
  assert.deepEqual(transcripts.at(-1), ["user", "Hmm.", true]);
  bridge.submitToolResult("teaport-consult-a6", { text: "ok" });
  t.mock.timers.tick(120_000 - 1);
  startConsult(ws, bridge, "teaport-consult-a6b");
  said(ws, "Almost two minutes.");
  assert.deepEqual(transcripts.at(-1), ["user", "Almost two minutes.", true], "still open just before 120 s");
  bridge.submitToolResult("teaport-consult-a6b", { text: "ok" });
  t.mock.timers.tick(1);
  startConsult(ws, bridge, "teaport-consult-a7");
  said(ws, "Later words.");
  assert.deepEqual(transcripts.at(-1), ["user", "Almost two minutes.", true], "held again");
});

test("an earlier final with the same words does not answer for a held one", async (t) => {
  // "cancel that" said with no consult running (the brain asks nothing then), and said
  // again while a consult starts: the question is about the new, held words, and waits
  // for them.
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const { bridge, ws, transcripts } = await session({ hold: HOLD });
  said(ws, "cancel that");
  startConsult(ws, bridge);
  said(ws, "cancel that");
  assert.deepEqual(await ask(ws, "cancel that", "r1"), [], "not judged on the earlier words");
  t.mock.timers.tick(HOLD);
  await tick();
  assert.equal(transcripts.length, 2);
  assert.deepEqual(results(ws, "r1"), [], "judged now, waiting for the relay");
  bridge.sendUserMessage(STATUS);
  assert.deepEqual(results(ws, "r1"), [{ type: "run_control_result", id: "r1", claimed: true }]);
});

test("a call that carries a confirmation is never held, window or not", async () => {
  // The relay settles the confirmation on that very call, and waits for the caller's
  // words to do so; held, they would stall it.
  const { ws, transcripts } = await session({ hold: HOLD });
  ws.reply({ type: "tool_call", call_id: "teaport-consult-c1", name: "openclaw_agent_consult", args: { question: "q", confirmationId: "c-77" } });
  said(ws, "Yes.");
  assert.deepEqual(transcripts, [["user", "Yes.", true]]);
});

test("two control finals held through one start are each matched with their own words", async (t) => {
  // Released together, both are in before the first question is judged: the first is
  // matched with its own final, not the latest, and the second's act still claims it.
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const { bridge, ws } = await session({ hold: HOLD });
  startConsult(ws, bridge);
  said(ws, "actually make it Sunday");
  said(ws, "cancel that");
  // The brain asks about the second only once the first is answered.
  assert.deepEqual(await ask(ws, "actually make it Sunday", "r1"), []);
  t.mock.timers.tick(HOLD);
  await tick();
  bridge.sendUserMessage(STATUS); // the relay acts on the steer
  assert.deepEqual(results(ws, "r1"), [{ type: "run_control_result", id: "r1", claimed: true }]);
  bridge.sendUserMessage(STATUS); // and on the cancel, before its question comes
  assert.deepEqual(await ask(ws, "cancel that", "r2"), [{ type: "run_control_result", id: "r2", claimed: true }]);
  assert.deepEqual(modes(ws, "r2"), ["cancel"]);
});

test("the assistant's own echo is plain words for the brain", async () => {
  const isEcho = ({ text }) => text === "cancel that";
  const { bridge, ws } = await session({ runControl: async () => ({ isControl, mode: controlMode, isEcho }) });
  startConsult(ws, bridge);
  said(ws, "cancel that");
  assert.deepEqual(await ask(ws, "cancel that", "r1"), [{ type: "run_control_result", id: "r1", claimed: false }]);
  assert.deepEqual(verdicts(ws, "r1"), [false]);
  assert.deepEqual(modes(ws, "r1"), [undefined]);
});

test("an echo released after a failed start is still plain words", async (t) => {
  // The start fails while the words are held: they go with no consult running, and an
  // echoed "cancel that" must not read as the caller's cancel.
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const isEcho = ({ text }) => text === "cancel that";
  const { bridge, ws } = await session({ hold: HOLD, runControl: async () => ({ isControl, mode: controlMode, isEcho }) });
  startConsult(ws, bridge);
  said(ws, "cancel that");
  assert.deepEqual(await ask(ws, "cancel that", "r1"), []);
  bridge.submitToolResult("teaport-consult-a1", { error: "Persisted user turn changed before replay admission" });
  await tick();
  assert.deepEqual(results(ws, "r1"), [{ type: "run_control_result", id: "r1", claimed: false }]);
  assert.deepEqual(verdicts(ws, "r1"), [false]);
  assert.deepEqual(modes(ws, "r1"), [undefined]);
  // Not an echo: control words, said with no consult running, are still reported so.
  const plainEcho = await session({ hold: HOLD });
  startConsult(plainEcho.ws, plainEcho.bridge);
  said(plainEcho.ws, "cancel that");
  await ask(plainEcho.ws, "cancel that", "r1");
  plainEcho.bridge.submitToolResult("teaport-consult-a1", { error: "Persisted user turn changed before replay admission" });
  await tick();
  assert.deepEqual(results(plainEcho.ws, "r1"), [{ type: "run_control_result", id: "r1", claimed: false }]);
  assert.deepEqual(verdicts(plainEcho.ws, "r1"), [true]);
  assert.deepEqual(modes(plainEcho.ws, "r1"), ["cancel"]);
});

test("the same words held twice: the question asked after the release is claimed by the second final", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const { bridge, ws } = await session({ hold: HOLD });
  startConsult(ws, bridge);
  said(ws, "cancel that");
  said(ws, "cancel that");
  assert.deepEqual(await ask(ws, "cancel that", "r1"), []);
  t.mock.timers.tick(HOLD);
  await tick();
  bridge.sendUserMessage(STATUS);
  bridge.sendUserMessage(STATUS);
  assert.deepEqual(results(ws, "r1"), [{ type: "run_control_result", id: "r1", claimed: true }]);
  assert.deepEqual(await ask(ws, "cancel that", "r2"), [{ type: "run_control_result", id: "r2", claimed: true }]);
});
