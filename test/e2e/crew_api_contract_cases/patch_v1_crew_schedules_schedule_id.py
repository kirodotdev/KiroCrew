"""``PATCH /v1/crew/schedules/{schedule_id}``: change, pause or resume one schedule."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _paused(body: Any) -> None:
    assert body["status"] == "paused" and body["next_run_at"] is None, body


CASES = [
    Case(
        "the owner pauses a schedule",
        OWNER,
        200,
        json={"status": "paused"},
        path=lambda gateway: {"schedule_id": gateway.schedule()},
        check=_paused,
    ),
    Case(
        "an id no schedule has is not found",
        OWNER,
        404,
        "not_found",
        json={"status": "paused"},
        path={"schedule_id": "sch_ffffffff"},
    ),
    Case(
        "an at time cannot be set by an update",
        OWNER,
        400,
        "invalid_request",
        json={"schedule": {"at": 4102444800}},
        path=lambda gateway: {"schedule_id": gateway.schedule()},
    ),
    Case(
        "an app without the entitlement is refused",
        APP,
        403,
        "entitlement_required",
        json={"status": "paused"},
        path={"schedule_id": "sch_ffffffff"},
    ),
]
