"""A click in a project-hooks card, as the chat's last shown state for its folder.

Each chat keeps, per folder, the project-hooks state it last showed
(``_ChatSlot._project_hooks_last_shown``, read by
``chat_turn.turn_spec_hooks._surface_kas_project_hooks``). A click in a row's own
card already shows its result, so the consent route records the click here and that
chat's next turn adds no row for it. Kept outside ``chat_turn`` so the route does
not import a chat-turn owner.
"""

from __future__ import annotations

from typing import Any, NamedTuple


class ProjectHooksClick(NamedTuple):
    """A chat's last shown value after a click in its own card."""

    enabled: bool


#: A chat's last shown value after its own card's Turn on was refused because the
#: folder's hooks changed after the card's row was drawn: it equals no state, so that chat's
#: next turn draws the row with the folder's hooks as they are.
CLICK_REFUSED = object()


def click_lands_on(last: object, state: str, *, on: str, off: str) -> bool:
    """Whether *state* is what the click *last* (if it is one) led to: *on* after a
    Turn on, *off* after a Turn off, so the card already shows it."""
    if not isinstance(last, ProjectHooksClick):
        return False
    return state == (on if last.enabled else off)


def note_project_hooks_click(
    slot: Any, folder: str, enabled: bool, *, refused: bool = False
) -> bool:
    """Record that *slot*'s own card turned *folder*'s hooks on or off (*enabled*),
    or that its Turn on was refused (*refused*, :data:`CLICK_REFUSED`).

    Only for a folder this chat already showed a row for; ``False`` otherwise, and
    then the next turn shows the new state as a row (the fallback). Sets nothing but
    this chat's own last shown value: it decides no hook and grants nothing.
    """
    shown = getattr(slot, "_project_hooks_last_shown", None)
    if not isinstance(shown, dict) or folder not in shown:
        return False
    shown[folder] = CLICK_REFUSED if refused else ProjectHooksClick(enabled)
    return True
