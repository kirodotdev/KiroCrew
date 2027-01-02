"""``POST /v1/crew/chats``."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _made(body: Any) -> None:
    assert (body["title"], body["status"]) == (None, "idle"), body
    assert body["model"], body


CASES = [
    Case("the owner creates an empty chat", OWNER, 201, check=_made),
    Case("an empty object is the same as no body", OWNER, 201, json={}, check=_made),
    Case("a field is refused", OWNER, 400, "invalid_request", json={"title": "Plan the week"}),
    Case(
        "an agent that is not listed makes no chat",
        OWNER,
        404,
        "model_not_found",
        json={"model": "no-such-agent"},
    ),
    # The machine owner only: no scope creates a chat.
    Case("an app credential is refused", APP, 403, "owner_only", json={}),
]
