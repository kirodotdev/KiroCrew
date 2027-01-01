"""A background job's result reaches its chat although its session ends before the chat reads it.

KAS tells a job's end in a turn of its own, the job's wake. When the chat's session is
replaced, or its engine exits, before the chat reads that turn, nobody tells the result. So
a model pick moves the session of a chat with a job in place. And a result whose session
ended all the same is owed to the next prompt of the chat, which Kiro Crew starts itself
(``test_failed_job_turns.py``).
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_slot_switch_atomicity_helpers import _MODEL_A, _MODEL_B, _mock_state
from remove_slot_for_history_key_helpers import (
    _make_slot,
    _make_state,
    _remove_slot_for_history_key,
)
from session_helpers import _mock_provider_factory, cfg_fixture  # noqa: F401 -- requested by name
from test_chat_slot_switch_atomicity_linked_session import _make_app_as
from test_kas_job_wake_frames_between import _PROMPT, _START, SID, _cleared, _end, _read, _row, _see

from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.agent_sdk import held_job_notices as held
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.dashboard import background_tasks as dash_bt
from kiro_crew.dashboard import chat_handlers
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.dashboard.transcript_binding import bind_transcript
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.session import SessionManager

TEXT = "[JOB NOTIFICATION] ..."
KEY = "dashboard:chat-cov-1"


@pytest.fixture(autouse=True)
def _a_running_job():
    """KAS reports each job before any notice of it, so the session has a record."""
    bt.STORE.upsert(SID, bt.BACKEND_KAS, "j1", status=bt.STATUS_RUNNING)


def _job_ended() -> None:
    bt.STORE.upsert(SID, bt.BACKEND_KAS, "j1", status=bt.STATUS_COMPLETED)


# ── the record: from a job's end until someone reads it ──


@pytest.mark.parametrize(
    "frames",
    [
        pytest.param([_row()], id="before-its-turn-starts"),
        pytest.param([_row(), _START], id="once-its-turn-started"),
        pytest.param(
            [_PROMPT, _row(held=True), _end("cancelled"), _cleared("j1")], id="left-by-a-stop"
        ),
        pytest.param([_PROMPT, _row(held=True), _end(), _START], id="left-by-a-turn-that-ended"),
        pytest.param([_PROMPT, _row(held=True)], id="held-for-a-turn-its-engine-cut"),
    ],
)
def test_a_result_nobody_read_is_owed_once_its_session_ends(frames):
    _see(*frames)
    assert held.owe_unread(SID) is True
    assert held.owe_unread(SID) is False  # owed already: found once
    assert held.carry_owed(SID) == [TEXT]


def test_a_result_is_told_once_its_wake_is_read():
    _see(_row(), _row("j2"), _START)
    bt.STORE.take_wake(SID)
    assert held.owe_unread(SID) is False
    assert held.carry_owed(SID) == []


def test_a_wake_reads_a_result_that_was_owed_meanwhile():
    """The engine lives on: its wake comes although the session was taken for ended."""
    _see(_row(), _START)
    assert held.owe_unread(SID) is True
    bt.STORE.take_wake(SID)
    assert held.carry_owed(SID) == []


@pytest.mark.parametrize("told_by", ["a-prompt", "the-model"])
def test_a_result_told_another_way_is_not_owed(told_by):
    """A prompt's turn reads the history, and a job the model stopped starts no wake."""
    if told_by == "the-model":
        bt.STORE.upsert(SID, bt.BACKEND_KAS, "j1", status=bt.STATUS_RUNNING, stop_reason="model")
    _see(_row(), *([_PROMPT] if told_by == "a-prompt" else []))
    assert held.owe_unread(SID) is False


def test_the_chats_next_session_takes_over_what_was_unread_and_tells_it_first():
    hears = MagicMock()
    bt.STORE.bind(SID, KEY, hears)
    _see(_row(), _row("j2"), _START)
    held.note_held("sess-new", "n9", "<new>", failed=True)
    held.note_cleared("sess-new", ["n9"])
    bt.STORE.bind("sess-new", KEY, hears)
    assert held.carry_owed("sess-new") == [TEXT, TEXT, "<new>"]
    assert SID not in held._HELD


