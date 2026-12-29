"""``ctx.chat_slots.append_log_entry`` and ``read_log``: an app's own crew log entries.

A former built-in kept its worker's record as entries it appended to the worker's
session crew log by private name (App Kit seam level 30). What these tests pin is that
the seam is keyed by the app's own name and reaches nothing else: an append lands only
in the session log of a live slot the app owns that runs on its own session, under the
app's own type namespace and signed with its name; a read hands back only those entries,
never a turn's and never another app's; every refusal of a slot that is not the app's
writes one SEL denial row; and an append is bounded to one log line and a per-app byte
budget.
"""

from __future__ import annotations

import asyncio
import itertools
from types import SimpleNamespace
from typing import Any

import pytest
from crew_log_type_helpers import minimal_data

from kiro_crew import crew_log as lg
from kiro_crew.apps import chat_slot_crew_log as seam
from kiro_crew.apps.chat_slot_sdk import ChatSlotRefused, ChatSlotSDK
from kiro_crew.crew_log import CrewLog
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.crew_log import projection as crew_log
from kiro_crew.crew_log import store as crew_log_store
from kiro_crew.dashboard.slot_ownership import APP_ISOLATION_SOURCE

APP = "slot-probe"
KEY = f"{APP}-crew-1"
UNIT = "acp-crew-1"
LATER_UNIT = "acp-crew-2"
#: Names a hang only; every awaited call here finishes on its own signal.
_BOUND = 30.0


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch):
    """Own data home, crew log on, a fresh budget, and no writer state between tests."""
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _floor_monkeypatch.setenv("KIROCREW_CREW_LOG", "1")
    crew_log_emit.reset_caches()
    crew_log.forget_slot_folds()
    seam.reset_budgets_for_tests()
    yield
    crew_log_emit.reset_caches()
    crew_log.forget_slot_folds()
    seam.reset_budgets_for_tests()


@pytest.fixture
def log(monkeypatch):
    """Every SEL row the host's isolation writer records."""
    rows: list[dict[str, Any]] = []
    recorder = SimpleNamespace(log_api_access=lambda **row: rows.append(row))
    monkeypatch.setattr("kiro_crew.dashboard.slot_ownership.sel", lambda: recorder)
    return rows


def _denials(rows: list[dict[str, Any]]) -> list[tuple[str, str, str, str]]:
    return [
        (row["caller"], row["operation"], row.get("source", ""), row.get("error", ""))
        for row in rows
        if row.get("outcome") == "denied"
    ]


class _Slot:
    def __init__(self, key: str = KEY, app: str | None = APP, *, linked: str = "") -> None:
        self.key = key
        if app is not None:
            self._app = app
        self.linked_session_key = linked


class _Sessions:
    """The session registry: the slot's own session key serves *unit*."""

    def __init__(self, unit: str = UNIT) -> None:
        self.unit = unit

    def get_provider(self, session_key: str) -> Any:
        if not self.unit or session_key != f"dashboard:{KEY}":
            return None
        return SimpleNamespace(session_id=self.unit)


class _Saved:
    def __init__(self, meta: dict[str, Any] | None) -> None:
        self.meta = meta

    def get_metadata(self, _history_key: str) -> dict[str, Any] | None:
        return self.meta


class _State:
    def __init__(self, *slots: _Slot, unit: str = UNIT, saved: dict[str, Any] | None = None):
        self._slots = {slot.key: slot for slot in slots}
        self.sessions = _Sessions(unit)
        self.conversation_log = _Saved(saved)

    def get_slot(self, key: str) -> _Slot | None:
        return self._slots.get(key)


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, _BOUND))


def _unit(unit: str = UNIT, *, slot: str = KEY, entries: tuple[tuple[str, str], ...] = ()) -> None:
    """Create one session crew log headed by *slot*, append *entries*, release its lease."""
    handle = CrewLog.create(lg.KIND_SESSION, unit, owner="owner", agent="kirocrew", slot=slot)
    try:
        for entry_type, src in entries:
            data = minimal_data("session", entry_type) if src == "gateway" else {"n": 0}
            handle.append(entry_type, data, src=src, ignorable=src != "gateway")
    finally:
        handle.release_ownership()


def _raw(unit: str = UNIT) -> list[Any]:
    crew_log_emit.reset_caches()
    handle = CrewLog.open(lg.KIND_SESSION, unit)
    try:
        return list(handle.iter_from(1))
    finally:
        handle.release_ownership()


def _append(state: _State, data: dict[str, Any], *, action: str = "recorded", key: str = KEY):
    return _run(ChatSlotSDK(APP).append_log_entry(state, key, action, data))


