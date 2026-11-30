"""Reliability on long and messy calls: a 90-minute engine soak, claude recycling and network loss, whisper-server
death, Mac sleep (wall-clock jumps), and engine crash supervision. Offline: fake claude executables, fake decider
transports, synthetic WAVs. `python3 tests/test_reliability.py`"""
import array
import gc
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import tracemalloc
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from callrec.assist import engine as E
from callrec.assist import llm as L
from callrec.assist import route, stt, decide


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t

    def adv(self, d):
        self.t += d


class Log:
    def __init__(self):
        self.cards, self.events = [], []

    def card(self, r):
        self.cards.append(r)

    def event(self, t, **kw):
        self.events.append((t, kw))


QUESTIONS = ["What would something like this cost us per year?", "How long does onboarding usually take?",
             "Do you integrate with our CRM?", "What is your typical EBITDA add back on these deals?",
             "Who else in our space uses this today?", "Can you walk me through the security review?"]
STATEMENTS = ["We had about 240 customers last quarter and revenue grew 18 percent.",
              "Our team is mostly in Chicago, about 35 people.", "That makes sense, thanks.",
              "We looked at two other vendors last year but the ARR math did not work."]


def soak_engine(minutes=90, step=6.0):
    """Feed `minutes` of a busy call (a Them line every `step` s, a Me line every 2 steps, AUTO on) through a real
    Engine with a fake clock. -> dict of growth measurements."""
    clk, log = Clock(), Log()
    cards = [{"id": "c_cost", "q": "How much does it cost?", "a": "Plans start at $10k per year.", "source": "prepared"},
             {"id": "c_onb", "q": "How long does onboarding take?", "a": "About two weeks.", "source": "prepared"}]
    terms = [{"id": "t_ebitda", "q": "EBITDA", "a": "Earnings before interest, taxes, depreciation and amortization.",
              "source": "general knowledge"},
             {"id": "t_arr", "q": "ARR", "a": "Annual recurring revenue.", "source": "prepared"}]
    answers = L.FakeLLM(lambda p: "Q: the question\n[docs] We usually scope it in two weeks. Pricing starts at $10k.")
    router = route.HaikuRouter(cards, session=L.FakeLLM(lambda p: "NONE"))
    eng = E.Engine("s", llm=answers, router=router, clock=clk, log=log, cards=cards, terms=terms,
                   spotter=route.TermSpotter(terms), config={"assist_filler": False})
    eng.context = "A business call about the product."
    eng.on_cmd({"cmd": "up"})
    n = int(minutes * 60 / step)
    block = max(1, n // 6)
    times, mem, prompt_len = [], [], []
    tracemalloc.start()
    t_block = time.perf_counter()
    for i in range(n):
        q = i % 2 == 0
        text = QUESTIONS[i % len(QUESTIONS)] if q else STATEMENTS[i % len(STATEMENTS)]
        text = f"{text} ({i})" if not q else text
        eng.on_stt({"type": "speech_start", "track": "sys", "t": 0, "wall": clk()})
        clk.adv(step / 2)
        eng.on_stt({"type": "utterance", "track": "sys", "text": text, "t0": 0, "t1": 1, "wall": clk(), "end_wall": clk()})
        if i % 2:
            eng.on_stt({"type": "utterance", "track": "mic", "text": f"Sure, let me check that {i}.", "t0": 0, "t1": 1,
                        "wall": clk(), "end_wall": clk()})
        for _ in range(4):
            clk.adv(step / 8)
            eng.tick()
        eng.join(5)
        eng.tick()
        if (i + 1) % block == 0:
            times.append(time.perf_counter() - t_block)
            gc.collect()
            mem.append(tracemalloc.get_traced_memory()[0])
            prompt_len.append(len(eng.prompt("What does it cost?")))
            t_block = time.perf_counter()
    tracemalloc.stop()
    eng.close()
    return {"times": times, "mem": mem, "prompt": prompt_len, "asks": len(answers.calls), "hist": len(eng.hist),
            "threads": len([t for t in eng.threads if t.is_alive()]), "lines": len(eng.lines), "eng": eng, "log": log}


def test_engine_90_minute_soak():
    r = soak_engine(90)
    t, m, p = r["times"], r["mem"], r["prompt"]
    print(f"  90 min soak: {r['asks']} answers, {r['hist']} cards, {r['lines']} lines; block times "
          f"{[round(x, 2) for x in t]} s; memory {[round(x / 1e6, 2) for x in m]} MB; prompt chars {p}")
    assert r["asks"] >= 400, r["asks"]                       # AUTO answered the business questions all call long
    assert max(p) <= 2 * min(p) + 500, p                     # the answer prompt holds only the last 180 s
    assert t[-1] < 3 * t[0] + 0.5, t                         # per-block CPU does not grow with the call's length
    assert m[-1] - m[1] < 3_000_000, m                       # memory grows only by the transcript itself (~kB/min)
    assert r["threads"] == 0, r["threads"]
    assert len(r["eng"].finals) <= E.FINALS_KEEP, len(r["eng"].finals)


def test_figure_guard_cost_flat_on_long_transcript():
    """The figure guard runs on every streamed delta; on a long call it must not rescan the whole transcript."""
    eng = E.Engine("s", clock=Clock(), log=Log())
    eng.context = ""
    for i in range(3000):
        eng.on_stt({"type": "utterance", "track": "sys", "text": f"We grew {i} percent with seven hundred people.",
                    "wall": 1.0, "end_wall": 1.0})
    job = E.Job(1, "down", 0, lambda: "", "what did it cost", None)
    t = time.perf_counter()
    for _ in range(50):
        eng._guard(job, ("our docs", "It cost 2999 dollars and took twelve weeks."), final=False)
    dt = (time.perf_counter() - t) / 50
    print(f"  figure guard on a 3000-line call: {dt * 1000:.2f} ms per delta")
    assert dt < 0.02, dt
    r = eng._guard(job, ("our docs", "It cost 2999 dollars."), final=True)
    assert "2999" in r[1], r                                 # still grounded by the transcript
    r = eng._guard(job, ("our docs", "It cost 98765 dollars."), final=True)
    assert "98765" not in r[1], r                            # and still cuts what was never said


# ------------------------------------------------------------------ claude: recycle, network loss, sleep
FAKE = r'''#!/usr/bin/env python3
import json, os, sys, time
d = os.environ["FAKE_DIR"]
open(os.path.join(d, "spawns.log"), "a").write("%d\n" % os.getpid())
def out(o): sys.stdout.write(json.dumps(o) + "\n"); sys.stdout.flush()
def mode():
    try: return open(os.path.join(d, "mode")).read().strip()
    except OSError: return "ok"
n = 0
for line in sys.stdin:
    text = json.loads(line)["message"]["content"][0]["text"]
    n += 1
    m = mode()
    if m == "hang":
        time.sleep(600)
    if m == "error":
        out({"type": "result", "is_error": True, "result": "API Error: Connection error."}); continue
    out({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "ok %d" % n}}})
    out({"type": "result", "is_error": False, "result": "ok %d" % n, "usage": {"input_tokens": 1500, "output_tokens": 5}})
'''


def mkfake(d, mode="ok"):
    p = os.path.join(d, "claude")
    open(p, "w").write(FAKE)
    os.chmod(p, os.stat(p).st_mode | stat.S_IEXEC)
    os.environ["FAKE_DIR"] = d
    setmode(d, mode)
    return p


def setmode(d, mode):
    open(os.path.join(d, "mode"), "w").write(mode)


def spawned(d):
    try:
        return [int(x) for x in open(os.path.join(d, "spawns.log")).read().split()]
    except OSError:
        return []


def live(pids):
    out = []
    for p in pids:
        try:
            os.kill(p, 0)
        except OSError:
            continue
        st = subprocess.run(["ps", "-o", "stat=", "-p", str(p)], capture_output=True, text=True).stdout.strip()
        if st and not st.startswith("Z"):
            out.append(p)
    return out


def wait_for(fn, t=5.0):
    end = time.time() + t
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.05)
    return fn()


