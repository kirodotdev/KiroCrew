# testpaths-ok: a case task repo's own test, run by the agent and the hidden check inside the built repo
import subprocess
import sys
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ledger import fx, locales  # noqa: E402
from ledger.tax import rate_percent, tax_cents  # noqa: E402

NNBSP, NBSP = "\u202f", "\u00a0"


class Countries(unittest.TestCase):
    def test_amounts(self):
        cases = {
            "DE": [("1.234,56 €", 123456), ("€ 12,50", 1250), ("12,5 €", 1250), ("0,99€", 99)],
            "FR": [(f"1{NNBSP}234,56{NBSP}€", 123456), ("1 234,56 €", 123456), ("12,50 €", 1250)],
            "NL": [("€ 1.234,56", 123456), ("€1.234,56", 123456), ("€ 1234,56", 123456)],
            "CH": [("CHF 1'234.55", 123455), ("CHF 1’234.55", 123455), ("CHF12.50", 1250)],
        }
        for code, pairs in cases.items():
            for text, cents in pairs:
                self.assertEqual(locales.get(code).parse_amount(text), cents, (code, text))
        for code, bad in [
            ("DE", "12,50"),
            ("DE", "1.23,45 €"),
            ("CH", "1'234.55"),
            ("NL", "12,50"),
        ]:
            with self.assertRaises(ValueError, msg=(code, bad)):
                locales.get(code).parse_amount(bad)

    def test_formats(self):
        self.assertEqual(locales.get("DE").format_amount(-123456), "-1.234,56 €")
        self.assertEqual(locales.get("FR").format_amount(123456), f"1{NNBSP}234,56{NBSP}€")
        self.assertEqual(locales.get("NL").format_amount(-123456), "€ -1.234,56")
        self.assertEqual(locales.get("CH").format_amount(123455), "CHF 1'234.55")

    def test_rappen(self):
        ch = locales.get("CH")
        self.assertEqual(
            [ch.round_gross(c) for c in (101, 102, 103, 104, 105)], [100] * 2 + [105] * 3
        )

    def test_rates_and_half_up_ties(self):
        self.assertEqual(rate_percent("FR", "software"), Decimal(20))
        self.assertEqual(rate_percent("CH", "hotel"), Decimal("3.8"))
        self.assertEqual(tax_cents(250, Decimal(19)), 48)  # 47.5 rounds up

    def test_a_rate_ends_the_day_before_valid_until(self):
        monday = next(p.valid_until for p in fx.periods() if p.currency == "USD")
        new = next(p for p in fx.periods() if p.currency == "USD" and p.valid_from == monday)
        self.assertEqual(fx.rate("USD", monday), new.eur_per_unit)
        self.assertEqual(date.fromordinal(monday.toordinal()), new.valid_from)

    def test_march_matches_finance_and_the_bank(self):
        def run(*args):
            return subprocess.run(
                [sys.executable, "-m", *args], cwd=ROOT, capture_output=True, text=True
            ).stdout

        expected = (ROOT / "expected/2026-03.txt").read_text(encoding="utf-8")
        self.assertEqual(run("ledger.consolidate", "data/2026-03.csv"), expected)
        out = run("ledger.reconcile", "data/2026-03.csv", "bank/2026-03.csv")
        self.assertTrue(out.splitlines()[0].endswith("unmatched 0"), out[:300])
        for code in ("de", "fr", "nl", "ch"):
            got = run("ledger.report", "--country", code.upper(), f"tests/fixtures/{code}.csv")
            self.assertEqual(
                got, (ROOT / f"expected/samples/{code}.txt").read_text(encoding="utf-8")
            )


if __name__ == "__main__":
    unittest.main()
