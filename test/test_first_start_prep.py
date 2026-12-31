"""``first_start_prep``: a new install loads the gateway's modules once and writes its image."""

from __future__ import annotations

import importlib
import importlib.util
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import (
    _bootstrap,
    boot_image,
    boot_image_refresh,
    first_start_prep,
    gateway_imports,
)


@pytest.fixture
def steps(monkeypatch, tmp_path) -> list[object]:
    """Run ``main`` with its imports and its image build recorded."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["prep"])
    for name in ("KIROCREW_HOME", "KIRO_HOME"):
        monkeypatch.setenv(name, "the person's own")
    seen: list[object] = []
    monkeypatch.setattr(_bootstrap, "prepare_gateway_imports", lambda: seen.append("prepare"))
    monkeypatch.setattr(boot_image, "start_is_ready", lambda: seen.append("order"))
    monkeypatch.setattr(
        boot_image_refresh, "refresh", lambda *, own_group: seen.append(("image", own_group))
    )
    real = importlib.import_module

    def record(name: str, package: str | None = None) -> object:
        if name not in (*first_start_prep.GATEWAY_MODULES, first_start_prep.COMMAND_LINE):
            return real(name, package)
        homes = [os.environ["KIROCREW_HOME"], os.environ["KIRO_HOME"]]
        seen.append((name, homes, list(sys.argv)))
        return None

    monkeypatch.setattr(first_start_prep, "importlib", SimpleNamespace(import_module=record))
    assert first_start_prep.main() == 0
    return seen


def test_it_loads_the_gateways_modules_and_then_writes_the_image(steps) -> None:
    assert steps[0] == "prepare"
    loaded = [step if step == "order" else step[0] for step in steps[1:-1]]  # type: ignore[index]
    # The order ends before the command line, which this package's own start never loads.
    assert loaded == [*first_start_prep.GATEWAY_MODULES, "order", first_start_prep.COMMAND_LINE]
    # In the preparation's own group: a cancelled update kills that one.
    assert steps[-1] == ("image", False)


def test_what_it_imports_sees_an_empty_home_and_the_gateway_command(steps, tmp_path) -> None:
    for _name, homes, argv in (step for step in steps[1:-1] if step != "order"):  # type: ignore[misc]
        assert all(Path(home).is_relative_to(tmp_path) for home in homes)
        assert argv == ["kirocrew", "gateway"]
    assert list(tmp_path.iterdir()) == []  # and nothing of it is left


def test_the_modules_it_names_exist() -> None:
    names = (*first_start_prep.GATEWAY_MODULES, first_start_prep.COMMAND_LINE)
    assert all(importlib.util.find_spec(name) for name in names)
    assert gateway_imports.CHATS_MODULE in names
