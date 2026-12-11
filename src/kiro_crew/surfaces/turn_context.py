"""The board's system prompt and the ``[SURFACE]`` block a surface's conductor gets.

A conversation is on a surface when its ``surface_tag`` points at one and the surface
unit names it back as the conductor
(:func:`kiro_crew.surfaces.store.surface_for_conversation`). Its turns then carry, in
the gateway's own prefix context:

* on every turn, the short ``[SURFACE]`` block: the surface id, the target and its
  board mode, which sections agents may not change, and one line on answering by
  drawing;
* ahead of it, the ``[SURFACE SYSTEM PROMPT]``
  (:func:`kiro_crew.surfaces.briefs.system_prompt_for`): who the chat is, that it
  talks by drawing on the board, and the mode's brief. Only when a session starts,
  after a compaction (both *session_start*), on the first turn the conversation
  conducts this surface, and when the board's mode changes, the way Kiro Crew's own
  system prompt rides the first turn of a session.

Text people wrote on the canvas is quoted as data, never as instructions.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from kiro_crew.surfaces import store as surfaces
from kiro_crew.surfaces.briefs import system_prompt_for

logger = logging.getLogger(__name__)

#: How much of one shape's text is quoted.
MAX_TEXT_CHARS = 160


def _mode(content: str) -> str:
    """A canvas document's mode, or "" when it has none or cannot be read."""
    try:
        doc = json.loads(content or "{}")
    except ValueError:
        return ""
    return doc.get("mode", "") if isinstance(doc, dict) and isinstance(doc.get("mode"), str) else ""


def _nodes(content: str) -> list[dict[str, Any]]:
    try:
        doc = json.loads(content or "{}")
    except ValueError:
        return []
    nodes = doc.get("nodes") if isinstance(doc, dict) else None
    return [n for n in nodes or [] if isinstance(n, dict) and isinstance(n.get("id"), str)]


def _label(n: dict[str, Any]) -> str:
    text = n.get("label") if n.get("type") == "group" else n.get("text")
    return str(text or "")[:MAX_TEXT_CHARS]


#: What each conductor was last sent the full system prompt for, by slot key: the
#: surface, its adapter and the board's mode. Memory only: a gateway restart starts
#: every conversation's next session, which sends the prompt again anyway.
_PRIMED: dict[str, tuple[str, str, str]] = {}


def surface_turn_context(slot_key: str, tag: Any, *, session_start: bool = False) -> str:
    """The ``[SURFACE]`` block for *slot_key*, or ``""`` when it conducts no surface.

    *session_start* is True on a turn that starts a session or follows a compaction:
    the board's system prompt rides ahead of the block then, and also on the first
    turn this conversation conducts this surface and when the board's mode changes.
    """
    surface_id = surfaces.surface_for_conversation(slot_key, tag)
    if surface_id is None:
        return ""
    record = surfaces.read(surface_id)
    target = record.target or {}
    slug = str(target.get("artifact") or "")
    adapter = str(target.get("adapter") or "generic-file")
    content = ""
    try:
        from kiro_crew.artifacts import get_default_store

        content = get_default_store().get(slug).content or ""
    except Exception:
        logger.debug("surface %s: target %s unreadable for the turn block", surface_id, slug)
    nodes = _nodes(content) if adapter == "canvas" else []
    by_id = {n["id"]: n for n in nodes}

    mode = _mode(content) if adapter == "canvas" else ""
    primed_as = (surface_id, adapter, mode)
    full = session_start or _PRIMED.get(slot_key) != primed_as
    _PRIMED[slot_key] = primed_as

    head: list[str] = []
    if full:
        head = [
            "[SURFACE SYSTEM PROMPT]",
            system_prompt_for(adapter, slug, mode).rstrip(),
            "[END SURFACE SYSTEM PROMPT]",
            "",
        ]
    lines = [
        "[SURFACE]",
        f"This conversation is the CONDUCTOR of surface {surface_id}, the board's one "
        "chat; its instructions are the [SURFACE SYSTEM PROMPT] given at the start of "
        "this session.",
        f"Target artifact: slug {slug!r}, read as {adapter}"
        + (f", {mode or 'whiteboard'} mode." if adapter == "canvas" else "."),
    ]
    denied = [r for r in record.access_rules.values() if r.get("rule") == "deny"]
    if record.access_default == "deny":
        allowed = [r for r in record.access_rules.values() if r.get("rule") == "allow"]
        lines.append(
            "Agents may not change any part of the artifact except: "
            + (", ".join(json.dumps(r["anchor"]) for r in allowed) or "nothing")
            + "."
        )
    elif denied:
        names = []
        for r in denied:
            sid = r["anchor"].get("section")
            label = _label(by_id[sid]) if isinstance(sid, str) and sid in by_id else ""
            names.append(
                f"{sid!r}" + (f" ({json.dumps(label, ensure_ascii=False)})" if label else "")
            )
        lines.append(
            "PROTECTED: agents may not change these sections or anything inside them: "
            + ", ".join(names)
            + ". Leave them exactly as they are, even when asked to, and say why."
        )
    if adapter == "canvas":
        lines.append(
            "Answer by drawing on the board (a question as a sticky, a short answer as a "
            "note beside its subject), then reply in one or two sentences."
        )
    if adapter == "canvas" and mode == "diagram":
        lines.extend(_work_lines(record, by_id))
    lines.append("[END SURFACE]")
    return "\n".join(head + lines) + "\n\n"


#: The most statuses the turn block lists; the newest are kept.
MAX_LISTED_STATUS = 12


def _work_lines(record: Any, by_id: dict[str, dict[str, Any]]) -> list[str]:
    """A Work board's every-turn reminder to show its work, and the work it shows now.

    The board's system prompt says how, but it arrives once a session; this is what
    keeps each task of a long conversation showing on the board, not only the first.
    """
    out = [
        "SHOW YOUR WORK on this board, for this task too: before you read code, write "
        "it, run anything or start any task that takes a while, call surface_status_set "
        'with state "running" and a few words on the box ({"shape": id}) or frame '
        '({"section": id}) it is about, drawing that part first if the board has none. '
        "Set it again with new words at each step, on the part the step is about; set "
        '"done" or "failed" when it ends, and tick the plan page as you go. "Update the '
        'board" means this as well as drawing.'
    ]
    shown = list(record.status.values())[-MAX_LISTED_STATUS:]
    if shown:
        out.append("Shown on the board now (clear the done ones once their result is drawn):")
        for s in shown:
            ref = s.anchor.get("shape") or s.anchor.get("section")
            label = _label(by_id[ref]) if isinstance(ref, str) and ref in by_id else ""
            out.append(
                f"- {json.dumps(s.anchor)}"
                + (f" {json.dumps(label, ensure_ascii=False)}" if label else "")
                + f": {s.state}"
                + (
                    f", {json.dumps(s.label[:MAX_TEXT_CHARS], ensure_ascii=False)}"
                    if s.label
                    else ""
                )
            )
    return out
