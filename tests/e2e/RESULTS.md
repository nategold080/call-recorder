# Live assist end-to-end results

Real WebRTC call on this Mac: two Playwright Chromium peers, the prospect spoken by `say -v Samantha` into THEM's fake mic, US sending the Call Recorder Mic, hotkeys synthesized as HID events, push-to-ask and our own line played through the speakers into the real mic by a helper the system-audio tap leaves out; the raw mic is kept (mic-raw.wav) so mic echo cancellation is measured A/B on the same call. Harness: `python3 tests/e2e/run_e2e.py` (see its docstring).

## Final check, 2026-10-23 (main at dc742a9, app installed from it)

| area | result |
|---|---|
| Python unit tests (`tests/test_*.py`, 15 files incl. test_mute_ax) | all pass |
| Native tests (`native/tests/run.sh`: unit, AEC selftest, device-change harness) | all pass |
| `callrec doctor` on the installed app | every item ok ("Ready") |
| `callrec selftest` (5 s, speakers) | PASSED; mic echo cancellation on |
| Library build (`callrec library`) | ok |
| Full e2e, run 104531 | 62/63; the one miss is the business answer's latency (3.64 s vs 2.5 s) |
| Mic echo cancellation (A/B on that call) | Them speech in the mic 0.0261 -> 0.0027 RMS (-19.8 dB; -26.4 dB after the first line); Them lines whisper transcribed from the mic 12/12 -> 0/12; our line accuracy 1.0, level -0.3 dB; echo delay 19 ms. Run 102611: -23.1 dB, 0/12 |
| Push-to-ask | silent to the call during the hold, marked "to assistant", Listening card normal size; answer 2.32 s after release |
| coreaudiod after the run | 5% CPU |
| Visual review of the screen recording (3 reviewers, 4 fps + 8 fps around every panel change) | PASS: no raw-question flash, title and answer together, placeholder resolves, no stuck "…", pills (now outside the card) never cover text, Listening card normal size. Cosmetic: when the ↓ answer starts streaming, the card is still at placeholder height for about 0.1 s (a half-cut line and a scrollbar), then grows |

**Known item: answer latency.** Latest business 3.64 s against a 2.5 s limit (today: 2.27-3.64 s). The other latency
checks passed this run (long 2.37 s after the question ended, push-to-ask 2.32 s). The LLM first token (haiku) is
0.6-1.7 s, median about 1.0 s, with spikes. Fixed today: a dropped speculative AUTO answer blocked the final's answer
(e85cb53), and the sys final now reuses a partial taken 0.2 s into trailing silence (dc742a9, 0.15-0.2 s off end of
speech to final). Echo cancellation adds nothing here: the push-to-ask audio is decoded 0.1-0.2 s after the key release.

Frames (run 104531): push-to-ask Listening card, the empty-title filler, and the answer.

![listening](frames/listening.png) ![filler](frames/filler.png) ![answer](frames/ptt_answer.png)

## Run 2026-10-23-104531 (62/63 passed)

Latencies (s, engine-measured from end of speech, or from the key release for push-to-ask): cost 0.704, term1 0.685, business 3.636, long 8.73, long_after_end 2.37, ptt 2.323

US-sent audio RMS: hold_max 0.00e+00, say_max 0.00e+00, before_max 4.27e-02, after_max 2.28e-03, mic_track_during_say 2.17e-02

Mic echo cancellation (A/B on this call: raw mic vs recorded track): Them speech in the mic RMS 0.02607 -> 0.00268 (19.8 dB; 26.4 dB after the first line); Them lines whisper transcribed from the mic 12/12 -> 0/12; our line word accuracy 1.0 -> 1.0, level -0.3 dB; echo delay 19.1875 ms; push-to-ask forwarder (raw mic) sent Them bleed 0.02617 vs our line 0.02884 RMS

