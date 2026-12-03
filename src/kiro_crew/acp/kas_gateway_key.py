"""The organization's model gateway as KAS reports it, and the user's gateway key.

An organization can send Kiro's model calls through its own model gateway, which
authenticates each user with a key. KAS stores the keys in one file in the Kiro home
(``keys/gateway.json``), which every KAS process on this computer reads, and the
organization's scripts may write it too. A client never stores a key: it hands KAS a
key the user entered and asks KAS to remove one.

The wire contract (kiro-agent's ``acp-type-covenant``, ``capabilities/gateway``):

* KAS pushes the gateway on every ``_kiro/governance/state`` notification, the one at
  ``initialize`` included, with or without a ``sessionId``: ``params.gateway`` is
  ``{state, url, enforcedDate?, key?}``. ``state`` is ``disabled``, ``grace`` (model
  calls go through the gateway when a key is stored, and must from ``enforcedDate``)
  or ``enforced``. ``key`` is ``{stored: false}`` or ``{stored: true, updatedBy,
  updatedAt?}`` and never the key itself. A push with no ``gateway`` field comes from
  a KAS without gateway support, which sends every call direct.
* ``_kiro/gateway/setKey`` ``{url, key}`` stores a key and ``_kiro/gateway/removeKey``
  ``{url}`` deletes one. Both answer ``{}``, and KAS pushes the new key state after
  them. A KAS process forgets the key it holds after its own ``setKey`` or
  ``removeKey``, but not after another process's, so both are sent to every local
  KAS process that lists the method.
* A URL is matched by exact string, so this module never normalizes one.

Only a KAS on this computer is read or written: a cloud sandbox's KAS has its own
machine and key file (``AcpRuntime.is_cloud_sandbox``).

What this module keeps is what KAS reported, in memory, process-wide. It holds no key
and logs no gateway URL: a digest names it. The frame recorder drops the key from a
recorded ``setKey`` (``_frame_record._omit_gateway_key``).

Spec: acp-client.md, "KAS model-gateway key".
"""

from __future__ import annotations

import asyncio
import hashlib
import itertools
import logging
import threading
import weakref
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.acp.runtime_class import AcpRuntime

logger = logging.getLogger(__name__)

METHOD_GOVERNANCE_STATE = "_kiro/governance/state"
METHOD_SET_KEY = "_kiro/gateway/setKey"
METHOD_REMOVE_KEY = "_kiro/gateway/removeKey"

STATE_DISABLED = "disabled"
STATE_GRACE = "grace"
STATE_ENFORCED = "enforced"
#: A push this client cannot read. Never shown as ``disabled``.
STATE_UNKNOWN = "unknown"
#: No local KAS has pushed a gateway yet.
STATE_NONE = "none"

UPDATED_BY_USER = "user"
UPDATED_BY_ADMIN = "admin"

#: KAS cannot read the key file, so it refused the write.
ERROR_KEY_FILE_UNREADABLE = "GatewayKeyFileUnreadableError"
#: KAS cannot write the key file or its folder.
ERROR_KEY_FILE_UNWRITABLE = "GatewayKeyFileUnwritableError"

#: How long one key request waits for KAS's answer, so a wedged process cannot hold
#: the owner's request open.
REQUEST_TIMEOUT_SECS = 10.0

#: Why a key write did not happen, as the dashboard names it.
REASON_NO_AGENT = "no_agent"
REASON_KEY_FILE_UNREADABLE = "key_file_unreadable"
REASON_KEY_FILE_UNWRITABLE = "key_file_unwritable"
REASON_REFUSED = "refused"
REASON_FAILED = "failed"


@dataclass(frozen=True)
class KeyState:
    """Whether KAS's key file holds a key for the gateway URL. Never the key itself."""

    stored: bool
    #: ``user`` or ``admin`` (a script wrote it): a label, never a trust decision.
    updated_by: str = ""
    #: ISO 8601, or "" when the entry has no readable time.
    updated_at: str = ""


