"""SVRP-DID-002: identities that survive a key change (``did:svrp:2:<type>:<32hex>``).

A version 1 DID is a hash of one key, so losing the key loses the identity. A
version 2 DID is a hash of a *genesis document*, and a signed log of events moves
it from key to key while the DID stays the same. Checking one therefore needs the
genesis document and the whole log, not a public key:

    did  = "did:svrp:2:" + type + ":" + hex(SHA-256(tag + canonical_json(genesis)))[:32]

Every function here either returns a checked value or raises :class:`Did2Error`
with the specification's error code. The TypeScript SDK runs the same vectors
(``sdk/test-vectors/svrp-did-002.json``) and must give the same answer on each.

**Not supported, and refused with** ``ERR_UNSUPPORTED``: verifying signatures by
hybrid ``Ed25519+ML-DSA-65`` keys and by passkeys (keys with an ``rp_id``). Such
keys still parse, and a genesis document that names one still yields its DID. A
hybrid signature is never accepted on its Ed25519 half alone.

Parsing and genesis checks need only the standard library. Signing, and checking
the signatures in a log, need ``cryptography`` (the ``signing`` extra).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Literal, Mapping

from .errors import LibertyNetError

__all__ = [
    "Did2Error",
    "Did2State",
    "ParsedDid2",
    "Signer",
    "apply_did2_event",
    "create_did2_genesis",
    "did2_canonical_json",
    "did2_key_hash",
    "ed25519_signer",
    "parse_did2",
    "parse_did2_json",
    "rotate_did2",
    "verify_did2_genesis",
    "verify_did2_log",
    "verify_did2_proof",
]

ED25519 = "Ed25519"
ES256 = "ES256"
HYBRID = "Ed25519+ML-DSA-65"
_PK_LEN = {ED25519: 32, ES256: 33, HYBRID: 32 + 1952}
_SIG_LEN = {ED25519: 64, ES256: 64, HYBRID: 64 + 3309}
_CONTEXTS = ("ROTATE", "RECOVER", "DELEGATION", "REVOCATION", "UPGRADE", "MESSAGE")

_MAX_INT = 2**53 - 1
_MAX_DEPTH = 32
_MAX_TEXT = 4 * 1024 * 1024

_MESSAGES = {
    "ERR_DID_SYNTAX": "not a valid SVRP DID",
    "ERR_MALFORMED": "the document is not in the form the specification requires",
    "ERR_KEY_INVALID": "a public key is not a usable curve point",
    "ERR_KEY_REUSE": "a key is used in two roles, or a retired key is used again",
    "ERR_ID_BINDING": "the DID does not derive from this genesis document",
    "ERR_SEQ": "the event is not the next one in the log",
    "ERR_PREV_HASH": "the event does not follow the current head of the log",
    "ERR_NEXT_KEY_COMMITMENT": "the new key is not the one committed to earlier",
    "ERR_ALG_MISMATCH": "the proof names a different algorithm from the key",
    "ERR_SIGNATURE": "a signature does not verify",
    "ERR_WEBAUTHN": "passkey data is missing, or present where it must not be",
    "ERR_ROLLBACK": "the log is older than, or differs from, one already seen",
    "ERR_UNSUPPORTED": "this SDK cannot verify signatures by hybrid or passkey keys",
}


class Did2Error(LibertyNetError):
    """A version 2 identity was refused. ``code`` is the specification's code."""

    def __init__(self, code: str) -> None:
        super().__init__(code, _MESSAGES[code])


@dataclass(frozen=True)
class ParsedDid2:
    did: str
    #: ``h`` human, ``a`` agent, ``d`` device, ``r`` robot, ``n`` node, ``s`` service.
    type: str
    #: The first 128 bits of the genesis hash, as 32 hex characters.
    id: str


@dataclass(frozen=True)
class Did2State:
    """Who controls the DID after the last checked event."""

    did: str
    seq: int
    head_hash: str
    active_key: dict[str, Any]
    next_key_hash: str
    recovery_key: dict[str, Any]


@dataclass(frozen=True)
class Signer:
    """A public key and something that signs with its private half.

    ``sign`` receives the exact bytes to sign and returns the raw 64-byte
    signature, so the private key can stay in a keychain or an HSM.
    """

    key: dict[str, Any]
    sign: Callable[[bytes], bytes]


