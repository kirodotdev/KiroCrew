"""``!jobs``: a native Slack thread's background jobs, listed and stopped from the thread.

The command (``slack/thread_jobs.py``) lists and stops through
``background_settle.stop_running``; the router admits exactly ``!stop``'s people.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew import quiescence
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.agent_sdk import job_leftovers as jl
from kiro_crew.messaging import dispatch
from kiro_crew.slack import handler, thread_jobs
from kiro_crew.testing.synthetic_credentials import github_classic

KEY = "slack:1795569220.916459"
SID = "sid-thread-jobs"


class _Provider:
    def __init__(self) -> None:
        self.cancels: list[dict[str, Any]] = []
        self.notes: list[str] = []


@pytest.fixture
def provider(monkeypatch):
    p = _Provider()

    async def _job_call(prov, method, params, timeout):
        assert prov is p
        if method == bt.METHOD_STEER:
            p.notes.append(params["message"])
            return {"queued": True}
        assert method == bt.METHOD_JOB_CANCEL
        p.cancels.append(params)
        return {"results": [{"jobId": params["jobId"], "wasRunning": True, "confirmed": True}]}

    monkeypatch.setattr(bt, "provider_jobs_on", lambda prov: prov is p)
    monkeypatch.setattr(
        bt, "provider_session", lambda prov: (SID, bt.BACKEND_KAS) if prov is p else ("", "")
    )
    monkeypatch.setattr(bt, "provider_job_call", _job_call)
    monkeypatch.setattr(
        jl, "check_jobs", lambda p, sid, jobs: {t.id: jl.LeftCheck(True) for t in jobs}
    )
    bt.STORE.upsert(SID, bt.BACKEND_KAS, "j1", status=bt.STATUS_RUNNING, description="npm test")
    bt.STORE.upsert(SID, bt.BACKEND_KAS, "j2", status=bt.STATUS_RUNNING, description="make")
    bt.STORE.upsert(SID, bt.BACKEND_KAS, "j0", status=bt.STATUS_COMPLETED, description="lint")
    # Newest first is by start time: pinned, so a coarse clock cannot tie them.
    for n, job_id in enumerate(["j0", "j1", "j2"]):
        bt.STORE.get(SID, job_id).started_mono = float(n)
    return p


def _sessions(provider: Any) -> MagicMock:
    sessions = MagicMock()
    sessions.get_provider.side_effect = lambda key: provider if key == KEY else None
    return sessions


async def _run(args: str, provider: Any, *, linked: bool = False) -> tuple[str, str]:
    return await thread_jobs.handle(
        args, sessions=_sessions(provider), session_key=KEY, linked=linked
    )


@pytest.mark.asyncio
async def test_jobs_lists_running_first_and_offers_the_stop_commands(provider):
    reply, outcome = await _run("", provider)
    assert outcome == "listed"
    lines = reply.splitlines()
    assert lines[1].startswith("• `j2` running") and lines[2].startswith("• `j1` running")
    assert lines[3].startswith("• `j0` completed")
    assert "`!jobs stop &lt;id&gt;`" in reply and provider.cancels == []


@pytest.mark.asyncio
async def test_jobs_stop_one_stops_only_that_job(provider):
    reply, outcome = await _run("stop j1", provider)
    assert outcome == "stopped" and provider.cancels == [{"jobId": "j1"}]
    assert "Stopped 1" in reply and "npm test" in reply
    assert bt.STORE.get(SID, "j2").status == bt.STATUS_RUNNING
    # The agent is told that a person did it, so it neither guesses nor starts it again.
    [note] = provider.notes
    assert "A person stopped" in note and '"npm test" (j1)' in note and "make" not in note


@pytest.mark.asyncio
async def test_every_running_jobs_id_is_listed_past_the_row_cap(provider):
    for n in range(thread_jobs.LIST_MAX + 1):
        bt.STORE.upsert(SID, bt.BACKEND_KAS, f"r{n}", status=bt.STATUS_RUNNING, description="x")
    reply, _ = await _run("", provider)
    assert all(f"`r{n}`" in reply for n in range(thread_jobs.LIST_MAX + 1))
    assert "`j1`" in reply and "`j2`" in reply
    # The one ended job fits the ended rows, so nothing is counted instead of listed.
    assert "`j0`" in reply and "more." not in reply


@pytest.mark.asyncio
async def test_a_stop_the_engine_refuses_says_so(provider, monkeypatch):
    async def _refuse(prov, method, params, timeout):
        raise bt.JobCallError("no such job", refused=True)

    monkeypatch.setattr(bt, "provider_job_call", _refuse)
    reply, outcome = await _run("stop j1", provider)
    assert outcome == "stop_refused" and "refused" in reply


@pytest.mark.asyncio
async def test_stop_all_says_which_stops_the_engine_refused(provider, monkeypatch):
    async def _mixed(prov, method, params, timeout):
        if params["jobId"] == "j1":
            raise bt.JobCallError("no such job", refused=True)
        provider.cancels.append(params)
        return {"results": [{"jobId": params["jobId"], "wasRunning": True, "confirmed": True}]}

    monkeypatch.setattr(bt, "provider_job_call", _mixed)
    reply, outcome = await _run("stop all", provider)
    assert outcome == "stopped" and "Stopped 1 background job(s): `j2` `make`." in reply
    assert "refused to stop 1 background job(s): `j1` `npm test`." in reply
    assert "did not confirm" not in reply

    async def _refuse(prov, method, params, timeout):
        raise bt.JobCallError("down", refused=True)

    monkeypatch.setattr(bt, "provider_job_call", _refuse)
    reply, outcome = await _run("stop all", provider)
    assert outcome == "stop_refused" and "did not confirm" not in reply


@pytest.mark.asyncio
async def test_two_jobs_of_one_command_are_told_apart_by_id(provider, monkeypatch):
    bt.STORE.upsert(SID, bt.BACKEND_KAS, "j3", status=bt.STATUS_RUNNING, description="make")

    async def _split(prov, method, params, timeout):
        if params["jobId"] == "j3":
            raise bt.JobCallError("no such job", refused=True)
        raise bt.JobCallError("late", timed_out=True)

    monkeypatch.setattr(bt, "provider_job_call", _split)
    reply, outcome = await _run("stop all", provider)
    assert outcome == "stop_refused"
    assert "refused to stop 1 background job(s): `j3` `make`." in reply
    assert "`j2` `make`" in reply.split("did not confirm it yet:")[1]


@pytest.mark.asyncio
async def test_a_stop_nobody_answered_is_audited_as_unconfirmed(provider, monkeypatch):
    async def _late(prov, method, params, timeout):
        raise bt.JobCallError("late", timed_out=True)

    monkeypatch.setattr(bt, "provider_job_call", _late)
    reply, outcome = await _run("stop j1", provider)
    assert outcome == "stop_unconfirmed" and "did not confirm it yet: `j1` `npm test`." in reply


@pytest.mark.asyncio
async def test_a_stop_the_engine_took_but_did_not_confirm_says_so(provider, monkeypatch):
    async def _took(prov, method, params, timeout):
        assert timeout > 31  # what the engine waits before it answers so
        return {"results": [{"jobId": "j1", "wasRunning": True, "confirmed": False}]}

    monkeypatch.setattr(bt, "provider_job_call", _took)
    reply, outcome = await _run("stop j1", provider)
    assert outcome == "stop_unconfirmed" and "did not confirm it yet: `j1` `npm test`." in reply


@pytest.mark.asyncio
async def test_a_commands_markup_characters_are_shown_as_typed(provider):
    bt.STORE.upsert(
        SID,
        bt.BACKEND_KAS,
        "j5",
        status=bt.STATUS_RUNNING,
        description="pytest test/test_api.py *x* ~y~ `z`",
    )
    reply, _ = await _run("", provider)
    assert "`pytest test/test_api.py *x* ~y~ 'z'`" in reply


@pytest.mark.asyncio
async def test_running_jobs_do_not_use_up_the_ended_rows(provider):
    for n in range(thread_jobs.LIST_MAX):
        bt.STORE.upsert(SID, bt.BACKEND_KAS, f"e{n}", status=bt.STATUS_COMPLETED, description="x")
    reply, _ = await _run("", provider)
    # j1 and j2 run; j0 and the 15 above ended: 15 ended rows shown, 1 counted.
    ended_rows = [line for line in reply.splitlines() if " completed:" in line]
    assert len(ended_rows) == thread_jobs.LIST_MAX and "…and 1 more." in reply


@pytest.mark.asyncio
async def test_a_user_at_host_argument_is_shown_whole(provider):
    bt.STORE.upsert(
        SID,
        bt.BACKEND_KAS,
        "j6",
        status=bt.STATUS_RUNNING,
        description="ssh build@example.org make",
    )
    reply, _ = await _run("", provider)
    assert "`ssh build@example.org make`" in reply


@pytest.mark.asyncio
async def test_an_id_the_list_shows_is_the_id_stop_takes(provider):
    bt.STORE.upsert(SID, bt.BACKEND_KAS, "job_7_a", status=bt.STATUS_RUNNING, description="x")
    reply, _ = await _run("", provider)
    assert "`job_7_a`" in reply
    _reply, outcome = await _run("stop job_7_a", provider)
    assert outcome == "stopped" and provider.cancels == [{"jobId": "job_7_a"}]


@pytest.mark.asyncio
async def test_jobs_stop_all_stops_every_running_job(provider):
    _reply, outcome = await _run("stop all", provider)
    assert outcome == "stopped"
    assert sorted(c["jobId"] for c in provider.cancels) == ["j1", "j2"]
    [note] = provider.notes
    assert "(j1)" in note and "(j2)" in note and "(j0)" not in note


@pytest.mark.asyncio
@pytest.mark.parametrize("args", ["stop j0", "stop nope"])
async def test_a_stop_of_an_ended_or_unknown_job_asks_nothing(provider, args):
    _reply, outcome = await _run(args, provider)
    assert outcome == "not_running" and provider.cancels == []


@pytest.mark.asyncio
@pytest.mark.parametrize("args", ["kill j1", "stop", "stop j1 j2"])
async def test_other_words_show_usage_and_stop_nothing(provider, args):
    assert await _run(args, provider) == (thread_jobs.USAGE, "usage")
    assert provider.cancels == []


@pytest.mark.asyncio
async def test_a_linked_thread_is_pointed_at_its_dashboard_chat(provider):
    assert await _run("stop all", provider, linked=True) == (thread_jobs.LINKED_TEXT, "linked")
    assert provider.cancels == []


@pytest.mark.asyncio
async def test_a_thread_whose_session_has_jobs_off_says_so(provider, monkeypatch):
    monkeypatch.setattr(bt, "provider_jobs_on", lambda _p: False)
    assert await _run("stop all", provider) == (thread_jobs.NONE_TEXT, "no_jobs")
    assert provider.cancels == []


@pytest.mark.asyncio
async def test_a_description_is_redacted_and_cannot_ping_the_channel(provider):
    token = github_classic()
    bt.STORE.upsert(
        SID, bt.BACKEND_KAS, "j3", status=bt.STATUS_RUNNING, description=f"<!channel> {token}"
    )
    reply, _ = await _run("", provider)
    assert "<!channel>" not in reply and "<!channel" not in reply
    assert token not in reply


@pytest.mark.asyncio
async def test_a_credential_split_by_emphasis_is_not_shown_whole(provider):
    """Slack renders ``ghp_**rest**`` as an intact key, so the scan reads that form."""
    token = github_classic()
    split = f"{token[:4]}**{token[4:]}**"
    bt.STORE.upsert(SID, bt.BACKEND_KAS, "j4", status=bt.STATUS_RUNNING, description=f"x {split}")
    reply, _ = await _run("", provider)
    assert token[4:] not in reply and split not in reply


#: A credential only the active platform policy knows, not the built-in redactor.
POLICY_TOKEN = "COMPANION-SSO-COOKIE-9f3a2b4c7d1e"


def install_policy_redactor() -> None:
    """Compose a context whose credential policy also redacts :data:`POLICY_TOKEN`."""
    import dataclasses

    from kiro_crew import security
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.platform import build_default_context, set_context

    class _Policy:
        def redact(self, text: str) -> str:
            return security.redact(text).replace(POLICY_TOKEN, "[REDACTED: policy]")

    base = build_default_context(KiroCrewConfig())
    set_context(dataclasses.replace(base, credentials=_Policy()))


@pytest.mark.asyncio
async def test_a_credential_the_platform_policy_knows_is_redacted(provider):
    assert POLICY_TOKEN in thread_jobs.slack_display(POLICY_TOKEN)  # the built-in misses it
    install_policy_redactor()
    bt.STORE.upsert(
        SID, bt.BACKEND_KAS, "j5", status=bt.STATUS_RUNNING, description=f"x {POLICY_TOKEN}"
    )
    reply, _ = await _run("", provider)
    assert POLICY_TOKEN not in reply and "[REDACTED: policy]" in reply


# ── the router ──


def _slack() -> MagicMock:
    slack = MagicMock()
    slack.post_message = AsyncMock(return_value="ts")
    slack.post_blocks = AsyncMock()
    return slack


async def _route(text: str, sessions: Any, user: str = "U1") -> tuple[bool, MagicMock]:
    slack = _slack()
    handled = await handler._route_bang_command(
        text, slack, sessions, "C1", "1795569220.916459", "m1", KEY, user, None
    )
    return handled, slack


@pytest.mark.asyncio
@pytest.mark.parametrize("who", ["owner", "allowed", "shared"])
async def test_the_people_who_may_stop_the_turn_may_stop_its_jobs(provider, who):
    sessions = _sessions(provider)
    sessions.get_session_for_thread.return_value = None
    with (
        patch.object(handler, "is_owner", return_value=who == "owner"),
        patch.object(handler, "is_allowed_user", return_value=who == "allowed"),
        patch.object(handler, "is_shared_user", return_value=who == "shared"),
        patch.object(handler, "is_shared_listed", return_value=who == "shared"),
        patch.object(handler, "shared_user_refused_for_session", AsyncMock(return_value=False)),
        patch.object(handler, "sel"),
    ):
        handled, _slack_ops = await _route("!jobs stop j1", sessions)
    assert handled is True and provider.cancels == [{"jobId": "j1"}]


@pytest.mark.asyncio
async def test_a_sender_who_may_not_stop_the_turn_cannot_stop_its_jobs(provider):
    sessions = _sessions(provider)
    sessions.get_session_for_thread.return_value = None
    with (
        patch.object(handler, "is_owner", return_value=False),
        patch.object(handler, "is_allowed_user", return_value=False),
        patch.object(handler, "is_shared_user", return_value=False),
        patch.object(handler, "is_shared_listed", return_value=False),
        patch.object(handler, "sel"),
    ):
        handled, slack = await _route("!jobs stop all", sessions)
    assert handled is True and provider.cancels == []
    slack.post_message.assert_awaited_once_with("C1", "⛔ Not authorized.", "1795569220.916459")


@pytest.mark.asyncio
async def test_a_shared_user_refused_on_the_session_cannot_stop_its_jobs(provider):
    """As ``!stop``: a shared user never acts on a code channel's session."""
    sessions = _sessions(provider)
    sessions.get_session_for_thread.return_value = None
    with (
        patch.object(handler, "is_owner", return_value=False),
        patch.object(handler, "is_shared_user", return_value=True),
        patch.object(handler, "is_shared_listed", return_value=True),
        patch.object(handler, "shared_user_refused_for_session", AsyncMock(return_value=True)),
        patch.object(handler, "sel"),
    ):
        handled, _slack_ops = await _route("!jobs stop all", sessions)
    assert handled is True and provider.cancels == []


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["!jobs stop all", "<@UBOT123> !jobs stop all"])
async def test_a_thread_linked_to_an_open_chat_answers_jobs_instead_of_prompting_it(
    provider, monkeypatch, tmp_path, text
):
    """With a live linked slot, ``!jobs`` is answered with the pointer, never sent to
    the chat as a prompt."""
    from kiro_crew.dashboard.state import _ChatSlot
    from kiro_crew.history import ConversationLog

    slot = _ChatSlot("slot1")
    ds = MagicMock()
    ds.get_linked_slot = MagicMock(return_value=slot)
    ds._slots = {slot.key: slot}
    ds._background_tasks = set()
    ds.conversation_log = ConversationLog(base_dir=tmp_path / "sessions")
    sessions = MagicMock()
    sessions.get_session_for_thread.return_value = "dashboard:slot1"
    slack = _slack()
    with (
        patch.object(handler, "_dashboard_state", ds),
        patch.object(handler, "is_allowed_user", return_value=True),
        patch.object(handler, "sel"),
        patch("kiro_crew.dashboard.chat._run_chat", new_callable=AsyncMock) as run_chat,
    ):
        await handler.handle_message(slack, sessions, "C1", text, "t1", "m1", "U1")
    assert provider.cancels == []
    run_chat.assert_not_called()
    slack.post_message.assert_awaited_with("C1", thread_jobs.LINKED_TEXT, "t1")


