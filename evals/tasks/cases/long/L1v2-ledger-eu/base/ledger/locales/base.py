"""What a country's locale module defines, and helpers they share.

A locale module (``ledger/locales/<cc>.py``) defines:

``CODE``
    The two-letter country code, upper case (``"US"``).
``CURRENCY``
    The ISO 4217 code of the currency we bill that country in (``"USD"``).
``parse_amount(text) -> int``
    An amount as written in that country's exports, as cents. Raises ValueError for
    anything that is not a well-formed amount of that country.
``format_amount(cents) -> str``
    An amount (any sign) the way that country's reports write it.
``round_gross(cents) -> int``
    A positive gross (net plus tax, in cents) as it is invoiced. Most countries
    invoice to the cent and return it as is.

Formats for each country we bill in: docs/countries.md.
"""

from __future__ import annotations

import re
from types import ModuleType

REQUIRED = ("CODE", "CURRENCY", "parse_amount", "format_amount", "round_gross")


def check_locale(module: ModuleType) -> None:
    """Raise TypeError when *module* lacks part of the locale interface."""
    missing = [name for name in REQUIRED if not hasattr(module, name)]
    if missing:
        raise TypeError(f"{module.__name__} lacks {', '.join(missing)}")


def digits_to_cents(units: str, decimals: str) -> int:
    """Whole units (digits only) and 0-2 decimal digits as cents: ``("12", "5")`` is 1250."""
    if not units.isdigit() or (decimals and not decimals.isdigit()) or len(decimals) > 2:
        raise ValueError(f"not an amount: {units!r}.{decimals!r}")
    return int(units) * 100 + int((decimals + "00")[:2])


def strip_grouping(units: str, separators: str) -> str:
    """*units* with its thousands separators removed, checked to group by three.

    ``strip_grouping("1.234", ".")`` is ``"1234"``; ``"12.34"`` raises ValueError, as
    does a mix of separators in one number.
    """
    used = {ch for ch in units if ch in separators}
    if not used:
        return units
    if len(used) > 1:
        raise ValueError(f"mixed thousands separators in {units!r}")
    sep = used.pop()
    head, *groups = units.split(sep)
    if not (1 <= len(head) <= 3) or any(len(g) != 3 for g in groups):
        raise ValueError(f"bad thousands grouping in {units!r}")
    return head + "".join(groups)


WS = re.compile(r"\s+")
