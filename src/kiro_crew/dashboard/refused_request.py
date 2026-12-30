"""What a chat's agent is told of its own request that did not go through.

A session directive (a project change, a loop, a tag, a title) is applied after its tool has
answered "requested". When it is refused or fails, the chat gets a notice row and
the agent reads one line here in its next prompt (``slot._pending_subagent_failures``, the
gateway's own notices), so it does not go on as if the request had been carried out.

The line is Kiro Crew's own fixed words: no path, name or error text, which the model, a
repository or another person can have written. The notice row shows those.

It does not say that the person knows: a Bot's chat hides notice rows, nobody reads a Bot's
worker or a scheduled job's tab, and a linked Slack thread gets no such row.
"""

from __future__ import annotations

from typing import Any

_HEAD = "[Request failed] Your "

JOB_RUNS = (
    "A background job runs in this chat, and the change would stop it. The chat stays in its "
    "current folder: work meant for the new project needs full paths. Ask for the change again "
    "once the job has ended."
)
FOLDER_UNUSABLE = "That folder cannot be used as a project. The chat stays in its current folder."
NOT_SAVED = "It could not be saved, so nothing changed. Ask for it again."
CLEARED_NOT_SAVED = (
    "The project was cleared, but that could not be saved: a restart may bring the old folder "
    "back. Ask for the clear again."
)
PROJECT_ERROR = "An error stopped it. Check the chat's current folder before you work in it."
NO_PERSON_ASKED = "No person started that turn, so nothing changed."


class ProjectFailure(str):
    """The person's text of a project change that failed, with the agent's words for it."""

    why: str

    def __new__(cls, text: str, why: str) -> ProjectFailure:
        failure = super().__new__(cls, text)
        failure.why = why
        return failure


def line(kind: str, why: str) -> str:
    """What the agent is told of its *kind* request; *why* is one of the texts here or ``""``."""
    return (
        f"{_HEAD}{kind} request in an earlier turn did not go through as asked, whatever its "
        f"tool answered. {why} The person may not have seen this, so say it in your next reply "
        "or report."
    ).replace("  ", " ")


def tell(slot: Any, kind: str, why: str) -> None:
    """Tell *slot*'s agent in its next prompt; it starts no turn.

    A project change replaces its waiting line: only the newest one counts. Each other
    refused request is told, as two loops are two requests.
    """
    if kind == "set_project":
        forget(slot, kind)
    slot._pending_subagent_failures.append(line(kind, why))


def forget(slot: Any, kind: str) -> None:
    """Drop what still waits about *kind*: a later request, or the person, carried it out.

    For a project change only (:func:`tell`): a loop that lands does not arm an earlier one.
    """
    if kind != "set_project":
        return
    waiting = getattr(slot, "_pending_subagent_failures", None)
    if waiting:
        waiting[:] = [one for one in waiting if not one.startswith(f"{_HEAD}{kind} request ")]


def is_line(text: str) -> bool:
    """Whether *text* is a line from here. It brings no other person's words into a turn, so
    who may answer that turn's cards stays the same."""
    return text.startswith(_HEAD)
