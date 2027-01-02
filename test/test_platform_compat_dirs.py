"""``read_directory`` gives what ``os.scandir`` gives, in a number of calls set by its buffer."""

from __future__ import annotations

import errno
import os
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

from kiro_crew import platform_compat_dirs
from kiro_crew.platform_compat_dirs import read_directory

linux_only = pytest.mark.skipif(
    platform_compat_dirs._getdents64 is None, reason="no getdents64 in this C library"
)


def _seen(entries) -> list[tuple[str, str, bool]]:
    return [(entry.name, entry.path, entry.is_symlink()) for entry in entries]


def _by_scandir(path: str, suffix: str) -> list[tuple[str, str, bool]]:
    with os.scandir(path) as entries:
        return _seen(e for e in entries if os.path.normcase(e.name).endswith(suffix))


def _fill(folder: Path) -> None:
    """Names of every length, other scripts, other suffixes, links and a folder."""
    for i in range(300):
        (folder / f"chat-{'x' * (i % 200)}{i}.jsonl").write_text("{}\n", encoding="utf-8")
        (folder / f"chat-{i}.lock").touch()
    (folder / "\u5185\u5b58 caf\u00e9.jsonl").touch()
    (folder / ".jsonl").touch()
    (folder / "jsonl").touch()
    (folder / "folder.jsonl").mkdir()


@pytest.mark.parametrize("limit", [None, 5])
@pytest.mark.parametrize("suffix", [".jsonl", ".lock", ".none", ""])
@pytest.mark.parametrize("buffer", [1 << 20, 512])
def test_the_entries_are_those_of_scandir_in_its_order(
    tmp_path, monkeypatch, suffix, buffer, limit
):
    _fill(tmp_path)
    monkeypatch.setattr(platform_compat_dirs, "_BUFFER_BYTES", buffer)
    found = read_directory(str(tmp_path), suffix, limit)
    assert _seen(found) == _by_scandir(str(tmp_path), suffix)[:limit]


def test_a_limit_takes_no_further_entry_from_scandir(tmp_path, monkeypatch):
    _fill(tmp_path)
    real, taken = os.scandir, []

    @contextmanager
    def one_by_one(path):
        with real(path) as entries:
            yield (taken.append(entry) or entry for entry in entries)

    monkeypatch.setattr(platform_compat_dirs, "_getdents64", None)
    monkeypatch.setattr(os, "scandir", one_by_one)
    assert len(read_directory(str(tmp_path), "", 5)) == len(taken) == 5


@linux_only
def test_links_and_names_that_are_not_utf8_read_as_in_scandir(tmp_path):
    (tmp_path / "real.jsonl").write_text("{}\n", encoding="utf-8")
    os.symlink(tmp_path / "real.jsonl", tmp_path / "alias.jsonl")
    os.symlink(tmp_path / "gone", tmp_path / "dangling.jsonl")
    with open(os.fsencode(tmp_path) + b"/\xff\xfe.jsonl", "wb"):
        pass
    found = read_directory(str(tmp_path), ".jsonl")
    assert _seen(found) == _by_scandir(str(tmp_path), ".jsonl")
    by_name = {entry.name: entry for entry in found}
    assert by_name["alias.jsonl"].stat() == os.stat(tmp_path / "real.jsonl")
    with pytest.raises(FileNotFoundError):
        by_name["dangling.jsonl"].stat()


@linux_only
def test_a_type_the_filesystem_does_not_say_is_asked_for(tmp_path):
    os.symlink("nowhere", tmp_path / "link")
    (tmp_path / "file").touch()
    unsure = [
        platform_compat_dirs._KernelEntry(name, str(tmp_path / name), 0)
        for name in ("link", "file", "gone")
    ]
    assert [entry.is_symlink() for entry in unsure] == [True, False, False]


@linux_only
def test_an_entry_keeps_its_first_stat(tmp_path):
    path = tmp_path / "chat.jsonl"
    path.write_text("one", encoding="utf-8")
    (entry,) = read_directory(str(tmp_path), ".jsonl")
    first = entry.stat()
    path.write_text("longer", encoding="utf-8")
    assert entry.stat() is first


@linux_only
def test_the_calls_follow_the_buffer_and_not_the_entries(tmp_path, monkeypatch):
    _fill(tmp_path)
    asked: list[int] = []
    real = platform_compat_dirs._getdents64

    def counted(descriptor, buffer, size):
        asked.append(size)
        return real(descriptor, buffer, size)

    monkeypatch.setattr(platform_compat_dirs, "_getdents64", counted)
    monkeypatch.setattr(os, "scandir", lambda *_: pytest.fail("read entry by entry"))
    assert len(read_directory(str(tmp_path), ".jsonl")) == 303
    assert len(asked) == 2, "one call for the names and one that finds the end"
    assert len(read_directory(str(tmp_path), ".jsonl", 5)) == 5
    assert len(asked) == 3, "a limit needs no end"


@linux_only
def test_a_call_that_fails_leaves_the_answer_to_scandir(tmp_path, monkeypatch):
    _fill(tmp_path)
    monkeypatch.setattr(platform_compat_dirs, "_getdents64", lambda *_: -1)
    assert _seen(read_directory(str(tmp_path), ".jsonl")) == _by_scandir(str(tmp_path), ".jsonl")


def test_the_errors_are_those_of_scandir(tmp_path):
    (tmp_path / "file").touch()
    for name in ("missing", "file"):
        path = str(tmp_path / name)
        with pytest.raises(OSError) as by_scandir:
            os.scandir(path)
        with pytest.raises(type(by_scandir.value)) as ours:
            read_directory(path, ".jsonl")
        assert (ours.value.errno, ours.value.filename) == (by_scandir.value.errno, path)


@linux_only
def test_no_descriptor_stays_open_when_a_call_raises(tmp_path, monkeypatch):
    opened: list[int] = []
    real = os.open

    def recorded(path, flags, *rest, **kwargs):
        opened.append(real(path, flags, *rest, **kwargs))
        return opened[-1]

    def breaks(*_):
        raise MemoryError

    monkeypatch.setattr(os, "open", recorded)
    monkeypatch.setattr(platform_compat_dirs, "_getdents64", breaks)
    with pytest.raises(MemoryError):
        read_directory(str(tmp_path), ".jsonl")
    (descriptor,) = opened
    with pytest.raises(OSError) as closed:
        os.fstat(descriptor)
    assert closed.value.errno == errno.EBADF


def test_only_linux_asks_the_kernel_itself():
    assert (platform_compat_dirs._getdents64 is not None) <= (sys.platform == "linux")
