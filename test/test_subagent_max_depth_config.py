"""The nested sub-agent depth cap is the ``agent.subagent_max_depth`` setting.

The default stays 4, the range is 1 to 10, and a value outside it is refused at
load rather than clamped. The admission gate reads the live value, so a lower cap
refuses a spawn the default admits, a higher one admits a spawn the default
refuses, and the refusal names the setting.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from unittest.mock import patch

import pytest
from subagent_helpers import _mock_ctx_builder_auto_spawn, _mock_sessions

from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache
from kiro_crew.config.sections_agent_capacity import (
    DEFAULT_SUBAGENT_MAX_DEPTH,
    SUBAGENT_MAX_DEPTH_MAX,
    SUBAGENT_MAX_DEPTH_MIN,
)
from kiro_crew.execution_context import execution_for_store
from kiro_crew.subagent import _MAX_SPAWN_DEPTH, SubagentInfo, SubagentManager

pytestmark = pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch):
    """Every test writes into its own data home, never the live one."""
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    yield
    _invalidate_config_cache()


def _write_agent(tmp_path: Path, section: dict) -> None:
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.json").write_text(json.dumps({"agent": section}), encoding="utf-8")
    _invalidate_config_cache()


def _config_with_cap(cap: int) -> KiroCrewConfig:
    cfg = KiroCrewConfig()
    cfg.agent.subagent_max_depth = cap
    return cfg


def _manager_with_parent(parent_depth: int) -> tuple[SubagentManager, str]:
    manager = SubagentManager(sessions=_mock_sessions(), ctx_builder=_mock_ctx_builder_auto_spawn())
    parent = SubagentInfo(
        execution_context=execution_for_store(""),
        id="parent01",
        task="parent work",
        parent_session_key="dashboard:root",
        depth=parent_depth,
    )
    manager._agents[parent.id] = parent
    return manager, f"subagent:{parent.id}"


async def _spawn_under(cap: int | None, parent_depth: int) -> SubagentInfo:
    manager, parent_key = _manager_with_parent(parent_depth)
    snapshot = None if cap is None else _config_with_cap(cap)
    with (
        patch("kiro_crew.config.live.snapshot", return_value=snapshot),
        patch("kiro_crew.subagent.Stats"),
        patch("kiro_crew.subagent.sel"),
    ):
        info = manager.spawn("nested work", parent_session_key=parent_key)
        assert info is not None
        task = manager._tasks.get(info.id)
        if task is not None:
            await task
    return info


# ── the default and the bounds ────────────────────────────────────────────


def test_the_default_cap_is_four_and_the_range_is_one_to_ten():
    assert (DEFAULT_SUBAGENT_MAX_DEPTH, SUBAGENT_MAX_DEPTH_MIN, SUBAGENT_MAX_DEPTH_MAX) == (
        4,
        1,
        10,
    )
    assert _MAX_SPAWN_DEPTH == DEFAULT_SUBAGENT_MAX_DEPTH
    assert KiroCrewConfig.load().agent.subagent_max_depth == 4


@pytest.mark.parametrize("depth", [1, 2, 7, 10])
def test_config_accepts_every_value_in_range(tmp_path: Path, depth: int):
    _write_agent(tmp_path, {"subagent_max_depth": depth})
    assert KiroCrewConfig.load().agent.subagent_max_depth == depth


@pytest.mark.parametrize("bad", [0, -3, 11, 100, True, "abc", 2.5, None, [3]])
def test_config_refuses_an_out_of_range_value_and_keeps_the_default(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, bad: object
):
    """Refused, not clamped: 11 does not become 10 and 0 does not become 1."""
    _write_agent(tmp_path, {"subagent_max_depth": bad})
    with caplog.at_level(logging.WARNING):
        loaded = KiroCrewConfig.load().agent.subagent_max_depth
    assert loaded == DEFAULT_SUBAGENT_MAX_DEPTH
    assert any("agent.subagent_max_depth" in r.getMessage() for r in caplog.records)


def test_the_schema_declares_the_range():
    from dataclasses import fields

    from kiro_crew.config.sections_agent import AgentConfig

    meta = next(f.metadata for f in fields(AgentConfig) if f.name == "subagent_max_depth")
    assert (meta["min"], meta["max"]) == (SUBAGENT_MAX_DEPTH_MIN, SUBAGENT_MAX_DEPTH_MAX)


# ── the admission gate reads the live value ───────────────────────────────


@pytest.mark.asyncio
async def test_a_lower_cap_refuses_a_child_the_default_admits_and_names_the_key():
    info = await _spawn_under(2, parent_depth=2)
    assert info.done is True
    assert info.depth == 3
    assert "nesting cap of 2" in info.error
    assert "agent.subagent_max_depth" in info.error


@pytest.mark.asyncio
async def test_a_higher_cap_admits_a_child_the_default_refuses():
    refused = await _spawn_under(None, parent_depth=DEFAULT_SUBAGENT_MAX_DEPTH)
    assert "nesting cap of 4" in refused.error

    admitted = await _spawn_under(6, parent_depth=DEFAULT_SUBAGENT_MAX_DEPTH)
    assert admitted.error == ""
    assert admitted.depth == DEFAULT_SUBAGENT_MAX_DEPTH + 1


@pytest.mark.asyncio
async def test_the_cap_itself_is_admitted_and_one_past_it_is_refused():
    at_cap = await _spawn_under(6, parent_depth=5)
    assert at_cap.error == ""
    assert at_cap.depth == 6

    past_cap = await _spawn_under(6, parent_depth=6)
    assert "nesting cap of 6" in past_cap.error
