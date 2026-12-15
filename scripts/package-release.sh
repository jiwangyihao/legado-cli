#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-only
set -eu

if [ $# -ne 1 ]; then
  echo "Usage: $0 <version> (e.g. v0.1.1)" >&2
  exit 2
fi

RAW_VER=$1
VERSION=${RAW_VER#v}
TAG=v$VERSION
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
DIST=$ROOT/dist
ARCHIVE="legado-cli-${TAG}.tar.gz"

if [ ! -f "$ROOT/build/install/legado-cli/lib/legado-cli.jar" ]; then
  (cd "$ROOT" && ./gradlew --console=plain installDist)
fi

STAGE=$(mktemp -d)
trap 'rm -rf "$STAGE"' EXIT INT TERM
PKG=$STAGE/legado-cli-${TAG}
mkdir -p "$PKG/bin" "$PKG/lib" "$PKG/webview-bridge/bin" "$PKG/webview-bridge/src" "$PKG/examples"

cp "$ROOT/bin/legado-cli" "$PKG/bin/legado-cli"
chmod 755 "$PKG/bin/legado-cli"
cp "$ROOT/bin/legado-cli.cmd" "$PKG/bin/legado-cli.cmd"
chmod 644 "$PKG/bin/legado-cli.cmd"
cp "$ROOT"/build/install/legado-cli/lib/*.jar "$PKG/lib/"

cp "$ROOT/webview-bridge/bin/legado-webview-bridge" "$PKG/webview-bridge/bin/legado-webview-bridge"
chmod 755 "$PKG/webview-bridge/bin/legado-webview-bridge"
if [ -f "$ROOT/webview-bridge/bin/legado-webview-bridge.cmd" ]; then
  cp "$ROOT/webview-bridge/bin/legado-webview-bridge.cmd" "$PKG/webview-bridge/bin/legado-webview-bridge.cmd"
  chmod 644 "$PKG/webview-bridge/bin/legado-webview-bridge.cmd"
fi
for py in "$ROOT"/webview-bridge/src/*.py; do
  cp "$py" "$PKG/webview-bridge/src/"
done

cp "$ROOT/examples/probe.json" "$PKG/examples/probe.json"
cp "$ROOT/LICENSE" "$PKG/LICENSE"

cat > "$PKG/NOTICE.txt" <<EOF
legado-cli ${TAG}
License: GNU General Public License v3.0 (GPL-3.0-only). See LICENSE in this archive.

Complete Corresponding Source (GPL-3.0 Section 6(d)):
  Repository: https://github.com/jiwangyihao/legado-cli
  Release tag: ${TAG}
  Clone command (required for complete source including submodule and build scripts):
    git clone --branch ${TAG} --recurse-submodules https://github.com/jiwangyihao/legado-cli.git

Note: GitHub's automatically generated source archives do NOT include Git submodules.
Use the --recurse-submodules clone command above to obtain the complete corresponding source.

Pinned upstream engine submodule:
  https://github.com/Luoyacheng/legado-E/tree/8b87c5aba4df91c39a3a0939a68a1180b9f2ee1c

Upstream file-specific license notices remain in force, including GPL-2.0-only
with the Classpath exception on applicable Rhino adapter files.
EOF

mkdir -p "$DIST"
tar -C "$STAGE" -czf "$DIST/$ARCHIVE" "legado-cli-${TAG}"

# Sanity checks: no upstream source tree, no .git, no __pycache__
if tar -tzf "$DIST/$ARCHIVE" | grep -Eq '(^|/)(\.git|upstream|__pycache__)(/|$)|\.pyc$'; then
  echo "ERROR: forbidden files found in $DIST/$ARCHIVE" >&2
  exit 1
fi

if command -v sha256sum >/dev/null 2>&1; then
  (cd "$DIST" && sha256sum "$ARCHIVE" > SHA256SUMS.txt)
elif command -v shasum >/dev/null 2>&1; then
  (cd "$DIST" && shasum -a 256 "$ARCHIVE" > SHA256SUMS.txt)
else
  echo "ERROR: sha256sum or shasum is required" >&2
  exit 1
fi

echo "Packaged $DIST/$ARCHIVE"
cat "$DIST/SHA256SUMS.txt"
