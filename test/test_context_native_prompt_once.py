"""A custom agent's prompt reaches a KAS or Claude session once (kirodotdev/KiroCrew#13305).

KAS is handed the agent's own prompt on its wire definition, and Claude Code in its
session envelope; each session records that text under ``template://<agent>#prompt``.
The ``[AGENT SYSTEM PROMPT]`` block that would repeat it word for word is withheld, at
session start and on the turn after a compaction, which both engines keep that prompt
through. Any other text, a session with no record, and a harness that loses the prompt
keep the block.

Claude Code keeps the system prompt a conversation started with, whatever the envelope of
a later resume carries. So a resumed Claude turn carries the block, once: not again while
the history the adapter replays shows it.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from kiro_crew import agent_sdk, platform_compat, session_head
from kiro_crew.acp.types import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_KAS,
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    PROVIDER_LABEL_BY_BACKEND,
    PROVIDER_LABEL_CLAUDE,
    PROVIDER_LABEL_KAS,
    STOP_REASON_END_TURN,
    AcpEvent,
)
from kiro_crew.agent_parts.spec_build import _NATIVE_PROMPT_STUB
from kiro_crew.context import ContextBuilder
from kiro_crew.context_assembly import sections
from kiro_crew.essential_delivery import EssentialDelivery
from kiro_crew.memory import MemoryStore
from kiro_crew.messaging.script_hooks import with_hook_context
from kiro_crew.skills import SkillsLoader

# A tight host opens a turn with a [RESOURCES] line, and these tests read how a turn opens.
pytestmark = pytest.mark.usefixtures("ample_host_resources")

PERSONA = "You are the release-notes writer. Keep every entry to one line."
BLOCK = "[AGENT SYSTEM PROMPT]"


def _write_spec(tmp_path, monkeypatch, prompt: str) -> None:
    agents_dir = tmp_path / ".kiro" / "agents"
    agents_dir.mkdir(parents=True, exist_ok=True)
    (agents_dir / "writer.json").write_text(
        json.dumps({"name": "writer", "prompt": prompt}), encoding="utf-8"
    )
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.agent.KIRO_AGENTS_DIR", agents_dir)
    monkeypatch.setattr("kiro_crew.agent_discovery._KIRO_AGENTS_DIR", agents_dir)
    # Admit the provider double below, as the real provider classes are admitted.
    monkeypatch.setattr(agent_sdk, "context_provider_of", lambda value: value)


def _kas_provider(recorded: dict[str, str]):
    """A KAS session whose runtime recorded *recorded* at activation; no process."""
    return SimpleNamespace(
        essential_delivery=EssentialDelivery(),
        context_provider_type=PROVIDER_LABEL_KAS,
        cwd="",
        native_context_documents=dict(recorded),
        native_steering=True,
        member_dispatch_mounted=None,
        loads_project_memory=False,
        served_model="",
        session_head_started=False,
        session_head_held=False,
    )


def _claude_provider(recorded: dict[str, str]):
    """A claude session whose envelope carried *recorded* as its system prompt."""
    provider = _kas_provider(recorded)
    provider.context_provider_type = PROVIDER_LABEL_CLAUDE
    return provider


def _turn(
    tmp_path,
    provider,
    *,
    fresh: bool = True,
    resumed: bool = False,
    compacted: bool | None = None,
    agent: str | None = "writer",
    said: str = "hello",
) -> str:
    builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
    )
    msg, _ = builder.build_message(
        said,
        fresh,
        "cli:writer",
        agent=agent,
        context_provider=provider,
        needs_reinjection=not fresh if compacted is None else compacted,
        resumed=resumed,
    )
    return msg


def _replayed(*messages: str) -> dict[str, str]:
    """What a restored session's reader notes of a history that holds *messages*."""
    shown: dict[str, str] = {}
    session_head.mark_restored(shown)
    for message in messages:
        session_head.note_replayed(shown, message)
    return shown


