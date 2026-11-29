// The FACTORY_TOKEN leak runbook in packaging/RELEASING.md ("Cleaning up after a leak"), run
// as written: its SQL is read from between the leak-runbook markers and run, in order, on the
// fake D1 (node:sqlite), after a made-up leak whose keys the Worker itself issued. So the
// runbook cannot drift from what works. Never --remote.
//
//   node --test worker/test/*.test.mjs   (from the repo root)
import { test, afterEach } from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import worker, { resetCache } from "../src/index.js";
import { pubkeyBlob } from "../src/sshsig.js";
import { bucket, d1, manifest } from "./fakes.mjs";

const KID = "prod-online-2026-12";
const FACTORY = "198.51.100.10", FACTORY6 = "2001:db8::10", EVIL = "203.0.113.66";
const LEAK_START = "2026-12-01T00:00:00.000Z";
const hash = (s) => createHash("sha256").update(`teaport-appliance:${s}`).digest("hex");
const dev = (n) => `tpdev2-${n.toString(16).padStart(2, "0").repeat(16)}`;

// The runbook's statements, in order, from between its markers, each named by what it does.
function runbook() {
  const doc = readFileSync(new URL("../../packaging/RELEASING.md", import.meta.url), "utf8");
  const begin = doc.indexOf("<!-- leak-runbook:begin -->"), end = doc.indexOf("<!-- leak-runbook:end -->");
  assert.ok(begin > 0 && end > begin, "the leak-runbook markers in packaging/RELEASING.md");
  const sql = [...doc.slice(begin, end).matchAll(/wrangler d1 execute teaport-gate --remote --command "([^"]+)"/g)].map((m) => m[1]);
  const name = (s) => /^\s*UPDATE maker_acceptances/i.test(s) ? "revokeRecords"
    : /k\.mark/.test(s) ? "markList" : /AS kind/.test(s) ? "sort" : /revoke_reason/.test(s) ? "revokeMadeUp"
    : /UPDATE OR IGNORE licenses/.test(s) ? "giveBack" : /SET maker_id = NULL/.test(s) ? "unlink"
    : /count\(\*\)/.test(s) ? "check" : /^\s*SELECT m\.id/.test(s) ? "suspects" : "?";
  const steps = sql.map((s) => ({ name: name(s), sql: s }));
  assert.deepEqual(steps.map((s) => s.name),
                   ["suspects", "markList", "revokeRecords", "sort", "revokeMadeUp", "giveBack", "unlink", "check"]);
  return steps;
}

const realNow = Date.now;
afterEach(() => { Date.now = realNow; });

// A Worker, its D1, and a clock the test sets.
async function world() {
  const k = await crypto.subtle.generateKey({ name: "Ed25519" }, true, ["sign", "verify"]);
  const der = Buffer.from(await crypto.subtle.exportKey("pkcs8", k.privateKey));
  const raw = new Uint8Array(await crypto.subtle.exportKey("raw", k.publicKey));
  const env = {
    TOKEN_KEY: "t".repeat(40), FACTORY_TOKEN: "factory-station-token-0123456789", MAKER_MAX_DAYS: "3",
    LICENSE_SIGNING_KEY: `-----BEGIN PRIVATE KEY-----\n${der.toString("base64")}\n-----END PRIVATE KEY-----\n`,
    LICENSE_PUBKEY: `ssh-ed25519 ${Buffer.from(pubkeyBlob(raw)).toString("base64")} ${KID}`, LICENSE_KID: KID,
    LICENSE_ENGINE_MAJOR: "1", DIST: bucket(new Map()), PUBLIC: bucket(new Map([["manifest/stable.json", manifest()]])), DB: d1(),
  };
  resetCache();
  const w = { env, db: env.DB.db, at: (iso) => { w.clock = Date.parse(iso); } };
  w.at("2026-11-20T10:00:00.000Z");
  Date.now = () => w.clock;
  w.call = async (path, body, ip, headers = {}) => worker.fetch(new Request(`https://get.teaspoon.tech${path}`, {
    method: "POST", headers: { "cf-connecting-ip": ip, ...headers }, body: JSON.stringify(body) }), env, { waitUntil() {} });
  w.record = async (serial, ip) => (await (await w.call("/api/factory", { device_id: hash(serial), installer: "git:x" }, ip,
    { authorization: `Bearer ${env.FACTORY_TOKEN}` })).json()).acceptance_id;
  w.key = async (maker_id, device, ip) => {
    const r = await w.call("/api/license", { maker_id, device }, ip);
    return { status: r.status, id: (await r.json()).payload?.license_id };
  };
  w.provision = async (serial, device, ip) => {
    const id = await w.record(serial, ip);
    const k = await w.key(id, device, ip);
    assert.equal(k.status, 200, `${serial} ${device}`);
    return { id, lic: k.id, device };
  };
  w.row = (lic) => w.db.prepare("SELECT * FROM licenses WHERE license_id = ?").get(lic);
  w.renew = async (lic, device) => (await w.call("/api/license", { license_id: lic, device }, "192.0.2.1")).status;
  w.revoked = (id) => !!w.db.prepare("SELECT revoked_at FROM maker_acceptances WHERE id = ?").get(id).revoked_at;
  // One statement of the runbook, its placeholders filled.
  w.run = (step, V) => {
    const q = Object.entries(V).reduce((a, [k, v]) => a.split(k).join(v), step.sql);
    assert.doesNotMatch(q, /<[A-Z_]+>/, `every placeholder filled in ${step.name}`);
    return /^\s*SELECT/i.test(q) ? w.db.prepare(q).all().map((r) => ({ ...r })) : w.db.prepare(q).run();
  };
  return w;
}

