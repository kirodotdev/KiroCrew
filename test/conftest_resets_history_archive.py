"""Per-test reset of ``kiro_crew.history_archive_text``'s parsed-segment memo, and the
reads of a stub conversation log, which has no archive.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard

#: Name prefixes of the test modules that load slots or cron tabs, or build a replay, a
#: closed worker's lane or the cancelled-turn note, from a mock or hand-written log. A
#: prefix, never a whole module name, which ``scripts/leaf_test_scope.py`` would read as
#: a use of that module.
_STUB_LOG_MODULES = (
    "test_agent_cross_",
    "test_channel_",
    "test_chat_slot_con",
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
def _reset_history_archive_segment_memo(request, _floor_monkeypatch):
    """Start each test with the archive-segment memo empty and its byte count at zero.

    ``history_archive_text`` memoizes parsed ``rotate`` segments in a module-level
    ``_segment_memo`` (a byte-bounded ``_LRUCache``), and the row digests a rotation
    compares against in ``_digest_memo``; ``history_archive_rows`` holds each segment's
    row offsets in ``_offsets_memo``; ``history_archive_tail`` remembers which chats own a
    segment in ``_OWNERS`` and which it logged in ``_UNCLEAR_LOGGED``; ``history_projection_reads`` holds each
    segment's file-change rows in ``_segment_file_changes``; ``history_line_writes`` holds
    the first-line writes of each transcript in ``_writes`` and what this process wrote since a
    reader scanned it in ``_chains``; ``history_late_results`` holds
    where it found carried results in ``_scanned``. So a test that searches or rotates archives
    would otherwise leave its cached segments and spent budget for the next test on the
    same worker. The stub logs' reads are set here too: one guard, one import.
    """
    _stub_logs_have_no_archive(request, _floor_monkeypatch)

    def clear():
        for module_name, name in (
            ("kiro_crew.history_archive_text", "_segment_memo"),
            ("kiro_crew.history_archive_text", "_digest_memo"),
            ("kiro_crew.history_archive_rows", "_offsets_memo"),
            ("kiro_crew.history_archive_tail", "_OWNERS"),
            ("kiro_crew.history_projection_reads", "_segment_file_changes"),
            ("kiro_crew.history_archive_tail", "_UNCLEAR_LOGGED"),
            ("kiro_crew.history_line_writes", "_writes"),
            ("kiro_crew.history_line_writes", "_chains"),
            ("kiro_crew.history_late_results", "_scanned"),
        ):
            memo = getattr(sys.modules.get(module_name), name, None)
            if memo is not None:
                memo.clear()  # the shared LRU cache clears under its own lock

    clear()
    try:
        yield
    finally:
        clear()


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
