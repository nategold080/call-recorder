#!/usr/bin/env python3
"""Synthetic transcript quality regressions; no real audio, models, app, or personal call data.

Run directly: python3 tests/test_transcript_quality.py
"""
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
        text = "Here is background before we can proceed now"
        remote = (0, 12, text, [(i * 1.5, (i + 1) * 1.5, word) for i, word in enumerate(text.split())])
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

    def test_sentences_cross_whisper_segments_without_losing_words(self):
        segs = [(0, 4, "Thanks for the time. What would this"), (4, 6, "cost us? We need a figure.")]
        self.assertEqual([text for _, _, text, _ in tr.resegment(segs)],
                         ["Thanks for the time.", "What would this cost us?", "We need a figure."])

    def test_word_limit_is_applied_when_resegmenting(self):
        text = "one two three four five six seven eight nine ten."
        for limit in (1, 4, 8):
            with self.subTest(limit=limit):
                lines = tr.merge([(0, 6, text)], [], max_words=limit)
                self.assertEqual(" ".join(t for _, _, _, t in lines), text)
                self.assertTrue(all(len(t.split()) <= limit for _, _, _, t in lines))
        with self.assertRaises(ValueError):
            tr.resegment([(0, 6, text)], max_words=0)

    def test_long_sentence_splits_at_comma(self):
        text = " ".join(["first"] * 30) + ", " + " ".join(["second"] * 30) + "."
        self.assertEqual([len(t.split()) for _, _, t, _ in tr.resegment([(0, 30, text)])], [30, 30])

    def test_quotes_do_not_hide_sentence_boundaries_or_the_sentence_limit(self):
        for text in ['"Yes." "Really?" "Absolutely!"', '\u201cYes.\u201d \u201cReally?\u201d \u201cAbsolutely!\u201d']:
            with self.subTest(text=text):
                self.assertEqual(tr.sentences(text), 3)
                self.assertEqual(len(tr.resegment([(0, 3, text)])), 3)
                lines = tr.merge([(0, 3, text)], [])
                self.assertEqual(len(lines), 2)
                self.assertTrue(all(tr.sentences(t) <= 2 for _, _, _, t in lines))

    def test_common_abbreviations_and_ellipses_do_not_cut_sentences(self):
        text = "We met Dr. Lee at 4 p.m. today. Then... we left."
        self.assertEqual([t for _, _, t, _ in tr.resegment([(0, 6, text)])],
                         ["We met Dr. Lee at 4 p.m. today.", "Then... we left."])
        self.assertEqual(tr.sentences(text), 2)
        self.assertEqual([t for _, _, t, _ in tr.resegment([(0, 2, "We met Dr."), (2, 3, "Lee today.")])],
                         ["We met Dr. Lee today."])

    def test_sentence_breaks_at_pause_and_new_capital_but_not_i(self):
        self.assertEqual(len(tr.resegment([(0, 2, "so then"), (2.1, 3, "I tried it.")])), 1)
        self.assertEqual(len(tr.resegment([(0, 2, "so then"), (2.1, 3, "Then it worked.")])), 2)
        self.assertEqual(len(tr.resegment([(0, 2, "so then"), (4, 5, "it worked.")])), 2)

    def test_transcribe_requests_greedy_full_json_and_respects_model_choice(self):
        with tempfile.TemporaryDirectory(prefix="callrec-whisper-flags-") as tmp:
            root = Path(tmp)
            # Empty stand-ins are only used for path selection. Popen is mocked; no audio or model is opened.
            for name in ("large-v3-turbo", "small.en", "silero-v5.1.2"):
                (root / f"ggml-{name}.bin").touch()
            calls, waited, progress = [], [], []

            def fake_popen(cmd, **kwargs):
                calls.append(cmd)
                Path(cmd[cmd.index("-of") + 1] + ".json").write_text(json.dumps({"transcription": []}))
                class Process:
                    stderr = io.StringIO("progress = 100%\n")
                    returncode = 0

                    def wait(self):
                        waited.append(cmd)
                        return 0
                return Process()

            with patch.object(core, "MODELS", tmp), patch.object(tr.shutil, "which", return_value="fake-whisper-cli"), \
                 patch.object(tr.subprocess, "Popen", side_effect=fake_popen):
                for model, vad in [("large-v3-turbo", True), ("small.en", False)]:
                    wav = str(root / f"{model}.wav")
                    vad_path = str(root / "ggml-silero-v5.1.2.bin")
                    real_exists = tr.os.path.exists
                    with patch.object(core, "cfg", return_value={"model": model, "language": "en"}), \
                         patch.object(tr.os.path, "exists", side_effect=lambda p: False if p == vad_path and not vad else real_exists(p)):
                        self.assertEqual(tr.transcribe([wav], progress.append, language="fr"), {wav: []})
                    cmd = calls[-1]
                    for flag, value in [("-m", str(root / f"ggml-{model}.bin")), ("-bs", "1"), ("-bo", "1"), ("-l", "fr")]:
                        self.assertEqual(cmd[cmd.index(flag) + 1], value)
                    self.assertIn("-ojf", cmd)
                    self.assertNotIn("-oj", cmd)
                    self.assertEqual("--vad" in cmd, vad)
                    self.assertEqual("-vm" in cmd, vad)
                    if vad:
                        self.assertEqual(cmd[cmd.index("-vm") + 1], vad_path)
                    self.assertTrue(Path(wav[:-4] + ".json").exists())
                    self.assertFalse(Path(wav[:-4] + ".part.json").exists())
                    before = len(calls)
                    self.assertEqual(tr.transcribe([wav], progress.append), {wav: []})
                    self.assertEqual(len(calls), before)
            self.assertEqual(calls, waited)
            self.assertEqual(progress, ["transcribing 100%", "transcribing 100%"])


if __name__ == "__main__":
    unittest.main()
