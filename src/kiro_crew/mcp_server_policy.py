"""Which MCP servers governance lets a person add, install and run (``mcp_servers``).

The ``mcp`` scope judges a tool call by the server's name, which the person who adds
the server chooses. This module asks the ``mcp_servers`` scope about what the server
is instead (``platform.mcp_identity``: its address, its package or
its command), at every point where one is added or started:

* add, update and install refuse with 403 (:func:`policy_refusal_response`);
* a session start leaves a refused server out: the default agent's spec carries it
  switched off (``agent_materialization.mcp_sources``), and every path that reads the
  shared switches (``mcp_cleanup.mcp_scope_muted_aliases``) or builds a session array
  (``acp.session_mcp``) drops it;
* a probe does not start it;
* a tool call is refused at the PreToolUse gate (:func:`tool_call_refusal`), which
  covers a policy that changed after the session started, for a server the session holds
  no auto-approve grant for. It judges the server the session was started with
  (:func:`note_session_servers`), and an app's own call the process that serves it
  (:func:`shared_server`), never a later edit of the entry. Only kiro-cli takes an edited
  file by itself, so for it the file says what runs.

Kiro Crew's own servers and those of an installed app are never refused here: the
first are the host's own processes and ``apps`` and ``app_versions`` answer for the
second. A policy that does not name the scope changes nothing, in every edition.

Reads files (the profile store, an entry's program on the search path), so an async
caller runs it off the event loop.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import os
import shlex
import shutil
import threading
import time
import weakref
from typing import TYPE_CHECKING, Any, Iterable, Mapping, Sequence

from kiro_crew import platform_compat
from kiro_crew.build_reuse import one_build
from kiro_crew.mcp_provenance import SOURCE_KEY
from kiro_crew.platform.mcp_identity import (
    COMMAND_PREFIX,
    is_package_runner,
    mcp_server_identities,
    program_name,
)

if TYPE_CHECKING:
    from aiohttp import web

    from kiro_crew.mcp_discovery_server_info import McpServerInfo
    from kiro_crew.platform.governance_parts.archetypes import Decision

logger = logging.getLogger(__name__)

MCP_SERVERS_SCOPE = "mcp_servers"

#: The wire code of a refused add, update or install.
BLOCKED_BY_POLICY = "blocked_by_policy"


def program_path(entry: Mapping[str, Any]) -> str:
    """The program *entry* runs, as its launcher finds it: ``${HOME}`` and the like filled
    in, then a bare name looked up on the search path its server gets.

    The name as written when nothing by that name is there. Blocking.
    """
    from kiro_crew.env import expand_spec_args, mcp_search_path, spec_path_key

    command = str(entry.get("command") or "").strip()
    if not command:
        return ""
    command = expand_spec_args([command])[0]
    if _has_folder(command):
        return command
    env = entry.get("env")
    key = spec_path_key(env) if isinstance(env, Mapping) else None
    declared = env[key] if isinstance(env, Mapping) and key is not None else ""
    path = expand_spec_args([declared])[0] if isinstance(declared, str) else ""
    return shutil.which(command, path=mcp_search_path(path)) or command


def _has_folder(program: str) -> bool:
    return bool({"/", "\\"} & set(program))


def _is_host_runner(program: str) -> bool:
    """Whether *program* is the very file this computer starts for that runner's name.

    The name alone proves nothing, and neither does the folder: another ``npx`` may lie in
    a folder the search path also holds. A bare name is one nothing answers to
    (:func:`program_path`). It starts nothing, so it keeps the reading it will have once
    the runner is installed.
    """
    from kiro_crew.env import mcp_search_path

    if not _has_folder(program):
        return True
    own = shutil.which(program_name(program), path=mcp_search_path(""))
    if own is None or not os.path.isabs(program):
        return False
    try:
        # Windows starts ``npx.cmd`` for a path that ends in ``npx``.
        return os.path.samefile(shutil.which(program) or program, own)
    except (OSError, ValueError):  # ``ValueError``: a path no file can have
        return False


def server_items(entry: Mapping[str, Any]) -> tuple[str, ...]:
    """The governed items for *entry*, with a bare program name found on the search path.

    A rebuilt agent spec holds the full path of a program a person named bare, so both
    spellings are judged as the full path. A package identity is given only to the
    computer's own runner (:func:`_is_host_runner`). A command saved in a removed
    runtime directory of the desktop app is judged as the file that starts in its
    place (``platform_compat.current_bundle_command``). Blocking.
    """
    program = platform_compat.current_bundle_command(program_path(entry))
    if not program:
        return mcp_server_identities(entry)
    return mcp_server_identities(
        {**entry, "command": program},
        trusted_runner=is_package_runner(program) and _is_host_runner(program),
    )


#: The item of an entry nothing here can read. No rule is asked about it: while a policy
#: or a profile names the scope it is refused, and the servers beside it are judged as usual.
_UNREAD = "unread:"


def _items_of(name: str, entry: Mapping[str, Any]) -> tuple[str, ...]:
    """:func:`server_items`, or :data:`_UNREAD` for an entry that raises. Blocking."""
    from kiro_crew.platform.context import PlatformCompositionError

    try:
        return (_UNREAD,) if _UNREAD in entry else server_items(entry)
    except PlatformCompositionError:
        raise
    except Exception as exc:  # noqa: BLE001 - one entry must not end the check of the others
        logger.warning("MCP server %r cannot be read (%s)", name, type(exc).__name__)
        return (_UNREAD,)


def _unread_decision(layer: str = "default") -> "Decision":
    from kiro_crew.platform.governance import Decision

    return Decision(permitted=False, reason=_CANNOT_READ, rule="default", layer=layer)


_CANNOT_READ = (
    "Kiro Crew cannot read what this MCP server starts, so it cannot check the server "
    "against the policy that applies here. Correct the server's entry."
)


def shown_item(item: str) -> str:
    """*item* as a person or a log may read it: no arguments and no address path.

    Both can hold a key (``--api-key …``, a per-user address).
    """
    if item.startswith(COMMAND_PREFIX):
        try:
            words = shlex.split(item[len(COMMAND_PREFIX) :])
        except ValueError:  # no closing quote
            words = []
        return COMMAND_PREFIX + (words[0] if words else "")
    if item.startswith("url:"):
        return "its address"
    scheme, sep, rest = item.partition("://")
    return f"{scheme}://{rest.split('/', 1)[0]}" if sep else item


def _reason(item: str, decision: object) -> str:
    if item == _UNREAD:
        return _CANNOT_READ
    who = (
        "The active security profile"
        if getattr(decision, "layer", "") == "profile"
        else "Your organization's policy"
    )
    return f"{who} does not allow this MCP server ({shown_item(item)})."


def _named_by_policy_or_profile() -> bool:
    """Whether anything on this host constrains the scope; the common answer is no.

    A profile store another thread is still loading is waited for: read as "no rule" it
    would start a server the profile refuses, and read as a denial it would switch every
    server off for one start on a host that never named the scope.
    """
    from kiro_crew.platform import governance_profiles
    from kiro_crew.platform.context import current_context
    from kiro_crew.platform.governance import _ruleset_has_an_opinion, policy_level_control

    ceiling = getattr(current_context(), "governance", None)
    if _ruleset_has_an_opinion(policy_level_control(ceiling, MCP_SERVERS_SCOPE)):
        return True
    _await_first_profile_load()
    return governance_profiles.any_configured_profile_constrains(MCP_SERVERS_SCOPE)


#: The longest a start waits for the first read of the profiles folder.
_PROFILE_LOAD_WAIT_SECS = 10.0


def _await_first_profile_load() -> None:
    """Wait for another thread's first read of the profiles. Never waits on an event loop."""
    from kiro_crew.platform import governance_profiles

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        deadline = time.monotonic() + _PROFILE_LOAD_WAIT_SECS
        while not governance_profiles._store().resolved() and time.monotonic() < deadline:
            time.sleep(0.02)


