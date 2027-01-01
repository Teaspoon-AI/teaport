// POST /api/license (teaport#474): engine license keys, against the same fakes as
// index.test.mjs, with signing keys made here for each run (never a real one). The
// signatures are checked by OpenSSH's own `ssh-keygen -Y verify` where it is installed.
//
//   node --test worker/test/*.test.mjs   (from the repo root)
import { test, beforeEach } from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { createHash } from "node:crypto";
import worker, { LICENSE_SQL, LINK_SECRET_BYTES, PERSONAL_DAYS, PERSONAL_DEVICES, PREV_SECS, expire, resetCache } from "../src/index.js";
import { armor, jcs, parsePubkeyLine, parseSshsig, pubkeyBlob, signedData, sshsigBlob } from "../src/sshsig.js";
import { MIGRATIONS, SHA, asD1, bucket, d1, manifest } from "./fakes.mjs";

const KID = "prod-online-2026-12";
const PAYLOAD_KEYS = ["device", "engine_major", "expires_at", "issued_at", "kid", "license_id", "tier", "v"];

// A throwaway Ed25519 key: {pem (PKCS#8, as openssl genpkey writes it), line (OpenSSH), raw}.
async function makeKey(label = KID) {
  const k = await crypto.subtle.generateKey({ name: "Ed25519" }, true, ["sign", "verify"]);
  const der = Buffer.from(await crypto.subtle.exportKey("pkcs8", k.privateKey));
  const raw = new Uint8Array(await crypto.subtle.exportKey("raw", k.publicKey));
  const pem = `-----BEGIN PRIVATE KEY-----\n${der.toString("base64").match(/.{1,64}/g).join("\n")}\n-----END PRIVATE KEY-----\n`;
  return { pem, raw, line: `ssh-ed25519 ${Buffer.from(pubkeyBlob(raw)).toString("base64")} ${label}`, publicKey: k.publicKey };
}

const KEY = await makeKey();

let env;
const ctx = { waitUntil() {} };

beforeEach(() => {
  resetCache();
  env = {
    TOKEN_KEY: "test-token-key-0123456789abcdef-0123",
    FACTORY_TOKEN: "factory-station-token-0123456789",
    MAKER_MAX_DAYS: "14",
    LICENSE_SIGNING_KEY: KEY.pem,
    LICENSE_PUBKEY: KEY.line,
    LICENSE_KID: KID,
    LICENSE_ENGINE_MAJOR: "1",
    DIST: bucket(new Map()),
    PUBLIC: bucket(new Map([["manifest/stable.json", manifest()]])),
    DB: d1(),
  };
});

async function call(method, path, { body, headers = {} } = {}) {
  const init = { method, headers: { "cf-connecting-ip": "203.0.113.7", ...headers } };
  if (body !== undefined) init.body = typeof body === "string" ? body : JSON.stringify(body);
  return worker.fetch(new Request(`https://get.teaspoon.tech${path}`, init), env, ctx);
}

const ask = (body) => call("POST", "/api/license", { body });
const dev = (n) => `tpdev2-${n.toString(16).padStart(2, "0").repeat(16)}`;
const nowSecs = () => Math.floor(Date.now() / 1000);
const rows = () => env.DB.db.prepare("SELECT * FROM licenses ORDER BY rowid").all().map((r) => ({ ...r }));
const count = () => env.DB.db.prepare("SELECT count(*) AS n FROM licenses").get().n;

async function accepted(extra = {}) {
  const res = await call("POST", "/api/accept", { body: {
    eula_version: "1.0", eula_sha256: SHA, email: "ada@example.com", use: "personal",
    method: "tty", installer: "git:0123456789ab", ...extra } });
  assert.equal(res.status, 200, await res.clone().text());
  return (await res.json()).acceptance_id;
}

async function maker(serial = "cd".repeat(32)) {   // serial: the record's device_id (its serial's hash)
  const res = await call("POST", "/api/factory", { body: { device_id: serial, installer: "git:0123456789ab" },
                                                    headers: { authorization: `Bearer ${env.FACTORY_TOKEN}` } });
  assert.equal(res.status, 200, await res.clone().text());
  return (await res.json()).acceptance_id;
}

// A 200 license.json, its signature checked: {payload, signature}, and link_secret beside
// them when the answer has one (an appliance key's first issue, or a move).
async function issued(body, key = KEY) {
  const res = await ask(body);
  assert.equal(res.status, 200, await res.clone().text());
  const doc = await res.json();
  const keys = Object.keys(doc).sort();
  assert.ok(JSON.stringify(keys) === '["payload","signature"]' || JSON.stringify(keys) === '["link_secret","payload","signature"]',
            JSON.stringify(keys));
  if ("link_secret" in doc) assert.match(doc.link_secret, /^[A-Za-z0-9_-]{43}$/);
  await assertSigned(doc, key);
  return doc;
}

async function assertSigned(doc, key = KEY) {
  const blob = new Uint8Array(Buffer.from(doc.signature, "base64"));
  assert.equal(Buffer.from(blob).toString("base64"), doc.signature, "plain base64, no newlines");
  const p = parseSshsig(blob);
  assert.ok(p, "an SSHSIG blob");
  assert.deepEqual([p.namespace, p.hash], ["teaport-license", "sha512"]);
  assert.deepEqual(p.pub, key.raw, "the blob's public key is the signing key's");
  const data = await signedData("teaport-license", new TextEncoder().encode(jcs(doc.payload)));
  assert.ok(await crypto.subtle.verify("Ed25519", key.publicKey, p.sig, data), "Ed25519 over the SSHSIG signed data");
}

const err = async (res, status, error) => {
  const b = await res.json();
  assert.equal(res.status, status, JSON.stringify(b));
  assert.equal(b.error, error, JSON.stringify(b));
  return b;
};

// --- JCS and SSHSIG ------------------------------------------------------------------------

test("JCS: keys sorted by UTF-16 code units, no whitespace, JSON.stringify's escapes", () => {
  assert.equal(jcs({ v: 2, b: "x", a: 0 }), '{"a":0,"b":"x","v":2}');
  // UTF-16 order puts a surrogate pair (U+1F600: D83D DE00) before U+FB01, though its code
  // point is higher; "\u0080" after "z", "a" before "ab".
  assert.equal(jcs({ "ﬁ": 1, "\u{1f600}": 2, z: 3, "\u0080": 4, ab: 5, a: 6 }),
               '{"a":6,"ab":5,"z":3,"\u0080":4,"\u{1f600}":2,"ﬁ":1}');
  assert.equal(jcs({ s: 'q"\\\n\t\u0001\u007f é😀' }), '{"s":"q\\"\\\\\\n\\t\\u0001\u007f é😀"}');
  assert.equal(jcs({ n: { b: [1, "x"], a: 9007199254740991 } }), '{"n":{"a":9007199254740991,"b":[1,"x"]}}');
  for (const bad of [1.5, -1, -0, NaN, Infinity, 2 ** 53, true, null, undefined]) {
    assert.throws(() => jcs({ x: bad }), TypeError, String(bad));
  }
});

test("the OpenSSH public line is read strictly", async () => {
  assert.deepEqual(parsePubkeyLine(KEY.line), { raw: KEY.raw, label: KID });
  assert.deepEqual(parsePubkeyLine(`${KEY.line}\n`)?.label, KID);
  const b64 = KEY.line.split(" ")[1];
  for (const bad of ["", `ssh-ed25519 ${b64}`, `ssh-rsa ${b64} ${KID}`, `ssh-ed25519 ${b64.slice(0, -4)} ${KID}`,
                     `ssh-ed25519 ${Buffer.from(pubkeyBlob(new Uint8Array(31))).toString("base64")} ${KID}`, undefined]) {
    assert.equal(parsePubkeyLine(bad), null, String(bad));
  }
});

test("an SSHSIG blob is parsed back, and anything else is not", () => {
  const blob = sshsigBlob(KEY.raw, "teaport-license", new Uint8Array(64).fill(7));
  const p = parseSshsig(blob);
  assert.deepEqual([p.namespace, p.hash, p.sig.length], ["teaport-license", "sha512", 64]);
  assert.deepEqual(p.pub, KEY.raw);
  assert.equal(parseSshsig(blob.subarray(0, blob.length - 1)), null);
  assert.equal(parseSshsig(new Uint8Array([...blob, 0])), null);
  const v2 = blob.slice(); v2[9] = 2;
  assert.equal(parseSshsig(v2), null);
  assert.ok(armor(blob).split("\n").slice(1, -2).every((l) => l.length <= 70));
});

// --- personal keys -------------------------------------------------------------------------

test("a personal key: the payload's fields exactly, a year long, signed, and recorded against the acceptance", async () => {
  const acceptance_id = await accepted();
  const before = nowSecs();
  const { payload } = await issued({ acceptance_id, device: dev(1) });
  assert.deepEqual(Object.keys(payload).sort(), PAYLOAD_KEYS);
  assert.match(payload.license_id, /^TPL-[0-9ABCDEFGHJKMNPQRSTVWXYZ]{20}$/);
  assert.match(payload.license_id, /^[A-Z0-9][A-Z0-9-]{3,39}$/);
  assert.deepEqual([payload.v, payload.tier, payload.device, payload.engine_major, payload.kid],
                   [2, "personal", dev(1), 1, KID]);
  assert.ok(Number.isSafeInteger(payload.issued_at) && payload.issued_at >= before && payload.issued_at <= nowSecs());
  assert.equal(payload.expires_at, payload.issued_at + 365 * 86400);
  assert.equal(PERSONAL_DAYS, 365);
  const [row] = rows();
  assert.deepEqual([row.license_id, row.tier, row.device, row.kid, row.engine_major, row.issued_at, row.expires_at,
                    row.acceptance_id, row.maker_id, row.revoked_at],
                   [payload.license_id, "personal", dev(1), KID, 1, payload.issued_at, payload.expires_at,
                    acceptance_id, null, null]);
  assert.ok(!Object.values(row).includes("ada@example.com"), "no email in the licenses row");
});

