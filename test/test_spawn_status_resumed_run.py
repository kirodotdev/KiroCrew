"""A read of a run a restart cut off and Kiro Crew resumed names the run that continues it.

After a planned restart the orphan sweep continues a recorded run
(``subagent_restart_resume.resume_and_settle``) and tombstones the old id with
``recovery_action: "resumed"`` and ``resumed_as: <new id>``. ``GET /api/spawn/{id}``
for the old id dropped ``resumed_as``, so ``spawn_status`` answered only
``[ENDED WITH ERROR · Orphaned: gateway_restart]``: nothing said the work goes on, or
under which id.

Drives the real ``resume_and_settle`` (with ``resume_orphan`` standing in for the
dispatch), the real tombstone on disk, the real ``GET /api/spawn/{id}`` handler and the
real ``spawn_status`` tool text.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from handlers_messaging_coverage_helpers import _payload, _Req, _state

import kiro_crew.dashboard.handlers.messaging as handlers
from kiro_crew import subagent_restart_resume
from kiro_crew.mcp_tools import spawn as spawn_tools
from kiro_crew.subagent_persistence import create_agent_folder, write_tombstone

OLD_ID = "a0c1d2e3"
NEW_ID = "f9e8d7c6"


def _cut_run_on_disk() -> dict:
    create_agent_folder(OLD_ID, task="summarise the logs", parent_session="dashboard:chat-1")
    return {"id": OLD_ID, "task": "summarise the logs", "parent_session": "dashboard:chat-1"}


def _resume(state: dict) -> None:
    manager = MagicMock()
    manager._try_inject_orphan_notification = AsyncMock(return_value=True)
    tombstone = {"cause": "gateway_restart", "recovery_action": "notification_pending"}
    with patch.object(subagent_restart_resume, "resume_orphan", AsyncMock(return_value=NEW_ID)):
        resumed = asyncio.run(
            subagent_restart_resume.resume_and_settle(manager, OLD_ID, state, tombstone)
        )
    assert resumed is True


def _status_payload() -> dict:
    mgr = MagicMock()
    mgr.get.return_value = None
    req = _Req(_state(subagents=mgr), None, match_info={"agent_id": OLD_ID})
    return _payload(asyncio.run(handlers.api_spawn_status(req)))


def test_the_api_read_of_a_resumed_run_carries_resumed_as():
    _resume(_cut_run_on_disk())
    payload = _status_payload()
    assert payload.get("resumed_as") == NEW_ID, payload


def test_spawn_status_of_a_resumed_run_names_the_run_that_continues_it():
    _resume(_cut_run_on_disk())
    payload = _status_payload()
    with patch.object(spawn_tools.mcp_core, "_get", return_value=payload):
        reply = spawn_tools.spawn_status("spawn_status", {"agent_id": OLD_ID})
    assert f"continues as `{NEW_ID}`" in reply, reply
    assert "Do not start this work again." in reply, reply
    assert "ENDED WITH ERROR" not in reply, reply


def test_a_cut_run_that_was_not_resumed_reads_as_before():
    """No ``resumed_as``: the orphan read is unchanged and names no other run."""
    _cut_run_on_disk()
    write_tombstone(OLD_ID, cause="gateway_restart", recovery_action="notification_sent")
    payload = _status_payload()
    assert "resumed_as" not in payload
    assert payload["error"] == "Orphaned: gateway_restart"
    with patch.object(spawn_tools.mcp_core, "_get", return_value=payload):
        reply = spawn_tools.spawn_status("spawn_status", {"agent_id": OLD_ID})
    assert reply.startswith("[ENDED WITH ERROR · Orphaned: gateway_restart]"), reply
    assert "continues as" not in reply, reply


def test_a_resumed_as_that_is_not_a_run_id_is_not_echoed():
    _cut_run_on_disk()
    write_tombstone(OLD_ID, cause="gateway_restart", recovery_action="resumed", resumed_as="../x y")
    payload = _status_payload()
    assert "resumed_as" not in payload
    # The tool checks the id again rather than trusting the response.
    with patch.object(
        spawn_tools.mcp_core, "_get", return_value={**payload, "resumed_as": "../x y"}
    ):
        reply = spawn_tools.spawn_status("spawn_status", {"agent_id": OLD_ID})
    assert reply.startswith("[ENDED WITH ERROR · Orphaned: gateway_restart]"), reply
    assert "../x y" not in reply, reply
