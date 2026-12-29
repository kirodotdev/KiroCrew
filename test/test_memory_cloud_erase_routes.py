"""Only the machine owner's browser can have a Crew's memory deleted from the account.

Two routes carry Remove's "delete its memory from my Kiro account": the one the
removing Crew serves to its dashboard, which asks the Crew that is removed over the
connection it already has, and the one that Crew serves, which runs its own erase.
Both admit the machine owner's dashboard session and nobody that session is lent to,
and the first passes on only what it can read as an erase answer.
"""

from __future__ import annotations

import contextlib
import json
from types import SimpleNamespace

import pytest
from instances_helpers import _enable
from member_memory_helpers import make_request
from test_launch_source_routes import NON_OWNERS, gateway  # noqa: F401 -- the callers; fixture

from kiro_crew.dashboard import (
    instance_memory_erase,
    instance_pane_route_class,
    route_access,
    server_internal_paths,
)
from kiro_crew.dashboard.handlers import memory_cloud_erase as crew_route
from kiro_crew.dashboard.instance_pane_allow_data import PANE_ALLOW_ROUTES
from kiro_crew.dashboard.token_auth import internal_path_matches
from kiro_crew.instances.registry import InstancesRegistry
from kiro_crew.instances.ssh_tunnel_manager import ProxyRequestError
from kiro_crew.memory_cloud_sync import erase

CREW_PATH = "/api/memory/cloud-sync/erase"
HUB_PATH = "/api/instances/{id}/memory-erase"


def _json(response) -> dict:
    return json.loads(response.body)


def _answer(state: str, deleted: int = 0, remaining: int = 0, reason: str = "") -> dict:
    return {"state": state, "deleted": deleted, "remaining": remaining, "reason": reason}


# ── the Crew that is removed ─────────────────────────────────────────────────


@pytest.fixture
def crew(gateway, monkeypatch):  # noqa: F811
    """The removed Crew's route over a synthetic erase; ``steps`` counts the steps run."""
    steps: list[int] = []

    async def audit(request, operation, outcome, resources):
        gateway.audits.append((operation, outcome, resources))

    async def step():
        steps.append(1)
        return _answer(erase.MORE, 50, 70)

    monkeypatch.setattr(crew_route, "_audit", audit)
    monkeypatch.setattr(erase, "erase_step", step)
    gateway.steps = steps
    return gateway


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", NON_OWNERS)
async def test_non_owner_cannot_start_the_erase(crew, monkeypatch, caller):
    if caller == "a Shared Crew teammate":
        from kiro_crew.dashboard.handlers import source_providers

        monkeypatch.setattr(source_providers, "is_owner_dashboard_request", lambda request: True)
    build, stopped_by = NON_OWNERS[caller]

    response = await crew_route.api_memory_cloud_sync_erase(build(crew, CREW_PATH, {}))

    assert response.status == 403 and "state" not in _json(response)
    assert crew.steps == []
    assert crew.audits == [(crew_route.OPERATION, "denied", stopped_by)]


@pytest.mark.asyncio
async def test_the_owner_runs_one_step_and_it_is_audited(crew):
    request = make_request(crew.state, CREW_PATH, body={}, owner=True)

    response = await crew_route.api_memory_cloud_sync_erase(request)

    assert response.status == 200 and _json(response) == _answer(erase.MORE, 50, 70)
    assert crew.steps == [1]
    assert crew.audits == [(crew_route.OPERATION, "success", "state=more deleted=50 reason=")]


@pytest.mark.asyncio
async def test_a_step_that_stopped_is_audited_as_one_that_did_not_finish(crew, monkeypatch):
    async def stopped():
        return _answer(erase.STOPPED, reason="sign_in")

    monkeypatch.setattr(erase, "erase_step", stopped)
    request = make_request(crew.state, CREW_PATH, body={}, owner=True)

    assert _json(await crew_route.api_memory_cloud_sync_erase(request))["reason"] == "sign_in"
    assert crew.audits == [
        (crew_route.OPERATION, "denied", "state=stopped deleted=0 reason=sign_in")
    ]


@pytest.mark.asyncio
async def test_a_step_that_raises_answers_stopped_and_names_nothing(crew, monkeypatch):
    async def broken():
        raise RuntimeError("private detail")

    monkeypatch.setattr(erase, "erase_step", broken)
    request = make_request(crew.state, CREW_PATH, body={}, owner=True)

    response = await crew_route.api_memory_cloud_sync_erase(request)

    assert response.status == 200
    assert _json(response) == _answer(erase.STOPPED, reason="unavailable")
    assert "private detail" not in response.text


# ── the Crew that removes it ─────────────────────────────────────────────────


