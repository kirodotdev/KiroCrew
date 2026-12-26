"""A locked metadata merge that changes nothing leaves the transcript file alone.

Opening a Bot chat and admitting a turn both merge fields into line 0 that are
usually there already. A rewrite copies the whole transcript under the session
lock, which on a long Bot transcript takes seconds while every other writer of
the session waits. A merge whose result equals the line on disk writes nothing
and still reports the update as done; a real change, a durable write and a
value JSON tells apart from the stored one rewrite.
"""

from __future__ import annotations

import json
import os
import threading

import pytest

from kiro_crew.history import ConversationLog

KEY = "dashboard:noop-metadata"


@pytest.fixture
def log(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    from kiro_crew.config import loader

    loader._invalidate_config_cache()
    return ConversationLog(base_dir=tmp_path / "sessions")


def _transcript(log: ConversationLog, meta: dict, rows: int = 3):
    path = log._path(KEY)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = b"".join(
        json.dumps({"role": "user", "content": f"row {i}"}).encode() + b"\n" for i in range(rows)
    )
    path.write_bytes(json.dumps({"_type": "metadata", **meta}).encode() + b"\n" + body)
    # A past mtime, so a rewrite that restores it is still told apart by inode.
    os.utime(path, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
    return path


def _identity(path):
    st = path.stat()
    return st.st_ino, st.st_mtime_ns, path.read_bytes()


def test_a_merge_that_changes_nothing_writes_nothing(log):
    path = _transcript(log, {"memory_mode": "persistent", "memory_store": "default"})
    before = _identity(path)
    listing = sorted(os.listdir(path.parent))
    committed: list[bool] = []

    assert log.update_metadata_if(
        KEY,
        {"memory_mode": "persistent", "memory_store": "default"},
        lambda meta: True,
        require_write=True,
        after_commit_under_lock=lambda: committed.append(True),
    )

    assert _identity(path) == before
    # Taking the session lock creates its lock file; anything else is a temp copy.
    after = [name for name in sorted(os.listdir(path.parent)) if not name.endswith(".lock")]
    assert after == listing
    # The line on disk carries the fields, so the commit witness still runs.
    assert committed == [True]


def test_a_real_change_still_rewrites_the_line(log):
    path = _transcript(log, {"memory_mode": "persistent"})
    inode, _, data = _identity(path)

    assert log.update_metadata_if(KEY, {"title": "new"}, lambda meta: True, require_write=True)

    assert path.stat().st_ino != inode
    head, rows = path.read_bytes().split(b"\n", 1)
    assert json.loads(head)["title"] == "new"
    assert rows == data.split(b"\n", 1)[1]


def test_a_value_json_tells_apart_still_rewrites(log):
    # 1 == True in Python, but the line would read back as 1, not true.
    path = _transcript(log, {"closed": 1})
    inode = path.stat().st_ino

    assert log.update_metadata_if(KEY, {"closed": True}, lambda meta: True)

    assert path.stat().st_ino != inode
    assert json.loads(path.read_bytes().split(b"\n", 1)[0])["closed"] is True


def test_a_durable_merge_still_rewrites_an_unchanged_line(log):
    path = _transcript(log, {"memory_mode": "persistent"})
    inode = path.stat().st_ino

    with log._locked(KEY):
        assert log._metadata_projection._update_metadata_locked(
            KEY, {"memory_mode": "persistent"}, durable=True
        )

    assert path.stat().st_ino != inode


def test_appends_racing_unchanged_merges_all_survive(log):
    path = _transcript(log, {"memory_mode": "persistent"}, rows=1)
    stop = threading.Event()
    errors: list[BaseException] = []

    def merge_forever():
        try:
            while not stop.is_set():
                log.update_metadata_if(KEY, {"memory_mode": "persistent"}, lambda meta: True)
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    merger = threading.Thread(target=merge_forever, daemon=True)
    merger.start()
    try:
        for i in range(50):
            log.append(KEY, "assistant", f"reply {i}")
    finally:
        stop.set()
        merger.join(timeout=30)
    assert not merger.is_alive()
    assert errors == []
    contents = [json.loads(line).get("content") for line in path.read_text().splitlines()[1:]]
    assert [c for c in contents if c.startswith("reply")] == [f"reply {i}" for i in range(50)]


def test_an_unchanged_merge_over_a_damaged_row_keeps_the_row_as_a_rewrite_does(log):
    # The streaming copy refuses a row that is not UTF-8, so the merge takes the
    # whole-file path, which carries that row through byte for byte.
    path = _transcript(log, {"memory_mode": "persistent"})
    with path.open("ab") as fh:
        fh.write(b'{"role": "user", "content": "\xff"}\n')
    rows_before = path.read_bytes().split(b"\n", 1)[1]

    assert log.update_metadata_if(KEY, {"memory_mode": "persistent"}, lambda meta: True)

    assert path.read_bytes().split(b"\n", 1)[1] == rows_before
