"""A superseded unit another slot's work ledger read still folds is kept until that slot carries.

The shipped shape: a dashboard chat ``chat-x`` reset once while it was open, so its second
unit ``a2`` carries the chat's ledger and its first unit ``a1`` is closed ``superseded``.
The chat is then gone and a workflow's result lands in a fallback tab ``workflow-<run>``
linked to ``dashboard:chat-x``. The tab's ledger callers read under ``chat-x``, and that
read folds the ``chat-x`` units first and then the tab's own, applying the tab's carries
and, inside the chat's units, the chat's own.

The tab's join reads another conversation's units, so the tab carries nothing and closes
nothing: a permanent delete of the chat takes the chat's units and none of the tab's. Two
halves keep the chat's records reading in the tab. Its read applies the chat's own carry
inside the chat's units, so it holds them however many of the chat's units are left. And
the sweep keeps ``a1`` while a slot that joins ``chat-x`` holds no ledger carry, reading
only the crew log tree. A slot named from a raw caller key (``cron-42`` from ``cron:42``)
is that key's own conversation and carries over its units.

Every record goes through ``session_ledger.record_update`` and every unit through the live
emitter, with the session key the dashboard's turn admission states. Unit ids are per
test, for the store header memo reason ``test_crew_log_slot_carry.py`` gives.
"""

from __future__ import annotations

import errno
import io
import json
import os
import time

import pytest
from crew_log_drain import assert_drained, settle

from kiro_crew import crew_log as lg
from kiro_crew import session_ledger
from kiro_crew.crew_log import CrewLog, eager, emit, projection
from kiro_crew.crew_log import session_tree_projection as stp
from kiro_crew.crew_log import store
from kiro_crew.session_ledger import _store_name
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

CHAT = "chat-x"
CHAT_KEY = "dashboard:chat-x"
#: What the fallback tab reads under ``chat-x``: the chat's goal and next step and both
#: of its events, then the tab's own.
EXPECTED = ("g-chat", "n2", ["e1", "e2", "e3"])
#: What the chat's own read shows.
CHAT_EXPECTED = ("g-chat", "n2", ["e1", "e2"])


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch):
    """Through the floor's own ``MonkeyPatch``, so a test's ``monkeypatch.undo()`` keeps it."""
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    yield


@pytest.fixture
def carrying(monkeypatch):
    """The live emitter with a session-key probe that maps nothing.

    The carry's fold runs inline, so a drain covers the opening, the carry and the closes.
    A test that needs a fold held back replaces ``_submit_carry_fold`` itself.
    """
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


def _view(state: dict) -> tuple:
    return state["goal"], state["next"], [event["text"] for event in state["events"]]


def _open(unit_id: str, slot: str, *, previous: str = "", key: str = CHAT_KEY, **kwargs) -> None:
    emit.on_session_opened(
        unit_id, agent="kirocrew", slot=slot, previous_sid=previous, session_key=key, **kwargs
    )
    assert_drained()


def _chat_reset_once(tag: str, *, records: bool = True) -> tuple[str, str]:
    """``chat-x`` records into ``a1``, moves to ``a2`` (its carry closes ``a1``), records again."""
    a1, a2 = f"{tag}-a1", f"{tag}-a2"
    _open(a1, CHAT)
    if records:
        session_ledger.record_update(CHAT, session_id=a1, goal="g-chat", event="e1")
        assert_drained()
    _open(a2, CHAT, previous=a1)
    if records:
        session_ledger.record_update(CHAT, session_id=a2, next_step="n2", event="e2")
        assert_drained()
    assert store.closed_for_good(store.unit_dir_for(lg.KIND_SESSION, a1))
    return a1, a2


def _tab_records(unit_id: str) -> None:
    session_ledger.record_update(CHAT, session_id=unit_id, event="e3")
    assert_drained()


def _read(live: str = "") -> tuple:
    projection.forget_slot_folds()
    return _view(session_ledger.read_state(CHAT, live))


def _carried(unit_id: str) -> list[dict]:
    path = lg.crew_log_root(lg.KIND_SESSION) / _store_name(unit_id) / "log.jsonl"
    entries = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    return [entry["data"] for entry in entries if entry.get("type") == "session/carried"]


