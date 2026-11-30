#!/usr/bin/env bash
# Builds Nate's Call Recorder into ~/Applications/Nate's Call Recorder.app (signed with the local "Call Recorder Local Signing" certificate, see signing.sh). Safe to re-run: it rebuilds only
# when native sources, icons, the SpeexDSP license or this script change, because every rebuild makes macOS ask for Microphone / System Audio
# (and Accessibility) again. The bundle id stays com.fractional-ops.callrecorder so existing permissions carry over.
#   native/build.sh [--force]  (CALLREC_APP overrides the output; CALLREC_SIGN_ID=- builds ad hoc without keychain access)
set -euo pipefail
cd "$(dirname "$0")"
NAME="Nate's Call Recorder"
APP="${CALLREC_APP:-$HOME/Applications/$NAME.app}"
BIN="$APP/Contents/MacOS/callrec"
HASH=$(cat callrec.m app_window.h vmic_forward.m vmic_forward.h vmic/vmic_dsp.h mic_aec.c mic_aec.h speexdsp/*.c speexdsp/*.h speexdsp/COPYING build.sh icon/AppIcon.icns icon/menubar-template.png icon/menubar-template@2x.png | shasum -a 256 | cut -c1-16)

if [ "${1:-}" != "--force" ] && [ -x "$BIN" ] && [ "$(cat "$APP/Contents/Resources/build-hash" 2>/dev/null)" = "$HASH" ]; then
  echo "$NAME.app is up to date"; exit 0
fi
xcode-select -p >/dev/null 2>&1 || { echo "Apple command line tools missing: run 'xcode-select --install', then re-run"; exit 1; }

mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
SPEEX="speexdsp/mdf.c speexdsp/preprocess.c speexdsp/fftwrap.c speexdsp/smallft.c speexdsp/filterbank.c"  # mic echo canceller (vendored, BSD)
clang -fobjc-arc -fmodules -O2 -mmacosx-version-min=14.2 -framework AppKit -framework WebKit -framework AVFoundation -framework CoreAudio -framework ApplicationServices -framework Carbon \
  -DHAVE_CONFIG_H -Wno-ambiguous-macro -Ispeexdsp callrec.m vmic_forward.m mic_aec.c $SPEEX -o "$BIN.new"
mv "$BIN.new" "$BIN"
cp icon/AppIcon.icns icon/menubar-template.png icon/menubar-template@2x.png speexdsp/COPYING "$APP/Contents/Resources/"
cat > "$APP/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleIdentifier</key><string>com.fractional-ops.callrecorder</string>
  <key>CFBundleName</key><string>$NAME</string>
  <key>CFBundleDisplayName</key><string>$NAME</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundleExecutable</key><string>callrec</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>2.0</string>
  <key>NSHumanReadableCopyright</key><string>Nathan Goldberg</string>
  <key>CFBundleVersion</key><string>$HASH</string>
  <key>LSMinimumSystemVersion</key><string>14.2</string>
  <key>LSUIElement</key><true/>
  <key>CFBundleURLTypes</key><array><dict>
    <key>CFBundleURLName</key><string>Call Recorder</string>
    <key>CFBundleURLSchemes</key><array><string>callrec</string></array>
  </dict></array>
  <key>NSAppTransportSecurity</key><dict>
    <key>NSAllowsLocalNetworking</key><true/>
  </dict>
  <key>NSMicrophoneUsageDescription</key><string>Records your side of the call.</string>
  <key>NSAudioCaptureUsageDescription</key><string>Records the other side of the call from your Mac's audio output.</string>
</dict></plist>
EOF
echo "$HASH" > "$APP/Contents/Resources/build-hash"
# Sign with the stable local identity so TCC grants survive rebuilds; ad hoc (new cdhash every build) only as a fallback.
SIGN_ID="${CALLREC_SIGN_ID:-Call Recorder Local Signing}"
sign_all() {   # sign_all <identity>: the binary, then the bundle
  codesign --force --sign "$1" --identifier com.fractional-ops.callrecorder "$BIN" >/dev/null 2>&1 \
    && codesign --force --sign "$1" --identifier com.fractional-ops.callrecorder "$APP" >/dev/null 2>&1
}
WARN="WARNING: could not sign with \"$SIGN_ID\" (missing, or the keychain prompt was denied): signed ad hoc instead, so macOS will ask for Microphone / System Audio / Accessibility again after this build. Re-run install.sh and enter your Mac login password + \"Always Allow\" if you want it to stick."
if [ "$SIGN_ID" = "-" ]; then
  sign_all -
else
  ./signing.sh >/dev/null 2>&1 || true
  if security find-certificate -c "$SIGN_ID" >/dev/null 2>&1; then
    sign_all "$SIGN_ID" || { echo "$WARN" >&2; sign_all - || echo "WARNING: ad-hoc signing failed too; the app is unsigned" >&2; }
  else
    echo "$WARN" >&2
    sign_all - || echo "WARNING: ad-hoc signing failed too; the app is unsigned" >&2
  fi
fi
touch "$APP"   # so Finder and the Dock pick up the new icon
echo "built $APP"
