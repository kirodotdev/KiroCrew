"""A sub-agent usage row records the tier ``model.route`` put its start in, and only a known tier."""

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from kiro_crew.acp.types import TurnUsage
from kiro_crew.dashboard.handlers import usage as usage_mod
from kiro_crew.dashboard.handlers import usage_store
from kiro_crew.decisions.points.model_route import TIERS

_NOW = datetime(2031, 3, 4, 5, 6, 7, tzinfo=timezone.utc)


def _build(**kwargs):
    return usage_mod._build_token_record(
        "chat-1", "model-b", TurnUsage(credits=1.5), "acp", _NOW, **kwargs
    )


@pytest.mark.parametrize("tier", TIERS)
def test_the_builder_writes_each_of_the_points_tiers(tier):
    assert _build(routed_tier=tier)["routed_tier"] == tier


@pytest.mark.parametrize("tier", ["", "Simple", "hard", "simple ", None])
def test_the_builder_leaves_any_other_value_off_the_row(tier):
    assert "routed_tier" not in _build(routed_tier=tier)


def test_a_writer_passing_no_tier_writes_none():
    assert "routed_tier" not in _build()


class _Manager:
    def __init__(self):
        self._report_tasks: set = set()


async def _subagent_row(tmp_path, monkeypatch, info):
    from kiro_crew import subagent as ns
    from kiro_crew.subagent_manager.usage_row import persist_usage_row

    monkeypatch.setattr(usage_store, "_TOKEN_USAGE_DIR", tmp_path)
    monkeypatch.setattr(usage_mod, "_TOKEN_USAGE_DIR", tmp_path)
    monkeypatch.setattr(ns, "provider_fallback_active", lambda c: False)
    coordinator = SimpleNamespace(_manager=_Manager())
    client = SimpleNamespace(model_pin_refused="", model_pin_partial="")
    persist_usage_row(
        coordinator, TurnUsage(credits=2.0), "sub-1", client, info, "a1", False, [0.0]
    )
    await asyncio.gather(*list(coordinator._manager._report_tasks))
    (path,) = tmp_path.glob("*.jsonl")
    (line,) = path.read_text().splitlines()
    return json.loads(line)


class TestSubagentWriter:
    @pytest.mark.asyncio
    async def test_a_routed_run_names_its_tier(self, tmp_path, monkeypatch):
        info = SimpleNamespace(model="model-a", routed_tier="simple", app="")
        row = await _subagent_row(tmp_path, monkeypatch, info)
        assert row["model"] == "model-a"
        assert row["routed_tier"] == "simple"

    @pytest.mark.asyncio
    async def test_a_tier_the_point_does_not_have_stays_off_the_row(self, tmp_path, monkeypatch):
        info = SimpleNamespace(model="model-a", routed_tier="hard", app="")
        row = await _subagent_row(tmp_path, monkeypatch, info)
        assert row["model"] == "model-a"
        assert "routed_tier" not in row

    @pytest.mark.asyncio
    async def test_a_run_that_was_not_routed_writes_none(self, tmp_path, monkeypatch):
        info = SimpleNamespace(model="model-a", routed_tier="", app="")
        assert "routed_tier" not in await _subagent_row(tmp_path, monkeypatch, info)

    @pytest.mark.asyncio
    async def test_a_run_record_without_the_field_still_writes_its_row(self, tmp_path, monkeypatch):
        row = await _subagent_row(tmp_path, monkeypatch, SimpleNamespace(model="model-a", app=""))
        assert row["model"] == "model-a"
        assert "routed_tier" not in row
