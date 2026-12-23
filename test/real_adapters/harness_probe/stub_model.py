"""A fake model on ``127.0.0.1:<ephemeral>``: no credential, no network.

It speaks just enough of three wire APIs to finish one text turn:

* ``POST .../responses`` -- OpenAI Responses (codex), streamed;
* ``POST .../chat/completions`` -- OpenAI chat completions, streamed or not;
* ``POST .../messages`` -- Anthropic Messages (claude), streamed;
* ``GET`` anything -- a one-model list.

Every POST is recorded as ``{path, bytes, tools: {name: bytes}, ids}``, so the size
of the tool specs a harness sends on a request is observable. Bodies are not kept;
``ids`` are the ``SMOKE-ID-<n>`` tags the request's conversation carries, which is
how the smoke scenarios see whether a resumed session sent its history.

One scripted reply, for ``harness_smoke.py``: when the newest prompt in the
conversation carries ``SMOKE-TOOL[<command>]``, the request offers a shell tool, and
no tool result has come back since that prompt, the reply is ONE call of that shell
tool running ``<command>``. ``SMOKE-MCP[<tool>]`` (``permission_probe.py``) instead gets
ONE call of ``<tool>`` with no arguments, whether the request lists it or defers it
behind a tool search; a request that lists one tool ending in ``<tool>``
(``note__note_ok``, ``shared_sessions.py``) gets that one. Every other request gets the text reply, so the probe's
"Say hi." turn and a harness's side requests (titles, summaries) are unchanged.
"""

from __future__ import annotations

import json
import re
import socketserver
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOG: list[dict] = []
_LOCK = threading.Lock()

_TOOL_MARK = "SMOKE-TOOL["
_MCP_MARK = "SMOKE-MCP["
_ID_MARK = re.compile(r"SMOKE-ID-\d+")
#: Each harness's own shell tool, by the name it offers the model. Matched exactly:
#: a harness that renames its shell tool reds the smoke's tool scenarios, which is
#: the drift they exist to show.
SHELL_TOOLS = ("Bash", "bash", "shell", "exec_command", "developer__shell", "run_shell_command")


def _tools(body: dict) -> dict[str, int]:
    sizes: dict[str, int] = {}
    for tool in body.get("tools") or []:
        if not isinstance(tool, dict):
            continue
        name = tool.get("name") or (tool.get("function") or {}).get("name") or tool.get("type")
        sizes[str(name)] = len(json.dumps(tool))
    return sizes


def _texts(content) -> list[str]:
    if isinstance(content, str):
        return [content]
    out = []
    for part in content if isinstance(content, list) else []:
        if isinstance(part, dict) and isinstance(part.get("text"), str):
            out.append(part["text"])
    return out


def _conversation(body: dict) -> list[tuple[str, str]]:
    """The request's conversation as ``(kind, text)``: ``user`` text or a tool ``result``.

    One reading for the three wires: Anthropic ``messages`` (a ``tool_result`` block
    in a user message), chat ``messages`` (a ``tool`` role) and Responses ``input``
    (a ``function_call_output`` item)."""
    out: list[tuple[str, str]] = []
    for item in (body.get("messages") or []) + (body.get("input") or []):
        if not isinstance(item, dict):
            continue
        if item.get("type") in ("function_call_output", "custom_tool_call_output"):
            out.append(("result", ""))
            continue
        role = item.get("role")
        if role == "tool":
            out.append(("result", ""))
            continue
        if role != "user":
            continue
        content = item.get("content")
        if isinstance(content, list) and any(
            isinstance(part, dict) and part.get("type") == "tool_result" for part in content
        ):
            out.append(("result", ""))
        out.extend(("user", text) for text in _texts(content))
    return out


def _shell_tool(body: dict) -> tuple[str, dict] | None:
    """The first of ``SHELL_TOOLS`` the request offers, with its parameter schema."""
    offered = {}
    for tool in body.get("tools") or []:
        if not isinstance(tool, dict):
            continue
        fn = tool.get("function") if isinstance(tool.get("function"), dict) else tool
        name = fn.get("name")
        if isinstance(name, str):
            offered[name] = fn.get("input_schema") or fn.get("parameters") or {}
    for name in SHELL_TOOLS:
        if name in offered:
            return name, offered[name]
    return None


