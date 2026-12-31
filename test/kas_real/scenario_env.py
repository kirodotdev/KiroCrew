"""Scenario c: a user's stdio MCP server gets its ``env`` value, and nothing writes it.

The user's ``mcp.json`` declares one stdio server, ``e2e-env`` (``env_mcp.py``), with
``E2E_VAL`` set to a fresh random value. The fake's first prompt reply calls that
server's tool by its catalogue id; the server answers with the sha256 of
the value it was started with. So:

- the follow-up request carries that hash: the value reached the server;
- a byte search of every file under the run's root, and of every request the fake
  saw, finds the raw value only where it belongs: the user's own ``mcp.json``,
  Crew's copies of that config (the agent specs) and Crew's launch record for the
  server (:data:`VALUE_HOLDERS`). The same search must find the prompt in the
  engine's session store, so a store moved out of the root cannot pass unseen.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import sys
from pathlib import Path, PurePosixPath
from typing import Any

HERE = Path(__file__).resolve().parent
SERVER = "e2e-env"
TOOL = "e2e_env_hash"
PROMPT = "KAS-E2E env: call the e2e_env_hash tool."
REPLY = "The env tool answered."


def new_value() -> str:
    return "e2e-val-" + secrets.token_hex(12)


def write_config(kiro_home: Path, logs: Path, value: str) -> list[Path]:
    """The user's ``settings/mcp.json`` under ``KIRO_HOME``, where Crew reads it."""
    server = {
        "command": sys.executable,
        "args": [str(HERE / "env_mcp.py"), SERVER, str(logs)],
        "env": {"E2E_VAL": value},
    }
    settings = kiro_home / "settings"
    settings.mkdir(parents=True, exist_ok=True)
    path = settings / "mcp.json"
    path.write_text(json.dumps({"mcpServers": {SERVER: server}}), encoding="utf-8")
    return [path]


#: The engine defers MCP tools: the model loads one by its catalogue id with
#: ``load_resource``, then runs it with ``tool_call`` (both tools' own descriptions
#: say so in every prompt request).
LOAD_ID = "e2e-load-1"
CALL_ID = "e2e-call-1"
_CATALOGUE_ID = re.compile(r"tool::[\w.-]+::" + TOOL)


def catalogue_id(body: Any) -> str | None:
    """The env tool's id in the request's resource catalogue, if it is there."""
    found = _CATALOGUE_ID.search(json.dumps(body))
    return found.group(0) if found else None


def _mentions(body: Any, text: str) -> bool:
    return text in json.dumps(body)


def _end(text: str) -> list[tuple[str, dict[str, Any]]]:
    return [
        ("assistantResponseEvent", {"content": text}),
        ("metadataEvent", {"stopReason": "END_TURN"}),
    ]


def _use(tool_use_id: str, name: str, args: dict) -> list[tuple[str, dict[str, Any]]]:
    return [
        ("toolUseEvent", {"toolUseId": tool_use_id, "name": name, "input": json.dumps(args)}),
        ("toolUseEvent", {"toolUseId": tool_use_id, "name": name, "stop": True}),
        ("metadataEvent", {"stopReason": "TOOL_USE"}),
    ]


def responder(body: Any):
    """Load the env tool, call it, then end the turn; other prompt calls are not ours."""
    if not _mentions(body, PROMPT):
        return None
    tool_id = catalogue_id(body)
    if tool_id is None:
        return _end("no env tool in the catalogue")
    if _mentions(body, CALL_ID):
        return _end(REPLY)
    if _mentions(body, LOAD_ID):
        return _use(CALL_ID, "tool_call", {"tool_id": tool_id, "arguments": {}})
    return _use(LOAD_ID, "load_resource", {"id": tool_id})


#: Where the raw value belongs, as globs under the run's root: the user's config,
#: Crew's copies of it, Crew's launch record for the server.
VALUE_HOLDERS = (
    "kiro/settings/mcp.json",
    "kiro/agents/*.json",
    "crew/kas-mcp-launch/*.json",
)
#: The fake's own record of every request; the fake checks each whole request itself.
NOT_SEARCHED = ("logs/calls.jsonl", "out.json")


def _held_by(hit: str, holder: str) -> bool:
    """*hit* sits directly in *holder*'s folder and has its name, or its suffix for ``*``."""
    path, want = PurePosixPath(hit), PurePosixPath(holder)
    if path.parent != want.parent:
        return False
    return path.suffix == want.suffix if want.stem == "*" else path.name == want.name


def _files_holding(root: Path, needle: bytes) -> list[str]:
    hits = []
    for path in sorted(root.rglob("*")):
        if path.is_file() and not path.is_symlink():
            try:
                data = path.read_bytes()
            except OSError as exc:
                rel = path.relative_to(root).as_posix()
                raise RuntimeError(f"cannot read {rel} ({type(exc).__name__})") from None
            if needle in data:
                hits.append(path.relative_to(root).as_posix())
    return [hit for hit in hits if hit not in NOT_SEARCHED]


def findings(value: str, calls: list[dict], root: Path) -> dict:
    """What the run shows; every file under *root* is searched byte for byte."""
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()
    prompts = [call["body"] for call in calls if call["operation"] == "GenerateAssistantResponse"]
    mine = [body for body in prompts if _mentions(body, PROMPT)]
    holders = _files_holding(root, value.encode("utf-8"))
    stray = [hit for hit in holders if not any(_held_by(hit, g) for g in VALUE_HOLDERS)]
    prompt_files = _files_holding(root, PROMPT.encode("utf-8"))
    return {
        "env_tool_in_catalogue": any(catalogue_id(body) for body in mine),
        "env_tool_called": any(_mentions(body, CALL_ID) for body in mine),
        "env_hash_in_history": any(_mentions(body, f"sha256={digest}") for body in mine),
        "env_raw_value_holders": holders,
        "env_raw_value_files": stray,
        "env_search_saw_session": any(hit.startswith("kiro/sessions/") for hit in prompt_files),
        "env_raw_value_in_requests": any(
            call.get("carries_watch") or _mentions(call, value) for call in calls
        ),
    }


def earlier_turn_comes_back(calls: list[dict], prompt: str, reply: str) -> bool:
    """Every prompt call of this scenario's turn carries an earlier turn's *prompt*
    and *reply*: the history a session load must bring back."""
    mine = [
        json.dumps(call["body"])
        for call in calls
        if call["operation"] == "GenerateAssistantResponse" and _mentions(call["body"], PROMPT)
    ]
    return bool(mine) and all(prompt in body and reply in body for body in mine)
