"""On a WSL host a check on the event loop waits for no listing it can answer without.

The bounded gate counts each wait of 0.1 s or more on the loop against one allowance
(``paths_resolver._PATH_RESOLVE_WAIT_CAP_SECS``). So a check there answers from the newest
``/mnt/c/Users`` listing, and from the mount table's newest read, while that one began under
the target sets' longest expiry (``paths_targets._HOME_TARGETS_TTL_MAX_SECS``) ago, and the
listing it starts runs on for the checks after it; a missing or older one is waited for, and
a check off the loop still waits for the listing a loop check left running. A ``/mnt/c/Users``
listing that began longer ago answers no check, on the loop or off it, however recently it
finished; the mount table's last read, however old, names its drives to a check that gets no
newer one back.
"""

from __future__ import annotations

import asyncio
import functools
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from test_wsl_windows_profile_floor import _mounted, _wsl_profile
from wsl_windows_profile_helpers import _path_gate_defaults  # noqa: F401 - autouse

from kiro_crew import security
from kiro_crew.security import paths as security_paths
from kiro_crew.security import paths_resolver, paths_wsl_profiles
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="WSL paths are POSIX")


async def _checked(path: str) -> str | None:
    """The gate's answer for *path*, from a check made on a running event loop."""
    return security.sensitive_path_refusal(path)


@pytest.fixture
def listing_ttl() -> float:
    """The listing TTL as shipped, read before ``_wsl_profile`` patches it: at its default 0
    every check finds the newest listing stale and lists again, which hides one too old."""
    return paths_wsl_profiles._WSL_LISTING_TTL_SECS


@pytest.fixture
def lowest() -> float:
    """The lowest longest expiry an operator can set (``KIROCREW_PATH_GATE_TTL_MAX_SECS``)."""
    return security_paths._TTL_MAX_SECS_MIN


def _one_clock(monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    """One frozen clock for the listings' stamps and the deadline the gate arms for them."""
    clock = ManualClock()
    clock.install(monkeypatch, paths_wsl_profiles)
    clock.install(monkeypatch, paths_resolver)
    return clock


def _moved(users: Path, tmp_path: Path) -> tuple[Path, Path]:
    """An old and a new folder for profile ``alice``, linked at the old one."""
    old, new = tmp_path / "D" / "alice", tmp_path / "E" / "alice"
    old.mkdir(parents=True)
    new.mkdir(parents=True)
    os.symlink(old, users / "alice")
    return old, new


def _repointed(users: Path, new: Path) -> None:
    (users / "alice").unlink()
    os.symlink(new, users / "alice")


def _refused(answer: str | None) -> bool:
    """Whether *answer* refuses as a match, not as a check that could not finish."""
    return answer is not None and not security.is_unverifiable_path_refusal(answer)


@pytest.mark.parametrize("on_loop", [True, False], ids=["on-the-loop", "off-the-loop"])
def test_a_listing_that_began_past_the_age_limit_answers_no_check_however_fresh(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, listing_ttl: float, on_loop: bool
) -> None:
    users = _wsl_profile(monkeypatch, tmp_path, ttl=listing_ttl).parent
    clock = _one_clock(monkeypatch)
    _, new = _moved(users, tmp_path)
    real = security_paths._profiles_under

    def _stalled(*args: Any) -> Any:  # reads alice at her old folder, then stalls that long
        found = real(*args)
        _repointed(users, new)
        clock.advance(security_paths._HOME_TARGETS_TTL_MAX_SECS + listing_ttl)
        return found

    monkeypatch.setattr(security_paths, "_profiles_under", _stalled)
    security_paths._listed(str(users), None)  # finished now, begun past the age limit
    monkeypatch.setattr(security_paths, "_profiles_under", real)
    leaf = os.path.realpath(new / ".aws" / "credentials")
    assert _refused(
        asyncio.run(_checked(leaf)) if on_loop else security.sensitive_path_refusal(leaf)
    )


@pytest.mark.parametrize("key", ["mount-table", "fixed-slot"])
def test_a_finished_read_that_began_past_the_age_limit_is_not_reused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, listing_ttl: float, key: str
) -> None:
    users = _wsl_profile(monkeypatch, tmp_path, ttl=listing_ttl).parent
    clock = _one_clock(monkeypatch)
    longest = security_paths._HOME_TARGETS_TTL_MAX_SECS
    if key == "mount-table":  # a table read that names no drive, then one is mounted
        name, real = "_wsl_users_folders", security_paths._wsl_users_folders
        leaf = str(tmp_path / "d" / "Users" / "dev" / ".aws" / "credentials")
        changed = functools.partial(_mounted, tmp_path)
    else:  # the shared /mnt/c/Users listing, which reads alice at her old folder
        name, real = "_profiles_under", security_paths._profiles_under
        _, new = _moved(users, tmp_path)
        leaf = os.path.realpath(new / ".aws" / "credentials")
        changed = functools.partial(_repointed, users, new)

    def _stalled(*args: Any) -> Any:
        found = real(*args)
        changed()
        clock.advance(longest + listing_ttl)
        return found

    monkeypatch.setattr(security_paths, name, _stalled)
    if key == "mount-table":
        security_paths._table_read()
    else:
        security_paths._wsl_windows_profiles()  # the inline gate runs it as the shared slot
    monkeypatch.setattr(security_paths, name, real)
    with paths_wsl_profiles._WSL_LISTING_LOCK:
        before = paths_wsl_profiles._wsl_fixed[0]
    assert _refused(asyncio.run(_checked(leaf)))
    with paths_wsl_profiles._WSL_LISTING_LOCK:
        after = paths_wsl_profiles._wsl_fixed[0]
    if key == "fixed-slot":  # a new listing, not the done one
        assert before is not None and after is not None and after[0] is not before[0]


