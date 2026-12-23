"""``AcpSessionProvider`` where the runtime fabric changes it: the folder a session on a
shared runtime names, and how a new conversation ends the old one."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from test_acp_session_provider import TestNewConversation as _Cases
from test_acp_session_provider import _make_handle, _make_runtime

from kiro_crew.acp import session_provider_new_conversation as snc
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.testing.wait import finished

_runtime_with_new_session = _Cases()._runtime_with_new_session


@pytest.mark.usefixtures("runtime_fabric_on")
def test_work_dir_is_the_sessions_own_folder_on_a_shared_runtime():
    """A session bound to another folder than the runtime's reports its own: a
    restart, a new conversation and a run-directory reclaim act on it."""
    handle = _make_handle()
    # A folder as the host spells it: a session's cwd is the path it was opened on.
    handle._bound_cwd = str(Path("/home/user/project-b"))
    runtime = _make_runtime()
    runtime._work_dir = Path("/home/user/workspace")
    provider = AcpSessionProvider(handle, runtime)
    assert provider._work_dir == Path("/home/user/project-b")
    assert provider.cwd == handle._bound_cwd


@pytest.mark.asyncio
async def test_a_background_end_returns_before_the_old_session_is_ended():
    # A workflow worker's next step must not wait for the engine to delete the
    # step before; the fresh handle is committed before the old one ends.
    old = _make_handle(session_id="old-session-1")
    gate = asyncio.Event()

    async def slow_destroy():
        await gate.wait()

    old.destroy = AsyncMock(side_effect=slow_destroy)
    runtime, new_handle = _runtime_with_new_session()
    provider = AcpSessionProvider(old, runtime)

    await finished(
        provider.new_conversation(end_old_in_background=True),
        "provider.new_conversation(end_old_in_background=True)",
    )

    assert provider._handle is new_handle
    await asyncio.sleep(0)
    assert not gate.is_set() and len(old.destroy.await_args_list) == 1
    gate.set()
    await finished(asyncio.gather(*list(snc._ENDING)), "asyncio.gather(*list(snc._ENDING))")
    assert not snc._ENDING


@pytest.mark.asyncio
async def test_off_the_fresh_conversation_opens_in_the_runtimes_folder(
    runtime_fabric_off, monkeypatch
):
    """Off, as on main: the runtime's folder, never the provider's own."""
    old = _make_handle(session_id="old-session-1")
    old._bound_cwd = "/workspaces/b"
    runtime, _new_handle = _runtime_with_new_session()
    provider = AcpSessionProvider(old, runtime)
    monkeypatch.setattr(AcpSessionProvider, "_work_dir", property(lambda _self: "/elsewhere"))

    await provider.new_conversation()

    assert runtime.create_session.await_args.kwargs["cwd"] == "/tmp/ws"


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_on_the_fresh_conversation_opens_in_the_sessions_folder():
    old = _make_handle(session_id="old-session-1")
    old._bound_cwd = "/workspaces/b"
    runtime, _new_handle = _runtime_with_new_session()
    provider = AcpSessionProvider(old, runtime)

    await provider.new_conversation()

    assert str(runtime.create_session.await_args.kwargs["cwd"]) == str(Path("/workspaces/b"))
