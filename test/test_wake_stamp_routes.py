# SPDX-License-Identifier: Apache-2.0
"""The gateway stamps a work item with the owner's wake it is for; no caller can, and no
reader of the board sees it."""

from __future__ import annotations

import json
from typing import Any

import pytest
import work_ledger_projection_helpers
from work_ledger_projection_helpers import (
    _SLOTS,
    ACCEPTANCE,
    CONDUCTOR,
    WORKER,
    _real_units,
    _rebuild,
    _record,
    _Slot,
)

from kiro_crew import work_ledger as wl
from kiro_crew.crew_log import projection, projection_work, work_relay
from kiro_crew.crew_log.schema import Entry
from kiro_crew.dashboard import wake_lineage

_isolated = work_ledger_projection_helpers._isolated
recorded = work_ledger_projection_helpers.recorded

#: The keys of the ``workstreams`` state that came with the wakes.
APART = {"wakes", "wakes_omitted", "no_wake_credits", "no_wake_reported", "wake_board"}
CREATE = {"action": "create", "title": "item one", "acceptance": ACCEPTANCE}


@pytest.fixture
def wake(monkeypatch) -> dict[str, str]:
    """The ref the running turn is for."""
    now = {"ref": "a"}

    async def turn_wake(_state: Any, _slot: Any, _board: str) -> str:
        return now["ref"]

    monkeypatch.setattr(wake_lineage, "turn_wake", turn_wake)
    return now


async def _ok(body: dict[str, Any]) -> dict[str, Any]:
    status, answer = await _record(CONDUCTOR, body)
    assert status == 200, answer
    return answer


@pytest.mark.asyncio
async def test_a_create_is_stamped_recorded_and_not_shown(recorded, wake) -> None:
    await _ok({"action": "goal", "goal": "ship it", "round": 1})
    answer = await _ok(CREATE)
    item_id = answer["item"]["item_id"]
    assert "wake_ref" not in answer["item"]
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item is not None and item.wake_ref == "a"
    assert recorded[-1][1]["wake_ref"] == "a"

    wake["ref"] = ""  # the item is closed in another turn
    _SLOTS[WORKER] = _Slot(created_by=CONDUCTOR)
    await _ok({"action": "bind", "item_id": item_id, "worker_session_key": WORKER})
    assert wl.read_binding_wake(WORKER) == "a"
    await _ok({"action": "close", "item_id": item_id, "state": "abandoned"})
    assert recorded[-1][1]["wake_ref"] == "a"


@pytest.mark.asyncio
async def test_an_item_for_no_wake_has_no_stamp(recorded, wake) -> None:
    wake["ref"] = ""
    await _ok({"action": "goal", "goal": "ship it", "round": 1})
    item_id = (await _ok(CREATE))["item"]["item_id"]
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item is not None and item.wake_ref is None and "wake_ref" not in item.to_dict()
    assert all("wake_ref" not in data for _unit, data in recorded)


@pytest.mark.asyncio
async def test_a_caller_cannot_name_the_wake(recorded, wake) -> None:
    await _ok({"action": "goal", "goal": "ship it", "round": 1})
    status, _answer = await _record(CONDUCTOR, {**CREATE, "wake_ref": "forged"})
    stored = [item.wake_ref for item in wl.list_work_items(CONDUCTOR)]
    assert "forged" not in stored
    assert status == 400 or stored == ["a"]


@pytest.mark.asyncio
async def test_a_rebuild_keeps_the_wake_of_the_item_and_its_worker(wake, monkeypatch) -> None:
    _real_units(monkeypatch)
    await _ok({"action": "goal", "goal": "ship it", "round": 1})
    item_id = (await _ok(CREATE))["item"]["item_id"]
    _SLOTS[WORKER] = _Slot(created_by=CONDUCTOR)
    await _ok({"action": "bind", "item_id": item_id, "worker_session_key": WORKER})
    wl.binding_path(WORKER).unlink()
    wl.item_path(CONDUCTOR, item_id).unlink()
    status, answer = await _rebuild(CONDUCTOR)
    assert status == 200, answer
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item is not None and item.wake_ref == "a"
    assert wl.read_binding_wake(WORKER) == "a"
    # The rendered board goes to every dashboard caller, a teammate included.
    board = projection.read_slot_projection(CONDUCTOR, "work").value
    assert [row["item_id"] for row in board["items"]] == [item_id]
    assert "wake_ref" not in repr(board)


