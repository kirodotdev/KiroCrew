"""MCP resource subscriptions a session keeps after its kiro-cli exits.

``rfc-mcp-resource-subscriptions.md`` §4.1-§4.4, the holder limits of §4.6 and
§4.7. :class:`ResourceSubscriptionService` owns one
:class:`~kiro_crew.mcp_gateway.resource_holder.ResourceHolder` per (session,
server) with at least one subscription, the durable record of every one of them
(:mod:`~kiro_crew.mcp_gateway.resource_subscription_store`), and the two caps:
:data:`MAX_SUBSCRIPTIONS_PER_SESSION` and
``mcp_gateway.resource_subscriptions.max_pinned_backends``.

What a holder observes leaves as a :class:`ResourceEvent` through an
:data:`EventSink`: one ``updated`` per ``notifications/resources/updated``, one
``may_have_changed`` per URI after any gap, and ``paused`` with the reason. A
sink is called from the holder's read loop, so it must return at once;
:class:`RecordingSink` is the test double. Turning events into wakes is Phase 3
(:mod:`kiro_crew.dashboard.resource_wakes`, whose dispatcher's ``handle`` is the
sink the broker installs) and not here.

Everything is behind ``mcp_gateway.resource_subscriptions.enabled``: off, a
subscribe is refused and stored subscriptions are not resumed, but removal on
session close still applies, so a session closed while the switch was off does
not keep a record that comes back when it is turned on.

This module stays the import path and the patch surface over two owners:
:mod:`~kiro_crew.mcp_gateway.resource_subscriptions_budgets` (how long each call may
take) and :mod:`~kiro_crew.mcp_gateway.resource_subscriptions_retire` (the process's
active service and retiring a session through it).
"""

from __future__ import annotations

import asyncio
import importlib as _importlib
import inspect
import logging
import sys as _sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import (
    TYPE_CHECKING,
    Any,
    Awaitable,
    Callable,
    Iterable,
    Optional,
    Protocol,
    TypeVar,
)

from kiro_crew import _facade_mirror
from kiro_crew.mcp_gateway.backend_leases import RESOURCE_URI_MAX_LEN
from kiro_crew.mcp_gateway.backend_wire import _log_safe_identifier, _tool_call_error_text
from kiro_crew.mcp_gateway.pool import PoolKey
from kiro_crew.mcp_gateway.resource_holder import (
    HANDSHAKE_TIMEOUT_SECS,
    PAUSED_NOT_SUBSCRIBABLE,
    PING_INTERVAL_SECS,
    RECONNECT_DELAY_SECS,
    HolderNotLive,
    HolderPaused,
    HolderSpec,
    ResourceHolder,
    describe_session,
    hold_text,
)
from kiro_crew.mcp_gateway.resource_holder_http import RemoteEntry
from kiro_crew.mcp_gateway.resource_subscription_store import (
    STORE_DIR_LEAF,
    STORE_LEAF,
    HolderRecord,
    ResourceSubscriptionStore,
    StoreUnreadable,
    SubscriptionMeta,
)
from kiro_crew.mcp_gateway.resource_subscriptions_budgets import (  # noqa: F401 - facade re-exports
    _LATE_HOLDER_CLOSES,
    BUDGET_MARGIN_SECS,
    HOLDER_CALL_FLOOR_SECS,
    SUBSCRIBE_BUDGET_SECS,
    SUBSCRIBE_COMMIT_RESERVE_SECS,
    UNSUBSCRIBE_BUDGET_SECS,
    _Budget,
    _holder_call_within,
    _holder_failure,
    _locked_within,
)
from kiro_crew.mcp_gateway.resource_subscriptions_retire import (  # noqa: F401 - facade re-exports
    _LATE_RETIRES,
    RETIRE_WAIT_SECS,
    _log_late_retire_failure,
    active_service,
    retire_session,
    retire_sessions_with_stems,
    retire_within_bound,
    set_active_service,
    start_active_service,
    stop_active_service,
)

logger = logging.getLogger(__name__)

#: §4.6: subscriptions one session may hold, across all its servers. A URI
#: whose re-subscribe was refused still counts: it is the session's until removed.
MAX_SUBSCRIPTIONS_PER_SESSION = 20
#: §4.11: how often a dormant remote record is asked again whether its session
#: admits it (its session's provider may come up after the restore).
REVIVE_INTERVAL_SECS = 30.0
#: The longest one stored remote record's restore check may take (a stalled
#: checkout): it then stays dormant and the reviver asks again.
RESTORE_CHECK_SECS = 10.0

#: Sessions whose records could not be removed from the store when they closed
#: (§4.7). Process-wide, so a broker restart's new service sees them: a start
#: removes them again before restoring anything, and restores none of their
#: records while that still fails.
_UNRETIRED: set[str] = set()

EVENT_UPDATED = "updated"
EVENT_MAY_HAVE_CHANGED = "may_have_changed"
EVENT_PAUSED = "paused"
EVENT_REMOVED = "removed"


def _log_safe_exc_info(
    exc: BaseException,
) -> tuple[type[BaseException], BaseException, Optional[TracebackType]]:
    """A traceback whose exception text is safe for a gateway log."""
    safe_text = _tool_call_error_text({"error": str(exc)}) or "?"
    safe_exc = RuntimeError(f"{type(exc).__name__}: {safe_text}")
    return type(safe_exc), safe_exc, exc.__traceback__


@dataclass(frozen=True)
class ResourceEvent:
    """One thing a holder observed for one (session, server, uri)."""

    kind: str
    session_key: str
    server: str
    uri: str
    #: Why, for ``paused``; empty otherwise.
    reason: str = ""
    #: For ``paused``, whether this event posts the pause notice. A holder pause
    #: emits one event per URI and sets it only on the first, so it posts one notice.
    notify: bool = True
    #: For ``updated``: the message text a server that declared
    #: ``resource_holder.DELTA_TEXT_CAPABILITY`` sent with it; empty otherwise.
    text: str = ""


#: Receives every :class:`ResourceEvent`. Called from a holder's read loop: it
#: must not block and must not await.
EventSink = Callable[[ResourceEvent], None]
#: Start-time question "did the user close this session?". Async when the
#: answer needs a disk read, which must stay off the event loop.
SessionClosedCheck = Callable[[str], "bool | Awaitable[bool]"]


class RecordingSink:
    """Test double for :data:`EventSink`: keeps every event, in order."""

    def __init__(self) -> None:
        self.events: list[ResourceEvent] = []

    def __call__(self, event: ResourceEvent) -> None:
        self.events.append(event)

    def of(self, kind: str, uri: Optional[str] = None) -> list[ResourceEvent]:
        return [e for e in self.events if e.kind == kind and (uri is None or e.uri == uri)]


#: :attr:`SubscribeRefused.code` values: the refusals of RFC §4.9.3 this service
#: decides, plus two about the gateway or the store rather than the subscribe.
REFUSED_DISABLED = "disabled"
REFUSED_SERVER_NOT_ATTACHED = "server_not_attached"
REFUSED_NOT_SUBSCRIBABLE = PAUSED_NOT_SUBSCRIBABLE
REFUSED_SESSION_LIMIT = "session_limit"
REFUSED_PINNED_BACKENDS = "pinned_backends"
REFUSED_URI_TOO_LONG = "uri_too_long"
REFUSED_GATEWAY_UNAVAILABLE = "gateway_unavailable"
REFUSED_STORE_UNAVAILABLE = "store_unavailable"
#: §4.11: a url entry the remote holder does not speak, the remote switch off,
#: and a url entry no edition sign-in provider serves.
REFUSED_TRANSPORT_UNSUPPORTED = "transport_unsupported"
REFUSED_REMOTE_DISABLED = "remote_disabled"
REFUSED_NOT_SIGNED_IN = "not_signed_in"
#: RFC mcp-events §7: a rule that denies a server's tools denies its subscriptions.
REFUSED_DENIED = "denied"


class SubscribeRefused(Exception):
    """A subscribe was not attempted; the message says why and ``code`` names it."""

    def __init__(self, reason: str, code: str = REFUSED_GATEWAY_UNAVAILABLE) -> None:
        super().__init__(reason)
        self.code = code


_NO_BROKER = "no MCP server is routed through the gateway now; it resumes when the gateway starts"

#: §4.11: a session's url entry for a server, ``None`` when that server is not one.
RemoteEntryLookup = Callable[[str, str], Awaitable[Optional[RemoteEntry]]]


def _tools_denied_reason(server: str) -> str:
    return (
        f"{server!r} has tools switched off for this session, and a rule that denies "
        "a server's tools denies its subscriptions"
    )


def new_subscription_id() -> str:
    """A fresh id a session names one subscription by (§4.9.3)."""
    return "rsub_" + uuid.uuid4().hex[:16]


class Settings(Protocol):
    """What the service reads from ``mcp_gateway.resource_subscriptions``."""

    enabled: bool
    max_pinned_backends: int


def _remote_enabled(settings: Settings) -> bool:
    """``remote_enabled`` (§4.11); a settings object without the key has it off."""
    return getattr(settings, "remote_enabled", False) is True


_REMOTE_OFF = (
    "subscriptions on remote servers are off " "(mcp_gateway.resource_subscriptions.remote_enabled)"
)
_REMOTE_NOT_YET = (
    "subscriptions on remote servers were turned on after the gateway started "
    "(mcp_gateway.resource_subscriptions.remote_enabled takes effect after a restart)"
)


