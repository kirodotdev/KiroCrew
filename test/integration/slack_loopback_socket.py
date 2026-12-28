"""The fake Slack (``scripts/channel_slack/fake_slack.py``) plus a loopback Socket Mode.

``apps.connections.open`` answers with a ``ws://127.0.0.1`` URL; the websocket there
says ``hello`` and sends each message a person posts as an ``events_api`` envelope, the
way Slack's Socket Mode does.
"""

from __future__ import annotations

import itertools
import json
import threading
from typing import Any

from fake_slack import TEAM, FakeSlack
from websockets.sync.server import ServerConnection, serve


class SocketSlack(FakeSlack):
    def __init__(self, token: str) -> None:
        super().__init__(token)
        self._peers: list[ServerConnection] = []
        self._ids = itertools.count(1)
        self._ws = serve(self._session, "127.0.0.1", 0)
        self.ws_url = f"ws://127.0.0.1:{self._ws.socket.getsockname()[1]}/link"
        threading.Thread(target=self._ws.serve_forever, daemon=True).start()

    def connected(self) -> bool:
        return bool(self._peers)

    def _session(self, ws: ServerConnection) -> None:
        ws.send(json.dumps({"type": "hello", "num_connections": 1}))
        self._peers.append(ws)
        try:
            for _ack in ws:  # the feed acks each envelope; nothing to do with it
                pass
        finally:
            self._peers.remove(ws)

    def api(self, method: str, a: dict[str, Any]) -> dict[str, Any]:
        if method == "apps.connections.open":
            return {"ok": True, "url": self.ws_url}
        return super().api(method, a)

    def say(self, conversation: str, user: str, text: str) -> dict[str, Any]:
        """A person posts: the message is stored, then pushed to each open socket."""
        m = self.post(conversation, user, text)
        event = {
            "type": "message",
            "channel": conversation,
            "channel_type": "channel",
            "user": user,
            "text": text,
            "ts": m["ts"],
            "team": TEAM,
        }
        envelope = {
            "envelope_id": f"env-{next(self._ids)}",
            "type": "events_api",
            "accepts_response_payload": False,
            "payload": {"team_id": TEAM, "type": "event_callback", "event": event},
        }
        for ws in list(self._peers):
            ws.send(json.dumps(envelope))
        return m

    def shutdown(self) -> None:
        self._ws.shutdown()
