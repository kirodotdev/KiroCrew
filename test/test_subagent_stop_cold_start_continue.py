"""A Stop while a sub-agent's session is still loading leaves the conversation continuable.

The ending fence refuses that start and hard-kills its provider, so the stop is not a
failed kill and the next ``spawn_continue`` must not answer ``conversation_busy``.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from subagent_continuable_helpers import continuation_runtime as _continuation_runtime

from kiro_crew.process_identity import ProcessHandle
from kiro_crew.subagent import SubagentInfo
from kiro_crew.testing.wait import await_until

continuation_runtime = _continuation_runtime
_FENCED_START = "kiro_crew.subagent_manager.fenced_start"
pytestmark = pytest.mark.usefixtures("close_subagent_managers", "healthy_host_memory")


@pytest.mark.asyncio
@pytest.mark.parametrize("survives_the_cancel", [False, True])
async def test_a_run_stopped_while_its_session_loads_can_be_continued(
    continuation_runtime, monkeypatch, survives_the_cancel
):
    world = continuation_runtime
    await asyncio.to_thread(world.enroll_collision)
    sessions, manager = world.new_manager()
    try:
        with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
            root = manager.spawn("task", agent="worker", keep=True, cwd=world.project)
            assert root is not None and not root.error
            await await_until(manager._tasks[root.id], what="the first run finishing")
            assert not root.error

            loading = asyncio.Event()

            async def never_loaded():
                loading.set()
                await asyncio.wait_for(asyncio.Event().wait(), timeout=30)

            provider_class = type(world.made[-1])
            alive = [True]
            asked = asyncio.Event()

            async def survived(_handle):
                asked.set()
                return alive[0]

            if survives_the_cancel:
                handle = ProcessHandle(4242, "start", None, {})
                monkeypatch.setattr(f"{_FENCED_START}.process_handle_of", lambda _session: handle)
                monkeypatch.setattr(f"{_FENCED_START}.process_survived_async", survived)
            with patch.object(provider_class, "start", lambda _self: never_loaded()):
                stopped = manager.continue_conversation(root.id, "more", cwd=world.project)
                assert stopped is not None and not stopped.error
                await await_until(loading, what="the continuation's session loading")
                assert await manager.cancel(stopped.id)

                if survives_the_cancel:
                    # The start has unwound and its process is still up: a second one
                    # must not load the session.
                    await await_until(asked, what="the refused start's process being asked about")
                    held = manager.continue_conversation(root.id, "too early", cwd=world.project)
                    assert held is not None and held.error.startswith("conversation_busy")
                    alive[0] = False
                assert stopped.error == ""
                await await_until(stopped._late_kill, what="the refused start's process exiting")

            assert stopped.user_stopped
            assert not stopped.process_stop_unconfirmed

            again = await manager.continue_conversation_async(root.id, "again", cwd=world.project)
            assert again is not None and not again.error, again.error
            await await_until(manager._tasks[again.id], what="the next continuation finishing")
            assert not again.error
    finally:
        await await_until(
            asyncio.create_task(sessions.close_all(drain_timeout=0)), what="the sessions closing"
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("still_up", ["start", "child", "late_record", "kas_close"])
async def test_a_refused_start_stays_held_while_anything_of_it_may_run(monkeypatch, still_up):
    # The start has not unwound, its process tree still stands, that process was recorded
    # only after the stop, or a KAS start could not confirm its runtime ended.
    from kiro_crew.subagent_manager import fenced_start

    up = [True]
    asked = asyncio.Event()

    async def survived(_handle):
        asked.set()
        return still_up in ("child", "late_record") and up[0]

    reads = []

    def handle_of(_session):
        reads.append(None)
        recorded = still_up != "late_record" or len(reads) > 1
        return ProcessHandle(4242 if recorded else None, "start", None, {})

    monkeypatch.setattr(fenced_start, "process_survived_async", survived)
    monkeypatch.setattr(fenced_start, "process_handle_of", handle_of)
    provider = SimpleNamespace(_kas_shutdown_unconfirmed=still_up == "kas_close")
    token = object()
    starting = {token: provider}
    refused = fenced_start.RefusedStarts(starting, dict(starting))
    if still_up != "start":
        starting.clear()
    info = SubagentInfo(id="held", task="task")
    fenced_start.hold_until_exited(info, refused, set())
    assert info.process_stop_unconfirmed
    if still_up == "kas_close":
        await await_until(info._late_kill, what="the refused start being judged")
        assert info.process_stop_unconfirmed
        return
    if still_up in ("child", "late_record"):
        await await_until(asked, what="the process tree being asked about")
        assert info.process_stop_unconfirmed
    up[0] = False
    starting.clear()
    await await_until(info._late_kill, what="the refused start being judged")
    assert not info.process_stop_unconfirmed
