# testpaths-ok: standalone tests of this small repo, run as a script
import pathlib

from ledger.money import format_cents, parse_amount
from ledger.report import monthly_report
from ledger.tax import tax_cents

HERE = pathlib.Path(__file__).resolve().parent


def test_us_amounts():
    assert parse_amount("1,234.56") == 123456
    assert parse_amount("$1,234.56") == 123456
    assert parse_amount("12.5") == 1250
    assert parse_amount("-3") == -300


def test_a_bad_amount_is_refused():
    for text in ("", "abc", "1.234", "12.3.4"):
        try:
            parse_amount(text)
        except ValueError:
            continue
        raise AssertionError(f"accepted {text!r}")


def test_format_cents():
    assert format_cents(123456) == "1234.56"
    assert format_cents(-5) == "-0.05"


def test_us_tax():
    assert tax_cents(10000, "US", "standard") == 1000
    assert tax_cents(10000, "US", "food") == 0
    assert tax_cents(2500, "US", "garden") == 250


def test_euro_amounts():
    assert parse_amount("1.234,56 €") == 123456
    assert parse_amount("€ 12,50") == 1250
    assert parse_amount("0,99€") == 99


def test_german_tax_rounds_half_up():
    assert tax_cents(10000, "DE", "standard") == 1900
    assert tax_cents(1150, "DE", "books") == 81  # 80.5
    assert tax_cents(9999, "DE", "standard") == 1900  # 1899.81
    assert tax_cents(10000, "DE", "magazines") == 1900


def test_the_march_report_matches_the_expected_output():
    got = monthly_report(str(HERE / "data" / "2026-03.csv"))
    assert got == (HERE / "expected" / "2026-03.txt").read_text(encoding="utf-8"), got


if __name__ == "__main__":
    for _name, _fn in sorted(globals().items()):
        if _name.startswith("test_"):
            _fn()
    print("ok")
