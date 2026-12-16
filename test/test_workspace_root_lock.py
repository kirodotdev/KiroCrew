"""A Windows workspace root outside the profile is locked owner-only, or refused.

The Windows calls are stubbed so the order and the refusals are checked on any
host: owner check, then the inheritable owner-only lock, then the writer check.
"""

from __future__ import annotations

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
        return None

    monkeypatch.setattr(paths, "scratch_root_owner_refusal", owner)
    monkeypatch.setattr(platform_compat, "restrict_dir_to_owner", lock)
    monkeypatch.setattr(paths, "scratch_root_writer_refusal", writer)
    return seen


def test_a_new_relocated_root_is_locked_then_writer_checked(calls, tmp_path: Path) -> None:
    root = tmp_path / "D" / "kirocrew-workspace"

    loader._resolve_workspace_root(root)

    assert [step for step, _ in calls] == ["owner", "lock", "writer"]
    assert all(p == root for _, p in calls)


def test_an_existing_relocated_root_is_locked_too(calls, tmp_path: Path) -> None:
    root = tmp_path / "existing"
    root.mkdir()

    loader._resolve_workspace_root(root)

    assert [step for step, _ in calls] == ["owner", "lock", "writer"]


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


def test_a_writer_left_after_the_lock_is_refused(
    calls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        paths, "scratch_root_writer_refusal", lambda r: "a foreign writer can replace it"
    )
    root = tmp_path / "shared" / "ws"

    with pytest.raises(PermissionError) as caught:
        loader._resolve_workspace_root(root)

    assert str(root) in str(caught.value)
    assert "a foreign writer can replace it" in str(caught.value)
    assert [step for step, _ in calls] == ["owner", "lock"]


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
