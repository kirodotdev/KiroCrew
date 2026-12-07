"""``POST /api/telemetry/onboarding-step``: count one first-run step a person finished.

The dashboard website calls this, fire and forget, when a first-run step ends: the
first page (a Kiro sign-in, Kiro CLI, another harness, or a skip), Import setup and
the Customize tour. It counts ``kirocrew.onboarding.step{step, action}`` and nothing
else. The fourth step, the first message, is counted by the gateway itself
(``milestones``), so a ``first_message`` sent here is counted as ``other``.

What the route accepts is deliberately narrow, as ``telemetry_ui_control.py``:

* the dashboard owner's own session only (``require_owner_dashboard_request``);
* a JSON object whose only keys are ``step`` and ``action``, two short strings,
  read through ``read_bounded_json``. A value outside the lists in
  ``feature_usage`` is counted as ``other``, so the series stays closed whatever
  a client sends;
* nothing else is read from the request, nothing is written to disk, and the
  answer is ``204`` with no body.

Each step is counted once per install by the record that already says the step
is finished, never by a marker of its own:

* ``import`` and ``tour`` are reported only by a first-run chapter, which the
  dashboard opens while ``dashboard.import_onboarded`` / ``dashboard.onboarded``
  is false and never again; a replay from Settings or ``/onboarding`` reports
  nothing, and neither does an Import setup that passes by itself with nothing
  to import.
* ``start`` is counted here only while first run is unfinished
  (``dashboard.onboarded`` false). The first page comes back on every load for
  a person who set up no harness, and an answer given after first run is not
  onboarding. Import setup's flag cannot be the test: with nothing to import
  that chapter finishes by itself behind the first page.

With telemetry consent off the recorder is a no-op, so the route records nothing.
"""

from __future__ import annotations

import asyncio
import logging

from aiohttp import web

from kiro_crew.metrics.feature_usage import (
    ONBOARDING_REPORTED_STEP_VALUES,
    OTHER,
    record_onboarding_step,
)

from ._shared import read_bounded_json, require_owner_dashboard_request

logger = logging.getLogger(__name__)

#: Largest body accepted. ``{"step": "start", "action": "own_harness"}`` is 41 bytes.
_MAX_BODY_BYTES = 256

#: Longest ``step`` or ``action`` string looked at; anything longer is refused.
_MAX_VALUE_LEN = 32


def _first_run_finished() -> bool:
    """Whether first run is over. Blocking; unreadable reads as finished.

    A config file that cannot be parsed loads as defaults, where the flag is
    false, so the load's own unreadable marks are checked too.
    """
    try:
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.metrics.consent_pins import _config_unreadable

        cfg = KiroCrewConfig.load()
        return _config_unreadable(cfg) or bool(cfg.dashboard.onboarded)
    except Exception:
        logger.debug("onboarding step: first-run state unreadable; not counted", exc_info=True)
        return True


async def api_onboarding_step(request: web.Request) -> web.Response:
    """POST /api/telemetry/onboarding-step -- body ``{"step": ..., "action": ...}``; 204."""
    refusal = await require_owner_dashboard_request(request, "telemetry.onboarding_step")
    if refusal is not None:
        return refusal
    body, body_err = await read_bounded_json(request, max_bytes=_MAX_BODY_BYTES)
    if body_err is not None:
        return body_err
    if body is None or set(body) != {"step", "action"}:
        return web.json_response(
            {
                "error": 'body must be {"step": <string>, "action": <string>}',
                "code": "invalid_body",
            },
            status=400,
        )
    step, action = body["step"], body["action"]
    for value in (step, action):
        if not isinstance(value, str) or len(value) > _MAX_VALUE_LEN:
            return web.json_response(
                {"error": "step and action must be short strings", "code": "invalid_value"},
                status=400,
            )
    if step not in ONBOARDING_REPORTED_STEP_VALUES:
        step = OTHER
    if step == "start" and await asyncio.to_thread(_first_run_finished):
        return web.Response(status=204)
    # Closed onto the lists inside record_onboarding_step; never raises.
    record_onboarding_step(step, action)
    return web.Response(status=204)
