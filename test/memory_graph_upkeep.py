"""Graph route replies once the layout's background upkeep they asked for is done.

A graph route answers from the layout file as it is and leaves the upkeep (adopting
a finished build, placing new rows, removing forgotten ones, weights) to a background
pass (``StoreGraph.serve``). Tests that check what that upkeep brings send a request,
wait for the pass it asked for, and send it again, up to three times. The tests of the
request path itself (``test_memory_graph_serve.py``) do not use this. Plain module,
never collected.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Awaitable, Callable

from kiro_crew import memory_graph_service


async def after_upkeep(send: Callable[[], Awaitable[Any]], db_path: Any) -> Any:
    """*send()*'s reply once no background pass of the store at *db_path* runs or
    is asked for, no build child of it runs, and the pass that send asked for
    changed nothing in the layout file."""
    graph = memory_graph_service.graph_for(Path(db_path))
    adopting = graph.exited()
    response = await send()
    # A `building` answer while a build runs is what it is. Any other first
    # answer may be from before the pass it asked for (which can also have ended
    # already), so it is asked again once that pass is done.
    if not adopting and _status(response) == memory_graph_service.STATUS_BUILDING:
        return response
    for _ in range(3):
        await asyncio.to_thread(graph.wait_for_upkeep, 50)
        layout = await asyncio.to_thread(graph.sidecar.meta)
        response = await send()
        # This send may ask for a pass too (a forced one always does): the reply
        # holds once that pass has left the layout file as the reply read it.
        await asyncio.to_thread(graph.wait_for_upkeep, 50)
        settled = graph._worker is None and not graph._want and not graph.exited()
        if settled and await asyncio.to_thread(graph.sidecar.meta) == layout:
            return response
    raise AssertionError("the layout's upkeep did not settle after three passes")


def _status(response: Any) -> str | None:
    try:
        return json.loads(response.text).get("status")
    except (AttributeError, ValueError):
        return None


async def settle(db_path: Any) -> None:
    """Wait for the store's build child and background pass, if any."""
    graph = memory_graph_service.graph_for(Path(db_path))
    await asyncio.to_thread(lambda: (graph.wait_for_build(50), graph.wait_for_upkeep(50)))
    if graph.building() or graph._worker is not None:
        raise AssertionError("the store's build or background pass did not end within 50 s")
