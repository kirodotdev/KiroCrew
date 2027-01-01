"""A live backend that lost a session recovers on every turn surface, not only the dashboard.

The dashboard chat already recovers this way. The other surfaces that run a turn on a
mapped session each own one "replace the session and run it again" seam; the
lost-session answer (``acp_error_is_session_not_found``) is routed into it:

- Slack thread: the nested replay the compaction failure already uses.
- channel agent: ``_stream_task``'s verdict into ``_recover_busy_agent``.
- cron (single agent): the ACP-death reset-and-retry arm.
- cron (agent sequence): a one-shot re-run of the step.
- subagent completion injected into a parent: reset + re-claim once.
- subagent run: the one-shot respawn on a fresh task.

Each surface retries ONCE, then ends on a clear error. The fake ACP raises the
same ``AcpError`` the adapter sends.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from test_cron_acp_retry import gw_and_cb  # noqa: F401  (fixture)

from kiro_crew.acp.client import AcpError, AcpProcessDied
from kiro_crew.llm_helpers import (
    SESSION_NOT_FOUND_GIVE_UP_TEXT,
    SESSION_NOT_FOUND_NOT_REPLAYED_TEXT,
    SESSION_NOT_FOUND_RETRY_NOTICE,
)
from kiro_crew.providers.base import EVENT_TOOL_CALL, LLMEvent
from kiro_crew.slack import gateway as gw_mod
from kiro_crew.testing.wait import async_wait_until


def _lost() -> AcpError:
    return AcpError("Session not found: 3f2a-backend-sid")


def _credential_dead() -> AcpError:
    """The answer a stale-credential backend gives, raised through the real path.

    The process's cached AWS credentials fail to load, so only a fresh process helps.
    Built through ``_raise_acp_error``, the path ``AcpClient`` raises the real frame through.
    """
    from kiro_crew.acp.transport_errors import _raise_acp_error

    try:
        _raise_acp_error(
            {
                "code": -32603,
                "message": (
                    "Internal error: API Error: Could not load AWS credentials · "
                    "Could not load credentials from any providers. Check or "
                    "refresh your AWS credentials and try again."
                ),
                "data": {"errorKind": "cloud_credential_error"},
            }
        )
    except AcpError as exc:
        return exc
    raise AssertionError("_raise_acp_error did not raise")


def _raise(exc: Exception) -> None:
    raise exc


def _refused_sign_in() -> AcpError:
    """Kiro refused the prompt and Crew renewed the sign-in: one run on a fresh process."""
    from kiro_crew.credential_errors import KIRO_REFUSED_TEXT

    err = AcpError(KIRO_REFUSED_TEXT, transient=False)
    err.signed_in_refused = err.credential_reload = True
    return err


# ── Slack thread ────────────────────────────────────────────────────────────


class _ScriptedSlackProvider:
    """A Slack provider whose user turns play scripts; an exception item is raised."""

    def __init__(self, scripts: list[list[Any]]):
        from test_slack_handler import FakeProvider

        self._base = FakeProvider()
        self._scripts = scripts
        self.turns = 0

    def __getattr__(self, name: str) -> Any:
        return getattr(self._base, name)

    async def stream(self, message, timeout=120.0):
        if "hello" not in message or message.startswith("You are a session naming agent"):
            async for event in self._base.stream(message, timeout):
                yield event
            return
        script = self._scripts[min(self.turns, len(self._scripts) - 1)]
        self.turns += 1
        for item in script:
            if isinstance(item, BaseException):
                raise item
            yield item


def _answer() -> list[Any]:
    return [LLMEvent(kind="text_chunk", text="The answer is 42"), LLMEvent(kind="complete")]


@pytest.mark.asyncio
async def test_slack_lost_session_resets_and_replays_once():
    from test_slack_handler import FakeSessionManager, MockSlackClient, _visible_texts

    from kiro_crew.slack.handler import handle_message

    slack = MockSlackClient()
    provider = _ScriptedSlackProvider([[_lost()], _answer()])
    sessions = FakeSessionManager(provider)

    await handle_message(slack, sessions, "C1", "hello", "thread1", "msg1", "U1")

    assert provider.turns == 2
    assert "reset:thread1" in sessions.removed
    texts = _visible_texts(slack)
    assert any(SESSION_NOT_FOUND_RETRY_NOTICE in t for t in texts), texts
    assert any("The answer is 42" in t for t in texts), texts
    assert sessions.replay_gaps == [("open", "thread1"), ("close", "thread1")]


@pytest.mark.asyncio
async def test_slack_lost_session_ends_the_lost_attempt_before_its_reset():
    """The lost turn never landed, so its attempt ends before the reset and what
    it received inline is revoked before the replay runs."""
    from test_slack_handler import FakeSessionManager, MockSlackClient

    from kiro_crew.slack.handler import handle_message

    class _Settling(FakeSessionManager):
        def settle_turn(self, key):
            self.removed.append(f"settle:{key}")

    provider = _ScriptedSlackProvider([[_lost()], _answer()])
    sessions = _Settling(provider)

    await handle_message(MockSlackClient(), sessions, "C1", "hello", "thread1", "msg1", "U1")

    assert provider.turns == 2
    assert sessions.removed.count("settle:thread1") == 1
    assert sessions.removed.index("settle:thread1") < sessions.removed.index("reset:thread1")


@pytest.mark.asyncio
async def test_slack_second_loss_ends_on_a_clear_error():
    from test_slack_handler import FakeSessionManager, MockSlackClient, _visible_texts

    from kiro_crew.slack.handler import handle_message

    slack = MockSlackClient()
    provider = _ScriptedSlackProvider([[_lost()]])
    sessions = FakeSessionManager(provider)

    await handle_message(slack, sessions, "C1", "hello", "thread1", "msg1", "U1")

    assert provider.turns == 2, "one replay, never a loop"
    texts = _visible_texts(slack)
    assert any(SESSION_NOT_FOUND_GIVE_UP_TEXT in t for t in texts), texts
    assert sessions.replay_gaps[0] == ("open", "thread1")
    assert sessions.replay_gaps[-1] == ("close", "thread1"), "no gap left open"


@pytest.mark.asyncio
async def test_slack_lost_after_output_is_not_replayed():
    from test_slack_handler import FakeSessionManager, MockSlackClient

    from kiro_crew.slack.handler import handle_message

    slack = MockSlackClient()
    provider = _ScriptedSlackProvider([[LLMEvent(kind="text_chunk", text="half"), _lost()]])
    sessions = FakeSessionManager(provider)

    await handle_message(slack, sessions, "C1", "hello", "thread1", "msg1", "U1")

    assert provider.turns == 1
    assert "reset:thread1" in sessions.removed, "the lost binding is still dropped"


@pytest.mark.asyncio
async def test_slack_stale_credential_error_recycles_and_replays_once():
    """``cloud_credential_error`` rides the same replace-the-process seam.

    ``AcpError.credential_reload`` routes through ``acp_error_is_session_not_found``, so the
    binding drops once and the replay spawns a fresh process. A second failure gives up.
    """
    from test_slack_handler import FakeSessionManager, MockSlackClient, _visible_texts

    from kiro_crew.slack.handler import handle_message

    slack = MockSlackClient()
    provider = _ScriptedSlackProvider([[_credential_dead()], _answer()])
    sessions = FakeSessionManager(provider)

    await handle_message(slack, sessions, "C1", "hello", "thread1", "msg1", "U1")

    assert provider.turns == 2
    assert "reset:thread1" in sessions.removed, "the stuck process's binding is dropped"
    from kiro_crew.llm_helpers import CREDENTIAL_RELOAD_RETRY_NOTICE

    texts = _visible_texts(slack)
    assert any(CREDENTIAL_RELOAD_RETRY_NOTICE in t for t in texts), texts
    assert any("The answer is 42" in t for t in texts), texts
    assert sessions.replay_gaps == [("open", "thread1"), ("close", "thread1")]


@pytest.mark.asyncio
async def test_slack_stale_credential_error_second_failure_is_not_a_loop():
    """A fresh process that fails its own credential load ends the turn, and
    the give-up carries the provider's remedy (a new thread would fail alike)."""
    from test_slack_handler import FakeSessionManager, MockSlackClient, _visible_texts

    from kiro_crew.slack.handler import handle_message

    slack = MockSlackClient()
    provider = _ScriptedSlackProvider([[_credential_dead()]])
    sessions = FakeSessionManager(provider)

    await handle_message(slack, sessions, "C1", "hello", "thread1", "msg1", "U1")

    assert provider.turns == 2, "one replay, never a loop"
    texts = _visible_texts(slack)
    assert any("Check or refresh your AWS credentials" in t for t in texts), texts
    assert not any(SESSION_NOT_FOUND_GIVE_UP_TEXT in t for t in texts), texts


