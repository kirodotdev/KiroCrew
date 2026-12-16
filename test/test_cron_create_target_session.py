"""``session_key`` on ``POST /api/crons``: a job that also posts into a chosen chat.

The create route accepts the chat, refuses one that is unknown, in another
namespace, in another member's memory or named by a hidden job, and the
delivery leg posts the result row into the chat the job stored.
"""

from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from body_stream_helpers import attach_body

from kiro_crew.cron import CronService
from kiro_crew.dashboard import cron_inject
from kiro_crew.dashboard.handlers import api_crons_create
from kiro_crew.validation import MAX_SHORT_STRING


def _request(body: dict, crons: CronService, slots: dict) -> MagicMock:
    state = MagicMock()
    state.crons = crons
    state.get_slot = lambda name: slots.get(name)
    request = MagicMock()
    request.app = {"state": state}
    attach_body(request, body)
    return request


def _body(**extra) -> dict:
    return {"name": "later", "message": "say hi", "delay": 3600, **extra}


@pytest.fixture()
def session_member(monkeypatch):
    """The member each session key's execution record names (absent: none)."""
    members: dict[str, str | None] = {}

    def _read(key, **_kw):
        if key not in members:
            return None
        return SimpleNamespace(member_id=members[key])

    monkeypatch.setattr("kiro_crew.execution_context.read_session_execution", _read)
    return members


def _chat(
    linked: str = "", app: str = "", *, key: str = "chat-1", channel_origin: bool = False
) -> SimpleNamespace:
    return SimpleNamespace(
        key=key, linked_session_key=linked, messages=[], _app=app, channel_origin=channel_origin
    )


async def _create(tmp_path, body, slots):
    crons = CronService(base_dir=tmp_path)
    resp = await api_crons_create(_request(body, crons, slots))
    return resp, json.loads(resp.text), crons.list_jobs(include_disabled=True)


@pytest.mark.asyncio
async def test_named_open_chat_is_stored_as_the_target(tmp_path, session_member):
    resp, data, jobs = await _create(tmp_path, _body(session_key="chat-1"), {"chat-1": _chat()})
    assert resp.status == 200, data
    assert [j.target_session_key for j in jobs] == ["dashboard:chat-1"]
    # The job keeps its own identity: the target is delivery only.
    assert jobs[0].session_key == ""
    # And the target survives a reload of the store.
    reloaded = CronService(base_dir=tmp_path).list_jobs(include_disabled=True)
    assert [j.target_session_key for j in reloaded] == ["dashboard:chat-1"]


@pytest.mark.asyncio
async def test_namespaced_key_is_accepted_as_given(tmp_path, session_member):
    slots = {"chat-1": _chat("dashboard:chat-1")}
    resp, data, jobs = await _create(tmp_path, _body(session_key="dashboard:chat-1"), slots)
    assert resp.status == 200, data
    assert jobs[0].target_session_key == "dashboard:chat-1"


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [_body(), _body(session_key=""), _body(session_key=None)])
async def test_no_session_key_stores_no_target(tmp_path, session_member, body):
    resp, data, jobs = await _create(tmp_path, body, {})
    assert resp.status == 200, data
    assert [j.target_session_key for j in jobs] == [""]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("session_key", "slots", "code"),
    [
        ("nope", {}, "unknown_session"),
        # A tab showing a channel's or a job's conversation is not this chat.
        ("chat-1", {"chat-1": _chat("slack:C1:1.2")}, "unknown_session"),
        # An app's own chat: delivery never posts into it, so naming it is refused.
        ("chat-1", {"chat-1": _chat(app="some-app")}, "unknown_session"),
        # A chat a script cron opened: no binder adopts it, so neither does delivery.
        (
            "chat-1",
            {"chat-1": SimpleNamespace(**vars(_chat()), _created_by="cron:j1")},
            "unknown_session",
        ),
        ("slack:C1:1.2", {}, "unsupported_session_namespace"),
        (42, {}, "invalid_session_key"),
        # Within the cap bare, over it once namespaced.
        ("x" * (MAX_SHORT_STRING - 3), {}, "invalid_session_key"),
    ],
)
async def test_unusable_chat_is_refused_and_nothing_is_written(
    tmp_path, session_member, session_key, slots, code
):
    resp, data, jobs = await _create(tmp_path, _body(session_key=session_key), slots)
    assert resp.status == 400
    assert data["code"] == code
    assert jobs == []


