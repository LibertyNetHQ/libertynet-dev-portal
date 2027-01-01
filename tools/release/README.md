# Releasing the developer tools

Nothing here uploads, tags or publishes. **No release exists yet**, so the
installer's default download address has nothing behind it until one is made.

| Component | Release file | Source |
|---|---|---|
| CLI scaffolder (needs Node 20+; not a native binary) | `create-libertynet-agent-V.tgz` | `create-libertynet-agent/` |
| MCP server, single file | `libertynet-mcp-V.mjs` | `mcp-server/`, `docs-site/` |
| TypeScript SDK | `libertynet-sdk-V.tgz` | `sdk/typescript/` |
| Python SDK | `libertynet-V-py3-none-any.whl`, `libertynet-V.tar.gz` | `sdk/python/` |

Plus `install.sh`, `manifest.json`, `SHA256SUMS`, and `SHA256SUMS.asc` when signed.

Only sources in this public repository are packaged.

## Build

```bash
pip install build        # or point LN_PYTHON at a python that has it
node tools/release/build.mjs
```

Output is in `dist/release/vV/`. `LN_RELEASE_SIGNING_KEY=<gpg key id>` signs
`SHA256SUMS`; without it the build says **UNSIGNED (未签名)**.

## Install

```bash
bash install.sh --version V [--component cli,mcp,sdk-ts,sdk-py] [--prefix DIR]
```

To try it on a local build, add `--base-url "file://$PWD/dist/release/vV"`.
Pass `--sums-sha256` (printed by the build, published somewhere other than the
release itself) or `--keyring` to detect a replaced release.

## Checklist

Owner decisions, before the first release:

- [ ] Licence. There is no `LICENSE` file; both SDKs declare Apache-2.0, the CLI
      and MCP server say "SEE LICENSE IN REPOSITORY".
- [ ] Signing key, and where its public half is published.
- [ ] Tag name. The build proposes `vV`.

For each release:

- [ ] All four version numbers are equal (the build refuses otherwise) and unused.
- [ ] `node tools/check-all.mjs` passes on the commit being released.
- [ ] `node --test tools/test/release.test.mjs` passes.
- [ ] Build from a clean tree; `manifest.json` shows `"dirty": false` and that commit.
- [ ] Decide signed or unsigned, and say which in the release notes.
- [ ] Install every component from the local build into an empty prefix.
- [ ] Say in the release notes which systems were tested. Only Linux has been;
      macOS is unverified, and Windows is not supported by `install.sh`.
- [ ] Upload every file in `dist/release/vV/` to the release for tag `vV` (a person does this).
- [ ] Install again from the public address.

Publishing to npm and PyPI is separate (`tools/publish.sh`) and irreversible.
