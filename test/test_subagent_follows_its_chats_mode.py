"""Which sub-agent runs a chat's mode answers for, and what one yes there covers.

``test_trust_yolo_rule_table_children.py`` holds the table for a run that follows its
chat's mode. Here is which runs do: one a continuation, a follow-up or a retry started
follows when who asked for it does, one a teammate's, an app's or a channel's turn started
does not, and no mode answers for a run or a job an app made. A command that breaks rules
of two kinds, and a dangerous command of a cloud service nobody allowed, each get their
own card.
"""

from __future__ import annotations

import asyncio
import functools
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import test_handlers_messaging_coverage as routes
import test_trust_yolo_rule_table_children as harness
from aws_vend_fakes import (  # noqa: F401 - fixtures
    event_from_wire,
    fake_aws_fixture,
    temp_data_home_fixture,
)
from dashboard_approval_helpers import _make_state
from test_deny_session_override import _scripted_gate
from test_spawn_followup import _fast, _manager
from test_tool_permission import _low_fidelity_event
from test_trust_yolo_rule_table import (
    CHMOD,
    CHMOD_KEY,
    EC2_ONE,
    S3_ONE,
    TEARDOWN,
    TEARDOWN_KEY,
    shell,
)
from test_trust_yolo_rule_table_children import (  # noqa: F401 - fixtures
    _an_owner_alone,
    both_modes,
    fire,
    run_under,
)

from kiro_crew.dashboard import deny_override
from kiro_crew.dashboard.deny_override import (
    DENY_OVERRIDE_META_KEY,
    DENY_OVERRIDE_SESSION,
    RUN_TAKES_MODE,
    SPAWN_DASHBOARD_STATE,
    SPAWN_FOLLOWS_CHAT_MODE,
)
from kiro_crew.dashboard.handlers import browser_card_ask
from kiro_crew.dashboard.interaction_coordinator import ApprovalCoordinator
from kiro_crew.dashboard.session_approvals import CARD_META_KEY, kinds_of
from kiro_crew.execution_context import execution_for_store
from kiro_crew.messaging import owner_grants
from kiro_crew.subagent import SubagentInfo
from kiro_crew.testing.wait import async_wait_until, await_until
from kiro_crew.tool_permission import Ask, Settled, settle

pytestmark = harness.pytestmark

CHAT, CRON, _ROUTED = harness.CHAT, harness.CRON, harness._ROUTED


async def _call(run: harness.Run, event: Any, *answers: str) -> Settled:
    """Settle *event* for *run*, answering its cards with *answers* in turn."""
    ask = Ask(event, harness._Wire(run.log), f"subagent:{run.info.id}")
    task = asyncio.ensure_future(settle(ask, run.policy))
    pending = run.state._pending_approvals
    for answer in answers:
        await async_wait_until(
            lambda: task.done() or bool(pending),
            describe=lambda: f"{event.title!r} neither settled nor asked",
        )
        (approval,) = pending
        run.cards.append(dict(pending[approval]))
        if not ApprovalCoordinator.resolve_state_override(run.state, approval, answer):
            run.state.resolve_state_approval(approval, answer == "approved")
        await async_wait_until(
            lambda: approval not in pending, describe=lambda: "the answered card is still open"
        )
    settled = await await_until(task, what="the call being settled")
    run.waived = ask.deny_waivers
    return settled


# ── One command, several asks ──


@pytest.fixture
def two_rules(run_under):  # noqa: F811
    """Build a run under the chat whose gate names :data:`CHMOD`'s rule, then
    :data:`TEARDOWN`'s, of another kind."""

    def _build(mode: str) -> harness.Run:
        hooks = _scripted_gate([CHMOD_KEY, TEARDOWN_KEY]).hooks
        return run_under(CHAT, mode, gate=lambda ev, **kw: hooks.on_tool_call(ev.title, **kw))

    return _build


