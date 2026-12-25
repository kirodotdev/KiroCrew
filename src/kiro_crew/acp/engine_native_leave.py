"""A chat on a shared KAS engine whose agent now has the engine start MCP servers itself.

Fabric-only: the re-injection (``acp.session_provider_mcp_reinject``) calls it with the
``runtime_fabric`` switch on. A placement keeps a session with engine-started servers
off a shared engine (``fabric_session_verdict``, ``session_engine_native``), because
those servers have no session scope and two chats would drive one process. A config
change can turn a chat already on a shared engine into such a session. Only that one
fact is read again, before anything is closed:

* no: main's re-injection, unchanged.
* yes, and the session holds no live work: it leaves. The resident copy is closed with
  its record kept and the turn ends in :class:`EngineNativeLeave`, which the dashboard
  and cron recover as a lost session: the provider is reset, its lease returned, and the
  next start finds the same answer, so it opens an engine of its own and loads the same id.
* yes, with live work a reset would end, or on a surface that does not re-run a turn
  whose session was lost: main's re-injection on the same engine, so what the change
  takes away is gone in this very turn, with the engine's own servers held back
  (:func:`deferred`). They start at the session's next placement.

A close the engine does not answer leaves the session possibly resident, and KAS refuses
a prompt for a session another engine holds. The turn is then refused with the change
still pending, as main refuses one it could not apply, and nothing is loaded elsewhere.
A start that finds such a close still unanswered goes back to that engine although the
fact now refuses a shared one, with the engine's servers held back
(``providers.chat_share_fabric``, :func:`hold_back`). A change it meets there is applied
in place; once a close is answered, the next start opens an engine of its own.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, cast

from kiro_crew.acp.client import AcpError
from kiro_crew.fabric_session_verdict import ENGINE_NATIVE_LEAVE, Tri, read_engine_native

if TYPE_CHECKING:
    from kiro_crew.acp.session_provider import AcpSessionProvider
    from kiro_crew.runtime_ownership_leases_fabric import FabricRuntimeOwnership

logger = logging.getLogger("kiro_crew.acp.session_provider")

#: The harness attribute naming the session keys whose engine-started servers are held
#: back. The harness object is one engine's, so the mark ends with the engine; a placement
#: on the same engine again sets it anew (:func:`hold_back`).
_DEFERRED_ATTR = "_engine_native_deferred"


#: The shareable origins (``messaging.link.telemetry_channel_of``) that re-run a turn whose
#: session was lost. A workflow step or a consolidation would fail on it instead.
_RECOVERING_ORIGINS = frozenset({"dashboard", "cron"})


class EngineNativeLeave(AcpError):
    """The session left its shared engine on purpose; its next start has its own.

    ``session_unknown`` routes it down the surface's lost-session recovery.
    ``session_lost_reason`` tells the dashboard's that nothing was lost, so the turn's
    one retry stays unspent.
    """

    session_lost_reason = ENGINE_NATIVE_LEAVE

    def __init__(self) -> None:
        super().__init__(
            "This chat's agent now starts MCP servers from its settings files, so the "
            "chat moves to an engine of its own."
        )
        self.session_unknown = True


def deferred(harness: Any, session_key: str) -> bool:
    """Whether *session_key*'s engine-started servers are held back on *harness*'s engine."""
    return session_key in getattr(harness, "__dict__", {}).get(_DEFERRED_ATTR, ())


def _defer(harness: Any, session_key: str, on: bool) -> None:
    held = harness.__dict__.setdefault(_DEFERRED_ATTR, set())
    held.add(session_key) if on else held.discard(session_key)


def hold_back(runtime: Any, session_key: str, on: bool) -> None:
    """Set at a placement on *runtime*, before the session is projected: whether the engine's
    own servers are held back for *session_key* there."""
    if on or deferred(getattr(runtime, "_harness", None), session_key):
        _defer(runtime._harness, session_key, on)


async def _must_stay(session_key: str) -> bool:
    """Whether leaving would cost the session its turn or work it holds
    (``session_hibernate.holds_live_work``, the gateway's answer). Nobody to ask, or a
    failed answer, counts as live work."""
    from kiro_crew.messaging.link import telemetry_channel_of
    from kiro_crew.runtime_ownership import table

    if telemetry_channel_of(session_key) not in _RECOVERING_ORIGINS:
        return True
    try:
        ask = cast("FabricRuntimeOwnership", table()).live_work
        return True if ask is None else await ask(session_key)
    except Exception:  # noqa: BLE001 - unreadable keeps the session, as the idle sweep does
        logger.warning("live work of %s is unreadable; it stays", session_key, exc_info=True)
        return True


async def settle_engine_native(self: AcpSessionProvider, agent: str | None) -> None:
    """Read the fact for *self*'s session again and leave, hold back or do nothing.

    Called with the re-injection's mark already spent and nothing closed. Every way out
    but the leave sets the mark again: a cancel, and a close that went unanswered.
    """
    key = self._session_key or ""
    runtime = self._runtime
    if not key or getattr(self, "_shared_runtime", False) is not True:
        return  # an engine of its own starts what it likes, as on main
    old = self._handle
    try:
        native = await asyncio.to_thread(
            read_engine_native,
            key,
            runtime.acp_backend,
            agent or "",
            old._bound_cwd or getattr(runtime, "_work_dir", None),
        )
        if native is Tri.NO:
            _defer(runtime._harness, key, False)
            return
        # Held back already with an earlier close still unanswered: a chat a start brought
        # back here. Asking to leave again would refuse each of its turns that carries a
        # change, so it applies the change in place and leaves at a later start.
        stuck = deferred(runtime._harness, key) and old.session_id in runtime._unconfirmed_teardowns
        # The last thing asked before the close, with no await between: work that
        # arrives later finds the session closed, never closes under it.
        if stuck or await _must_stay(key):
            _defer(runtime._harness, key, True)
            logger.info(
                "session %s: engine_native_deferred: its agent starts MCP servers from its "
                "settings files; held back until the session's next start",
                old.session_id,
            )
            return
        await _leave(self, old, key)
    except EngineNativeLeave:
        raise
    except BaseException:
        self._mcp_reinject_pending = True
        raise


async def _leave(self: AcpSessionProvider, old: Any, key: str) -> None:
    from kiro_crew.acp.session_provider_shared import close_after_unconfirmed_close

    runtime = self._runtime
    sid = old.session_id
    # A later turn on this provider loads whatever it composes: this copy is closed.
    old.mcp_projection_fingerprint = ""
    with runtime.keep_record_on_teardown(sid):
        closed = await runtime.evict_session(sid)
    if closed:
        logger.info("session %s: %s: the chat leaves its shared engine", sid, ENGINE_NATIVE_LEAVE)
        raise EngineNativeLeave()
    close_after_unconfirmed_close(runtime, key, sid)
    logger.warning(
        "session %s: %s: its close went unanswered; the change stays pending",
        sid,
        ENGINE_NATIVE_LEAVE,
    )
    raise AcpError(
        "The MCP change could not be applied to this chat yet; "
        "send again, or restart the session to apply it."
    )


__all__ = ["EngineNativeLeave", "deferred", "hold_back", "settle_engine_native"]
