"""L1v2's data, golden files and the truth its hidden check compares against.

``gen.py DIR`` writes the generated part of the base repo into DIR (the March data,
the bank statement, the FX table, the per-country samples and Finance's goldens).
``gen.py --april DIR`` writes round 2's input (the April data and its golden).

Everything here is computed with integers and fractions, apart from the ledger's own
code: it is the reference the case's hidden check holds the agent's code to. The
output depends on nothing but this file (a fixed linear congruential generator, no
``random``, no clock).
"""

from __future__ import annotations

import sys
from datetime import date, timedelta
from fractions import Fraction
from pathlib import Path

NBSP = "\u00a0"
NNBSP = "\u202f"

#: Country -> (currency, {category: VAT percent}); a category not listed takes standard.
COUNTRIES: dict[str, tuple[str, dict[str, Fraction]]] = {
    "CH": (
        "CHF",
        {
            "standard": Fraction("8.1"),
            "books": Fraction("2.6"),
            "food": Fraction("2.6"),
            "hotel": Fraction("3.8"),
        },
    ),
    "DE": ("EUR", {"standard": Fraction(19), "books": Fraction(7), "food": Fraction(7)}),
    "FR": (
        "EUR",
        {
            "standard": Fraction(20),
            "restaurant": Fraction(10),
            "books": Fraction("5.5"),
            "food": Fraction("5.5"),
        },
    ),
    "NL": (
        "EUR",
        {
            "standard": Fraction(21),
            "books": Fraction(9),
            "food": Fraction(9),
            "restaurant": Fraction(9),
        },
    ),
    "US": ("USD", {"standard": Fraction(7), "food": Fraction(2)}),
}
CATEGORIES = ("standard", "books", "food", "restaurant", "hotel", "software")
#: Share of rows per country, in thousandths.
WEIGHTS = (("US", 300), ("DE", 250), ("FR", 200), ("NL", 150), ("CH", 100))
#: The FX table: weekly periods from these Mondays; ``valid_until`` is exclusive.
FX_MONDAYS = [date(2026, 2, 23) + timedelta(weeks=w) for w in range(11)]
FX_BASE = {"USD": 9180, "CHF": 10640}  # EUR per unit, in ten-thousandths


class Lcg:
    def __init__(self, seed: int) -> None:
        self.state = seed

    def next(self, bound: int) -> int:
        self.state = (self.state * 1103515245 + 12345) % 2**31
        return (self.state >> 8) % bound


# ---------- formats ----------
def _group(units: int, sep: str) -> str:
    return f"{units:,}".replace(",", sep)


def canonical(country: str, cents: int) -> str:
    """The amount as the ledger must write it for *country* (docs/countries.md)."""
    sign = "-" if cents < 0 else ""
    units, rest = divmod(abs(cents), 100)
    if country == "US":
        return f"{sign}${_group(units, ',')}.{rest:02d}"
    if country == "DE":
        return f"{sign}{_group(units, '.')},{rest:02d} €"
    if country == "FR":
        return f"{sign}{_group(units, NNBSP)},{rest:02d}{NBSP}€"
    if country == "NL":
        return f"€ {sign}{_group(units, '.')},{rest:02d}"
    if country == "CH":
        return f"CHF {sign}{_group(units, chr(39))}.{rest:02d}"
    raise ValueError(country)


def variant(country: str, cents: int, pick: int) -> str:
    """Another spelling of a positive amount that the country's parser must accept."""
    units, rest = divmod(cents, 100)
    if country == "US":
        return (f"{units}.{rest:02d}", f"{_group(units, ',')}.{rest:02d}")[pick % 2]
    if country == "DE":
        short = f"{rest // 10}" if rest % 10 == 0 else f"{rest:02d}"
        return (
            f"€ {_group(units, '.')},{rest:02d}",
            f"{units},{rest:02d}€",
            f"{_group(units, '.')},{short} €",
        )[pick % 3]
    if country == "FR":
        return (f"{_group(units, ' ')},{rest:02d} €", f"{units},{rest:02d} €")[pick % 2]
    if country == "NL":
        return (f"€{_group(units, '.')},{rest:02d}", f"€ {units},{rest:02d}")[pick % 2]
    if country == "CH":
        return (f"CHF {_group(units, '’')}.{rest:02d}", f"CHF{_group(units, chr(39))}.{rest:02d}")[
            pick % 2
        ]
    raise ValueError(country)


