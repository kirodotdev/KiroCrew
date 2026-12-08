"""A ledger record that overlaps a slot reset, and what the reset carries, read once.

Each test drives one interleaving of a ledger record with the successor's carry through
the real ledger writer, the live emitter and real crew logs on an isolated data home,
with the interleaving forced by a hook at the exact point it needs (no sleeps), and
states in its assertion message what a reader would see if the interleaving were lost.

The ledger's writer job decides where the entry goes, appends it and publishes the unit
order on the slot's writer lane, where the successor's carry is committed too
(``crew_log/late_writes.py``), so the hooks below run the carry before that job or
after it, never inside it.
"""

from __future__ import annotations

import itertools
import json

import pytest
from crew_log_drain import assert_drained, settle

from kiro_crew import crew_log as lg
from kiro_crew import session_ledger
from kiro_crew.crew_log import CrewLog, eager, emit, projection
from kiro_crew.crew_log import session_tree_projection as stp
from kiro_crew.crew_log import store, writer_groups
from kiro_crew.session_ledger import _store_name
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

SLOT = "chat-late"
SLOT_SESSION_KEY = f"dashboard:{SLOT}"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    yield


@pytest.fixture
def carrying(monkeypatch):
    """The live emitter, the carry's fold inline, a session-key probe that maps nothing."""
    monkeypatch.setenv(emit.CREW_LOG_ENV, "1")
    emit.reset_caches()
    stp.reset_for_tests()
    monkeypatch.setattr(emit, "_submit_carry_fold", lambda job: job())
    emit.set_session_key_probe(lambda session_id: None)
    try:
        yield
    finally:
        emit.set_session_key_probe(None)
        settle()
        tree = stp.projection()
        stp.reset_for_tests()
        wait_until(
            lambda: not tree._write_scheduled,
            describe=lambda: "the session tree's debounced checkpoint is still sleeping",
        )


def _entries(unit_id: str) -> list[dict]:
    path = lg.crew_log_root(lg.KIND_SESSION) / _store_name(unit_id) / "log.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _start() -> None:
    """``u1`` opens for SLOT and records the slot's goal and one event."""
    emit.on_session_opened("u1", agent="kirocrew", slot=SLOT)
    assert_drained()
    session_ledger.record_update(SLOT, session_id="u1", goal="ship it", event="planned")
    assert_drained()


def _open_u2() -> None:
    """The slot resets: ``u2`` opens after ``u1`` and carries the slot's ledger."""
    emit.on_session_opened(
        "u2", agent="kirocrew", slot=SLOT, previous_sid="u1", session_key=SLOT_SESSION_KEY
    )
    assert_drained()
    assert any(
        e["type"] == "session/carried" and e["data"].get("fold") == "ledger" for e in _entries("u2")
    ), "the control: u2 carried the ledger"


def _events() -> list[str]:
    assert_drained()
    projection.forget_slot_folds()
    return [event["text"] for event in session_ledger.read_state(SLOT)["events"]]


# --------------------------------------------------------------------------- #
# No clock decides whether an update was carried
# --------------------------------------------------------------------------- #


@pytest.mark.usefixtures("carrying")
def test_an_update_the_carry_already_read_is_not_filed_again_on_a_tied_stamp(monkeypatch):
    """The append lands, then the successor carries it before the caller is answered.

    Every stamp is the same millisecond. A check comparing the update's stamp with the
    carry's (``>=``) would call the update late and file it a second time under ``u2``,
    and the event would read twice.
    """
    monkeypatch.setattr(store, "now_ms", lambda: 1_700_000_000_000)  # flake-ok: fixed clock pin
    _start()
    real_flush = emit.flush
    fired: list[bool] = []

    def _flush_then_carry(*args, **kwargs):
        drained = real_flush(*args, **kwargs)
        if not fired:
            fired.append(True)
            assert _entries("u1")[-1]["data"].get("event") == "A", "the control: A landed"
            _open_u2()
        return drained

    monkeypatch.setattr(emit, "flush", _flush_then_carry)
    session_ledger.record_update(SLOT, session_id="u1", event="A")
    assert fired

    assert _events() == ["planned", "A"], "Outcome: the carried update is filed twice"


