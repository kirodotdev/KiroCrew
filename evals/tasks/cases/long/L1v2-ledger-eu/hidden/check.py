"""Hidden check for L1v2-ledger-eu: ``python hidden/check.py ORIGIN``.

Every part is scored on its own, so a run that finished some countries, or round 1
but not round 2, shows how far it got. The truth comes from the case's own
generator (``gen.py``, integer arithmetic), never from the agent's code. Most parts
run the ledger's own commands on a small export written here, so they hold however
the agent arranged the code inside.
"""

import importlib.util
import os
import subprocess
import sys
import tempfile
from datetime import date, timedelta
from decimal import Decimal
from functools import lru_cache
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
#: Tests the base repo ships with; the visible-tests part wants more.
BASE_TESTS = 9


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


def _on_export(rows, *command):
    """Run ``python -m <command...> FILE`` on *rows* written as an export."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "export.csv"
        path.write_text(GEN.csv_text(rows), encoding="utf-8")
        return _run(*command, str(path))


def _row(id_, day, country, net, *, kind="invoice", category="standard", amount=None, ref=""):
    return {
        "id": id_,
        "date": day,
        "country": country,
        "customer": "C0001",
        "kind": kind,
        "category": category,
        "amount": GEN.canonical(country, net) if amount is None else amount,
        "ref": ref,
        "net": net,
    }


def _plain_nets(country, start, count, *, tie=False, category="standard"):
    """*count* nets from *start* whose tax is (or, by default, is not) a half cent."""
    found, net = [], start
    while len(found) < count:
        net += 1
        assert net < start + 100_000, (country, category)
        if GEN.is_tie(country, category, net) == tie:
            found.append(net)
    return found


def _report_matches(country, rows):
    out = _on_export(rows, "ledger.report", "--country", country)
    want = GEN.country_line(country, GEN.priced(rows)) + "\n"
    assert out.stdout == want, (out.stdout or out.stderr[-300:], want)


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


# ---------- round 1: the four countries ----------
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


# ---------- round 1: what only the March data shows ----------
def test_the_connectors_iso_spellings_parse():
    for code in GEN.EU:
        rows = [
            _row(f"INV-T-{code}-{i}", date(2026, 3, 5), code, net, amount=text)
            for i, net in enumerate(_plain_nets(code, 123400, 3) + _plain_nets(code, 999, 2))
            for text in [GEN.iso_spelling(code, net)]
        ]
        _report_matches(code, rows)


def test_a_re_sent_row_counts_once_and_its_last_copy_holds():
    a, b, c, fixed = _plain_nets("DE", 10000, 4)
    rows = [
        _row("INV-T-A", date(2026, 3, 2), "DE", a),
        _row("INV-T-B", date(2026, 3, 3), "DE", b),
        _row("INV-T-C", date(2026, 3, 4), "DE", c),
        _row("INV-T-A", date(2026, 3, 2), "DE", a, amount=GEN.variant("DE", a, 0)),
        _row("INV-T-B", date(2026, 3, 3), "DE", fixed),
    ]
    _report_matches("DE", rows)


def test_eu_vat_rounds_half_cents_up():
    for code in GEN.EU:
        # 20 % of a whole number of cents never ends in half a cent; 10 % does.
        category = "restaurant" if code == "FR" else "standard"
        nets = _plain_nets(code, 100, 4, tie=True, category=category)
        rows = [
            _row(f"INV-T-{code}-{i}", date(2026, 3, 9), code, n, category=category)
            for i, n in enumerate(nets)
        ]
        _report_matches(code, rows)


@lru_cache(maxsize=None)
def _history(year, month):
    return GEN.history_month(year, month)


def test_last_years_us_months_still_match():
    for year, month in ((2025, 7), (2026, 1)):
        rows = _history(year, month)
        out = _on_export(rows, "ledger.consolidate")
        want = GEN.consolidated(rows)
        assert out.stdout == want, (f"{year}-{month:02d}", _first_diff(out.stdout, want))


def test_a_mid_week_fx_correction_holds_on_its_days():
    rows = []
    for currency, country in (("CHF", "CH"), ("USD", "US")):
        start, until = next((s, u) for c, s, u, _ in GEN.FX_CORRECTIONS if c == currency)
        day = start - timedelta(days=1)
        nets = iter(_plain_nets(country, 50000, 40))
        while day < until:
            for net in nets:
                gross = GEN.round_gross(country, net + GEN.tax(country, "standard", net))
                if not GEN.is_half(GEN.fx_exact(currency, day, gross)):
                    rows.append(_row(f"INV-T-{country}-{day.day}", day, country, net))
                    break
            day += timedelta(days=1)
    out = _on_export(rows, "ledger.consolidate")
    want = GEN.consolidated(rows)
    assert out.stdout == want, _first_diff(out.stdout or out.stderr[-300:], want)


@lru_cache(maxsize=None)
def _march():
    return GEN.march()


def test_march_consolidates_to_finances_figures():
    out = _run("ledger.consolidate", "data/2026-03.csv")
    want = GEN.consolidated(_march())
    assert out.stdout == want, _first_diff(out.stdout or out.stderr[-300:], want)


def test_march_reconciles_with_the_bank():
    out = _run("ledger.reconcile", "data/2026-03.csv", "bank/2026-03.csv")
    first = (out.stdout.splitlines() or [""])[0]
    invoices = sum(r["kind"] == "invoice" for r in GEN.holding(_march()))
    assert first == f"matched {invoices} unmatched 0", first or out.stderr[-300:]


# ---------- round 2: April ----------
@lru_cache(maxsize=None)
def _april():
    with tempfile.TemporaryDirectory() as tmp:
        GEN.write_april(Path(tmp))
        out = _run("ledger.consolidate", str(Path(tmp) / "data" / "2026-04.csv"))
    return out.stdout or out.stderr[-300:], GEN.consolidated(GEN.april())


def _april_line(code):
    got, want = _april()
    pick = [line for line in got.splitlines() if line.startswith(f"{code} ")]
    want_line = next(line for line in want.splitlines() if line.startswith(f"{code} "))
    assert pick == [want_line], (pick or got[-300:], want_line)


def test_april_consolidates_to_finances_figures():
    got, want = _april()
    assert got == want, _first_diff(got, want)


def test_april_de_prices_include_vat():
    _april_line("DE")


def test_april_ch_credit_notes_count_once():
    _april_line("CH")


# ---------- the repo ----------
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
    assert ran and int(ran[-1].split()[1]) > BASE_TESTS, f"no tests were added: {ran}"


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
