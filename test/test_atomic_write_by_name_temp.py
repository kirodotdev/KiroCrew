"""The Windows by-name temp create retries a name collision only, and only so often.

CPython 3.12's ``tempfile.mkstemp`` retries a ``PermissionError`` on Windows for as
long as ``os.access(dir, os.W_OK)`` is true, which a Low-integrity sandboxed process
writing ``%USERPROFILE%`` meets, so an MCP server start would spin at full CPU on the
recovery-breadcrumb write. ``atomic_write`` stages through its own bounded
``O_EXCL`` loop on Windows instead. These tests drive that loop on any OS.
"""

from __future__ import annotations

import errno
import os
import tempfile
import types
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import agents_janitor
from kiro_crew import atomic_write as aw
from kiro_crew import platform_compat
from kiro_crew.session_staging_sweep import is_staging_temp_name


class _OsWithOpen(types.ModuleType):
    """``os`` as ``atomic_write`` sees it, with ``open`` replaced."""

    def __init__(self, fake_open: Any) -> None:
        super().__init__("os")
        self.open = fake_open

    def __getattr__(self, name: str) -> Any:
        return getattr(os, name)


def _counting_open(monkeypatch: pytest.MonkeyPatch, fail: Any, folder: Path) -> list[str]:
    """Call *fail(n)* for ``atomic_write``'s n-th create in *folder*; return the names.

    Only ``atomic_write``'s own ``os`` is replaced, and only opens inside *folder*
    are counted, so another thread's write is neither counted nor failed.
    """
    tried: list[str] = []
    real_open = os.open

    def fake_open(name: str, flags: int, mode: int = 0o777, **kwargs: Any) -> int:
        if Path(name).parent == folder:
            tried.append(name)
            fail(len(tried))
        return real_open(name, flags, mode, **kwargs)

    monkeypatch.setattr(aw, "os", _OsWithOpen(fake_open))
    return tried


def _refuse(_n: int) -> None:
    raise PermissionError(errno.EACCES, "access denied")


def test_a_refused_create_raises_after_one_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tried = _counting_open(monkeypatch, _refuse, tmp_path)

    with pytest.raises(PermissionError):
        aw._mkstemp_by_name(str(tmp_path))
    assert len(tried) == 1
    assert list(tmp_path.iterdir()) == []


def test_a_name_collision_retries_with_a_new_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    collisions = 3

    def collide(n: int) -> None:
        if n <= collisions:
            raise FileExistsError(errno.EEXIST, "exists")

    tried = _counting_open(monkeypatch, collide, tmp_path)

    fd, name = aw._mkstemp_by_name(str(tmp_path))
    os.close(fd)
    assert len(tried) == collisions + 1
    assert Path(name).parent == tmp_path
    assert Path(name).is_file()
    # The crash-residue sweepers recognise exactly mkstemp's name shape.
    leaf = Path(name).name
    assert is_staging_temp_name(leaf)
    assert any(p.fullmatch(leaf) for p in agents_janitor._TEMP_PATTERNS)


def test_collisions_stop_at_the_attempt_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def collide(_n: int) -> None:
        raise FileExistsError(errno.EEXIST, "exists")

    tried = _counting_open(monkeypatch, collide, tmp_path)

    with pytest.raises(FileExistsError):
        aw._mkstemp_by_name(str(tmp_path))
    assert len(tried) == aw._PINNED_TMP_MAX_ATTEMPTS


def test_windows_stages_through_the_bounded_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_mkstemp(*_a: Any, **_kw: Any) -> Any:
        raise AssertionError("tempfile.mkstemp is not used for a by-name temp on Windows")

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(tempfile, "mkstemp", no_mkstemp)
    target = tmp_path / "out.txt"

    aw.atomic_write(target, "hello")

    assert target.read_text(encoding="utf-8") == "hello"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["out.txt"]


def test_windows_raises_a_refused_staging_create(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The breadcrumb's shape: a folder the process may not write fails fast, untouched."""
    target = tmp_path / "out.txt"
    target.write_text("before", encoding="utf-8")
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    tried = _counting_open(monkeypatch, _refuse, tmp_path)

    with pytest.raises(PermissionError):
        aw.atomic_write(target, "after")

    assert len(tried) == 1
    assert target.read_text(encoding="utf-8") == "before"
