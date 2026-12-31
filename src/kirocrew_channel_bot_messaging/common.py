"""What the bot tools and the UI tools share: id checks, and writes with their checks.

Every write goes through :class:`Writer`: its check and its insert run in one
store transaction (:meth:`Store.append`), and a written row wakes the polls.
"""

from __future__ import annotations

import json
import math
import re
import time
from collections.abc import Callable
from typing import Any

from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations

from kirocrew_channel_bot_messaging.guard import Keys
from kirocrew_channel_bot_messaging.store import Store, StoreError

MAX_TEXT = 8_000
#: A Bot posts at most this many messages per :data:`BOT_POST_WINDOW` seconds, so a
#: looping Bot cannot burn credits or grow the store without end. 20 per hour is the
#: chosen default, the same number as the per-Bot bot wake limit. A person is not limited, and
#: a Bot's answer to a person's post is neither held nor counted
#: (:meth:`Writer.answers_person`).
BOT_POST_LIMIT = 20
BOT_POST_WINDOW = 3600.0


def checked_text(text: str) -> str:
    """*text*, refused past :data:`MAX_TEXT` rather than cut: a cut send would succeed
    and lose the rest without a word."""
    if len(text) > MAX_TEXT:
        raise ToolError(f"text is {len(text)} characters; the most is {MAX_TEXT}")
    return text


MAX_TITLE = 200
#: What an app's relayed message may carry about where it came from.
MAX_ORIGIN = 200
MAX_SENDER_NAME = 80
#: Leads the sender id of an installed app's post. Member ids hold no ':', so no
#: Bot or person ever posts under it.
APP_PREFIX = "app:"
#: An installed app's name, as the installer takes it (``apps.manifest_names``).
APP_NAME_MAX = 128
_APP_NAME = re.compile(rf"[a-z0-9][a-z0-9_-]{{0,{APP_NAME_MAX - 1}}}")
HISTORY_MAX = 200
#: Channel, person and bot ids: plain tokens, so they never carry markup.
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}")
_EMOJI = re.compile(r"[a-z0-9_+-]{1,64}")
KINDS = frozenset({"bot", "person"})
#: A Bot's home channel is ``home-<bot>``: an ordinary channel whose one Bot is that
#: Bot, with the people who reach the Bot's chat. Only ``open_home`` makes one; no
#: other channel takes the prefix.
HOME_PREFIX = "home-"
MAX_NAME = 120
LISTEN_MODES = frozenset({"all", "mentions"})
READ_ONLY = ToolAnnotations(read_only_hint=True)

Check = Callable[[], None]


def valid_id(value: str, what: str) -> str:
    if not _ID.fullmatch(value):
        raise ToolError(f"{what} must be 1-80 letters, digits, '.', '_' or '-'")
    return value


def valid_app(value: str) -> str:
    if not _APP_NAME.fullmatch(value):
        raise ToolError(f"app must be 1-{APP_NAME_MAX} lowercase letters, digits, '_' or '-'")
    return value


def home_id(bot: str) -> str:
    """The home channel of Bot *bot*: the prefix and the Bot's whole id, so every valid
    Bot id (up to 80 characters) has one, a few characters past a channel id's own cap."""
    return HOME_PREFIX + valid_id(bot, "bot")


def is_home(conversation: str) -> bool:
    return conversation.startswith(HOME_PREFIX)


def valid_emoji(value: str) -> str:
    name = value.strip().strip(":")
    if not _EMOJI.fullmatch(name):
        raise ToolError("emoji is a name like 'eyes' or 'thumbsup'")
    return name


def message_id(value: str) -> int:
    # isascii: str.isdigit() also takes digits int() refuses, such as "²".
    if not (value.isascii() and value.isdigit()) or len(value) > 18:
        raise ToolError(f"no message {value!r}")
    return int(value)


