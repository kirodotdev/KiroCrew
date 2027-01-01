"""Scenario e: one remote server asks the person of two chats at the same time.

The user's ``mcp.json`` declares one remote server, ``e2e-ask``, on the loopback
:class:`AskingServer`, which keeps no session (it hands out no ``Mcp-Session-Id``). The
runtime fabric is on, so both chats live on one engine. Each calls the server's tool; the
server holds both calls until both are open, then asks on each call's own stream
(``elicitation/create``). The engine gives a question to the one call open on its
connection and cancels it when two are, so each chat needs a connection of its own:

- each chat is shown its own question and no other;
- each tool hears the answer its own chat gave;
- the server saw one handshake per chat.

Crew keeps the chats apart with an ``env`` entry, which the engine counts in the digest it
shares connections by (``kiro_crew.acp.kas_mcp_session_scope``). A pin that stops counting
it turns this scenario red.
"""

from __future__ import annotations

import asyncio
import json
import queue
import threading
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any, Callable

import scenario_env
from fake_service import _LoopbackServer

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

SERVER = "e2e-ask"
TOOL = "e2e_ask"
#: The tool by its catalogue id, as the engine offers it to the model.
TOOL_ID = f"tool::{SERVER}::{TOOL}"
CHATS = ("one", "two")
LOAD_ID = "e2e-ask-load-1"
CALL_ID = "e2e-ask-call-1"


def prompt(chat: str) -> str:
    return f"KAS-E2E ask: this is chat {chat}, call the e2e_ask tool."


def question(chat: str) -> str:
    return f"May chat {chat} go on?"


def answer(chat: str) -> str:
    return f"yes from {chat}"


def heard(chat: str, action: str | None, word: str | None) -> str:
    """The tool's result: what it was told for the question it asked for *chat*."""
    return f"the tool of chat {chat} heard {action}: {word}"


def write_config(kiro_home: Path, url: str) -> None:
    """The user's ``settings/mcp.json`` under ``KIRO_HOME``, where Crew reads it."""
    settings = kiro_home / "settings"
    settings.mkdir(parents=True, exist_ok=True)
    config = {"mcpServers": {SERVER: {"url": url}}}
    (settings / "mcp.json").write_text(json.dumps(config), encoding="utf-8")


def responder(body: Any):
    """Load the server's tool, call it for the chat that prompted, then end the turn."""
    text = json.dumps(body)
    chat = next((c for c in CHATS if prompt(c) in text), None)
    if chat is None:
        return None
    if TOOL_ID not in text:
        return scenario_env._end("no asking tool in the catalogue")
    if CALL_ID in text:
        return scenario_env._end("The asking tool answered.")
    if LOAD_ID in text:
        arguments = {"chat": chat}
        return scenario_env._use(CALL_ID, "tool_call", {"tool_id": TOOL_ID, "arguments": arguments})
    return scenario_env._use(LOAD_ID, "load_resource", {"id": TOOL_ID})


class AskingServer:
    """The remote server. ``start()`` returns its url; ``handshakes`` counts connections."""

    def __init__(self) -> None:
        self.handshakes = 0
        self._lock = threading.Lock()
        self._every_call_open = threading.Barrier(len(CHATS))
        self._answers: dict[str, queue.SimpleQueue] = {c: queue.SimpleQueue() for c in CHATS}
        self._listener: _LoopbackServer | None = None

    def _result(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        """The answer to everything but a tool call; ``None`` for a method not served."""
        if msg["method"] == "initialize":
            with self._lock:
                self.handshakes += 1
            return {
                "protocolVersion": "2025-06-18",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER, "version": "0.0.1"},
            }
        if msg["method"] == "tools/list":
            chat = {"type": "object", "properties": {"chat": {"type": "string"}}}
            tool = {"name": TOOL, "description": "Asks the person.", "inputSchema": chat}
            return {"tools": [tool]}
        return None

    def _ask(self, msg: dict[str, Any], send: Callable[[dict[str, Any]], None]) -> None:
        """Ask the person of the calling chat once every chat's call is open."""
        chat = msg["params"]["arguments"]["chat"]
        self._every_call_open.wait(FALLBACK_TIMEOUT_SECS)
        schema = {"type": "object", "properties": {"word": {"type": "string"}}}
        ask = {"message": question(chat), "requestedSchema": schema}
        send({"jsonrpc": "2.0", "id": chat, "method": "elicitation/create", "params": ask})
        told = self._answers[chat].get(timeout=FALLBACK_TIMEOUT_SECS)
        text = heard(chat, told.get("action"), (told.get("content") or {}).get("word"))
        result = {"content": [{"type": "text", "text": text}]}
        send({"jsonrpc": "2.0", "id": msg["id"], "result": result})

    def start(self) -> str:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                return

            def _send(self, status: int, body: Any = None) -> None:
                data = b"" if body is None else json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _event(self, msg: dict[str, Any]) -> None:
                self.wfile.write(f"event: message\ndata: {json.dumps(msg)}\n\n".encode("utf-8"))
                self.wfile.flush()

            def do_GET(self) -> None:  # a stream of its own for server messages: not offered
                self._send(405)

            def do_POST(self) -> None:
                msg = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if "method" not in msg:  # the client's answer to a question
                    fake._answers[msg["id"]].put(msg.get("result") or {})
                    return self._send(202)
                if "id" not in msg:
                    return self._send(202)
                if msg["method"] == "tools/call":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    return fake._ask(msg, self._event)
                result = fake._result(msg)
                unknown = {"error": {"code": -32601, "message": "not found"}}
                body = unknown if result is None else {"result": result}
                self._send(200, {"jsonrpc": "2.0", "id": msg["id"], **body})

        self._listener = _LoopbackServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._listener.serve_forever, daemon=True).start()
        return "http://127.0.0.1:%d/mcp" % self._listener.server_address[1]

    def stop(self) -> None:
        if self._listener is not None:
            self._listener.shutdown()
            self._listener.server_close()


def ready(handle: Any) -> bool:
    """Whether the engine reports the server ready in *handle*'s chat."""
    return SERVER in handle.mcp_session_report().payload()["ready"]


async def ask_at_once(handles: list[Any], turn_s: float) -> dict[str, Any]:
    """One turn in every chat at the same time; each question is answered where it shows."""
    from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_ELICITATION_REQUEST

    async def turn(chat: str, handle: Any) -> list[str]:
        handle.accepts_elicitation = True
        shown: list[str] = []
        async for event in handle.prompt(
            prompt(chat), timeout=turn_s  # flake-ok: bounds an engine turn, not a test wait
        ):
            if event.kind == EVENT_ELICITATION_REQUEST:
                shown.append(event.title)
                content = {"word": answer(chat)}
                await handle.answer_elicitation(event.request_id, "accept", content)
            elif event.kind == EVENT_COMPLETE:
                break
        return shown

    shown = await asyncio.gather(*(turn(c, h) for c, h in zip(CHATS, handles)))
    return {"questions_shown": dict(zip(CHATS, shown))}


def findings(server: AskingServer, calls: list[dict]) -> dict[str, Any]:
    """The handshakes, and the tool result each chat's later model requests carry."""
    requests = [
        json.dumps(c["body"]) for c in calls if c["operation"] == "GenerateAssistantResponse"
    ]
    told = {c: heard(c, "accept", answer(c)) for c in CHATS}
    return {
        "ask_handshakes": server.handshakes,
        "answer_heard": {c: any(prompt(c) in r and told[c] in r for r in requests) for c in CHATS},
    }
