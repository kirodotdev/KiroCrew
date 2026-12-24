"""The admission of a remote (``url``) MCP server's subscriptions (§4.11.4): a
subscribe's (:func:`_describe_remote_record`) and a restore's (:func:`_dormant_keys`),
for :class:`~kiro_crew.mcp_gateway.resource_subscriptions.ResourceSubscriptionService`.

What it reads from :mod:`kiro_crew.mcp_gateway.resource_subscriptions` (the refusal
codes, ``SubscribeRefused`` and the remote helpers) it looks up at call time, so a
patch of that module reaches it.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, Optional

from kiro_crew.mcp_gateway.resource_holder import HolderPaused
from kiro_crew.mcp_gateway.resource_subscription_store import TRANSPORT_HTTP, HolderRecord

if TYPE_CHECKING:
    from kiro_crew.mcp_gateway.resource_holder_http import RemoteEntry
    from kiro_crew.mcp_gateway.resource_subscriptions import ResourceSubscriptionService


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
    except SessionNotLive:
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
    sign_in = rs._sign_in_or_retry(entry, server)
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
    :data:`~kiro_crew.mcp_gateway.resource_subscriptions.RESTORE_CHECK_SECS`: one
    stalled checkout leaves its own record dormant (the reviver asks again) and
    holds up no other.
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
    #: waits on the same one, so a stuck read never takes a second worker.
    # Kept until a pass consumes its answer for that same record (one that finishes
    # between passes is not lost), and dropped once the record was replaced.
    in_flight: dict[Any, "tuple[HolderRecord, asyncio.Future[Any]]"] = service.__dict__.setdefault(
        "_restore_checks", {}
    )

    async def one(record: HolderRecord) -> "bool | str | BaseException":
        held = in_flight.get(record.key)
        if held is None or held[0] is not record:
            held = in_flight[record.key] = (record, asyncio.ensure_future(asked(record)))
        pending = held[1]
        await asyncio.wait({pending}, timeout=rs.RESTORE_CHECK_SECS)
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
