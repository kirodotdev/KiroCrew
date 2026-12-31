"""The task text a sub-agent spawn approval shows the person who answers it.

One string feeds every surface that asks: the dashboard card, the Telegram and
Discord prompts, the Slack DM card's title and the crew log's reason. Approve
starts the sub-agent with the WHOLE task, so the preview must say when it is
not the whole task, and must not carry characters that change how it reads. The
dashboard card opens the whole text of a cut one (:func:`whole_text_of`).
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from contextlib import AbstractContextManager
from contextvars import ContextVar

#: How much of the task the prompt shows.
TASK_PREVIEW_CHARS = 80

#: Shown in place of a task holding a control or format character (a bidi
#: override, a zero-width joiner), which could reorder or hide the text on screen.
TASK_HIDDEN = "task hidden: it holds characters that change how it reads"

#: How much of a cut task the dashboard card can open.
WHOLE_TEXT_CHARS = 32_000

#: What :func:`card_opens` holds for the prompt that is being raised.
_whole_text: ContextVar[str] = ContextVar("spawn_whole_text", default="")


def _screened(task: str) -> str:
    """*task* redacted; ``""`` when it holds a character that changes how it reads."""
    # Imported here: loading ``kiro_crew.messaging`` at import would pull the
    # channel stack into a dashboard start that runs no channel.
    from kiro_crew.messaging.approval_scan import _has_hidden_chars
    from kiro_crew.security import redact_credentials, redact_exfiltration_urls

    safe, _ = redact_exfiltration_urls(task)
    safe, _ = redact_credentials(safe)
    return "" if _has_hidden_chars(safe) else safe


def openable_text(task: str) -> str:
    """What the dashboard card can open of *task*, at most :data:`WHOLE_TEXT_CHARS`.

    ``""`` for a task the prompt already shows whole, or shows no part of.
    """
    from kiro_crew.preview_text import clip_preview

    safe = _screened(task)
    if clip_preview(safe, TASK_PREVIEW_CHARS) == safe:
        return ""
    left_out = len(safe) - WHOLE_TEXT_CHARS
    if left_out > 0:
        return f"{safe[:WHOLE_TEXT_CHARS]}… [+{left_out} characters not shown]"
    return safe


@contextlib.contextmanager
def card_opens(text: str) -> Iterator[None]:
    """While its prompt is raised, let the dashboard card open *text*."""
    token = _whole_text.set(text)
    try:
        yield
    finally:
        _whole_text.reset(token)


def whole_text_of(task: str) -> AbstractContextManager[None]:
    """:func:`card_opens` for the :func:`openable_text` of *task*."""
    return card_opens(openable_text(task))


def whole_text() -> str:
    """What the card being raised here opens; ``""`` for any other prompt."""
    return _whole_text.get()


def spawn_approval_reason(task: str, tool: str = "spawn_run") -> str:
    """``spawn_run(<preview>)`` for *task*, redacted, screened, then clipped.

    The screen reads the whole redacted task, not just the part shown, so a
    character past the cut still hides it. A cut preview ends in `` …`` and
    names how many characters it leaves out, inside the parentheses so the
    dashboard's parser (``website/src/utils/spawnApprovalText.ts``) still takes
    the task as the text before the one final ``)``. *tool* names the call for
    another start that asks through the same prompt: a workflow the model starts
    (``dashboard/handlers/workflow_start_ask.py``) passes ``workflow_run``.
    """
    from kiro_crew.preview_text import clip_preview

    safe = _screened(task)
    if task and not safe:
        return f"{tool}({TASK_HIDDEN})"
    preview = clip_preview(safe, TASK_PREVIEW_CHARS)
    if preview == safe:
        return f"{tool}({safe})"
    missing = len(safe) - len(preview[:-1].rstrip())
    return f"{tool}({preview} [+{missing} characters not shown])"
