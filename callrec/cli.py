"""callrec: a personal call recorder with optional summaries and project integrations.
Botless: audio is captured on this Mac and nothing joins the call.

  callrec start [target] [--app A] [--event ID]  record your mic + system audio, optionally for a chosen meeting
  callrec note "text"                     timestamped note into the running call
  callrec stop [target]                   stop, transcribe, optionally summarise and file to a matched project
  callrec resume [call]                   continue a call that dropped (new audio segment, same call record)
  callrec status | list                   what's recording now / recent calls
  callrec file <call> <target>            file a saved call (or "personal")
  callrec add <target> <file|latest>      import a recording (wav/m4a/mp3...) or a transcript (.txt/.srt)
  callrec open [call] | library           the call library (in the app window; --browser for a web browser)
  callrec open [call] --no-browser        rebuild the library and print its absolute HTML path
  callrec prep ui [--no-browser [--exit-on-stdin-close]]  Prep UI; browser-free mode serves in the foreground
  callrec projects init|add|remove|list [path] project notes or command-hook integrations
  callrec meetings [--days N] [--json]    recent and upcoming Calendar meetings, with recorded status
  callrec google connect [--credentials F] | status | disconnect     Calendar (read-only), optional
  callrec event                           the calendar event and project match the recorder would use right now
  callrec selftest                        5-second check: plays a phrase through the speakers and records it
  callrec menubar [--off]                 Nate's Call Recorder in the menu bar, starts at login
  callrec config [--model M] [--name N]  write the config / migrate a legacy recorder install
  callrec keys set openai|openrouter|typesafe [KEY] | list     decision-model keys for live assist (keys.env, 600)
  callrec doctor [--json]                 setup checklist: permissions, models, Claude, Google, mic, keys, self-test
  callrec models fetch                    download any missing Whisper model (resumable, verified)

<target> is "personal", a notes project name, "<project>:<key>" (e.g. my-project:example.com) or a domain, email or company name that a
registered project knows. <call> is an id from `list`, or "latest". A call that matches no project stays personal:
kept on this Mac only. Data: ~/call-recorder/ (browse it in the call library); config: ~/.config/call-recorder/."""
import difflib, fcntl, json, math, os, re, shutil, signal, subprocess, sys, time
from datetime import datetime

from . import core, google, integrations, library, participants
from . import transcript as tr
from .core import meta, sdir, state

AUDIO_EXT = {".wav", ".m4a", ".mp3", ".aac", ".caf", ".aiff", ".aif", ".mp4", ".mov", ".ogg", ".opus", ".flac", ".webm"}


def me_cmd():
    return [sys.executable, "-m", "callrec"]


def bg(args, log_path):
    """Run `callrec <args>` detached (own session, so it outlives the terminal and can be stopped as a group)."""
    env = dict(os.environ, PYTHONPATH=core.REPO + os.pathsep + os.environ.get("PYTHONPATH", ""))
    log = open(log_path, "a")
    return subprocess.Popen(me_cmd() + args, start_new_session=True, stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=env)


# ---------------------------------------------------------------- recording
def helper_ok():
    return os.access(core.helper(), os.X_OK)


def recorder_opts(c=None):
    """Recorder flags from the config: mic echo cancellation (on by default), plus two testing aids that are off unless
    set by hand or by the e2e harness: mic_keep_raw (also write the unprocessed mic, mic-raw.wav) and tap_exclude_pids
    (processes left out of the system-audio track and the echo reference)."""
    c = c or core.cfg()
    out = ["--echo-cancel", "1" if c.get("mic_echo_cancel", True) else "0"]
    if c.get("mic_keep_raw") or os.environ.get("CALLREC_KEEP_RAW_MIC"):
        out.append("--keep-raw-mic")
    for p in c.get("tap_exclude_pids") or []:
        if str(p).isdigit():
            out += ["--tap-exclude-pid", str(p)]
    return out


def launch(d, segment=1):
    """Start the recorder detached from this terminal. The app (both tracks) if built, else ffmpeg (mic only)."""
    if helper_ok():
        log = os.path.join(d, "recorder.log")
        rj = os.path.join(d, "recorder.json")
        if os.path.exists(rj):        # keep the previous segment's audio gaps: recorder.<n>.json
            old = core.read_json(rj) or {}
            os.replace(rj, os.path.join(d, f"recorder.{old.get('segment') or max(1, segment - 1)}.json"))
        args = ["record", "--dir", d] + (["--segment", str(segment)] if segment > 1 else []) + recorder_opts()
        subprocess.run(["open", "-n", "-g", "-a", core.app_path(), "--stdout", log, "--stderr", log, "--args", *args], check=True)
        info = {}
        for _ in range(100):
            info = core.read_json(rj) or {}
            if info.get("pid") and info.get("mic") != "off":
                return info["pid"], "app"
            time.sleep(0.1)
        if info.get("pid"):
            return info["pid"], "app"
        print(f"callrec: {core.APP_NAME}.app did not start; recording the mic with ffmpeg instead", file=sys.stderr)
    ff = shutil.which("ffmpeg") or sys.exit("callrec: ffmpeg missing (run install.sh)")
    p = subprocess.Popen([ff, "-nostdin", "-hide_banner", "-loglevel", "error", "-f", "avfoundation", "-i", ":default",
                          "-ac", "1", "-ar", "16000", os.path.join(d, "mic.wav" if segment == 1 else f"mic.{segment}.wav")],
                         start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=open(os.path.join(d, "recorder.log"), "a"))
    return p.pid, "ffmpeg (mic only)"


def assist_hook(sid):
    """Live assist for the new recording when `assist_default` is on (docs/LIVE_ASSIST.md)."""
    if core.cfg().get("assist_default"):
        try:
            bg(["assist", "auto", sid], os.path.join(sdir(sid), "assist.log"))
        except OSError as e:
            print(f"callrec: assist not started ({e})", file=sys.stderr)


def rec_info(sid):
    return core.read_json(os.path.join(sdir(sid), "recorder.json")) or {}


def set_target(sid, integration, key, label, project=None):
    m = meta(sid, integration=integration, key=key, label=label, project=project)
    r = state().get("recording") or {}
    if r.get("id") == sid:
        state(recording=dict(r, company=label or ""))
    return m


def candidates(ev, names=(), extra_emails=()):
    """-> (candidates, auto pick or None). Only an exact attendee EMAIL or a (non-free-mail) attendee email DOMAIN may
    file a call without asking: the project lookup sees just the invited addresses for that. Names (attendee display
    names and names seen in the call window) are only suggestions for the
    company picker (via "name"), so someone with the same name never auto-files to an unrelated project contact."""
    mine = core.cfg().get("my_emails") or []
    strict_ev = dict(ev, attendees=[{"email": a.get("email"), "self": a.get("self")} for a in ev.get("attendees") or []
                                    if a.get("email")]) if ev else None
    strong = integrations.match(strict_ev, my_emails=mine)
    seen = {(c["integration"], c["key"]) for c in strong}
    weak = [dict(c, via="name") for c in integrations.match(ev, names=names, extra_emails=extra_emails, my_emails=mine)
            if c.get("key") and (c["integration"], c["key"]) not in seen] if (names or extra_emails or ev) else []
    return strong + weak, integrations.decide([c for c in strong if c.get("via") in ("domain", "email", "lookup")])


def identify(sid, now=None, names=()):
    """Calendar event (title, attendees, Meet link) + project match for the call. Sets the target when exactly one
    project company matches an attendee email or domain; keeps the candidates for the company question otherwise
    (name-only matches are suggestions there, never filed by themselves). Silent without Google."""
    m = meta(sid)
    ev = m.get("event")
    if not ev and google.connected():
        ev = google.current_event(now if now is not None else m.get("started") or time.time(), app=m.get("app"))
        if ev:
            m = meta(sid, event=ev)
    cands, pick = candidates(ev, names=names)
    m = meta(sid, candidates=cands)
    if pick and not m.get("key"):
        m = set_target(sid, pick["integration"], pick["key"], pick["label"], pick.get("project"))
    return m


