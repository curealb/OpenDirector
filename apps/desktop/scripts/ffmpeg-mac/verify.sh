#!/bin/bash
set -euo pipefail
bin=${1:?expected runtime/bin}
for tool in ffmpeg ffprobe; do
  test -s "$bin/LICENSE.$tool.txt"
done
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export PATH=/usr/bin:/bin
cd "$tmp"
filters=$("$bin/ffmpeg" -hide_banner -filters)
for filter in coreimage coreimagesrc subtitles drawtext libvmaf zscale; do
  grep -qw "$filter" <<<"$filters" || { echo "Missing filter $filter" >&2; exit 1; }
done
for fmt in yuv420p yuv420p10le yuv420p12le; do
  "$bin/ffmpeg" -v error -f lavfi -i testsrc2=size=128x96:rate=4 -frames:v 4 -pix_fmt "$fmt" \
    -c:v libx265 -preset ultrafast -x265-params pools=none:log-level=error "$fmt.mp4"
  actual=$("$bin/ffprobe" -v error -select_streams v:0 -show_entries stream=pix_fmt -of csv=p=0 "$fmt.mp4")
  [[ "$actual" == "$fmt" ]] || { echo "Expected $fmt, got $actual" >&2; exit 1; }
  "$bin/ffmpeg" -v error -xerror -i "$fmt.mp4" -f null -
done
"$bin/ffmpeg" -v error -f lavfi -i testsrc2=size=320x180:rate=24 -f lavfi -i sine=frequency=440 \
  -t 2 -c:v libx264 -c:a aac clip.mp4
[[ $("$bin/ffprobe" -v error -show_entries stream=codec_name -of csv=p=0 clip.mp4) == $'h264\naac' ]]
"$bin/ffmpeg" -v error -xerror -i clip.mp4 -c:a libmp3lame clip.mp3
"$bin/ffmpeg" -v error -xerror -i clip.mp4 -f null -
"$bin/ffmpeg" -v error -xerror -i clip.mp3 -f null -