def cleanup_session(session, directory):
    if session is not None:
        session.close()
        # close() retires warming slots asynchronously. Wait for them AND their processes, even on test failure.
        for slot in (session._cur, session._next):
            if slot is not None:
                assert slot.ev.wait(session.start_timeout + 5), "fake session warm-up did not exit"
        assert wait_for(lambda: not live(spawned(directory)), 10), live(spawned(directory))
    shutil.rmtree(directory, ignore_errors=True)


def test_recycle_over_a_long_call():
    """200 answers (a long AUTO call): the session recycles every ~30 turns / 40K tokens on a pre-warmed spare, no
    ask waits for a cold start, and retired processes are reaped (no claude pile-up)."""
    d = tempfile.mkdtemp()
    s = None
    try:
        s = L.ClaudeSession(exe=mkfake(d), context="C")
        slow = 0
        for i in range(200):
            t = time.time()
            assert s.ask(f"q{i}", timeout=8).startswith("ok"), i
            slow += time.time() - t > 1.0
        n = len(spawned(d))
        assert 200 // 30 <= n - 1 <= 200 // 15 + 2, n           # recycled, but not per ask
        assert slow <= 1, slow                                  # only the very first ask may wait for the warm-up
        assert wait_for(lambda: len(live(spawned(d))) <= 2, 8), live(spawned(d))
        s.close()
        assert wait_for(lambda: not live(spawned(d)), 70), live(spawned(d))
    finally:
        cleanup_session(s, d)


