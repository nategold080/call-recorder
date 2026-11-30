#!/usr/bin/env python3
"""Calendar-only Google tests: mocked HTTP/OAuth, temporary config, no real token or browser.

  CALLREC_NO_APP=1 python3 tests/test_google.py
"""
import io
import json
import os
import stat
import sys
import tempfile
import time
import unittest
import urllib.parse
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
from callrec import google  # noqa: E402

NOW = 1792760400.0
CAL_SCOPE = "https://www.googleapis.com/auth/calendar.readonly"
LEGACY_SCOPE = CAL_SCOPE + " https://www.googleapis.com/auth/gmail.readonly"
EVENTS = google.CAL + "calendars/primary/events"
TOKEN = "https://oauth2.googleapis.com/token"


def rfc(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ev(event_id, start=NOW - 60, end=NOW + 1800, **fields):
    return dict({"id": event_id, "summary": "Event " + event_id, "status": "confirmed",
                 "start": {"dateTime": rfc(start)} if isinstance(start, (int, float)) else start,
                 "end": {"dateTime": rfc(end)} if isinstance(end, (int, float)) else end,
                 "attendees": [{"email": "nate@example.com", "self": True, "responseStatus": "accepted"}]}, **fields)


class GoogleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="callrec-google-")
        self.addCleanup(self.tmp.cleanup)
        self.patch(mock.patch.dict(os.environ, {"CALLREC_CONFIG": os.path.join(self.tmp.name, "config.json")}))
        os.environ.pop("CALLREC_NO_GOOGLE", None)
        self.patch(mock.patch.dict(google._cache, {"token": None, "exp": 0.0, "refresh": None}, clear=True))
        self.calls = []
        self.routes = {TOKEN: {"access_token": "AT1", "expires_in": 3600}}
        self.patch(mock.patch.object(google, "_http", side_effect=self.fake_http))
        self.patch(mock.patch.object(google.urllib.request, "urlopen", side_effect=AssertionError("real HTTP forbidden")))
        self.patch(mock.patch.object(google.webbrowser, "open", side_effect=AssertionError("real browser forbidden")))
        self.patch(mock.patch.object(google.http.server, "HTTPServer", side_effect=AssertionError("real server forbidden")))

    def patch(self, patcher):
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def fake_http(self, url, params=None, data=None, headers=None):
        self.calls.append((url, dict(params) if params else params, data, headers))
        response = self.routes.get(url, RuntimeError("no mock route for " + url))
        if callable(response):
            response = response(url, params, data)
        if isinstance(response, Exception):
            raise response
        return response

    def write_json(self, path, value):
        with open(path, "w") as f:
            json.dump(value, f)

    def read_json(self, path):
        with open(path) as f:
            return json.load(f)

    def connected(self, scope=CAL_SCOPE):
        self.write_json(google.token_path(), {"client_id": "cid", "client_secret": "sec", "token_uri": TOKEN,
                                             "refresh_token": "RT", "scope": scope})
        self.write_json(google.config_path(), {"my_emails": ["Nate@Example.com"]})

    def calendar(self, items):
        self.routes[EVENTS] = {"items": items}

    def calendar_calls(self):
        return [c for c in self.calls if c[0] == EVENTS]

    def test_disconnected_and_removed_email_api(self):
        self.assertEqual(google.SCOPES, (CAL_SCOPE,))
        for name in ("GMAIL", "recent_threads", "emails_for_names", "_others", "_header", "email"):
            self.assertFalse(hasattr(google, name), name)
        self.assertFalse(google.connected())
        self.assertIsNone(google.access_token())
        self.assertEqual(google.meetings(now=NOW), [])
        self.assertIsNone(google.current_event(NOW))
        self.assertIsNone(google.event("id"))
        self.assertEqual(self.calls, [])

    def test_legacy_extra_scope_token_remains_functional_and_unchanged(self):
        self.connected(LEGACY_SCOPE)
        before = self.read_json(google.token_path())
        self.calendar([ev("live")])
        self.assertTrue(google.connected())
        self.assertEqual(google.current_event(NOW)["id"], "live")
        self.assertEqual([e["id"] for e in google.meetings(now=NOW)], ["live"])
        self.assertEqual(self.read_json(google.token_path()), before)
        status = google.status()
        self.assertTrue(status["connected"])
        self.assertEqual(status["scopes"], LEGACY_SCOPE.split())
        self.assertEqual(status["emails"], ["nate@example.com"])
        self.assertEqual(self.calls[0][2], {"client_id": "cid", "client_secret": "sec", "refresh_token": "RT",
                                            "grant_type": "refresh_token"})
        self.assertEqual(self.calendar_calls()[0][3], {"Authorization": "Bearer AT1"})
        self.assertTrue(all(url == TOKEN or url.startswith(google.CAL) for url, *_ in self.calls))

    def test_access_token_cache_and_near_expiry_refresh(self):
        self.connected()
        self.assertEqual(google.access_token(), "AT1")
        self.assertEqual(google.access_token(), "AT1")
        self.assertEqual(len(self.calls), 1)
        google._cache["exp"] = time.time() + 30
        self.routes[TOKEN] = {"access_token": "AT2", "expires_in": 3600}
        self.assertEqual(google.access_token(), "AT2")
        self.assertEqual(len(self.calls), 2)

    def test_discovery_uses_only_primary_calendar(self):
        self.connected()
        primary = google.CAL + "calendars/primary"
        self.routes[primary] = {"id": " Nate@Example.com "}
        self.assertEqual(google._discover_emails(), ["nate@example.com"])
        self.assertEqual([c[0] for c in self.calls], [TOKEN, primary])
        for response in ({}, {"id": 42}, {"id": "not-an-email"}, None, [], RuntimeError("403")):
            with self.subTest(response=response):
                self.routes[primary] = response
                self.assertEqual(google._discover_emails(), [])

    def client_file(self, name, client_id, kind="installed"):
        path = os.path.join(self.tmp.name, name)
        self.write_json(path, {kind: {"client_id": client_id, "client_secret": "fake-secret"}})
        return path

    def connect_oauth(self, default_path, credentials_path=None):
        browser_urls = []

        class FakeServer:
            server_port = 34567

            def __init__(self, address, handler):
                self.handler = handler

            def handle_request(self):
                query = urllib.parse.parse_qs(urllib.parse.urlsplit(browser_urls[-1]).query)
                request = SimpleNamespace(path="/?" + urllib.parse.urlencode({"code": "fake-code", "state": query["state"][0]}),
                                          send_response=lambda status: None, end_headers=lambda: None, wfile=io.BytesIO())
                self.handler.do_GET(request)

        self.routes[TOKEN] = {"refresh_token": "new-RT", "access_token": "new-AT", "expires_in": 3600}
        self.routes[google.CAL + "calendars/primary"] = {"id": "Nate@Example.com"}
        output = io.StringIO()
        with mock.patch.object(google, "DEFAULT_CLIENT", default_path), \
                mock.patch.object(google.http.server, "HTTPServer", FakeServer), \
                mock.patch.object(google.webbrowser, "open", side_effect=browser_urls.append), redirect_stdout(output):
            mine = google.connect(credentials_path)
        return mine, urllib.parse.parse_qs(urllib.parse.urlsplit(browser_urls[0]).query), output.getvalue()

    def test_bundled_client_fallback_requests_only_calendar(self):
        # DEFAULT_CLIENT is a fake fixture; never open the real bundled client.
        default = self.client_file("bundled-fixture.json", "bundled-id")
        self.write_json(google.config_path(), {"keep": "other setting"})
        mine, query, output = self.connect_oauth(default)
        self.assertEqual(mine, ["nate@example.com"])
        self.assertEqual(query["client_id"], ["bundled-id"])
        self.assertEqual(query["scope"], [CAL_SCOPE])
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertIn("read-only Calendar access", output)
        self.assertNotIn("Gmail", output)
        self.assertEqual(self.read_json(google.config_path()), {"keep": "other setting", "my_emails": mine})
        token = self.read_json(google.token_path())
        self.assertEqual((token["client_id"], token["scope"]), ("bundled-id", CAL_SCOPE))
        self.assertEqual(stat.S_IMODE(os.stat(google.token_path()).st_mode), 0o600)
        self.assertTrue(all(url == TOKEN or url == google.CAL + "calendars/primary" for url, *_ in self.calls))

    def test_credentials_override_wins_and_is_reused(self):
        default = self.client_file("bundled-fixture.json", "bundled-id")
        override = self.client_file("custom-fixture.json", "custom-id", kind="web")
        self.write_json(google.config_path(), {"google_credentials": default, "keep": True})
        for explicit in (override, None):
            with self.subTest(explicit=explicit):
                _, query, _ = self.connect_oauth(default, explicit)
                self.assertEqual(query["client_id"], ["custom-id"])
                self.assertEqual(query["scope"], [CAL_SCOPE])
                cfg = self.read_json(google.config_path())
                self.assertEqual(cfg["google_credentials"], override)
                self.assertTrue(cfg["keep"])
                self.assertEqual(self.read_json(google.token_path())["client_id"], "custom-id")

    def test_meetings_pagination_sort_and_exact_seven_day_window(self):
        self.connected()
        lower, upper = NOW - 7 * 86400, NOW + 7 * 86400
        first = [ev("future", NOW + 86400, NOW + 90000), ev("past", NOW - 86400, NOW - 80000),
                 ev("overlap", lower - 100, lower + 100), ev("too-old", lower - 100, lower),
                 ev("too-new", upper, upper + 100)]
        second = [ev("z", summary="Same"), ev("a", summary="Same")]
        self.routes[EVENTS] = lambda u, p, d: ({"items": first, "nextPageToken": "page-2"}
                                              if not p.get("pageToken") else {"items": second})
        meetings = google.meetings(now=NOW)
        self.assertEqual([e["id"] for e in meetings], ["overlap", "past", "a", "z", "future"])
        requests = self.calendar_calls()
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[0][1], {"timeMin": rfc(lower), "timeMax": rfc(upper), "singleEvents": "true",
                                          "orderBy": "startTime", "maxResults": 2500})
        self.assertEqual(requests[1][1], dict(requests[0][1], pageToken="page-2"))
        first.reverse()
        second.reverse()
        self.assertEqual(google.meetings(now=NOW), meetings)

    def test_meetings_custom_days_default_clock_and_invalid_windows(self):
        self.connected()
        self.calendar([ev("live")])
        with mock.patch.object(google.time, "time", return_value=NOW):
            self.assertEqual(google.meetings(days=2)[0]["id"], "live")
        query = self.calendar_calls()[0][1]
        self.assertEqual((query["timeMin"], query["timeMax"]), (rfc(NOW - 2 * 86400), rfc(NOW + 2 * 86400)))
        self.calls.clear()
        for days, now in ((0, NOW), (-1, NOW), (None, NOW), (float("inf"), NOW), (float("nan"), NOW),
                          (1, "invalid"), (1, float("nan"))):
            with self.subTest(days=days, now=now):
                self.assertEqual(google.meetings(days=days, now=now), [])
        self.assertEqual(self.calls, [])

    def test_invalid_events_do_not_hide_valid_entries(self):
        self.connected()
        bad = [None, [], "wrong", {}, ev("cancelled", status="cancelled"),
               ev("declined", attendees=[{"self": True, "responseStatus": "declined"}]),
               ev("day", start={"date": "2026-10-23"}, end={"date": "2026-10-24"}),
               ev("bad-start", start={"dateTime": "not-a-date"}), ev("no-end", end=None),
               ev("bad-attendees", attendees={"email": "a@example.com"}),
               ev("naive", start={"dateTime": "2026-10-23T10:00:00"}),
               ev("backwards", NOW + 100, NOW - 100), ev("empty", NOW, NOW), dict(ev("missing-id"), id=None)]
        self.calendar(bad + [ev("valid")])
        self.assertEqual([e["id"] for e in google.meetings(now=NOW)], ["valid"])
        self.assertEqual(google.current_event(NOW)["id"], "valid")

    def test_normalized_event_contract_and_description(self):
        self.connected()
        raw = ev("details", attendees=[
            {"email": " Ann@Acme.com ", "displayName": "Ann Lee", "responseStatus": "declined"},
            {"email": "room@resource.calendar.google.com", "resource": True}, None, {"email": 42},
            {"email": ""}, {"email": "bob@acme.com"}, {"email": "Nate@Example.com", "self": True}],
            description="<p>Agenda &amp; notes</p>\n<b>Second topic</b>")
        self.routes[EVENTS + "/details"] = raw
        self.assertEqual(google.event("details"), {
            "id": "details", "title": "Event details", "start": NOW - 60, "end": NOW + 1800, "meet": None,
            "description": "Agenda & notes Second topic", "attendees": [
                {"email": "ann@acme.com", "name": "Ann Lee", "self": False},
                {"email": "bob@acme.com", "name": "", "self": False},
                {"email": "nate@example.com", "name": "", "self": True}]})
        raw["description"] = "long " * 500
        self.assertEqual(len(google.event("details")["description"]), 1200)
        raw.update(description=[], summary=None, conferenceData=["bad"], location=42)
        result = google.event("details")
        self.assertEqual((result["title"], result["description"], result["meet"]), ("", "", None))
        raw["start"] = {"dateTime": datetime.fromtimestamp(NOW - 60, timezone(timedelta(hours=-4))).isoformat()}
        self.assertEqual(google.event("details")["start"], NOW - 60)

    def test_meet_and_zoom_links_and_fallback_precedence(self):
        self.connected()
        meet = "https://meet.google.com/abc-defg-hij"
        zoom = "https://us02web.zoom.us/j/123?pwd=secret&from=calendar"
        video = {"entryPoints": [None, {"entryPointType": "phone", "uri": "tel:+1"},
                                  {"entryPointType": "video", "uri": zoom}]}
        cases = [({"hangoutLink": meet, "conferenceData": video}, meet),
                 ({"conferenceData": video, "location": meet}, zoom),
                 ({"location": "Join Zoom: (" + zoom + ").", "description": meet}, zoom),
                 ({"description": '<p><a href="' + zoom.replace("&", "&amp;") + '">Join</a></p>'}, zoom),
                 ({"description": "Join " + meet + "."}, meet),
                 ({"location": "https://zoom.us.evil.example/j/1 https://example.com/", "description": meet}, meet),
                 ({"location": "https://agency.zoomgov.com/j/123"}, "https://agency.zoomgov.com/j/123"),
                 ({"hangoutLink": "javascript:bad", "conferenceData": {"entryPoints": "invalid"},
                   "description": meet}, meet),
                 ({"conferenceData": {"entryPoints": [{"entryPointType": "video", "uri": "https://video.example/join"}]}},
                  "https://video.example/join"), ({"location": "Room", "description": "No link"}, None)]
        for fields, expected in cases:
            with self.subTest(fields=fields):
                self.routes[EVENTS + "/link"] = ev("link", **fields)
                self.assertEqual(google.event("link")["meet"], expected)

    def test_current_event_prefers_live_then_video_then_nearest(self):
        self.connected()
        cases = [([ev("upcoming", NOW + 300, NOW + 2100, hangoutLink="https://meet.google.com/upcoming"),
                   ev("live", NOW - 600, NOW + 1200)], "live"),
                 ([ev("plain", NOW - 300, NOW + 1500),
                   ev("video", NOW - 400, NOW + 1500, location="https://zoom.us/j/123")], "video"),
                 ([ev("far", NOW + 800, NOW + 2000), ev("near", NOW + 120, NOW + 2000)], "near"),
                 ([ev("ended", NOW - 1800, NOW - 599)], "ended"),
                 ([ev("too-old", NOW - 1800, NOW - 600), ev("too-new", NOW + 900, NOW + 1200)], None),
                 ([ev("z"), ev("a")], "a"), ([], None)]
        for items, expected in cases:
            with self.subTest(expected=expected):
                self.calendar(items)
                self.assertEqual((google.current_event(NOW, app="Zoom") or {}).get("id"), expected)
        query = self.calendar_calls()[-1][1]
        self.assertEqual((query["timeMin"], query["timeMax"]), (rfc(NOW - 600), rfc(NOW + 900)))

    def test_current_event_checks_later_pages(self):
        self.connected()
        self.routes[EVENTS] = lambda u, p, d: ({"items": [ev("upcoming", NOW + 60, NOW + 1200)], "nextPageToken": "2"}
                                              if not p.get("pageToken") else {"items": [ev("live")]})
        self.assertEqual(google.current_event(NOW)["id"], "live")
        self.assertEqual(len(self.calendar_calls()), 2)

    def test_event_fetches_encoded_id_without_time_restriction(self):
        self.connected()
        event_id = "recurring/id?date=foo"
        url = EVENTS + "/" + urllib.parse.quote(event_id, safe="")
        self.routes[url] = ev(event_id, NOW + 90 * 86400, NOW + 90 * 86400 + 1800)
        self.assertEqual(google.event(event_id)["id"], event_id)
        self.assertEqual(self.calls[-1][:2], (url, None))
        self.calls.clear()
        for invalid in (None, "", "  ", 42):
            self.assertIsNone(google.event(invalid))
        self.assertEqual(self.calls, [])

    def test_event_rejects_invalid_cancelled_declined_and_all_day(self):
        self.connected()
        for response in (None, [], {}, ev("id", status="cancelled"),
                         ev("id", attendees=[{"self": True, "responseStatus": "declined"}]),
                         ev("id", start={"date": "2026-10-23"}, end={"date": "2026-10-24"}),
                         ev("id", end={"dateTime": "broken"}), RuntimeError("404")):
            with self.subTest(response=response):
                self.routes[EVENTS + "/id"] = response
                self.assertIsNone(google.event("id"))

    def test_failed_or_malformed_list_responses_are_quiet(self):
        self.connected()
        for response in (RuntimeError("503"), None, [], "invalid", {"items": "invalid"}, {"nextPageToken": 42}):
            with self.subTest(response=response):
                self.routes[EVENTS] = response
                self.assertEqual(google.meetings(now=NOW), [])
                self.assertIsNone(google.current_event(NOW))
        self.routes[EVENTS] = {"items": [ev("live")], "nextPageToken": "repeated"}
        self.calls.clear()
        self.assertEqual(google.meetings(now=NOW), [])
        self.assertEqual(len(self.calendar_calls()), 2)
        self.routes[EVENTS] = lambda u, p, d: ({"items": [ev("live")], "nextPageToken": "2"}
                                              if not p.get("pageToken") else RuntimeError("page 2 failed"))
        self.assertEqual(google.meetings(now=NOW), [])
        self.assertIsNone(google.current_event(NOW))

    def test_disabled_and_failed_refresh_are_quiet(self):
        self.connected()
        self.calendar([ev("live")])
        with mock.patch.dict(os.environ, {"CALLREC_NO_GOOGLE": "1"}):
            self.assertFalse(google.connected())
            self.assertIsNone(google.access_token())
            self.assertEqual(google.meetings(now=NOW), [])
            self.assertIsNone(google.current_event(NOW))
            self.assertIsNone(google.event("live"))
            self.assertEqual(self.calls, [])
        self.routes[TOKEN] = RuntimeError("invalid_grant")
        self.assertIsNone(google.access_token())
        self.assertEqual(google.meetings(now=NOW), [])
        self.assertIsNone(google.current_event(NOW))
        self.assertIsNone(google.event("live"))

    def test_disconnect_removes_only_temporary_token(self):
        self.connected()
        google.access_token()
        with redirect_stdout(io.StringIO()):
            google.disconnect()
        self.assertFalse(os.path.exists(google.token_path()))
        self.assertFalse(google.connected())
        self.assertEqual(google._cache, {"token": None, "exp": 0.0, "refresh": None})
        self.assertTrue(os.path.exists(google.config_path()))


if __name__ == "__main__":
    unittest.main(verbosity=2)
