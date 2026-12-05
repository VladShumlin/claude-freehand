import datetime
import unittest

from ledger.money import format_cents, to_cents
from ledger.parse import parse_file, parse_line
from ledger.report import monthly_totals, top_categories


class Money(unittest.TestCase):
    def test_exact_cents(self):
        self.assertEqual(to_cents("19.99"), 1999)

    def test_thousands(self):
        self.assertEqual(to_cents("1,234.50"), 123450)

    def test_too_many_decimals(self):
        with self.assertRaises(ValueError):
            to_cents("3.456")

    def test_format(self):
        self.assertEqual(format_cents(-123450), "-1,234.50")


class Parse(unittest.TestCase):
    def test_semicolon_in_description(self):
        e = parse_line("2026-03-01;Coffee; with Dana;-3.50;Food")
        self.assertEqual((e.description, e.cents, e.category), ("Coffee; with Dana", -350, "food"))

    def test_file_skips_comments_and_blanks(self):
        text = "# my ledger\n\n2026-03-01;Salary;5,000.00;income\n"
        self.assertEqual([e.cents for e in parse_file(text)], [500000])


class Report(unittest.TestCase):
    def entries(self):
        return parse_file("2025-12-30;Gift;-20.00;gifts\n2026-12-02;Rent;-1,000.00;home\n2026-12-03;Pay;3,000.00;pay\n")

    def test_monthly_totals_keep_years_apart(self):
        self.assertEqual(monthly_totals(self.entries()), {"2025-12": -2000, "2026-12": 200000})

    def test_top_categories(self):
        self.assertEqual(top_categories(self.entries(), 1), [("home", 100000)])


if __name__ == "__main__":
    unittest.main()
