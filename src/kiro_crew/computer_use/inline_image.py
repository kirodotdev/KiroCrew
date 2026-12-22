"""Whether a ``computer_get_state`` reply carries its screenshot as an image.

A ``computer_get_state`` call with ``inline: true`` asks for the screenshot as an MCP
image block beside the text. :mod:`tools` renders the reply text exactly as it does
without the argument, then, as its last step, hands the shaped snapshot to
:func:`decide` and the text to :func:`attach`.

No call gets an image: :func:`decide` withholds every one, and :func:`attach` can
only append the warning line that names why. The two reasons, in the order checked:

* ``floor`` -- the shaped snapshot holds no image bytes, after the capture floors (a
  secure field, a truncated walk, a failed spool write) and the observation ceiling;
* ``session`` -- nothing verified about the calling session reaches this decision,
  which is every call that captured: its warning says no image is attached.

It runs in band on the dispatch path, like every other Computer Use refusal, never
at the fail-open ``hooks`` gate.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping

from kiro_crew.computer_use.types import Snapshot

OUTCOME_WITHHELD_PREFIX = "withheld:"

WITHHELD_FLOOR = "floor"
WITHHELD_SESSION = "session"

#: The model-facing reason for each withheld outcome, after "`inline` left out: ".
#: Each is this module's own prose and names nothing from the desktop.
WITHHELD_REASONS: Mapping[str, str] = MappingProxyType(
    {
        WITHHELD_FLOOR: "no screenshot was captured for this window",
        WITHHELD_SESSION: "no image is attached in this release",
    }
)

#: Appended to the reply when the image is left out, in the browser op's wording.
INLINE_WITHHELD_WARNING = "Warning: `inline` left out: {reason}"


@dataclass(frozen=True)
class InlineDecision:
    """The result of :func:`decide`: ``outcome`` is ``withheld:<reason>``."""

    outcome: str

    @property
    def reason(self) -> str:
        """The withheld reason, a key of :data:`WITHHELD_REASONS`."""
        return self.outcome.removeprefix(OUTCOME_WITHHELD_PREFIX)


def decide(snap: Snapshot) -> InlineDecision:
    """Decide the image of a call that set ``inline: true``: withheld, and why.

    *snap* is the snapshot as the reply text was rendered from it, after the
    observation ceiling. Never raises.
    """
    reason = WITHHELD_SESSION if snap.image_jpeg else WITHHELD_FLOOR
    return InlineDecision(f"{OUTCOME_WITHHELD_PREFIX}{reason}")


def attach(text: str, decision: InlineDecision) -> str:
    """*text* with the warning line naming why the image was left out."""
    reason = WITHHELD_REASONS[decision.reason]
    return f"{text}\n{INLINE_WITHHELD_WARNING.format(reason=reason)}"


__all__ = [
    "INLINE_WITHHELD_WARNING",
    "WITHHELD_REASONS",
    "InlineDecision",
    "attach",
    "decide",
]
