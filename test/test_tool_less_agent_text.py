"""What a prompt for an agent that mounts no tool leaves out.

``kirocrew-lite`` writes a workflow's script and ``kirocrew-guest`` answers a channel
guest. Neither can load a tool, recall memory or run ``aws``, so the blocks that teach
those stay out of their messages. Every other agent keeps them.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import member_essential_context_helpers
import pytest

from kiro_crew import agent, agent_files
from kiro_crew.acp.types import PROVIDER_LABEL_BY_BACKEND, PROVIDER_LABEL_KAS
from kiro_crew.context import ContextBuilder, _resolve_caps
from kiro_crew.context_assembly import budget
from kiro_crew.context_assembly.tool_names import tool_names_block
from kiro_crew.learn import LessonStore
from kiro_crew.memory import MemoryStore
from kiro_crew.memory_provider import chokepoints, render
from kiro_crew.memory_provider.contract import MemoryItem

pytestmark = pytest.mark.usefixtures("ample_host_resources", "close_skills_loaders")

_AUTHOR = "kirocrew-lite"
_GUEST = "kirocrew-guest"
_EXTRACTOR = "kirocrew-knowledge"
#: The openers of the blocks that teach a tool.
_TOOL_TEXT = ("[TOOL NAMES]", "[Memory tools]", "[AWS ACCESS]")

env = member_essential_context_helpers.env


@pytest.fixture
def builder(tmp_path) -> ContextBuilder:
    return ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "memory"),
        lessons=LessonStore(base_dir=tmp_path / "lessons"),
    )


def _author_message(builder: ContextBuilder, name: str, **owner) -> str:
    """A fresh workflow authoring turn's message, as ``WorkflowScope.prompt`` asks for it."""
    message, _ = builder.build_message(
        "Author the workflow for this task: check three files.",
        True,
        "wf-author:run-1:a1",
        interactive=False,
        agent=name,
        runtime_source="workflow",
        provider_type=PROVIDER_LABEL_KAS,
        **owner,
    )
    return message


def _guest_message(builder: ContextBuilder, name: str, prompt_agent: str | None = None) -> str:
    """A channel guest's first message: a minimal start."""
    message, _ = builder.build_message(
        "What are your opening hours?",
        True,
        "wecom:group:7:guest",
        agent=name,
        prompt_agent=prompt_agent,
        runtime_source="wecom",
        minimal_context=True,
        provider_type=PROVIDER_LABEL_KAS,
    )
    return message


def test_the_names_are_the_shipped_specs_that_mount_no_tool():
    agent.rebuild_agent_config()
    folder = agent.kiro_agents_dir_path()
    specs = {
        name[: -len(".json")]: json.loads((folder / name).read_text(encoding="utf-8"))
        for name in agent_files.OWNED_KIRO_AGENT_FILES
        if (folder / name).is_file()
    }

    unarmed = {name for name, spec in specs.items() if spec["tools"] == []}
    assert unarmed == agent_files.TOOL_LESS_AGENT_NAMES == {_AUTHOR, _GUEST, _EXTRACTOR}


@pytest.mark.parametrize("label", sorted(set(PROVIDER_LABEL_BY_BACKEND.values())))
def test_no_harness_block_teaches_them_to_call_a_tool(label):
    assert [name for name in (_AUTHOR, _GUEST, _EXTRACTOR) if tool_names_block(label, name)] == []
    assert tool_names_block(label, "kirocrew")


def test_a_workflow_authors_message_teaches_no_tool(builder):
    message = _author_message(builder, _AUTHOR)

    assert [opener for opener in _TOOL_TEXT if opener in message] == []
    # What it can use stays: the rules for its reply, the date and its request.
    assert "[CRITICAL RULES" in message
    assert "[CURRENT DATE]" in message
    assert message.endswith("Author the workflow for this task: check three files.")


def test_the_same_turn_on_an_agent_with_tools_keeps_them_all(builder):
    message = _author_message(builder, "kirocrew")

    assert [opener for opener in _TOOL_TEXT if opener in message] == list(_TOOL_TEXT)


def test_a_channel_guests_message_teaches_no_tool(builder):
    assert [opener for opener in _TOOL_TEXT if opener in _guest_message(builder, _GUEST)] == []
    assert "[TOOL NAMES]" in _guest_message(builder, "kirocrew")


