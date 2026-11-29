// Engine license signatures (teaport#474): JCS of a payload, and an SSH signature (SSHSIG,
// OpenSSH's PROTOCOL.sshsig) over it, made with WebCrypto Ed25519. What `ssh-keygen -Y sign
// -n <namespace>` makes over the same bytes, and what `ssh-keygen -Y verify` and the engine
// check (the wire format: the design's appendix, teaport-license-key-design.md).
//
// The signing key is LICENSE_SIGNING_KEY (a Worker secret): a PKCS#8 PEM, as `openssl
// genpkey -algorithm ed25519` writes it. LICENSE_PUBKEY (a var) is its OpenSSH public line,
// `ssh-ed25519 AAAA... <LICENSE_KID>`, the one the engine trusts under that label. The
// Worker signs only when the secret's key is the one the line names (signer()), so a
// Worker deployed before the key exists, or with the wrong one, signs nothing.

const enc = new TextEncoder();

// --- JCS (RFC 8785) ------------------------------------------------------------------------

// JCS of <v>, for the values a license payload holds: objects of strings and non-negative
// safe integers (and arrays of them, for the revocation list). Keys sorted by UTF-16 code
// units (what Array.prototype.sort compares), no whitespace, strings escaped as
// JSON.stringify escapes them (RFC 8785 3.2.2.2 is that). Anything else throws: a float,
// a negative, a boolean or null has no place in a payload, so none is ever signed.
export function jcs(v) {
  if (typeof v === "string") return JSON.stringify(v);
  if (typeof v === "number") {
    if (!Number.isSafeInteger(v) || v < 0 || Object.is(v, -0)) throw new TypeError(`JCS: not a non-negative integer: ${v}`);
    return String(v);
  }
  if (Array.isArray(v)) return `[${v.map(jcs).join(",")}]`;
  if (typeof v === "object" && v !== null) {
    return `{${Object.keys(v).sort().map((k) => `${JSON.stringify(k)}:${jcs(v[k])}`).join(",")}}`;
  }
  throw new TypeError(`JCS: not a payload value: ${typeof v}`);
}

// --- SSH wire encoding ---------------------------------------------------------------------

function concat(parts) {
  const out = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
  let at = 0;
  for (const p of parts) { out.set(p, at); at += p.length; }
  return out;
}

// An SSH "string": a uint32 big-endian length, then the bytes.
function sshString(bytes) {
  if (typeof bytes === "string") bytes = enc.encode(bytes);
  const out = new Uint8Array(4 + bytes.length);
  new DataView(out.buffer).setUint32(0, bytes.length);
  out.set(bytes, 4);
  return out;
}

// The strings of <bytes> in order, or null when it is not exactly a run of strings.
function sshStrings(bytes, at = 0) {
  const out = [];
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  while (at < bytes.length) {
    if (at + 4 > bytes.length) return null;
    const n = view.getUint32(at);
    if (at + 4 + n > bytes.length) return null;
    out.push(bytes.subarray(at + 4, at + 4 + n));
    at += 4 + n;
  }
  return out;
}

const same = (a, b) => a.length === b.length && a.every((x, i) => x === b[i]);
const MAGIC = enc.encode("SSHSIG");
const ED25519 = "ssh-ed25519";

// The public key blob of an Ed25519 key: string "ssh-ed25519", string <32 bytes>.
export function pubkeyBlob(raw) {
  return concat([sshString(ED25519), sshString(raw)]);
}

export function b64(bytes) {
  let s = "";
  for (const b of bytes) s += String.fromCharCode(b);
  return btoa(s);
}

function unb64(s) {
  return Uint8Array.from(atob(s), (c) => c.charCodeAt(0));
}

// The 32-byte key and label of an OpenSSH public line, `ssh-ed25519 <base64 blob> <label>`,
// else null (another key type, a blob that does not say ssh-ed25519, no label).
export function parsePubkeyLine(line) {
  const m = /^ssh-ed25519 ([A-Za-z0-9+/]+={0,2}) (\S+)$/.exec(typeof line === "string" ? line.trim() : "");
  if (!m) return null;
  let blob;
  try { blob = unb64(m[1]); } catch { return null; }
  const s = sshStrings(blob);
  if (!s || s.length !== 2 || new TextDecoder().decode(s[0]) !== ED25519 || s[1].length !== 32) return null;
  return { raw: s[1].slice(), label: m[2] };
}

