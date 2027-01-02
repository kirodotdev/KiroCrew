"""What a write of the metadata line costs, and what it leaves when others write meanwhile.

``rewrite_metadata_line`` copies the rows with no lock held and takes the chat's lock for a
check and a rename. Something can happen to the file in between. The file at the end must
then be what the same write gives when nothing runs beside it: the new line in front of the
rows that are there under the lock.
"""

from __future__ import annotations

import contextlib
import json
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from transcript_ops_helpers import KEY, Reads

from kiro_crew import atomic_write, history_metadata_rewrite, history_rewrite, history_state_line
from kiro_crew.history import ConversationLog
from kiro_crew.transcript_count import count_and_store, stored_count

#: Far more than line 0, the end of a file and the small files beside it take.
SMALL = 64 * 1024


def _row(i: int, size: int = 1200) -> bytes:
    return json.dumps({"role": "user", "content": f"{i} " + "x" * size}).encode() + b"\n"


def _chat(base: Path, rows: int = 400, **line: Any) -> tuple[ConversationLog, Path]:
    """A chat of *rows* rows that this process has read before, with its count stored."""
    log = ConversationLog(base_dir=base)
    path = log._path(KEY)
    path.parent.mkdir(parents=True, exist_ok=True)
    head = json.dumps({"_type": "metadata", "created_at": "c", **line}).encode() + b"\n"
    path.write_bytes(head + b"".join(_row(i) for i in range(rows)))
    os.utime(path, ns=(1_700_000_000_000_000_000,) * 2)
    assert log.get_metadata(KEY)["created_at"] == "c"
    assert count_and_store(path) == rows
    return log, path


def _line(path: Path) -> dict[str, Any]:
    return json.loads(path.read_bytes().partition(b"\n")[0])


def _while_staged(monkeypatch: pytest.MonkeyPatch, *happens: Callable[[], None]) -> list[str]:
    """Let each of *happens* happen once the first copy is made, or given up, and before the lock
    is taken.

    Returns the names of all copies that are made without the lock.
    """
    real = history_rewrite.stage_replacement
    left = list(happens)
    staged: list[str] = []

    def stage(path: Path, content: bytes, **kwargs: Any) -> str:
        try:
            name = real(path, content, **kwargs)
            staged.append(name)
        finally:
            while left:
                left.pop(0)()
        return name

    monkeypatch.setattr(history_rewrite, "stage_replacement", stage)
    return staged


def _locked_reads(log: ConversationLog, patch: pytest.MonkeyPatch, meter: Reads) -> list[int]:
    """The bytes that *meter* counts under the chat's lock, one number for each time it is held."""
    held: list[int] = []
    real = log._locked

    @contextlib.contextmanager
    def locked(key: str) -> Iterator[None]:
        with real(key):
            before = meter.bytes
            try:
                yield
            finally:
                held.append(meter.bytes - before)

    patch.setattr(log, "_locked", locked)
    return held


# ---- how many rows the new line counts on -------------------------------------------------------


def _forgotten(path: Path) -> None:
    for sidecar in (path.parent / ".msg-count").iterdir():
        sidecar.unlink()


def _stale(path: Path) -> None:
    """Another program wrote the same rows at another time."""
    path.write_bytes(path.read_bytes())
    os.utime(path, ns=(1_700_000_001_000_000_000,) * 2)


def _blank_lines(path: Path) -> None:
    """Lines that are no message are rows for the marker all the same, and blank ones are not."""
    path.write_bytes(path.read_bytes() + b"\n  \nnot JSON\n\n")
    count_and_store(path)


