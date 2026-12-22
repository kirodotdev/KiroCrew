"""A multi-agent cron run delivers its result the way a single-agent run does.

A multi-agent job (an ``agent_sequence`` of two or more agents) runs its agents one
after another, and the run's result is the last agent's reply. That result reaches
the job's tab, the bell, Slack and a channel through the same delivery as a
single-agent run's, so ``hide_in_chat``, ``silent`` and duplicate suppression mean
the same for both kinds of job. Each test runs both kinds.

The callback is the real one ``_init_cron`` builds. Only the turn itself (the
session claim, the context build, the stream) is stood in, and the dashboard's slot
table is a real dict, so a tab a run opens is the tab the real delivery code opens.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any, AsyncIterator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from cron_gate_pool_stub import inline_cron_gate_pool
from cron_gateway_integration_helpers import _make_gw_for_llm, _make_llm_job

from kiro_crew import execution_context
from kiro_crew.cron import CronJob, CronService
from kiro_crew.cron_service.turn_hooks import CronTurnHooks

#: A job id of the shape ``uuid4().hex[:8]``, as every stored job has.
_JOB_ID = "5b1e09c3"
_KINDS = pytest.mark.parametrize("agent_sequence", [[], ["alpha", "beta"]], ids=["single", "multi"])


def _dashboard() -> MagicMock:
    """A dashboard state whose slot table is a real dict (see test_cron_new_chat_per_run)."""
    state = MagicMock()
    slots: dict[str, MagicMock] = {}
    state._slots = slots
    state._background_tasks = set()

    def get_or_create_slot(name=None, agent="", origin=""):
        if name not in slots:
            slot = MagicMock()
            slot.key = name
            slot.linked_session_key = ""
            slot.messages = []
            slot.folder_id = ""

            def append(role, content, cls, broadcast=True, meta=None, mint_mid=True):
                message = {"role": role, "content": content, "cls": cls, "meta": {"mid": "m"}}
                slot.messages.append(message)
                return message

            slot.append = append
            slots[name] = slot
        return slots[name]

    state.get_or_create_slot = get_or_create_slot
    state.get_slot = lambda name: slots.get(name)
    state.has_slot = lambda name: name in slots
    state.conversation_log = MagicMock()
    state.conversation_log.read_messages.return_value = []
    state.notify = MagicMock()
    return state


class _Gateway:
    """One gateway whose cron callback is real; each agent's reply is scripted."""

    def __init__(self, replies: list[str | Exception]) -> None:
        self.replies = replies
        self.acquired: list[str] = []
        self.state = _dashboard()
        gw = _make_gw_for_llm()
        gw._no_crons = True
        gw.dashboard_state = self.state
        gw.subagent_mgr = MagicMock()
        gw.sessions.get_or_create = AsyncMock(side_effect=self._acquire)
        gw.sessions.release = MagicMock()
        gw.sessions.reset = AsyncMock(side_effect=self._reset)
        gw.sessions.is_busy = MagicMock(return_value=False)
        gw._deliver_cron_to_channel = AsyncMock(return_value=False)
        self.gw = gw
        self.clients: dict[str, MagicMock] = {}

    async def _acquire(self, key: str, **_kwargs: Any) -> tuple[Any, bool, bool]:
        self.acquired.append(key)
        client = MagicMock()
        client.cwd = ""
        # The session's MCP report names its own key, so a reader can tell whose it is.
        client.mcp_session_report.return_value.payload.return_value = {"session": key}
        self.clients[key] = client
        return client, True, False

    async def _reset(self, key: str, **_kwargs: Any) -> bool:
        # A reset shuts the session's provider down, which clears its MCP report.
        if key in self.clients:
            self.clients[key].mcp_session_report.return_value = None
        return True

    @contextlib.asynccontextmanager
    async def callback(self) -> AsyncIterator[Any]:
        captured: dict[str, Any] = {}

        def _create(on_job: Any = None, **_kwargs: Any) -> MagicMock:
            captured["on_job"] = on_job
            svc = MagicMock()
            svc.start = AsyncMock()
            svc.remove_job_async = AsyncMock(return_value=True)
            svc.run_trigger = MagicMock(return_value="scheduled")
            return svc

        gateway = "kiro_crew.slack.gateway"
        with (
            patch(f"{gateway}.CronService") as cron_cls,
            patch(f"{gateway}.sel"),
            patch(f"{gateway}.vet_job_at_fire_time", return_value=None),
            inline_cron_gate_pool(),
            patch(f"{gateway}.run_in_embed_pool", AsyncMock(return_value=("full prompt", None))),
            patch(f"{gateway}.stream_and_collect", AsyncMock(side_effect=self.replies)),
            patch(f"{gateway}.publish_turn_identity", AsyncMock()),
            patch(f"{gateway}.persist_token_record_async", AsyncMock()),
            patch(f"{gateway}.consume_reinjection", MagicMock(return_value=False)),
            patch(f"{gateway}.rearm_reinjection", MagicMock()),
            patch(f"{gateway}.rollback_skill_bodies", MagicMock()),
            patch(f"{gateway}._subagent_work_pending", AsyncMock(return_value=False)),
            patch(f"{gateway}.live.snapshot", return_value=None),
            patch.object(execution_context, "bind_session_execution", MagicMock()),
            patch("kiro_crew.cron_service.agent_presence.cron_agent_missing", return_value=False),
        ):
            cron_cls.create = AsyncMock(side_effect=_create)
            await self.gw._init_cron()
            yield captured["on_job"]

    def fire(self, job: CronJob, times: int = 1) -> list[Any]:
        async def run() -> list[Any]:
            async with self.callback() as on_job:
                return [await on_job(job) for _ in range(times)]

        return asyncio.run(run())

    def rang(self) -> list[str]:
        """The text of each bell notification the runs sent, in order."""
        return [call.args[2] for call in self.state.notify.call_args_list]


