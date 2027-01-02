"""Inbound queue with a cursor, shaped like SEP-3415 ``events/poll``.

The platform feed is read by one task (:meth:`Inbox.run`). Every message
becomes one ``message.received`` event whose cursor is the platform's own
update number, so a cursor survives a restart of this process.

Durability: a message the feed handed over is written to the state file
before any caller can see it, and stays there until every bot that may see it
has acked past it (a poll with a later cursor is the ack). A ``kill -9`` at any
point loses nothing and the state file is replaced atomically, so a crash in
mid-write never leaves half a file. Measured in the channels-as-MCP experiment
(``RESULTS.md`` (f)): a cursor alone lost 1 message per kill at 1,000 msg/s; the
durable queue lost 0.

Sender check: a bot sees only events whose sender is on that bot's allow list.
The list is deny by default: a bot with no list sees nothing. ``"*"`` on the
list lets every sender through, a person or another bot (the bot's own posts
are still dropped). A server may hand in its own per-bot check instead (*bot_hears*,
the Slack server's listening rules); every reader below asks :meth:`Inbox.hears`.

Held: over the Kiro relay the queue shows no bot an event until the gateway's
workspace gate has passed (:meth:`Inbox.admit`), so a message this server reads
back from its own files after a restart starts no turn for a workspace the gate
now refuses. A held event stays in the queue and in the state file.
"""

from __future__ import annotations

import json
import time
from collections.abc import Awaitable, Callable, Collection
from pathlib import Path
from typing import Any

import anyio

from kiro_crew.channel_host.listening import legacy_hears
from kirocrew_channel_kit.files import file_rows, files_line
from kirocrew_channel_kit.owner import read_state

#: The longest a poll may wait, whatever the caller asks.
MAX_TIMEOUT_MS = 60_000
#: Events returned by one poll; the cursor then stops at the last one returned.
PAGE = 50
#: Size caps on what a platform message may put in an event.
MAX_TEXT = 8_000
MAX_ID = 200
#: Events kept for bots that have not acked them yet; the oldest go first past it.
MAX_PENDING = 10_000

#: ``fetch(offset)`` returns platform updates with ``update_id >= offset``. It may
#: block while the platform has nothing new.
Fetch = Callable[[int], Awaitable[list[dict[str, Any]]]]


def _clip(value: Any, limit: int) -> str:
    return str(value if value is not None else "")[:limit]


def _frozen(event: dict[str, Any]) -> str:
    """*event*'s whole record as one text, to tell a later change to it."""
    return json.dumps(event, sort_keys=True)


#: Whether a bot whose allow list is *allowed* hears this sender: the legacy half
#: of the one hearing answer (:func:`kiro_crew.channel_host.listening.hears`).
_hears = legacy_hears


def _check_pending(events: list[Any], fetched: int) -> None:
    """Raise ``ValueError`` unless *events* is a queue this inbox could have written:
    each a record with a string id and sender, its cursor a whole number above the one
    before and not above *fetched*. Anything else is not read, so the caller's hold
    stays: a poll would fail on it, or number new messages below a cursor it saved."""
    last = 0
    for event in events:
        data = event.get("data") if isinstance(event, dict) else None
        if (
            not isinstance(data, dict)
            or not isinstance(event.get("eventId"), str)
            or not isinstance(data.get("user_id", ""), str)
        ):
            raise ValueError("a queued event without its record or ids")
        cursor = event.get("cursor")
        if isinstance(cursor, bool) or not isinstance(cursor, (int, str)):
            raise ValueError("a queued event without its cursor")
        try:
            number = int(cursor)
        except ValueError:
            raise ValueError("a queued event without its cursor") from None
        if not last < number <= fetched:
            raise ValueError("queued cursors out of order or above the highest id")
        last = number


