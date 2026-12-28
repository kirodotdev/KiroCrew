"""What a goal or milestones card checks again under the goal writer's lock.

* An owner edit saved after a card's first check is never lost, also when it changed only
  a part the pages show scrubbed (``handlers.change_cards_goal_guard``).
* The Undo of a goal the card added is refused while a milestone serves that goal: the
  delete would drop a link the card has no record of.
* What the Undo compares with is the state the card's own write left.
* A finished card whose Undo is running, or stopped between two steps, cannot be hidden.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from member_goals_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    ORDINARY,
    _gid,
    _goal,
    _owner_ok,
    _quiet_sel,
    _seed,
    _slug,
)
from test_crew_api_owner_cards import _decide, _send, goal_card  # noqa: F401 -- a fixture
from test_member_goals_cards import (  # noqa: F401 -- a fixture
    _card_owner,
    _CardState,
    _propose_card,
    _run_card,
    _write_after_card_snapshot,
)

from kiro_crew import change_card_catalog as catalog
from kiro_crew import member_goals
from kiro_crew.dashboard import change_cards as cards
from kiro_crew.dashboard.handlers import change_cards as card_routes
from kiro_crew.dashboard.handlers import member_goals as goal_routes
from kiro_crew.testing.synthetic_credentials import github_classic

GOAL = catalog.KIND_CREWMATE_GOAL
MILESTONES = catalog.KIND_CREWMATE_KEY_RESULTS
HAS_MILESTONES = "goal_has_milestones"
#: Two texts every page shows the same way: only the hidden part differs.
HIDDEN = ["Rotate " + github_classic(seed=1), "Rotate " + github_classic(seed=2)]
SHOWN = member_goals.scrub_text(HIDDEN[0])


def _read() -> dict[str, Any]:
    return member_goals.read_goals(_slug(ORDINARY), ORDINARY)


def _set_goal(text: str, **kw: Any) -> str:
    return member_goals.set_goal(_slug(ORDINARY), ORDINARY, text, by="user", **kw)["goal_id"]


def _set_milestones(*items: dict[str, Any]) -> list[str]:
    member_goals.set_key_results(_slug(ORDINARY), ORDINARY, list(items))
    return [k["id"] for k in _read()["key_results"]]


# ── an owner edit after the first check ──────────────────────────────────────


@pytest.mark.parametrize("edited", [True, False], ids=["edited", "same"])
def test_apply_keeps_an_owner_edit_of_only_a_hidden_part_of_a_goal(
    tmp_path: Path, _card_owner, monkeypatch, edited: bool  # noqa: F811
) -> None:
    assert member_goals.scrub_text(HIDDEN[1]) == SHOWN
    _seed()
    gid = _set_goal(HIDDEN[0])
    state = _CardState(tmp_path)
    params = {"member": ORDINARY, "long_term": "Ship it", "goal_id": gid, "heartbeat": False}
    rec = _propose_card(state, GOAL, params)
    text = HIDDEN[1] if edited else HIDDEN[0]
    calls = _write_after_card_snapshot(monkeypatch, lambda: _set_goal(text, goal_id=gid))
    status, body = _run_card(state, rec["id"], "apply")[0]
    assert calls
    if edited:
        assert (status, body["code"]) == (409, "changed_meanwhile"), body
        assert _goal(_read()) == HIDDEN[1]
    else:
        assert status == 200, body
        assert _goal(_read()) == "Ship it"


def test_apply_keeps_an_owner_edit_of_only_a_hidden_part_of_a_milestone(
    tmp_path: Path, _card_owner, monkeypatch  # noqa: F811
) -> None:
    _seed()
    _set_goal("Ship")
    (kid,) = _set_milestones({"text": HIDDEN[0], "target": "5"})
    state = _CardState(tmp_path)
    items = [{"text": "Notes out", "target": "1"}]
    rec = _propose_card(state, MILESTONES, {"member": ORDINARY, "items": items})
    edit = {"id": kid, "text": HIDDEN[1], "target": "5"}
    _write_after_card_snapshot(monkeypatch, lambda: _set_milestones(edit))
    ((status, body),) = _run_card(state, rec["id"], "apply")
    assert (status, body["code"]) == (409, "changed_meanwhile"), body
    assert [k["text"] for k in _read()["key_results"]] == [HIDDEN[1]]


def test_undo_keeps_an_owner_edit_of_only_a_hidden_part_of_a_goal(
    tmp_path: Path, _card_owner, monkeypatch  # noqa: F811
) -> None:
    _seed()
    gid = _set_goal("Ship it")
    state = _CardState(tmp_path)
    params = {"member": ORDINARY, "long_term": SHOWN, "goal_id": gid, "heartbeat": False}
    rec = _propose_card(state, GOAL, params)
    assert _run_card(state, rec["id"], "apply")[0][0] == 200
    _write_after_card_snapshot(monkeypatch, lambda: _set_goal(HIDDEN[1], goal_id=gid))
    ((status, body),) = _run_card(state, rec["id"], "undo")
    assert (status, body["code"]) == (409, "changed_meanwhile"), body
    assert _goal(_read()) == HIDDEN[1]


def test_undo_keeps_an_owner_edit_of_only_a_hidden_part_of_a_milestone(
    tmp_path: Path, _card_owner, monkeypatch  # noqa: F811
) -> None:
    _seed()
    _set_goal("Ship")
    state = _CardState(tmp_path)
    items = [{"text": SHOWN, "target": "1"}]
    rec = _propose_card(state, MILESTONES, {"member": ORDINARY, "items": items})
    assert _run_card(state, rec["id"], "apply")[0][0] == 200
    (kid,) = [k["id"] for k in _read()["key_results"]]
    edit = {"id": kid, "text": HIDDEN[1], "target": "1"}
    _write_after_card_snapshot(monkeypatch, lambda: _set_milestones(edit))
    ((status, body),) = _run_card(state, rec["id"], "undo")
    assert (status, body["code"]) == (409, "changed_meanwhile"), body
    assert [k["text"] for k in _read()["key_results"]] == [HIDDEN[1]]


# ── an owner edit between the card's write and its completion ────────────────


def _after_the_first_step(monkeypatch, act) -> None:
    """Run ``act(card record)`` once the card's first step is recorded, saved and published."""
    real, ran = card_routes._publish_committed, []

    async def publish_committed(request, rec):
        out = await real(request, rec)
        if not ran:
            ran.append(True)
            await asyncio.to_thread(act, rec)
        return out

    monkeypatch.setattr(card_routes, "_publish_committed", publish_committed)


