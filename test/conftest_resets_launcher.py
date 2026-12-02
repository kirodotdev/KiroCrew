"""Per-test reset of the caches that keep a resolved program path for the process.

``kiro_crew.agent._KIROCREW_BIN`` keeps the ``kirocrew`` launcher. The memo is declared
in ``kiro_crew.agent_parts.kirocrew_launcher``, but ``_facade_compose`` runs that
owner's functions on ``kiro_crew.agent``'s globals, so the value they fill lives on
``kiro_crew.agent`` and the reset below clears it there. Dev Fleet's
``runtime._TRUSTED_BIN_CACHE`` keeps each trusted ``git``/``gh`` answer, ``None``
included, and ``runtime._GIT_TRUSTED_HELPERS`` the credential helpers its first
``git config`` read returned (``None`` until loaded).

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard

_DEV_FLEET_RUNTIME = "kiro_crew.apps.builtins.dev_fleet.runtime"


def _forget() -> None:
    agent = sys.modules.get("kiro_crew.agent")
    if agent is not None:
        agent._KIROCREW_BIN = None
    runtime = sys.modules.get(_DEV_FLEET_RUNTIME)
    if runtime is not None:
        runtime._TRUSTED_BIN_CACHE.clear()
        runtime._GIT_TRUSTED_HELPERS = None


@per_test_guard
def _forget_resolved_bins():
    """Forget every resolved program path before and after each test.

    ``agent._resolve_kirocrew_bin`` and Dev Fleet's ``runtime._trusted_bin`` cache their
    answer for the life of the process. A test that resolves one while
    ``platform_compat.IS_WINDOWS``, ``sys.exec_prefix`` or the install walk is patched
    caches an answer chosen under those patches, and every later test on the worker
    gets it instead of its own. On Windows the launcher comes back as ``kirocrew.EXE``
    from the PATH step where the install's own step names ``kirocrew.exe``; and with
    ``IS_WINDOWS`` patched off no ``.exe`` suffix is tried, so ``git`` caches as
    ``None`` and a later ``_run_cmd(["git", ...])`` answers "no trusted executable for
    'git'". The trusted credential helpers load once per process the same way, so a
    test whose stubbed ``git config`` answered with helpers would hand them to every
    later Dev Fleet git env on the worker. Read from ``sys.modules`` so a test that
    never imports either module pays nothing.
    """
    _forget()
    yield
    _forget()
