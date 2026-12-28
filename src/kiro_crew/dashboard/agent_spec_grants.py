"""What the default agent's spec lets run without a card, and Ask on one of its tools.

A server added on the MCP Servers page gets a whole-server ``@server`` grant in the
default agent's ``allowedTools``, so its tools run with no approval card and no entry in
the grant list of :mod:`kiro_crew.dashboard.always_allow_tool`. The tool lists read both
places. Ask on one tool puts it on the store entry's Ask list
(``mcp_provenance.ASK_TOOLS_KEY``, beside the mount-only stamp): each rebuild then
grants the server's other tools by name and never the whole server, so those keep
running as they did.
"""

from __future__ import annotations

from collections.abc import Callable
from fnmatch import fnmatchcase
from typing import Any

#: Why a tool cannot be set to Ask here: something this page does not write allows it
#: (Kiro Crew, an app, another config file or the server's own ``autoApprove``), and it
#: would still run or the next rebuild would write the grant back.
ASK_REFUSAL_ALLOWED_ELSEWHERE = "allowed_elsewhere"

#: The tool part that stands for a whole-server grant.
_WHOLE_SERVER = "*"


def _tool_part(entry: Any, alias: str) -> str:
    """The tool pattern an ``allowedTools`` *entry* grants for *alias*, or ``""``."""
    from kiro_crew.agent_sdk import mcp_grant_pattern

    if not isinstance(entry, str) or not entry.startswith("@"):
        return ""
    server, _, part = (mcp_grant_pattern(entry) or "").partition("/")
    return part if server == alias else ""


def _spec() -> dict[str, Any]:
    """The default agent's installed spec (blocking I/O).

    Raises ``OSError`` for one that is there and cannot be read: that is not an agent
    which allows nothing.
    """
    from kiro_crew.agent import AGENT_FILENAME, kiro_agents_dir_path
    from kiro_crew.agent_discovery import _read_agent_spec

    path = kiro_agents_dir_path() / AGENT_FILENAME
    spec = _read_agent_spec(path, operation="tool_grants", source="dashboard")
    if spec is None and path.exists():
        raise OSError(f"the agent spec could not be read: {path}")
    return spec or {}


def allowed_tools(server: str) -> list[str]:
    """The tool patterns of *server* the default agent runs without asking (blocking I/O).

    ``["*"]`` is the whole-server grant. The tools the server entry's own ``autoApprove``
    names are among them. An entry the governance ceiling withholds now is left out, and
    so is a server a Connection bridges, whose gateway proxy asks itself. Raises
    ``OSError`` when the spec cannot be read.
    """
    from kiro_crew.agent_sdk import server_auto_approve_refs
    from kiro_crew.connections.crew_oauth_proxy import serves_connection
    from kiro_crew.mcp_utils import mcp_server_alias
    from kiro_crew.platform.governance import may_skip_gate_now

    if serves_connection(server):
        return []
    spec = _spec()
    listed = spec.get("allowedTools")
    alias = mcp_server_alias(server)
    parts = [
        part
        for entry in (
            *(listed if isinstance(listed, list) else ()),
            *server_auto_approve_refs(spec),
        )
        if (part := _tool_part(entry, alias)) and may_skip_gate_now(entry)
    ]
    return [_WHOLE_SERVER] if _WHOLE_SERVER in parts else list(dict.fromkeys(parts))


def harness_reads_grants() -> bool:
    """Whether a new chat's Agent Harness runs a tool on the spec's word (blocking I/O).

    Only Kiro Agent does. The others take no grant from the spec, so each of their calls
    reaches Kiro Crew's own gate and asks.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.config.loader import KiroCrewConfig

    return KiroCrewConfig.load().agent.acp_backend == ACP_BACKEND_KAS


def covers(patterns: list[str], tool: str) -> bool:
    """Whether *patterns* (:func:`allowed_tools`) let *tool* run without asking."""
    return any(fnmatchcase(tool, pattern) for pattern in patterns)


def _granted_by_rebuild(server: str, patterns: list[str]) -> bool:
    """Whether a rebuild writes *patterns* itself: the whole server, or its other tools
    by name beside a deny rule on one of them."""
    from kiro_crew.mcp_utils import mcp_server_alias
    from kiro_crew.platform.governance import withheld_by_auto_deny_tools

    return _WHOLE_SERVER in patterns or withheld_by_auto_deny_tools(f"@{mcp_server_alias(server)}")


def _asks_already(server: str, patterns: list[str], listed_tools: list[str]) -> list[str]:
    """The tools of *listed_tools* that ask though nothing but *patterns* makes them. A
    tool a deny rule withholds is left out: it is the rule's, and goes back with it."""
    from kiro_crew.mcp_utils import mcp_server_alias
    from kiro_crew.platform.governance import may_skip_gate_now

    alias = mcp_server_alias(server)
    return [
        name
        for name in listed_tools
        if not covers(patterns, name) and may_skip_gate_now(f"@{alias}/{name}")
    ]


def ask_refusal(server: str, patterns: list[str]) -> str:
    """Why no tool of *server* can be set to Ask, or ``""`` (blocking I/O)."""
    from kiro_crew.dashboard.always_allow_tool import server_is_crew_owned
    from kiro_crew.dashboard.handlers.mcp_config_entries import _get_kirocrew_entry
    from kiro_crew.mcp_cleanup import mcp_entry_installs_server

    if not patterns:
        return ""
    if server_is_crew_owned(server) or (
        _granted_by_rebuild(server, patterns)
        and not mcp_entry_installs_server(_get_kirocrew_entry(server))
    ):
        return ASK_REFUSAL_ALLOWED_ELSEWHERE
    return ""


