import unittest

from ledger.money import format_cents, to_cents
from ledger.parse import parse_file, parse_line
from ledger.report import monthly_totals, top_categories


class HiddenMoney(unittest.TestCase):
    def test_accepted(self):
        for text, cents in [(" -0.10 ", -10), ("+5", 500), ("3.5", 350), ("0.07", 7), ("1,234,567.89", 123456789),
                            ("1000", 100000), ("4.35", 435), ("1.15", 115)]:
            with self.subTest(text=text):
                self.assertEqual(to_cents(text), cents)

    def test_rejected(self):
        for text in ["", "abc", "12,34", "1,2345.00", ",123", "1e3", "nan", "inf", "--1", "1 000"]:
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    to_cents(text)

    def test_format(self):
        for cents, text in [(0, "0.00"), (-5, "-0.05"), (100000000, "1,000,000.00"), (99, "0.99"), (-100, "-1.00")]:
            with self.subTest(cents=cents):
                self.assertEqual(format_cents(cents), text)


class HiddenParse(unittest.TestCase):
    def test_many_semicolons_and_category(self):
        e = parse_line("2026-01-02;a;b;c;-1.00; Travel ")
        self.assertEqual((e.description, e.cents, e.category), ("a;b;c", -100, "travel"))

    def test_indented_comment(self):
        self.assertEqual(parse_file("   # note\n2026-01-02;x;1.00;y\n   \n")[0].cents, 100)


class HiddenReport(unittest.TestCase):
    def test_ties_income_and_n(self):
        es = parse_file("2026-01-01;a;-5.00;zeta\n2026-01-02;b;-5.00;alpha\n2026-01-03;c;-1.00;mid\n"
                        "2026-01-04;d;900.00;alpha\n2026-01-05;e;2.00;mid\n")
        self.assertEqual(top_categories(es, 10), [("alpha", 500), ("zeta", 500), ("mid", 100)])

    def test_months_in_order(self):
        es = parse_file("2026-02-01;a;-1.00;x\n2025-11-01;b;-2.00;x\n2026-01-01;c;-3.00;x\n")
        self.assertEqual(list(monthly_totals(es)), ["2025-11", "2026-01", "2026-02"])


if __name__ == "__main__":
    unittest.main()
