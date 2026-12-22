"""Per-test reset of the ``kiro_crew.executors`` path-resolver pool size, the session's
``subprocess_pool`` executor idle window, and the admin-share fold's own-host answers.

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
    build = getattr(launcher, "_admin_share_re", None)
    if build is not None:
        launcher._LOOPBACK_ADMIN_SHARE = build()


@per_test_guard
def _forget_own_share_hosts():
    """Forget this machine's own share hosts before and after each test.

    ``paths_resolver._own_share_hosts`` reads them once for the life of the process. A
    test that reaches the admin-share fold while ``sys.platform``,
    ``socket.gethostname`` or the address readers are patched would otherwise cache
    the set those patches give for every later test on the worker. A test that runs
    the launcher's ``fold_own_hosts`` would leave its plan's hosts in
    ``_LOOPBACK_ADMIN_SHARE``, so that is rebuilt from the loopback hosts alone.
    Read from ``sys.modules`` so a test that never imports these modules pays nothing.
    """
    _forget()
    yield
    _forget()