def _sent(provider, message: str, *, answered: bool = True) -> None:
    """Send *message* through the provider's own delivery record, as its stream does."""

    async def _stream(_text: str):
        if not answered:
            raise RuntimeError("the turn failed")
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="Done")
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)

    async def _turn_of_the_session() -> None:
        async for _ in provider.essential_delivery.stream(message, _stream, lambda: "one"):
            pass

    if answered:
        asyncio.run(_turn_of_the_session())
        return
    with pytest.raises(RuntimeError):
        asyncio.run(_turn_of_the_session())


@pytest.mark.parametrize("spelling", ["inline", "file"])
def test_a_kas_session_handed_the_prompt_gets_no_second_copy(tmp_path, monkeypatch, spelling):
    persona_file = tmp_path / "persona.md"
    persona_file.write_text(PERSONA, encoding="utf-8")
    _write_spec(
        tmp_path, monkeypatch, PERSONA if spelling == "inline" else f"file://{persona_file}"
    )
    # Control: with nothing recorded, the spec's prompt resolves to the persona.
    assert f"{BLOCK}\n{PERSONA}\n" in _turn(tmp_path, _kas_provider({}))
    msg = _turn(tmp_path, _kas_provider({"template://writer#prompt": PERSONA}))
    assert BLOCK not in msg
    assert PERSONA not in msg


@pytest.mark.parametrize(
    ("prompt", "recorded"),
    [
        (PERSONA, {}),
        (PERSONA, {"template://other#prompt": PERSONA}),
        # The harness holds the literal token; the block carries the resolved name.
        ("You are {bot_name}.", {"template://writer#prompt": "You are {bot_name}."}),
    ],
    ids=["nothing-recorded", "another-agent", "resolved-differs"],
)
@pytest.mark.parametrize("fresh", [True, False], ids=["session-start", "after-a-compaction"])
def test_the_block_stays_unless_the_harness_holds_its_exact_text(
    tmp_path, monkeypatch, prompt, recorded, fresh
):
    _write_spec(tmp_path, monkeypatch, prompt)
    msg = _turn(tmp_path, _kas_provider(recorded), fresh=fresh)
    assert msg.count(BLOCK) == 1


@pytest.mark.parametrize("held_by", [_kas_provider, _claude_provider], ids=["kas", "claude"])
@pytest.mark.parametrize("fresh", [True, False], ids=["session-start", "after-a-compaction"])
def test_a_conductor_handed_its_prompt_gets_only_the_stop_rule_and_the_widget_pointer(
    tmp_path, monkeypatch, fresh, held_by
):
    # A shipped conductor's block is its spec prompt plus two appended parts, so it
    # never equals the recorded wire prompt; only the part the harness lacks is sent.
    conductor = "kirocrew-conductor"
    agents_dir = tmp_path / ".kiro" / "agents"
    agents_dir.mkdir(parents=True, exist_ok=True)
    (agents_dir / f"{conductor}.json").write_text(
        json.dumps({"name": conductor, "prompt": PERSONA}), encoding="utf-8"
    )
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.agent.KIRO_AGENTS_DIR", agents_dir)
    monkeypatch.setattr("kiro_crew.agent_discovery._KIRO_AGENTS_DIR", agents_dir)
    monkeypatch.setattr(agent_sdk, "context_provider_of", lambda value: value)
    builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
    )

    def turn(recorded: dict[str, str]) -> str:
        msg, _ = builder.build_message(
            "hello",
            fresh,
            "dashboard:conductor-chat",
            agent=conductor,
            context_provider=held_by(recorded),
            needs_reinjection=not fresh,
        )
        return msg

    # The spec prompt the harness holds has no word on stopping a process, so the rule
    # is part of what it lacks: sent once, before the pointer.
    rule = sections.STOP_OWN_PROCESS_RULE
    if platform_compat.IS_WINDOWS:
        rule = sections.windows_cron_section(rule)
    # Control: with nothing recorded, the block carries the prompt, the rule and the pointer.
    full = turn({})
    assert f"{BLOCK}\n{PERSONA}\n\n{rule}\n\n## Inline Widgets" in full
    assert full.count(rule) == 1
    msg = turn({f"template://{conductor}#prompt": PERSONA})
    assert PERSONA not in msg
    assert f"{BLOCK}\n{rule}\n\n## Inline Widgets" in msg
    assert msg.count(BLOCK) == msg.count(rule) == 1
    # A harness that holds the whole block, rule and all, is sent no second copy.
    whole = full.partition(f"{BLOCK}\n")[2].partition("\n[END")[0].strip()
    assert rule in whole
    assert rule not in turn({f"template://{conductor}#prompt": whole})


