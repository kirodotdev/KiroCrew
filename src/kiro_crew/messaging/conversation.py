"""Layer 3 -- shared per-conversation state for DM channels.

Every DM channel (Telegram, WeCom, ...) needs the same basic per-conversation
bookkeeping: a rotating *generation* (advanced by ``/new`` and idle/daily reset)
plus an awaiting-compact flag. This module holds the single shared
implementation so channels do not each carry a divergent copy.

The generation is seeded from the persisted session map on first access (via
the injected ``seed_fn``) so it reflects the highest generation already on disk.
Without seeding, an in-memory counter resets to 0 on gateway restart and a
subsequent ``/new`` advances 0 -> 1, colliding with a stale ``:gen1`` still
persisted on disk and resuming that old session instead of starting fresh.
Seeding to the highest persisted generation makes the first message after a
restart resume the latest conversation, and makes ``/new`` / idle / daily reset
advance past every persisted generation -- always a genuinely fresh session.

Stdlib-only apart from the sibling ``link`` helper; the seeding hook is injected
(rather than importing the session map) to keep this module cycle-free.
"""

from __future__ import annotations

import hashlib
import logging
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable, Generic, Hashable, Optional, TypeVar

from kiro_crew.messaging.link import should_rotate_generation

logger = logging.getLogger(__name__)


async def reserve_new_generation(
    sessions: Any,
    session_key: str,
    *,
    channel_type: str,
) -> bool:
    """Persist *session_key* before acknowledging an explicit ``/new``.

    ``SessionMap.reserve_generation`` marks the stable bucket dirty without
    blocking the event loop; ``aflush`` is the durability point whose disk write
    runs in a worker thread. A failed write leaves the in-memory bump intact but
    returns ``False`` so the channel can warn that restart safety was not saved.
    """
    try:
        sessions.reserve_generation(session_key)
        await sessions.aflush()
    except Exception:
        logger.warning(
            "%s: could not reserve new generation session=%s",
            channel_type,
            session_key,
            exc_info=True,
        )
        return False
    return True


#: Conversation-identity key type. Channels key by whatever identifies a peer
#: (Telegram ``user_id`` int, WeCom ``userid`` str).
K = TypeVar("K", bound=Hashable)

#: Most conversations one :class:`ConversationState` keeps in memory. A channel
#: whose policy admits any sender lets each new sender id add an entry, so the
#: least recently used one is dropped past this many (about 1 MB at ~225 bytes
#: each). A dropped peer that writes again is seeded from ``seed_fn``, as after
#: a gateway restart, and its idle/daily reset is judged from the latest
#: activity of any dropped entry.
CONVERSATION_STATE_MAX_ENTRIES = 4096

#: Maximum retained identity text before a key uses a fixed-size digest.
CONVERSATION_KEY_MAX_CHARS = 256


@dataclass(frozen=True)
class _LongKey:
    """A digest slot cannot equal a channel's literal string or tuple key."""

    digest: str


def _slot(key: Hashable) -> Hashable:
    parts = key if isinstance(key, tuple) else (key,)
    size = sum(len(part) for part in parts if isinstance(part, (str, bytes)))
    if size <= CONVERSATION_KEY_MAX_CHARS:
        return key
    return _LongKey(hashlib.sha256(repr(key).encode("utf-8", "surrogatepass")).hexdigest())


@dataclass
class _ConvEntry:
    gen: int = 0
    awaiting_compact: bool = False
    last_active: float = 0.0
    #: When the last turn ended (:meth:`ConversationState.record_turn_end`), 0.0 if never.
    turn_ended: float = 0.0
    bucket: Hashable = None


def _rotates(s: _ConvEntry, now: float, *, idle_minutes: int, daily_reset_hour: int) -> bool:
    """The idle window runs from the later of the last message and the last turn end."""
    idle_since = max(s.last_active, s.turn_ended) if s.last_active > 0 else 0.0
    return should_rotate_generation(
        idle_since, now, idle_minutes=idle_minutes
    ) or should_rotate_generation(s.last_active, now, daily_reset_hour=daily_reset_hour)


