"""What lets a server's tools run without a card in a new chat, and Ask on one of them.

A server added on the MCP Servers page gets a whole-server ``@server`` grant in the
default agent's ``allowedTools``, so its tools run with no approval card and no entry in
the grant list of :mod:`kiro_crew.dashboard.always_allow_tool`. The tool lists read both
places. :func:`unasked` is the one reading of everything but that list: the page shows
it, and Ask is confirmed against it. Ask on one tool puts it on the store entry's Ask list
(``mcp_provenance.ASK_TOOLS_KEY``, beside the mount-only stamp): each rebuild then
grants the server's other tools by name and never the whole server, so those keep
running as they did.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, NamedTuple

#: Why a tool cannot be set to Ask here: something this page does not write allows it
#: (Kiro Crew, an app, an operator pattern, another agent's file, a rule an author wrote),
#: and it would still run or the next rebuild would write the grant back.
ASK_REFUSAL_ALLOWED_ELSEWHERE = "allowed_elsewhere"

#: Why it cannot be set to Ask yet: the grant covers tools that no check has listed.
ASK_REFUSAL_NO_TOOL_LIST = "no_tool_list"

#: The tool part that stands for a whole-server grant.
_WHOLE_SERVER = "*"


class NoToolList(ValueError):
    """A wider grant has to be split and no check has listed the server's tools."""


def _tool_part(entry: Any, alias: str) -> str:
    """The tool pattern an ``allowedTools`` *entry* grants for *alias*, or ``""``."""
    from kiro_crew.agent_sdk import mcp_grant_pattern

    if not isinstance(entry, str) or not entry.startswith("@"):
        return ""
    server, _, part = (mcp_grant_pattern(entry) or "").partition("/")
    return part if server == alias else ""


def _source(path: Path, key: str = "") -> str:
    """What :attr:`Unasked.locked_by` says for *key* of *path*: where the owner finds it."""
    from kiro_crew.dashboard.side_readonly_spec import _home_relative

    where = _home_relative(path)
    return f"{key} ({where})" if key else where


def _default_agent_spec() -> tuple[str, list[Path], dict[str, Any]]:
    """The template a new chat runs, its files and what they say (blocking
    I/O), found as a KAS session finds it: a pinned file of that name wins, and several
    files that say the same are one spec until one of them is changed.

    A name with no file of the user's own is one a chat's folder declares. Kiro Agent takes
    no grant from a folder, so that is an empty spec. Raises ``OSError`` for a spec that
    cannot be read: that is not an agent which allows nothing.
    """
    from kiro_crew.agent import AGENT_FILENAME, kiro_agents_dir_path
    from kiro_crew.agent_discovery import declared_spec_claim
    from kiro_crew.agent_sdk.agent_specs import agent_spec_absent, load_agent_spec
    from kiro_crew.config.loader import KiroCrewConfig, default_template, dispatch_kiro_agent

    name = dispatch_kiro_agent(default_template(KiroCrewConfig.load()))
    folder = kiro_agents_dir_path()
    files: list[Path] = []
    try:
        spec = load_agent_spec(folder, name, read_from=files)
        if files[0].name == AGENT_FILENAME:
            claim = declared_spec_claim(folder, name, operation="tool_grants", source="dashboard")
            if claim is not None and not claim.pinned:
                files = [*claim.claimants]
    except ValueError as exc:
        if agent_spec_absent(folder, name):
            return name, [folder / AGENT_FILENAME], {}
        raise OSError(f"the agent spec could not be read: {name}") from exc
    return name, files, spec


class _Runs(NamedTuple):
    """What one source lets a server's tools do without a card."""

    tool: Callable[[str], bool]
    every: bool
    #: Tool names the source writes out.
    names: list[str]


_NOTHING = _Runs(lambda tool: False, False, [])