@pytest.mark.parametrize("restart", [False, True], ids=["same-gateway", "restarted"])
@pytest.mark.parametrize("adds", [False, True], ids=["changes-a-goal", "adds-a-goal"])
def test_undo_keeps_a_hidden_edit_made_before_the_cards_heartbeat_step(
    tmp_path: Path, _card_owner, monkeypatch, adds: bool, restart: bool  # noqa: F811
) -> None:
    _seed()
    other = _set_goal(HIDDEN[0])
    gid = None if adds else _set_goal("Old goal")
    state = _CardState(tmp_path)
    text = "Then " + SHOWN
    params = {"member": ORDINARY, "long_term": text, "heartbeat": True}
    rec = _propose_card(state, GOAL, params if adds else {**params, "goal_id": gid})
    edited = "Then " + HIDDEN[1]
    shown: list[Any] = []

    def owner_edits(card: dict[str, Any]) -> None:
        shown.append(state._change_card_store.public(card))
        _set_goal(edited, goal_id=_read()["goals"][1]["id"])
        if restart:
            state._change_card_store = cards.CardStore(tmp_path / "cards.json")

    _after_the_first_step(monkeypatch, owner_edits)
    answers = _run_card(state, rec["id"], "apply")
    assert [status for status, _ in answers] == [200, 200], answers
    status, body = _run_card(state, rec["id"], "undo")[0]
    assert (status, body.get("code")) == (409, "changed_since_apply"), body
    assert [g["text"] for g in _read()["goals"]] == [HIDDEN[0], edited]
    assert _read()["goals"][0]["id"] == other
    # What the write left is raw: no answer, card or page frame carries it.
    shown.append(state._change_card_store.public(state._change_card_store.get(rec["id"])))
    assert len(shown) == 2
    out = json.dumps([shown, answers, body, state.frames], default=str)
    assert not any(github_classic(seed=n) in out for n in (1, 2))