// The leak: real boxes before it (A, B, D, E) and during it (C, G, from factory addresses),
// and what the attacker made with the secret.
async function leak(w) {
  const A = await w.provision("APL-261119-0001", dev(0xa1), FACTORY);
  const B = await w.provision("APL-261119-0002", dev(0xb2), FACTORY);
  const D = await w.provision("APL-261119-0004", dev(0xd4), FACTORY);
  const E = await w.provision("APL-261119-0005", dev(0xe5), FACTORY);
  w.db.prepare("UPDATE licenses SET released_at = ? WHERE license_id = ?").run("2026-11-25T00:00:00.000Z", D.lic);   // staff released D's key
  w.db.prepare("DELETE FROM maker_acceptances WHERE id = ?").run(E.id);                                                // E's record past its retention
  w.at("2026-12-01T00:00:00.400Z");                                                   // the leak, from its first second
  const early = await w.provision("APL-FAKE-0000", dev(0xe0), EVIL);
  w.at("2026-12-01T08:00:00.000Z");
  const G = await w.provision("APL-261201-0007", dev(0x67), FACTORY);                // a real box built during the leak...
  w.at("2026-12-01T09:00:00.000Z");
  const stealG = await w.provision("APL-261201-0007", dev(0x67), EVIL);              // ...whose key a same-serial record takes
  assert.equal(stealG.lic, G.lic);
  const F1 = await w.provision("APL-FAKE-0001", dev(0xf1), EVIL);                     // made-up box, its own hardware
  const stealA = await w.provision("APL-261119-0001", dev(0xa1), EVIL);               // A's serial and tpdev2: takes A's key
  assert.equal(stealA.lic, A.lic);
  const fakeB = await w.provision("APL-261119-0002", dev(0xf2), EVIL);                // B's serial, other hardware: a new key
  const C = await w.provision("APL-261201-0001", dev(0xc3), FACTORY6);                // a real box built meanwhile, IPv6
  const newD = await w.provision("APL-261119-0004", dev(0xd4), EVIL);                 // D's serial and tpdev2, D's key released: a new key
  const takeE = await w.provision("APL-FAKE-0005", dev(0xe5), EVIL);                  // E has no record left: any serial takes its key
  assert.equal(takeE.lic, E.lic);
  const chain1 = await w.provision("APL-FAKE-0009", dev(0xf9), EVIL);                 // a chain: minted under one made-up record,
  w.at("2026-12-01T09:01:00.000Z");
  const chain2 = await w.provision("APL-FAKE-0009", dev(0xf9), EVIL);                 // moved on to another
  assert.equal(chain2.lic, chain1.lic);
  const spare = await w.record("APL-FAKE-0003", EVIL);                                // kept for later
  w.at("2026-12-01T12:00:00.000Z");
  w.env.FACTORY_TOKEN = "the-rotated-factory-station-token-0";                        // the cleanup: rotated first
  return { A, B, C, D, E, G, newD, early, F1, fakeB, chain: chain1, stealA, stealG, takeE, chain2, spare };
}

const V = (known) => ({ "<LEAK_START>": LEAK_START, "<FACTORY_IPS>": `'${FACTORY}', '${FACTORY6}'`,
                        "<NOW>": "2026-12-01T12:00:00.000Z", "<KNOWN_RECORD>": known });