def _refusal_for_pause(code: str) -> str:
    """The subscribe refusal for a holder that paused before it was ready: a sign-in
    the server refused answers ``not_signed_in``, as a live subscribe does."""
    from kiro_crew.mcp_gateway.resource_holder_http import PAUSED_SIGN_IN_REQUIRED

    if code == PAUSED_SIGN_IN_REQUIRED:
        return REFUSED_NOT_SIGNED_IN
    return code or REFUSED_GATEWAY_UNAVAILABLE


def pin_id(record: HolderRecord) -> str:
    """The backend a holder for *record* keeps resident (§4.6).

    Holders on one pool key share one backend, so they pin it once. A stub the
    daemon served privately -- no ``poolable``, or a hazard retreat -- means the
    holder gets a backend of its own as well. Remote holders on one url share
    one upstream session (§4.11.3), which counts once.
    """
    if record.remote:
        from kiro_crew.mcp_gateway.resource_holder_http import link_key

        return "remote:" + link_key(record.url, record.sign_in)
    if not record.private_backend and record.register.get("poolable") is True:
        try:
            return "pool:" + PoolKey.from_register(record.register).stable_hash()
        except ValueError:
            pass
    return f"private:{record.session_key}\x00{record.server}"


def _unshared(record: HolderRecord) -> HolderRecord:
    """*record* registering for a backend of its own, as it must while sharing is off.

    A stored register keeps the ``poolable`` its stub carried at subscribe time,
    and the daemon pools whatever register asks for it, so replaying it would
    share a backend the operator has since stopped sharing.
    """
    if record.remote or "poolable" not in record.register:
        return record
    unshared = _copy_record(record)
    unshared.register.pop("poolable", None)
    return unshared


def default_store() -> ResourceSubscriptionStore:
    from kiro_crew.config.paths import data_home  # config imports stay call-time

    return ResourceSubscriptionStore(data_home() / STORE_DIR_LEAF / STORE_LEAF)


def _copy_record(record: HolderRecord) -> HolderRecord:
    copied = HolderRecord.from_json(record.to_json())
    if copied is None:  # pragma: no cover - HolderRecord always serializes to its own schema
        raise ValueError("could not copy a resource subscription record")
    copied.dormant_reason = record.dormant_reason
    return copied


_MutationResult = TypeVar("_MutationResult")


async def _finish_mutation(mutation: Awaitable[_MutationResult]) -> _MutationResult:
    """Finish *mutation* before delivering any caller cancellation.

    A store write runs in a thread and cannot be cancelled. The mutation includes
    the memory publish or compensation paired with that write, so every repeated
    cancellation waits until both sides agree and then reaches the caller.
    """
    task = asyncio.ensure_future(mutation)
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    if cancelled:
        if not task.cancelled():
            task.exception()
        raise asyncio.CancelledError
    return task.result()


class _Listener:
    """Routes one holder's reports to the service, ignoring a superseded holder."""

    def __init__(self, service: "ResourceSubscriptionService", key: tuple[str, str]) -> None:
        self._service = service
        self._key = key
        self.holder: Optional[ResourceHolder] = None

    def _current(self) -> bool:
        return self.holder is not None and self._service._holders.get(self._key) is self.holder

    def on_update(self, uri: str, text: str = "") -> None:
        if self._current():
            self._service._event_arrived(EVENT_UPDATED, self._key, uri, text=text)

    def on_gap(self, uris: list[str]) -> None:
        if self._current():
            for uri in uris:
                self._service._event_arrived(EVENT_MAY_HAVE_CHANGED, self._key, uri)

    async def on_paused(self, reason: str, uris: list[str]) -> bool:
        if not self._current() or self.holder is None:
            return False
        return await self._service._holder_paused(self._key, reason, uris, holder=self.holder)

    async def on_refused(self, uri: str, reason: str) -> bool:
        if not self._current() or self.holder is None:
            return False
        return await self._service._uri_refused(self._key, uri, reason, holder=self.holder)

    async def on_event_state(self, uri: str, state: dict[str, Any]) -> bool:
        if not self._current():
            return True  # a superseded holder keeps nothing; its stream is going away
        return await _finish_mutation(self._service._event_state_moved(self._key, uri, state))


