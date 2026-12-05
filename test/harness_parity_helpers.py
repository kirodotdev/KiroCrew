"""Declared backend-identity sites of the KAS session recap.

``test_harness_parity._DECLARED_IDENTITY_TESTS`` merges this table, so its scan and
its stale-entry check read these rows like the others. They sit here because that
test module is at the 2,000-line cap that ``scripts/check_file_line_cap.py`` enforces.
"""

from __future__ import annotations

KAS_RECAP_IDENTITY_TESTS: dict[tuple[str, str], str] = {
    ("src/kiro_crew/acp/runtime_reader_loop.py", "_reader_loop"): "Only KAS sends the "
    "load-window recap (``session_info_update``, ``kind: recap``). The positive test keeps "
    "every other harness's ``session/update`` off this path (H5/H13).",
    ("src/kiro_crew/acp/session_handle_kas.py", "take_session_recap"): "Only KAS emits the "
    "load-window recap. The positive test keeps every other harness's resume prefetch off "
    "the adapter-owned claim path (H5/H13).",
    ("src/kiro_crew/acp/session_handle_kas.py", "_is_kas_recap_frame"): "The pre-turn drain "
    "drops a post-turn recap by the KAS-only discriminant of ``_reader_loop`` above. Only "
    "KAS's wire defines a recap frame, so the positive test keeps every other harness's "
    "``session/update`` on the drain's leftover path (H5).",
}
