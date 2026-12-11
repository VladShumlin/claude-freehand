"""Bench over several runs: each cell gives the pass count, the median and range of each number, and the failed runs,
which are counted rather than dropped; a run the bench itself could not finish becomes a failed row."""
import json
import sys
import unittest
from unittest import mock

from support import ROOT

sys.path.insert(0, str(ROOT / "evals"))
import bench   # noqa: E402


def row(rep, seconds, tokens, usd, solved=True, failed=None, task="ledger", arm="claude-freehand"):
    return {"task": task, "covers": bench.COVERS[task], "arm": arm, "rep": rep, "seconds": seconds,
            "input_tokens": tokens, "api_usd": usd, "solved": solved, "checks_passed": 3 if solved else 1,
            "checks": 3, "details": [], "failed": failed, "not_local": []}


class FakeRun:
    def __init__(self, is_error=False, capped=None, returncode=0, tokens=1000):
        self.result = {"is_error": is_error}
        self.capped, self.returncode, self.tokens = capped, returncode, tokens

    def summary(self):
        return {"input_tokens": self.tokens}


class Failure(unittest.TestCase):
    def test_each_way_a_run_fails(self):
        self.assertIsNone(bench.failure(FakeRun()))
        self.assertEqual(bench.failure(FakeRun(is_error=True)), "agent error")
        self.assertEqual(bench.failure(FakeRun(capped="time cap (20 min)")), "time cap (20 min)")
        self.assertEqual(bench.failure(FakeRun(returncode=2)), "exit 2")
        self.assertEqual(bench.failure(FakeRun(tokens=0)), "no tokens")


class SeveralRuns(unittest.TestCase):
    def setUp(self):
        self.rows = [row(0, 30, 20_000, 0.20), row(1, 50, 40_000, 0.40),
                     row(2, 1200, 90_000, 0.90, solved=False, failed="time cap (20 min)"),
                     bench.crashed("ledger", "claude-freehand", 3, "OSError: disk full")]

    def test_pass_count_median_range_and_failures_in_the_cell(self):
        text = bench.table(self.rows, ["claude-freehand"])
        self.assertIn("2/4 solved · 7/9 checks · 50 s (30-1200) · 40K (20-90) in · $0.40 (0.20-0.90) · "
                      "2 failed: crashed: OSError: disk full, time cap (20 min)", text)
        self.assertIn("**2/4 solved · 50 s · 40K in · $0.40 at API prices**", text)

    def test_one_run_shows_no_range(self):
        text = bench.table(self.rows[:1], ["claude-freehand"])
        self.assertIn("1/1 solved · 3/3 checks · 30 s · 20K in · $0.20 |", text)

    def test_every_run_failed_leaves_dashes_not_a_crash(self):
        rows = [bench.crashed("ledger", "claude-freehand", rep, "boom") for rep in (0, 1)]
        self.assertIn("0/2 solved · 0/0 checks · – · – in · $– · 2 failed: crashed: boom",
                      bench.table(rows, ["claude-freehand"]))

    def test_summary_keeps_counts_and_spreads_and_the_rows_stay_whole(self):
        [s] = bench.summary(self.rows)
        self.assertEqual((s["runs"], s["solved"], s["failed"]), (4, 2, 2))
        self.assertEqual(s["seconds"], {"median": 50, "min": 30, "max": 1200, "n": 3})
        json.dumps({"summary": bench.summary(self.rows), "rows": self.rows})

    def test_a_crash_becomes_a_failed_row(self):
        with mock.patch.object(bench, "run_one", side_effect=RuntimeError("no claude")):
            r = bench.one("ledger", "claude-freehand", 0, "opus")
            g = bench.one("tour", "claude-freehand", 1, "opus")
        self.assertEqual((r["solved"], r["failed"], r["rep"]), (False, "crashed: RuntimeError: no claude", 0))
        self.assertEqual((g["quality"], g["stopped"]), (0.0, "crashed"))


class GradedRuns(unittest.TestCase):
    def test_median_quality_with_a_crashed_run(self):
        base = {"task": "tour", "arm": "claude-freehand", "graded": True, "stopped": "by itself", "failed": None,
                "to_90": {"seconds": 100, "tokens": 100_000}, "api_usd": 1.0}
        rows = [{**base, "rep": 0, "quality": 0.8, "best": 0.8, "seconds": 200, "input_tokens": 300_000},
                {**base, "rep": 1, "quality": 0.9, "best": 0.95, "seconds": 400, "input_tokens": 500_000},
                bench.crashed("tour", "claude-freehand", 2, "boom")]
        text = bench.graded_table(rows, ["claude-freehand"])
        self.assertIn("**0.80 (0.00-0.90)** (best 0.80 (0.00-0.95)) · 90% of it at 100 s, 100K · "
                      "300 s (200-400) · 400K (300-500) in · $1.00 · 3 runs · stopped by itself, crashed · "
                      "1 failed: crashed: boom", text)
        self.assertIn("| **mean quality** | **0.57** · 300 s · 400K in · $1.00 at API prices", text)


if __name__ == "__main__":
    unittest.main()
