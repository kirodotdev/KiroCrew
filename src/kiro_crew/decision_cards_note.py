"""The decision card paragraph a Bot's own chat carries while the preview is on.

Without it a Bot holds the three ``decision_card`` tools and the ``decision-cards``
skill and never uses them: the reply contract tells it to end a question in an
``[OPTIONS:]`` line, the tools are deferred on Claude Code (listed by name only),
and the skills index ranks by use, so a skill never used falls past its budget.

The paragraph rides the ``[REPLY FORMAT RULES]`` guidance
(``turn.interactive_guidance``), which the engine is sent on a new chat, after a
compaction and after a restart. It is added only where a card can be opened: the
``decision_cards`` Feature Preview is on and the session is a Bot's own chat with the
owner, the same test the gateway's open route makes (``_caller_thread`` in
``dashboard/handlers/decision_cards.py``). With the preview off nothing is read and
nothing is added.

It says how to load the tools only for a harness that defers them: Claude Code
(``ToolSearch``), and KAS for an agent whose job-tool row does not keep them direct
(``load_resource`` or ``tool_load``, then ``tool_call``).
"""

from __future__ import annotations

from typing import Any, Final

#: The Feature Preview the decision card tools sit behind (``decision_cards.PREVIEW``).
PREVIEW: Final = "decision_cards"

#: The server the tools are on (``mcp_mate_tool_list.SERVER_NAME``).
SERVER: Final = "kirocrew-mate"

#: The tools, in the order the paragraph names them (``mcp_mate._DECISION_CARD_TOOLS``).
TOOLS: Final = ("decision_card", "decision_card_list", "decision_card_withdraw")

#: The paragraph, appended after the ``ask_question`` note.
GUIDANCE: Final = (
    "\n\n(Decision cards: this chat has the decision_card, decision_card_list and "
    "decision_card_withdraw tools. Decide yourself what is yours to decide; a card is "
    "only for what the owner must decide. When the owner must decide one thing that "
    "has one to four answers, and you can keep working without the answer, open a "
    "decision card. That includes a choice the owner says they will make later (a "
    "name, a version, a license, one of options you wrote): the card is where it "
    "waits for them, so open it even though they did not ask for one. For that decision this note comes before the [OPTIONS:] rules in "
    'CRITICAL RULES and above ("you MUST end your response with [OPTIONS: ...]", '
    '"put everything they need ... in it, above any [OPTIONS:] line") and before '
    "ask_question: ask it with the card alone, with no [OPTIONS:] line and no "
    "ask_question for it. Your reply may say in one sentence that a card waits for "
    "the owner, but never write the question or its answers again. Call "
    "decision_card_list first, and do not open a second card for a question already "
    "open. The owner reads the card without having read this chat: put the "
    "background they need in body_html, and keep one decision per card. Cards change "
    "where you ask, not how often: never ask for a confirmation you would not have "
    "asked for, and your approval mode (Trust, YOLO) still decides what you do "
    "without asking. Still ask in chat when you need the answer before you can go on "
    "(ask_question), when the answer is free text, or when you are following up on "
    "something the owner just said here. Never use a card for a tool approval, a "
    "permission, a sign-in or a credential. The answer arrives later in this chat as a "
    "[Decision card: <title>] message. Read the decision-cards skill (skill_search, "
    "action=read, key decision-cards) before your first card.)"
)

#: Claude Code lists a deferred MCP tool by name only, behind its ``ToolSearch``.
CLAUDE_LOAD: Final = (
    "\n(The decision card tools are deferred: load them with ToolSearch, query "
    '"select:' + ",".join(f"mcp__{SERVER}__{t}" for t in TOOLS) + '", then call them '
    "by those names.)"
)

#: KAS lists a deferred tool in its catalogue; a loader gives its executor id.
KAS_LOAD: Final = (
    "\n(The decision card tools are deferred: load each with load_resource or "
    "tool_load, whichever your tool list has, using the id the catalogue gives, then "
    "call it through tool_call with that same id.)"
)


def _load_line(provider_type: str | None, agent: str | None) -> str:
    """How this harness loads the tools when it defers them, else ``""``."""
    from kiro_crew.agent_sdk import backends as b
    from kiro_crew.agent_sdk.kas_tool_names import backend_of_provider_label

    backend = backend_of_provider_label(provider_type)
    if backend == b.ACP_BACKEND_CLAUDE:
        return CLAUDE_LOAD
    if backend == b.ACP_BACKEND_KAS:
        from kiro_crew.agent_sdk.tool_search import JOB_TOOLS

        direct = JOB_TOOLS.get(agent or "kirocrew", ())
        return "" if all(f"{SERVER}::{t}" in direct for t in TOOLS) else KAS_LOAD
    return ""


def note_for(
    session_key: str | None, agent: str | None, cfg: Any, provider_type: str | None = None
) -> str:
    """:data:`GUIDANCE` (and the harness's load line) for a Bot's own chat while the
    preview is on, else ``""``.

    *cfg* is the turn's loaded configuration; *provider_type* the session's provider
    label. Blocking file IO (the chat's binding, the Bot's file) only once the preview
    is on.
    """
    from kiro_crew.edition_locks import preview_on

    if not session_key or not agent or not preview_on(PREVIEW, cfg):
        return ""
    from kiro_crew.members import member_identity_for_session

    identity = member_identity_for_session(session_key)
    if identity is None:
        return ""
    # The Bot's own chat runs on the conductor (or the agent it is bound to), never on
    # an agent named after the Bot: the chat is the Bot's when its agent is that one.
    binding = (getattr(cfg, "agents", None) or {}).get(identity["name"])
    if binding is None:
        return ""
    from kiro_crew.mate_worker import member_chat_agent

    if agent != member_chat_agent(binding.kiro_agent):
        return ""
    return GUIDANCE + _load_line(provider_type, agent)
