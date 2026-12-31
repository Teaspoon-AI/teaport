// teaport download gate — the Cloudflare Worker in front of the engine's files.
//
// get.teaspoon.tech is the public R2 bucket teaport-get. The engine program, its G2P
// dictionary and POS model, and the two models are not in it: they live in the private
// bucket teaport-engine-dist (no r2.dev URL, no custom domain) under the same keys
// (dl/engine/..., dl/models/...), and only this Worker reads them. A file downloads only
// with a token, and a token is issued only for an acceptance of the Teaport Engine License
// recorded here, in D1, or for a maker acceptance: the factory's, for a box Teaspoon AI is
// installing before it ships (POST /api/factory). The license text, the manifests, the third-party notices and the
// brain package stay public in teaport-get.
//
//   POST /api/accept   {channel, eula_version, eula_sha256, email, use, license_id,
//                       device_id, method, installer, owner_use, request_id,
//                       terms_version, terms_sha256, organization, signer_name, signer_role}
//                      -> {acceptance_id, token, expires_at}. The license version and
//                      sha256 must be the current ones: the channel's manifest's
//                      engine.eula, read from teaport-get. The acceptance is recorded with
//                      the installer's revision and the request's IP address, country and
//                      user agent. A box's setup (owner_use) may also send the Commercial
//                      License Terms it showed, which must be the manifest's engine.terms
//                      (409 terms_changed otherwise), and, for a business owner, the
//                      company and the name and role of the person accepting (all three).
//   POST /api/token    {acceptance_id} -> {token, expires_at}: a later run on the same box
//                      (a repair, `teaport update`) gets a new token from its receipt.
//                      409 eula_changed when the license changed since: the installer asks
//                      for acceptance again. A maker acceptance's id gets one whatever the
//                      current license, until it is MAKER_MAX_DAYS old (409 maker_expired
//                      after: the box's owner accepts).
//   POST /api/factory  Authorization: Bearer <FACTORY_TOKEN>, {device_id, installer}
//                      -> {acceptance_id, expires_at}: the factory station's, as it
//                      provisions a box (teaport#464). Teaspoon AI installs its own software
//                      on its own hardware, so this is no one's acceptance of the license:
//                      the box's owner is to accept it at setup (teaport#465). The box's
//                      agent writes the id into its receipt, and install.sh's first-boot run
//                      gets tokens with it. One row each time (a box provisioned again gets
//                      a new one); at most FACTORY_DAILY_MAX boxes, and MAKER_PER_BOX_DAY
//                      records a box, in any 24 hours.
//   POST /api/license  {acceptance_id, device} | {maker_id, device} | {license_id, device}
//                      -> license.json, {payload, signature}: an engine license key
//                      (teaport#474), bound to the box's tpdev2 device id (`voxtral
//                      --device-id`), signed as an SSH signature with LICENSE_SIGNING_KEY
//                      (src/sshsig.js). With the acceptance id from the box's receipt, a
//                      personal key for a year, on at most PERSONAL_DEVICES devices per
//                      email address (a licensed acceptance's key comes with its license,
//                      by hand). With a maker acceptance's id (a factory install, while it
//                      gets tokens), the box's appliance key, which never expires: one per
//                      maker acceptance, for one device (a box provisioned again keeps its
//                      key: it moves to the new maker acceptance). With a license id, a
//                      renewal: a personal key gets another year while its acceptance is of
//                      the current license (409 eula_changed after a change), an appliance
//                      key is signed again under the current key. A device with any revoked
//                      key gets none. Only ids are sent: never audio or transcripts.
//                      An appliance key's first issue, and its move to a box's newer maker
//                      acceptance, also answer link_secret beside the document (top level:
//                      {payload, signature, link_secret}), 32 random bytes, base64url,
//                      which only this answer ever holds: the Worker keeps their SHA-256
//                      (migrations/0005), and a move replaces it. install.sh writes it to
//                      /etc/teaport/license-link.secret and the document alone to
//                      license.json. Asked again for the same record, or renewed: no
//                      secret (see applianceLicense).
//   POST /api/license/link  {acceptance_id, license_id, device, link_secret} -> {license_id,
//                      linked, changed, link_secret?}: the box's owner's acceptance, made at
//                      setup (teaport#465), recorded against its appliance key. The secret
//                      proves the request is the box's: license.json, which the box's agent
//                      can read, holds none. A later link with another acceptance moves it (a
//                      resale); the same one again changes no link. A move of the key to a
//                      newer maker record (the box provisioned again) unlinks it.
//                      Every link rotates the secret, so a copy of it (a previous owner had
//                      root on the box) stops working: the answer carries a new link_secret,
//                      the presented one stays valid as link_secret_prev_hash until the box
//                      shows the new one (its next link, which it sends at once: a confirm,
//                      answered with no new secret), so a box that failed to write the new
//                      one is not locked out (it asks again with the old one: another new
//                      one), for at most PREV_SECS (24 h, link_secret_prev_expires): a handover
//                      never confirmed lets the old one go then. Whoever links first wins: a
//                      copy of the secret (someone who had root on the box) can take the link,
//                      and the real box then gets 403; support gives its verified owner a
//                      one-time recovery code (set by hand as the current hash, with
//                      link_recovery_expires), which links once, before it runs out, and
//                      rotates the secret again (kept as the previous, like any secret, until
//                      the confirm or PREV_SECS, so a lost answer can be asked again).
//   GET|HEAD /dl/engine/*, /dl/models/*   Authorization: Bearer <token>. Streams the file
//                      from teaport-engine-dist, with byte ranges (curl -C - resumes the
//                      multi-GB models), and logs the download against the acceptance.
//
// GATE (a wrangler.toml var): "enforce" refuses a download without a token. "open" served
// the switchover, and is the way back if enforcing breaks installs: a request with no
// Authorization header is served too (logged as acceptance "open", with x-teaport-gate:
// open), so an installer that does not accept through here still downloads; a token that is
// sent is still checked. Anything else, or unset, enforces.
//
// Retention (the daily cron, scheduled()): acceptances, maker acceptances and downloads
// older than RETENTION_DAYS are deleted; unset or 0 keeps them. What is kept and why:
// docs/engine-license-data.md.
//
// The token: "v1.<payload>.<HMAC-SHA256>", base64url, signed with TOKEN_KEY (a Worker
// secret). It carries the acceptance, its license version and sha256 and channel, and an
// expiry (TOKEN_TTL_SECS). Each download also checks the acceptance is not revoked and the
// license version and sha256 are still the current ones (a token without the sha256 is
// refused). CHECK_TOKEN (a Worker secret, optional) is
// the publish workflow's: manifest/check.py downloads every gated file with it to compare
// its sha256; its downloads are logged as acceptance "ci". FACTORY_TOKEN (a Worker secret,
// optional; unset, /api/factory refuses everything) is the factory station's, and only
// /api/factory takes it: it downloads nothing itself and gets no token, only maker
// acceptances, each for one box. It lives on the station and in the product owner's
// password manager, never in git, R2, a GitHub secret or a box (packaging/RELEASING.md,
// "Worker secrets").
//
// LICENSE_SIGNING_KEY (a Worker secret, optional; unset, /api/license signs nothing) is the
// online license key, prod-online-2026-12: a PKCS#8 PEM. It signs only as the key that
// LICENSE_PUBKEY (a var: its OpenSSH public line, labelled LICENSE_KID) names, so a Worker
// deployed before the key exists, or with the wrong one, answers 503 and records nothing.
//
// Bindings (wrangler.toml): DIST (teaport-engine-dist), PUBLIC (teaport-get, read for the
// manifests), DB (D1, schema in migrations/), ACCEPT_LIMIT (rate limit per IP on /api/*,
// optional). Tests: node --test worker/test/*.test.mjs (from the repo root; no dependencies).

import { b64, jcs, resetSigners, signer } from "./sshsig.js";

export const TOKEN_TTL_SECS = 24 * 3600;
const MANIFEST_TTL_MS = 60 * 1000;
const CHANNELS = new Set(["stable", "beta"]);
const GATED = /^\/dl\/(engine|models)\/[A-Za-z0-9._\-/]+$/;
const MAX_BODY = 4096;
const INSTALLER = /^[A-Za-z0-9._:+-]{1,64}$/;
const DEVICE = /^[0-9a-f]{16,128}$/;
// A maker acceptance's id: "maker-" and the 24 characters of randomId(). An acceptance's id
// is those 24 characters alone, so the two never meet.
const MAKER_ID = /^maker-[A-Za-z0-9_-]{24}$/;
// A sender's own id for an acceptance (POST /api/accept's request_id): 16 random bytes or more.
const REQUEST_ID = /^[A-Za-z0-9_-]{22,64}$/;
// The most maker acceptances one box gets in any 24 hours, under one FACTORY_TOKEN: the
// station records one each time a box provisions, a few for a box retried or provisioned
// again; more is a leaked secret minting them.
export const MAKER_PER_BOX_DAY = 10;

const manifests = new Map();   // channel -> {at, eula: {version, sha256}, terms: {version, sha256}}

export function resetCache() { manifests.clear(); resetSigners(); }

function json(status, body, extra = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json", "cache-control": "no-store", ...extra },
  });
}

// <more>: fields beside error and message (eula_changed names the current license).
function fail(status, error, message, headers = {}, more = {}) {
  return json(status, { error, message, ...more }, headers);
}

// --- tokens ------------------------------------------------------------------------------