@pytest.mark.asyncio
async def test_slack_refused_sign_in_says_it_was_renewed_not_that_a_session_was_lost():
    from test_slack_handler import FakeSessionManager, MockSlackClient, _visible_texts

    from kiro_crew.llm_helpers import SIGN_IN_RENEWED_RETRY_NOTICE
    from kiro_crew.slack.handler import handle_message

    slack = MockSlackClient()
    provider = _ScriptedSlackProvider([[_refused_sign_in()], _answer()])
    sessions = FakeSessionManager(provider)

    await handle_message(slack, sessions, "C1", "hello", "thread1", "msg1", "U1")

    assert provider.turns == 2
    texts = _visible_texts(slack)
    assert any(SIGN_IN_RENEWED_RETRY_NOTICE in t for t in texts), texts
    assert not any(SESSION_NOT_FOUND_RETRY_NOTICE in t for t in texts), texts


# ── channel agent ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_channel_lost_session_is_replaced_and_replayed_once():
    from test_channel_prompt_busy import FakeSessions, _make_agent, _make_channel, _text_client

    from kiro_crew import channel as channel_mod

    agent = _make_agent()
    ch = _make_channel()
    seen: list[str] = []
    sessions = FakeSessions([_text_client("done", seen)])

    client = await channel_mod._recover_busy_agent(
        agent, ch, sessions, "please run", cause=channel_mod._STREAM_LOST
    )

    assert client is not None
    assert seen == ["please run"]
    assert [r[0] for r in sessions.resets] == [agent.session_key]
    posted = [c.args[1] for c in ch.post.await_args_list]
    assert SESSION_NOT_FOUND_RETRY_NOTICE in posted


@pytest.mark.asyncio
async def test_channel_stream_task_classifies_a_lost_session():
    from test_channel_prompt_busy import _make_agent, _make_channel, _raising_client

    from kiro_crew import channel as channel_mod

    verdict = await channel_mod._stream_task(
        _make_agent(), _make_channel(), _raising_client(_lost()), "hi"
    )
    assert verdict == channel_mod._STREAM_LOST