def _ledger_carries(unit_id: str, slot: str) -> int:
    return sum(
        1 for data in _carried(unit_id) if data.get("fold") == "ledger" and data.get("slot") == slot
    )


def _settle_eager() -> None:
    # The eager folder holds a unit's non-sole lease while it folds a wake, and the
    # sweep's sole lease then reads as owned, so it settles first.
    assert eager.drain(timeout=FALLBACK_TIMEOUT_SECS), "the eager folder never settled"


def _sweep_now() -> tuple[int, int]:
    return store.sweep_expired(0, now=time.time() + 60)


def _sweep() -> tuple[int, int]:
    _settle_eager()
    return _sweep_now()


@pytest.mark.usefixtures("carrying")
def test_the_tab_carries_nothing_so_the_sweep_keeps_the_chats_older_unit_while_it_reads_it():
    """The rv8 recipe: the tab on its first unit, then on its next ones.

    The tab's ledger join reads the ``chat-x`` units, so no unit of the tab carries
    anything or closes anything, and the sweep keeps ``a1``, which holds a ledger record,
    while the tab reads it. The read under ``chat-x`` keeps the chat's goal and first
    event on every unit of the tab.
    """
    a1, _a2 = _chat_reset_once("first")
    tab, w1, w2, w3 = "workflow-first", "first-w1", "first-w2", "first-w3"
    _open(w1, tab)
    _tab_records(w1)

    assert _carried(w1) == []
    before = _read(w1)
    assert _sweep() == (0, 0)
    assert CrewLog.exists(lg.KIND_SESSION, a1)
    after = _read(w1)
    chat_after = _read()
    _open(w2, tab, previous=w1)
    after_its_carry = _read(w2)
    assert _carried(w2) == []
    assert not store.closed_for_good(store.unit_dir_for(lg.KIND_SESSION, w1))
    assert _sweep() == (0, 0)
    assert CrewLog.exists(lg.KIND_SESSION, a1)
    assert CrewLog.exists(lg.KIND_SESSION, w1)
    _open(w3, tab, previous=w2)
    after_the_next = _read(w3)

    assert before == EXPECTED
    assert after == EXPECTED
    assert after_its_carry == EXPECTED
    assert after_the_next == EXPECTED
    assert chat_after == CHAT_EXPECTED


@pytest.mark.usefixtures("carrying")
def test_the_sweep_keeps_the_chats_older_unit_once_the_tabs_held_fold_stands_down(monkeypatch):
    """The tab's read folds the chat's records from the chat's units, ``a1`` among them.

    The tab's fold is held back, the window between its opening and where its carry would
    land, and the sweep keeps ``a1``. Run, the fold stands down, so the next sweep keeps
    ``a1`` too.
    """
    a1, _a2 = _chat_reset_once("held")
    tab, w1 = "workflow-held", "held-w1"
    held: list = []
    monkeypatch.setattr(emit, "_submit_carry_fold", held.append)
    _open(w1, tab)
    _tab_records(w1)

    assert len(held) == 1
    assert _ledger_carries(w1, tab) == 0
    assert _sweep() == (0, 0)
    assert CrewLog.exists(lg.KIND_SESSION, a1)
    kept = _read(w1)
    held[0]()
    assert_drained()
    assert _ledger_carries(w1, tab) == 0
    assert _sweep() == (0, 0)
    after = _read(w1)

    assert kept == EXPECTED
    assert after == EXPECTED
    assert CrewLog.exists(lg.KIND_SESSION, a1)


