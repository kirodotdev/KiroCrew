"""What Trust and YOLO answer for a workflow the model starts, where a start asks first.

Under the gateway's ``interactive`` and ``reads`` approval modes such a start asks one
person (``dashboard/handlers/workflow_start_ask``). A start whose session is on Trust or
YOLO shows no card, whether the session's own turn, a sub-agent or a workflow's step makes
it, and a start no mode answers for still asks. The gateway's real approver decides.
"""

from __future__ import annotations

import asyncio

import pytest
from test_cron_owner_grant import _bot_named_by_member, _BotJob, _config  # noqa: F401
from test_trust_yolo_rule_table_children import (  # noqa: F401 - fixtures
    CHAT,
    CRON,
    STEP,
    _an_owner_alone,
    both_modes,
    run_under,
)
from test_workflow_start_ask import (  # noqa: F401 - fixtures
    BODY,
    _cards,
    _no_slice,
    _parked,
    _real_callback,
    _Req,
)
from test_workflow_start_ask_routes import SOURCE

from kiro_crew import cron_turn_agents
from kiro_crew.dashboard.handlers import workflow_start_ask as start_ask
from kiro_crew.messaging import owner_grants
from kiro_crew.testing.wait import async_wait_until

pytestmark = pytest.mark.usefixtures(
    "_an_owner_alone",
    "_no_slice",
    "close_subagent_managers",
    "healthy_host_memory",
    "ample_host_free_memory",
)


async def _starts_unasked(run, session: str, gateway_mode: str = "interactive") -> bool:
    """Whether the start *session* asks for goes ahead; one that waits must show a card."""
    if run.slot is not None:
        run.slot.task = asyncio.get_running_loop().create_future()  # its turn is running
    run.state.subagents._on_spawn_approval = _real_callback(run.state, attached=True)
    run.state.gateway_approval_mode = gateway_mode
    request = _Req(run.state, session=session)
    arrival = start_ask.read_arrival(request)
    reply = await start_ask.model_start_refusal(request, SOURCE, BODY, arrival)
    if reply is None:
        return True
    [parked] = start_ask._PARKED.values()
    await async_wait_until(
        lambda: parked.decision.done() or bool(_cards(run.state)),
        describe=lambda: "the start was neither answered nor asked about",
    )
    return parked.decision.done() and parked.decision.result() == ""


@pytest.mark.parametrize("gateway_mode", ["interactive", "reads"])
@pytest.mark.parametrize("session", [CHAT, "subagent:a1", STEP])
@both_modes
@pytest.mark.asyncio
async def test_a_chats_start_asks_nobody(run_under, session, mode, gateway_mode):  # noqa: F811
    run = run_under(CHAT, mode, in_step=session == STEP)
    assert await _starts_unasked(run, session, gateway_mode)


@pytest.mark.parametrize("follows", [True, False])
@pytest.mark.asyncio
async def test_a_chats_own_yolo_answers_its_steps_start(
    monkeypatch, run_under, follows  # noqa: F811
):
    """Where YOLO is per chat; a run another turn started there still asks."""
    monkeypatch.setattr("kiro_crew.dashboard.chat_yolo.live", lambda session: session == CHAT)
    run = run_under(CHAT, "normal", follows=follows, in_step=True)
    assert await _starts_unasked(run, STEP) is follows


@pytest.mark.parametrize("session", [CRON, STEP])
@both_modes
@pytest.mark.asyncio
async def test_a_scheduled_jobs_workflow_start_asks_nobody(run_under, session, mode):  # noqa: F811
    run = run_under(CRON, mode, in_step=session == STEP)
    with cron_turn_agents.cron_turn_agent(CRON, ""):
        assert await _starts_unasked(run, session)


@pytest.mark.asyncio
async def test_a_bots_job_starts_a_workflow_on_its_bots_trust(tmp_path, run_under):  # noqa: F811
    """No stored policy carries that Trust, and lowering the Bot ends it."""
    bot = _BotJob(tmp_path / "store")
    run = run_under(bot.session, "normal")
    with cron_turn_agents.cron_turn_agent(bot.session, ""):
        assert await _starts_unasked(run, bot.session)
        bot.config = _config("normal")
        assert not await _starts_unasked(run, bot.session)


@pytest.mark.asyncio
async def test_a_reply_under_a_bots_job_asks(tmp_path, run_under):  # noqa: F811
    bot = _BotJob(tmp_path / "store")
    assert not await _starts_unasked(run_under(bot.session, "normal"), bot.session)


@pytest.mark.parametrize(
    ("mode", "follows"), [("normal", True), ("trust", False)], ids=["normal", "not-followed"]
)
@pytest.mark.asyncio
async def test_a_step_no_mode_answers_for_asks(run_under, mode, follows):  # noqa: F811
    run = run_under(CHAT, mode, follows=follows, in_step=True)
    run.state.sessions.get_approval_policy.return_value = ""
    assert not await _starts_unasked(run, STEP)


@both_modes
@pytest.mark.asyncio
async def test_another_senders_start_asks_on_either_mode(run_under, mode):  # noqa: F811
    run = run_under(CHAT, mode)
    with owner_grants.withheld_turn(CHAT, honored=False):
        assert not await _starts_unasked(run, CHAT)
