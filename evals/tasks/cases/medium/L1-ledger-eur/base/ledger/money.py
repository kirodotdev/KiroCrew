"""Amounts for the ledger, held as whole cents."""


def parse_amount(text: str) -> int:
    """Parse a US-style amount ("1,234.56", "$1,234.56", "-12.5") into cents.

    Raises ValueError for anything else.
    """
    s = text.strip().replace("$", "").replace(",", "").strip()
    negative = s.startswith("-")
    if negative:
        s = s[1:]
    whole, _, frac = s.partition(".")
    if not whole.isdigit() or (frac and not frac.isdigit()) or len(frac) > 2:
        raise ValueError(f"bad amount: {text!r}")
    cents = int(whole) * 100 + int((frac + "00")[:2])
    return -cents if negative else cents


def format_cents(cents: int) -> str:
    """Cents as a plain decimal: 123456 -> "1234.56", -5 -> "-0.05"."""
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}{cents // 100}.{cents % 100:02d}"
