"""Console-script entry that self-heals a stale editable install.

``kirocrew`` is often run from a git checkout (``pip install -e .``). A plain
``git pull`` never re-runs dependency resolution, so a commit that adds a
runtime dependency leaves every subsequent CLI invocation dying at import
time with a raw ``ModuleNotFoundError`` traceback — for a state the tool can
repair itself. Release installs are unaffected (pip resolves
``install_requires`` at install time) and ``kirocrew update`` already re-runs
``pip install -e .``; this closes the git-pull gap.

This module is the console-script entry point
(``kirocrew = kiro_crew._bootstrap:main``). It imports the real CLI and, on
``ModuleNotFoundError`` from a source checkout, installs the checkout's
declared dependencies once and retries the import in-process. A failed import
is side-effect-free (Python evicts the failing module from ``sys.modules``),
so the retry needs no re-exec — which also sidesteps the POSIX/Windows
``execv`` divergence. HOW the install runs is
:func:`kiro_crew.dep_sync.sync_or_reinstall`'s decision: an editable
reinstall where pip can replace the console script, and a dependency-only
install where it cannot — which on Windows is always, since this process was
launched through the very ``kirocrew.exe`` a reinstall would have to rewrite.
That is why the heal now runs there instead of printing a manual one-liner: a
dependency install never touches that wrapper, and a missing dependency is
precisely what brought us here.

Everything imported here MUST be stdlib: this module runs BEFORE the
package's dependencies are known to exist. ``kiro_crew.dep_sync`` is the one
package import it makes, and counts as stdlib for this purpose because it is
required to stay stdlib-only — it imports nothing else, so it cannot raise the
very error being healed, and a test asserts that. Output MUST stay
ASCII-only — it prints before ``platform_compat.ensure_utf8_console()`` has
run, so non-ASCII would UnicodeEncodeError on Windows cp1252 pipes.
"""

from __future__ import annotations

import gc
import importlib
import subprocess
import sys
from pathlib import Path
from typing import Callable, TypeVar

# Module scope, not function-local: these are the only package imports this file
# can safely make at import time. dep_sync, desktop_stdio and stdlib_shadow import
# the standard library only (each asserted by a test) and `version_line` needs nothing beyond
# the package itself (`kiro_crew.__init__` imports only the standard library), so
# none can raise the ModuleNotFoundError this file exists to heal.
from kiro_crew import dep_sync, version_line
from kiro_crew.desktop_stdio import redirect_desktop_stdio
from kiro_crew.inherited_signal_ignores import release_inherited_ignores
from kiro_crew.stdlib_shadow import refuse_if_stdlib_shadowed

_PIP_TIMEOUT_SECS = 300
_T = TypeVar("_T")


def _import_cli() -> Callable[[], None]:
    """Import the real CLI entry (separated so tests can stub the failure)."""
    from kiro_crew.cli import main as cli_main

    return cli_main


def _source_checkout_root() -> Path | None:
    """Repo root when running from an editable/source install, else ``None``.

    An editable install resolves ``kiro_crew`` inside ``<repo>/src/``; a wheel
    install resolves it inside ``site-packages``. Only the former has our
    ``setup.cfg`` two levels up.
    """
    root = Path(__file__).resolve().parents[2]
    if (root / "setup.cfg").is_file() and (root / "src" / "kiro_crew").is_dir():
        return root
    return None


