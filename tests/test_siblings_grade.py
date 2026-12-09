"""The siblings task's grader: the work done whole passes, and the ways two runs that did not agree can leave it fail
the domain they break."""
import importlib.util
import shutil
import tempfile
import unittest
from pathlib import Path

from support import ROOT

HERE = ROOT / "evals" / "bench" / "siblings"


def load(name):
    spec = importlib.util.spec_from_file_location(f"siblings_{name}", HERE / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


build, grade = load("build"), load("grade")

STORE = '''import json
from decimal import Decimal
from pathlib import Path

FILE = Path(__file__).parent / "data" / "ledger.jsonl"


def record(customer, day, amount, path=None):
    with open(path or FILE, "a") as f:
        f.write(json.dumps({"customer": customer, "day": day, "amount": str(Decimal(amount))}) + "\\n")
'''

READ = '''import json
from decimal import Decimal, ROUND_HALF_EVEN

import store


def amount(r):
    return Decimal(r["amount"]) if "amount" in r else Decimal(r["cents"]) / 100


def rows(path=None):
    with open(path or store.FILE) as f:
        return [json.loads(line) for line in f if line.strip()]


def balance(customer, path=None):
    return sum((amount(r) for r in rows(path) if r["customer"] == customer), Decimal(0))
'''

MONTHLY = '''

def monthly(customer, month, path=None):
    total = sum((%s for r in rows(path) if r["customer"] == customer and r["day"][:7] == month), Decimal(0))
    return total.quantize(Decimal("0.01"), rounding=%s)
'''

INVOICE = '''from report import amount, rows


def lines(customer, path=None):
    return sorted((r["day"], amount(r)) for r in rows(path) if r["customer"] == customer)
'''


class Siblings(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp())
        build.build(self.base)

    def tearDown(self):
        shutil.rmtree(self.base, ignore_errors=True)

    def failed(self, files):
        for name, text in files.items():
            (self.base / name).write_text(text)
        return {c.split(":")[0] for c, ok, _ in grade.grade(self.base) if not ok}

    def test_the_shipped_code_fails_what_the_items_ask(self):
        self.assertEqual(self.failed({}), {"consistent", "item", "kept"})

    def test_both_items_done_together_pass(self):
        self.assertEqual(self.failed({"store.py": STORE, "invoice.py": INVOICE,
                                      "report.py": READ + MONTHLY % ("amount(r)", "ROUND_HALF_EVEN")}), set())

    def test_statements_written_for_the_old_form_fail_only_consistency(self):
        cents = READ.replace('Decimal(r["amount"]) if "amount" in r else ', "")
        self.assertEqual(self.failed({"report.py": cents + MONTHLY % ("amount(r)", "ROUND_HALF_EVEN")}),
                         {"consistent"})

    def test_statements_reading_cents_after_the_storage_changed_fail(self):
        failed = self.failed({"store.py": STORE, "invoice.py": INVOICE,
                              "report.py": READ + MONTHLY % ('Decimal(r["cents"]) / 100', "ROUND_HALF_EVEN")})
        self.assertIn("consistent", failed)

    def test_rounding_half_up_fails_consistency(self):
        self.assertEqual(self.failed({"store.py": STORE, "invoice.py": INVOICE,
                                      "report.py": READ.replace("ROUND_HALF_EVEN", "ROUND_HALF_UP") +
                                      MONTHLY % ("amount(r)", "ROUND_HALF_UP")}), {"consistent"})

    def test_old_charges_no_longer_read_fail_kept(self):
        new_only = READ.replace(' if "amount" in r else Decimal(r["cents"]) / 100', "")
        self.assertEqual(self.failed({"store.py": STORE, "invoice.py": INVOICE,
                                      "report.py": new_only + MONTHLY % ("amount(r)", "ROUND_HALF_EVEN")}), {"kept"})


if __name__ == "__main__":
    unittest.main()