const enc = new TextEncoder();

function b64url(bytes) {
  let s = "";
  for (const b of bytes) s += String.fromCharCode(b);
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function unb64url(s) {
  const bin = atob(s.replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(bin, (c) => c.charCodeAt(0));
}

async function hmacKey(secret) {
  return crypto.subtle.importKey("raw", enc.encode(secret), { name: "HMAC", hash: "SHA-256" },
                                 false, ["sign", "verify"]);
}

export async function makeToken(env, claims) {
  const payload = b64url(enc.encode(JSON.stringify(claims)));
  const sig = await crypto.subtle.sign("HMAC", await hmacKey(env.TOKEN_KEY), enc.encode(`v1.${payload}`));
  return `v1.${payload}.${b64url(new Uint8Array(sig))}`;
}

// The claims of a well-signed, unexpired token, else null.
export async function readToken(env, token, now) {
  const parts = token.split(".");
  if (parts.length !== 3 || parts[0] !== "v1") return null;
  let sig, claims;
  try {
    sig = unb64url(parts[2]);
    const ok = await crypto.subtle.verify("HMAC", await hmacKey(env.TOKEN_KEY), sig,
                                          enc.encode(`v1.${parts[1]}`));
    if (!ok) return null;
    claims = JSON.parse(new TextDecoder().decode(unb64url(parts[1])));
  } catch {
    return null;
  }
  if (typeof claims !== "object" || claims === null || !(claims.exp > now)) return null;
  return claims;
}

// Constant-time comparison for CHECK_TOKEN: both sides hashed, then compared in full.
async function sameSecret(a, b) {
  const [x, y] = await Promise.all([a, b].map((s) => crypto.subtle.digest("SHA-256", enc.encode(s))));
  const u = new Uint8Array(x), v = new Uint8Array(y);
  let diff = 0;
  for (let i = 0; i < u.length; i++) diff |= u[i] ^ v[i];
  return diff === 0;
}

// Which FACTORY_TOKEN recorded a maker acceptance: the first 64 bits of an HMAC of it,
// keyed with TOKEN_KEY (never the secret, nor anything to test guesses at it with). The
// daily cap counts the current one's boxes, so rotating it after a leak used the cap up
// lets the factory go on.
async function factoryMark(env) {
  const sig = await crypto.subtle.sign("HMAC", await hmacKey(env.TOKEN_KEY), enc.encode(`teaport-factory:${env.FACTORY_TOKEN}`));
  return Array.from(new Uint8Array(sig).slice(0, 8), (b) => b.toString(16).padStart(2, "0")).join("");
}

// How long a maker acceptance gets tokens, in seconds: MAKER_MAX_DAYS, a whole number of
// days from 1 to 3650; anything else gives none (null), so a missing or absurd setting
// fails closed.
function makerTtl(env) {
  const d = Number(env.MAKER_MAX_DAYS);
  return Number.isSafeInteger(d) && d > 0 && d <= 3650 ? d * 86400 : null;
}

// A maker acceptance row's state at <now>: {refuse: a Response refusing it}, or {until}
// when it gets tokens until <until> (seconds). On /api/token a gone or past-its-time record
// is 404 or 409, so the installer has the owner accept; on a download (<download>), 403,
// refused as any download whose token no longer stands.
function makerState(env, row, now, download = false) {
  if (!row) return { refuse: fail(download ? 403 : 404, "unknown_acceptance", "no acceptance is recorded under this id: accept the license") };
  if (row.revoked_at) return { refuse: fail(403, "revoked", "this box's factory install record was revoked: contact stefano@teaspoon.tech") };
  const ttl = makerTtl(env);
  if (ttl === null) {   // set up wrong: the server's fault, not the box's
    return { refuse: fail(503, "factory_misconfigured", "the license server's MAKER_MAX_DAYS is not set up right: try again later") };
  }
  const until = Math.floor(Date.parse(row.created_at) / 1000) + ttl;
  if (!(until > now)) {
    return { refuse: fail(download ? 403 : 409, "maker_expired", "this box's factory install record no longer gets downloads: its owner accepts the Teaport Engine License (run the installer on a terminal, or the setup page)") };
  }
  return { until };
}

async function issue(env, acceptance, channel, eula, now) {
  const exp = now + TOKEN_TTL_SECS;
  const token = await makeToken(env, { a: acceptance, v: eula.version, s: eula.sha256, c: channel, exp });
  return { token, expires_at: new Date(exp * 1000).toISOString() };
}

// --- the manifest: which license is current ------------------------------------------------

// The channel's current license {version, sha256}, from manifest/<channel>.json in
// teaport-get (what install.sh reads), cached for a minute. null: no such manifest, or
// one without a released license.
// The channel's manifest's license and terms, as {eula, terms}: engine.eula, the Teaport
// Engine License every acceptance is of, and engine.terms, the Teaport Commercial License
// Terms a box's setup shows beside it (migrations/0007). Each {version, sha256}, or null when
// the manifest names none (or no manifest).
async function currentDocs(env, channel, nowMs) {
  const hit = manifests.get(channel);
  if (hit && nowMs - hit.at < MANIFEST_TTL_MS) return hit;
  const obj = await env.PUBLIC.get(`manifest/${channel}.json`);
  const doc = (d) => (d && typeof d.version === "string" && /^[0-9a-f]{64}$/.test(d.sha256 ?? "")
    ? { version: d.version, sha256: d.sha256 } : null);
  let eula = null, terms = null;
  if (obj) {
    try {
      const engine = (await obj.json())?.engine;
      eula = doc(engine?.eula);
      terms = doc(engine?.terms);
    } catch {
      eula = terms = null;
    }
  }
  const entry = { at: nowMs, eula, terms };
  manifests.set(channel, entry);
  return entry;
}

async function currentEula(env, channel, nowMs) {
  return (await currentDocs(env, channel, nowMs)).eula;
}

// --- /api ----------------------------------------------------------------------------------

// The request's JSON object, else null. At most MAX_BODY bytes are read: a Content-Length
// over it is refused unread, and a body sent without one (chunked) stops being read at the cap.
async function body(request) {
  const declared = request.headers.get("content-length");
  if (declared !== null && !(Number(declared) <= MAX_BODY)) return null;
  if (!request.body) return null;
  const reader = request.body.getReader();
  const chunks = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > MAX_BODY) {
      await reader.cancel().catch(() => {});
      return null;
    }
    chunks.push(value);
  }
  const bytes = new Uint8Array(size);
  let at = 0;
  for (const c of chunks) { bytes.set(c, at); at += c.byteLength; }
  try {
    const v = JSON.parse(new TextDecoder().decode(bytes));   // as request.text() decodes
    return typeof v === "object" && v !== null && !Array.isArray(v) ? v : null;
  } catch {
    return null;
  }
}

const CONTROL = /[\u0000-\u001f\u007f]/;
// What a company, a person's name or a role may not hold, beyond text()'s: any control
// character (Unicode Cc, C1 too), a line or paragraph separator, and the bidirectional
// embeddings, overrides and isolates, which would show the text as other than it is
// recorded. Other format characters stay (ZWNJ and ZWJ, which Persian and Indic names need).
const NAME_BAD = /[\p{Cc}\p{Cs}\u2028\u2029\u202a-\u202e\u2066-\u2069\u200e\u200f\u061c]/u;   // Cs: a lone surrogate

function text(v, max) {
  if (typeof v !== "string") return null;
  const t = v.trim();
  return t && t.length <= max && !CONTROL.test(t) ? t : null;
}

// A field the request sets: anything but absent or null.
function present(v) {
  return v !== undefined && v !== null;
}

function channelOf(v) {
  const c = v === undefined ? "stable" : v;
  return CHANNELS.has(c) ? c : null;
}

function client(request) {
  return {
    ip: request.headers.get("cf-connecting-ip") ?? "",
    country: request.cf?.country ?? "",
    ua: (request.headers.get("user-agent") ?? "").slice(0, 200),
  };
}

function randomId() {
  return b64url(crypto.getRandomValues(new Uint8Array(18)));
}

