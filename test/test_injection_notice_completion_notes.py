"""The injection-failure notice keeps the completion event's warning and note lines.

When a sub-agent's completion cannot be injected into its parent,
``notify_injection_failed`` queues a stand-in ``[Subagent completion event]`` for the
parent's next turn and points it at ``result.txt``. The real completion
(``_compose_subagent_completion``) ends with lines ``result.txt`` does not hold: a
completed run that made no tool calls, a tool call written as text, a turn the
watchdog ended, an unverified model, Crew's tools withheld, and an isolated run's
worktree and commits. The stand-in must carry the same lines on the same outcomes.

Drives the real manager's ``notify_injection_failed`` and reads the queued notice.
"""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest
from subagent_coverage_helpers import _info, _manager

from kiro_crew.constants import (
    LEAKED_TOOL_CALL_NOTE,
    NO_TOOL_CALLS_NOTE,
    UNVERIFIED_MODEL_NOTE,
)
from kiro_crew.subagent import SubagentInfo
from kiro_crew.testing.wait import await_until

pytestmark = pytest.mark.usefixtures("close_subagent_managers")

_WORKTREE = (
    "Note: Agent `a1` worked in its own git worktree <wt> (detached at 0123456789ab); "
    "1 commit(s) 0123456789ab..HEAD: abc1234. "
    "The worktree is kept there; review or merge the commits from it."
)


async def _queued_notice(info: SubagentInfo) -> str:
    seen: list[dict] = []
    queued = asyncio.Event()

    async def _on_event(_etype: str, _info: SubagentInfo, extra: dict) -> None:
        seen.append(extra)
        queued.set()

    mgr = _manager(on_event=_on_event)
    with patch("kiro_crew.dashboard.chat_utils.dashboard_slot_key", return_value="slot-1"):
        mgr.notify_injection_failed(info, reason="ACP process died")
    await await_until(queued, what="the injection-failure notice was queued")
    assert len(seen) == 1
    return str(seen[0]["failure_msg"])


def _run(**kw: object) -> SubagentInfo:
    fields: dict[str, object] = dict(
        parent_session_key="dash:1",
        done=True,
        result="Wrote src/app.py and committed it.",
        _exec_started=100.0,
        tool_count=3,
        turns=1,
    )
    fields.update(kw)
    return _info(**fields)


@pytest.mark.asyncio
async def test_no_tool_calls_warning_is_kept():
    info = _run(tool_count=0, turns=0)
    assert info.outcome == "completed" and info.made_no_tool_calls
    assert NO_TOOL_CALLS_NOTE in await _queued_notice(info)


@pytest.mark.asyncio
async def test_leaked_tool_call_warning_is_kept():
    assert LEAKED_TOOL_CALL_NOTE in await _queued_notice(_run(leaked_tool_call=True))


@pytest.mark.asyncio
async def test_worktree_note_is_kept_on_completion_and_on_failure():
    assert _WORKTREE in await _queued_notice(_run(worktree_note=_WORKTREE))
    failed = _run(error="boom", worktree_note=_WORKTREE)
    assert failed.outcome == "failed"
    assert _WORKTREE in await _queued_notice(failed)


@pytest.mark.asyncio
async def test_watchdog_note_is_kept():
    info = _run(stale_idle_secs=600.0)
    assert info.stale_turn_end_note
    assert info.stale_turn_end_note in await _queued_notice(info)


@pytest.mark.asyncio
async def test_unverified_model_and_withheld_tools_notes_are_kept():
    info = _run(requested_model="pinned-model", crew_tools_withheld="a settings file")
    assert info.served_model_unverified and info.crew_tools_withheld_note
    msg = await _queued_notice(info)
    assert UNVERIFIED_MODEL_NOTE in msg
    assert info.crew_tools_withheld_note in msg
    failed = _run(error="boom", requested_model="pinned-model", crew_tools_withheld="x")
    assert failed.outcome == "failed"
    failed_msg = await _queued_notice(failed)
    assert UNVERIFIED_MODEL_NOTE not in failed_msg
    assert failed.crew_tools_withheld_note in failed_msg


@pytest.mark.asyncio
async def test_stopped_run_gets_no_no_tool_calls_warning():
    info = _run(user_stopped=True, tool_count=0, turns=0)
    assert info.outcome == "stopped"
    assert NO_TOOL_CALLS_NOTE not in await _queued_notice(info)


@pytest.mark.asyncio
async def test_plain_completion_gets_no_extra_line():
    msg = await _queued_notice(_run())
    assert "Warning: Agent" not in msg and "Note: Agent" not in msg, msg


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"tool_count": 0, "turns": 0},
        {"leaked_tool_call": True},
        {"stale_idle_secs": 600.0},
        {"requested_model": "pinned-model", "crew_tools_withheld": "a settings file"},
        {"error": "boom", "worktree_note": _WORKTREE, "requested_model": "pinned-model"},
        {"user_stopped": True, "tool_count": 0, "turns": 0, "stale_idle_secs": 5.0},
        {"_digest_flush_only": True, "tool_count": 0, "turns": 0, "worktree_note": _WORKTREE},
    ],
    ids=[
        "plain",
        "no-tool-calls",
        "leaked",
        "watchdog",
        "unverified-withheld",
        "failed-worktree",
        "stopped",
        "flush-only",
    ],
)
async def test_notice_ends_with_the_completion_events_own_notes(fields):
    from kiro_crew.slack.gateway import _compose_subagent_completion

    info = _run(**fields)
    flush_only = info._digest_flush_only
    notes = _compose_subagent_completion(info, _flush_only=flush_only).no_tools_note
    msg = await _queued_notice(info)
    if notes:
        assert msg.endswith(f"\n\n{notes}"), msg
    else:
        assert "Warning: Agent" not in msg and "Note: Agent" not in msg, msg
