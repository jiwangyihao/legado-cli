#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-only
set -eu

REPO="jiwangyihao/legado-cli"
VERSION="${LEGADO_VERSION:-latest}"
INSTALL_DIR="${LEGADO_INSTALL_DIR:-$HOME/.local/lib/legado-cli}"
BIN_DIR="${LEGADO_BIN_DIR:-$HOME/.local/bin}"

if [ -n "${LEGADO_RELEASE_BASE_URL:-}" ]; then
  BASE_URL=${LEGADO_RELEASE_BASE_URL%/}
elif [ "$VERSION" = "latest" ]; then
  BASE_URL="https://github.com/${REPO}/releases/latest/download"
else
  TAG=v${VERSION#v}
  BASE_URL="https://github.com/${REPO}/releases/download/${TAG}"
fi

download() {
  url=$1
  dest=$2
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL "$url" -o "$dest"
  elif command -v wget >/dev/null 2>&1; then
    wget -qO "$dest" "$url"
  else
    echo "legado-cli install error: curl or wget is required." >&2
    exit 1
  fi
}

verify_sha256() {
  sums=$1
  file=$2
  expected=$(awk -v f="$file" '$2 == f || $2 == ("*" f) { print $1; exit }' "$sums")
  if [ -z "$expected" ]; then
    echo "legado-cli install error: checksum entry for $file not found in SHA256SUMS.txt." >&2
    exit 1
  fi
  if command -v sha256sum >/dev/null 2>&1; then
    (cd "$(dirname -- "$sums")" && printf '%s  %s\n' "$expected" "$file" | sha256sum -c - >/dev/null)
  elif command -v shasum >/dev/null 2>&1; then
    (cd "$(dirname -- "$sums")" && printf '%s  %s\n' "$expected" "$file" | shasum -a 256 -c - >/dev/null)
  else
    echo "legado-cli install error: sha256sum or shasum is required to verify download integrity." >&2
    exit 1
  fi
}

java_major() {
  "$1" -version 2>&1 | awk -F'"' '/version/ { split($2, v, "."); print v[1]; exit }'
}

check_java() {
  for cand in "${LEGADO_JAVA:-}" "${LEGADO_JDK:+${LEGADO_JDK}/bin/java}" "${JAVA_HOME:+${JAVA_HOME}/bin/java}"; do
    if [ -n "$cand" ] && [ -x "$cand" ]; then
      m=$(java_major "$cand")
      if [ -n "$m" ] && [ "$m" -ge 21 ] 2>/dev/null && [ "$m" -lt 24 ] 2>/dev/null; then
        return 0
      fi
    fi
  done
  if command -v java >/dev/null 2>&1; then
    m=$(java_major "$(command -v java)")
    if [ -n "$m" ] && [ "$m" -ge 21 ] 2>/dev/null && [ "$m" -lt 24 ] 2>/dev/null; then
      return 0
    fi
  fi
  for dir in /usr/lib/jvm/* /Library/Java/JavaVirtualMachines/*/Contents/Home; do
    if [ -x "$dir/bin/java" ] && [ "$(java_major "$dir/bin/java")" = "21" ]; then
      return 0
    fi
  done
  if [ -x /usr/libexec/java_home ] && /usr/libexec/java_home -v 21 >/dev/null 2>&1; then
    return 0
  fi
  return 1
}

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT INT TERM

download "${BASE_URL}/SHA256SUMS.txt" "$TMP/SHA256SUMS.txt"

if [ "$VERSION" = "latest" ]; then
  ARCHIVE=$(awk '{ name=$2; sub(/^\*/, "", name); if (name ~ /^legado-cli-v.*\.tar\.gz$/) { print name; exit } }' "$TMP/SHA256SUMS.txt")
else
  ARCHIVE="legado-cli-v${VERSION#v}.tar.gz"
fi

if [ -z "$ARCHIVE" ]; then
  echo "legado-cli install error: could not resolve release archive name from SHA256SUMS.txt." >&2
  exit 1
fi

download "${BASE_URL}/${ARCHIVE}" "$TMP/${ARCHIVE}"
verify_sha256 "$TMP/SHA256SUMS.txt" "$ARCHIVE"

mkdir -p "$TMP/extract"
tar -xzf "$TMP/${ARCHIVE}" -C "$TMP/extract"

SRC=$(find "$TMP/extract" -mindepth 1 -maxdepth 1 -type d | head -n 1)
if [ -z "$SRC" ] || [ ! -x "$SRC/bin/legado-cli" ] || [ ! -f "$SRC/lib/legado-cli.jar" ]; then
  echo "legado-cli install error: extracted archive is missing bin/legado-cli or lib/legado-cli.jar." >&2
  exit 1
fi

PARENT=$(dirname -- "$INSTALL_DIR")
mkdir -p "$PARENT" "$BIN_DIR"
STAGE_TARGET="${INSTALL_DIR}.new.$$"
BACKUP="${INSTALL_DIR}.old.$$"
rm -rf "$STAGE_TARGET" "$BACKUP"
cp -R "$SRC" "$STAGE_TARGET"

if [ -e "$INSTALL_DIR" ] || [ -L "$INSTALL_DIR" ]; then
  mv "$INSTALL_DIR" "$BACKUP"
fi
if mv "$STAGE_TARGET" "$INSTALL_DIR"; then
  rm -rf "$BACKUP"
else
  if [ -e "$BACKUP" ]; then
    mv "$BACKUP" "$INSTALL_DIR" || true
  fi
  rm -rf "$STAGE_TARGET"
  echo "legado-cli install error: failed to activate new installation." >&2
  exit 1
fi

ln -sfn "$INSTALL_DIR/bin/legado-cli" "$BIN_DIR/legado-cli"
echo "Installed legado-cli to $INSTALL_DIR"
echo "Linked $BIN_DIR/legado-cli -> $INSTALL_DIR/bin/legado-cli"

if ! check_java; then
  echo "Note: Java 21 runtime (JRE 21) was not detected on this system." >&2
  echo "Install Temurin/OpenJDK 21 JRE (e.g. apt install openjdk-21-jre-headless / brew install --cask temurin@21), or set LEGADO_JAVA / JAVA_HOME." >&2
fi

case ":${PATH:-}:" in
  *":$BIN_DIR:"*) ;;
  *)
    echo "Add $BIN_DIR to your PATH to run legado-cli directly:"
    echo "  export PATH=\"$BIN_DIR:\$PATH\""
    ;;
esac
