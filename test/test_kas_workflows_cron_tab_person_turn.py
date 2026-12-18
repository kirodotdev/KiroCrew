"""A person's turn typed into a scheduled job's chat on an idle scheduled run's session.

A scheduled run starts its ``cron:`` session with a batch that leaves out the hooks a
person consented to for the folder agent. The turn's claim resets that session under
its lease (``spec_hooks_reproject.reproject_person_turn``) and claims again, so the
turn runs on a session started on a batch projected for the person, and the chat
drops what it kept about the session the reset ended. A real ``_run_chat`` turn on a
real ``SessionManager``.
"""

from __future__ import annotations

import asyncio
import dataclasses

import pytest
from chat_runner_coverage_helpers import _quiet_sel, _settle, _slot
from test_kas_workflows_switch_off_restart import _fast_runtime_start  # noqa: F401 -- autouse
from test_kas_workflows_switch_off_restart import _KiroAgent, _state
from test_project_hooks_consent import layout  # noqa: F401 -- a folder agent with hooks
from test_project_hooks_consent_cron import _project

from kiro_crew.dashboard import chat_runner
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.asyncio

CRON_KEY = "cron:job-1"


class _ScheduledThenPerson(_KiroAgent):
    """The tab's sessions in order, each carrying its batch's record: the scheduled run's
    batch, then the one a person's claim projects."""

    def __init__(self, monkeypatch, batches: list) -> None:
        super().__init__(monkeypatch)
        self.batches = batches

    def factory(self, session_key=None, agent=None, channel_id=None, **kwargs):
        batch = self.batches[len(self.session_ids)]
        provider = super().factory(session_key, agent, channel_id, **kwargs)
        for name in (
            "cwd",
            "_session_key",
            "kas_auto_approved_capabilities",
            "kas_projected_agent",
            "kas_registered_agents",
            "kas_folder_hooks_projected",
        ):
            setattr(provider, name, getattr(batch, name))
        return provider


async def test_a_persons_turn_in_a_cron_tab_resets_the_scheduled_runs_session_under_its_claim(
    tmp_path, monkeypatch, layout  # noqa: F811 -- the folder fixture
):
    import kiro_crew.project_hooks_consent as consent
    from kiro_crew.agent_sdk.kas_project_hooks import person_turn_claim

    # Given: a cron tab on folder agent proj, idle, whose live session a scheduled run
    # started with a batch that leaves out the hooks the person consented to
    _home, _user, checkout = layout
    consent.set_choice(checkout, True)
    batches = []
    for person in (False, True):
        with person_turn_claim(person):
            batches.append(await _project(checkout, CRON_KEY))
    agent = _ScheduledThenPerson(monkeypatch, batches)
    state = _state(tmp_path, agent)
    resolve = chat_runner.resolve_session_agent_bindings
    monkeypatch.setattr(
        chat_runner,
        "resolve_session_agent_bindings",
        lambda *a, **k: dataclasses.replace(resolve(*a, **k), kiro_agent="proj"),
    )
    slot = _slot("cron-tab-1")
    slot.linked_session_key = CRON_KEY
    slot._engine_promoted_model = "model-the-scheduled-session-served"
    sessions = state.sessions
    order: list[str] = []
    real_reset, real_claim = sessions.reset, sessions.get_or_create

    async def reset(key, **kwargs):
        order.append(f"reset {key}")
        return await real_reset(key, **kwargs)

    async def claim(key, **kwargs):
        order.append(f"claim {key}")
        return await real_claim(key, **kwargs)

    try:
        await asyncio.wait_for(real_claim(CRON_KEY, agent="proj"), FALLBACK_TIMEOUT_SECS)
        sessions.release(CRON_KEY)
        monkeypatch.setattr(sessions, "reset", reset)
        monkeypatch.setattr(sessions, "get_or_create", claim)

        # When: the person types a message into the tab
        slot._empty_response_retries = 2
        with _quiet_sel():
            await asyncio.wait_for(
                chat_runner._run_chat(state, slot, "check it", _directive_user_origin=True),
                FALLBACK_TIMEOUT_SECS,
            )
        await _settle(slot)
    finally:
        await sessions.close_all()

    # Then: the turn's claim reset the session and claimed again, the turn ran on the
    # person's batch, and the chat dropped what it kept about the session that ended
    assert order == [f"claim {CRON_KEY}", f"reset {CRON_KEY}", f"claim {CRON_KEY}"]
    assert [sid for sid, _prompt in agent.prompts] == ["acp-2"]
    assert [b.kas_folder_hooks_projected for b in batches] == [False, True]
    assert slot._engine_promoted_model == ""