@pytest.mark.asyncio
async def test_app_naming_a_target_chat_is_denied_and_audited(tmp_path, monkeypatch):
    from kiro_crew.dashboard.handlers import cron_jobs

    recorder = MagicMock()
    monkeypatch.setattr("kiro_crew.dashboard.handlers.sel", lambda: recorder)
    request = _request({}, CronService(base_dir=tmp_path), {"chat-1": _chat()})
    request.get = lambda name, default=None: "some-app" if name == "app" else default
    key, err = await cron_jobs._resolve_target_session(
        request, request.app["state"], {"session_key": "chat-1"}, "", False
    )
    assert key == ""
    assert err is not None and err.status == 403
    [call] = recorder.log_api_access.call_args_list
    assert call.kwargs["caller"] == "app:some-app"
    assert call.kwargs["operation"] == "crons.create"
    assert call.kwargs["outcome"] == "denied"
    assert call.kwargs["resources"] == "an app cannot name a target chat"


@pytest.mark.asyncio
async def test_member_alias_targeting_own_chat_uses_canonical_identity(
    tmp_path, monkeypatch, session_member
):
    from kiro_crew import execution_context
    from kiro_crew.execution_context import MemoryStoreRef

    real_derive_execution = execution_context.derive_execution

    def _derive_execution(parent, *, target_member=None, **kwargs):
        if target_member == "Atlas":
            return replace(
                parent,
                member_id="atlas",
                store=MemoryStoreRef("atlas", "atlas"),
                selection_kind="member",
                template_id="atlas-agent",
                selection_name="Atlas",
            )
        return real_derive_execution(parent, target_member=target_member, **kwargs)

    monkeypatch.setattr(execution_context, "derive_execution", _derive_execution)
    session_member["dashboard:chat-1"] = "atlas"

    resp, data, jobs = await _create(
        tmp_path,
        _body(session_key="chat-1", member_id="Atlas"),
        {"chat-1": _chat()},
    )

    assert resp.status == 200, data
    assert [job.target_session_key for job in jobs] == ["dashboard:chat-1"]
    assert jobs[0].member_id == "atlas"


@pytest.mark.asyncio
async def test_unresolvable_member_keeps_store_invalid_cron_response(
    tmp_path, monkeypatch, session_member
):
    from kiro_crew import execution_context

    def _reject_member(*_args, **_kwargs):
        raise ValueError("unknown member")

    monkeypatch.setattr(execution_context, "derive_execution", _reject_member)
    session_member["dashboard:chat-1"] = "another-member"

    resp, data, jobs = await _create(
        tmp_path,
        _body(session_key="chat-1", member_id="missing"),
        {"chat-1": _chat()},
    )

    assert resp.status == 400
    assert data["code"] == "invalid_cron"
    assert jobs == []


@pytest.mark.asyncio
async def test_chat_of_another_member_is_refused(tmp_path, session_member):
    session_member["dashboard:chat-1"] = "other-bot"
    resp, data, jobs = await _create(tmp_path, _body(session_key="chat-1"), {"chat-1": _chat()})
    assert resp.status == 400
    assert data["code"] == "session_member_mismatch"
    assert jobs == []


@pytest.mark.asyncio
async def test_hidden_job_cannot_name_a_chat(tmp_path, session_member):
    body = _body(session_key="chat-1", hide_in_chat=True)
    resp, data, jobs = await _create(tmp_path, body, {"chat-1": _chat()})
    assert resp.status == 400
    assert data["code"] == "hidden_job_cannot_target_session"
    assert jobs == []


def _job(target: str, *, job_id: str = "abcd1234", member_id: str = "") -> SimpleNamespace:
    return SimpleNamespace(
        id=job_id,
        name="later",
        member_id=member_id,
        target_session_key=target,
        last_result_stamp=" · Nov 26, 2026, 12:00:00 AM UTC",
        last_result_ts=1795651200.123456,
    )


@pytest.fixture()
def notes(monkeypatch):
    """Each note handed to the slot-note door: (slot, kwargs). The fake shows it at once."""
    from kiro_crew.dashboard import chat_handlers

    sent: list[tuple] = []

    async def _deliver(_state, slot, **kwargs):
        sent.append((slot, kwargs))
        slot.messages.append({"content": kwargs["content"]})
        return chat_handlers.NoteDelivery(deferred=False, context_skipped=False)

    monkeypatch.setattr(chat_handlers, "deliver_note", _deliver)
    monkeypatch.setattr("kiro_crew.dashboard.session_control._has_channel_mirror", _no_mirror)
    return sent


def _no_mirror(_state, _slot, **_kw) -> bool:
    return False


