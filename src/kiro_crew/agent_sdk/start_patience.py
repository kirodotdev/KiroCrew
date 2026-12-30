"""Whether an agent start may be ended early when its engine hangs (``acp.kas_hung_start``).

The chat's claim says so for its own second start, and the provider for the try after a
hung one. It lives here because the claim reaches the backend through the SDK only.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator

#: True while the starts made in this context take their whole time.
PATIENT: ContextVar[bool] = ContextVar("agent_start_patient", default=False)


@contextmanager
def patient_start(patient: bool = True) -> Iterator[None]:
    """Let the starts made inside take their whole time, when *patient*."""
    token = PATIENT.set(patient)
    try:
        yield
    finally:
        PATIENT.reset(token)