@pytest.mark.parametrize(
    ("key", "before", "after", "told"),
    [
        pytest.param(KEY, MagicMock(), MagicMock(), [TEXT], id="a-chat-goes-on"),
        pytest.param("cron:daily", None, None, [], id="a-scheduled-jobs-next-run"),
        pytest.param("cron:daily", MagicMock(), MagicMock(), [], id="its-tab-is-open"),
        pytest.param(KEY, None, MagicMock(), [], id="a-chat-opened-on-a-run"),
        pytest.param(KEY, MagicMock(), None, [], id="a-run-after-a-chat"),
    ],
)
def test_only_a_chat_that_goes_on_takes_the_results_over(key, before, after, told):
    """A scheduled job's runs share one key, and each tells its own results."""
    bt.STORE.bind(SID, key, before)
    _see(_row(), _START)
    bt.STORE.upsert("sess-new", bt.BACKEND_KAS, "j9", status=bt.STATUS_RUNNING)
    bt.STORE.bind("sess-new", key, after)
    assert held.carry_owed("sess-new") == told


def test_another_chats_session_takes_nothing_over():
    bt.STORE.bind(SID, KEY, MagicMock())
    _see(_row(), _START)
    bt.STORE.bind("sess-new", "dashboard:another", MagicMock())
    assert held.carry_owed("sess-new") == []


def test_past_the_limit_the_oldest_results_are_kept_and_the_rest_counted(monkeypatch, caplog):
    monkeypatch.setattr(held, "NOTICES_MAX", 2)
    held.note_wake(SID, "n1", "<1>", job_id="j1")
    held.note_wake(SID, "n2", "<2>", job_id="j2")
    held.note_held("sess-new", "n9", "<9>", failed=True)
    held.move(SID, "sess-new")
    assert held.carry_owed("sess-new") == ["<1>", "<2>"]
    assert held._DROPPED["notice"] == 1
    assert "one that lost its turn is not told" in caplog.text


def test_a_result_whose_text_no_longer_fits_is_not_told_as_an_empty_one(monkeypatch):
    monkeypatch.setattr(held, "TEXTS_MAX", 5)
    held.note_wake(SID, "n1", "<job>", job_id="j1")
    held.note_wake("sess-2", "n2", "<job>", job_id="j2")
    assert held.owe_unread(SID) is False
    assert held.owe_unread("sess-2") is True


# ── a conversation that is over leaves nothing to the next one on its key ──


def _next_on(key: str) -> list[str]:
    """What the first prompt of *key*'s next session tells."""
    bt.STORE.bind("sess-new", key, MagicMock())
    return held.carry_owed("sess-new")


@pytest.mark.parametrize(
    ("ends", "told"),
    [
        pytest.param(lambda s: s.destroy(KEY), [], id="deleted"),
        pytest.param(
            lambda s: s.destroy_if(KEY, s.session_generation(KEY), lambda: True),
            [],
            id="deleted-in-history",
        ),
        pytest.param(lambda s: s.discard_conversation(KEY, replay=False), [], id="started-afresh"),
        pytest.param(lambda s: s.discard_conversation(KEY), [TEXT, TEXT], id="its-context-is-full"),
        pytest.param(lambda s: s.remove(KEY), [TEXT, TEXT], id="closed"),
        pytest.param(lambda s: s.reset(KEY), [TEXT, TEXT], id="its-session-replaced"),
    ],
)
@pytest.mark.asyncio
async def test_the_way_a_session_ends_says_whether_its_results_are_told(cfg, ends, told):
    sessions = SessionManager(cfg, provider_factory=_mock_provider_factory())
    await sessions.get_or_create(KEY)
    sessions.release(KEY)
    bt.STORE.bind(SID, KEY, MagicMock())
    _see(_row())
    assert await ends(sessions) is not False
    _see(_row("j2"))  # its engine writes this one while it stops
    assert _next_on(KEY) == told
    await sessions.close_all()


