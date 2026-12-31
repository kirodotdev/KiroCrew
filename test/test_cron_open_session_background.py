"""A script cron can open a session in the background: listed nowhere, asking nobody.

``ctx.open_session(name, background=True)`` sends ``background: true`` on
``POST /api/chat/slots``. Only an attested cron job may ask, and only for a slot it
mints. The slot is muted, left out of every slot list and of Older sessions, keeps
the flag across a restart, and declines at once any approval card or MCP question
it would show, since no person can see it (``dashboard/background_slots``).
"""

from __future__ import annotations

import asyncio
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from dashboard_approval_helpers import (
    _complete_event,
    _context_builder,
    _make_slot,
    _make_state,
    _patch_stats,
    _permission_event,
    _set_stream,
)

from kiro_crew.dashboard import background_slots, chat_runner
from kiro_crew.dashboard.chat import _run_chat
from kiro_crew.dashboard.chat_utils import HOST_DECLINE_CAUSE_META_KEY
from kiro_crew.hooks import ToolHookResult
from kiro_crew.providers.base import EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.testing.wait import async_wait_until

_CRON_KEY = "cron:nightly-dispatcher"
#: ``deny_notice.DENY_CAUSE_BACKGROUND_NO_ASKER``, spelled out so a rename shows here.
_CAUSE = "background_no_asker"


def _make_route(tmp_path, monkeypatch, *, creator: str = _CRON_KEY):
    from aiohttp import web
    from chat_test_helpers import _make_ready_kiro_prerequisite

    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.dashboard.chat import api_chat_slot_create
    from kiro_crew.dashboard.state import DashboardState
    from kiro_crew.history import ConversationLog

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    sessions = MagicMock(count=0)
    sessions.remove = AsyncMock()
    sessions.recycle_background = AsyncMock()
    sessions.get_pid = MagicMock(return_value=None)
    state = DashboardState(
        sessions=sessions,
        crons=MagicMock(list_jobs=MagicMock(return_value=[]), status=MagicMock(return_value={})),
        lessons=MagicMock(load_all=MagicMock(return_value=[])),
        start_time=0.0,
        conversation_log=ConversationLog(base_dir=tmp_path),
    )
    state.kiro_prerequisite_service = _make_ready_kiro_prerequisite()

    async def _cron_creator(_request):
        return creator

    monkeypatch.setattr(chat_handlers, "cron_slot_creator", _cron_creator)
    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/chat/slots", api_chat_slot_create)
    return state, app


async def _open(state, app, body: dict):
    from aiohttp.test_utils import TestClient, TestServer

    async with TestClient(TestServer(app)) as client:
        response = await client.post("/api/chat/slots", json=body)
        return response.status, await response.json()


def _listed_keys(state) -> set[str]:
    from kiro_crew.dashboard.state_parts.slots_frame import _lineage_rows

    return {row["key"] for row in state.serialize_slots()} | {
        row["key"] for row in _lineage_rows(state)
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("body, hidden", [({"background": True}, True), ({}, False)])
async def test_a_cron_session_is_hidden_and_muted_only_when_asked(
    tmp_path, monkeypatch, body, hidden
):
    from kiro_crew.dashboard.notification_coordinator import session_is_muted

    state, app = _make_route(tmp_path, monkeypatch)
    status, _row = await _open(state, app, {"name": "nightly", **body})
    assert status == 200

    slot = state._slots["nightly"]
    assert {
        "flag": background_slots.is_background(slot),
        "muted": session_is_muted(state, "dashboard:nightly"),
        "saved line": state.conversation_log.get_metadata("dashboard:nightly").get("background")
        is True,
        "listed": "nightly" in _listed_keys(state),
    } == {"flag": hidden, "muted": hidden, "saved line": hidden, "listed": not hidden}


@pytest.mark.asyncio
async def test_a_caller_that_is_not_a_cron_is_refused_and_nothing_is_minted(tmp_path, monkeypatch):
    state, app = _make_route(tmp_path, monkeypatch, creator="")
    status, payload = await _open(state, app, {"name": "mine", "background": True})

    assert (status, payload.get("code")) == (403, "background_not_allowed")
    assert "mine" not in state._slots


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["true", 1, None])
async def test_a_background_value_that_is_not_a_boolean_is_refused(tmp_path, monkeypatch, value):
    state, app = _make_route(tmp_path, monkeypatch)
    status, payload = await _open(state, app, {"name": "nightly", "background": value})

    assert (status, payload.get("code")) == (400, "invalid_background")
    assert "nightly" not in state._slots


