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
    "seed_placeholder_sign_in",
]

#: The placeholder the install record names as the engine's ACP server. The
#: launcher never reads it; the record must name a file that exists.
FAKE_ACP_SERVER_NAME = "acp-server.js"
_POSIX_LAUNCHER_NAME = "node"
_WINDOWS_LAUNCHER_NAME = "node.cmd"
_INSTALL_RECORD_NAME = "install.json"
#: The access token :func:`seed_placeholder_sign_in` stores. Never sent anywhere.
_PLACEHOLDER_TOKEN = "e2e-placeholder-token"  # noqa: S105 - not a credential


def _cmd_literal(value: str) -> str:
    """*value* quoted for a ``.cmd`` line; refuses what cmd.exe cannot quote."""
    if '"' in value or "\r" in value or "\n" in value:
        raise ValueError(f"cannot quote {value!r} for a .cmd launcher")
    return '"' + value.replace("%", "%%") + '"'


def _launch_words(backend: Path) -> list[str]:
    """The words that start *backend*: through this interpreter for a ``.py``."""
    if backend.suffix == ".py":
        return [str(sys.executable), str(backend)]
    return [str(backend)]


def fake_kas_engine_root(directory: Path, backend: Path | None = None) -> Path:
    """Write a fake engine root under *directory* and return it.

    The root holds ``<pinned version>/install.json``, a launcher and the
    placeholder server. *directory* must outlive the gateway.

    *backend* is the program the launcher starts, with every argument forwarded:
    the packaged fake ACP backend when ``None``, or a caller's wrapper around it
    (a ``.py`` runs on this interpreter, anything else runs as itself), for a test
    whose turns need the backend changed.
    """
    import kiro_crew
    from kiro_crew.agent_sdk.kas_bundle import pinned_version
    from kiro_crew.testing import fake_acp_backend

    words = _launch_words(
        Path(str(fake_acp_backend.__file__)) if backend is None else Path(backend)
    )
    # The gateway hands its engine a PYTHONPATH of its own, so a wrapper that
    # imports kiro_crew finds this checkout only if the launcher puts it first.
    source = str(Path(kiro_crew.__file__).resolve().parent.parent)
    root = Path(directory)
    version_dir = root / pinned_version()
    version_dir.mkdir(parents=True, exist_ok=True)
    (version_dir / FAKE_ACP_SERVER_NAME).write_text("// fake KAS engine\n", encoding="utf-8")
    if sys.platform == "win32":
        launcher = version_dir / _WINDOWS_LAUNCHER_NAME
        launcher.write_text(
            "@echo off\r\n"
            f'set "PYTHONPATH={_cmd_literal(source)[1:-1]};%PYTHONPATH%"\r\n'
            f"{'' if len(words) > 1 else 'call '}"
            f"{' '.join(_cmd_literal(word) for word in words)} %*\r\n",
            encoding="utf-8",
            newline="",
        )
    else:
        launcher = version_dir / _POSIX_LAUNCHER_NAME
        launcher.write_text(
            "#!/bin/sh\n"
            f"PYTHONPATH={shlex.quote(source)}${{PYTHONPATH:+:$PYTHONPATH}}; export PYTHONPATH\n"
            f'exec {shlex.join(words)} "$@"\n',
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


def fake_kas_engine_env(directory: Path, backend: Path | None = None) -> dict[str, str]:
    """The environment entry that points a gateway at :func:`fake_kas_engine_root`."""
    from kiro_crew.constants import BUNDLED_KAS_DIR_ENV

    return {BUNDLED_KAS_DIR_ENV: os.fspath(fake_kas_engine_root(directory, backend))}


def seed_placeholder_sign_in(home: Path) -> None:
    """A Kiro sign-in in *home*'s own vault, written by the vault's own writer.

    A KAS turn that rewrites history, or one an app starts, is refused until Kiro
    Crew holds a sign-in (``dashboard.kiro_readiness.kas_turn_verdict``), and the
    fake engine root runs every KAS turn. The token is a placeholder that never
    leaves *home*: the fake engine asks for none, and it is valid until 2099 so no
    refresh is attempted. The store is built on *home* itself, never resolved
    from the environment, and a *home* that is the default data home is refused,
    so a real sign-in is never overwritten.
    """
    from datetime import datetime, timezone

    from kiro_crew.auth.store import KasToken, TokenStore
    from kiro_crew.config.paths import _default_home

    target = Path(home).resolve()
    if target == _default_home().resolve():
        raise ValueError(f"refusing to seed a placeholder sign-in into the default home {target}")
    store = TokenStore(target)
    # A home that already holds a sign-in (a reused pod) keeps it: the save would
    # replace that account. Only an empty vault, or this placeholder, is written.
    if not store.holds_no_identity():
        held = store.load("builder_id")
        if held is None or held.access_token != _PLACEHOLDER_TOKEN:
            raise ValueError(
                f"refusing to seed a placeholder sign-in into {target}: it already holds a "
                "sign-in; use a fresh home"
            )
    store.save(
        KasToken(
            access_token=_PLACEHOLDER_TOKEN,
            expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc),
            provider="BuilderId",
            identity="builder_id",
        )
    )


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
