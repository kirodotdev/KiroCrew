"""Which app a browser op's session belongs to when it is not one of the app's slots.

The op route (``browser_ops.run_browser_op``) reads a dashboard slot's ``_app`` stamp.
Two more kinds of session belong to an app without being its slot, and get the same
read-only mode, ``browserSites`` confinement and bare context as its slots:

* a subagent the app spawned (:func:`child_apps`), found through the run record the
  tool gate reads its ``app`` from;
* a non-slot session such as an app's ``ctx.turns`` or cron session (:func:`prefix_app`).
  Its recorded app owns it; absent an owner, the longest installed ``<app>-`` prefix
  decides. A person's own chat is a slot, so it is never read this way.

Split out of ``browser_ops`` (which re-exports ``_child_apps``).
"""

from __future__ import annotations

from typing import Any


def child_apps(state: Any, session_key: str) -> tuple[str, ...]:
    """The spawning apps the tool gate gets from the named run and its live continuations."""
    if not session_key.startswith("subagent:"):
        return ()
    runs = getattr(getattr(state, "subagents", None), "_agents", {})
    return tuple(
        dict.fromkeys(
            run.app
            for run in runs.values()
            if run.app
            and (
                f"subagent:{run.id}" == session_key
                or (not run.done and run.conversation_key == session_key)
            )
        )
    )


def prefix_app(state: Any, slot_key: str, session_key: str) -> str:
    """Check slots by normalized key, but resolve ownership by full runtime key. Blocking."""
    slots = getattr(state, "_slots", None) or {}
    if not slot_key or (isinstance(slots, dict) and slot_key in slots):
        return ""
    from kiro_crew.apps.agent_turn_sdk import _entry_owner
    from kiro_crew.apps.browser_sites import app_browser_read_only
    from kiro_crew.apps.manager import installed_app_names
    from kiro_crew.session_map_selection import PENDING_OWNER

    key = session_key.removeprefix("dashboard:")
    try:
        owner = _entry_owner(state.sessions, key)
    except Exception:  # An unreadable map is not evidence of an unowned session.
        owner = PENDING_OWNER
    if owner and owner != PENDING_OWNER:
        return owner

    names = sorted(
        (n for n in installed_app_names() if key.startswith(f"{n}-")), key=len, reverse=True
    )
    if owner == PENDING_OWNER:
        # An uncertain owner must not gain permission to act from a longer prefix.
        for name in names:
            if app_browser_read_only(name):
                return name
    return names[0] if names else ""
