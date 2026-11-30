"""Live assist STT: tail the growing WAVs, endpoint with an energy gate plus Silero, decode on a whisper-server.

See docs/LIVE_ASSIST.md ("STT", "Push-to-ask"). Stdlib only. The pure parts (EnergyGate, Endpointer, WavTail,
clean_text) do not need the server. Track time: seconds from the start of the CURRENT segment file of the track
(sys.wav, then sys.2.wav, ...). `track_time` and `decode_span` use that same clock.
"""
import array
import io
import json
import math
import os
import queue
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.request
import uuid
import wave

SR = 16000
HEADER = 44
FRAME = 320  # 20 ms
FRAME_S = FRAME / SR
MODELS_DIR = os.path.expanduser("~/.cache/call-recorder/models")
SILERO = "ggml-silero-v5.1.2.bin"
VAD_BUDGET = 0.25  # hard cap (s) on the best-effort Silero check; it never gates the utterance event
TAIL_PARTIAL = 0.2  # s of trailing silence after which the sys track decodes the whole utterance once ("tail" partial):
                    # a speculative answer starts on it, and if no speech follows before the endpoint it IS the final
                    # (no second decode: the final lands ~decode time sooner)
TAIL_COVER = 0.15   # ... it may stand in for the final only if its audio runs at least this far past the last speech
RESTART_MAX = 5    # whisper-server restarts per call after it dies (a crash loop is not chased forever)
RESTART_GAP = 2.0  # s between restarts
SLEEP_GAP = 5.0    # s; the track clock fell this far behind the wall clock: the Mac slept (or the recorder stalled)
STALE_UTT = 30.0   # s; a queued utterance whose speech ended longer ago than this is dropped, not shown as new


# ---------------------------------------------------------------- pure parts

def rms(samples):
    """RMS of an array('h')."""
    n = len(samples)
    if not n:
        return 0.0
    return math.sqrt(sum(s * s for s in samples) / n)


class EnergyGate:
    """Per-frame speech/non-speech decision with an adaptive noise floor."""

    def __init__(self, ratio=3.0, min_rms=120.0):
        self.ratio, self.min_rms = ratio, min_rms
        self.floor = 0.0  # starts at 0 so speech in the first frame still counts

    def threshold(self):
        return max(self.floor * self.ratio, self.min_rms)

    def feed(self, frame):
        """frame: array('h') of ~20 ms. Returns True if speech."""
        e = rms(frame)
        speech = e > self.threshold()
        if speech:
            self.floor += (e - self.floor) * 0.002  # slow creep so a noise step cannot stay "speech" forever
        elif e < self.floor:
            self.floor += (e - self.floor) * 0.5
        else:
            self.floor += (e - self.floor) * 0.03
        return speech


class Endpointer:
    """Turns per-frame speech flags into ('start', t0), ('candidate', t0, t_last_speech) events.

    After 'candidate' the owner must call `resume()` (not ended after all) or `reset()` (done with the utterance).
    `force` ends a very long utterance. Times are track seconds of the frame start.
    """

    def __init__(self, silence=0.6, onset_frames=8, min_speech=0.3, max_utt=25.0):
        self.silence, self.onset, self.min_speech, self.max_utt = silence, onset_frames, min_speech, max_utt
        self.reset()

    def reset(self):
        self.state = "idle"  # idle | speaking | pending
        self.run = 0
        self.run_t0 = 0.0
        self.t0 = 0.0
        self.last = 0.0
        self.speech_s = 0.0
        self.hold = 0.0

    def resume(self, t=0.0):
        """Not ended after all (Silero still hears speech): look again after 0.25 s of track time."""
        self.state = "speaking"
        self.hold = t + 0.25

    def feed(self, is_speech, t):
        out = []
        if self.state == "idle":
            if is_speech:
                if self.run == 0:
                    self.run_t0 = t
                self.run += 1
                if self.run >= self.onset:
                    self.state = "speaking"
                    self.t0 = self.last = self.run_t0
                    self.speech_s = self.run * FRAME_S
                    out.append(("start", self.t0))
            else:
                self.run = 0
        elif self.state == "speaking":
            if is_speech:
                self.last = t + FRAME_S
                self.speech_s += FRAME_S
            end = t + FRAME_S - self.last
            if t >= self.hold and (not is_speech and end >= self.silence or t + FRAME_S - self.t0 >= self.max_utt):
                self.state = "pending"
                out.append(("candidate", self.t0, self.last))
        return out

    @property
    def speaking(self):
        return self.state != "idle"

    @property
    def valid(self):
        return self.speech_s >= self.min_speech