async def _route_while_busy(
    provider, text: str, *, router_task: bool, hooks: Any = None, admitted: bool = True
):
    """Route *text* in KEY's thread while a turn holds it; the orch and that turn's task.

    With *router_task*, the turn is one the router started (registered on the key, not
    holding the session yet); without it, a wake turn (holding the session, never
    registered). Without *admitted*, the manager refuses the routed-message admission,
    as it does while an update holds it. The caller cancels the turn.
    """
    from test_message_queue import _ROUTE_PATCHES, _make_route_orch

    from kiro_crew.slack.events import SeenCache, _route_message

    thread = KEY.removeprefix("slack:")
    orch = _make_route_orch()
    orch.ctx_builder = None if hooks is None else MagicMock(hooks=hooks)
    orch.sessions.get_provider.side_effect = lambda key: provider if key == KEY else None
    orch.sessions.get_session_for_thread.return_value = None
    orch.sessions.has_queued.return_value = False
    # A real manager queues a message for a session that exists and is held.
    orch.sessions.enqueue.return_value = True
    orch.sessions.is_busy.return_value = not router_task
    if not admitted:
        orch.sessions.reserve_inbound_callback.return_value = None
        orch.sessions.update_restart_fenced = False
    turn = asyncio.ensure_future(asyncio.Event().wait())
    if router_task:
        orch._session_tasks[thread] = turn
    event = {
        "user": "U1",
        "text": text,
        "ts": "1795569230.000100",
        "thread_ts": thread,
        "channel": "C1",
        "channel_type": "channel",
        "team": "T1",
    }
    try:
        with contextlib.ExitStack() as stack:
            for patcher in _ROUTE_PATCHES:
                stack.enter_context(patcher)
            stack.enter_context(patch.object(handler, "is_owner", return_value=True))
            stack.enter_context(patch.object(handler, "is_shared_listed", return_value=False))
            stack.enter_context(patch.object(handler, "sel"))
            await _route_message(orch, event, SeenCache(), is_mention=True)
    except BaseException:
        await _end(turn)
        raise
    return orch, turn