@pytest.mark.parametrize(
    ("ends", "told"),
    [
        pytest.param(lambda s: s.destroy(KEY), [], id="deleted"),
        pytest.param(lambda s: s.discard_conversation(KEY, replay=False), [], id="started-afresh"),
        pytest.param(lambda s: s.reset(KEY), [SID], id="its-session-replaced"),
    ],
)
@pytest.mark.asyncio
async def test_a_session_closed_on_a_living_engine_is_told_of_only_when_its_chat_goes_on(
    cfg, ends, told
):
    """A conversation is marked over before its session closes."""
    make = _mock_provider_factory()

    def close() -> None:
        _see(_row("j2"))  # its engine writes this one while it closes the session
        bt.STORE.session_closed(SID)

    def factory(*args, **kwargs):
        provider = make(*args, **kwargs)
        provider.shutdown = AsyncMock(side_effect=close)
        return provider

    heard: list[str] = []
    bt.STORE.add_unread_listener(heard.append)
    sessions = SessionManager(cfg, provider_factory=factory)
    await sessions.get_or_create(KEY)
    sessions.release(KEY)
    bt.STORE.bind(SID, KEY, MagicMock())
    _see(_row())
    assert await ends(sessions) is not False
    assert heard == told
    await sessions.close_all()


def _ended(status: str = bt.STATUS_COMPLETED, **fields: str) -> None:
    bt.STORE.upsert(SID, bt.BACKEND_KAS, "j1", status=status, description='say "<hi>"', **fields)


@pytest.mark.parametrize(
    ("status", "by"),
    [
        pytest.param(bt.STATUS_COMPLETED, None, id="ended-by-itself"),
        pytest.param(bt.STATUS_FAILED, None, id="failed"),
        pytest.param(bt.STATUS_CANCELLED, bt.STOP_TIME_LIMIT, id="stopped-by-kiro-crew"),
    ],
)
def test_a_jobs_end_is_told_when_its_session_closes_before_its_notice_comes(status, by):
    """KAS reports the end, saves the notice and sends it: the close came in between."""
    heard: list[str] = []
    bt.STORE.add_unread_listener(heard.append)
    bt.STORE.bind(SID, KEY, MagicMock())
    if by is not None:
        bt.STORE.mark_crew_stop(SID, "j1", by, "too long")
    _ended(status)
    bt.STORE.session_closed(SID)
    bt.STORE.session_closed(SID)  # its engine exits too: told once
    assert heard == [SID]
    (text,) = _next_on(KEY)
    assert text.startswith("[JOB NOTIFICATION]") and "from Kiro Crew" in text
    assert f'jobId="j1" status="{status}" description="say &quot;&lt;hi&gt;&quot;"' in text


def test_a_jobs_end_is_told_when_the_next_session_comes_before_its_notice():
    bt.STORE.bind(SID, KEY, MagicMock())
    _ended()
    (text,) = _next_on(KEY)
    assert 'jobId="j1"' in text


def _its_notice_came() -> None:
    _ended()
    _see(_row(), _START)
    bt.STORE.take_wake(SID)


def _it_ended_long_ago() -> None:
    _ended()
    job = bt.STORE.get(SID, "j1")
    assert job is not None and job.untold_since
    job.untold_since -= bt.WAKE_GRACE_SECS


@pytest.mark.parametrize(
    "before",
    [
        pytest.param(_its_notice_came, id="its-notice-came"),
        pytest.param(_it_ended_long_ago, id="no-notice-is-to-come"),
        pytest.param(lambda: _ended(stop_reason="model"), id="the-model-stopped-it"),
        pytest.param(
            lambda: _ended(bt.STATUS_CANCELLED, stop_reason="user"), id="a-person-stopped-it"
        ),
        pytest.param(
            lambda: bt.STORE.upsert(SID, bt.BACKEND_KAS, "j0", status=bt.STATUS_COMPLETED),
            id="it-ended-before-this-session",
        ),
        pytest.param(lambda: None, id="it-still-runs"),
    ],
)
def test_no_other_job_is_told_of_when_its_session_closes(before):
    heard: list[str] = []
    bt.STORE.add_unread_listener(heard.append)
    bt.STORE.bind(SID, KEY, MagicMock())
    before()
    bt.STORE.session_closed(SID)
    assert heard == []
    assert _next_on(KEY) == []


