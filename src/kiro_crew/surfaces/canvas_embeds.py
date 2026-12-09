"""Embeds: a live view of an artifact or a Bot's Dashboard, placed on a canvas.

An embed is stored the way a picture is: a JSON Canvas ``file`` node whose ``file``
is a pointer rather than the thing itself, marked ``shape: "embed"``. The pointer is
``artifact:<slug>`` or ``dashboard:<member slug>``. The editor resolves it and draws
the target live; the board never holds a copy, so it is always current.

This module checks a pointer's form (:func:`pointer`, pure), and tells the conductor
what an embed shows now (:func:`describe`, which reads the stores), so a question
about a dashboard on the board is answered from its real values.
"""

from __future__ import annotations

import re
from typing import Any

from kiro_crew.validation import ARTIFACT_SLUG_RE

#: How a node marks itself as an embed.
SHAPE = "embed"
#: A new embed's size when the step names none: a dashboard-sized card.
DEFAULT_W, DEFAULT_H = 640.0, 420.0
#: How much of an artifact's text the conductor is shown.
TEXT_LIMIT = 2000
#: How many of a dashboard's fields the conductor is shown.
FIELD_LIMIT = 40

#: A crew member's slug: the same rule ``members_parts.member_space`` validates by.
_MEMBER_SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,78}[a-z0-9])?\Z")


class EmbedError(ValueError):
    """An embed step that names no target, or one of an unusable form."""


def pointer(step: dict[str, Any]) -> str:
    """The pointer an ``embed`` step stores: ``artifact:<slug>`` or ``dashboard:<slug>``."""
    art, dash = step.get("artifact"), step.get("dashboard")
    if (art is None) == (dash is None):
        raise EmbedError('an embed names one target: "artifact": <slug> or "dashboard": <bot>')
    if art is not None:
        if not isinstance(art, str) or not ARTIFACT_SLUG_RE.match(art):
            raise EmbedError("artifact is an artifact's slug")
        return f"artifact:{art}"
    if not isinstance(dash, str) or not _MEMBER_SLUG_RE.match(dash):
        raise EmbedError("dashboard is a Bot's slug, as its Dashboard tab names it")
    return f"dashboard:{dash}"


def split(value: Any) -> tuple[str, str] | None:
    """``(kind, ref)`` for a stored pointer, or None when it is not one."""
    if not isinstance(value, str) or ":" not in value:
        return None
    kind, ref = value.split(":", 1)
    if kind == "artifact" and ARTIFACT_SLUG_RE.match(ref):
        return kind, ref
    if kind == "dashboard" and _MEMBER_SLUG_RE.match(ref):
        return kind, ref
    return None


def is_embed(n: Any) -> bool:
    """Whether *n* is an embed node."""
    return (
        isinstance(n, dict)
        and n.get("type") == "file"
        and n.get("shape") == SHAPE
        and split(n.get("file")) is not None
    )


def exists(value: str) -> bool:
    """Whether the target a pointer names is there to show. Reads the stores."""
    parsed = split(value)
    if parsed is None:
        return False
    kind, ref = parsed
    if kind == "artifact":
        from kiro_crew.artifacts import ArtifactNotFoundError, get_default_store

        try:
            get_default_store().get(ref)
        except ArtifactNotFoundError:
            return False
        return True
    return _member_name(ref) is not None


def _member_name(slug: str) -> str | None:
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.handlers.members_access import _member_names_for_slug

    names = _member_names_for_slug(KiroCrewConfig.load(), slug)
    return names[0] if len(names) == 1 else None


def _scalar(v: Any) -> str:
    text = v if isinstance(v, str) else repr(v)
    return " ".join(text.split())[:200]


def describe(value: str) -> str:
    """What an embed shows now, for the conductor to read. Reads the stores."""
    parsed = split(value)
    if parsed is None:
        return "not an embed"
    kind, ref = parsed
    if kind == "artifact":
        return _describe_artifact(ref)
    return _describe_dashboard(ref)


def _describe_artifact(slug: str) -> str:
    from kiro_crew.artifacts import ArtifactNotFoundError, get_default_store

    try:
        art = get_default_store().get(slug)
    except ArtifactNotFoundError:
        return f"artifact {slug!r}: no longer exists"
    head = f"artifact {art.name!r} ({art.kind})"
    if art.kind in ("markdown", "text", "json"):
        body = (art.content or "")[:TEXT_LIMIT]
        return f"{head}, its text:\n{body}"
    return f"{head}; its content is a page the person sees, not text you can read here"


def _describe_dashboard(slug: str) -> str:
    from kiro_crew import dashboard_agentic
    from kiro_crew.dashboard.handlers.agent_panel_dashboard import (
        _current_values,
        read_instance,
    )

    name = _member_name(slug)
    if name is None:
        return f"dashboard of Bot {slug!r}: no such Bot"
    instance = read_instance(slug, name)
    if instance is None:
        return f"dashboard of {name}: it has no page yet"
    values, written_at = _current_values(slug, name, instance)
    if values is None:
        return f"dashboard of {name}: its values could not be read just now"
    lines = [f"dashboard of {name}, its fields now:"]
    for field in sorted(values)[:FIELD_LIMIT]:
        v = values[field]
        shown = (
            _scalar(v)
            if isinstance(v, (str, int, float, bool)) or v is None
            else dashboard_agentic.fold_summary(v)
        )
        at = f" (written {written_at[field]})" if written_at.get(field) else ""
        lines.append(f"- {field}: {shown}{at}")
    return "\n".join(lines)