def _operator_allows(alias: str) -> _Runs:
    """What the ``hooks.auto_approve_tools`` patterns answer for *alias* at Kiro Crew's
    gate, as its operator-grants tier matches a verified call: ``confirm_tools`` and
    ``auto_deny_tools`` outrank the pattern."""
    from kiro_crew.config import live
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.hooks import _grant_matches, _tool_matches
    from kiro_crew.platform.governance import _confirm_tool_patterns, _operator_denies
    from kiro_crew.platform.server_pattern_reach import may_name_server_call

    hooks = (live.snapshot() or KiroCrewConfig.load()).hooks
    listed = hooks.get("auto_approve_tools") if isinstance(hooks, dict) else None
    patterns = [p for p in listed if isinstance(p, str)] if isinstance(listed, list) else []
    confirm = _confirm_tool_patterns() if patterns else None
    if confirm is None:
        return _NOTHING

    def spelled(tool: str) -> tuple[str, str]:
        return f"@{alias}/{tool}", f"Running: @{alias}/{tool}"

    def granted(tool: str) -> bool:
        return any(_grant_matches(p, name) for p in patterns for name in spelled(tool))

    def allows(tool: str) -> bool:
        asked = (*spelled(tool), f"@{alias}")
        return (
            granted(tool)
            and not any(_tool_matches(p, name) for p in confirm for name in asked)
            and not _operator_denies(f"@{alias}/{tool}")
        )

    def covers_all(pattern: str) -> bool:
        """Whether *pattern* leaves no tool out: it takes the server's spelling with no tool
        yet, and the ``*`` at its end takes any name. A name has a character for one ``?``."""
        head = pattern.rstrip("*?")
        ones = "?" * (pattern[len(head) :].count("?") - 1)
        shorter = f"{head}{ones}*"
        return "*" in pattern[len(head) :] and any(
            _grant_matches(shorter, name) for name in spelled("")
        )

    every = (
        any(map(covers_all, patterns))
        and not any(may_name_server_call(p, alias) for p in confirm)
        and not _operator_denies(f"@{alias}")
    )
    # A tool a pattern writes out, whatever its server part is: ``@team-*/add`` names add.
    written = [p.partition("/")[2] for p in patterns]
    return _Runs(allows, every, [n for n in written if not set("*?[") & set(n) and granted(n)])


def _operator_source() -> str:
    """Where the operator's patterns are written: the local settings file where it has them."""
    from kiro_crew.config.loader import config_local_path, config_path, overlay_pins

    local = overlay_pins("hooks", "auto_approve_tools")
    return _source(config_local_path() if local else config_path(), "hooks.auto_approve_tools")


@dataclass(frozen=True)
class Unasked:
    """The tools of one server that run without a card, ``["*"]`` for every one."""

    tools: list[str]
    #: Those of them that Ask cannot change: something this page does not write allows them.
    locked: list[str]
    #: Where the owner changes what locks them, as a file or a setting in one. Empty where
    #: Kiro Crew or an app decides.
    locked_by: list[str]

    def covers(self, tool: str) -> bool:
        """Whether *tool* runs without asking."""
        return _WHOLE_SERVER in self.tools or tool in self.tools

    def locks(self, tool: str) -> bool:
        """Whether *tool* would run without asking all the same."""
        return _WHOLE_SERVER in self.locked or tool in self.locked


