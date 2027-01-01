"""Task Runner notices that also reach the conversation a run was started from.

Every run notice goes to the bell (the gateway's ``_task_notify`` sink). A few of them
describe something the person who started the run from a chat cannot otherwise see in
that chat: a step's agent runtime died, or a gateway restart interrupted the run and
it was resumed from its checkpoint or left paused. Those are also appended to the
dashboard tab showing that conversation, as an assistant-role system notice row
(:data:`TASKRUNNER_NOTICE_KIND`), so they are not read as a turn. The run's origin key
is resolved here, at delivery time: when no open tab shows the conversation, nothing
is appended and the bell keeps the notice.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from kiro_crew.dashboard.system_notices import TASKRUNNER_NOTICE_KIND

#: How the titles (lower case) of the run notices the originating conversation also
#: gets end: the executor's and the watchdog's runtime death notices, and the
#: adoption sweep's notices after a gateway restart.
_ORIGIN_TITLE_ENDINGS = (
    "process died",
    "not auto-resumed",
    "resumed after a gateway restart",
)

#: How the titles (lower case) of the notices about a run that stays paused until the
#: person acts end: a step that asked them something, a step they were asked to approve
#: and that was refused, a run a gateway restart left paused, and a step that passed but
#: could not be saved. A step waiting for its approval is not one: that approval is listed
#: on its own.
_PAUSED_TITLE_ENDINGS = (
    "needs input",
    "denied",
    "not auto-resumed",
    "task not saved",
)


#: The step a paused run's notice is about, as the executor writes the heading.
_PAUSED_STEP = re.compile(r"\bTask (\d{1,6}) (?:needs input|denied)$")


def pause_fields(title: str, runner: Any, task_id: str) -> dict[str, Any]:
    """The note fields of a notice titled *title* that says run *task_id* is paused until
    the person acts: ``run_paused``, and ``task_index`` when it names the step to edit.
    Empty for every other notice, and for a step that asks after its run ended (another
    step running beside it failed the run): nothing waits for that answer.

    Matched on how the title ends, for the reason :func:`reaches_origin` gives, and only
    here: the stored title is cut to a length, so a reader of the note reads the field.
    """
    if not title.rstrip().lower().endswith(_PAUSED_TITLE_ENDINGS):
        return {}
    run = runner._runs.get(task_id) if runner is not None else None
    if run is None or run.status not in ("paused", "pausing"):
        return {}
    match = _PAUSED_STEP.search(title.rstrip())
    return {"run_paused": True, **({"task_index": int(match[1])} if match else {})}


def tell_bell(state: Any, runner: Any, title: str, body: str, task_id: str) -> None:
    """Send a run notice to the bell, which opens a step that waits on the person at its
    editor."""
    pause = pause_fields(title, runner, task_id)
    meta = {"task_id": task_id, **pause} if task_id else None
    state.notify("taskrunner", title, body, meta=meta, waits_on_person=bool(pause))


def runs_the_bell_leads_to(state: Any, listed: Iterable[Mapping[str, Any]]) -> set[str]:
    """The runs of *listed* that a stored note says were paused until the person acts, while
    Smart notification is on. The Task Runner page lists them whatever started them: a
    scheduled job's run is left out there, and the note's button opens it to be answered.
    One listed so stays listed when its note is cleared, until the gateway restarts: the
    answer may be half typed in it, or saved and the run still to be resumed. A run the
    runner has dropped is forgotten, so no more ids are kept than it has runs."""
    from kiro_crew.notifications import inbox

    if not inbox.enabled():
        return set()
    led: set[str] = state._notification_coordinator.led_runs
    led.update(
        str(note.get("task_id") or "")
        for note in list(state._notification_log)
        if note.get("kind") == "taskrunner" and note.get("run_paused") is True
    )
    led.intersection_update([str(run.get("task_id") or "") for run in listed])
    return led


def reaches_origin(title: str) -> bool:
    """Whether a run notice titled *title* also goes to the run's conversation.

    Matched on how the title ends, never anywhere in it: ``task_reporter.notify``
    puts the run's ``[label]`` in front of the heading, so a run named, say,
    ``Investigate why the process died`` must not send its ordinary notices here.
    """
    return title.rstrip().lower().endswith(_ORIGIN_TITLE_ENDINGS)


def notice_text(title: str, body: str) -> str:
    """The row's text: the notice as the bell shows it, title then body."""
    return f"{title}\n{body}" if body else title


async def post_to_origin_tab(state: Any, session_key: str, text: str, task_id: str = "") -> bool:
    """Append *text* to the open dashboard tab showing *session_key*; whether it landed.

    *text* is already redacted by the sink. A key no tab shows is left alone. The tab
    is asked for, never derived by folding the key: a Task Runner result chat and a
    workflow result tab are named apart from their key's fold.
    """
    from kiro_crew.dashboard.state import _displaying_slot, load_window_off_loop

    slot = _displaying_slot(state, session_key)
    if slot is None:
        return False
    # A tab the restart restored but nobody opened yet still has its window on disk.
    await load_window_off_loop(slot)
    meta: dict[str, Any] = {"kind": TASKRUNNER_NOTICE_KIND}
    if task_id:
        meta["task_id"] = task_id
    slot.append("assistant", text, "msg msg-a", meta=meta)
    return True
