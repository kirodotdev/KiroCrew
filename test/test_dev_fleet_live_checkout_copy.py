"""The dev fleet copy's own-checkout probe names no checkout when it cannot find one.

``live_checkout._own_checkout_path`` feeds the removal guard, which refuses to remove
the worktree this very process runs from. ``test_dev_fleet_app_prune`` pins the case
where the running package sits in a checkout. These pin the two answers of ``None``:
a package with no checkout marker at or above it (an installed wheel), and a probe
that raises. A ``None`` tells the guard nothing is live here, so it must never come
from a crash that escapes to the caller.

The copy's modules are byte-pinned to the app repository, so they are covered from
core's own tests. The probe is patched through the ``live`` facade, which hands the
write to every owner holding the name (``kiro_crew._facade_mirror``).
"""

from __future__ import annotations

import pytest

from kiro_crew.apps.builtins.dev_fleet import live


class _NoMarkers:
    """A package directory with no ``.git`` and no ``pyproject.toml`` at or above it."""

    parents: tuple[_NoMarkers, ...] = ()

    def __truediv__(self, _name: str) -> _NoMarkers:
        return self

    def exists(self) -> bool:
        return False

    def is_file(self) -> bool:
        return False


def test_a_package_outside_any_checkout_names_no_checkout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(live, "running_package_dir", lambda: _NoMarkers())
    assert live._own_checkout_path() is None


def test_a_probe_that_raises_names_no_checkout(monkeypatch: pytest.MonkeyPatch) -> None:
    def _unreadable() -> _NoMarkers:
        raise OSError("the package directory cannot be read")

    monkeypatch.setattr(live, "running_package_dir", _unreadable)
    assert live._own_checkout_path() is None