class ResourceSubscriptionService:
    """The holders, their record and their caps, for every session."""

    def __init__(
        self,
        *,
        store: ResourceSubscriptionStore,
        socket_path: Callable[[], Optional[Path]],
        sink: EventSink,
        settings: Callable[[], Settings],
        session_is_closed: SessionClosedCheck = lambda _session_key: False,
        backends_shared: Callable[[], bool] = lambda: True,
        ping_interval_secs: float = PING_INTERVAL_SECS,
        reconnect_delay_secs: float = RECONNECT_DELAY_SECS,
        ready_timeout_secs: float = HANDSHAKE_TIMEOUT_SECS,
        probe_timeout_secs: float = HANDSHAKE_TIMEOUT_SECS,
        subscribe_budget_secs: float = SUBSCRIBE_BUDGET_SECS,
        subscribe_commit_reserve_secs: float = SUBSCRIBE_COMMIT_RESERVE_SECS,
        unsubscribe_budget_secs: float = UNSUBSCRIBE_BUDGET_SECS,
        remote_entry: Optional[RemoteEntryLookup] = None,
        remote_tokens: Optional[Callable[[str], Any]] = None,
        remote_connector: Optional[Callable[[str], Awaitable[Any]]] = None,
        remote_still_admitted: Optional[Callable[[HolderRecord], Awaitable["bool | str"]]] = None,
        revive_interval_secs: float = REVIVE_INTERVAL_SECS,
        remote_only: bool = False,
        pending_stdio: "frozenset[str] | set[str]" = frozenset(),
    ) -> None:
        self._store = store
        #: The one close of this service's holders, once :meth:`close` took them.
        self._closing: Optional[asyncio.Future[None]] = None
        #: No broker runs: stored stdio records are kept unstarted, taking no pin.
        self._remote_only = remote_only
        #: Routed stdio servers whose broker has not started: a name here is retryable.
        self._pending_stdio = pending_stdio
        #: How often dormant remote records are asked again (:meth:`revive_dormant`).
        self._revive_interval = revive_interval_secs
        #: ``remote_enabled`` as it read when this service started: a switch turned
        #: on later takes effect after a restart, as Settings says (off at once).
        self._remote_at_start: Optional[bool] = None
        #: Restore checks in flight or answered, per key, with the record each is for
        #: (``resource_remote_admission._dormant_keys``); dropped with their record.
        self._restore_checks: dict[tuple[str, str], Any] = {}
        self._reviver: Optional[asyncio.Task[None]] = None
        #: §4.11: whether a stored remote record's session still has its entry,
        #: asked before a restore dials out. Absent: no remote record restores.
        self._remote_still_admitted = remote_still_admitted
        #: §4.11: a session's url entry for a server (``None`` when it has none),
        #: the sign-in reader for a url, and the vetted connector for a url.
        self._remote_entry = remote_entry
        self._remote_tokens = remote_tokens
        self._remote_connector = remote_connector
        self._socket_path = socket_path
        self._sink = sink
        self._settings = settings
        self._session_is_closed = session_is_closed
        #: ``mcp_gateway.enabled``, read live: whether stubbed servers share backends.
        self._backends_shared = backends_shared
        self._ping_interval = ping_interval_secs
        self._reconnect_delay = reconnect_delay_secs
        self._ready_timeout = ready_timeout_secs
        self._probe_timeout = probe_timeout_secs
        self._subscribe_budget = subscribe_budget_secs
        self._commit_reserve = subscribe_commit_reserve_secs
        self._unsubscribe_budget = unsubscribe_budget_secs
        self._records: dict[tuple[str, str], HolderRecord] = {}
        self._holders: dict[tuple[str, str], ResourceHolder] = {}
        self._lock = asyncio.Lock()
        #: Held around every change to ``_records``: read the current record,
        #: write the store, publish. Never held across a holder wait, so a
        #: holder's own transition can take it while a method holding
        #: ``_lock`` waits for that holder, and neither overwrites the other.
        self._write_lock = asyncio.Lock()
        #: Set when the store could not be read at start: nothing is written
        #: until it can be, so one bad byte cannot erase every subscription.
        self._unreadable = ""
        #: Closed services own a stale snapshot and may never write it again.
        self._closed = False
        #: True only after the startup snapshot has been loaded and published.
        self._started = False
        #: The daily wake budget the sink enforces (0 = no limit), set by whoever
        #: builds the sink; None while unknown, and then the listing infers no
        #: budget pause. The config key is restart-scoped, so this, not the live
        #: config, is the budget in force.
        self.wakes_per_day: Optional[int] = None
        #: (session, server, uri) of a subscribe the server accepted and this
        #: service has not saved yet, and the event kind that arrived for it
        #: meanwhile ("" for none). That event is published only once the save
        #: lands, and discarded when it fails. One entry at most: ``subscribe``
        #: holds ``_lock`` across it.
        self._unsaved: dict[tuple[str, str, str], str] = {}
        #: The texts of updates held under ``_unsaved``, in arrival order.
        self._unsaved_texts: dict[tuple[str, str, str], list[str]] = {}
        #: Those that also held an update without text (it asks for a read).
        self._unsaved_bare: set[tuple[str, str, str]] = set()
        #: How many held texts each was over the bound for (said once on release).
        self._unsaved_dropped: dict[tuple[str, str, str], int] = {}
        #: (session, server, URI) of every subscribe call between its holder call
        #: and the end of its commit.
        self._committing: set[tuple[str, str, str]] = set()
        #: A server refusal that reached such a call before its commit: the commit
        #: answers it instead of adding or resuming the URI.
        self._refused_unsaved: dict[tuple[str, str, str], str] = {}

    # -- lifecycle -----------------------------------------------------------

    async def start(self) -> None:
        """Load records and restore only the backend pins admitted by today's cap.

        A closed session whose removal failed earlier is removed again first, and
        its records are not restored while that still fails. All of it holds
        ``_lock``, so a retire or subscribe that arrives meanwhile acts on what
        this start loaded, not on a store it is about to overwrite from memory.
        """
        self._started = False
        await _finish_mutation(self._start())
        self._started = True
        if self._remote_still_admitted is not None and self._reviver is None:
            self._reviver = asyncio.create_task(
                self._revive_loop(), name="mcp-resource-subscriptions-revive"
            )

    async def _closed_at_start(self, session_key: str) -> bool:
        """Ask *session_is_closed* once about *session_key*, awaiting it when it is async."""
        verdict = self._session_is_closed(session_key)
        if inspect.isawaitable(verdict):
            return bool(await verdict)
        return bool(verdict)

    async def _start(self) -> None:
        async with self._lock:
            if self._closed:
                raise RuntimeError("a closed resource subscription service cannot start")
            try:
                records = await asyncio.to_thread(self._store.load)
            except StoreUnreadable as exc:
                self._unreadable = str(exc)
                logger.error(
                    "resource subscriptions: store unreadable, holding nothing: %s",
                    _tool_call_error_text({"error": str(exc)}) or "?",
                    exc_info=_log_safe_exc_info(exc),
                )
                return
            retiring_sessions = set(_UNRETIRED)
            for session_key in sorted({record.session_key for record in records}):
                if await self._closed_at_start(session_key):
                    retiring_sessions.add(session_key)
            for session_key in sorted(retiring_sessions):
                try:
                    await asyncio.to_thread(self._store.remove, session_key)
                except (OSError, StoreUnreadable) as exc:
                    _UNRETIRED.add(session_key)
                    logger.error(
                        "resource subscriptions: could not remove closed session %s at start: %s",
                        _log_safe_identifier(session_key),
                        _tool_call_error_text({"error": str(exc)}) or "?",
                        exc_info=_log_safe_exc_info(exc),
                    )
                else:
                    _UNRETIRED.discard(session_key)
            records = [r for r in records if r.session_key not in retiring_sessions]
            settings = self._settings()
            self._remote_at_start = _remote_enabled(settings)
            shared = self._backends_shared()
            admitted: set[str] = set()
            prepared: list[HolderRecord] = []
            # A stored remote subscription resumes only while the switch is on and
            # its session still has the entry (§4.11): otherwise it is kept, takes
            # no pin, and nothing dials out until the session subscribes again.
            dormant = await self._dormant_remote_keys(records, settings)
            if self._remote_only:  # no broker: a stdio record is kept, pinless
                dormant.update({r.key: _NO_BROKER for r in records if not r.remote})
            for loaded in records:
                record = loaded if shared else _unshared(loaded)
                if (
                    settings.enabled
                    and not record.paused_reason
                    and record.uris
                    and record.key not in dormant
                ):
                    record_pin = pin_id(record)
                    if record_pin in admitted or len(admitted) < settings.max_pinned_backends:
                        admitted.add(record_pin)
                    else:
                        paused = _copy_record(record)
                        paused.paused_reason = (
                            f"restoring {record.server!r} would pin more than "
                            "mcp_gateway.resource_subscriptions.max_pinned_backends allows "
                            f"({settings.max_pinned_backends})"
                        )
                        try:
                            await asyncio.to_thread(self._store.put, paused)
                        except (OSError, StoreUnreadable) as exc:
                            # Only a stored pause is published. Unadmitted, the
                            # record as stored gets no holder, the other holders
                            # still start, and the next start retries the pause.
                            logger.error(
                                "resource subscriptions: could not record the pause of %s at "
                                "start: %s",
                                _log_safe_identifier(record.session_key),
                                _tool_call_error_text({"error": str(exc)}) or "?",
                                exc_info=_log_safe_exc_info(exc),
                            )
                        else:
                            record = paused
                prepared.append(record)
            for record in prepared:
                record.dormant_reason = dormant.get(record.key, "")
                self._records[record.key] = record
                if (
                    settings.enabled
                    and not record.paused_reason
                    and record.uris
                    and record.key not in dormant
                    and pin_id(record) in admitted
                ):
                    self._start_holder(record, uris=record.uris, resumed=True)

    async def revive_dormant(self) -> int:
        """Start each dormant remote record its session admits now; how many started.

        A restore leaves a remote record dormant when its session cannot be asked
        yet (no provider at boot) or does not admit it; this asks again, through the
        same check, so a session that comes up later resumes without subscribing
        again. The pin cap applies as at a restore.
        """
        started = 0
        if self._closed or not self._started:
            return 0
        settings = self._settings()
        if not settings.enabled:
            return 0
        candidates = [
            (key, record)
            for key, record in list(self._records.items())
            if record.remote
            and record.dormant_reason
            and record.uris
            and not record.paused_reason
            and key not in self._holders
        ]
        for key, record in candidates:
            # Asked outside the service lock: a slow spec read (a stalled checkout)
            # never holds up another session's subscribe or removal.
            reason = (await self._dormant_remote_keys([record], settings)).get(key)
            async with self._lock:
                if self._closed or not self._started:
                    return started
                settings = self._settings()
                if not settings.enabled:
                    return started
                if (
                    self._records.get(key) is not record
                    or not record.dormant_reason
                    or not record.uris
                    or record.paused_reason
                    or key in self._holders
                ):
                    continue  # changed while it was asked: the next pass asks again
                # Each check's own answer is what the record shows until the next one.
                reason = self._remote_off(settings) or reason
                if reason:
                    record.dormant_reason = reason
                    continue
                pins = self.pinned_backends()
                if pin_id(record) not in pins and len(pins) >= settings.max_pinned_backends:
                    record.dormant_reason = (
                        f"resuming {record.server!r} would pin more than "
                        "mcp_gateway.resource_subscriptions.max_pinned_backends allows "
                        f"({settings.max_pinned_backends})"
                    )
                    continue
                record.dormant_reason = ""
                self._start_holder(record, uris=record.uris, resumed=True)
                started += 1
        return started

    async def _revive_loop(self) -> None:
        while True:
            await asyncio.sleep(self._revive_interval)
            try:
                await self.revive_dormant()
            except Exception:  # noqa: BLE001 - the next pass asks again
                logger.warning("resource subscriptions: could not re-check dormant records")

    async def close(self) -> None:
        """Drop every holder and make this service's record snapshot read-only.

        One shutdown per service, published before its first await and shielded: a
        caller cancelled part way (a broker stop) leaves it running to the end, and
        a later close waits for the same one.
        """
        if self._closing is None:
            self._closing = asyncio.ensure_future(self._shut_down())
        await asyncio.shield(self._closing)

    async def _shut_down(self) -> None:
        reviver, self._reviver = self._reviver, None
        if reviver is not None:
            reviver.cancel()
            await asyncio.gather(reviver, return_exceptions=True)
        async with self._lock:
            async with self._write_lock:
                self._closed = True
                self._started = False
                holders = list(self._holders.values())
                self._holders.clear()
        for holder in holders:
            # Every holder goes, so a shared remote link sends no unsubscribe per
            # URI: the last one to leave ends its session once.
            retire = getattr(holder, "close_with_service", None)
            try:
                await (retire() if retire is not None else holder.close())
            except Exception:  # noqa: BLE001 - one holder's failure leaves the rest open
                logger.warning("resource subscriptions: a holder did not close cleanly")

    # -- reads ---------------------------------------------------------------

    @property
    def sink(self) -> EventSink:
        return self._sink

    @property
    def closed(self) -> bool:
        """Whether :meth:`close` ran; a closed service never writes the store."""
        return self._closed

    @property
    def started(self) -> bool:
        """Whether the startup snapshot is published, so the routes may read and change records."""
        return self._started

    @property
    def store_unreadable(self) -> bool:
        """Whether the startup store read failed, so :meth:`records` holds none of the store's."""
        return bool(self._unreadable)

    def records(self, session_key: str = "") -> list[HolderRecord]:
        return [
            r for r in self._records.values() if not session_key or r.session_key == session_key
        ]

    def pinned_backends(self) -> set[str]:
        """Backends live holders keep resident; a paused holder pins nothing."""
        return {pin_id(self._records[key]) for key in self._holders if key in self._records}

    def holder(self, session_key: str, server: str) -> Optional[ResourceHolder]:
        return self._holders.get((session_key, server))

    def subscription(self, session_key: str, server: str, uri: str) -> Optional[SubscriptionMeta]:
        """The id, instruction and wake count of one subscription, if it is held."""
        record = self._records.get((session_key, server))
        if record is None or (uri not in record.uris and uri not in record.paused_uris):
            return None
        return record.subscriptions.get(uri)

    def held(self) -> list[tuple[str, str, str, SubscriptionMeta]]:
        """Every held subscription: (session, server, URI, its record)."""
        return [
            (record.session_key, record.server, uri, meta)
            for record in list(self._records.values())
            for uri, meta in record.subscriptions.items()
            if uri in record.uris or uri in record.paused_uris
        ]

    def dormant_reasons(self) -> dict[tuple[str, str], str]:
        return {k: r.dormant_reason for k, r in list(self._records.items()) if r.dormant_reason}

    def paused(self, session_key: str, server: str, uri: str) -> bool:
        """Whether the holder or this URI is paused, excluding the daily wake budget."""
        record = self._records.get((session_key, server))
        holder = self._holders.get((session_key, server))
        # Cut by its link, its pause not saved yet: it delivers nothing meanwhile.
        cut = bool(getattr(holder, "cut_reason", None))
        return record is not None and bool(
            record.paused_reason or record.dormant_reason or uri in record.paused_uris or cut
        )

    def find_subscription(
        self, session_key: str, subscription_id: str
    ) -> Optional[tuple[HolderRecord, str]]:
        """The record and URI *subscription_id* names, only among *session_key*'s own."""
        for record in self.records(session_key):
            for uri, meta in record.subscriptions.items():
                if meta.id == subscription_id and (uri in record.uris or uri in record.paused_uris):
                    return record, uri
        return None

    # -- wake budget (§4.9.2) ------------------------------------------------

    async def charge_wake(
        self,
        session_key: str,
        server: str,
        uri: str,
        subscription_id: str,
        *,
        day: str,
        limit: int,
        window: str = "",
    ) -> Optional[tuple[int, SubscriptionMeta]]:
        """Count one wake on UTC *day* before delivery; return the day's count and the
        subscription as it was charged.

        *window* names the owed window: charged again, it is granted and not counted
        (:meth:`SubscriptionMeta.charge`).

        ``None`` means the expected subscription is gone or the service is closed.
        A count of zero means its daily budget is exhausted. The deciding check and
        increment are serialized, and a counted charge is stored before it is
        published. The returned copy is read under the same lock, so its
        instruction and grant are the ones of the subscription this wake was
        charged to, whatever re-subscribe commits next.
        """

        def _charge(meta: SubscriptionMeta) -> bool:
            return meta.id == subscription_id and meta.charge(day, limit, window)

        meta, changed = await self._update_meta_if((session_key, server), uri, _charge)
        if meta is None or meta.id != subscription_id:
            return None
        if not changed and meta.charged(day, window):
            return max(meta.wakes, 1), meta  # Charged already: granted, not counted again.
        return (meta.wakes if changed else 0), meta

    async def bind_address(
        self, session_key: str, server: str, uri: str, subscription_id: str, to: str
    ) -> Optional[str]:
        """The address *subscription_id* wakes: its own, or *to* written once into a record
        that has none (one written before addresses were stored). None when it is gone."""

        def _bind(meta: SubscriptionMeta) -> bool:
            if meta.id != subscription_id or meta.to:
                return False
            meta.to = to
            return True

        meta, _ = await self._update_meta_if((session_key, server), uri, _bind)
        return meta.to if meta is not None and meta.id == subscription_id else None

    async def refund_wake(
        self, session_key: str, server: str, uri: str, subscription_id: str, *, day: str
    ) -> None:
        """Refund a wake charged to the expected subscription on UTC *day*."""

        def _refund(meta: SubscriptionMeta) -> bool:
            if meta.id != subscription_id or meta.wake_day != day or meta.wakes == 0:
                return False
            meta.wakes -= 1
            return True

        await self._update_meta_if((session_key, server), uri, _refund)

    async def note_budget_reported(
        self, session_key: str, server: str, uri: str, subscription_id: str, *, day: str
    ) -> bool:
        """Record the expected subscription's budget pause for *day* once."""

        def _note(meta: SubscriptionMeta) -> bool:
            if meta.id != subscription_id or meta.budget_reported_day == day:
                return False
            meta.budget_reported_day = day
            return True

        meta, changed = await self._update_meta_if((session_key, server), uri, _note)
        return meta is not None and meta.id == subscription_id and changed

    async def _update_meta(
        self,
        key: tuple[str, str],
        uri: str,
        change: Callable[[SubscriptionMeta], None],
    ) -> Optional[SubscriptionMeta]:
        def _apply(meta: SubscriptionMeta) -> bool:
            change(meta)
            return True

        meta, _ = await self._update_meta_if(key, uri, _apply)
        return meta

    async def _update_meta_if(
        self,
        key: tuple[str, str],
        uri: str,
        change: Callable[[SubscriptionMeta], bool],
    ) -> tuple[Optional[SubscriptionMeta], bool]:
        return await _finish_mutation(self._update_meta_committed(key, uri, change))

    async def _update_meta_committed(
        self,
        key: tuple[str, str],
        uri: str,
        change: Callable[[SubscriptionMeta], bool],
    ) -> tuple[Optional[SubscriptionMeta], bool]:
        async with self._write_lock:
            if self._closed:
                return None, False
            record = self._records.get(key)
            if record is None or uri not in record.subscriptions:
                return None, False
            proposed = _copy_record(record)
            meta = proposed.subscriptions[uri]
            if not change(meta):
                return meta, False
            await asyncio.to_thread(self._store.put, proposed)
            self._records[key] = proposed
            return meta, True

    # -- writes --------------------------------------------------------------

    async def subscribe(
        self,
        session_key: str,
        server: str,
        uri: str,
        *,
        instruction: str = "",
        bind_for: Optional[Callable[[str], Awaitable[tuple[str, str]]]] = None,
    ) -> dict[str, Any]:
        """Subscribe *session_key* to *uri* on *server*; the server's answer.

        *instruction* is what the subscription's wakes carry (§4.9.2). The same
        (session, server, URI) again keeps its id and wake count and replaces
        the instruction (§4.9.3).

        *bind_for* answers, for the subscription id, the inbox address of the
        conversation it wakes and the setter's signed right; it is awaited
        inside the commit, under the write lock, and both are stored in the
        same write as the subscription. Every subscribe replaces the right; one
        with no *bind_for* stores none and keeps the address it had.

        Raises :class:`SubscribeRefused` with the reason when a cap, the switch,
        the store or the gateway rules the subscribe out before it reaches the
        server. A server that refuses answers with its own JSON-RPC error.

        The whole call is bounded by :data:`SUBSCRIBE_BUDGET_SECS`, the wait for
        ``_lock`` included, so it always answers before the caller gives up and
        nothing commits after that. Out of budget it takes the same refusal and
        cleanup paths as a holder that never connected: no record, no holder.
        """
        budget = _Budget(self._subscribe_budget)
        if self._closed:
            raise SubscribeRefused(
                "the resource subscription service is closed", REFUSED_GATEWAY_UNAVAILABLE
            )
        settings = self._settings()
        if not settings.enabled:
            raise SubscribeRefused(
                "resource subscriptions are off (mcp_gateway.resource_subscriptions.enabled)",
                REFUSED_DISABLED,
            )
        if self._unreadable:
            raise SubscribeRefused(
                f"the subscription store is unreadable: {self._unreadable}",
                REFUSED_STORE_UNAVAILABLE,
            )
        if not uri:
            raise SubscribeRefused("a subscribe needs a URI", REFUSED_URI_TOO_LONG)
        if len(uri) > RESOURCE_URI_MAX_LEN:
            raise SubscribeRefused(
                f"a resource URI may be at most {RESOURCE_URI_MAX_LEN} characters; "
                f"this one has {len(uri)}",
                REFUSED_URI_TOO_LONG,
            )
        key = (session_key, server)
        async with _locked_within(self._lock, budget, "subscribe"):
            if self._closed:
                raise SubscribeRefused(
                    "the resource subscription service is closed", REFUSED_GATEWAY_UNAVAILABLE
                )
            if session_key in _UNRETIRED:
                await self._settle_unretired(session_key, budget)
            if (
                self._session_total(session_key, besides=(server, uri))
                >= MAX_SUBSCRIPTIONS_PER_SESSION
            ):
                raise SubscribeRefused(
                    f"this session already holds {MAX_SUBSCRIPTIONS_PER_SESSION} resource "
                    "subscriptions, the most one session may hold",
                    REFUSED_SESSION_LIMIT,
                )
            holder = self._holders.get(key)
            current = self._records.get(key)
            if current is not None and current.remote and holder is not None:
                # A live remote holder takes a new URI only while the switch is on
                # and the session still has the same entry (§4.11.4).
                bound = budget.allowance("the remote entry recheck", reserve=self._commit_reserve)
                try:
                    await asyncio.wait_for(
                        self._recheck_remote(session_key, server, current), bound
                    )
                except asyncio.TimeoutError as exc:
                    raise SubscribeRefused(
                        "the session's MCP entry could not be read in time",
                        REFUSED_GATEWAY_UNAVAILABLE,
                    ) from exc
            # The unpersisted record this call installs for a holder it starts;
            # put back only while it is still the current one.
            installed: Optional[HolderRecord] = None
            existing: Optional[HolderRecord] = None
            resume_held: list[str] = []
            if holder is None:
                bound = budget.allowance("describe-session", reserve=self._commit_reserve)
                try:
                    record = await asyncio.wait_for(self._describe(session_key, server), bound)
                except asyncio.TimeoutError as exc:
                    raise SubscribeRefused(
                        "the MCP gateway did not answer describe-session: "
                        f"{_holder_failure(exc)}",
                        REFUSED_GATEWAY_UNAVAILABLE,
                    ) from exc
                if not self._backends_shared():
                    record = _unshared(record)
                self._check_pin_cap(record, settings.max_pinned_backends)
                async with _locked_within(
                    self._write_lock,
                    budget,
                    "subscribe install",
                    reserve=self._commit_reserve,
                ):
                    # Read under the write lock: a wake charge or refund that
                    # landed during describe replaced the record, and carrying
                    # an earlier copy would undo it.
                    from kiro_crew.mcp_gateway.remote_sign_in import same_endpoint

                    existing = self._records.get(key)
                    carry = existing
                    if carry is not None and (
                        carry.transport != record.transport
                        or not same_endpoint(carry.url, record.url)
                        or carry.sign_in != record.sign_in
                    ):
                        # The server name now names another endpoint (§4.11):
                        # URIs subscribed on the old one are not carried to it, and
                        # are not dropped either while the session still has them.
                        others = [u for u in (*carry.uris, *carry.paused_uris) if u != uri]
                        if carry.transport != record.transport and (
                            carry.uris or carry.paused_uris
                        ):
                            # Its rows move between the stdio and remote files, which is
                            # not one atomic write: the saved one is removed first.
                            others = [*carry.uris, *carry.paused_uris]
                        if others:
                            raise SubscribeRefused(
                                f"{server!r} now names another server or sign-in, and this "
                                f"session still has {len(others)} subscription(s) saved on "
                                "the one it named before; unsubscribe them first",
                                REFUSED_SERVER_NOT_ATTACHED,
                            )
                        carry = None
                    carried = list(carry.uris) + list(carry.paused_uris) if carry else []
                    # The new record is current while its holder connects, so what
                    # the holder reports lands on it; a failed start puts back the
                    # record it replaced, which still names every carried URI.
                    record.uris = list(carried)
                    if carry is not None:
                        record.paused_reason = carry.paused_reason
                        record.paused_uris = dict(carry.paused_uris)
                        record.subscriptions = dict(carry.subscriptions)
                        record.event_state = dict(carry.event_state)
                    self._records[key] = record
                installed = record
                resume_held = self._hold_events_until_resumed(key, existing)
                try:
                    holder = self._start_holder(
                        record, uris=carried, resumed=bool(carried), awaiting_subscribe=True
                    )
                    try:
                        await holder.wait_ready(
                            min(
                                self._ready_timeout,
                                budget.allowance(
                                    "the holder connected", reserve=self._commit_reserve
                                ),
                            )
                        )
                    except asyncio.CancelledError:
                        await self._drop_installed_holder(key, holder, installed, existing)
                        raise
                    except SubscribeRefused:
                        await self._drop_installed_holder_within(
                            key, holder, installed, existing, budget
                        )
                        raise
                    except HolderPaused as paused:
                        await self._drop_installed_holder_within(
                            key, holder, installed, existing, budget
                        )
                        raise SubscribeRefused(
                            str(paused), _refusal_for_pause(paused.code)
                        ) from paused
                except BaseException:
                    self._release_held_events(key, resume_held)
                    raise
                installed.uris = holder.uris
            was_subscribed = uri in holder.uris
            unsaved = (session_key, server, uri)
            if not was_subscribed:
                self._unsaved.setdefault(unsaved, "")
            saved = False
            self._committing.add(unsaved)
            try:
                try:
                    bound = budget.allowance(
                        "the server answered the subscribe", reserve=self._commit_reserve
                    )
                    reply = await asyncio.wait_for(holder.subscribe(uri), bound)
                except asyncio.CancelledError:
                    if installed is not None:
                        await self._drop_installed_holder(key, holder, installed, existing)
                    raise
                except SubscribeRefused:
                    if installed is not None:
                        await self._settle_started_holder(key, holder, installed, existing, budget)
                    raise
                except HolderPaused as paused:
                    # A remote holder whose fresh bearer was refused too: say why.
                    if installed is not None:
                        await self._settle_started_holder(key, holder, installed, existing, budget)
                    raise SubscribeRefused(str(paused), REFUSED_NOT_SIGNED_IN) from paused
                except (HolderNotLive, OSError, ConnectionError, asyncio.TimeoutError) as exc:
                    if installed is not None:
                        await self._settle_started_holder(key, holder, installed, existing, budget)
                    raise SubscribeRefused(
                        f"the gateway connection for {server!r} is not live: "
                        f"{_holder_failure(exc)}",
                        REFUSED_GATEWAY_UNAVAILABLE,
                    ) from exc
                if "error" in reply:
                    if installed is not None:
                        await self._settle_started_holder(key, holder, installed, existing, budget)
                    return reply

                async def commit_subscription() -> None:
                    nonlocal saved
                    try:
                        async with _locked_within(
                            self._write_lock,
                            budget,
                            "subscribe commit",
                            reserve=self._commit_reserve,
                        ):
                            if self._closed:
                                raise SubscribeRefused(
                                    "the resource subscription service is closed",
                                    REFUSED_GATEWAY_UNAVAILABLE,
                                )
                            if self._holders.get(key) is not holder:
                                # The holder paused after the server accepted: its
                                # pause wrote the record, which stays as it wrote it.
                                pause_record = self._records.get(key)
                                reason = (pause_record.paused_reason if pause_record else "") or (
                                    holder.paused_reason
                                )
                                raise SubscribeRefused(
                                    f"the holder for {server!r} paused: {reason or 'it stopped'}",
                                    holder.paused_code or REFUSED_GATEWAY_UNAVAILABLE,
                                )
                            # Built from the record current NOW: a holder transition
                            # that landed during the waits above is kept, not overwritten.
                            current = self._records.get(key)
                            if current is None:
                                raise SubscribeRefused(
                                    f"the subscription for {server!r} was removed",
                                    REFUSED_GATEWAY_UNAVAILABLE,
                                )
                            refused = self._refused_unsaved.pop(unsaved, None)
                            if refused is not None:
                                # The server ended it after accepting, before this save.
                                raise SubscribeRefused(refused, REFUSED_NOT_SUBSCRIBABLE)
                            proposed = _copy_record(current)
                            if installed is not None:
                                proposed.paused_reason = ""
                                for held_uri in holder.uris:
                                    proposed.paused_uris.pop(held_uri, None)
                            proposed.paused_uris.pop(uri, None)
                            proposed.uris = [
                                u for u in holder.uris if u == uri or u not in proposed.paused_uris
                            ]
                            if uri not in proposed.uris:
                                proposed.uris.append(uri)
                            # An event key's cursor from its stream's first answer,
                            # which arrived before the key was in the record.
                            event_state = getattr(holder, "event_state", None)
                            state = event_state(uri) if event_state is not None else None
                            if state is not None:
                                proposed.event_state[uri] = state
                            kept = proposed.subscriptions.get(uri)
                            sub_id = kept.id if kept is not None else new_subscription_id()
                            # No binder (the CLI, or the switch off): the address stays.
                            kept_to = kept.to if kept is not None else ""
                            to, grant = await bind_for(sub_id) if bind_for else (kept_to, "")
                            proposed.subscriptions[uri] = SubscriptionMeta(
                                id=sub_id,
                                grant=grant,
                                to=to,
                                instruction=instruction,
                                wake_day=kept.wake_day if kept is not None else "",
                                wakes=kept.wakes if kept is not None else 0,
                                budget_reported_day=(
                                    kept.budget_reported_day if kept is not None else ""
                                ),
                                charged_window=kept.charged_window if kept is not None else "",
                            )
                            budget.allowance("the durable subscribe commit")
                            try:
                                await asyncio.to_thread(
                                    self._store.put, proposed, deadline=budget.store_deadline()
                                )
                            except (OSError, StoreUnreadable) as exc:
                                if installed is not None and current is installed:
                                    self._restore_record(key, existing)
                                raise SubscribeRefused(
                                    f"could not persist the subscription for {server!r}: {exc}",
                                    REFUSED_STORE_UNAVAILABLE,
                                ) from exc
                            self._records[key] = proposed
                            saved = True
                    except SubscribeRefused:
                        if installed is not None:
                            await self._drop_installed_holder_within(
                                key, holder, installed, existing, budget
                            )
                        elif not was_subscribed:
                            await _holder_call_within(
                                holder.unsubscribe(uri),
                                budget.holder_call(),
                                f"the refused subscribe cleanup for {server}",
                            )
                        raise

                await _finish_mutation(commit_subscription())
                return reply
            finally:
                # An event held back while the subscribe was unsaved goes out
                # once the save landed, and never when it did not. A resumed
                # URI's gap is judged on the committed record instead: a refused
                # retry of a paused URI still commits its resume.
                self._committing.discard(unsaved)
                self._refused_unsaved.pop(unsaved, None)
                if uri not in resume_held:
                    self._release_held(key, uri, send=saved)
                self._release_held_events(key, resume_held)

    def _hold_events_until_resumed(
        self, key: tuple[str, str], existing: Optional[HolderRecord]
    ) -> list[str]:
        """Hold events for the paused URIs a restarted holder carries.

        The wake layer drops an event for a URI that is still paused, and the
        restarted holder reports its gap before the subscribe commit clears the
        pause. Held until then, the gap still wakes the session.
        """
        if existing is None:
            return []
        if existing.paused_reason:
            paused = list(existing.uris) + list(existing.paused_uris)
        else:
            paused = list(existing.paused_uris)
        for uri in paused:
            self._unsaved.setdefault((key[0], key[1], uri), "")
        return paused

    def _release_held_events(self, key: tuple[str, str], uris: list[str]) -> None:
        """Send each held event whose URI the committed record now holds unpaused.

        Judged on the record, not on whether the requested subscribe saved: a
        refused subscribe can still commit the carried URIs' resume.
        """
        record = self._records.get(key)
        for uri in uris:
            self._release_held(
                key,
                uri,
                send=record is not None and uri in record.uris and not self.paused(*key, uri),
            )

    async def unsubscribe(
        self,
        session_key: str,
        server: str,
        uri: str,
        *,
        expected_subscription_id: Optional[str] = None,
    ) -> bool:
        """Drop one subscription if its optional expected id still names it.

        ``False`` means nothing was removed: the id names nothing current, the
        service is closed, or the store could not take the removal. Nothing in
        memory, on disk or on the holder moved, so the caller may retry.

        Raises :class:`SubscribeRefused` with ``gateway_unavailable`` when the
        removal could not start inside :data:`UNSUBSCRIBE_BUDGET_SECS` because
        another subscription change holds ``_lock`` or ``_write_lock``. Nothing
        moved then either.
        """
        return await _finish_mutation(
            self._unsubscribe(
                session_key,
                server,
                uri,
                expected_subscription_id=expected_subscription_id,
            )
        )

    async def _unsubscribe(
        self,
        session_key: str,
        server: str,
        uri: str,
        *,
        expected_subscription_id: Optional[str] = None,
    ) -> bool:
        key = (session_key, server)
        budget = _Budget(self._unsubscribe_budget)
        async with _locked_within(self._lock, budget, "removal"):
            if self._closed:
                return False
            async with _locked_within(self._write_lock, budget, "removal commit"):
                record = self._records.get(key)
                if record is None or (uri not in record.uris and uri not in record.paused_uris):
                    return False
                meta = record.subscriptions.get(uri)
                if expected_subscription_id is not None and (
                    meta is None or meta.id != expected_subscription_id
                ):
                    return False
                proposed = _copy_record(record)
                if uri in proposed.uris:
                    proposed.uris.remove(uri)
                proposed.paused_uris.pop(uri, None)
                proposed.subscriptions.pop(uri, None)
                holder = self._holders.get(key)
                budget.allowance("the durable removal commit")
                try:
                    if proposed.uris or proposed.paused_uris:
                        await asyncio.to_thread(
                            self._store.put, proposed, deadline=budget.store_deadline()
                        )
                        self._records[key] = proposed
                    else:
                        await asyncio.to_thread(
                            self._store.remove,
                            session_key,
                            server,
                            deadline=budget.store_deadline(),
                        )
                        self._records.pop(key, None)
                        self._restore_checks.pop(key, None)  # a check for it in flight is dropped
                except (OSError, StoreUnreadable) as exc:
                    # A removal the store cannot take keeps the subscription whole:
                    # memory, holder and event are left as they were, and the
                    # route's removal refusal names it gateway_unavailable.
                    logger.error(
                        "resource subscriptions: the removal of a subscription for %s "
                        "did not commit: %s",
                        _log_safe_identifier(session_key),
                        _tool_call_error_text({"error": str(exc)}) or "?",
                        exc_info=_log_safe_exc_info(exc),
                    )
                    return False
            self._emit(EVENT_REMOVED, key, uri)
            if holder is None:
                return True
            # The removal is committed, so the answer reports it whatever the
            # holder does next; the round trip may not hold that answer past the
            # budget. Cancelled at the bound, the holder ends its session and
            # re-subscribes only what its own URIs still name.
            if proposed.uris:
                await _holder_call_within(
                    holder.unsubscribe(uri), budget.holder_call(), f"the unsubscribe of {server}"
                )
            else:
                if proposed.remote:
                    # A remote server's last URI goes upstream first: it may refuse
                    # the session's DELETE. A stdio holder's close releases it at
                    # the daemon detach, so no reply is waited for there.
                    await _holder_call_within(
                        holder.unsubscribe(uri),
                        budget.holder_call(),
                        f"the unsubscribe of {server}",
                    )
                # Nothing live is left for it to hold; it would still pin its backend.
                await self._drop_holder_within(key, holder, budget)
            return True

    async def remove_session(
        self, session_key: str, *, keep: Optional[Callable[[str], bool]] = None
    ) -> int:
        """§4.7: every holder and record of *session_key*; how many records went.

        The holders and the in-memory records go even when the store cannot be
        written: the session is closed either way. The store error is then
        raised, and the session is remembered in :data:`_UNRETIRED` so no start
        restores its records. *keep* rechecks a deferred retirement once the
        store write lock is held.
        """
        return await _finish_mutation(self._remove_session(session_key, keep))

    async def _remove_session(self, session_key: str, keep: Optional[Callable[[str], bool]]) -> int:
        async with self._lock:
            if self._closed:
                return 0
            return await self._remove_session_locked(session_key, keep)

    async def remove_sessions_with_stems(
        self, trashed: set[str], keep: Optional[Callable[[str], bool]] = None
    ) -> int:
        return await _finish_mutation(self._remove_sessions_with_stems(trashed, keep))

    async def _remove_sessions_with_stems(
        self, trashed: set[str], keep: Optional[Callable[[str], bool]]
    ) -> int:
        """§4.7 for the trash and delete: :meth:`remove_session` for every session
        whose transcript stems are in *trashed*, unless *keep* names it.

        Takes ``_lock``, so it waits for a :meth:`start` that is still loading
        and matches against what that start loaded. A store error for one
        session is logged and the rest are still removed.
        """
        from kiro_crew.history_files import transcript_stems  # history imports stay call-time

        async with self._lock:
            if self._closed:
                return 0
            if self._unreadable:
                logger.error(
                    "resource subscriptions: the store is unreadable, so the trashed sessions "
                    "could not be checked for subscriptions: %s",
                    _tool_call_error_text({"error": self._unreadable}) or "?",
                )
                return 0
            sessions = {k[0] for k in self._records} | {k[0] for k in self._holders}
            removed = 0
            for session_key in sorted(sessions):
                if not trashed.intersection(transcript_stems(session_key)):
                    continue
                try:
                    removed += await self._remove_session_locked(session_key, keep)
                except (OSError, StoreUnreadable) as exc:
                    logger.error(
                        "resource subscriptions: could not retire %s: %s",
                        _log_safe_identifier(session_key),
                        _tool_call_error_text({"error": str(exc)}) or "?",
                        exc_info=_log_safe_exc_info(exc),
                    )
            return removed

    async def _remove_session_locked(
        self, session_key: str, keep: Optional[Callable[[str], bool]]
    ) -> int:
        """:meth:`remove_session`'s body; the caller holds ``_lock``.

        *keep* is asked once ``_write_lock`` is held: a holder's store write can
        hold that lock while the session is reopened.
        """
        failure: Optional[BaseException] = None
        removed = 0
        async with self._write_lock:
            if self._closed or (keep is not None and keep(session_key)):
                return 0
            keys = [k for k in self._records if k[0] == session_key]
            keys += [k for k in self._holders if k[0] == session_key and k not in keys]
            removed_subscriptions = [
                (record.key, uri)
                for record in self._records.values()
                if record.session_key == session_key
                for uri in set(record.uris) | set(record.paused_uris)
            ]
            try:
                removed = await asyncio.to_thread(self._store.remove, session_key)
            except (OSError, StoreUnreadable) as exc:
                failure = exc
                _UNRETIRED.add(session_key)
            else:
                _UNRETIRED.discard(session_key)
            holders = [(k, self._holders.get(k)) for k in keys]
            for key in keys:
                self._records.pop(key, None)
                self._restore_checks.pop(key, None)  # a check for it in flight is dropped
        for key, uri in removed_subscriptions:
            self._emit(EVENT_REMOVED, key, uri)
        for key, holder in holders:
            if holder is not None:
                await self._drop_holder(key, holder)
        if failure is not None:
            raise failure
        return max(removed, len(keys))

    # -- internals -----------------------------------------------------------

    def _session_total(self, session_key: str, *, besides: tuple[str, str]) -> int:
        """Subscriptions *session_key* holds, not counting (server, uri) *besides*."""
        total = 0
        for record in self.records(session_key):
            held = set(record.uris) | set(record.paused_uris)
            if record.server == besides[0]:
                held.discard(besides[1])
            total += len(held)
        return total

    async def _settle_unretired(self, session_key: str, budget: _Budget) -> None:
        """Finish the failed removal of *session_key* before it subscribes again.

        Otherwise the next start would either drop the new subscription with the
        old ones, or restore the old ones with it.
        """
        await _finish_mutation(self._settle_unretired_committed(session_key, budget))

    async def _settle_unretired_committed(self, session_key: str, budget: _Budget) -> None:
        async with _locked_within(
            self._write_lock,
            budget,
            "subscribe cleanup",
            reserve=self._commit_reserve,
        ):
            budget.allowance("the earlier subscription removal")
            try:
                await asyncio.to_thread(
                    self._store.remove, session_key, deadline=budget.store_deadline()
                )
            except (OSError, StoreUnreadable) as exc:
                raise SubscribeRefused(
                    f"this session's earlier subscriptions could not be removed: {exc}",
                    REFUSED_STORE_UNAVAILABLE,
                ) from exc
            _UNRETIRED.discard(session_key)

    def _restore_record(self, key: tuple[str, str], previous: Optional[HolderRecord]) -> None:
        if previous is None:
            self._records.pop(key, None)
            self._restore_checks.pop(key, None)  # a check for it in flight is dropped
        else:
            self._records[key] = previous

    def _undo_install(
        self,
        key: tuple[str, str],
        installed: HolderRecord,
        previous: Optional[HolderRecord],
    ) -> None:
        """Put *previous* back unless a holder transition replaced *installed* durably."""
        if self._records.get(key) is installed:
            self._restore_record(key, previous)

    async def _drop_installed_holder(
        self,
        key: tuple[str, str],
        holder: ResourceHolder,
        installed: HolderRecord,
        previous: Optional[HolderRecord],
    ) -> None:
        """Detach a failed holder, restore its record, then finish closing it."""
        self._forget_holder(key, holder)
        self._undo_install(key, installed, previous)
        await holder.close()

    async def _drop_installed_holder_within(
        self,
        key: tuple[str, str],
        holder: ResourceHolder,
        installed: HolderRecord,
        previous: Optional[HolderRecord],
        budget: _Budget,
    ) -> None:
        """Restore a failed install before its detached holder closes within *budget*."""
        self._forget_holder(key, holder)
        self._undo_install(key, installed, previous)
        await self._drop_holder_within(key, holder, budget)

    async def _settle_started_holder(
        self,
        key: tuple[str, str],
        holder: ResourceHolder,
        installed: HolderRecord,
        previous: Optional[HolderRecord],
        budget: _Budget,
    ) -> None:
        await _finish_mutation(
            self._settle_started_holder_committed(key, holder, installed, previous, budget)
        )

    async def _settle_started_holder_committed(
        self,
        key: tuple[str, str],
        holder: ResourceHolder,
        installed: HolderRecord,
        previous: Optional[HolderRecord],
        budget: _Budget,
    ) -> None:
        """Keep a started holder only after recording the carried subscriptions."""
        if self._holders.get(key) is not holder:
            self._undo_install(key, installed, previous)
            return
        try:
            async with _locked_within(self._write_lock, budget, "refused subscribe cleanup"):
                if self._holders.get(key) is not holder:
                    self._undo_install(key, installed, previous)
                    return
                held = holder.uris
                current = self._records.get(key)
                if not self._closed and held and current is not None:
                    proposed = _copy_record(current)
                    proposed.paused_reason = ""
                    for uri in held:
                        proposed.paused_uris.pop(uri, None)
                    proposed.uris = held
                    budget.allowance("the durable refused subscribe cleanup")
                    try:
                        await asyncio.to_thread(
                            self._store.put, proposed, deadline=budget.store_deadline()
                        )
                    except (OSError, StoreUnreadable) as exc:
                        logger.error(
                            "resource subscriptions: could not record the carried subscriptions: %s",
                            _tool_call_error_text({"error": str(exc)}) or "?",
                            exc_info=_log_safe_exc_info(exc),
                        )
                    else:
                        self._records[key] = proposed
                        return
        except SubscribeRefused:
            pass
        await self._drop_installed_holder_within(key, holder, installed, previous, budget)

    def _check_pin_cap(self, record: HolderRecord, cap: int) -> None:
        pinned = self.pinned_backends()
        if pin_id(record) in pinned:
            return
        if len(pinned) >= cap:
            raise SubscribeRefused(
                f"holding {record.server!r} would pin {len(pinned) + 1} MCP backends; "
                f"mcp_gateway.resource_subscriptions.max_pinned_backends allows {cap}",
                REFUSED_PINNED_BACKENDS,
            )

    async def _describe(self, session_key: str, server: str) -> HolderRecord:
        remote = await self._describe_remote(session_key, server)
        if remote is not None:
            return remote
        path = self._socket_path()
        if path is None:
            if self._remote_only:  # no broker: only url entries and routed-later servers match
                if server in self._pending_stdio:
                    msg = "its MCP gateway is still starting; subscribe again shortly"
                    code = REFUSED_GATEWAY_UNAVAILABLE
                else:
                    msg, code = (
                        "is not a remote server of this session",
                        REFUSED_SERVER_NOT_ATTACHED,
                    )
                raise SubscribeRefused(f"{server!r} {msg}", code)
            raise SubscribeRefused("the MCP gateway is not running", REFUSED_GATEWAY_UNAVAILABLE)
        try:
            reply = await describe_session(path, session_key, server)
        except (OSError, ConnectionError, asyncio.TimeoutError, ValueError) as exc:
            raise SubscribeRefused(
                f"the MCP gateway did not answer describe-session: {_holder_failure(exc)}",
                REFUSED_GATEWAY_UNAVAILABLE,
            ) from exc
        if reply.get("type") == "session-undescribed":
            raise SubscribeRefused(
                str(reply.get("reason") or "describe-session found no live stub"),
                REFUSED_SERVER_NOT_ATTACHED,
            )
        if reply.get("type") != "session-described":
            raise SubscribeRefused(
                str(reply.get("reason") or f"describe-session answered {reply!r}"),
                REFUSED_GATEWAY_UNAVAILABLE,
            )
        register, initialize = reply.get("register"), reply.get("initialize")
        if not isinstance(register, dict) or not isinstance(initialize, dict):
            raise SubscribeRefused(
                "describe-session answered without a Register and an initialize",
                REFUSED_GATEWAY_UNAVAILABLE,
            )
        return HolderRecord(
            session_key=session_key,
            channel_id=str(reply.get("channel_id") or ""),
            server=server,
            register=register,
            initialize=initialize,
            private_backend=reply.get("private_backend") is True,
        )

    def _cut_remote(self, session_key: str, server: str, code: str = "sign_in_required") -> None:
        """The session's entry is confirmed gone, denied or under another sign-in: its
        remote holder stops getting updates now (the link saves its pause, with *code*:
        a pause code of ``resource_holder_http.cut_cause``)."""
        holder = self._holders.get((session_key, server))
        link = getattr(holder, "_link", None)
        cut = getattr(link, "_cut_owner", None)
        if callable(cut):
            cut(holder.owner, code)  # type: ignore[union-attr]

    def _remote_off(self, settings: Settings) -> str:
        """Why remote subscriptions are not served now, ``""`` when they are: the
        switch must be on now and have been on when this service started."""
        if not _remote_enabled(settings):
            return _REMOTE_OFF
        if self._remote_at_start is False:
            return _REMOTE_NOT_YET
        return ""

    async def _recheck_remote(self, session_key: str, server: str, current: HolderRecord) -> None:
        """Refuse a URI on a live remote holder whose session lacks the entry now."""
        if off := self._remote_off(self._settings()):
            raise SubscribeRefused(
                f"{server!r} is a remote MCP server, and {off}", REFUSED_REMOTE_DISABLED
            )
        from kiro_crew.mcp_gateway.resource_holder_http import SessionNotLive

        try:
            entry = (
                None
                if self._remote_entry is None
                else await self._remote_entry(session_key, server)
            )
        except SessionNotLive as exc:
            raise SubscribeRefused(
                f"this session's runtime is not running, so {server!r} cannot be checked now",
                REFUSED_GATEWAY_UNAVAILABLE,
            ) from exc
        from kiro_crew.mcp_gateway.remote_sign_in import same_endpoint

        if entry is not None and entry.tools_denied:
            self._cut_remote(session_key, server, REFUSED_DENIED)
            raise SubscribeRefused(_tools_denied_reason(server), REFUSED_DENIED)
        if entry is None or entry.unsupported or not same_endpoint(entry.url, current.url):
            self._cut_remote(session_key, server, REFUSED_SERVER_NOT_ATTACHED)
            raise SubscribeRefused(
                f"this session no longer has the remote server {server!r} it subscribed on",
                REFUSED_SERVER_NOT_ATTACHED,
            )
        from kiro_crew.mcp_gateway.resource_remote_admission import _sign_in_or_retry

        if _sign_in_or_retry(entry, server) != current.sign_in:
            self._cut_remote(session_key, server)
            raise SubscribeRefused(
                f"the sign-in for {server!r} changed since this session subscribed; "
                "unsubscribe its URIs and subscribe again",
                REFUSED_NOT_SIGNED_IN,
            )

    async def _dormant_remote_keys(
        self, records: list[HolderRecord], settings: Settings
    ) -> dict[tuple[str, str], str]:
        """The stored remote records a restore leaves unstarted (§4.11), with why."""
        from kiro_crew.mcp_gateway.resource_remote_admission import _dormant_keys

        return await _dormant_keys(self, records, settings)

    async def _describe_remote(self, session_key: str, server: str) -> Optional[HolderRecord]:
        """The record for a remote server (§4.11.4), ``None`` when *server* is not a url entry."""
        from kiro_crew.mcp_gateway.resource_remote_admission import _describe_remote_record

        return await _describe_remote_record(self, session_key, server)

    def _start_holder(
        self,
        record: HolderRecord,
        *,
        uris: Iterable[str],
        resumed: bool,
        awaiting_subscribe: bool = False,
    ) -> ResourceHolder:
        listener = _Listener(self, record.key)
        if record.remote:
            from kiro_crew.mcp_gateway.resource_remote_admission import _start_remote_holder

            return _start_remote_holder(
                self,
                record,
                listener,
                uris=uris,
                resumed=resumed,
                awaiting_subscribe=awaiting_subscribe,
            )
        holder = ResourceHolder(
            HolderSpec(
                session_key=record.session_key,
                channel_id=record.channel_id,
                server=record.server,
                register=record.register,
                initialize=record.initialize,
            ),
            self._socket_path,
            listener,
            uris=tuple(uris),
            resumed=resumed,
            awaiting_subscribe=awaiting_subscribe,
            ping_interval_secs=self._ping_interval,
            reconnect_delay_secs=self._reconnect_delay,
            probe_timeout_secs=self._probe_timeout,
        )
        listener.holder = holder
        self._holders[record.key] = holder
        holder.start()
        return holder

    async def _drop_holder(self, key: tuple[str, str], holder: ResourceHolder) -> None:
        if self._holders.get(key) is holder:
            del self._holders[key]
        await holder.close()

    async def _drop_holder_within(
        self, key: tuple[str, str], holder: ResourceHolder, budget: _Budget
    ) -> None:
        """:meth:`_drop_holder` without holding its caller's answer past *budget*.

        The holder leaves ``_holders`` first, so it is detached before the wait.
        A close still running at the bound runs on, referenced from
        :data:`_LATE_HOLDER_CLOSES` so nothing collects it while it does.
        """
        if self._holders.get(key) is holder:
            del self._holders[key]
        closing: "asyncio.Future[None]" = asyncio.ensure_future(holder.close())
        _LATE_HOLDER_CLOSES.add(closing)
        closing.add_done_callback(_LATE_HOLDER_CLOSES.discard)
        try:
            await asyncio.wait_for(asyncio.shield(closing), budget.holder_call())
        except asyncio.TimeoutError:
            logger.warning(
                "resource subscriptions: a holder of %s is still closing after its "
                "removal was answered",
                _log_safe_identifier(key[0]),
            )

    def _event_arrived(self, kind: str, key: tuple[str, str], uri: str, *, text: str = "") -> None:
        """Publish *kind* for *uri*, or hold it while its subscribe is not saved yet.

        Held events collapse into one. A "may have changed" outranks an update,
        because it also says updates may have been lost. An update's text is
        held too, each in order, since each carries only what is new.
        """
        if self._closed:
            return
        unsaved = (key[0], key[1], uri)
        if unsaved in self._unsaved:
            if self._unsaved[unsaved] != EVENT_MAY_HAVE_CHANGED:
                self._unsaved[unsaved] = kind
            if not text and kind == EVENT_UPDATED:
                self._unsaved_bare.add(unsaved)
            elif text and not hold_text(self._unsaved_texts.setdefault(unsaved, []), text):
                # Past the bounds the rest are lost: counted, and a "may have changed".
                self._unsaved[unsaved] = EVENT_MAY_HAVE_CHANGED
                self._unsaved_dropped[unsaved] = self._unsaved_dropped.get(unsaved, 0) + 1
            return
        record = self._records.get(key)
        if record is None or (uri not in record.uris and uri not in record.paused_uris):
            return
        self._emit(kind, key, uri, text=text)

    def _release_held(self, key: tuple[str, str], uri: str, *, send: bool) -> None:
        """End the hold on *uri*'s events; with *send*, publish what it held.

        A held "may have changed" goes out as one event, and each held text as
        its own update after it, in arrival order; held updates without text
        go out as one, as before.
        """
        unsaved = (key[0], key[1], uri)
        held = self._unsaved.pop(unsaved, "")
        texts = self._unsaved_texts.pop(unsaved, [])
        bare = unsaved in self._unsaved_bare
        self._unsaved_bare.discard(unsaved)
        dropped = self._unsaved_dropped.pop(unsaved, 0)
        if dropped:
            logger.warning(
                "resource subscriptions: %d update text(s) for %s were past the hold "
                "bound during an unsaved subscribe and were dropped",
                dropped,
                _log_safe_identifier(key[0]),
            )
        if not (send and held):
            return
        if held != EVENT_UPDATED or bare or not texts:
            self._emit(held, key, uri)
        for text in texts:
            self._emit(EVENT_UPDATED, key, uri, text=text)

    def _emit(
        self,
        kind: str,
        key: tuple[str, str],
        uri: str,
        reason: str = "",
        *,
        notify: bool = True,
        text: str = "",
    ) -> None:
        try:
            self._sink(ResourceEvent(kind, key[0], key[1], uri, reason, notify=notify, text=text))
        except Exception as exc:  # noqa: BLE001 - a sink fault must not stop a holder's read loop
            logger.error(
                "resource subscriptions: event sink raised: %s",
                _tool_call_error_text({"error": str(exc)}) or "?",
                exc_info=_log_safe_exc_info(exc),
            )

    async def _holder_paused(
        self,
        key: tuple[str, str],
        reason: str,
        uris: list[str],
        *,
        holder: Optional[ResourceHolder] = None,
    ) -> bool:
        return await _finish_mutation(self._commit_pause(key, reason, uris, holder))

    async def _commit_pause(
        self,
        key: tuple[str, str],
        reason: str,
        uris: list[str],
        holder: Optional[ResourceHolder],
    ) -> bool:
        async with self._write_lock:
            if self._closed:
                return False
            if holder is not None and self._holders.get(key) is not holder:
                return False
            record = self._records.get(key)
            if record is None:
                return False
            # *uris* was read before this queued on the lock; one unsubscribed
            # meanwhile stays gone.
            uris = [uri for uri in uris if uri in record.uris]
            if not uris:
                # Nothing stored to pause; the reason still reaches a subscribe
                # that is waiting on this holder.
                if holder is not None:
                    holder.paused_reason = reason
                self._forget_holder(key, holder)
                return True
            proposed = _copy_record(record)
            proposed.uris = list(uris)
            proposed.paused_reason = reason
            try:
                await asyncio.to_thread(self._store.put, proposed)
            except (OSError, StoreUnreadable) as exc:
                logger.error(
                    "resource subscriptions: could not record a holder pause: %s",
                    _tool_call_error_text({"error": str(exc)}) or "?",
                    exc_info=_log_safe_exc_info(exc),
                )
                return False
            self._records[key] = proposed
            self._forget_holder(key, holder)
        for index, uri in enumerate(uris):
            self._emit(EVENT_PAUSED, key, uri, reason, notify=index == 0)
        return True

    def _forget_holder(self, key: tuple[str, str], holder: Optional[ResourceHolder]) -> None:
        """Drop *key*'s holder entry only while it is still *holder*."""
        if holder is None or self._holders.get(key) is holder:
            self._holders.pop(key, None)

    async def _uri_refused(
        self,
        key: tuple[str, str],
        uri: str,
        reason: str,
        *,
        holder: Optional[ResourceHolder] = None,
    ) -> bool:
        return await _finish_mutation(self._commit_refusal(key, uri, reason, holder))

    async def _event_state_moved(
        self, key: tuple[str, str], uri: str, state: dict[str, Any]
    ) -> bool:
        """Write *uri*'s new event cursor and seen ids; whether the store has them.

        The holder reports an event only once this answers True, so a restart never
        replays an event the session was woken for (persist before publish).
        """
        from kiro_crew.mcp_gateway.resource_remote_admission import _save_event_state

        return await _save_event_state(self, key, uri, state)

    async def _commit_refusal(
        self,
        key: tuple[str, str],
        uri: str,
        reason: str,
        holder: Optional[ResourceHolder],
    ) -> bool:
        async with self._write_lock:
            if self._closed:
                return False
            if holder is not None and self._holders.get(key) is not holder:
                return False
            record = self._records.get(key)
            if record is None:
                return False
            in_flight = (key[0], key[1], uri)
            if in_flight in self._committing:
                # A subscribe of it has not committed: that commit refuses instead
                # of adding or resuming it. A stored key is still paused below.
                self._refused_unsaved[in_flight] = reason
            if uri not in record.uris and uri not in record.paused_uris:
                # Unsubscribed while the refusal queued (or never saved): nothing to pause.
                return True
            proposed = _copy_record(record)
            if uri in proposed.uris:
                proposed.uris.remove(uri)
            proposed.paused_uris[uri] = reason
            try:
                await asyncio.to_thread(self._store.put, proposed)
            except (OSError, StoreUnreadable) as exc:
                logger.error(
                    "resource subscriptions: could not record a refused URI: %s",
                    _tool_call_error_text({"error": str(exc)}) or "?",
                    exc_info=_log_safe_exc_info(exc),
                )
                return False
            self._records[key] = proposed
        self._emit(EVENT_PAUSED, key, uri, reason)
        return True