async def _end(turn: asyncio.Future) -> None:
    turn.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await turn


@pytest.mark.asyncio
@pytest.mark.parametrize("router_task", [True, False], ids=["typed-turn", "wake-turn"])
async def test_a_jobs_stop_lands_while_a_turn_holds_the_thread(provider, router_task):
    """A turn the router started and a wake turn each leave ``!jobs stop`` answered at
    once. Queued behind the turn like any other message, the stop would wait for it."""
    orch, turn = await _route_while_busy(provider, "!jobs stop j1", router_task=router_task)
    try:
        assert provider.cancels == [{"jobId": "j1"}] and not turn.done()
        orch.sessions.enqueue.assert_not_called()
        assert orch._pending_queue == {} and orch._handler_tasks == set()
        reply = orch.slack.post_message.await_args.args
        assert reply[0] == "C1" and reply[2] == KEY.removeprefix("slack:")
        assert "Stopped 1" in reply[1]
        # Admitted like a dequeued message: a person's input for the restart gate.
        orch.sessions.reserve_inbound_callback.assert_called_once_with()
        assert isinstance(orch.sessions._user_input_ledger, quiescence.ActivityLedger)
    finally:
        await _end(turn)


@pytest.mark.asyncio
async def test_a_jobs_refused_admission_queues_for_the_dequeue_path(provider):
    """While an update holds admission, a busy-thread ``!jobs stop`` is not run here and
    queues as on the base, unspooled: the dequeue path's own admission, which reads the
    thread's restored privacy flags, decides whether it is spooled."""
    with patch.object(dispatch, "spool_refused_turn", new_callable=AsyncMock) as spool:
        orch, turn = await _route_while_busy(
            provider, "!jobs stop j1", router_task=False, admitted=False
        )
    try:
        assert provider.cancels == [] and not turn.done()
        orch.sessions.enqueue.assert_called_once()
        assert "!jobs stop j1" in orch.sessions.enqueue.call_args.args[2]
        assert all(call.kwargs["route"] is None for call in spool.await_args_list)
    finally:
        await _end(turn)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "hook_action"),
    [
        ("!queue !jobs stop j1", None),
        ("!jobs stop j1 !temporary", None),
        ("!jobs stop j1", "reply"),
        ("!jobs stop j1", "raises"),
    ],
    ids=["queue-prefix", "privacy-modifier", "hook-answers", "hook-probe-raises"],
)
async def test_a_jobs_that_must_wait_for_the_turn_still_queues(provider, text, hook_action):
    """``!queue``, a privacy modifier and a message hook's reply each act at dequeue, so
    the command waits for the turn as before and nothing is stopped yet; so does one
    whose hook probe raises."""
    hooks = None
    if hook_action == "raises":
        hooks = MagicMock()
        hooks.on_message.side_effect = RuntimeError("hook config unreadable")
    elif hook_action is not None:
        hooks = MagicMock()
        hooks.on_message.return_value = MagicMock(action=hook_action)
    orch, turn = await _route_while_busy(provider, text, router_task=False, hooks=hooks)
    try:
        assert provider.cancels == [] and not turn.done()
        orch.sessions.enqueue.assert_called_once()
        assert "!jobs stop j1" in orch.sessions.enqueue.call_args.args[2]
    finally:
        await _end(turn)


