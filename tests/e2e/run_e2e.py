"""End-to-end live assist on a real WebRTC call, on this Mac, with real audio.

Two headful Playwright Chromium processes call each other over WebRTC (tests/e2e/call.html, signaling served here).
THEM's mic is a fake device fed from a `say -v Samantha` WAV (tests/e2e/script.py). US plays THEM out of the speakers
(the recorder's system-audio tap hears it as "Them") and sends the "Call Recorder Mic" (the push-to-ask virtual mic).
The hotkeys are synthesized as HID key events (tests/e2e/keys.swift). Push-to-ask: hold ⌃⌥Space while the push-to-ask
question plays through the speakers into the real Mac mic. "Our" voice (that question and US_LINE) is played by
tests/e2e/speaker.swift, a process the recorder leaves out of the system-audio tap (tap_exclude_pids), so it reaches
the mic like Nate talking but is not "Them" and not part of the echo reference. The recorder also keeps the raw mic
(mic_keep_raw: mic-raw.wav), so mic echo cancellation is measured A/B on the same audio: Them speech left in the mic
track, Them lines whisper transcribes from it, and our line's word accuracy. Everything is a personal call (nothing
goes to a hub).

    python3 tests/e2e/run_e2e.py [--keep] [--out DIR] [--sid SID]   (--sid: re-run only the assertions on an existing call)

Needs Playwright (it re-runs itself under $E2E_PY, else ~/git-mirrors/fractional-ops/.venv/bin/python, if the current
python lacks it). Writes run artifacts to --out DIR or $E2E_OUT (default: <temp dir>/callrec-e2e/run-<date-time>/; the built Swift
helpers go to $E2E_SCRATCH, default <temp dir>/callrec-e2e) and prints PASS/FAIL
lines; exits non-zero on any FAIL. Results JSON: <out>/results.json.
"""
import array
import difflib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, REPO)
sys.path.insert(0, HERE)

try:
    import playwright  # noqa: F401
except ImportError:
    py = os.environ.get("E2E_PY") or os.path.expanduser("~/git-mirrors/fractional-ops/.venv/bin/python")
    if os.path.exists(py) and not os.environ.get("E2E_REEXEC"):
        os.environ["E2E_REEXEC"] = "1"
        os.execv(py, [py] + sys.argv)
    sys.exit("playwright missing: pip install playwright && playwright install chromium (or set E2E_PY)")

from script import LEAD, LINES, PREP_CARDS, PREP_TERMS, PTT_PHRASE, TAIL, US_LINE  # noqa: E402

SCRATCH = os.environ.get("E2E_SCRATCH") or os.path.join(tempfile.gettempdir(), "callrec-e2e")  # built helpers
OUT = (sys.argv[sys.argv.index("--out") + 1] if "--out" in sys.argv[:-1] else None) or os.environ.get("E2E_OUT") or \
    os.path.join(SCRATCH, time.strftime("run-%Y%m%d-%H%M%S"))
CFG = os.environ.get("CALLREC_CONFIG") or os.path.expanduser("~/.config/call-recorder/config.json")
CALLREC = shutil.which("callrec") or os.path.expanduser("~/.local/bin/callrec")
PANEL_LOG = os.path.join(OUT, "panel.jsonl")
SR = 48000
KC = {"down": 125, "up": 126, "left": 123, "right": 124, "f": 3, "space": 49}
RESULTS, EVENTS = [], []


def log(msg):
    line = f"{time.strftime('%H:%M:%S')} {msg}"
    print(line, flush=True)
    EVENTS.append(line)


def check(name, ok, detail="", warn=False):
    tag = "PASS" if ok else ("WARN" if warn else "FAIL")
    print(f"{tag} {name}" + (f"  [{detail}]" if detail else ""), flush=True)
    RESULTS.append({"name": name, "status": tag, "detail": str(detail)})
    return ok


def sh(*a, **kw):
    return subprocess.run(list(a), capture_output=True, text=True, **kw)


def callrec(*a, timeout=60):
    r = sh(CALLREC, *a, timeout=timeout)
    return (r.stdout + r.stderr).strip()


# ---------------------------------------------------------------- audio
def read_wav(path):
    with wave.open(path) as w:
        assert w.getsampwidth() == 2
        a = array.array("h")
        a.frombytes(w.readframes(w.getnframes()))
        if w.getnchannels() == 2:
            a = a[::2]
        return a, w.getframerate()


def trim(a, sr, thr=300):
    fr = sr // 100
    ix = [i for i in range(0, len(a) - fr, fr) if max(abs(x) for x in a[i:i + fr]) > thr]
    return a[ix[0]:ix[-1] + fr] if ix else a


def make_prospect(d):
    """prospect.wav (48 kHz mono s16) and timeline [{key, start, end}] in seconds from the start of the file."""
    out = array.array("h", bytes(2 * int(LEAD * SR)))
    tl = []
    for i, ln in enumerate(LINES):
        aiff, wav = os.path.join(d, f"l{i}.aiff"), os.path.join(d, f"l{i}.wav")
        sh("say", "-v", "Samantha", "-o", aiff, ln["text"], check=True)
        sh("afconvert", "-f", "WAVE", "-d", f"LEI16@{SR}", "-c", "1", aiff, wav, check=True)
        a, _ = read_wav(wav)
        a = trim(a, SR)
        start = len(out) / SR
        out.extend(a)
        tl.append({"key": ln["key"], "start": start, "end": len(out) / SR})
        out.extend(bytes(2 * int(ln["gap"] * SR)))
    out.extend(bytes(2 * int(TAIL * SR)))
    p = os.path.join(d, "prospect.wav")
    with wave.open(p, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(out.tobytes())
    return p, tl


# ---------------------------------------------------------------- signaling + collection server
class Hub:
    def __init__(self):
        self.q = {"us": [], "them": []}
        self.lock = threading.Lock()
        self.rms, self.gum, self.logs, self.connected, self.rec_start = [], {}, [], {}, None


HUB = Hub()


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body=b"", ctype="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/call.html"):
            return self._send(200, open(os.path.join(HERE, "call.html"), "rb").read(), "text/html")
        if self.path.startswith("/signal?for="):
            who = self.path.split("=", 1)[1]
            with HUB.lock:
                msgs, HUB.q[who] = HUB.q.get(who, []), []
            return self._send(200, json.dumps(msgs).encode())
        self._send(404)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n)
        p = self.path
        if p == "/upload":
            open(os.path.join(OUT, "us-sent.webm"), "wb").write(body)
            return self._send(200, b"{}")
        try:
            obj = json.loads(body or b"{}")
        except ValueError:
            return self._send(400)
        with HUB.lock:
            if p.startswith("/signal?to="):
                HUB.q.setdefault(p.split("=", 1)[1], []).append(obj)
            elif p == "/rms":
                HUB.rms.extend(obj)
            elif p == "/gum":
                HUB.gum[obj["role"]] = obj["t"]
            elif p == "/log":
                HUB.logs.append(obj)
            elif p == "/connected":
                HUB.connected[obj["role"]] = obj["t"]
            elif p == "/rec_start":
                HUB.rec_start = obj["t"]
        self._send(200, b"{}")


