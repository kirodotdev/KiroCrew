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


def is_system_notice(role: object, meta: object) -> bool:
    """True for an assistant-role system notice row.

    ``meta`` is checked with ``isinstance`` rather than the ``or {}`` idiom:
    ``append``'s ``meta: dict | None`` is not enforced at runtime, so a truthy
    non-dict would raise ``AttributeError`` on ``.get``. A non-string ``kind``
    (a list read back from stored JSON) is an ordinary row, not a ``TypeError``.
    """
    if role != "assistant" or not isinstance(meta, dict):
        return False
    kind = meta.get("kind")
    return isinstance(kind, str) and kind in SYSTEM_NOTICE_KINDS