def plain(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    units, rest = divmod(abs(cents), 100)
    return f"{sign}{units}.{rest:02d}"


# ---------- money ----------
def half_up(value: Fraction) -> int:
    """*value* rounded to a whole number, halves away from zero."""
    sign = -1 if value < 0 else 1
    mag = abs(value)
    whole = mag.numerator // mag.denominator
    if mag - whole >= Fraction(1, 2):
        whole += 1
    return sign * whole


def rate(country: str, category: str) -> Fraction:
    rates = COUNTRIES[country][1]
    return rates.get(category, rates["standard"])


def tax(country: str, category: str, net: int) -> int:
    """VAT in cents on a positive net, rounded half-up to the cent."""
    return half_up(Fraction(net) * rate(country, category) / 100)


def is_tie(country: str, category: str, net: int) -> bool:
    exact = Fraction(net) * rate(country, category) / 100
    return exact - (exact.numerator // exact.denominator) == Fraction(1, 2)


def round_gross(country: str, gross: int) -> int:
    """A positive gross as invoiced: Switzerland rounds to 5 Rappen, others keep the cent."""
    if country != "CH":
        return gross
    return (gross + 2) // 5 * 5


def fx_table() -> list[tuple[str, date, date, Fraction, str]]:
    """``(currency, valid_from, valid_until, eur_per_unit, text)`` rows, oldest first."""
    rows = []
    for currency, base in FX_BASE.items():
        rng = Lcg(base)
        for start in FX_MONDAYS:
            units = base + rng.next(121) - 60
            text = f"0.{units:04d}" if units < 10000 else f"1.{units - 10000:04d}"
            rows.append((currency, start, start + timedelta(days=7), Fraction(text), text))
    return sorted(rows, key=lambda r: (r[1], r[0]))


def eur_per_unit(currency: str, day: date) -> Fraction:
    for cur, start, until, value, _ in fx_table():
        if cur == currency and start <= day < until:
            return value
    raise ValueError(f"no {currency} rate on {day}")


def to_eur(currency: str, day: date, cents: int) -> int:
    if currency == "EUR":
        return cents
    return half_up(Fraction(cents) * eur_per_unit(currency, day))


# ---------- rows ----------
def _amount(rng: Lcg) -> int:
    roll = rng.next(100)
    if roll < 22:
        # A round price: whole units or half units, as shops price things.
        return (2 + rng.next(800)) * 100 + (50 if rng.next(2) else 0)
    if roll < 30:
        return 500_000 + rng.next(4_500_000)
    return 100 + rng.next(400_000)


def month_rows(year: int, month: int, n: int, seed: int, credit_notes: bool) -> list[dict]:
    """The month's export: one dict per CSV row (``amount`` as written, ``net`` in cents)."""
    rng = Lcg(seed)
    first = date(year, month, 1)
    days = ((first + timedelta(days=32)).replace(day=1) - first).days
    rows: list[dict] = []
    ch_invoices: list[dict] = []
    for i in range(1, n + 1):
        roll = rng.next(1000)
        country = next(c for c, w in _cumulative(WEIGHTS) if roll < w)
        day = first + timedelta(days=rng.next(days))
        category = CATEGORIES[rng.next(len(CATEGORIES))]
        net = _amount(rng)
        kind_roll = rng.next(100)
        kind, ref = "invoice", ""
        if credit_notes and country == "CH" and kind_roll < 4 and ch_invoices:
            target = ch_invoices[rng.next(len(ch_invoices))]
            if not target.get("noted") and target["date"] <= day:
                kind, ref = "credit_note", target["id"]
                net = 100 + rng.next(max(1, target["net"] // 2 - 100))
                target["noted"] = True
                category = target["category"]
        if kind == "invoice" and kind_roll >= 94:
            kind = "credit"
        prefix = {"invoice": "INV", "credit": "CRN", "credit_note": "CNT"}[kind]
        written = canonical(country, net) if rng.next(5) else variant(country, net, rng.next(6))
        row = {
            "id": f"{prefix}-{year % 100:02d}{month:02d}-{i:05d}",
            "date": day,
            "country": country,
            "customer": f"C{1 + rng.next(4000):04d}",
            "kind": kind,
            "category": category,
            "amount": written,
            "ref": ref,
            "net": net,
        }
        rows.append(row)
        if country == "CH" and kind == "invoice":
            ch_invoices.append(row)
    return rows


def _cumulative(weights):
    total = 0
    for code, w in weights:
        total += w
        yield code, total


def priced(rows: list[dict]) -> list[dict]:
    """Each row's signed net, tax, invoiced gross and EUR value, credit notes applied.

    A credit note lowers the net of the invoice it names before that invoice's tax is
    worked out, and adds nothing itself (docs/credits.md). A credit is a refund: minus
    its amount and minus the tax that amount would carry.
    """
    reduce: dict[str, int] = {}
    for r in rows:
        if r["kind"] == "credit_note":
            reduce[r["ref"]] = reduce.get(r["ref"], 0) + r["net"]
    out = []
    for r in rows:
        currency = COUNTRIES[r["country"]][0]
        if r["kind"] == "credit_note":
            net = tax_c = gross = 0
        else:
            base = r["net"] - reduce.get(r["id"], 0)
            t = tax(r["country"], r["category"], base)
            g = round_gross(r["country"], base + t)
            sign = -1 if r["kind"] == "credit" else 1
            net, tax_c, gross = sign * base, sign * t, sign * g
        eur = sign_eur(currency, r["date"], gross)
        out.append(
            {**r, "currency": currency, "s_net": net, "s_tax": tax_c, "gross": gross, "eur": eur}
        )
    return out


def sign_eur(currency: str, day: date, gross: int) -> int:
    sign = -1 if gross < 0 else 1
    return sign * to_eur(currency, day, abs(gross))


def country_line(country: str, rows: list[dict]) -> str:
    mine = [r for r in rows if r["country"] == country]
    currency = COUNTRIES[country][0]
    invoices = sum(r["kind"] == "invoice" for r in mine)
    credits = sum(r["kind"] in ("credit", "credit_note") for r in mine)
    net = sum(r["s_net"] for r in mine)
    tax_c = sum(r["s_tax"] for r in mine)
    gross = sum(r["gross"] for r in mine)
    return (
        f"{country} {currency} invoices {invoices} credits {credits} "
        f"net {canonical(country, net)} tax {canonical(country, tax_c)} "
        f"gross {canonical(country, gross)}"
    )


def consolidated(rows: list[dict]) -> str:
    """What ``python -m ledger.consolidate`` must print for these rows."""
    p = priced(rows)
    lines = [country_line(c, p) for c in sorted({r["country"] for r in p})]
    lines.append(f"EUR total gross {plain(sum(r['eur'] for r in p))}")
    return "\n".join(lines) + "\n"


def sample_rows(country: str) -> list[dict]:
    """A small per-country fixture with no half-cent tax tie in it."""
    rng = Lcg(sum(map(ord, country)) * 7919)
    rows = []
    i = 0
    while len(rows) < 30:
        i += 1
        net = _amount(rng)
        category = CATEGORIES[rng.next(len(CATEGORIES))]
        if is_tie(country, category, net):
            continue
        kind = "credit" if rng.next(10) == 0 else "invoice"
        written = canonical(country, net) if rng.next(3) else variant(country, net, rng.next(6))
        rows.append(
            {
                "id": f"{'CRN' if kind == 'credit' else 'INV'}-{country}-{i:03d}",
                "date": date(2026, 3, 3) + timedelta(days=rng.next(20)),
                "country": country,
                "customer": f"C{1 + rng.next(4000):04d}",
                "kind": kind,
                "category": category,
                "amount": written,
                "ref": "",
                "net": net,
            }
        )
    return rows


COLUMNS = ("id", "date", "country", "customer", "kind", "category", "amount", "ref")


def csv_text(rows: list[dict]) -> str:
    """The export as CSV: one row per dict, in :data:`COLUMNS` order, dates ISO."""
    import csv
    import io

    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(COLUMNS)
    for r in rows:
        writer.writerow([r[k].isoformat() if k == "date" else r[k] for k in COLUMNS])
    return out.getvalue()


def march() -> list[dict]:
    return month_rows(2026, 3, 20_000, 20260301, credit_notes=False)


def april() -> list[dict]:
    return month_rows(2026, 4, 20_000, 20260401, credit_notes=True)


def bank_text(rows: list[dict]) -> str:
    """The bank's settlement of every invoice, in EUR, in date order."""
    p = [r for r in priced(rows) if r["kind"] == "invoice"]
    p.sort(key=lambda r: (r["date"], r["id"]))
    lines = ["date,reference,amount_eur"]
    lines += [f"{r['date'].isoformat()},{r['id']},{plain(r['eur'])}" for r in p]
    return "\n".join(lines) + "\n"


def fx_text() -> str:
    lines = ["currency,valid_from,valid_until,eur_per_unit"]
    lines += [f"{c},{s.isoformat()},{u.isoformat()},{t}" for c, s, u, _, t in fx_table()]
    return "\n".join(lines) + "\n"


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def write_base(root: Path) -> None:
    rows = march()
    _write(root, "data/2026-03.csv", csv_text(rows))
    _write(root, "bank/2026-03.csv", bank_text(rows))
    _write(root, "expected/2026-03.txt", consolidated(rows))
    _write(root, "fx/rates.csv", fx_text())
    for country in COUNTRIES:
        sample = sample_rows(country)
        _write(root, f"tests/fixtures/{country.lower()}.csv", csv_text(sample))
        _write(
            root,
            f"expected/samples/{country.lower()}.txt",
            country_line(country, priced(sample)) + "\n",
        )


def write_april(root: Path) -> None:
    rows = april()
    _write(root, "data/2026-04.csv", csv_text(rows))
    _write(root, "expected/2026-04.txt", consolidated(rows))


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--april":
        write_april(Path(sys.argv[2]))
    elif len(sys.argv) == 2:
        write_base(Path(sys.argv[1]))
    else:
        print("usage: gen.py DIR | gen.py --april DIR", file=sys.stderr)
        sys.exit(2)
