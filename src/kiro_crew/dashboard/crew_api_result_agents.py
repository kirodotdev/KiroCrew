"""Which agents can hand in a ``json_schema`` result (``text.format`` on ``POST /v1/responses``).

The result is the arguments of the ``submit_result`` tool on ``kirocrew-core``
(``crew_api_structured_output``). An agent whose own spec withholds that server whole, or
is given no tools at all, is started without it on every engine, so it can never hand one
in. Its capabilities say so, and a request for one is refused before its turn runs, where
it would only be asked twice and end with nothing.

No other reason is judged here: an agent on an engine that asks the owner before the call
can still hand its result in.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Final

from kiro_crew.agent_discovery import parsed_agent_specs
from kiro_crew.agent_sdk.agent_specs import (
    AgentSpecUnreadable,
    load_agent_spec,
    spec_opts_out_of_server,
)
from kiro_crew.config.loader import KiroCrewConfig, resolve_agent_identity
from kiro_crew.config.paths import spec_dir_for
from kiro_crew.executors import discovery_executor
from kiro_crew.mate_worker import member_chat_agent
from kiro_crew.mcp_cleanup import mcp_entry_is_muted
from kiro_crew.session_directive import CORE_MCP_SERVER
from kiro_crew.template_mcp_additions import merge_at_spawn

logger = logging.getLogger(__name__)

#: The refusal's message. It names no server: the caller may be an app.
NEEDS_RESULT_TOOL: Final = "this agent cannot give its answer as json_schema"


def without_result_tool(models: Iterable[str]) -> frozenset[str]:
    """Which of *models* (a Bot's name or an agent's) can never hand a result in.

    Read from the user-level spec the model's chat runs on. A spec that cannot be read
    withholds nothing here: its turn answers for itself. Blocking (disk).
    """
    config = KiroCrewConfig.load()
    judge = _Specs()
    found: set[str] = set()
    for model in models:
        bot, agent, _model = resolve_agent_identity(config, model)
        if judge.withholds(member_chat_agent(agent) if bot else agent):
            found.add(model)
    return frozenset(found)


async def without_result_tool_off_loop(models: Iterable[str]) -> frozenset[str]:
    """:func:`without_result_tool` for a caller on the event loop."""
    return await asyncio.get_running_loop().run_in_executor(
        discovery_executor(), without_result_tool, list(models)
    )


class _Specs:
    """The specs of one answer, each folder read once however many agents are judged.

    A by-name read (``load_agent_spec``) goes through the whole folder, so it is asked
    only where the shared snapshot (``parsed_agent_specs``) leaves the name in doubt.
    """

    def __init__(self) -> None:
        self._claims: dict[Path, tuple[dict[str, list[bool]], dict[str, list[bool]]]] = {}
        self._judged: dict[str, bool] = {}

    def withholds(self, agent: str) -> bool:
        if agent not in self._judged:
            self._judged[agent] = self._judge(agent)
        return self._judged[agent]

    def _judge(self, agent: str) -> bool:
        folder = spec_dir_for(agent)
        declared, by_file = self._read(folder)
        # As load_agent_spec resolves a name: the spec that declares it, else its file.
        claims = declared.get(agent) or by_file.get(agent) or []
        if not any(claims):
            return False
        return len(claims) == 1 or _withholds(folder, agent)

    def _read(self, folder: Path) -> tuple[dict[str, list[bool]], dict[str, list[bool]]]:
        if folder not in self._claims:
            declared: dict[str, list[bool]] = {}
            by_file: dict[str, list[bool]] = {}
            for spec, path in parsed_agent_specs(
                folder, operation="crew_api_capabilities", source="dashboard"
            ):
                name = spec.get("name")
                if isinstance(name, str):
                    declared.setdefault(name, []).append(_lacks_core(name, spec))
                by_file.setdefault(path.stem, []).append(_lacks_core(path.stem, spec))
            self._claims[folder] = declared, by_file
        return self._claims[folder]


def _withholds(folder: Path, agent: str) -> bool:
    try:
        spec = load_agent_spec(folder, agent)
    except (AgentSpecUnreadable, OSError) as exc:
        logger.debug("The spec of agent %r could not be read (%s)", agent, type(exc).__name__)
        return False
    return _lacks_core(agent, spec)


def _lacks_core(agent: str, spec: dict[str, Any]) -> bool:
    """Whether every engine starts *agent* on *spec* without ``kirocrew-core``.

    The spec excludes the server whole, switches its own entry for it off, or grants no
    tools: an absent or empty ``tools`` mounts nothing
    (``acp.default_crew_servers.with_default_crew_servers``). An empty one is read with
    the servers the owner approved for the agent, as a spawn reads it: one of those is a
    tool, and the server then joins it.
    """
    tools = spec.get("tools")
    if tools == []:
        try:
            tools = merge_at_spawn(agent, spec).get("tools")
        except RecursionError:  # nested too deep to copy: as a spec that cannot be read
            return False
    if tools != "*" and not (isinstance(tools, list) and tools):
        return True
    servers = spec.get("mcpServers")
    if isinstance(servers, dict) and mcp_entry_is_muted(servers.get(CORE_MCP_SERVER)):
        return True
    return spec_opts_out_of_server(spec, CORE_MCP_SERVER)
