"""Who hears that Kiro Crew stopped a background job (``dashboard.background_stop_notices``)."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from typing import Any, Callable

import pytest

from kiro_crew.acp import kas_background_jobs as jobs
from kiro_crew.agent_sdk import background_settle as settle
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.agent_sdk import held_job_notices
from kiro_crew.dashboard import background_job_limits as limits
from kiro_crew.dashboard import background_stop_notices as stop_notices
from kiro_crew.dashboard import background_tasks as dash_bt
from kiro_crew.dashboard import interrupted_job_turns

SID = "sid-1"
JOB = "job-1"
#: The kind ``isAlwaysVisible`` in ``website/src/pages/chat/TurnBlock.tsx`` never folds.
STOP_KIND = "background_job_stop"
CANCELLED = {"results": [{"jobId": JOB, "wasRunning": True, "confirmed": True}]}


class _Provider:
    """A KAS session that answers each job call with ``answers[method]``, in order seen."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.answers: dict[str, Any] = {
            bt.METHOD_STEER: {"queued": True},
            bt.METHOD_JOB_CANCEL: CANCELLED,
        }

    async def kas_job_call(self, method: str, params: dict, _timeout: float) -> Any:
        self.calls.append((method, params))
        answer = self.answers[method]
        if isinstance(answer, BaseException):
            raise answer
        if callable(answer):
            return await answer()
        return answer

    def notes(self) -> list[str]:
        return [p["message"] for m, p in self.calls if m == bt.METHOD_STEER]


class _State:
    """Open tabs, sub-agent runs, and the rows and channel posts a stop writes."""

    def __init__(self, provider: Any, tabs: tuple[str, ...] = ()) -> None:
        self._slots = {
            k: SimpleNamespace(key=k, agent="kirocrew", linked_session_key="") for k in tabs
        }
        self._background_tasks: set = set()
        self.subagents = SimpleNamespace(all_agents=[])
        self.paused: set[str] = set()  # the Slack threads the dashboard disconnected
        self.sessions = SimpleNamespace(
            get_provider=lambda _key: provider, is_slack_paused=self.paused.__contains__
        )
        self.rows: list[tuple[str, str, dict]] = []
        self.posts: list[tuple[str, str]] = []

    def get_slot(self, key: str) -> Any:
        return self._slots.get(key)

    def broadcast_ws(self, *_a: Any) -> None:
        pass


def _stop_place(state: _State, session_id: str) -> tuple[str, str]:
    from kiro_crew.dashboard.background_stop_notices import stop_place

    return stop_place(state, session_id)


def _bind(key: str) -> None:
    """Name *key* as the session a job of :data:`SID` belongs to."""
    bt.STORE.upsert(SID, bt.BACKEND_KAS, JOB, status=bt.STATUS_RUNNING)
    bt.STORE.bind(SID, key, None)
    assert bt.STORE.session_key_of(SID) == key


def _run(
    run_id: str, parent: str, root: str = "", conversation: str = "", done: bool = False
) -> Any:
    return SimpleNamespace(
        id=run_id,
        done=done,
        parent_session_key=parent,
        root_session_key=root,
        conversation_key=conversation,
    )


@pytest.fixture
def provider(monkeypatch) -> _Provider:
    made = _Provider()
    monkeypatch.setattr(
        bt, "provider_session", lambda p: (SID, bt.BACKEND_KAS) if p is made else ("", "")
    )
    monkeypatch.setattr(bt, "provider_jobs_on", lambda p: p is made)
    return made


@pytest.fixture
def make_state(monkeypatch, provider) -> Callable[..., _State]:
    def make(*tabs: str) -> _State:
        state = _State(provider, tabs)
        monkeypatch.setattr(
            "kiro_crew.dashboard.state.append_and_surface",
            lambda _s, slot, _role, text, *_a, meta=None, **_k: state.rows.append(
                (slot.key, text, meta)
            ),
        )

        async def deliver(_state: Any, key: str, text: str, **_k: Any) -> None:
            state.posts.append((key, text))

        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_compaction_notice.deliver_channel_text", deliver
        )
        return state

    return make


