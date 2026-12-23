"""The OS sandbox a lease's processes start in on their person's own computer.

A desktop runner (:mod:`kiro_crew.connected_servers.desktop_runner`) has no container
between a lease and the computer, and an agent there can send itself a command
through ``runner_run``. So a lease's commands, streams, agents and gateway start as a
local chat's do: through :func:`kiro_crew.sandbox.sandboxed_spawn_argv_async`, at the
person's own ``agent.sandbox`` level, an enforced harness with its credential mask.

The sandbox drops credentials such as ``AWS_SECRET_ACCESS_KEY`` from a child's
environment, since they would be the computer's own. What the chat's sign-in and
secrets bring is meant for the child: those variables pass the sandbox under names of
their own and are put back inside it.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import sys
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Sequence

from kiro_crew.kirocrew_server.sandboxes.base import SandboxError

_CARRIED = "KIROCREW_LEASE_VAR_"
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


@dataclass
class Confined:
    """How to start a lease's process: its command line, its environment, and
    the sandbox's own file to remove once the process has ended."""

    argv: list[str]
    env: dict[str, str]
    cleanup: Optional[str] = None
    _tasks: set["asyncio.Task[None]"] = field(default_factory=set, repr=False)

    def done(self) -> None:
        if self.cleanup:
            with contextlib.suppress(OSError):
                os.unlink(self.cleanup)

    def done_after(self, proc: asyncio.subprocess.Process) -> None:
        """Remove the file once ``proc`` ends."""

        async def wait() -> None:
            try:
                await proc.wait()
            finally:
                self.done()

        if self.cleanup:
            task = asyncio.ensure_future(wait())
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)


def _carry(argv: Sequence[str], own: Mapping[str, str]) -> tuple[list[str], dict[str, str]]:
    """``argv`` behind a shell that puts ``own`` back, and what to add to its environment."""
    names = [name for name in own if _NAME.fullmatch(name)]
    if not names or sys.platform == "win32":
        return list(argv), {}
    aliases = {f"{_CARRIED}{i}": own[name] for i, name in enumerate(names)}
    back = " ".join(f'{name}="${alias}"' for name, alias in zip(names, aliases))
    script = f'export {back}; unset {" ".join(aliases)}; exec "$@"'
    return ["/bin/sh", "-c", script, "lease", *argv], aliases


def _options(harness: str) -> dict[str, Any]:
    """The sandbox's options for ``harness``, or for a command when empty. Blocking."""
    from kiro_crew import sandbox
    from kiro_crew.agent_sdk import tool_gate
    from kiro_crew.agent_sdk.backends import backend_from_stored

    # Its settings folder is the lease's, so Kiro's own sandbox is never on in there.
    options: dict[str, Any] = {"is_kiro_cli": False}
    backend = backend_from_stored(harness) if harness else None
    if not isinstance(backend, str):
        return {**options, "mode": sandbox.configured_sandbox_mode()}
    hidden = tool_gate.adapter_hidden_credential_dirs(backend)
    return {
        **options,
        "mode": tool_gate.configured_harness_sandbox_mode(backend),
        "extra_hidden_dirs": hidden,
        "extra_expose_files": tool_gate.adapter_expose_files(backend, hidden),
    }


async def sandboxed_spawn_argv_in_lease(
    argv: Sequence[str],
    env: Mapping[str, str],
    *,
    own: Optional[Mapping[str, str]] = None,
    harness: str = "",
) -> Confined:
    """``argv`` in this computer's sandbox, with ``env`` and the chat's ``own`` variables.

    Raises :class:`SandboxError` where the sandbox must be used and cannot be.
    """
    from kiro_crew.sandbox import sandboxed_spawn_argv, shielded_prepare_off_loop

    inner, carried = _carry(argv, own or {})

    def prepare() -> tuple[list[str], dict[str, str], Optional[str]]:
        return sandboxed_spawn_argv(inner, env={**env, **carried}, **_options(harness))

    try:
        wrapped, scrubbed, cleanup = await shielded_prepare_off_loop(prepare)
    except RuntimeError as exc:
        raise SandboxError(f"this computer's sandbox could not be used: {exc}") from exc
    if not carried:
        scrubbed.update(own or {})
    return Confined(wrapped, scrubbed, cleanup)


__all__ = ["Confined", "sandboxed_spawn_argv_in_lease"]
