"""The bench's wait for the gateway's first save of its memory index.

Its own module, with no driver or stand-in imports, so a test can load it alone.
"""

from __future__ import annotations

import time
from pathlib import Path

#: How long the bench waits for the gateway's first save of its memory index. The
#: bench store's first build takes about 20 s; a wait past this fails the row.
INDEX_SAVE_WAIT_S = 300.0


def await_index_saved(index_dir: Path, limit: float = INDEX_SAVE_WAIT_S) -> None:
    """Wait until the generation ``current`` names under *index_dir* has its vectors
    saved: the recall children open that save, and until it is there they wait for it
    and the gateway answers their recalls. Raises :class:`TimeoutError` after *limit*."""
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        try:
            name = (index_dir / "current").read_text(encoding="utf-8").strip()
        except OSError:
            name = ""
        if name and (index_dir / name / "vectors.usearch").is_file():
            return
        time.sleep(0.5)  # flake-ok: polling a file the gateway writes, bounded
    raise TimeoutError(f"the gateway saved no memory index in {index_dir} after {limit:.0f} s")
