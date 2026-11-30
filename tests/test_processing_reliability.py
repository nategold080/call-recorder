#!/usr/bin/env python3
"""Processing reliability: back-to-back calls queue on one lock (no clobbered state.processing, no two whisper runs side
by side), a queued run skips a call that is recording again or was already processed, whisper uses fewer threads while
a call records, and a long transcript is summarised map-reduce under the size limit. No whisper, no claude.

  python3 tests/test_processing_reliability.py
"""
import contextlib, io, json, os, re, sys, tempfile, threading, time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = os.path.realpath(tempfile.mkdtemp(prefix="callrec-proc-"))
os.environ.update(CALLREC_DIR=os.path.join(TMP, "calls"), CALLREC_CONFIG=os.path.join(TMP, "config.json"),
                  CALLREC_NO_NOTIFY="1", CALLREC_KEEP_WAV="1", CALLREC_NO_SUMMARY="1", CALLREC_NO_GOOGLE="1",
                  CALLREC_APP=os.path.join(TMP, "none.app"))
sys.path.insert(0, REPO)
from callrec import cli, core  # noqa: E402
from callrec import transcript as tr  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""))
    if not cond:
        FAILS.append(name)


def make_call(sid):
    d = core.sdir(sid)
    os.makedirs(d, exist_ok=True)
    core.meta(sid, started=time.time(), source="recorded", status="stopped", segments=[{"n": 1, "started": time.time()}])
    return d


# Fake the slow part: _process holds the lock while "transcribing"; record overlap and state while it runs.
events, active, overlap = [], [0], [False]
lk = threading.Lock()
real_segment_lines = cli.segment_lines


def slow_segment_lines(sid, s, me, progress):
    with lk:
        active[0] += 1
        overlap[0] = overlap[0] or active[0] > 1
        events.append(("start", sid, (core.state().get("processing") or {}).get("id")))
    progress("transcribing 50%")
    time.sleep(0.6)
    with lk:
        active[0] -= 1
        events.append(("end", sid))
    return [(1.0, 2.0, "Them", "Hello there.")], False, False, 2.0


cli.segment_lines = slow_segment_lines
cli.participants.collect = lambda sid, exclude=(): []

# ---- 1. two back-to-back calls processed at once serialize; state.processing is never clobbered
a, b = "2026-10-23-090000", "2026-10-23-091000"
make_call(a), make_call(b)
queued_seen = []
ths = [threading.Thread(target=cli.process, args=(a,))]
ths[0].start()
time.sleep(0.15)
ths.append(threading.Thread(target=cli.process, args=(b,)))
ths[1].start()
time.sleep(0.2)
queued_seen = list(core.state().get("processing_queue") or [])
proc_mid = (core.state().get("processing") or {}).get("id")
for t in ths:
    t.join(10)
check("back-to-back: the two runs never transcribe at the same time", not overlap[0], str(events))
check("back-to-back: the second waits in state.processing_queue", [q["id"] for q in queued_seen] == [b], str(queued_seen))
check("back-to-back: state.processing shows the active run while the other waits", proc_mid == a, str(proc_mid))
check("back-to-back: each run's progress names its own call", [e[2] for e in events if e[0] == "start"] == [a, b], str(events))
check("back-to-back: both calls processed", core.meta(a).get("status") == "done" and core.meta(b).get("status") == "done")
st = core.state()
check("back-to-back: state.processing cleared and queue empty after both", st.get("processing") is None
      and not st.get("processing_queue"), str(st))

# ---- 2. a stale finally never clears another run's progress
core.state(processing={"id": b, "pid": os.getpid(), "progress": "transcribing 10%"})
cli._clear_processing(a)
check("stale finally: clearing call A leaves call B's progress", (core.state().get("processing") or {}).get("id") == b)
core.state(processing={"id": a, "pid": os.getpid() + 1, "progress": "x"})
cli._clear_processing(a)
check("stale finally: same call but another pid is left alone", (core.state().get("processing") or {}).get("pid") == os.getpid() + 1)
core.state(processing=None)

# ---- 3. a queued run of a call that is recording again (resumed) skips; a duplicate queued run skips
c = "2026-10-23-092000"
make_call(c)
events.clear()
blocker = open(cli.process_lock_path(), "a")
import fcntl  # noqa: E402
fcntl.flock(blocker, fcntl.LOCK_EX)
t = threading.Thread(target=cli.process, args=(c,))
t.start()
time.sleep(0.2)
core.state(recording={"id": c, "pid": os.getpid(), "started": time.time(), "segment": 2})
fcntl.flock(blocker, fcntl.LOCK_UN)
t.join(10)
check("resumed: a queued run for a call that records again does not process it", not events and
      core.meta(c).get("status") == "stopped", str(events))
core.state(recording=None)

