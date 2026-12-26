"""A chat asked to send its memories to another bot is told how from its own context.

The working path is ``propose_change`` with kind ``memory.send``
(:mod:`kiro_crew.change_card_memory_send`). A bot that only read its identity text
and its memory tools' descriptions found no mention of it, refused the ask, and
offered a paste file instead. Each text below is one a model reads before it
would call ``list_change_kinds``, so each must name the kind.
"""

from __future__ import annotations

from kiro_crew import crewmate_prompts
from kiro_crew.change_card_memory_send import KIND_MEMORY_SEND
from kiro_crew.mcp_mate_tool_list import _list_tools
from kiro_crew.mcp_tools.catalog import learn


def _names_memory_send(text: str) -> bool:
    return "propose_change" in text and KIND_MEMORY_SEND in text


def _description(tools: list[dict], name: str) -> str:
    return next(t["description"] for t in tools if t["name"] == name)


def test_bot_identity_names_memory_send():
    assert _names_memory_send(crewmate_prompts.text("conductor.mate_tools_identity"))


def test_bot_memory_tool_descriptions_name_memory_send():
    for name in ("memory_list", "propose_memory_changes"):
        assert _names_memory_send(_description(_list_tools(), name)), name


def test_memory_recall_description_names_memory_send():
    # memory_recall is how an ordinary chat finds ids, and its description reaches
    # every chat whatever prompt file it runs on.
    assert _names_memory_send(_description(learn.schemas(), "memory_recall"))
