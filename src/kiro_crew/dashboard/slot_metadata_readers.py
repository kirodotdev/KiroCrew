"""Field readers of the slot metadata line (``metadata_codec``) that copy one value
onto the slot, or hand it to the owner that checks it.

A History resume takes the app label only beside the claim its constructor got
from the protected conversation record, never as authority from the metadata line.

Moved out of ``metadata_codec`` whole, bodies unchanged; ``metadata_codec`` imports
each of them back, so its table and every caller still name them there. Not an
owner of ``slot_persistence``: an owner imports no other owner, and the codec's
table needs these at import time. ``chat_persistence`` imports this module before
its owners, so the owners still import only what the facade imports.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kiro_crew.dashboard.crew_api_work_chat_terms import LABEL_ATTR, LABEL_KEY

if TYPE_CHECKING:
    from kiro_crew.dashboard.slot_persistence.metadata_codec import _Read


def _read_workspace(r: _Read) -> None:
    if r.meta.get("workspace"):
        r.slot.workspace = r.meta["workspace"]


def _read_memory_store(r: _Read) -> None:
    if r.meta.get("memory_store"):
        r.slot.memory_store = str(r.meta["memory_store"])


def _read_agent_kind(r: _Read) -> None:
    # The namespace the agent was picked in survives with the pick: a
    # template-picked slot must not come back lighting the same-name member row.
    # Only the two known values are honoured.
    if r.meta.get("agent_kind") in ("member", "template"):
        r.slot.agent_kind = r.meta["agent_kind"]


def _read_backend(r: _Read) -> None:
    # The harness the session was created on. Restored as stored and published
    # to the selection's in-memory pick table, so the first turn after a restart
    # allocates on it. A value governance has since denied still reads back: the
    # selection gate degrades it with the reason in the log.
    value = r.meta.get("backend")
    if isinstance(value, str) and value and len(value) <= 64:
        from kiro_crew import members as members_mod  # members imports artifacts: see cp

        r.slot.backend = value
        members_mod.note_session_backend_pick(r.slot.key, value)


def _read_trigger_skills(r: _Read) -> None:
    # The worker's conductor-chosen trigger list. A malformed value reads as no
    # list; the trigger path holds a well-formed one to the session's own scope.
    # Lazy, as `_read_backend`'s import is: only a restore pays for it.
    from kiro_crew.worker_trigger_skills import META_KEY, restored_trigger_skills

    r.slot.trigger_skills = restored_trigger_skills(r.meta.get(META_KEY))


def _read_context_withheld(r: _Read) -> None:
    # The context groups the session's creator left out. A malformed value reads
    # as none withheld. Lazy, as `_read_backend`'s import is.
    from kiro_crew.session_context_scope import META_KEY, restored

    r.slot.context_withheld = restored(r.meta.get(META_KEY))


def _read_crew_mode_agent(r: _Read) -> None:
    # The conductor the chat runs in Crew Mode: it marks the chat as Crew Mode until
    # the migration moves it onto ``agent.crew_mode_agent`` (``crew_mode.runs_crew_mode``).
    value = r.meta.get("crew_mode_agent")
    if isinstance(value, str) and value:
        r.slot.crew_mode_agent = value


def _read_reply_language(r: _Read) -> None:
    # The language the chat judged under Auto. Only a value the detector stores is
    # taken: the line is agent-writable, and this value names the reply language.
    from kiro_crew.reply_language import stored_code

    r.slot.reply_language = stored_code(r.meta.get("reply_language"))


def _read_app_agent_owner(r: _Read) -> None:
    from kiro_crew.dashboard import chat_persistence as cp  # circular import: facade imports owners

    cp._restore_app_agent_owner(r.slot, r.meta)


def _read_project(r: _Read) -> None:
    from kiro_crew.dashboard.transcript_binding import seed_project_line

    seed_project_line(r.state, r.slot, r.meta)


def _read_executor(r: _Read) -> None:
    from kiro_crew.dashboard import chat_persistence as cp  # circular import: facade imports owners

    cp._restore_executor(r.slot, r.meta)


def _read_crew_chat_app(r: _Read) -> None:
    # The editable label cannot restore authority. A History resume constructs
    # the slot with the claim its protected conversation record verified off-loop.
    from kiro_crew.dashboard.crew_api_app_turn import LOCAL_GRANT_APP_PREFIX
    from kiro_crew.dashboard.slot_persistence.metadata_codec import Resume

    label = r.meta.get(LABEL_KEY)
    if not (
        isinstance(label, dict)
        and set(label) == {"id", "name"}
        and all(isinstance(value, str) and value for value in label.values())
        and r.meta.get("app") == LOCAL_GRANT_APP_PREFIX + label["id"]
    ):
        return
    if isinstance(r.purpose, Resume) and r.slot._app != r.meta["app"]:
        return
    setattr(r.slot, LABEL_ATTR, {"id": label["id"], "name": label["name"]})
