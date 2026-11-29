// The FACTORY_TOKEN leak runbook in packaging/RELEASING.md ("Cleaning up after a leak"), run
// as written: its SQL is read from between the leak-runbook markers and run, in order, on the
// fake D1 (node:sqlite), after a made-up leak whose keys the Worker itself issued. So the
// runbook cannot drift from what works. Never --remote.
//
//   node --test worker/test/*.test.mjs   (from the repo root)
import { test } from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import worker, { resetCache } from "../src/index.js";
import { pubkeyBlob } from "../src/sshsig.js";
import { bucket, d1, manifest } from "./fakes.mjs";

const KID = "prod-online-2026-12";
const FACTORY = "198.51.100.10", FACTORY6 = "2001:db8::10", EVIL = "203.0.113.66";

// The runbook's statements, in order, from between its markers.
function runbook() {
  const doc = readFileSync(new URL("../../packaging/RELEASING.md", import.meta.url), "utf8");
  const begin = doc.indexOf("<!-- leak-runbook:begin -->"), end = doc.indexOf("<!-- leak-runbook:end -->");
  assert.ok(begin > 0 && end > begin, "the leak-runbook markers in packaging/RELEASING.md");
  const sql = [...doc.slice(begin, end).matchAll(/wrangler d1 execute teaport-gate --remote --command "([^"]+)"/g)].map((m) => m[1]);
  assert.ok(sql.length >= 6, `found ${sql.length} statements`);
  return sql;
}

