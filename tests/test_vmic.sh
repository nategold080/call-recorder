#!/usr/bin/env bash
# Push-to-ask virtual mic tests (docs/LIVE_ASSIST.md). Builds the driver (no install, no sudo), compiles
# tests/test_vmic.c against the forwarder, and runs it with the built driver binary.
#   tests/test_vmic.sh
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
OUT="${VMIC_BUILD:-${TMPDIR:-/tmp}/callrec-vmic-test}"
mkdir -p "$OUT"
DRV=$(VMIC_BUILD="$OUT" "$REPO/native/vmic/build.sh" | tail -n 1)
clang -fobjc-arc -fmodules -O2 -Wall -Wno-unused-parameter -mmacosx-version-min=13.0 \
  -framework CoreAudio -framework Foundation \
  "$REPO/tests/test_vmic.c" "$REPO/native/vmic_forward.m" -o "$OUT/test_vmic"
"$OUT/test_vmic" "$DRV/Contents/MacOS/CallRecorderMic"
