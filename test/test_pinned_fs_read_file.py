"""``pinned_fs.read_file_pinned`` judges the descriptor it opened, not only the name.

The read looks at the name (``lstat``), then opens it. Whatever replaces the name
between those two steps is what the open reaches, so the look alone decides nothing:

* a FIFO with no writer parked the reader in ``open`` until one appeared;
* a FIFO with a writer was read as if it were the file;
* a directory, a socket or a link surfaced as whatever error the open or the read
  happened to raise, not as the caller's refusal.

Each case is planted deterministically: the look is wrapped so the swap happens right
after its first answer, which is the window a racing process has to win. Both
branches are driven, the descriptor-relative one and the by-name one a platform
without descriptor-relative opens takes.

Every test carries its own timeout, so a read that parks again fails here instead of
holding the run for the suite's default.
"""

from __future__ import annotations

import os
import socket
import stat
import sys
from pathlib import Path
from typing import Callable, Iterator

import pytest

from kiro_crew import pinned_fs, pinned_fs_files

pytestmark = pytest.mark.timeout(30)

_SECRET = "SECRET-MATERIAL"
_PIPE_BYTES = b"BYTES-FROM-THE-PIPE"


class Refused(Exception):
    """The caller's refusal. Not an ``OSError``, so a raw open error cannot pass for it."""


