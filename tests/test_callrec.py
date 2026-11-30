#!/usr/bin/env python3
"""Tests for callrec. No microphone, no Whisper, no Claude, no Google: Whisper segments are pre-made as Whisper would
write them, Google is mocked in-process, and the project integration is a tiny fake repo with its own hook.

  python3 tests/test_callrec.py

Covers: the two-track merge (labels, echo removal, joining), mute markers, the neutral summary prompt, srt + WAV
repair, participant names from a fake Accessibility dump, integration registration / matching / resolving, the
calendar-based identification, processing + filing through the hook, personal calls staying local, imports, resume
(segments, gap marker, offsets, hook update instead of a duplicate, `resumable`), immediate auto-stop (1 s debounce,
no countdown state), the lean summary run with background context, and the call library. Touches only a temp folder."""
import json, math, os, shutil, struct, subprocess, sys, tempfile, time, wave

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = os.path.realpath(tempfile.mkdtemp(prefix="callrec-test-"))
CALLS = os.path.join(TMP, "calls")
CFG = os.path.join(TMP, "config.json")
PROJ = os.path.join(TMP, "proj")
os.environ.update(CALLREC_DIR=CALLS, CALLREC_CONFIG=CFG, CALLREC_NO_NOTIFY="1", CALLREC_KEEP_WAV="1",
                  CALLREC_NO_SUMMARY="1", CALLREC_NO_APP="1", CALLREC_APP=os.path.join(TMP, "none.app"))
json.dump({"audio_dir": CALLS, "assist_default": False}, open(CFG, "w"))
sys.path.insert(0, REPO)
from callrec import cli, core, google, integrations, participants  # noqa: E402
from callrec import transcript as tr  # noqa: E402

FAILS = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        FAILS.append(name)


