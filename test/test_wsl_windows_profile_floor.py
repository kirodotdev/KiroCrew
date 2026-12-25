"""On a WSL host the Windows profiles in each drive's users folder get the read+write floor.

WSL mounts the Windows drive through DrvFs with the Windows user's access, so the
Windows profile's credential stores, and a native install's data home, are files a
Linux process can open. The agent's file-tool gates refuse the read+write floor's
entries, and the publish artifacts beside the data-home leaves, under each such profile
as under ``$HOME``; a write-only row and every other file there are unchanged, and so is
the credential mask an enforced harness gets.
The users folders and the mount table that names the drives are temporary files here,
and WSL is reported by patching ``sandbox_probe.is_wsl``, the one probe the anchor asks.
"""

from __future__ import annotations

import contextlib
import errno
import json
import logging
import os
import sys
import threading
import time
from concurrent.futures import Future
from logging.handlers import BufferingHandler
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from wsl_windows_profile_helpers import _dev, _path_gate_defaults  # noqa: F401 - autouse

from kiro_crew import (
    agent,
    agent_capabilities,
    agent_discovery,
    agent_state,
    sandbox_probe,
    security,
)
from kiro_crew.acp import kas_agents, managed_agent_shadow
from kiro_crew.acp_backends import ACP_BACKEND_KIRO
from kiro_crew.agent_materialization import conductor_agents, fork_refresh
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.security import paths as security_paths
from kiro_crew.security import paths_targets
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="WSL paths are POSIX")


def _wsl_profile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, wsl: bool = True, ttl: float = 0.0
) -> Path:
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
    # The host's own table is never read; a test that needs drives writes this file.
    monkeypatch.setattr(security_paths, "_MOUNTINFO", str(tmp_path / "mountinfo"), raising=False)
    # Each decision lists again here, unless a test keeps each listing for *ttl*.
    monkeypatch.setattr(security_paths, "_WSL_LISTING_TTL_SECS", ttl, raising=False)
    security._home_targets_cache.clear()
    return profile


def _mounted(tmp_path: Path, name: str = "d") -> Path:
    """The users folder, holding a profile ``dev``, of a second drive the mount table names."""
    drive = tmp_path / name
    (drive / "Users" / "dev").mkdir(parents=True)
    point = str(drive).replace(" ", "\\040")
    row = f"73 62 {_dev(drive)} / {point} rw - drvfs D: rw,uid=1000\n"
    (tmp_path / "mountinfo").write_text(row, encoding="utf-8")
    return drive / "Users"


def _fences(targets: set[str], users: Path) -> bool:
    """Whether *targets* fence *users*: hold its floor entries under no profile's name."""
    spelled = os.path.join(str(users).casefold(), security_paths._ANY_PROFILE)
    return any(t.startswith(spelled + os.sep) for t in targets)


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


@pytest.mark.parametrize(
    ("mount", "fstype", "source", "options"),
    [
        # WSL 2 with ``[automount] root = /``: the system drive is mounted at ``/c``.
        (
            "c",
            "9p",
            "C:\\134",
            "rw,dirsync,aname=drvfs;path=C:\\;uid=1000;gid=1000;symlinkroot=/,mmap,"
            "access=client,msize=65536,trans=fd,rfd=5,wfd=5",
        ),
        # The same on a WSL 2 build that writes the source as ``drvfs``: ``path=`` names it.
        (
            "c",
            "9p",
            "drvfs",
            "rw,dirsync,aname=drvfs;path=C:\\;uid=1000;gid=1000;symlinkroot=/,mmap,"
            "access=client,msize=65536,trans=fd,rfd=5,wfd=5",
        ),
        # WSL 1 with a second drive, under an automount root whose name has a space.
        ("win drives/d", "drvfs", "D:", "rw,uid=1000,gid=1000,case=off"),
    ],
)
def test_a_drive_mounted_away_from_mnt_c_is_found_in_the_mount_table(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    mount: str,
    fstype: str,
    source: str,
    options: str,
) -> None:
    _wsl_profile(monkeypatch, tmp_path)
    drive = tmp_path / mount
    # DrvFs from a subfolder rather than a drive root: no Windows users folder, and none
    # when the source is ``drvfs`` and only ``path=`` names the subfolder.
    share, share2 = tmp_path / "proj", tmp_path / "proj2"
    for root in (drive, share, share2):
        (root / "Users" / "dev" / "Projects").mkdir(parents=True)
    point = str(drive).replace(" ", "\\040")
    (tmp_path / "mountinfo").write_text(
        f"73 62 {_dev(drive)} / {point} rw,noatime - {fstype} {source} {options}\n"
        f"74 62 0:44 / {share} rw,noatime - 9p C:\\134proj rw,aname=drvfs;path=C:\\proj\n"
        f"75 62 {_dev(share2)} / {share2} rw,noatime - 9p drvfs rw,aname=drvfs;path=C:\\proj2\n",
        encoding="utf-8",
    )
    leaf = str(drive / "Users" / "dev" / ".aws" / "credentials")
    assert security.sensitive_path_refusal(leaf) is not None
    assert security.is_sensitive_write_path(leaf) is True
    assert security.sensitive_path_refusal(str(drive / "Users/dev/Projects/x.txt")) is None
    assert security.sensitive_path_refusal(str(share / "Users/dev/.aws/credentials")) is None
    assert security.sensitive_path_refusal(str(share2 / "Users/dev/.aws/credentials")) is None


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
    os.symlink(profile.parent / "desktop.ini", profile.parent / "shortcut")
    link = str(profile.parent / "All Users")
    # Each profile comes with the folder it resolves to.
    pair = (str(profile), str(profile))
    assert security_paths._wsl_windows_profiles() == (((link, str(profile)), pair), (), ())
    monkeypatch.setattr(sandbox_probe, "is_wsl", lambda: False)
    assert security_paths._wsl_windows_profiles() == ((), (), ())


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


def test_a_profile_link_repointed_while_the_set_is_fresh_is_refused_at_its_new_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = _wsl_profile(monkeypatch, tmp_path)
    old, new = tmp_path / "D" / "alice", tmp_path / "E" / "alice"
    old.mkdir(parents=True)
    new.mkdir(parents=True)
    link = profile.parent / "alice"
    os.symlink(old, link)
    # Every build gets the longest expiry, so only a changed key builds the sets again.
    monkeypatch.setattr(security, "_HOME_TARGETS_TTL_COST_RATIO", 1_000_000.0)
    assert security.sensitive_path_refusal(str(old / ".aws/credentials")) is not None
    assert security.is_sensitive_write_path(str(old / ".aws/credentials")) is True
    assert not any(
        getattr(t, "resolution_differed", True) for _, t in security._home_targets_cache.values()
    )
    assert security.sensitive_path_refusal(str(new / ".aws/credentials")) is None
    # The profile is moved again while both sets are fresh.
    link.unlink()
    os.symlink(new, link)
    for leaf in (".aws/credentials", ".ssh/id_ed25519"):
        assert security.sensitive_path_refusal(str(new / leaf)) is not None
        assert security.is_sensitive_write_path(str(new / leaf)) is True


def test_one_listing_answers_the_checks_right_after_it_and_a_later_check_lists_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # A listing answers for the whole run here, as one does for a burst of checks.
    profile = _wsl_profile(monkeypatch, tmp_path, ttl=FALLBACK_TIMEOUT_SECS)
    listed = security_paths._profiles_under
    calls: list[str] = []

    def _counted(users: str, devs: frozenset[int] | None) -> tuple[tuple[str, str], ...]:
        if users == str(profile.parent):  # not a listing another test left running
            calls.append(users)
        return listed(users, devs)

    monkeypatch.setattr(security_paths, "_profiles_under", _counted, raising=False)
    leaf = str(profile / ".aws" / "credentials")
    for _ in range(20):
        assert security.sensitive_path_refusal(leaf) is not None
        assert security.is_sensitive_write_path(leaf) is True
        assert security.is_sensitive_resolved_path(leaf) is True
    assert len(calls) == 1
    # Once that listing is older than its time, the next check lists the folder again.
    monkeypatch.setattr(security_paths, "_WSL_LISTING_TTL_SECS", 0.0, raising=False)
    assert security.sensitive_path_refusal(leaf) is not None
    assert len(calls) == 2