@dataclass
class ConversationState(Generic[K]):
    """In-memory per-conversation generation counter + awaiting-compact flag,
    shared by every DM channel.

    ``seed_fn`` maps a conversation key to the highest generation already
    persisted for its bucket (e.g. ``SessionMap.max_generation``); it is called
    once when the key is first seen so the counter is restart-safe. When
    omitted, the counter simply starts at 0 (used by tests / non-DM callers).

    ``bucket_fn`` maps a conversation key to what its bucket depends on that can
    change while the process runs (a channel passes the agent the conversation
    runs, which is part of its session key). Every access compares it with the
    value the counter was seeded under, and a move reseeds the counter from the
    new bucket BEFORE the access applies, so a ``/new`` bump taken first after
    the move lands past the new bucket's saved generations rather than on a
    counter the move then discards.

    :meth:`pinned` holds a value read once per conversation (a channel pins the
    live default agent with it), so a route keeps the agent its conversation
    started on while a turn is queued, admitted or running. A new conversation
    (``/new``, an idle or daily rotation, a ``reseed``) drops the pin BEFORE it
    applies, so the new conversation reads the value again and its counter is
    seeded from that bucket.

    At most :data:`CONVERSATION_STATE_MAX_ENTRIES` conversations are kept. A new
    key past that drops the least recently accessed one and its pin, passing
    over a conversation with a turn in flight or a compact answer pending while
    any other entry can go. Keys with more than :data:`CONVERSATION_KEY_MAX_CHARS`
    characters of identity text are retained as typed SHA-256 digest slots in
    both maps; seed and bucket hooks still receive the original key.

    A dropped entry's activity times go with it, so the map keeps one
    ``_evicted_watermark``: the latest activity of any dropped entry. A new
    entry for a key with a saved conversation takes it as its last activity, so
    idle and daily reset still apply to a peer that was dropped. That peer's real
    last activity is at or before the watermark (it was dropped in this process,
    or was last active before this process dropped anything), so a reset judged
    from the watermark fires only when one judged from the real time would; one
    may be missed while the watermark is recent.
    """

    seed_fn: Optional[Callable[[K], int]] = None
    bucket_fn: Optional[Callable[[K], Hashable]] = None
    _state: OrderedDict[Hashable, _ConvEntry] = field(default_factory=OrderedDict)
    _pins: dict[Hashable, Any] = field(default_factory=dict)
    _evicted_watermark: float = 0.0

    def pinned(self, key: K, read: Callable[[], Any]) -> Any:
        """*key*'s value for its current conversation, from *read* the first time."""
        slot = _slot(key)
        if slot not in self._pins:
            self._pins[slot] = read()
        return self._pins[slot]

    def repin(self, key: K, value: Any) -> None:
        """Pin *value* for *key*'s current conversation, keeping its counter."""
        self._pins[_slot(key)] = value

    def _get(self, key: K) -> _ConvEntry:
        bucket = self.bucket_fn(key) if self.bucket_fn is not None else None
        slot = _slot(key)
        entry = self._state.get(slot)
        if entry is None:
            entry = _ConvEntry(bucket=bucket)
            if self.seed_fn is not None:
                raw = self.seed_fn(key)
                entry.gen = max(0, raw)
                # A negative seed means no saved conversation: a brand-new peer
                # has nothing to reset, so it keeps last_active at 0.
                if raw >= 0 and self._evicted_watermark > 0:
                    entry.last_active = self._evicted_watermark
            self._state[slot] = entry
            self._evict_over_cap()
            return entry
        self._state.move_to_end(slot)
        if entry.bucket != bucket:
            entry.bucket = bucket
            entry.gen = max(0, self.seed_fn(key)) if self.seed_fn is not None else 0
            entry.awaiting_compact = False
        return entry

    def _evict_over_cap(self) -> None:
        """Drop least recently used entries, and their pins, down to the cap.

        The first choice is the oldest entry with no turn in flight (a message
        after its last recorded turn end) and no compact answer pending, so a
        running turn keeps the pin its session key was built from. Failing that,
        the oldest entry not awaiting a compact answer, then the oldest of all.
        The newest entry, the one just added, is never a candidate.
        """
        while len(self._state) > CONVERSATION_STATE_MAX_ENTRIES:
            newest = next(reversed(self._state))
            victim: Optional[Hashable] = None
            not_awaiting: Optional[Hashable] = None
            for k, e in self._state.items():
                if k == newest or e.awaiting_compact:
                    continue
                if not_awaiting is None:
                    not_awaiting = k
                if e.last_active <= e.turn_ended:
                    victim = k
                    break
            if victim is None:
                victim = not_awaiting if not_awaiting is not None else next(iter(self._state))
            dropped = self._state.pop(victim)
            self._evicted_watermark = max(
                self._evicted_watermark, dropped.last_active, dropped.turn_ended
            )
            self._pins.pop(victim, None)

    def bump_gen(self, key: K) -> int:
        """Advance to a fresh generation (``/new``) and return the new value."""
        self._pins.pop(_slot(key), None)
        s = self._get(key)
        s.gen += 1
        s.awaiting_compact = False
        return s.gen

    def maybe_rotate(
        self, key: K, now: float, *, idle_minutes: int = 0, daily_reset_hour: int = -1
    ) -> bool:
        """Advance the generation on an idle/daily boundary, then record activity.

        The idle window runs from the later of the last message and the last turn
        end, so a turn that outlasts the window does not leave its conversation
        idle the moment it answers. The daily boundary reads the last message only.
        """
        s = self._get(key)
        rotate = _rotates(s, now, idle_minutes=idle_minutes, daily_reset_hour=daily_reset_hour)
        if rotate:
            self._pins.pop(_slot(key), None)
            s = self._get(key)
            s.gen += 1
            s.awaiting_compact = False
        s.last_active = now
        return rotate

    def would_rotate(
        self, key: K, now: float, *, idle_minutes: int = 0, daily_reset_hour: int = -1
    ) -> bool:
        """Whether :meth:`maybe_rotate` at *now* would advance *key*; records nothing."""
        return _rotates(
            self._get(key), now, idle_minutes=idle_minutes, daily_reset_hour=daily_reset_hour
        )

    def record_turn_end(self, key: K, now: float) -> None:
        """Record that *key*'s turn ended at *now*; only the idle window reads it.

        Touches an existing entry only, so it calls no seed or bucket hook and
        cannot fail a turn; a conversation ``maybe_rotate`` never saw is skipped.
        """
        entry = self._state.get(_slot(key))
        if entry is not None:
            entry.turn_ended = max(entry.turn_ended, now)

    def current_gen(self, key: K) -> int:
        return self._get(key).gen

    def last_active(self, key: K) -> float:
        """The activity timestamp :meth:`maybe_rotate` last recorded, ``0.0`` if none."""
        return self._get(key).last_active

    def reseed(self, key: K) -> int:
        """Re-read *key*'s generation from ``seed_fn`` and return it.

        For a conversation whose bucket just changed (a channel ``/agent``
        switch puts the agent in the key): the counter must follow the NEW
        bucket's persisted generations, or a later ``/new`` could land on one
        of that bucket's older conversations instead of a fresh one. With a
        ``bucket_fn`` the access itself already does this, and the explicit
        call re-reads the same seed.
        """
        self._pins.pop(_slot(key), None)
        s = self._get(key)
        s.gen = max(0, self.seed_fn(key)) if self.seed_fn is not None else 0
        s.awaiting_compact = False
        return s.gen

    def set_awaiting(self, key: K) -> None:
        self._get(key).awaiting_compact = True

    def clear_awaiting(self, key: K) -> None:
        self._get(key).awaiting_compact = False

    def is_awaiting(self, key: K) -> bool:
        return self._get(key).awaiting_compact
