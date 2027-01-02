"""What lets a server's tools run without a card in a new chat, and Ask on one of them.

A server added on the MCP Servers page gets a whole-server ``@server`` grant in the
default agent's ``allowedTools``, so its tools run with no approval card and no entry in
the grant list of :mod:`kiro_crew.dashboard.always_allow_tool`. The tool lists read both
places. :func:`unasked` is the one reading of everything but that list: the page shows
it, and Ask is confirmed against it. Ask on one tool puts it on the store entry's Ask list
(``mcp_provenance.ASK_TOOLS_KEY``, beside the mount-only stamp): each rebuild then
grants the server's other tools by name and never the whole server, so those keep
running as they did. :func:`set_later` keeps the opposite list instead
(``CHOSEN_TOOLS_KEY``): the only tools that run unasked, so one added later asks.
"""

from __future__ import annotations

import re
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

#: A tool name only a ``*`` takes: no server lists it, no rule or exception is written for it.
_UNSEEN_TOOL = "~" * 24


class NoToolList(ValueError):
    """A wider grant has to be split and no check has listed the server's tools."""


class SpecBehind(NoToolList):
    """The agent spec grants fewer tools than the saved Ask list lets run: no check had
    listed them when it was written."""


class NoToolsNow(NoToolList):
    """The last check found no tools, and which ones asked before is not known."""


class NameNotKept(ValueError):
    """Tools that run unasked now have names no single grant can hold: :attr:`tools`."""

    def __init__(self, tools: list[str]) -> None:
        super().__init__(", ".join(tools))
        self.tools = tools


class NotOffered(ValueError):
    """The server is off, or not one whose later tools the page decides about."""


def _tool_part(entry: Any, alias: str) -> str:
    """The tool pattern an ``allowedTools`` *entry* grants for *alias*, or ``""``."""
    from kiro_crew.agent_sdk import mcp_grant_pattern

    # Kiro Agent reads an entry without the space around it.
    if not isinstance(entry, str) or not (entry := entry.strip()).startswith("@"):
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


def _operator_patterns() -> list[str]:
    """The ``hooks.auto_approve_tools`` patterns in force."""
    from kiro_crew.config import live
    from kiro_crew.config.loader import KiroCrewConfig

    hooks = (live.snapshot() or KiroCrewConfig.load()).hooks
    listed = hooks.get("auto_approve_tools") if isinstance(hooks, dict) else None
    return [p for p in listed if isinstance(p, str)] if isinstance(listed, list) else []


def _operator_allows(alias: str) -> _Runs:
    """What the ``hooks.auto_approve_tools`` patterns answer for *alias* at Kiro Crew's
    gate, as its operator-grants tier matches a verified call: ``confirm_tools`` and
    ``auto_deny_tools`` outrank the pattern."""
    from kiro_crew.hooks import _grant_matches, _tool_matches
    from kiro_crew.platform.governance import _confirm_tool_patterns, _operator_denies
    from kiro_crew.platform.server_pattern_reach import may_name_server_call

    patterns = _operator_patterns()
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
        if not covers(patterns, name)
        and tool_named(server, name)
        and may_skip_gate_now(f"@{alias}/{name}")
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
    from kiro_crew.mcp_provenance import (
        ASK_TOOLS_KEY,
        CHOSEN_TOOLS_KEY,
        MOUNT_ONLY_KEY,
        ask_tools,
        chosen_tools,
        tool_choice_unreadable,
    )
    from kiro_crew.mcp_tool_names_store import remembered_tool_names

    listed_tools = cached_mcp_tool_names(server) or remembered_tool_names(server)

    def _keep(patterns: list[str]) -> None:
        entry = _get_kirocrew_entry(server)
        # An entry another file supplies takes no grant from the page's store, and a card's
        # own mount-only server never had one: taking the tool's entry away is enough.
        if not entry or not mcp_entry_installs_server(entry):
            return
        if tool_choice_unreadable(entry):
            return  # the rebuild grants none of its tools
        asked = ask_tools(entry)
        chosen = chosen_tools(entry)
        if asked is None and chosen is None and entry.get(MOUNT_ONLY_KEY):
            return
        stamped = {**entry, MOUNT_ONLY_KEY: True}
        if chosen is not None:
            stamped[CHOSEN_TOOLS_KEY] = [name for name in chosen if name != tool]
        # The rebuild grants every tool that is not on the list, so a tool that asks now
        # goes on it. A spec someone narrowed to some tools, with no deny rule, was never
        # granted by the rebuild: it gets the stamp alone and keeps its entries.
        elif asked is None and listed_tools and _granted_by_rebuild(server, patterns):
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


