"""Start and stop bot messaging on a channel host of its own.

Called from :func:`kiro_crew.channel_host.boot.start_channel_host` at every
gateway start; it runs while the ``bot_messaging`` Feature Preview is on (read at
start), whatever ``mcp_events`` and ``slack_v2`` say: the host it starts polls the
server's events itself. It needs no
``channel_servers.servers`` entry: the server is the packaged
``kirocrew_channel_bot_messaging``, and every Bot record is one of its bots.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

#: Bot messaging's name among :mod:`kiro_crew.pre_exec_stops`.
PRE_EXEC_NAME = "bot-messaging"

#: The switch as this gateway read it at start, for
#: ``/api/status``: Settings asks for a restart only when the saved switch differs
#: from it, so a channels policy that refuses the server shows no restart.
started_with_preview = False


async def start_bot_messaging(orch: Any, permitted: Callable[[str], bool]) -> None:
    """Start bot messaging as a detached task on *orch*; a no-op when off or already running.

    Never holds the gateway's start: the server starts in that task, and until it
    listens the status route says it is not connected, with any error.
    """
    from kiro_crew.channel_host import bot_messaging

    task = getattr(orch, "_bot_messaging_task", None)
    if task is not None and not task.done():
        return
    cfg = getattr(orch, "_cfg", None)
    from kiro_crew.edition_locks import preview_gate

    global started_with_preview
    started_with_preview = cfg is not None and preview_gate(bot_messaging.PREVIEW_NAME, cfg, logger)
    bot_messaging.set_not_started(None)
    if not started_with_preview:
        return
    if not await asyncio.to_thread(permitted, bot_messaging.SERVER):
        logger.warning("bot messaging: not permitted by the channels policy")
        # A restart under the same policy changes nothing: say why instead.
        bot_messaging.set_not_started(bot_messaging.POLICY_REFUSED)
        return
    chat = bot_messaging.BotMessaging(bot_messaging.state_root(), bot_messaging.Install())
    bot_messaging.set_running(chat)

    async def _run() -> None:
        try:
            await _run_bot_messaging(orch, permitted, chat)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("bot messaging stopped")
            # Failed, not starting: the routes and the status say so. The kind
            # only; the gateway log has the rest (it may name local paths).
            chat.install.state = bot_messaging.FAILED
            chat.install.error = (
                f"bot messaging stopped ({type(exc).__name__}); the gateway log says why"
            )
        finally:
            unregister = getattr(orch, "_bot_messaging_unregister", None)
            if unregister is not None:
                orch._bot_messaging_unregister = None
                unregister()

    orch._bot_messaging_task = asyncio.create_task(_run(), name="bot-messaging")
    # The in-place restart execs without the exit path's stop, as for the channel host.
    from kiro_crew.pre_exec_stops import register_pre_exec_stop

    orch._bot_messaging_unregister = register_pre_exec_stop(
        PRE_EXEC_NAME, lambda: stop_bot_messaging(orch)
    )


async def _run_bot_messaging(orch: Any, permitted: Callable[[str], bool], chat: Any) -> None:
    from kiro_crew.channel_host import bot_messaging
    from kiro_crew.channel_host import deliver as deliver_mod
    from kiro_crew.channel_host.boot import admit, bot_permitted, running_turn, workflows_on
    from kiro_crew.channel_host.deliver import deliver_to_session
    from kiro_crew.channel_host.host import DROPPED, ChannelHost
    from kiro_crew.channel_host.mcp_http import ChannelServerError
    from kiro_crew.channel_host.routing import PENDING_PREFIX, Routes
    from kiro_crew.config.loader import KiroCrewConfig

    state_root = chat.state_root
    await asyncio.to_thread(state_root.mkdir, parents=True, exist_ok=True)
    python = bot_messaging.server_python(chat.install)
    if python is None:
        return
    chat.bots = await asyncio.to_thread(bot_messaging.bots_of, orch._cfg)
    sessions = await asyncio.to_thread(bot_messaging.bot_sessions, orch._cfg, chat.bots)

    async def open_session(crew_bot: str, channel: str) -> str | None:
        return await bot_messaging.open_channel_session(
            lambda: orch.dashboard_state, KiroCrewConfig.load, crew_bot, channel
        )

    chat.routes = Routes(
        bot_messaging.routes_file(state_root), open_session, lambda slug: chat.bots.get(slug, slug)
    )
    await chat.routes.load()

    async def admitted(bot: str, event: dict[str, Any]) -> bool | str:
        """The policy's answer, then membership now, not when the event was written:
        asked before routing (so an event for a Bot removed since opens no session
        and takes no seat) and again at delivery (a Bot removed while its queue
        waited never gets what came after, a private channel's text). Unknown (the
        server cannot say) holds the event for the next try."""
        allowed = await admit(permitted, bot_messaging.SERVER, event)
        if allowed is not True:
            return allowed
        channel = str((event.get("data") or {}).get("conversation_id") or "")
        try:
            return True if await chat.is_member(bot, channel) else DROPPED
        except (OSError, ChannelServerError):
            return False

    async def deliver(server: str, bot: str, session_key: str, event: dict[str, Any]) -> bool | str:
        if (event.get("data") or {}).get("kind") == "member":
            # Who joined or left is not a request: it starts no turn (and costs none).
            return True
        allowed = await admitted(bot, event)
        if allowed is not True:
            return allowed
        state = orch.dashboard_state
        pending = session_key.startswith(PENDING_PREFIX)
        if pending or (
            state is not None and await deliver_mod._resolve_slot(state, session_key) is None
        ):
            # The owner closed this channel session, or none could be opened yet:
            # the channel gets a new one, and this queue's whole backlog, this event
            # first, moves to it in order.
            delivery = host.deliveries[server]
            target = await chat.routes.replace(
                session_key,
                bot,
                event,
                lambda new: delivery.move(session_key, new, start=False),
                lambda new: delivery.begin_move(session_key, new),
            )
            if target is None:
                return False
            # Only now, with its route on disk, does the new session hear anything.
            delivery.wake(target)
            return True
        await bot_messaging.settle_channel_seat(state, session_key)
        return await deliver_to_session(
            lambda: orch.dashboard_state,
            session_key,
            bot_messaging.event_text(server, event),
            # Start-only: a message that cannot start a turn now stays in the host's
            # queue, so membership and policy are asked again before it ever runs,
            # never drained later from the dashboard's queue without them.
            lambda _slot: True,
            hold_under_grants=workflows_on(orch),
        )

    async def permitted_now(server: str) -> bool:
        return await asyncio.to_thread(permitted, server)

    # A Bot deleted since the roster was read gets no keys: its forget_bot found no
    # host to revoke them from. Nothing awaits between here and ``chat.host``.
    sessions = {slug: s for slug, s in sessions.items() if slug not in chat.deleted}
    for slug in chat.deleted:
        chat.bots.pop(slug, None)
    host = ChannelHost(
        [bot_messaging.server_spec(python, sessions)],
        state_root,
        deliver,
        dict,
        permitted_now,
        bot_permitted,
        routed={bot_messaging.SERVER: chat.routes},
        pre_route=admitted,
        turn=lambda session_key: running_turn(orch, session_key),
    )
    chat.host = host

    async def first_members() -> None:
        server = host.server(bot_messaging.SERVER)
        if server is not None:
            await server.ready.wait()
            try:
                # A Bot deleted while the gateway was down leaves its channels now.
                await chat.remove_gone_bots()
                await chat.refresh_members()
            except Exception:  # noqa: BLE001 - the next membership change writes it again
                logger.warning("bot messaging: could not read the channels", exc_info=True)

    members_task = asyncio.create_task(first_members(), name="bot-messaging-members")
    try:
        logger.info("bot messaging: running for %d Bot(s)", len(chat.bots))
        await host.run()
    finally:
        members_task.cancel()


async def stop_bot_messaging(orch: Any) -> None:
    """Stop bot messaging and its server; safe to call again."""
    from kiro_crew.channel_host import bot_messaging

    task = getattr(orch, "_bot_messaging_task", None)
    if task is not None and not task.done():
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    unregister = getattr(orch, "_bot_messaging_unregister", None)
    if unregister is not None:
        orch._bot_messaging_unregister = None
        unregister()
    bot_messaging.set_running(None)
