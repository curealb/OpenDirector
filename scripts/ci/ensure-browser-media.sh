#!/usr/bin/env bash
set -euo pipefail

build=ffmpeg-n8.1.4-18-g22b33bc196-linux64-gpl-8.1
release=autobuild-2026-12-11-12-45
digest=9077fa82c2d54c6322c0d094ae4a174efd423e87acebe8653fe5e8de989f0911
media_dir="$RUNNER_TEMP/opendirector-browser-media"
mkdir -p "$media_dir"
archive=$(mktemp "$RUNNER_TEMP/opendirector-ffmpeg.XXXXXX")
trap 'rm -f -- "$archive"' EXIT

curl --fail --silent --show-error --location --retry 1 --retry-max-time 90 \
  --connect-timeout 10 --max-time 90 \
  "https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/download/$release/$build.tar.xz" \
  --output "$archive"
printf '%s  %s\n' "$digest" "$archive" | sha256sum --check
tar --extract --xz --file "$archive" --directory "$media_dir" --strip-components=2 \
  "$build/bin/ffmpeg" "$build/bin/ffprobe"

"$media_dir/ffmpeg" -version
"$media_dir/ffprobe" -version
"$media_dir/ffmpeg" -hide_banner -encoders 2>&1 | grep 'libx264 '
printf '%s\n' "$media_dir" >> "$GITHUB_PATH"
