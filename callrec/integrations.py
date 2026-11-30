"""Project integrations: a repo that wants calls filed to it ships a .callrecorder.json and is registered with
`callrec projects add <path>`. See README.md ("Integrations") for the manifest and the command contracts.

A call is matched to an integration from the calendar event (attendee email domains, title keywords) and the names
seen in the call window, through the integration's own lookup command. A manifest with notes_dir and no file
command uses built-in Markdown notes instead; its one stable target key is the project name. A call matching
nothing stays personal."""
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

    @property
    def builtin(self):
        """Whether this project uses the local Markdown writer. File commands always take priority."""
        return "notes_dir" in self.m and not bool(self.m.get("file"))

    def _project_hit(self):
        return {"key": self.name, "label": self.name, "project": self.name}

    def run(self, which, payload, args=(), timeout=15):
        """Run one of the manifest's commands in the project dir; JSON payload on stdin. -> (code, stdout, stderr)."""
        cmd = self.m.get(which) if which in ("file", "context", "suggest", "prep") else self.match.get(which)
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
        if self.builtin:
            q = (query or "").strip().casefold()
            known = {e.strip().casefold() for e in self.match.get("emails") or []}
            doms = {d.strip().lower().lstrip("@") for d in self.match.get("domains") or []} - FREE_MAIL
            if ((q and (q == self.name.casefold() or q in known or domain(q) in doms))
                    or any(e.strip().casefold() in known or domain(e) in doms for e in emails)):
                return [self._project_hit()]
            return []
        return self.json_list("lookup", {"emails": list(emails), "names": list(names), "title": title, "query": query})

    def suggest(self):
        if self.builtin:
            return [self._project_hit()]
        return self.json_list("suggest", {})

    def context(self, payload):
        code, out, _ = self.run("context", payload)
        return (out or "").strip()[:2000] if code == 0 else ""

    def file(self, transcript, meta_path, payload):
        """-> {"ref", "label", "project"}; raises RuntimeError with the hook's message if it fails."""
        if self.builtin:
            from . import project_notes
            try:
                return project_notes.file_note(self.path, self.name, self.m["notes_dir"], transcript, payload)
            except (OSError, ValueError) as e:
                raise RuntimeError(f"{self.name} notes: {e}") from e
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


def init_project(path, name=None, notes_dir="calls", domains=(), title_keywords=(), emails=()):
    """Create and register a zero-code project. Its stable filing key is its manifest name."""
    from . import project_notes
    path = os.path.abspath(os.path.expanduser(os.fspath(path)))
    name = os.path.basename(path) if name is None else name
    if not isinstance(name, str) or not name.strip() or ":" in name:
        raise ValueError("project name must be nonempty and contain no colon")
    name = name.strip()
    if name.casefold() in core.PERSONAL:
        raise ValueError(f"project name {name!r} is reserved for personal calls")
    project_notes.notes_path(path, notes_dir)
    for existing in projects():
        if existing.name == name and existing.path != path:
            raise ValueError(f"a project named {name!r} is already registered ({existing.path})")
    manifest = {"name": name, "notes_dir": os.fspath(notes_dir)}
    matching = {k: list(v) for k, v in (("domains", domains), ("title_keywords", title_keywords), ("emails", emails)) if v}
    if matching:
        manifest["match"] = matching
    os.makedirs(path, exist_ok=True)
    target = os.path.join(path, MANIFEST)
    # Exclusive creation also refuses a broken symlink; no existing manifest is ever replaced.
    with open(target, "x", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)
        f.write("\n")
    return add_project(path)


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

    via: "domain" (an attendee's email domain is in match.domains), "lookup" (an exact built-in match.emails
    address, or the hook knows an attendee email/name), "title" (a title keyword; suggestion only)."""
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
        if i.builtin:
            doms = {d.strip().lower().lstrip("@") for d in i.match.get("domains") or []}
            exact = {e.strip().casefold() for e in i.match.get("emails") or []}
            if any(e.strip().casefold() in exact for e in emails):
                add(i, i.name, i.name, "lookup", i.name)
            if any(domain(e) in doms and domain(e) not in FREE_MAIL for e in emails):
                add(i, i.name, i.name, "domain", i.name)
            kws = [k.lower() for k in i.match.get("title_keywords") or []]
            if title and any(k and k in title.lower() for k in kws):
                add(i, i.name, i.name, "title", i.name)
            continue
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
    keyed = [c for c in cands if c.get("key") and c.get("via") != "title"]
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
    direct = next((i for i in ps if i.builtin and i.name == t), None)
    if direct:
        return direct.name, direct.name, direct.name
    if ":" in t and not t.lower().startswith(("http:", "https:")):
        name, _, key = t.partition(":")
        i = next((x for x in ps if x.name == name), None)
        if i:
            hits = i.lookup(query=key)
            if i.builtin:
                if hits:
                    return i.name, i.name, i.name
                raise ValueError(f"{i.name!r} is a project target; use its project name")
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
    ps = projects()
    builtin_names = {i.name for i in ps if i.builtin}
    for c in cands:
        if c.get("key"):
            k = c["integration"] if c["integration"] in builtin_names else f"{c['integration']}:{c['key']}"
            if k not in seen:
                seen.add(k)
                lab = c["integration"] if c["integration"] in builtin_names else \
                    f"{c['label']} ({c['key']})" if c.get("label") and c["label"] != c["key"] else c["key"]
                out.append({"key": k, "label": lab})
    for i in ps:
        for s in i.suggest()[:8]:
            k = i.name if i.builtin else f"{i.name}:{s['key']}"
            if k not in seen:
                seen.add(k)
                lab = s.get("label") or s["key"]
                out.append({"key": k, "label": lab + ("" if i.builtin or len(ps) == 1 else f" · {i.name}")})
    return out
