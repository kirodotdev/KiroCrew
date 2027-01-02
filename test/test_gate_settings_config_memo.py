"""The spawn gate and the permission floor read their settings from the config memo.

The spawn gate (``subagent_cwd_allowed_roots`` and the memory guard's config), the
managed MCP registry mode and the permission floor's hook gate take their value from
``load_memo``, so a repeat call with the config unchanged rebuilds no settings tree
from those three modules. An edit of the config file reaches the next call. Loads
are counted by the file that called ``KiroCrewConfig.load``.
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import permission_floor
from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent
from kiro_crew.agent_materialization.managed_mcp import _read_mcp_registry_mode
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.config import load_memo, paths
from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache
from kiro_crew.subagent import SubagentInfo, SubagentManager
from kiro_crew.testing.wait import async_wait_until

_SITES = tuple(
    str(Path("kiro_crew", *parts))
    for parts in (
        ("subagent_manager", "admission", "gate.py"),
        ("agent_materialization", "managed_mcp.py"),
        ("permission_floor.py",),
    )
)

_MEMO_MODULE = str(Path("kiro_crew", "config", "load_memo.py"))

pytestmark = pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")


@pytest.fixture
def data_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    host = tmp_path / "host-home"
    host.mkdir()
    home = tmp_path / "data-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(host))
    monkeypatch.setenv("USERPROFILE", str(host))
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: host))
    monkeypatch.setattr(paths, "_resolved_home", None, raising=False)
    _invalidate_config_cache()
    load_memo.forget()
    yield home
    _invalidate_config_cache()
    load_memo.forget()


def _write_config(home: Path, agent: dict) -> None:
    """Replace ``config.json`` the way an editor does: stage a file, then rename it over."""
    staged = home / "config.json.tmp"
    staged.write_text(json.dumps({"agent": agent}), encoding="utf-8")
    replace_with_retry(staged, home / "config.json")


def _warm(home: Path, **agent) -> None:
    """Write the config, then read it once so a first load's own write-back is done."""
    _write_config(home, agent)
    KiroCrewConfig.load()
    load_memo.forget()


class _Rebuilds:
    """Every full config rebuild, and the calling file of each."""

    def __init__(self) -> None:
        self.callers: list[str] = []

    @property
    def from_the_changed_modules(self) -> list[str]:
        return [c for c in self.callers if any(c.endswith(site) for site in _SITES)]


@pytest.fixture
def rebuilds(monkeypatch: pytest.MonkeyPatch) -> _Rebuilds:
    seen = _Rebuilds()
    real = KiroCrewConfig._load_resolved.__func__

    def counting(cls):
        frame = sys._getframe(1)
        while frame is not None and frame.f_code.co_name != "load":
            frame = frame.f_back
        caller = frame.f_back if frame is not None else None
        # A memo miss loads from inside load_memo; the site is the frame that asked it.
        while caller is not None and caller.f_code.co_filename.endswith(_MEMO_MODULE):
            caller = caller.f_back
        seen.callers.append(caller.f_code.co_filename if caller is not None else "")
        return real(cls)

    monkeypatch.setattr(KiroCrewConfig, "_load_resolved", classmethod(counting))
    return seen


async def _stream(_message):
    yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="made-up child reply")
    yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


def _spawn_manager() -> SubagentManager:
    client = MagicMock()
    client.stream = _stream
    client.stream_command = _stream
    client.reject_tool = AsyncMock()
    client.context_usage_pct = MagicMock(return_value=1.0)
    client.client = None
    sessions = MagicMock()
    sessions.get_pid = MagicMock(return_value=None)
    sessions.get_or_create = AsyncMock(return_value=(client, True, False))
    sessions.get_approval_policy = MagicMock(return_value=None)
    sessions.get_agent = MagicMock(return_value="")
    sessions.get_agent_selection = MagicMock(return_value=("template", ""))
    sessions.release = MagicMock()
    sessions.reset = AsyncMock()
    ctx = MagicMock()
    ctx.hooks = MagicMock()
    ctx.build_message = MagicMock(return_value=("task", {}))
    manager = SubagentManager(
        sessions=sessions,
        ctx_builder=ctx,
        on_tool_approval=AsyncMock(return_value=True),
        on_spawn_approval=AsyncMock(return_value=True),
        is_yolo=lambda: False,
    )
    manager._create_shared_session = AsyncMock(return_value=client)
    manager._spawn_stagger_secs = 0.0
    return manager


async def _spawn_once(manager: SubagentManager, n: int, **kwargs) -> SubagentInfo:
    info = manager.spawn(
        f"made-up task {n}", parent_session_key=f"dashboard:made-up-parent-{n}", **kwargs
    )
    assert info is not None and not info.error, info and info.error
    await async_wait_until(lambda: info.done, describe=lambda: f"run {info.id} has not ended")
    return info


def _read_event() -> SimpleNamespace:
    return SimpleNamespace(title="Read made-up-notes.txt", kind="read", raw_input={})


# ── the saved work ────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_warm_spawn_rebuilds_no_config_in_the_gate(data_home, rebuilds, tmp_path):
    run_dir = tmp_path / "made-up-run-dir"
    run_dir.mkdir()
    # In a thread: a load on the loop writes no upgrade.
    await asyncio.to_thread(_warm, data_home, subagent_cwd_allowed_roots=[str(tmp_path)])
    manager = _spawn_manager()
    await _spawn_once(manager, 0, cwd=str(run_dir))
    rebuilds.callers.clear()
    await _spawn_once(manager, 1, cwd=str(run_dir))
    assert rebuilds.from_the_changed_modules == []


def test_a_repeat_registry_mode_read_rebuilds_no_config(data_home, rebuilds):
    _warm(data_home, mcp_registry_mode=True)
    assert _read_mcp_registry_mode() is True
    rebuilds.callers.clear()
    for _ in range(3):
        assert _read_mcp_registry_mode() is True
    assert rebuilds.callers == []


def test_a_repeat_permission_floor_check_rebuilds_no_config(data_home, rebuilds):
    _warm(data_home)
    first = permission_floor.refusal_for(_read_event())
    rebuilds.callers.clear()
    for _ in range(3):
        assert permission_floor.refusal_for(_read_event()) == first
    assert rebuilds.callers == []


# ── an edit reaches the next call (these hold on main too) ────────────────────


def test_an_edited_registry_mode_reaches_the_next_read(data_home):
    _warm(data_home, mcp_registry_mode=True)
    assert _read_mcp_registry_mode() is True
    _write_config(data_home, {"mcp_registry_mode": False})
    assert _read_mcp_registry_mode() is False
    _write_config(data_home, {"mcp_registry_mode": True})
    assert _read_mcp_registry_mode() is True


@pytest.mark.asyncio
async def test_an_edited_cwd_allowlist_reaches_the_next_spawn(data_home, tmp_path):
    run_dir = tmp_path / "made-up-run-dir"
    run_dir.mkdir()
    _warm(data_home, subagent_cwd_allowed_roots=[str(tmp_path)])
    manager = _spawn_manager()
    await _spawn_once(manager, 0, cwd=str(run_dir))
    _write_config(data_home, {"subagent_cwd_allowed_roots": []})
    refused = manager.spawn("made-up task 1", parent_session_key="dashboard:p1", cwd=str(run_dir))
    assert refused is not None and refused.error
