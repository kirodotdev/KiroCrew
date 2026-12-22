"""What goose on a shared process keeps per session and per process, with the fabric on.

Fabric-only: ``GooseHarness`` imports it inside its switch branches.

:class:`FabricGooseSession` holds what main's marker for a shared session lacks: the
server names a permission request is read with, and the agent spec's ``toolsSettings``
shell and write allowlists, which goose never reads and Crew's gate enforces
(``ACP_BACKENDS_CREW_ENFORCES_SPEC_TOOLS_SETTINGS``).

The gate only judges a call goose asks about, so :func:`build_shared_goose_home` gives
the process the goose home a per-chat session gets
(``harness.goose.build_session_goose_root``): on the operator's own home a
``permission.yaml`` ``always_allow`` entry runs a shell or write call unasked, and
``delegate`` starts a sub-agent whose calls name no tool.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from kiro_crew.acp.harness import goose as goose_mod
from kiro_crew.acp.session_handle_runtime_contract import AcpRuntimeError
from kiro_crew.acp.spec_tools_allowlists import (
    session_allowlist_spec,
    spec_shell_patterns,
    spec_write_globs,
)
from kiro_crew.acp.transport_errors import AcpError


class FabricGooseSession(goose_mod._GooseSession):
    """Main's marker with what one session's permission requests are judged by."""

    __slots__ = ("_agent", "_session_key", "_shell", "_work_dir", "_write")

    def __init__(self, session_key: str, *, agent: str | None, work_dir: str | Path) -> None:
        super().__init__()
        self._session_key = session_key
        self._agent = agent or "kirocrew"
        self._work_dir = str(work_dir or "")
        self._shell: tuple[str, ...] | None = None
        self._write: tuple[str, ...] | None = None

    def _placed_mcp_server_names(self) -> tuple[str, ...]:
        """The servers this session's last request placed, as ``AcpClient`` names them."""
        return tuple(sorted(self.placed or ()))

    def _harness_mcp_server_names(self) -> tuple[str, ...]:
        """Every server goose may state a tool of: the placed ones, as on its own process."""
        return self._placed_mcp_server_names()

    async def adopt_allowlist_spec(self, spec: dict[str, Any] | None) -> None:
        """Take the shell and write allowlists from *spec*, the one the array came from.

        A withheld array carries none (``None``) while goose's own shell and write tools
        still run, so the spec is read once more through the resolution the per-chat
        client falls back on (``client_mcp_array``).
        """
        if spec is None:
            spec = await asyncio.to_thread(session_allowlist_spec, self._agent, self._work_dir)
        self._shell = spec_shell_patterns(spec)
        self._write = spec_write_globs(spec, self._work_dir)

    def stamp_handle(self, handle: Any) -> None:
        """Hand *handle* the allowlists it puts on this session's permission requests."""
        handle.spec_shell_allowlist = self._shell
        handle.spec_write_allowlist = self._write
        handle.spec_write_cwd = self._work_dir


def build_shared_goose_home(env: dict[str, str], private: Path | None) -> None:
    """Point the shared process at a goose home of its own, built under *private*.

    The home every per-chat goose session gets: no ``permission.yaml``, ``summon`` and
    ``extensionmanager`` off, the operator's session store linked in, so a session either
    kind of process opened can be restored on the other. FAIL CLOSED like that launch:
    with no private directory, or where no home can be built, the process does not start.
    """
    if not goose_mod.side_home_supported():
        raise AcpRuntimeError(
            "a goose session needs a separate goose home, which Crew builds on macOS and "
            "Linux only; it is refused on Windows. Run goose under WSL, or choose another "
            "agent backend."
        )
    if private is None:
        raise AcpRuntimeError(
            "a shared goose process needs its own private directory for a separate goose "
            "home, and none was allocated; it is refused."
        )
    try:
        root = goose_mod.build_session_goose_root(dict(env), private)
    except AcpError as exc:
        raise AcpRuntimeError(str(exc)) from exc
    env[goose_mod._ENV_GOOSE_PATH_ROOT] = str(root)
