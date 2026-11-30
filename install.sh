#!/usr/bin/env bash
# Nate's Call Recorder setup. macOS + Homebrew. Safe to re-run.
#   ./install.sh [--small-model] [--model NAME] [--no-menubar] [--no-selftest]
# Installs whisper-cpp + ffmpeg, migrates an old fractional-ops install (config, calls, models), downloads the Whisper
# model and the Silero VAD model from the official whisper.cpp Hugging Face repos into ~/.cache/call-recorder/models
# (resumable, sha256-checked), builds "Nate's Call Recorder.app", symlinks the callrec command into ~/.local/bin (and onto PATH via ~/.zshrc), writes
# ~/.config/call-recorder/config.json, starts the menu-bar app and runs a 5-second self-test.
set -euo pipefail
cd "$(dirname "$0")"
REPO="$(pwd)"
MODEL="" MENUBAR=1 SELFTEST=1 NAME_ARG=""
while [ $# -gt 0 ]; do
  case "$1" in
    --small-model) MODEL=small.en ;;   # ~3x faster, a little less accurate: for older or busy Macs
    --model) MODEL="$2"; shift ;;
    --name) NAME_ARG="$2"; shift ;;   # your speaker label in transcripts (default: first name of this Mac account)
    --no-menubar) MENUBAR=0 ;;
    --no-selftest) SELFTEST=0 ;;
  esac
  shift
done
# callrec needs Python 3.12+ (the macOS-bundled python3 is 3.9): use a new enough one, else install it with Homebrew.
newpy() { for c in python3.14 python3.13 python3.12 python3; do p=$(command -v "$c" 2>/dev/null) || continue
  "$p" -c 'import sys; sys.exit(sys.version_info < (3, 12))' 2>/dev/null && { echo "$p"; return; }; done; return 1; }
xcode-select -p >/dev/null 2>&1 || { echo "Apple command line tools missing: run 'xcode-select --install', wait for it to finish, then re-run"; exit 1; }
PY="$(newpy)" || {
  command -v brew >/dev/null || { echo "Python 3.12+ is needed and there is no Homebrew: install https://brew.sh then re-run"; exit 1; }
  brew install python@3.13 && PY="$(newpy)" || { echo "could not install Python 3.12+"; exit 1; }
}
MODELS="$HOME/.cache/call-recorder/models"
NAME="Nate's Call Recorder"
SHIM_DIR="$HOME/.local/bin"
SHIM_REAL_DIR="$HOME/.local/share/call-recorder"
CLI() { PYTHONPATH="$REPO" "$PY" -m callrec "$@"; }
step() { printf '\n== %s\n' "$*"; }

step "whisper-cpp + ffmpeg"
for pair in whisper-cli:whisper-cpp ffmpeg:ffmpeg; do
  bin=${pair%%:*} pkg=${pair##*:}
  if ! command -v "$bin" >/dev/null; then
    command -v brew >/dev/null || { echo "$bin missing and no Homebrew: install https://brew.sh then re-run"; exit 1; }
    brew install "$pkg"
  fi
done
echo "ok: $(command -v whisper-cli), $(command -v ffmpeg)"

step "Migrate a legacy recorder install (config, calls and models), if any"
CLI migrate

# Known hashes for the default models; any other model's sha256 comes from its Hugging Face LFS pointer.
known() { case "$1" in
  ggml-large-v3-turbo.bin) echo "1fc70f774d38eb169993ac391eea357ef47c88757ef72ee5943879b7e8e2bc69 1624555275" ;;
  ggml-small.en.bin) echo "c6138d6d58ecc8322097e0f987c32f1be8bb0a18532a3f88f734d1bbf9c41e5d 487614201" ;;
  ggml-silero-v5.1.2.bin) echo "29940d98d42b91fbd05ce489f3ecf7c72f0a42f027e4875919a28fb4c04ea2cf 885098" ;;
esac; }

fetch() {   # fetch <hf repo> <file>: resumable download into $MODELS, verified by size + sha256
  local repo=$1 name=$2 f="$MODELS/$2" sha size ptr
  mkdir -p "$MODELS"
  read -r sha size <<<"$(known "$name")" || true
  if [ -z "${sha:-}" ]; then
    ptr=$(curl -fsSL "https://huggingface.co/$repo/raw/main/$name") || { echo "can't reach Hugging Face for $name"; return 1; }
    sha=$(awk '/^oid sha256:/{sub("sha256:","",$2); print $2}' <<<"$ptr"); size=$(awk '/^size /{print $2}' <<<"$ptr")
  fi
  if [ -f "$f" ] && [ "$(cat "$f.sha256" 2>/dev/null)" = "$sha" ]; then echo "ok: $name (verified earlier)"; return; fi
  if [ ! -f "$f" ]; then
    if [ "$(stat -f %z "$f.part" 2>/dev/null || echo 0)" != "$size" ]; then
      echo "downloading $name ($((size / 1048576)) MB; resumes if interrupted)"
      curl -fL --retry 5 --retry-delay 3 -C - -o "$f.part" "https://huggingface.co/$repo/resolve/main/$name"
    fi
    mv "$f.part" "$f"
  fi
  [ "$(stat -f %z "$f")" = "$size" ] || { echo "$name: wrong size, deleting; re-run to download again"; rm -f "${f:?}"; return 1; }
  [ "$(shasum -a 256 "$f" | cut -d' ' -f1)" = "$sha" ] || { echo "$name: sha256 mismatch, deleting; re-run"; rm -f "${f:?}"; return 1; }
  echo "$sha" > "$f.sha256"
  echo "ok: $name (sha256 verified)"
}