def _exempt_names(
    servers: Mapping[str, Any], *, spec: Mapping[str, Any] | None = None
) -> frozenset[str]:
    """The names in *servers* that are Kiro Crew's own server or an installed app's.

    A server is Kiro Crew's by what it launches, never by its name alone. *spec* is the
    agent spec that says which are an app's, where *servers* carries no owner.
    """
    from kiro_crew.agent import _app_owned_mcp_server_apps, is_crew_owned_launch
    from kiro_crew.platform.context import PlatformCompositionError

    def _crews(name: str, entry: Any) -> bool:
        try:
            return isinstance(entry, Mapping) and is_crew_owned_launch(name, entry)
        except PlatformCompositionError:
            raise
        except Exception:  # noqa: BLE001 - an entry that cannot be read proves nothing
            return False

    own = (n for n, e in servers.items() if _crews(n, e))
    origins = servers if spec is None else spec
    stamped = any(isinstance(e, Mapping) and SOURCE_KEY in e for e in origins.values())
    return frozenset((*own, *(_app_owned_mcp_server_apps(origins) if stamped else ())))


def refusals(
    servers: Mapping[str, Any], *, audit_as: str = "", new: bool = False
) -> dict[str, str]:
    """``{name: reason}`` for each server of *servers* that governance refuses.

    With *audit_as* every refusal is written to the SEL under that action. *new* is an
    entry a person is writing now: its name is theirs to choose, so no name exempts it.
    Each entry is judged by itself: one that cannot be read is refused, and the others
    keep their own answer. An error while the policy itself is read refuses nothing, logged
    and audited as ``governance_degraded``: the scope is open unless a policy names it.
    ``PlatformCompositionError`` propagates.
    """
    from kiro_crew.extension_governance import _audit_degraded
    from kiro_crew.platform.context import PlatformCompositionError

    try:
        if not _named_by_policy_or_profile():
            return {}
        from kiro_crew.platform.governance_profiles import (
            HOST_SESSION_KEY,
            governance_permits_each,
        )

        items = {n: _items_of(n, e) for n, e in servers.items() if isinstance(e, Mapping)}
        decisions = governance_permits_each(
            MCP_SERVERS_SCOPE,
            {item for own in items.values() for item in own if item != _UNREAD},
            session_key=HOST_SESSION_KEY,
            log_warning=False,
        )
        decisions[_UNREAD] = _unread_decision()
        refused = {
            n: (item, decisions[item])
            for n, own in items.items()
            for item in reversed(own)
            if not getattr(decisions[item], "permitted", True)
        }
        if refused and not new:
            exempt = _exempt_names(servers)
            refused = {n: found for n, found in refused.items() if n not in exempt}
    except PlatformCompositionError:
        raise
    except Exception:  # noqa: BLE001 - an open scope that cannot be read narrows nothing
        _audit_degraded(audit_as or "mcp_server", MCP_SERVERS_SCOPE)
        return {}
    out = {n: _reason(item, decision) for n, (item, decision) in refused.items()}
    if audit_as:
        for name, (item, decision) in refused.items():
            _audit(audit_as, shown_item(item), out[name], decision)
    return out


