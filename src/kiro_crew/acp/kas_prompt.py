"""The prompt text a KAS agent is handed: the ``prompt`` spelling, the ``file://`` path, and lite's brief.

Split out of :mod:`kiro_crew.acp.kas_agents`, which reads a ``file://`` prompt and
ships the text over the wire (:func:`kiro_crew.acp.kas_agents.resolve_prompt`).
Which resolved paths may be read is :mod:`kiro_crew.acp.kas_prompt_paths`.
"""

from __future__ import annotations

import logging
import os
import string
from pathlib import Path
from typing import Any

from kiro_crew.agent_files import LITE_AGENT_FILENAME
from kiro_crew.env import windows_twin_fills

logger = logging.getLogger(__name__)

_PROMPT_FILE_SCHEME = "file://"


def spec_prompt(spec: dict[str, Any]) -> Any:
    """*spec*'s prompt as written: ``prompt``, else kiro-cli's ``systemPrompt`` alias.

    kiro-cli reads both spellings into one field (``#[serde(rename = "prompt",
    alias = "systemPrompt")]``); ``prompt`` wins when both are set.
    """
    raw = spec.get("prompt")
    return spec.get("systemPrompt") if raw is None else raw


def expand_prompt_ref(ref: str) -> Path:
    """The ``file://`` *ref* with ``$VAR`` / ``${VAR}`` and ``~`` expanded, not resolved.

    Expanded as kiro-cli's v2 engine expands them (``file://$HOME/p.md``); an
    unset variable is left as written, so the path does not exist. Only a *ref*
    that is not already absolute is expanded: an absolute one is used as written,
    so a checked path handed on by the project-checkout rule
    (``acp.harness.kas.resolve_projected_spec``) cannot be changed by the
    gateway's environment after it was checked. The result may still be relative.

    Raises ``RuntimeError`` when ``~nosuchuser`` cannot be expanded.
    """
    candidate = Path(ref)
    if not candidate.is_absolute():
        candidate = Path(expand_ref_vars(ref)).expanduser()
    return candidate


def expand_ref_vars(ref: str) -> str:
    """*ref* with ``$VAR`` / ``${VAR}`` expanded; on Windows a missing ``HOME`` is ``USERPROFILE``.

    A process on Windows may have no ``HOME``, so ``$HOME`` would stay literal. When
    MCP args would fill it from its twin (:func:`kiro_crew.env.windows_twin_fills`),
    the reference is respelled ``${USERPROFILE}`` in the text, never set in
    ``os.environ``, and expanded once with every other name. An unset name stays
    as written. Each ``$$`` is doubled first, so ``Template`` hands it on unchanged
    and ``ntpath.expandvars`` reads it as a literal ``$``, as it does when ``HOME``
    is set.
    """
    if windows_twin_fills(os.environ).get("HOME"):
        ref = string.Template(ref.replace("$$", "$$$$")).safe_substitute(HOME="${USERPROFILE}")
    return os.path.expandvars(ref)


def prompt_file_spelling(ref: str, agents_dir: Path) -> Path:
    """The file a ``file://`` *ref* names, expanded (:func:`expand_prompt_ref`) and a
    relative one anchored to *agents_dir*, not resolved.

    Raises ``RuntimeError`` when ``~nosuchuser`` cannot be expanded.
    """
    candidate = expand_prompt_ref(ref)
    return candidate if candidate.is_absolute() else agents_dir / candidate


def prompt_file_path(ref: str, agents_dir: Path) -> Path:
    """The resolved file a ``file://`` *ref* names: :func:`prompt_file_spelling`, resolved.

    Raises ``OSError`` or ``RuntimeError`` when the path cannot be expanded
    (``~nosuchuser``) or resolved (a symlink loop).
    """
    return prompt_file_spelling(ref, agents_dir).resolve()


def with_managed_stub(
    custom_agents: list[dict[str, Any]],
    agent: str,
    spec: dict[str, Any],
    prompt_unread: list[Path],
) -> list[dict[str, Any]]:
    """*custom_agents* with the session's own entry sent the managed stub, when *spec*
    points at the managed contract file.

    The session-start ``[AGENT SYSTEM PROMPT]`` block carries the resolved contract
    for every spec whose prompt is the managed ``file://`` pointer, so that file's raw
    text on the wire would be a second copy with its placeholders unresolved. The stub
    is what the default agent and every healed fork send. Only the first entry, the
    session's own agent: a sub-agent target or the engine's helper gets no block.
    *prompt_unread* (the paths behind :func:`prompt_unread_notice`) is cleared when the
    stub is sent, since the session does not run on the pointer's file.
    """
    prompt = spec_prompt(spec)
    if not isinstance(prompt, str) or not prompt.startswith(_PROMPT_FILE_SCHEME):
        return custom_agents
    # call-time: ``kiro_crew.agent`` loads the config stack, needed only for a ``file://`` prompt.
    from kiro_crew.agent import _NATIVE_PROMPT_STUB, is_managed_prompt

    if not custom_agents or custom_agents[0].get("id") != agent or not is_managed_prompt(prompt):
        return custom_agents
    prompt_unread.clear()
    return [{**custom_agents[0], "prompt": _NATIVE_PROMPT_STUB}, *custom_agents[1:]]