def _page_entry(server: str) -> dict[str, Any] | None:
    """The page's own entry of *server* where the page decides about its tools: it installs
    the server, which is not Kiro Crew's, an app's or a Connection's."""
    from kiro_crew.dashboard.always_allow_tool import server_is_crew_owned
    from kiro_crew.dashboard.handlers.mcp import _get_kirocrew_entry
    from kiro_crew.mcp_cleanup import mcp_entry_installs_server

    entry = _get_kirocrew_entry(server)
    if not entry or not mcp_entry_installs_server(entry) or server_is_crew_owned(server):
        return None
    return entry


def _asks_later(entry: dict[str, Any]) -> bool:
    """Whether a tool the server of *entry* gains later asks: the stamp with no Ask list."""
    from kiro_crew.mcp_provenance import MOUNT_ONLY_KEY, ask_tools

    return entry.get(MOUNT_ONLY_KEY) is True and ask_tools(entry) is None


def _wider_grant(server: str, spec: dict[str, Any], alias: str, entry: dict[str, Any]) -> bool:
    """Whether *spec* grants *server* more than single tools, or one that is not on the list
    *entry* saved, so a later tool may run: a saved choice that no rebuild has applied yet, or
    a grant somebody wrote."""
    from kiro_crew.dashboard.always_allow_tool import tool_ref
    from kiro_crew.mcp_provenance import chosen_tools

    chosen = chosen_tools(entry)

    listed = spec.get("allowedTools")
    parts = [_tool_part(grant, alias) for grant in (listed if isinstance(listed, list) else [])]
    return any(
        part and (not tool_ref(server, part) or (chosen is not None and part not in chosen))
        for part in parts
    )


def later_tools(server: str) -> tuple[bool | None, bool]:
    """``(ask, unreadable)`` for *server* (blocking I/O).

    *ask* is whether a tool it gains later asks first, ``None`` where the page does not
    decide that: another setting allows every tool, so a later one too, or the configured
    Agent Harness takes no grant from the spec, so each call asks. And
    *unreadable* whether its saved tool lists cannot be read, in which case they approve none
    of its tools. Raises ``OSError`` as :func:`unasked` does.
    """
    from kiro_crew.agent import AGENT_FILENAME
    from kiro_crew.agent_sdk import kas_session_spec, mcp_runs_unasked
    from kiro_crew.mcp_provenance import tool_choice_unreadable
    from kiro_crew.mcp_utils import mcp_server_alias

    entry = _page_entry(server)
    if entry is None:
        return None, False
    unreadable = tool_choice_unreadable(entry)
    if not harness_reads_grants():
        return None, unreadable
    agent, files, spec = _default_agent_spec()
    if [path.name for path in files] != [AGENT_FILENAME]:
        return None, unreadable
    listed = spec.get("allowedTools")
    # ``*`` grants each server, also where a rule holds one of its tools back.
    every = isinstance(listed, list) and any(
        isinstance(grant, str) and grant.strip() == _WHOLE_SERVER for grant in listed
    )
    if every or unasked(server).locks(""):
        return None, unreadable
    alias = mcp_server_alias(server)
    # Ask first is said only where Kiro Agent itself would ask for a tool nobody has seen,
    # whatever form a grant takes. The author's own rules are named beside the switch.
    bare = {key: value for key, value in spec.items() if key != "permissions"}
    runs, _, _ = mcp_runs_unasked(kas_session_spec(agent, bare), alias, agent)
    wider = _wider_grant(server, spec, alias, entry) or runs(_UNSEEN_TOOL)
    return not unreadable and not wider and _asks_later(entry), unreadable