def refusal(name: str, entry: Mapping[str, Any], *, audit_as: str = "") -> str:
    """Why governance refuses the server *entry* named *name*, or ``""``."""
    return refusals({name: entry}, audit_as=audit_as).get(name, "")


def info_refusals(servers: "Sequence[McpServerInfo]") -> dict[str, str]:
    """:func:`refusals` for the rows of the MCP Servers list.

    A row carries no owner, so the default agent's spec answers which are an app's.
    """
    rows = {
        s.name: {
            "url": s.url,
            "command": s.command,
            "args": s.args,
            "env": s.env,
            "type": s.declared_type,
        }
        for s in servers
    }
    refused = refusals(rows)
    if not refused:
        return {}
    from kiro_crew.mcp_discovery_config import _load_agent_config

    config = _load_agent_config()
    spec = config.get("mcpServers") if isinstance(config, Mapping) else None
    exempt = _exempt_names(rows, spec=spec if isinstance(spec, Mapping) else {})
    return {name: reason for name, reason in refused.items() if name not in exempt}


def policy_refuses(server: "McpServerInfo") -> bool:
    """Whether governance refuses the one *server*, so a probe must not start it."""
    return bool(info_refusals([server]))


def annotate_rows(rows: list[dict[str, Any]], servers: "Sequence[McpServerInfo]") -> None:
    """Stamp ``policyBlocked`` (the reason) on the row of each refused server.

    Decided on every read, so a policy change shows without a probe. An allowed row has
    no such key.
    """
    refused = info_refusals(servers) if rows else {}
    for row in rows:
        row.pop("policyBlocked", None)
        reason = refused.get(str(row.get("name") or ""))
        if reason:
            row["policyBlocked"] = reason


