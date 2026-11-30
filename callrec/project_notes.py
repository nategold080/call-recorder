"""Local Markdown notes for integrations without a file command.

The caller supplies an already shareable transcript and summary. Never open the
private per-call metadata here. Note front matter owns call identity; no separate
registry is needed. A lock serializes note selection and INDEX.md replacement.
"""
import fcntl
import hashlib
import html
import json
import math
import os
from pathlib import Path
import re
import tempfile
import unicodedata
from datetime import datetime
from urllib.parse import quote


def notes_path(project, notes_dir):
    """Validate a relative notes directory, including any existing symlink parents."""
    if not isinstance(notes_dir, (str, os.PathLike)) or not os.fspath(notes_dir).strip():
        raise ValueError("notes_dir must be a nonempty relative directory")
    relative = Path(notes_dir)
    root = Path(project).resolve()
    if relative.is_absolute():
        raise ValueError("notes_dir must be relative to the project")
    try:
        target = (root / relative).resolve()
    except (OSError, RuntimeError) as e:
        raise ValueError("notes_dir cannot be resolved safely") from e
    if not target.is_relative_to(root):
        raise ValueError("notes_dir must stay inside the project (including symlinks)")
    if target.exists() and not target.is_dir():
        raise ValueError("notes_dir must be a directory")
    return target


def _inline(text):
    """One escaped Markdown line, also safe from raw HTML and new list items."""
    text = html.escape(" ".join(str(text).split()), quote=False)
    return re.sub(r"([\\`*_{}\[\]()#+.!|~])", r"\\\1", text)


def _slug(title):
    text = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")[:90].rstrip("-") or "call"


def _gist(summary):
    # Keep a short plain-text preview; the full Markdown summary remains in the note.
    text = re.sub(r"!?(\[([^\]]*)\])\([^)]*\)", r"\2", summary)
    text = re.sub(r"(?m)^\s*(?:#{1,6}\s+|[-*+]\s+|\d+\.\s+)", "", text)
    text = re.sub(r"[*_`]+", "", text)
    text = " ".join(text.split())
    return text[:177].rstrip() + "…" if len(text) > 180 else text


def _summary_body(summary):
    lines = summary.strip().splitlines()
    if lines and re.fullmatch(r"\s*#{1,6}\s+Summary\s*#*\s*", lines[0], re.IGNORECASE):
        lines.pop(0)
    return "\n".join(lines).strip()


def _transcript_body(shareable):
    heading = re.search(r"(?m)^## Transcript[ \t]*\r?$", shareable)
    return shareable[heading.end():].lstrip("\r\n") if heading else shareable


def _when(payload, call_id):
    raw = payload.get("date")
    when = None
    if isinstance(raw, str) and raw:
        try:
            when = datetime.fromisoformat(raw)
        except ValueError:
            raise ValueError("date must be an ISO date or datetime") from None
    started = payload.get("started")
    if isinstance(started, (int, float)) and math.isfinite(started):
        started = float(started)
        if when is None:
            when = datetime.fromtimestamp(started).astimezone()
    else:
        started = None
    id_time = re.match(r"^(\d{4}-\d\d-\d\d)-(\d{6})", call_id)
    if when is None and id_time:
        try:
            when = datetime.strptime("".join(id_time.groups()), "%Y-%m-%d%H%M%S")
        except ValueError:
            pass
    if when is None:
        raise ValueError("a call date or started timestamp is required")
    if started is None:
        # A date-only payload can still be ordered by the time in the stable call id.
        if isinstance(raw, str) and len(raw) == 10 and id_time:
            try:
                when = datetime.strptime(raw + id_time[2], "%Y-%m-%d%H%M%S")
            except ValueError:
                pass
        started = when.timestamp()
    return when.date().isoformat(), started


def _metadata(path):
    """Read the JSON-valued YAML front matter emitted here, without reading call bodies."""
    if path.is_symlink() or not path.is_file():
        return {}
    try:
        with path.open(encoding="utf-8") as f:
            if f.readline().strip() != "---":
                return {}
            meta = {}
            for line in f:
                if line.strip() == "---":
                    return meta if isinstance(meta.get("call_id"), str) and meta["call_id"] else {}
                key, sep, value = line.partition(":")
                if sep:
                    try:
                        meta[key] = json.loads(value)
                    except ValueError:
                        pass
    except (OSError, UnicodeError):
        pass
    return {}


def _notes(directory):
    return [(p, m) for p in sorted(directory.glob("*.md"))
            if p.name != "INDEX.md" and (m := _metadata(p))]


