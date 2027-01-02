"""Start and stop the channel host from the gateway.

Called once the built-in channel transports have started, and again at exit.
With the ``slack_v2`` Feature Preview off (the default), or with ``mcp_events``,
which it requires, off, the configured servers do not start. A chat app with a
preview of its own (``app_previews.APP_PREVIEWS``: WeCom's ``wecom_v2``) runs its
servers by that one instead, and the host starts for either. ``bot_messaging``
alone runs bot messaging on a host of its own
(:mod:`kiro_crew.channel_host.bot_messaging_boot`), with no server entry: that
host polls its own server's events, so it needs no other preview. With
them off nothing starts, and the built-in channels never depend on this package.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.channel_host.settings import BotSpec, ServerSpec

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
#: The chat apps, by the host's own ``channel_type``, whose listed senders' live
#: messages follow a Bot chat's Trust, each by a recorded decision (``docs/decisions``).
#: Another app joins with a decision of its own, once its server proves who wrote a
#: message and that it is live.
TRUSTED_LIVE_MEMBERS = frozenset({"slack", "wecom"})
#: The host's name among :mod:`kiro_crew.pre_exec_stops`.
PRE_EXEC_NAME = "channel-host"

#: Every channel-server preview on at start (``app_previews.previews_on``):
#: ``/api/status`` reports WeCom's from it.
started_previews: frozenset[str] = frozenset()
#: The switch as this gateway process read it at start (``/api/status`` reports it),
#: so Settings can tell a saved but unapplied change from an applied one, a browser
#: reload included. Process-wide: one gateway, one start.
started_with_preview = False
#: ``{server name: settings.entry_fingerprint(entry)}`` of the entries the running
#: host last read: at its start, and at each :func:`apply_config` since. Empty while
#: none runs. An entry written since reads differently, so it is not what the host
#: runs, a respawn of its server included.
host_entries: dict[str, str] = {}
#: The server names that read found denied by the ``channels`` policy: nothing
#: starts them while the policy stands, so the Bots page says why.
host_denied: frozenset[str] = frozenset()
#: ``{entry name: why}`` for the entries that read held back
#: (``app_previews.held_back``): their app's preview is off, or the built-in WeCom
#: uses the same bot. The Bots page says which.
host_held: dict[str, str] = {}
#: ``{entry name: entry name}``: for each entry :data:`host_held` holds as
#: ``same_bot_twice``, the entry that has its WeCom bot id as the host runs it.
host_held_by: dict[str, str] = {}
#: ``{Bot name: {alias: facade entry}}`` for the grants the running host serves
#: (``bot_grant.grant_facades``), empty while none runs: a Bot chat mounts these,
#: so its tools and its inbound messages change together, in that same read.
host_grants: dict[str, dict[str, dict[str, Any]]] = {}
#: Per entry the host runs with others as one server, what the Bots page reads
#: (``grouping.group_servers``), from that same read; an entry that runs alone has no row.
host_shared: dict[str, dict[str, Any]] = {}
#: Set while a host runs: makes it run the entries as saved now (:func:`apply_config`).
_apply: Callable[[Collection[str]], Awaitable[list[str]]] | None = None
#: Set while a host runs: whether its server of that name listens now.
_listens: Callable[[str], bool] | None = None
#: Set while a host runs: its :meth:`~kiro_crew.channel_host.host.ChannelHost.ui_call`.
_ui_call: Callable[[str, str, dict[str, Any]], Awaitable[dict[str, Any]]] | None = None
#: How long :func:`apply_config` waits for a server it touched to listen: a little
#: over one start's own wait (``host.START_WAIT_SECS``). A start that fails ends it sooner.
APPLY_WAIT_SECS = 35.0
#: How often the payer of an owed chat reload asks again about a chat that is busy.
PAY_RETRY_SECS = 2.0
PAID, BUSY = "paid", "busy"
#: Its reloads under way, kept so that one whose payer was cancelled still ends.
_reloads: set[asyncio.Future[str]] = set()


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


def join_most(orch: Any, member: str | None) -> int:
    """How many waiting messages one turn of a *member* entry joins, read per message
    from the live config (else *orch*'s): ``channel_servers.join_waiting_max_messages``
    on a Slack entry while ``channel_servers.join_waiting_messages`` is on, else 0."""
    from kiro_crew.config import live

    section = (live.snapshot() or orch._cfg).channel_servers
    if member != "slack" or section.join_waiting_messages is not True:
        return 0
    return int(section.join_waiting_max_messages)


@dataclass(frozen=True)
class _Ready:
    """A message ``boot.deliver`` judged, with everything the turn it starts carries."""

    event: dict[str, Any]
    text: str
    #: How long its own text is in the turn (``deliver.message_size``).
    size: int
    trusted: bool
    replies_to: frozenset[tuple[str, str, str]]
    row_meta: dict[str, Any] | None
    on_turn: Callable[[Any], None] | None
    #: The thread the bot-turn count keeps, and whether this message moves it.
    counted: str
    wild_bot: bool
    person: bool


def _place(event: dict[str, Any]) -> tuple[str, str]:
    """The conversation and thread a message was posted in; a conversation's top level
    counts as one thread (a direct message's, a channel's), as the bot-turn count reads it."""
    data = event["data"]
    return str(data.get("conversation_id") or ""), str(data.get("thread_id") or "")


def _joins(turn: list[_Ready], ready: _Ready, most: int) -> bool:
    """Whether *ready* may join *turn*, the messages one turn already takes.

    One sender and one thread per turn, as the repository owner ruled on the RFC's
    open questions: so one reply destination, one ``[SLACK SENDER]`` block
    and one card line, and no turn carries two senders' permissions. Each message
    keeps the mark it has alone. A message over ``JOIN_LARGE_CHARS`` runs alone, and
    the turn holds at most ``JOIN_TEXT_MAX`` characters of message text.
    """
    from kiro_crew.channel_host.shim import JOIN_LARGE_CHARS, JOIN_TEXT_MAX

    first = turn[0]
    sizes = [r.size for r in turn]
    size = ready.size
    return (
        len(turn) < most
        and ready.trusted == first.trusted
        and _place(ready.event) == _place(first.event)
        and ready.event["data"]["user_id"] == first.event["data"]["user_id"]
        and ready.replies_to == first.replies_to
        and ready.row_meta == first.row_meta
        and size <= JOIN_LARGE_CHARS
        and sum(sizes) + size <= JOIN_TEXT_MAX
    )


def wildcard_bot_turn_limit(orch: Any) -> int:
    """How many posts in a row one thread takes from bots heard only through ``*``,
    read per message from the live config (else *orch*'s): the built-in Slack's own
    loop guard, ``slack.trusted_bot_turn_limit``, never under 1."""
    from kiro_crew.config import live

    return max(1, (live.snapshot() or orch._cfg).slack.trusted_bot_turn_limit)


def _takes_kept_bot_id(
    wanted: dict[str, Any], names: frozenset[str], started: dict[str, str]
) -> dict[str, str]:
    """``{server: the kept server that runs on its bot id}`` for the servers of *names*
    in *wanted* that sign in on a WeCom bot id a server of *wanted* outside *names*
    runs on: the id that server was started on (*started*), else its entry's.
    Blocking (a ``secret://`` id is read)."""
    from kiro_crew.channel_host.app_previews import entry_bot_id

    def bot_id(spec: Any) -> str:
        return entry_bot_id(spec.env) if spec.policy_member == "wecom" else ""

    kept = {
        started.get(n) or bot_id(s): n
        for n, s in wanted.items()
        if n not in names and (started.get(n) or bot_id(s))
    }
    return {n: kept[bot_id(s)] for n, s in wanted.items() if n in names and bot_id(s) in kept}


def _builtin_wecom_on(orch: Any, bot_id: str) -> str:
    """``"the built-in WeCom channel"`` while it is enabled on WeCom *bot_id*, else ``""``."""
    builtin = str(getattr(orch, "_wecom_bot_id", "") or "")
    if getattr(orch, "_wecom_enabled", False) and builtin and builtin == bot_id:
        return "the built-in WeCom channel"
    return ""


BOT_TURN_LIMIT_SLACK_THREAD_TEXT = (
    "Posts from unlisted bots are paused in this thread: {limit} in a row reached the limit. "
    "Reply in this thread and mention me to start the count again."
)
BOT_TURN_LIMIT_SLACK_TOP_LEVEL_TEXT = (
    "Posts from unlisted bots are paused here: {limit} in a row reached the limit. "
    "Post a new message here, not in a thread, and mention me to start the count again."
)


async def tell_bot_turn_limit(
    orch: Any,
    call: Callable[[str, dict[str, Any]], Awaitable[Any]],
    *,
    name: str,
    member: str,
    send_note: bool,
    unmark_line: Callable[[], None] | None,
    data: dict[str, Any],
    limit: int,
) -> None:
    """Tell people that a thread refused a bot's post at the bot turn limit.

    Sends only what the ledger reserved for this pause (``first_refusal``): the
    dashboard note naming the Bot *name* when *send_note*, and when *unmark_line* is
    given the Slack line, posted by *call* (the receiving bot's own tool call) where
    the count is kept: the thread, or the conversation's top level. A failed line
    calls *unmark_line*, so the next refused post tries it again. Best-effort: the
    drop stands whatever this manages to send.
    """
    from urllib.parse import quote

    state = orch.dashboard_state
    if send_note and state is not None:
        try:
            state.notify(
                "agent",
                "Posts from unlisted bots paused in a thread",
                f"{name} reached the limit of posts in a row from unlisted bots in one thread "
                f"or channel ({limit}), so it now ignores their posts there. A person's message "
                "in that same place that mentions the bot starts the count again.",
                url=f"/members?member={quote(member, safe='')}" if member else None,
                i18n={"id": "bot_turn_limit_paused", "params": {"name": name, "limit": limit}},
            )
        except Exception:  # noqa: BLE001 - the Slack line below still reports it
            logger.warning("channel host: bot turn limit notification failed", exc_info=True)
    if unmark_line is None:
        return
    conversation = str(data.get("conversation_id") or "")
    thread_id = str(data.get("thread_id") or "")
    template = (
        BOT_TURN_LIMIT_SLACK_THREAD_TEXT if thread_id else BOT_TURN_LIMIT_SLACK_TOP_LEVEL_TEXT
    )
    text = template.format(limit=limit)
    try:
        if thread_id:
            await call(
                "reply_in_thread",
                {"conversation": conversation, "thread_id": thread_id, "text": text},
            )
        else:
            await call("send_message", {"conversation": conversation, "text": text})
    except Exception as exc:  # noqa: BLE001 - retry on the next refusal
        unmark_line()
        logger.warning("channel host: bot turn limit line not posted (%s)", exc)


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


def config_held() -> dict[str, str]:
    """The entries the running host holds back, and why (:data:`host_held`)."""
    return host_held


def config_held_by() -> dict[str, str]:
    """Who has the bot id of each entry held as ``same_bot_twice`` (:data:`host_held_by`)."""
    return host_held_by


def config_denied() -> frozenset[str]:
    """The server names the ``channels`` policy denied when the host last read its
    entries (:data:`host_denied`)."""
    return host_denied


def host_running() -> bool:
    """Whether a host runs, so :func:`apply_config` can apply a saved entry."""
    return _apply is not None


def server_listening(name: str) -> bool:
    """Whether the running host's server *name* listens now; False while no host runs.

    The host's own word, which the Bots page reads beside the Bot's key file: a
    key file can outlive its server (a child that exited after it listened, a key
    folder the host cannot write), so one alone never says a connection runs.
    """
    return _listens is not None and _listens(name)


async def ui_call(server: str, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    """Call UI tool *tool* of the running host's server *server* with the host's UI
    key. ``RuntimeError`` while no host runs, ``OSError`` while that server does not."""
    call = _ui_call
    if call is None:
        raise RuntimeError("no channel host runs")
    return await call(server, tool, args)


def granted_servers_listen(bot: str) -> bool:
    """Whether a host runs and each server granted to the Bot named *bot* listens now.

    A Bot chat's facades read their server's key file and tool list once, when the
    chat's agent starts, so a chat started sooner stays without that server's tools.
    """
    from kiro_crew.channel_host.bot_grant import facade_of

    if _listens is None:
        return False
    for entry in host_grants.get(bot, {}).values():
        served = facade_of(entry, str(entry["env"]["KIROCREW_HOME"]))
        if served is None or not _listens(served[0]):
            return False
    return True


async def apply_config(restart: Collection[str] = ()) -> list[str] | None:
    """Make the running host run ``channel_servers.servers`` as ``config.json`` holds it now.

    The config is read again. With no *restart*, each server whose entry reads
    differently from what the host runs is replaced
    (:meth:`host.ChannelHost.apply_server`): a new entry's server starts, a changed
    one restarts in place, a removed one stops, and one whose entry reads the same
    keeps running untouched. With *restart*, the named entries and their shared
    servers restart, changed or not. Other servers keep what they run, a waiting
    change included, only while the grouping and its credential references match
    what the host runs. Otherwise every waiting change is applied too. A server
    the policy denies now is not started; one the host
    already runs takes its saved entry all the same, and its own loop keeps it
    stopped until the policy lets it. The sender and
    conversation lists each message is judged by, and the facades a Bot chat
    mounts, change in the same step as the servers they belong to.

    Returns the names of the servers it touched, once each listens, failed to
    start or :data:`APPLY_WAIT_SECS` passed. ``None`` when no host runs (the
    ``slack_v2`` switch was off when this gateway started): only a restart applies
    anything then.
    """
    return None if _apply is None else await _apply(restart)


async def apply_saved_servers(orch: Any) -> list[str] | None:
    """The gateway's applier for ``channel_servers.servers``: :func:`apply_config`.

    A save on the Bots page applies its own entry and this finds it already running.
    With Slack over the relay a running host applies nothing live, so a changed entry
    waits for a restart there and the log says so; with no host (the ``slack_v2``
    switch was off at start) no entry runs either way.
    """
    applied = await apply_config()
    task = getattr(orch, "_channel_host_task", None)
    if applied is None and task is not None and not task.done():
        logger.warning(
            "channel host: channel_servers.servers changed while Slack runs over the "
            "relay; restart Kiro Crew to apply it"
        )
    return applied


async def _reload_chat(orch: Any, session_key: str) -> None:
    """Reload the open chat *session_key* onto its spec now, or at its turn end when
    it is busy. One with no agent process reads the spec at its next start."""
    from kiro_crew.dashboard.crewmate_worker_reload import is_owed, reload_if_idle
    from kiro_crew.dashboard.resource_wakes import slot_key_for

    state = orch.dashboard_state
    slot = state.get_slot(slot_key_for(session_key)) if state is not None else None
    # A reload the chat already owes reads this spec at its turn end, and keeps the
    # notice and the callback it was asked with.
    if slot is not None and not is_owed(state, slot):
        await reload_if_idle(
            state,
            slot,
            notice="Session reloaded so this bot's chat picks up its channel connection. "
            "The conversation is kept.",
        )


async def _reload_unheld(orch: Any, session_key: str, also: Callable[[], None]) -> str:
    """Reload the open chat *session_key* for a reload the host owes it and nobody
    asked for now (``settle``). Unlike :func:`_reload_chat` it never reloads a chat a
    background job holds, and never leaves the reload to the chat's turn end.
    :data:`PAID` once the chat runs on its spec, or has no agent process to reload.
    :data:`BUSY`, ask again: a turn, a queued message, a background job or a reload
    under way keeps the chat. A reload it owes another caller mounts this spec too:
    *also* is added to it, and it runs here once the chat is free, or at its turn end.
    """
    from kiro_crew.dashboard import crewmate_worker_reload as reloads
    from kiro_crew.dashboard.resource_wakes import slot_key_for

    state = orch.dashboard_state
    slot = state.get_slot(slot_key_for(session_key)) if state is not None else None
    if slot is None:
        return PAID
    reloads.also_on_reloaded(state, slot, also)
    reload = asyncio.ensure_future(
        reloads.reload_unless_held(
            state,
            slot,
            notice="Session reloaded so this bot's chat picks up its channel connection. "
            "The conversation is kept.",
        )
    )
    _reloads.add(reload)
    reload.add_done_callback(_reloads.discard)
    # Shielded: a host stop that cancels the payer leaves a reload under way to
    # finish, as one an apply runs does.
    return BUSY if await asyncio.shield(reload) == reloads.BUSY else PAID


def config_shared() -> dict[str, dict[str, Any]]:
    """The entries the running host runs as one server with others (:data:`host_shared`)."""
    return host_shared


def _shares_one_app(orch: Any) -> bool:
    """Whether entries on the same credentials are run as one server.

    Not while the built-in Slack runs over the Kiro relay: there every entry goes
    through the relay's one app, which has its own rule for who takes a channel.
    """
    from kiro_crew.config.sections_slack import SLACK_TRANSPORT_RELAY

    return not (
        getattr(orch, "_slack_enabled", False)
        and getattr(orch, "_slack_transport", "") == SLACK_TRANSPORT_RELAY
    )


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
    """:func:`_start_channel_host`, then mark the start done (``_bot_slack_settled``):
    until then the relay's Slack door holds a channel a Bot's entry claims (503)."""
    try:
        await _start_channel_host(orch, permitted, is_owner)
    finally:
        orch._bot_slack_settled = True


async def _start_channel_host(
    orch: Any,
    permitted: Callable[[str], bool],
    is_owner: Callable[[str, str, str, str], bool],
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
    default names nobody. It is asked only for a live message, and picks the owner's
    label on the line the model reads (for a turn that already follows the chat's
    grants) and whom an edition's message gate may answer as the owner
    (``message_gate.ChannelEvent``), nothing else: it starts and grants nothing.
    """
    task = getattr(orch, "_channel_host_task", None)
    if task is not None and not task.done():
        return
    from kiro_crew.channel_host.app_previews import SAME_BOT_TWICE, held_back, previews_on

    global started_with_preview, started_previews
    root = getattr(orch, "_cfg", None)
    cfg = getattr(root, "channel_servers", None)
    #: The channel-server previews on at start: Slack's and each app's own.
    on = previews_on(root, PREVIEW_NAME) if root is not None else frozenset()
    started_with_preview = PREVIEW_NAME in on
    started_previews = on
    from kiro_crew.channel_host.bot_messaging_boot import start_bot_messaging

    await start_bot_messaging(orch)
    # shortcut: the switch is read at start only, so it takes effect after a restart
    # (its Settings row says so); a live start/stop needs the dashboard to reach the
    # orchestrator, which config_watch cannot today. The entries of a host that runs
    # are applied without one (apply_config).
    if cfg is None or not on:
        return
    from kiro_crew.channel_host import card_notice
    from kiro_crew.channel_host.bot_grant import grant_facades, resolve_grants
    from kiro_crew.channel_host.deliver import (
        deliver_to_session,
        event_text,
        heard_message,
        joined_text,
        listed_message,
        message_size,
        owner_message,
        person_message,
        sender_meta,
        stop_session,
    )
    from kiro_crew.channel_host.grouping import clear_stale, restart_names
    from kiro_crew.channel_host.host import DROPPED, ChannelHost
    from kiro_crew.channel_host.message_gate import REFUSED, MessageGate
    from kiro_crew.channel_host.settings import entry_fingerprint, parse_servers
    from kiro_crew.channel_host.shim import JOIN_LARGE_CHARS, Joined
    from kiro_crew.config.paths import data_home
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.mcp_gateway.secret_uri import resolve_secret_uris
    from kiro_crew.slack.events_inbound import TrustedBotTurnLedger

    global _apply, _listens, _ui_call
    home = data_home()
    from kiro_crew.channel_host import listen_rights

    #: ``channel_servers.slack_listen_rules`` as this gateway started (restart only).
    listen_on = listen_rights.switch_on()
    from kiro_crew.channel_host.slack_relay import relay_entry
    from kiro_crew.config.sections_slack import SLACK_TRANSPORT_RELAY

    #: Slack transport is the relay: its Slack entries keep their start-time spec.
    over_relay = getattr(orch, "_slack_transport", "") == SLACK_TRANSPORT_RELAY
    #: The spec each server was last given (``apply_server``), by server name.
    running: dict[str, ServerSpec] = {}
    loop = asyncio.get_running_loop()
    regroup: asyncio.Task[list[str]] | None = None
    #: Per shared server name, each member entry's env, from the last read.
    shared_envs: dict[str, list[dict[str, str]]] = {}
    #: Current checks by shared server name, retained for retiring servers until stopped.
    shared_checks: dict[str, list[dict[str, str]]] = {}
    #: Idle entries suppressed because a serving entry holds the same credentials.
    suppressed: set[str] = set()
    #: Per entry that shares a server, what the Bots page reads, from the last read.
    shared_read: dict[str, dict[str, Any]] = {}
    #: The entries the last read held back, and why (``app_previews.held_back``).
    held: dict[str, str] = {}
    held_by: dict[str, str] = {}
    #: The host, once made: a read asks it which WeCom Bot ID each server started on.
    hosts: list[ChannelHost] = []

    def regroup_once() -> None:
        nonlocal regroup
        if _apply is apply and (regroup is None or regroup.done()):
            regroup = loop.create_task(apply(()))

    def resolve_env(env: dict[str, str]) -> dict[str, str]:
        # The host passes its spec's env itself, not a copy or another server's equal env.
        # Called on a worker thread: read one snapshot, never the live table.
        name = next((s.name for s in tuple(running.values()) if s.shared and s.env is env), "")
        if not name:
            return resolve_secret_uris(env, home, subject="channel server")[0]
        members = shared_checks.get(name, [])
        try:
            resolved = [
                resolve_secret_uris(member, home, subject="channel server")[0] for member in members
            ]
            if resolved and all(value == resolved[0] for value in resolved):
                return resolved[0]
        except Exception:
            # A vault error cannot prove that every member still holds the same app.
            pass
        loop.call_soon_threadsafe(regroup_once)
        raise ValueError("Shared channel server credentials changed; start refused") from None

    def group(
        specs: list[ServerSpec], entries: set[str], live: set[str], complete: bool, parsed: bool
    ) -> tuple[list[ServerSpec], dict[str, dict[str, Any]]]:
        """*specs* with the entries on one app's credentials as one server. Blocking."""
        from kiro_crew.channel_host.grouping import group_servers

        nonlocal shared_envs, shared_checks, suppressed
        unresolved = False

        def resolve(env: dict[str, str]) -> dict[str, str]:
            nonlocal unresolved
            try:
                return resolve_secret_uris(env, home, subject="channel server")[0]
            except Exception:
                unresolved = True
                raise

        unformed: set[str] = set()
        run, shared = group_servers(specs, resolve, unformed=unformed)
        suppressed = {s.name for s in specs} - {s.name for s in run} - shared.keys()
        by_name = {s.name: s.env for s in specs}
        grouped: dict[str, list[dict[str, str]]] = {}
        for server in run:
            if server.shared:
                grouped.setdefault(server.name, []).extend(
                    by_name[name] for name, row in shared.items() if row["server"] == server.name
                )
        shared_envs = grouped
        previous_checks = shared_checks
        shared_checks = {
            s.name: previous_checks[s.name]
            for s in tuple(running.values())
            if s.shared and s.name in previous_checks
        } | grouped
        # Before any server starts: an entry that joined or left a group starts from
        # now, never from the marks of the server it ran under before. A failed vault
        # read, incomplete membership or unformed group cannot prove a group went away.
        if complete:
            infer = (
                parsed
                and not unresolved
                and not unformed
                and not any(row["refused"] for row in shared.values())
            )
            clear_stale(home / STATE_DIRNAME, run, shared, entries, live, infer=infer)
        else:
            clear_stale(home / STATE_DIRNAME, [], {}, set(), live, infer=False)
        return run, shared

    async def read(root: Any) -> tuple[dict[str, ServerSpec], frozenset[str], dict[str, str]]:
        """What *root*'s entries ask for: every server by name, the names the policy
        denies now, and each entry's fingerprint. Records nothing; which entries
        share a server is kept for :func:`record` (``shared_read``).

        Entries on one app's credentials are one server here, and a denied one is
        denied under its entries' names and its own."""
        nonlocal shared_read
        servers = root.channel_servers.servers
        parsed_specs = [listen_rights.switched(s, listen_on) for s in parse_servers(servers)]
        specs = await asyncio.to_thread(resolve_grants, parsed_specs, root)
        bot_count = sum(
            len(raw["bots"])
            for raw in servers.values()
            if isinstance(raw, dict) and isinstance(raw.get("bots"), dict)
        )
        parsed = len(specs) == len(servers) and sum(len(s.bots) for s in specs) == bot_count
        configured = list(specs)
        if not over_relay:
            from kiro_crew.bot_channels import MANAGED_BY
            from kiro_crew.channel_host.slack_relay import lacks_own_app

            # A Bots-page entry saved over the relay holds no token; over Socket Mode its
            # server would exit at start and respawn, so it is not started until a save
            # adds them. A hand-written entry may load its tokens some other way.
            tokenless = [
                s.name
                for s in specs
                if lacks_own_app(s) and (servers.get(s.name) or {}).get("managed_by") == MANAGED_BY
            ]
            if tokenless:
                logger.warning(
                    "channel host: not starting %s: no Slack bot and app token, which "
                    "slack.transport socket needs; add them on the Bots page",
                    ", ".join(tokenless),
                )
                specs = [s for s in specs if s.name not in tokenless]
        nonlocal held, held_by
        held_by = {}
        held = await asyncio.to_thread(
            held_back,
            specs,
            on,
            PREVIEW_NAME,
            orch,
            dict(running),
            held_by,
            hosts[0].signed_in() if hosts else {},
        )
        specs = [s for s in specs if s.name not in held]
        # An entry left out above (held, or with no tokens) is still configured: a
        # group it could belong to is not known whole, so no group's state is inferred
        # orphaned and dropped (``grouping.clear_stale``) until it runs again. An entry
        # of an app whose entries never group (WeCom) belongs to no group.
        from kiro_crew.channel_host.grouping import NEVER_GROUPED

        starting = {s.name for s in specs}
        parsed = parsed and all(
            s.policy_member in NEVER_GROUPED for s in configured if s.name not in starting
        )
        denied = await asyncio.to_thread(
            lambda: {s.name for s in specs if not permitted(s.policy_member)}
        )
        for s in specs:
            if s.name in denied:
                logger.warning(
                    "channel host: server %r (%s) is not permitted by the channels policy",
                    s.name,
                    s.policy_member,
                )
        entries = {
            name: entry_fingerprint(raw) for name, raw in servers.items() if isinstance(raw, dict)
        }
        shared_read = {}
        if _shares_one_app(orch):
            # Every configured entry is grouped, permitted or not: what is stale
            # follows the entries, not what the policy lets run now.
            specs, shared_read = await asyncio.to_thread(
                group,
                specs,
                {str(name) for name in servers},
                set(running),
                not (root._base_unreadable or root._overlay_unreadable)
                and "channel_servers" not in (root._read_degraded_sections or ()),
                parsed,
            )
            denied.update(row["server"] for name, row in shared_read.items() if name in denied)
        else:
            await asyncio.to_thread(
                clear_stale, home / STATE_DIRNAME, [], {}, set(), set(running), infer=False
            )
        return {s.name: s for s in specs}, frozenset(denied), entries

    def record(
        specs: Collection[ServerSpec], denied: frozenset[str], entries: dict[str, str]
    ) -> None:
        """Say what the host runs, for the Bots page and for a Bot chat's facades."""
        global host_entries, host_denied, host_grants, host_shared, host_held, host_held_by
        host_entries, host_denied, host_held, host_held_by = entries, denied, held, held_by
        host_grants = grant_facades(list(specs), str(home))
        host_shared = shared_read

    saved, denied, entries = await read(root)
    allowed = [s for name, s in saved.items() if name not in denied]
    if over_relay and not relay_mode(orch):
        skipped = [s.name for s in allowed if relay_entry(s)]
        if skipped:
            logger.warning(
                "channel host: not starting %s: the relay's Slack is not running",
                ", ".join(skipped),
            )
            allowed = [s for s in allowed if not relay_entry(s)]
    relay = None
    if relay_mode(orch):
        from kiro_crew.channel_host.slack_relay import BotRelay, without_own_app

        # Every Slack entry goes through the relay's shared app, never its own.
        allowed = [
            without_own_app(listen_rights.off_relay(s)) if relay_entry(s) else s for s in allowed
        ]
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
    #: The spec each server runs with, read by ``apply``.
    running.update({s.name: s for s in allowed})
    record(allowed, denied, entries)
    if not allowed:
        # The host still runs: a connection saved later starts on it (apply_config).
        logger.info("channel host: on, but no server to run")

    from kiro_crew.channel_host.posture_gate import conversation_permitted

    #: The spec a message's server is judged by, by server name (``index``).
    judged: dict[str, ServerSpec] = {}
    members: dict[str, str] = {}
    listed: dict[tuple[str, str], frozenset[str]] = {}
    real: set[str] = set()
    bots: dict[tuple[str, str], BotSpec] = {}

    def index(specs: Collection[ServerSpec]) -> None:
        """Rebuild every table a message is judged by from *specs*, in one step with
        no wait: a server's sender lists never outlive the entry they were read from."""
        judged.clear()
        judged.update({s.name: s for s in specs})
        members.clear()
        members.update({s.name: s.policy_member for s in specs})
        # Only an entry that names a Bot: the recorded decision covers a Bot's own
        # chat, so an entry bound to a session key by hand keeps every turn untrusted.
        listed.clear()
        listed.update(
            {
                (s.name, b.name): frozenset(b.allow_senders)
                for s in specs
                for b in s.bots
                if b.crew_bot
            }
        )
        # An entry that talks to the chat app itself. One pointed at a loopback
        # stand-in (no ``CHANNEL_REAL``) hears whatever answers on that port, so it
        # proves nothing.
        real.clear()
        real.update(s.name for s in specs if s.env.get("CHANNEL_REAL") == "1")
        bots.clear()
        bots.update({(s.name, b.name): b for s in specs for b in s.bots})

    index(allowed)

    def proven_listed(server: str, bot: str, event: dict[str, Any]) -> bool:
        """Whether *event* is proven live from a sender *bot*'s allowed list admits.

        The one answer every reader in here shares: a plain message the running
        server of an entry that talks to the chat app itself vouches for now
        (:func:`listed_message`), from an id *bot*'s ``allow_senders`` lists by name,
        a person's or a bot's. The list is the owner's own word on who may use the
        Bot. A ``*`` in it stands for every sender, a person or another bot, in a
        conversation the Bot's ``allow_conversations`` lists: never a one-to-one
        direct message, and nobody while that list is empty.
        """
        if members.get(server) not in TRUSTED_LIVE_MEMBERS or not listen_rights.trusts(
            bots.get((server, bot))
        ):
            # Any other chat app's listed senders, and listening rules, give no Trust.
            return False
        return server in real and listed_message(event, admits(server, bot, event))

    def admits(server: str, bot: str, event: dict[str, Any]) -> Callable[[str], bool]:
        """Whether a sender id is one *bot*'s ``allow_senders`` lists for *event*'s
        conversation: by name, or ``*`` in a conversation it lists."""
        named = listed.get((server, bot), frozenset())
        conversation = str(event["data"].get("conversation_id") or "")
        everyone = "*" in named and bots[(server, bot)].lists_channel(conversation, members[server])
        return lambda user_id: user_id != "*" and (user_id in named or everyone)

    def heard(server: str, bot: str, event: dict[str, Any]) -> bool:
        """Whether *event* is a plain message from a sender *bot*'s list admits
        (:func:`admits`: by name, or ``*`` in a conversation it lists, never a
        one-to-one direct message), on a page the running server of an entry that talks
        to the chat app itself vouched for (``page_vouched``, the shim's origin proof),
        live or read back after a restart: the message the recorded decision lets the
        Bot answer in text where it came from (``reply_grant``)."""
        vouched = event.get("page_vouched")
        return (
            server in real
            and callable(vouched)
            and vouched() is True
            and heard_message(
                event,
                listen_rights.reply_admits(bots.get((server, bot)), admits(server, bot, event)),
            )
        )

    #: Per shared server, the last direct message no bot of it took: logged once,
    #: however many of its bots were handed it.
    unclaimed: dict[str, str] = {}
    #: Per bot and thread, the turns in a row that bots heard only through ``*``
    #: started (``deliver``). Kept in memory: a restart starts each count again.
    wild_bot_turns = TrustedBotTurnLedger()
    #: The notices of a thread at that limit still being sent, held so none is
    #: collected mid-flight.
    limit_notices: set[asyncio.Task[None]] = set()
    gate = MessageGate(orch, lambda server, tool, args: host.ui_call(server, tool, args))

    def takes(server: str, bot: str, conversation: str, event_id: str = "", kind: str = "") -> bool:
        """Whether *bot* takes an event from *conversation* (of Slack ``channel_type``
        *kind*): its own list or rules, or on a routing server the one bot it goes to."""
        spec = judged[server]
        if spec.takes(bots[(server, bot)], conversation, kind):
            return True
        if (
            spec.routes
            and event_id
            and unclaimed.get(server) != event_id
            and not any(spec.takes(b, conversation, kind) for b in spec.bots)
            and spec.direct(conversation, kind)
        ):
            unclaimed[server] = event_id
            logger.info(
                "channel host: %s: no Bot takes direct messages on this shared connection; "
                "dropped",
                server,
            )
        return False

    async def prepare(
        server: str, bot: str, session_key: str, event: dict[str, Any], *, limit_bots: bool = True
    ) -> bool | str | _Ready:
        """What *event* would start: a :class:`_Ready` turn, False to hold it, or
        ``DROPPED`` or ``REFUSED`` (the edition's gate, for this sender alone) for an
        event taken off the queue that starts no turn.

        *limit_bots* False skips the bot-turn limit (and its notice): for a post
        judged behind a turn not yet started, whose count it would move."""
        # Asked per message, as the built-in channels do: a deny added after the
        # start holds new messages without a restart (the cursor stays put).
        if server in members and not await asyncio.to_thread(permitted, members[server]):
            logger.info("channel host: %s is denied by the channels policy; held", server)
            return False
        conversation = str(event.get("data", {}).get("conversation_id") or "")
        # Asked for an empty id too: a pinned allowlist refuses it, an unpinned
        # leaf lets it through.
        if server in members and not await asyncio.to_thread(
            conversation_permitted, members[server], conversation
        ):
            # Dropped, as the built-in channel drops a message from a conversation
            # the policy's posture does not list: taken, never delivered.
            logger.info("channel host: %s conversation refused by the policy; dropped", server)
            return DROPPED
        # Read after the last wait above, with no wait before the trust is decided
        # below: a save that lands meanwhile is judged here, never the entry it replaced.
        spec, member = bots.get((server, bot)), members.get(server)
        if spec is None or member is None or spec.session != session_key:
            # Replaced, removed or given to another chat since this shim took the
            # event: held, and the shim that follows delivers it to the right chat.
            return False
        # The bot's own conversation list, or on a shared server the one bot the
        # conversation goes to: an event from a conversation it does not take is
        # taken off the queue and never delivered, so it starts no turn.
        kind = str(event.get("data", {}).get("channel_kind") or "")
        if not takes(server, bot, conversation, str(event.get("eventId") or ""), kind):
            return DROPPED
        # The owner id is asked per message: one set or changed since the start counts.
        workspace = str(event.get("data", {}).get("workspace") or "")
        entry_owner = spec.owner_id
        by_owner = server in real and owner_message(
            event, lambda user_id: is_owner(member, user_id, workspace, entry_owner)
        )
        # The edition's own gate, before anything is posted or started.
        if not gate.admits(server, bot, member, event, by_owner=by_owner):
            return REFUSED
        # Two Bots on ``*`` would answer each other without end. So a thread (a
        # conversation's top level counts as one) takes only so many posts in a row
        # from bots the list does not name, until a person writes there. A bot the
        # owner listed by id is not counted, nor is an event that does not say who
        # posted it (a server that marks no bot filters none either).
        data = event["data"]
        thread = f"{server}:{bot}:{conversation}:{data.get('thread_id') or ''}"
        person = person_message(event)
        wild_bot = (
            data.get("sender_is_bot") == "true" and data.get("user_id") not in spec.allow_senders
        )
        limit = wildcard_bot_turn_limit(orch)
        if limit_bots and wild_bot and wild_bot_turns.count(thread) >= limit:
            logger.info("channel host: %s: a thread reached the bot turn limit; dropped", server)
            send_note = wild_bot_turns.first_refusal(thread, "note") is not None
            unmark_line = (
                wild_bot_turns.first_refusal(thread, "line") if member == "slack" else None
            )
            if send_note or unmark_line is not None:
                notice = asyncio.create_task(
                    tell_bot_turn_limit(
                        orch,
                        lambda tool, args: host.bot_call(server, bot, tool, args),
                        name=spec.crew_bot or bot,
                        member=spec.crew_bot,
                        send_note=send_note,
                        unmark_line=unmark_line,
                        data=data,
                        limit=limit,
                    )
                )
                limit_notices.add(notice)
                notice.add_done_callback(limit_notices.discard)
            return DROPPED
        # Such a message starts a turn that follows the chat's grants, as a
        # dashboard message does; every other message's turn is untrusted.
        trusted = proven_listed(server, bot, event)
        # The owner's label on the line the model reads. Words only.
        owner = trusted and by_owner
        text = await asyncio.to_thread(
            event_text,
            server,
            event,
            owner=owner,
            trusted=trusted,
            member=member,
            entry_owner=entry_owner,
        )
        # Off the loop too: the cut redacts what it keeps.
        size = await asyncio.to_thread(message_size, event)
        return _Ready(
            event=event,
            text=text,
            size=size,
            trusted=trusted,
            # Its turn may answer in text where it came from (``reply_grant``).
            replies_to=(
                frozenset({(server, bot, conversation)})
                if conversation and heard(server, bot, event)
                else frozenset()
            ),
            # A listed person's proven post names its sender to the turn: the
            # ``[CURRENT USER]`` line and the ``[SLACK SENDER]`` block.
            row_meta=sender_meta(
                event,
                owner=owner,
                trusted=trusted,
                member=member,
                entry_owner=entry_owner,
            ),
            # A card the turn this message starts raises gets one line in its thread.
            # Only a message: a reaction's message may be a reply, not a thread.
            on_turn=(
                (
                    lambda slot: card_notice.note_turn(
                        slot,
                        lambda tool, args: card_line(
                            server,
                            bot,
                            (session_key, effective_session_key(slot)),
                            member,
                            tool,
                            args,
                        ),
                        conversation=conversation,
                        thread_id=str(data.get("thread_id") or data.get("message_id") or ""),
                    )
                )
                if member == "slack" and data.get("kind") == "message"
                else None
            ),
            counted=thread,
            wild_bot=wild_bot,
            person=person,
        )

    async def start(session_key: str, turn: list[_Ready], *, joined: bool) -> bool:
        """Start one turn in *session_key* with the messages of *turn*, which share
        their mark, reply destination, sender and thread (:func:`_joins`).

        *joined* (``channel_servers.join_waiting_messages`` on): the turn starts now or
        the messages wait in the server's queue, never in the chat's own, and its text
        is :func:`joined_text`'s. Off, one message's turn starts as it always did."""
        first = turn[0]
        # Start-only: a turn now, or the messages stay unacked in the server.
        start_only: dict[str, Any] = {"admit": lambda slot: True} if joined else {}
        taken = await deliver_to_session(
            lambda: orch.dashboard_state,
            session_key,
            joined_text([r.text for r in turn]) if joined else first.text,
            **start_only,
            trusted=first.trusted,
            # An untrusted turn may not start a workflow run under a grant; a turn
            # that follows the grant itself is not held (``deliver_to_session``).
            hold_under_grants=workflows_on(orch),
            replies_to=first.replies_to,
            row_meta=first.row_meta,
            on_turn=first.on_turn,
        )
        # Counted once the turn started: a held message is tried again. Any event of
        # such a bot counts; only a person's plain message starts the count again (a
        # reaction to a threaded reply arrives without its thread id).
        for r in turn if taken else ():
            if r.wild_bot:
                wild_bot_turns.increment(r.counted)
            elif r.person and r.event["data"].get("kind") == "message":
                wild_bot_turns.reset(r.counted)
        return taken

    async def deliver(server: str, bot: str, session_key: str, event: dict[str, Any]) -> bool | str:
        ready = await prepare(server, bot, session_key, event)
        if not isinstance(ready, _Ready):
            return DROPPED if ready is REFUSED else ready
        return await start(session_key, [ready], joined=join_most(orch, members.get(server)) > 0)

    async def deliver_group(
        server: str, bot: str, session_key: str, events: list[dict[str, Any]]
    ) -> Joined:
        """Start one turn with the front of *events*, the messages that waited.

        The turn takes the longest run from the front that :func:`_joins` lets share
        one turn, at most ``channel_servers.join_waiting_max_messages`` of them; an
        event dropped on the way is taken with them. The message that ends the run
        is not prepared twice for nothing: it is the next call's first.

        Once the turn has a message, a bot's or app's post ends it unjudged: the
        bot-turn count such a post is judged by moves only once the turn started. A
        message held on the way holds the whole run."""
        most = join_most(orch, members.get(server))
        turn: list[_Ready] = []
        lead = end = 0
        for n, event in enumerate(events):
            if turn and event["data"].get("sender_is_bot") == "true":
                # Taken with the turn only when dropped for its conversation or its
                # Bot; otherwise it ends the turn, and is judged once that started.
                ahead = await prepare(server, bot, session_key, event, limit_bots=False)
                if ahead is DROPPED and _place(event)[0] == _place(turn[0].event)[0]:
                    # Its own conversation refused on the way: nothing starts.
                    return Joined(lead, (), True)
                if ahead is DROPPED or ahead is REFUSED:
                    end = n + 1
                    continue
                if not isinstance(ahead, _Ready):
                    return Joined(lead, (), True)
                break
            ready = await prepare(server, bot, session_key, event)
            if ready is DROPPED or ready is REFUSED:
                same = bool(turn) and _place(event)[0] == _place(turn[0].event)[0]
                if same and ready is DROPPED:
                    # Its own conversation refused on the way (a policy changed):
                    # nothing in this run starts, and the next try judges it again.
                    return Joined(lead, (), True)
                lead = n + 1 if not turn else lead
                end = n + 1
                continue
            if not isinstance(ready, _Ready):
                # Held (a policy that now denies, a Bot moved): nothing in this run
                # starts, and the next try judges it all again.
                return Joined(lead, (), True)
            if turn and not _joins(turn, ready, most):
                break
            turn.append(ready)
            end = n + 1
            if (
                ready.size > JOIN_LARGE_CHARS
                or len(turn) >= most
                or event["data"].get("sender_is_bot") == "true"
            ):
                break
        if not turn:
            return Joined(lead, (), False)
        if not await start(session_key, turn, joined=most > 0):
            return Joined(lead, (), True)
        return Joined(end, tuple(r.event for r in turn), False)

    async def card_line(
        server: str,
        bot: str,
        sessions: tuple[str, ...],
        member: str,
        tool: str,
        args: dict[str, Any],
    ) -> Any:
        """Post a card line as *bot*, once the gates its own messaging tools ask allow it
        for each of *sessions*: the Bot's configured session and the one its turn runs
        as (``dashboard:review`` for a Bot bound to ``review``), which a policy may
        judge apart."""
        for key in dict.fromkeys(sessions):
            why = await asyncio.to_thread(card_notice.channel_refusal, key, member)
            if why is not None:
                raise PermissionError(why)
        return await host.bot_call(server, bot, tool, args)

    async def conversation_ok(member: str, conversation: str) -> bool:
        return await asyncio.to_thread(conversation_permitted, member, conversation)

    async def may_stop(server: str, bot: str, conversation: str, kind: str = "") -> bool:
        member = members.get(server)
        if member is None or not await asyncio.to_thread(permitted, member):
            return False
        # A Stop checks whether the receiving bot takes the conversation, as it reads
        # now. Read after the wait above, with no wait before its use.
        if (server, bot) not in bots or not takes(server, bot, conversation, "", kind):
            return False
        # A Stop from a conversation the posture does not list is dropped, as a
        # message from it is.
        return await conversation_ok(member, conversation)

    async def stop(
        server: str, bot: str, session_key: str, conversation: str, kind: str = ""
    ) -> None:
        if await may_stop(server, bot, conversation, kind):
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
    host: ChannelHost = ChannelHost(
        allowed,
        home / STATE_DIRNAME,
        deliver,
        resolve_env,
        permitted_now,
        bot_permitted,
        stop,
        turn=lambda session_key: running_turn(orch, session_key),
        bot_id_outside=lambda bot_id: _builtin_wecom_on(orch, bot_id),
        may_stop=may_stop,
        deliver_group=deliver_group,
        join=lambda server: join_most(orch, members.get(server)),
        **host_kwargs,
    )
    hosts.append(host)

    def listens(name: str) -> bool:
        server = host.server(name)
        return (
            server is not None
            and server.ready.is_set()
            and server.proc is not None
            and server.proc.returncode is None
        )

    _listens = listens

    async def ui(server: str, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        return await host.ui_call(server, tool, args)

    _ui_call = ui
    applying = asyncio.Lock()
    #: Bots whose chat is owed a reload once their servers listen.
    owed: set[str] = set()
    #: Pays ``owed`` when a server it waits for comes back by itself (``settle``).
    settling: asyncio.Task[None] | None = None
    #: Per Bot, what a reload its chat owes another caller runs (``paid_by_another``).
    paid: dict[str, Callable[[], None]] = {}

    def unready() -> set[str]:
        """The Bots with a server that does not listen now: their reload waits."""
        return {b.crew_bot for name, s in running.items() if not listens(name) for b in s.bots}

    def paid_by_another(bot: str) -> None:
        """Another caller's reload of *bot*'s chat ran. It paid the host's too when
        every server of the Bot listens by then; else the Bot stays owed."""
        if bot not in unready():
            owed.discard(bot)

    async def up(name: str, server: Any) -> None:
        """Wait until *server*, the host's server *name*, listens."""
        while not listens(name):
            if server.ready.is_set():
                # Marked ready with a child that has exited: its loop clears that soon.
                await asyncio.sleep(0.1)
            else:
                await server.ready.wait()

    async def settle() -> None:
        """Pay each reload still owed once its servers listen: a server that comes
        back by its own retry (after a chat app outage, say) starts with no apply.
        A chat that is busy, or that a background job holds, is asked again every
        :data:`PAY_RETRY_SECS`, and is paid once.
        shortcut: a job whose record never ends keeps its Bot owed until the next
        apply, as with no payer at all; bound the wait if such a record is seen.
        """
        while owed:
            asked: set[str] = set()
            async with applying:
                sessions = {
                    b.crew_bot: b.session for s in running.values() for b in s.bots if b.crew_bot
                }
                # Asked again after each reload: a server may come up while one runs.
                while due := sorted(owed - unready() - asked):
                    bot = due[0]
                    asked.add(bot)
                    also = paid.setdefault(bot, functools.partial(paid_by_another, bot))
                    outcome = PAID  # also when it fails: as an apply's, not tried again
                    try:
                        if bot in sessions:
                            outcome = await _reload_unheld(orch, sessions[bot], also)
                    except Exception:  # noqa: BLE001 - one chat must not end the payer
                        logger.warning("channel host: an owed chat reload failed", exc_info=True)
                    if outcome == PAID:
                        owed.discard(bot)
                waits = [
                    asyncio.ensure_future(up(name, server))
                    for name, s in running.items()
                    if any(b.crew_bot in owed for b in s.bots)
                    and (server := host.server(name)) is not None
                    and not listens(name)
                ]
            if asked & owed:
                waits.append(asyncio.ensure_future(asyncio.sleep(PAY_RETRY_SECS)))
            if not waits:
                return
            try:
                await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for waiter in waits:
                    waiter.cancel()

    def resettle() -> None:
        """Start :func:`settle` over on what is owed now. Called under ``applying``,
        so the one it replaces is not in the middle of a payment."""
        nonlocal settling
        if settling is not None:
            settling.cancel()
        settling = loop.create_task(settle(), name="channel-host-reloads") if owed else None

    async def apply(restart: Collection[str]) -> list[str]:
        nonlocal held, held_by
        from kiro_crew.config.loader import KiroCrewConfig

        async with applying:
            old, granted = dict(running), host_grants
            previous_envs, previous_suppressed = shared_envs, suppressed
            cfg = await asyncio.to_thread(KiroCrewConfig.load)
            # An unreadable file or malformed server section is not what was saved:
            # nothing stops or changes on it, and what runs keeps running.
            if (
                cfg._base_unreadable
                or cfg._overlay_unreadable
                or "channel_servers" in (cfg._read_degraded_sections or ())
            ):
                raise OSError("the config was not read whole; nothing was applied")
            saved, denied, entries = await read(cfg)
            # A partial read must not replace the grouping or credential checks of
            # an untouched server. Otherwise apply every waiting change, as a save does.
            partial = (
                bool(restart)
                and shared_read == host_shared
                and shared_envs == previous_envs
                and suppressed == previous_suppressed
            )
            restart = restart_names(restart, shared_read)
            # A server the policy denies now is not started. One the host already
            # runs still takes its saved entry, so its sender list is never older
            # than the save: its own loop keeps the child stopped under the policy
            # and starts it, on that entry, when the policy lets it. Its facades
            # stay too: each call through one asks the policy itself.
            wanted = {n: s for n, s in saved.items() if n not in denied or n in old}
            if partial:
                # Only the named servers: every other one keeps what it runs. In the
                # order the host runs them, a new one last: a Bot's first grant of a
                # kind keeps its alias (``grant_facades``).
                names = frozenset(restart)
                picked = {n: s for n, s in wanted.items() if n in names}
                wanted = {
                    n: picked.get(n, s) for n, s in old.items() if n not in names or n in picked
                }
                wanted.update(picked)
                # A named WeCom server may not sign in on a bot id a server this apply
                # keeps still runs on: WeCom would move the connection and stop the
                # other one. It is held until that one lets the id go.
                # Every other entry keeps the hold the host decided for it last.
                held = {
                    **{n: w for n, w in host_held.items() if n not in names},
                    **{n: w for n, w in held.items() if n in names},
                }
                held_by = {
                    **{n: h for n, h in host_held_by.items() if n not in names},
                    **{n: h for n, h in held_by.items() if n in names},
                }
                taking = await asyncio.to_thread(
                    _takes_kept_bot_id, wanted, names, host.signed_in()
                )
                for name, holder in taking.items():
                    wanted.pop(name, None)
                    held[name] = SAME_BOT_TWICE
                    held_by[name] = holder
                entries = {
                    **{n: e for n, e in host_entries.items() if n not in names},
                    **{n: e for n, e in entries.items() if n in names},
                }
                denied = (denied & names) | (host_denied - names)
            changed = sorted(
                name
                for name in {*old, *wanted}
                if name in restart or old.get(name) != wanted.get(name)
            )
            starts = {name: s.starts for name in changed if (s := host.server(name)) is not None}
            # Each changed server's shims end first, each between pages: none of its
            # messages is in flight when the tables change, so none is judged by one
            # entry and delivered under another. Then the tables, with no wait before
            # the first server: its new shims judge by the saved entry.
            for name in changed:
                await host.stop_shims(name)
            index(wanted.values())
            for name in changed:
                await host.apply_server(name, wanted.get(name))
                if name in wanted:
                    running[name] = wanted[name]
                else:
                    running.pop(name, None)
            # In the order just recorded too: a restart builds its order from here.
            # A server this apply did not change keeps the spec the host runs it on:
            # ``resolve_env`` finds a shared server by that very env object.
            kept = {n: s if n in changed else old.get(n, s) for n, s in wanted.items()}
            running.clear()
            running.update(kept)
            # Recorded only once every server took its spec: a failure above leaves
            # the page saying the changed connections still wait.
            record(wanted.values(), denied, entries)
            # A server the policy denies is not started by its loop: not waited for.
            down = {name for name in changed if name in denied}
            for name in changed:
                if name in denied:
                    continue
                server = host.server(name)
                if server is not None and not await server.listening(
                    starts.get(name, 0), APPLY_WAIT_SECS
                ):
                    logger.warning("channel host: server %r is not listening yet", name)
                    down.add(name)
            # A chat mounts its facades when its agent process starts, and a facade
            # reads its server's key file and tool list once. So a Bot's chat is
            # reloaded when its facades changed, or a server of its was named or
            # given another command or environment (a new token can change the
            # tools), and only once those servers listen. A removed facade's tool
            # names stay in the kept conversation and fail when called.
            sessions = {
                b.crew_bot: b.session
                for s in (*old.values(), *wanted.values())
                for b in s.bots
                if b.crew_bot
            }
            for name in changed:
                before, after = old.get(name), wanted.get(name)
                launch = (
                    before and after and (before.command, before.env) != (after.command, after.env)
                )
                if after and (name in restart or launch):
                    owed.update(b.crew_bot for b in after.bots if b.crew_bot)
            owed.update(b for b in {*granted, *host_grants} if granted.get(b) != host_grants.get(b))
            # Every server that does not listen, one this apply did not touch included.
            down.update(
                n for n in wanted if (s := host.server(n)) is not None and not s.ready.is_set()
            )
            waiting = {b.crew_bot for name in down if name in wanted for b in wanted[name].bots}
            for bot in sorted(owed - waiting):
                owed.discard(bot)
                if bot in sessions:
                    await _reload_chat(orch, sessions[bot])
            resettle()
            logger.info("channel host: applied the saved entries to %s", changed or "no server")
            return changed

    # shortcut: with Slack over the relay, nothing is applied live: the relay reads
    # its channel claims and each server's environment once, at start, so a save
    # waits for a gateway restart there, as before (the page offers that restart).
    # Upgrade once the relay can claim again for one server.
    if not over_relay:
        _apply = apply

    async def _run() -> None:
        global _apply, _listens, _ui_call
        try:
            await host.run()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("channel host stopped")
        finally:
            if _apply is apply:
                _apply = None
            if _listens is listens:
                _listens = None
            if _ui_call is ui:
                _ui_call = None
            if regroup is not None:
                regroup.cancel()
                await asyncio.gather(regroup, return_exceptions=True)
            if settling is not None:
                settling.cancel()
                await asyncio.gather(settling, return_exceptions=True)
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

    global host_entries, host_denied, host_grants, host_shared, host_held, host_held_by
    global _apply, _listens, _ui_call
    _apply = None
    _listens = None
    _ui_call = None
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
    host_shared = {}
    host_held = {}
    host_held_by = {}
    unregister = getattr(orch, "_channel_host_unregister", None)
    if unregister is not None:
        orch._channel_host_unregister = None
        unregister()