def test_the_turn_after_a_compaction_repeats_no_prompt_the_engine_still_holds(
    tmp_path, monkeypatch
):
    # KAS keeps its first message, which carries the prompt, through its summary.
    _write_spec(tmp_path, monkeypatch, PERSONA)
    msg = _turn(tmp_path, _kas_provider({"template://writer#prompt": PERSONA}), fresh=False)
    assert BLOCK not in msg
    assert PERSONA not in msg


def test_a_prompt_edited_since_the_start_is_sent_after_a_compaction(tmp_path, monkeypatch):
    # The engine still holds the text the session started with, not the edited one.
    _write_spec(tmp_path, monkeypatch, PERSONA.replace("one line", "two lines"))
    msg = _turn(tmp_path, _kas_provider({"template://writer#prompt": PERSONA}), fresh=False)
    assert f"{BLOCK}\n{PERSONA.replace('one line', 'two lines')}\n[END AGENT SYSTEM PROMPT]" in msg


def test_a_resume_with_a_compaction_behind_it_gets_the_block_back(tmp_path, monkeypatch):
    # A load records no agent prompt, so the resumed session cannot vouch for it.
    _write_spec(tmp_path, monkeypatch, PERSONA)
    builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
    )
    msg, _ = builder.build_message(
        "hello",
        True,
        "cli:writer",
        agent="writer",
        context_provider=_kas_provider({}),
        needs_reinjection=True,
        resumed=True,
    )
    assert msg.count(f"{BLOCK}\n{PERSONA}\n[END AGENT SYSTEM PROMPT]") == 1


@pytest.mark.parametrize(
    "backend", sorted(set(PROVIDER_LABEL_BY_BACKEND) - {ACP_BACKEND_KAS, ACP_BACKEND_CLAUDE})
)
def test_a_harness_not_known_to_keep_the_prompt_gets_the_block_back(tmp_path, monkeypatch, backend):
    # Even with a record: its own compaction may rewrite what the start put there.
    _write_spec(tmp_path, monkeypatch, PERSONA)
    provider = _kas_provider({"template://writer#prompt": PERSONA})
    provider.context_provider_type = PROVIDER_LABEL_BY_BACKEND[backend]
    msg = _turn(tmp_path, provider, fresh=False)
    assert f"{BLOCK}\n{PERSONA}\n[END AGENT SYSTEM PROMPT]" in msg


def test_a_claude_turn_after_a_compaction_does_not_repeat_the_envelope_prompt(
    tmp_path, monkeypatch
):
    # Claude Code keeps the session's system prompt through its compaction.
    _write_spec(tmp_path, monkeypatch, PERSONA)
    assert BLOCK in _turn(tmp_path, _claude_provider({}), fresh=False)
    msg = _turn(tmp_path, _claude_provider({"template://writer#prompt": PERSONA}), fresh=False)
    assert BLOCK not in msg
    assert PERSONA not in msg


HELD = {"template://writer#prompt": PERSONA}
WHOLE = f"{BLOCK}\n{PERSONA}\n[END AGENT SYSTEM PROMPT]"


