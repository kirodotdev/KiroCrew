"""Per-test reset of the caches that keep a resolved program path for the process.

``kiro_crew.agent._KIROCREW_BIN`` keeps the ``kirocrew`` launcher. The memo is declared
in ``kiro_crew.agent_parts.kirocrew_launcher``, but ``_facade_compose`` runs that
owner's functions on ``kiro_crew.agent``'s globals, so the value they fill lives on
``kiro_crew.agent`` and the reset below clears it there. ``token_mint._SSH_BIN_LOGGED``
keeps each ssh client answer already logged, which would silence a later test's line.
``powershell_language_mode.full_language`` keeps each PowerShell's language-mode answer,
``True`` or ``False``, for the process.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import gc
import sys

from conftest_guards import per_test_guard


def _forget() -> None:
    agent = sys.modules.get("kiro_crew.agent")
    if agent is not None:
        agent._KIROCREW_BIN = None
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

    ``agent._resolve_kirocrew_bin`` caches its answer for the life of the process. A
    test that resolves one while ``platform_compat.IS_WINDOWS``, ``sys.exec_prefix`` or
    the install walk is patched caches an answer chosen under those patches, and every
    later test on the worker gets it instead of its own. On Windows the launcher comes
    back as ``kirocrew.EXE`` from the PATH step where the install's own step names
    ``kirocrew.exe``. A test that stubs the language-mode probe's process start would
    otherwise hand its answer to every later test on the worker.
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

    On POSIX a refresh that writes a new link queues
    ``replace_link_with_forwarder``, which runs the launcher with ``--version``
    the same way; a test of that check patches it back.
    """
    from kiro_crew import env_own_kirocrew, env_own_kirocrew_posix

    _floor_monkeypatch.setattr(env_own_kirocrew, "windows_exe_stub", lambda: None)
    _floor_monkeypatch.setattr(
        env_own_kirocrew_posix, "replace_link_with_forwarder", lambda *_a: None
    )


@per_test_guard
def _undecided_opt2_launch():
    """Start and end each test with no ``-OO`` launch decision made and fills open.

    ``opt2_pycache._ready`` is decided once per process from the install and the
    cache on disk, and a stop closes the process to later background compiles, so one
    test's state would otherwise be every later test's.
    """

    def reset():
        module = sys.modules.get("kiro_crew.opt2_pycache")
        if module is not None:
            module._ready = module._UNDECIDED
            module._compile.stopping = False
        module = sys.modules.get("kiro_crew.boot_image_refresh")
        if module is not None:
            module._compile.stopping = False

    reset()
    try:
        yield
    finally:
        reset()


@per_test_guard
def _imports_as_python_ships_them():
    """End each test with no boot image serving the worker's imports, and with its GC.

    ``_bootstrap.main`` and ``cli.main`` for ``gateway`` put :mod:`kiro_crew.boot_image` and
    :mod:`kiro_crew.docstring_drop` in front of ``sys.meta_path``, ``dataclasses`` and
    ``re`` and pause the cyclic GC, for the life of the process. ``boot_image._State`` also
    keeps the modules a start had loaded when it was ready, which a later test's image would
    name, and ``boot_prefetch.started`` that this process reads ahead, which keeps a later
    test's :func:`~kiro_crew.boot_prefetch.start` from reading.
    """

    def forget() -> None:
        module = sys.modules.get("kiro_crew.boot_image")
        if module is not None:
            if module._State.installed:
                module.uninstall()
            module._State.installed = False
            module._State.finder = module._State.codegen = None
            module._State.already_loaded = frozenset()
            module._State.at_ready = ()
        prefetch = sys.modules.get("kiro_crew.boot_prefetch")
        if prefetch is not None:
            prefetch.started = False

    collecting = gc.isenabled()
    before = list(sys.meta_path)
    forget()
    yield
    if collecting:
        gc.enable()
    dropping = sys.modules.get("kiro_crew.docstring_drop")
    if dropping is not None and dropping._Finder not in before:
        sys.meta_path[:] = [f for f in sys.meta_path if f is not dropping._Finder]
    forget()
