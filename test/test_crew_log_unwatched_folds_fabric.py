"""The boards nobody looks at, with the fabric on.

The dashboard subscribes to boards only while a tab is open. The eager folder skips a
fold nobody subscribes to, but folds it often enough that the entries that move a board
leave less than one read's budget (``read_budget.K``) of records to a later reader, and to
the next process.
"""

from __future__ import annotations

from collections import Counter

import pytest
from crew_log_fold_eager_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _isolated_home,
    _memo_keys,
    _slot_log,
    _work_entry,
)
from guide_route_helpers import FakeState, run_guide_app
from member_goals_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    ORDINARY,
    _owner_ok,
    _quiet_sel,
    _seed,
    _slug,
)
from test_fold_watch_routing import (  # noqa: F401 -- rig and _tree register by import
    WILDCARD,
    _cells,
    _open,
    _report,
    _tree,
    rig,
)

from kiro_crew import members
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.crew_log import (
    CrewLog,
    bus,
    checkpoint,
    eager,
)
from kiro_crew.crew_log import projection as crew_log
from kiro_crew.crew_log import (
    projection_slot_memo,
    projection_workers,
    slot_backfill_child,
    unwatched_folds_fabric,
)
from kiro_crew.crew_log.read_budget import K
from kiro_crew.dashboard.handlers import member_goals, member_usage
from kiro_crew.dashboard.handlers.members_thread import _member_thread_slot
from kiro_crew.testing.wait import default_timeout

#: Slots of the routing suite's tree: A created A1, and nobody created A.
LEAD, WORKER = "A", "A1"


@pytest.fixture(autouse=True)
def _on(runtime_fabric_on) -> None:
    """Every case here runs as a gateway started with the switch on."""


# The dashboard's subscriptions


@pytest.mark.asyncio
async def test_the_boards_are_subscribed_only_while_a_tab_is_open(rig):  # noqa: F811
    held = rig.publisher.slot_subscription_cells
    assert held() == frozenset()
    assert not bus.slot_fold_wanted("Z", "radar")

    legacy = _open(rig.state, capable=False)
    assert held() == WILDCARD, "a tab that names no boards is pushed every one"
    assert bus.slot_fold_wanted("Z", "radar")
    rig.state.unregister_ws(legacy)
    assert held() == frozenset()

    watching = _open(rig.state, capable=True, watch=["A"])
    assert held() == _cells("A", "A1", "A2")
    rig.state.unregister_ws(watching)
    assert held() == frozenset()
    assert not bus.slot_fold_wanted("A", "work")


@pytest.mark.asyncio
async def test_a_tab_reads_what_came_before_it_and_is_pushed_what_comes_after(rig):  # noqa: F811
    assert rig.publisher.slot_subscription_cells() == frozenset()
    await _report("s-before", "B", "it-before")

    tab = _open(rig.state, capable=True, watch=["B"])
    board = crew_log.read_slot_projection("B", "work").value
    assert [item["item_id"] for item in board["items"]] == ["it-before"]
    await _report("s-after", "B", "it-after")
    (frame,) = tab.frames()
    assert {i["item_id"] for i in frame["value"]["items"]} == {"it-before", "it-after"}


@pytest.mark.asyncio
async def test_beside_a_tab_that_watches_a_board_the_others_are_left_to_their_reader(
    rig,  # noqa: F811
):
    await _report("s-alone", "B", "it-1")
    assert ("B", "work") in _memo_keys()
    tab = _open(rig.state, capable=True, watch=["A"])
    await _report("s-beside", "C", "it-2")
    assert ("C", "work") not in _memo_keys()
    rig.state.unregister_ws(tab)
    await _report("s-after", "C", "it-3")
    assert ("C", "work") in _memo_keys()


@pytest.mark.asyncio
async def test_without_a_tab_every_other_subscriber_still_gets_its_board(rig):  # noqa: F811
    assert rig.publisher.slot_subscription_cells() == frozenset()
    one, every = [], []
    bus.subscribe(bus.FOLD_ADVANCED, one.append, scope="slot", key="B", fold="work")
    await _report("s-keyed", "B", "it-1")
    bus.subscribe(bus.FOLD_ADVANCED, every.append, scope="slot", fold="work")
    await _report("s-wild", "C", "it-2")
    assert [event.key for event in one] == ["B"]
    assert [event.key for event in every] == ["C"]


# How far a fold nobody subscribes to falls behind


@pytest.fixture
def nobody_subscribes(_on):
    """As the dashboard's exporter leaves the folder with no tab open."""
    bus.set_slot_folds_on_demand(True)
    unwatched_folds_fabric.set_unwatched(True)