def _stop(state: _State, reason: str = bt.STOP_MEMORY_WATCHDOG, text: str = "⚠ Stopped.") -> None:
    bt.STORE.upsert(
        SID, bt.BACKEND_KAS, JOB, status=bt.STATUS_RUNNING, description="nightly export"
    )

    async def scenario() -> None:
        assert dash_bt.crew_stop(state, SID, bt.STORE.get(SID, JOB), reason, text) is True
        while pending := [t for t in state._background_tasks if not t.done()]:
            await asyncio.wait_for(asyncio.gather(*pending), 30)

    asyncio.run(scenario())


@pytest.fixture
def run_of():
    """Admit a run on *key* whose session is :data:`SID`; released at the end."""
    held: list[str] = []

    def admit(key: str, provider: Any) -> None:
        settle.admit(key)
        held.append(key)
        assert settle.track(key, provider) is True

    yield admit
    bt.STORE.forget(SID)  # so a run's end has no running job to stop
    for key in held:
        settle.release(key)


# ── the person ──


def test_a_sub_agents_stop_is_told_in_its_parents_chat(make_state, provider, run_of):
    state = make_state("chat-1")
    state.subagents.all_agents = [_run("r1", "dashboard:chat-1")]
    run_of("subagent:r1", provider)
    _stop(state)
    [(slot, text, meta)] = state.rows
    assert (slot, text) == ("chat-1", "⚠ Stopped.")
    assert meta["kind"] == STOP_KIND
    assert state.posts == []


def test_a_nested_sub_agents_stop_is_told_in_the_chat_the_tree_started_from(make_state):
    state = make_state("chat-1")
    state.subagents.all_agents = [
        _run("r1", "dashboard:chat-1"),
        _run("r2", "subagent:r1", root="dashboard:chat-1"),
        _run("r3", "dashboard:chat-1", conversation="subagent:gone"),  # a follow-up
    ]
    for key in ("subagent:r1", "subagent:r2", "subagent:gone"):
        _bind(key)
        assert _stop_place(state, SID) == ("chat-1", "")


def test_a_run_another_chat_continued_is_told_in_that_chat(make_state):
    """The continuation runs on the first run's session, whose own chat is not told."""
    state = make_state("chat-1", "chat-2")
    first = _run("r1", "dashboard:chat-1", done=True)
    second = _run("r2", "dashboard:chat-2", conversation="subagent:r1")
    state.subagents.all_agents = [first, second]
    _bind("subagent:r1")
    assert _stop_place(state, SID) == ("chat-2", "")
    second.done = True  # ended as its job was stopped: still the last to run it
    assert _stop_place(state, SID) == ("chat-2", "")


def test_a_disconnected_slack_thread_is_told_in_its_open_tab(make_state, monkeypatch):
    key = "slack:1795569220.916459"
    state = make_state("chat-1")
    monkeypatch.setattr(
        "kiro_crew.dashboard.memory_guard_events.notice_tab", lambda s, _key: s.get_slot("chat-1")
    )
    state.subagents.all_agents = [_run("r1", key)]
    _bind("subagent:r1")
    assert _stop_place(state, SID) == ("", key)
    state.paused.add(key)
    assert _stop_place(state, SID) == ("chat-1", "")
    state._slots.clear()
    assert _stop_place(state, SID) == ("", "")  # nobody reads it: the stop is logged


THREAD = "slack:1700000000.000100"


@pytest.mark.parametrize("tab", [False, True], ids=["no-tab", "linked-tab"])
@pytest.mark.parametrize("ends", ["engine", "gateway"])
@pytest.mark.asyncio
async def test_a_slack_thread_is_told_that_its_jobs_were_lost(make_state, monkeypatch, ends, tab):
    monkeypatch.setattr(dash_bt, "save_interrupted", lambda _snapshot=None: None)
    state = make_state("chat-1")
    state._shutdown_is_restart = False
    _bind(THREAD)
    if tab:
        dash_bt._registry(state)["slot_by_sid"][SID] = "chat-1"
    if ends == "engine":
        monkeypatch.setattr(bt, "runtime_tag", lambda _runtime: "engine-1")
        monkeypatch.setattr(
            bt.STORE, "runtime_exited", lambda _tag, _why: {SID: bt.STORE.running(SID)}
        )
        dash_bt._on_runtime_death(state)(object(), SimpleNamespace(expected=True))
    else:
        await interrupted_job_turns.record_stop(state, restart=True)
    await asyncio.gather(*asyncio.all_tasks() - {asyncio.current_task()})
    assert [key for key, _text in state.posts] == [THREAD]
    text = state.posts[0][1]
    assert "Run again any of the 1 background job(s)" in text
    assert [row[0] for row in state.rows] == (["chat-1"] if tab else [])


