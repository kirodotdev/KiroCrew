"""The line of explicit MCP sign-ins on an engine chats share (runtime fabric on).

Loaded only with the ``runtime_fabric`` preview on. An engine runs one explicit sign-in
at a time (``runtime_host_requests.begin_mcp_sign_in``: its link names neither the
session nor the server). Main refuses a second one, and the chat offers it again at its
next turn: with one engine per chat that is the chat's own second server. On, up to 64
chats share the engine, so one chat's sign-in would leave another chat's named server
with no card and nothing that says why.

So a sign-in asked for while another holds the slot (or while a re-attempt is
unanswered) takes the next place in line and starts by itself once the slot is free, in
the order asked. Its session is told that it waits, and which session holds the slot when
one does (:func:`set_waiting_hook`). A place is given up when its session left or its server no
longer waits for a sign-in. When the sign-in that ended was of the same server (its name and
its saved sign-in, :class:`Offer`) and did
not fail, the sessions in line for it are reconnected without a sign-in
(``begin_mcp_reattempt``), as soon as no other sign-in holds the slot: a second ``startOAuth`` reset drops the grant the first one
just got. The engine answers a sign-in at most 60 s in, with its consent page still open;
the sessions in line for that server then wait until its session reports the server
connected or failed (:func:`_until_consented`), and other servers' sign-ins go ahead.

Each function here whose first parameter is ``self`` takes an ``AcpRuntime``.

Instance fields read: ``_answer_tasks``, ``_dead``, ``_mcp_reattempts``, ``_mcp_reports``,
``_mcp_secret_server``, ``_mcp_sign_in``, ``_session_queues``. Written:
``_mcp_sign_in_apart``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, NamedTuple
from weakref import WeakKeyDictionary

from kiro_crew.acp.mcp_session_report import NAME_CAP, sanitize_sink_text

if TYPE_CHECKING:
    from kiro_crew.acp.runtime import AcpRuntime

logger = logging.getLogger("kiro_crew.acp.runtime")

#: ``(session id, server name)``: one sign-in, as ``AcpRuntime._mcp_sign_in`` keys it.
SignIn = tuple[str, str]
#: Told ``(server, the session whose sign-in runs, that sign-in's server)``, the last two
#: ``""`` when a re-attempt is what it waits for.
WaitingHook = Callable[[str, str, str], None]

#: Each engine's line, first to start first, with the queue its session had when it asked:
#: a session that left, or a new one under its id, keeps no place. A session asks only for
#: servers it holds, so the line is bounded by the sessions the engine runs.
_LINES: WeakKeyDictionary[AcpRuntime, dict[SignIn, asyncio.Queue[Any]]] = WeakKeyDictionary()
_HOOKS: WeakKeyDictionary[AcpRuntime, dict[str, WaitingHook]] = WeakKeyDictionary()


class Offer(NamedTuple):
    """What the session that asked for a sign-in knows of the server's saved one."""

    #: The names it is saved under (``mcp_grant_kas.kas_saved_sign_in_names``).
    names: frozenset[str]
    #: Whether the sign-in must keep them apart from the vault, whoever holds them now.
    keep_apart: bool


#: Each engine's sign-ins asked for and not ended yet.
_OFFERS: WeakKeyDictionary[AcpRuntime, dict[SignIn, Offer]] = WeakKeyDictionary()


#: Each engine's places whose server was signed in meanwhile: each is reconnected, never signed
#: in, once the slot is free.
_GRANTED: WeakKeyDictionary[AcpRuntime, dict[SignIn, asyncio.Queue[Any]]] = WeakKeyDictionary()
#: Each engine's answered sign-ins whose consent is still open, by server name.
_OPEN: WeakKeyDictionary[AcpRuntime, dict[str, SignIn]] = WeakKeyDictionary()
#: How often an open consent is looked at, and for how long: past the engine's longest
#: connect (``runtime_host_requests._MCP_SIGN_IN_TIMEOUT``) nobody finishes it any more.
_CONSENT_POLL_SECS = 1.0
_CONSENT_OPEN_SECS = 630.0


def note_offer(self: AcpRuntime, session_id: str, server_name: str, offer: Offer) -> None:
    """Keep *offer* for the sign-in ``begin_mcp_sign_in`` just took, and hold its names
    apart when that sign-in started at once. One in line takes its hold when it starts: a
    hold taken before would outlive the sign-in ahead of it, which ends its own only."""
    offers = _OFFERS.setdefault(self, {})
    for gone in [e for e in offers if e[0] not in self._session_queues]:
        del offers[gone]
    offers[(session_id, server_name)] = offer
    if not in_line(self, session_id, server_name):
        _hold(self, offer)


def _hold(self: AcpRuntime, offer: Offer | None) -> None:
    """Keep *offer*'s names apart for the sign-in that just started, whose task has not run
    yet and takes the hold (``_run_mcp_sign_in``)."""
    secrets = self._mcp_secret_server
    if offer is None or secrets is None:
        return
    if offer.keep_apart or secrets.holds_apart(offer.names):
        self._mcp_sign_in_apart = secrets.keep_apart(offer.names)


def set_waiting_hook(self: AcpRuntime, session_id: str, hook: WaitingHook) -> None:
    """Have *hook* told when a sign-in of *session_id* takes a place behind another."""
    hooks = _HOOKS.setdefault(self, {})
    for gone in [sid for sid in hooks if sid not in self._session_queues]:
        del hooks[gone]
    hooks[session_id] = hook