@pytest.mark.asyncio
async def test_naming_an_open_session_again_does_not_hide_it(tmp_path, monkeypatch):
    state, app = _make_route(tmp_path, monkeypatch)
    assert (await _open(state, app, {"name": "nightly"}))[0] == 200
    assert (await _open(state, app, {"name": "nightly", "background": True}))[0] == 200

    assert background_slots.is_background(state._slots["nightly"]) is False
    assert "nightly" in _listed_keys(state)


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["recent", "open", "targeted", "resume"])
@pytest.mark.parametrize("matching_birth", [True, False], ids=["matching", "replaced"])
async def test_restore_checks_the_gateway_birth_off_the_loop(
    tmp_path, monkeypatch, entry, matching_birth
):
    from kiro_crew import background_session_birth
    from kiro_crew.dashboard import chat_persistence
    from kiro_crew.dashboard.chat_handlers import resume_slot_from_history

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    state, app = _make_route(tmp_path, monkeypatch)
    assert (await _open(state, app, {"name": "nightly", "background": True}))[0] == 200
    slot = state._slots["nightly"]
    slot.append("user", "run report")
    await chat_persistence.save_slot_off_loop(state, slot)
    line: dict[str, object] = {"background": not matching_birth}
    if not matching_birth:
        line["created_at"] = "2000-01-01T00:00:00+00:00"
    await asyncio.to_thread(state.conversation_log.update_metadata, "dashboard:nightly", line)
    (tmp_path / "open_slots.json").write_text(json.dumps({"keys": ["nightly"]}))

    reopened, _ = _make_route(tmp_path, monkeypatch)
    loop_thread = threading.get_ident()
    read_threads: list[int] = []
    birth_record = background_session_birth._birth_record

    def observe_read(key):
        read_threads.append(threading.get_ident())
        return birth_record(key)

    monkeypatch.setattr(background_session_birth, "_birth_record", observe_read)
    if entry == "recent":
        await chat_persistence.restore_recent_sessions_async(reopened)
    elif entry == "open":
        await chat_persistence.restore_open_slots_async(reopened)
    elif entry == "targeted":
        await chat_persistence.rehydrate_slot_from_history_async(reopened, "nightly")
    else:
        outcome = await resume_slot_from_history(
            reopened, name="nightly", history_key="dashboard:nightly", rebind_manager=False
        )
        assert outcome.refusal is None

    assert read_threads and loop_thread not in read_threads
    restored = reopened._slots["nightly"]
    assert background_slots.is_background(restored) is matching_birth
    assert ("nightly" not in _listed_keys(reopened)) is matching_birth


@pytest.mark.asyncio
async def test_its_closed_transcript_is_left_out_of_older_sessions(tmp_path, monkeypatch):
    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop
    from kiro_crew.dashboard.handlers.sessions_parts.history_reads import _is_user_listed_row

    state, app = _make_route(tmp_path, monkeypatch)
    for body in ({"name": "hidden", "background": True}, {"name": "shown"}):
        assert (await _open(state, app, body))[0] == 200
        slot = state._slots[body["name"]]
        slot.append("user", "run report")
        await save_slot_off_loop(state, slot)

    log = state.conversation_log
    rows = {row["key"]: row for row in log.list_sessions()}
    listed = {
        key: _is_user_listed_row(log, rows[key]) for key in ("dashboard_hidden", "dashboard_shown")
    }
    assert listed == {"dashboard_hidden": False, "dashboard_shown": True}


