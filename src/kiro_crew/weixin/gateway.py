"""Weixin (iLink) channel startup -- wired into the gateway boot.

``maybe_start_weixin`` is the single guarded entry point. When the channel is
enabled + credentialed (bot token + account id, obtained via the Settings QR
flow) it builds the :class:`WeixinDispatcher` + :class:`WeixinTransport` +
low-level :class:`WeixinClient`, then starts the iLink long-poll via
``transport.connect()``. Failures are logged and swallowed so a Weixin problem
never takes down the gateway (mirrors the Telegram/WeCom paths).
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from kiro_crew.config.paths import data_home
from kiro_crew.messaging.driver import APPROVAL_AUTO, APPROVAL_INTERACTIVE
from kiro_crew.weixin.client import (
    ILINK_BASE_URL,
    ContextTokenStore,
    SyncCursorStore,
    TypingTicketCache,
    WeixinClient,
    _resolve_proxy,
)
from kiro_crew.weixin.transport import WeixinTransport
from kiro_crew.weixin.transport_dispatch import WeixinDispatcher

if TYPE_CHECKING:
    from kiro_crew.slack.gateway import GatewayOrchestrator

logger = logging.getLogger(__name__)


def _resolve_approval_mode(orch: "GatewayOrchestrator") -> str:
    if getattr(orch, "_approval_mode", None) == "yolo":
        return APPROVAL_AUTO
    mode = getattr(orch, "_approval_mode", None) or orch._cfg.agent.approval_mode
    return APPROVAL_AUTO if mode == APPROVAL_AUTO else APPROVAL_INTERACTIVE


async def maybe_start_weixin(orch: "GatewayOrchestrator") -> "WeixinClient | None":
    """Start the Weixin channel if enabled + credentialed; else no-op."""
    if not getattr(orch, "_weixin_enabled", False):
        return None
    # NOTE: ``_weixin_enabled`` already folds in token+account_id (see
    # GatewayOrchestrator), so both are guaranteed non-empty past the guard.
    # A factory-level "enabled but not credentialed" INFO log here would be
    # unreachable for the same reason; the reachable equivalent for WeCom lives
    # in ``_start_channel_transports``, generalized to all channels there.
    token = getattr(orch, "_weixin_token", "")
    account_id = getattr(orch, "_weixin_account_id", "")

    try:
        assert orch.sessions is not None and orch.ctx_builder is not None
        base_url = getattr(orch, "_weixin_base_url", "") or ILINK_BASE_URL
        dm_policy = getattr(orch, "_weixin_dm_policy", "allowlist")
        allowed = set(getattr(orch, "_weixin_allowed_user_ids", []) or [])
        # Resolve through data_home() so KIROCREW_HOME (isolated profiles, the
        # dev backend, tests) is honoured. A hardcoded expanduser() would write
        # peer context state into the DEFAULT home, letting separate profiles
        # overwrite each other's reply state.
        home = getattr(orch, "_weixin_home", "") or str(data_home())

        if dm_policy == "allowlist" and not allowed:
            logger.warning(
                "weixin: dm_policy=allowlist with an empty allow-list — the bot "
                "will REJECT all DMs (fail closed). Add user ids to authorize."
            )

        ctx_store = ContextTokenStore(home)
        typing_cache = TypingTicketCache()
        # Reading the OS proxy settings blocks, so it runs off the loop.
        proxy = await asyncio.to_thread(_resolve_proxy) or ""
        client = WeixinClient(token=token, base_url=base_url, account_id=account_id, proxy=proxy)
        dispatcher = WeixinDispatcher(
            sessions=orch.sessions,
            ctx_builder=orch.ctx_builder,
            cfg=orch._cfg,
            account_id=account_id,
            ctx_store=ctx_store,
            typing_cache=typing_cache,
            conv_log=getattr(orch, "conv_log", None),
            approval_mode=_resolve_approval_mode(orch),
        )
        dispatcher.client = client
        transport = WeixinTransport(
            client,
            account_id=account_id,
            ctx_store=ctx_store,
            allowed_user_ids=allowed,
            dm_policy=dm_policy,
            dispatch=dispatcher.handle_message,
            cursor_store=SyncCursorStore(home),
            # A steered message is answered once the session it was folded into
            # is idle; the session manager counts every channel's turns.
            session_busy=orch.sessions.is_busy,
        )
        # The dispatcher's config applier pushes reloaded authorization fields at
        # the transport; wired after construction, like ``client``, and BEFORE
        # connect(): the applier treats a missing holder as "not built yet, it
        # will read the fresh section", which is false once the transport exists
        # — an allow-list revocation dispatched while connect() is awaited would
        # be dropped and the boot roster kept.
        dispatcher.transport = transport
        await transport.connect()  # starts the iLink long-poll loop
        if orch.dashboard_state is not None:
            orch.dashboard_state.register_channel_transport(transport)
            # Surface live connection state to GET /api/weixin/config.
            state = orch.dashboard_state
            state.weixin_connected = True
            state.weixin_connect_error = ""

            # Keep the badge truthful across the channel's lifetime: an
            # unexpected poll-loop death flips it off with the reason instead
            # of reporting the startup outcome forever.
            def _on_state(connected: bool, error: str) -> None:
                state.weixin_connected = connected
                state.weixin_connect_error = error[:120]

            transport.on_state_change = _on_state
        logger.info("Weixin channel started (transport path, iLink long-polling).")
        return client
    except Exception as exc:
        logger.exception("Failed to start Weixin channel; continuing without it.")
        if orch.dashboard_state is not None:
            orch.dashboard_state.weixin_connected = False
            orch.dashboard_state.weixin_connect_error = str(exc)[:120]
        return None