// What an SSHSIG signature signs for <message> under <namespace>: "SSHSIG", string
// namespace, string "" (reserved), string "sha512", string SHA-512(message).
export async function signedData(namespace, message) {
  const h = new Uint8Array(await crypto.subtle.digest("SHA-512", message));
  return concat([MAGIC, sshString(namespace), sshString(""), sshString("sha512"), sshString(h)]);
}

// The SSHSIG blob: "SSHSIG", uint32 1, string publickey, string namespace, string "",
// string "sha512", string signature (string "ssh-ed25519", string <64 bytes>).
export function sshsigBlob(rawPub, namespace, sig) {
  const version = new Uint8Array([0, 0, 0, 1]);
  return concat([MAGIC, version, sshString(pubkeyBlob(rawPub)), sshString(namespace), sshString(""),
                 sshString("sha512"), sshString(concat([sshString(ED25519), sshString(sig)]))]);
}

// An SSHSIG blob's parts, {pub (32 bytes), namespace, hash, sig (64 bytes)}, else null.
// Ed25519 only.
export function parseSshsig(blob) {
  if (blob.length < 10 || !same(blob.subarray(0, 6), MAGIC)) return null;
  if (new DataView(blob.buffer, blob.byteOffset).getUint32(6) !== 1) return null;
  const s = sshStrings(blob, 10);
  if (!s || s.length !== 5 || s[2].length !== 0) return null;
  const pk = sshStrings(s[0]), sg = sshStrings(s[4]);
  const dec = new TextDecoder();
  if (!pk || pk.length !== 2 || dec.decode(pk[0]) !== ED25519 || pk[1].length !== 32) return null;
  if (!sg || sg.length !== 2 || dec.decode(sg[0]) !== ED25519 || sg[1].length !== 64) return null;
  return { pub: pk[1].slice(), namespace: dec.decode(s[1]), hash: dec.decode(s[3]), sig: sg[1].slice() };
}

// The ASCII armor `ssh-keygen -Y sign` writes: base64 wrapped at 70 columns.
export function armor(blob) {
  const lines = b64(blob).match(/.{1,70}/g);
  return `-----BEGIN SSH SIGNATURE-----\n${lines.join("\n")}\n-----END SSH SIGNATURE-----\n`;
}

// --- the signer ----------------------------------------------------------------------------

// The DER of a PKCS#8 PEM ("-----BEGIN PRIVATE KEY-----"), else null.
function pemDer(pem) {
  const m = /-----BEGIN PRIVATE KEY-----([A-Za-z0-9+/=\s]+)-----END PRIVATE KEY-----/.exec(pem ?? "");
  if (!m) return null;
  try { return unb64(m[1].replace(/\s+/g, "")); } catch { return null; }
}

const signers = new Map();   // secret + line -> signer, per isolate

export function resetSigners() { signers.clear(); }

// A signer for <pem>, whose public key must be the one <line> names under <kid>: {kid,
// sign(namespace, message) -> the SSHSIG blob}. null when it cannot sign as that key: no
// secret, no line, a line for another label, a PEM that is not an Ed25519 key, or a key
// that is not the line's. The last is found by signing a probe and verifying it with the
// line's key, so what passes is exactly what the engine will accept.
export async function signer(pem, line, kid) {
  if (!pem || !line || !kid) return null;
  const memo = `${kid}\n${line}\n${pem}`;
  if (signers.has(memo)) return signers.get(memo);
  const s = await makeSigner(pem, line, kid);
  if (s) signers.set(memo, s);   // a failure is tried again: the secret may be put meanwhile
  return s;
}

async function makeSigner(pem, line, kid) {
  const pub = parsePubkeyLine(line);
  const der = pemDer(pem);
  if (!pub || pub.label !== kid || !der) return null;
  let priv, verifier;
  try {
    priv = await crypto.subtle.importKey("pkcs8", der, { name: "Ed25519" }, false, ["sign"]);
    verifier = await crypto.subtle.importKey("raw", pub.raw, { name: "Ed25519" }, false, ["verify"]);
    const probe = enc.encode(`teaport-license-probe:${kid}`);
    const sig = await crypto.subtle.sign("Ed25519", priv, probe);
    if (!(await crypto.subtle.verify("Ed25519", verifier, sig, probe))) return null;
  } catch {
    return null;
  }
  return {
    kid,
    async sign(namespace, message) {
      const sig = new Uint8Array(await crypto.subtle.sign("Ed25519", priv, await signedData(namespace, message)));
      return sshsigBlob(pub.raw, namespace, sig);
    },
  };
}
