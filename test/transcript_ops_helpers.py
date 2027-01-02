"""A transcript that anything can happen to, a walk over its file, and a meter for reads.

For tests that compare what a reader finds through the row index with what the file holds.
"""

from __future__ import annotations

import builtins
import io
import json
import os
import random
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from types import FunctionType
from typing import Any

import pytest

from kiro_crew import atomic_write, history, history_line_writes
from kiro_crew.dashboard.slot_persistence.transcript_merge import append_tail
from kiro_crew.history import ConversationLog
from kiro_crew.transcript_count import message_row

KEY = "dashboard:own-writes"


def walk(path: Path) -> tuple[list[dict], list[int]]:
    """The message rows of *path* and the place where each begins."""
    rows: list[dict] = []
    places: list[int] = []
    at = 0
    for line in path.read_bytes().split(b"\n"):
        row = message_row(line.decode("utf-8", errors="replace"))
        if row is not None:
            rows.append(row)
            places.append(at)
        at += len(line) + 1
    return rows, places


def any_line(rng: random.Random) -> bytes:
    text = rng.choice(["short", "内存 😀", "a\nb", "y" * 300]) * rng.randint(1, 2)
    role = rng.choice(["user", "assistant", "tool"])
    return json.dumps({"role": role, "content": text}).encode() + b"\n"


