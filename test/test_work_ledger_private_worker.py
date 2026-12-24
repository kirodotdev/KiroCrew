"""An incognito or temporary worker a conductor dispatched reads its brief and reports.

``work_brief`` and ``work_report`` admit an open private session that is the bound
worker of an item (``work_ledger_caller._caller_key(private_worker=True)``). Every
other ledger route, and a private session with no binding, is still refused
``restricted_session``.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_work_ledger_tools import (  # noqa: F401 -- the autouse fixtures register by import
    _SLOTS,
    CONDUCTOR_A,
    WORKER_A,
    WORKER_B,
    _brief,
    _clean_slots,
    _isolated_home,
    _open_route,
    _read,
    _record,
    _report,
    _req,
    two_by_two,
)

from kiro_crew import work_ledger as wl
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.dashboard.handlers.work_ledger_refusals import _refuse_403

PRIVATE = {WORKER_A, "chat-unbound"}


@pytest.fixture
def private_sessions(monkeypatch):
    """WORKER_A and chat-unbound run temporary; recognition refuses them as it would."""

    async def _recognize(state: Any, sk: str, *a: Any, **k: Any):
        if sk in PRIVATE:
            return _refuse_403("restricted_session", "restricted")
        return None

    monkeypatch.setattr(routes, "_recognize_session", _recognize)
    monkeypatch.setattr(
        routes,
        "_is_restricted_session",
        lambda state, request: (request.headers.get("X-Session-Key") in PRIVATE),
    )


def _make_private(key: str) -> None:
    _SLOTS[key].memory_mode = "temporary"


@pytest.mark.asyncio
async def test_a_bound_private_worker_reads_its_brief_and_reports(private_sessions):
    ids = await two_by_two()
    _make_private(WORKER_A)

    status, brief = await _brief(WORKER_A)
    assert status == 200, brief
    status, body = await _report(WORKER_A, {"status": "progress", "summary": "moving"})
    assert status == 200, body
    item = wl.read_work_item(CONDUCTOR_A, ids["item_a"])
    assert item is not None and item.summary == "moving"


@pytest.mark.asyncio
async def test_a_private_worker_gets_no_other_ledger_route(private_sessions):
    await two_by_two()
    _make_private(WORKER_A)

    for call in (_read(WORKER_A), _record(WORKER_A, {"action": "goal", "goal": "g", "round": 1})):
        status, body = await call
        assert status == 403, body
        assert body["code"] == "restricted_session"


@pytest.mark.asyncio
async def test_an_unbound_private_session_is_still_refused(private_sessions):
    await two_by_two()
    _SLOTS["chat-unbound"] = type(_SLOTS[WORKER_B])(created_by=CONDUCTOR_A)
    _make_private("chat-unbound")

    for call in (
        _brief("chat-unbound"),
        _report("chat-unbound", {"status": "done", "summary": "x"}),
    ):
        status, body = await call
        assert status == 403, body
        assert body["code"] == "restricted_session"


@pytest.mark.asyncio
async def test_a_bound_restricted_session_that_is_not_private_is_still_refused(private_sessions):
    """A restricted key on a persistent slot (a guest tab, a privacy flag) is not admitted."""
    await two_by_two()

    status, body = await _report(WORKER_A, {"status": "done", "summary": "x"})
    assert status == 403, body
    assert body["code"] == "restricted_session"


@pytest.mark.asyncio
async def test_an_incognito_worker_is_not_admitted(private_sessions):
    await two_by_two()
    _SLOTS[WORKER_A].memory_mode = "incognito"

    status, body = await _brief(WORKER_A)
    assert status == 403, body
    assert body["code"] == "restricted_session"


@pytest.mark.asyncio
async def test_a_private_worker_report_is_readmitted_for_its_replay(private_sessions):
    await two_by_two()
    _make_private(WORKER_A)
    request = _req("POST", "/api/work-ledger/report", body={}, sk=WORKER_A)

    refusal = await routes._readmit_caller(request, "work_report", {})

    assert refusal is None


@pytest.mark.asyncio
async def test_an_unreadable_binding_is_a_retryable_503_not_a_privacy_refusal(
    private_sessions, monkeypatch
):
    await two_by_two()
    _make_private(WORKER_A)

    def _unreadable(_sk: str) -> bool:
        raise OSError("EIO")

    monkeypatch.setattr(routes, "session_is_bound_worker", _unreadable, raising=False)
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.work_ledger_caller.session_is_bound_worker", _unreadable
    )

    for call in (_brief(WORKER_A), _report(WORKER_A, {"status": "done", "summary": "x"})):
        status, body = await call
        assert status == 503, body
        assert body["code"] == "ledger_unreadable"
