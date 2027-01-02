"""``/api/health`` and ``/api/live``: the gateway answers, and who it is for a local caller.

Both routes give the one body :func:`_liveness_payload` builds, so a caller that reads the
two together sees one gateway. ``/api/ready`` says whether its start is over. Served through
:mod:`kiro_crew.dashboard.handlers.core`, which callers and tests import and patch; this
module never imports it, nor the handlers package, so it can answer before that is loaded.
"""

from __future__ import annotations

import asyncio

from aiohttp import web

import kiro_crew
from kiro_crew import edition
from kiro_crew.dashboard.origin import check_host, is_direct_local_request
from kiro_crew.gateway_identity import cached_gateway_id, gateway_id


async def _liveness_payload(request: web.Request) -> dict[str, object]:
    """Return public liveness plus identity only for direct-local callers.

    Identity requires BOTH gates: a direct-local peer (loopback, no
    forwarding headers) AND a Host header naming a host we serve. The probe
    paths are exempt from the host_validation middleware (orchestrators
    address pods by IP — see origin.PROBE_PATHS), so a DNS-rebound loopback
    request CAN reach this handler with a forged Host; ``check_host`` here
    keeps the exact-version fingerprint off that path. A rebound page then
    learns only ``{"ok": true}`` — indistinguishable from the TCP connect
    succeeding, which it could already observe.

    ``gateway_id`` rides the same gate for the same reason: it is an identity
    fingerprint, so it belongs behind the direct-local check rather than on the
    public probe boundary. A hub reads it through the loopback end of a tunnel it
    just opened, which IS a direct-local request, so the gate does not fence off
    the caller that needs it. It is minted on first read
    (:func:`kiro_crew.gateway_identity.gateway_id`) and reveals nothing about the
    machine: a random id, not a derived one. The first read is in a worker thread:
    on a fresh data home it mints the file, and ``/api/health`` is the most-polled
    route there is, so a stalled filesystem would otherwise stall the loop that
    answers every other request. Later reads come from the module's cache on the
    loop, with no thread hop: the desktop app kills a gateway that misses about a
    minute of ``/api/live`` probes, and a probe queued behind a stalled default
    executor would land that kill before the stall watchdog writes its stack dump.
    """
    payload: dict[str, object] = {"ok": True}
    if is_direct_local_request(request) and check_host(request):
        # The desktop production/nightly cross-app guard calls over loopback and
        # needs exact identity to decide whether it can reuse the shared port.
        # Anonymous non-loopback probes get only the liveness bit, avoiding an
        # exact-version fingerprint on the public probe boundary. `edition`
        # lets an LTS shell tell its own gateway from an oss one on the port.
        payload.update(
            {
                "app": "kirocrew",
                "version": kiro_crew.__version__,
                "edition": edition.EDITION,
                "gateway_id": cached_gateway_id() or await asyncio.to_thread(gateway_id),
            }
        )
        # The off-loop watchdog's sustained-lag reading, for a local probe
        # telling a slow gateway from a dead one.
        state = request.app.get("state")
        watchdog = getattr(state, "_loop_watchdog", None)
        if watchdog is not None:
            from kiro_crew.dashboard.loop_watchdog import LoopStallWatchdog

            if isinstance(watchdog, LoopStallWatchdog):
                payload["loop"] = {
                    "lagging": bool(watchdog.lagging),
                    "sustained_lag_episodes": int(watchdog.sustained_lag_episodes),
                }
    return payload


async def api_health(request: web.Request) -> web.Response:
    """GET /api/health — liveness, with identity for direct-local callers."""
    return web.json_response(await _liveness_payload(request))


async def api_live(request: web.Request) -> web.Response:
    """GET /api/live — Kubernetes-style liveness alias for /api/health."""
    return web.json_response(await _liveness_payload(request))


