"""kiro-cli's ``mcp.json`` and ``cli.json`` settings, carried onto a KAS agent block.

A sibling of :mod:`kiro_crew.acp.kas_agents`. KAS reads the same global and
workspace ``.kiro/settings/mcp.json`` files kiro-cli does, but decides from them
differently, so a kiro-cli agent run on KAS would get more servers, fewer
restrictions and a shorter start budget than its author tested. Each function
here closes one of those gaps from the Crew side; KAS is not changed.

* :func:`include_mcp_json` -- kiro-cli accepts ``useLegacyMcpJson`` as well as
  ``includeMcpJson`` (``#[serde(alias)]``); KAS's wire knows only the second.
  Defined in :mod:`kiro_crew.mcp_cleanup` and re-exported here, so the gateway
  rewriter reads the opt-in through the same function.
* :func:`stamp_settings_mcp` reads the files in the projection thread, and
  :func:`finish_settings_mcp` applies them when the wire envelope is built: the
  ``mcp.json`` servers the agent does not declare are excluded unless the agent
  opted in, the glob ``disabledTools`` of the ones it reaches are carried as
  ``@server/<pattern>``, and every declared server without a ``timeout`` of at
  least a second gets kiro-cli's 120 s default instead of KAS's 60 s, or 300 s
  for a remote one.
* KAS expands only ``${NAME}`` in those files, never kiro-cli's ``${env:NAME}``:
  :mod:`kiro_crew.acp.kas_settings_mcp_env` declares a Kiro Crew shadow of each
  server that needs it, listed in the stamp under :data:`ENV_SHADOWS_KEY`.

"Opted in" means the spec states the flag ``true``, under either spelling. The
wire never carries that ``true`` (:func:`kiro_crew.acp.kas_agents.to_client_custom_agent`),
so the opt-in travels in the stamp. An agent FILE that leaves it out reads
as ``false`` on kiro-cli: the field is ``#[serde(default, alias =
"includeMcpJson")] use_legacy_mcp_json: bool``, so a missing key is
``bool::default()``, and the mcp.json servers are loaded only behind
``if use_legacy_mcp_json`` (``chat-cli-v2/src/cli/agent/mod.rs``,
``agent/src/agent/agent_config/mod.rs``). Only kiro-cli's built-in default
agent, which is not read from a file, sets it ``true``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew import mcp_cleanup
from kiro_crew.acp.default_crew_servers import kas_server_exclusion
from kiro_crew.acp.kas_tool_limits import kas_globs, unmatched_disabled_globs
from kiro_crew.mcp_cleanup import (  # noqa: F401 - include_mcp_json is re-exported
    KIROCREW_BIN_MCP_SERVERS,
    include_mcp_json,
    mcp_entry_is_muted,
    mcp_server_muted_in_any_store,
)
from kiro_crew.validation_parts.input_bounds import KIRO_CLI_MCP_TIMEOUT_MS

if TYPE_CHECKING:
    from kiro_crew.acp.session_mcp import NativeSettingsUnreadable

#: The key the active entry carries what this module read from the mcp.json /
#: cli.json files under, until the wire envelope applies it. Crew-only:
#: ``kas_permissions.CREW_ONLY_ENTRY_KEYS`` keeps it off the engine.
CREW_SETTINGS_MCP_KEY = "_crewSettingsMcp"
#: The stamp key naming the settings-file servers the block carries as Kiro Crew's
#: shadows (:mod:`kiro_crew.acp.kas_settings_mcp_env`). Each is still a file server
#: to every reader here (:func:`_declared_names`), never a declaration.
ENV_SHADOWS_KEY = "envShadows"

logger = logging.getLogger(__name__)

#: KAS clamps a larger ``timeout`` to this (``MAX_MCP_TIMEOUT_MS``).
KAS_MAX_MCP_TIMEOUT_MS = 600_000
#: A remote server's floor when none is set: KAS's own sign-in wait
#: (``LAZY_AUTH_TIMEOUT_MS``). KAS closes an OAuth sign-in's callback listener
#: when the server's ``timeout`` runs out, so this is the user's time to consent.
KAS_REMOTE_MCP_TIMEOUT_MS = 300_000
#: The shortest ``timeout`` passed to KAS as it is. KAS waits ``timeout`` ms for a
#: server to connect, while a kiro-cli V2 session waits ``mcp.initTimeout`` to
#: start a local server, not its ``timeout``, and other MCP clients write the key in
#: seconds. So a file that works in kiro-cli can say ``"timeout": 60``, which KAS
#: reads as 60 ms and no server meets. A smaller value gets the default instead.
MIN_MCP_TIMEOUT_MS = 1_000

#: KAS's always-started servers (``ASBX_KIRO_MANDATORY_MCPS``). KAS starts them
#: whatever the agent says, so an exclusion would only hide their tools.
_MANDATORY_ENV = "ASBX_KIRO_MANDATORY_MCPS"

#: Stub names the "not sent" log line spells out before it counts the rest.
_LOGGED_STUB_NAME_CAP = 8


def _unreadable_line(exc: NativeSettingsUnreadable) -> str:
    """The session-start line for a settings file *exc* says could not be read."""
    from kiro_crew.acp.session_mcp import _named_path

    because = f" because {exc.reason}" if exc.reason else ""
    return (
        f"⚠ Kiro Crew could not read {exc.label} ({_named_path(exc.path)}){because}."
        " Its MCP server settings may not apply to this session."
    )


#: How a notice names the ``mcp.json`` under ``KIRO_HOME``.
KIRO_HOME_SOURCE = "the Kiro home's MCP settings"


def _kiro_home_servers(notices: list[str]) -> dict[str, Any]:
    """The servers of ``$KIRO_HOME/settings/mcp.json``, when that is not Crew's global file.

    KAS reads its global ``mcp.json`` under ``KIRO_HOME``
    (:func:`kiro_crew.config.paths.kiro_home`); Crew's own global path
    (``agent._KIRO_MCP_JSON``) does not follow that variable. Where the two
    differ, KAS starts servers that only its own file names, so they are named
    here for :func:`excluded_whole`. Read only to name servers and their
    ``disabledTools``: it adds exclusions, and a server that Crew's global file
    names too keeps that file's ``disabledTools`` (:func:`_shared_entry`). Empty
    when ``KIRO_HOME`` is unset or names
    Crew's own file. A file that cannot be read adds one line to *notices* and
    names nothing, so the session still starts.
    """
    if not os.environ.get("KIRO_HOME"):
        return {}
    from kiro_crew import agent as agent_mod
    from kiro_crew.acp.session_mcp import (
        NativeSettingsUnreadable,
        _read_mcp_settings,
        _unreadable_reason,
    )
    from kiro_crew.config.paths import kiro_home
    from kiro_crew.mcp_file_save import HalfSaved

    path = kiro_home() / "settings" / "mcp.json"
    # ``kiro_home`` resolves links; compare like with like so one file is read once.
    try:
        if path == agent_mod._kiro_mcp_json().resolve():
            return {}
    except (OSError, RuntimeError):
        # An unresolvable Crew file must not hide the distinct Kiro home settings.
        pass
    try:
        settings = _read_mcp_settings(path)
    except (HalfSaved, BlockingIOError):
        raise
    except (OSError, ValueError) as exc:
        notices.append(
            _unreadable_line(
                NativeSettingsUnreadable(KIRO_HOME_SOURCE, path, _unreadable_reason(exc))
            )
        )
        logger.warning("KAS: the Kiro home's MCP settings are unreadable; its servers are unnamed")
        return {}
    declared = settings.get("mcpServers") if isinstance(settings, dict) else None
    return dict(declared) if isinstance(declared, dict) else {}


def _file_servers(
    work_dir: str | Path | None, notices: list[str], project_out: set[str] | None = None
) -> dict[str, Any]:
    """The mcp.json servers KAS reads, the workspace entry winning a shared name.

    *project_out* gets the names the workspace file wins, which the person's approval
    of the project file decides (``project_mcp_approvals.unapproved_captures``).

    Crew's global file, then the one under ``KIRO_HOME`` when that is another
    file (:func:`_kiro_home_servers`), then the workspace's.
    Each file that cannot be read adds one line to *notices*, naming it and why.
    """
    from kiro_crew.acp.session_mcp import (
        NATIVE_SOURCE_GLOBAL,
        NativeSettingsUnreadable,
        native_settings_sources,
    )

    try:
        sources = native_settings_sources(work_dir)
    except NativeSettingsUnreadable as exc:
        notices.append(_unreadable_line(exc))
        # An unreadable workspace file must not lift the global file's
        # exclusions: those servers are the ones the gateway pools.
        logger.warning("KAS: MCP settings unreadable; only the global file's servers are named")
        try:
            sources = native_settings_sources(None) if work_dir else []
        except NativeSettingsUnreadable as global_exc:
            if global_exc.path != exc.path:
                notices.append(_unreadable_line(global_exc))
            # Crew's global file names nothing; the one KAS reads still does.
            return _kiro_home_servers(notices)
    servers = _kiro_home_servers(notices)
    for source in sources:  # global first, so the project file overrides
        if source.label == NATIVE_SOURCE_GLOBAL:
            shared = {
                n: _shared_entry(e, servers[n]) for n, e in source.servers.items() if n in servers
            }
            servers = {**source.servers, **servers, **shared}
        else:
            servers.update(source.servers)
            if project_out is not None:
                project_out.update(n for n in source.servers if isinstance(n, str))
    return servers


def _shared_entry(crew: Any, home: Any) -> Any:
    """The entry for a server that Crew's global file and the ``KIRO_HOME`` file both name.

    KAS starts the server from its own file while the gateway still pools the one
    in Crew's, where the dashboard writes its tool switches. So the entry is the
    ``KIRO_HOME`` one carrying the ``disabledTools`` of both: each file's own, a
    muted entry adding none (:func:`_glob_disabled_tools`), and neither removing
    the other's. Whether the server is muted follows the ``KIRO_HOME`` entry,
    the one KAS reads.
    """
    if isinstance(home, dict) and mcp_entry_is_muted(home):
        return home
    tools: list[str] = []
    for entry in (crew, home):
        listed = entry.get("disabledTools") if isinstance(entry, dict) else None
        if isinstance(listed, list) and not mcp_entry_is_muted(entry):
            tools += [tool for tool in listed if isinstance(tool, str)]
    if not tools:
        return home
    base = home if isinstance(home, dict) else {}
    return {**base, "disabledTools": list(dict.fromkeys(tools))}


def _init_timeout_ms(work_dir: str | Path | None) -> int | None:
    """kiro-cli's ``mcp.initTimeout`` from ``cli.json``, workspace over global.

    Read through the same credential-gated reader as the mcp.json files: the
    workspace file is checked out with the repository, so a link there must not
    make the gateway read what it points at.
    """
    from kiro_crew import agent as agent_mod
    from kiro_crew.acp.session_mcp import _read_mcp_settings

    # Beside the global mcp.json: kiro-cli keeps both in ``~/.kiro/settings``.
    paths = [agent_mod._kiro_mcp_json().parent / "cli.json"]
    if work_dir:
        paths.append(Path(work_dir) / ".kiro" / "settings" / "cli.json")
    found: int | None = None
    for path in paths:
        try:
            value = _read_mcp_settings(path).get("mcp.initTimeout")
        except (OSError, ValueError):
            continue
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            found = value
    return found


def _default_timeout_ms(work_dir: str | Path | None) -> int:
    """kiro-cli's 120 s, raised to ``mcp.initTimeout`` when that is longer.

    shortcut: kiro-cli's ``mcp.initTimeout`` is how long the first turn waits for
    every server, which KAS has no slot for; it is mapped onto the per-server
    budget only as a floor, so a server it was meant to wait for is not cut off.
    """
    init = _init_timeout_ms(work_dir) or 0
    return min(max(KIRO_CLI_MCP_TIMEOUT_MS, init), KAS_MAX_MCP_TIMEOUT_MS)


def _with_timeout(entry: Any, default_ms: int) -> Any:
    """*entry* with ``timeout`` set: its ``timeoutMs`` alias, else *default_ms*.

    For a server the engine reaches by url, *default_ms* is at least
    :data:`KAS_REMOTE_MCP_TIMEOUT_MS`. A ``timeout`` below
    :data:`MIN_MCP_TIMEOUT_MS` counts as unset, and so does a ``timeoutMs`` below it.
    """
    if not isinstance(entry, dict):
        return entry
    timeout = entry.get("timeout")
    if isinstance(timeout, int) and not isinstance(timeout, bool) and timeout >= MIN_MCP_TIMEOUT_MS:
        return entry
    if entry.get("url") and not entry.get("command"):
        default_ms = max(default_ms, KAS_REMOTE_MCP_TIMEOUT_MS)
    out = {k: v for k, v in entry.items() if k != "timeoutMs"}
    alias = entry.get("timeoutMs")
    valid_alias = (
        isinstance(alias, int) and not isinstance(alias, bool) and alias >= MIN_MCP_TIMEOUT_MS
    )
    out["timeout"] = alias if valid_alias else default_ms
    return out


def _is_number(value: Any) -> bool:
    """Whether *value* is an int or float, not a bool."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_short_timeout(timeout: Any) -> bool:
    """Whether *timeout* is a number below :data:`MIN_MCP_TIMEOUT_MS`."""
    return (
        isinstance(timeout, (int, float))
        and not isinstance(timeout, bool)
        and timeout < MIN_MCP_TIMEOUT_MS
    )


