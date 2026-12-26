"""``POST /v1/crew/inbound-webhooks``."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _made(body: Any) -> None:
    assert body["token"] and body["signing_secret"], body
    assert body["webhook"]["target"] == {"kind": "new", "id": None, "label": None}, body


NEW = {"label": "CI", "target": {"kind": "new"}}
CASES = [
    Case(
        "the owner creates one that starts a new chat for each message",
        OWNER,
        201,
        json={**NEW, "require_signature": True},
        check=_made,
    ),
    Case("an unknown field is refused", OWNER, 400, "invalid_request", json={**NEW, "agent": "x"}),
    Case(
        "a chat the list does not hold is not found",
        OWNER,
        404,
        "not_found",
        json={"label": "CI", "target": {"kind": "chat", "id": "chat_" + "0" * 32}},
    ),
    # The machine owner only: no scope creates one.
    Case("an app credential is refused", APP, 403, "owner_only", json=NEW),
]