def test_a_new_claude_conversation_carries_its_prompt_in_the_envelope_alone(tmp_path, monkeypatch):
    _write_spec(tmp_path, monkeypatch, PERSONA)
    # Control: an envelope that carried none leaves the prompt to the block.
    assert WHOLE in _turn(tmp_path, _claude_provider({}))
    first = _turn(tmp_path, _claude_provider(HELD))
    assert BLOCK not in first and PERSONA not in first


def test_a_resumed_claude_conversation_gets_the_prompt_once(tmp_path, monkeypatch):
    """The envelope of the resume carries it too, and may not be the one in force."""
    _write_spec(tmp_path, monkeypatch, PERSONA)
    first = _turn(tmp_path, _claude_provider(HELD))

    resumed = _turn(tmp_path, _claude_provider(HELD | _replayed(first)), resumed=True)
    assert resumed.count(WHOLE) == 1
    # It comes before the note that says it is the one in force.
    assert resumed.index(WHOLE) < resumed.index("The agent system prompt above is the one in force")

    later = _replayed(first, resumed, "a follow-up with no block")
    again = _turn(tmp_path, _claude_provider(HELD | later), resumed=True)
    assert BLOCK not in again and "is the one in force" not in again


def test_a_full_start_on_a_restored_claude_conversation_keeps_the_block(tmp_path, monkeypatch):
    """A replay owed to a restored session makes its turn a full start."""
    _write_spec(tmp_path, monkeypatch, PERSONA)
    msg = _turn(tmp_path, _claude_provider(HELD | _replayed("an earlier message")))
    assert msg.count(WHOLE) == 1


def test_a_resume_of_a_conversation_that_started_with_the_block_sends_none(tmp_path, monkeypatch):
    """A conversation whose envelope carried no prompt has the whole block at its start."""
    _write_spec(tmp_path, monkeypatch, PERSONA)
    first = _turn(tmp_path, _claude_provider({}))
    assert BLOCK not in _turn(tmp_path, _claude_provider(_replayed(first)), resumed=True)


@pytest.mark.parametrize("recorded", [True, False], ids=["envelope-has-it", "envelope-lacks-it"])
def test_a_resume_after_the_spec_changed_sends_the_prompt_as_it_is_now(
    tmp_path, monkeypatch, recorded
):
    _write_spec(tmp_path, monkeypatch, PERSONA)
    started = _turn(tmp_path, _claude_provider({}))
    changed = PERSONA + " Name the pull request of each."
    _write_spec(tmp_path, monkeypatch, changed)
    held = {"template://writer#prompt": changed} if recorded else {}

    resumed = _turn(tmp_path, _claude_provider(held | _replayed(started)), resumed=True)
    assert f"{BLOCK}\n{changed}\n[END AGENT SYSTEM PROMPT]" in resumed
    later = _replayed(started, resumed)
    assert BLOCK not in _turn(tmp_path, _claude_provider(held | later), resumed=True)
    # Changed back: the block shown last is the one that counts.
    _write_spec(tmp_path, monkeypatch, PERSONA)
    assert WHOLE in _turn(tmp_path, _claude_provider(held | later), resumed=True)


def test_a_resume_after_a_switch_of_agent_sends_the_new_agents_prompt(tmp_path, monkeypatch):
    _write_spec(tmp_path, monkeypatch, PERSONA)
    reviewer = "You are the reviewer. Name every blocking finding first."
    (tmp_path / ".kiro" / "agents" / "reviewer.json").write_text(
        json.dumps({"name": "reviewer", "prompt": reviewer}), encoding="utf-8"
    )
    started = _turn(tmp_path, _claude_provider({}))
    switched = _turn(
        tmp_path,
        _claude_provider({"template://reviewer#prompt": reviewer} | _replayed(started)),
        resumed=True,
        agent="reviewer",
    )
    assert f"{BLOCK}\n{reviewer}\n[END AGENT SYSTEM PROMPT]" in switched
    back = _turn(tmp_path, _claude_provider(HELD | _replayed(started, switched)), resumed=True)
    assert WHOLE in back


