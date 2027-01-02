"""Measure the traced peak of one streamed export of a large memory database.

Run as a script, in a fresh interpreter, by
``test_portability_memory_round_trip.py``: tracemalloc counts every allocation in
the process, and a long-lived test worker's own state (such as CPython's table of
interned strings, which a few inserts can regrow by tens of MiB) would be counted
as the stream's. A fresh interpreter starts from the same state on every run.

``KIROCREW_HOME`` names the prepared data home. Arguments: the spool directory the
backup's temp file goes to, and the archive path. Prints one JSON object.
"""

from __future__ import annotations

import contextlib
import json
import random
import sqlite3
import sys
import tempfile
import tracemalloc
from pathlib import Path

#: Big enough that one whole-database buffer dwarfs the copy buffer, small enough
#: to build in well under a second. Random blobs, so deflate cannot shrink the
#: member and hide a whole-member write behind compression.
BIG_DB_BYTES = 6 * 1024 * 1024


def grow_memory_db(mc: Path) -> int:
    rng = random.Random(23234)
    with contextlib.closing(sqlite3.connect(str(mc / "memory.db"))) as db:
        db.execute("CREATE TABLE bulk (payload BLOB)")
        db.executemany(
            "INSERT INTO bulk VALUES (?)",
            ((rng.randbytes(4096),) for _ in range(BIG_DB_BYTES // 4096)),
        )
        db.commit()
    return (mc / "memory.db").stat().st_size


def main(spool: str, out_path: str) -> None:
    import os

    from kiro_crew import portability, portability_export

    # A small copy chunk, so the sink-write bound is about the chunk and not the
    # database.
    portability_export._SQLITE_COPY_CHUNK_BYTES = 64 * 1024
    tempfile.tempdir = spool
    writes: list[int] = []
    with open(out_path, "wb") as out:

        def sink(chunk: bytes) -> None:
            writes.append(len(chunk))
            out.write(chunk)

        # The same export once, untraced, while the database is still small: the
        # first run of any code grows memory the process keeps (a lazy import, or
        # under coverage its table of code objects), and that memory is not the
        # stream's. Run on the small database, nothing it keeps can stand in for
        # the large one.
        portability.stream_export_zip(sink, portability.plan_export())
        out.seek(0)
        out.truncate()
        writes.clear()
        db_size = grow_memory_db(Path(os.environ["KIROCREW_HOME"]))
        plan = portability.plan_export()

        tracemalloc.start()
        try:
            manifest = portability.stream_export_zip(sink, plan)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
    print(
        json.dumps(
            {
                "peak": peak,
                "db_size": db_size,
                "writes": writes,
                "member_size": manifest["contents"]["memory.db"],
            }
        )
    )


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