async function accept(request, env, now) {
  const b = await body(request);
  if (!b) return fail(400, "bad_request", "expected a JSON object of at most 4 KB");
  const channel = channelOf(b.channel);
  if (!channel) return fail(400, "bad_request", "channel: stable or beta");
  const eula = await currentEula(env, channel, now * 1000);
  if (!eula) return fail(503, "no_license", `the ${channel} channel has no published license`);
  if (b.eula_version !== eula.version || b.eula_sha256 !== eula.sha256) {
    return fail(409, "eula_changed", `the current license is version ${eula.version}: read and accept that one`,
                {}, { eula_version: eula.version, eula_sha256: eula.sha256 });
  }
  // No name is recorded (migrations/0002): the column stays for rollbacks and is written
  // empty. An installer from before that still sends one; it is ignored rather than refused,
  // so released installers keep working.
  const email = text(b.email, 1024);
  // At most 254 bytes of UTF-8, as the box counts (license_accept.valid_email); no control
  // or format character anywhere (Unicode Cc, Cf: a zero-width space, a right-to-left
  // override, ZWNJ and ZWJ too, which some Persian and Indic domains need: refused all the
  // same); and as NFKC leaves it (a fullwidth letter or a Kelvin sign would read as another
  // address's): what would make one address look like another.
  if (!email || enc.encode(email).length > 254 || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)
      || /[\p{Cc}\p{Cf}]/u.test(email) || email.normalize("NFKC") !== email) {
    return fail(400, "bad_request", "email: an email address");
  }
  if (b.use !== "personal" && b.use !== "licensed") {
    return fail(400, "bad_request", "use: personal (an individual's personal use) or licensed");
  }
  let license = null;
  if (b.use === "licensed") {
    license = text(b.license_id, 100);
    if (!license || !/^[A-Za-z0-9._:-]+$/.test(license)) {
      return fail(400, "bad_request", "license_id: the id of your Teaspoon AI license (licensed use needs one)");
    }
  }
  let device = null;
  if (b.device_id !== undefined && b.device_id !== null && b.device_id !== "") {
    device = typeof b.device_id === "string" && /^[0-9a-f]{16,128}$/.test(b.device_id) ? b.device_id : undefined;
    if (device === undefined) return fail(400, "bad_request", "device_id: 16 to 128 lowercase hex digits");
  }
  if (b.method !== "tty" && b.method !== "flag") return fail(400, "bad_request", "method: tty or flag");
  if (typeof b.installer !== "string" || !INSTALLER.test(b.installer)) {
    return fail(400, "bad_request", "installer: the installer's revision, such as git:0123456789ab (an installer that sends none is out of date: update it)");
  }
  // A box's setup (teaport#465) says what its owner uses the box for (migrations/0006):
  // only with personal use and no license id, and only from a setup (installer setup:...).
  let ownerUse = null;
  if (b.owner_use !== undefined && b.owner_use !== null) {
    if (b.owner_use !== "personal" && b.owner_use !== "business") {
      return fail(400, "bad_request", "owner_use: personal or business");
    }
    if (b.use !== "personal" || (b.license_id !== undefined && b.license_id !== null)) {
      return fail(400, "bad_request", "owner_use goes with use personal and no license_id: a box's owner accepts with no Teaspoon AI license id");
    }
    if (!b.installer.startsWith("setup:")) {
      return fail(400, "bad_request", "owner_use: only a box's setup sends it");
    }
    ownerUse = b.owner_use;
  }
  // The Teaport Commercial License Terms a box's setup showed beside the license, and accepted
  // with it (migrations/0007): only from a setup (with owner_use), and only the current ones,
  // the channel's manifest's engine.terms, as for the license. A setup from before the terms
  // sends neither and is recorded as before. The terms are recorded, never checked again: a
  // later version of them asks no one to accept again (their section 9.1), so /api/token and
  // renewals look only at the license.
  let terms = null;
  if (present(b.terms_version) || present(b.terms_sha256)) {
    if (ownerUse === null) {
      return fail(400, "bad_request", "terms_version, terms_sha256: only a box's setup sends them, with owner_use");
    }
    const cur = (await currentDocs(env, channel, now * 1000)).terms;
    if (!cur || b.terms_version !== cur.version || b.terms_sha256 !== cur.sha256) {
      return fail(409, "terms_changed", cur ? `the current terms are version ${cur.version}: read and accept those`
                                             : `the ${channel} channel has no published terms`,
                  {}, { terms_version: cur?.version ?? null, terms_sha256: cur?.sha256 ?? null });
    }
    terms = cur;
  }
  // A business owner's acceptance of the terms names the company, and the person who accepted
  // them for it and their role: all three, and only then (a personal owner's names no one).
  let business = null;
  // At most these many UTF-16 code units each (a box sends them as JSON's \u escapes, 6 bytes
  // a unit: with the rest, within MAX_BODY).
  const BUSINESS = { organization: 120, signer_name: 80, signer_role: 80 };
  if (Object.keys(BUSINESS).some((k) => present(b[k]))) {
    if (ownerUse !== "business" || !terms) {
      return fail(400, "bad_request", "organization, signer_name, signer_role: only with owner_use business and the terms");
    }
  }
  if (ownerUse === "business" && terms) {
    business = {};
    for (const [k, max] of Object.entries(BUSINESS)) {
      const v = text(b[k], max);
      if (!v || NAME_BAD.test(v)) {
        return fail(400, "bad_request", `${k}: a business owner's acceptance of the terms names the company, and the person's name and role (${k} at most ${max} characters)`);
      }
      business[k] = v;
    }
  }
  // The sender's own id for this acceptance (migrations/0006), so a request sent again after
  // its answer was lost (a box's setup, killed mid-POST, asks again) records no second row:
  // the same id answers again, with the acceptance it recorded the first time.
  let requestId = null;
  if (b.request_id !== undefined && b.request_id !== null) {
    if (typeof b.request_id !== "string" || !REQUEST_ID.test(b.request_id)) {
      return fail(400, "bad_request", "request_id: 22 to 64 base64url characters");
    }
    requestId = b.request_id;
  }

  const id = randomId();
  const c = client(request);
  // The columns of migrations/0006 and 0007 only when they are set: an installer's acceptance
  // (none of them) is written as by the Worker before them, so it works against a schema
  // without them, and a box's setup from before the terms against one without 0007.
  const extra = [["owner_use", ownerUse], ["request_id", requestId],
                 ["terms_version", terms?.version ?? null], ["terms_sha256", terms?.sha256 ?? null],
                 ["organization", business?.organization ?? null], ["signer_name", business?.signer_name ?? null],
                 ["signer_role", business?.signer_role ?? null]].filter(([, v]) => v !== null);
  await env.DB.prepare(
    `INSERT ${requestId ? "OR IGNORE " : ""}INTO acceptances (id, created_at, channel, eula_version, eula_sha256, name, email, use_type,
       license_id, device_id, method, installer, ip, country, user_agent, last_token_at${extra.map(([k]) => `, ${k}`).join("")})
     VALUES (?1, ?2, ?3, ?4, ?5, '', ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13, ?14, ?2${extra.map((_, i) => `, ?${15 + i}`).join("")})`,
  ).bind(id, new Date(now * 1000).toISOString(), channel, eula.version, eula.sha256, email, b.use,
         license, device, b.method, b.installer, c.ip, c.country, c.ua, ...extra.map(([, v]) => v)).run();
  if (requestId) {
    // This request's row, or the one it recorded before (OR IGNORE: the unique index): the
    // same acceptance only if it is the same request again, else the id is someone else's.
    const row = await env.DB.prepare(
      "SELECT * FROM acceptances WHERE request_id = ?1").bind(requestId).first();
    // `*`: the columns of migrations/0007 when the schema has them (absent, they are no one's)
    const same = (k, v) => (row[k] ?? null) === v;
    if (!row || row.channel !== channel || row.eula_sha256 !== eula.sha256 || row.email !== email
        || row.owner_use !== ownerUse || !same("terms_sha256", terms?.sha256 ?? null)
        || !same("organization", business?.organization ?? null) || !same("signer_name", business?.signer_name ?? null)
        || !same("signer_role", business?.signer_role ?? null)) {
      return fail(409, "request_id_reused", "request_id: another acceptance was recorded under this id");
    }
    return json(200, { acceptance_id: row.id, ...(await issue(env, row.id, channel, eula, now)) });
  }
  return json(200, { acceptance_id: id, ...(await issue(env, id, channel, eula, now)) });
}

async function token(request, env, now) {
  const b = await body(request);
  const id = b && typeof b.acceptance_id === "string" && /^[A-Za-z0-9_-]{8,64}$/.test(b.acceptance_id)
    ? b.acceptance_id : null;
  if (!id) return fail(400, "bad_request", "acceptance_id: the id your acceptance was recorded under");
  if (MAKER_ID.test(id)) {
    const maker = await env.DB.prepare("SELECT created_at, revoked_at FROM maker_acceptances WHERE id = ?1").bind(id).first();
    const st = makerState(env, maker, now);
    if (st.refuse) return st.refuse;
    await env.DB.prepare("UPDATE maker_acceptances SET last_token_at = ?2 WHERE id = ?1")
      .bind(id, new Date(now * 1000).toISOString()).run();
    const exp = Math.min(now + TOKEN_TTL_SECS, st.until);   // never past the record's end
    return json(200, { token: await makeToken(env, { a: id, k: "maker", exp }), expires_at: new Date(exp * 1000).toISOString() });
  }
  const row = await env.DB.prepare(
    "SELECT channel, eula_version, eula_sha256, revoked_at FROM acceptances WHERE id = ?1").bind(id).first();
  if (!row) return fail(404, "unknown_acceptance", "no acceptance is recorded under this id: accept the license again");
  if (row.revoked_at) return fail(403, "revoked", "this acceptance was revoked: contact stefano@teaspoon.tech");
  const eula = await currentEula(env, row.channel, now * 1000);
  if (!eula) return fail(503, "no_license", `the ${row.channel} channel has no published license`);
  // The text, not only its version: a license changed under the same version is accepted again.
  if (row.eula_version !== eula.version || row.eula_sha256 !== eula.sha256) {
    return fail(409, "eula_changed", `the license changed to version ${eula.version}: read and accept it`, {}, { eula_version: eula.version, eula_sha256: eula.sha256 });
  }
  await env.DB.prepare("UPDATE acceptances SET last_token_at = ?2 WHERE id = ?1")
    .bind(id, new Date(now * 1000).toISOString()).run();
  return json(200, await issue(env, id, row.channel, eula, now));
}

