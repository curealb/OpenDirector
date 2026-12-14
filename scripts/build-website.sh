#!/usr/bin/env bash
set -euo pipefail

output=${1:?Usage: bash scripts/build-website.sh OUTPUT_DIRECTORY}
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)

node --check "$root/website/site.mjs"
node --check "$root/website/ambient.mjs"
node --check "$root/website/language.mjs"
mkdir -p "$output"
node "$root/website/build.mjs" "$output"
cp "$root"/website/{site.css,showcase.css,ambient.mjs,site.mjs,language.mjs,messages.mjs,logo.png,google1f24642ba4569e92.html} "$output/"
cp "$root/docs/guides/assets/dota2-short-film-canvas.jpg" "$output/canvas.jpg"
cp "$root/docs/guides/assets/opendirector-creative-agent-poster.jpg" "$output/poster.jpg"
cp "$root/docs/guides/assets/dsh-plugin-install.jpg" "$output/dsh-install.jpg"
cp "$root/docs/guides/assets/opendirector-wechat-group-3.png" "$output/community-wechat.png"
cp "$root/docs/guides/assets/star-opendirector.gif" "$output/star.gif"
cp "$root/docs/guides/assets/star-opendirector.png" "$output/star.png"
mkdir -p "$output/film" "$output/motion" "$output/promo"
cp "$root"/website/film/*.jpg "$output/film/"
cp "$root/website/film/office-preview.mp4" "$output/film/"
cp "$root/docs/guides/assets/dota2-short-film.mp4" "$output/film/we-can-still-win.mp4"
cp "$root/website/motion/poster.jpg" "$output/motion/poster.jpg"
cp "$root/website/promo/poster.jpg" "$output/promo/poster.jpg"
download_dir=$(mktemp -d "$output/.download.XXXXXX")
trap 'rm -rf "$download_dir"' EXIT
curl --fail --location --silent --show-error --retry 3 --max-time 90 \
  'https://github.com/user-attachments/assets/ba7e2e00-6fd0-4af9-ba8a-e1fbc6dfa11d?download=1' \
  --output "$download_dir/motion-studio-demo.mp4"
curl --fail --location --silent --show-error --retry 3 --max-time 90 \
  'https://github.com/user-attachments/assets/2a22030b-fb9b-4043-95cc-1ba88c377fb0?download=1' \
  --output "$download_dir/promo.mp4"
(cd "$download_dir" && printf '%s  %s\n%s  %s\n' \
  '48ed3653ac4929af55716787f106f6295f489b6c1ef533c46d610f68981fe8cc' 'motion-studio-demo.mp4' \
  'd1cf3f07514edc809ab7695597edea0878d6ab07481192c3559105f8384170c2' 'promo.mp4' \
  | shasum -a 256 --check)
mv "$download_dir/motion-studio-demo.mp4" "$output/motion/"
mv "$download_dir/promo.mp4" "$output/promo/"