@pytest.mark.parametrize("second", [DENY_OVERRIDE_SESSION, "rejected"])
@pytest.mark.asyncio
async def test_under_trust_a_rule_of_another_kind_gets_its_own_card(two_rules, second):
    """The first yes is kept as the second card is drawn, as on the chat's own card, so a
    retry asks for the second rule alone."""
    run = two_rules("trust")
    command = f"{CHMOD} && {TEARDOWN}"
    settled = await _call(run, shell(1, command, **_ROUTED), DENY_OVERRIDE_SESSION, second)
    yes = second != "rejected"
    assert [card[DENY_OVERRIDE_META_KEY] for card in run.cards] == [CHMOD_KEY, TEARDOWN_KEY]
    assert settled.approved is yes
    assert kinds_of(run.slot) == {"deny:permissions"} | ({"deny:cloud"} if yes else set())
    assert run.slot._deny_waivers == {CHMOD_KEY} | ({TEARDOWN_KEY} if yes else set())
    if yes:
        assert run.waived == {CHMOD_KEY, TEARDOWN_KEY}
    retry = await _call(
        run, shell(2, command, **_ROUTED), *(() if yes else (DENY_OVERRIDE_SESSION,))
    )
    assert retry.approved
    assert [card[DENY_OVERRIDE_META_KEY] for card in run.cards[2:]] == (
        [] if yes else [TEARDOWN_KEY]
    )


@pytest.mark.asyncio
async def test_on_no_mode_a_second_rule_still_refuses_the_command(two_rules):
    run = two_rules("normal")
    settled = await _call(run, shell(1, f"{CHMOD} && {TEARDOWN}", **_ROUTED), DENY_OVERRIDE_SESSION)
    assert settled.rung == "hook_deny" and not settled.approved
    assert [card[DENY_OVERRIDE_META_KEY] for card in run.cards] == [CHMOD_KEY]
    assert run.slot._deny_waivers == set() and kinds_of(run.slot) == frozenset()


@pytest.mark.asyncio
async def test_a_steer_from_outside_between_two_cards_keeps_and_grants_nothing(
    two_rules, monkeypatch
):
    """The first yes is read again before it is kept, and the run has stopped following."""
    run = two_rules("trust")
    judge = run.policy.gate.judge
    seen: list[int] = []

    def _judge(ask: Ask) -> Any:
        seen.append(1)
        if len(seen) == 2:
            run.info._deny_follows_chat_mode = False
        return judge(ask)

    monkeypatch.setattr(run.policy.gate, "judge", _judge)
    settled = await _call(run, shell(1, f"{CHMOD} && {TEARDOWN}", **_ROUTED), DENY_OVERRIDE_SESSION)
    assert not settled.approved and len(run.cards) == 1
    assert run.slot._deny_waivers == set() and kinds_of(run.slot) == frozenset()


@pytest.mark.asyncio
async def test_a_yes_to_a_cloud_rule_covers_its_own_service_and_no_other(run_under):  # noqa: F811
    """The rules' kind is ``cloud`` for every service, and a dangerous command of a service
    nobody allowed still asks once. The one card answered for both asks about `aws s3`."""
    run = run_under(CHAT, "trust")
    assert (await _call(run, shell(1, S3_ONE, **_ROUTED), DENY_OVERRIDE_SESSION)).approved
    assert kinds_of(run.slot) == {"deny:cloud", "cloud:aws s3"}
    assert (await _call(run, shell(2, S3_ONE, **_ROUTED))).approved

    refused = await _call(run, shell(3, EC2_ONE, **_ROUTED), "rejected")
    assert not refused.approved and refused.by == "person"
    assert run.cards[1][CARD_META_KEY] == "aws ec2"
    assert (await _call(run, shell(4, EC2_ONE, **_ROUTED), "approved")).approved
    assert (await _call(run, shell(5, EC2_ONE, **_ROUTED))).approved
    assert len(run.cards) == 3
    assert kinds_of(run.slot) == {"deny:cloud", "cloud:aws s3", "cloud:aws ec2"}


