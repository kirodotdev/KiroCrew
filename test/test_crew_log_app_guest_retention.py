"""An app's own crew-log entries are kept the way a retired type's are.

An installed app appends its own ``app:<name>/<action>`` entries into the session crew log
of a chat slot it owns and reads them back over every unit of that slot
(``apps/chat_slot_crew_log.py``). No carry holds them, so once the slot moves to a new
session a unit holding one is not closed ``superseded`` (``emit_session._uncarried_holders``)
and the sweep does not collect a ``superseded`` unit holding one
(``store_retention._still_expired``), exactly as for a retired ``radar/recorded`` entry. A unit
that cannot be read for that is kept the same way, and a unit holding no such entry still
expires. The entry is recognized by the schema's guest namespace, so a turn's text that
spells a guest type keeps nothing.
"""

from __future__ import annotations

import json
import time

import pytest
from crew_log_drain import assert_drained, settle
from crew_log_retired_entries import RADAR_RECORDED, earlier_build_owning_retired_types
from crew_log_type_helpers import minimal_data

from kiro_crew import crew_log as lg
from kiro_crew.crew_log import CrewLog, eager, emit
from kiro_crew.crew_log import session_tree_projection as stp
from kiro_crew.crew_log import store
from kiro_crew.crew_log.schema import MAX_ENTRY_BYTES, app_guest_type_and_src
from kiro_crew.session_ledger import _store_name
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

APP = "notes"
ACTION = "recorded"
GUEST_TYPE, GUEST_SRC = app_guest_type_and_src(APP, ACTION)
UNIT = "s-guest-retain"
SLOT = "chat-guest"
#: The session key SLOT's own dashboard turns run under; its ledger spelling is SLOT.
SLOT_SESSION_KEY = f"dashboard:{SLOT}"
DAY_MS = 86_400_000


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch):
    """Through the floor's own ``MonkeyPatch``, so a test's ``monkeypatch.undo()`` keeps it."""
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    yield


@pytest.fixture
def carrying(monkeypatch):
    """The live emitter, the carry's fold inline, and a session-key probe mapping nothing."""
    monkeypatch.setenv(emit.CREW_LOG_ENV, "1")
    emit.reset_caches()
    stp.reset_for_tests()
    monkeypatch.setattr(emit, "_submit_carry_fold", lambda job: job())
    mapped: dict[str, str] = {}
    emit.set_session_key_probe(mapped.get)
    try:
        yield mapped
    finally:
        emit.set_session_key_probe(None)
        settle()
        tree = stp.projection()
        stp.reset_for_tests()
        wait_until(
            lambda: not tree._write_scheduled,
            describe=lambda: "the session tree's debounced checkpoint is still sleeping",
        )


def _unit_dir(unit_id: str = UNIT):
    return lg.crew_log_root(lg.KIND_SESSION) / _store_name(unit_id)


def _entries(unit_id: str) -> list[dict]:
    path = _unit_dir(unit_id) / "log.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _newest_lifecycle(unit_id: str) -> dict:
    lifecycle = [e for e in _entries(unit_id) if e["type"] in ("session/opened", "session/closed")]
    newest = lifecycle[-1]
    # ``carried_at`` is the seq of the successor's carry, which these cases do not compare.
    data = {k: v for k, v in newest.get("data", {}).items() if k != "carried_at"}
    return {**newest, "data": data}


def _opened() -> dict:
    """A valid ``session/opened`` payload: the type's required fields, zero-valued."""
    return {**minimal_data(lg.KIND_SESSION, "session/opened"), "resumed": False}


def _append_at(log: CrewLog, entry_type: str, data: dict, time_ms: int) -> None:
    """Append *entry_type*, then rewrite its ``time`` to *time_ms*."""
    log.append(entry_type, data, src="gateway")
    lines = log.path.read_text(encoding="utf-8").splitlines()
    last = json.loads(lines[-1])
    last["time"] = time_ms
    lines[-1] = json.dumps(last, separators=(",", ":"), sort_keys=True)
    log.path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _guest(log: CrewLog) -> None:
    """One app entry, written as ``emit.on_app_recorded`` writes it."""
    log.append(GUEST_TYPE, {"n": 1}, src=GUEST_SRC, ignorable=True)


def _close_superseded_long_ago(log: CrewLog) -> None:
    _append_at(log, "session/closed", {"reason": "superseded"}, store.now_ms() - 90 * DAY_MS)


def _split_before_last_entry(unit_id: str = UNIT) -> None:
    """Move *unit_id*'s newest entry into a segment of its own, the header with it.

    The older segment keeps the rest and stays far smaller than the tail window, so only
    a scan of every segment sees what it holds.
    """
    directory = _unit_dir(unit_id)
    lines = (directory / "log.jsonl").read_text(encoding="utf-8").splitlines()
    last = json.loads(lines[-1])
    (directory / "log.jsonl").write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")
    (directory / f"log.{last['seq']}.jsonl").write_text(
        lines[0] + "\n" + lines[-1] + "\n", encoding="utf-8"
    )


def _plant_unreadable_record(unit_id: str = UNIT) -> None:
    """Put one over-cap record in the older segment between the opening and what follows.

    The header and the opening stay readable. The whole-log scan stops at the record
    (``strict_raw_records``) and never reaches the entry the unit holds, so a keep is the
    fail-closed answer, not a match.
    """
    path = _unit_dir(unit_id) / "log.jsonl"
    lines = path.read_bytes().split(b"\n")
    pad = b'{"pad":"' + b"x" * MAX_ENTRY_BYTES + b'"}'
    path.write_bytes(b"\n".join([*lines[:2], pad, *lines[2:]]))