def _job(agent_sequence: list[str], **overrides: Any) -> CronJob:
    return _make_llm_job(id=_JOB_ID, agent_sequence=agent_sequence, **overrides)


def _replies(agent_sequence: list[str], *, runs: int = 1) -> list[str]:
    """Each agent's reply, in dispatch order; the last agent's is the run's result."""
    agents = agent_sequence or ["single"]
    return [f"{agent} reply" for _ in range(runs) for agent in agents]


@_KINDS
def test_a_shown_job_writes_its_result_into_its_tab_and_rings_the_bell(
    agent_sequence: list[str],
) -> None:
    replies = _replies(agent_sequence)
    gateway = _Gateway(replies)

    (result,) = gateway.fire(_job(agent_sequence))

    assert result == replies[-1]
    tab = gateway.state._slots[f"cron-{_JOB_ID}"]
    assert tab.messages and replies[-1] in tab.messages[-1]["content"]
    assert gateway.rang() == [replies[-1]]
    assert gateway.state.notify.call_args.kwargs["meta"]["slot"] == f"cron-{_JOB_ID}"


@_KINDS
def test_a_hidden_job_opens_no_tab_and_still_rings_the_bell(agent_sequence: list[str]) -> None:
    replies = _replies(agent_sequence)
    gateway = _Gateway(replies)

    gateway.fire(_job(agent_sequence, hide_in_chat=True))

    assert gateway.state._slots == {}
    assert gateway.rang() == [replies[-1]]
    assert "slot" not in gateway.state.notify.call_args.kwargs["meta"]


@_KINDS
def test_a_silent_job_rings_no_bell_and_still_writes_its_tab(agent_sequence: list[str]) -> None:
    replies = _replies(agent_sequence)
    gateway = _Gateway(replies)

    gateway.fire(_job(agent_sequence, silent=True))

    assert gateway.rang() == []
    tab = gateway.state._slots[f"cron-{_JOB_ID}"]
    assert tab.messages and replies[-1] in tab.messages[-1]["content"]


@_KINDS
def test_the_result_report_carries_the_mcp_report_of_the_session_that_wrote_it(
    agent_sequence: list[str],
) -> None:
    """Read while that session is live: a sequence delivers after its last step's reset."""
    gateway = _Gateway(_replies(agent_sequence))

    with patch("kiro_crew.dashboard.mate_thread_wakes.note_cron_result", AsyncMock()) as report:
        gateway.fire(_job(agent_sequence))

    reports = [call.kwargs["mcp_report"] for call in report.await_args_list]
    assert reports == [{"session": gateway.acquired[-1]}]


def _with_slack(gateway: _Gateway) -> MagicMock:
    slack = MagicMock()
    slack.post_blocks = AsyncMock(return_value="1700000000.000100")
    slack.post_message = AsyncMock()
    gateway.gw.slack = slack
    return slack


