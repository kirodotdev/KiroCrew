"""Telegram channel startup -- wired into the gateway boot.

``maybe_start_telegram`` is the single guarded entry point. When the channel is
enabled + credentialed it builds the :class:`TelegramDispatcher` +
:class:`TelegramTransport` + the low-level :class:`TelegramClient`, wires the
client's inbound long-poll into ``transport.receive`` (authorize + normalize)
and its inline-button presses into ``dispatcher.on_callback``, then starts
polling via ``transport.connect()``. Failures are logged and swallowed so a
Telegram problem never takes down the gateway.

The turn itself runs on the shared ``TurnDriver`` (credential/exfil redaction +
tool-approval ladder + SEL audit) via the dispatcher -- no hand-rolled loop.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from kiro_crew.messaging.driver import APPROVAL_AUTO, APPROVAL_INTERACTIVE
from kiro_crew.messaging.queue_drain import unregister_drain
from kiro_crew.messaging.spawn_approval_delivery import (
    SpawnApprovalDeliveryHook,
    register_channel_delivery,
    unregister_channel_delivery,
)
from kiro_crew.telegram.client import TelegramAuthError, TelegramClient, _resolve_proxy
from kiro_crew.telegram.commands import bot_command_payload
from kiro_crew.telegram.transport import TelegramTransport
from kiro_crew.telegram.transport_dispatch import _CHANNEL, TelegramDispatcher

if TYPE_CHECKING:
    from collections.abc import Callable

    from kiro_crew.slack.gateway import GatewayOrchestrator

logger = logging.getLogger(__name__)


def _client_close_hook(
    dispatcher: TelegramDispatcher, delivery_hook: SpawnApprovalDeliveryHook
) -> "Callable[[], None]":
    """What the client runs when it closes: retire this dispatcher's two registrations.

    Its spawn-approval delivery, so the host spawn gate stops routing to it. And its
    queue drain, so nothing calls it after the channel is off: a drain waiting on a
    held lease (``messaging.queue_drain.drain_when_free``) looks the drain up when the
    lease frees, and a stale dispatcher would dequeue and answer queued messages on a
    channel the operator disabled -- its HTTP session reopens on the next request.

    Both are compare-and-drop against this dispatcher's own objects, so a restart
    whose replacement already registered keeps its registrations. The drain compares
    equal across bound-method accesses, so a fresh ``dispatcher._drain_queue`` names
    the one ``__init__`` registered.
    """
    drain_hook = dispatcher._drain_queue

    def _on_close() -> None:
        unregister_channel_delivery("telegram", delivery_hook)
        unregister_drain(_CHANNEL, drain_hook)

    return _on_close


def _resolve_approval_mode(orch: "GatewayOrchestrator") -> str:
    """Resolve the transport approval mode (mirrors the Slack path, neutral).

    YOLO -> auto-approve; otherwise the CLI ``--approval`` override or the
    configured ``agent.approval_mode`` decides, collapsing anything that isn't
    ``auto`` to interactive (deny-by-default unless a decider/hook approves).
    """
    if getattr(orch, "_approval_mode", None) == "yolo":
        return APPROVAL_AUTO
    mode = getattr(orch, "_approval_mode", None) or orch._cfg.agent.approval_mode
    return APPROVAL_AUTO if mode == APPROVAL_AUTO else APPROVAL_INTERACTIVE


async def maybe_start_telegram(orch: "GatewayOrchestrator") -> "TelegramClient | None":
    """Start the Telegram channel if enabled + credentialed; else no-op.

    Returns the running client (so the gateway can ``close()`` it on shutdown)
    or None. The transport + dispatcher stay alive via the client's handler
    references. Token / enabled / allowed_user_ids are read once in the
    orchestrator's constructor and consumed off ``orch`` here.
    """
    if not getattr(orch, "_telegram_enabled", False):
        return None
    bot_token = getattr(orch, "_telegram_bot_token", "")
    if not bot_token:
        return None

    client: "TelegramClient | None" = None
    try:
        assert orch.sessions is not None and orch.ctx_builder is not None

        allowed_ids: set[int] = set(getattr(orch, "_telegram_allowed_user_ids", []) or [])
        if not allowed_ids:
            logger.warning(
                "Telegram: allowed_user_ids is empty — the bot is globally "
                "reachable but will REJECT all messages (fail closed). Add your "
                "numeric Telegram user_id to telegram.allowed_user_ids to enable."
            )

        dispatcher = TelegramDispatcher(
            sessions=orch.sessions,
            ctx_builder=orch.ctx_builder,
            cfg=orch._cfg,
            allowed_user_ids=allowed_ids,
            agent=None,
            conv_log=getattr(orch, "conv_log", None),
            approval_mode=_resolve_approval_mode(orch),
            # The services behind /cron, /spawn and /task. All three are
            # initialized earlier in ``GatewayOrchestrator.run`` than
            # ``_start_channel_transports``, so reading them here gets the live
            # object rather than a captured None; ``getattr`` keeps a partially
            # constructed orchestrator (tests, a pod without a runner) working,
            # and each command reports its own absence rather than failing mute.
            cron_service=getattr(orch, "cron_svc", None),
            subagent_manager=getattr(orch, "subagent_mgr", None),
            task_runner=getattr(orch, "task_runner", None),
        )
        client = TelegramClient(
            token=bot_token,
            on_callback=dispatcher.on_callback,
            # Reading the OS proxy settings blocks, so it runs off the loop.
            proxy=await asyncio.to_thread(_resolve_proxy) or "",
        )
        transport = TelegramTransport(
            client,
            allowed_user_ids=allowed_ids,
            allow_forum=bool(getattr(orch, "_telegram_allow_forum", False)),
            allowed_forum_chat_ids=list(
                getattr(orch, "_telegram_allowed_forum_chat_ids", []) or []
            ),
            dispatch=dispatcher.handle_message,
        )
        # Inbound: client long-poll -> transport.receive (authorize + normalize)
        # -> dispatcher.handle_message (drive the turn on the shared TurnDriver).
        # set_message_handler avoids the client<->transport construction cycle.
        client.set_message_handler(transport.receive)
        dispatcher.client = client
        # Handed to the dispatcher so its config applier can push a reloaded
        # allow-list at the live transport instead of waiting for a restart.
        dispatcher.transport = transport

        # Channel-side spawn-approval delivery. Register this
        # dispatcher's in-channel Approve/Deny/Trust prompt as the "telegram"
        # surface the host spawn gate consults before its Slack-DM/dashboard
        # fallback, and retire it when the client shuts down so the gate stops
        # routing to a dispatcher that is going away. Idempotent: a restart
        # replaces this channel's own hook.
        # The hook is bound ONCE and the same object is handed to both calls, so the
        # close is a compare-and-drop: a restart whose replacement hook already took
        # the slot is not unregistered by this (older) client's close.
        delivery_hook = dispatcher.deliver_spawn_approval
        register_channel_delivery("telegram", delivery_hook)
        client.on_close = _client_close_hook(dispatcher, delivery_hook)

        # Prove the token with an authenticated call BEFORE reporting the
        # channel as connected — transport.connect() only schedules the
        # polling task, so without this a bad/revoked token would show
        # "Connected" in settings while the bot receives nothing. A rejected
        # token (TelegramAuthError) is fatal and lands in the except below;
        # a transport error means we're merely offline, which is NOT a bad
        # token: start polling anyway (it backs off and retries) and report
        # not-connected until the first successful poll flips the status.
        token_ok = False
        startup_error = ""
        try:
            me = await client.get_me()
            token_ok = True
            # Gates @BotUsername suffix stripping in command parsing (see
            # telegram/commands.py._strip_bot_mention): without this, a
            # command addressed to a DIFFERENT bot in the same group would be
            # mistaken for ours.
            dispatcher.bot_username = me.get("username", "") or ""
            # Gates the "replied to the bot" half of the forum activation gate
            # (see TelegramDispatcher.bot_id): a reply to a DIFFERENT bot in the
            # same Topic must not read as addressing us.
            dispatcher.bot_id = int(me.get("id", 0) or 0)
        except TelegramAuthError:
            raise
        except Exception as exc:
            startup_error = f"Telegram unreachable at startup ({type(exc).__name__})"
            logger.warning("%s — starting polling anyway (will retry).", startup_error)

        if token_ok:
            # Publish the "/" autocomplete menu so the commands are discoverable
            # in the Telegram client instead of only via /help. Best-effort and
            # gated on a proven token: a failure here costs autocomplete, never
            # the channel, and an unreachable Telegram would fail anyway.
            try:
                await client.set_my_commands(bot_command_payload())
            except Exception:
                logger.warning("Telegram: setMyCommands failed", exc_info=True)

        await transport.connect()  # starts the long-polling loop
        assert client is not None  # constructed above; narrows the Optional for mypy
        if orch.dashboard_state is not None:
            orch.dashboard_state.register_channel_transport(transport)
            orch.dashboard_state.telegram_connected = token_ok
            orch.dashboard_state.telegram_connect_error = "" if token_ok else startup_error

            # Keep the badge truthful after startup: the polling loop reports
            # persistent getUpdates failures (e.g. token revoked mid-session)
            # and recovery through this callback, deduped on state change.
            state = orch.dashboard_state

            def _on_status(healthy: bool, reason: str) -> None:
                state.telegram_connected = healthy
                state.telegram_connect_error = "" if healthy else reason[:120]

            client._last_status = token_ok  # transitions relative to boot state
            client.on_status = _on_status
        logger.info("Telegram channel started (transport path, long-polling).")
        return client
    except Exception as exc:
        if orch.dashboard_state is not None:
            # TelegramAuthError carries a fixed, token-free message; for
            # anything else surface only the exception class (aiohttp error
            # strings can embed the request URL, which contains the token).
            reason = str(exc) if isinstance(exc, TelegramAuthError) else type(exc).__name__
            orch.dashboard_state.telegram_connect_error = reason[:120]
        # Don't leak the aiohttp session (opened by getMe) when startup
        # fails — the client is not returned, so nothing else would close it.
        if client is not None:
            try:
                await client.close()
            except Exception:
                logger.debug("Telegram client close after failed start", exc_info=True)
        logger.exception("Failed to start Telegram channel; continuing without it.")
        return None
