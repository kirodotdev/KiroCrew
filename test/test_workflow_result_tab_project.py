"""A workflow result tab for a closed chat runs in, and saves, that chat's project.

A person gives a chat a project directory, starts a workflow from it and closes
the chat before the run finishes. The result opens a ``workflow-<run>`` tab bound
to the chat's transcript. The tab must start from the directory on the chat's
metadata line: otherwise a follow-up typed there runs outside the repository, and
the tab's first save writes the line back without it.
"""

from __future__ import annotations

import asyncio

import pytest
from test_alias_slot_shared_agent import (  # noqa: F401 -- an autouse fixture
    CLOSED,
    _fresh_surface_registry,
)
from test_alias_slot_shared_project import _state

from kiro_crew.dashboard.chat_persistence import _save_slot_to_history
from kiro_crew.dashboard.workflow_inject import inject_bound_workflow_result
from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef


def _finished(run_id: str) -> dict:
    record = ExecutionContext(
        None, MemoryStoreRef("default"), "template", "research", selection_name="research"
    ).to_record()
    return {
        "session_key": CLOSED,
        "run_id": run_id,
        "status": "finished",
        "result": f"DONE-{run_id}",
        "execution_context": record,
    }


async def _closed_chat_with_project(tmp_path, monkeypatch, **meta):
    state = await asyncio.to_thread(_state, tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    repo.mkdir()
    await asyncio.to_thread(
        state.conversation_log.update_metadata, CLOSED, {"project": str(repo), **meta}
    )
    return state, str(repo)


@pytest.mark.asyncio
async def test_result_tab_runs_in_and_saves_the_closed_chats_project(tmp_path, monkeypatch):
    state, repo = await _closed_chat_with_project(tmp_path, monkeypatch, project_picked=True)

    assert await inject_bound_workflow_result(state, "wfp1", _finished("wfp1"))
    tab = state.get_slot("workflow-wfp1")
    assert (tab.project, tab._project_picked) == (repo, True)

    await asyncio.to_thread(_save_slot_to_history, state, tab, force=True)
    line = state.conversation_log._read_metadata(CLOSED)
    assert (line.get("project"), line.get("project_picked")) == (repo, True)


@pytest.mark.asyncio
async def test_result_tab_of_a_chat_without_a_project_gets_none(tmp_path, monkeypatch):
    state = await asyncio.to_thread(_state, tmp_path, monkeypatch)

    assert await inject_bound_workflow_result(state, "wfp2", _finished("wfp2"))
    assert not state.get_slot("workflow-wfp2").project


@pytest.mark.asyncio
async def test_a_live_tabs_cleared_project_outranks_the_older_line(tmp_path, monkeypatch):
    # An earlier result tab on the same chat cleared the directory and has not
    # saved yet. The line still holds the old one, which must not come back.
    state, repo = await _closed_chat_with_project(tmp_path, monkeypatch)
    assert await inject_bound_workflow_result(state, "wfp3", _finished("wfp3"))
    first = state.get_slot("workflow-wfp3")
    assert first.project == repo
    first.project = ""

    assert await inject_bound_workflow_result(state, "wfp4", _finished("wfp4"))
    second = state.get_slot("workflow-wfp4")
    assert second._binding is first._binding
    assert second.project == ""
