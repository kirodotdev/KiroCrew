"""The 2-hour run-time limit of KAS background jobs (``dashboard.background_job_limits``)
and Crew's own job stop in a native Slack thread (``dashboard.background_thread_stop``).

One timer serves every job. These tests drive the callback the limit handed to
``call_later`` and a clock that moves only when they move it.
"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from typing import Any, Callable

import pytest

from kiro_crew.agent_sdk import background_settle as settle
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.dashboard import background_job_limits as limits
from kiro_crew.dashboard import background_tasks as dash_bt
from kiro_crew.dashboard import background_thread_stop, chat_compaction_notice
from kiro_crew.slack import wake_turns
from kiro_crew.testing.synthetic_credentials import github_classic

HOUR = 3600
THREAD_KEY = "slack:1795569220.916459"


class _Handle:
    def __init__(self, due: float, callback: Callable[[], None]) -> None:
        self.due, self.callback, self.cancelled = due, callback, False

    def cancel(self) -> None:
        self.cancelled = True


class _Timers:
    """The loop's ``call_later`` on the test's clock."""

    def __init__(self, clock: Any) -> None:
        self.clock = clock
        self.handles: list[_Handle] = []

    def call_later(self, secs: float, callback: Callable[[], None]) -> _Handle:
        self.handles.append(_Handle(self.clock.monotonic() + secs, callback))
        return self.handles[-1]

    def live(self) -> list[_Handle]:
        return [h for h in self.handles if not h.cancelled]

    def wait(self) -> float:
        """Seconds until the one live timer fires."""
        [handle] = self.live()
        return handle.due - self.clock.monotonic()

    def fire(self) -> None:
        """Move the clock to the one live timer and run it."""
        [handle] = self.live()
        self.clock.advance(handle.due - self.clock.monotonic())
        self.handles.remove(handle)
        handle.callback()


class _Awake:
    """``bt.awake_now`` on the test's clock: the loop's clock less the host's sleeps."""

    def __init__(self, clock: Any) -> None:
        self.clock, self.slept = clock, 0.0

    def now(self) -> float:
        return self.clock.monotonic() - self.slept

    def sleep(self, secs: float) -> None:
        """The host sleeps *secs*: the loop's clock counts it, as on Windows."""
        self.clock.advance(secs)
        self.slept += secs


@pytest.fixture
def awake(monkeypatch, manual_clock):
    made = _Awake(manual_clock)
    monkeypatch.setattr(bt, "awake_now", made.now)
    return made


@pytest.fixture
def timers(monkeypatch, manual_clock, awake):
    made = _Timers(manual_clock)
    monkeypatch.setattr(limits, "asyncio", SimpleNamespace(get_running_loop=lambda: made))
    monkeypatch.setattr(dash_bt, "_timed_grant_active", lambda: False)
    return made


class _State:
    def __init__(self, slots: tuple[str, ...] = ()) -> None:
        self._slots = {k: SimpleNamespace(key=k, linked_session_key="") for k in slots}
        self._background_tasks: set = set()
        self.providers: dict[str, Any] = {}
        self.sessions = SimpleNamespace(get_provider=self.providers.get)


async def _drain(state: _State) -> None:
    # Only unfinished tasks: a finished one leaves the set in a later loop step, and
    # gathering it alone does not wait for that step.
    while pending := [t for t in state._background_tasks if not t.done()]:
        await asyncio.wait_for(asyncio.gather(*pending), 30)


@pytest.fixture
def stops(monkeypatch):
    """Every Crew stop asked for, as ``(job, reason)``, each one accepted and marked."""
    asked: list[tuple[str, str]] = []

    def crew_stop(_state, sid, task, reason, notice) -> bool:
        asked.append((task.id, reason))
        bt.STORE.mark_crew_stop(sid, task.id, reason, notice)
        return True

    monkeypatch.setattr(dash_bt, "crew_stop", crew_stop)
    return asked


@pytest.fixture
def limit(timers):
    made = limits.RunTimeLimit(_State())
    bt.STORE.add_global_listener(dash_bt._on_any_change(_State(), made))
    return made


def _start(job: str, clock: Any, *, sid: str = "sid-1", backend: str = bt.BACKEND_KAS) -> None:
    bt.STORE.upsert(sid, backend, job, status=bt.STATUS_RUNNING, description=f"run {job}")
    bt.STORE.get(sid, job).started_awake = bt.awake_now()


