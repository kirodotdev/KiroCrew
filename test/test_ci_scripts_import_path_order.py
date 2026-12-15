"""A CI script loaded inside a test process leaves ``sys.path`` in order.

Four scripts under ``scripts/`` need the repository root on ``sys.path`` for their own
imports, and tests load each of them in the test process. Each adds the root only when
it is missing. A test process has it already, behind ``test/``; a script that moved it
to the front would make a child that a later test starts with ``multiprocessing``'s
spawn method import the root ``conftest.py`` as ``conftest`` and die on its first
``from conftest import ...``.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]

#: The scripts whose module body puts the repository root on ``sys.path``.
_SCRIPTS = (
    "ci-surface-tests.py",
    "ci_file_shard_pins.py",
    "ci_file_shard_pins_refresh.py",
    "run_sharded_suite.py",
)


@pytest.mark.parametrize("name", _SCRIPTS)
def test_loading_the_script_keeps_the_import_path_order(monkeypatch, name: str) -> None:
    monkeypatch.setattr(sys, "path", [str(_REPO_ROOT / "test"), str(_REPO_ROOT), *sys.path])
    before = list(sys.path)
    spec = importlib.util.spec_from_file_location(
        f"import_path_order_{Path(name).stem.replace('-', '_')}", _REPO_ROOT / "scripts" / name
    )
    assert spec and spec.loader, f"could not build an import spec for {name}"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert sys.path == before