@pytest.mark.parametrize("on_loop", [True, False], ids=["on-the-loop", "off-the-loop"])
def test_a_table_read_begun_past_the_age_limit_that_returns_in_time_names_its_drives(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, listing_ttl: float, on_loop: bool
) -> None:
    _wsl_profile(monkeypatch, tmp_path, ttl=listing_ttl)
    clock = _one_clock(monkeypatch)
    leaf = str(_mounted(tmp_path) / "dev" / ".aws" / "credentials")  # only D's anchors hold it
    real, entered, gate = security_paths._wsl_users_folders, threading.Event(), threading.Event()

    def _held() -> dict[str, frozenset[int] | None]:
        entered.set()
        assert gate.wait(FALLBACK_TIMEOUT_SECS)
        return real()

    monkeypatch.setattr(security_paths, "_wsl_users_folders", _held, raising=False)
    table = security_paths._MOUNTINFO
    security_paths._answered({table: (security_paths._table_read,)}, None)  # one in flight
    assert entered.wait(FALLBACK_TIMEOUT_SECS)
    clock.advance(security_paths._HOME_TARGETS_TTL_MAX_SECS + listing_ttl)  # it began past it
    slot = paths_wsl_profiles._wsl_listing[table]
    waited = slot[0].exception

    def _joined(timeout: float | None = None) -> BaseException | None:  # returns once waited for
        gate.set()
        return waited(timeout)

    monkeypatch.setattr(slot[0], "exception", _joined)
    try:
        answer = asyncio.run(_checked(leaf)) if on_loop else security.sensitive_path_refusal(leaf)
    finally:
        gate.set()
        slot[0].result(FALLBACK_TIMEOUT_SECS)
    assert _refused(answer)


def test_a_loop_check_answers_with_a_listing_begun_since_the_one_that_aged_while_it_waited(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, listing_ttl: float
) -> None:
    users = _wsl_profile(monkeypatch, tmp_path, ttl=listing_ttl).parent
    clock = _one_clock(monkeypatch)
    _, new = _moved(users, tmp_path)
    security_paths._wsl_windows_profiles()  # alice at her old folder
    _repointed(users, new)
    _mounted(tmp_path)
    longest, lost = security_paths._HOME_TARGETS_TTL_MAX_SECS, security_paths._WSL_LISTING_LOST_SECS
    clock.advance(longest - lost / 2)  # that listing is stale, still under the age limit
    security_paths._table_read()  # a fresh read that names the new drive
    real_listed, real_waited = security_paths._fixed_listed, security_paths._fixed_waited
    real_anchored = security_paths._anchored_under
    held = threading.Event()

    def _held(users: str) -> Any:  # the listing the check starts: held until it is waited for
        assert held.wait(FALLBACK_TIMEOUT_SECS)
        return real_listed(users)

    def _waited(*args: Any) -> Any:
        held.set()
        return real_waited(*args)

    def _slow(*args: Any) -> Any:  # the new drive's first listing, which ages the one before
        clock.advance(lost * 3 / 4)
        return real_anchored(*args)

    monkeypatch.setattr(security_paths, "_fixed_listed", _held)
    monkeypatch.setattr(security_paths, "_fixed_waited", _waited)
    monkeypatch.setattr(security_paths, "_anchored_under", _slow)
    leaf = os.path.realpath(new / ".aws" / "credentials")
    try:
        answer = asyncio.run(_checked(leaf))
    finally:
        held.set()
        with paths_wsl_profiles._WSL_LISTING_LOCK:
            started = paths_wsl_profiles._wsl_fixed[0]
        if started is not None:
            started[0].exception(FALLBACK_TIMEOUT_SECS)
    assert _refused(answer)


