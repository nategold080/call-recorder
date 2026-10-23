#!/bin/bash
# Regenerates AppIcon.icns, menubar-template.png (+@2x) from icon.svg. Needs rsvg-convert (brew install librsvg).
set -euo pipefail
D="$(cd "$(dirname "$0")" && pwd)"
W="${ICON_WORK:-$(mktemp -d)}"; S="$W/AppIcon.iconset"; mkdir -p "$S"
for p in 16 32 128 256 512; do
  rsvg-convert -w $p -h $p "$D/icon.svg" -o "$S/icon_${p}x${p}.png"
  rsvg-convert -w $((p*2)) -h $((p*2)) "$D/icon.svg" -o "$S/icon_${p}x${p}@2x.png"
done
rsvg-convert -w 64 -h 64 "$D/icon.svg" -o "$W/icon_64.png"
iconutil -c icns "$S" -o "$D/AppIcon.icns"
# Menu-bar template glyph (black on transparent): mic only, 18pt
cat > "$W/glyph.svg" <<'G'
<svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 18 18"><g fill="none" stroke="#000" stroke-linecap="round" stroke-width="1.5"><rect x="6.25" y="1.25" width="5.5" height="9.5" rx="2.75" fill="#000" stroke="none"/><path d="M3.75 8.5a5.25 5.25 0 0 0 10.5 0"/><path d="M9 13.75V16.25"/><path d="M6.5 16.25h5"/></g></svg>
G
rsvg-convert -w 18 -h 18 "$W/glyph.svg" -o "$D/menubar-template.png"
rsvg-convert -w 36 -h 36 "$W/glyph.svg" -o "$D/menubar-template@2x.png"
echo "done (work dir: $W)"