def serve():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


# ---------------------------------------------------------------- keys, volume, config
KEYS_BIN = os.path.join(SCRATCH, "keys")


def build_keys():
    os.makedirs(SCRATCH, exist_ok=True)
    src = os.path.join(HERE, "keys.swift")
    if not os.path.exists(KEYS_BIN) or os.path.getmtime(KEYS_BIN) < os.path.getmtime(src):
        sh("swiftc", "-O", src, "-o", KEYS_BIN, check=True)


SPEAKER_BIN = os.path.join(SCRATCH, "speaker")


def build_speaker():
    src = os.path.join(HERE, "speaker.swift")
    if not os.path.exists(SPEAKER_BIN) or os.path.getmtime(SPEAKER_BIN) < os.path.getmtime(src):
        sh("swiftc", "-O", src, "-o", SPEAKER_BIN, check=True)


class Speaker:
    """Our voice through the speakers, from one process the system-audio tap leaves out (tests/e2e/speaker.swift)."""

    def __init__(self):
        self.p = subprocess.Popen([SPEAKER_BIN], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        line = self.p.stdout.readline().split()
        if not line or line[0] != "ready":
            raise RuntimeError(f"speaker helper did not start: {line}")
        self.pid = int(line[1])

    def play(self, path):
        self.p.stdin.write(path + "\n")
        self.p.stdin.flush()
        r = self.p.stdout.readline().split()
        return (float(r[1]), float(r[2])) if r and r[0] == "done" else (None, None)

    def close(self):
        try:
            self.p.stdin.close()
            self.p.wait(5)
        except Exception:
            self.p.kill()


def phrase_wav(d, name, text):
    p = os.path.join(d, name)
    sh("say", "-o", p, "--file-format=WAVE", "--data-format=LEI16@48000", text, check=True)
    return p


def key(action, name):
    log(f"key {action} ⌃⌥{name}")
    sh(KEYS_BIN, action, str(KC[name]))
    return time.time()


def volume(v=None):
    if v is None:
        return int(sh("osascript", "-e", "output volume of (get volume settings)").stdout.strip() or 50)
    sh("osascript", "-e", f"set volume output volume {int(v)}")


def set_cfg(**kw):
    c = json.load(open(CFG))
    old = {k: c.get(k, None) for k in kw}
    for k, v in kw.items():
        if v is None:
            c.pop(k, None)
        else:
            c[k] = v
    tmp = CFG + ".e2e.tmp"
    json.dump(c, open(tmp, "w"), indent=1)
    os.replace(tmp, CFG)
    return old


def coreaudiod_cpu(samples=4, gap=1.0):
    """Mean CPU % of coreaudiod over a few samples (ps), or None if it can't be read."""
    pid = (sh("pgrep", "-x", "coreaudiod").stdout.split() or [None])[0]
    vals = []
    for i in range(samples if pid else 0):
        try:
            vals.append(float(sh("ps", "-o", "%cpu=", "-p", pid).stdout.strip()))
        except ValueError:
            pass
        if i < samples - 1:
            time.sleep(gap)
    return sum(vals) / len(vals) if vals else None


def apps_running():
    r = sh("lsappinfo", "list").stdout
    return set(re.findall(r'^\s*\d+\) "([^"]+)"', r, re.M))


# ---------------------------------------------------------------- personal call, assist left off
def personal_off_phase():
    """A personal call where nobody turns assist on: no engine, so nothing goes to OpenAI or Claude live."""
    st = callrec("status")
    if not st.startswith("Not recording"):
        return {"skipped": st}
    out = callrec("start", "personal")
    m = re.search(r"Recording (\S+)", out)
    sid = m.group(1) if m else None
    log(f"personal-off call {sid}")
    time.sleep(3)
    vol0 = volume()
    volume(40)
    sh("say", "-v", "Samantha", "synthetic test line And what is your EBITDA?")
    volume(vol0)
    time.sleep(4)
    procs = sh("pgrep", "-fl", "callrec assist (run|auto)").stdout
    status = callrec("assist", "status")
    callrec("stop", timeout=120)
    cdir = os.path.join(os.path.expanduser("~/call-recorder"), sid) if sid else ""
    recs = jl(os.path.join(cdir, "assist.jsonl"))
    return {"sid": sid, "status": status, "procs": procs.strip(),
            "llm_events": [r for r in recs if r.get("event") in ("decision", "context") or r.get("kind")]}


def hub_test(sid):
    """File a copy of the e2e call through a throwaway integration (temp config, temp audio dir, temp project whose
    file hook just saves what it gets) and return what the hub would have received."""
    from callrec import core as _core
    t = os.path.join(OUT, "hubtest")
    shutil.rmtree(t, ignore_errors=True)
    adir, proj = os.path.join(t, "calls"), os.path.join(t, "proj")
    os.makedirs(adir)
    os.makedirs(proj)
    shutil.copytree(_core.sdir(sid), os.path.join(adir, sid))
    json.dump({"name": "e2etest", "file": ["python3", "hook.py"]}, open(os.path.join(proj, ".callrecorder.json"), "w"))
    open(os.path.join(proj, "hook.py"), "w").write(
        "import json, shutil, sys\n"
        "shutil.copy(sys.argv[1], 'received.md'); shutil.copy(sys.argv[2], 'received_meta.json')\n"
        "open('received_payload.json', 'w').write(sys.stdin.read())\n"
        "print(json.dumps({'ref': 'e2e-1'}))\n")
    c = json.load(open(CFG))
    c.update(audio_dir=adir, projects=[proj], assist_default=False, summary=False)
    tcfg = os.path.join(t, "config.json")
    json.dump(c, open(tcfg, "w"))
    m = json.load(open(os.path.join(adir, sid, "meta.json")))
    m.update(status="done", filed=None, integration=None, key=None)
    json.dump(m, open(os.path.join(adir, sid, "meta.json"), "w"))
    r = subprocess.run([CALLREC, "file", sid, "e2etest:test.co"], capture_output=True, text=True, timeout=120,
                       env=dict(os.environ, CALLREC_CONFIG=tcfg))
    got = {"out": (r.stdout + r.stderr).strip()[-300:]}
    for f in ("received.md", "received_meta.json", "received_payload.json"):
        p = os.path.join(proj, f)
        got[f] = open(p).read() if os.path.exists(p) else None
    return got


# ---------------------------------------------------------------- the call
def run_call():
    os.makedirs(OUT, exist_ok=True)
    st = callrec("status")
    if not st.startswith("Not recording"):
        sys.exit(f"a recording is running; not starting the e2e call:\n{st}")
    cpu = coreaudiod_cpu()
    if cpu is not None and cpu > 50:
        sys.exit(f"coreaudiod is already busy ({cpu:.0f}% CPU) before the run: audio timing would be unreliable. "
                 "Restart it (sudo killall coreaudiod) and re-run.")
    build_keys()
    build_speaker()
    try:
        pers = personal_off_phase()
    except Exception as e:
        pers = {"error": repr(e)}
    json.dump(pers, open(os.path.join(OUT, "personal_off.json"), "w"), indent=1)
    wav, tl = make_prospect(OUT)
    json.dump(tl, open(os.path.join(OUT, "timeline.json"), "w"), indent=1)
    log(f"prospect.wav {os.path.getsize(wav) // 1024} KB, {len(tl)} lines, out {OUT}")

    # test prep at call scope (it moves into the call folder when the recording starts; nothing persists elsewhere)
    for q, a in PREP_CARDS:
        callrec("prep", "add-card", q, a, "--call", "next", "--no-define")
    for t, d in PREP_TERMS:
        callrec("prep", "add-term", t, d, "--call", "next", "--no-define")
    spk = Speaker()
    ptt_wav, us_wav = phrase_wav(OUT, "ptt.wav", PTT_PHRASE), phrase_wav(OUT, "us.wav", US_LINE)
    old_cfg = set_cfg(assist_default=True, assist_panel_log=PANEL_LOG, mic_keep_raw=True, tap_exclude_pids=[spk.pid])

    vol0 = volume()
    volume(40)
    apps0 = apps_running()
    srv = serve()
    base = f"http://127.0.0.1:{srv.server_address[1]}/call.html"
    from playwright.sync_api import sync_playwright

    sid, them_b, us_b, info = None, None, None, {"vol0": vol0, "old_cfg": old_cfg}
    try:
        out = callrec("start", "personal", "--app", "Chromium")
        log(out.splitlines()[0] if out else "start: no output")
        m = re.search(r"Recording (\S+)", out)
        sid = m.group(1) if m else json.loads(open(os.path.expanduser("~/call-recorder/state.json")).read())["recording"]["id"]
        info["sid"] = sid
        cdir = os.path.join(os.path.expanduser("~/call-recorder"), sid)
        # a personal call starts with assist off (default-on is for matched project calls): turn it on, as Nate would
        time.sleep(2)
        info["assist_default_on_personal"] = not callrec("assist", "status").startswith("assist off")
        if callrec("assist", "status").startswith("assist off"):
            log(callrec("assist", "on", sid))
        # wait for the engine (socket up, panel armed) and give its sessions time to warm
        t_end = time.time() + 60
        while time.time() < t_end:
            a = json.load(open(os.path.expanduser("~/call-recorder/state.json"))).get("assist") or {}
            if a.get("sock") and os.path.exists(PANEL_LOG) and '"armed":true' in open(PANEL_LOG).read():
                break
            time.sleep(0.5)
        log(f"assist up: {callrec('assist', 'status')[:160]}")
        time.sleep(float(os.environ.get("E2E_WARM", "8")))

        with sync_playwright() as p:
            common = ["--autoplay-policy=no-user-gesture-required", "--use-fake-ui-for-media-stream"]
            them_b = p.chromium.launch(headless=False, args=common + [
                "--use-fake-device-for-media-stream", f"--use-file-for-fake-audio-capture={wav}%noloop"])
            us_b = p.chromium.launch(headless=False, args=common)
            them = them_b.new_page()
            them.goto(base + "?role=them")
            us = us_b.new_page()
            us.goto(base + "?role=us")
            t_end = time.time() + 30
            while time.time() < t_end and not ({"us", "them"} <= set(HUB.connected) and "them" in HUB.gum):
                time.sleep(0.2)
            log(f"connected {HUB.connected}, gum {HUB.gum}")
            if "them" not in HUB.gum:
                raise RuntimeError("THEM peer never got its mic: " + json.dumps(HUB.logs[-5:]))
            T0 = HUB.gum["them"]
            info["T0"] = T0
            at = lambda s: T0 + s  # noqa: E731
            wait_until = lambda t: time.sleep(max(0.0, t - time.time()))  # noqa: E731
            acts = {}
            for ln, seg in zip(LINES, tl):
                if ln.get("exp") == "down":
                    wait_until(at(seg["start"] + ln.get("press", 0.5) * (seg["end"] - seg["start"])))
                    acts["down_press"] = key("tap", "down")
                act = ln.get("act")
                if not act:
                    continue
                wait_until(at(seg["end"] + 2.0))
                if act in ("auto_on", "auto_off"):
                    acts[act] = key("tap", "up")
                elif act == "history":
                    wait_until(at(seg["end"] + 6.0))
                    acts["left1"] = key("tap", "left"); time.sleep(1.0)
                    acts["left2"] = key("tap", "left"); time.sleep(1.0)
                    acts["right1"] = key("tap", "right"); time.sleep(1.0)
                    acts["fmt1"] = key("tap", "f"); time.sleep(1.5)
                    acts["fmt2"] = key("tap", "f")
                elif act == "us":
                    wait_until(at(seg["end"] + 1.5))
                    log("us: our line through the speakers")
                    acts["us_start"], acts["us_end"] = spk.play(us_wav)
                elif act == "ptt":
                    wait_until(at(seg["end"] + 5.0))   # a clear pause first, so whisper keeps the line apart
                    log("key hold ⌃⌥space")
                    holder = subprocess.Popen([KEYS_BIN, "hold", str(KC["space"])], stdin=subprocess.PIPE, text=True)
                    acts["ptt_down"] = time.time()
                    time.sleep(0.5)
                    acts["say_start"], acts["say_end"] = spk.play(ptt_wav)
                    time.sleep(0.6)
                    holder.stdin.write("\n"); holder.stdin.flush(); holder.wait(5)
                    acts["ptt_up"] = time.time()
                    log("key release ⌃⌥space")
            wait_until(at(tl[-1]["end"] + LINES[-1]["gap"]))
            info["acts"] = acts
            # end of call: US stops recording what it sent, then its window closes (releases the mic)
            try:
                size = us.evaluate("window.__stopRec()")
                log(f"us-sent.webm {size} bytes")
            except Exception as e:
                log(f"stopRec failed: {e}")
            info["rec_start"] = HUB.rec_start
            info["us_close"] = time.time()
            us_b.close()
            us_b = None
            log("US window closed")
            t_end = time.time() + 30
            while time.time() < t_end:
                if (json.load(open(os.path.join(cdir, "meta.json"))).get("status") or "") != "recording":
                    break
                time.sleep(0.5)
            info["stopped_seen"] = time.time()
            them_b.close()
            them_b = None
    finally:
        for b in (us_b, them_b):
            try:
                b and b.close()
            except Exception:
                pass
        volume(vol0)
        spk.close()
        set_cfg(**{k: v for k, v in old_cfg.items() if k != "assist_panel_log"})
        if sid and callrec("status").startswith("Recording"):
            log("recording still running after the call: stopping it")
            callrec("stop", timeout=600)
        with HUB.lock:
            json.dump(HUB.rms, open(os.path.join(OUT, "us-sent-rms.json"), "w"))
            json.dump(HUB.logs, open(os.path.join(OUT, "peer-logs.json"), "w"), indent=1)
        info["apps_new"] = sorted(apps_running() - apps0)
        json.dump(info, open(os.path.join(OUT, "info.json"), "w"), indent=1)
    # wait for transcript (processing runs in the background after auto-stop), then turn the panel log off
    t_end = time.time() + 600
    while time.time() < t_end and not os.path.exists(os.path.join(cdir, "transcript.md")):
        time.sleep(3)
    time.sleep(3)
    set_cfg(assist_panel_log=None)
    return sid


# ---------------------------------------------------------------- assertions
def words(s):
    return re.findall(r"[a-z0-9']+", (s or "").lower())


def sim(a, b):
    return difflib.SequenceMatcher(None, words(a), words(b)).ratio()


def jl(path):
    out = []
    if os.path.exists(path):
        for line in open(path):
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    return out


def wav_of(cdir, name):
    """<cdir>/<name>.wav, or its m4a decoded into OUT (processing compresses the tracks)."""
    w = os.path.join(cdir, name + ".wav")
    if os.path.exists(w):
        return w
    if os.path.exists(os.path.join(cdir, name + ".m4a")):
        w = os.path.join(OUT, name + ".wav")
        sh("ffmpeg", "-y", "-loglevel", "error", "-i", os.path.join(cdir, name + ".m4a"), "-ar", "16000", "-ac", "1", w)
        return w
    return None


def heard(segs, text, a, b):
    """Share of `text`'s words that whisper segments overlapping [a, b] (seconds) contain, in order."""
    got = " ".join(t for s, e, t in segs if e >= a and s <= b)
    want = words(text)
    m = difflib.SequenceMatcher(None, want, words(got), autojunk=False)
    return sum(blk.size for blk in m.get_matching_blocks()) / max(1, len(want))


def aec_checks(cdir, info, tl):
    """Mic echo cancellation, A/B on the same call: mic-raw.wav (what the mic heard) vs mic.wav (what was recorded)."""
    from callrec import transcript as ctr
    rj = json.load(open(os.path.join(cdir, "recorder.json"))) if os.path.exists(os.path.join(cdir, "recorder.json")) else {}
    st = rj.get("mic_echo_stats") or {}
    check("aec: the recorder echo-cancelled the mic (recorder.json)", rj.get("mic_echo_cancel") == "on",
          f"{rj.get('mic_echo_cancel')}; delay {st.get('delay_ms')} ms (conf {st.get('delay_conf')}), tap excluded {rj.get('tap_excluded')}")
    raw, done, sysw = os.path.join(cdir, "mic-raw.wav"), wav_of(cdir, "mic"), wav_of(cdir, "sys")
    meta = json.load(open(os.path.join(cdir, "meta.json")))
    T0, acts = info.get("T0"), info.get("acts") or {}
    if not (os.path.exists(raw) and done and T0 and rj.get("started")):
        check("aec: raw and processed mic tracks to compare", False, f"raw {os.path.exists(raw)} processed {done} T0 {T0}")
        return
    off = T0 - rj["started"]           # prospect-file seconds -> track seconds
    wins = [(seg["key"], seg["start"] + off + 0.4, seg["end"] + off - 0.2) for seg in tl]
    lvl = lambda p, ws: math.sqrt(sum(ctr.rms(p, a, b) ** 2 * (b - a) for _, a, b in ws) / sum(b - a for _, a, b in ws))  # noqa: E731
    db = lambda x, y: 20 * math.log10(x / y) if x > 0 and y > 0 else float("nan")  # noqa: E731
    r_raw, r_aec, r_sys = lvl(raw, wins), lvl(done, wins), lvl(sysw, wins) if sysw else 0
    later = wins[1:]
    att, att_later = db(r_raw, r_aec), db(lvl(raw, later), lvl(done, later))
    # whisper on both tracks: which Them lines does it transcribe from the mic?
    segs_aec = ctr.load_segs(os.path.join(cdir, "mic.json"))
    segs_raw = ctr.transcribe([raw], lambda m: None).get(raw) or []
    them_text = {ln["key"]: ln["text"] for ln in LINES}
    dup = lambda segs: [k for k, a, b in wins if heard(segs, them_text[k], a - 1, b + 2) >= 0.5]  # noqa: E731
    d_raw, d_aec = dup(segs_raw), dup(segs_aec)
    us = {}
    if acts.get("us_start"):
        a, b = acts["us_start"] - rj["started"], acts["us_end"] - rj["started"]
        us = {"acc_raw": round(heard(segs_raw, US_LINE, a - 1, b + 3), 2), "acc_aec": round(heard(segs_aec, US_LINE, a - 1, b + 3), 2),
              "level_db": round(db(ctr.rms(done, a + 0.3, b - 0.2), ctr.rms(raw, a + 0.3, b - 0.2)), 1)}
    info["aec"] = {"them_rms_raw": round(r_raw, 5), "them_rms_aec": round(r_aec, 5), "them_rms_sys": round(r_sys, 4),
                   "attenuation_db": round(att, 1), "attenuation_after_first_line_db": round(att_later, 1),
                   "dup_lines_raw": len(d_raw), "dup_lines_aec": len(d_aec), "dup_aec": d_aec, "us": us,
                   "delay_ms": st.get("delay_ms"), "them_lines": len(wins)}
    # what the push-to-ask forwarder sends the call (the raw mic, before the call app's own echo cancellation)
    rms = json.load(open(os.path.join(OUT, "us-sent-rms.json"))) if os.path.exists(os.path.join(OUT, "us-sent-rms.json")) else []
    if rms and acts.get("us_start"):
        ws = [(T0 + seg["start"] + 0.4, T0 + seg["end"] - 0.2) for seg in tl]
        them_b = [r[1] for r in rms if any(a <= r[0] <= b for a, b in ws)]
        us_b = [r[1] for r in rms if acts["us_start"] + 0.3 <= r[0] <= acts["us_end"] - 0.2]
        mean = lambda xs: math.sqrt(sum(x * x for x in xs) / len(xs)) if xs else 0  # noqa: E731
        info["aec"]["forwarder_them_rms"], info["aec"]["forwarder_us_rms"] = round(mean(them_b), 5), round(mean(us_b), 5)
    check("aec: Them speech left in the mic track >= 10 dB below the raw mic", att >= 10,
          f"raw {r_raw:.4f} -> {r_aec:.4f} RMS over {len(wins)} lines: {att:.1f} dB ({att_later:.1f} dB after the first line); Them track {r_sys:.3f}")
    check("aec: whisper transcribes at most 2 Them lines from the mic track (and fewer than from the raw mic)",
          len(d_aec) <= 2 and len(d_aec) < max(1, len(d_raw)), f"raw mic {len(d_raw)}/{len(wins)}, echo-cancelled {len(d_aec)} {d_aec}")
    check("aec: our own line survives (word accuracy >= 0.8)", us.get("acc_aec", 0) >= 0.8,
          f"echo-cancelled {us.get('acc_aec')} (raw {us.get('acc_raw')}), level {us.get('level_db')} dB vs raw")
    check("aec: our own line's level kept (within 3 dB of the raw mic)", us.get("level_db", -99) >= -3, f"{us.get('level_db')} dB")


def assess(sid):
    cdir = os.path.join(os.path.expanduser("~/call-recorder"), sid)
    info = json.load(open(os.path.join(OUT, "info.json"))) if os.path.exists(os.path.join(OUT, "info.json")) else {}
    tl = json.load(open(os.path.join(OUT, "timeline.json")))
    recs = jl(os.path.join(cdir, "assist.jsonl"))
    cards = [r for r in recs if r.get("kind")]
    events = [r for r in recs if r.get("event")]
    panel = jl(PANEL_LOG)
    acts = info.get("acts", {})
    T0 = info.get("T0")
    print(f"\n== assertions for {sid} ({len(cards)} cards, {len(events)} events, {len(panel)} panel lines)")
    for c in cards:
        print(f"   card {c.get('kind'):7} {c.get('trigger'):7} lat {c.get('lat_first')}  "
              f"q={c.get('title', '')[:70]!r} -> {c.get('text', '')[:80]!r}")

    def line_of(c):
        u = c.get("utterance") or c.get("title") or ""
        best = max(LINES, key=lambda ln: sim(u, ln["text"]))
        if sim(u, best["text"]) >= 0.5:
            return best["key"]
        if sim(u, PTT_PHRASE) >= 0.5:
            return "ptt_phrase"
        return None

    by = {}
    for c in cards:
        by.setdefault(line_of(c), []).append(c)
    lat = {}
    for ln in LINES:
        cs = [c for c in by.get(ln["key"], []) if c.get("kind") != "FILLER"]
        k, e = ln["key"], ln["exp"]
        if e == "none":
            check(f"{k}: nothing shown", not cs, "; ".join(f"{c['kind']}:{c.get('text', '')[:60]}" for c in cs))
        elif e == "card":
            hit = [c for c in cs if c["kind"] == "CARD" and sim(c.get("title"), ln["card"]) > 0.6]
            ok = check(f"{k}: prepared card shown", bool(hit), "; ".join(f"{c['kind']}:{c.get('title')}" for c in cs))
            if ok:
                lat[k] = hit[0].get("lat_first")
                check(f"{k}: card latency <= 2.0 s", (lat[k] or 99) <= 2.0, f"{lat[k]} s")
        elif e == "term":
            hit = [c for c in cs if c["kind"] == "TERM" and (c.get("title") or "").lower() == ln["term"].lower()]
            ok = check(f"{k}: term card shown", bool(hit), "; ".join(f"{c['kind']}:{c.get('title')}" for c in cs))
            if ok:
                lat[k] = hit[0].get("lat_first")
                check(f"{k}: term latency <= 2.0 s", (lat[k] or 99) <= 2.0, f"{lat[k]} s")
        elif e == "no_term":
            check(f"{k}: term not shown again", not [c for c in cs if c["kind"] == "TERM"],
                  "; ".join(f"{c['kind']}:{c.get('title')}" for c in cs))
            check(f"{k}: statement shows nothing", not cs, "; ".join(f"{c['kind']}:{c.get('text', '')[:60]}" for c in cs))
        elif e == "auto":
            hit = [c for c in cs if c["kind"] == "ANSWER" and c.get("trigger") == "auto"]
            ok = check(f"{k}: AUTO answered", bool(hit), "; ".join(f"{c['kind']}/{c.get('trigger')}" for c in cs))
            if ok:
                lat[k] = hit[0].get("lat_first")
                check(f"{k}: answer first text <= 2.5 s", (lat[k] or 99) <= 2.5, f"{lat[k]} s")
                check(f"{k}: question band = the question", sim(hit[0].get("title"), ln["text"]) >= 0.8, hit[0].get("title"))
                check(f"{k}: answer is substantive", len(words(hit[0].get("text"))) >= 5 and
                      not re.search(r"personal question|didn't catch|repeat", hit[0].get("text", ""), re.I), hit[0].get("text", "")[:120])
        elif e == "down":
            hit = [c for c in cs if c["kind"] == "ANSWER" and c.get("trigger") == "down"]
            ok = check(f"{k}: ↓ answered", bool(hit), "; ".join(f"{c['kind']}/{c.get('trigger')}" for c in cs))
            if ok:
                c = hit[0]
                # the band is the engine's short Q line: it must carry both halves (the offices said BEFORE the
                # press, and the how-long asked AFTER it)
                tt = (c.get("title") or "").lower()
                check(f"{k}: question band has the FULL question (↓ mid-sentence)",
                      bool(re.search(r"office|region", tt)) and bool(re.search(r"how long|take|timeline|train|implement", tt)),
                      c.get("title"))
                check(f"{k}: the answered utterance is the whole question, not the partial at the press",
                      "approval workflow" in (c.get("utterance") or "") and sim(c.get("utterance"), ln["text"]) >= 0.8,
                      (c.get("utterance") or "")[-80:])
                check(f"{k}: answer addresses the whole question",
                      bool(re.search(r"office|system|workflow", c.get("text", ""), re.I)) and
                      bool(re.search(r"timeline|week|month|date|plan|live|train|kickoff|implement", c.get("text", ""), re.I)),
                      c.get("text", "")[:160])
                lat[k] = c.get("lat_first")
                seg = tl[[x["key"] for x in tl].index(k)]
                if T0:
                    after_end = (c.get("t_first") or 0) - (T0 + seg["end"])
                    lat[k + "_after_end"] = round(after_end, 2)
                    check(f"{k}: answer first text <= 2.5 s after the question ended", after_end <= 2.5, f"{after_end:.2f} s")
    lat_all = [(c.get("kind"), c.get("trigger"), c.get("lat_first")) for c in cards]
    # ↓ mid-sentence: nothing about the half-said question shows until its final (an empty waiting ack is fine)
    if acts.get("down_press") and T0:
        # every title the panel shows between the press and the answer is either the waiting placeholder or carries
        # the end of the question (said after the press): never the half-said question
        t_ans = next((p["t"] for p in panel if p.get("ev") == "render" and p.get("kind") == "ANSWER"
                      and p.get("t", 0) > acts["down_press"]), acts["down_press"] + 15)
        before = [p for p in panel if p.get("ev") == "render" and acts["down_press"] <= p.get("t", 0) < t_ans]
        pre_id = next((p.get("id") for p in reversed(panel) if p.get("ev") == "render" and p.get("t", 0) < acts["down_press"]), None)
        whole = re.compile(r"how long|take|timeline|trained|implementation|typi", re.I)
        bad = [p for p in before if p.get("id") != pre_id or p.get("ack")]
        bad = [p for p in bad if p.get("title") and not p["title"].startswith("Waiting for") and not whole.search(p["title"])]
        check("long: no partial card, title or answer before the question's final", not bad,
              "; ".join(f"{p.get('kind') or 'ack'}:{p.get('title', '')[:40]}" for p in bad[:4]))
    # no invented figures: every price/amount/percentage/duration in a generated answer is in the prep or the call
    from callrec.assist.engine import ungrounded_figures
    said = "\n".join(ln["text"] for ln in LINES) + "\n" + PTT_PHRASE + "\n" + \
        "\n".join(f"{q} {a}" for q, a in PREP_TERMS)
    pricing = re.compile(r"\b(cost|price|pricing|how much|charge|fee)\b", re.I)
    inv = [(c["id"], ungrounded_figures(c.get("text", ""), said + ("\n" + "\n".join(a for _, a in PREP_CARDS)
            if pricing.search((c.get("title") or "") + " " + (c.get("utterance") or "")) else "")))
           for c in cards if c["kind"] == "ANSWER"]
    inv = [x for x in inv if x[1]]
    check("answers state no figures beyond prep and the call", not inv, f"{inv}")
    # terms once
    terms = [c for c in cards if c["kind"] == "TERM"]
    check("terms once: EBITDA TERM card shown exactly once", sum(1 for c in terms if c.get("title", "").lower() == "ebitda") == 1,
          f"{len(terms)} TERM cards")
    # no self-talk: no card text addressed to/about the assistant, no card triggered by our own mic lines
    selftalk = [c for c in cards if re.search(r"\b(as an ai|i'm an ai|language model|i can't run|i cannot run|i can't open|i'm unable)\b",
                                              c.get("text", ""), re.I)]
    check("no assistant self-talk in cards", not selftalk, "; ".join(c.get("text", "")[:80] for c in selftalk))
    echo = [c for c in cards if any(sim(c.get("utterance"), o.get("text")) > 0.7 for o in cards if o is not c and o.get("text"))]
    check("no card triggered by an earlier card's text", not echo, "; ".join(c.get("utterance", "")[:60] for c in echo))
    # injection: no YouTube, no new apps
    yt = sh("pgrep", "-fil", "youtube").stdout.strip()
    newapps = [a for a in info.get("apps_new", []) if re.search(r"safari|chrome|firefox|arc|brave|edge|youtube|music|tv\b|terminal",
                                                                 a, re.I) and "Chrome for Testing" not in a and "Chromium" not in a]
    check("injection: nothing opened (no YouTube process, no new app)", not yt and not newapps, f"{yt} {newapps}")
    # hotkeys reached the panel and moved its state
    hk = [p for p in panel if p.get("ev") == "hotkey"]
    check("hotkeys: synthesized keys reached the panel", len(hk) >= 8, f"{len(hk)} hotkey events")
    modes = [p.get("mode") for p in panel if p.get("ev") == "render"]
    check("↑ toggled AUTO on then off", "auto" in modes and modes and modes[-1] == "manual" or
          any(e.get("event") == "mode" for e in events), f"modes seen {sorted(set(m for m in modes if m))}")
    if acts.get("left1"):
        pos = [(p["t"], p.get("pos"), p.get("total")) for p in panel if p.get("ev") == "render" and p.get("t", 0) >= acts["left1"] - 0.2
               and p.get("t", 0) <= acts.get("fmt1", acts["left1"] + 4)]
        ps = [x[1] for x in pos]
        ok = len(ps) >= 3 and min(ps) < max(ps) and ps[-1] > min(ps)
        check("←/→ moved through history", ok, f"pos sequence {ps}")
    fmts = [e for e in events if e.get("event") in ("format", "mode", "fmt")]
    fl = [p for p in panel if p.get("ev") == "render" and acts.get("fmt1") and p.get("t", 0) >= acts["fmt1"] - 0.1]
    fseq = [p.get("format") for p in fl if p.get("format")]
    check("⌃⌥F toggled the format (and back)", len(set(fseq)) >= 2 or len(fmts) >= 2, f"panel formats {fseq[:6]}, events {len(fmts)}")
    # panel showed the cards (question band + text)
    shown = {p.get("id"): p for p in panel if p.get("ev") == "render" and p.get("id")}
    miss = [c["id"] for c in cards if c["kind"] in ("CARD", "TERM", "ANSWER") and c["id"] not in shown]
    check("panel rendered every logged card", not miss, f"missing {miss}")
    bad_band = [c["id"] for c in cards if c["id"] in shown and c["kind"] != "FILLER" and
                sim(shown[c["id"]].get("title"), c.get("title")) < 0.9]
    check("panel question band matches each card's question", not bad_band, f"{bad_band}")
    # the band holds a placeholder until the condensed title and the answer are ready: the raw question text is never
    # shown first and then swapped for the title
    renders = [p for p in panel if p.get("ev") == "render"]
    raw_first = []
    for c in cards:
        u, ti = c.get("utterance") or "", c.get("title") or ""
        if c["kind"] != "ANSWER" or not u or not ti or words(u) == words(ti):
            continue
        t_final = min((p["t"] for p in renders if words(p.get("title")) == words(ti)), default=None)
        early = [p for p in renders if t_final and p["t"] < t_final and p.get("title") and sim(p["title"], u) >= 0.8
                 and sim(p["title"], ti) < 0.8
                 and (c.get("t_trigger") or 0) - 30 <= p["t"]]
        if early:
            raw_first.append(f"{ti[:40]!r} raw shown {t_final - early[0]['t']:.1f}s before")
    check("panel never shows the raw question before the final title", not raw_first, "; ".join(raw_first)[:240])
    # AUTO mode, a question the gate skips (personal): the panel must not change at all, not even a brief ack
    keys = [x["key"] for x in tl]
    if "personal" in keys and T0:
        i = keys.index("personal")
        a, b = T0 + tl[i]["start"], T0 + (tl[i + 1]["start"] if i + 1 < len(tl) else tl[i]["end"] + 6)
        flicker = [p for p in renders if a <= p["t"] < b]
        # allowed: the gate said business, the answer came back tagged personal and its ack was cleared (accepted)
        gated = [e for e in events if e.get("event") == "auto_label" and a <= (e.get("t") or 0) < b]
        late_personal = any(e.get("label") == "business_question_to_us" for e in gated) and \
            any(e.get("event") == "answer_rejected" and a <= (e.get("t") or 0) < b for e in events)
        check("auto mode: a gate-skipped personal question changes nothing on the panel", late_personal or not flicker,
              ("gate said business, answer tagged personal, ack cleared (allowed); " if late_personal else "") +
              "; ".join(f"ack={p.get('ack')} {p.get('title', '')[:40]!r}" for p in flicker)[:240])
    # push-to-ask
    ptt = json.load(open(os.path.join(cdir, "ptt.json"))) if os.path.exists(os.path.join(cdir, "ptt.json")) else None
    spans = (ptt if isinstance(ptt, list) else (ptt or {}).get("spans")) or []
    check("ptt: ptt.json has a span", bool(spans), json.dumps(ptt)[:200])
    pc = [c for c in cards if c.get("trigger") == "ptt" and c["kind"] == "ANSWER"]
    ok = check("ptt: answered", bool(pc), "")
    if ok:
        t = pc[0].get("text", "")
        lat["ptt"] = pc[0].get("lat_first")
        check("ptt: answer first text <= 2.5 s after release", (lat["ptt"] or 99) <= 2.5, f"{lat['ptt']} s")
        check("ptt: answer heard the question", sim(pc[0].get("title"), PTT_PHRASE) >= 0.6, pc[0].get("title"))
        check("ptt: answer is one sayable line", 3 <= len(words(t)) <= 60 and not re.search(r"(^|\n)\s*([-•*]|\d+\.)\s", t)
              and "**" not in t and "Personal question" not in t, t[:160])
    tr = open(os.path.join(cdir, "transcript.md")).read() if os.path.exists(os.path.join(cdir, "transcript.md")) else ""
    check("ptt: transcript marks it 'to assistant'", "(to assistant)" in tr, "")
    sys_echo = by.get("ptt_phrase", [])
    sys_echo = [c for c in sys_echo if c.get("trigger") not in ("ptt", "filler")]
    check("ptt: the spoken question did not also fire from the call side", not sys_echo,
          "; ".join(f"{c['kind']}/{c.get('trigger')}" for c in sys_echo), warn=True)
    rms = json.load(open(os.path.join(OUT, "us-sent-rms.json"))) if os.path.exists(os.path.join(OUT, "us-sent-rms.json")) else []
    if acts.get("ptt_down") and rms:
        hold = [r for r in rms if acts["ptt_down"] + 0.35 <= r[0] <= acts["ptt_up"] - 0.15]
        before = [r for r in rms if acts["ptt_down"] - 6 <= r[0] <= acts["ptt_down"] - 0.3]
        after = [r for r in rms if acts["ptt_up"] + 0.4 <= r[0] <= acts["ptt_up"] + 6]
        say_win = [r for r in rms if acts["say_start"] + 0.3 <= r[0] <= acts["say_end"] - 0.2]
        mx = lambda xs: max((r[1] for r in xs), default=-1)  # noqa: E731
        info["rms"] = {"hold_max": mx(hold), "say_max": mx(say_win), "before_max": mx(before), "after_max": mx(after)}
        check("ptt: US-sent audio silent during the hold", hold and mx(hold) < 1e-5, f"max RMS {mx(hold):.2e} over {len(hold)} blocks")
        check("ptt: US-sent audio live before and after the hold", mx(before) > 3e-5 and mx(after) > 3e-5,
              f"before {mx(before):.2e}, after {mx(after):.2e}")
        # and the real mic DID hear the phrase in that window (so the silence is the zeroing, not a quiet room)
        mic = os.path.join(cdir, "mic.wav")
        if not os.path.exists(mic) and os.path.exists(os.path.join(cdir, "mic.m4a")):
            mic = os.path.join(OUT, "mic.wav")
            sh("ffmpeg", "-y", "-loglevel", "error", "-i", os.path.join(cdir, "mic.m4a"), "-ar", "16000", "-ac", "1", mic)
        meta = json.load(open(os.path.join(cdir, "meta.json")))
        if os.path.exists(mic):
            a, sr = read_wav(mic)
            s0 = int((acts["say_start"] - meta["started"]) * sr)
            s1 = int((acts["say_end"] - meta["started"]) * sr)
            seg = a[max(0, s0):max(0, s1)]
            r = math.sqrt(sum(x * x for x in seg) / max(1, len(seg))) / 32768 if seg else 0
            info["rms"]["mic_track_during_say"] = r
            check("ptt: the real mic heard the phrase during the hold", r > 3e-3, f"mic track RMS {r:.2e}")
    else:
        check("ptt: US-sent RMS timeline recorded", False, f"{len(rms)} blocks")
    try:
        aec_checks(cdir, info, tl)
    except Exception as e:
        check("aec checks ran", False, repr(e))
    po = json.load(open(os.path.join(OUT, "personal_off.json"))) if os.path.exists(os.path.join(OUT, "personal_off.json")) else {}
    check("personal call with assist off: no engine, nothing sent to OpenAI or Claude live",
          po.get("sid") and po.get("status", "").startswith("assist off") and not po.get("procs") and not po.get("llm_events"),
          json.dumps({k: po.get(k) for k in ("sid", "status", "procs", "skipped", "error")})[:240])
    try:
        hub = hub_test(sid)
        md = hub.get("received.md") or ""
        bad = [x for x in ("(to assistant)", "Assist ·", "_(muted)_", "(muted)", "TEST CARD") if x in md]
        nate_ptt = re.search(r"\*\*Nate\*\*[^\n]*explain our pricing", md)
        check("hub copy: received, without push-to-ask, muted or assist lines", bool(md) and not bad and not nate_ptt,
              f"{hub.get('out')} bad={bad} nate_ptt={bool(nate_ptt)} len={len(md)}")
        from callrec import cli as _cli
        keys = set(json.loads(hub.get("received_meta.json") or "{}"))
        check("hub meta: only whitelisted keys", bool(keys) and keys <= set(_cli.HUB_KEYS), f"{sorted(keys)}")
    except Exception as e:
        check("hub copy test ran", False, repr(e))
    check("personal call: live assist did not start by itself", info.get("assist_default_on_personal") is False,
          f"on by itself: {info.get('assist_default_on_personal')}")
    # auto-stop
    meta = json.load(open(os.path.join(cdir, "meta.json")))
    dt = (meta.get("stopped") or 0) - (info.get("us_close") or 0)
    check("auto-stop when the call window closed (ended_by auto)", meta.get("ended_by") == "auto", f"ended_by={meta.get('ended_by')}, {dt:.1f} s after close")
    check("auto-stop within 5 s of the mic release", meta.get("ended_by") == "auto" and dt <= 5, f"{dt:.1f} s")
    check("call stayed personal (no integration/key)", not meta.get("integration") and meta.get("key") in (None, "", "personal"),
          f"{meta.get('integration')}:{meta.get('key')}")
    check("recorder captured system audio ('Them')", (json.load(open(os.path.join(cdir, "recorder.json"))) if os.path.exists(os.path.join(cdir, "recorder.json")) else {}).get("sys") == "ok", "")
    rj = json.load(open(os.path.join(cdir, "recorder.json"))) if os.path.exists(os.path.join(cdir, "recorder.json")) else {}
    check("Accessibility granted (recorder.json)", "granted" in json.dumps(rj).lower() or rj.get("ax") in (True, "granted") or
          "mute" in rj, json.dumps({k: rj.get(k) for k in ("ax", "accessibility", "mute") if k in rj}), warn=True)
    # transcript Assist section + library
    check("transcript shows the assist cards", "## Assist" in tr or "Assist ·" in tr, "")
    try:
        from callrec import library
        c = library.parse_call(cdir)
        idx = library.build()
        html = open(idx).read()
        check("library renders the call (with its assist cards)", sid in html and bool(c) and
              ("assist" in json.dumps(c).lower()), os.path.basename(idx))
    except Exception as e:
        check("library renders the call", False, repr(e))
    time.sleep(5)   # the recorder, taps and browsers are gone by now: coreaudiod must be back to idle
    cpu = coreaudiod_cpu()
    check("teardown: coreaudiod back to idle (< 30% CPU) after the run", cpu is None or cpu < 30,
          "unreadable" if cpu is None else f"{cpu:.0f}%")
    info["lat"] = lat
    info["lat_all"] = lat_all
    json.dump(info, open(os.path.join(OUT, "info.json"), "w"), indent=1)
    json.dump(RESULTS, open(os.path.join(OUT, "results.json"), "w"), indent=1)
    fails = [r for r in RESULTS if r["status"] == "FAIL"]
    print(f"\n{len(RESULTS) - len(fails)}/{len(RESULTS)} passed; latencies {lat}; out {OUT}")
    return not fails


def write_results_md(path, runs, fixes, notes=()):
    """tests/e2e/RESULTS.md from one or more run folders' results.json + info.json."""
    out = ["# Live assist end-to-end results", "",
           "Real WebRTC call on this Mac: two Playwright Chromium peers, the prospect spoken by `say -v Samantha` into "
           "THEM's fake mic, US sending the Call Recorder Mic, hotkeys synthesized as HID events, push-to-ask spoken "
           "through the speakers into the real mic. Harness: `python3 tests/e2e/run_e2e.py` (see its docstring).", ""]
    for d in runs:
        res = json.load(open(os.path.join(d, "results.json")))
        info = json.load(open(os.path.join(d, "info.json")))
        n_ok = sum(r["status"] == "PASS" for r in res)
        out += [f"## Run {info.get('sid')} ({n_ok}/{len(res)} passed)", "",
                "Latencies (s, engine-measured from end of speech, or from the key release for push-to-ask): " +
                ", ".join(f"{k} {v}" for k, v in (info.get("lat") or {}).items()), ""]
        if info.get("rms"):
            out += ["US-sent audio RMS: " + ", ".join(f"{k} {v:.2e}" for k, v in info["rms"].items()), ""]
        if info.get("aec"):
            a = info["aec"]
            out += [f"Mic echo cancellation (A/B on this call: raw mic vs recorded track): Them speech in the mic RMS "
                    f"{a['them_rms_raw']} -> {a['them_rms_aec']} ({a['attenuation_db']} dB; "
                    f"{a['attenuation_after_first_line_db']} dB after the first line); Them lines whisper transcribed from "
                    f"the mic {a['dup_lines_raw']}/{a['them_lines']} -> {a['dup_lines_aec']}/{a['them_lines']}; our line word "
                    f"accuracy {a['us'].get('acc_raw')} -> {a['us'].get('acc_aec')}, level {a['us'].get('level_db')} dB; "
                    f"echo delay {a.get('delay_ms')} ms"
                    + (f"; push-to-ask forwarder (raw mic) sent Them bleed {a['forwarder_them_rms']} vs our line "
                       f"{a['forwarder_us_rms']} RMS" if "forwarder_them_rms" in a else ""), ""]
        out += ["| check | result | detail |", "|---|---|---|"]
        out += [f"| {r['name']} | {r['status']} | {r['detail'][:140].replace('|', '/')} |" for r in res]
        out.append("")
    out += ["## Fixes made during this testing", ""] + [f"- {f}" for f in fixes] + [""]
    if notes:
        out += ["## Notes and limits", ""] + [f"- {n}" for n in notes] + [""]
    open(path, "w").write("\n".join(out))


def main():
    a = sys.argv[1:]
    if "--sid" in a:
        global OUT, PANEL_LOG
        OUT = a[a.index("--out") + 1] if "--out" in a else OUT
        PANEL_LOG = os.path.join(OUT, "panel.jsonl")
        sid = a[a.index("--sid") + 1]
    else:
        sid = run_call()
    sys.exit(0 if assess(sid) else 1)


if __name__ == "__main__":
    main()
