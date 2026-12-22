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

import errno
import os
import sys
import threading
from pathlib import Path

import pytest

from kiro_crew import sandbox_probe, security
from kiro_crew.security import paths as security_paths
from kiro_crew.security import paths_targets
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, default_timeout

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
    # Each decision reads the folder here; one test below covers a listing answering later.
    monkeypatch.setattr(security_paths, "_WSL_LISTING_TTL_SECS", 0.0, raising=False)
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
    os.symlink(profile.parent / "desktop.ini", profile.parent / "shortcut")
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
    profile = _wsl_profile(monkeypatch, tmp_path)
    listed = security_paths._profiles_under
    calls: list[str] = []

    def _counted(users: str) -> tuple[tuple[str, str], ...]:
        calls.append(users)
        return listed(users)

    monkeypatch.setattr(security_paths, "_profiles_under", _counted, raising=False)
    # A listing answers for the whole run here, as one does for a burst of checks.
    monkeypatch.setattr(
        security_paths,
        "_WSL_LISTING_TTL_SECS",
        3600.0,  # flake-ok: it only has to outlast the checks below
        raising=False,
    )
    leaf = str(profile / ".aws" / "credentials")
    for _ in range(20):
        assert security.sensitive_path_refusal(leaf) is not None
        assert security.is_sensitive_write_path(leaf) is True
        assert security.is_sensitive_resolved_path(leaf) is True
    assert len(calls) == 1
    # Once that listing is older than its time, the next check reads the folder again.
    monkeypatch.setattr(security_paths, "_WSL_LISTING_TTL_SECS", 0.0, raising=False)
    assert security.sensitive_path_refusal(leaf) is not None
    assert len(calls) == 2