def start(target=None, app=None, quiet=False, watch_end=True, now=None, event_id=None):
    if core.recording():
        sys.exit(f"already recording ({core.recording()['id']}); stop it first: callrec stop")
    integ = key = label = None
    if target:
        try:
            integ, key, label = integrations.resolve(target)
        except ValueError as e:
            sys.exit(f"callrec: {e}")
    chosen_event = None
    if event_id:
        chosen_event = google.event(event_id)
        if not chosen_event:
            sys.exit("callrec: that Calendar meeting is unavailable; refresh Meetings and try again")
    sid = datetime.now().strftime("%Y-%m-%d-%H%M%S")
    d = sdir(sid)
    os.makedirs(d)
    t0 = time.time()
    m = meta(sid, started=t0, key=key, label=label, integration=integ, app=app, source="recorded", status="recording",
             segments=[{"n": 1, "started": t0}])
    if chosen_event:
        m = meta(sid, event=chosen_event)
    pid, mode = launch(d)
    info = rec_info(sid)
    state(recording={"id": sid, "pid": pid, "started": m["started"], "company": label or "", "sys": info.get("sys", mode), "segment": 1})
    meta(sid, mode=mode)
    assist_hook(sid)
    if watch_end and mode == "app" and core.cfg().get("auto_stop"):
        bg(["watch", sid], os.path.join(d, "watch.log"))
    try:
        m = identify(sid, now)  # An explicit filing target still gets the Calendar title and attendees.
    except Exception as e:                    # never let identification break a recording
        print(f"callrec: identify skipped ({e})", file=sys.stderr)
        m = meta(sid)
    if not quiet:
        sysmsg = "mic + system audio" if info.get("sys") == "ok" else f"mic only ({info.get('sys') or mode})"
        ev = (m.get("event") or {}).get("title")
        print(f"Recording {sid} ({sysmsg}){" with " + m["label"] if m.get("label") else ""}"
              f"{f' · {ev}' if ev else ''}.\n  note:  callrec note \"...\"\n  stop:  callrec stop")
    return sid


def stop_recorder(sid=None, ended_by=None):
    """Stop the running recorder (only if it is `sid`, when given). Returns the call id, or None if nothing to stop."""
    s0 = state().get("recording") or {}
    if not s0 or (sid and s0.get("id") != sid):
        return None
    m0 = meta(s0["id"])
    now = time.time()
    ended = {"id": s0["id"], "ts": now, "company": m0.get("label") or ""} if ended_by == "auto" else None
    r = core.take_recording(sid, ended=ended, last_stop={"id": s0["id"], "ts": now, "label": label_of(m0), "app": m0.get("app")})
    if not r:
        return None
    pid = r.get("pid")
    if core.alive(pid):
        os.kill(int(pid), signal.SIGTERM)
        for _ in range(100):
            if not core.alive(pid):
                break
            time.sleep(0.1)
        else:
            os.kill(int(pid), signal.SIGKILL)
    sid = r["id"]
    n = r.get("segment") or 1
    for t in ("mic", "sys"):
        tr.fix_wav(core.seg_file(sid, t + ".wav", n))
    segs = core.segments(sid)
    for s in segs:
        if s["n"] == n:
            s["stopped"] = now
            s["seconds"] = round(max([tr.wav_seconds(core.seg_file(sid, t + ".wav", n)) for t in ("mic", "sys")] + [0]), 1) \
                or round(now - (s.get("started") or now), 1)
    meta(sid, status="stopped", stopped=now, segments=segs, **({"ended_by": ended_by} if ended_by else {}))
    return sid


def label_of(m):
    if m.get("label"):
        return m["label"]
    if (m.get("event") or {}).get("title"):
        return m["event"]["title"]
    return datetime.fromtimestamp(m.get("started") or time.time()).strftime("%b %-d %-I:%M %p") + (f" ({m['app']})" if m.get("app") else "")


def note(text):
    r = core.recording() or sys.exit("not recording; notes go into a running call")
    off = time.time() - r["started"]
    with open(os.path.join(sdir(r["id"]), "notes.jsonl"), "a") as f:
        f.write(json.dumps({"t": round(off, 1), "text": text}) + "\n")
    print(f"noted at {core.clock(off)}")


# ---------------------------------------------------------------- resume
def resumable(app=None, now=None, event="auto"):
    """The last call, if a call starting now looks like a continuation of it: stopped within resume_window_min and the
    same calendar event or Meet link when known, else the same call app. -> {} or {id, label, gap_s, why}."""
    now = now or time.time()
    if core.recording():
        return {}
    ls = state().get("last_stop") or {}
    win = float(core.cfg().get("resume_window_min") or 15) * 60
    if not ls.get("id") or now - (ls.get("ts") or 0) > win or not os.path.isdir(sdir(ls["id"])):
        return {}
    m = meta(ls["id"])
    if m.get("source") != "recorded":
        return {}
    last_ev = m.get("event") or {}
    cur = google.current_event(now, app=app) if event == "auto" and last_ev and google.connected() else (event if event != "auto" else None)
    why = None
    if last_ev and cur:
        if last_ev.get("id") and last_ev.get("id") == cur.get("id"):
            why = "event"
        elif last_ev.get("meet") and last_ev.get("meet") == cur.get("meet"):
            why = "meet"
        else:
            return {}                     # both known and different: a new call
    elif app and m.get("app") == app:
        why = "app"
    elif not app and not m.get("app"):
        why = "app"
    if not why:
        return {}
    return {"id": ls["id"], "label": label_of(m), "gap_s": round(now - ls["ts"]), "why": why}


def resume(ref=None, quiet=False):
    if core.recording():
        sys.exit(f"already recording ({core.recording()['id']})")
    sid = core.find(ref)
    m = meta(sid)
    if m.get("source") != "recorded":
        sys.exit(f"{sid} was imported, not recorded; start a new recording instead")
    p = state().get("processing") or {}
    if p.get("id") == sid and core.alive(p.get("pid")):
        core.kill_group(p["pid"])                        # it will be re-processed with the new segment on stop
        state(processing=None)
    for q in state().get("processing_queue") or []:      # a queued run of this call also exits (it would skip anyway)
        if q.get("id") == sid and core.alive(q.get("pid")) and q.get("pid") != os.getpid():
            core.kill_group(q["pid"])
    segs = core.segments(sid)
    n = max(s["n"] for s in segs) + 1
    t = time.time()
    pid, mode = launch(sdir(sid), segment=n)
    segs.append({"n": n, "started": t})
    for f in ("summary.md", "summary_usage.json"):
        if os.path.exists(os.path.join(sdir(sid), f)):
            os.remove(os.path.join(sdir(sid), f))
    meta(sid, segments=segs, status="recording", stopped=None, refile=bool(m.get("filed")))
    info = rec_info(sid)
    state(recording={"id": sid, "pid": pid, "started": m["started"], "company": m.get("label") or "",
                     "sys": info.get("sys", mode), "segment": n}, ended=None)
    assist_hook(sid)
    if mode == "app" and core.cfg().get("auto_stop"):
        bg(["watch", sid], os.path.join(sdir(sid), "watch.log"))
    gap = t - (segs[-2].get("stopped") or t)
    if not quiet:
        print(f"Resumed {sid} ({label_of(m)}) after {core.minutes(gap)}: recording segment {n}.")
    return sid