def test_claude_offline_fails_fast_and_recovers():
    """Network down: claude answers with API errors. After two failures the session stops spawning processes and
    fails at once (no hang, no process storm); when the network returns, a probe after the backoff recovers."""
    d = tempfile.mkdtemp()
    s = None
    try:
        s = L.ClaudeSession(exe=mkfake(d), context="C", start_timeout=5)
        assert s.ask("warm", timeout=8).startswith("ok")
        setmode(d, "error")
        for _ in range(2):
            try:
                s.ask("q", timeout=8)
                raise AssertionError("expected LLMError")
            except L.LLMError:
                pass
        n0, t = len(spawned(d)), time.time()
        for _ in range(20):
            try:
                s.ask("q", timeout=8)
                raise AssertionError("expected LLMError")
            except L.LLMError as e:
                assert "offline" in str(e), e
        assert time.time() - t < 0.5, time.time() - t
        assert len(spawned(d)) <= n0 + 1, (n0, len(spawned(d)))
        assert s.offline()
        setmode(d, "ok")
        s._down_until = 0                                  # the backoff elapsed
        assert wait_for(lambda: _try(s), 15)
        assert not s.offline() and s._fails == 0
        s.close()
    finally:
        cleanup_session(s, d)


def _try(s):
    try:
        return s.ask("back?", timeout=8).startswith("ok")
    except L.LLMError:
        s._down_until = 0
        return False


def test_claude_network_hang_is_bounded():
    """A turn that never returns (TCP black hole) costs at most the answer budget, twice, then fails fast."""
    d = tempfile.mkdtemp()
    s = None
    try:
        s = L.ClaudeSession(exe=mkfake(d), context="C", start_timeout=3)
        assert s.ask("warm", timeout=8).startswith("ok")
        setmode(d, "hang")
        t = time.time()
        for _ in range(4):
            try:
                s.ask("q", timeout=1.0)
            except L.LLMError:
                pass
        assert time.time() - t < 3.5, time.time() - t
        s.close()
    finally:
        cleanup_session(s, d)


def test_refresh_after_sleep_uses_prewarmed_process():
    d = tempfile.mkdtemp()
    s = None
    try:
        s = L.ClaudeSession(exe=mkfake(d), context="C")
        assert s.ask("warm", timeout=8) == "ok 2"           # turn 1 was the context
        s.refresh()                                         # Mac woke: sockets in the old process may be dead
        assert wait_for(lambda: len(spawned(d)) == 2, 5)
        assert s.ask("after wake", timeout=8) == "ok 2"     # a fresh process (its turn 1 was the context)
        s.close()
    finally:
        cleanup_session(s, d)