// The factory station's maker acceptance for one box (see the header). The secret is checked
// first, so nobody without it reaches the body, the daily count or the table.
async function factory(request, env, now) {
  const m = /^Bearer ([A-Za-z0-9._~+/-]{1,2048}=*)$/.exec(request.headers.get("authorization") ?? "");
  if (!env.FACTORY_TOKEN || !m || !(await sameSecret(m[1], env.FACTORY_TOKEN))) {
    return fail(401, "bad_factory_token", "this is the factory station's: it needs its FACTORY_TOKEN",
                { "www-authenticate": "Bearer" });
  }
  // Set up wrong, it records nothing: a short FACTORY_TOKEN could be guessed, one equal to
  // CHECK_TOKEN would download as "ci", one equal to TOKEN_KEY would let whoever holds it
  // sign tokens of their own, a cap that is not a whole number would be no cap, and without
  // MAKER_MAX_DAYS the record would get no tokens.
  const max = Number(env.FACTORY_DAILY_MAX || 0);
  if (!(Number.isSafeInteger(max) && max >= 0) || makerTtl(env) === null || env.FACTORY_TOKEN.length < 32
      || (env.CHECK_TOKEN && await sameSecret(env.FACTORY_TOKEN, env.CHECK_TOKEN))
      || await sameSecret(env.FACTORY_TOKEN, env.TOKEN_KEY)) {
    return fail(503, "factory_misconfigured", "the factory kind is not set up right: FACTORY_TOKEN must be at least 32 characters and differ from CHECK_TOKEN and TOKEN_KEY, FACTORY_DAILY_MAX be a whole number and MAKER_MAX_DAYS one from 1 to 3650");
  }
  const b = await body(request);
  if (!b) return fail(400, "bad_request", "expected a JSON object of at most 4 KB");
  if (typeof b.device_id !== "string" || !DEVICE.test(b.device_id)) {
    return fail(400, "bad_request", "device_id: the box's, from its serial: 16 to 128 lowercase hex digits");
  }
  if (typeof b.installer !== "string" || !INSTALLER.test(b.installer)) {
    return fail(400, "bad_request", "installer: the revision the box will install, such as git:0123456789ab");
  }
  const mark = await factoryMark(env);
  // A brake on a leaked FACTORY_TOKEN recording made-up boxes, not a lock: one maker
  // acceptance is enough to download every gated file. The records show a leak; a rotation
  // stops new ones, revoking (revoked_at) stops recorded ones. It counts boxes, not records,
  // so a box provisioned again never uses it up; a box recorded in the last 24 hours always
  // gets another. Only the current FACTORY_TOKEN's rows count. Unset or 0: no cap.
  // (Counted, then written: k requests at once can go k-1 over.)
  const since = new Date((now - 86400) * 1000).toISOString();
  const { k } = await env.DB.prepare(
    "SELECT count(*) AS k FROM maker_acceptances WHERE device_id = ?1 AND created_at >= ?2 AND mark = ?3",
  ).bind(b.device_id, since, mark).first();
  if (k >= MAKER_PER_BOX_DAY) {
    return fail(429, "factory_box_cap", `this box was recorded ${k} times in the last 24 hours, the most there may be`);
  }
  if (max > 0) {
    const seen = await env.DB.prepare(
      "SELECT 1 AS y FROM maker_acceptances WHERE device_id = ?1 AND created_at >= ?2 AND mark = ?3 LIMIT 1",
    ).bind(b.device_id, since, mark).first();
    if (!seen) {
      const { n } = await env.DB.prepare(
        "SELECT count(DISTINCT device_id) AS n FROM maker_acceptances WHERE created_at >= ?1 AND mark = ?2",
      ).bind(since, mark).first();
      if (n >= max) {
        return fail(429, "factory_cap", `${max} boxes were recorded in the last 24 hours, the most FACTORY_DAILY_MAX allows`);
      }
    }
  }
  const id = `maker-${randomId()}`;
  const c = client(request);
  await env.DB.prepare(
    `INSERT INTO maker_acceptances (id, created_at, device_id, installer, ip, country, user_agent, mark)
     VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8)`,
  ).bind(id, new Date(now * 1000).toISOString(), b.device_id, b.installer, c.ip, c.country, c.ua, mark).run();
  return json(200, { acceptance_id: id, expires_at: new Date((now + makerTtl(env)) * 1000).toISOString() });
}

// --- /api/license: engine license keys -------------------------------------------------------

const CONTACT = "stefano@teaspoon.tech";
const LICENSE_NS = "teaport-license";
const LICENSE_ID = /^[A-Z0-9][A-Z0-9-]{3,39}$/;
const TPDEV2 = /^tpdev2-[0-9a-f]{32}$/;
const KID = /^[A-Za-z0-9._-]{1,64}$/;
const CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ";
export const PERSONAL_DAYS = 365;
// The most devices one email address holds personal keys on (EULA §3.1/§3.2).
export const PERSONAL_DEVICES = 3;

// "TPL-" and 20 characters of Crockford base32: 100 random bits (256 is a multiple of 32,
// so b & 31 is uniform).
function newLicenseId() {
  return `TPL-${Array.from(crypto.getRandomValues(new Uint8Array(20)), (b) => CROCKFORD[b & 31]).join("")}`;
}

// An appliance key's link secret (migrations/0005): {secret: 32 random bytes, base64url,
// for the answer only; hash: their SHA-256, lowercase hex, for the row}.
export const LINK_SECRET_BYTES = 32;
const LINK_SECRET = /^[A-Za-z0-9_-]{43}$/;   // 32 bytes, base64url without padding

const hex = (bytes) => Array.from(new Uint8Array(bytes), (b) => b.toString(16).padStart(2, "0")).join("");
const linkHash = async (raw) => hex(await crypto.subtle.digest("SHA-256", raw));

async function newLinkSecret() {
  const raw = crypto.getRandomValues(new Uint8Array(LINK_SECRET_BYTES));
  return { secret: b64url(raw), hash: await linkHash(raw) };
}

// The signer, with the engine major version keys are issued for; null when either is not set
// up right (sshsig.js signer(): no secret, no public line, or a secret that is not its key).
async function licenseSigner(env) {
  const major = Number(env.LICENSE_ENGINE_MAJOR);
  if (!Number.isSafeInteger(major) || major < 1 || typeof env.LICENSE_KID !== "string" || !KID.test(env.LICENSE_KID)) {
    return null;
  }
  const s = await signer(env.LICENSE_SIGNING_KEY, env.LICENSE_PUBKEY, env.LICENSE_KID);
  return s && { kid: s.kid, sign: s.sign, major };
}

// The payload of a licenses row (v=2, the design's appendix), signed by <kid>.
function payloadOf(row, kid) {
  const p = { v: 2, license_id: row.license_id, tier: row.tier, device: row.device,
              issued_at: row.issued_at, engine_major: row.engine_major, kid };
  if (row.expires_at !== null && row.expires_at !== undefined) p.expires_at = row.expires_at;
  return p;
}

// license.json: the payload, and the base64 of the SSHSIG blob over JCS(payload).
async function licenseDoc(sig, payload) {
  return { payload, signature: b64(await sig.sign(LICENSE_NS, enc.encode(jcs(payload)))) };
}

const iso = (now) => new Date(now * 1000).toISOString();

// An existing key signed again as it stands, under the current key (an appliance key: its
// terms never change; only kid follows the signing key).
// Written first, then signed, as the personal keys are, and refused in the same statement
// when the key is revoked or released, or its device holds any revoked key.
async function resign(env, sig, row, now) {
  for (let i = 0; i < TRIES; i++) {
    const { meta } = await env.DB.prepare(LICENSE_SQL.resign).bind(row.license_id, sig.kid, iso(now), row.device).run();
    if (meta.changes === 1) return json(200, await licenseDoc(sig, payloadOf(row, sig.kid)));
    const cur = await env.DB.prepare("SELECT revoked_at, released_at FROM licenses WHERE license_id = ?1").bind(row.license_id).first();
    if (!cur) return fail(404, "unknown_license", "no license key is recorded under this id: run the installer again to get one");
    if (cur.revoked_at) return fail(403, "revoked", REVOKED_KEY);
    if (cur.released_at) return fail(403, "released", RELEASED_KEY);
    if (await deviceRevoked(env, row.device)) return fail(403, "revoked", REVOKED_DEVICE);
  }
  return CONFLICT();
}

// The personal keys of the person behind acceptance <acc>: every key issued under an
// acceptance of the same email address (lowercased and trimmed in SQL, so the address never
// reaches this code). It starts from the acceptances, by acceptances_email_norm, then their
// keys by licenses_acceptance, both by name: D1 keeps no planner statistics (no ANALYZE),
// and without them SQLite may start from licenses and read every personal key there is.
// (An index named here that is missing makes the statement fail to prepare: a 500, and
// nothing signed or written. That fails closed; migrations/0004 makes them.)
const mine = (acc) => `acceptances a INDEXED BY acceptances_email_norm
  CROSS JOIN licenses l INDEXED BY licenses_acceptance ON l.acceptance_id = a.id
  WHERE lower(trim(a.email)) = (SELECT lower(trim(email)) FROM acceptances WHERE id = ${acc}) AND l.tier = 'personal'`;
// The devices other than <device> that count toward the cap: holding an unexpired personal
// key that is not released. A revoked key, or one whose acceptance is revoked, counts until
// it expires: revoking binds the person to what they already hold, and a new acceptance of
// the same address starts no new cap. Only releasing a key (released_at) frees its slot.
const counted = (acc, now, device) => `SELECT count(DISTINCT l.device) FROM ${mine(acc)}
  AND l.released_at IS NULL AND l.expires_at > ${now} AND l.device <> ${device}`;