fcntl.flock(blocker, fcntl.LOCK_EX)
events.clear()
t1 = threading.Thread(target=cli.process, args=(c,))
t2 = threading.Thread(target=cli.process, args=(c,))
t1.start(); time.sleep(0.1); t2.start(); time.sleep(0.2)
fcntl.flock(blocker, fcntl.LOCK_UN)
t1.join(10); t2.join(10)
check("duplicate: two queued runs of one call transcribe it once", [e for e in events if e[0] == "start"] == [("start", c, c)],
      str(events))
blocker.close()
cli.segment_lines = real_segment_lines

# ---- 4. whisper threads halve while a call records
check("whisper threads: full while idle", tr.whisper_threads(2, cpus=12, recording=False) == 6)
check("whisper threads: half while a call records", tr.whisper_threads(2, cpus=12, recording=True) == 3)
check("whisper threads: never below 2", tr.whisper_threads(2, cpus=4, recording=True) == 2)

# ---- 5. summary map-reduce for a 90-minute call
OK = lambda text: (0, json.dumps({"type": "result", "is_error": False, "result": text, "total_cost_usd": 0.01,  # noqa: E731
                                  "usage": {"input_tokens": 1000, "output_tokens": 50}}))
sid = "2026-10-23-093000"
make_call(sid)
lines = [f"[{i // 60:02d}:{i % 60:02d}] {'Them' if i % 2 else 'Nate'}: " + "we talked about the storage audit and the price for "
         f"site {i}, and agreed to follow up on the schedule next week." for i in range(1500)]
plain = "\n".join(lines)
bodies = []


def runner(cmd, body):
    bodies.append(body)
    if body.startswith("This is part "):
        return OK(f"- notes on a part ({len(body)} chars)")
    return OK("### Summary\n- A long audit call.")


