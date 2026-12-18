"""``GET /v1/conversations/{conversation_id}/items``: what was said, paged."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, APP_WITH_BOTS, OWNER, Case


def _is_the_question_and_then_a_reply(body: Any) -> None:
    newest, oldest = body["data"]
    assert (oldest["role"], newest["role"]) == ("user", "assistant"), body
    assert oldest["content"] == [{"type": "input_text", "text": "hello"}], body
    assert body["has_more"] is False, body


def _holds_no_item(body: Any) -> None:
    assert (body["data"], body["has_more"]) == ([], False), body


CASES = [
    Case(
        "the owner reads a conversation's history",
        OWNER,
        200,
        path=lambda gateway: {"conversation_id": gateway.conversation_with_a_turn()},
        check=_is_the_question_and_then_a_reply,
    ),
    Case(
        "a conversation nobody made is not found",
        OWNER,
        404,
        "not_found",
        path={"conversation_id": "conv_" + "0" * 32},
    ),
    Case(
        "an app reads the history of a conversation of its own grant",
        APP,
        200,
        path=lambda gateway: {"conversation_id": gateway.app_conversation()},
        check=_holds_no_item,
    ),
    Case(
        "the owner's conversation is not found to an app",
        APP,
        404,
        "not_found",
        path=lambda gateway: {"conversation_id": gateway.conversation()},
    ),
    Case(
        "an app whose grant holds no conversations:read reads no history",
        APP_WITH_BOTS,
        403,
        "insufficient_scope",
        path=lambda gateway: {"conversation_id": gateway.conversation()},
    ),
]
