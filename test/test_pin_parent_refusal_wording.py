"""``pin_parent``'s refusal names the open, not a write, for every kind of caller.

Readers (``read_file_pinned``), writers (``open_in_pinned_parent``) and removals
(``remove_tree_pinned``) all pin their parent through ``pin_parent``, which knows only
*what* the caller is after. A read refused because a directory on the way is not a
directory must not be told that a write was refused.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from kiro_crew import pinned_fs

pytestmark = pytest.mark.skipif(
    not pinned_fs.supports_pinned_walk(), reason="needs descriptor-relative opens"
)


def _a_file_where_a_directory_belongs(tmp_path: Path) -> Path:
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    return Path(os.path.realpath(blocker))


def _assert_refused_as_an_open(message: str, what: str) -> None:
    assert message.startswith(f"refusing to open the {what}: the directory 'blocker' ")
    assert "write" not in message


def test_a_read_through_a_non_directory_is_refused_as_an_open(tmp_path: Path) -> None:
    blocker = _a_file_where_a_directory_belongs(tmp_path)

    with pytest.raises(pinned_fs.PinnedPathRefusal) as refused:
        pinned_fs.read_file_pinned(
            blocker / "note", what="pod refusal note", refusal=pinned_fs.PinnedPathRefusal
        )

    _assert_refused_as_an_open(str(refused.value), "pod refusal note")


def test_a_write_through_a_non_directory_is_refused_as_an_open(tmp_path: Path) -> None:
    blocker = _a_file_where_a_directory_belongs(tmp_path)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)

    with pytest.raises(pinned_fs.PinnedPathRefusal) as refused:
        pinned_fs.open_in_pinned_parent(
            str(blocker), "log", flags=flags, mode=0o600, what="decision log"
        )

    _assert_refused_as_an_open(str(refused.value), "decision log")


def test_a_removal_through_a_non_directory_is_refused_as_an_open(tmp_path: Path) -> None:
    blocker = _a_file_where_a_directory_belongs(tmp_path)

    with pytest.raises(pinned_fs.PinnedPathRefusal) as refused:
        pinned_fs.remove_tree_pinned(
            str(blocker / "batch"), what="trash batch", approve=lambda _fd, _tree: None
        )

    _assert_refused_as_an_open(str(refused.value), "trash batch")
    assert blocker.read_text(encoding="utf-8") == "not a directory"