@pytest.mark.asyncio
async def test_channel_lost_after_a_tool_is_replaced_without_replay():
    from test_channel_prompt_busy import FakeSessions, _make_agent, _make_channel, _text_client

    from kiro_crew import channel as channel_mod

    agent = _make_agent()
    ch = _make_channel()
    client = SimpleNamespace()

    async def _stream(message):
        yield SimpleNamespace(kind=EVENT_TOOL_CALL, text="write_file")
        raise _lost()

    client.stream = _stream
    verdict = await channel_mod._stream_task(agent, ch, client, "hi")
    assert verdict == channel_mod._STREAM_LOST_AFTER_TOOL

    seen: list[str] = []
    sessions = FakeSessions([_text_client("never", seen)])
    replacement = await channel_mod._recover_busy_agent(agent, ch, sessions, "hi", cause=verdict)
    assert replacement is not None
    assert seen == [], "a turn that ran a tool is not re-sent"


@pytest.mark.asyncio
async def test_channel_second_loss_returns_none():
    from test_channel_prompt_busy import FakeSessions, _make_agent, _make_channel, _raising_client

    from kiro_crew import channel as channel_mod

    sessions = FakeSessions([_raising_client(_lost())])
    assert (
        await channel_mod._recover_busy_agent(
            _make_agent(), _make_channel(), sessions, "hi", cause=channel_mod._STREAM_LOST
        )
        is None
    )


@pytest.mark.asyncio
async def test_channel_broken_credential_helper_ends_on_the_providers_remedy():
    """A helper that is really broken fails the fresh process too: the channel
    recycles once, worded for credentials, then posts the provider's remedy."""
    from test_channel_prompt_busy import FakeSessions, _raising_client

    from kiro_crew import channel as channel_mod
    from kiro_crew.llm_helpers import CREDENTIAL_RELOAD_RETRY_NOTICE

    ch = channel_mod.Channel(id="c1", topic="review")
    agent = ch.add_agent(role="dev", agent_name="dev")
    assert agent is not None
    sessions = FakeSessions(
        [_raising_client(_credential_dead()), _raising_client(_credential_dead())]
    )

    task = asyncio.create_task(channel_mod.run_channel_agent(agent, ch, sessions))
    await ch.post("human", "start the review")
    await asyncio.wait_for(task, timeout=30)

    posted = [m.content for m in ch.messages if m.from_id == agent.id]
    assert agent.state == "failed"
    assert CREDENTIAL_RELOAD_RETRY_NOTICE in posted
    assert SESSION_NOT_FOUND_RETRY_NOTICE not in posted
    assert any("Check or refresh your AWS credentials" in p for p in posted)
    assert not any(SESSION_NOT_FOUND_GIVE_UP_TEXT in p for p in posted)


@pytest.mark.asyncio
async def test_channel_says_the_person_is_signed_in_when_the_retry_is_refused_too():
    from test_channel_prompt_busy import _make_agent, _make_channel, _raising_client

    from kiro_crew import channel as channel_mod
    from kiro_crew.credential_errors import KIRO_REFUSED_TEXT

    ch = _make_channel()
    final = _refused_sign_in()
    final.credential_reload = False
    await channel_mod._stream_task(_make_agent(), ch, _raising_client(final), "hi")
    assert [c.args[1] for c in ch.post.await_args_list] == [KIRO_REFUSED_TEXT]


# ── cron (single agent and sequence) ────────────────────────────────────────


def _job(**kw):
    from kiro_crew.cron import CronJob, CronSchedule

    return CronJob(
        id=kw.pop("id", "snf"),
        name="snf",
        message="msg",
        schedule=CronSchedule(kind="every", every_secs=60),
        **kw,
    )


def _run_cron(gw, get_cb, capture_cron, job, *, stream=None, resume=None):
    """Fire *job* once with either ``stream_and_collect`` or the cron resume seam faked."""
    target, fake = (
        ("kiro_crew.slack.gateway.stream_and_collect", stream)
        if stream is not None
        else ("kiro_crew.slack.gateway._cron_stream_with_posttoken_resume", resume)
    )

    async def go():
        await gw._init_cron()
        return await get_cb()(job)

    with (
        patch(target, side_effect=fake),
        patch(
            "kiro_crew.slack.gateway.CronService.create", new=AsyncMock(side_effect=capture_cron)
        ),
    ):
        return asyncio.run(go())


def test_cron_lost_session_resets_and_retries_once(gw_and_cb):  # noqa: F811
    gw, get_cb, capture_cron = gw_and_cb
    calls = 0

    async def stream(*_a, **_k):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise _lost()
        return "recovered"

    result = _run_cron(gw, get_cb, capture_cron, _job(), stream=stream)
    assert calls == 2
    assert result == "recovered"
    gw.sessions.reset.assert_awaited()


def test_cron_second_loss_fails_with_a_clear_error(gw_and_cb):  # noqa: F811
    gw, get_cb, capture_cron = gw_and_cb
    gw.dashboard_state = MagicMock()
    calls = 0

    async def stream(*_a, **_k):
        nonlocal calls
        calls += 1
        raise _lost()

    with pytest.raises(AcpError):
        _run_cron(gw, get_cb, capture_cron, _job(), stream=stream)
    assert calls == 2
    gw.dashboard_state.notify.assert_called_once()
    assert SESSION_NOT_FOUND_GIVE_UP_TEXT in str(gw.dashboard_state.notify.call_args)


def test_cron_sequence_step_reloads_once(gw_and_cb):  # noqa: F811
    gw, get_cb, capture_cron = gw_and_cb
    gw.cron_svc = None
    calls = 0

    async def resume(_c, _m, **_k):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise _lost()
        return f"ok{calls}", None

    _run_cron(gw, get_cb, capture_cron, _job(agent_sequence=["a", "b"], id="seq"), resume=resume)

    assert calls == 3, "step a twice (one reload), then step b"
    reset_keys = [c.args[0] for c in gw.sessions.reset.await_args_list]
    assert reset_keys.count("cron:seq:a") >= 2


