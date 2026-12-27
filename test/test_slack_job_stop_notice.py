"""A stop Kiro Crew makes of a job in a native Slack thread is told in the thread."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, cast

import pytest

from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.dashboard import background_tasks as dash_bt
from kiro_crew.slack import handler, wake_turns


class _Slack:
    def __init__(self) -> None:
        self.posts: list[tuple[str, str, Any]] = []

    async def post_message(self, channel: str, text: str, thread_ts: Any = None) -> None:
        self.posts.append((channel, text, thread_ts))


def _watch(slack: _Slack, key: str) -> None:
    wake_turns._WATCHED[key] = cast(Any, SimpleNamespace(slack=slack, channel="C1", reply_ts="1.5"))


async def _not_held(_channel: str) -> bool:
    return False


@pytest.mark.asyncio
async def test_the_notice_is_posted_to_the_watched_thread(monkeypatch):
    slack = _Slack()
    _watch(slack, "slack:1.5")
    monkeypatch.setattr(handler, "get_dashboard_state", lambda: None)
    monkeypatch.setattr(wake_turns, "_hold_now", _not_held)
    assert await wake_turns.post_thread_notice("slack:1.5", "Stopped at 2 hours.") is True
    assert slack.posts == [("C1", "Stopped at 2 hours.", "1.5")]


@pytest.mark.asyncio
async def test_a_held_channel_gets_no_notice(monkeypatch):
    slack = _Slack()
    _watch(slack, "slack:1.5")
    monkeypatch.setattr(handler, "get_dashboard_state", lambda: None)

    async def _held(_channel: str) -> bool:
        return True

    monkeypatch.setattr(wake_turns, "_hold_now", _held)
    assert await wake_turns.post_thread_notice("slack:1.5", "Stopped at 2 hours.") is False
    assert slack.posts == []


@pytest.mark.asyncio
async def test_an_unwatched_thread_gets_nothing():
    assert await wake_turns.post_thread_notice("slack:never-watched", "x") is False


@pytest.mark.asyncio
async def test_no_slack_connection_posts_nothing(monkeypatch):
    slack = _Slack()
    _watch(slack, "slack:2.5")
    from kiro_crew.dashboard import slack_reconnect_wait

    async def _settled(_state: Any) -> None:
        return None

    monkeypatch.setattr(slack_reconnect_wait, "wait_for_slack_reconnect", _settled)
    monkeypatch.setattr(handler, "get_dashboard_state", lambda: SimpleNamespace(slack_client=None))
    assert await wake_turns.post_thread_notice("slack:2.5", "x") is False
    assert slack.posts == []


# ── the time limit through the real ``crew_stop``, for a native thread (no chat slot) ──

_SID = "sid-thread"
_KEY = "slack:9.5"
_JOB = "job-1"
#: A GitHub-token-shaped value, not a real credential (built in two parts so no
#: secret scanner reads the source as one).
_SECRET = "ghp_" + "Zq8LmN3xR7tV2wK9pB4cH6jD1fS5gY0aE8uI"


class _ThreadProvider:
    """A native thread's KAS session: answers ``_kiro/job/cancel`` or refuses it."""

    def __init__(self, *, refuse: bool = False) -> None:
        self.refuse = refuse
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def kas_job_call(self, method: str, params: dict[str, Any], _timeout: float) -> Any:
        self.calls.append((method, params))
        if self.refuse:
            raise bt.JobCallError("The engine refused it.")
        return {"confirmed": True}


