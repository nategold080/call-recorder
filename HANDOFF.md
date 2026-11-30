# HANDOFF: Call Recorder (start here)

For anyone using or maintaining Call Recorder. Deep detail on keeping it healthy is in
[MAINTENANCE.md](MAINTENANCE.md).

The public repository is https://github.com/nategold080/call-recorder.

## What this is
"Nate's Call Recorder" (CLI `callrec`) is a standalone, botless personal call recorder for macOS. It records your mic
and the call audio as two tracks on your own Mac, transcribes locally with Whisper, labels who said what, optionally
summarises with Claude through your Claude Code CLI, and keeps a local call library. A menu-bar app offers to record
when a call app uses the mic.
**Live Assist** is a floating panel with definitions, prepared cue cards and generated answers during a call.
You can optionally register projects as integrations to file matching calls to them. For example, fractional-ops
files calls to its hub. Calls that match no registered project stay in your personal library and aren't filed to an
integration. Optional summaries and Live Assist can send call content to their configured services.

## Read first, in this order
Install standalone with `./install.sh`. A project can also provide setup for its integration; for example,
fractional-ops `./setup.sh` installs the recorder and registers that project.

1. `README.md`: setup and recording, Live Assist, configuration keys, and CLI.
2. `docs/LIVE_ASSIST.md`: module contracts, settings, decisions, push-to-ask. Read before changing `callrec/assist/`.
3. `docs/PARKED.md`: integration status and installed-app checks for the formerly parked improvements.
4. `tests/e2e/RESULTS.md`: the last full end-to-end run and its known limits.
5. [MAINTENANCE.md](MAINTENANCE.md).
6. If using fractional-ops: `CALLS.md` (how each person's agent sets up and prepares calls) and `CALL_RECORDER_NOTICE.md`.

## Layout
| Path | What |
|---|---|
| `callrec/` | Python CLI and engine (`cli.py`, `core.py`, `doctor.py`, `transcript.py`, `assist/`) |
| `native/` | Objective-C menu-bar app, recorder, panel, hotkeys; built by `native/build.sh` |
| `install.sh` | Idempotent installer; safe to re-run to update |
| `tests/` | Unit tests (plain `python3 tests/test_*.py`) and the end-to-end harness in `tests/e2e/` |
| `docs/` | `LIVE_ASSIST.md`, `PARKED.md` |

## Project access and integrations

Standalone use does not require a project integration or shared credentials. For repository or service access, contact
the relevant project owner or maintainer and follow that project's setup process. For Calendar-only connection and
project notes, see [PILOT.md](PILOT.md). The bundled Google client is published, so any Google account can connect (Google shows an unverified-app screen once).

## Daily and weekly use
- Daily: start recording from the card or menu, or enable automatic recording. If using Live Assist, prepare cards
  with `callrec prep ui` or the CLI. If using fractional-ops, its `CALLS.md` describes preparation with your agent.
  Afterward, `callrec open latest` shows the transcript. The fractional-ops hook files matching project calls to
  `hub/calls/<you>/`.
- Weekly: run `callrec doctor` (it must say "Ready"). Re-run `./install.sh` after pulling to rebuild the app.
- After any macOS update or app rebuild, re-check permissions with `callrec selftest`.

## If X breaks, do Y
| Symptom | Do |
|---|---|
| Anything seems off | `callrec doctor` (`--json` for scripts); the menu's **Setup Checklist…** shows the same list with fix buttons |
| `callrec: command not found` | Open a new Terminal tab (install adds `~/.local/bin` to `~/.zshrc`); else re-run `./install.sh` |
| Self-test fails or a track is silent | Grant Microphone and System Audio Recording (System Settings > Privacy & Security), then `callrec selftest` |
| No mute markers or participant names | Re-grant Accessibility for the app (needed again after an older ad-hoc-signed build) |
| macOS re-asks for permissions after every update | The local signing certificate was denied; re-run `./install.sh`, enter the Mac login password, click **Always Allow** |
| Models missing | `callrec models fetch` (resumable, sha256-checked) or re-run `./install.sh` |
| Summaries or live assist errors about Claude | Run `claude auth login`; `callrec doctor` reports the Claude state |
| Live assist slow or gives only Claude answers | OpenAI key missing: `callrec keys list`; set with `callrec keys set openai` in your own Terminal (see MAINTENANCE.md) |
| Push-to-ask does nothing ("Push-to-ask is off") | Choose **Call Recorder Mic** in Meet/Zoom; if absent, `callrec install-mic` |
| `install.sh` says a call is being recorded | Stop the recording, then re-run; it never replaces the app mid-call |
| Google says the app is unverified | Complete Google's advanced confirmation for the configured app; check with `callrec google status` |
| Call filed wrong or left personal | `callrec file <call|latest> <target>` |
| Need to see what happened in a call | `~/call-recorder/<id>/watch.log`, `recorder.log`, `process.log` |

## Where state lives
| What | Where |
|---|---|
| Recordings, transcripts, summaries | `~/call-recorder/<id>/` (0700; `meta.json`, `transcript.md`, `summary.md`, `assist.jsonl`, logs); library at `~/call-recorder/index.html` |
| Config | `~/.config/call-recorder/config.json` (or `$CALLREC_CONFIG`); edit by hand, no `config set`; applies within seconds |
| API keys | `~/.config/call-recorder/keys.env` (mode 600, never in git) |
| Google token | `~/.config/call-recorder/google_token.json` (mode 600) |
| Whisper and VAD models | `~/.cache/call-recorder/models` |
| App and command | `~/Applications/Nate's Call Recorder.app`, `~/.local/bin/callrec` |
| Prep cards and terms | `~/call-recorder/prep/` (when using fractional-ops, its source of truth is `hub/people/<you>/cards.md`) |

## How to commit
- Commit as yourself; never add assistant attribution (no Co-Authored-By: Claude, no "Generated with Claude Code").
- `git fetch` and rebase onto `origin/main` before pushing; push to `main`.
- Changes to `native/` or `install.sh` must pass the e2e gate first (MAINTENANCE.md).
