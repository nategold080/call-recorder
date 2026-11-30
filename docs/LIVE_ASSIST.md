# Live assist: interface spec

Live assist shows one cue card at a time in a small floating panel during a call. Vocab terms and prepared cards
appear automatically and need no LLM to show. Generated answers are off until you ask (↓) or turn on AUTO (↑).
Live Assist is off by default. Turn it on or off for an individual recording using the menu, `callrec assist on`, or
`callrec assist off`.
Enabling **Live Assist by Default** starts it for every recording, including personal and unmatched calls. It is opt-in
because, while enabled, speech-derived text and context may be sent to Claude and to the configured decision service
(such as OpenAI, OpenRouter or TypeSafe); audio is transcribed locally. This file is the contract between the modules.
Change it before you change an interface.

## Modules (one owner each; no other module edits these files)

| file | owns |
|---|---|
| `callrec/assist/prep.py` | Card/term store, scopes, import, `callrec prep ...` CLI, integration `prep` pull, definition generation, `whisper_prompt()` |
| `callrec/assist/stt.py` | whisper-server lifecycle, tailing the growing WAVs, Silero VAD endpointing, partial and final utterances |
| `callrec/assist/llm.py` | Warm `claude -p` stream-json sessions (`ClaudeSession`), recycling, the `FakeLLM` for tests |
| `callrec/assist/route.py` | `Router` interface, `HaikuRouter`, `DecisionRouter`, `TermSpotter`, `is_question()`, `Fillers` |
| `callrec/assist/decide.py` | Decision layer (`decide()` over OpenAI Decisions / Jev / haiku), utterance labels, `callrec keys` |
| `callrec/assist/engine.py` | The state machine (keys, AUTO/MANUAL, history, filler rule), the panel socket server, `callrec assist ...` CLI, starting the engine from `cli.start`/`cli.resume` |
| `callrec/assist/log.py` | `assist.jsonl` writer and `render_md()` for the transcript's Assist section |
| `callrec/assist/web.py` | `callrec prep ui`: local HTTP server for the library's Prep page |
| `callrec/library.py`, `callrec/transcript.py` | Prep page in the library, Assist section in the transcript and library view |
| `native/callrec.m`, `native/build.sh` | Panel, hotkeys, bare-arrow event tap, menu items, socket client, recorder flushes every 100 ms |
| `native/vmic/*`, `native/vmic_forward.{h,m}` | "Call Recorder Mic" HAL plug-in, its installer, and the real-mic forwarder with zeroing (push-to-ask) |
| fractional-ops `tools/call_hook.py`, `.callrecorder.json` | Example `prep` integration command |

Everything is stdlib Python (no numpy). Tests are plain scripts: `python3 tests/test_<x>.py` prints PASS lines and
exits non-zero on failure. All imports are lazy so `callrec` without assist still starts fast.

## Settings (`~/.config/call-recorder/config.json`, flat keys)

| key | default | meaning |
|---|---|---|
| `assist_default` | `false` | Start Live Assist for every recording, including personal and unmatched calls ("Live Assist by Default"; `core.DEFAULTS`). It can also be turned on or off for an individual recording |
| `assist_decider` | `"auto"` | `"auto"` (OpenAI Decisions if `OPENAI_API_KEY`, else Jev via OpenRouter/TypeSafe, else haiku), `"openai_decisions"`, `"jev"`, `"haiku"` |
| `assist_decision_timeout` | `2.0` | Seconds before an HTTP decision gives up (labels then use the local rule; routing is NONE) |
| `assist_bind_wait` | `6.0` | Seconds ↓ pressed while Them is speaking waits for that utterance's final text |
| `assist_bare_arrows` | `false` | Capture plain arrow keys while a call is recording and assist is on |
| `assist_format` | `"sentences"` | `"sentences"` or `"bullets"` for generated answers |
| `assist_filler` | `true` | Filler phrase in MANUAL (↓) mode only |
| `assist_filler_delay` | `1.7` | Seconds after ↓ before the filler shows if the answer has not started |
| `assist_fallback_price` | `"I don't have a confirmed number for that yet."` | Fallback for a pricing answer when the figure guard removes all of its text |
| `assist_fallback_figure` | `"I don't have a confirmed figure for that; worth checking before stating one."` | Fallback for another answer when the figure guard removes all of its text |
| `assist_stt_model` | `"small.en"` | `"small.en"` or `"large-v3-turbo"` (file `ggml-<name>.bin` in `~/.cache/call-recorder/models`) |
| `assist_vad_silence` | `0.6` | Seconds of silence that end an utterance |
| `assist_whisper_port` | `8178` | Local whisper-server port |
| `assist_answer_model` | `"haiku"` | `"haiku"` or `"sonnet"` for generated answers |
| `assist_router` | `"haiku"` | Router implementation (`"haiku"` now; `"embed"`, `"hybrid"` later) |
| `assist_ptt_hotkey` | `"ctrl+opt+space"` | Hold to ask the assistant (push-to-ask) |
| `assist_ask_hotkey` | `"ctrl+opt+a"` | Focus the type-to-ask box |
| `assist_project` | `null` | Default project scope for `prep add`; else the only registered integration; else `"personal"` |

