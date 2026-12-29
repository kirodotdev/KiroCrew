r"""Named-store and V2 memory reads under a root ``realpath`` spells with ``\\?\``.

On Windows ``fd_real_path`` reports the opened file without the extended-length
prefix while ``os.path.realpath`` keeps it on a root spelled with it, so the
bound-path check read every file as relocated. These tests reproduce that split
on any host by making ``realpath`` return the memory root with the prefix, and
pin both halves: the file under the root is read, an escaping one is not.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from conftest import make_dir_link
from kiro_crew.memory_files import LocalMemoryFiles
from kiro_crew.platform.interfaces import MemoryRoots

_PREFIX = "\\\\?\\"


def _files(tmp_path: Path, *, store_name: str = "named", version: int = 2) -> LocalMemoryFiles:
    workspace = tmp_path / "ws"
    memory_dir = workspace / "memory"
    (memory_dir / "history").mkdir(parents=True)
    return LocalMemoryFiles(
        MemoryRoots(
            workspace=workspace,
            memory_dir=memory_dir,
            history_dir=memory_dir / "history",
            store_name=store_name,
            memory_version=version,
        )
    )


@pytest.fixture
def prefixed_root(monkeypatch):
    r"""Make ``realpath`` of the memory root come back with ``\\?\``, as on Windows."""
    real_realpath = os.path.realpath

    def install(files: LocalMemoryFiles) -> None:
        root = os.path.abspath(files._roots.memory_dir)

        def realpath(path, *args, **kwargs):
            resolved = real_realpath(path, *args, **kwargs)
            if os.path.abspath(path) == root:
                return _PREFIX + resolved
            return resolved

        monkeypatch.setattr(os.path, "realpath", realpath)

    return install


@pytest.mark.parametrize("version,store_name", [(2, "named"), (2, ""), (1, "named")])
def test_prefixed_root_reads_the_file(tmp_path, prefixed_root, version, store_name, caplog):
    files = _files(tmp_path, store_name=store_name, version=version)
    entry = files._roots.history_dir / "2026-12-08.md"
    entry.write_text("A day of work.", encoding="utf-8")
    prefixed_root(files)

    assert files._read_entry_bytes(entry) == b"A day of work."
    assert files.read_entry(entry, require_readable=True).content == "A day of work."
    assert "memory read refused" not in caplog.text


def test_plain_root_still_reads_the_file(tmp_path):
    files = _files(tmp_path)
    entry = files._roots.memory_dir / "preferences.md"
    entry.write_text("Keep drafts short.", encoding="utf-8")

    assert files.read_entry(entry, require_readable=True).content == "Keep drafts short."


def test_prefixed_root_still_refuses_a_file_outside_it(tmp_path, prefixed_root):
    files = _files(tmp_path)
    outside = tmp_path / "outside.md"
    outside.write_text("OUTSIDE_SECRET", encoding="utf-8")
    prefixed_root(files)
    path = files._roots.memory_dir / os.pardir / os.pardir / "outside.md"

    with pytest.raises(OSError, match="outside its expected bound path"):
        files._read_entry_bytes(path)
    with pytest.raises(OSError, match="Memory read refused"):
        files.read_entry(path, require_readable=True)


def test_prefixed_root_still_refuses_a_directory_link_below_it(tmp_path, prefixed_root):
    files = _files(tmp_path)
    memory_dir = files._roots.memory_dir
    (memory_dir / "real-sub").mkdir()
    (memory_dir / "real-sub" / "note.md").write_text("INSIDE_VIA_LINK", encoding="utf-8")
    make_dir_link(memory_dir / "alias", memory_dir / "real-sub")
    prefixed_root(files)

    with pytest.raises(OSError):
        files._read_entry_bytes(memory_dir / "alias" / "note.md")
    assert files.read_entry(memory_dir / "alias" / "note.md").content == ""
