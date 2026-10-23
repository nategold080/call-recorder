#!/usr/bin/env bash
# Installs (or with --uninstall removes) the "Call Recorder Mic" virtual microphone for push-to-ask.
# Run by you, not by agents: it uses sudo. `callrec install-mic [--uninstall]` runs this script.
#   native/vmic/install.sh [--uninstall]
set -euo pipefail
cd "$(dirname "$0")"
DEST=/Library/Audio/Plug-Ins/HAL/CallRecorderMic.driver

if [ "${1:-}" = "--uninstall" ]; then
  if [ -d "$DEST" ]; then
    echo "Removing $DEST (sudo will ask for your password)"
    sudo rm -rf "$DEST"
    sudo killall coreaudiod || true
    echo "Call Recorder Mic removed. Switch Meet / Zoom back to your normal microphone."
  else
    echo "Call Recorder Mic is not installed."
  fi
  exit 0
fi
[ $# -eq 0 ] || { echo "usage: install.sh [--uninstall]"; exit 2; }

DRV=$(./build.sh | tail -n 1)
echo "Installing $DRV to /Library/Audio/Plug-Ins/HAL (sudo will ask for your password)"
sudo mkdir -p /Library/Audio/Plug-Ins/HAL
sudo rm -rf "$DEST"
sudo cp -R "$DRV" "$DEST"
sudo chown -R root:wheel "$DEST"
echo "Restarting Core Audio (sound drops out for a second)"
sudo killall coreaudiod || true
cat <<'MSG'

Call Recorder Mic is installed. One-time setup:
  Google Meet: click the three dots > Settings > Audio > Microphone > choose "Call Recorder Mic".
  Zoom:        Settings > Audio > Microphone > choose "Call Recorder Mic".
Keep your normal speakers or headphones as the speaker. Leave the Mac's own input set to your real
microphone; the Call Recorder app forwards it into Call Recorder Mic while it runs.
Hold Control-Option-Space to ask the assistant: the call hears silence while you hold it.
If the Call Recorder app is not running, Call Recorder Mic is silent.
To remove it later: callrec install-mic --uninstall
MSG
