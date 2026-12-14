// teaport realtime-voice provider for OpenClaw.
//
// Bridges OpenClaw's gateway-relay Talk path to an external Pipecat speech-to-speech
// server (brain/teaport_brain/gateway_server.py). OpenClaw drives this as a
// bridge-only provider: the gateway calls createBridge({...}) then connect(), pumps
// the user's PCM16/24k mic audio in via sendAudio(Buffer), and relays our
// onAudio / onClearAudio / onTranscript back to the Talk client. Pipecat owns the
// whole brain (STT + LLM + TTS) and the heard-grounded barge-in.
//
// Plain ESM, no build step. Uses Node's global WebSocket (Node >= 22) and Buffer.
//
// This module deliberately imports nothing from the OpenClaw SDK, so the bridge can
// be unit-tested standalone (see test/bridge_harness.mjs). index.js wires it to
// `definePluginEntry` / `api.registerRealtimeVoiceProvider`.

const PCM16_24K = { encoding: "pcm16", sampleRateHz: 24000, channels: 1 };

// TEAPORT_TRACE=1 enables verbose transcript-forwarding traces (debug aid; the
// traced text is user speech, so keep this off in normal operation).
const TRACE = /^(1|true)$/i.test(process.env.TEAPORT_TRACE || "");

// How long a context note waits for the brain's context_result. Notes go out only after
// the brain says "ready" (context.js), when its pipeline is running and it answers as
// soon as a note arrives, so running out means a brain too wedged to matter.
const CONTEXT_ACK_TIMEOUT_MS = 3000;

// The kind a host note (sendUserMessage) carries, for the brain's log.
const HOST_NOTE_KIND = "openclaw-voice";

// The caption protocol this plugin speaks, sent to the brain as ?captions=. From 2
// on, the brain sends every utterance's final and leaves it to the plugin to drop a
// repeat (TalkTranscriptAdapter). A brain that sees no flag keeps skipping the final
// that repeats a bubble while the user talks, which is what an older plugin needs.
const CAPTIONS_PROTOCOL = 2;

// The session_config protocol, sent to the brain as ?session_config=. With it on the URL
// the brain waits for the session_config frame (sessionConfigFrame) before it builds the
// session, and builds the session's prompt and consult tool from what OpenClaw composed
// for this voice surface. A brain that sees no flag never waits, and builds its own.
const SESSION_CONFIG_PROTOCOL = 1;

