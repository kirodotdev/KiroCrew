"""Name what holds the consent-check flag when ``reset_for_testing`` gives up.

``metrics.provider._wait_for_in_flight_consent_worker`` raises once
``_check_in_flight`` outlives its bound. The flag alone cannot say whether a
worker thread is still running, and if so in which step (the config read, a
detached provider's flush, a recorder build), so the error carries the live
stack of every thread inside the worker, or states that none is at work: a
flag set with no worker behind it is a different defect from a slow worker.
The provider calls it under ``_lock``, which the worker needs to clear the flag,
so a set flag there means its worker is still alive or absent.

Test seam only: it runs on the reset path between tests, never on a request.
"""

from __future__ import annotations

import sys
import traceback

#: What the error calls the worker. Its thread is no ``threading.Thread`` and has no
#: name of its own, so ``provider._consent_worker`` on its stack is how it is found.
CONSENT_THREAD_NAME = "kirocrew-telemetry-consent"


def describe_consent_workers() -> str:
    """Return the stack of each consent worker at work, or say there is none."""
    parts: list[str] = []
    for ident, frame in sys._current_frames().items():
        stack = "".join(traceback.format_stack(frame))
        if "in _consent_worker\n" in stack:
            parts.append(f"{CONSENT_THREAD_NAME!r} (ident {ident}) is at:\n{stack}")
    if not parts:
        return (
            f"no {CONSENT_THREAD_NAME!r} thread is at work: the in-flight flag "
            "was left set with no worker to clear it, or its thread does not run yet"
        )
    return "\n".join(parts)