def test_cron_sequence_step_second_loss_raises_clear_error(gw_and_cb):  # noqa: F811
    gw, get_cb, capture_cron = gw_and_cb
    gw.cron_svc = None
    calls = 0

    async def resume(_c, _m, **_k):
        nonlocal calls
        calls += 1
        raise _lost()

    with pytest.raises(AcpError, match=SESSION_NOT_FOUND_GIVE_UP_TEXT):
        _run_cron(
            gw, get_cb, capture_cron, _job(agent_sequence=["a", "b"], id="seq2"), resume=resume
        )
    assert calls == 2


def _process_exited(words: str = "ACP process exited (code=1)") -> AcpError:
    """The transport's exit error, with a stderr tail only when *words* carries one.

    The default words have none, as a run outside persistent memory sees it.
    """
    return AcpError(words)


# What asks for a sequence step's re-run on a fresh runtime. A step whose re-run cannot
# start says so ahead of that error, which may quote a lost session for a process death.
_RE_RUN_CAUSES = pytest.mark.parametrize(
    "cause",
    [
        _lost,
        _process_exited,
        lambda: _process_exited("ACP process exited (code=1) \u2014 Error: Session not found: s-1"),
    ],
    ids=["a lost session", "a process death", "a process death whose stderr names a lost session"],
)


def _assert_given_up_on(gw: Any, caught: pytest.ExceptionInfo[AcpError], cause: AcpError) -> None:
    """The step's error and its alert both name *cause*, behind the one in-use sentence."""
    error = f"{gw_mod._CRON_STEP_SESSION_IN_USE_TEXT} {cause}"
    assert str(caught.value) == error
    alerts = [c.args[2] for c in gw.dashboard_state.notify.call_args_list if c.args[0] == "cron"]
    assert alerts == [f"Error: Job failed:\nAcpError: {error}"]


@_RE_RUN_CAUSES
def test_cron_sequence_step_defers_reset_when_subagents_pending(gw_and_cb, cause):  # noqa: F811
    """A step that needs a re-run while a sibling completion is still injecting must
    not reset the session out from under it, nor re-run the step; it defers the
    reset to ``_subagent_done`` and says so ahead of the error that asked for the
    re-run."""
    gw, get_cb, capture_cron = gw_and_cb
    gw.cron_svc = None
    gw.dashboard_state = MagicMock()
    # A sibling step's subagent completion is mid-injection into this key.
    gw._cron_injecting = {"cron:seqdef:a": 1}
    calls = 0

    async def resume(_c, _m, **_k):
        nonlocal calls
        calls += 1
        raise cause()

    with pytest.raises(AcpError) as caught:
        _run_cron(
            gw, get_cb, capture_cron, _job(agent_sequence=["a", "b"], id="seqdef"), resume=resume
        )
    _assert_given_up_on(gw, caught, cause())
    # One attempt only: the step is not re-run while a completion is injecting.
    assert calls == 1
    # The retry path's unconditional reset was skipped; _subagent_done owns it.
    reset_keys = [c.args[0] for c in gw.sessions.reset.await_args_list]
    assert reset_keys.count("cron:seqdef:a") == 0


@_RE_RUN_CAUSES
def test_cron_sequence_step_loss_does_not_reset_a_key_another_turn_holds(
    gw_and_cb, cause  # noqa: F811
):
    """A step that needs a re-run while another turn holds its key (it took the key
    after the release; the job's dashboard tab shares it) leaves that turn running:
    neither reset tears it down, and the step is given up, saying so ahead of the
    error that asked for the re-run, rather than re-run on the stale binding."""
    gw, get_cb, capture_cron = gw_and_cb
    gw.cron_svc = None
    gw.dashboard_state = MagicMock()
    held = {"cron:seqbusy:a"}

    async def reset(key, *, skip_if_busy=False, skip_if_injecting=False):
        return not (skip_if_busy and key in held)

    gw.sessions.reset = AsyncMock(side_effect=reset)
    gw.sessions.is_busy = MagicMock(side_effect=lambda key: key in held)
    calls = 0

    async def resume(_c, _m, **_k):
        nonlocal calls
        calls += 1
        raise cause()

    with pytest.raises(AcpError) as caught:
        _run_cron(
            gw, get_cb, capture_cron, _job(agent_sequence=["a", "b"], id="seqbusy"), resume=resume
        )
    _assert_given_up_on(gw, caught, cause())
    assert calls == 1
    resets = gw.sessions.reset.await_args_list
    assert [c.args[0] for c in resets] == ["cron:seqbusy:a", "cron:seqbusy:a"]
    # The step's end-of-run reset, then the re-run's own.
    assert [c.kwargs for c in resets] == [
        {"skip_if_busy": True, "skip_if_injecting": True},
        {"skip_if_busy": True},
    ]


def _expired_credentials() -> AcpError:
    """A stale-credential answer whose token expired, raised through the real path.

    Like ``_credential_dead`` it asks for a fresh runtime, and its AWS code says only a
    new sign-in clears it (``acp_error_needs_sign_in``).
    """
    from kiro_crew.acp.transport_errors import _raise_acp_error

    try:
        _raise_acp_error(
            {
                "code": -32603,
                "message": (
                    "Internal error: API Error: ExpiredTokenException: "
                    "The security token included in the request is expired"
                ),
                "data": {"errorKind": "cloud_credential_error"},
            }
        )
    except AcpError as exc:
        return exc
    raise AssertionError("_raise_acp_error did not raise")


