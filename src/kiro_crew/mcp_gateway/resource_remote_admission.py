"""The admission of a remote (``url``) MCP server's subscriptions (§4.11.4): a
subscribe's (:func:`_describe_remote_record`) and a restore's (:func:`_dormant_keys`),
for :class:`~kiro_crew.mcp_gateway.resource_subscriptions.ResourceSubscriptionService`.

What it reads from :mod:`kiro_crew.mcp_gateway.resource_subscriptions` (the refusal
codes, ``SubscribeRefused`` and the remote helpers) it looks up at call time, so a
patch of that module reaches it.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, Iterable, Optional

from kiro_crew.mcp_gateway.resource_holder import HolderPaused
from kiro_crew.mcp_gateway.resource_subscription_store import TRANSPORT_HTTP, HolderRecord

if TYPE_CHECKING:
    from kiro_crew.mcp_gateway.resource_holder import ResourceHolder
    from kiro_crew.mcp_gateway.resource_holder_http import RemoteEntry
    from kiro_crew.mcp_gateway.resource_subscriptions import ResourceSubscriptionService, _Listener

#: The longest a restore pass waits on a record whose last check answered slowly:
#: it waits twice that check's time, from the base bound up to this.
RESTORE_CHECK_MAX_SECS = 60.0
#: Restore checks running at once, ones a pass gave up on included: a stalled read
#: holds a worker thread until it returns, so no more start past this.
RESTORE_READS_MAX = 4


def _check_bound(last_took: float) -> float:
    """How long a pass waits on a record's check, given how long its last one took."""
    from kiro_crew.mcp_gateway import resource_subscriptions as rs

    return min(RESTORE_CHECK_MAX_SECS, max(rs.RESTORE_CHECK_SECS, 2 * last_took))


def _sign_in_or_retry(entry: RemoteEntry, server: str) -> str:
    """*entry*'s sign-in key; a provider lookup that fails is a retry, never the helper."""
    from kiro_crew.mcp_gateway import resource_subscriptions as rs
    from kiro_crew.mcp_gateway.resource_holder_http import entry_sign_in
    from kiro_crew.platform.context import PlatformCompositionError

    try:
        return entry_sign_in(entry)
    except PlatformCompositionError:
        raise
    except Exception as exc:  # noqa: BLE001 - an edition provider that cannot be read now
        raise rs.SubscribeRefused(
            f"{server!r}'s sign-in provider cannot be read right now; subscribe again shortly",
            rs.REFUSED_GATEWAY_UNAVAILABLE,
        ) from exc


async def _describe_remote_record(
    service: "ResourceSubscriptionService", session_key: str, server: str
) -> Optional[HolderRecord]:
    """The record for a remote server (§4.11.4), ``None`` when *server* is not a url entry."""
    from kiro_crew.mcp_gateway import resource_subscriptions as rs

    if service._remote_entry is None:
        return None
    from kiro_crew.mcp_gateway.resource_holder_http import SessionNotLive

    try:
        entry = await service._remote_entry(session_key, server)
    except SessionNotLive as exc:
        if service._remote_only:  # no daemon to answer: the lookup did not complete
            raise rs.SubscribeRefused(
                f"this session's runtime is not running, so {server!r} cannot be checked now",
                rs.REFUSED_GATEWAY_UNAVAILABLE,
            ) from exc
        entry = None  # no runtime: the daemon's attachment check answers
    if entry is None:
        return None
    if entry.tools_denied:
        raise rs.SubscribeRefused(rs._tools_denied_reason(server), rs.REFUSED_DENIED)
    if off := service._remote_off(service._settings()):
        raise rs.SubscribeRefused(
            f"{server!r} is a remote MCP server, and {off}", rs.REFUSED_REMOTE_DISABLED
        )
    if entry.unsupported:
        raise rs.SubscribeRefused(
            f"{server!r} cannot be subscribed: {entry.unsupported}",
            rs.REFUSED_TRANSPORT_UNSUPPORTED,
        )
    if service._remote_connector is not None:
        from kiro_crew.mcp_gateway.resource_holder_http import AddressLookupUnavailable

        try:
            await service._remote_connector(entry.url)
        except AddressLookupUnavailable as exc:
            raise rs.SubscribeRefused(
                f"{server!r}'s address cannot be looked up right now; subscribe again shortly",
                rs.REFUSED_GATEWAY_UNAVAILABLE,
            ) from exc
        except Exception as exc:  # noqa: BLE001 - UnfurlRejected or a lookup failure
            raise rs.SubscribeRefused(
                f"{server!r} cannot be subscribed: its url did not pass the address check "
                f"({type(exc).__name__})",
                rs.REFUSED_TRANSPORT_UNSUPPORTED,
            ) from exc
    sign_in = _sign_in_or_retry(entry, server)
    try:
        factory: Any = service._remote_tokens  # entry_aware factories take keywords
        if factory is None:
            stored = None
        elif getattr(factory, "entry_aware", False):
            from kiro_crew.mcp_gateway.resource_holder_http import reader_owner

            remote_entry = service._remote_entry

            async def live() -> Optional["RemoteEntry"]:
                return await remote_entry(session_key, server)

            # The link this subscribe opens shares this reader and its bearer;
            # the helper comes only from the session's own entry, read live.
            stored = await factory(
                entry.url,
                lookup=live,
                sign_in=sign_in,
                owner=reader_owner(session_key, server),
                admission=True,
                # Verified just now: stands if the runtime goes before the read.
                entry=entry,
            )()
        else:
            stored = await factory(entry.url)()
    except ConnectionError as exc:  # the sign-in cannot be had right now: try again
        raise rs.SubscribeRefused(
            f"{server!r}'s sign-in cannot be used right now ({exc}); subscribe again shortly",
            rs.REFUSED_GATEWAY_UNAVAILABLE,
        ) from exc
    except HolderPaused as exc:  # no sign-in, or this session's own entry refused now
        own = exc.code in (rs.REFUSED_DENIED, rs.REFUSED_SERVER_NOT_ATTACHED)
        raise rs.SubscribeRefused(
            f"{server!r}: {exc}", exc.code if own else rs.REFUSED_NOT_SIGNED_IN
        ) from exc
    if stored is None:
        import os

        why = (
            "; its headersHelper is not run on Windows"
            if entry.helper_declared and os.name == "nt"
            else ""
        )
        raise rs.SubscribeRefused(
            f"{server!r} has no sign-in this build can present to a remote server{why}",
            rs.REFUSED_NOT_SIGNED_IN,
        )
    return HolderRecord(
        session_key=session_key,
        channel_id="",
        server=server,
        register={},
        initialize={},
        transport=TRANSPORT_HTTP,
        url=entry.url,
        agent=entry.agent,
        work_dir=entry.work_dir,
        backend=entry.backend,
        sign_in=sign_in,
        admitted_entry=entry,
    )


