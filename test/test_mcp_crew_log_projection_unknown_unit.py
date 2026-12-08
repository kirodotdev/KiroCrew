"""crew_log_projection on a unit with no crew log must say so, as crew_log_read does.

Drives the REAL unit-door routes (``api_crew_log_unit_page`` and
``api_crew_log_unit_projection``) behind the REAL ``kirocrew-crew-log`` tool
handlers: the tool's ``_get`` is replaced by a dispatcher that builds the internal
request the proxy makes and calls the route, so the reply checked here is the one an
agent gets. The caller is the owner at a dashboard tab, the arm that may read any
unit.

Counts: the code in the reply, the rows a fold reports, and the gateway requests
one tool call makes. No clock is read.
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any
from unittest.mock import patch

from crew_log_routes_helpers import _fresh_dispatch_scan  # noqa: F401
from crew_log_routes_helpers import _is_owner  # noqa: F401
from crew_log_routes_helpers import _isolated_home  # noqa: F401
from crew_log_routes_helpers import SESSION, _flag_on, _internal_request, _log, _opened, _turn

from kiro_crew import crew_log as lg
from kiro_crew import mcp_crew_log as server
from kiro_crew.dashboard.handlers import crew_log as routes

_PAGE = re.compile(r"^/api/crew-log/units/(?P<unit>[^/?]+)/page")
_FOLD = re.compile(r"^/api/crew-log/units/(?P<unit>[^/?]+)/projection/(?P<name>[^/?]+)")


class _Gateway:
    """The unit door, answered by the real route handlers; counts every request."""

    def __init__(self) -> None:
        self.paths: list[str] = []

    def __call__(self, path: str, session_key: str | None = None, **_kw: Any) -> dict:
        self.paths.append(path)
        from urllib.parse import unquote

        if found := _FOLD.match(path):
            match = {"unit": unquote(found["unit"]), "name": found["name"]}
            handler = routes.api_crew_log_unit_projection
        elif found := _PAGE.match(path):
            match = {"unit": unquote(found["unit"])}
            handler = routes.api_crew_log_unit_page
        else:  # pragma: no cover - the test names no other route
            raise AssertionError(f"unexpected gateway path {path!r}")
        request = _internal_request(path, match=match)
        response = asyncio.run(handler(request))
        # ``_send`` hands a 4xx body back as the dict it carries.
        return json.loads(response.text)


def _tool(gateway: _Gateway, tool: str, **args: Any) -> dict[str, Any]:
    with (
        patch.object(server, "_get", gateway),
        patch.object(
            server, "require_strict_session_key", return_value=("dashboard:chat-owner", "")
        ),
    ):
        return json.loads(server._call_tool(tool, args))


def test_a_fold_of_a_unit_with_no_log_is_unknown_like_the_page(monkeypatch):
    """The page door says ``unknown_unit``; the fold door must not answer an empty fold."""
    _flag_on(monkeypatch)
    _opened(_log())  # a real log exists on this host, just not under the asked id
    gateway = _Gateway()
    page = _tool(gateway, "crew_log_read", unit="s-no-such-unit")
    assert page["error"]["code"] == "unknown_unit"

    for name in server.PROJECTION_NAMES:
        fold = _tool(gateway, "crew_log_projection", unit="s-no-such-unit", name=name)
        # An empty fold here would read as fact: 'status' lifecycle "unknown" with
        # 0 entries, 'usage' 0 credits.
        assert "error" in fold, f"{name}: answered an empty fold for a unit with no log: {fold}"
        assert fold["error"]["code"] == "unknown_unit"


def test_a_fold_of_a_real_unit_still_answers_in_one_request(monkeypatch):
    """A fold of a unit with a log is still one gateway request, with its value."""
    _flag_on(monkeypatch)
    handle = _log()
    _opened(handle)
    _turn(handle, 1)
    gateway = _Gateway()
    fold = _tool(gateway, "crew_log_projection", unit=SESSION, name="status")
    assert fold["unit"] == SESSION
    assert fold["value"]["turns_completed"] == 1
    assert len(gateway.paths) == 1


def test_an_empty_fold_of_a_real_unit_is_still_an_empty_fold(monkeypatch):
    """A log that holds only its header folds to seq 0, and that IS an answer."""
    _flag_on(monkeypatch)
    _log()  # header written, no entry yet
    gateway = _Gateway()
    fold = _tool(gateway, "crew_log_projection", unit=SESSION, name="status")
    assert "error" not in fold, fold
    assert fold["seq"] == 0
    assert fold["unit"] == SESSION
    assert len(gateway.paths) == 1


def test_a_log_removed_while_it_folds_is_unknown(monkeypatch):
    """The store is asked after the fold, so a log gone mid-fold is not served as empty."""
    from kiro_crew.crew_log import projection as projections
    from kiro_crew.crew_log.store import segment_paths

    _flag_on(monkeypatch)
    _log()  # header only, so the fold lands at seq 0
    fold = projections.read_projection

    def _fold_then_remove(session_id: str, name: str) -> Any:
        result = fold(session_id, name)
        for segment in segment_paths(lg.KIND_SESSION, session_id):
            segment.unlink()
        return result

    monkeypatch.setattr(projections, "read_projection", _fold_then_remove)
    reply = _tool(_Gateway(), "crew_log_projection", unit=SESSION, name="status")
    assert reply["error"]["code"] == "unknown_unit", reply
