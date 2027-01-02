"""Which sessions are told of a knowledge library of their own.

A bot with a member id has one: its documents go to its own source. A bot whose
config row has no member id does not: its documents go to the Global library. The
execution record decides, for every caller that builds a prompt and on every leg that
sends the member section.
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
from kiro_crew.mate_worker import (
    MATE_CONDUCTOR_AGENT,
    MATE_WORKER_AGENT,
    cron_worker_execution,
    spawn_worker_execution,
)

_DESK = "conductor.knowledge_item"
_WORKER = "worker.knowledge"

#: A first turn, a turn that sends the section again, and a resumed first turn.
_LEGS = {
    "first": (True, {}),
    "after-compaction": (False, {"needs_reinjection": True}),
    "resumed": (True, {"resumed": True}),
    "minimal": (True, {"minimal_context": True}),
}


def _records():
    """The attested record of each kind of session, made by the code that makes it."""
    from kiro_crew.execution_context import (
        ExecutionContext,
        MemoryStoreRef,
        resolve_member_execution,
    )

    config = KiroCrewConfig.load()
    bot = resolve_member_execution(config, "writer")
    config.agents["scribe"] = KiroCrewAgentConfig(kiro_agent="critic-runtime")
    config.save()
    no_id = ExecutionContext(
        None, MemoryStoreRef("default"), "member", "critic-runtime", selection_name="scribe"
    )
    worker = bot.with_template(MATE_WORKER_AGENT, MATE_WORKER_AGENT)
    assert cron_worker_execution(bot) is None  # its own agent file answers its schedule
    return {
        "bot": bot,
        "worker": worker,
        "spawned-conductor": spawn_worker_execution(replace(bot, template_id=MATE_CONDUCTOR_AGENT)),
        "spawned-own-agent": spawn_worker_execution(bot) or bot,
        "delegate": bot.with_template("task-template", "task-template"),
        "incognito": bot.with_mode("incognito"),
        "incognito-worker": worker.with_mode("incognito"),
        "no-id": no_id,
        "no-id-worker": replace(no_id, template_id=MATE_WORKER_AGENT),
        "none": None,
    }


#: Every caller of ``build_message``, by what it passes: the record, whether it names
#: the desk, whether it passes the record or leaves it to be read from the session's
#: own, and the text the turn gets.
_CALLERS = {
    "desk": ("bot", True, True, _DESK),
    "own-worker": ("worker", False, True, _WORKER),
    "scheduled-on-its-worker": ("worker", False, True, _WORKER),
    "scheduled-on-its-own-agent": ("bot", False, True, _DESK),
    "scheduled-sequence-on-its-own-agent": ("bot", False, True, _DESK),
    "slack-or-other-channel-turn": ("bot", False, False, _DESK),
    "slack-turn-without-a-bot": ("none", False, False, None),
    "task-run-or-hook-of-a-bot": ("bot", False, False, _DESK),
    "heartbeat": ("none", False, None, None),
    "sub-agent-as-a-bot-that-hands-off": ("spawned-conductor", False, True, _WORKER),
    "sub-agent-as-a-bot-on-its-own-agent": ("spawned-own-agent", False, True, _DESK),
    "delegate-on-another-template": ("delegate", False, True, None),
    "incognito-desk": ("incognito", True, True, _DESK),
    "incognito-worker": ("incognito-worker", False, True, _WORKER),
    "desk-of-a-bot-without-id": ("no-id", True, True, None),
    "scheduled-bot-without-id": ("no-id", False, True, None),
    "worker-of-a-bot-without-id": ("no-id-worker", False, True, None),
}


@pytest.mark.parametrize("leg", sorted(_LEGS))
@pytest.mark.parametrize("caller", sorted(_CALLERS))
def test_every_caller_gets_the_text_its_record_calls_for(env, caller, leg):  # noqa: F811
    from kiro_crew.execution_context import bind_session_execution

    (env.project / ".kiro" / "agents" / f"{MATE_WORKER_AGENT}.json").write_text(
        json.dumps({"name": MATE_WORKER_AGENT, "prompt": "Worker template."}), encoding="utf-8"
    )
    record, at_desk, passed, told = _CALLERS[caller]
    execution = _records()[record]
    # A heartbeat builds with no session key at all.
    key = None if passed is None else f"dashboard:{caller}"
    if execution is not None and passed is False:
        bind_session_execution(key, execution)
    fresh, options = _LEGS[leg]
    desk = (execution.selection_name if at_desk else "") if execution else ""
    prompt, _ = env.builder.build_message(
        "Continue",
        fresh,
        key,
        execution_context=execution if passed else None,
        agent=execution.template_id if execution else None,
        member=desk,
        project=str(env.project),
        **options,
    )
    counts = {name: prompt.count(crewmate_prompts.text(name).strip()) for name in (_DESK, _WORKER)}
    assert counts == {name: int(name == told) for name in (_DESK, _WORKER)}


@pytest.mark.parametrize(("key", "worker"), [(_DESK, False), (_WORKER, True)])
def test_the_text_does_not_use_up_the_bots_own_room(env, key, worker):  # noqa: F811
    """The essentials cap is for what the user wrote: Kiro Crew's own text rides on
    top of it, so this one never pushes out a project guide."""
    ours: list[str] = []
    env.builder._build_member_section(
        env.member, strict=True, desk_withheld=worker, own_worker=worker, crew_text_out=ours
    )
    assert crewmate_prompts.text(key) in ours