def _a_sub_agent_result_is_being_delivered_to(gw: Any, key: str) -> None:
    gw._cron_injecting = {key: 1}


def _another_turn_holds(gw: Any, key: str) -> None:
    async def reset(reset_key, *, skip_if_busy=False, skip_if_injecting=False):
        return not (skip_if_busy and reset_key == key)

    gw.sessions.reset = AsyncMock(side_effect=reset)
    gw.sessions.is_busy = MagicMock(side_effect=lambda busy_key: busy_key == key)


@pytest.mark.parametrize(
    "session_in_use",
    [_a_sub_agent_result_is_being_delivered_to, _another_turn_holds],
    ids=["a sub-agent result is being delivered to its key", "another turn holds its key"],
)
def test_an_expired_sign_in_whose_re_run_cannot_start_never_pauses_the_job(
    gw_and_cb, session_in_use  # noqa: F811
):
    """Expired credentials ask for a re-run on a fresh runtime, which cannot start while
    the step's session is in use. The failure is still read as a sign-in expiry, from the
    error that asked for the re-run rather than the in-use error the step raises, so it
    counts but never pauses the job."""
    gw, get_cb, capture_cron = gw_and_cb
    gw.cron_svc = None
    gw.dashboard_state = MagicMock()
    session_in_use(gw, "cron:seqexpired:a")

    async def resume(_c, _m, **_k):
        raise _expired_credentials()

    # At a limit of one, a failure that counts toward the pause pauses the job at once.
    job = _job(agent_sequence=["a", "b"], id="seqexpired", auto_pause_after_failures=1)
    with pytest.raises(AcpError) as caught:
        _run_cron(gw, get_cb, capture_cron, job, resume=resume)
    _assert_given_up_on(gw, caught, _expired_credentials())
    assert job.consecutive_failures == 1
    assert job.failure_auth_expiry is True
    assert job.auto_paused is False


def test_an_expired_sign_in_whose_reset_for_its_re_run_fails_never_pauses_the_job(
    gw_and_cb,  # noqa: F811
):
    """Expired credentials ask for a re-run on a fresh runtime, and the reset that
    prepares it fails, so the step is not re-run. The failure is still read as a
    sign-in expiry, from the error that asked for the re-run rather than the reconnect
    error the step raises, so it counts but never pauses the job."""
    gw, get_cb, capture_cron = gw_and_cb
    gw.cron_svc = None
    gw.dashboard_state = MagicMock()
    gw.sessions.reset = AsyncMock(side_effect=RuntimeError("provider shutdown failed"))
    calls = 0

    async def resume(_c, _m, **_k):
        nonlocal calls
        calls += 1
        raise _expired_credentials()

    # At a limit of one, a failure that counts toward the pause pauses the job at once.
    job = _job(agent_sequence=["a", "b"], id="seqexpiredreset", auto_pause_after_failures=1)
    with pytest.raises(AcpError) as caught:
        _run_cron(gw, get_cb, capture_cron, job, resume=resume)
    assert str(caught.value) == f"{SESSION_NOT_FOUND_GIVE_UP_TEXT} {_expired_credentials()}"
    assert calls == 1
    assert gw.sessions.reset.await_count == 1
    assert job.consecutive_failures == 1
    assert job.failure_auth_expiry is True
    assert job.auto_paused is False


@pytest.mark.parametrize(
    ("cause", "error", "alert"),
    [
        (
            _lost,
            f"{SESSION_NOT_FOUND_GIVE_UP_TEXT} Session not found: 3f2a-backend-sid",
            f"{SESSION_NOT_FOUND_GIVE_UP_TEXT} AcpError: Session not found: 3f2a-backend-sid",
        ),
        (_process_exited, "ACP process exited (code=1)", "AcpError: ACP process exited (code=1)"),
    ],
    ids=["a lost session", "a process death"],
)
def test_cron_sequence_step_whose_reset_fails_is_not_re_run(
    gw_and_cb, cause, error, alert  # noqa: F811
):
    """A reset that fails while the step's session ends for its re-run cancels the
    re-run, as on the single-agent site: the step ends on the error that asked for
    it, and a lost session's says the reconnect did not happen."""
    gw, get_cb, capture_cron = gw_and_cb
    gw.cron_svc = None
    gw.dashboard_state = MagicMock()
    gw.sessions.reset = AsyncMock(side_effect=RuntimeError("provider shutdown failed"))
    calls = 0

    async def resume(_c, _m, **_k):
        nonlocal calls
        calls += 1
        raise cause()

    with pytest.raises(AcpError) as caught:
        _run_cron(
            gw, get_cb, capture_cron, _job(agent_sequence=["a", "b"], id="seqreset"), resume=resume
        )
    assert str(caught.value) == error
    assert calls == 1
    assert gw.sessions.reset.await_count == 1
    alerts = [c.args[2] for c in gw.dashboard_state.notify.call_args_list if c.args[0] == "cron"]
    assert alerts == [f"Error: Job failed:\n{alert}"]


# ── subagent run ────────────────────────────────────────────────────────────


async def _settle(mgr, info) -> None:
    """Wait for *info* to end, following any respawned task."""

    def _live_task():
        for key in (info.id, f"{info.id}:recovery"):
            task = mgr._tasks.get(key)
            if task is not None and not task.done():
                return task
        return None

    while not info.done:
        # Between one task ending and its respawn registering there is no task to
        # await, so wait on the state: the end itself, or a live task to follow.
        await async_wait_until(
            lambda: info.done or _live_task() is not None, describe=lambda: dict(mgr._tasks)
        )
        task = _live_task()
        if task is not None:
            await task


