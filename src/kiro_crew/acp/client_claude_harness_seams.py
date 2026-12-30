"""``ClaudeAcpClient``'s answers to the shared client's harness seams.

The servers a claude ``session/new`` or ``session/load`` carries ahead of the shared
entries and the ``_meta`` envelope sent with them, with the checks that envelope runs: a
zero-tool session whose array mounts a server, and a required run's claim. Also the
project settings a session left out, the built-ins a worker's projection allows, the
adapter version a handshake reported and the starting-mode pin. The shared client calls
each seam (``client_class``); the options the envelope carries are built by
:func:`kiro_crew.acp.client_claude_session._claude_session_meta`.

An owner of the ``kiro_crew.acp.client`` facade, listed before
:mod:`kiro_crew.acp.client_claude_session`, which re-imports its names. Each function
whose first parameter is ``self`` is a ``ClaudeAcpClient`` method: the class binds it
by name.

Instance fields written: ``_claude_start_response``, ``_claude_worker_builtin_tools``.

Instance fields read: ``_agent_version``, ``_agent_version_read``, ``_claude_code_pinned``,
``_claude_exclusion_asks_left_out``, ``_claude_exclusion_keeps_auto``,
``_claude_inline_settings``, ``_claude_local_settings_excluded``, ``_session_agent_spec``,
``_session_key``, ``_side_read_only``, ``_spec_zero_tools``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kiro_crew.acp.transport_errors import AcpError

if TYPE_CHECKING:
    from kiro_crew.acp.client import ClaudeAcpClient


def refuse_claude_zero_tool_mounts(spec_zero_tools: bool, mcp_servers: Any) -> None:
    """Refuse a zero-tool claude session whose wire array mounts a server.

    On a session whose spec declares ``"tools": []``, :func:`_claude_session_meta`
    removes every built-in and keeps the harness's own servers out, so the wire
    array is the one channel left that could mount a tool. The mirror withholds
    every server such a spec does not reference, so a non-empty array is a
    composition defect: ``AcpError``, and the session is not started.
    """
    if spec_zero_tools and mcp_servers:
        raise AcpError(
            'a claude session whose spec declares "tools": [] was composed with '
            f"{len(mcp_servers)} MCP server(s), so it was not started"
        )


def _claude_session_mcp_servers(self: ClaudeAcpClient) -> list:
    """MCP server array passed to a claude ``session/new`` / ``session/load``.

    Overridable seam, FILLED for the public build. The claude-agent-acp adapter
    does not read ``kirocrew.mcp.json`` on its own, so without this array a claude
    session had zero MCP tools. The harness itself worked -- prompts, streaming,
    permissions -- but Crew's own tools were absent, with no error anywhere.

    The translation lives in the mirror
    (:mod:`kiro_crew.providers.mirrors.claude_code`), not here: projecting the
    agent spec onto a backend's native shape is one named contract with one
    implementation per backend, rather than a per-harness override each backend
    author rediscovers. See ``docs/request-for-change/rfc-agent-config-mirror.md``.

    The seam is deliberately KEPT rather than replaced by a capability-set call:
    an edition already overrides this method, and swapping the call site for a
    set membership test would silently stop calling that override.

    In-memory only. The spawn path warms ``_session_mcp_cache`` off the loop, so
    this accessor adds no scheduling or failure point to the shared call site
    (harness-parity H13).
    """
    return self._session_mcp_servers()


def _harness_session_mcp_servers(self: ClaudeAcpClient) -> list:
    """The servers a claude session's MCP array carries ahead of the shared entries.

    A claude Side Chat session mounts no server: READ_ONLY refuses every MCP call,
    and a tool that is not mounted cannot be pre-approved by a settings allow rule.
    Checked here, around the seam rather than in it, so an edition's override of
    :meth:`_claude_session_mcp_servers` cannot mount servers there.
    """
    if getattr(self, "_side_read_only", False):
        return []
    return self._claude_session_mcp_servers()


def _harness_session_meta(self: ClaudeAcpClient, mcp_servers: Any) -> dict[str, Any]:
    """The ``_meta`` envelope a claude ``session/new`` or ``session/load`` sends.

    Built AFTER the array it travels with: the envelope carries the setting sources
    that array was authorized under, and a zero-tool session whose array mounts a
    server is refused here (:func:`refuse_claude_zero_tool_mounts`). A required run's
    session is checked here too (:func:`_check_claude_required_run`), before the
    request that would create it is sent.
    """
    refuse_claude_zero_tool_mounts(getattr(self, "_spec_zero_tools", False), mcp_servers)
    meta = self._claude_session_meta()
    if getattr(self, "_agent_version_read", False):
        version = getattr(self, "_agent_version", "") or ""
    else:
        version = getattr(self, "_claude_adapter_disk_version", "") or ""
    _check_claude_required_run(
        getattr(self, "_session_key", "") or "",
        version,
        getattr(self, "_session_agent_spec", None),
        meta,
        mcp_servers,
        getattr(self, "_claude_code_pinned", "") or "",
    )
    return meta


def _check_claude_required_run(
    session_key: str,
    version: str,
    spec: Any,
    meta: Any,
    mcp_servers: Any,
    pinned_build: str = "",
) -> None:
    """Stop a required run's session whose envelope or adapter does not hold its claim.

    Only a session ``required_harness.note_session_pick`` marked. ``version`` is the
    handshake's ``agentInfo.version`` once read, else the one the launch read
    (``_claude_adapter_disk_version``), as the setting-sources floor check reads it.
    ``spec`` is the one the client projected the array from; none is not bounded.
    ``pinned_build`` is the adapter's own Claude Code build the launch named for the
    process (``ClaudeLaunch`` records it as ``_claude_code_pinned``); a session on a
    process no launch pinned, such as the shared runtime's, has none and is refused.
    Raises :class:`AcpRuntimeError` leading with the refusal code.
    """
    from kiro_crew import required_harness
    from kiro_crew.acp.session_handle import AcpRuntimeError

    pick = required_harness.session_pick(session_key)
    if pick is None:
        return
    claude_code = (meta or {}).get("claudeCode") if isinstance(meta, dict) else None
    options = (claude_code or {}).get("options") if isinstance(claude_code, dict) else None
    names = [str(e.get("name")) for e in mcp_servers or () if isinstance(e, dict) and e.get("name")]
    try:
        required_harness.check_claude_session(
            pick,
            agent_version=version,
            options=options if isinstance(options, dict) else {},
            mcp_server_names=names,
            spec=spec,
            claude_code=pinned_build,
        )
    except required_harness.RequiredHarnessUnavailable as exc:
        raise AcpRuntimeError(str(exc)) from None


def _local_settings_exclusion(self: ClaudeAcpClient) -> tuple[bool, dict[str, Any] | None]:
    """Whether this session leaves the project's ``settings.local.json`` out, and the
    settings it carries inline instead (:meth:`_exclude_foreign_local_settings`)."""
    excludes_local = bool(getattr(self, "_claude_local_settings_excluded", False))
    return excludes_local, (
        getattr(self, "_claude_inline_settings", None) if excludes_local else None
    )


def _note_worker_builtin_tools(
    self: ClaudeAcpClient, builtin_tools: tuple[str, ...] | None
) -> None:
    """Keep the built-ins a worker's or a named agent's projection allows, carried as
    claude's ``tools`` option."""
    self._claude_worker_builtin_tools = builtin_tools


