"""A yes the remote owner credential gave, not used yet, does not outlive the credential.

A background run declines a call whose card is not answered soon and goes on; the yes
given later is kept for the same call made again. A revoke, a pause or a renewal
between the two leaves that yes unused.
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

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

from kiro_crew.dashboard import crew_api_owner_remote, deferred_approvals
from kiro_crew.late_approvals import ApprovalDeferred, LateApprovals
from kiro_crew.llm_helpers import LLMEvent
from kiro_crew.testing.wait import async_wait_until

_WAYS = ("kept", "revoked", "renewed")
#: When it ends: before the call is made again, or once the grant's record was read for it.
_WHEN = ("before", "while read")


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


def _once_read(grants: Any, then: Any) -> None:
    """Run *then* right after the thread that reads the record for a kept yes is done with it."""
    loops = threading.get_ident()
    asked = grants.stopped_in_memory.side_effect
    waiting = [then]

    def stopped_in_memory(grant_id: str, renewals: int) -> bool:
        answer = asked(grant_id, renewals)
        if waiting and threading.get_ident() != loops:
            waiting.pop()()
        return answer

    grants.stopped_in_memory.side_effect = stopped_in_memory


def _clock(monkeypatch: pytest.MonkeyPatch, owner: Any, name: str) -> Any:
    """Move *owner*'s clock *name* on by the seconds it is called with."""
    ahead = [0.0]
    real = getattr(owner, name)
    monkeypatch.setattr(owner, name, lambda: real() + ahead[0])
    return lambda secs: ahead.__setitem__(0, secs)


@pytest.mark.asyncio
@pytest.mark.parametrize("when", _WHEN)
@pytest.mark.parametrize("how", (*_WAYS, "grant ended", "yes too old"))
async def test_a_late_yes_to_a_runs_card(
    client, held, monkeypatch, how, when  # noqa: F811
) -> None:
    from kiro_crew import platform_compat
    from kiro_crew.dashboard import local_authorization as la

    grants = la.gateway_local_authorization()
    past_the_yes = _clock(monkeypatch, platform_compat, "deadline_now")

    def end() -> None:
        if how == "grant ended":
            grants._clock.side_effect = lambda: CREDENTIAL.expires_at + 1
        elif how == "yes too old":
            past_the_yes(10 * 365 * 86400.0)
        else:
            _end(held, how)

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
    if when == "before":
        end()
    else:
        _once_read(grants, end)
    try:
        if how == "kept":
            assert await ask("t2")
        else:
            with pytest.raises(ApprovalDeferred):
                await ask("t2")
    finally:
        late.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("when", _WHEN)
@pytest.mark.parametrize("how", _WAYS)
async def test_a_late_yes_to_a_chats_card(client, held, how, when) -> None:  # noqa: F811
    from kiro_crew.dashboard import local_authorization as la
    from kiro_crew.dashboard.chat_turn.approval_defer import _answer_kept

    future: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    holds = crew_api_owner_remote.yes_holds(CREDENTIAL, la.gateway_local_authorization())
    deferred_approvals.yes_holds_while(future, holds)
    answer = _answer_kept({}, future, "approved", allowed=True)
    slot = SimpleNamespace(key="chat", _late_answers={"key": answer})
    if when == "before":
        _end(held, how)
    else:
        _once_read(la.gateway_local_authorization(), lambda: _end(held, how))
    await deferred_approvals.drop_lapsed_answer(slot, "key")
    taken = deferred_approvals.take_late_answer(slot, "key")
    assert taken is (answer if how == "kept" else None)


@pytest.mark.asyncio
@pytest.mark.parametrize("lapses", ["never", *_WHEN])
async def test_a_chat_turn_asks_again_once_the_yes_lapsed(lapses) -> None:
    ended: list[bool] = []
    grants = Mock(spec=["stopped_in_memory", "works_now", "_clock"])
    grants.works_now.side_effect = lambda _grant_id: not ended
    grants.stopped_in_memory.side_effect = lambda _grant_id, _renewals: bool(ended)
    grants._clock.side_effect = lambda: CREDENTIAL.expires_at - 60
    if lapses == "while read":
        _once_read(grants, lambda: ended.append(True))

    def held_to(ctx: Any) -> None:
        future = ctx.slot._approval_futures["req-1"]
        holds = crew_api_owner_remote.yes_holds(CREDENTIAL, grants)
        deferred_approvals.yes_holds_while(future, holds)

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
                Do(lambda _ctx: ended.append(True) if lapses == "before" else None),
                _ask("req-2"),
                _DONE,
            ],
            user_row=False,
            run_kwargs={"_directive_user_origin": True, "_directive_owner_origin": True},
        )
    )
    approved = [rid for rid, _ in _answered(record, "approve_tool")]
    assert approved == (["req-2"] if lapses == "never" else [])


@pytest.mark.asyncio
async def test_its_yes_to_a_chats_card_is_held_to_the_grant(client, held) -> None:  # noqa: F811
    future = _native(client.state, "rid")
    (waiting,) = (await (await client.get(APPROVAL, headers=AS_REMOTE)).json())["data"]
    path = f"{APPROVAL}/{waiting['id']}/decision"
    answered = await client.post(path, json={"decision": "allow"}, headers=AS_REMOTE)
    assert answered.status == 200, await answered.text()
    holds = deferred_approvals.holds_of(future)
    assert holds is not None and holds.on_record() and holds.now()
    _end(held, "revoked")
    assert not holds.on_record() and not holds.now()
