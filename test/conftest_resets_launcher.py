"""Per-test reset of the caches that keep a resolved program path for the process.

``kiro_crew.agent._KIROCREW_BIN`` keeps the ``kirocrew`` launcher. The memo is declared
in ``kiro_crew.agent_parts.kirocrew_launcher``, but ``_facade_compose`` runs that
owner's functions on ``kiro_crew.agent``'s globals, so the value they fill lives on
``kiro_crew.agent`` and the reset below clears it there. Dev Fleet's
``runtime._TRUSTED_BIN_CACHE`` keeps each trusted ``git``/``gh`` answer, ``None``
included, and ``runtime._GIT_TRUSTED_HELPERS`` the credential helpers its first
``git config`` read returned (``None`` until loaded). ``token_mint._SSH_BIN_LOGGED``
keeps each ssh client answer already logged, which would silence a later test's line.
``powershell_language_mode.full_language`` keeps each PowerShell's language-mode answer,
``True`` or ``False``, for the process.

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
    token_mint = sys.modules.get("kiro_crew.instances.token_mint")
    if token_mint is not None and hasattr(token_mint, "_SSH_BIN_LOGGED"):
        token_mint._SSH_BIN_LOGGED.clear()
    language_mode = sys.modules.get("kiro_crew.powershell_language_mode")
    # A tree without the probe, or a test's stand-in for it, has nothing to clear.
    clear = getattr(getattr(language_mode, "full_language", None), "cache_clear", None)
    if clear is not None:
        clear()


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
    later Dev Fleet git env on the worker. A test that stubs the language-mode probe's
    process start would otherwise hand its answer to every later test on the worker.
    Read from ``sys.modules`` so a test that never imports these modules pays nothing.
    """
    _forget()
    yield
    _forget()


@per_test_guard
def _no_background_launcher_check(_floor_monkeypatch):
    """No test writes and runs this install's ``kirocrew.exe`` behind its back.

    With pip's console launcher stub in the interpreter's prefix (every Windows
    install), any test that reaches ``agent._refresh_windows_forwarder``, the
    gateway's own start among them, queues ``replace_windows_exe`` on the
    subprocess pool. That job outlives the test: it runs the staged launcher
    with ``--version`` into a temporary file, which the launcher's own child
    can still hold open when the session's temp root is removed. A test of the
    launcher path patches ``windows_exe_stub`` itself and so overrides this.
    """
    from kiro_crew import env_own_kirocrew

    _floor_monkeypatch.setattr(env_own_kirocrew, "windows_exe_stub", lambda: None)


@per_test_guard
def _undecided_opt2_launch():
    """Start and end each test with no ``-OO`` launch decision made and fills open.

    ``opt2_pycache._ready`` is decided once per process from the install and the
    cache on disk, and ``_stopping`` closes the process to fills after a stop, so one
    test's state would otherwise be every later test's.
    """

    def reset():
        module = sys.modules.get("kiro_crew.opt2_pycache")
        if module is not None:
            module._ready = module._UNDECIDED
            module._stopping = False

    reset()
    try:
        yield
    finally:
        reset()
