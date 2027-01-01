"""A worker's report that names a deliverable wakes its conductor, whatever its status.

The reported-deliverable entry under ``docs/decisions/``. These drive
the real store and the real ``WorkLedgerProbe``; the push half is the rendered-board
reading ``conductor_wake`` gates on.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew import conductor_wake, work_ledger
from kiro_crew.validation import WORK_REPORT_SCHEMA, ValidationError, validate_tool_args
from kiro_crew.work_vocab import WORK_MAX_DELIVERABLES

CONDUCTOR = "chat-conductor"
WORKER = "chat-worker"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))


@pytest.fixture
def clock(monkeypatch):
    """The store's stamp clock, so two reports never share a second."""
    from kiro_crew import work_ledger_records
    from kiro_crew.testing.clock import ManualClock

    manual = ManualClock()
    manual.install(monkeypatch, work_ledger_records, time=False, datetime=True)
    return manual


class _Job:
    id = "loop-1"


class _Ctx:
    def __init__(self) -> None:
        self.message = json.dumps({"conductor": CONDUCTOR})
        self.job = _Job()


def _briefs(item_id: str) -> list[str]:
    """The report wakes one patrol tick names for *item_id* (stalls left out: no
    worker session runs here)."""
    from kiro_crew.probes.work_ledger import WorkLedgerProbe

    probe = WorkLedgerProbe()
    ctx = _Ctx()
    probe.identity(ctx)
    tick = probe.observe(ctx)
    return [
        o.brief
        for o in tick.observations
        if f"item={item_id} " in o.brief and "reason=stall" not in o.brief
    ]


def _bound_item() -> str:
    work_ledger.ensure_conductor(CONDUCTOR, goal="take screenshots")
    created = work_ledger.apply_conductor_action(
        CONDUCTOR, "create", title="shots", acceptance={"kind": "human_approval"}
    )
    item_id = str(created["item"].item_id)
    work_ledger.apply_conductor_action(
        CONDUCTOR, "bind", item_id=item_id, worker_session_key=WORKER
    )
    return item_id


def _report(item_id: str, clock, **fields) -> None:
    clock.advance(30)
    work_ledger.apply_worker_report(CONDUCTOR, item_id, **{"status": "progress", **fields})


def test_a_progress_report_with_a_deliverable_wakes_once(clock):
    item_id = _bound_item()
    _report(item_id, clock, summary="shots saved", deliverables=["/tmp/shots/a.png"])
    assert _briefs(item_id) == [
        f"[work-ledger wake] item={item_id} deliverable new=1 seq=1 status=progress"
    ]
    assert _briefs(item_id) == [], "a re-read of the same deliverable is no news"


def test_two_deliverable_reports_before_a_tick_fold_into_one_wake(clock):
    item_id = _bound_item()
    _report(item_id, clock, summary="first shot", deliverables=["/tmp/shots/a.png"])
    _report(
        item_id,
        clock,
        summary="video too",
        deliverables=["https://example.com/v.mp4", "/tmp/shots/b.png"],
    )
    assert _briefs(item_id) == [
        f"[work-ledger wake] item={item_id} deliverable new=3 seq=1-3 status=progress"
    ]
    _report(item_id, clock, summary="one more", deliverables=["/tmp/shots/a.png"])
    assert _briefs(item_id) == [
        f"[work-ledger wake] item={item_id} deliverable new=1 seq=4 status=progress"
    ], "a file saved again is a new version"


def test_later_wakes_on_the_item_never_re_announce_old_deliverables(clock, monkeypatch):
    """The delivered ``seq`` outlives the 12-token seen set that busy items turn over."""
    from kiro_crew import ledger_wake

    # Fifteen wakes inside the test's real hour; the budget is not what is under test.
    monkeypatch.setattr(ledger_wake, "MAX_WAKES_PER_ITEM_PER_HOUR", 100)
    item_id = _bound_item()
    _report(item_id, clock, summary="shots", deliverables=["/tmp/shots/a.png"])
    assert len(_briefs(item_id)) == 1
    for n in range(15):
        _report(item_id, clock, status="question", summary=f"which branch, take {n}?")
        briefs = _briefs(item_id)
        assert briefs == [f"[work-ledger wake] item={item_id} status=question"], n
    _report(item_id, clock, summary="one more", deliverables=["/tmp/shots/b.png"])
    assert _briefs(item_id) == [
        f"[work-ledger wake] item={item_id} deliverable new=1 seq=2 status=progress"
    ]


def test_rows_past_the_cap_before_a_tick_are_counted_on_the_wake(clock):
    item_id = _bound_item()
    many = [f"/tmp/shots/{n}.png" for n in range(WORK_MAX_DELIVERABLES)]
    _report(item_id, clock, summary="ten shots", deliverables=many)
    _report(item_id, clock, summary="one more", deliverables=["/tmp/shots/x.png"])
    assert _briefs(item_id) == [
        f"[work-ledger wake] item={item_id} deliverable new=10 seq=2-11 not_held=1 "
        "status=progress"
    ]


def test_a_plain_progress_report_does_not_wake(clock):
    item_id = _bound_item()
    _report(item_id, clock, summary="working")
    _report(item_id, clock, summary="still working")
    assert _briefs(item_id) == []


