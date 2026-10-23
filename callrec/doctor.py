"""callrec doctor: the setup checklist, as text (or --json for the menu bar app's Setup Checklist window).

Each check is {"id", "title", "status", "required", "detail", "hint", "fix"}:
  status   "ok" | "missing" (needs doing) | "optional" (not set up; the recorder works without it) | "unknown"
  hint     what to do, in words a teammate can follow from Terminal
  fix      what the app's button does: {"label", "kind": perm|cli|terminal|key|folder|url, "arg"}

Permissions belong to the app, not to Terminal or Python, so the app writes what macOS told it to
~/.cache/call-recorder/permissions.json; the last self-test's result is the fallback. Never prints a key."""
import json, os, shutil, subprocess, sys, time

from . import core, google, integrations

HAL_DRIVER = "/Library/Audio/Plug-Ins/HAL/CallRecorderMic.driver"
SILERO = "ggml-silero-v5.1.2.bin"
LIVE_MODEL = "small.en"
KNOWN = {   # same table as install.sh: sha256, size
    "ggml-large-v3-turbo.bin": ("1fc70f774d38eb169993ac391eea357ef47c88757ef72ee5943879b7e8e2bc69", 1624555275),
    "ggml-small.en.bin": ("c6138d6d58ecc8322097e0f987c32f1be8bb0a18532a3f88f734d1bbf9c41e5d", 487614201),
    SILERO: ("29940d98d42b91fbd05ce489f3ecf7c72f0a42f027e4875919a28fb4c04ea2cf", 885098),
}
SETTINGS = {   # System Settings > Privacy & Security panes
    "mic": "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone",
    "audio": "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
    "ax": "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
}
STALE_PERMS = 7 * 86400   # older app reports are still shown, marked with their age


def perms_path():
    return os.environ.get("CALLREC_PERMS") or os.path.join(core.CACHE, "permissions.json")


def selftest_path():
    return os.path.join(core.CACHE, "selftest.json")


def ago(ts, now=None):
    s = max(0, int((now or time.time()) - (ts or 0)))
    return "just now" if s < 90 else f"{s // 60} min ago" if s < 5400 else f"{s // 3600} h ago" if s < 172800 else f"{s // 86400} days ago"


def item(id, title, status, required, detail="", hint="", fix=None):
    return {"id": id, "title": title, "status": status, "required": required, "detail": detail, "hint": hint, "fix": fix}


def fix(label, kind, arg=None):
    return {"label": label, "kind": kind, "arg": arg}


# ---------------------------------------------------------------- claude
def claude_state(run=subprocess.run, which=shutil.which):
    """("ok" | "missing" | "logged_out" | "unknown", detail)."""
    exe = which("claude")
    if not exe:
        return "missing", "Claude Code is not installed"
    try:
        r = run([exe, "auth", "status"], capture_output=True, text=True, timeout=10)
        j = json.loads(r.stdout or "{}")
    except (OSError, ValueError, subprocess.SubprocessError):
        return "unknown", "could not ask Claude Code whether it is logged in"
    if not isinstance(j, dict) or "loggedIn" not in j:
        return "unknown", "could not ask Claude Code whether it is logged in"
    if not j.get("loggedIn"):
        return "logged_out", "Claude Code is installed but not logged in"
    who = j.get("email") or j.get("account") or j.get("authMethod") or ""
    return "ok", f"logged in{f' ({who})' if isinstance(who, str) and who else ''}"


def claude_problem(**kw):
    """A friendly sentence when summaries and Live Assist can't use Claude Code, else None."""
    st, _ = claude_state(**kw)
    if st == "missing":
        return ("Live Assist and summaries need Claude Code, which is not installed on this Mac. Install it "
                "(https://claude.com/claude-code), then open Setup Checklist… in the menu bar.")
    if st == "logged_out":
        return ("Live Assist and summaries need Claude Code to be logged in. Open Setup Checklist… in the menu bar "
                "and click Log In (or run `claude auth login` in Terminal).")
    return None


# ---------------------------------------------------------------- permissions
def permissions(now=None):
    """{"mic", "system_audio", "accessibility", "source", "ts"}: the app's own report, else the last self-test."""
    now = now or time.time()
    p = core.read_json(perms_path()) or {}
    if p.get("ts") and now - p["ts"] < STALE_PERMS:
        return dict(p, source="app")
    s = core.read_json(selftest_path()) or {}
    if s:
        return {"mic": s.get("mic_permission") or ("granted" if s.get("microphone") else "unknown"),
                "system_audio": "granted" if s.get("system_audio") else "unknown",
                "accessibility": s.get("accessibility") or "unknown", "source": "selftest", "ts": s.get("ts")}
    return {"source": None}


