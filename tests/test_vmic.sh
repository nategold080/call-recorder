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

# install-mic never needs a terminal: no sudo, admin rights via the macOS password dialog (osascript), paths quoted.
INST="$REPO/native/vmic/install.sh"
! grep -v '^#' "$INST" | grep -qw sudo || { echo "FAIL install.sh still calls sudo"; exit 1; }
grep -q 'with administrator privileges' "$INST" || { echo "FAIL install.sh has no osascript admin prompt"; exit 1; }
D=$(CALLREC_VMIC_DRYRUN=1 VMIC_BUILD="$OUT" bash "$INST" </dev/null | grep '^ADMIN:')
case "$D" in *"cp -R "*"CallRecorderMic.driver /Library/Audio/Plug-Ins/HAL/CallRecorderMic.driver"*"killall coreaudiod"*) ;; *) echo "FAIL install admin command: $D"; exit 1;; esac
U=$(CALLREC_VMIC_DRYRUN=1 bash "$INST" --uninstall </dev/null | grep '^ADMIN:')
case "$U" in *"rm -rf /Library/Audio/Plug-Ins/HAL/CallRecorderMic.driver"*) ;; *) echo "FAIL uninstall admin command: $U"; exit 1;; esac
echo "PASS install-mic uses the GUI admin prompt (dry run), install and --uninstall"