def _end(job: str, *, sid: str = "sid-1") -> None:
    bt.STORE.upsert(sid, bt.BACKEND_KAS, job, status=bt.STATUS_COMPLETED)


# ── when a job is stopped ──


def test_a_job_is_stopped_at_two_hours_and_not_before(limit, timers, stops, manual_clock, caplog):
    assert limits.MAX_RUN_SECS == 2 * HOUR
    _start("j", manual_clock)
    assert timers.wait() == 2 * HOUR
    manual_clock.advance(2 * HOUR - 1)
    limit.check()  # one second early
    assert stops == [] and timers.wait() == 1
    with caplog.at_level(logging.INFO, logger=limits.logger.name):
        timers.fire()
    assert stops == [("j", bt.STOP_TIME_LIMIT)]
    assert "time_limit" in caplog.text and "7200 s" in caplog.text
    task = bt.STORE.get("sid-1", "j")
    assert task.stop_reason == "time_limit"
    assert '"run j"' in task.notice and "2 hours" in task.notice
    # Asked once: nothing is due any more, so no timer is left.
    assert timers.live() == []


def test_a_host_sleep_does_not_use_up_a_jobs_two_hours(limit, timers, stops, manual_clock, awake):
    """The timer fires early after a sleep the loop's clock counted: it is set again."""
    _start("j", manual_clock)
    manual_clock.advance(HOUR)
    awake.sleep(3 * HOUR)
    [handle] = timers.live()
    assert handle.due <= manual_clock.monotonic()  # due on the loop's clock
    timers.handles.remove(handle)
    handle.callback()
    assert stops == [] and timers.wait() == HOUR  # an hour of its 2 is left
    timers.fire()
    assert stops == [("j", bt.STOP_TIME_LIMIT)]


def test_a_timer_that_fires_late_stops_what_is_due_by_then(limit, timers, stops, manual_clock):
    _start("first", manual_clock)
    manual_clock.advance(HOUR)
    _start("second", manual_clock, sid="sid-2")
    manual_clock.advance(HOUR + 10 * 60)  # the loop ran late: the first is 10 min over
    [handle] = timers.live()
    timers.handles.remove(handle)
    handle.callback()
    assert stops == [("first", bt.STOP_TIME_LIMIT)] and timers.wait() == 50 * 60
    timers.fire()
    assert stops == [("first", bt.STOP_TIME_LIMIT), ("second", bt.STOP_TIME_LIMIT)]


def test_one_timer_serves_every_job(limit, timers, stops, manual_clock):
    _start("first", manual_clock)
    manual_clock.advance(600)
    _start("short", manual_clock, sid="sid-2")
    manual_clock.advance(600)
    _start("last", manual_clock, sid="sid-3")
    assert len(timers.handles) == 1
    _end("short", sid="sid-2")
    assert len(timers.handles) == 1  # an end does not touch the timer
    timers.fire()
    assert [job for job, _ in stops] == ["first"] and timers.wait() == 1200
    timers.fire()
    assert [job for job, _ in stops] == ["first", "last"] and timers.live() == []


def test_the_number_of_running_jobs_is_not_limited(limit, timers, stops, manual_clock):
    for n in range(60):
        _start(f"j{n}", manual_clock, sid=f"sid-{n % 3}")
    assert stops == [] and len(timers.handles) == 1
    assert sum(len(bt.STORE.running(f"sid-{n}")) for n in range(3)) == 60


def test_claude_tasks_have_no_run_time_limit(limit, timers, stops, manual_clock):
    _start("shell", manual_clock, backend=bt.BACKEND_CLAUDE)
    assert timers.handles == []
    manual_clock.advance(3 * HOUR)
    limit.check()
    assert stops == [] and timers.live() == []


# ── a stop that does not happen ──


def test_a_failed_time_stop_is_asked_once_and_told(timers, manual_clock, monkeypatch):
    state = _State(("chat-1",))
    dash_bt._registry(state)["slot_by_sid"]["sid-1"] = "chat-1"
    rows: list[str] = []
    asked: list[str] = []
    monkeypatch.setattr(
        dash_bt, "_notice", lambda _s, key, text, _meta=None: rows.append(f"{key}: {text}")
    )
    monkeypatch.setattr(dash_bt, "_provider_for", lambda _s, _sid: object())

    async def refused(_provider: Any, job: str) -> Any:
        asked.append(job)
        raise bt.JobCallError("The engine refused it.")

    monkeypatch.setattr(dash_bt, "cancel_job", refused)
    limit = limits.RunTimeLimit(state)
    _start("j", manual_clock)
    limit.arm()

    async def scenario() -> None:
        timers.fire()
        await _drain(state)

    asyncio.run(scenario())
    assert asked == ["j"] and len(rows) == 2
    assert rows[0].startswith("chat-1: ") and "2 hours" in rows[0]
    assert "could not stop" in rows[1]
    assert bt.STORE.get("sid-1", "j").stop_reason is None  # it runs on
    limit.check()
    assert asked == ["j"] and timers.live() == []