def perm_item(id, title, val, required, pane, why, src):
    if val == "granted":
        return item(id, title, "ok", required, "allowed" + src)
    if val in ("denied", "not granted", "not asked"):
        word = "not allowed yet" if val == "not asked" else "not allowed"
        return item(id, title, "missing" if required else "optional", required, f"{word}{src}. {why}",
                    f"System Settings > Privacy & Security > {pane}: allow {core.APP_NAME}",
                    fix("Allow…", "perm", id))
    return item(id, title, "unknown", required, f"not checked yet: open Setup Checklist… in the menu bar app. {why}",
                f"System Settings > Privacy & Security > {pane}: allow {core.APP_NAME}", fix("Allow…", "perm", id))


# ---------------------------------------------------------------- models
def model_files(cfg=None):
    m = (cfg or core.cfg()).get("model") or "large-v3-turbo"
    need = [f"ggml-{m}.bin", SILERO]
    live = f"ggml-{LIVE_MODEL}.bin"
    return need, ([] if live in need else [live])


def have_model(name, models=None):
    f = os.path.join(models or core.MODELS, name)
    want = KNOWN.get(name)
    try:
        size = os.path.getsize(f)
    except OSError:
        return False
    return size == want[1] if want else size > 0


def fetch_model(name, models=None, run=subprocess.run, out=print):
    """Resumable download from Hugging Face into the models folder, verified by size + sha256 (as install.sh does)."""
    models = models or core.MODELS
    os.makedirs(models, exist_ok=True)
    repo = "ggml-org/whisper-vad" if name == SILERO else "ggerganov/whisper.cpp"
    f = os.path.join(models, name)
    sha, size = KNOWN.get(name, (None, None))
    if not sha:
        r = run(["curl", "-fsSL", f"https://huggingface.co/{repo}/raw/main/{name}"], capture_output=True, text=True)
        meta = dict(ln.split(" ", 1) for ln in (r.stdout or "").splitlines() if " " in ln)
        sha, size = (meta.get("oid") or "").replace("sha256:", "").strip(), int((meta.get("size") or "0").strip() or 0)
        if r.returncode or not sha or not size:
            raise RuntimeError(f"can't reach Hugging Face for {name}")
    try:
        if os.path.exists(f) and open(f + ".sha256").read().strip() == sha:
            return f   # verified earlier
    except OSError:
        pass
    if not os.path.exists(f):
        out(f"downloading {name} ({size // 1048576} MB; resumes if interrupted)")
        r = run(["curl", "-fL", "--retry", "5", "--retry-delay", "3", "-C", "-", "-o", f + ".part",
                 f"https://huggingface.co/{repo}/resolve/main/{name}"])
        if r.returncode:
            raise RuntimeError(f"download of {name} failed; run it again to resume")
        os.replace(f + ".part", f)
    if os.path.getsize(f) != size:
        os.remove(f)
        raise RuntimeError(f"{name}: wrong size, deleted; run it again")
    got = run(["shasum", "-a", "256", f], capture_output=True, text=True).stdout.split(" ")[0]
    if got != sha:
        os.remove(f)
        raise RuntimeError(f"{name}: sha256 mismatch, deleted; run it again")
    open(f + ".sha256", "w").write(sha + "\n")
    out(f"ok: {name} (sha256 verified)")
    return f


def fetch_models(models=None, **kw):
    need, extra = model_files()
    for name in need + extra:
        if not have_model(name, models):
            fetch_model(name, models, **kw)


# ---------------------------------------------------------------- the checklist
def selftest_item(now=None):
    s = core.read_json(selftest_path())
    run = fix("Run Self-Test", "cli", ["selftest"])
    if not s:
        return item("selftest", "Self-test", "missing", True, "never run: records 5 seconds while the Mac speaks a phrase",
                    "callrec selftest", run)
    good = s.get("passed")
    if good is None:   # results written before "passed" was recorded
        good = bool(s.get("system_audio") and s.get("microphone") and (s.get("transcript_match") or 0) >= 0.6 and s.get("labelled"))
    when = ago(s.get("ts"), now)
    if good:
        return item("selftest", "Self-test", "ok", True, f"passed {when}", "", fix("Run Again", "cli", ["selftest"]))
    bad = [n for k, n in (("system_audio", "call audio silent"), ("microphone", "microphone silent")) if not s.get(k)]
    if (s.get("transcript_match") or 0) < 0.6:
        bad.append("transcript did not match")
    return item("selftest", "Self-test", "missing", True, f"failed {when}: {', '.join(bad) or 'see callrec selftest'}",
                "fix the items above, then: callrec selftest", run)


