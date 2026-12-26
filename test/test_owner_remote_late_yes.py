"""A yes the remote owner credential gave, not used yet, does not outlive the credential.

A background run declines a call whose card is not answered soon and goes on; the yes
given later is kept for the same call made again. A revoke, a pause or a renewal
between the two leaves that yes unused.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from test_background_approval_routing import _make_gateway
from test_crew_api_approvals import _native
from test_crew_api_owner_remote import (  # noqa: F401 -- fixtures
    APPROVAL,
    AS_REMOTE,
    CREDENTIAL,
    client,
    held,
)
from test_deferred_approvals import _AFTER, _DONE, _answered, _ask, _click
from turn_harness import Do, TurnScript, Wait, run_turn

from kiro_crew.dashboard import deferred_approvals
from kiro_crew.late_approvals import ApprovalDeferred, LateApprovals
from kiro_crew.llm_helpers import LLMEvent
from kiro_crew.testing.wait import async_wait_until

_WAYS = ("kept", "revoked", "renewed")


def _call(tool_call_id: str) -> LLMEvent:
    command = "make deploy"
    return LLMEvent(
        kind="permission_request",
        request_id=f"spawn:{tool_call_id}",
        title=f"Running: {command}",
        tool_call_id=tool_call_id,
        tool_name="execute_bash",
        is_shell=True,
        shell_classified=True,
        raw_params_trusted=True,
        child_calls_marked=True,
        raw_tool_params={"command": command},
        tool_input=command,
    )


def _end(state: Any, how: str) -> None:
    if how == "revoked":
        state.stopped.add(CREDENTIAL.grant_id)
    elif how == "renewed":
        state.renewals += 1


@pytest.mark.asyncio
@pytest.mark.parametrize("how", _WAYS)
async def test_a_late_yes_to_a_runs_card(client, held, monkeypatch, how) -> None:  # noqa: F811
    monkeypatch.setattr(
        deferred_approvals, "APPROVAL_FOREGROUND_SECS", 0.01
    )  # flake-ok: nobody answers the card first
    gateway = _make_gateway()
    gateway.dashboard_state = client.state
    gateway._dashboard_client_attached = lambda: True
    approve = gateway._interactive_approval(
        "subagent", slot_resolver=lambda _request_id: "", raise_when_unreachable=True
    )
    late = LateApprovals(waiting=lambda _waits: None, authority=lambda: "")

    def ask(tool_call_id: str) -> Any:
        event = _call(tool_call_id)
        return late.ask(event, None, "card", lambda: approve(event), bool)

    with pytest.raises(ApprovalDeferred):
        await ask("t1")
    await async_wait_until(
        lambda: bool(client.state._pending_approvals), describe=lambda: "no card was drawn"
    )
    (waiting,) = (await (await client.get(APPROVAL, headers=AS_REMOTE)).json())["data"]
    answered = await client.post(
        f"{APPROVAL}/{waiting['id']}/decision", json={"decision": "allow"}, headers=AS_REMOTE
    )
    assert answered.status == 200, await answered.text()
    assert await late.next_prompt() is not None
    _end(held, how)
    try:
        if how == "kept":
            assert await ask("t2")
        else:
            with pytest.raises(ApprovalDeferred):
                await ask("t2")
    finally:
        late.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("how", _WAYS)
async def test_a_late_yes_to_a_chats_card(client, held, how) -> None:  # noqa: F811
    from kiro_crew.dashboard import crew_api_owner_remote
    from kiro_crew.dashboard import local_authorization as la
    from kiro_crew.dashboard.chat_turn.approval_defer import _answer_kept

    future: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    holds = crew_api_owner_remote.yes_holds(CREDENTIAL, la.gateway_local_authorization())
    deferred_approvals.yes_holds_while(future, holds)
    answer = _answer_kept({}, future, "approved", allowed=True)
    slot = SimpleNamespace(key="chat", _late_answers={"key": answer})
    _end(held, how)
    await deferred_approvals.drop_lapsed_answer(slot, "key")
    taken = deferred_approvals.take_late_answer(slot, "key")
    assert taken is (answer if how == "kept" else None)


@pytest.mark.asyncio
@pytest.mark.parametrize("lapsed", [False, True], ids=["kept", "lapsed"])
async def test_a_chat_turn_asks_again_once_the_yes_lapsed(lapsed) -> None:
    works = [True]

    def held_to(ctx: Any) -> None:
        future = ctx.slot._approval_futures["req-1"]
        deferred_approvals.yes_holds_while(future, lambda: works[0])

    record = await run_turn(
        TurnScript(
            events=[
                Do(lambda ctx: setattr(ctx.slot, "_acp_client", ctx.provider)),
                _ask(),
                _AFTER,
                Wait(60),
                Do(held_to),
                _click(),
                Wait(1),
                Do(lambda _ctx: works.__setitem__(0, not lapsed)),
                _ask("req-2"),
                _DONE,
            ],
            user_row=False,
            run_kwargs={"_directive_user_origin": True, "_directive_owner_origin": True},
        )
    )
    approved = [rid for rid, _ in _answered(record, "approve_tool")]
    assert approved == ([] if lapsed else ["req-2"])


@pytest.mark.asyncio
async def test_its_yes_to_a_chats_card_is_held_to_the_grant(client, held) -> None:  # noqa: F811
    future = _native(client.state, "rid")
    (waiting,) = (await (await client.get(APPROVAL, headers=AS_REMOTE)).json())["data"]
    path = f"{APPROVAL}/{waiting['id']}/decision"
    answered = await client.post(path, json={"decision": "allow"}, headers=AS_REMOTE)
    assert answered.status == 200, await answered.text()
    holds = deferred_approvals.holds_of(future)
    assert holds is not None and holds()
    _end(held, "revoked")
    assert not holds()
