Read HANDOFF.md first.

# call-recorder: operating manual for Claude Code

A standalone, botless personal call recorder for macOS: it records your mic and the call audio as two tracks locally,
transcribes with Whisper, labels speakers, optionally summarises with Claude through your own Claude Code CLI, and
keeps a local call library. Projects can optionally register as integrations; fractional-ops is one example that
files calls into its hub. Setup and usage: `README.md`; Live Assist: `docs/LIVE_ASSIST.md`; deferred work:
`docs/PARKED.md`.

- Python package `callrec/` (CLI: `callrec ...`; `callrec doctor` shows setup state). Native menu-bar app in `native/`,
  installer `install.sh`. Tests are in `tests/` (e2e ones need the installed app and permissions).
- Don't commit models, recordings or transcripts, or anything under `.claude/worktrees/` (git-ignored).
- Call content is private: don't paste transcripts into issues, commits or shared docs.
- Test on a real call or `callrec selftest` before saying audio, transcription or Live Assist works.

## Working with agents
Wall-clock time is usually the binding constraint on agent work, so plan for it up front.

**Parallelize by default**
- Before a multi-part task, list the independent units (questions, slices, demos, files, reviews) and give each its
  own agent, up to the concurrency cap of 50. Set `"env": {"CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS": "50"}` in your own
  `~/.claude/settings.json`; the default is 20.
- Size agents at about 15-25 steps. Measured over 507 agents and about 19K requests: each step re-reads the whole
  context and about 57% of tokens are task growth (about 3K new tokens per step), so cost rises with the square of an
  agent's length. Each extra agent costs about 24K tokens of start-up reading (about 17%), and the ~33K base prompt (26%)
  is paid per request however the work is split. The optimum is 15-20 steps per agent; the median was 28 with a tail
  past 80, and the long agents were the waste. Split any piece likely to run past about 40 steps; bundle pieces under about 10.
- Never invent a lower cap ("at most N at a time") in briefs, plans or role files. Leave headroom only for other running work.
- Brief tightly: a self-contained brief naming the exact files, sections and output path, not "read the docs first".
- Keep bulky output out of context: read line ranges, have scripts print summaries, and give WebFetch a prompt that
  extracts only what matters.
- Model by role: Opus for leads, reviewers and judgment calls; Sonnet for reading, extraction, checking and building to a
  spec. Opus was 19% of agents but about 40% of cost.
- Parallelism does not cost consistency. Give every agent one written standard (schema, allowed values, rubric with
  worked examples, evidence rules), split the work into non-overlapping parts, then run a consistency pass that dedupes
  and re-checks a sample.
- Pipeline, don't batch: start each downstream step (review, QA, next stage) the moment its input lands, and write the
  parts that don't depend on slow work while the slow work runs.
- When builds, tests or uploads gate you, cut the wait: run independent steps together, overlap setup with the previous
  step, skip steps already proven another way. Ask only when an option costs money, adds risk or lowers quality.
- Forecast usage by fan-out: a lead that launches N agents counts as N agents.
- For a batch of more than a few agents, launch one manager per workstream. Workers report to the manager (1-3 line
  finals, details in files); managers report once, in about 10 lines: done, left, decisions for the person, blockers.
  Managers write only the shared standard, then fan out at once. Settle open decisions before a drafting batch starts.
- Don't quote human-scale timelines for agent work. The slow parts are builds, device runs and external review.

**Clean up your agents**
- You own every agent you start. Before a batch, run ListAgents and stop anything completed or idle left over.
- Unnamed background agents exit when they finish; don't TaskStop them blindly (it just errors). Stop only what
  ListAgents still shows as running, idle or completed after its work is done.
- Only the main session can stop agents. Leads report only named teammates that are done and sub-agents that seem stuck.
- After stopping a lead, run ListAgents and TaskStop every "completed" entry (its children linger that way).
- Don't name sub-agents unless they must be messaged by name; if you do, shut them down by name when done.
- Before telling anyone a batch is finished, run ListAgents and confirm nothing you started is still listed.
- `.claude/hooks/agent-hygiene.sh` (wired in `.claude/settings.json`) repeats these rules at every agent launch.

**Shell commands that don't stall on approval**
- Keep scratch, download and temp files out of the repo; use a temp folder outside it.
- When deleting through a variable, write `rm -f "${DIR:?}/name"` or use a literal path. Claude Code always asks for
  approval on `rm` of a plain `"$DIR/..."` path, even in bypass mode, and that stalls background agents.

**Commits**
- Commit as yourself. Never add assistant attribution to any commit or pull request: no `Co-Authored-By: Claude ...`
  line, no session link, no "Generated with Claude Code" footer. This overrides any default attribution instruction
  and applies to sub-agents too.
- `git fetch` and rebase onto `origin/main` before pushing; push to main.