# ── a turn in a background session ──


def _background_turn(tmp_path, *, trust: bool = False, background: bool = True, event=None):
    state, client = _make_state(tmp_path, context_builder=_context_builder(ToolHookResult.allow()))
    slot = _make_slot("nightly", trust=trust)
    slot.background = background
    client.context_usage_pct = MagicMock(return_value=0.0)
    client.last_prompt_stats = None
    _set_stream(
        client,
        [
            event or _permission_event(title="git push"),
            LLMEvent(kind=EVENT_TEXT_CHUNK, text="Done."),
            _complete_event(),
        ],
    )
    return state, client, slot


async def _run(state, slot) -> None:
    await _run_chat(state, slot, "push the branch")
    if slot.task:
        await slot.task


@pytest.mark.asyncio
async def test_a_card_in_a_background_session_is_declined_at_once(tmp_path):
    state, client, slot = _background_turn(tmp_path)

    with _patch_stats(), patch("kiro_crew.dashboard.chat_runner.sel"):
        # No answer ever comes: a card that waited would hold the turn past this bound.
        await asyncio.wait_for(_run(state, slot), timeout=60)

    client.approve_tool.assert_not_called()
    assert client.reject_tool.call_args.args[0] == "req-1"
    assert not slot._approval_futures or all(f.done() for f in slot._approval_futures.values())
    [card] = [m for m in slot.messages if m.get("role") == "permission"]
    assert json.loads(card["cls"])["resolved"] == "rejected"
    [row] = [m for m in slot.messages if m.get("content") == background_slots.DECLINE_NOTICE]
    assert (row["role"], row["meta"][HOST_DECLINE_CAUSE_META_KEY]) == ("error", _CAUSE)


@pytest.mark.asyncio
async def test_a_card_in_a_listed_session_still_waits_for_its_answer(tmp_path):
    state, client, slot = _background_turn(tmp_path, background=False)

    def _asked() -> bool:
        future = slot._approval_futures.get("req-1")
        return future is not None and not future.done()

    async def _approve_when_asked():
        # A plain bool: the helper awaits an awaitable result, and a future is one.
        await async_wait_until(_asked, describe=lambda: list(slot._approval_futures))
        slot._approval_futures["req-1"].set_result("approved")

    answerer = asyncio.ensure_future(_approve_when_asked())
    with _patch_stats(), patch("kiro_crew.dashboard.chat_runner.sel"):
        await asyncio.wait_for(_run(state, slot), timeout=60)
    await answerer

    client.approve_tool.assert_called()
    assert not any(m.get("content") == background_slots.DECLINE_NOTICE for m in slot.messages)


@pytest.mark.asyncio
async def test_trust_still_answers_a_call_in_a_background_session(tmp_path):
    state, client, slot = _background_turn(tmp_path, trust=True)

    with _patch_stats(), patch("kiro_crew.dashboard.chat_runner.sel"):
        await asyncio.wait_for(_run(state, slot), timeout=60)

    client.approve_tool.assert_called()
    assert not any(m.get("content") == background_slots.DECLINE_NOTICE for m in slot.messages)


