"""A chat's items against the dashboard's rows for the same chat, on a real gateway.

One gateway (``e2e.test_gateway_boot_matrix._booted``, its engine the packaged fake ACP
backend behind ``e2e.crew_api_contract_gated_engine``, so a tool call waits for an
answer; bound to loopback) runs one scripted dashboard chat with three turns:

1. a turn with one tool call that needs no answer;
2. a turn whose tool call waits, answered through the Owner approval route;
3. a turn whose tool call waits, answered in the dashboard alone.

While the second turn waits on its approval, the owner reads the items: the first
turn and the second turn's prompt are listed, and none of the second turn's own rows.
Once every turn ends, the owner reads ``GET /v1/crew/chats/{chat_id}/items`` and the
dashboard's ``GET /api/chat/slots/{slot}``. What must agree: every message, in order,
with its text; one ``mcp_call`` per tool call of the dashboard's rows, in order, with
its input as ``arguments``; each item's ``crew.ts`` and each call's ``crew.tool_call_id``,
the ``ts`` and ``meta.tool_call_id`` of its row; and the same ids on a second read. No finished approval is an
``mcp_approval_request`` item. An app credential that holds ``chats:list`` is refused.

A second gateway, the packaged fake ACP backend reading a reply script, with the owner's
credential redaction off: a reply that holds a synthetic credential reads the same through
the slot detail and through the items route with the dashboard's session cookie, and
redacted through the items route with the owner's credential in ``Authorization``.

Gated like the other real-gateway modules (``docs/ci/e2e-gate.md``): ``KIROCREW_E2E``
lifts the skip, and the module runs with ``-n0``.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from e2e import crew_api_contract_gated_engine as gated_engine
from e2e.crew_api_contract_gateway import Gateway
from e2e.test_crew_api_chat_events import _backend_on_this_interpreter
from e2e.test_crew_api_chat_list_events import _app_token, _dash, _json
from e2e.test_gateway_boot_matrix import _booted

from kiro_crew.dashboard.state import parse_cls_meta
from kiro_crew.testing.scripted_replies import SCRIPT_ENV
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import wait_until

pytestmark = pytest.mark.skipif(
    not os.environ.get("KIROCREW_E2E"),
    reason="Boots a real gateway. Set KIROCREW_E2E=1 to run.",
)


def _rows(gateway: Gateway, key: str) -> list[dict[str, Any]]:
    return list(_dash(gateway, "GET", f"/api/chat/slots/{key}")["messages"])


def _finished(gateway: Gateway, key: str, replies: int) -> None:
    def done() -> bool:
        body = _dash(gateway, "GET", f"/api/chat/slots/{key}")
        said = [row for row in body["messages"] if row.get("role") == "assistant"]
        return not body["running"] and len(said) >= replies

    wait_until(done, describe=gateway.diagnostics)


def _pending_owner_approval(gateway: Gateway) -> str:
    def raised() -> list[str]:
        body = _json(gateway._owner_call("GET", "/v1/crew/owner/approvals"), 200, "approvals")
        return [row["id"] for row in body["data"]]

    (approval_id,) = wait_until(raised, describe=gateway.diagnostics)
    return str(approval_id)


def _pending_dashboard_request(gateway: Gateway, key: str) -> str:
    def raised() -> list[str]:
        metas = [
            parse_cls_meta(row.get("cls", "")) or {}
            for row in _rows(gateway, key)
            if row.get("role") == "permission"
        ]
        return [str(meta["approval_id"]) for meta in metas if not meta.get("resolved")]

    (request_id,) = wait_until(raised, describe=gateway.diagnostics)
    return request_id


@pytest.fixture(scope="module")
def chat(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, Any]]:
    target = tmp_path_factory.mktemp("chat-items-command") / "never-created"

    def launcher(directory: Path) -> Path:
        return gated_engine.launcher(directory, f"touch {target}")

    with _booted("minimal", launcher) as (handle, client):
        gateway = Gateway(handle)
        gateway.cookie_client = client  # type: ignore[attr-defined]
        before = gateway._chat_ids()
        key = _dash(gateway, "POST", "/api/chat/slots", {"agent": "default"})["key"]
        send = {"slot": key}
        _dash(gateway, "POST", "/api/chat?ws=1", {**send, "message": "one [[TOOL]]"})
        _finished(gateway, key, 1)
        _dash(gateway, "POST", "/api/chat?ws=1", {**send, "message": "two [[GATED]]"})
        approval_id = _pending_owner_approval(gateway)
        (chat_id,) = gateway._chat_ids() - before
        target_path = f"/v1/crew/chats/{chat_id}/items?order=asc&limit=100"
        running = gateway._owner_call("GET", target_path)
        decided = gateway._owner_call(
            "POST", f"/v1/crew/owner/approvals/{approval_id}/decision", {"decision": "allow"}
        )
        _json(decided, 200, "the owner's answer")
        _finished(gateway, key, 2)
        _dash(gateway, "POST", "/api/chat?ws=1", {**send, "message": "three [[GATED]]"})
        request_id = _pending_dashboard_request(gateway, key)
        _dash(
            gateway,
            "POST",
            f"/api/chat/slots/{key}/approve",
            {"request_id": request_id, "action": "approved"},
        )
        _finished(gateway, key, 3)
        first = _json(gateway._owner_call("GET", target_path), 200, "the chat's items")
        again = _json(gateway._owner_call("GET", target_path), 200, "the chat's items again")
        app = gateway._http(
            "GET", target_path, headers={"Authorization": f"Bearer {_app_token(gateway)}"}
        )
        yield {
            "running": (running.status, json.loads(running.body)),
            "items": first["data"],
            "again": again["data"],
            "rows": _rows(gateway, key),
            "approval_id": approval_id,
            "app": (app.status, json.loads(app.body)),
            "missing": not target.exists(),
        }


def _messages_of_rows(rows: list[dict[str, Any]]) -> list[tuple[str, str]]:
    return [(r["role"], r["content"]) for r in rows if r.get("role") in ("user", "assistant")]


def test_the_messages_are_the_dashboards_in_order(chat: dict[str, Any]) -> None:
    items = [
        (item["role"], item["content"][0]["text"])
        for item in chat["items"]
        if item["type"] == "message"
    ]
    assert items == _messages_of_rows(chat["rows"])
    assert [role for role, _ in items] == ["user", "assistant"] * 3


def _call_rows(rows: list[dict[str, Any]]) -> list[tuple[dict[str, Any], str]]:
    """The row that opened each tool call the dashboard's rows hold, in order, with the
    call's latest input. The fake engine numbers each turn's calls afresh, so the ids
    repeat per turn."""
    calls: list[tuple[dict[str, Any], str]] = []
    turn: dict[str, int] = {}
    for row in rows:
        meta = row.get("meta") or {}
        if row.get("role") == "user":
            turn = {}
        if row.get("role") != "tool" or not str(row.get("content", "")).startswith("Tool:"):
            continue
        call = str(meta.get("tool_call_id") or "")
        if call in turn:
            if meta.get("input"):
                calls[turn[call]] = (calls[turn[call]][0], str(meta["input"]))
            continue
        turn[call] = len(calls)
        calls.append((row, str(meta.get("input") or "")))
    return calls


def _calls_of_rows(rows: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """``(tool_call_id, input)`` of each tool call the dashboard's rows hold, in order."""
    return [
        (str((row.get("meta") or {}).get("tool_call_id") or ""), i) for row, i in _call_rows(rows)
    ]


