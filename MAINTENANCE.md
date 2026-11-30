# MAINTENANCE: Call Recorder

Back to [HANDOFF.md](HANDOFF.md). Everything here comes from this repo.

## `callrec doctor`
Prints the setup checklist: permissions, tools (whisper-cpp, ffmpeg), Whisper models, Claude Code login, Google,
Call Recorder Mic, OpenAI key, project integration, last self-test. Exit code is 1 if any required item is missing.
`callrec doctor --json` gives `{"items": [...], "needs_setup": [...]}`; each item has `id, title, status, required,
detail, hint, fix`. The menu bar's **Setup Checklist…** reads the same data. Run it first for any problem.
Limit (from RESULTS.md): doctor and the Setup Checklist are covered by unit tests (`tests/test_doctor.py`) only, not by e2e.

## Regression gate: `tests/e2e/run_e2e.py`
A real WebRTC call on your Mac: two headful Playwright Chromium peers, the test scenario's prospect spoken by `say -v Samantha`,
hotkeys synthesized as HID events, push-to-ask spoken through the speakers into the real mic. It checks cards,
auto/down/push-to-ask answers and latencies, no figures invented, nothing shown for small talk, the copy sent to a
throwaway project integration, auto-stop, transcript and library. It runs against the installed build.

Run it:
```
python3 tests/e2e/run_e2e.py [--keep] [--out DIR] [--sid SID]
```
- Needs Playwright. If the current Python lacks it, set `$E2E_PY` to another Python with Playwright installed, or run
  `pip install playwright && playwright install chromium`.
- Use `--out DIR` or set `E2E_OUT` for run artifacts; the default is `<E2E_SCRATCH>/run-<date-time>/`.
  `E2E_SCRATCH` controls where built helpers go and defaults to `<temp dir>/callrec-e2e`. Results are in
  `<out>/results.json`. Prints PASS/FAIL lines and `N/M passed`; exits non-zero on any FAIL.
- `--sid SID` re-runs only the assertions on an existing call.
- Needs the Mac unattended and not muted: it plays audio through the speakers and holds keys. Grant the Terminal you
  run it from Accessibility so synthesized keys work. Install the build first (`./install.sh`).

When to run it: before merging any change to `native/` or `install.sh`, and before merging a parked branch.
Also run the unit tests you touched, e.g. `python3 tests/test_engine.py`, `python3 tests/test_doctor.py`
(each test file runs on its own, no pytest needed; `tests/test_mute_ax.py` needs `clang`).

Record outcomes in `tests/e2e/RESULTS.md`. It is written by hand: the harness does not write it
(`write_results_md()` in `run_e2e.py` is a helper you can call from a short script with run folders). Format: a
`## Run <sid> (N/M passed)` section with the latency line, the US-sent audio RMS line and the check table, then
`## Fixes made during this testing` and `## Notes and limits`. Add a new run section and update the notes; commit it
with the change it gated (convention in `git log`: "e2e RESULTS.md: <commit> 55/55 (installed)").

Last recorded result: 55/55 on commit afaa52d. Known limits listed there: mute markers and the duplicate-echo check
are untested live; push-to-ask latency is about 2.3-2.7 s from release; the push-to-ask phrase is also heard by the
system-audio tap (harness artifact).

## Previously parked improvements (`docs/PARKED.md`)
The transcript-quality, reliability and summaries-library branches have been combined on `integrate-parked`.
Long-call chunking and structured summaries share one implementation, and library navigation keeps the native
Calls/Prep/Setup window. The two known summary bugs (truncated combined notes and timestamp-derived quantities)
have dedicated regressions. See [docs/PARKED.md](docs/PARKED.md) for the installed-app and synthetic-call checklist;
do not substitute unit tests or a scratch build for that gate.
Mic echo cancellation (SpeexDSP AEC against the system-audio tap, commit 26587fe, docs and e2e checks in f3a47ae) is on main; it is
newer than the last recorded e2e run, so run the gate once on main before relying on that RESULTS.md.
`git branch -a` also lists local `worktree-agent-*` branches from past agent runs; they are not parked work.

## Key rotation
Keys live in `~/.config/call-recorder/keys.env` (mode 600, never in git) or the environment. `callrec doctor` checks
for `OPENAI_API_KEY`. Supported names: `openai` (default Live Assist decision model), `openrouter` and `typesafe`
(Jev, alternative deciders). Without a decision key, Live Assist falls back to a slower Claude (haiku) path.
1. Make the new key in the OpenAI account.
2. Set it per person in your own Terminal (it prompts and does not work through an agent; never paste a key into chat):
   `callrec keys set openai`. For keys managed by a project integration, follow that project's setup and rotation
   instructions. The per-person command is also a fallback.
3. Check with `callrec keys list` and `callrec doctor`; they report whether a key is present, not whether it is valid.
   An `OPENAI_API_KEY` in the environment takes precedence over the value in `keys.env`.
4. Revoke the old key in the OpenAI dashboard.
Agents never handle key values.

Other credentials:
- Google: token at `~/.config/call-recorder/google_token.json`. Use `callrec google disconnect` to remove the local
  token, then revoke access in your Google account separately. Reconnect with `callrec google connect` or your own
  Desktop client via `--credentials <file>`. Only `calendar.readonly` is requested. To remove an older Gmail grant,
  revoke the old app access before reconnecting; existing extra-scope tokens still work meanwhile. See [PILOT.md](PILOT.md).
- Claude Code: `claude auth login` (summaries and live assist use your own CLI session).
- Signing: `native/signing.sh` makes the local self-signed "Call Recorder Local Signing" certificate in your login
  keychain; it keeps macOS permissions across rebuilds.

## Updating the install
`git pull` then `./install.sh` (safe to re-run; refuses while a call is recording). Flags: `--small-model`,
`--model NAME`, `--name NAME`, `--no-menubar`, `--no-selftest`. Models are checksum-verified; a bad download is deleted,
re-run to fetch again.