test("the leak runbook, as written, keeps every real box's key and revokes every made-up one", async () => {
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
  const db = env.DB.db;
  const realNow = Date.now;
  let clock = Date.parse("2026-11-20T10:00:00.000Z");
  Date.now = () => clock;
  try {
    const call = async (path, body, ip, headers = {}) => worker.fetch(new Request(`https://get.teaspoon.tech${path}`, {
      method: "POST", headers: { "cf-connecting-ip": ip, ...headers }, body: JSON.stringify(body) }), env, { waitUntil() {} });
    const hash = (s) => createHash("sha256").update(`teaport-appliance:${s}`).digest("hex");
    const dev = (n) => `tpdev2-${n.toString(16).padStart(2, "0").repeat(16)}`;
    const record = async (serial, ip) => (await (await call("/api/factory", { device_id: hash(serial), installer: "git:x" }, ip,
      { authorization: `Bearer ${env.FACTORY_TOKEN}` })).json()).acceptance_id;
    const key = async (maker_id, device, ip) => {
      const r = await call("/api/license", { maker_id, device }, ip);
      return { status: r.status, id: (await r.json()).payload?.license_id };
    };
    const provision = async (serial, device, ip) => {
      const id = await record(serial, ip);
      const k = await key(id, device, ip);
      assert.equal(k.status, 200, `${serial} ${device}`);
      return { id, lic: k.id, device };
    };
    const row = (lic) => db.prepare("SELECT * FROM licenses WHERE license_id = ?").get(lic);
    const renew = async (lic, device) => (await call("/api/license", { license_id: lic, device }, "192.0.2.1")).status;

    // Before the leak, at the factory: boxes A, B, D, E.
    const A = await provision("APL-261119-0001", dev(0xa1), FACTORY);
    const B = await provision("APL-261119-0002", dev(0xb2), FACTORY);
    const D = await provision("APL-261119-0004", dev(0xd4), FACTORY);
    const E = await provision("APL-261119-0005", dev(0xe5), FACTORY);
    db.prepare("UPDATE licenses SET released_at = ? WHERE license_id = ?").run("2026-11-25T00:00:00.000Z", D.lic);   // staff released D's key
    db.prepare("DELETE FROM maker_acceptances WHERE id = ?").run(E.id);                                                // E's record past its retention

    // The leak, from its first second.
    clock = Date.parse("2026-12-01T00:00:00.400Z");
    const early = await provision("APL-FAKE-0000", dev(0xe0), EVIL);
    clock = Date.parse("2026-12-01T09:00:00.000Z");
    const F1 = await provision("APL-FAKE-0001", dev(0xf1), EVIL);                     // made-up box, its own hardware
    const stealA = await provision("APL-261119-0001", dev(0xa1), EVIL);               // A's serial and tpdev2: takes A's key
    assert.equal(stealA.lic, A.lic);
    const fakeB = await provision("APL-261119-0002", dev(0xf2), EVIL);                // B's serial, other hardware: a new key
    const C = await provision("APL-261201-0001", dev(0xc3), FACTORY6);                // a real box built meanwhile, IPv6
    const newD = await provision("APL-261119-0004", dev(0xd4), EVIL);                 // D's serial and tpdev2, D's key released: a new key
    const takeE = await provision("APL-FAKE-0005", dev(0xe5), EVIL);                  // E has no record left: any serial takes its key
    assert.equal(takeE.lic, E.lic);
    const spare = await record("APL-FAKE-0003", EVIL);                                // kept for later

    // The cleanup. The secret is rotated first.
    clock = Date.parse("2026-12-01T12:00:00.000Z");
    env.FACTORY_TOKEN = "the-rotated-factory-station-token-0";
    const V = { "<LEAK_START>": "2026-12-01T00:00:00.000Z", "<FACTORY_IPS>": `'${FACTORY}', '${FACTORY6}'`,
                "<NOW>": "2026-12-01T12:00:00.000Z" };
    const sub = (s) => Object.entries(V).reduce((a, [k, v]) => a.split(k).join(v), s);
    const sql = runbook();
    const out = [];
    let afterRevoke = false;
    for (const s of sql) {
      const q = sub(s);
      assert.doesNotMatch(q, /<[A-Z_]+>/, "every placeholder filled");
      out.push(/^\s*SELECT/i.test(q) ? db.prepare(q).all() : db.prepare(q).run());
      if (!afterRevoke && /^\s*UPDATE maker_acceptances/i.test(q)) {
        afterRevoke = true;
        // From here the leak's records do nothing: no mint, no move, no renewal under them.
        clock += 60000;
        assert.equal((await key(spare, dev(0xf3), EVIL)).status, 403, "mint under a revoked record");
        db.prepare("UPDATE licenses SET maker_id = ? WHERE license_id = ?").run(A.id, A.lic);   // as if A were already given back,
        assert.equal((await key(stealA.id, dev(0xa1), EVIL)).status, 403, "move under a revoked record");
        db.prepare("UPDATE licenses SET maker_id = ? WHERE license_id = ?").run(stealA.id, A.lic);   // ...and undone
        assert.equal(await renew(F1.lic, F1.device), 403, "renewal under a revoked record");
      }
    }
    assert.ok(afterRevoke, "the runbook revokes the maker acceptances");
    // The suspects list (step 1) has the first-second record, and not the IPv6 factory's.
    const suspects = out[0].map((r) => r.id);
    assert.ok(suspects.includes(early.id) && !suspects.includes(C.id), JSON.stringify(suspects));
    // The sort (the first SELECT naming kind) calls each key what it is.
    const sorted = out.find((r) => Array.isArray(r) && r[0]?.kind);
    const kinds = Object.fromEntries(sorted.map((r) => [r.license_id, r.kind]));
    assert.deepEqual(kinds, { [A.lic]: "real", [newD.lic]: "real", [E.lic]: "real",
                              [early.lic]: "made-up", [F1.lic]: "made-up", [fakeB.lic]: "made-up" });
    // The check (the last statement) prints 0.
    assert.deepEqual(out.at(-1).map((r) => ({ ...r })), [{ n: 0 }]);

    // Every real box's key is live and under its own record (or none left), and renews.
    for (const [box, own] of [[A, A.id], [B, B.id], [C, C.id], [newD, null], [E, null]]) {
      const r = row(box.lic);
      assert.equal(r.revoked_at, null, box.lic);
      assert.equal(r.maker_id, own, box.lic);
      assert.equal(await renew(box.lic, box.device), 200, box.lic);
    }
    // Every made-up key is revoked, and renews no more.
    for (const box of [early, F1, fakeB]) {
      assert.ok(row(box.lic).revoked_at, box.lic);
      assert.equal(row(box.lic).revoke_reason, "FACTORY_TOKEN leak: made-up box");
      assert.equal(await renew(box.lic, box.device), 403, box.lic);
    }
    assert.equal(db.prepare("SELECT count(*) AS n FROM licenses WHERE device = ?").get(dev(0xf3)).n, 0, "the spare record minted nothing");
    // The real records stand; the suspect ones are revoked.
    const revoked = (id) => !!db.prepare("SELECT revoked_at FROM maker_acceptances WHERE id = ?").get(id).revoked_at;
    assert.deepEqual([A, B, C, D].map((x) => revoked(x.id)), [false, false, false, false]);
    assert.deepEqual([early, F1, stealA, fakeB, newD, takeE].map((x) => revoked(x.id)).concat(revoked(spare)), Array(7).fill(true));
  } finally {
    Date.now = realNow;
  }
});