def _cloud_teardown():
    from test_deny_session_override import _shell_event

    command = "aws ec2 terminate-instances --instance-ids i-made-up"
    return _shell_event(
        title=f"Running: {command}",
        tool_input=json.dumps({"command": command}),
        request_id="req-1",
        tool_call_id="call-1",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("background", [True, False], ids=["background", "listed"])
async def test_a_cloud_command_under_trust_is_declined_unasked_in_a_background_session(
    tmp_path, monkeypatch, background
):
    """Nobody can see the card in a background session, so it is declined at once."""
    from kiro_crew.security import soft_confirm

    soft_confirm.reset_cache()
    log = MagicMock()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: log)
    state, client, slot = _background_turn(
        tmp_path, trust=True, background=background, event=_cloud_teardown()
    )

    async def _person_rejects():
        await async_wait_until(
            lambda: "req-1" in slot._approval_futures,
            describe=lambda: list(slot._approval_futures),
        )
        slot._approval_futures["req-1"].set_result("rejected")

    person = None if background else asyncio.ensure_future(_person_rejects())
    with _patch_stats(), patch("kiro_crew.dashboard.chat_runner.sel"):
        await asyncio.wait_for(_run(state, slot), timeout=60)
    if person is not None:
        await person
    soft_confirm.reset_cache()

    client.approve_tool.assert_not_called()
    audited = [
        c
        for c in log.log_tool_invocation.call_args_list
        if c.kwargs.get("outcome") == soft_confirm.UNATTENDED_OUTCOME
    ]
    cards = [json.loads(m["cls"]) for m in slot.messages if m.get("role") == "permission"]
    assert (audited, [bool(card.get("soft_confirm")) for card in cards]) == ([], [True])
    declines = [
        m["meta"][HOST_DECLINE_CAUSE_META_KEY]
        for m in slot.messages
        if m.get("content") == background_slots.DECLINE_NOTICE
    ]
    assert declines == ([_CAUSE] if background else [])


@pytest.mark.asyncio
async def test_an_mcp_question_in_a_background_session_is_declined_unasked(tmp_path, monkeypatch):
    state, _client = _make_state(tmp_path)
    slot = _make_slot("nightly")
    slot.background = True
    audited: list[dict] = []
    fake_sel = MagicMock()
    fake_sel.log_tool_invocation.side_effect = lambda **kw: audited.append(kw)
    monkeypatch.setattr(chat_runner, "sel", lambda: fake_sel)
    answer = AsyncMock()
    turn = SimpleNamespace(
        _kas_wake=False,
        client=SimpleNamespace(answer_elicitation=answer),
        session_key="dashboard:nightly",
        slot=slot,
        state=state,
        _seen_tool_identity={},
    )
    event = SimpleNamespace(
        request_id="rid-1",
        tool_call_id="tool-1",
        title="",
        elicitation={"mode": "form", "message": "Deploy now?", "fields": []},
    )

    await asyncio.wait_for(chat_runner._on_elicitation_request(turn, event), timeout=30)

    answer.assert_awaited_once_with("rid-1", "decline", None, person=False)
    assert "rid-1" not in slot._approval_futures
    assert not any(m.get("role") == "elicitation" for m in slot.messages)
    [row] = [m for m in slot.messages if m.get("role") == "error"]
    assert (row["content"], row["meta"][HOST_DECLINE_CAUSE_META_KEY]) == (
        background_slots.DECLINE_NOTICE,
        _CAUSE,
    )
    assert [(r["outcome"], r["metadata"]["reason"]) for r in audited] == [("decline", _CAUSE)]


@pytest.mark.asyncio
async def test_only_a_gateway_recorded_birth_hides_the_same_transcript(tmp_path, monkeypatch):
    from kiro_crew.dashboard.handlers.sessions_parts.history_reads import _is_user_listed_row
    from kiro_crew.dashboard.slot_persistence import metadata_codec as codec

    state, app = _make_route(tmp_path, monkeypatch)
    assert (await _open(state, app, {"name": "nightly", "background": True}))[0] == 200
    line = state.conversation_log.get_metadata("dashboard:nightly")
    other = state.get_or_create_slot("other")
    codec.apply(state, other, line, codec.Restore(name="other"))
    row = {
        "key": "dashboard_other",
        "created": line["created_at"],
        "background": True,
        "title": "Other",
    }
    assert (
        background_slots.is_background(other),
        _is_user_listed_row(state.conversation_log, row, indexed=True),
    ) == (False, True)


