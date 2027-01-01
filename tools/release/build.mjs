#!/usr/bin/env node
/**
 * Build every developer artifact for one version into dist/release/v<version>/.
 *
 *     node tools/release/build.mjs                # refuses a dirty tree
 *     node tools/release/build.mjs --allow-dirty  # for trying the script out
 *
 * It uploads nothing, tags nothing and publishes nothing.
 *
 * Environment:
 *   LN_PYTHON               python with the `build` module (default: python3)
 *   LN_RELEASE_SIGNING_KEY  gpg key id; unset means the output is UNSIGNED
 */

import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { copyFileSync, cpSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const at = (...p) => path.join(ROOT, ...p);
const read = (f) => readFileSync(at(f), "utf8");
const run = (cmd, args, cwd = ROOT) => execFileSync(cmd, args, { cwd, stdio: ["ignore", "pipe", "inherit"], encoding: "utf8" });
const die = (msg) => {
  console.error(`✗ ${msg}`);
  process.exit(1);
};

// One version across every component: a release tag that means four different
// numbers cannot be checked by the person installing it.
const versions = {
  "create-libertynet-agent": JSON.parse(read("create-libertynet-agent/package.json")).version,
  "mcp-server": JSON.parse(read("mcp-server/package.json")).version,
  "sdk/typescript": JSON.parse(read("sdk/typescript/package.json")).version,
  "sdk/python": /^version\s*=\s*"([^"]+)"/m.exec(read("sdk/python/pyproject.toml"))?.[1],
};
const version = versions["create-libertynet-agent"];
if (Object.values(versions).some((v) => v !== version)) die(`component versions differ: ${JSON.stringify(versions)}`);

const dirty = run("git", ["status", "--porcelain"]).trim() !== "";
if (dirty && !process.argv.includes("--allow-dirty")) die("working tree has uncommitted changes (--allow-dirty to try it anyway)");
const commit = run("git", ["rev-parse", "HEAD"]).trim();

const python = process.env.LN_PYTHON || "python3";
try {
  run(python, ["-c", "import build.__main__"]);
} catch {
  die(`${python} has no \`build\` module; install it (pip install build) or set LN_PYTHON`);
}

const OUT = at("dist/release", `v${version}`);
rmSync(OUT, { recursive: true, force: true });
mkdirSync(OUT, { recursive: true });

// CLI scaffolder
run("npm", ["pack", "--silent", "--pack-destination", OUT], at("create-libertynet-agent"));

// TypeScript SDK: a stale dist/ would be packed as if it were current.
rmSync(at("sdk/typescript/dist"), { recursive: true, force: true });
run("npm", ["ci", "--silent", "--no-audit", "--no-fund"], at("sdk/typescript"));
run("npm", ["run", "--silent", "build"], at("sdk/typescript"));
run("npm", ["pack", "--silent", "--pack-destination", OUT], at("sdk/typescript"));

// Python SDK, from a copy so build/ and *.egg-info stay out of the repository.
const tmp = mkdtempSync(path.join(tmpdir(), "ln-release-py-"));
try {
  cpSync(at("sdk/python"), tmp, {
    recursive: true,
    filter: (src) => !/(__pycache__|\.egg-info|\.pytest_cache|[\\/](dist|build))$/.test(src),
  });
  run(python, ["-m", "build", "--outdir", OUT, tmp]);
} finally {
  rmSync(tmp, { recursive: true, force: true });
}

// MCP server: the single-file bundle. `npm pack` of mcp-server/ would ship a
// server that reads docs-site/ from a repository the user does not have.
run("node", ["tools/bundle-mcp.mjs"]);
copyFileSync(at("site/public/mcp/libertynet-mcp.mjs"), path.join(OUT, `libertynet-mcp-${version}.mjs`));

copyFileSync(at("tools/release/install.sh"), path.join(OUT, "install.sh"));

const expected = [
  [`create-libertynet-agent-${version}.tgz`, "cli"],
  [`libertynet-mcp-${version}.mjs`, "mcp"],
  [`libertynet-sdk-${version}.tgz`, "sdk-ts"],
  [`libertynet-${version}-py3-none-any.whl`, "sdk-py"],
  [`libertynet-${version}.tar.gz`, "sdk-py"],
  ["install.sh", "installer"],
];
const built = readdirSync(OUT).sort();
const wanted = expected.map(([name]) => name).sort();
if (JSON.stringify(built) !== JSON.stringify(wanted)) die(`unexpected artifacts\n  built:  ${built}\n  wanted: ${wanted}`);

const sha256 = (name) => createHash("sha256").update(readFileSync(path.join(OUT, name))).digest("hex");
const key = process.env.LN_RELEASE_SIGNING_KEY;
const manifest = {
  version,
  tag: `v${version}`,
  commit,
  dirty,
  signed: Boolean(key),
  files: expected.map(([name, component]) => ({
    name,
    component,
    size: readFileSync(path.join(OUT, name)).length,
    sha256: sha256(name),
  })),
};
writeFileSync(path.join(OUT, "manifest.json"), `${JSON.stringify(manifest, null, 2)}\n`);

const sums = [...wanted, "manifest.json"].map((name) => `${sha256(name)}  ${name}\n`).join("");
writeFileSync(path.join(OUT, "SHA256SUMS"), sums);

if (key) {
  const sig = path.join(OUT, "SHA256SUMS.asc");
  run("gpg", ["--batch", "--local-user", key, "--armor", "--detach-sign", "--output", sig, path.join(OUT, "SHA256SUMS")]);
  run("gpg", ["--batch", "--verify", sig, path.join(OUT, "SHA256SUMS")]);
}

console.log(`✓ v${version} from ${commit.slice(0, 7)}${dirty ? " (dirty)" : ""} → ${path.relative(ROOT, OUT)}`);
process.stdout.write(sums);
console.log(`SHA256SUMS sha256: ${sha256("SHA256SUMS")}`);
console.log(key ? `signed with ${key}` : "UNSIGNED (未签名): LN_RELEASE_SIGNING_KEY is not set");
