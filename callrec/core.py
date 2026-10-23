"""Paths, config, shared state and per-call metadata. Everything else in callrec builds on this."""
import fcntl, json, os, re, signal, subprocess, sys, time

HOME = os.path.expanduser("~")
os.environ["PATH"] = os.pathsep.join([os.environ.get("PATH", ""), f"{HOME}/.local/bin", "/opt/homebrew/bin", "/usr/local/bin"])
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_NAME = "Nate's Call Recorder"
BUNDLE_ID = "com.fractional-ops.callrecorder"   # unchanged from the fractional-ops days so macOS permissions carry over
OWN_BUNDLE = "com.fractional-ops."
CACHE = f"{HOME}/.cache/call-recorder"
MODELS = f"{CACHE}/models"
PERSONAL = {"personal", "skip", "none", "private", "local"}
DEFAULTS = {"audio_dir": "~/call-recorder", "model": "large-v3-turbo", "language": "en", "detect": True,
            "auto_record": False, "summary": True, "summary_model": "sonnet", "auto_stop": True,
            "resume_window_min": 15, "projects": [], "assist_default": False, "mic_echo_cancel": True,
            "followup": True}
AUTO_STOP_DEBOUNCE = 1.0   # seconds the call app must stay off the mic (rides out device-switch blips)


def cfg_path():
    return os.environ.get("CALLREC_CONFIG") or f"{HOME}/.config/call-recorder/config.json"


def app_path():
    return os.environ.get("CALLREC_APP") or f"{HOME}/Applications/{APP_NAME}.app"


def helper():
    return os.path.join(app_path(), "Contents", "MacOS", "callrec")


def cfg():
    c = dict(DEFAULTS)
    try:
        c.update(json.load(open(cfg_path())))
    except (OSError, ValueError):
        pass
    return c


def set_cfg(**upd):
    p = cfg_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    try:
        c = json.load(open(p))
    except (OSError, ValueError):
        c = {}
    c.update(upd)
    write_json(p, c)
    return c


def audio_dir():
    return os.path.expanduser(os.environ.get("CALLREC_DIR") or cfg()["audio_dir"])


def write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=1)
    os.replace(tmp, path)


def read_json(path, default=None):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


# ---------------------------------------------------------------- calls
def sdir(sid):
    return os.path.join(audio_dir(), sid)


def meta(sid, **upd):
    p = os.path.join(sdir(sid), "meta.json")
    m = read_json(p) or {"id": sid}
    if upd:
        m.update(upd)
        write_json(p, m)
    return m


def sessions():
    d = audio_dir()
    return sorted(x for x in os.listdir(d) if re.match(r"\d{4}-\d\d-\d\d-\d{6}$", x)) if os.path.isdir(d) else []


def find(ref):
    ids = sessions()
    if ref in (None, "latest", "last"):
        return ids[-1] if ids else sys.exit("no calls yet")
    hits = [s for s in ids if s.startswith(ref) or ref in s]
    return hits[-1] if hits else sys.exit(f"no call matching {ref!r} (see `callrec list`)")


def segments(sid):
    """[{n, started, stopped}] for the call; calls from before resume existed are one segment."""
    m = meta(sid)
    segs = m.get("segments")
    if segs:
        return segs
    return [{"n": 1, "started": m.get("started") or 0, "stopped": m.get("stopped")}]


def seg_file(sid, name, n):
    """mic.wav / mic.2.wav, mute.json / mute.2.json ... for segment n."""
    base, ext = os.path.splitext(name)
    return os.path.join(sdir(sid), name if n == 1 else f"{base}.{n}{ext}")


# ---------------------------------------------------------------- state.json (the menu bar reads it every 0.5 s)
def _state_path():
    os.makedirs(audio_dir(), exist_ok=True)
    return os.path.join(audio_dir(), "state.json")


def state(**upd):
    p = _state_path()
    with open(p + ".lock", "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        s = read_json(p) or {}
        if upd:
            s.update(upd)
            write_json(p, s)
    return s


def take_recording(sid=None, **also):
    """Atomically clear state.recording (only if it is `sid`, when given) and return it, so a manual stop and an
    automatic one can never both stop and process the same call. `also` (ended, last_stop) goes into the same write,
    so the menu bar never sees a moment with neither the recording nor what replaced it."""
    p = _state_path()
    with open(p + ".lock", "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        s = read_json(p) or {}
        r = s.get("recording")
        if not r or (sid and r.get("id") != sid):
            return None
        s["recording"] = None
        s.pop("ending", None)
        s.update({k: v for k, v in also.items() if v is not None})
        write_json(p, s)
    return r


def alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, TypeError, ValueError):
        return False


def recording():
    r = state().get("recording")
    return r if r and alive(r.get("pid")) else None


def kill_group(pid):
    """Stop a background `process` run and its whisper children (it runs in its own session)."""
    try:
        os.killpg(int(pid), signal.SIGTERM)
    except (OSError, TypeError, ValueError):
        pass


# ---------------------------------------------------------------- small helpers
def clock(sec):
    sec = int(sec)
    return f"{sec // 3600:02d}:{sec // 60 % 60:02d}:{sec % 60:02d}"


def minutes(sec):
    return "unknown" if not sec else f"{round(sec)} s" if sec < 60 else f"{round(sec / 60)} min"


def my_name():
    """The speaker label for our microphone: config "name", else the first word of the macOS account's full name."""
    n = (cfg().get("name") or "").strip()
    if n:
        return n.split()[0]
    try:
        full = subprocess.run(["id", "-F"], capture_output=True, text=True, timeout=2).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        full = ""
    return full.split()[0].capitalize() if full else "Me"


def notify(title, text):
    if not os.environ.get("CALLREC_NO_NOTIFY"):
        subprocess.run(["osascript", "-e", f"display notification {json.dumps(text)} with title {json.dumps(title)}"],
                       capture_output=True)


def menubar_running():
    return subprocess.run(["pgrep", "-qf", "MacOS/callrec menubar"], capture_output=True).returncode == 0