@pytest.mark.asyncio
async def test_subagent_lost_session_respawns_once(healthy_host_memory):
    from test_subagent_turn_resilience import _manager, _mock_sessions

    sessions = _mock_sessions(lambda _m: None)
    mgr = _manager(sessions)
    attempts = 0

    async def run_inner(info, _key):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise _lost()
        info.result = "recovered"
        info.done = True

    mgr._run_inner = AsyncMock(side_effect=run_inner)
    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        info = mgr.spawn("work")
        assert info is not None
        await _settle(mgr, info)

    assert attempts == 2
    assert info.error == ""
    assert info.result == "recovered"
    assert info._session_not_found_retry_used is True


@pytest.mark.asyncio
async def test_subagent_lost_session_after_a_tool_is_terminal(healthy_host_memory):
    from test_subagent_turn_resilience import _manager, _mock_sessions

    sessions = _mock_sessions(lambda _m: None)
    mgr = _manager(sessions)
    mgr._schedule_cancel_recovery = MagicMock()

    async def run_inner(info, _key):
        info.tool_count = 1
        raise _lost()

    mgr._run_inner = AsyncMock(side_effect=run_inner)
    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        info = mgr.spawn("work")
        assert info is not None
        await mgr._tasks[info.id]

    mgr._schedule_cancel_recovery.assert_not_called()
    assert info.done is True
    from kiro_crew.llm_helpers import SESSION_NOT_FOUND_NOT_REPLAYED_TEXT

    assert SESSION_NOT_FOUND_NOT_REPLAYED_TEXT in info.error


@pytest.mark.asyncio
async def test_subagent_second_loss_names_the_give_up(healthy_host_memory):
    from test_subagent_turn_resilience import _manager, _mock_sessions

    sessions = _mock_sessions(lambda _m: None)
    mgr = _manager(sessions)
    attempts = 0

    async def run_inner(info, _key):
        nonlocal attempts
        attempts += 1
        raise _lost()

    mgr._run_inner = AsyncMock(side_effect=run_inner)
    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        info = mgr.spawn("work")
        assert info is not None
        await _settle(mgr, info)

    assert attempts == 2
    assert info.done is True
    assert SESSION_NOT_FOUND_GIVE_UP_TEXT in info.error


@pytest.mark.asyncio
async def test_subagent_refused_twice_does_not_say_a_session_was_lost(healthy_host_memory):
    from test_subagent_turn_resilience import _manager, _mock_sessions

    from kiro_crew.credential_errors import KIRO_REFUSED_TEXT

    mgr = _manager(_mock_sessions(lambda _m: None))
    mgr._run_inner = AsyncMock(side_effect=lambda info, _key: _raise(_refused_sign_in()))
    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        info = mgr.spawn("work")
        assert info is not None
        await _settle(mgr, info)

    assert mgr._run_inner.await_count == 2
    assert info.error == KIRO_REFUSED_TEXT


# ── subagent completion injected into a parent session ──────────────────────


@pytest.mark.asyncio
async def test_injection_reloads_the_parent_once():
    from test_gateway_pipe_death import PARENT_KEY, _finished_subagent, _gateway_with_on_done

    orch, on_done = _gateway_with_on_done()
    info = _finished_subagent()
    calls = 0

    async def stream(*_a, **_k):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise _lost()
        return "synthesized"

    with patch("kiro_crew.slack.gateway.stream_and_collect", side_effect=stream):
        await on_done(info)

    assert calls == 2
    orch.sessions.reset.assert_any_await(PARENT_KEY)
    orch.subagent_mgr.notify_injection_failed.assert_not_called()


@pytest.mark.asyncio
async def test_injection_second_loss_is_reported_not_looped():
    from test_gateway_pipe_death import _finished_subagent, _gateway_with_on_done

    orch, on_done = _gateway_with_on_done()
    info = _finished_subagent()
    calls = 0

    async def stream(*_a, **_k):
        nonlocal calls
        calls += 1
        raise _lost()

    with patch("kiro_crew.slack.gateway.stream_and_collect", side_effect=stream):
        await on_done(info)

    assert calls == 2, "one re-load, no retry ladder on a lost session"
    orch.subagent_mgr.notify_injection_failed.assert_called_once()
    assert SESSION_NOT_FOUND_GIVE_UP_TEXT in str(
        orch.subagent_mgr.notify_injection_failed.call_args
    )


# ── a lost session after a tool ran is not re-sent ──────────────────────────


def _lost_after_tool() -> AcpError:
    from kiro_crew.llm_helpers import TOOL_ACTIVITY_ATTR

    exc = _lost()
    setattr(exc, TOOL_ACTIVITY_ATTR, True)
    return exc


@pytest.mark.asyncio
async def test_stream_and_collect_tags_tool_activity_on_a_lost_session():
    from kiro_crew.llm_helpers import acp_error_after_tool_activity, stream_and_collect

    provider = SimpleNamespace()

    async def _stream(_message):
        yield LLMEvent(kind=EVENT_TOOL_CALL, text="write_file", tool_call_id="t1")
        raise _lost()

    provider.stream = _stream
    with pytest.raises(AcpError) as caught:
        await stream_and_collect(provider, "hi")
    assert acp_error_after_tool_activity(caught.value) is True


def test_cron_lost_after_a_tool_is_not_retried(gw_and_cb):  # noqa: F811
    gw, get_cb, capture_cron = gw_and_cb
    calls = 0

    async def stream(*_a, **_k):
        nonlocal calls
        calls += 1
        raise _lost_after_tool()

    with pytest.raises(AcpError):
        _run_cron(gw, get_cb, capture_cron, _job(), stream=stream)
    assert calls == 1