@pytest.mark.parametrize(("mode", "answered_by"), [("trust", "session"), ("yolo", "yolo")])
@pytest.mark.asyncio
async def test_the_audit_row_names_what_passed_the_rule(run_under, mode, answered_by):  # noqa: F811
    run = run_under(CHAT, mode)
    run.slot._session_approvals = {"deny:permissions"}
    assert (await _call(run, shell(1, CHMOD, **_ROUTED))).approved
    (row,) = [entry[1] for entry in run.log if entry[0] == "row"]
    assert row["metadata"]["answered_by"] == answered_by


# ── A run an outside turn started ──


@both_modes
@pytest.mark.asyncio
async def test_a_request_with_no_context_of_an_outside_run_asks(run_under, mode):  # noqa: F811
    run = run_under(CHAT, mode, follows=False)
    settled = await _call(run, _low_fidelity_event(identity_verified=False), "rejected")
    assert not settled.approved and len(run.cards) == 1


@pytest.mark.parametrize("follows", [True, False])
@pytest.mark.asyncio
async def test_a_chats_own_yolo_answers_only_for_a_run_that_follows_it(
    run_under, monkeypatch, follows  # noqa: F811
):
    """The chat is idle and holds its own YOLO: a run a teammate's, an app's or a channel's
    turn started asks for its calls, and before it starts at all."""
    monkeypatch.setattr(
        "kiro_crew.dashboard.effective_mode.chat_yolo_reaches", lambda _slot, **_kw: True
    )
    run = run_under(CHAT, "normal", follows=follows)
    settled = await _call(run, shell(1, "ls", **_ROUTED), *(() if follows else ("rejected",)))
    assert settled.approved is follows

    told: list[bool] = []

    async def _decline(_request_id: str, _what: str, _parent: str) -> bool:
        told.append(RUN_TAKES_MODE.get())
        return False

    manager = run.state.subagents
    manager._on_spawn_approval = _decline
    await manager._spawn_with_approval(run.info)
    assert told == [follows]


# ── A run an app started, and a job an app made ──


@pytest.mark.parametrize("root", ["", CHAT])
@both_modes
@pytest.mark.asyncio
async def test_no_mode_answers_for_a_run_an_app_started(run_under, root, mode):  # noqa: F811
    run = run_under(root, mode)
    run.info.app = "made-up"
    for op in sorted(browser_card_ask.OPS):
        assert browser_card_ask.trusts_all_tools(run.state, "subagent:a1", op) is False
    refused = await _call(run, shell(1, CHMOD, **_ROUTED))
    assert refused.rung == "hook_deny" and not refused.approved
    asked = await _call(run, _low_fidelity_event(identity_verified=False), "rejected")
    assert not asked.approved and len(run.cards) == 1


@pytest.mark.parametrize("root", [harness.CHAT, harness.CRON])
@both_modes
@pytest.mark.asyncio
async def test_no_mode_answers_for_a_run_a_non_owners_channel_turn_reached(
    run_under, root, mode  # noqa: F811
):
    """A steer from such a turn marks a running run, so its next call asks the owner."""
    run = run_under(root, mode)
    owner_grants.withhold_run(run.info)
    for op in sorted(browser_card_ask.OPS):
        assert browser_card_ask.trusts_all_tools(run.state, "subagent:a1", op) is False
    refused = await _call(run, shell(1, CHMOD, **_ROUTED))
    assert refused.rung == "hook_deny" and not refused.approved
    run.info._auto_rests_on_owner_grant = True
    asked = await _call(run, _low_fidelity_event(identity_verified=False), "rejected")
    assert not asked.approved and len(run.cards) == 1


