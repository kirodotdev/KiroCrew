"""The claude session's starting-mode pin: read back the mode a session started in and
move one that approves on its own to ``default`` before its first prompt.

An owner of the ``kiro_crew.acp.client`` facade, listed after
:mod:`kiro_crew.acp.client_claude_session`, whose names it reads; the facade's mirror
keeps every patch seam whole. Each function whose first parameter is ``self`` is a
``ClaudeAcpClient`` method: the class binds it by name.

Instance fields written: none.

Instance fields read: ``_agent_version``, ``_claude_local_settings_excluded``,
``_mcp_mount_servers``, ``_permission_mode``, ``_session_id``,
``_session_mcp_excludes_local``, ``_side_read_only``, ``_spec_zero_tools``.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from kiro_crew.acp.client_claude_session import (
    _CLAUDE_ASK_REFUSING_MODE,
    _CLAUDE_GATE_ESCAPING_MODES,
    _CLAUDE_PINNED_MODE,
    _CLAUDE_PROJECT_SETTINGS_FILES,
    _claude_below_floor_refusal,
    _claude_carries_gate_asks,
    _claude_dont_ask_below_floor_refusal,
    _holds_crew_seed_claude_code_resaved,
    _less_crew_rules,
    _project_settings_restrictions,
    logger,
)
from kiro_crew.acp.client_permissions import _scrub_observed
from kiro_crew.acp.client_timeouts import _INIT_TIMEOUT
from kiro_crew.acp.transport_errors import AcpError, AcpTimeoutError
from kiro_crew.acp.types import METHOD_SET_MODE
from kiro_crew.agent_sdk.backends import resolve_cc_pin_inherited_mode
from kiro_crew.agent_sdk.claude_project_settings_gate import held_project_file_gained

if TYPE_CHECKING:
    from kiro_crew.acp.client import ClaudeAcpClient


def _claude_session_excludes_local(self: ClaudeAcpClient) -> bool:
    """Whether this session's array was delivered under the exclusion."""
    return bool(
        getattr(self, "_claude_local_settings_excluded", False)
        or getattr(self, "_session_mcp_excludes_local", False)
    )


async def _claude_set_mode(self: ClaudeAcpClient, session_id: str | None, mode_id: str) -> None:
    """Send ``session/set_mode`` for this session and wait for its answer.

    The one transport call the starting-mode pin makes, named so the pin reads
    no transport of its own: a driver that serves this session over another
    connection answers it there. On ``AcpClient`` it is this client's own
    request on its own process.
    """
    req_id = await self._send_request(METHOD_SET_MODE, {"sessionId": session_id, "modeId": mode_id})
    await self._wait_for_response(req_id, timeout=_INIT_TIMEOUT, method=METHOD_SET_MODE)


async def _claude_stop_session(
    self: ClaudeAcpClient,
    *,
    process: Any = None,
    start_time: str | None = None,
    child_pids: dict[int, Any] | None = None,
) -> None:
    """Stop THIS session before its first prompt, because a check it depends on failed.

    The pin and the project-deny re-read call this and never stop anything
    themselves, so what "stop" reaches is the driver's choice. ``AcpClient``
    runs one process per session, so stopping the session is killing that
    process. A caller that awaited after it read the process passes that
    ``process`` with its ``start_time`` and ``child_pids``, so the kill reaches
    that process and never a replacement (:meth:`_kill_process_ending_leftovers`).
    """
    if process is None:
        await self._kill_process_ending_leftovers(force=True)
        return
    await self._kill_process_ending_leftovers(
        force=True, process=process, start_time=start_time, child_pids=child_pids
    )


async def _verify_claude_project_denies_unchanged(self: ClaudeAcpClient) -> None:
    """Stop a session whose project files gained a restriction after it was read.

    The deny and ask rules the exclusion carried were read by the writer, before
    ``session/new``; the session froze them into its inline settings when it
    was created. Re-reading both project files now, before the first prompt,
    closes that window: every deny or ask rule either file holds must be among the ones
    the envelope shipped (recorded by :meth:`_claude_session_meta` as it was
    built, not re-derived: a re-seed since then never reached the session),
    read as the exclusion read it (:func:`_project_settings_restrictions_for`), or,
    for a ``settings.json`` the folder's hold decided for that envelope, as the hold
    read it (:func:`held_project_file_gained`).
    A file that gained one, or that cannot be examined now, stops the
    harness. An ask another open Crew session's seed gained is that session's own,
    so only a deny rule it gained counts, less one a crewmate worker left out of its
    envelope as that session's (``_claude_seed_denies_left_out``). A change after this
    point is the residual the spec names: the session's settings are fixed at
    creation, and the next session reads the file again.
    """
    carried: frozenset[tuple[str, str]] = getattr(self, "_claude_shipped_restrictions", frozenset())
    directory = self._claude_local_settings_path().parent

    shipped_hold = getattr(self, "_claude_shipped_hold", None)
    left_out: frozenset[str] = getattr(self, "_claude_seed_denies_left_out", frozenset())

    def _crew_seed(path: Path) -> bool:
        return self._foreign_settings_is_crew_seed(path) or _holds_crew_seed_claude_code_resaved(
            path
        )

    def _gained_at(path: Path) -> set[tuple[str, str]] | None:
        raw = _project_settings_restrictions(path)
        found = _less_crew_rules(self, path, raw)
        if found is None:
            return None
        gained = set(found) - carried
        if raw and _crew_seed(path):
            # Another Crew session wrote its seed again (a credential path that
            # appeared since, say): its asks are that session's own, not a rule the
            # project gained. Every deny in it still counts, read before a worker's
            # filter, except one a crewmate worker left out of its envelope.
            gained = {
                (kind, rule)
                for kind, rule in raw
                if kind == "deny" and (kind, rule) not in carried and rule not in left_out
            }
        return gained

    def _gained() -> bool:
        for name in _CLAUDE_PROJECT_SETTINGS_FILES:
            if shipped_hold is not None and name == "settings.json":
                continue  # the envelope's hold decided it, read below as it read it
            path = directory / name
            gained = _gained_at(path)
            if gained is None or gained:
                return True
        return shipped_hold is not None and held_project_file_gained(shipped_hold, carried)

    if not await asyncio.to_thread(_gained):
        return
    await self._claude_stop_session()
    raise AcpError(
        "a project .claude settings file gained deny or ask rules (or became unreadable) "
        "while a claude session that leaves it out was starting; the session was "
        "stopped so that no deny it carries goes unenforced"
    )


