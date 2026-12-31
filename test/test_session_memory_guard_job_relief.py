"""The host memory guard asks for one background job where it can read no tool tree."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import session_memory_guard as guard
from kiro_crew import session_memory_guard_hold

LOW = "Host memory was critically low (~1.4 GB free)"


def _guard_pass(monkeypatch: pytest.MonkeyPatch, trigger: str, answer: bool) -> tuple[list, bool]:
    """One guard pass on a host with no process view: what it asked, and whether it warned."""
    asked: list[str] = []

    async def relieve(low: str) -> bool:
        asked.append(low)
        return answer

    async def inputs(_manager: Any) -> Any:
        return SimpleNamespace(
            tenants={}, spawned={}, acp_ids={}, runtimes={}, protected=frozenset()
        )

    monkeypatch.setattr(guard, "guard_inputs", inputs)
    monkeypatch.setattr(session_memory_guard_hold, "publish", lambda _inputs: None)
    monkeypatch.setattr(guard, "scan_host", lambda *_a: None)
    monkeypatch.setattr(guard, "_was_low", lambda _status, _trigger: LOW)
    manager = SimpleNamespace(
        _memory_guard=guard.MemoryGuardState(), memory_guard_job_relief=relieve
    )
    asyncio.run(guard._pass(manager, SimpleNamespace(available_gb=1.4), None, trigger))
    return asked, manager._memory_guard.unsupported_warned


def test_a_critical_pass_with_no_tree_to_read_stops_a_job(monkeypatch):
    assert _guard_pass(monkeypatch, "critical", True) == ([LOW], False)


def test_a_critical_pass_with_no_job_to_stop_says_so(monkeypatch):
    assert _guard_pass(monkeypatch, "critical", False) == ([LOW], True)


def test_only_a_critical_reading_stops_a_job(monkeypatch):
    assert _guard_pass(monkeypatch, "psi", True) == ([], True)