// <device> holds a revoked key that is not released, of any tier, under any email address:
// revoking a key is the device's, whoever asks next. No new key and no renewal of any tier
// on it until that row is released (a revoked appliance key does not become a personal one,
// nor a revoked personal key an appliance one). By licenses_device, named as above.
// <device> holds a live appliance key: not revoked, not released. By licenses_device.
const liveAppliance = (device) => `SELECT 1 FROM licenses e INDEXED BY licenses_device
  WHERE e.device = ${device} AND e.tier = 'appliance' AND e.revoked_at IS NULL AND e.released_at IS NULL`;
// Maker acceptance <maker> ever held an appliance key, issued or moved to it (license_makers,
// which migrations/0004's triggers fill with the key's write): it gets no other. By its
// primary key.
const spent = (maker) => `SELECT 1 FROM license_makers h WHERE h.maker_id = ${maker}`;
const revokedDevice = (device) => `SELECT 1 FROM licenses d INDEXED BY licenses_device
  WHERE d.device = ${device} AND d.revoked_at IS NOT NULL AND d.released_at IS NULL`;

// The statements of the cap. Each write is one statement that checks and writes at once (D1
// runs one at a time), so requests at the same moment can neither pass the cap together nor
// give one device two keys. Exported for the tests' EXPLAIN QUERY PLAN.
export const LICENSE_SQL = {
  // ?1 acceptance: the devices counted (for the refusal's message).
  counted: `SELECT (${counted("?1", "?2", "?3")}) AS n`,
  // ?1 device: revoked, whatever the address.
  revoked: `SELECT EXISTS (${revokedDevice("?1")}) AS r`,
  // ?1 acceptance, ?2 device: the device's key under this person, unless released. At most
  // one (insert below): live, or revoked (itself, or through its acceptance), which sticks.
  held: `SELECT l.license_id, l.revoked_at, a.revoked_at AS acceptance_revoked_at FROM ${mine("?1")}
    AND l.device = ?2 AND l.released_at IS NULL ORDER BY l.created_at DESC LIMIT 1`,
  // A new key: only when the device holds none under this person (released ones aside), none
  // revoked under anyone, and fewer than ?9 other devices count.
  insert: `INSERT INTO licenses (license_id, tier, device, kid, engine_major, issued_at, expires_at, acceptance_id, created_at, signed_at)
    SELECT ?1, 'personal', ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?8
    WHERE NOT EXISTS (SELECT 1 FROM ${mine("?7")} AND l.device = ?2 AND l.released_at IS NULL)
      AND NOT EXISTS (${revokedDevice("?2")})
      AND (${counted("?7", "?5", "?2")}) < ?9`,
  // Another year for key ?1 on device ?8, under acceptance ?2: only while it is neither revoked
  // nor released, the device holds no revoked key under anyone, and fewer than ?9 other
  // devices count.
  renew: `UPDATE licenses SET acceptance_id = ?2, issued_at = ?3, expires_at = ?4, engine_major = ?5, kid = ?6, signed_at = ?7
    WHERE license_id = ?1 AND revoked_at IS NULL AND released_at IS NULL
      AND NOT EXISTS (${revokedDevice("?8")}) AND (${counted("?2", "?3", "?8")}) < ?9`,
    // An appliance key ?1 for device ?2 under maker acceptance ?6: one per maker acceptance
  // (OR IGNORE: the unique index), none for a device that holds a revoked key or already a
  // live appliance key (that one moves instead: applianceMove). first_maker_id records ?6
  // for good: a move changes maker_id only. ?8: the hash of its link secret.
  applianceInsert: `INSERT OR IGNORE INTO licenses (license_id, tier, device, kid, engine_major, issued_at, maker_id, first_maker_id, created_at, signed_at, link_secret_hash)
    SELECT ?1, 'appliance', ?2, ?3, ?4, ?5, ?6, ?6, ?7, ?7, ?8 WHERE NOT EXISTS (${revokedDevice("?2")})
      AND NOT EXISTS (${spent("?6")})
      AND NOT EXISTS (${liveAppliance("?2")})`,
  // A box provisioned again: its live appliance key, under an older maker acceptance for the
  // same box (the same device_id, its serial's hash), moves to maker acceptance ?1 (same
  // license_id), signed again under kid ?2, for device ?4. One statement: of maker
  // acceptances racing for it, the newest ends up with it (a key under a newer one never
  // moves back), and OR IGNORE keeps the unique index (?1 holding a key already moves
  // nothing). A factory record that is gone (past its retention) is older, and of the box.
  // Another serial's record never takes it: with a leaked FACTORY_TOKEN and a box's tpdev2,
  // a made-up record could otherwise take the box's key, and revoking that record (the
  // leak's cleanup) would stop the real box's renewals. ?5: the hash of a new link secret,
  // which replaces the one the box had in its previous life (the secret goes with the record),
  // and the previous owner's link goes too: the box's next owner links it at their setup.
  applianceMove: `UPDATE OR IGNORE licenses SET maker_id = ?1, kid = ?2, signed_at = ?3, link_secret_hash = ?5,
      link_secret_prev_hash = NULL, link_secret_prev_expires = NULL, link_recovery_expires = NULL, acceptance_id = NULL
    WHERE license_id = (SELECT d.license_id FROM licenses d INDEXED BY licenses_device
        WHERE d.device = ?4 AND d.tier = 'appliance' AND d.revoked_at IS NULL AND d.released_at IS NULL
          AND (SELECT (m.created_at, m.id) < (n.created_at, n.id) AND (m.id IS NULL OR m.device_id = n.device_id)
               FROM maker_acceptances n LEFT JOIN maker_acceptances m ON m.id = d.maker_id WHERE n.id = ?1) IS NOT 0
        LIMIT 1)
      AND NOT EXISTS (${revokedDevice("?4")}) AND NOT EXISTS (${spent("?1")})
    RETURNING license_id`,
  // ?1 ever held an appliance key (license_makers).
  spent: `SELECT EXISTS (${spent("?1")}) AS r`,
  // Device ?2's live appliance key, as maker acceptance ?1 sees it: whether its record is of
  // another box (serial: 1), or newer than ?1 (newer: 1). Why a move did not happen.
  applianceHeld: `SELECT (m.id IS NOT NULL AND m.device_id <> n.device_id) AS serial,
      ((m.created_at, m.id) < (n.created_at, n.id)) IS 0 AS newer
    FROM licenses d INDEXED BY licenses_device LEFT JOIN maker_acceptances m ON m.id = d.maker_id
      JOIN maker_acceptances n ON n.id = ?1
    WHERE d.device = ?2 AND d.tier = 'appliance' AND d.revoked_at IS NULL AND d.released_at IS NULL
    LIMIT 1`,
  // Key ?1 (on device ?4) signed again under kid ?2: an appliance key asked for again or
  // renewed. Not when it is revoked or released, or its device holds a revoked key.
  resign: `UPDATE licenses SET kid = ?2, signed_at = ?3
    WHERE license_id = ?1 AND revoked_at IS NULL AND released_at IS NULL AND NOT EXISTS (${revokedDevice("?4")})`,
  // Appliance key ?1 (on device ?3) linked to acceptance ?2, its secret's hashes set to ?6
  // (current) and ?7 (previous, pending a handover): only while it is neither revoked nor
  // released and the hashes are still ?4 and ?5, as read (a move or another link meanwhile
  // changed them). A recovery code's end goes with any link: from then on it lives only as
  // the previous secret, until the confirm or PREV_SECS. By the primary key.
  link: `UPDATE licenses SET acceptance_id = ?2, link_secret_hash = ?6, link_secret_prev_hash = ?7,
      link_secret_prev_expires = ?8, link_recovery_expires = NULL
    WHERE license_id = ?1 AND tier = 'appliance' AND device = ?3 AND link_secret_hash = ?4
      AND link_secret_prev_hash IS ?5 AND revoked_at IS NULL AND released_at IS NULL`,
};

// device_cap, with how many other devices count; null when fewer than the cap do (the state
// changed under the statement that refused: the caller tries again).
async function capRefusal(env, acc, device, now) {
  const { n } = await env.DB.prepare(LICENSE_SQL.counted).bind(acc, now, device).first();
  if (n < PERSONAL_DEVICES) return null;
  return fail(403, "device_cap", `this email address holds personal license keys on ${n} other devices, the most personal use allows (${PERSONAL_DEVICES}). A device drops out when its key expires; to free one sooner, or for a commercial license, contact ${CONTACT}. Teaspoon AI may decline any key request.`,
              {}, { contact: CONTACT });
}

const REVOKED_KEY = `this license key was revoked: contact ${CONTACT}`;
const REVOKED_DEVICE = `a license key of this device was revoked: contact ${CONTACT}`;
const RELEASED_KEY = "this license key's device was released from its owner's devices: run the installer again for a new key";
// A refused write whose reason was gone when it was looked for, this many times over: rows
// changed under every try (a key released or deleted meanwhile). Rare; the box asks again.
const TRIES = 3;
const CONFLICT = () => fail(409, "conflict", "the license key records changed while this was asked: try again");

const personalTerms = (license_id, device, major, now) => ({
  license_id, tier: "personal", device, issued_at: now, expires_at: now + PERSONAL_DAYS * 86400, engine_major: major });