def _without_short_timeouts(agent: dict[str, Any]) -> dict[str, Any]:
    """*agent*, an entry with no settings stamp, with its short ``timeout`` values replaced.

    Such an entry is a sub-agent target, whose block reaches KAS as written. Only a
    server with a ``timeout``, or a ``timeoutMs`` alias, below :data:`MIN_MCP_TIMEOUT_MS`
    changes (the alias only when ``timeout`` is not a number), as :func:`_with_timeout` changes it,
    with kiro-cli's 120 s as the default.
    *agent* itself is returned when no server has one.
    """
    block = agent.get("mcpServers")
    if not isinstance(block, dict):
        return agent
    short = {
        n
        for n, e in block.items()
        if isinstance(e, dict)
        and (
            _is_short_timeout(e.get("timeout"))
            # The alias counts only when ``timeout`` is not a number; a numeric one is
            # used as written.
            or (not _is_number(e.get("timeout")) and _is_short_timeout(e.get("timeoutMs")))
        )
    }
    if not short:
        return agent
    servers = {
        n: _with_timeout(e, KIRO_CLI_MCP_TIMEOUT_MS) if n in short else e for n, e in block.items()
    }
    return {**agent, "mcpServers": servers}


def _glob_disabled_tools(entry: Any) -> list[str]:
    """A file server's ``disabledTools`` globs as KAS matches them (:func:`kas_globs`).

    Empty for a muted or malformed entry. A glob with no KAS spelling is kept as
    written, and :func:`stamp_settings_mcp` reports it for the session-start notice.
    """
    if not isinstance(entry, dict) or mcp_entry_is_muted(entry):
        return []
    tools = entry.get("disabledTools")
    if not isinstance(tools, list):
        return []
    return [
        glob
        for tool in tools
        if isinstance(tool, str) and ("*" in tool or "?" in tool)
        for glob in kas_globs(tool) or [tool]
    ]


