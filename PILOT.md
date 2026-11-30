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

## Google Calendar

The bundled Desktop OAuth client uses Nate's Google Cloud project `call-recorder-516321`. It requests only
`https://www.googleapis.com/auth/calendar.readonly`. The project is in **Testing** mode; Nate's two accounts are
already test users, and Nate must add each friend's Google account before that friend connects.

```sh
callrec google connect
callrec google status
callrec meetings
```

Approve Calendar read access in your own browser. The **Meetings** tab shows recent/upcoming meetings, attendees,
video links and recorded status. Choose **Record** to attach a recording to that meeting; ordinary recording also
links nearby events automatically. The recorder never reads Gmail, drafts email or sends email. Project agents
handle follow-ups using the saved notes and transcript. Recording works without Google.

To bring your own client, create a Google Cloud project, enable **Google Calendar API**, configure an External OAuth
audience and test users, add only `calendar.readonly` in Data Access, and create a **Desktop app** client. Download its
JSON and run `callrec google connect --credentials ~/path/to/client.json`. That saved path overrides the bundled
client on future connections. See the [detailed setup steps](README.md#personal-google-cloud-client-for-the-pilot).

If you previously granted Gmail access, revoke the old app in your Google account, run `callrec google disconnect`,
and reconnect. Updating the code alone does not remove old grants; old tokens continue working meanwhile. Read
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

Projects are folders you register; the recorder does not automatically scan arbitrary folders. Initialize one
without a hook script:

```sh
callrec projects init ~/path/to/my-project --name my-project --domain example.com --no-input
callrec file latest my-project
```

This creates and registers a minimal `.callrecorder.json`:

```json
{
  "name": "my-project",
  "notes_dir": "calls",
  "match": {"domains": ["example.com"], "title_keywords": [], "emails": []}
}
```

Each call becomes `calls/YYYY-MM-DD-meeting-title.md` with date, duration, title, attendees and call ID in front
matter, followed by its summary and shareable transcript. `calls/INDEX.md` lists recent calls with a link and gist;
resuming updates the same file. Initialization prints a snippet for `CLAUDE.md`/`AGENTS.md` directing project agents
to read the index before follow-ups. Muted asides, push-to-ask and Live Assist output remain in the personal library.

One unambiguous attendee domain or exact email match can file automatically; title keywords are suggestions.
Use **Assign Project** in the app's Calls tab to assign or reassign a saved call. A reassignment writes into the new
project; previous copies are retained. A project's sync/Git behavior may share its notes, so choose the folder's
audience deliberately and keep private calls out of commits.

Existing command-hook integrations still work; see the [integration reference](README.md#integration-reference).
Use `callrec projects remove ~/path/to/my-project` to stop future automatic filing without deleting existing notes.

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
