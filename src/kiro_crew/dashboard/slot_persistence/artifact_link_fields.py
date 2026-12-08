"""The slot metadata fields that link a chat to an artifact and its surface.

``artifact`` names the artifact a chat is bound to, and ``surface_tag`` names the
surface the chat belongs to (``surfaces.tag``). Both values reach every connected
client, so both are re-validated when a line is read back. ``metadata_codec`` lists
these fields with the others; new rules about how a chat's artifact link is stored
or read back belong here.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from kiro_crew.surfaces.tag import surface_tag
from kiro_crew.validation import ARTIFACT_SLUG_RE


def read_artifact(r: Any) -> None:
    # Re-validated against the slug grammar (the same gate as slot create): the
    # value flows into to_dict()/WS broadcasts to every connected client.
    artifact = r.meta.get("artifact")
    if isinstance(artifact, str) and ARTIFACT_SLUG_RE.match(artifact):
        r.slot._artifact = artifact


def read_surface_tag(r: Any) -> None:
    # Re-validated on read: the line is agent-editable, and the value reaches every
    # client. A tag never grants anything on its own (``surfaces.tag``).
    tag = surface_tag(r.meta.get("surface_tag"))
    if tag is not None:
        r.slot._surface_tag = tag


def surface_tag_field(field: Callable[..., Any], truthy: Callable[..., Any], purposes: Any) -> Any:
    """The ``surface_tag`` field, built with the codec's ``Field`` and ``_truthy``.

    It is set once, when the chat is created, and never cleared, so a save carries
    it forward like ``backend``, and a line without one stays byte-identical.
    """
    return field(
        "surface_tag",
        purposes,
        attr="_surface_tag",
        line=truthy(lambda s: s._surface_tag),
        merge=truthy(lambda s: s._surface_tag),
        read=read_surface_tag,
    )
