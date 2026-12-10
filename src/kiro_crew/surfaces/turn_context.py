"""The ``[SURFACE]`` block: what a surface's conductor is told each turn.

A conversation is on a surface when its ``surface_tag`` points at one and the surface
unit names it back as the conductor
(:func:`kiro_crew.surfaces.store.surface_for_conversation`). Each of its turns then
carries this block in the gateway's own prefix context:

* that the conversation is the surface's conductor;
* the surface id, the target, and which sections agents may not change;
* the surface brief for the target's type (:mod:`kiro_crew.surfaces.briefs`).

It is sent every turn rather than once, because the brief is what keeps the agent
working on the artifact instead of answering beside it, and a compaction would
otherwise drop it. Text people wrote on the canvas is quoted as data, never as
instructions.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from kiro_crew.surfaces import store as surfaces
from kiro_crew.surfaces.briefs import brief_for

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


def surface_turn_context(slot_key: str, tag: Any) -> str:
    """The ``[SURFACE]`` block for *slot_key*, or ``""`` when it conducts no surface."""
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

    lines = [
        "[SURFACE]",
        f"This conversation is the CONDUCTOR of surface {surface_id}: the person's "
        "one chat about the whole artifact. It is also the artifact's companion chat: "
        "when the person presses Submit, answer the artifact's comments as the companion "
        "chat does. Earlier messages here may come from before the artifact was a "
        "surface; work on it as the instructions below say. For a big task, send parts of it to "
        "workers and write what they bring back to the artifact yourself: only you can "
        "change it.",
        f"Target artifact: slug {slug!r}, read as {adapter}.",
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
    lines.append("")
    lines.append(brief_for(adapter, slug, _mode(content) if adapter == "canvas" else ""))
    lines.append("[END SURFACE]")
    return "\n".join(lines) + "\n\n"
