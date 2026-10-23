#!/usr/bin/env python3
"""Tests for callrec/google.py with canned Calendar / Gmail responses (no network, no real token).

  python3 tests/test_google.py"""
import json, os, shutil, sys, tempfile, time
from datetime import datetime, timezone

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
TMP = tempfile.mkdtemp(prefix="callrec-google-")
os.environ["CALLREC_CONFIG"] = os.path.join(TMP, "config.json")
os.environ.pop("CALLREC_NO_GOOGLE", None)
from callrec import google  # noqa: E402

FAILS = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        FAILS.append(name)


def rfc(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


NOW = 1792760400.0  # fixed clock
calls = []
ROUTES = {}


def fake_http(url, params=None, data=None, headers=None):
    calls.append((url, params, data, headers))
    for prefix, resp in ROUTES.items():
        if url.startswith(prefix) or url.endswith(prefix):
            r = resp(url, params, data) if callable(resp) else resp
            if isinstance(r, Exception):
                raise r
            return r
    raise RuntimeError("no route for " + url)


google._http = fake_http
ROUTES["oauth2.googleapis.com/token"] = {"access_token": "AT1", "expires_in": 3600}

# ---- not connected: everything degrades quietly
check("not connected -> connected() False", google.connected() is False)
check("not connected -> current_event None", google.current_event(NOW) is None)
check("not connected -> recent_threads ''", google.recent_threads(["a@acme.com"]) == "")
check("not connected -> emails_for_names {}", google.emails_for_names(["Ann Lee"]) == {})
check("not connected -> no HTTP at all", calls == [])

# ---- connected: token file + my emails in config
json.dump({"client_id": "cid", "client_secret": "sec", "token_uri": "https://oauth2.googleapis.com/token",
           "refresh_token": "RT", "scope": " ".join(google.SCOPES)}, open(google.token_path(), "w"))
json.dump({"my_emails": ["Nate@Example.com"]}, open(os.environ["CALLREC_CONFIG"], "w"))
check("token file -> connected", google.connected())
check("me() lower-cases my_emails", google.me() == ["nate@example.com"])

# token refresh caching
calls.clear()
t1, t2 = google.access_token(), google.access_token()
check("access token refreshed once, then cached", t1 == t2 == "AT1"
      and sum(1 for c in calls if "token" in c[0]) == 1 and calls[0][2]["grant_type"] == "refresh_token")
google._cache["exp"] = time.time() + 30  # within a minute of expiry -> refresh again
ROUTES["oauth2.googleapis.com/token"] = {"access_token": "AT2", "expires_in": 3600}
check("near-expiry token is refreshed", google.access_token() == "AT2")


# ---- calendar choice
def ev(id_, start, end, meet=False, declined=False, all_day=False, attendees=None, status="confirmed", conf=False):
    e = {"id": id_, "summary": f"Event {id_}", "status": status}
    if all_day:
        e["start"], e["end"] = {"date": "2026-10-23"}, {"date": "2026-10-24"}
    else:
        e["start"], e["end"] = {"dateTime": rfc(start)}, {"dateTime": rfc(end)}
    if meet:
        e["hangoutLink"] = f"https://meet.google.com/{id_}"
    if conf:
        e["conferenceData"] = {"entryPoints": [{"entryPointType": "phone", "uri": "tel:+1"},
                                               {"entryPointType": "video", "uri": f"https://zoom.us/j/{id_}"}]}
    att = list(attendees or [])
    att.append({"email": "nate@example.com", "self": True, "responseStatus": "declined" if declined else "accepted"})
    e["attendees"] = att
    return e


def cal(items):
    ROUTES["calendars/primary/events"] = {"items": items}


cal([ev("upcoming", NOW + 300, NOW + 2100, meet=True), ev("live", NOW - 600, NOW + 1200)])
check("in-progress beats upcoming (even one with a Meet link)", (google.current_event(NOW) or {}).get("id") == "live")
cal([ev("plain", NOW - 300, NOW + 1500), ev("withmeet", NOW - 120, NOW + 1500, meet=True)])
check("among in-progress, the one with a Meet link wins", (google.current_event(NOW) or {}).get("id") == "withmeet")
cal([ev("far", NOW + 800, NOW + 2000), ev("near", NOW + 120, NOW + 2000)])
check("among upcoming, nearest start wins", (google.current_event(NOW) or {}).get("id") == "near")
cal([ev("no", NOW - 300, NOW + 1500, declined=True), ev("day", 0, 0, all_day=True),
     ev("gone", NOW - 300, NOW + 1500, status="cancelled")])
check("declined, all-day and cancelled events skipped -> None", google.current_event(NOW) is None)
cal([])
check("no events -> None", google.current_event(NOW) is None)
cal([ev("z", NOW - 60, NOW + 1800, conf=True, attendees=[
    {"email": "Ann@Acme.com", "displayName": "Ann Lee", "responseStatus": "accepted"},
    {"email": "room-1@resource.calendar.google.com", "displayName": "Room 1", "resource": True},
    {"email": "bob@acme.com"}])])
e = google.current_event(NOW)
check("event fields: title, start/end epoch, video link from conferenceData",
      e and e["title"] == "Event z" and abs(e["start"] - (NOW - 60)) < 1 and e["meet"] == "https://zoom.us/j/z")
check("attendees parsed: emails lower-cased, names kept, self flagged, resource rooms dropped",
      e and e["attendees"] == [{"email": "ann@acme.com", "name": "Ann Lee", "self": False},
                               {"email": "bob@acme.com", "name": "", "self": False},
                               {"email": "nate@example.com", "name": "", "self": True}])
q = [c for c in calls if "events" in c[0]][-1][1]
check("calendar query window is [now-10 min, now+15 min], single events", q["timeMin"] == rfc(NOW - 600)
      and q["timeMax"] == rfc(NOW + 900) and q["singleEvents"] == "true")
check("bearer token sent", [c for c in calls if "events" in c[0]][-1][3] == {"Authorization": "Bearer AT2"})
ROUTES["calendars/primary/events"] = RuntimeError("HTTP 500")
check("calendar HTTP error -> None", google.current_event(NOW) is None)

# ---- gmail threads
ROUTES[google.GMAIL + "threads/"] = lambda u, p, d: {"messages": [{"payload": {"headers": [
    {"name": "Subject", "value": "Re: Quote for " + u.rsplit("/", 1)[1]}]}}]}
ROUTES[google.GMAIL + "threads"] = {"threads": [{"id": "t1", "snippet": "Thanks &amp; see you   Thursday"},
                                                 {"id": "t2", "snippet": "Here is the rent roll"}]}
calls.clear()
txt = google.recent_threads(["ann@acme.com", "NATE@example.com", "ann@acme.com"])
check("recent_threads formats subject: snippet lines (entities unescaped)",
      txt == "Recent email threads with the attendees:\n- Re: Quote for t1: Thanks & see you Thursday\n- Re: Quote for t2: Here is the rent roll")
lq = [c for c in calls if c[0] == google.GMAIL + "threads"][0][1]
check("my own address excluded from the query, duplicates collapsed",
      "nate@example.com" not in lq["q"] and lq["q"].count("ann@acme.com") == 2 and "newer_than:30d" in lq["q"])
check("only my own address -> '' and no request", google.recent_threads(["nate@example.com"]) == "")
ROUTES[google.GMAIL + "threads"] = {"threads": [{"id": f"x{i}", "snippet": "word " * 200} for i in range(5)]}
big = google.recent_threads(["ann@acme.com"])
check("recent_threads capped at 1500 chars", 0 < len(big) <= 1500 and big.endswith("…"))
ROUTES[google.GMAIL + "threads"] = {"threads": [{"id": f"y{i}", "snippet": "s"} for i in range(9)]}
check("at most max_threads threads", google.recent_threads(["ann@acme.com"], max_threads=3).count("\n- ") == 3)
ROUTES[google.GMAIL + "threads"] = {}
check("no threads -> ''", google.recent_threads(["ann@acme.com"]) == "")
ROUTES[google.GMAIL + "threads"] = RuntimeError("HTTP 403")
check("gmail HTTP error -> ''", google.recent_threads(["ann@acme.com"]) == "")

# ---- names -> emails
FROM = {"m1": '"Ann Lee" <Ann@Acme.com>', "m2": "Someone Else <x@y.com>", "m3": "Bob Ray <bob@beta.io>",
        "m4": "Nate G <nate@example.com>"}
ROUTES[google.GMAIL + "messages/"] = lambda u, p, d: {"payload": {"headers": [{"name": "From", "value": FROM[u.rsplit("/", 1)[1]]}]}}


def msgs(u, p, d):
    if '"Ann Lee"' in p["q"]:
        return {"messages": [{"id": "m2"}, {"id": "m1"}]}
    if '"Bob Ray"' in p["q"]:
        return {"messages": [{"id": "m3"}]}
    if '"Nate G"' in p["q"]:
        return {"messages": [{"id": "m4"}]}
    if '"Ann Smith"' in p["q"] or '"Ann"' in p["q"]:
        return {"messages": [{"id": "m1"}]}
    if '"Boom"' in p["q"]:
        raise RuntimeError("HTTP 500")
    return {}


ROUTES[google.GMAIL + "messages"] = msgs
got = google.emails_for_names(["Ann Lee", "Bob Ray", "Nobody Here", "Nate G", "Boom"])
check("emails_for_names: From: matched on the name, own address and errors skipped",
      got == {"Ann Lee": "ann@acme.com", "Bob Ray": "bob@beta.io"})
check("emails_for_names: a full name needs every word in the sender's name (Ann Smith is not Ann Lee)",
      google.emails_for_names(["Ann Smith"]) == {} and google.emails_for_names(["Ann"]) == {"Ann": "ann@acme.com"})
check("emails_for_names respects max_names", len(google.emails_for_names(["Ann Lee", "Bob Ray"], max_names=1)) == 1)

# ---- CALLREC_NO_GOOGLE and a failing token refresh
os.environ["CALLREC_NO_GOOGLE"] = "1"
calls.clear()
check("CALLREC_NO_GOOGLE disables everything", not google.connected() and google.current_event(NOW) is None
      and google.recent_threads(["ann@acme.com"]) == "" and calls == [])
del os.environ["CALLREC_NO_GOOGLE"]
google._cache.update(token=None, exp=0)
ROUTES["oauth2.googleapis.com/token"] = RuntimeError("invalid_grant")
cal([ev("live", NOW - 600, NOW + 1200)])
check("refresh failure -> None, not an exception", google.access_token() is None and google.current_event(NOW) is None)
st = google.status()
check("status reports connection, emails, scopes", st["connected"] and st["emails"] == ["nate@example.com"]
      and len(st["scopes"]) == 2)
google.disconnect()
check("disconnect removes the token", not os.path.exists(google.token_path()) and not google.connected())

shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{'ALL PASSED' if not FAILS else str(len(FAILS)) + ' FAILED'}")
sys.exit(1 if FAILS else 0)
