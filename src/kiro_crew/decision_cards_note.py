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

The paragraph names the ``decision-cards`` skill, so the same test puts that skill in
the chat's skill scope (:func:`scope_with_skill`, called by
``agent_discovery.session_skill_globs``). A chat reads only the skills its template
maps, and a template is written without knowing the preview, and may be one the owner
wrote. So no template maps this skill: the chat that gets the paragraph gets it.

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
TOOLS: Final = (
    "decision_card",
    "decision_card_list",
    "decision_card_withdraw",
)

#: The fourth, named only in a chat that lists it (``kiro_crew.command_picture_grant``).
PICTURE_TOOL: Final = "command_picture"

#: The catalog key of the skill the paragraph names.
SKILL: Final = "decision-cards"

#: The paragraph, appended after the ``ask_question`` note.
GUIDANCE: Final = (
    "\n\n(Decision cards: this chat has the decision_card, decision_card_list and "
    "decision_card_withdraw tools. Decide yourself what is yours to decide: cards "
    "change where you ask, not how often, and your approval mode (Trust, YOLO) still "
    "decides what you do without asking. But whatever waits on the owner (a decision, "
    "a go-ahead, a step they must do) MUST be an open decision card, also when you "
    "cannot go on without the answer or it follows what the owner just said. Give the "
    "1 to 4 likeliest answers; the owner can type another. Asking only in chat, "
    "needs_you, [OPTIONS:] or ask_question does not count. This note overrides "
    'CRITICAL RULES and rules above ("you MUST end your response with [OPTIONS: ...]", '
    '"put everything they need ... in it, above any [OPTIONS:] line"), ask_question, '
    "and any prompt or skill that has you ask in your reply; still make a "
    "work_ask_record. Only two exceptions: a tool approval, a permission, a sign-in or "
    "a credential (they have their own cards; never have the owner type a password or "
    "token into a card); a command the owner must run in their own terminal. "
    "One decision per card; call decision_card_list first and never open a second for an "
    "open question. The card stands on its own for someone who has not read this chat: "
    "the story behind the question, a picture of what decides it, and where each answer "
    "leads. A question about a picture carries the picture, by its path, in "
    "images: one only in this chat does not count. Your reply may say a card "
    "waits, but never repeats the question or its answers. Each needs_you line that "
    "waits on the owner has its open card, those two aside; update it in the turn the "
    "card is answered or withdrawn. A refused card is not open: fix what "
    "the refusal names and open it again. Only when that cannot help, ask in chat and "
    "say why. The answer arrives later as a [Decision card: <title>] message, maybe in "
    "the owner's own words: do what it says. One that says Not answered means the owner "
    "will not answer: never a yes or your recommended answer. Skip the step that needed "
    "it, do not open that card again, and go on with the rest. Read the decision-cards skill "
    "(skill_search, action=read, key decision-cards) before your next card, also when you "
    "read it earlier in this chat: an update may have changed it since. Never use a saved "
    "copy.)"
)

#: Said before the card's own rules, in a chat that lists :data:`PICTURE_TOOL`.
PICTURE_GUIDANCE: Final = (
    "Just before such a command, or one that waits for approval, when it changes something "
    "the owner cares about, call command_picture with that exact command. "
)
_BEFORE: Final = "One decision per card;"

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


def _load_line(provider_type: str | None, agent: str | None, tools: tuple[str, ...]) -> str:
    """How this harness loads the tools when it defers them, else ``""``."""
    from kiro_crew.agent_sdk import backends as b
    from kiro_crew.agent_sdk.kas_tool_names import backend_of_provider_label

    backend = backend_of_provider_label(provider_type)
    if backend == b.ACP_BACKEND_CLAUDE:
        return CLAUDE_LOAD
    if backend == b.ACP_BACKEND_KAS:
        from kiro_crew.agent_sdk.tool_search import JOB_TOOLS

        direct = JOB_TOOLS.get(agent or "kirocrew", ())
        return "" if all(f"{SERVER}::{t}" in direct for t in tools) else KAS_LOAD
    return ""


def bot_chat_agent(session_key: str | None, cfg: Any) -> str:
    """The agent *session_key* runs on when it is a Bot's own chat with the preview on,
    else ``""``.

    *cfg* is a loaded configuration. Blocking file IO (the chat's binding, the Bot's
    file) only once the preview is on.
    """
    from kiro_crew.edition_locks import preview_on

    if not session_key or not preview_on(PREVIEW, cfg):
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

    return member_chat_agent(binding.kiro_agent)


def _carries_note(session_key: str | None, agent: str | None, cfg: Any) -> bool:
    """Whether *session_key*, running *agent*, is a Bot's own chat with the preview on."""
    return bool(agent) and agent == bot_chat_agent(session_key, cfg)


def note_for(
    session_key: str | None, agent: str | None, cfg: Any, provider_type: str | None = None
) -> str:
    """:data:`GUIDANCE` (and the harness's load line) for a Bot's own chat while the
    preview is on, else ``""``.

    *cfg* is the turn's loaded configuration; *provider_type* the session's provider
    label. Blocking file IO as :func:`_carries_note` says.
    """
    if not _carries_note(session_key, agent, cfg):
        return ""
    if not _lists_picture(session_key or "", agent or "", provider_type):
        return GUIDANCE + _load_line(provider_type, agent, TOOLS)
    before, after = GUIDANCE.split(_BEFORE)
    return (
        f"{before}{PICTURE_GUIDANCE}{_BEFORE}{after}"
        f"{_load_line(provider_type, agent, (*TOOLS, PICTURE_TOOL))}"
    )


def _lists_picture(session_key: str, agent: str, provider_type: str | None) -> bool:
    """Whether this chat lists :data:`PICTURE_TOOL`, by the rule that lists it."""
    from kiro_crew.agent_sdk.kas_tool_names import backend_of_provider_label
    from kiro_crew.command_picture_grant import runs_unasked

    backend = backend_of_provider_label(provider_type)
    return backend is not None and runs_unasked(session_key, agent, backend)


def scope_with_skill(session_key: str, agent: str, globs: list[str]) -> list[str]:
    """*globs*, a session's skill scope, plus :data:`SKILL` where the paragraph goes.

    Asked on every read, so turning the preview off takes the skill away.
    """
    from kiro_crew.config import live
    from kiro_crew.config.loader import KiroCrewConfig

    if not _carries_note(session_key, agent, live.snapshot() or KiroCrewConfig.load()):
        return globs
    from kiro_crew.skills import skills_dir

    return [*globs, str(skills_dir() / SKILL / "SKILL.md")]
