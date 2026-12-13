"""The one spawn path a cutover's service-manager calls take.

Every ``systemctl``, ``systemd-run`` and ``launchctl`` call a cutover or its restart
makes runs through :func:`run_tool`:

* the tool comes from the fixed system directories, never ``PATH``. The gateway's
  ``PATH`` can lead with a directory an agent can write (a worktree venv's ``bin``,
  ``~/.local/bin``), where a planted shim would run with the gateway's environment;
* the child's ``PATH`` is pinned to those directories too
  (``platform_compat.trusted_system_path``), because ``systemd-run`` resolves the
  ``systemctl`` it hands the service manager from it;
* the spawn goes through the sandbox chokepoint (``sandboxed_spawn_argv``, the
  ``standard`` tier) with a credential-scrubbed environment and the kernel resource
  ceilings (``create_subprocess_limited``);
* a call that outlives its timeout, or whose caller is cancelled, has its process tree
  killed and reaped, so no probe outlives the request that started it.

It answers ``(returncode, stdout, stderr)`` and never raises for a run that failed:
a tool that cannot be resolved, a sandbox that cannot be prepared, a spawn error and
a timeout each come back as ``-1`` with the reason in ``stderr``.
"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
from collections.abc import Mapping

from kiro_crew import platform_compat
from kiro_crew.executors import subprocess_executor
from kiro_crew.sandbox import create_subprocess_limited, sandboxed_spawn_argv_async

logger = logging.getLogger("kiro_crew.gateway_cutover")


def _text(raw: bytes | None) -> str:
    return (raw or b"").decode("utf-8", errors="replace")


def _remove(cleanup: str | None) -> None:
    if cleanup:
        try:
            os.unlink(cleanup)
        except OSError:
            pass


async def run_tool(
    cmd: list[str],
    *,
    timeout: float = 30,
    env: Mapping[str, str] | None = None,
    keep_session_services: bool = False,
) -> tuple[int, str, str]:
    """Run *cmd* through the sandbox; answer ``(returncode, stdout, stderr)``.

    A bare tool name is resolved from the trusted system directories; an absolute one
    was chosen by the caller and runs as given. *env* is the environment to start
    from (this process's by default); its ``PATH`` is pinned all the same. An
    unknown exit status is ``-1``, never ``0``: every caller reads ``0`` as "that
    worked".

    *keep_session_services* is for the gateway's own ``systemctl --user`` and
    ``systemd-run --user`` calls on its own unit: their child keeps the user service
    manager, which the sandbox hides from every other sandboxed child. A ``git`` run
    through here does not pass it.
    """
    if not cmd:
        return -1, "", "no command to run"
    argv = list(cmd)
    loop = asyncio.get_running_loop()
    if not os.path.isabs(argv[0]):
        # A handful of stats on fixed directories, still off the gateway's loop.
        resolved = await loop.run_in_executor(
            subprocess_executor(), platform_compat.trusted_system_bin_quiet, argv[0]
        )
        if resolved is None:
            return -1, "", f"{argv[0]!r} is not in a trusted system directory"
        argv[0] = resolved
    base = dict(os.environ if env is None else env)
    trusted_path = platform_compat.trusted_system_path()
    if trusted_path is not None:
        base["PATH"] = trusted_path
    try:
        # Named only when asked, so every other call prepares exactly as before.
        if keep_session_services:
            wrapped, child_env, cleanup = await sandboxed_spawn_argv_async(
                argv,
                "standard",
                env=base,
                executor=subprocess_executor(),
                keep_session_services=True,
            )
        else:
            wrapped, child_env, cleanup = await sandboxed_spawn_argv_async(
                argv, "standard", env=base, executor=subprocess_executor()
            )
    except RuntimeError as exc:
        # No sandbox backend and unsandboxed execution not permitted: fail closed.
        return -1, "", f"sandbox unavailable: {exc}"
    try:
        try:
            proc = await create_subprocess_limited(
                *wrapped,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=child_env,
                # Its own process group, so the timeout and cancel paths reach the
                # child's descendants too.
                start_new_session=platform_compat.IS_POSIX,
                creationflags=(
                    subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
                    if platform_compat.IS_WINDOWS
                    else 0
                ),
            )
        except OSError as exc:
            return -1, "", f"spawn failed: {exc}"
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            await platform_compat.kill_and_reap(proc)
            return -1, "", f"timeout ({timeout}s)"
        except asyncio.CancelledError:
            await platform_compat.kill_and_reap(proc)
            raise
        returncode = proc.returncode if proc.returncode is not None else -1
        return returncode, _text(stdout), _text(stderr)
    finally:
        _remove(cleanup)


__all__ = ("logger", "run_tool")