# ---------------------------------------------------------------- processing
def segment_lines(sid, s, me, progress):
    """One segment -> (lines on its own clock, two_tracks, separate, seconds)."""
    n = s["n"]
    f = lambda t, ext: core.seg_file(sid, t + ext, n)
    has = lambda t, ext: os.path.exists(f(t, ext))
    for t in ("mic", "sys"):
        tr.fix_wav(f(t, ".wav"))
    # A track is transcribed if it has sound; once compressed (no WAV), its cached Whisper JSON is reused.
    wavs = [f(t, ".wav") for t in ("mic", "sys") if has(t, ".wav") and tr.peak(f(t, ".wav")) > 0.003]
    segs = tr.transcribe(wavs, progress) if wavs else {}
    got = {t: segs.get(f(t, ".wav")) if f(t, ".wav") in segs else (tr.load_segs(f(t, ".json")) if has(t, ".json") else [])
           for t in ("mic", "sys")}
    m = meta(sid)
    separate = m.get("source") == "recorded" and (has("sys", ".wav") or has("sys", ".m4a"))
    st = {}
    lines = tr.merge(got["mic"], got["sys"], me=me if separate else "Speaker", them="Them",
                     muted=tr.load_mute(f("mute", ".json")), ptt=tr.load_ptt(f("ptt", ".json")), stats=st)
    # Refresh even an empty result so reprocessing cannot leave a stale echo-removal audit.
    core.write_json(f("echo", ".json"), st)
    if st["echo_dropped"]:
        print(f"callrec: echo filter dropped {st['echo_dropped']} of {st['mic_lines']} mic lines (segment {n})", file=sys.stderr)
    secs = s.get("seconds") or max([tr.wav_seconds(f(t, ".wav")) for t in ("mic", "sys")] + [l[1] for l in lines] + [0])
    lines = sorted(lines + tr.audio_gap_lines(rec_gaps(sid, n), me=me if separate else "Speaker", end=secs), key=lambda l: l[0])
    return lines, separate and bool(got["sys"]), separate, secs


def rec_gaps(sid, n):
    """Audio gaps the native recorder logged for segment n (recorder.json, or recorder.<n>.json once resumed)."""
    for p in (os.path.join(sdir(sid), "recorder.json"), os.path.join(sdir(sid), f"recorder.{n}.json")):
        j = core.read_json(p) or {}
        if isinstance(j, dict) and (j.get("segment") or 1) == n and j.get("gaps"):
            return j["gaps"]
    return []


def background(sid, m):
    """Calendar and project context for the summary (all optional)."""
    parts = []
    ev = m.get("event") or {}
    if ev.get("title"):
        att = [tr.who_line(a) for a in ev.get("attendees") or [] if not a.get("self")]
        parts.append(f"Calendar event: {ev['title']}" + (f"\nInvited: {'; '.join(att)}" if att else ""))
    if m.get("names"):
        parts.append("Names seen in the call window: " + ", ".join(m["names"]))
    emails = [a["email"] for a in ev.get("attendees") or [] if a.get("email") and not a.get("self")]
    i = integrations.by_name(m.get("integration")) if m.get("integration") else None
    if i and m.get("key") and m.get("key") != "personal":
        ctx = i.context({"key": m["key"], "label": m.get("label"), "emails": emails, "names": m.get("names") or [],
                         "title": ev.get("title")})
        if ctx:
            parts.append(f"From the {i.name} records:\n{ctx}")
    return tr.background_block(parts)