def _tool_glob(pattern: str, alias: str) -> str:
    """The part of an operator *pattern* that names a tool of *alias*, ``*`` where none does."""
    text = pattern.strip().lower().removeprefix("running:").strip()
    if "/" in text:
        return text.partition("/")[2]
    if text.startswith("mcp__"):
        own = f"mcp__{alias}__".lower()
        return text.removeprefix(own) if text.startswith(own) else _WHOLE_SERVER
    return _WHOLE_SERVER if text.startswith("@") else text


def _may_overlap(one: str, other: str) -> bool:
    """Whether two patterns can match the same name: what each says before its first wildcard
    and after its last one agrees. Errs toward yes."""

    def ends(pattern: str) -> tuple[str, str]:
        cuts = [i for i, ch in enumerate(pattern) if ch in "*?["]
        if not cuts:
            return pattern, pattern
        return pattern[: cuts[0]], pattern[max(cuts[-1], pattern.rfind("]")) + 1 :]

    (head, tail), (head2, tail2) = ends(one), ends(other)
    return (head.startswith(head2) or head2.startswith(head)) and (
        tail.endswith(tail2) or tail2.endswith(tail)
    )


def _later_by_hooks(alias: str) -> dict[str, list[str]]:
    """The ``hooks.auto_approve_tools`` wildcards that can approve a later tool of *alias*, each
    with the ``confirm_tools`` and ``auto_deny_tools`` patterns that hold some of its tools back."""
    from kiro_crew.hooks import _tool_matches
    from kiro_crew.platform.governance import _auto_deny_tool_patterns, _confirm_tool_patterns
    from kiro_crew.platform.server_pattern_reach import may_match_spelling, may_name_server_call

    confirm, deny = _confirm_tool_patterns(), _auto_deny_tool_patterns()
    if confirm is None or deny is None:
        return {}
    ref = f"@{alias}".lower()

    def reaches(pattern: str) -> bool:
        text = pattern.strip().lower().removeprefix("running: ")
        named, slash, _ = text.partition("/")
        if slash:
            return fnmatchcase(ref, named)
        return may_match_spelling(text, (), (f"{ref}/",))

    def asks(pattern: str) -> bool:
        heads = (f"{ref}/", f"running: {ref}/")
        return may_match_spelling(pattern.strip().lower(), (ref,), heads)

    holds = [*filter(asks, confirm), *(p for p in deny if may_name_server_call(p, alias))]

    def held(tool: str) -> bool:
        """Whether one pattern holds each name *tool* stands for: only its ``*`` takes the
        character put there for a wildcard. One with ``?`` or a class may leave some out."""
        asked = (f"@{alias}/{tool}", f"Running: @{alias}/{tool}", f"@{alias}")
        refused = (*asked, f"mcp__{alias}__{tool}", tool)
        return any(
            _tool_matches(pattern, name)
            for patterns, names in ((confirm, asked), (deny, refused))
            for pattern in patterns
            if not set("?[") & set(pattern)
            for name in names
        )

    found: dict[str, list[str]] = {}
    for pattern in _operator_patterns():
        glob = _tool_glob(pattern, alias)
        # With no server of its own, a pattern can match through the server's name.
        words = re.split(r"[*?\[\]]+", pattern.strip().lower())
        if "/" not in pattern and any(w and w in f"running: {ref}/" for w in words):
            glob = _WHOLE_SERVER
        if not set("*?[") & set(pattern) or not reaches(pattern):
            continue
        if not held(re.sub(r"\[[^\]]*\]|[*?]", "\0", glob)):
            but = [p for p in holds if _may_overlap(_tool_glob(p, alias), glob)]
            found[pattern] = list(dict.fromkeys(but))
    return found