async def api_ready(request: web.Request) -> web.Response:
    """GET /api/ready — Kubernetes-style readiness probe.

    Distinct from liveness: the process may be UP (``/api/live`` 200) yet not
    able to serve application traffic. Readiness reflects the observable
    lifecycle state:

    * **Startup** — before the socket binds, connection failure is the external
      not-ready signal. After bind, ``DashboardState.ready`` remains false and
      the probe returns 503 while the chats a page shows first come back, and
      tunnel setup and other pre-ready wiring finishes.
      Once a page opened from this machine can sign in and list the saved
      chats, that 503 carries ``page_ready: true`` (``dashboard/page_open.py``);
      only a direct-local caller is told.
    * **Serving** — the server publishes ``DashboardState.ready = True`` at the
      same boundary used by the boot-to-ready metric; readiness is then
      200 while required control state is wired and shutdown has not been
      requested. The chats a page shows first are back by then. While others still
      come back a direct-local caller is told ``restoring: true``
      (``dashboard/tab_restore.py``). The separately tracked memory preparation may
      still run: memory content routes remain fail-closed and agent turns wait
      at admission until it settles.
    * **Shutdown requested** — when SIGTERM/SIGINT or ``POST /api/shutdown``
      sets the process-wide ``shutdown_event``, readiness changes to 503 while
      ``/api/live`` remains 200 until the HTTP server exits. Supervisors that
      poll during this interval can stop routing new work; this endpoint does
      not itself impose or promise a minimum load-balancer drain delay.

    Shutdown takes precedence over subsystem checks. The response carries only
    fixed, low-cardinality booleans/markers — no paths, ids, counts, secrets, or
    user/session content. The probe paths are exempt from the host_validation
    middleware (orchestrators address pods by IP — see origin.PROBE_PATHS), so
    a disallowed-Host request CAN reach this handler; the detail fields
    (startup/shutdown/subsystem markers) are therefore gated on ``check_host``,
    mirroring ``_liveness_payload``. A disallowed-Host caller gets only
    ``{"ready": bool}`` — exactly the bit the status code already tells it.
    """
    # Graceful-shutdown gate: as soon as a stop is requested, stop advertising
    # readiness so traffic drains before the socket closes.
    shutting_down = kiro_crew.shutdown_event.is_set()

    state = request.app.get("state")
    # Boot-wired subsystems this gateway needs before it can serve dashboard
    # traffic. Keys are stable + low-cardinality so the payload leaks nothing.
    checks = {
        "state": state is not None,
        "sessions": getattr(state, "sessions", None) is not None,
    }
    # NOTE: readiness deliberately does NOT wait on the Kiro CLI check. Kiro
    # readiness is not a prerequisite for serving the dashboard — a signed-out
    # user is meant to get in and see the reauthentication banner — and gating
    # this endpoint on it would only delay first paint. (It would also not do
    # what it looks like: the desktop splash polls /api/live and accepts any
    # status < 500, so a 503 here is invisible to it.)
    # Require the literal bool set at the final startup boundary. This stays
    # fail-closed for partial/mocked state objects and cannot become truthy just
    # because the socket is already accepting probe requests.
    startup_complete = getattr(state, "ready", False) is True
    ready = all(checks.values()) and startup_complete and not shutting_down
    payload: dict = {"ready": ready}
    if check_host(request):
        # Diagnostic detail for operators/orchestrators addressing the
        # gateway by an allowed hostname. Withheld from disallowed-Host
        # callers (e.g. a DNS-rebound page reaching the probe exemption).
        payload["startup_complete"] = startup_complete
        payload["checks"] = checks
        if shutting_down:
            payload["shutting_down"] = True
        elif is_direct_local_request(request):
            # Both say that the home has saved chats, so a caller from another machine
            # does not get them.
            from kiro_crew.dashboard import owed_tabs
            from kiro_crew.dashboard.page_open import page_can_open

            # The desktop app ends its wait on this.
            if not startup_complete and page_can_open(state):
                payload["page_ready"] = True
            # A script that needs every chat waits until this is gone.
            if state is not None and not owed_tabs.over(state):
                payload["restoring"] = True
    return web.json_response(payload, status=200 if ready else 503)