class Writer:
    def __init__(self, store: Store, keys: Keys, wake: Callable[[], None]):
        self.store, self.keys, self.wake = store, keys, wake

    def answers_person(self, conversation: str, bot: str) -> bool:
        """Whether a person posted in *conversation* after *bot*'s own last post there:
        then *bot*'s next post answers them. One answer per Bot per person post, so two
        Bots woken by one question both answer. Judged by order, not age, so a question
        left for over an hour still gets its answer; the sender's kind is read as it was
        at that message, so a person who left since still counts.
        shortcut: looks back at most :data:`HISTORY_MAX` messages, the most a Bot reads
        in one ``read_history``; a question further back is counted like any post."""
        rows = self.store.db.execute(
            'SELECT seq, "by" FROM events WHERE channel = ? AND type = ? '
            "ORDER BY seq DESC LIMIT ?",
            (conversation, "message.posted", HISTORY_MAX),
        ).fetchall()
        for seq, by in rows:
            if by == bot:
                return False
            if self.store.member_kind(conversation, by, seq) == "person":
                return True
        return False

    def bot_rate_check(self, bot: str) -> None:
        """Refuse *bot*'s post once it has :data:`BOT_POST_LIMIT` counted posts in the
        window. Only a post this check let through carries ``counted`` in its data, so an
        answer to a person, a person's post under the same id elsewhere, and posts
        written before the cap existed are not counted.

        Counted from the stored rows inside the write's transaction, so a server
        restart (adding a Bot restarts it) or a second server copy does not reset it.
        shortcut: walks every event of the last hour newest first by ``seq``, under the
        write lock, and trusts ``ts`` to grow with ``seq`` (a clock stepped back can let
        a few extra posts through in that hour); add an index on ``"by"`` to the store
        if one hour's events get large."""
        start = time.time() - BOT_POST_WINDOW
        oldest, count = start, 0
        rows = self.store.db.execute('SELECT ts, type, "by", data FROM events ORDER BY seq DESC')
        try:
            for ts, type_, by, data in rows:
                if ts <= start or count >= BOT_POST_LIMIT:
                    break
                if type_ != "message.posted" or by != bot:
                    continue
                if json.loads(data).get("counted") is True:
                    count, oldest = count + 1, ts
        finally:
            rows.close()
        if count >= BOT_POST_LIMIT:
            wait = max(1, math.ceil(oldest - start))
            raise StoreError(
                f"{bot} posted {BOT_POST_LIMIT} messages in the last hour, the most; "
                f"try again in {wait} seconds"
            )

    def caller(self, ctx: Context, audience: str) -> str:
        who = self.keys.lookup(ctx.headers)
        if who is None or who[1] != audience:
            raise ToolError("this caller is not allowed to use this tool")
        return who[0]

    def append(
        self, channel: str, type_: str, by: str, data: dict[str, Any], check: Check | None = None
    ) -> int:
        try:
            seq = self.store.append(channel, type_, by, data, check)
        except StoreError as exc:
            raise ToolError(str(exc)) from None
        self.wake()
        return seq

    def must_be(self, conversation: str, member: str, kind: str) -> Check:
        def check() -> None:
            if self.store.member_kind(conversation, member) != kind:
                raise StoreError(f"{member} is not a member of {conversation}")

        return check

    def message_check(
        self, conversation: str, member: str, kind: str, mid: int, own: bool
    ) -> Check:
        def check() -> None:
            self.must_be(conversation, member, kind)()
            msg = self.store.message(conversation, mid)
            if msg is None:
                raise StoreError(f"no message {mid} in {conversation}")
            if own and msg["user"] != member:
                raise StoreError("you can edit only your own messages")

        return check

    def react(
        self, conversation: str, member: str, kind: str, msg: str, emoji: str, add: bool
    ) -> dict[str, Any]:
        mid = message_id(msg)
        name = valid_emoji(emoji)
        check = self.message_check(conversation, member, kind, mid, False)
        try:
            written = self.store.react(conversation, member, mid, name, add, check)
        except StoreError as exc:
            raise ToolError(str(exc)) from None
        if written:
            self.wake()
        return {"ok": True}

    def post(self, conversation: str, member: str, kind: str, text: str) -> dict[str, Any]:
        if not text.strip():
            raise ToolError("text is empty")
        data: dict[str, Any] = {"text": checked_text(text), "thread": ""}
        member_check = self.must_be(conversation, member, kind)

        def check() -> None:
            member_check()
            # A home channel whose Bot left (deleted) takes no post: nobody would hear it.
            home = self.store.home_of(conversation)
            if home and self.store.member_kind(conversation, home) != "bot":
                raise StoreError(f"no Bot in {conversation} to hear it")
            if kind != "bot":
                return
            if not self.answers_person(conversation, member):
                self.bot_rate_check(member)
                data["counted"] = True  # written after this check, in the same transaction

        seq = self.append(conversation, "message.posted", member, data, check)
        return {"message_id": str(seq), "conversation": conversation}
