"""The audit row of an approved call says whether a person was asked.

``_resolve_permission`` writes one row for each approval. A person's yes is written as
``approved`` / ``interactive_approved``. A yes given with nobody asked stays
``auto_approved``: a source's auto-approve, the ``--approval`` mode, YOLO, Trust, a mode
turned on while the card waited, the heartbeat's list and a gateway with no prompt at all.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state

import kiro_crew.slack.gateway as gateway_mod
from kiro_crew import late_approvals
from kiro_crew.cron_service.fields import auto_job_approver
from kiro_crew.dashboard.approval_posture import note_mode_answer
from kiro_crew.late_approvals import LateApprovals, note_answered_by_mode
from kiro_crew.llm_helpers import ToolApprovalPolicy, _resolve_permission
from kiro_crew.providers.base import EVENT_PERMISSION_REQUEST, LLMEvent
from kiro_crew.slack.gateway import GatewayOrchestrator
from kiro_crew.slack.handler import _pending_approvals
from kiro_crew.testing.wait import async_wait_until, finished

PERSON = ("approved", "interactive_approved")
NOBODY = ("auto_approved", "")


@pytest.fixture
def rows(monkeypatch) -> list[tuple[str, str]]:
    """``(outcome, reason)`` of every tool row the resolver writes."""
    seen: list[tuple[str, str]] = []
    sel = MagicMock()
    sel.log_tool_invocation.side_effect = lambda **kw: seen.append(
        (kw["outcome"], (kw.get("metadata") or {}).get("reason", ""))
    )
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sel)
    monkeypatch.setattr(gateway_mod, "sel", lambda: MagicMock())
    return seen


def _gateway(state, *, mode=None, sources=()):
    return SimpleNamespace(
        slack=None,
        _owner_id="",
        dashboard_state=state,
        _cfg=SimpleNamespace(hooks={"auto_approve_sources": list(sources)}),
        _approval_mode=mode,
        autonudge_svc=None,
        sessions=None,
    )


def _resolve(approver, *, title="make deploy", late=None) -> asyncio.Task[bool]:
    provider = SimpleNamespace(approve_tool=AsyncMock(), reject_tool=AsyncMock())
    event = LLMEvent(kind=EVENT_PERMISSION_REQUEST, title=title, request_id="r1")
    return asyncio.create_task(
        _resolve_permission(
            provider,
            event,
            ToolApprovalPolicy.HOOK_BASED,
            None,
            on_tool_approval=approver,
            late=late,
        )
    )


async def _card(state) -> str:
    await async_wait_until(lambda: bool(state._approval_futures))
    return next(iter(state._approval_futures))


@pytest.mark.asyncio
async def test_a_persons_yes_on_the_card_is_theirs(tmp_path, rows):
    state = _make_state(tmp_path)
    going = _resolve(GatewayOrchestrator._interactive_approval(_gateway(state), "cron"))
    state.resolve_approval(await _card(state), True)
    assert await finished(going, "the approval") is True
    assert rows == [PERSON]


@pytest.mark.asyncio
async def test_a_persons_yes_on_slack_is_theirs(rows):
    gateway = _gateway(None)
    gateway._owner_id = "U1"
    gateway.slack = SimpleNamespace(
        open_dm=AsyncMock(return_value="D1"),
        post_blocks=AsyncMock(return_value="ts1"),
        update_message=AsyncMock(),
    )
    going = _resolve(GatewayOrchestrator._interactive_approval(gateway, "cron"))
    await async_wait_until(lambda: "D1:ts1" in _pending_approvals)
    _pending_approvals["D1:ts1"].future.set_result("approved")
    assert await finished(going, "the approval") is True
    assert rows == [PERSON]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["yolo", "trust"])
async def test_a_mode_turned_on_while_the_card_waits_is_not_a_person(tmp_path, rows, mode):
    state = _make_state(tmp_path)
    going = _resolve(GatewayOrchestrator._interactive_approval(_gateway(state), "cron"))
    card = await _card(state)
    note_mode_answer(state, card, mode)
    state.resolve_approval(card, True)
    assert await finished(going, "the approval") is True
    assert rows == [NOBODY]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "gateway",
    [{"sources": ["cron"]}, {"mode": "yolo"}, {"mode": "reads"}],
    ids=["auto_approve_sources", "approval_yolo", "approval_reads"],
)
async def test_a_setting_that_answers_alone_is_not_a_person(tmp_path, rows, gateway, monkeypatch):
    monkeypatch.setattr(gateway_mod, "_is_read_only_tool", lambda _title: True)
    state = _make_state(tmp_path)
    approver = GatewayOrchestrator._interactive_approval(_gateway(state, **gateway), "cron")
    assert await finished(_resolve(approver), "the approval") is True
    assert rows == [NOBODY]


@pytest.mark.asyncio
async def test_a_live_yolo_is_not_a_person(tmp_path, rows, monkeypatch):
    monkeypatch.setattr(
        gateway_mod, "safety_override", lambda: SimpleNamespace(is_active=lambda: True)
    )
    approver = GatewayOrchestrator._interactive_approval(_gateway(_make_state(tmp_path)), "cron")
    assert await finished(_resolve(approver), "the approval") is True
    assert rows == [NOBODY]


@pytest.mark.asyncio
async def test_a_trusted_chat_is_not_a_person(tmp_path, rows, monkeypatch):
    monkeypatch.setattr(gateway_mod, "_slot_is_trusted", lambda _slot, **_kw: True)
    state = _make_state(tmp_path)
    state._slots["s1"] = SimpleNamespace(key="s1", _trust=True, _trust_scope="")
    approver = GatewayOrchestrator._interactive_approval(
        _gateway(state), "cron", slot_resolver=lambda _id: "s1"
    )
    assert await finished(_resolve(approver), "the approval") is True
    assert rows == [NOBODY]


@pytest.mark.asyncio
async def test_a_gateway_with_no_prompt_is_not_a_person(rows):
    approver = GatewayOrchestrator._interactive_approval(_gateway(None), "cron")
    assert await finished(_resolve(approver), "the approval") is True
    assert rows == [NOBODY]


@pytest.mark.asyncio
@pytest.mark.parametrize(("holds", "row"), [(True, NOBODY), (False, PERSON)])
async def test_a_job_on_auto_is_not_a_person_until_auto_ends(rows, holds, row):
    async def person(_event) -> bool:
        late_approvals.note_persons_yes()
        return True

    approver = auto_job_approver(person, holds=lambda: holds)
    assert await finished(_resolve(approver), "the approval") is True
    assert rows == [row]


@pytest.mark.asyncio
async def test_the_heartbeats_list_is_not_a_person(rows, monkeypatch):
    monkeypatch.setattr(gateway_mod, "_is_heartbeat_safe_tool", lambda _event: True)
    approver = lambda event: GatewayOrchestrator._heartbeat_approval(  # noqa: E731
        _gateway(None), event
    )
    assert await finished(_resolve(approver), "the approval") is True
    assert rows == [NOBODY]


@pytest.mark.asyncio
@pytest.mark.parametrize(("by_mode", "row"), [(False, PERSON), (True, NOBODY)])
async def test_a_run_that_keeps_its_cards_open_says_it_too(rows, by_mode, row):
    async def approver(_event) -> bool:
        if by_mode:
            note_answered_by_mode()
        late_approvals.note_persons_yes()
        return True

    late = LateApprovals(waiting=lambda _open: None, authority=lambda: "owner")
    assert await finished(_resolve(approver, late=late), "the approval") is True
    assert rows == [row]


@pytest.mark.asyncio
async def test_a_yes_marks_only_the_request_it_answered(rows):
    async def person(_event) -> bool:
        late_approvals.note_persons_yes()
        return True

    async def nobody(_event) -> bool:
        return True

    late_approvals.note_persons_yes()  # outside any wait: does nothing
    assert await finished(_resolve(person), "the first approval") is True
    assert await finished(_resolve(nobody), "the second approval") is True
    assert rows == [PERSON, NOBODY]
