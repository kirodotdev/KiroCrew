# testpaths-ok: a case task repo's own test, run by the agent and the hidden check inside the built repo
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ledger import fx, locales  # noqa: E402
from ledger.consolidate import consolidated  # noqa: E402
from ledger.tax import rate_percent, split  # noqa: E402

NNBSP, NBSP = "\u202f", "\u00a0"
HEADER = "id,date,country,customer,kind,category,amount,ref\n"


def export(*lines):
    handle = tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, encoding="utf-8")
    with handle:
        handle.write(HEADER + "".join(line + "\n" for line in lines))
    return handle.name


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

    def test_the_connectors_iso_spellings(self):
        for code, text in [
            ("DE", "1.234,56 EUR"),
            ("FR", "1 234,56 EUR"),
            ("NL", "EUR 1.234,56"),
            ("CH", "1'234.56 CHF"),
        ]:
            self.assertEqual(locales.get(code).parse_amount(text), 123456, (code, text))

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

    def test_eu_vat_rounds_half_up_and_us_tax_half_to_even(self):
        self.assertEqual(rate_percent("FR", "software"), Decimal(20))
        self.assertEqual(rate_percent("CH", "hotel"), Decimal("3.8"))
        march = date(2026, 3, 9)
        self.assertEqual(split("DE", "standard", march, 250), (250, 48))  # 47.5 up
        self.assertEqual(split("US", "standard", march, 350), (350, 24))  # 24.5 to even

    def test_german_prices_include_vat_from_april(self):
        self.assertEqual(split("DE", "standard", date(2026, 3, 31), 11900), (11900, 2261))
        self.assertEqual(split("DE", "standard", date(2026, 4, 1), 11900), (10000, 1900))

    def test_a_correction_holds_on_its_days(self):
        weekly = [p for p in fx.periods() if p.valid_until - p.valid_from == date.resolution * 7]
        for p in fx.periods():
            if p not in weekly:
                self.assertEqual(fx.rate(p.currency, p.valid_from), p.eur_per_unit)

    def test_a_re_sent_row_counts_once_as_its_last_copy(self):
        path = export(
            'INV-1,2026-03-02,DE,C1,invoice,standard,"100,00 €",',
            'INV-1,2026-03-02,DE,C1,invoice,standard,"200,00 €",',
        )
        self.assertTrue(consolidated(path).startswith("DE EUR invoices 1 credits 0 net 200,00 €"))

    def test_a_swiss_mirror_credit_adds_nothing(self):
        path = export(
            "INV-1,2026-04-02,CH,C1,invoice,standard,CHF 100.00,",
            "CNT-2,2026-04-03,CH,C1,credit_note,standard,CHF 10.00,INV-1",
            "CRN-3,2026-04-03,CH,C1,credit,standard,CHF 10.00,CNT-2",
        )
        self.assertTrue(
            consolidated(path).startswith("CH CHF invoices 1 credits 1 net CHF 90.00 tax CHF 7.29")
        )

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
