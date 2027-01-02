"""The Bots a remote owner credential woke (``dashboard.remote_woken``): who is limited, what
a limited session may not start at each way in, and how the credential's end stops its work."""

from __future__ import annotations

import asyncio
import json
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
import test_crew_pause
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from crew_pause_store import isolate_pause_store
from test_crew_pause import _fake_slot, _req, _row, _state

from kiro_crew import crew_mode, crew_pause, member_records, remote_turn
from kiro_crew.atomic_write import read_bytes_with_retry
from kiro_crew.dashboard import card_send, crew_pause_jobs
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import owed_tabs, remote_woken
from kiro_crew.dashboard.handlers import crew_api_remote_record as record_route
from kiro_crew.subagent_manager import spawn_tree
from kiro_crew.testing.wait import async_wait_until, finished

routes = test_crew_pause.routes
BOT, GRANT = "member-ada", "grt_one"
#: The record of a Bot that the credential woke and that did not end.
FRESH = {"grant": GRANT, "name": "my laptop", "stage": "woken", "why": "", "end": "end-1"}
FRESH |= {"was": [], "kept": [], "done": [], "items": []}


@pytest.fixture(autouse=True)
def _store(tmp_path, _floor_monkeypatch):
    isolate_pause_store(_floor_monkeypatch, tmp_path / "work-ledger" / "crew-pause.json")
    for name, value in (("_known_roots", set()), ("_known_mate_roots", set())):
        _floor_monkeypatch.setattr(crew_mode, name, value)
    _floor_monkeypatch.setattr(crew_mode, "persisted_parents", lambda: {"closed": BOT})
    _floor_monkeypatch.setattr(member_records, "records_dir", lambda kind: tmp_path / kind)
    _floor_monkeypatch.setattr(remote_woken, "_woken", {})


def _slots() -> dict[str, Any]:
    """The Bot, its worker, that one's worker, one under a closed worker, and the owner's chat."""
    made = {
        "w1": BOT,
        "w2": "w1",
        "w3": "closed",
        "other": "",
        "member-eve": "",
        "e1": "member-eve",
    }
    slots = {BOT: _fake_slot(BOT), **{key: _fake_slot(key) for key in made}}
    for key, slot in slots.items():
        slot.mode = "member" if key.startswith("member-") else ""
        slot._created_by = made.get(key, "")
        slot.linked_session_key = ""
        slot._turn_owner_sent = slot._turn_foreign_steered = False
        slot._queue, slot.messages = [], []
        slot._held_reports, slot._pending_subagent_failures = [], []
        slot._pending_synthesis, slot._synthesis_armers = False, set()
        slot._deferred_approvals = {}
    return slots


def _gateway(slots: dict[str, Any] | None = None, rows: list[Any] | None = None) -> Any:
    slots = slots or _slots()
    state = _state([] if rows is None else rows, slots)
    state._slots = slots
    runs = [
        SimpleNamespace(id="a1", conversation_key="", root_session_key=f"dashboard:{BOT}"),
        SimpleNamespace(id="a2", conversation_key="subagent:a0", root_session_key="dashboard:w2"),
        SimpleNamespace(id="a3", conversation_key="", root_session_key="dashboard:other"),
    ]
    for run in runs:
        run.parent_session_key = ""
    state.subagents = SimpleNamespace(
        _agents={run.id: run for run in runs},
        _dismissed_held_infos={},
        _followup_watcher_infos={},
        _report_owners={},
    )
    state._background_tasks = set()
    state.slot_list_rebuilding = False
    state._remote_woken_watch = None
    state._mate_wakes_taken_back = True
    state.broadcast_ws = lambda *_a: None
    return state


def _mark(monkeypatch, **row: Any) -> None:
    full = {**FRESH, **row}
    monkeypatch.setattr(remote_woken, "_woken", {BOT: full})


def _mark_over(_kit: Any, **row: Any) -> None:
    """On disk: the end was applied, and a message that the owner typed waits for the Resume."""
    full = {**FRESH, "stage": "over", "kept": ["q1:hash"], **row}
    remote_woken._write({BOT: full})
    remote_woken._woken = {BOT: full}  # the fixture undoes it


