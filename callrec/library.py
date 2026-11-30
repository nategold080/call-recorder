#!/usr/bin/env python3
"""Call library: builds one self-contained index.html to browse recorded calls.

    callrec library | callrec open [id|latest]     (or: python3 -m callrec.library [build|open [id|latest]])

Each call is a folder <audio_dir>/<id>/ with transcript.md (+ meta.json, mic.m4a, sys.m4a). Assist items appear inline in
the transcript ("> [00:01:05] Assist \u00b7 CARD: title \u2192 text"); old calls have a separate "## Assist" section, merged in.
audio_dir comes from ~/.config/call-recorder/config.json ("audio_dir") or ~/call-recorder.
"""
import json
import os
import re
import subprocess
import sys
from urllib.parse import quote

DEFAULT_DIR = os.path.expanduser("~/call-recorder")
CONFIG = os.environ.get("CALLREC_CONFIG") or os.path.expanduser("~/.config/call-recorder/config.json")
# "[00:00:07] **Nate:** text", or spoken while muted in the call app: "[00:00:11] **Nate** _(muted)_: text"
# or to the assistant (push-to-ask): "[00:00:11] **Nate** _(to assistant)_: text"
LINE = re.compile(r"^\[(\d+:\d{2}:\d{2}|\d+:\d{2})\]\s*\*\*(.+?)(?::\*\*|\*\*\s*_\((muted|to assistant)\)_:)\s*(.*)$")
# "- [01:05] CARD (prepared) title: text (first 0.4 s, done 1.2 s)"
ASSIST_MD = re.compile(r"^>\s*\[(\d+:\d{2}:\d{2}|\d+:\d{2})\]\s*Assist\s*\u00b7\s*(\w+):\s*(.*)$")
ASSIST = re.compile(r"^- \[(\d+:\d{2})\]\s+(TERM|CARD|ANSWER|FILLER)(?:\s+\(([^)]*)\))?\s*(.*)$")
LAT = re.compile(r"\s+\(((?:first|done) [\d.]+ s(?:, (?:first|done) [\d.]+ s)?)\)\s*$")


def audio_dir():
    try:
        d = json.load(open(CONFIG)).get("audio_dir")
        if d:
            return os.path.expanduser(d)
    except (OSError, ValueError, AttributeError):
        pass
    return DEFAULT_DIR


def _sections(md):
    head, cur, secs = {}, None, {}
    for ln in md.splitlines():
        if ln.startswith("## "):
            cur = ln[3:].strip().lower()
            secs[cur] = []
        elif cur is None:
            m = re.match(r"^- ([\w ]+?):\s*(.*)$", ln)
            if m:
                head[m.group(1).strip().lower()] = m.group(2).strip()
            elif ln.startswith("# "):
                head["title"] = ln[2:].strip()
        else:
            secs[cur].append(ln)
    return head, secs


def parse_call(d):
    """Parse one call folder into a dict, or None if it has no transcript."""
    p = os.path.join(d, "transcript.md")
    if not os.path.exists(p):
        return None
    md = open(p, errors="replace").read()
    head, secs = _sections(md)
    try:
        meta = json.load(open(os.path.join(d, "meta.json")))
    except (OSError, ValueError):
        meta = {}
    summary, in_actions = [], False   # "Action items" were dropped from the summary: old ones are hidden
    for ln in secs.get("summary", []):
        s = ln.strip()
        if re.match(r"^#+\s*action items", s, re.I):
            in_actions = True
        elif s.startswith("#"):
            in_actions = False
            summary.append("## " + s.lstrip("# "))
        elif in_actions:
            continue
        elif s:
            summary.append(s)
    lines = []
    for ln in secs.get("transcript", []):
        m = LINE.match(ln.strip())
        ma = ASSIST_MD.match(ln.strip())
        if ma:
            title, arrow, text = ma.group(3).partition(" \u2192 ")
            if not arrow:
                title, text = "", ma.group(3)
            lines.append([ma.group(1), "@assist", ma.group(3), ma.group(2), title, text])
        elif m:
            lines.append([m.group(1), m.group(2) + (f" ({m.group(3)})" if m.group(3) else ""), m.group(4)])
        elif ln.startswith("_— ") and ln.rstrip().endswith("—_"):   # "_— reconnected after 2 min —_" (resumed call)
            lines.append(["", "—", ln.strip().strip("_")])
        elif ln.strip() and lines:
            lines[-1][2] += " " + ln.strip()
    lines = _pull_answers(lines)
    assist = []
    for ln in secs.get("assist", []):
        m = ASSIST.match(ln.strip())
        if m:
            rest, lat = m.group(4), ""
            ml = LAT.search(rest)
            if ml:
                rest, lat = rest[:ml.start()], ml.group(1)
            title, _, text = rest.partition(": ")
            if not _:
                title, text = "", rest
            assist.append({"t": m.group(1), "kind": m.group(2), "source": m.group(3) or "", "title": title, "text": text, "lat": lat})
    if assist and not any(l[1] == "@assist" for l in lines):   # old call: separate "## Assist" section -> inline by time
        lines = _merge_assist(lines, assist)
    # meta.json is current (a call can be filed after its transcript was written); the transcript header is the fallback.
    company = head.get("company", "")
    key = meta.get("key")
    if key == "personal" or (not key and company.lower().startswith("personal")):
        company = "Personal"
    elif meta.get("label") or key:
        company = meta.get("label") or key
    elif not company or company == "not set":
        company = "Unfiled"
    cid = os.path.basename(d.rstrip("/"))
    return {
        "id": cid, "company": company, "date": head.get("date", ""),
        "started": meta.get("started") or 0, "duration": head.get("duration", ""),
        "participants": head.get("participants", ""), "me": head.get("recorded by", "") or "Me",
        "summary": summary, "lines": lines, "path": d,
    }


