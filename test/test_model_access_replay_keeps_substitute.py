"""The model-access swap's own replay runs on the substitute it announced.

A KAS chat on a model the account is not served (no served list, so the
backend's own token marks the refusal ``unentitled``) fails its first prompt;
``_on_acp_model_access`` moves the session to ``auto``, posts "running on
'auto' instead" and requeues the message. The start-of-turn throttle restore
probe must not move that replay back onto the refused model: it would send
the same prompt to the model that just refused it. A person's message then
ends on the entitlement error the notice said was handled, and an owed
sub-agent completion (requeued as a completion, which re-arms the one-shot)
swaps, is restored and fails again with no bound.

Counts the ``set_model`` calls and the prompts per model; no clock. The
stream gives up after ``_PROMPT_CAP`` prompts so the unbounded case ends.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state

from kiro_crew.acp.client import AcpError
from kiro_crew.dashboard.chat import _run_chat
from kiro_crew.testing.wait import finished

_REFUSED = "model-the-account-lost"
#: Fail-safe for the unbounded case: the stream ends the episode with an
#: unrelated terminal error after this many prompts.
_PROMPT_CAP = 8


def _make_state_for_run_chat(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.context_builder = None
    state.consolidator = None
    state._hook_store = None
    state._yolo = False
    return state


def _kas_unentitled(model: str) -> AcpError:
    """The refusal as ``_raise_acp_error`` tags it on KAS (no served list)."""
    exc = AcpError(
        f"The model '{model}' is not available on your account. Retrying will not help.",
        transient=False,
    )
    exc.rejected_model = model
    exc.advertised = []
    exc.unentitled = True
    return exc


def _kas_like_client(prompts_on: list[str]):
    """A session whose ``set_model`` lands any id (KAS takes any id on its
    ``model`` option when the select is not known) and whose prompts fail
    while it serves the refused model."""
    from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

    client = AsyncMock()
    client.context_usage_pct = MagicMock(return_value=10.0)
    client.served_model = _REFUSED
    client._explicit_pick_epoch = 0
    client.client = None

    def _apply(mid: str) -> None:
        client.served_model = mid

    client.set_model = AsyncMock(side_effect=_apply)

    async def _stream(msg):
        prompts_on.append(client.served_model)
        if len(prompts_on) > _PROMPT_CAP:
            raise AcpError("test prompt cap reached", transient=False)
        if client.served_model == _REFUSED:
            raise _kas_unentitled(_REFUSED)
        for ev in (
            LLMEvent(kind=EVENT_TEXT_CHUNK, text="answered on the substitute"),
            LLMEvent(kind=EVENT_COMPLETE),
        ):
            yield ev

    client.stream = _stream
    client.stream_command = _stream
    return client


async def _run_episode(tmp_path, monkeypatch, message="first message", **run_kwargs):
    state = _make_state_for_run_chat(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("s1")
    prompts_on: list[str] = []
    client = _kas_like_client(prompts_on)
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
    await _run_chat(state, slot, message, **run_kwargs)
    # The replay is dispatched as the slot's next task; run each queued turn to
    # its end (bounded: the stream's prompt cap ends a loop).
    assert slot.task is not None, "the model-access swap queued no replay"
    for _ in range(2 * _PROMPT_CAP + 2):
        task = slot.task
        if task is None or task.done():
            break
        await finished(task, "the queued replay turn")
    return slot, client, prompts_on


@pytest.mark.asyncio
async def test_replay_is_not_moved_back_onto_the_refused_model(tmp_path, monkeypatch):
    slot, client, prompts_on = await _run_episode(tmp_path, monkeypatch)
    # One switch in the whole episode: onto the substitute. A second one back to
    # the refused id is the restore probe undoing the swap before its replay.
    assert [c.args[0] for c in client.set_model.await_args_list] == ["auto"]
    # Two prompts: the refused one, then the replay on the substitute.
    assert prompts_on == [_REFUSED, "auto"]


@pytest.mark.asyncio
async def test_replay_answers_instead_of_ending_on_the_entitlement_error(tmp_path, monkeypatch):
    slot, _client, _prompts_on = await _run_episode(tmp_path, monkeypatch)
    errors = [m for m in slot.messages if m.get("role") == "error"]
    assert errors == [], [m.get("content") for m in errors]
    replies = [
        m
        for m in slot.messages
        if m.get("role") == "assistant" and "answered on the substitute" in m.get("content", "")
    ]
    assert len(replies) == 1, [(m.get("role"), m.get("content")) for m in slot.messages]
    # The sticky record still names the substitute: the next genuine turn's
    # probe is what tries the refused model again.
    assert slot._active_fallback_model == "auto"
    assert slot._fallback_primary_model == _REFUSED


@pytest.mark.asyncio
async def test_the_next_genuine_turn_still_probes_the_refused_model(tmp_path, monkeypatch):
    """The skip covers the swap's own replay only: a recovered entitlement is
    still found by the next message's restore probe."""
    state = _make_state_for_run_chat(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("s1")
    prompts_on: list[str] = []
    client = _kas_like_client(prompts_on)
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
    for message in ("first message", "second message"):
        await _run_chat(state, slot, message)
        for _ in range(2 * _PROMPT_CAP + 2):
            task = slot.task
            if task is None or task.done():
                break
            await finished(task, "the queued replay turn")
    # First message: swap to auto, replay on auto. Second message: the probe
    # tries the refused model again (here still refused), then swaps again.
    assert [c.args[0] for c in client.set_model.await_args_list][:2] == ["auto", _REFUSED]


@pytest.mark.asyncio
async def test_owed_completion_replay_runs_once_on_the_substitute(tmp_path, monkeypatch):
    """A Bot's worker report reaching a chat whose model the account lost."""
    slot, client, prompts_on = await _run_episode(
        tmp_path,
        monkeypatch,
        "[Subagent completion event] the child finished",
        _turn_actor="subagent",
        _on_consumed=MagicMock(),
    )
    # One swap and one replay. A restore on the replay would loop swap ->
    # restore -> refusal until the stream's prompt cap stops it.
    assert [c.args[0] for c in client.set_model.await_args_list] == ["auto"]
    assert prompts_on == [_REFUSED, "auto"]
    notices = [m for m in slot.messages if "cannot use model" in (m.get("content") or "")]
    assert len(notices) == 1, [m.get("content") for m in notices]
    replies = [
        m
        for m in slot.messages
        if m.get("role") == "assistant" and "answered on the substitute" in m.get("content", "")
    ]
    assert len(replies) == 1
