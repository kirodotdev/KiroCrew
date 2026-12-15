"""``GET /v1/crew/chats/{chat_id}/items``: one chat's finished turns, to the owner alone."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _is_the_question_and_then_a_reply(body: Any) -> None:
    messages = [item for item in body["data"] if item["type"] == "message"]
    newest, oldest = messages[0], messages[-1]
    assert (oldest["role"], newest["role"]) == ("user", "assistant"), body
    assert oldest["content"] == [{"type": "input_text", "text": "hello"}], body
    assert body["has_more"] is False, body


CASES = [
    Case(
        "the owner reads a chat's items",
        OWNER,
        200,
        path=lambda gateway: {"chat_id": gateway.chat_with_a_turn},
        check=_is_the_question_and_then_a_reply,
    ),
    Case(
        "a chat id the chat list does not list is not found",
        OWNER,
        404,
        "not_found",
        path={"chat_id": "chat_" + "0" * 32},
    ),
    Case(
        "an after that names no item of the chat is refused",
        OWNER,
        400,
        "invalid_request",
        path=lambda gateway: {"chat_id": gateway.chat_with_a_turn},
        query={"after": "msg_" + "0" * 32},
    ),
    # No scope serves the route to an app.
    Case(
        "an app is refused",
        APP,
        403,
        "owner_only",
        path=lambda gateway: {"chat_id": gateway.chat_with_a_turn},
    ),
]
