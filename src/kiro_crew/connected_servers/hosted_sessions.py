"""The conversations a runner's session host holds, as the lease's own gateway sees them.

A chat on a runner pool runs its harness under the runner's session host, and its
own Kiro Crew runs beside it in the lease (:mod:`.lease_gateway`). That gateway has a
chat of its own for the conversation, so the sessions the agent opens have a
creator, inherit its folder and its approval mode, and report back to it. A turn on
that chat (a session's report, say) must run on the conversation the host holds, not
on a second agent: its runtime starts, in place of a harness, the bridge that
attaches to the host (``session_mcp_bridge`` with ``contract.ATTACH_SERVER``).

:data:`HOSTED` is written when the host hands a conversation over
(``dashboard.handlers.runner_host``) and read when a chat's runtime starts. Every
other gateway leaves it empty.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

#: The session directives this gateway applies for a hosted chat as its tool is called.
#: The rest of a chat's directives are read off its stream by the gateway that shows
#: it. A loop must fire with that one away, and a folder is the runner's, so these
#: never reach it.
RUNNER_DIRECTIVES = frozenset(
    {
        "monitor_start",
        "monitor_watch",
        "monitor_update",
        "monitor_stop",
        "autonudge_stop",
        "set_project",
    }
)

#: The key prefix of the chat a gateway keeps for a hosted conversation.
SLOT_PREFIX = "runner-"

BRIDGE_MODULE = "kiro_crew.connected_servers.session_mcp_bridge"
_KEY_FILE = "session-host.key"


@dataclass(frozen=True)
class HostedSession:
    """One conversation the session host holds, and how to attach to it."""

    session_key: str
    wire_key: str
    #: The host's address as a bridge takes it (``unix:<path>`` or ``tcp:...``).
    connect: str
    key: str
    #: The agent's own id for the conversation; ``""`` until the harness has opened it.
    #: It names the crew log this gateway keeps for the chat before a runtime attaches.
    conversation: str = ""
    #: What a Kiro chat's agent may do, from the computer the chat is on
    #: (``contract.CREW_RULES``); ``None`` when it said nothing.
    rules: Optional[dict[str, Any]] = None
    #: Whether its sandbox can be copied for a session of its own (``contract.FIELD_COPIES``).
    copies: bool = False


HOSTED: dict[str, HostedSession] = {}


def remember(hosted: HostedSession) -> None:
    HOSTED[hosted.session_key] = hosted


def hosted_session(session_key: Optional[str]) -> Optional[HostedSession]:
    return HOSTED.get(session_key) if session_key else None


def hosted_conversation(session_key: Optional[str]) -> str:
    """The conversation the host holds for *session_key*, or ``""``."""
    hosted = hosted_session(session_key)
    return hosted.conversation if hosted is not None else ""


class HostedEngine:
    """The remote engine (``acp.remote_engine``) of a hosted conversation."""

    #: Its agent runs turns this runtime did not prompt.
    joins = True

    def __init__(self, hosted: HostedSession) -> None:
        self.hosted = hosted
        self._key_file: Optional[Path] = None

    @property
    def rules(self) -> Optional[dict[str, Any]]:
        """As the host said them last: the person may change the chat's agent."""
        current = HOSTED.get(self.hosted.session_key, self.hosted)
        return current.rules

    def write_token(self, directory: Path) -> Path:
        from kiro_crew.remote_session.relay import write_token_file

        path = Path(directory) / _KEY_FILE
        if path != self._key_file:
            write_token_file(path, self.hosted.key.encode("ascii"))
            self._key_file = path
        return path

    def client_argv(self, python: str) -> list[str]:
        from kiro_crew import platform_compat
        from kiro_crew.connected_servers import session_host_contract as contract

        assert self._key_file is not None, "write_token first"
        return platform_compat.isolated_python_argv(
            "-P",
            "-m",
            BRIDGE_MODULE,
            "--connect",
            self.hosted.connect,
            "--session",
            self.hosted.wire_key,
            "--server",
            contract.ATTACH_SERVER,
            "--token-file",
            str(self._key_file),
            executable=python,
        )


async def apply_runner_directive(
    state: Any, slot: Any, session_key: str, kind: str, args: dict[str, Any]
) -> Optional[str]:
    """Apply ``kind`` to a hosted chat now; what came of it, or ``None`` when its
    stream's reader applies it as for any chat."""
    if kind not in RUNNER_DIRECTIVES or hosted_session(session_key) is None or slot is None:
        return None
    from kiro_crew.dashboard.session_directive_apply import apply_session_directive

    return await apply_session_directive(state, slot, session_key, kind, args)


def attach_hosted_engine(runtime: Any, hosted: HostedSession) -> None:
    from kiro_crew.acp.remote_engine import set_remote_engine

    set_remote_engine(runtime, HostedEngine(hosted))


__all__ = [
    "HOSTED",
    "HostedEngine",
    "HostedSession",
    "RUNNER_DIRECTIVES",
    "SLOT_PREFIX",
    "apply_runner_directive",
    "attach_hosted_engine",
    "hosted_conversation",
    "hosted_session",
    "remember",
]
