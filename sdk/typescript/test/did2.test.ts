/** SVRP-DID-002 tests. The vectors are shared with the Python SDK. */

import assert from "node:assert/strict";
import { createHash, webcrypto } from "node:crypto";
import { readFileSync } from "node:fs";
import { describe, test } from "node:test";

import {
  Did2Error,
  LibertyNetError,
  applyDid2Event,
  createDid2Genesis,
  did2CanonicalJson,
  did2KeyHash,
  ed25519Signer,
  parseDid,
  parseDid2,
  parseDid2Json,
  rotateDid2,
  verifyDid2Genesis,
  verifyDid2Log,
  verifyDid2Proof,
  verifyIdBinding,
  type Did2Signer,
  type Did2State,
} from "../src/index.ts";

type Case = Record<string, any>;
const VECTORS: Record<string, Case[]> = JSON.parse(
  readFileSync(new URL("../../test-vectors/svrp-did-002.json", import.meta.url), "utf8"),
);

const field = (c: Case, name: string): any =>
  c[`${name}_raw`] === undefined ? c[name] : parseDid2Json(c[`${name}_raw`]);

const refusal = (code: string) => (e: unknown) => {
  assert.ok(e instanceof Did2Error, String(e));
  assert.equal(e.code, code);
  return true;
};

/** Run each case and require the answer the vector gives. */
function vectors(
  section: string,
  run: (c: Case) => unknown,
  verify: (value: any, c: Case) => void = () => {},
): void {
  describe(section, () => {
    for (const c of VECTORS[section]!) {
      test(c["id"], async () => {
        const want = c["sdk_expect"] ?? c["expect"];
        if (want === "valid") verify(await run(c), c);
        else await assert.rejects(async () => run(c), refusal(want));
      });
    }
  });
}

const text = (b: Uint8Array): string => new TextDecoder().decode(b);

describe("did_parse", () => {
  for (const c of VECTORS["did_parse"]!) {
    test(c["id"], () => {
      const parsed = parseDid2(c["input"]);
      if (c["class"] !== "v2") return assert.equal(parsed, null);
      assert.equal(parsed?.type, c["type"]);
      assert.equal(`did:svrp:2:${parsed?.type}:${parsed?.id}`, c["input"]);
      // The version 1 helpers must not mistake it for one of theirs.
      assert.equal(parseDid(c["input"]), null);
      assert.equal(verifyIdBinding(c["input"], "00".repeat(32)), false);
    });
  }
});

vectors(
  "canonical_json",
  (c) => did2CanonicalJson(field(c, "input")),
  (out, c) => assert.equal(text(out), c["canonical"]),
);

vectors(
  "keys",
  (c) => did2KeyHash(field(c, "key")),
  (out, c) => assert.equal(out, c["key_hash"]),
);

vectors(
  "genesis",
  (c) => verifyDid2Genesis(field(c, "genesis"), c["claimed_did"]),
  (state: Did2State, c) => {
    assert.equal(state.did, c["did"]);
    assert.equal(state.head_hash, c["genesis_hash"]);
    assert.equal(text(did2CanonicalJson(field(c, "genesis"))), c["canonical"]);
  },
);

vectors(
  "key_log",
  (c) => verifyDid2Log(c["did"], c["genesis"], field(c, "events"), c["trusted_head"]),
  (state, c) => assert.deepEqual(state, c["final_state"]),
);

vectors("signatures", (c) =>
  verifyDid2Proof(
    c["key"],
    field(c, "proof"),
    c["context"],
    new Uint8Array(Buffer.from(c["payload_hex"], "hex")),
  ),
);

const seed = (name: string): Uint8Array =>
  new Uint8Array(createHash("sha256").update(`libertynet-sdk-test:${name}`).digest());

const [ACTIVE, NEXT, RECOVERY, NEXT_2] = ["active", "next", "recovery", "next-2"].map((n) =>
  ed25519Signer(seed(n)),
) as [Did2Signer, Did2Signer, Did2Signer, Did2Signer];

const newIdentity = () =>
  createDid2Genesis({
    type: "a",
    activeKey: ACTIVE.key,
    recoveryKey: RECOVERY.key,
    nextKeyHash: did2KeyHash(NEXT.key),
  });

const rotate = (state: Did2State, over: Partial<Parameters<typeof rotateDid2>[1]> = {}) =>
  rotateDid2(state, {
    current: ACTIVE,
    next: NEXT,
    nextKeyHash: did2KeyHash(NEXT_2.key),
    ...over,
  });