@pytest.fixture
def folded(monkeypatch) -> Counter:
    """How often the folder folded each (slot, fold)."""
    counts: Counter = Counter()
    real = eager._advance

    def advance(slot: str, name: str) -> None:
        counts[slot, name] += 1
        real(slot, name)

    monkeypatch.setattr(eager, "_advance", advance)
    return counts


def _wake(log: CrewLog, entry_type: str, data: dict, records: int = 1) -> None:
    """*records* entries of one type, woken the way the writer wakes the folder."""
    last = log.append_many([{"type": entry_type, "data": data}] * records, src="gateway")[-1]
    eager.note_commit(log.id, entry_type, last.seq)
    assert eager.drain(default_timeout())


def _turns(log: CrewLog, records: int) -> None:
    _wake(log, "turn/completed", {"turn": 1, "stop_reason": "end_turn"}, records)


def _steps(log: CrewLog, records: int) -> None:
    """Entries that move no slot fold."""
    _wake(log, "step/started", {"turn": 1, "step": 1}, records)


def _finished_logs(slot: str, logs: int, records: int) -> None:
    """*logs* logs of *slot*, each with a create, *records* turns and its closer."""
    for at in range(logs):
        log = _slot_log(f"s-{slot}-{at:03d}", slot)
        _wake(log, "session/spawned", {"child": {"slot": f"{slot}-child"}})
        _turns(log, records)
        _wake(log, "session/closed", {"reason": "reset"})


def _restart() -> None:
    """What a new process starts from: the logs and their savepoints, no warm cell."""
    eager.stop_for_tests()
    crew_log.forget_slot_folds()


def _decoded(monkeypatch, slot: str, name: str) -> int:
    """The records one read of *slot*'s *name* goes through, over every log it opens."""
    decoded = 0
    real = CrewLog.iter_from

    def iter_from(self, *args, **kwargs):
        nonlocal decoded
        for entry in real(self, *args, **kwargs):
            decoded += 1
            yield entry

    with monkeypatch.context() as patch:
        patch.setattr(CrewLog, "iter_from", iter_from)
        crew_log.read_slot_projection(slot, name)
    return decoded


