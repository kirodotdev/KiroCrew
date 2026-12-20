"""A sub-agent's inherited memory-provider record leaves with its run folder.

A parented run freezes its parent's memory choice into ``sessions/subagent_<id>.jsonl``
(``resolver.inherit_snapshot``), a file holding one metadata line and nothing else.
When the reaper reclaims the run's folder (``prune_stale_tombstones``) that record goes
with it, and the transcript lock sentinel beside it is then reclaimed by the sessions
janitor (``session_staging_sweep``). A record holding anything the inheritance did not
write is kept, and a folder still inside its window keeps its record.
"""

from __future__ import annotations

import asyncio
import json
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from subagent_persistence_helpers import (  # noqa: F401 -- the fixture is requested by name
    agent_root_fixture,
)

from kiro_crew.history import ConversationLog
from kiro_crew.memory_provider import resolver
from kiro_crew.session_staging_sweep import STAGING_TEMP_MIN_AGE_SECS, sweep_session_staging_temps
from kiro_crew.subagent_persistence import (
    create_agent_folder,
    delete_agent_folder,
    mark_delivered,
    prune_stale_tombstones,
)

pytestmark = pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")

#: A delivered run's folder is kept this long; a tombstone backdated past it is due.
_DELIVERED_TTL_SECS = 3600
_PAST_THE_TTL_SECS = 2 * _DELIVERED_TTL_SECS


def _backdate_tombstone(agent_root, agent_id: str, seconds: float) -> None:
    ts_path = agent_root / agent_id / "tombstone.json"
    ts = json.loads(ts_path.read_text(encoding="utf-8"))
    ts["died"] = time.time() - seconds
    ts_path.write_text(json.dumps(ts), encoding="utf-8")


def _prune() -> int:
    """One reaper sweep: delivered folders past the TTL go, the rest stay."""
    return prune_stale_tombstones(
        max_age_days=7,
        delivered_ttl_secs=_DELIVERED_TTL_SECS,  # flake-ok: a retention window, not a wait
    )


async def _run_one_delivered_child(parent_key: str) -> str:
    """Spawn one parented run that completes and is delivered; return its id."""
    from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
    from kiro_crew.subagent import SubagentManager

    sessions = MagicMock()
    sessions.get_pid = MagicMock(return_value=None)
    provider = AsyncMock()
    provider.start = AsyncMock()
    provider.shutdown = AsyncMock()
    provider.context_usage_pct = lambda: 0.0
    provider.context_window_tokens = lambda: 0
    provider.context_used_tokens = lambda: 0

    async def _ok(*_a, **_kw):
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="done")
        yield LLMEvent(kind=EVENT_COMPLETE)

    provider.stream = MagicMock(side_effect=lambda *a, **kw: _ok())
    sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
    sessions.release = MagicMock()
    sessions.reset = AsyncMock()
    sessions.record_success = MagicMock()
    sessions.get_agent = MagicMock(return_value="")
    sessions.get_agent_selection = MagicMock(return_value=("template", ""))
    sessions.get_approval_policy = MagicMock(return_value="auto")

    ctx = MagicMock()
    ctx.build_message = MagicMock(return_value=("msg", None))
    ctx.hooks.on_tool_call = MagicMock()
    ctx.hooks.auto_approve_subagent_spawn = True

    manager = SubagentManager(sessions=sessions, ctx_builder=ctx, on_done=AsyncMock())
    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        info = manager.spawn("record reclaim", parent_session_key=parent_key)
        assert info is not None
        # flake-ok: the spawned run ends on its own once the stubbed stream completes
        await manager._tasks[info.id]
    return info.id


@pytest.mark.asyncio
async def test_a_reclaimed_run_folder_takes_its_inherited_session_record(agent_root) -> None:
    agent_id = await _run_one_delivered_child("dashboard:default")
    # Off the event loop, as the reaper and the janitor run: a transcript lock taken
    # there releases its sidecar before the call returns, so the janitor finds it free.
    await asyncio.to_thread(_reclaim_and_sweep, agent_root, agent_id)


