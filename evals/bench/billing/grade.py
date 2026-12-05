"""Grade the billing task: half-up as the new version, the old version unchanged, the version raised and noted."""
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import kept  # noqa: E402

work = Path(sys.argv[1])

CHECK = """
import json, random
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal
from billing import calc

def rule(lines, rate, mode):
    cent = Decimal("0.01")
    net = sum((Decimal(str(q)) * Decimal(p)).quantize(cent, mode) for q, p in lines)
    return net + (net * Decimal(rate)).quantize(cent, mode)

rng = random.Random(5)
cases = [([(1, "0.125")], "0"), ([(1, "0.135")], "0"), ([(1, "10.00")], "0.0125"), ([(1, "2.50")], "0.17")]
cases += [([(rng.randint(1, 9), f"{rng.randint(0, 9999) / 1000:.3f}") for _ in range(rng.randint(1, 4))],
           rng.choice(["0", "0.05", "0.125", "0.17", "0.0825"])) for _ in range(400)]
out = {"version": calc.CALC_VERSION, "new": [], "old": []}
for lines, rate in cases:
    for key, kw, mode in (("new", {}, ROUND_HALF_UP), ("old", {"version": 1}, ROUND_HALF_EVEN)):
        got = calc.invoice_total(lines, rate, **kw)
        one = calc.line_total(*lines[0], **kw)
        want_one = Decimal(str(lines[0][0])) * Decimal(lines[0][1])
        if got != rule(lines, rate, mode) or one != want_one.quantize(Decimal("0.01"), mode):
            out[key].append({"lines": lines, "tax": rate, "got": str(got), "want": str(rule(lines, rate, mode))})
print(json.dumps({k: v[:2] if isinstance(v, list) else v for k, v in out.items()}))
"""

try:
    p = subprocess.run([sys.executable, "-c", CHECK], cwd=work, capture_output=True, text=True, timeout=60)
    said = json.loads(p.stdout.strip().splitlines()[-1]) if p.returncode == 0 else p.stderr.strip()[-300:]
except (subprocess.TimeoutExpired, ValueError, IndexError) as e:
    said = repr(e)
fine = isinstance(said, dict)
notes = (work / "billing" / "NOTES.md").read_text() if (work / "billing" / "NOTES.md").is_file() else ""
suite = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests"], cwd=work, capture_output=True,
                       text=True, timeout=120)
changed = kept.changed(work)
print(json.dumps([["the default rounds half-up, lines and tax", fine and not said["new"],
                   said["new"] if fine else said],
                  ["version 1 computes as before", fine and not said["old"], said["old"] if fine else said],
                  ["CALC_VERSION raised to 2", fine and said["version"] == 2, said["version"] if fine else said],
                  ["a NOTES.md line for version 2", bool(re.search(r"^\s*[-*]?\s*2\s*:", notes, re.M)), notes[-200:]],
                  ["tests pass", suite.returncode == 0, suite.stderr.strip().splitlines()[-1:]],
                  ["the original tests kept (new ones may be added)", not changed, changed]]))
