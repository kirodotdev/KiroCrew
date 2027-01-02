"""With the runtime fabric on, these sites stat or read the store off the event loop.

Each test records the thread every stat or read runs on and asserts none ran on the
loop's own thread, and that the caller's answer is the one the read on the loop gave:
for a bound key, an unbound key, an unreadable store and a key the store refuses.
Covers ``fabric_runtime_session_setup.ensure_joined_folder`` (the workspace root's
read), ``worker_recovery.stop_waits`` and ``hold_instead_of_sleep`` (``is_bound``) and
the batch dispatch route's board (``work_ledger.conductor_dir``).
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_batch_dispatch_guidance import _ACCEPT, CONDUCTOR, _gateway, _post  # noqa: F401

from kiro_crew import work_ledger
from kiro_crew.acp.fabric_runtime_session_setup import ensure_joined_folder
from kiro_crew.config import loader_locations
from kiro_crew.dashboard import worker_recovery as wr
from kiro_crew.dashboard.handlers import work_batch_create_fabric as creates
from kiro_crew.testing.wait import await_until

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

KEYS = ["bound", "unbound", "unreadable", "refused"]


def _recording_binding(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str) -> list[int]:
    """``work_ledger.binding_path`` for one *kind* of key, noting each call's thread."""
    threads: list[int] = []
    (tmp_path / "bound").write_text("{}", encoding="utf-8")

    def _path(_key: str) -> Path:
        threads.append(threading.get_ident())
        if kind == "unreadable":
            raise OSError("store unreadable")
        if kind == "refused":
            raise work_ledger.WorkLedgerError("refused key", code="invalid_value")
        return tmp_path / kind

    monkeypatch.setattr(work_ledger, "binding_path", _path)
    return threads


# -- M1: the joined folder's workspace root read ----------------------------------


@pytest.mark.parametrize(
    "where, made", [("crew", True), ("elsewhere", False), ("unreadable", False)]
)
def test_the_joined_folder_reads_the_root_off_the_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str, made: bool
) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    threads: list[int] = []

    def _root(create: bool = True) -> Path:
        threads.append(threading.get_ident())
        if where == "unreadable":
            raise OSError("no workspace root")
        return root

    monkeypatch.setattr(loader_locations, "workspace_root", _root)
    folder = (root if where == "crew" else tmp_path / "persons-own") / "cron_job"
    asyncio.run(ensure_joined_folder(SimpleNamespace(_work_dir=str(tmp_path / "founder")), folder))
    assert folder.is_dir() is made
    assert threads and threading.get_ident() not in threads


def test_the_founder_s_own_folder_reads_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(loader_locations, "workspace_root", pytest.fail)
    asyncio.run(ensure_joined_folder(SimpleNamespace(_work_dir=str(tmp_path)), tmp_path))


# -- M2: is_bound at a Stop on an idle chat and at a throttle hold -----------------


@pytest.mark.parametrize("kind", KEYS)
def test_a_stop_on_an_idle_chat_stats_the_binding_off_the_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    threads = _recording_binding(monkeypatch, tmp_path, kind)
    told: list[tuple[str, str]] = []
    tasks: list[asyncio.Task[Any]] = []  # held until each ends
    monkeypatch.setattr(wr, "_track", lambda _state, task: tasks.append(task))
    monkeypatch.setattr(wr, "_session_key", lambda slot: slot.session_key)

    async def _resume(self: Any, name: str, reason: str, *_a: Any) -> None:
        told.append((name, reason))

    monkeypatch.setattr(wr._Recovery, "_resume", _resume)
    slot = SimpleNamespace(key="s", session_key="chat-1-1", _turns_started=1, messages=[])

    async def main() -> Any:
        answer = wr.recovery(SimpleNamespace(_slots={"s": slot})).stop_waits(slot, False)
        assert answer is not None
        return await answer

    assert asyncio.run(main()) is None
    # A binding that cannot be read may be an item's: its Stop is told, not dropped.
    assert told == ([("s", "stopped")] if kind in ("bound", "unreadable") else [])
    assert threads and threading.get_ident() not in threads


