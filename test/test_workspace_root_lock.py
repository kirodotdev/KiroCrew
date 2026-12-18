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

    def lock(root: Path, *, force: bool = False) -> None:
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
    caplog.set_level(logging.WARNING, logger="kiro_crew.config.loader")

    assert workspace_root_lock.lock_relocated_workspace_root(root) is False

    assert calls == []
    assert str(root) in caplog.text and reason in caplog.text


def test_a_drive_root_is_never_locked(calls, caplog: pytest.LogCaptureFixture) -> None:
    root = Path(Path.cwd().anchor)
    caplog.set_level(logging.WARNING, logger="kiro_crew.config.loader")

    assert workspace_root_lock.lock_relocated_workspace_root(root) is False

    assert calls == []
    assert "drive root" in caplog.text


def test_a_lock_that_fails_is_named_not_raised(
    calls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    def fail(root: Path, *, force: bool = False) -> None:
        raise OSError("owner-only DACL could not be applied")

    monkeypatch.setattr(platform_compat, "restrict_dir_to_owner", fail)
    caplog.set_level(logging.WARNING, logger="kiro_crew.config.loader")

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

    def lock(path: Path, *, force: bool = False) -> None:
        locked_on.append(threading.get_ident())
        calls.append(("lock", path))

    monkeypatch.setattr(platform_compat, "restrict_dir_to_owner", lock)
    monkeypatch.setattr(loader_locations, "pending_saved_workspace_root", lambda: None)
    monkeypatch.setenv("KIROCREW_WORKSPACE", str(root))

    await asyncio.wait_for(workspace_boot_wait.wait_for_saved_workspace(), timeout=30)

    assert [step for step, _ in calls] == ["owner", "lock"]
    assert calls[-1][1] == root.resolve()
    assert locked_on and locked_on[0] != loop_thread


def _record_forces(monkeypatch: pytest.MonkeyPatch, calls: list) -> list[bool]:
    forces: list[bool] = []

    def lock(root: Path, *, force: bool = False) -> None:
        forces.append(force)
        calls.append(("lock", root))

    monkeypatch.setattr(platform_compat, "restrict_dir_to_owner", lock)
    return forces


def test_the_first_lock_writes_in_full_and_a_finished_one_is_recorded(
    calls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    forces = _record_forces(monkeypatch, calls)
    root = tmp_path / "relocated"
    root.mkdir()

    assert workspace_root_lock.lock_relocated_workspace_root(root) is True
    assert workspace_root_lock.lock_relocated_workspace_root(root) is True

    # The second boot trusts the root's own DACL only because the first finished.
    assert forces == [True, False]


class _ProcessEnded(BaseException):
    """Stands in for the gateway ending inside the propagation (a kill, a logoff)."""


def test_a_first_lock_the_process_did_not_finish_is_written_in_full_next_boot(
    calls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "relocated"
    root.mkdir()
    (root / "session-a").mkdir()

    def ended(path: Path, *, force: bool = False) -> None:
        raise _ProcessEnded

    monkeypatch.setattr(platform_compat, "restrict_dir_to_owner", ended)
    with pytest.raises(_ProcessEnded):
        workspace_root_lock.lock_relocated_workspace_root(root)

    forces = _record_forces(monkeypatch, calls)
    assert workspace_root_lock.first_lock_is_long(root) is True
    assert workspace_root_lock.lock_relocated_workspace_root(root) is True

    assert forces == [True]
    assert workspace_root_lock.first_lock_is_long(root) is False


def test_only_an_unrecorded_root_that_holds_files_is_a_long_first_lock(
    calls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _record_forces(monkeypatch, calls)
    empty = tmp_path / "empty"
    empty.mkdir()
    populated = tmp_path / "populated"
    populated.mkdir()
    (populated / "file.txt").write_text("x", encoding="utf-8")

    assert workspace_root_lock.first_lock_is_long(tmp_path / "missing") is False
    assert workspace_root_lock.first_lock_is_long(empty) is False
    assert workspace_root_lock.first_lock_is_long(populated) is True
    workspace_root_lock.lock_relocated_workspace_root(populated)
    assert workspace_root_lock.first_lock_is_long(populated) is False


@pytest.mark.asyncio
async def test_the_boot_does_not_wait_for_the_first_lock_of_a_populated_root(
    calls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "relocated"
    root.mkdir()
    (root / "session-a").mkdir()
    release = threading.Event()

    def slow_lock(path: Path, *, force: bool = False) -> None:
        assert release.wait(timeout=30), "the test never released the held lock"
        calls.append(("lock", path))

    monkeypatch.setattr(platform_compat, "restrict_dir_to_owner", slow_lock)
    monkeypatch.setattr(loader_locations, "pending_saved_workspace_root", lambda: None)
    monkeypatch.setenv("KIROCREW_WORKSPACE", str(root))

    try:
        # Returns while the propagation is still held: readiness does not wait for it.
        await asyncio.wait_for(workspace_boot_wait.wait_for_saved_workspace(), timeout=10)
        assert ("lock", root.resolve()) not in calls
        assert len(workspace_boot_wait._LONG_LOCKS) == 1
    finally:
        release.set()
    pending = list(workspace_boot_wait._LONG_LOCKS)
    await asyncio.wait_for(asyncio.gather(*pending), timeout=30)

    assert calls[-1] == ("lock", root.resolve())
    assert workspace_root_lock.first_lock_is_long(root.resolve()) is False


@pytest.mark.asyncio
async def test_posix_boot_starts_no_lock_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(workspace_root_lock.sys, "platform", "linux")

    def no_thread(*args: object, **kwargs: object) -> None:
        raise AssertionError("a POSIX boot must not start the lock's worker thread")

    monkeypatch.setattr(workspace_boot_wait.asyncio, "to_thread", no_thread)

    await asyncio.wait_for(workspace_boot_wait.lock_workspace_root_off_loop(), timeout=10)
