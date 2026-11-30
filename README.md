# Nate's Call Recorder

Public site: [nategold080.github.io/call-recorder](https://nategold080.github.io/call-recorder/).

A botless call recorder for macOS. It records your microphone and the call audio (system output) as two separate
tracks on your Mac, so nothing joins the call. Afterwards it transcribes them locally with Whisper, labels who said
what (you, and everyone else on the call), optionally summarises the call with Claude Sonnet through your own
Claude Code CLI, and adds it to a local call library.

It lives in the menu bar: it offers to record when a call app starts using the mic, stops as soon as the call ends,
and lets you resume a dropped call into the same record. Use it on its own for personal calls, or optionally register
projects as **integrations** to file matching calls into them automatically.

## Install

New pilot users: start with [PILOT.md](PILOT.md) for repository access, setup, updates, and complete uninstall steps.
Read [PRIVACY.md](PRIVACY.md) for data flows, deletion, and recording consent. Follow the
[pilot's Calendar setup](PILOT.md#google-calendar) to connect the bundled client or bring your own.

Install from this repository on your own Mac. You need **macOS 14.2+** (for system audio),
[Homebrew](https://brew.sh), and the Xcode command line tools (`xcode-select --install` if they are missing).
Python 3.12+ is installed with Homebrew if needed (the macOS-bundled python3 is too old). Claude Code, installed and
logged in, is used for optional summaries and Live Assist.

```sh
git clone https://github.com/nategold080/call-recorder ~/git-mirrors/call-recorder
cd ~/git-mirrors/call-recorder
./install.sh  # options: --name Alex, --small-model, --no-menubar, --no-selftest
```

`install.sh` installs `whisper-cpp` and `ffmpeg`, downloads the Whisper and Silero VAD models into
`~/.cache/call-recorder/models` (resumable and SHA-256 checked), builds `~/Applications/Nate's Call Recorder.app`,
puts `callrec` in `~/.local/bin`, starts the menu-bar app at login and runs a 5-second self-test. The default models
take about 2.1 GB (large-v3-turbo 1.6 GB and small.en 0.5 GB); `--small-model` uses the smaller model on a slow Mac.
The installer is safe to re-run and never replaces the app while a call is recording. Open a new Terminal tab after
installation so `callrec` is on your PATH.

Open **Nate's Call Recorder** from Finder or Launchpad for the **Calls**, **Meetings**, **Prep**, and **Setup** window. The menu's
**Open Call Library**, **Recent Calls**, **View Transcript**, **Prep Cards & Terms…** and **Setup Checklist…** use this same
app window, and `callrec open [call]` shows the call there too (`--browser` opens it in a web browser instead).
Closing it hides the Dock icon and leaves the recorder running in the menu bar; reopening the app brings it back.
The login item starts quietly in the menu bar. External websites and Google sign-in still open in your browser.

The first build creates a local self-signed code-signing certificate ("Call Recorder Local Signing") in your login
keychain. If prompted for your **Mac login password**, enter it and click **Always Allow**: using the same certificate
keeps macOS permissions across updates. If denied, the build uses ad-hoc signing and macOS may ask again after updates.

## Set up and record

1. Open the app's **Setup** tab (or **Setup Checklist…** from the menu bar). It shows status and fixes for permissions, models, Claude Code, and
   the self-test, as well as optional Google, Call Recorder Mic, OpenAI key, and project integration setup. It also
   opens on first launch and when a required item is missing. `callrec doctor` shows the same list in Terminal
   (`--json` for scripts).
2. Allow **Microphone** and **System Audio Recording** when prompted by the installer self-test. Add Nate's Call
   Recorder to **Accessibility** if you want mute markers and participant names. See [Permissions](#permissions).
   After granting access, run `callrec selftest` again and check that the mic, system audio and transcript pass.
3. Start recording from the menu bar prompt or menu, or use `callrec start`; stop from the menu or with
   `callrec stop`. When processing finishes, browse the library from the app or with `callrec open` / `callrec library`.
   Calls stay in your personal library unless you file them to an integration.
4. Optionally [connect Google Calendar](#google-calendar-optional) to link recordings to meetings, set up
   [Live Assist](#live-assist-optional), or add a [notes project](#projects). For push-to-ask, run
   `callrec install-mic` (a macOS password dialog; sound blips for a second), then choose **Call Recorder Mic** in
   Meet or Zoom. To check Live Assist, add a prep card, start a test call with a second device, enable Live Assist,
   ask the card question and check that the card appears; then check the transcript in the library.

## Permissions

System Settings > Privacy & Security:

- **Microphone**: allow Nate's Call Recorder (your side of the call).
- **Screen & System Audio Recording**: allow it under **System Audio Recording Only** (the other side).
- **Accessibility** (optional): lets it read the call app's mute button (lines you said while muted are marked
  `(muted)`) and the participant names shown in the call window. The app is signed with a stable local certificate,
  so this grant survives rebuilds. If you are coming from an older ad-hoc-signed build, re-add the app here one last time.

`callrec selftest` checks the microphone, system audio and Accessibility, and says what to fix.

## Google Calendar (optional)

Google is Calendar-only. The **Meetings** tab lists recent and upcoming meetings from your primary calendar:
title, time, attendees, video link and whether a call has been recorded. Choose **Record** to attach the recording
to that meeting. Normal recording also links the most likely event already in progress, starting within 15 minutes,
or ended within 10 minutes. The meeting title appears in the call library even when the call stays personal.
All-day, cancelled and declined events are skipped. Calendar data refreshes when you open or refresh Meetings.

```bash
callrec google connect           # bundled client; any Google account can connect
callrec google connect --credentials ~/path/to/client.json # optional: use your own Desktop client
callrec meetings                 # past and next 7 days
callrec meetings --days 14 --json # same data for scripts
callrec start --event EVENT_ID    # choose a meeting explicitly
```

The only requested scope is `https://www.googleapis.com/auth/calendar.readonly`. The recorder never reads Gmail,
drafts email or sends email. Meeting titles and attendees help identify calls and match projects; project agents
use the saved notes and transcript for follow-ups. Recording and project notes also work without Google.

The bundled Desktop OAuth client belongs to Nate's project `call-recorder-516321`. It is published (unverified, up
to 100 users), so any Google account can connect, or you can supply a personal client below. Real browser login is still required on each Mac. Google shows a **"Google hasn't verified this app"** screen the first time. That is expected for this pilot: choose **Advanced**, then **Go to Nate's Call Recorder**, and approve Calendar read access.

### Personal Google Cloud client for the pilot

1. Create a Google Cloud project and enable **Google Calendar API**.
2. Configure Google Auth Platform branding and audience. For personal accounts, choose **External**, keep it in
   testing and add yourself (and anyone else using your client) as test users. In Data Access, add only
   `https://www.googleapis.com/auth/calendar.readonly`.
3. Under Clients, create an OAuth client with application type **Desktop app** and download its JSON file.
4. Run `callrec google connect --credentials ~/path/to/client.json` and approve Calendar read access in your browser.
   The saved `google_credentials` path is used for future connections, independently of the bundled client.

See Google's [Calendar setup guide](https://developers.google.com/workspace/calendar/api/quickstart/python) and
[OAuth consent guide](https://developers.google.com/workspace/guides/configure-oauth-consent). These Cloud Console
steps must be done by the project owner when bringing a personal client. `callrec/google_client.json` supplies
the pilot client when `google_credentials` is unset; an explicit `--credentials` path always takes priority.

The refresh token stays in `~/.config/call-recorder/google_token.json` (mode 600). `callrec google status` shows the
connection and granted scopes; `callrec google disconnect` removes the local token. Old tokens with extra scopes
continue working, but a code update does not remove an old Google grant: revoke the recorder's old access in your
[Google account connections](https://myaccount.google.com/connections), disconnect, then reconnect with the Calendar-only
client to drop the former Gmail grant.

## How a call goes

- **Start**: when a call app (Zoom, Meet in a browser, FaceTime, Teams, Slack, ...) starts using the mic, a corner
  card offers to record (or it records automatically, if you turn that on). You can also start from the menu or with
  `callrec start`.
- **Who it was with**: at the start it looks up the calendar event, then asks each integration whether it knows the
  attendees (or the participant names seen in the call window). One clear match files the call there with no
  questions. Otherwise, after the call a card asks who it was with, offering the matched candidates first. A call
  that matches nothing stays **personal** in the local library, without being filed to an integration.
- **Stop**: recording stops as soon as the call app releases the mic (about 1 s debounce, so a device switch doesn't
  end it). You get "Call ended. Recording stopped." and, if needed, the who-was-it-with card. Then it transcribes,
  summarises and files in the background; the menu bar shows progress and a View Transcript card when done.
- **Resume**: if a new call starts within 15 minutes of the last recording and looks like the same call (same
  calendar event or Meet link, otherwise the same app), the card offers **Resume [call]** or **New Recording**.
  Resuming adds a new audio segment to the same call folder; the transcript is rebuilt as one record with correct
  timestamps and a "— reconnected after 2 min —" line, and the integration's record is updated, not duplicated.
  Also: menu > Resume Last Call (shown for 15 minutes after a stop), or `callrec resume [id]`.

The **Calls** tab lets you search transcript text with highlighted matches, filter by company or project, and move
between calls with `j`/`k`. **Copy summary** copies the selected call's summary; a filed call can also open its project
record. Calls, Meetings, Prep and Setup stay in the app window.

Summaries use short labelled bullets for the gist, participants, needs, responses, concerns, decisions, figures and
agreed next steps. Long recordings are processed in consecutive sections before the final summary. If a section
fails, or a numeric claim remains unsupported after correction, the summary is skipped and the transcript stays
available. Recording timestamps, speaker labels and background context do not count as evidence for quantities.
Project agents can use the existing `file` hook's summary, shareable transcript and metadata for their own follow-ups.

## Projects

Give a project's agents access to calls with a manifest and a notes folder; no hook script is needed:

```bash
callrec projects init ~/path/to/my-project --name my-project --notes-dir calls --domain example.com --no-input
callrec file latest my-project
```

`projects init [path]` also works interactively. Optional repeatable flags are `--domain`, `--email` and
`--title-keyword`; omit them to assign calls manually. It creates and registers `.callrecorder.json`:

```json
{
  "name": "my-project",
  "notes_dir": "calls",
  "match": {"domains": ["example.com"], "title_keywords": ["Roadmap"], "emails": ["friend@gmail.com"]}
}
```

Each filed call gets `calls/YYYY-MM-DD-meeting-title.md` with front matter (date, duration, meeting title, attendees,
call ID), its summary and the full shareable transcript. Muted asides, push-to-ask, Live Assist output and the typed
notes section stay in the personal library. `calls/INDEX.md` lists calls newest first, each with a link and a one-line
gist. Resuming updates the same file and index entry; separate calls with the same title get distinct filenames.
`notes_dir` must stay inside the project. Choose a folder whose collaborators may read the calls.

In the app's **Calls** tab, select a saved call and use **Assign Project** to assign or reassign it. The CLI equivalent
is `callrec file <id|latest> <project>`. Reassigning writes a copy in the new project and directs future updates there;
the previous project's copy is retained. `callrec file latest personal` stops future project filing without deleting
an existing project copy.

Initialization prints this ready-to-paste snippet for the project's `CLAUDE.md` or `AGENTS.md`:

> Call notes live in calls/; read calls/INDEX.md for recent calls before follow-ups. Use each call's summary and
> transcript as context. The recorder never drafts or sends email; follow-ups are this project's agents' job.

One clear attendee email/domain match can file automatically. Title keywords and participant names are suggestions
for manual selection. If several projects match, choose one. Use `callrec projects list [--json]` to list registered
projects or `callrec projects remove <name|path>` to unregister one without deleting its notes.

## Integrations

A project opts in by putting a `.callrecorder.json` at its root; register it with `callrec projects add <path>`
(`projects list`, `projects remove <path>`). Integrations are optional: without one, calls remain in your personal
library.

Existing command-hook integrations continue working. Use the built-in [notes project](#projects) for a folder of
Markdown; use hooks when a project needs its own storage or workflow. A manifest's `file` command takes precedence
over `notes_dir`.

### Integration reference

Matching uses any of: attendee email `domains`, exact `emails`, `title_keywords` in the calendar event title, or a `lookup` command.
A call is filed without asking only on an exact attendee email or a non-free-mail attendee domain (gmail.com and the
like match only by exact address). A match on a name (an attendee's display name or a name seen in the call window)
is only offered in the company picker.
Every command runs in the project folder with JSON on stdin:

| command | stdin | stdout |
|---|---|---|
| `lookup` | `{"emails", "names", "title", "query"}` | JSON list `[{"key", "label", "project"?}]`, best first; `[]` = no match. For `query` (text you typed) it resolves domains, emails or names; for emails/names it returns only what it already knows. |
| `suggest` | `{}` | JSON list `[{"key", "label"}]`, recent first, for the picker |
| `context` | `{"key", "label", "emails", "names", "title"}` | plain text added to the summary prompt (capped at 2000 chars) |
| `file` | payload (a fixed whitelist): `id`, `key`, `label`, `project`, `started`, `date`, `duration`, `participants`, `attendees` (`[{"name", "email"}]`), `recorded_by`, `me`, `source`, `ref`, `transcript` (the shareable copy's path); argv gets `<hub.md> <hub_meta.json>` (the shareable copy and the same whitelisted metadata, never the full `meta.json`) | `{"ref", "label"?, "project"?}`; non-zero exit = not filed |

`ref` is set when a resumed call is re-filed: the hook should update that record instead of creating a new one.
A target in the CLI is `personal`, `<integration>:<key>` (e.g. `my-project:example.com`), or free text that the
integrations' `lookup` resolves.

### Example integration: fractional-ops

From a fractional-ops checkout, `./setup.sh` installs this recorder and registers the project;
`./setup.sh --person example-user` supplies the hub name without prompting. Its `tools/call_hook.py` writes
`hub/calls/<you>/<date>-<company>.md`, emits a `call_held` event and pushes to the team hub. Re-running setup pulls
and installs the latest recorder.

When upgrading from its older `tools/call.py` recorder, `install.sh` runs `callrec migrate`: it moves
`~/fractional-ops-calls` to `~/call-recorder` (leaving a symlink), `~/.config/fractional-ops/calls.json` to
`~/.config/call-recorder/config.json`, and the models to the new cache folder. The bundle ID remains
`com.fractional-ops.callrecorder` so macOS keeps the Microphone and System Audio grants.

## CLI

```
callrec start [target] [--app Zoom]     record mic + call audio (keeps going if the terminal closes)
callrec stop [target] [--detach]        stop, transcribe, summarise, file
callrec note "text"                     timestamped note into the running call
callrec resume [id]                     continue a call as a new segment
callrec status [--json] | list          what's recording / recent calls
callrec file <call|latest> <target>     file a saved call (or "personal")
callrec add <target> <file|latest>      import audio (wav/m4a/mp3...) or a transcript (.txt/.srt)
callrec open [call] | library           open / rebuild the call library
callrec suggest [--json] [--call ID]    picker candidates
callrec event [--json]                  the calendar event and matches right now (debug)
callrec projects init|add|remove|list [path]
callrec meetings [--days N] [--json]    recent and upcoming meetings with recorded status
callrec google connect [--credentials P] | status | disconnect
callrec prep add-card|add-term|import|list|rm|define|pull|ui   live-assist cue cards and vocab
callrec assist on|off|status            live assist for the recording call
callrec install-mic                     install the push-to-ask virtual mic (asks for your password)
callrec selftest | menubar [--off] | config [--model M] | migrate
```

For app integration, `callrec open [call] --no-browser` builds the library and prints its absolute HTML path.
`callrec prep ui --no-browser` prints a ready localhost URL and serves in the foreground until stopped. Add
`--exit-on-stdin-close` when the caller owns a stdin pipe: closing that pipe also stops the server. The app uses this
mode and cleans up its Prep server on quit. To compile without installing or accessing the signing keychain, use
`CALLREC_APP=/tmp/CallRecorderPreview.app CALLREC_SIGN_ID=- native/build.sh --force`.

## Live assist (optional)

A small floating panel shows one cue card at a time during a call. It never steals focus from the call app, it is
excluded from screen sharing, and you can drag it anywhere (it remembers where). Live Assist is off by default.
Turn it on or off for a recording from the menu (**Live Assist** while recording), or with `callrec assist on` and
`callrec assist off`.
Enable Settings > **Live Assist by Default** to start it automatically for every recording, including personal and
unmatched calls. It is opt-in because, while enabled, speech-derived text and context may be sent to Claude and to the
configured decision service (such as OpenAI, OpenRouter or TypeSafe). Audio is transcribed locally.

- **Before the call:** add cue cards (a trigger question plus your answer) and vocab terms (a term plus an optional
  definition; missing definitions are generated before the call).
  - **Cards are the fast path, so prefer them for anything you can predict.** A card shows almost instantly (routing
    takes about 0.13 s), where a generated answer takes a few seconds. A card also says what you tailored ahead of time.
    Generated answers cover the questions you didn't see coming.
  - Use the library's Prep page (menu > **Prep Cards & Terms…**, or `callrec prep ui`), or the CLI:
    `callrec prep add-card "How much does it cost?" "Starts at ..."`, `callrec prep add-term EBITDA`,
    `callrec prep import cards.md|cards.csv`, `callrec prep list`.
  - Scope: per project (the default), `--company my-project:example.com`, or `--call next`.
  - Integrations can supply cards through a `prep` command in `.callrecorder.json`.
  - Every term is added to Whisper's prompt for the call. The prompt holds about 224 tokens: the call's own terms
    come first, and any overflow is noted in the call's assist log.
- **During the call, with Live Assist on:**
  - When the other side says a vocab term, its definition card appears.
  - When they ask one of your card questions in any phrasing, that card appears.
  - Only the other side's audio triggers cards.
- **Generated answers are off unless you ask:**

  | key | does |
  |---|---|
  | ⌃⌥↓ | Answer the question they're asking or just asked. If the answer hasn't started after 1.7 s, a neutral filler phrase shows. |
  | ⌃⌥↑ | AUTO on/off: every question they ask gets an answer, started as soon as the question is detected. No filler in AUTO. |
  | ⌃⌥← / ⌃⌥→ | Previous / next card. |
  | ⌃⌥F | Sentences ↔ bullet notes. |
  | ⌃⌥A | Type a question to the assistant. |
  | hold ⌃⌥Space | Push-to-ask: speak a question to the assistant; the call hears silence (see below). |

  The hotkeys are global and active only while a call is recording with assist on. Settings > **Bare Arrow Keys
  While Assist Is Armed** also captures plain arrows while armed (this needs Accessibility). Leave it off if you type
  in the call's chat.
- **Push-to-ask:**
  - Run `callrec install-mic` once. It asks for your password to install the "Call Recorder Mic" audio device.
  - Then pick **Call Recorder Mic** as the microphone in Meet or Zoom. The app forwards your real mic to it, and
    while you hold ⌃⌥Space it sends silence instead, so you don't show as muted.
  - What you said goes to the assistant and appears in the transcript as "_(to assistant)_". It is left out of the
    summary.
  - If the call app isn't using Call Recorder Mic, push-to-ask stays off: the key does nothing except briefly show
    "Push-to-ask is off. Select Call Recorder Mic in Meet."
- **Afterwards:** every card shown (its time, type, source and latency) is saved in the call folder as
  `assist.jsonl`, and appears in the transcript and the library under **Assist**.
- **Under the hood:**
  - Speech is endpointed with Silero VAD and transcribed per utterance by a resident whisper-server: small.en, about
    0.8 s after speech ends, or `assist_stt_model: large-v3-turbo`, about 1.1 s.
  - Answers come from a warm Claude Haiku session through your Claude Code CLI (`assist_answer_model: sonnet` to
    switch).
  - Settings keys and the module contract are in [docs/LIVE_ASSIST.md](docs/LIVE_ASSIST.md).

## Customize it

Everything here is meant to be tweaked. You can adjust the settings below or change the code in your checkout.

There is no `callrec config set` command (`callrec config` only writes the initial file). Edit
`~/.config/call-recorder/config.json` (or the path in `$CALLREC_CONFIG`) and save. Keys are plain JSON values; a
running app and the live panel pick up changes within a couple of seconds, no relaunch. Unset keys use the default.
Many on/off settings are also in the menu's Settings. Example: `{"assist_filler_delay": 2.5, "panel_font_scale": 1.2}`.

| Key | Default | What it does |
|---|---|---|
| `audio_dir` | `~/call-recorder` | Where call folders are stored |
| `model` | `large-v3-turbo` | Whisper transcription model |
| `language` | `en` | Transcription language |
| `name` | (first name) | Your speaker label in transcripts |
| `my_emails` | none | Your addresses, so you are not listed as a guest |
| `projects` | `[]` | Registered project directory paths |
| `google_credentials` | none | Path to your Google OAuth client file |
| `detect` | `true` | Offer to record when a call starts |
| `auto_record` | `false` | Start recording without asking |
| `auto_stop` | `true` | Stop when the call app releases the mic (after 1 s) |
| `resume_window_min` | `15` | Minutes in which a new call resumes the last recording |
| `summary` | `true` | Write a summary after transcription |
| `mic_echo_cancel` | `true` | Cancel the speakers' echo of the other side from your recorded mic track (menu: Cancel Speaker Echo in My Track; see [docs/LIVE_ASSIST.md](docs/LIVE_ASSIST.md#echo-cancellation)) |
| `summary_model` | `sonnet` | Claude model for the summary |
| `assist_default` | `false` | Turn Live Assist on automatically for every recording, including personal and unmatched calls |
| `assist_format` | `sentences` | Answer format: `sentences` or `bullets` (menu: Bullet-Point Answers) |
| `ptt_sounds` | `true` | Soft Tink on push-to-ask press and Pop on release (local output only, never in the call) |
| `ptt_show_level` | `true` | Live mic level meter on the red "Listening to you" card while you hold the key |
| `assist_filler` | `true` | Show a short filler line while the answer is coming |
| `assist_filler_delay` | `1.7` | Seconds before the filler appears |
| `assist_filler_hold` | `0.6` | Seconds the filler stays before the real answer replaces it |
| `assist_fallback_price` | `"I don't have a confirmed number for that yet."` | Fallback when the figure guard removes all of a pricing answer |
| `assist_fallback_figure` | `"I don't have a confirmed figure for that; worth checking before stating one."` | Fallback when the figure guard removes all of another answer |
| `assist_answer_model` | `haiku` | Claude model for answers |
| `assist_answer_timeout` | `8.0` | Seconds before a stalled answer gives up |
| `assist_stt_model` | `small.en` | Live speech model (`large-v3-turbo` is slower, more accurate) |
| `assist_ptt_hotkey` | `ctrl+opt+space` | Push-to-ask hotkey |
| `assist_ask_hotkey` | `ctrl+opt+a` | Ask-about-selection hotkey |
| `assist_bare_arrows` | `false` | Arrow keys flip through answers without a modifier |
| `panel_font_scale` | `1.0` | Multiplies all panel text sizes (0.5 to 3) |
| `panel_line_breaks` | `true` | One line per sentence/clause in answers; `false` for plain wrapping |
| `panel_resize_debounce_ms` | `150` | Minimum gap between panel resizes while an answer streams |
| `panel_min_height` | `84` | Smallest panel height, points |
| `panel_max_height_fraction` | `0.7` | Tallest panel, as a fraction of screen height |
| `panel_max_width_fraction` | `0.45` | Widest panel (when it widens to fit), fraction of screen width |
| `panel_opacity` | `1.0` | Panel window opacity (0.2 to 1) |
| `panel_hint_seconds` | `1.5` | How long the nav/hint pill shows before fading |

More Live Assist keys (`assist_project`, `assist_decider`, `assist_decision_timeout`, `assist_whisper_port`,
`assist_bind_wait`) are in [docs/LIVE_ASSIST.md](docs/LIVE_ASSIST.md). Panel changes need a native rebuild only if you
edit `native/callrec.m` itself (`native/build.sh`).

## Files and config

- `~/.config/call-recorder/config.json`: `audio_dir`, `model`, `language`, `detect` (offer to record),
  `auto_record`, `auto_stop`, `resume_window_min`, `summary`, `summary_model`, `name` (your speaker label),
  `projects`, `google_credentials`. Most are toggled from the menu's Settings.
- `~/call-recorder/<id>/`: one folder per call: `mic.wav`/`sys.wav` (`mic.wav` is echo-cancelled against `sys.wav`
  unless `mic_echo_cancel` is off; compressed to `.m4a` after transcription;
  resumed segments are `mic.2.wav`, ...), Whisper JSON, `mute.json`, `participants.json`, `notes.jsonl`,
  `summary.md`, `transcript.md`, `meta.json`, `watch.log`. `~/call-recorder/index.html` is the call library.
- Models: `~/.cache/call-recorder/models`.

## Privacy

See [PRIVACY.md](PRIVACY.md) for the full explanation, storage/deletion paths, Google revocation, and consent sources.

- Audio capture and Whisper transcription run locally, including Live Assist transcription. The recorder does not
  upload audio to an AI service.
- Optional summaries send the spoken transcript, typed notes, calendar title/attendees, and available project
  background through your own Claude Code CLI/account. Summaries are enabled by default when Claude is available;
  turn off **Settings > Summarize Calls with Claude** for local transcription without summaries.
- **Live Assist is off by default.** When enabled, it can send call-derived text and context to Claude and a
  configured decision provider such as OpenAI, OpenRouter, or TypeSafe. Manual answer mode does not disable all
  cloud requests. See [Live Assist privacy](PRIVACY.md#live-assist-is-off-by-default).
- Registered project integrations can receive a shareable transcript/summary and selected metadata, and their
  hooks may sync or upload it. That copy excludes muted/push-to-ask lines, assist items, and the separate typed-notes
  section; the summary can still reflect typed notes and background. The recorder does not pass audio to the hook.
- Call folders are 0700 and files 0600. These are account-level file permissions, not separate encryption.
- Google Calendar access is read-only; the recorder never reads, drafts or sends email.
  Accessibility reads participant names and mute state locally; names may be
  included in summary/integration context.
- Obtain everyone's consent before recording; the app does not announce recording for you. Several US states,
  including California, require all-party consent for covered communications. See
  [the consent guidance and primary sources](PRIVACY.md#get-recording-consent).

## Troubleshooting

- `callrec selftest`: records 5 s while speaking a phrase and checks both tracks and the transcript.
- `callrec status`: mic/system levels and the call app's mute state while recording.
- `~/call-recorder/<id>/watch.log`: when the call app took and released the mic and when auto-stop fired;
  `recorder.log` and `process.log` are beside it.
- Mute markers or names missing after a rebuild: re-grant Accessibility (see Permissions).
