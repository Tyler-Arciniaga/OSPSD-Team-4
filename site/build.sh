#!/bin/sh
# Builds the Focus Day landing page (#181) into the folder given as $1.
# The demo GIF is copied from product/docs/img/ so the repository keeps one
# copy. Run from anywhere; CI publishes the result to GitHub Pages
# (.github/workflows/pages.yml).
#
#   sh site/build.sh _site && python3 -m http.server -d _site

set -eu

if [ "$#" -ne 1 ] || [ -z "$1" ]; then
  echo "usage: sh site/build.sh OUTPUT_DIR" >&2
  exit 2
fi

site_dir=$(cd "$(dirname "$0")" && pwd)
repo_root=$(dirname "$site_dir")
out=$1

mkdir -p "$out/img"
cp "$site_dir/index.html" "$site_dir/style.css" "$out/"
cp "$repo_root/product/docs/img/focus-day-demo.gif" "$out/img/"