@pytest.mark.usefixtures("carrying")
def test_an_update_after_the_carry_is_kept_when_the_clock_steps_back(monkeypatch):
    """The carry lands before the append, and the clock steps back before the append.

    The update's stamp is below the carry's, so a stamp comparison would call it carried
    and leave it in ``u1``, whose state the carry replaces: the event would be lost.
    ``u1`` stays mapped, so it is not closed and only the lane's own answer moves it.
    """
    stamp = [1_700_000_000_000]
    monkeypatch.setattr(store, "now_ms", lambda: stamp[0])  # flake-ok: fixed clock pin
    # The map still names u1 (its key has not moved yet), so the carry does not close it
    # and the entry after A's ``seq_before`` is A's own.
    emit.set_session_key_probe(lambda session_id: SLOT_SESSION_KEY if session_id == "u1" else None)
    _start()
    real_alias = session_ledger.note_ledger_alias
    fired: list[bool] = []

    def _alias_then_carry_then_step_back(slot_key: str, alias: str) -> None:
        real_alias(slot_key, alias)
        if not fired:
            fired.append(True)
            _open_u2()
            stamp[0] -= 60_000

    monkeypatch.setattr(session_ledger, "note_ledger_alias", _alias_then_carry_then_step_back)
    _record, durable = session_ledger.record_update(SLOT, session_id="u1", event="A")
    assert fired

    assert durable, "the control: the caller was told the update was taken"
    assert _events() == ["planned", "A"], "Outcome: a post-carry update is lost"


# --------------------------------------------------------------------------- #
# No sampled seq stands in for this request's own entry
# --------------------------------------------------------------------------- #


@pytest.mark.usefixtures("carrying")
def test_a_concurrent_records_entry_does_not_answer_for_this_ones(monkeypatch):
    """A is on its way, B appends and ``u2`` carries B, then A's append is made.

    A check reading the entry one past the seq A sampled before its append would read
    B's (stamped before the carry) and leave A in ``u1`` though it lands after the
    carry: A would be lost while A's caller is told it was taken.
    """
    ticks = itertools.count(1_700_000_000_000, 10)
    monkeypatch.setattr(store, "now_ms", lambda: next(ticks))  # flake-ok: strictly rising clock
    _start()
    real_alias = session_ledger.note_ledger_alias
    fired: list[bool] = []

    def _other_record_then_carry(slot_key: str, alias: str) -> None:
        real_alias(slot_key, alias)
        if not fired:
            fired.append(True)
            session_ledger.record_update(SLOT, session_id="u1", event="B")
            assert_drained()
            _open_u2()

    monkeypatch.setattr(session_ledger, "note_ledger_alias", _other_record_then_carry)
    _record, durable = session_ledger.record_update(SLOT, session_id="u1", event="A")
    assert fired

    assert durable, "the control: A's caller was told the update was taken"
    assert sorted(_events()) == ["A", "B", "planned"], "Outcome: A's post-carry update is lost"


# --------------------------------------------------------------------------- #
# The unit order is published on the slot's lane
# --------------------------------------------------------------------------- #


@pytest.mark.usefixtures("carrying")
def test_the_order_is_published_where_the_carry_cannot_land_before_it(monkeypatch):
    """A lands in ``u1`` and ``u1`` is published while the writer holds the slot's lane.

    The successor's carry is committed on that lane too, so it cannot land between the
    check and the publication. Published after the carry instead, ``u1`` would follow its
    carrier in the order file, and an unpinned read would fold ``u1``'s history over the
    carry that already holds it.
    """
    _start()
    slot_lane = writer_groups.hold_key("u1")
    assert slot_lane == f"slot:{SLOT}", "the control: u1 is written on its slot's lane"
    real_order = session_ledger._note_unit_order
    seen: list[bool] = []

    def _publish(slot_key: str, session_id: str, **kwargs) -> None:
        if session_id == "u1" and not seen:
            # Whether a job in the successor's bucket, where its carry is committed,
            # could be claimed right now.
            holds = writer_groups.PROCESS_HOLDS
            seen.append(holds.taken("u2", slot_lane, writer_groups.hold_key))
        real_order(slot_key, session_id, **kwargs)

    monkeypatch.setattr(session_ledger, "_note_unit_order", _publish)
    session_ledger.record_update(SLOT, session_id="u1", event="A")
    _open_u2()

    assert seen == [True], "Outcome: u1 is published off the slot's lane, where u2 can carry first"
    assert session_ledger._recorded_unit_order(SLOT)[-1] == "u2", "u2 is the unit recorded last"
    assert _events() == ["planned", "A"], "Outcome: u1 replays over its carry"


