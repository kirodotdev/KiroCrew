"""The ``meta.kind`` values of the assistant-role system notices, and their test.

Dependency-free on purpose: :mod:`kiro_crew.context` and the ``context_assembly``
owners it is composed from read these rows and must stay free of
``kiro_crew.dashboard`` imports. :mod:`kiro_crew.dashboard.system_notices`, which
writes the notices, re-exports these names.
"""

SESSION_RELOAD_KIND = "session_reload"
#: The boundary row a mid-conversation agent, model, reasoning-effort or
#: workspace switch leaves when it resets the slot's agent session.
SESSION_SWITCH_KIND = "session_switch"
#: A Shared Crew notice naming who replaced a preference or lessons
#: (``shared_crew.memory_changes.NOTICE_KIND``).
MEMORY_CHANGE_KIND = "memory_change"
#: A Task Runner notice in the conversation that started the run
#: (``dashboard.task_run_notices``).
TASKRUNNER_NOTICE_KIND = "taskrunner_notice"

SYSTEM_NOTICE_KINDS: frozenset[str] = frozenset(
    {
        "compaction",
        SESSION_RELOAD_KIND,
        SESSION_SWITCH_KIND,
        MEMORY_CHANGE_KIND,
        TASKRUNNER_NOTICE_KIND,
    }
)

#: The notices that say the chat's agent session was replaced. An error from the
#: session before one is answered, so a remedy tied to that session (sign in, start
#: fresh after a context overflow) no longer stands. ``SESSION_BOUNDARY_KINDS`` in
#: ``website/src/lib/systemNotice.ts`` is the twin.
SESSION_BOUNDARY_KINDS: frozenset[str] = frozenset({SESSION_RELOAD_KIND, SESSION_SWITCH_KIND})


def is_system_notice(role: object, meta: object) -> bool:
    """True for an assistant-role system notice row.

    ``meta`` is checked with ``isinstance`` rather than the ``or {}`` idiom:
    ``append``'s ``meta: dict | None`` is not enforced at runtime, so a truthy
    non-dict would raise ``AttributeError`` on ``.get``.
    """
    return (
        role == "assistant" and isinstance(meta, dict) and meta.get("kind") in SYSTEM_NOTICE_KINDS
    )


def is_session_boundary_notice(role: object, meta: object) -> bool:
    """True for a system notice that says the chat's agent session was replaced."""
    return (
        is_system_notice(role, meta)
        and isinstance(meta, dict)
        and meta["kind"] in SESSION_BOUNDARY_KINDS
    )
