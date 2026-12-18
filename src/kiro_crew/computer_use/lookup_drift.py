"""A drift check made by the backend's own element lookup.

Before a mutating action the service re-walks the window and compares the record at
the addressed index with the one the model was shown
(``service.ComputerUseService.verify_fingerprint``). A backend whose element lookup
already walks to that index can make the same comparison there instead, before it
acts, and declares ``ComputerUseBackend.lookup_checks_drift``; the service then skips
its own walk, so the action reads the window once less.

On a mismatch, or when no element sits at the index any more, such a backend performs
nothing and returns :func:`refused`. The service turns the :class:`DriftFact` into the
same ``StaleIndex`` refusal its own walk raises and drops the session's snapshot of
the window (``service.ComputerUseService.drift_refusal``).

Pure: no ctypes, no I/O, no platform calls.
"""

from __future__ import annotations

from dataclasses import dataclass

from kiro_crew.computer_use.types import ComputerUseError, DriverResult, ElementRec

#: The refusal's text when it reaches the model without the service's mapping. A
#: caller outside ``drift_refusal`` still refuses, and still acts on nothing.
_NOT_THE_ADDRESSED_ELEMENT = (
    "element {index} is not the element computer_get_state showed at that index; "
    "nothing was done"
)


@dataclass(frozen=True)
class DriftFact:
    """The record now at *index* (``now``), or ``None`` when no element is there."""

    index: int
    now: ElementRec | None


@dataclass(frozen=True)
class DriftResult(DriverResult):
    """A refused action whose element lookup found another element, or none.

    A subclass rather than a field on ``DriverResult``, so the seam's shared types
    stay as they are for every backend that does not make this check.
    """

    drift: DriftFact | None = None


class Drifted(ComputerUseError):
    """Raised by the service for a :class:`DriftResult`, mapped by ``drift_refusal``."""

    def __init__(self, fact: DriftFact) -> None:
        super().__init__(_NOT_THE_ADDRESSED_ELEMENT.format(index=fact.index))
        self.fact = fact


def refused(index: int, now: "ElementRec | None") -> DriftResult:
    """The result for an action not performed because *index* now holds *now*."""
    return DriftResult(
        ok=False,
        text=_NOT_THE_ADDRESSED_ELEMENT.format(index=index),
        drift=DriftFact(index=index, now=now),
    )


def fact_of(result: DriverResult) -> "DriftFact | None":
    """The drift *result* reports, or ``None`` for every other result."""
    return result.drift if isinstance(result, DriftResult) else None