def _read(state: _State, **kwargs: Any) -> seam.SlotLogRead:
    return _run(ChatSlotSDK(APP).read_log(state, KEY, **kwargs))


# ── append ──────────────────────────────────────────────────────────────────


def test_an_append_lands_under_the_apps_own_namespace_signed_with_its_name(log):
    _unit()
    done = _append(_State(_Slot()), {"item": 7, "phase": "claimed"})
    assert done.landed is True and done.entry is not None
    assert (done.entry.action, done.entry.data, done.entry.unit) == (
        "recorded",
        {"item": 7, "phase": "claimed"},
        UNIT,
    )
    [entry] = _raw()
    assert (entry.type, entry.src, entry.ignorable) == (f"app:{APP}/recorded", f"app:{APP}", True)
    assert (entry.seq, entry.time, entry.data) == (done.entry.seq, done.entry.time, done.entry.data)
    assert _denials(log) == []


def test_the_entry_is_the_callers_data_as_it_stood_at_the_call():
    _unit()
    data: dict[str, Any] = {"labels": ["a"]}
    done = _append(_State(_Slot()), data)
    data["labels"].append("changed after the call")
    assert done.entry is not None and done.entry.data == {"labels": ["a"]}
    assert _raw()[0].data == {"labels": ["a"]}


def test_a_credential_in_the_data_is_redacted_before_it_rests_in_the_log():
    from kiro_crew.testing.synthetic_credentials import github_classic

    _unit()
    token = github_classic(seed=34)
    data = {"note": f"use {token}", "nested": {"items": [{"k": token}]}, token: 1, "n": 2}
    done = _append(_State(_Slot()), data)
    [entry] = _raw()
    assert done.entry is not None and done.entry.data == entry.data
    assert token not in repr(entry.data)
    assert entry.data["n"] == 2 and set(entry.data) - {"note", "nested", "n"}
    assert entry.data == crew_log_emit._safe_work_value(data)


def test_data_nested_deeper_than_the_redaction_walk_is_refused():
    _unit()
    data: dict[str, Any] = {"n": 1}
    for _ in range(40):
        data = {"d": data}
    with pytest.raises(ValueError, match="redacted"):
        _append(_State(_Slot()), data)
    assert _raw() == []


@pytest.mark.parametrize(
    ("slot", "reason"),
    [
        pytest.param(_Slot(app=f"{APP}-tools"), "app does not own this slot", id="another-app"),
        pytest.param(_Slot(app=None), "app cannot access unscoped slots", id="a-persons-chat"),
    ],
)
def test_an_append_to_a_slot_the_app_does_not_own_is_refused_and_audited(log, slot, reason):
    _unit()
    with pytest.raises(ChatSlotRefused):
        _append(_State(slot), {"n": 1})
    assert _raw() == []
    assert _denials(log) == [(APP, seam.APPEND_OPERATION, APP_ISOLATION_SOURCE, reason)]


def test_a_key_outside_the_apps_prefix_is_refused_and_audited(log):
    with pytest.raises(ChatSlotRefused):
        _append(_State(_Slot("chat-1-1")), {"n": 1}, key="chat-1-1")
    assert _denials(log) == [
        (APP, seam.APPEND_OPERATION, APP_ISOLATION_SOURCE, "app does not own this slot")
    ]


def test_an_append_to_a_slot_on_a_channel_threads_session_is_refused_and_audited(log):
    _unit()
    with pytest.raises(ChatSlotRefused):
        _append(_State(_Slot(linked="slack:1712793600.123")), {"n": 1})
    assert _raw() == []
    assert _denials(log) == [
        (APP, seam.APPEND_OPERATION, APP_ISOLATION_SOURCE, seam.FOREIGN_SESSION_DENIED)
    ]


def test_an_append_into_a_log_headed_by_another_slot_is_refused_and_audited(log):
    _unit(slot=f"{APP}-crew-other")
    with pytest.raises(ChatSlotRefused):
        _append(_State(_Slot()), {"n": 1})
    assert _raw() == []
    assert _denials(log) == [
        (APP, seam.APPEND_OPERATION, APP_ISOLATION_SOURCE, seam.FOREIGN_LOG_DENIED)
    ]


def test_an_append_with_no_live_slot_reaches_another_apps_saved_one_never(log):
    _unit()
    with pytest.raises(ChatSlotRefused):
        _append(_State(saved={"app": f"{APP}-tools"}), {"n": 1})
    assert _denials(log) == [
        (APP, seam.APPEND_OPERATION, APP_ISOLATION_SOURCE, "app does not own this slot")
    ]
    with pytest.raises(seam.ChatSlotLogError) as exc:
        _append(_State(saved={"app": APP}), {"n": 1})
    assert exc.value.code == seam.CODE_UNAVAILABLE
    assert _raw() == []