@pytest.mark.parametrize("stored", [lambda _p: None, _forgotten, _stale, _blank_lines])
@pytest.mark.parametrize("more", [0, 1, 2])
@pytest.mark.parametrize("chunk", [5, 1 << 20])
def test_a_marker_past_the_last_row_starts_again(
    tmp_path, monkeypatch, stored, more: int, chunk: int
) -> None:
    monkeypatch.setattr(history_metadata_rewrite, "_COUNT_CHUNK", chunk)
    log, path = _chat(tmp_path, 6, last_consolidated=2)
    stored(path)
    rows = 7 if stored is _blank_lines else 6

    log.mark_consolidated(KEY, 6 + more)

    assert _line(path)["last_consolidated"] == (6 + more if 6 + more <= rows else 0)


def test_a_message_on_line_0_is_no_row_after_it(tmp_path) -> None:
    log, path = _chat(tmp_path, 3)
    path.write_bytes(b"".join(_row(i) for i in range(3)))
    assert count_and_store(path) == 3

    log.mark_consolidated(KEY, 3)

    assert _line(path)["last_consolidated"] == 0


def test_a_row_that_comes_while_the_copy_waits_is_counted(tmp_path, monkeypatch) -> None:
    log, path = _chat(tmp_path, 3)
    _while_staged(monkeypatch, lambda: log.append(KEY, "user", "the fourth"))

    log.mark_consolidated(KEY, 4)

    assert _line(path)["last_consolidated"] == 4


def test_rows_that_went_while_the_copy_waited_are_not_counted(tmp_path, monkeypatch) -> None:
    log, path = _chat(tmp_path, 5)

    def cut() -> None:
        path.write_bytes(b"".join(path.read_bytes().splitlines(keepends=True)[:-1]))

    _while_staged(monkeypatch, cut)
    log.mark_consolidated(KEY, 5)

    assert _line(path)["last_consolidated"] == 0
    assert stored_count(path) in (None, 4)


def test_rows_that_went_before_the_copy_was_made_are_not_counted(tmp_path, monkeypatch) -> None:
    """The stored count told of a file that is another one by the time it is copied."""
    log, path = _chat(tmp_path, 5)
    real = history_rewrite._copy_rows
    cut: list[bytes] = []

    def copy(*args: Any) -> int:
        if not cut:
            cut.append(b"".join(path.read_bytes().splitlines(keepends=True)[:-1]))
            path.write_bytes(cut[0])
        return real(*args)

    monkeypatch.setattr(history_rewrite, "_copy_rows", copy)
    log.mark_consolidated(KEY, 5)

    assert cut and _line(path)["last_consolidated"] == 0
    assert path.read_bytes().partition(b"\n")[2] == cut[0].partition(b"\n")[2]


# ---- a file that is another one by then --------------------------------------------------------------


_ANY_WRITES = [
    pytest.param(lambda log: log.mark_consolidated(KEY, 2), id="marker"),
    pytest.param(lambda log: log.update_metadata(KEY, {"title": "t"}), id="rename"),
]
#: The start of a state line, which a copy leaves out.
_TORN = history_state_line.MARK[:-10]


def _rows_cut(path: Path) -> None:
    path.write_bytes(b"".join(path.read_bytes().splitlines(keepends=True)[:-2]))


def _last_line_goes_on(path: Path) -> None:
    with path.open("ab") as handle:
        handle.write(b'": 1}\n')


@pytest.mark.parametrize("write", _ANY_WRITES)
@pytest.mark.parametrize("change", [_rows_cut, _last_line_goes_on])
def test_a_file_with_other_rows_is_copied_again(tmp_path, monkeypatch, write, change) -> None:
    log, path = _chat(tmp_path, 9)
    with path.open("ab") as handle:
        handle.write(_TORN)
    rows: list[bytes] = []

    def meanwhile() -> None:
        before = path.read_bytes()
        change(path)
        assert path.read_bytes() != before
        rows.append(path.read_bytes().partition(b"\n")[2])

    _while_staged(monkeypatch, meanwhile)
    write(log)

    left = b"" if change is _last_line_goes_on else _TORN
    assert path.read_bytes().partition(b"\n")[2] == rows[0].removesuffix(left)


