"""Which chat shows the live view of the window a session drives.

A chat's own turn drives a window under the chat's session. A sub-agent drives one under
its own (``subagent:<id>``), and no chat is named after that session, so its view is shown
in the chat that shows the sub-agent's other activity: the tab of the session its spawn
tree started from (``SubagentInfo.root_session_key``, else its parent), through
``chat_utils_slots.subagent_event_slot``. That is the rule every ``subagent_*`` frame
follows, so whoever reads the run's card in a chat, and nobody else, learns that it drives
a window. A nested run meets the same tab, as its root is the first session above it that
is not a sub-agent's. A run whose root has no open tab has no chat, so nothing shows.

The card's place is a row of that tab, read as the spawn is accepted
(:func:`spawn_place`): a turn that is removed, or that no page has loaded, holds no card,
and one that comes back (a refused edit) has its card again. No clock takes part.

The gateway makes the match, never the page: :func:`note_driven` stamps the run and sends
``subagent_computer_use`` for that tab, the reconnect snapshot carries the same stamp
(:func:`driving_fields`), and a card that wants the stream names its chat and the run,
which :func:`live_session` checks against each other before the hub hears of it.
"""

from __future__ import annotations

import logging
import math
from typing import Any

from kiro_crew.subagent_persistence import SUBAGENT_CONVERSATION_PREFIX

logger = logging.getLogger(__name__)

#: The rows a card may stand under: those a page keeps, live and after a reload.
_PLACES = frozenset({"user", "assistant", "tool", "nudge", "inject", "subagent"})

#: The frame that says a run of this tab drives a window: ``{id, slot, child_session,
#: computer_use}``. A ``subagent_*`` frame, under the scope of the others.
DRIVES_EVENT = "subagent_computer_use"


def live_key(session_key: str) -> str:
    """The key the live registry and the page keep *session_key* under.

    A chat is its tab's name, however the caller spells the session. A sub-agent keeps its
    own key: folded, it would read as the tab a person may name ``subagent_<id>``.
    """
    from kiro_crew.dashboard.state import _normalize_slot_key

    if session_key.startswith(SUBAGENT_CONVERSATION_PREFIX):
        return session_key
    return _normalize_slot_key(session_key)


def run_session(info: Any, run_id: str = "") -> str:
    """The session *info*'s run calls its tools under: a follow-up's is its first run's.

    *run_id* names a run whose record is gone (*info* is ``None``).
    """
    own = f"{SUBAGENT_CONVERSATION_PREFIX}{run_id or info.id}"
    return str(getattr(info, "conversation_key", "") or "") or own


def run_chat(info: Any) -> str:
    """The tab *info*'s activity is drawn in, or ``""`` for a run with no known parent."""
    from kiro_crew.dashboard.chat_utils_slots import subagent_event_slot

    root = getattr(info, "root_session_key", "") or getattr(info, "parent_session_key", "")
    return subagent_event_slot(root) if isinstance(root, str) and root else ""


def spawn_place(state: Any, parent_session_key: str, root_session_key: str) -> list[str]:
    """Where the card of a run spawned now stands: ``[mid, ts, top]``, each ``""`` if none.

    Read as the spawn is accepted, and carried with it through the queue
    (``_live_place``), so a run that waits for a free place keeps its own row. That is the
    newest row the transcript keeps, mostly the call that starts the run. A nested run
    stands where the one above it does (*top*, the run the chat started): the chat has no
    row of its own for it. A follow-up spawns under the session of its first run, so the
    run above is the newest one on that session. A scheduled run writes no row while it
    goes on, so it gives none. Never raises.
    """
    try:
        from kiro_crew.dashboard.chat_utils_slots import effective_session_key, subagent_event_slot
        from kiro_crew.dashboard.state import row_mid

        parent = str(parent_session_key or "")
        if parent.startswith(SUBAGENT_CONVERSATION_PREFIX):
            on_it = [run for run in state.subagents.all_agents if run_session(run) == parent]
            above = on_it[-1] if on_it else None
            if above is None:
                return ["", "", parent.removeprefix(SUBAGENT_CONVERSATION_PREFIX)]
            mid, ts = above.computer_use_row or ("", "")
            return [mid, ts, above.computer_use_top or above.id]
        root = str(root_session_key or "") or parent
        slot = state.get_slot(subagent_event_slot(root)) if root else None
        # A tab restored after a restart reads its rows from disk, which this loop must not:
        # the row that launched a run from it still names the run.
        if slot is None or getattr(slot, "window_pending", False) is True:
            return ["", "", ""]
        # A job's tab is shared: its running turn may be a person's, on another session.
        if parent.startswith("cron:") and not (
            slot.turn_running and effective_session_key(slot) == parent
        ):
            return ["", "", ""]
        # A waiting prompt's row is the next turn's; it keeps its entry's name after the wait.
        waiting = {item.get("id") for item in slot._queue}
        for row in reversed(slot.messages):
            entry = (row.get("meta") or {}).get("queuedEntryId")
            if row.get("role") in _PLACES and not (entry and entry in waiting):
                return [str(row_mid(row) or ""), str(row.get("ts") or ""), ""]
    except Exception:
        logger.debug("computer use live: a run's place was not read", exc_info=True)
    return ["", "", ""]