class Inbox:
    def __init__(
        self,
        channel: str,
        account: str,
        fetch: Fetch,
        allow: dict[str, list[str]],
        state_file: Path | None,
        own_user_ids: frozenset[str] = frozenset(),
        log: Callable[..., None] = lambda event, /, **kw: None,
        on_event: Callable[[dict[str, Any]], None] = lambda event: None,
        held: bool = False,
        conversations: dict[str, list[str]] | None = None,
        defer_load: bool = False,
        hears: Callable[[frozenset[str], dict[str, Any]], bool] = _hears,
        bot_hears: Callable[[str, dict[str, Any]], bool] | None = None,
        route: Callable[[dict[str, Any]], Collection[str]] | None = None,
        fill: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    ):
        """*defer_load* leaves the state file unread, and unwritten, until :meth:`load`:
        a caller that must hold while the file cannot be read retries that call.

        *hears(allowed, data)*: whether a bot whose list is *allowed* hears an event's
        sender (default: by id, or ``*`` for everyone). *bot_hears* ``(bot, data)``
        replaces that check for every bot when given (the Slack server's listening
        rules). *route* ``(data)`` names the bots that take an event's conversation on a
        shared server in place of *conversations*' rule. *fill* ``(data)`` completes a
        new event's data once, before any check reads it, and the queue keeps what it
        returns (the Slack server's conversation kind)."""
        self.channel, self.account, self.fetch = channel, account, fetch
        #: While True no bot is shown an event, restored or new (``visible``,
        #: ``stops``). The relay feed lifts and sets it (``admit``).
        self.held = held
        self.allow = {bot: frozenset(users) for bot, users in allow.items()}
        self.list_hears = hears
        self.conversations = conversations
        self._hears_fn = bot_hears
        self.route = route
        self.fill = fill
        self.state_file = state_file
        self.own = own_user_ids
        self.log = log
        self.on_event = on_event
        self.changed = anyio.Event()
        self.acked: dict[str, int] = {}
        self.events: list[dict[str, Any]] = []
        self.fetched = 0
        #: The last cursor the cap dropped unacked (``MAX_PENDING``), 0 for none, in
        #: this process: a client whose cursor is behind it was skipped past events.
        self.overflowed = 0
        #: The queued events this process built from a message the feed says it
        #: received itself: each event object, with its text as it was built. Kept
        #: here only and never saved, so an event read back from the state file,
        #: whatever it holds, is not one; nor is one whose record changed since.
        self._live: list[tuple[dict[str, Any], str]] = []
        #: Whether the state file was read: until then nothing is written over it.
        self.loaded = False
        if not defer_load:
            self.load()

    def load(self) -> None:
        """Read the state file (raises when it cannot be read); a restored message
        grants what a fresh one does (reply, react, download)."""
        st: dict[str, Any] = {}
        if self.state_file and self.state_file.exists():
            st = json.loads(read_state(self.state_file).decode("utf-8"))
        events = list(st.get("pending") or [])
        fetched = int(st.get("fetched", 0))
        # An ack saved ahead of the feed (an older build, a hand edit) is dropped: what
        # is queued is delivered again rather than taken as seen.
        acked = {b: int(c) for b, c in (st.get("acked") or {}).items() if int(c) <= fetched}
        _check_pending(events, fetched)
        self.acked, self.events, self.fetched, self.loaded = acked, events, fetched, True
        for event in self.events:
            self.on_event(event)

    def admit(self, ok: bool) -> None:
        """The gateway's workspace verdict, as the relay feed last read it: show the
        queue while *ok*, hold it otherwise. Held events are parked, never dropped."""
        if self.held == (not ok):
            return
        self.held = not ok
        self.log("inbox_held" if self.held else "inbox_released", pending=len(self.events))
        if ok:
            self.changed.set()
            self.changed = anyio.Event()

    async def run(self) -> None:
        self.log("inbox_start", fetched=self.fetched, pending=len(self.events))
        while True:
            ups = await self.fetch(self.fetched + 1)
            before = (self.fetched, list(self.events), list(self._live), self.overflowed)
            added = False
            for u in ups:
                uid = int(u["update_id"])
                if uid <= self.fetched:
                    continue
                self.fetched = uid
                m = u.get("message") or {}
                if str(m.get("user", "")) in self.own:
                    continue  # the bot's own post echoed back
                event = self._event(u)
                if self.fill is not None:
                    event["data"] = self.fill(event["data"])
                if not any(self.hears(bot, event["data"]) for bot in self.allow):
                    # No bot hears this sender: kept out of the queue, so a flood of
                    # them cannot push a held message past the cap.
                    self.log("dropped_sender", eventId=event["eventId"])
                    continue
                if self.conversations is not None or self.route is not None:
                    conversation = event["data"]["conversation_id"]
                    if self.route is not None:
                        takers = list(self.route(event["data"]))
                    else:
                        assert self.conversations is not None
                        # Match ServerSpec.takes: listed bots first, otherwise no-list bots.
                        takers = [b for b, ids in self.conversations.items() if conversation in ids]
                        if not takers:
                            takers = [b for b, ids in self.conversations.items() if not ids]
                    if not any(self.hears(bot, event["data"]) for bot in takers):
                        # Reply-only grants still follow senders, not conversation ownership.
                        self.on_event(event)
                        self.log("dropped_conversation", eventId=event["eventId"])
                        continue
                self.events.append(event)
                if u.get("live") is True:
                    self._live.append((event, _frozen(event)))
                self.on_event(event)
                added = True
            if len(self.events) > MAX_PENDING:
                # A bot that never polls must not grow the queue without end.
                dropped = len(self.events) - MAX_PENDING
                self.overflowed = max(self.overflowed, int(self.events[dropped - 1]["cursor"]))
                self.events = self.events[dropped:]
                self.log("queue_overflow", dropped=dropped)
            if ups:
                # Written before anyone can see the events: the feed may already
                # have forgotten them (Telegram-style confirm-on-fetch).
                try:
                    self._save()
                except OSError as exc:
                    # Not committed: undo the page and ask for it again, so no event
                    # is shown, and the feed keeps its rows past the old cursor.
                    self.fetched, self.events, self._live, self.overflowed = before
                    self.log("inbox_save_failed", error=type(exc).__name__)
                    await anyio.sleep(1.0)
                    continue
            if added:
                self.changed.set()
                self.changed = anyio.Event()
            if not ups:
                await anyio.sleep(0.05)

    def _event(self, u: dict[str, Any]) -> dict[str, Any]:
        from kiro_crew.channel_host.deliver import display_name

        m = u["message"]
        files = file_rows(m.get("files"))
        file_text = files_line(files)
        data = {
            "schema": 1,
            "channel_type": self.channel,
            "account": self.account,
            "user_id": _clip(m.get("user"), MAX_ID),
            # Names for memory and addressing, "" when not known; every check
            # (sender list, owner, approver) reads the ids, never these.
            "user_name": display_name(m.get("user_name")),
            "conversation_id": _clip(m.get("conversation"), MAX_ID),
            "channel_name": display_name(m.get("conversation_name")),
            # The platform's own word for the kind of conversation (Slack's
            # channel_type: im, mpim, channel, group), "" when it named none. Kept in
            # the state file, so a restart still tells a group DM from a channel.
            "channel_kind": _clip(m.get("channel_type"), MAX_ID),
            "thread_id": _clip(m.get("thread"), MAX_ID),
            "message_id": _clip(m.get("message_id"), MAX_ID),
            # Files the person attached show as "(file) <id> <name> <type> <size> bytes"
            # lines under the text; download_file fetches one by id.
            "text": _clip(m.get("text"), MAX_TEXT - len(file_text)) + file_text,
            # JSON list of {id, name, mimetype, size}; data stays flat strings.
            "files": json.dumps(files),
            "is_mention": "true" if m.get("mentions_bot") else "false",
            # message, reaction, interactive (a button click), stop (Slack's Stop
            # button on an agent session) or title (a person renamed the session).
            "kind": _clip(m.get("kind") or "message", MAX_ID),
            "action_id": _clip(m.get("action_id"), MAX_ID),
            "value": _clip(m.get("value"), MAX_TEXT),
            "person_origin": "false" if m.get("is_bot") else "true",
            "sender_is_bot": "true" if m.get("is_bot") else "false",
            "raw_ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(m.get("ts") or 0))),
        }
        # A reaction names the message it is on, so its own key keeps its eventId apart.
        event_key = _clip(m.get("key") or data["message_id"], MAX_ID)
        return {
            "eventId": f"{self.channel}:{self.account}:{event_key}",
            "name": "message.received",
            "timestamp": data["raw_ts"],
            "data": data,
            "cursor": str(u["update_id"]),
        }

    def hears(self, bot: str, data: dict[str, Any]) -> bool:
        """Whether *bot* hears the event *data*: the server's own check, else its list."""
        if self._hears_fn is not None:
            return self._hears_fn(bot, data)
        return self.list_hears(self.allow.get(bot, frozenset()), data)

    def ack(self, bot: str, cursor: int) -> None:
        """*bot* has every event up to *cursor*; drop what no bot still needs.

        Not while held: nothing was shown, so a cursor from before the hold (another
        range of ids, say) must not drop what is parked. Nor a cursor past what was
        fetched: it names no event this inbox gave out, and taking it (or the head in
        its place) would drop events the host never saw."""
        if self.held or cursor > self.fetched or cursor <= self.acked.get(bot, 0):
            return
        self.acked[bot] = cursor
        floor = min(self.acked.get(b, 0) for b in self.allow) if self.allow else cursor
        self.events = [e for e in self.events if int(e["cursor"]) > floor]
        self._save()

    def _save(self) -> None:
        # Every change to the queue ends here: an event that left it gives up its mark.
        queued = {id(e) for e in self.events}
        self._live = [kept for kept in self._live if id(kept[0]) in queued]
        if not self.state_file or not self.loaded:
            return
        st = {"fetched": self.fetched, "acked": self.acked, "pending": self.events}
        # A random O_EXCL temp renamed over the file: a link planted at the path or
        # at a fixed temp name is replaced, never written through.
        from kiro_crew.atomic_write import atomic_write

        # Synced: the feed's journal drops rows past ``fetched`` on its next read, and
        # over the relay the gateway has dropped its copy too, so this is the last one.
        atomic_write(self.state_file, json.dumps(st), fsync=True)

    def is_live(self, event: dict[str, Any]) -> bool:
        """Whether *event* is the very object this process built from a live
        message, its record unchanged since."""
        return any(kept is event and _frozen(event) == text for kept, text in self._live)

    def visible(self, bot: str, after: int, limit: int = PAGE) -> tuple[list[dict[str, Any]], int]:
        """Up to *limit* events after *after* this bot may see, and the cursor of the
        last one looked at."""
        out: list[dict[str, Any]] = []
        last = after
        if self.held:
            return out, last  # nothing looked at: the cursor stays before every event
        for e in self.events:
            c = int(e["cursor"])
            if c <= after:
                continue
            if self.hears(bot, e["data"]):
                if len(out) == limit:
                    break  # the cursor must stop at the last event returned
                out.append(e)
            else:
                self.log("dropped_sender", bot=bot, eventId=e["eventId"])
            last = c
        return out, last

    def stops(self, bot: str, after: int) -> list[dict[str, Any]]:
        """Stop presses after *after* from people this bot hears (paged by the
        caller's own cursor). A Stop answers the turn that is running, so it may not
        wait behind a message that waits for that turn to end."""
        if self.held:
            return []
        out = [
            e
            for e in self.events
            if int(e["cursor"]) > after
            and e["data"].get("kind") == "stop"
            and self.hears(bot, e["data"])
        ]
        return out[:PAGE]

    async def poll(self, bot: str, cursor: int, timeout_s: float) -> dict[str, Any]:
        self.ack(bot, cursor)
        end = time.monotonic() + timeout_s
        while True:
            evs, last = self.visible(bot, cursor)
            left = end - time.monotonic()
            if evs or left <= 0:
                break
            with anyio.move_on_after(left):
                await self.changed.wait()
            cursor = max(cursor, last)
        more = len(evs) == PAGE and self.visible(bot, last)[0] != []
        return {
            "events": evs,
            # Beside the events, in their order, from this process's own memory: no
            # event's data can claim it. The host gives the owner's grants to a live
            # message only.
            "live": [self.is_live(e) for e in evs],
            "cursor": str(max(last, cursor)),
            "hasMore": more,
            "nextPollMs": 0,
        }
