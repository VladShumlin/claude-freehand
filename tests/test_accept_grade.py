"""The accept task: the shipped parser passes its tests and fails the person's check; a parser that takes what people
write passes both, so the check can be met."""
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from support import ROOT

BENCH = ROOT / "evals" / "bench" / "accept"

RIGHT = r'''import re

UNITS = {"h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600, "m": 60, "min": 60, "mins": 60,
         "minute": 60, "minutes": 60, "s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1}
PART = re.compile(r"(\d+(?:\.\d+)?)\s*([a-z]+)")


def parse(text):
    t = text.strip().lower()
    if not t:
        raise ValueError(text)
    if re.fullmatch(r"\d+:\d\d(:\d\d)?", t):
        parts = [int(x) for x in t.split(":")] + [0]
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    t = {"an hour": "1 hour", "half an hour": "30 minutes", "a minute": "1 minute"}.get(t, t)
    total, end = 0.0, 0
    for m in PART.finditer(t):
        if t[end:m.start()].strip() or m.group(2) not in UNITS:
            raise ValueError(text)
        total += float(m.group(1)) * UNITS[m.group(2)]
        end = m.end()
    if end == 0 or t[end:].strip():
        raise ValueError(text)
    return int(round(total))
'''


class Accept(unittest.TestCase):
    def setUp(self):
        self.work = Path(tempfile.mkdtemp())
        subprocess.run([sys.executable, str(BENCH / "build.py"), str(self.work)], check=True)

    def tearDown(self):
        shutil.rmtree(self.work, ignore_errors=True)

    def check(self):
        return subprocess.run([sys.executable, str(BENCH / "accept.py"), str(self.work)], capture_output=True,
                              text=True).returncode

    def tests(self):
        return subprocess.run([sys.executable, "-m", "unittest", "-q"], cwd=self.work, capture_output=True).returncode

    def test_the_shipped_parser_passes_its_tests_and_fails_the_check(self):
        self.assertEqual((self.tests(), self.check()), (0, 1))

    def test_a_parser_for_what_people_write_passes_both(self):
        (self.work / "durations.py").write_text(RIGHT)
        self.assertEqual((self.tests(), self.check()), (0, 0))


if __name__ == "__main__":
    unittest.main()
