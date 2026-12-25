"""The running turn's bounded, always-redacted reasoning for slot-detail reads."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from kiro_crew.context_management import cap_streaming_text
from kiro_crew.dashboard.redaction_audience import _in_full
from kiro_crew.security import StreamRedactor


@dataclass
class LiveThinking:
    """One turn's reasoning, always redacted in full."""

    text: str = ""
    stream: StreamRedactor = field(default_factory=StreamRedactor, repr=False)


def note_live_thinking(slot: Any, wire: str) -> None:
    """Add one ``chat_thinking`` frame to *slot*'s running-turn text."""
    if not wire:
        return
    live: LiveThinking = slot._live_thinking
    shown = _in_full(live.stream.feed, wire)
    live.text = cap_streaming_text(live.text + shown)


def flush_live_thinking(slot: Any) -> None:
    """Release safe text while preserving detector state at a thinking boundary."""
    live: LiveThinking = slot._live_thinking
    shown = _in_full(live.stream.release_at_boundary)
    live.text = cap_streaming_text(live.text + shown)


def clear_live_thinking(slot: Any) -> None:
    """Forget *slot*'s turn reasoning, at the start and end of a turn."""
    slot._live_thinking = LiveThinking()
