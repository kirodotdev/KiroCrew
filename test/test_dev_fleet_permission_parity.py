"""Dev Fleet's wheel copy declares the host paths its page and its backend call.

The page POSTs five routes the gateway serves under the app's namespace (Open with a
pod token, Create a release worktree, and a fleet row's pod Up, Restart and Down),
Make live and Restart on the gateway's own routes (``POST
/api/gateway/live-target/cutover``, ``POST /api/restart``), and reads the app list
(``GET /api/apps``) for its backend-down banner. Its backend reads the pointer state
and takes removal leases on core's live-target routes with its app token, and POSTs
its pod reads and pinned stops to a sixth app route, ``pod-relay``. The compiled
built-in page called them as dashboard code; an adopted bundle calls through the
scoped client, which refuses an undeclared path. So the wheel copy declares the five
page routes as bare entries (none has a child), the relay and every host route by its
exact entry: a bare ``/api/apps`` would also cover install, uninstall, enable and every
other app's routes, and the pointer and lease routes answer an app token only through
their exact entry. The app repository declares the same list, so its adoption is no
widening (E9). Shipping the copy approves every entry but the relay, which its
``host_grants`` row holds for the owner (``owner_held_api_entries``), as ``pods`` is: the
backend's token reaches it once the owner approves it on the app's page, and an
adoption carries it held.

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
from kiro_crew.apps import builtin_host_grants, manager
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
#: The app routes the page POSTs, each a bare entry: none has a child.
GATEWAY_ROUTES = [
    "/api/apps/dev-fleet/pod-token",
    "/api/apps/dev-fleet/create-release-worktree",
    "/api/apps/dev-fleet/pod-up",
    "/api/apps/dev-fleet/pod-restart",
    "/api/apps/dev-fleet/pod-down",
]
#: The app route the backend POSTs with its app token, declared by its exact entry.
RELAY = "/api/apps/dev-fleet/pod-relay"
RELAY_ENTRY = [f"={RELAY}"]
#: The entries only the owner approves, even on the built-in (``host_grants.py``).
OWNER_HELD_API = RELAY_ENTRY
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
HOST = GATEWAY_ROUTES + RELAY_ENTRY + CORE_ROUTES + POD_HOST_SIGN_IN + ["=/api/apps"]
#: Every host path the page calls (``website/src/apps/dev-fleet``).
PAGE_CALLS = GATEWAY_ROUTES + ["/api/gateway/live-target/cutover", "/api/restart", "/api/apps"]
#: Every host path the backend calls with its app token (``pointer_broker.py``,
#: ``pod_cli.py``).
BACKEND_CALLS = ["/api/gateway/live-target", "/api/gateway/live-target/removal-lease", RELAY]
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
    assert set(GATEWAY_ROUTES) | {RELAY} <= _registered_paths()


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
    refuse an app token that holds anything but their exact entry. The relay, which
    the backend's token calls, is declared by its exact entry too."""
    declared = _shipped()["permissions"]["api"]
    for entry in declared:
        if "/api/gateway" in entry or "/api/restart" in entry or RELAY in entry:
            assert entry.startswith(scope.EXACT_API_ENTRY_MARK), entry
    assert RELAY_ENTRY[0] in declared
    # The exact entry names the relay alone, never a child or a longer name.
    for path in (f"{RELAY}/x", f"{RELAY}x"):
        assert not _matches(declared, path), path


def test_the_copy_contributes_no_frame_point():
    """An app-frame fetch carries the app's claim to its routes past the app-token scope
    check (``apps.app_frame``), so the relay entry's hold binds this copy only while it
    contributes no frame point. A re-pin that adds one fails here first."""
    from kiro_crew.apps.app_frame import registered_frame_points

    contributes = _shipped().get("contributes") or {}
    assert [p for p in registered_frame_points() if contributes.get(p)] == []


def test_the_copy_declares_no_retired_entry():
    assert not set(RETIRED_ROUTES) & set(_shipped()["permissions"]["api"])


def test_the_pinned_commits_list_adopts(registered):
    """The commit the pin names declares the copy's list, host sign-in grant included."""
    assert _shipped()["permissions"]["api"] == OWN + HOST
    assert _shipped()["permissions"]["pods"] is True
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
    widened = _repository_manifest(
        OWN + GATEWAY_ROUTES + RELAY_ENTRY + CORE_ROUTES + POD_HOST_SIGN_IN + ["/api/apps"]
    )
    assert checks.permission_refusal(NAME, widened) == "permission_widening"


def test_the_copy_holds_the_relay_entry_alone_for_the_owner(registered):
    assert builtin_host_grants.owner_held_api_entries(NAME) == frozenset(OWNER_HELD_API)
    assert set(OWNER_HELD_API) <= set(_shipped()["permissions"]["api"])
    stored = manager._read_approved_grants(NAME)
    assert stored is not None
    assert stored["api"] == [e for e in OWN + HOST if e not in OWNER_HELD_API]


def test_the_app_token_reaches_the_list_and_the_backend_routes_alone(registered, monkeypatch):
    """The relay only once the owner approves it; a start keeps that approval."""
    from kiro_crew.apps import host_exec_grants

    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda name: name == NAME)

    def allowed(path: str) -> bool:
        monkeypatch.setattr(scope, "_app_perms_cache", {})
        monkeypatch.setattr(scope, "_app_perms_denied", set())
        return scope.app_token_path_allowed(NAME, path)

    assert allowed("/api/apps")
    for path in BACKEND_CALLS:
        assert allowed(path) is (path != RELAY), path
    for path in UNDECLARED:
        assert not allowed(path), path
    stored = manager._read_approved_grants(NAME)
    assert stored is not None
    # A set naming the relay with no approval of the owner's, as a start before the hold
    # stored it, still holds it back, and the next start leaves it out.
    manager._write_approved_grants(NAME, {**stored, "api": stored["api"] + OWNER_HELD_API})
    assert not allowed(RELAY)
    manager.register_builtin_apps()
    assert not allowed(RELAY)
    assert manager.enable_app(NAME, grants_consent={"api": OWNER_HELD_API, "events": []}).ok
    manager.register_builtin_apps()
    for path in BACKEND_CALLS:
        assert allowed(path), path
    for path in UNDECLARED:
        assert not allowed(path), path
