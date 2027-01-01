#!/usr/bin/env bash
#
# Install the LibertyNet developer tools from a release, checking SHA-256 first.
# Nothing is installed unless every requested file has been verified.
#
#   bash install.sh --version 0.1.0
#
#   --version V        release to install (tag vV)
#   --component LIST   comma list of cli,mcp,sdk-ts,sdk-py (default: cli,mcp)
#   --prefix DIR       default: $HOME/.libertynet
#   --base-url URL     https:// or file:// directory holding the release files
#   --sums-sha256 HEX  expected SHA-256 of SHA256SUMS, obtained elsewhere
#   --keyring FILE     gpg keyring; requires a valid SHA256SUMS.asc
#
# SHA256SUMS comes from the same place as the files, so on its own it catches
# corruption, not a replaced release. --sums-sha256 or --keyring do that.
#
# The SDKs are downloaded and verified, not installed into your project: the
# command to do that is printed. Tested on Linux only.

set -euo pipefail

die() { printf 'error: %s\n' "$1" >&2; exit 1; }

main() {
  local version="" components="cli,mcp" prefix="${HOME:-}/.libertynet" base="" pin="" keyring=""
  while [[ $# -gt 0 ]]; do
    [[ $# -ge 2 ]] || die "unknown or incomplete option: $1"
    case "$1" in
      --version) version="$2" ;;
      --component) components="$2" ;;
      --prefix) prefix="$2" ;;
      --base-url) base="$2" ;;
      --sums-sha256) pin="$2" ;;
      --keyring) keyring="$2" ;;
      *) die "unknown option: $1" ;;
    esac
    shift 2
  done

  [[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "--version X.Y.Z is required"
  [[ "$prefix" == /* ]] || die "--prefix must be an absolute path"
  [[ -n "$base" ]] || base="https://github.com/LibertyNetHQ/libertynet-dev-portal/releases/download/v${version}"

  local tool
  for tool in curl tar awk; do command -v "$tool" >/dev/null || die "$tool is required"; done

  local list c name names=() kinds=()
  IFS=',' read -r -a list <<<"$components"
  [[ ${#list[@]} -gt 0 ]] || die "--component is empty"
  for c in "${list[@]}"; do
    case "$c" in
      cli) name="create-libertynet-agent-${version}.tgz" ;;
      mcp) name="libertynet-mcp-${version}.mjs" ;;
      sdk-ts) name="libertynet-sdk-${version}.tgz" ;;
      sdk-py) name="libertynet-${version}-py3-none-any.whl" ;;
      *) die "unknown component: $c" ;;
    esac
    if [[ "$c" == cli || "$c" == mcp ]]; then
      command -v node >/dev/null || die "Node.js 20 or newer is required for $c"
      node -e 'process.exit(Number(process.versions.node.split(".")[0]) >= 20 ? 0 : 1)' ||
        die "Node.js 20 or newer is required for $c"
    fi
    names+=("$name")
    kinds+=("$c")
  done

  work="$(mktemp -d)"
  trap 'rm -rf "$work"' EXIT

  fetch() {
    curl -fsSL --proto '=https,file' --proto-redir '=https' -o "$work/$1" "${base%/}/$1" ||
      die "could not download ${base%/}/$1"
  }
  digest() {
    local out
    if command -v sha256sum >/dev/null; then out="$(sha256sum "$1")"; else out="$(shasum -a 256 "$1")"; fi
    printf '%s' "${out%% *}"
  }

  fetch SHA256SUMS
  if [[ -n "$pin" ]]; then
    [[ "$(digest "$work/SHA256SUMS")" == "$pin" ]] || die "SHA256SUMS does not match --sums-sha256"
  fi
  if [[ -n "$keyring" ]]; then
    command -v gpgv >/dev/null || die "gpgv is required with --keyring"
    [[ "$keyring" == /* ]] || keyring="$PWD/$keyring"
    fetch SHA256SUMS.asc
    gpgv --keyring "$keyring" "$work/SHA256SUMS.asc" "$work/SHA256SUMS" >/dev/null 2>&1 ||
      die "SHA256SUMS signature is not valid for the given keyring"
    echo "signature: verified with $keyring"
  else
    echo "signature: NOT verified (未签名或未验签; pass --keyring to require one)"
  fi

  # Pass 1: download and verify everything. Nothing is written to the prefix yet.
  local i want entries
  for i in "${!names[@]}"; do
    name="${names[$i]}"
    want="$(awk -v n="$name" '$2 == n { print $1 }' "$work/SHA256SUMS")"
    [[ "$want" =~ ^[0-9a-f]{64}$ ]] || die "SHA256SUMS must list $name exactly once"
    fetch "$name"
    [[ "$(digest "$work/$name")" == "$want" ]] || die "checksum mismatch for $name; nothing installed"
    echo "verified: $name"
    if [[ "${kinds[$i]}" == cli ]]; then
      entries="$(tar -tzf "$work/$name")" || die "$name is not a readable archive"
      if printf '%s\n' "$entries" | grep -Evq '^package/' || printf '%s\n' "$entries" | grep -Eq '(^|/)\.\.(/|$)'; then
        die "$name holds paths outside package/"
      fi
    fi
  done

  # Pass 2: install.
  mkdir -p "$prefix/bin" "$prefix/lib" "$prefix/packages"
  for i in "${!names[@]}"; do
    name="${names[$i]}"
    case "${kinds[$i]}" in
      cli)
        local dir="$prefix/lib/create-libertynet-agent-${version}"
        rm -rf "$dir"
        mkdir -p "$dir"
        tar -xzf "$work/$name" -C "$dir" --strip-components=1 --no-same-owner
        printf '#!/usr/bin/env bash\nexec node %q "$@"\n' "$dir/index.mjs" >"$prefix/bin/create-libertynet-agent"
        chmod 755 "$prefix/bin/create-libertynet-agent"
        echo "installed: $prefix/bin/create-libertynet-agent"
        ;;
      mcp)
        cp "$work/$name" "$prefix/bin/libertynet-mcp"
        chmod 755 "$prefix/bin/libertynet-mcp"
        echo "installed: $prefix/bin/libertynet-mcp"
        ;;
      sdk-ts)
        cp "$work/$name" "$prefix/packages/$name"
        printf 'TypeScript SDK: npm install %q\n' "$prefix/packages/$name"
        ;;
      sdk-py)
        cp "$work/$name" "$prefix/packages/$name"
        printf 'Python SDK: python3 -m pip install %q\n' "$prefix/packages/$name"
        ;;
    esac
  done
}

# Last line on purpose: a truncated download of this script runs nothing.
main "$@"