def test_undo_keeps_a_hidden_edit_of_a_milestone_made_before_the_card_completes(
    tmp_path: Path, _card_owner, monkeypatch  # noqa: F811
) -> None:
    _seed()
    _set_goal("Ship")
    state = _CardState(tmp_path)
    items = [{"text": SHOWN, "target": "1"}]
    rec = _propose_card(state, MILESTONES, {"member": ORDINARY, "items": items})
    real = goal_routes.locked_goal_write

    async def owner_edits_after_the_lock(*a, **kw):
        out = await real(*a, **kw)
        (kid,) = [k["id"] for k in _read()["key_results"]]
        _set_milestones({"id": kid, "text": HIDDEN[1], "target": "1"})
        return out

    with monkeypatch.context() as patch:
        patch.setattr(goal_routes, "locked_goal_write", owner_edits_after_the_lock)
        assert _run_card(state, rec["id"], "apply")[0][0] == 200
    ((status, body),) = _run_card(state, rec["id"], "undo")
    assert status == 409 and body["code"] in ("changed_since_apply", "changed_meanwhile"), body
    assert [k["text"] for k in _read()["key_results"]] == [HIDDEN[1]]


def test_a_card_stored_between_its_steps_without_what_its_write_left_still_undoes(
    tmp_path: Path, _card_owner, monkeypatch  # noqa: F811
) -> None:
    _seed()
    gid = _set_goal("Old goal")
    state = _CardState(tmp_path)
    params = {"member": ORDINARY, "long_term": "Ship it", "goal_id": gid, "heartbeat": True}
    rec = _propose_card(state, GOAL, params)
    _after_the_first_step(monkeypatch, lambda card: card.update(after=None))
    assert [status for status, _ in _run_card(state, rec["id"], "apply")] == [200, 200]
    assert {status for status, _ in _run_card(state, rec["id"], "undo")} == {200}
    assert _goal(_read()) == "Old goal"


# ── the Undo of a goal the card added ────────────────────────────────────────


def _added_goal(tmp_path: Path, *, heartbeat: bool = False) -> tuple[_CardState, str, str, str]:
    """An applied card that added a goal beside one milestone: ``(state, card, goal, kr)``."""
    _seed()
    _set_goal("Old goal")
    (kid,) = _set_milestones({"text": "PRs described", "target": "27"})
    state = _CardState(tmp_path)
    params = {"member": ORDINARY, "long_term": "New goal", "heartbeat": heartbeat}
    rec = _propose_card(state, GOAL, params)
    assert {s for s, _ in _run_card(state, rec["id"], "apply")} == {200}
    return state, rec["id"], _read()["goals"][1]["id"], kid


def _link(kid: str, *gids: str) -> None:
    item = {"id": kid, "text": "PRs described", "target": "27", "goal_ids": list(gids)}
    _set_milestones(item)


@pytest.mark.parametrize("held", [False, True], ids=["in-the-set", "removed-with-its-own-undo"])
def test_undo_of_an_added_goal_is_refused_while_a_milestone_serves_it(
    tmp_path: Path, _card_owner, held: bool  # noqa: F811
) -> None:
    state, card, gid, kid = _added_goal(tmp_path)
    _link(kid, gid)
    if held:
        member_goals.remove_key_result(_slug(ORDINARY), ORDINARY, kid)
    before = _read()
    ((status, body),) = _run_card(state, card, "undo")
    assert (status, body.get("code")) == (409, HAS_MILESTONES), body
    assert _read() == before
    # The card says why, names the page that can remove the goal, and keeps its Undo.
    public = state._change_card_store.public(state._change_card_store.get(card))
    assert public["status"] == "applied" and public["plan"]["undo"]
    assert public["error"]["code"] == HAS_MILESTONES
    assert "Goals tab" in public["error"]["message"]
    # With the link gone the same Undo runs.
    if held:
        member_goals.restore_key_result(_slug(ORDINARY), ORDINARY, kid)
    _link(kid)
    assert _run_card(state, card, "undo")[0][0] == 200
    assert [g["text"] for g in _read()["goals"]] == ["Old goal"]


def test_a_link_saved_after_the_first_check_refuses_the_undo_too(
    tmp_path: Path, _card_owner, monkeypatch  # noqa: F811
) -> None:
    state, card, gid, kid = _added_goal(tmp_path)
    _write_after_card_snapshot(monkeypatch, lambda: _link(kid, gid))
    ((status, body),) = _run_card(state, card, "undo")
    assert (status, body.get("code")) == (409, HAS_MILESTONES), body
    rec = _read()
    assert [g["id"] for g in rec["goals"]][1] == gid
    assert rec["key_results"][0]["goal_ids"] == [gid]


def test_a_refused_undo_leaves_the_heartbeat_the_card_turned_on(
    tmp_path: Path, _card_owner  # noqa: F811
) -> None:
    state, card, gid, kid = _added_goal(tmp_path, heartbeat=True)
    assert _read()["schedules"]["heartbeat"] is True
    _link(kid, gid)
    status, _body = _run_card(state, card, "undo")[0]
    assert status == 409
    assert _read()["schedules"]["heartbeat"] is True


