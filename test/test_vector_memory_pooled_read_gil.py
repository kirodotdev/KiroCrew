"""A pooled read never touches the shared connection outside ``_db_lock``.

``_read_pooled`` asks the shared connection whether a transaction is open before
it picks a connection. Since SQLite 3.54, ``in_transaction`` takes that
connection's mutex, and CPython reads it with the GIL held. A statement on the
shared connection that calls a Python function (the V1 dedup's ``memory_lower``
for a non-ASCII episode) holds the mutex while it waits for the GIL, so an
unlocked ``in_transaction`` read beside it stops the whole process.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

import kiro_crew
from kiro_crew.testing.wait import default_timeout
from kiro_crew.vector_memory import VectorMemoryStore

pytestmark = pytest.mark.xdist_group(name="vector_memory_pooled_read_gil")


class _WatchedConnection:
    """The store's connection, counting ``in_transaction`` reads made without the lock."""

    def __init__(self, store: VectorMemoryStore) -> None:
        self._conn = store._db
        self._lock = store._db_lock
        self.unlocked_reads = 0

    def __getattr__(self, name: str):
        return getattr(self._conn, name)

    @property
    def in_transaction(self) -> bool:
        if not self._lock.held_by_current_thread():
            self.unlocked_reads += 1
        return self._conn.in_transaction


def test_a_pooled_read_asks_for_the_transaction_only_under_the_lock(tmp_path: Path, opened) -> None:
    store = opened(VectorMemoryStore(db_path=tmp_path / "mem.db"))
    store.init()
    store.set_semantic("pref.editor", "vim", 0.9, "user_explicit")
    assert store._readers.enabled
    watched = _WatchedConnection(store)
    real, store._db = store._db, watched  # type: ignore[assignment]
    try:
        assert store._read_meta("embedding_space") is None
        assert [row["key"] for row in store.get_all_semantic()] == ["pref.editor"]
    finally:
        store._db = real
    assert watched.unlocked_reads == 0


# Thread A runs the V1 dedup for a non-ASCII episode, whose ``memory_lower`` call is
# parked inside the SELECT on the shared connection; the main thread then makes the
# read the embedding backfill makes. A deadlock leaves the child hung, so the parent's
# deadline is the only bound on it.
_CHILD = r"""
import sys
import threading
from pathlib import Path

from kiro_crew.vector_memory import VectorMemoryStore
from kiro_crew.vector_memory_runtime import episodic_write

wait = float(sys.argv[2])
store = VectorMemoryStore(db_path=Path(sys.argv[1]))
store.init()
store.write_episodic_outcome("Развернули API на стенде, smoke-тесты прошли успешно.")
entered = threading.Event()
read_done = threading.Event()
gave_up = threading.Event()
lower = episodic_write._lower_text


def parked_lower(value):
    entered.set()
    if not read_done.wait(wait):
        gave_up.set()
    return lower(value)


episodic_write._lower_text = parked_lower
probe = threading.Thread(
    target=store.duplicate_episode_id, args=("Новый текст, которого нет в памяти.",)
)
probe.start()
assert entered.wait(wait), "the dedup never called memory_lower"
store._read_meta("embedding_space")
read_done.set()
probe.join(wait)
assert not probe.is_alive(), "the dedup did not finish"
assert not gave_up.is_set(), "the read finished only after the dedup let go of the lock"
store.close()
print("read finished beside memory_lower")
"""


def test_a_read_beside_a_non_ascii_dedup_does_not_deadlock(tmp_path: Path) -> None:
    # The child imports the same kiro_crew this test imported, whatever the cwd.
    package_root = str(Path(kiro_crew.__file__).resolve().parent.parent)
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(filter(None, (package_root, env.get("PYTHONPATH"))))
    try:
        done = subprocess.run(
            [sys.executable, "-c", _CHILD, str(tmp_path / "mem.db"), str(default_timeout() / 2)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=tmp_path,
            env=env,
            timeout=default_timeout(),
        )
    except subprocess.TimeoutExpired:
        pytest.fail(
            f"a pooled read beside the non-ASCII dedup's memory_lower call hung for "
            f"{default_timeout():.0f}s: the read took the shared connection's mutex with the "
            f"GIL held"
        )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "read finished beside memory_lower"