def test_a_listener_that_fails_stops_neither_the_close_nor_the_next_listener(caplog):
    heard: list[str] = []
    bt.STORE.add_unread_listener(MagicMock(side_effect=RuntimeError("broken")))
    bt.STORE.add_unread_listener(heard.append)
    bt.STORE.bind(SID, KEY, MagicMock())
    _see(_row())
    bt.STORE.session_closed(SID)
    assert heard == [SID]
    assert "unread listener failed" in caplog.text


def test_only_the_sessions_of_a_conversation_that_is_over_are_over():
    bt.STORE.bind(SID, KEY, MagicMock())
    bt.STORE.bind("sess-2", "dashboard:another", MagicMock())
    bt.STORE.conversation_over(KEY)
    assert bt.STORE.is_over(SID)
    assert not bt.STORE.is_over("sess-2")
    assert not bt.STORE.is_over("")  # a turn that got no session


_THREAD, _THREAD_TAB = "slack:1700000000.000100", "slack_1700000000.000100"


@pytest.mark.parametrize(
    ("row", "key", "tab"),
    [
        ("dashboard:mochi", "dashboard:mochi", "mochi"),
        ("dashboard:mochi", "dashboard:mochi", ""),
        ("dashboard_mochi", "dashboard:mochi", ""),
        (_THREAD, _THREAD, _THREAD_TAB),
        (_THREAD, _THREAD, ""),
        (_THREAD_TAB, _THREAD, ""),
        ("1700000000.000100", _THREAD, ""),  # a transcript under the thread's bare timestamp
    ],
)
@pytest.mark.asyncio
async def test_a_chat_deleted_in_history_leaves_its_key_no_result(row, key, tab):
    """Its tab is open, or was closed (``""``) and has no session to destroy."""
    bt.STORE.bind(SID, key, MagicMock())
    _see(_row())
    slot = _make_slot(tab)
    slot.linked_session_key = key if key == _THREAD else ""
    await _remove_slot_for_history_key(_make_state({tab: slot} if tab else {}), row)
    assert _next_on(key) == []


@pytest.mark.parametrize(
    ("row", "in_use"),
    [
        pytest.param("dashboard:another", set(), id="another-chat-is-deleted"),
        pytest.param(KEY, {KEY}, id="its-key-is-in-use-again"),
    ],
)
@pytest.mark.asyncio
async def test_a_deleted_row_takes_no_result_of_a_chat_that_goes_on(row, in_use):
    bt.STORE.bind(SID, KEY, MagicMock())
    _see(_row())
    state = _make_state({})
    state.sessions.session_keys.return_value = in_use
    await _remove_slot_for_history_key(state, row)
    assert _next_on(KEY) == [TEXT]


# ── a model pick ends no session that has a job's result to tell ──

_RUNNING, _DUE, _UNREAD = "the-job-runs", "its-wake-is-due", "its-wake-is-unread"
#: It ended long ago, in a turn that ended well without reading its notice.
_LEFT = "its-notice-was-left"


def _provider(holds: str) -> MagicMock:
    """The chat's idle live session, with what it *holds* of a job."""
    provider = MagicMock(spec=AcpProvider)
    provider.session_id = SID
    provider._client = SimpleNamespace(backend=bt.BACKEND_KAS)
    provider.capabilities = capabilities_for(bt.BACKEND_KAS)
    provider.client.set_model = AsyncMock()
    provider.accepts_effort_level.return_value = True
    provider.change_effort = AsyncMock(return_value=True)
    provider.has_active_turn.return_value = False
    provider.agent_turn_pending.return_value = holds == _UNREAD
    if holds != _RUNNING:
        _job_ended()
    if holds == _LEFT:
        _see(_PROMPT, _row(held=True), _end())
    if holds in (_UNREAD, _LEFT):
        bt.STORE._records[SID].ended_awaiting_wake = 0.0
    return provider


