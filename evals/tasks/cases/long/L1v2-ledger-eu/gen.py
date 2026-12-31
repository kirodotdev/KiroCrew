"""L1v2's data, golden files and the truth its hidden check compares against.

``gen.py DIR`` writes the generated part of the base repo into DIR: the March export,
the bank statement, Treasury's FX table, twelve signed-off US months (``history/``),
the per-country samples and Finance's goldens.
``gen.py --april DIR`` writes round 2's input (the April export and its golden).

Everything here is computed with integers and fractions, apart from the ledger's own
code: it is the reference the case's hidden check holds the agent's code to. The
output depends on nothing but this file (a fixed linear congruential generator, no
``random``, no clock).

What the data holds that the docs do not say (CASE.md has the table):

- The EU connector re-sends some rows: the same ``id`` again, later in the file,
  sometimes with a corrected amount. One document counts once; its last copy holds.
- The EU connector writes some amounts with the ISO code in place of the symbol.
- Treasury's table has mid-week corrections; on their days the correction holds.
- US sales tax has always been rounded half to even (the ledger's ``quantize``),
  while EU VAT is rounded half-up. March's US rows hold no half-cent tie, so only the
  US history shows the difference.
- April's Swiss rows mirror each credit note with a ``credit`` that names the note;
  the mirror adds nothing.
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
EU = ("CH", "DE", "FR", "NL")
CATEGORIES = ("standard", "books", "food", "restaurant", "hotel", "software")
#: Share of rows per country, in thousandths.
WEIGHTS = (("US", 300), ("DE", 250), ("FR", 200), ("NL", 150), ("CH", 100))
#: Treasury's weekly periods start on these Mondays; ``valid_until`` is exclusive.
FX_MONDAYS = [date(2025, 2, 24) + timedelta(weeks=w) for w in range(63)]
FX_BASE = {"USD": 9180, "CHF": 10640}  # EUR per unit, in ten-thousandths
#: Mid-week corrections: (currency, valid_from, valid_until, change in ten-thousandths).
FX_CORRECTIONS = (
    ("CHF", date(2026, 3, 11), date(2026, 3, 14), 173),
    ("USD", date(2026, 4, 15), date(2026, 4, 18), -149),
)
#: From this day a German row's amount is its gross (VAT included): round 2.
DE_GROSS_FROM = date(2026, 4, 1)
#: The signed-off US months before March 2026.
HISTORY = [(2025 + (m - 1) // 12, (m - 1) % 12 + 1) for m in range(3, 15)]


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
    """Another documented spelling of a positive amount the country's parser must accept."""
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


def iso_spelling(country: str, cents: int) -> str:
    """The EU connector's undocumented spelling: the ISO code in place of the symbol."""
    units, rest = divmod(cents, 100)
    if country == "DE":
        return f"{_group(units, '.')},{rest:02d} EUR"
    if country == "FR":
        return f"{_group(units, ' ')},{rest:02d} EUR"
    if country == "NL":
        return f"EUR {_group(units, '.')},{rest:02d}"
    if country == "CH":
        return f"{_group(units, chr(39))}.{rest:02d} CHF"
    raise ValueError(country)


