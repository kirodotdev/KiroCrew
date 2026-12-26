"""The MCP servers a Bot's owner added to it, in a chat that runs the Bot elsewhere.

A dashboard chat that runs a Bot outside its own thread (from the agent picker or as a
folder's default agent) does the work itself, but it runs the shared
``kirocrew-mate-conductor``, which mounts only the platform servers. While the feature
preview :data:`PREVIEW` is on, such a chat also starts the servers the Bot's own file
adds, the ones the Bot's worker has. With the preview off nothing here changes a chat.

What a chat gets is the worker's own merge (``mate_worker.resolve_worker_spec``), cut
down to the added servers and their tool references: each server comes with every limit
set for it, and the chat's own servers, prompt and skills stay as they are.

Only a dashboard chat slot (:func:`is_own_chat_key`) that runs a Bot gets them: never the
Bot's own thread, a channel, a Slack code channel's session, an app's chat or a side
chat. Such a chat gets none, and says why (:class:`OwnServers`), unless ALL of these hold:

* the harness carries a Bot's MCP limits (``ACP_BACKENDS_MATE_WORKER_MCP_TOOL_LIMITS``);
* the gateway's own word on the chat (``execution_context.source_vouch_agrees``: its
  memory, else the sealed copy in ``_durable_vouch``) names the Bot and store the chat's
  record names. A chat can write its own record, and never that word;
* the Bot's file sets nothing this chat cannot apply: no hooks, permission rules or tool
  settings, no switched-off built-in tool or pattern, no single-tool pick of a server.

App servers (``app:server``) are left out: they follow the ``bot_chat_app_tools`` preview.

shortcut: each chat starts its own copy of each server; share them through the MCP
gateway, as a worker's are, when the processes add up.
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from typing import Any

from kiro_crew.edition_locks import preview_on
from kiro_crew.user_json import copy_json_document

logger = logging.getLogger(__name__)

#: ``dashboard.feature_previews.<this>``.
PREVIEW = "bot_chat_own_servers"

#: Why a chat starts none of the servers its Bot has (:attr:`OwnServers.why`).
WHY_HARNESS = "harness"
WHY_LIMITS = "limits"
WHY_UNCONFIRMED = "unconfirmed"
WHY_UNREADABLE = "unreadable"

#: Each reason as the end of "the MCP servers added to the Bot are not in this chat: ...".
WHY_TEXT = {
    WHY_HARNESS: "its harness cannot apply the limits set on them",
    WHY_LIMITS: "the Bot has hooks, permission rules or tool limits this chat cannot apply",
    WHY_UNCONFIRMED: (
        "Kiro Crew can't confirm that this chat runs the Bot, as in an incognito or "
        "temporary chat; a new regular chat with the Bot gets them"
    ),
    WHY_UNREADABLE: "the servers or their limits could not be read",
}


@dataclass(frozen=True)
class OwnServers:
    """The servers one chat gets from its Bot, or why it gets none.

    Both empty: the Bot adds no server, or the session is not such a chat.
    """

    servers: dict[str, Any] = field(default_factory=dict)
    #: The merge's ``tools``, ``allowedTools`` and ``excludedTools`` references to them.
    tools: tuple[str, ...] = ()
    allowed: tuple[str, ...] = ()
    excluded: tuple[str, ...] = ()
    why: str = ""


_NONE = OwnServers()

#: What each such chat's last start was built with. In memory, oldest dropped first: a
#: gateway restart starts every session anew.
_STARTED: OrderedDict[str, OwnServers] = OrderedDict()
_STARTED_CAP = 2048
_STARTED_LOCK = threading.Lock()


def is_own_chat_key(session_key: Any) -> bool:
    """Whether *session_key* is a dashboard chat slot's, ``dashboard:chat-<n>[-<ts>]``."""
    from kiro_crew.mate_worker import _is_bare_dashboard_slot

    prefix, _, slot = str(session_key or "").partition(":")
    return prefix == "dashboard" and _is_bare_dashboard_slot(slot)


