"""The task text a sub-agent spawn approval shows the person who answers it.

One string feeds every surface that asks: the dashboard card, the Telegram and
Discord prompts, the Slack DM card's title and the crew log's reason. Approve
starts the sub-agent with the WHOLE task, so the preview must say when it is
not the whole task, and must not carry characters that change how it reads.
"""

from __future__ import annotations

#: How much of the task the prompt shows.
TASK_PREVIEW_CHARS = 80

#: Shown in place of a task holding a control or format character (a bidi
#: override, a zero-width joiner), which could reorder or hide the text on screen.
TASK_HIDDEN = "task hidden: it holds characters that change how it reads"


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
    # Imported here: loading ``kiro_crew.messaging`` at import would pull the
    # channel stack into a dashboard start that runs no channel.
    from kiro_crew.messaging.approval_scan import _has_hidden_chars
    from kiro_crew.preview_text import clip_preview
    from kiro_crew.security import redact_credentials, redact_exfiltration_urls

    safe, _ = redact_exfiltration_urls(task)
    safe, _ = redact_credentials(safe)
    if _has_hidden_chars(safe):
        return f"{tool}({TASK_HIDDEN})"
    preview = clip_preview(safe, TASK_PREVIEW_CHARS)
    if preview == safe:
        return f"{tool}({safe})"
    missing = len(safe) - len(preview[:-1].rstrip())
    return f"{tool}({preview} [+{missing} characters not shown])"