# ``\Z`` and not ``$``: Python's ``$`` also matches before a trailing newline.
_DID2_RE = re.compile(r"did:svrp:2:([hadrns]):([0-9a-f]{32})\Z")
_DID1_RE = re.compile(
    r"did:svrp:(?:(?:h:)?[0-9a-f]{64}|[hadrns]:[0-9a-f]{8}(?:[0-9a-f]{2})?)\Z"
)
_PRINTABLE_RE = re.compile(r"[\x20-\x7e]*\Z")
_HEX_RE = re.compile(r"(?:[0-9a-f]{2})*\Z")
_LABEL_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")


def parse_did2(did: str) -> ParsedDid2 | None:
    """Parse a version 2 DID. Returns ``None`` for anything else, v1 included.

    Nothing is normalised: upper case, whitespace, fragments and query strings
    are all refused. A DID that parses is well formed, not yet verified.
    """
    m = _DID2_RE.match(did) if isinstance(did, str) else None
    return ParsedDid2(did=did, type=m.group(1), id=m.group(2)) if m else None


# --- canonical JSON -------------------------------------------------------


def _check(ok: object, code: str = "ERR_MALFORMED") -> None:
    if not ok:
        raise Did2Error(code)


def _check_value(v: Any, depth: int = 0) -> None:
    # ``type() is`` rather than isinstance: True is an int in Python, not here.
    if type(v) is str:
        _check(_PRINTABLE_RE.match(v))
    elif type(v) is int:
        _check(0 <= v <= _MAX_INT)
    elif type(v) in (list, dict):
        _check(depth < _MAX_DEPTH)
        if type(v) is dict:
            for k in v:
                _check(type(k) is str and _PRINTABLE_RE.match(k))
            v = v.values()
        for x in v:
            _check_value(x, depth + 1)
    else:
        _check(False)


def did2_canonical_json(value: Any) -> bytes:
    """The bytes that get hashed and signed.

    A subset of RFC 8785: objects, arrays, printable ASCII strings and integers
    from 0 to 2^53-1. Members are sorted and there is no whitespace. ``null``,
    booleans, fractions and negative numbers are refused.
    """
    _check_value(value)
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii")


def _refuse(_: object) -> Any:
    raise ValueError("outside the SVRP-DID-002 JSON subset")


def _parse_int(s: str) -> int:
    return _refuse(s) if s.startswith("-") or len(s) > 16 else int(s)


def _parse_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    d = dict(pairs)
    return d if len(d) == len(pairs) else _refuse(pairs)


def parse_did2_json(text: str | bytes) -> Any:
    """Parse JSON text you received, refusing what an ordinary parser forgives.

    ``json.loads`` keeps the last of two members with the same name, so two
    readers can disagree about what a document says. Use this on text from the
    network before handing the result to the functions below.
    """
    _check(isinstance(text, (str, bytes)) and len(text) <= _MAX_TEXT)
    try:
        value = json.loads(
            text.decode("ascii") if isinstance(text, bytes) else text,
            object_pairs_hook=_parse_object,
            parse_int=_parse_int,
            parse_float=_refuse,
            parse_constant=_refuse,
        )
    except (ValueError, RecursionError):
        raise Did2Error("ERR_MALFORMED") from None
    _check_value(value)
    return value


def _members(v: Any, required: Iterable[str], optional: Iterable[str] = ()) -> None:
    _check(type(v) is dict)
    _check(set(required) <= v.keys() <= {*required, *optional})


def _hex(v: Any, nbytes: int | None = None) -> None:
    _check(type(v) is str and _HEX_RE.match(v))
    _check(nbytes is None or len(v) == 2 * nbytes)


def _tagged_hash(tag: bytes, value: Any) -> str:
    return hashlib.sha256(tag + did2_canonical_json(value)).hexdigest()


# --- keys -----------------------------------------------------------------

# Field arithmetic on public values only: it answers "is this a point on the
# curve?", which the standard library cannot. Signatures go to ``cryptography``.
_ED_P = 2**255 - 19
_ED_D = -121665 * pow(121666, -1, _ED_P) % _ED_P
_P256_P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
_P256_N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
_P256_B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B