def _state_edit(fn):
    """Read-modify-write state.json under its lock (fn mutates the dict; returns True to write)."""
    p = core._state_path()
    with open(p + ".lock", "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        s = core.read_json(p) or {}
        if fn(s):
            core.write_json(p, s)
        return s


def _queue(sid, add):
    """state.processing_queue: [{id, pid}] of runs waiting for the processing lock (oldest first)."""
    me = {"id": sid, "pid": os.getpid()}

    def edit(s):
        q = [x for x in s.get("processing_queue") or [] if x != me and core.alive(x.get("pid"))]
        if add:
            q.append(me)
        s["processing_queue"] = q
        return True
    _state_edit(edit)


def _clear_processing(sid):
    """Clear state.processing only if it is still this run's (a later run may already show its own progress)."""
    def edit(s):
        p = s.get("processing") or {}
        if p.get("id") == sid and p.get("pid") == os.getpid():
            s["processing"] = None
            return True
        return False
    _state_edit(edit)


def process_lock_path():
    return os.path.join(core.audio_dir(), "process.lock")


def process(sid, show=None):
    """One call at a time: back-to-back calls queue on an exclusive lock (state.processing_queue lists the waiting
    ones) instead of running whisper side by side and clobbering state.processing. A queued run skips when, by the
    time it gets the lock, the call is recording again (resumed: it is processed after that stop) or another run
    finished it meanwhile."""
    show = show or (lambda s: None)
    os.makedirs(core.audio_dir(), exist_ok=True)
    with open(process_lock_path(), "a") as lk:
        waited_from = None
        try:
            fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            waited_from = time.time()
            _queue(sid, True)
            show("queued")
            try:
                fcntl.flock(lk, fcntl.LOCK_EX)
            finally:
                _queue(sid, False)
        if (state().get("recording") or {}).get("id") == sid:
            print(f"callrec: {sid} is recording again; it is processed when that recording stops", file=sys.stderr)
            return meta(sid)
        tp = os.path.join(sdir(sid), "transcript.md")
        if (waited_from is not None and meta(sid).get("status") == "done" and os.path.exists(tp)
                and os.path.getmtime(tp) >= waited_from):
            return meta(sid)                     # a run queued ahead of us already processed this call
        return _process(sid, show)


def _process(sid, show):
    """Transcribe each segment, merge, summarise and write the record; then file it if a project is set.
    Re-runnable: finished steps are cached in the call folder."""
    d = sdir(sid)
    show = show or (lambda s: None)
    state(processing={"id": sid, "pid": os.getpid(), "progress": "starting"})
    last = [0.0]

    def progress(s):
        show(s)
        if time.time() - last[0] > 1:
            last[0] = time.time()
            state(processing={"id": sid, "pid": os.getpid(), "progress": s})
    try:
        m = meta(sid, status="processing")
        me = core.my_name()
        segs = core.segments(sid)
        t0 = segs[0].get("started") or m.get("started") or 0
        parts, two, separate, total = [], False, False, 0.0
        prev_stop = None
        for s in segs:
            lines, two_s, sep_s, secs = segment_lines(sid, s, me, progress)
            two, separate, total = two or two_s, separate or sep_s, total + secs
            off = (s.get("started") or t0) - t0 if s["n"] > 1 else 0.0
            gap = None if prev_stop is None else max(0.0, (s.get("started") or 0) - prev_stop)
            parts.append((off, gap, lines))
            prev_stop = s.get("stopped") or ((s.get("started") or t0) + secs)
        lines = tr.join_segments(parts)
        if os.path.exists(os.path.join(d, "import.srt")):
            lines = tr.merge(tr.parse_srt(open(os.path.join(d, "import.srt")).read()), [], me="Speaker")
        if os.path.exists(os.path.join(d, "import.txt")):
            lines = [(0, 0, None, open(os.path.join(d, "import.txt")).read().strip())]
        # names seen in the call window (best effort), and who joined without being invited
        ev = m.get("event") or {}
        mine = [core.my_name(), core.cfg().get("name") or ""] + [a.get("name") or "" for a in ev.get("attendees") or [] if a.get("self")]
        names = [n["name"] for n in participants.collect(sid, exclude=mine)]
        m = meta(sid, names=names, also_joined=participants.also_joined([{"name": n} for n in names], ev.get("attendees")) if ev else [])
        if names and not m.get("key") and not m.get("event"):
            try:
                m = identify(sid, names=names)             # impromptu call: match on the names
            except Exception as e:
                print(f"callrec: identify skipped ({e})", file=sys.stderr)
        dur = total or max([l[1] for l in lines] + [0])
        notes = [f"[{core.clock(n['t'])}] {n['text']}" for n in read_notes(sid)]
        text = "\n\n".join(tr.line_md(s, who, t) for s, e, who, t in lines) or "(no speech found)"
        # The summary sees only what the call heard: no muted asides or push-to-ask lines; a project may receive it.
        plain = "\n".join(tr.plain_line(s, who, t) for s, e, who, t in lines if not tr.private(who))
        has_gaps = any(who == tr.GAP for s, e, who, t in lines)
        spoken = [l for l in lines if l[2] not in (tr.GAP, tr.AUDIO_GAP) and not tr.private(l[2])]
        summary = tr.summarize(sid, plain, notes, me, m.get("label"), progress, project=m.get("project"),
                               background=background(sid, m), gaps=has_gaps, started=t0 or None) if spoken else None
        via = f", via {m['app']}" if m.get("app") else ""
        participants_ = f"{me} (mic); Them (call audio{via})" if two else \
            f"{me} (mic); two tracks, no remote audio detected{' from ' + m['app'] if m.get('app') else ''}" if separate else \
            "one recording, speakers not separated"
        meta(sid, duration=round(dur), participants=participants_, status="done", speakers=separate)
        open(os.path.join(d, "transcript.md"), "w").write(tr.render(sid, text, summary, notes))
        state(last={"id": sid, "transcript": os.path.join(d, "transcript.md"), "label": label_of(meta(sid)),
                    "filed": None, "ready": None if os.environ.get("CALLREC_NO_NOTIFY") else time.time()})
        tr.compress(sid)
        with open(os.path.join(d, ".lock"), "w") as lk:      # `file` may have set the target while we worked
            fcntl.flock(lk, fcntl.LOCK_EX)
            m = meta(sid)
            if m.get("integration") and m.get("key") not in (None, "personal") and (not m.get("filed") or m.get("refile")):
                try:
                    before = (m.get("label"), m.get("project"))
                    file_call(sid)
                    if (meta(sid).get("label"), meta(sid).get("project")) != before:   # the project filled these in
                        open(os.path.join(d, "transcript.md"), "w").write(tr.render(sid, text, summary, notes))
                except RuntimeError as e:      # e.g. the project's file hook isn't set up: keep it local, file it later
                    print(f"callrec: not filed ({e}); later: callrec file {sid} {m['integration']}:{m['key']}", file=sys.stderr)
                    meta(sid, file_error=str(e)[:300])
        m = meta(sid)
        refresh_library()
        if not core.menubar_running():  # the menu-bar app shows its own "Transcript ready" card
            core.notify("Transcript ready", (m.get("label") or "Saved on this Mac") + ". Open it: callrec open")
        return m
    except Exception as e:
        meta(sid, status="failed", error=str(e)[:300])
        core.notify("Call processing failed", str(e)[:100])
        raise
    finally:
        _clear_processing(sid)


def read_notes(sid):
    p = os.path.join(sdir(sid), "notes.jsonl")
    return [json.loads(l) for l in open(p) if l.strip()] if os.path.exists(p) else []


def refresh_library():
    """Rebuild the call library page. Never lets a library problem fail a call."""
    try:
        return library.build(core.audio_dir())
    except Exception as e:
        print(f"callrec: library not rebuilt ({e})", file=sys.stderr)


def open_library(ref=None, open_browser=True, force_browser=False):
    """Build the selected call, returning a browser URL or (--no-browser) an absolute HTML path."""
    try:
        sid = core.find(ref) if core.sessions() else ""
    except SystemExit:
        if open_browser:
            raise
        sid = ""  # the app window asked for a call that isn't here: show the whole library instead of an error
    try:
        path = library.build(core.audio_dir(), start=sid)
    except Exception as e:
        sys.exit(f"callrec: could not build the call library ({e})")
    if not open_browser:
        return path
    # Hand off to the app only for the real library: a temp CALLREC_DIR/CALLREC_CONFIG (tests, scratch runs) or
    # CALLREC_NO_APP=1 keeps the installed app out of it.
    isolated = any(os.environ.get(k) for k in ("CALLREC_NO_APP", "CALLREC_DIR", "CALLREC_CONFIG"))
    if not force_browser and not isolated and os.path.isdir(core.app_path()):
        # Show it in the app window (callrec:// is handled by Nate's Call Recorder.app); --browser keeps the old way.
        url = "callrec://open/" + (sid or "")
        if subprocess.run(["open", url], capture_output=True).returncode == 0:
            return url
    url = library.url_for(path, sid)
    library.open_url(url)
    return url


# ---------------------------------------------------------------- filing
def file_call(sid):
    """Write project notes or call its file hook (new record, or an update after a resume)."""
    m = meta(sid)
    i = integrations.by_name(m.get("integration")) or (_ for _ in ()).throw(RuntimeError(f"project {m.get('integration')!r} is not registered"))
    hub_md, hub_meta, payload = write_hub_copy(sid, m)
    if i.builtin:
        ev = m.get("event") or {}
        summary_path = os.path.join(sdir(sid), "summary.md")
        summary = ""
        if os.path.isfile(summary_path):
            with open(summary_path, encoding="utf-8") as f:
                summary = tr.strip_actions(f.read())
        payload.update(meeting_title=ev.get("title") or m.get("label") or "Call",
                       event_id=ev.get("id"), summary=summary)
        # Notes projects include the complete invitation list; legacy hook payloads stay unchanged.
        invited = [{"name": a.get("name"), "email": a.get("email")} for a in ev.get("attendees") or []
                   if a.get("name") or a.get("email")]
        payload["attendees"] = invited + [a for a in payload["attendees"] if a not in invited]
    res = i.file(hub_md, hub_meta, payload)
    upd = {"filed": res["ref"], "refile": False, "file_error": None}
    if res.get("label"):
        upd["label"] = res["label"]
    if res.get("project"):
        upd["project"] = res["project"]
    m = meta(sid, **upd)
    s = state().get("last") or {}
    if s.get("id") == sid:
        state(last=dict(s, filed=res["ref"], label=m.get("label") or m.get("key")))
    return res["ref"]


def write_hub_copy(sid, m):
    """hub.md (the shareable copy of transcript.md) and hub_meta.json (the whitelisted fields) in the call folder.
    -> (hub.md path, hub_meta.json path, payload)."""
    d = sdir(sid)
    hub_md, hub_meta = os.path.join(d, "hub.md"), os.path.join(d, "hub_meta.json")
    with open(os.path.join(d, "transcript.md"), encoding="utf-8") as f:
        local = f.read()
    with open(hub_md, "w", encoding="utf-8") as f:
        f.write(tr.hub_copy(local))
    payload = dict(hub_payload(m), transcript=hub_md)
    core.write_json(hub_meta, {k: v for k, v in payload.items() if k != "transcript"})
    return hub_md, hub_meta, payload


HUB_KEYS = ("id", "key", "label", "project", "started", "date", "duration", "participants", "attendees", "recorded_by", "me",
            "source", "ref")


def hub_payload(m):
    """The only call metadata a project's file hook receives: date, duration, participants (names and
    emails), company key and label, project, who recorded it and the source; plus the call id (its start time) and
    the filing ref for updates. Never the full meta.json (calendar description, app, candidates, errors...)."""
    ev = m.get("event") or {}
    att = [{"name": a.get("name"), "email": a.get("email")} for a in ev.get("attendees") or []
           if not a.get("self") and (a.get("name") or a.get("email"))]
    att += [{"name": n, "email": None} for n in m.get("names") or [] if n not in {a["name"] for a in att}]
    started = m.get("started")
    me = core.my_name()
    p = {"id": m.get("id"), "key": m.get("key"), "label": m.get("label"), "project": m.get("project"), "started": started,
         "date": datetime.fromtimestamp(started).astimezone().isoformat(timespec="minutes") if started else None,
         "duration": m.get("duration"), "participants": m.get("participants"), "attendees": att, "recorded_by": me,
         "me": me, "source": m.get("source", "recorded"), "ref": m.get("filed")}
    assert set(p) <= set(HUB_KEYS)
    return p


def file_cmd(ref, target):
    sid = core.find(ref)
    try:
        integ, key, label = integrations.resolve(target)
    except ValueError as e:
        sys.exit(f"callrec: {e}")
    with open(os.path.join(sdir(sid), ".lock"), "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        before = meta(sid)
        changed = (integ, key) != (before.get("integration"), before.get("key"))
        updates = {"integration": integ, "key": key, "label": label}
        if changed:
            updates.update(filed=None, project=None, refile=False, file_error=None)
        m = meta(sid, **updates)
        if key == "personal":
            print(f"{sid}: personal, future updates stay in the local library")
        elif m.get("status") == "done":
            try:
                print(f"filed to {integ}: {file_call(sid)}")
            except (RuntimeError, OSError, ValueError) as e:
                meta(sid, **{k: before.get(k) for k in (*updates, "filed", "refile", "file_error", "project")})
                sys.exit(f"callrec: {integ} could not file it: {e}")
        elif m.get("filed"):
            print(f"already filed: {integ}: {m['filed']}")
        else:
            print(f"{sid} will be filed to {label} ({integ}) when transcription finishes")
        if changed and before.get("filed"):
            print(f"Previous copy remains in {before.get('integration')}: {before['filed']}")
    refresh_library()


def suggest(sid=None):
    cands = meta(sid).get("candidates") or [] if sid and os.path.isdir(sdir(sid)) else []
    return integrations.suggestions(cands)


def meetings(days=7, now=None):
    """Calendar events with locally recorded call IDs, for the CLI and native Meetings tab."""
    if not 1 <= days <= 365:
        raise ValueError("--days must be between 1 and 365")
    connected = google.connected()
    events = google.meetings(days=days, now=now) if connected else []
    recorded = {}
    for sid in core.sessions():
        m = meta(sid)
        event_id = (m.get("event") or {}).get("id")
        if event_id and m.get("source") == "recorded":
            recorded.setdefault(event_id, []).append(sid)
    return {"connected": connected,
            "meetings": [dict(ev, recorded=bool(recorded.get(ev.get("id"))),
                              call_ids=recorded.get(ev.get("id"), [])) for ev in events]}


def meetings_cmd(args, json_output=False):
    import argparse
    parser = argparse.ArgumentParser(prog="callrec meetings")
    parser.add_argument("--days", type=int, default=7, help="days before and after now (1–365; default 7)")
    options = parser.parse_args(args)
    try:
        result = meetings(days=options.days)
    except ValueError as e:
        parser.error(str(e))
    if json_output:
        print(json.dumps(result))
        return
    if not result["connected"]:
        print("Connect Google Calendar to see meetings: callrec google connect --credentials <client.json>")
    elif not result["meetings"]:
        print("No Calendar meetings found in this window.")
    for ev in result["meetings"]:
        start = datetime.fromtimestamp(ev["start"]).astimezone().strftime("%a %b %d %I:%M %p %Z")
        end = datetime.fromtimestamp(ev["end"]).astimezone().strftime("%b %d %I:%M %p %Z")
        print(f"{start} – {end}  {ev['title'] or '(Untitled meeting)'}  "
              f"[{'recorded: ' + ', '.join(ev['call_ids']) if ev['recorded'] else 'not recorded'}]")
        attendees = "; ".join(tr.who_line(a) for a in ev.get("attendees") or [])
        if attendees:
            print(f"  Attendees: {attendees}")
        if ev.get("meet"):
            print(f"  Join: {ev['meet']}")
        print(f"  Event: {ev['id']}")


def projects_init(args):
    import argparse
    parser = argparse.ArgumentParser(prog="callrec projects init")
    parser.add_argument("path", nargs="?", default=".")
    parser.add_argument("--name")
    parser.add_argument("--notes-dir")
    parser.add_argument("--domain", action="append", default=[])
    parser.add_argument("--title-keyword", action="append", default=[])
    parser.add_argument("--email", action="append", default=[])
    parser.add_argument("--no-input", action="store_true", help="use defaults for omitted options")
    options = parser.parse_args(args)
    default_name = os.path.basename(os.path.abspath(os.path.expanduser(options.path)))
    interactive = sys.stdin.isatty() and not options.no_input
    name, notes_dir = options.name, options.notes_dir
    if interactive:
        if name is None:
            name = input(f"Project name [{default_name}]: ").strip() or default_name
        if notes_dir is None:
            notes_dir = input("Notes directory [calls]: ").strip() or "calls"
        for flag, title in (("domain", "Attendee domains"), ("title_keyword", "Meeting title keywords"), ("email", "Attendee emails")):
            if not getattr(options, flag):
                value = input(f"{title} (comma-separated; Enter to skip): ").strip()
                setattr(options, flag, [x.strip() for x in value.split(",") if x.strip()])
    try:
        project = integrations.init_project(options.path, name=name or default_name, notes_dir=notes_dir or "calls",
                                            domains=options.domain, title_keywords=options.title_keyword, emails=options.email)
    except (ValueError, OSError, RuntimeError) as e:
        parser.error(str(e))
    notes_dir = project.m["notes_dir"]
    print(f"Registered {project.name} ({project.path}). Call notes: {notes_dir}/")
    print("\nPaste into your project's CLAUDE.md or AGENTS.md:\n")
    print(f"Call notes live in {notes_dir}/; read {notes_dir}/INDEX.md for recent calls before follow-ups. "
          "Use each call's summary and transcript as context. The recorder never drafts or sends email; "
          "follow-ups are this project's agents' job.")


# ---------------------------------------------------------------- commands
def stop(target=None, detach=False):
    sid = stop_recorder()
    if not sid:
        open_ = [s for s in core.sessions() if meta(s).get("status") in ("recording", "stopped")]
        sid = open_[-1] if open_ else sys.exit("not recording")
    m = meta(sid)
    print(f"Stopped {sid} ({core.minutes(sum(s.get('seconds') or 0 for s in core.segments(sid)))}).")
    if target:
        file_cmd(sid, target)
    elif not m.get("key") and sys.stdin.isatty() and not detach:
        ask_target(sid)
    if detach:
        spawn_process(sid)
        print("Transcribing in the background; the menu bar shows progress.")
        return sid
    run_process(sid)
    return sid


def ask_target(sid):
    sug = suggest(sid)
    print("\nWho was the call with?")
    for i, s in enumerate(sug[:9], 1):
        print(f"  {i}. {s['label']}")
    print("  Enter: personal (keep on this Mac only)")
    while True:
        a = input("Number, domain, email or company name: ").strip()
        if not a:
            return
        if a.isdigit() and 1 <= int(a) <= len(sug[:9]):
            a = sug[int(a) - 1]["key"]
        try:
            integ, key, label = integrations.resolve(a)
            meta(sid, integration=integ, key=key, label=label)
            return
        except ValueError as e:
            print(f"  {e}")


def spawn_process(sid):
    bg(["process", sid], os.path.join(sdir(sid), "process.log"))


class CallEnd:
    """Decides that a call is over: the call app that triggered the recording (any known call app after a manual start)
    has not used audio input for `after` seconds in a row. `after` is only a debounce (~1 s) against the blip of a
    device switch. Armed only once that app has been seen using input, so recording something that isn't a call never
    stops by itself. Unknown readings (None) change nothing."""

    def __init__(self, app=None, after=core.AUTO_STOP_DEBOUNCE):
        self.app, self.after, self.seen, self.gone = app, after, False, None

    def active(self, users):
        return any(u.get("app") and (self.app is None or u["app"] == self.app)
                   and not str(u.get("bundle") or "").startswith(core.OWN_BUNDLE) for u in users)

    def update(self, users, now):
        if users is None:
            return False
        if self.active(users):
            self.seen, self.gone = True, None
            return False
        if not self.seen:
            return False
        if self.gone is None:
            self.gone = now
        return now - self.gone >= self.after


def input_users(sid):
    """Processes using audio input now, as the recorder last saw them (it polls Core Audio every second and leaves
    itself out): [{bundle, pid, app}]. None when unknown (stale or missing)."""
    info = rec_info(sid)
    if not isinstance(info.get("inputs"), list) or time.time() - (info.get("updated") or 0) > 10:
        return None
    return info["inputs"]


def watch(sid, source=input_users, now=time.time, sleep=time.sleep, every=0.25, log=None):
    """Runs beside a recording; stops it as soon as the call app lets go of the mic (after the ~1 s debounce)."""
    log = log or (lambda msg: print(f"{datetime.now():%H:%M:%S} {msg}", flush=True))
    end = CallEnd(meta(sid).get("app"))
    r = state().get("recording") or {}
    t0 = now()
    seg = r.get("segment") or 1
    at = lambda: f"t={now() - t0:.1f}s"
    log(f"watching {sid} segment {seg}: {end.app or 'any call app'}; stop when it lets go of the mic ({end.after:g} s debounce)")
    seen, gone, unknown = False, None, False
    while True:
        r = state().get("recording")
        if not r or r.get("id") != sid or (r.get("segment") or 1) != seg or not core.alive(r.get("pid")):
            log(f"{at()} recording stopped another way; watcher exits")
            return False
        if not core.cfg().get("auto_stop"):
            log(f"{at()} auto-stop turned off; watcher exits")
            return False
        users = source(sid)
        if (users is None) != unknown:
            unknown = users is None
            log(f"{at()} " + ("mic readings unavailable (recorder status stale); waiting" if unknown else "mic readings back"))
        fire = end.update(users, now())
        if end.seen and not seen:
            seen = True
            log(f"{at()} {end.app or 'call app'} is using the mic: auto-stop armed")
        if end.gone is not None and gone is None:
            log(f"{at()} {end.app or 'call app'} released the mic")
        elif end.gone is None and gone is not None:
            log(f"{at()} {end.app or 'call app'} is using the mic again after {now() - gone:.1f} s (device switch): keep recording")
        gone = end.gone
        if fire:
            log(f"{at()} auto-stop fired")
            return auto_stop(sid)
        sleep(every)


def auto_stop(sid):
    """Stop + the normal background processing; the menu bar sees state.ended and asks for the company if unset."""
    if not stop_recorder(sid, ended_by="auto"):
        return False
    m = meta(sid)
    core.notify("Call ended. Recording stopped.", f"Transcribing the call with {m['label']}." if m.get("label") else
                "Transcribing now. Pick who it was with in the menu bar.")
    spawn_process(sid)
    return True


def run_process(sid):
    tty = sys.stdout.isatty()
    m = process(sid, show=(lambda s: print(f"\r  {s:<30}", end="", flush=True)) if tty else None)
    if tty:
        print("\r" + " " * 34 + "\r", end="")
    print(f"Transcript: callrec open {sid}   (call library, in the app window)")
    if m.get("filed"):
        print(f"Filed to {m['integration']}: {m['filed']}")
    elif m.get("integration") and m.get("key") not in (None, "personal"):
        print(f"Not filed yet: callrec file {sid} {m['integration']}:{m['key']}")
    else:
        print(f"Personal: kept on this Mac only (file it: callrec file {sid} <target>).")


def add(target, src):
    """Import an audio file or a transcript from anywhere (phone voice memo, Zoom cloud export, an old recording)."""
    if src in ("latest", "last"):
        pend = [s for s in core.sessions() if not meta(s).get("filed") and meta(s).get("key") != "personal"
                and meta(s).get("status") != "recording"]
        if pend:
            sid = pend[-1]
            print(f"Using the latest unfiled call: {sid}")
            meta(sid, key=None)
            file_cmd(sid, target)
            if meta(sid).get("status") != "done":
                run_process(sid)
            return
        src = latest_audio() or sys.exit("no unfiled call or recent audio file found; give a path")
        print(f"Importing {src}")
    src = os.path.expanduser(src)
    if not os.path.exists(src):
        sys.exit(f"no such file: {src}")
    ext = os.path.splitext(src)[1].lower()
    if ext not in AUDIO_EXT | {".txt", ".srt"}:
        sys.exit(f"can't import {ext} files: use audio (wav/m4a/mp3...) or a .txt/.srt transcript")
    try:
        integ, key, label = integrations.resolve(target)
    except ValueError as e:
        sys.exit(f"callrec: {e}")
    when = file_time(src)
    sid = datetime.fromtimestamp(when).strftime("%Y-%m-%d-%H%M%S")
    while os.path.exists(sdir(sid)):
        sid = sid[:-2] + f"{(int(sid[-2:]) + 1) % 60:02d}"
    os.makedirs(sdir(sid))
    meta(sid, started=when, key=key, label=label, integration=integ, source=f"imported from {os.path.basename(src)}", status="stopped")
    if ext in (".txt", ".srt"):
        shutil.copyfile(src, os.path.join(sdir(sid), "import" + ext))     # new file, umask mode (0600), not the source's
    else:
        ff = shutil.which("ffmpeg") or sys.exit("callrec: ffmpeg missing (run install.sh)")
        r = subprocess.run([ff, "-nostdin", "-loglevel", "error", "-i", src, "-ac", "1", "-ar", "16000",
                            os.path.join(sdir(sid), "mic.wav")], capture_output=True, text=True)
        if r.returncode:
            sys.exit(f"callrec: ffmpeg could not read {src}: {r.stderr.strip()[:200]}")
    run_process(sid)


def file_time(path):
    m = re.search(r"(20\d\d)-?(\d\d)-?(\d\d)[-_ T]?(\d\d)?:?(\d\d)?", os.path.basename(path))
    if m:
        y, mo, d, h, mi = (int(x) if x else 0 for x in m.groups())
        try:
            return datetime(y, mo, d, h, mi).timestamp()
        except ValueError:
            pass
    return os.path.getmtime(path)


def latest_audio(days=2):
    roots = [f"{core.HOME}/Downloads", f"{core.HOME}/Desktop", f"{core.HOME}/Library/Group Containers/group.com.apple.VoiceMemos.shared/Recordings"]
    files = []
    for r in roots:
        try:
            files += [os.path.join(r, f) for f in os.listdir(r) if os.path.splitext(f)[1].lower() in AUDIO_EXT]
        except OSError:
            pass
    files = [f for f in files if time.time() - os.path.getmtime(f) < days * 86400]
    return max(files, key=os.path.getmtime) if files else None


def status(as_json=False):
    s = state()
    r = s.get("recording")
    if as_json:
        print(json.dumps(dict(s, recording_alive=bool(r and core.alive(r.get("pid"))))))
        return
    if r and core.alive(r.get("pid")):
        info = rec_info(r["id"])
        bars = lambda x: "▮" * min(10, int((x or 0) * 40)) or "·"
        m = meta(r["id"])
        print(f"RECORDING {r['id']}  {core.clock(time.time() - r['started'])}  {r.get('company') or '(not filed: personal unless you pick)'}"
              + (f"  segment {r['segment']}" if (r.get("segment") or 1) > 1 else ""))
        if (m.get("event") or {}).get("title"):
            print(f"  event:  {m['event']['title']}")
        print(f"  mic:    {info.get('mic', 'ffmpeg')}  level {bars(info.get('mic_peak'))}")
        print(f"  system: {info.get('sys', 'not recorded')}  level {bars(info.get('sys_peak'))}")
        if info.get("mute"):
            print(f"  call app mute: {info['mute']}")
        print("  stop: callrec stop   note: callrec note \"...\"")
    elif r:
        print(f"The recorder for {r['id']} stopped unexpectedly. The audio up to then is kept: run `callrec stop`.")
    else:
        print("Not recording.")
        rs = resumable()
        if rs:
            print(f"  `callrec resume` continues {rs['label']} (stopped {core.minutes(rs['gap_s'])} ago)")
    p = s.get("processing")
    if p and core.alive(p.get("pid")):
        print(f"Processing {p['id']}: {p.get('progress')}")
    if s.get("last"):
        print(f"Last call: {s['last'].get('label')}  (callrec open)")


def list_calls(n=20):
    ids = core.sessions()[-n:]
    if not ids:
        print(f"no calls yet in {core.audio_dir()}")
        return
    for sid in ids:
        m = meta(sid)
        where = f"{m.get('integration')}: {m['filed']}" if m.get("filed") else \
            m.get("status") if m.get("status") in ("recording", "processing", "failed") else \
            f"{m['integration']} (not filed yet)" if m.get("integration") and m.get("key") not in (None, "personal") else "personal"
        segs = len(core.segments(sid))
        print(f"{sid}  {core.minutes(m.get('duration')):>7}  {(m.get('label') or label_of(m))[:32]:32}  {where}"
              + (f"  ({segs} segments)" if segs > 1 else ""))


def selftest():
    """Record 5 s while `say` speaks through the speakers; check both tracks and the labelled transcript. Cleans up."""
    phrase = "The storage audit found twelve vacant units on Main Street."
    if core.recording():
        sys.exit("a call is being recorded; run the self-test later")
    if not helper_ok():
        sys.exit(f"{core.APP_NAME}.app not built: run native/build.sh")
    os.environ["CALLREC_KEEP_RAW_MIC"] = "1"   # the mic check uses the raw mic: echo cancellation removes the phrase
    sid = start("personal", quiet=True, watch_end=False)
    print("Recording 5 seconds and speaking a test phrase through the speakers...")
    time.sleep(1.0)
    subprocess.run(["say", phrase])
    time.sleep(1.0)
    info = rec_info(sid)
    keep = state().get("last_stop")
    stop_recorder()
    state(last_stop=keep)
    d = sdir(sid)
    res = {"ts": time.time(), "mic": info.get("mic"), "sys": info.get("sys"), "mic_permission": info.get("mic_permission"),
           "accessibility": info.get("accessibility", "unknown"),
           "mic_peak": round(tr.peak(os.path.join(d, "mic-raw.wav" if os.path.exists(os.path.join(d, "mic-raw.wav")) else "mic.wav")), 3),
           "sys_peak": round(tr.peak(os.path.join(d, "sys.wav")), 3), "mic_echo_cancel": info.get("mic_echo_cancel", "off")}
    if os.path.exists(os.path.join(d, "mic-raw.wav")):   # the speaker echo of the phrase: raw mic vs the recorded track
        raw, done = tr.rms(os.path.join(d, "mic-raw.wav")), tr.rms(os.path.join(d, "mic.wav"))
        res["mic_echo_db"] = round(20 * math.log10(done / raw), 1) if raw > 0 and done > 0 else None
    ok_sys = res["sys"] == "ok" and res["sys_peak"] > 0.01
    ok_mic = res["mic"] == "ok" and res["mic_peak"] > 0.0005
    try:
        os.environ["CALLREC_NO_SUMMARY"] = os.environ["CALLREC_NO_NOTIFY"] = os.environ["CALLREC_KEEP_WAV"] = "1"
        process(sid)
        text = open(os.path.join(d, "transcript.md")).read().split("## Transcript", 1)[1].strip()
    except Exception as e:
        text = f"(transcription failed: {e})"
    heard = tr.words(text)
    match = sum(b.size for b in difflib.SequenceMatcher(None, tr.words(phrase), heard, autojunk=False).get_matching_blocks()) / len(tr.words(phrase))
    res.update(system_audio=ok_sys, microphone=ok_mic, transcript_match=round(match, 2), labelled="**Them:**" in text)
    os.makedirs(core.CACHE, exist_ok=True)
    core.write_json(os.path.join(core.CACHE, "selftest.json"), res)
    shutil.rmtree(d, ignore_errors=True)
    if (state().get("last") or {}).get("id") == sid:
        state(last=None)
    refresh_library()
    print(f"  system audio: {'ok' if ok_sys else 'SILENT'} (peak {res['sys_peak']})")
    print(f"  microphone:   {'ok' if ok_mic else 'SILENT'} (peak {res['mic_peak']}, permission {res['mic_permission']})")
    print(f"  speaker echo in your track: cancellation {res['mic_echo_cancel']}"
          + (f", {res['mic_echo_db']} dB vs the raw mic" if res.get("mic_echo_db") is not None else ""))
    print(f"  transcript:   {text[:160]}")
    print(f"  accessibility (mute markers, participant names): {res['accessibility']}" + ("" if res["accessibility"] == "granted" else
          f" (optional: System Settings > Privacy & Security > Accessibility: allow {core.APP_NAME})"))
    if not ok_sys:
        print(f"  -> System Settings > Privacy & Security > Screen & System Audio Recording: allow {core.APP_NAME} under "
              "'System Audio Recording Only'. Also check the Mac's volume is up.")
    if not ok_mic:
        print(f"  -> System Settings > Privacy & Security > Microphone: allow {core.APP_NAME}")
    good = ok_sys and ok_mic and match >= 0.6 and res["labelled"]
    res["passed"] = bool(good)
    core.write_json(os.path.join(core.CACHE, "selftest.json"), res)
    print("SELFTEST " + ("PASSED" if good else "FAILED"))
    return good


AGENT = f"{core.HOME}/Library/LaunchAgents/{core.BUNDLE_ID}.plist"


def menubar(off=False):
    uid = os.getuid()
    subprocess.run(["launchctl", "bootout", f"gui/{uid}", AGENT], capture_output=True)
    if off:
        if os.path.exists(AGENT):
            os.remove(AGENT)
        print(f"{core.APP_NAME} stopped and removed from login")
        return
    if not helper_ok():
        sys.exit(f"{core.APP_NAME}.app not built: run native/build.sh")
    os.makedirs(os.path.dirname(AGENT), exist_ok=True)
    open(AGENT, "w").write(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>{core.BUNDLE_ID}</string>
  <key>ProgramArguments</key><array><string>{core.helper()}</string><string>menubar</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>LimitLoadToSessionType</key><string>Aqua</string>
  <key>ProcessType</key><string>Interactive</string>
</dict></plist>
""")
    r = subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", AGENT], capture_output=True, text=True)
    print(f"{core.APP_NAME} is running in the menu bar (starts at login; `callrec menubar --off` removes it)" if r.returncode == 0
          else f"could not start {core.APP_NAME}: {r.stderr.strip()}")


def init_config(model=None, name=None):
    c = core.read_json(core.cfg_path()) or {}
    c.update(repo=core.REPO, python=sys.executable)
    if model:
        c["model"] = model
    if name:
        c["name"] = name.split()[0]
    for k, v in core.DEFAULTS.items():
        c.setdefault(k, v)
    os.makedirs(os.path.dirname(core.cfg_path()), exist_ok=True)
    core.write_json(core.cfg_path(), c)
    print(f"config: {core.cfg_path()} (model {c['model']}, audio in {c['audio_dir']})")


# ---------------------------------------------------------------- migration from the fractional-ops layout
OLD_CFG = f"{core.HOME}/.config/fractional-ops/calls.json"
OLD_AUDIO = f"{core.HOME}/fractional-ops-calls"
OLD_MODELS = f"{core.HOME}/.cache/fractional-ops/models"


def migrate(old_cfg=OLD_CFG, old_audio=OLD_AUDIO, old_models=OLD_MODELS, new_audio=None, new_models=core.MODELS):
    """Move config, calls and models from the fractional-ops recorder; leave symlinks behind. Safe to re-run."""
    done = []
    new_audio = new_audio or os.path.expanduser(core.DEFAULTS["audio_dir"])
    old = core.read_json(old_cfg) or {}
    if old and not os.path.exists(core.cfg_path()):
        keep = {k: v for k, v in old.items() if k in ("detect", "summary", "model", "summary_model", "language", "auto_record", "ax_prompted")}
        keep["auto_stop"] = bool(old.get("auto_stop_seconds", 5))
        keep["audio_dir"] = "~/call-recorder"
        name = None
        repo = old.get("repo")
        if repo:
            people = core.read_json(os.path.join(repo, "hub", "people.json")) or {}
            secrets = os.path.join(repo, "secrets.env")
            who = next((l.split("=", 1)[1].strip().strip('"').lower() for l in (open(secrets) if os.path.exists(secrets) else [])
                        if l.startswith("HUB_PERSON=")), None)
            name = (people.get(who) or {}).get("name") if who else None
            if os.path.exists(os.path.join(repo, integrations.MANIFEST)):
                keep["projects"] = [repo]
        if name:
            keep["name"] = name.split()[0]
        os.makedirs(os.path.dirname(core.cfg_path()), exist_ok=True)
        core.write_json(core.cfg_path(), keep)
        open(old_cfg + ".moved", "w").write(f"The call recorder is now its own tool; its config is {core.cfg_path()}\n")
        done.append(f"config -> {core.cfg_path()}")
    for src, dst in ((old_audio, new_audio), (old_models, new_models)):
        if os.path.isdir(src) and not os.path.islink(src):
            rec = (core.read_json(os.path.join(src, "state.json")) or {}).get("recording") if src == old_audio else None
            if rec and core.alive(rec.get("pid")):
                print("callrec: a call is being recorded; migrate the recordings after it ends (re-run `callrec migrate`)")
                continue
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if not os.path.exists(dst):
                os.rename(src, dst)
            else:
                for name in os.listdir(src):
                    if name.endswith(".lock"):
                        os.remove(os.path.join(src, name))
                    elif not os.path.exists(os.path.join(dst, name)):
                        os.rename(os.path.join(src, name), os.path.join(dst, name))
                left = os.listdir(src)
                if left:
                    print(f"callrec: left in {src} (already in {dst}): {', '.join(left[:5])}")
                    continue
                os.rmdir(src)
            os.symlink(dst, src)
            done.append(f"{src} -> {dst} (symlink left behind)")
    # per-call meta: the fractional-ops hub filing becomes the fractional-ops integration's filing
    for sid in os.listdir(new_audio) if os.path.isdir(new_audio) else []:
        p = os.path.join(new_audio, sid, "meta.json")
        m = core.read_json(p)
        if isinstance(m, dict) and "hub" in m and "filed" not in m:
            m["filed"] = m.pop("hub")
            if m.get("key") and m["key"] != "personal":
                m.setdefault("integration", "fractional-ops")
            core.write_json(p, m)
    s = core.read_json(os.path.join(new_audio, "state.json"))
    if isinstance(s, dict) and "ending" in s:
        s.pop("ending")
        core.write_json(os.path.join(new_audio, "state.json"), s)
    if os.path.isdir(new_audio) and private_tree(new_audio):
        done.append(f"{new_audio}: folders 0700, files 0600")
    for line in done or ["nothing to migrate"]:
        print("migrate: " + line)
    return done


def private_tree(root):
    """chmod an existing call folder tree to 0700 folders / 0600 files (recordings made before the umask fix were
    0755/0644). Symlinks are not followed. -> number of entries changed."""
    n = 0
    for dp, dns, fns in os.walk(root):
        for p, d in [(dp, True)] + [(os.path.join(dp, f), False) for f in fns]:
            try:
                st = os.lstat(p)
                mode = 0o700 if d else st.st_mode & 0o700 or 0o600      # files: drop group/other bits only
                if not os.path.islink(p) and st.st_mode & 0o777 != mode:
                    os.chmod(p, mode)
                    n += 1
            except OSError:
                pass
    return n


# ---------------------------------------------------------------- main
def opt(a, name):
    if name in a:
        i = a.index(name)
        v = a[i + 1] if i + 1 < len(a) else None
        del a[i:i + 2]
        return v


def main(argv=None):
    os.umask(0o077)       # recordings, transcripts and logs under ~/call-recorder are private: 0700 folders, 0600 files
    a = list(sys.argv[1:] if argv is None else argv) or ["status"]
    cmd = a.pop(0)
    if cmd == "prep":      # live assist: cue cards and vocab terms (docs/LIVE_ASSIST.md)
        if a and a[0] == "ui":
            if "--no-browser" in a:
                from .assist import web
                try:
                    return web.serve_foreground(exit_on_stdin_close="--exit-on-stdin-close" in a)
                except (ValueError, OSError) as e:
                    print(f"callrec: prep: {e}", file=sys.stderr)
                    sys.exit(1)
            if "--exit-on-stdin-close" in a:
                sys.exit("callrec: prep ui: --exit-on-stdin-close requires --no-browser")
        from .assist import prep
        return prep.main(a)
    if cmd == "install-mic":  # push-to-ask virtual mic; needs sudo, so the user runs it (docs/LIVE_ASSIST.md)
        return subprocess.call(["bash", os.path.join(core.REPO, "native", "vmic", "install.sh"), *a])
    if cmd == "keys":      # decision-model API keys: keys set openrouter|typesafe|openai [KEY] | list
        from .assist import decide
        return decide.keys_main(a)
    if cmd in ("doctor", "models"):  # setup checklist (the menu bar app's Setup Checklist window reads --json)
        from . import doctor
        return doctor.main(a) if cmd == "doctor" else doctor.models_main(a)
    if cmd == "assist":    # live assist engine: run | on | off | status
        from .assist import engine
        return engine.main(a)
    flags = {x for x in a if x in ("--detach", "--quiet", "--json", "--off", "--no-browser", "--browser")}
    a = [x for x in a if x not in flags]
    target, app = opt(a, "--company") or opt(a, "--target"), opt(a, "--app")
    if cmd == "start":
        event_requested = "--event" in a
        event_id = opt(a, "--event")
        if event_requested and (not event_id or event_id.startswith("--")):
            sys.exit("usage: callrec start [target] [--event EVENT_ID]")
        start(target or (a[0] if a else None), app=app, quiet="--quiet" in flags, event_id=event_id)
    elif cmd == "stop":
        stop(target or (a[0] if a else None), detach="--detach" in flags)
    elif cmd == "resume":
        resume(a[0] if a else None, quiet="--quiet" in flags)
    elif cmd == "resumable":
        r = resumable(app)
        print(json.dumps(r) if "--json" in flags else (f"{r['id']}: {r['label']} ({r['why']})" if r else "nothing to resume"))
    elif cmd == "note":
        note(" ".join(a) or sys.exit("usage: callrec note \"text\""))
    elif cmd == "watch":
        watch(a[0] if a else sys.exit("usage: callrec watch <call id>"))
    elif cmd == "process":
        run_process(core.find(a[0] if a else None))
    elif cmd == "file":
        len(a) == 2 or sys.exit("usage: callrec file <call|latest> <target|personal>")
        file_cmd(a[0], a[1])
    elif cmd == "add":
        len(a) == 2 or sys.exit("usage: callrec add <target|personal> <file|latest>")
        add(a[0], a[1])
    elif cmd == "status":
        status("--json" in flags)
    elif cmd == "list":
        list_calls()
    elif cmd == "meetings":
        meetings_cmd(a, json_output="--json" in flags)
    elif cmd == "suggest":
        s = suggest(opt(a, "--call"))
        print(json.dumps(s) if "--json" in flags else "\n".join(f"{x['label']}  [{x['key']}]" for x in s))
    elif cmd == "event":
        ev = google.current_event() if google.connected() else None
        cands, pick = candidates(ev)
        out = {"google": google.connected(), "event": ev, "candidates": cands, "auto": pick}
        print(json.dumps(out, indent=1))
    elif cmd == "open":
        print(open_library(a[0] if a else None, open_browser="--no-browser" not in flags, force_browser="--browser" in flags), flush=True)
    elif cmd == "library":
        print(refresh_library())
    elif cmd == "selftest":
        sys.exit(0 if selftest() else 1)
    elif cmd == "menubar":
        menubar("--off" in flags)
    elif cmd == "config":
        init_config(opt(a, "--model"), opt(a, "--name"))
    elif cmd == "migrate":
        migrate()
    elif cmd == "projects":
        sub = a.pop(0) if a else "list"
        if sub == "init":
            projects_init(a)
        elif sub == "add":
            i = integrations.add_project(a[0] if a else ".")
            print(f"registered {i.name} ({i.path})")
        elif sub == "remove":
            print(f"removed {integrations.remove_project(a[0] if a else sys.exit('usage: callrec projects remove <name|path>'))}")
        elif sub == "list":
            ps = integrations.projects()
            if "--json" in flags:
                print(json.dumps([{"name": i.name, "path": i.path, "notes_dir": i.m.get("notes_dir"),
                                   "target": i.name if i.builtin else None} for i in ps]))
            else:
                print("\n".join(f"{i.name}  {i.path}" for i in ps) or "no projects registered (callrec projects init <path>)")
        else:
            sys.exit("usage: callrec projects init|add|remove|list [path]")
    elif cmd == "google":
        sub = a.pop(0) if a else "status"
        if sub == "connect":
            google.connect(opt(a, "--credentials") or (a[0] if a else None))
        elif sub == "disconnect":
            google.disconnect()
            print("Google disconnected (token removed)")
        else:
            print(json.dumps(google.status(), indent=1))
    else:
        sys.exit(__doc__)