def test_the_cap_is_enforced_by_the_schema_and_the_store(clock):
    item_id = _bound_item()
    too_many = [f"/tmp/f{n}.png" for n in range(WORK_MAX_DELIVERABLES + 1)]
    with pytest.raises(ValidationError):
        validate_tool_args(
            {"status": "progress", "summary": "x", "deliverables": too_many}, WORK_REPORT_SCHEMA
        )
    with pytest.raises(work_ledger.WorkLedgerError) as raised:
        _report(item_id, clock, summary="x", deliverables=too_many)
    assert raised.value.code == work_ledger.CODE_FIELD_TOO_LONG
    with pytest.raises(work_ledger.WorkLedgerError) as raised:
        _report(item_id, clock, summary="x", deliverables=["shots/a.png"])
    assert (raised.value.code, raised.value.field) == (
        work_ledger.CODE_INVALID_VALUE,
        "deliverables[0]",
    )
    # The item keeps at most the cap, newest first.
    for n in range(WORK_MAX_DELIVERABLES + 3):
        _report(item_id, clock, summary="x", deliverables=[f"/tmp/f{n}.png"])
    rows = work_ledger.read_work_item(CONDUCTOR, item_id).deliverables
    assert len(rows) == WORK_MAX_DELIVERABLES
    assert rows[0] == {
        "seq": WORK_MAX_DELIVERABLES + 3,
        "ref": f"/tmp/f{WORK_MAX_DELIVERABLES + 2}.png",
        "at": rows[0]["at"],
    }


def test_the_paths_show_in_the_ledger_read_and_survive_a_later_report(clock):
    item_id = _bound_item()
    _report(item_id, clock, summary="shots", deliverables=["/tmp/shots/a.png"])
    _report(item_id, clock, summary="no file this time")
    row = work_ledger.read_work_item(CONDUCTOR, item_id).to_dict()
    assert [d["ref"] for d in row["deliverables"]] == ["/tmp/shots/a.png"]
    assert row["deliverables"][0]["seq"] == 1


def test_the_push_names_an_item_whose_deliverable_seq_rose():
    """Read from the rows' ``seq``, so a plain report folded into the same publication
    cannot hide a new row, and a re-publication names nothing."""
    registry = conductor_wake._Registry()

    def board(*seqs: int) -> dict:
        return {
            "items": [
                {
                    "item_id": f"it_{n}",
                    "status": "progress",
                    "deliverables": [{"seq": seq, "ref": "/tmp/a.png", "at": "t"}] if seq else [],
                }
                for n, seq in enumerate(seqs)
            ]
        }

    def risen(value: dict, order=None) -> list[str]:
        return registry.note_seqs("b", conductor_wake._board_seqs(value), order)

    assert risen(board(1, 0)) == [], "first sight names nothing"
    assert risen(board(1, 0)) == []
    assert risen(board(1, 2)) == ["it_1"]
    # A delta carrying only it_0, whose row rose; it_1 is held.
    assert risen(board(3), order=["it_0", "it_1"]) == ["it_0"]
    assert registry.seqs["b"] == {"it_0": 3, "it_1": 2}


def test_a_waking_report_that_adds_a_deliverable_pushes_once_through_the_window(monkeypatch):
    """The risen ``seq`` push is the item's only push, so the window is not cut short."""
    import asyncio

    fired: list[tuple[str, bool]] = []

    async def _fake_fire(svc, board, item_id="", *, batch=False):
        fired.append((item_id, batch))
        return "loop-1"

    monkeypatch.setattr(conductor_wake, "_fire", _fake_fire)
    monkeypatch.setattr(conductor_wake, "work_ledger_loop_id", lambda svc, board: "loop-1")
    conductor_wake.reset_for_tests()
    row = {"item_id": "it_1", "status": "progress", "last_report_at": "t1", "deliverables": []}
    first = [("it_1", "t1", "progress")]
    asyncio.run(conductor_wake._observe_board(None, "b", first, None, None, {"it_1": 0}))
    moved = {**row, "status": "question", "last_report_at": "t2"}
    items = conductor_wake._board_items({"items": [moved]})
    asyncio.run(conductor_wake._observe_board(None, "b", items, None, None, {"it_1": 1}))
    conductor_wake.reset_for_tests()
    assert fired == [("it_1", True)]


@pytest.mark.parametrize(
    "ref",
    [
        r"\\fileserver\share\shots\a.png",
        r"C:\shots\a.png",
        "/tmp/a.png",
        "https://x.test/v",
        # A signed link whose signature the route redacted before the check.
        "https://b.test/v.mp4?X-Sig=[REDACTED: credential]",
    ],
)
def test_absolute_paths_of_each_platform_and_urls_are_accepted(ref):
    assert work_ledger._require_deliverables([ref]) == [ref]


def test_a_url_with_no_host_or_a_space_in_its_host_is_refused():
    for ref in ["https:///v", "https://", "https://a b/v"]:
        with pytest.raises(work_ledger.WorkLedgerError):
            work_ledger._require_deliverables([ref])


def test_a_report_reads_the_boards_list_of_items_once():
    """The cost of one report's news grows with the board, not with its square."""
    from kiro_crew import conductor_wake

    class _Order(list):
        reads = 0

        def __iter__(self):
            type(self).reads += 1
            return super().__iter__()

    registry = conductor_wake._Registry()
    ids = [f"it_{n}" for n in range(50)]
    assert registry.note_seqs("b", dict.fromkeys(ids, 1), None) == []

    assert registry.note_seqs("b", {"it_7": 2}, _Order(ids[:-1])) == ["it_7"]

    assert _Order.reads == 1
    assert registry.seqs["b"] == {**dict.fromkeys(ids[:-1], 1), "it_7": 2}, "it_49 left the board"
