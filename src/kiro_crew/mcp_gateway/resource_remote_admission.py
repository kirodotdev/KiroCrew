"""The admission of a subscribe on a remote (``url``) MCP server (§4.11.4), for
:meth:`ResourceSubscriptionService._describe_remote
<kiro_crew.mcp_gateway.resource_subscriptions.ResourceSubscriptionService._describe_remote>`.

What it reads from :mod:`kiro_crew.mcp_gateway.resource_subscriptions` (the refusal
codes, ``SubscribeRefused`` and the remote helpers) it looks up at call time, so a
patch of that module reaches it.
"""

from __future__ import annotations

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
