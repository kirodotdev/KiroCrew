# SPDX-License-Identifier: Apache-2.0
"""Who a Bot's goals read tells of the owner's wakes: the machine owner and a remote owner
credential, and nobody else the same handler answers."""

from __future__ import annotations

import asyncio
import json
import math
import threading
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from chat_test_helpers import _make_state
from member_goals_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    ORDINARY,
    _quiet_sel,
    _seed,
)
from open_slots_persistence_helpers import _seed_session
from shared_crew_host_isolation import host_isolation  # noqa: F401
from test_crew_api_owner_remote import CREDENTIAL
from test_member_goals_spend import _bind, _entry, _state
from test_shared_crew_teammate_owner_access import OWNER, TEAMMATES, _publish
from test_wake_lineage import quiet

from kiro_crew import members as members_mod
from kiro_crew import session_ledger, work_ledger
from kiro_crew.crew_log import projection, slot_prime
from kiro_crew.dashboard import owed_tabs, wake_lineage
from kiro_crew.dashboard.crew_api_owner_remote import REMOTE_KEY
from kiro_crew.dashboard.handlers import member_goals as goal_routes
from kiro_crew.dashboard.handlers import members
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.shared_crew import owner
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, await_until

pytestmark = pytest.mark.usefixtures("host_isolation")
FIELDS = {"wakes", "wakes_omitted", "no_wake_credits"}


@pytest.fixture
def slug(tmp_path, _floor_monkeypatch: pytest.MonkeyPatch) -> str:
    _floor_monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    owner.set_owner_subject(OWNER)
    _seed()
    charges = [
        _entry("work/recorded", {"action": "create", "slot": "x", "item_id": "1", "wake_ref": "a"}),
        _entry("work/charged", {"by": "w", "closer": "u:1", "credits": 2.0, "wake_ref": "a"}),
        _entry("work/charged", {"by": "w", "closer": "u:2", "credits": 1.0}),
    ]
    _floor_monkeypatch.setattr(
        projection, "read_slot_state", lambda *_a, **_kw: (_state(charges), 1)
    )
    return _bind(ORDINARY)


def _read(slug: str, who: str, remote: bool = False) -> dict[str, Any]:
    state = SimpleNamespace(owner_id=OWNER, conversation_log=None, _slots={})
    state.get_slot = state._slots.get
    return asyncio.run(_goals(state, slug, who, remote))


async def _goals(state: Any, slug: str, who: str, remote: bool = False) -> dict[str, Any]:
    route = "/v1/crew/owner/bots/{slug}/goals" if remote else "/api/members/{slug}/goals"
    app = web.Application()
    app["state"] = state
    path = route.replace("{slug}", slug) + f"?member={ORDINARY}"
    request = make_mocked_request("GET", path, app=app, match_info={"slug": slug})
    _publish(request, who)
    if remote:
        request["app"] = request["user"] = f"owner-remote:{CREDENTIAL.grant_id}"
        request[REMOTE_KEY] = CREDENTIAL
    response = await goal_routes.api_member_goals_get(request)
    assert isinstance(response, web.Response) and response.body is not None
    assert response.status == 200, response.body
    return json.loads(response.body)["spend"]


def test_the_machine_owner_is_told(slug: str) -> None:
    spend = _read(slug, "owner")
    [row] = spend["wakes"]
    assert (row["wake_ref"], row["credits"], row["running"]) == ("a", 2.0, False)
    assert spend["wakes_omitted"] == 0 and spend["no_wake_credits"] == 1.0


@pytest.mark.parametrize("who", TEAMMATES)
def test_a_teammate_is_not(slug: str, who: str, _floor_monkeypatch) -> None:
    async def admit(*_a: Any, **_kw: Any) -> bool:
        return True

    _floor_monkeypatch.setattr(members, "_teammate_admitted", admit)
    spend = _read(slug, who)
    assert "status" in spend and not FIELDS & spend.keys()


def test_a_remote_owner_credential_is_told(slug: str, _floor_monkeypatch) -> None:
    _floor_monkeypatch.setattr(goal_routes, "admitted", lambda _request: CREDENTIAL)

    async def passes(*_a: Any, **_kw: Any) -> None:
        return None

    _floor_monkeypatch.setattr(goal_routes, "require_owner_dashboard_request", passes)
    _floor_monkeypatch.setattr(members, "_deny_app_caller", passes)
    assert FIELDS <= _read(slug, "owner", remote=True).keys()


def test_a_running_read_that_fails_leaves_the_fields_out(slug: str, _floor_monkeypatch) -> None:
    """``running: false`` would read as the end of the work."""

    async def broken(*_a: Any) -> set[str]:
        raise OSError("disk")

    _floor_monkeypatch.setattr(wake_lineage, "running_wakes", broken)
    spend = _read(slug, "owner")
    assert "status" in spend and not FIELDS & spend.keys()


@pytest.fixture
def worker(slug: str, tmp_path, monkeypatch) -> Any:
    """A gateway whose start could not read the chat of the worker of wake ``a``."""
    monkeypatch.setattr(wake_lineage, "READ_WAIT_SECONDS", FALLBACK_TIMEOUT_SECS)
    binding = members_mod.read_dm_binding(slug)
    assert binding is not None
    board = session_ledger.ledger_key(binding["slot_key"])
    work_ledger.ensure_conductor(board)
    made = work_ledger.apply_conductor_action(
        board, "create", title="t", acceptance={"kind": "human_approval"}, wake_ref="a"
    )
    work_ledger.apply_conductor_action(
        board, "bind", item_id=made["item"].item_id, worker_session_key="chat-w1"
    )
    state = _make_state(tmp_path / "sessions")
    state.owner_id, state.crons = OWNER, None
    quiet(state)
    _seed_session(state, "chat-w1")
    owed = owed_tabs._owed_of(state)
    owed.unread = {"chat-w1"}
    # The last read found no file, and the pause after it does not run out.
    owed.tried["chat-w1"] = (None, math.inf)
    return state