def test_each_tool_call_is_one_item_in_order(chat: dict[str, Any]) -> None:
    calls = [item for item in chat["items"] if item["type"] == "mcp_call"]
    rows = _calls_of_rows(chat["rows"])
    assert len(rows) == 3, chat["rows"]
    assert [item["arguments"] for item in calls] == [arguments for _, arguments in rows]
    assert all(item["id"].startswith("mcp_") for item in calls)
    # Each turn: the prompt, its tool call, the reply.
    assert [item["type"] for item in chat["items"]] == ["message", "mcp_call", "message"] * 3
    assert not [item for item in chat["items"] if item["type"] == "mcp_approval_request"]
    assert chat["approval_id"].startswith("apr_")
    # The gated engine reports the command and runs nothing.
    assert chat["missing"]


def test_each_item_carries_its_rows_time_and_call_id(chat: dict[str, Any]) -> None:
    rows = chat["rows"]
    messages = [item for item in chat["items"] if item["type"] == "message"]
    spoken = [r for r in rows if r.get("role") in ("user", "assistant")]
    assert [item["crew"] for item in messages] == [{"ts": row["ts"]} for row in spoken]
    calls = [item for item in chat["items"] if item["type"] == "mcp_call"]
    opened = [row for row, _ in _call_rows(rows)]
    named = [{name: item["crew"][name] for name in ("ts", "tool_call_id")} for item in calls]
    assert named == [
        {"ts": row["ts"], "tool_call_id": row["meta"]["tool_call_id"]} for row in opened
    ]
    # What a row keeps of what the engine said of each call, and what only the stream gives.
    assert {item["crew"]["kind"] for item in calls} == {"execute"}
    assert {item["crew"]["status"] for item in calls} == {"completed"}
    assert all(item["crew"]["input"] is None for item in calls)
    # Every row the gateway wrote has a time and every call an id, so none is null.
    assert all(isinstance(item["crew"]["ts"], str) for item in chat["items"])
    assert all(isinstance(item["crew"]["tool_call_id"], str) for item in calls)


