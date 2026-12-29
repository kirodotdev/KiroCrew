"""The pod host sign-in grant is a prefix entry, pinned to its two routes.

An app declares ``/api/pods/host-sign-in/*`` as the owner's grant the host checks
before it lends a pod its sign-in (``core_route_grant``). A prefix entry grants every
route under it, so a later route under ``/api/pods/host-sign-in/`` would widen every
grant that names it; the namespace core serves is pinned to its two routes here.

Owning spec: docs/system-specs/modules/app-kit-platform.md, "Scoped frontend HTTP
transport".
"""

from __future__ import annotations

#: The pod host sign-in routes (``kiro_crew/pod_host_sign_in.py``), granted by one
#: prefix entry.
POD_HOST_SIGN_IN = ["/api/pods/host-sign-in/*"]
#: The only routes the ``POD_HOST_SIGN_IN`` entry may grant.
POD_HOST_SIGN_IN_ROUTES = {
    ("POST", "/api/pods/host-sign-in/token"),
    ("POST", "/api/pods/host-sign-in/refused"),
}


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
