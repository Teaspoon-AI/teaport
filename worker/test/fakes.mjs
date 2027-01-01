// The fakes of the download gate's bindings the tests share: R2 buckets in memory, and D1 as
// a real SQLite database (node:sqlite, Node 22.13+) built from migrations/, so the schema
// and every query run as written. Not a test file itself (the tests are *.test.mjs).
import { readFileSync, readdirSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";

export const MIGRATIONS = new URL("../migrations/", import.meta.url);
export const SHA = "33334d85d3f087da738131fcfe5ee6f862859c8130c4bbdd0aad441aff34effb";

export function bucket(objects) {
  const meta = (key, o) => ({
    key, size: o.bytes.length, httpEtag: `"etag-${key}"`,
    writeHttpMetadata(h) {   // as R2's: the object's stored HTTP metadata
      h.set("content-type", o.type ?? "application/octet-stream");
      if (o.cacheControl) h.set("cache-control", o.cacheControl);
    },
  });
  return {
    objects,
    async head(key) { const o = objects.get(key); return o ? meta(key, o) : null; },
    async get(key, opts) {
      const o = objects.get(key);
      if (!o) return null;
      const r = opts?.range;
      const bytes = r ? o.bytes.slice(r.offset, r.offset + r.length) : o.bytes;
      return { ...meta(key, o), range: r, body: bytes,
               async json() { return JSON.parse(new TextDecoder().decode(o.bytes)); } };
    },
  };
}

export function d1() {
  const db = new DatabaseSync(":memory:");
  for (const f of readdirSync(MIGRATIONS).filter((n) => n.endsWith(".sql")).sort()) {
    db.exec(readFileSync(new URL(f, MIGRATIONS), "utf8"));
  }
  return asD1(db);
}

// Any node:sqlite database as a D1 binding. meta.changes counts as D1's does: every row the
// statement wrote, its triggers' too (an applianceMove is 2: the key, and license_makers),
// not SQLite's changes(), which leaves them out and once hid a production bug.
export const changesOf = (db, write) => {
  const total = () => Number(db.prepare("SELECT total_changes() AS t").get().t);
  const before = total();
  write();
  return total() - before;
};

export function asD1(db) {
  return {
    db,
    prepare(sql) {
      let args = [];
      const stmt = {
        bind(...a) { args = a; return stmt; },
        async run() { return { success: true, meta: { changes: changesOf(db, () => db.prepare(sql).run(...args)) } }; },
        async first() { return db.prepare(sql).get(...args) ?? null; },
      };
      return stmt;
    },
  };
}

// A channel's manifest naming the license, and, when given, the Commercial License Terms
// ({version, sha256}).
export function manifest(version = "1.0", sha = SHA, terms = undefined) {
  const engine = { eula: { version, sha256: sha }, ...(terms ? { terms } : {}) };
  return { bytes: new TextEncoder().encode(JSON.stringify({ engine })) };
}
