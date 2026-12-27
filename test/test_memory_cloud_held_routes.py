"""Only the machine owner's browser reads what sync held back or applies the held removals."""

from __future__ import annotations

import json

import pytest
from member_memory_helpers import make_request
from test_launch_source_routes import NON_OWNERS, gateway  # noqa: F401 -- the callers; fixture

from kiro_crew.dashboard import instance_pane_route_class, route_access, server_internal_paths
from kiro_crew.dashboard.handlers import memory_cloud_held as routes
from kiro_crew.dashboard.instance_pane_allow_data import PANE_ALLOW_ROUTES
from kiro_crew.dashboard.token_auth import internal_path_matches
from kiro_crew.memory_cloud_sync import service

READ = "/api/memory/cloud-sync/held"
APPLY = "/api/memory/cloud-sync/held/apply"


def _json(response) -> dict:
    return json.loads(response.body)


@pytest.fixture
def crew(gateway, monkeypatch):  # noqa: F811
    """The routes over a synthetic service; ``applied`` counts the applies run."""
    applied: list[int] = []
    counts = {
        "removals": 21,
        "unconfirmed": 4,
        "deletions": 0,
        "batch": "shown",
        "source": "listing",
    }

    async def audit(request, operation, outcome, resources):
        gateway.audits.append((operation, outcome, resources))

    async def apply(batch: str) -> int:
        if batch != counts["batch"]:
            raise service.HeldRemovalsChanged
        applied.append(counts["removals"])
        counts.update(removals=0, batch="", source="")
        return applied[-1]

    monkeypatch.setattr(routes, "_audit", audit)
    monkeypatch.setattr(service, "held", lambda: dict(counts))
    monkeypatch.setattr(service, "apply_held_removals", apply)
    gateway.applied = applied
    return gateway


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", NON_OWNERS)
@pytest.mark.parametrize(
    ("path", "handler", "operation", "body"),
    [
        (READ, routes.api_memory_cloud_sync_held, routes.OPERATION_READ, None),
        (APPLY, routes.api_memory_cloud_sync_held_apply, routes.OPERATION_APPLY, {}),
    ],
)
async def test_non_owner_reads_no_count_and_applies_nothing(
    crew, monkeypatch, caller, path, handler, operation, body
):
    if caller == "a Shared Crew teammate":
        from kiro_crew.dashboard.handlers import source_providers

        monkeypatch.setattr(source_providers, "is_owner_dashboard_request", lambda request: True)
    build, stopped_by = NON_OWNERS[caller]

    response = await handler(build(crew, path, body))

    assert response.status == 403
    assert not {"removals", "deletions", "applied"} & _json(response).keys()
    assert crew.applied == [] and crew.audits == [(operation, "denied", stopped_by)]


@pytest.mark.asyncio
async def test_the_owner_reads_the_held_batch(crew):
    response = await routes.api_memory_cloud_sync_held(make_request(crew.state, READ, owner=True))

    assert response.status == 200
    assert _json(response) == {
        "removals": 21,
        "unconfirmed": 4,
        "deletions": 0,
        "batch": "shown",
        "source": "listing",
    }
    assert crew.applied == [] and crew.audits == [], "a read changes nothing"


@pytest.mark.asyncio
async def test_the_owner_applies_the_held_removals_and_it_is_audited(crew):
    request = make_request(crew.state, APPLY, body={"batch": "shown"}, owner=True)

    response = await routes.api_memory_cloud_sync_held_apply(request)

    assert response.status == 200
    assert _json(response) == {
        "applied": 21,
        "removals": 0,
        "unconfirmed": 4,
        "deletions": 0,
        "batch": "",
        "source": "",
    }
    assert crew.applied == [21]
    assert crew.audits == [(routes.OPERATION_APPLY, "success", "applied=21 unconfirmed=4")]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "status", "code"),
    [
        ({"batch": "an earlier count"}, 409, "held_changed"),
        ({}, 400, "invalid_body"),
        ({"batch": 21}, 400, "invalid_body"),
    ],
)
async def test_an_apply_for_removals_the_owner_was_not_shown_deletes_nothing(
    crew, body, status, code
):
    request = make_request(crew.state, APPLY, body=body, owner=True)

    response = await routes.api_memory_cloud_sync_held_apply(request)

    assert response.status == status and _json(response)["code"] == code
    assert crew.applied == []
    if status == 409:
        # The count as it is now, so the owner sees what the next press deletes.
        assert _json(response)["removals"] == 21 and _json(response)["batch"] == "shown"
        assert _json(response)["unconfirmed"] == 4
        assert crew.audits == [(routes.OPERATION_APPLY, "denied", "error=held_changed")]


@pytest.mark.asyncio
async def test_an_apply_that_fails_says_so_and_names_nothing(crew, monkeypatch):
    async def broken(batch: str) -> int:
        raise RuntimeError("private detail")

    monkeypatch.setattr(service, "apply_held_removals", broken)
    request = make_request(crew.state, APPLY, body={"batch": "shown"}, owner=True)

    response = await routes.api_memory_cloud_sync_held_apply(request)

    assert response.status == 503 and _json(response)["code"] == "held_apply_failed"
    assert "private detail" not in response.text
    assert crew.audits == [(routes.OPERATION_APPLY, "denied", "error=RuntimeError")]


def test_the_routes_are_in_every_inventory_and_in_no_internal_or_relayed_set() -> None:
    labels = {
        ("GET", READ): "memory.cloud_sync.held",
        ("POST", APPLY): "memory.cloud_sync.held.apply",
    }
    for route, action in labels.items():
        assert route_access.ROUTES[route].action == action
        assert route_access.ROUTES[route].tier == route_access.UNSTABLE
        # A relayed pane holds a capability, not the owner's place: never forwarded.
        assert route in instance_pane_route_class._DENY_CREDENTIAL
        assert route not in PANE_ALLOW_ROUTES and route not in instance_pane_route_class._ALLOW
        # Not an internal path: the middleware never admits the internal secret here.
        for table in (
            server_internal_paths._STRICT_INTERNAL_API_PATHS,
            server_internal_paths._MIXED_INTERNAL_API_PATHS,
        ):
            assert not internal_path_matches(route[1], table)
