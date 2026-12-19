"""Reads of a stub conversation log, which has no archive.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

from conftest_guards import per_test_guard

#: Name prefixes of the test modules that load slots or cron tabs, or build a replay, a
#: closed worker's lane or the cancelled-turn note, from a mock or hand-written log. A
#: prefix, never a whole module name, which ``scripts/leaf_test_scope.py`` would read as
#: a use of that module.
_STUB_LOG_MODULES = (
    "test_agent_cross_",
    "test_channel_",
    "test_context_composition_",
    "test_crew_time",
    "test_cron_",
    "test_dashboard_cron_",
    "test_image_refs_",
    "test_kas_cron_",
    "test_member_memory_",
    "test_memory_no_",
    "test_redaction_one_",
    "test_rehydrate_",
    "test_replay_",
    "test_slack_",
    "test_slot_list_",
    "test_telegram_",
    "test_thread_con",
    "test_warm_task_",
)


@per_test_guard
def _stub_logs_have_no_archive(request, _floor_monkeypatch):
    """Let a stub log with only the live reads be read as a chat that never rotated.

    A real ``ConversationLog`` still takes the real read, which looks for its archive.
    """
    if not request.module.__name__.startswith(_STUB_LOG_MODULES):
        return
    from kiro_crew import history_archive_tail
    from kiro_crew.dashboard import restored_rows
    from kiro_crew.history import ConversationLog

    read_real = restored_rows.read
    real_stems = history_archive_tail._stems

    def read(log, key, *, chained=True):
        if isinstance(log, ConversationLog):
            return read_real(log, key, chained=chained)
        rows = log.read_messages_chained(key) if chained else log.read_messages(key)
        return restored_rows.RestoredRows(rows, 0)

    def stems(log, key, chained):
        # ``type``: a mock with the class as its spec answers ``isinstance``.
        return real_stems(log, key, chained) if issubclass(type(log), ConversationLog) else []

    _floor_monkeypatch.setattr(restored_rows, "read", read)
    _floor_monkeypatch.setattr(history_archive_tail, "_stems", stems)