def _secs(ts):
    n = 0
    for p in ts.split(":"):
        n = n * 60 + int(p)
    return n


def _pull_answers(lines, window=15):
    """Move each ANSWER row to sit directly beneath the to-assistant line it answers (call_t within `window` s)."""
    out, used = list(lines), set()
    for l in lines:
        if l[1] == "@assist" or not l[1].endswith("(to assistant)") or not l[0]:
            continue
        t0 = _secs(l[0])
        for j, a in enumerate(lines):
            if j in used or a[1] != "@assist" or a[3] != "ANSWER" or not a[0]:
                continue
            if 0 <= _secs(a[0]) - t0 <= window:
                used.add(j)
                out = [x for x in out if x is not a]
                out.insert(next(k for k, x in enumerate(out) if x is l) + 1, a)
                break
    return out


def _merge_assist(lines, assist):
    out, todo = [], sorted(assist, key=lambda a: _secs(a["t"]))
    for l in lines:
        if l[0]:
            while todo and _secs(todo[0]["t"]) < _secs(l[0]):
                out.append(_assist_line(todo.pop(0)))
        out.append(l)
    return out + [_assist_line(a) for a in todo]


def _assist_line(a):
    body = f"{a['title']} \u2192 {a['text']}" if a["title"] and a["text"] else a["title"] or a["text"]
    return [a["t"], "@assist", body, a["kind"], a["title"], a["text"]]


def load_calls(adir):
    calls = []
    if os.path.isdir(adir):
        for n in os.listdir(adir):
            full = os.path.join(adir, n)
            if os.path.isdir(full):
                c = parse_call(full)
                if c:
                    calls.append(c)
    calls.sort(key=lambda c: (c["started"], c["id"]), reverse=True)
    return calls


