"""A batch dispatch's workers follow the dispatching chat's own YOLO.

Driven through the dispatch route, the start queue and the real ``create_session``, as a
one-item dispatch's worker is linked by the create route: only for the owner's running
turn, and read live from the chat that asked. Only the seed's delivery, which would start
a model turn, is recorded instead.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
)
from test_batch_restart_real_writes import _live_crew_log  # noqa: F401 -- an autouse fixture
from test_chat_yolo import _boot, home  # noqa: F401 -- home is a fixture
from test_work_dispatch_handover import _Cut, cut  # noqa: F401 -- cut is a fixture

from kiro_crew.dashboard import chat_yolo, effective_mode
from kiro_crew.dashboard import work_dispatch_batch as batch
from kiro_crew.dashboard.handlers import fabric_work_ledger_conductor as fabric

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


@pytest.fixture
def lead(home: Path, _live_crew_log: None, cut: _Cut) -> _Cut:  # noqa: F811
    """A conductor with a goal, whose turn the owner opened and whose YOLO is on."""
    _boot()
    chat_yolo.set_available(True)
    asyncio.run(cut.record("goal", goal="g", round=1))
    assert chat_yolo.arm(cut.key, cut.lead.key)
    return cut


def _turn(lead: _Cut, *, running: bool = True, follows: bool = True) -> None:  # noqa: F811
    lead.lead._turn_admission_reserved = running
    lead.lead._turn_mode_opener = running and follows


def _call(lead: _Cut, body: dict[str, Any]) -> None:  # noqa: F811
    """One dispatch call in the conductor's turn, which ends before any start runs."""
    app = web.Application()
    app["state"] = lead.state
    request = make_mocked_request(
        "POST", "/api/work-ledger/dispatch", app=app, headers={"X-Session-Key": lead.key}
    )
    request["internal_auth"] = True
    request.json = AsyncMock(return_value=body)  # type: ignore[method-assign]

    async def run() -> None:
        reply = await fabric.api_work_dispatch_batch(request)
        assert reply.status == 200, reply.text
        _turn(lead, running=False)
        await asyncio.gather(*list(batch._TASKS))

    asyncio.run(run())


def _dispatch(lead: _Cut, n: int) -> None:  # noqa: F811
    _call(
        lead,
        {
            "title": "w {{n}}",
            "acceptance": {"kind": "human_approval"},
            "agent": "kirocrew-worker",
            "seed": "do {{n}}",
            "items": [{"n": str(i)} for i in range(n)],
        },
    )


def _workers(lead: _Cut) -> list[Any]:  # noqa: F811
    return [slot for slot in lead.state._slots.values() if slot is not lead.lead]


def _covered(lead: _Cut) -> list[bool]:  # noqa: F811
    return [effective_mode.chat_yolo_reaches(slot) for slot in _workers(lead)]


def test_every_worker_of_a_batch_follows_the_yolo_of_the_chat_that_asked(lead):
    _turn(lead)
    _dispatch(lead, 6)  # more than run at once, so starts overlap and starts follow others

    assert _covered(lead) == [True] * 6

    chat_yolo.end(lead.key)
    assert _covered(lead) == [False] * 6


@pytest.mark.parametrize("turn", [{"running": False}, {"follows": False}], ids=["none", "a-cards"])
def test_a_batch_that_is_not_the_owners_ask_lends_nothing(lead, turn):
    _turn(lead, **turn)
    _dispatch(lead, 2)

    assert _covered(lead) == [False, False]


def test_a_retry_links_the_workers_it_opens(lead, monkeypatch):
    with monkeypatch.context() as patched:  # the first call's starts are lost
        patched.setattr(batch, "spawn", lambda coro, *_a, **_k: coro.close())
        _turn(lead)
        _dispatch(lead, 2)
    batch.STARTS._queued.clear()
    assert _workers(lead) == []

    _turn(lead)
    _call(lead, {"retry_unbound": True})

    assert _covered(lead) == [True, True]


@pytest.mark.parametrize("outside", [False, True])
@pytest.mark.parametrize("clean", [True, False])
def test_a_retry_says_whether_the_chat_that_asked_is_clean(lead, monkeypatch, clean, outside):
    """A clean chat vouches for its own text, which leaves the worker's wakes its own."""
    with monkeypatch.context() as patched:
        patched.setattr(batch, "spawn", lambda coro, *_a, **_k: coro.close())
        patched.setattr(fabric, "sender_is_outside", lambda *_a: outside)
        _turn(lead)
        _dispatch(lead, 1)
    batch.STARTS._queued.clear()
    said: list[bool] = []

    def spawn(coro, sender_clean=False, lender=None):
        coro.close()
        said.append(sender_clean)

    monkeypatch.setattr(batch, "spawn", spawn)
    monkeypatch.setattr(fabric, "wake_mark_is_clean", lambda *_a: clean)
    _turn(lead)
    _call(lead, {"retry_unbound": True})

    assert said == [clean and not outside]


def test_a_retry_of_text_the_crew_did_not_write_links_nothing(lead, monkeypatch):
    with monkeypatch.context() as patched:
        patched.setattr(batch, "spawn", lambda coro, *_a, **_k: coro.close())
        patched.setattr(fabric, "sender_is_outside", lambda *_a: True)
        _turn(lead)
        _dispatch(lead, 1)
    batch.STARTS._queued.clear()

    _turn(lead)
    _call(lead, {"retry_unbound": True})

    assert _covered(lead) == [False]
