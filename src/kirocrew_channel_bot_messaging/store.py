"""The bot messaging store: one SQLite file, an append-only event log plus cursors.

``events`` is the source of truth and takes INSERT only: two triggers abort any
UPDATE or DELETE, so a bug cannot rewrite history. Channels, members, messages
and reactions are SQL views over it. ``cursors`` holds each bot's acked event
``seq`` and is the one mutable table.

Row types (``events.type``) and their ``data``:

======================  ====================================================
``channel.created``     ``{title, private, home_of}``; ``home_of`` names the one Bot
                        whose home channel it is (missing on any other channel);
                        ``app`` names the installed app it was made for
``member.added``        ``{member, kind}``; kind is ``bot`` or ``person``
``member.removed``      ``{member}``
``message.posted``      ``{text, thread}``; an app's post adds ``sender_kind``
                        (``app``, or ``external`` with ``sender_name`` and
                        ``origin`` for a message it relays from outside)
``message.updated``     ``{message_id, text}``
``reaction.added``      ``{message_id, emoji}``
``reaction.removed``    ``{message_id, emoji}``
======================  ====================================================

A message's id is the ``seq`` of its ``message.posted`` row.

One process writes in normal use, but two may open the file at once (a restart
overlap, a second copy): WAL lets readers run beside the writer, the busy timeout
waits out the other's lock, and every check-then-write runs in one
``BEGIN IMMEDIATE`` transaction, so a removed member cannot slip a send in
between the check and the insert. No state that matters lives in memory.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

BUSY_TIMEOUT_MS = 5_000

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    channel TEXT NOT NULL,
    ts REAL NOT NULL,
    type TEXT NOT NULL,
    "by" TEXT NOT NULL,
    data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_by_channel ON events(channel, type, seq);
CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'events is append-only'); END;
-- One post per origin in a channel (Store.by_origin): a relayed message is found again.
CREATE INDEX IF NOT EXISTS events_by_origin ON events(channel, json_extract(data, '$.origin'))
WHERE type = 'message.posted';
CREATE TABLE IF NOT EXISTS cursors (member TEXT PRIMARY KEY, seq INTEGER NOT NULL);

CREATE VIEW IF NOT EXISTS channels AS
SELECT channel AS id, json_extract(data, '$.title') AS title, "by" AS created_by,
       ts AS created_ts
FROM events WHERE type = 'channel.created';

CREATE VIEW IF NOT EXISTS members AS
SELECT channel, member, kind FROM (
    SELECT channel, json_extract(data, '$.member') AS member,
           json_extract(data, '$.kind') AS kind, type,
           ROW_NUMBER() OVER (
               PARTITION BY channel, json_extract(data, '$.member') ORDER BY seq DESC
           ) AS rn
    FROM events WHERE type IN ('member.added', 'member.removed')
) WHERE rn = 1 AND type = 'member.added';

CREATE VIEW IF NOT EXISTS messages AS
SELECT m.seq AS message_id, m.channel, m."by" AS user, m.ts,
       COALESCE((SELECT json_extract(u.data, '$.text') FROM events u
                 WHERE u.channel = m.channel AND u.type = 'message.updated'
                   AND json_extract(u.data, '$.message_id') = m.seq
                 ORDER BY u.seq DESC LIMIT 1),
                json_extract(m.data, '$.text')) AS text,
       EXISTS (SELECT 1 FROM events u
               WHERE u.channel = m.channel AND u.type = 'message.updated'
                 AND json_extract(u.data, '$.message_id') = m.seq) AS edited
FROM events m WHERE m.type = 'message.posted';

CREATE VIEW IF NOT EXISTS reactions AS
SELECT channel, message_id, user, emoji FROM (
    SELECT channel, json_extract(data, '$.message_id') AS message_id, "by" AS user,
           json_extract(data, '$.emoji') AS emoji, type, seq,
           ROW_NUMBER() OVER (
               PARTITION BY channel, json_extract(data, '$.message_id'), "by",
                            json_extract(data, '$.emoji')
               ORDER BY seq DESC
           ) AS rn
    FROM events WHERE type IN ('reaction.added', 'reaction.removed')
) WHERE rn = 1 AND type = 'reaction.added';
"""


class StoreError(Exception):
    """A check before a write failed; nothing was written."""


