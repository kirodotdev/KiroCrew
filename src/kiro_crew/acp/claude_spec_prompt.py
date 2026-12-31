"""A named agent's own spec prompt on the claude harness's ``_meta.systemPrompt``.

KAS ships a custom agent's ``prompt`` over the wire and kiro-cli reads it from the
agent file, so the model has it whoever drives the session. Claude Code reads no
Crew spec, so on that harness the prompt reached the model only through the
context builder's ``[AGENT SYSTEM PROMPT]`` block, and a caller that streams a
provider directly (an app's own agent runner) ran its agent with no prompt at all.

The envelope carries the resolved prompt: in place of Claude Code's coding
preset for a session with no tools, appended to it otherwise (claude-agent-acp
reads a string as the whole system prompt and an object as preset options). The
text is recorded as the session's native ``template://<agent>#prompt`` document,
which the context builder reads: the first message of a new conversation leaves out
the block the envelope holds, so the prompt is sent once. A resumed conversation can
still run on the system prompt it started with, so its turn carries the block unless
its history shows it (:func:`kiro_crew.session_head.history_holds`).
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def native_prompt_key(agent: str) -> str:
    """The native-document key a harness-held agent prompt is recorded under."""
    return f"template://{agent}#prompt"


def claude_spec_prompt(agent: object, spec: object, session_key: str, project: str | None) -> str:
    """*agent*'s own resolved spec prompt for a claude envelope, or ``""``.

    ``""`` for no agent or the shipped default (the context builder sends Crew's
    persona there), a prompt-less spec, the managed contract pointer, and a Bot's
    session (its essentials carry the prompt the record names), and a prompt left to
    the context block (:func:`_envelope_text`). A prompt with Crew's placeholders
    travels filled. The prompt is resolved through the context block's project-first and session-pin
    precedence, including its ``file://`` containment. A ``None`` *spec* (a withheld
    MCP array) is resolved by name through that same path.
    """
    # call-time: these load the agent and config stacks above the acp layer.
    from kiro_crew.agent_files import is_kirocrew_default_agent
    from kiro_crew.execution_context import read_session_execution

    if not isinstance(agent, str) or not agent or is_kirocrew_default_agent(agent):
        return ""
    try:
        execution = read_session_execution(session_key) if session_key else None
    except Exception:  # noqa: BLE001 - an unreadable record is not a Bot's
        execution = None
    if execution is not None and execution.member_id is not None:
        return ""
    raw, text = _resolved_spec_prompt(agent, spec, session_key, project)
    if not raw or not text:
        return ""
    return _envelope_text(agent, text, session_key)


def _resolved_spec_prompt(
    agent: str, spec: object, session_key: str, project: str | None
) -> tuple[str, str]:
    """Return the selected spec's raw prompt and contained resolved text.

    The spec path is selected once: a session pin first, then the project
    checkout's spec only when the checkout is trusted to choose a session's spec
    (``session_mcp._project_mcp_trusted``, the rule the session's tools and
    permissions follow), then the user level. An untrusted checkout's same-named
    spec yields the user-level spec, or no prompt when there is none. Passing that
    path to the block's reader keeps the prompt-less and managed gates on the same
    spec whose text reaches Claude.
    """
    # call-time: the context stack sits above the acp layer.
    from kiro_crew import context as ctx
    from kiro_crew.acp.session_mcp import _project_mcp_trusted, _project_spec_path_for
    from kiro_crew.agent import is_managed_prompt
    from kiro_crew.agent_discovery import _read_agent_spec
    from kiro_crew.agent_sdk import agent_specs
    from kiro_crew.context import ContextBuilder
    from kiro_crew.member_essential_context import read_template_spec

    try:
        spec_path = ctx.pinned_session_skill_spec(session_key)
        if spec_path is not None:
            selected = _read_agent_spec(spec_path, operation="agent_prompt", source="acp")
        else:
            # Trust is decided before any lookup, and an untrusted checkout is never
            # looked in: a second scan of it could see a spec the first one missed.
            lookup_project = project if project and _project_mcp_trusted(project) else None
            if project and lookup_project is None and _project_spec_path_for(agent, project):
                # The first-message block follows a checkout that declares the agent,
                # so a system prompt from elsewhere would be a second persona. This scan
                # only withholds: one that misses the spec leaves the user-level prompt.
                return "", ""
            resolved = read_template_spec(
                agent, lookup_project, operation="agent_prompt", source="acp"
            )
            if resolved is None:
                if project and lookup_project is None:
                    # The session's cached spec can be an untrusted checkout's, so with
                    # no admitted spec on disk there is no prompt to send.
                    return "", ""
                spec_path = None
                selected = spec if isinstance(spec, dict) else None
            else:
                spec_path, selected = resolved
        if not isinstance(selected, dict):
            return "", ""
        raw = agent_specs.spec_prompt(selected)
        if not isinstance(raw, str) or not raw.strip() or is_managed_prompt(raw):
            return "", ""
        if spec_path is None:
            # A file:// prompt is read only through a spec file the block can find.
            return ("", "") if raw.startswith("file://") else (raw, raw.strip())
        unread: list[Path] = []
        text = ContextBuilder._load_agent_prompt(
            agent, project, spec_path=spec_path, unread_out=unread
        )
    except Exception:  # noqa: BLE001 - the block reports its own read failures
        logger.warning("agent %s prompt not resolved; the session runs without it", agent)
        return "", ""
    if unread:
        logger.warning(
            "agent %s prompt file %s not used; the session runs without it", agent, unread[0]
        )
    return raw, text.strip() if isinstance(text, str) else ""


def _envelope_text(agent: str, text: str, session_key: str) -> str:
    """*text* as the envelope carries it, or ``""`` to leave it to the context block.

    A prompt carrying Crew's placeholders (``{bot_name}``, the sub-agent cap and the
    rest) travels as the block's own render on live readings, the text KAS's wire
    prompt carries, so a caller with no block (an app's own agent runner) gets it
    filled. Text the render only appends to (a conductor's sections) travels as
    written, as on KAS. A render that fails or comes out empty, and a pinned-memory
    prompt (its render records the intro as told), are left to the block.
    """
    from kiro_crew.acp.types import PROVIDER_LABEL_CLAUDE
    from kiro_crew.context_assembly import agent_spec, sections

    if sections.PINNED_MEMORY_TOKEN in text:
        return ""
    try:
        rendered = agent_spec.render_live_contract(agent, text, session_key, PROVIDER_LABEL_CLAUDE)
    except Exception:  # noqa: BLE001 - the block renders it on its own path
        logger.warning("agent %s prompt not rendered for %s", agent, session_key, exc_info=True)
        return ""
    if rendered.startswith(text):
        rest = rendered[len(text) :]
        if not rest or rest.startswith("\n"):
            return text
    return rendered.strip()


def system_prompt_meta(prompt: str, *, zero_tools: bool) -> str | dict[str, Any]:
    """The ``_meta.systemPrompt`` value carrying *prompt*.

    A session with no tools replaces Claude Code's coding preset, which tells the
    model to read files and run commands it does not have; any other keeps the
    preset and appends the prompt.
    """
    return prompt if zero_tools else {"append": prompt}
