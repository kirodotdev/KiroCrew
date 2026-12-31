"""A KAS teardown that the engine answers after Crew stopped waiting still counts.

KAS scans its whole session store before it deletes one record, so with a few
thousand sessions on disk its answer to ``_kiro/session/delete`` often lands a
second or two after the teardown wait ends. ``terminate_session`` still returns at
the deadline, but the runtime keeps the request registered: a late success confirms
the teardown and is not logged as unmatched. A late error answer or the runtime's
death confirms nothing.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from acp_runtime_helpers import _drain, _feed, _RunningLoopStreamReader, _start_reader, _stop_reader

from kiro_crew.acp import runtime as runtime_facade
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.types import ACP_BACKEND_KAS, METHOD_KAS_SESSION_DELETE
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import async_wait_until

_SID = "sess_5b2e8c1d-3f4a-4b6c-9d7e-8f9a0b1c2d3e"


@pytest.fixture(autouse=True)
def _the_wait_ends_at_once(_floor_monkeypatch):
    # Literal 0, the timeout path: the wait ends on its first yield, so an answer the
    # test feeds after the call returns is late by construction. Patched through the
    # facade: the name is shared across the runtime family (_facade_mirror).
    _floor_monkeypatch.setattr(runtime_facade, "_TERMINATE_TIMEOUT", 0)


def _kas_runtime(tmp_path):
    """A KAS runtime on a fake process: stdout is fed by the test, stdin records writes."""
    runtime = AcpRuntime(work_dir=tmp_path / "ws", sandbox_mode="off", acp_backend=ACP_BACKEND_KAS)
    reader = _RunningLoopStreamReader()
    proc = MagicMock()
    proc.stdout = reader
    proc.stdin = MagicMock()
    proc.stdin.write = MagicMock()
    proc.stdin.drain = AsyncMock()
    proc.returncode = None
    proc.pid = UNALLOCATABLE_PID
    runtime._process = proc
    runtime._initialized = True
    return runtime, reader, proc


def _deletes_sent(proc) -> list[int]:
    frames = [json.loads(c.args[0].decode()) for c in proc.stdin.write.call_args_list]
    return [f["id"] for f in frames if f.get("method") == METHOD_KAS_SESSION_DELETE]


def _answer(reader, req_id: int, *, error: dict | None = None) -> None:
    frame: dict = {"jsonrpc": "2.0", "id": req_id}
    frame.update({"error": error} if error else {"result": {"success": True}})
    _feed(reader, frame)


class TestALateTeardownAnswerStillCounts:
    @pytest.mark.asyncio
    async def test_a_teardown_answered_after_the_wait_is_confirmed(self, tmp_path, caplog):
        runtime, reader, proc = _kas_runtime(tmp_path)
        runtime._session_queues[_SID] = asyncio.Queue()
        task = await _start_reader(runtime)
        try:
            with caplog.at_level("DEBUG", logger="kiro_crew.acp.runtime"):
                await runtime.terminate_session(_SID)
                # The caller stopped waiting with no answer: not confirmed yet.
                assert _SID in runtime._unconfirmed_teardowns
                assert _SID not in runtime._session_queues
                (req_id,) = _deletes_sent(proc)
                _answer(reader, req_id)
                await async_wait_until(
                    lambda: _SID not in runtime._unconfirmed_teardowns,
                    describe=lambda: f"unconfirmed: {sorted(runtime._unconfirmed_teardowns)}",
                )
            assert "Unmatched response" not in caplog.text
        finally:
            await _stop_reader(task)

    @pytest.mark.asyncio
    async def test_a_late_error_answer_keeps_the_teardown_unconfirmed(self, tmp_path):
        runtime, reader, proc = _kas_runtime(tmp_path)
        task = await _start_reader(runtime)
        try:
            await runtime.terminate_session(_SID)
            (req_id,) = _deletes_sent(proc)
            _answer(reader, req_id, error={"code": -32603, "message": "internal error"})
            await _drain(reader)
            assert req_id not in runtime._pending_requests
            assert _SID in runtime._unconfirmed_teardowns
        finally:
            await _stop_reader(task)

    @pytest.mark.asyncio
    async def test_a_death_before_the_answer_keeps_the_teardown_unconfirmed(self, tmp_path):
        runtime, _reader, proc = _kas_runtime(tmp_path)
        await runtime.terminate_session(_SID)
        (req_id,) = _deletes_sent(proc)
        assert req_id in runtime._pending_requests  # still listening for the answer
        runtime._mark_dead("test: the process went away")
        assert req_id not in runtime._pending_requests
        assert _SID in runtime._unconfirmed_teardowns
