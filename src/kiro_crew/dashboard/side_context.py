"""Build the message string for a side turn.

Reads parent state directly from ``slot.messages``; does NOT call
``context.build_message`` (kept off the main path for baseline parity).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kiro_crew.dashboard.chat_regenerate import opens_turn_without_person
from kiro_crew.dashboard.side_prompts import (
    build_side_format_prompt,
    build_side_system_prompt,
    side_boundary_prompt,
)
from kiro_crew.security import redact_credentials, redact_exfiltration_urls

if TYPE_CHECKING:
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.state import _ChatSlot


_PARENT_SNAPSHOT_HEADER = "[Main conversation history — read-only background]"
_PARENT_SNAPSHOT_FOOTER = "[End of main conversation history]"
_SIDE_HISTORY_HEADER = "[Side conversation so far]"
_SIDE_HISTORY_FOOTER = "[End of side conversation history]"
_MAX_PARENT_SNAPSHOT_CHARS = 32_000
_MAX_SIDE_HISTORY_CHARS = 32_000
_PARENT_LINE_TRUNCATE = 500
#: The most of the parent snapshot the rows of :func:`_automation_lines` may hold,
#: newlines included, as the main replay bounds its ``inject`` rows.
_MAX_PARENT_AUTOMATION_CHARS = _MAX_PARENT_SNAPSHOT_CHARS // 4


def _automation_lines(rows: list[dict], room: int) -> list[tuple[int, str]]:
    """The ``(index, line)`` of the newest rows that opened a turn without the person,
    as regenerate tells them (``opens_turn_without_person``), that
    fit *room* with a newline each, redacted as an assistant row is. The first that does
    not fit ends the walk, so every older one gives way."""
    lines: list[tuple[int, str]] = []
    for index, row in reversed(list(enumerate(rows))):
        if opens_turn_without_person(row):
            text = (row.get("content", "") or "")[:_PARENT_LINE_TRUNCATE]
            text, _ = redact_exfiltration_urls(text)
            line = f"Automation: {redact_credentials(text)[0]}"
            room -= len(line) + 1
            if room < 0:
                break
            lines.append((index, line))
    return lines


def _format_parent_snapshot(slot: _ChatSlot) -> str:
    """Render parent user/assistant turns as a text block; tool/error rows skipped.

    Iterates newest-first and accumulates under the char cap, then re-sorts
    so the block stays chronological. This keeps the *most recent* turns when
    the transcript exceeds the cap — a side follow-up almost always concerns
    what just happened, so dropping the tail would starve the model of exactly
    the relevant context. Mirrors
    ``_format_side_history``. The rows that opened a turn without the person then
    fill the room left, up to ``_MAX_PARENT_AUTOMATION_CHARS``, so they give way.
    """
    lines: list[tuple[int, str]] = []
    total = 0
    for index, entry in reversed(list(enumerate(slot.messages))):
        role = entry.get("role", "")
        if role not in ("user", "assistant"):
            continue
        label = "User" if role == "user" else "Assistant"
        text = entry.get("content", "") or ""
        text = text[:_PARENT_LINE_TRUNCATE]
        if role != "user":
            # Defence in depth. The restore path redacts `content` on load, so
            # slot.messages should already be clean here — but this block goes into
            # the side-chat PROMPT, which leaves the dashboard's own storage and is
            # persisted by kiro-cli into its session file. That is an egress path,
            # not an internal read, so it does not rely solely on an upstream
            # guarantee. Redaction is idempotent and this text is truncated to
            # _PARENT_LINE_TRUNCATE, so the cost is bounded.
            text, _ = redact_exfiltration_urls(text)
            text, _ = redact_credentials(text)
        line = f"{label}: {text}"
        if total + len(line) > _MAX_PARENT_SNAPSHOT_CHARS:
            break
        lines.append((index, line))
        total += len(line)
    room = min(_MAX_PARENT_AUTOMATION_CHARS, _MAX_PARENT_SNAPSHOT_CHARS - total)
    lines += _automation_lines(slot.messages, room)
    if not lines:
        return ""
    body = "\n".join(line for _, line in sorted(lines))
    return f"{_PARENT_SNAPSHOT_HEADER}\n{body}\n{_PARENT_SNAPSHOT_FOOTER}"


def _format_side_history(slot: _ChatSlot) -> str:
    """Render prior side turns as a transcript block (first-turn cold-start only).

    Excludes a trailing user message — ``build_side_message`` appends the
    current question separately.
    """
    if slot._side is None:
        return ""
    entries = slot._side.messages
    if entries and entries[-1].get("role") == "user":
        entries = entries[:-1]
    # Iterate reversed to keep the most recent turns under the cap;
    # re-reverse before join so chronological order is preserved.
    lines: list[str] = []
    total = 0
    for entry in reversed(entries):
        role = entry.get("role", "")
        if role not in ("user", "assistant"):
            continue
        label = "User" if role == "user" else "Assistant"
        text = entry.get("content", "") or ""
        text = text[:_PARENT_LINE_TRUNCATE]
        line = f"{label}: {text}"
        if total + len(line) > _MAX_SIDE_HISTORY_CHARS:
            break
        lines.append(line)
        total += len(line)
    if not lines:
        return ""
    lines.reverse()
    body = "\n".join(lines)
    return f"{_SIDE_HISTORY_HEADER}\n{body}\n{_SIDE_HISTORY_FOOTER}"


def build_side_message(
    slot: _ChatSlot,
    question: str,
    *,
    is_first_turn: bool,
    tools_available: bool = True,
    shell_available: bool = True,
    file_reads_available: bool = True,
    searches_available: bool = True,
    web_available: bool = True,
    cfg: KiroCrewConfig | None = None,
) -> str:
    """First turn: full envelope (instructions + format + parent + side history + question).
    Subsequent turns: bare question (kiro-cli session retains framing).

    ``tools_available``, ``shell_available``, ``file_reads_available``,
    ``searches_available`` and ``web_available`` pick the boundary prompt for
    the harness the turn runs on (:func:`side_prompts.side_boundary_prompt`).

    ``cfg`` feeds the reply-style block of the format contract
    (``side_prompts.build_side_format_prompt``); ``None`` omits that block.

    The first-turn envelope states that boundary TWICE on purpose: once inside
    the system envelope and again right before ``User:``, so the boundary is
    also the last instruction the model reads before the question, after the
    parent snapshot and side history.
    """
    question = question.strip()
    if not is_first_turn:
        return question
    boundary = side_boundary_prompt(
        tools_available=tools_available,
        shell_available=shell_available,
        file_reads_available=file_reads_available,
        searches_available=searches_available,
        web_available=web_available,
    )
    parts: list[str] = [
        build_side_system_prompt(
            tools_available=tools_available,
            shell_available=shell_available,
            file_reads_available=file_reads_available,
            searches_available=searches_available,
            web_available=web_available,
        ),
        # The rendering contract sits with the instructions, ahead of the
        # parent snapshot: it describes how THIS surface draws a reply, which
        # is framing, not history.
        build_side_format_prompt(cfg),
    ]
    parent_block = _format_parent_snapshot(slot)
    if parent_block:
        parts.append(parent_block)
    side_block = _format_side_history(slot)
    if side_block:
        parts.append(side_block)
    parts.append(boundary)
    parts.append(f"User: {question}")
    return "\n\n".join(parts)