def applies(session_key: Any) -> bool:
    """Whether *session_key* may get its Bot's servers at all: its key, and the preview."""
    return is_own_chat_key(session_key) and preview_on(PREVIEW)


def carries_limits(backend: Any) -> bool:
    """Whether a session on *backend* can hold a Bot's servers to their limits."""
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_MATE_WORKER_MCP_TOOL_LIMITS

    return backend in ACP_BACKENDS_MATE_WORKER_MCP_TOOL_LIMITS


def started(session_key: str) -> OwnServers:
    """What *session_key*'s last start was built with; nothing when it was not recorded."""
    with _STARTED_LOCK:
        return _STARTED.get(session_key, _NONE)


def _remember(session_key: str, found: OwnServers) -> None:
    with _STARTED_LOCK:
        _STARTED.pop(session_key, None)
        if found != _NONE:
            _STARTED[session_key] = found
            while len(_STARTED) > _STARTED_CAP:
                _STARTED.popitem(last=False)


def forget(session_key: str) -> None:
    """Drop the record: the start got no server from a Bot, or its servers were withheld."""
    _remember(session_key, _NONE)


def _added(spec: dict[str, Any], base: dict[str, Any]) -> list[str]:
    """The servers *spec* can call that *base* and the platform do not have, no app's."""
    from kiro_crew.mate_capability_catalog import callable_servers
    from kiro_crew.mate_worker import conductor_mcp_servers

    held = {*(base.get("mcpServers") or {}), *conductor_mcp_servers()}
    return [n for n in callable_servers(spec) if n not in held and ":" not in n]


def _refs(refs: Any, names: Iterable[str]) -> tuple[str, ...]:
    """The ``@server[/tool]`` entries in *refs* that name a server in *names*."""
    return tuple(
        ref
        for ref in refs or ()
        if isinstance(ref, str) and ref.startswith("@") and ref[1:].split("/", 1)[0] in names
    )


def _trimmed(refs: Any) -> list[str]:
    """``excludedTools`` *refs* as the limit checks read them, the spaces around each
    server and tool gone, so a padded entry keeps its tool off here too."""
    out = []
    for ref in refs or ():
        if isinstance(ref, str) and ref.strip().startswith("@"):
            server, _, tool = (part.strip() for part in ref.strip()[1:].partition("/"))
            out.append(f"@{server}/{tool}" if tool else f"@{server}")
    return out


def _is_code_channel(session_key: str) -> bool:
    """Whether a Slack code channel runs, or ran, this chat slot: its people drive it from
    Slack. Raises when that cannot be read. Blocking."""
    from kiro_crew.slack.code_channels.store import store

    channels = store()
    channels.load()
    return session_key.partition(":")[2] in channels.session_keys()


