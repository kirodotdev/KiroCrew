"""Start and stop the channel host from the gateway.

Called once the built-in channel transports have started, and again at exit.
With the ``slack_v2`` Feature Preview off (the default), or with ``mcp_events``,
which it requires, off, the configured servers do not start. ``bot_messaging``
alone runs bot messaging on a host of its own
(:mod:`kiro_crew.channel_host.bot_messaging_boot`), with no server entry: that
host polls its own server's events, so it needs no other preview. With
them off nothing starts, and the built-in channels never depend on this package.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import replace
from typing import Any

logger = logging.getLogger(__name__)

#: The data-home folder holding the key files, cursors and each server's state.
STATE_DIRNAME = "channel-host"
#: Kiro bot messaging's own folder under it: the built-in server's key files,
#: cursors, queue and store never share a path with a configured server, even
#: one named ``bot-messaging``.
BUILTIN_DIRNAME = "builtin"

#: ``dashboard.feature_previews.<this>``: the host's on/off switch, read at start.
#: It runs only while ``mcp_events`` is on too (``FEATURE_PREVIEW_REQUIRES``).
PREVIEW_NAME = "slack_v2"
#: The host's name among :mod:`kiro_crew.pre_exec_stops`.
PRE_EXEC_NAME = "channel-host"

#: The switch as this gateway process read it at start (``/api/status`` reports it),
#: so Settings can tell a saved but unapplied change from an applied one, a browser
#: reload included. Process-wide: one gateway, one start.
started_with_preview = False
#: ``{server name: settings.entry_fingerprint(entry)}`` of the entries the running
#: host was started with, empty while none runs. An entry saved since reads
#: differently, so it is not what the host runs, a respawn of its server included.
host_entries: dict[str, str] = {}
#: The server names this gateway's start found denied by the ``channels`` policy:
#: no restart starts them while the policy stands, so the Bots page says why.
host_denied: frozenset[str] = frozenset()
#: ``{Bot name: {alias: facade entry}}`` for the grants the running host serves
#: (``bot_grant.grant_facades``), empty while none runs: a Bot chat mounts these,
#: so its tools and its inbound messages change together, at a restart.
host_grants: dict[str, dict[str, dict[str, Any]]] = {}


def workflows_on(orch: Any) -> bool:
    """Whether Kiro Workflows can run at all, read per message from the live config
    (else *orch*'s): every channel server's delivery passes it as ``hold_under_grants``.

    A workflow step follows its chat's Trust or YOLO whatever turn started the
    run, so while the switch is on a chat message is held under either grant.
    shortcut: holds every chat under a grant, not only one that starts a run;
    drop it once a run keeps the mark of the turn that started it.
    """
    from kiro_crew.config import live
    from kiro_crew.kas_workflows.engine import kas_workflows_enabled

    return kas_workflows_enabled(live.snapshot() or orch._cfg)


def running_turn(orch: Any, session_key: str) -> asyncio.Future[Any] | None:
    """The turn *session_key*'s chat runs now, or None: no dashboard, no open
    chat, or one that runs none. Its end is when a held message is tried again;
    whether the message is taken then is still ``deliver_to_session``'s answer."""
    from kiro_crew.dashboard.resource_wakes import slot_key_for

    state = orch.dashboard_state
    slot = state.get_slot(slot_key_for(session_key)) if state is not None else None
    return slot.task if slot is not None and slot.turn_running else None


def relay_mode(orch: Any) -> bool:
    """Whether the built-in Slack runs over the Kiro relay (``slack.transport: relay``).

    Then every Slack channel server does too (:mod:`kiro_crew.channel_host.slack_relay`).
    """
    from kiro_crew.config.sections_slack import SLACK_TRANSPORT_RELAY

    return bool(getattr(orch, "_slack_enabled", False)) and (
        getattr(orch, "_slack_transport", "") == SLACK_TRANSPORT_RELAY
    )


def preview_at_start() -> bool:
    """Whether this gateway started with the ``slack_v2`` switch on and in force."""
    return started_with_preview


def config_applied() -> dict[str, str]:
    """The fingerprints of the entries the running host runs (:data:`host_entries`)."""
    return host_entries


def config_denied() -> frozenset[str]:
    """The server names the ``channels`` policy denied at start (:data:`host_denied`)."""
    return host_denied


async def admit(
    permitted: Callable[[str], bool], member: str, event: dict[str, Any]
) -> "bool | str":
    """True when the policy lets *event* in now; False to hold it, or ``host.DROPPED``.

    Asked per message, as the built-in channels do: a deny added after the start
    holds new messages without a restart (the cursor stays put).
    """
    from kiro_crew.channel_host.host import DROPPED
    from kiro_crew.channel_host.posture_gate import conversation_permitted

    if not await asyncio.to_thread(permitted, member):
        logger.info("channel host: %s is denied by the channels policy; held", member)
        return False
    conversation = str(event.get("data", {}).get("conversation_id") or "")
    # Asked for an empty id too: a pinned allowlist refuses it, an unpinned
    # leaf lets it through.
    if not await asyncio.to_thread(conversation_permitted, member, conversation):
        # Dropped, as the built-in channel drops a message from a conversation
        # the policy's posture does not list: taken, never delivered.
        logger.info("channel host: %s conversation refused by the policy; dropped", member)
        return DROPPED
    return True


async def bot_permitted(session: str, member: str, *, builtin: bool = False) -> bool:
    """Whether one bot session may post through chat app *member* now.

    The two gates the core send_message tool asks, for the bot's own session. With
    no session there is no identity to judge, so the answer is no. *builtin*: the
    poster is Kiro bot messaging (``channels_refuses``).
    """
    if not session:
        return False
    from kiro_crew.mcp_core_parts.governance import (
        _vet_channel_governance,
        _vet_messaging_governance,
    )

    def ask() -> bool:
        return (
            _vet_messaging_governance(session, "channel_server") is None
            # A recheck, not a post: the facade audits each real tool call.
            and _vet_channel_governance(
                session, member, "channel_server", builtin=builtin, audit=False
            )
            is None
        )

    return await asyncio.to_thread(ask)


async def start_channel_host(
    orch: Any,
    permitted: Callable[[str], bool],
    is_owner: Callable[[str, str, str, str], bool] = (
        lambda member, user_id, workspace, entry_owner: False
    ),
    builtin_permitted: Callable[[str], bool] | None = None,
) -> None:
    """:func:`_start_channel_host`, then mark the start done (``_bot_slack_settled``):
    until then the relay's Slack door holds a channel a Bot's entry claims (503)."""
    try:
        await _start_channel_host(orch, permitted, is_owner, builtin_permitted or permitted)
    finally:
        orch._bot_slack_settled = True


async def _start_channel_host(
    orch: Any,
    permitted: Callable[[str], bool],
    is_owner: Callable[[str, str, str, str], bool],
    builtin_permitted: Callable[[str], bool],
) -> None:
    """Start the host as a detached task on *orch*; a no-op when off or already running.

    *permitted* is the gateway's ``channels`` governance gate, asked with each
    server's ``channel_type`` (its name when unset), so a policy that denies a
    chat app by name denies every channel server of that app, however many bots
    it runs.

    *is_owner* is asked with that same name, a message's sender id, the workspace
    the server proved it signed in to ("" when it proved none) and the owner id the
    Bot's own entry holds (``owner_id``, "" when unset): whether the id is the Crew
    owner's own there. The gateway answers from the owner id and the workspace it
    holds, or from the entry's own owner id in the workspace the server proved; the
    default names nobody. It picks the owner's label on the
    line the model reads, nothing else, and is asked only for a message whose turn
    already follows the chat's grants: a live one from a sender the bot's
    ``allow_senders`` admits.

    *builtin_permitted* is the same gate for Kiro bot messaging's own start and
    events, which only an explicit deny holds (``channels_refuses``); a
    ``channel_servers`` entry is always asked through *permitted*, whatever its name.
    """
    task = getattr(orch, "_channel_host_task", None)
    if task is not None and not task.done():
        return
    from kiro_crew.edition_locks import preview_gate

    global started_with_preview
    root = getattr(orch, "_cfg", None)
    cfg = getattr(root, "channel_servers", None)
    started_with_preview = root is not None and preview_gate(PREVIEW_NAME, root, logger)
    from kiro_crew.channel_host.bot_messaging_boot import start_bot_messaging

    await start_bot_messaging(orch, builtin_permitted)
    # shortcut: read at start only, so a switch takes effect after a restart (its
    # Settings row says so); a live start/stop needs the dashboard to reach the
    # orchestrator, which config_watch cannot today.
    if cfg is None or not started_with_preview:
        return
    from kiro_crew.channel_host.bot_grant import grant_facades, resolve_grants
    from kiro_crew.channel_host.deliver import (
        deliver_to_session,
        event_text,
        listed_message,
        owner_message,
        person_message,
        stop_session,
    )
    from kiro_crew.channel_host.host import DROPPED, ChannelHost
    from kiro_crew.channel_host.settings import entry_fingerprint, parse_servers
    from kiro_crew.config.paths import data_home
    from kiro_crew.mcp_gateway.secret_uri import resolve_secret_uris

    global host_entries, host_denied, host_grants
    specs = await asyncio.to_thread(resolve_grants, parse_servers(cfg.servers), root)
    allowed = await asyncio.to_thread(lambda: [s for s in specs if permitted(s.policy_member)])
    for s in specs:
        if s not in allowed:
            logger.warning(
                "channel host: server %r (%s) is not permitted by the channels policy",
                s.name,
                s.policy_member,
            )
    host_denied = frozenset(s.name for s in specs if s not in allowed)
    from kiro_crew.channel_host.slack_relay import relay_entry
    from kiro_crew.config.sections_slack import SLACK_TRANSPORT_RELAY

    if getattr(orch, "_slack_transport", "") == SLACK_TRANSPORT_RELAY and not relay_mode(orch):
        skipped = [s.name for s in allowed if relay_entry(s)]
        if skipped:
            logger.warning(
                "channel host: not starting %s: the relay's Slack is not running",
                ", ".join(skipped),
            )
            allowed = [s for s in allowed if not relay_entry(s)]
    if not relay_mode(orch):
        from kiro_crew.bot_channels import MANAGED_BY
        from kiro_crew.channel_host.slack_relay import lacks_own_app

        # A Bots-page entry saved over the relay holds no token; over Socket Mode its
        # server would exit at start and respawn, so it is not started until a save
        # adds them. A hand-written entry may load its tokens some other way.
        tokenless = [
            s.name
            for s in allowed
            if lacks_own_app(s) and (cfg.servers.get(s.name) or {}).get("managed_by") == MANAGED_BY
        ]
        if tokenless:
            logger.warning(
                "channel host: not starting %s: no Slack bot and app token, which "
                "slack.transport socket needs; add them on the Bots page",
                ", ".join(tokenless),
            )
            allowed = [s for s in allowed if s.name not in tokenless]
    if not allowed:
        logger.info("channel host: on, but no server to run")
        return
    # What the host runs is this start-time snapshot, whatever a save wrote since.
    host_entries = {
        name: entry_fingerprint(raw) for name, raw in cfg.servers.items() if isinstance(raw, dict)
    }
    home = data_home()
    relay = None
    if relay_mode(orch):
        from kiro_crew.channel_host.slack_relay import BotRelay, without_own_app

        # Every Slack entry goes through the relay's shared app, never its own.
        allowed = [without_own_app(s) if relay_entry(s) else s for s in allowed]
        # Over the relay an empty conversation list claims nothing, so that Bot hears
        # nothing either: kept out, or the host's "empty means every conversation"
        # would hand it another Bot's channels.
        allowed = [
            (
                replace(s, bots=tuple(b for b in s.bots if b.allow_conversations))
                if relay_entry(s)
                else s
            )
            for s in allowed
        ]
        if any(relay_entry(s) for s in allowed):
            admission_lock = asyncio.Lock()

            async def admitted(channel: str) -> bool | None:
                # The relay door's own workspace gate, run once before any content
                # leaves; a Bot may be first to call, before any event came in.
                async with admission_lock:
                    door = getattr(orch, "_slack_relay_door", None)
                    if door is None:
                        return False
                    if not door.last_channel:
                        door.last_channel = channel
                        try:
                            return await door._workspace_validated()
                        finally:
                            if door.last_channel == channel:
                                door.last_channel = ""
                    return await door._workspace_validated()

            # Off the loop: each journal is read back from disk.
            relay = await asyncio.to_thread(
                BotRelay, allowed, home / STATE_DIRNAME, admitted=admitted
            )
            skipped = [
                s.name for s in allowed if relay_entry(s) and s.name not in relay.claims.values()
            ]
            if skipped:
                logger.warning(
                    "channel host: not starting %s: claims no channel over the relay; "
                    "add one to its Bot's conversation list",
                    ", ".join(skipped),
                )
                allowed = [s for s in allowed if s.name not in skipped]
            await relay.start()
            # Until here the relay's Slack door holds a Bot's channel (503).
            orch._bot_slack_relay = relay
    host_grants = grant_facades(allowed, str(home))

    def resolve_env(env: dict[str, str]) -> dict[str, str]:
        return resolve_secret_uris(env, home, subject="channel server")[0]

    from kiro_crew.channel_host.posture_gate import conversation_permitted

    members = {s.name: s.policy_member for s in allowed}
    # Only an entry that names a Bot: the recorded decision covers a Bot's own chat,
    # so an entry bound to a session key by hand keeps every turn untrusted.
    listed = {
        (s.name, b.name): frozenset(b.allow_senders) for s in allowed for b in s.bots if b.crew_bot
    }
    # An entry that talks to the chat app itself. One pointed at a loopback stand-in
    # (no ``CHANNEL_REAL``) hears whatever answers on that port, so it proves nothing.
    real = {s.name for s in allowed if s.env.get("CHANNEL_REAL") == "1"}

    def proven_listed(server: str, bot: str, event: dict[str, Any]) -> bool:
        """Whether *event* is proven live from a sender *bot*'s allowed list admits.

        The one answer every reader in here shares: a plain message the running
        server of an entry that talks to the chat app itself vouches for now
        (:func:`listed_message`), from an id *bot*'s ``allow_senders`` lists by name,
        a person's or a bot's. The list is the owner's own word on who may use the
        Bot. A ``*`` in it stands for every person in a conversation the Bot's
        ``allow_conversations`` lists: never a bot, never a one-to-one direct
        message, and nobody while that list is empty.
        """
        named = listed.get((server, bot), frozenset())
        conversation = str(event["data"].get("conversation_id") or "")
        everyone = (
            "*" in named
            and person_message(event)
            and bots[(server, bot)].lists_channel(conversation, members[server])
        )
        return server in real and listed_message(
            event, lambda user_id: user_id != "*" and (user_id in named or everyone)
        )

    bots = {(s.name, b.name): b for s in allowed for b in s.bots}

    async def deliver(server: str, bot: str, session_key: str, event: dict[str, Any]) -> bool | str:
        # Asked per message, as the built-in channels do: a deny added after the
        # start holds new messages without a restart (the cursor stays put).
        if not await asyncio.to_thread(permitted, members[server]):
            logger.info("channel host: %s is denied by the channels policy; held", server)
            return False
        conversation = str(event.get("data", {}).get("conversation_id") or "")
        # The bot's own conversation list: an event from a conversation it does
        # not listen in is taken and never delivered, so it starts no turn.
        if not bots[(server, bot)].listens_in(conversation, members[server]):
            return DROPPED
        # Asked for an empty id too: a pinned allowlist refuses it, an unpinned
        # leaf lets it through.
        if not await asyncio.to_thread(conversation_permitted, members[server], conversation):
            # Dropped, as the built-in channel drops a message from a conversation
            # the policy's posture does not list: taken, never delivered.
            logger.info("channel host: %s conversation refused by the policy; dropped", server)
            return DROPPED
        # Such a message starts a turn that follows the chat's grants, as a
        # dashboard message does; every other message's turn is untrusted.
        trusted = proven_listed(server, bot, event)
        # The owner's label on the line the model reads, asked per message: an owner
        # id set or changed since the start counts. Words only.
        workspace = str(event.get("data", {}).get("workspace") or "")
        entry_owner = bots[(server, bot)].owner_id
        owner = trusted and owner_message(
            event, lambda user_id: is_owner(members[server], user_id, workspace, entry_owner)
        )
        return await deliver_to_session(
            lambda: orch.dashboard_state,
            session_key,
            await asyncio.to_thread(
                event_text,
                server,
                event,
                owner=owner,
                trusted=trusted,
                member=members[server],
                entry_owner=entry_owner,
            ),
            trusted=trusted,
            # An untrusted turn may not start a workflow run under a grant; a turn
            # that follows the grant itself is not held (``deliver_to_session``).
            hold_under_grants=workflows_on(orch),
        )

    async def conversation_ok(member: str, conversation: str) -> bool:
        return await asyncio.to_thread(conversation_permitted, member, conversation)

    async def stop(server: str, bot: str, session_key: str, conversation: str) -> None:
        if not await asyncio.to_thread(permitted, members[server]):
            return
        # A Stop checks the receiving bot's own conversation list.
        if not bots[(server, bot)].listens_in(conversation, members[server]):
            return
        # A Stop from a conversation the posture does not list is dropped, as a
        # message from it is.
        if not await conversation_ok(members[server], conversation):
            return
        await stop_session(lambda: orch.dashboard_state, session_key)

    async def permitted_now(server: str) -> bool:
        # Asked again by each server's loop, so a policy change since the start counts.
        return await asyncio.to_thread(permitted, server)

    # Passed only in relay mode, so a host built otherwise is built as before.
    host_kwargs: dict[str, Any] = (
        {"host_env": {name: relay.env_for(name) for name in relay.keys}}
        if relay is not None
        else {}
    )
    host = ChannelHost(
        allowed,
        home / STATE_DIRNAME,
        deliver,
        resolve_env,
        permitted_now,
        bot_permitted,
        stop,
        turn=lambda session_key: running_turn(orch, session_key),
        **host_kwargs,
    )

    async def _run() -> None:
        try:
            await host.run()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("channel host stopped")
        finally:
            # Nothing left to stop before an exec once the host has ended.
            unregister = getattr(orch, "_channel_host_unregister", None)
            if unregister is not None:
                orch._channel_host_unregister = None
                unregister()

    orch._channel_host_task = asyncio.create_task(_run(), name="channel-host")
    # The in-place restart execs without the exit path's stop: the servers would
    # keep this pid as their parent and hold their state locks past it.
    from kiro_crew.pre_exec_stops import register_pre_exec_stop

    orch._channel_host_unregister = register_pre_exec_stop(
        PRE_EXEC_NAME, lambda: stop_channel_host(orch)
    )
    logger.info("channel host: running %d server(s)", len(allowed))


async def stop_channel_host(orch: Any) -> None:
    """Stop the host and its servers, bot messaging's too; safe to call again (the pre-exec stops may)."""
    from kiro_crew.channel_host.bot_messaging_boot import stop_bot_messaging

    global host_entries, host_denied, host_grants
    await stop_bot_messaging(orch)
    task = getattr(orch, "_channel_host_task", None)
    if task is not None and not task.done():
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    relay = getattr(orch, "_bot_slack_relay", None)
    if relay is not None:
        orch._bot_slack_relay = None
        orch._bot_slack_settled = False
        await relay.stop()
    host_entries = {}
    host_denied = frozenset()
    host_grants = {}
    unregister = getattr(orch, "_channel_host_unregister", None)
    if unregister is not None:
        orch._channel_host_unregister = None
        unregister()
