"""Whether the app a call addresses came to the front during that call, and how it is said.

Computer use asks for no foreground on its default path, but the app it drives can
still bring itself forward: while it handles an action, or as it finishes starting.
That is a take of the user's foreground, and the operator's next keystrokes go to
it. This module holds the rule for seeing one, the wording, and the audit words. It
does no I/O: each backend supplies the probe (``ComputerUseBackend.frontmost``) and
the service reads it.

* **Identity is positive.** A take is the target reading "in front" after reading
  "not in front" before. Any other app coming forward is not this call's take, and
  it is never named.
* **Only from behind.** A target already in front at the start is the user's own
  state or a disclosed result, so nothing is read after.
* **Unknown claims nothing.** A probe that answers ``None`` turns the guard off for
  that call.
* **The cause is the call's own.** A take is recorded as the call's action or launch,
  never as the user's: no input read tells a user who brought the app forward from
  one who typed in another app during the call.
"""

from __future__ import annotations

from typing import Callable

from kiro_crew.computer_use.types import LAUNCH_POLL_INTERVAL_SECS

#: How long after a launched app's window appears it is still watched for coming to
#: the front, read on each launch poll. A Chromium or Electron app activates itself
#: as it finishes starting, which can come after its first window.
LAUNCH_ACTIVATION_SETTLE_SECS = 0.5

#: Said once in a result, by ``service``, when the guard saw the target come forward.
#: It names only the target, as "this app".
NOTE_CAME_TO_FRONT = (
    "this app came to the front during the call and stays there, so the user's next "
    "keystrokes go to it"
)

#: The audit words for a focus take. *Cause* says what the call was doing when the
#: take happened; *outcome* says what was done about it.
CAUSE_ACTION = "action"
CAUSE_LAUNCH = "launch"
OUTCOME_LEFT = "left"
#: Nothing outlives the call: what was borrowed for it is given back at its end.
OUTCOME_IN_CALL = "in-call"


def took_front(before: "bool | None", after: "bool | None") -> bool:
    """Whether the target came to the front: not in front *before*, in front *after*."""
    return before is False and after is True


def watch_launch(
    read: "Callable[[], bool | None]",
    wait: "Callable[[float], None]",
    *,
    settle: float = LAUNCH_ACTIVATION_SETTLE_SECS,
    interval: float = LAUNCH_POLL_INTERVAL_SECS,
) -> bool:
    """Whether a just-launched app came to the front within *settle* of its window.

    *read* is the target's frontmost probe, asked once when the window appears and
    then after each *interval* until *settle* has passed. The first "in front" is a
    take. An unknown read stops the watch and claims nothing. An app can be in front
    with no window, so the caller does not watch one that already was
    (``DriverResult.was_front``).
    """
    waited = 0.0
    while True:
        front = read()
        if front is not False:
            return front is True
        if waited >= settle:
            return False
        wait(interval)
        waited += interval


__all__ = [
    "CAUSE_ACTION",
    "CAUSE_LAUNCH",
    "LAUNCH_ACTIVATION_SETTLE_SECS",
    "NOTE_CAME_TO_FRONT",
    "OUTCOME_IN_CALL",
    "OUTCOME_LEFT",
    "took_front",
    "watch_launch",
]