def _thread_state(monkeypatch: pytest.MonkeyPatch, provider: _ThreadProvider, slack: _Slack):
    """A gateway with no chat slot for *provider*'s session, as ``wake_turns.watch`` leaves it."""
    monkeypatch.setitem(
        wake_turns._WATCHED, _KEY, SimpleNamespace(slack=slack, channel="C9", reply_ts="9.5")
    )
    monkeypatch.setattr(handler, "get_dashboard_state", lambda: None)
    monkeypatch.setattr(wake_turns, "_hold_now", _not_held)
    monkeypatch.setattr(
        bt,
        "provider_session",
        lambda p: (_SID, bt.BACKEND_KAS) if p is provider else ("", ""),
    )
    bt.STORE.bind(_SID, _KEY, wake_turns._ignore)
    bt.STORE.upsert(_SID, bt.BACKEND_KAS, _JOB, status=bt.STATUS_RUNNING, description="npm run dev")
    sessions = SimpleNamespace(get_provider=lambda key: provider if key == _KEY else None)
    return SimpleNamespace(
        _slots={}, sessions=sessions, _background_tasks=set(), broadcast_ws=lambda *_a: None
    )


def _job() -> bt.BackgroundTask:
    task = bt.STORE.get(_SID, _JOB)
    assert task is not None
    return task


async def _settle(state: Any) -> None:
    while pending := [t for t in state._background_tasks if not t.done()]:
        await asyncio.gather(*pending)


@pytest.mark.asyncio
async def test_a_native_threads_job_is_stopped_at_its_time_limit_and_the_thread_told(monkeypatch):
    provider, slack = _ThreadProvider(), _Slack()
    state = _thread_state(monkeypatch, provider, slack)
    late = _job().started_awake + bt.MAX_JOB_RUN_SECS
    assert dash_bt._time_limit_stop(state, late) == 1
    await _settle(state)
    assert provider.calls == [(bt.METHOD_JOB_CANCEL, {"jobId": _JOB})]
    assert _job().stop_reason == bt.STOP_TIME_LIMIT
    [(channel, text, thread_ts)] = slack.posts
    assert (channel, thread_ts) == ("C9", "9.5")
    assert '"npm run dev"' in text and "at most 2 hours" in text


@pytest.mark.asyncio
async def test_a_native_threads_failed_stop_is_told_in_the_thread(monkeypatch):
    provider, slack = _ThreadProvider(refuse=True), _Slack()
    state = _thread_state(monkeypatch, provider, slack)
    late = _job().started_awake + bt.MAX_JOB_RUN_SECS
    assert dash_bt._time_limit_stop(state, late) == 1
    await _settle(state)
    assert len(provider.calls) == 1
    assert _job().stop_reason is None
    texts = [text for _c, text, _t in slack.posts]
    assert len(texts) == 2 and "could not stop" in texts[1] and '"npm run dev"' in texts[1]


@pytest.mark.asyncio
async def test_a_replaced_threads_session_is_not_asked_to_stop_the_old_job(monkeypatch):
    provider, slack = _ThreadProvider(), _Slack()
    state = _thread_state(monkeypatch, provider, slack)
    # The thread's key now holds a provider whose ACP session is another one.
    monkeypatch.setattr(bt, "provider_session", lambda _p: ("sid-next", bt.BACKEND_KAS))
    late = _job().started_awake + bt.MAX_JOB_RUN_SECS
    assert dash_bt._time_limit_stop(state, late) == 0
    await _settle(state)
    assert provider.calls == [] and slack.posts == []


@pytest.mark.asyncio
async def test_the_job_description_is_redacted_before_it_reaches_the_thread(monkeypatch):
    provider, slack = _ThreadProvider(), _Slack()
    state = _thread_state(monkeypatch, provider, slack)
    task = _job()
    # The record's text as the agent wrote it, whatever intake already did to it.
    task.description = f"GITHUB_TOKEN={_SECRET} ./deploy.sh <!channel>"
    late = task.started_awake + bt.MAX_JOB_RUN_SECS
    assert dash_bt._time_limit_stop(state, late) == 1
    await _settle(state)
    [(_channel, text, _ts)] = slack.posts
    assert _SECRET not in text and "GITHUB_TOKEN=[REDACTED" in text
    assert "<!channel>" not in text and "./deploy.sh" in text
