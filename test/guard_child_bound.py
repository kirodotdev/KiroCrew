"""One deadline for the child processes a guard test starts through ``rf_switch_guards``.

The script gives a child minutes, and a nested pytest run hours: right for a person at a
shell, past the timeout of the test that calls it. A module whose ``g`` is the loaded script
imports the fixture, and its children end, by name, while the test can still clean up.
"""

from __future__ import annotations

import subprocess
import time
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.testing.wait import default_timeout


@pytest.fixture(autouse=True)
def _children_end_first(request, _floor_monkeypatch) -> None:
    """Every child of one test shares its lost-run bound, whatever the script gives each."""
    ends = time.monotonic() + default_timeout()

    def run(*args: Any, timeout: float, **kwargs: Any) -> Any:
        left = min(timeout, ends - time.monotonic())
        return subprocess.run(*args, timeout=left, **kwargs)  # flake-ok: a lost-run bound

    bounded = SimpleNamespace(**{**vars(subprocess), "run": run})
    _floor_monkeypatch.setattr(request.module.g, "subprocess", bounded)
