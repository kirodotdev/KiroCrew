"""The consolidator's quiet-worker seams: main's counts off, quiet workers on.

``quiet_consolidation_fabric`` holds the quiet-worker check; the consolidator reads
the switch at its three counting sites (the restart seed, the per-turn and idle count,
the session end). Off, a worker check installed by mistake changes no count and the
class keeps main's members.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kiro_crew import quiet_consolidation_fabric as fabric
from kiro_crew.history import ConversationLog, HistoryConsolidator
from kiro_crew.session_map import SessionMap

WORKER = "dashboard:chat-quiet-w1"


def _consolidator(tmp_path) -> tuple[ConversationLog, HistoryConsolidator]:
    log = ConversationLog(base_dir=tmp_path / "sessions")
    log.init()
    cons = HistoryConsolidator(
        log=log,
        memory=MagicMock(),
        sessions=SimpleNamespace(_session_map=SessionMap()),
        migrated=True,
        history_idle_secs=3600,
    )
    fabric.install_worker_check(cons, lambda key: key == WORKER)
    for i in range(4):
        log.append(WORKER, "user" if i % 2 == 0 else "assistant", f"m{i}")
    return log, cons


def _answers(cons: HistoryConsolidator) -> tuple:
    return (
        cons._count_rows(WORKER, None)[:2],
        WORKER in cons._scan_unconsolidated_transcripts(),
        cons._session_end_eligibility(WORKER)[:2],
    )


def test_off_every_count_is_main_s(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    _, cons = _consolidator(tmp_path)
    assert _answers(cons) == ((4, 4), True, (4, 4))


def test_on_an_unopened_worker_counts_nothing(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    _, cons = _consolidator(tmp_path)
    assert _answers(cons) == ((4, 0), False, (4, 0))
    fabric.note_person_opened(cons, WORKER, set)
    assert _answers(cons) == ((4, 4), True, (4, 4))


@pytest.mark.parametrize("name", ["quiet_worker", "note_person_opened", "worker_check"])
def test_the_class_has_no_quiet_worker_member(name) -> None:
    assert not hasattr(HistoryConsolidator, name)