def test_a_users_folder_that_cannot_be_read_is_read_again_later(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _wsl_profile(monkeypatch, tmp_path)
    later = tmp_path / "Later"
    monkeypatch.setattr(security_paths, "_WSL_WINDOWS_USERS", str(later), raising=False)
    assert security_paths._wsl_windows_profiles() == ((), (), ())
    (later / "dev").mkdir(parents=True)
    dev = (str(later / "dev"), str(later / "dev"))
    assert security_paths._wsl_windows_profiles() == ((dev,), (), ())


def test_a_listing_that_fails_after_a_good_one_keeps_the_profiles_it_listed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = _wsl_profile(monkeypatch, tmp_path)
    leaf = str(profile / ".aws" / "credentials")
    # One good listing; the helper keeps no listing past it, so each check below lists again.
    assert security.sensitive_path_refusal(leaf) is not None

    def _fails(users: str, devs: frozenset[int] | None) -> tuple[tuple[str, str], ...]:
        raise OSError(errno.EIO, "Input/output error", users)

    monkeypatch.setattr(security_paths, "_profiles_under", _fails, raising=False)
    assert security.sensitive_path_refusal(leaf) is not None
    assert security.is_sensitive_write_path(leaf) is True
    assert security.is_sensitive_resolved_path(leaf) is True
    # A folder with no earlier listing gives no profile when it fails.
    other = str(tmp_path / "Other")
    monkeypatch.setattr(security_paths, "_WSL_WINDOWS_USERS", other, raising=False)
    assert security_paths._wsl_windows_profiles() == ((), (), ())


def _failing_stat(monkeypatch: pytest.MonkeyPatch, junction: str) -> list[bool]:
    """Make ``os.stat`` of *junction* raise ``EIO`` while the returned flag is set."""
    failing = [True]
    real_stat = os.stat

    def _stat(
        path: int | str | bytes | os.PathLike[str] | os.PathLike[bytes],
        *,
        dir_fd: int | None = None,
        follow_symlinks: bool = True,
    ) -> os.stat_result:
        if failing[0] and path == junction:
            raise OSError(errno.EIO, "Input/output error", junction)
        return real_stat(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(os, "stat", _stat)
    return failing


def test_a_junction_that_cannot_be_read_keeps_the_last_listing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = _wsl_profile(monkeypatch, tmp_path)
    moved = tmp_path / "profiles" / "alice"
    moved.mkdir(parents=True)
    junction = str(profile.parent / "alice")
    os.symlink(moved, junction)
    sibling = profile.parent / "carl"
    (tmp_path / "carl-before").mkdir()
    os.symlink(tmp_path / "carl-before", sibling)
    failing = _failing_stat(monkeypatch, junction)
    # With no earlier listing, the other profiles still count.
    assert security.sensitive_path_refusal(str(profile / ".aws/credentials")) is not None
    failing[0] = False
    leaf = str(moved / ".aws/credentials")
    assert security.sensitive_path_refusal(leaf) is not None
    # After a good listing, the junction failing again keeps what that listing had for it,
    # and the others are listed again: a profile created, or a link repointed, since counts.
    failing[0] = True
    (profile.parent / "bob").mkdir()
    repointed = tmp_path / "carl"
    repointed.mkdir()
    sibling.unlink()
    os.symlink(repointed, sibling)
    created = str(profile.parent / "bob/.aws/credentials")
    for path in (leaf, created, str(repointed / ".aws/credentials")):
        assert security.sensitive_path_refusal(path) is not None
        assert security.is_sensitive_write_path(path) is True
        assert security.is_sensitive_resolved_path(path) is True
    # A link left dangling is no profile, and the listing still picks up a new one.
    failing[0] = False
    moved.rmdir()
    dana = profile.parent / "dana"
    dana.mkdir()
    assert security.sensitive_path_refusal(str(dana / ".aws/credentials")) is not None
    assert junction not in {link for link, _ in security_paths._wsl_windows_profiles()[0]}


def test_a_junction_on_another_drive_that_cannot_be_read_keeps_that_drive_s_last_listing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _wsl_profile(monkeypatch, tmp_path)
    users = _mounted(tmp_path)
    moved = users.parent / "profiles" / "alice"
    moved.mkdir(parents=True)
    junction = str(users / "alice")
    os.symlink(moved, junction)
    key = (str(users), frozenset({os.stat(users).st_dev}))
    paths = [os.path.join(os.path.realpath(moved), ".aws", "credentials")]
    paths.append(os.path.join(junction, ".aws", "credentials"))
    refusal = security.sensitive_path_refusal(paths[0])
    assert refusal and not security.is_unverifiable_path_refusal(refusal)
    security_paths._wsl_listing[key][0].result(FALLBACK_TIMEOUT_SECS)
    _failing_stat(monkeypatch, junction)
    # Each check takes the drive's newest finished listing, so two rounds reach one made
    # while the junction fails; the listing each round started is joined before the next.
    for _ in range(2):
        security._home_targets_cache.clear()
        for path in paths:
            refusal = security.sensitive_path_refusal(path)
            assert refusal and not security.is_unverifiable_path_refusal(refusal)
            assert security.is_sensitive_write_path(path) is True
        security_paths._wsl_listing[key][0].result(FALLBACK_TIMEOUT_SECS)
    assert str(users).casefold() not in security_paths._wsl_fenced_folders()


def test_an_entry_whose_type_cannot_be_read_fails_its_drive_s_listing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _wsl_profile(monkeypatch, tmp_path)
    users = _mounted(tmp_path)
    (users / "bad").mkdir()
    real_scandir, bad = os.scandir, str(users / "bad")

    def _eio(**_kwargs: bool) -> bool:
        raise OSError(errno.EIO, "Input/output error", bad)

    def _scandir(path: str = ".") -> object:
        if path != str(users):
            return real_scandir(path)
        with real_scandir(path) as entries:  # DT_UNKNOWN, then an lstat that fails
            fake = SimpleNamespace(path=bad, is_dir=_eio, is_symlink=_eio)
            return contextlib.nullcontext([fake if e.path == bad else e for e in entries])

    monkeypatch.setattr(os, "scandir", _scandir)
    security_paths._wsl_windows_profiles()
    assert str(users).casefold() in security_paths._wsl_fenced_folders()


@pytest.mark.parametrize(
    ("error", "both"), [(errno.EIO, False), (errno.ENOENT, False), (errno.EIO, True), (0, True)]
)
def test_a_junction_that_cannot_be_resolved_after_its_stat_keeps_its_spelling(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, error: int, both: bool
) -> None:
    # The link reached a folder, then the strict resolve failed (an I/O error, the link changed
    # in between, or 0: a chain too deep to walk): with no earlier listing, its spelling as far
    # as it resolves counts, or the link as written when even that cannot be read.
    profile = _wsl_profile(monkeypatch, tmp_path)
    moved = tmp_path / "profiles" / "alice"
    moved.mkdir(parents=True)
    junction = str(profile.parent / "alice")
    os.symlink(moved, junction)
    real_realpath = os.path.realpath

    def _realpath(path: str, *, strict: bool = False) -> str:
        if path == junction and (strict or both):
            raise OSError(error, os.strerror(error), junction) if error else RecursionError(path)
        return real_realpath(path, strict=strict)

    monkeypatch.setattr(os.path, "realpath", _realpath)
    leaf = os.path.join(junction if both else str(moved), ".aws", "credentials")
    assert security.sensitive_path_refusal(leaf) is not None
    assert security.is_sensitive_write_path(leaf) is True
    assert security.is_sensitive_resolved_path(leaf) is True


def test_a_listing_that_times_out_after_a_good_one_keeps_its_profiles(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = _wsl_profile(monkeypatch, tmp_path)
    leaf = str(profile / ".aws" / "credentials")
    assert security.sensitive_path_refusal(leaf) is not None

    def _times_out(users: str, devs: frozenset[int] | None) -> tuple[tuple[str, str], ...]:
        raise TimeoutError(errno.ETIMEDOUT, "Connection timed out", users)

    monkeypatch.setattr(security_paths, "_profiles_under", _times_out, raising=False)
    # Both gates answer with the last listing, and every other path is decided as usual.
    assert security.is_sensitive_resolved_path(leaf) is True
    assert security.sensitive_path_refusal(leaf) is not None
    assert security.is_sensitive_write_path(leaf) is True
    assert security.sensitive_path_refusal(str(profile / "Projects" / "a.txt")) is None


def test_a_listing_that_times_out_answers_the_checks_after_it_without_listing_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = _wsl_profile(monkeypatch, tmp_path, ttl=FALLBACK_TIMEOUT_SECS)
    calls: list[str] = []

    def _times_out(users: str, devs: frozenset[int] | None) -> tuple[tuple[str, str], ...]:
        if users == str(profile.parent):  # not a listing another test left running
            calls.append(users)
        raise TimeoutError(errno.ETIMEDOUT, "Connection timed out", users)

    monkeypatch.setattr(security_paths, "_profiles_under", _times_out, raising=False)
    path = str(tmp_path / "home" / "notes.txt")
    for _ in range(3):
        assert security.is_sensitive_resolved_path(path) is False
        assert security.sensitive_path_refusal(path) is None
    assert len(calls) == 1, "a listing that timed out answers the checks in its time"


def test_a_missing_users_folder_is_listed_once_while_its_listing_is_fresh(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _wsl_profile(monkeypatch, tmp_path, ttl=FALLBACK_TIMEOUT_SECS)
    missing = str(tmp_path / "Missing")
    monkeypatch.setattr(security_paths, "_WSL_WINDOWS_USERS", missing, raising=False)
    listed = security_paths._profiles_under
    calls: list[str] = []

    def _counted(users: str, devs: frozenset[int] | None) -> tuple[tuple[str, str], ...]:
        if users == missing:
            calls.append(users)
        return listed(users, devs)

    monkeypatch.setattr(security_paths, "_profiles_under", _counted, raising=False)
    path = str(tmp_path / "home" / "notes.txt")
    assert security.sensitive_path_refusal(path) is None
    assert security.is_sensitive_resolved_path(path) is False
    assert len(calls) == 1
    assert security_paths._wsl_windows_profiles() == ((), (), ())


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


def test_a_link_made_below_a_profile_after_a_build_is_refused_by_the_next_build_and_pins_its_expiry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = _wsl_profile(monkeypatch, tmp_path)
    (profile / ".aws").mkdir()
    (profile / ".aws" / "credentials").write_text("", encoding="utf-8")
    floor = list(paths_targets._SENSITIVE_HOME_DIRS)
    before = paths_targets._home_dir_targets_uncached(floor)
    monkeypatch.setattr(sandbox_probe, "is_wsl", lambda: False)
    off = paths_targets._home_dir_targets_uncached(floor)
    monkeypatch.setattr(sandbox_probe, "is_wsl", lambda: True)
    assert before.resolution_differed is off.resolution_differed
    moved = tmp_path / "elsewhere" / "aws"
    moved.parent.mkdir()
    os.rename(profile / ".aws", moved)  # rename-ok: the test moves its own tmp folder
    os.symlink(moved, profile / ".aws")
    # Pins the accepted residual: the next build finds the link and holds the floor expiry.
    after = paths_targets._home_dir_targets_uncached(floor)
    assert after.resolution_differed is True
    ttl = paths_targets._home_targets_ttl(1.0, resolution_differed=after.resolution_differed)
    assert ttl == paths_targets._HOME_TARGETS_TTL_SECS
    security._home_targets_cache.clear()
    for path in (str(moved / "credentials"), str(profile / ".aws" / "credentials")):
        assert security.sensitive_path_refusal(path) is not None
        assert security.is_sensitive_write_path(path) is True


def test_the_sets_only_gain_profile_leaves_and_off_wsl_the_folder_is_never_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = _wsl_profile(monkeypatch, tmp_path)
    floor = list(paths_targets._SENSITIVE_HOME_DIRS)
    on = paths_targets._home_dir_targets_uncached(floor)
    monkeypatch.setattr(sandbox_probe, "is_wsl", lambda: False)

    def _unread(users: str, devs: frozenset[int] | None) -> tuple[tuple[str, str], ...]:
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
    profile = _wsl_profile(monkeypatch, tmp_path)
    users = str(profile.parent)
    path = str(tmp_path / "home" / "notes.txt")
    listed = security_paths._profiles_under
    gate = threading.Event()
    calls: list[str] = []

    def _held(folder: str, devs: frozenset[int] | None) -> tuple[tuple[str, str], ...]:
        if folder == users:  # not a drive listing another test left running
            calls.append(folder)
            assert gate.wait(FALLBACK_TIMEOUT_SECS)
        return listed(folder, devs)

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
        slot = security_paths._wsl_fixed[0]
        waited = slot[0].exception
        waits: list[float | None] = []

        def _spied(timeout: float | None = None) -> BaseException | None:
            waits.append(timeout)
            return waited(timeout)

        monkeypatch.setattr(slot[0], "exception", _spied)
        # The second check looks the stalled listing up without waiting; the join only bounds it.
        monkeypatch.setattr(
            security_paths,
            "_PATH_RESOLVE_REBUILD_TIMEOUT_SECS",
            3600.0,  # flake-ok: never waited on; it only has to outlast the bounded join
        )
        caller.start()
        caller.join(FALLBACK_TIMEOUT_SECS)
        assert not caller.is_alive(), "a listing past its deadline is not waited on again"
        assert waits == [0.0], "a listing past its deadline is looked up without waiting"
    finally:
        gate.set()
        if caller.ident is not None:
            caller.join(FALLBACK_TIMEOUT_SECS)
    slot[0].result(FALLBACK_TIMEOUT_SECS)
    assert later and later[0] and security.is_unverifiable_path_refusal(later[0])
    assert len(calls) == 1, "the wedged listing is not started again"
    # Once it has returned, the next build lists the folder afresh and decides normally.
    security._home_targets_cache.clear()
    assert security.sensitive_path_refusal(path) is None
    assert len(calls) > 1


def test_a_check_that_finds_a_listing_in_flight_waits_for_it_and_none_runs_beside_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = _wsl_profile(monkeypatch, tmp_path)
    listed = security_paths._profiles_under
    entered, gate = threading.Event(), threading.Event()
    calls: list[tuple[tuple[str, str], ...]] = []

    def _first_held(users: str, devs: frozenset[int] | None) -> tuple[tuple[str, str], ...]:
        found = listed(users, devs)
        if users == str(profile.parent):  # not a listing another test left running
            calls.append(found)
            if len(calls) == 1:
                entered.set()
                assert gate.wait(FALLBACK_TIMEOUT_SECS)
        return found

    monkeypatch.setattr(security_paths, "_profiles_under", _first_held, raising=False)
    monkeypatch.setattr(security_paths, "_WSL_LISTING_LOST_SECS", FALLBACK_TIMEOUT_SECS)
    leaf = str(profile / ".aws" / "credentials")
    walked: list[bool] = []
    # A worker-thread walk has no deadline, so it waits for its listing up to the rebuild budget.
    walker = threading.Thread(
        target=lambda: walked.append(security.is_sensitive_resolved_path(leaf))
    )
    try:
        walker.start()
        assert entered.wait(FALLBACK_TIMEOUT_SECS)
        monkeypatch.setattr(
            security_paths,
            "_PATH_RESOLVE_REBUILD_TIMEOUT_SECS",
            0.05,  # flake-ok: the held listing always outlasts it; nothing else waits on it
        )
        # A file-tool gate waits on the walk's listing, up to its listing hop's deadline.
        bounded = security.sensitive_path_refusal(str(tmp_path / "home" / "notes.txt"))
        assert len(calls) == 1, "no listing runs beside the one in flight"
    finally:
        gate.set()
        if walker.ident is not None:
            walker.join(FALLBACK_TIMEOUT_SECS)
    assert not walker.is_alive()
    assert bounded and security.is_unverifiable_path_refusal(bounded)
    assert set(security_paths._wsl_listed[str(profile.parent)][2]) == set(calls[0])
    assert walked == [True]


def test_a_slow_drive_listing_waits_under_the_rebuild_budget_and_not_the_roots(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _wsl_profile(monkeypatch, tmp_path)
    plain = str(tmp_path / "home" / "notes.txt")
    assert security.sensitive_path_refusal(plain) is None  # the resolver child is started
    users = _mounted(tmp_path)
    anchored, held = security_paths._anchored_under, threading.Event()

    def _slow(folder: str, devs: frozenset[int] | None) -> object:
        if folder == str(users) and not held.is_set():
            held.set()
            threading.Event().wait(2.0)  # flake-ok: > the roots' 1.25 s; the listing's is lifted
        return anchored(folder, devs)

    monkeypatch.setattr(security_paths, "_anchored_under", _slow, raising=False)
    monkeypatch.setattr(security_paths, "_PATH_RESOLVE_TIMEOUT_SECS", 0.5)  # flake-ok: roots in ms
    monkeypatch.setattr(security_paths, "_PATH_RESOLVE_REBUILD_TIMEOUT_SECS", FALLBACK_TIMEOUT_SECS)
    assert security.sensitive_path_refusal(plain) is None
    refusal = security.sensitive_path_refusal(str(users / "dev" / ".aws" / "credentials"))
    assert refusal and not security.is_unverifiable_path_refusal(refusal)
    key = (str(users), frozenset({os.stat(users).st_dev}))
    security_paths._wsl_listing[key][0].result(FALLBACK_TIMEOUT_SECS)


def test_a_wedged_drive_listing_leaves_only_floor_entries_in_its_profiles_unverified(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = _wsl_profile(monkeypatch, tmp_path)
    held = _mounted(tmp_path)
    drive = held.parent
    (held / "dev" / "Projects").mkdir()
    listed = security_paths._profiles_under
    gate, again = threading.Event(), threading.Event()
    calls: list[str] = []

    def _held(users: str, devs: frozenset[int] | None) -> tuple[tuple[str, str], ...]:
        if users == str(held):
            calls.append(users)
            assert (gate if len(calls) == 1 else again).wait(FALLBACK_TIMEOUT_SECS)
        return listed(users, devs)

    monkeypatch.setattr(security_paths, "_profiles_under", _held, raising=False)
    monkeypatch.setattr(
        security_paths,
        "_PATH_RESOLVE_REBUILD_TIMEOUT_SECS",
        0.05,  # flake-ok: the listing is held until the test releases it, so it always runs out
    )
    # A wide grace, so the rebuild that waited out the held listing still has time for the rest.
    monkeypatch.setattr(security_paths, "_PATH_RESOLVE_GRACE_FACTOR", 100.0)
    leaf = str(held / "dev" / ".aws" / "credentials")
    project = str(held / "dev" / "Projects" / "app.py")
    later: list[str | None] = []
    caller = threading.Thread(target=lambda: later.append(security.sensitive_path_refusal(project)))
    try:
        assert security.sensitive_path_refusal(str(tmp_path / "home" / "notes.txt")) is None
        refusal = security.sensitive_path_refusal(leaf)
        assert refusal and security.is_unverifiable_path_refusal(refusal)
        # Any other path in the folder, a project included, is decided as usual.
        assert security.sensitive_path_refusal(project) is None
        refusal = security.sensitive_path_refusal(str(profile / ".aws" / "credentials"))
        assert refusal and not security.is_unverifiable_path_refusal(refusal)
        assert security.path_contains_sensitive(str(held / "dev")), "it can hold a floor entry"
        assert not security.path_contains_sensitive(str(held / "dev" / "Projects"))
        # A set that fences the folder is kept for the floor expiry, so the fence ends soon.
        fenced = [e for e in security._home_targets_cache.values() if _fences(e[1], held)]
        floor = security_paths._HOME_TARGETS_TTL_SECS
        assert fenced and all(expiry - time.monotonic() <= floor for expiry, _ in fenced)
        slot = security_paths._wsl_listing[(str(held), frozenset({os.stat(drive).st_dev}))]
        waited = slot[0].exception
        waits: list[float | None] = []

        def _spied(timeout: float | None = None) -> BaseException | None:
            waits.append(timeout)
            return waited(timeout)

        monkeypatch.setattr(slot[0], "exception", _spied)
        # The later check looks the held listing up without waiting; the join only bounds it.
        monkeypatch.setattr(
            security_paths,
            "_PATH_RESOLVE_REBUILD_TIMEOUT_SECS",
            3600.0,  # flake-ok: never waited on; it only has to outlast the bounded join
        )
        security._home_targets_cache.clear()
        caller.start()
        caller.join(FALLBACK_TIMEOUT_SECS)
        assert not caller.is_alive(), "a listing past its deadline is not waited on again"
        assert waits and set(waits) == {0.0}, "a listing past its deadline is looked up at once"
    finally:
        gate.set()
        if caller.ident is not None:
            caller.join(FALLBACK_TIMEOUT_SECS)
    slot[0].result(FALLBACK_TIMEOUT_SECS)
    assert later == [None]
    assert calls == [str(held)], "the wedged listing is not started again"
    # Once it has returned, the next build lists the drive again; the late listing answered,
    # so its answer decides the build at once while the new listing is held.
    monkeypatch.setattr(
        security_paths,
        "_PATH_RESOLVE_REBUILD_TIMEOUT_SECS",
        3600.0,  # flake-ok: never waited on; it only has to outlast the bounded join
    )
    started = security_paths._started
    timeouts: list[float | None] = []

    def _start(*call: object) -> Future[object]:
        job: Future[object] = started(*call)
        wait = job.exception

        def _spied(timeout: float | None = None) -> BaseException | None:
            if call[1] == str(held):  # the drive's listing, not the fixed folder's
                timeouts.append(timeout)
            return wait(timeout)

        monkeypatch.setattr(job, "exception", _spied)
        return job

    monkeypatch.setattr(security_paths, "_started", _start, raising=False)
    security._home_targets_cache.clear()
    answers: list[str | None] = []
    checker = threading.Thread(
        target=lambda: answers.extend(security.sensitive_path_refusal(p) for p in (project, leaf))
    )
    try:
        checker.start()
        checker.join(FALLBACK_TIMEOUT_SECS)
        assert not checker.is_alive(), "a drive that answered is not waited for"
    finally:
        again.set()
        if checker.ident is not None:
            checker.join(FALLBACK_TIMEOUT_SECS)
    security_paths._wsl_listing[(str(held), frozenset({os.stat(drive).st_dev}))][0].result(
        FALLBACK_TIMEOUT_SECS
    )
    assert calls == [str(held)] * 2, "the drive is listed again once the late listing returned"
    assert timeouts and set(timeouts) == {0.0}, "the new listing is looked up at once"
    assert answers[0] is None
    assert answers[1] and not security.is_unverifiable_path_refusal(answers[1])
    assert not any(_fences(t, held) for _, t in security._home_targets_cache.values())


def test_a_drive_that_answered_once_is_decided_by_that_listing_while_a_later_one_is_held(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _wsl_profile(monkeypatch, tmp_path)
    drive = tmp_path / "d"
    held = drive / "Users"
    (held / "dev" / "Projects").mkdir(parents=True)
    # A profile moved out of the users folder, behind a link the listing resolves.
    (drive / "moved").mkdir()
    os.symlink(drive / "moved", held / "moved")
    point = str(drive).replace(" ", "\\040")
    (tmp_path / "mountinfo").write_text(
        f"73 62 {_dev(drive)} / {point} rw - drvfs D: rw,uid=1000\n", encoding="utf-8"
    )
    listed = security_paths._profiles_under
    gate, holding = threading.Event(), threading.Event()
    asked: list[tuple[str, str]] = []
    batch = security_paths._realpaths_or_none

    def _held(users: str, devs: frozenset[int] | None) -> tuple[tuple[str, str], ...]:
        if users == str(held) and holding.is_set():
            assert gate.wait(FALLBACK_TIMEOUT_SECS)
        return listed(users, devs)

    def _resolved(paths: list[str]) -> list[str | None]:
        asked.extend((threading.current_thread().name, p) for p in paths)
        return batch(paths)

    monkeypatch.setattr(security_paths, "_profiles_under", _held, raising=False)
    monkeypatch.setattr(security_paths, "_realpaths_or_none", _resolved, raising=False)
    # A wide grace, so the rebuild that waited out the held listing still has time for the rest.
    monkeypatch.setattr(security_paths, "_PATH_RESOLVE_GRACE_FACTOR", 100.0)
    leaf = str(held / "dev" / ".aws" / "credentials")
    refusal = security.sensitive_path_refusal(leaf)
    assert refusal and not security.is_unverifiable_path_refusal(refusal)
    monkeypatch.setattr(
        security_paths,
        "_PATH_RESOLVE_REBUILD_TIMEOUT_SECS",
        0.05,  # flake-ok: the listing is held until the test releases it, so it always runs out
    )
    # The drive's entries are resolved by its listing job, off the checking thread.
    assert {name for name, a in asked if a.startswith(str(drive))} == {"kirocrew-wsl-profiles"}
    assert any(a.startswith(str(held)) for _, a in asked)
    holding.set()
    security._home_targets_cache.clear()
    asked.clear()
    try:
        refusal = security.sensitive_path_refusal(leaf)
        assert refusal and not security.is_unverifiable_path_refusal(refusal), "the last listing"
        # The folder that listing resolved the link to is anchored too.
        moved = os.path.join(os.path.realpath(drive / "moved"), ".aws", "credentials")
        refusal = security.sensitive_path_refusal(moved)
        assert refusal and not security.is_unverifiable_path_refusal(refusal), "where it led"
        assert security.sensitive_path_refusal(str(held / "dev" / "Projects" / "app.py")) is None
        assert security.path_contains_sensitive(str(held / "dev"))
        assert not security.path_contains_sensitive(str(held / "dev" / "Projects"))
        assert str(held).casefold() not in security_paths._wsl_fenced_folders()
        # Its drive did not answer this build, so nothing on it is resolved.
        assert asked and not any(a.startswith(str(drive)) for _, a in asked)
    finally:
        gate.set()
    security_paths._wsl_listing[(str(held), frozenset({os.stat(drive).st_dev}))][0].result(
        FALLBACK_TIMEOUT_SECS
    )


@pytest.mark.parametrize("table", ["same", "stacked", "returned"])
def test_a_linked_store_in_a_second_drive_profile_stays_refused_while_its_listing_is_held(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, table: str
) -> None:
    _wsl_profile(monkeypatch, tmp_path)
    # A drive folder of each case's own: the listing slots and fences outlive a test.
    drive = tmp_path / f"d-{table}"
    held = drive / "Users"
    (held / "dev").mkdir(parents=True)
    # The profile's ``.aws`` is a link to a store on a file system that answers.
    store = tmp_path / "store"
    store.mkdir()
    os.symlink(store, held / "dev" / ".aws")
    point = str(drive).replace(" ", "\\040")
    mountinfo = tmp_path / "mountinfo"
    row = f"73 62 {_dev(drive)} / {point} rw - drvfs D: rw,uid=1000\n"
    mountinfo.write_text(row, encoding="utf-8")
    listed = security_paths._profiles_under
    gate, holding = threading.Event(), threading.Event()
    asked: list[str] = []
    batch = security_paths._realpaths_or_none

    def _held(users: str, devs: frozenset[int] | None) -> tuple[tuple[str, str], ...]:
        if users == str(held) and holding.is_set():
            assert gate.wait(FALLBACK_TIMEOUT_SECS)
        return listed(users, devs)

    def _resolved(paths: list[str]) -> list[str | None]:
        asked.extend(paths)
        return batch(paths)

    monkeypatch.setattr(security_paths, "_profiles_under", _held, raising=False)
    monkeypatch.setattr(security_paths, "_realpaths_or_none", _resolved, raising=False)
    # A wide grace, so the rebuild that waited out the held listing still has time for the rest.
    monkeypatch.setattr(security_paths, "_PATH_RESOLVE_GRACE_FACTOR", 100.0)
    real = os.path.realpath(store)
    secret = os.path.join(real, "credentials")
    refusal = security.sensitive_path_refusal(secret)
    assert refusal and not security.is_unverifiable_path_refusal(refusal)
    monkeypatch.setattr(
        security_paths,
        "_PATH_RESOLVE_REBUILD_TIMEOUT_SECS",
        0.05,  # flake-ok: the listing is held until the test releases it, so it always runs out
    )
    if table == "stacked":  # another device stacked at the point: the folder's set grows
        st = os.stat(drive)
        other = f"{os.major(st.st_dev)}:{os.minor(st.st_dev) + 1}"
        mountinfo.write_text(row + f"74 73 {other} / {point} rw - drvfs E: rw\n", encoding="utf-8")
    elif table == "returned":  # one build's table leaves the drive out, the next names it again
        mountinfo.write_text("", encoding="utf-8")
        security._home_targets_cache.clear()
        assert security.sensitive_path_refusal(secret) is None
        mountinfo.write_text(row, encoding="utf-8")
    holding.set()
    security._home_targets_cache.clear()
    asked.clear()
    try:
        # The last listing's answer keeps the store's real path, not only the link's spelling;
        # a device set with no listing of its own fences the folder too.
        for path in (secret, str(held / "dev" / ".aws" / "credentials")):
            refusal = security.sensitive_path_refusal(path)
            assert refusal, path
            assert table == "stacked" or not security.is_unverifiable_path_refusal(refusal), path
        fenced = str(held).casefold() in security_paths._wsl_fenced_folders()
        assert fenced is (table == "stacked")
        # Nothing on the drive is resolved while its listing is held.
        assert asked and not any(a.startswith(str(drive)) for a in asked)
        # The link still holds the set to the floor expiry.
        built = [t for _, t in security._home_targets_cache.values() if real.casefold() in t]
        assert built and all(t.resolution_differed is True for t in built)
    finally:
        gate.set()
    for key, slot in list(security_paths._wsl_listing.items()):
        if isinstance(key, tuple) and key[0] == str(held):
            slot[0].result(FALLBACK_TIMEOUT_SECS)


def test_a_remounted_drive_keeps_its_last_anchors_when_no_listing_thread_can_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _wsl_profile(monkeypatch, tmp_path)
    drive = tmp_path / "d-remounted"
    held = drive / "Users"
    (held / "dev").mkdir(parents=True)
    # The profile's ``.aws`` is a link to a store outside the users folder.
    store = tmp_path / "store"
    store.mkdir()
    os.symlink(store, held / "dev" / ".aws")
    point = str(drive).replace(" ", "\\040")
    mountinfo = tmp_path / "mountinfo"
    row = f"73 62 {_dev(drive)} / {point} rw - drvfs D: rw,uid=1000\n"
    mountinfo.write_text(row, encoding="utf-8")
    secret = os.path.join(os.path.realpath(store), "credentials")
    refusal = security.sensitive_path_refusal(secret)
    assert refusal and not security.is_unverifiable_path_refusal(refusal)
    old = [k for k in security_paths._wsl_listing if isinstance(k, tuple) and k[0] == str(held)]
    # Another device stacked at the point gives the folder a new device set, with no slot.
    st = os.stat(drive)
    other = f"{os.major(st.st_dev)}:{os.minor(st.st_dev) + 1}"
    mountinfo.write_text(row + f"74 73 {other} / {point} rw - drvfs E: rw\n", encoding="utf-8")
    security._home_targets_cache.clear()

    started = security_paths._started

    def _unstartable(*call: object) -> Future[object]:
        if call[1] != str(held):  # the fixed folder's listing, a job of its own too
            return started(*call)
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(security_paths, "_started", _unstartable, raising=False)
    refusal = security.sensitive_path_refusal(secret)
    assert refusal and not security.is_unverifiable_path_refusal(refusal)
    assert security.is_sensitive_resolved_path(secret) is True
    assert str(held).casefold() in security_paths._wsl_fenced_folders()
    keys = [k for k in security_paths._wsl_listing if isinstance(k, tuple) and k[0] == str(held)]
    assert len(old) == 1 and keys == old, "no slot for the new key, the old one kept"


def test_a_drive_whose_late_listing_fails_is_not_fenced_by_the_next_build(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _wsl_profile(monkeypatch, tmp_path)
    drive = tmp_path / "d"
    drive.mkdir()
    point = str(drive).replace(" ", "\\040")
    (tmp_path / "mountinfo").write_text(
        f"73 62 {_dev(drive)} / {point} rw - drvfs D: rw,uid=1000\n", encoding="utf-8"
    )
    listed = security_paths._profiles_under
    gate = threading.Event()
    users = str(drive / "Users")

    def _held(folder: str, devs: frozenset[int] | None) -> tuple[tuple[str, str], ...]:
        if folder == users:
            assert gate.wait(FALLBACK_TIMEOUT_SECS)
        return listed(folder, devs)  # a drive with no users folder: the listing raises

    monkeypatch.setattr(security_paths, "_profiles_under", _held, raising=False)
    monkeypatch.setattr(
        security_paths,
        "_PATH_RESOLVE_REBUILD_TIMEOUT_SECS",
        0.05,  # flake-ok: the listing is held until the test releases it, so it always runs out
    )
    # A wide grace, so the rebuild that waited out the held listing still has time for the rest.
    monkeypatch.setattr(security_paths, "_PATH_RESOLVE_GRACE_FACTOR", 100.0)
    key = (users, frozenset({os.stat(drive).st_dev}))
    leaf = os.path.join(users, "dev", ".aws", "credentials")
    try:
        refusal = security.sensitive_path_refusal(leaf)
        assert refusal and security.is_unverifiable_path_refusal(refusal)
    finally:
        gate.set()
    failed = security_paths._wsl_listing[key][0].exception(FALLBACK_TIMEOUT_SECS)
    assert isinstance(failed, FileNotFoundError)
    # A listing that found no users folder is the drive's answer: no profile, and no fence.
    security._home_targets_cache.clear()
    assert security.sensitive_path_refusal(leaf) is None
    assert not security.path_contains_sensitive(str(drive))
    security_paths._wsl_listing[key][0].exception(FALLBACK_TIMEOUT_SECS)


def test_an_unreadable_listing_fences_its_entries_and_an_unreadable_table_lists_mnt_c_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = _wsl_profile(monkeypatch, tmp_path)
    drive = tmp_path / "d"
    held = drive / "Users"
    (held / "dev" / "Projects").mkdir(parents=True)
    store = tmp_path / "store"
    store.mkdir()
    os.symlink(store, held / "dev" / ".aws")
    mountinfo = tmp_path / "mountinfo"
    point = str(drive).replace(" ", "\\040")
    mountinfo.write_text(
        f"73 62 {_dev(drive)} / {point} rw - drvfs D: rw,uid=1000\n", encoding="utf-8"
    )
    listed = security_paths._profiles_under
    denied, hold = [True], threading.Event()
    entered, release = threading.Event(), threading.Event()

    def _listing(users: str, devs: frozenset[int] | None) -> tuple[tuple[str, str], ...]:
        if users == str(held):
            if hold.is_set():
                entered.set()
                assert release.wait(2 * FALLBACK_TIMEOUT_SECS)  # outlasts the checker's join
            if denied[0]:
                raise PermissionError(13, "Permission denied", users)  # a Users ACL denies listing
        return listed(users, devs)

    monkeypatch.setattr(security_paths, "_profiles_under", _listing, raising=False)
    secret = os.path.join(os.path.realpath(store), "credentials")
    project, newcomer = str(held / "dev" / "Projects" / "app.py"), str(held / "newcomer/.aws/x")
    key = (str(held), frozenset({os.stat(drive).st_dev}))

    def _settled() -> None:  # the drive's newest listing has ended, so the next build starts one
        security_paths._wsl_listing[key][0].exception(FALLBACK_TIMEOUT_SECS)

    def _listed_again() -> None:  # a build lists the drive again; a later one takes that answer
        _settled()
        security._home_targets_cache.clear()
        security.sensitive_path_refusal(project)
        _settled()
        security._home_targets_cache.clear()

    for listed_before in (False, True):
        if listed_before:
            _settled()
            denied[0] = False
            # The drive's last listing failed; a build does not wait for its next one, held here.
            monkeypatch.setattr(
                security_paths,
                "_PATH_RESOLVE_REBUILD_TIMEOUT_SECS",
                3600.0,  # flake-ok: never waited on; it only has to outlast the bounded join
            )
            hold.set()
            security._home_targets_cache.clear()
            checker = threading.Thread(target=lambda: security.sensitive_path_refusal(project))
            checker.start()
            checker.join(FALLBACK_TIMEOUT_SECS)
            waited = checker.is_alive()
            started = entered.wait(FALLBACK_TIMEOUT_SECS)  # while held, so the listing sees it
            release.set()
            checker.join(FALLBACK_TIMEOUT_SECS)
            hold.clear()
            assert started, "the build started the drive's next listing"
            assert not waited, "a fenced drive's next listing is not waited for"
            _settled()
            security._home_targets_cache.clear()
            refusal = security.sensitive_path_refusal(secret)
            assert refusal and not security.is_unverifiable_path_refusal(refusal)
            assert security.sensitive_path_refusal(project) is None
            denied[0] = True
            _listed_again()
        # A listing that fails for a reason other than a missing folder fences the floor
        # entries in every profile of the folder, one no listing named included.
        security._home_targets_cache.clear()
        refusal = security.sensitive_path_refusal(newcomer)
        assert refusal and security.is_unverifiable_path_refusal(refusal)
        assert security.is_sensitive_resolved_path(newcomer) is True
        assert security.sensitive_path_refusal(project) is None
        assert security.is_sensitive_resolved_path(project) is False
        assert security.path_contains_sensitive(str(held / "dev"))
        # The store a good listing found stays refused, as a match.
        refusal = security.sensitive_path_refusal(secret)
        assert (refusal is not None) is listed_before
        assert not (refusal and security.is_unverifiable_path_refusal(refusal))
    # A mount table that is there but cannot be read is a missing one: /mnt/c/Users alone.
    mountinfo.unlink()
    mountinfo.mkdir()
    notes = str(tmp_path / "home" / "notes.txt")
    for check in (security.sensitive_path_refusal, security.is_sensitive_resolved_path):
        security._home_targets_cache.clear()
        assert not check(notes)
        assert not check(newcomer), "the drive the table named is not listed"
        assert check(str(profile / ".aws" / "credentials"))


def test_a_drive_that_missed_once_is_listed_again_once_its_listing_returns(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _wsl_profile(monkeypatch, tmp_path)
    held = _mounted(tmp_path)
    drive = held.parent
    listed = security_paths._profiles_under
    gate = threading.Event()
    calls: list[str] = []

    def _held(users: str, devs: frozenset[int] | None) -> tuple[tuple[str, str], ...]:
        if users == str(held):
            calls.append(users)
            assert gate.wait(FALLBACK_TIMEOUT_SECS)
        return listed(users, devs)

    monkeypatch.setattr(security_paths, "_profiles_under", _held, raising=False)
    monkeypatch.setattr(
        security_paths,
        "_PATH_RESOLVE_REBUILD_TIMEOUT_SECS",
        0.05,  # flake-ok: the listing is held until the test releases it, so it always runs out
    )
    # A wide grace, so the rebuild that waited out the held listing still has time for the rest.
    monkeypatch.setattr(security_paths, "_PATH_RESOLVE_GRACE_FACTOR", 100.0)
    leaf = str(held / "dev" / ".aws" / "credentials")
    key = (str(held), frozenset({os.stat(drive).st_dev}))
    try:
        refusal = security.sensitive_path_refusal(leaf)
        assert refusal and security.is_unverifiable_path_refusal(refusal)
    finally:
        gate.set()
    security_paths._wsl_listing[key][0].result(FALLBACK_TIMEOUT_SECS)
    monkeypatch.setattr(
        security_paths,
        "_PATH_RESOLVE_REBUILD_TIMEOUT_SECS",
        FALLBACK_TIMEOUT_SECS,  # flake-ok: the build does not wait on it, as the drive answered
    )
    # The first build after the late listing returned takes its answer and lists the drive again.
    security._home_targets_cache.clear()
    refusal = security.sensitive_path_refusal(leaf)
    assert refusal and not security.is_unverifiable_path_refusal(refusal)
    security_paths._wsl_listing[key][0].result(FALLBACK_TIMEOUT_SECS)
    assert calls == [str(held)] * 2
    assert not any(str(held).casefold() in t for _, t in security._home_targets_cache.values())


def test_each_users_folder_is_listed_once_per_build(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = _wsl_profile(monkeypatch, tmp_path, ttl=FALLBACK_TIMEOUT_SECS)
    drive = _mounted(tmp_path).parent
    listed = security_paths._profiles_under
    calls: list[str] = []

    def _counted(users: str, devs: frozenset[int] | None) -> tuple[tuple[str, str], ...]:
        if users.startswith(str(tmp_path) + os.sep):  # not a listing another test left running
            calls.append(users)
        return listed(users, devs)

    monkeypatch.setattr(security_paths, "_profiles_under", _counted, raising=False)
    floor = security_paths._SENSITIVE_HOME_DIRS
    leaf = os.path.join(drive, "Users", "dev", ".aws").casefold()
    key = (str(drive / "Users"), frozenset({os.stat(drive).st_dev}))
    # One listing serves the key and both passes of a build, so a slow drive is waited for once
    # a build; the inline gate resolves the roots again under its lock, within that listing.
    for inline in (False, True):
        security._home_targets_cache.clear()
        security_paths._wsl_listed.clear()  # each build lists each users folder afresh
        calls.clear()
        assert leaf in security_paths._home_dir_targets(floor, inline=inline)
        # A drive that answered is listed again without a wait, so its job is joined here.
        security_paths._wsl_listing[key][0].result(FALLBACK_TIMEOUT_SECS)
        assert sorted(calls) == sorted([str(profile.parent), str(drive / "Users")]), inline


def test_a_wedged_mount_table_read_holds_one_thread_and_later_checks_list_mnt_c_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = _wsl_profile(monkeypatch, tmp_path)
    path = str(tmp_path / "home" / "notes.txt")
    leaf = str(profile / ".aws" / "credentials")
    real = security_paths._wsl_users_folders
    gate = threading.Event()
    entered = threading.Event()
    readers: list[int] = []

    def _held() -> dict[str, frozenset[int] | None]:
        readers.append(threading.get_ident())
        entered.set()
        assert gate.wait(FALLBACK_TIMEOUT_SECS)
        return real()

    monkeypatch.setattr(security_paths, "_wsl_users_folders", _held, raising=False)
    monkeypatch.setattr(
        security_paths,
        "_PATH_RESOLVE_REBUILD_TIMEOUT_SECS",
        0.05,  # flake-ok: the read is held until the test releases it, so it always runs out
    )
    first: list[str | None] = []
    later: list[str | None] = []
    checker = threading.Thread(target=lambda: first.append(security.sensitive_path_refusal(path)))
    caller = threading.Thread(
        target=lambda: later.extend(security.sensitive_path_refusal(p) for p in (path, leaf))
    )
    try:
        checker.start()
        assert entered.wait(FALLBACK_TIMEOUT_SECS)
        assert readers[0] != checker.ident, "the mount table is read off the checking thread"
        checker.join(FALLBACK_TIMEOUT_SECS)
        assert not checker.is_alive()
        # The check that waited the read out spent its budget on it, as on a wedged listing.
        assert first and first[0] and security.is_unverifiable_path_refusal(first[0])
        slot = security_paths._wsl_listing[security_paths._MOUNTINFO]
        waited = slot[0].exception
        waits: list[float | None] = []

        def _spied(timeout: float | None = None) -> BaseException | None:
            waits.append(timeout)
            return waited(timeout)

        monkeypatch.setattr(slot[0], "exception", _spied)
        # The second check looks the stalled read up without waiting; the join only bounds it.
        monkeypatch.setattr(
            security_paths,
            "_PATH_RESOLVE_REBUILD_TIMEOUT_SECS",
            3600.0,  # flake-ok: never waited on; it only has to outlast the bounded join
        )
        caller.start()
        caller.join(FALLBACK_TIMEOUT_SECS)
        assert not caller.is_alive(), "a read past its deadline is not waited on again"
        assert waits and set(waits) == {0.0}, "a read past its deadline is looked up at once"
    finally:
        gate.set()
        for thread in (checker, caller):
            if thread.ident is not None:
                thread.join(FALLBACK_TIMEOUT_SECS)
    slot[0].result(FALLBACK_TIMEOUT_SECS)
    # A read that missed the deadline is read as a missing table: /mnt/c/Users alone.
    assert later[0] is None
    assert later[1] and not security.is_unverifiable_path_refusal(later[1])
    assert len(readers) == 1, "the wedged read is not started again"
    # Once it has returned, the next build reads the table afresh and decides normally.
    security._home_targets_cache.clear()
    assert security.sensitive_path_refusal(path) is None
    assert len(readers) > 1


def test_an_inline_check_decides_other_paths_while_one_drive_listing_is_held(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = _wsl_profile(monkeypatch, tmp_path)
    drive = tmp_path / "d"
    held = drive / "Users"
    (held / "dev" / "Projects").mkdir(parents=True)
    point = str(drive).replace(" ", "\\040")
    (tmp_path / "mountinfo").write_text(
        f"73 62 {_dev(drive)} / {point} rw - drvfs D: rw,uid=1000\n", encoding="utf-8"
    )
    listed = security_paths._profiles_under
    table = security_paths._wsl_users_folders
    gate = threading.Event()
    listers: list[int] = []
    readers: list[int] = []
    fixed: list[int] = []

    def _held(users: str, devs: frozenset[int] | None) -> tuple[tuple[str, str], ...]:
        if users == str(profile.parent):
            fixed.append(threading.get_ident())
        if users == str(held):
            listers.append(threading.get_ident())
            assert gate.wait(FALLBACK_TIMEOUT_SECS)
        return listed(users, devs)

    def _read() -> dict[str, frozenset[int] | None]:
        readers.append(threading.get_ident())
        return table()

    monkeypatch.setattr(security_paths, "_profiles_under", _held, raising=False)
    monkeypatch.setattr(security_paths, "_wsl_users_folders", _read, raising=False)
    monkeypatch.setattr(
        security_paths,
        "_PATH_RESOLVE_REBUILD_TIMEOUT_SECS",
        0.05,  # flake-ok: the listing is held until the test releases it, so it always runs out
    )
    leaf = os.path.realpath(held / "dev" / ".aws" / "credentials")
    project = os.path.realpath(held / "dev" / "Projects" / "app.py")
    expected = {
        os.path.realpath(tmp_path / "home" / "notes.txt"): False,
        leaf: True,
        project: False,
        os.path.realpath(profile / ".aws" / "credentials"): True,
    }
    answers: dict[str, bool] = {}
    checker = threading.Thread(
        target=lambda: answers.update({p: security.is_sensitive_resolved_path(p) for p in expected})
    )
    try:
        checker.start()
        checker.join(FALLBACK_TIMEOUT_SECS)
        assert not checker.is_alive(), "an inline check waits a bounded time, not for the drive"
        assert answers == expected, "only the floor entries in the held drive's profiles refuse"
        assert set(readers) == {checker.ident}, "the mount table is read on the checking thread"
        assert set(fixed) == {checker.ident}, "the fixed folder is listed on the checking thread"
    finally:
        gate.set()
        if checker.ident is not None:
            checker.join(FALLBACK_TIMEOUT_SECS)
    security_paths._wsl_listing[(str(held), frozenset({os.stat(drive).st_dev}))][0].result(
        FALLBACK_TIMEOUT_SECS
    )
    assert listers and checker.ident not in listers, "the drive is listed off that thread"
    # Once it has returned, the next build waits for a new listing, which answers at once.
    security._home_targets_cache.clear()
    assert security.is_sensitive_resolved_path(leaf) is True
    assert security.is_sensitive_resolved_path(project) is False


def test_a_drive_that_leaves_the_mount_table_is_not_refused_by_the_next_build(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _wsl_profile(monkeypatch, tmp_path)
    drive = tmp_path / "d"
    (drive / "Users" / "dev").mkdir(parents=True)
    mountinfo = tmp_path / "mountinfo"
    point = str(drive).replace(" ", "\\040")
    row = f"73 62 {_dev(drive)} / {point} rw - drvfs D: rw,uid=1000\n"
    mountinfo.write_text(row, encoding="utf-8")
    leaf = str(drive / "Users" / "dev" / ".aws" / "credentials")
    assert security.sensitive_path_refusal(leaf) is not None
    # A job's cleanup unmounts the drive: the next build lists it no more.
    mountinfo.write_text("", encoding="utf-8")
    security._home_targets_cache.clear()
    assert security.sensitive_path_refusal(leaf) is None


def test_a_drive_covered_by_another_file_system_gives_no_profile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _wsl_profile(monkeypatch, tmp_path)
    drive = tmp_path / "d"
    (drive / "Users" / "dev").mkdir(parents=True)
    st = os.stat(drive)
    # The table records the drive's device; the folder shows another: a Linux tree over it.
    dev = f"{os.major(st.st_dev)}:{os.minor(st.st_dev) + 1}"
    point = str(drive).replace(" ", "\\040")
    (tmp_path / "mountinfo").write_text(
        f"73 62 {dev} / {point} rw - drvfs D: rw,uid=1000\n", encoding="utf-8"
    )
    leaf = str(drive / "Users" / "dev" / ".aws" / "credentials")
    assert security.sensitive_path_refusal(leaf) is None
    assert security.is_sensitive_write_path(leaf) is False


def test_a_drive_stacked_over_another_at_one_point_gives_its_profiles(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _wsl_profile(monkeypatch, tmp_path)
    drive = tmp_path / "d"
    (drive / "Users" / "dev").mkdir(parents=True)
    st = os.stat(drive)
    covered = f"{os.major(st.st_dev)}:{os.minor(st.st_dev) + 1}"
    point = str(drive).replace(" ", "\\040")
    # E: is stacked over D: at one point, and the table lists it first.
    (tmp_path / "mountinfo").write_text(
        f"74 73 {_dev(drive)} / {point} rw - drvfs E: rw,uid=1000\n"
        f"73 62 {covered} / {point} rw - drvfs D: rw,uid=1000\n",
        encoding="utf-8",
    )
    leaf = str(drive / "Users" / "dev" / ".aws" / "credentials")
    assert security.sensitive_path_refusal(leaf) is not None
    assert security.is_sensitive_write_path(leaf) is True


def _second_drive(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str) -> Path:
    """A second drive in the mount table whose users folder a ``Users`` ACL denies listing."""
    held = _mounted(tmp_path, name)
    listed = security_paths._profiles_under

    def _denied(users: str, devs: frozenset[int] | None) -> tuple[tuple[str, str], ...]:
        if users == str(held):
            raise PermissionError(13, "Permission denied", users)
        return listed(users, devs)

    monkeypatch.setattr(security_paths, "_profiles_under", _denied, raising=False)
    return held


def test_a_check_that_could_not_finish_holds_a_conductor_spec_instead_of_replacing_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _wsl_profile(monkeypatch, tmp_path)
    # An agents folder inside a floor entry of a profile on a fenced drive.
    agents_dir = _second_drive(monkeypatch, tmp_path, "d") / "dev" / ".kiro" / "crew" / "work"
    agents_dir.mkdir(parents=True)
    monkeypatch.setattr(agent_discovery, "_sel", lambda: MagicMock())
    spec = agents_dir / "conductor.json"
    # ``@notes/search`` is the user's own entry, which a written-afresh spec would drop.
    spec.write_text(json.dumps({"allowedTools": ["@notes/search"]}), encoding="utf-8")
    before = spec.read_bytes()
    real = str(spec.resolve())
    # The file tools still refuse it.
    assert security.is_sensitive_resolved_path(real) is True
    assert security.is_sensitive_canonical_path(real) is True
    # The two spec readers read it as a sensitive target; the installer holds it.
    shape = agent._spec_path_shape_refusal(spec, agents_dir)
    assert shape == "the path resolves to a sensitive target"
    with pytest.raises(agent_discovery.SensitiveAgentSpecPathError):
        agent_discovery.read_agent_spec_strict(spec, operation="test", source="unknown")
    with pytest.raises(conductor_agents._SpecUnusable) as unusable:
        conductor_agents._spec_to_replace_once(spec, agents_dir)
    assert unusable.value.replace is False
    assert unusable.value.cause.endswith("which the bounded sensitive-path check did not confirm")
    assert spec.read_bytes() == before


def test_a_spec_refusal_the_bounded_gate_does_not_word_as_a_match_holds_a_conductor_spec(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    spec = agents_dir / "conductor.json"
    spec.write_text(json.dumps({"allowedTools": ["@notes/search"]}), encoding="utf-8")
    before = spec.read_bytes()
    # The spec reader's first look refuses (as one that read a stall which then
    # cleared), and the bounded gate finds no match.
    monkeypatch.setattr(agent_discovery, "is_sensitive_canonical_path", lambda _p: True)
    monkeypatch.setattr(agent_discovery, "_sel", lambda: MagicMock())
    monkeypatch.setattr(security, "sensitive_path_refusal", lambda _p, _base=None: None)
    with pytest.raises(conductor_agents._SpecUnusable) as unusable:
        conductor_agents._spec_to_replace_once(spec, agents_dir)
    assert unusable.value.replace is False
    assert spec.read_bytes() == before
    # A match the bounded gate words as one keeps the sensitive class: replaced.
    monkeypatch.setattr(security, "sensitive_path_refusal", lambda p, _base=None: f"Blocked: {p}")
    with pytest.raises(conductor_agents._SpecUnusable) as unusable:
        conductor_agents._spec_to_replace_once(spec, agents_dir)
    assert unusable.value.replace is True
    assert "did not confirm" not in unusable.value.cause
    # A share refusal is no sensitive target: replaced, and the bounded gate is not asked.
    share = agent_discovery.SensitiveAgentSpecPathError(
        f"{spec} names a share outside the trusted roots"
    )
    monkeypatch.setattr(agent_discovery, "read_agent_spec_strict", MagicMock(side_effect=share))
    monkeypatch.setattr(security, "sensitive_path_refusal", MagicMock(side_effect=AssertionError))
    with pytest.raises(conductor_agents._SpecUnusable) as unusable:
        conductor_agents._spec_to_replace_once(spec, agents_dir)
    assert unusable.value.replace is True


@pytest.mark.parametrize("trigger", ["table", "fence"])
def test_a_start_reads_a_fenced_drive_or_an_unreadable_table_as_main_does(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, trigger: str
) -> None:
    _wsl_profile(monkeypatch, tmp_path)
    held = _second_drive(monkeypatch, tmp_path, f"d-start-{trigger}")
    agents_dir, project = held / "dev" / "agents", held / "dev" / "Projects"
    agents_dir.mkdir()
    project.mkdir()
    if trigger == "table":  # a mount table that is there but cannot be read
        (tmp_path / "mountinfo").unlink()
        (tmp_path / "mountinfo").mkdir()
    monkeypatch.setattr(agent_discovery, "_sel", lambda: MagicMock())
    # A crew-bound spec Kiro Crew does not own, within the ceiling, and a conductor-like one.
    spec = agents_dir / "pkg-reviewer.json"
    spec.write_text(
        json.dumps({"name": "pkg-reviewer", "allowedTools": ["web_search"]}), encoding="utf-8"
    )
    conductor = agents_dir / "conductor.json"
    conductor.write_text(json.dumps({"allowedTools": ["@notes/search"]}), encoding="utf-8")
    before = (spec.read_bytes(), conductor.read_bytes())
    monkeypatch.setattr(agent, "kiro_agents_dir_path", lambda: agents_dir)
    monkeypatch.setattr(agent, "agent_spec_path", lambda name: agents_dir / f"{name}.json")
    monkeypatch.setattr(agent_state, "all_fork_info", lambda: {})
    monkeypatch.setattr(agent_state, "get_capabilities", lambda _name: None)
    cfg = SimpleNamespace(agents={"reviewer-crew": SimpleNamespace(kiro_agent="pkg-reviewer")})
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: cfg))
    monkeypatch.setattr(agent, "_fork_refresh_failed", frozenset())
    monkeypatch.setattr(fork_refresh, "_shared_template_held", False)
    monkeypatch.setattr(fork_refresh, "_shared_template_hold_record", None)
    # The spec, its agents folder and the project folder are no sensitive target, as on main.
    assert security.is_sensitive_canonical_path(str(spec.resolve())) is False
    assert security.sensitive_path_refusal(str(project)) is None
    # A kiro-cli start: the project-folder check and the spec check.
    assert managed_agent_shadow.scan_project_claims(project, lambda _spec: None) is None
    assert fork_refresh._read_for_pass(spec, agents_dir) == (spec.read_bytes(), False)
    fork_refresh.require_shared_template_within_ceiling("pkg-reviewer", ACP_BACKEND_KIRO)
    # A skill view, a KAS start, a start with saved capabilities and the conductor installer.
    assert fork_refresh._view_over_ceiling("pkg-reviewer", "pkg-reviewer") == frozenset()
    assert kas_agents.load_agent_spec(agents_dir, "pkg-reviewer")["name"] == "pkg-reviewer"
    assert agent_capabilities._read_spec(spec)["name"] == "pkg-reviewer"
    replaced = conductor_agents._spec_to_replace_once(conductor, agents_dir)
    assert replaced and replaced["allowedTools"] == ["@notes/search"]
    assert (spec.read_bytes(), conductor.read_bytes()) == before
    # A floor entry there is still refused while its drive is fenced; not once the table
    # cannot be read, as main never reads it.
    refusal = security.sensitive_path_refusal(str(held / "dev" / ".aws" / "credentials"))
    assert (refusal is not None) is (trigger == "fence")
    assert not refusal or security.is_unverifiable_path_refusal(refusal)


def test_a_fenced_build_logs_the_floor_expiry_and_its_reason(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _wsl_profile(monkeypatch, tmp_path)
    _second_drive(monkeypatch, tmp_path, "d")
    logger = logging.getLogger("kiro_crew.security.paths")
    records, level = BufferingHandler(1024), logger.level
    security_paths._home_targets_pin_state.clear()
    logger.addHandler(records)
    logger.setLevel(logging.INFO)
    try:
        built = security_paths._home_dir_targets(security_paths._SENSITIVE_HOME_DIRS)
        # The same tier with a link resolved as well names both reasons.
        security_paths._report_expiry_pin(security_paths._SENSITIVE_HOME_DIRS, True, fenced=True)
    finally:
        logger.removeHandler(records)
        logger.setLevel(level)
        security_paths._home_targets_pin_state.clear()
    assert getattr(built, "resolution_differed", None) is False, "no path resolved via a link"
    lines = [r.getMessage() for r in records.buffer if "(read tier)" in r.getMessage()]
    assert "pinned to the" in lines[0] and "because a WSL drive is fenced, so" in lines[0], lines
    assert "a symlink and a WSL drive is fenced, so" in lines[-1], lines
    assert not any("cost-tracking expiry in force" in line for line in lines), lines