def test_a_resume_after_a_switch_to_the_default_agent_sends_its_contract(tmp_path, monkeypatch):
    _write_spec(tmp_path, monkeypatch, PERSONA)
    started = _turn(tmp_path, _claude_provider(HELD))
    switched = _turn(tmp_path, _claude_provider(_replayed(started)), resumed=True, agent="kirocrew")
    assert switched.startswith(f"{BLOCK}\nYou are ")
    later = _replayed(started, switched)
    assert not _turn(tmp_path, _claude_provider(later), resumed=True, agent="kirocrew").startswith(
        BLOCK
    )


@pytest.mark.parametrize("agent", ["kirocrew", None], ids=["named", "not-named"])
def test_a_resume_on_the_default_agent_sends_no_contract(tmp_path, monkeypatch, agent):
    """Its first message carried the contract. An older release worded it otherwise, and
    that alone sends nothing: the contract is large and changes often."""
    _write_spec(tmp_path, monkeypatch, PERSONA)
    started = _turn(tmp_path, _claude_provider({}), agent=agent)
    end = started.index("\n[END AGENT SYSTEM PROMPT]")
    older = f"{BLOCK}\nAn older contract.{started[end:]}"
    for shown in (_replayed(older), {}):
        resumed = _turn(tmp_path, _claude_provider(shown), resumed=True, agent=agent)
        assert f"{BLOCK}\n" not in resumed


def test_a_resume_on_a_fork_of_the_default_agent_sends_no_contract_either(tmp_path, monkeypatch):
    """Its spec carries the managed prompt, so it runs on that same contract."""
    _write_spec(tmp_path, monkeypatch, _NATIVE_PROMPT_STUB)
    started = _turn(tmp_path, _claude_provider({}))
    assert started.startswith(f"{BLOCK}\nYou are ")
    end = started.index("\n[END AGENT SYSTEM PROMPT]")
    older = f"{BLOCK}\nAn older contract.{started[end:]}"
    assert BLOCK not in _turn(tmp_path, _claude_provider(_replayed(older)), resumed=True)
    # One that ran on another agent since is sent it.
    moved = _replayed(older.replace("[CURRENT AGENT] writer", "[CURRENT AGENT] reviewer"))
    assert _turn(tmp_path, _claude_provider(moved), resumed=True).startswith(f"{BLOCK}\nYou are ")


def test_a_resumed_turn_that_names_no_agent_keeps_the_agent_of_the_conversation(
    tmp_path, monkeypatch
):
    """A channel session's wake names none, and its process may start on the default agent."""
    _write_spec(tmp_path, monkeypatch, PERSONA)
    started = _turn(tmp_path, _claude_provider(HELD))
    woken = _turn(tmp_path, _claude_provider(_replayed(started)), resumed=True, agent=None)
    assert WHOLE in woken
    # The same line in what a person said is not Crew's: the chat stays on its agent.
    plain = _turn(tmp_path, _claude_provider({}), agent=None)
    pasted = _turn(tmp_path, _claude_provider({}), fresh=False, compacted=False, said=started)
    assert "[CURRENT AGENT] writer" in pasted
    framed = f"[Hook context]\nx\n[End hook context]\n\n{started}"
    hooked = _turn(tmp_path, _claude_provider({}), fresh=False, compacted=False, said=framed)
    history = _replayed(plain, pasted, hooked)
    assert BLOCK not in _turn(tmp_path, _claude_provider(history), resumed=True, agent=None)


