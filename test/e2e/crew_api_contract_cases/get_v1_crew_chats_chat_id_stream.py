"""``GET /v1/crew/chats/{chat_id}/stream``."""

from __future__ import annotations

from e2e.crew_api_contract_spec import APP, OWNER, Case

_NO_CHAT = {"chat_id": "chat_" + "0" * 32}

CASES = [
    Case("an id no listed chat has is not found", OWNER, 404, "not_found", path=_NO_CHAT),
    Case(
        "starting_after without response_id is refused",
        OWNER,
        400,
        "invalid_request",
        path=_NO_CHAT,
        query={"starting_after": "3"},
    ),
    # The machine owner only: no scope reads a chat's turn.
    Case("an app credential is refused", APP, 403, "owner_only", path=_NO_CHAT),
]
