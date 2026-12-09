"""``GET /v1/crew/owner/chats/{slot}``."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _a_chat(gateway: Any) -> dict[str, str]:
    return {"slot": gateway.chat}


CASES = [
    Case("the owner reads a chat's newest page", OWNER, 200, path=_a_chat, query={"limit": "50"}),
    Case("an app is refused on an Owner route", APP, 403, "owner_only", path=_a_chat),
]