def refused_aliases(by_source: Mapping[str, Any]) -> frozenset[str]:
    """The aliases of every refused server in the MCP config scopes *by_source*."""
    from kiro_crew.mcp_utils import mcp_server_alias

    return frozenset(
        mcp_server_alias(name)
        for servers in by_source.values()
        if isinstance(servers, Mapping)
        for name in refusals({n: e for n, e in servers.items() if isinstance(n, str)})
    )


def _audit(action: str, item: str, reason: str, decision: object, *, session_key: str = "") -> None:
    try:
        from kiro_crew.platform.governance_profiles import HOST_SESSION_KEY
        from kiro_crew.sel import sel

        sel().log_governance_decision(
            session_key=session_key or HOST_SESSION_KEY,
            tool_name=action,
            scope=MCP_SERVERS_SCOPE,
            item=item,
            outcome="denied",
            rule=getattr(decision, "rule", ""),
            layer=getattr(decision, "layer", ""),
            reason=reason,
        )
    except Exception:  # noqa: BLE001 - the refusal stands without its record
        logger.debug("%s governance audit failed", action, exc_info=True)


#: The most one :class:`StartedServers` keeps, in characters: every server's name and items
#: plus a fixed cost each, so it bounds their number too. A hundred ordinary servers take
#: about a third of it.
_RECORD_CHARS_MAX = 65_536
_SERVER_CHARS = 64
_NOT_RECORDED = (
    "Kiro Crew cannot check this MCP server: the chat started with more servers than it "
    "keeps a record of. Switch some off and start a new chat."
)
#: A launcher or relay of Kiro Crew's own stands in the server's place: what it runs is
#: named by the agent's file, not by its command line.
_CREW_WRAPPER = "kiro_crew."


class StartedServers:
    """What the servers of one session, or of one shared process, are to this scope.

    Read once, when they start: ``{alias: items}`` (:func:`server_items`), and no item for
    a server that is not judged (:func:`_exempt_names`). No environment value is kept. An
    argument can hold a key, so nothing here writes the items to a log.

    The session's client or handle, or the shared process, holds the one reference, so a
    record lives exactly as long as what it describes. It keeps at most
    :data:`_RECORD_CHARS_MAX` characters. A server that does not fit is left out and
    :attr:`cut` says so: a call to it is refused while a policy or profile names the scope,
    and every other server is judged as usual.
    """

    __slots__ = ("session_key", "servers", "cut", "__weakref__")

    def __init__(self, found: Mapping[str, Iterable[str]]) -> None:
        self.session_key = ""
        self.servers: dict[str, tuple[str, ...]] = {}
        left = _RECORD_CHARS_MAX
        for alias, own in found.items():
            items = tuple(dict.fromkeys(own))
            cost = _SERVER_CHARS + len(alias) + sum(map(len, items))
            if cost <= left:
                self.servers[alias] = items
                left -= cost
        self.cut = len(self.servers) < len(found)