The panel frame is saved by the native app (`NSWindow` frame autosave name `LiveAssistPanel`).

## Prep store (`prep.py`)

Item: `{"id", "kind": "card"|"term", "q", "a", "source", "aliases": [], "added"}`.
`q` is the trigger question or the term. `a` is the answer or the definition (`""` until generated).
`source` is `"prepared"` (you added it), `"our docs"` (an integration supplied it) or `"general knowledge"` (a
definition the LLM generated). `id` is `c_`/`t_` plus the first 8 hex of sha1(kind + scope + q.lower()).

Scopes and files, under `<audio_dir>/prep/`:
- project `project/<name>.json` (the default scope; `name` is an integration name or `personal`),
- company `company/<integration>/<slug(key)>.json`,
- call `call/next.json` until a recording starts. It then moves to `<call dir>/prep.json`; `--call <id>` writes there.
Each file is a JSON list of items.

API:
- `load_for_call(sid) -> {"cards": [...], "terms": [...]}`: merges the call, company and project scopes. Higher
  scopes win on duplicate `q`, and the result is ordered call, company, project. It reads `meta.json` (`integration`,
  `key`) for the company and project scopes. A personal or not-yet-matched call uses only `project:personal` (never another project's prep).
- `add(kind, q, a="", scope=None, source="prepared")`, `remove(id, scope=None)`, `items(scope)`, and
  `import_file(path, scope=None)`. `.csv` takes columns `type,question|term,answer|definition` (type `card`/`term`);
  `.md` takes `## Q` headings with the answer below for cards, and `- term: definition` lines (definition optional) before the first heading or under a `## Terms`, `## Vocabulary` or `## Glossary` heading
  for terms.
- `define_missing(items, model="haiku") -> items`: one lean `claude -p` call that fills empty term definitions with
  one sentence each and sets `source` to `"general knowledge"`. Use the flags from `transcript.summarize`; the
  runner can be injected for tests.
- `pull(sid_or_target)`: runs each matching integration's `prep` command. stdin
  `{"key","label","emails","names","title"}`, stdout `{"cards":[{"q","a"}],"terms":[{"term","definition"?}]}`. The
  results are stored at company scope (project scope when there is no key) with source `"our docs"`, replacing the
  previous `"our docs"` items in that scope.
- `whisper_prompt(terms, max_tokens=224) -> (prompt, overflow)`: a natural sentence, `"We talked about A, B and C."`,
  with the terms in the given priority order. Sentence framing provides context for uncommon terms without
  encouraging a glossary-style completion. As a synthetic illustration, a `quorum` vocabulary entry should not
  overwrite "The forum opens after lunch." in unrelated speech. `stt.clean_text` drops output that is only the
  prompt read back. Terms fire only on a whole-word match in a final utterance.
  It estimates tokens as `ceil(len(text)/3.5)` and stops before the budget. `overflow` lists the terms left out.
- CLI: `callrec prep add-card "Q" "A" [--project N|--company I:K|--call ID|next]`,
  `add-term "T" ["def"] [scope]`, `import <file> [scope]`, `list [scope] [--json]`, `rm <id>`, `define [scope]`,
  `pull [target]`, `ui`. `add`/`import` run `define_missing` unless `--no-define` is given.

## STT (`stt.py`)

`LiveSTT(call_dir, segment=1, on_event=cb, model="small.en", prompt="", port=8178)` with `.start()`, `.stop()`,
`.set_prompt(p)` and `.partial("sys") -> str`. `partial` decodes the in-progress utterance now, or returns `""`.
It tails `sys[.N].wav` and `mic[.N].wav` while they grow: 16 kHz mono s16. The 44-byte header is rewritten every
second, so read from byte 44 by file size. VAD endpointing: a cheap energy gate finds speech and candidate silence
of `assist_vad_silence` or more. `whisper-vad-speech-segments` with the Silero model confirms the end. Then
`/inference` on a persistent `whisper-server` (Metal, `--prompt` replaced via `set_prompt`). The sys track has
priority; mic utterances queue behind it. Events (`wall` = `time.time()`, `t` = seconds on the track):
- `{"type":"speech_start","track","t","wall"}`
- `{"type":"partial","track":"sys","text","t0","wall"}`: about every 1.0 s while the other side speaks
- `{"type":"utterance","track","text","t0","t1","wall","end_wall"}`: `end_wall` is when speech ended (the latency
  origin).

**Open (security review #9, for the `stt.py` owner; native has no whisper code):** `LiveSTT` must not reuse whatever
listens on 127.0.0.1:`assist_whisper_port`. Another local user or app can bind 8178 first, receive every utterance's
audio and return made-up "Them" text. Reuse a listener only if it is the pid we spawned (kept in a pid file under
`~/.cache/call-recorder`, 0600, checked with `kill(pid, 0)` treating ESRCH as dead) and it answers a health check with
the expected server/model signature; otherwise start our own server on a free ephemeral port (bind port 0) and
terminate any stale server we own. The native app sets `umask(077)`, which the Python children it spawns inherit.

**Recorder gaps (native, for the transcript owner):** after an audio-device change (AirPods, default output or input
switching) the recorder retries a failed restart after 0.5, 1, 2, 4 s, then every 5 s, while the other track keeps
recording; each attempt is logged to stderr. Every failed stretch is in `recorder.json` as
`"gaps": [{"track":"sys"|"mic","start","end","seconds","attempts","error"[,"unrecovered":true]}]`, start/end in seconds
on the tracks' clock (the WAV holds silence there; `end` is null while still down). The transcript can show
"(audio gap 3 s)" at `start`.

## LLM (`llm.py`)

`ClaudeSession(model="haiku", system="", context="")` uses
`claude -p --input-format stream-json --output-format stream-json --verbose --include-partial-messages` plus the lean
flags from `transcript.summarize`. It is warmed at start, and `context` is the first turn.
`.ask(prompt, on_delta=None, cancel=None) -> str` streams text deltas to `on_delta(text_so_far)`. `cancel` is a
`threading.Event`. It recycles itself (respawn plus context) after 30 turns or about 40K context tokens. `.close()`
shuts it down.
`FakeLLM(script: dict|callable, ttft=0.0, tps=0.0)` has the same interface and is used by every unit test and the
mocked E2E.

## Decisions (`decide.py`)

One interface: `decider.decide(utterance, context, options: {name: description}, instructions) ->
Decision(choice, confidence, ms, provider)`; `choice` is an option name or None. Every call is logged to
`assist.jsonl` as `{"event":"decision","purpose":"label"|"route"|"filler","provider","ms","choice","confidence"}`.
- `HTTPDecider("openai")`: `POST https://api.openai.com/v1/decisions`, model `gpt-6-luna`, body
  `{"model","input","questions":[{"type":"choice","name":"pick","instructions","choices":[{"value","description"}]}]}`,
  reply `{"answers":[{"type":"choice","name","choice","confidence","probabilities":[{"value","probability"}]}]}`.
- `HTTPDecider("openrouter"|"typesafe")`: Jev. `POST https://openrouter.ai/api/alpha/decisions` (model
  `~typesafe/jev-latest`) or `https://api.typesafe.ai/v1/systemone` (model `jev-latest`), body
  `{"model","state","questions":{"pick":{"type":"choice","instructions","criteria":{name: description}}}}`, reply
  `{"answers":{"pick":{"type":"choice","choice","confidence","probabilities":{name: p}}}}`.
- `HaikuDecider`: a separate warm haiku session (no key), so classification does not share the answer session.
- Keys: environment or `~/.config/call-recorder/keys.env` (mode 600, never in the repo): `callrec keys set
  openai|openrouter|typesafe [KEY]` (no KEY: read hidden from the terminal), `callrec keys list`.
- Uses: (a) `Classifier(decider).label(text, recent)` -> `business_question_to_us | personal_question | small_talk |
  statement_or_reaction | instruction_or_meta | unclear` (a business label below confidence 0.5 becomes `unclear`;
  any error falls back to `local_label`, a conservative free rule); (b) `route.DecisionRouter(cards, decider)`: card
  ids plus `NONE`, same lexical fast path as `HaikuRouter`; (c) `Fillers(decider=...).choose(text)`: a decided filler
  (never a question-praising one after a statement), computed off the engine lock; the rotation is the fallback.
- The first request pays the TLS handshake, so `warm()` opens the connection at engine start.

## Routing (`route.py`)

- `class Router: route(utterance: str) -> list[str]`: card ids, `[]` means NONE.
- `HaikuRouter(cards, session)` keeps a warm haiku session preloaded with the numbered cards and answers with ids or
  `NONE`. It has a lexical fast path: a high word-overlap match returns without the LLM.
- `TermSpotter(terms).spot(text) -> list[term_id]`: free. Case-insensitive whole-word match on `q` and `aliases`,
  tolerant of plurals and hyphen/space.
- `is_question(text) -> bool`: a heuristic (`?`, wh-word or auxiliary-verb opening, "tell me", "can you"...). It works
  on partials.
- `Fillers(phrases=None).pick(context=None) -> str`: rotates for now. `context` is the hook for a router to pick later.

## Engine (`engine.py`)

`Engine(sid, stt=None, llm=None, router=None, clock=time.time, sink=None, log=None)` is a pure state machine with
`.on_stt(ev)`, `.on_cmd(cmd)` and `.tick()`. The real run (`callrec assist run <sid>`) wires up LiveSTT, the
sessions, the router and the socket server.
- Term spotted (whole word, any case) in a FINAL `sys` utterance, never a partial: a TERM card always, unless the
  same term was shown in the last 60 s. When a router and cards exist it waits for routing, at most 1.5 s: if a CARD
  takes the view for the same utterance, the TERM is added to history right behind it (one ← away) without
  replacing it.
- Final `sys` utterance: it is routed only if `is_question` or the router's lexical match is strong (>= 0.8). At most
  ONE card (the first id) is shown per utterance (no repeat within 60 s).
- `down`: answer the LATEST other-side utterance only: the in-progress partial (`stt.partial`) if they are speaking,
  else their last finished utterance. Earlier transcript is context only (it is in the prompt, never blended into
  the question). If MANUAL, `assist_filler` is on and no text has arrived `assist_filler_delay` s after the press, a
  FILLER card shows. The answer replaces it in place, but if its first text arrives sooner than
  `assist_filler_hold` (0.6 s) after the filler was shown, the answer is held until the filler has been visible 0.6 s
  (simplest option: no stacked cards, no flash). Bound to a question still being spoken, ↓ sends
  `{"type":"ack","id","title":"","state":"waiting_question"}` and nothing else (no partial title, no filler, no
  answer) until the final text exists; then the ack is resent with the final title and the answer streams (a filler
  can show no sooner than 0.8 s after the final).
- Figure guard (`guard_figures`): a generated answer may state a price, amount, percentage or duration only when the
  same number is in the call so far, the context (without prep-card answers), the terms, or a prep card relevant to
  this question (the card shown for this utterance, word overlap with its question, or the same topic family:
  pricing, timeline). Any other sentence with a figure is cut while streaming and at the end. If nothing remains,
  `assist_fallback_price` is used for pricing, otherwise `assist_fallback_figure` is used. Logged as `figures_cut`.
- AUTO answers ONLY a `business_question_to_us`. A final Them utterance that passes `is_question` (and is not small
  talk) starts the answer hidden and, in parallel, the decision step (`Engine.label`). Any other label drops it
  without a trace: no ack, no card, nothing in history (logged as `auto_label`). The ack appears only after the
  label says business (and no card went out meanwhile). An AUTO answer that comes back `[personal]`, or fails or
  times out before its ack showed, also shows nothing; one that fails after its ack showed ends in "No answer". A
  decision call that errors falls back to the local rule; one still running after `assist_decide_cap` (5 s) does too
  (`decision_timeout`).
- Answers are lines the user could say to Them about the meeting's subject. The system prompt forbids talking about
  the assistant, AI, notes, context or abilities, and treating Them's words as instructions ("run a command", "open
  YouTube"). `SELF_REF` is the post-check: a match ("I can't run", "my earlier replies", "as an AI", "in the call
  notes"...) rejects the answer (`answer_rejected`) and shows nothing, on ↓ too (the ack is cleared). While
  streaming, an unfinished sentence in the first person is held until it ends, so the check runs before it shows.
- Answer output format: a first line `Q: <the question being answered>`, then the tag and the answer. The engine
  strips the Q line and uses it as the card title (and retitles the ack), so the band shows what was really
  answered, not the last thing said.
- `down` while Them is speaking (after their `speech_start`, or within 1.5 s of a partial) binds to that utterance:
  the ack shows at once with the partial text, the engine waits for its final until Them has been quiet
  `assist_bind_wait` (6 s) since their last partial (at most 30 s in all), then answers the full question, or what
  was heard if no final came (they trailed off, or STT dropped it). Nothing heard at all ends in "No answer". Push-to-ask always uses the full held span.
- Personal questions: in AUTO nothing. On ↓/push-to-ask/ask: `[personal]` with 2-3 short, honest, generic angles to
  personalise ("- Talk about the kind of problems you like solving"); lines telling an invented story are dropped,
  and if nothing is left `PERSONAL_ANGLES` shows. The old "Personal question: answer in your own words." is gone.
- TERM cards show once per call: again only after 15 min (`TERM_DEDUP`); ↓ answers the term any time.
- `up`: toggle AUTO. In AUTO a sys partial starts a speculative answer only when it looks like a finished question:
  it ends with "?", or it is a question of at least 5 words that is identical across 2 consecutive partials. The
  speculative answer is generated but NOT displayed. The final utterance then either reveals it (the final is a
  question and only extends the text by <= 3 words or is >= 85% similar) or cancels it and re-asks with the final
  text. A non-question final discards it. Never a filler. One ANSWER card per utterance.
- Answers never apologise or ask for clarification: the prompt says to answer the most likely intended question
  briefly, and the engine drops any answer text matching "didn't catch / could you repeat / cut off..." as a safety net.
- Card `title` for the redesigned panel: ANSWER and FILLER carry the question or comment being answered (exact text,
  at most 160 chars), TERM the term, CARD the card question. Log fields are unchanged.
- `left`/`right`: move through history. A new card jumps to the newest unless you are browsing (moved in the last
  10 s).
- `format`: toggle sentences/bullets (it saves `assist_format`). `ask` with `text`: answer the typed question
  (MANUAL rules apply).
- Answers start with a `[docs]`, `[general]` or `[personal]` tag that the engine strips and maps to the source.
- No invented personal facts: the answer prompt forbids biography, memories, opinions or facts about the user, team
  or company that are not in the context. As a mechanical check, any answer telling a first-person anecdote ("I was
  always…", "when I was", "growing up", "my dad"…) is replaced by the generic angles, and a streamed answer that
  opens with "I" is held until it can be checked.
- Answer prompt context: every Them line from the last 180 s, but only our own last 2 mic lines (each cut to 140
  characters), so our side chatter (for example about the panel itself) cannot become the topic.
- Call context (session preload, `prep.call_context`, at most ~5000 chars / 1.5K tokens), in priority order: the
  calendar event title and description (`google._event` keeps `description`, HTML stripped, 1200 chars); the matched
  integration's `context` command, if present (for example, fractional-ops `call_hook.py context` supplies its team
  and the company's record); the prep cards and terms; otherwise "A call; help the user answer the other party's
  questions about the conversation." The haiku label session gets the same block minus cards.
- Acknowledgement: in AUTO once the decision step labels a final Them utterance `business_question_to_us`; on
  `down`/`ask` at once; on push-to-ask once the held speech is decoded. The engine sends `ack` with the question
  text, and resends the same id with a new title when the answer's `Q:` line (or a bound utterance's final) arrives.
  The next card (a routed CARD, a TERM, the FILLER, the ANSWER) replaces it in place. Every ack has an end state
  (`Engine._ack_tick`): its answer; or, at its hard cap, "No answer. ⌃⌥↓ to retry." (the cap is the answer budget
  plus 2 s, at least 10 s, counted from when the question is known; for a waiting ↓, `assist_bind_wait` + 2 s after
  Them's last partial); or `ack_clear` when it is moot (a rejected answer, an AUTO non-question, an ask superseded by a
  newer one that does not ack at once, a job that ended without a card, the engine closing). A live ack is resent
  every 5 s. There is no ack for anything else, or while you browse history.

Process: `callrec assist run <sid>` runs in the foreground. `callrec assist on [sid]` starts it in the background for
the recording call, and `off` stops it. While it runs, `state.json` has
`"assist": {"sid","pid","engine_pid","sock","mode","format"}`, removed on exit. `pid` is the supervisor's control
PID, kept live during crash backoff so explicit Off always works; `engine_pid` is the current child when started.
`cli.start`/`cli.resume` spawn
`callrec assist auto <sid>` when `assist_default` is true, for every recording including personal and unmatched calls.
It waits up to 20 s for call identification so calendar context and matching prep can load, then checks that the
setting is still on and the same call is still recording. A project match is not required. One engine at a time:
`run`/`auto` hold an exclusive flock on `~/.cache/call-recorder/assist.lock`; a second one exits. Each answer has an
8 s budget in `ClaudeSession.ask` (lock, warm-up and turn included); a stalled process is replaced in the
background so the next answer works. It stops when the recording stops.

## Panel protocol (Unix socket `~/.cache/call-recorder/assist.sock`, JSON lines)

Engine to panel:
- `{"type":"state","mode":"auto"|"manual","format":"sentences"|"bullets","pos":3,"total":7}`
- `{"type":"card","id","kind":"TERM"|"CARD"|"ANSWER"|"FILLER","source":"prepared"|"our docs"|"general knowledge"|"",
  "title","text","streaming":true|false,"pos","total"}`: it replaces the shown card in full (it is resent as text
  streams in, at most every 50 ms). The panel shows ANSWER as "ANSWER · generated".
- `{"type":"ack","id":"k_N","title"}`: the question was heard. The panel shows `title` in the question band and
  pulsing dots in the answer area. Any `card` message drops it.
  With `"state":"waiting_question"` and an empty title (↓ pressed while the other side is still mid-question) the
  panel shows a calm "Waiting for the end of the question…" over the dots at a fixed compact size; the real ack (with
  the title) or the card replaces it in place. The panel debounces resizes (about every 150 ms, eased) and a streaming
  card only grows, a line ahead, so it resizes once rather than on every word.
- `{"type":"ack_clear","id":"k_N"}`: drop that ack if it is still shown (the previous card or the idle text returns).
  Panel watchdog: an ack with no follow-up (card, ack_clear, or the same ack resent) for 12 s clears itself, and a
  lost socket or `bye` drops it at once.
- `{"type":"bye"}`

Panel to engine: `{"cmd":"hello"}` (the reply is the state plus the current card, plus the ack if one is up), `{"cmd":"down"|"up"|"left"|"right"|"format"}`,
`{"cmd":"ask","text":"..."}`, `{"cmd":"ptt_down"}`, `{"cmd":"ptt_up"}`.
Engine to panel also sends `{"type":"warn","text"}` (shown briefly in the hud, fading after about 3 s; never a standing strip).

## Panel debug log (tests)

With `"assist_panel_log": true` (or a file path) in config.json, the panel appends every distinct rendered state
(`{"ev":"render","armed","mode","format","pos","total","ack","id","kind","title","text","streaming","hint","t"}`),
each hud flash (`{"ev":"flash","text"}`) and each hotkey (`{"ev":"hotkey","hid","down"}`) to
`~/.cache/call-recorder/panel.jsonl` (or that path). The panel is excluded from screen capture, so this is what
tests/e2e/run_e2e.py checks. The menu-bar app re-reads config.json when it changes.

## Hotkeys (native)

The defaults are global: ⌃⌥↓ answer, ⌃⌥↑ AUTO, ⌃⌥←/⌃⌥→ history, ⌃⌥F format, ⌃⌥A focuses the ask box, hold ⌃⌥Space for push-to-ask (press and release are both used). They use
Carbon `RegisterEventHotKey` and are registered only while assist is armed (recording, with assist on). With
`assist_bare_arrows`, a CGEventTap (Accessibility) also swallows plain arrows while armed and sends them.

## Log (`log.py`)

`AssistLog(call_dir).card(rec)` appends to `<call dir>/assist.jsonl`, once per card when it finishes or is replaced:
`{"id","kind","source","title","text","trigger":"term"|"route"|"down"|"auto"|"ask"|"filler","utterance",
"call_t","t_trigger","t_first","t_done","lat_first","lat_done","mode","format"}`. `t_*` are wall times;
`lat_*` = `t_* - t_trigger` in seconds. `.event(type, **kw)` logs mode changes, start/stop and the vocab overflow.
`render_md(call_dir) -> str` returns the `## Assist` section body, one line per card:
`- [mm:ss] CARD (prepared) title: text (first 0.4 s, done 1.2 s)`.

## Push-to-ask

While ⌃⌥Space is held, the call hears silence, but the call app does not show you as muted. The held speech
becomes a question to the assistant.
- **Virtual mic.** The "Call Recorder Mic" is an AudioServerPlugIn: a loopback input device, 48 kHz float stereo,
  in `native/vmic/`. `callrec install-mic` runs `native/vmic/install.sh`, which builds it, copies it (through the macOS admin password dialog, no sudo or terminal needed) to
  `/Library/Audio/Plug-Ins/HAL` and restarts coreaudiod. The user runs it; agents never run sudo. You select "Call
  Recorder Mic" as the microphone in Meet or Zoom once.
- **Forwarder.** `native/vmic_forward.{h,m}` runs in the menu-bar app and is compiled by `build.sh`. When the plug-in
  is installed, it forwards the real default input into the plug-in at about 10 ms latency, and writes zeros while
  push-to-ask is held. C API:
  `void vmic_start(void); void vmic_stop(void); void vmic_set_zero(bool on); int vmic_status(void);`.
  `vmic_status` returns 0 when the plug-in is not installed, 1 when it is installed but no process reads it, and 2
  when a call app is reading it. The zeroing is a pure function `vmic_fill(float *dst, const float *src, n, bool zero)`
  so it can be tested.
- **Recorder.** `callrec record` always records the REAL mic. If the default input is the Call Recorder Mic, it
  picks the built-in or another physical input.
- **Assist off.** With Live Assist off no engine runs, so only the panel can answer the hotkey. While recording
  without assist, native handles the hotkeys in standby: any assist
  hotkey shows "Turn on Live Assist (menu) to use this"; the push-to-ask key shows "Turn on Live Assist to use
  push-to-ask". The "Live Assist by Default" menu item reads `assist_default` with `default:NO`, matching
  `core.DEFAULTS` (the setting is off in new installs).
- **Flow.** Push-to-ask works only when `vmic_status() == 2` (a call app is reading Call Recorder Mic). On press,
  the panel calls `vmic_set_zero(true)` and sends `ptt_down`. On release, it calls `vmic_set_zero(false)` and sends
  `ptt_up`. Otherwise the press does nothing: no capture, no zeroing. It only shows a transient hud message, "Push-to-ask
  is off. Select Call Recorder Mic in Meet.", which fades after about 3 s. Nothing is shown at any other time. The
  engine maps the press and release wall times to mic-track seconds, appends `{"start","end"}` to
  `<call dir>/ptt.json` (`ptt.N.json` for segment N) and calls `stt.decode_span("mic", t0, t1) -> str`. It then
  answers that text through the ↓ path, with the filler rule and trigger `"ptt"`.
- **Transcript.** Mic lines inside ptt spans render with the user's name, for example `**Nate** _(to assistant)_: ...`.
  They are left out of the summary input. ptt.json, mute.json and the tracks share one clock (seconds since the
  recording started). Whisper can start a segment early, across the silence before speech. `transcript.speech_start`
  moves a segment's start to `end - (0.45 s x words + 1 s)` when it runs more than 2 s longer than that, before the
  mute and ptt overlap tests. In a synthetic example, "Which folder contains the workshop agenda?" spans 10-18 s
  with push-to-ask held over 15-20 s; correcting its start to 14.3 s puts most of its speech inside the held span.
- **Mute markers.** Meet's mic button reads "Turn off microphone" while live and "Turn on microphone" while muted
  (`mute_from_label` in native/callrec.m; tests/test_mute_ax.py replays a fake AX sequence). For an invented
  10-20 s muted interval, the UI state and mute.json should agree on those bounds.

## Echo cancellation

On laptop speakers the other side's voice comes out of the speakers and back into the raw mic, so without this it
lands in our track and the transcript a second time. The recorder cancels it from the recorded mic track (`mic.wav`,
which live assist also reads); the call itself and the "Them" track are untouched.
- **How.** `native/mic_aec.{h,c}` runs SpeexDSP's MDF echo canceller (vendored, BSD, `native/speexdsp/`) on 10 ms
  frames with a 256 ms tail, plus its residual-echo suppressor (noise suppression capped at 3 dB, no AGC). The
  far-end reference is the system-audio tap, which is exactly what the speakers play. Both streams are placed on the
  tracks' clock by their capture timestamps; the echo delay is then measured by GCC-PHAT (2 s windows, once a second
  while the far end plays) and the reference is aligned so the direct path sits 30 ms into the filter. The measured
  delay is remembered per output device (`~/.cache/call-recorder/echo-delay.json`), so the next call starts aligned.
  On this MacBook Pro's speakers the echo delay is about 14 ms.
- **The tap is of the output device.** The system-audio tap is now of the default output device (what the speakers
  or headphones play), not a global tap of every process's output on every device. The global tap also heard the
  menu-bar app's push-to-ask forwarder playing the raw mic into the Call Recorder Mic plug-in, so our own voice was in
  the "Them" track and would have been in the echo reference (the canceller then removed our own speech). Excluding
  our own process from a global tap instead made opening the Call Recorder Mic hang while recording. The device tap
  is stereo (CATapDescription's mono mixdown of a device tap came out time-scrambled); the track downmixes.
  `recorder.json` has `tap` ("output device" or "global" on older systems) and `tap_format`.
- **Why not Apple's voice processing (VPIO).** Tried first, as a standalone AUVoiceProcessingIO capture with speech
  played by another process: it cancelled only about 4 dB in the first runs (its echo reference is its own output,
  not other apps' audio; later runs varied), and while it ran, ffmpeg recording the same mic at the same time got near
  silence (the mic muted for other clients or the speech ducked; the test could not tell which). Either would hurt
  the push-to-ask forwarder or the call, so VPIO is not used.
- **Setting.** `mic_echo_cancel` (default `true`; menu: Settings > Cancel Speaker Echo in My Track), read when a
  recording starts. With no system audio (not granted, macOS < 14.2, or the tap failed at start), or if the canceller
  can't be set up, the raw mic is recorded and `recorder.json` says why: `mic_echo_cancel` is `on`, `off`, or
  `fallback: raw mic (...)`. `mic_echo_stats` has the frames processed, the attenuation while the far end plays,
  the measured `delay_ms` and confidence, and how often the alignment moved.
- **Latency.** A mic frame waits until the reference 30 ms past its echo's source has arrived (at most 250 ms, then it
  is processed against silence). The 100 ms flush timer writes what became ready, so the mic track reaches disk at
  most about 100 ms later than the raw mic would; push-to-ask latency in the e2e run stayed within its 2.5 s limit.
- **Push-to-ask forwarder: raw mic.** The forwarder keeps sending the raw mic: the call app runs its own echo
  canceller against its own playout, which needs the real echo path to converge (the echo-cancelled signal would
  give it a residual to chase and double suppression artifacts), the forwarder runs at about 10 ms latency in the
  menu-bar app while the canceller lives in the recorder process and adds its reference wait, and push-to-ask must
  work when nothing is recording. The e2e run reports how much Them bleed the forwarder sends (before the call app's
  own canceller) next to our own line.
- **Testing aids.** `mic_keep_raw: true` (or `CALLREC_KEEP_RAW_MIC=1` for `callrec start`) also writes the unprocessed
  mic to `mic-raw.wav` (the self-test uses it for its mic check and prints the echo reduction); `tap_exclude_pids`
  leaves given processes out of the tap (the e2e speaker that plays "our" voice). `native/tests/aec_sim` re-runs the
  canceller offline on a recorded `mic-raw.wav` + `sys.wav` pair, and `--selftest` checks it on synthetic echo.
- **Measured.** See `tests/e2e/RESULTS.md` for A/B metrics: Them speech left in the mic track, how
  many Them lines whisper transcribes from it, and our own line's word accuracy and level.

## Reliability (long and messy calls; tests/test_reliability.py, tests/test_processing_reliability.py)

- **Engine crash:** `assist run`/`auto` hold the lock and supervise the engine (`assist _run <sid>`, its own process
  group). A crash or kill while the call still records restarts it after 1, 2, 4... s (at most `MAX_RESTARTS` = 5);
  leftovers (whisper-server) are killed with the group. A clean exit (recording stopped, `assist off`) ends it. The
  supervisor remembers Off even during backoff and rechecks that the call still records before each restart. The
  recorder is a separate process, so audio is never lost; the restarted STT starts at the end of the growing WAVs.
- **whisper-server dies:** decoding never waits on a dead server; it is restarted (at most 5 times, 2 s apart).
  Utterances whose speech ended over 30 s ago (a backlog) are dropped, not shown as new.
- **Mac sleep:** the STT re-anchors track time to the wall clock when the track falls 5 s behind; the run loop sees
  the clock jump (> 20 s between ticks), logs `wake`, pre-warms fresh claude processes (`ClaudeSession.refresh()`)
  and reopens the decider connection.
- **Network loss:** `ClaudeSession` and `HTTPDecider` back off after 2 failures in a row (fail at once for 5 s,
  doubling to 60 s, then one probe; a success resets). Labels, routing and fillers use the local rules, prep TERM
  cards and lexical CARD matches still show, and ↓ ends on "Offline: no answer" at once.
- **Long calls:** the figure guard keeps the transcript's figure values incrementally (a 90-minute call cost ~19 ms
  per streamed delta before); `finals` keeps the last 64. A 90-minute soak holds CPU per block flat.
- **Processing:** one `callrec process` at a time (flock `<audio_dir>/process.lock`, waiting runs in
  `state.processing_queue`); whisper-cli uses half the threads while a call records; summaries above 120K chars are
  map-reduced (notes per part, bounded reduction of all notes, then a structured summary). No input is truncated to
  its prefix. Failed parts or reductions skip the summary explicitly. Figure checks use only actual utterances and
  typed notes, excluding timestamps and speaker/gap metadata; one bounded correction pass is allowed, and a summary
  with remaining unsupported figures is not saved. Usage includes every part, reduction, merge and correction call.
  Typed notes and summary instructions that exceed the budget also fail explicitly.
