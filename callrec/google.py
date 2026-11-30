"""Standalone Google access for the call recorder: Calendar (who the call is with) and Gmail (recent threads as context).

  callrec google connect [--credentials ~/Downloads/client_secret_XXX.json]   # one-time browser login
  callrec google status | disconnect

The OAuth client is built in: callrec/google_client.json, the bundled published Desktop-app client ("Example Desktop client").
A desktop client's secret is not confidential by Google's design. Override it with --credentials <client_secret.json>
from your own Google Cloud project; that path is then saved in the config as "google_credentials". Scopes are read-only: calendar.readonly and gmail.readonly.
The refresh token is saved next to the config as google_token.json (mode 0600) and never leaves this Mac.

Every read function degrades quietly: when Google isn't connected, CALLREC_NO_GOOGLE is set, or any request fails, it
returns None / "" / {} and the recorder carries on without calendar or email context. Stdlib only."""
import base64, email.utils, hashlib, html, http.server, json, os, re, secrets, sys, time, urllib.error, urllib.parse
import urllib.request, webbrowser
from datetime import datetime, timezone

SCOPES = ("https://www.googleapis.com/auth/calendar.readonly", "https://www.googleapis.com/auth/gmail.readonly")
CAL = "https://www.googleapis.com/calendar/v3/"
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me/"
TIMEOUT = 6
DEFAULT_CLIENT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "google_client.json")  # built-in client


# ---------------------------------------------------------------- config (read-modify-write; no other callrec imports)
def config_path():
    return os.environ.get("CALLREC_CONFIG") or os.path.expanduser("~/.config/call-recorder/config.json")


def token_path():
    return os.path.join(os.path.dirname(config_path()), "google_token.json")


def _cfg():
    try:
        with open(config_path()) as f:
            c = json.load(f)
        return c if isinstance(c, dict) else {}
    except (OSError, ValueError):
        return {}


def _set_cfg(**upd):
    c = _cfg()
    c.update(upd)
    p = config_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w") as f:
        json.dump(c, f, indent=1)
    os.replace(tmp, p)


def _token():
    try:
        with open(token_path()) as f:
            t = json.load(f)
        return t if isinstance(t, dict) and t.get("refresh_token") else None
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------- HTTP (tests monkeypatch _http)
def _http(url, params=None, data=None, headers=None):
    """GET (or POST form `data`) and return parsed JSON. Raises on any error; callers catch."""
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params, doseq=True)
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, headers=headers or {})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return json.load(r)


_cache = {"token": None, "exp": 0.0, "refresh": None}


def disabled():
    return bool(os.environ.get("CALLREC_NO_GOOGLE"))


def connected():
    return not disabled() and _token() is not None


def access_token():
    """A fresh access token (refreshed when needed, cached in-process until a minute before expiry), or None."""
    t = None if disabled() else _token()
    if not t:
        return None
    if _cache["token"] and _cache["refresh"] == t["refresh_token"] and time.time() < _cache["exp"] - 60:
        return _cache["token"]
    try:
        r = _http(t.get("token_uri") or "https://oauth2.googleapis.com/token", data={
            "client_id": t["client_id"], "client_secret": t.get("client_secret", ""),
            "refresh_token": t["refresh_token"], "grant_type": "refresh_token"})
    except Exception:
        return None
    if not isinstance(r, dict) or not r.get("access_token"):
        return None
    _cache.update(token=r["access_token"], exp=time.time() + float(r.get("expires_in") or 3600), refresh=t["refresh_token"])
    return _cache["token"]


def _get(url, params=None):
    tok = access_token()
    if not tok:
        raise RuntimeError("not connected")
    return _http(url, params, headers={"Authorization": "Bearer " + tok})


# ---------------------------------------------------------------- connect / status
def _client(path):
    with open(os.path.expanduser(path)) as f:
        c = json.load(f)
    c = c.get("installed") or c.get("web") or c
    if not c.get("client_id"):
        raise ValueError("no client_id in the credentials file")
    c.setdefault("auth_uri", "https://accounts.google.com/o/oauth2/auth")
    c.setdefault("token_uri", "https://oauth2.googleapis.com/token")
    return c