def _later_by_rules(alias: str) -> tuple[dict[str, list[str]], list[Path]]:
    """The same for the default agent's own ``permissions``, and its files: each wildcard with
    what its rule leaves out and what a rule that asks or refuses takes from it."""
    from kiro_crew.agent_sdk import kas_session_spec, mcp_runs_unasked

    agent, files, spec = _default_agent_spec()
    block = spec.get("permissions")
    listed = block.get("rules") if isinstance(block, dict) else None
    rules = [
        {**rule, **{key: _texts(rule.get(key)) for key in ("match", "exclude")}}
        for rule in (listed if isinstance(listed, list) else [])
        if isinstance(rule, dict)
    ]
    granted = spec.get("allowedTools")
    others = [e for e in (granted if isinstance(granted, list) else []) if not _tool_part(e, alias)]
    # Exceptions can take the name tried below and not another one, or the other way round.
    rest = kas_session_spec(agent, {**spec, "allowedTools": others})
    runs, _, _ = mcp_runs_unasked(rest, alias, agent, exceptions=False)
    runs_now, _, _ = mcp_runs_unasked(rest, alias, agent)

    def later_name(pattern: str) -> str:
        """A tool of this server that only *pattern*'s ``*`` takes, or ``""``."""
        head, sep, tail = pattern.partition("/")
        if sep and head == alias:
            return tail.replace("*", _UNSEEN_TOOL)
        return _UNSEEN_TOOL if fnmatchcase(f"{alias}/{_UNSEEN_TOOL}", pattern) else ""

    def touches(other: str, pattern: str) -> bool:
        return _may_overlap(other, f"{alias}/*") and _may_overlap(other, pattern)

    held = [
        p
        for r in rules
        if r.get("effect") != "allow" and not r["exclude"]
        for p in r["match"]
        if r.get("capability") == "mcp"
    ]
    # An allow for more than MCP, or with no ``match``, does not travel.
    allows = [r for r in rules if (r.get("effect"), r.get("capability")) == ("allow", "mcp")]
    operator = _operator_allows(alias)
    found: dict[str, list[str]] = {}
    exact: dict[str, list[str]] = {}
    for pattern in dict.fromkeys(p for rule in rules for p in rule["match"] if "*" in p):
        if not (name := later_name(pattern)) or not runs(name):
            continue
        by = [r["exclude"] for r in allows if pattern in r["match"]]
        # Two rules with one pattern leave out only what both of them do.
        but = [
            p
            for p in (by[0] if by else [])
            if all(p in left_out for left_out in by)
            and not operator.tool(p.removeprefix(f"{alias}/"))
        ]
        found[pattern] = [p for p in dict.fromkeys([*but, *held]) if touches(p, pattern)]
        # A tool left out here that another rule lets run by its name is named by itself.
        for rule in allows:
            for one in rule["match"]:
                if "*" not in one and runs_now(one.removeprefix(f"{alias}/")):
                    if any(_may_overlap(one, p) and p not in rule["exclude"] for p in but):
                        exact[one] = []
    return {**found, **exact}, files


def _texts(value: Any) -> list[str]:
    """The strings of a list read from a file, none for anything else."""
    return [text for text in value if isinstance(text, str)] if isinstance(value, list) else []


def later_exceptions(server: str) -> tuple[list[str], list[str], dict[str, list[str]]]:
    """``(patterns, where, but)``: the wildcards outside this page that can approve a tool
    *server* gains later whatever :func:`set_later` saved, the files or settings that hold them,
    and for each pattern the ones that hold some of its tools back (blocking I/O). They are
    ``hooks.auto_approve_tools`` and the default agent's own ``permissions``."""
    from kiro_crew.mcp_utils import mcp_server_alias

    alias = mcp_server_alias(server)
    hooks = _later_by_hooks(alias)
    named, files = _later_by_rules(alias)
    where = [_operator_source()] if hooks else []
    found = {**hooks, **named}
    return (
        list(found),
        where + (list(map(_source, files)) if named else []),
        {pattern: but for pattern, but in found.items() if but},
    )


def _checked_tools(server: str) -> list[str] | None:
    """The tools the last check since the gateway started listed for *server* as the agent
    spec sets it up, ``None`` with no such check: one from before its command, address or a
    sent value changed can be another server's. An empty list is a server that has none."""
    from kiro_crew.mcp_discovery import list_servers
    from kiro_crew.mcp_discovery_probe_state import (
        _probe_identity,
        _probe_keys,
        probe_metadata,
    )

    checked = probe_metadata(server)
    row = next((row for row in list_servers() if row.name == server), None)
    if checked is None or row is None or _probe_identity(row) != checked.identity:
        return None
    # Another header or env value can name another tenant's tools, and a check that failed
    # keeps the list of the one before it.
    if _probe_keys(row) != checked.keys or checked.status != "ok":
        return None
    return [name for name in checked.tools if isinstance(name, str)]