@pytest.mark.usefixtures("carrying")
def test_the_sweep_keeps_the_link_between_a_kept_unit_and_the_unit_that_carries_it(monkeypatch):
    """``a2`` holds no record, but it is the chain between kept ``a1`` and carrying ``a3``,
    and a backward clock step stamped ``a3`` before ``a1``.

    Collected, ``a2`` would leave ``a3`` a chain root ordered before ``a1`` by the header
    clock, and the read would fold ``a1`` after the carry. The sweep keeps ``a2`` while
    ``a1`` stays, and keeps both once the tab's fold has stood down.
    """
    a1, a2, a3 = "link-a1", "link-a2", "link-a3"
    stamp = [1_700_000_000_030]
    # Through the store facade, which writes it into store_handle's binding, the one the
    # header writer reads.
    monkeypatch.setattr(store, "now_ms", lambda: stamp[0])  # flake-ok: fixed clock pin
    _open(a1, CHAT)
    session_ledger.record_update(CHAT, session_id=a1, goal="g-chat", event="e1")
    assert_drained()
    stamp[0] = 1_700_000_000_040
    _open(a2, CHAT, previous=a1)
    stamp[0] = 1_700_000_000_020
    _open(a3, CHAT, previous=a2)
    session_ledger.record_update(CHAT, session_id=a3, next_step="n2", event="e2")
    assert_drained()
    assert projection.units_in_succession(CHAT) == (a1, a2, a3), "the control: one chain"
    stamp[0] = 1_700_000_000_050
    tab, w1 = "workflow-link", "link-w1"
    held: list = []
    monkeypatch.setattr(emit, "_submit_carry_fold", held.append)
    _open(w1, tab)
    _tab_records(w1)

    assert _sweep() == (0, 0)
    assert CrewLog.exists(lg.KIND_SESSION, a1)
    assert CrewLog.exists(lg.KIND_SESSION, a2)
    held[0]()
    assert_drained()
    assert _ledger_carries(w1, tab) == 0
    assert _sweep() == (0, 0)
    assert CrewLog.exists(lg.KIND_SESSION, a1)
    assert CrewLog.exists(lg.KIND_SESSION, a2)


@pytest.mark.usefixtures("carrying")
def test_a_tab_that_joins_after_the_chats_older_unit_went_still_reads_its_records():
    """``a1`` went while nothing joined ``chat-x``; the chat's own carry in ``a2`` holds it.

    The tab's read applies that carry inside the ``chat-x`` units, so it keeps the chat's
    goal and first event, on the tab's first unit and on its next.
    """
    a1, _a2 = _chat_reset_once("late")
    assert _sweep() == (1, 0)
    assert not CrewLog.exists(lg.KIND_SESSION, a1)
    tab, w1, w2 = "workflow-late", "late-w1", "late-w2"
    _open(w1, tab)
    _tab_records(w1)
    tab_read = _read(w1)
    _open(w2, tab, previous=w1)
    after_its_carry = _read(w2)

    assert tab_read == EXPECTED
    assert after_its_carry == EXPECTED
    assert _read() == CHAT_EXPECTED


@pytest.mark.usefixtures("carrying")
def test_the_tabs_warm_and_resumed_ledger_reads_answer_what_the_joined_cold_fold_does(
    monkeypatch,
):
    """The leading run's own carry, applied by a warm cell, a savepoint and a cold fold alike.

    ``a1`` is gone, so only the chat's carry in ``a2`` holds its goal and first event. The
    tab's reads fold its units, answer from the cell, and continue it over a record. Then
    its fold's unit list is folded once cold, answered from the cell, and with the cells
    dropped resumed from the savepoint that pass wrote, folding no unit from its first
    record. Each answers what ``fold_joined_checkpoint`` folds cold over the same units,
    which a plain fold of the tab does not.
    """
    import threading

    from kiro_crew.crew_log import checkpoint as savepoints
    from kiro_crew.crew_log import projection_slot_memo as psm

    # Every pass earns a savepoint write, so the cold pass leaves one.
    monkeypatch.setattr(savepoints, "MIN_ADVANCE_ENTRIES", 2)
    a1, _a2 = _chat_reset_once("agree")
    assert _sweep() == (1, 0)
    assert not CrewLog.exists(lg.KIND_SESSION, a1)
    tab, w1 = "workflow-agree", "agree-w1"
    _open(w1, tab)
    _tab_records(w1)
    first = _read(w1)
    warm = _view(session_ledger.read_state(CHAT, w1))
    session_ledger.record_update(CHAT, session_id=w1, event="e5")
    assert_drained()
    continued = _view(session_ledger.read_state(CHAT, w1))
    units = session_ledger.crew_log_units(tab, w1, alias=CHAT)
    _settle_eager()
    # The e5 record's eager wake primes the tab's own one-unit list in the background, and
    # that prime and the joined reads above write the same ``ledger`` savepoint beside
    # ``w1``. Whichever lands last decides whether the pass below resumes or folds cold,
    # so the control drops it: the pass below folds cold, and ``resumed`` reads the
    # savepoint that pass wrote.
    handle = CrewLog.open(lg.KIND_SESSION, w1)
    savepoints.discard_slot(handle, ("ledger",))
    handle.release_ownership()
    colds: list = []
    real_cold = psm._fold_slot_cold
    here = threading.get_ident()

    def _counted(*args, **kwargs):
        if threading.get_ident() == here:
            colds.append((args[0], kwargs.get("slot")))
        return real_cold(*args, **kwargs)

    monkeypatch.setattr(psm, "_fold_slot_cold", _counted)

    def _fold() -> tuple:
        return _view(
            projection.projection_of(projection.fold_slot_warm("ledger", units, slot=tab)).value
        )

    projection.forget_slot_folds()
    cold = _fold()
    cell = _fold()
    projection.forget_slot_folds()
    resumed = _fold()
    joined = projection.fold_joined_checkpoint("ledger", units, slot=tab)
    plain = projection.fold_slot_checkpoint("ledger", units, slot=tab)

    assert colds == [
        ("ledger", tab)
    ], "the control: one cold pass, then the cell, then the savepoint"
    assert joined is not None
    assert first == warm == EXPECTED
    assert continued == cold == cell == resumed == ("g-chat", "n2", ["e1", "e2", "e3", "e5"])
    assert _view(projection.projection_of(joined).value) == resumed
    assert projection.projection_of(plain).value["goal"] != "g-chat"


