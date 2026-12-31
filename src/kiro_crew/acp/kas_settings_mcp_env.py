"""kiro-cli's ``${env:NAME}`` for the ``mcp.json`` servers KAS starts itself.

KAS reads the global, ``KIRO_HOME`` and workspace ``.kiro/settings/mcp.json`` files
itself and expands ``${NAME}`` in their entries, never kiro-cli's ``${env:NAME}``
spelling, so such a reference reaches the server as its literal text: an ``env``
value the server reads as written, a ``Bearer`` header the remote server refuses. A
server the agent file declares has no such gap: its ``env`` goes into the launch
snapshot and its ``headers`` into the header bridge (:mod:`kiro_crew.acp.kas_env_launch`),
and both expand either spelling against the gateway's filtered view
(``rewriter_env._placeholder_source_env``).

:func:`stamp_with_env_shadows` stamps the batch as
:func:`kiro_crew.acp.kas_settings_mcp.stamp_settings_mcp` does, then gives the
stamped entry a SHADOW of each settings-file server that needs one: the file's entry,
projected the way a declared server is
(``kas_agents_mcp_servers._project_mcp_servers``), under the same name in the
agent's own block. KAS ranks a block server above a settings-file server of that
name, so the engine's own launch of it does not run. A shadow is kept only when the
projection came back as Kiro Crew's launcher (a stdio launch or a header bridge), so
no value and no field of the file's entry but its launcher reference crosses the
wire. The stamp lists the names under ``ENV_SHADOWS_KEY``, and every reader of the
stamp still treats each as a file server, never as a declaration
(``kas_settings_mcp._declared_names``, ``kas_engine_subagent_target.shared_servers``,
``project_mcp_holds.project_hold``).

A server is shadowed only when KAS starts it today and the shadow launches it the
same way: see :func:`_picked`. Each other one keeps the engine's own launch and its
``${NAME}`` expansion. What stays literal there:

* ``${env:NAME}`` in ``command``, ``args`` or ``url``: the launcher runs the command
  and args as written, while the engine expands ``${NAME}`` in them, so an entry
  with any reference in those fields is not shadowed;
* a stdio entry with a ``cwd``, which the launch snapshot does not carry;
* a remote entry the bridge cannot dial, or one with static headers and an
  ``oauth`` block, whose sign-in is the engine's (a ``headersHelper`` signs in by
  itself, so its entry is shadowed either way);
* ``powers.mcpServers`` and agent-plugin servers, which Kiro Crew does not model.

shortcut: a shadow follows an edit of its file at the next session or MCP re-inject,
not through the engine's live watch of the settings files.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from kiro_crew import mcp_cleanup, verdict_log
from kiro_crew.acp.kas_settings_mcp import (
    CREW_SETTINGS_MCP_KEY,
    ENV_SHADOWS_KEY,
    KIROCREW_BIN_MCP_SERVERS,
    declared_servers,
    include_mcp_json,
    inherited_from,
    mandatory_server_names,
    stamp_settings_mcp,
)

logger = logging.getLogger(__name__)

#: kiro-cli's spelling of a reference, which KAS does not expand in a settings file.
_ENV_SPELLING = "${env:"
#: Any reference. The engine expands ``${NAME}`` in a file entry's ``command``,
#: ``args`` and ``url``, and a shadow would run them as written.
_ANY_REFERENCE = "${"
#: Exclusions that withdraw every MCP server from an agent on KAS.
_EVERY_SERVER = frozenset({"*", "@mcp"})


def stamp_with_env_shadows(
    custom_agents: list[dict[str, Any]],
    agent_id: str,
    spec: dict[str, Any],
    work_dir: str | Path | None,
    *,
    stub_server_names: Iterable[str],
    session_key: str,
    legacy_mcp_json: bool = False,
    notices: list[str] | None = None,
    unmatched: set[tuple[str, str]] | None = None,
    registry_out: set[str] | None = None,
    engine_features: frozenset[str] = frozenset(),
    forward_ssh_auth_sock: bool = False,
    scope_muted: frozenset[str] | None = None,
) -> list[dict[str, Any]]:
    """:func:`stamp_settings_mcp` for *agent_id*'s *spec*, then its shadows.

    Blocking (the settings reads and the launch snapshots): the projection thread
    calls it. The declared names and the opt-in come from *spec* as the stamp reads
    them, under *scope_muted* (read once here when ``None``). The shadows are taken
    from the entries that one stamp read, so they and its ``filesDigest`` describe
    the same files. *stub_server_names*, *engine_features* and
    *forward_ssh_auth_sock* are the ones the entry's own block was projected with;
    *session_key* only turns the launcher on, since the reference a shadow carries is
    shared. Every other argument is the stamp's.
    """
    if scope_muted is None:
        scope_muted = mcp_cleanup.mcp_scope_muted_aliases()
    files: dict[str, Any] = {}
    project: set[str] = set()
    stamped = stamp_settings_mcp(
        custom_agents,
        agent_id,
        work_dir,
        declared=declared_servers(spec, scope_muted=scope_muted),
        legacy_mcp_json=legacy_mcp_json,
        notices=notices,
        unmatched=unmatched,
        # From the spec: the projected entry never carries a ``true``.
        opted_in=include_mcp_json(spec) is True,
        registry_out=registry_out,
        files_out=files,
        project_out=project,
    )
    return [
        (
            with_env_shadows(
                entry,
                files,
                work_dir,
                stub_server_names=frozenset(stub_server_names),
                project_names=frozenset(project),
                session_key=session_key,
                engine_features=engine_features,
                forward_ssh_auth_sock=forward_ssh_auth_sock,
                scope_muted=scope_muted,
            )
            if isinstance(entry, dict) and entry.get("id") == agent_id
            else entry
        )
        for entry in stamped
    ]


def with_env_shadows(
    agent: dict[str, Any],
    files: Mapping[str, Any],
    work_dir: str | Path | None,
    *,
    stub_server_names: frozenset[str],
    session_key: str,
    project_names: frozenset[str] = frozenset(),
    engine_features: frozenset[str] = frozenset(),
    forward_ssh_auth_sock: bool = False,
    scope_muted: frozenset[str] | None = None,
) -> dict[str, Any]:
    """Stamped *agent* with a shadow of each of *files* :func:`_picked` names.

    *files* is what the stamp read, by server name. Each shadow joins the block,
    its file's exact and glob ``disabledTools`` join ``excludedTools`` as
    ``@server/<tool>`` (the wire drops a block entry's own, and the engine applies a
    file entry's), and the stamp lists it under ``ENV_SHADOWS_KEY``. *agent* comes
    back as it is when none is kept. Projected with no session key, so a shadow is
    never a Kiro Crew Connection bridge, whose per-call ``ask`` only the agent's own
    projection adds (``kas_env_launch.connection_asks``).
    """
    from kiro_crew.acp import kas_agents_mcp_servers, kas_env_launch
    from kiro_crew.acp.kas_tool_limits import disabled_tool_exclusions

    stamp = agent.get(CREW_SETTINGS_MCP_KEY)
    if not isinstance(stamp, dict):
        return agent
    picked = _picked(agent, files, work_dir, stub_server_names, project_names)
    if not picked:
        return agent
    agent_id = str(agent.get("id") or "")
    projected = kas_agents_mcp_servers._project_mcp_servers(
        {"mcpServers": picked},
        agent_id,
        stub_server_names,
        session_key="",
        # Any key turns the launcher on; the reference it writes names no session.
        launch_key=session_key or kas_env_launch.SHARED_SESSION,
        engine_features=engine_features,
        forward_ssh_auth_sock=forward_ssh_auth_sock,
        scope_muted=scope_muted,
    )
    # Only a launcher entry: any other projection would put the file's own
    # command, args or url on the wire, which today never carries them.
    kept = {
        name: entry
        for name, entry in projected.items()
        if kas_env_launch.batch_snapshot_names([{"mcpServers": {name: entry}}])
    }
    if not kept:
        return agent
    block = agent.get("mcpServers")
    out = {**agent, "mcpServers": {**(block if isinstance(block, dict) else {}), **kept}}
    refs, _ = disabled_tool_exclusions({"mcpServers": {n: picked[n] for n in kept}})
    if refs:
        current = agent.get("excludedTools")
        current = current if isinstance(current, list) else []
        out["excludedTools"] = list(dict.fromkeys([*current, *refs]))
    out[CREW_SETTINGS_MCP_KEY] = {**stamp, ENV_SHADOWS_KEY: sorted(kept)}
    _say_shadowed(agent_id, sorted(kept))
    return out


def _picked(
    agent: Mapping[str, Any],
    files: Mapping[str, Any],
    work_dir: str | Path | None,
    stub_server_names: frozenset[str],
    project_names: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """The entries of *files* stamped *agent* gets a shadow of, by server name.

    A server KAS starts for *agent* from the file itself: not declared, excluded
    whole, held for the person's approval or muted
    (``kas_settings_mcp.inherited_from``); its ``tools`` name it
    (``rewriter_spec._named_in_tools``) and its ``excludedTools`` withdraw neither it
    nor every server. Never a pooled stub's name (the stub already expands both
    spellings), one of Kiro Crew's own servers or a mandatory one, a registry entry,
    any server while Kiro Crew is in registry mode, or one whose ``disabledTools``
    cannot be carried. And only an entry :func:`_needs_shadow` names. Blocking only
    once a candidate is left: the registry mode, the app manifests and the project
    hold are read after the plain checks.
    """
    from kiro_crew.acp import kas_agents_mcp_servers, kas_env_launch
    from kiro_crew.acp.kas_engine_subagent_target import own_servers
    from kiro_crew.acp.kas_tool_limits import disabled_tool_exclusions
    from kiro_crew.mcp_gateway.rewriter_spec import _named_in_tools

    excluded = agent.get("excludedTools")
    withdrawn = set(excluded) if isinstance(excluded, list) else set()
    if withdrawn & _EVERY_SERVER:
        return {}
    candidates = {
        name: entry
        for name, entry in files.items()
        if isinstance(name, str)
        and name not in stub_server_names
        and name not in KIROCREW_BIN_MCP_SERVERS
        and f"@{name}" not in withdrawn
        and not mcp_cleanup.mcp_entry_is_registry_governed(entry)
        and _needs_shadow(entry)
    }
    candidates = _named_in_tools(candidates, agent.get("tools"))
    if not candidates or kas_agents_mcp_servers._registry_governed():
        return {}
    skip = mandatory_server_names() | own_servers()
    candidates = inherited_from(
        agent, work_dir, {n: e for n, e in candidates.items() if n not in skip}
    )
    # ``inherited_from`` judged approval on a later read of the project file than the
    # entries captured here. A helper entry runs a command, so one the workspace file
    # supplied is kept only when the captured entry itself is approved for that file,
    # whether or not the file still names it.
    runs_helper = {
        n: e
        for n, e in candidates.items()
        if n in project_names and kas_env_launch._helper_argv(e.get("headersHelper"))
    }
    if runs_helper and work_dir:
        from kiro_crew.project_mcp_approvals import unapproved_captures

        changed = unapproved_captures(work_dir, runs_helper)
        candidates = {n: e for n, e in candidates.items() if n not in changed}
    _, unusable = disabled_tool_exclusions({"mcpServers": candidates})
    return {n: e for n, e in candidates.items() if n not in unusable}


def _needs_shadow(entry: Any) -> bool:
    """Whether settings-file *entry* holds ``${env:`` where a shadow resolves it.

    By transport: a stdio entry in an ``env`` value, a remote one in a ``headers``
    value. And only when the shadow launches it as the engine would: a stdio entry
    with string ``args``, no ``cwd`` and no reference in ``command`` or ``args``; a
    remote entry the bridge dials (``kas_env_launch.bridgeable``) at a url KAS itself
    connects to (``kas_env_launch.kas_accepts_url``), with no reference in its
    ``url``, and either a runnable ``headersHelper`` or such a header and no
    ``oauth`` block. Plain substring tests.

    The url test keeps a shadow from sending a resolved header where KAS would not:
    KAS refuses plain ``http`` to another host, and the bridge would dial it in
    cleartext.
    """
    from kiro_crew.acp import kas_env_launch

    if not isinstance(entry, dict):
        return False
    if mcp_cleanup.mcp_entry_is_remote(entry):
        # A runnable headersHelper qualifies the entry on its own: KAS ignores the
        # field, so without the shadow the engine would open the bare url.
        runs_helper = kas_env_launch._helper_argv(entry.get("headersHelper")) is not None
        # The oauth block rules out only the static-header case: a helper signs in
        # by itself, as discovery and Crew's OAuth routing read the same entry.
        return (
            (
                runs_helper
                or (
                    _any_holds(_values(entry.get("headers")), _ENV_SPELLING)
                    and "oauth" not in entry
                )
            )
            and not _any_holds([entry.get("url")], _ANY_REFERENCE)
            and kas_env_launch.kas_accepts_url(entry.get("url"))
            # KAS's projection drops a remote entry's ``command`` before it bridges.
            and kas_env_launch.bridgeable({k: v for k, v in entry.items() if k != "command"})
        )
    args = entry.get("args", [])
    return (
        kas_env_launch.launchable(entry)
        and "cwd" not in entry
        and isinstance(args, list)
        and all(isinstance(a, str) for a in args)
        and not _any_holds([entry.get("command"), *args], _ANY_REFERENCE)
        and _any_holds(_values(entry.get("env")), _ENV_SPELLING)
    )


def _values(mapping: Any) -> list[Any]:
    """The values of *mapping*, or none when it is not one."""
    return list(mapping.values()) if isinstance(mapping, dict) else []


def _any_holds(values: Iterable[Any], text: str) -> bool:
    """Whether a string among *values* contains *text*."""
    return any(isinstance(v, str) and text in v for v in values)


def _say_shadowed(agent_id: str, names: list[str]) -> None:
    """Say which settings-file servers Kiro Crew launches for *agent_id*, by name only."""
    # Imported here: mcp_session_report reaches kas_settings_mcp through kas_permissions.
    from kiro_crew.acp.mcp_session_report import NAME_CAP, sanitize_sink_text

    # A name comes from a settings file a checkout can supply, so each is sanitized.
    shown = ", ".join(sanitize_sink_text(name, NAME_CAP) for name in names)
    verdict_log.say(
        logger,
        ("env shadows", agent_id),
        # One reason does not fit all: an entry may be launched for its ${env:NAME}
        # references, which KAS does not expand, or for its headersHelper.
        "agent %r: Kiro Crew launches the MCP settings file server(s) %s itself",
        agent_id,
        shown,
    )