# ── who is limited ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("caller", "expected"),
    [
        (f"dashboard:{BOT}", True),
        ("dashboard:w1", True),
        ("dashboard:w2", True),
        ("dashboard:w3", True),  # its own opener is closed
        ("subagent:a1", True),
        ("subagent:a0", True),  # a run that goes on with an older one's conversation
        ("subagent:a2", True),
        ("subagent:gone", True),  # nobody can place it
        ("subagent:a3", False),
        ("dashboard:other", False),
        ("dashboard:member-eve", False),
        ("dashboard:e1", False),
        ("", False),
    ],
)
def test_the_limit_covers_the_bot_its_workers_and_their_sub_agents(
    monkeypatch, caller, expected
) -> None:
    state = _gateway()
    assert remote_woken.limited(state, caller) is False  # no Bot is woken
    _mark(monkeypatch)
    assert remote_woken.limited(state, caller) is expected


def test_only_a_turn_the_owner_typed_in_the_bots_own_chat_is_free(monkeypatch) -> None:
    _mark(monkeypatch)
    slots = _slots()
    state = _gateway(slots)
    for slot in slots.values():
        slot._turn_owner_sent = True
    assert remote_woken.limited(state, f"dashboard:{BOT}") is False
    # A limited turn could have given the worker its work, and the sub-agent runs on.
    for caller in ("dashboard:w1", "subagent:a1"):
        assert remote_woken.limited(state, caller) is True
    slots[BOT]._turn_foreign_steered = True
    assert remote_woken.limited(state, f"dashboard:{BOT}") is True


def test_while_the_record_cannot_be_read_every_bot_is_limited(monkeypatch, tmp_path) -> None:
    (tmp_path / remote_woken.KIND).mkdir()
    (tmp_path / remote_woken.KIND / "state.json").write_text('{"member-ada": {}}')
    monkeypatch.setattr(remote_woken, "_woken", None)
    with pytest.raises(remote_woken.Unreadable):
        remote_woken.load()
    state = _gateway()
    for caller, expected in (
        ("dashboard:w1", True),
        ("dashboard:e1", True),
        ("dashboard:other", False),
    ):
        assert remote_woken.limited(state, caller) is expected


# ── every way in ─────────────────────────────────────────────────────────────

#: Each route a tool of a session starts or steers work through, and whether a limited one
#: may. ``test_every_delegation_route_is_in_the_table`` holds the list to the gateway's own.
WAYS_IN = {
    "session-control/create": True,
    "session-control/fork": True,
    "session-control/send": True,
    "session-control/broadcast": True,
    "session-control/continue": True,
    "session-control/retry": True,
    "session-control/revive": True,
    "session-control/run-queued": True,
    "session-control/set-note": True,
    "session-control/adopt": True,
    "session-control/handoff": True,  # refused by ``authorize_target``
    "spawn/x/steer": True,
    "spawn/x/retry": True,
    "spawn/x/continue": True,
    "workflows/run": False,
    "workflows/run_intent": False,
    "workflows/definitions/x/run": False,
    "workflows/runs/x/promote": False,
    "workflows/runs/x/rerun": False,
    "crons": False,
    "crons/x": False,
    "crons/x/run": False,
    "crons/x/enable": False,
    "crons/x/secrets": False,
    "autonudge": False,
    "autonudge/x": False,
    "autonudge/x/fire": False,
    "monitors": False,
    "monitors/x": False,
    "monitors/x/restart": False,
    "resource-subscriptions": False,
    "webhook-connections": False,
    "webhook-connections/rotate": False,
    "taskrunner": False,
    "taskrunner/plan": False,
    "taskrunner/execute": False,
}


def test_every_delegation_route_is_in_the_table() -> None:
    known = {"/".join(part or "x" for part in shape) for shape in card_send._DELEGATION_ROUTES}
    assert known == {way for way in WAYS_IN if not way.startswith("taskrunner")}


@pytest_asyncio.fixture
async def call():
    """Call a route as a tool of a session does: its status, its code and whether it ran."""
    opened: list[TestClient] = []

    async def _open(state: Any):
        @web.middleware
        async def internal(request, handler):
            request["internal_auth"] = True
            return await handler(request)

        ran: list[str] = []

        async def route(request):
            ran.append(request.path)
            return web.json_response({})

        app = web.Application(middlewares=[internal, card_send.card_turn_delegation_middleware])
        app["state"] = state
        app.router.add_get(
            "/api/crew-api/remote-credential-record",
            record_route.api_crew_api_remote_credential_record,
        )
        app.router.add_post("/{rest:.*}", route)
        client = TestClient(TestServer(app))
        await client.start_server()
        opened.append(client)
        return client, ran

    yield _open
    for client in opened:
        await client.close()


