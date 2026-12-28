"""What the bot tools and the UI tools share: id checks, and writes with their checks.

Every write goes through :class:`Writer`: its check and its insert run in one
store transaction (:meth:`Store.append`), and a written row wakes the polls.
"""

from __future__ import annotations

import math
import re
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations

from kirocrew_channel_bot_messaging.guard import Keys
from kirocrew_channel_bot_messaging.store import Store, StoreError

MAX_TEXT = 8_000
#: Default per-Bot sliding-window cap matching the bot wake limit (#54414).
MAX_BOT_POSTS_PER_WINDOW = 20
BOT_POST_WINDOW_SECONDS = 3600.0


def checked_text(text: str) -> str:
    """*text*, refused past :data:`MAX_TEXT` rather than cut: a cut send would succeed
    and lose the rest without a word."""
    if len(text) > MAX_TEXT:
        raise ToolError(f"text is {len(text)} characters; the most is {MAX_TEXT}")
    return text


MAX_TITLE = 200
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
    def __init__(
        self,
        store: Store,
        keys: Keys,
        wake: Callable[[], None],
        *,
        max_bot_posts: int = MAX_BOT_POSTS_PER_WINDOW,
        bot_post_window: float = BOT_POST_WINDOW_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.store, self.keys, self.wake = store, keys, wake
        self._max_bot_posts = max_bot_posts
        self._bot_post_window = bot_post_window
        self._clock = clock
        self._rate_lock = threading.Lock()
        self._bot_posts: dict[str, deque[float]] = {}

    def _prune_bot_posts(self, bot: str, now: float) -> deque[float] | None:
        bucket = self._bot_posts.get(bot)
        if bucket is None:
            return None
        cutoff = now - self._bot_post_window
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if not bucket:
            self._bot_posts.pop(bot, None)
            return None
        return bucket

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
        data = {"text": checked_text(text), "thread": ""}
        member_check = self.must_be(conversation, member, kind)

        def check() -> None:
            member_check()
            # A home channel whose Bot left (deleted) takes no post: nobody would hear it.
            home = self.store.home_of(conversation)
            if home and self.store.member_kind(conversation, home) != "bot":
                raise StoreError(f"no Bot in {conversation} to hear it")

        if kind != "bot":
            seq = self.append(conversation, "message.posted", member, data, check)
            return {"message_id": str(seq), "conversation": conversation}

        with self._rate_lock:
            now = self._clock()
            bucket = self._prune_bot_posts(member, now)
            if bucket is not None and len(bucket) >= self._max_bot_posts:
                wait = max(1, math.ceil(bucket[0] + self._bot_post_window - now))
                raise ToolError(
                    f"rate limit reached: {member} may post at most {self._max_bot_posts} "
                    f"messages per hour; wait {wait} seconds before posting again"
                )
            seq = self.append(conversation, "message.posted", member, data, check)
            if bucket is None:
                bucket = deque()
                self._bot_posts[member] = bucket
            bucket.append(now)
        return {"message_id": str(seq), "conversation": conversation}
