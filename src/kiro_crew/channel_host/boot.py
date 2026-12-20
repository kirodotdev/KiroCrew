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


async def bot_permitted(session: str, member: str) -> bool:
    """Whether one bot session may post through chat app *member* now.

    The two gates the core send_message tool asks, for the bot's own session. With
    no session there is no identity to judge, so the answer is no.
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
            and _vet_channel_governance(session, member, "channel_server") is None
        )

    return await asyncio.to_thread(ask)


async def start_channel_host(
    orch: Any,
    permitted: Callable[[str], bool],
    is_owner: Callable[[str, str, str, str], bool] = (
        lambda member, user_id, workspace, entry_owner: False
    ),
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
    already follows the chat's grants: a live one from an id the bot's
    ``allow_senders`` lists by name. On a Slack entry such a message from anyone
    the owner check does not name, and whom the owner's records grant nothing
    (``granted_more``), is answered read-only in a session of its own
    (:mod:`kiro_crew.channel_host.read_only_turn`), never in the Bot's chat.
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

    await start_bot_messaging(orch, permitted)
    # shortcut: read at start only, so a switch takes effect after a restart (its
    # Settings row says so); a live start/stop needs the dashboard to reach the
    # orchestrator, which config_watch cannot today.
    if cfg is None or not started_with_preview:
        return
    from kiro_crew.channel_host import read_only_turn
    from kiro_crew.channel_host.bot_grant import grant_facades, resolve_grants
    from kiro_crew.channel_host.deliver import (
        deliver_to_session,
        event_text,
        listed_message,
        owner_message,
        stop_session,
    )
    from kiro_crew.channel_host.host import DROPPED, ChannelHost
    from kiro_crew.channel_host.settings import entry_fingerprint, parse_servers
    from kiro_crew.config.paths import data_home
    from kiro_crew.config.sections_slack import is_slack_user_id
    from kiro_crew.mcp_gateway.secret_uri import resolve_secret_uris
    from kiro_crew.slack import bot_permission_door as bot_door
    from kiro_crew.slack.sender_label import records_hold
    from kiro_crew.slack.shared_access import is_owner_id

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
    if not allowed:
        logger.info("channel host: on, but no server to run")
        return
    # What the host runs is this start-time snapshot, whatever a save wrote since.
    host_entries = {
        name: entry_fingerprint(raw) for name, raw in cfg.servers.items() if isinstance(raw, dict)
    }
    home = data_home()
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
        """Whether *event* is proven live from a sender written in *bot*'s allowed list.

        The one answer every reader in here shares: a person's plain message the
        running server of an entry that talks to the chat app itself vouches for now
        (:func:`listed_message`), from an id *bot*'s ``allow_senders`` lists by name.
        The list is the owner's own word on who may use the Bot; a sender heard only
        through ``*`` is named by nobody.
        """
        named = listed.get((server, bot), frozenset())
        return server in real and listed_message(
            event, lambda user_id: user_id != "*" and user_id in named
        )

    bots = {(s.name, b.name): b for s in allowed for b in s.bots}

    def owner_id_named(user_id: str, entry_owner: str) -> bool:
        """Whether *user_id* is the owner's id: the entry's own, or the gateway's.

        By id alone, with no workspace: it only keeps an unproven message's untrusted
        turn, whose calls still ask the owner, so no proof is needed for it.
        """
        from kiro_crew.config.sections_slack import is_slack_user_id
        from kiro_crew.slack import handler as slack_handler
        from kiro_crew.slack.shared_access import is_owner_id

        return (is_slack_user_id(entry_owner) and is_owner_id(user_id, entry_owner)) or (
            slack_handler.is_owner(user_id)
        )

    def named_guest(server: str, bot: str, event: dict[str, Any]) -> bool:
        """Whether *event* is a person's message on a Slack entry from an id the bot lists.

        Live or not: a message the server read back after a restart, or one it no
        longer vouches for, is no proof of a grant, so it never reaches the Bot's chat
        for a sender the owner granted nothing (its workspace then reads "", which
        grants nobody).
        """
        d = event.get("data") or {}
        user_id = d.get("user_id")
        return (
            members[server] == "slack"
            and d.get("kind") == "message"
            and d.get("sender_is_bot") == "false"
            and isinstance(user_id, str)
            and user_id != "*"
            and user_id in listed.get((server, bot), frozenset())
        )

    def granted_more(member: str, event: dict[str, Any], workspace: str, entry_owner: str) -> bool:
        """Whether a listed sender who is not the owner may have their turn in the Bot's chat.

        On a Slack entry, only one the owner's records name a Member or give a
        permission line (``sender_label.recorded_access``); an unreadable record
        names nobody. Another chat app keeps every listed sender's turn as it was:
        it has no people record. Blocking.
        """
        if member != "slack":
            return True
        from kiro_crew.slack.sender_label import recorded_access

        user_id = str(event.get("data", {}).get("user_id") or "")
        return recorded_access(user_id, workspace, entry_owner=entry_owner)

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
        workspace = str(event.get("data", {}).get("workspace") or "")
        entry_owner = bots[(server, bot)].owner_id

        def door_owner(user_id: str) -> bool:
            # Who opens and saves a permissions card on this door: the owner the
            # entry names, the one the card names; the built-in Slack's owner only
            # when the entry names none.
            return is_owner(members[server], user_id, workspace, entry_owner) and (
                not is_slack_user_id(entry_owner) or is_owner_id(user_id, entry_owner)
            )

        if members[server] == "slack" and bot_door.is_card_press(event):
            # A press on a permissions card this gateway posted: never a message
            # for the Bot. It counts only when the server took it off the app
            # itself, live, and only from the owner of this door.
            if server in real and bot_door.live_press(event):
                await bot_door.take_press(
                    host,
                    server,
                    bot,
                    event,
                    door_owner,
                    entry_owner,
                )
            return DROPPED
        # Such a message starts a turn that follows the chat's grants, as a
        # dashboard message does; every other message's turn is untrusted.
        trusted = proven_listed(server, bot, event)
        # The owner's label on the line the model reads, asked per message: an owner
        # id set or changed since the start counts. Words only.
        owner = trusted and owner_message(
            event, lambda user_id: is_owner(members[server], user_id, workspace, entry_owner)
        )
        text = await asyncio.to_thread(
            event_text,
            server,
            event,
            owner=owner,
            trusted=trusted,
            member=members[server],
            entry_owner=entry_owner,
        )
        # A named sender's message the host did not prove is no proof of a grant
        # either, so the records are not read for it. Under the owner's own id it
        # keeps its untrusted turn of the Bot's chat, whose calls ask the owner.
        if read_only_turn.owns(server, bot, session_key, str(event["eventId"])) or (
            named_guest(server, bot, event)
            and (
                not owner_id_named(str(event["data"].get("user_id") or ""), entry_owner)
                if not trusted
                else not owner
                and not await asyncio.to_thread(
                    granted_more, members[server], event, workspace, entry_owner
                )
            )
        ):
            # A listed Slack sender the owner granted nothing: chat and file reads
            # only, in a session of its own, never a turn of the Bot's chat.
            data = event["data"]
            thread = str(data.get("thread_id") or data.get("message_id") or "")

            async def post(reply: str) -> bool:
                # Asked again at each post: messaging revoked while the answer was
                # made refuses it here, as the core send_message tool would.
                if not await bot_permitted(session_key, members[server]):
                    return False
                return await host.reply_as_bot(server, bot, conversation, thread, reply)

            answered = await read_only_turn.deliver(
                lambda: orch.dashboard_state,
                session_key,
                str(event["eventId"]),
                text,
                post,
                server=server,
                bot=bot,
            )
            # Taken, never a turn of the Bot's chat: a Stop that follows it still
            # reaches the chat's own turn.
            return DROPPED if answered else False
        # The turn the owner's own message on a Slack entry starts is recorded as
        # opened by the owner on this door: the ``permissions`` tool's opener. Only
        # in the workspace the people records hold, so a card saves to that one.
        opened: Callable[[Any], None] | None = None
        if (
            owner
            and members[server] == "slack"
            and owner_message(event, door_owner)
            and await asyncio.to_thread(records_hold, workspace)
        ):

            def opened_by_owner(slot: Any) -> None:
                bot_door.note_owner_turn(
                    slot,
                    host,
                    server,
                    bot,
                    event,
                    door_owner,
                    entry_owner,
                )

            opened = opened_by_owner
        return await deliver_to_session(
            lambda: orch.dashboard_state,
            session_key,
            text,
            trusted=trusted,
            # An untrusted turn may not start a workflow run under a grant; a turn
            # that follows the grant itself is not held (``deliver_to_session``).
            hold_under_grants=workflows_on(orch),
            on_turn=opened,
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

    host = ChannelHost(
        allowed,
        home / STATE_DIRNAME,
        deliver,
        resolve_env,
        permitted_now,
        bot_permitted,
        stop,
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
    host_entries = {}
    host_denied = frozenset()
    host_grants = {}
    unregister = getattr(orch, "_channel_host_unregister", None)
    if unregister is not None:
        orch._channel_host_unregister = None
        unregister()