@pytest.mark.usefixtures("carrying")
def test_an_older_unit_resumed_under_the_chats_key_joins_it_from_its_newest_opening():
    """A unit an older build opened states no key on line 2; its resume by this one does.

    The tab never opened a unit of its own in this build, so it holds no carry, and its
    resumed unit's newest opening is what says its read joins ``chat-x``.
    """
    a1, _a2 = _chat_reset_once("resumed")
    tab, w1 = "workflow-resumed", "resumed-w1"
    _open(w1, tab, key="")
    # A new gateway process re-attaches: caches gone, the file is all that is left.
    emit.reset_caches()
    _open(w1, tab, resumed=True)
    _tab_records(w1)

    assert store.unit_opened_session_key(lg.KIND_SESSION, w1) == ""
    assert _ledger_carries(w1, tab) == 0
    assert _sweep() == (0, 0)
    assert CrewLog.exists(lg.KIND_SESSION, a1)
    assert _read(w1) == EXPECTED


@pytest.mark.usefixtures("carrying")
def test_a_superseded_unit_with_no_ledger_record_goes_whoever_joins_it(monkeypatch):
    """No ledger read can lose anything from a unit that holds no ledger record."""
    a1, _a2 = _chat_reset_once("bare", records=False)
    held: list = []
    monkeypatch.setattr(emit, "_submit_carry_fold", held.append)
    _open("bare-w1", "workflow-bare")

    assert _sweep() == (1, 0)
    assert not CrewLog.exists(lg.KIND_SESSION, a1)


@pytest.mark.usefixtures("carrying")
def test_the_superseded_units_no_other_slot_joins_are_collected():
    """The chat's own key's ledger spelling is the chat, so nothing joins it."""
    a1, a2 = _chat_reset_once("alone")

    assert _sweep() == (1, 0)
    assert not CrewLog.exists(lg.KIND_SESSION, a1)
    assert CrewLog.exists(lg.KIND_SESSION, a2)
    assert _read() == CHAT_EXPECTED