def _ed25519_point_ok(b: bytes) -> bool:
    """Canonically encoded, on the curve, and not one of the eight small-order points."""
    n = int.from_bytes(b, "little")
    y = n & (2**255 - 1)
    if y >= _ED_P:
        return False
    x2 = (y * y - 1) * pow(_ED_D * y * y + 1, -1, _ED_P) % _ED_P
    if pow(x2, (_ED_P - 1) // 2, _ED_P) != 1:
        return False  # not on the curve, or x = 0: y = 1 and y = -1, orders 1 and 2
    # The rest: y = 0 has order 4. Order 8 means 2P has y = 0, that is x^2 = -y^2.
    return y != 0 and (x2 + y * y) % _ED_P != 0


def _p256_point_ok(b: bytes) -> bool:
    x = int.from_bytes(b[1:], "big")
    if b[0] not in (2, 3) or x >= _P256_P:
        return False
    y2 = (x * x * x - 3 * x + _P256_B) % _P256_P
    return pow(y2, (_P256_P - 1) // 2, _P256_P) in (0, 1)


def _is_domain(s: Any) -> bool:
    if type(s) is not str or len(s) > 253:
        return False
    labels = s.split(".")
    return len(labels) >= 2 and all(_LABEL_RE.match(x) for x in labels)


def _key_form(k: Any) -> None:
    _members(k, ("alg", "public_key"), ("rp_id",))
    _check(type(k["alg"]) is str and k["alg"] in _PK_LEN)
    _hex(k["public_key"], _PK_LEN[k["alg"]])
    _check("rp_id" not in k or (k["alg"] == ES256 and _is_domain(k["rp_id"])))


def _key_point(k: dict[str, Any]) -> None:
    pk = bytes.fromhex(k["public_key"])
    ok = _p256_point_ok(pk) if k["alg"] == ES256 else _ed25519_point_ok(pk[:32])
    _check(ok, "ERR_KEY_INVALID")


def _key_hash(k: Any) -> str:
    return _tagged_hash(b"SVRP-DID-002:KEY:", k)


def did2_key_hash(key: dict[str, Any]) -> str:
    """The commitment to a key: what goes in ``next_key_hash``."""
    _check_value(key)
    _key_form(key)
    _key_point(key)
    return _key_hash(key)


def _shares_material(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Same key, or a hybrid key that contains the same component. Ignores rp_id."""

    def parts(k: dict[str, Any]) -> set[tuple[str, str]]:
        pk = k["public_key"]
        if k["alg"] == ES256:
            return {("p256", pk)}
        return {("ed25519", pk[:64])} | ({("mldsa65", pk[64:])} if k["alg"] == HYBRID else set())

    return not parts(a).isdisjoint(parts(b))


# --- genesis --------------------------------------------------------------


def verify_did2_genesis(genesis: Any, claimed_did: str | None = None) -> Did2State:
    """Check a genesis document and return the identity it creates.

    Pass ``claimed_did`` whenever somebody gave you a DID: it must be the one this
    document produces. A valid genesis document does not prove that its author
    holds the keys in it. Only a signature by the active key does.
    """
    _check_value(genesis)
    _members(genesis, ("active_key", "next_key_hash", "recovery_key", "type", "version"))
    active, recovery = genesis["active_key"], genesis["recovery_key"]
    _key_form(active)
    _key_form(recovery)
    _hex(genesis["next_key_hash"], 32)
    _check(genesis["type"] in tuple("hadrns"))
    _check(genesis["version"] == 2)
    _key_point(active)
    _key_point(recovery)
    _check(
        not _shares_material(active, recovery)
        and genesis["next_key_hash"] not in (_key_hash(active), _key_hash(recovery)),
        "ERR_KEY_REUSE",
    )
    head = _tagged_hash(b"SVRP-DID-002:GENESIS:", genesis)
    did = f"did:svrp:2:{genesis['type']}:{head[:32]}"
    _check(claimed_did is None or claimed_did == did, "ERR_ID_BINDING")
    return Did2State(did, 0, head, active, genesis["next_key_hash"], recovery)


def create_did2_genesis(
    *,
    type: Literal["h", "a", "d", "r", "n", "s"],
    active_key: dict[str, Any],
    recovery_key: dict[str, Any],
    next_key_hash: str,
) -> tuple[dict[str, Any], Did2State]:
    """Create an identity. Returns ``(genesis document, state)``; the DID is ``state.did``.

    Generate three independent keys first: active, next and recovery. Only the
    *hash* of the next key goes in (:func:`did2_key_hash`). Store the next and
    recovery keys away from the active one: a DID whose next key is lost can never
    be rotated or recovered.
    """
    genesis = {
        "active_key": active_key,
        "next_key_hash": next_key_hash,
        "recovery_key": recovery_key,
        "type": type,
        "version": 2,
    }
    return genesis, verify_did2_genesis(genesis)


# --- signatures -----------------------------------------------------------


def _signing_input(context: str, alg: str, payload: bytes) -> bytes:
    return f"SVRP-DID-002:SIG:{context}:{alg}:".encode() + payload


def _crypto_missing() -> LibertyNetError:
    return LibertyNetError(
        "MISSING_DEPENDENCY",
        "Signing and checking signatures need the `cryptography` package: "
        "pip install cryptography. Parsing and genesis checks do not.",
    )


def _signature_ok(alg: str, pk: bytes, msg: bytes, sig: bytes) -> bool:
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec, ed25519, utils
    except ImportError as e:
        raise _crypto_missing() from e

    try:
        if alg == ED25519:
            # Strict: the library checks S and the equation, not small-order points.
            if not _ed25519_point_ok(sig[:32]):
                return False
            ed25519.Ed25519PublicKey.from_public_bytes(pk).verify(sig, msg)
        else:
            r, s = int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big")
            if not (1 <= r < _P256_N and 1 <= s <= _P256_N // 2):
                return False
            ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), pk).verify(
                utils.encode_dss_signature(r, s), msg, ec.ECDSA(hashes.SHA256())
            )
    except (InvalidSignature, ValueError):
        return False
    return True


def _proof_form(p: Any) -> None:
    _members(p, ("alg", "signature"), ("webauthn",))
    _check(type(p["alg"]) is str and p["alg"] in _SIG_LEN)
    _hex(p["signature"])
    if "webauthn" in p:
        _members(p["webauthn"], ("authenticator_data", "client_data_json"))
        _hex(p["webauthn"]["authenticator_data"])
        _hex(p["webauthn"]["client_data_json"])


def _verify_proof(key: dict[str, Any], proof: dict[str, Any], context: str, payload: bytes) -> None:
    alg = key["alg"]
    _check(proof["alg"] == alg, "ERR_ALG_MISMATCH")
    sig = bytes.fromhex(proof["signature"])
    _check(len(sig) == _SIG_LEN[alg])
    _check(("rp_id" in key) == ("webauthn" in proof), "ERR_WEBAUTHN")
    _check(alg != HYBRID and "rp_id" not in key, "ERR_UNSUPPORTED")
    pk = bytes.fromhex(key["public_key"])
    _check(_signature_ok(alg, pk, _signing_input(context, alg, payload), sig), "ERR_SIGNATURE")


def verify_did2_proof(key: Any, proof: Any, context: str, payload: bytes) -> None:
    """Check one signature by a version 2 key. Raises unless it is valid.

    Take ``key`` from a :class:`Did2State` you verified, never from the message
    that carries the signature.
    """
    _check_value(key)
    _check_value(proof)
    _key_form(key)
    _proof_form(proof)
    _check(context in _CONTEXTS)
    _key_point(key)
    _verify_proof(key, proof, context, payload)


# --- the key log ----------------------------------------------------------


def apply_did2_event(state: Did2State, event: Any) -> Did2State:
    """Check one ``rotate`` or ``recover`` event against ``state`` and return what follows."""
    _check_value(event)
    _members(event, ("body", "proofs"))
    body, proofs = event["body"], event["proofs"]
    _check(type(body) is dict and body.get("event_type") in ("rotate", "recover"))
    recover = body["event_type"] == "recover"
    _members(
        body,
        ("active_key", "did", "event_type", "next_key_hash", "prev_event_hash", "seq", "version")
        + (("recovery_key",) if recover else ()),
    )
    _key_form(body["active_key"])
    if recover:
        _key_form(body["recovery_key"])
    _hex(body["next_key_hash"], 32)
    _hex(body["prev_event_hash"], 32)
    _check(type(body["seq"]) is int)
    _check(body["version"] == 2)
    _check(type(body["did"]) is str)
    _members(proofs, ("authorizer", "next"), ("new_recovery",) if recover else ())
    for p in proofs.values():
        _proof_form(p)
    active, recovery = body["active_key"], body.get("recovery_key", state.recovery_key)
    new_recovery = recovery != state.recovery_key
    _check(("new_recovery" in proofs) == new_recovery)
    _check(not _DID1_RE.match(body["did"]))  # well formed, but the wrong kind of DID
    _check(_DID2_RE.match(body["did"]), "ERR_DID_SYNTAX")
    _key_point(active)
    _key_point(recovery)

    _check(body["did"] == state.did, "ERR_ID_BINDING")
    _check(body["seq"] == state.seq + 1, "ERR_SEQ")
    _check(body["prev_event_hash"] == state.head_hash, "ERR_PREV_HASH")
    _check(_key_hash(active) == state.next_key_hash, "ERR_NEXT_KEY_COMMITMENT")
    _check(
        not (
            _shares_material(active, recovery)
            or _shares_material(active, state.active_key)
            or _shares_material(active, state.recovery_key)
            or _shares_material(recovery, state.active_key)
            or body["next_key_hash"]
            in (_key_hash(active), _key_hash(recovery), _key_hash(state.active_key))
        ),
        "ERR_KEY_REUSE",
    )

    payload = did2_canonical_json(body)
    context = "RECOVER" if recover else "ROTATE"
    authorizer = state.recovery_key if recover else state.active_key
    _verify_proof(authorizer, proofs["authorizer"], context, payload)
    _verify_proof(active, proofs["next"], context, payload)
    if new_recovery:
        _verify_proof(recovery, proofs["new_recovery"], context, payload)

    return Did2State(
        did=state.did,
        seq=body["seq"],
        head_hash=_tagged_hash(b"SVRP-DID-002:EVENT:", body),
        active_key=active,
        next_key_hash=body["next_key_hash"],
        recovery_key=recovery,
    )


def verify_did2_log(
    did: str,
    genesis: Any,
    events: Any,
    trusted_head: Mapping[str, Any] | None = None,
) -> Did2State:
    """Check a whole identity and return who controls it now.

    A shortened log is still a valid log, with an older and perhaps stolen key at
    its end. So remember the highest ``{"seq", "head_hash"}`` you have accepted for
    a DID and pass it as ``trusted_head``: a log that does not contain it is
    refused with ``ERR_ROLLBACK``.
    """
    state = verify_did2_genesis(genesis, did)
    _check(type(events) is list)
    heads = [state.head_hash]
    for event in events:
        state = apply_did2_event(state, event)
        heads.append(state.head_hash)
    if trusted_head is not None:
        seq = trusted_head["seq"]
        _check(
            type(seq) is int and 0 <= seq < len(heads) and heads[seq] == trusted_head["head_hash"],
            "ERR_ROLLBACK",
        )
    return state


def ed25519_signer(secret_key: bytes) -> Signer:
    """A :class:`Signer` from a 32-byte Ed25519 seed. The seed never leaves this process."""
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    except ImportError as e:
        raise _crypto_missing() from e

    key = Ed25519PrivateKey.from_private_bytes(secret_key)
    raw = key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    return Signer({"alg": ED25519, "public_key": raw.hex()}, key.sign)


def _prove(signer: Signer, context: str, payload: bytes) -> dict[str, str]:
    alg = signer.key["alg"]
    sig = signer.sign(_signing_input(context, alg, payload))
    if alg == ES256 and len(sig) == 64:
        # Both s and n - s verify; the protocol accepts only the smaller.
        s = int.from_bytes(sig[32:], "big")
        sig = sig[:32] + min(s, _P256_N - s).to_bytes(32, "big") if s < _P256_N else sig
    return {"alg": alg, "signature": sig.hex()}


def rotate_did2(
    state: Did2State, *, current: Signer, next: Signer, next_key_hash: str
) -> tuple[dict[str, Any], Did2State]:
    """Move the identity to its committed next key. Returns ``(event, new state)``.

    ``current`` holds the active key and ``next`` the key committed to earlier.
    ``next_key_hash`` commits to the key after that one, which must be freshly
    generated. The event is verified before it is returned, so a wrong key raises
    here and never yields an event that others would refuse.
    """
    body = {
        "active_key": next.key,
        "did": state.did,
        "event_type": "rotate",
        "next_key_hash": next_key_hash,
        "prev_event_hash": state.head_hash,
        "seq": state.seq + 1,
        "version": 2,
    }
    payload = did2_canonical_json(body)
    event = {
        "body": body,
        "proofs": {
            "authorizer": _prove(current, "ROTATE", payload),
            "next": _prove(next, "ROTATE", payload),
        },
    }
    return event, apply_did2_event(state, event)
