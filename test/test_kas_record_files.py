"""The sweep removes a released KAS record from disk only when that equals the engine's delete.

Each test sweeps two due records: one that meets every condition of
``kas_record_files`` and one that breaks exactly one. The first is removed from disk
with no engine call; the second is sent to the engine and its directory stays.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from conftest import requires_symlinks
from kiro_crew import kas_record_files, released_sessions
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.types import ACP_BACKEND_KAS, METHOD_KAS_SESSION_DELETE

_FREE = "sess_11111111-2222-4333-8444-555555555555"
_OTHER = "sess_aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
_BUCKET = "0123456789abcdef"
_BUCKET2 = "fedcba9876543210"


@pytest.fixture
def gone_pid() -> int:
    """The pid of a process that has exited: a child started and waited for here."""
    child = subprocess.Popen([sys.executable, "-c", ""])
    child.wait()
    return child.pid


@pytest.fixture
def kiro(tmp_path, monkeypatch):
    home = tmp_path / "kiro"
    (home / "sessions").mkdir(parents=True)
    monkeypatch.setattr(kas_record_files, "kiro_home", lambda: home)
    return home


def _record(kiro: Path, sid: str, bucket: str = _BUCKET, *, index: object = None) -> Path:
    b = kiro / "sessions" / bucket
    d = b / sid
    d.mkdir(parents=True)
    (d / "session.json").write_text(json.dumps({"id": sid}))
    (d / "messages.jsonl").write_text("{}\n")
    idx = b / ".index"
    idx.mkdir(exist_ok=True)
    path = idx / "index.json"
    current = json.loads(path.read_text()) if path.exists() else {"entries": []}
    current["entries"].append({"id": sid})
    path.write_text(json.dumps(current if index is None else index))
    return d


def _lease(kiro: Path, sid: str, **fields) -> Path:
    leases = kiro / "session-leases"
    leases.mkdir(exist_ok=True)
    path = leases / f"{sid}.lease"
    data = {"v": 1, "pid": os.getpid(), "hostId": socket.gethostname()} | fields
    path.write_text(json.dumps(data))
    return path


def _runtime(tmp_path) -> tuple[AcpRuntime, AsyncMock]:
    runtime = AcpRuntime(work_dir=tmp_path / "ws", sandbox_mode="off", acp_backend=ACP_BACKEND_KAS)
    runtime._process = object()  # type: ignore[assignment]
    send = AsyncMock(return_value={"success": True})
    runtime._send_and_await = send  # type: ignore[method-assign]
    return runtime, send


async def _sweep(tmp_path, *sids: str) -> list[str]:
    """Sweep *sids* due now; answer the ids the engine was sent."""
    for sid in sids:
        released_sessions.schedule(sid, backend=ACP_BACKEND_KAS, delay_secs=0)
    runtime, send = _runtime(tmp_path)

    class _Handle:
        _runtime = runtime

        async def destroy(self):
            return None

    manager = SimpleNamespace(get_bg_session=AsyncMock(return_value=_Handle()))
    await released_sessions.sweep(manager, ACP_BACKEND_KAS)
    return [
        c.args[1]["sessionId"]
        for c in send.await_args_list
        if c.args[0] == METHOD_KAS_SESSION_DELETE
    ]


def _entries() -> set[str]:
    d = released_sessions.released_sessions_dir()
    return {p.stem for p in d.glob("*.json")} if d.exists() else set()


@pytest.mark.asyncio
async def test_a_record_no_engine_holds_is_removed_without_the_engine(tmp_path, kiro):
    free = _record(kiro, _FREE)

    assert await _sweep(tmp_path, _FREE) == []

    assert not free.exists()
    assert (kiro / "sessions" / _BUCKET / ".index" / "index.json").exists()
    assert _entries() == set()


@pytest.mark.asyncio
async def test_a_record_no_bucket_holds_is_dropped_without_the_engine(tmp_path, kiro):
    _record(kiro, _FREE)

    assert await _sweep(tmp_path, _OTHER) == []

    assert _entries() == set()


async def _check_refused(tmp_path, kiro, other: Path | None) -> None:
    free = kiro / "sessions" / _BUCKET / _FREE
    assert await _sweep(tmp_path, _FREE, _OTHER) == [_OTHER]
    assert not free.exists()
    if other is not None:
        assert other.exists()
    assert _entries() == set()


@pytest.mark.asyncio
async def test_a_lease_held_by_a_live_process_sends_it_to_the_engine(tmp_path, kiro):
    _record(kiro, _FREE)
    other = _record(kiro, _OTHER, _BUCKET2)
    _lease(kiro, _OTHER)
    await _check_refused(tmp_path, kiro, other)


@pytest.mark.asyncio
async def test_a_lease_from_another_host_sends_it_to_the_engine(tmp_path, kiro, gone_pid):
    _record(kiro, _FREE)
    other = _record(kiro, _OTHER, _BUCKET2)
    _lease(kiro, _OTHER, hostId="another-host", pid=gone_pid)
    await _check_refused(tmp_path, kiro, other)


@pytest.mark.asyncio
async def test_a_lease_that_cannot_be_read_sends_it_to_the_engine(tmp_path, kiro):
    _record(kiro, _FREE)
    other = _record(kiro, _OTHER, _BUCKET2)
    _lease(kiro, _OTHER).write_text("{not json")
    await _check_refused(tmp_path, kiro, other)


@pytest.mark.asyncio
async def test_a_lease_whose_process_exited_does_not_hold_it(tmp_path, kiro, gone_pid):
    free = _record(kiro, _FREE)
    _lease(kiro, _FREE, pid=gone_pid)

    assert await _sweep(tmp_path, _FREE) == []

    assert not free.exists()
    assert (kiro / "session-leases" / f"{_FREE}.lease").exists()


@pytest.mark.asyncio
async def test_a_bucket_with_workflows_sends_it_to_the_engine(tmp_path, kiro):
    _record(kiro, _FREE)
    other = _record(kiro, _OTHER, _BUCKET2)
    (kiro / "sessions" / _BUCKET2 / "workflows").mkdir()
    await _check_refused(tmp_path, kiro, other)


@pytest.mark.asyncio
async def test_a_parent_of_a_subagent_session_goes_to_the_engine(tmp_path, kiro):
    _record(kiro, _FREE)
    other = _record(kiro, _OTHER, _BUCKET2)
    child = {
        "id": "sess_99999999-2222-4333-8444-555555555555",
        "_meta": {"kiro": {"serverSession": {"role": "subagent", "ownerSessionId": _OTHER}}},
    }
    index = kiro / "sessions" / _BUCKET2 / ".index" / "index.json"
    data = json.loads(index.read_text())
    data["entries"].append(child)
    index.write_text(json.dumps(data))
    await _check_refused(tmp_path, kiro, other)


@pytest.mark.asyncio
async def test_an_index_that_cannot_be_read_sends_it_to_the_engine(tmp_path, kiro):
    _record(kiro, _FREE)
    other = _record(kiro, _OTHER, _BUCKET2)
    (kiro / "sessions" / _BUCKET2 / ".index" / "index.json").write_text("[")
    await _check_refused(tmp_path, kiro, other)


@requires_symlinks
@pytest.mark.asyncio
async def test_a_record_behind_a_link_goes_to_the_engine_and_its_target_stays(tmp_path, kiro):
    _record(kiro, _FREE)
    outside = tmp_path / "outside" / _OTHER
    outside.mkdir(parents=True)
    (outside / "keep.txt").write_text("keep")
    bucket = kiro / "sessions" / _BUCKET2
    bucket.mkdir()
    (bucket / _OTHER).symlink_to(outside)
    await _check_refused(tmp_path, kiro, None)
    assert (outside / "keep.txt").exists()


@requires_symlinks
@pytest.mark.asyncio
async def test_a_bucket_behind_a_link_goes_to_the_engine_and_its_target_stays(tmp_path, kiro):
    _record(kiro, _FREE)
    outside = tmp_path / "outside-bucket"
    (outside / _OTHER).mkdir(parents=True)
    (outside / _OTHER / "keep.txt").write_text("keep")
    (kiro / "sessions" / _BUCKET2).symlink_to(outside)
    await _check_refused(tmp_path, kiro, None)
    assert (outside / _OTHER / "keep.txt").exists()


@pytest.mark.asyncio
async def test_a_bucket_that_cannot_be_searched_is_not_taken_for_absent(
    tmp_path, kiro, monkeypatch
):
    """Only "no such entry" proves a record is not there; a bucket that refuses the
    lookup leaves the record to the engine instead of dropping its entry."""
    _record(kiro, _FREE)
    other = _record(kiro, _OTHER, _BUCKET2)
    real_lstat = os.lstat
    refused = os.path.join(str((kiro / "sessions").resolve() / _BUCKET2), _OTHER)

    def lstat(path, *args, **kwargs):
        if os.fspath(path) == refused:
            raise PermissionError(13, "Permission denied", refused)
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(kas_record_files.os, "lstat", lstat)
    await _check_refused(tmp_path, kiro, other)


@pytest.mark.asyncio
async def test_an_id_that_is_not_a_kas_session_id_goes_to_the_engine(tmp_path, kiro):
    _record(kiro, _FREE)
    odd = "sess_not-a-uuid"
    other = _record(kiro, odd, _BUCKET2)
    free = kiro / "sessions" / _BUCKET / _FREE
    assert await _sweep(tmp_path, _FREE, odd) == [odd]
    assert not free.exists()
    assert other.exists()


@pytest.mark.asyncio
async def test_no_store_on_disk_sends_everything_to_the_engine(tmp_path, monkeypatch):
    monkeypatch.setattr(kas_record_files, "kiro_home", lambda: tmp_path / "no-kiro")
    assert await _sweep(tmp_path, _FREE) == [_FREE]
