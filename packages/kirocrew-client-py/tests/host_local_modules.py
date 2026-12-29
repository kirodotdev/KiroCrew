"""A test's own view of a standard-library module, installed on one module under test.

Patching ``os.kill`` or ``subprocess.run`` on the shared module reaches every thread in
the pytest process, so a call some other thread makes lands in the test's spy and
changes what it recorded or skips the real call. A view is bound only where the module
under test looks the name up; everything not set on it reads through to the real module.
"""

from __future__ import annotations

from types import ModuleType
from typing import Any

import pytest


class _ModuleView:
    def __init__(self, real: ModuleType) -> None:
        object.__setattr__(self, "_real", real)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


def own_view(monkeypatch: pytest.MonkeyPatch, module: ModuleType, name: str) -> Any:
    """The view of ``module.<name>`` this test sets attributes on, installed once per test."""
    current = getattr(module, name)
    if isinstance(current, _ModuleView):
        return current
    view = _ModuleView(current)
    monkeypatch.setattr(module, name, view)
    return view
