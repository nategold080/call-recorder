#!/usr/bin/env python3
"""Calendar/CLI/project handoff regressions using temporary calls and mocked services only."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from callrec import cli, core, google, integrations


class CalendarProjectsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="callrec-calendar-projects-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.audio = self.root / "audio"
        self.config = self.root / "config.json"
        self.config.write_text(json.dumps({"audio_dir": str(self.audio), "name": "Tester", "projects": [],
                                           "assist_default": False, "auto_stop": False}))
        env = mock.patch.dict(os.environ, {"CALLREC_CONFIG": str(self.config), "CALLREC_DIR": str(self.audio),
                              "CALLREC_NO_APP": "1", "CALLREC_NO_NOTIFY": "1", "CALLREC_NO_SUMMARY": "1",
                              "CALLREC_NO_GOOGLE": "1", "CALLREC_APP": str(self.root / "absent.app")})
        env.start()
        self.addCleanup(env.stop)
        network = mock.patch.object(google, "_http", side_effect=AssertionError("real Google access forbidden"))
        network.start()
        self.addCleanup(network.stop)
        self.event = {"id": "event-one", "title": "Roadmap Review", "start": 1796000000, "end": 1796001800,
                      "meet": "https://meet.google.com/example", "attendees": [
                          {"name": "Tester", "email": "tester@example.org", "self": True},
                          {"name": "Friend", "email": "friend@example.com", "self": False}]}

    def project(self, name):
        path = self.root / name
        path.mkdir()
        return integrations.init_project(str(path), name=name, domains=["example.com"])

    def call(self, sid="2026-11-30-120000", **updates):
        path = self.audio / sid
        path.mkdir(parents=True)
        values = {"started": 1796000000, "status": "done", "source": "recorded", "key": "personal",
                  "duration": 30, "event": self.event,
                  "segments": [{"n": 1, "started": 1796000000, "stopped": 1796000030, "seconds": 30}]}
        values.update(updates)
        core.meta(sid, **values)
        (path / "transcript.md").write_text("# Call\n\n## Summary\n\n- Agreed on a roadmap.\n\n## Transcript\n\n"
                                           "[00:00:01] **Tester:** Public words.\n\n"
                                           "[00:00:02] **Tester** _(muted)_: Private aside.\n")
        (path / "summary.md").write_text("### Summary\n- Agreed on a roadmap.\n")
        return sid

    def output(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.main(list(args))
        return out.getvalue()

    def test_meetings_json_reports_recorded_call_ids(self):
        sid = self.call()
        future = dict(self.event, id="future", title="Planning", start=1796086400, end=1796088200)
        with mock.patch.object(google, "connected", return_value=True), \
             mock.patch.object(google, "meetings", return_value=[self.event, future]) as listing:
            data = json.loads(self.output("meetings", "--days", "3", "--json"))
        listing.assert_called_once_with(days=3, now=None)
        self.assertTrue(data["connected"])
        self.assertEqual(data["meetings"][0]["call_ids"], [sid])
        self.assertTrue(data["meetings"][0]["recorded"])
        self.assertFalse(data["meetings"][1]["recorded"])
        self.assertEqual(data["meetings"][0]["attendees"], self.event["attendees"])

    def test_disconnected_and_invalid_days(self):
        self.assertEqual(json.loads(self.output("meetings", "--json")), {"connected": False, "meetings": []})
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as err:
            self.output("meetings", "--days", "0")
        self.assertEqual(err.exception.code, 2)

    def test_normal_start_links_event_even_with_explicit_personal_target(self):
        with mock.patch.object(core, "recording", return_value=None), \
             mock.patch.object(cli, "launch", return_value=(123456, "mock")), \
             mock.patch.object(cli, "assist_hook"), \
             mock.patch.object(google, "connected", return_value=True), \
             mock.patch.object(google, "current_event", return_value=self.event):
            sid = cli.start("personal", quiet=True, watch_end=False)
        self.assertEqual(core.meta(sid)["event"], self.event)
        self.assertEqual(core.meta(sid)["key"], "personal")

    def test_explicit_event_start_links_selected_meeting(self):
        with mock.patch.object(core, "recording", return_value=None), \
             mock.patch.object(cli, "launch", return_value=(123456, "mock")), \
             mock.patch.object(cli, "assist_hook"), \
             mock.patch.object(google, "event", return_value=self.event) as get_event, \
             mock.patch.object(google, "current_event", side_effect=AssertionError("must keep selected event")):
            self.output("start", "--event", "event-one", "--quiet")
        get_event.assert_called_once_with("event-one")
        self.assertEqual(core.meta(core.sessions()[0])["event"]["id"], "event-one")

    def test_unavailable_event_does_not_launch_recorder(self):
        with mock.patch.object(core, "recording", return_value=None), \
             mock.patch.object(cli, "launch") as launch, \
             mock.patch.object(google, "event", return_value=None), self.assertRaises(SystemExit):
            cli.start(event_id="missing", quiet=True)
        launch.assert_not_called()
        self.assertEqual(core.sessions(), [])
        with mock.patch.object(cli, "start") as start, self.assertRaises(SystemExit):
            self.output("start", "--event", "--quiet")
        start.assert_not_called()

    def test_project_init_and_json_listing(self):
        path = self.root / "my-project"
        path.mkdir()
        out = self.output("projects", "init", str(path), "--name", "demo", "--notes-dir", "calls",
                          "--email", "friend@gmail.com", "--title-keyword", "Roadmap", "--no-input")
        manifest = json.loads((path / ".callrecorder.json").read_text())
        self.assertEqual(manifest["match"]["emails"], ["friend@gmail.com"])
        self.assertNotIn("file", manifest)
        self.assertIn("read calls/INDEX.md", out)
        listed = json.loads(self.output("projects", "list", "--json"))
        self.assertEqual(listed[0]["target"], "demo")
        self.assertEqual(listed[0]["notes_dir"], "calls")
        event = dict(self.event, attendees=[{"email": "friend@gmail.com"}])
        self.assertEqual(cli.candidates(event)[1]["integration"], "demo")

    def test_reassignment_writes_new_notes_and_retains_previous_copy(self):
        first, second = self.project("first"), self.project("second")
        sid = self.call()
        self.output("file", sid, first.name)
        original = Path(first.path) / core.meta(sid)["filed"]
        first_text = original.read_text()
        out = self.output("file", sid, second.name)
        moved = Path(second.path) / core.meta(sid)["filed"]
        self.assertTrue(moved.is_file())
        self.assertEqual(original.read_text(), first_text)
        self.assertIn("Previous copy remains", out)
        self.assertIn("Roadmap Review", moved.read_text())
        self.assertIn("Public words.", moved.read_text())
        self.assertNotIn("Private aside.", moved.read_text())
        self.assertIn("tester@example.org", moved.read_text())
        self.output("file", sid, "personal")
        self.assertIsNone(core.meta(sid)["filed"])
        self.assertTrue(original.exists() and moved.exists())

    def test_failed_reassignment_preserves_previous_target(self):
        first, second = self.project("first"), self.project("second")
        sid = self.call()
        self.output("file", sid, first.name)
        before = core.meta(sid)
        with mock.patch.object(integrations.Integration, "file", side_effect=RuntimeError("cannot write notes")), \
             self.assertRaises(SystemExit):
            self.output("file", sid, second.name)
        self.assertEqual(core.meta(sid)["integration"], before["integration"])
        self.assertEqual(core.meta(sid)["filed"], before["filed"])

    def test_resumed_processing_updates_same_note_and_index_entry(self):
        project = self.project("demo")
        sid = self.call()
        self.output("file", sid, project.name)
        filename = core.meta(sid)["filed"]
        with mock.patch.object(core, "recording", return_value=None), \
             mock.patch.object(cli, "launch", return_value=(123456, "mock")), mock.patch.object(cli, "assist_hook"):
            cli.resume(sid, quiet=True)
        self.assertTrue(core.meta(sid)["refile"])
        core.state(recording=None)
        with mock.patch.object(cli, "segment_lines", return_value=([(1, 3, "Tester", "Continued discussion.")], False, True, 10)), \
             mock.patch.object(cli.participants, "collect", return_value=[]), \
             mock.patch.object(cli.tr, "summarize", return_value="### Summary\n- Continued discussion."), \
             mock.patch.object(cli.tr, "compress"), mock.patch.object(core, "menubar_running", return_value=True):
            cli.process(sid)
        self.assertEqual(core.meta(sid)["filed"], filename)
        self.assertFalse(core.meta(sid)["refile"])
        self.assertIn("Continued discussion.", (Path(project.path) / filename).read_text())
        index = (Path(project.path) / "calls" / "INDEX.md").read_text()
        self.assertEqual(index.count(Path(filename).name), 1)

    def test_summary_and_name_matching_never_fetch_email(self):
        self.assertFalse(hasattr(google, "recent_threads"))
        self.assertFalse(hasattr(google, "emails_for_names"))
        with mock.patch.object(google, "_get", side_effect=AssertionError("summary must not fetch Google data")):
            text = cli.background("fake", {"event": self.event})
        self.assertIn("Calendar event: Roadmap Review", text)
        self.assertEqual(google.SCOPES, ("https://www.googleapis.com/auth/calendar.readonly",))


if __name__ == "__main__":
    unittest.main()
