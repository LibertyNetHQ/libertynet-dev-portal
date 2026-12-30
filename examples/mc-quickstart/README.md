# MachineConnect quickstart: an anonymous pass and an exit

Fetch a web page through somebody else's node, and pay for it without telling that node, or
the platform that sold you the access, that the two events belong together.

```bash
pip install cryptography
python3 quickstart.py --mock
```

```text
1 KEYS      epoch ep_mock, up to 1048576 bytes per pass
2 EXIT      did:svrp:35afe475a69507c6…  DID matches its key
3 PASS      signed blind, unblinded here, signature verifies
4 PINNED    TLS 1.3, and the exit holds the key in its DID
5 OPEN      the exit took the pass, stream es_01b41207eae13e00
6 REPLY     HTTP/1.1 200 OK: hello from the far side of the exit
7 RECEIPT   signed by the exit, 718 bytes up and 1355 down, as counted here
8 REPLAY    the same pass again: the exit refused: blind_pass_spent
MOCK RUN OK - a pretend network on this machine, not the live one
```

## Three ways to run it

| Command | Talks to | Needs |
|---|---|---|
| `python3 quickstart.py --mock` | a pretend platform, exit and website on `127.0.0.1` | nothing |
| `python3 quickstart.py --check` | the live network, read-only: key list, node list, one TLS handshake with an exit | nothing |
| `python3 quickstart.py` | the live network, all seven steps | a credential, see below |

### The credential

The full run needs a platform credential with two scopes: `network:read` to list exits, and
`network:egress` to buy a pass. **You cannot give yourself `network:egress`. The network's
operator grants it.** Without it, the platform answers `403` and names the missing scope.

```bash
read -rs LIBERTYNET_CREDENTIAL && export LIBERTYNET_CREDENTIAL
python3 quickstart.py                      # asks api.ipify.org which address it sees
python3 quickstart.py --host example.com
```

The program reads it from the environment only, and sends it only to the platform, only over
https. Keep it on your server. Never ship it in an app.

Each pass takes its full size (`max_bytes_per_pass`, 256 MiB when this was written) from your
daily quota when you buy it, however little you then use.

| Variable | Default |
|---|---|
| `LIBERTYNET_CREDENTIAL` | none |
| `LN_PLATFORM_URL` | `https://platform-sandbox.libertynet.ai` |
| `LN_REGISTRY_URL` | `https://registry.libertynet.ai` (`--check` only) |

## What has actually been run

Dated 2026-12-30. Please do not read more into it than it says.

| Step | Against the live network | Against the mock |
|---|---|---|
| Fetch the issuer's keys, check both encodings | **yes** | yes |
| Match an exit's DID to its key | **yes**, from the public node list | yes |
| TLS 1.3 to the exit, key pinned to its DID | **yes** | yes |
| List exits through the platform API | no: needs a credential | yes |
| Buy a blind pass | no: needs `network:egress` | yes |
| Open a stream with the pass | no: needs a pass | yes |
| Website TLS inside the stream | the TLS code against real sites, but not through an exit | yes |
| Signed receipt, refusal of a spent pass | no: needs a pass | yes |

The mock was written for this example from the same description of the protocol as the client.
If that description is wrong, both are wrong in the same way and the mock run still passes.

## How it works

**1. Get the issuer's public keys.** `GET /v1/network/egress/blind-pass/keys`, sent *without* the
credential. An issuer that knew who was asking could give each customer a different key and
recognise every pass later.

**2. Choose an exit.** `GET /v1/network/egress/exits`. The example takes the first exit that
accepts passes, can be dialled directly and does not ask for a second hop. Its DID has the form
`did:svrp:<64 hex>`, which *is* its Ed25519 key, so checking the pair needs nobody's help.

**3. Buy a pass, blind.** The client makes a random 32-byte nonce and the message

```text
libertynet.egress-blind-pass/1|<epoch_id>|<32 nonce bytes>
```

It encodes the message for RSA-PSS (SHA-384, 48-byte salt), multiplies it by a random factor and
posts the product to `POST /v1/network/egress/blind-pass`:

```json
{ "epoch_id": "ep_…", "blinded_msg_hex": "<512 hex>" }
```

The issuer signs that number and returns `blind_sig_hex`. Dividing the factor out leaves an ordinary
RSA-PSS signature on a message the issuer has never seen. This is RSABSSA-SHA384-PSS from
[RFC 9474](https://www.rfc-editor.org/rfc/rfc9474). The client verifies the result, so an issuer that
signed something else is caught here and not at the exit.

**4. Dial the exit and pin its key.** TLS 1.3, ALPN `libertynet-egress/1`. The certificate is
self-signed, and no authority vouches for it. The client requires instead that the certificate hold
exactly the key in the DID. **Nothing is sent before that check passes**: a pass is money, and
whoever receives it first can spend it.

**5. Open a stream.** One line of JSON each way:

```text
→ {"token":{"schema":"libertynet.egress-blind-pass/1","epoch_id":"…","nonce":"…","signature":"…"},"proto":"tcp","host":"api.ipify.org","port":443}
← {"ok":true,"stream_id":"es_…","exit_ip":"…","proto":"tcp"}
```

**6. Exchange frames.** One type byte, a four-byte big-endian length, then at most 65536 bytes:

| Type | Meaning |
|---|---|
| `1` | data |
| `2` | this side has finished sending |
| `3` | receipt |
| `4` | the exit stopped the stream, with the reason |

The example runs normal website TLS *inside* these frames, with normal certificate checks. The exit
is a stranger's machine in the middle of your connection. Do not turn those checks off.

**7. Check the receipt.** The exit signs what it carried. The client checks the signature, that the
receipt is for this pass and this stream, and that the byte counts equal its own.

## When it stops

| Message | Meaning |
|---|---|
| `answered HTTP 403 … required_scope` | the credential lacks the scope named there |
| `the exit's TLS key is not the key in its DID` | not the exit you chose. Nothing was sent, and the pass is still good |
| `the exit refused: blind_pass_spent` | this pass was used before |
| `the exit refused: unauthorized` | the exit does not know this epoch yet, or the pass is invalid or expired |
| `the exit refused: destination_not_permitted` | the exit does not serve that address or port |
| `no exit that accepts passes…` | none is online now, or all of them ask for a second hop |

An exit marks the pass as spent before it looks at the destination. After a refused destination,
buy another.

## What this does not hide

- **The exit sees your IP address.** This client goes there directly. It also sees the name of the
  site you visit, though not what you say to it.
- **The platform knows that you bought a pass, and when.** It cannot recognise the pass, but if
  you spend it one second later, time alone may link the two. Buy passes ahead of need. This example
  does not, so that it stays short.
- **The platform tells you which exits exist and what their keys are.** Pinning proves that you
  reached the exit it named. It does not prove that the exit is honest.
- **A site that you log in to still knows who you are.**

## Files

| File | |
|---|---|
| [`mc_egress.py`](mc_egress.py) | the client. Copy this one |
| [`quickstart.py`](quickstart.py) | the program above |
| [`mock.py`](mock.py) | the pretend network |
| [`test_mc_egress.py`](test_mc_egress.py) | what must be refused, and what must never be sent |
