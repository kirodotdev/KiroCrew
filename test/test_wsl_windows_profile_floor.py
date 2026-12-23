"""On a WSL host the Windows profiles under ``/mnt/c/Users`` get the read+write floor.

WSL mounts the Windows drive through DrvFs with the Windows user's access, so the
Windows profile's credential stores, and a native install's data home, are files a
Linux process can open. The agent's file-tool gates refuse the read+write floor's
entries, and the publish artifacts beside the data-home leaves, under each such profile
as under ``$HOME``; a write-only row and every other file there are unchanged, and so is
the credential mask an enforced harness gets.
The users folder is a temporary tree here and WSL is reported by patching
``sandbox_probe.is_wsl``, the one probe the anchor asks.
"""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

import pytest

from kiro_crew import sandbox_probe, security
from kiro_crew.security import paths as security_paths
from kiro_crew.security import paths_targets
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="WSL paths are POSIX")


def _wsl_profile(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, wsl: bool = True) -> Path:
    """A users folder holding one profile, a link and a file; the host reads as WSL."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    users = tmp_path / "Users"
    profile = users / "dev"
    (profile / "Projects").mkdir(parents=True)
    os.symlink(profile, users / "All Users")
    (users / "desktop.ini").write_text("", encoding="utf-8")
    monkeypatch.setattr(sandbox_probe, "is_wsl", lambda: wsl)
    # Through the facade, which reaches the owner that holds the name.
    monkeypatch.setattr(security_paths, "_WSL_WINDOWS_USERS", str(users), raising=False)
    security._home_targets_cache.clear()
    return profile


@pytest.mark.parametrize(
    "leaf",
    [
        ".aws/credentials",
        ".ssh/id_ed25519",
        ".AWS/Credentials",
        ".kiro/crew/.env",
        ".kiro/crew/.local_secret",
        ".kiro/crew/denied_commands.json",
    ],
)
def test_the_floor_refuses_a_windows_profile_credential_or_data_home_leaf(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, leaf: str
) -> None:
    profile = _wsl_profile(monkeypatch, tmp_path)
    path = str(profile / leaf)
    assert security.sensitive_path_refusal(path) is not None
    assert security.is_sensitive_write_path(path) is True
    # The same file through the link resolves to the profile and is refused too.
    assert security.sensitive_path_refusal(str(profile.parent / "All Users" / leaf)) is not None
    # A project file and a write-only row stay open: only floor entries are anchored.
    project = str(profile / "Projects" / "notes.txt")
    assert security.sensitive_path_refusal(project) is None
    assert security.is_sensitive_write_path(project) is False
    assert security.is_sensitive_write_path(str(profile / ".kiro/crew/config.json")) is False


def test_a_publish_artifact_beside_a_windows_profile_data_home_leaf_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = _wsl_profile(monkeypatch, tmp_path)
    # The temp an atomic write stages beside a data-home leaf, as under ``$HOME``.
    temp = str(profile / ".kiro" / "crew" / "tmpab12cd34.tmp")
    assert security.sensitive_path_refusal(temp) is not None
    assert security.is_sensitive_write_path(temp) is True
    # The rule stays a direct child of an artifact parent with an artifact suffix.
    for path in (str(profile / "Projects" / "build.tmp"), str(profile / ".kiro" / "crew.tmp")):
        assert security.sensitive_path_refusal(path) is None
        assert security.is_sensitive_write_path(path) is False


def test_a_store_linked_inside_a_windows_profile_is_refused_by_its_real_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = _wsl_profile(monkeypatch, tmp_path)
    store = profile / "dotfiles" / "aws"
    store.mkdir(parents=True)
    (store / "credentials").write_text("", encoding="utf-8")
    os.symlink(store, profile / ".aws")
    # A caller that checks the realpath sees the store; the link spelling stays refused.
    for path in (str(store / "credentials"), str(profile / ".aws" / "credentials")):
        assert security.sensitive_path_refusal(path) is not None
        assert security.is_sensitive_write_path(path) is True


def test_the_probe_lists_folders_and_links_to_folders_on_wsl_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = _wsl_profile(monkeypatch, tmp_path)
    # A link to a folder is listed; the file and a link that does not reach a folder are
    # no profile, one through a missing name and ``..`` included.
    os.symlink(tmp_path / "gone", profile.parent / "broken")
    os.symlink(os.path.join(tmp_path, "gone", "..", "home"), profile.parent / "stale")
    link = str(profile.parent / "All Users")
    # Each profile comes with the folder it resolves to.
    pair = (str(profile), str(profile))
    assert security_paths._wsl_windows_profiles() == ((link, str(profile)), pair)
    monkeypatch.setattr(sandbox_probe, "is_wsl", lambda: False)
    assert security_paths._wsl_windows_profiles() == ()


def test_a_profile_that_is_a_junction_gets_the_floor(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = _wsl_profile(monkeypatch, tmp_path)
    # DrvFs reports an NTFS junction as a link; its target lies outside the users folder.
    moved = tmp_path / "profiles" / "alice"
    moved.mkdir(parents=True)
    os.symlink(moved, profile.parent / "alice")
    security._home_targets_cache.clear()
    for path in (profile.parent / "alice" / ".aws/credentials", moved / ".aws/credentials"):
        assert security.sensitive_path_refusal(str(path)) is not None
        assert security.is_sensitive_write_path(str(path)) is True
    assert security.sensitive_path_refusal(str(profile / ".aws/credentials")) is not None


def test_a_profile_link_is_resolved_once_and_pins_no_expiry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = _wsl_profile(monkeypatch, tmp_path)
    link = str(profile.parent / "All Users")
    asked: list[str] = []
    resolve = security_paths._realpaths_or_none

    def _recorded(paths: list[str]) -> list[str | None]:
        asked.extend(paths)
        return resolve(paths)

    monkeypatch.setattr(security_paths, "_realpaths_or_none", _recorded)
    floor = list(paths_targets._SENSITIVE_HOME_DIRS)
    on = paths_targets._home_dir_targets_uncached(floor)
    # The build resolves no entry through the link, so the link pins no expiry.
    assert not [p for p in asked if p.startswith(link + os.sep)]
    monkeypatch.setattr(sandbox_probe, "is_wsl", lambda: False)
    off = paths_targets._home_dir_targets_uncached(floor)
    assert on.resolution_differed is off.resolution_differed
    # Both spellings of a profile entry stay in the set.
    for root in (link, str(profile)):
        assert os.path.join(root, ".aws").casefold() in on


def test_a_users_folder_that_cannot_be_read_is_read_again_later(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _wsl_profile(monkeypatch, tmp_path)
    later = tmp_path / "Later"
    monkeypatch.setattr(security_paths, "_WSL_WINDOWS_USERS", str(later), raising=False)
    assert security_paths._wsl_windows_profiles() == ()
    (later / "dev").mkdir(parents=True)
    assert security_paths._wsl_windows_profiles() == ((str(later / "dev"), str(later / "dev")),)


def test_a_profile_created_after_a_build_is_refused_by_the_next_build(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = _wsl_profile(monkeypatch, tmp_path)
    path = str(profile.parent / "newcomer" / ".aws" / "credentials")
    assert security.sensitive_path_refusal(path) is None
    # A new Windows user's first logon creates the profile; the next build lists it.
    (profile.parent / "newcomer").mkdir()
    security._home_targets_cache.clear()
    assert security.sensitive_path_refusal(path) is not None
    assert security.is_sensitive_write_path(path) is True


def test_the_sets_only_gain_profile_leaves_and_off_wsl_the_folder_is_never_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = _wsl_profile(monkeypatch, tmp_path)
    floor = list(paths_targets._SENSITIVE_HOME_DIRS)
    on = paths_targets._home_dir_targets_uncached(floor)
    monkeypatch.setattr(sandbox_probe, "is_wsl", lambda: False)

    def _unread(users: str) -> tuple[tuple[str, str], ...]:
        raise AssertionError(f"{users} listed off WSL")

    monkeypatch.setattr(security_paths, "_profiles_under", _unread, raising=False)
    off = paths_targets._home_dir_targets_uncached(floor)
    assert off < on
    roots = tuple(str(p).casefold() + os.sep for p in (profile, profile.parent / "All Users"))
    assert all(t.startswith(roots) for t in on - off)
    security._home_targets_cache.clear()
    assert security.sensitive_path_refusal(str(profile / ".aws/credentials")) is None


def test_the_harness_credential_mask_is_unchanged_on_wsl(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _wsl_profile(monkeypatch, tmp_path)
    on = security.sandbox_credential_targets()
    monkeypatch.setattr(sandbox_probe, "is_wsl", lambda: False)
    assert security.sandbox_credential_targets() == on


def test_a_wedged_profile_listing_holds_one_thread_and_later_checks_refuse_at_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _wsl_profile(monkeypatch, tmp_path)
    path = str(tmp_path / "home" / "notes.txt")
    listed = security_paths._profiles_under
    gate = threading.Event()
    calls: list[str] = []

    def _held(users: str) -> tuple[tuple[str, str], ...]:
        calls.append(users)
        assert gate.wait(FALLBACK_TIMEOUT_SECS)
        return listed(users)

    monkeypatch.setattr(security_paths, "_profiles_under", _held, raising=False)
    monkeypatch.setattr(
        security_paths,
        "_PATH_RESOLVE_REBUILD_TIMEOUT_SECS",
        0.05,  # flake-ok: the listing is held until the test releases it, so it always runs out
    )
    later: list[str | None] = []
    caller = threading.Thread(target=lambda: later.append(security.sensitive_path_refusal(path)))
    try:
        first = security.sensitive_path_refusal(path)
        assert first and security.is_unverifiable_path_refusal(first)
        # A second full wait would outlast the join below: only a refusal at once returns.
        monkeypatch.setattr(
            security_paths,
            "_PATH_RESOLVE_REBUILD_TIMEOUT_SECS",
            3600.0,  # flake-ok: never waited on; it only has to outlast the bounded join
        )
        caller.start()
        caller.join(FALLBACK_TIMEOUT_SECS)
        assert not caller.is_alive(), "a listing past its deadline is not waited on again"
    finally:
        gate.set()
        if caller.ident is not None:
            caller.join(FALLBACK_TIMEOUT_SECS)
    pending = security_paths._wsl_listing[0]
    assert pending is not None
    pending[1].result(FALLBACK_TIMEOUT_SECS)
    assert later and later[0] and security.is_unverifiable_path_refusal(later[0])
    assert len(calls) == 1, "the wedged listing is not started again"
    # Once it has returned, the next build lists the folder afresh and decides normally.
    security._home_targets_cache.clear()
    assert security.sensitive_path_refusal(path) is None
    assert len(calls) > 1
