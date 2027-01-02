"""``POST /v1/crew/chats/{chat_id}/messages``."""

from __future__ import annotations

from e2e.crew_api_contract_spec import APP, OWNER, Case

_NO_CHAT = {"chat_id": "chat_" + "0" * 32}

CASES = [
    Case(
        "an id no listed chat has is not found",
        OWNER,
        404,
        "not_found",
        path=_NO_CHAT,
        json={"text": "hello"},
    ),
    Case(
        "a field the contract does not name is refused",
        OWNER,
        400,
        "invalid_request",
        path=_NO_CHAT,
        json={"text": "hello", "agent": "other"},
    ),
    Case(
        "files that are not a list of ids are refused",
        OWNER,
        400,
        "invalid_request",
        path=_NO_CHAT,
        json={"text": "hello", "files": []},
    ),
    Case(
        "a when_busy the contract does not name is refused",
        OWNER,
        400,
        "invalid_request",
        path=_NO_CHAT,
        json={"text": "hello", "when_busy": "later"},
    ),
    # The machine owner only: no scope sends to a chat.
    Case(
        "an app credential is refused",
        APP,
        403,
        "owner_only",
        path=_NO_CHAT,
        json={"text": "hello"},
    ),
]
