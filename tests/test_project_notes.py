#!/usr/bin/env python3
"""Zero-code project notes, using synthetic call content and temporary config only.

CALLREC_NO_APP=1 /opt/homebrew/opt/python@3.14/bin/python3.14 tests/test_project_notes.py
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from callrec import core, integrations  # noqa: E402
from callrec import transcript as tr  # noqa: E402


def frontmatter(path):
    text = Path(path).read_text()
    front = text.split("---\n", 2)[1]
    return {key: json.loads(value) for line in front.splitlines() if (key := line.partition(":")[0])
            for value in [line.partition(":")[2]]}


class ProjectNotesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="callrec-project-notes-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.env = mock.patch.dict(os.environ, {
            "CALLREC_CONFIG": str(self.root / "config.json"), "CALLREC_DIR": str(self.root / "library"),
            "CALLREC_NO_APP": "1", "CALLREC_NO_GOOGLE": "1", "CALLREC_NO_NOTIFY": "1",
            "CALLREC_NO_SUMMARY": "1", "CALLREC_APP": str(self.root / "none.app"),
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        self.shareable = self.root / "hub.md"
        self.shareable.write_text("[00:00:01] **Alex:** The shared synthetic transcript.\n")
        self.raw_meta = self.root / "private.json"
        self.raw_meta.write_text('{"private": "NEVER READ THIS METADATA"}')

    def project(self, name="Acme", **options):
        return integrations.init_project(self.root / f"project-{len(core.cfg()['projects'])}", name=name, **options)

    def payload(self, call_id="2026-11-30-140000", **extra):
        started = datetime.strptime(call_id, "%Y-%m-%d-%H%M%S").astimezone()
        p = {"id": call_id, "date": started.isoformat(), "started": started.timestamp(), "duration": 95.5,
             "meeting_title": "Weekly review", "label": "Project label is not the meeting title",
             "summary": "Reviewed the synthetic launch plan.\n\n- Send the draft on Friday.",
             "attendees": [{"name": "Alex", "email": "alex@example.org", "self": True},
                           {"name": "Sam", "email": "sam@acme.test"}, {"name": "Taylor"}],
             "event_id": "synthetic-event", "ref": None}
        p.update(extra)
        return p

    def file(self, project, payload=None):
        return project.file(str(self.shareable), str(self.raw_meta), payload or self.payload())

    def test_init_minimal_manifest_defaults_and_registration(self):
        path = self.root / "demo"
        project = integrations.init_project(path)
        self.assertTrue(project.builtin)
        self.assertEqual(project.name, "demo")
        self.assertEqual(json.loads((path / integrations.MANIFEST).read_text()), {"name": "demo", "notes_dir": "calls"})
        self.assertEqual(core.cfg()["projects"], [str(path)])
        self.assertTrue(integrations.by_name("demo").builtin)
        self.assertEqual(integrations.resolve("demo"), ("demo", "demo", "demo"))

    def test_init_matching_options_and_custom_notes_path(self):
        project = self.project(notes_dir="docs/calls", domains=("acme.test",),
                               title_keywords=("launch",), emails=("friend@gmail.com",))
        manifest = json.loads((Path(project.path) / integrations.MANIFEST).read_text())
        self.assertEqual(manifest["match"], {"domains": ["acme.test"], "title_keywords": ["launch"],
                                              "emails": ["friend@gmail.com"]})
        ref = self.file(project)["ref"]
        self.assertTrue(ref.startswith("docs/calls/"))
        self.assertTrue((Path(project.path) / ref).is_file())

    def test_init_refuses_existing_manifest_including_broken_symlink(self):
        project = self.project()
        manifest = Path(project.path) / integrations.MANIFEST
        before = manifest.read_bytes()
        with self.assertRaises(FileExistsError):
            integrations.init_project(project.path, name="Changed")
        self.assertEqual(manifest.read_bytes(), before)
        path = self.root / "broken"
        path.mkdir()
        (path / integrations.MANIFEST).symlink_to(self.root / "missing")
        with self.assertRaises(FileExistsError):
            integrations.init_project(path)
        self.assertEqual(core.cfg()["projects"], [project.path])

    def test_init_validates_names_and_notes_containment(self):
        for name in ("", "  ", "team:target", 123, "personal", "PRIVATE", " local ", "skip", "none"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                integrations.init_project(self.root / "invalid-name", name=name)
        for directory in ("", "../outside", str(self.root / "outside")):
            with self.subTest(notes_dir=directory), self.assertRaises(ValueError):
                integrations.init_project(self.root / "invalid-dir", notes_dir=directory)
        self.assertFalse((self.root / "invalid-name").exists())
        self.assertFalse((self.root / "invalid-dir").exists())
        self.assertEqual(core.cfg()["projects"], [])

    def test_init_preflights_duplicate_registered_name(self):
        original = self.project()
        duplicate = self.root / "duplicate"
        with self.assertRaisesRegex(ValueError, "already registered"):
            integrations.init_project(duplicate, name=original.name)
        self.assertFalse(duplicate.exists())
        self.assertEqual(core.cfg()["projects"], [original.path])

    def test_init_rejects_existing_symlink_parent_escape(self):
        outside = self.root / "outside"
        outside.mkdir()
        path = self.root / "project"
        path.mkdir()
        (path / "docs").symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "inside the project"):
            integrations.init_project(path, notes_dir="docs/calls")
        self.assertFalse((path / integrations.MANIFEST).exists())
        self.assertEqual(list(outside.iterdir()), [])

    def test_plain_name_resolves_and_picker_suggests_once(self):
        project = self.project(domains=("acme.test", "subsidiary.test"), title_keywords=("launch",))
        self.assertEqual(integrations.resolve("Acme"), ("Acme", "Acme", "Acme"))
        self.assertEqual(integrations.resolve("acme"), ("Acme", "Acme", "Acme"))
        self.assertEqual(integrations.resolve("Acme:Acme"), ("Acme", "Acme", "Acme"))
        self.assertEqual(project.suggest(), [{"key": "Acme", "label": "Acme", "project": "Acme"}])
        event = {"title": "Launch", "attendees": [{"email": "a@acme.test"}, {"email": "b@subsidiary.test"}]}
        cands = integrations.match(event)
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0]["key"], "Acme")
        self.assertEqual(cands[0]["project"], "Acme")
        self.assertEqual(integrations.decide(cands), cands[0])
        self.assertEqual(integrations.suggestions(cands), [{"key": "Acme", "label": "Acme"}])
        with self.assertRaises(ValueError):
            integrations.resolve("Acme:unknown")

    def test_exact_emails_include_free_mail_and_collapse_with_domains(self):
        self.project(domains=("acme.test", "gmail.com"), emails=("Friend@GMAIL.COM", "sam@acme.test"))
        event = {"attendees": [{"email": "friend@gmail.com"}, {"email": "sam@acme.test"},
                                {"email": "colleague@acme.test"}]}
        cands = integrations.match(event)
        self.assertEqual([(c["key"], c["via"]) for c in cands], [("Acme", "lookup")])
        self.assertEqual(integrations.match({"attendees": [{"email": "stranger@gmail.com"}]}), [])
        self.assertEqual(integrations.match({"attendees": [{"email": "friend@gmail.com", "self": True}]}), [])
        self.assertEqual(integrations.match({"attendees": [{"email": "friend@gmail.com"}]},
                                            my_emails=("friend@gmail.com",)), [])

    def test_title_match_is_a_suggestion_and_unrelated_names_do_not_match(self):
        self.project(title_keywords=("launch",))
        cands = integrations.match({"title": "LAUNCH planning", "attendees": [{"name": "Acme"}]})
        self.assertEqual([(c["key"], c["via"]) for c in cands], [("Acme", "title")])
        self.assertIsNone(integrations.decide(cands))
        self.assertEqual(integrations.suggestions(cands), [{"key": "Acme", "label": "Acme"}])
        self.assertEqual(integrations.match(names=("Acme",)), [])

    def test_multiple_projects_are_distinct_candidates(self):
        self.project("Acme", domains=("acme.test",))
        self.project("Partner", emails=("pal@gmail.com",))
        cands = integrations.match({"attendees": [{"email": "a@acme.test"}, {"email": "pal@gmail.com"}]})
        self.assertEqual({c["key"] for c in cands}, {"Acme", "Partner"})
        self.assertIsNone(integrations.decide(cands))
        self.assertEqual(len(integrations.suggestions(cands)), 2)

    def test_note_contents_frontmatter_and_shareable_transcript(self):
        project = self.project()
        local = ("# Synthetic call\n\n## Notes (typed during the call)\n\nPRIVATE TYPED NOTE\n"
                 "\n## Transcript\n\n[00:00:01] **Alex:** Shared sentence.\n"
                 "[00:00:02] **Alex:** _(muted)_: PRIVATE MUTED ASIDE\n"
                 "> [00:00:03] Assist · PRIVATE ASSIST TEXT\n")
        self.shareable.write_text(tr.hub_copy(local))
        self.assertNotIn("PRIVATE ASSIST TEXT", self.shareable.read_text())
        p = self.payload()
        res = self.file(project, p)
        self.assertEqual(res, {"ref": "calls/2026-11-30-weekly-review.md", "project": "Acme"})
        path = Path(project.path) / res["ref"]
        note = path.read_text()
        meta = frontmatter(path)
        self.assertEqual({k: meta[k] for k in ("date", "duration", "meeting_title", "attendees", "call_id")},
                         {"date": "2026-11-30", "duration": 95.5, "meeting_title": p["meeting_title"],
                          "attendees": p["attendees"], "call_id": p["id"]})
        self.assertEqual(meta["event_id"], p["event_id"])
        self.assertLess(note.index("## Summary"), note.index("## Transcript"))
        self.assertIn(p["summary"], note)
        self.assertIn("[00:00:01] **Alex:** Shared sentence.", note)
        self.assertNotIn("# Synthetic call", note)
        self.assertNotIn("PRIVATE ASSIST TEXT", note)
        self.assertNotIn("PRIVATE MUTED ASIDE", note)
        self.assertNotIn("PRIVATE TYPED NOTE", note)
        self.assertNotIn("NEVER READ THIS METADATA", note)
        self.assertNotIn(p["label"], note)
        self.assertNotIn("label", res)
        index = (path.parent / "INDEX.md").read_text()
        self.assertIn("[2026-11-30 — Weekly review](2026-11-30-weekly-review.md)", index)
        self.assertIn("Reviewed the synthetic launch plan", index)

    def test_rendered_record_and_summary_headings_are_not_duplicated(self):
        project = self.project()
        p = self.payload(summary="### Summary\n\nReviewed the actual rendered structure.\n\n- Follow up Friday.")
        call_dir = Path(core.sdir(p["id"]))
        call_dir.mkdir(parents=True)
        core.write_json(str(call_dir / "meta.json"), {
            "id": p["id"], "started": p["started"], "duration": p["duration"],
            "integration": project.name, "key": project.name, "label": project.name,
            "event": {"title": p["meeting_title"], "attendees": p["attendees"]},
        })
        body = "[00:00:01] **Alex:** Full shared transcript body.\n[00:00:02] **Sam:** Agreed.\n"
        rendered = tr.render(p["id"], body, p["summary"], ["PRIVATE TYPED NOTE"])
        self.assertIn("# Call with Acme", rendered)
        self.assertIn("- company:", rendered)
        self.assertIn("## Summary", rendered)
        self.assertIn("## Transcript", rendered)
        self.shareable.write_text(tr.hub_copy(rendered))
        res = self.file(project, p)
        path = Path(project.path) / res["ref"]
        note = path.read_text()
        self.assertEqual(note.count("\n## Summary\n"), 1)
        self.assertEqual(note.count("\n## Transcript\n"), 1)
        self.assertNotIn("### Summary", note)
        self.assertNotIn("# Call with Acme", note)
        self.assertNotIn("- company:", note)
        self.assertNotIn("PRIVATE TYPED NOTE", note)
        self.assertEqual(note.split("\n## Transcript\n\n", 1)[1].strip(), body.strip())
        gist = frontmatter(path)["gist"]
        self.assertTrue(gist.startswith("Reviewed the actual rendered structure."))
        self.assertFalse(gist.startswith("Summary"))
        index = (path.parent / "INDEX.md").read_text()
        self.assertIn("Reviewed the actual rendered structure", index)
        self.assertNotIn("Summary Reviewed", index)

    def test_markdown_and_yaml_escape_titles_attendees_and_gists(self):
        project = self.project("Acme [team]")
        title = 'Review [x](https://bad.test) <script> "quoted"\n---\ncall_id: stolen'
        attendees = [{"name": 'Sam "quoted"\n---', "email": "sam@acme.test"}]
        res = self.file(project, self.payload(meeting_title=title, attendees=attendees,
                                              summary="[Preview](https://bad.test) <script>alert(1)</script>"))
        path = Path(project.path) / res["ref"]
        note = path.read_text()
        meta = frontmatter(path)
        self.assertEqual(meta["meeting_title"], title)
        self.assertEqual(meta["attendees"], attendees)
        self.assertEqual(meta["call_id"], "2026-11-30-140000")
        heading = note.split("\n# ", 1)[1].splitlines()[0]
        self.assertIn(r"\[x\]\(https://bad\.test\)", heading)
        self.assertIn("&lt;script&gt;", heading)
        index = (path.parent / "INDEX.md").read_text()
        self.assertEqual(sum(line.startswith("- [") for line in index.splitlines()), 1)
        self.assertNotIn("<script>", index)
        self.assertNotIn("](https://bad.test)", index)
        self.assertTrue(Path(res["ref"]).name.startswith("2026-11-30-review-x-https-bad-test"))

    def test_index_orders_newest_first_even_if_filed_out_of_order(self):
        project = self.project()
        calls = ["2026-11-30-100000", "2026-11-29-190000", "2026-11-30-180000"]
        refs = {sid: self.file(project, self.payload(sid, summary=sid))["ref"] for sid in calls}
        lines = (Path(project.path) / "calls/INDEX.md").read_text().splitlines()
        entries = [line for line in lines if line.startswith("- [")]
        self.assertEqual(len(entries), 3)
        for line, sid in zip(entries, sorted(calls, reverse=True)):
            self.assertIn(Path(refs[sid]).name, line)
            self.assertIn(sid, line)

    def test_collision_keeps_both_calls_and_existing_manual_file(self):
        project = self.project()
        directory = Path(project.path) / "calls"
        directory.mkdir()
        manual = directory / "2026-11-30-weekly-review.md"
        manual.write_text("Existing project document\n")
        first = self.file(project, self.payload("2026-11-30-100000"))
        second = self.file(project, self.payload("2026-11-30-110000"))
        self.assertNotEqual(first["ref"], second["ref"])
        self.assertNotEqual(Path(first["ref"]).name, manual.name)
        self.assertEqual(manual.read_text(), "Existing project document\n")
        self.assertEqual(frontmatter(Path(project.path) / first["ref"])["call_id"], "2026-11-30-100000")
        self.assertEqual(frontmatter(Path(project.path) / second["ref"])["call_id"], "2026-11-30-110000")
        self.assertEqual(sum(line.startswith("- [") for line in (directory / "INDEX.md").read_text().splitlines()), 2)

    def test_resume_reuses_path_after_title_change_with_and_without_ref(self):
        project = self.project()
        original = self.file(project)
        self.shareable.write_text("Updated shared transcript after resuming.\n")
        update = self.payload(meeting_title="New meeting title", summary="Replacement gist", duration=210,
                              ref=original["ref"])
        self.assertEqual(self.file(project, update), original)
        # A previous interrupted filing can leave no caller-side ref; note identity still finds it.
        update.update(meeting_title="Third meeting title", summary="Final gist", ref=None)
        self.assertEqual(self.file(project, update), original)
        path = Path(project.path) / original["ref"]
        self.assertEqual(frontmatter(path)["duration"], 210)
        self.assertEqual(frontmatter(path)["meeting_title"], "Third meeting title")
        self.assertIn(self.shareable.read_text(), path.read_text())
        index = (path.parent / "INDEX.md").read_text()
        self.assertEqual(sum(line.startswith("- [") for line in index.splitlines()), 1)
        self.assertIn("Third meeting title", index)
        self.assertIn("Final gist", index)
        self.assertNotIn("Replacement gist", index)

    def test_foreign_call_ref_cannot_overwrite_another_call(self):
        project = self.project()
        first = self.file(project, self.payload("2026-11-30-100000"))
        path = Path(project.path) / first["ref"]
        before = path.read_bytes()
        second = self.file(project, self.payload("2026-11-30-110000", ref=first["ref"]))
        self.assertNotEqual(first["ref"], second["ref"])
        self.assertEqual(path.read_bytes(), before)

    def test_reassign_does_not_follow_foreign_or_traversing_ref(self):
        source = self.project("Source")
        target = self.project("Target")
        original = self.file(source)
        old_path = Path(source.path) / original["ref"]
        before = old_path.read_bytes()
        hostile_ref = os.path.relpath(old_path, target.path)
        filed = self.file(target, self.payload(ref=hostile_ref))
        self.assertTrue((Path(target.path) / filed["ref"]).is_file())
        self.assertEqual(old_path.read_bytes(), before)
        self.assertEqual(self.file(target, self.payload(ref=str(old_path)))["ref"], filed["ref"])

    def test_file_rejects_notes_dir_symlink_escape_after_init(self):
        project = self.project()
        outside = self.root / "outside"
        outside.mkdir()
        (Path(project.path) / "calls").symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(RuntimeError, "inside the project"):
            self.file(project)
        self.assertEqual(list(outside.iterdir()), [])

    def test_symlink_ref_and_index_are_never_followed(self):
        project = self.project()
        directory = Path(project.path) / "calls"
        directory.mkdir()
        outside = self.root / "outside.md"
        outside.write_text('---\ncall_id: "2026-11-30-140000"\n---\nNever overwrite me.\n')
        linked = directory / "2026-11-30-weekly-review.md"
        linked.symlink_to(outside)
        before = outside.read_bytes()
        res = self.file(project, self.payload(ref="calls/2026-11-30-weekly-review.md"))
        self.assertNotEqual(Path(res["ref"]).name, linked.name)
        self.assertTrue(linked.is_symlink())
        self.assertEqual(outside.read_bytes(), before)
        (directory / "INDEX.md").unlink()
        (directory / "INDEX.md").symlink_to(outside)
        with self.assertRaisesRegex(RuntimeError, "INDEX.md must not be a symlink"):
            self.file(project)
        self.assertEqual(outside.read_bytes(), before)

    def test_empty_summary_and_unicode_title_still_make_a_note(self):
        project = self.project()
        res = self.file(project, self.payload(summary="", meeting_title="会議"))
        path = Path(project.path) / res["ref"]
        self.assertEqual(path.name, "2026-11-30-call.md")
        self.assertIn("_No summary available._", path.read_text())
        self.assertIn("The shared synthetic transcript", (path.parent / "INDEX.md").read_text())
        self.assertEqual(frontmatter(path)["meeting_title"], "会議")

    def test_missing_id_or_date_refuses_to_write(self):
        project = self.project()
        for p in (self.payload(id=None), self.payload(date=None, started=None, id="not-a-dated-id")):
            with self.subTest(payload=p), self.assertRaises(RuntimeError):
                self.file(project, p)
        self.assertFalse((Path(project.path) / "calls").exists())

    def test_failed_atomic_replacement_preserves_previous_note(self):
        project = self.project()
        original = self.file(project)
        path = Path(project.path) / original["ref"]
        before_note = path.read_bytes()
        before_index = (path.parent / "INDEX.md").read_bytes()
        with mock.patch("callrec.project_notes.os.replace", side_effect=OSError("synthetic write error")):
            with self.assertRaisesRegex(RuntimeError, "synthetic write error"):
                self.file(project, self.payload(ref=original["ref"], summary="A changed summary"))
        self.assertEqual(path.read_bytes(), before_note)
        self.assertEqual((path.parent / "INDEX.md").read_bytes(), before_index)
        self.assertEqual(list(path.parent.glob("*.tmp")), [])

    def test_concurrent_processes_preserve_all_notes_and_deduplicate_same_call(self):
        project = self.project()
        script = ("import json, sys; from callrec import integrations; "
                  "p=json.loads(sys.argv[4]); "
                  "print(json.dumps(integrations.load(sys.argv[1]).file(sys.argv[2], sys.argv[3], p)))")

        def run(payload):
            result = subprocess.run([sys.executable, "-c", script, project.path, str(self.shareable), str(self.raw_meta),
                                     json.dumps(payload)], cwd=REPO, env=dict(os.environ, PYTHONPATH=str(REPO)), capture_output=True,
                                    text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            return json.loads(result.stdout)

        payloads = [self.payload(f"2026-11-30-{hour:02d}0000", summary=f"Gist {hour}") for hour in range(10, 16)]
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(run, payloads))
        self.assertEqual(len({r["ref"] for r in results}), 6)
        duplicate = self.payload("2026-11-30-170000")
        with ThreadPoolExecutor(max_workers=6) as pool:
            resumed = list(pool.map(run, [dict(duplicate, meeting_title=f"Resume {n}") for n in range(6)]))
        self.assertEqual(len({r["ref"] for r in resumed}), 1)
        directory = Path(project.path) / "calls"
        self.assertEqual(len([p for p in directory.glob("*.md") if p.name != "INDEX.md"]), 7)
        self.assertEqual(sum(line.startswith("- [") for line in (directory / "INDEX.md").read_text().splitlines()), 7)
        self.assertEqual(list(directory.glob("*.tmp")), [])

    def test_command_hooks_take_priority_and_keep_their_payload(self):
        path = self.root / "hook-project"
        path.mkdir()
        script = path / "hook.py"
        script.write_text('''import json, pathlib, sys
p = json.load(sys.stdin)
if sys.argv[1] == "file":
    pathlib.Path("received.json").write_text(json.dumps({"payload": p, "args": sys.argv[2:]}))
    print(json.dumps({"ref": "legacy/record.md", "label": "Hook label", "project": "Hook project"}))
elif sys.argv[1] == "lookup":
    print(json.dumps([{"key": "known.test", "label": "Known"}]))
elif sys.argv[1] == "suggest":
    print(json.dumps([{"key": "recent.test", "label": "Recent"}]))
''')
        manifest = {"name": "legacy", "notes_dir": "../not-used", "file": ["python3", "hook.py", "file"],
                    "suggest": ["python3", "hook.py", "suggest"],
                    "match": {"lookup": ["python3", "hook.py", "lookup"], "domains": ["one.test", "two.test", "gmail.com"]}}
        (path / integrations.MANIFEST).write_text(json.dumps(manifest))
        project = integrations.add_project(path)
        self.assertFalse(project.builtin)
        p = {"id": "synthetic", "key": "known.test", "duration": 15, "ref": None}
        res = self.file(project, p)
        self.assertEqual(res, {"ref": "legacy/record.md", "label": "Hook label", "project": "Hook project"})
        received = json.loads((path / "received.json").read_text())
        self.assertEqual(received, {"payload": p, "args": [str(self.shareable), str(self.raw_meta)]})
        self.assertEqual(project.suggest(), [{"key": "recent.test", "label": "Recent"}])
        self.assertEqual(integrations.resolve("legacy:known.test"), ("legacy", "known.test", "Known"))
        cands = integrations.match({"attendees": [{"email": "a@one.test"}, {"email": "b@two.test"},
                                                  {"email": "c@gmail.com"}]})
        self.assertEqual([(c["key"], c["via"]) for c in cands],
                         [("one.test", "domain"), ("two.test", "domain"), ("known.test", "lookup")])
        self.assertFalse((path / "calls").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
