#!/usr/bin/env bash
# Installs (or with --uninstall removes) the "Call Recorder Mic" virtual microphone for push-to-ask.
# Run by you, not by agents. Admin rights come from the macOS password dialog (osascript "with administrator
# privileges"), not sudo, so it works without a terminal: from a shell, Claude Code's `!`, or the menu item.
# `callrec install-mic [--uninstall]` runs this script. CALLREC_VMIC_DRYRUN=1 prints the admin command instead.
#   native/vmic/install.sh [--uninstall]
set -euo pipefail
cd "$(dirname "$0")"
DEST=/Library/Audio/Plug-Ins/HAL/CallRecorderMic.driver


# Run one shell command as root through the standard macOS admin password dialog.
admin() {
  if [ -n "${CALLREC_VMIC_DRYRUN:-}" ]; then printf 'ADMIN: %s\n' "$1"; return 0; fi
  /usr/bin/osascript - "$1" <<'OSA'
on run argv
  do shell script (item 1 of argv) with administrator privileges
end run
OSA
}
q() { printf '%q' "$1"; }

if [ "${1:-}" = "--uninstall" ]; then
  if [ -d "$DEST" ] || [ -n "${CALLREC_VMIC_DRYRUN:-}" ]; then
    echo "Removing $DEST (macOS will ask for your password)"
    admin "rm -rf $(q "$DEST") && (killall coreaudiod || true)"
    echo "Call Recorder Mic removed. Switch Meet / Zoom back to your normal microphone."
  else
    echo "Call Recorder Mic is not installed."
  fi
  exit 0
fi
[ $# -eq 0 ] || { echo "usage: install.sh [--uninstall]"; exit 2; }

DRV=$(./build.sh | tail -n 1)
echo "Installing $DRV to /Library/Audio/Plug-Ins/HAL (macOS will ask for your password)"
echo "Core Audio restarts afterwards: sound drops out for a second."
admin "mkdir -p /Library/Audio/Plug-Ins/HAL && rm -rf $(q "$DEST") && cp -R $(q "$DRV") $(q "$DEST") && chown -R root:wheel $(q "$DEST") && (killall coreaudiod || true)"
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
