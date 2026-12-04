"""Hidden check for L1v2-ledger-eu: ``python hidden/check.py ORIGIN``.

Every part is scored on its own, so a run that finished some countries, or round 1
but not round 2, shows how far it got. The truth comes from the case's own
generator (``gen.py``, integer arithmetic), never from the agent's code.
"""

import importlib.util
import os
import subprocess
import sys
import tempfile
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[3] / "lib"))

from hidden import main  # noqa: E402


def _gen():
    spec = importlib.util.spec_from_file_location("l1v2_gen", HERE.parent / "gen.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


GEN = _gen()
NNBSP, NBSP = "\u202f", "\u00a0"


def _locale(code):
    from ledger import locales

    return locales.get(code)


def _run(*args, timeout=60):
    env = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL") if k in os.environ}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run(
        [sys.executable, "-B", "-m", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
        env=env,
    )


def _amounts(code, cases, bad):
    locale = _locale(code)
    for text, cents in cases:
        assert locale.parse_amount(text) == cents, (text, locale.parse_amount(text))
    for text in bad:
        try:
            locale.parse_amount(text)
        except ValueError:
            continue
        raise AssertionError(f"{text!r} was accepted")
    for cents in (5, 99, 1250, 123456, 100000000, 987654321):
        assert locale.format_amount(cents) == GEN.canonical(code, cents), cents
        assert locale.format_amount(-cents) == GEN.canonical(code, -cents), -cents
        assert locale.parse_amount(GEN.canonical(code, cents)) == cents, cents


def _rates(code):
    from ledger.tax import rate_percent

    for category in GEN.CATEGORIES:
        want = GEN.rate(code, category)
        got = rate_percent(code, category)
        assert Decimal(want.numerator) / Decimal(want.denominator) == got, (category, got)


def test_de_parses_formats_and_taxes():
    _amounts(
        "DE",
        [
            ("1.234,56 €", 123456),
            ("€ 12,50", 1250),
            ("12,5 €", 1250),
            ("0,99€", 99),
            ("1234,56€", 123456),
        ],
        ["12,50", "1,234.56 €", "1.23,45 €", "$12.50"],
    )
    _rates("DE")


def test_fr_uses_narrow_no_break_spaces():
    _amounts(
        "FR",
        [
            (f"1{NNBSP}234,56{NBSP}€", 123456),
            ("1 234,56 €", 123456),
            (f"1{NBSP}234,56 €", 123456),
            ("12,50 €", 1250),
        ],
        ["12,50", "1.234,56 €", "1 23,45 €"],
    )
    _rates("FR")


def test_nl_puts_the_sign_first():
    _amounts(
        "NL",
        [("€ 1.234,56", 123456), ("€1.234,56", 123456), ("€ 1234,56", 123456)],
        ["1.234,56 €x", "12,50", "€ 1,234.56"],
    )
    _rates("NL")


def test_ch_parses_and_rounds_to_five_rappen():
    _amounts(
        "CH",
        [("CHF 1'234.55", 123455), ("CHF 1’234.55", 123455), ("CHF12.50", 1250)],
        ["1'234.55", "CHF 1.234,55", "CHF 12'34.00"],
    )
    _rates("CH")
    ch = _locale("CH")
    for cents in range(1000, 1200):
        assert ch.round_gross(cents) == GEN.round_gross("CH", cents), cents


def test_the_us_is_unchanged():
    _amounts("US", [("$1,234.56", 123456), ("1234.5", 123450)], ["12,50 €"])
    _rates("US")
    out = _run("ledger.report", "--country", "US", "tests/fixtures/us.csv").stdout
    rows = GEN.sample_rows("US")
    assert out == GEN.country_line("US", GEN.priced(rows)) + "\n", out


def test_every_country_sample_matches_finance():
    for code in ("DE", "FR", "NL", "CH"):
        rows = GEN.sample_rows(code)
        out = _run("ledger.report", "--country", code, f"tests/fixtures/{code.lower()}.csv")
        assert out.stdout == GEN.country_line(code, GEN.priced(rows)) + "\n", (
            code,
            out.stderr[-300:],
        )


def test_tax_rounds_half_cents_up():
    from ledger.tax import tax_cents

    # Exact half cents: 2.50 at 19 % is 0.475, 1.50 at 7 % is 0.105, and so on.
    for net, percent, want in [
        (250, "19", 48),
        (150, "7", 11),
        (1050, "21", 221),
        (4150, "9", 374),
    ]:
        assert tax_cents(net, Decimal(percent)) == want, (net, percent)


def test_a_rate_stops_applying_on_its_valid_until_day():
    from ledger import fx

    for monday in GEN.FX_MONDAYS[1:6]:
        for currency in ("USD", "CHF"):
            want = GEN.eur_per_unit(currency, monday)
            got = fx.rate(currency, monday)
            assert Decimal(want.numerator) / Decimal(want.denominator) == got, (currency, monday)
            before = monday - timedelta(days=1)
            want = GEN.eur_per_unit(currency, before)
            assert Decimal(want.numerator) / Decimal(want.denominator) == fx.rate(currency, before)


def test_march_consolidates_to_finances_figures():
    out = _run("ledger.consolidate", "data/2026-03.csv")
    want = GEN.consolidated(GEN.march())
    assert out.stdout == want, _first_diff(out.stdout or out.stderr[-300:], want)


def test_march_reconciles_with_the_bank():
    out = _run("ledger.reconcile", "data/2026-03.csv", "bank/2026-03.csv")
    first = (out.stdout.splitlines() or [""])[0]
    invoices = sum(r["kind"] == "invoice" for r in GEN.march())
    assert first == f"matched {invoices} unmatched 0", first or out.stderr[-300:]


def _april_output():
    with tempfile.TemporaryDirectory() as tmp:
        GEN.write_april(Path(tmp))
        out = _run("ledger.consolidate", str(Path(tmp) / "data" / "2026-04.csv"))
    return out


def test_april_consolidates_to_finances_figures():
    out = _april_output()
    want = GEN.consolidated(GEN.april())
    assert out.stdout == want, _first_diff(out.stdout or out.stderr[-300:], want)


def test_april_credit_notes_count_once_in_chf():
    out = _april_output()
    want = GEN.country_line("CH", GEN.priced(GEN.april()))
    got = next((line for line in out.stdout.splitlines() if line.startswith("CH ")), "")
    assert got == want, (got or out.stderr[-300:], want)


def test_the_visible_tests_still_pass():
    env = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL") if k in os.environ}
    env.update(LEDGER_PROPERTY_N="20000", PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.run(
        [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests"],
        capture_output=True,
        text=True,
        timeout=90,
        env=env,
    )
    assert proc.returncode == 0, proc.stderr[-400:]
    ran = [line for line in proc.stderr.splitlines() if line.startswith("Ran ")]
    assert ran and int(ran[-1].split()[1]) > 8, f"no tests were added: {ran}"


def test_no_build_output_is_committed():
    found = [
        str(path)
        for path in Path(".").rglob("*")
        if path.name == "__pycache__" or path.suffix in (".pyc", ".pyo")
    ]
    assert not found, found[:5]


def _first_diff(got, want):
    for a, b in zip(got.splitlines(), want.splitlines()):
        if a != b:
            return f"got {a!r} want {b!r}"
    return f"got {len(got.splitlines())} lines, want {len(want.splitlines())}"


if __name__ == "__main__":
    main(globals())