#: session key -> what that session runs. The holder's reference keeps a record alive.
_session_servers: weakref.WeakValueDictionary[str, StartedServers] = weakref.WeakValueDictionary()
_SESSION_SERVERS_LOCK = threading.Lock()


@one_build()
def note_session_servers(
    session_key: str,
    agent: str,
    elements: Sequence[Any],
    *,
    spec: Mapping[str, Any] | None = None,
    batch: Sequence[Any] | None = None,
) -> StartedServers:
    """Record what *session_key* runs, for its later tool calls. Blocking.

    Called once the harness took the servers, and the caller keeps the returned record for
    as long as the session lives. *elements* is the session's own ACP array, *spec* the
    agent spec it was built from (read from the agent's file without one) and *batch* the
    agents a KAS session declares, each with the servers KAS starts for it. A server the
    array does not carry (a shared one, added later in the request) is recorded from the
    spec, else from a config scope. One name with two servers in one session must pass both.
    """
    from kiro_crew.mcp_discovery_config import _load_mcp_json_by_source
    from kiro_crew.mcp_utils import mcp_server_alias

    spec = spec if isinstance(spec, Mapping) else _agent_spec(agent)
    scopes = list(_load_mcp_json_by_source().values())
    found: dict[str, list[str]] = {}
    groups = [(spec, list(elements))]
    for block in batch or ():
        own = block.get("mcpServers") if isinstance(block, Mapping) else None
        if isinstance(own, Mapping) and own:
            owner = str(block.get("id") or "")
            origin = spec if owner == agent else _agent_spec(owner)
            groups.append(
                (origin, [{**e, "name": n} for n, e in own.items() if isinstance(e, Mapping)])
            )
    for origin, started in groups:
        for element in started:
            # Crew's own server sent as a web entry (``kas_registry_loopback.WebEntry``).
            element = getattr(element, "launch", element)
            name = element.get("name") if isinstance(element, Mapping) else None
            if not isinstance(name, str) or not name:
                continue
            declared = _entry_named(name, _servers_of(origin), *scopes)
            entry = (declared or ("", None))[1] if _is_wrapper(element) else _as_entry(element)
            if entry is not None:
                found.setdefault(mcp_server_alias(name), []).extend(
                    _judged_items(name, entry, declared)
                )
    for servers in (_servers_of(spec), *scopes):
        for key, entry in servers.items() if isinstance(servers, Mapping) else ():
            alias = mcp_server_alias(str(key))
            if alias not in found and isinstance(entry, Mapping):
                found[alias] = list(_judged_items(str(key), entry, (str(key), entry)))
    record = StartedServers(found)
    if record.cut:
        logger.warning(
            "session %s: %d of its %d MCP servers are over the size of the policy record; a "
            "call to one is refused while a policy or profile names %s",
            session_key,
            len(found) - len(record.servers),
            len(found),
            MCP_SERVERS_SCOPE,
        )
    bind_session_servers(session_key, record)
    return record


def bind_session_servers(session_key: str, record: StartedServers | None) -> None:
    """*session_key* is the session that runs *record* now; a chat may take over a started one.

    ``None`` is a session whose harness follows its agent file (kiro-cli): the file answers.
    """
    with _SESSION_SERVERS_LOCK:
        if record is not None:
            if _session_servers.get(record.session_key) is record:
                del _session_servers[record.session_key]
            record.session_key = session_key
        if record is None or not session_key:
            _session_servers.pop(session_key, None)
        else:
            _session_servers[session_key] = record


def shared_server(
    name: str, command: str, args: Sequence[str], env: Mapping[str, Any]
) -> StartedServers:
    """The record of the one server a process shared between chats runs. Blocking.

    *env* is the environment its entry declares: names, and the ``PATH`` it starts with.
    Which agents name the process as an app's is asked per call (:func:`_is_apps_server`).
    """
    from kiro_crew.mcp_utils import mcp_server_alias
    from kiro_crew.platform.bootstrap import compose_policy_context_unbooted
    from kiro_crew.platform.context import scoped_context

    entry = {"command": command, "args": list(args), "env": env}
    # The one caller is gatewayd, which runs no boot: on an edition profile
    # ``current_context()`` refuses there. Compose the policy slots boot would install
    # and apply them to this call only (``None``: the process's own context answers).
    policy = compose_policy_context_unbooted()
    if policy is None:
        return StartedServers({mcp_server_alias(name): _judged_items(name, entry, None)})
    with scoped_context(policy):
        return StartedServers({mcp_server_alias(name): _judged_items(name, entry, None)})