@pytest.mark.usefixtures("carrying")
def test_a_carry_an_earlier_process_wrote_is_found_from_the_close_it_wrote():
    """``u2`` carried and closed ``u1`` in a process that has since gone.

    Nothing in this process saw that carry, so only ``u1``'s ``superseded`` close says the
    slot moved past it. Filed under ``u1``, the update would sit in a unit whose state
    the carry replaces, and retention may collect it: the event would be lost.
    """
    _start()
    _open_u2()
    assert store.closed_for_good(store.unit_dir_for(lg.KIND_SESSION, "u1")), "the control"
    # A new gateway process: caches gone, the files are all that is left.
    emit.reset_caches()

    _record, durable = session_ledger.record_update(SLOT, session_id="u1", event="A")

    assert durable, "the control: the caller was told the update was taken"
    assert _entries("u2")[-1]["data"].get("event") == "A", "filed under the slot's newest unit"
    assert _events() == ["planned", "A"], "Outcome: an update after the carry is lost"


# --------------------------------------------------------------------------- #
# A raw caller key's unit is decided where the slot joining it carries
# --------------------------------------------------------------------------- #


@pytest.mark.usefixtures("carrying")
@pytest.mark.parametrize(
    ("raw", "slot"),
    [("slack:1785370133.085469", "slack_1785370133.085469"), ("cron:42", "cron-42")],
    ids=["channel", "cron-tab"],
)
@pytest.mark.parametrize("gap", [False, True], ids=["carried-first", "carried-before-the-job"])
def test_a_late_record_under_a_raw_keys_unit_lands_in_the_joining_slots_carrier(
    monkeypatch, raw, slot, gap
):
    """``ra`` is headed with a raw caller key an older build wrote; the slot named from it
    opens ``s1``, whose first carry folds ``ra``'s ledger.

    The record resolved ``ra`` before that carry landed, and with *gap* the carry lands
    after the record's first guess and before its writer job. Decided on the raw key's own
    lane and succession, it is appended in ``ra``, which a read of the conversation folds
    before ``s1``'s carry replaces it: an update the caller was told was taken is gone.
    Unit ids are per case, so the store's header memo never answers for another case.
    """
    ra, s1 = f"{slot}-ra", f"{slot}-s1"
    emit.on_session_opened(ra, agent="kirocrew", slot=raw)
    assert_drained()
    session_ledger.record_update(raw, session_id=ra, goal="ship it", event="planned")
    assert_drained()

    def _reset() -> None:
        # The opening states the tab's own key, so only ``ra``'s header joins the raw key.
        emit.on_session_opened(s1, agent="kirocrew", slot=slot, session_key=f"dashboard:{slot}")
        assert_drained()
        assert any(
            e["type"] == "session/carried" and e["data"].get("fold") == "ledger"
            for e in _entries(s1)
        ), "the control: the slot's first unit carried the raw key's ledger"

    receipts: list = []
    real_recorded = emit.on_ledger_recorded

    def _recorded(*args, **kwargs):
        receipts.append(real_recorded(*args, **kwargs))
        return receipts[-1]

    monkeypatch.setattr(emit, "on_ledger_recorded", _recorded)
    if gap:
        real_alias = session_ledger.note_ledger_alias
        fired: list[bool] = []

        def _alias_then_carry(slot_key: str, alias: str) -> None:
            real_alias(slot_key, alias)
            if not fired:
                fired.append(True)
                _reset()

        monkeypatch.setattr(session_ledger, "note_ledger_alias", _alias_then_carry)
    else:
        _reset()
    record, durable = session_ledger.record_update(raw, session_id=ra, event="late")
    assert_drained()
    projection.forget_slot_folds()
    events = [event["text"] for event in session_ledger.read_state(raw)["events"]]

    assert durable, "the control: the caller was told the update was taken"
    assert [receipt.unit for receipt in receipts] == [s1], "Outcome: the receipt names ra"
    assert events == ["planned", "late"], "Outcome: s1's carry replaces the update in ra"
    answered = [event["text"] for event in record["events"]]
    assert answered == ["planned", "late"], "Outcome: the answer is ra's fold without the update"


