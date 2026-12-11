"""Replies posted in a Slack thread since the agent's last turn in it.

A turn that arrives in a thread reaches the agent with its own conversation
only. Replies other people posted in the thread in between -- or, for a session
born inside the thread, every reply before this one -- are otherwise invisible
unless the agent goes and reads them through the Slack MCP.
:func:`replies_since_last_turn` reads them with one ``conversations.replies``
call and hands them to ``ContextBuilder.build_message`` as
``thread_replies_text``, which wraps them in a fenced
``[SLACK THREAD REPLIES — UNTRUSTED DATA]`` block beside the thread parent's.

"Since the last turn" is the newest of two watermarks: the message this process
last ran a turn for in the thread (:func:`note_turn`, called only once a turn
whose replies read succeeded has landed), and, when that is not known (a
restart), the newest reply this app posted there. A session with no
turn in the thread at all sees every earlier reply. A message a person steered
into a turn that landed (:func:`note_steer`) is left out too: the agent read it
in that turn. The set is bounded either
way: of the replies one ``conversations.replies`` page returns, the newest
:data:`MAX_REPLIES`, at most :data:`TEXT_CAP` characters each, at most
:data:`BYTE_CAP` bytes together.

Anyone who can post in the thread wrote these -- the text and the author name
alike -- so each formatted reply is redacted, one whose text or author name
matches a prompt-injection pattern is withheld whole (and audited), and
the fenced block frames the rest as data, never as instructions. This only adds
context: which messages the bot answers is decided before any of this runs.
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from kiro_crew.security import audit_injection_dropped, contains_injection, redact
from kiro_crew.slack.enterprise import validated_self_bot_id
from kiro_crew.slack.events_block_text import _SLACK_BLOCK_FALLBACKS, _extract_blocks_text

if TYPE_CHECKING:
    from kiro_crew.slack.client import SlackClientOps

logger = logging.getLogger(__name__)

#: Newest replies kept.
MAX_REPLIES = 20
#: Longest text kept from one reply.
TEXT_CAP = 1500
#: Longest author name kept for one reply.
AUTHOR_CAP = 80
#: Most UTF-8 bytes the formatted replies may take together.
BYTE_CAP = 8000
#: One ``conversations.replies`` page.
_FETCH_LIMIT = 200
#: Threads remembered for the last-turn watermark.
_WATERMARK_SLOTS = 4096

_WITHHELD = "[withheld: this reply matched a prompt-injection pattern]"

#: What Slack appends to its plain ``text`` copy of a message whose content
#: lives in blocks (a streamed reply with a table, for one). Not content.
_BLOCKS_TEXT_TAIL = ", with interactive elements"

#: ``(session_key, thread_ts)`` -> ts of the message the last turn answered.
_last_turn: OrderedDict[tuple[str, str], str] = OrderedDict()
#: ``(session_key, thread_ts)`` -> ts of messages steered into the running turn.
_steered: dict[tuple[str, str], set[str]] = {}
#: ``(session_key, thread_ts)`` -> ts of steered messages the last landed turn
#: read after its watermark; the next turn leaves them out.
_read_steers: OrderedDict[tuple[str, str], frozenset[str]] = OrderedDict()


@dataclass(frozen=True)
class ThreadReplies:
    """What one replies read produced for a turn."""

    #: The formatted unseen replies, or None when there are none to show.
    text: str | None
    #: Whether Slack answered the read. Only then may the watermark move.
    read_ok: bool


_NOT_READ = ThreadReplies(text=None, read_ok=False)


def note_turn(session_key: str, thread_ts: str, msg_ts: str) -> None:
    """Remember that a turn for *msg_ts* in *thread_ts* landed after a good read."""
    key = (session_key, thread_ts)
    _last_turn[key] = msg_ts
    _last_turn.move_to_end(key)
    _keep_read_steers(key, _read_steers.get(key, ()))
    while len(_last_turn) > _WATERMARK_SLOTS:
        _last_turn.popitem(last=False)


def note_steer(session_key: str, thread_ts: str, msg_ts: str) -> None:
    """Remember that *msg_ts* is being steered into the turn running in *thread_ts*.

    The agent reads it there, so once that turn lands (:func:`settle_steers`) the
    next turn's replies leave it out. A turn that does not land leaves it shown.
    """
    key = (session_key, thread_ts)
    steers = _steered.setdefault(key, set())
    steers.add(msg_ts)
    # shortcut: past one read's page of steers in a thread whose turns never land,
    # the oldest is shown again; a per-thread queue would keep every one.
    if len(steers) > _FETCH_LIMIT:
        steers.discard(min(steers, key=_ts))
    while len(_steered) > _WATERMARK_SLOTS:
        _steered.pop(next(iter(_steered)))


def drop_steer(session_key: str, thread_ts: str, msg_ts: str) -> None:
    """Forget *msg_ts* from :func:`note_steer`: the steer did not go through.

    Its turn may have settled already, so it leaves the read steers too.
    """
    key = (session_key, thread_ts)
    steers = _steered.get(key)
    if steers is not None:
        steers.discard(msg_ts)
        if not steers:
            del _steered[key]
    read = _read_steers.get(key)
    if read is not None and msg_ts in read:
        _keep_read_steers(key, read - {msg_ts})


def settle_steers(session_key: str, thread_ts: str, *, landed: bool) -> None:
    """Settle the steers into the turn that just ended in *thread_ts*.

    A turn that landed read them, whether or not its replies read succeeded, so the
    next turn leaves them out. A turn that did not land never answered them: they
    stay shown, and no later turn marks them read for it.
    """
    key = (session_key, thread_ts)
    steers = _steered.pop(key, ())
    if landed and steers:
        _keep_read_steers(key, [*_read_steers.get(key, ()), *steers])
        # Steers at or below the watermark leave nothing to keep.
        if key in _read_steers:
            _read_steers.move_to_end(key)
        while len(_read_steers) > _WATERMARK_SLOTS:
            _read_steers.popitem(last=False)


def _keep_read_steers(key: tuple[str, str], steers) -> None:
    """Keep the newest page of *steers* above the thread's watermark as read."""
    floor = _ts(_last_turn.get(key))
    kept = sorted((ts for ts in steers if _ts(ts) > floor), key=_ts)[-_FETCH_LIMIT:]
    if kept:
        _read_steers[key] = frozenset(kept)
    else:
        _read_steers.pop(key, None)


