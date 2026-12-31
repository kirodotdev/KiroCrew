"""``GET /v1/crew/owner/settings``: the gateway-wide settings on the fixed list."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case

SERVED = {
    "agent.model",
    "agent.fallback_model",
    "agent.acp_backend",
    "agent.max_subagents",
    "cron.max_workers",
    "agent.log_level",
    "timezone",
}


def _the_list_and_nothing_else(body: Any) -> None:
    assert body["version"], body
    assert set(body["settings"]) == SERVED, body
    assert body["settings"]["agent.acp_backend"]["value"], body
    assert body["settings"]["agent.acp_backend"]["choices"], body


CASES = [
    Case(
        "the owner reads every setting on the list",
        OWNER,
        200,
        check=_the_list_and_nothing_else,
    ),
    Case("an app is refused on an Owner route", APP, 403, "owner_only"),
]