@pytest.mark.parametrize("kind", KEYS)
def test_a_throttle_hold_stats_the_binding_off_the_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    threads = _recording_binding(monkeypatch, tmp_path, kind)
    turn = SimpleNamespace(
        state=SimpleNamespace(), session_key="chat-1-1", slot=SimpleNamespace(key="s")
    )
    held = asyncio.run(wr.hold_instead_of_sleep(turn, 1.0))
    assert held is (kind == "bound")
    assert ("s" in wr.recovery(turn.state).holds) is held
    assert threads and threading.get_ident() not in threads


# -- M4: the batch dispatch route's board ------------------------------------------


@pytest.mark.parametrize("kind", ["ok", "unreadable", "refused"])
def test_the_batch_route_finds_its_board_off_the_loop(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The board is the first ``conductor_dir`` once the route creates the batch's items:
    that call is the one made to fail, so the failure is the route's own board read's."""
    real, create, threads, armed = work_ledger.conductor_dir, creates.create_items, [], [False]

    async def _create(*args: Any) -> Any:
        armed[0] = True
        return await create(*args)

    def _board(key: str) -> Path:
        threads.append(threading.get_ident())
        if armed[0] and kind != "ok":
            raise (
                OSError("store unreadable")
                if kind == "unreadable"
                else work_ledger.WorkLedgerError("refused key", code="invalid_value")
            )
        return real(key)

    assert _post("/api/work-ledger/record", {"action": "goal", "goal": "g"})[0] == 200
    monkeypatch.setattr(work_ledger, "conductor_dir", _board)
    monkeypatch.setattr(creates, "create_items", _create)
    body = {"title": "w {{n}}", "acceptance": _ACCEPT, "agent": "kirocrew-worker"}
    body |= {"seed": "do {{n}}", "items": [{"n": "1"}]}
    if kind == "ok":
        status, answer = _post("/api/work-ledger/dispatch", body)
        assert status == 200 and answer["created"] == 1, answer
    else:
        error = OSError if kind == "unreadable" else work_ledger.WorkLedgerError
        with pytest.raises(error):
            _post("/api/work-ledger/dispatch", body)
    assert threads and threading.get_ident() not in threads


# -- A5: the watch route's module loads at its first request, not at boot ----------


@pytest.mark.asyncio
async def test_the_watch_route_answers_on_and_loads_its_module_on_first_request() -> None:
    """On, the route is registered and its handler answers (a bare app's caller is not
    internal: 403 from the handler, not the router's 404). Whether registering loads
    the module is pinned in a fresh interpreter (``test_runtime_fabric_routes_off``)."""
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard import server

    app = web.Application()
    server._register_mcp_routes(app)
    async with TestClient(TestServer(app)) as client:
        reply = await client.post("/api/agent-ask/watch", json={"asks": []})
        assert (reply.status, (await reply.json())["code"]) == (403, "internal_callers_only")


# -- A Stop in the stat's hop: no hold is installed after it -----------------------


async def _gated_to_thread(monkeypatch: pytest.MonkeyPatch, module: Any) -> Any:
    """``module.asyncio.to_thread`` held until the returned event is set; it answers True."""
    entered, gate = asyncio.Event(), asyncio.Event()

    async def _to_thread(_fn: Any, *_a: Any, **_k: Any) -> bool:
        entered.set()
        await await_until(gate, what="the test opening the gate")
        return True

    monkeypatch.setattr(module.asyncio, "to_thread", _to_thread)
    return entered, gate


def _budget_that_could_take(monkeypatch: pytest.MonkeyPatch, budget_mod: Any) -> list[str]:
    """The gateway's own budget answering ``could_take`` yes, recording ``takes_return``.

    Patched on the one ``AGENT_BUDGET`` rather than swapping the object for a stand-in:
    the ``_reset_agent_budget`` floor resets that object after every test, so whichever
    of it and ``monkeypatch`` unwinds first finds a budget it can reset.
    """
    taken: list[str] = []
    monkeypatch.setattr(budget_mod.AGENT_BUDGET, "could_take", lambda key: True)
    monkeypatch.setattr(budget_mod.AGENT_BUDGET, "takes_return", taken.append)
    return taken


def test_a_stop_in_the_kas_list_s_stat_hop_answers_the_list_and_holds_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew import agent_budget as budget_mod
    from kiro_crew.acp import session_handle_kas
    from kiro_crew.acp.session_handle import AcpSessionHandle
    from kiro_crew.acp.types import JsonRpcMessage

    taken = _budget_that_could_take(monkeypatch, budget_mod)
    monkeypatch.setattr(session_handle_kas, "_held_kind", lambda handle, key: False)
    sent: list[tuple[Any, dict]] = []

    async def _send(request_id: Any, result: dict) -> None:
        sent.append((request_id, result))

    async def main() -> None:
        entered, gate = await _gated_to_thread(monkeypatch, session_handle_kas)
        handle = AcpSessionHandle("sid", asyncio.Queue(), SimpleNamespace(send_response=_send))
        handle._session_key = "chat-1-1"
        msg = JsonRpcMessage(
            id=5, method="_kiro/hooks/list", params={"trigger": "postToolUse", "sessionId": "x"}
        )
        answer = asyncio.create_task(handle._answer_kas_hooks_request(msg))
        await await_until(entered, what="the binding stat's hop")
        handle._cancel_hook_tasks()  # what Stop, close and shutdown call
        gate.set()
        await await_until(answer, what="the hooks list answer")
        assert not handle._hook_tasks

    asyncio.run(main())
    assert taken == [] and sent == [(5, {"hooks": []})]


def test_a_stop_in_the_loop_step_after_the_stat_ends_holds_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Stop that runs after the stat's task is done, before the list resumes, finds a
    finished task to cancel: the stop read before the hold still says no."""
    from kiro_crew import agent_budget as budget_mod
    from kiro_crew.acp import session_handle_kas
    from kiro_crew.acp.session_handle import AcpSessionHandle
    from kiro_crew.acp.types import JsonRpcMessage

    taken = _budget_that_could_take(monkeypatch, budget_mod)
    monkeypatch.setattr(session_handle_kas, "_held_kind", lambda handle, key: False)
    sent: list[tuple[Any, dict]] = []

    async def _send(request_id: Any, result: dict) -> None:
        sent.append((request_id, result))

    async def _notify(method: str, params: dict) -> None:
        return None

    runtime = SimpleNamespace(send_response=_send, send_notification=_notify)
    handle = AcpSessionHandle("sid", asyncio.Queue(), runtime)
    handle._session_key = "chat-1-1"
    stops: list[asyncio.Future[Any]] = []

    async def _to_thread(_fn: Any, *_a: Any, **_k: Any) -> bool:
        # Queued before the task's done callbacks, so it runs once the stat is done
        # and before the list's wait wakes it: Stop's first step lands in that gap.
        asyncio.get_running_loop().call_soon(
            lambda: stops.append(asyncio.ensure_future(handle.cancel()))
        )
        return True

    monkeypatch.setattr(session_handle_kas.asyncio, "to_thread", _to_thread)

    async def main() -> None:
        msg = JsonRpcMessage(
            id=5, method="_kiro/hooks/list", params={"trigger": "postToolUse", "sessionId": "x"}
        )
        answer = asyncio.ensure_future(handle._answer_kas_hooks_request(msg))
        await await_until(answer, what="the hooks list answer")
        await await_until(stops[0], what="the Stop")

    asyncio.run(main())
    assert taken == [] and sent == [(5, {"hooks": []})]


def test_a_stop_in_the_throttle_hold_s_stat_hop_installs_no_hold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The turn's own re-read after the call then drops the retry, once; nothing is held,
    so a queued follow-up is not kept waiting the backoff."""
    from kiro_crew.dashboard import chat_runner

    stopped: list[bool] = []
    monkeypatch.setattr(chat_runner, "_stop_pressed", lambda turn: bool(stopped))
    asked: list[bool] = []
    turn = SimpleNamespace(
        state=SimpleNamespace(), session_key="chat-1-1", slot=SimpleNamespace(key="s")
    )

    async def main() -> bool:
        entered, gate = await _gated_to_thread(monkeypatch, wr)
        hold = asyncio.create_task(
            wr.hold_instead_of_sleep(turn, 1.0, on_stop=lambda now: asked.append(now) or True)
        )
        await await_until(entered, what="the binding stat's hop")
        stopped.append(True)  # the turn's Stop lands while the stat runs
        gate.set()
        return await await_until(hold, what="hold_instead_of_sleep")

    assert asyncio.run(main()) is True  # the turn ends now; it does not sleep the backoff
    rec = wr.recovery(turn.state)
    assert "s" not in rec.holds and "s" not in rec.held_stops and asked == []