def write_wav(path, secs=1.0, amp=0.3):
    with wave.open(path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        w.writeframes(b"".join(struct.pack("<h", int(amp * 32767 * math.sin(i / 8))) for i in range(int(16000 * secs))))


def whisper_json(path, segs):
    json.dump({"transcription": [{"offsets": {"from": int(s * 1000), "to": int(e * 1000)}, "text": " " + x} for s, e, x in segs]},
              open(path, "w"))


def run(*args, extra_env=None):
    env = dict(os.environ, PYTHONPATH=REPO, CALLREC_NO_GOOGLE="1", **(extra_env or {}))
    r = subprocess.run([sys.executable, "-m", "callrec", *args], cwd=TMP, env=env, capture_output=True, text=True)
    if r.returncode:
        print(r.stdout + r.stderr)
    return r


# ---- 1. merge: labels, echo removal, joining
mic = [(0.5, 2.8, "Hi, thanks for making time today."), (3.0, 4.0, "I run the outreach side."),
       (4.2, 8.1, "we manage 40 storage sites in ohio"), (12.1, 14.0, "can do that by friday"),
       (12.4, 13.6, "Perfect, thank you."), (20.0, 22.0, "")]
sys_ = [(4.0, 8.0, "We manage forty storage sites in Ohio."), (9.0, 11.0, "What would the audit cost?"),
        (12.0, 14.2, "Sure, we can do that by Friday.")]
lines = tr.merge(mic, sys_, me="Nate", them="Them")
check("merge interleaves both tracks by time", [(round(s, 1), w) for s, e, w, t in lines] == [(0.5, "Nate"), (4.0, "Them"), (12.0, "Them"), (12.4, "Nate")])
check("merge joins close same-speaker segments up to 2 sentences",
      "time today. I run the outreach" in lines[0][3] and lines[1][3] == "We manage forty storage sites in Ohio. What would the audit cost?")
check("merge drops mic echo of system audio", not any("40 storage" in t or t == "can do that by friday" for *_, t in lines))
check("merge keeps our words spoken over theirs", any(t == "Perfect, thank you." for *_, t in lines))
segs7 = [(1.63, 4.94, "synthetic test line"), (4.94, 7.52, "synthetic test line"),
         (7.52, 10.86, "synthetic test line"),
         (10.86, 13.0, "synthetic test line"), (13.0, 16.2, "synthetic test line"),
         (16.2, 22.76, "synthetic test line"), (22.76, 24.22, "I am now waiting.")]
l7 = tr.merge(segs7, [], me="Nate")
check("back-to-back segments become several lines, nothing lost",
      len(l7) == 3 and all(tr.sentences(t) <= 2 for *_, t in l7) and " ".join(t for *_, t in l7) == " ".join(x[2] for x in segs7))
mpath = os.path.join(TMP, "mute.json")
json.dump({"app": "Chrome", "spans": [{"start": 9.5, "end": 16.0}, {"start": 22.0, "end": None}]}, open(mpath, "w"))
spans = tr.load_mute(mpath)
check("mute.json loads as spans; an open span runs to the end", spans == [(9.5, 16.0), (22.0, float("inf"))])
check("no mute.json -> no spans (Accessibility denied: silent)", tr.load_mute(os.path.join(TMP, "nope.json")) == [])
lm = tr.merge(segs7, [(14.0, 15.0, "Them talking.")], me="Nate", muted=spans)
check("muted mic lines labelled, the other side never marked",
      [w for s, e, w, t in lm if t.startswith("I'm now speaking")] == ["Nate" + tr.MUTED]
      and [w for s, e, w, t in lm if t.startswith("Hello")] == ["Nate"] and all(not w.startswith("Them (") for s, e, w, t in lm))
check("muted line renders as **Nate** _(muted)_:", tr.line_md(11, "Nate" + tr.MUTED, "hi") == "[00:00:11] **Nate** _(muted)_: hi")
# synthetic test line
# (277.23 s; ptt.json held 282.6-289.2 s), so a plain overlap test missed it; the reaction after it is not to-assistant.
mic23 = [(263.23, 266.06, "synthetic test line"), (271.7, 274.27, "Hello."),
         (277.23, 285.02, "How should I explain our pricing?"), (288.12, 293.05, "Oh, that's cool."),
         (69.18, 103.96, "Hey, how's your week going?")]
l23 = tr.merge(mic23, [], me="Nate", muted=[(101.2, 269.1)], ptt=[(282.643, 289.175)])
who23 = {t: w for s, e, w, t in l23}
check("synthetic test line",
      who23["How should I explain our pricing?"] == "Nate" + tr.PTT and who23["Oh, that's cool."] == "Nate"
      and who23["Hello."] == "Nate")
check("speech start: a long segment starts where its words plausibly began, short ones unchanged",
      [round(s, 1) for s, e, w, t in l23 if t.startswith("How should")] == [281.3] and tr.speech_start(271.7, 274.27, "Hello.") == 271.7)
check("mute: Meet's span (101.2-269.1) marks lines inside it, not after the unmute",
      who23["synthetic test line"] == "Nate" + tr.MUTED
      and who23["Hey, how's your week going?"] == "Nate" + tr.MUTED)
check("to-assistant line renders and stays out of the summary text",
      tr.line_md(281.3, "Nate" + tr.PTT, "q") == "[00:04:41] **Nate** _(to assistant)_: q")
p0, p1 = tr.summary_prompt("Nate"), tr.summary_prompt("Nate", "Acme", "audit", muted=True, gaps=True)
check("summary prompt is meeting-neutral", not any(w in (p0 + p1 + tr.SUMMARY_SYSTEM).lower() for w in ("sales", "prospect", "objection", "team's"))
      and "### Summary" in p0 and "ction items" not in p0 and all(f"**{x}:**" in p0 for x in ("Who", "They need", "We said", "Concerns", "Next step"))
      and "never invent" in p0.lower())
pd = tr.summary_prompt("Nate", started=1792692000)   # Thu 2026-10-22 14:00 EDT
check("summary prompt: call date and a lookup calendar for relative dates only when the date is known",
      "Thursday 2026-10-22" in pd and "Fri Oct 23" in pd and "Thu Oct 22 (the call)" in pd and "calendar" not in p0)
check("unsupported figures: digits not in the transcript are caught, bracketed dates skipped",
      tr.unsupported_numbers("- **Numbers:** $900 a month; 7%; 1,140 units; due this Friday [Fri Oct 23]",
                             "Them: it was 900 a month and 7 percent, about 1140 units") == []
      and tr.unsupported_numbers("- **Numbers:** $950 a month; 12 sites", "Them: 900 a month") == ["12", "950"])
check("summary prompt: company/project/mute/gap notes only when relevant",
      "Acme" in p1 and "(muted)" in p1 and "reconnected" in p1 and "filed under" not in p0 and "(muted)" not in p0 and "reconnected" not in p0)
srt = "1\n00:00:01,000 --> 00:00:03,500\nHello, is this Acme?\n\n2\n00:01:02,250 --> 00:01:04,000\nYes,\nspeaking.\n"
check("srt parsed with times", tr.parse_srt(srt) == [(1.0, 3.5, "Hello, is this Acme?"), (62.25, 64.0, "Yes, speaking.")])
crash = os.path.join(TMP, "crash.wav")
write_wav(crash, 0.5)
with open(crash, "r+b") as f:
    f.seek(40); f.write((0).to_bytes(4, "little")); f.seek(4); f.write((36).to_bytes(4, "little"))
tr.fix_wav(crash)
check("crash-damaged WAV header repaired", abs(tr.wav_seconds(crash) - 0.5) < 0.01)

# ---- 2. participant names from a fake Accessibility dump (Meet people panel + tiles, Zoom list, UI noise)
AX = [
    {"text": "People", "t": 3, "role": "AXHeading", "ctx": "panel"},
    {"text": "Nate Goldberg (You)", "t": 3, "role": "AXStaticText", "ctx": "panel"},
    {"text": "Sarah Chen", "t": 4.5, "role": "AXStaticText", "ctx": "panel"},
    {"text": "Meeting host", "t": 4.5, "role": "AXStaticText", "ctx": "panel"},
    {"text": "Sarah", "t": 2.0, "role": "AXStaticText", "ctx": "tile"},
    {"text": "Raj Patel", "t": 61, "role": "AXStaticText", "ctx": "tile"},
    {"text": "Raj Patel", "t": 9, "role": "AXStaticText", "ctx": "tile"},
    {"text": "Turn off microphone", "t": 1, "role": "AXButton", "ctx": "panel"},
    {"text": "More options for Sarah Chen", "t": 5, "role": "AXButton", "ctx": "panel"},
    {"text": "Pin Raj Patel to your main screen", "t": 9, "role": "AXButton", "ctx": "tile"},
    {"text": "Contributors", "t": 4, "role": "AXStaticText", "ctx": "panel"},
    {"text": "In call 3", "t": 4, "role": "AXStaticText", "ctx": "panel"},
    {"text": "Maria Lopez (Host)", "t": 30, "role": "AXRow", "ctx": "panel"},
    {"text": "Nate", "t": 1, "role": "AXStaticText", "ctx": "tile"},
    {"text": "Joe Bloggs", "t": 1, "role": "AXStaticText", "ctx": "page"},          # page text: not a participant
    {"text": "Q3 Revenue 2026", "t": 3, "role": "AXStaticText", "ctx": "tile"},
    {"text": "Search for people", "t": 3, "role": "AXTextField", "ctx": "panel"},
    {"text": "Raise hand", "t": 3, "role": "AXButton", "ctx": "tile"},
]
names = participants.extract(AX, exclude=["Nate", "Nate Goldberg"])
check("AX dump -> names: panel + tile names kept, first-seen time is the earliest",
      [n["name"] for n in names] == ["Sarah Chen", "Raj Patel", "Maria Lopez"]
      and [n["first_seen"] for n in names] == [2.0, 9, 30])
check("AX dump: our own name, (You) entries, UI strings, page text and labels with numbers are dropped",
      not any(n["name"].lower().startswith(("nate", "people", "turn", "more", "contrib", "in call", "joe", "q3", "search", "raise"))
              for n in names))
check("AX dump: nothing readable -> no names (silent fallback)", participants.extract([], ["Nate"]) == []
      and participants.extract(None) == [] and participants.extract([{"bad": 1}, "x"]) == [])
check("also joined = seen but not invited (matched on first name / email local part)",
      participants.also_joined(names, [{"email": "sarah.chen@acme.com"}, {"name": "Maria Lopez", "email": "m@x.io"}]) == ["Raj Patel"])

# ---- 3. a project integration: a fake repo with .callrecorder.json and a hook
os.makedirs(PROJ)
open(os.path.join(PROJ, "hook.py"), "w").write(r'''
import json, os, sys
KNOWN = {"acme.com": "Acme Storage", "beta.io": "Beta Insurance", "acmetools.com": "Acme Tools"}
CONTACTS = {"raj patel": "beta.io"}
cmd = sys.argv[1]
p = json.load(sys.stdin)
def hit(k): return {"key": k, "label": KNOWN.get(k, k), "project": "audit" if k == "acme.com" else None}
if cmd == "lookup":
    out = []
    q = (p.get("query") or "").strip().lower()
    if q:
        if "@" in q or "." in q:
            out = [hit(q.split("@")[-1].replace("https://", "").replace("www.", "").split("/")[0])]
        else:
            out = [hit(k) for k, v in KNOWN.items() if q in v.lower()]
    for e in p.get("emails") or []:
        d = e.lower().split("@")[-1]
        if d in KNOWN and hit(d) not in out:
            out.append(hit(d))
    for n in p.get("names") or []:
        d = CONTACTS.get(n.lower())
        if d and hit(d) not in out:
            out.append(hit(d))
    print(json.dumps(out))
elif cmd == "suggest":
    print(json.dumps([{"key": "acme.com", "label": "Acme Storage"}, {"key": "beta.io", "label": "Beta Insurance"}]))
elif cmd == "context":
    print(f"{p['label']}: stage CALL_BOOKED, owner nate" if p.get("key") in KNOWN else "")
elif cmd == "file":
    transcript, meta_path = sys.argv[2], sys.argv[3]
    ref = p.get("ref") or f"records/{p['key']}-{p['id']}.md"
    os.makedirs("records", exist_ok=True)
    open(ref, "w").write(open(transcript).read())
    with open("filed.log", "a") as f:
        f.write(json.dumps({"op": "update" if p.get("ref") else "new", "ref": ref, "id": p["id"], "duration": p["duration"],
                            "names": [a["name"] for a in p.get("attendees") or [] if not a.get("email")], "me": p["me"],
                            "keys": sorted(p), "transcript": transcript, "meta_keys": sorted(json.load(open(meta_path)))}) + "\n")
    print(json.dumps({"ref": ref, "label": KNOWN.get(p["key"]), "project": "audit" if p["key"] == "acme.com" else None}))
elif cmd == "followup":
    os.makedirs("drafts", exist_ok=True)
    path = os.path.abspath(f"drafts/{p['key']}-{p['id']}.txt")
    open(path, "w").write(p["summary"])
    with open("followup.log", "a") as f:
        f.write(json.dumps({"keys": sorted(p), "argv": sys.argv[2:], "summary": p["summary"]}) + "\n")
    print(json.dumps({"draft": path, "to": "jo@acme.com"}))
''')
json.dump({"name": "demo", "match": {"domains": ["globex.com"], "title_keywords": ["demo sync"],
                                     "lookup": ["python3", "hook.py", "lookup"]},
           "file": ["python3", "hook.py", "file"], "context": ["python3", "hook.py", "context"],
           "suggest": ["python3", "hook.py", "suggest"]}, open(os.path.join(PROJ, ".callrecorder.json"), "w"))
json.dump({"name": "Nate", "audio_dir": CALLS, "assist_default": False,
           "auto_stop": True, "resume_window_min": 15}, open(CFG, "w"))
r = run("projects", "add", PROJ)
check("callrec projects add registers a repo with a .callrecorder.json", r.returncode == 0 and "registered demo" in r.stdout
      and core.cfg()["projects"] == [PROJ])
check("a path without a manifest is refused", run("projects", "add", TMP).returncode != 0)
check("projects list", "demo" in run("projects", "list").stdout)

ev = lambda *emails, title="Weekly", eid="ev1", meet="https://meet.google.com/abc-defg-hij": {
    "id": eid, "title": title, "start": 0, "end": 0, "meet": meet,
    "attendees": [{"email": "nate@me.com", "name": "Nate", "self": True}] + [{"email": e, "name": None} for e in emails]}
c1 = integrations.match(ev("jo@acme.com", "x@gmail.com"), my_emails=["nate@me.com"])
check("attendee email known to the project's lookup -> that company", [(c["integration"], c["key"], c["via"]) for c in c1] == [("demo", "acme.com", "lookup")]
      and integrations.decide(c1)["label"] == "Acme Storage")
c2 = integrations.match(ev("ceo@globex.com"))
check("attendee email domain listed in match.domains -> match", [(c["key"], c["via"]) for c in c2] == [("globex.com", "domain")])
c3 = integrations.match(ev("a@acme.com", "b@beta.io"))
check("two companies -> no automatic pick (the question lists them first)", len(c3) == 2 and integrations.decide(c3) is None
      and [s["key"] for s in integrations.suggestions(c3)[:2]] == ["demo:acme.com", "demo:beta.io"])
c4 = integrations.match(ev("someone@unknown.org", title="Demo Sync with team"))
check("title keyword -> project candidate without a company (asks)", [(c["key"], c["via"]) for c in c4] == [(None, "title")]
      and integrations.decide(c4) is None)
check("nothing matches -> no candidates (personal)", integrations.match(ev("someone@unknown.org")) == [] and integrations.match(None) == [])
check("names seen in the call window feed the lookup (impromptu call, no event)",
      [c["key"] for c in integrations.match(None, names=["Raj Patel"])] == ["beta.io"])
check("our own address never matches", integrations.match(ev("nate@acme.com"), my_emails=["nate@acme.com"]) == [])
check("resolve: personal / project:key / free text / domain",
      integrations.resolve("personal") == (None, "personal", None)
      and integrations.resolve("demo:acme.com") == ("demo", "acme.com", "Acme Storage")
      and integrations.resolve("beta insurance") == ("demo", "beta.io", "Beta Insurance")
      and integrations.resolve("Owner@NewCo.io")[1] == "newco.io")
try:
    integrations.resolve("acme")
    amb = ""
except ValueError as e:
    amb = str(e)
check("resolve: ambiguous name lists the options", "demo:acme.com" in amb and "demo:acmetools.com" in amb)
check("suggest with no call: the project's recent list", [s["key"] for s in cli.suggest()] == ["demo:acme.com", "demo:beta.io"])


# ---- 4. calendar-based identification (Google mocked)
def fake_google(event, emails_for=None):
    google.connected = lambda: True
    google.current_event = lambda now=None, app=None: event
    google.emails_for_names = lambda names, **k: emails_for or {}
    google.recent_threads = lambda emails, **k: "Recent email threads with the attendees:\n- Audit quote: numbers attached" if emails else ""


def new_call(sid, app="Chrome", started=1792700000.0, **m):
    d = core.sdir(sid)
    os.makedirs(d, exist_ok=True)
    return core.meta(sid, started=started, app=app, source="recorded", status="recording",
                     segments=[{"n": 1, "started": started}], **m)


fake_google(ev("jo@acme.com"))
new_call("2026-10-22-100000")
m = cli.identify("2026-10-22-100000")
check("call start: the calendar event gives title, attendees and Meet link", m["event"]["title"] == "Weekly" and m["event"]["meet"])
check("call start: attendee matched to the project -> filed target set, no question",
      (m["integration"], m["key"], m["label"], m.get("project")) == ("demo", "acme.com", "Acme Storage", "audit"))
fake_google(ev("a@acme.com", "b@beta.io"))
new_call("2026-10-22-110000")
m = cli.identify("2026-10-22-110000")
check("ambiguous: no target, candidates kept for the question (offered first)", not m.get("key") and len(m["candidates"]) == 2
      and [s["key"] for s in cli.suggest("2026-10-22-110000")][:2] == ["demo:acme.com", "demo:beta.io"])
fake_google(None, emails_for={"Raj Patel": "raj@beta.io"})
new_call("2026-10-22-120000")
m = cli.identify("2026-10-22-120000", names=["Raj Patel"])
check("impromptu call: a name-only match (Gmail guess / known contact name) is a suggestion, never auto-filed",
      not m.get("key") and not m.get("event") and [(c["key"], c["via"]) for c in m["candidates"]] == [("beta.io", "name")]
      and cli.suggest("2026-10-22-120000")[0]["key"] == "demo:beta.io")
fake_google({"id": "e9", "title": "Chat", "attendees": [{"email": "raj.patel@gmail.com", "name": "Raj Patel"}]})
new_call("2026-10-22-121000")
m = cli.identify("2026-10-22-121000")
check("calendar attendee whose display NAME matches a contact but email does not: suggestion only",
      not m.get("key") and [(c["key"], c["via"]) for c in m["candidates"]] == [("beta.io", "name")])
fake_google({"id": "e10", "title": "Chat", "attendees": [{"email": "pal@gmail.com"}, {"email": "x@globex.com"}]})
new_call("2026-10-22-122000")
m = cli.identify("2026-10-22-122000")
check("exact attendee email domain (non-free-mail) still auto-files; free-mail never matches on its domain",
      m.get("key") == "globex.com" and [c["via"] for c in m["candidates"]] == ["domain"])
check("free-mail attendee alone: no domain match", integrations.match(ev("pal@gmail.com")) == []
      and cli.candidates(ev("pal@gmail.com")) == ([], None))
google.connected = lambda: False
new_call("2026-10-22-130000")
m = cli.identify("2026-10-22-130000")
check("Google not connected: no event, no candidates, nothing breaks", not m.get("event") and m["candidates"] == [] and not m.get("key"))


# ---- 5. processing + filing through the hook, headers, personal, imports
def fake_call(sid, mic_segs, sys_segs, n=1, secs=30, notes=(), **m):
    d = core.sdir(sid)
    os.makedirs(d, exist_ok=True)
    for t, segs in (("mic", mic_segs), ("sys", sys_segs)):
        write_wav(core.seg_file(sid, t + ".wav", n), secs, amp=0.3 if segs else 0)
        if segs:
            whisper_json(core.seg_file(sid, t + ".json", n), segs)
    if n == 1:
        base = {"id": sid, "started": 1792700000, "source": "recorded", "status": "stopped", "app": "Zoom",
                "segments": [{"n": 1, "started": 1792700000, "stopped": 1792700000 + secs, "seconds": secs}]}
        base.update(m)
        json.dump(base, open(os.path.join(d, "meta.json"), "w"))
    with open(os.path.join(d, "notes.jsonl"), "a") as f:
        f.writelines(json.dumps({"t": t, "text": x}) + "\n" for t, x in notes)
    return d


sid = "2026-10-22-143000"
d = fake_call(sid, mic, sys_, notes=[(65, "wants a quote by Friday")],
              event=ev("jo@acme.com", title="Acme audit kickoff"), integration="demo", key="acme.com", label="Acme Storage")
json.dump({"app": "Zoom", "candidates": AX}, open(os.path.join(d, "participants.json"), "w"))
r = run("process", sid)
log = [json.loads(l) for l in open(os.path.join(PROJ, "filed.log"))] if os.path.exists(os.path.join(PROJ, "filed.log")) else []
check("processed call filed through the project's hook (transcript path + meta + payload)",
      r.returncode == 0 and len(log) == 1 and log[0]["op"] == "new" and log[0]["duration"] == 30 and log[0]["me"] == "Nate")
mt = core.meta(sid)
check("meta records the filing ref; label/project from the hook", mt["filed"] == log[0]["ref"] and mt.get("project") == "audit")
t = open(os.path.join(d, "transcript.md")).read()
check("record header: company, project, event, invited attendees, also joined, participants",
      all(x in t for x in ("- company: Acme Storage (acme.com)", "- project: audit", "- integration: demo",
                           "- event: Acme audit kickoff", "- attendees: jo@acme.com", "- also joined: Sarah Chen, Raj Patel, Maria Lopez",
                           "- participants: Nate (mic); Them (call audio, via Zoom)", "[00:01:05] wants a quote",
                           "**Nate:** Hi, thanks", "**Them:** We manage forty")))
pj = json.load(open(os.path.join(d, "participants.json")))
check("participants.json gets the cleaned names with first-seen times", [n["name"] for n in pj["names"]] == ["Sarah Chen", "Raj Patel", "Maria Lopez"]
      and pj["names"][1]["first_seen"] == 9)
check("payload carries the names seen (as attendees without email)", log[0]["names"] == ["Sarah Chen", "Raj Patel", "Maria Lopez"])
check("file hook gets only the whitelisted payload and a whitelisted meta file, never meta.json",
      set(log[0]["keys"]) <= set(cli.HUB_KEYS) | {"transcript"} and set(log[0]["meta_keys"]) <= set(cli.HUB_KEYS)
      and not {"event", "app", "candidates", "names", "segments"} & set(log[0]["keys"] + log[0]["meta_keys"])
      and log[0]["transcript"].endswith("hub.md"))
check("the hook's record has the summary + transcript", "**Them:** We manage forty" in open(os.path.join(PROJ, mt["filed"])).read())

d2 = fake_call("2026-10-22-160000", [(1, 3, "Hey mum, call you back later.")], [])
run("process", "2026-10-22-160000")
check("no match: personal, transcript kept locally, hook never called",
      "Hey mum" in open(os.path.join(d2, "transcript.md")).read() and len(open(os.path.join(PROJ, "filed.log")).readlines()) == 1
      and "- integration: none (personal)" in open(os.path.join(d2, "transcript.md")).read())
check("silent call audio: mic lines still labelled with our name", "**Nate:** Hey mum" in open(os.path.join(d2, "transcript.md")).read())
r = run("file", "2026-10-22-160000", "demo:beta.io")
check("file later: a processed personal call is filed on request", r.returncode == 0 and "filed to demo" in r.stdout
      and core.meta("2026-10-22-160000").get("filed"))
open(os.path.join(TMP, "call-2026-10-13-2030.srt"), "w").write(srt)
r = run("add", "beta insurance", os.path.join(TMP, "call-2026-10-13-2030.srt"))
imp = [x for x in os.listdir(core.audio_dir()) if x.startswith("2026-10-13-2030")]
check(".srt import: dated from the file name, timestamps kept, filed",
      imp and "[00:01:02] **Speaker:** Yes, speaking." in open(os.path.join(core.audio_dir(), imp[0], "transcript.md")).read()
      and core.meta(imp[0]).get("filed"))
check("list shows where each call went", "demo: records/" in run("list").stdout and "personal" not in "")

# ---- 5b. privacy: what reaches the hub, the summary input, file permissions
sid = "2026-10-22-171500"
d = fake_call(sid, [(1, 3, "Hi there, thanks for joining."), (10, 12, "Psst, don't go below eight k."),
                    (20, 22, "How should I price this?")], [(5, 8, "We want an audit of the sites.")],
              notes=[(30, "private typed note")], integration="demo", key="acme.com", label="Acme Storage")
json.dump({"spans": [{"start": 9.5, "end": 13}]}, open(core.seg_file(sid, "mute.json", 1), "w"))
json.dump([{"start": 19.5, "end": 23}], open(core.seg_file(sid, "ptt.json", 1), "w"))
open(os.path.join(d, "assist.jsonl"), "w").write(json.dumps({"call_t": 21, "kind": "answer", "title": "Pricing", "text": "Floor 8k"}) + "\n"
                                                 + json.dumps({"call_t": 6, "kind": "card", "title": "Audit price", "text": "12k list"}) + "\n")
json.dump({"pid": 1, "segment": 1, "gaps": [{"track": "sys", "start": 14.0, "end": 17.2, "seconds": 3.2, "attempts": 2}]},
          open(os.path.join(d, "recorder.json"), "w"))
seen_by_summary = []
real_summarize = tr.summarize
tr.summarize = lambda sid_, plain, *a, **k: seen_by_summary.append(plain) or "### Summary\n- They want an audit."
try:
    cli.process(sid)
finally:
    tr.summarize = real_summarize
local = open(os.path.join(d, "transcript.md")).read()
hub = open(os.path.join(PROJ, core.meta(sid)["filed"])).read()
check("local transcript keeps muted, to-assistant, assist and notes",
      all(x in local for x in ("_(muted)_: Psst", "_(to assistant)_: How should", "Assist · answer: Pricing", "12k list", "private typed note")))
check("hub copy: summary + what was said, no muted / to-assistant lines, no assist items, no notes, no local path",
      all(x in hub for x in ("They want an audit.", "**Them:** We want an audit", "**Nate:** Hi there"))
      and not any(x in hub for x in ("Psst", "price this", "Assist", "Floor 8k", "12k list", "private typed note", "- audio:")))
check("audio gap from recorder.json shows inline, locally and in the hub copy",
      "[00:00:14] _(audio gap 3 s: Them)_" in local and "[00:00:14] _(audio gap 3 s: Them)_" in hub)
check("audio gap lines: open/unrecovered gap and junk entries",
      [t for *_, t in tr.audio_gap_lines([{"track": "mic", "start": 40, "end": None, "unrecovered": True}, {"bad": 1},
                                          {"track": "sys", "start": 1, "end": 91}], me="Nate")]
      == ["(audio gap: Nate audio lost from here)", "(audio gap 2 min: Them)"])
check("summary input excludes muted and to-assistant lines",
      len(seen_by_summary) == 1 and "audit" in seen_by_summary[0] and "Psst" not in seen_by_summary[0]
      and "price this" not in seen_by_summary[0])
hm = json.load(open(os.path.join(d, "hub_meta.json")))
check("hub_meta.json: whitelisted keys only", set(hm) <= set(cli.HUB_KEYS) and hm["key"] == "acme.com" and hm["recorded_by"] == "Nate")
check("hub_copy on rendered markdown", tr.hub_copy("a\n\n[00:00:01] **N** _(muted)_: x\n\n> [00:00:02] Assist · card: y\n\nb") == "a\n\nb")

# push-to-ask pressed in the middle of a long whisper segment (e2e run4): split at the span edge
l4 = tr.merge([(100.0, 110.0, "so the sites are mostly in ohio and the rest are near "
                              "the lake okay what do they usually pay for this")], [], me="Nate", ptt=[(106.0, 113.0)])
check("ptt edge inside a 10 s segment: the part after the press is (to assistant)",
      [w for s_, e_, w, t_ in l4] == ["Nate", "Nate" + tr.PTT] and l4[1][3].endswith("pay for this") and l4[1][0] == 106.0
      and " ".join(t_ for *_, t_ in l4).startswith("so the sites"))
l5 = tr.merge([(100.0, 110.0, "one two three four", [(100, 101, "one"), (101, 102, "two"), (107, 108, "three"), (108, 109, "four")])],
              [], me="Nate", muted=[(105.0, 120.0)])
# synthetic test line
rs = tr.resegment([(14.5, 32.0, "Hi. synthetic test line synthetic test line", None),
                   (32.0, 34.0, "cost us? synthetic test line", None)])
check("resegment: sentences across whisper pieces", [t for s_, e_, t, w_ in rs] ==
      ["Hi.", "synthetic test line", "synthetic test line", "synthetic test line"])
long_ = " ".join(["word"] * 30) + ", " + " ".join(["more"] * 30) + "."
check("resegment: a 60-word sentence splits at its comma", [len(t.split()) for *_, t, w_ in tr.resegment([(0, 30, long_)])] == [30, 30])
check("resegment: a new capitalised whisper segment starts a sentence; 'I' does not",
      len(tr.resegment([(0, 2, "so we tried", None), (2.1, 3, "Then it worked.", None)])) == 2
      and len(tr.resegment([(0, 2, "so then", None), (2.1, 3, "I tried it.", None)])) == 1)
# -ojf tokens with --vad are on the trimmed clock: words are shifted to end with the segment
jp = os.path.join(TMP, "w.json")
json.dump({"transcription": [{"offsets": {"from": 190210, "to": 192340}, "text": " How should I ask?", "tokens": [
    {"text": "[_BEG_]", "offsets": {"from": 0, "to": 0}}, {"text": " How", "offsets": {"from": 38800, "to": 38900}},
    {"text": " should", "offsets": {"from": 38900, "to": 39000}}, {"text": " I", "offsets": {"from": 39000, "to": 39100}},
    {"text": " ask", "offsets": {"from": 39100, "to": 39300}}, {"text": "?", "offsets": {"from": 39300, "to": 39340}}]}]}, open(jp, "w"))
ws = tr.load_segs(jp)[0][3]
check("load_segs: token words on the recording clock", [w_ for *_, w_ in ws] == ["How", "should", "I", "ask?"]
      and abs(ws[-1][1] - 192.34) < 0.01 and ws[0][0] >= 190.21)
st_ = {}
le = tr.merge([(5.0, 7.0, "We manage forty storage sites."), (20.0, 21.0, "Okay."), (30.0, 32.0, "what would it cost"),
               (40.0, 42.0, "Sounds good, thank you so much.")],
              [(5.1, 7.1, "We manage forty storage sites."), (20.0, 21.0, "Okay."), (30.0, 32.0, "What would it cost?"),
               (40.0, 42.0, "Sounds good to me.")], me="Nate", ptt=[(29.5, 33.0)], stats=st_)
check("echo: near-exact mirror dropped; one word, push-to-ask and a looser match kept; counted",
      [(w, t_) for s_, e_, w, t_ in le if w.startswith("Nate")] == [("Nate", "Okay."), ("Nate" + tr.PTT, "what would it cost"),
                                                                    ("Nate", "Sounds good, thank you so much.")]
      and st_["echo_dropped"] == 1 and st_["mic_lines"] == 4)
check("split uses word timestamps when present", [(w, t_) for s_, e_, w, t_ in l5] == [("Nate", "one two"), ("Nate" + tr.MUTED, "three four")])

# permissions: new call folders 0700 / files 0600; migrate tightens old ones
open(os.path.join(TMP, "perm.txt"), "w").write("Just a note.")
r = run("add", "personal", os.path.join(TMP, "perm.txt"))
pd = core.sdir(sorted(core.sessions(), key=lambda x: os.path.getmtime(core.sdir(x)))[-1])
check("new call folder 0700 and its files 0600",
      r.returncode == 0 and os.stat(pd).st_mode & 0o777 == 0o700
      and all(os.stat(os.path.join(pd, f)).st_mode & 0o777 == 0o600 for f in os.listdir(pd)))
old = os.path.join(TMP, "oldtree", "2026-01-01-100000")
os.makedirs(old)
open(os.path.join(old, "mic.wav"), "w").write("x")
os.chmod(old, 0o755); os.chmod(os.path.dirname(old), 0o755); os.chmod(os.path.join(old, "mic.wav"), 0o644)
cli.private_tree(os.path.dirname(old))
check("migrate's private_tree: existing folders 0700, files 0600",
      os.stat(old).st_mode & 0o777 == 0o700 and os.stat(os.path.dirname(old)).st_mode & 0o777 == 0o700
      and os.stat(os.path.join(old, "mic.wav")).st_mode & 0o777 == 0o600)

# ---- 6. resume: segments, gap marker, offsets, update instead of duplicate
fake_procs = []


def fake_launch(dd, segment=1):
    p = subprocess.Popen(["sleep", "60"])
    fake_procs.append(p)
    json.dump({"pid": p.pid, "mic": "ok", "sys": "ok", "segment": segment}, open(os.path.join(dd, "recorder.json"), "w"))
    return p.pid, "ffmpeg (mic only)"     # not "app": no watcher process is spawned in the test


cli.launch = fake_launch
google.connected = lambda: False
sid = "2026-10-22-170000"
T0 = 1792800000.0
d = fake_call(sid, [(1, 3, "Before the drop, can you hear me?")], [(4, 6, "Yes, loud and clear.")], secs=60,
              integration="demo", key="acme.com", label="Acme Storage", app="Chrome", event=ev("jo@acme.com"),
              segments=[{"n": 1, "started": T0, "stopped": T0 + 60, "seconds": 60}], started=T0)
core.meta(sid, started=T0)
run("process", sid)
first_ref = core.meta(sid)["filed"]
core.state(last_stop={"id": sid, "ts": time.time() - 120, "label": "Acme Storage", "app": "Chrome"})
check("resumable: same app within the window -> offer Resume", cli.resumable("Chrome", event=None)["id"] == sid
      and cli.resumable("Chrome", event=None)["why"] == "app")
check("resumable: same calendar event -> resume, even from another app", cli.resumable("Zoom", event=ev(eid="ev1"))["why"] == "event")
check("resumable: same Meet link, different event id", cli.resumable("Chrome", event=ev(eid="other"))["why"] == "meet")
check("resumable: a different event -> new recording", cli.resumable("Chrome", event=ev(eid="x", meet="https://meet.google.com/zzz")) == {})
check("resumable: different app, no event -> new recording", cli.resumable("Zoom", event=None) == {})
core.state(last_stop={"id": sid, "ts": time.time() - 16 * 60, "label": "Acme Storage", "app": "Chrome"})
check("resumable: after 15 min -> new recording", cli.resumable("Chrome", event=None) == {})
core.state(last_stop={"id": sid, "ts": time.time() - 120, "label": "Acme Storage", "app": "Chrome"})
cli.resume(sid, quiet=True)
st = core.state()
segs = core.segments(sid)
check("resume: segment 2 recording into the same call folder, timer keeps the call's start",
      st["recording"]["id"] == sid and st["recording"]["segment"] == 2 and st["recording"]["started"] == T0
      and [s["n"] for s in segs] == [1, 2] and core.meta(sid)["status"] == "recording" and core.meta(sid)["refile"])
# pretend segment 2 started 3 min after the call started (2 min after the drop) and lasted 30 s
segs[1]["started"] = T0 + 180
core.meta(sid, segments=segs)
write_wav(core.seg_file(sid, "mic.wav", 2), 30)
write_wav(core.seg_file(sid, "sys.wav", 2), 30)
whisper_json(core.seg_file(sid, "mic.json", 2), [(1, 2, "Sorry, my wifi dropped.")])
whisper_json(core.seg_file(sid, "sys.json", 2), [(3, 5, "No problem, where were we?")])
json.dump({"spans": [{"start": 10, "end": 20}]}, open(core.seg_file(sid, "mute.json", 2), "w"))
core.state(recording=dict(st["recording"], pid=fake_procs[-1].pid))
stopped = cli.stop_recorder(sid)
check("stop after resume: segment 2 closed with its length; Resume Last Call window reset",
      stopped == sid and core.segments(sid)[1].get("stopped") and core.segments(sid)[1]["seconds"] == 30
      and core.state()["last_stop"]["id"] == sid)
run("process", sid)
t = open(os.path.join(d, "transcript.md")).read()
log = [json.loads(l) for l in open(os.path.join(PROJ, "filed.log"))]
check("one transcript with a gap marker between the segments", t.count("## Transcript") == 1 and "_— reconnected after 2 min —_" in t
      and t.index("Before the drop") < t.index("reconnected") < t.index("wifi dropped"))
check("segment 2 lines sit at their real offset on the call's clock", "[00:03:01] **Nate:** Sorry, my wifi dropped." in t
      and "[00:03:03] **Them:** No problem" in t and "[00:00:01] **Nate:** Before the drop" in t)
check("duration counts the recorded audio of both segments", core.meta(sid)["duration"] == 90)
check("the project record is updated, not duplicated", log[-1]["op"] == "update" and log[-1]["ref"] == first_ref
      and core.meta(sid)["filed"] == first_ref and not core.meta(sid)["refile"]
      and sum(1 for x in log if x["id"] == sid) == 2)
check("resume refused while recording", subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, %r); from callrec import cli, core; core.state(recording={'id': 'x', 'pid': %d, 'started': 0}); cli.resume()" % (REPO, os.getpid())],
                                                       capture_output=True, text=True, env=dict(os.environ)).returncode != 0)