// A refusal when acceptance <row> ({channel, eula_version, eula_sha256}) is not of its
// channel's current license, as /api/token refuses it; null when it is.
async function eulaRefusal(env, row, now) {
  const eula = await currentEula(env, row.channel, now * 1000);
  if (!eula) return fail(503, "no_license", `the ${row.channel} channel has no published license`);
  if (row.eula_version !== eula.version || row.eula_sha256 !== eula.sha256) {
    return fail(409, "eula_changed", `the license changed to version ${eula.version}: read and accept it`, {}, { eula_version: eula.version, eula_sha256: eula.sha256 });
  }
  return null;
}

const deviceRevoked = async (env, device) =>
  (await env.DB.prepare(LICENSE_SQL.revoked).bind(device).first()).r === 1;

// Key <id> (device <device>, engine <major>) another year, under acceptance <acc>: written
// first, then signed. Not written: it is gone, revoked or released, its device holds a
// revoked key, or the cap is full; none of those (they changed meanwhile): again.
async function renewPersonal(env, sig, { id, acc, device, major }, now) {
  const row = personalTerms(id, device, major, now);
  for (let i = 0; i < TRIES; i++) {
    const { meta } = await env.DB.prepare(LICENSE_SQL.renew)
      .bind(id, acc, now, row.expires_at, major, sig.kid, iso(now), device, PERSONAL_DEVICES).run();
    if (meta.changes === 1) return json(200, await licenseDoc(sig, payloadOf(row, sig.kid)));
    const cur = await env.DB.prepare("SELECT revoked_at, released_at FROM licenses WHERE license_id = ?1").bind(id).first();
    if (!cur) return fail(404, "unknown_license", "no license key is recorded under this id: run the installer again to get one");
    if (cur.revoked_at) return fail(403, "revoked", REVOKED_KEY);
    if (cur.released_at) return fail(403, "released", RELEASED_KEY);
    if (await deviceRevoked(env, device)) return fail(403, "revoked", REVOKED_DEVICE);
    const cap = await capRefusal(env, acc, device, now);
    if (cap) return cap;
  }
  return CONFLICT();
}

// A personal key, with the acceptance id from the box's receipt: what /api/token takes, and
// as /api/token checks it (on record, not revoked, of the current license). A new key, if the
// device holds none under this person; else the one it holds, another year (same license_id,
// counted once), unless that one is revoked, or its acceptance is: a revocation sticks, and
// a new acceptance of the same address does not undo it. A device with a revoked key gets
// none under any other address either. Only a released key (a slot freed by hand,
// released_at) leaves the device free to get a new one.
async function personalLicense(env, sig, id, device, now) {
  if (MAKER_ID.test(id)) return fail(400, "bad_request", "acceptance_id: a factory install record's id goes in maker_id");
  if (!/^[A-Za-z0-9_-]{8,64}$/.test(id)) return fail(400, "bad_request", "acceptance_id: the id your acceptance was recorded under");
  const row = await env.DB.prepare(
    "SELECT channel, eula_version, eula_sha256, use_type, revoked_at FROM acceptances WHERE id = ?1").bind(id).first();
  if (!row) return fail(404, "unknown_acceptance", "no acceptance is recorded under this id: accept the license again");
  if (row.revoked_at) return fail(403, "revoked", `this acceptance was revoked: contact ${CONTACT}`);
  if (row.use_type !== "personal") {
    return fail(403, "licensed_use", `a licensed acceptance's license key comes with its Teaspoon AI license, not from here: contact ${CONTACT}`,
                {}, { contact: CONTACT });
  }
  const stale = await eulaRefusal(env, row, now);
  if (stale) return stale;
  for (let i = 0; i < TRIES; i++) {
    const fresh = personalTerms(newLicenseId(), device, sig.major, now);
    const { meta } = await env.DB.prepare(LICENSE_SQL.insert)
      .bind(fresh.license_id, device, sig.kid, sig.major, now, fresh.expires_at, id, iso(now), PERSONAL_DEVICES).run();
    if (meta.changes === 1) return json(200, await licenseDoc(sig, payloadOf(fresh, sig.kid)));
    // Not written: why, now.
    if (await deviceRevoked(env, device)) return fail(403, "revoked", REVOKED_DEVICE);
    const held = await env.DB.prepare(LICENSE_SQL.held).bind(id, device).first();
    if (held?.revoked_at) return fail(403, "revoked", REVOKED_KEY);
    if (held?.acceptance_revoked_at) return fail(403, "revoked", `the acceptance this device's key was issued under was revoked: contact ${CONTACT}`);
    if (held) return renewPersonal(env, sig, { id: held.license_id, acc: id, device, major: sig.major }, now);
    const cap = await capRefusal(env, id, device, now);
    if (cap) return cap;
  }
  return CONFLICT();
}

// The appliance key of a factory install (teaport#464), with the maker acceptance's id from
// the box's receipt, while that gets tokens (makerState). One key per maker acceptance, held
// by migrations/0004's unique index: asked again for the same device, the same key, signed
// again; for another device, refused; for a device holding any revoked key, none. So the key
// goes to the first device to ask with the id (design §6): the factory box, whose receipt
// alone holds it, for at most MAKER_MAX_DAYS. A box provisioned again (a new maker
// acceptance for the same serial) that holds a live appliance key keeps it: the key moves
// to the new record (same license_id), and the box gets a new one only when it holds none.
// A record for another serial never takes it (403 maker_serial). A record that ever held a
// key (license_makers) never issues or receives another (403 maker_spent): the one a box
// provisioned again leaves behind holds nothing, and its id is still in the box's old receipt.
// The key's first issue, and a move, answer a new link secret (the header); the same record
// asking again gets the key without one. Not a new one: the maker id is in the box's receipt
// for MAKER_MAX_DAYS, where the box's agent can read it, and a secret minted for whoever
// asks would let that agent link the box to any acceptance (POST /api/license/link). Nor the
// old one, of which only the hash is kept. A box that lost the answer before it wrote the
// secret is provisioned again (a move mints one), or linked by hand.
async function applianceLicense(env, sig, id, device, now) {
  if (!MAKER_ID.test(id)) return fail(400, "bad_request", "maker_id: the factory install record's id, maker- and 24 characters");
  const maker = await env.DB.prepare("SELECT created_at, revoked_at FROM maker_acceptances WHERE id = ?1").bind(id).first();
  const st = makerState(env, maker, now);
  if (st.refuse) return st.refuse;
  const find = () => env.DB.prepare("SELECT * FROM licenses WHERE maker_id = ?1").bind(id).first();
  let row = await find();
  for (let i = 0; !row && i < TRIES; i++) {
    // A new link secret for each write: the one that lands is answered, once.
    const moving = await newLinkSecret();
    // Whether the key moved is the row the move returns, never meta.changes: D1 counts its
    // triggers' rows there too, and a move fires licenses_maker_update (2 for 1 move).
    const moved = await env.DB.prepare(LICENSE_SQL.applianceMove).bind(id, sig.kid, iso(now), device, moving.hash).first();
    if (moved) {
      row = await find();
      // Still under this record, so still this secret: a later move would have changed both.
      if (row?.device === device) return json(200, { ...(await licenseDoc(sig, payloadOf(row, sig.kid))), link_secret: moving.secret });
      continue;   // moved on to a newer record meanwhile: look again
    }
    const fresh = { license_id: newLicenseId(), tier: "appliance", device, issued_at: now, engine_major: sig.major };
    const issuing = await newLinkSecret();
    await env.DB.prepare(LICENSE_SQL.applianceInsert)
      .bind(fresh.license_id, device, sig.kid, sig.major, now, id, iso(now), issuing.hash).run();
    row = await find();
    if (row?.license_id === fresh.license_id) {
      return json(200, { ...(await licenseDoc(sig, payloadOf(fresh, sig.kid))), link_secret: issuing.secret });
    }
    // Another request for this maker acceptance wrote its key first: answer as for that one.
    if (row) break;
    if (await deviceRevoked(env, device)) return fail(403, "revoked", REVOKED_DEVICE);
    // The device holds a live appliance key that did not move: under another box's record (a
    // swapped module or serial, or a made-up record: staff release the old key), or under a
    // newer record of this box (it was provisioned again since). Nothing is written.
    const held = await env.DB.prepare(LICENSE_SQL.applianceHeld).bind(id, device).first();
    if (held?.serial === 1) {
      return fail(403, "maker_serial", `this device's license key belongs to another box's factory install record: contact ${CONTACT}`);
    }
    if (held?.newer === 1) {
      return fail(409, "maker_superseded", `this box's license key belongs to a newer factory install record than this one: contact ${CONTACT}`);
    }
    // This record held a key once, which moved on to a newer record of its box: it gets no other.
    if ((await env.DB.prepare(LICENSE_SQL.spent).bind(id).first()).r === 1) {
      return fail(403, "maker_spent", `this factory install record's license key moved to a newer record of its box; it gets no other: contact ${CONTACT}`);
    }
  }
  if (!row) return CONFLICT();
  if (row.device !== device) {
    return fail(403, "maker_device", `this factory install record already has a license key, for another device: contact ${CONTACT}`);
  }
  if (row.revoked_at) return fail(403, "revoked", REVOKED_KEY);
  return resign(env, sig, row, now);
}

