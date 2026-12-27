"""Session segment boundaries, stale handles and failed rollovers."""

import json
from pathlib import Path

import crew_log_core_helpers
import pytest
from crew_log_core_helpers import SESSION, _crew, _raises, _session
from crew_log_type_helpers import minimal_data

from kiro_crew import crew_log as lg
from kiro_crew.crew_log import CrewLog, store
from kiro_crew.crew_log.errors import IndeterminateAppend
from kiro_crew.crew_log.schema import KIND_MEMBER
from kiro_crew.crew_log.store_tail_repair import _close_interrupted_tail

_isolated_home = crew_log_core_helpers._isolated_home
_TURN = {"type": "turn/started", "data": {"turn": 1, "actor": "user", "depth": 0}}


def _append(handle, **fields):
    return handle.append(**_TURN, src="gateway", **fields)


def _paths():
    return lg.segment_paths(lg.KIND_SESSION, SESSION)


def _lines(path):
    return [json.loads(raw) for raw in path.read_bytes().splitlines()]


def _full(monkeypatch):
    handle = _session()
    _append(handle)
    monkeypatch.setattr(store, "SEGMENT_ROLL_BYTES", 1)
    return handle


def test_segments_repeat_header_and_continue_seqs(monkeypatch):
    handle = _full(monkeypatch)
    _append(handle)
    _append(handle)
    paths = _paths()
    assert [path.name for path in paths] == ["log.jsonl", "log.2.jsonl", "log.3.jsonl"]
    for seq, path in enumerate(paths, 1):
        header, entry = _lines(path)
        assert header == _lines(paths[0])[0] and entry["seq"] == seq


def test_below_threshold_stays_one_file(monkeypatch):
    handle = _session()
    _append(handle)
    monkeypatch.setattr(store, "SEGMENT_ROLL_BYTES", handle.path.stat().st_size + 1)
    _append(handle)
    assert _paths() == [handle.path]
    _append(handle)
    assert len(_paths()) == 2


def test_roll_only_at_a_turn_boundary(monkeypatch):
    handle = _full(monkeypatch)
    first = handle.path
    model = {"type": "model/selected", "data": minimal_data(lg.KIND_SESSION, "model/selected")}
    handle.append(**model, src="gateway")
    handle.append_many([model], src="gateway")
    opened = {"type": "session/opened", "data": minimal_data(lg.KIND_SESSION, "session/opened")}
    handle.append(**opened, src="gateway")
    assert _paths() == [first]
    assert _close_interrupted_tail(lg.KIND_SESSION, SESSION, first) == 1
    _append(handle)
    assert _paths() == [first, first.with_name("log.6.jsonl")]

    closed = _session("s-closed")
    closed.append("session/closed", {"reason": "destroyed"}, src="gateway")
    closed.append(**model, src="gateway")
    assert lg.segment_paths(lg.KIND_SESSION, "s-closed") == [closed.path]
    assert store.closed_for_good(closed.path.parent)


@pytest.mark.parametrize("outcome", ["subagent/completed", "subagent/failed"])
def test_roll_waits_for_child_outcome(monkeypatch, outcome):
    handle = _full(monkeypatch)
    first = handle.path
    handle.append("subagent/spawned", {"agent_id": "child", "task": outcome}, src="gateway")
    handle.append(outcome, {"agent_id": "other"}, src="gateway")
    _append(handle)
    assert _paths() == [first]
    handle.append(outcome, {"agent_id": "child"}, src="gateway")
    _append(handle)
    assert _paths() == [first, first.with_name("log.6.jsonl")]


def test_roll_scan_resumes_while_a_child_is_outstanding(monkeypatch):
    handle = _full(monkeypatch)
    handle.append("subagent/spawned", {"agent_id": "child", "task": "t"}, src="gateway")
    starts = []
    real = store._iter_entries_located

    def spy(path, *args, start=0, **kwargs):
        starts.append(start)
        return real(path, *args, start=start, **kwargs)

    monkeypatch.setattr(store, "_iter_entries_located", spy)
    for _ in range(3):
        _append(handle)
    assert starts[0] == 0 and 0 not in starts[1:] and starts == sorted(starts)


def test_only_session_units_roll(monkeypatch):
    session = _full(monkeypatch)
    crew = _crew()
    member = CrewLog.create(KIND_MEMBER, "qa")
    for _ in range(2):
        _append(session)
        crew.append("crew/finding", {}, src="crew:qa")
        member.append("member/joined", {}, src="gateway")
    assert len(_paths()) > 1
    for kind in (lg.KIND_CREW, KIND_MEMBER):
        assert lg.segment_first_seqs(kind, "qa") == [1]