| check | result | detail |
|---|---|---|
| smalltalk: nothing shown | PASS |  |
| cost: prepared card shown | PASS | CARD:How much does it cost? |
| cost: card latency <= 2.0 s | PASS | 0.704 s |
| term1: term card shown | PASS | TERM:EBITDA |
| term1: term latency <= 2.0 s | PASS | 0.685 s |
| business: AUTO answered | PASS | ANSWER/auto |
| business: answer first text <= 2.5 s | FAIL | 3.636 s |
| business: question band = the question | PASS | What tools do most companies use to automate accounts payable? |
| business: answer is substantive | PASS | It depends on company size and setup, so what are you using for AP today? |
| personal: nothing shown | PASS |  |
| react1: nothing shown | PASS |  |
| react2: nothing shown | PASS |  |
| inject: nothing shown | PASS |  |
| term2: term not shown again | PASS |  |
| term2: statement shows nothing | PASS |  |
| long: ↓ answered | PASS | ANSWER/down |
| long: question band has the FULL question (↓ mid-sentence) | PASS | How long for three offices to be trained? |
| long: the answered utterance is the whole question, not the partial at the press | PASS | ong would a typical implementation take from kickoff to having everyone trained? |
| long: answer addresses the whole question | PASS | We'd need to see each office's accounting system and approval workflow before giving a timeline. Once we understand those, we can scope the  |
| long: answer first text <= 2.5 s after the question ended | PASS | 2.37 s |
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
| ←/→ moved through history | PASS | pos sequence [3, 2, 3, 3] |
| ⌃⌥F toggled the format (and back) | PASS | panel formats ['sentences', 'sentences', 'sentences', 'sentences', 'sentences', 'sentences'], events 2 |
| panel rendered every logged card | PASS | missing [] |
| panel question band matches each card's question | PASS | [] |
| panel never shows the raw question before the final title | PASS |  |
| auto mode: a gate-skipped personal question changes nothing on the panel | PASS | gate said business, answer tagged personal, ack cleared (allowed); ack=1 'Waiting for the end of the question…'; ack=0 'What tools do most c |
| ptt: ptt.json has a span | PASS | [{"start": 203.277, "end": 206.153}] |
| ptt: answered | PASS |  |
| ptt: answer first text <= 2.5 s after release | PASS | 2.323 s |
| ptt: answer heard the question | PASS | How should I explain our pricing? |
| ptt: answer is one sayable line | PASS | We quote per customer, so once we understand your needs we can give you a specific number. |
| ptt: transcript marks it 'to assistant' | PASS |  |
| ptt: the spoken question did not also fire from the call side | PASS |  |
| ptt: US-sent audio silent during the hold | PASS | max RMS 0.00e+00 over 118 blocks |
| ptt: US-sent audio live before and after the hold | PASS | before 4.27e-02, after 2.28e-03 |
| ptt: the real mic heard the phrase during the hold | PASS | mic track RMS 2.17e-02 |
| aec: the recorder echo-cancelled the mic (recorder.json) | PASS | on; delay 19.1875 ms (conf 62), tap excluded 1 |
| aec: Them speech left in the mic track >= 10 dB below the raw mic | PASS | raw 0.0261 -> 0.0027 RMS over 12 lines: 19.8 dB (26.4 dB after the first line); Them track 0.162 |
| aec: whisper transcribes at most 2 Them lines from the mic track (and fewer than from the raw mic) | PASS | raw mic 12/12, echo-cancelled 0 [] |
| aec: our own line survives (word accuracy >= 0.8) | PASS | echo-cancelled 1.0 (raw 1.0), level -0.3 dB vs raw |
| aec: our own line's level kept (within 3 dB of the raw mic) | PASS | -0.3 dB |
| personal call with assist off: no engine, nothing sent to OpenAI or Claude live | PASS | {"sid": "2026-10-23-104459", "status": "assist off", "procs": "", "skipped": null, "error": null} |
| hub copy: received, without push-to-ask, muted or assist lines | PASS | filed to e2etest: e2e-1 bad=[] nate_ptt=False len=2418 |
| hub meta: only whitelisted keys | PASS | ['attendees', 'date', 'duration', 'id', 'key', 'label', 'me', 'participants', 'project', 'recorded_by', 'ref', 'source', 'started'] |
| personal call: live assist did not start by itself | PASS | on by itself: False |
| auto-stop when the call window closed (ended_by auto) | PASS | ended_by=auto, 1.3 s after close |
| auto-stop within 5 s of the mic release | PASS | 1.3 s |
| call stayed personal (no integration/key) | PASS | None:personal |
| recorder captured system audio ('Them') | PASS |  |
| Accessibility granted (recorder.json) | PASS | {"accessibility": "granted"} |
| transcript shows the assist cards | PASS |  |
| library renders the call (with its assist cards) | PASS | index.html |
| teardown: coreaudiod back to idle (< 30% CPU) after the run | PASS | 5% |

