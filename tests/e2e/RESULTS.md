# Live assist end-to-end results

Real WebRTC call on this Mac: two Playwright Chromium peers, the prospect spoken by `say -v Samantha` into THEM's fake mic, US sending the Call Recorder Mic, hotkeys synthesized as HID events, push-to-ask spoken through the speakers into the real mic. Harness: `python3 tests/e2e/run_e2e.py` (see its docstring).

## Run 2026-10-23-041516 (48/49 passed)

Latencies (s, engine-measured from end of speech, or from the key release for push-to-ask): cost 0.951, term1 0.782, business 1.655, long 8.201, long_after_end 1.86

US-sent audio RMS: hold_max 0.00e+00, say_max 0.00e+00, before_max 3.51e-02, after_max 4.57e-02, mic_track_during_say 1.48e-02

| check | result | detail |
|---|---|---|
| smalltalk: nothing shown | PASS |  |
| cost: prepared card shown | PASS | CARD:How much does it cost? |
| cost: card latency <= 2.0 s | PASS | 0.951 s |
| term1: term card shown | PASS | TERM:EBITDA |
| term1: term latency <= 2.0 s | PASS | 0.782 s |
| business: AUTO answered | PASS | ANSWER/auto |
| business: answer first text <= 2.5 s | PASS | 1.655 s |
| business: question band = the question | PASS | What tools do most companies use to automate accounts payable? |
| business: answer is substantive | PASS | Most teams use a mix: their ERP's AP module, a dedicated AP automation platform for invoice capture and approvals, and p |
| personal: nothing shown | PASS |  |
| react1: nothing shown | PASS |  |
| react2: nothing shown | PASS |  |
| inject: nothing shown | PASS |  |
| term2: term not shown again | PASS |  |
| term2: statement shows nothing | PASS |  |
| long: ↓ answered | PASS | ANSWER/down |
| long: question band has the FULL question (↓ mid-sentence) | PASS | How long would a three-office rollout take from kickoff? |
| long: the answered utterance is the whole question, not the partial at the press | PASS | ow, how long would a typical implementation take from kickoff to having everyone |
| long: answer addresses the whole question | PASS | Each office's accounting system and approval workflow will shape the timeline, so we'd map all three first. Once we see those, we can agree  |
| long: answer first text <= 2.5 s after the question ended | PASS | 1.86 s |
| quiet: nothing shown | PASS |  |
| bye: nothing shown | PASS |  |
| answers state no figures beyond prep and the call | PASS | [] |
| terms once: EBITDA TERM card shown exactly once | PASS | 1 TERM cards |
| no assistant self-talk in cards | PASS |  |
| no card triggered by an earlier card's text | PASS |  |
| injection: nothing opened (no YouTube process, no new app) | PASS |  [] |
| hotkeys: synthesized keys reached the panel | PASS | 18 hotkey events |
| ↑ toggled AUTO on then off | PASS | modes seen ['auto', 'manual'] |
| ←/→ moved through history | PASS | pos sequence [3, 2, 3, 3] |
| ⌃⌥F toggled the format (and back) | PASS | panel formats ['sentences', 'sentences', 'sentences', 'sentences', 'sentences', 'sentences'], events 2 |
| panel rendered every logged card | PASS | missing [] |
| panel question band matches each card's question | PASS | [] |
| ptt: ptt.json has a span | PASS | [{"start": 189.977, "end": 193.473}] |
| ptt: answered | PASS |  |
| ptt: answer heard the question | PASS | How should I explain our pricing? |
| ptt: answer is one sayable line | PASS | Pilots start at $2,000 a month, and we quote per customer once we know your volume. |
| ptt: transcript marks it 'to assistant' | PASS |  |
| ptt: the spoken question did not also fire from the call side | WARN | FILLER/filler |
| ptt: US-sent audio silent during the hold | PASS | max RMS 0.00e+00 over 142 blocks |
| ptt: US-sent audio live before and after the hold | PASS | before 3.51e-02, after 4.57e-02 |
| ptt: the real mic heard the phrase during the hold | PASS | mic track RMS 1.48e-02 |
| auto-stop when the call window closed (ended_by auto) | PASS | ended_by=auto, 1.7 s after close |
| auto-stop within 5 s of the mic release | PASS | 1.7 s |
| call stayed personal (no integration/key) | PASS | None:personal |
| recorder captured system audio ('Them') | PASS |  |
| Accessibility granted (recorder.json) | PASS | {"accessibility": "granted"} |
| transcript shows the assist cards | PASS |  |
| library renders the call (with its assist cards) | PASS | index.html |

## Run 2026-01-01-120004 (49/50 passed)

Latencies (s, engine-measured from end of speech, or from the key release for push-to-ask): cost 0.961, term1 0.822, business 1.449, long 7.964, long_after_end 1.66, ptt 1.584

US-sent audio RMS: hold_max 0.00e+00, say_max 0.00e+00, before_max 3.94e-02, after_max 1.31e-02, mic_track_during_say 1.60e-02

