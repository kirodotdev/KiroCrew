"""A pin table a test chooses, for tests that stand a fixture tree in for the shipped built-ins.

The shipped ``adoption-pins.json`` carries, for each app whose wheel copy a release
deleted, the limit inputs that copy declared, frozen into its row (``deletedCopy``). The
built-in readers read that frozen row for every pinned name with no package under the
built-ins root, so a test that points the root at a fixture tree would still read every
real row's frozen inputs, and its answer would move with the shipped table.
:func:`pin_nothing` gives such a test a table that pins no app.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.apps import builtin_adoption_pins as pins_mod


def install_pins(monkeypatch: pytest.MonkeyPatch, path: Path, rows: list[dict[str, Any]]) -> None:
    """Repoint the pin table at a file holding *rows*."""
    path.write_text(json.dumps({"schemaVersion": 1, "pins": rows}), encoding="utf-8")
    monkeypatch.setattr(pins_mod, "_PINS_PATH", path)
    monkeypatch.delenv(pins_mod.HARNESS_PINS_ENV, raising=False)
    pins_mod.load_adoption_pins.cache_clear()


def pin_nothing(monkeypatch: pytest.MonkeyPatch, directory: Path) -> None:
    """Repoint the pin table at an empty one written under *directory*.

    For a test that repoints the shipped built-ins (``credential_masks._builtins_root``,
    ``execution._BUILTINS_DIR``) at a fixture tree.
    """
    directory.mkdir(parents=True, exist_ok=True)
    install_pins(monkeypatch, directory / "adoption-pins.json", [])
