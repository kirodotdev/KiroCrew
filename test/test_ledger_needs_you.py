"""A busy conductor is told again about the work items that still wait on it.

A ``blocked`` / ``question`` / ``done`` report and a stall each woke the conductor
once. A conductor busy with other work at that moment had nothing left to bring it
back. These pin the reminder: the ``[needs you]`` list on every patrol turn and
heartbeat, for as long as an item waits.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from kiro_crew import ledger_attention, work_ledger

CONDUCTOR = "chat-conductor"
WORKER = "chat-worker"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))


_workers = iter(range(1_000_000))


def _item(title: str = "port the gate", *, bind: bool = True) -> str:
    work_ledger.ensure_conductor(CONDUCTOR, goal="ship")
    created = work_ledger.apply_conductor_action(
        CONDUCTOR, "create", title=title, acceptance={"kind": "human_approval"}
    )
    item_id = str(created["item"].item_id)
    if bind:
        work_ledger.apply_conductor_action(
            CONDUCTOR, "bind", item_id=item_id, worker_session_key=f"{WORKER}-{next(_workers)}"
        )
    return item_id


def _report(item_id: str, status: str) -> None:
    work_ledger.apply_worker_report(CONDUCTOR, item_id, status=status, summary="said")


def _read(item_id: str) -> work_ledger.WorkItem:
    item = work_ledger.read_work_item(CONDUCTOR, item_id)
    assert item is not None
    return item


# -- is_unanswered ---------------------------------------------------------------


@pytest.mark.parametrize("status", ["blocked", "question", "done"])
def test_a_report_that_waits_on_the_conductor_is_unanswered(status):
    item_id = _item()
    _report(item_id, status)
    assert ledger_attention.is_unanswered(CONDUCTOR, _read(item_id)) is True


def test_a_decide_after_the_report_answers_it():
    item_id = _item()
    _report(item_id, "question")
    work_ledger.apply_conductor_action(CONDUCTOR, "decide", item_id=item_id, decision="do X")
    assert ledger_attention.is_unanswered(CONDUCTOR, _read(item_id)) is False


def test_a_persons_steer_clears_the_item_from_the_list_and_the_board():
    from kiro_crew.dashboard.handlers import work_ledger_board as board

    item_id = _item_with("question")

    def board_outstanding() -> bool:
        tail = board._tail_events(CONDUCTOR, item_id, board._MAX_EVENT_TAIL)
        return board._is_outstanding(_read(item_id), [event.to_dict() for event in tail])

    resolvers = {"running": lambda _k: True, "closed": lambda _k: False}
    assert [row.item_id for row in ledger_attention.rows(CONDUCTOR, **resolvers)] == [item_id]
    assert board_outstanding() is True
    work_ledger.apply_person_steer(CONDUCTOR, item_id, "use the other API")
    assert ledger_attention.rows(CONDUCTOR, **resolvers) == []
    assert board_outstanding() is False


def test_an_ask_relayed_to_a_person_is_an_answer_for_now():
    item_id = _item_with("question")
    work_ledger.apply_ask_record(CONDUCTOR, item_id, what="answer the worker")
    assert ledger_attention.is_unanswered(CONDUCTOR, _read(item_id)) is False


def test_a_report_after_the_ask_is_a_new_question():
    item_id = _item_with("question")
    work_ledger.apply_ask_record(CONDUCTOR, item_id, what="answer the worker")
    assert ledger_attention.rows(CONDUCTOR, running=lambda _k: True, closed=lambda _k: False) == []
    _report(item_id, "blocked")
    rows = ledger_attention.rows(CONDUCTOR, running=lambda _k: True, closed=lambda _k: False)
    assert [(row.item_id, row.case) for row in rows] == [(item_id, "unanswered")]


def test_a_decide_answers_a_step_done_too():
    item_id = _item_with("done")
    work_ledger.apply_conductor_action(CONDUCTOR, "decide", item_id=item_id, decision="next step")
    assert ledger_attention.is_unanswered(CONDUCTOR, _read(item_id)) is False


def test_progress_and_no_report_are_the_workers_move():
    item_id = _item()
    assert ledger_attention.is_unanswered(CONDUCTOR, _read(item_id)) is False
    _report(item_id, "progress")
    assert ledger_attention.is_unanswered(CONDUCTOR, _read(item_id)) is False


def _item_with(status: str) -> str:
    item_id = _item()
    _report(item_id, status)
    return item_id


# -- the [needs you] list ----------------------------------------------------------


def test_the_list_names_stale_and_unanswered_items_oldest_first(monkeypatch):
    from kiro_crew import work_ledger_records
    from kiro_crew.testing.clock import ManualClock

    clock = ManualClock()
    clock.install(monkeypatch, work_ledger_records, time=False, datetime=True)
    asked = _item_with("question")
    clock.advance(3600)
    silent = _item("a long title " * 10)
    _report(silent, "progress")
    clock.advance(3600)
    _item_with("progress")  # its worker is quiet for less than the window
    now = datetime.fromtimestamp(clock.time(), timezone.utc) + timedelta(minutes=10)
    rows = ledger_attention.rows(
        CONDUCTOR, running=lambda _k: False, closed=lambda _k: False, now=now
    )
    assert [(row.item_id, row.case) for row in rows] == [
        (asked, "unanswered"),
        (silent, "stale"),
    ]
    structural = ledger_attention.render(rows, titles=False)
    assert structural.startswith("[needs you] 2 open items wait on you")
    assert f"- {asked} unanswered 2h status=question worker=idle" in structural
    assert "a long title" not in structural
    titled = ledger_attention.render(rows, titles=True)
    assert '"a long title' in titled and "..." in titled


def test_a_done_whose_worker_still_watches_its_merge_is_not_listed():
    _item_with("done")
    watching = ledger_attention.rows(
        CONDUCTOR, running=lambda _k: False, closed=lambda _k: False, looping=lambda _k: True
    )
    gone = ledger_attention.rows(CONDUCTOR, running=lambda _k: False, closed=lambda _k: True)
    assert watching == []
    assert [row.case for row in gone] == ["unanswered"]


def test_a_done_whose_worker_loop_is_failing_is_listed():
    done = _item_with("done")
    failing = ledger_attention.rows(
        CONDUCTOR,
        running=lambda _k: False,
        closed=lambda _k: False,
        looping=lambda _k: True,
        failing=lambda _k: True,
    )
    assert [(row.item_id, row.case) for row in failing] == [(done, "unanswered")]


def test_a_done_whose_worker_loops_only_in_its_person_wait_hold_is_listed():
    done = _item_with("done")
    held = ledger_attention.rows(
        CONDUCTOR,
        running=lambda _k: False,
        closed=lambda _k: False,
        looping=lambda _k: True,
        reporting=lambda _k: False,
    )
    assert [(row.item_id, row.case) for row in held] == [(done, "unanswered")]


class _HoldLoop:
    def __init__(self, slot_key: str, **fields) -> None:
        self.slot_key = slot_key
        self.active = True
        self.max_cycles = 24
        self.cycle_count = 0
        self.max_runtime_secs = 0
        self.created_ts = 0.0
        self.approval_stalled = False
        self.waiting_on_person = fields.pop("waiting_on_person", False)
        assert not fields


class _LoopTable:
    def __init__(self, *loops: _HoldLoop) -> None:
        self._loops = {loop.slot_key: loop for loop in loops}

    def get_by_slot(self, slot_key: str):
        return self._loops.get(slot_key)


def test_a_loop_in_its_person_wait_hold_loops_but_does_not_report():
    from kiro_crew import ledger_wake

    held = _LoopTable(_HoldLoop("chat-1", waiting_on_person=True))
    assert ledger_wake.worker_looping(held, "chat-1") is True
    assert ledger_wake.worker_loop_can_report(held, "chat-1") is False
    assert ledger_wake.worker_loop_can_report(_LoopTable(_HoldLoop("chat-1")), "chat-1") is True
    assert ledger_wake.worker_loop_can_report(None, "chat-1") is False


def test_the_gateway_list_asks_whether_the_worker_loop_can_report():
    done = _item_with("done")
    service = SimpleNamespace(
        _worker_running=lambda _k: False,
        _worker_closed=lambda _k: False,
        _worker_looping=lambda _k: True,
        _worker_loop_held=lambda _k: False,
        get_by_slot=lambda _k: _HoldLoop(WORKER, waiting_on_person=True),
    )
    assert done in ledger_attention.block_for(CONDUCTOR, titles=False, service=service)


def test_a_report_after_the_ask_lets_a_stale_item_show(monkeypatch):
    item_id = _item("waits on a person")
    work_ledger.apply_ask_record(CONDUCTOR, item_id, what="answer the worker")
    monkeypatch.setattr(work_ledger, "is_stale", lambda _item, **_kw: True)
    resolvers = {"running": lambda _k: False, "closed": lambda _k: False}
    assert ledger_attention.rows(CONDUCTOR, **resolvers) == [], "the ask is current"
    _report(item_id, "progress")
    assert [row.case for row in ledger_attention.rows(CONDUCTOR, **resolvers)] == ["stale"]


def test_a_persons_steer_after_the_ask_lets_a_stale_item_show(monkeypatch):
    item_id = _item("waits on a person")
    work_ledger.apply_ask_record(CONDUCTOR, item_id, what="answer the worker")
    monkeypatch.setattr(work_ledger, "is_stale", lambda _item, **_kw: True)
    resolvers = {"running": lambda _k: False, "closed": lambda _k: False}
    assert ledger_attention.rows(CONDUCTOR, **resolvers) == [], "the ask stands"
    work_ledger.apply_person_steer(CONDUCTOR, item_id, "use the other API")
    assert [row.case for row in ledger_attention.rows(CONDUCTOR, **resolvers)] == ["stale"]


def test_the_list_and_the_board_agree_on_one_ledger():
    from kiro_crew.dashboard.handlers import work_ledger_board as board

    unanswered = _item_with("question")
    decided = _item_with("question")
    work_ledger.apply_conductor_action(CONDUCTOR, "decide", item_id=decided, decision="do X")
    silent = _item_with("progress")
    asked = _item_with("progress")
    work_ledger.apply_ask_record(CONDUCTOR, asked, what="answer the worker")
    steered = _item_with("progress")
    work_ledger.apply_ask_record(CONDUCTOR, steered, what="answer the worker")
    work_ledger.apply_person_steer(CONDUCTOR, steered, "use the other API")
    asked_question = _item_with("question")
    work_ledger.apply_ask_record(CONDUCTOR, asked_question, what="answer the worker")
    reasked = _item_with("question")
    work_ledger.apply_ask_record(CONDUCTOR, reasked, what="answer the worker")
    _report(reasked, "blocked")

    later = datetime.now(timezone.utc) + timedelta(days=2)
    listed = {
        row.item_id: row.case
        for row in ledger_attention.rows(
            CONDUCTOR, running=lambda _k: False, closed=lambda _k: False, now=later
        )
    }

    expected: dict[str, str] = {}
    for item in work_ledger.list_work_items(CONDUCTOR):
        tail = [
            e.to_dict() for e in board._tail_events(CONDUCTOR, item.item_id, board._MAX_EVENT_TAIL)
        ]
        waits = board.awaits_person(item, tail)
        answered = board.answered_since_report(item, tail)
        stale = work_ledger.is_stale(
            item,
            worker_running=False,
            worker_closed=False,
            worker_looping=False,
            worker_loop_held=False,
            now=later,
        )
        if item.status == "question":
            assert board._is_outstanding(item, tail) is (not answered)
        if item.status in ("blocked", "question") and not answered and not waits:
            expected[item.item_id] = "unanswered"
        elif stale and not waits:
            expected[item.item_id] = "stale"
    assert listed == expected
    assert listed[unanswered] == "unanswered" and listed[reasked] == "unanswered"
    assert listed[steered] == "stale" and listed[silent] == "stale"
    assert asked not in listed and asked_question not in listed
    assert listed.get(decided) != "unanswered"


def test_the_list_shows_eight_rows_and_counts_the_rest():
    for _ in range(ledger_attention.MAX_ROWS + 3):
        _item_with("blocked")
    text = ledger_attention.block_for(CONDUCTOR, titles=False, service=_Service())
    assert text.count("\n- it_") == ledger_attention.MAX_ROWS
    assert "+3 more" in text


def test_nothing_waiting_and_no_service_leave_the_turn_alone(monkeypatch):
    _item_with("progress")
    assert ledger_attention.block_for(CONDUCTOR, titles=True, service=_Service()) == ""
    import kiro_crew.autonudge as autonudge

    monkeypatch.setattr(autonudge, "get_instance", lambda: None)
    _item_with("question")
    assert ledger_attention.block_for(CONDUCTOR, titles=True) == ""


class _Service:
    """The four liveness resolvers the auto-nudge service carries."""

    def _worker_running(self, _key: str) -> bool:
        return True

    def _worker_closed(self, _key: str) -> bool:
        return False

    def _worker_looping(self, _key: str) -> bool:
        return False

    def _worker_loop_held(self, _key: str) -> bool:
        return False


# -- the heartbeat -----------------------------------------------------------------


def test_the_heartbeat_carries_the_list_before_the_quiet_rule():
    from kiro_crew.dashboard import goal_reminder

    rec = {"goals": [{"id": "g1", "text": "ship"}], "key_results": [], "schedules": {}}
    listed = "[needs you] 1 open item waits on you, oldest first:"
    prompt = goal_reminder.heartbeat_prompt(
        rec, has_session_tools=True, ledger=True, needs_you=listed
    )
    quiet = goal_reminder._HEARTBEAT_QUIET_END_LEDGER.strip()
    assert prompt.index(listed) < prompt.index(quiet)
    assert listed not in goal_reminder.heartbeat_prompt(rec, has_session_tools=True, ledger=True)


def test_the_heartbeat_reads_the_list_from_its_own_ledger(monkeypatch):
    from kiro_crew.dashboard import goal_reminder

    seen: list[tuple[str, bool]] = []

    def block_for(key, *, titles, service=None):
        seen.append((key, titles))
        return "LIST"

    monkeypatch.setattr(ledger_attention, "block_for", block_for)
    assert goal_reminder.needs_you_for("dashboard:" + CONDUCTOR) == "LIST"
    assert seen == [(CONDUCTOR, True)]