@pytest.mark.parametrize(
    ("before", "after"), [("writer", "kirocrew"), ("kirocrew", "writer")], ids=["reset", "picked"]
)
def test_the_first_turn_that_names_another_agent_after_a_wake_sends_its_prompt(
    tmp_path, monkeypatch, before, after, frozen_prompt_clock
):
    """``!ta off`` or ``!ta writer``, then a wake: the wake resumes the thread, so the
    message a person types next finds it live."""
    _write_spec(tmp_path, monkeypatch, PERSONA)
    started = _turn(tmp_path, _claude_provider({}), agent=before)
    provider = _claude_provider(_replayed(started))

    def follow_up(agent: str | None) -> str:
        return _turn(tmp_path, provider, fresh=False, compacted=False, agent=agent)

    woken = _turn(tmp_path, provider, resumed=True, agent=None)
    assert f"{BLOCK}\n" not in woken
    assert f"[CURRENT AGENT] {before}\n" in woken
    _sent(provider, woken)
    assert f"{BLOCK}\n" not in follow_up(before)

    typed = follow_up(after)
    assert typed.startswith(WHOLE if after == "writer" else f"{BLOCK}\nYou are ")
    assert typed.count("The agent system prompt above is the one in force") == 1
    # A turn that did not land leaves it to the next one.
    assert follow_up(after) == typed
    _sent(provider, typed)
    assert f"{BLOCK}\n" not in follow_up(after)
    assert f"{BLOCK}\n" not in follow_up(None)


@pytest.mark.parametrize(
    "spec", [{"prompt": PERSONA}, {}], ids=["the-same-prompt", "no-prompt-of-its-own"]
)
def test_an_agent_with_no_other_prompt_is_named_once(tmp_path, monkeypatch, spec):
    """No prompt goes out, and the name does: a later wake reads it to stay on that agent."""
    _write_spec(tmp_path, monkeypatch, PERSONA)
    (tmp_path / ".kiro" / "agents" / "reviewer.json").write_text(
        json.dumps({"name": "reviewer", **spec}), encoding="utf-8"
    )
    provider = _claude_provider(_replayed(_turn(tmp_path, _claude_provider({}))))
    _sent(provider, _turn(tmp_path, provider, resumed=True, agent=None))

    def follow_up() -> str:
        return _turn(tmp_path, provider, fresh=False, compacted=False, agent="reviewer")

    typed = follow_up()
    assert typed.startswith("[CURRENT DATE] ") and "[CURRENT AGENT] reviewer\n" in typed
    assert BLOCK not in typed and "is the one in force" not in typed
    _sent(provider, typed)
    assert "[CURRENT AGENT]" not in follow_up()
    woken = _turn(tmp_path, provider, resumed=True, agent=None)
    assert "[CURRENT AGENT] reviewer\n" in woken


@pytest.mark.parametrize("printed", ["", "build 12 is green"], ids=["alone", "behind-hook-text"])
def test_a_switch_on_the_turn_after_a_compaction_is_named(tmp_path, monkeypatch, printed):
    """That turn sends the new prompt with the rest of session start, and once. The name goes
    with it, also behind what a script hook prints: a later wake reads it to stay there."""
    _write_spec(tmp_path, monkeypatch, PERSONA)
    reviewer = "You are the reviewer."
    (tmp_path / ".kiro" / "agents" / "reviewer.json").write_text(
        json.dumps({"name": "reviewer", "prompt": reviewer}), encoding="utf-8"
    )
    provider = _claude_provider(_replayed(_turn(tmp_path, _claude_provider({}))))
    _sent(provider, _turn(tmp_path, provider, resumed=True, agent=None))

    typed = _turn(tmp_path, provider, fresh=False, agent="reviewer")
    assert f"{BLOCK}\n{reviewer}\n[END AGENT SYSTEM PROMPT]" in typed
    assert typed.count(f"{BLOCK}\n") == 1 and "[Skills:]" not in typed.split(BLOCK)[0]
    assert typed.count("[CURRENT AGENT] reviewer\n") == 1
    _sent(provider, asyncio.run(with_hook_context(typed, [printed] if printed else [])))
    woken = _turn(tmp_path, provider, resumed=True, agent=None)
    assert "[CURRENT AGENT] reviewer\n" in woken
    assert PERSONA not in woken


def test_a_wake_after_a_compaction_gets_the_prompt_of_the_agent_the_history_names(
    tmp_path, monkeypatch
):
    _write_spec(tmp_path, monkeypatch, PERSONA)
    provider = _claude_provider(_replayed(_turn(tmp_path, _claude_provider({}))))
    assert WHOLE in _turn(tmp_path, provider, fresh=False, agent=None)