def _told(provider: MagicMock) -> None:
    """The job ended and its wake was read."""
    _job_ended()
    _see(_START, _read(), _end())
    bt.STORE._records[SID].ended_awaiting_wake = 0.0
    provider.agent_turn_pending.return_value = False


_HOLDS = pytest.mark.parametrize("holds", [_RUNNING, _DUE, _UNREAD, _LEFT])
_NO_TURN_RUNS = pytest.mark.parametrize("holds", [_RUNNING, _DUE, _LEFT])


async def _switch_every_chat(state: MagicMock, as_app: str = "", **body: object) -> dict:
    async with TestClient(TestServer(_make_app_as(state, as_app))) as client:
        reply = await client.post("/api/chat/slots/model", json={"model": _MODEL_B, **body})
        return await reply.json()


@_NO_TURN_RUNS
@pytest.mark.parametrize("skip_running", [True, False])
@pytest.mark.asyncio
async def test_the_switch_of_every_chats_model_moves_a_chat_with_a_job_in_place(
    holds, skip_running
):
    slot = _ChatSlot("test")
    slot.model = _MODEL_A
    provider = _provider(holds)
    state = _mock_state(slot, provider=provider)
    data = await _switch_every_chat(state, skip_running=skip_running, reasoning_effort="high")
    assert (data["switched"], data["skipped_running"]) == (["test"], [])
    assert data["effort_deferred"] == []
    provider.client.set_model.assert_awaited_once_with(_MODEL_B)
    provider.change_effort.assert_awaited_once_with("high")
    state.sessions.record_effort_override.assert_called_once_with("dashboard:test", "high")
    assert (slot.model, slot.reasoning_effort) == (_MODEL_B, "high")
    assert slot._deferred_model_switch_key == ""
    state.sessions.reset.assert_not_awaited()


@_NO_TURN_RUNS
@pytest.mark.asyncio
async def test_a_model_pick_moves_the_session_of_a_chat_with_a_job_in_place(holds):
    """A pick of ``session_set_model`` or of an app, at the chat's next turn."""
    slot = _ChatSlot("test")
    slot.model = _MODEL_B
    provider = _provider(holds)
    state = _mock_state(slot, provider=provider)
    sc.owe_model_switch(state, slot)
    assert await sc.apply_deferred_model_switch(state, slot) is False
    provider.client.set_model.assert_awaited_once_with(_MODEL_B)
    assert slot._deferred_model_switch_key == ""
    assert slot._pending_reset_history_key is None


@pytest.mark.parametrize("picked_for", ["every-chat", "this-chat"])
@pytest.mark.asyncio
async def test_a_pick_waits_while_the_engine_runs_the_jobs_turn(picked_for):
    """It runs on the old model, and its stats name that one only while the pick waits."""
    slot = _ChatSlot("test")
    slot.model = _MODEL_A
    provider = _provider(_UNREAD)
    state = _mock_state(slot, provider=provider)
    if picked_for == "every-chat":
        data = await _switch_every_chat(state, reasoning_effort="high")
        assert (data["switched"], data["effort_deferred"]) == (["test"], ["test"])
    else:
        slot.model = _MODEL_B
        sc.owe_model_switch(state, slot)
        assert await sc.apply_deferred_model_switch(state, slot) is False
    provider.client.set_model.assert_not_awaited()
    assert slot._deferred_model_switch_key == "dashboard:test"

    _told(provider)
    assert await sc.apply_deferred_model_switch(state, slot) is False
    provider.client.set_model.assert_awaited_once_with(_MODEL_B)
    assert slot._deferred_model_switch_key == ""
    assert slot._pending_reset_history_key is None