@pytest.mark.asyncio
async def test_a_limited_session_starts_only_what_the_end_stops(monkeypatch, call) -> None:
    monkeypatch.setattr(card_send, "_audit", lambda *_a: None)
    _mark(monkeypatch)
    client, ran = await call(_gateway())
    for caller in (f"dashboard:{BOT}", "dashboard:w2", "subagent:a1"):
        got = {}
        for way in WAYS_IN:
            resp = await client.post(f"/api/{way}", headers={"X-Session-Key": caller})
            got[way] = resp.status == 200
            if not got[way]:
                assert (resp.status, (await resp.json())["code"]) == (403, remote_turn.CODE)
        assert got == WAYS_IN, caller
    ran.clear()
    for way in WAYS_IN:
        resp = await client.post(f"/api/{way}", headers={"X-Session-Key": "dashboard:other"})
        assert resp.status == 200
    assert len(ran) == len(WAYS_IN)


@pytest.mark.asyncio
async def test_the_gateway_tells_a_tool_server_who_is_limited(monkeypatch, call) -> None:
    _mark(monkeypatch)
    client, _ran = await call(_gateway())
    for caller, limited, bot in (
        ("dashboard:w1", True, True),
        ("dashboard:e1", False, True),
        ("dashboard:other", False, False),
        ("subagent:gone", True, True),
    ):
        resp = await client.get(
            "/api/crew-api/remote-credential-record", headers={"X-Session-Key": caller}
        )
        assert await resp.json() == {"limited": limited, "bot": bot}, caller


@pytest.mark.parametrize("operation", ["release", "handoff"])
def test_a_limited_session_keeps_its_workers(monkeypatch, operation) -> None:
    """A worker let go or given away would not be stopped with the Bot."""
    from kiro_crew.dashboard import session_control as sc

    monkeypatch.setattr(sc, "refuse_caller_identity", lambda *_a, **_k: BOT)
    monkeypatch.setattr(sc, "refuse_caller_surface", lambda st, **_k: st.get_slot(BOT))
    for name in ("_live_target_refusal", "app_admits_reach", "_has_channel_mirror"):
        monkeypatch.setattr(sc, name, lambda *_a, **_k: None)
    monkeypatch.setattr(sc, "_outside_reach", lambda *_a: False)
    slots = _slots()
    for slot in slots.values():
        slot.workspace = "default"
    monkeypatch.setattr(sc, "_resolve_slot", lambda _st, key: slots[key])
    state = _gateway(slots)

    def ask(verb: str) -> Any:
        return sc.authorize_target(
            state, caller_session_key=f"dashboard:{BOT}", target="w1", operation=verb
        )

    assert ask(operation) is slots["w1"]
    _mark(monkeypatch)
    with pytest.raises(sc.SessionControlError) as refused:
        ask(operation)
    assert refused.value.code == remote_turn.CODE
    assert ask("send") is slots["w1"]


# ── the record ───────────────────────────────────────────────────────────────


def _stored() -> Any:
    """What the file holds. Read as :func:`remote_woken.load` does, off the loop: Windows refuses a
    plain read while the watch's own write takes the file's place."""
    with ThreadPoolExecutor(1) as off_loop:
        return json.loads(off_loop.submit(read_bytes_with_retry, remote_woken._path()).result())


def _applied() -> bool:
    """Whether every end was applied, on disk too. Its row stays until the pause is lifted."""
    return all(
        row["stage"] == "over"
        for rows in (lambda: remote_woken._woken or {}, _stored)
        for row in rows().values()
    )


def _bell(state: Any) -> Any:
    """The bell of *state*: its ``log``, and whether its file ``holds`` what is put there."""
    bell = SimpleNamespace(log=[], holds=True)

    def push(note: Any) -> None:
        bell.log.append({"key": note.key, "title": note.title, "body": note.body})
        state.last_notification_persist = asyncio.get_running_loop().create_future()
        state.last_notification_persist.set_result(bell.holds)
        if not bell.holds:
            bell.log.pop()  # as the log does with a keyed note that its file refused

    state._notification_log, state.notification_bus = bell.log, SimpleNamespace(push=push)
    return bell


