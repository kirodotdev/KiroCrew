#!/usr/bin/env python3
"""The stand-in model for ``test_channel_reply_grant_boot.py``: the packaged fake ACP
backend, plus one turn.

On a prompt with a channel message and ``REPLYPROBE`` it asks the host's permission,
as a model does, for ``send_message`` into the message's own conversation and then
into ``$PROBE_OTHER``, each through the facade the session MOUNTED under the server's
name (found in what session/new sent) and with that MCP identity in the tool_call
``_meta``. Only an allowed call is made, over stdio to that facade. Every step is a JSON
line in ``$PROBE_LOG``.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from typing import Any

from kiro_crew.testing import fake_acp_backend as fab

_HEADER = re.compile(r"\[Channel message, [^\]]+\] \[([^:\]]+):([^\]\s]+)")
_ids = iter(range(9000, 10000))


def log(step: str, **fields: Any) -> None:
    with open(os.environ["PROBE_LOG"], "a", encoding="utf-8") as f:
        f.write(json.dumps({"step": step, **fields}) + "\n")


def _mounted(session_id: str, alias: str) -> dict[str, Any] | None:
    servers, _cwd = fab._SESSIONS.get(session_id, ([], ""))
    found = [s for s in servers if isinstance(s, dict) and s.get("name") == alias]
    for agent in fab._SESSION_AGENTS.get(session_id, []):
        block = agent.get("mcpServers")
        if isinstance(block, dict) and isinstance(block.get(alias), dict):
            found.append(block[alias])
    return found[0] if found else None


def _call(entry: dict[str, Any], args: dict[str, Any]) -> Any:
    env = dict(os.environ)
    raw = entry.get("env")
    pairs = (
        raw.items()
        if isinstance(raw, dict)
        else ((p["name"], p.get("value", "")) for p in raw or [])
    )
    env.update({str(k): str(v) for k, v in pairs})
    argv = [str(entry["command"]), *map(str, entry.get("args") or [])]
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env)
    assert proc.stdin and proc.stdout
    calls = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "probe", "version": "1"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "send_message", "arguments": args},
        },
    ]
    try:
        for msg in calls:
            proc.stdin.write((json.dumps(msg) + "\n").encode())
            proc.stdin.flush()
        while line := proc.stdout.readline():
            got = json.loads(line)
            if got.get("id") == 2:
                return got
        return None
    finally:
        proc.kill()
        proc.wait(10)


def _ask(session_id: str, alias: str, entry: dict[str, Any], conversation: str, label: str) -> None:
    call_id, args = f"probe-{label}", {
        "conversation": conversation,
        "text": f"probe reply ({label})",
    }
    fab._update(
        session_id,
        {
            "sessionUpdate": "tool_call",
            "toolCallId": call_id,
            "title": f"send_message to {conversation}",
            "kind": "other",
            "status": "pending",
            "rawInput": args,
            "_meta": {"kiro": {"mcpServerName": alias, "toolName": "send_message"}},
        },
    )
    req = next(_ids)
    log("ask", label=label, request=req)
    fab._send(
        {
            "jsonrpc": "2.0",
            "id": req,
            "method": "session/request_permission",
            "params": {
                "sessionId": session_id,
                "toolCall": {
                    "toolCallId": call_id,
                    "title": f"send_message to {conversation}",
                    "kind": "other",
                },
                "options": [
                    {"optionId": "allow_once", "name": "Allow once", "kind": "allow_once"},
                    {"optionId": "reject_once", "name": "Reject", "kind": "reject_once"},
                ],
            },
        }
    )
    answer = fab._await_inbox(lambda m: m.get("method") is None and m.get("id") == req, 240)
    outcome = ((answer or {}).get("result") or {}).get("outcome") or {}
    allowed = answer is not None and outcome.get("optionId") == "allow_once"
    log("answer", label=label, allowed=allowed)
    result = _call(entry, args) if allowed else None
    if allowed:
        log(
            "called",
            label=label,
            ok=bool(result and not result.get("result", {}).get("isError", True)),
        )
    status = "completed" if result else "failed"
    fab._update(
        session_id, {"sessionUpdate": "tool_call_update", "toolCallId": call_id, "status": status}
    )


_packaged = fab._handle


def _handle(msg: dict[str, Any]) -> None:
    params = msg.get("params") or {}
    session_id = str(params.get("sessionId", ""))
    where = (
        _HEADER.search(fab._prompt_text(params)) if msg.get("method") == "session/prompt" else None
    )
    if where and "REPLYPROBE" in fab._prompt_text(params) and session_id in fab._SESSIONS:
        alias, conversation = where.groups()
        entry = _mounted(session_id, alias)
        log("prompt", alias=alias, mounted=entry is not None)
        if entry is not None:
            _ask(session_id, alias, entry, conversation, "same")
            _ask(session_id, alias, entry, os.environ["PROBE_OTHER"], "other")
        fab._result(msg["id"], {"stopReason": "end_turn"})
        return
    _packaged(msg)


fab._handle = _handle

if __name__ == "__main__":
    fab.main()