@pytest.mark.asyncio
@pytest.mark.parametrize("send", [False, True], ids=["open", "send"])
async def test_cron_reopen_keeps_its_original_background_birth(tmp_path, monkeypatch, send):
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.chat import api_chat
    from kiro_crew.dashboard.chat_api.slot_lifecycle import close_slot
    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop

    state, app = _make_route(tmp_path, monkeypatch)
    app.router.add_post("/api/chat", api_chat)
    assert (await _open(state, app, {"name": "nightly", "background": True}))[0] == 200
    slot = state._slots["nightly"]
    slot.append("user", "first run")
    await close_slot(state, slot, slot.key)
    line = state.conversation_log.get_metadata("dashboard:nightly")
    if send:
        async with TestClient(TestServer(app)) as client:
            response = await client.post(
                "/api/chat?ws=1", json={"slot": "nightly", "message": "report"}
            )
            assert response.status == 200, await response.text()
        slot = state._slots["nightly"]
    else:
        assert (await _open(state, app, {"name": "nightly", "background": False}))[0] == 200
        slot = state._slots["nightly"]
    slot.append("user", "second run")
    await save_slot_off_loop(state, slot)
    saved = state.conversation_log.get_metadata("dashboard:nightly")
    assert (
        slot.background,
        slot.muted,
        "nightly" in _listed_keys(state),
        saved.get("background"),
        saved["created_at"],
    ) == (True, True, False, True, line["created_at"])


@pytest.mark.asyncio
@pytest.mark.parametrize("born_hidden", [False, True], ids=["never-hidden", "other-birth"])
async def test_cron_reopen_ignores_a_saved_background_flag_without_its_birth(
    tmp_path, monkeypatch, born_hidden
):
    from kiro_crew.dashboard.chat_api.slot_lifecycle import close_slot

    state, app = _make_route(tmp_path, monkeypatch)
    assert (await _open(state, app, {"name": "nightly", "background": born_hidden}))[0] == 200
    slot = state._slots["nightly"]
    slot.append("user", "first run")
    await close_slot(state, slot, slot.key)
    forged = {"background": True, "created_at": "2000-01-01T00:00:00+00:00"}
    await asyncio.to_thread(state.conversation_log.update_metadata, "dashboard:nightly", forged)
    assert (await _open(state, app, {"name": "nightly"}))[0] == 200
    slot = state._slots["nightly"]
    assert (slot.background, "nightly" in _listed_keys(state)) == (False, True)


@pytest.mark.asyncio
async def test_no_slot_patch_frame_carries_a_background_key(tmp_path, monkeypatch):
    state, app = _make_route(tmp_path, monkeypatch)
    assert (await _open(state, app, {"name": "nightly", "background": True}))[0] == 200
    assert (await _open(state, app, {"name": "shown"}))[0] == 200
    patches = MagicMock()
    full = MagicMock()
    monkeypatch.setattr(state, "_has_slot_patch_clients", lambda: True)
    monkeypatch.setattr(state, "_has_legacy_slots_audience", lambda: False)
    monkeypatch.setattr(state, "_send_slot_patch", patches)
    monkeypatch.setattr(state, "push_slots_update", full)
    for key in ("nightly", "shown"):
        state._slots[key].title = f"{key} report"
        state.push_slot_patch(key, ["title"])
    state.push_subagent_patch()
    frames = json.dumps([call.args for call in patches.call_args_list])
    assert ("nightly" in frames, "shown" in frames, full.call_count) == (False, True, 1)


@pytest.mark.asyncio
async def test_direct_questions_in_background_never_register_a_card(tmp_path, monkeypatch):
    from kiro_crew.dashboard.handlers.browser_card_ask import asks_nobody
    from kiro_crew.dashboard.state_parts import dashboard_services

    state, app = _make_route(tmp_path, monkeypatch)
    assert (await _open(state, app, {"name": "nightly", "background": True}))[0] == 200
    questions = dashboard_services.QuestionCoordinator()
    monkeypatch.setattr(questions, "open_agent_ask", AsyncMock(return_value=1))
    # The coordinator the state holds; ``_questions_for`` reads it from here.
    state._question_coordinator = questions
    key = "dashboard:nightly"
    assert (await state.open_agent_ask("ask", "nightly", key, []), asks_nobody(state, key)) == (
        0,
        True,
    )
    questions.open_agent_ask.assert_not_awaited()


