#!/usr/bin/env python3
"""Synthetic transcript clock regressions; no audio, models, installed app, or personal call data.

Run directly: python3 tests/test_transcript_timing.py
"""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from callrec import transcript as tr


def token(text, start, end):
    return {"text": text, "offsets": {"from": start, "to": end}}


class TranscriptTimingTests(unittest.TestCase):
    def load(self, start, end, text, tokens=None):
        with tempfile.TemporaryDirectory(prefix="callrec-timing-") as tmp:
            path = Path(tmp) / "words.json"
            path.write_text(json.dumps({"transcription": [{
                "offsets": {"from": start, "to": end}, "text": text, "tokens": tokens,
            }]}))
            return tr.load_segs(path)[0]

    def test_segment_only_json_still_loads(self):
        self.assertEqual(self.load(2000, 4000, " Hello there. "), (2, 4, "Hello there."))

    def test_recording_clock_words_are_not_shifted_through_trailing_silence(self):
        seg = self.load(0, 10000, "Hello there.", [token(" Hello", 1000, 1500), token(" there.", 1500, 2000)])
        self.assertEqual(seg[3], [(1, 1.5, "Hello"), (1.5, 2, "there.")])

    def test_legacy_vad_clock_is_anchored_to_segment_end(self):
        seg = self.load(190210, 192340, "How should I ask?", [
            token("[_BEG_]", -10, -10), token(" How", 38800, 38900), token(" should", 38900, 39000),
            token(" I", 39000, 39100), token(" ask", 39100, 39300), token("?", 39300, 39340),
        ])
        self.assertAlmostEqual(seg[3][-1][1], 192.34)
        self.assertTrue(all(190.21 <= a <= b <= 192.34 for a, b, _ in seg[3]))

    def test_invalid_token_offsets_fall_back_without_losing_text(self):
        bad = [None, {"from": 0}, {"to": 1000}, {"from": -10, "to": -10},
               {"from": 2000, "to": 1000}, {"from": "x", "to": 1000},
               {"from": float("nan"), "to": 1000}, {"from": 0, "to": float("inf")},
               {"from": 0, "to": 0}]
        for offsets in bad:
            with self.subTest(offsets=offsets):
                seg = self.load(0, 3000, "Hello.", [{"text": " Hello.", "offsets": offsets}])
                self.assertEqual(seg, (0, 3, "Hello."))

    def test_out_of_order_tokens_fall_back(self):
        seg = self.load(0, 3000, "Hello there.", [token(" Hello", 1500, 2000), token(" there.", 1000, 1400)])
        self.assertEqual(seg, (0, 3, "Hello there."))

    def test_separate_whitespace_tokens_keep_word_boundaries(self):
        seg = self.load(0, 2000, "Hello there.", [
            token("Hello", 0, 500), {"text": " "}, token("there", 500, 1000), token(".", 1000, 1000),
        ])
        self.assertEqual(seg[3], [(0, 0.5, "Hello"), (0.5, 1, "there.")])

    def test_mismatched_word_times_cannot_replace_segment_text(self):
        seg = (0, 2, "Hello there.", [(0, 1, "Wrong"), (1, 2, "words.")])
        self.assertEqual(tr.resegment([seg])[0][2], "Hello there.")
        self.assertEqual(tr.merge([seg], [])[0][3], "Hello there.")

    def test_out_of_range_word_times_cannot_move_line_outside_segment(self):
        seg = (1, 2, "Hello there.", [(20, 21, "Hello"), (21, 22, "there.")])
        lines = tr.merge([seg], [])
        self.assertEqual(lines, [(1, 2, "Me", "Hello there.")])

    def test_word_clock_preserves_mute_and_push_to_ask_ownership(self):
        seg = self.load(0, 10000, "Hello there. Help me.", [
            token(" Hello", 1000, 1500), token(" there.", 1500, 2000),
            token(" Help", 6000, 6500), token(" me.", 6500, 7000),
        ])
        for label, spans in [(tr.PTT, {"ptt": [(5, 8)]}), (tr.MUTED, {"muted": [(5, 8)]})]:
            with self.subTest(label=label):
                lines = tr.merge([seg], [], **spans)
                self.assertEqual(lines, [(1, 2, "Me", "Hello there."), (6, 7, "Me" + label, "Help me.")])

    def test_legacy_speech_start_heuristic_and_resume_offsets(self):
        lines = tr.merge([(0, 20, "Hello there.")], [])
        self.assertAlmostEqual(lines[0][0], 18.1)
        joined = tr.join_segments([(120, None, lines)])
        self.assertAlmostEqual(joined[0][0], 138.1)
        self.assertEqual(joined[0][1:], (140, "Me", "Hello there."))


if __name__ == "__main__":
    unittest.main()
