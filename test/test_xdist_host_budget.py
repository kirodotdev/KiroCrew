"""Tests for the xdist host worker budget in ``xdist_budget.py``.

The budget exists because two worktrees each running ``pytest -n auto`` on the
same 10-core host took 10 workers *each*, swapped the machine to a load average
of ~590, and completed zero tests in 21 minutes while xdist silently cloned
replacement workers.

Capacity is a set of advisory locks held for the run's lifetime, so the property
these tests care most about is that a dead holder's share comes back with no
cleanup logic -- the orphaned-run case that caused the incident.
"""

from __future__ import annotations

import contextlib
import errno
import itertools
import os
import pathlib
import socket
import subprocess
import sys
import textwrap
import threading
import warnings
from collections.abc import Callable, Iterator
from typing import NamedTuple

import pytest

import xdist_budget as ct
from conftest import absent_sysconf, requires_symlinks
from kiro_crew.testing.wait import default_timeout

needs_symlinks = requires_symlinks


@pytest.fixture
def slot_dir(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    """Point the budget at a throwaway slot dir and isolate held locks.

    Returns the HOST-SCOPED leaf, which is what the budget actually uses; the
    env var names the root above it. Any fds a test acquires are closed on
    teardown, so a test can never hold real capacity for the rest of the run.
    """
    root = tmp_path / "slots"
    monkeypatch.setenv(ct._SLOT_DIR_ENV, str(root))
    held: list[int] = []
    monkeypatch.setattr(ct, "_held_slots", held)
    yield root / ct._host_key()
    for fd in held:
        try:
            os.close(fd)
        except OSError:
            pass


@pytest.fixture(autouse=True)
def _deterministic_live_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the LIVE memory readings to "unknown" for every test in this file.

    The budget takes the tightest of three readings, and two of them describe the host
    AT THIS MOMENT: the cgroup ceiling and ``MemAvailable``. Left live, a test asserting
    that a big host reaches the worker cap measures whatever else is running on the
    machine -- it passed on an idle host and returned 14 instead of 32 on the same
    32-core box while another suite held memory. That is the wall-clock-race flake class
    applied to memory instead of time.

    "Unknown" (0) rather than a large number, because that is the reading these tests
    want out of the way; each test then declares the ceiling it is actually about.
    """
    monkeypatch.setattr(ct, "_cgroup_limit_mib", lambda: 0)
    monkeypatch.setattr(ct, "_host_available_mib", lambda: 0)
    # The third reading that describes the CALLER rather than the host: Kiro
    # Crew seeds ``PYTEST_XDIST_AUTO_NUM_WORKERS`` at every agent spawn
    # boundary (``resource_status.inject_xdist_auto_cap``), so a run started
    # from an agent shell inherits a cap of e.g. 7 and every "10-core host
    # gets 10" assertion here reads 7 instead. Tests about that ceiling set it
    # themselves; nothing else in this file is about who launched pytest.
    monkeypatch.delenv(ct._XDIST_ENV_CAP, raising=False)


@pytest.fixture(autouse=True)
def _deterministic_platform_reservation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the per-worker reservation to the Linux/Windows figure for every test here.

    The reservation is the fourth input to the budget math, and the only one the
    ``budget_host`` fixture did not pin: it follows ``platform_compat.IS_MACOS``, so on
    a macOS shard every "10-core / 32 GiB host" below divides by 16 GiB instead of 3 and
    reads 2 workers where the arithmetic written into the assertions expects 10. The
    tests are about the DIVISION, not about which platform the shard happens to be, so
    the divisor is pinned like the cores and the RAM are. The one test that IS about the
    platform switch sets ``IS_MACOS`` itself, on top of this pin.

    Patched at ``IS_MACOS`` rather than at ``_gib_per_worker`` so the production
    selection path still runs and the pinned value is the one the constants define.
    """
    monkeypatch.setattr(ct.platform_compat, "IS_MACOS", False, raising=False)


@pytest.fixture
def budget_host(slot_dir: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    """A deterministic 10-core / 64 GiB host, so only contention varies.

    64 GiB backs 12 workers at the 5 GiB reservation, so the 10 cores bind.
    """
    monkeypatch.setattr(os, "cpu_count", lambda: 10)
    monkeypatch.setattr(ct, "_host_total_gib", lambda: 64)
    monkeypatch.delenv(ct._MAX_WORKERS_ENV, raising=False)
    monkeypatch.delenv(ct._EXPLICIT_BYPASS_ENV, raising=False)
    return slot_dir


# Ceilings for the holder child below. Neither is a race to tune -- on a healthy
# run the child prints "ready" in well under a second and exits the instant its
# stdin closes -- and both stay well under the suite's ``--timeout=120``, so a
# child that never reaches (or never leaves) its wait fails the test that owns it
# BY NAME instead of parking the worker until pytest-timeout fires, which on
# Windows takes the whole xdist worker rather than one test.
_HOLDER_READY_SECONDS = 30.0
_HOLDER_EXIT_SECONDS = 20.0


def _read_ready_line(proc: subprocess.Popen[str], seconds: float) -> str:
    """Read the holder's readiness line, bounding an otherwise unbounded read.

    ``readline()`` on a live child's pipe never returns on its own, so a child
    that wedges before printing "ready" -- a failed ``try_acquire_lock``, a slow
    import on a loaded host -- would block here forever. The watchdog KILLS the
    child rather than racing the pipe from a reader thread, which turns the hang
    into an EOF the caller's assertion can name.
    """
    assert proc.stdout is not None
    watchdog = threading.Timer(seconds, proc.kill)
    watchdog.start()
    try:
        return proc.stdout.readline().strip()
    finally:
        watchdog.cancel()


@contextlib.contextmanager
def _holding_slots(slot_dir: pathlib.Path, count: int) -> Iterator[subprocess.Popen[str]]:
    """Hold ``count`` slot locks in a child for the body's duration.

    A context manager rather than a plain factory because the child's only exit
    path is its stdin closing (``sys.stdin.read()`` below), so an assertion that
    fails before the caller's teardown ABANDONS a process holding ``count``
    exclusive flocks. CPython does not clean that up: ``Popen.__del__``
    re-registers a still-running child in ``subprocess._active`` and leaves its
    stdin pipe open, so the child never sees EOF and idles for the rest of the
    session. Yielding from a ``try``/``finally`` means no call site can be
    written without teardown.
    """
    code = textwrap.dedent(
        f"""
        import os, sys
        sys.path.insert(0, {str(pathlib.Path(ct.__file__).parent)!r})
        sys.path.insert(0, {str(pathlib.Path(ct.__file__).parent.parent / "src")!r})
        from kiro_crew import platform_compat
        held = []
        for i in range({count}):
            fd = os.open(os.path.join({str(slot_dir)!r}, "worker-%03d.lock" % i),
                         os.O_CREAT | os.O_RDWR, 0o600)
            assert platform_compat.try_acquire_lock(fd, exclusive=True), i
            held.append(fd)
        print("ready", flush=True)
        sys.stdin.read()
        """
    )
    proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", "-c", code],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True, encoding="utf-8",
    )
    try:
        ready = _read_ready_line(proc, _HOLDER_READY_SECONDS)
        assert ready == "ready", (
            f"holder child never took its {count} slots within "
            f"{_HOLDER_READY_SECONDS}s (last line: {ready!r})"
        )
        yield proc
    finally:
        if proc.poll() is None:
            proc.kill()
        # Bounded, and safe on the one call site that ends the child itself: a
        # second ``communicate`` on an exited child with closed pipes returns
        # instead of raising.
        proc.communicate(timeout=_HOLDER_EXIT_SECONDS)


@contextlib.contextmanager
def _holding_slots_here(slot_dir: pathlib.Path, indices: range) -> Iterator[None]:
    """Hold the slot locks at ``indices`` on this process's own fds for the body.

    A lock taken through one fd refuses the claim's own open of the same file, as
    ``_claim_worker_slots``'s re-claim comment says, so these stand in for another
    run's slots without starting an interpreter child per test. The fds are released
    and closed however the body ends.
    """
    fds: list[int] = []
    try:
        for index in indices:
            fd = os.open(str(ct._slot_path(slot_dir, index)), os.O_CREAT | os.O_RDWR, 0o600)
            if not ct.platform_compat.try_acquire_lock(fd, exclusive=True):
                os.close(fd)
                pytest.fail(f"slot {index} under {slot_dir} is already held")
            fds.append(fd)
        yield
    finally:
        for fd in fds:
            ct.platform_compat.release_lock(fd)
            os.close(fd)


# ── slot directory resolution ──────────────────────────────────────────


def test_slot_dir_is_scoped_by_host(slot_dir: pathlib.Path) -> None:
    assert ct._slot_dir() == slot_dir
    assert slot_dir.name == ct._host_key()


def test_slot_root_defaults_under_cache_not_kirocrew_home(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Must be host-global: two worktrees with different homes still coordinate."""
    monkeypatch.delenv(ct._SLOT_DIR_ENV, raising=False)
    monkeypatch.setenv("KIROCREW_HOME", "/tmp/some-unrelated-home")
    resolved = ct._slot_root()
    assert resolved == pathlib.Path.home() / ".cache" / "kirocrew" / "test-slots"
    assert "some-unrelated-home" not in str(resolved)


def test_slot_dir_separates_hosts_sharing_a_network_home(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A shared ~/.cache must not mix contention across machines."""
    root = tmp_path / "shared-home"
    monkeypatch.setenv(ct._SLOT_DIR_ENV, str(root))

    monkeypatch.setattr(socket, "gethostname", lambda: "build-host-a")
    dir_a = ct._slot_dir()
    monkeypatch.setattr(socket, "gethostname", lambda: "build-host-b")
    dir_b = ct._slot_dir()

    assert dir_a != dir_b
    assert dir_a.parent == dir_b.parent == root


@pytest.mark.parametrize("raw", ["host-1.example.com", "", "../../etc", "a/b", "  ", "."])
def test_host_key_is_a_safe_single_path_segment(
    monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    monkeypatch.setattr(socket, "gethostname", lambda: raw)
    key = ct._host_key()

    assert key, "must never be empty -- that would collapse to the root dir"
    assert "/" not in key and os.sep not in key
    assert key not in (".", "..")
    base = pathlib.Path(os.sep) / "tmp" / "base"
    assert str((base / key).resolve()).startswith(str(base.resolve()))


def test_slot_path_is_zero_padded(tmp_path: pathlib.Path) -> None:
    assert ct._slot_path(tmp_path, 7).name == "worker-007.lock"
    assert ct._slot_path(tmp_path, 31).name == "worker-031.lock"


# ── memory term ────────────────────────────────────────────────────────


def test_host_total_gib_converts_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    real_sysconf = getattr(os, "sysconf", absent_sysconf)
    fake = {"SC_PHYS_PAGES": 2097152, "SC_PAGE_SIZE": 16384}
    # ``os`` here is the process-wide stdlib module, not a module-local alias, so
    # an unscoped fake would also answer SC_OPEN_MAX/SC_CLK_TCK wrong for any other
    # thread reading them concurrently. Fall through to the real sysconf for every
    # name this test does not care about.
    monkeypatch.setattr(
        os,
        "sysconf",
        lambda name: fake[name] if name in fake else real_sysconf(name),
        raising=False,
    )
    assert ct._host_total_gib() == 32


@pytest.fixture
def no_win32_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove the Win32 total-RAM fallback, so a test can assert about sysconf alone.

    Without this a "sysconf gave nonsense" test asserts something different on each
    platform: on POSIX there is no second reading and the answer is 0, on Windows
    ``GlobalMemoryStatusEx`` answers and the total is real. Pinning it here is what
    makes these assertions exact on every shard rather than accidentally true on the
    one they were written on.
    """
    monkeypatch.setattr(ct.platform_compat, "system_memory", lambda: None)


@pytest.mark.parametrize("pages,size", [(0, 4096), (100, 0), (-1, 4096)])
def test_host_total_gib_rejects_nonsense(
    monkeypatch: pytest.MonkeyPatch, no_win32_memory: None, pages: int, size: int
) -> None:
    real_sysconf = getattr(os, "sysconf", absent_sysconf)
    fake = {"SC_PHYS_PAGES": pages, "SC_PAGE_SIZE": size}
    monkeypatch.setattr(
        os,
        "sysconf",
        lambda name: fake[name] if name in fake else real_sysconf(name),
        raising=False,
    )
    assert ct._host_total_gib() == 0


def test_host_total_gib_survives_unsupported_sysconf(
    monkeypatch: pytest.MonkeyPatch, no_win32_memory: None
) -> None:
    def _boom(name: str) -> int:
        raise ValueError(name)

    monkeypatch.setattr(os, "sysconf", _boom, raising=False)
    assert ct._host_total_gib() == 0


def test_host_total_gib_falls_back_to_win32_when_sysconf_is_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Windows has no ``os.sysconf`` at all, and needs a static bound regardless.

    Without the fallback both of this budget's memory readings return 0 there, every
    bound is skipped as "unknown", and a Windows run gets one worker per core with no
    memory ceiling of any kind.
    """
    monkeypatch.delattr(os, "sysconf", raising=False)
    monkeypatch.setattr(ct.platform_compat, "system_memory", lambda: (48 * 1024**3, 4 * 1024**3))

    assert ct._host_total_gib() == 48


# ── claiming ───────────────────────────────────────────────────────────


def test_claim_alone_takes_the_ceiling(slot_dir: pathlib.Path) -> None:
    assert ct._claim_worker_slots(6, 64) == 6
    assert len(ct._held_slots) == 6
    assert sorted(p.name for p in slot_dir.iterdir()) == [
        f"worker-{i:03d}.lock" for i in range(6)
    ]


def test_claim_respects_the_per_run_cap(slot_dir: pathlib.Path) -> None:
    """Capacity is what exists; cap is what one run may take."""
    assert ct._claim_worker_slots(64, 32) == 32
    assert len(ct._held_slots) == 32


def test_big_host_lets_a_second_run_use_the_free_half(slot_dir: pathlib.Path) -> None:
    """Regression: probing only `cap` slots starved a second run on a big host.

    With 64 cores and a cap of 32, run A takes slots 0-31. Probing only 32 slots
    made run B find them all locked and collapse to one worker while half the
    machine sat idle -- worse than the pre-budget behaviour, where both runs got
    32 and coexisted.
    """
    slot_dir.mkdir(parents=True, exist_ok=True)
    with _holding_slots(slot_dir, 32):
        assert ct._claim_worker_slots(64, 32) == 32


def test_floor_applies_only_when_the_host_is_really_full(slot_dir: pathlib.Path) -> None:
    slot_dir.mkdir(parents=True, exist_ok=True)
    with _holding_slots(slot_dir, 10):
        assert ct._claim_worker_slots(10, 32) == 1


def test_claim_takes_only_unlocked_capacity(slot_dir: pathlib.Path) -> None:
    slot_dir.mkdir(parents=True, exist_ok=True)
    with _holding_slots(slot_dir, 4):
        assert ct._claim_worker_slots(10, 64) == 6


def test_claim_never_returns_zero_when_host_is_full(slot_dir: pathlib.Path) -> None:
    """Floor of 1 -- a late run is slow, never stalled."""
    slot_dir.mkdir(parents=True, exist_ok=True)
    with _holding_slots(slot_dir, 4):
        assert ct._claim_worker_slots(4, 64) == 1
        assert ct._held_slots == []  # took nothing, but still runs


def test_dead_holder_releases_its_share_with_no_cleanup(slot_dir: pathlib.Path) -> None:
    """THE property: an orphaned or terminated run frees capacity by dying.

    This is the incident case -- both wedged runs were reparented to init with
    nobody reading their results. The kernel drops their locks; no pruning, no
    PID probing, no staleness heuristics.
    """
    slot_dir.mkdir(parents=True, exist_ok=True)
    with _holding_slots(slot_dir, 10) as holder:
        assert ct._claim_worker_slots(10, 64) == 1  # fully contended while it lives

        for fd in ct._held_slots:
            os.close(fd)
        ct._held_slots.clear()
        holder.communicate(timeout=_HOLDER_EXIT_SECONDS)  # closing stdin ends the child
        assert holder.wait(timeout=_HOLDER_EXIT_SECONDS) == 0

        assert ct._claim_worker_slots(10, 64) == 10  # capacity is back


def test_claim_is_idempotent_within_a_process(slot_dir: pathlib.Path) -> None:
    """A second call returns the same share instead of collapsing to one worker.

    flock treats two fds on one file as independent even in the same process, so
    a naive re-claim would take nothing.
    """
    assert ct._claim_worker_slots(3, 64) == 3
    assert ct._claim_worker_slots(3, 64) == 3
    assert len(ct._held_slots) == 3


@needs_symlinks
def test_claim_refuses_symlinked_slot_root(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A symlink at either level could redirect our writes."""
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    monkeypatch.setenv(ct._SLOT_DIR_ENV, str(link))
    monkeypatch.setattr(ct, "_held_slots", [])

    assert ct._claim_worker_slots(10, 64) == 10  # fails open to unbudgeted
    assert list(real.iterdir()) == []
    assert ct._held_slots == []


@needs_symlinks
def test_claim_refuses_symlinked_host_leaf(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (root / ct._host_key()).symlink_to(elsewhere, target_is_directory=True)
    monkeypatch.setenv(ct._SLOT_DIR_ENV, str(root))
    monkeypatch.setattr(ct, "_held_slots", [])

    assert ct._claim_worker_slots(10, 64) == 10
    assert list(elsewhere.iterdir()) == []
    assert ct._held_slots == []


@pytest.mark.parametrize("boom", [RuntimeError, OSError, ValueError])
def test_claim_fails_open_when_path_resolution_raises(
    monkeypatch: pytest.MonkeyPatch, boom: type[Exception]
) -> None:
    """Resolution must not break pytest startup.

    Regression: the slot path was resolved OUTSIDE the guard, so an
    unresolvable home (``Path.home()`` -> RuntimeError) or a failing
    ``gethostname()`` propagated out of the hook instead of failing open.
    """
    monkeypatch.delenv(ct._SLOT_DIR_ENV, raising=False)
    monkeypatch.setattr(ct, "_held_slots", [])

    def _raise() -> pathlib.Path:
        raise boom("nope")

    monkeypatch.setattr(pathlib.Path, "home", staticmethod(_raise))

    assert ct._claim_worker_slots(10, 4) == 4  # min(capacity, cap)
    assert ct._held_slots == []


def test_claim_fails_open_when_hostname_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ct, "_held_slots", [])

    def _raise() -> str:
        raise OSError("no hostname")

    monkeypatch.setattr(socket, "gethostname", _raise)

    assert ct._claim_worker_slots(10, 6) == 6
    assert ct._held_slots == []


def test_claim_fails_open_when_the_dir_cannot_be_made(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bookkeeping trouble must never block a test run."""
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("", encoding="utf-8")
    monkeypatch.setenv(ct._SLOT_DIR_ENV, str(blocker))
    monkeypatch.setattr(ct, "_held_slots", [])

    assert ct._claim_worker_slots(8, 64) == 8
    assert ct._held_slots == []


def test_an_unwritable_slot_dir_drops_to_one_worker_and_says_why(
    slot_dir: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A directory that EXISTS but cannot be written is the case ``mkdir`` misses.

    ``mkdir(exist_ok=True)`` succeeds on it -- Linux reports EEXIST before it checks
    write permission -- so the failure only appears at the first ``os.open``. It must NOT
    fail open to the unbudgeted ceiling: if this run cannot take a lock then neither can a
    concurrent one, so both would get the full cap with no coordination, which is the
    oversubscription the budget exists to prevent. One worker, and a warning naming the
    fix, because a silent hour-long suite is a bug nobody can see.

    Requests the ``slot_dir`` fixture (rather than a bare ``tmp_path``) so
    ``ct._slot_dir()`` resolves under the per-test root: this test's own ``os.open``
    denial only fires for a path containing ``"worker-"``, but without the pin
    ``_slot_dir()`` still calls the real ``ct._slot_root()`` default
    (``~/.cache/kirocrew/test-slots``), and the ``mkdir(exist_ok=True)`` this
    module calls before the denied ``open`` runs against that real host directory.
    """
    monkeypatch.setattr(ct, "_held_slots", [])
    real_open = os.open

    def _deny(path, *args, **kwargs):
        if "worker-" in str(path):
            raise PermissionError(13, "read-only", str(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(ct.os, "open", _deny)

    with pytest.warns(UserWarning, match=ct._SLOT_DIR_ENV):
        assert ct._claim_worker_slots(16, 16) == 1
    assert ct._held_slots == []


# ── the hook ───────────────────────────────────────────────────────────


def test_alone_gets_the_whole_machine(budget_host: pathlib.Path) -> None:
    """The speed guarantee: testing alone is unchanged by this budget."""
    assert ct.resolve_workers() == 10


def test_second_run_takes_what_is_left(budget_host: pathlib.Path) -> None:
    budget_host.mkdir(parents=True, exist_ok=True)
    with _holding_slots(budget_host, 7):
        assert ct.resolve_workers() == 3


def test_memory_binds_before_cores(budget_host: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """8 GiB cannot back 10 workers, whatever the core count says."""
    monkeypatch.setattr(ct, "_host_total_gib", lambda: 8)
    assert ct.resolve_workers() == 8 // ct._GIB_PER_WORKER


def test_unknown_memory_falls_back_to_cores(
    budget_host: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ct, "_host_total_gib", lambda: 0)
    assert ct.resolve_workers() == 10


def test_a_loaded_laptop_is_bounded_by_what_is_free_not_by_what_it_owns(
    budget_host: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The laptop-crash case: plenty of RAM installed, almost none available.

    A 32 GiB machine with room for two workers free is an ordinary developer
    machine with a browser and an editor open. The STATIC bound sees 32 GiB and
    permits more; only the LIVE bound knows those workers need memory that is
    not there. Expressed against the constants so retuning either divisor does
    not need a test edit.
    """
    monkeypatch.setattr(ct, "_host_total_gib", lambda: 32)
    monkeypatch.setattr(ct, "_host_available_mib", lambda: 2 * ct._GIB_PER_WORKER_AVAILABLE * 1024)

    resolved = ct.resolve_workers()

    assert resolved == 2
    assert resolved < 32 // ct._GIB_PER_WORKER, "the static bound alone would over-grant"


def test_per_worker_reservation_is_platform_aware(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fix's core claim: one worker's reservation is not one number.

    A long-suite worker holds ~4.5 GiB on Linux but 14.9-16.1 GiB on macOS. The
    remeasured Linux/Windows divisor is fatally low for macOS -- four ``-n auto``
    workers reserve 62 GiB on a 36 GiB Mac and the kernel jetsam-kills it --
    while the macOS figure would clamp a healthy Linux host to a handful of
    workers, so the default depends on the platform. Both the static and the
    live reading follow the platform, since they describe the same worker.
    """
    monkeypatch.setattr(ct.platform_compat, "IS_MACOS", True, raising=False)
    assert ct._gib_per_worker() == ct._MACOS_GIB_PER_WORKER
    assert ct._gib_per_worker_available() == ct._MACOS_GIB_PER_WORKER
    monkeypatch.setattr(ct.platform_compat, "IS_MACOS", False, raising=False)
    assert ct._gib_per_worker() == ct._GIB_PER_WORKER
    assert ct._gib_per_worker_available() == ct._GIB_PER_WORKER_AVAILABLE
    # The macOS default is the wall against the overshoot: four workers must not
    # be granted against the reporter's 36 GiB host.
    assert 4 * ct._MACOS_GIB_PER_WORKER > 36


def test_the_live_linux_reservation_is_5_gib_and_matches_the_spawn_cap() -> None:
    """Pins the live per-worker reservation the host OOM was sized from.

    A Linux worker was measured at ~4.5 GiB, so 3 GiB admits more workers than
    the host can hold. The agent-spawn cap in ``resource_status`` sizes the
    same worker, so the two must not drift apart.
    """
    from kiro_crew import resource_status

    assert ct._GIB_PER_WORKER_AVAILABLE == 5
    assert ct._GIB_PER_WORKER == ct._GIB_PER_WORKER_AVAILABLE
    assert ct._GIB_PER_WORKER_AVAILABLE == resource_status._DEFAULT_XDIST_PER_WORKER_GB
    assert ct._MACOS_GIB_PER_WORKER == resource_status._MACOS_XDIST_PER_WORKER_GB


def test_a_starved_host_floors_at_one_worker_instead_of_refusing(
    budget_host: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Slow is the right answer here; refusing to run is not.

    A developer on a swapping machine still legitimately wants to run one test
    file, and this hook must never raise out of pytest startup.
    """
    monkeypatch.setattr(ct, "_host_total_gib", lambda: 16)
    monkeypatch.setattr(ct, "_host_available_mib", lambda: 200)

    assert ct.resolve_workers() == 1


def test_env_cap_lowers_the_ceiling(budget_host: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ct._MAX_WORKERS_ENV, "3")
    assert ct.resolve_workers() == 3


def test_garbage_env_cap_falls_back_to_default(
    budget_host: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ct._MAX_WORKERS_ENV, "not-a-number")
    assert ct.resolve_workers() == 10


def test_the_xdist_env_var_is_honoured_as_a_ceiling(
    budget_host: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """xdist's own knob must not be discarded by taking over its hook.

    ``pytest_xdist_auto_num_workers`` is ``firstresult``, and a conftest impl
    outranks a plugin impl -- so this hook runs INSTEAD of xdist's default, which
    is where the variable would otherwise have been read. Kiro Crew itself seeds
    it with a memory-aware cap at every agent spawn boundary, so discarding it
    would hand an agent session more workers than it deliberately asked for.
    """
    monkeypatch.setenv(ct._XDIST_ENV_CAP, "4")

    assert ct.resolve_workers() == 4


def test_the_xdist_env_var_is_a_ceiling_not_a_floor(
    budget_host: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It may only tighten. A value above what memory allows is still clamped."""
    monkeypatch.setenv(ct._XDIST_ENV_CAP, "64")
    monkeypatch.setattr(ct, "_host_available_mib", lambda: 2 * ct._GIB_PER_WORKER_AVAILABLE * 1024)

    assert ct.resolve_workers() == 2


@pytest.mark.parametrize("raw", ["", "not-a-number", "0", "-3"])
def test_an_unusable_xdist_env_var_is_inert(
    budget_host: pathlib.Path, monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    """Never let a malformed ceiling collapse the run.

    ``0`` is included deliberately: xdist treats a falsy value as unset, and a
    literal zero must not read as "zero workers".
    """
    monkeypatch.setenv(ct._XDIST_ENV_CAP, raw)

    assert ct.resolve_workers() == 10


# ── saying so ──────────────────────────────────────────────────────────


def test_a_memory_clamped_run_says_why(
    budget_host: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The remedy is only obvious once the cause is named."""
    monkeypatch.setattr(ct, "_host_total_gib", lambda: 16)
    monkeypatch.setattr(ct, "_host_available_mib", lambda: 2 * 1024)

    with pytest.warns(UserWarning, match="slow, not stuck"):
        assert ct.resolve_workers() == 1


def test_a_healthy_host_is_silent(
    budget_host: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The whole common path -- every CI runner, every idle workstation.

    A budget that narrates on a host it did not clamp trains everyone to ignore
    it, which costs exactly the run where it mattered.
    """
    monkeypatch.setattr(ct, "_host_total_gib", lambda: 64)
    monkeypatch.setattr(ct, "_host_available_mib", lambda: 60 * 1024)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert ct.resolve_workers() == 10

    # THIS module's warnings only. ``simplefilter("always")`` + ``record=True``
    # captures every warning raised in the window, including a ``ResourceWarning``
    # from an unclosed event loop that a PREVIOUS test in the same xdist worker
    # leaked and the garbage collector happened to reap inside this call. That made
    # the assertion order-dependent — observed red on a 3.12 shard as two
    # "unclosed event loop <_UnixSelectorEventLoop ...>" entries — while saying
    # nothing about the budget, which is the only thing this test is about. Every
    # message the budget emits carries this prefix (every ``warnings.warn`` call in
    # ``xdist_budget`` uses it).
    narrated = [str(w.message) for w in caught if "xdist worker budget" in str(w.message)]
    assert narrated == []


def _budget_warnings(claim: Callable[[], int]) -> tuple[int, list[str]]:
    """Run *claim* and return what it granted with every budget message, in order.

    Filtered on the prefix every budget message carries, for the reason
    ``test_a_healthy_host_is_silent`` gives.
    """
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        granted = claim()
    return granted, [str(w.message) for w in caught if "xdist worker budget" in str(w.message)]


class _Host(NamedTuple):
    cores: int
    total_gib: int
    available_mib: int
    cgroup_mib: int = 0
    xdist_env_cap: str = ""


_PER_WORKER = ct._GIB_PER_WORKER_AVAILABLE
# Installed RAM that backs exactly three workers, with one GiB of it in use, so the
# free reading backs three as well and is not the tighter bound.
_THREE_WORKERS_GIB = 3 * ct._GIB_PER_WORKER + 1


@pytest.mark.parametrize(
    ("host", "workers", "said", "unsaid"),
    [
        pytest.param(
            # A local-gate batch on a 192-core host: its 600 GiB cgroup ceiling gives
            # 120 slots, 465.3 GiB free backs 93 workers, and the gate's own ceiling
            # is 12, so no memory reading lowers the count.
            _Host(
                cores=192,
                total_gib=740,
                available_mib=476_467,
                cgroup_mib=600 * 1024,
                xdist_env_cap="12",
            ),
            12,
            [(f"12 of {ct._DEFAULT_WORKER_CAP} workers", f"{ct._XDIST_ENV_CAP}=12")],
            ("GiB free", "cgroup", "free some memory", "other runs"),
            id="the-gate-ceiling-on-a-big-host",
        ),
        pytest.param(
            _Host(cores=10, total_gib=64, available_mib=2 * _PER_WORKER * 1024, xdist_env_cap="8"),
            2,
            [
                ("8 of 10 workers", f"{ct._XDIST_ENV_CAP}=8"),
                ("2 of 8 workers", f"{2 * _PER_WORKER:.1f} GiB free", "free some memory"),
            ],
            ("other runs",),
            id="a-ceiling-then-free-memory",
        ),
        pytest.param(
            _Host(cores=10, total_gib=64, available_mib=2 * _PER_WORKER * 1024),
            2,
            [("2 of 10 workers", f"{2 * _PER_WORKER:.1f} GiB free", "free some memory")],
            (ct._XDIST_ENV_CAP, "other runs"),
            id="free-memory",
        ),
        pytest.param(
            _Host(
                cores=10,
                total_gib=_THREE_WORKERS_GIB,
                available_mib=(_THREE_WORKERS_GIB - 1) * 1024,
            ),
            3,
            [("3 of 10 workers", f"{_THREE_WORKERS_GIB} GiB installed", "-- run a subset")],
            ("free some memory", "cgroup", ct._XDIST_ENV_CAP),
            id="installed-ram",
        ),
        pytest.param(
            _Host(
                cores=10,
                total_gib=256,
                available_mib=200 * 1024,
                cgroup_mib=_PER_WORKER * 1024,
            ),
            1,
            [
                (
                    "1 of 10 workers",
                    f"{_PER_WORKER:.1f} GiB cgroup limit",
                    "raise the cgroup memory limit",
                )
            ],
            ("free some memory", ct._XDIST_ENV_CAP),
            id="a-cgroup-limit",
        ),
        pytest.param(
            # A cgroup ceiling a GiB under installed RAM that backs the same three
            # workers: raising it adds none, so installed RAM is what is named.
            _Host(
                cores=10,
                total_gib=_THREE_WORKERS_GIB,
                available_mib=(_THREE_WORKERS_GIB - 1) * 1024,
                cgroup_mib=(_THREE_WORKERS_GIB - 1) * 1024,
            ),
            3,
            [("3 of 10 workers", f"{_THREE_WORKERS_GIB} GiB installed", "-- run a subset")],
            ("cgroup", "free some memory", ct._XDIST_ENV_CAP),
            id="a-cgroup-that-backs-as-many-workers-as-installed-ram",
        ),
        pytest.param(
            # A cgroup ceiling and the free memory that each back the same two workers:
            # raising either alone adds none, so the line asks for both.
            _Host(
                cores=10,
                total_gib=64,
                available_mib=2 * _PER_WORKER * 1024,
                cgroup_mib=2 * _PER_WORKER * 1024,
            ),
            2,
            [
                (
                    "2 of 10 workers",
                    f"{2 * _PER_WORKER:.1f} GiB cgroup limit",
                    "raise the cgroup memory limit and free some memory, or run a subset",
                )
            ],
            (ct._XDIST_ENV_CAP, "other runs"),
            id="a-cgroup-and-free-memory-that-back-the-same-count",
        ),
        pytest.param(
            _Host(cores=10, total_gib=64, available_mib=60 * 1024, xdist_env_cap="10"),
            10,
            [],
            ("xdist worker budget",),
            id="a-ceiling-at-the-core-count-lowers-nothing",
        ),
    ],
)
def test_each_limit_that_lowered_the_count_names_itself(
    budget_host: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    host: _Host,
    workers: int,
    said: list[tuple[str, ...]],
    unsaid: tuple[str, ...],
) -> None:
    """One message per limit that lowered the count, each naming that limit.

    A message naming the wrong limit sends its reader to the wrong fix. A run held to
    12 by the gate's own ``PYTEST_XDIST_AUTO_NUM_WORKERS`` on a host with 465 GiB free
    must not be told to free memory, and neither must a run bound by a cgroup ceiling
    or by installed RAM, which no amount of freed memory can raise.
    """
    monkeypatch.setattr(os, "cpu_count", lambda: host.cores)
    monkeypatch.setattr(ct, "_host_total_gib", lambda: host.total_gib)
    monkeypatch.setattr(ct, "_cgroup_limit_mib", lambda: host.cgroup_mib)
    monkeypatch.setattr(ct, "_host_available_mib", lambda: host.available_mib)
    if host.xdist_env_cap:
        monkeypatch.setenv(ct._XDIST_ENV_CAP, host.xdist_env_cap)

    granted, messages = _budget_warnings(ct.resolve_workers)

    assert granted == workers
    assert len(messages) == len(said), messages
    for message, fragments in zip(messages, said):
        for fragment in fragments:
            assert fragment in message, (fragment, message)
    for fragment in unsaid:
        assert not any(fragment in message for message in messages), (fragment, messages)


def test_the_memory_line_names_the_sample_the_grant_used(
    budget_host: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Free memory that moves while the claim runs cannot change what the line names.

    The first reading, one MiB under three workers, sets the count to 2. A later one
    backs three, so a line that read memory again would find no reading at 2 and drop
    "free some memory". The grant and its line share one sample.
    """
    three_workers_mib = 3 * _PER_WORKER * 1024
    later = itertools.chain([three_workers_mib - 1], itertools.repeat(three_workers_mib))
    monkeypatch.setattr(ct, "_host_available_mib", lambda: next(later))

    granted, messages = _budget_warnings(ct.resolve_workers)

    assert granted == 2
    assert len(messages) == 1, messages
    assert "2 of 10 workers" in messages[0] and "free some memory" in messages[0], messages


def test_a_contended_host_names_the_other_run_not_memory(
    budget_host: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Different cause, different remedy: this capacity comes back on its own.

    The message counts the held slots against the range, because "1 of 10 workers"
    reads the same beside a busy host as beside a full one.
    """
    budget_host.mkdir(parents=True, exist_ok=True)
    with _holding_slots(budget_host, 9):
        granted, messages = _budget_warnings(ct.resolve_workers)
    assert granted == 1
    assert messages == [
        "xdist worker budget: 1 of 10 workers -- other runs hold 9 of this host's 10 "
        "worker slots. Slow, not stuck; capacity returns when they exit."
    ]


@pytest.mark.parametrize(
    "claim",
    [
        pytest.param(ct.resolve_workers, id="auto"),
        pytest.param(lambda: ct.claim_explicit_workers(4), id="explicit-n"),
    ],
)
def test_an_unwritable_slot_dir_is_not_blamed_on_other_runs(
    budget_host: pathlib.Path, monkeypatch: pytest.MonkeyPatch, claim: Callable[[], int]
) -> None:
    """A claim that cannot create its first slot file names the directory, and only that.

    It stops with no slot found locked, so a second message saying other runs hold the
    rest would send the reader looking for a run that does not exist.
    """
    budget_host.mkdir(parents=True, exist_ok=True)
    real_open = os.open

    def _deny(path, *args, **kwargs):
        if "worker-" in str(path):
            raise PermissionError(13, "read-only", str(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(ct.os, "open", _deny)

    granted, messages = _budget_warnings(claim)

    assert granted == 1
    assert len(messages) == 1, messages
    assert ct._SLOT_DIR_ENV in messages[0]


@pytest.mark.parametrize(
    ("claim", "said"),
    [
        pytest.param(ct.resolve_workers, "gets 3 of 10 workers", id="auto"),
        pytest.param(lambda: ct.claim_explicit_workers(6), "gets 3 of 6 workers", id="explicit-n"),
    ],
)
def test_a_scan_cut_short_by_a_slot_file_counts_no_held_slot(
    budget_host: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    claim: Callable[[], int],
    said: str,
) -> None:
    """A claim that stops at a slot file it cannot create has seen only part of the host.

    Another run holds slot 2 and slot 4 cannot be created, so this run takes 0, 1 and 3
    and never looks past 4. The one held slot it saw is not how many other runs hold,
    so no message counts it: the directory's message names the cause and the workers
    the run got.
    """
    budget_host.mkdir(parents=True, exist_ok=True)
    real_open = os.open
    uncreatable = str(ct._slot_path(budget_host, 4))

    def _deny(path, *args, **kwargs):
        if str(path) == uncreatable:
            raise PermissionError(13, "quota exhausted", str(path))
        return real_open(path, *args, **kwargs)

    with _holding_slots_here(budget_host, range(2, 3)):
        monkeypatch.setattr(ct.os, "open", _deny)
        granted, messages = _budget_warnings(claim)

    assert granted == 3
    assert len(messages) == 1, messages
    assert ct._SLOT_DIR_ENV in messages[0]
    assert said in messages[0], messages[0]


@pytest.mark.parametrize(
    "claim",
    [
        pytest.param(ct.resolve_workers, id="auto"),
        pytest.param(lambda: ct.claim_explicit_workers(4), id="explicit-n"),
    ],
)
def test_a_slot_dir_that_cannot_lock_is_not_blamed_on_other_runs(
    budget_host: pathlib.Path, monkeypatch: pytest.MonkeyPatch, claim: Callable[[], int]
) -> None:
    """A filesystem that cannot lock at all is not another run holding every slot.

    Both lock helpers answer the way they do on such a mount (``ENOLCK``, ``EINVAL`` on
    some network filesystems): the plain one folds the error into "busy", the raising
    one raises it. The run still gets its floor of one, and the one message names the
    directory, not other runs.
    """
    budget_host.mkdir(parents=True, exist_ok=True)

    def _cannot_lock(fd: int, *, exclusive: bool = False) -> bool:
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr(ct.platform_compat, "try_acquire_lock", lambda fd, *, exclusive=False: False)
    monkeypatch.setattr(ct.platform_compat, "try_acquire_lock_or_raise", _cannot_lock)

    granted, messages = _budget_warnings(claim)

    assert granted == 1
    assert len(messages) == 1, messages
    assert ct._SLOT_DIR_ENV in messages[0]
    assert "other runs" not in messages[0], messages[0]


def test_an_unlockable_slot_the_run_did_not_need_says_nothing(
    slot_dir: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A slot file that cannot be locked lowers nothing when the run still got its cap.

    On a 64-core host the cap of 32 leaves slots to spare, so slot 0 failing to lock
    still leaves the run its 32 workers, and a run the budget did not narrow stays
    silent. The failing slot is picked by file identity, not by call order.
    """
    monkeypatch.setattr(os, "cpu_count", lambda: 64)
    monkeypatch.setattr(ct, "_host_total_gib", lambda: 512)
    monkeypatch.delenv(ct._MAX_WORKERS_ENV, raising=False)
    first = ct._slot_path(slot_dir, 0)
    real_lock = ct.platform_compat.try_acquire_lock_or_raise

    def _slot_0_cannot_lock(fd: int, *, exclusive: bool = False) -> bool:
        if os.path.samestat(os.fstat(fd), os.stat(first)):
            raise OSError(errno.ENOLCK, "No locks available")
        return real_lock(fd, exclusive=exclusive)

    monkeypatch.setattr(ct.platform_compat, "try_acquire_lock_or_raise", _slot_0_cannot_lock)

    granted, messages = _budget_warnings(ct.resolve_workers)

    assert granted == ct._DEFAULT_WORKER_CAP
    assert messages == []


@pytest.mark.parametrize("problem", ["cannot-create", "cannot-lock"])
def test_a_slot_dir_problem_at_a_one_worker_cap_says_nothing(
    budget_host: pathlib.Path, monkeypatch: pytest.MonkeyPatch, problem: str
) -> None:
    """A run capped at one worker gets that worker on the floor, so it lost nothing.

    The slot directory's problem cost no worker, and a run the budget did not narrow
    stays silent, however the slot files fail.
    """
    monkeypatch.setenv(ct._MAX_WORKERS_ENV, "1")
    budget_host.mkdir(parents=True, exist_ok=True)
    if problem == "cannot-create":
        real_open = os.open

        def _deny(path, *args, **kwargs):
            if "worker-" in str(path):
                raise PermissionError(13, "read-only", str(path))
            return real_open(path, *args, **kwargs)

        monkeypatch.setattr(ct.os, "open", _deny)
    else:

        def _cannot_lock(fd: int, *, exclusive: bool = False) -> bool:
            raise OSError(errno.ENOLCK, "No locks available")

        monkeypatch.setattr(ct.platform_compat, "try_acquire_lock_or_raise", _cannot_lock)

    granted, messages = _budget_warnings(ct.resolve_workers)

    assert granted == 1
    assert messages == []


def test_the_slot_directory_line_comes_after_the_ceiling_it_was_cut_from(
    budget_host: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lines follow the order the budget applies its limits: the ceiling, then slots.

    The claim runs after the ceiling is set, so its slot-directory line, which counts
    workers out of that ceiling, prints after the line that names the ceiling.
    """
    monkeypatch.setenv(ct._XDIST_ENV_CAP, "8")
    budget_host.mkdir(parents=True, exist_ok=True)
    real_open = os.open

    def _deny(path, *args, **kwargs):
        if "worker-" in str(path):
            raise PermissionError(13, "read-only", str(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(ct.os, "open", _deny)

    granted, messages = _budget_warnings(ct.resolve_workers)

    assert granted == 1
    assert len(messages) == 2, messages
    assert f"{ct._XDIST_ENV_CAP}=8" in messages[0], messages
    assert ct._SLOT_DIR_ENV in messages[1] and "1 of 8 workers" in messages[1], messages


def test_big_host_still_capped_at_default(
    slot_dir: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The original 64-core regression finding stays enforced."""
    monkeypatch.setattr(os, "cpu_count", lambda: 64)
    monkeypatch.setattr(ct, "_host_total_gib", lambda: 512)
    monkeypatch.delenv(ct._MAX_WORKERS_ENV, raising=False)
    assert ct.resolve_workers() == ct._DEFAULT_WORKER_CAP


def test_two_runs_on_a_big_host_both_get_the_cap(
    slot_dir: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End of the same regression, seen through the hook."""
    monkeypatch.setattr(os, "cpu_count", lambda: 64)
    monkeypatch.setattr(ct, "_host_total_gib", lambda: 512)
    monkeypatch.delenv(ct._MAX_WORKERS_ENV, raising=False)
    slot_dir.mkdir(parents=True, exist_ok=True)
    with _holding_slots(slot_dir, ct._DEFAULT_WORKER_CAP):
        assert ct.resolve_workers() == ct._DEFAULT_WORKER_CAP


# ── release ────────────────────────────────────────────────────────────


def test_sessionfinish_releases_every_slot(slot_dir: pathlib.Path) -> None:
    ct._claim_worker_slots(5, 64)
    assert len(ct._held_slots) == 5

    ct.release_worker_slots()

    assert ct._held_slots == []


def test_sessionfinish_is_a_noop_without_slots(slot_dir: pathlib.Path) -> None:
    """xdist workers also run this hook and hold nothing."""
    assert ct._held_slots == []
    ct.release_worker_slots()
    assert ct._held_slots == []


def test_a_process_forked_from_the_run_leaves_its_slots_alone(
    slot_dir: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It ends its own session with the parent's descriptors, and the lock is theirs in common."""
    ct._claim_worker_slots(5, 64)
    with monkeypatch.context() as forked:
        forked.setattr(os, "getpid", lambda: 1)
        ct.release_worker_slots()
    assert len(ct._held_slots) == 5
    ct.release_worker_slots()
    assert ct._held_slots == []


def test_released_capacity_is_reusable(slot_dir: pathlib.Path) -> None:
    assert ct._claim_worker_slots(4, 64) == 4
    ct.release_worker_slots()
    assert ct._claim_worker_slots(4, 64) == 4


class _FakeOption:
    def __init__(self, numprocesses: object) -> None:
        self.numprocesses = numprocesses


class _FakeConfig:
    def __init__(self, numprocesses: object) -> None:
        self.option = _FakeOption(numprocesses)


def _run_cmdline_hook(numprocesses: object) -> object:
    config = _FakeConfig(numprocesses)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        ct.budget_explicit_workers(config)
    return config.option.numprocesses


def test_an_explicit_n_claims_slots_and_clamps_to_what_is_free(budget_host: pathlib.Path) -> None:
    """The OOM path: an explicit ``-n 8`` beside another run that holds 7 of 10 slots.

    On old code an explicit count skipped the pool, so this run spawned 8 workers on
    top of the 7 already held -- 15 against a 10-worker host. It must get the 3 left.
    """
    budget_host.mkdir(parents=True, exist_ok=True)
    with _holding_slots(budget_host, 7):
        assert _run_cmdline_hook(8) == 3
    assert len(ct._held_slots) == 3  # held for the run, released at sessionfinish


def test_an_explicit_n_that_fits_is_unchanged_but_still_held(budget_host: pathlib.Path) -> None:
    assert _run_cmdline_hook(4) == 4
    assert len(ct._held_slots) == 4  # a later -n auto run must see these as taken


def test_an_explicit_n_on_a_full_host_floors_at_one_and_warns(budget_host: pathlib.Path) -> None:
    budget_host.mkdir(parents=True, exist_ok=True)
    with _holding_slots(budget_host, 10):
        with pytest.warns(UserWarning, match=r"-n 6 clamped to 1 ") as record:
            assert ct.claim_explicit_workers(6) == 1
    # The clamp fires only when other runs hold slots, so naming the bypass here
    # would invite the uncounted oversubscription this pool exists to stop.
    assert all(ct._EXPLICIT_BYPASS_ENV not in str(w.message) for w in record)


def test_an_explicit_n_alone_on_a_small_host_keeps_its_workers(
    budget_host: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A CI shard's ``-n 4`` on a 16 GiB runner backs 3 by memory, but it chose 4."""
    monkeypatch.setattr(ct, "_host_total_gib", lambda: 16)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert ct.claim_explicit_workers(4) == 4


def test_an_explicit_n_beside_another_run_stays_inside_the_memory_range(
    budget_host: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """16 GiB backs 3 workers. Another run holds 2, so ``-n 4`` gets the 1 left, not 2."""
    monkeypatch.setattr(ct, "_host_total_gib", lambda: 16)
    budget_host.mkdir(parents=True, exist_ok=True)
    with _holding_slots(budget_host, 2):
        with pytest.warns(UserWarning, match="other runs hold 2 of this host's 3 worker slots"):
            assert ct.claim_explicit_workers(4) == 1


def test_an_explicit_n_counts_held_slots_in_the_range_it_probed(
    budget_host: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """16 GiB backs 3 workers; ``-n 6`` probes past them once it holds all 3.

    Another run holds slots 3 and 4, above that memory range, so this run takes 0-2 and
    5: 4 workers. The 2 held slots are counted against the 6 it probed, not against
    the 3 below them.
    """
    monkeypatch.setattr(ct, "_host_total_gib", lambda: 16)
    budget_host.mkdir(parents=True, exist_ok=True)
    with _holding_slots_here(budget_host, range(3, 5)):
        with pytest.warns(UserWarning, match="other runs hold 2 of this host's 6 worker slots"):
            assert ct.claim_explicit_workers(6) == 4


def test_the_clamp_warning_names_the_real_cause(budget_host: pathlib.Path) -> None:
    with pytest.warns(UserWarning, match="this host has 10 cores"):
        assert ct.claim_explicit_workers(16) == 10


def test_the_bypass_env_var_skips_the_pool(
    budget_host: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ct._EXPLICIT_BYPASS_ENV, "1")
    budget_host.mkdir(parents=True, exist_ok=True)
    with _holding_slots(budget_host, 10):
        assert _run_cmdline_hook(8) == 8
    assert ct._held_slots == []


@pytest.mark.parametrize("value", [None, 0, "auto", "logical", True])
def test_the_hook_leaves_non_counts_alone(budget_host: pathlib.Path, value: object) -> None:
    """``-n0``, no xdist, and ``auto`` (resolved later by the auto hook) are untouched."""
    assert _run_cmdline_hook(value) is value
    assert ct._held_slots == []


def test_the_fork_runner_claims_slots_too(budget_host: pathlib.Path) -> None:
    """``-n0 --fork-workers=8`` starts as many processes as ``-n 8``."""
    budget_host.mkdir(parents=True, exist_ok=True)
    config = _FakeConfig(0)
    config.option.fork_workers = 8  # type: ignore[attr-defined]
    with _holding_slots(budget_host, 7):
        with pytest.warns(UserWarning, match="clamped to 3"):
            ct.budget_explicit_workers(config)
    assert config.option.fork_workers == 3  # type: ignore[attr-defined]
    assert config.option.numprocesses == 0 and len(ct._held_slots) == 3


def test_an_xdist_worker_claims_nothing(budget_host: pathlib.Path) -> None:
    config = _FakeConfig(4)
    config.workerinput = {}  # type: ignore[attr-defined]
    ct.budget_explicit_workers(config)
    assert config.option.numprocesses == 4
    assert ct._held_slots == []


def test_the_explicit_n_hook_runs_before_xdist_turns_n_into_tx(
    request: pytest.FixtureRequest,
) -> None:
    """xdist's own ``tryfirst`` impl copies ``numprocesses`` into ``config.option.tx``.

    A clamp applied after it changes nothing, so the rootdir conftest impl must be called
    first. pluggy calls the hookimpl list from the END, so it must sit after xdist's.
    """
    rootdir_conftest = pathlib.Path(ct.__file__).parent / "conftest.py"
    impls = request.config.pluginmanager.hook.pytest_cmdline_main.get_hookimpls()
    files = [pathlib.Path(getattr(impl.plugin, "__file__", "") or "") for impl in impls]
    ours = [i for i, path in enumerate(files) if path == rootdir_conftest]
    xdist = [i for i, impl in enumerate(impls) if impl.plugin_name == "xdist"]
    assert ours and xdist, [impl.plugin_name for impl in impls]
    assert ours[0] > xdist[0], [impl.plugin_name for impl in impls]


def test_a_real_explicit_n_run_is_clamped_by_held_slots(tmp_path: pathlib.Path) -> None:
    """End to end, through pytest and xdist: ``-n 3`` on a host whose slots are all held.

    Red on old code, where the explicit count skipped the pool and spawned 3 workers.
    The parent computes the same static capacity the child will, holds every slot, and
    the child must start exactly one worker.
    """
    slot_root = tmp_path / "slots"
    slot_dir = slot_root / ct._host_key()
    slot_dir.mkdir(parents=True)
    cores = os.cpu_count() or 1
    capacity = max(ct._static_memory_bounded_capacity(cores), min(3, cores))
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
    env.pop(ct._EXPLICIT_BYPASS_ENV, None)
    env[ct._SLOT_DIR_ENV] = str(slot_root)
    repo = pathlib.Path(ct.__file__).parent
    with _holding_slots(slot_dir, capacity):
        out = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-n",
                "3",
                "-p",
                "no:cacheprovider",
                "-q",
                "--color=no",
                "test/test_xdist_auto_cap.py",
                "-k",
                "respects_overrides",
            ],
            cwd=repo,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=default_timeout(),
        )
    combined = out.stdout + out.stderr
    assert out.returncode == 0, combined[-4000:]
    assert "created: 1/1 worker" in combined, combined[-4000:]
    assert "-n 3 clamped to 1" in combined, combined[-4000:]


def test_the_expected_count_is_the_resolved_one_and_claims_nothing(
    budget_host: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gate plans its test set for this many workers before pytest starts them."""
    assert [ct.expected_workers(cap) for cap in (4, 12)] == [4, 10]
    monkeypatch.setattr(ct, "_host_total_gib", lambda: 16)
    expected = ct.expected_workers(12)
    assert expected < 10 and not list(budget_host.glob("*.lock"))
    monkeypatch.setenv(ct._XDIST_ENV_CAP, "12")
    assert ct.resolve_workers() == expected
