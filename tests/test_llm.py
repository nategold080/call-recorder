import os
import shutil
import stat
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from callrec.assist.llm import ClaudeSession, FakeLLM, LLMError

# A tiny stand-in for `claude -p --input-format stream-json ...`: one stream-json reply per user line.
# "SLOW" streams a word every 0.2 s, "HANG" streams then never sends a result, "CTX" reports a huge context.
FAKE = r'''#!/usr/bin/env python3
import json, os, sys, time
open(os.environ["FAKE_LOG"], "a").write("spawn %d\n" % os.getpid())
def out(o): sys.stdout.write(json.dumps(o) + "\n"); sys.stdout.flush()
n = 0
for line in sys.stdin:
    text = json.loads(line)["message"]["content"][0]["text"]
    n += 1
    out({"type": "system", "subtype": "init"})
    words = ("reply %d to %s" % (n, text)).split()
    for i, w in enumerate(words):
        if "SLOW" in text or "HANG" in text: time.sleep(0.2)
        out({"type": "stream_event", "event": {"type": "content_block_delta", "index": 0,
             "delta": {"type": "text_delta", "text": ("" if i == 0 else " ") + w}}})
    if "HANG" in text:
        time.sleep(60)
    out({"type": "assistant", "message": {}})
    out({"type": "result", "is_error": False, "result": " ".join(words),
         "usage": {"input_tokens": 100000 if "CTX" in text else 10, "output_tokens": 5}})
'''


def mkfake(d):
    p = os.path.join(d, "claude")
    open(p, "w").write(FAKE)
    os.chmod(p, os.stat(p).st_mode | stat.S_IEXEC)
    os.environ["FAKE_LOG"] = os.path.join(d, "spawns.log")
    return p


def spawns(d):
    try:
        return len(open(os.path.join(d, "spawns.log")).read().split("\n")) - 1
    except OSError:
        return 0


def wait_for(fn, t=5.0):
    end = time.time() + t
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.02)
    return fn()


def test_fake_stream():
    f = FakeLLM({"cost": "it costs ten dollars", "hi": "hello"}, ttft=0.05, tps=50)
    got = []
    t = time.time()
    r = f.ask("what is the cost", got.append)
    assert r == "it costs ten dollars" and got == ["it", "it costs", "it costs ten", "it costs ten dollars"]
    assert time.time() - t >= 0.05 + 3 / 50 * 0.9
    assert FakeLLM({"x": "y"}).ask("nothing") == ""
    assert FakeLLM(lambda p: p.upper()).ask("abc def") == "ABC DEF"


def test_fake_cancel():
    f = FakeLLM({"": "one two three four five six"}, tps=10)
    ev, got = threading.Event(), []

    def on(t):
        got.append(t)
        if len(got) == 2:
            ev.set()
    r = f.ask("q", on, ev)
    assert r == "one two" and got == ["one", "one two"]
    ev2 = threading.Event()
    ev2.set()
    assert FakeLLM({"": "a b"}, ttft=1.0).ask("q", cancel=ev2) == ""


def test_session_deltas():
    d = tempfile.mkdtemp()
    try:
        s = ClaudeSession(exe=mkfake(d), context="CONTEXT")
        got = []
        r = s.ask("hello there", got.append)
        assert r == "reply 2 to hello there", r  # turn 1 was the context
        assert got[0] == "reply" and got[-1] == r and len(got) == 5
        assert spawns(d) == 1
        s.close()
    finally:
        shutil.rmtree(d)


def test_session_recycles_with_spare():
    d = tempfile.mkdtemp()
    try:
        s = ClaudeSession(exe=mkfake(d), context="C", max_turns=3)
        outs = [s.ask(f"q{i}") for i in range(7)]
        assert all(o.endswith(f"q{i}") for i, o in enumerate(outs))
        # each process answers the context as turn 1, so the asks on one process are replies 2,3,4
        assert outs[0].startswith("reply 2") and outs[3].startswith("reply 2") and outs[6].startswith("reply 2")
        assert spawns(d) == 3
        # the spare was started before it was needed: spawned by the end of turn 2, not at turn 3
        d2 = tempfile.mkdtemp()
        s2 = ClaudeSession(exe=mkfake(d2), context="C", max_turns=10)
        for i in range(9):
            s2.ask("x")
        assert spawns(d2) >= 1 and wait_for(lambda: spawns(d2) == 2)  # the spare was spawned at turn 9, before turn 10
        shutil.rmtree(d2)
        s.close()
        s2.close()
    finally:
        shutil.rmtree(d)