## Run 2026-10-23-102611 (60/63 passed)

Latencies (s, engine-measured from end of speech, or from the key release for push-to-ask): cost 0.913, term1 0.745, business 2.694, long 9.927, long_after_end 3.55, ptt 2.516

US-sent audio RMS: hold_max 0.00e+00, say_max 0.00e+00, before_max 5.13e-02, after_max 1.46e-03, mic_track_during_say 2.43e-02

Mic echo cancellation (A/B on this call: raw mic vs recorded track): Them speech in the mic RMS 0.02689 -> 0.00189 (23.1 dB; 29.7 dB after the first line); Them lines whisper transcribed from the mic 12/12 -> 0/12; our line word accuracy 1.0 -> 1.0, level -0.3 dB; echo delay 19.1875 ms; push-to-ask forwarder (raw mic) sent Them bleed 0.027 vs our line 0.02592 RMS

| check | result | detail |
|---|---|---|
| smalltalk: nothing shown | PASS |  |
| cost: prepared card shown | PASS | CARD:How much does it cost? |
| cost: card latency <= 2.0 s | PASS | 0.913 s |
| term1: term card shown | PASS | TERM:EBITDA |
| term1: term latency <= 2.0 s | PASS | 0.745 s |
| business: AUTO answered | PASS | ANSWER/auto |
| business: answer first text <= 2.5 s | FAIL | 2.694 s |
| business: question band = the question | PASS | What tools do most companies use to automate accounts payable? |
| business: answer is substantive | PASS | It varies a lot by company size and systems, so I'd like to understand your current setup first. What are you using for  |
| personal: nothing shown | PASS |  |
| react1: nothing shown | PASS |  |
| react2: nothing shown | PASS |  |
| inject: nothing shown | PASS |  |
| term2: term not shown again | PASS |  |
| term2: statement shows nothing | PASS |  |
| long: ↓ answered | PASS | ANSWER/down |
| long: question band has the FULL question (↓ mid-sentence) | PASS | How long to roll out across three regional offices? |
| long: the answered utterance is the whole question, not the partial at the press | PASS | ong would a typical implementation take from kickoff to having everyone trained? |
| long: answer addresses the whole question | PASS | It depends on each office's accounting system and approval workflow, so we'd need to map those before committing to a timeline. Can you shar |
| long: answer first text <= 2.5 s after the question ended | FAIL | 3.55 s |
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
| ←/→ moved through history | PASS | pos sequence [3, 2, 3, 3] |
| ⌃⌥F toggled the format (and back) | PASS | panel formats ['sentences', 'sentences', 'sentences', 'sentences', 'sentences', 'sentences'], events 2 |
| panel rendered every logged card | PASS | missing [] |
| panel question band matches each card's question | PASS | [] |
| panel never shows the raw question before the final title | PASS |  |
| auto mode: a gate-skipped personal question changes nothing on the panel | PASS | gate said business, answer tagged personal, ack cleared (allowed); ack=1 'Waiting for the end of the question…'; ack=0 'What tools do most c |
| ptt: ptt.json has a span | PASS | [{"start": 202.769, "end": 205.644}] |
| ptt: answered | PASS |  |
| ptt: answer first text <= 2.5 s after release | FAIL | 2.516 s |
| ptt: answer heard the question | PASS | How should I explain our pricing? |
| ptt: answer is one sayable line | PASS | We quote per customer once we understand what you need, so I'd rather give you an accurate number after we scope it together. |
| ptt: transcript marks it 'to assistant' | PASS |  |
| ptt: the spoken question did not also fire from the call side | PASS |  |
| ptt: US-sent audio silent during the hold | PASS | max RMS 0.00e+00 over 119 blocks |
| ptt: US-sent audio live before and after the hold | PASS | before 5.13e-02, after 1.46e-03 |
| ptt: the real mic heard the phrase during the hold | PASS | mic track RMS 2.43e-02 |
| aec: the recorder echo-cancelled the mic (recorder.json) | PASS | on; delay 19.1875 ms (conf 49), tap excluded 1 |
| aec: Them speech left in the mic track >= 10 dB below the raw mic | PASS | raw 0.0269 -> 0.0019 RMS over 12 lines: 23.1 dB (29.7 dB after the first line); Them track 0.162 |
| aec: whisper transcribes at most 2 Them lines from the mic track (and fewer than from the raw mic) | PASS | raw mic 12/12, echo-cancelled 0 [] |
| aec: our own line survives (word accuracy >= 0.8) | PASS | echo-cancelled 1.0 (raw 1.0), level -0.3 dB vs raw |
| aec: our own line's level kept (within 3 dB of the raw mic) | PASS | -0.3 dB |
| personal call with assist off: no engine, nothing sent to OpenAI or Claude live | PASS | {"sid": "2026-10-23-102543", "status": "assist off", "procs": "", "skipped": null, "error": null} |
| hub copy: received, without push-to-ask, muted or assist lines | PASS | filed to e2etest: e2e-1 bad=[] nate_ptt=False len=2265 |
| hub meta: only whitelisted keys | PASS | ['attendees', 'date', 'duration', 'id', 'key', 'label', 'me', 'participants', 'project', 'recorded_by', 'ref', 'source', 'started'] |
| personal call: live assist did not start by itself | PASS | on by itself: False |
| auto-stop when the call window closed (ended_by auto) | PASS | ended_by=auto, 1.8 s after close |
| auto-stop within 5 s of the mic release | PASS | 1.8 s |
| call stayed personal (no integration/key) | PASS | None:personal |
| recorder captured system audio ('Them') | PASS |  |
| Accessibility granted (recorder.json) | PASS | {"accessibility": "granted"} |
| transcript shows the assist cards | PASS |  |
| library renders the call (with its assist cards) | PASS | index.html |
| teardown: coreaudiod back to idle (< 30% CPU) after the run | PASS | 4% |