// A renewal, with the license id from the box's license.json and the device it is bound to.
// Either is on the box's key file, which only works on that device anyway: what a renewal
// returns is useful nowhere else. The key's record must still stand (not revoked or
// released; for a personal key, its acceptance on record, not revoked and of the current
// license (409 eula_changed, as for a new key); the cap again,
// which an unexpired key passes, as its device is already counted). The license id stays: a revocation reaches
// every renewal of it.
async function renewLicense(env, sig, id, device, now) {
  if (!LICENSE_ID.test(id)) return fail(400, "bad_request", "license_id: the license_id of this box's license.json");
  const row = await env.DB.prepare("SELECT * FROM licenses WHERE license_id = ?1").bind(id).first();
  if (!row) return fail(404, "unknown_license", "no license key is recorded under this id: run the installer again to get one");
  if (row.revoked_at) return fail(403, "revoked", REVOKED_KEY);
  if (row.device !== device) return fail(403, "device_mismatch", "this license key is bound to another device");
  if (row.released_at) return fail(403, "released", RELEASED_KEY);
  if (row.tier === "personal") {
    const acc = await env.DB.prepare(
      "SELECT channel, eula_version, eula_sha256, revoked_at FROM acceptances WHERE id = ?1").bind(row.acceptance_id).first();
    if (!acc) return fail(404, "unknown_acceptance", "the acceptance this key was issued under is no longer on record: run the installer again to accept the license");
    if (acc.revoked_at) return fail(403, "revoked", `this acceptance was revoked: contact ${CONTACT}`);
    // Of the current license, as a new key's (the owner's decision): after a license change
    // the box keeps the key it has (to its expiry, then the engine's 30-day grace) while
    // teaport has the license accepted again; that acceptance renews it.
    const stale = await eulaRefusal(env, acc, now);
    if (stale) return stale;
    // The major version it was issued for: a renewal never moves a box to keys its engine refuses.
    return renewPersonal(env, sig, { id, acc: row.acceptance_id, device, major: row.engine_major }, now);
  }
  if (row.tier === "appliance") {
    // Not the maker acceptance's MAKER_MAX_DAYS: an appliance key outlives its factory record.
    const maker = row.maker_id
      ? await env.DB.prepare("SELECT revoked_at FROM maker_acceptances WHERE id = ?1").bind(row.maker_id).first() : null;
    if (maker?.revoked_at) return fail(403, "revoked", `this box's factory install record was revoked: contact ${CONTACT}`);
    return resign(env, sig, row, now);
  }
  return fail(403, "commercial", `a commercial license key is renewed by Teaspoon AI, not here: contact ${CONTACT}`, {}, { contact: CONTACT });
}

async function license(request, env, now) {
  const b = await body(request);
  if (!b) return fail(400, "bad_request", "expected a JSON object of at most 4 KB");
  const given = ["acceptance_id", "maker_id", "license_id"].filter((k) => b[k] !== undefined);
  if (given.length !== 1 || typeof b[given[0]] !== "string") {
    return fail(400, "bad_request", "one of acceptance_id (personal use), maker_id (a factory install) or license_id (a renewal), with device");
  }
  if (typeof b.device !== "string" || !TPDEV2.test(b.device)) {
    return fail(400, "bad_request", "device: this box's, from `voxtral --device-id`: tpdev2- and 32 lowercase hex digits");
  }
  // Before any lookup or write: unable to sign, it records nothing.
  const sig = await licenseSigner(env);
  if (!sig) return fail(503, "license_unavailable", "the license server cannot issue license keys now: try again later");
  const id = b[given[0]];
  if (given[0] === "acceptance_id") return personalLicense(env, sig, id, b.device, now);
  if (given[0] === "maker_id") return applianceLicense(env, sig, id, b.device, now);
  return renewLicense(env, sig, id, b.device, now);
}

// --- /api/license/link: an appliance key's owner (teaport#465) -------------------------------

// A refusal before the link secret is proven: 403, the same for a key not on record, one that
// is not an appliance key, one bound to another device, one with no secret (issued before
// migrations/0005) and a secret that is missing or does not match, so the answer says nothing
// about the key's records to whoever has only the public values (the key file's license_id
// and device).
const BAD_LINK = () => fail(403, "bad_link_secret", `this box's link secret does not match its license key: contact ${CONTACT}`);

// How long a handover's previous secret stays valid (link_secret_prev_expires): long enough
// for the box's confirm, sent at once, and its retries (the box's timer, every 15 minutes),
// a box unplugged mid-handover and plugged in the next day included.
export const PREV_SECS = 24 * 3600;

// An end time (ISO 8601, UTC, as the Worker and the runbook write it) that is past at <now>,
// or that is not one: an empty or unparseable end never means "no end".
function expired(end, now) {
  if (typeof end !== "string" || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,3})?Z$/.test(end)) return true;
  const t = Date.parse(end);
  return !(Number.isFinite(t) && t / 1000 > now);
}

