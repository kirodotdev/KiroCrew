"""What a bot's ``events_poll`` returns: store rows as SEP-3415 event occurrences.

Each occurrence is ``{eventId, name, timestamp, data}`` plus ``cursor`` (the row's
``seq``, which the Slack server's tool shape and Kiro Crew's events shim carry
per event). ``data`` is flat strings: who, where, which message, and its text,
whole; the host scrubs it and gives the Bot the start, and the bot reads the
whole message with ``read_history``.

A message's ``sender_kind`` is ``bot`` or ``person`` for a member, ``app`` for an
installed app's own post, and ``external`` for a message an app relays from outside
this crew, which also carries ``user_name`` (who sent it there) and ``origin``.

Names:

* ``message.posted``: a message by someone else in a channel the bot was in;
  in a channel where the bot listens for mentions only (``set_listen_mode``),
  only a message that names ``@bot``;
* ``reaction.added``: a reaction by someone else there;
* ``member.changed``: someone joined or left a channel the bot was in, or the
  bot itself was added or removed.

Membership is read at the row's own ``seq``: a bot sees what happened while it
was a member, nothing from before it joined or after it left.

The events shim today asks for ``message.received`` and accepts only that name.
A poll with ``name="message.received"`` gets every
kind under that one name, with ``data.kind`` (``message``, ``reaction``,
``member``) telling them apart, so the shim works unchanged. A poll with a typed
name, or ``*``, gets the typed names.
"""

from __future__ import annotations

import re
import time
from typing import Any

import anyio

from kirocrew_channel_bot_messaging.store import Row, Store

CHANNEL_TYPE = "bot-messaging"
LEGACY_NAME = "message.received"
MESSAGE_POSTED = "message.posted"
REACTION_ADDED = "reaction.added"
MEMBER_CHANGED = "member.changed"
TYPED_NAMES = frozenset({MESSAGE_POSTED, REACTION_ADDED, MEMBER_CHANGED})
#: The sender kinds an installed app's post carries (``ui_tools.post_as_app``).
APP_KINDS = frozenset({"app", "external"})
ALL = "*"

#: The longest a poll may wait, whatever the caller asks.
MAX_TIMEOUT_MS = 60_000
#: Events returned by one poll; the cursor then stops at the last one returned.
PAGE = 50
#: Rows read from the store per step while looking for visible events.
SCAN = 500
#: How often a waiting poll re-reads the store, for rows another process wrote.
TICK_S = 0.25


#: The Stop presses the host's shim asks for while a message is held. Bot
#: messaging has no Stop button, so the poll answers none rather than an error
#: that would end the shim's connection.
STOP_NAME = "message.stop"


def names_for(name: str) -> tuple[frozenset[str], bool] | None:
    """(typed names wanted, legacy?) for a poll's *name*, or None when unknown."""
    if name == STOP_NAME:
        return frozenset(), False
    if name == LEGACY_NAME:
        return TYPED_NAMES, True
    if name == ALL:
        return TYPED_NAMES, False
    if name in TYPED_NAMES:
        return frozenset({name}), False
    return None


def mentions(text: str, bot: str) -> bool:
    """Whether *text* names ``@bot`` as a whole word.

    The word edge is ASCII, as the page's own mention picker sees it: ``確認して@momo``
    names momo (the CJK text before it is no part of the id), ``a@momo`` does not.
    """
    pattern = rf"(?<![A-Za-z0-9_@])@{re.escape(bot)}(?![A-Za-z0-9_-])"
    # ASCII: under Unicode case folding `İ` matches [A-Za-z], and the page's edge is ASCII.
    return re.search(pattern, text, re.IGNORECASE | re.ASCII) is not None


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


