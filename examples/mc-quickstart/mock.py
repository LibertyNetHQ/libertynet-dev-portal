"""A pretend platform, exit and website on 127.0.0.1, so the example runs offline.

It follows the same wire format and refuses what the real ones refuse, but it is a
stand-in written for this example. Passing here shows that the client is
consistent, not that the live network accepts it. All keys are made at start.
"""
import base64
import datetime
import hashlib
import ipaddress
import json
import select
import socket
import ssl
import struct
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import mc_egress as mc

CREDENTIAL = "mock-credential"
SITE = "site.example"
GREETING = b"hello from the far side of the exit\n"


def _tls_context(key, name, folder, digest, alpn=None):
    """A server context with a self-signed certificate on `key`."""
    subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, name)])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(SITE)]), critical=False)
        .sign(key, digest)
    )
    file = Path(folder) / f"{name[-12:].replace(':', '-')}.pem"
    file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        + cert.public_bytes(serialization.Encoding.PEM)
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.load_cert_chain(file)
    if alpn:
        context.set_alpn_protocols([alpn])
    return context, cert.public_bytes(serialization.Encoding.PEM).decode()


def _listen(handle):
    """Accept on a free loopback port, one thread per connection. Returns the port."""
    server = socket.create_server(("127.0.0.1", 0))

    def one(connection):
        try:
            with connection:
                connection.settimeout(10)
                handle(connection)
        except (OSError, struct.error):
            pass  # the client went away, which several of the tests do on purpose

    def loop():
        while True:
            threading.Thread(target=one, args=(server.accept()[0],), daemon=True).start()

    threading.Thread(target=loop, daemon=True).start()
    return server.getsockname()[1]


