"""The threads each Bot follows under its Slack listening rules, kept on disk.

A thread is followed once the Bot was mentioned in it (a delivered mention) or
posted in it, and stays followed for :data:`listening.FOLLOW_SECS` after the last
such mention or post. Under ``"mentions"`` a later reply in a followed thread is
delivered (:func:`kiro_crew.channel_host.listening.decide`). Apart from that window,
each thread keeps who wrote there in a message delivered to the Bot, followed or not,
so a participant can still press Stop after the channel left the Bot's list.

One file beside the inbox (``follows.json``), keyed by the entry's bot name, written
with a synced atomic replace before the inbox saves the event that made the mark
(the inbox calls ``on_event`` before its own save). A lost or unreadable file
follows nothing: narrower, never wider.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from kiro_crew.channel_host.listening import FOLLOW_SECS

#: Threads kept per bot; past it the least recently marked go first.
MAX_THREADS = 5_000
#: Writers kept per thread; past it the earliest go first.
MAX_PEOPLE = 200
#: How far a thread's last write moves before it is saved again for a known writer.
_SEEN_STEP_SECS = 3600.0


def _key(conversation: str, thread: str) -> str:
    return f"{conversation}\t{thread}"


class Follows:
    def __init__(
        self,
        path: Path | None,
        clock: Callable[[], float] = time.time,
        log: Callable[..., None] = lambda event, /, **kw: None,
    ) -> None:
        self.path, self.clock, self.log = path, clock, log
        #: bot -> thread key -> {"first": t | None, "last": t | None, "seen": t,
        #: "people": [...]}; ``first``/``last`` None for a thread only written in.
        self.bots: dict[str, dict[str, dict[str, Any]]] = {}
        #: (bot, thread key) -> the ``seen`` the file last held, in this process.
        self._saved: dict[tuple[str, str], float] = {}
        if path is not None and path.exists():
            try:
                from kirocrew_channel_kit.owner import read_state

                raw = json.loads(read_state(path).decode("utf-8"))
                self.bots = {
                    str(bot): {
                        str(k): {
                            "first": None if r["first"] is None else float(r["first"]),
                            "last": None if r["last"] is None else float(r["last"]),
                            "seen": float(r["seen"]),
                            "people": [str(p) for p in r.get("people", [])][-MAX_PEOPLE:],
                        }
                        for k, r in threads.items()
                    }
                    for bot, threads in raw.get("bots", {}).items()
                }
            except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
                # Followed threads are a convenience: a file that cannot be read
                # follows nothing, and the next mark writes a good one.
                self.log("follows_unreadable", error=type(exc).__name__)
                self.bots = {}
        self._saved = {(b, k): r["seen"] for b, t in self.bots.items() for k, r in t.items()}

    def mark(self, bot: str, conversation: str, thread: str, at: float, person: str = "") -> None:
        """A mention of *bot* in *thread*, or its own post there, at time *at*;
        *person* wrote there in a message delivered to *bot* ("" for none)."""
        if not conversation or not thread:
            return
        # Whole seconds, as an event's own time is (``raw_ts``): a reply a moment
        # after the Bot's post must not read as before it.
        at = float(int(at))
        record = self._record(bot, conversation, thread, at)
        # A mark read back out of order (a backfill) still opens the window from it.
        record["first"] = at if record["first"] is None else min(record["first"], at)
        record["last"] = at if record["last"] is None else max(record["last"], at)
        self._person(record, person)
        self._save()

    def wrote(self, bot: str, conversation: str, thread: str, person: str, at: float) -> None:
        """*person* wrote in *thread* in a message delivered to *bot*: a participant,
        whether or not the thread is followed."""
        if not conversation or not thread or not person:
            return
        at = float(int(at))
        record = self.bots.get(bot, {}).get(_key(conversation, thread))
        # Saved when a writer is new or the thread's last write moved on by an hour
        # from what the file holds: enough for the 7-day prune, with no write for
        # every message.
        stale = record is None or at - self._saved.get((bot, _key(conversation, thread)), 0.0) >= (
            _SEEN_STEP_SECS
        )
        record = self._record(bot, conversation, thread, at)
        if person not in record["people"] or stale:
            self._person(record, person)
            self._save()

    def _record(self, bot: str, conversation: str, thread: str, at: float) -> dict[str, Any]:
        threads = self.bots.setdefault(bot, {})
        record = threads.setdefault(
            _key(conversation, thread), {"first": None, "last": None, "seen": at, "people": []}
        )
        record["seen"] = max(record["seen"], at)
        return record

    @staticmethod
    def _person(record: dict[str, Any], person: str) -> None:
        if person and person not in record["people"]:
            record["people"] = (record["people"] + [person])[-MAX_PEOPLE:]

    def followed(self, bot: str, conversation: str, thread: str, at: float) -> bool:
        """Whether *bot* followed *thread* at time *at* (the event's own time, so a
        message read back after a restart is judged as it was when it came)."""
        record = self.bots.get(bot, {}).get(_key(conversation, thread))
        if record is None or record["first"] is None or record["last"] is None:
            return False
        return bool(record["first"] <= at <= record["last"] + FOLLOW_SECS)

    def participant(self, bot: str, conversation: str, thread: str, person: str) -> bool:
        record = self.bots.get(bot, {}).get(_key(conversation, thread))
        return record is not None and bool(person) and person in record["people"]

    def _save(self) -> None:
        cutoff = self.clock() - FOLLOW_SECS
        for bot, threads in self.bots.items():
            live = {k: r for k, r in threads.items() if r["seen"] >= cutoff}
            if len(live) > MAX_THREADS:
                keep = sorted(live, key=lambda k: live[k]["seen"])[-MAX_THREADS:]
                live = {k: live[k] for k in keep}
            self.bots[bot] = live
        if self.path is None:
            return
        from kiro_crew.atomic_write import atomic_write

        try:
            atomic_write(self.path, json.dumps({"v": 1, "bots": self.bots}), fsync=True)
            self._saved = {(b, k): r["seen"] for b, t in self.bots.items() for k, r in t.items()}
        except OSError as exc:
            # Kept in memory: a restart then follows less, never more.
            self.log("follows_save_failed", error=type(exc).__name__)
