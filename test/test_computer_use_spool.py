"""The screenshot spool's ownership rule (``computer_use.spool``), read directly."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from kiro_crew import platform_compat
from kiro_crew.computer_use import spool

posix_modes = pytest.mark.skipif(
    not platform_compat.IS_POSIX, reason="POSIX permission bits decide these answers"
)


def test_a_real_folder_this_user_owns_is_a_spool(tmp_path: Path) -> None:
    assert spool.owned_real_dir(os.lstat(tmp_path))


def test_a_file_is_not_a_spool(tmp_path: Path) -> None:
    f = tmp_path / "f"
    f.write_text("", encoding="utf-8")
    assert not spool.owned_real_dir(os.lstat(f))


def test_a_missing_folder_is_neither_private_nor_held(tmp_path: Path) -> None:
    missing = str(tmp_path / "missing")
    assert not spool.private_dir(missing)
    if platform_compat.IS_POSIX:
        assert not spool.entries_held(missing)


@posix_modes
@pytest.mark.parametrize(
    ("mode", "private", "held"),
    [
        (0o700, True, True),
        (0o770, False, False),
        (0o777, False, False),
        (0o1777, False, True),
    ],
)
def test_the_folder_mode_decides_private_and_held(
    tmp_path: Path, mode: int, private: bool, held: bool
) -> None:
    folder = tmp_path / "parent"
    folder.mkdir()
    # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions -- the mode is the fixture under test
    folder.chmod(mode)
    try:
        assert stat.S_IMODE(os.stat(folder).st_mode) == mode
        assert spool.private_dir(str(folder)) is private
        assert spool.entries_held(str(folder)) is held
    finally:
        folder.chmod(0o700)


def test_off_posix_every_existing_entry_is_held(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(platform_compat, "IS_POSIX", False)
    assert spool.entries_held(str(tmp_path / "missing"))
