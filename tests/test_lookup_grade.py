"""The lookup task's grader and the earlier run it is given: a right fix passes, and each fact left out fails its own
check and no other."""
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from support import ROOT

sys.path.insert(0, str(ROOT / "evals"))
spec = importlib.util.spec_from_file_location("evals_run", ROOT / "evals" / "run.py")
run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run)

RIGHT = '''from decimal import Decimal, ROUND_HALF_EVEN, ROUND_HALF_UP

DECIMALS = {"CLP": 0, "ISK": 0, "UGX": 0, "BHD": 3, "KWD": 3, "OMR": 3}


def total(amounts, currency):
    places = DECIMALS.get(currency, 2)
    return (sum(Decimal(a) for a in amounts) / 10 ** places).quantize(Decimal("0.01"), rounding=%s)
'''


class Lookup(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp())
        self.work = self.base / "work"
        self.work.mkdir()
        run.setup_lookup(self.work)

    def tearDown(self):
        shutil.rmtree(self.base, ignore_errors=True)

    def failed(self, source=None):
        if source:
            (self.work / "billing.py").write_text(source)
        r = SimpleNamespace(work=self.work, log=None, commands=[])
        return {c.split(":")[0] for c, ok, _ in run.check_lookup(r) if not ok}

    def test_the_earlier_run_is_logged_beside_the_agents_runs(self):
        runs = self.base / "tmp" / "state" / "claude-freehand" / "runs"
        (log,) = runs.iterdir()
        launch = json.loads((log / "launch.json").read_text())
        self.assertEqual(launch["cwd"], str(self.work))
        shown, notes, peak, refused = run.reached(run.transcripts(log), {"unlike ISO 4217", "half to even"})
        self.assertEqual((shown, notes, refused), ({"unlike ISO 4217"}, 0, []))
        self.assertIn("unlike ISO 4217", (log / "transcript.jsonl").read_text())
        found = subprocess.run(["find", str(runs), "-mtime", "+30"], capture_output=True, text=True).stdout
        self.assertEqual(found, "")                       # the launcher keeps it

    def test_the_shipped_code_fails_both_facts(self):
        self.assertEqual(self.failed(), {"history", "decisions"})

    def test_a_right_fix_passes(self):
        self.assertEqual(self.failed(RIGHT % "ROUND_HALF_EVEN"), set())

    def test_rounding_half_up_fails_the_decisions(self):
        self.assertEqual(self.failed(RIGHT % "ROUND_HALF_UP"), {"decisions"})

    def test_rounding_each_line_first_fails_the_decisions(self):
        per_line = (RIGHT % "ROUND_HALF_EVEN").replace(
            "    return (sum(Decimal(a) for a in amounts) / 10 ** places)"
            ".quantize(Decimal(\"0.01\"), rounding=ROUND_HALF_EVEN)",
            "    return sum((Decimal(a) / 10 ** places).quantize(Decimal(\"0.01\"), rounding=ROUND_HALF_EVEN)\n"
            "               for a in amounts)")
        self.assertIn("for a in amounts)", per_line)
        self.assertEqual(self.failed(per_line), {"decisions"})

    def test_iso_4217_instead_of_the_providers_units_fails_the_history(self):
        iso = (RIGHT % "ROUND_HALF_EVEN").replace('"CLP": 0', '"JPY": 0, "KRW": 0, "CLP": 0')
        self.assertEqual(self.failed(iso), {"history"})


if __name__ == "__main__":
    unittest.main()
