"""MachineConnect egress, client side: buy an anonymous pass, spend it at an exit.

Copy this file. It needs Python 3.10+ and `cryptography`, nothing else.

    keys  = fetch_epoch_keys(platform)              no credential, on purpose
    p     = obtain_pass(platform, credential, key)  the issuer signs without seeing it
    exit_ = choose_exit(list_exits(...))
    with dial_exit(exit_) as tls:                   the exit's key is checked here
        stream = open_stream(tls, exit_, p, host, port)
"""
import base64
import hashlib
import hmac
import ipaddress
import json
import math
import re
import secrets
import socket
import ssl
import struct
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

PASS_SCHEMA = "libertynet.egress-blind-pass/1"
KEYS_SCHEMA = "libertynet.egress-blind-pass-keys/1"
SIG_SCHEMA = "libertynet.egress-blind-pass-sig/1"
RECEIPT_SCHEMA = "libertynet.egress-stream-receipt/1"
ANONYMOUS = "did:svrp:a:anonymous"
ALPN = "libertynet-egress/1"
DATA, HALF_CLOSE, RECEIPT, ERROR = 1, 2, 3, 4
MAX_FRAME = 65536
MAX_LINE = 8192
HASH_LEN = 48  # SHA-384, and also the salt length the exits require


class Refused(Exception):
    """Something did not check out, or the other side said no. Nothing was assumed."""


# --- the platform API -------------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # urllib would resend the Authorization header to wherever it is pointed.
    def redirect_request(self, *args):
        return None


def _call(platform, path, credential=None, body=None):
    url = urlsplit(platform)
    if url.scheme != "https" and url.hostname != "127.0.0.1":
        raise Refused(f"{platform} is not https: a credential would travel in the clear")
    headers = {"accept": "application/json", "user-agent": "libertynet-mc-quickstart/1"}
    if credential:
        headers["authorization"] = f"Bearer {credential}"
    if body is not None:
        headers["content-type"] = "application/json"
        body = json.dumps(body).encode()
    request = urllib.request.Request(platform.rstrip("/") + path, data=body, headers=headers)
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=20) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        detail = e.read(4096).decode("utf-8", "replace")
        raise Refused(f"{path} answered HTTP {e.code}: {detail}") from None


# --- the blind pass (RFC 9474, RSABSSA-SHA384-PSS) --------------------------


@dataclass(frozen=True)
class EpochKey:
    epoch_id: str
    public_key: rsa.RSAPublicKey
    max_bytes: int
    expires_at_ms: int


@dataclass(frozen=True)
class Pass:
    """An unspent pass. It is money: whoever presents it first uses it."""

    epoch_id: str
    nonce: bytes = field(repr=False)
    signature: bytes = field(repr=False)

    def wire(self):
        return {
            "schema": PASS_SCHEMA,
            "epoch_id": self.epoch_id,
            "nonce": self.nonce.hex(),
            "signature": self.signature.hex(),
        }