async def _pin_claude_starting_mode(self: ClaudeAcpClient, resp: dict) -> str | None:
    """Hold a claude session that carries Crew's tools to the asking mode.

    The mode is read back from the response, never from the file: the
    ``modes.currentModeId`` claude-agent-acp returns is the mode the session
    really started in, whatever the file held at any earlier moment. Only a
    mode in :data:`_CLAUDE_GATE_ESCAPING_MODES`, or a response that names no
    mode, is pinned: ``session/set_mode`` moves it to
    :data:`_CLAUDE_PINNED_MODE`, and the call must succeed. A stricter or
    narrower mode the operator chose (``plan``, ``acceptEdits``) is kept,
    never widened. A ``dontAsk`` start on a session that carries
    :data:`_CLAUDE_GATE_ASK_RULES` (not a zero-tool or Side Chat one) is moved
    too, on every path and whatever ``KIROCREW_CC_PIN_INHERITED_MODE`` says: that
    mode would refuse each call those asks send to Crew. No prompt has run yet, so no tool call can happen in
    between. A pin that fails stops the harness: the session never runs with
    Crew's tools under a mode that approves on its own.

    Runs on the exclusion path (:meth:`_claude_session_excludes_local`) and
    on a Side Chat session (``side_read_only``), whose READ_ONLY gate has no
    approver behind it. Any other session keeps the mode it started in unless
    ``KIROCREW_CC_PIN_INHERITED_MODE`` is on (``resolve_cc_pin_inherited_mode``,
    off by default): a user ``~/.claude`` mode reaching it is the
    inherited-config gap the spec names. With the setting on, the pin also
    runs on every session whose start sent Crew's MCP array; a session that
    sent none is left alone. There a reported mode that is the one Crew
    requested (the ``auto`` opt-in) is the session's own and is kept; any
    other approving mode is pinned, so a requested ``auto`` that resumes in
    ``bypassPermissions`` is moved too. With no request the seed names
    ``default`` unless another settings file picks the mode, so a
    ``session/new`` starts in ``default`` or in the mode the user's own settings
    name (a ``~/.claude`` ``auto``, for one). A ``session/load`` starts in the
    mode its transcript was left in, whatever was requested.

    The exclusion is never taken when Crew requested a mode of its own, or
    when the installed adapter is below
    :data:`CLAUDE_ACP_SETTING_SOURCES_MIN_VERSION`, and Side Chat runs no
    tools on such an adapter; if the adapter that answered the handshake
    reports a version below it anyway, an excluded or Side Chat session is
    stopped here. A session the setting brings in keeps the mode it started
    in on such an adapter, because the pin has not been checked on an
    adapter older than 0.84.0. A ``dontAsk`` start there is stopped with an
    upgrade step instead (:func:`_claude_dont_ask_below_floor_refusal`): that
    mode would refuse every call with no card. A session that starts in a
    mode that asks gains no call, and the kiro path never reaches this method
    (harness-parity H13).

    A session whose spec declares ``"tools": []`` is stopped below the same
    floor, since its empty ``tools`` option is what removes the built-ins, but
    is not pinned: it mounts no tool, so its mode approves nothing. A crewmate
    worker whose native-tool excludes narrow ``tools``, or a named agent whose
    spec ``tools`` list does (``_claude_worker_builtin_tools``), is stopped below
    the floor for the same reason; above it, its mode is handled as any other
    session's. So is a session that holds a project MCP server, or runs with
    ``strictMcpConfig`` because its project MCP file could not be read: the
    hold rides the same options.

    Observed on claude-agent-acp 0.84.0
    (``test/fixtures/claude_mode_pin/``): ``session/new`` and
    ``session/load`` report ``modes.currentModeId`` (a project ``plan``
    starts in ``plan``; a project ``auto`` is filtered and starts in
    ``default``), and ``session/set_mode`` ``default`` answers ``{}`` from
    ``auto``.

    On the exclusion path the project files' deny and ask rules are first
    re-read (:meth:`_verify_claude_project_denies_unchanged`), closing the
    window between the writer's read and the session's creation.

    Returns :data:`_CLAUDE_PINNED_MODE` when it moved the session, and ``None``
    when it sent nothing. ``resp`` still reports the starting mode after a pin,
    so :meth:`_track_claude_starting_mode` takes this value as the mode the
    session is in.
    """
    excludes_local = self._claude_session_excludes_local()
    side = getattr(self, "_side_read_only", False)
    zero_tools = getattr(self, "_spec_zero_tools", False)
    depends_on_options = excludes_local or side or zero_tools
    modes = resp.get("modes")
    current = modes.get("currentModeId") if isinstance(modes, dict) else None
    # A ``dontAsk`` start would refuse every call the gate asks carry, so such a
    # session is moved to ``default`` whatever the inherited-mode setting says.
    refuses_asks = (
        current == _CLAUDE_ASK_REFUSING_MODE
        and not (zero_tools or side)
        and _claude_carries_gate_asks(self)
    )
    pin_inherited = not depends_on_options and (resolve_cc_pin_inherited_mode() or refuses_asks)
    # Narrowed built-ins and a held project server also ride the options, so they
    # reach the floor check below even though they need no mode pin.
    if not (pin_inherited or self._claude_session_needs_options()):
        return None
    below_floor = self._claude_adapter_below_setting_sources_floor()
    if below_floor and self._claude_session_needs_options():
        # The adapter that answered the handshake is below the floor, or named no
        # version: it may have ignored the session's options. A fresh process
        # answers the same, so the refusal is not retried.
        await self._claude_stop_session()
        raise _claude_below_floor_refusal(
            self, getattr(self, "_agent_version", "") or "", stopped=True
        )
    # The array this start sent. The re-seed after the capture cleared the
    # projection cache, so deriving it again here would read the spec and the
    # settings files on the event loop.
    if not depends_on_options and (
        (below_floor and not refuses_asks)
        or not pin_inherited
        or not (refuses_asks or getattr(self, "_mcp_mount_servers", None))
    ):
        return None
    if zero_tools and not (excludes_local or side):
        # A zero-tool session mounts no tool, so its mode has nothing to approve.
        return None
    if excludes_local:
        await self._verify_claude_project_denies_unchanged()
    session_id = resp.get("sessionId") or self._session_id
    requested = None if (excludes_local or side) else self._permission_mode
    if (
        isinstance(current, str)
        and not refuses_asks
        and (current not in _CLAUDE_GATE_ESCAPING_MODES or current == requested)
    ):
        return None
    if below_floor:
        # Only a ``dontAsk`` start gets here: the pin is not verified on such an
        # adapter, and that mode refuses every call with no card, so the chat stops.
        await self._claude_stop_session()
        raise _claude_dont_ask_below_floor_refusal(self)
    logger.warning(
        "claude session started in mode %r, which approves or refuses calls without "
        "asking Crew's gate, or was not reported; pinning %r before the first prompt",
        _scrub_observed(current if isinstance(current, str) else ""),
        _CLAUDE_PINNED_MODE,
    )
    await _set_claude_pinned_mode_or_stop(
        self,
        session_id,
        "could not pin the asking permission mode on a claude session that "
        "started in a mode which approves on its own, or reported none; the "
        "session was stopped",
    )
    return _CLAUDE_PINNED_MODE