def _by_an_app(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every job the harness fires from here on is one an app made."""
    monkeypatch.setattr(harness, "_job", functools.partial(harness._job, created_by="app:made-up"))
    # An app's job names one of the app's own agents; which one is not what is read here.
    monkeypatch.setattr("kiro_crew.slack.gateway._app_job_lacks_agent", lambda *_a: False)


@pytest.mark.parametrize("steps", [(), ("kirocrew", "kirocrew-lite")], ids=["single", "sequence"])
@both_modes
@pytest.mark.asyncio
async def test_a_job_an_app_made_runs_its_browser_scripts_like_any_job(
    fire, tmp_path, monkeypatch, mode, steps  # noqa: F811
):
    _by_an_app(monkeypatch)
    state, _client = _make_state(tmp_path)
    during: list[bool] = []
    sessions: list[str] = []

    def _browser_card() -> None:
        during.append(browser_card_ask.trusts_all_tools(state, sessions[-1], "js"))

    await fire(mode, _browser_card, steps=steps, sessions=sessions)
    assert during == [True] * max(1, len(steps))


@both_modes
@harness.posix_only
@pytest.mark.asyncio
@pytest.mark.usefixtures("temp_data_home", "fake_aws")
async def test_a_first_aws_use_in_a_job_an_app_made_asks_nobody(
    fire, monkeypatch, mode  # noqa: F811
):
    _by_an_app(monkeypatch)
    event = event_from_wire()
    run = await fire(mode, harness._cron_shell(1, "ls"), event)
    assert set(run.provider.approved) == {"req-1", str(event.request_id)}


@pytest.mark.asyncio
async def test_a_job_an_app_made_passes_an_unlocked_rule_under_yolo(
    fire, monkeypatch  # noqa: F811
):
    _by_an_app(monkeypatch)
    run = await fire("yolo", harness._cron_shell(1, CHMOD))
    assert list(run.provider.approved) == ["req-1"]


# ── A run that is continued, followed up or retried ──


@pytest.fixture
def started() -> dict[str, Any]:
    """A manager double whose every start records whether it follows the chat's mode."""
    seen: dict[str, Any] = {}

    def _start(*_args: Any, **_kwargs: Any) -> Any:
        seen["follows"] = SPAWN_FOLLOWS_CHAT_MODE.get()
        seen["state"] = SPAWN_DASHBOARD_STATE.get()
        return routes._info(id="new-run")

    mgr = routes._mgr()
    mgr.continue_conversation.side_effect = mgr.spawn.side_effect = _start
    mgr.recorded_cwd.return_value = ""
    mgr.claim_retry.return_value = ""
    seen["mgr"] = mgr
    return seen


@pytest.fixture
def asking_turn(monkeypatch):
    """Set whether the turn of each session in *follows* follows its chat's mode."""

    def _set(**follows: bool) -> None:
        monkeypatch.setattr(
            deny_override,
            "spawned_child_follows_chat_mode",
            lambda _state, session: follows.get(session.rpartition(":")[2], False),
        )

    return _set


@pytest.mark.parametrize(
    ("caller", "internal", "follows"),
    [
        ("dashboard:owner", True, True),
        # A teammate's, an app's or a channel's turn, or a cron job.
        ("dashboard:outside", True, False),
        # A header alone proves nothing, and one chat asks for nothing in another's name.
        ("dashboard:owner", False, False),
        ("dashboard:other-owner", True, False),
    ],
)
def test_a_continued_run_follows_the_chat_when_the_asking_turn_does(
    started, asking_turn, caller, internal, follows
):
    asking_turn(owner=True, **{"other-owner": True})
    parent = "dashboard:owner" if caller == "dashboard:other-owner" else caller
    state = routes._state(subagents=started["mgr"])
    request = routes._Req(
        state,
        {"task": "go on", "parent_session": parent},
        match_info={"agent_id": "conv-1"},
        extra={"internal_auth": internal},
    )
    request.headers["X-Session-Key"] = caller
    with (
        patch(
            "kiro_crew.dashboard.handlers._shared.resolve_session_memory_mode",
            AsyncMock(return_value="persistent"),
        ),
        patch.object(routes.mod, "_spawn_scope_refusal", AsyncMock(return_value=None)),
        patch(
            "kiro_crew.dashboard.handlers._shared.require_owner_for_dashboard_caller",
            AsyncMock(return_value=None),
        ),
    ):
        response = routes._run(routes.mod.api_spawn_continue, request)
    assert response.status == 200, response.body
    assert started["follows"] is follows
    assert started["state"] is state


@pytest.mark.parametrize(
    ("failed_run_followed", "asker", "follows"),
    [
        (True, "owner", True),
        # The task is what an outside turn asked for, whoever asks for it again.
        (False, "owner", False),
        (True, "outside_turn", False),
    ],
)
def test_a_retried_run_follows_as_the_failed_one_did_when_the_owner_asks(
    started, asking_turn, monkeypatch, failed_run_followed, asker, follows
):
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_host_owner_dashboard_request",
        lambda _request: True,
    )
    asking_turn()
    started["mgr"].get.return_value = routes._info(
        done=True,
        outcome="failed",
        _raw_task="do it",
        _deny_follows_chat_mode=failed_run_followed,
        execution_context=execution_for_store(""),
    )
    request = routes._Req(
        routes._state(subagents=started["mgr"]),
        {},
        match_info={"agent_id": "a1"},
        extra={"internal_auth": asker == "outside_turn"},
    )
    request.headers["X-Session-Key"] = CHAT if asker == "outside_turn" else ""
    with patch.object(routes.mod, "internal_memory_scope", AsyncMock(return_value=(None, None))):
        response = routes._run(routes.mod.api_spawn_retry, request)
    assert response.status == 200, response.body
    assert started["follows"] is follows