@pytest.fixture(params=["pinned", "by_name"])
def branch(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    """Run the test on the descriptor-relative branch, then on the by-name one."""
    if request.param == "pinned":
        if not pinned_fs.supports_pinned_walk():
            pytest.skip("needs descriptor-relative opens")
    else:
        # Through the facade: more than one module of the family binds this name.
        monkeypatch.setattr(pinned_fs, "supports_pinned_walk", lambda: False)
        assert not pinned_fs_files.supports_pinned_walk(), "the patch must reach the reader"
    return str(request.param)


@pytest.fixture
def note(tmp_path: Path) -> Path:
    target = tmp_path / "note.refused"
    target.write_bytes(b"child could not bootstrap\n")
    return target


def _swap_after_the_first_look(
    monkeypatch: pytest.MonkeyPatch, branch: str, swap: Callable[[], None]
) -> list[os.stat_result | None]:
    """Run *swap* once, right after the read's first look at the name.

    Returns the list the looks are recorded in, so a test can show the read saw a
    regular file first: without that the refusal would be the look's, not the
    descriptor check's.
    """
    attr = "stat_at" if branch == "pinned" else "lstat_by_name"
    real = getattr(pinned_fs_files, attr)
    looks: list[os.stat_result | None] = []

    def look(*args: object) -> os.stat_result | None:
        answer: os.stat_result | None = real(*args)
        looks.append(answer)
        if len(looks) == 1:
            swap()
        return answer

    monkeypatch.setattr(pinned_fs_files, attr, look)
    return looks


def _assert_the_first_look_saw_a_regular_file(looks: list[os.stat_result | None]) -> None:
    assert looks and looks[0] is not None and stat.S_ISREG(looks[0].st_mode)


def _read(target: Path) -> str:
    return pinned_fs.read_file_pinned(target, what="pod refusal note", refusal=Refused)


def test_a_regular_file_reads_byte_for_byte(branch: str, tmp_path: Path) -> None:
    """Carriage returns and a Ctrl-Z survive: the by-name open is a binary one."""
    target = tmp_path / "note.refused"
    target.write_bytes(b"line one\r\nline two\x1a tail\n")

    assert _read(target) == "line one\r\nline two\x1a tail\n"


def test_a_regular_file_is_read_up_to_max_bytes(branch: str, tmp_path: Path) -> None:
    target = tmp_path / "note.refused"
    target.write_bytes(b"x" * 100)

    assert pinned_fs.read_file_pinned(target, what="note", max_bytes=10) == "x" * 10


def test_a_missing_file_is_reported_missing(branch: str, tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        _read(tmp_path / "absent.refused")


def test_a_file_removed_after_the_look_is_reported_missing(
    branch: str, note: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    looks = _swap_after_the_first_look(monkeypatch, branch, note.unlink)

    with pytest.raises(FileNotFoundError):
        _read(note)

    _assert_the_first_look_saw_a_regular_file(looks)


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a user the file mode can refuse",
)
def test_an_unreadable_regular_file_is_not_called_non_regular(branch: str, note: Path) -> None:
    """The open's own error stays: the file IS regular, so the refusal would mislead."""
    note.chmod(0)

    with pytest.raises(PermissionError):
        _read(note)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="mkfifo is POSIX-only")
def test_a_fifo_swapped_in_after_the_look_is_refused_not_waited_on(
    branch: str, note: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No writer ever opens this FIFO, so a blocking open of it never returns."""

    def swap() -> None:
        note.unlink()
        os.mkfifo(note)

    looks = _swap_after_the_first_look(monkeypatch, branch, swap)

    with pytest.raises(Refused, match="not a regular file"):
        _read(note)

    _assert_the_first_look_saw_a_regular_file(looks)
    assert stat.S_ISFIFO(os.lstat(note).st_mode)


@pytest.fixture
def held_fifo_ends() -> Iterator[list[int]]:
    """Descriptors a test opened on a FIFO, closed whatever the test did."""
    fds: list[int] = []
    try:
        yield fds
    finally:
        for fd in fds:
            os.close(fd)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="mkfifo is POSIX-only")
def test_a_fifo_with_a_writer_is_refused_and_its_bytes_are_never_returned(
    branch: str, note: Path, monkeypatch: pytest.MonkeyPatch, held_fifo_ends: list[int]
) -> None:
    """With a writer attached the open returns at once, so nothing waits: the pipe's
    bytes came back under the note's label instead."""

    def swap() -> None:
        note.unlink()
        os.mkfifo(note)
        # Both ends in one descriptor: the open cannot wait for a reader.
        held_fifo_ends.append(os.open(note, os.O_RDWR | os.O_NONBLOCK))
        os.write(held_fifo_ends[0], _PIPE_BYTES)

    looks = _swap_after_the_first_look(monkeypatch, branch, swap)

    with pytest.raises(Refused, match="not a regular file") as refused:
        _read(note)

    _assert_the_first_look_saw_a_regular_file(looks)
    assert _PIPE_BYTES.decode() not in str(refused.value)
    assert os.read(held_fifo_ends[0], 64) == _PIPE_BYTES, "the refused read took nothing"


def test_a_directory_swapped_in_after_the_look_is_refused(
    branch: str, note: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def swap() -> None:
        note.unlink()
        note.mkdir()

    looks = _swap_after_the_first_look(monkeypatch, branch, swap)

    with pytest.raises(Refused, match="not a regular file"):
        _read(note)

    _assert_the_first_look_saw_a_regular_file(looks)
    assert note.is_dir()


@pytest.mark.skipif(
    sys.platform == "win32" or not hasattr(socket, "AF_UNIX"),
    reason="needs a socket in the file namespace",
)
def test_a_socket_swapped_in_after_the_look_is_refused(
    branch: str, note: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Bound by a relative name: a socket path is capped near 100 bytes.
    monkeypatch.chdir(note.parent)

    def swap() -> None:
        note.unlink()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            listener.bind(note.name)

    looks = _swap_after_the_first_look(monkeypatch, branch, swap)

    with pytest.raises(Refused, match="not a regular file"):
        _read(note)

    _assert_the_first_look_saw_a_regular_file(looks)
    assert stat.S_ISSOCK(os.lstat(note).st_mode)


@pytest.mark.skipif(
    not hasattr(os, "O_NOFOLLOW"), reason="needs O_NOFOLLOW to refuse a link at the open"
)
def test_a_link_swapped_in_after_the_look_is_refused_and_never_followed(
    branch: str, note: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = tmp_path / "host-credential"
    secret.write_text(_SECRET + "\n", encoding="utf-8")

    def swap() -> None:
        note.unlink()
        note.symlink_to(secret)

    looks = _swap_after_the_first_look(monkeypatch, branch, swap)

    with pytest.raises(Refused, match="not a regular file") as refused:
        _read(note)

    _assert_the_first_look_saw_a_regular_file(looks)
    assert _SECRET not in str(refused.value)
    assert note.is_symlink()
