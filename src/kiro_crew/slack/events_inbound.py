"""The inbound-event checks the Socket Mode listener and the router share.

``SeenCache`` is the bounded event-id dedup set the gateway hands to both;
``TrustedBotTurnLedger`` and the process-wide ``_trusted_bot_turns`` are the loop guard
for mutually trusted gateways; ``_thread_follow_admits`` (with
``_addressed_to_someone_else``) decides whether thread-follow admits an unmentioned
message; ``_dm_single_session_enabled`` says whether a 1:1 DM runs as one flat session
and ``_dm_stop_flat_key`` which key a Stop there addresses;
and ``_handle_message_deleted`` cancels a deleted message's queued or in-flight turn. The
listener's ``_background_tasks`` set, ``_maybe_prompt_owner`` and
``_wire_slack_code_capability_probe``, which re-reads the install's capabilities on each
socket connect, live here too. The Slack SDK's WebSocket logger is quietened where its
client class lives, :mod:`kiro_crew.slack.socket_mode_proxy`.

Split out of ``kiro_crew.slack.events``, which stays the import path and the patch
target: every name here is reached as ``kiro_crew.slack.events.<name>``, and a patch
through that facade reaches this module (``kiro_crew._facade_mirror``). Nothing here
imports the facade. New inbound-check work goes here.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections import OrderedDict
from typing import TYPE_CHECKING, Any

from kiro_crew.config.loader import ACTIVATION_REVIEW, KiroCrewConfig
from kiro_crew.messaging.link import canonical_key
from kiro_crew.sel import sel
from kiro_crew.session import unlink_queued_temp_paths
from kiro_crew.slack.channel_policy import SlackChannelRefused
from kiro_crew.slack.enterprise import validated_self_user_id
from kiro_crew.slack.handler import is_allowed_user, is_shared_user
from kiro_crew.slack.shared_access import prime_shared_user
from kiro_crew.slack.transport_dispatch import flat_dm_session_key

if TYPE_CHECKING:
    from collections.abc import Callable

    from slack_sdk.web.async_client import AsyncWebClient

    from kiro_crew.slack.gateway import GatewayOrchestrator

logger = logging.getLogger("kiro_crew.slack.events")

# ---------------------------------------------------------------------------
# Dedup cache — bounded LRU to avoid processing duplicate Slack events
# ---------------------------------------------------------------------------

_MAX_SEEN = 5000


# prevent GC of fire-and-forget tasks (Python event loop holds weak refs)
_background_tasks: set[asyncio.Task] = set()  # type: ignore[type-arg]


class SeenCache:
    """Bounded set that remembers the last *maxlen* event IDs."""

    def __init__(self, maxlen: int = _MAX_SEEN):
        self._d: OrderedDict[str, None] = OrderedDict()
        self._maxlen = maxlen

    def check_and_add(self, key: str) -> bool:
        """Return ``True`` if *key* was already seen, else mark it."""
        if key in self._d:
            return True
        self._d[key] = None
        if len(self._d) > self._maxlen:
            self._d.popitem(last=False)
        return False

    def check(self, key: str) -> bool:
        """Return ``True`` if *key* was already marked, WITHOUT marking it.

        Split from ``check_and_add`` for the message-interceptor dedup, which must
        record a key ONLY on a non-PROCESS (challenge/deny) decision — marking a
        PROCESS message would wrongly drop the paired ``app_mention`` event (same
        ``msg_ts``) or a standalone inline message. See ``_route_message``.
        """
        return key in self._d

    def add(self, key: str) -> None:
        """Mark *key* seen (idempotent, bounded)."""
        if key not in self._d:
            self._d[key] = None
            if len(self._d) > self._maxlen:
                self._d.popitem(last=False)


class TrustedBotTurnLedger:
    """Bounded per-thread count of consecutive trusted-bot-initiated turns.

    The loop guard for mutually trusted gateways (slack.trusted_bot_ids):
    without a bound, two gateways that trust each other admit each other's
    replies as fresh turns indefinitely. Each admitted trusted-bot turn
    increments its thread's count; a processed message from an allowed human
    resets it; the admission gate in ``_route_message`` denies a trusted-bot
    message once the count reaches ``slack.trusted_bot_turn_limit``.

    LRU-bounded like ``SeenCache`` (single-event-loop access, no lock). An
    evicted thread restarts at zero — acceptable, because eviction requires
    *maxlen* other threads to have been active since, and the human reset
    remains available at any time.
    """

    def __init__(self, maxlen: int = _MAX_SEEN):
        self._d: OrderedDict[str, int] = OrderedDict()
        self._maxlen = maxlen
        #: Notices reserved or sent for each paused thread; never larger than ``_d``.
        self._told: dict[str, set[str]] = {}

    def count(self, key: str) -> int:
        return self._d.get(key, 0)

    def increment(self, key: str) -> None:
        self._told.pop(key, None)
        self._d[key] = self._d.pop(key, 0) + 1
        if len(self._d) > self._maxlen:
            evicted, _ = self._d.popitem(last=False)
            self._told.pop(evicted, None)

    def reset(self, key: str) -> None:
        self._d.pop(key, None)
        self._told.pop(key, None)

    def first_refusal(self, key: str, what: str) -> Callable[[], None] | None:
        """Reserve notice *what* ("note", "line") for *key*'s current pause.

        Answers None when *key* is not counted or that notice is already reserved,
        so people are told once per hit, never once per dropped post. Otherwise it
        answers a callable that releases the reservation after a failed send, so the
        next refusal tries again. An admitted turn or a reset clears every mark."""
        if key not in self._d:
            return None
        marks = self._told.setdefault(key, set())
        if what in marks:
            return None
        marks.add(what)
        # An in-flight send can fail after reset. Only unmark its own pause.
        return lambda: marks.discard(what)


#: Process-wide ledger: one gateway process serves one socket-mode connection,
#: and _route_message runs on its single event loop.
_trusted_bot_turns = TrustedBotTurnLedger()


async def _post_turn_limit_notice(
    orch: GatewayOrchestrator, channel: str, thread_ts: str, limit: int
) -> None:
    """Post one line in a thread that refused a trusted bot at the limit, once per
    pause; a failed post is tried again on the next refusal, and after one lands later
    refusals post nothing, so a bot that answers the line cannot feed a loop."""
    if not orch.slack:
        return
    unmark = _trusted_bot_turns.first_refusal(f"{channel}:{thread_ts}", "line")
    if unmark is None:
        return
    try:
        text = (
            f"Bot posts are paused here: {limit} bot posts in a row reached the limit. "
            "Reply here and mention me to start the count again."
        )
        await orch.slack.post_message(channel, text, thread_ts)
    except Exception:
        unmark()
        logger.warning("Failed to post the bot turn limit notice", exc_info=True)


# ---------------------------------------------------------------------------
# Tracking-channel join
# ---------------------------------------------------------------------------


def _maybe_prompt_owner(orch: GatewayOrchestrator, event: dict) -> None:
    """Multi-user access disabled — channel-join allowlist prompts are blocked."""
    return


# ---------------------------------------------------------------------------
# Message routing
# ---------------------------------------------------------------------------


def _dm_single_session_enabled(orch: GatewayOrchestrator, channel: str) -> bool:
    """Whether a 1:1 DM in *channel* runs as one flat session.

    Two conditions, because only ``handle_message_transport`` honours the flat
    key. ``slack.dm_single_session`` alone is not enough: on the native path
    (``messaging.use_transport`` off, or a review-mode channel that
    ``_route_message`` deliberately keeps native) the turn runs under
    ``canonical_key(msg_ts)``, so bookkeeping keyed by channel would address a
    session that does not exist -- ``!stop`` pops the live task's entry, then
    finds no session and answers "Nothing running." while the turn keeps going.
    Deriving both conditions HERE keeps every call site in agreement instead of
    each one re-deciding.
    """
    if getattr(getattr(orch._cfg, "slack", None), "dm_single_session", False) is not True:
        return False
    if getattr(getattr(orch._cfg, "messaging", None), "use_transport", False) is not True:
        return False
    return orch._cfg.channel_config(channel).activation != ACTIVATION_REVIEW


def _dm_stop_flat_key(orch: GatewayOrchestrator, channel: str, thread_ts: str | None) -> str | None:
    """The flat DM key a Stop typed or pressed in *thread_ts* of *channel* addresses.

    None when the DM is not single-session, and also when the thread's own session
    holds a turn: a button click's turn runs there, outside the flat session, so
    that Stop addresses the thread as it does with ``slack.dm_single_session`` off.
    """
    flat_key = flat_dm_session_key(
        channel, thread_ts, enabled=_dm_single_session_enabled(orch, channel)
    )
    sessions = orch.sessions
    if flat_key and thread_ts and sessions is not None:
        if sessions.is_busy(canonical_key(thread_ts)):
            return None
    return flat_key


async def _handle_message_deleted(orch: GatewayOrchestrator, event: dict) -> None:
    """Handle message_deleted subtype — cancel queued or in-flight messages."""
    deleted_ts = event.get("deleted_ts")
    _del_thread_ts = event.get("previous_message", {}).get("thread_ts")
    _del_channel = event.get("channel", "")
    _del_user = event.get("previous_message", {}).get("user", "")
    await prime_shared_user(_del_user, orch)
    if deleted_ts and _del_channel and (is_allowed_user(_del_user) or is_shared_user(_del_user)):
        # Same key the turn was queued under, or the cancellation misses it: a
        # deleted top-level message in a single-session DM belongs to the
        # channel's session, not to its own timestamp.
        _del_session_key = flat_dm_session_key(
            _del_channel, _del_thread_ts, enabled=_dm_single_session_enabled(orch, _del_channel)
        ) or (_del_thread_ts or deleted_ts)
        was_queued = False
        if orch.sessions:
            was_queued = orch.sessions.cancel_queued(_del_session_key, deleted_ts)
        if not was_queued:
            _pq = orch._pending_queue.get(_del_session_key, [])
            _filtered = [item for item in _pq if item[0] != deleted_ts]
            if len(_filtered) < len(_pq):
                was_queued = True
                # Dropped entries never reach _dispatch_queued's cleanup, so
                # their temp files must be unlinked here or they leak.
                for item in _pq:
                    if item[0] == deleted_ts:
                        unlink_queued_temp_paths(item[2])
                if _filtered:
                    orch._pending_queue[_del_session_key] = _filtered
                else:
                    orch._pending_queue.pop(_del_session_key, None)
        if was_queued:
            logger.info(
                "message_deleted: ts=%s session=%s queued=%s",
                deleted_ts,
                _del_session_key,
                was_queued,
            )
        sel().log_api_access(
            caller=event.get("previous_message", {}).get("user", "unknown"),
            operation="slack.message_deleted",
            outcome="allowed",
            source="slack",
            resources=f"ts={deleted_ts} session={_del_session_key} queued={was_queued}",
        )


#: A Slack user mention, ``<@U123>`` or ``<@U123|name>``; group 1 is the user id.
_USER_MENTION_RE = re.compile(r"<@([UW][A-Z0-9]+)(?:\|[^>]*)?>")

#: The run of user mentions a message opens with, the addressing position.
_LEADING_MENTIONS_RE = re.compile(r"\s*(?:<@[UW][A-Z0-9]+(?:\|[^>]*)?>\s*)+")


def _addressed_to_someone_else(text: str, self_uid: str) -> bool:
    """True when *text* opens with @-mentions and none of them is this bot.

    Only the leading run of mentions (after leading whitespace) addresses the
    message: ``<@U0OTHER> please verify`` is for U0OTHER, while ``please retry,
    cc <@U0OTHER>`` names someone in passing and is not. A message with no
    leading mention, or whose leading mentions include *self_uid*, is not
    addressed elsewhere. False when *self_uid* is unknown, so callers keep
    answering.
    """
    if not self_uid:
        return False
    leading = _LEADING_MENTIONS_RE.match(text or "")
    if leading is None:
        return False
    return self_uid not in _USER_MENTION_RE.findall(leading.group(0))


def _unaddressed_reply(
    text: str, *, channel: str, thread_ts: str | None, msg_ts: str, is_mention: bool
) -> bool:
    """True for a thread reply that names this bot nowhere: people may be talking to each other.

    The linked route lets a Conductor thread's agent judge such a message and stay
    silent. Never a thread's first message, a message in a DM (all of them are for
    the bot), an ``app_mention`` copy or a message a code channel directs here
    (*is_mention*), or a plain copy that mentions this bot anywhere. False when the
    bot's own id is unknown, so callers keep answering.
    """
    self_uid = validated_self_user_id()
    return bool(
        self_uid
        and thread_ts
        and thread_ts != msg_ts
        and not is_mention
        and not channel.startswith("D")
        and self_uid not in _USER_MENTION_RE.findall(text or "")
    )


def _thread_follow_admits(
    orch: GatewayOrchestrator,
    *,
    thread_follow: bool,
    activation: str,
    thread_ts: str | None,
    text: str,
    sender_id: str,
    channel: str,
) -> bool:
    """Whether thread-follow admits an unmentioned message; logs the SEL denial when not.

    The one admission rule for every activation mode that answers followed-thread
    replies without an @-mention (mention, review, observe). The message must be
    a reply in a thread this bot already holds a session, session link, or
    conversation log for, or that its channel's Bot or Conductor chat has answered
    (:func:`kiro_crew.slack.channel_handler.answered`), or that began with a thread
    opener left unanswered (:mod:`kiro_crew.slack.thread_opener`), with
    ``thread_follow`` on.
    A reply that opens with a mention of someone else is addressed to them and skipped, so answering does
    not talk over the addressee. A reply that opens with (or is) a mention of this
    bot is admitted by that same rule: Slack also delivers it as a plain
    ``message`` event, which reaches here with ``is_mention`` False.
    """
    # Imported here: a module-level name of this owner is served through the events facade.
    from kiro_crew.slack import channel_handler, thread_opener
    from kiro_crew.slack.shared_chat_turn import chat_session_key

    in_active_thread = (
        thread_follow
        and thread_ts
        and orch.sessions
        and (
            orch.sessions.has_session(thread_ts)
            or orch.sessions.get_session_for_thread(thread_ts)
            or (orch.conv_log and orch.conv_log.has_log(thread_ts))
            or channel_handler.answered(channel, thread_ts)
            or thread_opener.opened(channel, thread_ts)
            # A chat-level shared user's own tool-less session in this thread.
            or orch.sessions.has_session(chat_session_key(sender_id, channel, thread_ts))
        )
    )
    if not in_active_thread:
        error = f"activation={activation}, no mention or active thread"
    elif _addressed_to_someone_else(text, validated_self_user_id()):
        error = "thread-follow: addressed to another user"
    else:
        return True
    sel().log_api_access(
        caller=sender_id,
        operation="slack.message",
        outcome="denied",
        source="slack",
        resources=channel,
        error=error,
    )
    return False


async def _post_stop_notice(orch: Any, channel: str, text: str, ts: str | None) -> str:
    """Post a ``!stop`` reply; ``""`` when the channel policy refuses the write.

    A pure ``!stop`` is exempt from the channel list so a withdrawn channel can
    still halt its turn; its replies are not, and a refused one must not abort
    the stop or the audit that follows it.
    """
    try:
        return await orch.slack.post_message(channel, text, ts)
    except SlackChannelRefused:
        logger.info("!stop notice withheld: channel refused by policy")
        return ""


def _without_leading_mention(text: str, is_mention: bool) -> str:
    """*text* past its leading bot ``<@BOTID>`` mention, or *text* itself.

    An app_mention event always starts with ``<@BOTID> ...``, so this slices past
    the first ``>`` and the whitespace after it.
    """
    if is_mention and text.startswith("<@"):
        end = text.find(">")
        if end != -1:
            return text[end + 1 :].lstrip()
    return text


def _wire_slack_code_capability_probe(
    orch: GatewayOrchestrator, web_client: AsyncWebClient
) -> None:
    """Re-read the install's Slack Code capability on every socket (re)connect.

    Slack sends ``{"type": "hello"}`` each time a Socket Mode connection opens,
    so a message listener that answers it covers the first connect and every
    reconnect. The probe runs as its own task: the listener must not hold the
    socket's receive loop for an HTTP round trip.
    """
    from kiro_crew.slack import features, scope_probe

    state = orch.dashboard_state
    features.set_capability_notifier(
        scope_probe.capability_notifier(state.notify if state is not None else None)
    )
    tasks: set[asyncio.Task[None]] = set()

    async def _on_message(_client: Any, message: dict, _raw: Any = None) -> None:
        if not isinstance(message, dict) or message.get("type") != "hello":
            return

        async def _probe() -> None:
            # Live config, read off the loop: the toggles hot-apply, so the
            # workspace-feature probe (and any notification it raises) runs only
            # while Code channels is on.
            try:
                cfg = await asyncio.to_thread(KiroCrewConfig.load)
                wanted = features.code_channels_toggle(cfg)
            except Exception:
                wanted = False
            await scope_probe.refresh_capabilities(web_client, probe_code_channels=wanted)

        task = asyncio.create_task(_probe())
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    listeners = getattr(orch._socket_client, "message_listeners", None)
    if isinstance(listeners, list):
        listeners.append(_on_message)


def _past_own_mention(text: str, is_mention: bool) -> str:
    """*text* of a plain ``message`` copy past a leading mention of this bot alone.

    Slack delivers a message that mentions the bot twice, as ``app_mention`` and
    as a plain ``message``, and the route admits whichever copy arrives first. The
    plain copy still opens with ``<@BOTID>``, so the ``!stop`` and ``!restart``
    intercepts read it through this to see the same command from either copy. An
    ``app_mention`` copy, already past its first mention, is left as it is, and so
    is a plain copy whose leading mentions name anyone else or whose bot id is
    unknown.
    """
    leading = None if is_mention else _LEADING_MENTIONS_RE.match(text)
    # An unknown id (``""``) never equals a matched one, so it strips nothing.
    if leading and _USER_MENTION_RE.findall(leading.group(0)) == [validated_self_user_id()]:
        return text[leading.end() :]
    return text
