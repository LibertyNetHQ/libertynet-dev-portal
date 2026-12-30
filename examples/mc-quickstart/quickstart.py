"""Reach a website through a MachineConnect exit, paying with an anonymous pass.

    python3 quickstart.py --mock     everything, against a pretend network on this machine
    python3 quickstart.py --check    the live network, only the parts that need no credential
    python3 quickstart.py            the live network, end to end; needs LIBERTYNET_CREDENTIAL
"""
import argparse
import os
import sys

import mc_egress as mc

PLATFORM = os.environ.get("LN_PLATFORM_URL", "https://platform-sandbox.libertynet.ai")
REGISTRY = os.environ.get("LN_REGISTRY_URL", "https://registry.libertynet.ai")


def buy_and_spend(platform, credential, host, port, path, *, context=None, loopback=False):
    key = mc.fetch_epoch_keys(platform)[0]
    print(f"1 KEYS      epoch {key.epoch_id}, up to {key.max_bytes} bytes per pass")

    exit_ = mc.choose_exit(mc.list_exits(platform, credential), allow_loopback=loopback)
    print(f"2 EXIT      {exit_.node_did[:25]}…  DID matches its key")

    pass_ = mc.obtain_pass(platform, credential, key)
    print("3 PASS      signed blind, unblinded here, signature verifies")

    with mc.dial_exit(exit_) as tls:
        print("4 PINNED    TLS 1.3, and the exit holds the key in its DID")
        stream = mc.open_stream(tls, exit_, pass_, host, port)
        print(f"5 OPEN      the exit took the pass, stream {stream.stream_id}")
        reply = mc.https_get(stream, host, path, context)
        head, _, body = reply.partition(b"\r\n\r\n")
        status = head.split(b"\r\n")[0].decode("latin-1")
        print(f"6 REPLY     {status}: {body[:200].decode('utf-8', 'replace').strip()}")
        receipt = stream.finish()
    up, down = receipt["bytes_up"], receipt["bytes_down"]
    print(f"7 RECEIPT   signed by the exit, {up} bytes up and {down} down, as counted here")
    return exit_, pass_


def run_mock():
    import mock

    network = mock.Network()
    where = (mock.SITE, network.site_port)
    exit_, pass_ = buy_and_spend(
        network.platform, mock.CREDENTIAL, *where, "/", context=network.site_context, loopback=True
    )
    try:
        with mc.dial_exit(exit_) as tls:
            mc.open_stream(tls, exit_, pass_, *where)
    except mc.Refused as e:
        print(f"8 REPLAY    the same pass again: {e}")
    else:
        raise SystemExit("a spent pass was accepted twice")
    print("MOCK RUN OK - a pretend network on this machine, not the live one")


def run_check():
    """No credential and no pass: public key list, public node list, one handshake."""
    key = mc.fetch_epoch_keys(PLATFORM)[0]
    print(f"KEYS        epoch {key.epoch_id}: RSA-2048, both encodings agree, not expired")
    exits = []
    for node in mc._call(REGISTRY, "/nodes")["nodes"]:
        caps = node.get("capabilities") or []
        value = {c.split(":", 1)[0]: c.split(":", 1)[1] for c in caps if ":" in c}
        exits.append(
            {
                "node_did": node["did"],
                "node_ed25519_pubkey_hex": node.get("transport_id"),
                "exit_ip": value.get("exit_ip"),
                "egress_port": value.get("egress_port", 4434),
                "tls_alpn": mc.ALPN if "egress:tls13" in caps else None,
                "supports_privacy_pass": "egress:privacy-pass-v1" in caps and "exit_ip" in value,
                "reachability": "bridged" if "egress:bridged" in caps else "direct",
                "require_dual_hop": "privacy:require-dual-hop" in caps,
            }
        )
    exit_ = mc.choose_exit(exits)
    with mc.dial_exit(exit_):
        print(f"PINNED      {exit_.node_did[:25]}…  TLS 1.3, key matches its DID")
    print("CHECK OK - nothing was bought, and nothing was sent through the exit")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--mock", action="store_true", help="a pretend network on this machine")
    mode.add_argument("--check", action="store_true", help="live, without a credential")
    parser.add_argument("--host", default="api.ipify.org", help="an https site to fetch")
    parser.add_argument("--path", default="/")
    args = parser.parse_args()
    try:
        if args.mock:
            run_mock()
        elif args.check:
            run_check()
        else:
            credential = os.environ.get("LIBERTYNET_CREDENTIAL")
            if not credential:
                sys.exit(
                    "Set LIBERTYNET_CREDENTIAL to a platform credential with the scopes\n"
                    "network:read and network:egress. The operator grants network:egress.\n"
                    "Without one, try --mock or --check."
                )
            buy_and_spend(PLATFORM, credential, args.host, 443, args.path)
    except (mc.Refused, OSError) as e:
        sys.exit(f"STOPPED     {e}")


if __name__ == "__main__":
    main()