@pytest.mark.asyncio
async def test_a_level_picked_in_a_chat_on_the_inherited_model_does_not_wait():
    """Only a reset moves a chat to the model it inherits, so that half waits for the job."""
    slot = _ChatSlot("test")
    slot.reasoning_effort = "high"
    provider = _provider(_RUNNING)
    state = _mock_state(slot, provider=provider)
    sc.owe_model_switch(state, slot)
    assert await sc.apply_deferred_model_switch(state, slot) is False
    provider.change_effort.assert_awaited_once_with("high")
    assert slot._deferred_model_switch_key == "dashboard:test"
    assert slot._pending_reset_history_key is None

    _told(provider)
    assert await sc.apply_deferred_model_switch(state, slot) is True
    provider.change_effort.assert_awaited_once_with("high")
    provider.client.set_model.assert_not_awaited()
    assert slot._pending_reset_history_key == "dashboard:test"


@pytest.mark.asyncio
async def test_a_level_that_went_live_is_not_listed_as_deferred_while_the_model_waits():
    slot = _ChatSlot("test")
    slot.model = _MODEL_A
    provider = _provider(_RUNNING)

    async def _takes_it(level: str) -> bool:
        provider.reported_effort = level
        return True

    provider.change_effort.side_effect = _takes_it
    state = _mock_state(slot, provider=provider)
    data = await _switch_every_chat(state, model="", reasoning_effort="high")
    assert (data["switched"], data["effort_deferred"]) == (["test"], [])
    provider.change_effort.assert_awaited_once_with("high")
    assert (slot.model, slot._deferred_model_switch_key) == ("", "dashboard:test")


@_HOLDS
@pytest.mark.asyncio
async def test_a_pick_its_session_cannot_take_in_place_waits_for_the_result(holds):
    slot = _ChatSlot("test")
    slot.model = _MODEL_A
    provider = _provider(holds)
    provider.client.set_model.side_effect = RuntimeError("the engine refused it")
    state = _mock_state(slot, provider=provider)
    data = await _switch_every_chat(state, reasoning_effort="high")
    assert (data["switched"], data["effort_deferred"]) == (["test"], ["test"])
    assert slot._deferred_model_switch_key == "dashboard:test"
    assert slot._pending_reset_history_key is None

    _told(provider)
    assert await sc.apply_deferred_model_switch(state, slot) is True
    assert slot._deferred_model_switch_key == ""
    assert slot._pending_reset_history_key == "dashboard:test"
    state.sessions.reset.assert_not_awaited()


def test_a_pick_in_a_chat_with_no_job_starts_a_new_session():
    slot = _ChatSlot("test")
    provider = _provider(_RUNNING)
    _told(provider)
    sc.owe_model_switch(_mock_state(slot, provider=provider), slot)
    assert slot._deferred_model_switch_key == ""
    assert slot._pending_reset_history_key == "dashboard:test"


@pytest.mark.asyncio
async def test_the_switch_reads_the_job_again_in_the_resets_lock_hold():
    slot = _ChatSlot("test")
    slot.model = _MODEL_A
    provider = _provider(_UNREAD)
    provider.agent_turn_pending.return_value = False  # the job's wake comes later
    state = _mock_state(slot, provider=provider)

    async def _reset(_key, **kwargs):
        provider.agent_turn_pending.return_value = True
        return not kwargs["refuse_if"]()

    state.sessions.reset = AsyncMock(side_effect=_reset)
    data = await _switch_every_chat(state)
    assert (data["switched"], data["skipped_running"]) == (["test"], [])
    provider.client.set_model.assert_not_awaited()
    assert (slot.model, slot._deferred_model_switch_key) == (_MODEL_B, "dashboard:test")

    _told(provider)
    assert await sc.apply_deferred_model_switch(state, slot) is False
    provider.client.set_model.assert_awaited_once_with(_MODEL_B)
    assert slot._deferred_model_switch_key == ""
    assert slot._pending_reset_history_key is None
    state.sessions.reset.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_chat_bound_to_another_session_during_its_reset_is_skipped():
    slot = _ChatSlot("test")
    slot.model = _MODEL_A
    provider = _provider(_UNREAD)
    provider.agent_turn_pending.return_value = False  # the job's wake comes later
    state = _mock_state(slot, provider=provider)

    async def _reset(_key, **kwargs):
        provider.agent_turn_pending.return_value = True
        slot.linked_session_key = "slack:123.456"
        return not kwargs["refuse_if"]()

    state.sessions.reset = AsyncMock(side_effect=_reset)
    data = await _switch_every_chat(state)
    assert (data["switched"], data["skipped_running"]) == ([], ["test"])
    assert (slot.model, slot._deferred_model_switch_key) == (_MODEL_A, "")