def connect(credentials_path=None):
    """Installed-app loopback OAuth with PKCE. Saves the refresh token and records my_emails in the config."""
    path = credentials_path or _cfg().get("google_credentials") or DEFAULT_CLIENT
    path = os.path.abspath(os.path.expanduser(path))
    try:
        c = _client(path)
    except (OSError, ValueError) as e:
        sys.exit(f"callrec: can't read Google credentials {path}: {e}")
    if path != DEFAULT_CLIENT:
        _set_cfg(google_credentials=path)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    got = {}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if q.get("state", [""])[0] == state:
                got.update({k: v[0] for k, v in q.items()})
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"Done. You can close this tab and go back to the call recorder.")

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    redirect = f"http://127.0.0.1:{srv.server_port}/"
    url = c["auth_uri"] + "?" + urllib.parse.urlencode({
        "client_id": c["client_id"], "redirect_uri": redirect, "response_type": "code", "scope": " ".join(SCOPES),
        "access_type": "offline", "prompt": "consent", "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256"})
    print("Opening the browser to approve read-only Calendar + Gmail access. If it doesn't open, visit:\n" + url, flush=True)
    webbrowser.open(url)
    while "code" not in got and "error" not in got:
        srv.handle_request()
    if "error" in got:
        sys.exit("Google login refused: " + got["error"])
    try:
        tok = _http(c["token_uri"], data={
            "code": got["code"], "client_id": c["client_id"], "client_secret": c.get("client_secret", ""),
            "redirect_uri": redirect, "grant_type": "authorization_code", "code_verifier": verifier})
    except Exception as e:
        sys.exit(f"callrec: Google token exchange failed: {e}")
    if "refresh_token" not in tok:
        sys.exit("Google returned no refresh token; remove the app's access at myaccount.google.com/permissions and retry")
    p = token_path()
    os.makedirs(os.path.dirname(p), mode=0o700, exist_ok=True)
    with open(os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump({"client_id": c["client_id"], "client_secret": c.get("client_secret", ""), "token_uri": c["token_uri"],
                   "refresh_token": tok["refresh_token"], "scope": tok.get("scope", " ".join(SCOPES))}, f)
    os.chmod(p, 0o600)      # O_CREAT's mode does not tighten an existing file
    _cache.update(token=tok.get("access_token"), exp=time.time() + float(tok.get("expires_in") or 3600),
                  refresh=tok["refresh_token"])
    mine = _discover_emails()
    _set_cfg(my_emails=mine)
    granted = tok.get("scope", " ".join(SCOPES)).split()
    missing = [s.rsplit("/", 1)[1] for s in SCOPES if s not in granted]
    print(f"Google connected{' as ' + ', '.join(mine) if mine else ''}. Token: {p}")
    if missing:
        print(f"Not granted: {', '.join(missing)} (a box was unticked). Re-run `callrec google connect` to add it; "
              "the recorder works without it.")
    return mine


def _discover_emails():
    out = []
    for url, field in ((CAL + "calendars/primary", "id"), (GMAIL + "profile", "emailAddress")):
        try:
            v = (_get(url) or {}).get(field)
        except Exception:
            v = None
        if v and "@" in v and v.lower() not in out:
            out.append(v.lower())
    return out


def disconnect():
    p = token_path()
    if os.path.exists(p):
        os.remove(p)
    _cache.update(token=None, exp=0.0, refresh=None)
    print("Google disconnected (token removed). Revoke it fully at myaccount.google.com/permissions if you like.")


def status():
    t = _token()
    return {"connected": bool(t) and not disabled(), "disabled": disabled(), "credentials": _cfg().get("google_credentials"),
            "emails": me(), "scopes": (t or {}).get("scope", "").split(), "token": token_path() if t else None}


def me():
    v = _cfg().get("my_emails") or []
    return [e.lower() for e in v if isinstance(e, str)]


# ---------------------------------------------------------------- calendar
def _ts(v):
    """RFC 3339 -> epoch seconds, or None."""
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError, TypeError):
        return None