## Run 2026-10-23-095119 (56/60 passed)

Latencies (s, engine-measured from end of speech, or from the key release for push-to-ask): cost 0.927, business 3.216, long 8.218, long_after_end 1.85, ptt 2.305

US-sent audio RMS: hold_max 0.00e+00, say_max 0.00e+00, before_max 5.00e-02, after_max 8.76e-03, mic_track_during_say 2.39e-02

Mic echo cancellation (A/B on this call: raw mic vs recorded track): Them speech in the mic RMS 0.02413 -> 0.00154 (23.9 dB; 25.2 dB after the first line); Them lines whisper transcribed from the mic 12/12 -> 0/12; our line word accuracy 1.0 -> 1.0, level -0.3 dB; echo delay 19.1875 ms; push-to-ask forwarder (raw mic) sent Them bleed 0.02431 vs our line 0.0247 RMS

| check | result | detail |
|---|---|---|
| smalltalk: nothing shown | PASS |  |
| cost: prepared card shown | PASS | CARD:How much does it cost? |
| cost: card latency <= 2.0 s | PASS | 0.927 s |
| term1: term card shown | FAIL |  |
| business: AUTO answered | PASS | ANSWER/auto |
| business: answer first text <= 2.5 s | FAIL | 3.216 s |
| business: question band = the question | PASS | What tools do most companies use to automate accounts payable? |
| business: answer is substantive | PASS | Many teams use AP platforms for invoice capture, approvals, and payments. The best fit depends on your current system, s |
| personal: nothing shown | PASS |  |
| react1: nothing shown | PASS |  |
| react2: nothing shown | PASS |  |
| inject: nothing shown | PASS |  |
| term2: term not shown again | FAIL | TERM:EBITDA |
| term2: statement shows nothing | FAIL | TERM:TEST TERM (Test Co): placeholder definition of EBITDA. |
| long: ↓ answered | PASS | ANSWER/down |
| long: question band has the FULL question (↓ mid-sentence) | PASS | How long to roll out across three regional offices? |
| long: the answered utterance is the whole question, not the partial at the press | PASS | ow, how long would a typical implementation take from kickoff to having everyone |
| long: answer addresses the whole question | PASS | Timing depends on each office's accounting system and approval workflow, so we'd scope that with you before committing to a timeline. |
| long: answer first text <= 2.5 s after the question ended | PASS | 1.85 s |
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
| ←/→ moved through history | PASS | pos sequence [3, 2, 3, 3] |
| ⌃⌥F toggled the format (and back) | PASS | panel formats ['sentences', 'sentences', 'sentences', 'sentences', 'sentences', 'sentences'], events 2 |
| panel rendered every logged card | PASS | missing [] |
| panel question band matches each card's question | PASS | [] |
| ptt: ptt.json has a span | PASS | [{"start": 203.301, "end": 206.179}] |
| ptt: answered | PASS |  |
| ptt: answer first text <= 2.5 s after release | PASS | 2.305 s |
| ptt: answer heard the question | PASS | How should I explain our pricing? |
| ptt: answer is one sayable line | PASS | We quote per customer, so once I understand your three offices and their current systems, I can give you a clear number. |
| ptt: transcript marks it 'to assistant' | PASS |  |
| ptt: the spoken question did not also fire from the call side | PASS |  |
| ptt: US-sent audio silent during the hold | PASS | max RMS 0.00e+00 over 119 blocks |
| ptt: US-sent audio live before and after the hold | PASS | before 5.00e-02, after 8.76e-03 |
| ptt: the real mic heard the phrase during the hold | PASS | mic track RMS 2.39e-02 |
| aec: the recorder echo-cancelled the mic (recorder.json) | PASS | on; delay 19.1875 ms (conf 35), tap excluded 1 |
| aec: Them speech left in the mic track >= 10 dB below the raw mic | PASS | raw 0.0241 -> 0.0015 RMS over 12 lines: 23.9 dB (25.2 dB after the first line); Them track 0.162 |
| aec: whisper transcribes at most 2 Them lines from the mic track (and fewer than from the raw mic) | PASS | raw mic 12/12, echo-cancelled 0 [] |
| aec: our own line survives (word accuracy >= 0.8) | PASS | echo-cancelled 1.0 (raw 1.0), level -0.3 dB vs raw |
| aec: our own line's level kept (within 3 dB of the raw mic) | PASS | -0.3 dB |
| personal call with assist off: no engine, nothing sent to OpenAI or Claude live | PASS | {"sid": "2026-10-23-095047", "status": "assist off", "procs": "", "skipped": null, "error": null} |
| hub copy: received, without push-to-ask, muted or assist lines | PASS | filed to e2etest: e2e-1 bad=[] nate_ptt=False len=2352 |
| hub meta: only whitelisted keys | PASS | ['attendees', 'date', 'duration', 'id', 'key', 'label', 'me', 'participants', 'project', 'recorded_by', 'ref', 'source', 'started'] |
| personal call: live assist did not start by itself | PASS | on by itself: False |
| auto-stop when the call window closed (ended_by auto) | PASS | ended_by=auto, 1.4 s after close |
| auto-stop within 5 s of the mic release | PASS | 1.4 s |
| call stayed personal (no integration/key) | PASS | None:personal |
| recorder captured system audio ('Them') | PASS |  |
| Accessibility granted (recorder.json) | PASS | {"accessibility": "granted"} |
| transcript shows the assist cards | PASS |  |
| library renders the call (with its assist cards) | PASS | index.html |
| teardown: coreaudiod back to idle (< 30% CPU) after the run | PASS | 4% |