def tool_named(server: str, name: str) -> bool:
    """Whether *name* is one a grant, and so a saved tool list, can hold exactly."""
    from kiro_crew.dashboard.always_allow_tool import tool_ref

    return bool(tool_ref(server, name))


def _set_up_alike(mount: Any, entry: dict[str, Any], alias: str) -> bool:
    """Whether the agent spec's *mount* is the server the page's *entry* sets up now: False
    for an edit no rebuild has applied yet. The token the rebuild fills in for a saved
    sign-in is put back to its reference first."""
    from kiro_crew.connections.access_token import unproject_entry
    from kiro_crew.mcp_page_grant import _one_launch
    from kiro_crew.mcp_provenance import ASK_TOOLS_KEY, CHOSEN_TOOLS_KEY, MOUNT_ONLY_KEY

    def launch(side: Any) -> dict[str, Any]:
        if not isinstance(side, dict):
            return {}
        records = (MOUNT_ONLY_KEY, ASK_TOOLS_KEY, CHOSEN_TOOLS_KEY)
        return {key: value for key, value in side.items() if key not in records}

    mounted = unproject_entry(alias, launch(mount))
    return _one_launch(mounted, launch(entry), alias, mount=True, managed=True)


def _only_by_spec(server: str, alias: str, tools: list[str]) -> list[str]:
    """Those of *tools* that run without a card now, and by nothing but the agent spec."""
    from kiro_crew.agent_sdk import kas_session_spec, mcp_runs_unasked
    from kiro_crew.dashboard.always_allow_tool import list_grants

    if not tools:
        return []
    agent, _, spec = _default_agent_spec()
    granted = spec.get("allowedTools")
    others = [e for e in (granted if isinstance(granted, list) else []) if not _tool_part(e, alias)]
    runs, _, _ = mcp_runs_unasked(kas_session_spec(agent, spec), alias, agent)
    rest = kas_session_spec(agent, {**spec, "allowedTools": others})
    still_runs, _, _ = mcp_runs_unasked(rest, alias, agent)
    operator = _operator_allows(alias)
    listed = {ref.lower() for ref in list_grants()}
    return [
        name
        for name in dict.fromkeys(tools)
        if runs(name)
        and not (still_runs(name) or operator.tool(name))
        and f"@{server}/{name}".lower() not in listed
    ]


