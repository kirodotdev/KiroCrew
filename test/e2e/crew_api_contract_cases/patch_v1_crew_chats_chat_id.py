"""``PATCH /v1/crew/chats/{chat_id}``: one change to one chat, by the owner alone."""

from __future__ import annotations

import json
from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _has_the_new_title(body: Any) -> None:
    assert body["title"] == "Contract title", body
    assert body["crew"]["deferred"] is False, body


def _follows_the_default(body: Any) -> None:
    assert body["crew"] == {"llm": "", "deferred": False}, body


def _a_new_chat(gateway: Any) -> dict[str, str]:
    """One this API made, with no message in it."""
    return {"chat_id": json.loads(gateway.owner_call("POST", "/v1/crew/chats", {}).body)["id"]}


CASES = [
    Case(
        "the owner renames a chat",
        OWNER,
        200,
        path=lambda gateway: {"chat_id": gateway.chat_with_a_turn},
        json={"title": "Contract title"},
        check=_has_the_new_title,
    ),
    Case(
        "a chat this API made is renamed before its first message",
        OWNER,
        200,
        path=_a_new_chat,
        json={"title": "Contract title"},
        check=_has_the_new_title,
    ),
    Case(
        "the owner sets a chat back to the default language model",
        OWNER,
        200,
        path=lambda gateway: {"chat_id": gateway.chat_with_a_turn},
        json={"llm": ""},
        check=_follows_the_default,
    ),
    Case(
        "two changes in one body are refused",
        OWNER,
        400,
        "invalid_request",
        path=lambda gateway: {"chat_id": gateway.chat_with_a_turn},
        json={"title": "Contract title", "llm": ""},
    ),
    Case(
        "a change of the chat's agent is refused",
        OWNER,
        400,
        "invalid_request",
        path=lambda gateway: {"chat_id": gateway.chat_with_a_turn},
        json={"model": "kirocrew"},
    ),
    Case(
        "a chat id the chat list does not list is not found",
        OWNER,
        404,
        "not_found",
        path={"chat_id": "chat_" + "0" * 32},
        json={"title": "Contract title"},
    ),
    # No scope serves the route to an app.
    Case(
        "an app is refused",
        APP,
        403,
        "owner_only",
        path=lambda gateway: {"chat_id": gateway.chat_with_a_turn},
        json={"title": "Contract title"},
    ),
]