async def _dormant_keys(
    service: "ResourceSubscriptionService", records: list[HolderRecord], settings: Any
) -> dict[tuple[str, str], str]:
    """The stored remote records a restore leaves unstarted (§4.11), with why.

    The records are checked side by side, each within
    :data:`~kiro_crew.mcp_gateway.resource_subscriptions.RESTORE_CHECK_SECS` (or
    twice its last check's time, up to :data:`RESTORE_CHECK_MAX_SECS`): one stalled
    checkout leaves its own record dormant (the reviver asks again) and holds up no
    other, and at most :data:`RESTORE_READS_MAX` checks run at once.
    """
    from kiro_crew.mcp_gateway import resource_subscriptions as rs

    check = service._remote_still_admitted
    off = service._remote_off(settings)
    remote = [r for r in records if r.remote]
    if off or check is None:
        return {r.key: off or rs._REMOTE_OFF for r in remote}

    asked = check
    #: One check in flight per record: a pass that times out leaves it running (a
    #: thread blocked on a stalled checkout cannot be cancelled) and the next pass
    #: waits on the same one, so a stuck read never takes a second worker. An
    #: answer that came in before this pass is dropped and asked again (the entry
    #: may have changed since); the next wait is sized to how long it took.
    in_flight: dict[Any, Any] = service.__dict__.setdefault("_restore_checks", {})
    #: Every check still running, ones dropped with their record included.
    running: set[Any] = service.__dict__.setdefault("_restore_reads", set())
    took: dict[Any, float] = service.__dict__.setdefault("_restore_check_took", {})
    held_now = getattr(service, "_records", None)
    if held_now is not None:
        # Against the service's records, not this call's (a reviver checks one at a
        # time): a removed record's timing goes, every other one's is kept.
        for gone in set(took) - set(held_now):
            del took[gone]
    loop = asyncio.get_running_loop()
    #: Passes are counted, not timed: a coarse clock (Windows) gives an answer that
    #: came in between two passes the same reading as the next pass's start.
    passes: list[int] = service.__dict__.setdefault("_restore_passes", [0])
    passes[0] += 1
    this_pass = passes[0]

    def start(record: HolderRecord) -> "tuple[HolderRecord, asyncio.Future[Any], list[int]]":
        begun, done_in = loop.time(), []
        future = asyncio.ensure_future(asked(record))
        running.add(future)

        def finished(f: "asyncio.Future[Any]") -> None:
            running.discard(f)
            done_in.append(passes[0])  # the pass that was last to start
            took[record.key] = loop.time() - begun
            if not f.cancelled():
                f.exception()  # retrieved: a dropped one logs no unretrieved error

        future.add_done_callback(finished)
        return record, future, done_in

    async def one(record: HolderRecord) -> "bool | str | BaseException":
        held = in_flight.get(record.key)
        if held is not None and (held[0] is not record or (held[2] and held[2][0] < this_pass)):
            held = None  # another record now, or an answer from before this pass
        deadline = loop.time() + _check_bound(took.get(record.key, 0.0))
        if held is None:
            # At the cap, it waits for a running check to end, within its own bound.
            while len(running) >= RESTORE_READS_MAX:
                left = deadline - loop.time()
                if left <= 0:
                    return TimeoutError("too many restore checks are still running")
                await asyncio.wait(set(running), timeout=left, return_when=asyncio.FIRST_COMPLETED)
            held = in_flight[record.key] = start(record)
        pending = held[1]
        await asyncio.wait({pending}, timeout=max(0.0, deadline - loop.time()))
        if not pending.done():
            # Still in flight: the next pass waits on the same check.
            return TimeoutError("the restore check did not answer in time")
        # Finished, with an answer or a failure (a TimeoutError of its own too): it is
        # consumed, so a failed check is asked again on the next pass.
        failure = (
            ConnectionError("the restore check was cancelled")
            if pending.cancelled()
            else pending.exception()
        )
        answer = failure if failure is not None else pending.result()
        if in_flight.get(record.key) is held:
            del in_flight[record.key]  # consumed
        return answer

    answers = await asyncio.gather(*(one(r) for r in remote))
    dormant: dict[tuple[str, str], str] = {}
    for record, admitted in zip(remote, answers):
        if isinstance(admitted, BaseException):
            # Not a missing server: the check failed or stalled, and the reviver asks again.
            dormant[record.key] = (
                f"the remote server {record.server!r} could not be checked now; "
                "it resumes on its own once the check succeeds"
            )
        elif isinstance(admitted, str) and admitted:
            dormant[record.key] = admitted  # the entry is there: its own cause
        elif admitted is not True:
            dormant[record.key] = (
                f"this session does not have the remote server {record.server!r} at that "
                "url now; it resumes if the entry names that url again, or unsubscribe "
                "these and subscribe again on the new one"
            )
    return dormant