class Feed:
    def __init__(self, store: Store, account: str):
        self.store, self.account = store, account
        self.changed = anyio.Event()
        #: ``{channel: home_of}``: a channel's ``channel.created`` row never changes.
        # shortcut: one entry per channel seen, never evicted; bound it if a server
        # ever holds very many channels.
        self._homes: dict[str, str] = {}

    def _home_of(self, channel: str) -> str:
        if channel not in self._homes:
            self._homes[channel] = self.store.home_of(channel)
        return self._homes[channel]

    def wake(self) -> None:
        """A row was written in this process: wake the waiting polls now."""
        self.changed.set()
        self.changed = anyio.Event()

    def occurrence(self, row: Row, bot: str, legacy: bool) -> dict[str, Any] | None:
        """The event *bot* sees for *row*, or None."""
        d = row.data
        data: dict[str, str] = {
            "schema": "1",
            "channel_type": CHANNEL_TYPE,
            "account": self.account,
            "conversation_id": row.channel,
            "thread_id": "",
            "user_id": row.by,
            "raw_ts": _iso(row.ts),
        }
        if row.type == "message.posted":
            if row.by == bot or not self.store.member_kind(row.channel, bot, row.seq):
                return None
            name = MESSAGE_POSTED
            text = str(d.get("text") or "")
            mentioned = mentions(text, bot)
            if not mentioned and self.store.listen_mode(row.channel, bot, row.seq) == "mentions":
                return None
            data.update(
                kind="message",
                message_id=str(row.seq),
                thread_id=str(d.get("thread") or ""),
                # An app is no member: its post names its own kind (app, or external
                # for a message it relays), never person, so no Bot reads it as one.
                sender_kind=(d.get("sender_kind") if d.get("sender_kind") in APP_KINDS else "")
                or self.store.member_kind(row.channel, row.by, row.seq)
                or "",
                # Whole (a message is at most common.MAX_TEXT): only the host polls
                # events, and it scrubs the whole text before it cuts the preview a
                # Bot reads, so no cut ever splits a credential from its label.
                text=text,
                is_mention="true" if mentioned else "false",
            )
            if d.get("origin"):
                # Relayed from outside: who sent it there, and where it came from.
                data.update(user_name=str(d.get("sender_name") or ""), origin=str(d["origin"]))
        elif row.type == "reaction.added":
            if row.by == bot or not self.store.member_kind(row.channel, bot, row.seq):
                return None
            if self.store.listen_mode(row.channel, bot, row.seq) == "mentions":
                # Mentions only: a reaction is heard only on the Bot's own message.
                reacted = self.store.message(row.channel, int(d["message_id"]))
                if reacted is None or reacted["user"] != bot:
                    return None
            name = REACTION_ADDED
            emoji = str(d["emoji"])
            data.update(
                kind="reaction",
                message_id=str(d["message_id"]),
                emoji=emoji,
                text=f"(reaction) :{emoji}:",
            )
        elif row.type in ("member.added", "member.removed"):
            member = str(d["member"])
            if member != bot and not self.store.member_kind(row.channel, bot, row.seq):
                return None
            name = MEMBER_CHANGED
            change = "added" if row.type == "member.added" else "removed"
            data.update(
                kind="member",
                member=member,
                member_kind=str(d.get("kind") or ""),
                change=change,
                message_id="",
                text=f"(member) {member} {change}",
            )
        else:
            return None
        if legacy:
            name = LEGACY_NAME
        # The Bot whose home channel this is: it reaches that Bot's own chat. Read
        # only for an event the bot sees, once per channel (it never changes).
        data["home_of"] = self._home_of(row.channel)
        return {
            "eventId": f"{CHANNEL_TYPE}:{self.account}:{row.seq}",
            "name": name,
            "timestamp": data["raw_ts"],
            "data": data,
            "cursor": str(row.seq),
        }

    def visible(
        self, bot: str, after: int, names: frozenset[str], legacy: bool
    ) -> tuple[list[dict[str, Any]], int]:
        """Up to PAGE events after *after*, and the seq of the last row looked at."""
        out: list[dict[str, Any]] = []
        last = after
        while len(out) < PAGE:
            rows = self.store.events_after(last, SCAN)
            for row in rows:
                ev = self.occurrence(row, bot, legacy)
                if ev is not None and (legacy or ev["name"] in names):
                    out.append(ev)
                last = row.seq
                if len(out) == PAGE:
                    break  # the cursor must stop at the last event returned
            if len(rows) < SCAN:
                break
        return out, last

    async def poll(self, bot: str, name: str, cursor: int, timeout_s: float) -> dict[str, Any]:
        wanted = names_for(name)
        if wanted is None:
            raise ValueError(f"no event {name!r}")
        names, legacy = wanted
        # A poll with a cursor acks every event up to it. The stored cursor is
        # a floor, so a caller that lost its own cursor does not replay history.
        self.store.ack(bot, cursor)
        after = max(cursor, self.store.cursor(bot))
        end = time.monotonic() + timeout_s
        while True:
            evs, last = self.visible(bot, after, names, legacy)
            left = end - time.monotonic()
            if evs or left <= 0:
                break
            after = last
            # Rows from this process wake us at once; another process's rows
            # are found on the next tick.
            with anyio.move_on_after(min(left, TICK_S)):
                await self.changed.wait()
        more = len(evs) == PAGE and bool(self.visible(bot, last, names, legacy)[0])
        return {"events": evs, "cursor": str(last), "hasMore": more, "nextPollMs": 0}