step "Models ($MODELS)"
CUR=$("$PY" -c "import json,os; p=os.environ.get('CALLREC_CONFIG') or os.path.expanduser('~/.config/call-recorder/config.json'); print(json.load(open(p)).get('model','') if os.path.exists(p) else '')")
MODEL=${MODEL:-${CUR:-large-v3-turbo}}
fetch ggerganov/whisper.cpp "ggml-$MODEL.bin"
fetch ggml-org/whisper-vad ggml-silero-v5.1.2.bin
[ "$MODEL" = small.en ] || fetch ggerganov/whisper.cpp ggml-small.en.bin   # live assist's fast per-utterance model

step "$NAME.app"
if pgrep -f "MacOS/callrec record" >/dev/null; then
  echo "A call is being recorded right now: stop it, then re-run ./install.sh (the app is never replaced mid-recording)."
  exit 1
fi
# The app used to be "Call Recorder.app": stop it, drop its login item and delete it.
OLD_APP="${HOME:?}/Applications/Call Recorder.app"
if [ -d "$OLD_APP" ]; then
  launchctl bootout "gui/$(id -u)/com.fractional-ops.callrecorder" 2>/dev/null || true
  pkill -f "$OLD_APP/Contents/MacOS/callrec" 2>/dev/null || true
  rm -f "${HOME:?}/Library/LaunchAgents/com.fractional-ops.callrecorder.plist"
  rm -rf "${OLD_APP:?}"
  echo "removed the old Call Recorder.app and its login item"
fi
# Stop the running menu-bar app before rebuilding it (menubar below starts the new build). Only this HOME's login item
# and this install's app (CALLREC_APP, default ~/Applications), so a test install under another HOME leaves the real one alone.
APP="${CALLREC_APP:-$HOME/Applications/$NAME.app}"
[ -f "$HOME/Library/LaunchAgents/com.fractional-ops.callrecorder.plist" ] && { launchctl bootout "gui/$(id -u)/com.fractional-ops.callrecorder" 2>/dev/null || true; }
pkill -f "$APP/Contents/MacOS/callrec menubar" 2>/dev/null || true
native/signing.sh || echo "note: no local signing certificate; the app will be signed ad hoc"
native/build.sh

step "callrec command ($SHIM_DIR/callrec)"
mkdir -p "$SHIM_DIR" "$SHIM_REAL_DIR"
printf '#!/bin/sh\nPYTHONPATH="%s" exec "%s" -m callrec "$@"\n' "$REPO" "$PY" > "$SHIM_REAL_DIR/callrec"
chmod +x "$SHIM_REAL_DIR/callrec"
ln -sf "$SHIM_REAL_DIR/callrec" "$SHIM_DIR/callrec"
# Put ~/.local/bin on PATH for new terminals (idempotent): zsh -> ~/.zshrc, bash -> ~/.bash_profile.
case "$(basename "${SHELL:-zsh}")" in bash) RC="$HOME/.bash_profile" ;; *) RC="$HOME/.zshrc" ;; esac
if ! grep -qs '\.local/bin' "$RC"; then
  printf '\n# added by Call Recorder install\nexport PATH="$HOME/.local/bin:$PATH"\n' >> "$RC"
  echo "added ~/.local/bin to PATH in $RC: open a NEW Terminal window or tab so 'callrec' works"
else
  case ":$PATH:" in *":$SHIM_DIR:"*) ;; *) echo "open a NEW Terminal window or tab so 'callrec' is on your PATH" ;; esac
fi
CLI config --model "$MODEL" ${NAME_ARG:+--name "$NAME_ARG"}

if [ "$MENUBAR" = 1 ]; then
  step "Menu bar"
  CLI menubar
fi

if [ "$SELFTEST" = 1 ]; then
  step "5-second self-test (speaks a phrase through the speakers)"
  echo "If macOS asks to let $NAME use the microphone or record system audio, click Allow."
  CLI selftest || echo "Self-test failed: fix what it says above, then run: callrec selftest"
fi

cat <<EOF

Done. Record a personal call:
  callrec start personal
  callrec stop

Optional connections:
  callrec google connect                                             # calendar + Gmail context (see README)
  callrec projects add ~/path/to/project                             # file calls to a repo with a .callrecorder.json
EOF
