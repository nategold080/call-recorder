"""Standalone read-only Google Calendar access for the call recorder.

  callrec google connect [--credentials ~/Downloads/client_secret_XXX.json]   # one-time browser login
  callrec google status | disconnect

The OAuth client is built in: callrec/google_client.json, Nate's Desktop-app client for project call-recorder-516321.
It is published (unverified), so any Google account can connect after clicking through Google's unverified-app screen.
A desktop client's secret is not confidential by Google's design. Override it with --credentials <client_secret.json>
from your own Google Cloud project; that path is then saved in the config as "google_credentials". Only the read-only
calendar.readonly scope is requested. Existing tokens with additional scopes remain usable.
The refresh token is saved next to the config as google_token.json (mode 0600) and never leaves this Mac.

Every read function degrades quietly: when Google isn't connected, CALLREC_NO_GOOGLE is set, or any request fails, it
returns None / [] and the recorder carries on without calendar context. Stdlib only."""
import base64, hashlib, html, http.server, json, os, re, secrets, sys, time, urllib.parse
import urllib.request, webbrowser
from datetime import datetime, timezone

SCOPES = ("https://www.googleapis.com/auth/calendar.readonly",)
CAL = "https://www.googleapis.com/calendar/v3/"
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
    print("Opening the browser to approve read-only Calendar access. If it doesn't open, visit:\n" + url, flush=True)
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
    try:
        v = (_get(CAL + "calendars/primary") or {}).get("id")
        return [v.strip().lower()] if isinstance(v, str) and "@" in v else []
    except Exception:
        return []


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
        dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
        return dt.timestamp() if dt.tzinfo is not None else None
    except (AttributeError, ValueError, TypeError, OverflowError, OSError):
        return None


def _rfc(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _video_url(value):
    if not isinstance(value, str):
        return None
    value = value.strip()
    try:
        url = urllib.parse.urlsplit(value)
        return value if url.scheme.lower() in ("http", "https") and url.hostname else None
    except ValueError:
        return None


def _meet(ev):
    direct = _video_url(ev.get("hangoutLink"))
    if direct:
        return direct
    conf = ev.get("conferenceData")
    points = conf.get("entryPoints") if isinstance(conf, dict) else None
    for p in points if isinstance(points, list) else []:
        if isinstance(p, dict) and p.get("entryPointType") == "video":
            direct = _video_url(p.get("uri"))
            if direct:
                return direct
    for field in ("location", "description"):
        value = ev.get(field)
        if not isinstance(value, str):
            continue
        for match in re.finditer(r"https?://[^\s<>\"']+", html.unescape(value), re.IGNORECASE):
            url = _video_url(match.group().rstrip(".,;)]}"))
            if not url:
                continue
            host = urllib.parse.urlsplit(url).hostname.lower()
            if host == "meet.google.com" or any(host == domain or host.endswith("." + domain)
                                               for domain in ("zoom.us", "zoomgov.com")):
                return url
    return None


def _event(ev):
    """Normalize one timed, non-declined event; malformed entries do not poison a whole page."""
    if not isinstance(ev, dict) or ev.get("status") == "cancelled":
        return None
    event_id, start, end = ev.get("id"), ev.get("start"), ev.get("end")
    if not isinstance(event_id, str) or not event_id or not isinstance(start, dict) or not isinstance(end, dict):
        return None
    start, end = _ts(start.get("dateTime")), _ts(end.get("dateTime"))
    if start is None or end is None or end <= start:
        return None
    attendees = ev.get("attendees") or []
    if not isinstance(attendees, list):
        return None
    if any(isinstance(a, dict) and a.get("self") and a.get("responseStatus") == "declined" for a in attendees):
        return None
    att = []
    for a in attendees:
        if not isinstance(a, dict) or a.get("resource") or not isinstance(a.get("email"), str):
            continue
        email = a["email"].strip().lower()
        if not email:
            continue
        name = a.get("displayName")
        att.append({"email": email, "name": name if isinstance(name, str) else "", "self": bool(a.get("self"))})
    desc = ev.get("description")
    desc = html.unescape(re.sub(r"<[^>]*>", " ", desc if isinstance(desc, str) else ""))
    desc = " ".join(desc.split())[:1200]
    title = ev.get("summary")
    return {"id": event_id, "title": title if isinstance(title, str) else "", "start": start,
            "end": end, "meet": _meet(ev), "attendees": att, "description": desc}


def _calendar_events(start, end):
    """All valid primary-calendar events overlapping a window, including every result page."""
    params = {"timeMin": _rfc(start), "timeMax": _rfc(end), "singleEvents": "true", "orderBy": "startTime",
              "maxResults": 2500}
    events, seen_pages = [], set()
    while True:
        response = _get(CAL + "calendars/primary/events", params)
        if not isinstance(response, dict):
            raise ValueError("invalid calendar response")
        items = response.get("items") or []
        if not isinstance(items, list):
            raise ValueError("invalid calendar items")
        for raw in items:
            e = _event(raw)
            if e and e["end"] > start and e["start"] < end:
                events.append(e)
        page = response.get("nextPageToken")
        if not page:
            break
        if not isinstance(page, str) or page in seen_pages:
            raise ValueError("invalid calendar page token")
        seen_pages.add(page)
        params = dict(params, pageToken=page)
    return sorted(events, key=lambda e: (e["start"], e["end"], e["title"].casefold(), e["id"]))


def meetings(days=7, now=None):
    """Timed events overlapping [now-days*86400, now+days*86400], in deterministic chronological order.
    Each event has id, title, start/end (epoch seconds), meet, attendees and description. [] on unavailable Google."""
    try:
        if not connected():
            return []
        now = time.time() if now is None else float(now)
        span = float(days) * 86400
        return _calendar_events(now - span, now + span) if span > 0 else []
    except Exception:
        return []


def event(event_id):
    """Fetch one valid timed event by ID for an explicit Record click, regardless of its date; None on failure."""
    try:
        if not isinstance(event_id, str) or not event_id.strip() or not connected():
            return None
        return _event(_get(CAL + "calendars/primary/events/" + urllib.parse.quote(event_id, safe="")))
    except Exception:
        return None


def current_event(now=None, app=None):
    """The calendar event this call most likely is: overlapping [now-10 min, now+15 min] on the primary calendar.
    In-progress beats upcoming, then one with a Meet/video link, then the nearest start. Declined, cancelled and all-day
    events are skipped. None if there is none or Google isn't available. `app` is accepted for future tie-breaks."""
    try:
        if not connected():
            return None
        now = time.time() if now is None else float(now)
        events = _calendar_events(now - 600, now + 900)
        return min(events, key=lambda e: (not (e["start"] <= now < e["end"]), not e["meet"],
                                          abs(e["start"] - now), e["start"], e["end"], e["id"])) if events else None
    except Exception:
        return None