class Chat:
    """One transcript, two logs of this process over it, and what can happen to it."""

    def __init__(
        self,
        base: Path,
        rng: random.Random,
        patch: pytest.MonkeyPatch,
        line: Callable[[random.Random], bytes] | None = None,
    ) -> None:
        self.base = base
        self.rng = rng
        self.patch = patch
        #: Makes one row as a line of the file; the default makes rows of three roles.
        self.line = line or any_line
        self.logs = [ConversationLog(base_dir=base), ConversationLog(base_dir=base)]
        self.clock = 1_700_000_000_000_000_000
        self.append()
        self.path = self.log._path(KEY)

    @property
    def log(self) -> ConversationLog:
        return self.rng.choice(self.logs)

    def check(self) -> None:
        log = self.rng.choice([*self.logs, ConversationLog(base_dir=self.base)])
        rows, places = walk(self.path)
        index = log._read_projection._row_index(KEY)
        assert index.row_count == len(rows)
        assert index.checkpoints == tuple((row, places[row]) for row, _at in index.checkpoints)
        before, limit = self.rng.randint(0, len(rows)), self.rng.randint(0, 12)
        page = log.read_messages_chained_page(KEY, limit=limit, before=before)
        assert (page.total, page.messages) == (len(rows), rows[max(0, before - limit) : before])

    # -- what another program does -------------------------------------------------

    def _foreign(self, data: bytes, *, in_place: bool) -> None:
        """Put *data* in the file at a time of its own, as no writer of this process does."""
        if in_place:
            self.path.write_bytes(data)
        else:
            other = self.path.with_name("other.tmp")
            other.write_bytes(data)
            atomic_write.replace_with_retry(other, self.path)
        self.clock += 1_000_000_000
        os.utime(self.path, ns=(self.clock, self.clock))

    def foreign_append(self) -> None:
        rows = b"".join(self.line(self.rng) for _ in range(self.rng.randint(1, 3)))
        self._foreign(self.path.read_bytes() + rows, in_place=True)

    def foreign_torn_row(self) -> None:
        line = self.line(self.rng)
        cut = self.rng.choice([len(line) - 1, len(line) // 2])
        self._foreign(self.path.read_bytes() + line[:cut], in_place=True)

    def foreign_lines_that_are_no_rows(self) -> None:
        lines = [b"\n", b"[1, 2]\n", b"not JSON\n", b'{"_type": "metadata", "after": "0"}\n']
        more = self.rng.sample(lines, self.rng.randint(1, 3)) + [self.line(self.rng)]
        self._foreign(self.path.read_bytes() + b"".join(more), in_place=True)

    def foreign_rows_gone(self) -> None:
        head, *rows = self.path.read_bytes().splitlines(keepends=True)
        kept = [row for row in rows if self.rng.random() < 0.8]
        self._foreign(head + b"".join(kept), in_place=self.rng.random() < 0.5)

    def foreign_cut(self) -> None:
        lines = self.path.read_bytes().splitlines(keepends=True)
        self._foreign(b"".join(lines[: self.rng.randint(1, len(lines))]), in_place=True)

    def foreign_first_line(self) -> None:
        rest = self.path.read_bytes().partition(b"\n")[2]
        mtime = self.path.stat().st_mtime_ns
        head = json.dumps({"_type": "metadata", "title": "f" * self.rng.randint(0, 30)}).encode()
        self._foreign(head + b"\n" + rest, in_place=False)
        os.utime(self.path, ns=(mtime, mtime))

    def foreign_first_line_goes(self) -> None:
        """A chat of an old release has no metadata line: its first line is row 0."""
        rest = self.path.read_bytes().partition(b"\n")[2]
        if rest:
            self._foreign(rest, in_place=self.rng.random() < 0.5)

    # -- what this process does ----------------------------------------------------

    def append(self) -> None:
        for _ in range(self.rng.randint(1, 4)):
            row = json.loads(self.line(self.rng))
            self.log.append(KEY, row["role"], row["content"], extra_meta=row.get("meta"))

    def save(self) -> None:
        """What the save of an open chat does with its new rows, now and then with none."""
        log = self.log
        lines = [self.line(self.rng).decode() for _ in range(self.rng.randint(0, 3))]
        with log._locked(KEY):
            if not self.path.read_bytes().endswith(b"\n"):
                return  # the save writes such a file as a whole
            append_tail(self.path, lines)
            if self.rng.random() < 0.2:  # a closing save puts the time back
                os.utime(self.path, (1_600_000_000, 1_600_000_000))
            log._invalidate_cache(KEY)

    def full_disk(self) -> None:
        def cut_short(fd: int, data: bytes, _path: Path) -> None:
            os.write(fd, data[: len(data) // 2])
            self._in_between()
            raise OSError(28, "No space left on device")

        with self.patch.context() as small:
            small.setattr(atomic_write, "_write_all", cut_short)
            with pytest.raises(OSError, match="No space left"):
                self.log.append(KEY, "user", "a row that does not fit" * 9)

    def _in_between(self) -> None:
        for log in self.logs:
            log._read_projection._row_index(KEY)

    def rename(self) -> None:
        self.log.update_metadata(KEY, {"title": "t" * self.rng.randint(0, 40)})

    def merge(self) -> None:
        self.log.update_metadata_if(KEY, {"agent": "a" * self.rng.randint(0, 9)}, lambda _m: True)

    def mark(self) -> None:
        self.log.mark_consolidated(KEY, self.rng.randint(0, 20))

    def reopen(self) -> None:
        self.log.update_metadata(KEY, {"closed": True, "closed_at": 5.0, "closed_id": "c"})
        self.log.clear_closed(KEY)

    def compact(self) -> None:
        log = self.log
        log.rewrite_session(KEY, [r for r in log._read_messages(KEY) if self.rng.random() < 0.7])

    def rotate(self) -> None:
        with self.patch.context() as small:
            small.setattr(history, "_SESSION_MAX_BYTES", 2_000)
            small.setattr(history, "_SESSION_KEEP_LINES", 9)
            self.append()

    def delete(self) -> None:
        self.log.delete_session(KEY)
        self.append()

    def operations(self) -> list[Callable[[], None]]:
        own = [self.append, self.save] * 6 + [self.rename, self.merge, self.mark] * 2
        rare = [self.reopen, self.compact, self.rotate, self.delete, self.full_disk]
        foreign = [self.foreign_append, self.foreign_torn_row, self.foreign_rows_gone]
        foreign += [self.foreign_cut, self.foreign_first_line, self.foreign_lines_that_are_no_rows]
        foreign += [self.foreign_first_line_goes]
        return own + rare + foreign


class _WindowsLook:
    """What Python says of a file on Windows from 3.12 on. ``st_ctime_ns`` is the creation time
    for a path, and the time of the last change for an open handle."""

    def __init__(self, real: os.stat_result, *, handle: bool) -> None:
        self._real = real
        # The same for every file: one that is made again under the name of a deleted one can
        # get the time of that one.
        self.st_birthtime_ns = 1_500_000_000_000_000_000
        self.st_ctime_ns = real.st_ctime_ns if handle else self.st_birthtime_ns

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


def look_as_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """Show this process every file as Windows does, from here on.

    The stamp of a transcript then asks the real ``change_ns`` with its platform flag set.
    The flag itself stays as it is: the locks and the renames of this machine read it too.
    """
    real_stat, real_fstat = os.stat, os.fstat

    def stat(path: Any, **how: Any) -> Any:
        return _WindowsLook(real_stat(path, **how), handle=isinstance(path, int))

    monkeypatch.setattr(os, "stat", stat)
    monkeypatch.setattr(Path, "stat", stat)  # holds os.stat as it was on Python 3.10
    monkeypatch.setattr(os, "fstat", lambda fd: _WindowsLook(real_fstat(fd), handle=True))
    real = history_line_writes.change_ns
    there = FunctionType(real.__code__, {**real.__globals__, "IS_WINDOWS": True})
    monkeypatch.setattr(history_line_writes, "change_ns", there)


class Reads:
    """Counts the reads of binary files, and the bytes they give."""

    def __init__(self) -> None:
        self.calls = 0
        self.bytes = 0
        self.names: list[str] = []
        #: The bytes each file gave, by its name.
        self.by_name: Counter[str] = Counter()

    def add(self, got: int | None, name: object = "") -> None:
        self.calls += 1
        self.bytes += got or 0
        self.by_name[os.path.basename(str(name))] += got or 0

    @contextmanager
    def counted(self, monkeypatch: pytest.MonkeyPatch) -> Iterator[Reads]:
        meter = self
        real_open = io.open

        class Counted(io.FileIO):
            def readinto(self, buffer: Any) -> int | None:
                got = super().readinto(buffer)
                meter.add(got, self.name)
                return got

            def read(self, size: int | None = -1) -> bytes:
                data = super().read(-1 if size is None else size)
                meter.add(len(data or b""), self.name)
                return data

            def readall(self) -> bytes:
                data = super().readall()
                meter.add(len(data or b""), self.name)
                return data

        def opened(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
            if isinstance(file, (str, os.PathLike)) and "w" not in mode and "a" not in mode:
                meter.names.append(os.path.basename(file))
                if mode == "rb":
                    return io.BufferedReader(Counted(os.fspath(file), "rb"))
            return real_open(file, mode, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(builtins, "open", opened)
            patch.setattr(io, "open", opened)
            if hasattr(os, "pread"):
                real_pread = os.pread

                def pread(fd: int, size: int, at: int) -> bytes:
                    data = real_pread(fd, size, at)
                    meter.add(len(data))
                    return data

                patch.setattr(os, "pread", pread)
            yield self