def with_rendered_prompt(
    custom_agents: list[dict[str, Any]], agent: str, session_key: str, provider_label: str
) -> list[dict[str, Any]]:
    """*custom_agents* with the session's own entry sent its prompt with Crew's placeholders filled.

    The session-start ``[AGENT SYSTEM PROMPT]`` block renders a person's own prompt
    (``{bot_name}``, ``{{MAX_SUBAGENTS}}`` and the rest filled in) and is left out
    only when the prompt the engine holds is that text. So a prompt that carries
    placeholders reached the model twice, raw on the wire and filled in the block.
    The entry now carries the block's render on live readings, which the session
    start's own render equals unless a reading moved in between (then the block is
    sent, as before).

    Unchanged: another first entry, a default agent or the managed stub (the block
    is the contract), a render equal to the text or one whose block already leaves
    the text out (a shipped conductor's widget pointer), an empty render, and a
    session whose record names a Bot (its essentials compare the raw text).
    """
    # call-time: each loads the config stack or the context builder above this module.
    from kiro_crew.agent import is_managed_prompt
    from kiro_crew.agent_files import is_kirocrew_default_agent
    from kiro_crew.context_assembly import agent_spec
    from kiro_crew.execution_context import read_session_execution

    if not custom_agents or custom_agents[0].get("id") != agent:
        return custom_agents
    raw = custom_agents[0].get("prompt")
    if not isinstance(raw, str) or not raw.strip():
        return custom_agents
    if is_kirocrew_default_agent(agent) or is_managed_prompt(raw):
        return custom_agents
    try:
        rendered = agent_spec.render_live_contract(agent, raw, session_key, provider_label)
        rest = rendered[len(raw) :] if rendered.startswith(raw) else None
        if not rendered or (rest is not None and (not rest or rest.startswith("\n"))):
            return custom_agents
        execution = read_session_execution(session_key)
    except Exception:  # noqa: BLE001 - the raw text is the prompt it always sent
        logger.warning("agent %s prompt not rendered for %s", agent, session_key, exc_info=True)
        return custom_agents
    if execution is not None and execution.member_id is not None:
        return custom_agents
    return [{**custom_agents[0], "prompt": rendered}, *custom_agents[1:]]


def prompt_unread_notice(agent: str, paths: list[Path]) -> str:
    """The session-start notice for a ``file://`` prompt the session runs without, or ``""``.

    One text for every backend. KAS refuses a session whose prompt path is not
    allowed; the reader the other backends use skips such a file, so the text
    names that case too.
    """
    if not paths:
        return ""
    return (
        f"ℹ Agent {agent}'s prompt file {paths[0]} is missing, unreadable, empty or "
        "in a place Kiro Crew does not read prompts from, so this session runs on "
        "the backend's default prompt. Point the agent's prompt at a readable file "
        "to use your own."
    )


#: The prompt Crew's own background agent ``kirocrew-lite`` gets on KAS. It is the
#: ONLY agent that gets it (:data:`_KAS_FALLBACK_PROMPT_AGENTS`): lite runs small
#: system-issued text tasks (titles, summaries, tags, rephrases), so a short
#: "do exactly the request, nothing else" brief keeps those replies to their
#: format. Every other prompt-less spec -- a user's, an app's, a crewmate's
#: worker -- is a user-chosen agent, and on kiro-cli such a spec runs with
#: kiro-cli's own default prompt and nothing added. KAS behaves the same way when
#: the projected ``prompt`` is ``""``: the field is required on the wire (an
#: entry without it is refused as ``_kiro/customAgent/not_found`` and the session
#: falls back to KAS's ``vibe`` mode), but an empty string registers the agent
#: and its prompt adds nothing to KAS's own base prompt, as a non-empty one is
#: layered on top of it (measured live on kiro-cli 2.35.1). So those agents send
#: ``""`` and this text, which tells the model it has no tools, never reaches an
#: agent that has them.
_KAS_FALLBACK_PROMPT = """\
You are a Kiro Crew lightweight background worker. You are dispatched by the
system — never by a human in a chat — to perform one small, self-contained text
task per request: naming or summarizing a conversation, classifying or tagging
content, rephrasing a line, suggesting a short label, and similar. The specific
task is fully described in each request.

- Do exactly what the request asks, and only that. Treat its stated output
  format as binding: if it asks for a single line, a length limit, or JSON,
  return exactly that — no preamble, no explanation, no markdown fences unless
  the request asks for them.
- Be concise and deterministic. Prefer the shortest correct answer; add no
  commentary, caveats, or follow-up questions.
- You have no tools and touch no external state. Work only from the text in the
  request. If it is empty or unintelligible, return a minimal safe default (an
  empty string or a generic label) rather than guessing at length.
- This is not a conversation: no user to address, no session to remember. Each
  request stands alone.
"""

#: The agents that get :data:`_KAS_FALLBACK_PROMPT` when their spec has no
#: prompt: Crew's own background agent, by its id (``agent_files.LITE_AGENT_FILENAME``).
_KAS_FALLBACK_PROMPT_AGENTS = frozenset({Path(LITE_AGENT_FILENAME).stem})
