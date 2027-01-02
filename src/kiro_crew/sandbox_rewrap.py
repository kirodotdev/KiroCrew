"""One spawn's sandbox, kept so that another command can be put behind the same one."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import os
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from kiro_crew.sandbox_delegation import wrapped_by_crew_sandbox


@dataclass(frozen=True)
class SandboxCommand:
    """What puts one spawn's sandbox around another command.

    *wrap* is that spawn's own wrap call with its options bound, so each command gets a
    wrap made when it starts: the masks name the files as they are then, not as they were
    when the spawn ran. ``None`` is a spawn Crew's sandbox does not wrap.
    """

    wrap: Callable[[list[str]], Awaitable[tuple[list[str], str | None]]] | None = None

    @classmethod
    def of(cls, host: Any, wrap: Callable[..., Any], ssh: bool) -> SandboxCommand:
        """The one of *host*'s launch: *wrap* at the tier, and with the SSH forward, it got."""
        if not host._sandbox_wrapped_by_crew:
            return cls()
        # The chat's own tier, as the wrap applied it: an app may open a chat stricter than
        # the gateway's setting (``chat_sandbox_floor``).
        tier = host._applied_sandbox_tier or host._spawn_sandbox_tier
        # The engine drops Crew's Python settings and then gives a server its own. Here both
        # are in one environment, and Crew's own server may need them to import Crew.
        return cls(
            functools.partial(wrap, mode=tier, forward_ssh_auth_sock=ssh, strip_python_env=False)
        )

    async def around(self, command: Sequence[str]) -> tuple[list[str], str | None]:
        """*command* behind the sandbox, and the file to remove when it ends.

        ``PermissionError`` when the wrap came back without Crew's sandbox.
        """
        if self.wrap is None:
            return list(command), None
        argv, file = await self.wrap(list(command))
        if not wrapped_by_crew_sandbox(argv[: len(argv) - len(command)]):
            if file is not None:
                with contextlib.suppress(OSError):
                    await asyncio.to_thread(os.unlink, file)
            raise PermissionError("the spawn's sandbox was not applied")
        return argv, file
