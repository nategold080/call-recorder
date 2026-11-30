# Nate's Call Recorder

A botless call recorder for macOS. It records your microphone and the call audio (system output) as two separate
tracks on your Mac, so nothing joins the call. Afterwards it transcribes them locally with Whisper, labels who said
what (you, and everyone else on the call), optionally summarises the call with Claude Sonnet through your own
Claude Code CLI, and adds it to a local call library you browse in your browser.

It lives in the menu bar: it offers to record when a call app starts using the mic, stops as soon as the call ends,
and lets you resume a dropped call into the same record. Projects can register as **integrations**, so a call with
someone they know is filed there automatically (for example, the fractional-ops team hub).

## Teammate setup (Example User, Example Collaborator)

About 15 minutes, once, on your own Mac. The repo is private: Nate must add your GitHub account as a collaborator first.

1. **Prerequisites.** macOS 14.2+, [Homebrew](https://brew.sh), Claude Code installed and logged in (`claude` works;
   summaries and live assist use it), and `gh auth login` done as the GitHub account Nate invited. The installer
   brings in the Xcode command line tools prompt, Python 3.12+, `whisper-cpp` and `ffmpeg` if they are missing.
2. **Install.** From your fractional-ops checkout run `./setup.sh` (it clones this repo to `~/git-mirrors/call-recorder`,
   runs `install.sh`, and registers fractional-ops with `callrec projects add`). setup.sh asks for your hub name (`./setup.sh --person example-user`
   skips the question) so your transcript label is your name, or run `callrec config --name Example User` later. Re-running it
   pulls and installs the latest recorder. Without fractional-ops:
   `gh repo clone nategold080/call-recorder ~/git-mirrors/call-recorder && ~/git-mirrors/call-recorder/install.sh`.
   It downloads about 2.1 GB of models (large-v3-turbo 1.6 GB, small.en 0.5 GB, Silero VAD) once; use `--small-model`
   on a slow Mac.
   The first build creates a local self-signed code-signing certificate ("Call Recorder Local Signing") in your login
   keychain; the first sign may ask for your **Mac login password** once: enter it and click **Always Allow**. Signing every
   build with it keeps the macOS permissions across updates. If you deny it, the build still works (signed ad hoc, with a
   warning) but macOS re-asks for permissions after each update. The installer also puts `callrec` on your PATH
   (`~/.zshrc`): **open a new Terminal tab** after it finishes.
   **Setup Checklist.** On first launch (and whenever something required is missing) the menu bar app opens
   **Setup Checklist…** (also in its menu): live status and a fix button for each permission, Claude Code login,
   Google, Call Recorder Mic, the OpenAI key, the project integration, the Whisper models and the self-test, so steps
   3-6 can be done from there. `callrec doctor` prints the same list in Terminal (`--json` for scripts).
3. **Accept the permission prompts** when the 5-second self-test runs: **Microphone**, **System Audio Recording**
   (System Settings > Privacy & Security > Screen & System Audio Recording > System Audio Recording Only) and
   **Accessibility** (add Nate's Call Recorder by hand; it is optional but gives mute markers and participant names).
   Re-run `callrec selftest` after granting; it says what is still missing.
4. **Connect Google:** `callrec google connect`, approve in the browser (read-only Calendar and Gmail; the team's
   built-in client is used. If Google says the app is unverified: Advanced > Go to Example Desktop client).
5. **Push-to-ask mic:** `callrec install-mic` (a macOS password dialog; sound blips for a second). Then in Meet
   choose **Call Recorder Mic** as the microphone (Zoom: Settings > Audio).
6. **Two-minute self-test:** run `callrec selftest` (it must pass: mic, system audio, transcript). Add two prep
   cards (`callrec prep add-card "How much does it cost?" "Starts at ..."`), start a Meet with a friend or a second
   device, turn on **Live Assist** in the menu bar, have them ask your card question, and check the card appears.
   Hang up and check `callrec open` shows the transcript.

## Install

Needs macOS 14.2+ (for system audio), Homebrew and the Xcode command line tools. Python 3.12+ is installed with Homebrew if missing (the macOS-bundled python3 is too old).

```sh
git clone https://github.com/nategold080/call-recorder ~/git-mirrors/call-recorder
~/git-mirrors/call-recorder/install.sh            # --name Example User, --small-model for older Macs, --no-menubar, --no-selftest
```

`install.sh` installs `whisper-cpp` and `ffmpeg`, downloads the Whisper model (large-v3-turbo by default) and the
Silero VAD model into `~/.cache/call-recorder/models` (sha256-checked), builds `~/Applications/Nate's Call
Recorder.app`, writes the `callrec` command to `~/.local/bin`, starts the menu-bar app at login and runs a 5-second
self-test. It is safe to re-run. It never replaces the app while a call is recording.

Open **Nate's Call Recorder** from Finder or Launchpad for the **Calls**, **Prep**, and **Setup** window. The menu's
**Open Call Library**, **Recent Calls**, **View Transcript**, and **Prep Cards & Terms…** use this same app window.
Closing it hides the Dock icon and leaves the recorder running in the menu bar; reopening the app brings it back.
The login item starts quietly in the menu bar. External websites and Google sign-in still open in your browser.
Terminal commands keep their browser behavior: `callrec open [call]` and `callrec prep ui`.

Upgrading from the fractional-ops copy (`tools/call.py`): `install.sh` runs `callrec migrate` first. That moves
`~/fractional-ops-calls` to `~/call-recorder` (leaving a symlink), `~/.config/fractional-ops/calls.json` to
`~/.config/call-recorder/config.json`, and the models to the new cache folder. The bundle id stays
`com.fractional-ops.callrecorder`, so macOS keeps the Microphone and System Audio grants.

## Permissions

System Settings > Privacy & Security:

- **Microphone**: allow Nate's Call Recorder (your side of the call).
- **Screen & System Audio Recording**: allow it under **System Audio Recording Only** (the other side).
- **Accessibility** (optional): lets it read the call app's mute button (lines you said while muted are marked
  `(muted)`) and the participant names shown in the call window. The app is signed with a stable local certificate,
  so this grant survives rebuilds. If you are coming from an older ad-hoc-signed build, re-add the app here one last time.

