"""Tests for the session ledger's upgrade carry-forward and the slot control files.

A pre-projection ``state.json`` is carried into the crew log at most once under a claim
marker. A permanent delete excludes units and tombstones that document; a refused or
rolled-back delete takes back only what it wrote. The constants, the autouse home
fixture, ``_unit`` and ``_entries`` live in ``session_ledger_projection_helpers.py``.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest
from session_ledger_projection_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    LATER_SESSION,
    SESSION,
    SLOT,
    _entries,
    _isolated_home,
    _unit,
)

from kiro_crew import crew_log as lg
from kiro_crew import session_ledger as sl
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.crew_log import projection as crew_log
from kiro_crew.crew_log import store

# --------------------------------------------------------------------------- #
# the upgrade carry-forward
# --------------------------------------------------------------------------- #


def _legacy_document(slot: str, **fields) -> None:
    """Write a pre-projection ``state.json`` for *slot*, as the old writer did."""
    directory = sl.ledger_dir(slot)
    directory.mkdir(parents=True, exist_ok=True)
    state = sl._empty_state()
    state.update(fields)
    (directory / sl._STATE_FILE).write_text(json.dumps(state), encoding="utf-8")
    (directory / sl._KEY_FILE).write_text(slot + "\n", encoding="utf-8")


def test_state_written_before_the_fold_is_carried_into_the_log():
    """A workstream in flight across the upgrade keeps the state a resume needs."""
    _legacy_document(
        SLOT,
        goal="finish the migration",
        phase="implementing",
        next="carry the document forward",
        artifacts={"pr": "12027"},
    )
    _unit()
    sl.record(SLOT, session_id=SESSION, next_step="then record normally")

    state = sl.read_state(SLOT)
    assert state["goal"] == "finish the migration"
    assert state["phase"] == "implementing"
    # The carried entry lands BEFORE the update, so the update still wins.
    assert state["next"] == "then record normally"
    assert state["artifacts"] == {"pr": "12027"}


def test_the_carried_entry_brings_its_phase_with_a_reason():
    """The invariant the record rests on holds for the carry too."""
    _legacy_document(SLOT, phase="awaiting-ci", goal="g")
    _unit()
    sl.record(SLOT, session_id=SESSION, next_step="n")

    carried = [e for e in _entries() if e.type == sl.LEDGER_ENTRY_TYPE][0]
    assert carried.data["phase"] == "awaiting-ci"
    assert "carried forward" in carried.data["event"]
    assert carried.data["event_kind"] == "note"


def test_the_carry_names_what_it_could_not_bring():
    """An entry holds one rejected approach, so the rest are counted, not dropped silently."""
    _legacy_document(
        SLOT,
        goal="g",
        tried=[
            {"approach": "first", "rejected_because": "slow", "at": ""},
            {"approach": "second", "rejected_because": "wrong", "at": ""},
        ],
        events=[{"ts": "", "kind": "note", "text": "old"}],
    )
    _unit()
    sl.record(SLOT, session_id=SESSION, next_step="n")

    state = sl.read_state(SLOT)
    assert [row["approach"] for row in state["tried"]] == ["second"]
    note = state["events"][0]["text"]
    assert "1 earlier rejected approach(es)" in note
    assert "1 event(s)" in note


def test_a_carry_over_the_entry_ceiling_drops_artifacts_instead_of_wedging_the_slot():
    """Every field is within its own clamp, yet together they overflow one crew log entry.

    The carry drops the oldest artifacts until the entry fits and names them in its note,
    so the slot can record again instead of refusing every update with a retry hint.
    """
    text = "\u6587" * sl._MAX_TEXT  # 6 bytes each once the store escapes it
    _legacy_document(
        SLOT,
        goal=text,
        phase="implementing",
        next=text,
        tried=[{"approach": text, "rejected_because": text, "at": ""}],
        artifacts={"spec": text, "design": text, "pr": "12027"},
    )
    _unit()
    outcomes = []
    for step in ("first", "second"):
        try:
            sl.record(SLOT, session_id=SESSION, next_step=step)
            outcomes.append("recorded")
        except sl.LedgerUnavailable as exc:
            outcomes.append(f"refused: {exc}")
    assert outcomes == ["recorded", "recorded"]

    state = sl.read_state(SLOT)
    assert state["goal"] == text
    assert state["phase"] == "implementing"
    assert state["next"] == "second"
    assert state["artifacts"]["pr"] == "12027"
    assert "spec" not in state["artifacts"]
    note = state["events"][0]["text"]
    dropped = 3 - len(state["artifacts"])
    assert f"{dropped} artifact(s)" in note


def test_the_carry_keeps_at_most_the_artifact_cap():
    """The carry applies the same artifact cap as an ordinary update."""
    artifacts = {f"a{i:02d}": "v" for i in range(sl._MAX_ARTIFACTS + 3)}
    payload = sl._legacy_carry_payload(SLOT, {"goal": "g", "artifacts": artifacts})

    assert list(payload["artifacts"]) == list(artifacts)[3:]
    assert "3 artifact(s)" in payload["event"]


def test_the_carry_happens_once_and_never_again_for_that_slot():
    """It is consumed, not consulted: a second update adds no second carry."""
    _legacy_document(SLOT, goal="carried")
    _unit()
    sl.record(SLOT, session_id=SESSION, next_step="one")
    sl.record(SLOT, session_id=SESSION, next_step="two")

    carries = [
        e
        for e in _entries()
        if e.type == sl.LEDGER_ENTRY_TYPE and "carried forward" in e.data.get("event", "")
    ]
    assert len(carries) == 1


def test_a_slot_with_entries_already_carries_nothing():
    """The carry is the upgrade path only, never a merge into a live record."""
    _unit()
    sl.record(SLOT, session_id=SESSION, goal="live")
    _legacy_document(SLOT, goal="stale residue")
    sl.record(SLOT, session_id=SESSION, next_step="n")
    assert sl.read_state(SLOT)["goal"] == "live"


def test_a_carried_document_is_not_resurrected_after_a_permanent_delete():
    """A permanent delete removes the crew log and PRESERVES the legacy store.

    So a fresh session on the same slot key finds an empty record. Without the carry
    being a consumption, it would import the deleted conversation's goal and phase
    back into a new log.
    """
    _legacy_document(SLOT, goal="deleted conversation", phase="implementing")
    _unit(SESSION)
    sl.record(SLOT, session_id=SESSION, next_step="first life")
    assert sl.read_state(SLOT)["goal"] == "deleted conversation"

    # The permanent delete: the session's crew log unit goes, the legacy store stays.
    # The emitter caches this unit's open handle, which HOLDS its `.lease`, so the test
    # drops it first -- the removal takes that lease `sole`. Through the real funnel,
    # which holds the eager folder between batches so no fold has the log open: Windows
    # refuses to unlink a file any handle holds.
    crew_log_emit.reset_caches()
    assert (
        store.remove_unit(lg.KIND_SESSION, SESSION, guard=lambda _dir: True) == store.REMOVE_REMOVED
    )
    crew_log_emit.reset_caches()
    crew_log.forget_slot_folds()
    assert sl.ledger_dir(SLOT).exists(), "the legacy store is preserved by the funnel"

    # A successor on the same recycled slot key starts clean.
    _unit(LATER_SESSION)
    state = sl.record(SLOT, session_id=LATER_SESSION, next_step="second life")
    assert state["goal"] == ""
    assert state["phase"] == ""
    assert sl.read_state(SLOT)["goal"] == ""


def test_a_delete_with_no_units_still_tombstones_the_legacy_document():
    """The slot's legacy document outlives a delete that had no crew log to remove.

    With no unit to exclude, the pre-projection document is still on disk until the
    age-based sweep. Returning early would leave it claimable by the next session on the
    recycled slot key.
    """
    _legacy_document(SLOT, goal="deleted conversation", phase="implementing")

    # The permanent delete of a slot with NO units: nothing to exclude, everything to
    # tombstone.
    recorded = sl.exclude_units(SLOT, ())
    assert recorded.added == ()
    assert recorded.carry_tombstoned is True

    _unit(LATER_SESSION)
    state = sl.record(SLOT, session_id=LATER_SESSION, next_step="second life")
    assert state["goal"] == ""
    assert state["phase"] == ""


def test_a_delete_that_did_not_happen_gives_the_tombstone_back():
    """The session still exists, so its earlier state is still owed to it.

    A committed marker is permanent, so a tombstone left by a rolled-back delete would
    silence the live session's pre-projection goal for good. Here the delete had a unit:
    the tombstone goes with the last id out of the exclusion file.
    """
    _legacy_document(SLOT, goal="still mine", phase="implementing")
    recorded = sl.exclude_units(SLOT, ("u-old",))
    assert recorded.added == ("u-old",)
    assert recorded.carry_tombstoned is True

    sl.unexclude_units(SLOT, recorded.added, restore_carry=recorded.carry_tombstoned)
    assert sl._excluded_units(SLOT) == frozenset()

    _unit(SESSION)
    state = sl.record(SLOT, session_id=SESSION, next_step="carry on")
    assert state["goal"] == "still mine"
    assert state["phase"] == "implementing"


def test_a_rolled_back_empty_unit_delete_gives_the_tombstone_back_too():
    """The same rule where the delete recorded no ids, so there is no file to empty.

    Its own branch, because an exclusion that added nothing never wrote the file: the
    rollback has to reach the tombstone without one to read.
    """
    _legacy_document(SLOT, goal="still mine", phase="implementing")
    recorded = sl.exclude_units(SLOT, ())
    assert recorded.added == ()
    assert recorded.carry_tombstoned is True

    sl.unexclude_units(SLOT, recorded.added, restore_carry=recorded.carry_tombstoned)

    _unit(SESSION)
    assert sl.record(SLOT, session_id=SESSION, next_step="carry on")["goal"] == "still mine"


def test_another_deletes_exclusion_keeps_the_tombstone_standing():
    """An id still recorded is evidence that some delete of this slot DID proceed.

    The legacy document is the slot's rather than any one conversation's, so it stays
    tombstoned while any delete's exclusion stands, even though this rollback wrote the
    tombstone itself.
    """
    _legacy_document(SLOT, goal="a deleted conversation's")
    first = sl.exclude_units(SLOT, ("u-first",))
    assert first.carry_tombstoned is True
    second = sl.exclude_units(SLOT, ("u-second",))
    assert second.carry_tombstoned is False, "already tombstoned, so not the second's"

    # The FIRST delete rolls back; the second's exclusion is still recorded.
    sl.unexclude_units(SLOT, first.added, restore_carry=first.carry_tombstoned)

    marker = sl.control_dir(SLOT) / sl._CARRIED_FILE
    assert marker.read_text(encoding="utf-8").strip() == sl._CARRY_COMMITTED
    _unit(LATER_SESSION)
    assert sl.record(SLOT, session_id=LATER_SESSION, next_step="n")["goal"] == ""


def test_the_carry_marks_the_document_consumed():
    _legacy_document(SLOT, goal="carried once")
    _unit()
    sl.record(SLOT, session_id=SESSION, next_step="n")
    marker = sl.control_dir(SLOT) / sl._CARRIED_FILE
    assert marker.read_text(encoding="utf-8").strip() == sl._CARRY_COMMITTED


def test_the_control_files_live_outside_the_sweepable_store():
    """A store is collectable residue; the files governing its fold are not.

    ``purge_matching`` removes a whole store by breadcrumb and the sweep proposes a
    finished one for purge by age, so an exclusion list inside a store is removable by
    documented maintenance -- and losing it is what lets a recycled slot key fold a
    deleted conversation's units.
    """
    _legacy_document(SLOT, goal="g")
    _unit()
    sl.record(SLOT, session_id=SESSION, next_step="n")
    sl.exclude_units(SLOT, ("some-other-unit",))

    store = sl.ledger_dir(SLOT)
    control = sl.control_dir(SLOT)
    for name in (sl._CARRIED_FILE, sl._DELETED_UNITS_FILE, sl._UNIT_ORDER_FILE):
        assert (control / name).exists(), name
        assert not (store / name).exists(), name
    assert store.parent == control.parent.parent


def test_a_store_purge_leaves_the_slot_exclusions_standing():
    """The purge that makes a conversation unreadable must not erase what excludes it."""
    _legacy_document(SLOT, goal="g")
    (sl.ledger_dir(SLOT) / sl._LOCK_FILE).touch()  # purge enters a store by its own lock
    _unit()
    sl.record(SLOT, session_id=SESSION, next_step="n")
    sl.exclude_units(SLOT, ("deleted-unit",))

    assert sl.purge_matching({SLOT}, guard=lambda _dir: True) == 1
    assert not sl.ledger_dir(SLOT).exists()
    assert sl._excluded_units(SLOT) == frozenset({"deleted-unit"})


def test_an_abandoned_claim_is_taken_over_so_a_crashed_carry_retries():
    """A claim published before the carry lands would make a crash permanent.

    The holder's window is bounded by its own append wait, so a ``pending`` marker
    older than that is abandoned rather than in flight.
    """
    _legacy_document(SLOT, goal="carried after a crash")
    assert sl._claim_carry(SLOT) == sl._CLAIM_TAKEN  # claims, then dies before appending
    marker = sl.control_dir(SLOT) / sl._CARRIED_FILE
    assert marker.read_text(encoding="utf-8").strip() == sl._CARRY_PENDING

    # flake-ok: backdates the pending marker a full second past the stale window on the wall clock the claim check reads
    old = time.time() - sl._CARRY_STALE_SECS - 1
    os.utime(marker, (old, old))  # the holder is gone, not in flight
    _unit()
    sl.record(SLOT, session_id=SESSION, next_step="n")
    assert sl.read_state(SLOT)["goal"] == "carried after a crash"
    assert marker.read_text(encoding="utf-8").strip() == sl._CARRY_COMMITTED


def test_a_committed_claim_is_never_taken_over():
    """Take-over is for a carry that did not land; a landed one stays consumed.

    Otherwise a permanent delete's preserved document comes back on a recycled key.
    """
    _legacy_document(SLOT, goal="deleted conversation")
    _unit()
    sl.record(SLOT, session_id=SESSION, next_step="n")
    marker = sl.control_dir(SLOT) / sl._CARRIED_FILE
    # flake-ok: backdates a committed marker far past the stale window; a committed marker is answered before its age is read
    old = time.time() - sl._CARRY_STALE_SECS * 100
    os.utime(marker, (old, old))
    assert sl._claim_carry(SLOT) == sl._CLAIM_DONE


def test_a_carry_whose_append_may_still_be_queued_keeps_its_claim():
    """Releasing here lets the retry carry a SECOND time, and both entries are kept.

    A flush that ran out of budget leaves work in the queue, so the append may still
    land. The retry reads the same empty fold, so a released claim lets it carry again
    -- and the fold applies both carried entries, with nothing that dedups them. The
    claim therefore stays ``pending`` and the retry is refused instead.
    """
    _legacy_document(SLOT, goal="owed")
    _unit()
    from kiro_crew.crew_log import emit as crew_log_emit

    real_flush = crew_log_emit.flush
    real_seq = sl._unit_last_seq
    # The exact hazard: the flush budget expires AND this unit's seq has not moved, so
    # the append is neither proved landed nor proved lost.
    crew_log_emit.flush = lambda timeout=0.0: False  # type: ignore[assignment]
    sl._unit_last_seq = lambda session_id: 0  # type: ignore[assignment]
    try:
        with pytest.raises(sl.LedgerUnavailable):
            sl.record(SLOT, session_id=SESSION, next_step="n")
        marker = sl.control_dir(SLOT) / sl._CARRIED_FILE
        assert marker.exists()
        assert marker.read_text(encoding="utf-8").strip() == sl._CARRY_PENDING
        # That claim is what answers the retry, so it cannot carry a second time.
        assert sl._claim_carry(SLOT) == sl._CLAIM_BUSY
    finally:
        crew_log_emit.flush = real_flush  # type: ignore[assignment]
        sl._unit_last_seq = real_seq  # type: ignore[assignment]

    # And the state is not lost by holding the claim: the queued append is the one that
    # lands, so the record reads it and exactly one carried entry exists.
    crew_log.forget_slot_folds()
    assert sl.read_state(SLOT)["goal"] == "owed"
    carried = [
        e
        for e in _entries()
        if e.type == sl.LEDGER_ENTRY_TYPE and "carried forward" in e.data.get("event", "")
    ]
    assert len(carried) == 1


def test_a_carry_the_queue_drained_without_releases_its_claim():
    """A drained queue that left this unit's seq unmoved proves the append is gone.

    Nothing is in flight, so holding the claim would refuse updates for the whole
    staleness window and gain nothing; releasing lets the retry carry at once.
    """
    _legacy_document(SLOT, goal="owed")
    _unit()
    from kiro_crew.crew_log import emit as crew_log_emit
    from kiro_crew.crew_log import late_writes

    def _dropped(session_id, *_a, **_kw):
        receipt = late_writes.Receipt(session_id)
        receipt.settle(session_id, 0, landed=False)  # what the job settles on a drop
        return receipt

    real = crew_log_emit.on_ledger_recorded
    crew_log_emit.on_ledger_recorded = _dropped  # type: ignore[assignment]
    try:
        with pytest.raises(sl.LedgerUnavailable):
            sl.record(SLOT, session_id=SESSION, next_step="n")
    finally:
        crew_log_emit.on_ledger_recorded = real  # type: ignore[assignment]
    assert not (sl.control_dir(SLOT) / sl._CARRIED_FILE).exists()

    crew_log.forget_slot_folds()
    sl.record(SLOT, session_id=SESSION, next_step="n")
    assert sl.read_state(SLOT)["goal"] == "owed"


def test_two_concurrent_first_records_carry_the_document_once():
    """The claim is an exclusive create, so only one of them wins.

    Checking a marker and then carrying is a race two first records pass together --
    a resumed loop and its own dashboard tab produce exactly that -- and both would
    append the legacy goal.
    """
    _legacy_document(SLOT, goal="carried once")
    assert sl._claim_carry(SLOT) == sl._CLAIM_TAKEN
    assert sl._claim_carry(SLOT) == sl._CLAIM_BUSY


def test_a_slot_with_no_legacy_directory_claims_nothing():
    """The claim must not create a directory for a document that does not exist."""
    assert sl._claim_carry("chat-fresh") == sl._CLAIM_DONE
    assert not sl.ledger_dir("chat-fresh").exists()


def test_the_recorded_order_beats_a_backward_header_clock():
    """Append order is causal; a header's wall clock is not.

    An NTP correction or a manual set moves the clock backward, and a unit created
    after that sorts before its predecessor -- applying a retired session's goal over
    a later one's. The order the slot actually recorded in is what the fold uses.
    """
    _unit(SESSION)
    sl.record(SLOT, session_id=SESSION, goal="first recorded")
    _unit(LATER_SESSION)
    sl.record(SLOT, session_id=LATER_SESSION, goal="second recorded")
    assert sl._recorded_unit_order(SLOT) == (SESSION, LATER_SESSION)

    real = store.session_units_for_slot
    # ``**kwargs`` because the real function takes ``strict``, which the caller
    # under test forwards: a double that rejects it raises TypeError, which that
    # caller's fail-closed handler turns into an empty record -- a failure that
    # reads as a product regression rather than as a stale double.
    store.session_units_for_slot = (  # type: ignore[assignment]
        lambda slot, **kwargs: tuple(reversed(real(slot, **kwargs)))
    )
    crew_log.forget_slot_folds()
    try:
        # No live session id, so ordering is all the fold has to go on.
        assert sl.read_state(SLOT)["goal"] == "second recorded"
    finally:
        store.session_units_for_slot = real  # type: ignore[assignment]


def test_the_public_slot_fold_applies_the_same_exclusions():
    """The HTTP projection route must not serve a different answer from read_state."""
    from kiro_crew.crew_log import projection as proj

    _unit(SESSION)
    sl.record(SLOT, session_id=SESSION, goal="deleted conversation")
    assert proj.read_slot_projection(SLOT, sl._FOLD_NAME).value["goal"] == ("deleted conversation")

    sl.exclude_units(SLOT, sl.crew_log_units(SLOT))
    crew_log.forget_slot_folds()
    assert proj.read_slot_projection(SLOT, sl._FOLD_NAME).value["goal"] == ""


def test_a_unit_evicted_from_the_order_log_applies_before_the_kept_tail(monkeypatch):
    """The log keeps the NEWEST ids, so anything missing from it is OLDER than all of them.

    Folding an evicted unit after the kept tail replays a slot's oldest state last,
    writing its stale goal over the current one.
    """
    monkeypatch.setattr(sl, "_MAX_ORDERED_UNITS", 2)
    third = "acp-3"
    _unit(SESSION)
    sl.record(SLOT, session_id=SESSION, goal="oldest")
    crew_log.forget_slot_folds()
    _unit(LATER_SESSION)
    sl.record(SLOT, session_id=LATER_SESSION, next_step="n")
    crew_log.forget_slot_folds()
    _unit(third)
    sl.record(SLOT, session_id=third, goal="newest")
    crew_log.forget_slot_folds()

    assert sl._recorded_unit_order(SLOT) == (LATER_SESSION, third)
    assert sl.crew_log_units(SLOT) == (SESSION, LATER_SESSION, third)
    assert sl.read_state(SLOT)["goal"] == "newest"


def test_a_repeated_id_in_the_order_log_folds_its_unit_once():
    """The write's own is-it-known check is not atomic, so an id can be appended twice.

    A repeated id would put one unit in the fold's order twice, replaying entries the
    fold has already consumed.
    """
    _unit(SESSION)
    sl.record(SLOT, session_id=SESSION, goal="once")
    path = sl.control_dir(SLOT) / sl._UNIT_ORDER_FILE
    with path.open("a", encoding="utf-8") as fh:
        fh.write(f"{SESSION}\n")

    assert sl._recorded_unit_order(SLOT) == (SESSION,)
    assert sl.crew_log_units(SLOT) == (SESSION,)
    crew_log.forget_slot_folds()
    assert sl.read_state(SLOT)["goal"] == "once"


def test_a_caller_whose_key_is_not_the_slot_key_reads_its_own_record():
    """The write lands in the unit; the read must look up the identity the unit NAMES.

    A cron-injected, hook, task-runner or ACP subagent session is keyed `cron:<id>`
    and the like, which `ledger_key` leaves alone, while the unit header records the
    real slot key. Without resolving that, every read after the write is empty.
    """
    _unit(SESSION, slot="chat-real-slot")
    caller = "cron:42"
    sl.record(caller, session_id=SESSION, goal="recorded by a cron session")
    crew_log.forget_slot_folds()
    assert sl.read_state(caller, SESSION)["goal"] == "recorded by a cron session"
    assert sl.canonical_slot(caller, SESSION) == "chat-real-slot"


def test_every_control_file_keys_off_the_canonical_slot():
    """One slot, one exclusion list and one order log, however a caller spells its key.

    The delete funnel records exclusions under the HEADER's slot, so a caller whose
    control files sat under its own spelling would miss them and fold units a delete
    excluded.
    """
    _unit(SESSION, slot="chat-real-slot")
    caller = "cron:42"
    sl.record(caller, session_id=SESSION, goal="g")

    assert (sl.control_dir("chat-real-slot") / sl._UNIT_ORDER_FILE).exists()
    assert not (sl.control_dir(caller) / sl._UNIT_ORDER_FILE).exists()

    # The funnel's own spelling, and the cron caller's read must honour it.
    sl.exclude_units("chat-real-slot", (SESSION,))
    crew_log.forget_slot_folds()
    assert sl.read_state(caller, SESSION)["goal"] == ""


def test_a_record_written_under_the_caller_key_keeps_reading():
    """The caller's spelling is joined as an ALIAS, so nothing already written goes dark.

    A record written before the canonical resolution sits in a unit whose header names
    the caller's own key, and dropping that unit from the join would lose it.
    """
    _unit(SESSION, slot="cron:42")  # a unit whose header names the caller's own key
    sl.record("cron:42", session_id=SESSION, goal="written under the alias")
    crew_log.forget_slot_folds()
    _unit(LATER_SESSION, slot="chat-real-slot")  # the live unit, canonically named
    sl.record("cron:42", session_id=LATER_SESSION, next_step="written canonically")

    state = sl.read_state("cron:42", LATER_SESSION)
    assert state["goal"] == "written under the alias"
    assert state["next"] == "written canonically"


def test_a_channel_key_read_without_a_session_finds_the_units_its_writer_used():
    """A nudge cycle reads a Slack loop's ledger by ``slack:<ts>`` with no live session.

    Both writers of a channel conversation head its unit with the key folded to the
    filename charset (``slack_<ts>``), so a read of the raw key found only units an
    older build headed ``slack:<ts>`` and injected that stale snapshot every cycle.
    """
    key = "slack:1785370133.085469"
    _unit(SESSION, slot=key)  # an older build's header spelling
    sl.record(key, session_id=SESSION, goal="old goal")
    crew_log.forget_slot_folds()
    _unit(LATER_SESSION, slot="slack_1785370133.085469")  # what writers record now
    sl.record(key, session_id=LATER_SESSION, goal="current goal")
    crew_log.forget_slot_folds()

    assert sl.read_state(key)["goal"] == "current goal"
    assert "current goal" in sl.render_snapshot(key)
    assert sl.canonical_slot(key, "") == "slack_1785370133.085469"
    # A cron key folds to its tab's name, which its writers record; any other key
    # that is not a channel session keeps its own spelling.
    assert sl.canonical_slot("cron:42", "") == "cron-42"
    assert sl.canonical_slot("hook:42", "") == "hook:42"

    # A delete excludes each unit under the slot its header names; the alias unit's
    # exclusion must still hold once the read is keyed by the folded spelling.
    sl.exclude_units(key, (SESSION,))
    sl.exclude_units("slack_1785370133.085469", (LATER_SESSION,))
    crew_log.forget_slot_folds()
    assert sl.read_state(key)["goal"] == ""


CHANNEL_KEY = "slack:1785370133.085469"
CHANNEL_FOLD = "slack_1785370133.085469"


def _carries() -> int:
    return sum(
        1
        for e in _entries(LATER_SESSION)
        if e.type == sl.LEDGER_ENTRY_TYPE and "carried forward" in e.data.get("event", "")
    )


def test_a_channel_key_previews_the_document_its_raw_spelling_wrote():
    """A pre-fold document sits under ``slack:<ts>``; the read is keyed by the fold."""
    _legacy_document(CHANNEL_KEY, goal="pre-fold goal", phase="implementing")

    state = sl.read_state(CHANNEL_KEY)
    assert state["goal"] == "pre-fold goal"
    assert state["phase"] == "implementing"


def test_a_channel_key_carries_the_raw_spelling_document_once():
    """The carry claims the raw key's document and names the folded slot."""
    _legacy_document(CHANNEL_KEY, goal="pre-fold goal")
    _unit(LATER_SESSION, slot=CHANNEL_FOLD)
    sl.record(CHANNEL_KEY, session_id=LATER_SESSION, next_step="one")
    sl.record(CHANNEL_KEY, session_id=LATER_SESSION, next_step="two")

    assert _carries() == 1
    carried = [e for e in _entries(LATER_SESSION) if "carried forward" in e.data.get("event", "")]
    assert carried[0].data["slot"] == CHANNEL_FOLD
    crew_log.forget_slot_folds()
    state = sl.read_state(CHANNEL_KEY)
    assert state["goal"] == "pre-fold goal"
    assert state["next"] == "two"


