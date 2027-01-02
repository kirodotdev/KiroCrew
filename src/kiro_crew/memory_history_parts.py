"""What each day gave to the recent-history window, kept while nothing it rests on moved.

The hardened reader of ``memory_files`` takes some thirty file system calls for each of up to
181 day files, and another thread can take the interpreter lock at every one.

A kept part is what the reader would give now, for all its answer rests on is equal:

* The file's ``lstat`` row, taken before the part was read, so a change during the read or
  after it shows. A write, rename, swap, link or permission change by any process or an editor
  moves the inode, the link count or the change time, which no call sets back. Two changes in
  one clock tick would not, so only a file that had settled is kept (:mod:`history_settled`).
* The folders above it: the root guard runs for each read, and the real path is compared.
* The sensitive-path policy: ``security.gate_state`` gives the sets its verdicts follow from.

Only a day that gave text is kept, so a refused file is refused and audited at every read.
Without a proof, and on the event loop, where the policy may not be resolved, every file is
read. A store holds the policy's state once, and at most :data:`_MAX_KEPT_BYTES` of parts with
their keys and rows: summaries and counts before texts, and newer days before older ones. A
part that does not fit beside those before it is not kept.
"""

from __future__ import annotations

import os
import threading
from typing import TYPE_CHECKING

from kiro_crew import history_settled
from kiro_crew.history_cache import retained_bytes

if TYPE_CHECKING:
    from kiro_crew.memory import MemoryStore

_MAX_KEPT_BYTES = 4 * 2**20
_lock = threading.Lock()


def file_row(path: str) -> tuple:
    """What tells one state of a file from another, its name and its two times first."""
    st = os.lstat(path)
    rest = (st.st_mode, st.st_ino, st.st_size, st.st_nlink, st.st_dev)
    return (os.path.basename(path), st.st_mtime_ns, st.st_ctime_ns, *rest)


class WindowRead:
    """One read of the window of *store*; *name* is one of its day files."""

    def __init__(self, store: MemoryStore, name: str) -> None:
        self._folder = store._history_dir
        self._row: tuple | None = None
        self._gate = _gate(store, name)
        self._began = history_settled.now_ns()
        held = store._day_parts
        if self._gate and held[0] != self._gate:
            held = store._day_parts = (self._gate, {})
        self._kept = held[1]

    def given(self, name: str, tier: str) -> str | None:
        """The part of the day file *name*, "" if there is no such file, None to ask the reader."""
        self._row = None
        if self._gate is None:
            return None
        try:
            self._row = file_row(os.path.join(self._folder, name))
        except FileNotFoundError:
            return ""
        except OSError:
            return None
        _, row, part = self._kept.get((name, tier), (0, (), None))
        return part if row == self._row else None

    def keep(self, name: str, tier: str, part: str) -> None:
        """Keep *part*, which the reader gave after :meth:`given` asked for it, if it fits."""
        if not self._row or not history_settled.settled(self._row[1:3], self._began):
            return
        key, kept, room = (name, tier), self._kept, _MAX_KEPT_BYTES
        size = retained_bytes(key, self._row, part)
        with _lock:
            kept[key] = (size, self._row, part)
            if sum(entry[0] for entry in kept.values()) > room:
                for at in sorted(kept, key=lambda at: (at[1] != "text", at), reverse=True):
                    room -= kept[at][0]
                    if room < 0:
                        room += kept.pop(at)[0]


def _gate(store: MemoryStore, name: str) -> tuple | None:
    """What the verdict on the day file *name* follows from; None if nothing may be kept."""
    from kiro_crew import memory
    from kiro_crew.atomic_write import on_event_loop
    from kiro_crew.memory_files import LocalMemoryFiles
    from kiro_crew.security.gate_state import canonical_gate_state, gate_state_decides

    files = store._files
    if not isinstance(files, LocalMemoryFiles) or not memory.HISTORY_REUSE_SUPPORTED:
        return None
    try:
        if not on_event_loop() and files._read_root_guard():
            real = os.path.realpath(store._history_dir)
            if all(gate_state_decides(os.path.join(at, name)) for at in (store._history_dir, real)):
                return (real, canonical_gate_state())
    except Exception:  # noqa: BLE001 - the reader decides; only keeping needs the state
        pass
    return None
