"""A fake Slack Web API on loopback, for tests and the end-to-end run. No real token.

Adapted from the channels-as-MCP experiment's ``fake_platforms.py``, without its
benchmark world: messages live in memory here.

    POST /api/<method>   Authorization: Bearer <token>; JSON or form body
        chat.postMessage, chat.update, reactions.add, conversations.history,
        conversations.replies, search.messages, events.poll (a stand-in for
        Socket Mode: real Slack has no cursor), files.getUploadURLExternal,
        files.completeUploadExternal, files.info
    GET  /api/users.conversations   the channels in ``FakeSlack.channels`` the bot is
        in, of the ``types`` asked for, ``limit`` at a time with a ``next_cursor``
    POST /upload/<id>   the upload URL files.getUploadURLExternal hands out (no token)
    GET  /files/<id>    a file's bytes; Bearer token required, like files.slack.com
    POST /human {conversation, user, text, thread?, files?: [{name, mimetype, content}],
                 channel_type?}  (channel_type: Slack's im, mpim, channel or group)
        -> posts as a person, with files attached
    GET  /log   -> every message and reaction, for assertions
    POST /click {conversation, message_id, user, action_id, stale?} -> a person presses a
        button on a message; it reaches events.poll as a ``kind: "interactive"``
        message row, the shape the Socket Mode receiver gives a button click
    GET  /log   -> every message, reaction and ephemeral post, for assertions
"""

from __future__ import annotations

import json
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

BOT_USER = "UBOT"
#: The workspace ``auth.test`` reports.
TEAM = "TFAKE"


def fake_request(base: str, path: str, body: dict[str, Any] | None = None) -> Any:
    """GET (no *body*) or POST JSON to a fake Slack on loopback; return the decoded JSON.

    Every call the end-to-end scripts make to a fake goes through here, so the one
    place that opens a URL refuses anything but ``http://127.0.0.1:<port>`` and a
    path from the fake's own routes.
    """
    parts = urllib.parse.urlsplit(base)
    if parts.scheme != "http" or parts.hostname != "127.0.0.1" or parts.path not in ("", "/"):
        raise ValueError(f"not a loopback fake Slack: {base!r}")
    if not path.startswith("/") or ".." in path:
        raise ValueError(f"not a fake Slack route: {path!r}")
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(
        base.rstrip("/") + path,
        data=data,
        method="GET" if body is None else "POST",
        headers={"Content-Type": "application/json"},
    )
    # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected -- scheme and host pinned to http://127.0.0.1 above, path checked
    with urllib.request.urlopen(req, timeout=10) as r:  # noqa: S310
        return json.loads(r.read())