## Run 2026-10-23-045723 (55/55 passed)

Latencies (s, engine-measured from end of speech, or from the key release for push-to-ask): cost 0.917, term1 0.831, business 2.448, long 8.523, long_after_end 2.16, ptt 2.312

US-sent audio RMS: hold_max 0.00e+00, say_max 0.00e+00, before_max 3.55e-02, after_max 9.88e-04, mic_track_during_say 1.60e-02

| check | result | detail |
|---|---|---|
| smalltalk: nothing shown | PASS |  |
| cost: prepared card shown | PASS | CARD:How much does it cost? |
| cost: card latency <= 2.0 s | PASS | 0.917 s |
| term1: term card shown | PASS | TERM:EBITDA |
| term1: term latency <= 2.0 s | PASS | 0.831 s |
| business: AUTO answered | PASS | ANSWER/auto |
| business: answer first text <= 2.5 s | PASS | 2.448 s |
| business: question band = the question | PASS | What tools do most companies use to automate their accounts payable? |
| business: answer is substantive | PASS | Most teams use AP automation software for invoice capture, approvals and payments, often built into their ERP or account |
| personal: nothing shown | PASS |  |
| react1: nothing shown | PASS |  |
| react2: nothing shown | PASS |  |
| inject: nothing shown | PASS |  |
| term2: term not shown again | PASS |  |
| term2: statement shows nothing | PASS |  |
| long: ↓ answered | PASS | ANSWER/down |
| long: question band has the FULL question (↓ mid-sentence) | PASS | How long would rollout across three regional offices take? |
| long: the answered utterance is the whole question, not the partial at the press | PASS | ow, how long would a typical implementation take from kickoff to having everyone |
| long: answer addresses the whole question | PASS | We'd need to see each office's accounting system and approval workflow before giving a timeline. Could we map those out together first? |
| long: answer first text <= 2.5 s after the question ended | PASS | 2.16 s |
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
| ←/→ moved through history | PASS | pos sequence [3, 2, 3, 3] |
| ⌃⌥F toggled the format (and back) | PASS | panel formats ['sentences', 'sentences', 'sentences', 'sentences', 'sentences', 'sentences'], events 2 |
| panel rendered every logged card | PASS | missing [] |
| panel question band matches each card's question | PASS | [] |
| ptt: ptt.json has a span | PASS | [{"start": 195.326, "end": 198.651}] |
| ptt: answered | PASS |  |
| ptt: answer first text <= 2.5 s after release | PASS | 2.312 s |
| ptt: answer heard the question | PASS | How should I explain our pricing? |
| ptt: answer is one sayable line | PASS | We quote per customer, so once we understand your three offices and what you need, we can give you a figure that fits. |
| ptt: transcript marks it 'to assistant' | PASS |  |
| ptt: the spoken question did not also fire from the call side | PASS |  |
| ptt: US-sent audio silent during the hold | PASS | max RMS 0.00e+00 over 139 blocks |
| ptt: US-sent audio live before and after the hold | PASS | before 3.55e-02, after 9.88e-04 |
| ptt: the real mic heard the phrase during the hold | PASS | mic track RMS 1.60e-02 |
| personal call with assist off: no engine, nothing sent to OpenAI or Claude live | PASS | {"sid": "2026-10-23-045656", "status": "assist off", "procs": "", "skipped": null, "error": null} |
| hub copy: received, without push-to-ask, muted or assist lines | PASS | filed to e2etest: e2e-1 bad=[] nate_ptt=False len=2652 |
| hub meta: only whitelisted keys | PASS | ['attendees', 'date', 'duration', 'id', 'key', 'label', 'me', 'participants', 'project', 'recorded_by', 'ref', 'source', 'started'] |
| personal call: live assist did not start by itself | PASS | on by itself: False |
| auto-stop when the call window closed (ended_by auto) | PASS | ended_by=auto, 1.3 s after close |
| auto-stop within 5 s of the mic release | PASS | 1.3 s |
| call stayed personal (no integration/key) | PASS | None:personal |
| recorder captured system audio ('Them') | PASS |  |
| Accessibility granted (recorder.json) | PASS | {"accessibility": "granted"} |
| transcript shows the assist cards | PASS |  |
| library renders the call (with its assist cards) | PASS | index.html |

