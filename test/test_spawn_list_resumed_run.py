"""``spawn_list`` names the run that continues a run a restart cut off and resumed.

After a planned restart the orphan sweep continues a recorded run
(``subagent_restart_resume.resume_and_settle``) and tombstones the old id with
``recovery_action: "resumed"`` and ``resumed_as: <new id>``. ``spawn_status`` on the
old id says so (``test_spawn_status_resumed_run.py``), but ``GET /api/spawn`` builds
the old id's row from the durable panel record, which drops ``resumed_as``, so
``spawn_list`` showed ``[done] error: Orphaned: gateway_restart`` for work that goes
on under another id.

Drives the real ``resume_and_settle`` (with ``resume_orphan`` standing in for the
dispatch), the real tombstone on disk, the real ``GET /api/spawn`` handler as the
parent's own internal caller, and the real ``spawn_list`` tool text.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import kiro_crew.dashboard.handlers.messaging as messaging
from kiro_crew import subagent_restart_resume
from kiro_crew.mcp_tools import spawn as spawn_tools
from kiro_crew.subagent_persistence import create_agent_folder, write_tombstone

OLD_ID = "a0c1d2e3"
NEW_ID = "f9e8d7c6"
PARENT = "dashboard:chat-1"


def _cut_run_on_disk() -> dict:
    create_agent_folder(OLD_ID, task="summarise the logs", parent_session=PARENT)
    return {"id": OLD_ID, "task": "summarise the logs", "parent_session": PARENT}


def _resume(state: dict) -> None:
    manager = MagicMock()
    manager._try_inject_orphan_notification = AsyncMock(return_value=True)
    tombstone = {"cause": "gateway_restart", "recovery_action": "notification_pending"}
    with patch.object(subagent_restart_resume, "resume_orphan", AsyncMock(return_value=NEW_ID)):
        resumed = asyncio.run(
            subagent_restart_resume.resume_and_settle(manager, OLD_ID, state, tombstone)
        )
    assert resumed is True


def _listing(monkeypatch) -> dict:
    """``GET /api/spawn`` as the parent session's own tool asks for it."""

    async def fake_scope(request, op):
        return object(), None

    monkeypatch.setattr(messaging, "internal_memory_scope", fake_scope)
    values = {"internal_auth": True}
    slots = {"chat-1": SimpleNamespace(_app="")}
    state = SimpleNamespace(
        subagents=SimpleNamespace(all_agents=[]), _slots=slots, get_slot=slots.get
    )
    request = SimpleNamespace(
        app={"state": state},
        headers={"X-Session-Key": PARENT},
        query={},
        get=lambda key, default=None: values.get(key, default),
    )
    return json.loads(asyncio.run(messaging.api_spawn_list(request)).text)


def _spawn_list_text(payload: dict) -> str:
    with (
        patch.object(spawn_tools.mcp_core, "_get", return_value=payload),
        patch.object(spawn_tools.mcp_core, "list_agents", return_value=[]),
    ):
        return spawn_tools.spawn_list("spawn_list", {})


def test_the_listing_row_of_a_resumed_run_carries_resumed_as(monkeypatch):
    _resume(_cut_run_on_disk())
    rows = {row["id"]: row for row in _listing(monkeypatch)["agents"]}
    assert rows[OLD_ID].get("resumed_as") == NEW_ID, rows[OLD_ID]


def test_spawn_list_names_the_run_that_continues_a_resumed_run(monkeypatch):
    _resume(_cut_run_on_disk())
    line = next(ln for ln in _spawn_list_text(_listing(monkeypatch)).splitlines() if OLD_ID in ln)
    assert f"continues as {NEW_ID}" in line, line
    assert "Orphaned" not in line, line


def test_a_cut_run_that_was_not_resumed_lists_as_before(monkeypatch):
    """No ``resumed_as``: the orphan row is unchanged and names no other run."""
    _cut_run_on_disk()
    write_tombstone(OLD_ID, cause="gateway_restart", recovery_action="notification_sent")
    row = _listing(monkeypatch)["agents"][0]
    assert "resumed_as" not in row
    assert row["error"] == "Orphaned: gateway_restart"
    line = next(ln for ln in _spawn_list_text({"agents": [row]}).splitlines() if OLD_ID in ln)
    assert "[done] error: Orphaned: gateway_restart" in line, line
    assert "continues as" not in line, line


def test_a_resumed_as_that_is_not_a_run_id_is_not_echoed(monkeypatch):
    _cut_run_on_disk()
    write_tombstone(OLD_ID, cause="gateway_restart", recovery_action="resumed", resumed_as="../x y")
    row = _listing(monkeypatch)["agents"][0]
    assert "resumed_as" not in row
    # The tool checks the id again rather than trusting the response.
    text = _spawn_list_text({"agents": [{**row, "resumed_as": "../x y"}]})
    assert "../x y" not in text, text
    assert "[done] error: Orphaned: gateway_restart" in text, text
