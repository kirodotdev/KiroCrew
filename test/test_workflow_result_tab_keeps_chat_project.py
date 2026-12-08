"""A workflow result tab minted for a closed chat keeps that chat's project directory.

The person gave the chat a project directory and closed it before its workflow
finished. The result lands in a new ``workflow-<run>`` tab bound to the chat's
transcript. That tab must start from the stored directory, or its agent runs with
no project and its first save writes the chat's line without one, so reopening
the chat from History runs it outside the repository the person picked.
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


def _snapshot(run_id: str) -> dict:
    record = ExecutionContext(
        None, MemoryStoreRef("default"), "template", "research", selection_name="research"
    ).to_record()
    return {
        "session_key": CLOSED,
        "run_id": run_id,
        "status": "finished",
        "result": f"RESULT-{run_id}",
        "execution_context": record,
    }


@pytest.mark.asyncio
async def test_result_tab_takes_and_keeps_the_closed_chats_project(tmp_path, monkeypatch):
    state = await asyncio.to_thread(_state, tmp_path, monkeypatch)
    project = tmp_path / "repo"
    project.mkdir()
    await asyncio.to_thread(
        state.conversation_log.update_metadata,
        CLOSED,
        {"project": str(project), "project_picked": True},
    )

    assert await inject_bound_workflow_result(state, "r3", _snapshot("r3"))

    tab = state.get_slot("workflow-r3")
    assert tab.project == str(project), f"result tab project is {tab.project!r}"
    assert tab._project_picked is True
    await asyncio.to_thread(_save_slot_to_history, state, tab, force=True)
    line = state.conversation_log._read_metadata(CLOSED)
    assert line.get("project") == str(
        project
    ), f"after the result tab's save the chat's line holds project={line.get('project')!r}"
    assert line.get("project_picked") is True


@pytest.mark.asyncio
async def test_result_tab_of_a_chat_with_no_project_stays_without_one(tmp_path, monkeypatch):
    state = await asyncio.to_thread(_state, tmp_path, monkeypatch)
    assert await inject_bound_workflow_result(state, "r4", _snapshot("r4"))
    tab = state.get_slot("workflow-r4")
    assert not tab.project


@pytest.mark.asyncio
async def test_a_second_result_tab_keeps_the_first_tabs_cleared_project(tmp_path, monkeypatch):
    """A second result tab minted beside one that cleared the directory keeps it cleared.

    The first tab's clear is newer than the chat's line, which still holds the old
    directory, so the second tab must not bring that directory back.
    """
    state = await asyncio.to_thread(_state, tmp_path, monkeypatch)
    project = tmp_path / "repo"
    project.mkdir()
    await asyncio.to_thread(
        state.conversation_log.update_metadata, CLOSED, {"project": str(project)}
    )
    assert await inject_bound_workflow_result(state, "r5", _snapshot("r5"))
    first = state.get_slot("workflow-r5")
    assert first.project == str(project)
    first.project = ""

    assert await inject_bound_workflow_result(state, "r6", _snapshot("r6"))
    second = state.get_slot("workflow-r6")

    assert second._binding is first._binding
    assert second.project == first.project == ""
