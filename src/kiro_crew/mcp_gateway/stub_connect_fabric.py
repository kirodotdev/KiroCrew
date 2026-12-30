"""An engine's connect to a server that gatewayd restarts under. Switch-on code only.

A gateway restarts gatewayd to apply a change of the servers it routes, at any moment,
so also while an engine connects a server through its stub: ``initialize``, then the
lists. A connect that fails is final, because the engine never starts that server again
for the session. So the stub gives the engine no error the restart alone caused:

* a gatewayd that stops before it admitted the stub closes the connection with no
  verdict, and the stub registers with the next one (:func:`hold_connect`);
* a list the old gatewayd took and never answered changes nothing, so it is sent once
  more to the next one (:class:`ConnectSession`, :func:`resend_lists`). An unanswered
  ``initialize`` already is (``stub_link._replay_initialize``).

And a stub whose engine is gone ends, and does not wait for the next gatewayd
(:meth:`ConnectSession.next_line`).

The daemon's half is ``http_front_stop.leaves_to_next_daemon``. A member of the stub's
module family that the facade does not mirror: it reads the owners' names on their
modules at call time, so a patch through ``mcp_gateway.stub`` reaches it.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any, Awaitable, Callable, NamedTuple, Optional

from kiro_crew.mcp_gateway import stub_bridge, stub_link
from kiro_crew.mcp_gateway.shutdown_budget import COPY_SCOPE_STOPS_SECS, TOTAL_SHUTDOWN_BUDGET_SECS

#: The list requests an engine's connect sends. They change nothing in a server, so one
#: that was forwarded and never answered is safe to send again.
CONNECT_LISTS = frozenset(
    {"tools/list", "prompts/list", "resources/list", "resources/templates/list"}
)
#: Every request an engine's connect sends.
CONNECT_METHODS = CONNECT_LISTS | {"initialize"}

#: How long :func:`hold_connect` waits for the next gatewayd: the longest a clean stop
#: may take (its drain included) plus a cold start. 35 s, so an engine's 60 s connect
#: timeout still leaves time for the per-session start that follows a spent hold.
CONNECT_HOLD_SECS = (
    TOTAL_SHUTDOWN_BUDGET_SECS + COPY_SCOPE_STOPS_SECS + stub_link._SUPERVISOR_COLD_START_SECS
)
#: What a stub keeps of its unanswered lists: a connect sends about four small ones. One
#: past either bound is forwarded and not kept, so a lost connection fails it as any call.
LISTS_KEPT_MAX = 64
LISTS_KEPT_BYTES_MAX = 1 << 20
_HOLD_BACKOFF_START_SECS = 0.25
_HOLD_BACKOFF_MAX_SECS = 1.0


class Held(NamedTuple):
    """The next gatewayd's connection and its admission verdict."""

    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    stub_uuid: str
    registered: dict
    outcome: str
    verdict: Optional[dict]