@pytest.mark.asyncio
async def test_a_thread_whose_jobs_all_ended_or_that_is_disconnected_is_told_nothing(make_state):
    state = make_state()
    _bind(THREAD)
    state.paused.add(THREAD)
    dash_bt.gateway_stopping(state)
    state.paused.clear()
    dash_bt.gateway_stopping(state)  # nothing runs now
    await stop_notices.threads_told(state, 5.0)
    assert state.posts == []


@pytest.mark.parametrize("watched", [False, True], ids=["bound-in-slack-only", "watched-tab"])
@pytest.mark.asyncio
async def test_a_disconnected_threads_open_tab_is_told_once(make_state, monkeypatch, watched):
    state = make_state("chat-1")
    monkeypatch.setattr(
        "kiro_crew.dashboard.memory_guard_events.notice_tab", lambda s, _key: s.get_slot("chat-1")
    )
    _bind(THREAD)
    state.paused.add(THREAD)
    if watched:
        dash_bt._registry(state)["slot_by_sid"][SID] = "chat-1"
    dash_bt.gateway_stopping(state)
    await stop_notices.threads_told(state)
    assert [row[0] for row in state.rows] == ["chat-1"]
    assert state.posts == []


@pytest.mark.asyncio
async def test_a_slow_slack_never_delays_the_record_of_a_stop(make_state, monkeypatch):
    """The chats a stop cuts are recorded next: a held Slack post must not cost them."""
    monkeypatch.setattr(dash_bt, "save_interrupted", lambda _snapshot=None: None)
    state = make_state()
    state._shutdown_is_restart = False
    _bind(THREAD)
    sent = asyncio.Event()

    async def held(*_a: Any, **_k: Any) -> None:
        await sent.wait()

    monkeypatch.setattr("kiro_crew.dashboard.chat_compaction_notice.deliver_channel_text", held)
    waits: list[Any] = []
    real_wait = asyncio.wait

    async def wait(posts: Any, **kwargs: Any) -> Any:
        waits.append(posts)
        return await real_wait(posts, **kwargs)

    monkeypatch.setattr(stop_notices.asyncio, "wait", wait)
    await interrupted_job_turns.record_stop(state, restart=True)
    assert waits == [] and len(state._lost_job_posts) == 1
    sent.set()
    await stop_notices.threads_told(state)
    assert len(waits) == 1 and not state._lost_job_posts


@pytest.mark.asyncio
async def test_a_slow_slack_never_holds_a_stop_past_its_limit(make_state, monkeypatch, caplog):
    state = make_state()
    _bind(THREAD)
    sent = asyncio.Event()

    async def stuck(*_a: Any, **_k: Any) -> None:
        await sent.wait()

    monkeypatch.setattr("kiro_crew.dashboard.chat_compaction_notice.deliver_channel_text", stuck)
    dash_bt.gateway_stopping(state)
    with caplog.at_level(logging.WARNING):
        await stop_notices.threads_told(state, 0.01)
    assert "1 Slack thread(s) not told in time" in caplog.text
    sent.set()
    await stop_notices.threads_told(state, 5.0)


def test_a_reply_that_streams_keeps_its_text_whole_above_the_notice(make_state, provider):
    state = make_state("chat-1")
    dash_bt._registry(state)["slot_by_sid"][SID] = "chat-1"
    rows_at_cut: list[int] = []
    state.get_slot("chat-1")._notice_segment_cut = lambda: rows_at_cut.append(len(state.rows))
    _stop(state)
    assert rows_at_cut == [0] and len(state.rows) == 1


