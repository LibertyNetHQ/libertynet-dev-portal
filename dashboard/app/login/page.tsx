"use client";

/**
 * Operator sign-in.
 *
 * The private key is pasted, used once to sign a single challenge, and zeroed.
 * It is never transmitted, never stored, and never included in an error message —
 * a key in a stack trace is a key in your error reporter.
 */

import { useRouter } from "next/navigation";
import { useState } from "react";

import { docsUrl } from "../../lib/docs";
import { attemptsRemaining, login, type DeviceCredential } from "../../lib/session";
import { useSession } from "../components/SessionProvider";

export default function Login() {
  const router = useRouter();
  const { setSession } = useSession();

  const [credentialJson, setCredentialJson] = useState("");
  const [secretHex, setSecretHex] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setBusy(true);

    try {
      let credential: DeviceCredential;
      try {
        credential = JSON.parse(credentialJson);
      } catch {
        throw new Error("The device credential is not valid JSON.");
      }

      const clean = secretHex.trim().replace(/\s+/g, "");
      if (!/^[0-9a-fA-F]{64}$/.test(clean)) {
        throw new Error("The device key must be 64 hex characters (32 bytes).");
      }

      const secret = new Uint8Array(32);
      for (let i = 0; i < 32; i++) secret[i] = Number.parseInt(clean.slice(i * 2, i * 2 + 2), 16);

      const session = await login(credential, secret);

      // Clear the inputs immediately — the key should not sit in a DOM node, or
      // in a form the browser might offer to restore.
      setSecretHex("");
      setCredentialJson("");

      setSession(session);
      router.push("/");
    } catch (err) {
      // Deliberately only the message. Never the key, never the credential.
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <h2>Sign in</h2>
      <form className="card" onSubmit={submit}>
        <label htmlFor="cred">Device credential (JSON)</label>
        <textarea
          id="cred"
          value={credentialJson}
          onChange={(e) => setCredentialJson(e.target.value)}
          placeholder='{"credential_id": "...", "operator_did": "did:svrp:o:...", ...}'
          spellCheck={false}
          autoComplete="off"
          required
        />

        <label htmlFor="key">Device private key (64 hex characters)</label>
        <input
          id="key"
          type="password"
          className="mono"
          value={secretHex}
          onChange={(e) => setSecretHex(e.target.value)}
          placeholder="Paste from your keychain — never from a file in a repository"
          spellCheck={false}
          autoComplete="off"
          required
        />

        {error && (
          <div className="notice fault" style={{ marginTop: 16, marginBottom: 0 }}>
            <strong>Sign-in failed.</strong> {error}
          </div>
        )}

        <div style={{ display: "flex", alignItems: "center", gap: 14, marginTop: 18, flexWrap: "wrap" }}>
          <button className="btn primary" type="submit" disabled={busy}>
            {busy ? "Signing in…" : "Sign in"}
          </button>
          <span className="small muted">{attemptsRemaining()} attempts remaining</span>
        </div>
      </form>

      <p className="small muted">
        Your key stays in this browser and is erased after signing in.{" "}
        <a href={docsUrl("guides/operator-login")}>How to get a key</a>
      </p>
    </>
  );
}