@pytest.mark.parametrize(
    ("askers", "follows"),
    [(["owner"], True), (["outside"], False), (["owner", "outside"], False)],
)
@pytest.mark.asyncio
async def test_a_follow_up_follows_the_chat_when_every_asker_does(
    monkeypatch, asking_turn, askers, follows
):
    """Several queued messages run as one continuation, so one from outside ends it for all.
    Neither the run's own flag nor what its chat does later changes who asked."""
    from kiro_crew.dashboard.messaging_api.run_control import api_spawn_steer

    asking_turn(owner=True)
    mgr = _manager()
    _fast(mgr, monkeypatch)
    info = SubagentInfo(id="r1", task="t", parent_session_key=CHAT)
    info._deny_follows_chat_mode = not follows
    mgr._agents["r1"] = info
    state = SimpleNamespace(subagents=mgr)
    seen: list[tuple[bool, Any]] = []

    async def _continue(_conversation: str, task: str, **_kw: Any) -> SubagentInfo:
        seen.append((SPAWN_FOLLOWS_CHAT_MODE.get(), SPAWN_DASHBOARD_STATE.get()))
        return SubagentInfo(id="child", task=task)

    monkeypatch.setattr(mgr, "continue_conversation_async", _continue)
    for asker in askers:
        request = MagicMock()
        request.app = {"state": state}
        request.match_info = {"agent_id": "r1"}
        request.headers = {"X-Session-Key": f"dashboard:{asker}"}
        request.get = {"internal_auth": True}.get
        request.json = AsyncMock(return_value={"message": "and then", "mode": "follow_up"})
        assert (await api_spawn_steer(request)).status == 200
    watcher = mgr._followup_watchers["r1"]
    info.done = True
    await await_until(watcher, what="the follow-up being dispatched")
    assert seen == [(follows, state)]


@pytest.mark.parametrize("run_follows", [True, False])
def test_the_owners_own_dashboard_keeps_what_the_run_has(monkeypatch, run_follows):
    owner = MagicMock()
    owner.get = {}.get
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_host_owner_dashboard_request",
        lambda _request: True,
    )
    monkeypatch.setattr(
        "kiro_crew.dashboard.instance_pane_marker.relayed_by_pane", lambda _request: False
    )
    asked = deny_override.asked_work_follows(owner, None, run_follows=run_follows)
    assert asked is run_follows