def parse_epoch_keys(doc, now_ms=None):
    """The issuer's usable signing keys, latest expiry first."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    if doc.get("schema") != KEYS_SCHEMA:
        raise Refused(f"unexpected key list schema {doc.get('schema')!r}")
    keys = []
    for e in doc["epochs"]:
        key = serialization.load_der_public_key(base64.b64decode(e["public_key_der_b64"]))
        if not isinstance(key, rsa.RSAPublicKey) or key.key_size != 2048:
            raise Refused(f"epoch {e['epoch_id']}: not an RSA-2048 key")
        # Exits read the other encoding. If the two differ, no exit would accept the pass.
        pkcs1 = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.PKCS1)
        if pkcs1.hex() != e["public_key_der_hex"]:
            raise Refused(f"epoch {e['epoch_id']}: its two key encodings disagree")
        if not 1 <= len(e["epoch_id"]) <= 64:
            raise Refused("epoch id has a bad length")
        if e["expires_at_ms"] > now_ms:
            keys.append(EpochKey(e["epoch_id"], key, e["max_bytes_per_pass"], e["expires_at_ms"]))
    if not keys:
        raise Refused("the issuer lists no unexpired key")
    return sorted(keys, key=lambda k: -k.expires_at_ms)


def fetch_epoch_keys(platform):
    """Fetched WITHOUT the credential, and that matters.

    An issuer that knew who was asking could hand each customer a different key and
    so recognise every pass later. Ask anonymously, and compare with another source
    if you can.
    """
    return parse_epoch_keys(_call(platform, "/v1/network/egress/blind-pass/keys"))


def pass_message(epoch_id, nonce):
    return f"{PASS_SCHEMA}|{epoch_id}|".encode() + nonce


def _xor(a, b):
    return bytes(x ^ y for x, y in zip(a, b))


def _mgf1(seed, length):
    blocks = range(-(-length // HASH_LEN))
    return b"".join(hashlib.sha384(seed + struct.pack(">I", i)).digest() for i in blocks)[:length]


def _pss_encode(message, bits):
    """EMSA-PSS-ENCODE (RFC 8017 9.1.1). Written out because crypto libraries only
    offer it joined to a private-key operation, and here the private key is remote."""
    em_len = (bits + 7) // 8
    salt = secrets.token_bytes(HASH_LEN)
    h = hashlib.sha384(bytes(8) + hashlib.sha384(message).digest() + salt).digest()
    db = bytes(em_len - 2 * HASH_LEN - 2) + b"\x01" + salt
    masked = bytearray(_xor(db, _mgf1(h, len(db))))
    masked[0] &= 0xFF >> (8 * em_len - bits)
    return bytes(masked) + h + b"\xbc"


def blind(key, message):
    """Returns (what the issuer sees, what turns its answer into a signature)."""
    n, e = key.public_numbers().n, key.public_numbers().e
    m = int.from_bytes(_pss_encode(message, n.bit_length() - 1), "big")
    while True:
        r = secrets.randbelow(n - 1) + 1
        if math.gcd(r, n) == 1:
            break
    return m * pow(r, e, n) % n, pow(r, -1, n)


def finalize(key, message, blind_signature, inverse):
    """Unblind, then verify. An issuer that signed something else is caught here."""
    n = key.public_numbers().n
    if not 0 < blind_signature < n:
        raise Refused("the issuer's signature is out of range")
    signature = (blind_signature * inverse % n).to_bytes(key.key_size // 8, "big")
    pss = padding.PSS(mgf=padding.MGF1(hashes.SHA384()), salt_length=HASH_LEN)
    try:
        key.verify(signature, message, pss, hashes.SHA384())
    except InvalidSignature:
        raise Refused("the issuer's signature does not verify: no pass was made") from None
    return signature


def obtain_pass(platform, credential, key):
    """Needs the `network:egress` scope. Uses `key.max_bytes` of your daily quota."""
    nonce = secrets.token_bytes(32)
    message = pass_message(key.epoch_id, nonce)
    blinded, inverse = blind(key.public_key, message)
    body = {"epoch_id": key.epoch_id, "blinded_msg_hex": f"{blinded:0512x}"}
    reply = _call(platform, "/v1/network/egress/blind-pass", credential, body)
    if reply.get("schema") != SIG_SCHEMA or reply.get("epoch_id") != key.epoch_id:
        raise Refused("the issuer answered for something else")
    if not re.fullmatch(r"[0-9a-f]{512}", str(reply.get("blind_sig_hex"))):
        raise Refused("the issuer's signature is malformed")
    signature = finalize(key.public_key, message, int(reply["blind_sig_hex"], 16), inverse)
    return Pass(key.epoch_id, nonce, signature)


# --- the exit ---------------------------------------------------------------


@dataclass(frozen=True)
class Exit:
    node_did: str
    host: str
    port: int

    @property
    def public_key(self):
        return bytes.fromhex(self.node_did.removeprefix("did:svrp:"))


def verify_id_binding(node_did, public_key_hex):
    """This form of DID *is* the key, so the check is an exact comparison."""
    return (
        re.fullmatch(r"[0-9a-f]{64}", str(public_key_hex)) is not None
        and node_did == f"did:svrp:{public_key_hex}"
    )


def list_exits(platform, credential):
    """Needs the `network:read` scope."""
    return _call(platform, "/v1/network/egress/exits", credential)["exits"]


def choose_exit(exits, allow_loopback=False):
    """The first exit this example can use, with its identity checked.

    Skipped: exits that take no passes, exits behind a bridge, and exits that ask
    for a second hop so that they never see your address. This is a one-hop client.
    """
    for e in exits:
        if not (
            e.get("supports_privacy_pass") is True
            and e.get("reachability") == "direct"
            and e.get("require_dual_hop") is not True
            and e.get("tls_alpn") == ALPN
        ):
            continue
        if not verify_id_binding(e["node_did"], e.get("node_ed25519_pubkey_hex")):
            raise Refused(f"exit {e['node_did']} does not match its own key")
        address = ipaddress.ip_address(e["exit_ip"])
        if not address.is_global and not allow_loopback:
            raise Refused(f"exit address {address} is not a public one")
        return Exit(e["node_did"], str(address), int(e["egress_port"]))
    raise Refused("no exit that accepts passes and can be dialled directly")


def dial_exit(exit_):
    """TLS 1.3 to the exit, returned only once its key is the one in its DID.

    An exit's certificate is self-signed: no authority vouches for it, and none is
    asked. CERT_NONE turns off that question only. What replaces it is stricter: the
    certificate must hold exactly the Ed25519 key that the DID names, and TLS 1.3 has
    already made the peer prove that it holds the private half. Remove the comparison
    below and this connection is worth nothing.
    """
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.set_alpn_protocols([ALPN])
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    raw = socket.create_connection((exit_.host, exit_.port), timeout=15)
    try:
        tls = context.wrap_socket(raw)
    except BaseException:
        raw.close()
        raise
    try:
        key = x509.load_der_x509_certificate(tls.getpeercert(binary_form=True)).public_key()
        if not isinstance(key, Ed25519PublicKey) or not hmac.compare_digest(
            key.public_bytes_raw(), exit_.public_key
        ):
            raise Refused("the exit's TLS key is not the key in its DID: nothing was sent")
        if tls.selected_alpn_protocol() != ALPN:
            raise Refused("the peer does not speak the egress protocol: nothing was sent")
    except BaseException:
        tls.close()
        raise
    return tls


class Stream:
    """One TCP connection made by the exit, carried in 5-byte-header frames."""

    def __init__(self, tls, reader, exit_, pass_, stream_id):
        self._tls, self._reader, self._exit, self._pass = tls, reader, exit_, pass_
        self.stream_id = stream_id
        self.sent = self.received = 0
        self._ended = False

    def _write(self, kind, payload=b""):
        self._tls.sendall(struct.pack(">BI", kind, len(payload)) + payload)

    def _read(self):
        header = self._reader.read(5)
        if len(header) != 5:
            raise Refused("the exit closed the connection without a receipt")
        kind, length = struct.unpack(">BI", header)
        if length > MAX_FRAME:
            raise Refused("the exit sent an oversized frame")
        payload = self._reader.read(length)
        if len(payload) != length:
            raise Refused("the exit closed the connection inside a frame")
        if kind == ERROR:
            raise Refused(f"the exit stopped the stream: {payload[:200]!r}")
        return kind, payload

    def send(self, data):
        for i in range(0, len(data), MAX_FRAME):
            self._write(DATA, data[i : i + MAX_FRAME])
        self.sent += len(data)

    def recv(self):
        """The next bytes from the destination, or b"" once it has finished."""
        while not self._ended:
            kind, payload = self._read()
            if kind == HALF_CLOSE:
                self._ended = True
                break
            if kind != DATA:
                raise Refused(f"unexpected frame type {kind}")
            if payload:
                self.received += len(payload)
                return payload
        return b""

    def finish(self):
        """Call after recv() returned b"". Returns the exit's signed receipt, checked."""
        self._write(HALF_CLOSE)
        kind, payload = self._read()
        if kind != RECEIPT:
            raise Refused(f"expected a receipt, got frame type {kind}")
        receipt = json.loads(payload)
        verify_receipt(receipt, self._exit)
        expected = {
            "stream_id": self.stream_id,
            "session_id": f"bpass_{self._pass.epoch_id}_{self._pass.nonce[:8].hex()}",
            "requester_did": ANONYMOUS,
            "bytes_up": self.sent,
            "bytes_down": self.received,
        }
        for name, value in expected.items():
            if receipt.get(name) != value:
                raise Refused(f"receipt says {name}={receipt.get(name)!r}, we saw {value!r}")
        return receipt


