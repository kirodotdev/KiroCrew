"""A ledger-dispatch create that fails after taking its rate exemption gives it back."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from chat_test_helpers import _make_state
from member_memory_helpers import make_request

from kiro_crew import fabric_session_create as fab
from kiro_crew import work_ledger
from kiro_crew.dashboard import create_rate_limit
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.handlers.session_control import api_session_control_create
from kiro_crew.dashboard.session_control_parts import session_create

ITEM = "it_open"


@pytest.fixture(autouse=True)
def _fresh_create_budget():
    create_rate_limit.reset_for_tests()
    yield
    create_rate_limit.reset_for_tests()


def _post(tmp_path, monkeypatch, body: dict, *, boom: bool = False):
    """The create route as an internal caller; (response, exception, taken, used_after)."""
    monkeypatch.setattr(
        work_ledger,
        "read_work_item",
        lambda _c, _i: SimpleNamespace(is_terminal=False, worker_session_key=""),
    )
    taken: list[bool] = []
    real = fab._ledger_dispatch_exempt

    async def _spy(*args):
        taken.append(await real(*args))
        return taken[-1]

    monkeypatch.setattr(fab, "_ledger_dispatch_exempt", _spy)
    if boom:

        async def _raise():
            raise RuntimeError("boom")

        monkeypatch.setattr(session_create, "prewarm_enabled_check", _raise)
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1")

    async def go():
        request = make_request(
            state,
            "/api/session-control/create",
            body={"title": "worker", "ledger_item_id": ITEM, **body},
            internal=True,
            session=slot_history_key(caller),
        )
        try:
            return await api_session_control_create(request), None
        except Exception as exc:  # noqa: BLE001 - the route's own escape is the subject
            return None, exc

    response, exc = asyncio.run(go())
    return response, exc, taken, dict(fab._LEDGER_EXEMPT_USED)


def test_a_late_refusal_gives_the_exemption_back(tmp_path, monkeypatch, runtime_fabric_on):
    response, exc, taken, used = _post(tmp_path, monkeypatch, {"agent_kind": "bogus"})
    assert exc is None
    assert (response.status, json.loads(response.text)["code"]) == (400, "invalid_agent_kind")
    assert taken == [True]
    assert used == {}


def test_another_exception_gives_the_exemption_back_and_escapes_as_it_did(
    tmp_path, monkeypatch, runtime_fabric_on
):
    response, exc, taken, used = _post(tmp_path, monkeypatch, {}, boom=True)
    assert response is None
    assert type(exc) is RuntimeError and str(exc) == "boom"
    assert taken == [True]
    assert used == {}


def test_off_the_same_exception_escapes_the_same_and_takes_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    response, exc, taken, used = _post(tmp_path, monkeypatch, {}, boom=True)
    assert response is None
    assert type(exc) is RuntimeError and str(exc) == "boom"
    assert taken == []
    assert used == {}


def test_a_release_names_only_what_its_own_create_took(tmp_path, monkeypatch, runtime_fabric_on):
    state = _make_state(tmp_path)
    state.get_or_create_slot("chat-1")
    key = slot_history_key(state.get_slot("chat-1"))
    pair = ("chat-1", ITEM)
    monkeypatch.setitem(fab._LEDGER_EXEMPT_USED, pair, None)
    monkeypatch.setitem(fab._LEDGER_EXEMPT_USED, ("chat-1", "it_other"), None)
    fab._EXEMPT_TAKEN.set(pair)
    fab.release_ledger_exempt(state, key, "it_other")  # not this create's item
    assert pair in fab._LEDGER_EXEMPT_USED
    fab.release_ledger_exempt(state, key, "")
    assert pair not in fab._LEDGER_EXEMPT_USED
    assert ("chat-1", "it_other") in fab._LEDGER_EXEMPT_USED
    # A later create of the same item took the pair again: this create's second
    # release has nothing of its own to give back.
    monkeypatch.setitem(fab._LEDGER_EXEMPT_USED, pair, None)
    fab.release_ledger_exempt(state, key, "")
    assert pair in fab._LEDGER_EXEMPT_USED
    assert ("chat-1", "it_other") in fab._LEDGER_EXEMPT_USED
