"""``POST /v1/crew/chats/{chat_id}/queue/{message_id}/run``."""

from __future__ import annotations

from e2e.crew_api_contract_spec import APP, OWNER, Case

_NO_CHAT = {"chat_id": "chat_" + "0" * 32, "message_id": "msg_" + "0" * 32}

CASES = [
    Case("an id no listed chat has is not found", OWNER, 404, "not_found", path=_NO_CHAT),
    Case(
        "a field in the body is refused",
        OWNER,
        400,
        "invalid_request",
        path=_NO_CHAT,
        json={"text": "hello"},
    ),
    # The machine owner only: no scope reaches a chat's queue.
    Case("an app credential is refused", APP, 403, "owner_only", path=_NO_CHAT),
]