`callrec selftest` checks the microphone, system audio and Accessibility, and says what to fix.

## Google Calendar and Gmail (optional)

With Google connected, the calendar event happening at the start of a call gives the title, the attendees and the
Meet link. Attendee emails are used to match the call to an integration, and recent email threads with the attendees
(subjects and snippets only, capped) are given to the summary as background. Without Google, everything still works:
you just pick who the call was with afterwards.

Run `callrec google connect` and approve in the browser. No Google Cloud setup is needed. callrec ships the team's
published Desktop-app OAuth client (`callrec/google_client.json`, project "Example Desktop client"; a desktop client's
secret is not confidential by Google's design). To use your own client instead, run
`callrec google connect --credentials ~/path/to/client_secret.json`. The Calendar API and the Gmail API must be
enabled on whichever project the client belongs to.

Scopes are read-only: `calendar.readonly` and `gmail.readonly`. The token is stored in
`~/.config/call-recorder/google_token.json` (mode 600). `callrec google status` shows the connection;
`callrec google disconnect` deletes the token (also revoke it at myaccount.google.com if you like).

## How a call goes

- **Start**: when a call app (Zoom, Meet in a browser, FaceTime, Teams, Slack, ...) starts using the mic, a corner
  card offers to record (or it records automatically, if you turn that on). You can also start from the menu or with
  `callrec start`.
- **Who it was with**: at the start it looks up the calendar event, then asks each integration whether it knows the
  attendees (or the participant names seen in the call window). One clear match files the call there with no
  questions. Otherwise, after the call a card asks who it was with, offering the matched candidates first. A call
  that matches nothing stays **personal**: kept on this Mac only.
- **Stop**: recording stops as soon as the call app releases the mic (about 1 s debounce, so a device switch doesn't
  end it). You get "Call ended. Recording stopped." and, if needed, the who-was-it-with card. Then it transcribes,
  summarises and files in the background; the menu bar shows progress and a View Transcript card when done.
- **Resume**: if a new call starts within 15 minutes of the last recording and looks like the same call (same
  calendar event or Meet link, otherwise the same app), the card offers **Resume [call]** or **New Recording**.
  Resuming adds a new audio segment to the same call folder; the transcript is rebuilt as one record with correct
  timestamps and a "— reconnected after 2 min —" line, and the integration's record is updated, not duplicated.
  Also: menu > Resume Last Call (shown for 15 minutes after a stop), or `callrec resume [id]`.

## Integrations

A project opts in by putting a `.callrecorder.json` at its root; you register it with `callrec projects add <path>`
(`projects list`, `projects remove <path>`).

```json
{"name": "fractional-ops",
 "match": {"domains": [], "title_keywords": [], "lookup": ["python3", "tools/call_hook.py", "lookup"]},
 "file": ["python3", "tools/call_hook.py", "file"],
 "context": ["python3", "tools/call_hook.py", "context"],
 "suggest": ["python3", "tools/call_hook.py", "suggest"]}
```

Matching uses any of: attendee email `domains`, `title_keywords` in the calendar event title, or a `lookup` command.
A call is filed without asking only on an exact attendee email or a non-free-mail attendee domain (gmail.com and the
like match only by exact address). A match on a name (an attendee's display name, a name seen in the call window, or
an address guessed for it from Gmail) is only offered first in the company picker.
Every command runs in the project folder with JSON on stdin:

| command | stdin | stdout |
|---|---|---|
| `lookup` | `{"emails", "names", "title", "query"}` | JSON list `[{"key", "label", "project"?}]`, best first; `[]` = no match. For `query` (text you typed) it resolves domains, emails or names; for emails/names it returns only what it already knows. |
| `suggest` | `{}` | JSON list `[{"key", "label"}]`, recent first, for the picker |
| `context` | `{"key", "label", "emails", "names", "title"}` | plain text added to the summary prompt (capped at 2000 chars) |
| `file` | payload (a fixed whitelist): `id, key, label, project, started, date, duration, participants, attendees` (`[{"name","email"}]`)`, recorded_by, me, source, ref, transcript`; argv gets `<hub.md> <hub_meta.json>` (the shareable copy and the same whitelisted fields, never the full `meta.json`) | `{"ref", "label"?, "project"?}`; non-zero exit = not filed |

`ref` is set when a resumed call is re-filed: the hook should update that record instead of creating a new one.
Example: fractional-ops (`tools/call_hook.py`) writes `hub/calls/<you>/<date>-<company>.md`, emits a `call_held`
event and pushes to the team hub.

A target in the CLI is `personal`, `<integration>:<key>` (e.g. `fractional-ops:acme.com`), or free text that the
integrations' `lookup` resolves.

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
callrec projects add|remove|list [path]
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
excluded from screen sharing, and you can drag it anywhere (it remembers where). Turn it on per call from the menu
(**Live Assist** while recording) or for every call in Settings > **Live Assist by Default** (it is off by default).

- **Before the call:** add cue cards (a trigger question plus your answer) and vocab terms (a term plus an optional
  definition; missing definitions are generated before the call).
  - **Cards are the fast path, so prefer them for anything you can predict.** A card shows almost instantly (routing
    takes about 0.13 s), where a generated answer takes a few seconds. A card also says what you tailored ahead of time.
    Generated answers cover the questions you didn't see coming.
  - Use the library's Prep page (menu > **Prep Cards & Terms…**, or `callrec prep ui`), or the CLI:
    `callrec prep add-card "How much does it cost?" "Starts at ..."`, `callrec prep add-term EBITDA`,
    `callrec prep import cards.md|cards.csv`, `callrec prep list`.
  - Scope: per project (the default), `--company fractional-ops:acme.com`, or `--call next`.
  - Integrations can supply cards through a `prep` command in `.callrecorder.json`.
  - Every term is added to Whisper's prompt for the call. The prompt holds about 224 tokens: the call's own terms
    come first, and any overflow is noted in the call's assist log.
- **During the call, automatic and free:**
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

Everything here is meant to be tweaked. You have write access to this repo; change the code too and push, or tell your Claude agent what you want changed.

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
| `projects` | `[]` | Project names calls can be filed under |
| `google_credentials` | none | Path to your Google OAuth client file |
| `detect` | `true` | Offer to record when a call starts |
| `auto_record` | `false` | Start recording without asking |
| `auto_stop` | `true` | Stop when the call app releases the mic (after 1 s) |
| `resume_window_min` | `15` | Minutes in which a new call resumes the last recording |
| `summary` | `true` | Write a summary after transcription |
| `mic_echo_cancel` | `true` | Cancel the speakers' echo of the other side from your recorded mic track (menu: Cancel Speaker Echo in My Track; see [docs/LIVE_ASSIST.md](docs/LIVE_ASSIST.md#echo-cancellation)) |
| `summary_model` | `sonnet` | Claude model for the summary |
| `assist_default` | `true` | Turn Live Assist on for each recording |
| `assist_format` | `sentences` | Answer format: `sentences` or `bullets` (menu: Bullet-Point Answers) |
| `ptt_sounds` | `true` | Soft Tink on push-to-ask press and Pop on release (local output only, never in the call) |
| `ptt_show_level` | `true` | Live mic level meter on the red "Listening to you" card while you hold the key |
| `assist_filler` | `true` | Show a short filler line while the answer is coming |
| `assist_filler_delay` | `1.7` | Seconds before the filler appears |
| `assist_filler_hold` | `0.6` | Seconds the filler stays before the real answer replaces it |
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

- Audio never leaves your Mac. Transcription is local (whisper.cpp).
- Transcripts stay local unless a call is filed to an integration. The hook then gets `hub.md`: the summary and what
  was said on the call. Lines you said while muted, push-to-ask lines to the assistant, every assist item (cards,
  terms, answers) and your typed notes stay in the local `transcript.md` only, and the summary is written without
  muted and push-to-ask lines. The hook gets only the whitelisted metadata above, never the audio.
- Recordings are private to your macOS account: call folders are 0700 and files 0600, both from the Python side
  (umask 077) and the native recorder. `callrec migrate` tightens folders made before this fix.
- The summary is made by your own Claude Code CLI (a lean run: no tools, no MCP, no settings). Turn it off in
  Settings > Summarize Calls with Claude.
- Google access is read-only; only the current event and the subjects/snippets of a few recent threads with the
  attendees are read, and only to identify the call and give the summary context.
- Participant names and the mute state are read locally from the call window through Accessibility; nothing is sent
  anywhere and failures are silent.

## Troubleshooting

- `callrec selftest`: records 5 s while speaking a phrase and checks both tracks and the transcript.
- `callrec status`: mic/system levels and the call app's mute state while recording.
- `~/call-recorder/<id>/watch.log`: when the call app took and released the mic and when auto-stop fired;
  `recorder.log` and `process.log` are beside it.
- Mute markers or names missing after a rebuild: re-grant Accessibility (see Permissions).