class Network:
    """`platform` is the base URL; `site_context` trusts the pretend website."""

    def __init__(self):
        self._folder = tempfile.TemporaryDirectory()
        self.issuer = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.epoch_id = "ep_mock"
        self.expires_at_ms = int(time.time() * 1000) + 3_600_000
        self.spent = set()
        self.issuer_saw = []  # every request body the issuer received
        self.exit_heard = []  # every open request the exit received

        self.node = Ed25519PrivateKey.generate()
        self.node_key = self.node.public_key().public_bytes_raw().hex()
        self.node_did = f"did:svrp:{self.node_key}"
        self._exit_tls, _ = _tls_context(
            self.node, self.node_did, self._folder.name, None, mc.ALPN
        )
        self.exit_port = _listen(self._serve_exit)

        site_tls, site_cert = _tls_context(
            ec.generate_private_key(ec.SECP256R1()), SITE, self._folder.name, hashes.SHA256()
        )
        self.site_context = ssl.create_default_context(cadata=site_cert)
        self.site_port = _listen(lambda c: self._serve_site(site_tls, c))

        network = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                network._platform(self, None)

            def do_POST(self):
                length = int(self.headers["content-length"])
                network._platform(self, json.loads(self.rfile.read(length)))

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.platform = f"http://127.0.0.1:{server.server_port}"

    # --- platform ---

    def exits(self):
        return [
            {
                "node_did": self.node_did,
                "node_ed25519_pubkey_hex": self.node_key,
                "exit_ip": "127.0.0.1",
                "egress_port": self.exit_port,
                "tls_alpn": mc.ALPN,
                "supports_privacy_pass": True,
                "reachability": "direct",
            }
        ]

    def key_list(self):
        public = self.issuer.public_key()
        der, form = serialization.Encoding.DER, serialization.PublicFormat
        return {
            "schema": mc.KEYS_SCHEMA,
            "epochs": [
                {
                    "epoch_id": self.epoch_id,
                    "public_key_der_hex": public.public_bytes(der, form.PKCS1).hex(),
                    "public_key_der_b64": base64.b64encode(
                        public.public_bytes(der, form.SubjectPublicKeyInfo)
                    ).decode(),
                    "max_bytes_per_pass": 1 << 20,
                    "allow_udp": False,
                    "expires_at_ms": self.expires_at_ms,
                }
            ],
        }

    def _platform(self, request, body):
        authorized = request.headers["authorization"] == f"Bearer {CREDENTIAL}"
        if request.path.endswith("/blind-pass/keys"):
            status, reply = 200, self.key_list()
        elif not authorized:
            status, reply = 401, {"error": {"code": "CREDENTIAL_INVALID"}}
        elif request.path.endswith("/exits"):
            status, reply = 200, {"exits": self.exits()}
        else:
            self.issuer_saw.append(body)
            private = self.issuer.private_numbers()
            n = private.public_numbers.n
            signed = pow(int(body["blinded_msg_hex"], 16), private.d, n)
            status, reply = 200, {
                "schema": mc.SIG_SCHEMA,
                "epoch_id": body["epoch_id"],
                "blind_sig_hex": f"{signed:0512x}",
            }
        payload = json.dumps(reply).encode()
        request.send_response(status)
        request.send_header("content-length", str(len(payload)))
        request.end_headers()
        request.wfile.write(payload)

    # --- exit ---

    def _admit(self, token):
        """None if the pass is good and unspent, otherwise the word for the wire."""
        nonce = bytes.fromhex(token["nonce"])
        pss = padding.PSS(mgf=padding.MGF1(hashes.SHA384()), salt_length=48)
        try:
            if token["schema"] != mc.PASS_SCHEMA or token["epoch_id"] != self.epoch_id:
                return "unauthorized"
            self.issuer.public_key().verify(
                bytes.fromhex(token["signature"]),
                b"libertynet.egress-blind-pass/1|" + self.epoch_id.encode() + b"|" + nonce,
                pss,
                hashes.SHA384(),
            )
        except InvalidSignature:
            return "unauthorized"
        if nonce in self.spent:
            return "blind_pass_spent"
        self.spent.add(nonce)
        return None

    def _serve_exit(self, connection):
        with self._exit_tls.wrap_socket(connection, server_side=True) as tls:
            self._serve_stream(tls)

    def _serve_stream(self, tls):
        heard = b""
        while b"\n" not in heard:
            data = tls.recv(mc.MAX_LINE)
            if not data:
                return
            heard += data
        line, _, heard = heard.partition(b"\n")
        request = json.loads(line)
        self.exit_heard.append(request)
        refused = self._admit(request["token"])
        if refused is None and (request["host"], request["port"]) != (SITE, self.site_port):
            refused = "destination_not_permitted"
        if refused:
            tls.sendall(json.dumps({"ok": False, "refused": refused}).encode() + b"\n")
            return
        stream_id = "es_" + hashlib.sha256(line).hexdigest()[:16]
        reply = {"ok": True, "stream_id": stream_id, "exit_ip": "127.0.0.1", "proto": "tcp"}
        tls.sendall(json.dumps(reply).encode() + b"\n")

        site = socket.create_connection(("127.0.0.1", self.site_port), timeout=10)
        opened, up, down = int(time.time() * 1000), 0, 0

        def write(kind, payload=b""):
            tls.sendall(struct.pack(">BI", kind, len(payload)) + payload)

        # One thread for both directions: a TLS socket must not be read and written
        # by two at once.
        site_ended = client_ended = False
        while not (site_ended and client_ended):
            sources = [tls] if site_ended else [tls, site]
            ready = [tls] if tls.pending() else select.select(sources, [], [], 10)[0]
            if not ready:
                return
            if site in ready:
                data = site.recv(65536)
                down += len(data)
                site_ended = not data
                write(mc.DATA, data) if data else write(mc.HALF_CLOSE)
            if tls in ready:
                data = tls.recv(65536)
                if not data:
                    return
                heard += data
            while len(heard) >= 5:
                kind, length = struct.unpack(">BI", heard[:5])
                if len(heard) < 5 + length:
                    break
                payload, heard = heard[5 : 5 + length], heard[5 + length :]
                if kind == mc.HALF_CLOSE:
                    client_ended = True
                else:
                    site.sendall(payload)
                    up += length
        site.close()
        token = request["token"]
        receipt = {
            "schema": mc.RECEIPT_SCHEMA,
            "session_id": f"bpass_{token['epoch_id']}_{token['nonce'][:16]}",
            "stream_id": stream_id,
            "node_did": self.node_did,
            "requester_did": mc.ANONYMOUS,
            "exit_ip": "127.0.0.1",
            "proto": "tcp",
            "bytes_up": up,
            "bytes_down": down,
            "opened_at_ms": opened,
            "closed_at_ms": int(time.time() * 1000),
            "close_reason": "eof",
            "signature": "",
        }
        receipt["signature"] = self.node.sign(mc.receipt_bytes(receipt)).hex()
        write(mc.RECEIPT, json.dumps(receipt).encode())

    # --- website ---

    def _serve_site(self, context, connection):
        with context.wrap_socket(connection, server_side=True) as tls:
            request = b""
            while b"\r\n\r\n" not in request:
                request += tls.recv(4096)
            head = f"HTTP/1.1 200 OK\r\nContent-Length: {len(GREETING)}\r\nConnection: close\r\n\r\n"
            tls.sendall(head.encode() + GREETING)
            tls.setblocking(False)
            try:
                tls.unwrap()  # says goodbye without waiting for one, as web servers do
            except ssl.SSLWantReadError:
                pass
