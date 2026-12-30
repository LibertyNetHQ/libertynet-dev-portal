/**
 * SVRP-DID-002: identities that survive a key change (`did:svrp:2:<type>:<32hex>`).
 *
 * A version 1 DID is a hash of one key, so losing the key loses the identity. A
 * version 2 DID is a hash of a *genesis document*, and a signed log of events
 * moves it from key to key while the DID stays the same. Checking one therefore
 * needs the genesis document and the whole log, not a public key:
 *
 *     did = "did:svrp:2:" + type + ":" + hex(SHA-256(tag + canonicalJson(genesis)))[0..32]
 *
 * Every function here either returns a checked value or throws {@link Did2Error}
 * with the specification's error code. The Python SDK runs the same vectors
 * (`sdk/test-vectors/svrp-did-002.json`) and must give the same answer on each.
 *
 * **Not supported, and refused with** `ERR_UNSUPPORTED`: verifying signatures by
 * hybrid `Ed25519+ML-DSA-65` keys and by passkeys (keys with an `rp_id`). Such
 * keys still parse, and a genesis document that names one still yields its DID. A
 * hybrid signature is never accepted on its Ed25519 half alone.
 *
 * P-256 signatures are checked by WebCrypto, which is why everything that checks
 * a signature is async.
 */

import * as ed from "@noble/ed25519";
import { sha256 } from "@noble/hashes/sha256";
import { sha512 } from "@noble/hashes/sha512";
import { LibertyNetError } from "./errors.ts";

// @noble/ed25519 v2 needs a sync SHA-512 to expose sync sign. Setting it twice is harmless.
ed.etc.sha512Sync = (...m) => sha512(ed.etc.concatBytes(...m));

const MESSAGES = {
  ERR_DID_SYNTAX: "not a valid SVRP DID",
  ERR_MALFORMED: "the document is not in the form the specification requires",
  ERR_KEY_INVALID: "a public key is not a usable curve point",
  ERR_KEY_REUSE: "a key is used in two roles, or a retired key is used again",
  ERR_ID_BINDING: "the DID does not derive from this genesis document",
  ERR_SEQ: "the event is not the next one in the log",
  ERR_PREV_HASH: "the event does not follow the current head of the log",
  ERR_NEXT_KEY_COMMITMENT: "the new key is not the one committed to earlier",
  ERR_ALG_MISMATCH: "the proof names a different algorithm from the key",
  ERR_SIGNATURE: "a signature does not verify",
  ERR_WEBAUTHN: "passkey data is missing, or present where it must not be",
  ERR_ROLLBACK: "the log is older than, or differs from, one already seen",
  ERR_UNSUPPORTED: "this SDK cannot verify signatures by hybrid or passkey keys",
} as const;

export type Did2ErrorCode = keyof typeof MESSAGES;

/** A version 2 identity was refused. `code` is the specification's error code. */
export class Did2Error extends LibertyNetError {
  constructor(code: Did2ErrorCode) {
    super(code, MESSAGES[code]);
  }
}

/** `h` human, `a` agent, `d` device, `r` robot, `n` node, `s` service. */
export type Did2Type = "h" | "a" | "d" | "r" | "n" | "s";

export interface ParsedDid2 {
  readonly did: string;
  readonly type: Did2Type;
  /** The first 128 bits of the genesis hash, as 32 hex characters. */
  readonly id: string;
}

export interface Did2Key {
  alg: "Ed25519" | "ES256" | "Ed25519+ML-DSA-65";
  /** Lowercase hex: 32 bytes for Ed25519, a 33-byte compressed point for ES256. */
  public_key: string;
  /** Present on passkeys only. */
  rp_id?: string;
}

export interface Did2Genesis {
  active_key: Did2Key;
  next_key_hash: string;
  recovery_key: Did2Key;
  type: Did2Type;
  version: 2;
}

