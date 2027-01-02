"""Per-test reset of the ``kiro_crew.executors`` path-resolver pool size, the session's
``subprocess_pool`` executor idle window, the admin-share fold's own-host answers, and
the newest WSL Windows profile listings.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

import pytest
from conftest_guards import per_test_guard

#: The idle window every ``subprocess_pool`` executor runs with under pytest: one day,
#: longer than any run. Finite, so a test of the idle stop can still advance a manual
#: clock past it.
TEST_RUN_IDLE_STOP_SECS = 24 * 3600.0


@pytest.fixture(scope="session", autouse=True)
def _no_pool_idle_stop_in_session():
    """Keep every ``subprocess_pool`` executor's reaper from stopping idle children.

    The shared path-resolver pool lives for the whole worker. Sixty seconds after its last
    request, its reaper thread SIGKILLs the idle children inside whichever test is then
    running, and a test that patches ``os.kill`` for the whole process records those
    calls as its own. A test of the idle stop reads the window off the module.
    """
    from kiro_crew.subprocess_pool import executor as executor_mod

    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(  # flake-ok: a day-long idle window, not a wait bound
            executor_mod, "_IDLE_STOP_SECS", TEST_RUN_IDLE_STOP_SECS
        )
        yield


@per_test_guard
def _path_resolver_pool_keeps_its_import_size(_floor_monkeypatch):
    """Start every test with the pool size a fresh non-gateway import reads.

    A test that runs ``cli.main()`` as ``gateway`` raises it to the gateway's size,
    which would otherwise size the pool of every later test on the same worker.
    """
    from kiro_crew import executors

    _floor_monkeypatch.setattr(
        executors, "_MAX_PATH_RESOLVE_WORKERS", executors._path_resolve_worker_count()
    )


def _forget() -> None:
    resolver = sys.modules.get("kiro_crew.security.paths_resolver")
    # A tree without the own-host fold, or a test's stand-in for it, has nothing to clear.
    clear = getattr(getattr(resolver, "_own_share_hosts", None), "cache_clear", None)
    if clear is not None:
        clear()
    launcher = sys.modules.get("kiro_crew.sandbox_windows_launcher")
    if hasattr(launcher, "_OWN_HOSTS"):
        launcher._OWN_HOSTS = ()
    roots = sys.modules.get("kiro_crew.sandbox_roots_answer")
    if hasattr(roots, "_STALLED_PREFIXES"):
        roots._STALLED_PREFIXES.clear()


def _forget_wsl_listing() -> None:
    profiles = sys.modules.get("kiro_crew.security.paths_wsl_profiles")
    for name in ("_wsl_listed", "_wsl_listing", "_wsl_fences"):
        if (kept := getattr(profiles, name, None)) is not None:  # a tree without it keeps none
            kept.clear()
    fixed, lost = (getattr(profiles, n, None) for n in ("_wsl_fixed", "_wsl_lost"))
    if fixed is not None and lost is not None:
        fixed[0] = None
        lost.clear()


@per_test_guard
def _forget_path_gate_caches():
    """Forget this machine's own share hosts and the newest WSL Windows profile listings,
    before and after each test.

    ``paths_resolver._own_share_hosts`` reads the share hosts once for the life of the
    process. A test that reaches the admin-share fold while ``sys.platform``,
    ``socket.gethostname`` or the address readers are patched would otherwise cache
    the set those patches give for every later test on the worker. A test that runs
    the launcher's ``fold_own_hosts`` would leave its plan's hosts in ``_OWN_HOSTS``,
    so that is emptied. ``sandbox_roots_answer._STALLED_PREFIXES`` holds the spawn roots'
    own stalls, which would refuse a later test's spawn under the same prefix, so it is
    emptied too.

    ``paths_wsl_profiles._wsl_listed`` answers the decisions in the 0.1 s after a listing
    finished, so a later test in that time would read the profiles or the mount table an
    earlier test left, and hand an earlier test's entries to an entry that cannot be read;
    and a ``/mnt/c/Users`` listing an earlier test left in ``_wsl_fixed`` would be the one a
    later test's checks wait for. ``_wsl_listing`` and ``_wsl_fences`` hold entries under a
    path below ``tmp_path``, and pytest gives the path of a test that passed to a later one
    (testing-conventions.md, D11), which would find the earlier test's entry as its own.

    Read from ``sys.modules`` so a test that never imports these modules pays nothing.
    """
    _forget()
    _forget_wsl_listing()
    yield
    _forget()
    _forget_wsl_listing()
