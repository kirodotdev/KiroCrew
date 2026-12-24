from __future__ import annotations

import importlib.util
import subprocess
import sys
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "measure_local_presets.py"


@pytest.fixture(scope="module")
def measure() -> Iterator[ModuleType]:
    spec = importlib.util.spec_from_file_location("measure_local_presets", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        sys.modules.pop(spec.name, None)


def test_every_point_is_built_by_the_code_that_sends_it(measure: ModuleType) -> None:
    bodies = measure.requests_for("m")

    assert Counter(point for point, _ in bodies) == {
        "model.route": 6,
        "skills.select": 12,
        "memory.recall": 4,
        "message.steer": 4,
        "browser.step pick": 6,
        "browser.step verify": 4,
    }
    for point, body in bodies:
        assert body["model"] == "m", point
        assert body["state"] and body["questions"], point


def test_a_run_off_linux_stops_before_it_starts_a_server(
    measure: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_server(*args: object, **kwargs: object) -> None:
        raise AssertionError("a server was started")

    monkeypatch.setattr(measure.sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "Popen", no_server)
    monkeypatch.setattr(
        measure.sys, "argv", ["measure", "laya", "--python", "py", "--weights", "w"]
    )

    assert measure.main() == 2