def test_stale_handle_appends_to_newest(monkeypatch):
    handle = _full(monkeypatch)
    stale = CrewLog.open(lg.KIND_SESSION, SESSION)
    _append(handle)
    newest = handle.path
    monkeypatch.setattr(store, "SEGMENT_ROLL_BYTES", 8 << 20)
    assert _append(stale).seq == 3
    assert [e["seq"] for e in _lines(newest)[1:]] == [2, 3]


def test_group_rolls_whole(monkeypatch):
    handle = _full(monkeypatch)
    handle.append_many([_TURN] * 3, src="gateway")
    older, newest = _paths()
    assert [e["seq"] for e in _lines(older)[1:]] == [1]
    assert [e["seq"] for e in _lines(newest)[1:]] == [2, 3, 4]


def test_thread_anchor_in_an_earlier_segment(monkeypatch):
    handle = _full(monkeypatch)
    _append(handle)
    assert handle.path.name == "log.2.jsonl"
    assert _append(handle, thread=1).thread == 1


def _fail_sync(path):
    raise OSError("directory sync failed")


def _leave_failed_roll(handle, target, monkeypatch):
    unlink = Path.unlink

    def fail_unlink(path, *args, **kwargs):
        if path == target:
            raise OSError("unlink failed")
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", fail_unlink)
        patch.setattr(store, "fsync_dir", _fail_sync)
        with pytest.raises(IndeterminateAppend, match="unlink failed"):
            _append(handle)
    assert target.exists()


def test_repair_settles_residue_and_closes_on_newest(monkeypatch):
    handle = _full(monkeypatch)
    stale = handle.path
    _append(handle)
    newest = handle.path
    target = newest.with_name("log.3.jsonl")
    _leave_failed_roll(handle, target, monkeypatch)
    assert _close_interrupted_tail(lg.KIND_SESSION, SESSION, stale) == 1
    assert not target.exists()
    assert [(e["seq"], e["type"]) for e in _lines(newest)[1:]] == [
        (2, "turn/started"),
        (3, "turn/completed"),
    ]


def test_reads_skip_a_segment_whose_rollback_is_pending(monkeypatch):
    handle = _full(monkeypatch)
    target = handle.path.with_name("log.2.jsonl")
    _leave_failed_roll(handle, target, monkeypatch)
    assert [e.seq for e in handle.iter_from(1)] == [1]
    assert handle.get(2) is None
    assert lg.CrewLog.open(lg.KIND_SESSION, SESSION).last_seq == 1
    assert [e.seq for e, _ in handle.tail_records(5)] == [1]


def test_directory_sync_failure_removes_segment_before_retry(monkeypatch):
    handle = _full(monkeypatch)
    calls = iter([True, False])

    def fail_once(path):
        if next(calls):
            _fail_sync(path)

    with monkeypatch.context() as patch:
        patch.setattr(store, "fsync_dir", fail_once)
        with pytest.raises(OSError, match="directory sync failed"):
            _append(handle)
    assert _paths() == [handle.path]
    _append(handle)
    assert [e.seq for e in handle.iter_from(1)] == [1, 2]


def test_failed_removal_retries_without_duplicates(monkeypatch):
    handle = _full(monkeypatch)
    _leave_failed_roll(handle, handle.path.with_name("log.2.jsonl"), monkeypatch)
    _append(handle)
    assert [e.seq for e in handle.iter_from(1)] == [1, 2]


def test_stat_error_aborts_append(monkeypatch):
    handle = _full(monkeypatch)
    stale = CrewLog.open(lg.KIND_SESSION, SESSION)
    _append(handle)
    newest = handle.path
    monkeypatch.setattr(store, "SEGMENT_ROLL_BYTES", 8 << 20)
    stat = Path.stat

    def fail_stat(path, *args, **kwargs):
        if path == newest:
            raise OSError("cannot stat newest segment")
        return stat(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "stat", fail_stat)
        with pytest.raises(OSError, match="cannot stat newest segment"):
            _append(stale)
    assert [e.seq for e in handle.iter_from(1)] == [1, 2]


def test_empty_newest_file_skipped_by_append_and_read(monkeypatch):
    handle = _full(monkeypatch)
    _append(handle)
    newest = handle.path
    empty = newest.with_name("log.3.jsonl")
    empty.touch()
    _append(handle)
    assert [e.seq for e in handle.iter_from(1)] == [1, 2, 3]
    assert empty.read_bytes() == b""
    assert [e["seq"] for e in _lines(newest)[1:]] == [2, 3]
    _append(handle)
    assert handle.path.name == "log.4.jsonl"
    assert _append(handle, thread=3).thread == 3


def test_close_behind_an_empty_highest_segment_is_read(monkeypatch):
    handle = _full(monkeypatch)
    handle.path.with_name("log.3.jsonl").touch()
    handle.append("session/closed", {"reason": "destroyed"}, src="gateway")
    assert store.closed_for_good(handle.path.parent)
    assert store._expired_unit_id(handle.path.parent, 2**62) == SESSION