test("the leak runbook, as written, keeps every real box's key and revokes every made-up one", async () => {
  const w = await world();
  const x = await leak(w);
  const steps = runbook();
  const vars = V(x.A.id);
  const check = steps.at(-1);
  // Before the cleanup, the check finds the leak's live keys: it can say something.
  assert.ok(w.run(check, vars)[0].n > 0, "the check counts live keys under suspect records");
  const out = {};
  for (const step of steps) {
    out[step.name] = w.run(step, vars);
    if (step.name === "revokeRecords") {
      // From here the leak's records do nothing: no mint, no move, no renewal under them.
      assert.equal((await w.key(x.spare, dev(0xf3), EVIL)).status, 403, "mint under a revoked record");
      w.db.prepare("UPDATE licenses SET maker_id = ? WHERE license_id = ?").run(x.A.id, x.A.lic);   // as if A were already given back,
      assert.equal((await w.key(x.stealA.id, dev(0xa1), EVIL)).status, 403, "move under a revoked record");
      w.db.prepare("UPDATE licenses SET maker_id = ? WHERE license_id = ?").run(x.stealA.id, x.A.lic);   // ...and undone
      assert.equal(await w.renew(x.F1.lic, x.F1.device), 403, "renewal under a revoked record");
    }
  }
  // Step 1's suspects have the first-second record, and not the factory's IPv6 one.
  assert.ok(out.suspects.some((r) => r.id === x.early.id) && !out.suspects.some((r) => r.id === x.C.id));
  // The sort calls each key what it is.
  const kinds = Object.fromEntries(out.sort.map((r) => [r.license_id, r.kind]));
  assert.deepEqual(kinds, { [x.A.lic]: "real", [x.G.lic]: "real", [x.newD.lic]: "real", [x.E.lic]: "real",
                            [x.early.lic]: "made-up", [x.F1.lic]: "made-up", [x.fakeB.lic]: "made-up", [x.chain.lic]: "made-up" });
  assert.deepEqual(out.check, [{ n: 0 }]);
  // Every real box's key is live and under its own record (or none left), and renews.
  for (const [box, own] of [[x.A, x.A.id], [x.B, x.B.id], [x.C, x.C.id], [x.G, x.G.id], [x.newD, null], [x.E, null]]) {
    const r = w.row(box.lic);
    assert.equal(r.revoked_at, null, box.lic);
    assert.equal(r.maker_id, own, box.lic);
    assert.equal(await w.renew(box.lic, box.device), 200, box.lic);
  }
  // Every made-up key is revoked, and renews no more.
  for (const box of [x.early, x.F1, x.fakeB, x.chain]) {
    assert.ok(w.row(box.lic).revoked_at, box.lic);
    assert.equal(w.row(box.lic).revoke_reason, "FACTORY_TOKEN leak: made-up box");
    assert.equal(await w.renew(box.lic, box.device), 403, box.lic);
  }
  assert.equal(w.db.prepare("SELECT count(*) AS n FROM licenses WHERE device = ?").get(dev(0xf3)).n, 0, "the spare record minted nothing");
  assert.deepEqual([x.A, x.B, x.C, x.D, x.G].map((r) => w.revoked(r.id)), [false, false, false, false, false]);
  assert.deepEqual([x.early, x.F1, x.stealA, x.stealG, x.fakeB, x.newD, x.takeE, x.chain, x.chain2].map((r) => w.revoked(r.id))
                     .concat(w.revoked(x.spare)), Array(10).fill(true));
});

test("with step 4 skipped, step 5 still gives no made-up key a record", async () => {
  const w = await world();
  const x = await leak(w);
  const vars = V(x.A.id);
  const before = Object.fromEntries([x.early, x.F1, x.fakeB, x.chain].map((b) => [b.lic, w.row(b.lic).maker_id]));
  for (const step of runbook().filter((s) => s.name !== "revokeMadeUp")) w.run(step, vars);
  for (const [lic, maker_id] of Object.entries(before)) {
    assert.equal(w.row(lic).maker_id, maker_id, `${lic} stays under its suspect record`);
    assert.equal(w.row(lic).revoked_at, null);
  }
  // The real ones are given back all the same, and the check says what was missed.
  assert.equal(w.row(x.A.lic).maker_id, x.A.id);
  assert.equal(w.row(x.G.lic).maker_id, x.G.id);
  assert.equal(w.run(runbook().at(-1), vars)[0].n, 4);
});

test("a LEAK_START set too late shows in step 1's second list, while the check prints 0", async () => {
  const w = await world();
  const A = await w.provision("APL-261119-0001", dev(0xa1), FACTORY);
  w.at("2026-11-30T23:00:00.000Z");                         // the attacker, an hour before LEAK_START
  const stealA = await w.provision("APL-261119-0001", dev(0xa1), EVIL);
  const F0 = await w.provision("APL-FAKE-0000", dev(0xf0), EVIL);
  w.at("2026-12-01T12:00:00.000Z");
  const out = {};
  for (const step of runbook()) out[step.name] = w.run(step, V(A.id));
  assert.deepEqual(out.suspects, []);
  assert.deepEqual(out.check, [{ n: 0 }], "the check alone says nothing is wrong");
  // The secret's records before LEAK_START: the attacker's are there, from no factory address,
  // and missing from the station's log: LEAK_START moves earlier.
  const listed = Object.fromEntries(out.markList.map((r) => [r.id, r.from_factory]));
  assert.deepEqual(listed, { [stealA.id]: 0, [F0.id]: 0, [A.id]: 1 });
  // Started again from an earlier LEAK_START, it cleans up.
  const earlier = { ...V(A.id), "<LEAK_START>": "2026-11-30T00:00:00.000Z" };
  for (const step of runbook()) out[step.name] = w.run(step, earlier);
  assert.equal(w.row(A.lic).maker_id, A.id);
  assert.ok(w.row(F0.lic).revoked_at);
  assert.deepEqual(out.check, [{ n: 0 }]);
});
