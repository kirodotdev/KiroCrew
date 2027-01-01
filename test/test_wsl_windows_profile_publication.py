"""On a WSL host each check answers with the newest finished listing of each key.

``paths_wsl_profiles._wsl_windows_profiles`` keeps no answer: a check composes its own from
the newest listing of /mnt/c/Users, of the mount table and of each other users folder as
they stand once its waits are over, so a check that finishes last never puts back an older
listing of any of them, whichever of two overlapping checks made the newer one, and a check
whose drive slot another check dropped meanwhile answers with the listing it waited for. A users
folder that went missing leaves no profile from before for a later failed listing to fall
back on. A listing that cannot read a junction gives it the target of the newest listing
published when it publishes, not the one there when it started, and a drive's users folder
that went missing leaves it none. A listing that never returns is lost after a fixed time:
the checks after it list again and decide, its late answer replaces nothing, and lost
listings hold a capped number of threads. A mount table read that misses its deadline answers
with the drives of the table's last read, so a drive listed before stays protected.
"""

from __future__ import annotations

import errno
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from test_wsl_windows_profile_floor import _dev, _failing_stat, _mounted, _wsl_profile
from wsl_windows_profile_helpers import _path_gate_defaults  # noqa: F401 - autouse

from kiro_crew import security
from kiro_crew.security import paths as security_paths
from kiro_crew.security import paths_wsl_profiles
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="WSL paths are POSIX")


@pytest.mark.parametrize(
    "newer_first",
    [
        pytest.param(True, id="newer-lists-first"),
        pytest.param(False, id="older-answers-first"),
    ],
)
def test_a_check_answers_with_the_newest_mnt_c_users_listing_whichever_finishes_last(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, newer_first: bool
) -> None:
    users = _wsl_profile(monkeypatch, tmp_path).parent
    old, new = tmp_path / "D" / "alice", tmp_path / "E" / "alice"
    old.mkdir(parents=True)
    new.mkdir(parents=True)
    link = users / "alice"
    os.symlink(old, link)
    real = security_paths._wsl_users_folders
    entered, gate = threading.Event(), threading.Event()

    def _first_held() -> dict[str, frozenset[int] | None]:
        if not entered.is_set():  # the bounded check's read; the inline check's runs at once
            entered.set()
            assert gate.wait(FALLBACK_TIMEOUT_SECS)
        return real()

    monkeypatch.setattr(security_paths, "_wsl_users_folders", _first_held, raising=False)
    monkeypatch.setattr(
        security_paths,
        "_PATH_RESOLVE_REBUILD_TIMEOUT_SECS",
        3600.0,  # flake-ok: never waited on; it only has to outlast the bounded join
    )
    leaf = os.path.realpath(new / ".aws" / "credentials")
    bounded: list[str | None] = []
    checker = threading.Thread(target=lambda: bounded.append(security.sensitive_path_refusal(leaf)))
    try:
        checker.start()
        assert entered.wait(FALLBACK_TIMEOUT_SECS)
        # The check starts its listing before it reads the table.
        with paths_wsl_profiles._WSL_LISTING_LOCK:
            listing = paths_wsl_profiles._wsl_fixed[0][0]
        listing.exception(FALLBACK_TIMEOUT_SECS)  # its listing still sees the old folder
        link.unlink()
        os.symlink(new, link)
        if not newer_first:
            gate.set()
            checker.join(FALLBACK_TIMEOUT_SECS)
        assert security.is_sensitive_resolved_path(leaf) is True  # lists the new folder
    finally:
        gate.set()
        if checker.ident is not None:
            checker.join(FALLBACK_TIMEOUT_SECS)
    assert not checker.is_alive()
    newest = paths_wsl_profiles._wsl_listed[str(users)][2]
    assert (str(link), os.path.realpath(new)) in newest
    assert (str(link), os.path.realpath(old)) not in newest
    (answer,) = bounded
    if newer_first:  # the newer listing that finished while it waited decides it
        assert answer is not None and not security.is_unverifiable_path_refusal(answer)
    else:  # it answered before the profile moved
        assert answer is None