class Peer:
    """The connection to the Crew that is removed; ``asked`` lists the requests sent."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, str, str]] = []
        self.status = 200
        self.body: bytes = json.dumps(_answer("more", 50, 70)).encode()
        self.error: Exception | None = None

    @contextlib.asynccontextmanager
    async def proxy_request(self, instance_id, method, path, **kwargs):
        self.asked.append((instance_id, method, path))
        if self.error is not None:
            raise self.error
        body = self.body

        async def chunks(_size):
            yield body

        yield SimpleNamespace(status=self.status, content=SimpleNamespace(iter_chunked=chunks))


@pytest.fixture
def hub(gateway, tmp_path, monkeypatch):  # noqa: F811
    """The removing Crew: the instances feature on, one connected Crew in its list."""
    _enable(tmp_path, monkeypatch)
    registry = InstancesRegistry(path=tmp_path / "instances.json")
    crew_id = registry.add(name="Build box", ssh_host="build-box").id
    peer = Peer()
    gateway.state.instances_registry = registry
    gateway.state.instances_manager = peer
    gateway.peer, gateway.crew_id = peer, crew_id
    monkeypatch.setattr(instance_memory_erase, "_audit", lambda *a, **k: None)
    return gateway


def _hub_request(hub, build=None, crew_id=None):
    crew_id = crew_id or hub.crew_id
    path = HUB_PATH.replace("{id}", crew_id)
    if build is None:
        request = make_request(hub.state, path, body={}, owner=True, match_info={"id": crew_id})
    else:
        request = build(hub, path, {})
        request.match_info["id"] = crew_id
    return request


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", NON_OWNERS)
async def test_non_owner_cannot_ask_a_crew_to_erase(hub, monkeypatch, caller):
    if caller == "a Shared Crew teammate":
        from kiro_crew.dashboard.handlers import source_providers

        monkeypatch.setattr(source_providers, "is_owner_dashboard_request", lambda request: True)
    build, stopped_by = NON_OWNERS[caller]

    response = await instance_memory_erase.api_instances_memory_erase(_hub_request(hub, build))

    assert response.status == 403 and "state" not in _json(response)
    assert hub.peer.asked == []
    assert hub.audits == [("instances.memory_erase", "denied", stopped_by)]


@pytest.mark.asyncio
async def test_the_owner_asks_the_crew_for_one_step_over_its_connection(hub):
    response = await instance_memory_erase.api_instances_memory_erase(_hub_request(hub))

    assert response.status == 200 and _json(response) == _answer("more", 50, 70)
    assert hub.peer.asked == [(hub.crew_id, "POST", CREW_PATH)]


@pytest.mark.asyncio
async def test_the_request_carries_no_memory_and_no_credential_to_the_crew(hub, monkeypatch):
    sent: dict = {}

    @contextlib.asynccontextmanager
    async def record(instance_id, method, path, **kwargs):
        sent.update(kwargs)
        raise ProxyRequestError("proxy_peer_not_connected", "not connected", http_status=503)
        yield  # pragma: no cover

    monkeypatch.setattr(hub.peer, "proxy_request", record)
    await instance_memory_erase.api_instances_memory_erase(_hub_request(hub))

    assert sent == {"data": b"{}", "content_type": "application/json"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        ProxyRequestError("proxy_peer_not_connected", "not connected", http_status=503),
        ProxyRequestError("proxy_peer_unreachable", "no answer"),
        ProxyRequestError("proxy_unauthorized", "refused"),
        ConnectionResetError(),
    ],
)
async def test_a_crew_that_cannot_be_reached_deleted_nothing(hub, error):
    hub.peer.error = error

    response = await instance_memory_erase.api_instances_memory_erase(_hub_request(hub))

    assert response.status == 200
    assert _json(response) == _answer("stopped", reason=instance_memory_erase.REASON_UNREACHABLE)


@pytest.mark.asyncio
async def test_a_crew_that_does_not_answer_in_time_is_unreachable(hub, monkeypatch):
    import asyncio

    @contextlib.asynccontextmanager
    async def never(instance_id, method, path, **kwargs):
        await asyncio.Event().wait()
        yield  # pragma: no cover

    monkeypatch.setattr(hub.peer, "proxy_request", never)
    monkeypatch.setattr(instance_memory_erase, "STEP_TIMEOUT_SECS", 0)

    response = await instance_memory_erase.api_instances_memory_erase(_hub_request(hub))

    assert _json(response)["reason"] == instance_memory_erase.REASON_UNREACHABLE


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "reason"),
    [(404, "unsupported"), (405, "unsupported"), (500, "unavailable"), (403, "unavailable")],
)
async def test_a_crew_that_answers_no_erase_deleted_nothing(hub, status, reason):
    hub.peer.status = status

    response = await instance_memory_erase.api_instances_memory_erase(_hub_request(hub))

    assert _json(response) == _answer("stopped", reason=reason)


@pytest.mark.parametrize(
    ("reply", "passed_on"),
    [
        (_answer("done", 20, 0), _answer("done", 20, 0)),
        (_answer("stopped", 4, 0, "sign_in"), _answer("stopped", 4, 0, "sign_in")),
        (_answer("stopped", 0, 0, "sync_forbidden"), _answer("stopped", 0, 0, "sync_forbidden")),
        # A Crew that became a Shared Crew says so, and the hub records that reason.
        (_answer("stopped", 0, 0, "shared_crew"), _answer("stopped", 0, 0, "shared_crew")),
        # A reason this gateway does not know is not passed on as text.
        (_answer("stopped", 0, 0, "<b>call 555</b>"), _answer("stopped", reason="unavailable")),
        (_answer("stopped", 0, 0, ""), _answer("stopped", reason="unavailable")),
        # A reason beside a state that is not stopped is dropped.
        (_answer("done", 1, 0, "sign_in"), _answer("done", 1, 0)),
        # Counts are whole numbers within bounds, or nothing.
        ({"state": "more", "deleted": -3, "remaining": 10**12}, _answer("more", 0, 10_000_000)),
        ({"state": "more", "deleted": "9", "remaining": True}, _answer("more")),
        ({"state": "more", "extra": "x" * 100}, _answer("more")),
        ({"state": "finished"}, _answer("stopped", reason="unavailable")),
        ({"state": ["done"]}, _answer("stopped", reason="unavailable")),
        (["done"], _answer("stopped", reason="unavailable")),
    ],
)
def test_only_what_reads_as_an_erase_answer_is_passed_on(reply, passed_on):
    assert instance_memory_erase.shape_answer(json.dumps(reply).encode()) == passed_on


@pytest.mark.parametrize(
    "reason", [erase.REASON_SHARED, erase.REASON_LOCAL, erase.control.OFF_POLICY]
)
def test_the_reasons_the_erase_names_itself_reach_the_owner_by_name(reason):
    """What `erase.py` answers of its own is recorded and shown as that, not as `unavailable`."""
    reply = json.dumps(_answer(erase.STOPPED, 3, 0, reason)).encode()

    assert instance_memory_erase.shape_answer(reply) == _answer("stopped", 3, 0, reason)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body", [b"", b"<html>", b" " * (instance_memory_erase.REPLY_MAX_BYTES + 1)]
)
async def test_a_reply_that_is_not_an_answer_or_is_too_long_is_not_taken_as_done(hub, body):
    hub.peer.body = body

    response = await instance_memory_erase.api_instances_memory_erase(_hub_request(hub))

    assert _json(response) == _answer("stopped", reason="unavailable")


@pytest.mark.asyncio
async def test_a_crew_that_is_not_in_the_list_is_not_asked(hub):
    request = _hub_request(hub, crew_id="nobody")

    response = await instance_memory_erase.api_instances_memory_erase(request)

    assert response.status == 404 and hub.peer.asked == []


@pytest.mark.asyncio
async def test_with_the_instances_feature_off_no_crew_is_asked(hub, tmp_path, monkeypatch):
    _enable(tmp_path, monkeypatch, enabled=False)

    response = await instance_memory_erase.api_instances_memory_erase(_hub_request(hub))

    assert response.status == 403 and _json(response)["code"] == "instances_disabled"
    assert hub.peer.asked == []


@pytest.mark.asyncio
async def test_without_a_tunnel_manager_the_route_says_so(hub):
    hub.state.instances_manager = None

    response = await instance_memory_erase.api_instances_memory_erase(_hub_request(hub))

    assert response.status == 503


# ── the inventories ──────────────────────────────────────────────────────────


def test_the_routes_are_in_every_inventory_and_in_no_internal_or_relayed_set() -> None:
    labels = {
        ("POST", CREW_PATH): "memory.cloud_sync.erase",
        ("POST", HUB_PATH): "instances.memory_erase",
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
            assert not internal_path_matches(route[1].replace("{id}", "x"), table)


def test_the_browsers_proxy_to_a_crew_does_not_reach_its_erase() -> None:
    """Only this gateway's own route asks a Crew to erase; the chat proxy never does."""
    from kiro_crew.dashboard import handlers_instances

    for method in ("POST", "GET"):
        path, reason = handlers_instances._proxy_canonical_path(CREW_PATH.lstrip("/"), method)
        assert path == "" and reason, method