def build(adir=None, start=""):
    """Write <adir>/index.html. `start` is the call to show when the URL has no #id: macOS drops the #fragment when it
    hands a file:// URL to a browser (`open`), so the call to open is baked into the page as well."""
    adir = os.path.abspath(adir or audio_dir())
    calls = load_calls(adir)
    data = json.dumps(calls, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026") \
        .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    out = os.path.join(adir, "index.html")
    os.makedirs(adir, exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        f.write(TEMPLATE.replace("__START__", json.dumps(start or "")).replace("__DATA__", data))
    return out


def browser():
    """Bundle id of the default web browser (the http handler), so the library never opens in an editor that has
    claimed .html. None if LaunchServices has no explicit choice (then macOS's own default, Safari, applies)."""
    p = os.path.expanduser("~/Library/Preferences/com.apple.LaunchServices/com.apple.launchservices.secure.plist")
    try:
        import plistlib
        for h in plistlib.load(open(p, "rb")).get("LSHandlers", []):
            if h.get("LSHandlerURLScheme") in ("http", "https") and h.get("LSHandlerRoleAll"):
                return h["LSHandlerRoleAll"]
    except Exception:  # missing or unreadable plist: fall back
        pass
    return None


def url_for(path, cid=""):
    return "file://" + quote(os.path.abspath(path)) + ("#" + quote(cid) if cid else "")


def open_url(url):
    """Open a file:// URL in the default browser, explicitly, keeping the #fragment."""
    subprocess.run(["open", "-b", browser() or "com.apple.Safari", url], check=False)


def open_call(cid="latest", adir=None, open_browser=True):
    """Build and open the selected call; with open_browser=False return its absolute HTML path instead."""
    adir = adir or audio_dir()
    if cid in (None, "", "latest"):
        calls = load_calls(adir)
        cid = calls[0]["id"] if calls else ""
    path = build(adir, start=cid)
    if not open_browser:
        return path
    url = url_for(path, cid)
    open_url(url)
    return url


TEMPLATE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Call Library</title>
<style>
:root{--bg:#fafafa;--panel:#fff;--fg:#0a0a0b;--ink2:#3f3f46;--mute:#71717a;--line:#e4e4e7;--sel:#f4f4f5;--me:#2563eb;--mebg:#eff4ff;--mebd:#d6e2fb;--thembg:#f4f4f5;--btn:#f4f4f5;--abg:#fafafa;--abd:#2563eb}
@media(prefers-color-scheme:dark){:root{--bg:#0a0a0b;--panel:#111113;--fg:#f4f4f5;--ink2:#d4d4d8;--mute:#8e8e97;--line:#27272a;--sel:#1c1c1f;--me:#6b9bff;--mebg:#15203a;--mebd:#243558;--thembg:#1c1c1f;--btn:#1c1c1f;--abg:#111113;--abd:#6b9bff}.line.me .bub,.line.them .bub{color:var(--fg)}}
*{box-sizing:border-box}
body{margin:0;font:15px/1.5 -apple-system,BlinkMacSystemFont,"SF Pro Text",system-ui,sans-serif;background:var(--bg);color:var(--fg);height:100vh;display:flex;-webkit-font-smoothing:antialiased}
#side{width:340px;min-width:260px;border-right:1px solid var(--line);background:var(--panel);display:flex;flex-direction:column}
#side header{padding:12px;border-bottom:1px solid var(--line)}
#side h1{margin:0 0 8px;font-size:15px;font-weight:600;letter-spacing:-.01em}
#q{width:100%;padding:7px 10px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--fg);font:inherit}
#list{overflow:auto;flex:1}
.item{padding:10px 12px;border-bottom:1px solid var(--line);cursor:pointer}
.item:hover{background:var(--sel)}.item.sel{background:var(--sel);box-shadow:inset 2px 0 0 var(--me)}
.item .t{font-weight:600}.item .m{color:var(--mute);font-size:12px}
.item .s{color:var(--mute);font-size:12.5px;margin-top:2px;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
#main{flex:1;overflow:auto;padding:24px 32px}
#main .wrap{max-width:820px;margin:0 auto}
h2{margin:0;font-size:22px;font-weight:650;letter-spacing:-.02em}h3{margin:20px 0 8px;font-size:11px;font-weight:600;text-transform:uppercase;letter-spacing:.06em;color:var(--mute)}
.meta{color:var(--mute);margin:4px 0 12px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:10px 14px}
.card p{margin:4px 0}.card ul{margin:4px 0;padding-left:20px}
.act{display:flex;gap:8px;align-items:flex-start;margin:4px 0}
.act input{margin-top:4px}
.line{display:flex;gap:10px;margin:4px 0}
.line .ts{color:var(--mute);font-size:11.5px;font-variant-numeric:tabular-nums;padding-top:7px;width:56px;flex:none}
.bub{padding:6px 11px;border-radius:8px;max-width:100%;color:var(--fg);border:1px solid var(--line)}
.bub b{display:block;font-size:11px;font-weight:600;color:var(--mute);margin-bottom:1px}
.line.me .bub{background:var(--mebg);border-color:var(--mebd)}
.line.them .bub{background:var(--thembg)}
.ar{display:flex;gap:8px;align-items:baseline;margin:4px 0 4px 66px;padding:4px 10px;border-radius:0 8px 8px 0;background:var(--abg);border-left:2px solid var(--abd);color:var(--fg);font-size:13px;cursor:pointer}
.ar .tx{flex:1;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.ar.open .tx{white-space:normal}
.ar .lbl{display:none}
#side header{position:relative}#tog{position:absolute;right:12px;top:10px;padding:2px 9px}#exp{display:none;position:fixed;left:8px;top:8px;z-index:5;padding:3px 9px}
body.nocol #side{display:none}body.nocol #exp{display:block}body.nocol #main{padding-left:56px}
button{font:inherit;padding:5px 12px;border:1px solid var(--line);background:var(--btn);color:var(--fg);border-radius:8px;cursor:pointer}
.btns{display:flex;gap:8px;flex-wrap:wrap;margin:12px 0}
code{background:var(--btn);padding:2px 6px;border-radius:5px;word-break:break-all}
.as{display:flex;gap:8px;align-items:baseline;margin:3px 0;font-size:13px}
.as .ts{color:var(--mute);font-size:12px;font-variant-numeric:tabular-nums;width:44px;flex:none}
.badge{font-size:10px;font-weight:600;letter-spacing:.05em;padding:0 7px;line-height:17px;border-radius:999px;border:1px solid var(--line);background:transparent;color:var(--mute);flex:none}
.badge.TERM,.badge.CARD,.badge.ANSWER,.badge.FILLER{background:transparent;color:var(--mute)}
.as small,.pi small{color:var(--mute)}
.bub.ptt,.line.me .bub.ptt{background:transparent;border:1px dashed var(--me)}
.tag{display:inline-block;font-size:10px;font-weight:600;letter-spacing:.04em;line-height:15px;padding:0 6px;margin-left:6px;border-radius:999px;border:1px solid var(--line);color:var(--mute);vertical-align:1px;text-transform:none}
.tag.ptt{border-color:var(--me);color:var(--me)}
.line.muted .bub{border-style:dotted}.line.muted .bub>span{color:var(--ink2)}
.pi{display:flex;gap:8px;align-items:flex-start;padding:8px 0;border-bottom:1px solid var(--line)}.pi .body{flex:1;min-width:0}
.pi .a{color:var(--mute);white-space:pre-wrap}
.form{display:grid;gap:6px;margin:8px 0}.form input,.form textarea,.form select,.btns select{font:inherit;padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--fg)}
.nav{display:flex;gap:6px;margin-top:8px}.nav button.on{background:var(--sel)}
.empty{color:var(--mute);padding:40px;text-align:center}
@media(max-width:700px){body{flex-direction:column;height:auto}#side{width:auto;max-height:45vh;border-right:0;border-bottom:1px solid var(--line)}#main{padding:16px}.line .ts{width:48px}}
</style></head><body>
<aside id="side"><header><h1>Call Library</h1><button id="tog" title="Hide sidebar ([)">&lsaquo;</button><div class="nav" style="margin:0 0 8px"><button id="bcalls">Calls</button><button id="bprep">Prep</button></div><input id="q" type="search" placeholder="Search company, summary, transcript"></header><div id="list"></div></aside>
<button id="exp" title="Show sidebar ([)">&rsaquo;</button>
<main id="main"><div class="wrap" id="view"></div></main>
<script>
const CALLS=__DATA__;
let START=__START__;
const $=s=>document.querySelector(s);
const el=(t,c,x)=>{const e=document.createElement(t);if(c)e.className=c;if(x!=null)e.textContent=x;return e};
const hay=CALLS.map(c=>(c.company+" "+c.participants+" "+c.summary.join(" ")+" "+c.lines.map(l=>l[2]).join(" ")).toLowerCase());
const first=c=>(c.summary.find(s=>/^[-*] /.test(s))||c.summary[0]||"").replace(/^[-*] /,"");
const when=c=>c.started>1e9?new Date(c.started*1000).toLocaleString([],{dateStyle:"medium",timeStyle:"short"}):(c.date||"unknown date");
let cur=decodeURIComponent(location.hash.slice(1));
function renderList(){
  const q=$("#q").value.trim().toLowerCase(),L=$("#list");L.textContent="";
  let n=0;
  CALLS.forEach((c,i)=>{
    if(q&&!hay[i].includes(q))return;n++;
    const d=el("div","item"+(c.id===cur?" sel":""));
    d.append(el("div","t",c.company),el("div","m",when(c)+(c.duration?" \u00b7 "+c.duration:"")),el("div","s",first(c)));
    d.onclick=()=>{location.hash=encodeURIComponent(c.id)};
    L.append(d);
  });
  if(!n)L.append(el("div","empty",CALLS.length?"No matches":"No calls yet"));
}
function isMe(c,name){const n=name.toLowerCase();return n==="me"||n==="you"||c.me.toLowerCase().split(/\s+/).includes(n)||n.split(/\s+/)[0]===c.me.toLowerCase()}
function renderCall(){
  const V=$("#view");V.textContent="";
  const c=CALLS.find(x=>x.id===cur);
  if(!c){V.append(el("div","empty","Select a call"));return}
  V.append(el("h2",0,c.company),el("div","meta",[when(c),c.duration,c.participants].filter(Boolean).join(" \u00b7 ")));
  V.append(el("h3",0,"Summary"));
  const s=el("div","card");
  if(!c.summary.length)s.append(el("p",0,"No summary."));
  let ul=null;
  c.summary.forEach(t=>{
    if(/^[-*] /.test(t)){if(!ul){ul=el("ul");s.append(ul)}ul.append(el("li",0,t.slice(2)))}
    else{ul=null;s.append(el("p",0,t.replace(/^## /,"")))}
  });
  V.append(s);
  const b=el("div","btns"),rv=el("button",0,"Reveal in Finder"),cp=el("button",0,"Copy transcript"),pa=el("code",0,c.path);
  pa.hidden=true;
  rv.onclick=()=>{pa.hidden=!pa.hidden};
  const text=c.lines.map(l=>l[1]==="@assist"?"["+l[0]+"] Assist \u00b7 "+l[3]+": "+l[2]:"["+l[0]+"] "+l[1]+": "+l[2]).join("\n");
  cp.onclick=async()=>{try{await navigator.clipboard.writeText(text)}catch(e){const t=el("textarea");t.value=text;document.body.append(t);t.select();document.execCommand("copy");t.remove()}cp.textContent="Copied";setTimeout(()=>cp.textContent="Copy transcript",1500)};
  b.append(rv,cp);V.append(b,pa);
  V.append(el("h3",0,"Transcript"));
  c.lines.forEach(l=>{
    if(l[1]==="@assist"){
      const r=el("div","ar"),t=el("span","tx");
      r.title="Click to expand";r.append(el("span","badge "+l[3],l[3]),el("span","lbl","Assist"),t);
      if(l[4])t.append(el("b",0,l[4]+(l[5]?" \u2192 ":"")));
      t.append(document.createTextNode(l[5]));
      r.onclick=()=>r.classList.toggle("open");V.append(r);return}
    const mt=/^(.*?)\s*\((to assistant|muted)\)$/.exec(l[1]),nm=mt?mt[1]:l[1],ptt=mt&&mt[2]==="to assistant",mu=mt&&mt[2]==="muted";
    const r=el("div","line "+(isMe(c,nm)?"me":"them")+(mu?" muted":"")),bb=el("div","bub"+(ptt?" ptt":""));
    const nb=el("b",0,nm);if(ptt)nb.append(el("span","tag ptt","To assistant"));if(mu)nb.append(el("span","tag","muted"));
    bb.append(nb,el("span",0,l[2]));
    r.append(el("div","ts",l[0]),bb);V.append(r);
  });
  if(!c.lines.length)V.append(el("div","empty","No transcript."));
}
const HTTP=location.protocol==="http:";
let SCOPE="";
async function api(path,opt){
  opt=opt||{};opt.headers=Object.assign({"X-Callrec":"1"},opt.headers||{});
  const r=await fetch(path,opt),j=await r.json().catch(()=>({}));
  if(!r.ok)throw new Error(j.error||r.status);return j}
async function renderPrep(){
  const V=$("#view");V.textContent="";V.append(el("h2",0,"Prep"));
  if(!HTTP){const c=el("div","card");c.append(el("p",0,"Open this page with "),el("code",0,"callrec prep ui"),el("p",0,"to view and edit prep cards and terms. A file:// page cannot save them."));V.append(c);return}
  let sc;try{sc=(await api("/api/scopes")).scopes||[]}catch(e){V.append(el("div","empty","Prep unavailable: "+e.message));return}
  if(!SCOPE||!sc.includes(SCOPE))SCOPE=sc[0]||"";
  const sel=el("select");sc.forEach(s=>{const o=el("option",0,s);o.value=s;sel.append(o)});sel.value=SCOPE;
  sel.onchange=()=>{SCOPE=sel.value;renderPrep()};
  const row=el("div","btns");row.append(el("span","meta","Scope"),sel);V.append(row);
  const err=el("div","meta");V.append(err);
  const guard=fn=>async(...a)=>{try{err.textContent="";await fn(...a);renderPrep()}catch(e){err.textContent="Error: "+e.message}};
  let items=[];try{items=(await api("/api/prep?scope="+encodeURIComponent(SCOPE))).items||[]}catch(e){err.textContent="Error: "+e.message}
  [["card","Cards"],["term","Terms"]].forEach(([k,h])=>{
    V.append(el("h3",0,h));const box=el("div","card");const L=items.filter(i=>i.kind===k);
    if(!L.length)box.append(el("p",0,"None."));
    L.forEach(i=>{const r=el("div","pi"),b=el("div","body");
      b.append(el("b",0,i.q),el("div","a",i.a||(k==="term"?"(no definition yet)":"")));
      if(i.source)b.append(el("small",0,i.source));
      const ed=el("button",0,"Edit"),de=el("button",0,"Delete");
      ed.onclick=()=>fill(i);
      de.onclick=guard(async()=>{if(confirm("Delete \""+i.q+"\"?"))await api("/api/prep/"+encodeURIComponent(i.id)+"?scope="+encodeURIComponent(SCOPE),{method:"DELETE"})});
      r.append(b,ed,de);box.append(r)});
    V.append(box)});
  V.append(el("h3",0,"Add or edit"));
  const f=el("div","form"),kind=el("select"),q=el("input"),a=el("textarea");
  [["card","Card (question and answer)"],["term","Term (and definition)"]].forEach(([v,t])=>{const o=el("option",0,t);o.value=v;kind.append(o)});
  q.placeholder="Question or term";a.rows=3;a.placeholder="Answer or definition (optional for a term)";
  let editing=null;const save=el("button",0,"Add");
  function fill(i){editing=i;kind.value=i.kind;q.value=i.q;a.value=i.a||"";save.textContent="Save changes";q.focus()}
  save.onclick=guard(async()=>{if(!q.value.trim())throw new Error("Enter a question or term");
    await api("/api/prep",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({kind:kind.value,q:q.value.trim(),a:a.value.trim(),scope:SCOPE,replace:editing?editing.id:null})})});
  f.append(kind,q,a,save);V.append(f);
  V.append(el("h3",0,"Import (.md or .csv)"));
  const fi=el("input");fi.type="file";fi.accept=".md,.csv,.txt";
  fi.onchange=guard(async()=>{const x=fi.files[0];if(!x)return;
    await api("/api/prep/import",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({name:x.name,text:await x.text(),scope:SCOPE})})});
  V.append(fi);
}
function route(){
  if(location.hash==="#prep"){renderList();renderPrep();return}
  if(START&&!location.hash&&CALLS.some(c=>c.id===START))history.replaceState(null,"","#"+encodeURIComponent(START));
  START="";
  cur=decodeURIComponent(location.hash.slice(1));if(!cur&&CALLS.length&&innerWidth>700)cur=CALLS[0].id;renderList();renderCall();$("#main").scrollTop=0}
function setCol(on,save){document.body.classList.toggle("nocol",on);if(save){try{localStorage.setItem("callrec.sidebar",on?"collapsed":"open")}catch(e){}}}
try{setCol(localStorage.getItem("callrec.sidebar")==="collapsed")}catch(e){}
$("#tog").onclick=()=>setCol(true,true);$("#exp").onclick=()=>setCol(false,true);
addEventListener("keydown",e=>{if(e.key==="["&&!e.metaKey&&!e.ctrlKey&&!e.altKey&&!/^(INPUT|TEXTAREA|SELECT)$/.test((e.target||{}).tagName||"")){e.preventDefault();setCol(!document.body.classList.contains("nocol"),true)}});
$("#bprep").onclick=()=>{location.hash="prep"};$("#bcalls").onclick=()=>{location.hash=""};
$("#q").oninput=renderList;addEventListener("hashchange",route);route();
</script></body></html>
"""

if __name__ == "__main__":
    a = sys.argv[1:]
    cmd = a[0] if a else "build"
    if cmd == "build":
        print(build())
    elif cmd == "open":
        print(open_call(a[1] if len(a) > 1 else "latest"))
    else:
        sys.exit(__doc__)
