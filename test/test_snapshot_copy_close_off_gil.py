"""The snapshot's consistent copy leaves nothing for its last close to write.

A destination the tree walk placed is a byte copy of a WAL-mode store, so the backup
lands in the copy's own ``-wal``, and the close that ends the copy would write that log
back into the file. pysqlite3, the driver ``kiro_crew._sqlite_compat`` prefers on Linux
x86_64, holds the GIL across ``sqlite3_close_v2``, so every gateway thread stops for as
long as that write takes: 3.6 s for one copy on a busy gateway. The copy checkpoints in
a statement first, which SQLite runs with the GIL released, so the close has nothing
left to write.
"""

from __future__ import annotations

import random
import shutil
from contextlib import closing
from pathlib import Path

import pytest

from kiro_crew import snapshot as snap

# One row's payload, drawn once from a fixed seed so a red replays.
_ROW = random.Random(61247).randbytes(2000)


def _wal_size(db: Path) -> int:
    wal = Path(f"{db}-wal")
    return wal.stat().st_size if wal.exists() else 0


def test_the_copy_leaves_no_wal_for_its_close_to_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    driver = snap.sqlite3
    src = tmp_path / "store.db"
    dst = tmp_path / "staged.db"
    # A live store: WAL mode, rows, and its own connection still open during the copy.
    live = driver.connect(str(src))
    try:
        live.execute("PRAGMA journal_mode=WAL")
        live.execute("CREATE TABLE t (b BLOB)")
        live.executemany("INSERT INTO t (b) VALUES (?)", [(_ROW,)] * 400)
        live.commit()
        live.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        # The tree walk's byte copy, which carries the store's WAL mode across.
        shutil.copyfile(src, dst)
        live.executemany("INSERT INTO t (b) VALUES (?)", [(_ROW,)] * 400)
        live.commit()

        wal_at_close: list[int] = []

        class _Recording(driver.Connection):
            def close(self) -> None:
                wal_at_close.append(_wal_size(dst))
                super().close()

        class _Driver:
            def __getattr__(self, item: str) -> object:
                return getattr(driver, item)

            @staticmethod
            def connect(target: object, *args: object, **kwargs: object) -> object:
                if str(target) == str(dst):
                    kwargs["factory"] = _Recording
                return driver.connect(target, *args, **kwargs)

        monkeypatch.setattr(snap, "sqlite3", _Driver())
        assert (
            snap._copy_database_consistently(src, dst, root=tmp_path, rel_parts=("store.db",))
            == snap.DB_COPIED
        )
    finally:
        live.close()

    assert wal_at_close, "the copy never closed its destination; nothing was proven"
    assert wal_at_close[0] == 0, (
        f"the destination's close still had {wal_at_close[0]} bytes of WAL to write "
        "back, which pysqlite3 does while holding the GIL"
    )
    with closing(driver.connect(str(dst))) as copy:
        assert copy.execute("SELECT count(*) FROM t").fetchone()[0] == 800
