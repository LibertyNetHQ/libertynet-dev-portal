"""What must be refused, and what must never be sent. `python3 test_mc_egress.py`"""
import copy
import json
import unittest

import mc_egress as mc
import mock
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

NET = mock.Network()
SITE = (mock.SITE, NET.site_port)


def new_pass():
    key = mc.fetch_epoch_keys(NET.platform)[0]
    return mc.obtain_pass(NET.platform, mock.CREDENTIAL, key)


def the_exit(**over):
    return mc.choose_exit([{**NET.exits()[0], **over}], allow_loopback=True)


class Case(unittest.TestCase):
    def refuses(self, pattern, run, *args, **kwargs):
        with self.assertRaisesRegex(mc.Refused, pattern):
            run(*args, **kwargs)

    # --- the pass ---

    def test_the_issuer_never_sees_the_pass(self):
        p = new_pass()
        seen = json.dumps(NET.issuer_saw[-1])
        self.assertEqual(set(NET.issuer_saw[-1]), {"epoch_id", "blinded_msg_hex"})
        self.assertNotIn(p.nonce.hex(), seen)
        self.assertNotIn(p.signature.hex(), seen)

    def test_two_blindings_of_one_message_differ(self):
        key = NET.issuer.public_key()
        self.assertNotEqual(mc.blind(key, b"m")[0], mc.blind(key, b"m")[0])

    def test_a_signature_on_something_else_is_caught(self):
        key = NET.issuer.public_key()
        _, inverse = mc.blind(key, b"m")
        self.refuses("does not verify", mc.finalize, key, b"m", 12345, inverse)
        self.refuses("out of range", mc.finalize, key, b"m", 0, inverse)
        self.refuses("out of range", mc.finalize, key, b"m", key.public_numbers().n, inverse)

    def test_a_pass_does_not_print_itself(self):
        p = new_pass()
        self.assertNotIn(p.nonce.hex(), repr(p))
        self.assertNotIn(repr(p.nonce), repr(p))

    def test_bad_key_lists(self):
        good = NET.key_list()
        self.assertEqual(len(mc.parse_epoch_keys(good)), 1)
        self.refuses("no unexpired key", mc.parse_epoch_keys, good, now_ms=NET.expires_at_ms)
        self.refuses("schema", mc.parse_epoch_keys, {**good, "schema": "other/1"})
        mixed = copy.deepcopy(good)
        mixed["epochs"][0]["public_key_der_hex"] = "00"
        self.refuses("disagree", mc.parse_epoch_keys, mixed)

    def test_the_credential(self):
        self.refuses("HTTP 401", mc.list_exits, NET.platform, "wrong")
        self.refuses("in the clear", mc.list_exits, "http://localhost.example", "x")

    # --- who is at the other end ---

    def test_an_impostor_exit_is_sent_nothing(self):
        other = Ed25519PrivateKey.generate().public_key().public_bytes_raw().hex()
        exit_ = the_exit(node_did=f"did:svrp:{other}", node_ed25519_pubkey_hex=other)
        before = len(NET.exit_heard)
        self.refuses("nothing was sent", mc.dial_exit, exit_)
        self.assertEqual(len(NET.exit_heard), before)

    def test_the_did_must_be_the_key(self):
        self.refuses("own key", the_exit, node_did="did:svrp:" + "ab" * 32)

    def test_exits_this_client_cannot_use(self):
        for over in (
            {"supports_privacy_pass": None},
            {"reachability": "bridged"},
            {"require_dual_hop": True},
            {"tls_alpn": "other/1"},
        ):
            self.refuses("no exit", the_exit, **over)
        self.refuses("not a public one", mc.choose_exit, NET.exits())

    # --- spending ---

    def spend(self, p, host=SITE):
        exit_ = the_exit()
        with mc.dial_exit(exit_) as tls:
            stream = mc.open_stream(tls, exit_, p, *host)
            reply = mc.https_get(stream, host[0], context=NET.site_context)
            return reply, stream.finish()

    def test_a_pass_works_once(self):
        p = new_pass()
        reply, receipt = self.spend(p)
        self.assertTrue(reply.endswith(mock.GREETING))
        self.assertEqual(receipt["requester_did"], mc.ANONYMOUS)
        self.refuses("blind_pass_spent", self.spend, p)

    def test_the_exit_refuses_a_forged_pass(self):
        p = new_pass()
        forged = mc.Pass(p.epoch_id, bytes(32), p.signature)
        self.refuses("unauthorized", self.spend, forged)

    def test_a_refused_destination(self):
        self.refuses("destination_not_permitted", self.spend, new_pass(), ("10.0.0.1", 443))

    def test_the_site_certificate_is_checked_through_the_exit(self):
        import ssl

        exit_ = the_exit()
        with mc.dial_exit(exit_) as tls:
            stream = mc.open_stream(tls, exit_, new_pass(), *SITE)
            with self.assertRaises(ssl.SSLCertVerificationError):
                mc.https_get(stream, SITE[0])  # the public authorities do not know it

    def test_a_reply_that_was_cut_short(self):
        for whole in (
            b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\nhello",
            b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\nhello\r\n0\r\n\r\n",
        ):
            self.assertTrue(mc._is_complete(whole))
            for size in range(len(whole)):
                self.assertFalse(mc._is_complete(whole[:size]), whole[:size])
        self.assertFalse(mc._is_complete(b"HTTP/1.1 200 OK\r\n\r\nno length given"))

    def test_a_changed_receipt(self):
        _, receipt = self.spend(new_pass())
        exit_ = the_exit()
        mc.verify_receipt(receipt, exit_)
        self.refuses("signature", mc.verify_receipt, {**receipt, "bytes_up": 1}, exit_)
        self.refuses("signature", mc.verify_receipt, {**receipt, "signature": "zz"}, exit_)
        self.refuses("not from this exit", mc.verify_receipt, {**receipt, "node_did": "x"}, exit_)


if __name__ == "__main__":
    unittest.main()