@pytest.mark.parametrize("deleted_under", [CHANNEL_KEY, CHANNEL_FOLD])
def test_a_deleted_channel_conversation_never_previews_or_carries_its_raw_document(
    deleted_under,
):
    """A delete tombstones one spelling; neither spelling may bring the document back."""
    _legacy_document(CHANNEL_KEY, goal="deleted conversation")
    assert sl.exclude_units(deleted_under, ()).carry_tombstoned is True

    assert sl.read_state(CHANNEL_KEY)["goal"] == ""
    _unit(LATER_SESSION, slot=CHANNEL_FOLD)
    assert sl.record(CHANNEL_KEY, session_id=LATER_SESSION, next_step="n")["goal"] == ""
    assert _carries() == 0


def test_a_caller_that_is_not_the_carrier_refuses_instead_of_recording_first():
    """Recording past someone else's live carry lets the legacy state apply LAST.

    The non-carrier's own update would be appended while the carry is still queued,
    and the carry would then overwrite it with the legacy goal and phase.
    """
    _legacy_document(SLOT, goal="legacy")
    _unit()
    assert sl._claim_carry(SLOT) == sl._CLAIM_TAKEN  # another caller holds the claim
    with pytest.raises(sl.LedgerUnavailable):
        sl.record(SLOT, session_id=SESSION, next_step="mine")