core.state(recording=None)
for p in fake_procs:
    p.kill()
    p.wait(timeout=5)

# ---- 7. immediate auto-stop: ~1 s debounce, no countdown state
chrome = [{"bundle": "com.google.Chrome.helper", "pid": 501, "app": "Chrome"}]
zoom = [{"bundle": "us.zoom.xos", "pid": 502, "app": "Zoom"}]
other = [{"bundle": "com.seewillow.WillowMac", "pid": 503, "app": None}]
us = [{"bundle": "com.fractional-ops.callrecorder", "pid": 504, "app": "Chrome"}]


def feed(end, seq):
    for t, u in seq:
        if end.update(u, t):
            return t
    return None


tl = lambda *parts: [(round(a + i * 0.25, 2), u) for a, b, u in parts for i in range(int((b - a) / 0.25))]
check("auto-stop: default debounce is 1 s", cli.CallEnd().after == 1.0 == core.AUTO_STOP_DEBOUNCE)
check("auto-stop: stops 1 s after the call app releases the mic", feed(cli.CallEnd(), tl((0, 30, chrome), (30, 40, other))) == 31.0)
check("auto-stop: a device-switch blip (< 1 s) doesn't end it", feed(cli.CallEnd(), tl((0, 30, chrome), (30, 30.75, []), (30.75, 60, chrome))) is None)
check("auto-stop: triggered by Zoom, ends when Zoom stops even if Chrome still has the mic",
      feed(cli.CallEnd("Zoom"), tl((0, 30, zoom + chrome), (30, 40, chrome))) == 31.0)