def unasked(server: str, *, stored: bool = False, tool: str = "") -> Unasked:
    """Which tools of *server* a new chat runs without a card (blocking I/O).

    What the chat's template allows, with the servers a session adds to its file (its
    ``allowedTools``, a server entry's own ``autoApprove``, the ``permissions`` its author
    wrote), and the operator's ``hooks.auto_approve_tools`` patterns; the per-tool grant
    list is not read. The template's word counts where the configured Agent Harness reads
    it, or always with *stored*. Tools are answered by name: the listed ones, those the
    template names and *tool*. A server a Connection bridges is left out: its gateway proxy
    asks itself. Raises ``OSError`` when the template's spec cannot be read.
    """
    from kiro_crew.agent import AGENT_FILENAME
    from kiro_crew.agent_sdk import cached_mcp_tool_names, kas_session_spec, mcp_runs_unasked
    from kiro_crew.config.loader import config_path
    from kiro_crew.connections.crew_oauth_proxy import serves_connection
    from kiro_crew.mcp_tool_names_store import remembered_tool_names
    from kiro_crew.mcp_utils import mcp_server_alias

    if serves_connection(server):
        return Unasked([], [], [])
    alias = mcp_server_alias(server)
    operator = _operator_allows(alias)
    by_spec = without_ours = without_entry = _NOTHING
    files: list[Path] = []
    if stored or harness_reads_grants():
        agent, files, spec = _default_agent_spec()

        def projected(spec: dict[str, Any]) -> _Runs:
            return _Runs(*mcp_runs_unasked(kas_session_spec(agent, spec), alias, agent))

        by_spec = without_ours = without_entry = projected(spec)
        listed = spec.get("allowedTools")
        entries = listed if isinstance(listed, list) else []
        parts = [part for entry in entries if (part := _tool_part(entry, alias))]
        # Files of one name must say the same: with the managed one changed alone, no chat of
        # this agent could start.
        managed = [path.name for path in files] == [AGENT_FILENAME]
        if managed and ask_refusal(server, parts):
            files = []
        elif managed:
            if parts:
                others = [entry for entry in entries if not _tool_part(entry, alias)]
                spec = {**spec, "allowedTools": others}
                without_ours = without_entry = projected(spec)
            declared = spec.get("mcpServers")
            servers = declared if isinstance(declared, dict) else {}
            entry = servers.get(alias)
            if isinstance(entry, dict) and entry.get("autoApprove"):
                # The rebuild copies this list here from the page's own server list, so it
                # is changed there, and what else the file allows is changed in the file.
                bare = {key: value for key, value in entry.items() if key != "autoApprove"}
                spec = {**spec, "mcpServers": {**servers, alias: bare}}
                without_entry = projected(spec)
    known = cached_mcp_tool_names(server) or remembered_tool_names(server)
    written = [*by_spec.names, *operator.names]
    names = [name for name in dict.fromkeys([*known, *written, tool]) if name]

    def those(*sources: _Runs) -> list[str]:
        if any(runs.every for runs in sources):
            return [_WHOLE_SERVER]
        return [name for name in names if any(runs.tool(name) for runs in sources)]

    in_file = those(without_entry)
    by = [_operator_source()] if those(operator) else []
    if in_file:
        by = [*by, *map(_source, files)] if files else []
    if those(without_ours) != in_file:
        by.append(_source(config_path().with_name("mcp.json"), "autoApprove"))
    return Unasked(those(operator, by_spec), those(operator, without_ours), by)


def harness_reads_grants() -> bool:
    """Whether a new chat's Agent Harness runs a tool on the spec's word (blocking I/O).

    Only Kiro Agent does. The others take no grant from the spec, so each of their calls
    reaches Kiro Crew's own gate and asks.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.config.loader import KiroCrewConfig

    return KiroCrewConfig.load().agent.acp_backend == ACP_BACKEND_KAS


def covers(patterns: Iterable[str], tool: str) -> bool:
    """Whether *patterns* let *tool* run without asking."""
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
    """Why the default agent's own grants *patterns* of *server* are not this page's to
    take, or ``""`` (blocking I/O)."""
    from kiro_crew.dashboard.always_allow_tool import server_is_crew_owned
    from kiro_crew.dashboard.handlers.mcp import _get_kirocrew_entry
    from kiro_crew.mcp_cleanup import mcp_entry_installs_server

    if not patterns:
        return ""
    if server_is_crew_owned(server) or (
        _granted_by_rebuild(server, patterns)
        and not mcp_entry_installs_server(_get_kirocrew_entry(server))
    ):
        return ASK_REFUSAL_ALLOWED_ELSEWHERE
    return ""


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
    from kiro_crew.dashboard.always_allow_tool import AccessEnded, tool_ref
    from kiro_crew.dashboard.handlers.agents import _write_installed_config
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
            raise NoToolList(f"no tool list is known for {server}")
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
        if taken:
            cfg["allowedTools"] = kept
            _write_installed_config(path, cfg)


def ask_first(server: str, tool: str, still: Callable[[], bool]) -> None:
    """Write what makes *tool* of *server* ask before it runs; :func:`now_asks` follows.

    Blocking; run under the MCP config file lock. The store entry is written first: a stop
    before the spec's own write is made good by the next rebuild, which reads the Ask list
    there. :class:`NoToolList`, with nothing written, when a wider grant has to be split and no
    check has listed the server's tools. *still*, a teammate's recheck, is asked right
    before the first write and raises ``always_allow_tool.AccessEnded``.
    """
    from kiro_crew.agent_sdk import cached_mcp_tool_names
    from kiro_crew.dashboard.handlers.mcp import (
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

    return rebuild_agent_spec("MCP tool set to Ask") and not unasked(
        server, stored=True, tool=tool
    ).covers(tool)