def test_an_append_with_no_live_session_or_no_log_is_unavailable(log):
    with pytest.raises(seam.ChatSlotLogError) as exc:
        _append(_State(_Slot(), unit=""), {"n": 1})
    assert exc.value.code == seam.CODE_UNAVAILABLE
    with pytest.raises(seam.ChatSlotLogError) as exc:
        _append(_State(_Slot()), {"n": 1})
    assert exc.value.code == seam.CODE_UNAVAILABLE
    assert _denials(log) == []


def test_an_append_with_the_crew_log_off_is_unavailable(_floor_monkeypatch):
    _unit()
    _floor_monkeypatch.setenv("KIROCREW_CREW_LOG", "0")
    crew_log_emit.reset_caches()
    with pytest.raises(seam.ChatSlotLogError) as exc:
        _append(_State(_Slot()), {"n": 1})
    assert exc.value.code == seam.CODE_UNAVAILABLE
    _floor_monkeypatch.setenv("KIROCREW_CREW_LOG", "1")
    assert _raw() == []


@pytest.mark.parametrize("action", ["", "a/b", "a\n", "x" * (seam.ACTION_MAX_CHARS + 1), 3])
def test_an_action_that_is_not_a_short_plain_name_is_refused(action):
    _unit()
    with pytest.raises(ValueError):
        _append(_State(_Slot()), {"n": 1}, action=action)


@pytest.mark.parametrize("data", [["not", "an", "object"], {"x": float("nan")}, {"x": object()}])
def test_data_that_is_not_a_finite_json_object_is_refused(data):
    _unit()
    with pytest.raises(ValueError):
        _append(_State(_Slot()), data)
    assert _raw() == []


def test_an_entry_over_one_log_line_is_refused_whole_and_charges_nothing():
    _unit()
    big = {"text": "x" * lg.MAX_ENTRY_BYTES}
    with pytest.raises(seam.ChatSlotLogError) as exc:
        _append(_State(_Slot()), big)
    assert exc.value.code == seam.CODE_TOO_LARGE
    assert _raw() == []
    assert seam._take_budget(APP, seam.APPEND_BURST_BYTES) == 0.0


