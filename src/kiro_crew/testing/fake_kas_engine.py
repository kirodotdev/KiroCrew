"""A stand-in for Kiro Crew's own KAS engine, for offline tests. Test-only.

Every KAS spawn runs Kiro Crew's own engine (``acp/kas_route.py``), found through
the roots ``acp.kas_bundle.installed_bundle`` reads. :func:`fake_kas_engine_root`
lays down one such root whose install record names a launcher for the packaged
fake ACP backend (:mod:`kiro_crew.testing.fake_acp_backend`) instead of a Node
runtime. A test hands the root to the gateway through the desktop app's existing
engine-root variable, :data:`kiro_crew.constants.BUNDLED_KAS_DIR_ENV`
(:func:`fake_kas_engine_env`), so no production code learns a new way to pick the
program it spawns. The root is read only when neither the installed package nor
the data home carries the pinned engine, which is the case in a fresh test home.

The spawn argv stays the engine's own (``acp.kas_transport.build_kas_bundle_argv``):
``<launcher> --experimental-wasm-modules <acp-server.js> --transport=stdio ...``.
The launcher forwards every argument, and the fake backend reads the engine's
``--transport=stdio`` as its cue to behave as KAS.
"""

from __future__ import annotations

import json
import os
import shlex
import stat
import sys
from pathlib import Path

__all__ = [
    "FAKE_ACP_SERVER_NAME",
    "fake_kas_engine_env",
    "fake_kas_engine_root",
    "main",
]

#: The placeholder the install record names as the engine's ACP server. The
#: launcher never reads it; the record must name a file that exists.
FAKE_ACP_SERVER_NAME = "acp-server.js"
_POSIX_LAUNCHER_NAME = "node"
_WINDOWS_LAUNCHER_NAME = "node.cmd"
_INSTALL_RECORD_NAME = "install.json"


def _cmd_literal(value: str) -> str:
    """*value* quoted for a ``.cmd`` line; refuses what cmd.exe cannot quote."""
    if '"' in value or "\r" in value or "\n" in value:
        raise ValueError(f"cannot quote {value!r} for a .cmd launcher")
    return '"' + value.replace("%", "%%") + '"'


def fake_kas_engine_root(directory: Path) -> Path:
    """Write a fake engine root under *directory* and return it.

    The root holds ``<pinned version>/install.json``, a launcher and the
    placeholder server. *directory* must outlive the gateway.
    """
    from kiro_crew.agent_sdk.kas_bundle import pinned_version
    from kiro_crew.testing import fake_acp_backend

    backend = Path(str(fake_acp_backend.__file__))
    root = Path(directory)
    version_dir = root / pinned_version()
    version_dir.mkdir(parents=True, exist_ok=True)
    (version_dir / FAKE_ACP_SERVER_NAME).write_text("// fake KAS engine\n", encoding="utf-8")
    if sys.platform == "win32":
        launcher = version_dir / _WINDOWS_LAUNCHER_NAME
        launcher.write_text(
            "@echo off\r\n"
            f"{_cmd_literal(str(sys.executable))} {_cmd_literal(str(backend))} %*\r\n",
            encoding="utf-8",
            newline="",
        )
    else:
        launcher = version_dir / _POSIX_LAUNCHER_NAME
        launcher.write_text(
            f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(backend))} "$@"\n',
            encoding="utf-8",
        )
        launcher.chmod(launcher.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    record = {
        "acp_server": FAKE_ACP_SERVER_NAME,
        "node_bin": launcher.name,
        "node_version": "",
    }
    (version_dir / _INSTALL_RECORD_NAME).write_text(json.dumps(record), encoding="utf-8")
    return root


def fake_kas_engine_env(directory: Path) -> dict[str, str]:
    """The environment entry that points a gateway at :func:`fake_kas_engine_root`."""
    from kiro_crew.constants import BUNDLED_KAS_DIR_ENV

    return {BUNDLED_KAS_DIR_ENV: os.fspath(fake_kas_engine_root(directory))}


def main(argv: list[str] | None = None) -> int:
    """``python -m kiro_crew.testing.fake_kas_engine DIR``: write a root, print its path.

    For a person who runs a gateway on the scripted model by hand
    (``docs/scripted-test-model.md``): the printed path is the value for
    :data:`kiro_crew.constants.BUNDLED_KAS_DIR_ENV`.
    """
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: python -m kiro_crew.testing.fake_kas_engine DIR", file=sys.stderr)
        return 2
    print(os.fspath(fake_kas_engine_root(Path(args[0]).resolve())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
