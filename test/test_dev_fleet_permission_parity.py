"""Dev Fleet's wheel copy declares the host paths its page and its backend call.

The page POSTs routes the gateway serves under the app's namespace (Open with a pod
token, Create a release worktree, the pod Up / Restart / Down buttons), Make live and Restart on the gateway's own
routes (``POST /api/gateway/live-target/cutover``, ``POST /api/restart``), and reads
the app list (``GET /api/apps``) for its backend-down banner. Its backend reads the
pointer state and takes removal leases on core's live-target routes with its app
token, and relays its service-manager reads through the app's ``pod-relay`` route,
declared by its exact entry. The compiled built-in page called them as dashboard code; an adopted bundle
calls through the scoped client, which refuses an undeclared path. So the wheel copy
declares the two app routes as bare entries (neither has a child) and every host
route by its exact entry: a bare ``/api/apps`` would also cover install, uninstall,
enable and every other app's routes, and the pointer and lease routes answer an app
token only through their exact entry. The app repository declares the same list, so
its adoption is no widening (E9).

Make live and Restart once had routes of their own in the app's namespace
(``make-live``, ``restart-gateway``). No route serves them, and neither the copy nor
the commit the adoption pin names declares them.

The pod host sign-in grant is a prefix entry, so it also grants any later route under
``/api/pods/host-sign-in/``; the namespace is pinned to its two routes here.

Owning spec: docs/system-specs/modules/app-kit-platform.md, "Scoped frontend HTTP
transport".
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from kiro_crew.apps import builtin_adoption_checks as checks
from kiro_crew.apps import manager
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.dashboard import token_auth_app_scope as scope

NAME = "dev-fleet"
ROOT = Path(__file__).resolve().parents[1]
SHIPPED = ROOT / "src" / "kiro_crew" / "apps" / "builtins" / "dev_fleet" / "app.json"
OWN = ["/apps/dev-fleet/api", "/apps/dev-fleet/api/*"]
#: Declared by no copy any more; no route serves them.
RETIRED_ROUTES = [
    "/api/apps/dev-fleet/make-live",
    "/api/apps/dev-fleet/restart-gateway",
]
GATEWAY_ROUTES = [
    "/api/apps/dev-fleet/pod-token",
    "/api/apps/dev-fleet/create-release-worktree",
    "/api/apps/dev-fleet/pod-up",
    "/api/apps/dev-fleet/pod-restart",
    "/api/apps/dev-fleet/pod-down",
]
#: The app's own in-gateway route its backend calls, by its exact entry.
RELAY_ROUTE = "/api/apps/dev-fleet/pod-relay"
#: The gateway's own routes, each by its exact entry.
CORE_ROUTES = [
    "=/api/gateway/live-target/cutover",
    "=/api/gateway/live-target",
    "=/api/gateway/live-target/removal-lease",
    "=/api/restart",
]
#: The pod host sign-in routes (``kiro_crew/pod_host_sign_in.py``): the page never
#: calls them; the entry is the owner's grant the host checks before it lends a pod
#: its sign-in (``core_route_grant``), so it is declared, not in ``PAGE_CALLS``.
POD_HOST_SIGN_IN = ["/api/pods/host-sign-in/*"]
#: The only routes the ``POD_HOST_SIGN_IN`` entry may grant.
POD_HOST_SIGN_IN_ROUTES = {
    ("POST", "/api/pods/host-sign-in/token"),
    ("POST", "/api/pods/host-sign-in/refused"),
}
HOST = (
    GATEWAY_ROUTES
    + [scope.EXACT_API_ENTRY_MARK + RELAY_ROUTE]
    + CORE_ROUTES
    + POD_HOST_SIGN_IN
    + ["=/api/apps"]
)
#: Every host path the page calls (``website/src/apps/dev-fleet``).
PAGE_CALLS = GATEWAY_ROUTES + ["/api/gateway/live-target/cutover", "/api/restart", "/api/apps"]
#: Every host path the backend calls with its app token (``pointer_broker.py``).
BACKEND_CALLS = [
    "/api/gateway/live-target",
    "/api/gateway/live-target/removal-lease",
    RELAY_ROUTE,
]
#: Neighbours of those paths no declaration names.
UNDECLARED = [
    "/api/apps/install",
    "/api/apps/registry/install",
    "/api/apps/other-app/enable",
    "/api/apps/other-app/config",
    "/api/appsx",
    "/api/apps/",
    "/api/sessions",
    "/api/gateway",
    "/api/gateway/live-target/other",
    "/api/gateway/live-target/cutover/x",
    "/api/restart/when-idle",
]


def _shipped() -> dict:
    return json.loads(SHIPPED.read_text(encoding="utf-8"))


@pytest.fixture
def registered(tmp_path, monkeypatch):
    """The real wheel copy registered as a built-in in an isolated data home."""
    home = tmp_path / "kirocrew-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    shipped = _shipped()
    monkeypatch.setattr(manager, "_BUILTIN_APPS", [])
    monkeypatch.setattr(manager, "discover_builtin_apps", lambda *a, **k: [shipped])
    monkeypatch.setattr(manager, "_edition_builtin_apps", lambda: [])
    manager.register_builtin_apps()
    return shipped


def _repository_manifest(api: list[str]) -> AppManifest:
    """The app repository's manifest: the wheel copy's, with *api* as its grant."""
    data = copy.deepcopy(_shipped())
    data["permissions"]["api"] = api
    return AppManifest.from_dict(data)


def _matches(declared: list[str], path: str) -> bool:
    return any(scope._api_pattern_matches(p, path) for p in declared)


def _registered_paths() -> set[str]:
    from aiohttp import web

    from kiro_crew.apps.builtins.dev_fleet import gateway_routes

    app = web.Application()
    gateway_routes.register_routes(app)
    return {r.resource.canonical for r in app.router.routes()}


def test_every_gateway_route_the_page_posts_is_a_registered_route():
    """Each declared route is one the gateway registers, so none names a typo."""
    assert set(GATEWAY_ROUTES) | {RELAY_ROUTE} <= _registered_paths()


def test_the_retired_entries_are_served_by_no_route():
    assert not set(RETIRED_ROUTES) & _registered_paths()


def test_every_host_path_the_page_and_backend_call_is_declared_and_no_neighbour_is():
    declared = _shipped()["permissions"]["api"]
    for path in PAGE_CALLS + BACKEND_CALLS:
        assert _matches(declared, path), path
    for path in UNDECLARED:
        assert not _matches(declared, path), path


def test_the_core_routes_are_declared_by_their_exact_entry_alone():
    """A broad entry would reach every gateway route, and the pointer and lease routes
    refuse an app token that holds anything but their exact entry."""
    declared = _shipped()["permissions"]["api"]
    for entry in declared:
        if "/api/gateway" in entry or "/api/restart" in entry:
            assert entry.startswith(scope.EXACT_API_ENTRY_MARK), entry


def test_the_copy_declares_no_retired_entry():
    assert not set(RETIRED_ROUTES) & set(_shipped()["permissions"]["api"])


def test_the_pinned_commits_list_adopts(registered):
    """The commit the pin names declares the copy's list, host sign-in grant included."""
    manifest = _repository_manifest(OWN + HOST)
    assert checks.permission_refusal(NAME, manifest) is None