check("auto-stop: our own recorder holding the mic doesn't count", feed(cli.CallEnd(), tl((0, 30, chrome + us), (30, 40, us))) == 31.0)
check("auto-stop: never armed when no call app was seen", feed(cli.CallEnd(), tl((0, 300, other))) is None)
check("auto-stop: unknown readings never stop it", feed(cli.CallEnd(), tl((0, 30, chrome), (30, 300, None))) is None)
check("no keep command and no countdown any more", not hasattr(cli, "keep") and "ending" not in json.dumps(core.DEFAULTS))

sid = "2026-10-23-120000"
new_call(sid, app="Chrome", started=time.time())
fake_rec = subprocess.Popen(["sleep", "60"])
core.state(recording={"id": sid, "pid": fake_rec.pid, "started": time.time(), "company": "", "segment": 1}, ended=None)
json.dump({"inputs": chrome, "updated": time.time()}, open(os.path.join(core.sdir(sid), "recorder.json"), "w"))
check("recorder.json inputs are the process-state source", cli.input_users(sid) == chrome)
json.dump({"inputs": chrome, "updated": time.time() - 60}, open(os.path.join(core.sdir(sid), "recorder.json"), "w"))
check("stale recorder.json -> unknown", cli.input_users(sid) is None)
clock_ = [0.0]
script = dict(tl((0, 10, chrome), (10, 200, [])))
states, spawned, wlog, notes_ = [], [], [], []
cli.spawn_process = spawned.append
real_notify = core.notify
core.notify = lambda title, text: notes_.append(title)