def _rfc(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _meet(ev):
    if ev.get("hangoutLink"):
        return ev["hangoutLink"]
    for p in (ev.get("conferenceData") or {}).get("entryPoints") or []:
        if p.get("entryPointType") == "video" and p.get("uri"):
            return p["uri"]
    return None


def _event(ev):
    att = [{"email": (a.get("email") or "").lower(), "name": a.get("displayName") or "", "self": bool(a.get("self"))}
           for a in ev.get("attendees") or [] if not a.get("resource") and a.get("email")]
    desc = html.unescape(re.sub(r"<[^>]*>", " ", ev.get("description") or ""))   # live assist call context
    desc = " ".join(desc.split())[:1200]
    return {"id": ev.get("id"), "title": ev.get("summary") or "", "start": _ts(ev["start"]["dateTime"]),
            "end": _ts(ev["end"]["dateTime"]), "meet": _meet(ev), "attendees": att, "description": desc}


def current_event(now=None, app=None):
    """The calendar event this call most likely is: overlapping [now-10 min, now+15 min] on the primary calendar.
    In-progress beats upcoming, then one with a Meet/video link, then the nearest start. Declined, cancelled and all-day
    events are skipped. None if there is none or Google isn't available. `app` is accepted for future tie-breaks."""
    if not connected():
        return None
    now = time.time() if now is None else now
    try:
        r = _get(CAL + "calendars/primary/events", {
            "timeMin": _rfc(now - 600), "timeMax": _rfc(now + 900), "singleEvents": "true", "orderBy": "startTime",
            "maxResults": 25})
        best = []
        for ev in (r or {}).get("items") or []:
            if ev.get("status") == "cancelled" or "dateTime" not in (ev.get("start") or {}) or "dateTime" not in (ev.get("end") or {}):
                continue
            if any(a.get("self") and a.get("responseStatus") == "declined" for a in ev.get("attendees") or []):
                continue
            e = _event(ev)
            if e["start"] is None or e["end"] is None or e["end"] <= now - 600 or e["start"] >= now + 900:
                continue
            live = e["start"] <= now < e["end"]
            best.append(((not live, not e["meet"], abs(e["start"] - now)), e))
        return min(best, key=lambda x: x[0])[1] if best else None
    except Exception:
        return None


# ---------------------------------------------------------------- gmail
def _others(emails):
    mine = set(me())
    out = []
    for e in emails or []:
        e = (e or "").strip().lower()
        if "@" in e and e not in mine and e not in out:
            out.append(e)
    return out


def _header(msg, name):
    for h in (msg.get("payload") or {}).get("headers") or []:
        if (h.get("name") or "").lower() == name.lower():
            return h.get("value") or ""
    return ""


def recent_threads(emails, days=30, max_threads=5, cap=1500):
    """Recent Gmail threads with these people (subjects + snippets) as summary context, or ""."""
    who = _others(emails)
    if not who or not connected():
        return ""
    try:
        q = "(" + " OR ".join(f"from:{e} OR to:{e}" for e in who) + f") newer_than:{int(days)}d"
        r = _get(GMAIL + "threads", {"q": q, "maxResults": max_threads})
        lines = []
        for th in ((r or {}).get("threads") or [])[:max_threads]:
            subj = ""
            try:
                t = _get(GMAIL + f"threads/{th['id']}", {"format": "metadata", "metadataHeaders": "Subject"})
                msgs = (t or {}).get("messages") or []
                subj = _header(msgs[0], "Subject") if msgs else ""
            except Exception:
                pass
            snip = " ".join(html.unescape(th.get("snippet") or "").split())
            lines.append(f"- {subj or '(no subject)'}: {snip}" if snip else f"- {subj or '(no subject)'}")
        if not lines:
            return ""
        text = "Recent email threads with the attendees:\n" + "\n".join(lines)
        return text if len(text) <= cap else text[:cap - 1].rstrip() + "…"
    except Exception:
        return ""


def emails_for_names(names, days=180, max_names=6):
    """{name: email} for people seen on a call, from the From: header of recent mail they sent. {} on any failure.
    A full name must match every word of the sender's display name (a first-name hit is not "Ann Lee"). These are
    guesses: the caller may only offer them as suggestions in the company picker, never auto-file on them."""
    if not names or not connected():
        return {}
    mine, out = set(me()), {}
    for name in [n for n in names if n and n.strip()][:max_names]:
        name = name.strip()
        try:
            r = _get(GMAIL + "messages", {"q": f'from:"{name}" newer_than:{int(days)}d', "maxResults": 3})
            for m in (r or {}).get("messages") or []:
                msg = _get(GMAIL + f"messages/{m['id']}", {"format": "metadata", "metadataHeaders": "From"})
                disp, addr = email.utils.parseaddr(_header(msg or {}, "From"))
                addr = addr.lower()
                words = (disp or addr).lower().replace(".", " ").replace("@", " ").split()
                if addr and "@" in addr and addr not in mine and all(w in words for w in name.lower().split()):
                    out[name] = addr
                    break
        except Exception:
            continue
    return out
