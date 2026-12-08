"""Which search matches the memory graph lights, so a box over a search selects them.

The graph search lights at most :data:`SEARCH_CAP` matches. A box drawn over a
search selects only the lit matches inside it, wherever that box is read: the
graph's "N selected" count, the Memories list it hands off to, a bulk edit and
a **Copy to…** of it all resolve the box through ``memory_edit._with_box``,
which cuts it with :func:`lit`.
"""

from __future__ import annotations

from typing import Any

#: Most search matches one graph search reply carries, and so the most a box lights.
SEARCH_CAP = 50_000


def placed_matches(
    graph: Any, scores: dict[str, float], kinds: list[str] | None
) -> tuple[list[str], dict]:
    """The laid-out matches of *scores*, best first, and where each one sits."""
    ranked = sorted(scores, key=lambda i: -scores[i])
    at = graph.sidecar.placed(ranked, kinds)
    return [i for i in ranked if i in at], at


def lit(graph: Any, scores: dict[str, float], kinds: list[str] | None) -> frozenset[str]:
    """The matches of *scores* the graph search lights: the first :data:`SEARCH_CAP`
    laid-out ones of *kinds*, in its order."""
    return frozenset(placed_matches(graph, scores, kinds)[0][:SEARCH_CAP])
