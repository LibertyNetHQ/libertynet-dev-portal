"""SVRP-DID-002 tests. The vectors are shared with the TypeScript SDK.

Parsing and genesis checks run on the standard library alone. Everything that
makes or checks a signature is skipped, visibly, without `cryptography`.
"""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from libertynet import (
    Did2Error,
    LibertyNetError,
    Signer,
    apply_did2_event,
    create_did2_genesis,
    did2_canonical_json,
    did2_key_hash,
    ed25519_signer,
    parse_did,
    parse_did2,
    parse_did2_json,
    rotate_did2,
    verify_did2_genesis,
    verify_did2_log,
    verify_did2_proof,
    verify_id_binding,
)

VECTORS = json.loads(
    (Path(__file__).parents[2] / "test-vectors" / "svrp-did-002.json").read_text()
)

HAS_CRYPTO = importlib.util.find_spec("cryptography") is not None
needs_crypto = pytest.mark.skipif(
    not HAS_CRYPTO, reason="signatures NOT checked: pip install cryptography"
)


def cases(section):
    return [pytest.param(c, id=c["id"]) for c in VECTORS[section]]


def field(case, name):
    raw = case.get(f"{name}_raw")
    return case[name] if raw is None else parse_did2_json(raw)


def expect(case, run):
    """Run it, and require the answer the vector gives. Returns the value if valid."""
    want = case.get("sdk_expect", case["expect"])
    if want == "valid":
        return run()
    with pytest.raises(Did2Error) as e:
        run()
    assert e.value.code == want
    return None


@pytest.mark.parametrize("case", cases("did_parse"))
def test_did_parse(case):
    parsed = parse_did2(case["input"])
    if case.get("class") == "v2":
        assert parsed.type == case["type"]
        assert parsed.did == case["input"] == f"did:svrp:2:{parsed.type}:{parsed.id}"
        # The version 1 helpers must not mistake it for one of theirs.
        assert parse_did(case["input"]) is None
        assert not verify_id_binding(case["input"], "00" * 32)
    else:
        assert parsed is None


@pytest.mark.parametrize("case", cases("canonical_json"))
def test_canonical_json(case):
    out = expect(case, lambda: did2_canonical_json(field(case, "input")))
    if out is not None:
        assert out.decode() == case["canonical"]


@pytest.mark.parametrize("case", cases("keys"))
def test_keys(case):
    out = expect(case, lambda: did2_key_hash(field(case, "key")))
    if out is not None:
        assert out == case["key_hash"]


@pytest.mark.parametrize("case", cases("genesis"))
def test_genesis(case):
    state = expect(
        case, lambda: verify_did2_genesis(field(case, "genesis"), case.get("claimed_did"))
    )
    if state is not None:
        assert (state.did, state.head_hash) == (case["did"], case["genesis_hash"])
        assert did2_canonical_json(field(case, "genesis")).decode() == case["canonical"]


@needs_crypto
@pytest.mark.parametrize("case", cases("key_log"))
def test_key_log(case):
    state = expect(
        case,
        lambda: verify_did2_log(
            case["did"], case["genesis"], field(case, "events"), case.get("trusted_head")
        ),
    )
    if state is not None:
        assert vars(state) == case["final_state"]


@needs_crypto
@pytest.mark.parametrize("case", cases("signatures"))
def test_signatures(case):
    expect(
        case,
        lambda: verify_did2_proof(
            case["key"], field(case, "proof"), case["context"], bytes.fromhex(case["payload_hex"])
        ),
    )


def seed(name):
    return hashlib.sha256(f"libertynet-sdk-test:{name}".encode()).digest()


if HAS_CRYPTO:
    ACTIVE, NEXT, RECOVERY, NEXT_2 = (
        ed25519_signer(seed(n)) for n in ("active", "next", "recovery", "next-2")
    )


def new_identity():
    return create_did2_genesis(
        type="a",
        active_key=ACTIVE.key,
        recovery_key=RECOVERY.key,
        next_key_hash=did2_key_hash(NEXT.key),
    )


def rotate(state, **over):
    args = {"current": ACTIVE, "next": NEXT, "next_key_hash": did2_key_hash(NEXT_2.key), **over}
    return rotate_did2(state, **args)


