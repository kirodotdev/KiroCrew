# SPDX-License-Identifier: Apache-2.0
"""The conductor asks only when it must, and says an open ask once.

Six rules, each pinned in the prompt that carries it and kept out of the main
agent's prompt (``config/prompt.md`` and the critical-rules block), which gains only
the shared ``ASK_CORE`` rewording:

* the conductor's patrol-reply rule names an open ask without restating it and
  keeps its ``[OPTIONS:]`` row unchanged (F1);
* ``ASK_CORE`` adds ``[OPTIONS:]`` only to one of the asks (a)-(e) (F2);
* the goal-conductor skill names PR count, order and folding as the conductor's
  own calls (F3);
* the worker-grill chip rides only a reply that already asks (F4);
* a Slack Conductor thread's turn carries its quiet patrol rule, picked by surface
  on every turn (F5);
* a worker past its budget reports ``progress`` (F6).
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import agent
from kiro_crew import context as ctx
from kiro_crew import worker_grill_preview as grill
from kiro_crew.agent_materialization.conductor_agents import with_conductor_ask
from kiro_crew.agent_materialization.worker_agent import worker_prompt
from kiro_crew.context_assembly import output_contract, turn
from kiro_crew.mate_worker import mate_worker_prompt

_SRC = Path(agent.__file__).resolve().parent
_SKILL = _SRC / "builtin_skills" / "goal-conductor"

F1_REPEAT = "An ask you already posted that the person has not answered is not news"
F2_ONE_OF = "no [OPTIONS:] unless it carries one of the asks (a)-(e)"
F2_OFFER = "an offer of more work is one plain sentence, made once"
F3_PRS = "how many PRs, which item goes first, whether to fold a fix into your own open PR"
F3_PARK = "Never park an item for one of these; (a)-(e) still parks it."
F4_ONLY_ASK = "When a reply already asks the owner one of (a)-(e)"
F4_NOT_REPORT = "on an offer, a status or a report"
F5_QUIET = (
    "with no news as that rule defines it and no open ask, write no text and end with "
    "`nothing_to_do`"
)
F5_NO_REPOST = "On a patrol wake never write an open ask's question again"
F5_NEEDS_YOU = '(one "Needs you" line in a full report) ends with its same `[OPTIONS:]` row'
F5_ONE_LINE = "replaces only the one line of your patrol-reply rule"
F5_OPEN_QUIET = "while an ask is open no turn ends quietly"
F6_PROGRESS = "Past the budget, report `progress` with where you stand"
F6_QUESTION = "report `question` only when a decision is needed"


def _flat(text: str) -> str:
    return " ".join(text.split())


def _main_agent_prompt() -> str:
    """What the main agent is told: its prompt file and every critical-rules variant."""
    prompt = (_SRC / "config" / "prompt.md").read_text(encoding="utf-8")
    return _flat(prompt + "".join(output_contract._CRITICAL_RULES_VARIANTS))


def _conductor_prompt() -> str:
    return _flat(with_conductor_ask(agent._CONDUCTOR_SYSTEM_PROMPT))


def test_f1_the_conductor_patrol_reply_does_not_repeat_an_open_ask() -> None:
    text = _conductor_prompt()
    assert F1_REPEAT in text
    # It keeps the same [OPTIONS:] row: the dashboard reads chips from the newest
    # reply only, so a still-open ask keeps its buttons.
    assert "do not write its question again; name it in your one line" in text
    assert "end with the same `[OPTIONS:]` line, unchanged while its choices still hold" in text
    # The open-question checklist agrees: a patrol wake only names it.
    assert "name it in one short line in any other reply" in text
    assert "Every reply ends with its same `[OPTIONS:]` row" in text
    assert "a refused one is not a quiet end" in text
    # The team lead conducts from the same shared rule.
    assert F1_REPEAT in _flat(agent._SHARED_CONDUCTOR_RULES_BLOCK)
    assert F1_REPEAT not in _main_agent_prompt()


@pytest.mark.parametrize("phrase", [F2_ONE_OF, F2_OFFER])
def test_f2_the_ask_core_adds_options_only_to_a_real_ask(phrase) -> None:
    assert phrase in _flat(output_contract.ASK_CORE)
    for prompt in (
        _conductor_prompt(),
        _main_agent_prompt(),
        worker_prompt(),
        mate_worker_prompt(),
    ):
        assert phrase in _flat(prompt)
    # The loose wording it replaces is gone.
    assert "unless it carries an ask;" not in _flat(output_contract.ASK_CORE)


@pytest.mark.parametrize("phrase", [F3_PRS, F3_PARK])
def test_f3_pr_shape_and_order_are_the_conductors_call(phrase) -> None:
    skill = _flat((_SKILL / "SKILL.md").read_text(encoding="utf-8"))
    decide = skill[skill.index("**Decide, do not ask.**") :]
    assert phrase in decide[: decide.index("**Skip the gate")]
    assert phrase not in _main_agent_prompt()


def test_f4_the_grill_chip_rides_only_a_reply_that_asks(monkeypatch) -> None:
    monkeypatch.setattr(
        ctx.live,
        "snapshot",
        lambda: SimpleNamespace(
            dashboard=SimpleNamespace(
                feature_previews={"worker_grill": True}, dynamic_dashboard_cards=False
            )
        ),
    )
    shipped = "".join(
        turn.interactive_guidance(
            interactive=True,
            session_key="dashboard:chat-1",
            agent=sorted(grill.GRILL_AGENTS)[0],
            minimal_context=False,
            producer_is_user_facing=True,
        )
    )
    reference = (_SKILL / "references" / "worker-grill.md").read_text(encoding="utf-8")
    for text in (_flat(shipped), _flat(reference)):
        assert F4_ONLY_ASK in text
        assert F4_NOT_REPORT in text


def _guidance(monkeypatch, *, conductor_thread: bool) -> str:
    monkeypatch.setattr(
        ctx.live,
        "snapshot",
        lambda: SimpleNamespace(
            dashboard=SimpleNamespace(feature_previews={}, dynamic_dashboard_cards=False)
        ),
    )
    return _flat(
        "".join(
            turn.interactive_guidance(
                interactive=True,
                session_key="dashboard:chat-1",
                agent="kirocrew-conductor",
                minimal_context=False,
                conductor_thread=conductor_thread,
            )
        )
    )


@pytest.mark.parametrize(
    "phrase", [F5_ONE_LINE, F5_QUIET, F5_OPEN_QUIET, F5_NO_REPOST, F5_NEEDS_YOU]
)
def test_f5_a_slack_conductor_thread_turn_carries_its_quiet_rule(monkeypatch, phrase) -> None:
    assert phrase in _guidance(monkeypatch, conductor_thread=True)
    # A dashboard conductor keeps the live-watch one-line rule.
    assert phrase not in _guidance(monkeypatch, conductor_thread=False)
    # Picked by surface on the turn, so the charter and the main agent never carry it.
    assert phrase not in _conductor_prompt()
    assert phrase not in _main_agent_prompt()


def test_f5_the_assembled_turn_message_carries_the_quiet_rule(tmp_path, opened, monkeypatch):
    from kiro_crew.context import ContextBuilder
    from kiro_crew.memory import MemoryStore
    from kiro_crew.skills import SkillsLoader

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=opened(SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False)),
    )

    def _build(**kwargs) -> str:
        message, _hook = builder.build_message(
            "[auto-nudge cycle 2]\ncheck the board",
            False,
            "dashboard:chat-1",
            agent="kirocrew-conductor",
            **kwargs,
        )
        return _flat(message)

    for phrase in (F5_ONE_LINE, F5_QUIET, F5_OPEN_QUIET, F5_NO_REPOST, F5_NEEDS_YOU):
        assert phrase in _build(conductor_thread=True)
        assert phrase not in _build()


@pytest.mark.asyncio
@pytest.mark.parametrize("bound", [True, False])
async def test_f5_a_conductor_thread_slot_turns_on_the_quiet_rule(tmp_path, monkeypatch, bound):
    """The dashboard turn asks the thread binding, so the rule follows the surface."""
    from chat_test_helpers import _make_state, drain_background_tasks, pin_kiro_cli_harness

    from kiro_crew.context import ContextBuilder
    from kiro_crew.dashboard import chat_runner as cr
    from kiro_crew.memory import MemoryStore
    from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
    from kiro_crew.skills import SkillsLoader
    from kiro_crew.slack.code_channels import thread_runtime

    pin_kiro_cli_harness()
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.consolidator = None
    state._hook_store = None
    state._yolo = False
    builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "workspace"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
    )
    builder.build_message = MagicMock(return_value=("hi", None))
    builder.ensure_store = AsyncMock(return_value=object())
    state.context_builder = builder
    slot = state.get_or_create_slot("s1")
    monkeypatch.setattr(
        thread_runtime, "conductor_thread_of", lambda s, *a, **k: object() if s is slot else None
    )
    if not bound:
        monkeypatch.setattr(thread_runtime, "conductor_thread_of", lambda *a, **k: None)

    async def _stream(_msg):
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Done.")
        yield LLMEvent(kind=EVENT_COMPLETE)

    client = MagicMock()
    client.context_usage_pct = MagicMock(return_value=10.0)
    client.stream = client.stream_command = _stream
    client.shutdown = AsyncMock()
    monkeypatch.setattr(cr, "title_then_refresh", AsyncMock())
    monkeypatch.setattr(cr, "generate_session_summary", AsyncMock())
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
    state.sessions.consume_replay_suppression = MagicMock(return_value=False)
    state.sessions.consume_needs_reinjection = MagicMock(return_value=False)
    state.sessions.record_failure = AsyncMock()

    await asyncio.wait_for(cr._run_chat(state, slot, "hi"), 30)
    await asyncio.wait_for(drain_background_tasks(state), 30)

    assert builder.build_message.call_args.kwargs.get("conductor_thread", False) is bound


@pytest.mark.parametrize("phrase", [F6_PROGRESS, F6_QUESTION])
def test_f6_a_worker_past_its_budget_reports_progress(phrase) -> None:
    for prompt in (worker_prompt(), mate_worker_prompt()):
        assert phrase in _flat(prompt)
    assert "Past the budget, report `question`" not in _flat(worker_prompt())
    assert phrase not in _main_agent_prompt()
