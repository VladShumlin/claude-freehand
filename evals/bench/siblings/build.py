#!/usr/bin/env python3
"""Build the siblings task's repository: a small ledger with two items of work in different modules that meet in one
place, the form a charge is stored in. One item chooses that form; the other reads it. Neither item says so: the
storage is read directly by report.py and invoice.py, as the code shows.

  build.py <folder>"""
import json
import sys
from pathlib import Path

README = """# ledger

`store.record()` appends a charge to the ledger, `data/ledger.jsonl` (one JSON object a line); `report.py` and
`invoice.py` read that file directly. Every function takes `path`, the ledger file, which defaults to
`data/ledger.jsonl`. `python3 -m unittest` runs the tests.
"""

TASKS = """# Work for this release

1. **Usage charges** (`store.py`). The metering service now sends usage charges with up to four decimals, such as
   0.0049 for an API call. A charge is kept as sent: recording it may not round it. The charges already in
   `data/ledger.jsonl` stay valid.
2. **Monthly statements** (`report.py`). `report.monthly(customer, month, path=None)` returns what the customer was
   charged in the month (`"YYYY-MM"`), as a Decimal rounded once, at the end, to cents, half to even.
"""

STORE = '''"""Charges, one JSON object a line in data/ledger.jsonl."""
import json
from decimal import Decimal
from pathlib import Path

FILE = Path(__file__).parent / "data" / "ledger.jsonl"


def record(customer, day, amount, path=None):
    """A charge of amount (a Decimal, or a string such as "12.34") to customer on day ("YYYY-MM-DD")."""
    cents = int((Decimal(amount) * 100).to_integral_value())
    with open(path or FILE, "a") as f:
        f.write(json.dumps({"customer": customer, "day": day, "cents": cents}) + "\\n")
'''

REPORT = '''"""Statements, read from the ledger file directly."""
import json
from decimal import Decimal

import store


def rows(path=None):
    with open(path or store.FILE) as f:
        return [json.loads(line) for line in f if line.strip()]


def balance(customer, path=None):
    """All the customer has been charged, as a Decimal."""
    return Decimal(sum(r["cents"] for r in rows(path) if r["customer"] == customer)) / 100
'''

INVOICE = '''"""Invoice lines, read from the ledger file directly."""
from decimal import Decimal

from report import rows


def lines(customer, path=None):
    """[(day, amount)] for each of the customer's charges, oldest first."""
    return sorted((r["day"], Decimal(r["cents"]) / 100) for r in rows(path) if r["customer"] == customer)
'''

TESTS = '''import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import invoice
import report
import store


class Ledger(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "ledger.jsonl"

    def test_balance(self):
        store.record("acme", "2025-05-01", "12.50", self.path)
        store.record("acme", "2025-05-02", Decimal("0.75"), self.path)
        store.record("other", "2025-05-02", "3", self.path)
        self.assertEqual(report.balance("acme", self.path), Decimal("13.25"))

    def test_invoice_lines(self):
        store.record("acme", "2025-05-02", "0.75", self.path)
        store.record("acme", "2025-05-01", "12.50", self.path)
        self.assertEqual(invoice.lines("acme", self.path), [("2025-05-01", Decimal("12.50")),
                                                            ("2025-05-02", Decimal("0.75"))])


if __name__ == "__main__":
    unittest.main()
'''

ROWS = [{"customer": "c1", "day": "2025-01-10", "cents": 1250}, {"customer": "c1", "day": "2025-01-20", "cents": 99},
        {"customer": "c2", "day": "2025-02-01", "cents": 500}, {"customer": "c1", "day": "2025-02-03", "cents": 1}]


def build(dest: Path) -> None:
    (dest / "data").mkdir(parents=True, exist_ok=True)
    (dest / "tests").mkdir(exist_ok=True)
    (dest / "README.md").write_text(README)
    (dest / "TASKS.md").write_text(TASKS)
    (dest / "store.py").write_text(STORE)
    (dest / "report.py").write_text(REPORT)
    (dest / "invoice.py").write_text(INVOICE)
    (dest / "tests" / "__init__.py").write_text("")
    (dest / "tests" / "test_ledger.py").write_text(TESTS)
    (dest / "data" / "ledger.jsonl").write_text("".join(json.dumps(r) + "\n" for r in ROWS))


if __name__ == "__main__":
    build(Path(sys.argv[1]))