def test_decider_offline_breaker():
    calls = []

    def down(url, headers, body, timeout):
        calls.append(time.time())
        time.sleep(0.05)
        raise decide.DecisionError("http: [Errno 8] nodename nor servname provided")
    dec = decide.HTTPDecider("openai", "k", transport=down)
    c = decide.Classifier(dec)
    for _ in range(30):
        assert c.label("What would this cost us?") in decide.LABELS
    assert len(calls) <= 3, len(calls)                     # backs off instead of paying the timeout every utterance
    dec._down_until = 0
    ok = {"answers": [{"type": "choice", "name": "pick", "choice": "small_talk", "confidence": 0.9}]}
    dec.transport = lambda *a: ok
    assert c.label("nice weather") == "small_talk"         # network back: decisions resume
    assert dec._fails == 0


def test_engine_offline_terms_still_show_and_down_fails_fast():
    """Network down: prep TERM definitions still show (they need no LLM), routing falls back to the lexical match, and
    ↓ ends on a clear "offline" card at once instead of a spinner."""
    class Down:
        def ask(self, *a, **k):
            raise L.LLMError("claude offline (network?)")
    clk, log = Clock(), Log()
    terms = [{"id": "t_ebitda", "q": "EBITDA", "a": "Earnings before interest...", "source": "general knowledge"}]
    cards = [{"id": "c_cost", "q": "How much does it cost?", "a": "Plans start at $10k.", "source": "prepared"}]
    sent = []
    eng = E.Engine("s", llm=Down(), router=route.HaikuRouter(cards, session=Down()), clock=clk, log=log, cards=cards,
                   terms=terms, spotter=route.TermSpotter(terms), sink=sent.append)
    eng.on_stt({"type": "utterance", "track": "sys", "text": "What is your EBITDA margin?", "wall": clk(), "end_wall": clk()})
    eng.join(3)
    clk.adv(2)
    eng.tick()
    assert any(m.get("type") == "card" and m["kind"] == "TERM" for m in sent), sent
    eng.on_stt({"type": "utterance", "track": "sys", "text": "How much does it cost?", "wall": clk(), "end_wall": clk()})
    eng.join(3)
    assert any(m.get("type") == "card" and m["kind"] == "CARD" for m in sent), sent   # lexical fast path, no LLM
    t = time.time()
    eng.on_cmd({"cmd": "down"})
    eng.join(3)
    assert time.time() - t < 1.0
    last = [m for m in sent if m.get("type") == "card"][-1]
    assert last["kind"] == "ANSWER" and "offline" in last["text"].lower() and not last["streaming"], last


# ------------------------------------------------------------------ STT: whisper-server death, sleep, backlog
def test_decode_does_not_block_when_server_failed():
    d = tempfile.mkdtemp()
    try:
        s = stt.LiveSTT(d)
        s.server = FakeServer()   # failure recovery must never launch the installed whisper-server in a test
        s.server.error = "whisper-server exited"
        t = time.time()
        assert s._decode_samples(array.array("h", [1000] * stt.SR)) == ""
        assert time.time() - t < 1.0, time.time() - t
    finally:
        shutil.rmtree(d, ignore_errors=True)


class FakeServer:
    """Stands in for stt.Server: dies on demand; `start` brings it back (counts restarts)."""

    def __init__(self):
        self.ready, self.error, self.vad, self.starts, self.dead = threading.Event(), None, False, 0, False
        self.proc = None
        self.posts = 0

    def start(self):
        self.starts += 1
        self.dead, self.error = False, None
        self.ready.set()

    def alive(self):
        return not self.dead

    def post(self, wav, prompt=None):
        self.posts += 1
        if self.dead:
            raise ConnectionRefusedError("refused")
        return "hello there"

    def stop(self):
        self.dead = True
        self.ready.clear()


def test_whisper_server_restarts_after_crash():
    d = tempfile.mkdtemp()
    try:
        s = stt.LiveSTT(d)
        s.server = FakeServer()
        s.server.start()
        loud = array.array("h", [3000] * stt.SR)
        assert s._decode_samples(loud) == "hello there"
        s.server.dead = True                                 # whisper-server crashed mid-call
        # A dead process leaves the old ready flag set. Check liveness before sending audio to the old port.
        assert s._decode_samples(loud) == ""                 # that utterance is lost, nothing hangs
        assert s.server.posts == 1                           # no request to a dead/possibly reused listener
        assert wait_for(lambda: s.server.starts == 2, 5), s.server.starts
        assert s._decode_samples(loud) == "hello there"      # and the next one decodes again
        for _ in range(10):                                  # a server that keeps dying is not restarted in a loop
            s.server.dead = True
            s.server.ready.clear()
            s._decode_samples(loud)
        time.sleep(0.3)
        assert s.server.starts <= 2 + stt.RESTART_MAX, s.server.starts
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _hdr(n):
    import struct
    return (b"RIFF" + struct.pack("<I", 36 + n * 2) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, stt.SR,
            stt.SR * 2, 2, 16) + b"data" + struct.pack("<I", n * 2))


