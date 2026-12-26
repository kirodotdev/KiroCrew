"""Expand a leading ``@prompt`` mention in a cron job's message.

A dashboard chat turn replaces ``@name rest`` with the named prompt or SOP and
appends ``rest`` (``chat_turn.prompt_assembly``). A cron fire sends the job's
message to the provider without a chat turn, so a job whose message begins
``@agent-sop:<name>`` ran the literal tag. This applies the same expansion at the
fire.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

logger = logging.getLogger("kiro_crew.cron")


async def expand_cron_prompt_mention(
    message: str,
    project_dir: str | None,
    *,
    job_id: str,
    job_name: str,
    app_owned: bool = False,
    session_key: str | None = None,
) -> str:
    """Return *message* with a leading ``@name`` mention expanded, else unchanged.

    The audit event names *session_key*, the session the run or sequence step
    executes on, so ``kirocrew security events --caller`` finds it; without one it
    names the job's ``cron:<id>`` key.

    An app's job (*app_owned*) runs as written: an app-authored chat turn expands no
    mention either, so an app cannot pull an owner's saved prompt into its own run.

    *project_dir* is the directory the run's agent session starts in, which is where
    a ``.kiro/prompts`` project prompt is looked up, as a chat turn looks in its
    slot's project. An unknown name keeps the message as written, because a message
    that begins with ``@`` for another reason ("@here ...") ran that way before. A
    prompt the sensitive-path check refuses, or one over the size limit, is logged
    and also leaves the message as written.

    The file reads run on a worker thread, as they do for a chat turn.
    """
    if app_owned or not message.startswith("@"):
        return message
    # Through the runner: it is the one import path to a chat-turn owner.
    from kiro_crew.dashboard.chat_runner import _resolve_prompt_mention

    expanded, status, _chip = await asyncio.to_thread(
        _resolve_prompt_mention, message, Path(project_dir) if project_dir else None
    )
    mention = message.split(None, 1)[0]
    # Every status is audited, not_found included: the no-link read refusal
    # reports as not_found, and the chat path logs it the same way.
    try:
        from kiro_crew import cron as seams  # the facade holds the patched names

        seams.sel.sel().log_tool_invocation(
            session_key=session_key or f"cron:{job_id}",
            tool_name="prompt_expansion",
            tool_kind="prompt",
            outcome=status,
            metadata={"mention": mention},
        )
    except Exception:
        logger.debug("SEL logging failed in cron prompt expansion", exc_info=True)
    if status == "not_found":
        # Silent apart from the audit event: "@here ..." is not a prompt.
        return message
    if status != "ok":
        logger.warning(
            "Cron '%s': prompt %s was not expanded (%s); the message runs as written",
            job_name,
            mention,
            status,
        )
    return expanded


def typed_beside_mention(expanded: str) -> str | None:
    """The words typed beside the mention when *expanded* is a package prompt, else None.

    A package's prompt body comes back as a ``SegmentedPrompt`` whose body is
    injected and whose user segment is the typed words, as on a chat turn.
    """
    from kiro_crew.prompt_segments import SOURCE_USER, SegmentedPrompt

    if not isinstance(expanded, SegmentedPrompt):
        return None
    return "".join(text for source, text in expanded.segments if source == SOURCE_USER)


def body_as_context(full_message: str, typed: str | None) -> str:
    """*full_message* with a package prompt's body as context, but the typed words.

    ``build_message`` marks the whole request as the person's; the chat path
    re-segments it so a picture the body names stays a path. None leaves it as built.
    """
    if typed is None:
        return full_message
    # Through the runner: it is the one import path to a chat-turn owner.
    from kiro_crew.dashboard.chat_runner import _context_but_typed_words

    return _context_but_typed_words(full_message, typed)