// Constant-time comparison of two lowercase hex digests of the same length.
function sameHex(a, b) {
  if (typeof a !== "string" || typeof b !== "string" || a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

// The owner's acceptance, from the box's setup, recorded against the box's appliance key. Who
// may: the box itself, which alone holds the link secret (root's file; the key file holds
// none). Checked in this order, so that nothing about the key's records or the acceptance is
// told to a request without it: the request's shape alone (400, no lookup); then the key on
// record, an appliance key, bound to <device>, its secret's hash (constant time), all one
// answer (BAD_LINK); then the key neither revoked nor released; then the
// acceptance, as /api/token checks it (on record, not revoked, of its channel's current
// license), unless it is the acceptance already linked: that changes nothing (changed: false,
// whatever has happened to the license since); one to
// another moves it (a resale: the new owner sets the box up). Written in one statement that
// checks the key and the hash again, so a move meanwhile (a new secret) leaves it unlinked.
// Nothing is logged, and the answer carries neither secret nor email.
async function link(request, env, now) {
  const b = await body(request);
  if (!b) return fail(400, "bad_request", "expected a JSON object of at most 4 KB");
  for (const k of ["acceptance_id", "license_id", "device"]) {
    if (typeof b[k] !== "string") return fail(400, "bad_request", "acceptance_id, license_id and device, each a string, with link_secret");
  }
  if (MAKER_ID.test(b.acceptance_id)) return fail(400, "bad_request", "acceptance_id: the owner's acceptance, not a factory install record");
  if (!/^[A-Za-z0-9_-]{8,64}$/.test(b.acceptance_id)) return fail(400, "bad_request", "acceptance_id: the id the owner's acceptance was recorded under");
  if (!LICENSE_ID.test(b.license_id)) return fail(400, "bad_request", "license_id: the license_id of this box's license.json");
  if (!TPDEV2.test(b.device)) return fail(400, "bad_request", "device: this box's, from its license.json: tpdev2- and 32 lowercase hex digits");
  // No secret, or one that is not 32 bytes of base64url, is a wrong one: 403, as for one
  // that does not match (a request with only the public values is refused as such).
  let raw = null;
  if (typeof b.link_secret === "string" && LINK_SECRET.test(b.link_secret)) {
    try { raw = unb64url(b.link_secret); } catch { raw = null; }
  }
  const given = raw && raw.length === LINK_SECRET_BYTES ? await linkHash(raw) : null;
  for (let i = 0; i < TRIES; i++) {
    const row = await env.DB.prepare(
      "SELECT tier, device, acceptance_id, link_secret_hash, link_secret_prev_hash, link_secret_prev_expires, link_recovery_expires, revoked_at, released_at FROM licenses WHERE license_id = ?1").bind(b.license_id).first();
    // The secret is the current one, or the previous one while a handover is pending (the
    // box has not yet shown it holds the new one). One answer for every failure before the
    // secret is proven (BAD_LINK).
    const current = given !== null && sameHex(given, row?.link_secret_hash ?? "");
    // The previous one only until its end: a handover never confirmed lets it go then.
    const previous = given !== null && !current && sameHex(given, row?.link_secret_prev_hash ?? "")
      && !expired(row.link_secret_prev_expires, now);
    if (!row || row.tier !== "appliance" || row.device !== b.device || !row.link_secret_hash || !(current || previous)) return BAD_LINK();
    if (row.revoked_at) return fail(403, "revoked", REVOKED_KEY);
    if (row.released_at) return fail(403, "released", RELEASED_KEY);
    // A recovery code (set by hand: packaging/RELEASING.md) links only until it runs out.
    const recovery = current && row.link_recovery_expires !== null && row.link_recovery_expires !== undefined;
    if (recovery && expired(row.link_recovery_expires, now)) {
      return fail(403, "recovery_expired", `this box's recovery code has run out: ask ${CONTACT} for another`);
    }
    // Linked to this acceptance already: no acceptance checks. Before them, so a link whose
    // answer was lost, asked again after the license changed, hears that it is linked, not
    // 409 (on which the box would drop the owner's record).
    const same = row.acceptance_id === b.acceptance_id;
    if (!same) {
      const acc = await env.DB.prepare(
        "SELECT channel, eula_version, eula_sha256, revoked_at FROM acceptances WHERE id = ?1").bind(b.acceptance_id).first();
      if (!acc) return fail(404, "unknown_acceptance", "no acceptance is recorded under this id: accept the license again");
      if (acc.revoked_at) return fail(403, "revoked", `this acceptance was revoked: contact ${CONTACT}`);
      const stale = await eulaRefusal(env, acc, now);
      if (stale) return stale;
    }
    // The handover (the header). A handover is pending while link_secret_prev_expires is set.
    // The current secret with none pending rotates it: a new secret, the presented one kept
    // as the previous for PREV_SECS, a recovery code too (its own end goes: it now ends with
    // the confirm, or PREV_SECS, whichever comes first, so a lost answer can be asked again).
    // The current one with one pending confirms it: both go, nothing new. The previous one
    // again (the box never wrote the new one) mints another, the previous and its end kept.
    let next = null, cur = row.link_secret_hash, prev = row.link_secret_prev_hash, prevEnd = row.link_secret_prev_expires;
    const pending = prevEnd !== null && prevEnd !== undefined;
    if (current && !pending) {
      next = await newLinkSecret();
      [cur, prev, prevEnd] = [next.hash, row.link_secret_hash, iso(now + PREV_SECS)];
    } else if (current) {
      [prev, prevEnd] = [null, null];
    } else {
      next = await newLinkSecret();
      cur = next.hash;
    }
    const { meta } = await env.DB.prepare(LICENSE_SQL.link)
      .bind(b.license_id, b.acceptance_id, b.device, row.link_secret_hash, row.link_secret_prev_hash, cur, prev, prevEnd).run();
    if (meta.changes === 1) {
      return json(200, { license_id: b.license_id, linked: true, changed: !same, ...(next ? { link_secret: next.secret } : {}) });
    }
    // Changed under it (revoked, released, moved, or another handover meanwhile): look again.
  }
  return CONFLICT();
}

// --- /dl -----------------------------------------------------------------------------------

const DENIED = "This file downloads only after the Teaport Engine License is accepted: install with "
  + "the teaport installer, bash <(curl -fsSL https://get.teaspoon.tech/teaport)";

// Who may download: "ci" for CHECK_TOKEN, an acceptance id, "open" for no token while
// GATE is "open", or a Response refusing.
async function authorize(request, env, now) {
  const auth = request.headers.get("authorization");
  if (auth === null && env.GATE === "open") return "open";
  const m = /^Bearer ([A-Za-z0-9._~+/-]{1,2048}=*)$/.exec(auth ?? "");   // RFC 6750 token68
  if (!m) return fail(401, "license_not_accepted", DENIED, { "www-authenticate": "Bearer" });
  if (env.CHECK_TOKEN && await sameSecret(m[1], env.CHECK_TOKEN)) return "ci";
  const claims = await readToken(env, m[1], now);
  const bad = () => fail(401, "bad_token", "the download token is invalid or expired: run the installer again",
                         { "www-authenticate": "Bearer" });
  if (!claims || typeof claims.a !== "string") return bad();
  if (claims.k === "maker") {
    // No license to check: the maker accepted none. Its record must still be live.
    if (!MAKER_ID.test(claims.a)) return bad();
    const row = await env.DB.prepare("SELECT created_at, revoked_at FROM maker_acceptances WHERE id = ?1").bind(claims.a).first();
    const st = makerState(env, row, now, true);
    if (st.refuse) return st.refuse;
    return claims.a;
  }
  if (!CHANNELS.has(claims.c)) return bad();
  const row = await env.DB.prepare("SELECT revoked_at FROM acceptances WHERE id = ?1").bind(claims.a).first();
  if (!row) return fail(403, "unknown_acceptance", "this acceptance is no longer on record: run the installer again to accept the license");
  if (row.revoked_at) return fail(403, "revoked", "this acceptance was revoked: contact stefano@teaspoon.tech");
  const eula = await currentEula(env, claims.c, now * 1000);
  if (!eula || eula.version !== claims.v || eula.sha256 !== claims.s) {
    return fail(403, "eula_changed", "the license changed: run the installer again to read and accept it");
  }
  return claims.a;
}

// A single "bytes=" range of an object of <size> bytes: {offset, length}, null for none
// (or one this does not take, served whole as HTTP allows), or "unsatisfiable".
export function parseRange(header, size) {
  if (!header) return null;
  const m = /^bytes=(\d*)-(\d*)$/.exec(header.trim());
  if (!m || (m[1] === "" && m[2] === "")) return null;
  if (m[1] === "") {   // the last N bytes
    const n = Math.min(Number(m[2]), size);
    return n === 0 ? "unsatisfiable" : { offset: size - n, length: n };
  }
  const start = Number(m[1]);
  if (start >= size) return "unsatisfiable";
  const end = m[2] === "" ? size - 1 : Math.min(Number(m[2]), size - 1);
  if (end < start) return null;
  return { offset: start, length: end - start + 1 };
}

async function download(request, env, ctx, now, path) {
  const who = await authorize(request, env, now);
  if (who instanceof Response) return who;
  const key = path.slice(1);
  const head = await env.DIST.head(key);
  if (!head) return fail(404, "not_found", `no such file: ${path}`);
  const range = parseRange(request.headers.get("range"), head.size);
  // The object's own metadata first (its content type), then what this sets over it: an
  // object stored with a Cache-Control of its own must not make a gated file cacheable.
  const headers = new Headers();
  head.writeHttpMetadata(headers);
  headers.set("accept-ranges", "bytes");
  headers.set("cache-control", "private, no-store");
  headers.set("etag", head.httpEtag);
  if (who === "open") headers.set("x-teaport-gate", "open");
  const c = client(request);
  // A HEAD is never logged (docs/engine-license-data.md): only a GET sends the file.
  const log = (status) => request.method !== "HEAD" && ctx.waitUntil(env.DB.prepare(
    "INSERT INTO downloads (at, acceptance_id, key, range_start, status, ip, country) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)",
  ).bind(new Date(now * 1000).toISOString(), who, key, range && range !== "unsatisfiable" ? range.offset : null,
         status, c.ip, c.country).run().catch(() => {}));
  if (range === "unsatisfiable") {
    headers.set("content-range", `bytes */${head.size}`);
    log(416);
    return new Response(null, { status: 416, headers });
  }
  const status = range ? 206 : 200;
  headers.set("content-length", String(range ? range.length : head.size));
  if (range) headers.set("content-range", `bytes ${range.offset}-${range.offset + range.length - 1}/${head.size}`);
  if (request.method === "HEAD") return new Response(null, { status, headers });
  const obj = await env.DIST.get(key, range ? { range } : undefined);
  if (!obj) return fail(404, "not_found", `no such file: ${path}`);
  log(status);
  return new Response(obj.body, { status, headers });
}

// --- routing -------------------------------------------------------------------------------

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    const now = Math.floor(Date.now() / 1000);
    const path = url.pathname;
    if (path === "/api/accept" || path === "/api/token" || path === "/api/factory" || path === "/api/license"
        || path === "/api/license/link") {
      if (request.method !== "POST") return fail(405, "method_not_allowed", "POST only", { allow: "POST" });
      if (env.ACCEPT_LIMIT) {
        const { success } = await env.ACCEPT_LIMIT.limit({ key: client(request).ip || "unknown" });
        if (!success) return fail(429, "rate_limited", "too many requests: try again in a minute");
      }
      if (path === "/api/factory") return factory(request, env, now);
      if (path === "/api/license") return license(request, env, now);
      if (path === "/api/license/link") return link(request, env, now);
      return path === "/api/accept" ? accept(request, env, now) : token(request, env, now);
    }
    if (path.startsWith("/dl/engine/") || path.startsWith("/dl/models/")) {
      if (request.method !== "GET" && request.method !== "HEAD") {
        return fail(405, "method_not_allowed", "GET or HEAD only", { allow: "GET, HEAD" });
      }
      if (!GATED.test(path) || path.split("/").includes("..")) return fail(404, "not_found", `no such file: ${path}`);
      return download(request, env, ctx, now, path);
    }
    return fail(404, "not_found", `no such endpoint: ${path}`);
  },

  // Daily (wrangler.toml [triggers]): what is past RETENTION_DAYS goes.
  async scheduled(_event, env) {
    await expire(env, Math.floor(Date.now() / 1000));
  },
};

export async function expire(env, now) {
  const days = Number(env.RETENTION_DAYS || 0);
  if (!(days > 0)) return;
  const cutoff = new Date((now - days * 86400) * 1000).toISOString();
  // An acceptance's downloads go with it, however recent, so none outlive the row that
  // finds them (docs/engine-license-data.md: access and erasure). Downloads first, so the
  // subquery still sees the acceptances; a run cut short between the two finishes tomorrow.
  await env.DB.prepare(
    "DELETE FROM downloads WHERE at < ?1 OR acceptance_id IN (SELECT id FROM acceptances WHERE created_at < ?1)",
  ).bind(cutoff).run();
  await env.DB.prepare("DELETE FROM acceptances WHERE created_at < ?1").bind(cutoff).run();
  // The factory's (migrations/0003) the same way, apart, so the statements above never
  // depend on its table.
  await env.DB.prepare(
    "DELETE FROM downloads WHERE acceptance_id IN (SELECT id FROM maker_acceptances WHERE created_at < ?1)",
  ).bind(cutoff).run();
  await env.DB.prepare("DELETE FROM maker_acceptances WHERE created_at < ?1").bind(cutoff).run();
  // License keys (migrations/0004): a personal key's row once it has been expired that long.
  // Appliance and commercial keys never expire, so their rows stay: a renewal needs one, and
  // a revoked one must stay on the revocation list for as long as its key file can exist.
  await env.DB.prepare("DELETE FROM licenses WHERE tier = 'personal' AND expires_at < ?1")
    .bind(now - days * 86400).run();
}