old = tr.SUMMARY_CHUNK_CHARS
tr.SUMMARY_CHUNK_CHARS = 40000
try:
    out = tr.summarize(sid, plain, ["[00:10] typed note"], "Nate", "Acme", lambda s: None, runner=runner)
    parts = [b for b in bodies if b.startswith("This is part ")]
    check("map-reduce: a 90-minute transcript is split into parts", len(parts) >= 3, f"{len(parts)} parts, {len(plain)} chars")
    check("map-reduce: runner called once per part plus once for the final summary", len(bodies) == len(parts) + 1)
    check("map-reduce: every claude input is under the limit", all(len(x) <= tr.SUMMARY_CHUNK_CHARS for x in bodies),
          str([len(x) for x in bodies]))
    check("map-reduce: every transcript line reaches some part",
          all(any(l in p for p in parts) for l in (lines[0], lines[700], lines[-1])))
    check("map-reduce: the final input has the notes of every part in order and the typed notes",
          all(f"#### Part {i} of {len(parts)}" in bodies[-1] for i in range(1, len(parts) + 1)) and "typed note" in bodies[-1])
    use = json.load(open(os.path.join(core.sdir(sid), "summary_usage.json")))
    check("map-reduce: summary_usage records the chunk count and summed tokens",
          use.get("chunks") == len(parts) and use.get("input_tokens") == 1000 * len(bodies), str(use))
    check("map-reduce: the summary is saved", out and out.startswith("### Summary"))

    # A failed part must not turn into a successful-looking summary of only its opening lines.
    sid2 = "2026-10-23-093100"
    make_call(sid2)
    bodies.clear()

    def flaky(cmd, body):
        if body.startswith("This is part 2 of"):
            bodies.append(body)
            return 1, ""
        return runner(cmd, body)
    errors = io.StringIO()
    with contextlib.redirect_stderr(errors):
        out2 = tr.summarize(sid2, plain, [], "Nate", None, lambda s: None, runner=flaky)
    check("map-reduce: a failed part explicitly skips the summary without truncation",
          out2 is None and "part/reduction failed" in errors.getvalue()
          and not os.path.exists(os.path.join(core.sdir(sid2), "summary.md")))

    # short transcript: exactly one call, the old body
    sid3 = "2026-10-23-093200"
    make_call(sid3)
    bodies.clear()
    tr.summarize(sid3, "\n".join(lines[:20]), [], "Nate", None, lambda s: None, runner=runner)
    check("short transcript: exactly one claude call with the whole transcript",
          len(bodies) == 1 and bodies[0].endswith("Transcript:\n" + "\n".join(lines[:20])))
    check("short transcript: no chunk count recorded",
          "chunks" not in json.load(open(os.path.join(core.sdir(sid3), "summary_usage.json"))))

    # Regression: verbose notes themselves exceed one model input. Previously the final body was sliced to the
    # prefix and all later call sections vanished. Make every part carry distinct early AND late evidence.
    sid4 = "2026-10-23-093300"
    make_call(sid4)
    bodies.clear()
    mapped, final_bodies = [], []
    marker = r"COVERAGE_PART_\d+_(?:EARLY|LATE)"

    def verbose(cmd, body):
        bodies.append(body)
        if body.startswith("This is part "):
            i = int(re.search(r"This is part (\d+)", body)[1])
            text = (f"- COVERAGE_PART_{i}_EARLY\n" + "- Verbose synthetic discussion notes.\n" * 800
                    + f"- COVERAGE_PART_{i}_LATE\n")
            mapped.append(text)
            return OK(text)
        if body.startswith("Condense the following"):
            content = body.split("Notes to condense:\n", 1)[1]
            marks = list(dict.fromkeys(re.findall(marker, content)))
            # Contract gradually to force multiple recursive levels, carrying all synthetic evidence forward.
            return OK("\n".join(marks) + "\n" + "- Reduced notes.\n" * (len(content) // 32))
        final_bodies.append(body)
        return OK("### Summary\n" + "\n".join(re.findall(marker, body)))

    progress = []
    out4 = tr.summarize(sid4, plain, ["typed note"], "Nate", None, progress.append, runner=verbose)
    all_marks = [m for text in mapped for m in re.findall(marker, text)]
    reductions = [b for b in bodies if b.startswith("Condense the following")]
    check("recursive notes: fixture notes exceed the input budget", sum(map(len, mapped)) > tr.SUMMARY_CHUNK_CHARS)
    check("recursive notes: more than one reduction round is exercised", any("round 2" in p for p in progress))
    check("recursive notes: every part including late-call evidence reaches the final summary",
          out4 and all(m in out4 for m in all_marks), str(all_marks))
    check("recursive notes: every marker reached a reduction and the final merge in order",
          final_bodies and re.findall(marker, final_bodies[-1]) == all_marks
          and all(any(m in b for b in reductions) for m in all_marks))
    check("recursive notes: every provider body stays bounded",
          all(len(b) <= tr.SUMMARY_CHUNK_CHARS for b in bodies), str([len(b) for b in bodies]))
    use = core.read_json(os.path.join(core.sdir(sid4), "summary_usage.json"))
    check("recursive notes: usage includes every map, reduction and merge call",
          use.get("input_tokens") == 1000 * len(bodies) and use.get("chunks") == len(mapped), str(use))

    for label, reduction_result, expected in (
            ("noncontracting", lambda content: OK(content), "did not contract"),
            ("failed", lambda content: (0, json.dumps({"is_error": True, "result": "refused"})), "part/reduction failed"),
            ("empty", lambda content: OK(""), "part/reduction failed")):
        sid_bad = "2026-10-23-" + label
        make_call(sid_bad)
        bodies.clear()

        def bad_reducer(cmd, body):
            if body.startswith("Condense the following"):
                bodies.append(body)
                return reduction_result(body.split("Notes to condense:\n", 1)[1])
            return verbose(cmd, body)

        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            result = tr.summarize(sid_bad, plain, [], "Nate", None, lambda s: None, runner=bad_reducer)
        check(f"recursive notes: {label} reduction fails explicitly without saving a partial summary",
              result is None and expected in errors.getvalue()
              and not os.path.exists(os.path.join(core.sdir(sid_bad), "summary.md")))
        check(f"recursive notes: {label} failure never exceeds a provider input budget",
              all(len(b) <= tr.SUMMARY_CHUNK_CHARS for b in bodies))

    # Excessive context/notes cannot be made safe by silently discarding them or the call's ending.
    sid_huge = "2026-10-23-huge-head"
    make_call(sid_huge)
    bodies.clear()
    errors = io.StringIO()
    with contextlib.redirect_stderr(errors):
        result = tr.summarize(sid_huge, "short call", ["note" * tr.SUMMARY_CHUNK_CHARS], "Nate", None,
                              lambda s: None, runner=runner)
    check("oversized context: fails explicitly before calling a provider",
          result is None and not bodies and "exceed the input budget" in errors.getvalue())

    rounds = tr.SUMMARY_REDUCTION_ROUNDS
    tr.SUMMARY_REDUCTION_ROUNDS = 1
    try:
        try:
            tr.reduce_summary_notes(["x" * 1000], 10, lambda body: "x" * 999, lambda s: None)
            check("recursive notes: reduction rounds are bounded", False)
        except tr.SummaryInputError as error:
            check("recursive notes: reduction rounds are bounded", "after bounded reduction" in str(error))
    finally:
        tr.SUMMARY_REDUCTION_ROUNDS = rounds
finally:
    tr.SUMMARY_CHUNK_CHARS = old

print("\nFAILED: " + ", ".join(FAILS) if FAILS else "\nALL PASSED")
sys.exit(1 if FAILS else 0)
