/**
 * The release installer must refuse anything it cannot verify. Every case here
 * installs from a local file:// directory into a throwaway prefix.
 */
import { test } from "node:test";
import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const INSTALL = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../release/install.sh");
const VERSION = "9.9.9"; // fixture only
const CLI = `create-libertynet-agent-${VERSION}.tgz`;
const MCP = `libertynet-mcp-${VERSION}.mjs`;
const sha = (file) => createHash("sha256").update(readFileSync(file)).digest("hex");

function fixture(t) {
  const root = mkdtempSync(path.join(tmpdir(), "ln-install-test-"));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const release = path.join(root, "release");
  mkdirSync(path.join(root, "package"), { recursive: true });
  mkdirSync(release);
  writeFileSync(path.join(root, "package/index.mjs"), 'console.log("cli-ok", process.argv[2]);\n');
  execFileSync("tar", ["-czf", path.join(release, CLI), "-C", root, "package"]);
  writeFileSync(path.join(release, MCP), '#!/usr/bin/env node\nconsole.log("mcp-ok");\n');
  const f = { root, release, prefix: path.join(root, "prefix") };
  f.writeSums = () =>
    writeFileSync(path.join(release, "SHA256SUMS"), [CLI, MCP].map((n) => `${sha(path.join(release, n))}  ${n}\n`).join(""));
  f.writeSums();
  f.install = (...extra) =>
    spawnSync(
      "bash",
      [INSTALL, "--version", VERSION, "--prefix", f.prefix, "--base-url", pathToFileURL(release).href, ...extra],
      { encoding: "utf8" },
    );
  return f;
}

function refused(f, result, why) {
  assert.notEqual(result.status, 0, result.stdout);
  assert.match(result.stderr, why);
  assert.equal(existsSync(f.prefix), false, "nothing may be installed");
}

test("installs verified files and says the signature was not checked", (t) => {
  const f = fixture(t);
  const r = f.install("--sums-sha256", sha(path.join(f.release, "SHA256SUMS")));
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stdout, /NOT verified/);
  const out = execFileSync(path.join(f.prefix, "bin/create-libertynet-agent"), ["x"], { encoding: "utf8" });
  assert.equal(out, "cli-ok x\n");
  assert.equal(execFileSync(path.join(f.prefix, "bin/libertynet-mcp"), { encoding: "utf8" }), "mcp-ok\n");
});

test("one tampered file installs nothing at all", (t) => {
  const f = fixture(t);
  writeFileSync(path.join(f.release, MCP), "tampered\n"); // the CLI before it is intact
  refused(f, f.install(), /checksum mismatch/);
});

test("a file missing from SHA256SUMS is refused", (t) => {
  const f = fixture(t);
  writeFileSync(path.join(f.release, "SHA256SUMS"), `${sha(path.join(f.release, CLI))}  ${CLI}\n`);
  refused(f, f.install(), /exactly once/);
});

test("a missing SHA256SUMS is refused", (t) => {
  const f = fixture(t);
  rmSync(path.join(f.release, "SHA256SUMS"));
  refused(f, f.install(), /could not download/);
});

test("a missing artifact is refused", (t) => {
  const f = fixture(t);
  rmSync(path.join(f.release, MCP));
  refused(f, f.install(), /could not download/);
});

test("a wrong --sums-sha256 is refused", (t) => {
  const f = fixture(t);
  refused(f, f.install("--sums-sha256", "0".repeat(64)), /does not match/);
});

test("plain http is refused", (t) => {
  const f = fixture(t);
  const r = spawnSync("bash", [INSTALL, "--version", VERSION, "--prefix", f.prefix, "--base-url", "http://127.0.0.1:9"], { encoding: "utf8" });
  refused(f, r, /could not download/);
});

test("an archive with paths outside package/ is refused", (t) => {
  const f = fixture(t);
  writeFileSync(path.join(f.root, "evil"), "x");
  execFileSync("tar", ["-czf", path.join(f.release, CLI), "-C", f.root, "package", "evil"]);
  f.writeSums();
  refused(f, f.install(), /outside package/);
});

test("--keyring requires a good signature", (t) => {
  if (spawnSync("gpg", ["--version"]).status !== 0) return t.skip("gpg not installed");
  const f = fixture(t);
  const home = path.join(f.root, "gnupg");
  mkdirSync(home, { mode: 0o700 });
  const gpg = (...args) => execFileSync("gpg", ["--homedir", home, "--batch", "--quiet", ...args], { stdio: "pipe" });
  t.after(() => spawnSync("gpgconf", ["--homedir", home, "--kill", "all"]));
  gpg("--passphrase", "", "--quick-gen-key", "release-test@example.invalid", "ed25519", "sign", "never");
  const keyring = path.join(f.root, "keyring.gpg");
  gpg("--output", keyring, "--export", "release-test@example.invalid");

  refused(f, f.install("--keyring", keyring), /could not download .*SHA256SUMS\.asc/);

  const sums = path.join(f.release, "SHA256SUMS");
  gpg("--armor", "--detach-sign", "--output", `${sums}.asc`, sums);
  const original = readFileSync(sums);
  writeFileSync(sums, Buffer.concat([original, Buffer.from("\n")]));
  refused(f, f.install("--keyring", keyring), /signature is not valid/);

  writeFileSync(sums, original);
  const ok = f.install("--keyring", keyring);
  assert.equal(ok.status, 0, ok.stderr);
  assert.match(ok.stdout, /signature: verified/);
});
