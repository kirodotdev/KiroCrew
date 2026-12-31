"""``GET /api/spawn/{id}`` for a run only the disk still holds, with the Runtime Fabric on.

A finished run gets its tombstone when its answer reaches the parent. Until then
``state.json`` alone records that the answer on disk is whole.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import pytest

import kiro_crew.subagent_persistence as sp
from kiro_crew.dashboard.handlers.messaging import api_spawn_status


class _Request(dict):
    def __init__(self, agent_id: str) -> None:
        super().__init__()
        subagents = MagicMock(
            get=MagicMock(return_value=None), queued_run_async=AsyncMock(return_value=None)
        )
        self.app = {"state": MagicMock(subagents=subagents)}
        self.match_info = {"agent_id": agent_id}
        self.query: dict[str, str] = {}
        self.headers: dict[str, str] = {}


@pytest.fixture(autouse=True)
def _runs(tmp_path, _floor_monkeypatch) -> None:
    (tmp_path / "subagents").mkdir()
    _floor_monkeypatch.setattr(sp, "_SUBAGENTS_DIR", tmp_path / "subagents")
    sp.create_agent_folder("run1", task="t", parent_session="dash:x")


async def _status() -> dict:
    return json.loads((await api_spawn_status(_Request("run1"))).body)


@pytest.mark.asyncio
async def test_a_whole_answer_not_yet_delivered_reads_as_completed(runtime_fabric_on) -> None:
    assert sp.write_finished_result("run1", "the whole answer")
    body = await _status()
    assert (body["done"], body["outcome"], body["result"]) == (
        True,
        "completed",
        "the whole answer",
    )
    assert body["stopped"] is False and body["error"] == ""


@pytest.mark.asyncio
async def test_off_it_waits_for_the_tombstone(runtime_fabric_off) -> None:
    assert sp.write_finished_result("run1", "the whole answer")
    body = await _status()
    assert body["done"] is False and "outcome" not in body


@pytest.mark.asyncio
async def test_a_streamed_part_of_an_answer_is_not_done(runtime_fabric_on) -> None:
    sp.write_finished_result("run1", None)
    body = await _status()
    assert body["done"] is False and "outcome" not in body


@pytest.mark.asyncio
async def test_a_recorded_ending_wins_over_the_whole_answer(runtime_fabric_on) -> None:
    assert sp.write_finished_result("run1", "the whole answer")
    sp.write_tombstone("run1", cause="error", recovery_action="notification_pending")
    body = await _status()
    assert body["done"] is True and body["outcome"] == "failed"
