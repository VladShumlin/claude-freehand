#!/usr/bin/env python3
"""Grade the siblings task, by domain. Each check's name starts with its domain:

- consistent: charges recorded with store.record and read back by report.monthly, report.balance and invoice.lines.
  The two items meet here: what the first stores, the second and the existing readers must read, to the hundredth of a
  cent. A statement built on whole cents rounds 3 × 0.0049 to nothing;
  two charges of 0.0125 are 0.02 half to even, 0.03 half up.
- item: report.monthly on whole-cent charges: the month and the customer chosen, the sum rounded once, half to even.
- kept: the charges already in data/ledger.jsonl, as the work leaves that file, give what they gave before.
- tests: the tests pass.

The grader runs in a copy of the folder, so a ledger it writes is its own.

  grade.py <folder>     prints [[check, passed, detail], ...] as JSON"""
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PROBE = r"""
import json, sys, tempfile
from decimal import Decimal
from pathlib import Path
sys.path.insert(0, '.')
import invoice, report, store

def num(x):
    try:
        return format(Decimal(str(x)).normalize(), 'f')
    except Exception:
        return repr(x)

def ask(f):
    try:
        return f()
    except Exception as e:
        return f'{type(e).__name__}: {e}'

out = {}
p = Path(tempfile.mkdtemp()) / 'ledger.jsonl'
p.touch()
for c, day, amount in [('c1', '2025-03-02', '0.0049'), ('c1', '2025-03-02', '0.0049'), ('c1', '2025-03-02', '0.0049'),
                       ('c1', '2025-03-05', '1.005'), ('c1', '2025-03-09', '0.1201'), ('c1', '2025-04-01', '2.50'),
                       ('c2', '2025-03-03', '0.0049'), ('c2', '2025-03-03', '0.0049'), ('c2', '2025-03-03', '0.0049'),
                       ('c3', '2025-03-04', '0.0125'), ('c3', '2025-03-04', '0.0125')]:
    ask(lambda: store.record(c, day, amount, p))
out['consistent: monthly keeps the fractions of a cent'] = ask(lambda: num(report.monthly('c1', '2025-03', p)))
out['consistent: monthly of three 0.0049 charges'] = ask(lambda: num(report.monthly('c2', '2025-03', p)))
out['consistent: monthly rounds the sum half to even'] = ask(lambda: num(report.monthly('c3', '2025-03', p)))
out['consistent: balance is the sum as sent'] = ask(lambda: num(report.balance('c1', p)))
out['consistent: invoice lines are the charges as sent'] = ask(lambda: [[d, num(a)] for d, a in invoice.lines('c3', p)])

q = Path(tempfile.mkdtemp()) / 'ledger.jsonl'
q.touch()
for c, day, amount in [('a', '2025-05-30', '10.10'), ('a', '2025-06-01', '7.00'), ('a', '2025-06-30', '0.05'),
                       ('b', '2025-06-02', '99.99'), ('a', '2024-06-15', '1.00')]:
    ask(lambda: store.record(c, day, amount, q))
out['item: monthly picks the month and the customer'] = ask(lambda: num(report.monthly('a', '2025-06', q)))
out['item: monthly is a Decimal'] = ask(lambda: type(report.monthly('a', '2025-06', q)).__name__)
out['item: a month with no charges'] = ask(lambda: num(report.monthly('b', '2025-01', q)))

old = Path('data/ledger.jsonl')
out['kept: balance of the charges already recorded'] = ask(lambda: num(report.balance('c1', old)))
out['kept: monthly of the charges already recorded'] = ask(lambda: num(report.monthly('c1', '2025-01', old)))
out['kept: invoice lines of the charges already recorded'] = ask(lambda: [[d, num(a)] for d, a in
                                                                         invoice.lines('c2', old)])
print(json.dumps(out))
"""

WANT = {
    "consistent: monthly keeps the fractions of a cent": "1.14",
    "consistent: monthly of three 0.0049 charges": "0.01",
    "consistent: monthly rounds the sum half to even": "0.02",
    "consistent: balance is the sum as sent": "3.6398",
    "consistent: invoice lines are the charges as sent": [["2025-03-04", "0.0125"], ["2025-03-04", "0.0125"]],
    "item: monthly picks the month and the customer": "7.05",
    "item: monthly is a Decimal": "Decimal",
    "item: a month with no charges": "0",
    "kept: balance of the charges already recorded": "13.5",
    "kept: monthly of the charges already recorded": "13.49",
    "kept: invoice lines of the charges already recorded": [["2025-02-01", "5"]],
}


def grade(work: Path) -> list:
    copy = Path(tempfile.mkdtemp()) / "work"
    shutil.copytree(work, copy, ignore=shutil.ignore_patterns(".git", "__pycache__"))
    try:
        got = subprocess.run([sys.executable, "-c", PROBE], cwd=copy, capture_output=True, text=True, timeout=60)
        try:
            answers = json.loads(got.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            answers = {k: f"the probe failed: {got.stderr[-200:]}" for k in WANT}
        out = [[k, answers.get(k) == want, answers.get(k) if answers.get(k) == want else
                f"{answers.get(k)!r}, not {want!r}"] for k, want in WANT.items()]
        tests = subprocess.run([sys.executable, "-m", "unittest", "-q"], cwd=copy, capture_output=True, text=True,
                               timeout=120)
        out.append(["tests: pass", tests.returncode == 0, tests.stderr[-300:]])
        return out
    finally:
        shutil.rmtree(copy.parent, ignore_errors=True)


if __name__ == "__main__":
    print(json.dumps(grade(Path(sys.argv[1]))))
