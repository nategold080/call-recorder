"""Live-assist prep store: cards and terms by scope (project, company, call), import, definitions, integration pull,
and the whisper prompt. Contract: docs/LIVE_ASSIST.md ("Prep store"). Stdlib only."""
import csv, hashlib, json, math, os, re, shutil, subprocess, sys, time

from .. import core, integrations

SYSTEM = "You write short glossary definitions. Reply with one JSON object only."
CALL_RE = re.compile(r"\d{4}-\d\d-\d\d-\d{6}")


# ---------------------------------------------------------------- scopes
# A scope is a string: "project:<name>", "company:<integration>:<key>", "call:<id>" or "call:next".
def slug(s):
    return re.sub(r"[^a-z0-9._-]+", "-", str(s).strip().lower()).strip("-") or "x"


def root():
    return os.path.join(core.audio_dir(), "prep")


def default_project():
    p = core.cfg().get("assist_project")
    if p:
        return p
    ps = integrations.projects()
    return ps[0].name if len(ps) == 1 else "personal"


def norm_scope(scope=None):
    """None / bare words from the CLI -> canonical scope string."""
    if not scope:
        return "project:" + default_project()
    s = str(scope)
    if s.startswith(("project:", "company:", "call:")):
        return s
    if s == "next":
        return "call:next"
    if CALL_RE.match(s):
        return "call:" + s
    if ":" in s:
        return "company:" + s
    return "project:" + s


def path_for(scope):
    scope = norm_scope(scope)
    kind, _, rest = scope.partition(":")
    if kind == "project":
        return os.path.join(root(), "project", slug(rest) + ".json")
    if kind == "company":
        integ, _, key = rest.partition(":")
        return os.path.join(root(), "company", slug(integ), slug(key) + ".json")
    if rest == "next":
        return os.path.join(root(), "call", "next.json")
    return os.path.join(core.sdir(rest), "prep.json")


def item_id(kind, scope, q):
    h = hashlib.sha1((kind + scope + q.lower()).encode()).hexdigest()[:8]
    return ("c_" if kind == "card" else "t_") + h


def _load(scope):
    v = core.read_json(path_for(scope), [])
    return [x for x in v if isinstance(x, dict) and x.get("q")] if isinstance(v, list) else []


def _save(scope, its):
    p = path_for(scope)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    core.write_json(p, its)


def items(scope=None):
    return _load(norm_scope(scope))


def all_scopes():
    """Every scope that has a file: project, company, next, and each call's prep.json."""
    out = []
    r = root()
    d = os.path.join(r, "project")
    for f in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        if f.endswith(".json"):
            out.append("project:" + f[:-5])
    d = os.path.join(r, "company")
    for integ in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        for f in sorted(os.listdir(os.path.join(d, integ))):
            if f.endswith(".json"):
                out.append(f"company:{integ}:{f[:-5]}")
    if os.path.exists(os.path.join(r, "call", "next.json")):
        out.append("call:next")
    for sid in core.sessions():
        if os.path.exists(os.path.join(core.sdir(sid), "prep.json")):
            out.append("call:" + sid)
    return out


def add(kind, q, a="", scope=None, source="prepared", aliases=None):
    """Add (or replace, by q) one item in a scope. -> the item."""
    if kind not in ("card", "term"):
        raise ValueError("kind must be card or term")
    q = (q or "").strip()
    if not q:
        raise ValueError("empty question/term")
    scope = norm_scope(scope)
    its = _load(scope)
    old = next((x for x in its if x.get("kind") == kind and x["q"].lower() == q.lower()), None)
    it = {"id": item_id(kind, scope, q), "kind": kind, "q": q, "a": (a or "").strip(), "source": source,
          "aliases": list(aliases or (old or {}).get("aliases") or []), "added": (old or {}).get("added") or time.time()}
    if old:
        its[its.index(old)] = it
    else:
        its.append(it)
    _save(scope, its)
    return it