def auto_approved(server: str, tool: str) -> bool:
    """Whether *server*'s own ``autoApprove`` lets *tool* run, whatever Ask writes."""
    from kiro_crew.agent_sdk import server_auto_approve_refs
    from kiro_crew.mcp_utils import mcp_server_alias

    return f"@{mcp_server_alias(server)}/{tool}" in server_auto_approve_refs(_spec())


def _ask_in_spec(
    server: str,
    tool: str,
    listed_tools: list[str],
    still: Callable[[], bool],
    keep: Callable[[list[str]], None],
) -> None:
    """Replace each entry that covers *tool* with one per other tool it covered.

    *keep* saves the choice, given the patterns that granted the server's tools; it runs
    under the locks once nothing can refuse, before the spec is written.
    """
    from kiro_crew.agent import AGENT_FILENAME, agents_spec_lock, kiro_agents_dir_path
    from kiro_crew.apps.bridges import _mcp_lock
    from kiro_crew.atomic_write import read_bytes_with_retry
    from kiro_crew.dashboard.agent_admin.agent_config import _write_installed_config
    from kiro_crew.dashboard.always_allow_tool import AccessEnded, tool_ref
    from kiro_crew.mcp_utils import mcp_server_alias
    from kiro_crew.user_json import loads_mcp_config

    alias = mcp_server_alias(server)
    path = kiro_agents_dir_path() / AGENT_FILENAME
    with agents_spec_lock(path.parent), _mcp_lock(target=path):
        cfg = loads_mcp_config(read_bytes_with_retry(path).decode("utf-8"))
        listed = cfg.get("allowedTools")
        kept: list[Any] = []
        taken: list[str] = []
        for entry in listed if isinstance(listed, list) else []:
            part = _tool_part(entry, alias)
            if part and fnmatchcase(tool, part):
                taken.append(part)
            else:
                kept.append(entry)
        if any(part != tool for part in taken) and not listed_tools:
            raise ValueError(f"no tool list is known for {server}")
        still_allowed = [part for entry in kept if (part := _tool_part(entry, alias))]
        kept += [
            f"@{alias}/{name}"
            for name in dict.fromkeys(listed_tools)
            if name != tool
            and tool_ref(server, name)
            and covers(taken, name)
            and not covers(still_allowed, name)
        ]
        if not still():
            raise AccessEnded
        keep([*taken, *still_allowed])
        cfg["allowedTools"] = kept
        _write_installed_config(path, cfg)


def ask_first(server: str, tool: str, still: Callable[[], bool]) -> None:
    """Write what makes *tool* of *server* ask before it runs; :func:`now_asks` follows.

    Blocking; run under the MCP config file lock. The store entry is written first: a stop
    before the spec's own write is made good by the next rebuild, which reads the Ask list
    there. ``ValueError``, with nothing written, when a wider grant has to be split and no
    check has listed the server's tools. *still*, a teammate's recheck, is asked right
    before the first write and raises ``always_allow_tool.AccessEnded``.
    """
    from kiro_crew.agent_sdk import cached_mcp_tool_names
    from kiro_crew.dashboard.handlers.mcp_config_entries import (
        _get_kirocrew_entry,
        _replace_kirocrew_spec,
    )
    from kiro_crew.mcp_cleanup import mcp_entry_installs_server
    from kiro_crew.mcp_provenance import ASK_TOOLS_KEY, MOUNT_ONLY_KEY, ask_tools
    from kiro_crew.mcp_tool_names_store import remembered_tool_names

    listed_tools = cached_mcp_tool_names(server) or remembered_tool_names(server)

    def _keep(patterns: list[str]) -> None:
        entry = _get_kirocrew_entry(server)
        # An entry another file supplies takes no grant from the page's store, and a card's
        # own mount-only server never had one: taking the tool's entry away is enough.
        if not entry or not mcp_entry_installs_server(entry):
            return
        asked = ask_tools(entry)
        if asked is None and entry.get(MOUNT_ONLY_KEY):
            return
        stamped = {**entry, MOUNT_ONLY_KEY: True}
        # The rebuild grants every tool that is not on the list, so a tool that asks now
        # goes on it. A spec someone narrowed to some tools, with no deny rule, was never
        # granted by the rebuild: it gets the stamp alone and keeps its entries.
        if asked is None and listed_tools and _granted_by_rebuild(server, patterns):
            asked = _asks_already(server, patterns, listed_tools)
        if asked is not None:
            stamped[ASK_TOOLS_KEY] = list(dict.fromkeys([*asked, tool]))
        if not _replace_kirocrew_spec(server, stamped):
            raise OSError(f"the Ask list of {server} could not be written")

    _ask_in_spec(server, tool, listed_tools, still, _keep)


def now_asks(server: str, tool: str) -> bool:
    """Rebuild the agent specs, then say whether *tool* asks (blocking, off the lock)."""
    from kiro_crew.dashboard.handlers._shared import rebuild_agent_spec

    return rebuild_agent_spec("MCP tool set to Ask") and not covers(allowed_tools(server), tool)
