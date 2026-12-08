"""A Kiro Cloud start with an early model pin never leaves its sandbox unaccounted for.

On a KAS start the configured model is sent while the MCP start wait runs
(``providers/kas_start_pin.py``), and the start then waits for that write. The new
cloud session is recorded before that wait, so a Stop landing in it cannot leave the
sandbox both unrecorded and undeleted. When the record itself fails, the pin's task
is stopped and settled around the shielded delete, never before it, so a second
cancel cannot skip the delete. The provider's real start runs on an in-process
runtime double, so no test here starts a child process.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, call

import pytest
from test_kiro_cloud_session import (  # noqa: F401 -- fixtures, used by name
    _choice_rows,
    _developer_flag_on,
    _fast_no_report_ceiling,
    _governed,
    crew_agent,
    handlers,
    section,
)

from kiro_crew.acp.types import ACP_BACKEND_KAS
from kiro_crew.testing.ids import UNALLOCATABLE_PID

#: The id the double's ``create_session`` gives the new cloud session.
CLOUD_SESSION = "cloud-session"


def _runtime(monkeypatch) -> MagicMock:
    """The start's runtime, in process: ``create_session`` sets the mode and returns."""
    from kiro_crew.providers import acp

    handle = MagicMock()
    handle.session_id = CLOUD_SESSION
    runtime = MagicMock(pid=UNALLOCATABLE_PID)
    runtime.spawn = AsyncMock()
    runtime.kill = AsyncMock()
    runtime.terminate_session = AsyncMock()

    async def create_session(*_args, on_mode_set=None, **_kwargs):
        # ``create_session`` calls ``on_mode_set`` once the mode is set, as the real one does.
        if on_mode_set is not None:
            on_mode_set(handle)
        return handle

    runtime.create_session = AsyncMock(side_effect=create_session)
    monkeypatch.setattr(acp, "AcpRuntime", lambda **_kw: runtime)
    return runtime


def _cloud_deletes(runtime: MagicMock) -> list:
    return [
        c for c in runtime.terminate_session.await_args_list if c.kwargs.get("delete_cloud_session")
    ]


@pytest.mark.asyncio
async def test_a_cancel_while_waiting_for_the_pin_keeps_the_cloud_session_recorded(
    handlers, crew_agent, tmp_path, monkeypatch  # noqa: F811
):
    import asyncio

    from kiro_crew.coder import session_launch as sl
    from kiro_crew.providers import acp, acp_runtime_start
    from kiro_crew.session_environment import forget_remote_workspace
    from kiro_crew.testing.wait import await_until, finished

    key = "dashboard:cloud-pin-cancel"
    choices = handlers._choices()
    choices.set(key, "cloud", sl.KIRO_CLOUD_PROVIDER_ID)
    _governed(monkeypatch, None)
    pin_waiting, release_pin = asyncio.Event(), asyncio.Event()

    async def wait_for_pin(_slot):
        pin_waiting.set()
        await await_until(release_pin, what="the test releasing the early pin")
        return False, None

    monkeypatch.setattr(acp_runtime_start, "finish_early_pin", wait_for_pin)
    runtime = _runtime(monkeypatch)
    provider = acp.AcpProvider(
        agent="kirocrew",
        model="pinned-model",
        session_key=key,
        acp_backend=ACP_BACKEND_KAS,
        sandbox_mode="off",
    )
    start = asyncio.create_task(provider._start_kiro_runtime_impl({}, {}))
    try:
        await await_until(pin_waiting, what="the start waiting for its early pin")
        start.cancel()
        with pytest.raises(asyncio.CancelledError):
            await finished(start, "the cancelled cloud start")
        assert _choice_rows(tmp_path)[key].get("cloud_session") == CLOUD_SESSION
        assert _cloud_deletes(runtime) == []
    finally:
        release_pin.set()
        if not start.done():
            start.cancel()
            await finished(
                asyncio.gather(start, return_exceptions=True), "the cancelled start cleanup"
            )
        await finished(provider.shutdown(), "the provider cleanup")
        forget_remote_workspace(key)


@pytest.mark.asyncio
async def test_a_cancel_while_settling_the_pin_still_deletes_an_unrecorded_sandbox(
    handlers, crew_agent, tmp_path, monkeypatch  # noqa: F811
):
    import asyncio

    from kiro_crew.coder import session_launch as sl
    from kiro_crew.providers import acp, acp_runtime_start
    from kiro_crew.session_environment import forget_remote_workspace
    from kiro_crew.testing.wait import await_until, finished

    key = "dashboard:cloud-pin-cleanup-cancel"
    handlers._choices().set(key, "cloud", sl.KIRO_CLOUD_PROVIDER_ID)
    _governed(monkeypatch, None)

    async def unrecordable(*_args, **_kwargs):
        raise RuntimeError("the choice row could not be written")

    monkeypatch.setattr(sl, "record_cloud_session", unrecordable)
    settle_release = asyncio.Event()
    pin_tasks = []
    start = None

    async def cancel_while_settling(slot):
        assert slot.task is not None
        pin_tasks.append(slot.task)
        slot.task.cancel()
        current = asyncio.current_task()
        assert current is start
        asyncio.get_running_loop().call_soon(current.cancel)
        await await_until(settle_release, what="the test releasing the pin settle")

    monkeypatch.setattr(acp_runtime_start, "drop_early_pin", cancel_while_settling)
    runtime = _runtime(monkeypatch)
    provider = acp.AcpProvider(
        agent="kirocrew",
        model="pinned-model",
        session_key=key,
        acp_backend=ACP_BACKEND_KAS,
        sandbox_mode="off",
    )
    start = asyncio.create_task(provider._start_kiro_runtime_impl({}, {}))
    try:
        with pytest.raises(asyncio.CancelledError):
            await finished(start, "the cloud start cancelled while settling its pin")
        assert _cloud_deletes(runtime) == [call(CLOUD_SESSION, delete_cloud_session=True)]
    finally:
        settle_release.set()
        if not start.done():
            start.cancel()
            await finished(
                asyncio.gather(start, return_exceptions=True), "the cancelled start cleanup"
            )
        if pin_tasks:
            await finished(
                asyncio.gather(*pin_tasks, return_exceptions=True), "the early pin cleanup"
            )
        await finished(provider.shutdown(), "the provider cleanup")
        forget_remote_workspace(key)