def test_cron_sequence_step_lost_after_a_tool_is_not_rerun(gw_and_cb):  # noqa: F811
    from kiro_crew.llm_helpers import SESSION_NOT_FOUND_NOT_REPLAYED_TEXT

    gw, get_cb, capture_cron = gw_and_cb
    gw.cron_svc = None
    calls = 0

    async def resume(_c, _m, **_k):
        nonlocal calls
        calls += 1
        raise _lost_after_tool()

    with pytest.raises(AcpError, match="this one was not re-run"):
        _run_cron(
            gw, get_cb, capture_cron, _job(agent_sequence=["a", "b"], id="seq3"), resume=resume
        )
    assert calls == 1
    assert "not re-run" in SESSION_NOT_FOUND_NOT_REPLAYED_TEXT


@pytest.mark.asyncio
async def test_injection_lost_after_a_tool_is_not_reloaded():
    from test_gateway_pipe_death import _finished_subagent, _gateway_with_on_done

    orch, on_done = _gateway_with_on_done()
    calls = 0

    async def stream(*_a, **_k):
        nonlocal calls
        calls += 1
        raise _lost_after_tool()

    with patch("kiro_crew.slack.gateway.stream_and_collect", side_effect=stream):
        await on_done(_finished_subagent())

    assert calls == 1


@pytest.mark.asyncio
async def test_cron_continuation_loss_is_marked_as_activity():
    """A loss during the post-token CONTINUE must never let cron re-send the task."""
    from kiro_crew.llm_helpers import acp_error_after_tool_activity
    from kiro_crew.slack.gateway import _cron_stream_with_posttoken_resume

    calls = 0

    async def stream(_client, _msg, *, on_chunk=None, **_k):
        nonlocal calls
        calls += 1
        if calls == 1:
            on_chunk("appended the row")
            raise AcpError("throttled", transient=True)
        raise _lost()

    with (
        patch("kiro_crew.slack.gateway.stream_and_collect", side_effect=stream),
        patch("kiro_crew.slack.gateway.asyncio.sleep", new=AsyncMock()),
        patch("kiro_crew.slack.gateway.provider_last_turn_usage") as usage,
    ):
        usage.return_value = SimpleNamespace(credits=0.0)
        with pytest.raises(AcpError) as caught:
            await _cron_stream_with_posttoken_resume(
                object(), "task", job_name="j", directive_refusals=[]
            )
    assert calls == 2
    assert acp_error_after_tool_activity(caught.value) is True


def test_cron_alert_names_the_skipped_rerun_after_a_tool(gw_and_cb):  # noqa: F811
    from kiro_crew.llm_helpers import SESSION_NOT_FOUND_NOT_REPLAYED_TEXT

    gw, get_cb, capture_cron = gw_and_cb
    gw.dashboard_state = MagicMock()

    async def stream(*_a, **_k):
        raise _lost_after_tool()

    with pytest.raises(AcpError):
        _run_cron(gw, get_cb, capture_cron, _job(), stream=stream)
    alert = str(gw.dashboard_state.notify.call_args)
    assert SESSION_NOT_FOUND_NOT_REPLAYED_TEXT in alert
    assert SESSION_NOT_FOUND_GIVE_UP_TEXT not in alert


def _process_exited_after_tool() -> AcpError:
    """The transport's exit error after a tool ran, its stderr tail naming the lost session."""
    from kiro_crew.llm_helpers import TOOL_ACTIVITY_ATTR

    exc = AcpError("ACP process exited (code=1) \u2014 Error: Session not found: s-1")
    setattr(exc, TOOL_ACTIVITY_ATTR, True)
    return exc


def _pipe_broken() -> AcpError:
    """A process death while the run claimed its session, before any prompt went out."""
    return AcpProcessDied("ACP process pipe broken: Connection lost")


def _throttled() -> AcpError:
    return AcpError("throttled", transient=True)


_WALK = "primary-m unavailable; fallbacks fb-1 also unavailable"
_FIRST_WALK = "primary-m throttled; fallbacks fb-2 also unavailable"


def _with_walk(exc: AcpError, walk: str) -> AcpError:
    from kiro_crew.llm_helpers import FALLBACK_STORY_ATTR

    setattr(exc, FALLBACK_STORY_ATTR, walk)
    return exc


def _refused_after_a_walk() -> AcpError:
    """A retry that reconnected, then walked its fallback models and was refused by each."""
    return _with_walk(AcpError("the model refused the request", transient=False), _WALK)


def _process_exited_with_a_walk() -> AcpError:
    """A process exit carrying a walk of its own, so each walk's place in the alert shows."""
    return _with_walk(_process_exited(), _FIRST_WALK)


def _shown(exc: Exception) -> str:
    """An error as the alert shows it: its type and words, then its own fallback walk."""
    from kiro_crew.llm_helpers import FALLBACK_STORY_ATTR

    walk = getattr(exc, FALLBACK_STORY_ATTR, "")
    text = f"{type(exc).__name__}: {exc}"
    return f"{text} [{walk}]" if walk else text


def _opens_with(sentence: str, *, reported: int = 0):
    """The alert: *sentence*, then the error of the attempt it reports."""
    return lambda raised: f"{sentence} {_shown(raised[reported])}"


def _retried_and_failed(raised: list[Exception]) -> str:
    """The retry's own error and walk lead, then the first attempt's."""
    return (
        f"The run was retried and failed again: {_shown(raised[-1])}. "
        f"The first attempt failed with {_shown(raised[0])}"
    )


