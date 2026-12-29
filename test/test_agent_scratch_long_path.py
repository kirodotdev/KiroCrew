"""The quarantine sweep skips an entry whose path Windows calls too long.

On Windows ``os.lstat`` and ``os.scandir`` raise ``ValueError`` (not ``OSError``)
for a path over 32,767 characters. ``_strip_regenerable`` promises that each entry
fails open, so such an entry is skipped and the rest of the tree is still stripped
The expiry's newest-mtime walk reads such a tree as active, as it does on
an ``OSError``. The test raises that ``ValueError`` for one path, the way Windows does.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import agent_scratch as sc


def _tree(tmp_path: Path) -> Path:
    tree = tmp_path / "tree"
    for name in ("a-long", "b-work", "c-work"):
        (tree / name / "node_modules" / "pkg").mkdir(parents=True)
        (tree / name / "node_modules" / "pkg" / "index.js").write_text("x", encoding="utf-8")
        (tree / name / "src.py").write_text("x", encoding="utf-8")
    return tree


def _too_long(monkeypatch: pytest.MonkeyPatch, call: str, bad: Path) -> None:
    real = getattr(os, call)

    def fake(path: Any, *args: Any, **kwargs: Any) -> Any:
        if not isinstance(path, int) and Path(os.fspath(path)) == bad:
            raise ValueError(f"{call}: path too long for Windows")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, call, fake)


@pytest.mark.parametrize(
    ("call", "bad"),
    [
        ("lstat", "a-long"),
        ("scandir", "a-long"),
        # Read while judging the entry, below a path that lstat could still read.
        ("lstat", "a-long/pyvenv.cfg"),
    ],
)
def test_a_too_long_entry_is_skipped_and_the_rest_is_stripped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, call: str, bad: str
) -> None:
    tree = _tree(tmp_path)
    with monkeypatch.context() as patch:
        _too_long(patch, call, tree / bad)
        try:
            sc._strip_regenerable(tree)
        except ValueError as exc:
            pytest.fail(f"the too-long entry stopped the strip: {exc}")
    for name in ("b-work", "c-work"):
        assert not (tree / name / "node_modules").exists()
        assert (tree / name / "src.py").is_file()
    assert (tree / "a-long" / "src.py").is_file()


def test_a_too_long_entry_reads_the_tree_as_active(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The quarantine expiry reads a tree's newest mtime first; an unreadable entry
    # gives the fallback (active now), as an OSError does, instead of stopping it.
    tree = _tree(tmp_path)
    with monkeypatch.context() as patch:
        _too_long(patch, "lstat", tree / "a-long" / "src.py")
        try:
            newest = sc._tree_newest_mtime(tree, fallback=123.0)
        except ValueError as exc:
            pytest.fail(f"the too-long entry stopped the mtime walk: {exc}")
    assert newest == 123.0
