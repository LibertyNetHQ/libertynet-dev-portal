"""LibertyNet Python SDK.

    >>> from libertynet import LibertyNet
    >>> ln = LibertyNet()
    >>> for node in ln.discovery.online():
    ...     print(node.did, node.region)

Discovery and identity verification have **no third-party dependencies** — only
``hashlib`` and ``urllib``. Checking who is on a public network should never
require installing anything. Only Ed25519 signing (operator login) pulls in
``cryptography``, and only when you actually call it.
"""

from __future__ import annotations

from .client import (
    Auth,
    Binding,
    Dex,
    Discovery,
    LibertyNet,
    Operator,
    Oracle,
    Wallet,
    canon_auth_challenge,
    canon_device_credential,
    issue_device_credential,
    validate_device_credential,
    DEVICE_CREDENTIAL_FIELDS,
    rfc3339,
)
from .did import (
    ParsedDid,
    assert_id_binding,
    decode_public_key,
    did_from_public_key,
    fingerprint,
    parse_did,
    same_identity,
    verify_id_binding,
)
from .did2 import (
    Did2Error,
    Did2State,
    ParsedDid2,
    Signer,
    apply_did2_event,
    create_did2_genesis,
    did2_canonical_json,
    did2_key_hash,
    ed25519_signer,
    parse_did2,
    parse_did2_json,
    rotate_did2,
    verify_did2_genesis,
    verify_did2_log,
    verify_did2_proof,
)
from .errors import (
    ApiError,
    AuthError,
    IdentityError,
    LibertyNetError,
    NotYetWiredError,
    TransportError,
)
from .http import DEFAULT_BASE_URL, Http
from .models import (
    TERMINAL_BINDING_STATES,
    BindingRequest,
    BindingStatus,
    BoundNode,
    CreditsBalance,
    EvidenceList,
    OperatorSession,
    VerifiedNode,
)

__version__ = "0.1.0"

__all__ = [
    "__version__",
    # client
    "LibertyNet",
    "Discovery",
    "Auth",
    "Operator",
    "Binding",
    "Wallet",
    "Dex",
    "Oracle",
    "Http",
    "DEFAULT_BASE_URL",
    # identity
    "verify_id_binding",
    "assert_id_binding",
    "parse_did",
    "ParsedDid",
    "decode_public_key",
    "did_from_public_key",
    "same_identity",
    "fingerprint",
    # identity, version 2 (SVRP-DID-002)
    "parse_did2",
    "ParsedDid2",
    "create_did2_genesis",
    "verify_did2_genesis",
    "rotate_did2",
    "apply_did2_event",
    "verify_did2_log",
    "verify_did2_proof",
    "did2_key_hash",
    "did2_canonical_json",
    "parse_did2_json",
    "ed25519_signer",
    "Signer",
    "Did2State",
    "Did2Error",
    # operator login
    "canon_auth_challenge",
    "canon_device_credential",
    "issue_device_credential",
    "validate_device_credential",
    "DEVICE_CREDENTIAL_FIELDS",
    "rfc3339",
    # errors
    "LibertyNetError",
    "ApiError",
    "AuthError",
    "IdentityError",
    "NotYetWiredError",
    "TransportError",
    # models
    "VerifiedNode",
    "BoundNode",
    "CreditsBalance",
    "EvidenceList",
    "OperatorSession",
    "BindingStatus",
    "BindingRequest",
    "TERMINAL_BINDING_STATES",
]