def _again(monkeypatch) -> dict[str, Any]:
    """What a gateway that starts now reads."""
    monkeypatch.setattr(remote_woken, "_woken", None)
    monkeypatch.setattr(remote_woken, "_told", {})
    remote_woken.load()
    return dict(remote_woken._woken or {})


def _grants(monkeypatch, ends: dict[str, float] | None = None, **view: Any) -> Any:
    """The record of grants: when each credential ends, and how the owner's list shows one."""
    grants = SimpleNamespace(ends=ends or {GRANT: time.time() + 3600})
    grants.view = {"grant_id": GRANT, "client_name": "my laptop", "kind": "owner_remote", **view}
    store = SimpleNamespace(
        ends_at=lambda grant: grants.ends[grant], grants=lambda *, renewable: [grants.view]
    )
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    return grants


@pytest.mark.asyncio
async def test_a_mark_outlasts_a_restart(monkeypatch) -> None:
    _grants(monkeypatch)
    state = _gateway()
    assert await remote_woken.mark(state, BOT, GRANT, 0) is True
    row = _again(monkeypatch)[BOT]
    assert row == {**FRESH, "end": row["end"]} and row["end"]
    assert remote_woken.limited(state, "dashboard:w1") is True


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["ended", "paused", "cleaned"])
async def test_no_wake_runs_while_an_end_is_applied(monkeypatch, stage) -> None:
    _mark(monkeypatch, stage=stage)
    assert await remote_woken.mark(_gateway(), BOT, GRANT, 0) is False


