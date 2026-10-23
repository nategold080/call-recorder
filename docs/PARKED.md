# Parked work (2026-10-23)

These improvements were built overnight but not merged when usage ran out. Each one is on its own branch on GitHub,
based on an older main. Rebase it onto main, run the unit tests and the full e2e (`tests/e2e/run_e2e.py`), then merge.

| branch | what | state |
|---|---|---|
| `parked/transcript-quality` | sentence resegmentation; large-v3-turbo with token times for the post-call transcript; a conservative, logged echo-duplicate filter | committed and unit-tested; not e2e-gated |
| `parked/summaries-library` | labelled summary bullets with a relative-date calendar and a figure check; an optional `followup` hook that drafts, never sends, a follow-up email; library search with highlighting, company/project filter, "Open in hub", Copy summary, j/k navigation, faster first paint | committed, with library tests passing; rebase conflicts with main in transcript.py |
| `parked/reliability` | engine crash supervisor; whisper-server restart; sleep/wake re-anchoring; offline degradation | committed; not e2e-gated |
