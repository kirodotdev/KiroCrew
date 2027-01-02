"""The bench's wait for the gateway's saved memory index (test/perf/tool_concurrency/index_wait.py)."""

from __future__ import annotations

import importlib.util
import os
import sqlite3
import time

import pytest
from source_corpus import repo_root


def _index_wait():
    path = repo_root() / "test" / "perf" / "tool_concurrency" / "index_wait.py"
    spec = importlib.util.spec_from_file_location("tool_concurrency_index_wait", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_bench_goes_on_once_the_gateway_saved_its_index(tmp_path) -> None:
    index_dir = tmp_path / "memory.db.index"
    (index_dir / "gen-1").mkdir(parents=True)
    (index_dir / "gen-1" / "vectors.usearch").write_bytes(b"")
    (index_dir / "current").write_text("gen-1\n", encoding="utf-8")

    _index_wait().await_index_saved(index_dir, 1.0)


def _chat(sessions, key: str, text: str, age_s: float) -> None:
    path = sessions / f"{key}.jsonl"
    path.write_text(text, encoding="utf-8")
    stamp = time.time_ns() - int(age_s * 1e9)
    os.utime(path, ns=(stamp, stamp))


def _index(sessions, rows) -> None:
    (sessions / ".index").mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(sessions / ".index" / "session_index.db")
    conn.execute("CREATE TABLE session_entry(session_key TEXT, mtime_ns INTEGER, size INTEGER)")
    conn.executemany("INSERT INTO session_entry VALUES (?, ?, ?)", rows)
    conn.commit()
    conn.close()


def _row(sessions, key: str) -> tuple[str, int, int]:
    stat = (sessions / f"{key}.jsonl").stat()
    return (key, stat.st_mtime_ns, stat.st_size)


class _Clock:
    """A stand-in for the wait's ``time``: ``monotonic`` moves only when ``sleep`` is called."""

    def __init__(self, *, sleep_allowed: bool) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []
        self.sleep_allowed = sleep_allowed

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        if not self.sleep_allowed:
            raise AssertionError("the wait polled again although every chat was indexed")
        self.sleeps.append(seconds)
        self.now += seconds


def test_the_history_wait_asks_for_every_chat_the_index_lacks(tmp_path) -> None:
    wait = _index_wait()
    wait.time = clock = _Clock(sleep_allowed=True)
    _chat(tmp_path, "indexed", "{}\n", 600)
    _chat(tmp_path, "grew", "{}\n", 600)
    _chat(tmp_path, "never", "{}\n", 600)
    _chat(tmp_path, "just-written", "{}\n", 5)
    grew = _row(tmp_path, "grew")
    _index(tmp_path, [_row(tmp_path, "indexed"), (grew[0], grew[1], grew[2] - 1)])

    # A row for an older size is not current; a chat written just now is asked for too,
    # as the bench's store is seeded just before the search is timed.
    assert wait.unindexed_chats(tmp_path) == ["grew", "just-written", "never"]
    with pytest.raises(TimeoutError, match="still lacked 3 chats"):
        wait.await_history_indexed(tmp_path, 0.5)
    assert clock.sleeps == [1.0]  # one poll, one pause, then the limit


def test_the_history_wait_goes_on_once_every_chat_is_indexed(tmp_path) -> None:
    wait = _index_wait()
    _chat(tmp_path, "a", "{}\n", 600)
    _chat(tmp_path, "b", "{}\n", 5)
    assert wait.unindexed_chats(tmp_path) == ["a", "b"]  # no index file yet
    _index(tmp_path, [_row(tmp_path, "a"), _row(tmp_path, "b")])

    # The clock stands still and a pause fails the test, so a return proves the
    # first poll found every row current.
    wait.time = _Clock(sleep_allowed=False)
    assert wait.await_history_indexed(tmp_path, 1.0) == 0.0


@pytest.mark.parametrize("state", ["no-index", "building"])
def test_an_index_the_gateway_never_saves_fails_the_bench(tmp_path, state) -> None:
    index_dir = tmp_path / "memory.db.index"
    if state == "building":
        (index_dir / "gen-1").mkdir(parents=True)
        (index_dir / "current").write_text("gen-1\n", encoding="utf-8")

    with pytest.raises(TimeoutError, match="saved no memory index"):
        _index_wait().await_index_saved(index_dir, 0.6)
