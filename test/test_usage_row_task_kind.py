"""A sub-agent usage row records the kind of work its spawn named, and only a known kind."""

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from kiro_crew.acp.types import TurnUsage
from kiro_crew.config.sections import TASK_KINDS
from kiro_crew.dashboard.handlers import usage as usage_mod
from kiro_crew.dashboard.handlers import usage_store

_NOW = datetime(2031, 3, 4, 5, 6, 7, tzinfo=timezone.utc)


def _build(**kwargs):
    return usage_mod._build_token_record(
        "chat-1", "model-b", TurnUsage(credits=1.5), "acp", _NOW, **kwargs
    )


@pytest.mark.parametrize("kind", TASK_KINDS)
def test_the_builder_writes_each_listed_kind(kind):
    assert _build(task_kind=kind)["task_kind"] == kind


@pytest.mark.parametrize("kind", ["", "Coding", "planning", "coding ", None])
def test_the_builder_leaves_any_other_value_off_the_row(kind):
    assert "task_kind" not in _build(task_kind=kind)


def test_a_writer_passing_no_kind_writes_none():
    assert "task_kind" not in _build()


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
    async def test_a_run_names_the_kind_its_spawn_named(self, tmp_path, monkeypatch):
        info = SimpleNamespace(model="model-a", task_kind="research", app="")
        row = await _subagent_row(tmp_path, monkeypatch, info)
        assert row["model"] == "model-a"
        assert row["task_kind"] == "research"

    @pytest.mark.asyncio
    async def test_a_kind_off_the_list_stays_off_the_row(self, tmp_path, monkeypatch):
        info = SimpleNamespace(model="model-a", task_kind="not-a-kind", app="")
        row = await _subagent_row(tmp_path, monkeypatch, info)
        assert row["model"] == "model-a"
        assert "task_kind" not in row

    @pytest.mark.asyncio
    async def test_a_run_record_without_the_field_still_writes_its_row(self, tmp_path, monkeypatch):
        row = await _subagent_row(tmp_path, monkeypatch, SimpleNamespace(model="model-a", app=""))
        assert row["model"] == "model-a"
        assert "task_kind" not in row