def _judged_items(
    name: str, entry: Mapping[str, Any], declared: tuple[str, Mapping[str, Any]] | None
) -> tuple[str, ...]:
    """What *entry* is judged by; nothing for a server that is Kiro Crew's or an app's.

    *declared* is the entry it was made from, which carries the app's stamp.
    """
    if _exempt_names({name: entry}, spec=dict([declared]) if declared else {}):
        return ()
    return _items_of(name, entry)


def _is_wrapper(element: Mapping[str, Any]) -> bool:
    args = element.get("args")
    words = args if isinstance(args, (list, tuple)) else ()
    return any(isinstance(a, str) and a.startswith(_CREW_WRAPPER) for a in words)


def _as_entry(element: Mapping[str, Any]) -> dict[str, Any]:
    """A session array's element as a config file writes it."""
    env = element.get("env")
    if isinstance(env, (list, tuple)):
        env = {str(p.get("name")): p.get("value") for p in env if isinstance(p, Mapping)}
    return {
        **{k: element[k] for k in ("url", "type", "command", "args") if k in element},
        "env": env if isinstance(env, Mapping) else {},
    }


def _servers_of(spec: Mapping[str, Any] | None) -> Mapping[str, Any]:
    servers = spec.get("mcpServers") if isinstance(spec, Mapping) else None
    return servers if isinstance(servers, Mapping) else {}


def _entry_named(server: str, *configs: object) -> tuple[str, Mapping[str, Any]] | None:
    """The first entry in *configs* (each ``{name: entry}``) by the name *server*."""
    from kiro_crew.mcp_utils import mcp_server_alias

    alias = mcp_server_alias(server)
    for servers in configs:
        for name, entry in servers.items() if isinstance(servers, Mapping) else ():
            if isinstance(entry, Mapping) and mcp_server_alias(str(name)) == alias:
                return str(name), entry
    return None


def _agent_spec(agent: str) -> Mapping[str, Any] | None:
    """*agent*'s file as it is now, found by the name it declares, as the session found it:
    a package installs ``<package>-<name>.json``."""
    from kiro_crew.agent import AGENT_FILENAME, session_agent_spec_path
    from kiro_crew.agent_discovery import _read_agent_spec

    try:
        path = session_agent_spec_path(agent or AGENT_FILENAME[: -len(".json")])
    except (OSError, ValueError):  # two files declare the name and none is chosen
        return None
    if path is None:
        return None
    return _read_agent_spec(path, operation="mcp_server_policy", source="hook")


def _entry_behind(server: str, agent: str) -> tuple[str, Mapping[str, Any]] | None:
    """The entry *server* is started from now: the agent's own, else a scope's, else, while
    a scope's file is unfinished, one nothing can read."""
    from kiro_crew.mcp_discovery_config import _load_mcp_json_by_source
    from kiro_crew.mcp_file_save import HalfSaved

    if own := _entry_named(server, _servers_of(_agent_spec(agent))):
        return own
    try:
        return _entry_named(server, *_load_mcp_json_by_source().values())
    except (BlockingIOError, HalfSaved):
        return server, {_UNREAD: True}


def _is_apps_server(server: str, agent: str, items: tuple[str, ...]) -> bool:
    """Whether *agent* names the shared process of *items* as an installed app's server.

    Its entry must carry the app's stamp and still start what runs, so an edit made after
    the start proves nothing.
    """
    found = _entry_behind(server, agent)
    if found is None or not _exempt_names({}, spec=dict([found])):
        return False
    own = _items_of(server, found[1])
    return own == items and _UNREAD not in own