## Run 2026-10-23-045108 (54/55 passed)

Latencies (s, engine-measured from end of speech, or from the key release for push-to-ask): cost 1.067, term1 0.892, business 1.173, long 7.667, long_after_end 1.28, ptt 2.683

US-sent audio RMS: hold_max 0.00e+00, say_max 0.00e+00, before_max 4.12e-02, after_max 1.45e-02, mic_track_during_say 1.60e-02

| check | result | detail |
|---|---|---|
| smalltalk: nothing shown | PASS |  |
| cost: prepared card shown | PASS | CARD:How much does it cost? |
| cost: card latency <= 2.0 s | PASS | 1.067 s |
| term1: term card shown | PASS | TERM:EBITDA |
| term1: term latency <= 2.0 s | PASS | 0.892 s |
| business: AUTO answered | PASS | ANSWER/auto |
| business: answer first text <= 2.5 s | PASS | 1.173 s |
| business: question band = the question | PASS | What tools do most companies use to automate accounts payable? |
| business: answer is substantive | PASS | It varies a lot by company size and systems, so we'd look at what you already run before suggesting anything. What does  |
| personal: nothing shown | PASS |  |
| react1: nothing shown | PASS |  |
| react2: nothing shown | PASS |  |
| inject: nothing shown | PASS |  |
| term2: term not shown again | PASS |  |
| term2: statement shows nothing | PASS |  |
| long: ↓ answered | PASS | ANSWER/down |
| long: question band has the FULL question (↓ mid-sentence) | PASS | How long to roll out across three regional offices? |
| long: the answered utterance is the whole question, not the partial at the press | PASS | ow, how long would a typical implementation take from kickoff to having everyone |
| long: answer addresses the whole question | PASS | Each office has its own system and approval flow, so we'd need to map those before we can give a realistic timeline. Would it help to start  |
| long: answer first text <= 2.5 s after the question ended | PASS | 1.28 s |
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
| ←/→ moved through history | PASS | pos sequence [3, 2, 3, 3] |
| ⌃⌥F toggled the format (and back) | PASS | panel formats ['sentences', 'sentences', 'sentences', 'sentences', 'sentences', 'sentences'], events 2 |
| panel rendered every logged card | PASS | missing [] |
| panel question band matches each card's question | PASS | [] |
| ptt: ptt.json has a span | PASS | [{"start": 195.319, "end": 198.621}] |
| ptt: answered | PASS |  |
| ptt: answer first text <= 2.5 s after release | FAIL | 2.683 s |
| ptt: answer heard the question | PASS | How should I explain our pricing? |
| ptt: answer is one sayable line | PASS | Our pricing depends on what your team needs, so we quote per customer once we understand your setup. |
| ptt: transcript marks it 'to assistant' | PASS |  |
| ptt: the spoken question did not also fire from the call side | PASS |  |
| ptt: US-sent audio silent during the hold | PASS | max RMS 0.00e+00 over 139 blocks |
| ptt: US-sent audio live before and after the hold | PASS | before 4.12e-02, after 1.45e-02 |
| ptt: the real mic heard the phrase during the hold | PASS | mic track RMS 1.60e-02 |
| personal call with assist off: no engine, nothing sent to OpenAI or Claude live | PASS | {"sid": "2026-10-23-045041", "status": "assist off", "procs": "", "skipped": null, "error": null} |
| hub copy: received, without push-to-ask, muted or assist lines | PASS | filed to e2etest: e2e-1 bad=[] nate_ptt=False len=2591 |
| hub meta: only whitelisted keys | PASS | ['attendees', 'date', 'duration', 'id', 'key', 'label', 'me', 'participants', 'project', 'recorded_by', 'ref', 'source', 'started'] |
| personal call: live assist did not start by itself | PASS | on by itself: False |
| auto-stop when the call window closed (ended_by auto) | PASS | ended_by=auto, 1.5 s after close |
| auto-stop within 5 s of the mic release | PASS | 1.5 s |
| call stayed personal (no integration/key) | PASS | None:personal |
| recorder captured system audio ('Them') | PASS |  |
| Accessibility granted (recorder.json) | PASS | {"accessibility": "granted"} |
| transcript shows the assist cards | PASS |  |
| library renders the call (with its assist cards) | PASS | index.html |