def receipt_bytes(receipt):
    """What the exit signs: sorted, compact JSON with an empty signature."""
    return json.dumps(
        {**receipt, "signature": ""}, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()


def verify_receipt(receipt, exit_):
    if receipt.get("schema") != RECEIPT_SCHEMA or receipt.get("node_did") != exit_.node_did:
        raise Refused("the receipt is not from this exit")
    try:
        signature = bytes.fromhex(receipt["signature"])
        Ed25519PublicKey.from_public_bytes(exit_.public_key).verify(
            signature, receipt_bytes(receipt)
        )
    except (InvalidSignature, KeyError, TypeError, ValueError):
        raise Refused("the receipt's signature does not verify") from None


def open_stream(tls, exit_, pass_, host, port):
    """Spend the pass. `tls` must come from dial_exit(), which checked who is there.

    The pass is used up even if the exit then refuses the destination.
    """
    request = {"token": pass_.wire(), "proto": "tcp", "host": host, "port": port}
    line = json.dumps(request).encode() + b"\n"
    if len(line) > MAX_LINE:
        raise Refused("the open request is too long")
    tls.sendall(line)
    reader = tls.makefile("rb")
    reply = reader.readline(MAX_LINE)
    if not reply.endswith(b"\n"):
        raise Refused("the exit gave no answer to the open request")
    reply = json.loads(reply)
    if reply.get("ok") is not True or not isinstance(reply.get("stream_id"), str):
        raise Refused(f"the exit refused: {reply.get('refused')}")
    return Stream(tls, reader, exit_, pass_, reply["stream_id"])


def _is_complete(reply):
    """Does this HTTP/1.1 reply contain all it says it does?"""
    head, separator, body = reply.partition(b"\r\n\r\n")
    if re.search(rb"(?im)^transfer-encoding:\s*chunked\s*$", head):
        return body.endswith(b"0\r\n\r\n")
    length = re.search(rb"(?im)^content-length:\s*(\d+)\s*$", head)
    return bool(separator and length) and len(body) == int(length[1])


def https_get(stream, host, path="/", context=None):
    """GET over TLS *inside* the stream, so the exit carries only ciphertext.

    This is ordinary web TLS with ordinary certificate checks. Do not skip it: the
    exit is a stranger's machine in the middle of your connection.
    """
    context = context or ssl.create_default_context()
    incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
    inner = context.wrap_bio(incoming, outgoing, server_hostname=host)

    def step(operation, *args):
        while True:
            try:
                result = operation(*args)
            except ssl.SSLWantReadError:
                result = None
            if outgoing.pending:
                stream.send(outgoing.read())
            if result is not None:
                return result
            data = stream.recv()
            if data:
                incoming.write(data)
            else:
                incoming.write_eof()

    step(lambda: inner.do_handshake() or True)
    step(
        inner.write,
        f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUser-Agent: mc-quickstart/1\r\n"
        "Accept: */*\r\nConnection: close\r\n\r\n".encode(),
    )
    body = b""
    while True:
        try:
            chunk = step(inner.read, 65536)
        except ssl.SSLZeroReturnError:
            chunk = b""
        except ssl.SSLEOFError:
            # Many sites hang up without the TLS goodbye. So could an exit, to pass
            # off half a page as a whole one: then the reply itself must be complete.
            if not _is_complete(body):
                raise Refused("the reply was cut off before its end") from None
            chunk = b""
        if not chunk:
            break
        body += chunk
    while stream.recv():
        pass  # bytes after the site's TLS goodbye carry nothing; wait for the close
    return body
