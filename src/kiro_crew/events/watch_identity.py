"""What names a pull request watch row of the MCP source (``events.mcp_source``).

A watch row's id digests the arguments it was armed with (``mcp_source.row_id_of``). An
interval edit changes the arguments the holder polls with and keeps the armed ones
(``watch_controls.ARMED``), so the id stays. This module finds that row again when the
same watch is armed with the arguments it polls with now, keeps what names it when the
arm stores the row again, and says which pull request a listed row watches.
"""

from __future__ import annotations

from typing import Any, Mapping

from kiro_crew.events.api import SOURCE_WATCH
from kiro_crew.events.local import LocalEvents


def listed(row: Mapping[str, Any]) -> dict[str, Any]:
    """The fields ``list(kind: "subscriptions")`` adds for watch row *row*: whether it is
    typed (``monitor_watch``) or gated (``monitor_start``), and its pull request. Empty
    for any other row, so a plain row lists as before."""
    from kiro_crew.events import pr_watch_gated

    source = row.get("source") or {}
    if source.get("kind") != SOURCE_WATCH:
        return {}
    state = row.get("state") or {}
    # The URL ``kirocrew-watch`` polls: a gated watch's own target is a short subject.
    target = (source.get("arguments") or {}).get("url")
    return {
        "watch": "gated" if pr_watch_gated.is_gated(state) else "typed",
        "target": target if isinstance(target, str) else "",
    }


def edited_row(
    events: LocalEvents,
    session_key: str,
    row_id: str,
    maker: str,
    to: str,
    server: str,
    named: str,
    digest: str,
) -> str:
    """The id a watch arm of *session_key* with arguments digesting to *digest* names: the
    live row of the same maker, address and watch whose interval edit left it polling with
    those arguments, else *row_id*. Blocking."""
    from kiro_crew.events.mcp_source import _digest, row_id_of
    from kiro_crew.events.watch_controls import ARMED

    # The session's live rows to this address: a Bot's row is made by its session too,
    # and its id names its maker. The one-watch limit keeps this to one or two rows.
    for row in events.live(owner=session_key, to=to, kind=SOURCE_WATCH):
        if (
            row["source"].get("server") == server
            and still_edited(row, digest)
            # Its id is the one its armed arguments name for this same watch.
            and row["id"] == row_id_of(maker, to, server, named, _digest(row["source"][ARMED]))
        ):
            return str(row["id"])
    return row_id


def still_edited(row: Mapping[str, Any] | None, digest: str) -> bool:
    """Whether *row* is a live watch row an interval edit left polling with arguments
    that digest to *digest*."""
    from kiro_crew.events.mcp_source import _digest, _terminal
    from kiro_crew.events.watch_controls import ARMED

    return (
        row is not None
        and not _terminal(dict(row))
        and isinstance(row["source"].get(ARMED), dict)
        and _digest(row["source"].get("arguments") or {}) == digest
    )


def kept_source(kept: Mapping[str, Any] | None, source: dict[str, Any]) -> dict[str, Any]:
    """*source* as an arm stores it over live watch row *kept*: the digest and armed
    arguments an interval edit left stay, so the row keeps the id they name."""
    from kiro_crew.events.mcp_source import _terminal
    from kiro_crew.events.watch_controls import ARMED

    if kept is None or _terminal(dict(kept)) or ARMED not in kept["source"]:
        return source
    return {**source, "digest": kept["source"]["digest"], ARMED: kept["source"][ARMED]}