def _listed(body: dict, tool: str) -> tuple[str, str | None]:
    """The listed name ending in *tool*, and the namespace codex lists it under.

    *tool* itself with no namespace when the request lists none, or more than one."""
    found = []
    for entry in body.get("tools") or []:
        if not isinstance(entry, dict):
            continue
        nested = entry.get("tools")
        for item in nested if isinstance(nested, list) else [entry]:
            fn = item.get("function") if isinstance(item, dict) else None
            name = (fn if isinstance(fn, dict) else item).get("name")
            if isinstance(name, str) and name.endswith(tool):
                found.append((name, entry.get("name") if isinstance(nested, list) else None))
    return found[0] if len(found) == 1 else (tool, None)


def _shell_args(schema: dict, command: str) -> dict:
    """Arguments for a shell tool from its own schema: ``command`` as the type the
    schema names (codex's is an argv), ``cmd`` where that is the field, and a
    placeholder for any other required string (opencode requires a description)."""
    props = schema.get("properties") or {}
    args: dict = {}
    if "command" in props:
        kind = props["command"].get("type")
        args["command"] = ["bash", "-lc", command] if kind == "array" else command
    elif "cmd" in props:
        args["cmd"] = command
    else:
        args["command"] = command
    for name in schema.get("required") or []:
        if name not in args and (props.get(name) or {}).get("type") == "string":
            args[name] = "smoke"
    return args


def scripted_call(body: dict) -> tuple[str, dict] | None:
    """``(tool name, arguments)`` when this request is due the scripted tool call."""
    convo = _conversation(body)
    for index in range(len(convo) - 1, -1, -1):
        kind, text = convo[index]
        if kind == "user" and "SMOKE-" in text:
            mcp, command = _marked(text, _MCP_MARK), _marked(text, _TOOL_MARK)
            if not (mcp or command) or any(k == "result" for k, _ in convo[index + 1 :]):
                return None
            tool = _shell_tool(body)
            if tool is None:
                return None
            if mcp:
                return _listed(body, mcp)[0], {}
            return tool[0], _shell_args(tool[1], command)
    return None