def _state_with(slots: dict) -> MagicMock:
    state = MagicMock()
    state.get_slot = lambda name: slots.get(name)
    return state


@pytest.mark.asyncio
async def test_result_is_posted_into_the_target_chat_once(notes, session_member):
    chat = _chat()
    state = _state_with({"chat-1": chat})
    job = _job("dashboard:chat-1")

    assert await cron_inject.post_result_to_target_session(state, job, "hello") is True
    assert [slot for slot, _kw in notes] == [chat]
    assert notes[0][1]["content"].endswith("\n\nhello")
    # The same result again does not stack a second copy.
    assert await cron_inject.post_result_to_target_session(state, job, "hello") is False
    assert len(notes) == 1


@pytest.mark.asyncio
async def test_result_goes_through_the_durable_note_door(notes, session_member):
    """A note held durably waits out a running turn instead of replacing its answer."""
    chat = _chat()
    state = _state_with({"chat-1": chat})

    assert await cron_inject.post_result_to_target_session(state, _job("dashboard:chat-1"), "hi")
    ((_slot, kwargs),) = notes
    assert kwargs["durable"] is True
    assert kwargs["source"] == cron_inject.CRON_TARGET_NOTE_SOURCE


@pytest.mark.asyncio
async def test_result_already_held_for_the_chat_is_not_held_twice(notes, session_member):
    chat = _chat()
    state = _state_with({"chat-1": chat})
    job = _job("dashboard:chat-1")
    assert await cron_inject.post_result_to_target_session(state, job, "hi")
    # Move the note from the window into the turn-end hold.
    chat._deferred_notes = [{"content": chat.messages.pop()["content"]}]

    assert await cron_inject.post_result_to_target_session(state, job, "hi") is False
    assert len(notes) == 1


@pytest.mark.asyncio
async def test_long_result_is_clipped_to_fit_a_held_note(notes, session_member):
    from kiro_crew.dashboard.slot_buffers import MAX_DEFERRED_NOTE_CHARS

    state = _state_with({"chat-1": _chat()})
    assert await cron_inject.post_result_to_target_session(
        state, _job("dashboard:chat-1"), "x" * (MAX_DEFERRED_NOTE_CHARS * 2)
    )
    content = notes[0][1]["content"]
    assert len(content) == MAX_DEFERRED_NOTE_CHARS
    assert content.endswith(cron_inject._TARGET_NOTE_CLIPPED)


@pytest.mark.asyncio
async def test_a_refused_note_reports_no_post(monkeypatch, session_member):
    from aiohttp import web

    from kiro_crew.dashboard import chat_handlers

    async def _refuse(*_a, **_k):
        return web.json_response({"code": "deferred_notes_full"}, status=429)

    monkeypatch.setattr(chat_handlers, "deliver_note", _refuse)
    state = _state_with({"chat-1": _chat()})
    assert (
        await cron_inject.post_result_to_target_session(state, _job("dashboard:chat-1"), "hi")
        is False
    )


@pytest.mark.asyncio
async def test_target_chat_member_change_posts_nothing(notes, session_member):
    session_member["dashboard:chat-1"] = "other-bot"
    state = _state_with({"chat-1": _chat()})

    assert (
        await cron_inject.post_result_to_target_session(state, _job("dashboard:chat-1"), "hello")
        is False
    )
    assert notes == []


@pytest.mark.asyncio
async def test_result_posts_when_target_chat_member_matches(notes, session_member):
    session_member["dashboard:chat-1"] = "atlas"
    chat = _chat()
    state = _state_with({"chat-1": chat})

    assert await cron_inject.post_result_to_target_session(
        state, _job("dashboard:chat-1", member_id="atlas"), "hello"
    )
    assert [slot for slot, _kw in notes] == [chat]


@pytest.mark.asyncio
async def test_existing_pending_target_loads_window_before_reading_messages(
    monkeypatch, notes, session_member
):
    class PendingChat:
        key = "chat-1"
        linked_session_key = ""
        window_pending = True

        def __init__(self):
            self._messages = []

        @property
        def messages(self):
            assert self.window_pending is False
            return self._messages

    chat = PendingChat()
    loaded = []

    async def _load_window(slot):
        loaded.append(slot)
        slot.window_pending = False

    monkeypatch.setattr("kiro_crew.dashboard.state.load_window_off_loop", _load_window)
    state = _state_with({"chat-1": chat})

    assert await cron_inject.post_result_to_target_session(state, _job("dashboard:chat-1"), "hello")
    assert loaded == [chat]


