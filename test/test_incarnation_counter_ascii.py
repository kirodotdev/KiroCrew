"""Crew image keys: an incarnation counter that is not plain ASCII digits reads as zero.

The container suite under ``crew_image/runtime/container_tests`` needs fastapi and uvicorn
and is skipped on the dev venv, so this file drives ``container.common.keys`` directly
(it imports only the standard library).
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

_RUNTIME = Path(__file__).resolve().parent.parent / "src/kiro_crew/crew_image/runtime"


@pytest.fixture
def keys(monkeypatch):
    for name in [m for m in sys.modules if m == "container" or m.startswith("container.")]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.syspath_prepend(str(_RUNTIME))
    module = importlib.import_module("container.common.keys")
    yield module
    for name in [m for m in sys.modules if m == "container" or m.startswith("container.")]:
        sys.modules.pop(name, None)


@pytest.mark.parametrize("head", ["\u00b2", "\u0663\u0663", "9" * 5000])
def test_a_malformed_incarnation_counter_reads_as_zero(keys, head):
    token = f"{head}-abc"
    assert keys.incarnation_counter(token) == 0
    assert keys.next_incarnation(token).startswith(f"{1:020d}-")


def test_a_plain_ascii_counter_still_counts(keys):
    assert keys.incarnation_counter("00000000000000000007-abc") == 7
    assert keys.next_incarnation("00000000000000000007-abc").startswith(f"{8:020d}-")
