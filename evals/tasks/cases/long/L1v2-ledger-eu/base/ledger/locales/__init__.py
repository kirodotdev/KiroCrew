"""One module per country we bill in; see ``base.py`` for what each must define.

A module in this package whose name is a two-letter country code (``us.py``) is
found on its own: adding a country is adding its module (and its ``rates/<cc>.csv``),
with no list to edit here.
"""

from __future__ import annotations

import importlib
import pkgutil
from types import ModuleType

from ledger.locales.base import check_locale

_CACHE: dict[str, ModuleType] = {}


def codes() -> list[str]:
    """Every country code that has a locale module, sorted."""
    found = []
    for info in pkgutil.iter_modules(__path__):
        name = info.name
        if len(name) == 2 and name.isalpha() and name.islower():
            found.append(name.upper())
    return sorted(found)


def get(country: str) -> ModuleType:
    """The locale module for *country* (``"DE"``); raises ValueError for an unknown one."""
    code = country.upper()
    if code not in _CACHE:
        if code not in codes():
            raise ValueError(f"no locale for country {country!r}")
        module = importlib.import_module(f"ledger.locales.{code.lower()}")
        check_locale(module)
        _CACHE[code] = module
    return _CACHE[code]