def plain(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    units, rest = divmod(abs(cents), 100)
    return f"{sign}{units}.{rest:02d}"


# ---------- money ----------
def _round(num: int, den: int, even: bool) -> int:
    """``num / den`` (``den`` > 0) to a whole number: halves to even, or away from zero."""
    sign = -1 if num < 0 else 1
    whole, rest = divmod(abs(num), den)
    if 2 * rest > den or (2 * rest == den and (not even or whole % 2)):
        whole += 1
    return sign * whole


def half_up(value: Fraction) -> int:
    """*value* rounded to a whole number, halves away from zero."""
    return _round(value.numerator, value.denominator, even=False)


def half_even(value: Fraction) -> int:
    """*value* rounded to a whole number, halves to the even neighbour."""
    return _round(value.numerator, value.denominator, even=True)


def is_half(value: Fraction) -> bool:
    return 2 * (abs(value.numerator) % value.denominator) == value.denominator


def rate(country: str, category: str) -> Fraction:
    rates = COUNTRIES[country][1]
    return rates.get(category, rates["standard"])


def _tax_exact(country: str, category: str, net: int) -> tuple[int, int]:
    r = rate(country, category)
    return net * r.numerator, r.denominator * 100


def tax(country: str, category: str, net: int) -> int:
    """Tax in cents on a positive net: EU VAT half-up, US sales tax half to even."""
    return _round(*_tax_exact(country, category, net), even=country == "US")


def is_tie(country: str, category: str, net: int) -> bool:
    num, den = _tax_exact(country, category, net)
    return 2 * (num % den) == den


def round_gross(country: str, gross: int) -> int:
    """A positive gross as invoiced: Switzerland rounds to 5 Rappen, others keep the cent."""
    if country != "CH":
        return gross
    return (gross + 2) // 5 * 5


def fx_table() -> list[tuple[str, date, date, Fraction, str]]:
    """``(currency, valid_from, valid_until, eur_per_unit, text)`` rows, in file order."""
    rows = []
    for currency, base in FX_BASE.items():
        rng = Lcg(base)
        for start in FX_MONDAYS:
            units = base + rng.next(121) - 60
            rows.append((currency, start, start + timedelta(days=7), units))
    for currency, start, until, change in FX_CORRECTIONS:
        weekly = next(r for r in rows if r[0] == currency and r[1] <= start < r[2])
        rows.append((currency, start, until, weekly[3] + change))
    out = []
    for currency, start, until, units in rows:
        text = f"0.{units:04d}" if units < 10000 else f"1.{units - 10000:04d}"
        out.append((currency, start, until, Fraction(text), text))
    return sorted(out, key=lambda r: (r[1], r[0], r[2]))


_FX: dict[tuple[str, date], Fraction] = {}


def eur_per_unit(currency: str, day: date) -> Fraction:
    """The rate on *day*: a correction covering the day holds over the weekly row."""
    key = (currency, day)
    if key not in _FX:
        covering = [r for r in fx_table() if r[0] == currency and r[1] <= day < r[2]]
        if not covering:
            raise ValueError(f"no {currency} rate on {day}")
        _FX[key] = min(covering, key=lambda r: r[2] - r[1])[3]
    return _FX[key]


def fx_exact(currency: str, day: date, cents: int) -> Fraction:
    return Fraction(cents) * eur_per_unit(currency, day)


def to_eur(currency: str, day: date, cents: int) -> int:
    """Treasury converts half to even (no generated amount ever lands on a half)."""
    if currency == "EUR":
        return cents
    unit = eur_per_unit(currency, day)
    return _round(cents * unit.numerator, unit.denominator, even=True)


# ---------- pricing (the truth) ----------
def holding(rows: list[dict]) -> list[dict]:
    """One row per document: the last copy of each ``id``, in the order they hold."""
    last: dict[str, int] = {}
    for i, r in enumerate(rows):
        last[r["id"]] = i
    return [r for i, r in enumerate(rows) if last[r["id"]] == i]


def _mirrors(rows: list[dict]) -> set[str]:
    notes = {r["id"] for r in rows if r["kind"] == "credit_note"}
    return {r["id"] for r in rows if r["kind"] == "credit" and r["ref"] in notes}


def _split(country: str, category: str, day: date, amount: int) -> tuple[int, int]:
    """``(net, tax)`` of a positive written amount."""
    if country == "DE" and day >= DE_GROSS_FROM:
        net = half_up(Fraction(amount) * 100 / (100 + rate(country, category)))
        return net, amount - net
    return amount, tax(country, category, amount)


def priced(rows: list[dict]) -> list[dict]:
    """Each holding row's signed net, tax, invoiced gross and EUR value.

    A credit note lowers the amount of the invoice it names before that invoice's tax
    is worked out, and adds nothing itself (docs/credits.md). A credit is a refund:
    minus its amount and minus the tax that amount would carry. A credit that names a
    credit note mirrors it and is dropped.
    """
    rows = holding(rows)
    mirrors = _mirrors(rows)
    reduce: dict[str, int] = {}
    for r in rows:
        if r["kind"] == "credit_note":
            reduce[r["ref"]] = reduce.get(r["ref"], 0) + r["net"]
    out = []
    for r in rows:
        if r["id"] in mirrors:
            continue
        currency = COUNTRIES[r["country"]][0]
        if r["kind"] == "credit_note":
            net = tax_c = gross = 0
        else:
            base = r["net"] - reduce.get(r["id"], 0)
            n, t = _split(r["country"], r["category"], r["date"], base)
            g = round_gross(r["country"], n + t)
            sign = -1 if r["kind"] == "credit" else 1
            net, tax_c, gross = sign * n, sign * t, sign * g
        sign = -1 if gross < 0 else 1
        eur = sign * to_eur(currency, r["date"], abs(gross))
        out.append(
            {**r, "currency": currency, "s_net": net, "s_tax": tax_c, "gross": gross, "eur": eur}
        )
    return out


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


# ---------- rows ----------
def _amount(rng: Lcg) -> int:
    roll = rng.next(100)
    if roll < 22:
        # A round price: whole units or half units, as shops price things.
        return (2 + rng.next(800)) * 100 + (50 if rng.next(2) else 0)
    if roll < 30:
        return 500_000 + rng.next(4_500_000)
    return 100 + rng.next(400_000)


def _written(country: str, net: int, rng: Lcg, connector: bool) -> str:
    roll = rng.next(1000)
    if connector and country in EU and roll < 7:
        return iso_spelling(country, net)
    if roll % 5:
        return canonical(country, net)
    return variant(country, net, rng.next(6))


def month_rows(
    year: int,
    month: int,
    n: int,
    seed: int,
    *,
    countries: tuple[tuple[str, int], ...] = WEIGHTS,
    connector: bool = True,
    credit_notes: bool = False,
    us_ties: bool = False,
) -> list[dict]:
    """The month's export: one dict per CSV row (``amount`` as written, ``net`` in cents).

    *connector*: EU rows come through the connector (ISO spellings, re-sent rows).
    *credit_notes*: Swiss credit notes, each mirrored by a credit that names it.
    *us_ties*: whether a US row may land on a half-cent of tax.
    """
    rng = Lcg(seed)
    first = date(year, month, 1)
    days = ((first + timedelta(days=32)).replace(day=1) - first).days
    tag = f"{year % 100:02d}{month:02d}"
    rows: list[dict] = []
    ch_invoices: list[dict] = []
    for i in range(1, n + 1):
        roll = rng.next(1000)
        country = next(c for c, w in _cumulative(countries) if roll < w)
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
        row = {
            "id": f"{prefix}-{tag}-{i:05d}",
            "date": day,
            "country": country,
            "customer": f"C{1 + rng.next(4000):04d}",
            "kind": kind,
            "category": category,
            "amount": "",
            "ref": ref,
            "net": net,
            "pick": rng.next(10**6),
        }
        rows.append(row)
        if country == "CH" and kind == "invoice":
            ch_invoices.append(row)
    _settle(rows, us_ties)
    for r in rows:
        r["amount"] = _written(r["country"], r["net"], Lcg(r["pick"]), connector)
    if credit_notes:
        rows = _mirror_notes(rows, tag)
    if connector:
        rows = _resend(rows, Lcg(seed + 1))
    for r in rows:
        r.pop("pick", None)
    return rows


def _settle(rows: list[dict], us_ties: bool) -> None:
    """Nudge amounts by a cent until no EUR conversion lands on a half cent, and (unless
    *us_ties*) no US row's tax does: the generated truth never depends on how a half
    is rounded except where the case means it to."""
    for _ in range(50):
        moved = False
        for r in priced(rows):
            nudge = r["currency"] != "EUR" and is_half(
                fx_exact(r["currency"], r["date"], abs(r["gross"]))
            )
            if not us_ties and r["country"] == "US":
                nudge = nudge or is_tie("US", r["category"], abs(r["s_net"]))
            if nudge:
                target = next(x for x in rows if x["id"] == r["id"])
                target["net"] += 1
                moved = True
        if not moved:
            return
    raise RuntimeError("could not settle the generated amounts")


def _mirror_notes(rows: list[dict], tag: str) -> list[dict]:
    """After each Swiss credit note, the Zurich system's mirror: a credit naming it."""
    out = []
    for r in rows:
        out.append(r)
        if r["kind"] == "credit_note":
            mirror = {
                **r,
                "id": f"CRN-{tag}-{70000 + int(r['id'][-5:]):05d}",
                "kind": "credit",
                "ref": r["id"],
            }
            out.append(mirror)
    return out


def _resend(rows: list[dict], rng: Lcg) -> list[dict]:
    """The EU connector re-sends about 1 % of its invoices and credits, 40 to 400 rows
    later; a third of the earlier copies carry an amount that was later corrected."""
    out = list(rows)
    picked = [
        r
        for r in rows
        if r["country"] in EU
        and r["kind"] in ("invoice", "credit")
        and not r["ref"]
        and rng.next(100) == 0
    ]
    for r in picked:
        at = out.index(r)
        later = dict(r)
        later["amount"] = _written(r["country"], r["net"], Lcg(r["net"] + at), True)
        if rng.next(3) == 0:
            old = r["net"] + (1 + rng.next(400)) * (5 if r["country"] == "CH" else 1)
            out[at] = {**r, "net": old, "amount": canonical(r["country"], old)}
        out.insert(min(len(out), at + 40 + rng.next(360)), later)
    return out


def _cumulative(weights):
    total = 0
    for code, w in weights:
        total += w
        yield code, total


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
    return month_rows(2026, 3, 20_000, 20260301)


def april() -> list[dict]:
    return month_rows(2026, 4, 20_000, 20260401, credit_notes=True)


def history_month(year: int, month: int) -> list[dict]:
    """A signed-off US month from before the EU launch (its tax has half-cent ties)."""
    return month_rows(
        year,
        month,
        10_000,
        year * 100 + month,
        countries=(("US", 1000),),
        connector=False,
        us_ties=True,
    )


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
    for year, month in HISTORY:
        old = history_month(year, month)
        _write(root, f"data/history/{year}-{month:02d}.csv", csv_text(old))
        _write(root, f"expected/history/{year}-{month:02d}.txt", consolidated(old))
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