def run_started(state: Any, info: Any) -> None:
    """*info*'s run starts, on a session an earlier run may have used. Never raises.

    It may start before the end of the run it continues is told (:func:`run_ended`), so
    that run's watches end here at the latest: nobody watches this one yet. The window that
    run reached goes with its turn, as this one's prompt goes out.
    """
    try:
        session = run_session(info)
        for run in state.subagents.all_agents:
            if run.id != info.id and run_session(run) == session:
                _unwatch(session, run.id)
    except Exception:
        logger.debug("computer use live: a run's start was not recorded", exc_info=True)


def driving_fields(info: Any) -> dict[str, Any]:
    """``{"computer_use": {since, started, row, top}}`` once *info*'s run drove a window, else ``{}``.

    *since* is when its first such call began and *started* when the run did, both on the
    gateway's clock, which also stamps the relayed screenshots. *row* (``{mid, ts}``) and,
    for a nested run, *top* are its place: :func:`spawn_place`.
    """
    since = getattr(info, "computer_use_since", 0.0)
    if not isinstance(since, float) or since <= 0:
        return {}
    place: dict[str, Any] = {}
    if info.computer_use_row:
        place["row"] = dict(zip(("mid", "ts"), info.computer_use_row))
    if info.computer_use_top:
        place["top"] = info.computer_use_top
    return {"computer_use": {"since": since, "started": info.started, **place}}


def live_session(state: Any, slot_key: str, run_id: str, *, starts: bool) -> str:
    """The live registry's key for tab *slot_key*, or for its run *run_id*; ``""`` refuses.

    With no run it is the tab's own name. A run is accepted only for the tab its activity
    is drawn in, and with *starts* (a card that begins to watch) only while it runs: its
    session may already belong to a later run.
    """
    if not run_id:
        return slot_key
    manager = getattr(state, "subagents", None)
    info = manager.get(run_id) if manager is not None else None
    if info is None or run_chat(info) != slot_key or (starts and info.done):
        return ""
    return live_key(run_session(info))


def _run_on(state: Any, session_key: str) -> Any:
    """The run live on *session_key* now, or ``None``: a follow-up runs on its first run's key.

    The manager lists its runs in the order they started, so the last one is the newest,
    whatever the clock did meanwhile.
    """
    manager = getattr(state, "subagents", None)
    runs = list(getattr(manager, "running", None) or ())
    live = [run for run in runs if run_session(run) == session_key]
    return live[-1] if live else None


def active_run(state: Any, session_key: str) -> str:
    """The id of the run a call on *session_key* belongs to, read as the gateway accepts the
    call; ``""`` for a session that is no sub-agent's. Never raises."""
    if not session_key.startswith(SUBAGENT_CONVERSATION_PREFIX):
        return ""
    try:
        return str(getattr(_run_on(state, session_key), "id", ""))
    except Exception:
        logger.debug("computer use live: a call's run was not read", exc_info=True)
        return ""


def note_driven(state: Any, session_key: str, run_id: str, since: float) -> None:
    """A Computer Use call of run *run_id*, on *session_key*, that began at *since* returned.

    A call of the run before this one on the session (:func:`active_run`) says nothing. The run's first call that reached a window stamps the run and tells its chat's readers.
    Never raises. A call that reached none (refused, or a list of apps) says nothing, as
    there is no window to show; the session's last run left none (``live_source.prompt_began``).
    """
    try:
        from kiro_crew.computer_use.live_source import driving

        view = driving().view(session_key)
        if view is None or view.target is None:
            return
        info = _run_on(state, session_key)
        if info is None or info.id != run_id or info.computer_use_since:
            return
        if not math.isfinite(since):
            return
        info.computer_use_since = since
        chat = run_chat(info)
        if chat:
            frame = {"id": info.id, "slot": chat, "child_session": run_session(info)}
            state.broadcast_ws(DRIVES_EVENT, {**frame, **driving_fields(info)})
    except Exception:
        logger.debug("computer use live: a sub-agent's window was not announced", exc_info=True)


def run_ended(state: Any, info: Any) -> None:
    """*info*'s run is over: its stream and its watches end with it. Never raises.

    A follow-up runs on the same session, and may have started before this is told: what
    it drives and who watches it stay.
    """
    try:
        from kiro_crew.computer_use.live_source import driving

        session = run_session(info)
        _unwatch(session, info.id)
        if _run_on(state, session) is None:
            driving().turn_ended(session, final=True)
    except Exception:
        logger.debug("computer use live: a sub-agent's end was not recorded", exc_info=True)


def _unwatch(session: str, run_id: str) -> None:
    from kiro_crew.dashboard.computer_use_live_hub import get_computer_use_live_hub

    get_computer_use_live_hub().source.run_over(live_key(session), run_id)


__all__ = [
    "DRIVES_EVENT",
    "active_run",
    "driving_fields",
    "live_key",
    "live_session",
    "note_driven",
    "run_chat",
    "run_ended",
    "run_session",
    "run_started",
    "spawn_place",
]