def test_the_host_sign_in_namespace_holds_exactly_its_two_routes():
    """The prefix entry grants every route under it, so a new one must widen on purpose."""
    from aiohttp import web

    from kiro_crew.dashboard.routes import register_all

    app = web.Application()
    register_all(app)
    prefix = POD_HOST_SIGN_IN[0].removesuffix("*")
    served = {
        (r.method, r.resource.canonical)
        for r in app.router.routes()
        if r.method != "HEAD" and r.resource is not None and r.resource.canonical.startswith(prefix)
    }
    assert served == POD_HOST_SIGN_IN_ROUTES


def test_a_bare_app_list_entry_is_still_a_widening(registered):
    widened = _repository_manifest(OWN + GATEWAY_ROUTES + CORE_ROUTES + ["/api/apps"])
    assert checks.permission_refusal(NAME, widened) == "permission_widening"


def test_the_app_token_reaches_the_list_and_the_backend_routes_alone(registered, monkeypatch):
    from kiro_crew.apps import host_exec_grants

    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda name: name == NAME)
    monkeypatch.setattr(scope, "_app_perms_cache", {})
    monkeypatch.setattr(scope, "_app_perms_denied", set())
    assert scope.app_token_path_allowed(NAME, "/api/apps")
    for path in BACKEND_CALLS:
        assert scope.app_token_path_allowed(NAME, path), path
    for path in UNDECLARED:
        assert not scope.app_token_path_allowed(NAME, path), path
