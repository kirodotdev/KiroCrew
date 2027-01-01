"""The plugin tree digest looks at each entry once and never follows a link.

``plugin_import_checks._row`` reads a file only through a descriptor opened without
following a link at its name, and only while that descriptor is the entry its one
``lstat`` saw. An entry replaced between the look and the read is refused, so the
digest never holds bytes from somewhere else under that entry's name.
"""

from __future__ import annotations

import stat
import types
from pathlib import Path

import pytest

from kiro_crew.apps import checked_manifest, plugin_import_checks
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.platform_compat import IS_WINDOWS


def _replace_with_other_file(root: Path, outside: Path) -> None:
    for path in [p for p in root.rglob("*") if p.is_file() and not p.is_symlink()]:
        fresh = path.with_name(path.name + ".new")
        fresh.write_text("other bytes\n", encoding="utf-8")
        replace_with_retry(fresh, path)


def _replace_with_link(root: Path, outside: Path) -> None:
    for path in [p for p in root.rglob("*") if p.is_file() and not p.is_symlink()]:
        path.unlink()
        path.symlink_to(outside)


@pytest.mark.parametrize(
    "swap",
    [
        _replace_with_other_file,
        pytest.param(
            _replace_with_link,
            marks=pytest.mark.skipif(IS_WINDOWS, reason="a file symlink needs a privilege there"),
        ),
    ],
)
def test_a_file_replaced_between_the_look_and_the_read_is_refused(tmp_path, monkeypatch, swap):
    root = tmp_path / "tree"
    root.mkdir()
    (root / "SKILL.md").write_text("the previewed skill\n", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("bytes from outside the tree\n", encoding="utf-8")
    swapped: list[bool] = []

    def is_regular_then_swap(mode: int) -> bool:
        # Called right after the entry's look and before its read, in the old code
        # and the new: the swap lands in the window between the two.
        if not swapped:
            swapped.append(True)
            swap(root, outside)
        return stat.S_ISREG(mode)

    proxy = types.SimpleNamespace(**{n: getattr(stat, n) for n in dir(stat) if n.isupper()})
    proxy.S_ISREG = is_regular_then_swap
    monkeypatch.setattr(plugin_import_checks, "stat", proxy)
    with pytest.raises(OSError):
        plugin_import_checks.tree_digest(root)
    assert swapped


def test_an_installed_copy_that_cannot_be_read_whole_counts_as_changed(tmp_path, monkeypatch):
    # A copy whose entry changed while it was read is not the checked tree: the
    # install answers changed_since_preview rather than an error.
    def changed_while_read(_root: Path) -> str:
        raise OSError("an entry changed between its look and its read")

    monkeypatch.setattr(plugin_import_checks, "install_digest", changed_while_read)
    assert checked_manifest.copied_tree_changed(tmp_path, "0" * 64) is True