def src(s):
    states.append(core.state())
    return script.get(round(clock_[0] * 4) / 4, [])


ok = cli.watch(sid, source=src, log=wlog.append, now=lambda: clock_[0], sleep=lambda x: clock_.__setitem__(0, clock_[0] + x))
fake_rec.wait(5)
st = core.state()
check("watcher stops the recording ~1 s after the release (no 5 s wait)", ok and 10.9 <= clock_[0] <= 11.3 and fake_rec.returncode is not None
      and st.get("recording") is None)
check("then: notification 'Call ended. Recording stopped.', processing, state.ended for the company step",
      notes_ == ["Call ended. Recording stopped."] and spawned == [sid] and st["ended"]["id"] == sid and st["ended"]["company"] == ""
      and core.meta(sid)["ended_by"] == "auto" and st["last_stop"]["id"] == sid)
check("no countdown state is ever written", not any("ending" in s and s["ending"] for s in states) and "ending" not in st)
check("watcher logs armed / released / fired", any("armed" in l for l in wlog) and any("released" in l for l in wlog)
      and any("fired" in l for l in wlog))
check("a manual stop after the auto-stop doesn't stop it twice", cli.stop_recorder() is None and spawned == [sid])
sid2 = "2026-10-23-130000"
new_call(sid2, app="Chrome", started=time.time())
fake_rec2 = subprocess.Popen(["sleep", "60"])
core.state(recording={"id": sid2, "pid": fake_rec2.pid, "started": time.time(), "segment": 1})
core.set_cfg(auto_stop=False)
check("auto_stop off: the watcher exits without stopping", cli.watch(sid2, source=lambda s: [], log=wlog.append, sleep=lambda x: None) is False
      and fake_rec2.poll() is None)
