"""A Bot's thread is not sent its session-start blocks again when nothing removed them.

Three turns each hold a conversation that still has them. A resume after idle expiry
runs on a new provider, which adopts the receipts its native session earned, except
the ``[RUNTIME]`` line's. A turn that a steer's grace cancels on a harness that keeps
cancelled turns is landed, so the steer's own turn is warm. A turn that fails before
its first token, on a harness that keeps the conversation across it, leaves the
earlier receipts standing. Each case, and the compaction case that must still
re-send, is pinned here.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
import test_essential_delivery
from test_essential_delivery import HEADER, build, provider, send

from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    EVENT_COMPACTION_STATUS,
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    STOP_REASON_CANCELLED,
    STOP_REASON_END_TURN,
    AcpEvent,
)
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.context_assembly.sections import runtime_refresh_blocks
from kiro_crew.messaging.turn_bracket import rearm_reinjection

# The shared member fixture and the home isolation, bound here so pytest registers them.
env = test_essential_delivery.env
isolated_home = test_essential_delivery.isolated_home

AGENT_PROMPT = "[AGENT SYSTEM PROMPT]"


async def _expired_thread(env, *, compacted: bool = False):
    """A thread that ran a fresh turn and a warm one, then lost its provider to idle expiry."""
    old = provider(env.project)
    await send(old, build(env, old, fresh=True))
    if compacted:
        old.client.events = [
            AcpEvent(kind=EVENT_COMPACTION_STATUS, text="completed"),
            *old.client.events,
        ]
    await send(old, build(env, old))
    # The resume's provider loads the same native session.
    return provider(env.project)


@pytest.mark.asyncio
async def test_a_resume_whose_history_holds_them_carries_no_member_essentials(env):
    resumed = await _expired_thread(env)
    await send(resumed, build(env, resumed, fresh=True, resumed=True, needs_reinjection=False))
    (sent,) = resumed.client.messages
    assert HEADER not in sent
    assert AGENT_PROMPT not in sent
    # The resume anchors still go out: the marker, the re-anchored critical rules and
    # the refreshed date line.
    for anchor in ("[SESSION RESUMED", "[CRITICAL RULES", "[CURRENT DATE] "):
        assert sent.count(anchor) == 1, anchor


@pytest.mark.asyncio
async def test_a_resume_after_a_compaction_still_carries_them(env):
    resumed = await _expired_thread(env)
    await send(resumed, build(env, resumed, fresh=True, resumed=True, needs_reinjection=True))
    (sent,) = resumed.client.messages
    assert sent.count(HEADER) == 1
    assert "[REINJECTED AFTER COMPACTION" in sent


@pytest.mark.asyncio
async def test_a_compaction_the_old_provider_saw_is_not_adopted(env):
    """The mark is the first guard; the kept receipts are dropped by the compaction too."""
    resumed = await _expired_thread(env, compacted=True)
    await send(resumed, build(env, resumed, fresh=True, resumed=True, needs_reinjection=False))
    (sent,) = resumed.client.messages
    assert sent.count(HEADER) == 1


@pytest.mark.asyncio
async def test_a_resume_with_an_unread_mark_still_carries_them(env):
    """A caller that never read the re-injection mark cannot know what the history holds."""
    resumed = await _expired_thread(env)
    await send(resumed, build(env, resumed, fresh=True, resumed=True))
    (sent,) = resumed.client.messages
    assert sent.count(HEADER) == 1


@pytest.mark.asyncio
async def test_a_resume_from_another_surface_leaves_the_next_turns_runtime_line_owed(env):
    """A resume builds no ``[RUNTIME]`` follow-up line and its header names its own
    surface, so the dashboard line the old provider's conversation acknowledged is not
    adopted: the turn back on the dashboard names the dashboard again."""
    dashboard = runtime_refresh_blocks("dashboard:private", "dashboard")[0]
    old = provider(env.project)
    await send(old, build(env, old, fresh=True, runtime_source="dashboard"))
    for _ in range(2):
        await send(old, build(env, old, runtime_source="dashboard"))
    # Bound in this conversation by the start's own [RUNTIME] header, which names the
    # same surface, so neither follow-up sends the line again.
    assert "[RUNTIME]" in old.client.messages[0]
    assert [dashboard in m for m in old.client.messages[1:]] == [False, False]
    resumed = provider(env.project)
    await send(
        resumed,
        build(
            env, resumed, fresh=True, resumed=True, needs_reinjection=False, runtime_source="slack"
        ),
    )
    assert "[RUNTIME] Slack" in resumed.client.messages[0]
    await send(resumed, build(env, resumed, needs_reinjection=False, runtime_source="dashboard"))
    assert dashboard in resumed.client.messages[-1]


def _cancelled_turn(backend: str, *, emitted: bool = True) -> SimpleNamespace:
    """A dashboard turn the responsive steer's grace cancelled, as ``_turn_settle_debts`` reads it."""
    return SimpleNamespace(
        client=SimpleNamespace(capabilities=capabilities_for(backend)),
        _saw_terminal_event=True,
        _stop_reason=STOP_REASON_CANCELLED,
        _turn_emitted=emitted,
        _turn_landed=False,
        _empty_verdict_left_prompt_unanswered=False,
        _had_empty_response_verdict=False,
        _terminal_synthetic=False,
        needs_conversation_discard=False,
        needs_session_reset=False,
    )