@pytest.mark.parametrize("parent", ["slack:1795569220.916459", "discord:123"])
def test_a_sub_agent_of_a_channel_chat_is_told_on_its_channel(
    make_state, provider, run_of, monkeypatch, parent
):
    async def not_held(_channel: str) -> bool:
        return False

    monkeypatch.setattr("kiro_crew.slack.wake_turns.hold_now", not_held)
    state = make_state()
    state.subagents.all_agents = [_run("r1", parent)]
    run_of("subagent:r1", provider)
    _stop(state)
    assert state.posts == [(parent, "⚠ Stopped.")] and state.rows == []


def test_a_stop_no_chat_can_hear_is_logged_and_still_asked(make_state, provider, run_of, caplog):
    state = make_state("chat-1")
    run_of("subagent:gone", provider)  # its record is gone, so its parent is not known
    with caplog.at_level(logging.WARNING, logger=dash_bt.logger.name):
        _stop(state)
    assert "no chat to tell" in caplog.text and "subagent:gone" in caplog.text
    assert state.rows == [] and state.posts == []
    assert [m for m, _p in provider.calls] == [bt.METHOD_STEER, bt.METHOD_JOB_CANCEL]


def test_a_lookup_that_fails_never_stops_the_stop(make_state, provider, run_of):
    state = make_state("chat-1")
    state.subagents = None
    run_of("subagent:r1", provider)
    _stop(state)
    assert provider.calls[-1] == (bt.METHOD_JOB_CANCEL, {"jobId": JOB})


# ── the model ──


@pytest.mark.parametrize(
    "reason, text, why",
    [
        (bt.STOP_MEMORY_WATCHDOG, "⚠ Host memory was critically low.", "memory was critically"),
        (bt.STOP_TRUST_EXPIRED, "⚠ The YOLO that approved it ended.", "YOLO"),
        (bt.STOP_TIME_LIMIT, limits._TIME_LIMIT_NOTICE, "2 hours"),
    ],
)
def test_the_model_is_told_who_stops_the_job_and_why_before_it_stops(
    make_state, provider, reason, text, why
):
    state = make_state("chat-1")
    dash_bt._registry(state)["slot_by_sid"][SID] = "chat-1"
    _stop(state, reason, text)
    assert [m for m, _p in provider.calls] == [bt.METHOD_STEER, bt.METHOD_JOB_CANCEL]
    params = provider.calls[0][1]
    # KAS queues a message with this marker without starting a turn, even while idle.
    assert params["message"].startswith("[notification/warning] ")
    assert params["messageId"].startswith(bt.NOTE_ID_PREFIX)
    assert why in params["message"]
    assert "No person asked for this stop" in params["message"]
    assert "name Kiro Crew" in params["message"] and "⚠" not in params["message"]
    assert JOB in params["message"]  # two jobs may have one description


def test_a_failed_stop_is_told_to_both(make_state, provider):
    provider.answers[bt.METHOD_JOB_CANCEL] = None
    state = make_state("chat-1")
    dash_bt._registry(state)["slot_by_sid"][SID] = "chat-1"
    _stop(state)
    assert [meta["kind"] for _s, _t, meta in state.rows] == [STOP_KIND] * 2
    assert "could not stop" in state.rows[1][1]
    assert "could not stop" in provider.notes()[1] and "still runs" in provider.notes()[1]


@pytest.mark.parametrize("answer", [RuntimeError("no such method"), None, {"queued": False}])
def test_a_note_the_engine_did_not_queue_leaves_the_stop_and_no_held_note(
    make_state, provider, answer, caplog
):
    provider.answers[bt.METHOD_STEER] = answer
    _stop(make_state("chat-1"))
    assert caplog.text.count("the model was not told") == 1
    assert [m for m, _p in provider.calls] == [bt.METHOD_STEER, bt.METHOD_JOB_CANCEL]
    assert not held_job_notices._HELD.get(SID)