@pytest.mark.asyncio
async def test_a_mark_that_cannot_be_stored_raises(monkeypatch) -> None:
    monkeypatch.setattr(remote_woken, "atomic_write", MagicMock(side_effect=OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        await remote_woken.mark(_gateway(), BOT, GRANT, 0)
    assert remote_woken._woken == {}


@pytest.fixture
def ended_in_write(monkeypatch):
    """The credential ends while the first write of the record runs."""
    state, real, writes = _gateway(), remote_woken.atomic_write, []

    def write(*args: Any, **kwargs: Any) -> None:
        real(*args, **kwargs)
        writes.append(args)
        if len(writes) == 1:
            remote_woken.grant_ended(state, GRANT)

    monkeypatch.setattr(remote_woken, "atomic_write", write)
    monkeypatch.setattr(remote_woken, "_watch", lambda _state: MagicMock())
    return state


@pytest.mark.asyncio
async def test_an_end_during_the_write_of_another_bots_mark_is_kept(
    ended_in_write, monkeypatch
) -> None:
    _mark(monkeypatch)
    assert await remote_woken.mark(ended_in_write, "member-eve", "grt_two", 0) is True
    stages = {key: row["stage"] for key, row in remote_woken._woken.items()}
    assert stages == {BOT: "ended", "member-eve": "woken"}


@pytest.mark.asyncio
async def test_an_end_during_its_own_mark_leaves_no_mark(ended_in_write, monkeypatch) -> None:
    assert await remote_woken.mark(ended_in_write, BOT, GRANT, 0) is False
    assert remote_woken._woken == {} and _again(monkeypatch) == {}


@pytest.mark.asyncio
async def test_an_end_told_before_the_mark_leaves_no_mark() -> None:
    state = _gateway()
    told = remote_woken.ends_told(GRANT)
    remote_woken.grant_ended(state, GRANT)
    assert await remote_woken.mark(state, BOT, GRANT, told) is False
    # Given back to the owner's program later, it wakes again.
    assert await remote_woken.mark(state, BOT, GRANT, remote_woken.ends_told(GRANT)) is True


@pytest.mark.asyncio
async def test_an_end_told_before_the_record_was_read_is_kept(monkeypatch) -> None:
    state = _gateway()
    await remote_woken.mark(state, BOT, GRANT, 0)
    await remote_woken.mark(state, "member-eve", "grt_two", 0)
    monkeypatch.setattr(remote_woken, "_woken", None)
    remote_woken.grant_ended(state, GRANT)
    remote_woken.load()
    stages = {key: row["stage"] for key, row in remote_woken._woken.items()}
    assert stages == {BOT: "ended", "member-eve": "woken"}


# ── the end ──────────────────────────────────────────────────────────────────


class _Trees:
    """The sub-agents of each chat: how many looks each still needs."""

    def __init__(self, monkeypatch, **left: int) -> None:
        self.left = {f"dashboard:{key.replace('_', '-')}": n for key, n in left.items()}
        self.closed: list[str] = []
        trees = self

        class TreeStop:
            def __init__(self, _manager: Any, key: str) -> None:
                self.key = key

            async def look(self) -> bool:
                trees.left[self.key] = trees.left.get(self.key, 0) - 1
                return trees.left[self.key] < 0

            def close(self) -> None:
                trees.closed.append(self.key)

        monkeypatch.setattr(spawn_tree, "TreeStop", TreeStop)


@pytest.fixture
def ending(routes, monkeypatch):
    """A gateway on which the Bot works for the credential, and what its end did to it."""
    monkeypatch.setattr(remote_woken, "RETRY_SECS", 0.01)  # flake-ok: a pace, not a deadline
    monkeypatch.setattr(remote_woken, "RETRY_MAX_SECS", 0.02)  # flake-ok: a pace, not a deadline
    monkeypatch.setattr(crew_pause_jobs, "stop_every_job", AsyncMock(return_value=False))
    grants = _grants(monkeypatch)
    refused: list[str] = []

    def append(_state: Any, slot: Any, role: str, text: str, _cls: str, *, meta: Any) -> None:
        routes.calls["notice"].append(meta)
        slot.messages.append({"role": role, "content": text, "meta": meta})

    from kiro_crew.dashboard import state as dash_state

    monkeypatch.setattr(dash_state, "append_and_surface", append)

    async def stop_turn(_state, request, key, stop, *, still) -> None:
        assert request is None
        if not still():
            return
        refused.append(key)
        await stop()

    from kiro_crew.dashboard import crew_api_approvals

    monkeypatch.setattr(crew_api_approvals, "stop_turn_refusing_its_approvals", stop_turn)
    rows = [
        _row(BOT, mode="member", agent="ada", running=True),
        _row("w1", created_by=BOT, running=True),
        _row("w2", created_by="w1", running=True, pending_approval=True),
        _row("other", running=True),
    ]
    slots = _slots()
    for key in (BOT, "w1", "w2", "other"):
        slots[key].running = True
    state = _gateway(slots, rows)
    state.flush_slot_now = lambda _slot: True
    _mark(monkeypatch)
    #: When each look for ends that is over began.
    looks: list[float] = []
    real = remote_woken._look

    async def look(*args: Any) -> float | None:
        began = time.time()
        wait = await real(*args)
        looks.append(began)
        return wait

    monkeypatch.setattr(remote_woken, "_look", look)
    return SimpleNamespace(
        state=state,
        rows=rows,
        slots=slots,
        refused=refused,
        grants=grants,
        calls=routes.calls,
        looks=looks,
    )


async def _run(kit: Any) -> None:
    remote_woken.start(kit.state)


async def _stop(kit: Any) -> None:
    tasks = list(kit.state._background_tasks)
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_an_end_pauses_the_bot_and_stops_what_a_pause_lets_go_on(ending, monkeypatch) -> None:
    trees = _Trees(monkeypatch, member_ada=1, w2=2)
    await _run(ending)
    await async_wait_until(lambda: ending.looks)
    assert crew_pause.record(BOT) is None  # it works: nothing stops
    assert remote_woken._woken[BOT]["stage"] == "woken"
    for key in (BOT, "w1"):
        ending.slots[key].messages = [{"role": "user", "content": f"the work of {key}"}]
    remote_woken.grant_ended(ending.state, GRANT, remote_woken.REVOKED)
    await async_wait_until(lambda: "w2" in ending.refused)
    cause = {"credential": "my laptop", "why": "revoked", "end": "end-1"}
    # The pause stopped the Bot and w1 and left the worker that waits for an approval.
    assert {key for key, _ in ending.calls["stop"]} >= {BOT, "w1", "w2"}
    assert crew_pause.record(BOT)["tree"] == ["w1", "w2"]
    assert ending.calls["notice"] == [
        {
            "kind": "crew_paused_notice",
            "stopped": 1,
            "bot": True,
            "credential_ended": True,
            **cause,
        }
    ]
    assert remote_woken.limited(ending.state, "dashboard:w2") is True  # not applied yet
    for key in (BOT, "w1", "w2"):
        ending.slots[key].running = False
    await async_wait_until(_applied, ignoring=(PermissionError,))
    assert "other" not in {key for key, _ in ending.calls["stop"]} | set(ending.refused)
    assert sorted(trees.closed) == ["dashboard:member-ada", "dashboard:w1", "dashboard:w2"]
    assert crew_pause.root_paused(BOT)
    # The Bot's turn, w1's, and w2's, which waited for an approval when the pause came.
    (dropped,) = ending.calls["notice"][1:]
    items = dropped.pop("items")
    assert dropped == {
        "kind": "crew_paused_notice",
        "stopped": 0,
        "bot": True,
        "dropped": 3,
        **cause,
        "end": "end-1:3",
    }
    assert sorted((one["kind"], one["text"]) for one in items) == [
        ("turn", f"the work of {BOT}"),
        ("worker", ""),
        ("worker", "the work of w1"),
    ]
    await _stop(ending)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("view", "why"),
    [({"expires_at": 1}, "expired"), ({"pause": "by the owner"}, "paused"), ({}, "")],
)
async def test_the_credentials_own_end_is_applied_without_being_told(
    ending, monkeypatch, view, why
) -> None:
    _Trees(monkeypatch)
    ending.grants.ends[GRANT] = time.time() + 0.2
    ending.grants.view |= view
    await _run(ending)
    await async_wait_until(lambda: bool(ending.calls["notice"]))
    assert crew_pause.root_paused(BOT) and ending.calls["notice"][0]["why"] == why
    await _stop(ending)


@pytest.mark.asyncio
async def test_a_renewal_before_the_end_stops_nothing(ending, monkeypatch) -> None:
    _Trees(monkeypatch)
    await _run(ending)
    await async_wait_until(lambda: ending.looks)
    ending.grants.ends[GRANT] = old = time.time() + 0.5
    remote_woken._watch(ending.state).look.set()
    await async_wait_until(lambda: len(ending.looks) > 1)
    ending.grants.ends[GRANT] = time.time() + 3600
    await async_wait_until(lambda: ending.looks[-1] >= old)  # it looked when the old end came
    assert remote_woken._woken[BOT]["stage"] == "woken"
    assert crew_pause.record(BOT) is None and ending.calls["stop"] == []
    await _stop(ending)


@pytest.mark.asyncio
async def test_an_end_while_the_gateway_was_down_is_applied_before_chats_resume(
    ending, monkeypatch
) -> None:
    _Trees(monkeypatch)
    ending.grants.ends[GRANT] = 0
    # The list can go on reading "rebuilding" long after the chats are back: not waited for.
    ending.state.slot_list_rebuilding = True
    back: list[bool] = []
    monkeypatch.setattr(owed_tabs, "over", lambda _state: bool(back))
    monkeypatch.setattr(remote_woken, "RESTORE_LOOK_SECS", 0.01)  # flake-ok: a pace, not a deadline
    await _run(ending)
    await finished(remote_woken.first_look(ending.state), "the first look")
    await async_wait_until(lambda: remote_woken._woken[BOT]["stage"] == "ended")
    ending.grants.ends[GRANT] = time.time() + 3600  # a renewal now does not undo the end
    seen = len(ending.looks)
    await async_wait_until(lambda: len(ending.looks) > seen + 2)

    def waits() -> list[bool]:
        return [remote_woken.unsettled(ending.state, key) for key in (BOT, "w2", "other")]

    assert waits() == [True, True, False]
    assert crew_pause.record(BOT) is None  # the chats are not back yet
    back.append(True)
    await async_wait_until(lambda: not any(waits()))
    assert crew_pause.root_paused(BOT)
    await _stop(ending)


@pytest.mark.asyncio
async def test_the_owner_resumes_once_nothing_is_left_and_is_not_stopped_again(
    routes, ending, monkeypatch
) -> None:
    trees = _Trees(monkeypatch, member_ada=10_000)
    saves: list[str] = []
    ending.state.flush_slot_now = lambda slot: saves.append(slot.key) or len(saves) > 3
    await _run(ending)
    remote_woken.grant_ended(ending.state, GRANT)
    await async_wait_until(lambda: "dashboard:w2" in trees.left)
    for slot in ending.slots.values():
        slot.running = False
    # A sub-agent of the Bot is still at work: it would go on, and its report would start a turn.
    resp = await routes.handler.api_crew_resume(_req(ending.state, BOT))
    assert resp.status == 503 and json.loads(resp.text)["code"] == "still_stopping"
    assert crew_pause.root_paused(BOT) and remote_woken.limited(ending.state, "dashboard:w2")
    trees.left["dashboard:member-ada"] = 0
    await async_wait_until(_applied, ignoring=(PermissionError,))
    assert len(saves) > 3  # a chat that is not on disk yet keeps the record
    real, seen = routes.handler._hand_back, []

    async def hand_back(state: Any, key: str, **kwargs: Any) -> str:
        seen.append(remote_woken.limited(state, f"dashboard:{key}"))
        return await real(state, key, **kwargs)

    monkeypatch.setattr(routes.handler, "_hand_back", hand_back)
    resp = await routes.handler.api_crew_resume(_req(ending.state, BOT))
    assert resp.status == 200
    assert seen and not any(seen)  # already over when the stopped turns go on
    for slot in ending.slots.values():
        slot.running = True  # the owner's work
    stops, left, looks = len(ending.calls["stop"]), dict(trees.left), len(ending.looks)
    watch = remote_woken._watch(ending.state)
    watch.look.set()
    await async_wait_until(lambda: len(ending.looks) > looks and not watch.ending)
    assert len(ending.calls["stop"]) == stops and trees.left == left
    assert crew_pause.record(BOT) is None  # never paused again
    await async_wait_until(lambda: _stored() == {}, ignoring=(PermissionError,))
    await _stop(ending)


@pytest.mark.asyncio
async def test_a_bot_deleted_during_a_pass_ends_it(ending, monkeypatch) -> None:
    trees = _Trees(monkeypatch)

    async def deleted_meanwhile(_state: Any, slot: Any) -> bool:
        crew_pause.forget_root(BOT)
        return False

    await _run(ending)
    monkeypatch.setattr(crew_pause_jobs, "stop_every_job", deleted_meanwhile)
    remote_woken.grant_ended(ending.state, GRANT)
    await async_wait_until(lambda: remote_woken._woken == {})
    assert ending.refused == [BOT] and trees.left == {}
    await _stop(ending)


@pytest.mark.asyncio
async def test_a_pause_that_could_not_be_noted_is_not_done_again(ending, monkeypatch) -> None:
    _Trees(monkeypatch)
    real, writes = remote_woken.atomic_write, []

    def fails_after_the_pause(path: Any, text: str, **kwargs: Any) -> None:
        writes.append(json.loads(text).get(BOT, {}).get("stage"))
        if writes.count("paused") == 1 and writes[-1] == "paused":
            raise OSError("disk full")
        real(path, text, **kwargs)

    monkeypatch.setattr(remote_woken, "atomic_write", fails_after_the_pause)
    await _run(ending)
    remote_woken.grant_ended(ending.state, GRANT)
    await async_wait_until(lambda: remote_woken._woken[BOT]["stage"] == "paused")
    assert writes.count("paused") > 1
    assert len(ending.calls["notice"]) == 1
    await _stop(ending)


@pytest.mark.asyncio
async def test_a_bot_whose_chat_is_closed_still_has_its_workers_stopped(
    ending, monkeypatch
) -> None:
    _Trees(monkeypatch)
    del ending.slots[BOT]
    ending.rows.pop(0)
    bell = _bell(ending.state)
    await _run(ending)
    remote_woken.grant_ended(ending.state, GRANT)
    await async_wait_until(lambda: bool(ending.refused))
    assert crew_pause.record(BOT)["tree"] == ["w1", "w2"]
    for key in ("w1", "w2"):
        ending.slots[key].running = False
    await async_wait_until(_applied, ignoring=(PermissionError,))
    # No chat can say what went, so the bell does, once.
    (note,) = bell.log
    assert "ada" in note["title"] and "2 in all" in note["body"]
    assert note["body"].count("\n- ") == 2
    await _stop(ending)


@pytest.mark.asyncio
async def test_a_stop_that_fails_is_tried_again(ending, monkeypatch) -> None:
    _Trees(monkeypatch)
    from kiro_crew.dashboard.handlers import crew_pause as handler

    real, tries = handler.pause_for_ended_credential, []

    async def fails_once(*args: Any) -> None:
        tries.append(args)
        if len(tries) == 1:
            raise OSError("disk full")
        await real(*args)

    monkeypatch.setattr(handler, "pause_for_ended_credential", fails_once)
    await _run(ending)
    remote_woken.grant_ended(ending.state, GRANT)
    await async_wait_until(lambda: crew_pause.root_paused(BOT))
    assert len(tries) == 2
    await _stop(ending)


@pytest.mark.asyncio
async def test_the_owners_own_pause_says_nothing_of_a_credential(routes, ending) -> None:
    resp = await routes.handler.api_crew_pause(_req(ending.state, BOT))
    assert resp.status == 200 and json.loads(resp.text)["paused"] is True
    assert ending.calls["notice"] == [{"kind": "crew_paused_notice", "stopped": 1, "bot": True}]


@pytest.mark.asyncio
async def test_a_turn_the_owners_pause_had_stopped_is_counted_when_it_goes(routes, ending) -> None:
    """Resume owed it until the credential ended, so the row must not leave it out."""
    from kiro_crew.dashboard.handlers.crew_pause import pause_for_ended_credential

    await routes.handler.api_crew_pause(_req(ending.state, BOT))
    owed = set(crew_pause.record(BOT)["stopped"])
    assert owed
    for row, key in zip(ending.rows, (BOT, "w1", "w2"), strict=False):
        row["running"] = row["pending_approval"] = ending.slots[key].running = False
    counted: list[str] = []

    async def count(gone: list[Any]) -> None:
        counted.extend(one.ident for one in gone)

    cause = {"credential": "my laptop", "why": "", "end": "end-1"}
    await pause_for_ended_credential(ending.state, BOT, [BOT], cause, count)
    assert len(counted) == len(owed)
    assert not any(crew_pause.owes(key) for key in owed)
    await pause_for_ended_credential(ending.state, BOT, [BOT], cause, count)
    assert len(counted) == len(owed)  # counted once
    assert len([m for m in ending.calls["notice"] if m.get("credential_ended")]) == 1


# ── the credential given back, and the chat given away ───────────────────────


def test_a_credential_is_not_given_back_while_its_end_is_not_on_disk(monkeypatch) -> None:
    grants = _grants(monkeypatch, {GRANT: 0}, pause="by the owner")
    _mark(monkeypatch)
    monkeypatch.setattr(remote_woken, "_told", {})
    real, full = remote_woken.atomic_write, [True]

    def write(*args: Any, **kwargs: Any) -> None:
        if full:
            raise OSError("disk full")
        real(*args, **kwargs)

    monkeypatch.setattr(remote_woken, "atomic_write", write)
    with pytest.raises(OSError, match="cannot be stored"):
        remote_woken.keep_end(GRANT)
    full.clear()
    remote_woken.keep_end(GRANT)
    assert (_stored()[BOT]["stage"], _stored()[BOT]["why"]) == ("ended", "paused")
    grants.ends[GRANT] = time.time() + 3600  # one that works is renewed: nothing ends
    grants.view["pause"] = ""
    _mark(monkeypatch)
    remote_woken.keep_end(GRANT)
    assert remote_woken._woken[BOT]["stage"] == "woken"


@pytest.mark.asyncio
async def test_another_bot_gets_the_chat_key_only_without_the_old_ones_record(monkeypatch) -> None:
    state = _gateway(rows=[_row("w1", created_by=BOT), _row("w2", created_by="w1")])
    monkeypatch.setattr(spawn_tree, "tree_at_work", AsyncMock(return_value=set()))
    _mark(monkeypatch)
    for busy in ("running", "linked_turn_running"):
        setattr(state.get_slot("w2"), busy, True)
        assert await remote_woken.retire(state, BOT) is False  # its work runs on
        setattr(state.get_slot("w2"), busy, False)
    _mark(monkeypatch, stage="paused")
    assert await remote_woken.retire(state, BOT) is False
    _mark(monkeypatch)
    with monkeypatch.context() as mp:
        mp.setattr(remote_woken, "atomic_write", MagicMock(side_effect=OSError("disk full")))
        with pytest.raises(OSError, match="disk full"):
            await remote_woken.retire(state, BOT)
    assert remote_woken.limited(state, f"dashboard:{BOT}") is True
    assert await remote_woken.retire(state, BOT) is True and _stored() == {}
    monkeypatch.setattr(remote_woken, "_woken", {"member-eve": {**FRESH, "was": [BOT, "member-x"]}})
    assert await remote_woken.retire(state, BOT) is True  # the old Bot lives on in another chat
    assert _stored()["member-eve"]["was"] == ["member-x"]
    assert await remote_woken.retire(state, "member-nobody") is True