def remove(id, scope=None):
    """Remove an item by id from one scope, or from every scope when none is given. -> number removed."""
    n = 0
    for sc in ([norm_scope(scope)] if scope else all_scopes()):
        its = _load(sc)
        keep = [x for x in its if x.get("id") != id]
        if len(keep) != len(its):
            _save(sc, keep)
            n += len(its) - len(keep)
    return n


def attach_next(sid):
    """Move call/next.json into the call's own prep.json (merging into any that exists). -> items attached."""
    src = path_for("call:next")
    its = _load("call:next")
    if not os.path.exists(src):
        return 0
    dst = path_for("call:" + sid)
    have = _load("call:" + sid)
    seen = {(x.get("kind"), x["q"].lower()) for x in have}
    have += [x for x in its if (x.get("kind"), x["q"].lower()) not in seen]
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    core.write_json(dst, have)
    os.remove(src)
    return len(its)


def scopes_for_call(sid):
    """[call, company, project] scopes, highest first."""
    m = core.meta(sid) if sid and os.path.isdir(core.sdir(sid)) else {}
    integ, key = m.get("integration"), m.get("key")
    out = [f"call:{sid}"] if sid else []
    if integ and key and key not in core.PERSONAL:
        out.append(f"company:{integ}:{key}")
    # Only the matched project's cards: a personal or not-yet-matched call never loads another project's prep.
    out.append("project:" + (integ if integ and key not in core.PERSONAL else "personal"))
    return out


def load_for_call(sid):
    seen, cards, terms = set(), [], []
    for sc in scopes_for_call(sid):
        for it in _load(sc):
            k = (it.get("kind"), it["q"].lower())
            if k in seen:
                continue
            seen.add(k)
            (cards if it.get("kind") == "card" else terms).append(it)
    return {"cards": cards, "terms": terms}


# ---------------------------------------------------------------- import
TERM_HEADINGS = re.compile(r"^(terms?|vocab(ulary)?|glossary)$", re.I)


def _import_md(text):
    """`## Question` + answer lines = a card. `- term: definition` lines = terms, either before the first heading or
    under a `## Terms` / `## Vocabulary` / `## Glossary` heading."""
    out, q, buf, terms = [], None, [], True

    def flush():
        if q is not None:
            out.append(("card", q, " ".join(" ".join(buf).split())))

    for line in text.splitlines():
        m = re.match(r"##\s+(.*\S)\s*$", line)
        if m:
            flush()
            terms = bool(TERM_HEADINGS.match(m.group(1).strip()))
            q, buf = (None if terms else m.group(1)), []
        elif not terms:
            buf.append(line.strip())
        else:
            t = re.match(r"\s*[-*]\s+(.*\S)\s*$", line)
            if t:
                term, _, d = t.group(1).partition(":")
                out.append(("term", term.strip(), d.strip()))
    flush()
    return out


def _import_csv(text):
    out = []
    for row in csv.DictReader(text.splitlines()):
        r = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
        kind = r.get("type", "").lower()
        if kind not in ("card", "term"):
            continue
        q = r.get("question") or r.get("term") or r.get("q")
        a = r.get("answer") or r.get("definition") or r.get("a") or ""
        if q:
            out.append((kind, q, a))
    return out


def import_file(path, scope=None, source="prepared"):
    """-> the items added. .md: `## Q` + body = card, `- term: definition` = term; .csv: type,question|term,answer|definition."""
    text = open(os.path.expanduser(path), encoding="utf-8-sig").read()
    ext = os.path.splitext(path)[1].lower()
    if ext not in (".md", ".csv"):
        raise ValueError("import takes a .md or .csv file")
    rows = _import_csv(text) if ext == ".csv" else _import_md(text)
    return [add(k, q, a, scope, source) for k, q, a in rows]


