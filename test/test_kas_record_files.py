"""The sweep removes a released KAS record from disk only when that equals the engine's delete.

Each test sweeps two due records: one that meets every condition of
``kas_record_files`` and one that breaks exactly one. The first is removed from disk
with no engine call; the second is sent to the engine and its directory stays.

The last tests sweep records that share a bucket: its index is parsed once for all of
them, parsed again when it changes under the sweep, and answers each record for itself.
An index that cannot be read at a record's turn is not answered from an earlier parse,
a failed read is not remembered, and only the swept ids are kept as owners.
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
from kiro_crew.atomic_write import replace_with_retry

_FREE = "sess_11111111-2222-4333-8444-555555555555"
_OTHER = "sess_aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
_THIRD = "sess_cccccccc-dddd-4eee-8fff-000000000000"
_CHILD = "sess_99999999-2222-4333-8444-555555555555"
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


def _index_reads(monkeypatch, kiro: Path, refuse=lambda step: False) -> list[str]:
    """Record each read of the first bucket's index; ``refuse(step)`` fails an "open" or a "read".

    Install it once the records are made: ``_record`` reads the index too.
    """
    index = (kiro / "sessions").resolve() / _BUCKET / ".index" / "index.json"
    path_open = Path.open
    reads: list[str] = []

    def refuse_or_pass(step: str) -> None:
        if refuse(step):
            raise PermissionError(13, "Permission denied", str(index))

    def opened(path: Path, *args, **kwargs):
        if path != index:
            return path_open(path, *args, **kwargs)
        refuse_or_pass("open")
        handle = path_open(path, *args, **kwargs)
        read = handle.read

        def counted(*size):
            refuse_or_pass("read")
            reads.append(path.name)
            return read(*size)

        handle.read = counted
        return handle

    monkeypatch.setattr(Path, "open", opened)
    return reads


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


@pytest.mark.asyncio
async def test_one_sweep_parses_a_buckets_index_once(tmp_path, kiro, monkeypatch):
    """Three due records of one bucket cost one read of its index, not one each."""
    records = [_record(kiro, sid) for sid in (_FREE, _OTHER, _THIRD)]
    reads = _index_reads(monkeypatch, kiro)

    assert await _sweep(tmp_path, _FREE, _OTHER, _THIRD) == []

    assert [record.exists() for record in records] == [False, False, False]
    assert len(reads) == 1


@pytest.mark.asyncio
async def test_an_index_that_stops_being_readable_is_not_answered_from_memory(
    tmp_path, kiro, monkeypatch
):
    """Once the first record is removed the index cannot be opened. The second goes to
    the engine, though the file on disk is still the one that was parsed."""
    records = [_record(kiro, sid) for sid in (_FREE, _OTHER)]
    remove = kas_record_files.rmtree_force
    removed: list[str] = []

    def remove_and_note(target: Path, **kwargs) -> bool:
        removed.append(target.name)
        return remove(target, **kwargs)

    monkeypatch.setattr(kas_record_files, "rmtree_force", remove_and_note)
    _index_reads(monkeypatch, kiro, lambda step: step == "open" and bool(removed))

    sent = await _sweep(tmp_path, _FREE, _OTHER)

    assert len(removed) == 1
    assert sent == [record.name for record in records if record.exists()]


@pytest.mark.parametrize("step", ["open", "read"])
@pytest.mark.asyncio
async def test_an_index_read_that_fails_is_not_remembered(tmp_path, kiro, monkeypatch, step):
    """The record whose look at the index fails goes to the engine, and the next one is
    answered from a parse of its own."""
    records = [_record(kiro, sid) for sid in (_FREE, _OTHER)]
    failed: list[str] = []

    def fail_once(at: str) -> bool:
        if at != step or failed:
            return False
        failed.append(at)
        return True

    reads = _index_reads(monkeypatch, kiro, fail_once)

    sent = await _sweep(tmp_path, _FREE, _OTHER)

    assert failed == [step] and len(reads) == 1
    assert len(sent) == 1
    assert sent == [record.name for record in records if record.exists()]


@pytest.mark.asyncio
async def test_only_owners_among_the_swept_records_are_kept(tmp_path, kiro, monkeypatch):
    """An index names the owner of every subagent session its workspace had. A sweep
    keeps the ones that are among its own records."""
    _record(kiro, _FREE)
    other = _record(kiro, _OTHER)
    index = kiro / "sessions" / _BUCKET / ".index" / "index.json"
    data = json.loads(index.read_text())
    data["entries"] += [
        {"id": _CHILD, "ownerSessionId": _OTHER},
        {"id": "sess_child-of-a-session-that-is-not-due", "ownerSessionId": _THIRD},
    ]
    index.write_text(json.dumps(data))
    kept: list[frozenset[str] | None] = []
    of = kas_record_files._IndexOwners.of

    def noted(owners, bucket: Path) -> frozenset[str] | None:
        kept.append(of(owners, bucket))
        return kept[-1]

    monkeypatch.setattr(kas_record_files._IndexOwners, "of", noted)

    await _check_refused(tmp_path, kiro, other)

    assert kept == [{_OTHER}, {_OTHER}]


@pytest.mark.parametrize("change", ["renamed over", "rewritten in place"])
@pytest.mark.asyncio
async def test_an_index_that_changes_under_the_sweep_is_parsed_again(
    tmp_path, kiro, monkeypatch, change
):
    """A subagent session that starts while the sweep runs keeps its parent's record.

    Removing the first record gives the index a row that names the second as an owner,
    so the second goes to the engine, whichever of the two the sweep takes first.
    """
    _record(kiro, _FREE)
    _record(kiro, _OTHER)
    bucket = kiro / "sessions" / _BUCKET
    index = bucket / ".index" / "index.json"
    remove = kas_record_files.rmtree_force
    parents: list[str] = []

    def remove_then_add_a_child(target: Path, **kwargs) -> bool:
        removed = remove(target, **kwargs)
        if not parents:
            parents.append(_OTHER if target.name == _FREE else _FREE)
            data = json.loads(index.read_text())
            data["entries"].append({"id": _CHILD, "ownerSessionId": parents[0]})
            if change == "rewritten in place":
                index.write_text(json.dumps(data))
            else:
                fresh = index.with_name("index.json.tmp")
                fresh.write_text(json.dumps(data))
                replace_with_retry(fresh, index)
        return removed

    monkeypatch.setattr(kas_record_files, "rmtree_force", remove_then_add_a_child)

    assert await _sweep(tmp_path, _FREE, _OTHER) == parents

    assert len(parents) == 1
    assert [p.name for p in bucket.iterdir() if p.name.startswith("sess_")] == parents


@pytest.mark.asyncio
async def test_one_parse_answers_each_record_of_the_bucket_for_itself(tmp_path, kiro):
    """Of two records in one bucket, the one a row names as an owner goes to the engine
    and the other is removed. An ``ownerSessionId`` that is not a string names nobody."""
    _record(kiro, _FREE)
    other = _record(kiro, _OTHER)
    index = kiro / "sessions" / _BUCKET / ".index" / "index.json"
    data = json.loads(index.read_text())
    data["entries"] += [
        {"id": _CHILD, "_meta": {"kiro": {"serverSession": {"ownerSessionId": _OTHER}}}},
        {"id": _THIRD, "ownerSessionId": [_FREE]},
    ]
    index.write_text(json.dumps(data))
    await _check_refused(tmp_path, kiro, other)
