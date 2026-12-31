"""A sub-agent spawn reads its settings from the config memo.

Placement (``agent.session_sharing``, read twice per spawn), the default model and
effort (``agent.role_models`` and ``agent.role_efforts``) and the throttle-fallback
chain (``agent.fallback_model``) take their field from ``load_memo``, so a repeat
call with the config unchanged rebuilds no settings tree from those three modules.
An edit of the config file reaches the next call, a replaced loader is asked every
time, and a load that raises keeps each site's own fallback on every call. Loads
are counted by the file that called ``KiroCrewConfig.load``.
"""

from __future__ import annotations

import dataclasses
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.config import load_memo, paths
from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache
from kiro_crew.llm_helpers_parts.model_fallback import configured_fallback_chain
from kiro_crew.subagent import SubagentInfo, SubagentManager
from kiro_crew.subagent_parts.model_choice import _subagent_default_effort, _subagent_default_model
from kiro_crew.testing.wait import async_wait_until

_SITES = tuple(
    str(Path("kiro_crew", *parts))
    for parts in (
        ("subagent_manager", "run_start.py"),
        ("subagent_parts", "model_choice.py"),
        ("llm_helpers_parts", "model_fallback.py"),
    )
)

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
        seen.callers.append(frame.f_back.f_code.co_filename if frame and frame.f_back else "")
        return real(cls)

    monkeypatch.setattr(KiroCrewConfig, "_load_resolved", classmethod(counting))
    return seen


def _placement() -> tuple[SubagentManager, SubagentInfo]:
    manager = _spawn_manager()
    manager._sessions.is_session_sharing_eligible = MagicMock(return_value=True)
    info = SubagentInfo(id="made-up-run", task="made-up task", parent_session_key="dashboard:p")
    return manager, info


def _shares(manager: SubagentManager, info: SubagentInfo) -> tuple[bool, str]:
    return manager._should_use_session_sharing(info), info._placement_reason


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


async def _spawn_once(manager: SubagentManager, n: int) -> SubagentInfo:
    info = manager.spawn(f"made-up task {n}", parent_session_key=f"dashboard:made-up-parent-{n}")
    assert info is not None and not info.error, info and info.error
    await async_wait_until(lambda: info.done, describe=lambda: f"run {info.id} has not ended")
    return info


# ── the saved work ────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_warm_spawn_rebuilds_no_config_from_the_changed_modules(data_home, rebuilds):
    _warm(data_home)
    manager = _spawn_manager()
    await _spawn_once(manager, 0)
    rebuilds.callers.clear()
    info = await _spawn_once(manager, 1)
    assert info.done
    assert rebuilds.from_the_changed_modules == []


def test_a_repeat_placement_decision_rebuilds_no_config(data_home, rebuilds):
    _warm(data_home, session_sharing=True)
    manager, info = _placement()
    assert _shares(manager, info)[0] is True
    rebuilds.callers.clear()
    for _ in range(3):
        assert _shares(manager, info)[0] is True
    assert rebuilds.callers == []


def test_repeat_default_model_and_effort_reads_rebuild_no_config(data_home, rebuilds):
    _warm(data_home, role_models={"subagent": "made-up-model"}, role_efforts={"subagent": "low"})
    assert _subagent_default_model() == "made-up-model"
    assert _subagent_default_effort() == "low"
    rebuilds.callers.clear()
    for _ in range(3):
        assert _subagent_default_model() == "made-up-model"
        assert _subagent_default_effort() == "low"
    assert rebuilds.callers == []


def test_a_repeat_fallback_chain_read_rebuilds_no_config(data_home, rebuilds):
    _warm(data_home, fallback_model="made-up-fallback")
    assert configured_fallback_chain() == ("made-up-fallback", "auto")
    rebuilds.callers.clear()
    for _ in range(3):
        assert configured_fallback_chain() == ("made-up-fallback", "auto")
    assert rebuilds.callers == []