def test_a_job_that_ended_while_the_engine_was_asked_is_not_said_to_run(make_state, provider):
    async def ends_unanswered() -> None:
        bt.STORE.upsert(SID, bt.BACKEND_KAS, JOB, status=bt.STATUS_CANCELLED)

    provider.answers[bt.METHOD_JOB_CANCEL] = ends_unanswered
    state = make_state("chat-1")
    dash_bt._registry(state)["slot_by_sid"][SID] = "chat-1"
    _stop(state)
    assert [text for _s, text, _m in state.rows] == ["⚠ Stopped."] and len(provider.notes()) == 1


def test_a_job_that_ended_while_its_thread_was_told_is_not_said_to_run(
    make_state, provider, monkeypatch
):
    posted: list[str] = []
    asked = asyncio.Event()

    async def post(_state: Any, _key: str, text: str) -> None:
        posted.append(text)
        await asyncio.wait_for(asked.wait(), 30)
        bt.STORE.upsert(SID, bt.BACKEND_KAS, JOB, status=bt.STATUS_CANCELLED)

    async def unanswered() -> None:
        asyncio.get_running_loop().call_soon(asked.set)

    notices = "kiro_crew.dashboard.background_stop_notices"
    monkeypatch.setattr(f"{notices}.stop_place", lambda *_a: ("", "slack:1.2"))
    monkeypatch.setattr(f"{notices}.post_to_channel", post)
    provider.answers[bt.METHOD_JOB_CANCEL] = unanswered
    _stop(make_state())
    assert posted == ["⚠ Stopped."] and len(provider.notes()) == 1


def test_a_note_that_cannot_be_sent_holds_the_stop_up_no_longer_than_its_limit(
    make_state, provider, monkeypatch
):
    async def never_sent() -> None:
        await asyncio.wait_for(asyncio.Event().wait(), 30)

    monkeypatch.setattr("kiro_crew.dashboard.background_stop_notices._NOTE_TIMEOUT_SECS", 0.01)
    provider.answers[bt.METHOD_STEER] = never_sent
    _stop(make_state("chat-1"))
    assert [m for m, _p in provider.calls] == [bt.METHOD_STEER, bt.METHOD_JOB_CANCEL]
    assert not held_job_notices._HELD.get(SID)


@pytest.fixture
def cut_turns(make_state, provider, monkeypatch):
    """A chat with room for one job turn an hour. ``run(...)`` runs its next one, which the
    limit cuts, to its end and its note; ``seen`` has the notes sent by each turn's end."""
    from kiro_crew.dashboard import chat_runner

    monkeypatch.setattr(dash_bt, "WAKE_CAP", 1)
    chat = SimpleNamespace(state=make_state("chat-1"), seen=[])
    slot = chat.state.get_slot("chat-1")
    assert dash_bt.wake_allowed(chat.state, slot.key) is True
    stopped: set[int] = set()
    ended: list[Any] = []
    monkeypatch.setattr(chat_runner, "_stop_pressed", lambda turn: id(turn) in stopped)

    async def run(*, stop: bool = False, ended_as: str = "cancelled") -> None:
        async def cut_turn() -> None:
            turn = SimpleNamespace(_kas_wake=False, _agent_cancel_owed=False, _stop_reason="")
            chat_runner._note_kas_wake(chat.state, slot, turn, provider)
            assert turn._agent_cancel_owed is True
            for _ in range(5):  # the turn goes on until its cancel lands
                await asyncio.sleep(0)
            turn._stop_reason = ended_as
            if stop:
                stopped.add(id(turn))
                ended.append(turn)  # kept, so no later turn takes its id
            chat.seen.append(len(provider.notes()))

        await asyncio.create_task(cut_turn())
        while pending := [t for t in chat.state._background_tasks if not t.done()]:
            await asyncio.wait_for(asyncio.gather(*pending), 30)

    chat.run = run
    return chat


@pytest.mark.asyncio
async def test_past_the_hourly_limit_the_model_is_told_once_a_pause_who_cut_its_turn(
    cut_turns, provider
):
    await cut_turns.run()
    await cut_turns.run()
    # The first cut turn is over before the note goes out: read in it, it starts one more.
    assert cut_turns.seen == [0, 1] and len(provider.notes()) == 1
    pauses = dash_bt._registry(cut_turns.state)["paused_until"]
    pauses["chat-1"] = (pauses["chat-1"][0] + 60, pauses["chat-1"][1])  # the next pause
    await cut_turns.run()
    assert len(provider.notes()) == 2
    [note] = set(provider.notes())
    assert note.startswith("[notification/warning] Kiro Crew stopped the turn")
    assert "No person interrupted that turn" in note and "still to do" in note
    # The person reads how long it lasts, never a raw UTC time.
    assert ["For the next 60 min" in text for _s, text, _m in cut_turns.state.rows] == [True]


