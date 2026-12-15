"""A dashboard auto-approve the batch write guard refused records its SEL row
under the guard's own outcome, not the transport floor's.

``approve_tool`` answers both a security-floor refusal and a batch-guard refusal
with ``False``; the dashboard consumer tells them apart with ``take_batch_refusal``
so its own audit row says which refused. The batch_guard helper is pinned directly
in ``test_batch_write_guard.py``; these tests pin the dashboard consumer end to end.
On a backend with no refusal steer (claude) the consumer also hands the guard's
reason to the refusal recovery, as it does a host refusal.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from dashboard_approval_helpers import (
    _complete_event,
    _context_builder,
    _make_slot,
    _make_state,
    _permission_event,
    _set_stream,
)

from kiro_crew.dashboard.chat import _run_chat

#: The guard's public SEL outcome and mechanism, as literals so this file binds no
#: kiro_crew.acp name; the strings are pinned against the batch_guard constants in
#: test_batch_write_guard.py.
_BATCH_GUARD_OUTCOME = "rejected_batch_guard"
_BATCH_GUARD_MECHANISM = "batch_write_guard"


def _dashboard_rows(mock_sel: MagicMock, request_id: object) -> list[dict]:
    return [
        c.kwargs
        for c in mock_sel.return_value.log_tool_invocation.call_args_list
        if c.kwargs.get("source") == "dashboard" and c.kwargs.get("request_id") == request_id
    ]


@pytest.mark.asyncio
async def test_trust_auto_approve_refused_by_the_guard_is_labelled_batch_guard(tmp_path):
    state, client = _make_state(tmp_path, context_builder=_context_builder())
    slot = _make_slot(trust=True)
    evt = _permission_event()
    _set_stream(client, [evt, _complete_event()])
    # The transport answered the auto-approve with False: the batch guard refused
    # it (its reason is kept on the transport), not the floor.
    client.approve_tool = AsyncMock(return_value=False)
    client.take_batch_refusal = MagicMock(return_value="Blocked by the batch guard: ...")

    with patch("kiro_crew.dashboard.chat_runner.sel") as mock_sel:
        mock_sel.return_value = MagicMock()
        await _run_chat(state, slot, "hello")
        rows = _dashboard_rows(mock_sel, evt.request_id)

    assert rows, "the refused auto-approve wrote no dashboard SEL row"
    assert rows[-1]["outcome"] == _BATCH_GUARD_OUTCOME
    assert rows[-1]["outcome"] != "rejected_transport_floor"
    assert rows[-1].get("metadata", {}).get("mechanism") == _BATCH_GUARD_MECHANISM


@pytest.mark.asyncio
async def test_trust_auto_approve_refused_by_the_floor_stays_transport_floor(tmp_path):
    state, client = _make_state(tmp_path, context_builder=_context_builder())
    slot = _make_slot(trust=True)
    evt = _permission_event()
    _set_stream(client, [evt, _complete_event()])
    # The floor refused: no batch-guard reason is kept for the request.
    client.approve_tool = AsyncMock(return_value=False)
    client.take_batch_refusal = MagicMock(return_value=None)

    with patch("kiro_crew.dashboard.chat_runner.sel") as mock_sel:
        mock_sel.return_value = MagicMock()
        await _run_chat(state, slot, "hello")
        rows = _dashboard_rows(mock_sel, evt.request_id)

    assert rows, "the refused auto-approve wrote no dashboard SEL row"
    assert rows[-1]["outcome"] == "rejected_transport_floor"
    assert "metadata" not in rows[-1] or not rows[-1]["metadata"]


#: The guard's reason as ``batch_guard`` words it for a write citing a value no
#: call of its batch had returned.
_GUARD_REASON = (
    "Blocked by the batch guard: this write-class call cites `1f69e7c13c1b`, which no "
    "call had returned when it was sent, and it was issued in the same parallel tool "
    "batch as 1 call(s), 1 of them able to return such values. Nothing ran. Wait for "
    "those calls to return, check their output, then send this call again on its own "
    "in your next step."
)


async def _guard_refused_turn(tmp_path, *, steer: bool):
    """A turn whose auto-approved call the batch guard refused, on a backend with or
    without a refusal steer. Returns the slot and every prompt the backend was sent."""
    from dashboard_approval_helpers import _async_iter, _patch_stats

    from kiro_crew.providers.base import EVENT_TEXT_CHUNK, LLMEvent

    builder = _context_builder()
    # The turn's own text reaches the backend, so the recovery prompt can be read.
    builder.build_message.side_effect = lambda text, *a, **kw: (text, None)
    state, client = _make_state(tmp_path, context_builder=builder)
    slot = _make_slot(trust=True)
    client.context_usage_pct = MagicMock(return_value=0.0)
    client._client = client
    client.last_prompt_stats = None
    client.supports_refusal_steer = steer
    client.approve_tool = AsyncMock(return_value=False)
    reasons = iter([_GUARD_REASON])
    client.take_batch_refusal = MagicMock(side_effect=lambda _rid: next(reasons, None))
    prompts: list[str] = []

    def _stream(message, *a, **kw):
        prompts.append(str(message))
        if len(prompts) == 1:
            return _async_iter([_permission_event(), _complete_event()])
        return _async_iter([LLMEvent(kind=EVENT_TEXT_CHUNK, text="done"), _complete_event()])

    client.stream = MagicMock(side_effect=_stream)
    with patch("kiro_crew.dashboard.chat_runner.sel") as mock_sel, _patch_stats():
        mock_sel.return_value = MagicMock()
        await _run_chat(state, slot, "update the stylesheet")
        for _ in range(4):
            task = slot.task
            if task is None or task.done():
                break
            await task
    return slot, prompts


def _guard_rows(slot) -> list[str]:
    return [
        m.get("content", "")
        for m in slot.messages
        if m.get("role") == "tool" and "Blocked by the batch guard" in m.get("content", "")
    ]


@pytest.mark.asyncio
async def test_a_guard_refusal_reaches_a_model_with_no_refusal_steer(tmp_path):
    # Claude has no refusal steer: its model read a user's refusal, so the refusal
    # recovery carries the guard's reason and the cause's own advice.
    from kiro_crew.dashboard.state import REFUSAL_RECOVERY_PREFIX

    slot, prompts = await _guard_refused_turn(tmp_path, steer=False)

    assert len(prompts) == 2, prompts
    assert prompts[1].startswith(REFUSAL_RECOVERY_PREFIX)
    assert "1f69e7c13c1b" in prompts[1]
    assert "NOT a user action" in prompts[1]
    assert "Blocked by the batch guard" in prompts[1]
    assert "re-issue this call by itself in your next step" in prompts[1]
    assert len(_guard_rows(slot)) == 1


@pytest.mark.asyncio
async def test_a_guard_refusal_a_steer_delivered_is_not_handed_over_again(tmp_path):
    # Kiro and KAS: the guard steered its notice into the turn, as before.
    from kiro_crew.dashboard.state import REFUSAL_RECOVERY_PREFIX

    slot, prompts = await _guard_refused_turn(tmp_path, steer=True)

    assert not any(p.startswith(REFUSAL_RECOVERY_PREFIX) for p in prompts), prompts
    assert _guard_rows(slot) == []


@pytest.mark.parametrize(
    "child, handed_over",
    [({}, True), ({"sub_session_id": "child-1"}, False), ({"native_child_call": True}, False)],
    ids=["lead", "sub_session", "native_child"],
)
def test_a_sub_agents_guard_refusal_is_not_handed_to_the_lead(child, handed_over):
    # A sub-agent's call is not the lead's to send again; its row is still written.
    # The turn owners run on the runner's globals, so the patch goes there.
    from kiro_crew.dashboard import chat_runner

    event = _permission_event()
    for name, value in child.items():
        setattr(event, name, value)
    client = MagicMock(supports_refusal_steer=False)
    client.take_batch_refusal = MagicMock(return_value=_GUARD_REASON)
    turn = MagicMock(client=client, session_key="chat-1")
    turn.slot.agent = "kirocrew"
    turn.slot._refusal_recovery_depth = 0
    sel = MagicMock()
    with patch.object(chat_runner, "_take_over_refusal") as take_over:
        chat_runner._audit_approve_refused(turn, sel, event)

    row = sel.return_value.log_tool_invocation.call_args.kwargs
    assert row["outcome"] == _BATCH_GUARD_OUTCOME
    assert row["metadata"]["mechanism"] == _BATCH_GUARD_MECHANISM
    assert take_over.call_count == (1 if handed_over else 0)