def test_a_low_longest_expiry_never_refuses_a_loop_whose_listings_each_outlast_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, listing_ttl: float, lowest: float
) -> None:
    # The maintainer's probe at the lowest setting: each listing takes longer than the age
    # limit asked for, so a check that waited for each would spend the loop's whole allowance.
    _wsl_profile(monkeypatch, tmp_path, ttl=listing_ttl)
    plain = tmp_path / "home" / "notes.txt"
    plain.write_text("", encoding="utf-8")
    clock = _one_clock(monkeypatch)
    monkeypatch.setattr(security_paths, "_HOME_TARGETS_TTL_MAX_SECS", lowest)
    monkeypatch.setattr(security_paths, "_path_resolve_clock", clock.monotonic)
    monkeypatch.setattr(security_paths, "_path_resolve_thread_waits", {}, raising=False)
    each = 2 * max(lowest, listing_ttl)  # longer than both, and than the loop's wait floor
    security_paths._wsl_windows_profiles()  # the first listing, which a check would wait for
    clock.advance(each)
    real_listed, real_waited = security_paths._fixed_listed, security_paths._fixed_waited
    let = threading.Event()

    def _slow(users: str) -> Any:  # runs once a check waits for it, or the loop lets it
        assert let.wait(FALLBACK_TIMEOUT_SECS)
        let.clear()
        found = real_listed(users)
        clock.advance(each)  # so it began that long before the next check
        return found

    def _waited(*args: Any) -> Any:
        let.set()
        return real_waited(*args)

    monkeypatch.setattr(security_paths, "_fixed_listed", _slow)
    monkeypatch.setattr(security_paths, "_fixed_waited", _waited)
    checks = int(security_paths._PATH_RESOLVE_WAIT_CAP_SECS / each) * 2

    async def _probe() -> tuple[list[str], int]:
        refused, left = [], 0
        for _ in range(checks):
            answer = security.sensitive_path_refusal(str(plain))
            if answer is not None:
                refused.append(answer)
            with paths_wsl_profiles._WSL_LISTING_LOCK:
                slot = paths_wsl_profiles._wsl_fixed[0]
            if slot is not None and not slot[0].done():  # started, and left to run
                left += 1
                let.set()
                slot[0].exception(FALLBACK_TIMEOUT_SECS)
        return refused, left

    refused, left = asyncio.run(_probe())
    assert refused == []
    assert left == checks  # each check answered from the last listing and started the next


def test_a_loop_checking_a_plain_file_while_each_listing_takes_long_is_never_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The maintainer's probe: every /mnt/c/Users listing takes 0.25 s, so a check that waited
    # for each would spend the loop's whole allowance in half these checks.
    _wsl_profile(monkeypatch, tmp_path)
    plain = tmp_path / "home" / "notes.txt"
    plain.write_text("", encoding="utf-8")
    security_paths._wsl_windows_profiles()  # the first listing, which a check would wait for
    clock = [time.monotonic()]
    monkeypatch.setattr(security_paths, "_path_resolve_clock", lambda: clock[0])
    monkeypatch.setattr(security_paths, "_path_resolve_thread_waits", {}, raising=False)
    real_listed, real_waited = security_paths._fixed_listed, security_paths._fixed_waited
    let = threading.Event()

    def _slow(users: str) -> Any:  # runs once a check waits for it, or the loop lets it
        assert let.wait(FALLBACK_TIMEOUT_SECS)
        let.clear()
        clock[0] += 0.25
        return real_listed(users)

    def _waited(*args: Any) -> Any:
        let.set()
        return real_waited(*args)

    monkeypatch.setattr(security_paths, "_fixed_listed", _slow)
    monkeypatch.setattr(security_paths, "_fixed_waited", _waited)
    checks = int(security_paths._PATH_RESOLVE_WAIT_CAP_SECS / 0.25) * 2

    async def _probe() -> tuple[list[str], int]:
        refused, left = [], 0
        for _ in range(checks):
            answer = security.sensitive_path_refusal(str(plain))
            if answer is not None:
                refused.append(answer)
            with paths_wsl_profiles._WSL_LISTING_LOCK:
                slot = paths_wsl_profiles._wsl_fixed[0]
            if slot is not None and not slot[0].done():  # started, and left to run
                left += 1
                let.set()
                slot[0].exception(FALLBACK_TIMEOUT_SECS)
        return refused, left

    refused, left = asyncio.run(_probe())
    assert refused == []
    assert left == checks  # each check started the next listing and answered from the last


