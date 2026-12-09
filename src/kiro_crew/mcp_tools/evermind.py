"""Evermind's memory tools: open a line of the view, or date a message.

Listed while Evermind is on (:func:`advertised`), answered for the Evermind
session alone: the route checks the strictly verified caller, and stays the
enforcement point. The tools hold no state: each call is one loopback read of
the gateway's tree.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

from kiro_crew import mcp_core
from kiro_crew.mcp_tools.catalog.evermind import (  # noqa: F401
    advertised,
    evermind_on,
    schemas,
)


def _strict_key() -> tuple[str, str]:
    return mcp_core.require_strict_session_key(
        "Error: this session's identity could not be verified strictly, so "
        "Evermind's memory is not reachable from here."
    )


def _answer(d: dict[str, Any]) -> str:
    if d.get("error"):
        return f"Error: {d['error']}"
    return str(d.get("text", ""))


def evermind_zoom(name: str, args: dict[str, Any]) -> str:
    try:
        msg_id, n, at = int(args["id"]), int(args.get("n") or 1), int(args.get("at") or 0)
    except (KeyError, TypeError, ValueError):
        return "Error: id (and n, at if given) must be integers"
    sk, err = _strict_key()
    if err:
        return err
    return _answer(
        mcp_core._get(
            "/api/evermind/zoom?" + urlencode({"id": msg_id, "n": n, "at": at}), session_key=sk
        )
    )


def evermind_date(name: str, args: dict[str, Any]) -> str:
    try:
        msg_id = int(args["id"])
    except (KeyError, TypeError, ValueError):
        return "Error: id must be an integer"
    sk, err = _strict_key()
    if err:
        return err
    return _answer(mcp_core._get("/api/evermind/date?" + urlencode({"id": msg_id}), session_key=sk))


HANDLERS: dict[str, Callable[[str, dict[str, Any]], str]] = {
    "evermind_zoom": evermind_zoom,
    "evermind_date": evermind_date,
}