# --------------------------------------------------------------------------- #
# The sweep's guard
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("where", ["in-the-tail", "in-an-older-segment", "after-the-close"])
def test_a_superseded_unit_holding_an_app_entry_is_never_collected(where):
    """No carry holds an app's entry, so a ``superseded`` unit holding one is its only record.

    In the tail window the guard reads first; in an older segment no larger than that
    window, which only the whole-log scan reaches; and landing after the close, which its
    writer files where it named.
    """
    log = CrewLog.create(lg.KIND_SESSION, UNIT, owner="default", agent="kirocrew")
    log.append("session/opened", _opened(), src="gateway")
    if where != "after-the-close":
        _guest(log)
    _close_superseded_long_ago(log)
    if where == "after-the-close":
        _guest(log)
    del log
    if where == "in-an-older-segment":
        _split_before_last_entry()
        assert (_unit_dir() / "log.jsonl").stat().st_size < store._TAIL_WINDOW

    assert store.holds_uncarried_entry(_unit_dir())
    assert store.sweep_expired(30) == (0, 0)
    assert CrewLog.exists(lg.KIND_SESSION, UNIT)


@pytest.mark.parametrize("split", [False, True], ids=["one-segment", "two-segments"])
@pytest.mark.parametrize("memory", ["persistent", GUEST_TYPE], ids=["plain", "spells-a-guest"])
def test_a_superseded_unit_with_no_app_entry_still_expires(split, memory):
    """The control: the keep reads an entry's type, never the bytes that spell one.

    ``spells-a-guest`` writes a ``session/class`` whose text is an app entry's type, so the
    scan's byte filter picks the record and its parsed type turns it down.
    """
    log = CrewLog.create(lg.KIND_SESSION, UNIT, owner="default", agent="kirocrew")
    log.append("session/opened", _opened(), src="gateway")
    log.append("session/class", {"memory": memory}, src="gateway")
    _close_superseded_long_ago(log)
    del log
    if split:
        _split_before_last_entry()

    assert not store.holds_uncarried_entry(_unit_dir())
    assert store.sweep_expired(30) == (1, 0)
    assert not CrewLog.exists(lg.KIND_SESSION, UNIT)


@pytest.mark.parametrize("held", ["radar", "app"])
def test_a_unit_that_cannot_be_read_for_it_is_kept_by_the_close_and_the_sweep(held):
    """An app's entry fails closed exactly as a retired type's does.

    The older segment holds an over-cap record before the entry, so neither the emitter's
    keep nor the sweep's guard can see the entry or prove the unit holds nothing to keep.
    """
    log = CrewLog.create(lg.KIND_SESSION, UNIT, owner="default", agent="kirocrew")
    log.append("session/opened", _opened(), src="gateway")
    if held == "radar":
        with earlier_build_owning_retired_types():
            log.append("radar/recorded", RADAR_RECORDED, src="gateway")
    else:
        _guest(log)
    _close_superseded_long_ago(log)
    del log
    _split_before_last_entry()
    _plant_unreadable_record()

    assert store.holds_uncarried_entry(_unit_dir())
    # Kept, and named as unread so the next carry asks again.
    assert emit._uncarried_holders((UNIT,)) == (frozenset({UNIT}), (UNIT,))
    assert store.sweep_expired(30) == (0, 0)
    assert CrewLog.exists(lg.KIND_SESSION, UNIT)


# --------------------------------------------------------------------------- #
# The emitter's close
# --------------------------------------------------------------------------- #


def _sweep(now: float) -> "tuple[int, int]":
    """``store.sweep_expired(0, now=now)`` once the eager folder has folded every wake."""
    assert eager.drain(timeout=FALLBACK_TIMEOUT_SECS), "the eager folder never settled"
    return store.sweep_expired(0, now=now)


@pytest.mark.usefixtures("carrying")
def test_a_slot_unit_holding_only_an_app_entry_stays_open_and_the_sweep_keeps_it():
    """``u1`` holds its opening and one app entry, nothing a carry holds.

    ``u2`` carries the slot and ``u1`` is not closed ``superseded``; ``u3`` then closes
    ``u2``, which holds no app entry, as for any slot. The sweep past retention keeps
    ``u1`` with the app's entry and collects ``u2``.
    """
    emit.on_session_opened("u1", agent="kirocrew", slot=SLOT, session_key=SLOT_SESSION_KEY)
    assert_drained()
    entry, refused = emit.on_app_recorded(
        "u1", APP, ACTION, {"n": 1}, timeout=FALLBACK_TIMEOUT_SECS
    )
    assert entry is not None and not refused, "the control: the app's entry landed in u1"

    emit.on_session_opened(
        "u2", agent="kirocrew", slot=SLOT, previous_sid="u1", session_key=SLOT_SESSION_KEY
    )
    assert_drained()
    assert _newest_lifecycle("u1")["type"] == "session/opened"

    emit.on_session_opened(
        "u3", agent="kirocrew", slot=SLOT, previous_sid="u2", session_key=SLOT_SESSION_KEY
    )
    assert_drained()
    assert _newest_lifecycle("u1")["type"] == "session/opened"
    assert _newest_lifecycle("u2")["data"] == {"reason": "superseded", "successor": "u3"}

    _sweep(time.time() + 60)
    assert CrewLog.exists(lg.KIND_SESSION, "u1")
    assert not CrewLog.exists(lg.KIND_SESSION, "u2")
    assert [e["data"] for e in _entries("u1") if e["type"] == GUEST_TYPE] == [{"n": 1}]