@pytest.mark.parametrize(
    "own_end", [{"stop": True}, {"ended_as": "end_turn"}, {"ended_as": "error"}], ids=str
)
@pytest.mark.asyncio
async def test_a_turn_the_limit_did_not_cut_leaves_the_note_to_the_next(
    cut_turns, provider, own_end
):
    await cut_turns.run(**own_end)
    assert provider.notes() == []
    await cut_turns.run()
    assert len(provider.notes()) == 1


@pytest.mark.asyncio
async def test_a_paused_chats_next_session_and_a_note_not_queued_are_told_again(
    cut_turns, provider, monkeypatch
):
    provider.answers[bt.METHOD_STEER] = {"queued": False}
    await cut_turns.run()
    provider.answers[bt.METHOD_STEER] = {"queued": True}
    await cut_turns.run()
    await cut_turns.run()
    assert len(provider.notes()) == 2
    monkeypatch.setattr(bt, "provider_session", lambda _p: ("sid-2", bt.BACKEND_KAS))
    await cut_turns.run()  # a fresh conversation in the same chat
    assert len(provider.notes()) == 3


def test_the_minutes_a_notice_names_are_never_fewer_than_are_left(monkeypatch, manual_clock):
    from kiro_crew.dashboard import background_stop_notices as notices

    manual_clock.install(monkeypatch, notices)
    now = notices.time.monotonic()
    assert [notices.minutes_left(now + s) for s in (0, 1, 60, 119, 3600.000001)] == [1, 1, 1, 2, 60]


def test_a_note_ends_no_wait_for_a_job(make_state, provider):
    _stop(make_state("chat-1"))
    assert held_job_notices.take_for_wait(SID, "w1") is False  # the job still runs
    held_job_notices.note_held(SID, "end-1", "ended")
    assert held_job_notices.take_for_wait(SID, "w1") is True


def test_a_queued_note_is_held_until_a_turn_reads_it(make_state, provider):
    _stop(make_state("chat-1"))
    note_id = provider.calls[0][1]["messageId"]
    assert list(held_job_notices._HELD[SID]) == [note_id]
    held_job_notices.note_read(SID, note_id)
    assert not held_job_notices._HELD.get(SID)


# ── the frames the note makes ──


def _frame(kiro: dict[str, Any], update: str = "session_info_update") -> Any:
    return SimpleNamespace(
        id=None,
        method="session/update",
        params={
            "sessionId": SID,
            "update": {"sessionUpdate": update, "_meta": {"kiro": kiro}},
        },
    )


def _queued(note_id: str) -> Any:
    return _frame({"kind": "steering_queued", "messageId": note_id})


def _turn(kind: str, **kiro: Any) -> Any:
    return _frame({"kind": kind, **kiro})


def test_a_note_queued_after_a_jobs_notice_leaves_that_jobs_wake_next():
    """Two jobs end near each other: the second's stop note is queued between the first's
    notice and the turn that notice starts."""
    jobs.observe_frame(
        SID,
        _frame(
            {"notification": {"kind": "system-notification", "jobId": JOB}, "source": "steer"},
            "user_message_chunk",
        ),
    )
    jobs.observe_frame(SID, _queued(f"{bt.NOTE_ID_PREFIX}a1"))
    assert bt.STORE.note_wake_start(SID, object()) is True
    bt.STORE.take_wake(SID)
    assert bt.STORE.wake_task_id(SID) == JOB