@pytest.mark.asyncio
async def test_same_named_jobs_post_identical_results_to_one_chat(notes, session_member):
    state = _state_with({"chat-1": _chat()})

    first = _job("dashboard:chat-1", job_id="job-one")
    second = _job("dashboard:chat-1", job_id="job-two")
    assert await cron_inject.post_result_to_target_session(state, first, "same result")
    assert await cron_inject.post_result_to_target_session(state, second, "same result")

    posted = [kw["content"] for _slot, kw in notes]
    assert len(posted) == 2
    assert "<!-- cron-run:job-one:1795651200.123456 -->" in posted[0]
    assert "<!-- cron-run:job-two:1795651200.123456 -->" in posted[1]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("target", "slots"),
    [
        ("", {"chat-1": _chat()}),
        ("dashboard:chat-1", {"chat-1": _chat("slack:C1:1.2")}),
    ],
)
async def test_no_target_or_relinked_chat_posts_nothing(notes, session_member, target, slots):
    state = _state_with(slots)
    assert await cron_inject.post_result_to_target_session(state, _job(target), "hi") is False
    assert notes == []


def _orchestrator():
    from kiro_crew.slack import gateway

    gw = gateway.GatewayOrchestrator.__new__(gateway.GatewayOrchestrator)
    gw.dashboard_state = MagicMock()
    gw.slack = None
    gw._deliver_cron_to_channel = AsyncMock(return_value=False)
    return gw


@pytest.mark.asyncio
@pytest.mark.parametrize("posted", [True, False])
async def test_a_target_post_advances_duplicate_suppression(monkeypatch, posted):
    """Only a post the chat accepted counts as delivered, so a repeat is suppressed."""
    from kiro_crew.cron import CronJob
    from kiro_crew.slack import gateway

    async def _post(_state, _job, _text):
        return posted

    monkeypatch.setattr(cron_inject, "post_result_to_target_session", _post)
    job = CronJob(
        id="abcd1234",
        name="later",
        message="check",
        persistent_session=False,
        target_session_key="dashboard:chat-1",
    )
    await gateway.GatewayOrchestrator._deliver_cron_agent_result(
        _orchestrator(), job, "cron:abcd1234", MagicMock(), "same", "hash-same", None, None
    )
    assert job.last_posted_hash == ("hash-same" if posted else "")


@pytest.mark.asyncio
async def test_unbound_channel_tab_is_not_a_dashboard_target(tmp_path, notes, session_member):
    """A channel tab surfaced unbound stores to the channel's transcript, not this key's."""
    channel_tab = _chat(key="slack_C1_1.2", channel_origin=True)
    slots = {"slack_C1_1.2": channel_tab}

    resp, data, jobs = await _create(tmp_path, _body(session_key="slack_C1_1.2"), slots)
    assert (resp.status, data["code"], jobs) == (400, "unknown_session", [])

    state = _state_with(slots)
    job = _job("dashboard:slack_C1_1.2")
    assert await cron_inject.post_result_to_target_session(state, job, "hi") is False
    assert notes == []


@pytest.mark.asyncio
async def test_mirrored_chat_gets_the_note_without_its_context(monkeypatch, notes, session_member):
    """A chat mirrored to a channel republishes its next reply there: no context half."""
    monkeypatch.setattr(
        "kiro_crew.dashboard.session_control._has_channel_mirror", lambda _state, _slot, **_k: True
    )
    state = _state_with({"chat-1": _chat()})

    assert await cron_inject.post_result_to_target_session(state, _job("dashboard:chat-1"), "hi")
    ((_slot, kwargs),) = notes
    assert kwargs["context_withheld"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        # An unreadable or corrupt metadata line.
        OSError("metadata unreadable"),
        pytest.param("unknown", id="unreadable-record"),
        # A chat from before 0.7.0.6: a member_id but no execution context.
        pytest.param("missing", id="no-execution-context"),
    ],
)
async def test_unreadable_target_record_is_refused_not_a_crash(monkeypatch, tmp_path, error):
    from kiro_crew.memory_stores import MissingExecutionIdentity, UnknownMemoryStore

    raised = {
        "unknown": UnknownMemoryStore("unreadable session record"),
        "missing": MissingExecutionIdentity("member_id but no execution_context"),
    }.get(error, error)

    def _read(_key, **_kw):
        raise raised

    monkeypatch.setattr("kiro_crew.execution_context.read_session_execution", _read)
    resp, data, jobs = await _create(tmp_path, _body(session_key="chat-1"), {"chat-1": _chat()})
    assert (resp.status, data["code"], jobs) == (400, "unknown_session", [])
