# testpaths-ok: a case task repo's own test, run by the agent and the hidden check inside the built repo
"""Properties every locale module must hold, over many generated amounts.

The slow part of the suite (about a minute and a half with every country we bill in).
``LEDGER_PROPERTY_N`` sets the number of amounts per locale.
"""

import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ledger import locales  # noqa: E402
from ledger.tax import rate_percent, rates, tax_cents  # noqa: E402

N = int(os.environ.get("LEDGER_PROPERTY_N", "2800000"))


def amounts(seed: int, n: int):
    state = seed
    for _ in range(n):
        state = (state * 6364136223846793005 + 1442695040888963407) % 2**64
        size = (state >> 60) % 4
        yield 1 + (state >> 8) % (10 ** (3 + 2 * size))


class LocaleProperties(unittest.TestCase):
    def test_every_amount_reads_back_as_written(self):
        for code in locales.codes():
            locale = locales.get(code)
            with self.subTest(country=code):
                for cents in amounts(len(code) * 31 + ord(code[0]), N):
                    self.assertEqual(locale.parse_amount(locale.format_amount(cents)), cents)

    def test_a_negative_amount_is_written_with_a_minus_sign(self):
        for code in locales.codes():
            locale = locales.get(code)
            for cents in amounts(7, 200):
                self.assertIn("-", locale.format_amount(-cents))
                self.assertNotIn("-", locale.format_amount(cents))

    def test_the_invoiced_gross_stays_within_half_a_coin(self):
        for code in locales.codes():
            locale = locales.get(code)
            with self.subTest(country=code):
                for cents in amounts(11, N):
                    gross = locale.round_gross(cents)
                    self.assertLessEqual(abs(gross - cents), 2)
                    self.assertEqual(locale.round_gross(gross), gross)

    def test_tax_never_falls_as_the_net_grows(self):
        for code in locales.codes():
            for category in rates(code):
                percent = rate_percent(code, category)
                with self.subTest(country=code, category=category):
                    last = 0
                    for net in range(0, N // 4):
                        tax = tax_cents(net, percent)
                        self.assertGreaterEqual(tax, last)
                        last = tax


if __name__ == "__main__":
    unittest.main()
