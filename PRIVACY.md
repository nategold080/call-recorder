# Privacy and recording consent

Call Recorder captures and transcribes audio on your Mac. Optional summaries, Live Assist, and project integrations
can send call content elsewhere. This page describes the current pilot; [PILOT.md](PILOT.md) covers setup and removal.

## Audio and transcription stay local

The native macOS app records your microphone and your Mac's system audio as separate tracks. Nothing joins the
meeting as a bot. System audio can include other sounds playing on your Mac, not just the meeting. Whisper runs
locally through `whisper.cpp`, including the transcription used by Live Assist. The recorder does not upload audio
to a transcription service.

Audio, transcripts, typed notes, call metadata, and any generated summaries stay in your local call library unless
you use a feature described below or copy/share the files yourself. Accessibility, if you allow it, reads the call
app's displayed participant names and mute state locally. Those names may then be used to identify the call, in
summary context, and in integration metadata.

## Optional summaries use your Claude account

When summaries are enabled and Claude Code is available and authenticated, the recorder sends the spoken transcript
and your typed notes through **your own Claude Code CLI and Claude account**. Available background is included:
the calendar event title and attendee names/emails, names seen in the call window, and context supplied by a registered
project integration. This is a cloud request to Claude, even though the CLI
runs on your Mac. Audio is not included.

The summary setting is **on by default**. If Claude Code is already installed and logged in, summaries can run
automatically after a call. Turn off **Settings > Summarize Calls with Claude**, or set `"summary": false` in
`~/.config/call-recorder/config.json`, before recording if you want local transcription without summaries.
Recording and transcription do not require a Claude account.

Lines marked as muted or addressed to the assistant are excluded from the summary input. Typed notes and the
background above are included. Summary requests disable tools, MCP connections, project settings, and session
persistence; that does not make the request local or promise deletion by the provider. Your Claude account's
applicable data settings and terms govern the service's handling of submitted content.

## Live Assist is off by default

Live Assist is an optional floating panel for prepared cards, definitions, and generated answers during a call.
It is **off by default** (`"assist_default": false`). You can enable it for one recording with `callrec assist on`
and stop it with `callrec assist off`. **Live Assist by Default** enables it for every recording, including personal
and unmatched calls.

When enabled, Live Assist can send speech-derived text, questions you type or speak to the assistant, recent call
context, prepared cards/terms, calendar title/description, and project background to **Claude** for answers and to
the configured decision service for classification and card routing. With an OpenAI key, the automatic decision
provider uses **OpenAI**; configured alternatives include OpenRouter and TypeSafe, with Claude as a fallback.
The exact content varies by request. Audio transcription remains local.

Leaving generated answers in manual mode does not make Live Assist local-only: context preloading and routing can
still contact these services. Adding terms with missing definitions can also invoke Claude to generate definitions,
even outside a live call; `--no-define` on prep add/import skips that generation. See
[Live Assist](docs/LIVE_ASSIST.md) for the controls. Provider account settings and terms apply to submitted data.

## Google access is optional and read-only