def checks(now=None, claude=None, which=shutil.which, keys=None, vmic_dir=HAL_DRIVER):
    now = now or time.time()
    c = core.cfg()
    out = []
    cfg_ok = bool(core.read_json(core.cfg_path()))
    out.append(item("app", f"{core.APP_NAME}.app", "ok" if os.access(core.helper(), os.X_OK) and cfg_ok else "missing", True,
                    core.app_path() if cfg_ok else "not installed (no config)", "run install.sh from the call-recorder folder"))

    p = permissions(now)
    src = {"app": "", "selftest": f" (as of the self-test {ago(p.get('ts'), now)})"}.get(p.get("source"), "")
    out.append(perm_item("mic", "Microphone", p.get("mic"), True, "Microphone", "Needed to record your side.", src))
    out.append(perm_item("audio", "System Audio Recording", p.get("system_audio"), True,
                         "Screen & System Audio Recording > System Audio Recording Only", "Needed to record the other side.", src))
    out.append(perm_item("ax", "Accessibility", p.get("accessibility"), False, "Accessibility",
                         "Optional: mute markers and participant names.", src))

    tools = [t for t in ("whisper-cli", "ffmpeg") if not which(t)]
    out.append(item("tools", "whisper-cpp and ffmpeg", "missing" if tools else "ok", True,
                    f"missing: {', '.join(tools)}" if tools else "installed",
                    "brew install whisper-cpp ffmpeg", fix("Install", "terminal", "brew install whisper-cpp ffmpeg") if tools else None))

    need, extra = model_files(c)
    miss = [n for n in need if not have_model(n)]
    miss_extra = [n for n in extra if not have_model(n)]
    get = fix("Download", "cli", ["models", "fetch"])
    if miss:
        out.append(item("models", "Whisper models", "missing", True, f"missing: {', '.join(miss + miss_extra)} (about 2 GB, once)",
                        "callrec models fetch", get))
    elif miss_extra:
        out.append(item("models", "Whisper models", "optional", False, f"live-assist model missing: {', '.join(miss_extra)}",
                        "callrec models fetch", get))
    else:
        out.append(item("models", "Whisper models", "ok", True, ", ".join(n[5:-4] for n in need + extra if n != SILERO)))

    st, det = claude or claude_state(which=which)
    login = fix("Log In…", "terminal", "claude auth login")
    out.append(item("claude", "Claude Code logged in", {"ok": "ok", "unknown": "unknown"}.get(st, "missing"), True,
                    det + ("" if st == "ok" else ". Summaries and Live Assist use it."),
                    {"missing": "install Claude Code: https://claude.com/claude-code", "logged_out": "claude auth login"}.get(st, ""),
                    {"missing": fix("Get Claude Code", "url", "https://claude.com/claude-code"), "logged_out": login,
                     "unknown": login}.get(st)))

    g = google.connected()
    out.append(item("google", "Google connected", "ok" if g else "optional", False,
                    (", ".join(google.me()) or "connected") if g else "optional: names calls from your calendar, adds email context",
                    "" if g else "callrec google connect", None if g else fix("Connect…", "cli", ["google", "connect"])))

    v = os.path.isdir(vmic_dir)
    out.append(item("vmic", "Call Recorder Mic", "ok" if v else "optional", False,
                    "installed: choose it as the microphone in Meet or Zoom" if v else "optional: push-to-ask in Live Assist",
                    "" if v else "callrec install-mic", None if v else fix("Install…", "cli", ["install-mic"])))

    if keys is None:
        from .assist import decide
        keys = decide.load_keys()
    k = bool(keys.get("OPENAI_API_KEY"))
    out.append(item("openai", "OpenAI key", "ok" if k else "optional", False,
                    "set (hidden)" if k else "optional: faster Live Assist decisions",
                    "" if k else "callrec keys set openai", fix("Replace…" if k else "Add Key…", "key", "openai")))

    ps = integrations.projects()
    out.append(item("project", "Project integration", "ok" if ps else "optional", False,
                    ", ".join(i.name for i in ps) if ps else "optional: until one is registered every call stays personal",
                    "" if ps else "callrec projects add ~/path/to/project", fix("Add…", "folder", None)))

    out.append(selftest_item(now))
    return out


def needs_setup(items):
    return [i["id"] for i in items if i["required"] and i["status"] == "missing"]


def report(items):
    mark = {"ok": "ok  ", "missing": "FIX ", "optional": " -  ", "unknown": " ?  "}
    lines = []
    for i in items:
        lines.append(f"{mark.get(i['status'], ' ?  ')} {i['title']}: {i['detail']}")
        if i["status"] != "ok" and i.get("hint"):
            lines.append(f"       -> {i['hint']}")
    todo = needs_setup(items)
    lines.append("")
    lines.append(f"{len(todo)} required item(s) to fix." if todo else "Ready: every required item is done.")
    return "\n".join(lines)


def models_main(argv):
    """callrec models [fetch]: download any missing Whisper model (resumable, sha256-verified)."""
    if list(argv)[:1] not in ([], ["fetch"]):
        sys.exit("usage: callrec models fetch")
    try:
        fetch_models()
    except RuntimeError as e:
        sys.exit(f"callrec models: {e}")
    print("models ready")
    return 0


def main(argv):
    a = list(argv)
    items = checks()
    if "--json" in a:
        print(json.dumps({"items": items, "needs_setup": needs_setup(items)}))
        return 0
    print(report(items))
    return 1 if needs_setup(items) else 0