def has_noted_turn(session_key: str, thread_ts: str) -> bool:
    """Whether this process already ran a turn for *session_key* in *thread_ts*."""
    return (session_key, thread_ts) in _last_turn


def _ts(value: object) -> float:
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return 0.0


def _is_own(msg: dict, own_bot_id: str) -> bool:
    return bool(own_bot_id) and msg.get("bot_id") == own_bot_id


def _author(msg: dict, own_bot_id: str) -> str:
    """Who posted *msg*, at most :data:`AUTHOR_CAP` characters."""
    return _author_name(msg, own_bot_id)[:AUTHOR_CAP]


def _author_name(msg: dict, own_bot_id: str) -> str:
    if _is_own(msg, own_bot_id):
        return "you (this app)"
    if msg.get("bot_id"):
        profile = msg.get("bot_profile") or {}
        return str(profile.get("name") or msg.get("username") or "a Slack app")
    profile = msg.get("user_profile") or {}
    name = str(profile.get("real_name") or profile.get("display_name") or "")
    user = str(msg.get("user") or "")
    if name and user:
        return f"{name} ({user})"
    return name or user or "someone"


def _body(msg: dict) -> str:
    """*msg*'s text: Slack's ``text`` copy, or its blocks rendered when that copy is incomplete.

    Slack marks a ``text`` copy that leaves block content out: it is empty or a
    generic placeholder, or it ends with :data:`_BLOCKS_TEXT_TAIL` (a streamed
    reply with a table, for one). Only such a copy is replaced by the blocks,
    rendered in order by the one Block Kit renderer, with the copy minus its tail
    as the fallback. Any other copy is the reply as its poster wrote it, blocks or
    not, and the renderer (which knows no ``header`` block and skips section
    fields) must not shorten it.
    """
    text = str(msg.get("text") or "").rstrip()
    blocks = msg.get("blocks")
    incomplete = not text or text in _SLACK_BLOCK_FALLBACKS or text.endswith(_BLOCKS_TEXT_TAIL)
    if not blocks or not incomplete:
        return text
    return _extract_blocks_text(blocks) or text.removesuffix(_BLOCKS_TEXT_TAIL)


