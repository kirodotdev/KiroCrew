"""Who may call an app's gateway-made calls: the Kiro and the Connection call routes.

Both routes spend a sign-in the host owner holds. ``app_call_caller`` names the
two callers it knows, each positively. The Kiro call route admits both; the
Connection call route admits only ``"backend"`` (``connection_call_routes``):

* **the app's backend**: an app token whose verified claim is exactly the app the
  path names, authenticated as a token (``request["auth_token"]``) and not through
  the internal secret, which a process in an agent sandbox can read;
* **the host owner**: the machine owner's own dashboard session
  (``is_host_owner_dashboard_request``). A Shared Crew teammate is not admitted.
"""

from __future__ import annotations

from aiohttp import web


def is_host_owner(request: web.Request) -> bool:
    """Whether *request* is the host owner's own dashboard session."""
    from kiro_crew.dashboard.handlers.source_providers import (  # noqa: PLC0415
        is_host_owner_dashboard_request,
    )

    return is_host_owner_dashboard_request(request)


def app_call_caller(request: web.Request, name: str) -> str | None:
    """``"backend"`` or ``"owner"`` when *request* may make app *name*'s calls; else None."""
    if request.get("internal_auth") is True:
        return None
    if request.get("app") == name and bool(request.get("auth_token")):
        return "backend"
    return "owner" if is_host_owner(request) else None


__all__ = ["app_call_caller", "is_host_owner"]