def resolve(base: dict[str, Any], session_key: str, *, carried: bool) -> OwnServers:
    """What a start of *session_key* on the chat spec *base* gets from its Bot now.

    *carried*: the harness holds the servers to their limits (:func:`carries_limits`).
    Never raises: what cannot be read adds nothing. Blocking.
    """
    if not applies(session_key):
        return _NONE
    from kiro_crew.agent_sdk.agent_specs import load_agent_spec
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.paths import mate_agents_dir
    from kiro_crew.execution_context import read_session_execution, source_vouch_agrees
    from kiro_crew.mate_spec_policy import SpecPolicyUncarried
    from kiro_crew.mate_worker import (
        is_conductor_execution,
        mate_file_for_member,
        resolve_worker_spec,
        uncarried_tool_limits_of,
    )
    from kiro_crew.session_capabilities import CapabilityStartupError

    try:
        config = KiroCrewConfig.load()
        record = read_session_execution(session_key)
        if record is None or record.app or not is_conductor_execution(record, config):
            return _NONE
        name = mate_file_for_member(record.member_id or "", config)
        if not name or not _added(load_agent_spec(mate_agents_dir(), name), base):
            return _NONE
        if _is_code_channel(session_key):
            return _NONE
        if not carried:
            return OwnServers(why=WHY_HARNESS)
        if not source_vouch_agrees(session_key, record, config):
            logger.warning("bot chat %s: the gateway does not vouch for its Bot", session_key)
            return OwnServers(why=WHY_UNCONFIRMED)
        merged = resolve_worker_spec(
            {**base, "prompt": ""},
            record.member_id,
            refuse_tool_limits=True,
            refuse_spec_policy=True,
            mcp_tool_limits_carried=True,
        )
        off = _trimmed(merged.get("excludedTools"))
        names = [n for n in _added(merged, base) if f"@{n}" not in off]
        servers = {n: merged["mcpServers"][n] for n in names}
        tools, excluded = _refs(merged.get("tools"), names), _refs(off, names)
        # The file picks single tools of a server, and claude mounts a server whole; or
        # the user's MCP settings switch tools off by a pattern, which no deny rule names
        # (the merge refuses one in the Bot's file only).
        if any(f"@{n}" not in tools and f"@{n}/*" not in tools for n in names) or (
            uncarried_tool_limits_of({"mcpServers": servers, "excludedTools": [*excluded]})
        ):
            return OwnServers(why=WHY_LIMITS)
        return OwnServers(servers, tools, _refs(merged.get("allowedTools"), names), excluded)
    except (CapabilityStartupError, SpecPolicyUncarried):
        return OwnServers(why=WHY_LIMITS)
    except Exception:  # noqa: BLE001 - see the docstring
        logger.warning("bot chat %s: its Bot's servers are unreadable", session_key, exc_info=True)
        return OwnServers(why=WHY_UNREADABLE)


def with_own_servers(
    spec: dict[str, Any], session_key: str, *, starts: bool = True
) -> dict[str, Any]:
    """The chat spec *spec* plus the servers *session_key* gets from its Bot. Blocking.

    For a harness that carries their limits. *starts*: the caller hands the result to the
    session, so it is recorded (:func:`started`). A pass that writes the session's settings
    only reads, and it keeps the servers the session still runs with, so their limits are
    not written away while they answer. Never narrows and never raises; *spec* itself is
    returned when nothing is added.
    """
    if not is_own_chat_key(session_key):
        return spec
    found = resolve(spec, session_key, carried=True)
    if starts:
        _remember(session_key, found)
    else:
        was = started(session_key)
        gone = {n: e for n, e in was.servers.items() if n not in found.servers}
        found = replace(
            found,
            servers={**gone, **found.servers},
            excluded=(*_refs(was.excluded, gone), *found.excluded),
        )
    if not found.servers:
        return spec
    out = {
        **spec,
        "mcpServers": {**(spec.get("mcpServers") or {}), **copy_json_document(found.servers)},
    }
    for key, refs in (
        ("tools", found.tools),
        ("allowedTools", found.allowed),
        ("excludedTools", found.excluded),
    ):
        if refs:
            out[key] = [*(spec.get(key) or []), *refs]
    return out


def own_names(session_key: str) -> frozenset[str]:
    """The servers *session_key*'s start got from its Bot.

    A pooled stub of one of these names wraps another definition, the user's own config's,
    so the composition that mounts them leaves that stub out.
    """
    return frozenset(started(session_key).servers)


def note_harness(session_key: str) -> OwnServers:
    """Record, for a chat on a harness that carries no limits, that it gets none. Blocking."""
    found = resolve({}, session_key, carried=False)
    _remember(session_key, found)
    return found


def changed(session_key: str) -> bool:
    """Whether a start now would give *session_key* other servers than it runs with. Blocking."""
    was = started(session_key)
    if not was.servers and not applies(session_key):
        return False
    from kiro_crew.agent_sdk.agent_specs import AgentSpecUnreadable, load_agent_spec
    from kiro_crew.config.paths import mate_agents_dir
    from kiro_crew.mate_worker import MATE_CONDUCTOR_AGENT

    try:
        base = load_agent_spec(mate_agents_dir(), MATE_CONDUCTOR_AGENT)
    except AgentSpecUnreadable:
        base = {}
    now = resolve(base, session_key, carried=True)
    return bool(was.servers or now.servers) and was != now
