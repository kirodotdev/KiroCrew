"""The ``rotation-check`` job, as a script: one arm call and no model turn.

``app.json`` names :func:`run` as the job's ``script``, so the scheduler runs this
file in its sandboxed child every 300 seconds and starts no agent. The job is one
fixed call whose usual answer is "nothing moved", which a model turn cannot make
cheaper: the turn is paid for before the answer is read.

The call goes through ``ops_mission_control_api``, the same ``kirocrew-core`` tool the
heartbeat agent used, so it carries the job's own ``cron:<id>`` identity and reaches
only the allowlisted SOP surface. ``POST /rotation/arm`` resolves the shift and moves
the ``on_shift`` jobs itself; this file decides nothing about which job is paused.

This file sits alone in its directory on purpose. The script launcher puts a script's
directory first on ``sys.path``, and ``backend/`` holds a ``secrets.py`` that would
then shadow the standard library module of that name in the child.
"""

from __future__ import annotations

import json
from typing import Any

ARM_CALL = {"method": "POST", "path": "/rotation/arm"}


def transition_report(changed: list[dict[str, Any]]) -> str:
    """The one line an operator reads when the arm call moved jobs."""
    resumed = sorted(str(c.get("name", "")) for c in changed if c.get("enabled"))
    paused = sorted(str(c.get("name", "")) for c in changed if not c.get("enabled"))
    parts = []
    if resumed:
        parts.append("resumed " + ", ".join(resumed))
    if paused:
        parts.append("paused " + ", ".join(paused))
    return "Ops Mission Control rotation check: " + "; ".join(parts) + "."


def run(ctx: Any) -> None:
    """Arm the rotation; say nothing when nothing moved, one line when something did.

    A failed call raises, so the run is recorded as failed and the next tick tries
    again. The manifest sets ``auto_pause_after_failures`` to 0 for this job: it is
    what re-arms the gated jobs, so a run of failures must never pause it.
    """
    raw = ctx.call_tool("kirocrew-core", "ops_mission_control_api", ARM_CALL)
    try:
        answer = json.loads(raw)
    except ValueError:
        answer = None
    if not isinstance(answer, dict) or answer.get("ok") is not True:
        raise RuntimeError(f"rotation arm failed: {str(raw)[:300]}")
    changed = [c for c in answer.get("changed") or [] if isinstance(c, dict)]
    if changed:
        ctx.notify(transition_report(changed))