core.set_cfg(auto_stop=True)
fake_rec2.kill()
fake_rec2.wait(timeout=5)
core.state(recording=None)
writes = []
real_wj = core.write_json
core.write_json = lambda path, obj: (writes.append(json.loads(json.dumps(obj))) if path.endswith("state.json") else None, real_wj(path, obj))
core.state(recording={"id": sid2, "pid": 0, "started": 0}, ended=None)
writes.clear()
core.take_recording(sid2, ended={"id": sid2, "ts": 1, "company": ""}, last_stop={"id": sid2, "ts": 1})
core.write_json = real_wj
check("auto-stop clears recording and sets ended + last_stop in ONE write", len(writes) == 1 and writes[0]["recording"] is None
      and writes[0]["ended"]["id"] == sid2 and writes[0]["last_stop"]["id"] == sid2)
core.notify = real_notify

# ---- 8. summary: lean claude run, JSON result, usage saved, background context; failure still saves the transcript
fake = os.path.join(TMP, "bin")
os.makedirs(fake)
open(os.path.join(fake, "claude"), "w").write(f"""#!/bin/sh
printf '%s\\n' "$@" > {TMP}/claude-args
cat > {TMP}/claude-stdin
[ -f {TMP}/claude-fail ] && exit 1
echo '{{"type":"result","is_error":false,"result":"Sure.\\\\n### Summary\\\\n- They tested the recorder.\\\\n\\\\n### Action items\\\\n- None stated.","total_cost_usd":0.0123,"usage":{{"input_tokens":900,"output_tokens":80,"cache_creation_input_tokens":0,"cache_read_input_tokens":0}},"modelUsage":{{"claude-sonnet-x":{{}}}}}}'
""")
os.chmod(os.path.join(fake, "claude"), 0o755)
senv = {"PATH": fake + os.pathsep + os.environ["PATH"], "CALLREC_NO_SUMMARY": ""}
man = json.load(open(os.path.join(PROJ, ".callrecorder.json")))
json.dump(dict(man, followup=["python3", "hook.py", "followup"]), open(os.path.join(PROJ, ".callrecorder.json"), "w"))
d4 = fake_call("2026-10-23-090000", [(1, 3, "Testing the summary.")], [], integration="demo", key="acme.com",
               label="Acme Storage", event=ev("jo@acme.com", title="Acme audit kickoff"))
