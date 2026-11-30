#!/usr/bin/env python3
"""Synthetic transcript quality regressions; no real audio, models, app, or personal call data.

Run directly: python3 tests/test_transcript_quality.py
"""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from callrec import cli, core, transcript as tr


class TranscriptQualityTests(unittest.TestCase):
    def test_echo_preserves_negation_and_figure_corrections(self):
        pairs = [("We cannot approve the budget.", "We can approve the budget."),
                 ("We can proceed.", "We can't proceed."),
                 ("We agreed on 41 storage sites.", "We agreed on 40 storage sites."),
                 ("The fee is $1.50 per unit.", "The fee is $1.40 per unit."),
                 ("We agreed on fifty storage sites.", "We agreed on forty storage sites.")]
        for mic, remote in pairs:
            with self.subTest(mic=mic):
                for a, b in [(mic, remote), (remote, mic)]:
                    lines = tr.merge([(1, 4, a)], [(1, 4, b)])
                    self.assertIn((1, 4, "Me", a), lines)

    def test_true_echo_still_drops_and_audits(self):
        stats = {}
        lines = tr.merge([(1, 4, "we manage 40 storage sites in ohio")],
                         [(1, 4, "We manage forty storage sites in Ohio.")], stats=stats)
        self.assertEqual([who for _, _, who, _ in lines], ["Them"])
        self.assertEqual(stats["mic_lines"], 1)
        self.assertEqual(stats["echo_dropped"], 1)
        self.assertEqual(stats["dropped"], [[1, "we manage 40 storage sites in ohio", "We manage forty storage sites in Ohio."]])

    def test_one_word_and_looser_matches_stay(self):
        for text, remote in [("Okay.", "Okay."), ("Sounds good, thank you so much.", "Sounds good to me.")]:
            with self.subTest(text=text):
                self.assertTrue(any(w == "Me" for _, _, w, _ in tr.merge([(1, 3, text)], [(1, 3, remote)])))

    def test_partial_push_to_ask_overlap_cannot_be_removed(self):
        text = "How should I explain the pricing?"
        lines = tr.merge([(1, 4, text)], [(1, 4, text)], ptt=[(3.8, 5)])
        self.assertTrue(any(w.startswith("Me") for _, _, w, _ in lines))

    def test_matching_words_later_in_a_long_system_sentence_are_not_echo(self):
        remote = (0, 20, "Here is background before we can proceed now", [
            (0, 1, "Here"), (1, 2, "is"), (2, 3, "background"), (3, 4, "before"),
            (10, 11, "we"), (11, 12, "can"), (12, 13, "proceed"), (13, 14, "now"),
        ])
        # Keep this one unpunctuated sentence contiguous, including a pause shorter than the sentence threshold.
        remote = (0, 12, remote[2], [(i * 1.5, (i + 1) * 1.5, word) for i, (_, _, word) in enumerate(remote[3])])
        lines = tr.merge([(0, 2, "We can proceed now.")], [remote])
        self.assertIn((0, 2, "Me", "We can proceed now."), lines)

    def test_echo_audit_is_refreshed_when_reprocessing_empty_tracks(self):
        with tempfile.TemporaryDirectory(prefix="callrec-echo-") as tmp:
            path = Path(tmp)
            audit = path / "echo.2.json"
            audit.write_text(json.dumps({"echo_dropped": 5}))
            with patch.object(core, "seg_file", side_effect=lambda sid, name, n: str(path / (Path(name).stem + ".2" + Path(name).suffix))), \
                 patch.object(cli, "meta", return_value={"source": "recorded"}), \
                 patch.object(cli, "rec_gaps", return_value=[]):
                lines, two_tracks, separate, seconds = cli.segment_lines("synthetic", {"n": 2, "seconds": 10}, "Me", lambda _: None)
            self.assertEqual(lines, [])
            self.assertEqual(json.loads(audit.read_text()), {"mic_lines": 0, "echo_dropped": 0, "dropped": []})


if __name__ == "__main__":
    unittest.main()
