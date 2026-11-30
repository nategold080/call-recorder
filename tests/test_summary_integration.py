"""Long-call summaries and structured/figure-checked summaries use one bounded pipeline."""
import contextlib
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from callrec import transcript as tr


def reply(text):
    return 0, json.dumps({"result": text, "usage": {"input_tokens": 10, "output_tokens": 5},
                          "total_cost_usd": 0.01, "modelUsage": {"synthetic": {}}})


class SummaryIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(mock.patch.object(tr.core, "sdir", return_value=str(self.root)))
        self.stack.enter_context(mock.patch.object(tr.core, "cfg", return_value={"summary": True, "summary_model": "sonnet"}))
        self.stack.enter_context(mock.patch.object(tr, "SUMMARY_CHUNK_CHARS", 8000))

    def run_summary(self, source, runner, **kw):
        return tr.summarize("synthetic", source, [], "Recorder", None, lambda _: None, runner=runner, **kw)

    def test_long_call_keeps_late_evidence_structure_dates_and_figure_repair(self):
        source = "\n".join([
            tr.plain_line(0, "Them", "EARLY_AGREEMENT. We will discuss the plan."),
            *[tr.plain_line(330, "Them", "We discussed the project in detail. " * 8) for _ in range(120)],
            tr.plain_line(3600, "Them", "LATE_AGREEMENT. The agreed budget is $73. Meet this Friday."),
        ])
        bodies, parts, finals = [], [], []
        fixed = "### Summary\n- **Gist:** EARLY_AGREEMENT; LATE_AGREEMENT.\n- **Numbers:** $73.\n- **Next step:** Meet this Friday."

        def runner(cmd, body):
            bodies.append(body)
            self.assertIn("--strict-mcp-config", cmd)
            self.assertEqual(cmd[cmd.index("--model") + 1], "sonnet")
            if body.startswith("This is part "):
                parts.append(body)
                marks = re.findall(r"(?:EARLY|LATE)_AGREEMENT", body)
                return reply("\n".join(marks) + "\n" + "- Discussion of the project.\n" * 300)
            if body.startswith("Condense the following"):
                content = body.split("Notes to condense:\n", 1)[1]
                return reply("\n".join(re.findall(r"(?:EARLY|LATE)_AGREEMENT", content)) + "\n- Discussion.")
            if "Your summary was:" in body:
                return reply(fixed)
            finals.append(body)
            return reply(fixed.replace("$73", "$30"))

        result = self.run_summary(source, runner, started=1792692000)
        self.assertEqual(result, fixed)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(body) <= tr.SUMMARY_CHUNK_CHARS for body in bodies))
        self.assertTrue(any(body.startswith("Condense the following") for body in bodies))
        for text in ("EARLY_AGREEMENT", "LATE_AGREEMENT", "**Gist:**", "**Next step:**", "The call took place on"):
            self.assertIn(text, finals[0])
        usage = json.loads((self.root / "summary_usage.json").read_text())
        self.assertEqual(usage["chunks"], len(parts))
        self.assertEqual(usage["checked_figures"], ["30"])
        self.assertNotIn("unsupported_figures", usage)
        self.assertEqual(usage["input_tokens"], 10 * len(bodies))
        self.assertEqual(usage["total_cost_usd"], round(0.01 * len(bodies), 6))

    def test_near_limit_repair_compacts_all_evidence_before_retry(self):
        head = tr.summary_prompt("Recorder")
        room = tr.SUMMARY_CHUNK_CHARS - len(head) - len("Transcript:\n") - 40
        source = ("We discussed the plan. " * (room // 23)) + " FINAL_COMMITMENT is $73."
        # Keep the first pass just below the cap, so adding repair instructions must reduce the evidence.
        source += " " * max(0, room - len(source))
        bodies = []

        def runner(cmd, body):
            bodies.append(body)
            if body.startswith("Condense the following"):
                self.assertIn("FINAL_COMMITMENT", body)
                return reply("FINAL_COMMITMENT is $73.")
            if "Your summary was:" in body:
                self.assertIn("FINAL_COMMITMENT is $73.", body)
                return reply("### Summary\n- **Numbers:** $73.")
            return reply("### Summary\n- **Numbers:** $30.")

        result = self.run_summary(source, runner)
        self.assertIn("$73", result)
        self.assertEqual(len(bodies), 3)
        self.assertFalse(any(body.startswith("This is part ") for body in bodies))
        self.assertTrue(all(len(body) <= tr.SUMMARY_CHUNK_CHARS for body in bodies))

    def test_repair_reduction_failure_cannot_save_a_prefix_summary(self):
        head = tr.summary_prompt("Recorder")
        source = "A" * (tr.SUMMARY_CHUNK_CHARS - len(head) - len("Transcript:\n") - 10)

        def runner(cmd, body):
            if body.startswith("Condense the following"):
                return reply(body.split("Notes to condense:\n", 1)[1])
            return reply("### Summary\n- **Numbers:** $30.")

        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            result = self.run_summary(source, runner)
        self.assertIsNone(result)
        self.assertIn("did not contract", errors.getvalue())
        self.assertFalse((self.root / "summary.md").exists())
        usage = json.loads((self.root / "summary_usage.json").read_text())
        self.assertEqual(usage["unsupported_figures"], ["30"])
        self.assertEqual(usage["input_tokens"], 20)


if __name__ == "__main__":
    unittest.main(verbosity=2)
