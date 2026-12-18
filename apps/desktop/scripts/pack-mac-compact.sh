#!/bin/bash
set -euo pipefail

if [[ $# != 1 || $1 != *.tar.xz ]]; then
  echo "Usage: $0 output.tar.xz" >&2
  exit 2
fi

build=$(cd "$(dirname "$0")/../build/mac-arm64" && pwd -P)
output=$(cd "$(dirname -- "$1")" && pwd -P)/$(basename -- "$1")
if [[ -e "$output" || -L "$output" || "$output" == "$build/OpenDirector.app/"* ]]; then
  echo "Choose a new output path outside OpenDirector.app" >&2
  exit 1
fi

codesign --verify --deep --strict "$build/OpenDirector.app"
tmp=$(mktemp -d "$(dirname "$output")/.compact.XXXXXX")
trap 'rm -rf "$tmp"' EXIT
COPYFILE_DISABLE=1 /usr/bin/tar -C "$build" -cf - OpenDirector.app |
  xz -T1 --check=crc64 --arm64 --lzma2=dict=64MiB -c > "$tmp/app.tar.xz"

/usr/bin/tar -xf "$tmp/app.tar.xz" -C "$tmp"
codesign --verify --deep --strict "$tmp/OpenDirector.app"
diff -qr --no-dereference "$build/OpenDirector.app" "$tmp/OpenDirector.app"
ln "$tmp/app.tar.xz" "$output"
