"""A sub-agent usage row names the session its run tree started from (``root_session_key``).

The Bot Usage card counts the row for the Bot whose session that is
(``member_usage._sum_rows``), so a nested run must name the top session, not the run
that spawned it.
"""

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from kiro_crew.acp.types import TurnUsage
from kiro_crew.dashboard.handlers import usage as usage_mod
from kiro_crew.dashboard.handlers import usage_store

_NOW = datetime(2031, 3, 4, 5, 6, 7, tzinfo=timezone.utc)
CHAT = "dashboard:member-scout"


def _build(**kwargs):
    return usage_mod._build_token_record(
        "subagent:a1", "model-b", TurnUsage(credits=1.5), "acp", _NOW, **kwargs
    )


def test_the_builder_writes_the_root_it_is_given():
    assert _build(root_session_key=CHAT)["root_session_key"] == CHAT


@pytest.mark.parametrize("root", ["", None, 5])
def test_the_builder_leaves_an_empty_or_non_string_root_off_the_row(root):
    assert "root_session_key" not in _build(root_session_key=root)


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
        coordinator, TurnUsage(credits=2.0), "subagent:a1", client, info, "a1", False, [0.0]
    )
    await asyncio.gather(*list(coordinator._manager._report_tasks))
    (path,) = tmp_path.glob("*.jsonl")
    (line,) = path.read_text().splitlines()
    return json.loads(line)


class TestSubagentWriter:
    @pytest.mark.asyncio
    async def test_a_childs_row_names_the_chat_that_started_it(self, tmp_path, monkeypatch):
        info = SimpleNamespace(model="m", app="", parent_session_key=CHAT, root_session_key=CHAT)
        assert (await _subagent_row(tmp_path, monkeypatch, info))["root_session_key"] == CHAT

    @pytest.mark.asyncio
    async def test_a_nested_runs_row_names_the_top_session(self, tmp_path, monkeypatch):
        info = SimpleNamespace(
            model="m", app="", parent_session_key="subagent:parent01", root_session_key=CHAT
        )
        row = await _subagent_row(tmp_path, monkeypatch, info)
        assert row["root_session_key"] == CHAT
        assert "parent_session_key" not in row

    @pytest.mark.asyncio
    async def test_a_record_with_no_root_names_its_parent(self, tmp_path, monkeypatch):
        info = SimpleNamespace(model="m", app="", parent_session_key=CHAT)
        assert (await _subagent_row(tmp_path, monkeypatch, info))["root_session_key"] == CHAT

    @pytest.mark.asyncio
    async def test_a_record_without_either_key_writes_no_root(self, tmp_path, monkeypatch):
        row = await _subagent_row(tmp_path, monkeypatch, SimpleNamespace(model="m", app=""))
        assert row["credits"] == 2.0
        assert "root_session_key" not in row