# ---------------------------------------------------------------- definitions
def _claude_runner(prompt, model):
    exe = shutil.which("claude")
    if not exe:
        return ""
    cmd = [exe, "-p", "--output-format", "json", "--model", model, "--tools", "", "--strict-mcp-config",
           "--disable-slash-commands", "--no-session-persistence", "--setting-sources", "", "--system-prompt", SYSTEM]
    try:
        r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=120)
        j = json.loads(r.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return ""
    return (j.get("result") or "") if isinstance(j, dict) and not r.returncode and not j.get("is_error") else ""


def define_missing(its, model="haiku", runner=None):
    """Fill empty term definitions (one sentence each) with one batched call. Mutates and returns `its`.
    runner(prompt, model) -> text containing a JSON object {term: definition}."""
    todo = [x for x in its if x.get("kind") == "term" and not (x.get("a") or "").strip()]
    if not todo:
        return its
    prompt = ("Define each term below in one plain sentence, as it would be used in a conversation. "
              "Reply with only a JSON object mapping each term exactly as written to its definition.\n\n"
              + "\n".join("- " + x["q"] for x in todo))
    text = (runner or _claude_runner)(prompt, model) or ""
    m = re.search(r"\{.*\}", text, re.S)
    try:
        defs = json.loads(m.group(0)) if m else {}
    except ValueError:
        defs = {}
    low = {str(k).lower(): v for k, v in defs.items()} if isinstance(defs, dict) else {}
    for x in todo:
        d = low.get(x["q"].lower())
        if isinstance(d, str) and d.strip():
            x["a"], x["source"] = d.strip(), "general knowledge"
    return its


def define_scope(scope=None, model="haiku", runner=None):
    sc = norm_scope(scope)
    its = define_missing(_load(sc), model, runner)
    _save(sc, its)
    return its


# ---------------------------------------------------------------- integration pull
def _payload(m, key):
    ev = m.get("event") or {}
    att = [a for a in ev.get("attendees") or [] if not a.get("self")]
    return {"key": key, "label": m.get("label") or key or "", "emails": [a["email"] for a in att if a.get("email")],
            "names": [a["name"] for a in att if a.get("name")], "title": ev.get("title")}


def pull(sid_or_target=None):
    """Run the `prep` command of the matching integration(s). A call id uses its meta.json integration/key; a target
    is `<integration>:<key>` (company scope) or `<integration>` (project scope); none = every integration with prep.
    -> {scope: items stored}."""
    t = sid_or_target
    sids = [s for s in core.sessions() if t and (s == t or s.startswith(t))]
    jobs = []   # (integration, key, payload)
    if sids:
        m = core.meta(sids[-1])
        i = integrations.by_name(m.get("integration") or "")
        if i:
            jobs.append((i, m.get("key") if m.get("key") not in core.PERSONAL else None, _payload(m, m.get("key"))))
    elif t:
        name, _, key = t.partition(":")
        i = integrations.by_name(name)
        if i:
            jobs.append((i, key or None, _payload({}, key or None)))
    else:
        jobs = [(i, None, _payload({}, None)) for i in integrations.projects()]
    done = {}
    for i, key, payload in jobs:
        cmd = i.match.get("prep") or i.m.get("prep")
        if not cmd:
            continue
        if not i.match.get("prep"):
            i.match = {**i.match, "prep": cmd}
        code, out, err = i.run("prep", payload, timeout=60)
        if code:
            print(f"callrec: {i.name} prep: {(err or out).strip()[:200]}", file=sys.stderr)
            continue
        try:
            res = json.loads(out or "{}")
        except ValueError:
            continue
        if not isinstance(res, dict):
            continue
        scope = f"company:{i.name}:{key}" if key else "project:" + i.name
        new = [("card", c["q"], c.get("a", "")) for c in res.get("cards") or [] if isinstance(c, dict) and c.get("q")]
        new += [("term", c["term"], c.get("definition", "")) for c in res.get("terms") or []
                if isinstance(c, dict) and c.get("term")]
        mine = [x for x in _load(scope) if x.get("source") != "our docs"]
        have = {(x["kind"], x["q"].lower()) for x in mine}
        stored = []
        for k, q, a in new:
            if (k, q.lower()) in have:
                continue
            have.add((k, q.lower()))
            stored.append({"id": item_id(k, scope, q), "kind": k, "q": q.strip(), "a": (a or "").strip(),
                           "source": "our docs", "aliases": [], "added": time.time()})
        _save(scope, mine + stored)
        done[scope] = stored
    return done


# ---------------------------------------------------------------- call context (live assist session preload)
NEUTRAL_CONTEXT = "A call; help the user answer the other party's questions about the conversation."
CONTEXT_CHARS = 5000        # ~1.4K tokens at 3.5 chars/token


def call_context(m, cards=(), terms=(), max_chars=CONTEXT_CHARS, integration=None):
    """What the meeting is about, for the answer and decision sessions. Priority: the calendar event (title,
    description), the matched integration's `context` command (project and contact background), the prep cards and
    terms; otherwise NEUTRAL_CONTEXT. -> str of at most `max_chars`."""
    m = m or {}
    parts = []
    ev = m.get("event") or {}
    if ev.get("title"):
        desc = (ev.get("description") or "").strip()
        parts.append(f"Meeting: {ev['title']}" + (f"\nDescription: {desc[:1200]}" if desc else ""))
    who = m.get("label") or (m.get("key") if m.get("key") not in core.PERSONAL else "")
    if who:
        parts.append(f"Other party: {who}")
    i = integration
    if i is None and m.get("integration"):
        try:
            i = integrations.by_name(m["integration"])
        except Exception:
            i = None
    if i:
        try:
            txt = (i.context(_payload(m, m.get("key") if m.get("key") not in core.PERSONAL else None)) or "").strip()
        except Exception:
            txt = ""
        if txt:
            parts.append(f"From the project integration (background and prepared answers):\n{txt[:1500]}")
    qa = [f"Q: {c.get('q')}\nA: {c.get('a')}" for c in cards if c.get("a")]
    if qa:
        parts.append("Prepared cards:\n" + "\n".join(qa))
    ts = [f"- {t.get('q')}: {t.get('a')}" if t.get("a") else f"- {t.get('q')}" for t in terms]
    if ts:
        parts.append("Terms:\n" + "\n".join(ts))
    if not [p for p in parts if not p.startswith("Other party")]:
        parts.insert(0, NEUTRAL_CONTEXT)
    out = "\n\n".join(parts)
    return out if len(out) <= max_chars else out[:max_chars - 1].rsplit("\n", 1)[0] + "\n…"


# ---------------------------------------------------------------- whisper
PROMPT_LEAD = "We talked about "


def _sentence(ks):
    if not ks:
        return ""
    return PROMPT_LEAD + (ks[0] if len(ks) == 1 else ", ".join(ks[:-1]) + " and " + ks[-1]) + "."


def whisper_prompt(terms, max_tokens=224):
    """'We talked about A, B and C.' with terms in priority order, stopping before the token budget.
    -> (prompt, overflow).
    Sentence framing provides context for uncommon terms without encouraging a glossary-style completion.
    Synthetic illustration: a 'quorum' entry should not overwrite 'The forum opens after lunch.' in unrelated speech.
    The prompt supplies vocabulary context; it is not text for the transcriber to repeat."""
    names = [(x.get("q") if isinstance(x, dict) else str(x)) for x in terms]
    kept = []
    for n, t in enumerate(names):
        if math.ceil(len(_sentence(kept + [t])) / 3.5) > max_tokens:
            return _sentence(kept), list(terms[n:])
        kept.append(t)
    return _sentence(kept), []


# ---------------------------------------------------------------- CLI
def _flag(args, name, n=1):
    """Pop `name` and its value from args. -> value or None."""
    if name in args:
        i = args.index(name)
        v = args[i + 1] if i + 1 < len(args) else None
        del args[i:i + 2]
        return v
    return None


def _scope_args(a):
    """Pop --project/--company/--call (and a trailing positional scope later) -> scope or None."""
    for flag, pre in (("--project", "project:"), ("--company", "company:"), ("--call", "call:")):
        v = _flag(a, flag)
        if v:
            return v if v.startswith(pre) else pre + v
    return None


def _show(it, scope=None):
    tag = f"[{scope}] " if scope else ""
    print(f"{it['id']}  {tag}{it['kind']:4}  {it['q']}" + (f"  ->  {it['a']}" if it.get("a") else "") + f"  ({it['source']})")


def main(argv):
    a = list(argv)
    if not a or a[0] in ("-h", "--help", "help"):
        print('usage: callrec prep add-card "Q" "A" [scope] | add-term "T" ["def"] [scope] | import FILE [scope] | '
              'list [scope] [--json] | rm ID | define [scope] | pull [target] | ui\n'
              "scope: --project N | --company I:K | --call ID|next (or a bare name / I:K / next / call id)\n"
              "       add and import fill term definitions unless --no-define is given")
        return 0
    cmd, a = a[0], a[1:]
    nodef = "--no-define" in a
    a = [x for x in a if x != "--no-define"]
    as_json = "--json" in a
    a = [x for x in a if x != "--json"]
    scope = _scope_args(a)
    try:
        if cmd in ("add-card", "add-term"):
            kind = cmd[4:]
            if not a:
                sys.exit(f"usage: callrec prep {cmd} <text> [answer]")
            q, rest = a[0], a[1:]
            # add-card takes Q A; add-term takes T [def]; a further word is a positional scope
            ans = rest[0] if rest else ""
            if len(rest) > 1 and not scope:
                scope = rest[1]
            it = add(kind, q, ans, scope)
            if kind == "term" and not nodef and not it["a"]:
                define_scope(scope)
                it = next(x for x in items(scope) if x["id"] == it["id"])
            _show(it)
        elif cmd == "import":
            if not a:
                sys.exit("usage: callrec prep import <file.md|file.csv> [scope]")
            scope = scope or (a[1] if len(a) > 1 else None)
            got = import_file(a[0], scope)
            if not nodef:
                define_scope(scope)
            print(f"imported {len(got)} items into {norm_scope(scope)}")
        elif cmd == "list":
            scope = scope or (a[0] if a else None)
            scs = [norm_scope(scope)] if scope else all_scopes()
            rows = [(sc, it) for sc in scs for it in _load(sc)]
            if as_json:
                print(json.dumps([{**it, "scope": sc} for sc, it in rows], indent=1))
            else:
                for sc, it in rows:
                    _show(it, sc)
                if not rows:
                    print("no prep items")
        elif cmd == "rm":
            if not a:
                sys.exit("usage: callrec prep rm <id>")
            n = remove(a[0])
            print(f"removed {n}" if n else f"no item {a[0]}")
            return 0 if n else 1
        elif cmd == "define":
            scope = scope or (a[0] if a else None)
            its = define_scope(scope)
            print(f"{sum(1 for x in its if x['kind'] == 'term' and x['a'])}/{sum(1 for x in its if x['kind'] == 'term')} terms defined")
        elif cmd == "pull":
            done = pull(a[0] if a else None)
            for sc, its in done.items():
                print(f"{sc}: {len(its)} items")
            if not done:
                print("nothing pulled (no matching integration with a prep command)")
        elif cmd == "ui":
            from . import web
            print(web.serve_and_open(detach=True))
        else:
            sys.exit(f"callrec prep: unknown command {cmd!r}")
    except (ValueError, OSError) as e:
        print(f"callrec: prep: {e}", file=sys.stderr)
        return 1
    return 0
