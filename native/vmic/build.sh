#!/usr/bin/env bash
# Builds the "Call Recorder Mic" AudioServerPlugIn (docs/LIVE_ASSIST.md, Push-to-ask) into
# $VMIC_BUILD (default ~/Library/Caches/callrec/vmic-build)/CallRecorderMic.driver, ad-hoc signed, universal.
# Building needs no sudo; native/vmic/install.sh copies the result into /Library/Audio/Plug-Ins/HAL.
#   native/vmic/build.sh            prints the path of the built .driver on its last line
set -euo pipefail
cd "$(dirname "$0")"
OUT="${VMIC_BUILD:-$HOME/Library/Caches/callrec/vmic-build}"
DRV="$OUT/CallRecorderMic.driver"
FACTORY=A5E0C3D2-7B41-4E8F-9C6A-2F1D8B3E4C57   # must match FACTORY_UUID in CallRecorderMic.c
PLUGIN_TYPE=443ABAB8-E7B3-491A-B985-BEB9187030DB  # kAudioServerPlugInTypeUUID
xcode-select -p >/dev/null 2>&1 || { echo "Apple command line tools missing: run 'xcode-select --install', then re-run"; exit 1; }
grep -q "$FACTORY" CallRecorderMic.c || { echo "factory UUID mismatch between build.sh and CallRecorderMic.c"; exit 1; }

rm -rf "${DRV:?}.new"
mkdir -p "$DRV.new/Contents/MacOS"
clang -bundle -O2 -Wall -Wextra -Wno-unused-parameter -mmacosx-version-min=11.0 -arch arm64 -arch x86_64 \
  -fvisibility=hidden -framework CoreAudio -framework CoreFoundation \
  CallRecorderMic.c -o "$DRV.new/Contents/MacOS/CallRecorderMic"
cat > "$DRV.new/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleIdentifier</key><string>com.fractional-ops.callrecorder.mic</string>
  <key>CFBundleName</key><string>CallRecorderMic</string>
  <key>CFBundleExecutable</key><string>CallRecorderMic</string>
  <key>CFBundlePackageType</key><string>BNDL</string>
  <key>CFBundleInfoDictionaryVersion</key><string>6.0</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSMinimumSystemVersion</key><string>11.0</string>
  <key>CFPlugInDynamicRegistration</key><false/>
  <key>CFPlugInFactories</key><dict><key>$FACTORY</key><string>CallRecorderMic_Create</string></dict>
  <key>CFPlugInTypes</key><dict><key>$PLUGIN_TYPE</key><array><string>$FACTORY</string></array></dict>
</dict></plist>
PLIST
codesign --force --sign - "$DRV.new" >/dev/null 2>&1
rm -rf "${DRV:?}"
mv "$DRV.new" "$DRV"
echo "$DRV"
