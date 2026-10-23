"""Participant names read from the call window (best effort).

The app's recorder walks the call app's Accessibility tree every few seconds and writes every short label it sees,
with where it saw it, to participants[.N].json as "candidates": [{text, t, role, ctx}], ctx being "panel" (inside
Meet's People panel / Zoom's participant list), "tile" (a name label on a video tile) or "page" (anything else).
This module turns that dump into names: it keeps panel and tile labels that look like a person's name, strips the
"(You)" / "(Host)" style decorations, and drops our own name and the app's UI strings. Nothing read = no names."""
import json, os, re

from . import core

# Labels the call apps put next to or instead of names. Compared lowercased, after stripping decorations.
UI = {
    "you", "me", "people", "participants", "in call", "in the call", "contributors", "meeting host", "host", "co-host",
    "presentation", "presenting", "chat", "activities", "meeting details", "more options", "more actions", "pin",
    "unpin", "mute", "unmute", "remove", "turn off microphone", "turn on microphone", "turn off camera",
    "turn on camera", "leave call", "end call", "raise hand", "lower hand", "captions", "reactions", "share screen",
    "present now", "everyone", "add people", "search for people", "waiting to join", "admit", "deny", "view all",
    "host controls", "meeting tools", "send a reaction", "backgrounds and effects", "settings", "close", "back",
    "mic", "camera", "video", "audio", "speaker", "speakers", "gallery view", "speaker view", "full screen", "minimize",
    "maximize", "zoom", "google meet", "meet", "invite", "security", "record", "recording", "apps", "whiteboard",
    "notes", "breakout rooms", "polls", "q&a", "waiting room", "join", "leave", "rename", "lobby", "others",
    "your microphone is off", "your camera is off", "you are presenting", "keep", "dismiss", "ok", "cancel", "help",
    "joined", "left", "muted", "unmuted", "you're muted", "contributor", "viewer", "viewers", "guest", "guests",
    "organizer", "external", "speaking", "now", "today", "new", "show", "hide", "copy link", "joining info",
}
DECOR = re.compile(r"\s*[\(\[](?:you|me|host|co-host|guest|presentation|presenting|organizer|organiser|external|"
                   r"meeting host|muted|speaking|pinned)[\)\]]\s*$", re.I)
SUFFIX = re.compile(r"\s*[,·-]?\s*(?:meeting host|host|co-host|organizer|organiser|is presenting|presentation|"
                    r"is speaking|\(you\))\s*$", re.I)
NAME = re.compile(r"^[A-ZÀ-ɏ][\wÀ-ɏ'’.\-]*(?: [A-Za-zÀ-ɏ][\wÀ-ɏ'’.\-]*){0,3}$")


def clean(text):
    t = " ".join(str(text or "").split())
    for _ in range(3):
        t2 = SUFFIX.sub("", DECOR.sub("", t)).strip(" ,·-")
        if t2 == t:
            break
        t = t2
    return t


def looks_like_name(t):
    if not t or len(t) > 40 or not NAME.match(t) or any(c.isdigit() for c in t):
        return False
    low = t.lower()
    if low in UI or any(low.startswith(u + " ") and low[len(u) + 1:] in ("on", "off") for u in UI):
        return False
    words = low.split()
    # verbs and UI vocabulary that turn a capitalised label into a control or a sentence, not a name
    if words[0] in {"turn", "show", "hide", "leave", "join", "open", "close", "add", "remove", "mute", "unmute", "pin",
                    "unpin", "send", "share", "present", "raise", "lower", "more", "view", "call", "your", "you", "the",
                    "a", "an", "this", "no", "search", "invite", "copy", "start", "stop", "end", "allow", "admit",
                    "use", "switch", "change", "edit", "select", "click", "press", "enable", "disable", "everyone"}:
        return False
    return not any(w in {"microphone", "camera", "meeting", "call", "screen", "settings", "options", "participants",
                         "people", "chat", "captions", "audio", "video", "button", "menu", "window", "tab", "link"}
                   for w in words)


def extract(candidates, exclude=()):
    """[{text, t, role, ctx}] -> [{"name", "first_seen"}], first seen first. `exclude`: our own name(s)."""
    mine = set()
    for e in exclude:
        e = (e or "").strip().lower()
        if e:
            mine.add(e)
            mine.add(e.split()[0])
    best = {}
    for c in candidates or []:
        if not isinstance(c, dict) or c.get("ctx") not in ("panel", "tile"):
            continue
        raw = " ".join(str(c.get("text") or "").split())
        if re.search(r"[\(\[]\s*(you|me)\s*[\)\]]|[,·-]\s*you$", raw, re.I):
            continue                     # Meet / Zoom mark our own tile and list entry "(You)" / "(me)"
        name = clean(raw)
        if not looks_like_name(name):
            continue
        low = name.lower()
        if low in mine or (len(low.split()) == 1 and low in {m.split()[0] for m in mine}):
            continue
        t = c.get("t") or 0
        k = low
        if k not in best or t < best[k]["first_seen"]:
            best[k] = {"name": name, "first_seen": t}
    # "Ann" and "Ann Lee" are the same person (tile shows the first name, the panel the full one): keep the longer.
    names = list(best.values())
    out = []
    for n in names:
        longer = [o for o in names if o is not n and o["name"].lower().startswith(n["name"].lower() + " ")]
        if len(longer) == 1:
            longer[0]["first_seen"] = min(longer[0]["first_seen"], n["first_seen"])
        elif not longer:
            out.append(n)
        # several longer names ("Ann Lee", "Ann Ray"): a bare "Ann" is ambiguous, drop it
    return sorted(out, key=lambda n: (n["first_seen"], n["name"]))


def collect(sid, exclude=()):
    """Names from every segment's participants[.N].json, offsets on the call's clock; written back as "names"."""
    segs = core.segments(sid)
    t0 = segs[0].get("started") or 0
    found = {}
    for s in segs:
        p = core.seg_file(sid, "participants.json", s["n"])
        j = core.read_json(p)
        if not isinstance(j, dict):
            continue
        off = (s.get("started") or t0) - t0
        names = extract(j.get("candidates"), exclude)
        j["names"] = names
        try:
            core.write_json(p, j)
        except OSError:
            pass
        for n in names:
            k = n["name"].lower()
            if k not in found:
                found[k] = {"name": n["name"], "first_seen": round(n["first_seen"] + off, 1)}
    return sorted(found.values(), key=lambda n: n["first_seen"])


def also_joined(names, attendees):
    """Names seen in the call window that aren't on the invite (matched loosely on first name or email local part)."""
    inv = set()
    for a in attendees or []:
        for s in (a.get("name") or "", (a.get("email") or "").split("@")[0]):
            s = re.sub(r"[._\-]+", " ", s).strip().lower()
            if s:
                inv.add(s)
                inv.add(s.split()[0])
    out = []
    for n in names:
        low = n["name"].lower()
        if low not in inv and low.split()[0] not in inv:
            out.append(n["name"])
    return out


if __name__ == "__main__":  # python -m callrec.participants <participants.json>: what would be kept
    import sys
    print(json.dumps(extract((core.read_json(sys.argv[1]) or {}).get("candidates"), [core.my_name()]), indent=1))