@pytest.mark.usefixtures("carrying")
def test_a_raw_keys_own_older_unit_is_kept_while_the_slot_named_from_it_has_no_carry(
    monkeypatch,
):
    """The header half: ``cron-42`` is the tab the gateway names from ``cron:42``.

    Units headed with the raw key carried and closed their own older one, and the tab's
    unit states its own dashboard key, so only the header names the join. Until the tab's
    first carry lands, its read folds the raw key's units as they are, so the sweep keeps
    the closed one.
    """
    raw, tab = "cron:42", "cron-42"
    r1, r2, w1 = "raw-r1", "raw-r2", "raw-w1"
    _open(r1, raw, key=raw)
    session_ledger.record_update(raw, session_id=r1, goal="g-raw", event="r-event")
    assert_drained()
    _open(r2, raw, previous=r1, key=raw)
    assert store.closed_for_good(store.unit_dir_for(lg.KIND_SESSION, r1))
    held: list = []
    monkeypatch.setattr(emit, "_submit_carry_fold", held.append)
    _open(w1, tab, key=f"dashboard:{tab}")

    assert len(held) == 1
    assert _sweep() == (0, 0)
    assert CrewLog.exists(lg.KIND_SESSION, r1)
    projection.forget_slot_folds()
    assert _view(session_ledger.read_state(raw, w1)) == ("g-raw", "", ["r-event"])
    held[0]()
    assert_drained()
    assert _ledger_carries(w1, tab) == 1
    assert _sweep() == (1, 0)
    projection.forget_slot_folds()
    assert _view(session_ledger.read_state(raw, w1)) == ("g-raw", "", ["r-event"])


@pytest.mark.usefixtures("carrying")
@pytest.mark.parametrize("fault", ["listing-raises", "scan-raises", "close-unseen"])
def test_joins_that_cannot_be_read_keep_the_unit(monkeypatch, fault):
    a1, _a2 = _chat_reset_once(f"fault-{fault}")
    held: list = []
    monkeypatch.setattr(emit, "_submit_carry_fold", held.append)
    _open(f"fault-{fault}-w1", f"workflow-fault-{fault}")
    from kiro_crew.crew_log import retention_joins

    def _raise(*_args, **_kwargs):
        raise OSError("cannot be read")

    with pytest.MonkeyPatch.context() as patch:
        if fault == "listing-raises":
            patch.setattr(store, "session_units_by_slot", _raise)
        elif fault == "scan-raises":
            patch.setattr(retention_joins, "_holds", _raise)
        else:
            # The second read of the unit's close sees none; the join check still runs.
            patch.setattr(store, "_newest_close", lambda _directory: None)
        swept = _sweep()

    assert swept == (0, 0)
    assert CrewLog.exists(lg.KIND_SESSION, a1)


