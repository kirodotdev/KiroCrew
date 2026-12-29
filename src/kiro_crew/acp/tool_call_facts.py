"""What one ACP frame says about a tool call, read field by field.

A ``tool_call`` and each ``tool_call_update`` may carry a ``status``, a ``kind``, the
``rawInput``, ``diff`` content blocks and ``locations``. The display events keep one
rendered text of these (:mod:`kiro_crew.acp._dispatch_parts`), so a reader that needs
the fields themselves reads them here. Both parsers (the shared one and
``AcpClient``'s) attach the result to their events as ``AcpEvent.tool_facts``, so the
two cannot drift apart.

A field the frame does not carry is ``None``: nothing is guessed, and a failure is
never read out of a text. The values are RAW, as the engine sent them. They stay in
the process, and a surface that shows one redacts it first
(``dashboard/crew_tool_data.py``).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Final

from kiro_crew.acp.types import EVENT_TOOL_CALL_FACTS, UPDATE_TOOL_CALL_UPDATE, AcpEvent

#: The ``status`` words ACP defines for a tool call.
ACP_TOOL_STATUSES: Final = frozenset({"pending", "in_progress", "completed", "failed"})
#: What :attr:`ToolCallFacts.status` holds for a word ACP does not define: the engine
#: spoke, so it replaces an earlier word, and what it said has no ACP name.
UNKNOWN_STATUS: Final = ""


@dataclass(frozen=True)
class ToolCallFacts:
    """One frame's fields of a tool call. ``None`` is a field the frame left out."""

    #: One of :data:`ACP_TOOL_STATUSES`, or :data:`UNKNOWN_STATUS`.
    status: str | None = None
    kind: str | None = None
    #: The ``rawInput`` object; ``None`` too when it is not an object.
    raw_input: dict[str, Any] | None = None
    #: ``(path, old text, new text)`` of each ``diff`` block; no old text is a new file.
    diffs: tuple[tuple[str | None, str | None, str | None], ...] | None = None
    #: ``(path, line)`` of each location.
    locations: tuple[tuple[str, int | None], ...] | None = None
    #: The frame's output is not all of what the tool printed: the gateway cut it, or
    #: the engine says it did.
    output_truncated: bool | None = None
    #: The UTF-8 bytes of the frame's whole output before the gateway's cut, redacted in
    #: full whatever the owner's setting, so the number does not change with it.
    #: ``None`` beside a true ``output_truncated`` when the engine cut it first.
    output_bytes: int | None = None

    def with_output(
        self,
        update: dict[str, Any],
        output: str,
        redacted: str,
        limit: int,
        *,
        full_bytes: int | None = None,
    ) -> ToolCallFacts:
        """These facts for a frame whose whole *output* the parser gave as *redacted*,
        shown up to *limit* characters. *full_bytes* is ``_full_bytes(output, redacted)``
        when the caller already has it."""
        cut_before_us = _engine_cut(update)
        if not cut_before_us and full_bytes is None:
            full_bytes = _full_bytes(output, redacted)
        return replace(
            self,
            output_truncated=cut_before_us or len(redacted) > limit,
            output_bytes=None if cut_before_us else full_bytes,
        )

    @property
    def stands_alone(self) -> bool:
        """Whether the frame says something no display event carries."""
        return self.status is not None or self.diffs is not None or self.locations is not None


def _full_bytes(output: str, redacted: str) -> int:
    """The UTF-8 bytes of *output* redacted in full. *redacted* is that text already,
    unless the pass that made it stood down for the owner's setting."""
    from kiro_crew.acp._dispatch_parts.surfaced_text import redact_text
    from kiro_crew.security.redaction_switch import always_scan, credential_pass_bypassed

    if credential_pass_bypassed():
        with always_scan():
            redacted = redact_text(output)
    return len(redacted.encode("utf-8", "replace"))


def _says_truncated(value: Any) -> bool:
    return isinstance(value, dict) and value.get("truncated") is True


def _engine_cut(update: dict[str, Any]) -> bool:
    """Whether the engine marked the output it sent as cut: on ``rawOutput``, on its
    ``metadata`` (OpenCode), on a ``Json`` item (kiro-cli), or on Claude Code's
    ``toolResponse``."""
    raw = update.get("rawOutput")
    if isinstance(raw, dict):
        if _says_truncated(raw) or _says_truncated(raw.get("metadata")):
            return True
        items = raw.get("items")
        if isinstance(items, list) and any(
            isinstance(item, dict) and _says_truncated(item.get("Json")) for item in items
        ):
            return True
    meta = update.get("_meta")
    claude = meta.get("claudeCode") if isinstance(meta, dict) else None
    return isinstance(claude, dict) and _says_truncated(claude.get("toolResponse"))


def _diffs(content: Any) -> tuple[tuple[str | None, str | None, str | None], ...] | None:
    if not isinstance(content, list):
        return None
    found = []
    for block in content:
        if not isinstance(block, dict) or block.get("type") != "diff":
            continue
        path, old, new = block.get("path"), block.get("oldText"), block.get("newText")
        if not (path or old or new):
            # kiro-cli v3 sends an empty block while it still builds the edit.
            continue
        found.append(
            (
                path if isinstance(path, str) else None,
                old if isinstance(old, str) else None,
                new if isinstance(new, str) else None,
            )
        )
    # An update that sends only output says nothing of the edits sent before it.
    return tuple(found) or None


def _locations(value: Any) -> tuple[tuple[str, int | None], ...] | None:
    if not isinstance(value, list):
        return None
    found = []
    for entry in value:
        path = entry.get("path") if isinstance(entry, dict) else None
        if not isinstance(path, str) or not path:
            continue
        line = entry.get("line")
        known = isinstance(line, int) and not isinstance(line, bool) and line >= 0
        found.append((path, line if known else None))
    return tuple(found)


def read_tool_call_facts(update: dict[str, Any]) -> ToolCallFacts:
    """The facts of one ``tool_call`` or ``tool_call_update`` *update*. Never raises."""
    status, kind, raw_input = update.get("status"), update.get("kind"), update.get("rawInput")
    return ToolCallFacts(
        status=(
            (status if status in ACP_TOOL_STATUSES else UNKNOWN_STATUS)
            if isinstance(status, str) and status
            else None
        ),
        kind=kind if isinstance(kind, str) and kind else None,
        raw_input=raw_input if isinstance(raw_input, dict) else None,
        diffs=_diffs(update.get("content")),
        locations=_locations(update.get("locations")),
    )


def facts_event(update: Any) -> AcpEvent | None:
    """The ``EVENT_TOOL_CALL_FACTS`` of a ``tool_call_update`` no display event is built
    from, or ``None`` when it says nothing of its call."""
    if not isinstance(update, dict) or update.get("sessionUpdate") != UPDATE_TOOL_CALL_UPDATE:
        return None
    call = update.get("toolCallId")
    facts = read_tool_call_facts(update)
    if not isinstance(call, str) or not call or not facts.stands_alone:
        return None
    return AcpEvent(kind=EVENT_TOOL_CALL_FACTS, tool_call_id=call, tool_facts=facts)
