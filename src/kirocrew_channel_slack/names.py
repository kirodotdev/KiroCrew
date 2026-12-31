"""Names for the ids a message carries: ``users.info`` and ``conversations.info``.

A name is for the model's memory and for addressing a person; the id stays the
source of truth, and no check (owner, approver, sender list) reads a name. A name
is text its owner can change at any time, so the line the model reads gets it only
through :func:`kiro_crew.channel_host.deliver.display_name`.

A person's message that carries its author's ``user_profile`` (a bot's, its
``bot_profile``) is named from it in ``socket_feed.message_update`` with no lookup,
and that name is learned for the id (:meth:`Names.learn`), so the same person's
reactions, clicks and profile-less posts are named without ``users:read`` too.
Both lookups are cached with a TTL; the bot check reuses a successful ``users.info``
answer and asks Slack again past a cached failure (that backoff is for names only).
A learned name never answers the bot check. A lookup never holds delivery up: it
runs on its own thread. A live Socket Mode event takes only the names already cached
(its ack must not wait), and a backfilled message waits at most
:data:`LOOKUP_WAIT_S`; either then goes out with the id alone when a name is
missing, and the cache fills for the next one. Any error, a missing scope included, answers no name.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

from slack_sdk.errors import SlackApiError

#: How long a looked-up answer is kept: a renamed person or channel shows within it.
NAME_TTL_S = 3600.0
#: How long a failed lookup is kept before it is asked again. A user lookup Slack
#: refuses for a missing scope is kept :data:`NAME_TTL_S`: the app has no
#: ``users:read`` until its owner adds it, so asking per minute only fills the log.
ERROR_TTL_S = 60.0
#: The longest a message waits for its names. Socket Mode wants its ack within 3 s.
LOOKUP_WAIT_S = 1.5
#: Answers kept per kind; the least recently used go first past it.
CACHE_MAX = 5_000


def user_label(info: dict[str, Any]) -> str:
    """The name a person goes by in Slack: real name, else display name, else handle."""
    profile = info.get("profile") or {}
    for value in (
        info.get("real_name"),
        # A message's own ``user_profile`` holds ``display_name`` at its top level.
        info.get("display_name"),
        profile.get("real_name"),
        profile.get("display_name"),
        info.get("name"),
    ):
        if isinstance(value, str) and value.strip():
            return value
    return ""


class _Cache:
    """id -> (expires, answer) with a TTL, bounded, safe across threads."""

    def __init__(self, clock: Callable[[], float]):
        self.clock = clock
        self.lock = threading.Lock()
        self.rows: OrderedDict[str, tuple[float, Any]] = OrderedDict()
        self.flight: dict[str, threading.Event] = {}

    def get(self, key: str) -> tuple[bool, Any]:
        with self.lock:
            row = self.rows.get(key)
            if row is None or row[0] <= self.clock():
                return False, None
            self.rows.move_to_end(key)
            return True, row[1]

    def put(self, key: str, answer: Any, ttl: float) -> None:
        with self.lock:
            self.rows[key] = (self.clock() + ttl, answer)
            self.rows.move_to_end(key)
            while len(self.rows) > CACHE_MAX:
                self.rows.popitem(last=False)


class Names:
    def __init__(
        self,
        web: Callable[[], Any],
        log: Callable[..., None] = lambda event, /, **kw: None,
        clock: Callable[[], float] = time.monotonic,
        wait_s: float = LOOKUP_WAIT_S,
    ):
        #: Returns the Web API client (read each call, so a test may swap it).
        self.web = web
        self.log = log
        self.wait_s = wait_s
        self._users = _Cache(clock)
        self._convs = _Cache(clock)
        #: user id -> the name a message of theirs carried (already through
        #: ``display_name``), for their later events that carry none.
        self._learned = _Cache(clock)

    def learn(self, user: str, name: str) -> None:
        """Remember *name* (from a message's own profile) for *user*'s later events."""
        if user and name:
            self._learned.put(user, name, NAME_TTL_S)

    def user_info(self, user: str) -> dict[str, Any] | None:
        """``users.info``'s user object, or None when the lookup failed.

        A cached success is reused; a cached failure is not, so a person whose
        earlier lookup failed is asked about again rather than taken for a bot.
        """
        hit, info = self._users.get(user)
        if hit and info is not None:
            return info  # type: ignore[no-any-return]
        try:
            info = dict(self.web().users_info(user=user).get("user") or {})
        except Exception as exc:  # noqa: BLE001 - any failure answers no name
            error = _error(exc)
            self.log("user_lookup_failed", error=error)
            self._users.put(user, None, NAME_TTL_S if error == "missing_scope" else ERROR_TTL_S)
            return None
        self._users.put(user, info, NAME_TTL_S)
        return info

    def _conversation_name(self, conv: str) -> str:
        """A channel's name, or the person's for a DM; "" when it cannot be read."""
        hit, name = self._convs.get(conv)
        if hit:
            return str(name)
        try:
            ch = dict(self.web().conversations_info(channel=conv).get("channel") or {})
        except Exception as exc:  # noqa: BLE001 - any failure answers no name
            # A private channel or group DM the token has no read scope for lands
            # here: it keeps its id alone.
            self.log("conversation_lookup_failed", error=_error(exc))
            self._convs.put(conv, "", ERROR_TTL_S)
            return ""
        if ch.get("is_im"):
            # The person's name as a sender would get it: cached or learned first,
            # and a failed lookup's backoff holds here too.
            person = str(ch.get("user") or "")
            name = self._known_user(person) or (self._user_name(person) if person else "")
        else:
            name = str(ch.get("name") or "")
        self._convs.put(conv, name, NAME_TTL_S if name else ERROR_TTL_S)
        return name

    def _user_name(self, user: str) -> str:
        hit, info = self._users.get(user)
        if hit:
            # A cached failure waits out its backoff: no name until it ends.
            return user_label(info) if info else ""
        info = self.user_info(user)
        return user_label(info) if info else ""

    def _bounded(self, cache: _Cache, key: str, look: Callable[[str], str], until: float) -> str:
        """*look(key)* if it answers before *until* (monotonic), else ""."""
        hit, answer = cache.get(key)
        if hit:
            return _shown(answer)
        with cache.lock:
            done = cache.flight.get(key)
            if done is None:
                done = cache.flight[key] = threading.Event()
                start = True
            else:
                start = False
        if start:

            def run() -> None:
                try:
                    look(key)
                finally:
                    with cache.lock:
                        cache.flight.pop(key, None)
                    done.set()

            try:
                threading.Thread(target=run, name="slack-name-lookup", daemon=True).start()
            except RuntimeError as exc:  # no thread to be had: the id stands alone
                self.log("name_lookup_not_started", error=type(exc).__name__)
                with cache.lock:
                    cache.flight.pop(key, None)
                done.set()
                return ""
        done.wait(max(0.0, until - time.monotonic()))
        hit, answer = cache.get(key)
        return _shown(answer) if hit else ""

    def names(self, user: str, conv: str, wait_s: float | None = None) -> tuple[str, str]:
        """(the sender's name, the conversation's name), each "" when not known in time.

        *wait_s* (default :data:`LOOKUP_WAIT_S`) bounds the wait; 0 answers from the
        caches alone and starts the missing lookups for the next message.
        """
        until = time.monotonic() + (self.wait_s if wait_s is None else wait_s)
        known = self._known_user(user) if user else ""
        if known:
            user = ""  # named already: no lookup
        # Both lookups start before either is waited on, so they share one wait.
        if user:
            self._start(self._users, user, self._user_name)
        if conv:
            self._start(self._convs, conv, self._conversation_name)
        who = known or (self._bounded(self._users, user, self._user_name, until) if user else "")
        where = self._bounded(self._convs, conv, self._conversation_name, until) if conv else ""
        return who, where

    def _known_user(self, user: str) -> str:
        """*user*'s name with no lookup: ``users.info``'s cached answer, else a learned one."""
        hit, info = self._users.get(user)
        looked = user_label(info) if hit and info else ""
        if looked:
            return looked
        hit, learned = self._learned.get(user)
        return str(learned) if hit else ""

    def _start(self, cache: _Cache, key: str, look: Callable[[str], str]) -> None:
        self._bounded(cache, key, look, until=0.0)


def _shown(answer: Any) -> str:
    """A cached answer as a name: a conversation's is the name, a user's the object."""
    if isinstance(answer, str):
        return answer
    return user_label(answer) if answer else ""


def _error(exc: Exception) -> str:
    if isinstance(exc, SlackApiError):
        return str(exc.response.get("error") or "failed")
    return type(exc).__name__
