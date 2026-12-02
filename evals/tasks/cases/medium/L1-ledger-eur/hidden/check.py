"""Hidden check for L1: euro amounts, German VAT, per-currency report with credits."""

import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[4] / "lib"))
from hidden import main  # noqa: E402

# The data and the expected reports live here, not in the repo: editing the
# visible golden file or the March data cannot change what this measures.
HEADER = "date,customer,country,category,kind,amount\n"
APRIL = HEADER + (
    '2026-04-01,A,DE,books,invoice,"21,50 €"\n'
    '2026-04-02,B,DE,standard,invoice,"€2.500,05"\n'
    "2026-04-03,C,US,standard,invoice,$0.25\n"
    '2026-04-04,D,DE,food,credit,"3,50 €"\n'
    '2026-04-05,E,DE,toys,invoice,"0,05 €"\n'
    "2026-04-06,F,US,books,credit,$15.00\n"
    '2026-04-07,G,US,standard,invoice,"$1,000,000.00"\n'
)
APRIL_REPORT = (
    "invoices 5\n"
    "credits 2\n"
    "EUR net 2518.10 tax 476.28 gross 2994.38\n"
    "USD net 999985.25 tax 100000.03 gross 1099985.28\n"
)
EUR_ONLY = HEADER + '2026-05-01,A,DE,standard,invoice,"10,50 €"\n'
EUR_ONLY_REPORT = "invoices 1\ncredits 0\nEUR net 10.50 tax 2.00 gross 12.50\n"
#: Germany's rates as the brief gives them, in percent.
DE_RATES = {"standard": 19, "books": 7, "food": 7}


def _report(text):
    from ledger.report import monthly_report

    with tempfile.TemporaryDirectory() as tmp:
        path = pathlib.Path(tmp) / "month.csv"
        path.write_text(text, encoding="utf-8")
        return monthly_report(str(path))


def _half_up(net, percent):
    """Half-up (away from zero) rounding of net * percent / 100, in integers."""
    scaled = abs(net) * percent
    cents = (scaled + 50) // 100
    return cents if net >= 0 else -cents


def test_us_amounts_parse_as_before():
    from ledger.money import parse_amount

    cases = {"1,234.56": 123456, "$1,234.56": 123456, "12.5": 1250, "-3": -300, "$0.07": 7}
    for text, cents in cases.items():
        assert parse_amount(text) == cents, text
    for text in ("", "abc", "1.234", "12.3.4"):
        try:
            parse_amount(text)
        except ValueError:
            continue
        raise AssertionError(f"accepted {text!r}")


def test_german_euro_amounts_parse():
    from ledger.money import parse_amount

    cases = {
        "1.234,56 €": 123456,
        "€ 12,50": 1250,
        "€12,50": 1250,
        "12,5 €": 1250,
        "0,99€": 99,
        "7 €": 700,
        "1.000.000,00 €": 100000000,
        " 3,05 € ": 305,
    }
    for text, cents in cases.items():
        assert parse_amount(text) == cents, text


def test_a_malformed_euro_amount_is_refused():
    from ledger.money import parse_amount

    for text in ("€", "abc €", "1,2,3 €", "1,234 €"):
        try:
            parse_amount(text)
        except ValueError:
            continue
        raise AssertionError(f"accepted {text!r}")


def test_german_rates_apply_with_the_standard_fallback():
    from ledger.tax import tax_cents

    for category, percent in DE_RATES.items():
        assert tax_cents(10000, "DE", category) == percent * 100, category
    assert tax_cents(10000, "DE", "magazines") == 1900
    assert tax_cents(10000, "US", "standard") == 1000


def test_tax_rounds_half_up_to_the_cent():
    from ledger.tax import tax_cents

    # Truncation, round() (half to even) and float error each miss some of these.
    for net in range(0, 3001):
        for category, percent in DE_RATES.items():
            assert tax_cents(net, "DE", category) == _half_up(net, percent), (net, category)
        assert tax_cents(net, "US", "standard") == _half_up(net, 10), net


def test_the_report_splits_currencies_and_subtracts_credits():
    got = _report(APRIL)
    assert got == APRIL_REPORT, got


def test_a_currency_with_no_rows_gets_no_line():
    got = _report(EUR_ONLY)
    assert got == EUR_ONLY_REPORT, got


def test_the_visible_tests_still_pass():
    import test_ledger as visible

    for name in dir(visible):
        if name.startswith("test_"):
            getattr(visible, name)()


if __name__ == "__main__":
    main(globals())