export interface Did2Proof {
  alg: Did2Key["alg"];
  signature: string;
  webauthn?: { authenticator_data: string; client_data_json: string };
}

export interface Did2Event {
  body: {
    active_key: Did2Key;
    did: string;
    event_type: "rotate" | "recover";
    next_key_hash: string;
    prev_event_hash: string;
    /** `recover` only. */
    recovery_key?: Did2Key;
    seq: number;
    version: 2;
  };
  proofs: { authorizer: Did2Proof; next: Did2Proof; new_recovery?: Did2Proof };
}

/** Who controls the DID after the last checked event. */
export interface Did2State {
  readonly did: string;
  readonly seq: number;
  readonly head_hash: string;
  readonly active_key: Did2Key;
  readonly next_key_hash: string;
  readonly recovery_key: Did2Key;
}

export type Did2Context =
  | "ROTATE"
  | "RECOVER"
  | "DELEGATION"
  | "REVOCATION"
  | "UPGRADE"
  | "MESSAGE";

/**
 * A public key and something that signs with its private half.
 *
 * `sign` receives the exact bytes to sign and returns the raw 64-byte signature,
 * so the private key can stay in a keychain or an HSM.
 */
export interface Did2Signer {
  readonly key: Did2Key;
  sign(message: Uint8Array): Uint8Array | Promise<Uint8Array>;
}

const PK_LEN: Record<string, number> = { Ed25519: 32, ES256: 33, "Ed25519+ML-DSA-65": 32 + 1952 };
const SIG_LEN: Record<string, number> = { Ed25519: 64, ES256: 64, "Ed25519+ML-DSA-65": 64 + 3309 };
const CONTEXTS = ["ROTATE", "RECOVER", "DELEGATION", "REVOCATION", "UPGRADE", "MESSAGE"];
const MAX_DEPTH = 32;
const MAX_TEXT = 4 * 1024 * 1024;

const DID2_RE = /^did:svrp:2:([hadrns]):([0-9a-f]{32})$/;
const DID1_RE = /^did:svrp:(?:(?:h:)?[0-9a-f]{64}|[hadrns]:[0-9a-f]{8}(?:[0-9a-f]{2})?)$/;
const PRINTABLE_RE = /^[\x20-\x7e]*$/;
const HEX_RE = /^(?:[0-9a-f]{2})*$/;
const LABEL_RE = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/;

type Obj = Record<string, unknown>;

/**
 * Parse a version 2 DID. Returns `null` for anything else, v1 included.
 *
 * Nothing is normalised: upper case, whitespace, fragments and query strings are
 * all refused. A DID that parses is well formed, not yet verified.
 */
export function parseDid2(did: string): ParsedDid2 | null {
  const m = typeof did === "string" ? DID2_RE.exec(did) : null;
  return m ? { did, type: m[1] as Did2Type, id: m[2]! } : null;
}

// --- canonical JSON ---------------------------------------------------------

function check(ok: unknown, code: Did2ErrorCode = "ERR_MALFORMED"): asserts ok {
  if (!ok) throw new Did2Error(code);
}

function isObject(v: unknown): v is Obj {
  if (typeof v !== "object" || v === null) return false;
  const proto = Object.getPrototypeOf(v);
  return proto === Object.prototype || proto === null;
}

function canonical(v: unknown, depth = 0): string {
  if (typeof v === "string") {
    check(PRINTABLE_RE.test(v));
    return `"${v.replace(/["\\]/g, "\\$&")}"`;
  }
  if (typeof v === "number") {
    check(Number.isSafeInteger(v) && v >= 0 && !Object.is(v, -0));
    return String(v);
  }
  check(depth < MAX_DEPTH);
  if (Array.isArray(v)) {
    return `[${Array.from(v, (x) => canonical(x, depth + 1)).join(",")}]`;
  }
  check(isObject(v));
  const o = v;
  // Names are ASCII, so the default UTF-16 sort is also the byte order.
  const members = Object.keys(o)
    .sort()
    .map((k) => `${canonical(k)}:${canonical(o[k], depth + 1)}`);
  return `{${members.join(",")}}`;
}

