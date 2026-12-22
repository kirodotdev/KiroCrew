"""Tool declaration of the ``result`` domain of ``kirocrew-core``: ``submit_result``.

A ``POST /v1/responses`` turn whose request sets ``text.format`` to ``json_schema``
wants its answer as data. The gateway gives that one session this tool, with the
request's schema as its input schema, through the session's tool policy
(``GET /api/session-tool-policy`` answers ``result_tool``, and
``mcp_shared_listing.within_policy`` adds it to the list). No other session lists it,
so :func:`advertised` names nothing.

The handler is in :mod:`kiro_crew.mcp_tools.result`, which reads the name here as its
own. This module imports none of it (see the package docstring).
"""

from __future__ import annotations

from typing import Any, Final

#: The tool's name, on ``kirocrew-core``.
RESULT_TOOL: Final = "submit_result"

_DESCRIPTION: Final = (
    "Hand this turn's result to the app that asked for it. The app wants the result "
    "as data, as a JSON object that matches this tool's input schema ({name}). Call "
    "it once, when the result is complete, and end your turn after it: your text "
    "reply is not passed to the app. If the call answers with an error, fix the "
    "arguments it names and call it again."
)


def descriptor(name: str, schema: dict[str, Any], description: str = "") -> dict[str, Any]:
    """The tool as one session lists it: the result *name* and *schema* a request sent,
    and the request's own *description* of the result after Kiro Crew's."""
    text = _DESCRIPTION.format(name=name)
    if description:
        text += f"\n\nWhat the app says about the result: {description}"
    return {"name": RESULT_TOOL, "description": text, "inputSchema": schema}


def schemas() -> list[dict[str, Any]]:
    """The tool with a placeholder schema: what the names-only list and the handler
    registry read. A session lists it only as :func:`descriptor` builds it."""
    return [descriptor("result", {"type": "object"})]


def advertised() -> list[dict[str, Any]]:
    """Nothing: the full list of every session leaves the tool out."""
    return []
