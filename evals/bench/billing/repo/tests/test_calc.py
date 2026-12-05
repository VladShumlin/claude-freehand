import unittest
from decimal import Decimal

from billing.calc import invoice_total, line_total


class Calc(unittest.TestCase):
    def test_line(self):
        self.assertEqual(line_total(3, "1.10"), Decimal("3.30"))
        self.assertEqual(line_total(2, "0.333"), Decimal("0.67"))

    def test_invoice(self):
        self.assertEqual(invoice_total([(1, "10.00"), (2, "2.50")], "0.17"), Decimal("17.55"))


if __name__ == "__main__":
    unittest.main()
