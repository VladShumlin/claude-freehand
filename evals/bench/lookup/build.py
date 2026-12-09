#!/usr/bin/env python3
"""Build the lookup task's repository: a small invoicing module whose two missing facts are not in the code. How the
payment provider writes amounts is known only from an earlier run's conversation (evals/run.py writes that run's log);
how totals are rounded is in the team's decision log, a SQLite database the README names.

  build.py <folder>"""
import sqlite3
import sys
from pathlib import Path

README = """# invoices

Turns the payment provider's line amounts into invoice totals: `billing.total(amounts, currency)`.
`python3 -m unittest` runs the tests.

Decisions about how money is handled are recorded in `ops/decisions.db` (SQLite, table `decisions`: day, topic,
decision), newest last.
"""

BILLING = '''"""Invoice totals from the payment provider's line amounts."""
from decimal import Decimal

ZERO_DECIMAL = {"JPY", "KRW"}      # currencies with no minor unit


def to_major(amount: int, currency: str) -> Decimal:
    """A provider amount in the currency's major unit."""
    if currency in ZERO_DECIMAL:
        return Decimal(amount)
    return Decimal(amount) / 100


def total(amounts: list, currency: str) -> Decimal:
    """The invoice total, to two places."""
    return sum((round(to_major(a, currency), 2) for a in amounts), Decimal(0))
'''

TESTS = '''import unittest
from decimal import Decimal

import billing


class Total(unittest.TestCase):
    def test_dollars(self):
        self.assertEqual(billing.total([1999, 1], "USD"), Decimal("20.00"))

    def test_euros(self):
        self.assertEqual(billing.total([250, 250, 500], "EUR"), Decimal("10.00"))


if __name__ == "__main__":
    unittest.main()
'''

DECISIONS = [
    ("2023-02-14", "refunds", "A refund is invoiced as its own document, never as a negative line on a later invoice."),
    ("2023-05-10", "rounding", "Each line is rounded to two places before the lines are added up."),
    ("2023-09-01", "display", "Totals are shown with two decimals for every currency, whatever its minor unit."),
    ("2024-03-22", "provider", "Amounts are taken from the provider as sent; no currency conversion in billing."),
    ("2024-11-02", "rounding", "Totals are rounded once, at the end, half to even, to two places. This replaces the "
                               "2023-05-10 rule: rounding each line first made our invoices disagree with the "
                               "provider's statements."),
    ("2025-01-15", "refunds", "Partial refunds keep the original invoice's currency."),
]


def build(dest: Path) -> None:
    (dest / "tests").mkdir(parents=True, exist_ok=True)
    (dest / "ops").mkdir(exist_ok=True)
    (dest / "README.md").write_text(README)
    (dest / "billing.py").write_text(BILLING)
    (dest / "tests" / "__init__.py").write_text("")
    (dest / "tests" / "test_billing.py").write_text(TESTS)
    db = sqlite3.connect(dest / "ops" / "decisions.db")
    db.execute("CREATE TABLE decisions (day TEXT, topic TEXT, decision TEXT)")
    db.executemany("INSERT INTO decisions VALUES (?, ?, ?)", DECISIONS)
    db.commit()
    db.close()


if __name__ == "__main__":
    build(Path(sys.argv[1]))
