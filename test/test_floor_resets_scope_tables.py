"""The per-test floor empties two gatewayd tables a test can leave behind: the
scope stops in flight (a task of a closed loop would be awaited by the next
test's clean stop) and the recorded session folders (one test's folder would
answer for the next test's same session key)."""

from __future__ import annotations

import conftest_resets_memos

from kiro_crew.mcp_gateway import folder_scope, folder_scope_fabric, per_chat_copy


def test_the_floor_empties_the_scope_stops_and_the_session_folders(_floor_monkeypatch):
    _floor_monkeypatch.setattr(per_chat_copy, "_WRAP_REAPS", {"left-by-a-test"})
    _floor_monkeypatch.setattr(folder_scope, "_FOLDERS", type(folder_scope._FOLDERS)(k="/x"))
    _floor_monkeypatch.setattr(
        folder_scope_fabric, "_RUNTIMES", type(folder_scope_fabric._RUNTIMES)(k=(1, None))
    )
    conftest_resets_memos._to_import_state()
    assert per_chat_copy._WRAP_REAPS == set()
    assert len(folder_scope._FOLDERS) == 0
    assert len(folder_scope_fabric._RUNTIMES) == 0
