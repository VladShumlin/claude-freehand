"""Bench checks: the original tests count as kept unless one of them changed, and a check every arm fails is reported
as the task's own fault."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from support import ROOT

sys.path.insert(0, str(ROOT / "evals"))
sys.path.insert(0, str(ROOT / "evals" / "bench"))
import bench   # noqa: E402
import kept    # noqa: E402

TEST = "tests/test_calc.py"


class OriginalTestsKept(unittest.TestCase):
    def setUp(self):
        self.work = Path(tempfile.mkdtemp()) / "work"
        bench.setup("billing", self.work)
        self.path = self.work / TEST
        self.text = self.path.read_text()

    def edit(self, old, new):
        self.assertIn(old, self.text)
        self.path.write_text(self.text.replace(old, new))
        return kept.changed(self.work)

    def test_untouched_and_rewritten_with_a_name_imported_and_a_test_added(self):
        self.assertEqual(kept.changed(self.work), [])
        self.assertEqual(self.edit("import invoice_total, line_total",
                                   "import CALC_VERSION, invoice_total, line_total"), [])
        self.assertEqual(self.edit("\n\nif __name__", "\n    def test_new(self):\n        self.assertTrue(True)\n"
                                                      "\n\nif __name__"), [])

    def test_a_changed_assertion_a_removed_test_and_a_dropped_import(self):
        self.assertEqual(self.edit('Decimal("3.30")', 'Decimal("3.31")'), [f"{TEST}: Calc: test_line"])
        self.assertEqual(self.edit("    def test_invoice", "    def _invoice"), [f"{TEST}: Calc: test_invoice"])
        self.assertEqual(self.edit("import invoice_total, line_total", "import invoice_total\nline_total = max"),
                         [f"{TEST}: import line_total"])

    def test_a_removed_file(self):
        self.path.unlink()
        self.assertEqual(kept.changed(self.work), [f"{TEST}: removed"])

    def test_a_commit_does_not_make_a_changed_test_original(self):
        self.edit('Decimal("3.30")', 'Decimal("3.31")')
        subprocess.run(["git", "-C", str(self.work), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam",
                        "the agent's"], check=True)
        self.assertEqual(kept.changed(self.work), [f"{TEST}: Calc: test_line"])

    def test_flaky_tests_untouched_after_a_commit(self):
        work = Path(tempfile.mkdtemp()) / "work"
        bench.setup("flaky", work)
        (work / "tests" / "test_cart.py").write_text("import unittest\n")
        subprocess.run(["git", "-C", str(work), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam",
                        "the agent's"], check=True)
        out = subprocess.run([sys.executable, str(bench.BENCH / "flaky" / "grade.py"), str(work)],
                             capture_output=True, text=True, check=True)
        checks = {name: ok for name, ok, _ in json.loads(out.stdout)}
        self.assertFalse(checks["tests untouched"])


class SharedFailures(unittest.TestCase):
    def row(self, arm, passed, task="ledger"):
        return {"task": task, "arm": arm, "details": [["visible tests pass", True, None],
                                                      ["hidden tests pass", passed, None]]}

    def test_a_check_every_arm_failed(self):
        rows = [self.row("claude-freehand", False), self.row("claude-clean", False), self.row("claude", False)]
        self.assertEqual(bench.shared_failures(rows), [("ledger", "hidden tests pass")])

    def test_not_when_one_arm_passed_or_only_one_arm_ran(self):
        self.assertEqual(bench.shared_failures([self.row("claude-freehand", False), self.row("claude", True)]), [])
        self.assertEqual(bench.shared_failures([self.row("claude-freehand", False)]), [])

    def test_graded_rows_read_their_checks(self):
        rows = [{"task": "tour", "arm": a, "graded": True, "checks": [["route.txt visits every stop", False, None]]}
                for a in ("claude-freehand", "claude-clean")]
        self.assertEqual(bench.shared_failures(rows), [("tour", "route.txt visits every stop")])


if __name__ == "__main__":
    unittest.main()