@pytest.mark.parametrize("aged", [False, True], ids=["younger-than-the-expiry", "older"])
@pytest.mark.parametrize("key", ["mnt-c-users", "mount-table"])
def test_on_the_loop_a_young_listing_answers_at_once_and_an_older_one_is_waited_for(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, key: str, aged: bool
) -> None:
    users = _wsl_profile(monkeypatch, tmp_path).parent
    if key == "mnt-c-users":
        old, new = tmp_path / "D" / "alice", tmp_path / "E" / "alice"
        old.mkdir(parents=True)
        new.mkdir(parents=True)
        os.symlink(old, users / "alice")
        security_paths._wsl_windows_profiles()  # alice at her old folder
        (users / "alice").unlink()
        os.symlink(new, users / "alice")
        leaf, listed = os.path.realpath(new / ".aws" / "credentials"), str(users)
    else:
        security_paths._wsl_windows_profiles()  # a table that names no other drive
        leaf = str(_mounted(tmp_path) / "dev" / ".aws" / "credentials")
        listed = security_paths._MOUNTINFO
    held = threading.Event()
    if aged:
        seq, finished, found, began = paths_wsl_profiles._wsl_listed[listed]
        longest = security_paths._HOME_TARGETS_TTL_MAX_SECS
        paths_wsl_profiles._wsl_listed[listed] = (seq, finished, found, began - longest)
    else:  # the listing the check starts returns only after the check has answered
        name = "_fixed_listed" if key == "mnt-c-users" else "_table_read"
        real = getattr(security_paths, name)

        def _held(*args: Any) -> Any:
            assert held.wait(FALLBACK_TIMEOUT_SECS)
            return real(*args)

        monkeypatch.setattr(security_paths, name, _held)
    try:
        first = asyncio.run(_checked(leaf))
    finally:
        held.set()
    with paths_wsl_profiles._WSL_LISTING_LOCK:  # what that check started
        jobs = [paths_wsl_profiles._wsl_fixed[0], paths_wsl_profiles._wsl_listing.get(listed)]
    for job in filter(None, jobs):
        job[0].exception(FALLBACK_TIMEOUT_SECS)
    if aged:  # waited for: the new listing decides this check
        assert first is not None and not security.is_unverifiable_path_refusal(first)
    else:  # answered from the one before the change, with the next one started
        assert first is None
        second = asyncio.run(_checked(leaf))
        assert second is not None and not security.is_unverifiable_path_refusal(second)


def test_a_check_off_the_loop_waits_for_the_listing_a_loop_check_left_running(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    users = _wsl_profile(monkeypatch, tmp_path).parent
    old, new = tmp_path / "D" / "alice", tmp_path / "E" / "alice"
    old.mkdir(parents=True)
    new.mkdir(parents=True)
    os.symlink(old, users / "alice")
    security_paths._wsl_windows_profiles()  # alice at her old folder
    (users / "alice").unlink()
    os.symlink(new, users / "alice")
    leaf = os.path.realpath(new / ".aws" / "credentials")
    real_listed, real_waited = security_paths._fixed_listed, security_paths._fixed_waited
    held, waiting = threading.Event(), threading.Event()

    def _held(users: str) -> Any:
        assert held.wait(FALLBACK_TIMEOUT_SECS)
        return real_listed(users)

    def _waited(*args: Any) -> Any:
        waiting.set()
        return real_waited(*args)

    monkeypatch.setattr(security_paths, "_fixed_listed", _held)
    monkeypatch.setattr(security_paths, "_fixed_waited", _waited)
    off: list[str | None] = []
    checker = threading.Thread(target=lambda: off.append(security.sensitive_path_refusal(leaf)))
    try:
        assert asyncio.run(_checked(leaf)) is None  # from the listing before the move
        with paths_wsl_profiles._WSL_LISTING_LOCK:
            started = paths_wsl_profiles._wsl_fixed[0][0]
        assert not waiting.is_set() and not started.done()  # left running, waited for by none
        checker.start()
        assert waiting.wait(FALLBACK_TIMEOUT_SECS)  # the check off the loop waits for it
    finally:
        held.set()
        if checker.ident is not None:
            checker.join(FALLBACK_TIMEOUT_SECS)
    assert not checker.is_alive()
    (answer,) = off
    assert answer is not None and not security.is_unverifiable_path_refusal(answer)