def test_sleep_reanchors_wall_clock():
    """Mac sleep: the WAV stops growing while wall time jumps. After wake, utterance end_wall must be near now (else
    the answer prompt's last-180-s window drops everything said after the wake)."""
    d = tempfile.mkdtemp()
    try:
        p = os.path.join(d, "sys.wav")
        with open(p, "wb") as f:
            f.write(_hdr(0) + array.array("h", [0] * stt.SR).tobytes())
        evs = []
        s = stt.LiveSTT(d, on_event=evs.append, tracks=("sys",))
        s.server = FakeServer()
        s.server.start()
        tr = s.tracks["sys"]
        now = [5000.0]
        real = time.time
        try:
            stt.time.time = lambda: now[0]
            s._poll_track(tr)                                 # opens from the end
            w0 = tr.start_wall
            with open(p, "ab") as f:
                f.write(array.array("h", [0] * stt.SR).tobytes())
            now[0] += 1.0
            s._poll_track(tr)
            assert abs(tr.start_wall - w0) < 0.2
            now[0] += 3600.0                                  # an hour asleep: no audio written meanwhile
            with open(p, "ab") as f:
                f.write(array.array("h", [0] * (stt.SR // 2)).tobytes())
            now[0] += 0.5
            s._poll_track(tr)
            assert tr.start_wall - w0 > 3500, tr.start_wall - w0
            assert abs(s.track_time("sys", now[0]) - tr.tail.pos / stt.SR) < 0.2
        finally:
            stt.time.time = real
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_stale_backlog_is_dropped():
    """A decode backlog (CPU starved, or after wake) must not replay minutes-old utterances as if just said."""
    d = tempfile.mkdtemp()
    try:
        evs = []
        s = stt.LiveSTT(d, on_event=evs.append, tracks=("sys",))
        s.server = FakeServer()
        s.server.start()
        tr = stt._Track("sys", 1)
        loud = array.array("h", [3000] * stt.SR)
        old = {"t0": 0, "t1": 1, "end_wall": time.time() - 120, "drop": threading.Event()}
        new = {"t0": 0, "t1": 1, "end_wall": time.time(), "drop": threading.Event()}
        s._job(0, ("utt", tr, loud, old))
        s._job(0, ("utt", tr, loud, new))
        s.jobs.put((99, 10**9, None))
        s._decode()
        s.events.put(None)
        got = []
        while True:
            e = s.events.get()
            if e is None:
                break
            got.append(e)
        assert len(got) == 1 and got[0]["end_wall"] == new["end_wall"], got
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_stale_tail_final_is_dropped_without_decoding():
    with tempfile.TemporaryDirectory() as d:
        s = stt.LiveSTT(d, tracks=("sys",))
        s.server = FakeServer()
        s.server.start()
        tr = s.tracks["sys"]
        old = {"t0": 0, "t1": 1, "end_wall": time.time() - 120, "drop": threading.Event()}
        tail = {"gen": tr.gen - 1, "t0": 0, "final": old, "drop": threading.Event(), "vad": threading.Event()}
        s._job(1, ("partial", tr, array.array("h", [3000] * stt.SR), tail))
        s.jobs.put((99, 10**9, None))
        s._decode()
        assert s.events.empty() and s.server.posts == 0 and s.stale == 1
        tail["text"] = "old tail partial"
        tail["vad"].set()
        s._final_from_tail(tr, tail, old)
        assert s.events.empty() and s.stale == 2


def test_slow_decode_cannot_replay_stale_speech():
    with tempfile.TemporaryDirectory() as d:
        s = stt.LiveSTT(d, tracks=("sys",))
        s.server = FakeServer()
        s.server.start()
        meta = {"t0": 0, "t1": 1, "end_wall": 100.0, "drop": threading.Event()}
        s._job(0, ("utt", s.tracks["sys"], array.array("h", [3000] * stt.SR), meta))
        s.jobs.put((99, 10**9, None))
        with patch.object(stt.time, "time", side_effect=[101.0, 140.0]):
            s._decode()
        assert s.events.empty() and s.server.posts == 1 and s.stale == 1


def test_whisper_stop_reaps_killed_server():
    server = stt.Server("nonexistent-test-model", 0)
    proc = Mock()
    proc.poll.return_value = None
    proc.wait.side_effect = [subprocess.TimeoutExpired("fake-whisper", 3), -signal.SIGKILL]
    server.proc = proc
    server.stop()
    proc.terminate.assert_called_once()
    proc.kill.assert_called_once()
    assert proc.wait.call_count == 2 and server.proc is None


def test_whisper_shutdown_during_restart_does_not_launch_an_orphan():
    entered, release = threading.Event(), threading.Event()

    class SlowServer(FakeServer):
        def stop(self):
            if not entered.is_set():
                entered.set()
                release.wait(5)
            super().stop()

    with tempfile.TemporaryDirectory() as d:
        s = stt.LiveSTT(d)
        s.server = SlowServer()
        s.server.start()
        restart = threading.Thread(target=s._restart_server)
        shutdown = threading.Thread(target=s.stop)
        restart.start()
        try:
            assert entered.wait(2)
            assert not s._restart_server()     # a simultaneous decoder cannot start a second replacement
            shutdown.start()
            assert s.stopping.wait(2)
        finally:
            release.set()
            restart.join(5)
            if shutdown.ident is not None:
                shutdown.join(5)
        assert not restart.is_alive() and not shutdown.is_alive()
        assert s.server.dead and s.server.starts == 1


def test_engine_wake_detection():
    """run()'s loop notices a wall-clock jump (sleep) and refreshes the warm sessions."""
    assert E.slept(100.0, 100.5) is False
    assert E.slept(100.0, 100.0 + E.SLEEP_JUMP + 1) is True


# ------------------------------------------------------------------ crash supervision
def test_supervisor_restarts_crashed_engine_until_recording_stops():
    runs = []
    rec = {"on": True}

    def spawn():
        runs.append(time.time())
        if len(runs) == 1:
            return 0 if not rec["on"] else -signal.SIGKILL      # killed mid-call
        if len(runs) == 2:
            return 1                                            # crashed with a traceback
        rec["on"] = False                                       # the call ends; engine exits cleanly
        return 0
    rc = E.supervise("s", spawn=spawn, recording=lambda: rec["on"], sleep=lambda x: None, log=lambda m: None)
    assert len(runs) == 3 and rc == 0, runs


def test_supervisor_gives_up_on_a_crash_loop():
    runs = []
    rc = E.supervise("s", spawn=lambda: runs.append(1) or 1, recording=lambda: True, sleep=lambda x: None,
                     log=lambda m: None)
    assert len(runs) == E.MAX_RESTARTS + 1 and rc == 1, len(runs)


def test_supervisor_stops_when_turned_off():
    """`callrec assist off` SIGTERMs the engine: it exits 0 and is not restarted, even though the call goes on."""
    runs = []
    rc = E.supervise("s", spawn=lambda: runs.append(1) or 0, recording=lambda: True, sleep=lambda x: None,
                     log=lambda m: None)
    assert len(runs) == 1 and rc == 0


def test_supervisor_stop_during_backoff_prevents_restart():
    stop, runs = threading.Event(), []
    rc = E.supervise("s", spawn=lambda: runs.append(1) or 1, recording=lambda: True,
                     sleep=lambda delay: stop.set(), log=lambda m: None, stop=stop)
    assert rc == 0 and len(runs) == 1
    runs.clear()
    assert E.supervise("s", spawn=lambda: runs.append(1) or 1, recording=lambda: True, stop=stop) == 0
    assert not runs   # already stopped before the first child was launched


def test_supervisor_recording_ends_during_backoff():
    rec, runs = [True], []
    rc = E.supervise("s", spawn=lambda: runs.append(1) or 1, recording=lambda: rec[0],
                     sleep=lambda delay: rec.__setitem__(0, False), log=lambda m: None)
    assert rc == 1 and len(runs) == 1


def test_supervisor_early_sigterm_is_not_restarted():
    # Off may arrive before the child installs its graceful shutdown handler.
    for sig in (signal.SIGTERM, signal.SIGINT):
        runs = []
        assert E.supervise("s", spawn=lambda: runs.append(1) or -sig, recording=lambda: True,
                           sleep=lambda delay: None, log=lambda m: None) == 0
        assert len(runs) == 1


def test_manual_off_reaches_supervisor_during_restart_backoff():
    from callrec import core
    real_supervise, handlers, runs, off_pids = E.supervise, {}, [], []

    def install_handler(sig, handler):
        old = handlers.get(sig, signal.SIG_DFL)
        handlers[sig] = handler
        return old

    def kill(pid, sig):
        if sig:
            off_pids.append(pid)
            handlers[sig](sig, None)

    def during_backoff(delay):
        state = core.state()["assist"]
        assert state["pid"] == os.getpid()
        state["engine_pid"] = 123456     # the crashed child's PID is no longer the control PID
        core.state(assist=state)
        E._clear_assist(123456)          # a child's cleanup cannot remove its live supervisor
        assert E.running()["pid"] == os.getpid()
        assert E.main(["off"]) == 0

    def supervised(sid, stop):
        return real_supervise(sid, spawn=lambda: runs.append(1) or 1, recording=lambda: True,
                              sleep=during_backoff, log=lambda m: None, stop=stop)

    with tempfile.TemporaryDirectory() as d, \
            patch.dict(os.environ, {"CALLREC_DIR": d, "CALLREC_CONFIG": os.path.join(d, "config.json")}), \
            patch.object(E.signal, "signal", side_effect=install_handler), \
            patch.object(E.os, "kill", side_effect=kill), patch.object(E, "supervise", side_effect=supervised):
        assert E._supervised("s") == 0
        assert len(runs) == 1 and off_pids == [os.getpid()]
        assert not core.state().get("assist")
        assert all(h == signal.SIG_DFL for h in handlers.values())


def test_spawn_engine_reaps_child_and_cleans_process_group():
    proc = Mock(pid=123456)
    proc.wait.return_value = -signal.SIGKILL
    with patch.object(E.subprocess, "Popen", return_value=proc) as popen, patch.object(E.os, "killpg") as killpg:
        assert E._spawn_engine("s") == -signal.SIGKILL
        assert popen.call_args.args[0][-2:] == ["s", str(os.getpid())]
        assert popen.call_args.kwargs["start_new_session"] is True
        killpg.assert_called_once_with(proc.pid, signal.SIGKILL)
        assert proc.wait.call_count == 2 and not E._CHILD


def test_spawn_engine_shutdown_during_startup_kills_a_stuck_child():
    stop, proc = threading.Event(), Mock(pid=123456)

    def start(*args, **kwargs):
        stop.set()     # the signal arrived before _CHILD could be assigned
        return proc

    proc.wait.side_effect = [subprocess.TimeoutExpired("engine", 0.25), -signal.SIGKILL, -signal.SIGKILL]
    with patch.object(E.subprocess, "Popen", side_effect=start), patch.object(E.os, "killpg") as killpg, \
            patch.object(E.time, "monotonic", side_effect=[10.0, 16.0]):
        assert E._spawn_engine("s", stop) == -signal.SIGKILL
        proc.terminate.assert_called_once()
        proc.kill.assert_called_once()
        killpg.assert_called_once_with(proc.pid, signal.SIGKILL)
        assert proc.wait.call_count == 3 and not E._CHILD


if __name__ == "__main__":
    only = sys.argv[1:]
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and (not only or any(o in name for o in only)):
            t = time.time()
            try:
                fn()
                print(f"PASS {name} ({time.time() - t:.1f} s)", flush=True)
            except Exception:
                import traceback
                traceback.print_exc()
                print(f"FAIL {name}", flush=True)
                fails += 1
    print("ALL PASSED" if not fails else f"{fails} FAILED")
    sys.exit(1 if fails else 0)