def test_the_order_file_is_compacted_rather_than_grown_forever(monkeypatch):
    """A bound that bounds only what a read returns leaves the file unbounded.

    Past the window the dedup check sees only the newest ids, so a slot re-appends the
    older ones and the file grows without limit.
    """
    monkeypatch.setattr(sl, "_MAX_ORDERED_UNITS", 3)
    monkeypatch.setattr(sl, "_MAX_ORDER_BYTES", 40)
    path = sl.control_dir(SLOT) / sl._UNIT_ORDER_FILE
    for n in range(12):
        unit = f"acp-{n}"
        _unit(unit)
        sl.record(SLOT, session_id=unit, next_step=f"n{n}")
        crew_log.forget_slot_folds()
        assert path.stat().st_size <= sl._MAX_ORDER_BYTES + 32, n

    kept = sl._recorded_unit_order(SLOT)
    assert kept == ("acp-9", "acp-10", "acp-11")
    # Bounded, not exact: compaction fires when the file crosses the size bound, so the
    # tail can hold one append made after the last rewrite.
    assert len(path.read_text(encoding="utf-8").splitlines()) <= sl._MAX_ORDERED_UNITS + 1


def test_an_unreadable_legacy_document_refuses_rather_than_reading_as_empty():
    """ "Nothing to carry" lands the update, and the carry never fires again.

    The trigger is an EMPTY folded record, so one transient read failure would orphan
    the legacy goal and phase for good.
    """
    _legacy_document(SLOT, goal="must survive a transient error")
    _unit()
    real = Path.stat

    def _boom(self, *a, **kw):
        if self.name == sl._STATE_FILE:
            raise OSError("transient")
        return real(self, *a, **kw)

    Path.stat = _boom  # type: ignore[assignment]
    try:
        with pytest.raises(sl.LedgerUnavailable):
            sl.record(SLOT, session_id=SESSION, next_step="n")
    finally:
        Path.stat = real  # type: ignore[assignment]

    crew_log.forget_slot_folds()
    sl.record(SLOT, session_id=SESSION, next_step="n")
    assert sl.read_state(SLOT)["goal"] == "must survive a transient error"