def settings_file_servers(work_dir: str | Path | None = None) -> tuple[dict[str, Any], bool]:
    """The servers of the mcp.json files KAS reads for *work_dir*, and whether all were read.

    :func:`_file_servers` for a caller outside a session start; with no *work_dir*,
    Crew's global file and the one under ``KIRO_HOME``. ``False`` when a file
    could not be read, so a caller that must see every server can try later.
    Blocking.
    """
    notices: list[str] = []
    servers = _file_servers(work_dir, notices)
    return servers, not notices


def declared_servers(
    spec: Mapping[str, Any], *, scope_muted: frozenset[str] | None = None
) -> list[str]:
    """Names *spec* declares that ``mcp_server_muted_in_any_store`` leaves on.

    *scope_muted* is the caller's one MCP scope reading for the projection.
    """
    servers = spec.get("mcpServers")
    if not isinstance(servers, dict):
        return []
    # Read through the module, so the one scope reader stays the patch seam.
    if scope_muted is None:
        scope_muted = mcp_cleanup.mcp_scope_muted_aliases()
    return [
        n
        for n, e in servers.items()
        if not mcp_server_muted_in_any_store(n, e, scope_muted=scope_muted)
    ]


def stamp_settings_mcp(
    custom_agents: list[dict[str, Any]],
    agent_id: str,
    work_dir: str | Path | None,
    declared: Iterable[str] = (),
    legacy_mcp_json: bool = False,
    notices: list[str] | None = None,
    unmatched: set[tuple[str, str]] | None = None,
    opted_in: bool = False,
    registry_out: set[str] | None = None,
    files_out: dict[str, Any] | None = None,
    project_out: set[str] | None = None,
) -> list[dict[str, Any]]:
    """The batch with what :func:`finish_settings_mcp` needs stamped on the ACTIVE entry.

    Blocking (settings reads): runs in the harness's projection thread, beside the
    session's own directory. The finish itself waits for the wire envelope,
    because only then are the block and the session-level array the ones sent.
    The stamp is a Crew-only key (``kas_permissions.CREW_ONLY_ENTRY_KEYS``).

    *declared* is the server names the agent's own spec lists and leaves on
    (:func:`declared_servers`), read before projection: a name there may reach
    KAS in the session-level array instead of the block, and it is still the
    agent's. *legacy_mcp_json* marks an agent file that keeps the earlier
    behaviour (:mod:`kiro_crew.acp.kas_mcp_json_legacy`).
    *notices* gets one session-start line per mcp.json file that could not be read.
    *unmatched* gets ``(server, pattern)`` for each file glob of a server this
    block carries that KAS cannot match (:func:`kas_tool_limits.unmatched_globs_notice`).
    *opted_in* is the spec's own :func:`include_mcp_json` ``true``, which the wire
    entry does not carry.
    *registry_out* gets each server those files declare as a switched-on
    ``"type": "registry"`` entry: KAS resolves it against the profile's registry
    itself, so it can run although Crew withheld it from ``customAgents``
    (:func:`kiro_crew.acp.kas_withheld_notice.withheld_credentials_notice`).
    *files_out* gets the entries this read found, by server name, so a caller works
    from the same read the stamp's ``filesDigest`` is taken of. *project_out* gets the
    names the workspace file supplies (:func:`_file_servers`), from that same read.
    """
    files = {
        n: e
        for n, e in _file_servers(
            work_dir, [] if notices is None else notices, project_out=project_out
        ).items()
        if isinstance(n, str) and n
    }
    if files_out is not None:
        files_out.update(files)
    if registry_out is not None:
        registry_out.update(
            n
            for n, e in files.items()
            if mcp_cleanup.mcp_entry_is_registry_governed(e) and not mcp_entry_is_muted(e)
        )
    stamp = {
        "timeout": _default_timeout_ms(work_dir),
        "fileServers": {name: _glob_disabled_tools(entry) for name, entry in files.items()},
        # The whole entries KAS reads from these files itself, as a digest: a live
        # MCP re-inject compares the stamp (``acp.mcp_projection_fingerprint``), and
        # a change in a file the engine reads on load must make it differ. A digest,
        # never the entries, because an entry's env may hold a secret.
        "filesDigest": hashlib.sha256(
            json.dumps(files, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
        ).hexdigest(),
        "declared": sorted(n for n in declared if isinstance(n, str)),
        "legacy": legacy_mcp_json,
        "optedIn": opted_in,
    }
    stamped = [
        (
            {**a, CREW_SETTINGS_MCP_KEY: stamp}
            if isinstance(a, dict) and a.get("id") == agent_id
            else a
        )
        for a in custom_agents
    ]
    for entry in stamped:
        if unmatched is not None and isinstance(entry, dict):
            if entry.get(CREW_SETTINGS_MCP_KEY) is stamp:
                # Only the servers whose file globs finish_settings_mcp carries.
                skipped = _declared_names(entry) | excluded_whole(entry)
                kept = {n: e for n, e in files.items() if n not in skipped}
                unmatched.update(unmatched_disabled_globs(kept))
    return stamped


def finish_settings_mcp(agent: dict[str, Any]) -> dict[str, Any]:
    """*agent* finished against its stamp, for the wire envelope.

    Pure. Every server left in the block without a ``timeout`` gets the stamped
    default, at least 300 s for a remote one (after the hoist, so a managed
    server is not kept off the array).
    A mcp.json server the agent does not declare (:func:`excluded_whole`) is
    excluded whole unless the agent opted in: kiro-cli never loads it, and KAS
    would start it for ``tools: ["*"]``. A server KAS still starts has its
    glob ``disabledTools`` carried as ``@server/<pattern>``, because KAS matches
    those names exactly; a ``{a,b}`` glob is expanded per branch, and a glob
    KAS cannot match is carried as written (the session-start notice names it).
    An entry without a stamp is returned as is, unless a server in its block has
    a ``timeout`` or ``timeoutMs`` below a second (:func:`_without_short_timeouts`).

    Every user server the block keeps gets the ``timeout`` here. A server the
    hoist moves to the session-level array carries a ``_meta.kiro.timeout``
    instead: Crew's own 120 s, and this same budget for each pooled broker stub
    and, on an engine that reads it there, each of the agent's stdio servers.
    """
    stamp = agent.get(CREW_SETTINGS_MCP_KEY)
    if not isinstance(stamp, dict):
        return _without_short_timeouts(agent)
    out = dict(agent)
    block = out.get("mcpServers")
    block = block if isinstance(block, dict) else {}
    if block:
        out["mcpServers"] = {n: _with_timeout(e, stamp["timeout"]) for n, e in block.items()}
    own = _declared_names(agent)
    whole = excluded_whole(agent)
    # Not a bare ``@mcp`` for a server named ``mcp``: KAS reads that as every MCP tool.
    exclusions = [kas_server_exclusion(name) for name in stamp["fileServers"] if name in whole]
    for name, globs in stamp["fileServers"].items():
        if name in own or name in whole:
            continue
        exclusions += [f"@{name}/{g}" for g in globs]
    if exclusions:
        current = out.get("excludedTools")
        current = current if isinstance(current, list) else []
        out["excludedTools"] = list(dict.fromkeys([*current, *exclusions]))
    return out


def without_excluded_stubs(servers: list[Any], agents: Any) -> list[Any]:
    """*servers* without the pooled stub of a server every stamped agent excludes.

    The gateway also pools the settings files' own servers into the session-level
    array, which would mount one past the exclusion. That array is the whole
    batch's, so a stub stays while one stamped agent (the session's own or a
    sub-agent target) still loads its server; each agent that does not keeps its
    ``@server`` exclusion (:func:`finish_settings_mcp`). The runtime calls this
    before it binds the array every consumer reads (request, report, unresolved-ref
    guard), so they all describe what was sent. *servers* is returned as is when
    nothing is excluded.
    """
    batch = agents if isinstance(agents, list) else []
    stamped = [
        a for a in batch if isinstance(a, dict) and isinstance(a.get(CREW_SETTINGS_MCP_KEY), dict)
    ]
    dropped = set.intersection(*(excluded_whole(a) for a in stamped)) if stamped else set()
    if not dropped:
        return servers
    # Imported here: mcp_session_report reaches this module through kas_permissions.
    from kiro_crew.acp.mcp_session_report import NAME_CAP, sanitize_sink_text

    # One line per call: this runs on every session start, so a line per server
    # would repeat the whole list each time. A name comes from a settings file a
    # checkout can supply, so each is sanitized.
    names = [sanitize_sink_text(str(name), NAME_CAP) for name in sorted(dropped)]
    more = len(names) - _LOGGED_STUB_NAME_CAP
    logger.info(
        "%d pooled stub(s) not sent: the agent does not load mcp.json servers: %s%s",
        len(names),
        ", ".join(names[:_LOGGED_STUB_NAME_CAP]),
        f" (+{more} more)" if more > 0 else "",
    )
    return [e for e in servers if not (isinstance(e, dict) and e.get("name") in dropped)]


def inherited_servers(agent: Mapping[str, Any], work_dir: str | Path | None) -> dict[str, Any]:
    """The mcp.json entries the engine starts for stamped *agent* from the settings
    files themselves: not declared by the agent, and not excluded whole. Blocking.

    For handing a row-saved client secret to a server the agent reaches only
    through those files (``kas_client_secret.declared_clients``). Empty for an
    unstamped entry. A project server the person has not approved is left out, as
    the session holds it (``project_mcp_holds.project_hold``): its file's secret
    must not replace the engine's copy of theirs for the same client. When the
    project file cannot be checked, no settings-file server gets one.
    """
    if not isinstance(agent.get(CREW_SETTINGS_MCP_KEY), dict):
        return {}
    return inherited_from(agent, work_dir, _file_servers(work_dir, []))


def inherited_from(
    agent: Mapping[str, Any], work_dir: str | Path | None, files: Mapping[str, Any]
) -> dict[str, Any]:
    """The entries of *files* the engine starts for stamped *agent* itself, by the rule
    of :func:`inherited_servers`, which reads *files* from disk. Blocking: the project
    hold reads the workspace file's approvals.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.agent_sdk.project_mcp_holds import project_hold

    if not isinstance(agent.get(CREW_SETTINGS_MCP_KEY), dict):
        return {}
    hold = project_hold(
        ACP_BACKEND_KAS, str(agent.get("id") or ""), work_dir, registered_agents=[dict(agent)]
    )
    if hold.unreadable:
        return {}
    skip = _declared_names(agent) | excluded_whole(agent) | {s.name for s in hold.pending}
    return {
        n: e
        for n, e in files.items()
        if isinstance(n, str)
        and n not in skip
        and isinstance(e, dict)
        and not mcp_entry_is_muted(e)
    }


def _declared_names(agent: Mapping[str, Any]) -> set[str]:
    """The server names *agent*'s block and its spec declare.

    Never the session-level array: it also carries the pooled stubs built from
    the settings files themselves, and a stub is not a declaration. Nor a block
    server the stamp lists under :data:`ENV_SHADOWS_KEY`: Kiro Crew declares it in
    the file's place, and it stays that file's server.
    """
    stamp = agent.get(CREW_SETTINGS_MCP_KEY)
    block = agent.get("mcpServers")
    declared = stamp.get("declared", ()) if isinstance(stamp, dict) else ()
    return (set(block if isinstance(block, dict) else ()) - env_shadows(agent)) | set(declared)


def env_shadows(agent: Mapping[str, Any]) -> set[str]:
    """The block servers of *agent* its stamp lists as settings-file shadows."""
    stamp = agent.get(CREW_SETTINGS_MCP_KEY)
    names = stamp.get(ENV_SHADOWS_KEY) if isinstance(stamp, dict) else None
    return {n for n in names if isinstance(n, str)} if isinstance(names, list) else set()


def mandatory_server_names() -> set[str]:
    """KAS's always-started servers, as :data:`_MANDATORY_ENV` names them."""
    return {n.strip() for n in os.environ.get(_MANDATORY_ENV, "").split(",") if n.strip()}


def excluded_whole(agent: Mapping[str, Any]) -> set[str]:
    """The stamped mcp.json servers a not-opted-in *agent* does not start.

    Judged from the agent's block and the names its spec lists, never from the
    session-level array: that array also carries the pooled stubs Crew builds
    from the settings file itself, and a stub is not a declaration
    (:func:`without_excluded_stubs` drops those).
    Crew's own servers and the mandatory ones are never excluded: a session
    without Crew's cannot report back at all, and KAS starts the mandatory ones
    whatever it is told. Empty for an unstamped, opted-in or legacy entry.
    """
    stamp = agent.get(CREW_SETTINGS_MCP_KEY)
    if not isinstance(stamp, dict) or stamp.get("optedIn") is True or stamp.get("legacy") is True:
        return set()
    own = _declared_names(agent)
    mandatory = mandatory_server_names()
    return {
        name
        for name in stamp["fileServers"]
        if name not in own and name not in mandatory and name not in KIROCREW_BIN_MCP_SERVERS
    }