def test_a_link_saved_between_the_undos_checks_leaves_the_heartbeat_on_too(
    tmp_path: Path, _card_owner, monkeypatch  # noqa: F811
) -> None:
    """The goal goes back first, so a refusal under its lock leaves both parts as they were."""
    state, card, gid, kid = _added_goal(tmp_path, heartbeat=True)
    with monkeypatch.context() as patch:
        _write_after_card_snapshot(patch, lambda: _link(kid, gid))
        answers = _run_card(state, card, "undo")
    assert (answers[0][0], answers[0][1].get("code")) == (409, HAS_MILESTONES), answers
    assert _read()["schedules"]["heartbeat"] is True
    assert [g["id"] for g in _read()["goals"]][1] == gid
    # The link gone, one more press takes both back.
    _link(kid)
    assert {status for status, _ in _run_card(state, card, "undo")} == {200}
    assert [g["text"] for g in _read()["goals"]] == ["Old goal"]
    assert _read()["schedules"]["heartbeat"] is False


@pytest.mark.parametrize("begun", [False, True], ids=["not-begun", "one-step-done"])
def test_a_card_an_earlier_build_stored_heartbeat_first_still_undoes(
    tmp_path: Path, _card_owner, monkeypatch, begun: bool  # noqa: F811
) -> None:
    """Read back from disk, it is kept: a begun Undo in its own order, another goal first."""
    state, card, gid, _kid = _added_goal(tmp_path, heartbeat=True)
    state._change_card_store.get(card)["plan"]["undo"].reverse()
    state._change_card_store._dirty()  # so the next save writes that order
    if begun:
        _stop_the_undo_after_its_first_step(state, card, monkeypatch)
        assert _read()["schedules"]["heartbeat"] is False
        assert gid in [g["id"] for g in _read()["goals"]]
    asyncio.run(state._change_card_store.flush(strict=True))

    again = _CardState(tmp_path)
    asyncio.run(again._change_card_store.warm())
    undo = again._change_card_store.get(card)["plan"]["undo"]
    assert ["goal_id" in step["body"] for step in undo] == (
        [False, True] if begun else [True, False]
    )
    assert {status for status, _ in _run_card(again, card, "undo", start=int(begun))} == {200}
    assert again._change_card_store.get(card)["status"] == "undone"
    assert [g["text"] for g in _read()["goals"]] == ["Old goal"]
    assert _read()["schedules"]["heartbeat"] is False
    # And the finished card is read back too.
    asyncio.run(again._change_card_store.flush(strict=True))
    last = _CardState(tmp_path)._change_card_store
    asyncio.run(last.warm())
    assert last.get(card)["status"] == "undone"


def test_a_goal_unreadable_right_after_the_write_keeps_the_owners_undo(
    tmp_path: Path, _card_owner, monkeypatch  # noqa: F811
) -> None:
    """The later read, the one a card without the write's own read uses, still gives it."""
    real, failed = cards._goal_state, []

    def goal_state(member: str, kind: str) -> Any:
        if not failed and any(g["text"] == "New goal" for g in _read()["goals"]):
            failed.append(1)
            raise catalog.CardCatalogError("goals_unreadable", "the goal record cannot be read")
        return real(member, kind)

    monkeypatch.setattr(cards, "_goal_state", goal_state)
    state, card, _gid_, _kid = _added_goal(tmp_path)
    assert failed
    assert {status for status, _ in _run_card(state, card, "undo")} == {200}
    assert [g["text"] for g in _read()["goals"]] == ["Old goal"]


def test_the_goals_tab_removes_a_served_goal_and_keeps_its_links_for_undo(
    tmp_path: Path, _card_owner  # noqa: F811
) -> None:
    """What the refusal tells the owner to do loses nothing."""
    _state, _card, gid, kid = _added_goal(tmp_path)
    _link(kid, gid)
    member_goals.remove_goal(_slug(ORDINARY), ORDINARY, gid)
    member_goals.restore_goal(_slug(ORDINARY), ORDINARY, gid)
    assert _read()["key_results"][0]["goal_ids"] == [gid]


# ── hiding a card whose Undo runs ────────────────────────────────────────────


