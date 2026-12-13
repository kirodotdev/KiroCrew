"""Pure message construction for detached, tool-free post-stage reviews.

The model instructions and ordering are intentionally unchanged from the R5
TurnRunner implementation. This module makes that contract independently testable.
"""
from __future__ import annotations

from typing import Any


def build_review_messages(
    *, agent_prompt: str, runtime_mode_context: str, language_instruction: str,
    role: str, transcript: str, draft: str,
) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    if agent_prompt:
        messages.append({"role": "system", "content": agent_prompt})
    if runtime_mode_context:
        messages.append({"role": "system", "content": runtime_mode_context})
    if language_instruction:
        messages.append({"role": "system", "content": language_instruction})
    messages.append({
        "role": "system",
        "content": (
            f"Kiro BYO detached {role} pass. "
            "Check the draft against the turn transcript. Return only the final answer for the user. "
            + (
                "For verification, preserve the draft unless a material correctness, omission, or reasoning issue needs fixing. "
                if role == "verify" else
                "For final review, actively improve correctness, completeness, clarity, and reasoning where useful. "
            )
            + "Do not claim tools were used in this secondary stage and do not mention this stage. "
            + "Never add actions, file changes, command results, or facts that the turn transcript does not show; "
            "for long agentic work, keep the draft's account of what was actually done and only fix errors, gaps, or unclear conclusions."
        ),
    })
    if language_instruction:
        # Preserve the historical second language instruction, at the output boundary.
        messages.append({"role": "system", "content": language_instruction})
    messages.append({
        "role": "user",
        "content": f"TURN TRANSCRIPT:\n{transcript}\n\nDRAFT ANSWER:\n{draft}",
    })
    return messages


def format_review_transcript(messages: list[dict[str, Any]], *, max_chars: int = 48000) -> str:
    """Bounded rendering of an already privacy-projected transcript."""
    lines: list[str] = []
    # The final assistant draft is supplied separately to the reviewer.
    if messages and messages[-1].get("role") == "assistant":
        messages = messages[:-1]
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "message").upper()
        content = msg.get("content")
        text = ""
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            parts: list[str] = []
            for part in content:
                if not isinstance(part, dict):
                    continue
                if isinstance(part.get("text"), str):
                    parts.append(part["text"])
                elif part.get("type") == "image_url":
                    parts.append("[image input]")
            text = "\n".join(parts)
        if msg.get("tool_calls"):
            calls = []
            for call in msg.get("tool_calls") or []:
                if not isinstance(call, dict):
                    continue
                fn = call.get("function") if isinstance(call.get("function"), dict) else {}
                calls.append(f"{fn.get('name') or 'tool'}({fn.get('arguments') or ''})")
            if calls:
                text = (text + "\n" if text else "") + "TOOL CALLS: " + "; ".join(calls)
        if text:
            lines.append(f"{role}: {text}")
    rendered = "\n\n".join(lines)
    if len(rendered) > max_chars:
        # The current request is usually the first row. A tail-only excerpt
        # can make a reviewer contradict the user's actual objective.
        marker = "\n\n[middle turn context truncated; do not infer missing evidence]\n\n"
        if max_chars <= len(marker):
            return marker[:max(0, max_chars)]
        available = max_chars - len(marker)
        head = available // 3
        rendered = rendered[:head] + marker + rendered[-(available - head):]
    return rendered
