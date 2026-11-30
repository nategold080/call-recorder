# Previously parked work

The three branches from 2026-10-23 are integrated together on `integrate-parked`, based on the app-window and opt-in
Live Assist changes. The original feature commits and separate fixes are retained. Installed-app and real-call
validation is still required before treating the audio behavior as verified; see the checklist below.

| branch | what | state |
|---|---|---|
| `parked/transcript-quality` | sentence resegmentation; greedy Whisper decoding with token times; conservative, logged echo-duplicate filtering | integrated; requires real-audio validation |
| `parked/reliability` | engine crash supervisor; whisper-server restart; sleep/wake re-anchoring; offline recovery; serialized processing and bounded long-call summaries | integrated; requires installed-call fault/recovery validation |
| `parked/summaries-library` | structured summary bullets and figure checks; library search/highlighting, company/project filter, Copy summary and j/k navigation | integrated with long-call summaries; email drafting omitted by product decision; requires app-window visual validation |

## Verify after installing

Use synthetic test calls, not an existing private recording. These checks need the installed app and macOS
permissions, so they were deliberately not run during branch preparation.

1. Run `callrec selftest`; confirm microphone, system audio and transcript checks pass. Then run
   `python3 tests/e2e/run_e2e.py --keep --out /tmp/callrec-parked-e2e` and record the installed commit and results in
   `tests/e2e/RESULTS.md`.
2. Make a short two-party test recording on speakers, then on headphones. Include a long sentence, a pause,
   an overlapping exchange, a repeated one-word acknowledgement, a muted aside, and a push-to-ask question.
   Confirm both speakers remain intelligible, sentence starts/times make sense, genuine speech is retained, echo
   duplicates are reduced, and muted/assistant speech keeps its labels and stays out of the shared copy. Inspect
   the synthetic call's `echo.json` (and `echo.N.json` after resume) for wrongly removed lines.
3. Confirm `assist_default: false` leaves new/resumed personal and integrated calls off, and `true` starts either
   kind. Check manual on/off and configured fallback lines. On the synthetic call only, terminate the engine child
   and its owned whisper-server in turn; confirm recovery, then confirm manual off does not restart it. Disconnect
   the network briefly, reconnect, and check prepared cards/local transcription continue while generated answers
   recover. Sleep/wake and check push-to-ask timestamps and prep refresh.
4. Start a second synthetic call while the first processes. Confirm recording continues, processing queues finish,
   and each call's progress/status remains correct. Use a long synthetic transcript with a distinct late decision
   to confirm the structured summary includes the ending. A failed summary part must leave an explicit failure,
   never a successful prefix-only summary.
5. Open `callrec open latest`, Calls, Prep and Setup in the app window. Check search highlights, company/project
   filters, j/k selection, Copy summary and back/forward selection; Prep must have no duplicate Calls navigation or
   side list. `callrec open --no-browser` prints a path without opening an app; `--browser` opens the browser.
   With a throwaway integration, check the `file` hook still receives the summary, shareable transcript and metadata
   so the project's own agents can use them. The recorder does not draft email.
