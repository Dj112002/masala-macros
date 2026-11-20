#!/bin/sh
# Downloads the Tailwind CSS standalone CLI (no Node.js needed) into ./bin/tailwindcss
# and verifies its SHA-256 checksum against the official release checksums.
# Works on macOS and Linux (arm64 / x64). Used by `make setup` and the Dockerfile.
set -eu

TAILWIND_VERSION="${TAILWIND_VERSION:-v4.3.5}"
DEST_DIR="${DEST_DIR:-bin}"

case "$(uname -s)" in
  Darwin) os="macos" ;;
  Linux)  os="linux" ;;
  *) echo "Unsupported OS: $(uname -s)" >&2; exit 1 ;;
esac

case "$(uname -m)" in
  arm64|aarch64) arch="arm64" ;;
  x86_64|amd64)  arch="x64" ;;
  *) echo "Unsupported architecture: $(uname -m)" >&2; exit 1 ;;
esac

asset="tailwindcss-${os}-${arch}"
base_url="https://github.com/tailwindlabs/tailwindcss/releases/download/${TAILWIND_VERSION}"

if [ -x "${DEST_DIR}/tailwindcss" ] && "${DEST_DIR}/tailwindcss" --help 2>/dev/null | head -n 1 | grep -q "${TAILWIND_VERSION#v}"; then
  echo "Tailwind ${TAILWIND_VERSION} already installed at ${DEST_DIR}/tailwindcss"
  exit 0
fi

mkdir -p "${DEST_DIR}"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

echo "Downloading ${asset} ${TAILWIND_VERSION}..."
curl -fsSL -o "${tmp}/${asset}" "${base_url}/${asset}"
curl -fsSL -o "${tmp}/sha256sums.txt" "${base_url}/sha256sums.txt"

expected="$(grep -E " [*.\/]*${asset}\$" "${tmp}/sha256sums.txt" | awk '{print $1}')"
if command -v sha256sum >/dev/null 2>&1; then
  actual="$(sha256sum "${tmp}/${asset}" | awk '{print $1}')"
else
  actual="$(shasum -a 256 "${tmp}/${asset}" | awk '{print $1}')"
fi

if [ -z "${expected}" ] || [ "${expected}" != "${actual}" ]; then
  echo "Checksum verification FAILED for ${asset}" >&2
  exit 1
fi

mv "${tmp}/${asset}" "${DEST_DIR}/tailwindcss"
chmod +x "${DEST_DIR}/tailwindcss"
echo "Installed Tailwind ${TAILWIND_VERSION} -> ${DEST_DIR}/tailwindcss (checksum OK)"