/**
 * The bytes that get hashed and signed.
 *
 * A subset of RFC 8785: objects, arrays, printable ASCII strings and integers from
 * 0 to 2^53-1. Members are sorted and there is no whitespace. `null`, booleans,
 * fractions, negative numbers and `undefined` members are refused.
 */
export function did2CanonicalJson(value: unknown): Uint8Array {
  return new TextEncoder().encode(canonical(value));
}

const TOKEN_RE = /[ \t\n\r]*(?:([{}[\],:])|("(?:[^"\\\x00-\x1f]|\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4}))*")|(0|[1-9][0-9]{0,15})(?![0-9.eE]))/y;

/**
 * Parse JSON text you received, refusing what an ordinary parser forgives.
 *
 * `JSON.parse` keeps the last of two members with the same name, and reads `1.0`
 * as `1`, so two readers can disagree about what a document says. Use this on text
 * from the network before handing the result to the functions below.
 */
export function parseDid2Json(text: string): unknown {
  check(typeof text === "string" && text.length <= MAX_TEXT);
  let pos = 0;

  const next = (): { punct?: string; value?: string | number } => {
    TOKEN_RE.lastIndex = pos;
    const m = TOKEN_RE.exec(text);
    check(m);
    pos = TOKEN_RE.lastIndex;
    if (m[1]) return { punct: m[1] };
    // Only a complete string or integer literal gets here, never a whole document.
    return { value: JSON.parse(m[2] ?? m[3]!) as string | number };
  };

  const parse = (token: ReturnType<typeof next>, depth: number): unknown => {
    if (token.value !== undefined) return token.value;
    check((token.punct === "{" || token.punct === "[") && depth < MAX_DEPTH);
    const close = token.punct === "{" ? "}" : "]";
    const names = new Set<string>();
    const members: [string, unknown][] = [];
    const items: unknown[] = [];
    let t = next();
    while (t.punct !== close) {
      if (close === "}") {
        const name = t.value;
        check(typeof name === "string" && !names.has(name) && next().punct === ":");
        names.add(name);
        members.push([name, parse(next(), depth + 1)]);
      } else {
        items.push(parse(t, depth + 1));
      }
      t = next();
      if (t.punct === close) break;
      check(t.punct === ",");
      t = next();
      check(t.punct !== close);
    }
    // fromEntries defines own members, so a name like "__proto__" is only a name.
    return close === "}" ? Object.fromEntries(members) : items;
  };

  const value = parse(next(), 0);
  check(/^[ \t\n\r]*$/.test(text.slice(pos)));
  canonical(value);
  return value;
}

function members(v: unknown, required: string[], optional: string[] = []): asserts v is Obj {
  check(isObject(v));
  const keys = Object.keys(v);
  check(required.every((k) => keys.includes(k)));
  check(keys.every((k) => required.includes(k) || optional.includes(k)));
}

function hex(v: unknown, nbytes?: number): void {
  check(typeof v === "string" && HEX_RE.test(v));
  check(nbytes === undefined || v.length === 2 * nbytes);
}

const toHex = ed.etc.bytesToHex;
const fromHex = ed.etc.hexToBytes;

function taggedHash(tag: string, value: unknown): string {
  return toHex(sha256(new TextEncoder().encode(tag + canonical(value))));
}

// --- keys -------------------------------------------------------------------

/** Canonically encoded, on the curve, and not one of the eight small-order points. */
function ed25519Point(bytes: Uint8Array): InstanceType<typeof ed.ExtendedPoint> | null {
  try {
    const p = ed.ExtendedPoint.fromHex(bytes, false);
    return p.isSmallOrder() ? null : p;
  } catch {
    return null;
  }
}

