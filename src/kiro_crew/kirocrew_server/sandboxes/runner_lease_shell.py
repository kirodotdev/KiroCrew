"""Where a workspace lease's long-lived processes run on a pool runner.

A one-shot command (``lease_exec``) runs in a fresh container of the runner's
``--lease-image`` and is gone when it ends (:func:`.runner_pool_agent.run_lease_command`).
A ``workspace`` lease also runs processes that outlive one command: the agent's
harness, which its session host keeps across turns, and a stream's command.
Those share one container per lease, ``kcw-<lease>``, started at the first need
with the same confinement (only the folder mounted at ``/workspace``, beside it the
chat's secrets read-only (:mod:`.lease_secrets`), every
capability dropped, no new privileges, the runner's own uid) and removed when
the lease ends. On a runner with no lease image they run as the runner's user,
in the folder, with the scrubbed environment a lease command gets; on their person's
own computer, in its sandbox too (:mod:`.lease_confinement`).
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import os
import shutil
import sys
from pathlib import Path
from typing import Awaitable, Callable, Optional

from kiro_crew.kirocrew_server.sandboxes.base import SandboxError
from kiro_crew.kirocrew_server.sandboxes.lease_confinement import sandboxed_spawn_argv_in_lease
from kiro_crew.kirocrew_server.sandboxes.lease_mounts import engine_call, mount_source
from kiro_crew.kirocrew_server.sandboxes.lease_secrets import CONTAINER_SECRETS, LeaseSecrets
from kiro_crew.kirocrew_server.sandboxes.runner_pool_agent import (
    CONTAINER_WORKDIR,
    lease_command_env,
    lease_label,
)

CONTAINER_PREFIX = "kcw-"


class LeaseShell:
    """Start a workspace lease's processes in its container, or in its folder."""

    def __init__(
        self,
        lease_id: str,
        folder: Path,
        *,
        engine: Optional[str] = None,
        image: str = "",
        confine: bool = False,
    ) -> None:
        self.lease_id = lease_id
        self.folder = folder
        self.engine = engine if image else None
        self.image = image
        #: Whether its processes start in this computer's sandbox.
        self.confine = confine and self.engine is None
        self._ready = asyncio.Lock()
        self.secrets = LeaseSecrets(folder, seen_as=CONTAINER_SECRETS if self.engine else None)

    @property
    def container(self) -> str:
        return CONTAINER_PREFIX + self.lease_id[2:]

    @property
    def home(self) -> str:
        """The folder as the lease's processes see it."""
        return CONTAINER_WORKDIR if self.engine else str(self.folder)

    async def _engine(self, *args: str) -> tuple[int, str]:
        assert self.engine is not None
        return await engine_call(self.engine, *args)

    async def ensure(self) -> None:
        """The lease's container, started if it is not running."""
        if not self.folder.is_dir():
            raise SandboxError("the lease has no workspace on this runner")
        if self.engine is None:
            return
        async with self._ready:
            # The leases folder is two up: ``<leases>/<lease>/work``.
            source = await mount_source(
                self.engine, self.image, self.folder, self.folder.parent.parent
            )
            secrets_dir = await asyncio.to_thread(self.secrets.ensure_dir)
            secrets = await mount_source(
                self.engine, self.image, secrets_dir, self.folder.parent.parent
            )
            code, out = await self._engine(
                "inspect", "--format", "{{.State.Running}}", self.container
            )
            if code == 0 and out == "true":
                return
            if code == 0:
                await self._engine("rm", "-f", self.container)
            user = [f"--user={os.getuid()}:{os.getgid()}"] if hasattr(os, "getuid") else []
            code, out = await self._engine(
                "run",
                "-d",
                "--name",
                self.container,
                "--label",
                lease_label(self.lease_id),
                *user,
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "-e",
                f"HOME={CONTAINER_WORKDIR}",
                "-e",
                f"KIROCREW_LEASE_ID={self.lease_id}",
                "-v",
                f"{source}:{CONTAINER_WORKDIR}",
                "-v",
                f"{secrets}:{CONTAINER_SECRETS}:ro",
                "-w",
                CONTAINER_WORKDIR,
                "--entrypoint",
                "/bin/sh",
                self.image,
                "-c",
                "trap 'exit 0' TERM; while :; do sleep 3600 & wait $!; done",
            )
            if code != 0:
                raise SandboxError(f"could not start the lease's container: {out[-200:]}")

    def argv(self, argv: list[str], env: Optional[dict[str, str]] = None) -> list[str]:
        """``argv`` as it starts inside the lease, with ``env`` added to its environment."""
        if self.engine is None:
            return windows_launchable(argv, (self.env(env) or {}).get("PATH"))
        # Names only: the engine reads each value from its own environment
        # (:meth:`env`), so a credential never shows in a process listing.
        pairs: list[str] = []
        for name in env or {}:
            pairs += ["-e", name]
        return [self.engine, "exec", "-i", "-w", CONTAINER_WORKDIR, *pairs, self.container, *argv]

    def env(self, extra: Optional[dict[str, str]] = None) -> Optional[dict[str, str]]:
        """The environment to start :meth:`argv` with on this machine."""
        if self.engine is not None:
            # The engine's client needs the runner's environment; the lease's own
            # variables ride beside it and :meth:`argv` passes each by name.
            return {**os.environ, **(extra or {})} if extra else None
        env = lease_command_env(self.folder, self.lease_id)
        env.update(extra or {})
        return env

    async def start(
        self,
        argv: list[str],
        env: Optional[dict[str, str]] = None,
        *,
        line_limit: int = 1 << 16,
        harness: str = "",
    ) -> asyncio.subprocess.Process:
        """Start ``argv`` in the lease with stdio piped; ``line_limit`` is the longest
        line its output's ``readline`` returns, ``harness`` the agent it runs, if any."""
        from kiro_crew.sandbox import (
            RLIMIT_PROFILE_UNBOUNDED_SESSION_HOST,
            create_subprocess_limited,
        )

        await self.ensure()
        command, environ, box = self.argv(argv, env), self.env(env), None
        spawn: Callable[..., Awaitable[asyncio.subprocess.Process]]
        spawn = asyncio.create_subprocess_exec
        if self.confine:
            # Looked up first: in the sandbox a missing program is only an exit code.
            if shutil.which(command[0], path=(environ or {}).get("PATH")) is None:
                raise FileNotFoundError(command[0])
            box = await sandboxed_spawn_argv_in_lease(
                command, self.env() or {}, own=env, harness=harness
            )
            command, environ = box.argv, box.env
            # It runs for as long as the chat does, so no limit on its processor time.
            spawn = functools.partial(
                create_subprocess_limited, profile=RLIMIT_PROFILE_UNBOUNDED_SESSION_HOST
            )
        try:
            proc = await spawn(
                *command,
                cwd=str(self.folder) if self.engine is None else None,
                env=environ,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=line_limit,
                start_new_session=sys.platform != "win32",
            )
        except BaseException:
            if box is not None:
                box.done()
            raise
        if box is not None:
            box.done_after(proc)
        return proc

    async def stop(self, proc: asyncio.subprocess.Process, grace: float = 10.0) -> None:
        """End a process :meth:`start` started: asked first, then made to after ``grace``."""
        from kiro_crew import platform_compat

        if self.confine and sys.platform != "win32":
            # ``proc`` is the sandbox's launcher, and the program is its child: both are
            # in the group it leads, and the group is gone once neither runs.
            ends = asyncio.get_running_loop().time() + grace
            sig = platform_compat.SIGTERM
            while platform_compat.pgroup_exists(proc.pid):
                with contextlib.suppress(OSError):
                    platform_compat.kill_process_group(proc.pid, sig)
                if sig == platform_compat.SIGKILL:
                    break
                while platform_compat.pgroup_exists(proc.pid):
                    if asyncio.get_running_loop().time() > ends:
                        sig = platform_compat.SIGKILL
                        break
                    await asyncio.sleep(0.05)
            await proc.wait()
            return
        with contextlib.suppress(ProcessLookupError):
            proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), grace)
        except asyncio.TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()

    async def end(self) -> None:
        """Remove the lease's container; its processes end with it."""
        if self.engine is None:
            return
        await self._engine("rm", "-f", self.container)


def windows_launchable(argv: list[str], path: Optional[str]) -> list[str]:
    """``argv`` as Windows can start it without a shell; unchanged elsewhere.

    A process launch on Windows finds only ``.exe`` files by a bare name, and npm
    installs a harness (``claude-agent-acp``, ``codex-acp``...) as a ``.cmd``
    shim. The name is looked up on ``path`` with ``PATHEXT``, and a ``.cmd`` or
    ``.bat`` runs through ``cmd /d /c``. A name not found stays as it is, so the
    launch fails with "not found" as it would have.
    """
    if sys.platform != "win32" or not argv:
        return list(argv)
    found = shutil.which(argv[0], path=path)
    if found is None:
        return list(argv)
    if os.path.splitext(found)[1].casefold() in (".cmd", ".bat"):
        return [os.environ.get("COMSPEC") or "cmd.exe", "/d", "/c", found, *argv[1:]]
    return [found, *argv[1:]]


__all__ = ["CONTAINER_PREFIX", "LeaseShell", "windows_launchable"]