@pytest.mark.asyncio
async def test_a_rebuild_gives_a_binding_that_lost_its_wake_the_ref_back(wake, monkeypatch) -> None:
    """The binding names the right board and item, and was written by a build that keeps no ref."""
    _real_units(monkeypatch)
    await _ok({"action": "goal", "goal": "ship it", "round": 1})
    item_id = (await _ok(CREATE))["item"]["item_id"]
    _SLOTS[WORKER] = _Slot(created_by=CONDUCTOR)
    await _ok({"action": "bind", "item_id": item_id, "worker_session_key": WORKER})
    path = wl.binding_path(WORKER)
    older = json.loads(path.read_text())
    assert older.pop("wake_ref") == "a"
    path.write_text(json.dumps(older))
    status, answer = await _rebuild(CONDUCTOR)
    assert status == 200, answer
    assert wl.read_binding(WORKER) == (CONDUCTOR, item_id)
    assert wl.read_binding_wake(WORKER) == "a"


@pytest.mark.asyncio
async def test_a_rebuild_keeps_a_ref_the_record_lost(wake, monkeypatch) -> None:
    """An older build carried the board on to a new log, without the refs."""
    monkeypatch.setattr(projection, "_work_note_wake", lambda *_args: None)
    _real_units(monkeypatch)
    await _ok({"action": "goal", "goal": "ship it", "round": 1})
    item_id = (await _ok(CREATE))["item"]["item_id"]
    _SLOTS[WORKER] = _Slot(created_by=CONDUCTOR)
    await _ok({"action": "bind", "item_id": item_id, "worker_session_key": WORKER})
    wl.binding_path(WORKER).unlink()
    status, answer = await _rebuild(CONDUCTOR)
    assert status == 200, answer
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item is not None and item.wake_ref == "a"
    assert wl.read_binding_wake(WORKER) == "a"


def test_a_closed_item_the_fold_lets_go_takes_its_ref_along(monkeypatch) -> None:
    monkeypatch.setattr(projection_work, "WORK_CLOSED_WINDOW", 1)
    base = {"slot": "chat-carry", "actor": "conductor"}
    steps = []
    for item in ("it_0000000a", "it_0000000b"):
        for more in (
            {"action": "create", "wake_ref": "a"},
            {"action": "close", "state": "accepted"},
        ):
            data = {**base, "item_id": item, **more}
            steps.append(
                Entry(type="work/recorded", seq=len(steps) + 1, time=1, src="gateway", data=data)
            )
    state = projection.advance(projection.initial("work"), steps, slot="chat-carry").state
    assert list(state["items"]) == list(state["wake_refs"]) == ["it_0000000b"]


def test_the_relay_takes_the_board_and_the_ref_of_one_item(monkeypatch) -> None:
    """A bind between two reads of the file would charge one item's board with another's ref."""
    wl.ensure_conductor(CONDUCTOR)
    made = wl.apply_conductor_action(
        CONDUCTOR, "create", title="t", acceptance=ACCEPTANCE, wake_ref="a"
    )
    item_id = made["item"].item_id
    wl.apply_conductor_action(CONDUCTOR, "bind", item_id=item_id, worker_session_key=WORKER)
    reads: list[Any] = []
    real = wl._read_json_record

    def counted(path: Any, **kw: Any) -> Any:
        reads.append(path)
        return real(path, **kw)

    monkeypatch.setattr(wl, "_read_json_record", counted)
    work_relay._BINDINGS.pop(WORKER, None)
    assert work_relay._bound_board(WORKER) == (CONDUCTOR, "a")
    assert len(reads) == 1