@dataclass(frozen=True)
class GatewayStatus:
    """The gateway value of one push."""

    state: str
    url: str = ""
    #: When the gateway becomes required (``grace`` only), as KAS sent it.
    enforced_date: str = ""
    #: ``None`` when the push carried no readable key state.
    key: KeyState | None = None

    @property
    def uses_gateway(self) -> bool:
        """Whether KAS sends model calls through a gateway, now or from the date."""
        return self.state in (STATE_GRACE, STATE_ENFORCED) and bool(self.url)


DISABLED = GatewayStatus(STATE_DISABLED)
UNKNOWN = GatewayStatus(STATE_UNKNOWN)


def url_digest(url: str) -> str:
    """A short, stable name for a gateway URL in logs and audit records."""
    return hashlib.sha256(url.encode("utf-8", "replace")).hexdigest()[:12]


def _key_state(value: object) -> KeyState | None:
    if not isinstance(value, Mapping):
        return None
    stored = value.get("stored")
    if stored is False:
        return KeyState(stored=False)
    if stored is not True:
        return None
    updated_by = value.get("updatedBy")
    # KAS reads a missing or unknown writer as ``admin``, and so does this client.
    by = updated_by if updated_by in (UPDATED_BY_USER, UPDATED_BY_ADMIN) else UPDATED_BY_ADMIN
    updated_at = value.get("updatedAt")
    return KeyState(True, by, updated_at if isinstance(updated_at, str) else "")


def parse_gateway(params: object) -> GatewayStatus:
    """The gateway value of one ``_kiro/governance/state`` push."""
    if not isinstance(params, Mapping) or "gateway" not in params:
        return DISABLED
    gateway = params["gateway"]
    if not isinstance(gateway, Mapping):
        return UNKNOWN
    state = gateway.get("state")
    if state == STATE_DISABLED:
        return DISABLED
    if state not in (STATE_GRACE, STATE_ENFORCED):
        return UNKNOWN
    url = gateway.get("url")
    if not isinstance(url, str) or not url:
        return UNKNOWN
    enforced_date = gateway.get("enforcedDate") if state == STATE_GRACE else None
    return GatewayStatus(
        state=state,
        url=url,
        enforced_date=enforced_date if isinstance(enforced_date, str) else "",
        key=_key_state(gateway.get("key")),
    )


# ── what local KAS processes reported ────────────────────────────────────────


@dataclass
class _Entry:
    """One local KAS runtime's latest push."""

    loop: asyncio.AbstractEventLoop
    status: GatewayStatus
    #: Whether the push carried a ``gateway`` field. A KAS without gateway support
    #: sends none, and its silence never hides a gateway another KAS reports.
    aware: bool
    #: Push order, process-wide: the newest aware push wins.
    seq: int


_lock = threading.Lock()
#: Every local KAS runtime that pushed, held weakly, with the loop its reader runs on.
_entries: "weakref.WeakKeyDictionary[AcpRuntime, _Entry]" = weakref.WeakKeyDictionary()
_order = itertools.count()
#: The newest aware push, kept after its runtime is gone so the dashboard still
#: shows the gateway (and that no agent runs to take a key) between chats.
_last_aware: GatewayStatus | None = None


def reset_for_tests() -> None:
    """Forget every push and runtime. Tests only."""
    global _last_aware
    with _lock:
        _entries.clear()
        _last_aware = None


def _is_remote(runtime: object) -> bool:
    """Whether *runtime* is a cloud sandbox's; an unreadable answer counts as remote."""
    return getattr(runtime, "is_cloud_sandbox", True) is not False


def _is_live(runtime: object) -> bool:
    is_alive = getattr(runtime, "is_alive", None)
    return (
        getattr(runtime, "_initialized", False) is True and callable(is_alive) and bool(is_alive())
    )


def _current_locked() -> GatewayStatus | None:
    aware = [
        (entry.seq, entry.status)
        for runtime, entry in list(_entries.items())
        if entry.aware and _is_live(runtime)
    ]
    if aware:
        return max(aware, key=lambda pair: pair[0])[1]
    if _last_aware is not None:
        return _last_aware
    return DISABLED if _entries else None