Google connection is optional; see the [pilot Calendar setup](PILOT.md#google-calendar). You can record,
transcribe, and file calls manually without connecting Google. The bundled Desktop client belongs to Nate's
`call-recorder-516321` project; its Testing audience must include your Google account before login.

The Calendar-only integration requests `calendar.readonly`. It reads recent/upcoming events on your primary calendar
to identify calls and show meetings, including title, times, attendees, video link and a shortened description. It
does not create or edit events, read Gmail, draft email or send email. This OAuth scope permits broader read access
than the limited reads the recorder performs.

The Google token is stored at `~/.config/call-recorder/google_token.json` with owner-only permissions (0600).
`callrec google status` reports the connection and scopes; do not post its unredacted output if it includes your
email addresses or paths.

To disconnect, run `callrec google disconnect`. This deletes the local token; it does **not** revoke Google's
authorization. To revoke access at Google too, open your [Google Account's linked apps](https://myaccount.google.com/connections),
select the app you authorized, review its Google Account access,
and choose **Remove access**. [Google's removal instructions](https://support.google.com/accounts/answer/13533235?hl=en)
explain the account controls. Disconnecting or revoking access does not erase metadata already saved in call folders
or content already sent to an AI service. Updating the code does not revoke an older, broader grant; remove that
grant in Google and reconnect using the Calendar-only client.

## Project integrations can share a copy

Initializing a notes project with `callrec projects init <path>` writes shareable call notes and an index into its
configured `notes_dir`. Project collaborators and sync tools can then read those files; reassignment retains any
previous project's copy. Project agents use that context for follow-ups. The recorder never drafts or sends email.

Registering a command-hook project with `callrec projects add <path>` lets its `.callrecorder.json` commands supply context and
file matching calls. Calls with one clear match can be filed automatically; you can also file a call manually.
An integration receives a shareable transcript/summary and selected metadata, including attendee names/emails.
The recorder does not pass audio to the filing hook. The shareable copy excludes muted lines, push-to-ask lines,
assist items, and the separate typed-notes section, but its summary can reflect notes and background sent to Claude.

Integration hooks are programs that run with your account's permissions. Review the project before registering it:
its hook can copy, sync, or upload the call record. For example, the fractional-ops integration can push to a team
hub. A personal/unmatched call stays unfiled, but can still use enabled summaries or Live Assist.

## Local storage and deletion

| Data | Default location |
|---|---|
| Per-call audio, transcript, summary, notes, metadata, logs, and assist history | `~/call-recorder/<call-id>/` |
| Generated call library, which embeds transcript content | `~/call-recorder/index.html` |
| Prep cards and terms, plus recording state | `~/call-recorder/prep/` and `~/call-recorder/state.json` |
| Settings, registered project paths, Google token, optional API keys | `~/.config/call-recorder/` (`config.json`, `google_token.json`, `keys.env`) |
| Downloaded models, permission/self-test results, and diagnostic cache | `~/.cache/call-recorder/` |

`audio_dir` in config or `CALLREC_DIR` can move the call library; `CALLREC_CONFIG` can move the config, API keys, and
Google token. Call folders are created with owner-only access (0700), and their files with 0600. These are file permissions,
not separate encryption: apps running as your user, administrator access, and any backups or sync services you use
can still matter. Call Recorder does not automatically expire old calls.

To delete one call, stop recording and wait for processing to finish, then delete its entire `<call-id>` folder in
Finder. Run `callrec library` to rebuild `index.html` without that call and reload/close any already-open library
views. Empty the Trash when you are ready. Delete any copies filed into projects, exports, and backups separately;
removing a local folder cannot recall content already sent to a provider or collaborator.

To delete all local calls and prep data, remove the configured audio directory, including `index.html` and state
files. Removing the app alone does not delete your library, configuration, credentials, or models. Follow
[the complete uninstall steps](PILOT.md#uninstall) to remove those too. Check custom paths and any legacy migrated
locations before assuming everything is gone.

## Get recording consent

You are responsible for obtaining consent before recording. Several US states, including **California, Florida,
and Washington**, generally require all parties' consent to record the private/confidential communications covered
by their laws, with state-specific scope and exceptions. California's rule covers confidential communications
under Penal Code § 632; Florida's private-party consent provision is § 934.03(2)(d); Washington's covers private
communications and conversations under RCW 9.73.030(1). Sources:
[California Attorney General, p. 17](https://oag.ca.gov/system/files/attachments/press_releases/n1888_acorn_report.pdf#page=19),
[Florida Legislature](https://www.leg.state.fl.us/statutes/index.cfm?App_mode=Display_Statute&URL=0900-0999/0934/Sections/0934.03.html),
[Washington Legislature](https://app.leg.wa.gov/RCW/default.aspx?cite=9.73.030).
California's all-party requirement is also described in a
[November 2026 federal court order, p. 21](https://www.govinfo.gov/content/pkg/USCOURTS-casd-3_26-cv-00297/pdf/USCOURTS-casd-3_26-cv-00297-0.pdf#page=21).

For the pilot, ask everyone and wait for agreement before starting. For example:

> Heads up, I’m recording this call for my notes, is that okay?

If anyone declines, do not record. Ask new participants when they join. The app does not announce recording or
obtain consent for you; its permission prompts are only for your Mac. Explain any planned AI processing or sharing
as well. Rules depend on where participants are and the circumstances; the examples above are not a complete
jurisdiction-by-jurisdiction legal guide. Legal sources checked November 30, 2026.