def set_later(server: str, ask: bool, still: Callable[[], bool]) -> None:
    """Save whether a tool *server* gains later asks first; :func:`later_holds` follows.

    The tools known now keep running or asking as they do. With *ask* the ones that run
    unasked are saved as the only ones that may (``CHOSEN_TOOLS_KEY``); without it the others
    go on the Ask list, one that only a deny rule withholds too: the saved list does not say
    which of them a person chose. Lists that cannot be read are replaced, with no tool
    approved.
    Blocking; run under the MCP config file lock. :class:`NoToolList`, with nothing written,
    when the tools have to be told apart and :func:`_checked_tools` knows of no check: the
    list kept across restarts can be cut short. :class:`SpecBehind` where the grants to tell
    them apart by were written from such a list, and :class:`NameNotKept` when a tool that runs
    now would ask: both with nothing written. So is :class:`NoToolsNow`, for a server that
    lists none, unless the switch goes on where no check ever listed one.
    *still* as in :func:`ask_first`.
    """
    from kiro_crew.agent import AGENT_FILENAME, agents_spec_lock, kiro_agents_dir_path
    from kiro_crew.apps.bridges import _mcp_lock
    from kiro_crew.atomic_write import read_bytes_with_retry
    from kiro_crew.dashboard.always_allow_tool import AccessEnded
    from kiro_crew.dashboard.handlers.mcp import _replace_kirocrew_spec
    from kiro_crew.mcp_cleanup import mcp_entry_is_muted
    from kiro_crew.mcp_provenance import (
        ASK_TOOLS_KEY,
        CHOSEN_TOOLS_KEY,
        MOUNT_ONLY_KEY,
        ask_tools,
        chosen_tools,
        tool_choice_unreadable,
    )
    from kiro_crew.mcp_tool_names_store import SURE_TOOLS, remembered_tool_names
    from kiro_crew.mcp_utils import mcp_server_alias
    from kiro_crew.platform.operator_deny_grants import built_without_list, grant_can_name
    from kiro_crew.user_json import loads_mcp_config

    alias = mcp_server_alias(server)
    path = kiro_agents_dir_path() / AGENT_FILENAME
    with agents_spec_lock(path.parent), _mcp_lock(target=path):
        cfg = loads_mcp_config(read_bytes_with_retry(path).decode("utf-8"))
        servers = cfg.get("mcpServers")
        mount = servers.get(alias) if isinstance(servers, dict) else None
        entry = _page_entry(server)
        # A server that is off holds no grant to tell its tools apart by.
        if entry is None or mcp_entry_is_muted(entry) or mcp_entry_is_muted(mount):
            raise NotOffered(server)
        # Read under the locks, so no rebuild can change the server between the two looks.
        checked = _checked_tools(server) if _set_up_alike(mount, entry, alias) else None
        listed_tools = [name for name in checked or [] if tool_named(server, name)]
        unreadable = tool_choice_unreadable(entry)
        applied = not ask or not _wider_grant(server, cfg, alias, entry)
        if not unreadable and applied and _asks_later(entry) is ask:
            return
        runs = [] if unreadable else chosen_tools(entry)
        # Tools it had can come back, and no list says for certain which of them asked.
        if checked == [] and (not ask or runs):
            raise NoToolsNow(f"{server} lists no tools")
        if runs is None:
            held = cfg.get("allowedTools")
            parts = [
                part
                for grant in (held if isinstance(held, list) else [])
                if (part := _tool_part(grant, alias))
            ]
            asks = ask_tools(entry)
            if checked is None and (parts or asks is not None):
                raise NoToolList(f"no tool list is known for {server}")
            # Any of these says that it had tools, whose approvals an empty list would drop.
            had = asks is not None or any(part != _WHOLE_SERVER for part in parts)
            if checked == [] and (had or remembered_tool_names(server)):
                raise NoToolsNow(f"{server} lists no tools")
            # With an Ask list the spec names each other tool, so one written from the names
            # kept across a restart lacks those that were lost or cut off.
            if asks is not None and built_without_list(alias):
                lacks = set(_asks_already(server, parts, listed_tools)) - set(asks)
                if lacks and (not parts or len(listed_tools) > SURE_TOOLS):
                    raise SpecBehind(f"the agent spec has no tool list for {server}")
            # Only what the server has now: a grant for a name it lacks is a later tool's.
            # A tool on the Ask list asks, also where no rebuild has applied that yet.
            off = mount.get("disabledTools") if isinstance(mount, dict) else None
            no_matter = {*(asks or ()), *_texts(off)}
            lost = [
                n
                for n in checked or []
                if covers(parts, n) and n not in no_matter and not grant_can_name(alias, n)
            ]
            if ask and (lost := _only_by_spec(server, alias, lost)):
                raise NameNotKept(lost)
            runs = [
                n
                for n in listed_tools
                if covers(parts, n) and n not in (asks or ()) and grant_can_name(alias, n)
            ]
        if not ask and not listed_tools:
            raise NoToolList(f"no tool list is known for {server}")
        if not still():
            raise AccessEnded
        saved = {k: v for k, v in entry.items() if k not in (ASK_TOOLS_KEY, CHOSEN_TOOLS_KEY)}
        saved[MOUNT_ONLY_KEY] = True
        if ask:
            saved[CHOSEN_TOOLS_KEY] = list(dict.fromkeys(runs))
        else:
            saved[ASK_TOOLS_KEY] = [n for n in dict.fromkeys(listed_tools) if n not in runs]
        if not _replace_kirocrew_spec(server, saved):
            raise OSError(f"the tool choices of {server} could not be written")


def later_holds(server: str, ask: bool) -> bool:
    """Rebuild the agent specs, then say whether *ask* is in force (blocking, off the lock)."""
    from kiro_crew.dashboard.handlers._shared import rebuild_agent_spec

    if not rebuild_agent_spec("MCP server's later tools"):
        return False
    return later_tools(server) == (ask, False)