def in_line(self: AcpRuntime, session_id: str, server_name: str) -> bool:
    """Whether this sign-in waits its turn."""
    entry = (session_id, server_name)
    return entry in _LINES.get(self, {}) or entry in _GRANTED.get(self, {})


def _same_server(self: AcpRuntime, one: SignIn, other: SignIn) -> bool:
    """Whether two sign-ins are of one server: its name, and its saved names where known."""
    offers = _OFFERS.get(self, {})
    a, b = offers.get(one), offers.get(other)
    return one[1] == other[1] and (a is None or b is None or a.names == b.names)


def consent_open(self: AcpRuntime, session_id: str, server_name: str) -> bool:
    """Whether another session's answered sign-in of this server still waits for its person."""
    entry, held = (session_id, server_name), _OPEN.get(self, {}).get(server_name)
    return held is not None and held != entry and _same_server(self, entry, held)


def wait_in_line(self: AcpRuntime, session_id: str, server_name: str) -> bool:
    """Give the sign-in the next place; False when it is refused as main refuses it.

    Asked by ``begin_mcp_sign_in`` while the slot is taken, or the server's consent open. Refused: a session that is
    not registered, and the sign-in that holds the slot now.
    """
    entry = (session_id, server_name)
    queue = self._session_queues.get(session_id)
    if queue is None or self._mcp_sign_in == entry:
        return False
    if in_line(self, *entry):
        return True
    line = _LINES.setdefault(self, {})
    line[entry] = queue
    busy = self._mcp_sign_in or _OPEN.get(self, {}).get(server_name)
    logger.info(
        "MCP sign-in for %s of session %s waits for the one of session %s",
        sanitize_sink_text(server_name, NAME_CAP),
        session_id,
        busy[0] if busy is not None else "<a re-attempt>",
    )
    hook = _HOOKS.get(self, {}).get(session_id)
    if hook is not None:
        try:
            hook(server_name, *(busy or ("", "")))
        except Exception:  # noqa: BLE001 -- a display hook never breaks the runtime
            logger.warning("MCP sign-in waiting hook failed", exc_info=True)
    return True


def slot_freed(self: AcpRuntime, ended: SignIn | None = None, *, signed_in: bool = False) -> None:
    """Start the first sign-in in line that is still wanted.

    *ended*: the sign-in that just left the slot, if one did; *signed_in*: it did not fail.
    """
    offers = _OFFERS.get(self, {})
    line = _LINES.get(self, {})
    if ended is not None:
        open_now = _OPEN.setdefault(self, {})
        if signed_in and not self._dead and _waits_for_sign_in(self, *ended):
            if open_now.get(ended[1]) != ended:
                open_now[ended[1]] = ended
                task = asyncio.ensure_future(_until_consented(self, ended))
                self._answer_tasks.add(task)
                task.add_done_callback(self._answer_tasks.discard)
        else:
            if open_now.get(ended[1]) == ended:
                del open_now[ended[1]]
            if signed_in and not self._dead:
                granted = _GRANTED.setdefault(self, {})
                for entry in [e for e in line if _same_server(self, e, ended)]:
                    offers.pop(entry, None)
                    granted[entry] = line.pop(entry)
            offers.pop(ended, None)
    _reconnect_granted(self)
    if not line:
        return
    if self._dead:
        line.clear()
        return
    while self._mcp_sign_in is None and not self._mcp_reattempts:
        entry = next((e for e in line if not consent_open(self, *e)), None)
        if entry is None:
            return
        offer = offers.get(entry)
        if self._session_queues.get(entry[0]) is line.pop(entry):
            if _waits_for_sign_in(self, *entry) and self.begin_mcp_sign_in(*entry):
                _hold(self, offer)
                continue
        offers.pop(entry, None)


def _reconnect_granted(self: AcpRuntime) -> None:
    """Reconnect the sessions whose server another session signed in to, once the slot is free."""
    granted = _GRANTED.get(self, {})
    if self._mcp_sign_in is not None or self._dead:
        return
    while granted:
        entry, queue = granted.popitem()
        if self._session_queues.get(entry[0]) is queue and _waits_for_sign_in(self, *entry):
            self.begin_mcp_reattempt(*entry)


async def _until_consented(self: AcpRuntime, ended: SignIn) -> None:
    """Settle the line for *ended*'s server once its session reports it connected or
    failed, leaves, or :data:`_CONSENT_OPEN_SECS` pass."""
    loop, queue = asyncio.get_running_loop(), self._session_queues.get(ended[0])
    deadline = loop.time() + _CONSENT_OPEN_SECS
    while _waits_for_sign_in(self, *ended):
        await asyncio.sleep(_CONSENT_POLL_SECS)
        if self._dead or _OPEN.get(self, {}).get(ended[1]) != ended:
            return
        if self._session_queues.get(ended[0]) is not queue or loop.time() >= deadline:
            break
    slot_freed(self, ended, signed_in=_listed(self, *ended, "ready"))


def _waits_for_sign_in(self: AcpRuntime, session_id: str, server_name: str) -> bool:
    return _listed(self, session_id, server_name, "awaiting_auth")


def _listed(self: AcpRuntime, session_id: str, server_name: str, bucket: str) -> bool:
    """Whether the session's own MCP report has the server in *bucket*."""
    report = self._mcp_reports().get(session_id)
    names = (report.payload() or {}).get(bucket) if report is not None else None
    return sanitize_sink_text(server_name, NAME_CAP) in (names or ())


__all__ = [
    "Offer",
    "consent_open",
    "in_line",
    "note_offer",
    "set_waiting_hook",
    "slot_freed",
    "wait_in_line",
]