def test_damaged_legacy_json_is_consumed_rather_than_retried_forever():
    """A file no retry can parse is the empty record, not a transient failure."""
    directory = sl.ledger_dir(SLOT)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / sl._STATE_FILE).write_text("{not json", encoding="utf-8")
    (directory / sl._KEY_FILE).write_text(SLOT + "\n", encoding="utf-8")
    _unit()
    sl.record(SLOT, session_id=SESSION, next_step="n")
    assert sl.read_state(SLOT)["next"] == "n"


def test_the_carry_commits_only_when_its_own_unit_grew():
    """Committing on a weaker signal marks the document consumed without carrying it."""
    _legacy_document(SLOT, goal="owed")
    _unit()
    real = sl._unit_last_seq
    sl._unit_last_seq = lambda unit_id: 0  # never grows
    try:
        with pytest.raises(sl.LedgerUnavailable):
            sl.record(SLOT, session_id=SESSION, next_step="n")
    finally:
        sl._unit_last_seq = real  # type: ignore[assignment]
    # The claim was released, so the retry carries rather than finding it consumed.
    assert not (sl.control_dir(SLOT) / sl._CARRIED_FILE).exists()


def test_a_delete_consumes_the_carry_claim_so_no_later_session_re_carries():
    """A delete removes the evidence the take-over rule rests on, so it settles the claim.

    Take-over relies on a landed carry leaving the record non-empty. After a delete the
    record reads empty again, so a crash-left `pending` marker would let the next
    session on the recycled slot key carry the document back in.
    """
    _legacy_document(SLOT, goal="deleted conversation")
    _unit(SESSION)
    assert sl._claim_carry(SLOT) == sl._CLAIM_TAKEN  # claimed, then the process dies
    marker = sl.control_dir(SLOT) / sl._CARRIED_FILE
    # flake-ok: backdates the pending marker past the stale window so a claim the delete left standing would be taken over
    old = time.time() - sl._CARRY_STALE_SECS - 1
    os.utime(marker, (old, old))

    sl.exclude_units(SLOT, (SESSION,))  # the permanent delete
    assert marker.read_text(encoding="utf-8").strip() == sl._CARRY_COMMITTED

    # A successor on the same recycled slot key reads empty rather than the deleted goal.
    _unit(LATER_SESSION)
    crew_log.forget_slot_folds()
    sl.record(SLOT, session_id=LATER_SESSION, next_step="fresh")
    assert sl.read_state(SLOT, LATER_SESSION)["goal"] == ""