def test_roll_refuses_foreign_segment(monkeypatch):
    handle = _full(monkeypatch)
    _append(handle)
    path = handle.path
    header, entries = path.read_bytes().split(b"\n", 1)
    path.write_bytes(json.dumps({**json.loads(header), "id": "other"}).encode() + b"\n" + entries)
    before = {p: p.read_bytes() for p in _paths()}
    with _raises(lg.CODE_BAD_SEGMENT):
        _append(handle)
    assert {p: p.read_bytes() for p in _paths()} == before


def test_roll_refuses_an_overlong_header(monkeypatch):
    handle = _full(monkeypatch)
    _append(handle)
    path = handle.path
    header, entries = path.read_bytes().split(b"\n", 1)
    path.write_bytes(header + b" " * (1 << 20) + b"\n" + entries)
    with _raises(lg.CODE_BAD_SEGMENT):
        _append(handle)
    assert _paths()[-1] == path


def test_durable_segments_drop_vanished_paths(monkeypatch):
    handle = _full(monkeypatch)
    _append(handle)
    listed = _paths()
    older, newest = listed
    monkeypatch.setattr(store, "segment_paths", lambda *args: listed.copy())
    newest.unlink()
    assert [e.seq for e in handle.iter_from(1)] == [1]
    older.unlink()
    assert list(handle.iter_from(1)) == []


def test_stale_handle_tail_records_follow_roll(monkeypatch):
    handle = _full(monkeypatch)
    stale = CrewLog.open(lg.KIND_SESSION, SESSION)
    _append(handle)
    ((entry, _offset),) = stale.tail_records(1)
    assert entry.seq == 2


def test_append_refuses_a_numbered_segment_with_no_readable_entry(monkeypatch):
    handle = _full(monkeypatch)
    _append(handle)
    path = handle.path
    header = path.read_bytes().split(b"\n", 1)[0]
    path.write_bytes(header + b"\n{not json}\n")
    with _raises(lg.CODE_BAD_SEGMENT):
        _append(handle)
    with _raises(lg.CODE_BAD_SEGMENT):
        handle.append_many([_TURN], src="gateway")


def test_append_refuses_a_foreign_numbered_segment_even_without_a_roll(monkeypatch):
    handle = _full(monkeypatch)
    _append(handle)
    path = handle.path
    header, entries = path.read_bytes().split(b"\n", 1)
    path.write_bytes(json.dumps({**json.loads(header), "id": "other"}).encode() + b"\n" + entries)
    monkeypatch.setattr(store, "SEGMENT_ROLL_BYTES", 1 << 30)
    with _raises(lg.CODE_BAD_SEGMENT):
        handle.append("session/closed", {"reason": "destroyed"}, src="gateway")


def test_a_foreign_newest_segment_cannot_authorize_a_removal(monkeypatch):
    handle = _full(monkeypatch)
    _append(handle)
    handle.append("session/closed", {"reason": "destroyed"}, src="gateway")
    directory = handle.path.parent
    assert store._expired_unit_id(directory, 2**62) == SESSION
    header, entries = handle.path.read_bytes().split(b"\n", 1)
    foreign = json.dumps({**json.loads(header), "id": "other"}).encode()
    handle.path.write_bytes(foreign + b"\n" + entries)
    assert store._expired_unit_id(directory, 2**62) is None
    stale = json.dumps({**json.loads(header), "stale": 1}).encode()
    handle.path.write_bytes(stale + b"\n" + entries)
    assert store._expired_unit_id(directory, 2**62) is None


def test_repair_fails_when_the_pending_rollback_cannot_settle(monkeypatch):
    handle = _full(monkeypatch)
    with monkeypatch.context() as patch:
        patch.setattr(store, "fsync_dir", _fail_sync)
        with pytest.raises(IndeterminateAppend):
            _append(handle)
    assert not handle.path.with_name("log.2.jsonl").exists()
    monkeypatch.setattr(store, "fsync_dir", _fail_sync)
    with pytest.raises((IndeterminateAppend, OSError)):
        _close_interrupted_tail(lg.KIND_SESSION, SESSION, handle.path)


def test_repair_refuses_a_foreign_numbered_segment(monkeypatch):
    handle = _full(monkeypatch)
    _append(handle)
    path = handle.path
    header, entries = path.read_bytes().split(b"\n", 1)
    path.write_bytes(json.dumps({**json.loads(header), "id": "other"}).encode() + b"\n" + entries)
    before = path.read_bytes()
    with _raises(lg.CODE_BAD_SEGMENT):
        _close_interrupted_tail(lg.KIND_SESSION, SESSION, path)
    assert path.read_bytes() == before