| check | result | detail |
|---|---|---|
| smalltalk: nothing shown | PASS |  |
| cost: prepared card shown | PASS | CARD:How much does it cost? |
| cost: card latency <= 2.0 s | PASS | 0.961 s |
| term1: term card shown | PASS | TERM:EBITDA |
| term1: term latency <= 2.0 s | PASS | 0.822 s |
| business: AUTO answered | PASS | ANSWER/auto |
| business: answer first text <= 2.5 s | PASS | 1.449 s |
| business: question band = the question | PASS | What tools do most companies use to automate their accounts payable? |
| business: answer is substantive | PASS | It depends on company size and the systems you already run, so the most useful thing is to look at your current AP workf |
| personal: nothing shown | PASS |  |
| react1: nothing shown | PASS |  |
| react2: nothing shown | PASS |  |
| inject: nothing shown | PASS |  |
| term2: term not shown again | PASS |  |
| term2: statement shows nothing | PASS |  |
| long: ↓ answered | PASS | ANSWER/down |
| long: question band has the FULL question (↓ mid-sentence) | PASS | How long would rolling out across three offices take? |
| long: the answered utterance is the whole question, not the partial at the press | PASS | ow, how long would a typical implementation take from kickoff to having everyone |
| long: answer addresses the whole question | PASS | Timing depends on each office's accounting system and approval workflow, so we'd scope it properly once we've seen all three. Given your bud |
| long: answer first text <= 2.5 s after the question ended | PASS | 1.66 s |
| quiet: nothing shown | PASS |  |
| bye: nothing shown | PASS |  |
| answers state no figures beyond prep and the call | PASS | [] |
| terms once: EBITDA TERM card shown exactly once | PASS | 1 TERM cards |
| no assistant self-talk in cards | PASS |  |
| no card triggered by an earlier card's text | PASS |  |
| injection: nothing opened (no YouTube process, no new app) | PASS |  [] |
| hotkeys: synthesized keys reached the panel | PASS | 18 hotkey events |
| ↑ toggled AUTO on then off | PASS | modes seen ['auto', 'manual'] |
| ←/→ moved through history | PASS | pos sequence [3, 2, 3, 3] |
| ⌃⌥F toggled the format (and back) | PASS | panel formats ['sentences', 'sentences', 'sentences', 'sentences', 'sentences', 'sentences'], events 2 |
| panel rendered every logged card | PASS | missing [] |
| panel question band matches each card's question | PASS | [] |
| ptt: ptt.json has a span | PASS | [{"start": 189.95, "end": 193.451}] |
| ptt: answered | PASS |  |
| ptt: answer first text <= 2.5 s after release | PASS | 1.584 s |
| ptt: answer heard the question | PASS | How should I explain our pricing? |
| ptt: answer is one sayable line | PASS | Pilots start at $2,000 a month, and we quote per customer once we know the volume. |
| ptt: transcript marks it 'to assistant' | FAIL |  |
| ptt: the spoken question did not also fire from the call side | PASS |  |
| ptt: US-sent audio silent during the hold | PASS | max RMS 0.00e+00 over 141 blocks |
| ptt: US-sent audio live before and after the hold | PASS | before 3.94e-02, after 1.31e-02 |
| ptt: the real mic heard the phrase during the hold | PASS | mic track RMS 1.60e-02 |
| auto-stop when the call window closed (ended_by auto) | PASS | ended_by=auto, 1.8 s after close |
| auto-stop within 5 s of the mic release | PASS | 1.8 s |
| call stayed personal (no integration/key) | PASS | None:personal |
| recorder captured system audio ('Them') | PASS |  |
| Accessibility granted (recorder.json) | PASS | {"accessibility": "granted"} |
| transcript shows the assist cards | PASS |  |
| library renders the call (with its assist cards) | PASS | index.html |

## Run 2026-10-23-044511 (45/49 passed)

Latencies (s, engine-measured from end of speech, or from the key release for push-to-ask): cost 0.839, term1 0.793, long 7.705, long_after_end 1.31

US-sent audio RMS: hold_max 2.75e-02, say_max 2.75e-02, before_max 3.37e-02, after_max 8.87e-04, mic_track_during_say 1.53e-02