def test_a_failed_memory_stop_does_not_exempt_a_job_from_the_time_limit(
    limit, timers, stops, manual_clock
):
    _start("j", manual_clock)
    bt.STORE.mark_crew_stop("sid-1", "j", bt.STOP_MEMORY_WATCHDOG, "to free memory")
    bt.STORE.clear_crew_stop("sid-1", "j")
    assert bt.STORE.get("sid-1", "j").stop_failed is True
    timers.fire()
    assert stops == [("j", bt.STOP_TIME_LIMIT)]


def test_a_stop_that_rolls_back_at_the_deadline_leaves_a_timer(limit, timers, stops, manual_clock):
    _start("j", manual_clock)
    bt.STORE.mark_crew_stop("sid-1", "j", bt.STOP_MEMORY_WATCHDOG, "to free memory")
    timers.fire()
    assert stops == [] and timers.wait() == limits.RETRY_SECS
    bt.STORE.clear_crew_stop("sid-1", "j")
    timers.fire()
    assert stops == [("j", bt.STOP_TIME_LIMIT)]


def test_a_due_job_with_no_provider_is_retried_each_minute(
    limit, timers, manual_clock, monkeypatch
):
    asked: list[str] = []
    here = [False]

    def crew_stop(_s, sid, task, reason, notice) -> bool:
        asked.append(task.id)
        if here[0]:
            bt.STORE.mark_crew_stop(sid, task.id, reason, notice)
        return here[0]

    monkeypatch.setattr(dash_bt, "crew_stop", crew_stop)
    _start("j", manual_clock)
    timers.fire()
    assert asked == ["j"] and timers.wait() == limits.RETRY_SECS
    timers.fire()
    assert asked == ["j", "j"] and timers.wait() == limits.RETRY_SECS
    here[0] = True
    timers.fire()
    assert asked == ["j", "j", "j"] and timers.live() == []


def test_a_job_the_macos_swap_watch_holds_is_asked_again_once_it_lets_go(
    limit, timers, manual_clock, monkeypatch
):
    asked: list[str] = []
    held = [True]

    def crew_stop(_s, sid, task, reason, notice) -> bool:
        asked.append(task.id)
        if not held[0]:
            bt.STORE.mark_crew_stop(sid, task.id, reason, notice)
        return True  # a held job's stop is the watch's: crew_stop records nothing

    monkeypatch.setattr(dash_bt, "crew_stop", crew_stop)
    _start("j", manual_clock)
    timers.fire()
    assert asked == ["j"] and timers.wait() == limits.RETRY_SECS
    held[0] = False  # the watch's kill failed and gave the job back
    timers.fire()
    assert asked == ["j", "j"] and timers.live() == []


def test_a_stop_that_raises_keeps_the_other_deadlines(limit, timers, manual_clock, monkeypatch):
    asked: list[str] = []

    def crew_stop(_state, sid, task, reason, notice) -> bool:
        if task.id == "bad":
            raise RuntimeError("no answer")
        asked.append(task.id)
        bt.STORE.mark_crew_stop(sid, task.id, reason, notice)
        return True

    monkeypatch.setattr(dash_bt, "crew_stop", crew_stop)
    _start("bad", manual_clock)
    _start("good", manual_clock, sid="sid-2")
    manual_clock.advance(30)
    _start("later", manual_clock, sid="sid-3")
    timers.fire()
    assert asked == ["good"] and timers.wait() == 30
    timers.fire()
    assert asked == ["good", "later"] and timers.wait() == limits.RETRY_SECS


# ── install, and a run's own jobs ──


def test_install_arms_for_running_jobs_and_uninstall_cancels(timers, stops, manual_clock):
    state = _State()
    dash_bt.install(state)
    _start("j", manual_clock)
    [first] = timers.live()
    manual_clock.advance(HOUR)
    dash_bt.install(state)  # the job was seen by the install this one replaces
    assert first.cancelled and timers.wait() == HOUR
    [second] = timers.live()
    dash_bt.uninstall()
    assert second.cancelled and timers.live() == [] and stops == []


