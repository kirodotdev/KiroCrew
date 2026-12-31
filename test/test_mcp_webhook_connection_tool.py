"""``webhook_connection``: what the tool sends to the gateway and what it tells the model.

The routes behind it (who may ask, what a session may reach) are the gateway's, in
``dashboard.handlers.webhook_connections``. Here the loopback calls are replaced, so each
case pins the request the tool makes, under the verified key, and the words of its answer.
"""

from __future__ import annotations

import json
import shlex
from typing import Any

import pytest

from kiro_crew import mate_worker_app_turns, webhook_connections, webhooks
from kiro_crew.mcp_tools import build_tool_list, control
from kiro_crew.validation import ValidationError
from kiro_crew.validation_parts.server_registries import MCP_CORE_SCHEMAS

SESSION = "dashboard:tool-tab"
URL = "http://127.0.0.1:5476/api/hooks/send"
TOKEN = "kc_whk_" + "x" * 32
ROW = {
    "id": "wht_1",
    "label": "build",
    "instruction": "read the log",
    "enabled": True,
    "created_at": 0.0,
    "expires_at": 3600.0,
    "last_used_at": None,
}
MINTED = {"ok": True, "url": URL, "token": TOKEN, "connection": ROW}


class _Gateway:
    """The two loopback verbs, answering *reply* and keeping what was sent."""

    def __init__(self) -> None:
        self.reply: dict[str, Any] = {"ok": True}
        self.sent: list[tuple[str, str, dict[str, Any] | None, str]] = []

    def post(self, path: str, body: dict[str, Any], *, session_key: str) -> dict[str, Any]:
        self.sent.append(("POST", path, body, session_key))
        return self.reply

    def get(self, path: str, session_key: str) -> dict[str, Any]:
        self.sent.append(("GET", path, None, session_key))
        return self.reply


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> _Gateway:
    fake = _Gateway()
    monkeypatch.setattr(control.mcp_core, "require_strict_session_key", lambda *_a: (SESSION, ""))
    monkeypatch.setattr(control.mcp_core, "_post", fake.post)
    monkeypatch.setattr(control.mcp_core, "_get", fake.get)
    return fake


def _call(**args: Any) -> str:
    return control.webhook_connection("webhook_connection", args)


@pytest.mark.parametrize(
    ("args", "sent"),
    [
        (
            {
                "action": "create",
                "label": "build",
                "instruction": "read the log",
                "expires_in_hours": 2,
            },
            (
                "POST",
                "/api/webhook-connections",
                {"label": "build", "instruction": "read the log", "expires_in_hours": 2},
                SESSION,
            ),
        ),
        # An argument of another action, and one sent as null, stay off the wire.
        (
            {"action": "create", "label": "build", "id": "wht_9", "instruction": None},
            ("POST", "/api/webhook-connections", {"label": "build"}, SESSION),
        ),
        (
            {"action": "rotate", "id": "wht_1", "overlap_seconds": 60},
            (
                "POST",
                "/api/webhook-connections/rotate",
                {"id": "wht_1", "overlap_seconds": 60},
                SESSION,
            ),
        ),
        (
            {"action": "remove", "id": "wht_1"},
            ("POST", "/api/webhook-connections/remove", {"id": "wht_1"}, SESSION),
        ),
        ({"action": "list"}, ("GET", "/api/webhook-connections", None, SESSION)),
    ],
    ids=["create", "create-extra", "rotate", "remove", "list"],
)
def test_each_action_makes_one_call_under_the_verified_key(
    gateway: _Gateway, args: dict[str, Any], sent: tuple[Any, ...]
) -> None:
    gateway.reply = MINTED
    _call(**args)
    assert gateway.sent == [sent]


@pytest.mark.parametrize(
    "args", [{"action": "create", "label": "build"}, {"action": "rotate", "id": "wht_1"}]
)
def test_a_minted_token_comes_with_a_curl_line_and_the_warning(
    gateway: _Gateway, args: dict[str, Any]
) -> None:
    gateway.reply = MINTED
    answer = json.loads(_call(**args))
    assert (answer["url"], answer["token"]) == (URL, TOKEN)
    words = shlex.split(answer["curl"])
    assert words[0] == "curl" and URL in words
    assert words[words.index("-H") + 1] == f"Authorization: Bearer {TOKEN}"
    assert "\n" not in answer["curl"]
    assert "shown only this once" in answer["note"]
    assert "not write it to memory, a repository" in answer["note"]
    assert answer["connection"]["expires_at"] == "1970-01-01T01:00:00+00:00"
    assert answer["connection"]["last_used_at"] is None