async def hold_connect(
    socket_path: str,
    payload: dict,
    stop_event: asyncio.Event,
    *,
    poolable: bool,
    server: str,
    pool_label: str,
    read_launch: Optional[Callable[[], Awaitable[dict[str, str]]]] = None,
) -> Optional[Held]:
    """Register with the gatewayd that replaces the one that stopped, and be admitted.

    ``None`` when :data:`CONNECT_HOLD_SECS` passed with no gatewayd that answers, when
    *stop_event* is set, or when the next one cannot serve this stub (another code
    generation, a missing capability, a caller it refuses). The bound covers reaching
    a gatewayd; the wait in its spawn queue has the budget every connect has there.
    *read_launch* is ``stub_link._reconnect``'s: every attempt registers the launch the
    server has now, since an edit of its env is what restarts the daemon.
    """
    deadline = stub_link._reconnect_now() + CONNECT_HOLD_SECS
    delay = _HOLD_BACKOFF_START_SECS
    stub_bridge.logger.info(
        "stub connect: gatewayd stopped before it admitted us; holding pool=%s", pool_label
    )
    while await stub_link._reconnect_wait(stop_event, delay):
        if stub_link._reconnect_now() >= deadline:
            stub_bridge.logger.warning(
                "stub connect: no gatewayd within %.0fs pool=%s", CONNECT_HOLD_SECS, pool_label
            )
            return None
        delay = min(delay * 2, _HOLD_BACKOFF_MAX_SECS)
        if read_launch is not None:
            try:
                payload = {**payload, **await read_launch()}
            except Exception as exc:  # noqa: BLE001 - the launch it has may still be right
                stub_bridge.logger.warning("stub connect: keeping the previous launch (%s)", exc)
        # A new handle per attempt, for the reason ``stub_link._reconnect`` mints one.
        attempt = {**payload, "stub_uuid": str(uuid.uuid4())}
        try:
            reader, writer, stub_uuid, registered = await asyncio.wait_for(
                stub_link.handshake(socket_path, attempt),
                timeout=stub_link._HANDSHAKE_TIMEOUT_SECS,
            )
        except stub_link.StaleGenerationError as exc:
            stub_bridge.logger.warning("stub connect: %s pool=%s", exc.reason, pool_label)
            return None
        except (asyncio.TimeoutError, stub_link.FallbackRequestedError) as exc:
            if getattr(exc, "reject_class", None) is not None:
                stub_bridge.logger.warning("stub connect: %s pool=%s", exc, pool_label)
                return None
            continue
        raw = registered.get("capabilities")
        caps = raw if isinstance(raw, list) else []
        if stub_link.must_degrade_unshareable(poolable, caps) or (
            stub_link.must_degrade_nonce_blind(server, poolable, caps)
        ):
            await stub_bridge._safe_close(writer)
            return None
        if "ensure_backend" not in caps:
            return Held(reader, writer, stub_uuid, registered, stub_link._ADMIT_READY, None)
        outcome, verdict = await stub_link._ensure_backend_admitted(
            reader,
            writer,
            queue_aware="spawn_queue" in caps,
            total_budget_secs=stub_link._SPAWN_QUEUE_WAIT_BUDGET_SECS,
        )
        if outcome == stub_link._ADMIT_CLOSED:
            await stub_bridge._safe_close(writer)
            continue
        return Held(reader, writer, stub_uuid, registered, outcome, verdict)
    return None


class ConnectSession(stub_bridge.StubSession):
    """A :class:`StubSession` that keeps each forwarded list until it is answered, and
    sets *stop*, the stub's own stop, once the engine closed its input."""

    def __init__(self, stop: asyncio.Event) -> None:
        super().__init__()
        self._stop = stop
        #: Request id -> the line of a list forwarded and not yet answered.
        self.unanswered_lists: dict[Any, bytes] = {}
        #: Ids the last reconnect sent again: each list is sent again once.
        self.resent: set[Any] = set()

    async def next_line(self) -> bytes:
        """The engine's next line. Its end of input ends the stub, whoever reads it.

        The end is read once. A gateway's stop ends gatewayd and the engine together, so
        the reader can be a bridge that already names the lost connection as its ending,
        or the drain beside a reconnect: either way the reconnect would go on for its
        whole budget, for an engine that is gone.
        """
        line = await super().next_line()
        if not line:
            self._stop.set()
        return line

    def note_outbound(self, line: bytes, msg: dict) -> None:
        super().note_outbound(line, msg)
        method, params = msg.get("method"), msg.get("params")
        if method in CONNECT_LISTS and isinstance(msg.get("id"), (str, int)):
            kept = self.unanswered_lists
            size = sum(map(len, kept.values())) + len(line)
            if len(kept) < LISTS_KEPT_MAX and size <= LISTS_KEPT_BYTES_MAX:
                kept[msg["id"]] = line
        elif method == "notifications/cancelled" and isinstance(params, dict):
            if isinstance(params.get("requestId"), (str, int)):
                self.unanswered_lists.pop(params["requestId"], None)

    def granted_tools_list_line(self, line: bytes, msg: dict) -> bytes:
        """Every answer passes here on its way to the engine, so its list is done."""
        if isinstance(msg.get("id"), (str, int)):
            self.unanswered_lists.pop(msg["id"], None)
        return super().granted_tools_list_line(line, msg)


def resend_lists(session: stub_bridge.StubSession, abandoned: list) -> list:
    """Put *session*'s unanswered lists back in front of its stream; the ids still to fail.

    *abandoned* is what the lost connection left unanswered. A list goes back once, and
    the reconnect's own grace for a queued call then bounds it. Not after a silent
    gatewayd (``peer_dead``): that wait has already spent the same grace.
    """
    if not isinstance(session, ConnectSession):
        return abandoned
    lists, session.unanswered_lists = session.unanswered_lists, {}
    resent, session.resent = session.resent, set()
    if session.reason == "peer_dead" or session.captured_init is None:
        return abandoned
    again = [i for i in abandoned if i in lists and i not in resent]
    session.resent.update(again)
    session.push_front([lists[i] for i in again])
    return [i for i in abandoned if i not in again]