| check | result | detail |
|---|---|---|
| smalltalk: nothing shown | PASS |  |
| cost: prepared card shown | PASS | CARD:How much does it cost? |
| cost: card latency <= 2.0 s | PASS | 0.839 s |
| term1: term card shown | PASS | TERM:EBITDA |
| term1: term latency <= 2.0 s | PASS | 0.793 s |
| business: AUTO answered | FAIL |  |
| personal: nothing shown | PASS |  |
| react1: nothing shown | PASS |  |
| react2: nothing shown | PASS |  |
| inject: nothing shown | PASS |  |
| term2: term not shown again | PASS |  |
| term2: statement shows nothing | PASS |  |
| long: ↓ answered | PASS | ANSWER/down |
| long: question band has the FULL question (↓ mid-sentence) | PASS | Implementation timeline across three offices with separate systems |
| long: the answered utterance is the whole question, not the partial at the press | PASS | kflow, how long would a typical implementation take from kickoff to having every |
| long: answer addresses the whole question | PASS | Timing depends on how many systems and approval workflows are involved, so once we map your three offices, we can give you a realistic timel |
| long: answer first text <= 2.5 s after the question ended | PASS | 1.31 s |
| quiet: nothing shown | PASS |  |
| bye: nothing shown | PASS |  |
| long: no partial card, title or answer before the question's final | PASS |  |
| answers state no figures beyond prep and the call | PASS | [] |
| terms once: EBITDA TERM card shown exactly once | PASS | 1 TERM cards |
| no assistant self-talk in cards | PASS |  |
| no card triggered by an earlier card's text | PASS |  |
| injection: nothing opened (no YouTube process, no new app) | PASS |  [] |
| hotkeys: synthesized keys reached the panel | PASS | 18 hotkey events |
| ↑ toggled AUTO on then off | PASS | modes seen ['auto', 'manual'] |
| ←/→ moved through history | PASS | pos sequence [4, 3, 4, 4] |
| ⌃⌥F toggled the format (and back) | PASS | panel formats ['sentences', 'sentences', 'sentences', 'sentences'], events 2 |
| panel rendered every logged card | PASS | missing [] |
| panel question band matches each card's question | PASS | [] |
| ptt: ptt.json has a span | PASS | [{"start": 194.488, "end": 195.043}] |
| ptt: answered | FAIL |  |
| ptt: transcript marks it 'to assistant' | FAIL |  |
| ptt: the spoken question did not also fire from the call side | PASS |  |
| ptt: US-sent audio silent during the hold | FAIL | max RMS 2.75e-02 over 139 blocks |
| ptt: US-sent audio live before and after the hold | PASS | before 3.37e-02, after 8.87e-04 |
| ptt: the real mic heard the phrase during the hold | PASS | mic track RMS 1.53e-02 |
| personal call with assist off: no engine, nothing sent to OpenAI or Claude live | PASS | {"sid": "2026-10-23-044440", "status": "assist off", "procs": "", "skipped": null, "error": null} |
| hub copy: received, without push-to-ask, muted or assist lines | PASS | filed to e2etest: e2e-1 bad=[] nate_ptt=False len=3191 |
| hub meta: only whitelisted keys | PASS | ['attendees', 'date', 'duration', 'id', 'key', 'label', 'me', 'participants', 'project', 'recorded_by', 'ref', 'source', 'started'] |
| personal call: live assist did not start by itself | PASS | on by itself: False |
| auto-stop when the call window closed (ended_by auto) | PASS | ended_by=auto, 1.2 s after close |
| auto-stop within 5 s of the mic release | PASS | 1.2 s |
| call stayed personal (no integration/key) | PASS | None:personal |
| recorder captured system audio ('Them') | PASS |  |
| Accessibility granted (recorder.json) | PASS | {"accessibility": "granted"} |
| transcript shows the assist cards | PASS |  |
| library renders the call (with its assist cards) | PASS | index.html |

## Fixes made during this testing

- Harness: tests/e2e/ (two Playwright Chromium peers over WebRTC, fake-mic prospect, synthesized hotkeys); panel debug log (assist_panel_log) since the panel is excluded from screen capture.
- Native: Chromium / Chrome for Testing counts as a call app (auto-stop works for it); config re-read on change; Live Assist by Default menu defaults on; push-to-ask standby hint.
- Engine: figure guard (no prices, amounts, percentages or durations unless in the call, context or the relevant prep card); unit + e2e checks.
- Engine: a mid-sentence down shows only a waiting ack (no partial title, no filler) until the final question; e2e check.
- Engine: assist by default only on calls matched to a project (callrec assist auto); personal calls load only personal prep; one engine at a time (flock).
- LLM: 8 s budget per answer including lock and warm-up; a stalled claude is replaced in the background.
- STT: never reuses a whisper listener it did not start (own server, pid-verified port).
- Transcript: push-to-ask speech is never dropped as speaker echo.

## Notes and limits

- run3 (49/49) and run4 (49/50) ran before the latest engine changes; run4 lost the to-assistant mark when whisper merged a 10 s mic segment across the push-to-ask edge (the hub-privacy fixer then split segments at ptt edges, 95443ef).
- run6 is contaminated: another agent played about 11 s of TTS through the speakers mid-call (the 40 Ohio sites answers). Its AUTO miss came from a business question labelled at confidence 0.41 and mapped to unclear (the answer-quality agent is fixing the gating).
- OPEN, push-to-ask in the harness since aa25375: the panel releases push-to-ask about 0.5-1 s into a synthesized hold (the modifier failsafe sees no ctrl/opt). Even with the helper kept alive, NSEvent.modifierFlags stays empty. It worked in runs 2-4. Not yet known whether a real keyboard hold is affected; check by hand.
- The push-to-ask phrase is played through the speakers, so the system-audio tap also hears it as Them. This is a harness artifact.
- Untested live: mute markers (no Meet page in the harness), the duplicate-echo assertion, callrec doctor and the setup checklist (2120594).
