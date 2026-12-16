#!/bin/sh
# docs/WRITEUP.md -> docs/WRITEUP.pdf (needs pandoc and Google Chrome)
set -e
cd "$(dirname "$0")/../docs"
CHROME="${CHROME:-/Applications/Google Chrome.app/Contents/MacOS/Google Chrome}"
T=$(mktemp -d)
{ echo '<!doctype html><meta charset="utf-8"><title>Compliance Planner: write-up</title><style>'; cat writeup.css; echo '</style>'; pandoc -f gfm -t html WRITEUP.md; } > "$T/w.html"
"$CHROME" --headless --disable-gpu --user-data-dir="$T/profile" --no-pdf-header-footer --print-to-pdf="$PWD/WRITEUP.pdf" "$T/w.html"