def _self_heal(missing: str) -> bool:
    """Bring this venv up to the checkout's declared dependencies. ``True`` on success.

    The repo path is derived from this module's own ``__file__`` -- never user or
    agent input -- and the argv is built by :mod:`kiro_crew.dep_sync`, which picks
    the editable reinstall where it can run and a dependency-only install where it
    cannot. Windows is the case where it cannot: pip cannot replace the running
    ``kirocrew.exe`` this very process was launched through, and a reinstall that
    dies on it has already deleted the editable ``.pth``. Installing only the
    declared requirements never touches that wrapper, which is why the heal can run
    there at all -- it is exactly the missing dependency that brought us here.
    """
    root = _source_checkout_root()
    if root is None:
        return False
    print(
        f"kirocrew: missing dependency {missing!r} - your checkout added "
        "dependencies since the last install. Installing the declared "
        "requirements to catch up...",
        file=sys.stderr,
    )

    def _emit(message: str, error: bool) -> None:
        # This module's output must stay ASCII (see the module docstring): it
        # prints before ensure_utf8_console(), and these messages carry pip's
        # output and filesystem paths, neither of which is ASCII by nature.
        print(message.encode("ascii", "replace").decode("ascii"), file=sys.stderr)

    try:
        rc = dep_sync.sync_or_reinstall(
            root, Path(sys.executable), _emit, timeout=_PIP_TIMEOUT_SECS
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return rc == 0


def main() -> None:
    """Import the real CLI, self-healing a stale editable install once."""
    # Before anything below can spawn (the self-heal runs pip): a SIGTERM
    # ignore this process inherited must not reach its children.
    release_inherited_ignores()
    # Windows desktop: aim stdout/stderr at the shell's launch log before
    # anything below prints or raises (no-op otherwise).
    redirect_desktop_stdio()
    # A stdlib name resolving from the launch directory, PYTHONPATH or a
    # site-packages tree is refused here, before `--version` and before the
    # CLI import: the shadow is already loaded (`kiro_crew.__init__` imports
    # asyncio), so nothing later can be trusted to fail in a readable way.
    refuse_if_stdlib_shadowed()
    # Fast-path for bare `--version`: skip importing `kiro_crew.cli` (~250ms
    # of module-scope imports `--version` never uses) on the console-script
    # path. Mirrored by the `__main__` guard for `python -m`; only the bare
    # form fast-paths so `artifact show --version N` keeps its argparse
    # semantics.
    if len(sys.argv) == 2 and sys.argv[1] == "--version":
        print(version_line())
        return
    # The stdio MCP servers the gateway launches skip the full CLI import
    # (kiro_crew.mcp_entry; its module scope is stdlib-only). slim_server
    # returns None for any other argv, which then takes the CLI path below.
    # It does every import before the server reads stdin, so a missing
    # dependency heals and retries here exactly as the CLI import does.
    from kiro_crew.mcp_entry import slim_server

    server = _load_healing(lambda: slim_server(sys.argv[1:]))
    if server is not None:
        server()
        return
    if sys.argv[1:2] == ["gateway"]:
        # The gateway's import graph is ~150k objects, and the cyclic collector
        # spends ~0.2 s of it in gen-2 passes over objects that all survive.
        # Boot turns GC back on, after freezing that heap, once its socket is
        # bound (slack/gateway_runtime/service_boot.py, run()).
        gc.disable()
        # The gateway never reads a docstring and keeps every module it loads.
        from kiro_crew.docstring_drop import install

        install()
    cli_main = _load_healing(_import_cli)
    cli_main()


def _load_healing(load: Callable[[], _T]) -> _T:
    """Run *load*; on a missing dependency heal the install once and retry."""
    try:
        return load()
    except ModuleNotFoundError as exc:
        if not _self_heal(exc.name or str(exc)):
            print(
                f"kirocrew: cannot start - {exc}.\n"
                "Your installed dependencies are older than your checkout. "
                "Fix with: pip install -e <path to your Kiro Crew checkout>",
                file=sys.stderr,
            )
            raise SystemExit(1) from exc
        # Import-system finder caches are per-directory-mtime; a package
        # installed after interpreter start can stay invisible on
        # coarse-mtime filesystems without an explicit invalidation.
        importlib.invalidate_caches()
        try:
            loaded = load()
        except ModuleNotFoundError as exc2:  # heal ran but did not cover it
            print(
                f"kirocrew: still failing after reinstall - {exc2}. "
                "Check `pip install -e .` output for errors.",
                file=sys.stderr,
            )
            raise SystemExit(1) from exc2
        print("kirocrew: dependencies restored.", file=sys.stderr)
        return loaded