run("process", "2026-10-23-090000", extra_env=senv)
args = open(os.path.join(TMP, "claude-args")).read().split("\n") if os.path.exists(os.path.join(TMP, "claude-args")) else []
use = json.load(open(os.path.join(d4, "summary_usage.json"))) if os.path.exists(os.path.join(d4, "summary_usage.json")) else {}
stdin = open(os.path.join(TMP, "claude-stdin")).read() if os.path.exists(os.path.join(TMP, "claude-stdin")) else ""
check("summary: pinned model, JSON output, no tools, no settings", all(x in " ".join(args) for x in ("--model sonnet", "--output-format json", "--setting-sources"))
      and "--tools" in args and args[args.index("--tools") + 1] == "")
check("summary: .result parsed into the transcript, usage logged", "They tested the recorder." in open(os.path.join(d4, "transcript.md")).read()
      and use.get("input_tokens") == 900 and use.get("total_cost_usd") == 0.0123 and use.get("model") == "claude-sonnet-x")
check("summary context: calendar event and the project's context command", "Calendar event: Acme audit kickoff" in stdin
      and "Acme Storage: stage CALL_BOOKED" in stdin and "Background" in stdin)
fl = [json.loads(l) for l in open(os.path.join(PROJ, "followup.log"))] if os.path.exists(os.path.join(PROJ, "followup.log")) else []
m4 = json.load(open(os.path.join(d4, "meta.json")))
check("followup: after filing, the project drafts from the summary (whitelisted payload + summary), recorded in meta",
      len(fl) == 1 and "They tested the recorder." in fl[0]["summary"] and "Action items" not in fl[0]["summary"]
      and set(fl[0]["keys"]) <= set(cli.HUB_KEYS) | {"summary", "transcript"} and fl[0]["argv"][0].endswith("hub.md")
      and (m4.get("followup") or {}).get("draft", "").endswith(".txt") and (m4.get("followup") or {}).get("to") == "jo@acme.com")