test("ssh-keygen -Y verify takes the Worker's signature over JCS(payload)", async (t) => {
  if (spawnSync("ssh-keygen", ["-?"]).error) return t.skip("ssh-keygen is not installed: the interop check needs OpenSSH");
  const acceptance_id = await accepted();
  const doc = await issued({ acceptance_id, device: dev(1) });
  const dir = mkdtempSync(join(tmpdir(), "teaport-sshsig-"));
  try {
    writeFileSync(join(dir, "allowed_signers"), `${KID} ${KEY.line.split(" ").slice(0, 2).join(" ")}\n`);
    writeFileSync(join(dir, "msg"), jcs(doc.payload));
    writeFileSync(join(dir, "sig"), armor(new Uint8Array(Buffer.from(doc.signature, "base64"))));
    const verify = (ns, msg) => spawnSync("ssh-keygen", ["-Y", "verify", "-f", join(dir, "allowed_signers"), "-I", KID,
                                                         "-n", ns, "-s", join(dir, "sig")], { input: msg });
    const ok = verify("teaport-license", readFileSync(join(dir, "msg")));
    assert.equal(ok.status, 0, ok.stderr.toString() + ok.stdout.toString());
    assert.match(ok.stdout.toString(), /Good "teaport-license" signature for prod-online-2026-12/);
    // Another namespace, or one byte of the message changed, fails.
    assert.notEqual(verify("teaport-revocations-v1", readFileSync(join(dir, "msg"))).status, 0);
    assert.notEqual(verify("teaport-license", jcs({ ...doc.payload, expires_at: doc.payload.expires_at + 1 })).status, 0);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("a signature ssh-keygen -Y sign makes is parsed and verified as the Worker's would be", async (t) => {
  if (spawnSync("ssh-keygen", ["-?"]).error) return t.skip("ssh-keygen is not installed: the interop check needs OpenSSH");
  const dir = mkdtempSync(join(tmpdir(), "teaport-sshsig-"));
  try {
    const key = join(dir, "key");
    assert.equal(spawnSync("ssh-keygen", ["-q", "-t", "ed25519", "-N", "", "-C", "test", "-f", key]).status, 0);
    const msg = jcs({ v: 2, license_id: "TPL-TEST", tier: "personal" });
    writeFileSync(join(dir, "msg"), msg);
    const s = spawnSync("ssh-keygen", ["-Y", "sign", "-f", key, "-n", "teaport-license", join(dir, "msg")]);
    assert.equal(s.status, 0, s.stderr.toString());
    const armored = readFileSync(join(dir, "msg.sig"), "utf8");
    const lines = armored.trim().split("\n");
    assert.deepEqual([lines[0], lines.at(-1)], ["-----BEGIN SSH SIGNATURE-----", "-----END SSH SIGNATURE-----"]);
    assert.ok(lines.slice(1, -1).every((l) => l.length <= 70));
    const blob = new Uint8Array(Buffer.from(lines.slice(1, -1).join(""), "base64"));
    const p = parseSshsig(blob);
    assert.deepEqual([p?.namespace, p?.hash], ["teaport-license", "sha512"]);
    const pub = parsePubkeyLine(readFileSync(`${key}.pub`, "utf8"));
    assert.deepEqual(p.pub, pub.raw);
    const vk = await crypto.subtle.importKey("raw", pub.raw, { name: "Ed25519" }, false, ["verify"]);
    assert.ok(await crypto.subtle.verify("Ed25519", vk, p.sig, await signedData("teaport-license", new TextEncoder().encode(msg))));
    // The same blob layout the Worker builds, byte for byte.
    assert.deepEqual(sshsigBlob(p.pub, "teaport-license", p.sig), blob);
    assert.equal(armor(blob), armored);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("the same device asking again gets the same key, another year, and is counted once", async () => {
  const acceptance_id = await accepted();
  const first = (await issued({ acceptance_id, device: dev(1) })).payload;
  env.DB.db.prepare("UPDATE licenses SET issued_at = issued_at - 1000, expires_at = expires_at - 1000").run();
  for (let i = 0; i < PERSONAL_DEVICES + 1; i++) {
    const again = (await issued({ acceptance_id, device: dev(1) })).payload;
    assert.equal(again.license_id, first.license_id);
    assert.ok(again.expires_at >= first.expires_at);
  }
  // A later acceptance under the same address (the license changed, the receipt was lost)
  // finds it too, and the key follows the newer acceptance.
  const later = await accepted({ email: "  ADA@Example.COM " });
  assert.equal((await issued({ acceptance_id: later, device: dev(1) })).payload.license_id, first.license_id);
  assert.equal(count(), 1);
  assert.equal(rows()[0].acceptance_id, later);
});

test("the cap: 3 devices per email address; the 4th is refused with the licensing contact", async () => {
  const a = await accepted();
  for (let i = 1; i <= PERSONAL_DEVICES; i++) await issued({ acceptance_id: a, device: dev(i) });
  // Another acceptance of the same address, written differently, is the same person.
  const b = await accepted({ email: "Ada@EXAMPLE.com" });
  const body = await err(await ask({ acceptance_id: b, device: dev(4) }), 403, "device_cap");
  assert.match(body.message, /stefano@teaspoon\.tech/);
  assert.match(body.message, /may decline/);
  assert.equal(body.contact, "stefano@teaspoon.tech");
  assert.ok(!JSON.stringify(body).includes("ada@"), "the refusal names no address");
  assert.equal(count(), PERSONAL_DEVICES);
  // The devices already counted still get theirs; another address is not held up.
  for (let i = 1; i <= PERSONAL_DEVICES; i++) await issued({ acceptance_id: b, device: dev(i) });
  await issued({ acceptance_id: await accepted({ email: "grace@example.com" }), device: dev(4) });
});

test("expired and released personal keys and appliance keys do not count toward the cap; revoked ones do, until they expire", async () => {
  const a = await accepted();
  for (let i = 1; i <= PERSONAL_DEVICES; i++) await issued({ acceptance_id: a, device: dev(i) });
  await err(await ask({ acceptance_id: a, device: dev(4) }), 403, "device_cap");
  const ids = rows().map((r) => r.license_id);
  env.DB.db.prepare("UPDATE licenses SET expires_at = ? WHERE license_id = ?").run(nowSecs() - 1, ids[0]);
  await issued({ acceptance_id: a, device: dev(4) });                       // an expired one frees its slot
  await err(await ask({ acceptance_id: a, device: dev(5) }), 403, "device_cap");
  env.DB.db.prepare("UPDATE licenses SET released_at = 'now' WHERE license_id = ?").run(ids[1]);
  await issued({ acceptance_id: a, device: dev(5) });                       // so does a released one
  await err(await ask({ acceptance_id: a, device: dev(6) }), 403, "device_cap");
  env.DB.db.prepare("UPDATE licenses SET revoked_at = 'now', revoke_reason = 'abuse' WHERE license_id = ?").run(ids[2]);
  await err(await ask({ acceptance_id: a, device: dev(6) }), 403, "device_cap");   // a revoked one does not
  env.DB.db.prepare("UPDATE licenses SET expires_at = ? WHERE license_id = ?").run(nowSecs() - 1, ids[2]);
  await issued({ acceptance_id: a, device: dev(6) });                       // until it expires
  await err(await ask({ acceptance_id: a, device: dev(7) }), 403, "device_cap");
  // An appliance key on a box of the same person's counts for nothing.
  env.DB.db.prepare(`INSERT INTO licenses (license_id, tier, device, kid, engine_major, issued_at, acceptance_id, created_at, signed_at)
                     VALUES ('TPL-APPLIANCE', 'appliance', ?, ?, 1, 0, ?, 'x', 'x')`).run(dev(9), KID, a);
  await err(await ask({ acceptance_id: a, device: dev(7) }), 403, "device_cap");
  assert.deepEqual(rows().filter((r) => r.tier === "personal").map((r) => r.device), [1, 2, 3, 4, 5, 6].map(dev));
});

test("a revoked key stays revoked, whatever the email: its device gets no key, by acceptance or renewal, until it is released", async () => {
  const acceptance_id = await accepted();
  const first = (await issued({ acceptance_id, device: dev(1) })).payload;
  // Another person's key on the same device (a box sold on) before the revocation.
  const grace = await accepted({ email: "grace@example.com" });
  const theirs = (await issued({ acceptance_id: grace, device: dev(1) })).payload;
  env.DB.db.prepare("UPDATE licenses SET revoked_at = 'now' WHERE license_id = ?").run(first.license_id);
  await err(await ask({ acceptance_id, device: dev(1) }), 403, "revoked");
  await err(await ask({ license_id: first.license_id, device: dev(1) }), 403, "revoked");
  // Under any other address: the same one written otherwise, plus-addressed, or unrelated.
  for (const email of ["ADA@example.com", "ada+x@example.com", "someone@example.org"]) {
    const b = await err(await ask({ acceptance_id: await accepted({ email }), device: dev(1) }), 403, "revoked");
    assert.match(b.message, /stefano@teaspoon\.tech/);
  }
  // The other key on that device no longer renews, nor is asked for again.
  await err(await ask({ license_id: theirs.license_id, device: dev(1) }), 403, "revoked");
  await err(await ask({ acceptance_id: grace, device: dev(1) }), 403, "revoked");
  assert.equal(count(), 2);
  // This person's other devices are not held up (the revoked key counts until it expires).
  await issued({ acceptance_id, device: dev(2) });
  // Releasing the revoked row lifts it: the device may get a key again.
  env.DB.db.prepare("UPDATE licenses SET released_at = 'now' WHERE license_id = ?").run(first.license_id);
  await issued({ license_id: theirs.license_id, device: dev(1) });
  await issued({ acceptance_id: await accepted({ email: "someone@example.org" }), device: dev(1) });
});

test("a revoked appliance or commercial key bars its device from a personal key too, until released", async () => {
  // Appliance: a box whose key was revoked (stolen, say) does not switch to a personal key.
  const maker_id = await maker();
  const { license_id } = (await issued({ maker_id, device: dev(7) })).payload;
  env.DB.db.prepare("UPDATE licenses SET revoked_at = 'now', revoke_reason = 'stolen' WHERE license_id = ?").run(license_id);
  for (const email of ["ada@example.com", "someone@example.org"]) {
    await err(await ask({ acceptance_id: await accepted({ email }), device: dev(7) }), 403, "revoked");
  }
  await err(await ask({ license_id, device: dev(7) }), 403, "revoked");
  // Commercial (recorded by hand): the same.
  env.DB.db.prepare(`INSERT INTO licenses (license_id, tier, device, kid, engine_major, issued_at, created_at, signed_at, revoked_at)
                     VALUES ('TS-2026-0042', 'commercial', ?, 'license-offline-2026-12', 1, 0, 'x', 'x', 'now')`).run(dev(8));
  await err(await ask({ acceptance_id: await accepted(), device: dev(8) }), 403, "revoked");
  assert.equal(rows().filter((r) => r.tier === "personal").length, 0);
  // Releasing the row lifts the bar.
  env.DB.db.prepare("UPDATE licenses SET released_at = 'now'").run();
  const a = await accepted();
  assert.equal((await issued({ acceptance_id: a, device: dev(7) })).payload.tier, "personal");
  assert.equal((await issued({ acceptance_id: a, device: dev(8) })).payload.tier, "personal");
  // An unrevoked appliance key bars nothing.
  await issued({ maker_id: await maker(), device: dev(9) });
  await issued({ acceptance_id: a, device: dev(9) });
});

test("a device with a revoked personal key gets no appliance key, nor renews one, until released", async () => {
  const a = await accepted();
  const { license_id: personal } = (await issued({ acceptance_id: a, device: dev(7) })).payload;
  // An appliance key already on the box, then its personal key revoked.
  const [m1, m2] = await makers(600, 60);   // m2: the box provisioned again, later
  const { license_id: appliance } = (await issued({ maker_id: m1, device: dev(7) })).payload;
  env.DB.db.prepare("UPDATE licenses SET revoked_at = 'now' WHERE license_id = ?").run(personal);
  await err(await ask({ license_id: appliance, device: dev(7) }), 403, "revoked");   // no renewal
  await err(await ask({ maker_id: m1, device: dev(7) }), 403, "revoked");             // nor asked again
                                                                                       // nor under a new record
  await err(await ask({ maker_id: m2, device: dev(7) }), 403, "revoked");
  assert.equal(rows().filter((r) => r.tier === "appliance").length, 1);
  // Releasing the revoked row lifts it, on every path.
  env.DB.db.prepare("UPDATE licenses SET released_at = 'now' WHERE license_id = ?").run(personal);
  await issued({ license_id: appliance, device: dev(7) });
  await issued({ maker_id: m1, device: dev(7) });
  // m2 is the box provisioned again: its key moves there.
  assert.equal((await issued({ maker_id: m2, device: dev(7) })).payload.license_id, appliance);
});

test("a revoked acceptance revokes its personal keys: no renewal, and accepting again brings back neither them nor a new cap", async () => {
  const a = await accepted();
  const p = (await issued({ acceptance_id: a, device: dev(1) })).payload;
  for (let i = 2; i <= PERSONAL_DEVICES; i++) await issued({ acceptance_id: a, device: dev(i) });
  env.DB.db.prepare("UPDATE acceptances SET revoked_at = 'now' WHERE id = ?").run(a);
  await err(await ask({ license_id: p.license_id, device: dev(1) }), 403, "revoked");
  const b = await accepted();   // the same address accepts again
  const again = await err(await ask({ acceptance_id: b, device: dev(1) }), 403, "revoked");
  assert.match(again.message, /stefano@teaspoon\.tech/);
  await err(await ask({ license_id: p.license_id, device: dev(1) }), 403, "revoked");
  // Its keys still count, until they expire: no new device meanwhile.
  for (let i = 4; i <= 7; i++) await err(await ask({ acceptance_id: b, device: dev(i) }), 403, "device_cap");
  env.DB.db.prepare("UPDATE licenses SET expires_at = ? WHERE acceptance_id = ?").run(nowSecs() - 1, a);
  for (let i = 4; i < 4 + PERSONAL_DEVICES; i++) await issued({ acceptance_id: b, device: dev(i) });
  await err(await ask({ acceptance_id: b, device: dev(1) }), 403, "revoked");   // the old devices stay refused
  assert.equal(count(), 2 * PERSONAL_DEVICES);
});

test("a key that changes between a refused write and its reason is asked again, then 409", async () => {
  const acceptance_id = await accepted();
  const { license_id } = (await issued({ acceptance_id, device: dev(1) })).payload;
  // A D1 whose writes are refused, as if each lost to a row that was gone by the re-read.
  const real = env.DB;
  const writes = [];
  env.DB = { db: real.db, prepare(sql) {
    const st = real.prepare(sql);
    if (!/^\s*(INSERT|UPDATE)( OR IGNORE)? (INTO )?licenses\b/.test(sql)) return st;
    // refused: run() changes nothing, and a write read with first() (a move's RETURNING) returns no row
    return { bind(...a) { st.bind(...a); return this; },
             async run() { writes.push(sql); return { success: true, meta: { changes: 0 } }; },
             async first() { writes.push(sql); return null; } };
  } };
  await err(await ask({ acceptance_id, device: dev(2) }), 409, "conflict");
  assert.equal(writes.length, 3);
  writes.length = 0;
  await err(await ask({ license_id, device: dev(1) }), 409, "conflict");
  assert.equal(writes.length, 3);
  env.DB = real;
  assert.equal(count(), 1);
  // Gone for real: unknown, not device_cap.
  env.DB.db.exec("DELETE FROM licenses");
  await err(await ask({ license_id, device: dev(1) }), 404, "unknown_license");
});

test("a move refused at every try is asked again, then 409, and answers no secret", async () => {
  const [m1, m2] = await makers(600, 60);   // m2: the box provisioned again, later
  const first = await issued({ maker_id: m1, device: dev(7) });
  const real = env.DB;
  const writes = [];
  env.DB = { db: real.db, prepare(sql) {
    const st = real.prepare(sql);
    if (!/^\s*(INSERT|UPDATE)( OR IGNORE)? (INTO )?licenses\b/.test(sql)) return st;
    // refused, as if each lost to another write: the move's RETURNING has no row, the insert no change
    return { bind(...a) { st.bind(...a); return this; },
             async run() { writes.push(sql); return { success: true, meta: { changes: 0 } }; },
             async first() { writes.push(sql); return null; } };
  } };
  const res = await ask({ maker_id: m2, device: dev(7) });
  env.DB = real;
  await err(res, 409, "conflict");
  assert.equal(writes.filter((w) => w === LICENSE_SQL.applianceMove).length, 3, "a move at every try");
  // Nothing moved: the key is still m1's, with m1's secret.
  const r = real.db.prepare("SELECT maker_id, link_secret_hash FROM licenses WHERE license_id = ?").get(first.payload.license_id);
  assert.equal(r.maker_id, m1);
  assert.equal(r.link_secret_hash, sha256hex(first.link_secret));
});

test("a released key frees its device: it renews no more, and the device may get a new key", async () => {
  const acceptance_id = await accepted();
  const first = (await issued({ acceptance_id, device: dev(1) })).payload;
  env.DB.db.prepare("UPDATE licenses SET released_at = 'now'").run();
  await err(await ask({ license_id: first.license_id, device: dev(1) }), 403, "released");
  const next = (await issued({ acceptance_id, device: dev(1) })).payload;
  assert.notEqual(next.license_id, first.license_id);
  assert.equal((await issued({ acceptance_id, device: dev(1) })).payload.license_id, next.license_id);   // and keeps that one
  assert.equal(count(), 2);
});

test("at the same moment, requests cannot pass the cap, nor give one device two keys", async () => {
  const a = await accepted();
  const res = await Promise.all([1, 2, 3, 4, 5, 6].map((i) => ask({ acceptance_id: a, device: dev(i) })));
  const bodies = await Promise.all(res.map((r) => r.json()));
  assert.deepEqual(res.map((r) => r.status).sort(), [200, 200, 200, 403, 403, 403]);
  assert.ok(bodies.filter((b) => b.error).every((b) => b.error === "device_cap"));
  assert.equal(count(), PERSONAL_DEVICES);
  for (const b of bodies.filter((x) => x.payload)) await assertSigned(b);
  const g = await accepted({ email: "grace@example.com" });
  const same = await Promise.all([1, 2, 3, 4].map(() => ask({ acceptance_id: g, device: dev(1) }).then((r) => r.json())));
  assert.equal(new Set(same.map((d) => d.payload.license_id)).size, 1);
  assert.equal(count(), PERSONAL_DEVICES + 1);
});

test("a licensed acceptance gets no key here: the refusal names the licensing contact", async () => {
  const acceptance_id = await accepted({ use: "licensed", license_id: "TS-2026-0042" });
  const b = await err(await ask({ acceptance_id, device: dev(1) }), 403, "licensed_use");
  assert.match(b.message, /stefano@teaspoon\.tech/);
  assert.equal(count(), 0);
});

test("the acceptance is checked as /api/token checks it: on record, not revoked, of the current license", async () => {
  const acceptance_id = await accepted();
  await err(await ask({ acceptance_id: "nosuchacceptance", device: dev(1) }), 404, "unknown_acceptance");
  await err(await ask({ acceptance_id: `maker-${"x".repeat(24)}`, device: dev(1) }), 400, "bad_request");
  env.PUBLIC.objects.set("manifest/stable.json", manifest("2.0", "d".repeat(64)));
  resetCache();
  const b = await err(await ask({ acceptance_id, device: dev(1) }), 409, "eula_changed");
  assert.equal(b.eula_version, "2.0");
  env.PUBLIC.objects.set("manifest/stable.json", manifest());
  resetCache();
  env.DB.db.prepare("UPDATE acceptances SET revoked_at = 'now'").run();
  await err(await ask({ acceptance_id, device: dev(1) }), 403, "revoked");
  assert.equal(count(), 0);
});

test("the request: exactly one id, and a tpdev2 device", async () => {
  const acceptance_id = await accepted();
  for (const bad of [{ device: dev(1) }, { acceptance_id, license_id: "TPL-X0000", device: dev(1) },
                     { acceptance_id }, { acceptance_id, device: "tpdev2-" + "AB".repeat(16) },
                     { acceptance_id, device: "tpdev1-" + "ab".repeat(16) }, { acceptance_id, device: "ab".repeat(16) },
                     { acceptance_id, device: dev(1) + "0" }, { acceptance_id, device: `${dev(1)}\n` },
                     { acceptance_id: 12345678, device: dev(1) }, { license_id: "tpl-lower", device: dev(1) },
                     { maker_id: "maker-short", device: dev(1) }]) {
    await err(await ask(bad), 400, "bad_request");
  }
  for (const raw of ["not json", "[]", JSON.stringify({ acceptance_id, device: dev(1), pad: "x".repeat(5000) })]) {
    await err(await call("POST", "/api/license", { body: raw }), 400, "bad_request");
  }
  assert.equal((await call("GET", "/api/license")).status, 405);
  assert.equal(count(), 0);
});

// --- appliance keys ------------------------------------------------------------------------

test("an appliance key: with the maker id, no expiry, recorded against the maker acceptance", async () => {
  const maker_id = await maker();
  const { payload } = await issued({ maker_id, device: dev(7) });
  assert.deepEqual(Object.keys(payload).sort(), PAYLOAD_KEYS.filter((k) => k !== "expires_at"));
  assert.deepEqual([payload.v, payload.tier, payload.device, payload.engine_major, payload.kid], [2, "appliance", dev(7), 1, KID]);
  const [row] = rows();
  assert.deepEqual([row.license_id, row.maker_id, row.first_maker_id, row.acceptance_id, row.expires_at],
                   [payload.license_id, maker_id, maker_id, null, null]);
});

test("one appliance key per maker acceptance: the same device gets it again, another is refused", async () => {
  const maker_id = await maker();
  const { link_secret, ...first } = await issued({ maker_id, device: dev(7) });
  assert.ok(link_secret, "the first issue answers a link secret");
  const again = await issued({ maker_id, device: dev(7) });
  assert.deepEqual(again, first, "the same terms, signed again (Ed25519 is deterministic), and no link secret");
  const b = await err(await ask({ maker_id, device: dev(8) }), 403, "maker_device");
  assert.match(b.message, /stefano@teaspoon\.tech/);
  // Asked at once, still one: the unique index holds it.
  const other = await maker();
  const docs = await Promise.all([1, 2, 3].map(() => ask({ maker_id: other, device: dev(9) }).then((r) => r.json())));
  assert.equal(new Set(docs.map((d) => d.payload.license_id)).size, 1);
  assert.equal(count(), 2);
  // A revoked one is not signed again.
  env.DB.db.prepare("UPDATE licenses SET revoked_at = 'now' WHERE maker_id = ?").run(maker_id);
  await err(await ask({ maker_id, device: dev(7) }), 403, "revoked");
});

test("the maker acceptance must be live: unknown, revoked or past MAKER_MAX_DAYS gets no key", async () => {
  await err(await ask({ maker_id: `maker-${"y".repeat(24)}`, device: dev(7) }), 404, "unknown_acceptance");
  const maker_id = await maker();
  env.DB.db.prepare("UPDATE maker_acceptances SET created_at = ?").run(new Date(Date.now() - 15 * 86400 * 1000).toISOString());
  await err(await ask({ maker_id, device: dev(7) }), 409, "maker_expired");
  env.DB.db.prepare("UPDATE maker_acceptances SET created_at = ?, revoked_at = 'now'").run(new Date().toISOString());
  await err(await ask({ maker_id, device: dev(7) }), 403, "revoked");
  await err(await ask({ acceptance_id: maker_id, device: dev(7) }), 400, "bad_request");
  assert.equal(count(), 0);
});

// --- renewals ------------------------------------------------------------------------------

test("a personal renewal: the same license id, a year from now, for the device it is bound to", async () => {
  const acceptance_id = await accepted();
  const first = (await issued({ acceptance_id, device: dev(1) })).payload;
  env.DB.db.prepare("UPDATE licenses SET issued_at = issued_at - 300 * 86400, expires_at = expires_at - 300 * 86400").run();
  env.LICENSE_ENGINE_MAJOR = "2";   // new keys are for 2; a renewal keeps its key's
  const renewed = (await issued({ license_id: first.license_id, device: dev(1) })).payload;
  assert.equal(renewed.license_id, first.license_id);
  assert.ok(renewed.issued_at >= first.issued_at);
  assert.equal(renewed.expires_at, renewed.issued_at + 365 * 86400);
  assert.equal(renewed.engine_major, 1);
  assert.deepEqual(Object.keys(renewed).sort(), PAYLOAD_KEYS);
  assert.equal(rows()[0].expires_at, renewed.expires_at);
  assert.equal(count(), 1);
  // A key expired (a box offline past its year) renews too, within the cap.
  env.DB.db.prepare("UPDATE licenses SET expires_at = ?").run(nowSecs() - 40 * 86400);
  await issued({ license_id: first.license_id, device: dev(1) });
});

test("a renewal is refused for another device, a revoked or unknown key, or an acceptance gone or revoked", async () => {
  const acceptance_id = await accepted();
  const { license_id } = (await issued({ acceptance_id, device: dev(1) })).payload;
  await err(await ask({ license_id, device: dev(2) }), 403, "device_mismatch");
  await err(await ask({ license_id: "TPL-NOSUCHLICENSE0000", device: dev(1) }), 404, "unknown_license");
  env.DB.db.prepare("UPDATE acceptances SET revoked_at = 'now'").run();
  await err(await ask({ license_id, device: dev(1) }), 403, "revoked");
  env.DB.db.exec("DELETE FROM acceptances");   // erased, or past its retention
  await err(await ask({ license_id, device: dev(1) }), 404, "unknown_acceptance");
  env.DB.db.prepare("UPDATE licenses SET revoked_at = 'now'").run();
  const b = await err(await ask({ license_id, device: dev(1) }), 403, "revoked");
  assert.match(b.message, /stefano@teaspoon\.tech/);
});

test("an expired key renewing is a device again: refused while 3 others hold keys", async () => {
  const a = await accepted();
  const { license_id } = (await issued({ acceptance_id: a, device: dev(1) })).payload;
  env.DB.db.prepare("UPDATE licenses SET expires_at = ?").run(nowSecs() - 1);
  for (let i = 2; i <= PERSONAL_DEVICES + 1; i++) await issued({ acceptance_id: a, device: dev(i) });
  await err(await ask({ license_id, device: dev(1) }), 403, "device_cap");
  const live = rows().filter((r) => r.license_id !== license_id);
  await issued({ license_id: live[0].license_id, device: live[0].device });   // an unexpired one is counted already
});

test("an appliance renewal signs the same terms under the current key, past MAKER_MAX_DAYS too", async () => {
  const maker_id = await maker();
  const first = (await issued({ maker_id, device: dev(7) })).payload;
  env.DB.db.prepare("UPDATE maker_acceptances SET created_at = '2020-01-01T00:00:00.000Z'").run();
  assert.deepEqual((await issued({ license_id: first.license_id, device: dev(7) })).payload, first);
  // Rotation: the Worker's key changes, every appliance key is signed again under it.
  const next = await makeKey("prod-online-2027-12");
  Object.assign(env, { LICENSE_SIGNING_KEY: next.pem, LICENSE_PUBKEY: next.line, LICENSE_KID: "prod-online-2027-12" });
  const rotated = (await issued({ license_id: first.license_id, device: dev(7) }, next)).payload;
  assert.deepEqual(rotated, { ...first, kid: "prod-online-2027-12" });
  assert.equal(rows()[0].kid, "prod-online-2027-12");
  await err(await ask({ license_id: first.license_id, device: dev(8) }), 403, "device_mismatch");
  env.DB.db.prepare("UPDATE maker_acceptances SET revoked_at = 'now'").run();
  await err(await ask({ license_id: first.license_id, device: dev(7) }), 403, "revoked");
});

test("a personal renewal needs an acceptance of the current license: 409 eula_changed, as a new key's, and nothing written", async () => {
  const a = await accepted();
  const { license_id } = (await issued({ acceptance_id: a, device: dev(1) })).payload;
  const appliance = (await issued({ maker_id: await maker(), device: dev(7) })).payload;
  const before = JSON.stringify(rows());
  env.PUBLIC.objects.set("manifest/stable.json", manifest("2.0", "d".repeat(64)));
  resetCache();
  const viaRenewal = await err(await ask({ license_id, device: dev(1) }), 409, "eula_changed");
  const viaAcceptance = await err(await ask({ acceptance_id: a, device: dev(1) }), 409, "eula_changed");
  assert.deepEqual(viaRenewal, viaAcceptance);
  assert.deepEqual([viaRenewal.eula_version, viaRenewal.eula_sha256], ["2.0", "d".repeat(64)]);
  assert.equal(JSON.stringify(rows()), before, "nothing written");
  // An appliance key comes with the box: its renewal is not tied to a license version.
  assert.equal((await issued({ license_id: appliance.license_id, device: dev(7) })).payload.license_id, appliance.license_id);
  // Accepted again (teaport asks), the same key renews, under the new acceptance.
  const b = await accepted({ eula_version: "2.0", eula_sha256: "d".repeat(64) });
  assert.equal((await issued({ acceptance_id: b, device: dev(1) })).payload.license_id, license_id);
  assert.equal((await issued({ license_id, device: dev(1) })).payload.license_id, license_id);
});

// Maker acceptances with created_at <secs> ago, so which is newer is set, not left to the clock.
async function makers(...ages) {
  return makersFor("cd".repeat(32), ...ages);
}

async function makersFor(serial, ...ages) {
  const ids = [];
  for (const age of ages) {
    const id = await maker(serial);
    env.DB.db.prepare("UPDATE maker_acceptances SET created_at = ? WHERE id = ?").run(new Date(Date.now() - age * 1000).toISOString(), id);
    ids.push(id);
  }
  return ids;
}

test("a box provisioned again keeps its appliance key: it moves to the new maker acceptance, same license id", async () => {
  const [m1, m2] = await makers(3600, 60);
  const first = (await issued({ maker_id: m1, device: dev(7) })).payload;
  const moved = (await issued({ maker_id: m2, device: dev(7) })).payload;
  assert.deepEqual(moved, first, "the same key, signed again");
  assert.deepEqual(rows().map((r) => [r.license_id, r.maker_id, r.first_maker_id]), [[first.license_id, m2, m1]]);   // first_maker_id stays
  // It never moves back to the older record, which gets no other key for the box.
  await err(await ask({ maker_id: m1, device: dev(7) }), 409, "maker_superseded");
  await issued({ maker_id: m2, device: dev(7) });
  await issued({ license_id: first.license_id, device: dev(7) });
  // Another box asking with a maker id that holds a key is still refused; a box with no key
  // gets one of its own.
  await err(await ask({ maker_id: m2, device: dev(8) }), 403, "maker_device");
  const [m3] = await makers(30);
  assert.notEqual((await issued({ maker_id: m3, device: dev(8) })).payload.license_id, first.license_id);
  assert.equal(count(), 2);
});

test("a key moves only to a record of the same box: another serial's record is refused, and the real box renews", async () => {
  const [real] = await makersFor("aa".repeat(32), 3600);
  const key = (await issued({ maker_id: real, device: dev(7) })).payload;
  // A made-up record for another serial (a leaked FACTORY_TOKEN), newer, with the box's tpdev2.
  const [fake] = await makersFor("ee".repeat(32), 0);
  const before = JSON.stringify(rows());
  const b = await err(await ask({ maker_id: fake, device: dev(7) }), 403, "maker_serial");
  assert.match(b.message, /stefano@teaspoon\.tech/);
  assert.equal(JSON.stringify(rows()), before, "nothing written: the key stays with the real record");
  // Revoking the made-up record (the leak's cleanup) leaves the real box alone.
  env.DB.db.prepare("UPDATE maker_acceptances SET revoked_at = 'now' WHERE id = ?").run(fake);
  assert.equal((await issued({ license_id: key.license_id, device: dev(7) })).payload.license_id, key.license_id);
  await issued({ maker_id: real, device: dev(7) });
  // The same serial provisioned again still moves it.
  const [again] = await makersFor("aa".repeat(32), 60);
  assert.equal((await issued({ maker_id: again, device: dev(7) })).payload.license_id, key.license_id);
  assert.equal(rows().find((r) => r.license_id === key.license_id).maker_id, again);
  // A swapped module or serial: staff release the old key, and the new record gets a new one.
  const [swapped] = await makersFor("ff".repeat(32), 30);
  await err(await ask({ maker_id: swapped, device: dev(7) }), 403, "maker_serial");
  env.DB.db.prepare("UPDATE licenses SET released_at = 'now' WHERE license_id = ?").run(key.license_id);
  assert.notEqual((await issued({ maker_id: swapped, device: dev(7) })).payload.license_id, key.license_id);
});

test("one new record asked from two boxes with keys: only its own box's key moves", async () => {
  const [a] = await makersFor("bb".repeat(32), 3600);
  const [c] = await makersFor("cc".repeat(32), 3600);
  const ka = (await issued({ maker_id: a, device: dev(10) })).payload;
  const kc = (await issued({ maker_id: c, device: dev(11) })).payload;
  const [fresh] = await makersFor("bb".repeat(32), 0);
  // The other box first: its key is another serial's, and stays.
  await err(await ask({ maker_id: fresh, device: dev(11) }), 403, "maker_serial");
  assert.equal((await issued({ maker_id: fresh, device: dev(10) })).payload.license_id, ka.license_id);
  // After: the record holds a key, for another device.
  await err(await ask({ maker_id: fresh, device: dev(11) }), 403, "maker_device");
  // Both at once: still only its own box's key moves, whichever comes first.
  const [later] = await makersFor("bb".repeat(32), -60);
  const res = await Promise.all([11, 10].map((d) => ask({ maker_id: later, device: dev(d) })));
  assert.equal(res[1].status, 200);
  assert.equal(res[0].status, 403);
  assert.ok(["maker_serial", "maker_device"].includes((await res[0].json()).error));
  assert.deepEqual(rows().map((r) => [r.license_id, r.maker_id]), [[ka.license_id, later], [kc.license_id, c]]);
});

test("a maker acceptance that ever held a key never issues or receives another", async () => {
  const [r1, r2, r3] = await makers(3600, 1800, 60);
  const key = (await issued({ maker_id: r1, device: dev(7) })).payload;
  const history = () => env.DB.db.prepare("SELECT maker_id, license_id FROM license_makers ORDER BY at, rowid").all().map((r) => ({ ...r }));
  assert.deepEqual(history(), [{ maker_id: r1, license_id: key.license_id }]);
  // The box provisioned again: the key moves to r2, and r1 holds nothing.
  assert.equal((await issued({ maker_id: r2, device: dev(7) })).payload.license_id, key.license_id);
  // r1's id is in the box's old receipt: whoever reads it gets no key for other hardware,
  // nor the box's own back.
  const before = JSON.stringify(rows());
  const b = await err(await ask({ maker_id: r1, device: dev(9) }), 403, "maker_spent");
  assert.match(b.message, /stefano@teaspoon\.tech/);
  await err(await ask({ maker_id: r1, device: dev(7) }), 409, "maker_superseded");
  // Again after a second move, r2 -> r3: r2, which got its key by a move, is spent too.
  assert.equal((await issued({ maker_id: r3, device: dev(7) })).payload.license_id, key.license_id);
  await err(await ask({ maker_id: r2, device: dev(9) }), 403, "maker_spent");
  await err(await ask({ maker_id: r1, device: dev(9) }), 403, "maker_spent");
  assert.equal(rows().filter((r) => r.tier === "appliance").length, 1);
  assert.equal(JSON.stringify(rows().map((r) => r.license_id)), JSON.stringify(JSON.parse(before).map((r) => r.license_id)));
  assert.deepEqual(history().map((r) => r.maker_id), [r1, r2, r3]);
  // Even released, a spent record gets no key: the box's next one comes under its next record.
  env.DB.db.prepare("UPDATE licenses SET released_at = 'now'").run();
  await err(await ask({ maker_id: r3, device: dev(7) }), 403, "released");     // r3 holds it, released
  await err(await ask({ maker_id: r2, device: dev(7) }), 403, "maker_spent");
  const [r4] = await makers(30);
  assert.notEqual((await issued({ maker_id: r4, device: dev(7) })).payload.license_id, key.license_id);
  // The history is written with the key's own write (a trigger), and kept: deleting a maker
  // acceptance (retention) leaves it.
  env.DB.db.prepare("DELETE FROM maker_acceptances WHERE id = ?").run(r1);
  assert.ok(history().some((r) => r.maker_id === r1));
});

test("a key moves only while it is live, and the device bar still holds", async () => {
  const [m1, m2, m3, m4] = await makers(400, 300, 200, 100);
  const first = (await issued({ maker_id: m1, device: dev(7) })).payload;
  // Released: the box has no live key, and gets a new one.
  env.DB.db.prepare("UPDATE licenses SET released_at = 'now'").run();
  const second = (await issued({ maker_id: m2, device: dev(7) })).payload;
  assert.notEqual(second.license_id, first.license_id);
  // Revoked: it does not move, and the box gets no other.
  env.DB.db.prepare("UPDATE licenses SET revoked_at = 'now' WHERE license_id = ?").run(second.license_id);
  await err(await ask({ maker_id: m3, device: dev(7) }), 403, "revoked");
  // A live key on a box whose personal key is revoked does not move either.
  env.DB.db.prepare("UPDATE licenses SET released_at = 'now' WHERE license_id = ?").run(second.license_id);
  const third = (await issued({ maker_id: m3, device: dev(7) })).payload;
  const a = await accepted();
  const { license_id: personal } = (await issued({ acceptance_id: a, device: dev(7) })).payload;
  env.DB.db.prepare("UPDATE licenses SET revoked_at = 'now' WHERE license_id = ?").run(personal);
  await err(await ask({ maker_id: m4, device: dev(7) }), 403, "revoked");
  assert.equal(rows().find((r) => r.license_id === third.license_id).maker_id, m3);
  // An older record past its retention (gone) counts as older.
  env.DB.db.prepare("UPDATE licenses SET released_at = 'now' WHERE license_id = ?").run(personal);
  env.DB.db.prepare("DELETE FROM maker_acceptances WHERE id = ?").run(m3);
  assert.equal((await issued({ maker_id: m4, device: dev(7) })).payload.license_id, third.license_id);
});

test("maker acceptances racing for one box's key: one key, under the newest, the unique index kept", async () => {
  const [m1, ...racers] = await makers(9000, 500, 400, 300, 200, 100);
  const newest = racers.at(-1);
  const first = (await issued({ maker_id: m1, device: dev(7) })).payload;
  // Oldest first (each newer one takes it on), then newest first (the older ones find it gone).
  const res = await Promise.all(racers.concat([...racers].reverse()).map((m) => ask({ maker_id: m, device: dev(7) })));
  const bodies = await Promise.all(res.map((r) => r.json()));
  for (const [i, r] of res.entries()) {
    assert.ok(r.status === 200 || (r.status === 409 && bodies[i].error === "maker_superseded"), JSON.stringify(bodies[i]));
  }
  assert.ok(bodies.filter((b) => b.payload).every((b) => b.payload.license_id === first.license_id));
  assert.deepEqual(rows().map((r) => [r.license_id, r.maker_id]), [[first.license_id, newest]]);
  const makersHeld = env.DB.db.prepare("SELECT maker_id, count(*) AS n FROM licenses GROUP BY maker_id").all();
  assert.ok(makersHeld.every((r) => r.n === 1));
});

test("a commercial key is renewed by hand, not here", async () => {
  env.DB.db.prepare(`INSERT INTO licenses (license_id, tier, device, kid, engine_major, issued_at, created_at, signed_at)
                     VALUES ('TS-2026-0042', 'commercial', ?, 'license-offline-2026-12', 1, 0, 'x', 'x')`).run(dev(3));
  const b = await err(await ask({ license_id: "TS-2026-0042", device: dev(3) }), 403, "commercial");
  assert.match(b.message, /stefano@teaspoon\.tech/);
});

// --- set up wrong ----------------------------------------------------------------------------

test("without the signing key, its public line, or with ones that do not match: 503, and nothing written", async () => {
  const acceptance_id = await accepted();
  const maker_id = await maker();
  const other = await makeKey();
  const snapshot = () => JSON.stringify(["acceptances", "maker_acceptances", "licenses"].map(
    (t) => env.DB.db.prepare(`SELECT * FROM ${t} ORDER BY rowid`).all()));
  const before = snapshot();
  for (const [k, v] of [["LICENSE_SIGNING_KEY", undefined], ["LICENSE_SIGNING_KEY", ""], ["LICENSE_PUBKEY", ""],
                        ["LICENSE_PUBKEY", undefined], ["LICENSE_SIGNING_KEY", other.pem], ["LICENSE_PUBKEY", other.line],
                        ["LICENSE_PUBKEY", KEY.line.replace(KID, "prod-online-2027-12")], ["LICENSE_KID", "another-label"],
                        ["LICENSE_KID", undefined], ["LICENSE_SIGNING_KEY", "-----BEGIN PRIVATE KEY-----\nnot a key\n-----END PRIVATE KEY-----\n"],
                        ["LICENSE_SIGNING_KEY", KEY.line], ["LICENSE_ENGINE_MAJOR", undefined], ["LICENSE_ENGINE_MAJOR", "0"],
                        ["LICENSE_ENGINE_MAJOR", "1.5"], ["LICENSE_ENGINE_MAJOR", "one"]]) {
    const saved = env[k];
    env[k] = v;
    for (const body of [{ acceptance_id, device: dev(1) }, { maker_id, device: dev(7) }, { license_id: "TPL-ANY00", device: dev(1) }]) {
      const b = await err(await ask(body), 503, "license_unavailable");
      assert.ok(!JSON.stringify(b).includes("PRIVATE"), "the refusal says nothing of the key");
    }
    env[k] = saved;
  }
  assert.equal(snapshot(), before);
  await issued({ acceptance_id, device: dev(1) });   // set up right again: it signs at once
});

test("the rate limit covers /api/license, before anything is read", async () => {
  env.ACCEPT_LIMIT = { async limit({ key }) { assert.equal(key, "203.0.113.7"); return { success: false }; } };
  const touched = [];
  env.DB = { prepare(sql) { touched.push(sql); throw new Error("D1 read after the rate limit"); } };
  env.PUBLIC = { async get(k) { touched.push(k); return null; }, async head(k) { touched.push(k); return null; } };
  const request = new Request("https://get.teaspoon.tech/api/license", {
    method: "POST", headers: { "cf-connecting-ip": "203.0.113.7" },
    body: JSON.stringify({ acceptance_id: "whatever0", device: dev(1) }) });
  await err(await worker.fetch(request, env, ctx), 429, "rate_limited");
  assert.equal(request.bodyUsed, false, "the body is not read");
  assert.deepEqual(touched, [], "neither D1 nor R2 is");
});

test("migration 0004 only adds: the tables before it keep their columns, and the Worker before it its statements", () => {
  const files = readdirSync(MIGRATIONS).filter((f) => f.endsWith(".sql")).sort();
  assert.deepEqual(files.slice(0, 5), ["0001_acceptances.sql", "0002_drop_acceptance_name.sql", "0003_factory.sql", "0004_licenses.sql",
                                       "0005_license_link.sql"]);
  const db = new DatabaseSync(":memory:");
  for (const f of files.slice(0, 3)) db.exec(readFileSync(new URL(f, MIGRATIONS), "utf8"));
  const shape = () => ["acceptances", "downloads", "maker_acceptances"].map((t) => db.prepare(`PRAGMA table_info(${t})`).all());
  const old = JSON.stringify(shape());
  db.exec(readFileSync(new URL(files[3], MIGRATIONS), "utf8"));
  assert.equal(JSON.stringify(shape()), old);
  // What the Worker before it writes and deletes still works, with licenses naming the rows.
  db.prepare(`INSERT INTO acceptances (id, created_at, channel, eula_version, eula_sha256, name, email, use_type, method, installer)
              VALUES ('a', '2020-01-01', 'stable', '1.0', 'x', '', 'ada@example.com', 'personal', 'tty', 'unknown')`).run();
  db.prepare(`INSERT INTO maker_acceptances (id, created_at, device_id, installer, mark) VALUES ('m', '2020-01-01', 'd', 'git:x', 'k')`).run();
  db.prepare(`INSERT INTO licenses (license_id, tier, device, kid, engine_major, issued_at, acceptance_id, maker_id, created_at, signed_at)
              VALUES ('TPL-A', 'appliance', 'tpdev2-x', 'k', 1, 0, 'a', 'm', 'x', 'x')`).run();
  db.exec("DELETE FROM acceptances WHERE created_at < '2021'; DELETE FROM maker_acceptances WHERE created_at < '2021'");
  assert.throws(() => db.prepare(`INSERT INTO licenses (license_id, tier, device, kid, engine_major, issued_at, maker_id, created_at, signed_at)
                                  VALUES ('TPL-B', 'appliance', 'tpdev2-y', 'k', 1, 0, 'm', 'x', 'x')`).run(), /UNIQUE/);
  assert.throws(() => db.prepare(`INSERT INTO licenses (license_id, tier, device, kid, engine_major, issued_at, created_at, signed_at)
                                  VALUES ('TPL-C', 'free', 'tpdev2-y', 'k', 1, 0, 'x', 'x')`).run(), /CHECK/);
});

test("the cap's statements, as the Worker runs them, start from the email index and never read every key", async () => {
  // Many people's keys, and no ANALYZE (D1 has no planner statistics): the plan must not
  // depend on them.
  const db = env.DB.db;
  const ins = db.prepare(`INSERT INTO acceptances (id, created_at, channel, eula_version, eula_sha256, name, email, use_type, method, installer)
                          VALUES (?, 'x', 'stable', '1.0', 'x', '', ?, 'personal', 'tty', 'unknown')`);
  const key = db.prepare(`INSERT INTO licenses (license_id, tier, device, kid, engine_major, issued_at, expires_at, acceptance_id, created_at, signed_at)
                          VALUES (?, 'personal', ?, 'k', 1, 0, 9999999999, ?, 'x', 'x')`);
  for (let i = 0; i < 500; i++) { ins.run(`acc${i}xxxxx`, `p${i}@example.com`); key.run(`TPL-${i}000`, dev(i % 250), `acc${i}xxxxx`); }
  assert.equal(db.prepare("SELECT count(*) AS n FROM sqlite_master WHERE name = 'sqlite_stat1'").get().n, 0);
  const args = { counted: ["acc1xxxxx", 0, dev(1)], held: ["acc1xxxxx", dev(1)], revoked: [dev(1)],
                 applianceInsert: ["TPL-NEWA", dev(1), KID, 1, 0, "maker-x", "x", "h"], resign: ["TPL-1000", KID, "x", dev(1)],
                 applianceMove: ["maker-x", KID, "x", dev(1), "h"], applianceHeld: ["maker-x", dev(1)],
                 spent: ["maker-x"], link: ["TPL-1000", "acc1xxxxx", dev(1), "h"],
                 insert: ["TPL-NEW0", dev(1), KID, 1, 0, 1, "acc1xxxxx", "x", 3],
                 renew: ["TPL-1000", "acc1xxxxx", 0, 1, 1, KID, "x", dev(1), 3] };
  assert.deepEqual(Object.keys(LICENSE_SQL).sort(), Object.keys(args).sort());
  for (const [name, sql] of Object.entries(LICENSE_SQL)) {
    const plan = db.prepare(`EXPLAIN QUERY PLAN ${sql}`).all(...args[name]).map((r) => r.detail);
    const text = plan.join("\n");
    assert.ok(!plan.some((d) => /^SCAN (l|licenses)\b/.test(d)), `${name} reads every key:\n${text}`);
    assert.ok(!plan.some((d) => /^SCAN a\b/.test(d)), `${name} reads every acceptance:\n${text}`);
    assert.ok(!plan.some((d) => /^SCAN d\b/.test(d)), `${name} reads every key:\n${text}`);
    if (!["revoked", "applianceInsert", "resign", "applianceMove", "applianceHeld", "spent", "link"].includes(name)) {
      assert.match(text, /SEARCH a USING INDEX acceptances_email_norm/, name);
      assert.match(text, /SEARCH l USING INDEX licenses_acceptance/, name);
    }
    // The device check, by the device's index: in the statements that write, and its own.
    if (["revoked", "insert", "renew", "applianceInsert", "resign", "applianceMove", "applianceHeld"].includes(name)) assert.match(text, /SEARCH d USING INDEX licenses_device \(device=\?\)/, name);
    else assert.doesNotMatch(text, /licenses_device/, name);
    // A maker acceptance's history, by license_makers' primary key.
    if (["spent", "applianceInsert", "applianceMove"].includes(name)) {
      assert.match(text, /SEARCH h USING (COVERING )?INDEX sqlite_autoindex_license_makers_1 \(maker_id=\?\)/, name);
    }
    assert.ok(!plan.some((d) => /^SCAN h\b/.test(d)), `${name} reads every maker history row:\n${text}`);
    // licenses_expires would be every live personal key (a SEARCH, not a SCAN, but as many rows).
    assert.doesNotMatch(text, /licenses_expires/, name);
  }
});

test("the retention cron deletes a personal key's row once it has been expired RETENTION_DAYS, never an appliance key's", async () => {
  const acceptance_id = await accepted();
  await issued({ acceptance_id, device: dev(1) });
  await issued({ maker_id: await maker(), device: dev(7) });
  const now = nowSecs();
  env.RETENTION_DAYS = "30";
  await expire(env, now + (365 + 29) * 86400);
  assert.deepEqual(rows().map((r) => r.tier), ["personal", "appliance"]);
  await expire(env, now + (365 + 31) * 86400);
  assert.deepEqual(rows().map((r) => r.tier), ["appliance"]);
  await expire(env, now + 100 * 365 * 86400);
  assert.deepEqual(rows().map((r) => r.tier), ["appliance"]);
});

// --- the link secret and POST /api/license/link (teaport#465) --------------------------------

const sha256hex = (b64u) => createHash("sha256").update(Buffer.from(b64u, "base64url")).digest("hex");
const linkCall = (body) => call("POST", "/api/license/link", { body });
const otherSecret = () => Buffer.from(crypto.getRandomValues(new Uint8Array(32))).toString("base64url");
const row = (license_id) => ({ ...env.DB.db.prepare("SELECT * FROM licenses WHERE license_id = ?").get(license_id) });

// A factory box: its maker acceptance and appliance key, {license_id, device, link_secret}.
async function applianceBox(device = dev(7), serial = "cd".repeat(32)) {
  const doc = await issued({ maker_id: await maker(serial), device });
  return { license_id: doc.payload.license_id, device, link_secret: doc.link_secret };
}

async function linked(body) {
  const res = await linkCall(body);
  assert.equal(res.status, 200, await res.clone().text());
  return res.json();
}

test("an appliance key's first issue answers a link secret, kept only as its SHA-256; asked again or renewed, none", async () => {
  const maker_id = await maker();
  const first = await issued({ maker_id, device: dev(7) });
  assert.equal(Buffer.from(first.link_secret, "base64url").length, LINK_SECRET_BYTES);
  assert.equal(LINK_SECRET_BYTES, 32);
  const r = row(first.payload.license_id);
  assert.equal(r.link_secret_hash, sha256hex(first.link_secret));
  assert.ok(!Object.values(r).includes(first.link_secret), "the secret itself is in no column");
  assert.ok(!JSON.stringify(env.DB.db.prepare("SELECT * FROM license_makers").all()).includes(first.link_secret));
  // The same record again, and a renewal: the key, no secret, and the hash unchanged.
  assert.ok(!("link_secret" in await issued({ maker_id, device: dev(7) })));
  assert.ok(!("link_secret" in await issued({ license_id: first.payload.license_id, device: dev(7) })));
  assert.equal(row(first.payload.license_id).link_secret_hash, r.link_secret_hash);
  // Personal keys have none.
  const p = await issued({ acceptance_id: await accepted(), device: dev(1) });
  assert.ok(!("link_secret" in p));
  assert.equal(row(p.payload.license_id).link_secret_hash, null);
  // Two boxes, two secrets.
  const other = await applianceBox(dev(8), "ee".repeat(32));
  assert.notEqual(other.link_secret, first.link_secret);
});

test("a link records the owner's acceptance against the appliance key; the same one again changes nothing; another moves it", async () => {
  const box = await applianceBox();
  const ada = await accepted();
  const { link_secret: next, ...first } = await linked({ acceptance_id: ada, ...box });
  assert.deepEqual(first, { license_id: box.license_id, linked: true, changed: true });
  assert.match(next, /^[A-Za-z0-9_-]{43}$/, "a new secret: every link rotates it");
  assert.equal(row(box.license_id).acceptance_id, ada);
  // The same acceptance again (here with the old secret: its handover is still pending)
  // changes no link.
  const { link_secret: _again, ...second } = await linked({ acceptance_id: ada, ...box });
  assert.deepEqual(second, { license_id: box.license_id, linked: true, changed: false });
  assert.equal(row(box.license_id).acceptance_id, ada);
  // A resale: the new owner's acceptance replaces the old link.
  const grace = await accepted({ email: "grace@example.com" });
  assert.equal((await linked({ acceptance_id: grace, ...box })).changed, true);
  assert.equal(row(box.license_id).acceptance_id, grace);
  // The key's terms and its other records are untouched, and it still renews.
  const r = row(box.license_id);
  assert.deepEqual([r.tier, r.device, r.revoked_at, r.released_at, r.expires_at], ["appliance", box.device, null, null, null]);
  await issued({ license_id: box.license_id, device: box.device });
});

test("a link with only the public values, or a wrong secret, gets 403 and writes nothing", async () => {
  const box = await applianceBox();
  const other = await applianceBox(dev(8), "ee".repeat(32));
  const acceptance_id = await accepted({ email: "mallory@example.com" });
  const before = JSON.stringify(rows());
  const { link_secret, ...pub } = box;
  for (const secret of [undefined, null, "", 12345, otherSecret(), other.link_secret, link_secret.slice(0, 42),
                        `${link_secret}A`, link_secret.replace(/^./, (c) => (c === "A" ? "B" : "A")), "!".repeat(43),
                        Buffer.from(link_secret, "base64url").toString("hex"), sha256hex(link_secret)]) {
    const body = { acceptance_id, ...pub, ...(secret === undefined ? {} : { link_secret: secret }) };
    const b = await err(await linkCall(body), 403, "bad_link_secret");
    assert.match(b.message, /stefano@teaspoon\.tech/);
  }
  // The secret is checked before the acceptance: a request without it learns nothing of it.
  await err(await linkCall({ ...pub, acceptance_id: "nosuchacceptance" }), 403, "bad_link_secret");
  assert.equal(JSON.stringify(rows()), before);
  await linked({ acceptance_id, ...box });   // the box itself can
});

test("the fake D1 counts a move's trigger row in meta.changes, as D1 does: a move is 2", async () => {
  // D1's meta.changes counts the rows a statement's triggers write too (a move once read
  // as "not moved" for it, and answered the moved key without its secret). The fake must
  // count the same way, or the tests pass where production fails.
  const db = d1();
  db.db.exec("INSERT INTO maker_acceptances (id, device_id, installer, created_at, mark) VALUES ('maker-a', 'aa', 'git:0', '2026-01-01T00:00:00Z', 'm'), ('maker-b', 'aa', 'git:0', '2026-01-02T00:00:00Z', 'm')");
  db.db.exec("INSERT INTO licenses (license_id, tier, device, kid, engine_major, issued_at, maker_id, first_maker_id, created_at, signed_at) VALUES ('lic-1', 'appliance', 'dev', 'k', 1, 0, 'maker-a', 'maker-a', 'x', 'x')");
  const { meta } = await db.prepare("UPDATE licenses SET maker_id = ?1 WHERE license_id = 'lic-1'").bind("maker-b").run();
  assert.equal(meta.changes, 2, "the key and its license_makers row");
});

test("a box provisioned again gets a new link secret: the old one gets 403 after the move, the new one links", async () => {
  const [m1, m2] = await makers(3600, 60);
  const first = await issued({ maker_id: m1, device: dev(7) });
  const ada = await accepted();
  const box = { license_id: first.payload.license_id, device: dev(7) };
  await linked({ acceptance_id: ada, ...box, link_secret: first.link_secret });
  const moved = await issued({ maker_id: m2, device: dev(7) });
  assert.equal(moved.payload.license_id, box.license_id, "the same key");
  assert.notEqual(moved.link_secret, first.link_secret);
  assert.equal(row(box.license_id).link_secret_hash, sha256hex(moved.link_secret));
  // The box's previous life's secret links nothing now, not even to its old owner.
  const grace = await accepted({ email: "grace@example.com" });
  await err(await linkCall({ acceptance_id: grace, ...box, link_secret: first.link_secret }), 403, "bad_link_secret");
  await err(await linkCall({ acceptance_id: ada, ...box, link_secret: first.link_secret }), 403, "bad_link_secret");
  assert.equal(row(box.license_id).acceptance_id, null, "the move unlinked the previous owner");
  assert.equal((await linked({ acceptance_id: grace, ...box, link_secret: moved.link_secret })).changed, true);
  assert.equal(row(box.license_id).acceptance_id, grace);
  // The older record asking again gets no secret (it gets no key at all).
  await err(await ask({ maker_id: m1, device: dev(7) }), 409, "maker_superseded");
});

test("the acceptance the box's setup sends (license_accept.py send(), the fixture) is taken, and links", async () => {
  // The exact body send() builds, which brain/tests/test_license_accept.py holds to the same
  // fixture: method tty (acceptances.method's CHECK takes tty or flag), installer "setup:" and
  // the brain's revision, the appliance serial's hash as device_id, personal use and no
  // license_id (the box's key is linked by the link alone, never by a field anyone can send).
  const body = JSON.parse(readFileSync(new URL("./fixtures/setup-accept.json", import.meta.url), "utf8"));
  env.PUBLIC.objects.set("manifest/stable.json", manifest(body.eula_version, body.eula_sha256));
  resetCache();
  const res = await call("POST", "/api/accept", { body });
  assert.equal(res.status, 200, await res.clone().text());
  const { acceptance_id } = await res.json();
  const a = { ...env.DB.db.prepare("SELECT method, installer, use_type, license_id, device_id, eula_version FROM acceptances WHERE id = ?").get(acceptance_id) };
  assert.deepEqual(a, { method: "tty", installer: body.installer, use_type: "personal", license_id: null,
                        device_id: body.device_id, eula_version: body.eula_version });
  assert.equal(ownerUse(acceptance_id).owner_use, body.owner_use);
  assert.ok(["personal", "business"].includes(body.owner_use));
  const box = await applianceBox();
  assert.equal((await linked({ acceptance_id, ...box })).changed, true);
});

test("a move to a newer maker record unlinks the previous owner; the next owner links", async () => {
  const [m1, m2] = await makers(3600, 60);
  const first = await issued({ maker_id: m1, device: dev(7) });
  const box = { license_id: first.payload.license_id, device: dev(7) };
  const ada = await accepted();
  await linked({ acceptance_id: ada, ...box, link_secret: first.link_secret });
  assert.equal(row(box.license_id).acceptance_id, ada);
  const moved = await issued({ maker_id: m2, device: dev(7) });
  assert.equal(row(box.license_id).acceptance_id, null);
  // A repeat of the same record (no move) leaves a link alone.
  const grace = await accepted({ email: "grace@example.com" });
  await linked({ acceptance_id: grace, ...box, link_secret: moved.link_secret });
  await issued({ maker_id: m2, device: dev(7) });
  await issued({ license_id: box.license_id, device: dev(7) });
  assert.equal(row(box.license_id).acceptance_id, grace);
});

test("the acceptance must be on record, not revoked, and of the current license", async () => {
  const box = await applianceBox();
  const acceptance_id = await accepted();
  const before = JSON.stringify(rows());
  await err(await linkCall({ ...box, acceptance_id: "nosuchacceptance0" }), 404, "unknown_acceptance");
  await err(await linkCall({ ...box, acceptance_id: `maker-${"x".repeat(24)}` }), 400, "bad_request");
  env.PUBLIC.objects.set("manifest/stable.json", manifest("2.0", "d".repeat(64)));
  resetCache();
  const b = await err(await linkCall({ ...box, acceptance_id }), 409, "eula_changed");
  assert.deepEqual([b.eula_version, b.eula_sha256], ["2.0", "d".repeat(64)]);
  env.PUBLIC.objects.set("manifest/stable.json", manifest());
  resetCache();
  env.DB.db.prepare("UPDATE acceptances SET revoked_at = 'now'").run();
  await err(await linkCall({ ...box, acceptance_id }), 403, "revoked");
  assert.equal(JSON.stringify(rows()), before);
  // A licensed acceptance (the appliance's own license id) links like any other.
  const licensed = await accepted({ use: "licensed", license_id: box.license_id });
  assert.equal((await linked({ ...box, acceptance_id: licensed })).changed, true);
});

test("the key must be an unrevoked, unreleased appliance key, on that device, with a secret", async () => {
  const box = await applianceBox();
  const acceptance_id = await accepted();
  // Before the secret is proven, every failure is the same answer: no oracle for the key's
  // records (an unknown key, another tier, another device), with the right secret or without.
  const personal = (await issued({ acceptance_id, device: dev(1) })).payload;
  const { link_secret, ...pub } = box;
  const same = [];
  for (const body of [{ acceptance_id, ...box, device: dev(8) }, { acceptance_id, ...pub, device: dev(8) },
                      { acceptance_id, ...box, license_id: "TPL-NOSUCHLICENSE0000" }, { acceptance_id, ...pub, license_id: "TPL-NOSUCHLICENSE0000" },
                      { acceptance_id, license_id: personal.license_id, device: dev(1), link_secret },
                      { acceptance_id, license_id: personal.license_id, device: dev(1) }, { acceptance_id, ...pub }]) {
    const res = await linkCall(body);
    same.push([res.status, await res.text()]);
  }
  assert.equal(new Set(same.map((x) => JSON.stringify(x))).size, 1, JSON.stringify(same));
  assert.equal(same[0][0], 403);
  assert.equal(JSON.parse(same[0][1]).error, "bad_link_secret");
  env.DB.db.prepare("UPDATE licenses SET revoked_at = 'now' WHERE license_id = ?").run(box.license_id);
  await err(await linkCall({ acceptance_id, ...box }), 403, "revoked");
  env.DB.db.prepare("UPDATE licenses SET revoked_at = NULL, released_at = 'now' WHERE license_id = ?").run(box.license_id);
  await err(await linkCall({ acceptance_id, ...box }), 403, "released");
  // A key issued before migration 0005 has no secret: it links only by hand.
  env.DB.db.prepare("UPDATE licenses SET released_at = NULL, link_secret_hash = NULL WHERE license_id = ?").run(box.license_id);
  await err(await linkCall({ acceptance_id, ...box }), 403, "bad_link_secret");
  assert.equal(row(box.license_id).acceptance_id, null);
  for (const bad of [{}, { ...box }, { acceptance_id, ...box, license_id: "tpl-lower" }, { acceptance_id, ...box, device: "ab".repeat(16) },
                     { acceptance_id: 12345678, license_id: box.license_id, device: box.device, link_secret: box.link_secret },
                     { acceptance_id: "short", ...box }]) {
    await err(await linkCall(bad), 400, "bad_request");
  }
  assert.equal((await call("GET", "/api/license/link")).status, 405);
});

test("a move between the check and the write leaves the key unlinked: its secret is no longer the box's", async () => {
  const [m1, m2] = await makers(3600, 60);
  const first = await issued({ maker_id: m1, device: dev(7) });
  const box = { license_id: first.payload.license_id, device: dev(7), link_secret: first.link_secret };
  const acceptance_id = await accepted();
  const real = env.DB;
  let moved = null;
  env.DB = { db: real.db, prepare(sql) {
    // The box provisioned again while the link is under way: just before its write.
    if (sql === LICENSE_SQL.link && !moved) {
      moved = "pending";
      return { bind(...a) { this.a = a; return this; },
               async run() { env.DB = real; moved = await issued({ maker_id: m2, device: dev(7) }); env.DB = wrapper; return real.prepare(sql).bind(...this.a).run(); } };
    }
    return real.prepare(sql);
  } };
  const wrapper = env.DB;
  await err(await linkCall({ acceptance_id, ...box }), 403, "bad_link_secret");
  env.DB = real;
  assert.equal(row(box.license_id).acceptance_id, null);
  assert.equal((await linked({ acceptance_id, ...box, link_secret: moved.link_secret })).changed, true);
});

test("the rate limit covers /api/license/link, before anything is read; the Worker logs nothing", async () => {
  const box = await applianceBox();
  const acceptance_id = await accepted();
  const logged = [];
  const saved = {};
  for (const k of ["log", "info", "warn", "error", "debug"]) { saved[k] = console[k]; console[k] = (...a) => logged.push(a); }
  try {
    await linked({ acceptance_id, ...box });
    await err(await linkCall({ acceptance_id, ...box, link_secret: otherSecret() }), 403, "bad_link_secret");
  } finally {
    Object.assign(console, saved);
  }
  assert.deepEqual(logged, []);
  env.ACCEPT_LIMIT = { async limit() { return { success: false }; } };
  const touched = [];
  env.DB = { prepare(sql) { touched.push(sql); throw new Error("D1 read after the rate limit"); } };
  const request = new Request("https://get.teaspoon.tech/api/license/link", {
    method: "POST", headers: { "cf-connecting-ip": "203.0.113.7" }, body: JSON.stringify({ acceptance_id, ...box }) });
  await err(await worker.fetch(request, env, ctx), 429, "rate_limited");
  assert.equal(request.bodyUsed, false);
  assert.deepEqual(touched, []);
});

test("migration 0005 only adds licenses.link_secret_hash: the tables keep their columns, and the Worker before it its statements", () => {
  const files = readdirSync(MIGRATIONS).filter((f) => f.endsWith(".sql")).sort();
  const db = new DatabaseSync(":memory:");
  for (const f of files.slice(0, 4)) db.exec(readFileSync(new URL(f, MIGRATIONS), "utf8"));
  const shape = (t) => db.prepare(`PRAGMA table_info(${t})`).all().map((c) => ({ ...c }));
  const tables = ["acceptances", "downloads", "maker_acceptances", "licenses", "license_makers"];
  const old = Object.fromEntries(tables.map((t) => [t, shape(t)]));
  db.exec(readFileSync(new URL(files[4], MIGRATIONS), "utf8"));
  for (const t of tables.filter((x) => x !== "licenses")) assert.deepEqual(shape(t), old[t], t);
  const now = shape("licenses");
  assert.deepEqual(now.slice(0, -4), old.licenses);
  assert.deepEqual(now.slice(-4).map((c) => [c.name, c.type, c.notnull, c.dflt_value]),
                   [["link_secret_hash", "TEXT", 0, null], ["link_secret_prev_hash", "TEXT", 0, null],
                    ["link_recovery_expires", "TEXT", 0, null], ["link_secret_prev_expires", "TEXT", 0, null]]);
  // The Worker before it: an appliance key written without the column, and moved.
  db.prepare(`INSERT INTO licenses (license_id, tier, device, kid, engine_major, issued_at, maker_id, first_maker_id, created_at, signed_at)
              VALUES ('TPL-A', 'appliance', 'tpdev2-x', 'k', 1, 0, 'm', 'm', 'x', 'x')`).run();
  db.prepare("UPDATE licenses SET maker_id = 'n' WHERE license_id = 'TPL-A'").run();
  assert.equal(db.prepare("SELECT link_secret_hash FROM licenses").get().link_secret_hash, null);
});

// --- what a box's owner uses it for (migrations/0006, teaport#465) ---------------------------

const ownerUse = (id) => env.DB.db.prepare("SELECT use_type, license_id, owner_use FROM acceptances WHERE id = ?").get(id);

test("a setup's acceptance says personal or business, with personal use and no license id", async () => {
  for (const choice of ["personal", "business"]) {
    const id = await accepted({ installer: "setup:git:0123abcd", owner_use: choice });
    assert.deepEqual({ ...ownerUse(id) }, { use_type: "personal", license_id: null, owner_use: choice });
  }
  // The installer's acceptances leave it empty.
  assert.deepEqual({ ...ownerUse(await accepted()) }, { use_type: "personal", license_id: null, owner_use: null });
  const before = env.DB.db.prepare("SELECT count(*) AS n FROM acceptances").get().n;
  for (const bad of [{ owner_use: "commercial" }, { owner_use: "" }, { owner_use: 1 },
                     { owner_use: "business", use: "licensed", license_id: "TS-2026-0042" },
                     { owner_use: "business", license_id: "TPL-0123456789ABCDEFGHJK" },
                     { owner_use: "business", installer: "git:0123456789ab" }]) {
    const res = await call("POST", "/api/accept", { body: {
      eula_version: "1.0", eula_sha256: SHA, email: "ada@example.com", use: "personal", method: "tty",
      installer: "setup:git:0123abcd", ...bad } });
    await err(res, 400, "bad_request");
  }
  assert.equal(env.DB.db.prepare("SELECT count(*) AS n FROM acceptances").get().n, before, "nothing recorded");
});

test("a business acceptance changes nothing about personal keys or the cap", async () => {
  const a = await accepted({ installer: "setup:git:0123abcd", owner_use: "business" });
  for (let i = 1; i <= PERSONAL_DEVICES; i++) await issued({ acceptance_id: a, device: dev(i) });
  await err(await ask({ acceptance_id: a, device: dev(9) }), 403, "device_cap");
  // And an appliance key links to it like to any other.
  const box = await applianceBox();
  assert.equal((await linked({ acceptance_id: a, ...box })).changed, true);
});

test("a business setup with the terms (license_accept.py send(), the terms fixture) is taken, and links", async () => {
  // brain/tests/test_license_accept.py holds send()'s body, terms and business fields too, to
  // this fixture.
  const body = JSON.parse(readFileSync(new URL("./fixtures/setup-accept-terms.json", import.meta.url), "utf8"));
  env.PUBLIC.objects.set("manifest/stable.json", manifest(body.eula_version, body.eula_sha256,
                                                          { version: body.terms_version, sha256: body.terms_sha256 }));
  resetCache();
  const res = await call("POST", "/api/accept", { body });
  assert.equal(res.status, 200, await res.clone().text());
  const { acceptance_id } = await res.json();
  const a = { ...env.DB.db.prepare(`SELECT owner_use, terms_version, terms_sha256, organization, signer_name, signer_role
                                     FROM acceptances WHERE id = ?`).get(acceptance_id) };
  assert.deepEqual(a, { owner_use: "business", terms_version: body.terms_version, terms_sha256: body.terms_sha256,
                        organization: body.organization, signer_name: body.signer_name, signer_role: body.signer_role });
  const box = await applianceBox();
  assert.equal((await linked({ acceptance_id, ...box })).changed, true);
});

test("a link asked again after the license changed hears it is linked, not 409", async () => {
  // The first link's answer was lost (a timeout); the box asks again once the license moved on.
  const box = await applianceBox();
  const acceptance_id = await accepted();
  const other = await accepted({ email: "grace@example.com" });
  await linked({ acceptance_id, ...box });
  env.PUBLIC.objects.set("manifest/stable.json", manifest("2.0", "d".repeat(64)));
  resetCache();
  const { link_secret: _n, ...again } = await linked({ acceptance_id, ...box });
  assert.deepEqual(again, { license_id: box.license_id, linked: true, changed: false });
  // Another acceptance of the old license is still refused, and moves nothing.
  await err(await linkCall({ acceptance_id: other, ...box }), 409, "eula_changed");
  assert.equal(row(box.license_id).acceptance_id, acceptance_id);
});

test("migration 0006 only adds acceptances.owner_use and request_id: the Worker before it still writes and reads its rows", () => {
  const files = readdirSync(MIGRATIONS).filter((f) => f.endsWith(".sql")).sort();
  assert.equal(files[5], "0006_owner_use.sql");
  const db = new DatabaseSync(":memory:");
  for (const f of files.slice(0, 5)) db.exec(readFileSync(new URL(f, MIGRATIONS), "utf8"));
  const shape = (t) => db.prepare(`PRAGMA table_info(${t})`).all().map((c) => ({ ...c }));
  const tables = ["acceptances", "downloads", "maker_acceptances", "licenses", "license_makers"];
  const old = Object.fromEntries(tables.map((t) => [t, shape(t)]));
  db.exec(readFileSync(new URL(files[5], MIGRATIONS), "utf8"));
  for (const t of tables.filter((x) => x !== "acceptances")) assert.deepEqual(shape(t), old[t], t);
  const now = shape("acceptances");
  assert.deepEqual(now.slice(0, -2), old.acceptances);
  assert.deepEqual(now.slice(-2).map((c) => [c.name, c.notnull, c.dflt_value]), [["owner_use", 0, null], ["request_id", 0, null]]);
  // The Worker before it: its insert, naming no owner_use.
  db.prepare(`INSERT INTO acceptances (id, created_at, channel, eula_version, eula_sha256, name, email, use_type, method, installer)
              VALUES ('a', 'x', 'stable', '1.0', 'x', '', 'ada@example.com', 'personal', 'tty', 'unknown')`).run();
  assert.equal(db.prepare("SELECT owner_use FROM acceptances").get().owner_use, null);
  assert.throws(() => db.prepare("UPDATE acceptances SET owner_use = 'commercial'").run(), /CHECK/);
});

// --- the Commercial License Terms a box's setup shows with the license (migrations/0007) -----

const TERMS = { version: "1.0", sha256: "c".repeat(64) };
const ACCEPT_SETUP = () => ({ eula_version: "1.0", eula_sha256: SHA, email: "ada@example.com", use: "personal",
  method: "tty", installer: "setup:git:0123abcd" });
const withTerms = (terms = TERMS) => {
  env.PUBLIC.objects.set("manifest/stable.json", manifest("1.0", SHA, terms));
  resetCache();
};
const SETUP = { installer: "setup:git:0123abcd", owner_use: "personal" };
const termsOf = (id) => ({ ...env.DB.db.prepare(
  "SELECT terms_version, terms_sha256, organization, signer_name, signer_role FROM acceptances WHERE id = ?").get(id) });
const NONE = { terms_version: null, terms_sha256: null, organization: null, signer_name: null, signer_role: null };
const BIZ = { owner_use: "business", organization: "Acme Widgets S.r.l.", signer_name: "Ada Rossi", signer_role: "Director" };

test("a home setup records the terms it showed, and names no one", async () => {
  withTerms();
  const id = await accepted({ ...SETUP, terms_version: "1.0", terms_sha256: TERMS.sha256 });
  assert.deepEqual(termsOf(id), { ...NONE, terms_version: "1.0", terms_sha256: TERMS.sha256 });
});

test("a business setup records the terms, the company, and who accepted for it", async () => {
  withTerms();
  const id = await accepted({ ...SETUP, ...BIZ, terms_version: "1.0", terms_sha256: TERMS.sha256 });
  assert.deepEqual(termsOf(id), { terms_version: "1.0", terms_sha256: TERMS.sha256, organization: "Acme Widgets S.r.l.",
                                  signer_name: "Ada Rossi", signer_role: "Director" });
  // The old `name` column stays empty (migrations/0002).
  assert.equal(env.DB.db.prepare("SELECT name FROM acceptances WHERE id = ?").get(id).name, "");
  // Surrounding blanks go, as for the email.
  const id2 = await accepted({ ...SETUP, ...BIZ, organization: "  Acme  ", terms_version: "1.0", terms_sha256: TERMS.sha256 });
  assert.equal(termsOf(id2).organization, "Acme");
});

test("a business setup with the terms must name the company, the person and the role", async () => {
  withTerms();
  const before = env.DB.db.prepare("SELECT count(*) AS n FROM acceptances").get().n;
  const t = { terms_version: "1.0", terms_sha256: TERMS.sha256 };
  for (const bad of [{ organization: undefined }, { signer_name: "" }, { signer_role: "   " }, { signer_name: 7 },
                     { organization: "x".repeat(121) }, { signer_name: "y".repeat(81) }, { signer_role: "z".repeat(81) },
                     { signer_name: "Ada\nRossi" }, { signer_name: "Bob\u202e rotceriD" }, { signer_role: "CEO\u0085" },
                     { organization: "Acme\u2028Inc" }, { organization: "Acme\u2067" }, { signer_name: "\u200fAda" },
                     { signer_name: "Ada\ud800" }]) {
    await err(await call("POST", "/api/accept", { body: { ...ACCEPT_SETUP(), ...BIZ, ...t, ...bad } }), 400, "bad_request");
  }
  // At the limits, recorded.
  assert.ok(await accepted({ ...SETUP, ...BIZ, ...t, organization: "x".repeat(120), signer_name: "é".repeat(80), signer_role: "z".repeat(80) }));
  // A name that needs a zero-width non-joiner (Persian) is a name.
  assert.ok(await accepted({ ...SETUP, ...BIZ, ...t, signer_name: "می\u200cخواهم" }));
  assert.equal(env.DB.db.prepare("SELECT count(*) AS n FROM acceptances").get().n, before + 2);
});

test("the business fields go only with owner_use business and the terms", async () => {
  withTerms();
  const t = { terms_version: "1.0", terms_sha256: TERMS.sha256 };
  const { owner_use: _u, ...who } = BIZ;
  for (const bad of [{ ...SETUP, ...who, ...t },                    // a home setup
                     { ...SETUP, ...BIZ },                          // no terms
                     { ...SETUP, owner_use: "business", organization: "Acme" }]) {   // no terms, one field
    await err(await call("POST", "/api/accept", { body: { ...ACCEPT_SETUP(), ...bad } }), 400, "bad_request");
  }
});

test("only a setup sends the terms, and only the current ones", async () => {
  withTerms();
  const t = { terms_version: "1.0", terms_sha256: TERMS.sha256 };
  // The installer's acceptance (no owner_use): the terms are a box's.
  await err(await call("POST", "/api/accept", { body: { ...ACCEPT_SETUP(), installer: "git:0123456789ab", owner_use: undefined, ...t } }),
            400, "bad_request");
  for (const stale of [{ terms_sha256: "e".repeat(64) }, { terms_version: "0.9" }, { terms_version: undefined }, { terms_sha256: null }]) {
    const res = await call("POST", "/api/accept", { body: { ...ACCEPT_SETUP(), ...SETUP, ...t, ...stale } });
    const body = await err(res, 409, "terms_changed");
    assert.deepEqual([body.terms_version, body.terms_sha256], ["1.0", TERMS.sha256]);
  }
  // A channel whose manifest names no terms: none to accept yet.
  withTerms(null);
  const body = await err(await call("POST", "/api/accept", { body: { ...ACCEPT_SETUP(), ...SETUP, ...t } }), 409, "terms_changed");
  assert.deepEqual([body.terms_version, body.terms_sha256], [null, null]);
});

test("a setup from before the terms, and a queued one, are recorded as before, terms or not in the manifest", async () => {
  for (const terms of [null, TERMS]) {
    withTerms(terms);
    for (const choice of ["personal", "business"]) {
      const id = await accepted({ ...SETUP, owner_use: choice, request_id: `Req_${choice}_${terms ? "t" : "n"}_0123456789abcdef` });
      assert.deepEqual(termsOf(id), NONE);
    }
    assert.deepEqual(termsOf(await accepted()), NONE, "and the installer's");
  }
});

test("a setup sent again with its request_id is the same acceptance only with the same terms and names", async () => {
  withTerms();
  const request_id = "Req_terms_0123456789abcdef";
  const body = { ...ACCEPT_SETUP(), ...SETUP, ...BIZ, terms_version: "1.0", terms_sha256: TERMS.sha256, request_id };
  const first = await (await call("POST", "/api/accept", { body })).json();
  const again = await (await call("POST", "/api/accept", { body })).json();
  assert.equal(again.acceptance_id, first.acceptance_id);
  for (const other of [{ organization: "Other Co" }, { signer_name: "Grace" }, { signer_role: "Owner" }]) {
    await err(await call("POST", "/api/accept", { body: { ...body, ...other } }), 409, "request_id_reused");
  }
  // The same id without the terms: a request other than the one recorded.
  const { terms_version: _v, terms_sha256: _s, organization: _o, signer_name: _n, signer_role: _r, ...bare } = body;
  await err(await call("POST", "/api/accept", { body: bare }), 409, "request_id_reused");
  assert.equal(env.DB.db.prepare("SELECT count(*) AS n FROM acceptances WHERE request_id = ?").get(request_id).n, 1);
});

test("new terms ask no one to accept again: tokens and renewals look only at the license", async () => {
  withTerms();
  const id = await accepted({ ...SETUP, terms_version: "1.0", terms_sha256: TERMS.sha256 });
  const key = await issued({ acceptance_id: id, device: dev(1) });
  withTerms({ version: "1.1", sha256: "f".repeat(64) });
  const tok = await call("POST", "/api/token", { body: { acceptance_id: id } });
  assert.equal(tok.status, 200, await tok.clone().text());
  const renewed = await ask({ license_id: key.payload.license_id, device: dev(1) });
  assert.equal(renewed.status, 200, await renewed.clone().text());
  // The record keeps the version that was accepted.
  assert.equal(termsOf(id).terms_version, "1.0");
});

test("migration 0007 only adds the terms and business columns: the Worker before it still writes and reads its rows", () => {
  const files = readdirSync(MIGRATIONS).filter((f) => f.endsWith(".sql")).sort();
  assert.equal(files[6], "0007_commercial_terms.sql");
  const db = new DatabaseSync(":memory:");
  for (const f of files.slice(0, 6)) db.exec(readFileSync(new URL(f, MIGRATIONS), "utf8"));
  const shape = (t) => db.prepare(`PRAGMA table_info(${t})`).all().map((c) => ({ ...c }));
  const tables = ["acceptances", "downloads", "maker_acceptances", "licenses", "license_makers"];
  const old = Object.fromEntries(tables.map((t) => [t, shape(t)]));
  db.exec(readFileSync(new URL(files[6], MIGRATIONS), "utf8"));
  for (const t of tables.filter((x) => x !== "acceptances")) assert.deepEqual(shape(t), old[t], t);
  const now = shape("acceptances");
  assert.deepEqual(now.slice(0, -5), old.acceptances);
  assert.deepEqual(now.slice(-5).map((c) => [c.name, c.notnull, c.dflt_value]),
                   ["terms_version", "terms_sha256", "organization", "signer_name", "signer_role"].map((n) => [n, 0, null]));
  // The Worker before it: its insert, naming none of them.
  db.prepare(`INSERT INTO acceptances (id, created_at, channel, eula_version, eula_sha256, name, email, use_type, method, installer, owner_use)
              VALUES ('a', 'x', 'stable', '1.0', 'x', '', 'ada@example.com', 'personal', 'tty', 'setup:git:0123abcd', 'business')`).run();
  assert.equal(db.prepare("SELECT organization FROM acceptances").get().organization, null);
});

test("without migration 0007, a setup from before the terms is recorded as before", async () => {
  const db = new DatabaseSync(":memory:");
  for (const f of readdirSync(MIGRATIONS).filter((n) => n.endsWith(".sql")).sort().slice(0, 6)) {
    db.exec(readFileSync(new URL(f, MIGRATIONS), "utf8"));
  }
  env.DB = asD1(db);
  withTerms();
  const request_id = "Req_old_0123456789abcdefgh";
  const id = await accepted({ ...SETUP, owner_use: "business", request_id });
  assert.equal((await (await call("POST", "/api/accept", { body: { ...ACCEPT_SETUP(), ...SETUP, owner_use: "business", request_id } })).json())
    .acceptance_id, id);
});

// --- a request sent again, emails that look like others, and a schema without 0006 ----------

const acceptBody = (extra = {}) => ({ eula_version: "1.0", eula_sha256: SHA, email: "ada@example.com", use: "personal",
  method: "tty", installer: "setup:git:0123abcd", owner_use: "personal", ...extra });

test("a request sent again with its request_id records one acceptance and answers its id again", async () => {
  const request_id = "Req_0123456789abcdefghijk";
  const first = await call("POST", "/api/accept", { body: acceptBody({ request_id }) });
  assert.equal(first.status, 200, await first.clone().text());
  const a = await first.json();
  const again = await (await call("POST", "/api/accept", { body: acceptBody({ request_id }) })).json();
  assert.equal(again.acceptance_id, a.acceptance_id);
  assert.ok(again.token, "a token again, for the same acceptance");
  assert.equal(env.DB.db.prepare("SELECT count(*) AS n FROM acceptances WHERE request_id = ?").get(request_id).n, 1);
  // At once, still one row.
  const ids = await Promise.all([1, 2, 3].map(() => call("POST", "/api/accept", { body: acceptBody({ request_id: "Req_zzzzzzzzzzzzzzzzzzzzz" }) })
    .then((r) => r.json()).then((j) => j.acceptance_id)));
  assert.equal(new Set(ids).size, 1);
  // The same id with another email, license or use: someone else's.
  for (const other of [{ email: "mallory@example.net" }, { owner_use: "business" }]) {
    await err(await call("POST", "/api/accept", { body: acceptBody({ request_id, ...other }) }), 409, "request_id_reused");
  }
  for (const bad of ["short", "x".repeat(65), "has space 0123456789abcd", 12]) {
    await err(await call("POST", "/api/accept", { body: acceptBody({ request_id: bad }) }), 400, "bad_request");
  }
  // Without a request_id, each request is its own row, as before.
  await accepted();
  await accepted();
  assert.equal(env.DB.db.prepare("SELECT count(*) AS n FROM acceptances WHERE request_id IS NULL").get().n, 2);
});

test("an email with a control or format character is refused", async () => {
  for (const email of ["ow\u200bner@example.com", "owner@\u202emoc.elpmaxe", "owner@example.com\u200b",
                       "own\u2060er@example.com", "own\ufeffer@example.com", "own\u0085er@example.com"]) {
    await err(await call("POST", "/api/accept", { body: acceptBody({ email }) }), 400, "bad_request");
  }
  // An international domain as such is an address.
  assert.ok(await accepted({ email: "owner@bücher.example" }));
});

test("without migration 0006, an installer's acceptance is recorded as before", async () => {
  const db = new DatabaseSync(":memory:");
  for (const f of readdirSync(MIGRATIONS).filter((n) => n.endsWith(".sql")).sort().slice(0, 5)) {
    db.exec(readFileSync(new URL(f, MIGRATIONS), "utf8"));
  }
  env.DB = asD1(db);
  const id = await accepted();
  assert.equal(db.prepare("SELECT count(*) AS n FROM acceptances WHERE id = ?").get(id).n, 1);
});

// --- every link rotates the secret (the handover) --------------------------------------------

// The box's side of a link (license_link.py): link, write the new secret, confirm with it.
async function handover(acceptance_id, box) {
  const first = await linked({ acceptance_id, ...box });
  assert.ok(first.link_secret, "a new secret");
  box.link_secret = first.link_secret;
  const confirm = await linked({ acceptance_id, ...box });
  assert.ok(!("link_secret" in confirm), "a confirm mints nothing");
  return first;
}

test("a link rotates the secret: the old one links until the new one is shown, then never again", async () => {
  const box = await applianceBox();
  const old = box.link_secret;
  const ada = await accepted();
  const first = await linked({ acceptance_id: ada, ...box });
  assert.equal(row(box.license_id).link_secret_hash, sha256hex(first.link_secret));
  assert.equal(row(box.license_id).link_secret_prev_hash, sha256hex(old), "the old one kept for the handover");
  const end = Date.parse(row(box.license_id).link_secret_prev_expires);
  assert.ok(Math.abs(end - (Date.now() + PREV_SECS * 1000)) < 5000, "for PREV_SECS");
  // The box shows the new one: confirmed, nothing new minted, the old one dropped.
  const confirm = await linked({ acceptance_id: ada, ...box, link_secret: first.link_secret });
  assert.deepEqual(confirm, { license_id: box.license_id, linked: true, changed: false });
  assert.equal(row(box.license_id).link_secret_prev_hash, null);
  await err(await linkCall({ acceptance_id: ada, ...box, link_secret: old }), 403, "bad_link_secret");
});

test("a box that never wrote the new secret is not locked out: the old one mints another", async () => {
  const box = await applianceBox();
  const ada = await accepted();
  const lost = (await linked({ acceptance_id: ada, ...box })).link_secret;   // the write failed
  const again = await linked({ acceptance_id: ada, ...box });                // the old one again
  assert.ok(again.link_secret && again.link_secret !== lost);
  await err(await linkCall({ acceptance_id: ada, ...box, link_secret: lost }), 403, "bad_link_secret");
  box.link_secret = again.link_secret;
  assert.ok(!("link_secret" in await linked({ acceptance_id: ada, ...box })));
  assert.equal(row(box.license_id).link_secret_prev_hash, null);
});

test("after a resale's link, a previous owner's copied secret links nothing", async () => {
  const box = await applianceBox();
  const ada = await accepted();
  await handover(ada, box);
  const copied = box.link_secret;   // the previous owner had root on the box
  const grace = await accepted({ email: "grace@example.com" });
  await handover(grace, box);       // the new owner's setup
  assert.equal(row(box.license_id).acceptance_id, grace);
  for (const acceptance_id of [ada, grace]) {
    await err(await linkCall({ acceptance_id, ...box, link_secret: copied }), 403, "bad_link_secret");
  }
  assert.equal(row(box.license_id).acceptance_id, grace);
});

test("a move clears a pending handover with the rest", async () => {
  const [m1, m2] = await makers(3600, 60);
  const first = await issued({ maker_id: m1, device: dev(7) });
  const box = { license_id: first.payload.license_id, device: dev(7), link_secret: first.link_secret };
  await linked({ acceptance_id: await accepted(), ...box });
  assert.ok(row(box.license_id).link_secret_prev_hash);
  const moved = await issued({ maker_id: m2, device: dev(7) });
  assert.deepEqual([row(box.license_id).link_secret_prev_hash, row(box.license_id).link_secret_hash],
                   [null, sha256hex(moved.link_secret)]);
  await err(await linkCall({ acceptance_id: await accepted(), ...box }), 403, "bad_link_secret");
});

test("an email the box would count or read otherwise is refused: NFKC, and 254 bytes of UTF-8", async () => {
  for (const email of ["owner@ex\uff41mple.com", "\u212aelvin@example.com", "owner\u2161@example.com", "\ufb01le@example.com"]) {
    await err(await call("POST", "/api/accept", { body: acceptBody({ email }) }), 400, "bad_request");
  }
  // 254 bytes: a 4-byte emoji counts 4, as on the box.
  const at = (n) => `${"\u{1F600}".repeat(n)}${"a".repeat(254 - 4 * n - "@example.com".length)}@example.com`;
  assert.equal(new TextEncoder().encode(at(10)).length, 254);
  assert.ok(await accepted({ email: at(10) }));
  await err(await call("POST", "/api/accept", { body: acceptBody({ email: `${at(10).slice(0, -12)}a@example.com` }) }), 400, "bad_request");
});

// --- a copy that wins the link, and support's recovery code ---------------------------------

// What packaging/RELEASING.md has staff run: the code's hash as the current one, no previous,
// an end. (The SQL itself is the runbook's; worker/test/relink-runbook.test.mjs runs it.)
const recoveryCode = () => Buffer.from(crypto.getRandomValues(new Uint8Array(32))).toString("base64url");
function setRecovery(license_id, code, expires) {
  env.DB.db.prepare("UPDATE licenses SET link_secret_hash = ?, link_secret_prev_hash = NULL, link_secret_prev_expires = NULL, link_recovery_expires = ? WHERE license_id = ? AND tier = 'appliance'")
    .run(sha256hex(code), expires, license_id);
}

test("a copy that wins the link locks the real box out; support's recovery code gives it back, and the copy then links nothing", async () => {
  const box = await applianceBox();
  const alice = await accepted({ email: "alice@example.com" });
  await handover(alice, box);                       // Alice's setup; she had root, and copies the secret
  const copy = { ...box };
  const bob = await accepted({ email: "bob@example.com" });
  // A private resale: before Bob's box links, Alice links her own acceptance with her copy.
  await handover(alice, copy);
  // Bob's box (holding the secret it had) is locked out.
  await err(await linkCall({ acceptance_id: bob, ...box }), 403, "bad_link_secret");
  // Support verifies Bob, and sets a recovery code; Bob types it on the box.
  const code = recoveryCode();
  setRecovery(box.license_id, code, new Date(Date.now() + 86400e3).toISOString());
  await err(await linkCall({ acceptance_id: alice, ...copy }), 403, "bad_link_secret");   // the copy's secret: gone
  box.link_secret = code;
  await handover(bob, box);
  assert.equal(row(box.license_id).acceptance_id, bob);
  assert.equal(row(box.license_id).link_recovery_expires, null, "it links once");
  // The code links nothing again, nor the copy.
  await err(await linkCall({ acceptance_id: alice, ...box, link_secret: code }), 403, "bad_link_secret");
  await err(await linkCall({ acceptance_id: alice, ...copy }), 403, "bad_link_secret");
});

test("a recovery code that has run out links nothing", async () => {
  const box = await applianceBox();
  const code = recoveryCode();
  setRecovery(box.license_id, code, new Date(Date.now() - 1000).toISOString());
  const b = await err(await linkCall({ acceptance_id: await accepted(), ...box, link_secret: code }), 403, "recovery_expired");
  assert.match(b.message, /stefano@teaspoon\.tech/);
  assert.equal(row(box.license_id).acceptance_id, null);
});

test("migration 0005's link_secret_prev_hash and link_recovery_expires are empty on a key issued, and a move empties them", async () => {
  const [m1, m2] = await makers(3600, 60);
  const first = await issued({ maker_id: m1, device: dev(7) });
  setRecovery(first.payload.license_id, recoveryCode(), new Date(Date.now() + 86400e3).toISOString());
  await issued({ maker_id: m2, device: dev(7) });
  const r = row(first.payload.license_id);
  assert.deepEqual([r.link_secret_prev_hash, r.link_recovery_expires], [null, null]);
});

// --- a handover that is never confirmed ---------------------------------------------------------

test("a handover never confirmed lets the previous secret go at its end", async () => {
  const box = await applianceBox();
  const ada = await accepted();
  const old = box.link_secret;
  const first = await linked({ acceptance_id: ada, ...box });   // the confirm is lost
  assert.equal(PREV_SECS, 24 * 3600, "a day: a box unplugged mid-handover");
  const setEnd = (ms) => env.DB.db.prepare("UPDATE licenses SET link_secret_prev_expires = ? WHERE license_id = ?")
    .run(new Date(Date.now() + ms).toISOString(), box.license_id);
  // Within the day the old one still mints (the box never wrote the new one): up to its end.
  setEnd(5000);
  assert.ok((await linked({ acceptance_id: ada, ...box })).link_secret);
  // After it, refused: no copy of an older secret links on for ever.
  setEnd(-1000);
  await err(await linkCall({ acceptance_id: ada, ...box, link_secret: old }), 403, "bad_link_secret");
  // An end that is not one (empty, garbage) is past.
  for (const end of ["", "tomorrow", "2026-13-45T99:99:99Z"]) {
    env.DB.db.prepare("UPDATE licenses SET link_secret_prev_expires = ? WHERE license_id = ?").run(end, box.license_id);
    await err(await linkCall({ acceptance_id: ada, ...box, link_secret: old }), 403, "bad_link_secret");
  }
  void first;
});

test("a recovery code ends with its link's confirm, or a day after it: a lost answer can be asked again meanwhile", async () => {
  const box = await applianceBox();
  const owner = await accepted();
  const code = recoveryCode();
  setRecovery(box.license_id, code, new Date(Date.now() + 86400e3).toISOString().replace(/\.\d+Z$/, "Z"));
  const first = await linked({ acceptance_id: owner, ...box, link_secret: code });   // its answer is lost
  assert.ok(first.link_secret);
  let r = row(box.license_id);
  assert.deepEqual([r.link_secret_prev_hash, r.link_recovery_expires], [sha256hex(code), null], "kept as the previous, its own end gone");
  assert.ok(Date.parse(r.link_secret_prev_expires) - Date.now() > 86000e3, "for the handover's day");
  // The box asks again with the code (it never got the new secret): another, the code kept.
  const again = await linked({ acceptance_id: owner, ...box, link_secret: code });
  assert.ok(again.link_secret && again.link_secret !== first.link_secret);
  await err(await linkCall({ acceptance_id: owner, ...box, link_secret: first.link_secret }), 403, "bad_link_secret");
  // The confirm: the code is dead.
  assert.ok(!("link_secret" in await linked({ acceptance_id: owner, ...box, link_secret: again.link_secret })));
  await err(await linkCall({ acceptance_id: owner, ...box, link_secret: code }), 403, "bad_link_secret");
  // Or the day's end, if no confirm ever comes.
  const box2 = await applianceBox(dev(30), "ef".repeat(32));
  const code2 = recoveryCode();
  setRecovery(box2.license_id, code2, new Date(Date.now() + 86400e3).toISOString());
  await linked({ acceptance_id: owner, ...box2, link_secret: code2 });
  env.DB.db.prepare("UPDATE licenses SET link_secret_prev_expires = ? WHERE license_id = ?")
    .run(new Date(Date.now() - 1000).toISOString(), box2.license_id);
  await err(await linkCall({ acceptance_id: owner, ...box2, link_secret: code2 }), 403, "bad_link_secret");
  r = row(box2.license_id);
  assert.equal(r.link_recovery_expires, null);
});

test("a recovery code whose end is empty or not a time has run out", async () => {
  for (const end of ["", "soon", "2026-11-30 12:00:00"]) {
    const box = await applianceBox(dev(20 + end.length), "ab".repeat(31) + end.length.toString(16).padStart(2, "0"));
    const code = recoveryCode();
    setRecovery(box.license_id, code, end);
    await err(await linkCall({ acceptance_id: await accepted(), ...box, link_secret: code }), 403, "recovery_expired");
  }
});