def test_what_every_opener_moves_is_folded_once_the_log_has_half_a_budget_of_records(
    nobody_subscribes, folded, monkeypatch
):
    log = _slot_log("s-long", WORKER)
    cell = (WORKER, "workstreams")
    _turns(log, K // 2 - 1)
    assert folded[cell] == 0
    _steps(log, 1)
    assert folded[cell] == 1, "an entry that moves no board asks as well"
    _steps(log, 1)
    _turns(log, K - K // 2 - 2)
    assert folded[cell] == 1
    _turns(log, 1)
    assert folded[cell] == 2, "its first savepoint is due"
    _turns(log, K - 1)
    assert folded[cell] == 2
    _turns(log, 1)
    assert folded[cell] == 3
    _turns(log, 3)
    assert _decoded(monkeypatch, *cell) == 3, "a reader goes on from where the folder stood"


def test_an_entry_that_moves_no_board_asks_for_its_slot_only_while_a_first_fold_is_due(
    nobody_subscribes, monkeypatch
):
    """A session's log is made of such entries, so each of them has to cost next to nothing."""
    asked = []
    real = eager._slot_of

    def slot_of(unit: str) -> str:
        asked.append(unit)
        return real(unit)

    monkeypatch.setattr(eager, "_slot_of", slot_of)
    log = _slot_log("s-worker", WORKER)
    _steps(log, K // 2 - 1)
    assert asked == []
    _steps(log, 1)
    _steps(log, K // 2 - 1)
    assert len(asked) == 2
    _steps(log, 1)
    _steps(log, 1)
    assert len(asked) == 2


def test_a_board_a_session_moves_by_an_entry_of_its_own_is_folded_at_that_entry(
    nobody_subscribes, folded
):
    log = _slot_log("s-board", WORKER)
    for at in range(3):
        seq = _work_entry(log, f"it-{at}", slot=WORKER)
        eager.note_commit(log.id, "work/recorded", seq, board=WORKER)
        assert eager.drain(default_timeout())
    assert folded[WORKER, "work"] == 1
    assert folded[WORKER, "workstreams"] == 0


def test_a_chat_no_session_created_is_folded_at_its_first_entry(nobody_subscribes, folded):
    """A Bot's own chat is one, and its cards read only what is held."""
    log = _slot_log("s-plain", LEAD)
    _turns(log, 1)
    _turns(log, 1)
    assert folded[LEAD, "workstreams"] == 1


def test_a_restart_finds_the_savepoint_where_a_watched_fold_writes_it(
    nobody_subscribes, monkeypatch
):
    """Also the one after it, when the cell was read up to a later record meanwhile."""
    log = _slot_log("s-open", LEAD)
    _turns(log, K - 1)
    _turns(log, 1)
    _restart()
    assert _decoded(monkeypatch, LEAD, "workstreams") == 0
    _turns(log, 50)
    assert _decoded(monkeypatch, LEAD, "workstreams") == 50
    _turns(log, K - 50)
    _restart()
    assert _decoded(monkeypatch, LEAD, "workstreams") == 0


def test_a_state_that_cannot_be_saved_is_folded_once_per_budget_of_records(
    nobody_subscribes, folded, monkeypatch
):
    monkeypatch.setattr(checkpoint, "save_slot", lambda *args, **kwargs: False)
    log = _slot_log("s-big", LEAD)
    cell = (LEAD, "workstreams")
    _turns(log, K)
    assert folded[cell] == 1
    _turns(log, 1)
    _turns(log, K - 2)
    assert folded[cell] == 1
    _turns(log, 1)
    assert folded[cell] == 2


def test_a_log_that_grows_while_nobody_looks_costs_no_child_process(nobody_subscribes, monkeypatch):
    """One turn can append more than a budget of entries, none of which moves a board."""
    children = []

    def backfill_group(slot, names, **_kwargs) -> bool:
        children.extend(n for n in names if slot_backfill_child._can_earn_savepoint(slot, n))
        return False

    monkeypatch.setattr(slot_backfill_child, "usable", lambda: True)
    monkeypatch.setattr(slot_backfill_child, "backfill_group", backfill_group)
    lead, worker = _slot_log("s-lead", LEAD), _slot_log("s-worker", WORKER)
    _wake(lead, "session/spawned", {"child": {"slot": WORKER}})
    _steps(lead, K)
    _turns(worker, 1)
    for _ in range(8):
        _steps(worker, K // 4)
    _turns(worker, 1)
    assert children == []


def test_a_later_log_of_the_slot_is_folded_at_its_first_entry(nobody_subscribes, folded):
    cell = (WORKER, "workstreams")
    _finished_logs(WORKER, 1, 5)
    assert folded[cell] == 0
    log = _slot_log("s-second", WORKER)
    _turns(log, 1)
    assert folded[cell] == 1, "the history before it is not left to a reader"
    _turns(log, 1)
    assert folded[cell] == 1


def test_a_log_that_follows_one_never_closed_is_folded_at_its_first_entry(
    nobody_subscribes, folded
):
    """A session that ended without its closer leaves its cell held, and the records of its
    log count for the next savepoint."""
    cell = (LEAD, "workstreams")
    _turns(_slot_log("s-first", LEAD), K // 2)
    assert folded[cell] == 1
    log = _slot_log("s-second", LEAD)
    _turns(log, 1)
    assert folded[cell] == 2
    _turns(log, K - K // 2 - 2)
    assert folded[cell] == 2
    _turns(log, 1)
    assert folded[cell] == 3


def test_a_log_that_names_no_chat_has_no_board(nobody_subscribes, folded):
    _turns(_slot_log("s-nameless", ""), K // 2)
    assert not folded


def test_a_record_in_another_slots_log_leaves_the_board_it_names_alone(nobody_subscribes, folded):
    """The board's own log holds a copy of it, and that one is counted."""
    log = _slot_log("s-worker", WORKER)
    _turns(log, K)
    seq = _work_entry(log, "it-1", slot=LEAD)
    eager.note_commit(log.id, "work/recorded", seq, board=LEAD)
    assert eager.drain(default_timeout())
    assert folded[LEAD, "work"] == 0


def test_a_cell_somebody_wants_is_folded_once_a_batch(nobody_subscribes, folded):
    cell = (LEAD, "workstreams")
    bus.subscribe(bus.FOLD_ADVANCED, lambda event: None, scope="slot", key=cell[0], fold=cell[1])
    _turns(_slot_log("s-wanted", LEAD), K // 2)
    assert folded[cell] == 1


def test_a_cell_too_big_to_keep_is_left_to_its_reader(nobody_subscribes, folded, monkeypatch):
    monkeypatch.setattr(projection_slot_memo, "slot_fold_over_ceiling", lambda slot, name: True)
    _turns(_slot_log("s-big", LEAD), K)
    assert folded[LEAD, "workstreams"] == 0


@pytest.mark.parametrize("slot", [LEAD, WORKER])
def test_a_reader_after_a_restart_reads_the_same_however_many_logs_came_before(
    nobody_subscribes, monkeypatch, slot
):
    """``workers`` of the lead also reads its worker's logs."""
    home = str(crew_log.data_home())
    records = {}
    for logs in (3, 12):
        monkeypatch.setenv("KIROCREW_HOME", f"{home}-{logs}")
        _wake(_slot_log("s-lead", LEAD), "session/spawned", {"child": {"slot": WORKER}})
        _finished_logs(slot, logs, 100)
        open_log = _slot_log("s-open", slot)
        _wake(open_log, "session/spawned", {"child": {"slot": WORKER}})
        _turns(open_log, 20)
        _restart()
        records[logs] = {
            name: _decoded(monkeypatch, LEAD, name) for name in ("workstreams", "workers")
        }
        _restart()
    assert records[3] == records[12]
    assert max(records[3].values()) <= K


def test_a_workers_own_cell_is_folded_without_its_creators_board(
    nobody_subscribes, folded, monkeypatch
):
    log = _slot_log("s-worker", WORKER)
    _turns(log, K // 2 - 1)
    assert folded[WORKER, "worker"] == 0
    _steps(log, 1)
    assert folded[WORKER, "worker"] == 1
    _turns(log, 3)
    assert folded[WORKER, "worker"] == 1
    assert folded[LEAD, "workers"] == 0
    assert _decoded(monkeypatch, LEAD, "workers") == 3, "the board goes on from that cell"


def test_a_worker_let_go_is_read_whole_so_each_of_its_entries_is_folded(
    nobody_subscribes, folded, monkeypatch
):
    monkeypatch.setattr(projection_workers, "_let_go", lambda child: child == WORKER)
    log = _slot_log("s-worker", WORKER)
    _turns(log, 1)
    _turns(log, 1)
    assert folded[WORKER, "worker"] == 2


@pytest.mark.parametrize("slot", [LEAD, WORKER])
@pytest.mark.parametrize("records", [5, K // 2 + 20, K + 20])
def test_a_session_that_closed_leaves_no_board_held(nobody_subscribes, folded, slot, records):
    log = _slot_log("s-done", slot)
    _turns(log, records)
    before = folded[slot, "workstreams"]
    _wake(log, "session/closed", {"reason": "retired"})
    assert folded[slot, "workstreams"] == before
    assert (slot, "workstreams") not in _memo_keys()


def test_an_entry_after_the_closer_asks_for_the_fold_again(nobody_subscribes, folded):
    """An append after a closer is accepted, and the two can wake the folder together."""
    log = _slot_log("s-goes-on", WORKER)
    _turns(log, K // 2)
    assert folded[WORKER, "workstreams"] == 1
    closer = log.append("session/closed", {"reason": "reset"}, src="gateway").seq
    after = log.append("step/started", {"turn": 2, "step": 1}, src="gateway").seq
    eager._fold_batch(
        {
            (log.id, "", entry_type): eager._Wake(log.id, entry_type, seq)
            for entry_type, seq in (("session/closed", closer), ("step/started", after))
        },
        {log.id: closer},
    )
    assert folded[WORKER, "workstreams"] == 2


@pytest.mark.parametrize(
    ("page", "handler", "card"),
    [
        ("goals", member_goals.api_member_goals_get, "spend"),
        ("usage", member_usage.api_member_usage, "usage"),
    ],
)
def test_a_bots_cards_answer_after_a_run_nobody_watched(nobody_subscribes, page, handler, card):
    """Their requests never fold cold: they say ``pending``, and the page asks once."""
    _seed()
    slug = _slug(ORDINARY)
    slot, store = _member_thread_slot(KiroCrewConfig.load(), ORDINARY, slug)
    members.write_dm_binding(slug, member=ORDINARY, slot_key=slot, memory_store=store)
    log = _slot_log("s-bot", slot)
    conductor = {"slot": slot, "actor": "conductor", "by": slot, "item_id": "it-1"}
    _wake(log, "work/recorded", {**conductor, "action": "create", "title": "one"})
    _wake(log, "work/recorded", {**conductor, "action": "bind", "worker_session_key": "chat-7"})
    charge = {"slot": slot, "by": "chat-7", "source": "turn", "closer": "s-worker:9"}
    _wake(log, "work/charged", {**charge, "credits": 2.5})

    def answer() -> dict:
        async def ask(client):
            path = f"/api/members/{slug}/{page}?member={ORDINARY}"
            reply = await client.get(path, headers={"X-Test-Auth": "owner"})
            return (await reply.json())[card]

        routes = [("GET", f"/api/members/{{slug}}/{page}", handler)]
        return run_guide_app(ask, FakeState(), extra_routes=routes)

    assert answer()["status"] == "reported"
    _wake(log, "session/closed", {"reason": "retired"})
    _restart()
    assert answer()["status"] == "reported"
