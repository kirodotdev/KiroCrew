"""Start and stop bot messaging on a channel host of its own.

Called from :func:`kiro_crew.channel_host.boot.start_channel_host` at every
gateway start; it runs while the ``bot_messaging`` Feature Preview is on (read at
start), whatever ``mcp_events`` and ``slack_v2`` say: the host it starts polls the
server's events itself. It needs no
``channel_servers.servers`` entry: the server is the packaged
``kirocrew_channel_bot_messaging``, and every Bot record is one of its bots.

Bot messaging is a built-in feature that supports Bots, not a chat app: neither a
``channels`` rule nor ``capabilities.messaging`` applies to its start, events or
tools. Only the Feature Preview turns it on or off.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

logger = logging.getLogger(__name__)

#: Bot messaging's name among :mod:`kiro_crew.pre_exec_stops`.
PRE_EXEC_NAME = "bot-messaging"
#: Told to a Bot's chat that reloaded to answer its home channel.
HOME_RELOAD_NOTICE = (
    "Session reloaded so this bot's chat can answer its home channel with the "
    "bot-messaging tools. The conversation is kept."
)

#: The switch as this gateway read it at start, for
#: ``/api/status``: Settings asks for a restart only when the saved switch differs
#: from it.
started_with_preview = False

#: Logged at start when the ``channels`` policy refuses bot messaging as a chat
#: app, or has an entry that matches it: neither limits it.
CHANNELS_RULE_IGNORED = (
    "bot messaging: the channels policy no longer limits bot messaging (%s); "
    "it is a built-in feature: turn it on or off with the bot_messaging setting "
    "(Settings > Developer > Feature previews) instead"
)


def app_sender_admitted(bot: str, event: dict[str, Any]) -> bool:
    """Whether a message an installed app posted may still start Bot *bot*'s turn. Blocking.

    Asked with membership, before routing and again at delivery, since a message can
    wait in a busy Bot's queue while the owner pauses or revokes the app's grant. The
    grant must still work and be active, hold ``bots:chat`` under its terms, keep the
    Bot memory setting ``read_write`` and give this Bot. Any other sender is not asked.
    A grant that cannot be read answers no: the turn is dropped, the message stays.
    """
    from kiro_crew.dashboard.crew_api_bot_messaging_app import SENDER_PREFIX

    sender = str((event.get("data") or {}).get("user_id") or "")
    if not sender.startswith(SENDER_PREFIX):
        return True
    try:
        return _app_grant_gives(sender[len(SENDER_PREFIX) :], bot)
    except Exception:  # noqa: BLE001 - an unreadable grant gives nothing
        logger.warning("bot messaging: the grant of %s cannot be read", sender, exc_info=True)
        return False


def _app_grant_gives(app: str, bot: str) -> bool:
    from kiro_crew.channel_host import bot_messaging
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard import crew_api_grant_turn, local_authorization
    from kiro_crew.dashboard.crew_api_bot_messaging_app import MEMORY_READ_WRITE
    from kiro_crew.dashboard.local_authorization_installed import grant_id_of

    store = local_authorization.gateway_local_authorization()
    grant_id = grant_id_of(store, app)
    if grant_id is None or not store.active_now(grant_id):
        return False
    if store.memory_setting(grant_id) != MEMORY_READ_WRITE:
        return False
    # One config read for the grant's member-id check and the Bot's slug.
    cfg = KiroCrewConfig.load()
    name = bot_messaging.bots_of(cfg).get(bot)
    return name is not None and name in crew_api_grant_turn.grant_bots(grant_id, cfg)


#: Logged at start when ``capabilities.messaging`` is denied: it stops every other
#: agent message, not these.
MESSAGING_RULE_IGNORED = (
    "bot messaging: capabilities.messaging does not limit bot messaging (%s); "
    "Bots still post in Kiro Crew's own channels. Turn it off with the bot_messaging "
    "setting (Settings > Developer > Feature previews) instead"
)


def _names(ruleset: Any, member: str) -> bool:
    """Whether an entry of *ruleset*, or of either half of a composed one, matches
    *member* the way the ``channels`` policy matches it (``*``, ``bot-*``, any case),
    in its allow list or its deny list."""
    if ruleset is None:
        return False
    if hasattr(ruleset, "outer"):
        return _names(ruleset.outer, member) or _names(ruleset.inner, member)
    from kiro_crew.platform.governance import MODE_ALLOW, MODE_DENY, ScopedRuleset

    matcher = getattr(ruleset, "matcher", "identifier")
    allow = tuple(getattr(ruleset, "allow", ()))
    deny = tuple(getattr(ruleset, "deny", ()))
    allowed = ScopedRuleset(mode=MODE_ALLOW, allow=allow, matcher=matcher).permits(member)
    denied = ScopedRuleset(mode=MODE_DENY, deny=deny, matcher=matcher).permits(member)
    return allowed.permitted or not denied.permitted


def warn_if_channels_would_hold_it() -> bool:
    """Log a warning when the ``channels`` policy (enterprise or local) or the host
    profile would hold ``bot-messaging`` as a chat app (it refuses the member: a
    deny that matches it, or an allow list, empty included, that does not), has
    an allow or deny entry that matches it, or pins a ``posture`` for it (its
    conversation list, ``allowed_channel_ids``, included): none of that limits bot
    messaging. Returns whether it warned. Never raises.
    """
    from kiro_crew.channel_host import bot_messaging

    member = bot_messaging.SERVER
    try:
        from kiro_crew.platform.context import current_context
        from kiro_crew.platform.governance import resolve
        from kiro_crew.platform.governance_parts.evaluator import policy_level_control
        from kiro_crew.platform.governance_profiles import HOST_SESSION_KEY, resolve_active_scope

        ceiling = getattr(current_context(), "governance", None)
        profile = resolve_active_scope(HOST_SESSION_KEY)
        decision = resolve(ceiling, profile, "channels", member)
        controls = [
            policy_level_control(level, "channels")  # type: ignore[arg-type]
            for level in (ceiling, profile)
            if level is not None
        ]
        named = any(_names(getattr(c, "members", None), member) for c in controls)
        pinned = [
            f"its {leaf} posture"
            for c in controls
            for key, leaves in (getattr(c, "posture", None) or {}).items()
            if str(key).strip().lower() == member
            for leaf in leaves
        ]
    except Exception:  # noqa: BLE001 - a warning only; nothing is gated on it
        logger.debug("bot messaging: could not read the channels policy", exc_info=True)
        return False
    if decision.permitted and not named and not pinned:
        return False
    why = [decision.reason] if not decision.permitted else []
    if named and decision.permitted:
        why.append(f"an entry matches {member!r}")
    logger.warning(CHANNELS_RULE_IGNORED, "; ".join(why + sorted(set(pinned))))
    return True


def warn_if_messaging_would_hold_it() -> bool:
    """Log a warning when the policy, or the profile a Bot's chat runs under, denies
    ``capabilities.messaging``: that does not limit bot messaging. Returns whether it
    warned. Never raises.
    """
    from kiro_crew.channel_host import bot_messaging

    try:
        from kiro_crew.platform.context import current_context
        from kiro_crew.platform.governance import resolve
        from kiro_crew.platform.governance_profiles import resolve_active_scope

        # A Bot's chat is a dashboard session, so its surface profile is that one's.
        decision = resolve(
            getattr(current_context(), "governance", None),
            resolve_active_scope(f"dashboard:{bot_messaging.SERVER}"),
            "capabilities.messaging",
            "",
        )
    except Exception:  # noqa: BLE001 - a warning only; nothing is gated on it
        logger.debug("bot messaging: could not read capabilities.messaging", exc_info=True)
        return False
    if decision.permitted:
        return False
    logger.warning(MESSAGING_RULE_IGNORED, decision.reason)
    return True


def bot_messaging_refusal(session: str, member: str) -> str | None:
    """Decide and audit session presence, without asking a governance rule."""
    refusal = None if session else "this Bot has no chat session"
    try:
        from kiro_crew.sel import sel

        sel().log_governance_decision(
            session_key=session,
            tool_name="channel_server",
            scope="bot_messaging.session",
            item=member,
            outcome="allowed" if refusal is None else "denied",
            reason=refusal or "this Bot has a chat session",
        )
    except Exception:
        # Best-effort audit: never change the answer or write to a stdio facade.
        pass
    return refusal


async def bot_posts_permitted(session: str, member: str) -> bool:
    """Whether one Bot may use bot messaging's tools now: any Bot with a chat session.
    No governance rule is asked; with no session there is no identity, so the
    answer is no. Keep SEL initialization and writes off the event loop."""
    return await asyncio.to_thread(bot_messaging_refusal, session, member) is None


async def start_bot_messaging(orch: Any) -> None:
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
    if not started_with_preview:
        return
    await asyncio.to_thread(warn_if_channels_would_hold_it)
    await asyncio.to_thread(warn_if_messaging_would_hold_it)
    chat = bot_messaging.BotMessaging(bot_messaging.state_root(), bot_messaging.Install())
    bot_messaging.set_running(chat)

    async def _run() -> None:
        try:
            await _run_bot_messaging(orch, chat)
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


async def _run_bot_messaging(orch: Any, chat: Any) -> None:
    from kiro_crew.channel_host import bot_messaging
    from kiro_crew.channel_host import deliver as deliver_mod
    from kiro_crew.channel_host.boot import running_turn, workflows_on
    from kiro_crew.channel_host.deliver import deliver_to_session
    from kiro_crew.channel_host.host import DROPPED, ChannelHost
    from kiro_crew.channel_host.mcp_http import ChannelServerError
    from kiro_crew.channel_host.routing import PENDING_PREFIX, Routes
    from kiro_crew.config.loader import KiroCrewConfig

    state_root = chat.state_root
    from kiro_crew.owner_only_files import ensure_directory

    await asyncio.to_thread(ensure_directory, state_root)
    python = bot_messaging.server_python(chat.install)
    if python is None:
        return
    chat.bots = await asyncio.to_thread(bot_messaging.bots_of, orch._cfg)
    sessions = await asyncio.to_thread(bot_messaging.bot_sessions, orch._cfg, chat.bots)

    async def open_session(crew_bot: str, channel: str) -> str | None:
        try:
            home = bool(await chat.home_of(channel))
        except (OSError, ChannelServerError):
            return None  # asked again on the next try
        return await bot_messaging.open_channel_session(
            lambda: orch.dashboard_state, KiroCrewConfig.load, crew_bot, channel, home=home
        )

    chat.routes = Routes(
        bot_messaging.routes_file(state_root), open_session, lambda slug: chat.bots.get(slug, slug)
    )
    await chat.routes.load()

    async def admitted(bot: str, event: dict[str, Any]) -> bool | str:
        """Membership now, not when the event was written: asked before routing (so
        an event for a Bot removed since opens no session and takes no seat) and
        again at delivery (a Bot removed while its queue waited never gets what came
        after, a private channel's text). Unknown (the server cannot say) holds the
        event for the next try. An installed app's message also needs the app's grant to
        give this Bot now (``app_sender_admitted``)."""
        if not await asyncio.to_thread(app_sender_admitted, bot, event):
            # The app's grant does not give this Bot now: no turn; the channel keeps it.
            return DROPPED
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
        # By the channel's stored ``home_of``, which its events carry, not its name;
        # a host note queued for a Bot's own chat (no channel session is one) too.
        from kiro_crew.members import is_member_session_key

        home = bool((event.get("data") or {}).get("home_of")) or is_member_session_key(
            session_key.removeprefix("dashboard:")
        )
        if home and not pending:
            # The Bot's own chat, opened again when it is not open; a chat whose key
            # changed since (a Fresh start) takes this queue the way a closed
            # channel session's replacement does.
            own = await bot_messaging.open_home_session(
                lambda: orch.dashboard_state, KiroCrewConfig.load, chat.bots.get(bot, bot)
            )
            if own is None:
                return False
            pending = own != session_key
        if pending or (
            not home
            and state is not None
            and await deliver_mod._resolve_slot(state, session_key) is None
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
        if home:
            return await _deliver_home(session_key, event)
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

    #: The Bots whose home posts were dropped for a granted server under the name,
    #: so the log says it once for each.
    name_taken: set[str] = set()

    async def _home_tools_ready(session_key: str, slug: str) -> bool:
        """Whether a home post goes to Bot *slug*'s chat now.

        It waits, in the host, while the chat's live agent may lack the facade its
        next start mounts (*slug* is among the Bots now): its start recorded no
        facade (a Bot made after this gateway started), or it wrote no record on a
        harness that carries the per-session spec (it started before bot messaging
        ran). The chat reloads (now when idle; at its turn end when busy, the reload
        owed until then) and the post goes to the start after. While the reload is
        owed or running nothing reaches the old agent: an owed reload is waited out,
        and a running one holds the slot's lock, which holds the post too. A chat
        with no agent yet mounts the facade at its start. One on a harness that
        carries no per-session spec, or still unrecorded after one reload, takes
        the post as it is, so nothing waits on a reload that cannot mount it.
        """
        from kiro_crew.dashboard.chat_utils import effective_session_key
        from kiro_crew.dashboard.crewmate_worker_reload import is_owed, reload_if_idle
        from kiro_crew.dashboard.resource_wakes import slot_key_for

        state = orch.dashboard_state
        slot = state.get_slot(slot_key_for(session_key)) if state is not None else None
        if slot is None:
            return True
        live = effective_session_key(slot)
        provider = state.sessions.get_provider(live)
        record = chat.mounted.get(live)
        if provider is None or record is True or slug not in chat.bots:
            return True
        if record is None and (
            live in chat.unrecorded
            or getattr(provider, "mate_worker_kit_supported", False) is not True
        ):
            return True

        def reloaded() -> None:
            # The old agent is gone, and its record with it: the next start writes its
            # own. An unrecorded chat is reloaded once only.
            chat.mounted.pop(live, None)
            if record is None:
                chat.unrecorded.add(live)

        if not is_owed(state, slot):
            await reload_if_idle(state, slot, notice=HOME_RELOAD_NOTICE, on_reloaded=reloaded)
        return False

    async def _deliver_home(session_key: str, event: dict[str, Any]) -> bool:
        """A home channel's event into the Bot's own chat.

        A post this gateway made for a person (the owner or a crew teammate who
        reached the Crew's gate) is that person's, as their message typed in the
        Bot's chat is: its row names them, its turn is charged to them and follows
        the chat's approval mode, and it steers a running turn as a message typed
        there does. The owner's post carries the owner's provenance, so the chat's
        own Trust and YOLO answer it as for text the owner types there; a teammate's
        is theirs, never the owner's (``peer`` origin, their author stamp). The
        chat's own approval mode is never changed here.

        No other text from the channel starts a turn there: the Bot's own chat may
        be on Trust, where an untrusted turn is held, and a held event at the head
        of this queue would stop every later post. So a person's post the gateway
        cannot prove it made (it waited across a restart, or its proof expired) is
        told as the host's note with its ids only, the host's skipped-messages note
        is told in the host's own words again, and a reaction or a Bot's row is
        taken with no turn (the channel keeps it). Nothing starts a turn while a
        channel server granted to the Bot takes the name ``bot-messaging``: the
        turn's reply tool would be that server's (the post route refuses such posts).
        """
        from kiro_crew.channel_host.bot_grant import takes_home_name

        data = event.get("data") or {}
        slug = bot_messaging.home_bot(str(data.get("conversation_id") or ""))
        if takes_home_name(dict(chat.bots).get(slug, "")):
            if slug not in name_taken:
                name_taken.add(slug)
                logger.warning(
                    'bot messaging: another connection of %s already uses the name "%s", '
                    "so its home channel posts start no turn; remove that connection "
                    "from the Bot",
                    slug,
                    bot_messaging.SERVER,
                )
            return True
        if data.get("kind") in ("message", "notice") and not await _home_tools_ready(
            session_key, slug
        ):
            return False
        proven = None
        if data.get("kind") == "message" and data.get("sender_kind") == "person":
            proven = chat.proven_post(
                str(data.get("conversation_id") or ""),
                str(data.get("message_id") or ""),
                str(data.get("text") or ""),
                str(data.get("user_id") or ""),
            )
        if proven is None:
            note = None
            if data.get("kind") == "message" and data.get("sender_kind") == "person":
                note = bot_messaging.home_unverified_text(event)
            elif data.get("kind") == "notice":
                note = bot_messaging.home_skipped_text(event)
            if note is None:
                logger.info(
                    "bot messaging: %s's home channel event %s starts no turn",
                    bot_messaging.home_bot(str(data.get("conversation_id") or "")),
                    data.get("message_id") or data.get("kind"),
                )
                return True
            # The host's words alone: a turn of the chat's own mode, nobody's author.
            return await deliver_to_session(
                lambda: orch.dashboard_state,
                session_key,
                note,
                lambda _slot: True,
                trusted=True,
                hold_under_grants=workflows_on(orch),
                verified=True,
            )
        return await deliver_to_session(
            lambda: orch.dashboard_state,
            session_key,
            bot_messaging.home_event_text(event, proven),
            lambda _slot: True,
            trusted=True,
            hold_under_grants=workflows_on(orch),
            author=proven.author,
            steer=True,
            initiator=proven.budget,
            verified=True,
            # The owner's post follows the chat's own approval mode, as typed text does.
            owner=proven.person == bot_messaging.OWNER,
        )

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
        None,  # no channels rule applies to it
        bot_posts_permitted,
        routed={bot_messaging.SERVER: chat.routes},
        pre_route=admitted,
        builtin=True,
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
