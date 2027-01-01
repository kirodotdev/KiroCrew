"""Kiro's per-user request-rate limit, read from one ACP error frame.

Kiro answers HTTP 429 with the reason ``USER_REQUEST_RATE_EXCEEDED`` when one
user sends requests faster than their rate limit allows. The engine names it a
``ClientThrottleError`` and words it "You're sending requests faster than your
rate limit allows." The limit is per user, not per model, so every model spends
the same allowance: the provider throttle row's "switch to a different model"
advice cannot clear it, and following it only sends more requests.

Only the wording is this module's. The retry verdict and the throttle tag still
come from the frame's throttle tokens, exactly as for any other throttle. The
text keeps "is throttling" so the string classifiers that restored transcripts
use (``llm_helpers`` "throttl", the fleet probe's "is throttling") still match.

It also remembers when the last such frame arrived (:func:`note_user_rate_limit`,
written by ``_raise_acp_error``), so the dashboard's automatic background one-liners
(chat title, title refresh, tips, welcome suggestions) can stand down for the minute
the text tells the user to wait (:func:`user_rate_limit_in_force`, read for them by
``kiro_crew.agent_sdk.user_rate_limit_pause``): while
the limit holds they would be throttled too, and each would add to the user's count.

Split out of ``transport_errors.py`` to keep that module under the file-line cap.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from time import monotonic

from kiro_crew.metrics.events import (
    KIRO_LIMIT_CAUSE_GATEWAY,
    KIRO_LIMIT_CAUSE_MODEL_LOAD,
    KIRO_LIMIT_CAUSE_USER_LIMIT,
    KIRO_LIMIT_OUTCOME_FAILED,
)

#: The reason token, or the engine's own sentence (any apostrophe before it).
_RE_USER_RATE_LIMIT = re.compile(
    r"\bUSER_REQUEST_RATE_EXCEEDED\b|sending requests faster than your rate limit allows",
    re.IGNORECASE,
)

#: A model short of capacity: Kiro's reason token, the engine's error type, or its sentence.
_RE_MODEL_LOAD = re.compile(
    r"\bINSUFFICIENT_MODEL_CAPACITY\b|\bModelThrottleError\b"
    r"|\bis experiencing high (?:traffic|load)\b"
)

#: A wait the frame states, in seconds: the form ``taskq.adapters.http`` parks work on.
_RE_STATED_WAIT = re.compile(r"\bretry-?after[:\s=]+(\d{1,9})\b", re.IGNORECASE)

#: What the user is told: which limit, that a model switch will not help, and to wait.
USER_RATE_LIMIT_TEXT = (
    "Kiro is limiting how fast you can send requests, so it is throttling requests "
    "for now. Switching to a different model will not help: every model counts "
    "toward the same limit. Wait a minute, then retry."
)

#: The minute ``USER_RATE_LIMIT_TEXT`` tells the user to wait; background one-liners
#: pause for it after the last per-user frame. Change the two together.
USER_RATE_LIMIT_PAUSE_SECS = 60.0

#: ``time.monotonic()`` of the last per-user frame on a Kiro harness; ``None`` before one.
_last_user_rate_limit_at: float | None = None


def is_user_rate_limit(text: str) -> bool:
    """Whether *text* (the frame's ``data`` and ``message``) names the per-user rate limit."""
    return bool(_RE_USER_RATE_LIMIT.search(text))


def note_user_rate_limit() -> None:
    """Record that Kiro answered a request with its per-user rate limit just now."""
    global _last_user_rate_limit_at
    _last_user_rate_limit_at = monotonic()


def user_rate_limit_in_force() -> bool:
    """Whether a per-user frame arrived less than ``USER_RATE_LIMIT_PAUSE_SECS`` ago."""
    at = _last_user_rate_limit_at
    return at is not None and monotonic() - at < USER_RATE_LIMIT_PAUSE_SECS


def pace_user_rate_limit(throttle: bool, text: str, backend: str = "") -> bool:
    """Whether a frame with this *throttle* verdict and *text* is the per-user limit.

    The answer is the frame's alone, whatever *backend* sent it. Only one that a
    gated *backend* (``request_limit_gate.GATED_BACKENDS``) sent goes to the
    process's request limit gate, which slows every Kiro session in the process at
    once instead of letting each session retry into the same limit: another
    harness's 429 says nothing about Kiro's limit. A wait the frame states goes with
    it, so the gate does not open before that. The minute the background
    one-liners pause is separate: ``_raise_acp_error`` starts it with
    :func:`note_user_rate_limit`, on Kiro CLI and KAS only.

    A gated backend's frame is also counted (``request_limit_gate.count_limited``),
    and so is one that says the model is short of capacity, which the gate does not
    pace.
    """
    hit = bool(throttle) and is_user_rate_limit(text)
    if hit or (throttle and _RE_MODEL_LOAD.search(text)):
        from kiro_crew.acp.request_limit_gate import GATED_BACKENDS, count_limited, note_throttle

        if (backend or "") in GATED_BACKENDS:
            count_limited(
                KIRO_LIMIT_CAUSE_USER_LIMIT if hit else KIRO_LIMIT_CAUSE_MODEL_LOAD,
                KIRO_LIMIT_OUTCOME_FAILED,
            )
            if hit:
                stated = _RE_STATED_WAIT.search(text)
                note_throttle(float(stated.group(1)) if stated else None)
    return hit


def count_gateway_limit(error: object, backend: str = "") -> None:
    """Count a prompt that ended because the organization's own gateway limited it.

    *error* is a KAS gateway frame (``kas_gateway_errors``), which is raised before
    :func:`pace_user_rate_limit` reads any text. KAS marks the limited ones with
    ``data.retryErrorType``. It is only counted: the limit is not Kiro's, so the gate
    does not pace it, and the error stays terminal.
    """
    data = error.get("data") if isinstance(error, Mapping) else None
    if not isinstance(data, Mapping) or data.get("retryErrorType") != "THROTTLING":
        return
    from kiro_crew.acp.request_limit_gate import GATED_BACKENDS, count_limited

    if (backend or "") in GATED_BACKENDS:
        count_limited(KIRO_LIMIT_CAUSE_GATEWAY, KIRO_LIMIT_OUTCOME_FAILED)