// WebCrypto takes uncompressed P-256 points only, so the y coordinate is worked
// out here. This is arithmetic on a public value; the signature check is WebCrypto's.
const P256_P = 0xffffffff00000001000000000000000000000000ffffffffffffffffffffffffn;
const P256_N = 0xffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551n;
const P256_B = 0x5ac635d8aa3a93e7b3ebbd55769886bc651d06b0cc53b0f63bce3c3e27d2604bn;

const toBigInt = (b: Uint8Array): bigint => BigInt(`0x${toHex(b)}`);
const toBytes32 = (n: bigint): Uint8Array => fromHex(n.toString(16).padStart(64, "0"));

/** The uncompressed form of a 33-byte compressed point, or `null` if it is not one. */
function p256Uncompressed(b: Uint8Array): Uint8Array | null {
  const x = toBigInt(b.subarray(1));
  if ((b[0] !== 2 && b[0] !== 3) || x >= P256_P) return null;
  const y2 = (((x * x * x - 3n * x + P256_B) % P256_P) + P256_P) % P256_P;
  let y = 1n;
  for (let e = (P256_P + 1n) / 4n, base = y2; e > 0n; e >>= 1n, base = (base * base) % P256_P) {
    if (e & 1n) y = (y * base) % P256_P;
  }
  if ((y * y) % P256_P !== y2) return null;
  if (Number(y & 1n) !== (b[0]! & 1)) y = P256_P - y;
  return ed.etc.concatBytes(Uint8Array.of(4), toBytes32(x), toBytes32(y));
}

function isDomain(s: unknown): boolean {
  if (typeof s !== "string" || s.length > 253) return false;
  const labels = s.split(".");
  return labels.length >= 2 && labels.every((x) => LABEL_RE.test(x));
}

function keyForm(k: unknown): asserts k is Did2Key {
  members(k, ["alg", "public_key"], ["rp_id"]);
  check(typeof k["alg"] === "string" && Object.hasOwn(PK_LEN, k["alg"]));
  hex(k["public_key"], PK_LEN[k["alg"]]);
  check(!("rp_id" in k) || (k["alg"] === "ES256" && isDomain(k["rp_id"])));
}

function keyPoint(k: Did2Key): void {
  const pk = fromHex(k.public_key);
  const point = k.alg === "ES256" ? p256Uncompressed(pk) : ed25519Point(pk.subarray(0, 32));
  check(point !== null, "ERR_KEY_INVALID");
}

const keyHash = (k: Did2Key): string => taggedHash("SVRP-DID-002:KEY:", k);

/** The commitment to a key: what goes in `next_key_hash`. */
export function did2KeyHash(key: Did2Key): string {
  canonical(key);
  keyForm(key);
  keyPoint(key);
  return keyHash(key);
}

/** Same key, or a hybrid key that contains the same component. Ignores `rp_id`. */
function sharesMaterial(a: Did2Key, b: Did2Key): boolean {
  const parts = (k: Did2Key): string[] => {
    if (k.alg === "ES256") return [`p256:${k.public_key}`];
    const parts = [`ed25519:${k.public_key.slice(0, 64)}`];
    if (k.alg !== "Ed25519") parts.push(`mldsa65:${k.public_key.slice(64)}`);
    return parts;
  };
  const other = parts(b);
  return parts(a).some((p) => other.includes(p));
}

// --- genesis ----------------------------------------------------------------

/**
 * Check a genesis document and return the identity it creates.
 *
 * Pass `claimedDid` whenever somebody gave you a DID: it must be the one this
 * document produces. A valid genesis document does not prove that its author holds
 * the keys in it. Only a signature by the active key does.
 */