def code_of(run):
    with pytest.raises(Did2Error) as e:
        run()
    return e.value.code


@needs_crypto
def test_genesis_and_rotation_are_the_same_in_both_sdks():
    want = VECTORS["sdk_helpers"][0]
    genesis, state = new_identity()
    event, after = rotate(state)
    assert (genesis, state.did) == (want["genesis"], want["did"])
    assert (event, after.head_hash) == (want["event"], want["head_hash"])
    assert after.did == state.did and after.active_key == NEXT.key
    assert verify_did2_log(state.did, genesis, [event]) == after


@needs_crypto
def test_rotation_refuses_the_wrong_keys():
    _, state = new_identity()
    assert code_of(lambda: rotate(state, next=NEXT_2)) == "ERR_NEXT_KEY_COMMITMENT"
    assert code_of(lambda: rotate(state, current=RECOVERY)) == "ERR_SIGNATURE"
    reused = did2_key_hash(ACTIVE.key)
    assert code_of(lambda: rotate(state, next_key_hash=reused)) == "ERR_KEY_REUSE"
    liar = Signer(NEXT.key, NEXT_2.sign)
    assert code_of(lambda: rotate(state, next=liar)) == "ERR_SIGNATURE"


@needs_crypto
def test_genesis_refuses_a_shared_key():
    assert "ERR_KEY_REUSE" == code_of(
        lambda: create_did2_genesis(
            type="a",
            active_key=ACTIVE.key,
            recovery_key=ACTIVE.key,
            next_key_hash=did2_key_hash(NEXT.key),
        )
    )


@needs_crypto
def test_a_changed_event_is_refused():
    genesis, state = new_identity()
    event, after = rotate(state)
    bad = copy.deepcopy(event)
    bad["body"]["next_key_hash"] = "00" * 32
    assert code_of(lambda: apply_did2_event(state, bad)) == "ERR_SIGNATURE"
    # The shortened log is valid by itself; only the remembered head exposes it.
    seen = {"seq": after.seq, "head_hash": after.head_hash}
    assert verify_did2_log(state.did, genesis, []) == state
    assert code_of(lambda: verify_did2_log(state.did, genesis, [], seen)) == "ERR_ROLLBACK"
    negative = {"seq": -1, "head_hash": state.head_hash}
    assert code_of(lambda: verify_did2_log(state.did, genesis, [], negative)) == "ERR_ROLLBACK"


@needs_crypto
def test_es256_signer_is_normalised_to_low_s():
    """Half of all ordinary P-256 signatures have a high s, so try several."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec, utils

    def p256_signer():
        sk = ec.generate_private_key(ec.SECP256R1())
        point = sk.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.CompressedPoint
        )

        def sign(message):
            r, s = utils.decode_dss_signature(sk.sign(message, ec.ECDSA(hashes.SHA256())))
            return r.to_bytes(32, "big") + s.to_bytes(32, "big")

        return Signer({"alg": "ES256", "public_key": point.hex()}, sign)

    keys = [p256_signer() for _ in range(18)]
    _, state = create_did2_genesis(
        type="h",
        active_key=keys[0].key,
        recovery_key=RECOVERY.key,
        next_key_hash=did2_key_hash(keys[1].key),
    )
    for current, following, committed in zip(keys, keys[1:], keys[2:]):
        _, state = rotate_did2(
            state, current=current, next=following, next_key_hash=did2_key_hash(committed.key)
        )
    assert state.seq == 16


def test_without_cryptography_a_signature_is_never_accepted(monkeypatch):
    case = next(c for c in VECTORS["signatures"] if c["expect"] == "valid")
    monkeypatch.setitem(sys.modules, "cryptography", None)
    monkeypatch.setitem(sys.modules, "cryptography.exceptions", None)
    with pytest.raises(LibertyNetError) as e:
        verify_did2_proof(
            case["key"], case["proof"], case["context"], bytes.fromhex(case["payload_hex"])
        )
    assert e.value.code == "MISSING_DEPENDENCY"


def test_errors_are_sdk_errors_and_carry_no_input():
    with pytest.raises(LibertyNetError) as e:
        verify_did2_genesis({"secret": "do-not-echo"})
    assert "do-not-echo" not in str(e.value)