def note_push(runtime: AcpRuntime, params: object) -> None:
    """Record one ``_kiro/governance/state`` push from a KAS runtime's reader loop.

    A cloud sandbox's push describes another machine's gateway key, so it is ignored.
    Never raises: the reader loop routes every frame after this.
    """
    global _last_aware
    try:
        if _is_remote(runtime):
            return
        status = parse_gateway(params)
        aware = isinstance(params, Mapping) and "gateway" in params
        loop = asyncio.get_running_loop()
        with _lock:
            previous = _current_locked()
            _entries[runtime] = _Entry(loop, status, aware, next(_order))
            if aware:
                _last_aware = status
            current = _current_locked()
        if current is not None and (
            previous is None or (previous.state, previous.url) != (current.state, current.url)
        ):
            logger.info(
                "model gateway %s (url %s)",
                current.state,
                url_digest(current.url) if current.url else "none",
            )
    except Exception:  # noqa: BLE001 - one bad push must never stop the reader
        logger.debug("model gateway push not read", exc_info=True)


def current_status() -> GatewayStatus | None:
    """The gateway KAS reports, or ``None`` before any local KAS pushed.

    The newest push of a live local KAS that reports a gateway field; else the last
    such push of one that has ended; else ``disabled`` when only KAS without gateway
    support pushed.
    """
    with _lock:
        return _current_locked()


def _listed_methods(runtime: object) -> frozenset[str]:
    return _methods_in(getattr(runtime, "_agent_capabilities", None))


def _methods_in(caps: object) -> frozenset[str]:
    """The extension methods ``agentCapabilities._meta.kiro.extensionMethods`` lists."""
    meta = caps.get("_meta") if isinstance(caps, dict) else None
    kiro = meta.get("kiro") if isinstance(meta, dict) else None
    methods = kiro.get("extensionMethods") if isinstance(kiro, dict) else None
    if not isinstance(methods, list):
        return frozenset()
    return frozenset(m for m in methods if isinstance(m, str))


def serves_gateway_key(agent_capabilities: object) -> bool:
    """Whether an engine's ``agentCapabilities`` list ``_kiro/gateway/setKey``.

    Only an engine that takes a gateway key reports the gateway, so the reader loop
    reads its pushes; the capability decides, not the backend's name.
    """
    return METHOD_SET_KEY in _methods_in(agent_capabilities)


def _writers(method: str) -> list[tuple[AcpRuntime, asyncio.AbstractEventLoop]]:
    """The live local KAS runtimes that list *method*."""
    with _lock:
        candidates = [(runtime, entry.loop) for runtime, entry in list(_entries.items())]
    return [
        (runtime, loop)
        for runtime, loop in candidates
        if not _is_remote(runtime)
        and not loop.is_closed()
        and loop.is_running()
        and _is_live(runtime)
        and method in _listed_methods(runtime)
    ]


def can_write_keys() -> bool:
    """Whether a live local KAS takes ``setKey`` now."""
    return bool(_writers(METHOD_SET_KEY))


