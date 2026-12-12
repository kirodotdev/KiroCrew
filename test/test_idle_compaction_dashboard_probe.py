"""``session.idle_compaction``: the dashboard half of the idle check.

``chat_utils_completion.idle_compaction_blocker`` answers the signals only the
dashboard holds -- the slot, approvals, workflows and an active loop -- for the
manager's idle fire. The manager half is ``test_idle_compaction.py``.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.dashboard import chat_utils_completion

KEY = "dashboard:idle-compaction"


class TestDashboardProbe:
    def _state(self, slot: Any, approvals: dict | None = None) -> Any:
        return SimpleNamespace(
            get_slot=lambda name: slot if name == "slot-a" else None,
            _pending_approvals=approvals or {},
        )

    def _slot(self, **overrides: Any) -> Any:
        values: dict[str, Any] = {
            "key": "slot-a",
            "running": False,
            "_wake_starting_task": None,
            "queue_depth": 0,
            "_question_pending": {},
            "_compacting": False,
            "_pending_synthesis": False,
            "_subagent_deliveries_inflight": 0,
        }
        values.update(overrides)
        return SimpleNamespace(**values)

    @pytest.fixture(autouse=True)
    def _routes(self, _floor_monkeypatch):
        # Through the facade: several chat_utils owners bind this name, and the
        # facade mirrors a patch into each of them.
        _floor_monkeypatch.setattr(
            "kiro_crew.dashboard.chat_utils.dashboard_slot_key",
            lambda key: "slot-a" if key == KEY else "",
        )
        _floor_monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: None)

    @pytest.mark.parametrize(
        "overrides, expected",
        [
            ({}, None),
            ({"running": True}, "slot_turn"),
            ({"queue_depth": 2}, "slot_queue"),
            ({"_question_pending": {"q1": {}}}, "question"),
            ({"_pending_synthesis": True}, "slot_activity"),
        ],
    )
    def test_slot_signals(self, overrides, expected):
        state = self._state(self._slot(**overrides))
        assert chat_utils_completion.idle_compaction_blocker(state, KEY) == expected

    def test_no_open_tab_is_refused(self):
        assert chat_utils_completion.idle_compaction_blocker(self._state(None), KEY) == "no_slot"

    def test_a_pending_approval_on_the_slot_blocks(self):
        state = self._state(self._slot(), {"a1": {"slot": "slot-a"}})
        assert chat_utils_completion.idle_compaction_blocker(state, KEY) == "approval"

    def test_an_unfinished_workflow_blocks(self):
        state = self._state(self._slot())
        state.workflow_service = SimpleNamespace(
            registry=SimpleNamespace(has_pending_work_for=lambda key: key == KEY)
        )
        assert chat_utils_completion.idle_compaction_blocker(state, KEY) == "workflow"

    def test_a_workflow_for_another_session_does_not_block(self):
        state = self._state(self._slot())
        state.workflow_service = SimpleNamespace(
            registry=SimpleNamespace(has_pending_work_for=lambda key: False)
        )
        assert chat_utils_completion.idle_compaction_blocker(state, KEY) is None

    def test_an_armed_monitor_loop_blocks(self, monkeypatch):
        service = SimpleNamespace(get_by_slot=lambda key: SimpleNamespace(active=True))
        monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: service)
        state = self._state(self._slot())
        assert chat_utils_completion.idle_compaction_blocker(state, KEY) == "monitor_loop"

    @pytest.mark.parametrize(
        "due_in, cache_left, expected",
        [
            # The tick comes while the cache is warm: it reuses it, so no compaction.
            (30.0, 45.0, "monitor_loop"),
            (45.0, 45.0, "monitor_loop"),
            # A 12-minute loop on a 5-minute cache: its tick starts cold anyway.
            (465.0, 45.0, None),
            # No deadline (a fire in flight) or no known lifetime counts as soon.
            (None, 45.0, "monitor_loop"),
            (465.0, None, "monitor_loop"),
        ],
    )
    def test_an_active_loop_blocks_only_when_it_fires_before_the_cache_expires(
        self, monkeypatch, due_in, cache_left, expected
    ):
        now = 1_800_000_000.0
        monkeypatch.setattr(chat_utils_completion, "_wall_clock", lambda: now)
        due = 0.0 if due_in is None else now + due_in
        loop = SimpleNamespace(active=True, next_due_ts=due)
        service = SimpleNamespace(get_by_slot=lambda key: loop)
        monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: service)
        state = self._state(self._slot())
        assert chat_utils_completion.idle_compaction_blocker(state, KEY, cache_left) == expected

    def test_a_stopped_loop_does_not_block(self, monkeypatch):
        loop = SimpleNamespace(active=False, next_due_ts=0.0)
        service = SimpleNamespace(get_by_slot=lambda key: loop)
        monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: service)
        state = self._state(self._slot())
        assert chat_utils_completion.idle_compaction_blocker(state, KEY, 45.0) is None

    def test_the_wired_probe_passes_the_cache_time_on(self, monkeypatch):
        installed: list[Any] = []
        state = self._state(self._slot())
        state.sessions = SimpleNamespace(set_idle_compaction_probe=installed.append)
        chat_utils_completion.wire_session_idle_compaction_probe(state)
        monkeypatch.setattr(chat_utils_completion, "_wall_clock", lambda: 1_000.0)
        loop = SimpleNamespace(active=True, next_due_ts=1_465.0)
        service = SimpleNamespace(get_by_slot=lambda key: loop)
        monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: service)
        (probe,) = installed
        assert probe(KEY, 45.0) is None
        assert probe(KEY, 600.0) == "monitor_loop"


@pytest.mark.parametrize("method", ["native", "soft"])
def test_the_idle_check_reads_a_task_review_tab_as_main_does(monkeypatch, method):
    """An idle compaction never rotates, so the idle check finds a session's tab by
    the routed slot key main uses (``dashboard_slot_key``) whatever
    ``session.compaction_method`` says. That key names no slot for a ``taskrunner:``
    chat key, so the published ``task-review-<token>`` tab is not an idle candidate."""
    from kiro_crew import session_surface
    from kiro_crew.dashboard.chat_utils import dashboard_slot_key

    key = "taskrunner:task-7:chat:tok7"
    # An idle tab in every other respect, so only the tab lookup can refuse it.
    review = SimpleNamespace(
        key="task-review-tok7",
        linked_session_key=key,
        running=False,
        _wake_starting_task=None,
        queue_depth=0,
        _question_pending={},
        _compacting=False,
        _pending_synthesis=False,
        _subagent_deliveries_inflight=0,
    )
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: None)
    monkeypatch.setattr(session_surface, "_dashboard_surfaced", frozenset({key}))
    monkeypatch.setattr(session_surface, "_dashboard_tabs", frozenset({(key, review.key)}))
    cfg = SimpleNamespace(session=SimpleNamespace(compaction_method=method))
    state = SimpleNamespace(
        get_slot=lambda name: review if name == review.key else None,
        _pending_approvals={},
        sessions=SimpleNamespace(_cfg=cfg),
    )

    assert dashboard_slot_key(key) != review.key
    assert chat_utils_completion.idle_compaction_blocker(state, key) == "no_slot"
