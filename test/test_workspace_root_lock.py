"""A Windows workspace root outside the profile is locked owner-only, or refused.

The Windows calls are stubbed so the order and the refusals are checked on any
host: owner check, then the inheritable owner-only lock. The scratch root's
ancestor writer check is never run for a workspace.
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path

import pytest

from kiro_crew import platform_compat
from kiro_crew.config import loader, loader_locations, paths, workspace_root_lock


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
    monkeypatch.setattr(workspace_root_lock, "_locked_roots", set())
    return seen


def test_a_new_relocated_root_is_owner_checked_then_locked(calls, tmp_path: Path) -> None:
    root = tmp_path / "D" / "kirocrew-workspace"

    loader._resolve_workspace_root(root)

    assert [step for step, _ in calls] == ["owner", "lock"]
    assert all(p == root for _, p in calls)


def test_an_existing_relocated_root_is_locked_too(calls, tmp_path: Path) -> None:
    root = tmp_path / "existing"
    root.mkdir()

    loader._resolve_workspace_root(root)

    assert [step for step, _ in calls] == ["owner", "lock"]


def test_a_foreign_owner_is_refused_before_any_lock(
    calls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(paths, "scratch_root_owner_refusal", lambda r: "not owned by current user")
    root = tmp_path / "theirs"

    with pytest.raises(PermissionError) as caught:
        loader._resolve_workspace_root(root)

    assert caught.value.filename == str(root)
    assert "not owned by current user" in str(caught.value)
    assert calls == []


def test_a_root_under_a_foreign_writable_parent_is_locked_not_refused(
    calls, tmp_path: Path
) -> None:
    # The stubbed writer check would refuse; a workspace never runs it.
    root = tmp_path / "work" / "kirocrew-workspace"

    loader._resolve_workspace_root(root)

    assert [step for step, _ in calls] == ["owner", "lock"]


def test_a_drive_root_is_refused_before_any_lock(calls) -> None:
    root = Path(Path.cwd().anchor)

    with pytest.raises(PermissionError) as caught:
        workspace_root_lock.lock_relocated_workspace_root(root)

    assert caught.value.filename == str(root)
    assert "drive root" in str(caught.value)
    assert calls == []


def test_a_root_under_the_profile_is_left_alone(calls, tmp_path: Path) -> None:
    loader._resolve_workspace_root(tmp_path / "profile" / "workplace" / "kirocrew-workspace")

    assert calls == []


def test_a_resolve_without_create_is_left_alone(calls, tmp_path: Path) -> None:
    loader._resolve_workspace_root(tmp_path / "elsewhere", create=False)

    assert calls == []


def test_posix_is_left_alone(calls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(workspace_root_lock.sys, "platform", "linux")

    loader._resolve_workspace_root(tmp_path / "elsewhere")

    assert calls == []


def test_a_refused_saved_root_falls_back_to_the_default(
    calls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(paths, "scratch_root_owner_refusal", lambda r: "not owned by current user")
    saved = tmp_path / "theirs"
    default_base = tmp_path / "profile" / "workplace"
    monkeypatch.delenv("KIROCREW_WORKSPACE", raising=False)
    monkeypatch.setattr(loader_locations, "_read_saved_workspace_dir", lambda f: str(saved))
    monkeypatch.setattr(loader_locations, "_default_workspace_base", lambda: default_base)

    root = loader.workspace_root()

    assert root == Path(str(default_base / paths._WORKSPACE_DIR_NAME)).resolve()


def test_a_refused_new_saved_root_is_not_waited_for(
    calls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(paths, "scratch_root_owner_refusal", lambda r: "not owned by current user")
    saved = tmp_path / "theirs"
    monkeypatch.delenv("KIROCREW_WORKSPACE", raising=False)
    monkeypatch.setattr(loader_locations, "_read_saved_workspace_dir", lambda f: str(saved))

    assert loader_locations.pending_saved_workspace_root() is None


@pytest.mark.asyncio
async def test_the_boot_runs_the_first_resolve_off_the_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew import workspace_boot_wait

    loop_thread = threading.get_ident()
    resolved_on: list[int] = []
    monkeypatch.setattr(loader_locations, "pending_saved_workspace_root", lambda: None)
    monkeypatch.setattr(
        loader_locations, "workspace_root", lambda: resolved_on.append(threading.get_ident())
    )

    await asyncio.wait_for(workspace_boot_wait.wait_for_saved_workspace(), timeout=30)

    assert len(resolved_on) == 1
    assert resolved_on[0] != loop_thread


def test_a_root_with_no_readable_access_list_is_refused(
    calls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # FAT/exFAT, or an NTFS descriptor this account cannot read: fail-closed.
    no_acl = "volume has no access control (FAT/exFAT)"
    monkeypatch.setattr(paths, "scratch_root_owner_refusal", lambda r: no_acl)
    root = tmp_path / "exfat" / "ws"

    with pytest.raises(PermissionError) as caught:
        loader._resolve_workspace_root(root)

    assert no_acl in str(caught.value)
    assert calls == []


@pytest.mark.asyncio
async def test_on_the_event_loop_an_unchecked_root_is_refused_and_checked_in_a_thread(
    calls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    release = threading.Event()
    done = threading.Event()
    checked_on: list[int] = []

    def slow_owner(root: Path) -> str | None:
        checked_on.append(threading.get_ident())
        assert release.wait(timeout=30)
        return None

    def lock(root: Path) -> None:
        done.set()

    monkeypatch.setattr(paths, "scratch_root_owner_refusal", slow_owner)
    monkeypatch.setattr(platform_compat, "restrict_dir_to_owner", lock)
    root = tmp_path / "populated"

    # Refused while the owner check is still held open by ``release``.
    with pytest.raises(PermissionError) as caught:
        loader._resolve_workspace_root(root)
    release.set()

    assert "not owner-only yet" in str(caught.value)
    assert done.wait(timeout=30)
    assert checked_on and checked_on[0] != threading.get_ident()


@pytest.mark.asyncio
async def test_on_the_event_loop_a_locked_root_is_used_with_no_acl_call(
    calls, tmp_path: Path
) -> None:
    root = tmp_path / "locked"
    await asyncio.to_thread(loader._resolve_workspace_root, root)
    assert [step for step, _ in calls] == ["owner", "lock"]

    assert loader._resolve_workspace_root(root) == root.resolve()

    assert [step for step, _ in calls] == ["owner", "lock"]


def test_a_root_refused_after_an_earlier_lock_is_refused_again(
    calls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "swapped"
    loader._resolve_workspace_root(root)
    monkeypatch.setattr(paths, "scratch_root_owner_refusal", lambda r: "not owned by current user")

    with pytest.raises(PermissionError):
        loader._resolve_workspace_root(root)

    assert workspace_root_lock._locked_roots == set()
