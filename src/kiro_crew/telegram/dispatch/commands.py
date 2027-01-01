"""The handlers behind Telegram's chat commands.

``TelegramDispatcher.handle_message`` parses a command and dispatches it through
``self``; the handlers here implement ``/kirocrew dashboard``, ``/yolo``, ``/cron``,
``/spawn``, ``/task``, ``/link``, ``/unlink`` and ``/compact``, the direct-message gate
for host-wide listings, the owner gate every command on a Bot's conversation passes
(``_authorize_bot_command``), and markdown replies. The channel-neutral half of each
command lives in ``messaging/commands.py`` and ``messaging/link.py``. ``/stop`` and
``/title`` stay in ``transport_dispatch.py``, where repository guards read them, and
the bare privacy modifiers stay inline in ``handle_message``; ``/model`` and
``/agent`` are ``dispatch/pickers.py`` and ``/voice`` is ``dispatch/voice.py``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, NamedTuple

from kiro_crew.messaging.commands import (
    COMPACT_ACCOUNT_CHANGED_TEXT,
    YOLO_PHRASING_PLAIN,
    compact_unsupported_backend,
    compact_unsupported_reply,
    cron_command_reply,
    format_ttl,
    keeps_session_on_unhelpful_compaction,
    normalize_task_arg,
    parse_dashboard_ttl,
    run_yolo_command,
    spawn_task_reply,
    start_compaction,
    task_arg_reply,
)
from kiro_crew.messaging.link import (
    rebind_conversation_location,
    release_conversation_location,
)
from kiro_crew.messaging.session_resume import ResumeReleaseError
from kiro_crew.session_map import ConversationOwnershipConflict
from kiro_crew.telegram.client import TELEGRAM_MAX_TEXT
from kiro_crew.telegram.commands import parse_dashboard_argument
from kiro_crew.telegram.renderer import (
    _split_markdown_bounded,
    _utf16_len,
    md_to_telegram_html_safe,
)

if TYPE_CHECKING:
    from kiro_crew.telegram.transport_dispatch import TelegramDispatcher

#: The dispatcher's one logger, named for the facade module operators filter on.
logger = logging.getLogger("kiro_crew.telegram.transport_dispatch")

_RELEASE_FAILURE = (
    "⚠️ Could not leave the resumed session safely, so nothing changed. "
    "Try again before sending another message."
)


async def _handle_dashboard(
    self: TelegramDispatcher, route: tuple[str, str], chat_id: int, text: str, user_id: int
) -> None:
    """Generate and send a presigned dashboard login link.

    Mirrors the Slack ``/kirocrew dashboard`` implementation: calls
    ``generate_token`` directly (never via shell) and builds the URL from
    the ``dashboard.url`` config (``KIROCREW_PORT`` overrides the port,
    matching every other link producer).

    DM-only: a presigned link posted into a forum Topic would hand a
    dashboard login to every member of the supergroup, so group requests
    are refused with a pointer to DM — the same token-leak policy as
    Slack's always-DM delivery.
    """
    from kiro_crew.telegram import transport_dispatch as facade

    assert self.client is not None
    from kiro_crew.dashboard.token_auth import (
        MAX_SESSION_TTL_SECS,
        generate_token,
        owner_mint_extra,
        parse_duration,
    )
    from kiro_crew.dashboard.urls import (
        dashboard_origin,
        login_link_host,
        parse_dashboard_url,
    )

    thread = self._route_thread(route)
    if not self._is_private_route(route):
        await self._reply(
            chat_id,
            "🔒 Dashboard links are only sent in a direct message — "
            "DM me `/kirocrew dashboard`.",
            thread=thread,
        )
        return
    ttl_secs = min(
        parse_dashboard_ttl(parse_dashboard_argument(text), parse_duration=parse_duration),
        MAX_SESSION_TTL_SECS,
    )
    try:
        # The owner's own link carries the owner's dashboard session, as the
        # owner's Slack link does: the sender must be the id the owner named as
        # theirs (``telegram.owner_user_id``, the KIROCREW_OWNER_ID of this
        # channel), read live so a removed owner stops at once. Being the only
        # allow-listed id is NOT that proof: an operator may allow-list one
        # other person. The subject is the one the dashboard's owner gate admits
        # (its owner id, else ``local-app``), so the link needs the dashboard
        # attached. Every other link stays under the sender's own id, which the
        # owner's chat refuses.
        owner_id = self._live_cfg().telegram.owner_user_id
        state = getattr(self, "dashboard_state", None)
        if state is not None and type(owner_id) is int and owner_id > 0 and user_id == owner_id:
            from kiro_crew.shared_crew.owner import DEFAULT_OWNER_SUBJECT

            subject = str(getattr(state, "owner_id", "") or "") or DEFAULT_OWNER_SUBJECT
            token = generate_token(subject, ttl_seconds=ttl_secs, extra=owner_mint_extra())
        else:
            token = generate_token(str(user_id), ttl_seconds=ttl_secs)
        origin = dashboard_origin(self.cfg.dashboard.url)
        if not origin:
            # No configured dashboard.url: fall back to the local port
            # (parse_dashboard_url applies the KIROCREW_PORT override).
            _, port = parse_dashboard_url(self.cfg.dashboard.url)
            origin = f"http://{login_link_host('localhost', port)}:{port}"
        url = f"{origin}/?token={token}"
        ttl_display = format_ttl(ttl_secs)
        # Credential issuance MUST be audited (backend-security-controls):
        # mirrors slack.dashboard_token and telegram.yolo_mode.
        facade.sel().log_api_access(
            caller=str(user_id),
            operation="telegram.dashboard_token",
            outcome="ok",
            source="telegram",
            resources=f"ttl={ttl_secs}",
        )
        await self._reply(
            chat_id,
            f"🔗 Dashboard link (valid {ttl_display}):\n{url}",
            thread=thread,
        )
    except Exception as exc:
        logger.warning("telegram /kirocrew dashboard: token generation failed", exc_info=True)
        try:
            facade.sel().log_api_access(
                caller=str(user_id),
                operation="telegram.dashboard_token",
                outcome="error",
                source="telegram",
                resources=f"ttl={ttl_secs}",
            )
        except Exception:
            # The audit trail must never turn a user-facing failure reply
            # into a crash; the warning above already captured the error.
            pass
        await self._reply(
            chat_id,
            f"⚠️ Could not generate dashboard link: {exc}",
            thread=thread,
        )


async def _handle_yolo(
    self: TelegramDispatcher, chat_id: int, arg: str, user_id: int, *, thread: int | None = None
) -> None:
    """Report or change the global auto-approve grant.

    The ladder, its replies, the off-loop mutators and the SEL row live in
    :func:`~kiro_crew.messaging.commands.run_yolo_command`. Reachable only by
    an allow-listed Telegram user, because ``transport.receive`` is
    deny-by-default before dispatch ever runs, which is why the user id is
    trustworthy as the audited caller; only the owner (``_is_owner``) changes it.
    """
    from kiro_crew.dashboard.chat_yolo import chat_app_refusal

    reply = await run_yolo_command(
        arg,
        source="telegram",
        caller=str(user_id),
        caller_is_owner=self._is_owner(user_id),
        phrasing=YOLO_PHRASING_PLAIN,
        settings_refusal=chat_app_refusal,
    )
    await self._reply(chat_id, reply, thread=thread)


async def _handle_cron(
    self: TelegramDispatcher, chat_id: int, arg: str, *, caller: str = "", thread: int | None = None
) -> None:
    """List / pause / resume / remove scheduled jobs, via the shared layer.

    *caller* is the Telegram user id, threaded through so ``remove all``'s SEL
    audit names the person who issued it rather than only the surface. Same
    attribution the Slack, dashboard, MCP and CLI paths carry.
    """
    if self.cron_service is None:
        await self._reply(chat_id, "Cron is not running on this instance.", thread=thread)
        return
    reply = await cron_command_reply(
        f"cron {arg}".strip(), self.cron_service, source="telegram", caller=caller
    )
    if reply is None:
        await self._reply(
            chat_id,
            "Usage: /cron list | pause <id> | resume <id> | remove <id>|all",
            thread=thread,
        )
        return
    await self._reply_markdown(chat_id, reply, thread=thread)


async def _handle_spawn(
    self: TelegramDispatcher,
    route: tuple[str, str],
    chat_id: int,
    arg: str,
    *,
    thread: int | None = None,
    session_key: str | None = None,
    user_id: int | None = None,
    target: CommandTarget | None = None,
) -> None:
    """Run a task in a background subagent, or list the running ones.

    A task started on a Bot's key runs on that Bot's memory: the key is bound to
    the Bot before the subagent reads its record, and only for the owner, on the
    conversation the owner gate authorized (*target*, :func:`_bind_bot_before_work`).
    """
    if self.subagent_manager is None:
        await self._reply(chat_id, "Subagents are not available on this instance.", thread=thread)
        return
    # Rotated: the subagent's completion arrives later and is routed by this
    # key, so binding it to a generation the next message abandons sends the
    # result to a conversation nobody is reading.
    key = session_key or self._rotated_session_key(route)
    if await _bind_bot_before_work(
        self,
        "spawn",
        arg,
        key,
        chat_id,
        thread,
        route=route,
        resumed=bool(session_key),
        user_id=user_id,
        target=target,
    ):
        return
    from kiro_crew.messaging import owner_grants

    # A task someone else starts gets none of the owner's grants, as their turn's spawn.
    with owner_grants.dispatching(user_id is None or not self._is_owner(user_id)):
        reply = await spawn_task_reply(arg, self.subagent_manager, key)
    if reply is None:
        await self._reply(chat_id, "Usage: /spawn <task>  ·  /spawn list", thread=thread)
        return
    await self._reply_markdown(chat_id, reply, thread=thread)


async def _handle_task(
    self: TelegramDispatcher,
    chat_id: int,
    arg: str,
    *,
    route: tuple[str, str],
    thread: int | None = None,
    session_key: str | None = None,
    user_id: int | None = None,
    target: CommandTarget | None = None,
) -> None:
    """Drive the task runner: ``run <spec>`` / ``status`` / ``cancel``.

    The originating session key rides along so a task that later blocks on an
    approval can tell THIS conversation, rather than only the Slack owner's DM
    — which is the whole notice a Telegram-only operator would never see. A run
    on a Bot's key is owner-only and binds the key first, as for ``/spawn``.
    """
    if self.task_runner is None:
        await self._reply(
            chat_id, "The task runner is not available on this instance.", thread=thread
        )
        return
    # Rotated, for the same reason as /spawn: the approval notice comes back
    # later and is routed by this key.
    key = session_key or self._rotated_session_key(route)
    if await _bind_bot_before_work(
        self,
        "task",
        arg,
        key,
        chat_id,
        thread,
        route=route,
        resumed=bool(session_key),
        user_id=user_id,
        target=target,
    ):
        return
    from kiro_crew.messaging import owner_grants

    with owner_grants.dispatching(user_id is None or not self._is_owner(user_id)):
        reply = await task_arg_reply(arg, self.task_runner, session_key=key)
    if reply is None:
        await self._reply(
            chat_id,
            "Usage: /task run <spec-path> | /task status | /task cancel",
            thread=thread,
        )
        return
    await self._reply_markdown(chat_id, reply, thread=thread)


def _starts_work(cmd: str, arg: str) -> bool:
    """Whether ``/spawn`` or ``/task`` with *arg* starts work on the conversation's key.

    ``/spawn <task>`` and ``/task run <spec>`` do; the listings and ``/task
    cancel`` read or stop the host's runner and never run anything on the key.
    """
    if cmd == "task":
        arg = normalize_task_arg(arg)
        return bool(arg) and arg.lower() not in ("status", "cancel")
    arg = arg.strip()
    return bool(arg) and arg.lower() not in ("list", "status")


#: The commands anyone allow-listed may still send on a Bot's conversation. Each
#: answers without touching the conversation (``help``, ``ping``, ``status``), acts
#: on the whole host behind a gate of its own (``sessions``, ``cron``, ``yolo``,
#: ``dashboard``), or is a picker (``agent``, ``bot``): ``/bots`` and a press on a
#: Bot row check the owner themselves, and an ``/agent`` template pick only moves
#: the route off the Bot's key (a template turn on a Bot-bound key is refused).
#: Every other command acts on the conversation or its provider, so on a Bot's it
#: is the owner's alone; a command added later is refused there until it is
#: listed here.
_BOT_OPEN_COMMANDS = frozenset(
    {"help", "ping", "status", "sessions", "cron", "yolo", "dashboard", "agent", "bot"}
)


class CommandTarget(NamedTuple):
    """The conversation a command was authorized against, read without awaiting.

    *key* is the resumed key, else the route's un-rotated key; *agent* is the
    route's resolved agent and *runs_bot* whether its ``/bots`` pick is current
    (never for a resumed key, the dashboard's conversation). The owner gate
    returns it, and the work it lets through runs and binds against it alone.
    """

    key: str
    agent: str
    runs_bot: bool


#: How many times the owner gate re-reads a target that moved under its record
#: lookup before it refuses: a target still moving is not one it can authorize.
_AUTHORIZE_ATTEMPTS = 3

#: The reply when a ``/spawn`` or ``/task run`` finds its conversation changed
#: between the owner gate and the work.
TARGET_CHANGED = (
    "⚠️ This conversation changed while your command was being checked, so "
    "nothing ran. Send it again."
)


def _command_target(
    self: TelegramDispatcher, route: tuple[str, str], resumed_key: str | None
) -> CommandTarget:
    """The conversation a command on *route* acts on right now (no await).

    The native key is read without settling rotation: a rotated generation is a
    fresh key, which only a current pick can make a Bot's.
    """
    agent = self._resolve_agent(route)
    runs_bot = resumed_key is None and self._route_runs_bot(route, agent)
    return CommandTarget(resumed_key or self._session_key(route), agent, runs_bot)


async def _target_bot(target: CommandTarget) -> str:
    """The Bot *target* belongs to, or ``""``.

    A current ``/bots`` pick runs the key as that Bot, as ``_run_turn`` does, so the
    pick alone answers; otherwise what the key's execution record names decides
    (``_bot_bound_store``), read off the loop.
    """
    from kiro_crew.telegram.dispatch.turn_engine import _bot_bound_store

    if target.runs_bot:
        return target.agent
    return await asyncio.to_thread(_bot_bound_store, target.key)


async def _conversation_bot(
    self: TelegramDispatcher, route: tuple[str, str], resumed_key: str | None
) -> str:
    """The Bot the conversation a command on *route* acts on belongs to, or ``""``.

    A *resumed_key* is the dashboard's conversation, so only its record is asked.
    """
    return await _target_bot(_command_target(self, route, resumed_key))


async def _authorize_bot_command(
    self: TelegramDispatcher,
    cmd: str,
    arg: str,
    route: tuple[str, str],
    chat_id: int,
    user_id: int,
    *,
    resumed_key: str | None,
    thread: int | None,
) -> CommandTarget | None:
    """Refuse a command on a Bot's conversation from anyone but the owner.

    The one owner gate for commands, asked before any of them runs: ``/compact``
    feeds the Bot's provider a focus, ``/model`` and ``/stop`` act on its running
    session, ``/new``, ``/link``, ``/title`` and the privacy modifiers change its
    conversation, and ``/spawn`` and ``/task run`` start work on its memory. Only
    :data:`_BOT_OPEN_COMMANDS` and the ``/spawn`` and ``/task`` listings pass; the
    listings keep their direct-message gate. The audit names the command;
    ``/spawn`` and ``/task`` record ``telegram.bot_spawn`` and ``telegram.bot_task``.

    Returns the :class:`CommandTarget` it authorized, or ``None`` when it refused.
    The record lookup awaits, and an owner's ``/bots`` or ``/agent`` pick can move
    the route meanwhile, so the target is read again after it: a moved target is
    authorized afresh, and one still moving after :data:`_AUTHORIZE_ATTEMPTS`
    reads is refused, never let through on a stale answer.
    """
    from kiro_crew.telegram.dispatch import pickers as _pickers

    work = cmd in ("spawn", "task")
    bot = ""
    for _attempt in range(_AUTHORIZE_ATTEMPTS):
        target = _command_target(self, route, resumed_key)
        if cmd in _BOT_OPEN_COMMANDS or self._is_owner(user_id):
            return target
        if work and not _starts_work(cmd, arg):
            return target
        bot = await _target_bot(target)
        if _command_target(self, route, resumed_key) != target:
            continue
        if not bot:
            return target
        break
    operation = f"telegram.bot_{cmd}" if work else f"telegram.bot_cmd_{cmd}"
    _pickers._audit_bot_refusal(user_id, operation, bot or target.agent)
    await self._reply(chat_id, _pickers.BOT_OWNER_ONLY, thread=thread)
    return None


async def _bind_bot_before_work(
    self: TelegramDispatcher,
    cmd: str,
    arg: str,
    session_key: str,
    chat_id: int,
    thread: int | None,
    *,
    route: tuple[str, str],
    resumed: bool,
    user_id: int | None,
    target: CommandTarget | None,
) -> bool:
    """Bind a ``/bots``-picked route's key to its Bot before ``/spawn`` or ``/task run``.

    The subagent or task runs under the key's execution record, so work sent
    before the Bot's first turn would otherwise find no record and run on Global
    memory with no Bot identity. It binds only the Bot of the *target* the owner
    gate authorized, and refuses when the route now runs another agent or kind:
    the work would land on a conversation nobody authorized. The owner is asked
    again before the bind, so a sender the gate let through on a template key
    never opens a Bot's memory. A picked Bot that does not resolve, or a
    binding that fails, refuses the work, as it refuses the turn. A *resumed*
    key is the dashboard's to bind. Returns whether it refused.
    """
    if resumed or not _starts_work(cmd, arg):
        return False
    now = _command_target(self, route, None)
    if target is None:
        target = now
    elif (now.agent, now.runs_bot) != (target.agent, target.runs_bot):
        await self._reply(chat_id, TARGET_CHANGED, thread=thread)
        return True
    if not target.runs_bot:
        return False
    from kiro_crew.telegram.dispatch import pickers as _pickers

    if user_id is None or not self._is_owner(user_id):
        _pickers._audit_bot_refusal(user_id or 0, f"telegram.bot_{cmd}", target.agent)
        await self._reply(chat_id, _pickers.BOT_OWNER_ONLY, thread=thread)
        return True
    from kiro_crew.memory_stores import UnknownMemoryStore
    from kiro_crew.slack.channel_crew import resolve_channel_crew
    from kiro_crew.telegram.dispatch.turn_engine import _bind_route_bot

    crew = await asyncio.to_thread(resolve_channel_crew, target.agent)
    if crew is None:
        await self._reply(chat_id, _pickers.BOT_GONE, thread=thread)
        return True
    try:
        await _bind_route_bot(self, session_key, crew.crew_agent)
    except UnknownMemoryStore as exc:
        await self._reply(chat_id, str(exc), thread=thread)
        return True
    return False


async def _require_direct_chat(
    self: TelegramDispatcher,
    cmd: str,
    route: tuple[str, str],
    chat_id: int,
    user_id: int,
    *,
    thread: int | None,
    subject: str,
) -> bool:
    """Refuse a host-wide listing outside a DM. True = the caller may proceed.

    The allow-list gates who may DRIVE a turn, not who can READ the reply, and a
    forum Topic is readable by the whole supergroup. So a command whose answer
    names state belonging to the host rather than to this conversation -- every
    session on the box, every scheduled job -- would disclose it to members who
    were never allow-listed at all. Same rule `/kirocrew dashboard` follows.

    Scoped to the LISTINGS, and per argument rather than per command. It is not
    "host-wide command" as a category: `/spawn <task>` and `/task run <spec>` act
    on THIS conversation's session and report on their own work, and `/stop` and
    `/compact` are how a forum operator drives the Topic they are in. Refusing
    those would break the forum surface to no benefit, since a caller who can
    reach them already had to be allow-listed.

    But the same command changes scope with its argument, which the command name
    does not show: `/spawn list` renders every subagent on the box with its task
    text, and `/task status` reports the one global runner. `lists_host_state`
    (`messaging/commands.py`) is the answer to that, held next to the functions
    that build those replies -- reading `/spawn <task>` and generalizing to
    `/spawn` is precisely how the listing got through the first time.

    Slack's equivalents have no such shape -- their reply lands in a DM or in a
    thread the caller is already in -- so this is the Telegram-specific half of
    the same rule rather than a divergence from parity.
    """
    from kiro_crew.telegram import transport_dispatch as facade

    if self._is_private_route(route):
        # A DM is the right AUDIENCE, and for a host-wide listing it also has to
        # be the right PERSON. `allowed_user_ids` is a list of people permitted
        # to talk to the agent, not a claim that any one of them is the operator,
        # so with several entries a listing of every conversation on the host
        # hands one allow-listed human another's conversation titles -- under the
        # default per-peer dm_scope those are separate sessions belonging to
        # separate people. This is the rule the owner notification already
        # follows for the same reason (messaging.md: "a channel must be able to
        # NAME the owner: exactly one configured target, or nothing", which cites
        # `/sessions`' owner-only rule as its premise); applying it here is that
        # rule reaching the surface it was named after.
        #
        # It costs an operator who lists two of their own accounts, which is the
        # same cost main accepted there: the count is over ALL configured
        # entries, because a two-person allow-list is a guess either way and
        # guessing wrong discloses a third party's titles.
        if len(self._allowed) <= 1:
            return True
        facade.sel().log_api_access(
            caller=str(user_id),
            operation=f"telegram.{cmd}_command",
            outcome="denied",
            source="telegram",
            resources=f"allowed_identities={len(self._allowed)}",
            error="no_unambiguous_owner",
        )
        await self._reply(
            chat_id,
            f"🔒 The {subject} names conversations across this whole install, so "
            "it is only sent when `telegram.allowed_user_ids` holds a single "
            "operator. It currently holds several, and the agent cannot tell "
            "which of them owns the install.",
            thread=thread,
        )
        return False
    facade.sel().log_api_access(
        caller=str(user_id),
        operation=f"telegram.{cmd}_command",
        outcome="denied",
        source="telegram",
        resources=f"chat={chat_id}",
        error="shared_topic_audience",
    )
    await self._reply(
        chat_id,
        f"🔒 The {subject} is only sent in a direct message. DM me `/{cmd}`.",
        thread=thread,
    )
    return False


async def _reply_markdown(
    self: TelegramDispatcher, chat_id: int, text: str, *, thread: int | None = None
) -> int | None:
    """Send a reply whose text carries markdown, rendered rather than literal.

    The shared command replies (``messaging/commands.py``) are written in the
    markdown Slack renders natively — ``*Your cron jobs:*``, backticked job
    ids — and Telegram's ``send_message`` defaults to plaintext, so posting
    them unrendered shows the asterisks and backticks to the user. Converted
    through the renderer's own translator so there is one markdown→Telegram
    grammar, with ``retry_plain`` so a conversion Telegram rejects degrades to
    readable text rather than failing the reply.

    Rendering markup is what makes this a redaction sink, and not all of this
    text is ours: ``/cron list`` and ``/tasks`` echo job and task names an LLM
    wrote, so a credential split by ``**`` survives the byte-level pass and
    the translator would rejoin the halves into one rendered key.
    ``md_to_telegram_html_safe`` redacts against the rendered form first;
    off-loop because that scan is the expensive half.

    A list reply (``/cron list``, ``/spawn list``) can render past one message,
    and the client's cap would cut its tail, dropping the last rows unseen. So a
    render over the cap is split by rendered length, as
    ``TelegramTransport.send_markdown`` does, graded with the composed redactor,
    and each part is sent rendered, in order, into the same Topic. A refused part
    stops the rest.
    """
    html_text = await asyncio.to_thread(md_to_telegram_html_safe, text)
    if _utf16_len(html_text) > TELEGRAM_MAX_TEXT:
        from kiro_crew.platform.context import redact_via_context

        parts = await asyncio.to_thread(
            _split_markdown_bounded, text, TELEGRAM_MAX_TEXT, redact_via_context
        )
        if len(parts) > 1:
            sent: int | None = None
            for part in parts:
                sent = await self._reply_markdown(chat_id, part, thread=thread)
                if sent is None:
                    return None
            return sent
        if parts:
            # A part the splitter cannot cut smaller has still been through the
            # composed redactor, so that part, not the first render, goes out.
            html_text = await asyncio.to_thread(md_to_telegram_html_safe, parts[0])
    return await self._reply(chat_id, html_text, thread=thread, parse_mode="HTML")


async def _handle_link(
    self: TelegramDispatcher,
    route: tuple[str, str],
    chat_id: int,
    *,
    resumed_key: str | None = None,
) -> None:
    """Re-enable mirroring of this conversation's dashboard tab back here.

    The rebind sequence, its batching and its reply live in the shared
    :func:`~kiro_crew.messaging.link.rebind_conversation_location`, the
    counterpart of the ``release_conversation_location`` that ``/unlink``
    uses; this only supplies Telegram's spelling of "this conversation" and
    of the unlink command.
    """
    assert self.client is not None
    thread = self._route_thread(route)
    if resumed_key is not None:
        await self._reply(
            chat_id,
            "⚠️ A resumed session is active here. Send /unlink first.",
            thread=thread,
        )
        return
    # Through the shared helper, which owns the claim-before-withdrawal
    # ordering and the single batched write. The key is ROTATED: a mirror
    # binding is DURABLE and re-read on the next inbound turn, so writing it
    # against a generation the idle window has retired would leave the very
    # next message unlinked again.
    # Off the loop: the batched write rewrites the whole session map, and on
    # the loop ``replace_with_retry`` skips its rename retry, so a short
    # Windows file hold would fail the write and lose the change on disk.
    try:
        reply = await asyncio.to_thread(
            rebind_conversation_location,
            self.sessions,
            key=self._rotated_session_key(route),
            location=self._origin_mirror_link(route, chat_id),
            unlink_command="/unlink",
        )
    except ConversationOwnershipConflict:
        logger.info("telegram link refused: conversation already held")
        await self._reply(
            chat_id,
            "⚠️ Another session is already linked here. Send /unlink first.",
            thread=thread,
        )
        return
    await self._reply(chat_id, reply, thread=thread)


async def _handle_unlink(self: TelegramDispatcher, route: tuple[str, str], chat_id: int) -> None:
    assert self.client is not None
    thread = self._route_thread(route)
    try:
        left_resumed = await self._session_resume.leave_resumed_session(chat_id, thread)
    except ResumeReleaseError:
        await self._reply(chat_id, _RELEASE_FAILURE, thread=thread)
        return
    if left_resumed is not None:
        await self._reply(
            chat_id,
            "✅ Left the resumed session. Back to your Telegram conversation.",
            thread=thread,
        )
        return
    # Rotated, for the same reason as /link: the opt-out is durable and is
    # re-read per turn, so it has to land on the key the next turn will use.
    key = self._rotated_session_key(route)
    # Persist the refusal BEFORE releasing: mirroring is re-asserted on every
    # inbound turn, so a release alone would be undone by the user's next
    # message. Batched with the release so the pair is one whole-map write
    # instead of four. No dashboard nudge here: a swept slot's link chip is
    # refreshed by the periodic channel_slot_reconciler push. Off the loop, as
    # for /link: on the loop the whole-map write skips its rename retry, so a
    # short Windows file hold would lose the opt-out on disk.
    location = self._origin_mirror_link(route, chat_id)

    def _unbind() -> str:
        with self.sessions.batched_save():
            self.sessions.set_mirror_opt_out(key, True)
            reply, _swept = release_conversation_location(
                self.sessions,
                key=key,
                location=location,
                channel="telegram",
            )
        return reply

    reply = await asyncio.to_thread(_unbind)
    await self._reply(chat_id, reply, thread=self._route_thread(route))


async def _handle_compact(
    self: TelegramDispatcher,
    route: tuple[str, str],
    chat_id: int,
    *,
    session_key: str | None = None,
    focus: str = "",
    target: CommandTarget | None = None,
) -> None:
    """In-place ACP ``/compact`` on the user's session (mirrors Slack).

    *focus* is the cleaned text a person typed after ``/compact``; empty (a bare
    ``/compact``) calls ``provider.compact()`` with no argument, as before.
    *target* is the conversation the owner gate authorized; the compaction runs
    only on its key.

    Holds the per-session semaphore for the WHOLE compaction. Each Telegram
    update is dispatched as its own task, so a bare ``locked()`` check
    followed by ``stream_command`` would race: a normal turn could take the
    semaphore in the window between the check and the stream, and the two
    would then interleave JSON-RPC on one stdio channel and corrupt session
    state. ``try_acquire()`` takes the semaphore atomically (or refuses if a
    turn is already in flight); the ``finally`` always releases it.
    """
    assert self.client is not None
    target_key = session_key or self._session_key(route)
    thread = self._route_thread(route)
    # The owner gate authorized *target*; a key that moved since is not the
    # conversation it let this sender compact.
    if target is not None and target.key != target_key:
        await self._reply(chat_id, TARGET_CHANGED, thread=thread)
        return
    # Atomically take the turn semaphore, or refuse. Distinguish "busy" (a
    # turn is streaming) from "no session yet" for the user-facing note.
    if not await self.sessions.try_acquire(target_key):
        if self.sessions.is_retiring(target_key):
            await self._reply(chat_id, COMPACT_ACCOUNT_CHANGED_TEXT, thread=thread)
        elif self.sessions.has_session(target_key):
            await self._reply(
                chat_id,
                "⏳ Still working on your last message — try /compact once it finishes.",
                thread=thread,
            )
        else:
            await self._reply(chat_id, "No active session to compact.", thread=thread)
        return
    self._compacting.add(target_key)
    try:
        provider = self.sessions.get_provider(target_key)
        if provider is None:
            await self._reply(chat_id, "No active session to compact.", thread=thread)
            return

        # Capability gate (mirrors the dashboard's compact gate): a
        # backend that cannot serve a manual /compact treats the prompt as
        # ordinary text and never answers, so dispatching would strand the
        # 120s wait below. Informational, never an error.
        unsupported = compact_unsupported_backend(provider)
        if unsupported:
            await self._reply(chat_id, compact_unsupported_reply(unsupported), thread=thread)
            return

        status_id = await self._reply(chat_id, "🔄 Compacting context…", thread=thread)
        result_text: str | None = None
        try:

            # Compaction runs over the prompt transport:
            # provider.compact() drives /compact via session/prompt (the
            # commands/execute path does NOT run compaction — it returns
            # with no status). Bound compact()'s prompt
            # turn here, then let wait_for_compaction() own its OWN deadline
            # for a status emitted async after end_turn — it must NOT be
            # nested inside another timeout, or the graceful "timed out"
            # branch is unreachable and a slow-but-healthy session gets
            # destroyed by the outer TimeoutError.
            await start_compaction(provider, focus)
            cr = await provider.wait_for_compaction(
                timeout=self.sessions.compact_wait_budget_secs()
            )
            if cr["type"] == "completed":
                # ``summary`` is model-facing compacted context, not a
                # user-facing receipt. Never publish its orchestration text.
                result_text = "✅ Context compacted."
            elif cr["type"] == "failed":
                err = cr.get("summary", "")
                result_text = f"❌ Compaction failed: {err}" if err else "❌ Compaction failed."
            else:
                result_text = "⚠️ Compaction timed out."
        except Exception:
            logger.warning("Telegram /compact failed for %s", target_key, exc_info=True)
            result_text = "❌ Compaction failed unexpectedly."
            # Drop the wedged native conversation, NOT the session's channel
            # identity: the map entry carries the mirror binding, so a full
            # ``destroy`` would silently unlink a mirrored conversation.
            # Housekeeping never unlinks (see ``SessionMap.prune`` and
            # ``SessionManager._recycle_held``).
            # Not on a backend that keeps its session: ``start_compaction`` ended
            # the turn, so nothing is wedged and the conversation stays.
            if not keeps_session_on_unhelpful_compaction(provider):
                try:
                    await self.sessions.discard_conversation(target_key)
                except Exception:
                    logger.debug("Telegram: discard after compact failure failed", exc_info=True)

        final = result_text or "✅ Context compacted."
        # The status line is only a placeholder: when it cannot be edited (deleted
        # during the wait, or the edit failed) the result goes out as a new message.
        if not (status_id and await self.client.edit_message(chat_id, status_id, final)):
            await self._reply(chat_id, final, thread=thread)
    finally:
        # Always release the semaphore we took. No-op if the except path
        # already tore the session down (release() looks up by key).
        self._compacting.discard(target_key)
        self.sessions.release(target_key)
