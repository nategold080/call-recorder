"""End-to-end live assist: real engine.run() wiring, real LiveSTT + whisper-server, real socket server, a panel client
over the socket, injected FakeLLM. Optional second run with the real claude haiku. `python3 tests/test_assist_e2e.py`"""
import array
import contextlib
import json
import os
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

SCRATCH = os.environ.get("CALLREC_TEST_SCRATCH", os.path.join(tempfile.gettempdir(), "callrec-assist-tests"))
SR = 16000
PORT = 0  # each test engine owns an ephemeral whisper listener
CLIPS = ["What's your typical EBITDA add back on these deals?", "So what would something like this cost us?"]
FAILS = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""), flush=True)
    if not ok:
        FAILS.append(name)


def pcm_clip(text, d, i):
    aiff, wav = os.path.join(d, f"c{i}.aiff"), os.path.join(d, f"c{i}.wav")
    subprocess.run(["say", "-o", aiff, text], check=True)
    subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", aiff, wav], check=True)
    raw = open(wav, "rb").read()
    i = raw.index(b"data")
    a = array.array("h")
    a.frombytes(raw[i + 8:i + 8 + struct.unpack("<I", raw[i + 4:i + 8])[0]])
    # trim leading/trailing near-silence so the speech end is exact
    fr = 320
    loud = [k for k in range(0, len(a) - fr, fr) if max(abs(x) for x in a[k:k + fr]) > 300]
    return a[loud[0]:loud[-1] + fr]


def header(n):
    return (b"RIFF" + struct.pack("<I", 36 + n * 2) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, SR, SR * 2, 2, 16)
            + b"data" + struct.pack("<I", n * 2))