async def _save_event_state(
    service: "ResourceSubscriptionService", key: Any, uri: str, state: dict[str, Any]
) -> bool:
    """Write *uri*'s new event cursor and seen ids; whether the store has them
    (:meth:`ResourceSubscriptionService._event_state_moved`)."""
    from kiro_crew.mcp_gateway import resource_subscriptions as rs

    async with service._write_lock:
        record = service._records.get(key)
        if service._closed or service._unreadable or record is None:
            return False
        if uri not in record.uris:
            # Its subscribe has not committed yet: that commit takes the
            # holder's state, so nothing is lost by not writing it here.
            return True
        proposed = rs._copy_record(record)
        proposed.event_state[uri] = state
        try:
            await asyncio.to_thread(service._store.put, proposed)
        except (OSError, rs.StoreUnreadable) as exc:
            rs.logger.warning(
                "resource subscriptions: could not record an event cursor: %s",
                type(exc).__name__,
            )
            return False
        service._records[key] = proposed
        return True


def _start_remote_holder(
    service: "ResourceSubscriptionService",
    record: HolderRecord,
    listener: "_Listener",
    *,
    uris: Iterable[str],
    resumed: bool,
    awaiting_subscribe: bool,
) -> "ResourceHolder":
    """Start the remote holder for *record* on *service* (for
    :meth:`~kiro_crew.mcp_gateway.resource_subscriptions.ResourceSubscriptionService._start_holder`).
    """
    from kiro_crew.mcp_gateway.resource_holder_http import (
        RemoteResourceHolder,
        RemoteTarget,
        provider_token_reader,
        reader_owner,
        vetted_connector,
    )

    factory: Any = service._remote_tokens or provider_token_reader
    sign_in = record.sign_in
    if getattr(factory, "entry_aware", False):
        remote_entry = service._remote_entry
        session_key, server = record.session_key, record.server

        async def lookup() -> Optional[RemoteEntry]:
            return None if remote_entry is None else await remote_entry(session_key, server)

        tokens = factory(
            record.url,
            lookup=lookup,
            sign_in=sign_in,
            owner=reader_owner(session_key, server),
            entry=record.admitted_entry,
        )
    else:
        tokens = factory(record.url)
    holder = RemoteResourceHolder(
        RemoteTarget(session_key=record.session_key, server=record.server, url=record.url),
        listener,
        sign_in=sign_in,
        tokens=tokens,
        connector=service._remote_connector or vetted_connector,
        uris=tuple(uris),
        resumed=resumed,
        awaiting_subscribe=awaiting_subscribe,
        ping_interval_secs=service._ping_interval,
        reconnect_delay_secs=service._reconnect_delay,
        event_state=record.event_state,
    )
    listener.holder = holder  # type: ignore[assignment]
    service._holders[record.key] = holder  # type: ignore[assignment]
    holder.start()
    return holder  # type: ignore[return-value]
