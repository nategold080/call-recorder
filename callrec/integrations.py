"""Project integrations: a repo that wants calls filed to it ships a .callrecorder.json and is registered with
`callrec projects add <path>`. See README.md ("Integrations") for the manifest and the command contracts.

A call is matched to an integration from the calendar event (attendee email domains, title keywords) and the names
seen in the call window, through the integration's own lookup command. A call matching nothing stays personal."""
import json, os, subprocess, sys

from . import core

MANIFEST = ".callrecorder.json"
FREE_MAIL = {"gmail.com", "googlemail.com", "yahoo.com", "hotmail.com", "outlook.com", "aol.com", "icloud.com",
             "me.com", "live.com", "msn.com", "comcast.net", "att.net", "proton.me", "protonmail.com"}


class Integration:
    def __init__(self, path, manifest):
        self.path = path
        self.m = manifest
        self.name = manifest.get("name") or os.path.basename(path.rstrip("/"))
        self.match = manifest.get("match") or {}

    def __repr__(self):
        return f"Integration({self.name!r})"

    def run(self, which, payload, args=(), timeout=15):
        """Run one of the manifest's commands in the project dir; JSON payload on stdin. -> (code, stdout, stderr)."""
        cmd = self.m.get(which) if which in ("file", "context", "suggest", "prep", "followup") else self.match.get(which)
        if not cmd:
            return None, "", ""
        cmd = [cmd] if isinstance(cmd, str) else list(cmd)
        if cmd and cmd[0] in ("python3", "python"):
            cmd[0] = sys.executable if os.path.basename(sys.executable).startswith("python") else cmd[0]
        try:
            r = subprocess.run(cmd + list(args), cwd=self.path, input=json.dumps(payload), capture_output=True,
                               text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as e:
            return 1, "", str(e)
        return r.returncode, r.stdout, r.stderr

    def json_list(self, which, payload, timeout=15):
        code, out, err = self.run(which, payload, timeout=timeout)
        if code:
            if err.strip():
                print(f"callrec: {self.name} {which}: {err.strip()[:200]}", file=sys.stderr)
            return []
        try:
            v = json.loads(out or "[]")
        except ValueError:
            return []
        return [x for x in v if isinstance(x, dict) and x.get("key")] if isinstance(v, list) else []

    def lookup(self, emails=(), names=(), title=None, query=None):
        return self.json_list("lookup", {"emails": list(emails), "names": list(names), "title": title, "query": query})

    def suggest(self):
        return self.json_list("suggest", {})

    def context(self, payload):
        code, out, _ = self.run("context", payload)
        return (out or "").strip()[:2000] if code == 0 else ""

    def file(self, transcript, meta_path, payload):
        """-> {"ref", "label", "project"}; raises RuntimeError with the hook's message if it fails."""
        if not self.m.get("file"):
            raise RuntimeError(f"{self.name} has no file command")
        code, out, err = self.run("file", payload, args=(transcript, meta_path), timeout=120)
        if code:
            raise RuntimeError((err or out).strip()[-400:] or f"{self.name} file hook exit {code}")
        try:
            res = json.loads(out.strip().splitlines()[-1])
        except (ValueError, IndexError):
            res = {"ref": out.strip()}
        if not isinstance(res, dict) or not res.get("ref"):
            raise RuntimeError(f"{self.name} file hook returned no ref: {out.strip()[:200]}")
        return res


    def followup(self, hub_md, meta_path, payload):
        """Ask the project to draft a follow-up email from the call's summary. The hook writes a draft where the project
        keeps its drafts and never sends anything. -> {"draft", ...} or None when the project has no followup command;
        raises RuntimeError with the hook's message if it fails."""
        if not self.m.get("followup"):
            return None
        code, out, err = self.run("followup", payload, args=(hub_md, meta_path), timeout=300)
        if code:
            raise RuntimeError((err or out).strip()[-400:] or f"{self.name} followup hook exit {code}")
        try:
            res = json.loads(out.strip().splitlines()[-1])
        except (ValueError, IndexError):
            res = {"draft": out.strip()}
        if not isinstance(res, dict) or not res.get("draft"):
            raise RuntimeError(f"{self.name} followup hook returned no draft: {out.strip()[:200]}")
        return res

# ---------------------------------------------------------------- registry
def load(path):
    p = os.path.join(os.path.expanduser(path), MANIFEST)
    m = core.read_json(p)
    return Integration(os.path.abspath(os.path.expanduser(path)), m) if isinstance(m, dict) else None


def projects():
    out = []
    for p in core.cfg().get("projects") or []:
        i = load(p)
        if i:
            out.append(i)
    return out


def by_name(name):
    for i in projects():
        if i.name == name:
            return i
    return None


def add_project(path):
    path = os.path.abspath(os.path.expanduser(path))
    i = load(path)
    if not i:
        sys.exit(f"callrec: no {MANIFEST} in {path}")
    ps = [p for p in core.cfg().get("projects") or [] if os.path.abspath(os.path.expanduser(p)) != path]
    others = [x for x in (load(p) for p in ps) if x and x.name == i.name]
    if others:
        sys.exit(f"callrec: a project named {i.name!r} is already registered ({others[0].path})")
    core.set_cfg(projects=ps + [path])
    return i


def remove_project(ref):
    ps = core.cfg().get("projects") or []
    keep = [p for p in ps if os.path.abspath(os.path.expanduser(p)) != os.path.abspath(os.path.expanduser(ref))
            and (load(p) or Integration(p, {})).name != ref]
    core.set_cfg(projects=keep)
    return len(ps) - len(keep)


# ---------------------------------------------------------------- matching
def domain(email):
    return (email or "").strip().lower().rsplit("@", 1)[-1].strip(">")


def match(event=None, names=(), extra_emails=(), my_emails=()):
    """Candidates for a call, best first: [{"integration","key","label","project","via"}].

    via: "domain" (an attendee's email domain is in the manifest's match.domains), "lookup" (the integration knows
    an attendee email or a name seen in the call), "title" (a title keyword; no company key on its own)."""
    mine = {e.lower() for e in my_emails}
    att = [a for a in (event or {}).get("attendees") or [] if not a.get("self") and (a.get("email") or "").lower() not in mine]
    emails = [a["email"] for a in att if a.get("email")] + [e for e in extra_emails if e and e.lower() not in mine]
    names = [n for n in names if n] + [a["name"] for a in att if a.get("name")]
    title = (event or {}).get("title") or ""
    out, seen = [], set()

    def add(i, key, label, via, project=None):
        k = (i.name, key)
        if k in seen:
            return
        seen.add(k)
        out.append({"integration": i.name, "key": key, "label": label or key, "project": project, "via": via})

    for i in projects():
        doms = {d.lower().lstrip("@") for d in i.match.get("domains") or []}
        for e in emails:
            d = domain(e)
            if d in doms and d not in FREE_MAIL:
                add(i, d, d, "domain")
        if (emails or names) and i.match.get("lookup"):
            for c in i.lookup(emails=emails, names=list(dict.fromkeys(names)), title=title or None):
                add(i, c["key"], c.get("label"), "lookup", c.get("project"))
        kws = [k.lower() for k in i.match.get("title_keywords") or []]
        if title and any(k and k in title.lower() for k in kws) and not any(c["integration"] == i.name for c in out):
            out.append({"integration": i.name, "key": None, "label": i.name, "project": None, "via": "title"})
    return out


def decide(cands):
    """The one candidate to file to without asking, or None: a single integration with a single company."""
    keyed = [c for c in cands if c.get("key")]
    if len(keyed) == 1:
        return keyed[0]
    if len({(c["integration"], c["key"]) for c in keyed}) == 1 and keyed:
        return keyed[0]
    return None


def resolve(text):
    """Free text from the picker or the CLI -> (integration name|None, key, label). personal -> (None, "personal", None).
    "<integration>:<key>" picks directly; anything else asks each integration's lookup."""
    t = (text or "").strip()
    if t.lower() in core.PERSONAL:
        return None, "personal", None
    ps = projects()
    if ":" in t and not t.lower().startswith(("http:", "https:")):
        name, _, key = t.partition(":")
        i = next((x for x in ps if x.name == name), None)
        if i:
            hits = i.lookup(query=key)
            hit = next((h for h in hits if h["key"] == key), hits[0] if len(hits) == 1 else None)
            return i.name, key, (hit or {}).get("label") or key
    if not ps:
        raise ValueError("no project integrations registered (`callrec projects add <path>`); use personal")
    hits = [(i, h) for i in ps for h in i.lookup(query=t)]
    if len(hits) == 1:
        i, h = hits[0]
        return i.name, h["key"], h.get("label") or h["key"]
    if hits:
        raise ValueError(f"{t!r} matches several: " + ", ".join(f"{i.name}:{h['key']}" for i, h in hits[:6]))
    raise ValueError(f"no project knows {t!r}: give a website domain or an email address")


def suggestions(cands=()):
    """Picker entries: the call's matched candidates first, then each integration's recent list."""
    out, seen = [], set()
    for c in cands:
        if c.get("key"):
            k = f"{c['integration']}:{c['key']}"
            if k not in seen:
                seen.add(k)
                out.append({"key": k, "label": f"{c['label']} ({c['key']})" if c.get("label") and c["label"] != c["key"] else c["key"]})
    ps = projects()
    for i in ps:
        for s in i.suggest()[:8]:
            k = f"{i.name}:{s['key']}"
            if k not in seen:
                seen.add(k)
                lab = s.get("label") or s["key"]
                out.append({"key": k, "label": lab + ("" if len(ps) == 1 else f" · {i.name}")})
    return out