# Owners, which read this module's names at call time: ``resource_subscriptions_budgets``
# (the per-call answer budgets) and ``resource_subscriptions_retire`` (the process-wide
# handle and retirement). A write through this facade reaches every member binding the
# same object (:mod:`kiro_crew._facade_mirror`).
_OWNERS = (
    "kiro_crew.mcp_gateway.resource_subscriptions_budgets",
    "kiro_crew.mcp_gateway.resource_subscriptions_retire",
)
for _owner in _OWNERS:
    _importlib.import_module(_owner)
#: Globals an owner rebinds at run time: the facade serves them and never binds them.
_SERVED_ONLY = frozenset({"_ACTIVE"})
#: Name the facade serves but does not bind -> the owner that answers a read of it.
_EXPORTS: dict[str, str] = {}
_EXPORTS.update(
    _facade_mirror.install(
        _sys.modules[__name__], _OWNERS, excluded=(), surface=frozenset(globals()) | _SERVED_ONLY
    ).served
)
_sys.modules[__name__].__class__ = _facade_mirror.MirroredModule

if TYPE_CHECKING:  # every owner-defined name in _EXPORTS, for type checkers and IDEs
    from kiro_crew.mcp_gateway.resource_subscriptions_retire import _ACTIVE  # noqa: F401