def test_a_run_reads_the_wake_after_a_time_stop(timers, manual_clock, monkeypatch):
    """A ``spawn_run`` with no deadline: its job stops at the limit, the reason stays over
    the run's own later stop, and the end is still a turn the run waits for."""
    key, sid, provider = "subagent:abc", "sid-run", object()
    cancels: list[str] = []

    async def job_call(_provider, _method, params, _timeout):
        cancels.append(params["jobId"])
        return {"results": [{"jobId": params["jobId"], "wasRunning": True, "confirmed": True}]}

    monkeypatch.setattr(bt, "provider_jobs_on", lambda p: p is provider)
    monkeypatch.setattr(
        bt, "provider_session", lambda p: (sid, bt.BACKEND_KAS) if p is provider else ("", "")
    )
    monkeypatch.setattr(bt, "provider_job_call", job_call)
    state = _State()
    limit = limits.RunTimeLimit(state)

    async def scenario() -> None:
        settle.track(key, provider)
        _start("server", manual_clock, sid=sid)
        limit.arm()
        timers.fire()
        await _drain(state)
        await settle.stop_running(provider, "Stopped at the run's deadline.")
        assert bt.STORE.get(sid, "server").stop_reason == bt.STOP_TIME_LIMIT
        bt.STORE.upsert(
            sid, bt.BACKEND_KAS, "server", status=bt.STATUS_CANCELLED, stop_reason="user"
        )
        assert bt.STORE.get(sid, "server").stop_reason == bt.STOP_TIME_LIMIT
        assert settle._unread_end(key, sid) is True

    settle.admit(key)
    try:
        asyncio.run(scenario())
    finally:
        settle.release(key)
    assert cancels == ["server", "server"]


# ── a native Slack thread ──


@pytest.fixture
def thread(monkeypatch):
    """A native Slack thread whose KAS session *sid-t* runs one job, and what it is sent."""
    provider = SimpleNamespace(sid="sid-t")
    cancels: list[str] = []
    posts: list[tuple[str, str, str | None]] = []

    async def job_call(_provider, _method, params, _timeout):
        cancels.append(params["jobId"])
        raise bt.JobCallError("The engine refused it.")

    async def post_message(channel: str, text: str, thread_ts: str | None = None) -> str:
        posts.append((channel, text, thread_ts))
        return "ts"

    monkeypatch.setattr(
        bt, "provider_session", lambda p: (getattr(p, "sid", ""), bt.BACKEND_KAS if p else "")
    )
    monkeypatch.setattr(bt, "provider_job_call", job_call)
    monkeypatch.setattr(
        chat_compaction_notice, "vet_and_audit", lambda *_a, **_k: SimpleNamespace(permitted=True)
    )
    state = _State()
    state.providers[THREAD_KEY] = provider
    state.sessions.get_slack_link = lambda _key: ("1795569220.916459", "C1")
    state.sessions.is_slack_paused = lambda _key: False
    state.slack_client = SimpleNamespace(post_message=post_message)
    held: list[str] = []

    async def hold_now(channel: str) -> bool:
        return channel in held

    monkeypatch.setattr(wake_turns, "hold_now", hold_now)
    # What ``slack.wake_turns.watch`` binds for a native thread.
    bt.STORE.bind("sid-t", THREAD_KEY, wake_turns._ignore)
    return SimpleNamespace(state=state, provider=provider, cancels=cancels, posts=posts, held=held)


def _stop_at_the_limit(thread: Any, timers: Any, clock: Any, description: str) -> None:
    limit = limits.RunTimeLimit(thread.state)
    _start("j", clock, sid="sid-t")
    bt.STORE.get("sid-t", "j").description = description
    limit.arm()

    async def scenario() -> None:
        timers.fire()
        await _drain(thread.state)

    asyncio.run(scenario())


def test_a_native_slack_thread_job_is_stopped_and_told_in_the_thread(thread, timers, manual_clock):
    _stop_at_the_limit(thread, timers, manual_clock, "npm test <!channel>")
    assert thread.cancels == ["j"]
    [stopping, failed] = thread.posts
    assert stopping[0] == "C1" and stopping[2] == "1795569220.916459"
    assert "2 hours" in stopping[1] and "could not stop" in failed[1]
    # The job's description is the agent's text: a mention in it notifies nobody.
    for _channel, text, _ts in thread.posts:
        assert "npm test &lt;" in text and "<" not in text