class Row:
    __slots__ = ("seq", "channel", "ts", "type", "by", "data")

    def __init__(self, seq: int, channel: str, ts: float, type_: str, by: str, data: str):
        self.seq, self.channel, self.ts, self.type, self.by = seq, channel, ts, type_, by
        self.data: dict[str, Any] = json.loads(data)


class Store:
    def __init__(self, path: Path):
        # Autocommit; writes open their own BEGIN IMMEDIATE.
        self.db = sqlite3.connect(str(path), timeout=BUSY_TIMEOUT_MS / 1000, isolation_level=None)
        self.db.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    # -- writes ---------------------------------------------------------------

    def append(
        self,
        channel: str,
        type_: str,
        by: str,
        data: dict[str, Any],
        check: Callable[[], None] | None = None,
    ) -> int:
        """Insert one event and return its seq. *check* runs inside the same
        transaction and raises :class:`StoreError` to write nothing."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            if check is not None:
                check()
            cur = self.db.execute(
                'INSERT INTO events (channel, ts, type, "by", data) VALUES (?, ?, ?, ?, ?)',
                (channel, time.time(), type_, by, json.dumps(data, separators=(",", ":"))),
            )
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        return int(cur.lastrowid or 0)

    def append_all(
        self,
        channel: str,
        events: list[tuple[str, str, dict[str, Any]]],
        check: Callable[[], None] | None = None,
    ) -> list[int]:
        """Insert *events* (``(type, by, data)``) in one transaction: all of them or none."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            if check is not None:
                check()
            seqs = []
            for type_, by, data in events:
                cur = self.db.execute(
                    'INSERT INTO events (channel, ts, type, "by", data) VALUES (?, ?, ?, ?, ?)',
                    (channel, time.time(), type_, by, json.dumps(data, separators=(",", ":"))),
                )
                seqs.append(int(cur.lastrowid or 0))
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        return seqs

    def react(
        self,
        channel: str,
        by: str,
        message_id: int,
        emoji: str,
        add: bool,
        check: Callable[[], None] | None = None,
    ) -> bool:
        """Add or remove *by*'s *emoji* on a message; False when it was already so.

        The state is read inside the write's transaction, so a retried or repeated
        call writes no second event, and the feed starts no second Bot turn.
        """
        self.db.execute("BEGIN IMMEDIATE")
        try:
            if check is not None:
                check()
            there = self.db.execute(
                "SELECT 1 FROM reactions WHERE channel = ? AND message_id = ? AND user = ? "
                "AND emoji = ?",
                (channel, message_id, by, emoji),
            ).fetchone()
            if (there is not None) == add:
                self.db.execute("COMMIT")
                return False
            data = {"message_id": message_id, "emoji": emoji}
            self.db.execute(
                'INSERT INTO events (channel, ts, type, "by", data) VALUES (?, ?, ?, ?, ?)',
                (
                    channel,
                    time.time(),
                    "reaction.added" if add else "reaction.removed",
                    by,
                    json.dumps(data, separators=(",", ":")),
                ),
            )
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        return True

    def ack(self, member: str, seq: int) -> None:
        self.db.execute(
            "INSERT INTO cursors (member, seq) VALUES (?, ?) "
            "ON CONFLICT(member) DO UPDATE SET seq = max(seq, excluded.seq)",
            (member, seq),
        )

    # -- reads ----------------------------------------------------------------

    def cursor(self, member: str) -> int:
        row = self.db.execute("SELECT seq FROM cursors WHERE member = ?", (member,)).fetchone()
        return int(row[0]) if row else 0

    def cursors(self) -> dict[str, int]:
        return {m: int(s) for m, s in self.db.execute("SELECT member, seq FROM cursors")}

    def last_seq_before(self, ts: float) -> int:
        """The seq of the last row written before *ts*, 0 for none."""
        row = self.db.execute("SELECT max(seq) FROM events WHERE ts < ?", (ts,)).fetchone()
        return int(row[0] or 0)

    def last_seq(self) -> int:
        row = self.db.execute("SELECT max(seq) FROM events").fetchone()
        return int(row[0] or 0)

    def channel(self, channel: str) -> dict[str, Any] | None:
        found = [c for c in self.all_channels(channel) if c["id"] == channel]
        return found[0] if found else None

    def member_kind(self, channel: str, member: str, before: int | None = None) -> str | None:
        """``bot``/``person`` when *member* is in *channel* (just before event *before*)."""
        # shortcut: scans the channel's member rows; add an index on the member
        # if channels ever hold thousands of membership changes.
        row = self.db.execute(
            "SELECT type, json_extract(data, '$.kind') FROM events "
            "WHERE channel = ? AND type IN ('member.added', 'member.removed') "
            "AND json_extract(data, '$.member') = ? AND seq < ? ORDER BY seq DESC LIMIT 1",
            (channel, member, before if before is not None else 2**62),
        ).fetchone()
        return str(row[1]) if row and row[0] == "member.added" else None

    def members(self, channel: str) -> list[dict[str, str]]:
        rows = self.db.execute(
            "SELECT member, kind FROM members WHERE channel = ? ORDER BY member", (channel,)
        )
        return [{"id": m, "kind": k} for m, k in rows]

    def member_names(self, channel: str) -> dict[str, str]:
        """``{member: name}`` for each member whose latest join named one (a home channel's people)."""
        rows = self.db.execute(
            "SELECT json_extract(data, '$.member'), json_extract(data, '$.name') FROM events "
            "WHERE channel = ? AND type = 'member.added' ORDER BY seq",
            (channel,),
        )
        return {str(m): str(n) for m, n in rows if n}

    def channels_of(self, member: str, kind: str) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT c.id, c.title, (SELECT count(*) FROM members n WHERE n.channel = c.id), "
            "(SELECT json_extract(e.data, '$.home_of') FROM events e WHERE e.channel = c.id "
            "AND e.type = 'channel.created') "
            "FROM channels c JOIN members m ON m.channel = c.id "
            "WHERE m.member = ? AND m.kind = ? ORDER BY c.id",
            (member, kind),
        )
        return [
            {"id": i, "title": t or "", "member_count": n, "home_of": h or ""}
            for i, t, n, h in rows
        ]

    def home_of(self, channel: str) -> str:
        """The Bot whose home channel *channel* is, or ``""``: one indexed read of its
        ``channel.created`` row, which never changes."""
        row = self.db.execute(
            "SELECT json_extract(data, '$.home_of') FROM events "
            "WHERE channel = ? AND type = 'channel.created' ORDER BY seq LIMIT 1",
            (channel,),
        ).fetchone()
        return str(row[0] or "") if row else ""

    def message(self, channel: str, message_id: int) -> dict[str, Any] | None:
        row = self.db.execute(
            f"SELECT {_MESSAGE_COLUMNS} WHERE m.channel = ? AND m.message_id = ?",
            (channel, message_id),
        ).fetchone()
        return self._message(row) if row else None

    def by_origin(self, channel: str, origin: str) -> int | None:
        """The id of the message posted in *channel* with *origin*, or None."""
        row = self.db.execute(
            "SELECT seq FROM events WHERE channel = ? AND type = 'message.posted' "
            "AND json_extract(data, '$.origin') = ? ORDER BY seq LIMIT 1",
            (channel, origin),
        ).fetchone()
        return int(row[0]) if row else None

    def history(self, channel: str, limit: int, before: int | None = None) -> list[dict[str, Any]]:
        """The latest *limit* messages (older than id *before*, when given), newest
        first, each with its reactions."""
        rows = self.db.execute(
            f"SELECT {_MESSAGE_COLUMNS} WHERE m.channel = ? AND (? IS NULL OR m.message_id < ?) "
            "ORDER BY m.message_id DESC LIMIT ?",
            (channel, before, before, limit),
        ).fetchall()
        out = [self._message(r) for r in rows]
        by_id = {m["message_id"]: m for m in out}
        if by_id:
            marks = ",".join("?" * len(by_id))
            for mid, user, emoji in self.db.execute(
                f"SELECT message_id, user, emoji FROM reactions WHERE channel = ? "
                f"AND message_id IN ({marks}) ORDER BY emoji, user",
                (channel, *[int(i) for i in by_id]),
            ):
                msg = by_id[str(mid)]
                for r in msg["reactions"]:
                    if r["name"] == emoji:
                        r["users"].append(user)
                        break
                else:
                    msg["reactions"].append({"name": emoji, "users": [user]})
        for m in out:
            for r in m["reactions"]:
                r["count"] = len(r["users"])
        return out

    def events_after(self, seq: int, limit: int) -> list[Row]:
        rows = self.db.execute(
            'SELECT seq, channel, ts, type, "by", data FROM events WHERE seq > ? '
            "ORDER BY seq LIMIT ?",
            (seq, limit),
        )
        return [Row(*r) for r in rows]

    def all_channels(self, only: str | None = None) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT channel, json_extract(data, '$.title'), json_extract(data, '$.private'), "
            "json_extract(data, '$.home_of'), \"by\", ts, json_extract(data, '$.app') "
            "FROM events WHERE type = 'channel.created' "
            "AND (? IS NULL OR channel = ?) ORDER BY seq",
            (only, only),
        )
        out = []
        for c, t, p, h, b, ts, app in rows:
            row = {
                "id": c,
                "home_of": h or "",
                "title": t or "",
                "private": bool(p),
                "created_by": b,
                "created_ts": ts,
            }
            if app:
                row["app"] = str(app)
            out.append(row)
        return out

    def listen_mode(self, channel: str, bot: str, before: int | None = None) -> str:
        """``all`` or ``mentions``: what *bot* hears in *channel* (just before event *before*)."""
        row = self.db.execute(
            "SELECT json_extract(data, '$.mode') FROM events WHERE channel = ? "
            "AND type = 'listen.set' AND json_extract(data, '$.bot') = ? AND seq < ? "
            "ORDER BY seq DESC LIMIT 1",
            (channel, bot, before if before is not None else 2**62),
        ).fetchone()
        return str(row[0]) if row else "all"

    def read_key(self, person: str, channel: str) -> str:
        # The cursors table holds bots' acks by name; a person's read mark has a prefix
        # no bot or person id can take (ids never hold ':').
        return f"read:{person}:{channel}"

    def unread(self, person: str, channel: str) -> int:
        row = self.db.execute(
            "SELECT count(*) FROM messages WHERE channel = ? AND user != ? AND message_id > ?",
            (channel, person, self.cursor(self.read_key(person, channel))),
        ).fetchone()
        return int(row[0])

    def last_message(self, channel: str) -> int:
        row = self.db.execute(
            "SELECT max(message_id) FROM messages WHERE channel = ?", (channel,)
        ).fetchone()
        return int(row[0] or 0)

    def timeline(self, channel: str, limit: int, before: int | None = None) -> list[dict[str, Any]]:
        """The latest *limit* rows a person sees (older than row *before*, when
        given: the page above one already shown), oldest first: messages and the
        membership changes between them (``system``)."""
        rows = self.db.execute(
            'SELECT seq, type, "by", ts, data FROM events WHERE channel = ? AND type IN '
            "('message.posted', 'member.added', 'member.removed', 'channel.created') "
            "AND (? IS NULL OR seq < ?) ORDER BY seq DESC LIMIT ?",
            (channel, before, before, limit),
        ).fetchall()
        messages = {m["message_id"]: m for m in self.history(channel, limit, before)}
        out: list[dict[str, Any]] = []
        for seq, type_, by, ts, data in reversed(rows):
            if type_ == "message.posted":
                msg = messages.get(str(seq)) or self.message(channel, seq)
                if msg is not None:
                    out.append({**msg, "system": False, "ts": ts})
                continue
            d = json.loads(data)
            out.append(
                {
                    "message_id": str(seq),
                    "user": by,
                    "ts": ts,
                    "system": True,
                    "event": type_,
                    "member": d.get("member", ""),
                    "text": "",
                    "reactions": [],
                }
            )
        return out

    @staticmethod
    def _message(row: tuple[Any, ...]) -> dict[str, Any]:
        mid, user, ts, text, edited, data = row
        msg: dict[str, Any] = {
            "message_id": str(mid),
            # Slack's own id field; the Slack server's read_history returns it too.
            "ts": str(mid),
            "user": user,
            "text": text,
            "time": _iso(ts),
            "edited": bool(edited),
            "reactions": [],
        }
        posted = json.loads(data)
        # An app's post says so; a relayed one also who sent it and where it came from.
        for key in SENDER_FIELDS:
            if posted.get(key):
                msg[key] = str(posted[key])
        return msg


#: What a ``message.posted`` row may add about its sender (an app's post).
SENDER_FIELDS = ("sender_kind", "sender_name", "origin")

#: A message row with the data it was posted with: the posted event, joined back.
_MESSAGE_COLUMNS = (
    "m.message_id, m.user, m.ts, m.text, m.edited, e.data "
    "FROM messages m JOIN events e ON e.seq = m.message_id"
)


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))