def test_a_users_folder_that_cannot_be_read_is_read_again_later(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _wsl_profile(monkeypatch, tmp_path)
    later = tmp_path / "Later"
    monkeypatch.setattr(security_paths, "_WSL_WINDOWS_USERS", str(later), raising=False)
    assert security_paths._wsl_windows_profiles() == ()
    (later / "dev").mkdir(parents=True)
    assert security_paths._wsl_windows_profiles() == ((str(later / "dev"), str(later / "dev")),)


def test_a_listing_that_fails_after_a_good_one_keeps_the_profiles_it_listed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = _wsl_profile(monkeypatch, tmp_path)
    leaf = str(profile / ".aws" / "credentials")
    # One good listing; the helper keeps none past it, so each check below lists again.
    assert security.sensitive_path_refusal(leaf) is not None

    def _fails(users: str) -> tuple[tuple[str, str], ...]:
        raise OSError(errno.EIO, "Input/output error", users)

    monkeypatch.setattr(security_paths, "_profiles_under", _fails, raising=False)
    assert security.sensitive_path_refusal(leaf) is not None
    assert security.is_sensitive_write_path(leaf) is True
    assert security.is_sensitive_resolved_path(leaf) is True
    # A folder with no listing kept gives no profile when it fails.
    other = str(tmp_path / "Other")
    monkeypatch.setattr(security_paths, "_WSL_WINDOWS_USERS", other, raising=False)
    assert security_paths._wsl_windows_profiles() == ()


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
    assert junction not in {link for link, _ in security_paths._wsl_windows_profiles()}


@pytest.mark.parametrize(
    ("error", "unresolved"), [(errno.EIO, False), (errno.ENOENT, False), (errno.EIO, True)]
)
def test_a_junction_that_cannot_be_resolved_after_its_stat_keeps_its_spelling(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, error: int, unresolved: bool
) -> None:
    # The link reached a folder, then the strict resolve failed (an I/O error, or the link
    # changed in between): with no earlier listing, its spelling as far as it resolves counts,
    # or the link as written when even that cannot be read.
    profile = _wsl_profile(monkeypatch, tmp_path)
    moved = tmp_path / "profiles" / "alice"
    moved.mkdir(parents=True)
    junction = str(profile.parent / "alice")
    os.symlink(moved, junction)
    real_realpath = os.path.realpath

    def _realpath(path: str, *, strict: bool = False) -> str:
        if path == junction and (strict or unresolved):
            raise OSError(error, os.strerror(error), junction)
        return real_realpath(path, strict=strict)

    monkeypatch.setattr(os.path, "realpath", _realpath)
    leaf = os.path.join(junction if unresolved else str(moved), ".aws", "credentials")
    assert security.sensitive_path_refusal(leaf) is not None
    assert security.is_sensitive_write_path(leaf) is True
    assert security.is_sensitive_resolved_path(leaf) is True


def test_a_listing_that_times_out_after_a_good_one_keeps_its_profiles_or_refuses(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = _wsl_profile(monkeypatch, tmp_path)
    leaf = str(profile / ".aws" / "credentials")
    assert security.sensitive_path_refusal(leaf) is not None

    def _times_out(users: str) -> tuple[tuple[str, str], ...]:
        raise TimeoutError(errno.ETIMEDOUT, "Connection timed out", users)

    monkeypatch.setattr(security_paths, "_profiles_under", _times_out, raising=False)
    # With no deadline the check answers with the last listing; under one it refuses.
    assert security.is_sensitive_resolved_path(leaf) is True
    assert security.sensitive_path_refusal(leaf) is not None
    assert security.sensitive_path_refusal(str(profile / "Projects" / "a.txt")) is not None


def test_a_listing_that_times_out_answers_the_checks_after_it_without_listing_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _wsl_profile(monkeypatch, tmp_path)
    calls: list[str] = []

    def _times_out(users: str) -> tuple[tuple[str, str], ...]:
        calls.append(users)
        raise TimeoutError(errno.ETIMEDOUT, "Connection timed out", users)

    monkeypatch.setattr(security_paths, "_profiles_under", _times_out, raising=False)
    monkeypatch.setattr(
        security_paths,
        "_WSL_LISTING_TTL_SECS",
        3600.0,  # flake-ok: it only has to outlast the checks below
        raising=False,
    )
    path = str(tmp_path / "home" / "notes.txt")
    for _ in range(3):
        # With no deadline the check answers with no profile; under one it refuses.
        assert security.is_sensitive_resolved_path(path) is False
        refusal = security.sensitive_path_refusal(path)
        assert refusal and security.is_unverifiable_path_refusal(refusal)
    assert len(calls) == 1, "a listing that timed out answers the checks in its time"


def test_a_listing_under_a_deadline_runs_on_a_thread_of_its_own(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = _wsl_profile(monkeypatch, tmp_path)
    listed = security_paths._profiles_under
    names: list[str] = []

    def _named(users: str) -> tuple[tuple[str, str], ...]:
        names.append(threading.current_thread().name)
        return listed(users)

    monkeypatch.setattr(security_paths, "_profiles_under", _named, raising=False)
    assert security.sensitive_path_refusal(str(profile / ".aws" / "credentials")) is not None
    assert len(names) == 1
    # A check with no deadline may wait on this listing, so it must not queue behind the
    # lookups the resolver pool's fallback threads hold.
    assert not names[0].startswith("mc-pathres"), names[0]


def test_a_missing_users_folder_is_listed_once_while_its_listing_is_kept(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _wsl_profile(monkeypatch, tmp_path)
    missing = str(tmp_path / "Missing")
    monkeypatch.setattr(security_paths, "_WSL_WINDOWS_USERS", missing, raising=False)
    monkeypatch.setattr(
        security_paths,
        "_WSL_LISTING_TTL_SECS",
        3600.0,  # flake-ok: it only has to outlast the checks below
        raising=False,
    )
    listed = security_paths._profiles_under
    calls: list[str] = []

    def _counted(users: str) -> tuple[tuple[str, str], ...]:
        calls.append(users)
        return listed(users)

    monkeypatch.setattr(security_paths, "_profiles_under", _counted, raising=False)
    path = str(tmp_path / "home" / "notes.txt")
    assert security.sensitive_path_refusal(path) is None
    assert security.is_sensitive_resolved_path(path) is False
    assert len(calls) == 1
    assert security_paths._wsl_windows_profiles() == ()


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
    # The path itself resolves in this process, so only the listing waits on the deadline.
    monkeypatch.setattr(
        security_paths, "_resolved_spellings", security_paths._resolved_spellings_inline
    )
    # The listing waits under the roots' deadline.
    monkeypatch.setattr(
        security_paths,
        "_PATH_RESOLVE_TIMEOUT_SECS",
        0.2,  # flake-ok: the held listing always runs out; nothing else waits on it
    )
    later: list[str | None] = []
    caller = threading.Thread(target=lambda: later.append(security.sensitive_path_refusal(path)))
    try:
        first = security.sensitive_path_refusal(path)
        assert first and security.is_unverifiable_path_refusal(first)
        # A second full wait would outlast the join below: only a refusal at once returns.
        monkeypatch.setattr(
            security_paths,
            "_PATH_RESOLVE_TIMEOUT_SECS",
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
    monkeypatch.setattr(security_paths, "_PATH_RESOLVE_TIMEOUT_SECS", default_timeout())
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

    def _first_held(users: str) -> tuple[tuple[str, str], ...]:
        found = listed(users)
        calls.append(found)
        if len(calls) == 1:
            entered.set()
            assert gate.wait(FALLBACK_TIMEOUT_SECS)
        return found

    monkeypatch.setattr(security_paths, "_profiles_under", _first_held, raising=False)
    monkeypatch.setattr(
        security_paths,
        "_WSL_LISTING_TTL_SECS",
        3600.0,  # flake-ok: it only has to outlast the checks below
        raising=False,
    )
    leaf = str(profile / ".aws" / "credentials")
    walked: list[bool] = []
    # A worker-thread walk has no deadline, so it lists on its own thread.
    walker = threading.Thread(
        target=lambda: walked.append(security.is_sensitive_resolved_path(leaf))
    )
    try:
        walker.start()
        assert entered.wait(FALLBACK_TIMEOUT_SECS)
        monkeypatch.setattr(
            security_paths, "_resolved_spellings", security_paths._resolved_spellings_inline
        )
        monkeypatch.setattr(
            security_paths,
            "_PATH_RESOLVE_TIMEOUT_SECS",
            0.2,  # flake-ok: the held listing always outlasts it; nothing else waits on it
        )
        # A file-tool gate waits on the walk's listing, up to its own deadline.
        bounded = security.sensitive_path_refusal(str(tmp_path / "home" / "notes.txt"))
    finally:
        gate.set()
        if walker.ident is not None:
            walker.join(FALLBACK_TIMEOUT_SECS)
    assert not walker.is_alive()
    assert len(calls) == 1, "no listing runs beside the one in flight"
    assert bounded and security.is_unverifiable_path_refusal(bounded)
    last = security_paths._wsl_listed[0]
    assert last is not None and last[2] == calls[0]
    assert walked == [True]


def test_a_listing_that_returns_after_its_check_ran_out_answers_the_next_check(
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
        security_paths, "_resolved_spellings", security_paths._resolved_spellings_inline
    )
    monkeypatch.setattr(
        security_paths,
        "_PATH_RESOLVE_TIMEOUT_SECS",
        0.2,  # flake-ok: the held listing always outlasts it; nothing else waits on it
    )
    try:
        first = security.sensitive_path_refusal(path)
        assert first and security.is_unverifiable_path_refusal(first)
    finally:
        gate.set()
    pending = security_paths._wsl_listing[0]
    assert pending is not None
    pending[1].result(FALLBACK_TIMEOUT_SECS)
    # The listing kept what it read when it returned, so it answers the next check.
    monkeypatch.setattr(
        security_paths,
        "_WSL_LISTING_TTL_SECS",
        3600.0,  # flake-ok: it only has to outlast the check below
        raising=False,
    )
    monkeypatch.setattr(
        security_paths,
        "_PATH_RESOLVE_TIMEOUT_SECS",
        default_timeout(),  # the roots' child call waits on it; no listing runs
    )
    security._home_targets_cache.clear()
    assert security.sensitive_path_refusal(path) is None
    assert len(calls) == 1, "a listing that returned after its check gave up is kept"


def test_a_listing_that_raises_frees_the_folder_for_the_next_check(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = _wsl_profile(monkeypatch, tmp_path)
    listed = security_paths._profiles_under
    calls: list[str] = []

    def _fails_first(users: str) -> tuple[tuple[str, str], ...]:
        calls.append(users)
        if len(calls) == 1:
            raise RuntimeError("the first listing fails")
        return listed(users)

    monkeypatch.setattr(security_paths, "_profiles_under", _fails_first, raising=False)
    # So each check below reads the folder once: a listing that raises a non-OSError keeps
    # nothing.
    monkeypatch.setattr(
        security_paths,
        "_WSL_LISTING_TTL_SECS",
        3600.0,  # flake-ok: it only has to outlast the checks below
        raising=False,
    )
    leaf = str(profile / ".aws" / "credentials")
    with pytest.raises(RuntimeError):
        security.is_sensitive_resolved_path(leaf)
    pending = security_paths._wsl_listing[0]
    assert pending is None or pending[1].done(), "a listing that raised leaves nothing to wait on"
    assert security.is_sensitive_resolved_path(leaf) is True
    assert len(calls) == 2
