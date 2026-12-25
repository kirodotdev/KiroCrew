"""A shared-runtime session's warm-pool claim and the per-turn re-push of it.

Each function here whose first parameter is ``self`` is an ``AcpSessionProvider``
method: the class binds it by name, so it reads and writes the provider's own
state on the instance, and a patch of the method on the class or on an instance
reaches every caller. The claim helpers are read off ``acp.session_provider`` at
call time, so a patch of them there reaches these methods.

Instance fields written: ``_channel_id``, ``_session_crew_agent``, ``_session_key``;
``picked_model``, ``_model`` and ``model_pin_refused`` are properties on the handle's fields.

Instance fields read: ``_channel_id``, ``_handle``, ``_runtime``, ``_session_key``.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from kiro_crew import kas_registry_loopback
from kiro_crew.mcp_gateway.runtime_confinement import confinement_mode

if TYPE_CHECKING:
    from kiro_crew.acp.session_handle import WatchdogSettings
    from kiro_crew.acp.session_provider import AcpSessionProvider
    from kiro_crew.mcp_gateway.claim import RekeyHandoff


def rekey(
    self: AcpSessionProvider,
    session_key: str,
    channel_id: str | None = None,
    crew_agent: str = "",
    watchdog: WatchdogSettings | None = None,
) -> RekeyHandoff:
    """Re-key for a different session on warm-pool claim (parity with
    AcpClient.rekey, whose return value this shares).
    session_allocation_parts/get_or_create.py calls
    provider.client.rekey(...) on claim; when the pooled provider is
    kiro-shared, provider.client is THIS class, so a missing rekey() would
    AttributeError on claim. Stores
    the correlation keys and refreshes runtime activity so the just-claimed
    process is not idle-reaped.

    ``crew_agent`` is the claiming session's canonical crew identity: the
    pooled runtime was spawned before any crew claimed it, so both the
    runtime default (future sessions, e.g. new_conversation) and the live
    handle's watchdog snapshot are rebound here — the identity travels
    with the session, not the pool key. Empty means "no crew" and rebinds
    to the globals, so a recycled runtime never carries a previous crew's
    windows. ``watchdog`` is the pre-resolved snapshot from the async
    caller (resolved off-loop); None makes rebind load it synchronously."""
    from kiro_crew.acp import session_provider as _sp

    self._session_key = session_key
    self._channel_id = channel_id
    self._runtime._crew_agent = crew_agent
    # This session's own identity too: new_conversation passes it, so a pooled
    # provider built before the claim must not keep the empty one it was made with.
    self._session_crew_agent = crew_agent
    self._handle.rebind_watchdog(crew_agent, settings=watchdog)
    self._handle.bind_session_key(session_key)
    self._runtime._last_activity = time.monotonic()
    # Parity with AcpClient.rekey: the handle's prompt stats describe the
    # session this runtime served BEFORE the handoff; leaking them lets
    # check_context_usage() compact the new, empty session.
    self._handle.last_prompt_stats.reset_context_state()
    # Credits held between turns belong to the session served before the
    # claim; the claiming session's first turn must not bill them.
    self._handle._between_turn_credits = 0.0
    # Claim-push: re-target this session's MCP stub connections under the
    # shared runtime's PID to the claiming session (see AcpClient.rekey for
    # the rationale). No-ops without a gateway socket.
    #
    # Named by the handle's stub token, so the claim reaches THIS session's
    # stubs and leaves every sibling session on the same runtime alone — a
    # subagent's stubs must not be re-pointed at the slot that claimed the
    # runtime. Empty (the gateway injected no stubs, or an older session)
    # falls back to the PID-wide re-target this always did.
    #
    # The registry loopback site claims the children it relays to as this chat
    # from here on: the new key and the new channel move together.
    kas_registry_loopback.name_channel(getattr(self._handle, "stub_session_token", ""), channel_id)
    # No claim from a process with MCP switched off: no stub of it ever registers.
    claim_task = None
    if not _starts_no_mcp_server(self):
        claim_task = _sp.schedule_claim(
            self._runtime._mcp_gateway_socket,
            self._runtime.pid,
            session_key,
            channel_id,
            getattr(self._handle, "stub_session_token", ""),
            str(getattr(self._handle, "_bound_cwd", "") or self._runtime._work_dir),
            acp_backend=getattr(self._runtime, "_acp_backend", ""),
            sandbox_mode=confinement_mode(self._runtime),
        )
    # Re-point this session's SIGNED token mapping at the claiming session, for
    # the reason AcpClient.rekey states: the token survives the rekey so the
    # file is what moves. It matters more here — this runtime hosts several
    # sessions at once, so the mapping is the only channel that can tell them
    # apart without a daemon. Offloads its own file I/O.
    publication = _sp.schedule_session_token_publish(
        getattr(self._handle, "stub_session_token", ""), session_key
    )
    return claim_task, publication


def _read_picked_model(self: AcpSessionProvider) -> str:
    return self._handle.picked_model


def _write_picked_model(self: AcpSessionProvider, value: str) -> None:
    self._handle.picked_model = value


#: The handle's pick, so a claim's write lands on it and never shadows it.
picked_model = property(_read_picked_model, _write_picked_model)


def _write_model_pin_refused(self: AcpSessionProvider, value: str) -> None:
    self._handle.model_pin_refused = value


def _write_model(self: AcpSessionProvider, value: str) -> None:
    self._handle._model = value


#: Current model name (AcpClient-compatible attribute).
_model = property(lambda self: self._handle.model, _write_model)

#: The model a non-strict push was refused on, read from the handle; a refusal decided above it is written there.
model_pin_refused = property(lambda self: self._handle.model_pin_refused, _write_model_pin_refused)

#: The bare model a pair pin landed as, read from the handle.
model_pin_partial = property(lambda self: self._handle.model_pin_partial)


def reclaim(self: AcpSessionProvider) -> None:
    """Re-push this session's claim (parity with AcpClient.reclaim).

    The shared runtime makes this the case that matters: its stubs belong to
    several sessions at once, so the claim must name THIS session's token —
    and after a gatewayd respawn every one of those tokens is unbound, which
    gatewayd refuses rather than resolving from the shared process tree.
    Called at the start of every turn by the shared identity publisher.
    Sends nothing from a process with MCP switched off, whose sessions start no
    stub for a claim to name.
    """
    from kiro_crew.acp import session_provider as _sp

    token = getattr(self._handle, "stub_session_token", "")
    if not token or _starts_no_mcp_server(self):
        return
    _sp.schedule_claim(
        self._runtime._mcp_gateway_socket,
        self._runtime.pid,
        self._session_key,
        self._channel_id,
        token,
        str(getattr(self._handle, "_bound_cwd", "") or self._runtime._work_dir),
        acp_backend=getattr(self._runtime, "_acp_backend", ""),
        sandbox_mode=confinement_mode(self._runtime),
    )


def _starts_no_mcp_server(provider: AcpSessionProvider) -> bool:
    """Whether *provider*'s runtime process switched MCP off (a KAS spawn for a tool-less agent).

    Such a process starts no server for any session on it, so no stub ever
    registers to read a claim and gatewayd could only answer ``claim-noop``.
    ``is True`` because a test double's attribute may be any object.
    """
    return getattr(provider._runtime, "_mcp_switched_off", False) is True