def _marked(text: str, mark: str) -> str:
    """What the first *mark* (``SMOKE-TOOL[``, ``SMOKE-MCP[``) holds, up to the next ``]``.

    Two ``find`` calls, not a regex, so a prompt the harness relays cannot make the
    parse run slower than linear in its length."""
    start = text.find(mark)
    if start < 0:
        return ""
    start += len(mark)
    end = text.find("]", start)
    return text[start:end] if end > start else ""


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self):
        # Skips HTTPServer's getfqdn(), a resolver call this loopback server never needs.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "127.0.0.1", self.server_address[1]


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, ctype: str, payload: bytes):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):  # noqa: N802
        models = {"object": "list", "data": [{"id": "stub-model", "object": "model"}], "models": []}
        self._send("application/json", json.dumps(models).encode())

    def do_POST(self):  # noqa: N802
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            body = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            body = {}
        call = scripted_call(body)
        ids = sorted(set(_ID_MARK.findall(" ".join(t for _, t in _conversation(body)))))
        with _LOCK:
            LOG.append(
                {
                    "path": self.path,
                    "bytes": len(raw),
                    "tools": _tools(body),
                    "ids": ids,
                    "call": call[0] if call else None,
                }
            )
            n = len(LOG)
        path = self.path.split("?")[0]
        if path.endswith("/responses"):
            return self._responses(n, call, _listed(body, call[0])[1] if call else None)
        if path.endswith("/messages"):
            return self._anthropic(n, body, call)
        return self._chat(n, body, call)

    def _sse(self, events: list[tuple[str | None, dict | str]]):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for event, data in events:
            text = data if isinstance(data, str) else json.dumps(data)
            if event:
                self.wfile.write(f"event: {event}\n".encode())
            self.wfile.write(f"data: {text}\n\n".encode())
        self.wfile.flush()

    def _responses(
        self, n: int, call: tuple[str, dict] | None = None, namespace: str | None = None
    ):
        usage = {
            "input_tokens": 100,
            "input_tokens_details": None,
            "output_tokens": 5,
            "output_tokens_details": None,
            "total_tokens": 105,
        }
        message = {
            "type": "message",
            "role": "assistant",
            "id": f"msg_{n}",
            "content": [{"type": "output_text", "text": "STUB-OK"}],
        }
        if call:
            message = {
                "type": "function_call",
                "id": f"fc_{n}",
                "call_id": f"call_stub_{n}",
                "name": call[0],
                "arguments": json.dumps(call[1]),
                "status": "completed",
                **({"namespace": namespace} if namespace else {}),
            }
        self._sse(
            [
                ("response.created", {"type": "response.created", "response": {"id": f"r{n}"}}),
                (
                    "response.output_item.done",
                    {"type": "response.output_item.done", "item": message},
                ),
                (
                    "response.completed",
                    {"type": "response.completed", "response": {"id": f"r{n}", "usage": usage}},
                ),
            ]
        )

    def _chat(self, n: int, body: dict, call: tuple[str, dict] | None = None):
        usage = {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}
        tool_calls = None
        if call:
            function = {"name": call[0], "arguments": json.dumps(call[1])}
            tool_calls = [
                {"index": 0, "id": f"call_stub_{n}", "type": "function", "function": function}
            ]
        finish = "tool_calls" if tool_calls else "stop"
        if not body.get("stream"):
            message = {"role": "assistant", "content": "STUB-OK"}
            if tool_calls:
                message = {"role": "assistant", "content": None, "tool_calls": tool_calls}
            reply = {
                "id": f"c{n}",
                "object": "chat.completion",
                "created": 0,
                "model": "stub-model",
                "choices": [
                    {
                        "index": 0,
                        "message": message,
                        "finish_reason": finish,
                    }
                ],
                "usage": usage,
            }
            return self._send("application/json", json.dumps(reply).encode())
        base = {
            "id": f"c{n}",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": "stub-model",
        }
        first = {"index": 0, "delta": {"role": "assistant", "content": "STUB-OK"}}
        if tool_calls:
            first = {"index": 0, "delta": {"role": "assistant", "tool_calls": tool_calls}}
        self._sse(
            [
                (None, {**base, "choices": [first]}),
                (None, {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]}),
                (None, {**base, "choices": [], "usage": usage}),
                (None, "[DONE]"),
            ]
        )

    def _anthropic(self, n: int, body: dict, call: tuple[str, dict] | None = None):
        message = {
            "id": f"msg_{n}",
            "type": "message",
            "role": "assistant",
            "model": body.get("model") or "stub-model",
            "content": [],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 1},
        }
        block = {"type": "text", "text": ""}
        delta = {"type": "text_delta", "text": "STUB-OK"}
        stop = {"stop_reason": "end_turn", "stop_sequence": None}
        if call:
            block = {"type": "tool_use", "id": f"toolu_stub_{n:03d}", "name": call[0], "input": {}}
            delta = {"type": "input_json_delta", "partial_json": json.dumps(call[1])}
            stop = {"stop_reason": "tool_use", "stop_sequence": None}
        self._sse(
            [
                ("message_start", {"type": "message_start", "message": message}),
                (
                    "content_block_start",
                    {"type": "content_block_start", "index": 0, "content_block": block},
                ),
                (
                    "content_block_delta",
                    {"type": "content_block_delta", "index": 0, "delta": delta},
                ),
                ("content_block_stop", {"type": "content_block_stop", "index": 0}),
                (
                    "message_delta",
                    {"type": "message_delta", "delta": stop, "usage": {"output_tokens": 2}},
                ),
                ("message_stop", {"type": "message_stop"}),
            ]
        )


def start() -> int:
    """Serve on an ephemeral loopback port, in a daemon thread; return the port."""
    server = _Server(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server.server_address[1]
