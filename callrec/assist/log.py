"""Live-assist log: <call dir>/assist.jsonl (append-only JSON lines) and its `## Assist` transcript section."""
import json, os, threading, time

NAME = "assist.jsonl"


class AssistLog:
    def __init__(self, call_dir):
        self.path = os.path.join(call_dir, NAME)
        self._lock = threading.Lock()

    def _write(self, obj):
        line = json.dumps(obj, ensure_ascii=False) + "\n"
        with self._lock:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(line)

    def card(self, rec):
        """One finished (or replaced) card. rec: dict with the fields of the spec; lat_* are filled when missing."""
        rec = dict(rec)
        for k in ("first", "done"):
            t, trig = rec.get("t_" + k), rec.get("t_trigger")
            if rec.get("lat_" + k) is None and t is not None and trig is not None:
                rec["lat_" + k] = round(t - trig, 3)
        self._write(rec)

    def event(self, type, **kw):
        self._write({"event": type, "t": time.time(), **kw})


def _mmss(sec):
    sec = int(max(0, sec or 0))
    return f"{sec // 60:02d}:{sec % 60:02d}"


def _secs(x):
    return f"{x:.1f} s"


def render_md(call_dir):
    """The `## Assist` section body, one line per card; "" when the call has no assist log."""
    p = os.path.join(call_dir, NAME)
    if not os.path.exists(p):
        return ""
    out = []
    with open(p, encoding="utf-8", errors="replace") as f:
        for ln in f:
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            if not isinstance(r, dict) or "event" in r or not r.get("kind"):
                continue
            src = f" ({r['source']})" if r.get("source") else ""
            title = " ".join(str(r.get("title") or "").split())
            text = " ".join(str(r.get("text") or "").split())
            body = f"{title}: {text}" if title and text else title or text
            lat = [f"{n} {_secs(r['lat_' + k])}" for n, k in (("first", "first"), ("done", "done"))
                   if isinstance(r.get("lat_" + k), (int, float))]
            out.append(f"- [{_mmss(r.get('call_t'))}] {r['kind']}{src}" + (f" {body}" if body else "")
                       + (f" ({', '.join(lat)})" if lat else ""))
    return "\n".join(out)
