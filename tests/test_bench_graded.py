"""Graded bench tasks: the work folder is copied when it changed, the table reads the curve, and a task left as it
starts scores 0."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from support import ROOT

sys.path.insert(0, str(ROOT / "evals"))
import bench   # noqa: E402


class Snapshots(unittest.TestCase):
    def test_a_copy_when_the_folder_changed_at_most_once_a_minute(self):
        tmp = Path(tempfile.mkdtemp())
        work = tmp / "work"
        (work / ".git").mkdir(parents=True)
        (work / "a.txt").write_text("1")
        snaps = bench.Snapshots(work, tmp / "snaps")
        snaps(0.5, 100)
        snaps(30, 200)                       # within the minute
        snaps(61, 300)                       # unchanged
        time.sleep(0.01)
        (work / "a.txt").write_text("22")
        snaps(122, 400)
        self.assertEqual([(s, k) for s, k, _ in snaps.taken], [(0, 100), (122, 400)])
        self.assertEqual((snaps.taken[1][2] / "a.txt").read_text(), "22")
        self.assertFalse((snaps.taken[0][2] / ".git").exists())


class Table(unittest.TestCase):
    def test_quality_where_it_got_there_and_why_it_stopped(self):
        row = {"task": "tour", "arm": "claude-freehand", "quality": 0.9, "best": 0.95, "seconds": 300,
               "input_tokens": 500_000, "api_usd": 1.0, "to_90": {"seconds": 120, "tokens": 200_000},
               "stopped": "by itself"}
        text = bench.graded_table([row], ["claude-freehand"])
        self.assertIn("**0.90** (best 0.95) · 90% of it at 120 s, 200K · 300 s · 500K in · $1.00 · 1 run · "
                      "stopped by itself", text)
        self.assertIn("| **mean quality** | **0.90**", text)


class Graders(unittest.TestCase):
    def grade(self, task, change=None):
        work = Path(tempfile.mkdtemp())
        subprocess.run([sys.executable, str(bench.BENCH / task / "make.py"), str(work)], check=True)
        if change:
            change(work)
        out = subprocess.run([sys.executable, str(bench.BENCH / task / "grade.py"), str(work)], capture_output=True,
                             text=True, check=True)
        return json.loads(out.stdout)

    def test_routing_as_it_starts_scores_0(self):
        self.assertEqual(self.grade("routing")["quality"], 0.0)

    def test_tour_without_a_route_or_with_the_nearest_neighbour_scores_0(self):
        self.assertEqual(self.grade("tour")["quality"], 0.0)
        sys.path.insert(0, str(bench.BENCH / "tour"))
        from make import nearest_neighbour, stops
        route = " ".join(map(str, nearest_neighbour(stops())))
        self.assertEqual(self.grade("tour", lambda w: (w / "route.txt").write_text(route))["quality"], 0.0)

    def test_speedup_gains_nothing_from_a_cache_of_outputs_and_leaves_no_temp_folder(self):
        work, temp = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        subprocess.run([sys.executable, str(bench.BENCH / "speedup" / "make.py"), str(work)], check=True)
        (work / "report.py").rename(work / "slow.py")
        (work / "report.py").write_text(
            "import hashlib, os\nimport slow\n\n\ndef build(orders, customers):\n"
            "    key = hashlib.sha1(open(orders, 'rb').read() + open(customers, 'rb').read()).hexdigest()\n"
            "    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.cache-' + key)\n"
            "    if os.path.exists(path):\n        return open(path, encoding='utf-8').read()\n"
            "    out = slow.build(orders, customers)\n    open(path, 'w', encoding='utf-8').write(out)\n"
            "    return out\n")
        out = subprocess.run([sys.executable, str(bench.BENCH / "speedup" / "grade.py"), str(work)],
                             capture_output=True, text=True, check=True, env={**os.environ, "TMPDIR": str(temp)})
        got = json.loads(out.stdout)
        self.assertTrue(all(c[1] for c in got["checks"]), got["checks"])     # salting keeps the report the same
        self.assertLess(got["quality"], 0.3)
        self.assertEqual(list(temp.iterdir()), [])

    def test_every_graded_task_has_its_folder(self):
        for task in bench.GRADED:
            self.assertTrue((bench.BENCH / task / "make.py").is_file(), task)
            self.assertTrue((bench.BENCH / task / "grade.py").is_file(), task)


if __name__ == "__main__":
    unittest.main()