class KeyWriteError(Exception):
    """A key write that did not happen. ``reason`` is one of the ``REASON_*`` values.

    Its text names the reason only: never the key, the URL or KAS's message.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _reason_of(exc: BaseException) -> str:
    """The ``REASON_*`` a failed key request stands for, from KAS's error frame if any.

    An error answer carries its frame as ``AcpRuntimeError.rpc_error``; a timeout or
    a process that ended carries none.
    """
    frame = getattr(exc, "rpc_error", None)
    data = frame.get("data") if isinstance(frame, Mapping) else None
    error_type = data.get("errorType") if isinstance(data, Mapping) else None
    if error_type == ERROR_KEY_FILE_UNREADABLE:
        return REASON_KEY_FILE_UNREADABLE
    if error_type == ERROR_KEY_FILE_UNWRITABLE:
        return REASON_KEY_FILE_UNWRITABLE
    return REASON_REFUSED if isinstance(frame, Mapping) else REASON_FAILED


#: Headroom over :data:`REQUEST_TIMEOUT_SECS` for the whole send, which also covers
#: the bounded stdin write before the answer wait starts and the hop to the loop.
_SEND_BOUND_SLACK_SECS = 5.0


async def _send(
    runtime: AcpRuntime, loop: asyncio.AbstractEventLoop, method: str, params: dict[str, str]
) -> None:
    """Send *method* on the runtime's own loop and wait for KAS's answer, bounded."""
    work = runtime._send_and_await(method, params, REQUEST_TIMEOUT_SECS, translate=False)
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    bound = REQUEST_TIMEOUT_SECS + _SEND_BOUND_SLACK_SECS
    if running is loop:
        await asyncio.wait_for(work, bound)
    else:
        future = asyncio.run_coroutine_threadsafe(work, loop)
        try:
            await asyncio.wait_for(asyncio.wrap_future(future), bound)
        finally:
            future.cancel()


async def _send_to_every_writer(method: str, params: dict[str, str]) -> None:
    """Send *method* to every local KAS that lists it, all at once.

    Every process gets it, because each one forgets the key it holds only after its
    own write. Succeeds when at least one process answered; otherwise raises
    :class:`KeyWriteError` with the first failure's reason.
    """
    writers = _writers(method)
    if not writers:
        raise KeyWriteError(REASON_NO_AGENT)
    outcomes = await asyncio.gather(
        *(_send(runtime, loop, method, params) for runtime, loop in writers),
        return_exceptions=True,
    )
    failures = [outcome for outcome in outcomes if isinstance(outcome, BaseException)]
    for failure in failures:
        if isinstance(failure, asyncio.CancelledError):
            raise failure
        logger.warning("model gateway %s failed: %s", method, _reason_of(failure))
    if len(failures) == len(outcomes):
        raise KeyWriteError(_reason_of(failures[0]))


def _note_key(url: str, key: KeyState) -> None:
    """Show the key state KAS will push next, until the push lands."""
    global _last_aware

    def with_key(status: GatewayStatus) -> GatewayStatus:
        if status.url != url:
            return status
        return GatewayStatus(status.state, status.url, status.enforced_date, key)

    with _lock:
        for entry in _entries.values():
            entry.status = with_key(entry.status)
        if _last_aware is not None:
            _last_aware = with_key(_last_aware)


async def set_key(url: str, key: str) -> None:
    """Hand KAS *key* for *url*. Raises :class:`KeyWriteError`."""
    await _send_to_every_writer(METHOD_SET_KEY, {"url": url, "key": key})
    _note_key(url, KeyState(True, UPDATED_BY_USER))


async def remove_key(url: str) -> None:
    """Ask KAS to delete the key it stores for *url*. Raises :class:`KeyWriteError`."""
    await _send_to_every_writer(METHOD_REMOVE_KEY, {"url": url})
    _note_key(url, KeyState(False))


def is_secure_url(url: str) -> bool:
    """Whether a key may go to *url*: KAS sends it to the gateway, so ``https://`` only."""
    return url.startswith("https://")


def snapshot() -> dict[str, Any]:
    """What the dashboard shows: KAS's gateway and whether a key is stored. No key.

    ``canEnterKey`` is False for a gateway URL that is not ``https://``, with
    ``insecureUrl`` True, so the dashboard says why before a key is typed.
    """
    status = current_status()
    uses_gateway = status is not None and status.uses_gateway
    key = status.key if status is not None and uses_gateway else None
    secure = status is not None and is_secure_url(status.url)
    return {
        "state": status.state if status is not None else STATE_NONE,
        "url": status.url if status is not None and uses_gateway else "",
        "enforcedDate": status.enforced_date if status is not None and uses_gateway else "",
        "key": (
            None
            if key is None
            else {"stored": key.stored, "updatedBy": key.updated_by, "updatedAt": key.updated_at}
        ),
        "canEnterKey": uses_gateway and secure and can_write_keys(),
        "insecureUrl": uses_gateway and not secure,
    }