class Recorder(threading.Thread):
    """Grows sys.wav (+ silent mic.wav) in real time like the native recorder. self.ends = wall time of each clip end."""

    def __init__(self, d, clips, lead=1.0, gap=1.5):
        super().__init__(daemon=True)
        sig = array.array("h", [0] * int(lead * SR))
        self.marks = []
        for c in clips:
            sig += c
            self.marks.append(len(sig))
            sig += array.array("h", [0] * int(gap * SR))
        self.sig, self.d = sig, d
        self.t0 = None
        self.ends = []
        self.done = threading.Event()

    def run(self):
        paths = {n: os.path.join(self.d, n + ".wav") for n in ("sys", "mic")}
        fs = {n: open(p, "wb") for n, p in paths.items()}
        for f in fs.values():
            f.write(header(0))
            f.flush()
        self.t0 = time.time()
        pos, last_hdr, step = 0, time.time(), SR // 20
        while pos < len(self.sig):
            target = min(len(self.sig), int((time.time() - self.t0) * SR) // step * step + step)
            if target > pos:
                fs["sys"].write(self.sig[pos:target].tobytes())
                fs["mic"].write(array.array("h", [0] * (target - pos)).tobytes())
                pos = target
                for f in fs.values():
                    f.flush()
            if time.time() - last_hdr >= 1.0:
                last_hdr = time.time()
                for f in fs.values():
                    f.seek(0)
                    f.write(header(pos))
                    f.seek(0, 2)
                    f.flush()
            time.sleep(0.05)
        for f in fs.values():
            f.seek(0)
            f.write(header(pos))
            f.close()
        self.done.set()

    def end_wall(self, k):
        return self.t0 + self.marks[k] / SR


class Panel:
    def __init__(self, path):
        self.s = socket.socket(socket.AF_UNIX)
        self.s.connect(path)
        self.msgs = []  # (wall, msg)
        self.cv = threading.Condition()
        threading.Thread(target=self._rd, daemon=True).start()

    def _rd(self):
        buf = b""
        while True:
            try:
                d = self.s.recv(65536)
            except OSError:
                return
            if not d:
                return
            buf += d
            while b"\n" in buf:
                ln, buf = buf.split(b"\n", 1)
                with self.cv:
                    self.msgs.append((time.time(), json.loads(ln)))
                    self.cv.notify_all()

    def send(self, cmd):
        self.s.sendall((json.dumps(cmd) + "\n").encode())

    def wait(self, pred, timeout, start=0):
        end = time.time() + timeout
        with self.cv:
            while True:
                for w, m in self.msgs[start:]:
                    if pred(m):
                        return w, m
                if time.time() >= end:
                    return None, None
                self.cv.wait(0.1)


def setup(root):
    cfgp = os.path.join(root, "config.json")
    adir = os.path.join(root, "audio")
    os.makedirs(adir, exist_ok=True)
    json.dump({"audio_dir": adir, "assist_whisper_port": PORT, "assist_filler_delay": 5.0}, open(cfgp, "w"))
    os.environ["CALLREC_CONFIG"] = cfgp
    os.environ.pop("CALLREC_DIR", None)
    from callrec import core
    from callrec.assist import prep
    prep.add("term", "EBITDA", "Earnings before interest, taxes, depreciation and amortization.", source="general knowledge")
    prep.add("card", "How much does it cost?", "Plans start at $10k per year.")
    return core, prep, adir


def start_call(core, sid):
    d = core.sdir(sid)
    os.makedirs(d, exist_ok=True)
    t0 = time.time()
    core.meta(sid, started=t0, key=None, label=None, integration=None, source="recorded", status="recording",
              segments=[{"n": 1, "started": t0}])
    core.state(recording={"id": sid, "pid": os.getpid(), "started": t0, "company": "", "sys": "app", "segment": 1})
    return d


def launch(sid, llm, router, sockp):
    from callrec.assist import decide, engine
    errs = []

    def go():
        try:
            # Inject all providers in the fake run, including labels/fillers. An
            # installed API key must not turn a synthetic test into a network call.
            dec = mock.Mock()
            dec.decide.side_effect = lambda *a, **kw: decide.Decision(None, 0, 0, "test")
            guard = mock.patch.object(decide, "make", return_value=dec) if llm is not None else contextlib.nullcontext()
            with guard:
                engine.run(sid, llm=llm, router=router)
        except BaseException as e:  # noqa: BLE001
            import traceback
            errs.append(traceback.format_exc())
    t = threading.Thread(target=go, daemon=True)
    t.start()
    end = time.time() + 20
    while time.time() < end and not os.path.exists(sockp):
        time.sleep(0.05)
    return t, errs


def stop_call(core, t):
    core.state(recording=None)
    t.join(20)


def kill_children():
    # Only reap processes this test owns; never kill another engine by port.
    kids = subprocess.run(["pgrep", "-P", str(os.getpid())], capture_output=True, text=True).stdout.split()
    for p in kids:
        cmd = subprocess.run(["ps", "-o", "command=", "-p", p], capture_output=True, text=True).stdout
        if "claude" in cmd or "whisper" in cmd:
            try:
                os.kill(int(p), signal.SIGKILL)
                os.waitpid(int(p), 0)
            except OSError:
                pass


def fake_run(core, root, sockp, clips):
    from callrec.assist import llm as llmmod, route, log
    sid = "2026-10-23-120000"
    from callrec.assist import prep
    data = prep.load_for_call(sid)
    cards = data["cards"]
    cid = cards[0]["id"]
    router = route.HaikuRouter(list(cards) + list(data["terms"]), session=llmmod.FakeLLM(lambda p: cid and ("1" if "cost" in p.lower() else "NONE")))
    answers = llmmod.FakeLLM(lambda p: "[docs] Plans start at ten thousand dollars a year. It scales with seats.", tps=15)
    d = start_call(core, sid)
    rec = Recorder(d, clips)
    rec.start()
    t, errs = launch(sid, answers, router, sockp)
    check("engine.run started (socket up)", os.path.exists(sockp), "; ".join(e[-300:] for e in errs))
    if not os.path.exists(sockp):
        return
    p = Panel(sockp)
    p.send({"cmd": "hello"})
    w, st = p.wait(lambda m: m.get("type") == "state", 5)
    check("hello -> state", st is not None and st.get("mode") == "manual", str(st))
    st_ = core.state().get("assist") or {}
    check("state.json has assist block", st_.get("sid") == sid and st_.get("sock") == sockp, str(st_))

    w1, termc = p.wait(lambda m: m.get("type") == "card" and m["kind"] == "TERM", 25)
    check("TERM card for EBITDA", termc is not None and termc["title"] == "EBITDA", str(termc))
    while rec.t0 is None:
        time.sleep(0.05)
    if termc:
        lat = w1 - rec.end_wall(0)
        check("TERM latency < 2.0 s", lat < 2.0, f"{lat:.2f} s from end of speech")
    w2, cardc = p.wait(lambda m: m.get("type") == "card" and m["kind"] == "CARD", 25)
    check("CARD card for cost question", cardc is not None and "cost" in cardc["title"].lower(), str(cardc))
    if cardc:
        lat = w2 - rec.end_wall(1)
        check("CARD latency < 2.0 s", lat < 2.0, f"{lat:.2f} s from end of speech")
        check("CARD text is the prepared answer", cardc["text"].startswith("Plans start"), cardc["text"])

    n0 = len(p.msgs)
    p.send({"cmd": "down"})
    w3, first = p.wait(lambda m: m.get("type") == "card" and m["kind"] == "ANSWER", 10, n0)
    check("down -> ANSWER card streams", first is not None and first["streaming"], str(first))
    w4, fin = p.wait(lambda m: m.get("type") == "card" and m["kind"] == "ANSWER" and not m["streaming"], 10, n0)
    seen = [m for _, m in p.msgs[n0:] if m.get("type") == "card" and m["kind"] == "ANSWER"]
    check("ANSWER finishes with source docs", fin is not None and fin["source"] == "our docs" and len(seen) >= 2,
          f"{len(seen)} updates; {fin and fin['text']}")
    n1 = len(p.msgs)
    p.send({"cmd": "up"})
    w5, au = p.wait(lambda m: m.get("type") == "state" and m["mode"] == "auto", 5, n1)
    check("up -> state auto", au is not None, str(au))
    time.sleep(0.3)
    rec.done.wait(30)
    stop_call(core, t)
    check("engine exited and cleared state.assist", not t.is_alive() and "assist" not in core.state(), str(core.state()))
    lines = [json.loads(x) for x in open(os.path.join(d, "assist.jsonl"))]
    recs = [r for r in lines if "event" not in r]
    kinds = {r["kind"] for r in recs}
    check("assist.jsonl has TERM/CARD/ANSWER records", {"TERM", "CARD", "ANSWER"} <= kinds, str(kinds))
    check("records have lat_first and lat_done", all(isinstance(r.get("lat_first"), float) and isinstance(r.get("lat_done"), float)
                                                      for r in recs), str([(r["kind"], r.get("lat_first")) for r in recs]))
    md = log.render_md(d)
    print(md)
    check("render_md Assist lines", "TERM" in md and "CARD (prepared)" in md and "ANSWER (our docs)" in md and "first" in md, md)


def haiku_run(core, root, sockp):
    from callrec.assist import prep
    sid = "2026-10-23-120100"
    d = start_call(core, sid)
    clip = pcm_clip("What would something like this cost us?", root, 9)
    rec = Recorder(d, [clip], lead=1.0, gap=2.0)
    rec.start()
    t, errs = launch(sid, None, None, sockp)  # real HaikuRouter + real ClaudeSession
    if not os.path.exists(sockp):
        check("haiku: engine started", False, "; ".join(e[-300:] for e in errs))
        return
    p = Panel(sockp)
    p.send({"cmd": "hello"})
    w, cardc = p.wait(lambda m: m.get("type") == "card" and m["kind"] == "CARD", 30)
    check("haiku: router routed the paraphrase to the cost card", cardc is not None, str(cardc))
    if cardc:
        print(f"haiku route latency: {w - rec.end_wall(0):.2f} s from end of speech")
    rec.done.wait(30)
    n0 = len(p.msgs)
    tp = time.time()
    p.send({"cmd": "down"})
    w1, first = p.wait(lambda m: m.get("type") == "card" and m["kind"] == "ANSWER", 60, n0)
    w2, fin = p.wait(lambda m: m.get("type") == "card" and m["kind"] == "ANSWER" and not m["streaming"], 60, n0)
    check("haiku: ANSWER arrives", first is not None and fin is not None, str(fin))
    if first and fin:
        print(f"haiku answer TTFT {w1 - tp:.2f} s, done {w2 - tp:.2f} s: {fin['text']}")
    stop_call(core, t)


def main():
    os.makedirs(SCRATCH, exist_ok=True)
    root = tempfile.mkdtemp(dir=SCRATCH)
    sockd = tempfile.mkdtemp(prefix="cr-", dir="/tmp")  # unix socket paths are limited to ~100 chars
    sockp = os.path.join(sockd, "assist.sock")
    os.environ["CALLREC_ASSIST_SOCK"] = sockp
    try:
        for tool in ("say", "afconvert", "whisper-server"):
            if not shutil.which(tool):
                print(f"SKIP: {tool} not found")
                return 0
        core, prep, adir = setup(root)
        clips = [pcm_clip(c, root, i) for i, c in enumerate(CLIPS)]
        fake_run(core, root, sockp, clips)
        if shutil.which("claude") and not os.environ.get("CALLREC_NO_REAL_LLM"):
            kill_children()
            haiku_run(core, root, sockp)
        else:
            print("SKIP real haiku run (no claude or CALLREC_NO_REAL_LLM set)")
    except Exception:
        import traceback
        traceback.print_exc()
        check("no exception", False)
    finally:
        kill_children()
        shutil.rmtree(sockd, ignore_errors=True)
    print("FAILED: " + ", ".join(FAILS) if FAILS else "ALL PASS")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
