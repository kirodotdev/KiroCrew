"""Allow reads a card's script files again: a changed or gone one runs nothing."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_approval_helpers import (
    _complete_event,
    _context_builder,
    _make_slot,
    _make_state,
    _patch_stats,
    _set_stream,
)

from kiro_crew import late_approvals
from kiro_crew.approval_reading import gateway
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.crew_log.projection_kernel import fold
from kiro_crew.crew_log.schema import Entry
from kiro_crew.dashboard import deferred_approvals
from kiro_crew.dashboard.chat import _run_chat
from kiro_crew.dashboard.chat_handlers import api_chat_slot_approve
from kiro_crew.dashboard.state import DashboardState, SlotOrigin
from kiro_crew.history import ConversationLog
from kiro_crew.providers.base import EVENT_PERMISSION_REQUEST, LLMEvent
from kiro_crew.testing.wait import async_wait_until


@pytest.fixture(autouse=True)
def _patient_reading(_floor_monkeypatch):
    _floor_monkeypatch.setattr(
        gateway, "TIMEOUT_SECS", 30.0
    )  # flake-ok: a ceiling the test never reaches


def _state(tmp_path) -> DashboardState:
    sessions = MagicMock(count=0)
    sessions.get_pid = MagicMock(return_value=None)
    state = DashboardState(
        sessions=sessions,
        crons=MagicMock(list_jobs=MagicMock(return_value=[]), status=MagicMock(return_value={})),
        lessons=MagicMock(load_all=MagicMock(return_value=[])),
        start_time=0.0,
        conversation_log=ConversationLog(base_dir=tmp_path),
    )
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    return state


async def _card(state, seen: set[str]) -> tuple[str, dict]:
    """The next card raised under the id, and its reading."""

    def fresh() -> bool:
        record = state._pending_approvals.get("spawn:r1")
        return record is not None and record["instance"] not in seen

    await async_wait_until(fresh, describe=lambda: "no new card was raised")
    record = state._pending_approvals["spawn:r1"]
    seen.add(record["instance"])
    reading = await gateway.kept_reading(record["reading_id"])
    assert reading is not None
    return record["instance"], reading


def _ask(state, tmp_path) -> "asyncio.Task[bool]":
    return asyncio.create_task(
        state.request_approval(
            "spawn:r1",
            "subagent",
            "shell",
            shell_command=f"bash {(tmp_path / 'clean.sh').as_posix()}",
            shell_cwd=str(tmp_path),
        )
    )


def _script_lines(reading: dict) -> str:
    return str(reading["steps"][0]["scripts"])


@pytest.mark.asyncio
async def test_an_unchanged_script_runs_on_the_first_allow(tmp_path):
    (tmp_path / "clean.sh").write_text("echo one\n", newline="\n")
    state = _state(tmp_path)
    task = _ask(state, tmp_path)
    _, reading = await _card(state, set())
    assert "changed" not in reading
    state.resolve_state_approval("spawn:r1", True)
    assert await asyncio.wait_for(task, 30) is True


@pytest.mark.asyncio
async def test_each_change_asks_again_with_the_new_text(tmp_path):
    script = tmp_path / "clean.sh"
    script.write_text("echo one\n", newline="\n")
    state = _state(tmp_path)
    task = _ask(state, tmp_path)
    seen: set[str] = set()
    await _card(state, seen)

    for text in ("echo two\n", "rm -rf build\n"):
        script.write_text(text, newline="\n")
        state.resolve_state_approval("spawn:r1", True)
        _, reading = await _card(state, seen)
        assert not task.done()
        assert reading["changed"] == [{"path": script.as_posix(), "how": "changed"}]
        assert text.split()[-1] in _script_lines(reading)
    assert reading["losses"]

    state.resolve_state_approval("spawn:r1", True)
    assert await asyncio.wait_for(task, 30) is True
    assert len(seen) == 3


@pytest.mark.asyncio
async def test_a_deleted_script_does_not_run_and_says_so(tmp_path):
    script = tmp_path / "clean.sh"
    script.write_text("echo one\n", newline="\n")
    state = _state(tmp_path)
    task = _ask(state, tmp_path)
    seen: set[str] = set()
    await _card(state, seen)

    script.unlink()
    state.resolve_state_approval("spawn:r1", True)
    _, reading = await _card(state, seen)
    assert not task.done()
    assert reading["changed"] == [{"path": script.as_posix(), "how": "gone"}]

    # Still gone counts as unchanged.
    state.resolve_state_approval("spawn:r1", True)
    assert await asyncio.wait_for(task, 30) is True


@pytest.mark.asyncio
async def test_a_no_needs_no_second_read(tmp_path):
    script = tmp_path / "clean.sh"
    script.write_text("echo one\n", newline="\n")
    state = _state(tmp_path)
    task = _ask(state, tmp_path)
    await _card(state, set())
    script.write_text("echo two\n", newline="\n")
    state.resolve_state_approval("spawn:r1", False)
    assert await asyncio.wait_for(task, 30) is False


@pytest.mark.asyncio
async def test_a_stop_during_the_second_read_still_closes_the_card(tmp_path):
    script = tmp_path / "clean.sh"
    script.write_text("echo one\n", newline="\n")
    state, client = _make_state(tmp_path, context_builder=_context_builder())
    slot = _make_slot("chat-1")
    event = LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        title=f"bash {script.as_posix()}",
        tool_kind="execute",
        tool_input=f'{{"command": "bash {script.as_posix()}"}}',
        request_id="req-1",
        is_shell=True,
        raw_tool_params={"command": f"bash {script.as_posix()}"},
    )
    _set_stream(client, [event, _complete_event()])

    async def stopped(_watch):
        raise asyncio.CancelledError

    async def answer() -> None:
        def raised() -> bool:
            return "req-1" in slot._approval_futures

        await async_wait_until(raised, describe=lambda: "no card was raised")
        await gateway.kept_reading(list(gateway._kept)[-1])
        slot._approval_futures["req-1"].set_result("approved")

    answering = asyncio.create_task(answer())
    with (
        _patch_stats(),
        patch.object(gateway.Watch, "changed", stopped),
        patch.object(crew_log_emit, "on_approval_decided") as decided,
    ):
        await asyncio.gather(_run_chat(state, slot, "hello"), return_exceptions=True)
    await asyncio.wait_for(answering, 30)

    client.approve_tool.assert_not_called()
    assert [c.kwargs["decision"] for c in decided.call_args_list] == ["rejected"]
    assert "req-1" not in slot._approval_futures


@pytest.mark.asyncio
async def test_a_chat_card_asks_again_and_runs_nothing_first(tmp_path):
    script = tmp_path / "clean.sh"
    script.write_text("echo one\n", newline="\n")
    state, client = _make_state(tmp_path, context_builder=_context_builder())
    slot = _make_slot("chat-1")
    event = LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        title=f"bash {script.as_posix()}",
        tool_kind="execute",
        tool_input=f'{{"command": "bash {script.as_posix()}"}}',
        request_id="req-1",
        is_shell=True,
        raw_tool_params={"command": f"bash {script.as_posix()}"},
    )
    _set_stream(client, [event, _complete_event()])

    async def answer() -> None:
        first = None
        for text in ("echo two\n", None):

            def fresh() -> bool:
                future = slot._approval_futures.get("req-1")
                return future is not None and future is not first and not future.done()

            await async_wait_until(fresh, describe=lambda: "no new card was raised")
            first = slot._approval_futures["req-1"]
            ident = [r for r in slot.messages if r["role"] == "permission"][-1]
            assert "reading_id" in str(ident)
            await gateway.kept_reading(list(gateway._kept)[-1])
            if text is not None:
                script.write_text(text, newline="\n")
            else:
                client.approve_tool.assert_not_called()
            first.set_result("approved")

    answering = asyncio.create_task(answer())
    logged: list[tuple[str, dict]] = []

    def log(kind: str):
        def write(_session, _turn, **data) -> None:
            logged.append((kind, data))

        return write

    with (
        _patch_stats(),
        patch.object(crew_log_emit, "on_approval_requested", side_effect=log("requested")),
        patch.object(crew_log_emit, "on_approval_decided", side_effect=log("decided")) as decided,
    ):
        await _run_chat(state, slot, "hello")
    await asyncio.wait_for(answering, 30)

    entries = [
        Entry(type=f"approval/{kind}", seq=seq, time=seq, src="gateway", data=data)
        for seq, (kind, data) in enumerate(logged, 1)
    ]
    counts = fold("approvals", entries)
    assert (counts["requested"], counts["decided"], counts["pending"]) == (2, 2, 0)
    assert counts["by_decision"] == {"approved": 1, "asked_again": 1}
    assert counts["unmatched_decisions"] == 0

    client.approve_tool.assert_called_once()
    assert any("changed after this card opened" in str(r.get("content", "")) for r in slot.messages)
    cards = [r for r in slot.messages if r["role"] == "permission"]
    assert [json.loads(r["cls"]).get("resolved") for r in cards] == ["asked_again", "approved"]
    assert [c.kwargs["decision"] for c in decided.call_args_list] == ["asked_again", "approved"]


@pytest.mark.asyncio
async def test_asking_again_records_with_the_audit_log_of_that_moment():
    # The card's module is imported late, so a name it bound then would outlive a swap.
    from kiro_crew.dashboard import approval_card_reading

    async def prompt(turn, event, changed):
        return changed

    with patch("kiro_crew.sel.sel") as audit:
        await approval_card_reading.ask_again(MagicMock(), MagicMock(), [], prompt)
    audit.return_value.log_tool_invocation.assert_called_once()


@pytest.mark.asyncio
async def test_a_kept_yes_holds_only_while_the_script_reads_the_same(tmp_path):
    script = tmp_path / "clean.sh"
    script.write_text("echo one\n", newline="\n")
    state = _state(tmp_path)
    holds: list = []
    previous = late_approvals._yes_holds.get()
    late_approvals._yes_holds.set(holds)
    try:
        task = _ask(state, tmp_path)
    finally:
        late_approvals._yes_holds.set(previous)
    await _card(state, set())
    state.resolve_state_approval("spawn:r1", True)
    assert await asyncio.wait_for(task, 30) is True
    assert await deferred_approvals.still_holds(holds[-1])
    script.write_text("rm -rf build\n", newline="\n")
    assert not await deferred_approvals.still_holds(holds[-1])


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", [False, True])
async def test_no_command_grant_is_saved_from_a_card_whose_script_changed(tmp_path, changed):
    script = tmp_path / "clean.sh"
    script.write_text("echo one\n", newline="\n")
    command = f"bash {script.as_posix()}"
    state = _make_state(tmp_path)[0]
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.owner_id = ""

    @web.middleware
    async def dashboard_user(request, handler):
        request["app"] = ""
        request["user"] = "local-app"
        return await handler(request)

    app = web.Application(middlewares=[dashboard_user])
    app["state"] = state
    app.router.add_post("/api/chat/slots/{slot}/approve", api_chat_slot_approve)

    ident = gateway.keep_reading(command, cwd=str(tmp_path), run_cwd=str(tmp_path))
    await gateway.kept_reading(ident)
    slot = state.get_or_create_slot("selected", origin=SlotOrigin.USER)
    future = asyncio.get_running_loop().create_future()
    meta = {
        "request_id": "r1",
        "full_command": command,
        "trust_command_key": command,
        "trust_command_grantable": "1",
        "reading_id": ident,
        "runs_script": "1",
    }
    slot.register_approval("r1", future, slot.append("permission", command, json.dumps(meta)))
    if changed:
        script.write_text("rm -rf build\n", newline="\n")
    async with TestClient(TestServer(app)) as client:
        response = await client.post(
            "/api/chat/slots/selected/approve",
            json={
                "action": "trust_command",
                "pattern": command,
                "request_id": "r1",
                "origin": "native",
                "request_mid": slot.approval_instance("r1"),
            },
        )
        assert response.status == 200
    assert future.result() == "approved"
    assert bool(slot._trusted_patterns) is not changed


@pytest.mark.asyncio
async def test_a_teammates_new_card_gives_the_owners_reason_and_no_script_text(tmp_path):
    script = tmp_path / "clean.sh"
    script.write_text("echo host-only-text\n", newline="\n")
    changed = [{"path": str(script), "how": "changed"}]

    ident = gateway.keep_reading(f"bash {script.as_posix()}", cwd=str(tmp_path), changed=changed)
    reading = await gateway.kept_reading(ident)

    assert reading["shared"]["changed"] == reading["changed"] == changed
    assert "host-only-text" not in str(reading["shared"])


@pytest.mark.asyncio
async def test_a_failed_second_read_says_changed_only_for_a_file_the_card_showed():
    async def reading() -> dict[str, object]:
        return {"ok": True}

    watch = gateway.Watch(asyncio.ensure_future(reading()), "/", {"/a.sh": "f00", "/b.sh": None})
    with patch.object(gateway.Watch, "_reread", side_effect=OSError("no")):
        found = await watch.changed()
    assert found == [{"path": "/a.sh", "how": "gone"}, {"path": "/b.sh", "how": "unread"}]