def _board_of_an_older_build(state: dict[str, Any]) -> list[dict[str, Any]]:
    """The item rows as a build from before the wakes renders them: it leaves out the
    fields it knows as its own, and serves every other one to any dashboard caller."""
    hidden = ("events", "_unrecorded", "_board_reported", "_bound_ms", "_bound_by")
    return [
        {key: value for key, value in state["items"][item_id].items() if key not in hidden}
        for item_id in state["order"]
    ]


@pytest.mark.parametrize("first", ["create", "baseline"])
def test_a_build_from_before_the_wakes_shows_no_ref_of_a_board_stored_now(first: str) -> None:
    """Both stored forms, the savepoint's state and the carry's. The older build rebuilds a
    savepoint with a key it does not know, and refuses a carry with one."""
    slot = "chat-carry"
    known = set(projection.initial("work").state) - {"wake_refs"}
    data = {"slot": slot, "actor": "conductor", "item_id": "it_0000000a", "wake_ref": "a"}
    data |= {"action": "create"} if first == "create" else {"action": "decide", "baseline": True}
    step = Entry(type="work/recorded", seq=1, time=1, src="gateway", data=data)
    state = projection.advance(projection.initial("work"), [step], slot=slot).state
    assert len(state["order"]) == 1

    fields = projection.carry_state_fields("work", state)
    carried = json.loads(fields["state"])
    assert set(carried) == known
    for stored in (json.loads(json.dumps(state)), carried):
        assert "wake_ref" not in repr(_board_of_an_older_build(stored))

    entry = Entry(
        type="session/carried",
        seq=2,
        time=1,
        src="gateway",
        data={"fold": "work", "slot": slot, "version": 1, **fields},
    )
    assert projection.carried_state(entry, "work", slot) == state
    assert state["wake_refs"] == {"it_0000000a": "a"}


def test_a_carry_from_before_the_wakes_keeps_its_spending() -> None:
    """A carried state is all that is left of its units: an older one is read, not refused."""
    slot = "chat-carry"
    older = dict(projection.fold_slot_checkpoint("workstreams", (), slot=slot).state)
    for key in APART:
        del older[key]
    older["spend_unattributed"], older["spend_unattributed_reported"] = 9.5, 1
    data = {"fold": "workstreams", "slot": slot, "version": 1, "state": json.dumps(older)}
    entry = Entry.from_dict(
        {"type": "session/carried", "seq": 3, "time": 1, "src": "gateway", "data": data}
    )
    assert entry is not None
    for _again in range(2):  # the defaults are not one shared, growing object
        folded = projection.advance(projection.initial("workstreams"), [entry], slot=slot).state
        assert folded["spend_unattributed"] == 9.5
        assert folded["wakes"] == {} and folded["no_wake_credits"] == 0.0
        charge = {"slot": slot, "action": "create", "item_id": "it_1", "wake_ref": "a"}
        step = Entry(type="work/recorded", seq=4, time=1, src="gateway", data=charge)
        later = projection.advance(
            projection.initial("workstreams"), [entry, step], slot=slot
        ).state
        assert list(later["wakes"]) == ["a"]


def test_a_carry_written_now_is_read_by_a_build_from_before_the_wakes() -> None:
    """After a rollback the older build refuses a ``state`` with keys it does not know, and
    the spending of units that are gone would be lost."""
    slot = "chat-carry"
    known = set(projection.fold_slot_checkpoint("workstreams", (), slot=slot).state) - APART
    charge = {"slot": slot, "action": "create", "item_id": "it_1", "wake_ref": "a"}
    step = Entry(type="work/recorded", seq=1, time=1, src="gateway", data=charge)
    state = projection.advance(projection.initial("workstreams"), [step], slot=slot).state
    fields = projection.carry_state_fields("workstreams", state)
    assert set(json.loads(fields["state"])) == known
    assert set(json.loads(fields["state_added"])) == APART
    data = {"fold": "workstreams", "slot": slot, "version": 1, **fields}
    entry = Entry(type="session/carried", seq=2, time=1, src="gateway", data=data)
    assert projection.carried_state(entry, "workstreams", slot) == state
    broken = Entry(
        type="session/carried", seq=2, time=1, src="gateway", data={**data, "state_added": "[]"}
    )
    assert projection.carried_state(broken, "workstreams", slot) is None
