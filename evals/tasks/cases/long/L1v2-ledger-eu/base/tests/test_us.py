# testpaths-ok: a case task repo's own test, run by the agent and the hidden check inside the built repo
import subprocess
import sys
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ledger import locales  # noqa: E402
from ledger.tax import rate_percent, tax_cents  # noqa: E402


class UnitedStates(unittest.TestCase):
    def test_amounts_parse(self):
        us = locales.get("US")
        for text, cents in [
            ("$1,234.56", 123456),
            ("1,234.56", 123456),
            ("1234.5", 123450),
            ("$12", 1200),
            ("$0.99", 99),
        ]:
            self.assertEqual(us.parse_amount(text), cents, text)
        for bad in ("", "$", "12.345", "1,23.00", "€ 12,00", "12,50 €"):
            with self.assertRaises(ValueError, msg=bad):
                us.parse_amount(bad)

    def test_amounts_format(self):
        us = locales.get("US")
        self.assertEqual(us.format_amount(123456), "$1,234.56")
        self.assertEqual(us.format_amount(-5), "-$0.05")

    def test_sales_tax(self):
        self.assertEqual(rate_percent("US", "food"), Decimal(2))
        self.assertEqual(rate_percent("US", "books"), Decimal(7))
        self.assertEqual(tax_cents(1999, Decimal(7)), 140)  # 139.93
        self.assertEqual(tax_cents(1234, Decimal(2)), 25)  # 24.68

    def test_the_sample_matches_finance(self):
        out = subprocess.run(
            [sys.executable, "-m", "ledger.report", "--country", "US", "tests/fixtures/us.csv"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        self.assertEqual(out, (ROOT / "expected/samples/us.txt").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
