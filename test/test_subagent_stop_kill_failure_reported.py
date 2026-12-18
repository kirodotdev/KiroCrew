"""A user Stop whose kill failed tells the parent so, as the run's own record does.

A Stop that cannot end the sub-agent's process leaves the record ``outcome``
``stopped`` with ``error`` ``kill failed: …`` (``subagent_ending.classify_ending``:
"a stopped run's error text names what the stop could not do"). ``spawn_status``
reads that record as ``[ENDED WITH ERROR · kill failed: …]`` and ``spawn_sub_agents``
as ``status: error``. The completion the parent Bot actually receives is composed
from the same record, so it must carry the same failure: the process may still run.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
import subagent_force_stop_audit_helpers
from subagent_force_stop_audit_helpers import (
    _REFUSAL,
    _kill_path_stubs,
    _overdue_run,
)

from kiro_crew.slack.gateway import _compose_subagent_completion
from kiro_crew.subagent_ending import STOPPED_BEFORE_COMPLETING

_kill_seam = subagent_force_stop_audit_helpers._kill_seam
_leads_its_own_group = subagent_force_stop_audit_helpers._leads_its_own_group
_no_tree_behind_the_leader = subagent_force_stop_audit_helpers._no_tree_behind_the_leader

# Each run builds a SubagentManager whose task queue holds tasks.db open.
pytestmark = pytest.mark.usefixtures("close_subagent_managers")


@pytest.mark.asyncio
async def test_a_user_stop_whose_kill_failed_names_the_failure_in_the_completion() -> None:
    manager, info, _key = _overdue_run("stop1", pid=7171)
    info._session_sharing = False
    info.result = "half of the work"
    children, alive, start_id, sweep = _kill_path_stubs()

    with (
        patch("kiro_crew.subagent.Stats"),
        patch("kiro_crew.subagent.sel"),
        patch("kiro_crew.subagent.write_tombstone"),
        children,
        alive,
        start_id,
        sweep,
        patch(
            "kiro_crew.platform_compat.kill_process_group",
            MagicMock(side_effect=_REFUSAL),
        ),
    ):
        # The dashboard Stop (DELETE /api/spawn/<id>) runs this.
        assert await manager.cancel("stop1") is True

    # The record: a neutral stop that names what the stop could not do.
    assert info.outcome == "stopped"
    assert info.error.startswith("kill failed: ValueError: kill_process_group: refusing")
    # The parent received the record once.
    manager._on_done.assert_awaited_once()
    (delivered,) = manager._on_done.await_args.args
    assert delivered is info

    report = _compose_subagent_completion(info, _flush_only=False)

    assert report.status == "stopped by user"
    assert f"Stopped by the user {STOPPED_BEFORE_COMPLETING}" in report.detail
    # What the parent Bot reads must say the process was not stopped.
    assert "kill failed: ValueError: kill_process_group: refusing" in report.announce, (
        "the completion the parent reads drops the kill failure its record carries:\n"
        + report.announce
    )