# The switch of every chat commits the pick of a chat with a job, goes on to the other
# chats, and lands that pick last. So its chat can be another one by then.


def _another_chat_resets(state: MagicMock, live: dict[str, MagicMock], meanwhile) -> _ChatSlot:
    """A second chat, with no job. Its session is reset, and *meanwhile* runs in that reset."""
    other = state._slots["other"] = _ChatSlot("other")
    other.model = _MODEL_A
    state.sessions.get_provider = MagicMock(side_effect=live.get)

    async def _reset(_key, **_kwargs):
        meanwhile()
        return True

    state.sessions.reset = AsyncMock(side_effect=_reset)
    return other


@pytest.mark.asyncio
async def test_a_pick_does_not_reach_the_chat_that_took_a_closed_ones_name(monkeypatch):
    closed, newcomer = _ChatSlot("test"), _ChatSlot("test")
    closed.model = newcomer.model = _MODEL_A
    theirs = _provider(_RUNNING)
    live = {"dashboard:test": _provider(_RUNNING)}
    state = _mock_state(closed)

    def _taken() -> None:
        state._slots["test"] = newcomer
        live["dashboard:test"] = theirs

    _another_chat_resets(state, live, _taken)
    log = MagicMock()
    monkeypatch.setattr(chat_handlers, "sel", lambda: log)
    data = await _switch_every_chat(state, reasoning_effort="high")
    assert (data["switched"], data["skipped_running"]) == (["other"], ["test"])
    assert data["effort_deferred"] == []
    theirs.client.set_model.assert_not_awaited()
    theirs.change_effort.assert_not_awaited()
    assert (newcomer.model, newcomer._pending_reset_history_key) == (_MODEL_A, None)
    assert state.sessions.release.call_count == state.sessions.try_acquire.await_count == 1
    outcomes = [call.kwargs["outcome"] for call in log.log_api_access.call_args_list]
    assert outcomes == ["denied"]


@pytest.mark.parametrize(
    ("bound_to", "switched", "skipped"),
    [
        pytest.param("", ["other", "test"], [], id="its-own"),
        pytest.param("slack:123.456", ["other"], ["test"], id="a-channels"),
    ],
)
@pytest.mark.asyncio
async def test_an_apps_pick_lands_only_while_its_chats_session_is_its_own(
    bound_to, switched, skipped
):
    slot = _ChatSlot("test")
    slot.model = _MODEL_A
    own, theirs = _provider(_RUNNING), _provider(_RUNNING)
    state = _mock_state(slot)
    other = _another_chat_resets(
        state,
        {"dashboard:test": own, "slack:123.456": theirs},
        lambda: setattr(slot, "linked_session_key", bound_to),
    )
    slot._app = other._app = "demo-app"
    data = await _switch_every_chat(state, as_app="demo-app", reasoning_effort="high")
    assert (data["switched"], data["skipped_running"]) == (switched, skipped)
    assert own.client.set_model.await_count == switched.count("test")
    theirs.client.set_model.assert_not_awaited()
    theirs.change_effort.assert_not_awaited()
    assert slot._pending_reset_history_key is None
    # A refused pick is taken back: no later turn of the chat lands it on that session.
    landed = "test" in switched
    picked = (_MODEL_B, "high", 1) if landed else (_MODEL_A, "", 0)
    assert (slot.model, slot.reasoning_effort, slot._model_pick_gen) == picked
    recorded = [call.args for call in state.sessions.record_effort_override.call_args_list]
    assert recorded == ([("dashboard:test", "high")] if landed else [])
    assert slot._deferred_model_switch_key == ""


