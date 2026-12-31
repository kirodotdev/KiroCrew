"""Only ``{"success": true}`` confirms a KAS ``_kiro/session/delete``.

KAS answers its delete with a Boolean ``success``. A ``false`` is a refusal or a
missing record, so it, a result with no ``success`` and a malformed one leave the
teardown unconfirmed and the released-record delete unfinished, whether the answer
arrives within the wait or after it. A non-KAS teardown verb keeps counting any
answer that is not an error.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from acp_runtime_helpers import _feed, _RunningLoopStreamReader, _start_reader, _stop_reader

from kiro_crew.acp import runtime as runtime_facade
from kiro_crew.acp import runtime_session_registry as registry
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.types import ACP_BACKEND_KAS, METHOD_KAS_SESSION_DELETE
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import async_wait_until

_SID = "sess_7c1d2e3f-4a5b-4c6d-8e9f-0a1b2c3d4e5f"

_UNCONFIRMED = [{"success": False}, {}, {"success": "true"}, {"success": 1}, None, []]
# The answers a reader routes as a result object; ``None`` and ``[]`` are covered above.
_UNCONFIRMED_OBJECTS = [{"success": False}, {}, {"success": "true"}, {"success": 1}]


def _kas_runtime(tmp_path):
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


async def _answer_when_sent(reader, proc, result) -> None:
    await async_wait_until(lambda: _deletes_sent(proc), describe=lambda: "no delete sent")
    (req_id,) = _deletes_sent(proc)
    _feed(reader, {"jsonrpc": "2.0", "id": req_id, "result": result})


class TestTheAcknowledgement:
    def test_only_a_literal_true_confirms_the_kas_delete(self):
        assert registry._teardown_acknowledged(METHOD_KAS_SESSION_DELETE, {"success": True})
        for result in _UNCONFIRMED:
            assert not registry._teardown_acknowledged(METHOD_KAS_SESSION_DELETE, result), result

    def test_another_hosts_teardown_verb_keeps_its_convention(self):
        assert registry._teardown_acknowledged("_kiro.dev/session/terminate", {})
        assert registry._teardown_acknowledged("_kiro.dev/session/terminate", None)


class TestATimelyAnswer:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("result", _UNCONFIRMED_OBJECTS)
    async def test_an_unconfirmed_answer_keeps_the_teardown_unconfirmed(self, tmp_path, result):
        runtime, reader, proc = _kas_runtime(tmp_path)
        task = await _start_reader(runtime)
        try:
            await asyncio.gather(
                runtime.terminate_session(_SID), _answer_when_sent(reader, proc, result)
            )
            assert _SID in runtime._unconfirmed_teardowns
        finally:
            await _stop_reader(task)

    @pytest.mark.asyncio
    async def test_success_true_confirms_the_teardown(self, tmp_path):
        runtime, reader, proc = _kas_runtime(tmp_path)
        task = await _start_reader(runtime)
        try:
            await asyncio.gather(
                runtime.terminate_session(_SID),
                _answer_when_sent(reader, proc, {"success": True}),
            )
            assert _SID not in runtime._unconfirmed_teardowns
        finally:
            await _stop_reader(task)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("result", "expected"),
        [({"success": True}, True), ({"success": False}, False), ({}, False)],
    )
    async def test_the_released_record_delete_needs_success_true(self, tmp_path, result, expected):
        runtime, reader, proc = _kas_runtime(tmp_path)
        task = await _start_reader(runtime)
        try:
            deleted, _ = await asyncio.gather(
                runtime.delete_session_record(_SID),
                _answer_when_sent(reader, proc, result),
            )
            assert deleted is expected
        finally:
            await _stop_reader(task)


class TestALateAnswer:
    @pytest.fixture(autouse=True)
    def _the_wait_ends_at_once(self, _floor_monkeypatch):
        # Literal 0, the timeout path: an answer fed after the call returns is late.
        patch = _floor_monkeypatch.setattr
        patch(runtime_facade, "_TERMINATE_TIMEOUT", 0)  # flake-ok: late by construction

    @pytest.mark.asyncio
    async def test_a_late_success_false_keeps_the_teardown_unconfirmed(self, tmp_path, caplog):
        runtime, reader, proc = _kas_runtime(tmp_path)
        task = await _start_reader(runtime)
        try:
            with caplog.at_level("INFO", logger="kiro_crew.acp.runtime"):
                await runtime.terminate_session(_SID)
                assert _SID in runtime._unconfirmed_teardowns
                await _answer_when_sent(reader, proc, {"success": False})
                await async_wait_until(
                    lambda: "answered late without confirming" in caplog.text,
                    describe=lambda: caplog.text,
                )
            assert _SID in runtime._unconfirmed_teardowns
        finally:
            await _stop_reader(task)
