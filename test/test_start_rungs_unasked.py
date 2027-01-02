"""Whether a sub-agent that an unattended turn asks for would start with nobody asked.

A turn nobody reads is told to split its request only then (``test_turn_sizing.py``):
at a card with nobody to click it, the whole turn would wait.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from test_cron_owner_grant import _bot_named_by_member, _config, _worker  # noqa: F401 - fixture
from test_trust_yolo_rule_table_children import (  # noqa: F401 - fixtures
    CHAT,
    STEP,
    _an_owner_alone,
    both_modes,
    run_under,
)

from kiro_crew.cron import CronService
from kiro_crew.cron_service import run_mode
from kiro_crew.subagent_manager.admission.start_rungs import starts_unasked

pytestmark = pytest.mark.usefixtures(
    "_an_owner_alone", "close_subagent_managers", "healthy_host_memory", "ample_host_free_memory"
)

CHILD = "subagent:a1"
WEBHOOK = "hook:deploy"


@pytest.mark.parametrize("session", [WEBHOOK, "taskrunner:t1", CHAT, STEP, CHILD])
def test_on_a_default_install_a_person_is_asked(run_under, session):  # noqa: F811
    run = run_under(CHAT, "normal", in_step=session == STEP)
    assert starts_unasked(run.state, session) is False


@pytest.mark.parametrize("session", [WEBHOOK, "taskrunner:t1", CHAT, STEP, CHILD])
def test_yolo_and_the_owners_own_setting_ask_nobody(run_under, session):  # noqa: F811
    run = run_under(CHAT, "normal")
    hooks = SimpleNamespace(auto_approve_subagent_spawn=True)
    run.state.subagents._ctx_builder = SimpleNamespace(hooks=hooks)
    assert starts_unasked(run.state, session) is True

    hooks.auto_approve_subagent_spawn = False
    assert starts_unasked(run.state, session) is False
    run.state.subagents._is_yolo = lambda: True
    assert starts_unasked(run.state, session) is True


@pytest.fixture
def trusted_child(run_under):  # noqa: F811
    """A live sub-agent of a chat on Trust that nobody has taken back."""
    run = run_under(CHAT, "trust")
    run.state.sessions.approval_revocation = lambda _key: 0
    assert starts_unasked(run.state, CHILD) is True
    return run


def test_a_sub_agent_of_a_trusted_chat_starts_its_own_up_to_the_cap(trusted_child):
    trusted_child.info.depth = 100
    assert starts_unasked(trusted_child.state, CHILD) is False

    trusted_child.info.depth, trusted_child.info.done = 1, True
    assert starts_unasked(trusted_child.state, CHILD) is False


def test_a_sub_agent_whose_chats_trust_was_taken_back_asks(trusted_child):
    trusted_child.state.sessions.approval_revocation = lambda _key: 1
    assert starts_unasked(trusted_child.state, CHILD) is False


def test_a_run_another_senders_turn_asked_for_has_none_of_the_owners_modes(trusted_child):
    trusted_child.info._owner_grants_withheld = True
    assert starts_unasked(trusted_child.state, CHILD) is False


def _schedule(run, tmp_path, **made):
    """One job in a real store that *run*'s dashboard reads, and its next run's session."""
    run.state.crons = CronService(base_dir=tmp_path / "store")
    job = run.state.crons.add_job(name="daily", message="go", every_secs=3600, **made)
    return job, f"cron:{job.id}:run1"


def test_a_job_on_trust_is_known_before_its_run_registers(tmp_path, run_under):  # noqa: F811
    """The prompt is built first, so the first run of a job would read as one that asks."""
    run = run_under(CHAT, "normal")
    job, session = _schedule(run, tmp_path)
    assert starts_unasked(run.state, session) is False

    job.approval_mode = "auto"
    assert run_mode.trusts(session) is False
    assert starts_unasked(run.state, session) is True
    assert starts_unasked(run.state, "cron:another-job:run1") is False


@pytest.mark.parametrize("sequence", [[], ["one", "two"]], ids=["one agent", "a sequence"])
def test_a_bots_job_runs_on_its_bots_trust_unless_it_is_a_sequence(
    tmp_path, run_under, monkeypatch, sequence  # noqa: F811
):
    config = _config()
    monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: config)
    run = run_under(CHAT, "normal")
    job, session = _schedule(run, tmp_path, owner_grant=("m-slack-1", "trust"))
    job.agent_sequence = sequence
    assert starts_unasked(run.state, session, _worker()) is (not sequence)

    config.agents["slack"].approval_mode = "normal"
    assert starts_unasked(run.state, session, _worker()) is False


def test_with_no_dashboard_the_answer_is_no():
    assert starts_unasked(None, WEBHOOK) is False
