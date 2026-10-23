#!/usr/bin/env python3
"""Call library: builds one self-contained index.html to browse recorded calls.

    callrec library | callrec open [id|latest]     (or: python3 -m callrec.library [build|open [id|latest]])

Each call is a folder <audio_dir>/<id>/ with transcript.md (+ meta.json, mic.m4a, sys.m4a).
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
LINE = re.compile(r"^\[(\d+:\d{2}:\d{2}|\d+:\d{2})\]\s*\*\*(.+?)(?::\*\*|\*\*\s*_\((muted)\)_:)\s*(.*)$")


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
    summary, actions, in_actions = [], [], False
    for ln in secs.get("summary", []):
        s = ln.strip()
        if re.match(r"^#+\s*action items", s, re.I):
            in_actions = True
        elif s.startswith("#"):
            in_actions = False
            summary.append("## " + s.lstrip("# "))
        elif in_actions:
            if s.startswith(("- ", "* ")) and not re.match(r"^[-*]\s*(none|n/a)\b", s, re.I):
                actions.append(s[2:].strip())
        elif s:
            summary.append(s)
    lines = []
    for ln in secs.get("transcript", []):
        m = LINE.match(ln.strip())
        if m:
            lines.append([m.group(1), m.group(2) + (" (muted)" if m.group(3) else ""), m.group(4)])
        elif ln.startswith("_— ") and ln.rstrip().endswith("—_"):   # "_— reconnected after 2 min —_" (resumed call)
            lines.append(["", "—", ln.strip().strip("_")])
        elif ln.strip() and lines:
            lines[-1][2] += " " + ln.strip()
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
        "summary": summary, "actions": actions, "lines": lines,
        "audio": sorted((f for f in os.listdir(d) if re.match(r"^(mic|sys)(\.\d+)?\.m4a$", f)),
                        key=lambda f: (int((f.split(".")[1:-1] or ["1"])[0]), f)),
        "path": d,
    }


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


def open_call(cid="latest", adir=None):
    adir = adir or audio_dir()
    if cid in (None, "", "latest"):
        calls = load_calls(adir)
        cid = calls[0]["id"] if calls else ""
    path = build(adir, start=cid)
    url = url_for(path, cid)
    open_url(url)
    return url


TEMPLATE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Call Library</title>
<style>
:root{--bg:#f5f5f7;--panel:#fff;--fg:#1d1d1f;--mute:#6e6e73;--line:#e3e3e8;--sel:#e8f0fe;--me:#0a6cff;--mebg:#e6f0ff;--them:#8a4b00;--thembg:#f1ece4;--btn:#f0f0f3}
@media(prefers-color-scheme:dark){:root{--bg:#1c1c1e;--panel:#2a2a2d;--fg:#f2f2f4;--mute:#9a9aa1;--line:#3a3a3e;--sel:#26364f;--me:#6aa9ff;--mebg:#1f3350;--them:#e2b57a;--thembg:#3a3126;--btn:#3a3a3e}}
*{box-sizing:border-box}
body{margin:0;font:14px/1.5 -apple-system,BlinkMacSystemFont,"SF Pro Text",system-ui,sans-serif;background:var(--bg);color:var(--fg);height:100vh;display:flex}
#side{width:340px;min-width:260px;border-right:1px solid var(--line);background:var(--panel);display:flex;flex-direction:column}
#side header{padding:12px;border-bottom:1px solid var(--line)}
#side h1{margin:0 0 8px;font-size:17px}
#q{width:100%;padding:7px 10px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--fg);font:inherit}
#list{overflow:auto;flex:1}
.item{padding:10px 12px;border-bottom:1px solid var(--line);cursor:pointer}
.item:hover{background:var(--bg)}.item.sel{background:var(--sel)}
.item .t{font-weight:600}.item .m{color:var(--mute);font-size:12px}
.item .s{color:var(--mute);font-size:12.5px;margin-top:2px;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
#main{flex:1;overflow:auto;padding:24px 32px}
#main .wrap{max-width:820px;margin:0 auto}
h2{margin:0;font-size:24px}h3{margin:24px 0 8px;font-size:13px;text-transform:uppercase;letter-spacing:.05em;color:var(--mute)}
.meta{color:var(--mute);margin:4px 0 12px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:12px 16px}
.card p{margin:4px 0}.card ul{margin:4px 0;padding-left:20px}
.act{display:flex;gap:8px;align-items:flex-start;margin:4px 0}
.act input{margin-top:4px}
.line{display:flex;gap:10px;margin:6px 0}
.line .ts{color:var(--mute);font-size:12px;font-variant-numeric:tabular-nums;padding-top:6px;width:56px;flex:none}
.bub{padding:6px 11px;border-radius:12px;max-width:100%}
.bub b{display:block;font-size:11.5px;margin-bottom:1px}
.line.me .bub{background:var(--mebg)}.line.me b{color:var(--me)}
.line.them .bub{background:var(--thembg)}.line.them b{color:var(--them)}
.audio{display:flex;gap:16px;flex-wrap:wrap}.audio label{display:block;font-size:12px;color:var(--mute)}
button{font:inherit;padding:6px 12px;border:1px solid var(--line);background:var(--btn);color:var(--fg);border-radius:8px;cursor:pointer}
.btns{display:flex;gap:8px;flex-wrap:wrap;margin:12px 0}
code{background:var(--btn);padding:2px 6px;border-radius:5px;word-break:break-all}
.empty{color:var(--mute);padding:40px;text-align:center}
@media(max-width:700px){body{flex-direction:column;height:auto}#side{width:auto;max-height:45vh;border-right:0;border-bottom:1px solid var(--line)}#main{padding:16px}.line .ts{width:48px}}
</style></head><body>
<aside id="side"><header><h1>Call Library</h1><input id="q" type="search" placeholder="Search company, summary, transcript"></header><div id="list"></div></aside>
<main id="main"><div class="wrap" id="view"></div></main>
<script>
const CALLS=__DATA__;
let START=__START__;
const $=s=>document.querySelector(s);
const el=(t,c,x)=>{const e=document.createElement(t);if(c)e.className=c;if(x!=null)e.textContent=x;return e};
const hay=CALLS.map(c=>(c.company+" "+c.participants+" "+c.summary.join(" ")+" "+c.lines.map(l=>l[2]).join(" ")).toLowerCase());
const first=c=>(c.summary.find(s=>/^[-*] /.test(s))||c.summary[0]||"").replace(/^[-*] /,"");
const when=c=>c.started?new Date(c.started*1000).toLocaleString([],{dateStyle:"medium",timeStyle:"short"}):c.date;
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
  if(c.actions.length){
    V.append(el("h3",0,"Action items"));const a=el("div","card");
    c.actions.forEach(t=>{const r=el("label","act"),i=el("input");i.type="checkbox";r.append(i,el("span",0,t));a.append(r)});
    V.append(a);
  }
  if(c.audio.length){
    V.append(el("h3",0,"Audio"));const a=el("div","audio");
    c.audio.forEach(f=>{const w=el("div");w.append(el("label",0,f.startsWith("mic")?"Mic (you)":"System (them)"));
      const p=el("audio");p.controls=true;p.preload="none";p.src=encodeURIComponent(c.id)+"/"+f;w.append(p);a.append(w)});
    V.append(a);
  }
  const b=el("div","btns"),rv=el("button",0,"Reveal in Finder"),cp=el("button",0,"Copy transcript"),pa=el("code",0,c.path);
  pa.hidden=true;
  rv.onclick=()=>{pa.hidden=!pa.hidden};
  const text=c.lines.map(l=>"["+l[0]+"] "+l[1]+": "+l[2]).join("\n");
  cp.onclick=async()=>{try{await navigator.clipboard.writeText(text)}catch(e){const t=el("textarea");t.value=text;document.body.append(t);t.select();document.execCommand("copy");t.remove()}cp.textContent="Copied";setTimeout(()=>cp.textContent="Copy transcript",1500)};
  b.append(rv,cp);V.append(b,pa);
  V.append(el("h3",0,"Transcript"));
  c.lines.forEach(l=>{
    const r=el("div","line "+(isMe(c,l[1])?"me":"them")),bb=el("div","bub");
    bb.append(el("b",0,l[1]),document.createTextNode(l[2]));
    r.append(el("div","ts",l[0]),bb);V.append(r);
  });
  if(!c.lines.length)V.append(el("div","empty","No transcript."));
}
function route(){
  if(START&&!location.hash&&CALLS.some(c=>c.id===START))history.replaceState(null,"","#"+encodeURIComponent(START));
  START="";
  cur=decodeURIComponent(location.hash.slice(1));if(!cur&&CALLS.length&&innerWidth>700)cur=CALLS[0].id;renderList();renderCall();$("#main").scrollTop=0}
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