@pytest.mark.asyncio
async def test_a_jobs_whose_command_raises_is_not_queued_again(provider):
    """A ``!jobs`` answered ahead of the queue whose command raises is logged and left
    there: queued, a stop that already ran would run again after the turn."""
    with patch.object(handler, "_route_bang_command", AsyncMock(side_effect=RuntimeError("boom"))):
        orch, turn = await _route_while_busy(provider, "!jobs stop j1", router_task=False)
    try:
        orch.sessions.enqueue.assert_not_called()
        assert orch._pending_queue == {} and orch._handler_tasks == set() and not turn.done()
    finally:
        await _end(turn)


@pytest.mark.asyncio
@pytest.mark.parametrize("refused", ["slack", "channel"], ids=["slack-denied", "channel-refused"])
async def test_a_jobs_the_channels_policy_refuses_after_intake_is_dropped(provider, refused):
    """The router's intake admitted a busy-thread ``!jobs stop``, and a policy reload refuses
    it by the time it would be answered: it meets the channels check both dequeue paths make
    before any command, and is dropped, neither run nor queued, and no admission is taken."""
    if refused == "slack":
        # The intake reads the name ``kiro_crew.slack.events`` bound at import.
        policy = patch(
            "kiro_crew.messaging.identity.channel_inbound_permitted",
            AsyncMock(return_value=False),
        )
    else:

        def refusal(channel: str, *, audit: bool = True, **_: Any) -> str:
            # The intake's read is the unaudited one: it writes its own audit row.
            return f"channel {channel} is not allowed" if audit else ""

        policy = patch("kiro_crew.slack.channel_policy.channel_refusal", side_effect=refusal)
    with policy:
        orch, turn = await _route_while_busy(provider, "!jobs stop j1", router_task=False)
    try:
        assert provider.cancels == [] and not turn.done()
        orch.sessions.enqueue.assert_not_called()
        assert orch._pending_queue == {} and orch._handler_tasks == set()
        orch.slack.post_message.assert_not_awaited()
        orch.sessions.reserve_inbound_callback.assert_not_called()
    finally:
        await _end(turn)


@pytest.mark.asyncio
@pytest.mark.parametrize("args", ["stop j1", "stop all"])
@pytest.mark.parametrize("checked", [True, False])
async def test_stop_reports_survivors_and_unchecked_jobs(provider, monkeypatch, args, checked):
    monkeypatch.setattr(jl, "checks_here", lambda: True)
    check = jl.LeftCheck(checked, (jl.Leftover(42, "private-program", 0),) if checked else ())
    monkeypatch.setattr(jl, "check_jobs", lambda p, sid, jobs: {t.id: check for t in jobs})
    reply, outcome = await _run(args, provider)
    assert outcome == "stopped" and "`j1` `npm test`" in reply
    assert "private-program" not in reply and "did not confirm" not in reply
    if checked:
        assert "may have left processes running in a session of their own" in reply
        assert "(pid 42)" in reply
    else:
        assert "could not check whether they left a process running" in reply