@pytest.mark.asyncio
async def test_a_chat_file_that_does_not_answer_holds_no_goals_read(
    slug: str, worker: Any, monkeypatch
) -> None:
    log, go, looks = worker.conversation_log, threading.Event(), []
    real = log.file_identity

    def stalled(key: str) -> Any:
        looks.append(key)
        go.wait()
        return real(key)

    monkeypatch.setattr(log, "file_identity", stalled)
    owed = owed_tabs._owed_of(worker)
    try:
        for _ in range(3):
            [row] = (await _goals(worker, slug, "owner"))["wakes"]
            assert row["running"] is True
            await async_wait_until(lambda: looks, describe=lambda: looks)
        look = owed.checking["chat-w1"]
        assert len(looks) == 1 and not look.done()
    finally:
        go.set()
    # The file answers again: the chat comes back, and its worker does nothing now.
    await await_until(look, what="the look at the file")
    if task := owed.rereading.get("chat-w1"):
        await await_until(task, what="the read behind the goals read")
    assert worker.get_slot("chat-w1") is not None
    [row] = (await _goals(worker, slug, "owner"))["wakes"]
    assert row["running"] is False


@pytest.mark.asyncio
async def test_a_work_ledger_that_does_not_answer_leaves_the_fields_out_and_holds_one_thread(
    slug: str, worker: Any, monkeypatch
) -> None:
    go, reads = threading.Event(), []
    real = work_ledger.read_bound_wake

    def stalled(key: str, **kwargs: Any) -> Any:
        reads.append(key)
        go.wait()
        return real(key, **kwargs)

    monkeypatch.setattr(work_ledger, "read_bound_wake", stalled)
    monkeypatch.setattr(owed_tabs, "read_again_if_due", lambda *_a: None)
    with monkeypatch.context() as at_once:
        at_once.setattr(wake_lineage, "READ_WAIT_SECONDS", 0)
        try:
            for _ in range(3):
                spend = await _goals(worker, slug, "owner")
                assert "status" in spend and not FIELDS & spend.keys()
                await async_wait_until(lambda: reads, describe=lambda: reads)
            assert len(reads) == 1
        finally:
            go.set()
    [row] = (await _goals(worker, slug, "owner"))["wakes"]
    assert row["running"] is True


@pytest.mark.asyncio
async def test_a_task_store_that_does_not_answer_leaves_only_the_fields_out_and_holds_one_read(
    slug: str, worker: Any, monkeypatch
) -> None:
    owed_tabs._owed_of(worker).unread = set()
    worker._slots["chat-w1"] = _ChatSlot("chat-w1")
    go, asked = asyncio.Event(), []

    async def stalled(key: str) -> int:
        asked.append(key)
        await go.wait()
        return 0

    worker.subagents.queued_count_or_none_async = stalled
    with monkeypatch.context() as at_once:
        at_once.setattr(wake_lineage, "READ_WAIT_SECONDS", 0)
        for _ in range(3):
            spend = await _goals(worker, slug, "owner")
            assert "status" in spend and not FIELDS & spend.keys()
            await async_wait_until(lambda: asked, describe=lambda: asked)
        assert len(asked) == len(worker._wake_lineage_reads) == 1
    go.set()
    [row] = (await _goals(worker, slug, "owner"))["wakes"]
    assert row["running"] is False


@pytest.mark.asyncio
async def test_a_workflow_that_outlives_its_workers_chat_reads_as_running_until_it_ends(
    slug: str, worker: Any, monkeypatch
) -> None:
    owed_tabs._owed_of(worker).unread = set()
    made = {"slot": "x", "item_id": "1", "generation": "g"}
    tasks = [
        _entry("work/recorded", {**made, "action": "create", "wake_ref": "a"}),
        _entry("work/recorded", {**made, "action": "bind", "worker_session_key": "chat-w1"}),
    ]
    monkeypatch.setattr(projection, "read_slot_state", lambda *_a, **_kw: (_state(tasks), 1))
    runs = {"dashboard:chat-w1"}
    worker.workflow_service.registry.has_pending_work_for = lambda key: key in runs
    assert worker.get_slot("chat-w1") is None
    [row] = (await _goals(worker, slug, "owner"))["wakes"]
    assert row["running"] is True
    runs.clear()
    [row] = (await _goals(worker, slug, "owner"))["wakes"]
    assert row["running"] is False


def test_a_report_that_is_not_read_yet_is_pending_and_logs_no_failure(
    slug: str, _floor_monkeypatch, caplog
) -> None:
    def cold(*_a: Any, **_kw: Any) -> Any:
        raise projection.SlotFoldNotReady("x", "workstreams")

    _floor_monkeypatch.setattr(projection, "read_slot_state", cold)
    _floor_monkeypatch.setattr(slot_prime, "schedule", lambda *_a, **_kw: None)
    assert _read(slug, "owner") == {"status": "pending"}
    assert "were not read" not in caplog.text