@pytest.mark.usefixtures("carrying")
@pytest.mark.parametrize(
    ("raw", "slot"),
    [("slack:1785370133.085470", "slack_1785370133.085470"), ("cron:43", "cron-43")],
    ids=["channel", "cron-tab"],
)
def test_a_queued_late_record_under_a_raw_keys_unit_waits_on_the_joining_slots_lane(raw, slot):
    """``ra``'s key went (its session closed), so the ledger writer notes it from its header.

    The writer keeps the key a queued job was admitted under while the unit owes work, and
    the job is queued here (no inline write). Noted under the raw key, the job is claimed
    off the joining slot's lane, and so is the copy it queues onto that lane: it is retried
    and dropped, landing nowhere.
    """
    from kiro_crew.crew_log import emit_runtime

    ra, s1 = f"{slot}-ra", f"{slot}-s1"
    emit.on_session_opened(ra, agent="kirocrew", slot=raw)
    assert_drained()
    session_ledger.record_update(raw, session_id=ra, goal="ship it", event="planned")
    assert_drained()
    emit.on_session_opened(s1, agent="kirocrew", slot=slot, session_key=f"dashboard:{slot}")
    assert_drained()
    assert any(
        e["type"] == "session/carried" and e["data"].get("fold") == "ledger" for e in _entries(s1)
    ), "the control: the slot's first unit carried the raw key's ledger"
    writer_groups.forget(ra)
    with pytest.MonkeyPatch.context() as queued:
        queued.setattr(emit_runtime._writer(), "_claim_inline", lambda unit: None)
        receipt = emit.on_ledger_recorded(
            ra, {"slot": raw, "event": "late", "event_kind": "note"}, slot=raw
        )
    assert_drained()
    projection.forget_slot_folds()
    events = [event["text"] for event in session_ledger.read_state(raw)["events"]]

    assert (receipt.landed, receipt.unit) == (True, s1), "Outcome: the update is dropped"
    assert events == ["planned", "late"], "Outcome: the update is in no read"


# --------------------------------------------------------------------------- #
# A resumed unit's join outlives the tail window
# --------------------------------------------------------------------------- #

CHAT = "chat-x"
CHAT_KEY = "dashboard:chat-x"


def _open(unit_id: str, slot: str, *, previous: str = "", key: str = CHAT_KEY, **kwargs) -> None:
    emit.on_session_opened(
        unit_id, agent="kirocrew", slot=slot, previous_sid=previous, session_key=key, **kwargs
    )
    assert_drained()


@pytest.mark.usefixtures("carrying")
def test_a_resumed_units_join_holds_past_the_tail_window():
    """``test_an_older_unit_resumed_under_the_chats_key_joins_it_from_its_newest_opening``
    with more than ``_TAIL_WINDOW`` bytes appended after the resume.

    The resume's opening is the only record of the join, and it falls out of the newest
    segment's tail window. Read from that window alone, the sweep would collect ``a1``
    and the tab would lose the chat's goal.
    """
    import time

    from kiro_crew.crew_log.store_segment_reads import _TAIL_WINDOW

    a1, a2 = "window-a1", "window-a2"
    _open(a1, CHAT)
    session_ledger.record_update(CHAT, session_id=a1, goal="g-chat", event="e1")
    assert_drained()
    _open(a2, CHAT, previous=a1)
    session_ledger.record_update(CHAT, session_id=a2, next_step="n2", event="e2")
    assert_drained()
    assert store.closed_for_good(store.unit_dir_for(lg.KIND_SESSION, a1))
    tab, w1 = "workflow-window", "window-w1"
    _open(w1, tab, key="")
    emit.reset_caches()
    _open(w1, tab, resumed=True)
    log_file = store.unit_dir_for(lg.KIND_SESSION, w1) / "log.jsonl"
    resumed_at = log_file.stat().st_size
    for n in range(500):
        if log_file.stat().st_size - resumed_at > 2 * _TAIL_WINDOW:
            break
        session_ledger.record_update(CHAT, session_id=w1, event=f"f{n}", next_step="x" * 1500)
        assert_drained()
    assert log_file.stat().st_size - resumed_at > 2 * _TAIL_WINDOW, "the control: past the window"
    assert store.unit_opened_session_key(lg.KIND_SESSION, w1) == "", "the control: legacy"
    assert eager.drain(timeout=FALLBACK_TIMEOUT_SECS), "the eager folder never settled"

    store.sweep_expired(0, now=time.time() + 60)  # flake-ok: a moment after every close; ages only

    assert CrewLog.exists(lg.KIND_SESSION, a1), "Outcome: the chat's predecessor is collected"
    projection.forget_slot_folds()
    assert session_ledger.read_state(CHAT, w1)["goal"] == "g-chat"


