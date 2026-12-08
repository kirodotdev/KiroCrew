"""A worker whose question or blocker was answered does not wait on its conductor.

``GET /api/chat/slots/{root}/crew-workers`` groups a worker by its ledger item. A
``blocked`` / ``question`` report waits on the conductor (``with_conductor``, shown as
"Waiting on the main chat", or "Waiting on <Bot>" for a Bot), but only until it is
answered: the conductor's ``decide`` (which a conductor's ``session_send`` to the
waiting worker stamps by itself), or a decision or a person's ``steer`` after the
report on the item's event tail. That is the ledger's own hand-back rule
(``work_ledger_board.answered_since_report``, the Board's ``onConductor`` and the
stale rule ``work_ledger_rules._worker_owns_next_move``): once answered, the next
move is the worker's.

The list reads the real work-ledger store here; only the gate, the closed-worker
walk and the loop probe are stubbed. Store calls run off the event loop, as the
handlers make them. Nothing waits on a clock.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew import crew_mode
from kiro_crew import work_ledger as wl
from kiro_crew.dashboard.handlers import crew_workers, work_ledger_board

ROOT = "root"
ITEM = "it_0000a001"


@pytest.fixture(autouse=True)
def _world(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    async def _allow(*_a: Any, **_k: Any) -> None:
        return None

    _floor_monkeypatch.setattr(crew_mode, "_known_roots", set())
    _floor_monkeypatch.setattr(crew_mode, "persisted_parents", lambda: {})
    _floor_monkeypatch.setattr(crew_workers, "_deny_app_caller", _allow)
    _floor_monkeypatch.setattr(crew_workers, "require_owner_dashboard_request", _allow)
    _floor_monkeypatch.setattr(crew_workers, "_closed_workers", lambda root, live: [])
    _floor_monkeypatch.setattr(crew_workers, "_looping", lambda key: False)


def _state() -> Any:
    rows = [
        {"key": ROOT, "agent": "kirocrew-conductor", "title": "Root", "running": False},
        {"key": "w1", "agent": "kirocrew", "title": "Fix it", "created_by": ROOT},
    ]

    async def serialize_slots_yielding(**_k: Any) -> list[dict[str, Any]]:
        out = [dict(r) for r in rows]
        crew_mode.stamp_rows(out)
        return out

    return SimpleNamespace(
        serialize_slots_yielding=serialize_slots_yielding,
        get_slot=lambda key: None,
        conversation_log=None,
        _slots={r["key"]: object() for r in rows},
    )


async def _group_of_w1() -> str:
    app = web.Application()
    app["state"] = _state()
    req = make_mocked_request("GET", "/x", app=app, match_info={"slot": ROOT})
    resp = await crew_workers.api_crew_workers(req)
    assert resp.status == 200, resp.text
    workers = {w["key"]: w for w in json.loads(resp.text)["workers"]}
    assert workers["w1"]["ledger_item"] == ITEM
    return workers["w1"]["group"]


def _ask(status: str) -> None:
    wl.ensure_conductor(ROOT)
    wl.create_bound_item(
        ROOT, ITEM, title="Fix the flaky test", acceptance={}, decision="", worker_session_key="w1"
    )
    wl.apply_worker_report(ROOT, ITEM, status=status, summary="Which branch should I target?")


async def _asked(status: str = "question") -> None:
    await asyncio.to_thread(_ask, status)


async def _decide() -> None:
    await asyncio.to_thread(
        wl.apply_conductor_action, ROOT, "decide", item_id=ITEM, decision="Target main"
    )


@pytest.mark.asyncio
async def test_an_unanswered_question_waits_on_the_conductor() -> None:
    await _asked()
    assert await _group_of_w1() == "with_conductor"


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["question", "blocked"])
async def test_a_report_the_conductor_answered_is_the_workers_move(status: str) -> None:
    """The conductor's ``decide`` (also what its ``session_send`` hand-back stamps)."""
    await _asked(status)
    # Read once first, so the kept answer must follow the ledger write.
    assert await _group_of_w1() == "with_conductor"
    await _decide()
    item = await asyncio.to_thread(wl.read_work_item, ROOT, ITEM)
    assert wl._decided_after_report(item) is not None
    assert await _group_of_w1() == "waiting", (
        "the conductor answered the worker's report, yet the Crew list still files the "
        "worker under 'Waiting on the main chat'"
    )


@pytest.mark.asyncio
async def test_a_question_the_person_answered_from_the_side_panel_is_the_workers_move() -> None:
    """The steer route records the person's answer as one ``steer`` event on the item
    (``person_steer``); the Board counts it as the answer."""
    await _asked()
    assert await _group_of_w1() == "with_conductor"
    assert await asyncio.to_thread(wl.apply_person_steer, ROOT, ITEM, "Target main") is not None
    assert await _group_of_w1() == "waiting", (
        "the person answered the worker's question from the Crew panel, yet the list "
        "still files the worker under 'Waiting on the main chat'"
    )


@pytest.mark.asyncio
async def test_an_unreadable_event_tail_leaves_the_stamps_to_decide(
    _floor_monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _unreadable(*_a: Any, **_k: Any) -> list[Any]:
        raise OSError("event log unreadable")

    _floor_monkeypatch.setattr(work_ledger_board, "_tail_events", _unreadable)
    await _asked()
    assert await _group_of_w1() == "with_conductor"
    await _decide()
    assert await _group_of_w1() == "waiting"


@pytest.mark.asyncio
async def test_a_new_question_after_the_answer_waits_on_the_conductor_again() -> None:
    """Same second or not: only an answer AFTER the newest report answers it."""
    await _asked()
    await _decide()
    await asyncio.to_thread(
        wl.apply_worker_report, ROOT, ITEM, status="question", summary="And which reviewer?"
    )
    assert await _group_of_w1() == "with_conductor"


def _remote_progress(_floor_monkeypatch: pytest.MonkeyPatch) -> str:
    """The progress of ITEM placed on a peer crew, read from ROOT's own ledger."""
    item = wl.read_work_item(ROOT, ITEM)
    assert item is not None
    item.worker_instance_id = "inst-1"
    _floor_monkeypatch.setattr(work_ledger_board, "task_records", lambda key: (None, [item]))
    facts = crew_workers._ledger_items(ROOT)[crew_workers.REMOTE_KEY_PREFIX + ITEM]
    return facts.progress


def test_a_remote_workers_answered_report_is_its_move(
    _floor_monkeypatch: pytest.MonkeyPatch,
) -> None:
    _ask("question")
    assert _remote_progress(_floor_monkeypatch) == crew_workers.GROUP_WITH_CONDUCTOR
    wl.apply_conductor_action(ROOT, "decide", item_id=ITEM, decision="Target main")
    assert _remote_progress(_floor_monkeypatch) == ""
