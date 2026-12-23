"""How a DeepSeek chat's harness starts in a lease: with Kiro Crew's gate, checked first.

``dsh`` runs its tools without asking. What makes it ask is Kiro Crew's gate plugin,
composed into it with ``--patch`` and proved before a session is served
(:mod:`kiro_crew.acp.harness.deepseek`). On a person's own computer Kiro Crew does that as it
starts the harness; on a runner the harness starts in the lease, so this program does it there
(:func:`main`): it boots ``dsh`` once, reads back that the gate loaded, and only then becomes
the harness. A gate that cannot be shown to have loaded ends the start with the reason.

A lease in a container writes the gate's files itself, from the image's own Kiro Crew
(:func:`container_argv`). A lease on the runner itself is given files the runner wrote in its
own data folder (:func:`runner_argv`), which that computer's sandbox keeps the agent from
changing.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from typing import NoReturn, Optional, Sequence, cast

from kiro_crew.kirocrew_server.sandboxes.base import SandboxError

PROGRAM = "kiro_crew.kirocrew_server.sandboxes.lease_deepseek"
#: What a shell exits with for a program it did not find; the session host reads it so.
NOT_FOUND = 127
#: The variable the chat's own sign-in comes in. The check sets it to a stand-in to see that
#: ``dsh`` keeps it from the commands it runs.
_KEY = "DEEPSEEK_API_KEY"
_MAX_REASON = 240


def container_argv() -> list[str]:
    """What starts the harness inside a lease's container."""
    return ["python3", "-I", "-m", PROGRAM]


def runner_argv() -> list[str]:
    """What starts the harness on this machine, with the gate's files written. Blocking."""
    from kiro_crew.acp.transport_errors import AcpError

    dsh = shutil.which(_dsh())
    try:
        extension, patch = _gate_files(dsh or "")
    except (AcpError, OSError) as exc:
        raise SandboxError(f"Kiro Crew's gate for DeepSeek could not be written: {exc}") from exc
    return [sys.executable, "-I", "-m", PROGRAM, "--extension", extension, "--patch", patch]


def _dsh() -> str:
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_DEEPSEEK, launch_for

    return launch_for(ACP_BACKEND_DEEPSEEK).binary


def _gate_files(dsh: str) -> tuple[str, str]:
    """The sealed plugin and the patch that composes it into the release ``dsh`` is."""
    from kiro_crew.acp.harness import deepseek

    extension = deepseek._seal_deepseek_gate_extension()
    version = deepseek._dsh_installed_version(dsh) if dsh else ""
    return extension, deepseek._write_deepseek_gate_patch(extension, version)


def _prove(argv: list[str], extension: str, nonce: str) -> str:
    """Boot ``argv`` once; why its gate cannot be relied on, or ``""``."""
    from kiro_crew.acp.harness import deepseek
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_DEEPSEEK

    session = deepseek._RuntimeProbeSession(work_dir=os.getcwd(), extra_env={}, agent_env={})
    folder = tempfile.mkdtemp(prefix="kirocrew-dsh-gate-")
    try:
        issue, _remedy = deepseek._verify_deepseek_gate(
            cast(deepseek.DeepseekProcessSession, session),
            ACP_BACKEND_DEEPSEEK,
            argv,
            extension,
            os.path.join(folder, f"{nonce}.marker.json"),
            nonce,
            child_scrub_names=(_KEY,) if _KEY in os.environ else (),
        )
        return issue
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def main(args: Optional[Sequence[str]] = None) -> NoReturn:
    """Check the gate, then become the harness."""
    from kiro_crew.acp.harness import deepseek
    from kiro_crew.acp.transport_errors import AcpError
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_DEEPSEEK, launch_for
    from kiro_crew.kirocrew_server.sandboxes.runner_lease_shell import windows_launchable

    parser = argparse.ArgumentParser(prog=PROGRAM)
    parser.add_argument("--extension", default="")
    parser.add_argument("--patch", default="")
    given = parser.parse_args(args)
    launch = launch_for(ACP_BACKEND_DEEPSEEK)
    dsh = shutil.which(launch.binary)
    if dsh is None:
        print(f"{launch.binary} was not found", file=sys.stderr)
        sys.exit(NOT_FOUND)
    # HOME here is the lease's folder: what the check reads and writes stays out of it.
    before = os.environ.get("KIROCREW_HOME")
    os.environ["KIROCREW_HOME"] = str(Path(tempfile.gettempdir()) / "kirocrew-dsh")
    nonce = uuid.uuid4().hex
    try:
        extension, patch = given.extension, given.patch
        if not extension or not patch:
            extension, patch = _gate_files(dsh)
        argv = [dsh, *launch.acp_args, deepseek._DSH_PATCH_FLAG, patch]
        argv = windows_launchable(argv, os.environ.get("PATH"))
        issue = _prove(argv, extension, nonce)
    except (AcpError, OSError) as exc:
        issue = str(exc)
    if issue:
        sys.exit(f"Kiro Crew's gate did not load, so nothing was started: {issue[:_MAX_REASON]}")
    if before is None:
        del os.environ["KIROCREW_HOME"]
    else:
        os.environ["KIROCREW_HOME"] = before
    env = dict(os.environ)
    env[deepseek._ENV_DEEPSEEK_PERMISSION_MODE] = deepseek.DEEPSEEK_PERMISSION_MODE
    env[deepseek._ENV_DSH_GATE_SESSION] = nonce
    if sys.platform == "win32":
        # No process there becomes another. This one's stdin is the harness's, which ends
        # when the session host closes it.
        sys.exit(subprocess.call(argv, env=env))
    os.execve(argv[0], argv, env)


if __name__ == "__main__":
    main()


__all__ = ["container_argv", "main", "runner_argv"]