class FakeSlack:
    def __init__(self, token: str):
        self.token = token
        self.cv = threading.Condition()
        self.messages: list[dict[str, Any]] = []
        self.reactions: list[dict[str, Any]] = []
        self.updates: list[dict[str, Any]] = []
        self.ephemeral: list[dict[str, Any]] = []
        self.sessions: list[dict[str, Any]] = []
        #: file id -> {id, name, mimetype, size, data (bytes), channel, thread_ts}
        self.files: dict[str, dict[str, Any]] = {}
        #: Each files.* call and each file fetch, for assertions (auth header kept as a bool).
        self.file_log: list[dict[str, Any]] = []
        #: files.info answers without ``shares`` this many times after an upload, as
        #: real Slack posts the message after files.completeUploadExternal answered.
        self.share_lag = 1
        self.base = ""
        #: What auth.test reports in x-oauth-scopes, as real Slack does.
        self.scopes = "chat:write,reactions:write,channels:history,assistant:write"
        #: The workspace's channels: {id, name, is_private, members: [user ids]}.
        self.channels: list[dict[str, Any]] = []
        #: method -> the Slack ``error`` it fails with, for a test to set.
        self.fail: dict[str, str] = {}
        #: Each Web API method asked, in order.
        self.calls: list[str] = []
        self._n = 0

    def _ts(self) -> str:
        self._n += 1
        return f"{int(time.time())}.{self._n:06d}"

    def add_file(self, name: str, mimetype: str, data: bytes) -> dict[str, Any]:
        fid = f"F{len(self.files) + 1:08d}"
        self.files[fid] = {
            "id": fid,
            "name": name,
            "mimetype": mimetype,
            "size": len(data),
            "data": data,
            "channel": None,
            "thread_ts": None,
        }
        return self.files[fid]

    def public(self, f: dict[str, Any]) -> dict[str, Any]:
        out = {k: v for k, v in f.items() if k not in ("data", "shares", "share_lag")}
        out["url_private_download"] = f"{self.base}/files/{f['id']}"
        return out

    def post(
        self,
        conversation: str,
        user: str,
        text: str,
        thread: str | None = None,
        files: list[dict[str, Any]] | None = None,
        channel_type: str = "",
    ) -> dict[str, Any]:
        attached = [self.public(f) for f in files or []]
        with self.cv:
            m = {
                "ts": self._ts(),
                "channel": conversation,
                "user": user,
                "text": text,
                "thread_ts": thread,
                "files": attached,
            }
            self.messages.append(m)
            if user != BOT_USER:
                self.updates.append(
                    {
                        "update_id": len(self.updates) + 1,
                        "message": {
                            "message_id": m["ts"],
                            "conversation": conversation,
                            "user": user,
                            "text": text,
                            "thread": thread,
                            "mentions_bot": f"<@{BOT_USER}>" in text,
                            "ts": time.time(),
                            "files": attached,
                            "channel_type": channel_type,
                        },
                    }
                )
            else:
                # Real Slack echoes the bot's own posts to the bot too.
                self.updates.append(
                    {
                        "update_id": len(self.updates) + 1,
                        "message": {
                            "message_id": m["ts"],
                            "user": user,
                            "conversation": conversation,
                            "text": text,
                        },
                    }
                )
            self.cv.notify_all()
            return m

    def click(
        self, conversation: str, message_id: str, user: str, action_id: str, stale: bool = False
    ) -> dict[str, Any]:
        """*stale*: the person presses the card as first posted, as a screen that has not
        redrawn the update yet still shows it."""
        with self.cv:
            for m in self.messages:
                if m["ts"] != message_id or m["channel"] != conversation:
                    continue
                buttons = [
                    e
                    for b in (m.get("posted_blocks") if stale else m.get("blocks")) or []
                    if b.get("type") == "actions"
                    for e in b.get("elements", [])
                ]
                hit = [e for e in buttons if e.get("action_id") == action_id]
                if not hit:
                    return {"ok": False, "error": "no_such_button"}
                self.updates.append(
                    {
                        "update_id": len(self.updates) + 1,
                        "message": {
                            "kind": "interactive",
                            "key": f"interactive:{self._ts()}:{user}",
                            "message_id": message_id,
                            "conversation": conversation,
                            "user": user,
                            "text": f"(button) {action_id} {hit[0].get('value', '')}".strip(),
                            "action_id": action_id,
                            "value": hit[0].get("value", ""),
                            "thread": m.get("thread_ts"),
                            "mentions_bot": False,
                            "ts": time.time(),
                        },
                    }
                )
                self.cv.notify_all()
                return {"ok": True}
            return {"ok": False, "error": "message_not_found"}

    def stop(self, conversation: str, user: str, thread: str) -> None:
        """A person pressed Stop on an agent session (agent_session_stopped)."""
        with self.cv:
            self.updates.append(
                {
                    "update_id": len(self.updates) + 1,
                    "message": {
                        "kind": "stop",
                        "key": f"stop:{conversation}:{thread}:{self._ts()}",
                        "message_id": thread,
                        "conversation": conversation,
                        "user": user,
                        "text": "(stop) the person pressed Stop",
                        "thread": thread,
                        "ts": time.time(),
                    },
                }
            )
            self.cv.notify_all()

    def poll(self, offset: int, timeout: float) -> list[dict[str, Any]]:
        end = time.time() + timeout
        with self.cv:
            while True:
                out = [u for u in self.updates if u["update_id"] >= offset]
                left = end - time.time()
                if out or left <= 0:
                    return out[:100]
                self.cv.wait(left)

    def _joined(self, a: dict[str, Any]) -> dict[str, Any]:
        # As real Slack: a private channel is a ``private_channel``, the rest public.
        types = set(str(a.get("types") or "public_channel").split(","))
        mine = [
            c
            for c in self.channels
            if BOT_USER in c.get("members", [])
            and ("private_channel" if c.get("is_private") else "public_channel") in types
        ]
        start = int(a.get("cursor") or 0)
        end = start + int(a.get("limit") or 100)
        page = [{k: v for k, v in c.items() if k != "members"} for c in mine[start:end]]
        return {
            "ok": True,
            "channels": page,
            "response_metadata": {"next_cursor": str(end) if end < len(mine) else ""},
        }

    def api(self, method: str, a: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(method)
        if method in self.fail:
            return {"ok": False, "error": self.fail[method]}
        if method == "users.conversations":
            return self._joined(a)
        if method == "chat.postMessage":
            m = self.post(a["channel"], BOT_USER, a["text"], a.get("thread_ts"))
            m["blocks"] = m["posted_blocks"] = a.get("blocks")
            return {"ok": True, "ts": m["ts"], "channel": m["channel"]}
        if method == "chat.update":
            for m in self.messages:
                if m["ts"] == a["ts"] and m["channel"] == a["channel"]:
                    if m["user"] != BOT_USER:
                        return {"ok": False, "error": "cant_update_message"}
                    # As real Slack: blocks sent replace the old ones; a text sent with
                    # no blocks drops them; neither keeps them.
                    if "blocks" in a:
                        m["blocks"] = a["blocks"]
                    elif "text" in a:
                        m["blocks"] = None
                    m["text"] = a.get("text", m["text"])
                    return {"ok": True, "ts": m["ts"]}
            return {"ok": False, "error": "message_not_found"}
        if method == "reactions.add":
            if not any(
                m["ts"] == a["timestamp"] and m["channel"] == a["channel"] for m in self.messages
            ):
                return {"ok": False, "error": "message_not_found"}
            self.reactions.append(
                {"channel": a["channel"], "ts": a["timestamp"], "name": a["name"]}
            )
            return {"ok": True}
        if method == "conversations.history":
            top = [m for m in self.messages if m["channel"] == a["channel"] and not m["thread_ts"]]
            return {"ok": True, "messages": list(reversed(top))[: int(a.get("limit", 20))]}
        if method == "conversations.replies":
            ts = a["ts"]
            msgs = [
                m
                for m in self.messages
                if m["channel"] == a["channel"] and (m["ts"] == ts or m["thread_ts"] == ts)
            ]
            return {"ok": True, "messages": msgs[: int(a.get("limit", 50))]}
        if method == "search.messages":
            q = str(a.get("query", "")).lower()
            hits = [m for m in self.messages if q and q in m["text"].lower()]
            return {"ok": True, "messages": {"matches": hits[: int(a.get("count", 20))]}}
        if method == "chat.postEphemeral":
            self.ephemeral.append(
                {k: a[k] for k in ("channel", "user", "text", "thread_ts") if k in a}
            )
            return {"ok": True}
        if method == "auth.test":
            return {"ok": True, "user_id": BOT_USER, "team_id": TEAM}
        if method in ("agents.sessions.setStatus", "agents.sessions.rename"):
            self.sessions.append({"method": method, **a})
            return {"ok": True}
        if method == "files.getUploadURLExternal":
            f = self.add_file(a["filename"], "application/octet-stream", b"")
            f["length"] = int(a["length"])
            self.file_log.append(
                {"method": method, "filename": a["filename"], "length": f["length"]}
            )
            return {"ok": True, "file_id": f["id"], "upload_url": f"{self.base}/upload/{f['id']}"}
        if method == "files.completeUploadExternal":
            # As real Slack: it takes other blocks here, but fails on a markdown one.
            if '"markdown"' in str(a.get("blocks") or ""):
                return {"ok": False, "error": "internal_error"}
            done = []
            for item in json.loads(a["files"]):
                held = self.files.get(item["id"])
                if held is None or held["size"] != held.get("length"):
                    return {"ok": False, "error": "upload_incomplete"}
                held.update(
                    channel=a.get("channel_id"),
                    thread_ts=a.get("thread_ts"),
                    title=item.get("title"),
                )
                done.append(self.public(held))
            self.file_log.append(
                {
                    "method": method,
                    "channel": a.get("channel_id"),
                    "thread_ts": a.get("thread_ts"),
                    "files": [d["id"] for d in done],
                }
            )
            with self.cv:
                ts, conv = self._ts(), str(a.get("channel_id"))
                row = {"ts": ts}
                if a.get("thread_ts"):
                    row["thread_ts"] = a["thread_ts"]
                kind = "public" if conv.startswith("C") else "private"
                for d in done:
                    self.files[d["id"]].update(
                        shares={kind: {conv: [row]}}, share_lag=self.share_lag
                    )
                self.messages.append(
                    {
                        "ts": ts,
                        "channel": a.get("channel_id"),
                        "user": BOT_USER,
                        "text": a.get("initial_comment") or "",
                        "thread_ts": a.get("thread_ts"),
                        "files": done,
                    }
                )
            return {"ok": True, "files": done}
        if method == "files.info":
            held = self.files.get(a.get("file", ""))
            if held is None:
                return {"ok": False, "error": "file_not_found"}
            info = self.public(held)
            if "shares" in held:
                if held["share_lag"] <= 0:
                    info["shares"] = held["shares"]
                held["share_lag"] -= 1
            return {"ok": True, "file": info}
        if method == "events.poll":
            return {
                "ok": True,
                "updates": self.poll(int(a.get("offset", 1)), float(a.get("timeout_s", 20))),
            }
        return {"ok": False, "error": "unknown_method"}


def serve(fake: FakeSlack, port: int = 0) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args: Any) -> None:
            pass

        def _json(self, obj: Any) -> None:
            body = json.dumps(obj).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("x-oauth-scopes", fake.scopes)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802 - http.server API
            if self.path.startswith("/files/"):
                f = fake.files.get(self.path[len("/files/") :])
                authed = self.headers.get("Authorization") == f"Bearer {fake.token}"
                fake.file_log.append({"method": "GET /files", "path": self.path, "authed": authed})
                if f is None or not authed:
                    self.send_response(404 if authed else 403)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", f["mimetype"])
                self.send_header("Content-Length", str(len(f["data"])))
                self.end_headers()
                self.wfile.write(f["data"])
                return
            if self.path == "/log":
                return self._json(
                    {
                        "messages": fake.messages,
                        "reactions": fake.reactions,
                        "ephemeral": fake.ephemeral,
                        "sessions": fake.sessions,
                        "file_log": fake.file_log,
                        "files": {
                            k: {**fake.public(v), "data_hex_head": v["data"][:16].hex()}
                            for k, v in fake.files.items()
                        },
                    }
                )
            if self.path.startswith("/api/"):
                # A read slack_sdk sends as a GET, its arguments in the query.
                method, _, query = self.path[len("/api/") :].partition("?")
                if self.headers.get("Authorization") != f"Bearer {fake.token}":
                    return self._json({"ok": False, "error": "invalid_auth"})
                return self._json(fake.api(method, dict(urllib.parse.parse_qsl(query))))
            self._json({"ok": False, "error": "not_found"})

        def do_POST(self) -> None:  # noqa: N802 - http.server API
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0)
            if self.path.startswith("/upload/"):
                f = fake.files.get(self.path[len("/upload/") :])
                if f is None:
                    return self._json({"ok": False, "error": "no_such_upload"})
                f["data"], f["size"] = raw, len(raw)
                fake.file_log.append(
                    {
                        "method": "POST /upload",
                        "bytes": len(raw),
                        "authed": "Authorization" in self.headers,
                    }
                )
                return self._json({"ok": True})
            if self.headers.get("Content-Type", "").startswith("application/x-www-form-urlencoded"):
                body: dict[str, Any] = dict(urllib.parse.parse_qsl(raw.decode()))
            else:
                body = json.loads(raw or b"{}")
            if self.path == "/stop":
                fake.stop(body["conversation"], body["user"], body["thread"])
                return self._json({"ok": True})
            if self.path == "/human":
                attached = [
                    fake.add_file(f["name"], f["mimetype"], f["content"].encode())
                    for f in body.get("files") or []
                ]
                m = fake.post(
                    body["conversation"],
                    body["user"],
                    body["text"],
                    body.get("thread"),
                    attached,
                    str(body.get("channel_type") or ""),
                )
                return self._json({k: v for k, v in m.items()})
            if self.path == "/click":
                return self._json(
                    fake.click(
                        body["conversation"],
                        body["message_id"],
                        body["user"],
                        body["action_id"],
                        bool(body.get("stale")),
                    )
                )
            if self.path.startswith("/api/"):
                if self.headers.get("Authorization") != f"Bearer {fake.token}":
                    return self._json({"ok": False, "error": "invalid_auth"})
                return self._json(fake.api(self.path[len("/api/") :], body))
            self._json({"ok": False, "error": "not_found"})

    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    srv.daemon_threads = True
    fake.base = f"http://127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
