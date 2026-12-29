"""A disposable KAS chat's record is deleted even when the gateway's main backend is another.

The sweep serves only ``agent.acp_backend``, so ``leave_record_to_sweep`` sends the delete too.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from session_handle_helpers import bare_session_handle

from kiro_crew import released_sessions, sandbox_launch_mark
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp.types import ACP_BACKEND_CODEX, ACP_BACKEND_KAS, METHOD_KAS_SESSION_DELETE
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.asyncio

_KAS_SID = "sess_3f2a9c1e-7b4d-4e8a-9c2f-1a2b3c4d5e6f"
_KIRO_CLI_MAIN = ""  # ``agent.acp_backend`` for Kiro CLI, as each cleanup tick records it
_DELETE = METHOD_KAS_SESSION_DELETE


def _due() -> list[str]:
    return [e.session_id for e in released_sessions.due()]


async def _end_chat(
    tmp_path, monkeypatch, swept, mode="incognito", *, sandboxed=False, fails=False, sent=None
) -> list[str]:
    """End an own-runtime KAS chat after a tick that swept *swept* (None: no tick yet); return
    what the engine was sent, and the kill, in order. ``fails`` times each delete out, as
    on a large store; an Event ``sent`` is set when it goes out, and it never answers."""
    if swept is not None:
        monkeypatch.setattr(released_sessions, "_swept_backend", swept)
    if sandboxed:
        monkeypatch.setattr(sandbox_launch_mark, "_launched_in_sandbox", True)
    runtime = AcpRuntime(work_dir=tmp_path / "ws", sandbox_mode="off", acp_backend=ACP_BACKEND_KAS)
    runtime._process = object()  # type: ignore[assignment]
    order: list[str] = []

    async def _send(method, *_a, **_k):
        order.append(method)
        if method == _DELETE and sent is not None:
            sent.set()
            await asyncio.Event().wait()  # until the test cancels the shutdown
        if fails and method == _DELETE:
            raise TimeoutError(method)
        return {"success": True} if method == _DELETE else {}

    async def _kill(**_kwargs) -> None:
        order.append("kill")
        runtime._dead = True
        runtime._process = None  # type: ignore[assignment]

    runtime._send_and_await = AsyncMock(side_effect=_send)  # type: ignore[method-assign]
    runtime.kill = AsyncMock(side_effect=_kill)  # type: ignore[method-assign]
    handle = bare_session_handle(_KAS_SID, runtime=runtime, memory_mode=mode, keep_transcript=False)
    provider = AcpSessionProvider(handle, runtime, owns_runtime=True)
    provider.memory_mode = mode
    await provider.shutdown()
    return order


@pytest.mark.parametrize("main_backend", [_KIRO_CLI_MAIN, ACP_BACKEND_CODEX])
@pytest.mark.parametrize("memory_mode", ["incognito", "temporary"])
async def test_a_disposable_kas_chat_on_another_main_backend_deletes_its_record(
    tmp_path, monkeypatch, memory_mode, main_backend
):
    order = await _end_chat(tmp_path, monkeypatch, main_backend, memory_mode)

    # One delete reaches the engine, before its process goes.
    assert order.count(_DELETE) == 1, order
    assert order.index(_DELETE) < order.index("kill"), order
    # And nothing is left that this gateway's sweep would never act on.
    bg = SimpleNamespace(get_bg_session=AsyncMock())
    assert await released_sessions.sweep(bg, main_backend) == 0
    assert not released_sessions.pending()


async def test_a_delete_that_fails_before_the_kill_leaves_the_entry(tmp_path, monkeypatch):
    """A record the in-line delete could not remove keeps its entry, sent once."""
    order = await _end_chat(tmp_path, monkeypatch, _KIRO_CLI_MAIN, fails=True)

    assert order == [_DELETE, "kill"]
    assert _due() == [_KAS_SID]


async def test_a_cancelled_delete_leaves_the_entry(tmp_path, monkeypatch):
    """The entry is stored before the delete: a shutdown cancelled mid-delete leaves it."""
    sent = asyncio.Event()
    task = asyncio.create_task(_end_chat(tmp_path, monkeypatch, _KIRO_CLI_MAIN, sent=sent))
    await asyncio.wait_for(sent.wait(), FALLBACK_TIMEOUT_SECS)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, FALLBACK_TIMEOUT_SECS)

    assert _due() == [_KAS_SID]


async def test_the_stranded_warning_has_nothing_to_report_after_such_a_chat(
    tmp_path, monkeypatch, caplog
):
    # Any entry left now counts as past the grace, so the warning would name it.
    monkeypatch.setattr(released_sessions, "_STRANDED_GRACE_SECS", -1)  # flake-ok: age, not a wait

    await _end_chat(tmp_path, monkeypatch, _KIRO_CLI_MAIN)
    with caplog.at_level("WARNING", logger="kiro_crew.released_sessions"):
        await released_sessions.sweep(SimpleNamespace(get_bg_session=AsyncMock()), _KIRO_CLI_MAIN)

    assert [r.getMessage() for r in caplog.records if r.name == "kiro_crew.released_sessions"] == []


@pytest.mark.parametrize(
    ("swept", "memory_mode"),
    [(ACP_BACKEND_KAS, "incognito"), (None, "temporary")],
    ids=["kas-main", "before-first-tick"],
)
async def test_the_delete_is_left_to_the_sweep_unless_another_backend_was_swept(
    tmp_path, monkeypatch, swept, memory_mode
):
    """A KAS main gateway's sweep deletes the entry. Before the first tick an in-line
    delete on a large store would be cut off by the kill; on another main backend
    that entry waits until KAS is selected again (a documented residual)."""
    assert swept is not None or released_sessions._swept_backend is None
    order = await _end_chat(tmp_path, monkeypatch, swept, memory_mode)

    assert order == ["kill"]
    assert _due() == [_KAS_SID]


async def test_a_persistent_chat_keeps_its_record(tmp_path, monkeypatch):
    order = await _end_chat(tmp_path, monkeypatch, _KIRO_CLI_MAIN, "persistent")

    assert _DELETE not in order
    assert not released_sessions.pending()


@pytest.mark.parametrize("delete_fails", [False, True])
@pytest.mark.parametrize("main_backend", [ACP_BACKEND_KAS, _KIRO_CLI_MAIN])
async def test_a_sandboxed_process_sends_one_delete_before_the_kill(
    tmp_path, monkeypatch, main_backend, delete_fails
):
    """No entry can be stored there, so the one delete goes from ``destroy``; a
    second attempt would push the kill past the caller's shutdown bound."""
    order = await _end_chat(tmp_path, monkeypatch, main_backend, sandboxed=True, fails=delete_fails)

    assert order == [_DELETE, "kill"]
    assert not released_sessions.pending()