@_KINDS
def test_a_job_posts_its_result_to_its_slack_channel(agent_sequence: list[str]) -> None:
    replies = _replies(agent_sequence)
    gateway = _Gateway(replies)
    slack = _with_slack(gateway)

    gateway.fire(_job(agent_sequence, channel="C0123456789"))

    posts = slack.post_blocks.await_args_list
    assert [post.args[0] for post in posts] == ["C0123456789"]
    assert replies[-1] in posts[0].args[2]
    # A reply in the thread the post started goes to the session that wrote the
    # result: the job's own for one agent, the last agent's for a sequence.
    thread_key = gateway.gw.sessions.set_thread.await_args.args[0]
    assert thread_key == gateway.acquired[-1]


@_KINDS
def test_a_result_already_posted_is_not_posted_again(agent_sequence: list[str]) -> None:
    gateway = _Gateway(_replies(agent_sequence, runs=2))
    slack = _with_slack(gateway)
    job = _job(agent_sequence, channel="C0123456789")

    gateway.fire(job, times=2)

    assert len(slack.post_blocks.await_args_list) == 1
    first, second = gateway.state.notify.call_args_list
    assert (first.args[1], second.args[1]) == (f"Cron: {job.name}", f"Cron: {job.name} (dup #1)")


@_KINDS
@pytest.mark.parametrize(
    ("missing", "posts"),
    [(("slack", "slack"), 1), (("slack", "notes"), 2)],
    ids=["same-missing-server", "changed-missing-server"],
)
def test_a_repeat_is_judged_on_the_missing_servers_and_not_on_the_spec_notices(
    agent_sequence: list[str], missing: tuple[str, str], posts: int
) -> None:
    """Two runs with the same reply: only a changed set of missing servers posts again."""
    gateway = _Gateway(_replies(agent_sequence))
    slack = _with_slack(gateway)
    job = _job(agent_sequence, channel="C0123456789")

    for run, server in enumerate(missing):
        with (
            patch(
                "kiro_crew.slack.gateway.declared_mcp_not_ready_note",
                return_value=f"{server} is not ready",
            ),
            patch.object(CronTurnHooks, "notices", return_value=f"Notice of run {run}"),
        ):
            gateway.fire(job)

    assert len(slack.post_blocks.await_args_list) == posts


@pytest.mark.asyncio
async def test_each_finished_step_is_visible_in_the_saved_run(tmp_path) -> None:
    gateway = _Gateway(["routed", "triaged", "built"])
    async with gateway.callback() as callback:
        service = CronService(base_dir=tmp_path, on_job=callback)
        job = await service.add_job_async(
            "review", "start", every_secs=120, agent_sequence=["first", "second", "third"]
        )
        claim = service._claim_run(job.id, "manual")
        await service._run_job_isolated(job, claim)
        record = await service.get_history().get_run_detail(job.id, claim.marker_run)

    assert record is not None
    assert record["summary"] == "built"
    assert record["trace"].splitlines() == [
        "first [ok] routed",
        "second [ok] triaged",
        "third [ok] built",
        "",
        "built",
    ]


def test_a_failed_step_keeps_the_earlier_steps_in_the_run_trace() -> None:
    job = _job(["first", "second", "third"])
    gateway = _Gateway(["routed", RuntimeError("service unavailable")])
    with pytest.raises(RuntimeError, match="service unavailable"):
        gateway.fire(job)
    assert job.run_output.splitlines() == [
        "first [ok] routed",
        "second [error] service unavailable",
    ]
    assert len(gateway.acquired) == 2


def test_confirmed_idle_job_acquires_no_agent_session() -> None:
    job = _job(["first", "second"], created_by="app:queue")
    gateway = _Gateway([])
    with patch("kiro_crew.apps.hooks_integration.app_cron_is_idle", return_value=True) as check:
        assert gateway.fire(job) == [None]
    check.assert_awaited_once_with("app:queue", job.id, job.name)
    assert job.idle_run and job.run_skipped
    assert gateway.acquired == []


@pytest.mark.parametrize("status", ["timeout", "cancelled"])
def test_interrupted_sequence_reports_the_active_step_and_keeps_finished_steps(status):
    job = _job(["first", "second"])
    job.active_sequence_agent = "first"
    job.finish_sequence_step("ok", "routed")
    job.active_sequence_agent = "second"
    assert job.sequence_trace(status).splitlines() == ["first [ok] routed", f"second [{status}]"]
    assert job.run_output == "first [ok] routed"