@pytest.mark.parametrize("later", ["another-model", _MODEL_B], ids=["another", "the-same"])
@pytest.mark.asyncio
async def test_a_later_pick_stands_when_an_apps_pick_is_taken_back(later):
    slot = _ChatSlot("test")
    slot.model = _MODEL_A
    state = _mock_state(slot)

    def _bound_and_picked() -> None:
        slot.linked_session_key = "slack:123.456"
        if slot.model != later:  # a pick of the model a chat has only counts
            slot.model = later
        slot._model_pick_gen += 1

    live = {"dashboard:test": _provider(_RUNNING), "slack:123.456": _provider(_RUNNING)}
    other = _another_chat_resets(state, live, _bound_and_picked)
    slot._app = other._app = "demo-app"
    data = await _switch_every_chat(state, as_app="demo-app")
    assert data["skipped_running"] == ["test"]
    assert slot.model == later


@pytest.mark.asyncio
async def test_taking_an_apps_pick_back_leaves_the_tab_its_chat_joined_alone():
    """The chat shares that tab's model then, and both can have counted as many picks."""
    slot, tab = _ChatSlot("test"), _ChatSlot("channel")
    slot.model = _MODEL_A
    tab.model, tab.linked_session_key = "the-channels-model", "slack:123.456"
    tab._model_pick_gen = slot._model_pick_gen + 1
    state = _mock_state(slot)
    state._slots["channel"] = tab

    def _joined() -> None:
        slot.linked_session_key = tab.linked_session_key
        bind_transcript(state, slot)

    live = {"dashboard:test": _provider(_RUNNING), "slack:123.456": _provider(_RUNNING)}
    other = _another_chat_resets(state, live, _joined)
    slot._app = other._app = "demo-app"
    data = await _switch_every_chat(state, as_app="demo-app")
    assert data["skipped_running"] == ["test"]
    assert slot._binding is tab._binding
    assert (tab.model, tab._model_pick_gen) == ("the-channels-model", 1)


@pytest.mark.asyncio
async def test_a_chat_that_takes_the_session_key_after_the_answer_is_not_touched():
    """The switch asks before it changes the session, and again before it arms the reset."""
    slot = _ChatSlot("test")
    slot.model = _MODEL_B
    asked, theirs = _provider(_RUNNING), _provider(_RUNNING)
    asked.client.set_model.side_effect = RuntimeError("the engine refused it")
    state = _mock_state(slot, provider=asked)
    sc.owe_model_switch(state, slot)
    _told(asked)

    def _allowed() -> bool:
        before = state.sessions.get_provider.return_value
        state.sessions.get_provider.return_value = theirs
        return before is asked

    assert await sc.apply_deferred_model_switch(state, slot, allowed=_allowed) is False
    asked.client.set_model.assert_awaited_once_with(_MODEL_B)
    theirs.client.set_model.assert_not_awaited()
    assert slot._pending_reset_history_key is None
    assert slot._deferred_model_switch_key == "dashboard:test"


def test_another_harness_s_shell_keeps_no_session():
    """It can run for ever, so a change that waited for it would never come."""
    provider = _provider(_RUNNING)
    _told(provider)
    bt.STORE.upsert(SID, bt.BACKEND_CLAUDE, "b1", status=bt.STATUS_LAUNCHED)
    assert dash_bt.jobs_keep_session(provider) is False
    provider.agent_turn_pending.return_value = True
    assert dash_bt.jobs_keep_session(provider) is True


def test_a_chat_with_no_session_keeps_none():
    assert dash_bt.jobs_keep_session(None) is False