@pytest.mark.parametrize("first_turn", [False, True])
@pytest.mark.parametrize("ours, wakes", [(True, True), (False, False)])
def test_a_note_the_running_turn_left_unread_wakes_the_chat(
    make_state, provider, ours, wakes, first_turn
):
    """KAS starts a turn for the note. A person's steer it leaves unread is no job's.

    A sub-agent's session has no record until its *first turn* starts a job."""
    if not first_turn:
        bt.STORE.upsert(SID, bt.BACKEND_KAS, JOB, status=bt.STATUS_RUNNING)
    jobs.observe_frame(SID, _turn("turn_start", turnStart=True, userMessageTag="prompt_1"))
    bt.STORE.upsert(SID, bt.BACKEND_KAS, JOB, status=bt.STATUS_RUNNING)
    _stop(make_state("chat-1"))
    note_id = provider.calls[0][1]["messageId"] if ours else "person-1"
    jobs.observe_frame(SID, _queued(note_id))
    jobs.observe_frame(SID, _turn("turn_end", stopReason="end_turn"))
    assert bt.STORE.note_wake_start(SID, object()) is wakes
    if wakes:
        # The job may still run (a stop that failed), so the turn names no job's end.
        bt.STORE.note_wake_reason(SID, bt.WAKE_REASON_REWAKE)
        bt.STORE.take_wake(SID)
        assert bt.STORE.wake_origin(SID) == {"reason": "check_in", "task_id": None}


def test_a_job_that_ended_names_the_turn_before_a_stop_note_does(make_state, provider):
    bt.STORE.upsert(SID, bt.BACKEND_KAS, JOB, status=bt.STATUS_RUNNING)
    jobs.observe_frame(SID, _turn("turn_start", turnStart=True, userMessageTag="prompt_1"))
    _stop(make_state("chat-1"))
    jobs.observe_frame(SID, _queued(provider.calls[0][1]["messageId"]))
    end = {"jobId": "job-2", "notifyId": "notify-job-job-2", "bufferOnly": True}
    jobs.observe_frame(SID, _frame({"notification": end}, "user_message_chunk"))
    jobs.observe_frame(SID, _turn("turn_end", stopReason="end_turn"))
    assert bt.STORE.note_wake_start(SID, object()) is True
    bt.STORE.take_wake(SID)
    assert bt.STORE.wake_task_id(SID) == "job-2"


def test_a_note_queued_while_the_chat_is_idle_is_no_wake(make_state, provider):
    """KAS starts no turn for it there, so the next one is another turn of KAS's."""
    bt.STORE.upsert(SID, bt.BACKEND_KAS, JOB, status=bt.STATUS_RUNNING)
    jobs.observe_frame(SID, _turn("turn_start", turnStart=True, userMessageTag="prompt_1"))
    jobs.observe_frame(SID, _turn("turn_end", stopReason="end_turn"))
    _stop(make_state("chat-1"))
    jobs.observe_frame(SID, _queued(provider.calls[0][1]["messageId"]))
    assert bt.STORE.note_wake_start(SID, object()) is False


@pytest.mark.asyncio
async def test_the_memory_guards_stop_note_is_the_chats_notice_and_who_stopped_it(provider):
    notice = (
        "Host memory was falling fast (~28.7 GB free, falling ~2.3 GB/s), so Crew stopped "
        "`cc1plus` (14.2 GB, 96 processes) that this chat started. The session keeps "
        "running. Retry with fewer parallel workers, or wait until memory frees."
    )
    await stop_notices.tell_model_guard_stop(provider, SID, notice)
    assert [m for m, _p in provider.calls] == [bt.METHOD_STEER]
    note = provider.notes()[0]
    # The notice, then the two fixed sentences: nothing the chat was not shown.
    assert note == (
        f"[notification/warning] {notice} No person asked for this stop: Kiro Crew's memory "
        'guard made it, even where an end notice gives `stopReason="user"`. Run it again '
        "only with fewer jobs at once."
    )
    assert provider.calls[0][1]["messageId"].startswith(bt.NOTE_ID_PREFIX)


# ── which rows the chat keeps on screen ──


def test_a_row_about_waking_is_no_stop_row(make_state):
    state = make_state("chat-1")
    dash_bt._notice(state, "chat-1", "Waking is paused.")
    assert state.rows[0][2]["kind"] == dash_bt.NOTICE_KIND != STOP_KIND