@pytest.mark.parametrize("write", _ANY_WRITES)
def test_what_another_write_left_on_line_0_meanwhile_is_kept(tmp_path, monkeypatch, write) -> None:
    """Also when the line is as long as it was."""
    log, path = _chat(tmp_path, 9, note="a")

    def meanwhile() -> None:
        _head, newline, rows = path.read_bytes().partition(b"\n")
        line = json.dumps({**_line(path), "note": "b"}).encode()
        path.write_bytes(line + newline + rows)

    _while_staged(monkeypatch, meanwhile)
    write(log)

    assert _line(path)["note"] == "b"
    assert {"last_consolidated", "title"} & _line(path).keys()


# ---- what it costs --------------------------------------------------------------------------------


_WRITES = [
    pytest.param(lambda log: log.mark_consolidated(KEY, 400), id="marker"),
    pytest.param(lambda log: log.update_metadata(KEY, {"title": "t"}), id="rename"),
]


@pytest.mark.parametrize("write", _WRITES)
def test_the_rows_are_read_to_copy_them_and_to_compare_them(tmp_path, monkeypatch, write) -> None:
    log, path = _chat(tmp_path)
    size = path.stat().st_size
    with Reads().counted(monkeypatch) as meter:
        held = _locked_reads(log, monkeypatch, meter)
        write(log)
        assert meter.by_name[path.name] <= 2 * size + SMALL
        # Under the lock: the file and the copy, once each.
        assert len(held) == 1 and held[0] <= 2 * size + SMALL
    assert meter.bytes <= 3 * size + 2 * SMALL


@pytest.mark.parametrize("write", _WRITES)
@pytest.mark.parametrize("foreign", [False, True], ids=["own row", "foreign row"])
@pytest.mark.parametrize("state_line", [False, True], ids=["rows only", "a state line"])
def test_rows_added_while_the_copy_waits_are_all_that_is_copied_then(
    tmp_path, monkeypatch, write, foreign: bool, state_line: bool
) -> None:
    monkeypatch.setattr(history_rewrite, "_STREAM_CHUNK", 100_000)  # the chat is five of them
    log, path = _chat(tmp_path)
    rows = path.read_bytes().partition(b"\n")[2]
    if state_line:  # the copy leaves it out, so its rows are not where those of the file are
        half = path.stat().st_size - len(rows) + rows.index(_row(200))
        data = path.read_bytes()
        path.write_bytes(data[:half] + history_state_line.MARK + b'0"}\n' + data[half:])
        count_and_store(path)

    def add() -> None:
        if foreign:
            with path.open("ab") as handle:
                handle.write(_row(400))
            count_and_store(path)
        else:
            log.append(KEY, "user", "one more")

    staged = _while_staged(monkeypatch, add)
    again: list[Path] = []
    real = history_rewrite.atomic_write

    def whole_file(target: Path, *args: Any, **kwargs: Any) -> None:
        again.append(target)
        real(target, *args, **kwargs)

    monkeypatch.setattr(history_rewrite, "atomic_write", whole_file)

    write(log)

    after = path.read_bytes().partition(b"\n")[2]
    assert after.startswith(rows) and len(after.splitlines()) == 401
    assert len(staged) == 1 and again == []


@pytest.mark.parametrize("write", _WRITES)
def test_the_added_rows_are_synced_before_the_rename(tmp_path, monkeypatch, write) -> None:
    log, path = _chat(tmp_path)
    synced: dict[int, int] = {}  # the size of each file, by its number, when it was last synced
    renamed: list[bool] = []
    real_sync, real_publish = os.fsync, history_rewrite.publish_replacement

    def sync(fd: int) -> None:
        real_sync(fd)
        synced[os.fstat(fd).st_ino] = os.fstat(fd).st_size

    def publish(staged: str, target: Path, **kwargs: Any) -> None:
        copy = os.stat(staged)
        renamed.append(synced.get(copy.st_ino) == copy.st_size)
        real_publish(staged, target, **kwargs)

    _while_staged(monkeypatch, lambda: log.append(KEY, "user", "one more"))
    monkeypatch.setattr(os, "fsync", sync)
    monkeypatch.setattr(history_rewrite, "publish_replacement", publish)
    write(log)

    assert renamed == [True]
    assert len(path.read_bytes().splitlines()) == 402


