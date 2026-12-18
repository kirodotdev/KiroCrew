"""A slot savepoint whose state nests past the JSON parser's stack is refused, not raised.

``load_slot`` promises never to raise: every refusal reads as an absent file, and the
caller folds cold. A state string nested a few tens of KB deep raises ``RecursionError``
from ``json.loads``, far under the file-size cap, and that is a ``RuntimeError`` rather
than a ``ValueError``. ``save_slot`` has the same twin on the way out, where
``json.dumps`` meets a state nested that deep.

Each natural case builds the nesting itself. The cases that force the exception with
``monkeypatch`` run the same path on every interpreter, whatever depth that interpreter's
parser allows.
"""

from __future__ import annotations

import json
import sys
from types import SimpleNamespace
from typing import Any

import pytest
from crew_log_drain import assert_drained

from kiro_crew import crew_log as lg
from kiro_crew import session_ledger
from kiro_crew.crew_log import CrewLog
from kiro_crew.crew_log import checkpoint as savepoints
from kiro_crew.crew_log import eager as crew_log_eager
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.crew_log import projection as crew_log
from kiro_crew.crew_log import projection_slot_memo as slot_memo

SLOT = "chat-deep-state"
UNIT = "acp-deep-state-first"
UNITS = (UNIT,)

# Well past the parser's own limit on every interpreter this repository runs, and still
# a small file (two bytes a level) under the savepoint size cap.
DEPTH = max(20_000, sys.getrecursionlimit() * 20)


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch):
    """Own data home, crew log on, no warm cell carried in, eager folder silenced."""
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _floor_monkeypatch.setenv("KIROCREW_CREW_LOG", "1")
    _floor_monkeypatch.setattr(crew_log_eager, "note_commit", lambda *a, **k: None)
    _floor_monkeypatch.setattr(savepoints, "MIN_ADVANCE_ENTRIES", 2)
    crew_log_emit.reset_caches()
    crew_log_eager.stop_for_tests()
    crew_log.forget_slot_folds()
    yield
    crew_log_emit.reset_caches()
    crew_log_eager.stop_for_tests()
    crew_log.forget_slot_folds()


def _raise_recursion(*_args: Any, **_kwargs: Any) -> Any:
    raise RecursionError("maximum recursion depth exceeded")


def _steps(first: int, last: int) -> None:
    for step in range(first, last + 1):
        crew_log_emit.on_ledger_recorded(
            UNIT,
            {"slot": SLOT, "next": f"step {step}", "event": f"e{step}", "event_kind": "progress"},
        )
        assert_drained()


def _normalized(value: dict[str, Any]) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _cold() -> str:
    return _normalized(crew_log.fold_slot("ledger", UNITS, slot=SLOT).value)


def _warm() -> str:
    return _normalized(
        crew_log.projection_of(crew_log.fold_slot_warm("ledger", UNITS, slot=SLOT)).value
    )


def _restart_read() -> tuple[str, int]:
    """One warm read with the table cleared: ``(value, entries parsed)``."""
    crew_log.forget_slot_folds()
    parsed = {"entries": 0}
    real = CrewLog.iter_from

    def counted(self, *args, **kwargs):
        for entry in real(self, *args, **kwargs):
            parsed["entries"] += 1
            yield entry

    CrewLog.iter_from = counted  # type: ignore[method-assign]
    try:
        value = _warm()
    finally:
        CrewLog.iter_from = real  # type: ignore[method-assign]
    return value, parsed["entries"]


def _path():
    return savepoints.slot_checkpoint_path(lg.KIND_SESSION, UNIT, "ledger")


def _a_savepoint_exists() -> None:
    """A real log of six entries, read once warm so the real pass writes its savepoint."""
    CrewLog.create(lg.KIND_SESSION, UNIT, owner="owner", agent="kirocrew", slot=SLOT)
    _steps(1, 6)
    assert _warm() == _cold()
    assert _path().is_file(), "the warm read wrote a savepoint for the damage to replace"


def _replace_state(encoded: str) -> None:
    """Swap the state string and leave identity, witness and watermark as written."""
    payload = json.loads(_path().read_text(encoding="utf-8"))
    payload["state"] = {savepoints._SLOT_STATE_JSON: encoded}
    with _path().open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(payload))


def _load_slot() -> Any:
    handle = slot_memo.open_session_log(UNIT)
    return savepoints.load_slot(
        handle,
        "ledger",
        slot=SLOT,
        units=UNITS,
        marks=slot_memo._identity_marks(()),
        ordinal_base=0,
    )


def _nested_list(depth: int) -> list[Any]:
    top: list[Any] = []
    cur = top
    for _ in range(depth):
        nxt: list[Any] = []
        cur.append(nxt)
        cur = nxt
    return top


# load_slot and the warm read


