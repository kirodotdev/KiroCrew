"""``POST /v1/crew/schedules``: a schedule kept in the gateway's cron store."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _ask(gateway: Any) -> dict[str, Any]:
    return {
        "name": "Digest",
        "model": gateway.model,
        "message": "Summarize",
        "schedule": {"cron": "0 9 * * 1-5", "timezone": "Asia/Shanghai"},
    }


def _made(body: Any) -> None:
    assert body["id"].startswith("sch_") and body["status"] == "active", body
    assert body["last_run"] is None, body


CASES = [
    Case("the owner makes a schedule", OWNER, 201, json=_ask, check=_made),
    Case(
        "a schedule with two kinds is refused",
        OWNER,
        400,
        "invalid_request",
        json=lambda gateway: {**_ask(gateway), "schedule": {"every_secs": 60, "cron": "* * * * *"}},
    ),
    Case(
        "a model nobody has is not found",
        OWNER,
        404,
        "model_not_found",
        json=lambda gateway: {**_ask(gateway), "model": "no-such-agent"},
    ),
    Case(
        "an app without the entitlement is refused",
        APP,
        403,
        "entitlement_required",
        json=_ask,
    ),
]