def test_a_running_turns_rows_wait_for_its_end(chat: dict[str, Any]) -> None:
    status, body = chat["running"]
    assert status == 200, body
    texts = [item["content"][0]["text"] for item in body["data"] if item["type"] == "message"]
    assert texts == [
        chat["items"][0]["content"][0]["text"],
        chat["items"][2]["content"][0]["text"],
        chat["items"][3]["content"][0]["text"],
    ]
    assert "two" in texts[-1]
    assert [item["id"] for item in body["data"]] == [item["id"] for item in chat["items"][:4]]


def test_the_ids_hold_across_reads(chat: dict[str, Any]) -> None:
    assert [i["id"] for i in chat["again"]] == [i["id"] for i in chat["items"]]
    assert len({i["id"] for i in chat["items"]}) == len(chat["items"])


def test_an_app_that_holds_the_chat_list_scope_is_refused(chat: dict[str, Any]) -> None:
    status, body = chat["app"]
    assert (status, body["error"]["code"]) == (403, "owner_only")


_CREDENTIAL_PROMPT = "chat items credential turn"


@pytest.fixture
def credential_chat(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, Any]]:
    """A gateway with the owner's credential redaction OFF and one finished chat whose
    scripted reply holds a synthetic credential, read three ways."""
    token = github_classic()
    script = tmp_path_factory.mktemp("chat-items-credential") / "replies.json"
    reply = f"The deploy key is {token} for now."
    script.write_text(
        json.dumps({"replies": [{"when": _CREDENTIAL_PROMPT, "text": reply}]}),
        encoding="utf-8",
    )
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(SCRIPT_ENV, str(script))
        with _booted("minimal", _backend_on_this_interpreter) as (handle, client):
            gateway = Gateway(handle)
            gateway.cookie_client = client  # type: ignore[attr-defined]
            _dash(gateway, "PUT", "/api/security/credential-redaction", {"enabled": False})
            setting = _dash(gateway, "GET", "/api/security/credential-redaction")
            before = gateway._chat_ids()
            key = _dash(gateway, "POST", "/api/chat/slots", {"agent": "default"})["key"]
            _dash(gateway, "POST", "/api/chat?ws=1", {"slot": key, "message": _CREDENTIAL_PROMPT})
            _finished(gateway, key, 1)
            (chat_id,) = gateway._chat_ids() - before
            target = f"/v1/crew/chats/{chat_id}/items?order=asc"
            yield {
                "token": token,
                "reply": reply,
                "setting": setting,
                "rows": _rows(gateway, key),
                "dashboard": _json(gateway.owner_as_dashboard("GET", target), 200, "as dashboard"),
                "bearer": _json(gateway._owner_call("GET", target), 200, "as owner bearer"),
            }


def _reply(items: list[dict[str, Any]]) -> str:
    (text,) = [
        i["content"][0]["text"]
        for i in items
        if i["type"] == "message" and i["role"] == "assistant"
    ]
    return str(text)


def test_with_redaction_off_the_owners_dashboard_reads_the_reply_as_the_slot_shows_it(
    credential_chat: dict[str, Any],
) -> None:
    chat = credential_chat
    assert chat["setting"]["enabled"] is False, chat["setting"]
    (shown,) = [r["content"] for r in chat["rows"] if r.get("role") == "assistant"]
    assert shown == chat["reply"]
    assert _reply(chat["dashboard"]["data"]) == shown


def test_with_redaction_off_the_owner_bearer_reads_the_reply_redacted(
    credential_chat: dict[str, Any],
) -> None:
    chat = credential_chat
    said = _reply(chat["bearer"]["data"])
    assert chat["token"] not in said and "[REDACTED" in said
