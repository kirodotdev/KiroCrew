"""The gateway boot locks a Windows workspace root outside the profile owner-only.

The Windows calls are stubbed so the order and the skips are checked on any host:
owner check, then the inheritable owner-only lock. The scratch root's ancestor
writer check is never run for a workspace.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from pathlib import Path

import pytest

from kiro_crew import platform_compat, workspace_boot_wait
from kiro_crew.config import loader_locations, paths, workspace_root_lock


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[tuple[str, Path]]:
    seen: list[tuple[str, Path]] = []
    monkeypatch.setattr(workspace_root_lock.sys, "platform", "win32")
    profile = tmp_path / "profile"
    profile.mkdir()
    monkeypatch.setattr(workspace_root_lock.Path, "home", classmethod(lambda cls: profile))

    def owner(root: Path) -> str | None:
        seen.append(("owner", root))
        return None

    def lock(root: Path) -> None:
        seen.append(("lock", root))

    def writer(root: Path) -> str | None:
        seen.append(("writer", root))
        return "a foreign writer can replace it"

    monkeypatch.setattr(paths, "scratch_root_owner_refusal", owner)
    monkeypatch.setattr(platform_compat, "restrict_dir_to_owner", lock)
    monkeypatch.setattr(paths, "scratch_root_writer_refusal", writer)
    return seen


def test_a_relocated_root_is_owner_checked_then_locked(calls, tmp_path: Path) -> None:
    root = tmp_path / "D" / "kirocrew-workspace"
    root.mkdir(parents=True)

    assert workspace_root_lock.lock_relocated_workspace_root(root) is True

    assert calls == [("owner", root), ("lock", root)]


def test_a_root_under_a_foreign_writable_parent_is_locked(calls, tmp_path: Path) -> None:
    # The stubbed writer check would refuse; a workspace never runs it.
    root = tmp_path / "work" / "kirocrew-workspace"
    root.mkdir(parents=True)

    assert workspace_root_lock.lock_relocated_workspace_root(root) is True

    assert [step for step, _ in calls] == ["owner", "lock"]


@pytest.mark.parametrize(
    "reason", ["not owned by current user", "volume has no access control (FAT/exFAT)"]
)
def test_a_root_whose_owner_fails_the_check_is_not_locked_and_is_named(
    calls,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    reason: str,
) -> None:
    monkeypatch.setattr(paths, "scratch_root_owner_refusal", lambda r: reason)
    root = tmp_path / "theirs"
    root.mkdir()
    caplog.set_level(logging.WARNING, logger=workspace_root_lock.__name__)

    assert workspace_root_lock.lock_relocated_workspace_root(root) is False

    assert calls == []
    assert str(root) in caplog.text and reason in caplog.text


def test_a_drive_root_is_never_locked(calls, caplog: pytest.LogCaptureFixture) -> None:
    root = Path(Path.cwd().anchor)
    caplog.set_level(logging.WARNING, logger=workspace_root_lock.__name__)

    assert workspace_root_lock.lock_relocated_workspace_root(root) is False

    assert calls == []
    assert "drive root" in caplog.text


def test_a_lock_that_fails_is_named_not_raised(
    calls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    def fail(root: Path) -> None:
        raise OSError("owner-only DACL could not be applied")

    monkeypatch.setattr(platform_compat, "restrict_dir_to_owner", fail)
    caplog.set_level(logging.WARNING, logger=workspace_root_lock.__name__)

    assert workspace_root_lock.lock_relocated_workspace_root(tmp_path) is False

    assert "could not be applied" in caplog.text


def test_a_root_under_the_profile_is_left_alone(calls, tmp_path: Path) -> None:
    root = tmp_path / "profile" / "workplace" / "kirocrew-workspace"
    root.mkdir(parents=True)

    assert workspace_root_lock.lock_relocated_workspace_root(root) is False

    assert calls == []


def test_posix_is_left_alone(calls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(workspace_root_lock.sys, "platform", "linux")

    assert workspace_root_lock.lock_relocated_workspace_root(tmp_path) is False

    assert calls == []


def test_resolving_the_workspace_root_makes_no_acl_call(calls, tmp_path: Path) -> None:
    root = tmp_path / "elsewhere"

    loader_locations._resolve_workspace_root(root)

    assert calls == []


@pytest.mark.asyncio
async def test_the_boot_locks_the_resolved_root_off_the_event_loop(
    calls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "relocated"
    root.mkdir()
    loop_thread = threading.get_ident()
    locked_on: list[int] = []

    def lock(path: Path) -> None:
        locked_on.append(threading.get_ident())
        calls.append(("lock", path))

    monkeypatch.setattr(platform_compat, "restrict_dir_to_owner", lock)
    monkeypatch.setattr(loader_locations, "pending_saved_workspace_root", lambda: None)
    monkeypatch.setenv("KIROCREW_WORKSPACE", str(root))

    await asyncio.wait_for(workspace_boot_wait.wait_for_saved_workspace(), timeout=30)

    assert [step for step, _ in calls] == ["owner", "lock"]
    assert calls[-1][1] == root.resolve()
    assert locked_on and locked_on[0] != loop_thread
