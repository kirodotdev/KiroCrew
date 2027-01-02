"""What a process the engine starts inherits, kept as one record at the engine's spawn.

A stdio MCP server the KAS engine starts is its child: it runs inside the engine's
sandbox, under the engine's resource scope and limits, with the engine's environment
(the scrubbed spawn environment the gateway built) and in a folder the engine names.
The gateway's MCP daemon starts a per-chat copy of such a server on the chat's first
call (``mcp_gateway.per_chat_copy``), and that copy must see exactly what the engine's
child sees. So the inputs are kept here, from the one place that computed them
(``acp.launch.launch``), and handed over as they are; nothing re-derives them.

The record is read only in the gateway process and travels to gatewayd only inside
the owner-checked grant frame (``mcp_gateway.http_session``). Its environment holds
values (the operator's ``agent.env``, scratch paths), so it is never logged and never
written to a file: :meth:`ChildSpawnRecord.__repr__` names the keys only.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

#: The host attribute the record is kept on (``AcpRuntime`` and ``AcpClient``).
HOST_ATTR = "_child_spawn_record"


@dataclass(frozen=True)
class ChildSpawnRecord:
    """The engine's own spawn inputs, as :func:`kiro_crew.acp.launch.launch` passed them."""

    #: Every keyword argument the engine's ``wrap_argv`` received, except the
    #: out-parameter ``forward_ssh_auth_sock_out`` and the ``_prepare`` hook.
    wrap_kwargs: Mapping[str, Any]
    #: True when the engine's scope took the lower CPU weight (no person waits on it).
    background_scope: bool
    #: Whether the engine's spawn got a cgroup scope at all.
    scoped: bool
    #: The rlimit profile the engine's process was started under.
    rlimit_profile: str
    #: The engine's complete spawn environment, after the scrub and every later step.
    env: Mapping[str, str] = field(repr=False)
    #: The engine's own working directory.
    cwd: str = ""
    #: Whether the engine's wrap put it behind Kiro Crew's own sandbox (the wrap's
    #: own record, ``sandbox.wrapped_by_crew_sandbox``).
    wrapped_by_crew: bool = False
    #: The slice the engine's scope was placed in (``--slice=``), ``""`` without one.
    scope_slice: str = ""
    #: The ``agent.env`` map this spawn applied (``env`` holds it too, merged).
    agent_env: Mapping[str, str] = field(default_factory=dict, repr=False)

    def __repr__(self) -> str:
        return (
            f"ChildSpawnRecord(mode={self.wrap_kwargs.get('mode')!r}, "
            f"scoped={self.scoped}, env_keys={sorted(self.env)!r})"
        )


def record_of(host: Any) -> ChildSpawnRecord | None:
    """The record kept on *host* at its last spawn, or ``None``."""
    record = getattr(host, HOST_ATTR, None)
    return record if isinstance(record, ChildSpawnRecord) else None