def test_session_recycles_on_context():
    d = tempfile.mkdtemp()
    try:
        s = ClaudeSession(exe=mkfake(d), context="C", max_tokens=40000)
        s.ask("CTX big")
        assert s.ask("next").startswith("reply 2")  # a fresh process
        assert spawns(d) == 2
        s.close()
    finally:
        shutil.rmtree(d)


def test_session_cancel_drains_cleanly():
    d = tempfile.mkdtemp()
    try:
        s = ClaudeSession(exe=mkfake(d), context="C")
        ev, got = threading.Event(), []

        def on(t):
            got.append(t)
            if len(got) == 2:
                ev.set()
        r = s.ask("SLOW one two three four five", on, ev)
        n = len(got)
        assert n == 2 and r.startswith("reply 2 to SLOW")
        # drained, so the same process answers the next turn and nothing stale leaks into it
        assert s.ask("after") == "reply 3 to after" and spawns(d) == 1
        s.close()
    finally:
        shutil.rmtree(d)


def test_session_cancel_undrainable_recycles():
    d = tempfile.mkdtemp()
    try:
        s = ClaudeSession(exe=mkfake(d), context="C")
        ev = threading.Event()
        threading.Timer(0.3, ev.set).start()
        t = time.time()
        s.ask("HANG now", None, ev)
        assert time.time() - t < 6
        assert s.ask("fresh") == "reply 2 to fresh"  # new process
        assert spawns(d) == 2
        s.close()
    finally:
        shutil.rmtree(d)


NEVER = r'''#!/usr/bin/env python3
import sys, time
for line in sys.stdin:
    time.sleep(60)
'''


def test_stall_does_not_block_next_ask():
    d = tempfile.mkdtemp()
    try:
        s = ClaudeSession(exe=mkfake(d), context="C")
        t = time.time()
        try:
            s.ask("HANG now", timeout=1)
            raise AssertionError("expected LLMError")
        except LLMError:
            pass
        assert time.time() - t < 2, time.time() - t
        assert s.ask("fresh", timeout=10) == "reply 2 to fresh"
        s.close()
    finally:
        shutil.rmtree(d)


def test_busy_lock_fails_fast():
    d = tempfile.mkdtemp()
    try:
        s = ClaudeSession(exe=mkfake(d), context="C")
        s.ask("warm", timeout=10)
        errs = []

        def stuck():
            try:
                s.ask("HANG now", timeout=3)
            except LLMError as e:
                errs.append(e)
        th = threading.Thread(target=stuck)
        th.start()
        time.sleep(0.3)
        t = time.time()
        try:
            s.ask("second", timeout=0.5)
            raise AssertionError("expected LLMError")
        except LLMError as e:
            assert "busy" in str(e), e
        assert time.time() - t < 1, time.time() - t
        th.join(6)
        assert errs
        s.close()
    finally:
        shutil.rmtree(d)


def test_warmup_never_finishes():
    d = tempfile.mkdtemp()
    try:
        exe = os.path.join(d, "claude")
        open(exe, "w").write(NEVER)
        os.chmod(exe, os.stat(exe).st_mode | stat.S_IEXEC)
        s = ClaudeSession(exe=exe, context="C")
        t = time.time()
        try:
            s.ask("x", timeout=1)
            raise AssertionError("expected LLMError")
        except LLMError:
            pass
        assert time.time() - t < 1.5, time.time() - t
        s.close()
    finally:
        shutil.rmtree(d)


def test_session_missing_exe():
    try:
        ClaudeSession(exe="/nonexistent/claude").ask("x", timeout=2)
    except (LLMError, OSError):
        return
    raise AssertionError("expected an error")


def test_real_haiku():
    if not shutil.which("claude") or os.environ.get("CALLREC_NO_REAL_LLM") == "1":
        print("SKIP test_real_haiku")
        return
    s = ClaudeSession("haiku", "Answer in one short sentence.", "Context: the product is called Zorblax.")
    try:
        s.ask("Reply with OK.")  # settle the first real turn
        t0, first, got = time.time(), [], []

        def on(x):
            first or first.append(time.time() - t0)
            got.append(x)
        r = s.ask("What is the product called?", on)
        assert "zorblax" in r.lower(), r
        print(f"  real haiku TTFT {first[0]:.2f}s total {time.time() - t0:.2f}s")
    finally:
        s.close()


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("PASS", name)
    print("ALL PASSED")