// The run-control protocol, sent to the brain as ?run_control=. With it the brain asks,
// for a final said while a consult runs, whether OpenClaw's spoken run control took it
// ({"type":"run_control"}), and holds that one turn for the answer (answerRunControl);
// and it offers its model openclaw_agent_control, whose calls this bridge hands the relay
// like the consult's. A brain that sees no flag never asks.
const RUN_CONTROL_PROTOCOL = 1;
// The relay feature, sent to the brain as ?features=relay when the host gave this session
// an onToolCall: this bridge hands openclaw_agent_consult calls to the relay, which runs
// and acks them. A brain session without it sends no consult call and waits for no ack
// (teaport#78).
const RELAY_FEATURE = "relay";
// OpenClaw's consult tool, whose calls the relay runs (and its run control acts on).
const CONSULT_TOOL_NAME = "openclaw_agent_consult";
// The brain's tool calls OpenClaw runs (brain: tools.HOST_RUN_TOOLS); the only ones
// handed to the relay's onToolCall.
const HOST_RUN_TOOL_NAMES = new Set([CONSULT_TOOL_NAME, "openclaw_agent_control"]);
// How long a claim waits for the relay to act on the words (answerRunControl): its reply
// (sendUserMessage) or a cancelled consult result. A status or a cancel takes the relay
// moments; past this the words are left to the brain's model.
export const CONFIRM_MS = 2000;
// The relay's echo filter, mirrored (answerRunControl): its lookback over the assistant's
// recent finals (RELAY_TRANSCRIPT_ECHO_LOOKBACK_MS, relay/state.ts, 2026.9.7) and how many
// finals its harness keeps (recordRealtimeVoiceTranscript's default).
export const ECHO_LOOKBACK_MS = 12_000;
const FINALS_KEPT = 40;
// How long the transcripts bound for the relay are held back once the brain sends a consult
// call (#540). The relay stores every final in the session the consult runs in, and the
// consult's run starts only if that session's transcript stays unchanged until the run is
// admitted ("Persisted user turn changed before replay admission", or the read fence's
// "Session transcript changed during context read"). Nothing tells the provider when the
// run is admitted: the relay acks the call (its working notice) before the Talk client
// has even asked for the run, and the run's start reaches only the client. So the hold
// lasts this long from its first consult call, or until every consult in it has its
// result or is cancelled, whichever comes first. Measured on the box (rc13), the start
// took 1.4 to 10.5 s, median 4.6 s: 5 s covers the median start, and a longer one is
// left to the brain's one retry (tools._consult_and_land). Kept short because the relay's
// spoken run control reads the same finals: a "cancel that" said in the start reaches it
// at most this much later. Only questions about words OpenClaw's classifier calls control
// wait with them; the brain's wait for a run-control answer (run_control.CLAIM_WAIT_S,
// announced as its hello's run_control.claim_wait_ms) must cover this plus CONFIRM_MS,
// and a brain that does not say so gets nothing held (_startHold).
export const CONSULT_START_HOLD_MS = 5000;
// OpenClaw's voice confirmation (2026.10.5, client-voice-confirmation): a consult's result
// that asks the caller to confirm a risky action carries this mark and its id, and the relay keeps
// the confirmation pending for up to this long.
const VOICE_CONFIRMATION_ID = /VOICE_CONFIRMATION_REQUIRED:([^\s"\\]+)/;
const CONFIRMATION_TTL_MS = 120_000;

/**
 * Append OpenClaw-selected TTS voice/language — and the gateway auth token — to the
 * brain's WS URL as query params, plus the caption, session_config and run_control
 * protocols, the relay feature (`relay`: the session can hand the relay tool calls) and
 * the client id. The Pipecat brain reads ?voice=&language=
 * &token=&captions=&session_config=&run_control=&features=&client= per session
 * (gateway_server.py). `client` names the Talk client (the device) across its own
 * reconnects: the brain's session arbiter lets a reconnect replace that client's own
 * session, and refuses every other client while a conversation is live. A Kokoro
 * voice's prefix implies its language, so voice alone usually suffices; language is
 * an optional phonemizer override. Voice and language come from
 * talk.realtime.providers.teaport.*; the token from the same config (brainToken) or the
 * TEAPORT_GATEWAY_TOKEN env (must match the brain's GATEWAY_TOKEN).
 */
export function withVoiceParams(url, cfg) {
  if (!url) return url;
  const q = [];
  if (cfg && cfg.voice) q.push("voice=" + encodeURIComponent(cfg.voice));
  if (cfg && cfg.language) q.push("language=" + encodeURIComponent(cfg.language));
  if (cfg && cfg.token) q.push("token=" + encodeURIComponent(cfg.token));
  if (cfg && cfg.client) q.push("client=" + encodeURIComponent(cfg.client));
  q.push(`captions=${CAPTIONS_PROTOCOL}`);
  q.push(`session_config=${SESSION_CONFIG_PROTOCOL}`);
  q.push(`run_control=${RUN_CONTROL_PROTOCOL}`);
  if (cfg && cfg.relay) q.push(`features=${RELAY_FEATURE}`);
  return url + (url.includes("?") ? "&" : "?") + q.join("&");
}

/**
 * The first frame on the brain's socket: what OpenClaw composed for this voice session
 * (RealtimeVoiceBridgeCreateRequest). `instructions` is the host's prompt for a provider
 * that consults through the transcript (OpenClaw's realtime defaults, the operator's
 * talk.realtime.instructions, the agent paragraph and the IDENTITY / USER / SOUL profile,
 * and any earlier conversation); `tools` is its tool list (openclaw_agent_consult and
 * openclaw_agent_control). Both go as OpenClaw sent them: the brain puts the instructions
 * at the head of its prompt and takes the consult tool's schema from the list.
 *
 * Sent always, empty or not, because the URL flag promises it: the brain waits for this
 * frame whenever it sees ?session_config=, so a frame left out when the host composed
 * nothing would cost every such session the brain's whole wait, and an empty frame says
 * at once that the host gave nothing.
 */
export function sessionConfigFrame(req) {
  return {
    type: "session_config",
    instructions: typeof req?.instructions === "string" ? req.instructions : "",
    tools: Array.isArray(req?.tools) ? req.tools : [],
  };
}

// ── How the Talk view merges transcripts ─────────────────────────────────────
// The brain sends the FULL text on every transcript event. OpenClaw's Control UI
// Talk view merges each event into the open entry for its role. In the 2026.7.2
// prereleases and from 2026.8.1 on, the two roles merge differently:
//   user       text that extends the entry REPLACES it; whitespace-leading text is
//              APPENDED (which is why every transcript is trimmed here).
//   assistant  a partial is APPENDED verbatim — a delta, like OpenAI Realtime's
//              output transcript deltas. Only a final replaces the bubble's text,
//              and only when it extends or resembles what the bubble shows.
// So full-text assistant partials stack ("I'mI'm runningI'm running smoothly,…").
// There is no 2026.7.2 stable release. 2026.7.1 and earlier, and the 2026.7.33–7.35
// maintenance releases, use the user rule for both roles and take full text. The
// assistantTranscripts setting picks the shape (see pickAssistantTranscripts).
//
// The view closes the open assistant bubble only when a user transcript starts a
// new user entry: the first words after the user's last final, or words that don't
// continue the open user entry once the voice has spoken since. Any other user text
// just updates its entry, and the assistant bubble stays open. The user rule is the
// same in every version above.
//
// A delta is only correct against the bubble the view has open, and a final only
// replaces a bubble whose text it extends. So TalkTranscriptAdapter opens and closes
// every assistant bubble itself and always knows what it holds. To do that it
// predicts the view's user rule (_startsUserEntry). When it can't tell, it predicts
// a new entry, and a wrong guess only splits a bubble in two; it never leaves a
// bubble open or repeats text.
//   * A user transcript that starts a user entry cuts the open bubble. The adapter
//     first sends a final of exactly its text. The view would close the bubble
//     anyway, but without a final; sending one saves what the bubble showed to the
//     session transcript and leaves no doubt the bubble is closed. (The relay also
//     compares user finals of 4+ words with recent assistant finals to drop echo, so
//     that shown text is now in the comparison too. It only gates voice control of a
//     running agent consult, and it helps catch real echo of the words cut into.)
//   * If the voice carries on after the cut, the next bubble starts where the cut
//     one ended, and the utterance's final carries only the text after the cut.
//   * A new utterance cuts the open bubble too, and so does the end of the voice:
//     a barge-in clear (the brain sends no final for a barged utterance) or the
//     session closing (which reaches the view only when the brain ended the session,
//     see _endTranscripts). Captions that still arrive for a barged utterance are
//     dropped.
//   * A final that is not a caption (a tool card, a debug chip) waits while a caption
//     bubble is open, and follows once that bubble is cut or its utterance ends. A
//     tool runs when the model writes the call, but captions follow the audio, so the
//     card would otherwise land mid-sentence ("Let" | card | "me check.").
// The brain tags its captions with their utterance (the TTS context id), which is
// how a carry-on is told apart from a new reply that begins with the same words.
// Untagged text (an older brain) only continues a bubble that is still open.
// Full mode cuts at user words and at the end of the voice the same way, with the
// bubble's whole text, and drops captions for a barged utterance. The rest is delta
// mode only: a carry-on after a cut shows the whole utterance again, as it always
// has, and new utterances and cards aren't cut apart.

const ASSISTANT_DELTAS_SINCE = [2026, 7, 2];

/**
 * Whether to send an OpenClaw host assistant transcript partials as deltas: 2026.7.2
 * or newer. The 2026.7.2 prereleases and 2026.8.1+ append partials. The 2026.7.33–7.35
 * maintenance releases don't, and get deltas anyway, which only delays a repeated
 * word until the final (the final renders the same either way, and after a cut
 * deltas read better there than full text). A version that says nothing counts as
 * current OpenClaw: a missing or unparsable one (a dev build, or a runtime that would
 * not say), and "0.0.0", which OpenClaw reports when it can't resolve its own
 * version. Full text stacks on a current view, while deltas still read correctly on
 * an older one, apart from that repeated word.
 */
export function appendsAssistantDeltas(version) {
  const m = /^v?(\d+)\.(\d+)\.(\d+)/.exec(String(version ?? "").trim());
  if (!m || Number(m[1]) === 0) return true;
  for (let i = 0; i < 3; i += 1) {
    const d = Number(m[i + 1]) - ASSISTANT_DELTAS_SINCE[i];
    if (d !== 0) return d > 0;
  }
  return true;
}

/**
 * How assistant partials reach the Talk view, from the assistantTranscripts setting
 * (talk.realtime.providers.teaport.assistantTranscripts). "delta" or "full" pins the
 * shape, for a client whose view is versioned apart from the gateway or a host the
 * version check gets wrong. "auto", the default, goes by the OpenClaw version, and
 * only then is readVersion() called.
 * Returns { deltas, reason }, the reason for the log.
 */
export function pickAssistantTranscripts(setting, readVersion = () => undefined) {
  const s = typeof setting === "string" ? setting.trim().toLowerCase() : setting;
  if (s === "delta" || s === "full") {
    return { deltas: s === "delta", reason: `assistantTranscripts="${s}"` };
  }
  let version;
  try {
    version = readVersion();
  } catch {
    version = undefined;
  }
  const auto =
    s === undefined || s === null || s === "auto"
      ? "auto"
      : `auto; ignored assistantTranscripts=${JSON.stringify(setting)}`;
  return {
    deltas: appendsAssistantDeltas(version),
    reason: `${auto}, OpenClaw ${version || "version unknown"}`,
  };
}

const SPACE = /\s/;

// The rest of `text` past `prefix`, or null when `text` does not start with it.
// Whitespace runs only have to line up, not match, so a sentence joined after a
// line break in one message and after a space in the next still continues.
function after(text, prefix) {
  if (text.startsWith(prefix)) return text.slice(prefix.length);
  let i = 0;
  let j = 0;
  while (j < prefix.length) {
    if (SPACE.test(prefix[j])) {
      if (i >= text.length || !SPACE.test(text[i])) return null;
      while (j < prefix.length && SPACE.test(prefix[j])) j += 1;
      while (i < text.length && SPACE.test(text[i])) i += 1;
    } else if (text[i] === prefix[j]) {
      i += 1;
      j += 1;
    } else {
      return null;
    }
  }
  return text.slice(i);
}

/**
 * Turns the brain's full-text transcripts into what the host's Talk view needs.
 * adapt() returns the [role, text, final] events to hand onTranscript, in order;
 * end() closes out the voice once it has stopped for good.
 */
export class TalkTranscriptAdapter {
  constructor({ assistantDeltas = true } = {}) {
    this._deltas = assistantDeltas;
    this._setUtterance(null);
    this._cards = []; // non-caption finals waiting for the open bubble to close
    this._dead = []; // utterances a barge-in ended: their late captions are dropped
    // The view's open user entry, null once a final closed it: the text it shows
    // (null when unsure) and whether it is still streaming, i.e. no assistant text
    // has reached the view since the entry last changed.
    this._user = null;
    // Full mode: the text of the open assistant bubble, and of the one the user's
    // words last closed.
    this._shown = "";
    this._cutText = "";
  }

  /** How many non-caption finals are held back right now (for the trace). */
  get held() {
    return this._cards.length;
  }

  adapt(role, text, final, utterance) {
    const full = typeof text === "string" ? text.trim() : "";
    // The view ignores empty text, so it changes nothing there.
    if (!full) return [[role, full, final]];
    if (role !== "assistant") {
      const starts = this._startsUserEntry(full);
      const out = starts ? this._cut() : [];
      // When the entry's text was unknown, a predicted new entry may really have
      // merged into the old one, so the text stays unknown.
      const known = !this._user || this._user.text !== null;
      this._user = final ? null : { text: starts ? (known ? full : null) : this._userText(full), streaming: true };
      return [...out, [role, full, final]];
    }
    const id = typeof utterance === "string" && utterance ? utterance : null;
    if (id && this._dead.includes(id)) return [];
    if (!this._deltas) return this._toView(this._adaptFull(full, final, id));
    if (final && !id && !this._continues(null, full)) {
      if (!this._open) return this._toView([[role, full, true]]);
      this._cards.push(full);
      return [];
    }
    const out = [];
    if (!this._continues(id, full)) {
      out.push(...this._closeBubble());
      this._setUtterance(id ?? "");
    }
    if (final) {
      // The final carries what is not in a closed bubble yet, and ends the utterance.
      const rest = this._pastCut(full).trim();
      this._setUtterance(null);
      if (rest) out.push([role, rest, true]);
      return this._toView([...out, ...this._release()]);
    }
    // Text sent can't be taken back; the brain only ever extends an utterance.
    const more = after(full, this._said);
    if (more === null) return this._toView(out);
    const add = this._open ? more : this._pastCut(full).trimStart(); // a new bubble: what follows the cut
    this._said = full;
    if (add) {
      this._open = true;
      out.push([role, add, false]);
    }
    return this._toView(out);
  }

  /**
   * The voice stopped and won't carry on: a barge-in clear, or the session ending.
   * Closes the open bubble and sends the cards held behind it.
   */
  end() {
    if (this._utt) {
      this._dead.push(this._utt);
      if (this._dead.length > 16) this._dead.shift();
    }
    const out = this._cut();
    this._setUtterance(null);
    return out;
  }

  // Full text, for a view that replaces a bubble whose text the new text extends.
  // Such a view closes the assistant bubble when the user's words start an entry
  // (_cut), and a final that only repeats what that bubble showed would open a
  // duplicate of it after the user's message, so that final is dropped.
  _adaptFull(full, final, id) {
    this._utt = final ? null : id;
    if (!final) {
      this._shown = full;
      this._cutText = "";
    } else {
      this._shown = "";
      if (full === this._cutText) {
        this._cutText = "";
        return [];
      }
    }
    return [["assistant", full, final]];
  }

  // Close the open assistant bubble with a final of exactly its text: before user
  // words that start a user entry (the view closes the bubble there anyway, without
  // a final), and when the voice ends.
  _cut() {
    if (this._deltas) return this._closeBubble();
    const out = this._shown ? [["assistant", this._shown, true]] : [];
    if (this._shown) this._cutText = this._shown;
    this._shown = "";
    return this._toView(out);
  }

  // Show a new utterance: its id, "" when untagged, or null for none.
  _setUtterance(id) {
    this._utt = id;
    this._said = ""; // all of its text sent to the view so far
    this._closed = ""; // the part of _said that is in closed bubbles
    this._open = false; // the view has a bubble open with the rest of _said
  }

  // The part of the utterance's text `full` that is not in a closed bubble yet.
  _pastCut(full) {
    return after(full, this._closed) ?? full;
  }

  _continues(id, full) {
    if (this._utt === null) return false;
    if (id || this._utt) return id === this._utt;
    // Untagged: after a cut, a carry-on can't be told from a new reply that starts
    // with the same words, so only the open bubble continues.
    return this._open && after(full, this._said) !== null;
  }

  // Whether this user text starts a new user entry in the view, which closes the
  // assistant bubble (OpenClaw's updateRealtimeTalkConversation). When the entry's
  // text is unknown, say yes: a needless cut only splits the bubble, while a missed
  // one would send deltas on into a bubble the view has closed. (The view also lets
  // a user final rewrite a closed entry within 1.5 s; the timing is out of reach
  // here, so that case is cut too.)
  _startsUserEntry(full) {
    const u = this._user;
    if (!u) return true;
    if (u.streaming) return false;
    if (u.text === null) return true;
    return !(full.startsWith(u.text) || u.text.endsWith(full));
  }

  // What the open user entry shows once this user text merges into it; null when
  // unsure (the view splices text that neither extends nor repeats the entry).
  _userText(full) {
    const t = this._user?.text;
    if (t == null) return null;
    if (full.startsWith(t)) return full;
    return t.endsWith(full) ? t : null;
  }

  // Assistant text reaching the view stops the open user entry's streaming.
  _toView(events) {
    if (this._user && events.some(([role, text]) => role === "assistant" && text)) {
      this._user.streaming = false;
    }
    return events;
  }

  // Cut the open bubble with a final of exactly its text, so the view keeps the text
  // and ends the bubble (what it showed becomes the utterance's closed part), then
  // send the cards that waited on it.
  _closeBubble() {
    const out = [];
    if (this._open) {
      this._open = false;
      out.push(["assistant", this._pastCut(this._said).trim(), true]);
      this._closed = this._said;
    }
    return this._toView([...out, ...this._release()]);
  }

  _release() {
    const cards = this._cards.map((t) => ["assistant", t, true]);
    this._cards = [];
    return cards;
  }
}

/**
 * The brain's /talk token for a session: talk.realtime.providers.teaport.apiKey, the
 * field OpenClaw resolves a SecretRef in before the plugin sees the config (its secret
 * targets include talk.realtime.providers.*.apiKey; the teaport installer writes a file
 * reference there), else the plain `token` of a hand-written config, else the plugin
 * default, else TEAPORT_GATEWAY_TOKEN. Only a string counts: a reference OpenClaw did not
 * resolve is an object, and never goes into the URL.
 */
export function brainToken(cfg, defaults = {}) {
  for (const v of [cfg?.apiKey, cfg?.token, defaults.token, process.env.TEAPORT_GATEWAY_TOKEN]) {
    if (typeof v === "string" && v !== "") return v;
  }
  return undefined;
}

/**
 * Build the RealtimeVoiceProviderPlugin object OpenClaw registers.
 * @param {{url?: string, voice?: string, language?: string, token?: string,
 *   assistantTranscripts?: string, hostVersion?: string | (() => string | undefined),
 *   log?: (msg: string) => void, sessions?: object, clientKey?: () => string | undefined}} defaults
 *   fallback config (mainly for tests); live config arrives per-session as
 *   req.providerConfig (talk.realtime.providers.teaport.*). hostVersion is the
 *   OpenClaw version, or a function that reads it (index.js reads api.runtime.version);
 *   it is read once, when a session first needs it. log reports how each session
 *   sends assistant captions. sessions is the TalkSessions registry (context.js)
 *   every bridge joins, so the context-note gateway methods can find it. clientKey names
 *   the Talk client a session is created for (index.js: its paired device), sent as
 *   ?client=; undefined sends none. runControl resolves to the SDK pieces the relay's
 *   spoken run control is mirrored with (index.js imports them, voice-context.js
 *   realtimeVoiceRunControl): {isControl, isEcho}, OpenClaw's
 *   shouldAutoControlRealtimeVoiceAgentText and isLikelyRealtimeVoiceAssistantEchoTranscript,
 *   either undefined on a host without it; it is first called when a session is made, to
 *   have them loaded before the first question.
 */
export function buildTeaportRealtimeProvider(defaults = {}) {
  let version = null; // { value } once read
  const readVersion = () => {
    if (version === null) {
      let value;
      try {
        value = typeof defaults.hostVersion === "function" ? defaults.hostVersion() : defaults.hostVersion;
      } catch {
        value = undefined; // pickAssistantTranscripts treats it as unknown
      }
      version = { value };
    }
    return version.value;
  };
  return {
    id: "teaport",
    label: "Teaport (on-device Pipecat)",
    capabilities: {
      transports: ["gateway-relay"],
      inputAudioFormats: [PCM16_24K],
      outputAudioFormats: [PCM16_24K],
      // The brain owns interruption: it stops for speech it actually heard (Pipecat's
      // VAD on the forwarded mic) and sends {"type":"clear"}. false keeps OpenClaw's own
      // barge-in out of it. On 2026.9.6 the Control UI then skips its loudness-based
      // barge-in (it reads this from talk.catalog) and the relay ignores barge-in
      // cancels. 2026.9.1 does neither; handleBargeIn below covers it.
      supportsBargeIn: false,
      // The brain calls OpenClaw's openclaw_agent_consult (its schema from req.tools) and
      // the relay runs it (see supportsToolResultContinuation in TeaportBridge). Declared,
      // talk.catalog lists teaport with the agent-consult brain; false listed it as
      // brains ["none"]. It also tells the relay's spoken run control (status / cancel on
      // the user's final transcripts) to act only while a consult is running, not when
      // none is (realtime-run-control.ts, allowIdle).
      supportsToolCalls: true,
      supportsBrowserSession: false,
    },
    isConfigured: ({ providerConfig }) =>
      Boolean((providerConfig && providerConfig.url) || defaults.url),
    createBridge: (req) => {
      const cfg = req.providerConfig || {};
      const base = cfg.url || defaults.url;
      // voice/language fall back to the plugin defaults if not set per-session.
      let client;
      try {
        client = defaults.clientKey?.();
      } catch {
        client = undefined; // no id: the brain never lets this session replace another
      }
      const url = withVoiceParams(base, {
        voice: cfg.voice || defaults.voice,
        language: cfg.language || defaults.language,
        token: brainToken(cfg, defaults),
        client,
        // Only a session whose tool calls reach the relay (the tool_call branch in
        // _onMessage needs onToolCall) says it has one. The brain also infers a relay from
        // run_control=1 until that compatibility shim (for plugins from before
        // features=relay) goes, so for now run_control still implies one.
        relay: typeof req.onToolCall === "function",
      });
      const { deltas, reason } = pickAssistantTranscripts(
        cfg.assistantTranscripts ?? defaults.assistantTranscripts,
        readVersion,
      );
      defaults.log?.(`teaport-realtime: assistant captions sent as ${deltas ? "deltas" : "full text"} (${reason})`);
      const runControl = memoRunControl(defaults.runControl);
      const bridge = new TeaportBridge(req, url, new TalkTranscriptAdapter({ assistantDeltas: deltas }), {
        log: defaults.log,
        runControl,
        consultStartHoldMs: defaults.consultStartHoldMs,
      });
      if (defaults.sessions) bridge._onEnd = defaults.sessions.add(bridge);
      return bridge;
    },
  };
}

/**
 * The run-control SDK pieces, loaded once: a function returning a promise of
 * {isControl, isEcho} (either may be undefined). Started here, at the session's creation,
 * so they have loaded by the first question, seconds later at the earliest (a consult has
 * to be running).
 */
function memoRunControl(load) {
  const none = Promise.resolve({});
  if (typeof load !== "function") return () => none;
  let loaded;
  try {
    loaded = Promise.resolve(load())
      .then((sdk) => (sdk && typeof sdk === "object" ? sdk : {}))
      .catch(() => ({}));
  } catch {
    loaded = none;
  }
  return () => loaded;
}

// RealtimeVoiceBridge implementation. createBridge() is synchronous and callbacks
// must not fire before it returns, so all WS work starts in connect().
class TeaportBridge {
  constructor(req, url, transcripts, { log, runControl, consultStartHoldMs } = {}) {
    this._req = req; // RealtimeVoiceBridgeCreateRequest (callbacks + providerConfig)
    this._log = log;
    // The consult starts the relay may still be admitting (CONSULT_START_HOLD_MS). While
    // any is, the transcript events from the first final on wait in _heldEvents, in order,
    // and the run-control questions about held control words wait in _heldAsks (_judge).
    this._holdMs = Number.isFinite(consultStartHoldMs) ? consultStartHoldMs : CONSULT_START_HOLD_MS;
    this._starting = new Set(); // the call ids
    this._holdTimer = null; // ends the hold CONSULT_START_HOLD_MS after its first start
    this._heldEvents = [];
    this._heldAsks = [];
    // Until when the relay may be waiting on a spoken voice confirmation (ms since the
    // epoch), and for which confirmation id: no hold then (_startHold).
    this._confirmingUntil = 0;
    this._confirmingId = null;
    // The run-control SDK pieces, as a promise (memoRunControl).
    this._runControl = runControl || (() => Promise.resolve({}));
    // The brain's consult calls the relay is running: call_id -> whether the relay has
    // acknowledged it (its working notice) and not answered it yet. The relay's run
    // control acts only while one is (answerRunControl). Only consults: a control call's
    // result is the control's, never a consult's answer.
    this._consults = new Map();
    // The relay's view of the transcript, mirrored for its echo filter: every final this
    // bridge forwarded ({at, role, text}, as its harness records them), and the last user
    // final with that log and whether a consult was running, as they stood then (the
    // moment the relay judged it).
    this._finals = [];
    this._heard = null;
    this._onHeard = null; // set while _releaseHeld sends what it held
    // The order things happened in, for claims (answerRunControl): a counter stamped on
    // each user final forwarded (_heard.seq), each act of the relay's run control
    // (_actedSeq) and each question that came before its transcript. Not a clock: an act
    // and the words can land in the same millisecond. And the claim waiting for an act:
    // {reply, since, timer}.
    this._seq = 0;
    this._actedSeq = 0;
    this._claim = null;
    // The newest user final an answered question has used up (answerRunControl): its
    // words, or the question's own place when it came before them. A later question is
    // matched only with a final newer than that.
    this._answeredSeq = 0;
    this._url = url; // ws://<pipecat-host>:7861/talk
    this._transcripts = transcripts; // one per session, like the Talk view's state
    this._ws = null;
    // "connecting" until the socket opens, then "open", then "ended" however the
    // session ended: close() from the relay, the brain closing the socket, or a failed
    // connect. Only the brain closing it is news to the relay (onClose).
    this._state = "connecting";
    this._errored = false; // the socket reported an error (the onClose reason)
    this._queue = []; // audio buffered until the socket opens (sendAudio races connect)
    // The brain delegates heavy requests by calling openclaw_agent_consult, which
    // reaches the relay as a tool call; the relay runs the agent turn IN-PROCESS and returns the result
    // via submitToolResult below. Declaring continuation support switches the
    // relay's consult machinery on (working responses + final tool_result).
    this.supportsToolResultContinuation = true;
    // Context notes (context.js): what the brain said it accepts in its hello, whether
    // it has said "ready", and the notes sent to it that it has not answered yet.
    this._brain = null;
    this._brainReady = false;
    this._openedAt = null; // Date.now() at the socket's open (the hello's deadline runs from it)
    this._helloAt = null; // Date.now() at the hello ("ready"'s deadline runs from it)
    this._contextSeq = 0;
    this._contextAcks = new Map();
    this._onEnd = null;
    // A response the brain framed itself is open (its "response" start marker), until its
    // done marker or the session's end.
    this._responseOpen = false;
  }

  /** The brain's hello features ({context: {...}}), or null before/without one. */
  brainFeatures() {
    return this._brain;
  }

  /** Whether the brain has said "ready": its pipeline runs and it takes notes now. */
  /** When the brain's hello arrived (ms since the epoch), or null before. */
  helloAt() {
    return this._helloAt;
  }

  brainReady() {
    return this._brainReady;
  }

  hasEnded() {
    return this._state === "ended";
  }

  /** When the socket to the brain opened (ms since the epoch), or null before. */
  openedAt() {
    return this._openedAt;
  }

  /**
   * Send a context note to the brain; resolves with its context_result
   * ({ok, status} or {ok: false, error, message, retry_after_ms?}). context.js sends
   * only after the brain's "ready", so the brain is up and answers at once.
   */
  sendContext({ text, respond, kind, host }) {
    if (!this._ws || this._state !== "open") {
      return Promise.reject(new Error("the voice session is not connected"));
    }
    this._contextSeq += 1;
    const id = `c${this._contextSeq}`;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this._contextAcks.delete(id);
        reject(new Error("the teaport brain did not answer the note (it may predate context notes)"));
      }, CONTEXT_ACK_TIMEOUT_MS);
      this._contextAcks.set(id, { resolve, reject, timer });
      try {
        const note = { type: "context", id, text, respond: Boolean(respond) };
        if (kind) note.kind = kind;
        // Only sendUserMessage marks a note as the host's; the teaport.talk.context
        // method (context.js) never passes `host`, so a client cannot pose as OpenClaw.
        if (host) note.source = "host";
        this._ws.send(JSON.stringify(note));
      } catch (err) {
        clearTimeout(timer);
        this._contextAcks.delete(id);
        reject(err instanceof Error ? err : new Error(String(err)));
      }
    });
  }

  /**
   * OpenClaw -> the voice model: a message the host wants answered aloud. OpenClaw's
   * relay calls it with its spoken run control's reply (realtime-run-control.ts: the
   * user's "how's it going?" or "cancel that" about a running consult, answered with an
   * "Internal OpenClaw voice control result ... Speak this exact OpenClaw status"
   * message), and requests a response turn for it first. It goes to the brain over the
   * context-note channel as a host note (source "host"), which the brain makes the
   * order its next reply answers (brain/teaport_brain/client_notes.py, HOST NOTES).
   * Fire and forget, like the relay's call: a brain that predates host notes, or one not
   * "ready" yet, cannot take it, and it is dropped with a log line.
   */
  sendUserMessage(text) {
    const message = typeof text === "string" ? text.trim() : "";
    if (!message) return;
    const features = this._brain;
    if (!this._brainReady || !features?.context || this._state !== "open") {
      this._log?.("teaport-realtime: an OpenClaw voice message was dropped: the brain cannot take notes now");
      return;
    }
    // The relay acted on spoken run control: a claim waiting on it is confirmed, and the
    // answer reaches the brain before this note does (the same socket, in order).
    this._relayActed();
    this.sendContext({ text: message, respond: true, kind: HOST_NOTE_KIND, host: true }).then(
      (ack) => {
        if (!ack || ack.ok !== true) {
          this._log?.(`teaport-realtime: the brain refused an OpenClaw voice message (${ack?.error ?? "no answer"})`);
        }
      },
      (err) => {
        if (this._state !== "ended") {
          this._log?.(`teaport-realtime: an OpenClaw voice message failed: ${err instanceof Error ? err.message : String(err)}`);
        }
      },
    );
  }

  // The session is over, however it ended: fail the notes still waiting on the brain
  // and leave the registry. Returns false if it had already ended.
  _end() {
    if (this._state === "ended") return false;
    this._state = "ended";
    for (const { reject, timer } of this._contextAcks.values()) {
      clearTimeout(timer);
      reject(new Error("the voice session closed"));
    }
    this._contextAcks.clear();
    this._consults.clear();
    clearTimeout(this._holdTimer);
    this._holdTimer = null;
    this._starting.clear();
    if (this._claim) clearTimeout(this._claim.timer);
    this._claim = null;
    if (this._onEnd) this._onEnd();
    return true;
  }

  // Relay -> brain: the results of the calls the relay or its Talk client ran -- a
  // consult's (and its working notices, willContinue=true), an openclaw_agent_control
  // call's -- each for its own call id. The brain resolves the call's pending future on
  // the final result (consult_bridge.py).
  submitToolResult(callId, result, options) {
    if (this._consults.has(callId)) {
      if (options && options.willContinue) {
        this._consults.set(callId, true);
      } else {
        this._consults.delete(callId);
        // Its run is past its start, admitted or not.
        this._startDone(callId);
        // A risky action that waits for the caller's spoken "yes" (OpenClaw's voice
        // confirmation): the relay keeps it pending for up to CONFIRMATION_TTL_MS, or
        // until a consult call carries its id. A spoken "no" also ends it at the relay,
        // which the plugin does not see: the window then stays open to its end, at most
        // 120 s of consults unheld, with the brain's retry as the backstop.
        const id = this._safely(() => VOICE_CONFIRMATION_ID.exec(JSON.stringify(result))?.[1]);
        if (id) {
          this._confirmingUntil = Date.now() + CONFIRMATION_TTL_MS;
          this._confirmingId = id;
        }
        // The relay's run control cancelled it (buildRealtimeVoiceAgentCancelProviderResult):
        // it acted. A control call's own result never counts; only a consult's.
        if (result && typeof result === "object" && result.status === "cancelled") this._relayActed();
      }
    }
    if (!this._ws || this._state !== "open") return;
    try {
      this._ws.send(JSON.stringify({
        type: "tool_result",
        call_id: callId,
        result: result === undefined ? null : result,
        will_continue: Boolean(options && options.willContinue),
      }));
    } catch (err) {
      if (this._req.onError) {
        this._req.onError(err instanceof Error ? err : new Error(String(err)));
      }
    }
  }

  connect() {
    return new Promise((resolve, reject) => {
      if (!this._url) {
        reject(new Error("teaport provider: missing providerConfig.url"));
        return;
      }
      let ws;
      try {
        ws = new WebSocket(this._url);
      } catch (err) {
        reject(err instanceof Error ? err : new Error(String(err)));
        return;
      }
      ws.binaryType = "arraybuffer";
      this._ws = ws;

      ws.addEventListener("open", () => {
        if (this._state !== "connecting") {
          // The bridge ended while connecting: nothing to start, and nothing failed.
          // Shut the socket, or the brain would hold a session (and the STT slot) for it.
          try {
            ws.close();
          } catch {
            /* ignore */
          }
          resolve();
          return;
        }
        this._state = "open";
        this._openedAt = Date.now();
        // The session_config frame first, before any audio: the brain reads it as the
        // socket's first frame and builds the session from it (sessionConfigFrame).
        try {
          this._ws.send(JSON.stringify(sessionConfigFrame(this._req)));
        } catch (err) {
          if (this._req.onError) this._req.onError(err instanceof Error ? err : new Error(String(err)));
        }
        for (const buf of this._queue) this._rawSend(buf);
        this._queue = [];
        if (this._req.onReady) this._req.onReady();
        resolve();
      });
      ws.addEventListener("message", (ev) => this._onMessage(ev.data));
      ws.addEventListener("error", (ev) => {
        this._errored = true;
        const detail = (ev && (ev.error?.message || ev.message)) || "unknown";
        const err = new Error(`teaport provider WS error: ${detail}`);
        // Pre-open: connect() rejection is the failure signal — end the bridge so
        // the WS's follow-up "close" event doesn't ALSO fire onClose for a session the
        // relay never saw succeed. Post-open: report.
        if (this._state !== "open") {
          this._end();
          reject(err);
          return;
        }
        if (this._req.onError) this._req.onError(err);
      });
      ws.addEventListener("close", () => {
        if (!this._end()) return; // close() or a failed connect ended it; the relay knows
        this._endTranscripts();
        if (this._req.onClose) this._req.onClose(this._errored ? "error" : "completed");
      });
    });
  }

  _onMessage(data) {
    if (typeof data === "string") {
      let msg;
      try {
        msg = JSON.parse(data);
      } catch {
        return;
      }
      if (msg.type === "clear") {
        if (this._req.onClearAudio) this._req.onClearAudio();
        // A barge-in: the brain drops the rest of the utterance and sends no final
        // for it, so close its bubble and let out the cards held behind it.
        this._forward(this._transcripts.end());
      } else if (msg.type === "hello") {
        // What this brain accepts beyond audio (context notes and their limits). It
        // comes as soon as the brain accepts the socket; "ready" follows once notes can
        // be sent.
        this._brain = msg.features && typeof msg.features === "object" ? msg.features : {};
        this._helloAt = Date.now();
      } else if (msg.type === "ready") {
        this._brainReady = true;
      } else if (msg.type === "response") {
        this._onResponseMarker(msg.state);
      } else if (msg.type === "run_control") {
        this._answerRunControl(msg);
      } else if (msg.type === "tool_cancel") {
        this._cancelToolCall(msg.call_id);
      } else if (msg.type === "context_result") {
        const pending = this._contextAcks.get(msg.id);
        if (pending) {
          clearTimeout(pending.timer);
          this._contextAcks.delete(msg.id);
          pending.resolve(msg);
        }
      } else if (msg.type === "transcript") {
        // The brain sends the FULL text every time; the adapter trims it and, in
        // delta mode, shapes the assistant bubbles (see TalkTranscriptAdapter): one
        // brain message can become several events, or none. Trimming matters for the
        // user role: the brain's Voxtral interims are a cumulative buffer of
        // SentencePiece deltas, so each begins with a leading space (" What",
        // " What is", ...), and the Talk reducer APPENDS whitespace-leading user text
        // instead of replacing the turn ("What What is What is the ..."). A user final
        // is always the complete text, so the turn still closes and the LLM responds;
        // an assistant final can hold just the text after a cut.
        const events = this._transcripts.adapt(msg.role, msg.text, Boolean(msg.final), msg.utterance);
        if (TRACE) {
          const text = typeof msg.text === "string" ? msg.text : "";
          console.log(
            `[DBLTRACE-plugin] in role=${msg.role} final=${Boolean(msg.final)} utt=${msg.utterance ?? "-"} ` +
              `text=${JSON.stringify(text.slice(-45))} -> ${events.length} event(s), ${this._transcripts.held} card(s) held`,
          );
        }
        this._forward(events);
      } else if (msg.type === "tool_call") {
        // OpenClaw's own two tools, which OpenClaw runs: the relay's onToolCall
        // shows the call to the Talk client, and the result comes back through
        // submitToolResult for the call_id it carries. "openclaw_agent_consult"
        // invokes the relay's agent-consult machinery (working responses + a final
        // result) — the brain's delegation path — and "openclaw_agent_control" is
        // run by the Talk client (the Control UI's handleToolCall ->
        // talk.session.steer), which submits its result the same way.
        // No other name goes: onToolCall has no display-only call (OpenClaw 2026.9.7
        // to main). The Control UI and Android answer one with an error result, the
        // Apple app sends it to talk.client.toolCall, which refuses it, and no
        // client draws a card. A tool the brain runs itself is shown by the
        // brain's own bubble, a transcript line. A brain from before that change
        // still sends a tool_call for its own tools; it is dropped here.
        if (
          this._req.onToolCall &&
          HOST_RUN_TOOL_NAMES.has(msg.name)
        ) {
          const callId = typeof msg.call_id === "string" && msg.call_id ? msg.call_id : undefined;
          if (msg.name === CONSULT_TOOL_NAME && callId) {
            this._consults.set(callId, false);
            // The call that carries the caller's confirmation settles it at the relay; only
            // the one pending (its id), not an older one.
            const confirming = typeof msg.args?.confirmationId === "string" && msg.args.confirmationId;
            if (!confirming) this._startHold(callId);
            else if (confirming === this._confirmingId) {
              this._confirmingUntil = 0;
              this._confirmingId = null;
            }
          }
          this._req.onToolCall({
            itemId: callId,
            callId,
            name: msg.name,
            args: msg.args && typeof msg.args === "object" ? msg.args : {},
          });
        }
      }
      return;
    }
    // binary: bot speech, PCM16/24k -> hand a Buffer to the relay
    if (this._req.onAudio) this._req.onAudio(Buffer.from(data));
  }

  // Brain -> plugin: was this final OpenClaw's? The brain asks for a final said while it
  // has a consult running and holds that turn for the answer (brain/teaport_brain/
  // run_control.py). OpenClaw's relay runs its spoken run control on every final user
  // transcript (runControl.handleSpoken) and acts -- cancel, status, steer, follow-up --
  // only while a consult it runs is in flight (supportsToolCalls is declared, so never
  // idle), only when its classifier calls the words control, and never on what it takes
  // for the assistant's own echo. "claimed" tells the brain the relay answers the words
  // itself (sendUserMessage), so the brain's model does not answer them too. It is said
  // only once the relay has acted, which no condition read here can promise: the relay
  // counts its run only after the Talk client's talk.client.toolCall and chat.send are
  // acknowledged and forgets it just before the result is submitted, so "a consult is open
  // and the classifier says control" also holds in moments when it acts on nothing. So:
  //   not control (no consult open when the relay read the words, the classifier says
  //     no, or the relay's echo filter drops them)    -> not claimed, at once
  //   control                                          -> claimed when the relay acts
  //     (its reply, or a consult's cancelled result: _relayActed), counted from when it
  //     read the words -- at once if it already has (a cancel has closed its consult by
  //     then); not claimed if it has not within CONFIRM_MS.
  // An act is never matched to the final it answers (a cancel can bring a reply, a
  // cancelled result, both or neither), so only words the relay itself took for control
  // are counted with one: an act on earlier words, landing after a plain question was
  // said, does not claim the question.
  // Always answered, false when unsure: the brain waits on it.
  _answerRunControl(msg) {
    const text = typeof msg.text === "string" ? msg.text.trim() : "";
    if (!text) {
      this._judge(msg, text, false, {});
      return;
    }
    // OpenClaw's classifier first: words it does not call control are answered at once,
    // whatever is held (_startHold). Its verdict goes to the brain with the answer
    // ("control"; left out when there is no classifier to ask), and for control words
    // which control they read as ("mode", classifyRealtimeVoiceAgentControlText: cancel,
    // steer, status, followup; left out when it cannot say). The brain keeps both for a
    // consult whose start failed (tools._consult_and_land, #540): a cancel or a steer
    // stops its retry, a status question or a follow-up does not.
    this._runControl().then(
      (sdk) => {
        const control =
          typeof sdk.isControl === "function"
            ? this._classify(() => sdk.isControl(text) === true)
            : undefined;
        const mode =
          control === true && typeof sdk.mode === "function"
            ? this._classify(() => {
                const m = sdk.mode(text);
                return typeof m === "string" && m ? m : undefined;
              })
            : undefined;
        this._judge(msg, text, control, sdk, mode);
      },
      () => this._judge(msg, text, undefined, {}),
    );
  }

  // The classifier's verdict: true or false, undefined when it throws.
  _classify(fn) {
    try {
      return fn();
    } catch {
      return undefined;
    }
  }

  // The rest of _answerRunControl, with the classifier's verdict `control`, its `mode`
  // and the SDK pieces `sdk` ({isEcho}). Synchronous, so a question judged as held words go out
  // (_releaseHeld) is judged on the relay's view of them, right after they went.
  _judge(msg, text, control, sdk, mode, held = null) {
    const id = msg.id;
    // The final the relay judged, when it has reached it (the two can cross): its echo
    // check and its act are counted from then. Only one newer than what the last answered
    // question used up: a "cancel that" said again, asked about before its own transcript
    // is in, would otherwise be matched with the first one's and confirmed by the act on
    // it.
    // A question held with its words (_releaseHeld) is matched with the very final it was
    // held with (`held`): two control finals released together are both in before the
    // first is judged, and the latest would be the wrong one.
    const fresh = this._heard && this._heard.seq > this._answeredSeq ? this._heard : null;
    const heard = held ?? (fresh?.text === text ? fresh : null);
    // Control words while a consult starts (_startHold), held for it or not come yet (they
    // will be held): the relay has not read them. The question waits for them to go and
    // is judged then, on the relay's view as it reads them (_releaseHeld).
    if (
      control === true &&
      this._starting.size &&
      (!heard || this._heldEvents.some(([role, said, final]) => final && role === "user" && said === text))
    ) {
      this._heldAsks.push({ msg, text, control, sdk, mode });
      return;
    }
    let since = heard ? heard.seq : 0;
    const reply = (claimed) => {
      // Answered: the words it asked about are used up -- its final, or, asked ahead of
      // it, the one with its words that came in while it waited.
      const late = !heard && this._heard?.text === text ? this._heard.seq : 0;
      this._answeredSeq = Math.max(this._answeredSeq, since, late);
      if (!this._ws || this._state !== "open") return;
      try {
        this._ws.send(JSON.stringify({ type: "run_control_result", id, claimed, control, mode }));
      } catch {
        /* the brain stops waiting on its own */
      }
    };
    // Whether a consult was open when the relay read the words: as their final came in,
    // or, asked ahead of it, as the question arrives (the transcript reaches the relay
    // within moments). Not now: a cancel closes the very consult it acted on, often
    // before the question gets here.
    const running = heard ? heard.running : this._consultRunning();
    if (!text || control !== true) {
      reply(false);
      return;
    }
    // The relay's echo filter (isLikelyAssistantEchoTranscript, relay/session-create.ts):
    // a final that overlaps the assistant's own recent speech is dropped before its run
    // control sees it. Judged on the log as the relay had it then.
    const { isEcho } = sdk;
    const echo = this._safely(
      () =>
        typeof isEcho === "function" &&
        isEcho({
          transcript: heard ? heard.log : this._finals,
          text,
          lookbackMs: ECHO_LOOKBACK_MS,
          nowMs: heard ? heard.atMs : Date.now(),
        }) === true,
    );
    if (echo) {
      // The assistant's own words, not the caller's: plain for the brain (ControlWords),
      // whether or not a consult was open -- words released after a failed start are
      // judged with none.
      control = false;
      mode = undefined;
      reply(false);
      return;
    }
    if (!running) {
      reply(false);
      return;
    }
    if (!heard) since = ++this._seq;
    this._awaitRelay(reply, since);
  }

  // A consult the relay acknowledged and has not answered yet: its run control acts.
  _consultRunning() {
    return [...this._consults.values()].some(Boolean);
  }

  // The result of an SDK call, false when it throws.
  _safely(fn) {
    try {
      return fn();
    } catch {
      return false;
    }
  }

  // Claimed once the relay acts on the words (after `since`, when it read them), not
  // claimed if it has not within CONFIRM_MS. One claim waits at a time: the brain asks
  // about the next final only once this one is answered (run_control.py); a claim still
  // waiting is answered "no" first, should one ever overlap.
  _awaitRelay(reply, since) {
    if (this._state !== "open") return;
    if (this._actedSeq > since) {
      reply(true);
      return;
    }
    this._settleClaim(false);
    const claim = { reply, since, timer: null };
    claim.timer = setTimeout(() => {
      if (this._claim !== claim) return;
      this._claim = null;
      this._log?.(`teaport-realtime: OpenClaw's run control did not act within ${CONFIRM_MS} ms; the words are the brain's`);
      reply(false);
    }, CONFIRM_MS);
    this._claim = claim;
  }

  _settleClaim(claimed) {
    const claim = this._claim;
    if (!claim) return;
    this._claim = null;
    clearTimeout(claim.timer);
    claim.reply(claimed);
  }

  // The relay acted on spoken run control (its reply, or a consult's cancelled result).
  _relayActed() {
    this._actedSeq = ++this._seq;
    this._settleClaim(true);
  }

  // Brain -> plugin: the brain stopped waiting on a consult the relay acknowledged
  // (brain/teaport_brain/tools.py, _cancel_at_relay). The relay is told the provider
  // cancelled the call (tool.call.cancelled, itemId = the call id handed to onToolCall),
  // which aborts the run the consult started and tells the Talk client; the relay's run
  // control then has no run left to act on, as the brain's has none.
  _cancelToolCall(callId) {
    if (typeof callId !== "string" || !this._consults.has(callId)) return;
    this._consults.delete(callId);
    this._req.onEvent?.({ direction: "server", type: "tool.call.cancelled", itemId: callId });
    this._startDone(callId);
  }

  // The brain frames an utterance that may come before the relay has any turn to hang it
  // on: the busy line to a client it refuses (gateway_server._refuse), which it says at
  // once, before any mic audio has reached the relay. OpenClaw's relay (2026.9.x,
  // TalkRealtimeRelayOutputOwnership) attributes assistant output to the active turn,
  // which it opens on the first mic chunk, and fails the whole session ("Realtime provider
  // output has no live response owner") on output with none. response.created gives the
  // utterance a turn of its own; it carries no responseId, so the relay stays in its
  // turn-bound mode (#75). Only while no response of ours is open: the relay fails on a
  // second created while one is owned. done ends it with onResponseDone, which is what
  // releases ownership (a response.done event alone does not).
  _onResponseMarker(state) {
    if (state === "start" && !this._responseOpen) {
      this._responseOpen = true;
      this._req.onEvent?.({ direction: "server", type: "response.created" });
    } else if (state === "done" && this._responseOpen) {
      this._responseOpen = false;
      this._req.onResponseDone?.({ status: "completed" });
    }
  }

  // While a consult starts (_startHold), the first final and everything after it wait, so
  // the view and the relay get every event in its order, only later. Partials before the
  // first final go on: the relay stores only finals.
  _forward(events) {
    if (!this._req.onTranscript) return;
    for (const event of events) {
      if (this._starting.size && (event[2] || this._heldEvents.length)) this._heldEvents.push(event);
      else this._emit([event]);
    }
  }

  // A consult's start may still be in admission: hold the transcripts for it. One bound
  // for the whole hold, from its first start: a consult called while others start joins
  // their hold and does not lengthen it, so nothing held waits past CONSULT_START_HOLD_MS
  // and the brain's wait for an answer (claim_wait_ms) covers every question held. Only
  // for a brain that says it waits that long (its hello's run_control.claim_wait_ms): an
  // older one gives up on a held question first, and its model answers words the relay
  // then acts on too.
  //
  // Nor while a voice confirmation may be pending at the relay (_confirmingUntil, or a
  // call that carries one): a consult started then waits in the relay for the caller's
  // current words to be stored (its confirmation readiness), and held, they would stall
  // that start for the whole hold. Those starts go unheld, as before #540; the brain's
  // retry still covers a race.
  _startHold(callId) {
    if (this._holdMs <= 0 || this._state !== "open") return;
    if (Date.now() < this._confirmingUntil) return;
    const wait = this._brain?.run_control?.claim_wait_ms;
    if (!(Number(wait) >= this._holdMs + CONFIRM_MS)) return;
    this._starting.add(callId);
    if (!this._holdTimer) this._holdTimer = setTimeout(() => this._releaseHeld("bound"), this._holdMs);
  }

  // The consult's start is over: the held events go once no start is left.
  _startDone(callId) {
    if (!this._starting.delete(callId) || this._starting.size) return;
    this._releaseHeld("result");
  }

  // Everything held goes, in order, then the questions about it are judged on the
  // relay's view as it now stands (_judge). `why`: for the log. Two costs, both bounded by
  // the hold: the Talk view gets the held bubbles in one burst, and a final judged now
  // has had up to CONSULT_START_HOLD_MS of the relay's 12 s echo lookback taken before
  // it was read -- the same as the relay itself, which reads it only now, so the mirror
  // stays true.
  _releaseHeld(why = "end") {
    clearTimeout(this._holdTimer);
    this._holdTimer = null;
    this._starting.clear();
    const events = this._heldEvents;
    const asks = this._heldAsks;
    this._heldEvents = [];
    this._heldAsks = [];
    if (events.length && why !== "end") {
      this._log?.(`teaport-realtime: ${events.length} transcript event(s) held for a consult's start go to the relay (${why})`);
    }
    // Each released user final, as the relay now has it (_recordFinal), for the question
    // held with it.
    const released = [];
    this._onHeard = (h) => released.push(h);
    try {
      this._emit(events);
    } finally {
      this._onHeard = null;
    }
    // The brain asks about one final at a time (run_control.py), so at most one question
    // is held, and it is about the first released final with its words. Two are never
    // held at once: the brain waits CLAIM_WAIT_S (7.5 s) for an answer, longer than the
    // hold plus CONFIRM_MS, before it asks the next. Splicing out the matched final is a
    // guard, so that each held question would use up its own.
    for (const { msg, text, control, sdk, mode } of asks) {
      const i = released.findIndex((h) => h.text === text);
      this._judge(msg, text, control, sdk, mode, i >= 0 ? released.splice(i, 1)[0] : null);
    }
  }

  _emit(events) {
    for (const [role, text, final] of events) {
      if (TRACE) {
        console.log(`[DBLTRACE-plugin] forward role=${role} final=${final} text=${JSON.stringify(text.slice(0, 45))}`);
      }
      if (final) this._recordFinal(role, text);
      this._req.onTranscript(role, text, final);
    }
  }

  // The relay's harness records every final the bridge emits (recordRealtimeVoiceTranscript,
  // the last 40) and its echo filter reads that; kept the same here, and the user final
  // with it as the relay will judge it (answerRunControl).
  _recordFinal(role, text) {
    this._finals.push({ at: new Date().toISOString(), role, text });
    if (this._finals.length > FINALS_KEPT) this._finals.splice(0, this._finals.length - FINALS_KEPT);
    const said = typeof text === "string" ? text.trim() : "";
    if (role === "user" && said) {
      this._heard = {
        text: said,
        atMs: Date.now(),
        seq: ++this._seq,
        log: this._finals.slice(),
        running: this._consultRunning(),
      };
      this._onHeard?.(this._heard);
    }
  }

  // The session is ending: close the open bubble and send the held cards. They reach
  // the view and the session transcript only when the brain ended the session (the
  // WS close event). When OpenClaw ends it (the user stops Talk, the client goes
  // away, the session expires), OpenClaw 2026.9.1's relay drops the session before
  // it calls close(), and ignores these without an error; the plugin can't help that.
  _endTranscripts() {
    try {
      this._releaseHeld();
      this._forward(this._transcripts.end());
    } catch {
      /* the relay may already be tearing the session down */
    }
  }

  sendAudio(audio) {
    // audio: Buffer of PCM16/24k from the relay. Queue until the socket is open.
    if (this._state === "open") this._rawSend(audio);
    else if (this._state === "connecting") this._queue.push(audio);
  }

  _rawSend(audio) {
    try {
      this._ws.send(audio); // Buffer is a Uint8Array view; sent as a binary frame
    } catch (err) {
      if (this._req.onError) {
        this._req.onError(err instanceof Error ? err : new Error(String(err)));
      }
    }
  }

  setMediaTimestamp(_ts) {
    // Echo / barge-in timing is owned by Pipecat's VAD on the forwarded mic audio.
  }

  handleBargeIn(options) {
    // Pipecat's VAD detects barge-in from the forwarded audio and sends us back a
    // {"type":"clear"}; we still forward an explicit hint when the relay asks.
    if (this._state === "open") {
      try {
        this._ws.send(JSON.stringify({ type: "barge_in" }));
      } catch {
        /* best effort */
      }
    }
    // OpenClaw 2026.9.1's Control UI cancels the output whenever its microphone is loud
    // while the voice plays (talk.session.cancelOutput), the voice's own echo included.
    // The relay then waits 1 s for the provider to confirm the cancelled response and
    // closes the whole session if none comes. The brain keeps talking unless it heard
    // the user (it ignores barge_in), so confirm at once: the session survives, and
    // the voice carries on after the audio the browser dropped. Not for a forced
    // consult's flush (force: true): nothing is being cancelled there, and a
    // cancellation would end the live talk turn.
    if (!options?.force && this._req.onEvent) {
      this._req.onEvent({ direction: "server", type: "response.cancelled" });
    }
  }

  acknowledgeMark() {
    // The relay uses markStrategy "ack-immediately"; nothing to track here.
  }

  close() {
    // Only a session that has not ended yet has a bubble to close and a socket to shut.
    const live = this._state !== "ended";
    if (live) this._endTranscripts();
    this._end();
    if (live && this._ws) {
      try {
        this._ws.send(JSON.stringify({ type: "close" }));
      } catch {
        /* socket may already be gone */
      }
      try {
        this._ws.close();
      } catch {
        /* ignore */
      }
    }
  }

  isConnected() {
    return this._state === "open";
  }
}
