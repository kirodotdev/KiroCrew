"""A fake Slack workspace with several bot apps, for the two-bot end-to-end run.

Each app has its own bot token and bot user id, and the Web API picks the app
by the bearer token, as real Slack does. Each app has its own update stream
(the ``events.poll`` stand-in for Socket Mode) holding only what Slack would
send that app:

* a DM (``D…``) belongs to one app; only that app gets its messages and only
  that app may post or read there;
* a channel goes to the apps that are members. An app subscribed to
  ``app_mention`` gets a channel message only when it names that app's bot
  user; an app subscribed to ``message.channels`` gets every channel message,
  its own posts included.

    POST /api/<method>   Authorization: Bearer <app token>
    POST /human {conversation, user, text, thread?}
    GET  /log
"""

from __future__ import annotations

import json
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

MENTIONS = "app_mention"
ALL_CHANNEL = "message.channels"


@dataclass
class App:
    name: str
    token: str
    user_id: str
    subscribe: str = MENTIONS
    updates: list[dict[str, Any]] = field(default_factory=list)


class FakeWorkspace:
    def __init__(self, apps: list[App], channels: dict[str, set[str]], dms: dict[str, str]):
        """*channels*: channel id -> member app names; *dms*: DM id -> the one app's name."""
        self.apps = {a.name: a for a in apps}
        self.by_token = {a.token: a for a in apps}
        self.channels = channels
        self.dms = dms
        self.cv = threading.Condition()
        self.messages: list[dict[str, Any]] = []
        self.reactions: list[dict[str, Any]] = []
        self._n = 0

    def _ts(self) -> str:
        self._n += 1
        return f"{int(time.time())}.{self._n:06d}"

    def _can_see(self, app: App, conversation: str) -> bool:
        if conversation in self.dms:
            return self.dms[conversation] == app.name
        return app.name in self.channels.get(conversation, set())

    def _gets(self, app: App, conversation: str, user: str, text: str) -> bool:
        if not self._can_see(app, conversation):
            return False
        if conversation in self.dms:
            return True
        if app.subscribe == ALL_CHANNEL:
            return True
        return user != app.user_id and f"<@{app.user_id}>" in text

    def post(
        self, conversation: str, user: str, text: str, thread: str | None = None
    ) -> dict[str, Any]:
        with self.cv:
            m = {
                "ts": self._ts(),
                "channel": conversation,
                "user": user,
                "text": text,
                "thread_ts": thread,
            }
            self.messages.append(m)
            for app in self.apps.values():
                if not self._gets(app, conversation, user, text):
                    continue
                app.updates.append(
                    {
                        "update_id": len(app.updates) + 1,
                        "message": {
                            "message_id": m["ts"],
                            "conversation": conversation,
                            "user": user,
                            "text": text,
                            "thread": thread,
                            "mentions_bot": f"<@{app.user_id}>" in text,
                            "ts": time.time(),
                        },
                    }
                )
            self.cv.notify_all()
            return m

    def poll(self, app: App, offset: int, timeout: float) -> list[dict[str, Any]]:
        end = time.time() + timeout
        with self.cv:
            while True:
                out = [u for u in app.updates if u["update_id"] >= offset]
                left = end - time.time()
                if out or left <= 0:
                    return out[:100]
                self.cv.wait(left)

    def api(self, app: App, method: str, a: dict[str, Any]) -> dict[str, Any]:
        conv = str(a.get("channel", ""))
        if method in (
            "chat.postMessage",
            "chat.update",
            "reactions.add",
            "conversations.history",
            "conversations.replies",
        ) and not self._can_see(app, conv):
            return {"ok": False, "error": "channel_not_found"}
        if method == "auth.test":
            # Each server asks who it is on start, as it does on real Slack.
            return {"ok": True, "user_id": app.user_id}
        if method == "chat.postMessage":
            m = self.post(conv, app.user_id, a["text"], a.get("thread_ts"))
            return {"ok": True, "ts": m["ts"], "channel": conv}
        if method == "chat.update":
            for m in self.messages:
                if m["ts"] == a["ts"] and m["channel"] == conv:
                    if m["user"] != app.user_id:
                        return {"ok": False, "error": "cant_update_message"}
                    m["text"] = a["text"]
                    return {"ok": True, "ts": m["ts"]}
            return {"ok": False, "error": "message_not_found"}
        if method == "reactions.add":
            self.reactions.append(
                {"channel": conv, "ts": a["timestamp"], "name": a["name"], "user": app.user_id}
            )
            return {"ok": True}
        if method == "conversations.history":
            top = [m for m in self.messages if m["channel"] == conv and not m["thread_ts"]]
            return {"ok": True, "messages": list(reversed(top))[: int(a.get("limit", 20))]}
        if method == "conversations.replies":
            ts = a["ts"]
            msgs = [
                m
                for m in self.messages
                if m["channel"] == conv and (m["ts"] == ts or m["thread_ts"] == ts)
            ]
            return {"ok": True, "messages": msgs[: int(a.get("limit", 50))]}
        if method == "search.messages":
            q = str(a.get("query", "")).lower()
            hits = [
                m
                for m in self.messages
                if q and q in m["text"].lower() and self._can_see(app, m["channel"])
            ]
            return {"ok": True, "messages": {"matches": hits[: int(a.get("count", 20))]}}
        if method == "events.poll":
            return {
                "ok": True,
                "updates": self.poll(app, int(a.get("offset", 1)), float(a.get("timeout_s", 20))),
            }
        return {"ok": False, "error": "unknown_method"}


def serve(ws: FakeWorkspace, port: int = 0) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args: Any) -> None:
            pass

        def _json(self, obj: Any) -> None:
            body = json.dumps(obj).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            # What auth.test reports in x-oauth-scopes on real Slack: the same scopes as
            # fake_slack.py, so each bot lists the same tools (BOT_TOOLS).
            self.send_header(
                "x-oauth-scopes", "chat:write,reactions:write,channels:history,assistant:write"
            )
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802 - http.server API
            if self.path == "/log":
                return self._json({"messages": ws.messages, "reactions": ws.reactions})
            self._json({"ok": False, "error": "not_found"})

        def do_POST(self) -> None:  # noqa: N802 - http.server API
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0)
            if self.headers.get("Content-Type", "").startswith("application/x-www-form-urlencoded"):
                body: dict[str, Any] = dict(urllib.parse.parse_qsl(raw.decode()))
            else:
                body = json.loads(raw or b"{}")
            if self.path == "/human":
                return self._json(
                    ws.post(body["conversation"], body["user"], body["text"], body.get("thread"))
                )
            if self.path.startswith("/api/"):
                auth = self.headers.get("Authorization", "").removeprefix("Bearer ")
                app = ws.by_token.get(auth)
                if app is None:
                    return self._json({"ok": False, "error": "invalid_auth"})
                return self._json(ws.api(app, self.path[len("/api/") :], body))
            self._json({"ok": False, "error": "not_found"})

    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
