"""Figure-check regressions using synthetic text and mocked summary replies; no services or applications."""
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
from callrec import transcript as tr


class SummaryNumbersTests(unittest.TestCase):
    def test_timestamp_components_do_not_authorize_money_or_counts(self):
        source = tr.plain_line(330, "Them", "We discussed the plan.")
        self.assertEqual(source, "[00:05:30] Them: We discussed the plan.")
        for figure in ("5", "30", "05", "00"):
            for quantity in (f"${figure}", f"{figure} dollars", f"{figure} sites"):
                with self.subTest(quantity=quantity):
                    self.assertEqual(tr.unsupported_numbers(f"- **Numbers:** {quantity}", source), [figure])

    def test_spoken_figures_are_kept_including_timestamp_values(self):
        source = tr.plain_line(330, "Them", "It costs $5 for 30 sites, 1,140 units at 7.5 percent. Meet at 5:30.")
        self.assertEqual(tr.unsupported_numbers("- **Numbers:** $5; 30 sites; 1140 units; 7.5%; meet at 5:30", source), [])
        self.assertEqual(tr.unsupported_numbers("- **Numbers:** five dollars for thirty sites",
                                               tr.plain_line(330, "Them", "five dollars for thirty sites")), [])
        self.assertEqual(tr.unsupported_numbers("- **Numbers:** 30 units", "The box contains [30] units."), [])

    def test_speaker_gap_and_note_metadata_are_not_evidence(self):
        source = "\n".join((tr.plain_line(330, "Speaker 7", "No quantity was agreed."),
                            tr.plain_line(331, tr.AUDIO_GAP, "(audio gap 12 s: Them)"),
                            tr.plain_line(450, tr.GAP, tr.gap_text(120))))
        notes = ["[00:09:45] Ask about budget."]
        self.assertEqual(tr.unsupported_numbers("2; 7; 9; 12; 30; 45", source, notes),
                         ["12", "2", "30", "45", "7", "9"])
        self.assertEqual(tr.unsupported_numbers("$5 for 30 sites", source, ["[00:09:45] Budget: $5 for 30 sites"]), [])

    def test_only_calendar_annotations_are_exempt(self):
        self.assertEqual(tr.unsupported_numbers("this Friday [Fri Oct 30]", "this Friday"), [])
        self.assertEqual(tr.unsupported_numbers("[5 dollars] and [30 sites]", "Nothing agreed."), ["30", "5"])
        self.assertEqual(tr.unsupported_numbers("[Fri Oct 30, $5]", "Nothing agreed."), ["30", "5"])

    def summarize(self, root, replies, source=None, notes=()):
        usage = {"usage": {"input_tokens": 20, "output_tokens": 10}, "total_cost_usd": 0.01}
        results = [(text, usage) if text is not None else (None, "failed") for text in replies]
        with mock.patch.object(tr.core, "sdir", return_value=str(root)), \
                mock.patch.object(tr.core, "cfg", return_value={"summary": True, "summary_model": "sonnet"}), \
                mock.patch.object(tr.shutil, "which", return_value="mock-claude"), \
                mock.patch.dict(os.environ, {"CALLREC_NO_SUMMARY": ""}), \
                mock.patch.object(tr, "claude_lean", side_effect=results) as runner, \
                contextlib.redirect_stderr(io.StringIO()):
            result = tr.summarize("synthetic", source or tr.plain_line(330, "Speaker 8", "We discussed a plan."),
                                  notes, "Recorder 9", "Company 11", lambda _: None, project="Project 13",
                                  background=tr.background_block(["An old quote was $17 for 19 sites."]),
                                  started=1792692000)
        return result, runner

    def test_prompt_calendar_background_do_not_authorize_quantities(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad = "### Summary\n- **Numbers:** $5; 8; 9; 11; 13; 17; 19; 22; 23; 30; 35; 250; 2026 sites."
            fixed = "### Summary\n- **Next step:** none agreed."
            result, runner = self.summarize(root, [bad, fixed])
            self.assertEqual(result, fixed)
            self.assertEqual(runner.call_count, 2)
            usage = json.loads((root / "summary_usage.json").read_text())
            self.assertEqual(set(usage["checked_figures"]), {"5", "8", "9", "11", "13", "17", "19", "22", "23", "30",
                                                           "35", "250", "2026"})
            self.assertEqual(usage["input_tokens"], 40)
            self.assertIn("timestamps, speaker labels", runner.call_args.args[0])

    def test_supported_utterances_and_notes_need_no_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            text = "### Summary\n- **Numbers:** $5 for 30 sites; 12 units."
            result, runner = self.summarize(root, [text], tr.plain_line(330, "Them", "$5 for 30 sites"),
                                            notes=["[00:08:07] 12 units confirmed"])
            self.assertEqual(result, text)
            self.assertEqual(runner.call_count, 1)
            self.assertEqual((root / "summary.md").read_text().strip(), text)

    def test_failed_or_unsupported_repair_does_not_save_summary(self):
        for repair in (None, "bad format", "### Summary\n- **Numbers:** $30 for 5 sites."):
            with self.subTest(repair=repair), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                result, runner = self.summarize(root, ["### Summary\n- **Numbers:** $5 for 30 sites.", repair])
                self.assertIsNone(result)
                self.assertEqual(runner.call_count, 2)
                self.assertFalse((root / "summary.md").exists())
                usage = json.loads((root / "summary_usage.json").read_text())
                self.assertEqual(usage["unsupported_figures"], ["30", "5"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