def test_an_apps_appends_draw_on_one_byte_budget_that_refills(log, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(seam, "_clock", lambda: now[0])
    monkeypatch.setattr(seam, "APPEND_BURST_BYTES", 2 * seam.APPEND_MIN_CHARGE_BYTES)
    _unit()
    state = _State(_Slot())
    assert _append(state, {"n": 1}).landed and _append(state, {"n": 2}).landed
    with pytest.raises(seam.ChatSlotLogError) as exc:
        _append(state, {"n": 3})
    assert exc.value.code == seam.CODE_RATE_LIMITED
    assert exc.value.retry_after == pytest.approx(
        seam.APPEND_MIN_CHARGE_BYTES / seam.APPEND_REFILL_BYTES_PER_SECOND
    )
    assert _denials(log) == [(APP, seam.APPEND_OPERATION, APP_ISOLATION_SOURCE, seam.BUDGET_DENIED)]
    now[0] += exc.value.retry_after
    assert _append(state, {"n": 3}).landed
    assert [entry.data["n"] for entry in _raw()] == [1, 2, 3]


# ── read ────────────────────────────────────────────────────────────────────


def test_a_read_returns_only_the_apps_own_entries_never_a_turns_or_another_apps(log):
    _unit(
        entries=(
            ("turn/started", "gateway"),
            (f"app:{APP}-tools/recorded", f"app:{APP}-tools"),
            ("app:other/recorded", "app:other"),
        )
    )
    state = _State(_Slot())
    _append(state, {"n": 1})
    _append(state, {"n": 2}, action="noted")
    read = _read(state)
    assert [(e.action, e.data) for e in read.entries] == [
        ("recorded", {"n": 1}),
        ("noted", {"n": 2}),
    ]
    assert (read.restarted, read.complete) == (True, True)
    assert _denials(log) == []


def test_a_read_joins_the_slots_units_oldest_first_and_no_other_slots():
    _unit(UNIT, entries=((f"app:{APP}/recorded", f"app:{APP}"),))
    _unit(LATER_UNIT, entries=((f"app:{APP}/recorded", f"app:{APP}"),))
    _unit("acp-elsewhere", slot=f"{APP}-crew-2", entries=((f"app:{APP}/recorded", f"app:{APP}"),))
    read = _read(_State(_Slot(), unit=LATER_UNIT))
    assert [entry.unit for entry in read.entries] == [UNIT, LATER_UNIT]


def test_a_cursor_continues_with_only_what_landed_since():
    _unit()
    state = _State(_Slot())
    _append(state, {"n": 1})
    first = _read(state)
    _append(state, {"n": 2})
    second = _read(state, since=first.cursor)
    assert [entry.data for entry in second.entries] == [{"n": 2}]
    assert second.restarted is False
    third = _read(state, since=second.cursor)
    assert (third.entries, third.restarted) == ((), False)


def test_a_cursor_that_cannot_continue_in_order_starts_the_read_over():
    """An older unit gaining one of the app's entries after the live unit already gave
    one cannot be handed out after it: the read starts over, oldest unit first, and
    says so."""
    _unit(UNIT)
    _unit(LATER_UNIT)
    state = _State(_Slot(), unit=LATER_UNIT)
    _append(state, {"n": 2})
    first = _read(state)
    assert [e.data for e in first.entries] == [{"n": 2}]
    handle = CrewLog.open(lg.KIND_SESSION, UNIT)
    try:
        handle.append(f"app:{APP}/recorded", {"n": 1}, src=f"app:{APP}", ignorable=True)
    finally:
        handle.release_ownership()
    again = _read(state, since=first.cursor)
    assert again.restarted is True
    assert [(e.unit, e.data) for e in again.entries] == [(UNIT, {"n": 1}), (LATER_UNIT, {"n": 2})]


def test_a_limited_read_says_it_is_incomplete_and_its_cursor_goes_on():
    _unit()
    state = _State(_Slot())
    for n in range(3):
        _append(state, {"n": n})
    page = _read(state, limit=2)
    assert ([e.data["n"] for e in page.entries], page.complete) == ([0, 1], False)
    rest = _read(state, since=page.cursor)
    assert ([e.data["n"] for e in rest.entries], rest.complete, rest.restarted) == (
        [2],
        True,
        False,
    )


def test_a_saved_slot_of_the_app_is_read_with_no_live_slot():
    _unit(entries=((f"app:{APP}/recorded", f"app:{APP}"),))
    read = _read(_State(saved={"app": APP}))
    assert [entry.data for entry in read.entries] == [{"n": 0}]


@pytest.mark.parametrize(
    ("state", "reason"),
    [
        pytest.param(
            lambda: _State(_Slot(app=f"{APP}-tools")), "app does not own this slot", id="live-other"
        ),
        pytest.param(
            lambda: _State(_Slot(app=None)), "app cannot access unscoped slots", id="live-person"
        ),
        pytest.param(
            lambda: _State(saved={"app": f"{APP}-tools"}),
            "app does not own this slot",
            id="saved-other",
        ),
        pytest.param(
            lambda: _State(saved={"title": "x"}),
            "app cannot access unscoped slots",
            id="saved-person",
        ),
        pytest.param(lambda: _State(saved=None), seam._NOTHING_SAVED, id="nothing-saved"),
    ],
)
def test_a_read_of_a_slot_the_app_does_not_own_is_refused_and_audited(log, state, reason):
    _unit(entries=((f"app:{APP}/recorded", f"app:{APP}"),))
    with pytest.raises(ChatSlotRefused):
        _read(state())
    assert _denials(log) == [(APP, seam.READ_OPERATION, APP_ISOLATION_SOURCE, reason)]


def test_a_cursor_from_another_slot_is_refused():
    _unit()
    state = _State(_Slot())
    foreign = seam.SlotLogCursor(app=APP, key=f"{APP}-crew-2")
    with pytest.raises(ValueError):
        _read(state, since=foreign)
    with pytest.raises(ValueError):
        _read(state, limit=seam.READ_LIMIT + 1)


def test_a_listing_that_cannot_be_made_is_refused_rather_than_read_as_empty(monkeypatch):
    _unit(entries=((f"app:{APP}/recorded", f"app:{APP}"),))

    def _fails(*_args: Any, **_kwargs: Any) -> tuple[str, ...]:
        raise OSError("scan refused")

    monkeypatch.setattr("kiro_crew.session_ledger.crew_log_units", _fails)
    with pytest.raises(seam.ChatSlotLogError) as exc:
        _read(_State(_Slot()))
    assert exc.value.code == seam.CODE_UNREADABLE


# ── what the writer and the store answer ────────────────────────────────────


class _StubWriter:
    """A writer whose ``submit`` either rejects the job at its ceiling or never runs it."""

    def __init__(self, *, accepts: bool) -> None:
        self.accepts = accepts

    def submit(self, _session_id: str, _job: Any) -> bool:
        return self.accepts


def test_an_append_the_writer_never_started_is_not_claimed_as_landed(monkeypatch):
    """Not started within the wait, the append is abandoned so it cannot land later, and
    the answer claims nothing."""
    _unit()
    monkeypatch.setattr(crew_log_emit, "_writer", lambda: _StubWriter(accepts=True))
    monkeypatch.setattr(seam, "APPEND_FLUSH_SECONDS", 0)  # flake-ok: the stub never runs the job
    done = _append(_State(_Slot()), {"n": 1})
    assert (done.landed, done.entry) == (False, None)


def test_an_append_the_writer_refused_is_not_recorded_and_refunded(monkeypatch):
    """The buffer ceiling rejecting THIS submission is the writer's own refusal of it."""
    _unit()
    monkeypatch.setattr(crew_log_emit, "_writer", lambda: _StubWriter(accepts=False))
    with pytest.raises(seam.ChatSlotLogError) as exc:
        _append(_State(_Slot()), {"n": 1})
    assert exc.value.code == seam.CODE_NOT_RECORDED
    assert seam._take_budget(APP, seam.APPEND_BURST_BYTES) == 0.0
    assert _raw() == []


def test_a_refused_append_is_never_acknowledged_by_an_equal_earlier_entry(monkeypatch):
    """MUTATION-SENSITIVE: the log already holds an entry with this exact content, so an
    append acknowledged by finding its content would call a refused submission landed."""
    _unit()
    state = _State(_Slot())
    assert _append(state, {"n": 1}).landed
    monkeypatch.setattr(crew_log_emit, "_writer", lambda: _StubWriter(accepts=False))
    with pytest.raises(seam.ChatSlotLogError) as exc:
        _append(state, {"n": 1})
    assert exc.value.code == seam.CODE_NOT_RECORDED
    assert [entry.data for entry in _raw()] == [{"n": 1}]


def test_an_append_whose_completion_has_no_entry_and_no_refusal_claims_nothing(monkeypatch):
    """The job ran with no log to append to and the writer counted no refusal, so the
    completion proves neither outcome."""
    _unit()
    monkeypatch.setattr(crew_log_emit, "_handle", lambda _session_id: None)
    done = _append(_State(_Slot()), {"n": 1})
    assert (done.landed, done.entry) == (False, None)


def test_a_log_that_cannot_be_read_is_refused_rather_than_read_as_empty(monkeypatch):
    _unit(entries=((f"app:{APP}/recorded", f"app:{APP}"),))

    def _damaged(_unit_id: str) -> Any:
        raise lg.CrewLogError("damaged segment", code=lg.CODE_BAD_DATA, field="seq")

    monkeypatch.setattr(crew_log, "open_session_log", _damaged)
    with pytest.raises(seam.ChatSlotLogError) as exc:
        _read(_State(_Slot()))
    assert exc.value.code == seam.CODE_UNREADABLE


def test_a_damaged_line_inside_the_log_refuses_the_read_rather_than_drop_an_entry():
    """MUTATION-SENSITIVE: the store skips an unreadable interior line on purpose, and the
    line it skipped may be one of the app's own entries, so a read that went on past the
    hole would hand back a record missing a fact the app was told landed."""
    own = (f"app:{APP}/recorded", f"app:{APP}")
    _unit(entries=(own, own, own))
    path = CrewLog.open(lg.KIND_SESSION, UNIT).path
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    lines[2] = "{ this line is not json\n"  # seq 2, mid-file damage
    path.write_text("".join(lines), encoding="utf-8")
    with pytest.raises(seam.ChatSlotLogError) as exc:
        _read(_State(_Slot()))
    assert exc.value.code == seam.CODE_UNREADABLE
    assert "seq 2" in str(exc.value)


# ── damage and cuts the store steps over in silence ─────────────────────────


def _damage_line(index: int) -> None:
    """Make line *index* of the unit's log (0 is the header) unreadable, newline kept."""
    path = CrewLog.open(lg.KIND_SESSION, UNIT).path
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    lines[index] = "{ this line is not json\n"
    path.write_text("".join(lines), encoding="utf-8")


def _append_own(data: dict[str, Any]) -> None:
    handle = CrewLog.open(lg.KIND_SESSION, UNIT)
    try:
        handle.append(f"app:{APP}/recorded", data, src=f"app:{APP}", ignorable=True)
    finally:
        handle.release_ownership()


def test_a_damaged_final_record_refuses_the_read_rather_than_answer_complete():
    """MUTATION-SENSITIVE: no later entry shows a gap after a damaged LAST record, so a
    read that judged damage by seq gaps alone answered the record short and complete."""
    own = (f"app:{APP}/recorded", f"app:{APP}")
    _unit(entries=(own, own))
    _damage_line(2)
    with pytest.raises(seam.ChatSlotLogError) as exc:
        _read(_State(_Slot()))
    assert exc.value.code == seam.CODE_UNREADABLE
    assert "damaged record" in str(exc.value)


def test_a_damaged_record_whose_seq_the_next_append_reused_refuses_the_read():
    """The store numbers an append from the last record it can read, so the entry after a
    damaged last record takes its seq and the seqs read back show no hole at all."""
    own = (f"app:{APP}/recorded", f"app:{APP}")
    _unit(entries=(own, own))
    _damage_line(2)
    _append_own({"n": 2})
    assert [entry.seq for entry in _raw()] == [1, 2], "the append did not reuse the seq"
    with pytest.raises(seam.ChatSlotLogError) as exc:
        _read(_State(_Slot()))
    assert exc.value.code == seam.CODE_UNREADABLE


def test_a_cursor_across_a_cut_that_reused_its_seqs_starts_the_read_over():
    """MUTATION-SENSITIVE: a resume's repair drops an orphan chunk group and numbers its
    closers from the cut, so an entry appended afterwards can land at a seq the cursor
    already walked, on a log that is the same file and as long as the cursor's mark."""
    _unit(entries=((f"app:{APP}/recorded", f"app:{APP}"),))
    handle = CrewLog.open(lg.KIND_SESSION, UNIT)
    try:
        handle.append("turn/started", {"turn": 1, "actor": "user", "depth": 0}, src="acp")
        handle.append(
            "tool/called",
            {"turn": 1, "name": "fs_write", "call_id": "tc-1", "server": "", "kind": ""},
            src="acp",
        )
        chunk = {"type": "message/chunk", "data": {"turn": 1, "delta": "aa"}, "ignorable": True}
        handle.append_many([chunk, dict(chunk), dict(chunk)], src="acp")
    finally:
        handle.release_ownership()
    state = _State(_Slot())
    first = _read(state)
    assert [e.seq for e in first.entries] == [1] and first.cursor.marks[0].seq == 6
    repair = CrewLog.open(lg.KIND_SESSION, UNIT)
    try:
        assert repair.repair_interrupted_turn() == 2
    finally:
        repair.release_ownership()
    _append_own({"n": 1})
    assert max(entry.seq for entry in _raw()) == 6, "the new entry did not reuse a walked seq"
    again = _read(state, since=first.cursor)
    assert again.restarted is True
    assert [(e.seq, e.data) for e in again.entries] == [(1, {"n": 0}), (6, {"n": 1})]


def test_a_read_while_the_log_is_being_cut_is_refused(monkeypatch):
    _unit(entries=((f"app:{APP}/recorded", f"app:{APP}"),))
    counts = itertools.count()
    monkeypatch.setattr(CrewLog, "cuts", lambda self: next(counts))
    with pytest.raises(seam.ChatSlotLogError) as exc:
        _read(_State(_Slot()))
    assert exc.value.code == seam.CODE_UNREADABLE


# ── a unit whose log states no cut count ────────────────────────────────────


def _drop_cut_counter(unit: str = UNIT) -> None:
    """Remove the unit's cut counter, as a log made before the counter, or whose seeding
    failed, has none."""
    directory = CrewLog.open(lg.KIND_SESSION, unit).path.parent
    (directory / crew_log_store._CUTS_FILE).unlink()
    assert CrewLog.open(lg.KIND_SESSION, unit).cuts() is None


def test_a_paged_read_of_a_unit_with_no_cut_count_returns_every_entry_exactly_once():
    """MUTATION-SENSITIVE: with no count to prove a mark by, a cursor that restarted on
    every read handed back the same first page forever. The digest of the walked records
    proves the mark instead, so each page continues after the last one."""
    own = (f"app:{APP}/recorded", f"app:{APP}")
    _unit(entries=(own,) * 5)
    _drop_cut_counter()
    state = _State(_Slot())
    seen: list[int] = []
    read = _read(state, limit=2)
    assert read.restarted is True
    seen.extend(e.seq for e in read.entries)
    pages = 1
    while not read.complete:
        assert pages < 5, "the paged read did not move forward"
        read = _read(state, since=read.cursor, limit=2)
        assert read.restarted is False
        seen.extend(e.seq for e in read.entries)
        pages += 1
    assert seen == [1, 2, 3, 4, 5]


def test_an_append_on_a_live_unit_with_no_cut_count_lands():
    own = (f"app:{APP}/recorded", f"app:{APP}")
    _unit(entries=(own,))
    _drop_cut_counter()
    done = _append(_State(_Slot()), {"n": 1})
    assert done.landed is True and done.entry is not None and done.entry.seq == 2


def test_a_cursor_over_a_unit_with_no_cut_count_still_refuses_damage_below_its_mark():
    """The digest fallback is evidence, not a pass: a record damaged below the mark
    changes it, the read starts over, and the fresh walk refuses the damaged record."""
    own = (f"app:{APP}/recorded", f"app:{APP}")
    _unit(entries=(own,) * 3)
    _drop_cut_counter()
    state = _State(_Slot())
    page = _read(state, limit=2)
    _damage_line(1)
    with pytest.raises(seam.ChatSlotLogError) as exc:
        _read(state, since=page.cursor)
    assert exc.value.code == seam.CODE_UNREADABLE


def test_a_cursor_over_a_unit_with_no_cut_count_starts_over_across_a_repair_cut():
    _unit(entries=((f"app:{APP}/recorded", f"app:{APP}"),))
    handle = CrewLog.open(lg.KIND_SESSION, UNIT)
    try:
        handle.append("turn/started", {"turn": 1, "actor": "user", "depth": 0}, src="acp")
        handle.append(
            "tool/called",
            {"turn": 1, "name": "fs_write", "call_id": "tc-1", "server": "", "kind": ""},
            src="acp",
        )
        chunk = {"type": "message/chunk", "data": {"turn": 1, "delta": "aa"}, "ignorable": True}
        handle.append_many([chunk, dict(chunk), dict(chunk)], src="acp")
    finally:
        handle.release_ownership()
    _drop_cut_counter()
    state = _State(_Slot())
    first = _read(state)
    repair = CrewLog.open(lg.KIND_SESSION, UNIT)
    try:
        assert repair.repair_interrupted_turn() == 2
    finally:
        repair.release_ownership()
    _append_own({"n": 1})
    again = _read(state, since=first.cursor)
    assert again.restarted is True
    assert [(e.seq, e.data) for e in again.entries] == [(1, {"n": 0}), (6, {"n": 1})]


# ── a proof is read before the data it certifies, and checked again after ──


def _orphan_chunk_tail() -> None:
    """Leave the unit's log ending in a turn and a tool call left open and a chunk group
    nothing cites, the tail a resume's repair cuts and renumbers from."""
    handle = CrewLog.open(lg.KIND_SESSION, UNIT)
    try:
        handle.append("turn/started", {"turn": 1, "actor": "user", "depth": 0}, src="acp")
        handle.append(
            "tool/called",
            {"turn": 1, "name": "fs_write", "call_id": "tc-1", "server": "", "kind": ""},
            src="acp",
        )
        chunk = {"type": "message/chunk", "data": {"turn": 1, "delta": "aa"}, "ignorable": True}
        handle.append_many([chunk, dict(chunk), dict(chunk)], src="acp")
    finally:
        handle.release_ownership()


def _repair() -> None:
    handle = CrewLog.open(lg.KIND_SESSION, UNIT)
    try:
        assert handle.repair_interrupted_turn() == 2
    finally:
        handle.release_ownership()


def test_an_append_answers_the_seq_its_writer_gave_it_after_a_renumbering_cut(monkeypatch):
    """A resume's repair cuts and renumbers the log right before the append is written, so
    the entry lands at a seq a stale tail would have searched above; the answer is the
    writer's own record of this submission, so it is landed at exactly that seq."""
    _unit(entries=((f"app:{APP}/recorded", f"app:{APP}"),))
    _orphan_chunk_tail()
    real_write = crew_log_emit.on_app_recorded

    def _cut_then_write(*args: Any, **kwargs: Any) -> Any:
        _repair()
        return real_write(*args, **kwargs)

    monkeypatch.setattr(crew_log_emit, "on_app_recorded", _cut_then_write)
    done = _append(_State(_Slot()), {"n": 1})
    held = [e for e in _raw() if e.type == f"app:{APP}/recorded" and e.data == {"n": 1}]
    assert len(held) == 1, "the entry did not land exactly once"
    assert done.landed is True and done.entry is not None
    assert done.entry.seq == held[0].seq == 6


def test_a_counterless_cursor_is_proved_by_the_bytes_its_walk_read(monkeypatch):
    """MUTATION-SENSITIVE: on a unit with no cut count, a cut no count records (a rolled
    back append, say) can land after the walk consumed the records. A digest taken after
    the walk would certify the bytes the cut left and let the next read continue past a
    seq the cut reused; the digest the walk took as it read does not."""
    own = (f"app:{APP}/recorded", f"app:{APP}")
    _unit(entries=(own,) * 3)
    _drop_cut_counter()
    real_iter = CrewLog.iter_from
    real_cuts = CrewLog.cuts
    seen = {"walked": False, "cut": False}

    def _iter(self: CrewLog, *args: Any, **kwargs: Any) -> Any:
        yield from real_iter(self, *args, **kwargs)
        seen["walked"] = True

    def _silent_cut() -> None:
        path = CrewLog.open(lg.KIND_SESSION, UNIT).path
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        path.write_text("".join(lines[:-1]), encoding="utf-8")
        _append_own({"n": 9})
        # The append adopts a counter (`store_cuts._adopt_cuts`), which would answer this
        # read with a count and restart it. Dropped again so the walk's own digest, the
        # proof this test is about, is the only evidence left.
        (path.parent / crew_log_store._CUTS_FILE).unlink(missing_ok=True)

    def _cuts(self: CrewLog) -> Any:
        if seen["walked"] and not seen["cut"]:
            seen["cut"] = True
            _silent_cut()
        return real_cuts(self)

    monkeypatch.setattr(CrewLog, "iter_from", _iter)
    monkeypatch.setattr(CrewLog, "cuts", _cuts)
    state = _State(_Slot())
    first = _read(state)
    assert seen["cut"], "the injected cut never ran"
    assert [e.data for e in first.entries] == [{"n": 0}] * 3
    assert [e.seq for e in _raw()] == [1, 2, 3], "the cut did not reuse seq 3"
    again = _read(state, since=first.cursor)
    assert again.restarted is True
    assert [e.data for e in again.entries] == [{"n": 0}, {"n": 0}, {"n": 9}]


def test_a_counterless_cursor_checks_its_proof_again_after_the_walk(monkeypatch):
    """A cut no count records, landing between a continued read's check of its mark and
    its walk, can renumber a record at the mark; the walk resumed there would step over
    the new entry as already read. The mark's proof is checked again after the walk."""
    own = (f"app:{APP}/recorded", f"app:{APP}")
    _unit(entries=(own,) * 3)
    _drop_cut_counter()
    state = _State(_Slot())
    first = _read(state)
    real_iter = CrewLog.iter_from

    def _iter(self: CrewLog, *args: Any, **kwargs: Any) -> Any:
        path = CrewLog.open(lg.KIND_SESSION, UNIT).path
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        path.write_text("".join(lines[:-1]), encoding="utf-8")
        _append_own({"n": 9})
        monkeypatch.setattr(CrewLog, "iter_from", real_iter)
        yield from real_iter(self, *args, **kwargs)

    monkeypatch.setattr(CrewLog, "iter_from", _iter)
    again = _read(state, since=first.cursor)
    assert [e.seq for e in _raw()] == [1, 2, 3], "the cut did not reuse seq 3"
    assert again.restarted is True
    assert [e.data for e in again.entries] == [{"n": 0}, {"n": 0}, {"n": 9}]


# ── a slot's units are read in succession, not by their header clock ──────


def _successor_unit(unit: str, created_ms: int, previous: str, n: str) -> None:
    """One unit of the slot, its header stamped at *created_ms*, opened as the successor
    of *previous* (``""`` for none), holding one of the app's entries ``{"n": n}``."""
    with pytest.MonkeyPatch.context() as clock:
        clock.setattr(  # flake-ok: the header stamp is set, never slept for
            crew_log_store, "now_ms", lambda: created_ms
        )
        handle = CrewLog.create(lg.KIND_SESSION, unit, owner="owner", agent="kirocrew", slot=KEY)
    try:
        opened: dict[str, Any] = {
            "agent": "kirocrew",
            "slot": KEY,
            "model": "m",
            "cwd": "/w",
            "owner": "owner",
            "resumed": False,
        }
        if previous:
            opened["previous"] = {"sid": previous}
        handle.append("session/opened", opened, src="gateway")
        handle.append(f"app:{APP}/recorded", {"n": n}, src=f"app:{APP}", ignorable=True)
    finally:
        handle.release_ownership()


def test_a_closed_slot_is_read_in_succession_when_its_clock_ran_backward():
    """MUTATION-SENSITIVE: the successor's header clock is EARLIER than its predecessor's
    (a clock stepped back between them), so the header order would hand the newer unit's
    entries first and a last-write-wins refold would keep the older state."""
    _successor_unit("acp-a", 2_000_000, "", "a")
    _successor_unit("acp-b", 1_000_000, "acp-a", "b")
    read = _read(_State(saved={"app": APP}))
    assert [(e.unit, e.data["n"]) for e in read.entries] == [("acp-a", "a"), ("acp-b", "b")]


def test_three_units_are_read_in_succession_with_the_live_one_last():
    _successor_unit("acp-a", 3_000_000, "", "a")
    _successor_unit("acp-b", 1_000_000, "acp-a", "b")
    _successor_unit("acp-c", 2_000_000, "acp-b", "c")
    read = _read(_State(_Slot(), unit="acp-c"))
    assert [e.data["n"] for e in read.entries] == ["a", "b", "c"]
    again = _read(_State(_Slot(), unit="acp-c"), since=read.cursor)
    assert (again.entries, again.restarted) == ((), False)
