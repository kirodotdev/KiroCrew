"""A pull request's typed observation as JSON, without its text, and back.

``kirocrew-watch`` sends this with each ``pull_request.changed`` event so a receiver
can run :func:`kiro_crew.monitoring.decision.decide_monitor` on what the server read.
It carries what ``decide_monitor`` reads and nothing a provider wrote as prose:
``summary`` and each condition's ``brief`` are left out. A condition key is a fixed
word, a check identity (``red:<check>``, a check name the event's facts already
list) or a digest (``review_comment_bodies:<sha256>``).

The conditions are bounded by :data:`CONDITIONS_MAX_BYTES`, so one event stays far
below the event text cap however many checks fail. Past it the list is cut and
``conditions_complete`` is false: a reader must take such a list as not known,
never as "the conditions it lacks are gone".
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from kiro_crew.monitoring.models import (
    MonitorCondition,
    MonitorObservation,
    MonitorObservationStatus,
    MonitorResetsOn,
    MonitorSeverity,
)

#: The most JSON the condition list of one observation takes.
CONDITIONS_MAX_BYTES = 8 * 1024


def observation_payload(observation: MonitorObservation) -> dict[str, Any]:
    """*observation* as JSON, for an observation that is not a provider error."""
    conditions: list[dict[str, str]] = []
    used = 2  # the array's brackets
    complete = True
    for condition in observation.conditions:
        item = {
            "key": condition.key,
            "severity": condition.severity.value,
            "resets_on": condition.resets_on.value,
        }
        size = len(json.dumps(item, separators=(",", ":"))) + (1 if conditions else 0)
        if used + size > CONDITIONS_MAX_BYTES:
            complete = False
            break
        used += size
        conditions.append(item)
    return {
        "fingerprint": observation.fingerprint,
        "status": observation.status.value,
        "reason_code": observation.reason_code,
        "head_changed": observation.head_changed,
        "in_flight": observation.in_flight,
        "conditions": conditions,
        "conditions_complete": complete,
    }


def observation_from_payload(payload: Mapping[str, Any]) -> MonitorObservation:
    """The observation :func:`observation_payload` wrote, or ValueError. Its
    ``summary`` is empty: the payload carries none."""
    try:
        return MonitorObservation(
            payload["fingerprint"],
            MonitorObservationStatus(payload["status"]),
            reason_code=payload["reason_code"],
            head_changed=payload["head_changed"],
            in_flight=payload["in_flight"],
            conditions=tuple(
                MonitorCondition(
                    key=item["key"],
                    severity=MonitorSeverity(item["severity"]),
                    resets_on=MonitorResetsOn(item["resets_on"]),
                )
                for item in payload["conditions"]
            ),
        )
    except (KeyError, TypeError) as exc:
        raise ValueError(f"not an observation payload: {exc!r}") from None
