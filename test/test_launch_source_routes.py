"""Only the machine owner's browser can list memory sources for a launch."""

import json
from types import SimpleNamespace

import pytest
from member_memory_helpers import make_request
from memory_cloud_sync_helpers import sync_on_home  # noqa: F401 -- fixture

from kiro_crew.dashboard import instance_pane_route_class, route_access, server_internal_paths
from kiro_crew.dashboard.handlers import launch_sources as routes
from kiro_crew.dashboard.instance_pane_allow_data import PANE_ALLOW_ROUTES
from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_MARKER
from kiro_crew.dashboard.token_auth import internal_path_matches
from kiro_crew.memory_cloud_sync import launch_sources


@pytest.fixture(autouse=True)
def _the_owner_turned_sync_on(sync_on_home):  # noqa: F811 -- the imported fixture
    """Account memory sync is off by default; these tests are of a home that has it on."""


SOURCE = "c" * 32
LIST = "/api/memory/cloud-restore/instances"
LOAD = "/api/memory/cloud-restore"


@pytest.fixture
def gateway(monkeypatch):
    """A dashboard state with an owner and a synthetic source catalog."""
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

    async def sources():
        return [{"id": SOURCE, "name": "Parent", "synced_at": None}], ""

    monkeypatch.setattr(launch_sources, "launch_sources", sources)
    return SimpleNamespace(state=SimpleNamespace(owner_id="owner"), audits=audits)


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
async def test_non_owner_cannot_read_source_catalog(gateway, monkeypatch, caller):
    if caller == "a Shared Crew teammate":
        from kiro_crew.dashboard.handlers import source_providers

        monkeypatch.setattr(source_providers, "is_owner_dashboard_request", lambda request: True)

    async def unexpected():
        pytest.fail("listed before the owner gate")

    monkeypatch.setattr(launch_sources, "launch_sources", unexpected)
    build, stopped_by = NON_OWNERS[caller]
    response = await routes.api_memory_cloud_restore_instances(build(gateway, LIST, None))
    assert response.status == 403
    assert "instances" not in _json(response)
    assert gateway.audits == [("memory.cloud_restore.list", "denied", stopped_by)]


@pytest.mark.asyncio
async def test_owner_reads_only_the_launch_catalog(gateway):
    response = await routes.api_memory_cloud_restore_instances(_owner(gateway, LIST))
    assert response.status == 200
    assert _json(response) == {
        "instances": [{"id": SOURCE, "name": "Parent", "synced_at": None}],
        "reason": "",
    }


def test_the_routes_are_in_every_inventory_and_in_no_internal_or_relayed_set() -> None:
    assert ("POST", LOAD) not in route_access.ROUTES
    labels = {
        ("GET", LIST): "memory.cloud_restore.list",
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


@pytest.mark.asyncio
async def test_disabled_owner_list_never_imports_the_catalog(gateway, monkeypatch):
    import builtins

    from kiro_crew.memory_cloud_sync import control

    original = builtins.__import__

    def guard(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "kiro_crew.memory_cloud_sync" and set(fromlist or ()) & {
            "launch_sources",
            "cloud",
        }:
            pytest.fail("loaded cloud implementation before feature admission")
        return original(name, globals, locals, fromlist, level)

    monkeypatch.setattr(control, "refusal", lambda **kw: control.OFF_SETTING)
    monkeypatch.setattr(builtins, "__import__", guard)
    response = await routes.api_memory_cloud_restore_instances(_owner(gateway, LIST))
    assert _json(response) == {"instances": [], "reason": "sync_off"}