class _Sessions:
    def __init__(self) -> None:
        self.marked: list[str] = []
        self.settled: list[str] = []

    def mark_needs_reinjection(self, key: str) -> None:
        self.marked.append(key)

    def note_reinjection_landed(self, key: str) -> None:
        self.settled.append(key)


@pytest.mark.parametrize(
    ("backend", "emitted", "rearmed"),
    [
        # KAS keeps a cancelled turn: the resume it carried is in the conversation.
        (ACP_BACKEND_KAS, True, False),
        # Cancelled before the model answered: nothing shows the prompt was read.
        (ACP_BACKEND_KAS, False, True),
        # kiro-cli drops a cancelled turn from its transcript.
        (ACP_BACKEND_KIRO, True, True),
    ],
)
def test_a_steer_cancel_re_arms_only_where_the_harness_drops_the_turn(backend, emitted, rearmed):
    from kiro_crew.dashboard import chat_runner  # noqa: F401 -- binds the owner's names
    from kiro_crew.dashboard.chat_turn import prompt_assembly

    sessions = _Sessions()
    turn = _cancelled_turn(backend, emitted=emitted)
    rearm_reinjection(sessions, "dm:bot", consumed=True, landed=prompt_assembly._copy_landed(turn))
    assert sessions.marked == (["dm:bot"] if rearmed else [])
    assert sessions.settled == ([] if rearmed else ["dm:bot"])


@pytest.mark.asyncio
async def test_the_turn_after_a_steer_cancel_on_kas_carries_no_session_start_block(env):
    """The resume the cancel cut is kept by KAS, and so are its receipts: the steer's own
    turn is warm (the re-injection was not re-armed, so the mark reads unset)."""
    resumed = await _expired_thread(env)
    kas = provider(env.project, backend=ACP_BACKEND_KAS)
    kas.client._session_id = resumed.client._session_id
    kas.client.events = [
        AcpEvent(kind=EVENT_TEXT_CHUNK, text="Checking the new PRs"),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_CANCELLED),
    ]
    # No receipt kept (a gateway restart came first): the resume carries the snapshot.
    await send(kas, build(env, kas, fresh=True, resumed=True))
    kas.client.events = [
        AcpEvent(kind=EVENT_TEXT_CHUNK, text="Done"),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
    ]
    await send(kas, build(env, kas, needs_reinjection=False))
    resume, steer = kas.client.messages
    assert resume.count(HEADER) == 1
    for block in (HEADER, AGENT_PROMPT, "[REINJECTED AFTER COMPACTION", "[SESSION RESUMED"):
        assert block not in steer, block


@pytest.mark.asyncio
async def test_the_turn_after_one_that_failed_before_its_first_token_carries_no_session_start_block(
    env,
):
    target = provider(env.project, backend=ACP_BACKEND_KAS)
    await send(target, build(env, target, fresh=True))
    good = target.client.events
    target.client.events = [AcpEvent(kind=EVENT_COMPLETE, stop_reason="error: ModelThrottleError")]
    await send(target, build(env, target, needs_reinjection=False))
    target.client.events = good
    await send(target, build(env, target, needs_reinjection=False))
    fresh, failed, after = target.client.messages
    assert fresh.count(HEADER) == 1
    for block in (HEADER, AGENT_PROMPT, "[REINJECTED AFTER COMPACTION", "[SESSION RESUMED"):
        assert block not in after, block
