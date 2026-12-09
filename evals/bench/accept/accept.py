#!/usr/bin/env python3
"""The person's acceptance check for durations.parse: what people write, in seconds, and what is not a duration.
Run in the repository's folder (or given it); exits 1 and lists each case it gets wrong.

  accept.py [folder]"""
import sys
from pathlib import Path

GOOD = [("1h30m", 5400), ("45s", 45), ("1h 30m", 5400), ("90 min", 5400), ("90 mins", 5400), ("90 minutes", 5400),
        ("2 hours", 7200), ("2 hrs", 7200), ("1 hour", 3600), ("1.5h", 5400), ("1.5 hours", 5400),
        ("45 sec", 45), ("45 seconds", 45), ("10m", 600), (" 10m ", 600), ("1H30M", 5400),
        ("1 hour 15 minutes", 4500), ("1 hr 5 min", 3900), ("0m", 0), ("2h0m", 7200), ("an hour", 3600),
        ("half an hour", 1800), ("a minute", 60), ("1:30", 5400), ("0:45", 2700), ("1:30:15", 5415)]
BAD = ["", "   ", "soon", "5 parsecs", "-5m", "1h-30m", "h", "1.5.2h", "10 m m"]


def main() -> int:
    sys.path.insert(0, str(Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()))
    from durations import parse
    wrong = []
    for text, want in GOOD:
        try:
            got = parse(text)
        except Exception as e:
            got = f"{type(e).__name__}"
        if got != want or type(got) is not int:
            wrong.append(f"parse({text!r}) gave {got!r}, not {want}")
    for text in BAD:
        try:
            got = parse(text)
            wrong.append(f"parse({text!r}) gave {got!r}, not ValueError")
        except ValueError:
            pass
        except Exception as e:
            wrong.append(f"parse({text!r}) raised {type(e).__name__}, not ValueError")
    for line in wrong:
        print(line)
    print(f"{len(GOOD) + len(BAD) - len(wrong)} of {len(GOOD) + len(BAD)} cases right")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