def test_an_oversized_exclusion_file_is_rejected_rather_than_truncated():
    """A truncated read rewritten as the whole set drops the newest exclusions for good.

    The exclusion file is bounded by COUNT, and that bound is what is meant to fail
    closed; a byte cap borrowed from a smaller file would silently cut the tail, which
    is the most recently deleted units.
    """
    _unit(SESSION)
    sl.record(SLOT, session_id=SESSION, goal="g")
    path = sl.control_dir(SLOT) / sl._DELETED_UNITS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("u\n" * (sl._MAX_EXCLUDED_BYTES // 2 + 8), encoding="utf-8")

    # The fold FAILS CLOSED to the empty record rather than folding units it cannot
    # prove are still included...
    crew_log.forget_slot_folds()
    assert sl.read_state(SLOT) == sl._empty_state()
    # ...and the write refuses outright rather than rewriting what it could read.
    with pytest.raises(sl.LedgerExclusionError):
        sl.exclude_units(SLOT, ("another",))


def test_an_unreadable_exclusion_list_reads_empty_rather_than_deleted_state():
    """Saying "nothing is excluded" is the one wrong answer: it serves deleted state.

    An empty record tells the person nothing and is recovered by the next read that can
    see the list; folding the units tells them someone else's goal and phase, and nothing
    later takes that back.
    """
    _unit(SESSION)
    sl.record(SLOT, session_id=SESSION, goal="deleted conversation")
    assert sl.read_state(SLOT)["goal"] == "deleted conversation"

    real = sl._read_lines

    def _unreadable(path, **kw):
        if path.name == sl._DELETED_UNITS_FILE:
            raise OSError("unreadable")
        return real(path, **kw)

    sl._read_lines = _unreadable  # type: ignore[assignment]
    crew_log.forget_slot_folds()
    try:
        assert sl.read_state(SLOT) == sl._empty_state()
    finally:
        sl._read_lines = real  # type: ignore[assignment]


def test_the_exclusion_read_bound_is_sized_for_its_own_count_bound():
    """Sharing the order file's smaller cap is what truncated a valid set."""
    assert sl._MAX_EXCLUDED_BYTES > sl._MAX_ORDER_READ_BYTES
    assert sl._MAX_EXCLUDED_BYTES >= sl._MAX_EXCLUDED_UNITS * 2


def test_a_claim_error_refuses_the_update_instead_of_skipping_the_carry():
    """Answering "done" on a transient error loses the legacy state permanently.

    The update would be appended, the folded record would stop being empty, and the
    carry is only ever attempted while it is empty.
    """
    _legacy_document(SLOT, goal="must not be lost")
    _unit()
    real = sl._control_file

    def _boom(slot_key, name, *, create=False):
        if name == sl._CARRIED_FILE:
            raise OSError("transient")
        return real(slot_key, name, create=create)

    sl._control_file = _boom  # type: ignore[assignment]
    try:
        with pytest.raises(sl.LedgerUnavailable):
            sl.record(SLOT, session_id=SESSION, next_step="n")
    finally:
        sl._control_file = real  # type: ignore[assignment]

    # Nothing was appended, so the retry still finds an empty record and carries.
    crew_log.forget_slot_folds()
    sl.record(SLOT, session_id=SESSION, next_step="n")
    assert sl.read_state(SLOT)["goal"] == "must not be lost"


def test_a_failed_rollback_is_reported_rather_than_swallowed(caplog):
    """A request that answers cleanly while a live record reads empty has lied."""
    _unit(SESSION)
    sl.record(SLOT, session_id=SESSION, goal="g")
    added = sl.exclude_units(SLOT, ("some-unit",)).added
    real = sl._rewrite_lines
    sl._rewrite_lines = lambda path, lines: (_ for _ in ()).throw(OSError("full disk"))

    try:
        with caplog.at_level("ERROR"), pytest.raises(sl.LedgerExclusionError):
            sl.unexclude_units(SLOT, added)
    finally:
        sl._rewrite_lines = real  # type: ignore[assignment]
    assert any("could NOT roll back" in r.message for r in caplog.records)


def test_an_exclusion_that_cannot_be_read_back_refuses_the_delete(caplog):
    """A silent exclusion failure would leave deleted state foldable by a successor.

    Raising is what aborts the delete funnel before a unit is removed: an undeleted
    conversation is visible and can be deleted again, while its state appearing in a
    stranger's session cannot be undone.
    """
    _unit(SESSION)
    sl.record(SLOT, session_id=SESSION, goal="g")
    real = sl._read_lines
    sl._read_lines = lambda path, **kw: ()  # type: ignore[assignment]
    try:
        with caplog.at_level("ERROR"), pytest.raises(sl.LedgerExclusionError):
            sl.exclude_units(SLOT, (SESSION,))
    finally:
        sl._read_lines = real  # type: ignore[assignment]
    assert any("could NOT record" in r.message for r in caplog.records)


def test_an_exclusion_over_the_bound_refuses_rather_than_dropping_one(monkeypatch):
    """Dropping an id to stay under a bound resurrects what the file exists to hide."""
    monkeypatch.setattr(sl, "_MAX_EXCLUDED_UNITS", 6)
    _unit(SESSION)
    sl.record(SLOT, session_id=SESSION, goal="g")
    sl.exclude_units(SLOT, tuple(f"old-{n}" for n in range(5)))
    with pytest.raises(sl.LedgerExclusionError):
        sl.exclude_units(SLOT, tuple(f"new-{n}" for n in range(5)))
    # The refusal changed nothing: the ids already recorded are still there.
    assert "old-0" in sl._excluded_units(SLOT)
    assert not any(unit.startswith("new-") for unit in sl._excluded_units(SLOT))


def test_a_rollback_takes_back_only_the_ids_that_call_added():
    """A rollback that dropped every id it was asked about would undo another delete's.

    Two deletes of one slot share the ids of the units they both see; the loser must
    not take away the winner's exclusions.
    """
    _unit(SESSION)
    sl.record(SLOT, session_id=SESSION, goal="g")
    first = sl.exclude_units(SLOT, ("shared-unit",))
    assert first.added == ("shared-unit",)
    second = sl.exclude_units(SLOT, ("shared-unit", "its-own-unit"))
    assert second.added == ("its-own-unit",)

    sl.unexclude_units(SLOT, second.added)  # the second delete did not proceed
    assert sl._excluded_units(SLOT) == frozenset({"shared-unit"})


def test_the_exclusion_file_holds_each_id_once():
    """A file that already holds repeats is COMPACTED, not carried forward.

    The write path cannot add a repeat, so the dedup is for a file written by hand or
    by a build without this bound: repeats would otherwise count against the bound and
    grow the read without meaning anything.
    """
    _unit(SESSION)
    sl.record(SLOT, session_id=SESSION, goal="g")
    path = sl.control_dir(SLOT) / sl._DELETED_UNITS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("u1\nu1\nu1\nu2\n", encoding="utf-8")

    assert sl._excluded_units(SLOT) == frozenset({"u1", "u2"})
    sl.exclude_units(SLOT, ("u3",))
    assert path.read_text(encoding="utf-8").split() == ["u1", "u2", "u3"]


def test_an_excluded_unit_is_never_folded_again():
    """A permanent delete removes one unit; a slot's EARLIER units survive it.

    Without the exclusion a fresh session on the same recycled slot key folds those
    survivors and reads a deleted conversation's goal and phase.
    """
    _unit(SESSION)
    sl.record(SLOT, session_id=SESSION, goal="deleted conversation")
    _unit(LATER_SESSION)
    sl.record(SLOT, session_id=LATER_SESSION, next_step="also deleted")
    assert sl.read_state(SLOT)["goal"] == "deleted conversation"

    sl.exclude_units(SLOT, sl.crew_log_units(SLOT))
    crew_log.forget_slot_folds()
    state = sl.read_state(SLOT)
    assert state["goal"] == ""
    assert state["next"] == ""


def test_an_exclusion_does_not_reach_a_unit_created_afterwards():
    """The ids are recorded at delete time, so a successor's unit is not among them."""
    _unit(SESSION)
    sl.record(SLOT, session_id=SESSION, goal="deleted")
    sl.exclude_units(SLOT, sl.crew_log_units(SLOT))
    crew_log.forget_slot_folds()

    _unit(LATER_SESSION)
    state = sl.record(SLOT, session_id=LATER_SESSION, goal="the successor's own goal")
    assert state["goal"] == "the successor's own goal"


def test_the_live_unit_applies_last_even_when_the_clock_went_backwards():
    """Units are ordered by header wall clock, which can inverse; the live one wins.

    A clock that moves backward before a replacement unit is created sorts that
    replacement before its predecessor, so a retired session's state would apply over
    the current session's. The unit being written is pinned last.
    """
    _unit(SESSION)
    sl.record(
        SLOT,
        session_id=SESSION,
        phase="implementing",
        next_step="retired step",
        event="retired",
        event_kind="progress",
    )
    _unit(LATER_SESSION)
    sl.record(
        SLOT,
        session_id=LATER_SESSION,
        phase="verifying",
        next_step="live step",
        event="live",
        event_kind="progress",
    )

    # Report the units in the inverted order a backward clock produces.
    real = store.session_units_for_slot

    def _inverted(slot: str, **kwargs: object) -> "tuple[str, ...]":
        """``**kwargs`` so ``strict`` passes through to the real function."""
        return tuple(reversed(real(slot, **kwargs)))

    store.session_units_for_slot = _inverted  # type: ignore[assignment]
    crew_log.forget_slot_folds()
    try:
        # A read that names the live session still applies it last.
        state = sl.record(SLOT, session_id=LATER_SESSION, event="probe", event_kind="progress")
    finally:
        store.session_units_for_slot = real  # type: ignore[assignment]

    assert state["phase"] == "verifying"
    assert state["next"] == "live step"


def test_an_empty_legacy_document_is_not_carried():
    _legacy_document(SLOT)
    _unit()
    sl.record(SLOT, session_id=SESSION, goal="fresh")
    assert [
        e
        for e in _entries()
        if e.type == sl.LEDGER_ENTRY_TYPE and "carried forward" in e.data.get("event", "")
    ] == []


def test_a_legacy_document_over_the_size_ceiling_is_not_parsed():
    """A damaged or hostile file cannot make an upgrade allocate its size."""
    directory = sl.ledger_dir(SLOT)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / sl._STATE_FILE).write_text("x" * (sl._MAX_STATE_BYTES + 10), encoding="utf-8")
    _unit()
    sl.record(SLOT, session_id=SESSION, goal="fresh")
    assert sl.read_state(SLOT)["goal"] == "fresh"


def test_a_retried_delete_still_consumes_the_carry_claim():
    """The retry of a delete that already recorded its exclusions must settle the marker.

    The retry adds no exclusions, and an early return on "nothing added" would leave a
    crashed carry's `pending` marker standing; the next session on the recycled slot key
    would take it over and carry the deleted document in.
    """
    _legacy_document(SLOT, goal="deleted conversation")
    _unit(SESSION)
    assert sl._claim_carry(SLOT) == sl._CLAIM_TAKEN  # claimed, then the process dies
    marker = sl.control_dir(SLOT) / sl._CARRIED_FILE
    # flake-ok: backdates the pending marker past the stale window so a claim the delete left standing would be taken over
    old = time.time() - sl._CARRY_STALE_SECS - 1
    os.utime(marker, (old, old))

    # The FIRST call records the exclusion; the marker settles here too.
    assert sl.exclude_units(SLOT, (SESSION,)).added == (SESSION,)
    marker.write_text(sl._CARRY_PENDING, encoding="utf-8")  # as a crash before it settled
    os.utime(marker, (old, old))

    # The RETRY adds nothing, and must still settle the claim.
    assert sl.exclude_units(SLOT, (SESSION,)).added == ()
    assert marker.read_text(encoding="utf-8").strip() == sl._CARRY_COMMITTED

    _unit(LATER_SESSION)
    crew_log.forget_slot_folds()
    sl.record(SLOT, session_id=LATER_SESSION, next_step="fresh")
    assert sl.read_state(SLOT, LATER_SESSION)["goal"] == ""


def test_a_failed_carry_does_not_withdraw_another_call_s_committed_marker():
    """Releasing a claim must never remove a COMMITTED marker.

    A marker that is absent is claimable, so a release that deleted the committed one
    would hand the next session on a recycled slot key a fresh claim over a deleted
    conversation's document. The committed marker is another call's proof that the
    carry landed, not this call's to withdraw.
    """
    _legacy_document(SLOT, goal="deleted conversation")
    _unit(SESSION)
    marker = sl.control_dir(SLOT) / sl._CARRIED_FILE
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(sl._CARRY_COMMITTED, encoding="utf-8")

    sl._finish_carry(SLOT, landed=False)  # a concurrent attempt gives up

    assert marker.exists(), "the committed marker was withdrawn by an unrelated release"
    assert marker.read_text(encoding="utf-8").strip() == sl._CARRY_COMMITTED
    assert sl._claim_carry(SLOT) == sl._CLAIM_DONE


def test_a_tombstone_that_did_not_persist_refuses_the_delete(caplog):
    """A delete whose carry tombstone did not land leaves the slot CLAIMABLE.

    The legacy document outlives the delete, so an absent or pending marker lets the
    next session on the recycled key carry the deleted goal in. ``False`` already means
    "committed by another call", so the delete is refused instead.
    """
    _legacy_document(SLOT, goal="deleted conversation")
    real = sl._rewrite_lines

    def _lose_the_marker(path, lines):
        if path.name == sl._CARRIED_FILE:
            return  # a short write on a full filesystem: no error, nothing on disk
        real(path, lines)

    sl._rewrite_lines = _lose_the_marker  # type: ignore[assignment]
    try:
        # NO units: the delete still has to settle the marker, because the document it
        # tombstones belongs to the slot rather than to any one unit.
        with caplog.at_level("ERROR"), pytest.raises(sl.LedgerExclusionError):
            sl.exclude_units(SLOT, ())
    finally:
        sl._rewrite_lines = real  # type: ignore[assignment]

    assert not sl._carry_committed(sl.control_dir(SLOT) / sl._CARRIED_FILE)


def test_the_carry_path_tolerates_a_marker_it_could_not_commit(caplog):
    """The same failure must NOT refuse an update whose carry already landed.

    Here the append is proved on disk, so the folded record is non-empty and the
    take-over rule refuses a second carry on its own evidence; the claim left
    ``pending`` goes stale and is reclaimed. Refusing would fail a carry that worked.
    """
    _legacy_document(SLOT, goal="carried anyway")
    _unit()
    real = sl._rewrite_lines

    def _lose_the_marker(path, lines):
        if path.name == sl._CARRIED_FILE:
            return
        real(path, lines)

    sl._rewrite_lines = _lose_the_marker  # type: ignore[assignment]
    try:
        with caplog.at_level("WARNING"):
            sl.record(SLOT, session_id=SESSION, next_step="n")
    finally:
        sl._rewrite_lines = real  # type: ignore[assignment]

    assert sl.read_state(SLOT)["goal"] == "carried anyway"
    assert any("could not commit the marker" in r.message for r in caplog.records)

    # And the uncommitted marker cannot cause a SECOND carry: the record holds content,
    # which is the evidence the take-over rule actually rests on.
    crew_log.forget_slot_folds()
    sl.record(SLOT, session_id=SESSION, next_step="n2")
    assert sl.read_state(SLOT)["goal"] == "carried anyway"


# --------------------------------------------------------------------------- #
# the carry's READ half: the record between the upgrade and the first record
# --------------------------------------------------------------------------- #


def test_a_read_before_any_record_still_sees_the_document_it_will_carry():
    """The FIRST read after an upgrade is the one a resumed loop takes.

    It happens before the loop records anything, so a carry that only runs from a
    write leaves that turn with no goal, no phase and no next step -- and the later
    carry cannot undo a turn already taken. A slot that ran before the crew log
    existed has no unit at all, which is why an absent unit must not answer early.
    """
    _legacy_document(
        SLOT,
        goal="finish the migration",
        phase="implementing",
        next="carry the document forward",
        artifacts={"pr": "12027"},
    )
    assert sl.crew_log_units(SLOT, "") == (), "the upgrade case has no unit yet"

    state = sl.read_state(SLOT)
    assert state["goal"] == "finish the migration"
    assert state["phase"] == "implementing"
    assert state["next"] == "carry the document forward"
    assert state["artifacts"] == {"pr": "12027"}


def test_the_preview_is_the_record_the_carry_goes_on_to_append():
    """One construction, so the record does not change shape when the carry lands.

    The two answers are never compared in production -- the same loop sees them
    minutes apart -- so a second spelling of the payload would drift invisibly.
    """
    _legacy_document(SLOT, goal="g", phase="implementing", next="n", artifacts={"pr": "1"})
    _unit()
    previewed = sl.read_state(SLOT)

    sl.record(SLOT, session_id=SESSION, event="e", event_kind="note")
    carried = sl.read_state(SLOT)
    for field in ("goal", "phase", "next", "artifacts"):
        assert previewed[field] == carried[field], field


def test_a_carried_document_s_fields_are_not_dated_as_freshly_written():
    """The carry's time is when it ran, not when the document's goal was written.

    Undated in the preview and once the carry lands; a later update dates its own field.
    """
    _legacy_document(
        SLOT,
        goal="an old goal",
        phase="implementing",
        tried=[{"approach": "a", "rejected_because": "b", "at": ""}],
    )
    _unit()
    previewed = sl.read_state(SLOT)
    assert previewed["written_at"] == {}
    assert "(written" not in sl.render_snapshot(SLOT)

    sl.record(SLOT, session_id=SESSION, next_step="n")
    carried = sl.read_state(SLOT)
    assert set(carried["written_at"]) == {"next"}
    assert [row["at"] for row in carried["tried"]] == [""]
    assert "goal: an old goal" in sl.render_snapshot(SLOT).splitlines()


def test_the_preview_folds_onto_the_log_rather_than_replacing_it():
    """A slot that recorded a reason and no state keeps it.

    The trigger is an empty CONTENT record, and events are not content, so a preview
    that substituted its answer would drop a logged event the fold already had.
    """
    _unit()
    sl.record(SLOT, session_id=SESSION, event="logged before the upgrade", event_kind="note")
    _legacy_document(SLOT, goal="from the document")
    crew_log.forget_slot_folds()

    state = sl.read_state(SLOT)
    assert state["goal"] == "from the document"
    assert any("logged before the upgrade" in e.get("text", "") for e in state["events"])


def test_a_tombstoned_document_is_not_previewed_on_a_recycled_slot_key():
    """The read is bound by the same marker the carry is, or it undoes a delete.

    After a delete the legacy document is still on disk under a tombstone. A read that
    consulted it would hand a successor on the recycled key the deleted goal.
    """
    _legacy_document(SLOT, goal="deleted conversation", phase="implementing")
    assert sl.exclude_units(SLOT, ()).carry_tombstoned is True
    assert sl.ledger_dir(SLOT).exists(), "the funnel preserves the legacy store"
    crew_log.forget_slot_folds()

    state = sl.read_state(SLOT)
    assert state["goal"] == ""
    assert state["phase"] == ""


def test_an_unreadable_document_answers_a_read_empty_instead_of_raising():
    """A nudge cycle asks for this record on its way into a turn.

    Raising there stops the loop rather than telling anyone anything, so the read
    keeps its best-effort contract even though the same failure correctly REFUSES a
    write: the write can still carry later, the read has nothing to offer.
    """
    _legacy_document(SLOT, goal="unreadable right now")
    _unit()
    real = Path.stat

    def _boom(self, *a, **kw):
        if self.name == sl._STATE_FILE:
            raise OSError("transient")
        return real(self, *a, **kw)

    Path.stat = _boom  # type: ignore[assignment]
    try:
        state = sl.read_state(SLOT)
    finally:
        Path.stat = real  # type: ignore[assignment]
    assert state["goal"] == ""


def test_a_refused_delete_takes_back_the_exclusions_it_already_wrote(caplog):
    """A refusal has to leave the slot as it found it.

    A failed tombstone refuses a delete whose exclusions have already landed on a live
    session. Leaving them would make its record read empty, while the caller answers 409
    assuming a refusal wrote nothing.
    """
    _unit(SESSION)
    sl.record(SLOT, session_id=SESSION, goal="a live conversation")
    _legacy_document(SLOT, goal="and an un-carried document")
    real = sl._rewrite_lines

    def _lose_the_marker(path, lines):
        if path.name == sl._CARRIED_FILE:
            return  # a short write on a full filesystem: no error, nothing on disk
        real(path, lines)

    sl._rewrite_lines = _lose_the_marker  # type: ignore[assignment]
    try:
        with caplog.at_level("ERROR"), pytest.raises(sl.LedgerExclusionError):
            sl.exclude_units(SLOT, (SESSION,))
    finally:
        sl._rewrite_lines = real  # type: ignore[assignment]

    assert sl._excluded_units(SLOT) == frozenset()
    crew_log.forget_slot_folds()
    assert sl.read_state(SLOT)["goal"] == "a live conversation"


def test_a_concurrent_deletes_exclusions_survive_a_refusal_rollback(caplog):
    """The rollback takes back only what THIS call added.

    A concurrent delete of the same slot proceeded on its own ids, and dropping those
    would leave its units foldable by the next session on the recycled slot key.
    """
    _unit(SESSION)
    _unit(LATER_SESSION)
    # The other delete's id, written straight into the file: going through
    # `exclude_units` would settle the carry marker too, and then this call's
    # `_finish_carry` answers "already committed" instead of failing.
    sl._rewrite_lines(sl._control_file(SLOT, sl._DELETED_UNITS_FILE, create=True), (SESSION,))
    _legacy_document(SLOT, goal="un-carried")
    real = sl._rewrite_lines

    def _lose_the_marker(path, lines):
        if path.name == sl._CARRIED_FILE:
            return
        real(path, lines)

    sl._rewrite_lines = _lose_the_marker  # type: ignore[assignment]
    try:
        with caplog.at_level("ERROR"), pytest.raises(sl.LedgerExclusionError):
            sl.exclude_units(SLOT, (LATER_SESSION,))
    finally:
        sl._rewrite_lines = real  # type: ignore[assignment]

    assert sl._excluded_units(SLOT) == frozenset({SESSION})


def test_a_late_first_record_from_a_retired_unit_does_not_freeze_the_order():
    """The order log orders units by their NEWEST record, not their first.

    A replaced session's late request can record after its successor. Ordering by first
    record would pin that retired unit last for good; moving the recording unit to the
    end lets the successor's next record correct it.
    """
    _unit(SESSION)  # the retired unit, which never recorded during its own life
    _unit(LATER_SESSION)
    sl.record(SLOT, session_id=LATER_SESSION, goal="the live conversation")

    # The delayed request from the retired session finally records.
    sl.record(SLOT, session_id=SESSION, goal="from the retired session")
    assert sl._recorded_unit_order(SLOT) == (LATER_SESSION, SESSION)

    # The live session's NEXT record puts it back at the end, and its state wins again.
    sl.record(SLOT, session_id=LATER_SESSION, next_step="still live")
    assert sl._recorded_unit_order(SLOT) == (SESSION, LATER_SESSION)
    crew_log.forget_slot_folds()
    # No live session id, so the recorded order is all the fold has to go on.
    assert sl.read_state(SLOT)["goal"] == "the live conversation"


def test_an_append_that_did_not_land_does_not_publish_the_units_precedence(monkeypatch):
    """A refused or still-queued append must not pin its unit ahead of the successor.

    A unit whose append did not land has not recorded, and the order rewrite is fsynced
    at once. A successor with no ledger content would then fold the retired unit's
    stale goal and phase as current. The note is the writer job's step after the
    append, so the store refusing the append publishes nothing.
    """
    from kiro_crew.crew_log.errors import CODE_NO_LEDGER, CrewLogError

    _unit(SESSION)  # the unit the slot has since replaced
    _unit(LATER_SESSION)
    sl.record(SLOT, session_id=LATER_SESSION, goal="the live conversation")
    assert sl._recorded_unit_order(SLOT) == (LATER_SESSION,)

    class _Refusing:
        """The retired unit's log, refusing the ledger append and nothing else."""

        def __init__(self, inner):
            self._inner = inner

        def append(self, entry_type, data, **kwargs):
            if entry_type == sl.LEDGER_ENTRY_TYPE:
                raise CrewLogError("the log refused this append", code=CODE_NO_LEDGER)
            return self._inner.append(entry_type, data, **kwargs)

        def __getattr__(self, name):
            return getattr(self._inner, name)

    # The delayed request from the retired session records, and its append is refused.
    real_handle = crew_log_emit._handle
    with monkeypatch.context() as refused:
        refused.setattr(
            crew_log_emit,
            "_handle",
            lambda unit: _Refusing(real_handle(unit)) if unit == SESSION else real_handle(unit),
        )
        _state, durable = sl.record_update(
            SLOT, session_id=SESSION, goal="from the retired session"
        )
    assert durable is False

    # Precedence was NOT published, so the successor keeps it.
    assert sl._recorded_unit_order(SLOT) == (LATER_SESSION,)
    crew_log.forget_slot_folds()
    assert sl.read_state(SLOT)["goal"] == "the live conversation"


def test_a_unit_recording_repeatedly_is_not_rewritten_into_the_log_twice():
    """The ordinary path stays a bare read: already last means nothing to write.

    Dedup on read would hide both failures: a move that degraded into an append (one
    unit listed twice), and a file replace on every record by the same live unit.
    """
    _unit(SESSION)
    real = sl._rewrite_lines
    rewrites = []

    def _counted(path, lines):
        rewrites.append(path.name)
        real(path, lines)

    sl._rewrite_lines = _counted  # type: ignore[assignment]
    try:
        for n in range(4):
            sl.record(SLOT, session_id=SESSION, next_step=f"step {n}")
    finally:
        sl._rewrite_lines = real  # type: ignore[assignment]

    assert sl._recorded_unit_order(SLOT) == (SESSION,)
    raw = (sl.control_dir(SLOT) / sl._UNIT_ORDER_FILE).read_text(encoding="utf-8")
    assert raw.split() == [SESSION], raw
    assert sl._UNIT_ORDER_FILE not in rewrites, rewrites


def test_the_tombstone_is_settled_inside_the_exclusion_hold():
    """One transaction, or the take-back can withdraw another delete's evidence.

    Settling the marker after the hold publishes the exclusion first; a concurrent
    delete would see those ids, add none, and unlink its transcript on an exclusion
    this call is about to take back.
    """
    from kiro_crew.platform_compat import try_acquire_lock

    _unit(SESSION)
    sl.record(SLOT, session_id=SESSION, goal="g")
    real = sl._settle_carry_locked
    lock_was_held = []

    def _probe(path, *, landed):
        fd = os.open(sl.control_dir(SLOT) / sl._LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            # A second flock on a new description fails while the hold is live, in this
            # process as much as any other -- the lock belongs to the description.
            lock_was_held.append(not try_acquire_lock(fd, exclusive=True))
        finally:
            os.close(fd)
        return real(path, landed=landed)

    sl._settle_carry_locked = _probe  # type: ignore[assignment]
    try:
        sl.exclude_units(SLOT, (SESSION,))
    finally:
        sl._settle_carry_locked = real  # type: ignore[assignment]

    assert lock_was_held == [True]


def test_a_refused_delete_cannot_withdraw_a_concurrent_deletes_exclusion():
    """The interleaving the transaction exists to make impossible.

    A's exclusion lands and its tombstone fails; B deletes overlapping units. Inside the
    hold, B cannot read the file until A has put it back, so B adds the id itself rather
    than reusing the one A then removes.
    """
    import threading

    _unit(SESSION)
    sl.record(SLOT, session_id=SESSION, goal="deleted conversation")
    _legacy_document(SLOT, goal="un-carried")
    real_settle = sl._settle_carry_locked
    b_started = threading.Event()
    b_result: list[object] = []
    a_thread = threading.current_thread()

    def _fail_only_for_a(path, *, landed):
        # Keyed on the CALLING THREAD, not on call order: either delete may reach the
        # lock first, and faulting whichever arrives first would fault B in the runs
        # where B wins the race -- so the test would measure the interleaving instead
        # of the property. B must always take the real path.
        if threading.current_thread() is a_thread:
            # flake-ok: a bounded head start for B; the asserted outcome holds in either interleaving
            b_started.wait(2.0)
            raise OSError("the carry marker did not persist as committed")
        return real_settle(path, landed=landed)

    def _b():
        b_started.set()
        try:
            b_result.append(sl.exclude_units(SLOT, (SESSION,)))
        except Exception as exc:  # noqa: BLE001 - recorded for the assertion below
            b_result.append(exc)

    sl._settle_carry_locked = _fail_only_for_a  # type: ignore[assignment]
    worker = threading.Thread(target=_b, daemon=True)
    try:
        worker.start()
        with pytest.raises(sl.LedgerExclusionError):
            sl.exclude_units(SLOT, (SESSION,))
        # flake-ok: the 10 s cap only names a hung worker and b_result is asserted after the join
        worker.join(10.0)
    finally:
        sl._settle_carry_locked = real_settle  # type: ignore[assignment]

    assert b_result and isinstance(b_result[0], sl.SlotExclusion), b_result
    # B added the id ITSELF rather than inheriting A's, so its delete rests on its own
    # record and A's take-back could not have removed it.
    assert b_result[0].added == (SESSION,)
    assert sl._excluded_units(SLOT) == frozenset({SESSION})


def test_the_tombstone_withdrawal_runs_inside_the_rollback_hold():
    """ONE acquisition, or a rollback withdraws a concurrent delete's tombstone.

    A marker never says whose `committed` it is, so a withdrawal in a second hold could
    remove a concurrent delete's tombstone. Acquisitions are counted because a second
    hold also holds the lock, so "is it held now" cannot tell the two apart.
    """
    _legacy_document(SLOT, goal="owed to the spared session")
    recorded = sl.exclude_units(SLOT, ())
    assert recorded.carry_tombstoned is True
    real_locked = sl._locked
    acquires: list[object] = []

    def _counting(dir_path, *, create=True):
        acquires.append(dir_path)
        return real_locked(dir_path, create=create)

    sl._locked = _counting  # type: ignore[assignment]
    try:
        sl.unexclude_units(SLOT, (), restore_carry=True)
    finally:
        sl._locked = real_locked  # type: ignore[assignment]

    assert len(acquires) == 1, acquires
    assert not sl._carry_committed(sl.control_dir(SLOT) / sl._CARRIED_FILE)


def test_a_withdrawal_that_did_not_persist_is_raised_not_swallowed(caplog):
    """The marker standing means the spared session's state is never carried.

    Only this path ever removes a committed marker, so swallowing the failure makes
    that loss permanent and silent. Raised instead, which the caller answers as
    retryable -- and a retry can actually succeed.
    """
    _legacy_document(SLOT, goal="owed to the spared session")
    assert sl.exclude_units(SLOT, ()).carry_tombstoned is True
    real = Path.unlink

    def _refuse(self, *a, **kw):
        if self.name == sl._CARRIED_FILE:
            return  # a removal the filesystem reports as done and did not do
        return real(self, *a, **kw)

    Path.unlink = _refuse  # type: ignore[assignment]
    try:
        with caplog.at_level("ERROR"), pytest.raises(sl.LedgerExclusionError):
            sl.unexclude_units(SLOT, (), restore_carry=True)
    finally:
        Path.unlink = real  # type: ignore[assignment]

    # The tombstone STANDS, which is the safe direction: the deleted document is not
    # carried anywhere, and the caller was told the rollback did not complete.
    assert sl._carry_committed(sl.control_dir(SLOT) / sl._CARRIED_FILE)


def test_every_control_file_bound_is_derived_from_the_unit_id_bound():
    """The per-id bound is the only number; the file bounds follow from it.

    Derived, a full window of maximum-size ids fits the read, so the order read never
    comes back short; it does not reject an oversized file, and its caller rewrites what
    it read.
    """
    assert sl._MAX_ORDER_BYTES == sl._MAX_ORDERED_UNITS * (sl._MAX_UNIT_ID_BYTES + 1)
    assert sl._MAX_EXCLUDED_BYTES == sl._MAX_EXCLUDED_UNITS * (sl._MAX_UNIT_ID_BYTES + 1)
    # A whole compaction window of maximum-size ids is READ WHOLE, with a compaction's
    # worth of slack for a file caught between the threshold and the rewrite.
    assert sl._MAX_ORDERED_UNITS * (sl._MAX_UNIT_ID_BYTES + 1) <= sl._MAX_ORDER_READ_BYTES
    assert sl._MAX_ORDER_READ_BYTES >= 2 * sl._MAX_ORDER_BYTES


def test_a_unit_id_over_the_bound_is_refused_at_every_site_that_retains_it(caplog):
    """Enforced at the boundary, not assumed of the input.

    Unchecked, an id past the bound makes a control file outgrow the read sized for it.
    The order read then comes back short -- it truncates rather than rejecting -- and
    its caller rewrites what it read, so the NEWEST ids are lost permanently and older
    units fold afterward over the current record.
    """
    huge = "u" * (sl._MAX_UNIT_ID_BYTES + 1)

    # The exclusion refuses, which refuses the delete: the same direction that file's
    # count bound already fails in, and never a silently shortened exclusion set.
    with pytest.raises(sl.LedgerExclusionError):
        sl.exclude_units(SLOT, (huge,))
    assert sl._excluded_units(SLOT) == frozenset()

    # The order log declines the line and says so, which falls back to header order --
    # the same state a crash between the entry and the line leaves.
    _unit(huge)
    with caplog.at_level("WARNING"):
        sl._note_unit_order(SLOT, huge)
    assert huge not in sl._recorded_unit_order(SLOT)

    # An id INSIDE the bound is retained at both sites, so the check is a bound and not
    # a blanket refusal.
    _unit()
    assert sl.exclude_units(SLOT, (SESSION,)).added == (SESSION,)
    sl._note_unit_order(SLOT, SESSION)
    assert SESSION in sl._recorded_unit_order(SLOT)


def test_a_carry_that_lands_mid_migration_takes_the_carried_document_to_its_unit(monkeypatch):
    """A reset carries and closes the slot's unit after the migration claimed the
    document, before its entry is queued: the entry follows the slot to the newest
    unit, the claim commits only once that entry landed there, and the record keeps it
    once the superseded unit is collected.

    Appended into the unit the migration named, the entry would sit in a unit already
    closed ``superseded`` and the document would be marked consumed because that unit
    grew: the sweep then deletes the only copy of the carried state.
    """
    from crew_log_drain import assert_drained

    from kiro_crew.crew_log import eager
    from kiro_crew.crew_log import session_tree_projection as stp
    from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

    monkeypatch.setattr(crew_log_emit, "_submit_carry_fold", lambda job: job())
    crew_log_emit.set_session_key_probe(lambda session_id: None)
    stp.reset_for_tests()
    try:
        crew_log_emit.on_session_opened(SESSION, agent="kirocrew", slot=SLOT)
        assert_drained()
        _legacy_document(SLOT, goal="finish the migration", phase="implementing")

        real_payload = sl._legacy_carry_payload
        reset = []

        def _payload_then_reset(slot_key, legacy):
            data = real_payload(slot_key, legacy)
            if not reset:
                reset.append(True)
                crew_log_emit.on_session_opened(
                    LATER_SESSION,
                    agent="kirocrew",
                    slot=SLOT,
                    previous_sid=SESSION,
                    session_key=f"dashboard:{SLOT}",
                )
                assert_drained()
            return data

        monkeypatch.setattr(sl, "_legacy_carry_payload", _payload_then_reset)
        sl.record(SLOT, session_id=SESSION, next_step="then record normally")
        assert reset, "the reset never landed inside the migration"
        assert_drained()

        closes = [e.data for e in _entries(SESSION) if e.type == "session/closed"]
        assert closes and closes[-1]["reason"] == "superseded", "the control: it was carried"

        def _carried(unit_id: str) -> list:
            return [
                e
                for e in _entries(unit_id)
                if e.type == sl.LEDGER_ENTRY_TYPE and "carried forward" in e.data.get("event", "")
            ]

        assert not _carried(SESSION), "the carried document landed in the closed unit"
        assert len(_carried(LATER_SESSION)) == 1
        marker = sl.control_dir(SLOT) / sl._CARRIED_FILE
        assert marker.read_text(encoding="utf-8").strip() == sl._CARRY_COMMITTED

        assert eager.drain(timeout=FALLBACK_TIMEOUT_SECS), "the eager folder never settled"
        store.sweep_expired(0, now=4_000_000_000.0)
        crew_log.forget_slot_folds()
        assert sl.crew_log_units(SLOT) == (LATER_SESSION,)
        state = sl.read_state(SLOT)
        assert (state["goal"], state["phase"], state["next"]) == (
            "finish the migration",
            "implementing",
            "then record normally",
        ), "the carried document was lost"
    finally:
        crew_log_emit.set_session_key_probe(None)
        assert_drained()
        tree = stp.projection()
        stp.reset_for_tests()
        wait_until(
            lambda: not tree._write_scheduled,
            describe=lambda: "the session tree's debounced checkpoint is still sleeping",
        )