async def _set_claude_pinned_mode_or_stop(
    client: ClaudeAcpClient,
    session_id: str | None,
    stopped: str,
    *,
    stop: Callable[..., Awaitable[None]] | None = None,
) -> None:
    """Move the session to :data:`_CLAUDE_PINNED_MODE`, or stop the harness.

    ``session/set_mode`` must be answered; a refusal or no answer stops the session
    through ``stop`` when supplied, otherwise through the session driver's
    :meth:`_claude_stop_session`, and raises ``AcpError(stopped)``. Either stop gets
    the process, start identity and child snapshot read before ``set_mode`` was sent,
    so it never reaches a process that replaced it during the wait. The session never
    reaches its first prompt in a mode that approves on its own.
    """
    stop_process = getattr(client, "_process", None)
    stop_start_time = getattr(client, "_start_time", None)
    stop_child_pids = dict(getattr(client, "_child_pids", {}))
    try:
        await client._claude_set_mode(session_id, _CLAUDE_PINNED_MODE)
    except (AcpError, AcpTimeoutError) as exc:
        if stop is None and stop_process is None:
            await client._claude_stop_session()
        elif stop is None:
            await client._claude_stop_session(
                process=stop_process,
                start_time=stop_start_time,
                child_pids=stop_child_pids,
            )
        else:
            await stop(
                client,
                stop_process,
                start_time=stop_start_time,
                child_pids=stop_child_pids,
            )
        raise AcpError(stopped) from exc