def test_a_write_with_nothing_to_say_reads_line_0_alone(tmp_path, monkeypatch) -> None:
    log, path = _chat(tmp_path)
    log.mark_prefs_consolidated(KEY, 50, 0)
    before = path.read_bytes()
    with Reads().counted(monkeypatch) as meter:
        log.mark_prefs_consolidated(KEY, 40, 0)
        assert meter.by_name[path.name] <= SMALL
    assert path.read_bytes() == before


def test_a_reader_finds_line_0_as_fast_while_a_copy_waits(tmp_path, monkeypatch) -> None:
    """The last state line of a file is searched once. The copy must not bring that about again."""
    log, path = _chat(tmp_path)
    read: list[int] = []

    def reader() -> None:
        with Reads().counted(monkeypatch) as meter:
            other = ConversationLog(base_dir=tmp_path)
            assert other.get_metadata_status(KEY)[1]
            read.append(meter.by_name[path.name])

    _while_staged(monkeypatch, reader)
    log.update_metadata(KEY, {"title": "t"})
    reader()

    assert len(read) == 2 and max(read) <= SMALL


# ---- what goes wrong -------------------------------------------------------------------------------


def _full(*_args: Any, **_kwargs: Any) -> None:
    raise OSError(28, "No space left on device")


@pytest.mark.parametrize("write", _WRITES)
def test_a_disk_too_full_for_the_added_rows_makes_room_first(tmp_path, monkeypatch, write) -> None:
    log, path = _chat(tmp_path)
    real_copy, real_write = history_rewrite._copy_rows, history_rewrite.atomic_write
    copies: list[int] = []

    def copy(*args: Any) -> int:
        copies.append(len(args))
        if len(copies) == 2:  # the rows added since the first
            _full()
        return real_copy(*args)

    def whole_file(target: Path, *args: Any, **kwargs: Any) -> None:
        assert not Path(staged[0]).exists()
        real_write(target, *args, **kwargs)

    monkeypatch.setattr(history_rewrite, "_copy_rows", copy)
    monkeypatch.setattr(history_rewrite, "atomic_write", whole_file)
    staged = _while_staged(monkeypatch, lambda: log.append(KEY, "user", "one more"))

    write(log)

    assert len(copies) == 3
    assert len(path.read_bytes().splitlines()) == 402
    assert list(tmp_path.rglob("*.tmp")) == []


@pytest.mark.parametrize("write", _WRITES)
def test_a_disk_that_stays_full_leaves_the_file_as_it_was(tmp_path, monkeypatch, write) -> None:
    log, path = _chat(tmp_path)
    before = path.read_bytes()
    monkeypatch.setattr(atomic_write, "_write_all", _full)

    with pytest.raises(OSError, match="No space left"):
        write(log)

    assert path.read_bytes() == before
    assert list(tmp_path.rglob("*.tmp")) == []


@pytest.mark.parametrize("write", _WRITES)
def test_an_interrupt_while_the_copy_is_compared_leaves_nothing(
    tmp_path, monkeypatch, write
) -> None:
    log, path = _chat(tmp_path)
    before = path.read_bytes()
    real = history_rewrite._streamable_head

    def interrupted(target: Path) -> Any:
        if staged:
            raise KeyboardInterrupt
        return real(target)

    monkeypatch.setattr(history_rewrite, "_streamable_head", interrupted)
    staged = _while_staged(monkeypatch)

    with pytest.raises(KeyboardInterrupt):
        write(log)

    assert staged and path.read_bytes() == before
    assert list(tmp_path.rglob("*.tmp")) == []
