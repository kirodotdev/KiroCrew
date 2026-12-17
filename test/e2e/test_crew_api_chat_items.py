"""A chat's items against the dashboard's rows for the same chat, on a real gateway.

One gateway (``e2e.test_gateway_boot_matrix._booted``, its engine the packaged fake ACP
backend behind ``e2e.crew_api_contract_gated_engine``, so a tool call waits for an
answer; bound to loopback) runs one scripted dashboard chat with three turns:

1. a turn with one tool call that needs no answer;
2. a turn whose tool call waits, answered through the Owner approval route;
3. a turn whose tool call waits, answered in the dashboard alone.

The owner then reads ``GET /v1/crew/chats/{chat_id}/items`` and the dashboard's
``GET /api/chat/slots/{slot}``. What must agree: every message, in order, with its text,
and the same ids on a second read. The turns' tool calls and approvals are in the
dashboard's rows and are not listed: the route lists messages only. An app credential
that holds ``chats:list`` is refused.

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
from e2e.test_crew_api_chat_list_events import _app_token, _dash, _json
from e2e.test_gateway_boot_matrix import _booted

from kiro_crew.dashboard.state import parse_cls_meta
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
        (chat_id,) = gateway._chat_ids() - before
        target_path = f"/v1/crew/chats/{chat_id}/items?order=asc&limit=100"
        first = _json(gateway._owner_call("GET", target_path), 200, "the chat's items")
        again = _json(gateway._owner_call("GET", target_path), 200, "the chat's items again")
        app = gateway._http(
            "GET", target_path, headers={"Authorization": f"Bearer {_app_token(gateway)}"}
        )
        yield {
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


def test_only_messages_are_listed(chat: dict[str, Any]) -> None:
    # Tool calls and approvals are not listed yet; the turns did run them.
    assert {item["type"] for item in chat["items"]} == {"message"}
    assert [r for r in chat["rows"] if r.get("role") == "tool"]
    assert len([r for r in chat["rows"] if r.get("role") == "permission"]) == 2
    assert chat["approval_id"].startswith("apr_")
    # The gated engine reports the command and runs nothing.
    assert chat["missing"]


def test_the_ids_hold_across_reads(chat: dict[str, Any]) -> None:
    assert [i["id"] for i in chat["again"]] == [i["id"] for i in chat["items"]]
    assert len({i["id"] for i in chat["items"]}) == len(chat["items"])


def test_an_app_that_holds_the_chat_list_scope_is_refused(chat: dict[str, Any]) -> None:
    status, body = chat["app"]
    assert (status, body["error"]["code"]) == (403, "owner_only")
