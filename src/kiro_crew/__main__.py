"""Entry point for ``python -m kiro_crew``.

``_ensure_ssl_certs()`` MUST run before ``kiro_crew.cli`` is imported (or
``kiro_crew.gateway_entry``, for a plain gateway start)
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

if __name__ == "__main__" and sys.argv[1:2] == ["gateway"]:
    # Ahead of every import below, so the gateway loads them from the boot image too. The
    # steps before it are the ones that must come before any other import; each is a
    # no-op when it runs again in its place below.
    from kiro_crew import _bootstrap

    _bootstrap.release_inherited_ignores()
    _bootstrap.reexec_in_utf8_mode()
    _bootstrap.anchor_pythonpath()
    _bootstrap.redirect_desktop_stdio()
    _bootstrap.refuse_if_stdlib_shadowed()
    _bootstrap.prepare_gateway_imports()

from kiro_crew import platform_compat, version_line  # noqa: E402
from kiro_crew._bootstrap import reexec_in_utf8_mode  # noqa: E402
from kiro_crew._llama_lib_path import drop_inherited_lib_path  # noqa: E402
from kiro_crew._ssl_compat import _ensure_ssl_certs  # noqa: E402
from kiro_crew.desktop_stdio import redirect_desktop_stdio  # noqa: E402
from kiro_crew.inherited_signal_ignores import release_inherited_ignores  # noqa: E402
from kiro_crew.pythonpath_anchor import anchor_pythonpath  # noqa: E402
from kiro_crew.stdlib_shadow import refuse_if_stdlib_shadowed  # noqa: E402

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
    # BEFORE the `--version` fast-path, not after: a refusal that names
    # `~/concurrent` beats a version string followed by a TypeError on the next
    # command.
    refuse_if_stdlib_shadowed()
    from kiro_crew._bootstrap import _import_cli, _load_healing, run_cli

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

    run_cli(_import_cli())
