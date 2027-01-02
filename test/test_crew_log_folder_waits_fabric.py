"""The eager folder's thread sleeps until there is work, with the fabric on."""

from __future__ import annotations

import queue
import threading
from types import SimpleNamespace

import pytest
from crew_log_fold_eager_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _isolated_home,
    _slot_log,
)

from kiro_crew.crew_log import eager
from kiro_crew.crew_log import projection as crew_log
from kiro_crew.testing.wait import default_timeout


class _Waits(queue.Queue):
    """The folder's queue. It notes the deadline of each wait for a wake."""

    deadlines: "list[float | None]"
    waits_again: threading.Event

    def get(self, block: bool = True, timeout: "float | None" = None):
        if block:
            self.deadlines.append(timeout)
            if len(self.deadlines) > 1:
                self.waits_again.set()
        return super().get(block, timeout)


@pytest.fixture
def waits(monkeypatch) -> "type[_Waits]":
    monkeypatch.setattr(_Waits, "deadlines", [], raising=False)
    monkeypatch.setattr(_Waits, "waits_again", threading.Event(), raising=False)
    eager.stop_for_tests()
    monkeypatch.setattr(
        eager, "queue", SimpleNamespace(Queue=_Waits, Empty=queue.Empty, Full=queue.Full)
    )
    return _Waits


def test_the_folder_waits_for_a_wake_or_a_stop_and_for_no_clock(waits, fabric_off_and_on):
    log = _slot_log("s-1", "chat-1")
    entry = log.append("turn/completed", {"turn": 1, "stop_reason": "end_turn"}, src="gateway")
    eager.note_commit(log.id, entry.type, entry.seq)
    assert eager.drain(default_timeout())
    assert crew_log._session_memos, "the wake was folded"
    assert waits.waits_again.wait(default_timeout())

    worker = eager._worker
    eager.stop_for_tests()  # raises when the thread does not end
    assert worker is not None and not worker.is_alive()
    assert set(waits.deadlines) == {None if fabric_off_and_on else eager._POLL_SECONDS}