@pytest.mark.parametrize("over_the_api", [False, True], ids=["dashboard", "owner-api"])
def test_a_card_whose_undo_is_running_cannot_be_hidden(
    goal_card, over_the_api: bool  # noqa: F811
) -> None:
    def hide() -> tuple[int, Any]:
        if over_the_api:
            return _decide(goal_card, {"decision": "dismiss"})[:2]
        return _send(goal_card["state"], "POST", f"/api/cards/{goal_card['id']}/dismiss")[:2]

    def listed() -> int:
        return len(_send(goal_card["state"], "GET", "/v1/crew/owner/cards")[1]["cards"])

    assert _decide(goal_card, {"decision": "apply"})[0] == 200
    store = goal_card["state"]._change_card_store
    rec = store.get(goal_card["id"])
    store.begin_step(rec, revision=rec["revision"], op="undo", index=0)
    status, body = hide()
    error = body.get("error")
    code = error.get("code") if isinstance(error, dict) else body.get("code")
    assert (status, code) == (409, "card_busy"), body
    # The Undo fails: the owner still sees the card, its reason and its Undo.
    store.record_failure(
        rec, op="undo", index=0, status=500, body={"code": "goals_write_failed", "error": "x"}
    )
    asyncio.run(store.flush(strict=True))
    assert listed() == 1
    # Once nothing runs, it can be hidden as before.
    assert hide()[0] == 200
    assert listed() == 0


def _undo_after_one_step(tmp_path: Path) -> tuple[_CardState, cards.CardStore, dict[str, Any]]:
    """An applied card whose two-step Undo recorded its first step."""
    state, card, _gid_, _kid = _added_goal(tmp_path, heartbeat=True)
    store = state._change_card_store
    rec = store.get(card)
    assert len(rec["plan"]["undo"]) == 2
    store.begin_step(rec, revision=rec["revision"], op="undo", index=0)
    assert store.record_success(rec, op="undo", index=0, evidence={}) == "more"
    return state, store, rec


def test_a_card_between_two_steps_of_its_undo_cannot_be_hidden(
    tmp_path: Path, _card_owner  # noqa: F811
) -> None:
    _state, store, rec = _undo_after_one_step(tmp_path)
    with pytest.raises(cards.CardError) as refused:
        store.dismiss(rec)
    assert (refused.value.status, refused.value.code) == (409, "card_busy")
    assert not rec.get("dismissed")
    store.begin_step(rec, revision=rec["revision"], op="undo", index=1)
    store.record_success(rec, op="undo", index=1, evidence={})
    store.complete_undo(rec)
    assert store.dismiss(rec)["dismissed"] is True


def test_a_card_not_finished_yet_cannot_be_hidden(
    tmp_path: Path, _card_owner  # noqa: F811
) -> None:
    """Waiting, with its first write running, and between its two writes."""
    _seed()
    state = _CardState(tmp_path)
    params = {"member": ORDINARY, "long_term": "New goal", "heartbeat": True}
    rec = _propose_card(state, GOAL, params)
    store = state._change_card_store
    rec = store.get(rec["id"])

    def refused() -> str:
        with pytest.raises(cards.CardError) as why:
            store.dismiss(rec)
        assert not rec.get("dismissed")
        return why.value.code

    assert (rec["status"], refused()) == ("pending", "card_open")
    store.begin_step(rec, revision=rec["revision"], op="apply", index=0)
    assert (rec["status"], refused()) == ("applying", "card_open")
    assert store.record_success(rec, op="apply", index=0, evidence={}) == "more"
    assert (rec["status"], refused()) == ("applying", "card_open")


@pytest.mark.parametrize("step", [0, 1])
def test_an_undo_step_that_cannot_be_saved_changes_nothing_and_can_be_pressed_again(
    tmp_path: Path, _card_owner, monkeypatch, step: int  # noqa: F811
) -> None:
    state, card, _gid_, _kid = _added_goal(tmp_path, heartbeat=True)
    real = cards._write_locked

    def full(path: Path, payload: str) -> None:
        stored = next(c for c in json.loads(payload)["cards"] if c["id"] == card)
        if (stored.get("inflight") or {}).get("step") == step:
            raise OSError("disk full")
        real(path, payload)

    with monkeypatch.context() as patch:
        patch.setattr(cards, "_write_locked", full)
        answers = _run_card(state, card, "undo")
    assert [status for status, _ in answers] == [200] * step + [503]
    assert len(_read()["goals"]) == 2 - step
    assert _read()["schedules"]["heartbeat"] is True
    rec = state._change_card_store.get(card)
    assert (rec["status"], rec["inflight"]) == ("applied", None)
    assert {status for status, _ in _run_card(state, card, "undo", start=step)} == {200}
    assert [g["text"] for g in _read()["goals"]] == ["Old goal"]
    assert _read()["schedules"]["heartbeat"] is False


