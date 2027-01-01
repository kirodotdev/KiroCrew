"""``PATCH /v1/crew/owner/settings``: change gateway-wide settings in one write."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case

_PATH = "/v1/crew/owner/settings"


def _change(settings: dict[str, Any]) -> Callable[[Any], dict[str, Any]]:
    """The body that makes *settings*, with the version the gateway gives now."""

    def body(gateway: Any) -> dict[str, Any]:
        read = json.loads(gateway.owner_call("GET", _PATH).body)
        return {"version": read["version"], "settings": settings}

    return body


def _saved_and_applied_by_the_gateway(body: Any) -> None:
    workers = body["settings"]["cron.max_workers"]
    assert (workers["value"], workers["saved"], workers["source"]) == (7, 7, "config"), body
    # The cron worker pool restarts with the new size by itself after the save, so the
    # answer can come before or after it has.
    assert workers["takes_effect"] == "now", body
    assert isinstance(workers["restart_pending"], bool), body
    assert body["settings"]["timezone"]["value"] == "Europe/Paris", body


CASES = [
    Case(
        "the owner changes two settings in one write",
        OWNER,
        200,
        json=_change({"cron.max_workers": 7, "timezone": "Europe/Paris"}),
        check=_saved_and_applied_by_the_gateway,
    ),
    Case(
        "a setting that is not on the list is refused",
        OWNER,
        400,
        "setting_not_available",
        json=_change({"agent.approval_mode": "auto"}),
    ),
    Case(
        "a value the dashboard refuses is refused",
        OWNER,
        400,
        "invalid_request",
        json=_change({"timezone": "Not/AZone"}),
    ),
    Case(
        "a version that is not the current one is refused",
        OWNER,
        409,
        "settings_changed",
        json={"version": "old", "settings": {"agent.max_subagents": 2}},
    ),
    Case(
        "an app is refused on an Owner route",
        APP,
        403,
        "owner_only",
        json={"version": "old", "settings": {"timezone": "UTC"}},
    ),
]
