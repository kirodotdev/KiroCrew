"""Slack inbound through the Kiro relay: the gateway's door -> the journal -> :class:`Inbox`.

When the Crew's Slack runs over the relay, this server opens no Socket Mode. The
gateway journals each event the relay brings for a channel this server's bots
claim, and serves those envelopes, as Slack sent them, on its loopback door
(``events.poll``, each with the gateway's own sequence number). This feed takes
them into the same journal Socket Mode writes (:class:`SocketFeed`), through the
same conversion, workspace check and key check, so a message the relay brings
twice, or both as ``message`` and ``app_mention``, is one row.

A row is live only when the gateway says it took the envelope from the relay in
its own current run: one it read back from its file after a restart is not.

The gateway's sequence number this feed has taken up to is kept beside the
journal, written after the rows: a crash between the two reads the same envelopes
again, and the key check drops them.

The gateway answers ``events.poll`` only once its workspace gate has passed, so
each answer is that gate's verdict as well. The feed hands it on (``admit``): the
inbox shows its queue, the rows restored from this server's own files included,
only after a poll the gateway answered, and holds it again when one is refused or
gets no answer.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import anyio
from slack_sdk.web import WebClient

from kirocrew_channel_slack.owner import read_state
from kirocrew_channel_slack.socket_feed import REPLAY_VIA, SocketFeed

#: The longest one ``events.poll`` to the gateway waits.
POLL_WAIT_S = 20
#: ``call(method, **body)``: one Web API call through the gateway's door.
Call = Callable[..., Awaitable[dict[str, Any]]]


class RelayFeed(SocketFeed):
    def __init__(
        self,
        call: Call,
        web: WebClient,
        bot_user: str,
        journal: Path | None,
        start_seq: int,
        log: Callable[..., None] = lambda event, /, **kw: None,
        team_id: str = "",
        admit: Callable[[bool], None] = lambda ok: None,
    ):
        super().__init__("", web, bot_user, journal, start_seq, log, 0, team_id)
        self.call = call
        #: Told True after each poll the gateway answered, False after each it did not.
        self.admit = admit
        self.cursor_file = journal.with_name(journal.name + ".relay") if journal else None
        #: The gateway's sequence number of the last envelope taken.
        self.cursor = 0
        if self.cursor_file and self.cursor_file.exists():
            try:
                self.cursor = int(json.loads(read_state(self.cursor_file))["cursor"])
            except (OSError, ValueError, KeyError, TypeError):
                self.log("relay_cursor_unreadable")

    def take_updates(self, updates: list[dict[str, Any]]) -> None:
        """Journal one page of the gateway's envelopes, then move the cursor past it."""
        last = self.cursor
        for u in updates:
            try:
                seq = int(u["update_id"])
                kind, body = str(u["kind"]), u["body"]
            except (KeyError, TypeError, ValueError):
                continue
            if seq <= self.cursor or not isinstance(body, dict):
                continue
            self.take_envelope(kind, body, "relay" if u.get("live") is True else REPLAY_VIA)
            last = max(last, seq)
        if last != self.cursor:
            if self.cursor_file:
                from kiro_crew.atomic_write import atomic_write

                atomic_write(self.cursor_file, json.dumps({"cursor": last}))
            self.cursor = last

    async def pump(self) -> None:
        """Take the gateway's envelopes for as long as the server runs."""
        admitted = False
        while True:
            try:
                # Until the gateway has answered, ask without a wait: the queue is
                # held on this answer, which is the workspace gate's verdict.
                wait = POLL_WAIT_S if admitted else 0
                r = await self.call("events.poll", offset=self.cursor + 1, timeout_s=wait)
            except Exception as exc:  # noqa: BLE001 - the gateway restarts; ask again
                # Refused (the gate has not passed, or said no) or no answer: not a yes.
                admitted = False
                self.admit(False)
                self.log("relay_poll_failed", error=type(exc).__name__)
                await anyio.sleep(1.0)
                continue
            admitted = True
            self.admit(True)
            updates = r.get("updates") or []
            if updates:
                try:
                    await anyio.to_thread.run_sync(self.take_updates, updates)
                except OSError as exc:
                    self.log("relay_take_failed", error=type(exc).__name__)
                    await anyio.sleep(1.0)
                    continue
