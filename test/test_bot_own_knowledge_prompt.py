"""Which sessions are told of a knowledge library of their own.

A bot with a member id has one: its documents go to its own source. A bot whose
config row has no member id does not: its documents go to the Global library. The
gateway decides per session, on every leg that sends the member section.
"""

import json
from dataclasses import replace

import pytest
from member_essential_context_helpers import (  # noqa: F401 -- fixtures bound by name
    _close_skills_loaders,
    env,
)

from kiro_crew import crewmate_prompts
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
from kiro_crew.mate_worker import MATE_WORKER_AGENT

_DESK = "conductor.knowledge_item"
_WORKER = "worker.knowledge"

#: A first turn, a turn that sends the section again, and a resumed first turn.
_LEGS = {
    "first": (True, {}),
    "after-compaction": (False, {"needs_reinjection": True}),
    "resumed": (True, {"resumed": True}),
    "minimal": (True, {"minimal_context": True}),
}


def _execution(kind: str):
    """The attested record and the desk name of one kind of session."""
    from kiro_crew.execution_context import (
        ExecutionContext,
        MemoryStoreRef,
        resolve_member_execution,
    )

    config = KiroCrewConfig.load()
    bot = resolve_member_execution(config, "writer")
    if kind == "bot":
        return bot, "writer"
    if kind == "bot-worker":
        return replace(bot, selection_kind="template", template_id=MATE_WORKER_AGENT), None
    if kind == "other-delegate":
        return replace(bot, selection_kind="template", template_id="task-template"), None
    config.agents["scribe"] = KiroCrewAgentConfig(kiro_agent="critic-runtime")
    config.save()
    old = ExecutionContext(
        None, MemoryStoreRef("default"), "member", "critic-runtime", selection_name="scribe"
    )
    if kind == "bot-without-id":
        return old, "scribe"
    assert kind == "worker-of-bot-without-id"
    return replace(old, template_id=MATE_WORKER_AGENT), None


@pytest.mark.parametrize("leg", sorted(_LEGS))
@pytest.mark.parametrize(
    ("kind", "told"),
    [
        ("bot", _DESK),
        ("bot-worker", _WORKER),
        ("other-delegate", None),
        ("bot-without-id", None),
        ("worker-of-bot-without-id", None),
    ],
)
def test_only_a_session_with_its_own_library_is_told_of_one(env, kind, told, leg):  # noqa: F811
    (env.project / ".kiro" / "agents" / f"{MATE_WORKER_AGENT}.json").write_text(
        json.dumps({"name": MATE_WORKER_AGENT, "prompt": "Worker template."}), encoding="utf-8"
    )
    execution, desk = _execution(kind)
    fresh, options = _LEGS[leg]
    prompt, _ = env.builder.build_message(
        "Continue",
        fresh,
        f"dashboard:{kind}",
        execution_context=execution,
        agent=execution.template_id,
        member=desk,
        project=str(env.project),
        **options,
    )
    counts = {key: prompt.count(crewmate_prompts.text(key).strip()) for key in (_DESK, _WORKER)}
    assert counts == {key: int(key == told) for key in (_DESK, _WORKER)}


@pytest.mark.parametrize(("key", "worker"), [(_DESK, False), (_WORKER, True)])
def test_the_text_does_not_use_up_the_bots_own_room(env, key, worker):  # noqa: F811
    """The essentials cap is for what the user wrote: Kiro Crew's own text rides on
    top of it, so this one never pushes out a project guide."""
    ours: list[str] = []
    env.builder._build_member_section(
        env.member, strict=True, desk_withheld=worker, own_worker=worker, crew_text_out=ours
    )
    assert crewmate_prompts.text(key) in ours