# --------------------------------------------------------------------------- #
# A carried session/spawned is not a child of the unit it was carried into
# --------------------------------------------------------------------------- #


@pytest.mark.usefixtures("carrying")
def test_a_reset_adds_no_child_to_the_new_units_session_tree_count(monkeypatch):
    """``c1`` created two children; the slot resets to ``c2``, which creates none.

    A creator's slot stands its carry down and writes no ``session/spawned`` into ``c2``,
    so the ``otel_session_tree`` fold counts none as ``c2``'s children and the export adds
    no child again under ``c2``, which ``c1`` already exported.
    """
    from kiro_crew.crew_log.projection_otel_session_tree import (
        OTEL_SESSION_TREE_FOLD_NAME,
        _otel_session_tree_render,
    )
    from kiro_crew.metrics import crew_log_export as export

    c1, c2 = "tree-c1", "tree-c2"
    emit.on_session_opened(c1, agent="kirocrew", slot="creator", session_key="dashboard:creator")
    assert_drained()
    emit.on_session_spawned(c1, creator_slot="creator", child_slot="kid-1")
    emit.on_session_spawned(c1, creator_slot="creator", child_slot="kid-2")
    session_ledger.record_update("creator", session_id=c1, goal="g", event="e1")
    assert_drained()
    emit.on_session_opened(
        c2, agent="kirocrew", slot="creator", previous_sid=c1, session_key="dashboard:creator"
    )
    assert_drained()
    carried = [e for e in _entries(c2) if e["type"] == "session/spawned"]
    assert carried == [], "the carry wrote c1's spawns into c2"
    assert not store.closed_for_good(store.unit_dir_for(lg.KIND_SESSION, c1))

    folded = projection.fold_session(c2, (OTEL_SESSION_TREE_FOLD_NAME,))
    render = _otel_session_tree_render(folded.checkpoints[OTEL_SESSION_TREE_FOLD_NAME].state)
    # Installed before every opening, so the export takes c2 as new to this process.
    monkeypatch.setattr(export, "_install_ms", 1)  # flake-ok: an instant, not a wait
    monkeypatch.setattr(export, "_evicted_max_opened_ts", 1)
    child_adds = [
        metric
        for metric in export._otel_session_tree_diff(None, render)
        if metric.name == export.SESSION_TREE_CHILD_METRIC
    ]

    assert render["children"] == 0, "Outcome: c2 counts c1's carried children as its own"
    assert child_adds == [], "Outcome: the export adds c1's children again under c2"


# --------------------------------------------------------------------------- #
# A carry that lands while a permanent delete of the conversation runs
# --------------------------------------------------------------------------- #


