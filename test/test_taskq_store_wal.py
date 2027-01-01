"""A task store whose ``-wal`` and ``-shm`` another opener's close deleted while it held them.

Every commit after the deletion goes to a file no new connection reads, so a crash loses
it. The check (``taskq/store_wal.py``, run by the reaper sweep) checkpoints through a held
connection, then reopens every store in the process on that file on the files on disk.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew.taskq import model
from kiro_crew.taskq import store as store_mod
from kiro_crew.taskq.store import TaskStore
from kiro_crew.testing.wait import default_timeout

pytestmark = pytest.mark.skipif(
    os.name == "nt", reason="Windows cannot delete a file a process holds open"
)

_READ_IDS = (
    "import sqlite3, sys\n"
    "conn = sqlite3.connect(sys.argv[1])\n"
    "print(' '.join(row[0] for row in conn.execute('SELECT id FROM tasks')))\n"
    "conn.close()\n"
)


def _ids_the_next_start_reads(db: Path) -> set[str]:
    """The rows a connection from another process reads, as the next gateway start does."""
    done = subprocess.run(
        [sys.executable, "-I", "-c", _READ_IDS, str(db)],
        capture_output=True,
        encoding="utf-8",
        check=True,
        timeout=default_timeout(),
    )
    return set(done.stdout.split())


def _rec(task_id: str) -> model.TaskRecord:
    return model.TaskRecord(id=task_id, kind=model.KIND_SUBAGENT, params={"task": task_id})


def test_every_store_on_a_file_whose_wal_was_deleted_reopens_and_keeps_its_commits(
    tmp_path: Path,
) -> None:
    db = tmp_path / "tasks" / "tasks.db"
    # The gateway's store and the Shared Crew admission store, both on the one file.
    stores = [TaskStore(db, network_fs=False).open() for _ in range(2)]
    try:
        stores[0].accept([_rec("before")])
        with stores[0]._lock:
            stores[0]._c().execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        os.unlink(f"{db}-wal")  # what another opener's last close did
        os.unlink(f"{db}-shm")
        stores[0].accept([_rec("split-0")])
        stores[1].accept([_rec("split-1")])
        assert _ids_the_next_start_reads(db) == {"before"}

        # Looked up here, so a build without the check fails on the rows below.
        check = getattr(store_mod, "reopen_where_wal_was_deleted", lambda: None)
        check()
        assert _ids_the_next_start_reads(db) == {"before", "split-0", "split-1"}
        stores[0].accept([_rec("after-0")])
        stores[1].accept([_rec("after-1")])
        assert _ids_the_next_start_reads(db) == {
            "before",
            "split-0",
            "split-1",
            "after-0",
            "after-1",
        }
        reopened = [store._conn for store in stores]
        check()  # both stores hold the files on disk now
        assert [store._conn for store in stores] == reopened
    finally:
        for store in stores:
            store.close()


_DOCTOR_OPEN_AND_CLOSE = (
    "import sys\n"
    "from pathlib import Path\n"
    "from kiro_crew.taskq.store import TaskStore\n"
    "store = TaskStore(Path(sys.argv[1]), network_fs=False, diagnostic=True)\n"
    "store.open()\n"
    "store.close()\n"
)


def test_another_process_close_keeps_the_wal_a_lockless_gateway_writes_through(
    tmp_path: Path,
) -> None:
    """``kirocrew doctor`` opens and closes the live file through this same class."""
    db = tmp_path / "tasks" / "tasks.db"
    store = TaskStore(db, network_fs=False).open()
    try:
        store.accept([_rec("before")])
        held = os.stat(f"{db}-wal").st_ino
        for name in (db, f"{db}-shm"):
            with open(name, "rb"):  # closing any descriptor drops this process's locks
                pass
        subprocess.run(
            [sys.executable, "-c", _DOCTOR_OPEN_AND_CLOSE, str(db)],
            check=True,
            cwd=tmp_path,
            timeout=default_timeout(),
        )
        assert os.path.exists(f"{db}-wal"), "the other process deleted the live -wal"
        assert os.stat(f"{db}-wal").st_ino == held
        store.accept([_rec("after")])
        assert _ids_the_next_start_reads(db) == {"before", "after"}
    finally:
        store.close()