def _atomic(path, text):
    """Replace a complete file, with unique staging paths for independent processes."""
    fd, staging = tempfile.mkstemp(prefix=".callrec-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(staging, path)
    finally:
        if os.path.exists(staging):
            os.unlink(staging)


def _prior_note(root, directory, ref, call_id):
    if not isinstance(ref, str) or not ref or Path(ref).is_absolute():
        return None
    candidate = root / ref
    try:
        resolved = candidate.resolve()
    except (OSError, RuntimeError):
        return None
    # Generated notes are flat inside notes_dir. A foreign/traversing ref is never a write target.
    if (resolved.parent != directory or candidate.is_symlink() or ".." in Path(ref).parts
            or resolved.suffix != ".md" or resolved.name == "INDEX.md"):
        return None
    return resolved if _metadata(resolved).get("call_id") == call_id else None


def _new_note(directory, day, title, call_id):
    stem = f"{day}-{_slug(title)}"
    candidate = directory / f"{stem}.md"
    suffix = hashlib.sha256(call_id.encode()).hexdigest()[:10]
    n = 0
    while os.path.lexists(candidate):
        n += 1
        candidate = directory / f"{stem}-{suffix}{'-' + str(n) if n > 1 else ''}.md"
    return candidate


def _index(directory, project_name, current):
    by_id = {}
    for path, meta in _notes(directory):
        if meta["call_id"] not in by_id or path == current:
            by_id[meta["call_id"]] = (path, meta)

    def order(item):
        meta = item[1]
        started = meta.get("started")
        started = started if isinstance(started, (int, float)) and math.isfinite(started) else 0
        return str(meta.get("date") or ""), started, meta["call_id"]

    lines = [f"# {_inline(project_name)} calls", ""]
    for path, meta in sorted(by_id.values(), key=order, reverse=True):
        title = meta.get("meeting_title") or "Call"
        label = _inline(f"{meta.get('date') or ''} — {title}")
        line = f"- [{label}]({quote(path.name, safe='')})"
        gist = meta.get("gist") or ""
        if gist:
            line += " — " + _inline(gist)
        lines.append(line)
    return "\n".join(lines) + "\n"


def file_note(project, project_name, notes_dir, transcript, payload):
    """Write/update a shareable call and its index; return a project-relative ref, never a new label."""
    call_id = payload.get("id")
    if not isinstance(call_id, str) or not call_id.strip():
        raise ValueError("a nonempty stable call id is required")
    title = str(payload.get("meeting_title") or "Call")
    summary = _summary_body(str(payload.get("summary") or ""))
    day, started = _when(payload, call_id)
    root = Path(project).resolve()
    directory = notes_path(root, notes_dir)
    directory.mkdir(parents=True, exist_ok=True)
    # Recheck after mkdir, before opening the lock or any output file.
    if notes_path(root, notes_dir) != directory:
        raise ValueError("notes_dir changed while preparing the call note")
    with open(transcript, encoding="utf-8") as f:
        shareable = _transcript_body(f.read())
    preview = re.sub(r"(?m)^\[[\d:]+\]\s*", "", shareable)
    meta = {"date": day, "duration": payload.get("duration"), "meeting_title": title,
            "attendees": payload.get("attendees") or [], "call_id": call_id,
            "started": started, "gist": _gist(summary or preview) or "No speech found."}
    if payload.get("event_id"):
        meta["event_id"] = payload["event_id"]
    front = "\n".join(f"{k}: {json.dumps(v, ensure_ascii=True, allow_nan=False)}" for k, v in meta.items())
    text = (f"---\n{front}\n---\n\n# {_inline(title)}\n\n## Summary\n\n"
            + (summary.strip() or "_No summary available._") + "\n\n## Transcript\n\n" + shareable)
    if not text.endswith("\n"):
        text += "\n"
    lock_path = directory / ".callrecorder.lock"
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(lock_path, flags, 0o600), "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if notes_path(root, notes_dir) != directory:
            raise ValueError("notes_dir changed while waiting to file the call")
        index = directory / "INDEX.md"
        if index.is_symlink():
            raise ValueError("INDEX.md must not be a symlink")
        target = _prior_note(root, directory, payload.get("ref"), call_id)
        if target is None:
            target = next((p for p, m in _notes(directory) if m["call_id"] == call_id), None)
        if target is None:
            target = _new_note(directory, day, title, call_id)
        _atomic(target, text)
        _atomic(index, _index(directory, project_name, target))
    return {"ref": str(target.relative_to(root)), "project": project_name}