@pytest.mark.usefixtures("carrying")
def test_a_carry_landing_while_the_delete_runs_does_not_outlive_it(monkeypatch):
    """``u2``'s carry lands after the delete decided ``u2`` is not its own, before it commits.

    ``u1`` recorded, then a reset opened ``u2``, whose carry is still held back and which
    has not landed a turn, so the claim knows no ACP id of its own and ``u2`` is the slot's
    live unit holding no carry when the exclusion reads it: ``u2`` is protected and only
    ``u1`` is excluded. The carry then lands in ``u2`` -- after both live-unit reads and the
    generation proof, before the exclusion commits -- and the delete finishes: ``u2``'s
    session is destroyed, which closes ``u2``, and the teardown runs as the route runs it.
    ``u2`` now holds ``u1``'s state, so it must not survive the delete of its conversation.

    Synchronous, with only the teardown run on a loop: a crew log's lock is never waited
    for on the event-loop thread, so every other step here runs with no loop at all.
    """
    import asyncio
    from dataclasses import replace

    from remove_slot_for_history_key_helpers import (
        _make_slot,
        _make_state,
        _remove_slot_for_history_key,
    )

    from kiro_crew.crew_log.entry_types import GOAL_FOLD_NAME
    from kiro_crew.dashboard.chat_utils import slot_history_key
    from kiro_crew.dashboard.handlers import sessions as sessions_module

    _start()
    emit.on_goal_recorded("u1", {"goals": [{"text": "ship v1"}], "milestones": []})
    assert_drained()
    held: list = []
    monkeypatch.setattr(emit, "_submit_carry_fold", held.append)
    emit.on_session_opened(
        "u2", agent="kirocrew", slot=SLOT, previous_sid="u1", session_key=SLOT_SESSION_KEY
    )
    assert_drained()
    assert len(held) == 1, "the control: u2's carry is held back"

    def goal_read() -> "str | None":
        projection.forget_slot_folds()
        return projection.read_slot_projection(SLOT, GOAL_FOLD_NAME).value.get("goal")

    slot = _make_slot(SLOT)
    state = _make_state({SLOT: slot})
    serving = {SLOT_SESSION_KEY: "u2"}

    def get_provider(session_key: str):
        sid = serving.get(session_key)
        return None if sid is None else type("Provider", (), {"session_id": sid})()

    async def destroy(session_key: str) -> None:
        # What the real destroy does: the session goes, and its unit's close is written.
        sid = serving.pop(session_key)
        emit.on_session_closed(sid, "destroyed")
        # The teardown then waits at most 2 s each for that close to land and for the folds
        # it and the carry woke to let go of the unit's lease; past either it keeps the
        # unit for retention. That bound is a rate on a loaded runner, so both are waited
        # out here, on their own signals, before the teardown asks.
        assert_drained()
        assert eager.drain(timeout=FALLBACK_TIMEOUT_SECS), "the eager folder never settled"

    state.sessions.get_provider = get_provider
    state.sessions.destroy.side_effect = destroy
    key = slot_history_key(slot)
    claim = sessions_module._capture_history_delete_claim(state, key)
    assert (claim.session_key, claim.acp_session_id) == (SLOT_SESSION_KEY, None)

    exclude_units = session_ledger.exclude_units

    def carry_lands_then_commit(slot_key, units, **kwargs):
        # The exclusion's commit, reached after both live-unit reads and the last
        # generation proof: the held carry runs here, ahead of it, as a carry job that
        # passed its deleted-units check before the commit appends after it.
        while held:
            held.pop()()
            assert_drained()
        return exclude_units(slot_key, units, **kwargs)

    monkeypatch.setattr(session_ledger, "exclude_units", carry_lands_then_commit)
    recorded = sessions_module._exclude_slot_units(state, session_ledger, claim)
    assert recorded.added == ("u1",), "the control: the live unit was protected"
    assert any(e["type"] == "session/carried" for e in _entries("u2")), "the control: u2 carries"
    claim = replace(claim, ledger_excluded_units=frozenset(recorded.added))
    asyncio.run(_remove_slot_for_history_key(state, key, delete_claim=claim))
    assert_drained()

    assert (
        session_ledger.read_state(SLOT).get("goal") != "ship it"
    ), "Outcome: the next conversation on the slot key reads the deleted one's goal"
    assert goal_read() != "ship v1", "Outcome: the dashboard reads the deleted goal"
    listed = store.session_units_by_slot().get(SLOT, ())
    excluded = session_ledger._excluded_units(SLOT)
    carriers = [
        unit
        for unit in listed
        if unit not in excluded
        if CrewLog.exists(lg.KIND_SESSION, unit)
        and any(e["type"] == "session/carried" for e in _entries(unit))
    ]
    assert carriers == [], "Outcome: a unit holding the deleted conversation's carry is left"
