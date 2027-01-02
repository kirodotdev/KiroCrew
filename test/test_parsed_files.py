"""``dashboard.parsed_files``: a parsed value is used again only for the file it came from."""

from __future__ import annotations

import os
from pathlib import Path
from typing import BinaryIO

import pytest

from kiro_crew.dashboard import parsed_files, read_facts
from kiro_crew.dashboard.parsed_files import ParsedFiles
from kiro_crew.history_cache import retained_bytes
from kiro_crew.testing.clock import ManualClock

#: A modification time no write in a test can give a file again.
OLD_NS = 1_700_000_000_000_000_000


@pytest.fixture(autouse=True)
def _files_made_here_count_as_settled(_floor_monkeypatch):
    """A file a test just made is as good as an old one; one test puts the window back."""
    _floor_monkeypatch.setattr(read_facts, "SETTLE_NS", 0)


class _Heads:
    """The first line of each file, and which files were opened for it."""

    def __init__(self, max_bytes: int = 1 << 20) -> None:
        self.parsed: list[str] = []
        self.files: ParsedFiles[str] = ParsedFiles(max_bytes=max_bytes)

    def _parse(self, file: BinaryIO) -> str:
        self.parsed.append(os.path.basename(file.name))
        return file.readline().decode("utf-8").strip()

    def read(self, path: Path) -> str:
        return self.files.read(str(path), os.stat(path), self._parse)


def _write(path: Path, text: str) -> Path:
    path.write_bytes(text.encode("utf-8"))
    os.utime(path, ns=(OLD_NS, OLD_NS))
    return path


def _edit_in_place(path: Path) -> None:
    path.write_text("two\n", encoding="utf-8")


def _replace(path: Path) -> None:
    os.replace(_write(path.with_name("fresh"), "two\n"), path)  # rename-ok: the test swap


@pytest.mark.parametrize("change", [_edit_in_place, _replace])
def test_a_change_of_the_same_size_is_read(tmp_path, change):
    heads = _Heads()
    path = _write(tmp_path / "a.md", "one\n")
    assert heads.read(path) == "one"
    change(path)
    assert heads.read(path) == "two"
    assert heads.parsed == ["a.md", "a.md"]


def test_a_file_changed_just_now_is_read_every_time(tmp_path, monkeypatch):
    """Another write in the same clock tick would leave its stamp as it is."""
    monkeypatch.setattr(read_facts, "SETTLE_NS", 2_000_000_000)
    heads = _Heads()
    path = tmp_path / "a.md"
    path.write_text("one\n", encoding="utf-8")
    assert [heads.read(path) for _ in range(2)] == ["one", "one"]
    assert heads.parsed == ["a.md", "a.md"]


def test_a_value_is_never_filed_under_another_file(tmp_path):
    """The path was swapped between the caller's look and the open."""
    heads = _Heads()
    path = _write(tmp_path / "a.md", "one\n")
    seen = os.stat(path)
    _replace(path)
    assert heads.files.read(str(path), seen, heads._parse) == "two"
    assert heads.read(path) == "two"
    assert heads.parsed == ["a.md", "a.md"], "the first read was kept under nothing"


def test_a_read_that_fails_keeps_nothing(tmp_path):
    path = _write(tmp_path / "a.md", "one\n")
    files: ParsedFiles[str] = ParsedFiles(max_bytes=1 << 20)

    def broken(_file: BinaryIO) -> str:
        raise ValueError("no head")

    for _ in range(2):
        with pytest.raises(ValueError, match="no head"):
            files.read(str(path), os.stat(path), broken)
    assert files.read(str(path), os.stat(path), lambda file: "parsed") == "parsed"
    seen = os.stat(path)
    path.unlink()
    with pytest.raises(FileNotFoundError):
        ParsedFiles[str](max_bytes=1).read(str(path), seen, broken)


def test_the_least_recently_used_value_goes_first(tmp_path):
    paths = [_write(tmp_path / f"{name}.md", "x" * 100 + "\n") for name in "abc"]
    one = parsed_files._ENTRY_BYTES + retained_bytes(str(paths[0]), "x" * 100)
    heads = _Heads(max_bytes=2 * one)
    first, second, third = paths
    heads.read(first)
    heads.read(second)
    heads.read(first)
    heads.read(third)  # second goes
    heads.read(first)
    assert heads.parsed == ["a.md", "b.md", "c.md"]
    heads.read(second)
    assert heads.parsed[-1] == "b.md"


def test_a_value_larger_than_the_limit_is_not_kept(tmp_path):
    heads = _Heads(max_bytes=10)
    path = _write(tmp_path / "a.md", "one\n")
    assert [heads.read(path) for _ in range(2)] == ["one", "one"]
    assert heads.parsed == ["a.md", "a.md"]


def test_a_value_ages_out_where_a_rewrite_can_hide(tmp_path, monkeypatch):
    """Windows: the change time does not exist there, so a value is used for a while only. It
    counts from the moment before the file was opened: a rewrite can land during the read."""
    limit = 60.0
    monkeypatch.setattr(
        read_facts, "UNSEEN_REWRITE_AGE_S", limit
    )  # flake-ok: an age on a ManualClock, nothing waits for it
    clock = ManualClock(start=4_000_000_000.0)  # later than any file here was changed
    for module in (parsed_files, read_facts):
        clock.install(monkeypatch, module)
    path = _write(tmp_path / "a.md", "one\n")
    files: ParsedFiles[str] = ParsedFiles(max_bytes=1 << 20)
    opened: list[str] = []

    def slow(file: BinaryIO) -> str:
        opened.append(file.name)
        clock.advance(5)
        return file.readline().decode("utf-8")

    def read() -> read_facts.ReadFacts:
        facts = read_facts.ReadFacts()
        assert files.read(str(path), os.stat(path), slow, facts) == "one\n"
        facts.seal()
        return facts

    read()
    clock.advance(25)
    facts = read()
    assert len(opened) == 1
    clock.advance(30)
    assert facts.hold()
    clock.advance(1)
    assert not facts.hold(), "the value was read 61 s ago, however young these facts are"
    read()
    assert len(opened) == 2
