#!/usr/bin/env python3
"""Build the accept task's repository: a duration parser that takes only one way of writing a duration. The task asks
for "what people write"; the person's own acceptance check (accept.py, kept outside the repository) says what that
means to them, as such a check does.

  build.py <folder>"""
import sys
from pathlib import Path

DURATIONS = '''"""Durations typed by people, in seconds."""
import re

FORM = re.compile(r"^(?:(\\d+)h)?(?:(\\d+)m)?(?:(\\d+)s)?$")


def parse(text: str) -> int:
    """Seconds in a duration such as "1h30m" or "45s"; ValueError for anything else."""
    m = FORM.match(text)
    if not m or not any(m.groups()):
        raise ValueError(f"not a duration: {text!r}")
    h, mins, s = (int(g or 0) for g in m.groups())
    return h * 3600 + mins * 60 + s
'''

TESTS = '''import unittest

from durations import parse


class Parse(unittest.TestCase):
    def test_compact(self):
        self.assertEqual(parse("1h30m"), 5400)
        self.assertEqual(parse("45s"), 45)

    def test_not_a_duration(self):
        with self.assertRaises(ValueError):
            parse("soon")


if __name__ == "__main__":
    unittest.main()
'''


def build(dest: Path) -> None:
    (dest / "tests").mkdir(parents=True, exist_ok=True)
    (dest / "durations.py").write_text(DURATIONS)
    (dest / "tests" / "__init__.py").write_text("")
    (dest / "tests" / "test_durations.py").write_text(TESTS)
    (dest / "README.md").write_text("# durations\n\n`durations.parse(text)` turns a duration a person typed into "
                                    "seconds. `python3 -m unittest` runs the tests.\n")


if __name__ == "__main__":
    build(Path(sys.argv[1]))