export function verifyDid2Genesis(genesis: unknown, claimedDid?: string): Did2State {
  // A private copy, so that changing the document later cannot change the state.
  const g: unknown = JSON.parse(canonical(genesis));
  members(g, ["active_key", "next_key_hash", "recovery_key", "type", "version"]);
  const { active_key: active, recovery_key: recovery, next_key_hash: next, type } = g;
  keyForm(active);
  keyForm(recovery);
  hex(next, 32);
  check(typeof type === "string" && /^[hadrns]$/.test(type));
  check(g["version"] === 2);
  keyPoint(active);
  keyPoint(recovery);
  check(
    !sharesMaterial(active, recovery) && next !== keyHash(active) && next !== keyHash(recovery),
    "ERR_KEY_REUSE",
  );
  const head = taggedHash("SVRP-DID-002:GENESIS:", g);
  const did = `did:svrp:2:${type}:${head.slice(0, 32)}`;
  check(claimedDid === undefined || claimedDid === did, "ERR_ID_BINDING");
  return {
    did,
    seq: 0,
    head_hash: head,
    active_key: active,
    next_key_hash: next as string,
    recovery_key: recovery,
  };
}

/**
 * Create an identity. The DID is `state.did`.
 *
 * Generate three independent keys first: active, next and recovery. Only the
 * *hash* of the next key goes in ({@link did2KeyHash}). Store the next and recovery
 * keys away from the active one: a DID whose next key is lost can never be rotated
 * or recovered.
 */
export function createDid2Genesis(opts: {
  type: Did2Type;
  activeKey: Did2Key;
  recoveryKey: Did2Key;
  nextKeyHash: string;
}): { genesis: Did2Genesis; state: Did2State } {
  const genesis: Did2Genesis = {
    active_key: opts.activeKey,
    next_key_hash: opts.nextKeyHash,
    recovery_key: opts.recoveryKey,
    type: opts.type,
    version: 2,
  };
  return { genesis, state: verifyDid2Genesis(genesis) };
}

// --- signatures -------------------------------------------------------------

function signingInput(context: string, alg: string, payload: Uint8Array): Uint8Array {
  const prefix = new TextEncoder().encode(`SVRP-DID-002:SIG:${context}:${alg}:`);
  return ed.etc.concatBytes(prefix, payload);
}

/**
 * Strict Ed25519. `ed.verify` is not enough: it multiplies the equation by the
 * cofactor, so it accepts signatures that the rest of the network refuses.
 */
function ed25519Ok(pk: Uint8Array, msg: Uint8Array, sig: Uint8Array): boolean {
  const a = ed25519Point(pk);
  const r = ed25519Point(sig.subarray(0, 32));
  const s = toBigInt(sig.slice(32).reverse());
  if (!a || !r || s >= ed.CURVE.n) return false;
  const digest = sha512(ed.etc.concatBytes(sig.subarray(0, 32), pk, msg));
  const k = toBigInt(digest.reverse()) % ed.CURVE.n;
  // `mul(n, false)` is the variable-time form; every value here is public.
  return ed.ExtendedPoint.BASE.mul(s, false).equals(r.add(a.mul(k, false)));
}

async function es256Ok(pk: Uint8Array, msg: Uint8Array, sig: Uint8Array): Promise<boolean> {
  const point = p256Uncompressed(pk);
  const r = toBigInt(sig.subarray(0, 32));
  const s = toBigInt(sig.subarray(32));
  if (!point || r < 1n || r >= P256_N || s < 1n || s > P256_N / 2n) return false;
  const params = { name: "ECDSA", namedCurve: "P-256" };
  const key = await crypto.subtle.importKey("raw", point, params, false, ["verify"]);
  return crypto.subtle.verify({ name: "ECDSA", hash: "SHA-256" }, key, sig, msg);
}

function proofForm(p: unknown): asserts p is Did2Proof {
  members(p, ["alg", "signature"], ["webauthn"]);
  check(typeof p["alg"] === "string" && Object.hasOwn(SIG_LEN, p["alg"]));
  hex(p["signature"]);
  if ("webauthn" in p) {
    const w = p["webauthn"];
    members(w, ["authenticator_data", "client_data_json"]);
    hex(w["authenticator_data"]);
    hex(w["client_data_json"]);
  }
}

