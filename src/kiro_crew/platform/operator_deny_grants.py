"""Per-tool grants for an MCP server whose whole-server grant a deny rule withholds.

A ``hooks.auto_deny_tools`` pattern that can name one of a server's tools withholds
the whole ``@server`` grant (``governance._operator_denies``): a granted call never
reaches the gate, so the deny would not fire. Every other tool of that server then
lost its grant too, and asked for approval on each call. This module gives those
other tools back the grant they had, one exact ``@server/<tool>`` at a time, for the
tools the probe cache lists, or, for one of Kiro Crew's own servers the cache holds no
list for, the tools it declares. Each one is asked of the same predicate as any grant,
so a tool a deny pattern names stays without one and is refused at the gate. A tool
the list does not hold gets no grant and asks once. The probe cache is in memory, so
with no cached list the names the server's last successful probe gave before a
restart are read instead (``mcp_tool_names_store``).
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from types import MappingProxyType

#: The names that become an exact grant: the characters MCP allows in a tool name,
#: none of which kiro-cli's glob matcher reads as syntax. Anything else (``*``,
#: ``?``, ``[``, ``{``, a backslash escape, ``/``, whitespace) could make the ref
#: name a tool other than the one listed, a denied one included, so it gets none.
_EXACT_NAME = re.compile(r"[A-Za-z0-9_.-]{1,128}")

#: The same for a server's name, which may also hold a colon (``team:notes``) or an at sign
#: (``notes@latest``): every name the MCP Servers page takes, less the slash an alias drops.
_EXACT_SERVER = re.compile(r"[A-Za-z0-9_.:@-]{1,128}")

#: Servers a grant writer found withheld by a deny while the probe cache held no
#: tool list for them (a spec built at boot, before the first probe). The spec
#: rebuild reads :func:`newly_listed` before each start, so it is written again
#: once the list arrives. Process state, under :data:`_UNLISTED_LOCK`.
_UNLISTED: set[str] = set()
_UNLISTED_LOCK = threading.Lock()

#: The tool list each server's exact grants in the agent spec were written from. An
#: edited server can list other tools later, and :func:`newly_listed` then asks for the
#: rebuild that grants them. Process state, under :data:`_UNLISTED_LOCK`.
_WRITTEN_FROM: dict[str, frozenset[str]] = {}


def grant_can_name(server: str, tool: str) -> bool:
    """Whether a rebuild can grant *tool* of *server* by its own name."""
    return bool(_EXACT_SERVER.fullmatch(server) and _EXACT_NAME.fullmatch(tool))


def built_without_list(server: str) -> bool:
    """Whether the agent spec on disk names tools of *server* from what was kept across a
    restart, because no check had listed them. False where a rule withholds them all."""
    with _UNLISTED_LOCK:
        return server in _UNLISTED and server not in _WRITTEN_FROM


class _SpecBuild(threading.local):
    """The lists the rebuild on this thread read, until its spec is on disk."""

    lists: dict[str, frozenset[str]] | None = None


_BUILD = _SpecBuild()


def spec_build_started() -> None:
    """The rebuild on this thread starts to grant tools: keep the lists it reads."""
    _BUILD.lists = {}


def spec_written() -> None:
    """That rebuild's spec is on disk: compare later lists with the ones it read.

    Called under the agent-spec lock, so the last record is the last write's. A rebuild
    that writes nothing leaves the record as it was, and :func:`newly_listed` keeps asking.
    """
    lists, _BUILD.lists = _BUILD.lists, None
    if lists is None:
        return
    with _UNLISTED_LOCK:
        _WRITTEN_FROM.clear()
        _WRITTEN_FROM.update(lists)


def sibling_tool_grants(
    ref: str,
    permits: Callable[[str], bool],
    *,
    remembered: bool = False,
    saved: Iterable[str] = (),
) -> list[str]:
    """The exact ``@server/<tool>`` grants that stand in for a withheld ``@server``.

    Empty unless *ref* is a plain ``@server`` that only the operator's own
    ``hooks.auto_deny_tools`` withholds: the security policy and the profiles
    permit it and ``hooks.confirm_tools`` does not name it. Each returned ref is a
    tool the probe cache lists for that server (for one of Kiro Crew's own servers
    with no cached list, a tool it declares; with *remembered*, failing both, a
    tool its last successful probe before a restart listed) and that *permits*
    (the writer's own predicate) grants, so the result is never wider than the
    ``@server`` grant it replaces.
    """
    # Deferred: governance imports the writers' modules that import this one.
    from kiro_crew.platform.governance import (
        withheld_by_auto_deny_tools,
        withheld_by_confirm_tools,
    )

    if not isinstance(ref, str) or not ref.startswith("@"):
        return []
    server = ref[1:]
    if not _EXACT_NAME.fullmatch(server):
        return []
    if not withheld_by_auto_deny_tools(ref) or withheld_by_confirm_tools(ref):
        return []
    return exact_tool_grants(server, permits, remembered=remembered, saved=saved)


def exact_tool_grants(
    server: str,
    permits: Callable[[str], bool],
    *,
    remembered: bool = False,
    saved: Iterable[str] = (),
) -> list[str]:
    """``@server/<tool>`` for each known tool of *server* that *permits* grants.

    For a server whose whole grant something withholds: a deny rule
    (:func:`sibling_tool_grants`) or a tool the person set to Ask
    (``mcp_provenance.ASK_TOOLS_KEY``), or a list of the only tools that run unasked
    (``CHOSEN_TOOLS_KEY``), which *permits* applies. *saved* is that list: while no check has
    listed the server's tools, its names count as known, whatever was kept across a restart.
    """
    if not _EXACT_SERVER.fullmatch(server):
        return []
    # Deferred: the probe cache loads MCP discovery, which a plain grant never needs.
    from kiro_crew.agent_sdk import cached_mcp_tool_names

    listed = cached_mcp_tool_names(server)
    if listed and remembered and _BUILD.lists is not None:
        # Only the writer of the agent spec passes *remembered*.
        _BUILD.lists[server] = frozenset(listed)
    if not listed:
        # Kiro Crew's own server: the tools it declares, read in-process. The deny
        # judgment above already imported its module (``server_pattern_reach``).
        from kiro_crew.mcp_discovery_managed import _managed_tools_in_process

        listed = _managed_tools_in_process(server)
    if not listed:
        with _UNLISTED_LOCK:
            _UNLISTED.add(server)
        if not remembered:
            return []
        # The list the server's last successful probe gave before a restart emptied
        # the cache; the rebuild that :func:`newly_listed` triggers replaces it.
        from kiro_crew.mcp_tool_names_store import remembered_tool_names

        listed = [*remembered_tool_names(server), *sorted(saved)]
        if not listed:
            return []
    grants: list[str] = []
    for name in listed:
        if not isinstance(name, str) or not _EXACT_NAME.fullmatch(name):
            continue
        exact = f"@{server}/{name}"
        if exact not in grants and permits(exact):
            grants.append(exact)
    return grants


def newly_listed() -> bool:
    """Whether a server whose exact grants the spec holds, or lacks, has a new tool list.

    True when a server :func:`exact_tool_grants` found unlisted now has a list. Each such
    server is answered once: it leaves the set here, and a rebuild that still finds no
    list puts it back. True as well while a server lists other tools than the spec on
    disk was written from (:func:`spec_written`).
    """
    with _UNLISTED_LOCK:
        if not _UNLISTED and not _WRITTEN_FROM:
            return False
        pending = set(_UNLISTED)
        written = dict(_WRITTEN_FROM)
    # Deferred for the same reason as in :func:`sibling_tool_grants`.
    from kiro_crew.agent_sdk import cached_mcp_tool_names

    ready = {server for server in pending if cached_mcp_tool_names(server)}
    # An empty list is a server that did not answer, not one that lost its tools.
    changed = any(
        (now := cached_mcp_tool_names(server)) and frozenset(now) != names
        for server, names in written.items()
    )
    with _UNLISTED_LOCK:
        _UNLISTED.difference_update(ready)
    return bool(ready) or changed


def stand_in_note(stand_ins: list[str]) -> str:
    """The audit text a withhold record carries for the exact grants put back, or ``""``.

    A withhold record says the server's calls go through the gate; with stand-ins
    some of its tools do not, and the record names them so the trail matches the
    grants written.
    """
    if not stand_ins:
        return ""
    return "; exact grants kept for its tools no auto_deny_tools rule names: " + ", ".join(
        stand_ins
    )


def add_sibling_grants(
    config: dict,
    refs: list[str],
    permits: Callable[[str], bool],
    *,
    split: Sequence[str] = (),
    asked: Mapping[str, set[str]] = MappingProxyType({}),
    chosen: Mapping[str, set[str]] = MappingProxyType({}),
) -> list[str]:
    """Append :func:`sibling_tool_grants` of each of *refs*, and
    :func:`exact_tool_grants` of each server of *split*, to *config*'s
    ``allowedTools``; the refs the deny stand-ins added, each once. *asked* names the
    tools of a server that a person set to Ask, which get none, and *chosen* the only
    tools of a server that may get one.

    The user-server sync is the one caller, and the user's own ``mcp.json`` servers
    are the ones whose remembered tool names it reads after a restart."""
    allowed = config.setdefault("allowedTools", [])
    added: list[str] = []

    def _grants(ref: str) -> bool:
        server, _, tool = ref[1:].partition("/")
        if tool in asked.get(server, ()) or tool not in chosen.get(server, (tool,)):
            return False
        return permits(ref)

    for ref in dict.fromkeys(refs):
        kept = chosen.get(ref[1:], ())
        for exact in sibling_tool_grants(ref, _grants, remembered=True, saved=kept):
            if exact not in allowed:
                allowed.append(exact)
                added.append(exact)
    for server in dict.fromkeys(split):
        kept = chosen.get(server, ())
        for exact in exact_tool_grants(server, _grants, remembered=True, saved=kept):
            if exact not in allowed:
                allowed.append(exact)
    return added
