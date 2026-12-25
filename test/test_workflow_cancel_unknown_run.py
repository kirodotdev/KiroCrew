"""``workflow_cancel`` on a run id the gateway does not hold says "no such run".

The cancel route answers ``{"cancelled": false}`` both for a run that already
ended and for a run id it has never heard of. On that answer the tool reads the
run once and says "no such run" only when the read route answers its own 404
body, as ``workflow_status``, ``workflow_result`` and ``workflow_rerun_subtree``
do for the unknown id. These tests drive the real cancel and read routes over a
real ``WorkflowService`` on the test's loop; the tool runs on a worker thread, as
it runs in its own MCP process, and only its HTTP hop to the routes is bridged.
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
from kiro_crew.testing.wait import default_timeout
from kiro_crew.workflows.registry import STATUS_FINISHED, RunHandle
from kiro_crew.workflows.service import WorkflowService

_FINISHED = "wf_000001"
_RUNNING = "wf_000002"
_UNKNOWN = "wf_009999"


class _NoSessions:
    async def get_or_create(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("no agent session is opened by a cancel")

    def release(self, *args: Any, **kwargs: Any) -> None:
        pass

    async def destroy(self, *args: Any) -> None:
        pass


async def _gateway(tmp_path, monkeypatch) -> SimpleNamespace:
    """A real service holding one finished and one running run."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    svc = WorkflowService(sessions=_NoSessions(), persist=False)
    await svc.registry.register_async(
        RunHandle(run_id=_FINISHED, name="nightly", session_key="dashboard:chat-1"), persist=False
    )
    await svc.registry.mark_terminal_async(_FINISHED, STATUS_FINISHED, result="ok")
    running = RunHandle(run_id=_RUNNING, name="live", session_key="dashboard:chat-1")
    running.task = asyncio.create_task(asyncio.Event().wait())
    await svc.registry.register_async(running, persist=False)
    return SimpleNamespace(svc=svc, running=running, calls=[])


async def _call(gateway: SimpleNamespace, tool: str, run_id: str) -> str:
    """Run *tool* on a worker thread with its HTTP hop answered by the real routes."""
    loop = asyncio.get_running_loop()
    state = SimpleNamespace(owner_id="owner", workflow_service=gateway.svc)

    def _answer(handler, path: str, method: str) -> dict:
        gateway.calls.append((method, path))

        async def _route() -> Any:
            # Built on the loop: a request body is a stream bound to it.
            request = make_request(
                state,
                path,
                method=method,
                body={} if method == "POST" else None,
                owner=True,
                session="",
                match_info={"run_id": path.split("/")[4]},
            )
            return await handler(request)

        response = asyncio.run_coroutine_threadsafe(_route(), loop).result(
            timeout=default_timeout()
        )
        return json.loads(response.text)

    def _post(path: str, body: dict | None = None, **_: Any) -> dict:
        assert path.endswith("/cancel"), path
        return _answer(routes.api_workflow_run_cancel, path, "POST")

    def _get(path: str, session_key: str | None = None, **_: Any) -> dict:
        assert path.count("/") == 4, path
        return _answer(routes.api_workflow_run_get, path, "GET")

    with (
        patch.object(mcp_core, "_post", _post),
        patch.object(mcp_core, "_get", _get),
        patch.object(mcp_core, "_resolve_session_key", return_value="dashboard:chat-1"),
        patch.object(mcp_core, "_resolve_session_key_strict", return_value="dashboard:chat-1"),
        patch.object(mcp_core, "sel", MagicMock()),
    ):
        return await asyncio.wait_for(
            asyncio.to_thread(_call_tool_inner, tool, {"run_id": run_id}), default_timeout()
        )


async def _drop(gateway: SimpleNamespace) -> None:
    gateway.running.task.cancel()
    done, _ = await asyncio.wait({gateway.running.task}, timeout=default_timeout())
    assert gateway.running.task in done, "the running run's driver task did not end after cancel()"


@pytest.mark.asyncio
async def test_cancel_of_unknown_run_says_no_such_run(tmp_path, monkeypatch) -> None:
    gateway = await _gateway(tmp_path, monkeypatch)
    try:
        out = await _call(gateway, "workflow_cancel", _UNKNOWN)
        status = await _call(gateway, "workflow_status", _UNKNOWN)
    finally:
        await _drop(gateway)
    assert "no such run" in status
    assert "already done" not in out
    assert out == "workflow_cancel: no such run"


@pytest.mark.asyncio
async def test_cancel_of_finished_run_reads_as_before(tmp_path, monkeypatch) -> None:
    gateway = await _gateway(tmp_path, monkeypatch)
    try:
        out = await _call(gateway, "workflow_cancel", _FINISHED)
    finally:
        await _drop(gateway)
    assert out == f"Run `{_FINISHED}`: not cancellable (already done?)"


@pytest.mark.asyncio
async def test_cancel_of_running_run_reads_as_before(tmp_path, monkeypatch) -> None:
    gateway = await _gateway(tmp_path, monkeypatch)
    driver = gateway.running.task
    try:
        out = await _call(gateway, "workflow_cancel", _RUNNING)
        assert out == f"Run `{_RUNNING}`: cancelled"
        done, _ = await asyncio.wait({driver}, timeout=default_timeout())
        assert driver in done, "workflow_cancel did not end the run's driver task"
        assert driver.cancelled()
        # A cancel that takes effect makes one request: the POST.
        assert gateway.calls == [("POST", f"/api/workflows/runs/{_RUNNING}/cancel")]
    finally:
        await _drop(gateway)


@pytest.mark.parametrize(
    "read",
    [
        pytest.param({"error": "connection refused", "transport_error": True}, id="transport"),
        pytest.param({"error": "Workflow memory access refused"}, id="memory-refusal"),
        pytest.param({"error": "no such run", "run_id": "wf_000003"}, id="failed-run-error"),
        pytest.param({"run_id": "wf_000003", "status": "paused"}, id="paused-run"),
    ],
)
def test_cancel_keeps_the_reply_unless_the_read_says_no_such_run(read: dict) -> None:
    with (
        patch.object(mcp_core, "_post", return_value={"run_id": "wf_000003", "cancelled": False}),
        patch.object(mcp_core, "_get", return_value=read) as get,
        patch.object(mcp_core, "_resolve_session_key", return_value="dashboard:chat-1"),
        patch.object(mcp_core, "_resolve_session_key_strict", return_value="dashboard:chat-1"),
        patch.object(mcp_core, "sel", MagicMock()),
    ):
        out = _call_tool_inner("workflow_cancel", {"run_id": "wf_000003"})
    assert out == "Run `wf_000003`: not cancellable (already done?)"
    assert get.call_args[0][0] == "/api/workflows/runs/wf_000003"