def _note_harness_adapter_version(self: ClaudeAcpClient) -> None:
    """Record the claude-agent-acp version the handshake reported (:meth:`_note_claude_adapter_version`)."""
    self._note_claude_adapter_version()


async def _pin_starting_mode(self: ClaudeAcpClient, resp: dict) -> None:
    """Pin the asking mode on a session that started in one that approves on its own
    (:meth:`_pin_claude_starting_mode`), then record the mode the session is in and,
    for a requested ``auto``, follow its reports (:meth:`_track_claude_starting_mode`).

    The pin runs first and reports where it put the session, so a requested ``auto``
    it moved to ``default`` is still applied after the startup model. The response is
    retained for the Claude-owned drain override, the existing seam the shared start
    reaches after that model step. A title its chat got while the session was starting is
    sent last (:meth:`_follow_claude_name`).
    """
    pinned = await self._pin_claude_starting_mode(resp)
    self._track_claude_starting_mode(resp, pinned)
    self._claude_start_response = resp
    self._follow_claude_name()


def _session_excludes_local_settings(self: ClaudeAcpClient) -> bool:
    """Whether this session left a settings file out that holds it to the asking mode.

    The exclusion (:meth:`_claude_session_excludes_local`), less one beside another Crew
    session's seed that requested ``auto``: that session is moved to ``auto``, may hold
    it, and gets a row for each unasked call (``_claude_exclusion_keeps_auto``). One whose
    file asks were left out stays held after the other chat closes: its request is unchanged.
    """
    if getattr(self, "_claude_exclusion_asks_left_out", False):
        return True
    return self._claude_session_excludes_local() and not getattr(
        self, "_claude_exclusion_keeps_auto", False
    )