def _credential_remedy(raised: list[Exception]) -> str:
    """The provider's remedy for the retry's credential failure, then the first attempt's error."""
    from kiro_crew.llm_helpers import credential_give_up_text

    remedy = credential_give_up_text(raised[-1]).rstrip(".")
    return f"{remedy}. The first attempt failed with {_shown(raised[0])}"


_GIVE_UP = _opens_with(SESSION_NOT_FOUND_GIVE_UP_TEXT)
_NOT_REPLAYED = _opens_with(SESSION_NOT_FOUND_NOT_REPLAYED_TEXT)
# Every claim of the retry fails, whatever backoff the retry's own frame takes.
_RETRY_CANNOT_START = (None,) + (_pipe_broken,) * 4

# One row per way a single-agent turn reaches its alert after its retry, or without
# one: what each claim of a session does in turn (raise, or None for a live session,
# as every claim past the list), what each stream raises in turn, whether the reset
# before the retry fails, and the alert's text from the errors raised, in order.
_RERUN_ALERTS = {
    "exit-naming-a-lost-session-after-a-tool-then-lost-before-a-tool": (
        (),
        (_process_exited_after_tool, _lost),
        False,
        _GIVE_UP,
    ),
    "exit-naming-a-lost-session-after-a-tool-then-lost-after-a-tool": (
        (),
        (_process_exited_after_tool, _process_exited_after_tool),
        False,
        _retried_and_failed,
    ),
    "exit-naming-a-lost-session-after-a-tool-then-failed-otherwise": (
        (),
        (_process_exited_after_tool, _refused_after_a_walk),
        False,
        _retried_and_failed,
    ),
    "lost-before-a-tool-then-lost-again": ((), (_lost, _lost), False, _GIVE_UP),
    "lost-before-a-tool-then-lost-after-a-tool": (
        (),
        (_lost, _lost_after_tool),
        False,
        _retried_and_failed,
    ),
    "lost-before-a-tool-then-credentials-dead": (
        (),
        (_lost, _credential_dead),
        False,
        _credential_remedy,
    ),
    "credentials-dead-then-credentials-dead-again": (
        (),
        (_credential_dead, _credential_dead),
        False,
        _credential_remedy,
    ),
    "lost-before-a-tool-then-failed-otherwise": (
        (),
        (_lost, _refused_after_a_walk),
        False,
        _retried_and_failed,
    ),
    "exit-then-lost": ((), (_process_exited, _lost), False, _GIVE_UP),
    "exit-then-failed-otherwise": (
        (),
        (_process_exited, _refused_after_a_walk),
        False,
        _retried_and_failed,
    ),
    "exit-then-the-retry-could-not-start": (
        _RETRY_CANNOT_START,
        (_process_exited,),
        False,
        _retried_and_failed,
    ),
    "pipe-broken-before-the-prompt-then-failed-otherwise": (
        (_pipe_broken,),
        (_refused_after_a_walk,),
        False,
        _retried_and_failed,
    ),
    "exit-with-its-own-walk-then-failed-otherwise": (
        (),
        (_process_exited_with_a_walk, _refused_after_a_walk),
        False,
        _retried_and_failed,
    ),
    "exit-naming-a-lost-session-after-a-tool-reset-fails": (
        (),
        (_process_exited_after_tool,),
        True,
        _NOT_REPLAYED,
    ),
    "lost-before-a-tool-reset-fails": ((), (_lost,), True, _GIVE_UP),
    "throttled-before-the-prompt-then-lost-after-a-tool": (
        (_throttled,),
        (_lost_after_tool,),
        False,
        _opens_with(SESSION_NOT_FOUND_NOT_REPLAYED_TEXT, reported=-1),
    ),
}


@pytest.mark.parametrize(
    ("claims", "streams", "reset_fails", "alert"),
    list(_RERUN_ALERTS.values()),
    ids=list(_RERUN_ALERTS),
)
def test_cron_alert_opens_with_how_the_re_run_ended(
    gw_and_cb, claims, streams, reset_fails, alert  # noqa: F811
):
    """After a retry the alert says how the retry ended, not what the first error said."""
    gw, get_cb, capture_cron = gw_and_cb
    gw.dashboard_state = MagicMock()
    if reset_fails:
        gw.sessions.reset = AsyncMock(side_effect=[RuntimeError("reset failed"), None, None, None])
    live = gw.sessions.get_or_create.return_value
    claim_makers, stream_makers = iter(claims), iter(streams)
    raised: list[Exception] = []
    calls = 0

    def fail(make):
        raised.append(make())
        raise raised[-1]

    def claim(*_a, **_k):
        make = next(claim_makers, None)
        if make is None:
            return live
        fail(make)

    async def stream(*_a, **_k):
        nonlocal calls
        calls += 1
        fail(next(stream_makers))

    gw.sessions.get_or_create = AsyncMock(side_effect=claim)
    with (
        patch("kiro_crew.slack.gateway.transient_retry_delay", return_value=0.0),
        pytest.raises(AcpError),
    ):
        _run_cron(gw, get_cb, capture_cron, _job(), stream=stream)
    assert calls == len(streams)
    gw.dashboard_state.notify.assert_called_once()
    from kiro_crew.slack.gateway import _CRON_FAILURE_DETAIL_CAP

    # The cap trims the alert from its end, the first attempt's error.
    detail = alert(raised)[:_CRON_FAILURE_DETAIL_CAP]
    assert gw.dashboard_state.notify.call_args.args[2] == f"Error: Job failed:\n{detail}"