def _owner_wrote_the_default_prompt() -> str:
    path = agent._user_prompt_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("Answer for the bicycle shop.\n", encoding="utf-8")
    return "kirocrew"


def _owner_wrote_a_named_agent() -> str:
    folder = agent.kiro_agents_dir_path()
    folder.mkdir(parents=True, exist_ok=True)
    spec = {"name": "shop-helper", "prompt": "Answer for the bicycle shop.", "tools": ["fs_read"]}
    (folder / "shop-helper.json").write_text(json.dumps(spec), encoding="utf-8")
    return "shop-helper"


@pytest.mark.parametrize("wrote", [_owner_wrote_the_default_prompt, _owner_wrote_a_named_agent])
def test_a_guests_message_keeps_the_prompt_the_owner_wrote_and_teaches_no_tool(builder, wrote):
    owners = wrote()

    message = _guest_message(builder, _GUEST, prompt_agent=owners)

    assert "[AGENT SYSTEM PROMPT]\nAnswer for the bicycle shop." in message
    assert f"[CURRENT AGENT] {owners}\n" in message
    assert [opener for opener in _TOOL_TEXT if opener in message] == []


def test_a_workflow_author_still_reads_stored_memory_word_for_word(builder):
    """The words of a stored line are the owner's, even where they name a tool."""
    stored = "- Bicycle shop site; call memory_recall for more"
    builder.memory.write_projects(f"# Active Projects\n{stored}")

    assert stored in _author_message(builder, _AUTHOR)


def test_a_bots_workflow_author_reads_its_documents_without_the_recall_note(env):
    owner = {"memory_store": env.store, "member": env.member, "project": str(env.project)}
    spec = env.project / ".kiro" / "agents" / f"{_AUTHOR}.json"
    spec.write_text(json.dumps({"name": _AUTHOR, "tools": []}), encoding="utf-8")

    author, armed = (_author_message(env.builder, name, **owner) for name in (_AUTHOR, "kirocrew"))

    assert "Preference anchor" in author
    for note in (
        "Your long-term memory is scoped to this member.",
        "For a specific earlier fact, decision or experience, call memory_recall",
    ):
        assert note in armed
        assert note not in author


@pytest.mark.parametrize("name", [_AUTHOR, "kirocrew"])
def test_the_message_after_a_compaction_follows_the_same_rule(builder, name):
    builder.memory.write_projects("# Active Projects\n- Bicycle shop site")

    message, _ = builder.build_message(
        "Go on.",
        False,
        "dashboard:tab-1",
        agent=name,
        needs_reinjection=True,
        provider_type=PROVIDER_LABEL_KAS,
    )

    assert "[REINJECTED AFTER COMPACTION" in message
    assert ("[TOOL NAMES]" in message) is (name == "kirocrew")
    assert ("[Memory tools]" in message) is (name == "kirocrew")
    assert ("[AWS ACCESS]" in message) is (name == "kirocrew")


@pytest.mark.parametrize("answers", [True, False])
@pytest.mark.parametrize("recalls", [True, False])
def test_a_replacing_providers_pointer_follows_the_same_rule(monkeypatch, answers, recalls):
    found = [MemoryItem(id="finding-1", kind="finding", text="The shop opens at nine.")]
    monkeypatch.setattr(
        render, "fetch_context", lambda *a: (found, "") if answers else ([], "timeout")
    )
    monkeypatch.setattr(chokepoints, "_crew_documents_parts", lambda *a: None)
    monkeypatch.setattr(render, "provider_name", lambda route: "Elsewhere")
    monkeypatch.setattr(render, "scope_for", lambda *a, **k: SimpleNamespace(project=None))
    blocks = budget.ContextParts(recalls=recalls)

    chokepoints.replace_session_parts(
        blocks,
        SimpleNamespace(provider=None),
        memory_store=None,
        session_key=None,
        execution_context=None,
        project=None,
        query_text="",
        caps=_resolve_caps(None),
        include_memory=True,
        include_lessons=True,
    )
    text = "".join(blocks.parts)

    assert ("[Memory tools]" in text) is recalls
    assert ("The shop opens at nine." in text) is answers