@pytest.mark.parametrize(
    "users_moved",
    [
        # The order the review named: the check with the older /mnt/c/Users listing ends last.
        pytest.param(False, id="older-mnt-c-listing-ends-last"),
        # Its mirror: the check with the newer /mnt/c/Users listing, an older drive's, ends last.
        pytest.param(True, id="newer-mnt-c-listing-ends-last"),
    ],
)
def test_two_checks_sharing_one_listing_each_answer_with_each_key_s_newest_listing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, users_moved: bool
) -> None:
    fixed = _wsl_profile(monkeypatch, tmp_path).parent
    drive = _mounted(tmp_path)
    key = (str(drive), frozenset({os.stat(drive.parent).st_dev}))
    places = {name: tmp_path / name for name in ("c-old", "c-new", "d-old", "d-new")}
    for place in places.values():
        place.mkdir()
    bob, alice = fixed / "bob", drive / "alice"
    os.symlink(places["c-old"], bob)
    os.symlink(places["d-old"], alice)
    monkeypatch.setattr(
        security_paths,
        "_PATH_RESOLVE_REBUILD_TIMEOUT_SECS",
        3600.0,  # flake-ok: never waited out; every held listing is released by an event
        raising=False,
    )
    monkeypatch.setattr(
        security_paths,
        "_WSL_LISTING_LOST_SECS",
        3600.0,  # flake-ok: never waited out; the shared listing must stay the one in flight
        raising=False,
    )
    # A finished listing of each key, each profile link at its old folder; then the drive's moves.
    security_paths._wsl_windows_profiles()
    paths_wsl_profiles._wsl_listing[key][0].exception(FALLBACK_TIMEOUT_SECS)
    alice.unlink()
    os.symlink(places["d-new"], alice)
    x_read, x_go, d_held, d_go = (threading.Event() for _ in range(4))
    y_asked, y_go = threading.Event(), threading.Event()
    held = [False]
    tables, listed = security_paths._wsl_users_folders, security_paths._profiles_under
    answered = security_paths._answered
    x_answers: list[Any] = []
    y_answers: list[Any] = []

    def _wsl_users_folders() -> dict[str, frozenset[int] | None]:
        if threading.current_thread() is not inline and not x_read.is_set():  # X's table read
            x_read.set()
            assert x_go.wait(FALLBACK_TIMEOUT_SECS)
        return tables()

    def _profiles_under(folder: str, devs: frozenset[int] | None) -> Any:
        if folder == str(drive) and not held[0]:  # the drive's refresh the inline check starts
            held[0] = True
            d_held.set()
            assert d_go.wait(FALLBACK_TIMEOUT_SECS)
        return listed(folder, devs)

    def _answered(jobs: Any, deadline: float, *, carry: bool = False) -> Any:
        found = answered(jobs, deadline, carry=carry)
        if carry and threading.current_thread() is inline:  # it has the drive's old anchors
            y_asked.set()
            assert y_go.wait(FALLBACK_TIMEOUT_SECS)
        return found

    def _bounded() -> None:  # X: a check under a deadline of its own, on this thread alone
        budget = security_paths._child_budget
        budget.deadline = time.monotonic() + 3600.0  # flake-ok: a deadline no wait here reaches
        try:
            x_answers.append(security_paths._wsl_windows_profiles())
        finally:
            budget.deadline = None

    monkeypatch.setattr(security_paths, "_wsl_users_folders", _wsl_users_folders, raising=False)
    monkeypatch.setattr(security_paths, "_profiles_under", _profiles_under, raising=False)
    monkeypatch.setattr(security_paths, "_answered", _answered, raising=False)
    bounded = threading.Thread(target=_bounded)
    inline = threading.Thread(  # Y: a check with no deadline
        target=lambda: y_answers.append(security_paths._wsl_windows_profiles())
    )
    try:
        bounded.start()  # X lists /mnt/c/Users, then its mount table read is held
        assert x_read.wait(FALLBACK_TIMEOUT_SECS)
        with paths_wsl_profiles._WSL_LISTING_LOCK:
            shared = paths_wsl_profiles._wsl_fixed[0]
        shared[0].exception(FALLBACK_TIMEOUT_SECS)
        if users_moved:  # after X's listing, before Y's
            bob.unlink()
            os.symlink(places["c-new"], bob)
        inline.start()  # Y lists /mnt/c/Users again, and takes the drive's answer as it refreshes
        assert y_asked.wait(FALLBACK_TIMEOUT_SECS) and d_held.wait(FALLBACK_TIMEOUT_SECS)
        if not users_moved:  # Y ends first
            y_go.set()
            inline.join(FALLBACK_TIMEOUT_SECS)
        d_go.set()
        paths_wsl_profiles._wsl_listing[key][0].exception(FALLBACK_TIMEOUT_SECS)
        x_go.set()  # X takes the drive's answer after its refresh
        bounded.join(FALLBACK_TIMEOUT_SECS)
        y_go.set()
        inline.join(FALLBACK_TIMEOUT_SECS)
        assert not bounded.is_alive() and not inline.is_alive()
    finally:
        for event in (x_read, x_go, d_held, d_go, y_asked, y_go):
            event.set()
        for thread in (bounded, inline):
            if thread.ident is not None:
                thread.join(FALLBACK_TIMEOUT_SECS)
    for slot_key, slot in list(paths_wsl_profiles._wsl_listing.items()):
        if isinstance(slot_key, tuple) and slot_key[0] == str(drive):
            slot[0].exception(FALLBACK_TIMEOUT_SECS)

    def _at(link: Path, name: str) -> tuple[str, str]:
        return str(link), os.path.realpath(places[name])

    ((x_profiles, x_drive, _),) = x_answers
    ((y_profiles, y_drive, _),) = y_answers
    x_folders, y_folders = ({(p, real) for p, real, _ in a} for a in (x_drive, y_drive))
    # Y's /mnt/c/Users listing, the newer one, ended before either check composed its answer,
    # so it answers both, and the check that ended last does not put back X's.
    seen, gone = ("c-new", "c-old") if users_moved else ("c-old", "c-new")
    for profiles in (y_profiles, x_profiles):
        assert _at(bob, seen) in profiles and _at(bob, gone) not in profiles, seen
    # The drive listing X took after the refresh answers X, whichever check ended last.
    assert _at(alice, "d-new") in x_folders and _at(alice, "d-old") not in x_folders
    assert _at(alice, "d-old") in y_folders  # Y took the drive's answer before the refresh ended
    monkeypatch.setattr(
        security_paths,
        "_WSL_LISTING_TTL_SECS",
        3600.0,  # flake-ok: each key's newest listing decides the checks below, which list nothing
        raising=False,
    )
    security._home_targets_cache.clear()
    refusal = security.sensitive_path_refusal(str(places["d-new"] / ".aws" / "credentials"))
    assert refusal and not security.is_unverifiable_path_refusal(refusal)
    leaf = os.path.realpath(places[seen] / ".aws" / "credentials")
    assert security.is_sensitive_resolved_path(leaf) is True