describe("genesis and rotation helpers", () => {
  test("give the same documents as the Python SDK", async () => {
    const want = VECTORS["sdk_helpers"]![0]!;
    const { genesis, state } = newIdentity();
    const { event, state: after } = await rotate(state);
    assert.deepEqual(genesis, want["genesis"]);
    assert.equal(state.did, want["did"]);
    assert.deepEqual(event, want["event"]);
    assert.equal(after.head_hash, want["head_hash"]);
    assert.equal(after.did, state.did);
    assert.deepEqual(after.active_key, NEXT.key);
    assert.deepEqual(await verifyDid2Log(state.did, genesis, [event]), after);
  });

  test("rotation refuses the wrong keys", async () => {
    const { state } = newIdentity();
    await assert.rejects(rotate(state, { next: NEXT_2 }), refusal("ERR_NEXT_KEY_COMMITMENT"));
    await assert.rejects(rotate(state, { current: RECOVERY }), refusal("ERR_SIGNATURE"));
    await assert.rejects(
      rotate(state, { nextKeyHash: did2KeyHash(ACTIVE.key) }),
      refusal("ERR_KEY_REUSE"),
    );
    const liar: Did2Signer = { key: NEXT.key, sign: NEXT_2.sign };
    await assert.rejects(rotate(state, { next: liar }), refusal("ERR_SIGNATURE"));
  });

  test("genesis refuses a shared key", () => {
    assert.throws(
      () =>
        createDid2Genesis({
          type: "a",
          activeKey: ACTIVE.key,
          recoveryKey: ACTIVE.key,
          nextKeyHash: did2KeyHash(NEXT.key),
        }),
      refusal("ERR_KEY_REUSE"),
    );
  });

  test("a changed or shortened log is refused", async () => {
    const { genesis, state } = newIdentity();
    const { event, state: after } = await rotate(state);
    const bad = structuredClone(event);
    bad.body.next_key_hash = "00".repeat(32);
    await assert.rejects(applyDid2Event(state, bad), refusal("ERR_SIGNATURE"));
    // The shortened log is valid by itself; only the remembered head exposes it.
    assert.deepEqual(await verifyDid2Log(state.did, genesis, []), state);
    for (const seen of [
      { seq: after.seq, head_hash: after.head_hash },
      { seq: -1, head_hash: state.head_hash },
    ]) {
      await assert.rejects(verifyDid2Log(state.did, genesis, [], seen), refusal("ERR_ROLLBACK"));
    }
  });

  test("changing an event while it is being checked changes nothing", async () => {
    const { state } = newIdentity();
    const { event, state: after } = await rotate(state);
    const pending = applyDid2Event(state, event);
    event.body.active_key = ACTIVE.key;
    assert.deepEqual(await pending, after);
  });

  test("ES256 signatures are normalised to low s", async () => {
    // Half of all ordinary P-256 signatures have a high s, so make several.
    const p256Signer = async (): Promise<Did2Signer> => {
      const alg = { name: "ECDSA", namedCurve: "P-256" };
      const pair = await webcrypto.subtle.generateKey(alg, true, ["sign", "verify"]);
      const raw = new Uint8Array(await webcrypto.subtle.exportKey("raw", pair.publicKey));
      const compressed = Buffer.from([2 + (raw[64]! & 1), ...raw.subarray(1, 33)]);
      return {
        key: { alg: "ES256", public_key: compressed.toString("hex") },
        sign: async (m) =>
          new Uint8Array(
            await webcrypto.subtle.sign({ name: "ECDSA", hash: "SHA-256" }, pair.privateKey, m),
          ),
      };
    };
    const keys = await Promise.all(Array.from({ length: 18 }, p256Signer));
    let { state } = createDid2Genesis({
      type: "h",
      activeKey: keys[0]!.key,
      recoveryKey: RECOVERY.key,
      nextKeyHash: did2KeyHash(keys[1]!.key),
    });
    for (let i = 0; i < 16; i++) {
      ({ state } = await rotateDid2(state, {
        current: keys[i]!,
        next: keys[i + 1]!,
        nextKeyHash: did2KeyHash(keys[i + 2]!.key),
      }));
    }
    assert.equal(state.seq, 16);
  });

  test("values JSON cannot express are refused", () => {
    for (const v of [undefined, { a: undefined }, [, 1], -0, 1n, new Date(), NaN]) {
      assert.throws(() => did2CanonicalJson(v), refusal("ERR_MALFORMED"));
    }
  });

  test("errors are SDK errors and carry no input", () => {
    assert.throws(
      () => verifyDid2Genesis({ secret: "do-not-echo" }),
      (e) => e instanceof LibertyNetError && !String(e).includes("do-not-echo"),
    );
  });
});