def test_a_live_conversation_on_its_own_envelope_is_sent_no_second_prompt(tmp_path, monkeypatch):
    """Control: with no restored history, a chat that moves to another agent starts anew."""
    _write_spec(tmp_path, monkeypatch, PERSONA)
    provider = _claude_provider(HELD)
    _sent(provider, _turn(tmp_path, provider))
    later = _turn(tmp_path, provider, fresh=False, compacted=False, agent="kirocrew")
    assert f"{BLOCK}\n" not in later


@pytest.mark.parametrize(
    ("shown", "sent"),
    [(True, False), (False, True)],
    ids=["history-shows-it", "history-does-not"],
)
def test_a_claude_resume_after_a_compaction_trusts_the_envelope_beside_the_history(
    tmp_path, monkeypatch, shown, sent
):
    """The process that compacted may have gone on with its own envelope, an older one."""
    _write_spec(tmp_path, monkeypatch, PERSONA)
    history = _replayed(_turn(tmp_path, _claude_provider({} if shown else HELD)))
    msg = _turn(tmp_path, _claude_provider(HELD | history), resumed=True, compacted=True)
    assert (WHOLE in msg) is sent


def test_a_resumed_turn_that_did_not_land_leaves_the_prompt_to_the_next(tmp_path, monkeypatch):
    """That turn re-arms the re-injection with no compaction, so the system prompt can
    still be an earlier one. A real compaction later takes the envelope's."""
    _write_spec(tmp_path, monkeypatch, PERSONA)
    provider = _claude_provider(HELD | _replayed(_turn(tmp_path, _claude_provider(HELD))))
    resumed = _turn(tmp_path, provider, resumed=True)
    assert WHOLE in resumed
    _sent(provider, resumed, answered=False)

    owed = _turn(tmp_path, provider, fresh=False)
    assert WHOLE in owed
    _sent(provider, owed)

    assert BLOCK not in _turn(tmp_path, provider, fresh=False)


def test_a_resumed_session_nothing_was_replayed_to_still_owes_the_prompt(tmp_path, monkeypatch):
    """Its first turn was a slash command, which carries no context."""
    _write_spec(tmp_path, monkeypatch, PERSONA)
    assert WHOLE in _turn(tmp_path, _claude_provider(HELD | _replayed()), fresh=False)


def test_a_resume_on_another_harness_sends_no_prompt(tmp_path, monkeypatch):
    """Control: elsewhere the stored first message, or the engine, has the prompt."""
    _write_spec(tmp_path, monkeypatch, PERSONA)
    assert BLOCK not in _turn(tmp_path, _kas_provider({}), resumed=True)


def test_whitespace_around_a_held_prompt_does_not_repeat_it(tmp_path, monkeypatch):
    _write_spec(tmp_path, monkeypatch, f"\n  {PERSONA}  \n")
    msg = _turn(tmp_path, _kas_provider({"template://writer#prompt": PERSONA}))
    assert BLOCK not in msg
    assert PERSONA not in msg


@pytest.mark.parametrize("fresh", [True, False], ids=["session-start", "after-a-compaction"])
def test_a_spec_on_the_managed_pointer_keeps_the_block_beside_the_stub(
    tmp_path, monkeypatch, fresh
):
    # KAS is sent the stub for such a spec, so the block is the contract's one copy.
    from kiro_crew.agent import _NATIVE_PROMPT_STUB, _prompt_path

    _write_spec(tmp_path, monkeypatch, f"file://{_prompt_path()}")
    provider = _kas_provider({"template://writer#prompt": _NATIVE_PROMPT_STUB})
    msg = _turn(tmp_path, provider, fresh=fresh)
    # The block itself, not the contract's own mention of its marker.
    assert msg.count(f"{BLOCK}\n") == 1
    assert _NATIVE_PROMPT_STUB not in msg
