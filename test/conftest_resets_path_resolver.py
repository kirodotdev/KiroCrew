"""Per-test reset of the ``kiro_crew.executors`` path-resolver pool size, the session's
``subprocess_pool`` executor idle window, and the last WSL Windows profile listing.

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


def _forget_wsl_listing() -> None:
    profiles = sys.modules.get("kiro_crew.security.paths_wsl_profiles")
    listed = getattr(profiles, "_wsl_listed", None)
    if listed is not None:
        listed[0] = None


@per_test_guard
def _forget_the_last_wsl_profile_listing():
    """Forget the last WSL Windows profile listing before and after each test.

    ``paths_wsl_profiles._wsl_listed`` answers the decisions in the 0.1 s after a listing,
    so a later test that lists the same folder in that time would read the profiles an
    earlier test left. Read from ``sys.modules`` so a test that never imports the module
    pays nothing.
    """
    _forget_wsl_listing()
    yield
    _forget_wsl_listing()