def _line(msg: dict, own_bot_id: str, *, session_key: str, channel: str, thread_ts: str) -> str:
    when = datetime.fromtimestamp(_ts(msg.get("ts")), tz=timezone.utc).strftime(
        "%Y-%m-%d %H:%M UTC"
    )
    text = redact(_body(msg)).strip() or "[no text]"
    if len(text) > TEXT_CAP:
        text = text[:TEXT_CAP] + "…[truncated]"
    line = f"[{when}] {redact(_author(msg, own_bot_id))}: {text}"
    # Screened as one string: the author name is as attacker-settable as the text.
    if contains_injection(line):
        audit_injection_dropped(
            surface="slack_thread_replies",
            session_key=session_key,
            channel_id=channel,
            thread_ts=thread_ts,
            sample=line,
        )
        return f"[{when}] {_WITHHELD}"
    return line


def _omitted_header(omitted: int) -> str:
    return (
        f"[{omitted} earlier repl{'y' if omitted == 1 else 'ies'} not shown — "
        "use the Slack MCP server's thread-reading tool (e.g. get_thread) to read them]"
    )


async def replies_since_last_turn(
    slack: "SlackClientOps",
    channel: str,
    thread_ts: str | None,
    msg_ts: str,
    *,
    session_key: str,
    first_turn: bool,
) -> ThreadReplies:
    """Thread replies this turn has not seen, formatted oldest first.

    *first_turn* means the session has no turn in this thread yet: every earlier
    reply counts, the app's own included. Otherwise only replies after the last
    turn count, and the app's own are left out (they are already in the
    agent's conversation). The thread's first message and the message this turn
    answers are never included. Best-effort: a failed read yields no text and
    ``read_ok=False``, so the caller keeps the old watermark and the next turn
    asks for the same range again.
    """
    if not thread_ts or thread_ts == msg_ts:
        return _NOT_READ
    since = None if first_turn else _last_turn.get((session_key, thread_ts))
    try:
        msgs = await slack.fetch_thread_replies(
            channel,
            thread_ts,
            limit=_FETCH_LIMIT,
            warn_on_pagination=False,
            oldest=since,
            latest=msg_ts,
        )
    except Exception:
        logger.debug("thread replies: fetch failed %s/%s", channel, thread_ts, exc_info=True)
        return _NOT_READ
    # A successful conversations.replies read always carries the thread's first
    # message, so an empty answer is the client's swallowed failure, not a thread.
    if not msgs:
        return _NOT_READ
    own = validated_self_bot_id()
    floor = max(_ts(thread_ts), _ts(since))
    ceiling = _ts(msg_ts)
    replies = [m for m in msgs or [] if isinstance(m, dict) and floor < _ts(m.get("ts")) < ceiling]
    replies.sort(key=lambda m: _ts(m.get("ts")))
    if not first_turn:
        if since is None:
            own_ts = [_ts(m.get("ts")) for m in replies if _is_own(m, own)]
            if own_ts:
                newest_own = max(own_ts)
                replies = [m for m in replies if _ts(m.get("ts")) > newest_own]
        replies = [m for m in replies if not _is_own(m, own)]
    # A landed turn read these, also one whose read failed before any watermark.
    read = _read_steers.get((session_key, thread_ts), frozenset())
    replies = [m for m in replies if str(m.get("ts")) not in read]
    if not replies:
        return ThreadReplies(text=None, read_ok=True)

    omitted = max(0, len(replies) - MAX_REPLIES)
    kept: list[str] = []
    # Room for the omission header, so header plus replies stay within the cap.
    used = len(_omitted_header(len(replies)).encode("utf-8")) + 1
    for msg in reversed(replies[-MAX_REPLIES:]):
        line = _line(msg, own, session_key=session_key, channel=channel, thread_ts=thread_ts)
        size = len(line.encode("utf-8")) + 1
        if used + size > BYTE_CAP:
            break
        kept.append(line)
        used += size
    omitted += min(len(replies), MAX_REPLIES) - len(kept)
    kept.reverse()
    if omitted:
        kept.insert(0, _omitted_header(omitted))
    return ThreadReplies(text="\n".join(kept), read_ok=True)
