# Call Recorder pilot

This is a private pilot for Nate's botless macOS call recorder. Read [PRIVACY.md](PRIVACY.md) before your first call:
audio and transcription stay on your Mac, while optional AI features and project integrations can send text elsewhere.

## What you are installing

An Objective-C menu-bar app captures your microphone and system audio as two tracks using macOS audio APIs. System
audio uses a Core Audio process tap, which requires **macOS 14.2 or later**. No meeting bot or virtual microphone is
needed for ordinary recording. Python 3.12+ runs the `callrec` CLI, processing, and integrations; `whisper.cpp`
transcribes locally, and `ffmpeg` handles audio conversion/compression. The app displays a local HTML call library
and prep interface. The Python code runs from your checkout, so keep that folder in place after installation.

Summaries use your own Claude Code CLI/account. Live Assist uses local transcription plus optional cloud requests
to Claude and a decision provider such as OpenAI. The optional **Call Recorder Mic** driver supports push-to-ask;
it is installed separately.

## Get access and install

1. Give Nate your GitHub username, ask for the private pilot repository URL, and accept its invitation. Sign in with
   the invited GitHub account. A “repository not found” error usually means the invitation has not been accepted or
   Git is using a different account; use GitHub's supported HTTPS credential flow or an SSH key.
2. Use a Mac running **macOS 14.2+**, with [Homebrew](https://brew.sh) installed and available as `brew` in Terminal.
   Install Apple's Xcode Command Line Tools if needed:

   ```sh
   xcode-select --install
   ```

   Let that installation finish before continuing. Full Xcode is not required. The installer builds for the Mac it
   runs on and is intended for Apple silicon or Intel; Intel has not yet been verified in the pilot.
3. Allow roughly **2 GB for the default models** (about 2.1 GB total: large-v3-turbo ~1.6 GB, small.en ~0.5 GB,
   plus a small Silero VAD model), with additional space for Homebrew dependencies and recordings. The first install
   needs internet access to download dependencies and models.
4. Clone into a permanent folder and run the installer. Replace the example URL with the private pilot URL Nate gives you:

   ```sh
   mkdir -p ~/git-mirrors
   git clone https://github.com/OWNER/PRIVATE-PILOT-REPO.git ~/git-mirrors/call-recorder
   cd ~/git-mirrors/call-recorder
   ./install.sh
   ```

The installer installs `whisper-cpp` and `ffmpeg` if missing, and Homebrew Python 3.13 if no Python 3.12+ is available.
It downloads and verifies the models, builds `~/Applications/Nate's Call Recorder.app`, writes config under
`~/.config/call-recorder/`, adds the `callrec` command to `~/.local/bin`, and sets the app to start at login.
It finishes with a **five-second self-test that speaks a phrase through your speakers and records it**. Use a quiet
moment outside a real call. If a self-test fails, the installer may still print “Done”; resolve its reported errors
before relying on recording.

The first build creates **Call Recorder Local Signing**, a self-signed certificate and private key in your login
keychain. If macOS asks for your Mac login password to use that key, choose **Always Allow** so the app can retain
its permissions across rebuilds. This is local signing, not an Apple-notarized distribution. If signing is denied,
the installer falls back to ad-hoc signing and permission prompts can recur after updates.

Open a new Terminal tab after installation so the PATH addition takes effect. Useful installer options are
`--name Alex` (your transcript speaker label), `--small-model` (smaller/faster English model), `--no-menubar`
(skip starting/enabling the login item), and `--no-selftest` (skip the installer test; test manually before use).
See [README.md](README.md#install) for the main reference.

## Permissions and your first call

Open **Nate's Call Recorder** from `~/Applications` and use the **Setup** tab or menu-bar **Setup Checklist…**.
In **System Settings > Privacy & Security**, grant:

- **Microphone** for your side of the call.
- **Screen & System Audio Recording > System Audio Recording Only** for the other side. The label may vary by
  macOS release; the recorder captures audio, not a video of your screen.
- **Accessibility**, optionally, for participant names and mute-state markers from the call window.

After granting access, run `callrec selftest` and check that both tracks and transcription pass. `callrec doctor`
reports setup problems. These commands are checks you run on your Mac; a successful install message alone is not
proof that audio permissions are working.

Ask everyone for recording consent before starting: “Heads up, I’m recording this call for my notes, is that okay?”
Wait for agreement. See [recording consent](PRIVACY.md#get-recording-consent).

The menu offers to record when a call app uses the microphone. Automatic recording is off by default. Start from
that prompt/menu, or run `callrec start personal`; stop with the menu or `callrec stop`. Recording normally stops
when the call app releases the microphone. After processing, open the library with `callrec open` or the app's Calls
tab. Your microphone is labeled with your name; remote voices share the system-audio track, so do not expect reliable
separate identification of every remote speaker. Check the first transcript against what was actually said.

## Optional Claude summaries

Install Claude Code separately if you want summaries, then sign in with **your own account** using:

```sh
claude auth login
```

The installer does not install or log in to Claude Code. Summaries are enabled by default when a working Claude CLI
is available. They send the transcript, typed notes, and available calendar and project context to Claude; your
account's usage limits and billing apply. To keep recording/transcription local without summaries, turn off
**Settings > Summarize Calls with Claude** (or set `"summary": false` in config) before recording. See
[summary privacy](PRIVACY.md#optional-summaries-use-your-claude-account).

## Google Calendar: instructions coming

Google connection instructions for the pilot are coming: the Google OAuth client is being replaced. Leave Google
disconnected for now, even if older setup text offers a connection. Recording and transcription work without it,
and you can choose a project manually when filing.

When configured, calendar context supplies meeting titles and attendees to help identify calls. Access is read-only. See
[Google access and revocation](PRIVACY.md#google-access-is-optional-and-read-only) before connecting.

## Live Assist

Live Assist is **off by default**. It provides a floating panel with prepared cards, definitions, and generated
answers. Read [its privacy behavior](PRIVACY.md#live-assist-is-off-by-default) before enabling it: call-derived text
and context can go to Claude and OpenAI or your configured alternative, including while generated answers are in
manual mode.

With Claude Code ready, enable it for an individual recording through the menu or `callrec assist on`; stop it with
`callrec assist off`. Leave **Live Assist by Default** off unless you want it on for every call. Prepare cards/terms
in the app's Prep tab. An optional OpenAI key for the decision provider can be entered privately in your own Terminal
with `callrec keys set openai`; it is stored in `~/.config/call-recorder/keys.env`. Never send the key in feedback.

For push-to-ask only, run `callrec install-mic`. It asks for an administrator password and briefly restarts Mac audio.
Then select **Call Recorder Mic** as the microphone in Meet/Zoom, while leaving the Mac's input set to your real
microphone and your usual speakers/headphones selected. The app must be running or this virtual microphone is silent.
Hold Control-Option-Space to ask; the call hears silence while you hold it. Test this with a consenting partner before
depending on it. Detailed controls and settings are in [docs/LIVE_ASSIST.md](docs/LIVE_ASSIST.md).

## Optional project folders

Projects are integrations you register; the recorder does not automatically scan arbitrary folders or need a
particular business project. A `.callrecorder.json` manifest defines matching and commands. Here is a minimal
example for a project folder named `my-project`:

```json
{
  "name": "my-project",
  "match": {"domains": ["example.com"]},
  "file": ["python3", ".callrecorder/hook.py", "file"]
}
```

Save that as `my-project/.callrecorder.json`, replace `example.com` with the domain you want to match, and create
`my-project/.callrecorder/hook.py` with:

```python
import json
import re
import shutil
import sys
from pathlib import Path

payload = json.load(sys.stdin)
call_id = re.sub(r"[^A-Za-z0-9_-]+", "-", str(payload.get("id") or "call")).strip("-") or "call"
destination = Path("calls") / f"{call_id}.md"
destination.parent.mkdir(parents=True, exist_ok=True)
shutil.copyfile(sys.argv[2], destination)
print(json.dumps({"ref": str(destination)}))
```

The recorder runs this command in the project folder, sends selected metadata on stdin, and appends the shareable
transcript and metadata file paths after `file` in argv. The hook copies the supplied transcript to `calls/<id>.md`
and returns its path; re-filing a resumed call updates the same file. A manifest alone does not create that hook.
Register it, then file a completed call manually:

```sh
callrec projects add ~/path/to/my-project
callrec file latest my-project:example.com
```

With Google connected, one unambiguous match on a non-free-mail attendee domain can file automatically. Without
Google, use the manual target above. An optional `context` command can supply project background to summaries and
Live Assist; arbitrary files are not automatically read as context. Only register trusted projects: hooks execute
as you, and a project's sync/Git behavior can share the resulting call copy. Keep private call files out of commits.
Use `callrec projects remove ~/path/to/my-project` to stop future filing; this does not delete existing copies.
The [integration reference](README.md#integration-reference) documents the other supported commands.

## Update

Stop any recording and let processing finish. From the same checkout you installed:

```sh
git pull && ./install.sh
```

The installer is safe to rerun, keeps your configuration, and refuses to replace the app during recording.
It rebuilds what changed and runs the self-test again. Recheck permissions if macOS prompts. Do not move or delete
the checkout while using the app: the command shim and app configuration point to it.

## Uninstall

There is no single uninstall command. These steps cover the default installation and optional components.
First stop recording, wait for processing to finish, turn Live Assist off, and close the Prep/library windows.
If you started a separate `callrec prep ui` server in Terminal, stop that process too (a foreground one stops with
Control-C; a detached one can be quit in Activity Monitor after checking its command).

1. If connected, run `callrec google disconnect`, then
   [revoke the app's Google access](PRIVACY.md#google-access-is-optional-and-read-only). Deleting config alone does
   not revoke the authorization at Google. If you created an API key solely for the pilot, revoke it in that
   provider account too; removing `keys.env` only removes your local copy.
2. If you installed **Call Recorder Mic**, switch Meet/Zoom back to your real microphone and run:

   ```sh
   callrec install-mic --uninstall
   ```

   This removes `/Library/Audio/Plug-Ins/HAL/CallRecorderMic.driver` and restarts Core Audio, with an administrator
   password prompt and brief audio interruption. Do this before deleting the checkout or CLI.
3. Remove the login item and stop its menu-bar process:

   ```sh
   callrec menubar --off
   ```

   This unloads and deletes `~/Library/LaunchAgents/com.fractional-ops.callrecorder.plist`. Quit any separately opened
   copy of the app from its menu as well. Confirm no recording/processing/assist/prep process remains before removing
   its files. If the CLI is broken, unload that exact plist in Terminal, then remove it in Finder:

   ```sh
   launchctl bootout gui/$(id -u) "$HOME/Library/LaunchAgents/com.fractional-ops.callrecorder.plist"
   ```

   An already-unloaded login item may report that the service was not found.
4. In Finder (**Go > Go to Folder…** reaches hidden folders), move the following items to Trash:

   | Item | Purpose |
   |---|---|
   | `~/Applications/Nate's Call Recorder.app` | Native app |
   | `~/.local/bin/callrec` | Command symlink |
   | `~/.local/share/call-recorder/` | Actual command shim |
   | `~/.config/call-recorder/` | Config, registered project paths, Google token, API keys |
   | `~/.cache/call-recorder/` | Models, download fragments/checksums, diagnostic files, assist socket |
   | `~/Library/Caches/callrec/vmic-build/` | Optional virtual-microphone build output |
   | Your recorder checkout, such as `~/git-mirrors/call-recorder/` | Python code, native source, Git checkout |

   To **delete your call data too**, also remove `~/call-recorder/`, including its generated library, prep cards,
   self-test recordings, and state files. Keep or export it first if you want to retain calls. Empty the Trash when
   ready. Custom `audio_dir`, `CALLREC_DIR`, `CALLREC_CONFIG`, `CALLREC_APP`, or `VMIC_BUILD` paths must be handled at
   their actual locations. Delete any separately downloaded Google client credentials you no longer need.
5. Remove the installer-added lines from `~/.zshrc` (or `~/.bash_profile` if you installed from Bash):

   ```sh
   # added by Call Recorder install
   export PATH="$HOME/.local/bin:$PATH"
   ```

   Keep that PATH entry if other commands in `~/.local/bin` still need it. Do not delete the whole shell config or
   the shared `~/.local/bin` directory. Open a new Terminal tab afterward.
6. Remove the app's saved window/panel preferences with `defaults delete com.fractional-ops.callrecorder` after the
   app has quit (a missing-domain message means there are none). In **Keychain Access > login > My Certificates**,
   find **Call Recorder Local Signing**, expand it, and delete that certificate **and its associated private key**
   if no other recorder checkout still needs it. Remove/disable the app's entries in **Privacy & Security** for
   Microphone, System Audio Recording, and Accessibility. macOS may also have app-specific cache or saved-state
   folders under `~/Library/Caches/com.fractional-ops.callrecorder/` and
   `~/Library/Saved Application State/com.fractional-ops.callrecorder.savedState/`; remove those if present.
7. The installer may have added Homebrew `whisper-cpp`, `ffmpeg`, and `python@3.13`. If you installed them only for
   this pilot and no other tools need them, remove the applicable packages with `brew uninstall <package>`.
   Homebrew, Apple's Command Line Tools, and separately installed Claude Code are shared prerequisites; keep them
   if you use them elsewhere. The recorder does not own your Claude login or other providers' accounts.
8. Remove any sample `.callrecorder.json` and `.callrecorder/hook.py` you added to a project if no longer needed.
   Calls already copied to projects/team hubs, exports, browser downloads, backups, and remote provider records
   need separate deletion; uninstalling does not recall them. For a migrated fractional-ops installation, also
   inspect `~/fractional-ops-calls` and `~/.cache/fractional-ops/models/` (normally symlinks), plus the old
   `~/.config/fractional-ops/calls.json` and its `calls.json.moved` marker; remove only recorder-specific leftovers,
   not the surrounding project data.

## Feedback

Send Nate a short report through the pilot channel or an issue in the private repository: what you tried, expected
and actual behavior, macOS version, call app, and the output of `git rev-parse --short HEAD` from your checkout.
Include the relevant redacted `callrec doctor` result or error message. Note whether you used headphones/speakers,
changed audio devices, enabled summaries/Live Assist, or connected an integration when that matters.

Do not attach recordings, full transcripts, calendar attendees, API keys, OAuth tokens, or whole config/log folders.
Logs and screenshots can contain private call content; inspect and redact any excerpt before sharing it. A short
synthetic reproduction with a consenting partner is more useful than someone else's private conversation.