class WavTail:
    """Reads the PCM of a growing 16 kHz mono s16 WAV by file size (the header is rewritten, so never trust it)."""

    def __init__(self, path, from_end=False):
        self.path = path
        self.pos = 0  # samples consumed
        self.carry = b""
        self.first = True
        self.from_end = from_end

    def size(self):
        try:
            return max(0, (os.path.getsize(self.path) - HEADER) // 2)
        except OSError:
            return 0

    def poll(self):
        """New samples since the last poll, as an array('h') (maybe empty)."""
        n = self.size()
        if self.first:
            self.first = False
            if self.from_end:
                self.pos = n
        if n <= self.pos:
            return array.array("h")
        try:
            with open(self.path, "rb") as f:
                f.seek(HEADER + self.pos * 2)
                raw = f.read((n - self.pos) * 2)
        except OSError:
            return array.array("h")
        raw = raw[: len(raw) // 2 * 2]
        a = array.array("h")
        a.frombytes(raw)
        self.pos += len(a)
        return a

    def read(self, s0, s1):
        """Samples [s0, s1) by index, clamped to what is on disk."""
        s0 = max(0, s0)
        s1 = min(s1, self.size())
        if s1 <= s0:
            return array.array("h")
        with open(self.path, "rb") as f:
            f.seek(HEADER + s0 * 2)
            raw = f.read((s1 - s0) * 2)
        a = array.array("h")
        a.frombytes(raw[: len(raw) // 2 * 2])
        return a


_BRACKET = re.compile(r"\[[^\]]*\]|\([^)]*\)|\*[^*]*\*|[♪♫]+")
_HALLU = {"thank you", "thanks", "thank you very much", "thanks for watching", "thank you for watching", "you", "bye",
          "bye bye", "okay", "so", "uh", "um", "hmm", "yeah", "the", "i", "oh", "subscribe", "please subscribe"}
QUIET_RMS = 500.0  # speech below this (about -36 dBFS) and a stock phrase = whisper hallucinating on near-silence


def _norm(x):
    return re.sub(r"[^a-z0-9]+", " ", (x or "").lower()).strip()


def clean_text(text, level=None, prompt=None):
    """Strip whisper noise markers; return "" for hallucinations on silence. level = RMS of the decoded audio.
    prompt = the decode's initial prompt: output that is only 3+ words of the prompt read back (whisper does that on
    near-silence) is dropped, so a prompt term never fires from the prompt itself; a lone spoken term still passes."""
    t = _BRACKET.sub(" ", text or "")
    t = re.sub(r"\s+", " ", t).strip()
    if not re.search(r"[A-Za-z0-9]", t):
        return ""
    norm = re.sub(r"[^a-z0-9' ]", "", t.lower()).strip()
    words = norm.split()
    if len(words) >= 6 and len(set(words)) <= max(1, len(words) // 6):  # "the the the the ..."
        return ""
    if level is not None and norm in _HALLU and level < QUIET_RMS:
        return ""
    if prompt and len(_norm(t).split()) >= 3 and f" {_norm(t)} " in f" {_norm(prompt)} ":
        return ""
    return t


def parse_vad_segments(out):
    """Parse whisper-vad-speech-segments stdout (centiseconds) -> [(start_s, end_s)]."""
    segs = []
    for m in re.finditer(r"Speech segment \d+: start = ([\d.]+), end = ([\d.]+)", out):
        segs.append((float(m.group(1)) / 100.0, float(m.group(2)) / 100.0))
    return segs


def make_wav(samples):
    b = io.BytesIO()
    w = wave.open(b, "wb")
    w.setnchannels(1)
    w.setsampwidth(2)
    w.setframerate(SR)
    w.writeframes(samples.tobytes())
    w.close()
    return b.getvalue()


# ---------------------------------------------------------------- server

def _listening(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.2):
            return True
    except OSError:
        return False


def _free_port(preferred=None):
    """`preferred` when nothing listens there, else a free ephemeral port from the OS (we never reuse a listener we
    did not start: it could be anyone's process, receiving the call audio and returning made-up text)."""
    if preferred:
        try:
            with socket.socket() as s:
                s.bind(("127.0.0.1", preferred))   # binds only when nobody holds it (no SO_REUSEPORT here)
            if not _listening(preferred):
                return preferred
        except OSError:
            pass
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _listener_pids(port):
    """Pids listening on 127.0.0.1:port (lsof), or None when that cannot be checked."""
    lsof = shutil.which("lsof") or ("/usr/sbin/lsof" if os.path.exists("/usr/sbin/lsof") else None)
    if not lsof:
        return None
    try:
        out = subprocess.run([lsof, "-nP", "-iTCP:%d" % port, "-sTCP:LISTEN", "-t"], capture_output=True, text=True,
                             timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return {int(x) for x in out.split() if x.strip().isdigit()}


def _model_path(model):
    if os.path.exists(model):
        return model
    for name in (model, "ggml-%s.bin" % model):
        p = os.path.join(MODELS_DIR, name)
        if os.path.exists(p):
            return p
    return os.path.join(MODELS_DIR, "ggml-%s.bin" % model)


class Server:
    """Persistent whisper-server that this process starts and owns: on `port` if it is free, else on a free port.
    It is used only once the listener on that port is verified to be our own child (lsof pid check)."""

    def __init__(self, model, port, prompt="", vad_model=None):
        self.model, self.port, self.prompt = _model_path(model), port, prompt
        self.vad_model = vad_model if vad_model and os.path.exists(vad_model) else None
        self.vad = False  # True when this process was started with the built-in --vad
        self.proc = None
        self.ready = threading.Event()
        self.error = None

    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    def start(self):
        # never reuse a listener we did not start (security review #9)
        self.ready.clear()
        self.error = None
        exe = shutil.which("whisper-server")
        if not exe or not os.path.exists(self.model):
            self.error = "whisper-server or model missing"
            return
        self.port = _free_port(self.port)
        cmd = [exe, "--host", "127.0.0.1", "-m", self.model, "-l", "en", "-nt", "--port", str(self.port)]
        if self.vad_model and os.environ.get("CALLREC_SERVER_VAD") == "1":
            cmd += ["--vad", "-vm", self.vad_model]
            self.vad = True
        if self.prompt:
            cmd += ["--prompt", self.prompt]
        self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        threading.Thread(target=self._wait, daemon=True).start()

    def _wait(self):
        end = time.time() + 60
        while time.time() < end:
            if self.proc and self.proc.poll() is not None:
                self.error = "whisper-server exited"
                return
            if _listening(self.port):
                pids = _listener_pids(self.port)
                if pids is not None and self.proc and pids != {self.proc.pid}:
                    self.error = "another process holds the whisper port"   # someone raced us to it: never use it
                    self.stop()
                    return
                try:
                    self.post(make_wav(array.array("h", [0] * SR)))  # warm up
                except Exception:
                    pass
                self.ready.set()
                return
            time.sleep(0.1)
        self.error = "whisper-server did not start"

    def post(self, wav_bytes, prompt=None):
        bd = uuid.uuid4().hex
        body = b""
        fields = [("response_format", "json"), ("temperature", "0.0")]
        if prompt:
            fields.append(("prompt", prompt))
        for k, v in fields:
            body += ('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % (bd, k, v)).encode()
        body += ('--%s\r\nContent-Disposition: form-data; name="file"; filename="a.wav"\r\n'
                 'Content-Type: audio/wav\r\n\r\n' % bd).encode() + wav_bytes + ("\r\n--%s--\r\n" % bd).encode()
        req = urllib.request.Request("http://127.0.0.1:%d/inference" % self.port, body,
                                     {"Content-Type": "multipart/form-data; boundary=" + bd})
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r).get("text", "").strip()

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.proc = None


# ---------------------------------------------------------------- LiveSTT

class _Track:
    def __init__(self, name, segment):
        self.name, self.seg = name, segment
        self.tail = None
        self.start_wall = None  # wall time of sample 0 of the current file (min estimate)
        self.gate = None
        self.ep = None
        self.buf = array.array("h")
        self.nframes = 0  # frames processed
        self.gen = 0  # utterance generation
        self.last_partial = 0.0
        self.speaking_since = None
        self.tail_for = None  # ep.last a tail partial was taken for (one per stretch of trailing silence)
        self.tail_job = None  # that tail partial's meta (pending or decoded): a candidate final may reuse it

    def path(self, d):
        return os.path.join(d, "%s%s.wav" % (self.name, "" if self.seg <= 1 else ".%d" % self.seg))


class LiveSTT:
    def __init__(self, call_dir, segment=1, on_event=None, model="small.en", prompt="", port=8178,
                 silence=0.6, models_dir=MODELS_DIR, tracks=("sys", "mic")):
        self.dir, self.on_event, self.prompt = call_dir, on_event or (lambda e: None), prompt
        self.silence, self.models_dir = silence, models_dir
        self.server = Server(model, port, prompt, os.path.join(models_dir, SILERO))
        self.tracks = {n: _Track(n, segment) for n in tracks}
        self.jobs = queue.PriorityQueue()
        self.events = queue.Queue()
        self.seq = 0
        self.lock = threading.Lock()
        self.server_lock = threading.Lock()  # serialize start/restart/stop without blocking the STT state lock
        self.stopping = threading.Event()
        self.threads = []
        self.vad_exe = shutil.which("whisper-vad-speech-segments")
        self.vad_model = os.path.join(models_dir, SILERO)
        self.partial_pending = False
        self.vad_budget = VAD_BUDGET
        self.restarts, self.last_restart = 0, 0.0
        self.stale = 0

    # -- lifecycle
    def start(self):
        self.server.start()
        for target in (self._poll, self._decode, self._dispatch):
            t = threading.Thread(target=target, daemon=True)
            t.start()
            self.threads.append(t)

    def stop(self):
        self.stopping.set()
        self.events.put(None)
        self.jobs.put((99, 0, None))
        for t in self.threads:
            t.join(2)
        with self.server_lock:
            self.server.stop()

    def set_prompt(self, p):
        """The server takes `prompt` per request, so no restart is needed."""
        self.prompt = p or ""

    # -- public decode helpers
    def track_time(self, track, wall):
        """Wall time -> seconds on the track's current file (None if the track has no file yet)."""
        tr = self.tracks[track]
        return None if tr.start_wall is None else wall - tr.start_wall

    def partial(self, track="sys"):
        """Decode the in-progress utterance now ('' if nobody is speaking)."""
        tr = self.tracks[track]
        if tr.ep is None or not tr.ep.speaking or tr.tail is None:
            return ""
        s0 = int(tr.ep.t0 * SR)
        return self._decode_samples(tr.tail.read(s0, tr.tail.size()))

    def decode_span(self, track, t0, t1):
        """Decode track seconds [t0, t1) of the current file. Waits briefly for the recorder to flush t1."""
        tr = self.tracks[track]
        if tr.tail is None:
            return ""
        end = time.time() + 0.5
        while tr.tail.size() < int(t1 * SR) and time.time() < end:
            time.sleep(0.05)
        return self._decode_samples(tr.tail.read(int(t0 * SR), int(t1 * SR)))

    def _restart_server(self):
        """whisper-server died mid-call (crash, OOM, killed): start it again, at most RESTART_MAX times, RESTART_GAP
        apart. The utterances meanwhile are dropped (the full transcript comes from the WAVs after the call)."""
        if not self.server_lock.acquire(blocking=False):
            return False
        try:
            now = time.time()
            if self.stopping.is_set() or self.restarts >= RESTART_MAX or now - self.last_restart < RESTART_GAP:
                return False
            self.restarts += 1
            self.last_restart = now
            try:
                self.server.stop()
            except Exception:
                pass
            if self.stopping.is_set():
                return False    # Off may have arrived while the old server was being reaped
            try:
                self.server.start()
            except OSError as e:
                self.server.error = f"whisper-server restart failed: {e}"
                return False
            return True
        finally:
            self.server_lock.release()

    def _decode_samples(self, s):
        if len(s) < SR // 10:
            return ""
        srv = self.server
        if srv.error or not srv.alive():
            self._restart_server()   # never sit 30 s per utterance on a server that is gone
            return ""
        if not srv.ready.wait(30):
            return ""
        level = rms(s)
        if len(s) < SR:  # whisper wants about 1 s
            s = s + array.array("h", [0] * (SR - len(s)))
        try:
            return clean_text(srv.post(make_wav(s), self.prompt or None), level, self.prompt)
        except Exception:
            if not srv.alive():
                srv.ready.clear()
                self._restart_server()
            return ""

    # -- threads
    def _emit(self, ev):
        self.events.put(ev)

    def _dispatch(self):
        while True:
            ev = self.events.get()
            if ev is None:
                return
            try:
                self.on_event(ev)
            except Exception:
                pass

    def _job(self, prio, job):
        self.seq += 1
        self.jobs.put((prio, self.seq, job))

    def _stale_utterance(self, meta):
        if time.time() - meta["end_wall"] > STALE_UTT:
            self.stale += 1
            return True
        return False

    def _decode(self):
        while not self.stopping.is_set():
            prio, _, job = self.jobs.get()
            if job is None:
                return
            kind, tr, samples, meta = job
            if kind == "partial":
                self.partial_pending = False
                with self.lock:
                    if meta["gen"] != tr.gen and not meta.get("final"):
                        continue  # utterance already finished
            final = meta if kind == "utt" else meta.get("final")
            if final is not None and self._stale_utterance(final):
                # Includes tail partials promoted to finals while they waited in the decode queue.
                continue
            text = self._decode_samples(samples)
            if kind == "partial":
                with self.lock:
                    meta["text"], meta["done"] = text, True
                    fin, live = meta.get("final"), meta["gen"] == tr.gen
                if text and live:
                    self._emit({"type": "partial", "track": tr.name, "text": text, "t0": meta["t0"],
                                "wall": time.time()})
                if fin is not None:
                    self._final_from_tail(tr, meta, fin)
                continue
            elif text and not meta["drop"].is_set() and not self._stale_utterance(meta):
                self._emit({"type": "utterance", "track": tr.name, "text": text, "t0": meta["t0"],
                            "t1": meta["t1"], "wall": time.time(), "end_wall": meta["end_wall"]})

    def _poll(self):
        while not self.stopping.is_set():
            for name in ("sys", "mic"):
                if name in self.tracks:
                    try:
                        self._poll_track(self.tracks[name])
                    except Exception:
                        pass
            time.sleep(0.05)

    def _open(self, tr, first):
        p = tr.path(self.dir)
        if not os.path.exists(p):
            return False
        tr.tail = WavTail(p, from_end=first and os.path.getsize(p) > HEADER + SR * 2)
        tr.gate, tr.ep = EnergyGate(), Endpointer(self.silence)
        tr.buf = array.array("h")
        tr.nframes = 0
        tr.start_wall = None
        tr.gen += 1
        return True

    def _poll_track(self, tr):
        if tr.tail is None:
            if not self._open(tr, True):
                return
        nxt = LiveSTTPath(tr, self.dir)
        data = tr.tail.poll()
        now = time.time()
        if tr.tail.pos:
            est = now - tr.tail.pos / SR
            # the min estimate, but re-anchored when the track falls SLEEP_GAP behind the wall clock: after a Mac
            # sleep the WAV resumes where it stopped while time.time() jumped (end_wall would be hours old)
            if tr.start_wall is None or est < tr.start_wall or est - tr.start_wall > SLEEP_GAP:
                tr.start_wall = est
        if len(data):
            tr.buf.extend(data)
        pos0 = tr.tail.pos - len(tr.buf)  # absolute sample index of buf[0]
        n = len(tr.buf) // FRAME
        for i in range(n):
            t = (pos0 + i * FRAME) / SR
            frame = tr.buf[i * FRAME:(i + 1) * FRAME]
            for ev in tr.ep.feed(tr.gate.feed(frame), t):
                self._on_ep(tr, ev, t)
            tr.nframes += 1
        del tr.buf[: n * FRAME]
        # partials
        if tr.name == "sys" and tr.ep.state == "speaking" and not self.partial_pending \
                and now - tr.last_partial >= 1.0:
            tr.last_partial = now
            s = tr.tail.read(int(tr.ep.t0 * SR), tr.tail.pos)
            if len(s) >= SR // 2:
                self.partial_pending = True
                self._job(1, ("partial", tr, s, {"gen": tr.gen, "t0": tr.ep.t0}))
        elif tr.name == "sys" and tr.ep.state == "speaking" and not self.partial_pending \
                and tr.tail_for != tr.ep.last and tr.tail.pos / SR - tr.ep.last >= TAIL_PARTIAL:
            # Them stopped talking: decode the whole utterance now instead of waiting for the endpoint + a decode
            tr.tail_for, tr.last_partial = tr.ep.last, now
            a, b = max(0, int((tr.ep.t0 - 0.2) * SR)), tr.tail.pos
            s = tr.tail.read(a, b)
            if len(s) >= SR // 2:
                self.partial_pending = True
                meta = {"gen": tr.gen, "t0": tr.ep.t0, "last": tr.ep.last, "s1": b, "drop": threading.Event(),
                        "vad": threading.Event()}
                with self.lock:
                    tr.tail_job = meta
                if self.vad_exe and os.path.exists(self.vad_model) and not self.server.vad:
                    threading.Thread(target=self._vad_check, args=(s, meta["drop"], meta["vad"]), daemon=True).start()
                else:
                    meta["vad"].set()
                self._job(1, ("partial", tr, s, meta))
        # next segment
        if not len(data) and os.path.exists(nxt):
            if tr.ep.speaking and tr.ep.valid:
                self._finish(tr, tr.ep.t0, tr.ep.last, flush=True)
            tr.ep.reset()
            tr.seg += 1
            self._open(tr, False)

    def _on_ep(self, tr, ev, t):
        if ev[0] == "start":
            self._emit({"type": "speech_start", "track": tr.name, "t": ev[1], "wall": time.time()})
            tr.last_partial = time.time()
        elif ev[0] == "candidate":
            _, t0, last = ev
            if not tr.ep.valid:
                tr.ep.reset()
                tr.gen += 1
                return
            self._finish(tr, t0, last)  # the energy gate decides; never wait on Silero
            tr.ep.reset()

    def _finish(self, tr, t0, last, flush=False):
        a = max(0, int((t0 - 0.2) * SR))
        b = int((last + 0.3) * SR)
        meta = {"t0": t0, "t1": last, "end_wall": (tr.start_wall or time.time()) + last, "drop": threading.Event()}
        with self.lock:
            tj, tr.tail_job = tr.tail_job, None
            gen0 = tr.gen
            tr.gen += 1
            if (not flush and tj is not None and tj["gen"] == gen0 and tj["last"] == last
                    and tj["s1"] >= int((last + TAIL_COVER) * SR)):
                # the tail partial heard all of it and no speech followed: it is the final (no second decode)
                tj["final"] = meta
                if not tj.get("done"):
                    return            # the decode thread finishes it (_final_from_tail)
            else:
                tj = None
        if tj is not None:
            threading.Thread(target=self._final_from_tail, args=(tr, tj, meta), daemon=True).start()
            return
        samples = tr.tail.read(a, b)
        self._job(0 if tr.name == "sys" else 2, ("utt", tr, samples, meta))
        if self.vad_exe and os.path.exists(self.vad_model) and not self.server.vad:
            threading.Thread(target=self._vad_check, args=(samples, meta["drop"]), daemon=True).start()

    def _final_from_tail(self, tr, tj, meta):
        """Emit the final from a tail partial's text (after its Silero check, at most vad_budget), else decode as usual."""
        if self.stopping.is_set() or self._stale_utterance(meta):
            return
        if not tj["text"]:
            samples = tr.tail.read(max(0, int((meta["t0"] - 0.2) * SR)), int((meta["t1"] + 0.3) * SR))
            self._job(0 if tr.name == "sys" else 2, ("utt", tr, samples, meta))
            return
        tj["vad"].wait(self.vad_budget + 0.05)
        if not tj["drop"].is_set() and not self.stopping.is_set() and not self._stale_utterance(meta):
            self._emit({"type": "utterance", "track": tr.name, "text": tj["text"], "t0": meta["t0"],
                        "t1": meta["t1"], "wall": time.time(), "end_wall": meta["end_wall"]})

    def _vad_check(self, samples, drop, done=None):
        """Best-effort, off the hot path: set `drop` only if Silero clearly hears no speech within vad_budget.
        On timeout or any error the energy gate stands and the process is killed."""
        d = tempfile.mkdtemp(prefix="cr-vad-")
        proc = None
        try:
            p = os.path.join(d, "u.wav")
            with open(p, "wb") as f:
                f.write(make_wav(samples))
            proc = subprocess.Popen([self.vad_exe, "-vm", self.vad_model, "-f", p],
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            try:
                out, _ = proc.communicate(timeout=self.vad_budget)
            except subprocess.TimeoutExpired:
                return
            if proc.returncode == 0 and "Detected 0 speech" in out and not parse_vad_segments(out):
                drop.set()
        except Exception:
            pass
        finally:
            if proc and proc.poll() is None:
                proc.kill()
                try:
                    proc.wait(1)
                except Exception:
                    pass
            shutil.rmtree(d, ignore_errors=True)
            if done is not None:
                done.set()


def LiveSTTPath(tr, d):
    """Path of the track's next segment file."""
    return os.path.join(d, "%s.%d.wav" % (tr.name, tr.seg + 1))