def tool_call_refusal(
    ceiling: Any,
    profile: Any,
    mcp_ref: str,
    agent: str,
    *,
    session_key: str = "",
    shared: StartedServers | None = None,
    entry: Mapping[str, Any] | None = None,
) -> "Decision | None":
    """The refusal of a call to the server *mcp_ref* names, or ``None``.

    Asked by the PreToolUse gate on the ceiling and profile it already resolved, and
    reads nothing unless one of them names the scope. *shared* is the record of the shared
    process that serves the call, when one does; else the session's own answers, and with
    neither *entry*, or without it the entry now in the file. A server no config file holds
    (one a harness or a project file supplies itself) has no entry to judge and is left to
    the ``mcp`` scope.
    """
    from kiro_crew.mcp_utils import mcp_server_alias
    from kiro_crew.platform.governance import (
        Decision,
        _ruleset_has_an_opinion,
        policy_level_control,
        resolve,
    )

    policy = _ruleset_has_an_opinion(policy_level_control(ceiling, MCP_SERVERS_SCOPE))
    own = profile.get(MCP_SERVERS_SCOPE) if profile is not None else None
    if not mcp_ref or not (policy or _ruleset_has_an_opinion(own)):
        return None
    server = mcp_ref.lstrip("@").split("/", 1)[0]
    if shared is not None:
        record: StartedServers | None = shared
    else:
        with _SESSION_SERVERS_LOCK:
            record = _session_servers.get(session_key)
    items = record.servers.get(mcp_server_alias(server)) if record is not None else None
    found = None
    if items is None:
        if record is not None and record.cut:
            return Decision(
                permitted=False,
                reason=_NOT_RECORDED,
                rule="default",
                layer="policy" if policy else "profile",
                item=server,
            )
        # Not among the configured servers of this session's start, so no edit of an entry
        # it runs can bring it here.
        found = (server, entry) if entry is not None else _entry_behind(server, agent)
        if found is None:
            return None
        items = _items_of(server, found[1])
    for item in items:
        if item == _UNREAD:
            decision = _unread_decision("policy" if policy else "profile")
        else:
            decision = resolve(ceiling, profile, MCP_SERVERS_SCOPE, item)
        if decision.permitted:
            continue
        if found is not None and _exempt_names(dict([found])):
            return None
        if shared is not None and _is_apps_server(server, agent, items):
            return None
        return dataclasses.replace(decision, reason=_reason(item, decision), item=shown_item(item))
    return None


def launch_refused(
    server: str,
    agent: str,
    *,
    entry: Mapping[str, Any] | None = None,
    session_key: str = "",
    app: str = "",
    audit_as: str = "",
) -> bool:
    """Whether the ceiling in force for the chat refuses *server* by what it runs.

    For a reader that starts the server itself, beside the chat's own process. *entry* is
    what it starts, and is judged; without one the entry now in the file is. *audit_as*
    names the record of a refusal.
    """
    from kiro_crew.platform.context import current_context
    from kiro_crew.platform.governance_profiles import resolve_active_scope

    decision = tool_call_refusal(
        getattr(current_context(), "governance", None),
        resolve_active_scope(session_key, agent=agent, app=app),
        f"@{server}",
        agent,
        entry=entry,
    )
    if decision is not None and audit_as:
        _audit(audit_as, decision.item, decision.reason, decision, session_key=session_key)
    return decision is not None


def policy_refusal_response(servers: Mapping[str, Any], *, action: str) -> "web.Response | None":
    """The 403 for an add, update or install of a refused server, or ``None``. Blocking."""
    from aiohttp import web

    refused = refusals(servers, audit_as=action, new=True)
    if not refused:
        return None
    name, reason = next(iter(refused.items()))
    text = reason if len(servers) == 1 else f"server '{name}': {reason}"
    return web.json_response({"error": text, "code": BLOCKED_BY_POLICY}, status=403)