def _stop_the_undo_after_its_first_step(state: _CardState, card: str, monkeypatch: Any) -> None:
    """Undo *card*, its second step withdrawn before its write."""

    async def cut(*_a: Any, **_kw: Any) -> bool:
        raise asyncio.CancelledError

    with monkeypatch.context() as patch:
        patch.setattr(cards, "resumed_undo_is_stale", cut)
        with contextlib.suppress(BaseException):
            _run_card(state, card, "undo")


@pytest.mark.parametrize("off_by_hand", [False, True], ids=["on", "turned-off-by-hand"])
def test_an_undo_stopped_between_its_steps_goes_on_after_a_restart(
    tmp_path: Path, _card_owner, monkeypatch, off_by_hand: bool  # noqa: F811
) -> None:
    """What the owner saved between the steps stays, and the rest of the Undo runs."""
    state, card, gid, _kid = _added_goal(tmp_path, heartbeat=True)
    _stop_the_undo_after_its_first_step(state, card, monkeypatch)
    assert gid not in [g["id"] for g in _read()["goals"]]
    assert _read()["schedules"]["heartbeat"] is True
    owners = _set_goal("The owner's own goal")
    if off_by_hand:
        member_goals.set_schedules(_slug(ORDINARY), ORDINARY, {"heartbeat": False})

    again = _CardState(tmp_path)
    store = again._change_card_store
    asyncio.run(store.warm())
    rec = store.get(card)
    public = store.public(rec)
    assert (rec["status"], rec["inflight"], public["undo_resume"]["step"]) == ("applied", None, 1)
    with pytest.raises(cards.CardError):
        store.dismiss(rec)
    # The page goes on from the step the card names.
    assert [status for status, _ in _run_card(again, card, "undo", start=1)] == [200]
    assert store.get(card)["status"] == "undone"
    assert owners in [g["id"] for g in _read()["goals"]]
    assert _read()["schedules"]["heartbeat"] is False
    assert store.dismiss(rec)["dismissed"] is True


def test_an_undo_that_removed_the_last_goal_leaves_a_later_heartbeat_alone(
    tmp_path: Path, _card_owner, monkeypatch  # noqa: F811
) -> None:
    """The last goal took the Heartbeat with it, so nothing of the Undo is left to run."""
    _seed()
    state = _CardState(tmp_path)
    params = {"member": ORDINARY, "long_term": "New goal", "heartbeat": True}
    card = _propose_card(state, GOAL, params)["id"]
    assert {status for status, _ in _run_card(state, card, "apply")} == {200}
    _stop_the_undo_after_its_first_step(state, card, monkeypatch)
    assert _read()["goals"] == [] and _read()["schedules"]["heartbeat"] is False
    # The owner starts over by hand; pressing the card again changes nothing.
    _set_goal("The owner's own goal")
    member_goals.set_schedules(_slug(ORDINARY), ORDINARY, {"heartbeat": True})
    assert {status for status, _ in _run_card(state, card, "undo", start=1)} == {200}
    assert state._change_card_store.get(card)["status"] == "undone"
    assert _read()["schedules"]["heartbeat"] is True


@pytest.mark.parametrize("end", ["withdrawn", "refused", "failed"])
@pytest.mark.parametrize("step", [0, 1])
def test_an_undo_that_ended_leaves_the_card_free_to_hide(
    tmp_path: Path, _card_owner, end: str, step: int  # noqa: F811
) -> None:
    state, store, rec = _undo_after_one_step(tmp_path)
    if step == 0:
        rec.update(undo_evidence=[], progress=None)
    revert = store.snapshot(rec)
    store.begin_step(rec, revision=rec["revision"], op="undo", index=step)
    if end == "withdrawn":
        store.abort_step(rec)
    elif end == "refused":
        request = SimpleNamespace(app={"state": state})
        assert asyncio.run(card_routes._undo_refused(request, rec, revert)).status == 409
    else:
        store.record_failure(rec, op="undo", index=step, status=500, body={})
    if end == "withdrawn" and step == 1:
        # Nothing was decided: the rest of the Undo waits for the person's press.
        with pytest.raises(cards.CardError):
            store.dismiss(rec)
    else:
        assert store.dismiss(rec)["dismissed"] is True
