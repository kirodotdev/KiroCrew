"""How a Kiro chat's engine starts in a lease: Kiro Crew's own pinned engine, over ACP on stdio.

The engine is the one a local Kiro chat runs (:mod:`kiro_crew.acp.kas_bundle`), and
it signs in with the ``KIRO_API_KEY`` its sender shared with the server. It asks its
client for a token when it has none; :mod:`.session_host` answers that itself, so no
client's own sign-in travels to a runner.

A lease in a container runs :func:`main` with the image's own Kiro Crew
(:func:`container_argv`), so the engine is the one baked into the image. A lease on the
runner itself runs the runner's engine (:func:`engine_argv`).

Where the engine is not there, it is downloaded.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

from kiro_crew.kirocrew_server.sandboxes.base import SandboxError

_CONTAINER_START = "from kiro_crew.kirocrew_server.sandboxes.lease_kas_engine import main\nmain()\n"


def container_argv() -> list[str]:
    """What starts the engine inside a lease's container."""
    return ["python3", "-I", "-c", _CONTAINER_START]


def engine_argv() -> list[str]:
    """The engine's command on this machine, installing it when it is not here.

    Blocking: it may download the engine.
    """
    from kiro_crew.acp import kas_bundle, kas_engine_install, kas_key_preload
    from kiro_crew.acp.kas_transport import build_kas_bundle_argv
    from kiro_crew.config.loader import KiroCrewConfig

    bundle = kas_bundle.installed_bundle()
    if bundle is None:
        try:
            bundle = kas_engine_install.install_pinned_engine(
                KiroCrewConfig.load().agent.kas_bundle_url, caller="spawn"
            )
        except kas_bundle.KasBundleError as exc:
            raise SandboxError(f"Kiro's engine cannot run on this runner: {exc}") from exc
    try:
        # The engine keeps KIRO_API_KEY; the commands and servers it starts do not.
        preload = kas_key_preload.ensure_preload()
    except OSError as exc:
        raise SandboxError(f"Kiro's engine cannot start on this runner: {exc}") from exc
    node, *rest = build_kas_bundle_argv(str(bundle.node_bin), str(bundle.acp_server))
    # A company's own certificate authority is often only in the system's store.
    return kas_key_preload.with_preload([node, "--use-system-ca", *rest], preload)


def main() -> None:
    """Become the engine, in a lease's container."""
    # HOME there is the lease's folder: what this writes stays out of it.
    os.environ["KIROCREW_HOME"] = str(Path(tempfile.gettempdir()) / "kirocrew-engine")
    try:
        argv = engine_argv()
    except SandboxError as exc:
        sys.exit(str(exc))
    del os.environ["KIROCREW_HOME"]
    os.execv(argv[0], argv)


__all__ = ["container_argv", "engine_argv", "main"]