run("process", "2026-10-23-090000", extra_env=senv)
check("followup: re-processing does not draft a second time",
      len(open(os.path.join(PROJ, "followup.log")).read().splitlines()) == 1)
r = run("followup", "2026-10-23-090000")
check("callrec followup: drafts again on request and says it is not sent", r.returncode == 0 and "(not sent)" in r.stdout
      and len(open(os.path.join(PROJ, "followup.log")).read().splitlines()) == 2)
fake_google(ev("jo@acme.com"))
bg = cli.background("x", {"event": ev("jo@acme.com", title="T"), "integration": "demo", "key": "acme.com", "label": "Acme Storage"})
check("summary context: Gmail threads with the attendees when Google is connected", "Audit quote: numbers attached" in bg)
google.connected = lambda: False
check("summary context: nothing known -> no background block", cli.background("x", {}) == "")
open(os.path.join(TMP, "claude-fail"), "w").close()
d5 = fake_call("2026-10-23-091000", [(1, 3, "Second test.")], [])
run("process", "2026-10-23-091000", extra_env=senv)
t5 = open(os.path.join(d5, "transcript.md")).read() if os.path.exists(os.path.join(d5, "transcript.md")) else ""
check("summary failure: transcript still saved, no summary", "Second test." in t5 and "_No summary" in t5)

# ---- 9. the call library and state.last
idx = os.path.join(CALLS, "index.html")
html = open(idx).read() if os.path.exists(idx) else ""
check("library rebuilt after processing: calls listed, gap line shown", all(x in html for x in ("2026-10-22-143000", "2026-10-22-170000"))
      and "reconnected after 2 min" in html)
last = core.state().get("last") or {}
check("state.last points at the latest processed call", last.get("id") == "2026-10-23-091000")

# ---- 10. migration from the fractional-ops layout (temp copies)
old = os.path.join(TMP, "old")
os.makedirs(os.path.join(old, "calls", "2026-10-01-100000"))
os.makedirs(os.path.join(old, "models"))
open(os.path.join(old, "models", "ggml-x.bin"), "w").write("m")
json.dump({"id": "2026-10-01-100000", "key": "acme.com", "hub": "calls/nate/x.md"}, open(os.path.join(old, "calls", "2026-10-01-100000", "meta.json"), "w"))
json.dump({"ending": {"id": "z"}, "recording": None}, open(os.path.join(old, "calls", "state.json"), "w"))
json.dump({"auto_stop_seconds": 5, "model": "small.en", "detect": 1}, open(os.path.join(old, "calls.json"), "w"))
os.environ["CALLREC_CONFIG"] = os.path.join(TMP, "new-config.json")
cli.migrate(old_cfg=os.path.join(old, "calls.json"), old_audio=os.path.join(old, "calls"), old_models=os.path.join(old, "models"),
            new_audio=os.path.join(TMP, "new-calls"), new_models=os.path.join(TMP, "new-models"))
nm = json.load(open(os.path.join(TMP, "new-calls", "2026-10-01-100000", "meta.json")))
check("migrate: calls + models moved, symlinks left behind", os.path.islink(os.path.join(old, "calls")) and os.path.islink(os.path.join(old, "models"))
      and os.path.exists(os.path.join(TMP, "new-models", "ggml-x.bin")))
check("migrate: hub filing becomes the fractional-ops integration's filing", nm.get("filed") == "calls/nate/x.md"
      and nm.get("integration") == "fractional-ops" and "hub" not in nm)
check("migrate: config carried over (auto_stop bool, model), countdown state dropped",
      core.cfg().get("auto_stop") is True and core.cfg()["model"] == "small.en"
      and "ending" not in json.load(open(os.path.join(TMP, "new-calls", "state.json"))))
check("migrate: re-running is a no-op", cli.migrate(old_cfg=os.path.join(old, "calls.json"), old_audio=os.path.join(old, "calls"),
                                                    old_models=os.path.join(old, "models"), new_audio=os.path.join(TMP, "new-calls"),
                                                    new_models=os.path.join(TMP, "new-models")) == [])

# mic echo cancellation: recorder flags from the config, and the RMS helper the self-test and e2e use
check("echo cancel: on by default", cli.recorder_opts({}) == ["--echo-cancel", "1"] and core.DEFAULTS["mic_echo_cancel"] is True)
check("echo cancel: off, raw copy and tap exclusions pass through",
      cli.recorder_opts({"mic_echo_cancel": False, "mic_keep_raw": True, "tap_exclude_pids": [123, "x", "45"]})
      == ["--echo-cancel", "0", "--keep-raw-mic", "--tap-exclude-pid", "123", "--tap-exclude-pid", "45"])
_w = os.path.join(TMP, "rms.wav")
with wave.open(_w, "wb") as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
    w.writeframes(struct.pack("<16000h", *([0] * 16000)) + struct.pack("<16000h", *([16384, -16384] * 8000)))
check("rms: silent second, then a half-scale square wave", tr.rms(_w, 0, 1) == 0 and abs(tr.rms(_w, 1, 2) - 0.5) < 1e-6
      and abs(tr.rms(_w) - 0.5 ** 1.5) < 1e-6 and tr.rms(os.path.join(TMP, "missing.wav")) == 0)

shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{'ALL PASSED' if not FAILS else str(len(FAILS)) + ' FAILED'}")
sys.exit(1 if FAILS else 0)
