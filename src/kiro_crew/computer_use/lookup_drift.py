"""A drift check made by the backend's own element lookup.

Before a mutating action the service walks the window again and finds in it what the model
was shown (``service.ComputerUseService.recognise``). A backend whose element lookup walks
to the index itself compares the record there once more, on the element the action would
reach, right before it acts.

On a mismatch, or when no element sits at the index any more, such a backend performs
nothing and returns :func:`refused`. The service raises it as the refusal of an element
that is not recognised (``service.ComputerUseService.drift_refusal``).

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