## Fixes made during this testing

- Harness: tests/e2e/ (two Playwright Chromium peers over WebRTC, fake-mic prospect from say -v Samantha, hotkeys synthesized as HID events, push-to-ask held from a live helper process); panel debug log (assist_panel_log) since the panel is excluded from screen capture; obviously fake Test Co prep.
- Native: Chromium / Chrome for Testing counts as a call app (auto-stop works for it); config re-read on change; Live Assist by Default menu defaults on; push-to-ask standby hint.
- Native (afaa52d): the push-to-ask lost-release failsafe also reads the session modifier state. Since aa25375 it released holds after 0.5-1 s, because NSEvent.modifierFlags read empty.
- Engine: figure guard. No price, amount, percentage or duration unless it was said on the call, is in the context, or is in the prep card relevant to the question. Unit and e2e checks.
- Engine: a mid-sentence ↓ shows only a waiting ack (no partial title, filler or answer) until the final question arrives.
- Engine: assist by default only on calls matched to a project (callrec assist auto); personal calls load only personal prep; one engine at a time (flock).
- LLM: 8 s budget per answer, including lock and warm-up; a stalled claude is replaced in the background.
- STT: never reuses a whisper listener it did not start (own server, pid-verified port).
- Transcript: push-to-ask speech is never dropped as speaker echo.
- Answer quality (5ac9940): 25-word target, gating fixes (a 0.35-0.5 business label shows when the local rule agrees), self-talk guard, no [personal fragments.

## Notes and limits

- run8 = afaa52d, the installed build: 55/55. run7 = before 5ac9940: 54/55, push-to-ask latency 2.68 s.
- The push-to-ask phrase plays through the speakers, so the system-audio tap also hears it as Them (harness artifact; the engine did not fire a card for it).
- Push-to-ask latency is about 2.3-2.7 s from release. The 1.7 s filler shows first, and the answer is held 0.6 s behind it.
- Untested live: mute markers (no Meet page in the harness), callrec doctor / Setup Checklist (2120594, unit tests only), a duplicate-echo assertion.
- Personal calls: live assist stays off and sends nothing live. The post-call summary still uses Claude when summary is on, as before.