def test_list_shows_the_rows_and_no_token(gateway: _Gateway) -> None:
    gateway.reply = {"ok": True, "url": URL, "connections": [ROW]}
    answer = json.loads(_call(action="list"))
    assert set(answer) == {"url", "connections"}
    assert [row["id"] for row in answer["connections"]] == ["wht_1"]
    gateway.reply = {"ok": True, "url": URL, "connections": []}
    assert _call(action="list") == "This session has no webhook connections."


def test_remove_says_the_token_is_dead(gateway: _Gateway) -> None:
    assert _call(action="remove", id="wht_1") == "Removed wht_1. Its token no longer works."


def test_a_refusal_and_an_error_are_relayed(gateway: _Gateway) -> None:
    gateway.reply = {"ok": False, "refused": "limit_reached", "reason": "at most 5"}
    assert _call(action="create", label="b") == "Refused (limit_reached): at most 5"
    gateway.reply = {"error": "make a new one", "code": "expired"}
    assert _call(action="rotate", id="wht_1") == "Refused (expired): make a new one"
    gateway.reply = {"error": "gateway down"}
    assert _call(action="create", label="b") == "Error: gateway down"


@pytest.mark.parametrize(
    ("args", "advice"),
    [
        ({"action": "create", "label": "b"}, "may exist anyway: call action list"),
        ({"action": "rotate", "id": "wht_1"}, "may have changed anyway: rotate again"),
        ({"action": "remove", "id": "wht_1"}, ""),
    ],
)
def test_a_lost_answer_says_the_change_may_have_happened(
    gateway: _Gateway, args: dict[str, Any], advice: str
) -> None:
    gateway.reply = {"error": "timed out", "transport_error": True}
    answer = _call(**args)
    assert answer.startswith("Error: timed out")
    assert advice in answer if advice else answer == "Error: timed out"


def test_an_unverified_caller_is_refused_before_any_call(
    gateway: _Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        control.mcp_core, "require_strict_session_key", lambda refusal, *_a: ("", refusal)
    )
    for args in (
        {"action": "create", "label": "b"},
        {"action": "list"},
        {"action": "rotate", "id": "wht_1"},
        {"action": "remove", "id": "wht_1"},
    ):
        assert _call(**args).startswith("Refused (identity)")
    assert gateway.sent == []


@pytest.mark.parametrize(
    ("args", "missing"),
    [({"action": "create"}, "label"), ({"action": "rotate"}, "id"), ({"action": "remove"}, "id")],
)
def test_a_missing_argument_is_named_before_any_call(
    gateway: _Gateway, args: dict[str, Any], missing: str
) -> None:
    assert _call(**args) == f"Error: {missing} is required for action {args['action']}"
    assert gateway.sent == []


@pytest.mark.parametrize(
    "args",
    [
        {},
        {"action": "send"},
        {"action": "create", "label": "b", "session": "dashboard:other"},
        {"action": "create", "label": "b", "expires_in_hours": 0},
        {"action": "rotate", "id": "wht_1", "overlap_seconds": -1},
    ],
)
def test_the_schema_refuses_a_bad_call(gateway: _Gateway, args: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        _call(**args)
    assert gateway.sent == []


def test_the_advertised_and_checked_bounds_are_the_gateways() -> None:
    (tool,) = (t for t in build_tool_list() if t["name"] == "webhook_connection")
    shown = tool["inputSchema"]["properties"]
    checked = {field.name: field for field in MCP_CORE_SCHEMAS["webhook_connection"].fields}
    assert set(shown) == set(checked)
    hours = webhook_connections.SESSION_TTL_MAX_SECONDS // 3600
    assert shown["label"]["maxLength"] == checked["label"].max_len == webhooks.LABEL_MAX_LEN
    assert (
        shown["instruction"]["maxLength"]
        == checked["instruction"].max_len
        == webhook_connections.INSTRUCTION_MAX_LEN
    )
    assert shown["expires_in_hours"]["maximum"] == checked["expires_in_hours"].max_val == hours
    assert (
        shown["overlap_seconds"]["maximum"]
        == checked["overlap_seconds"].max_val
        == webhooks.ROTATE_OVERLAP_MAX_SECONDS
    )
    assert set(shown["action"]["enum"]) == checked["action"].allowed
    default_hours = webhook_connections.SESSION_TTL_DEFAULT_SECONDS // 3600
    assert f"{default_hours} by default" in shown["expires_in_hours"]["description"]
    assert f"at most {webhook_connections.MAX_PER_SESSION} " in tool["description"]
    assert "THIS chat" in tool["description"] and "register_hook" in tool["description"]


def test_an_apps_turn_does_not_get_the_tool() -> None:
    off = mate_worker_app_turns.app_turn_additions({})["disabledTools"]
    assert {"@kirocrew-core/webhook_connection", "@kirocrew-core/register_hook"} <= set(off)