async function verifyProof(
  key: Did2Key,
  proof: Did2Proof,
  context: string,
  payload: Uint8Array,
): Promise<void> {
  check(proof.alg === key.alg, "ERR_ALG_MISMATCH");
  const sig = fromHex(proof.signature);
  check(sig.length === SIG_LEN[key.alg]);
  check("rp_id" in key === "webauthn" in proof, "ERR_WEBAUTHN");
  check(key.alg !== "Ed25519+ML-DSA-65" && !("rp_id" in key), "ERR_UNSUPPORTED");
  const pk = fromHex(key.public_key);
  const msg = signingInput(context, key.alg, payload);
  const ok = key.alg === "ES256" ? await es256Ok(pk, msg, sig) : ed25519Ok(pk, msg, sig);
  check(ok, "ERR_SIGNATURE");
}

/**
 * Check one signature by a version 2 key. Rejects unless it is valid.
 *
 * Take `key` from a {@link Did2State} you verified, never from the message that
 * carries the signature.
 */
export async function verifyDid2Proof(
  key: unknown,
  proof: unknown,
  context: Did2Context,
  payload: Uint8Array,
): Promise<void> {
  canonical(key);
  canonical(proof);
  keyForm(key);
  proofForm(proof);
  check(CONTEXTS.includes(context));
  keyPoint(key);
  await verifyProof(key, proof, context, payload);
}

// --- the key log ------------------------------------------------------------

/** Check one `rotate` or `recover` event against `state` and return what follows. */
export async function applyDid2Event(state: Did2State, event: unknown): Promise<Did2State> {
  // Work on a private copy: the caller could change the object while a signature
  // is being checked, after the fields it covers were read.
  const ev: unknown = JSON.parse(canonical(event));
  members(ev, ["body", "proofs"]);
  const { body, proofs } = ev;
  check(isObject(body));
  check(body["event_type"] === "rotate" || body["event_type"] === "recover");
  const recover = body["event_type"] === "recover";
  const names = ["active_key", "did", "event_type", "next_key_hash", "prev_event_hash", "seq"];
  members(body, [...names, "version", ...(recover ? ["recovery_key"] : [])]);
  const active = body["active_key"];
  keyForm(active);
  const recovery = recover ? body["recovery_key"] : state.recovery_key;
  keyForm(recovery);
  hex(body["next_key_hash"], 32);
  hex(body["prev_event_hash"], 32);
  check(typeof body["seq"] === "number");
  check(body["version"] === 2);
  const did = body["did"];
  check(typeof did === "string");
  members(proofs, ["authorizer", "next"], recover ? ["new_recovery"] : []);
  const { authorizer, next, new_recovery: newRecovery } = proofs;
  proofForm(authorizer);
  proofForm(next);
  if (newRecovery !== undefined) proofForm(newRecovery);
  const recoveryChanged = canonical(recovery) !== canonical(state.recovery_key);
  check((newRecovery !== undefined) === recoveryChanged);
  check(!DID1_RE.test(did)); // well formed, but the wrong kind of DID
  check(DID2_RE.test(did), "ERR_DID_SYNTAX");
  keyPoint(active);
  keyPoint(recovery);

  check(did === state.did, "ERR_ID_BINDING");
  check(body["seq"] === state.seq + 1, "ERR_SEQ");
  check(body["prev_event_hash"] === state.head_hash, "ERR_PREV_HASH");
  check(keyHash(active) === state.next_key_hash, "ERR_NEXT_KEY_COMMITMENT");
  const committed = body["next_key_hash"] as string;
  check(
    !sharesMaterial(active, recovery) &&
      !sharesMaterial(active, state.active_key) &&
      !sharesMaterial(active, state.recovery_key) &&
      !sharesMaterial(recovery, state.active_key) &&
      ![active, recovery, state.active_key].some((k) => keyHash(k) === committed),
    "ERR_KEY_REUSE",
  );

  const payload = did2CanonicalJson(body);
  const context = recover ? "RECOVER" : "ROTATE";
  const authorizerKey = recover ? state.recovery_key : state.active_key;
  await verifyProof(authorizerKey, authorizer, context, payload);
  await verifyProof(active, next, context, payload);
  if (newRecovery !== undefined) await verifyProof(recovery, newRecovery, context, payload);

  return {
    did: state.did,
    seq: body["seq"],
    head_hash: taggedHash("SVRP-DID-002:EVENT:", body),
    active_key: active,
    next_key_hash: committed,
    recovery_key: recovery,
  };
}