@pytest.mark.parametrize("chain_first", [False, True], ids=["placement-first", "chain-first"])
def test_each_reader_gets_its_own_setting_when_all_are_read_together(data_home, chain_first):
    _warm(
        data_home,
        session_sharing=True,
        role_models={"subagent": "made-up-model"},
        role_efforts={"subagent": "low"},
        fallback_model="made-up-fallback",
    )
    manager, info = _placement()

    def whole_config_readers() -> None:
        assert _shares(manager, info) == (True, "")
        assert _subagent_default_model() == "made-up-model"
        assert _subagent_default_effort() == "low"

    def chain() -> None:
        assert configured_fallback_chain() == ("made-up-fallback", "auto")

    order = (chain, whole_config_readers) if chain_first else (whole_config_readers, chain)
    for _ in range(2):
        for read in order:
            read()


@pytest.mark.asyncio
async def test_a_spawn_leaves_the_shared_config_equal_to_a_fresh_load(data_home):
    _warm(data_home, session_sharing=True, role_models={"subagent": "made-up-model"})
    manager = _spawn_manager()
    await _spawn_once(manager, 0)
    shared = load_memo.memoized("context.config", KiroCrewConfig.load, lambda c: c)
    assert dataclasses.asdict(shared.agent) == dataclasses.asdict(KiroCrewConfig.load().agent)


# ── an edit reaches the next call (these hold on main too) ────────────────────


def test_an_edited_session_sharing_reaches_the_next_decision(data_home):
    _warm(data_home, session_sharing=True)
    manager, info = _placement()
    assert _shares(manager, info) == (True, "")
    _write_config(data_home, {"session_sharing": False})
    assert _shares(manager, info) == (False, "agent.session_sharing is off")
    _write_config(data_home, {"session_sharing": True})
    assert _shares(manager, info) == (True, "")


def test_an_edited_role_model_and_effort_reach_the_next_read(data_home):
    _warm(data_home, role_models={"subagent": "made-up-model"}, role_efforts={"subagent": "low"})
    assert (_subagent_default_model(), _subagent_default_effort()) == ("made-up-model", "low")
    _write_config(
        data_home,
        {"role_models": {"subagent": "other-model"}, "role_efforts": {"subagent": "high"}},
    )
    assert (_subagent_default_model(), _subagent_default_effort()) == ("other-model", "high")
    _write_config(data_home, {})
    assert (_subagent_default_model(), _subagent_default_effort()) == ("", "")


def test_an_edited_fallback_model_reaches_the_next_chain_read(data_home):
    _warm(data_home, fallback_model="made-up-fallback")
    assert configured_fallback_chain() == ("made-up-fallback", "auto")
    _write_config(data_home, {"fallback_model": ""})
    assert configured_fallback_chain() == ()
    _write_config(data_home, {"fallback_model": "auto"})
    assert configured_fallback_chain() == ("auto",)


# ── a replaced loader is asked every time (these hold on main too) ────────────


def test_a_replaced_loader_is_asked_on_every_call(data_home, monkeypatch):
    _warm(data_home)
    asked: list[int] = []

    def asked_by(call):
        before = len(asked)
        call()
        return len(asked) - before

    cfg = KiroCrewConfig.load()
    cfg.agent.session_sharing = True
    cfg.agent.role_models = {"subagent": "double-model"}
    cfg.agent.role_efforts = {"subagent": "medium"}
    cfg.agent.fallback_model = "double-fallback"

    def double(cls):
        asked.append(1)
        return cfg

    monkeypatch.setattr("kiro_crew.config.loader.KiroCrewConfig.load", classmethod(double))
    manager, info = _placement()
    for _ in range(2):
        assert asked_by(lambda: _shares(manager, info)) >= 1
        assert _shares(manager, info) == (True, "")
        assert asked_by(_subagent_default_model) >= 1
        assert _subagent_default_model() == "double-model"
        assert asked_by(_subagent_default_effort) >= 1
        assert _subagent_default_effort() == "medium"
        assert asked_by(configured_fallback_chain) >= 1
        assert configured_fallback_chain() == ("double-fallback", "auto")


# ── a load that raises keeps each site's own fallback on every call ───────────


def test_a_load_that_raises_keeps_each_fallback_on_every_call(data_home, monkeypatch):
    _warm(data_home)

    def broken(cls):
        raise RuntimeError("made-up unreadable config")

    monkeypatch.setattr("kiro_crew.config.loader.KiroCrewConfig.load", classmethod(broken))
    manager, info = _placement()
    for _ in range(2):
        assert _shares(manager, info) == (False, "config unreadable")
        assert _subagent_default_model() == ""
        assert _subagent_default_effort() == ""
        assert configured_fallback_chain() == ()