def test_a_users_folder_that_went_missing_gives_no_old_profile_to_a_later_failed_listing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = _wsl_profile(monkeypatch, tmp_path)
    users = profile.parent
    assert (str(profile), str(profile)) in security_paths._wsl_windows_profiles()[0]
    away = users.rename(tmp_path / "Away")  # rename-ok: the test takes the folder away
    assert security_paths._wsl_windows_profiles()[0] == ()
    away.rename(users)  # rename-ok: the test puts the folder back
    listed = security_paths._profiles_under

    def _fails(folder: str, devs: frozenset[int] | None) -> tuple[tuple[str, str], ...]:
        if folder == str(users):  # a remount whose folder cannot be listed
            raise OSError(errno.EIO, "Input/output error", folder)
        return listed(folder, devs)

    monkeypatch.setattr(security_paths, "_profiles_under", _fails, raising=False)
    # Its last listing is the empty one, not the profiles from before it went missing.
    assert security_paths._wsl_windows_profiles()[0] == ()


@pytest.mark.parametrize("drive", [pytest.param(False, id="mnt-c"), pytest.param(True, id="d")])
def test_a_listing_that_cannot_read_a_junction_takes_its_target_from_the_newest_listing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, drive: bool
) -> None:
    users = _wsl_profile(monkeypatch, tmp_path).parent
    devs = None
    if drive:  # another drive's users folder, listed by its own job
        users = _mounted(tmp_path)
        devs = frozenset({os.stat(users).st_dev})
    old, new, bob = tmp_path / "old" / "alice", tmp_path / "new" / "alice", tmp_path / "bob"
    for folder in (old, new, bob):
        folder.mkdir(parents=True)
    junction, held = str(users / "alice"), str(users / "bob")
    os.symlink(old, junction)
    os.symlink(bob, held)

    def _list() -> None:
        if devs is None:
            security_paths._fixed_listed(str(users))
        else:
            security_paths._anchored_under(str(users), devs)

    _list()  # one good listing, of the junction's old target
    os.unlink(junction)
    os.symlink(new, junction)  # the profile moves
    real_stat = os.stat
    a_held, a_go, b_at, b_go = (threading.Event() for _ in range(4))
    a, b = threading.Thread(target=_list), threading.Thread(target=_list)

    def _stat(
        path: Any, *, dir_fd: int | None = None, follow_symlinks: bool = True
    ) -> os.stat_result:
        me = threading.current_thread()
        if me is a and path == held and not a_held.is_set():  # A, which reads the move, stalls
            a_held.set()
            assert a_go.wait(FALLBACK_TIMEOUT_SECS)
        elif me is not a and path == junction:  # no listing after A can read the junction
            if me is b:
                b_at.set()
                assert b_go.wait(FALLBACK_TIMEOUT_SECS)
            raise OSError(errno.EIO, "Input/output error", junction)
        return real_stat(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(os, "stat", _stat)
    try:
        a.start()
        assert a_held.wait(FALLBACK_TIMEOUT_SECS)
        b.start()  # B starts after A, as a listing that replaces a stalled one does
        assert b_at.wait(FALLBACK_TIMEOUT_SECS)
        a_go.set()
        a.join(FALLBACK_TIMEOUT_SECS)
        assert not a.is_alive()
        b_go.set()  # A has published the new target; B, the newer, publishes after it
        b.join(FALLBACK_TIMEOUT_SECS)
        assert not b.is_alive()
    finally:
        a_go.set()
        b_go.set()
        for thread in (a, b):
            if thread.ident is not None:
                thread.join(FALLBACK_TIMEOUT_SECS)
    newest = paths_wsl_profiles._wsl_listed[str(users)][2]
    assert (junction, os.path.realpath(new)) in newest
    assert (junction, os.path.realpath(old)) not in newest
    # While the junction stays unreadable, the gate refuses the credential at its new target.
    leaf = os.path.join(os.path.realpath(new), ".aws", "credentials")
    refusal = security.sensitive_path_refusal(leaf)
    assert refusal and not security.is_unverifiable_path_refusal(refusal)


def test_a_drive_users_folder_that_went_missing_leaves_no_old_target_for_a_junction(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _wsl_profile(monkeypatch, tmp_path)
    users = _mounted(tmp_path)
    devs = frozenset({os.stat(users).st_dev})
    old = tmp_path / "old" / "alice"
    old.mkdir(parents=True)
    junction = str(users / "alice")
    os.symlink(old, junction)
    assert junction in {p for p, _, _ in security_paths._anchored_under(str(users), devs)}
    away = users.rename(tmp_path / "Away")  # rename-ok: the test takes the folder away
    with pytest.raises(FileNotFoundError):
        security_paths._anchored_under(str(users), devs)
    away.rename(users)  # rename-ok: the test puts the folder back
    _failing_stat(monkeypatch, junction)
    # The newest listing found no folder, so a junction no later listing can read has no target.
    assert junction not in {p for p, _, _ in security_paths._anchored_under(str(users), devs)}
    leaf = os.path.join(os.path.realpath(old), ".aws", "credentials")
    assert security.sensitive_path_refusal(leaf) is None


def test_a_mnt_c_users_listing_that_never_returns_is_lost_and_both_gates_decide_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = _wsl_profile(monkeypatch, tmp_path)
    users = str(profile.parent)
    leaf, plain = str(profile / ".aws" / "credentials"), str(tmp_path / "home" / "notes.txt")
    assert security.is_sensitive_resolved_path(leaf) is True  # a listing that names the profile
    real_scandir, lock = os.scandir, threading.Lock()
    left, release, entered = [1], [threading.Event()], []
    arrivals = threading.Semaphore(0)  # one release per held listing that reached the folder

    def _scandir(path: Any = ".") -> Any:
        # A shared listing's lookup of the users folder that does not return until released.
        if path == users and threading.current_thread().name == "kirocrew-wsl-profiles":
            with lock:
                held = release[0] if left[0] > 0 else None
                left[0] -= held is not None
            if held is not None:
                entered.append(threading.current_thread())  # kept alive, so never reused
                arrivals.release()
                assert held.wait(FALLBACK_TIMEOUT_SECS)
        return real_scandir(path)

    def _inline(path: str) -> list[bool]:
        answers: list[bool] = []
        walker = threading.Thread(
            target=lambda: answers.append(security.is_sensitive_resolved_path(path))
        )
        walker.start()
        walker.join(FALLBACK_TIMEOUT_SECS)
        assert not walker.is_alive(), "a check with no deadline does not wait for a lost listing"
        return answers

    monkeypatch.setattr(os, "scandir", _scandir)
    monkeypatch.setattr(
        security_paths,
        "_PATH_RESOLVE_REBUILD_TIMEOUT_SECS",
        0.05,  # flake-ok: a held listing never returns, so every wait for one runs out
    )
    monkeypatch.setattr(
        security_paths,
        "_WSL_LISTING_LOST_SECS",
        3600.0,  # flake-ok: the held listing is never lost until the test sets 0
        raising=False,
    )
    first = release[0]
    try:
        assert security_paths._fixed_job() is not None  # a shared listing that does not return
        assert arrivals.acquire(timeout=FALLBACK_TIMEOUT_SECS) and len(entered) == 1
        # A check with no deadline waits out the budget for the listing in flight, then lists.
        assert _inline(leaf) == [True]
        for path in (plain, leaf):  # the file-tool gate refuses at once while it is held
            refusal = security.sensitive_path_refusal(path)
            assert refusal and security.is_unverifiable_path_refusal(refusal)
        assert _inline(leaf) == [True]  # it does not wait for a listing a check missed
        # Past the fixed time the held listing is lost: the next check lists again and decides.
        monkeypatch.setattr(
            security_paths,
            "_WSL_LISTING_LOST_SECS",
            0.0,  # flake-ok: every listing in flight is lost at the next check
            raising=False,
        )
        monkeypatch.setattr(
            security_paths,
            "_PATH_RESOLVE_REBUILD_TIMEOUT_SECS",
            3600.0,  # flake-ok: no listing is held now, so none is waited out
        )
        assert security.sensitive_path_refusal(plain) is None
        refusal = security.sensitive_path_refusal(leaf)
        assert refusal and not security.is_unverifiable_path_refusal(refusal)
        assert _inline(leaf) == [True] and _inline(plain) == [False]
        assert len(entered) == 1 and len(security_paths._wsl_lost) == 1
        # When the lost listing returns at last, it replaces no newer listing of the folder.
        listed = paths_wsl_profiles._wsl_listed[users]
        first.set()
        security_paths._wsl_lost[0].result(FALLBACK_TIMEOUT_SECS)
        assert paths_wsl_profiles._wsl_listed[users] is listed
        # Listings that never return hold the cap's threads and the newest one's, no more.
        left[0], release[0] = 10**6, threading.Event()
        monkeypatch.setattr(
            security_paths,
            "_PATH_RESOLVE_REBUILD_TIMEOUT_SECS",
            0.05,  # flake-ok: every listing is held again, so every wait for one runs out
        )
        for _ in range(3 * security_paths._WSL_LOST_LISTINGS_MAX):
            refusal = security.sensitive_path_refusal(leaf)
            assert refusal and security.is_unverifiable_path_refusal(refusal)
        for _ in range(security_paths._WSL_LOST_LISTINGS_MAX + 1):
            assert arrivals.acquire(timeout=FALLBACK_TIMEOUT_SECS)
        assert len(entered) == 1 + security_paths._WSL_LOST_LISTINGS_MAX + 1
        assert len(set(entered)) == len(entered)
    finally:
        first.set()
        release[0].set()
    fixed = security_paths._wsl_fixed[0]
    for job in [*security_paths._wsl_lost, *([fixed[0]] if fixed else [])]:
        job.exception(FALLBACK_TIMEOUT_SECS)


def test_a_check_whose_drive_slot_another_check_dropped_answers_with_the_listing_it_waited_for(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _wsl_profile(monkeypatch, tmp_path)
    drive, late, store = _mounted(tmp_path), tmp_path / "e", tmp_path / "store"
    (late / "Users" / "dev").mkdir(parents=True)
    store.mkdir()
    alice = drive / "alice"
    os.symlink(store, alice)
    mountinfo = tmp_path / "mountinfo"
    row = mountinfo.read_text(encoding="utf-8")
    late_point = str(late).replace(" ", "\\040")
    late_row = f"74 62 {_dev(late)} / {late_point} rw - drvfs E: rw\n"
    key = (str(drive), frozenset({os.stat(drive.parent).st_dev}))
    monkeypatch.setattr(
        security_paths,
        "_PATH_RESOLVE_REBUILD_TIMEOUT_SECS",
        3600.0,  # flake-ok: never waited out; the held first listing is released by an event
        raising=False,
    )
    security_paths._wsl_windows_profiles()  # the drive's first listing: alice at the store
    paths_wsl_profiles._wsl_listing[key][0].exception(FALLBACK_TIMEOUT_SECS)
    mountinfo.write_text(row + late_row, encoding="utf-8")  # E is mounted
    late_held, late_go, moved = threading.Event(), threading.Event(), threading.Event()
    listed = security_paths._profiles_under

    def _profiles_under(folder: str, devs: frozenset[int] | None) -> Any:
        if folder == str(late / "Users"):  # E's first listing, which A waits for
            late_held.set()
            assert late_go.wait(FALLBACK_TIMEOUT_SECS)
        elif folder == str(drive) and devs != key[1]:  # B, once it has dropped A's slot
            moved.set()
        return listed(folder, devs)

    monkeypatch.setattr(security_paths, "_profiles_under", _profiles_under, raising=False)
    answers: dict[str, Any] = {}

    def _check(name: str) -> None:
        answers[name] = security_paths._wsl_windows_profiles()

    a, b = (threading.Thread(target=_check, args=(n,)) for n in ("a", "b"))
    try:
        a.start()  # A lists the drive again, without waiting, and waits for E's first listing
        assert late_held.wait(FALLBACK_TIMEOUT_SECS)
        paths_wsl_profiles._wsl_listing[key][0].exception(FALLBACK_TIMEOUT_SECS)
        # A second device stacked at the drive's point: B names the drive under a new key.
        st, point = os.stat(drive.parent), str(drive.parent).replace(" ", "\\040")
        other = f"{os.major(st.st_dev)}:{os.minor(st.st_dev) + 1}"
        stacked = f"75 73 {other} / {point} rw - drvfs F: rw\n"
        mountinfo.write_text(row + stacked + late_row, encoding="utf-8")
        b.start()
        assert moved.wait(FALLBACK_TIMEOUT_SECS)
        late_go.set()
        for thread in (a, b):
            thread.join(FALLBACK_TIMEOUT_SECS)
        assert not a.is_alive() and not b.is_alive()
    finally:
        late_go.set()
        for thread in (a, b):
            if thread.ident is not None:
                thread.join(FALLBACK_TIMEOUT_SECS)
    assert key not in paths_wsl_profiles._wsl_listing  # B dropped the slot A answered from
    _, anchors, fenced = answers["a"]
    # A answers the drive with the listing it waited for, not with a fence and no profile.
    assert (str(alice), os.path.realpath(store)) in {(p, real) for p, real, _ in anchors}
    assert str(drive) not in fenced


def test_a_mount_table_read_that_misses_its_deadline_keeps_the_drives_of_the_last_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _wsl_profile(monkeypatch, tmp_path)  # its zero TTL: each check reads the table again
    drive = _mounted(tmp_path)
    (drive / "dev" / ".aws").mkdir()
    leaf = drive / "dev" / ".aws" / "credentials"
    leaf.write_text("", encoding="utf-8")
    # Only D's anchors hold the leaf: a check whose answer names no drive D admits it.
    refusal = security.sensitive_path_refusal(str(leaf))  # a read of the table that names D
    assert refusal and not security.is_unverifiable_path_refusal(refusal)
    real, entered, gate = security_paths._wsl_users_folders, threading.Event(), threading.Event()
    checkers: list[threading.Thread] = []

    def _held() -> dict[str, frozenset[int] | None]:
        entered.set()
        assert gate.wait(FALLBACK_TIMEOUT_SECS)
        return real()

    def _check(found: list[str | None]) -> None:  # on a thread of its own, joined within a bound
        security._home_targets_cache.clear()
        checker = threading.Thread(
            target=lambda: found.append(security.sensitive_path_refusal(str(leaf)))
        )
        checkers.append(checker)
        checker.start()
        checker.join(FALLBACK_TIMEOUT_SECS)
        assert not checker.is_alive(), "a check does not wait for the read past its deadline"

    def _settled() -> None:  # D's and /mnt/c/Users' listings have ended: each newest is finished
        for key, slot in list(paths_wsl_profiles._wsl_listing.items()):
            if isinstance(key, tuple) and key[0] == str(drive):
                slot[0].exception(FALLBACK_TIMEOUT_SECS)
        fixed = paths_wsl_profiles._wsl_fixed[0]
        if fixed is not None:
            fixed[0].exception(FALLBACK_TIMEOUT_SECS)

    _settled()
    monkeypatch.setattr(security_paths, "_wsl_users_folders", _held, raising=False)
    monkeypatch.setattr(
        security_paths,
        "_PATH_RESOLVE_REBUILD_TIMEOUT_SECS",
        0.05,  # flake-ok: the read is held until the test releases it, so it always runs out
    )
    missed: list[str | None] = []
    skipped: list[str | None] = []
    try:
        _check(missed)
        assert entered.wait(FALLBACK_TIMEOUT_SECS), "the check read the table again"
        slot = paths_wsl_profiles._wsl_listing[security_paths._MOUNTINFO]
        waited = slot[0].exception
        waits: list[float | None] = []

        def _spied(timeout: float | None = None) -> BaseException | None:
            waits.append(timeout)
            return waited(timeout)

        monkeypatch.setattr(slot[0], "exception", _spied)
        # The next check skips the held read without waiting; the join only bounds it.
        monkeypatch.setattr(
            security_paths,
            "_PATH_RESOLVE_REBUILD_TIMEOUT_SECS",
            3600.0,  # flake-ok: never waited on; it only has to outlast the bounded join
        )
        _settled()
        _check(skipped)
        assert waits and set(waits) == {0.0}, "a read past its deadline is looked up at once"
    finally:
        gate.set()
        for checker in checkers:
            checker.join(FALLBACK_TIMEOUT_SECS)
    slot[0].result(FALLBACK_TIMEOUT_SECS)
    _settled()
    # The check whose read missed answers with the last read's drives: a match from D's
    # anchors, or a stall refusal when its hop ran out of grace under load; never admitted.
    assert missed and missed[0] is not None
    # The check that skipped the missed read is decided by D's finished listing: a match.
    assert skipped and skipped[0] and not security.is_unverifiable_path_refusal(skipped[0])
