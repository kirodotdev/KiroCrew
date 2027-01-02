"""``DELETE /v1/crew/schedules/{schedule_id}``: one schedule removed from the cron store."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _deleted(body: Any) -> None:
    assert body["deleted"] is True and body["id"].startswith("sch_"), body


CASES = [
    Case(
        "the owner deletes a schedule",
        OWNER,
        200,
        path=lambda gateway: {"schedule_id": gateway.schedule()},
        check=_deleted,
    ),
    Case(
        "an id no schedule has is not found",
        OWNER,
        404,
        "not_found",
        path={"schedule_id": "sch_ffffffff"},
    ),
    Case(
        "an app without the entitlement is refused",
        APP,
        403,
        "entitlement_required",
        path={"schedule_id": "sch_ffffffff"},
    ),
]
