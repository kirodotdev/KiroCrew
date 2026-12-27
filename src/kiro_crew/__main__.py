"""Entry point for ``python -m kiro_crew``.

``_ensure_ssl_certs()`` MUST run before ``from kiro_crew.cli import main``
because importing ``cli`` can still reach ``aiohttp`` transitively (e.g. via
``cli_doctor`` → ``dashboard.crash_dump_store`` / ``dashboard.origin``).
cli.py's heaviest aiohttp edges (``cli_server``, ``dashboard.state``) are
deferred to call time, which makes this ordering EASIER to hold —
but any module-scope import that reaches aiohttp, now or later, must still
execute after ``_ensure_ssl_certs()``, so the prelude stays mandatory.

``drop_inherited_lib_path()`` must run on the main thread before any thread or
child process exists because a concurrent environment snapshot can observe a
removal between enumerating and reading the key.

aiohttp caches its default SSL context at import time
(``aiohttp.connector._SSL_CONTEXT_VERIFIED``).  On AL2 / dev-desktops the
BrazilPython cafile is missing, so the cached context ends up with zero CA
certs and every HTTPS connection fails with CERTIFICATE_VERIFY_FAILED.
"""

from __future__ import annotations

import sys

from kiro_crew import platform_compat, version_line
from kiro_crew._bootstrap import reexec_in_utf8_mode
from kiro_crew._llama_lib_path import drop_inherited_lib_path
from kiro_crew._ssl_compat import _ensure_ssl_certs
from kiro_crew.desktop_stdio import redirect_desktop_stdio
from kiro_crew.inherited_signal_ignores import release_inherited_ignores
from kiro_crew.pythonpath_anchor import anchor_pythonpath
from kiro_crew.stdlib_shadow import refuse_if_stdlib_shadowed

if __name__ == "__main__":
    # Before anything below can spawn: a SIGTERM ignore this process inherited
    # must not reach its children.
    release_inherited_ignores()
    # Before the prelude below edits os.environ: under a legacy POSIX locale the
    # process restarts itself in UTF-8 mode, as the console script does.
    reexec_in_utf8_mode()
    # Before anything changes directory or spawns: a child started elsewhere must
    # find what a relative PYTHONPATH named here.
    anchor_pythonpath()

# Windows desktop: aim stdout/stderr at the shell's launch log before anything
# prints, so a traceback from the steps below still reaches it (no-op otherwise).
redirect_desktop_stdio()
# Windows: force UTF-8 stdout/stderr before any non-ASCII output (no-op on POSIX).
platform_compat.ensure_utf8_console()
_ensure_ssl_certs()
drop_inherited_lib_path()

if __name__ == "__main__":
    # BEFORE the `--version` fast-path, not after: a stdlib shadowed from the
    # launch directory has already been imported by `kiro_crew.__init__`
    # (asyncio -> concurrent.futures), so the earliest this process can say so
    # is here, and a refusal that names `~/concurrent` beats a version string
    # followed by a TypeError on the next command.
    refuse_if_stdlib_shadowed()
    from kiro_crew._bootstrap import _load_healing, run_cli

    # Fast-path for bare `--version` (`python -m kiro_crew --version`, which
    # also covers the desktop launchers): skip importing `kiro_crew.cli`
    # (~250ms). Mirrored by the `_bootstrap.main` guard for the console
    # script; only the bare form fast-paths to preserve
    # `artifact show --version N` semantics.
    if len(sys.argv) == 2 and sys.argv[1] == "--version":
        run_cli(lambda: print(version_line()))
        raise SystemExit(0)

    # Same slim start for the stdio MCP servers as the console script's
    # (``_bootstrap.main``): no full CLI import for a bare ``mcp-<name>``. The
    # same missing-dependency heal too: the gateway launches its chat servers as
    # ``python -OO -m kiro_crew``, so a stale editable install must still repair.
    from kiro_crew.mcp_entry import slim_server

    server = _load_healing(lambda: slim_server(sys.argv[1:]))
    if server is not None:
        server()
        raise SystemExit(0)

    # As in the console script: the CLI import reads KIROCREW_PORT with int().
    from kiro_crew.port_env import refuse_unusable_port

    run_cli(refuse_unusable_port)

    if sys.argv[1:2] == ["gateway"]:
        # Same as the console script (`_bootstrap.main`): import the gateway with
        # cyclic GC off, so the desktop app and every `python -m kiro_crew gateway`
        # launch skip the gen-2 passes over an import heap that all survives. Boot
        # freezes that heap and turns GC back on once its socket is bound
        # (slack/gateway_runtime/service_boot.py, run()).
        import gc

        gc.disable()
        # The gateway never reads a docstring and keeps every module it loads.
        from kiro_crew.docstring_drop import install

        install()

    from kiro_crew.cli import main  # noqa: E402

    run_cli(main)
