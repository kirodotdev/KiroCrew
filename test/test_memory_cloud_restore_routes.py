"""The first-run memory load's two routes: who may call them, and what they answer.

The load itself is ``test_memory_cloud_sync_restore_live.py``. Here the routes get a
request in each shape the gateway's auth middleware publishes, and a stand-in for the
load, so a refusal is seen to happen before anything is read.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from types import SimpleNamespace

import pytest
from member_memory_helpers import env, make_request  # noqa: F401 -- dependency of home
from test_memory_cloud_sync_restore_live import (  # noqa: F401
    ROWS,
    SOURCE,
    Remote,
    _jsonl,
    registered_destination,
)

from kiro_crew.dashboard import instance_pane_route_class, route_access, server_internal_paths
from kiro_crew.dashboard.handlers import memory_cloud_restore as routes
from kiro_crew.dashboard.instance_pane_allow_data import PANE_ALLOW_ROUTES
from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_MARKER
from kiro_crew.dashboard.token_auth import internal_path_matches
from kiro_crew.memory_cloud_sync import cloud, control, restore_live
from kiro_crew.memory_cloud_sync.restore_snapshot import InvalidSnapshot
from kiro_crew.testing.synthetic_credentials import SAMPLE_SLACK_BOT_TOKEN

LIST = "/api/memory/cloud-restore/instances"
LOAD = "/api/memory/cloud-restore"


@pytest.fixture
def gateway_auth(monkeypatch):
    """A dashboard state with an owner, a finished boot migration, and a recorded load."""
    audits: list[tuple[str, str, str]] = []

    async def audit(request, operation, outcome, resources):
        audits.append((operation, outcome, resources))

    async def owner_gate_audit(request, operation):
        from kiro_crew.dashboard.handlers.source_providers import is_owner_dashboard_request

        if is_owner_dashboard_request(request):
            return None
        audits.append((operation, "denied", "non_owner_block"))
        return routes._error(403, "owner_only", "owner authorization required")

    monkeypatch.setattr(routes, "_audit", audit)
    monkeypatch.setattr(routes, "require_owner_dashboard_request", owner_gate_audit)
    # The answer is the same on every host the suite runs on; one test turns it off.
    monkeypatch.setattr(control, "host_can_restore", lambda: True)
    state = SimpleNamespace(owner_id="owner", _memory_boot_migrating=lambda: False)
    return SimpleNamespace(state=state, audits=audits, calls=[])


@pytest.fixture
def gateway(monkeypatch, gateway_auth):
    calls = gateway_auth.calls

    async def sources(migrating):
        calls.append(("sources", migrating))
        return [{"id": SOURCE, "name": "Old laptop", "synced_at": 1_800_000_000}], ""

    async def load(instance_id, migrating):
        calls.append(("load", instance_id, migrating))
        return {
            "loaded": 7,
            "crewmates_added": 1,
            "status": "restart_required",
            "instanceId": instance_id,
            "importedRecords": 7,
        }

    monkeypatch.setattr(restore_live, "sources", sources)
    monkeypatch.setattr(restore_live, "load", load)
    monkeypatch.setattr(restore_live, "read_record", lambda: {})
    return gateway_auth


def _request(gateway, path, *, body=None, **shape):
    return make_request(gateway.state, path, body=body, **shape)


def _owner(gateway, path, body=None):
    return _request(gateway, path, body=body, owner=True)


def _json(response) -> dict:
    return json.loads(response.body)


# ── who may call ─────────────────────────────────────────────────────────────


def _with_header(request, name: str, value: str):
    """*request* with one more header and the same published claims."""
    clone = request.clone(headers={**request.headers, name: value})
    for key in ("user", "app", "internal_auth"):
        if key in request:
            clone[key] = request[key]
    return clone


def _internal(gateway, path, body):
    return _request(gateway, path, body=body, internal=True, session="chat:alice")


def _secret_header(gateway, path, body):
    # Even beside the owner's own claims: the header marks the internal transport.
    return _with_header(_request(gateway, path, body=body, owner=True), "X-Internal-Secret", "x")


def _agent_socket(gateway, path, body):
    from kiro_crew.dashboard.agent_ipc import GRANT_KEY

    request = _request(gateway, path, body=body, owner=True)
    request[GRANT_KEY] = object()
    return request


def _app_token(gateway, path, body):
    request = _request(gateway, path, body=body, owner=True)
    request["app"] = "some-app"
    return request


def _app_backend(gateway, path, body):
    request = _request(gateway, path, body=body, internal=True)
    request["app"] = "some-app"
    return request


def _relayed_pane(gateway, path, body):
    # The relay forwards the owner's own session for whoever holds the capability.
    return _with_header(_request(gateway, path, body=body, owner=True), PANE_RELAY_MARKER, "1")


def _teammate(gateway, path, body):
    return _request(gateway, path, body=body, owner=True, owner_subject="teammate")


def _other_session(gateway, path, body):
    return _request(gateway, path, body=body, owner=True, owner_subject="telegram:someone")


def _unauthenticated(gateway, path, body):
    return _request(gateway, path, body=body)


#: Each caller class, and the refusal that stops it (the audit row's ``resources``).
NON_OWNERS = {
    "an agent or MCP server with the internal secret": (_internal, "internal_caller"),
    "a caller that only presents the secret header": (_secret_header, "internal_caller"),
    "an agent-socket capability": (_agent_socket, "internal_caller"),
    "an app token": (_app_token, "app_token"),
    "an app's own backend": (_app_backend, "internal_caller"),
    "a pane relayed for a capability holder": (_relayed_pane, "relayed_pane"),
    "a Shared Crew teammate": (_teammate, "teammate"),
    "another dashboard session": (_other_session, "non_owner_block"),
    "a request no auth published": (_unauthenticated, "non_owner_block"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", NON_OWNERS)
@pytest.mark.parametrize(
    "path, body",
    [(LIST, None), (LIST + "?for_launch=1", None), (LOAD, {"instance_id": SOURCE})],
)
async def test_every_caller_but_the_owners_own_browser_is_refused_before_anything_is_read(
    gateway, monkeypatch, caller, path, body
) -> None:
    if caller == "a Shared Crew teammate":
        # The owner gate admits a teammate on most routes; this one is the machine owner's.
        from kiro_crew.dashboard.handlers import source_providers

        monkeypatch.setattr(source_providers, "is_owner_dashboard_request", lambda request: True)
    monkeypatch.setattr(restore_live, "read_record", lambda: pytest.fail("read before the gate"))
    build, stopped_by = NON_OWNERS[caller]
    request = build(gateway, path, body)
    listing = body is None
    handler = (
        routes.api_memory_cloud_restore_instances if listing else routes.api_memory_cloud_restore
    )

    response = await handler(request)

    assert response.status == 403
    answer = _json(response)
    assert answer["code"] == ("app_token_forbidden" if stopped_by == "app_token" else "owner_only")
    assert "instances" not in answer and "loaded" not in answer
    assert gateway.calls == []
    operation = routes.OPERATION_LIST if listing else routes.OPERATION_LOAD
    assert gateway.audits == [(operation, "denied", stopped_by)]


@pytest.mark.asyncio
async def test_the_owners_own_browser_session_is_admitted(gateway) -> None:
    assert await routes.owner_browser_refusal(_owner(gateway, LOAD, {}), "op") is None
    # No owner is configured on a fresh install: the local bootstrap identity is the owner.
    gateway.state.owner_id = ""
    local = _request(gateway, LOAD, body={}, owner=True, owner_subject="local-app")
    assert await routes.owner_browser_refusal(local, "op") is None
    assert gateway.audits == []


def test_the_routes_are_in_every_inventory_and_in_no_internal_or_relayed_set() -> None:
    labels = {
        ("GET", LIST): "memory.cloud_restore.list",
        ("POST", LOAD): "memory.cloud_restore.load",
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
    assert (routes.OPERATION_LIST, routes.OPERATION_LOAD) == tuple(labels.values())


# ── the list ─────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_list_answers_the_instances_and_the_gateways_migration_state(gateway) -> None:
    response = await routes.api_memory_cloud_restore_instances(_owner(gateway, LIST))
    assert response.status == 200
    assert _json(response) == {
        "instances": [{"id": SOURCE, "name": "Old laptop", "synced_at": 1_800_000_000}],
        "reason": "",
        "retry": "",
        "can_restore": True,
        "terminal_restore": True,
        "loaded": None,
        "interrupted": "",
    }
    assert gateway.calls == [("sources", False)]
    gateway.state._memory_boot_migrating = lambda: True
    await routes.api_memory_cloud_restore_instances(_owner(gateway, LIST))
    del gateway.state._memory_boot_migrating  # memory has not started in this gateway yet
    await routes.api_memory_cloud_restore_instances(_owner(gateway, LIST))
    assert gateway.calls[1:] == [("sources", True), ("sources", None)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reason",
    [
        restore_live.NOT_SIGNED_IN,
        restore_live.NO_INSTANCES,
        restore_live.NOT_EMPTY,
        restore_live.SYNC_OFF,
        restore_live.SYNC_FORBIDDEN,
    ],
)
async def test_an_empty_list_carries_its_reason(gateway, monkeypatch, reason) -> None:
    async def none(migrating):
        return [], reason

    monkeypatch.setattr(restore_live, "sources", none)
    response = await routes.api_memory_cloud_restore_instances(_owner(gateway, LIST))
    assert response.status == 200
    answer = _json(response)
    assert answer == {
        "instances": [],
        "reason": reason,
        "retry": answer["retry"],
        "can_restore": True,
        "terminal_restore": answer["terminal_restore"],
        "loaded": None,
        "interrupted": "",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "found, reason, retry",
    [
        ([], restore_live.NO_INSTANCES, "ask"),
        ([], restore_live.MIGRATION_RUNNING, "auto"),
        ([], "cloud_unavailable", "ask"),
        ([{"id": SOURCE, "name": "Old laptop", "synced_at": 1_800_000_000}], "", ""),
    ],
)
async def test_a_refused_activation_is_named_apart_and_the_lists_reason_survives(
    gateway, monkeypatch, found, reason, retry
) -> None:
    """``reason`` and ``retry`` stay the list's; the activation's code has its own field."""

    async def listed(migrating):
        return found, reason

    failure = dict(
        status="activation_failed",
        reason=restore_live.SIGN_IN_CHANGED,
        stage_kept=False,
        instanceId=SOURCE,
        importedRecords=3,
    )
    monkeypatch.setattr(restore_live, "sources", listed)
    monkeypatch.setattr(restore_live, "activation_failure", lambda: failure)
    response = await routes.api_memory_cloud_restore_instances(_owner(gateway, LIST))
    assert response.status == 200
    assert _json(response) == {
        "instances": found,
        "reason": reason,
        "retry": retry,
        "can_restore": True,
        "terminal_restore": True,
        "loaded": None,
        "interrupted": "",
        "status": "activation_failed",
        "activation_reason": restore_live.SIGN_IN_CHANGED,
        "stage_kept": False,
        "instanceId": SOURCE,
        "importedRecords": 3,
    }
    # The record the activation wrote is read, never rewritten.
    assert failure["reason"] == restore_live.SIGN_IN_CHANGED


@pytest.mark.asyncio
async def test_an_answer_without_a_refused_activation_carries_no_activation_reason(
    gateway, monkeypatch
) -> None:
    monkeypatch.setattr(
        restore_live,
        "read_record",
        lambda: {
            "state": restore_live.restore_record.STATE_PENDING,
            "destination": "generation",
            "source_id": SOURCE,
            "count": 3,
        },
    )
    answer = _json(await routes.api_memory_cloud_restore_instances(_owner(gateway, LIST)))
    assert answer["status"] == "restart_required"
    assert "activation_reason" not in answer
    assert answer["reason"] == ""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reason, retry, terminal",
    [
        # Clears by itself: the page asks again without the owner.
        (restore_live.MIGRATION_RUNNING, "auto", True),
        (restore_live.SYNC_PENDING, "auto", True),
        (restore_live.IN_PROGRESS, "auto", True),
        # The owner can change it elsewhere: the page offers a retry.
        (restore_live.NOT_SIGNED_IN, "ask", True),
        (restore_live.NO_INSTANCES, "ask", True),
        (restore_live.UNAVAILABLE, "ask", True),
        (restore_live.SYNC_OFF, "ask", False),
        ("cloud_unavailable", "ask", True),
        ("sync_disabled", "ask", True),
        # Nothing to retry in this home. The terminal builds a separate one.
        (restore_live.NOT_EMPTY, "", True),
        (restore_live.ALREADY_LOADED, "", True),
        (restore_live.PROVIDER_MANAGED, "", True),
        (restore_live.UNSUPPORTED, "", True),
        (restore_live.INTERRUPTED, "", True),
        (restore_live.SHARED_CREW, "", False),
        (restore_live.SYNC_FORBIDDEN, "", False),
    ],
)
async def test_the_list_says_how_the_page_comes_back_from_each_reason(
    gateway, monkeypatch, reason, retry, terminal
) -> None:
    async def none(migrating):
        return [], reason

    monkeypatch.setattr(restore_live, "sources", none)
    answer = _json(await routes.api_memory_cloud_restore_instances(_owner(gateway, LIST)))
    assert (answer["reason"], answer["retry"], answer["terminal_restore"]) == (
        reason,
        retry,
        terminal,
    )


def test_every_reason_the_list_can_answer_is_classified() -> None:
    """A new refusal code is a decision about the page: retried, asked for, or final."""
    codes = {
        value
        for name, value in vars(restore_live).items()
        if name.isupper() and isinstance(value, str) and value in routes._REFUSALS
    }
    codes.add(restore_live.NO_INSTANCES)
    asked = {
        restore_live.NOT_SIGNED_IN,
        restore_live.SIGN_IN_CHANGED,
        restore_live.UNAVAILABLE,
        restore_live.INVALID_INSTANCE,
        restore_live.OWN_INSTANCE,
        restore_live.NO_INSTANCES,
        restore_live.SYNC_OFF,
    }
    assert codes == restore_live.CLEARS_ALONE | restore_live.FINAL | asked
    assert {restore_live.retry_of(code) for code in asked} == {"ask"}
    assert restore_live.retry_of("") == ""


@pytest.mark.asyncio
async def test_the_list_says_when_this_host_cannot_restore_at_all(gateway, monkeypatch) -> None:
    """The page then offers neither its own load nor the terminal command."""

    async def none(migrating):
        return [], restore_live.UNSUPPORTED

    monkeypatch.setattr(restore_live, "sources", none)
    monkeypatch.setattr(control, "host_can_restore", lambda: False)
    answer = _json(await routes.api_memory_cloud_restore_instances(_owner(gateway, LIST)))
    assert (answer["can_restore"], answer["terminal_restore"]) == (False, False)
    assert (answer["reason"], answer["retry"]) == (restore_live.UNSUPPORTED, "")


@pytest.mark.skipif(os.name != "posix", reason="requires staged POSIX restore")
def test_confirm_and_reload_report_durable_progress_without_reimporting(gateway_auth, home):
    home.remote = Remote(_jsonl(ROWS))
    expected = {"instanceId": SOURCE, "importedRecords": len(ROWS)}

    async def confirm():
        return await routes.api_memory_cloud_restore(
            _owner(gateway_auth, LOAD, {"instance_id": SOURCE})
        )

    async def poll():
        response = await routes.api_memory_cloud_restore_instances(_owner(gateway_auth, LIST))
        assert response.status == 200
        return _json(response)

    response = asyncio.run(confirm())
    assert response.status == 200
    assert _json(response) == {
        "ok": True,
        "loaded": len(ROWS),
        "crewmates_added": 0,
        "status": "restart_required",
        **expected,
    }
    for _ in range(2):  # Both reload and polling read the same durable receipt.
        pending = asyncio.run(poll())
        assert {k: pending[k] for k in (*expected, "status")} == {
            **expected,
            "status": "restart_required",
        }
        assert pending["instances"] == [] and pending["loaded"] is None
    home.close_stores()
    home.activate()
    completed = asyncio.run(poll())
    assert {k: completed[k] for k in (*expected, "status")} == {**expected, "status": "completed"}
    assert completed["instances"] == [] and completed["loaded"]["count"] == len(ROWS)
    assert home.remote.downloads == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure, reason",
    [
        (cloud.CloudError("ListMemories", cloud.KIND_SIGN_IN), "not_signed_in"),
        (cloud.CloudError("RestoreLogin", "kiro_region_unsupported"), "region_unsupported"),
        (cloud.CloudError("ListMemories", cloud.KIND_THROTTLED), "cloud_unavailable"),
        (
            RuntimeError(f"GET https://example.invalid/?token={SAMPLE_SLACK_BOT_TOKEN}"),
            "cloud_unavailable",
        ),
    ],
)
async def test_a_list_that_cannot_be_read_is_a_reason_not_an_upstream_message(
    gateway, monkeypatch, caplog, failure, reason
) -> None:
    async def fails(migrating):
        raise failure

    monkeypatch.setattr(restore_live, "sources", fails)
    with caplog.at_level(logging.DEBUG):
        response = await routes.api_memory_cloud_restore_instances(_owner(gateway, LIST))
    assert response.status == 200
    assert _json(response) == {
        "instances": [],
        "reason": reason,
        "retry": "ask",
        "can_restore": True,
        "terminal_restore": True,
        "loaded": None,
        "interrupted": "",
    }
    assert SAMPLE_SLACK_BOT_TOKEN not in response.text and SAMPLE_SLACK_BOT_TOKEN not in caplog.text
    assert "example.invalid" not in caplog.text


# ── the load ─────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_confirm_returns_a_restart_required_receipt(gateway) -> None:
    response = await routes.api_memory_cloud_restore(_owner(gateway, LOAD, {"instance_id": SOURCE}))
    assert response.status == 200
    assert _json(response) == {
        "ok": True,
        "loaded": 7,
        "crewmates_added": 1,
        "status": "restart_required",
        "instanceId": SOURCE,
        "importedRecords": 7,
    }
    assert gateway.calls == [("load", SOURCE, False)]
    assert gateway.audits == [(routes.OPERATION_LOAD, "success", "records=7")]


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{}, {"instance_id": 7}, {"instance_id": None}, {"path": "/x"}])
async def test_the_load_takes_an_instance_id_and_nothing_else(gateway, body) -> None:
    response = await routes.api_memory_cloud_restore(_owner(gateway, LOAD, body))
    assert response.status == 400 and _json(response)["code"] == "invalid_instance"
    assert gateway.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "code, status",
    [
        (restore_live.NOT_SIGNED_IN, 409),
        (restore_live.SIGN_IN_CHANGED, 409),
        (restore_live.NOT_EMPTY, 409),
        (restore_live.ALREADY_LOADED, 409),
        (restore_live.SHARED_CREW, 409),
        (restore_live.PROVIDER_MANAGED, 409),
        (restore_live.MIGRATION_RUNNING, 503),
        (restore_live.SYNC_PENDING, 503),
        (restore_live.UNAVAILABLE, 503),
        (restore_live.CREWMATE_CONFLICT, 409),
        (restore_live.INVALID_INSTANCE, 400),
        (restore_live.OWN_INSTANCE, 400),
        (restore_live.IN_PROGRESS, 409),
        (restore_live.UNSUPPORTED, 409),
        (restore_live.SYNC_OFF, 409),
        (restore_live.SYNC_FORBIDDEN, 403),
    ],
)
async def test_a_refused_load_answers_its_code_with_fixed_wording(
    gateway, monkeypatch, code, status
) -> None:
    async def refuse(instance_id, migrating):
        raise restore_live.LoadRefused(code)

    monkeypatch.setattr(restore_live, "load", refuse)
    response = await routes.api_memory_cloud_restore(_owner(gateway, LOAD, {"instance_id": SOURCE}))
    answer = _json(response)
    assert (response.status, answer["code"]) == (status, code)
    assert answer["error"] == routes._REFUSALS[code][1] and set(answer) == {"error", "code"}
    assert gateway.audits == [(routes.OPERATION_LOAD, "denied", code)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure, status, code",
    [
        (InvalidSnapshot(4711), 422, "invalid_snapshot"),
        (cloud.CloudError("ListMemories", cloud.KIND_CONFLICT), 409, "source_changed"),
        (cloud.CloudError("FilesDownload", cloud.KIND_GONE), 409, "snapshot_expired"),
        (cloud.CloudError("GetMemory", cloud.KIND_NOT_FOUND), 404, "not_found"),
        (cloud.CloudError("Restore", cloud.KIND_ACCOUNT_UNVERIFIED), 409, "account_unverified"),
        (cloud.CloudError("Restore", cloud.KIND_FORBIDDEN), 409, "forbidden"),
        (cloud.CloudError("RestoreLogin", cloud.KIND_SIGN_IN), 409, "not_signed_in"),
        (cloud.CloudError("FilesDownload", cloud.KIND_UNAVAILABLE), 502, "cloud_unavailable"),
        (cloud.CloudError("FilesDownload", cloud.KIND_INVALID), 502, "cloud_unavailable"),
        (OSError(f"/srv/crew-data/crew/memory.db: {SAMPLE_SLACK_BOT_TOKEN}"), 500, "failed"),
    ],
)
async def test_a_failed_load_says_why_in_fixed_words_and_leaks_nothing(
    gateway, monkeypatch, caplog, failure, status, code
) -> None:
    async def fail(instance_id, migrating):
        raise failure

    monkeypatch.setattr(restore_live, "load", fail)
    with caplog.at_level(logging.DEBUG):
        response = await routes.api_memory_cloud_restore(
            _owner(gateway, LOAD, {"instance_id": SOURCE})
        )
    answer = _json(response)
    assert (response.status, answer["code"]) == (status, code) and set(answer) == {"error", "code"}
    # Neither a line number, a path, an upstream operation nor a credential gets out.
    for leaked in ("4711", "/srv/crew-data", "memory.db", SAMPLE_SLACK_BOT_TOKEN, "FilesDownload"):
        assert leaked not in response.text and leaked not in caplog.text
    assert gateway.audits == [(routes.OPERATION_LOAD, "error", code)]


@pytest.mark.asyncio
async def test_launch_picker_skips_parent_destination_state(gateway, monkeypatch):
    async def launch_sources():
        return [{"id": SOURCE, "name": "Parent", "synced_at": None}], ""

    monkeypatch.setattr(restore_live, "launch_sources", launch_sources)
    monkeypatch.setattr(routes, "_recorded", lambda: pytest.fail("read parent restore state"))
    response = await routes.api_memory_cloud_restore_instances(
        _owner(gateway, LIST + "?for_launch=1")
    )
    assert response.status == 200
    assert _json(response) == {
        "instances": [{"id": SOURCE, "name": "Parent", "synced_at": None}],
        "reason": "",
        "retry": "",
        "can_restore": False,
        "terminal_restore": False,
        "loaded": None,
        "interrupted": "",
    }
    assert gateway.calls == []
