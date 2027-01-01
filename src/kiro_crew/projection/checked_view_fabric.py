"""One render of a fold's state per publish. Loads only on.

A resumed pass renders each state it moved, to refuse one no reader can render
(:meth:`~kiro_crew.projection.registry.ProjectionRegistry._fold_tail_resumed`). Whoever
publishes that state next needs the same render, so inside :func:`one_render` the pass's
own is kept for it.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from typing import Any

from kiro_crew.projection.definition import ProjectionDefinition

#: ``views``: what this thread's newest pass rendered, as ``(key, state, view)``. Set only
#: inside :func:`one_render`, so no thread holds a render once its publishes are out.
_kept = threading.local()


@contextmanager
def one_render() -> Iterator[None]:
    """Keep each pass's renders for the publish that follows it on this thread."""
    _kept.views = []
    try:
        yield
    finally:
        del _kept.views


def check(moved: "Iterable[tuple[ProjectionDefinition, Any]]") -> None:
    """Render each ``(definition, state)`` a pass moved; what cannot be rendered raises."""
    views = [(defn.key, state, defn.view(state)) for defn, state in moved]
    if hasattr(_kept, "views"):
        _kept.views = views


def take(key: str, state: Any) -> Any:
    """The render kept for exactly this *state* of *key*, or ``None``.

    Handed out once: the caller owns it, and the next reader renders its own.
    """
    views = getattr(_kept, "views", [])
    for at, (name, rendered, view) in enumerate(views):
        if rendered is state and name == key:
            del views[at]
            return view
    return None