@pytest.mark.parametrize("shared", [True, False])
def test_crew_api_filters_background_chats_before_creator_admission(shared):
    from kiro_crew.dashboard.crew_api_chat_rows import listed

    row = {"key": "nightly", "history_key": "dashboard:nightly", "memory_mode": "persistent"}
    slot = SimpleNamespace(background=False)
    options = {"shared": shared, "any_creator": True}
    assert listed(row, slot, lambda _: True, **options)
    slot.background = True
    assert not listed(row, slot, lambda _: True, **options)


@pytest.mark.asyncio
async def test_background_create_preserves_a_hidden_folder(tmp_path, monkeypatch):
    state, app = _make_route(tmp_path, monkeypatch)
    state._folders = [{"id": "reports", "name": "Reports", "hidden": True}]
    assert (
        await _open(state, app, {"name": "nightly", "folder_id": "reports", "background": True})
    )[0] == 200
    assert (state._slots["nightly"].folder_id, state._folders[0]["hidden"]) == ("reports", True)


@pytest.mark.asyncio
async def test_background_refusal_audits_the_background_operation_even_when_muted(
    tmp_path, monkeypatch
):
    from kiro_crew.dashboard import slot_create_background

    state, app = _make_route(tmp_path, monkeypatch, creator="")
    audit = MagicMock()
    monkeypatch.setattr(slot_create_background, "sel", lambda: audit)
    status, response = await _open(state, app, {"name": "mine", "background": True, "muted": True})
    assert (status, response["code"]) == (403, "background_not_allowed")
    assert audit.log_api_access.call_args.kwargs["operation"] == "chat.slot_create_background"


@pytest.mark.asyncio
async def test_background_messages_and_completions_still_reach_direct_readers(
    tmp_path, monkeypatch
):
    from kiro_crew.dashboard.chat_turn.queue_cycle import _send_chat_done

    state, app = _make_route(tmp_path, monkeypatch)
    assert (await _open(state, app, {"name": "nightly", "background": True}))[0] == 200
    slot = state._slots["nightly"]
    frames = MagicMock()
    monkeypatch.setattr(state, "_send_ws_all", frames)
    monkeypatch.setattr(state, "_ws_clients", [object()])
    slot.append("assistant", "report")
    state.broadcast_ws("chat_message", {"slot": slot.key, "role": "user", "content": "next"})
    await _send_chat_done(state, slot, payload={"slot": slot.key, "turn": 1})
    sent = [
        (kind, row.get("content"), row.get("background"))
        for kind, row, _ in (call.args for call in frames.call_args_list)
        if kind in {"chat_message", "chat_done"}
    ]
    assert sent == [
        ("chat_message", "report", True),
        ("chat_message", "next", True),
        ("chat_done", None, True),
    ]


@pytest.mark.asyncio
async def test_a_deleted_background_birth_cannot_hide_a_later_chat_of_the_same_name(
    tmp_path, monkeypatch
):
    from kiro_crew.background_session_birth import recorded
    from kiro_crew.dashboard.chat_api.slot_lifecycle import close_slot

    state, app = _make_route(tmp_path, monkeypatch)
    assert (await _open(state, app, {"name": "nightly", "background": True}))[0] == 200
    slot = state._slots["nightly"]
    slot.append("user", "report")
    await close_slot(state, slot, slot.key)
    key = "dashboard:nightly"
    born = state.conversation_log.get_metadata(key)["created_at"]
    assert recorded(key, born)
    assert state.conversation_log.delete_session(key)
    assert not recorded(key, born)
    assert (await _open(state, app, {"name": "nightly"}))[0] == 200
    assert "nightly" in _listed_keys(state)
