#!/usr/bin/env bash
# Builds and runs the native checks into a temp dir (never touches the installed app).
#   native/tests/run.sh [--no-device]   (--no-device: skip the harness that opens a system-audio tap)
set -euo pipefail
cd "$(dirname "$0")/.."
T=$(mktemp -d)
FW="-framework AppKit -framework AVFoundation -framework CoreAudio -framework ApplicationServices -framework Carbon"
clang -fobjc-arc -fmodules -mmacosx-version-min=13.0 $FW tests/test_callrec.m vmic_forward.m -o "$T/test_callrec"
"$T/test_callrec"
[ "${1:-}" = "--no-device" ] && exit 0
clang -fobjc-arc -fmodules -O2 -mmacosx-version-min=13.0 $FW callrec.m vmic_forward.m -o "$T/callrec"
tests/device_change.sh "$T/callrec" "$T"