def test_a_credential_split_by_emphasis_is_not_posted(thread, timers, manual_clock):
    """Slack renders ``ghp_**rest**`` as an intact key, in both notices."""
    token = github_classic()
    _stop_at_the_limit(thread, timers, manual_clock, f"x {token[:4]}**{token[4:]}**")
    assert len(thread.posts) == 2
    assert all(token[4:] not in text for _channel, text, _ts in thread.posts)


def test_a_credential_the_platform_policy_knows_is_not_posted(thread, timers, manual_clock):
    from test_slack_thread_jobs import POLICY_TOKEN, install_policy_redactor

    install_policy_redactor()
    _stop_at_the_limit(thread, timers, manual_clock, f"x {POLICY_TOKEN}")
    assert len(thread.posts) == 2
    assert all(POLICY_TOKEN not in text for _channel, text, _ts in thread.posts)


def test_a_disconnected_thread_is_not_told(thread, timers, manual_clock):
    thread.state.sessions.is_slack_paused = lambda key: key == THREAD_KEY
    _stop_at_the_limit(thread, timers, manual_clock, "npm run dev")
    assert thread.cancels == ["j"] and thread.posts == []


def test_a_thread_whose_channel_holds_a_wake_reply_is_not_told(thread, timers, manual_clock):
    """Review mode, off or a channel policy refusal: the job's text is not posted there."""
    thread.held.append("C1")
    _stop_at_the_limit(thread, timers, manual_clock, "npm run dev")
    assert thread.cancels == ["j"] and thread.posts == []


def test_a_thread_disconnected_during_a_slack_reconnect_is_not_told(thread, timers, manual_clock):
    """The checks read the thread as the post goes out, after the reconnect wait."""
    client, thread.state.slack_client = thread.state.slack_client, None

    async def reconnect() -> None:
        thread.state.sessions.is_slack_paused = lambda key: key == THREAD_KEY
        thread.state.slack_client = client

    thread.state.slack_reconnect_wait = reconnect
    _stop_at_the_limit(thread, timers, manual_clock, "npm run dev")
    assert thread.cancels == ["j"] and thread.posts == []


@pytest.mark.parametrize("change", ["disconnect", "hold"])
def test_a_thread_changed_during_the_egress_check_is_not_told(
    thread, timers, manual_clock, monkeypatch, change
):
    """The checks are the last step before the post, after the egress check."""

    def egress_permitted(*_args: Any) -> bool:
        if change == "disconnect":
            thread.state.sessions.is_slack_paused = lambda key: key == THREAD_KEY
        else:
            thread.held.append("C1")
        return True

    monkeypatch.setattr(chat_compaction_notice, "_channel_egress_permitted", egress_permitted)
    _stop_at_the_limit(thread, timers, manual_clock, "npm run dev")
    assert thread.cancels == ["j"] and thread.posts == []


def test_a_failed_stop_is_the_threads_last_word(thread, timers, manual_clock, monkeypatch):
    """KAS refuses while the first notice is still on its way to Slack."""
    told: list[str] = []
    limit = limits.RunTimeLimit(thread.state)
    _start("j", manual_clock, sid="sid-t")
    limit.arm()

    async def scenario() -> None:
        delivered, refused = asyncio.Event(), asyncio.Event()
        clear = bt.STORE.clear_crew_stop

        async def post_notice(_state: Any, _key: str, text: str) -> None:
            if "could not stop" not in text:
                await delivered.wait()
            told.append(text)

        def cleared(sid: str, job: str) -> None:
            clear(sid, job)
            refused.set()

        monkeypatch.setattr(background_thread_stop, "post_notice", post_notice)
        monkeypatch.setattr(bt.STORE, "clear_crew_stop", cleared)
        timers.fire()
        await asyncio.wait_for(refused.wait(), 30)
        for _ in range(5):  # loop steps a notice that does not wait would post in
            await asyncio.sleep(0)
        assert told == []
        delivered.set()
        await _drain(thread.state)

    asyncio.run(scenario())
    [stopping, failed] = told
    assert "2 hours" in stopping and "could not stop" in failed


def test_a_replaced_sessions_provider_is_not_asked(thread, timers, manual_clock):
    limit = limits.RunTimeLimit(thread.state)
    _start("j", manual_clock, sid="sid-t")
    thread.provider.sid = "sid-new"
    limit.arm()
    timers.fire()
    assert thread.cancels == [] and thread.posts == []
    assert bt.STORE.get("sid-t", "j").stop_reason is None
    assert timers.wait() == limits.RETRY_SECS
