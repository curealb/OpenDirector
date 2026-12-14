#!/bin/bash
set -euo pipefail
[[ $(uname -sm) == 'Darwin arm64' && $# == 1 ]] || exit 2
base=https://ffmpeg.martin-riedl.de/download/macos/arm64/1795207104_9.1
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir "$1"
for tool in ffmpeg ffprobe; do
  curl -fsSL --retry 3 --connect-timeout 15 "$base/$tool.zip" -o "$work/$tool.zip"
done
(cd "$work" && shasum -a 256 -c -) <<'HASHES'
1f66e9a690a7f1c9e60b012379f8869c11818d1797f45b21dbb2f2564ba61ae1  ffmpeg.zip
6ef2df5f575042923a28537ab37adf936f28bf3e7b85de23a1447ed447ec1dbd  ffprobe.zip
HASHES
for tool in ffmpeg ffprobe; do
  unzip -q "$work/$tool.zip" "$tool" -d "$1"
  codesign --verify --strict -R='anchor apple generic and certificate leaf[subject.OU] = "KU3N25YGLU"' "$1/$tool"
done