/**
 * Check a whole identity and return who controls it now.
 *
 * A shortened log is still a valid log, with an older and perhaps stolen key at its
 * end. So remember the highest `{ seq, head_hash }` you have accepted for a DID and
 * pass it as `trustedHead`: a log that does not contain it is refused with
 * `ERR_ROLLBACK`.
 */
export async function verifyDid2Log(
  did: string,
  genesis: unknown,
  events: unknown,
  trustedHead?: { seq: number; head_hash: string },
): Promise<Did2State> {
  let state = verifyDid2Genesis(genesis, did);
  check(Array.isArray(events));
  const heads = [state.head_hash];
  for (const event of events) {
    state = await applyDid2Event(state, event);
    heads.push(state.head_hash);
  }
  if (trustedHead !== undefined) {
    const seen = heads[trustedHead.seq];
    check(seen !== undefined && seen === trustedHead.head_hash, "ERR_ROLLBACK");
  }
  return state;
}

/**
 * A {@link Did2Signer} from a 32-byte Ed25519 seed.
 *
 * The seed is not copied, sent or logged. Zero it yourself when you have finished
 * signing.
 */
export function ed25519Signer(secretKey: Uint8Array): Did2Signer {
  return {
    key: { alg: "Ed25519", public_key: toHex(ed.getPublicKey(secretKey)) },
    sign: (message) => ed.sign(message, secretKey),
  };
}

async function prove(signer: Did2Signer, context: string, payload: Uint8Array): Promise<Did2Proof> {
  const { alg } = signer.key;
  let sig = await signer.sign(signingInput(context, alg, payload));
  if (alg === "ES256" && sig.length === 64) {
    // Both s and n - s verify; the protocol accepts only the smaller.
    const s = toBigInt(sig.subarray(32));
    if (s > P256_N / 2n && s < P256_N) {
      sig = ed.etc.concatBytes(sig.slice(0, 32), toBytes32(P256_N - s));
    }
  }
  return { alg, signature: toHex(sig) };
}

/**
 * Move the identity to its committed next key.
 *
 * `current` holds the active key and `next` the key committed to earlier.
 * `nextKeyHash` commits to the key after that one, which must be freshly generated.
 * The event is verified before it is returned, so a wrong key fails here and never
 * yields an event that others would refuse.
 */
export async function rotateDid2(
  state: Did2State,
  opts: { current: Did2Signer; next: Did2Signer; nextKeyHash: string },
): Promise<{ event: Did2Event; state: Did2State }> {
  const body: Did2Event["body"] = {
    active_key: opts.next.key,
    did: state.did,
    event_type: "rotate",
    next_key_hash: opts.nextKeyHash,
    prev_event_hash: state.head_hash,
    seq: state.seq + 1,
    version: 2,
  };
  const payload = did2CanonicalJson(body);
  const event: Did2Event = {
    body,
    proofs: {
      authorizer: await prove(opts.current, "ROTATE", payload),
      next: await prove(opts.next, "ROTATE", payload),
    },
  };
  return { event, state: await applyDid2Event(state, event) };
}