def test_a_state_nested_past_the_parser_reads_as_the_cold_fold():
    _a_savepoint_exists()
    _replace_state("[" * DEPTH + "]" * DEPTH)
    assert _path().stat().st_size < savepoints.MAX_CHECKPOINT_BYTES

    value, parsed = _restart_read()

    assert value == _cold()
    assert parsed > 0, "the savepoint was refused and the log was folded"
    replaced = json.loads(_path().read_text(encoding="utf-8"))["state"]
    assert replaced[savepoints._SLOT_STATE_JSON].startswith("{"), "the cold pass rewrote it"
    value, parsed = _restart_read()
    assert (value, parsed) == (_cold(), 0), "the next read resumes from the replacement"


def test_load_slot_answers_a_nested_state_as_it_answers_an_absent_file():
    _a_savepoint_exists()
    assert _load_slot() is not None
    saved = _path().read_bytes()
    _path().unlink()
    assert _load_slot() is None, "the answer for an absent file"
    _path().write_bytes(saved)
    assert _load_slot() is not None
    _replace_state("[" * DEPTH + "]" * DEPTH)

    assert _load_slot() is None


def test_load_slot_refuses_a_state_whose_parse_hits_the_stack_limit(monkeypatch):
    """The same path with the exception forced, so it runs on every interpreter."""
    _a_savepoint_exists()
    assert _load_slot() is not None, "the healthy savepoint is admitted before the fault"
    with monkeypatch.context() as patched:
        patched.setattr(
            savepoints, "json", SimpleNamespace(loads=_raise_recursion, dumps=json.dumps)
        )

        assert _load_slot() is None

    crew_log.forget_slot_folds()
    assert _warm() == _cold()


def test_the_ledger_read_keeps_its_record_when_the_state_nests_too_deep():
    """``read_state`` answers the empty record when a fold raises; it must not here."""
    _a_savepoint_exists()
    healthy = session_ledger.read_state(SLOT, UNIT)
    assert healthy["next"] == "step 6", "the record this read has to keep"
    _replace_state("[" * DEPTH + "]" * DEPTH)
    crew_log.forget_slot_folds()

    assert session_ledger.read_state(SLOT, UNIT) == healthy


def test_a_state_that_is_not_json_is_still_refused_as_before():
    _a_savepoint_exists()
    _replace_state("{not json")
    assert _load_slot() is None

    value, parsed = _restart_read()

    assert value == _cold()
    assert parsed > 0


def test_a_healthy_savepoint_still_resumes():
    _a_savepoint_exists()

    value, parsed = _restart_read()

    assert parsed == 0, "the whole log is below the savepoint, so nothing is re-parsed"
    assert value == _cold()
    assert _load_slot() is not None


# save_slot


def _captured_save_call() -> tuple[tuple[Any, ...], dict[str, Any]]:
    """The arguments the production pass hands ``save_slot``, from a real warm read."""
    CrewLog.create(lg.KIND_SESSION, UNIT, owner="owner", agent="kirocrew", slot=SLOT)
    _steps(1, 6)
    calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    real = savepoints.save_slot

    def recording(*args: Any, **kwargs: Any) -> Any:
        calls.append((args, kwargs))
        return real(*args, **kwargs)

    savepoints.save_slot = recording  # type: ignore[assignment]
    try:
        _warm()
    finally:
        savepoints.save_slot = real  # type: ignore[assignment]
    assert calls, "the production pass offered a savepoint"
    return calls[-1]


def test_save_slot_refuses_a_state_nested_past_the_encoder():
    args, kwargs = _captured_save_call()
    before = _path().read_bytes()
    state = dict(kwargs["state"])
    state["deep"] = _nested_list(DEPTH)

    assert savepoints.save_slot(*args, **{**kwargs, "state": state}) is False

    assert _path().read_bytes() == before, "the refusal leaves the written savepoint alone"
    assert savepoints.save_slot(*args, **kwargs) is True, "the lease was released"


def test_save_slot_refuses_a_state_whose_encode_hits_the_stack_limit(monkeypatch):
    args, kwargs = _captured_save_call()
    before = _path().read_bytes()
    with monkeypatch.context() as patched:
        patched.setattr(
            savepoints, "json", SimpleNamespace(loads=json.loads, dumps=_raise_recursion)
        )

        assert savepoints.save_slot(*args, **kwargs) is False

    assert _path().read_bytes() == before
    assert savepoints.save_slot(*args, **kwargs) is True, "the lease was released"


def test_save_slot_still_refuses_a_state_json_cannot_encode():
    args, kwargs = _captured_save_call()
    state = dict(kwargs["state"])
    state["opaque"] = object()

    assert savepoints.save_slot(*args, **{**kwargs, "state": state}) is False


def test_save_slot_still_writes_a_healthy_state():
    args, kwargs = _captured_save_call()

    assert savepoints.save_slot(*args, **kwargs) is True
    assert _load_slot() is not None
