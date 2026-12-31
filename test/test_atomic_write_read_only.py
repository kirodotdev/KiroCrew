"""A replace over a destination with the Windows read-only attribute.

Windows refuses ``os.replace`` over a read-only file with ``WinError 5``, and the
sharing-window retry cannot clear that, so the write slept through its budget and
failed. ``_read_only_refusal`` makes ``os.replace`` refuse the same way on any OS
while the destination lacks ``S_IWRITE``, which is how Windows reports the
attribute in ``st_mode``. The last test runs the real OS behaviour on Windows.
"""

from __future__ import annotations

import os
import stat
import sys

import pytest

from kiro_crew import atomic_write as aw
from kiro_crew import platform_compat


@pytest.fixture(autouse=True)
def _no_backoff_sleep(_floor_monkeypatch):
    """Keep the bounded retry loop instant; attempt COUNT is what these pin."""
    _floor_monkeypatch.setattr(aw, "_REPLACE_BACKOFF_SECONDS", 0)
    _floor_monkeypatch.setattr(aw, "_REPLACE_BUDGET_MIN_BACKOFF_SECONDS", 0)
    _floor_monkeypatch.setattr(aw, "_REPLACE_BUDGET_MAX_BACKOFF_SECONDS", 0)


def _read_only(path) -> None:
    path.write_text("old", encoding="utf-8")
    os.chmod(path, stat.S_IREAD)


def _writable(path) -> bool:
    return bool(os.stat(path).st_mode & stat.S_IWRITE)


def _replaces(call, *args, **kwargs) -> None:
    """Run the write; a refusal over the read-only file is the bug, so it fails the test."""
    try:
        call(*args, **kwargs)
    except PermissionError as exc:
        pytest.fail(f"the replace was refused over a read-only destination: {exc}")


def _read_only_refusal(monkeypatch, name: str) -> dict[str, int]:
    """``os.replace`` and ``os.rename`` refuse a read-only *name* the way Windows does."""
    calls = {"n": 0}
    real_replace, real_rename = os.replace, os.rename

    def _guard(real):
        def _call(src, dst, *args, **kwargs):
            if os.path.basename(str(dst)) == name:
                calls["n"] += 1
                if os.path.exists(dst) and not _writable(dst):
                    raise PermissionError(13, "Access is denied", str(dst))
            return real(src, dst, *args, **kwargs)

        return _call

    monkeypatch.setattr(aw.os, "replace", _guard(real_replace))
    monkeypatch.setattr(aw.os, "rename", _guard(real_rename))
    return calls


def test_atomic_write_replaces_a_read_only_destination_on_windows(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    target = tmp_path / "installed.json"
    _read_only(target)
    calls = _read_only_refusal(monkeypatch, "installed.json")

    with caplog.at_level("INFO", logger=aw.logger.name):
        _replaces(aw.atomic_write, target, "new")

    # The clear is logged, but never with the path: a path can name a secret.
    cleared = [r for r in caplog.records if "read-only attribute" in r.getMessage()]
    assert cleared
    assert all("installed.json" not in r.getMessage() for r in caplog.records)

    assert target.read_text(encoding="utf-8") == "new"
    # One refused attempt, then the attribute is cleared and the next lands.
    assert calls["n"] == 2
    assert sorted(p.name for p in tmp_path.iterdir()) == ["installed.json"]


def test_the_budget_arm_replaces_a_read_only_destination(tmp_path, monkeypatch):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    target = tmp_path / "t.jsonl"
    _read_only(target)
    staged = tmp_path / "staged"
    staged.write_text("new", encoding="utf-8")
    calls = _read_only_refusal(monkeypatch, "t.jsonl")

    # A zero budget: the cleared attribute is retried at once, not after the budget.
    _replaces(aw.replace_with_retry, staged, target, budget_s=0)

    assert target.read_text(encoding="utf-8") == "new"
    assert calls["n"] == 2


def test_a_no_overwrite_rename_leaves_the_attribute_alone(tmp_path, monkeypatch):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    target = tmp_path / "b.md"
    _read_only(target)
    (tmp_path / "a.md").write_text("note", encoding="utf-8")
    _read_only_refusal(monkeypatch, "b.md")

    with pytest.raises(PermissionError):
        aw.rename_with_retry(tmp_path / "a.md", target)

    assert not _writable(target)
    assert target.read_text(encoding="utf-8") == "old"


def test_posix_never_clears_the_attribute(tmp_path, monkeypatch):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    target = tmp_path / "x.json"
    _read_only(target)
    staged = tmp_path / "staged"
    staged.write_text("new", encoding="utf-8")
    _read_only_refusal(monkeypatch, "x.json")

    with pytest.raises(PermissionError):
        aw.replace_with_retry(staged, target)

    assert not _writable(target)


@pytest.mark.skipif(sys.platform != "win32", reason="the read-only attribute is Windows-only")
def test_real_windows_atomic_write_over_a_read_only_file(tmp_path):
    target = tmp_path / "installed.json"
    _read_only(target)

    _replaces(aw.atomic_write, target, "new")

    assert target.read_text(encoding="utf-8") == "new"
