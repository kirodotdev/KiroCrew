"""``workflow_status``'s description names every status its reply can carry.

A Task Runner run that a person paused, or that a restart left un-resumed, reads
``paused`` (``registry.STATUS_PAUSED``, an active status the spec lists). The
test pauses a real run through ``WorkflowService.pause`` (the call the Task
Runner's workflow port makes), reads it back through the real ``GET`` route and
the tool, and checks the description against the registry's own status set.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from member_memory_helpers import make_request

from kiro_crew import mcp_core
from kiro_crew.dashboard.handlers import workflows as routes
from kiro_crew.mcp_core import _call_tool_inner
from kiro_crew.mcp_tools.catalog.workflows import schemas
from kiro_crew.testing.wait import default_timeout
from kiro_crew.workflows import registry
from kiro_crew.workflows.registry import RunHandle
from kiro_crew.workflows.service import WorkflowService

#: Every run status the registry defines, read from its ``STATUS_*`` constants.
_STATUSES = frozenset(
    value
    for key, value in vars(registry).items()
    if key.startswith("STATUS_") and isinstance(value, str)
)


class _NoSessions:
    async def get_or_create(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("no agent session is opened by a status read")

    def release(self, *args: Any, **kwargs: Any) -> None:
        pass

    async def destroy(self, *args: Any) -> None:
        pass


def _description(tool: str) -> str:
    return next(spec["description"] for spec in schemas() if spec["name"] == tool)


async def _status_reply(svc: WorkflowService, run_id: str) -> str:
    loop = asyncio.get_running_loop()
    state = SimpleNamespace(owner_id="owner", workflow_service=svc)

    def _get(path: str, session_key: str | None = None, **_: Any) -> dict:
        assert path == f"/api/workflows/runs/{run_id}", path

        async def _route() -> Any:
            request = make_request(
                state, path, owner=True, session="", match_info={"run_id": run_id}
            )
            return await routes.api_workflow_run_get(request)

        response = asyncio.run_coroutine_threadsafe(_route(), loop).result(
            timeout=default_timeout()
        )
        return json.loads(response.text)

    with (
        patch.object(mcp_core, "_get", _get),
        patch.object(mcp_core, "_resolve_session_key", return_value="dashboard:chat-1"),
        patch.object(mcp_core, "_resolve_session_key_strict", return_value="dashboard:chat-1"),
        patch.object(mcp_core, "sel", MagicMock()),
    ):
        return await asyncio.wait_for(
            asyncio.to_thread(_call_tool_inner, "workflow_status", {"run_id": run_id}),
            default_timeout(),
        )


def test_registry_status_set_is_the_one_checked() -> None:
    assert registry.STATUS_PAUSED in _STATUSES
    assert _STATUSES >= registry.ACTIVE_STATUSES


@pytest.mark.asyncio
async def test_paused_run_reads_paused_and_the_description_names_it(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    svc = WorkflowService(sessions=_NoSessions(), persist=False)
    handle = RunHandle(
        run_id="wf_000001",
        name="nightly plan",
        session_key="dashboard:chat-1",
        driver="taskrunner",
        task_id="task-1",
        source_format="task-plan",
    )
    handle.task = asyncio.create_task(asyncio.Event().wait())
    await svc.registry.register_async(handle, persist=False)
    driver = handle.task
    try:
        assert await asyncio.wait_for(svc.pause("wf_000001"), default_timeout())
    finally:
        driver.cancel()
        done, _ = await asyncio.wait({driver}, timeout=default_timeout())
        assert driver in done, "the paused run's driver task did not end after cancel()"

    out = await _status_reply(svc, "wf_000001")
    assert "**paused**" in out

    description = _description("workflow_status")
    missing = [status for status in _STATUSES if status not in description]
    assert missing == [], description