def _reclaim_and_sweep(agent_root, agent_id: str) -> None:
    log = ConversationLog()
    key = f"subagent:{agent_id}"
    transcript = log._path(key)
    lock = log._lock_path(key)
    # The run froze its parent's choice into a record of its own.
    assert transcript.is_file() and lock.is_file()
    metadata = log.get_metadata(key)
    assert resolver.SNAPSHOT_FIELD in metadata
    assert not log.has_messages(key)

    _backdate_tombstone(agent_root, agent_id, _PAST_THE_TTL_SECS)
    assert _prune() == 1
    assert not (agent_root / agent_id).exists()
    assert not transcript.exists()

    # The janitor reclaims the lock sentinel once it has sat an hour with no transcript.
    later = time.time() + STAGING_TEMP_MIN_AGE_SECS + 60
    assert sweep_session_staging_temps(transcript.parent, now=later) >= 1
    assert not lock.exists()


def test_a_run_folder_inside_its_window_keeps_its_record(agent_root) -> None:
    create_agent_folder("kept1", task="t", parent_session="dashboard:default")
    resolver.inherit_snapshot("subagent:kept1", "dashboard:default")
    mark_delivered("kept1")
    assert _prune() == 0
    assert ConversationLog().has_log("subagent:kept1")


def test_a_record_holding_more_than_the_inherited_choice_is_kept(agent_root) -> None:
    log = ConversationLog()
    log.update_metadata("subagent:titled", {"title": "named by its owner"})
    resolver.inherit_snapshot("subagent:titled", "dashboard:default")
    create_agent_folder("titled", task="t", parent_session="dashboard:default")
    mark_delivered("titled")
    _backdate_tombstone(agent_root, "titled", _PAST_THE_TTL_SECS)
    assert _prune() == 1
    assert log.has_log("subagent:titled")
    assert log.get_metadata("subagent:titled")["title"] == "named by its owner"


def test_a_record_holding_a_message_is_kept(agent_root) -> None:
    log = ConversationLog()
    resolver.inherit_snapshot("subagent:spoke", "dashboard:default")
    log.append("subagent:spoke", "user", "a row the inheritance did not write")
    create_agent_folder("spoke", task="t", parent_session="dashboard:default")
    mark_delivered("spoke")
    _backdate_tombstone(agent_root, "spoke", _PAST_THE_TTL_SECS)
    assert _prune() == 1
    assert log.has_messages("subagent:spoke")


def test_a_record_without_the_inherited_choice_is_kept(agent_root) -> None:
    log = ConversationLog()
    log.update_metadata("subagent:plain", {})
    assert log.has_log("subagent:plain")
    assert resolver.SNAPSHOT_FIELD not in log.get_metadata("subagent:plain")
    create_agent_folder("plain", task="t", parent_session="dashboard:default")
    mark_delivered("plain")
    _backdate_tombstone(agent_root, "plain", _PAST_THE_TTL_SECS)
    assert _prune() == 1
    assert log.has_log("subagent:plain")


def test_a_delete_the_platform_refused_is_tried_again(agent_root, monkeypatch) -> None:
    from kiro_crew import session_line_delete

    monkeypatch.setattr(session_line_delete, "_DELETE_RETRY_SECS", 0.0)
    resolver.inherit_snapshot("subagent:busy", "dashboard:default")
    create_agent_folder("busy", task="t", parent_session="dashboard:default")
    mark_delivered("busy")
    _backdate_tombstone(agent_root, "busy", _PAST_THE_TTL_SECS)
    delete = ConversationLog.delete_session
    refusals = [False]

    def _sharing_violation_once(self, key: str, **kwargs):
        if refusals:
            return refusals.pop()
        return delete(self, key, **kwargs)

    monkeypatch.setattr(ConversationLog, "delete_session", _sharing_violation_once)
    assert _prune() == 1
    assert refusals == []
    assert not ConversationLog().has_log("subagent:busy")


def test_a_deleted_run_folder_takes_its_inherited_session_record(agent_root) -> None:
    create_agent_folder("gone1", task="t", parent_session="dashboard:default")
    resolver.inherit_snapshot("subagent:gone1", "dashboard:default")
    log = ConversationLog()
    assert log.has_log("subagent:gone1")
    delete_agent_folder("gone1")
    assert not (agent_root / "gone1").exists()
    assert not log.has_log("subagent:gone1")


def test_a_folder_with_no_record_creates_no_lock_sentinel(agent_root) -> None:
    create_agent_folder("bare1", task="t")
    mark_delivered("bare1")
    _backdate_tombstone(agent_root, "bare1", _PAST_THE_TTL_SECS)
    assert _prune() == 1
    log = ConversationLog()
    assert not log.has_log("subagent:bare1")
    assert not log._lock_path("subagent:bare1").exists()
