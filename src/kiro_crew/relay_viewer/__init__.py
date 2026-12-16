"""The Kiro relay viewer: open a remote Crew through the relay, from this machine.

The viewer leg of Remote Control, the other side of :mod:`kiro_crew.relay_client`.
:mod:`~kiro_crew.relay_viewer.cps` lists the Crews a person can open and mints
the access token that opens one. :mod:`~kiro_crew.relay_viewer.browser_origin`
relays an open Crew to a browser tab on an origin of its own, and
:mod:`~kiro_crew.relay_viewer.crew_notices` tells the person once when a team
Crew first shows up in their list. The ``/api/relay-viewer`` routes
(:mod:`kiro_crew.dashboard.handlers.relay_viewer`) call all three, and the
dashboard's middleware chain hands a ``kcr-`` host to ``browser_origin``.
"""

from kiro_crew.relay_viewer.cps import (
    CpsRefused,
    CrewAccessToken,
    CrewEndpoint,
    create_crew_access_token,
    list_crew_endpoints,
)

__all__ = [
    "CpsRefused",
    "CrewAccessToken",
    "CrewEndpoint",
    "create_crew_access_token",
    "list_crew_endpoints",
]