@pytest.mark.usefixtures("carrying")
def test_a_joiners_opening_that_does_not_read_keeps_the_unit(monkeypatch):
    """A joiner's line 2 that fails to read is no "nothing landed": the chat's unit stays."""
    a1, _a2 = _chat_reset_once("unread")
    held: list = []
    monkeypatch.setattr(emit, "_submit_carry_fold", held.append)
    tab, w1 = "workflow-unread", "unread-w1"
    _open(w1, tab)
    _tab_records(w1)
    assert _ledger_carries(w1, tab) == 0
    _settle_eager()
    read_head = store.read_head
    hits: list = []

    def _fails_for_the_joiner(segment, *args, **kwargs):
        if segment.parent.name == _store_name(w1):
            hits.append(segment)
            raise OSError(errno.EMFILE, "too many open files")
        return read_head(segment, *args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(store, "read_head", _fails_for_the_joiner)
        swept = _sweep_now()

    assert hits
    assert swept == (0, 0)
    assert CrewLog.exists(lg.KIND_SESSION, a1)
    assert _sweep() == (0, 0)
    held[0]()
    assert_drained()
    assert _sweep() == (0, 0)
    assert _read(w1) == EXPECTED


@pytest.mark.usefixtures("carrying")
@pytest.mark.parametrize("fault", ["lstat", "iterdir", "header-read"])
def test_a_joiner_whose_directory_does_not_read_keeps_the_unit(monkeypatch, fault):
    """A joiner the slot listing cannot read is not left out of it: the chat's unit stays.

    The joiner's header does not prove because its directory or its line 1 will not read,
    which says nothing about whose unit it is, so the strict listing refuses and the sweep
    keeps every candidate. Each fault fails os or file calls on the joiner alone: its
    directory listing, its line 1 with its ``lstat``, or its line 1 alone, which the
    listing then reads again before it may leave the joiner out.
    """
    a1, _a2 = _chat_reset_once(f"dark-{fault}")
    held: list = []
    monkeypatch.setattr(emit, "_submit_carry_fold", held.append)
    tab, w1 = f"workflow-dark-{fault}", f"dark-{fault}-w1"
    _open(w1, tab)
    _tab_records(w1)
    assert _ledger_carries(w1, tab) == 0
    _settle_eager()
    joiner = _store_name(w1)
    hits: list = []

    def _failing(call, real, is_joiner):
        def _call(*args, **kwargs):
            try:
                named = os.fspath(args[0]) if args else None
            except TypeError:
                named = None
            if isinstance(named, str) and is_joiner(named):
                hits.append(call)
                raise OSError(errno.EIO, "input/output error")
            return real(*args, **kwargs)

        return _call

    def _the_directory(path: str) -> bool:
        return os.path.basename(path.rstrip("/\\")) == joiner

    def _a_segment(path: str) -> bool:
        return os.path.basename(os.path.dirname(path)) == joiner

    with pytest.MonkeyPatch.context() as patch:
        # A cold listing, so the joiner's header is read under the fault.
        patch.setattr(store, "_slot_index", None)
        patch.setattr(store, "_PROVED_ROWS", [None])
        patch.setattr(store, "_SLOT_INDEX_TRUST", [None])
        if fault == "iterdir":
            patch.setattr(os, "listdir", _failing("iterdir", os.listdir, _the_directory))
            patch.setattr(os, "scandir", _failing("iterdir", os.scandir, _the_directory))
        else:
            patch.setattr("builtins.open", _failing("open", open, _a_segment))
        if fault == "lstat":
            patch.setattr(os, "lstat", _failing("lstat", os.lstat, _the_directory))
        swept = _sweep_now()

    assert {"lstat": "lstat", "iterdir": "iterdir", "header-read": "open"}[fault] in hits
    assert swept == (0, 0)
    assert CrewLog.exists(lg.KIND_SESSION, a1)
    held[0]()
    assert_drained()
    assert _sweep() == (0, 0)
    assert _read(w1) == EXPECTED


@pytest.mark.usefixtures("carrying")
@pytest.mark.parametrize("stray", ["another-units-id", "not-json"])
def test_a_unit_whose_header_cannot_be_proved_does_not_hold_the_others_back(stray):
    """No spelling's listing names such a unit, so no ledger read folds it."""
    import shutil

    a1, a2 = _chat_reset_once(f"stray-{stray}")
    root = lg.crew_log_root(lg.KIND_SESSION)
    # The eager folder writes a2's slot savepoints through a tmp file and a rename, so a
    # copy taken while it folds can list a tmp file that is gone by the time it is read.
    _settle_eager()
    shutil.copytree(root / _store_name(a2), root / "stray-copy-of-a2")
    if stray == "not-json":
        segment = root / "stray-copy-of-a2" / "log.jsonl"
        _header, rest = segment.read_bytes().split(b"\n", 1)
        segment.write_bytes(b"{not json\n" + rest)
    with pytest.raises(lg.CrewLogError):
        store.session_units_by_slot(strict=True)

    assert _sweep() == (1, 0)
    assert not CrewLog.exists(lg.KIND_SESSION, a1)
    assert (root / "stray-copy-of-a2").is_dir()


@pytest.mark.usefixtures("carrying")
def test_the_join_check_reads_no_file_outside_the_log_tree(monkeypatch):
    """Like the rest of the sweep: nothing an agent can write keeps or drops a unit."""
    a1, _a2 = _chat_reset_once("tree")
    held: list = []
    monkeypatch.setattr(emit, "_submit_carry_fold", held.append)
    _open("tree-w1", "workflow-tree")
    _tab_records("tree-w1")
    from kiro_crew.crew_log import projection_kernel, retention_joins  # noqa: F401

    root = lg.crew_log_root(lg.KIND_SESSION).resolve()
    opened: list[str] = []
    real_open = io.open

    def _record_open(file, *args, **kwargs):
        opened.append(os.path.realpath(str(file)))
        return real_open(file, *args, **kwargs)

    _settle_eager()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(io, "open", _record_open)
        patch.setattr("builtins.open", _record_open)
        swept = _sweep_now()

    assert swept == (0, 0)
    assert CrewLog.exists(lg.KIND_SESSION, a1)
    assert opened, "the join check read nothing -- the scan went blind"
    strays = [path for path in opened if not path.startswith(str(root))]
    assert strays == [], f"the join check read outside the crew log tree: {strays}"


def test_a_join_carries_nothing_when_a_later_spelling_holds_its_own_carry():
    """Only the leading spelling's own carry can replace the state exactly.

    The tab joins two spellings, ``chat-a`` first, and ``chat-b``'s unit carries
    ``chat-b``'s ledger. Replacing the state there would drop ``chat-a``'s record, so the
    joined fold answers ``None`` and the carry stands down. With ``chat-b`` alone it applies.
    """

    def _unit(unit_id: str, slot: str) -> CrewLog:
        log = CrewLog.create(lg.KIND_SESSION, unit_id, owner="default", agent="kirocrew", slot=slot)
        opened = {
            "agent": "kirocrew",
            "slot": slot,
            "model": "",
            "cwd": "",
            "owner": "default",
            "resumed": False,
        }
        log.append("session/opened", opened, src="gateway")
        return log

    first = _unit("join-a1", "chat-a")
    first.append(
        "ledger/recorded",
        {
            "slot": "chat-a",
            "goal": "from a",
            "phase": "design",
            "event": "a-event",
            "event_kind": "phase",
        },
        src="gateway",
    )
    carried = projection.fold_slot_checkpoint("ledger", (), slot="chat-b").state
    second = _unit("join-b2", "chat-b")
    second.append(
        "session/carried",
        {
            "fold": "ledger",
            "slot": "chat-b",
            "version": projection.fold_state_version("ledger"),
            "state": json.dumps({**carried, "goal": "carried for b"}),
        },
        src="gateway",
    )
    own = _unit("join-t1", "workflow-join")
    del first, second, own

    both = projection.fold_joined_checkpoint(
        "ledger", ("join-a1", "join-b2", "join-t1"), slot="workflow-join"
    )
    alone = projection.fold_joined_checkpoint(
        "ledger", ("join-b2", "join-t1"), slot="workflow-join"
    )
    plain = projection.fold_slot_checkpoint("ledger", ("join-b2", "join-t1"), slot="workflow-join")

    assert both is None
    assert alone is not None
    assert projection.projection_of(alone).value["goal"] == "carried for b"
    assert projection.projection_of(plain).value["goal"] != "carried for b"


@pytest.mark.usefixtures("carrying")
def test_a_chain_root_whose_removal_reorders_the_units_that_stay_is_kept(monkeypatch):
    """Two chains in one slot, ``a1 -> a2`` and ``b1`` (its predecessor link never
    written), stamped 10, 30, 20 by a backward clock step.

    ``b1`` carries over ``(a1, a2, b1)`` and closes ``a1``; a key still maps ``a2``, so it
    stays open. ``a1`` is a root, so no within-chain check holds it, but collecting it
    makes ``a2`` a root stamped 30: the succession becomes ``(b1, a2)``, and a cold read
    applies ``b1``'s carry, then replays ``a2`` over it. ``a1`` stays while that is so.
    """
    a1, a2, b1 = "roots-a1", "roots-a2", "roots-b1"
    stamp = [1_700_000_000_010]
    # Through the store facade, which writes it into store_handle's binding, the one the
    # header writer reads.
    monkeypatch.setattr(store, "now_ms", lambda: stamp[0])  # flake-ok: fixed clock pin
    emit.set_session_key_probe(
        lambda session_id: "dashboard:elsewhere" if session_id == a2 else None
    )
    _open(a1, CHAT)
    session_ledger.record_update(CHAT, session_id=a1, goal="g-a1", event="e1")
    assert_drained()
    stamp[0] = 1_700_000_000_030
    _open(a2, CHAT, previous=a1)
    session_ledger.record_update(CHAT, session_id=a2, goal="g-a2", event="e2")
    assert_drained()
    stamp[0] = 1_700_000_000_020
    _open(b1, CHAT)
    session_ledger.record_update(CHAT, session_id=b1, goal="g-b1", event="e3")
    assert_drained()
    order = projection.units_in_succession(CHAT)
    assert order == (a1, a2, b1), "the control: two chains, a1's root stamped first"
    assert _ledger_carries(b1, CHAT) == 1, "the control: b1 carried the slot"
    assert store.closed_for_good(store.unit_dir_for(lg.KIND_SESSION, a1))
    assert not store.closed_for_good(store.unit_dir_for(lg.KIND_SESSION, a2))

    # Any moment after every close: a constant rather than a clock read.
    _settle_eager()
    store.sweep_expired(0, now=4_000_000_000.0)
    projection.forget_slot_folds()

    assert projection.units_in_succession(CHAT) == order, "a2 now folds after b1's carry"
    assert CrewLog.exists(lg.KIND_SESSION, a1)


#: One more superseded unit than the 64 links the joins once followed before keeping.
_LONG_CHAIN = 66


@pytest.mark.parametrize("listing", ["oldest-first", "newest-first"])
def test_one_pass_collects_a_long_superseded_chain_down_to_its_newest_unit(monkeypatch, listing):
    """``chat-x`` moved on 65 times: every older unit is closed ``superseded``, past the window.

    One ``previous_sid`` chain, written through the store. Nothing joins ``chat-x``, so no
    unit has a reason to stay, and one pass collects all of them whatever order the
    directory lists them in, and the newest unit's read is unchanged.
    """
    from pathlib import Path

    from kiro_crew.crew_log import store_retention

    base_ms = 1_700_000_000_000
    stamp = [base_ms]
    # Through the store facade, which writes it into store_handle's binding, the one the
    # header and entry writers read.
    monkeypatch.setattr(store, "now_ms", lambda: stamp[0])  # flake-ok: fixed clock pin
    units = [f"long-{index:02d}" for index in range(_LONG_CHAIN)]
    for index, unit in enumerate(units):
        stamp[0] = base_ms + index * 1000
        log = CrewLog.create(lg.KIND_SESSION, unit, owner="default", agent="kirocrew", slot=CHAT)
        opened = {"agent": "kirocrew", "slot": CHAT, "model": "", "cwd": "", "owner": "default"}
        opened.update(resumed=False, session_key=CHAT_KEY)
        if index:
            opened["previous"] = {"sid": units[index - 1]}
        log.append("session/opened", opened, src="gateway")
        if unit == units[-1]:
            record = {"slot": CHAT, "goal": "g-chat", "event": "e2", "event_kind": "phase"}
            log.append("ledger/recorded", {**record, "phase": "design"}, src="gateway")
        else:
            log.append("session/closed", {"reason": "superseded"}, src="gateway")
        del log
    assert all(
        store.closed_for_good(store.unit_dir_for(lg.KIND_SESSION, unit)) for unit in units[:-1]
    ), "the control: every older unit is closed for good"
    assert store.unit_opened_previous(lg.KIND_SESSION, units[-1]) == units[-2]
    before = _read()

    root = lg.crew_log_root(lg.KIND_SESSION)
    ordered = [root / _store_name(unit) for unit in units]
    if listing == "newest-first":
        ordered.reverse()

    class _ListedRoot(type(root)):
        """The session root, listing the chain's units in the chosen order first."""

        def with_segments(self, *segments):
            # Paths under it are plain, so only the root's own listing is reordered.
            return Path(*segments)

        def iterdir(self):
            rest = [child for child in Path(self).iterdir() if child not in ordered]
            return iter([child for child in ordered if child.exists()] + rest)

    listed_root = _ListedRoot(root)
    real_root = store._checked_crew_log_root
    # Through the store facade: every owner binds the name, so the facade patches each.
    monkeypatch.setattr(
        store,
        "_checked_crew_log_root",
        lambda kind: listed_root if kind == lg.KIND_SESSION else real_root(kind),
    )
    assert (
        list(store_retention._checked_crew_log_root(lg.KIND_SESSION).iterdir())[: len(ordered)]
        == ordered
    ), "the control: the sweep lists the chain in the chosen order"
    swept = store.sweep_expired(30, now=base_ms / 1000 + 31 * 86400)

    assert [unit for unit in units if CrewLog.exists(lg.KIND_SESSION, unit)] == units[-1:]
    assert swept == (_LONG_CHAIN - 1, 0)
    assert before == ("g-chat", "", ["e2"])
    assert _read() == before
