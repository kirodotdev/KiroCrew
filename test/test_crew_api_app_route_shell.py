"""Every app-served ``/v1`` route is served through one shell that judges an app's request
again before its answer leaves.

``owner_route`` serves most of them. The few that judge their callers themselves are
registered through ``app_route``: a credential paused, revoked or narrowed while the body
arrived is told that, not the body's own 400, and with one ``denied`` row. The guard reads
the real route table, so a new route registered without either shell is red.

Here: the guard, and the ``gh`` command route's cells. The Bot create and grant read
cells are in ``test_crew_api_app_route_shell_bots.py``.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import Mock

import pytest
import test_crew_api_app_credential as kit
from aiohttp import web
from chat_test_helpers import _make_state
from test_crew_api_github_commands import (
    APP_A,
    OWNER,
    USER,
    _as_app,
    _installed_token,
    _request,
    world,
)
from token_auth_helpers import clear_nonces  # noqa: F401 -- autouse fixture

from kiro_crew.dashboard import crew_api_auth
from kiro_crew.dashboard import crew_api_github_commands as gh_route
from kiro_crew.dashboard import crew_api_owner
from kiro_crew.dashboard import local_authorization_installed as installed
from kiro_crew.dashboard.crew_api_auth import APP_SERVED_ROUTES
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY, ROUTES
from kiro_crew.dashboard.routes import crew_api

audit, clock, store = kit.audit, kit.clock, kit.store
__all__ = ["world"]

#: The attribute both shells set on the handler they serve.
_SHELL = getattr(crew_api_owner, "APP_SHELL", "crew_api_app_shell")


def registered(tmp_path) -> dict[tuple[str, str], Any]:
    """The handler of each route ``crew_api.register`` adds, by its key."""
    app = web.Application()
    app["state"] = _make_state(tmp_path)
    crew_api.register(app)
    return {
        (route.method, route.resource.canonical): route.handler for route in app.router.routes()
    }


def test_every_app_served_route_is_served_through_the_shell(tmp_path) -> None:
    handlers = registered(tmp_path)
    app_routes = {key for key in handlers if key in ROUTES and key in APP_SERVED_ROUTES}
    assert {("POST", "/v1/crew/bots"), ("GET", "/v1/crew/grant"), gh_route.ROUTE_KEY} <= app_routes
    bare = sorted(key for key in app_routes if not getattr(handlers[key], _SHELL, False))
    assert bare == []


class _Rows:
    """Every ``denied`` row: the route's own, and a judgement's of the credential."""

    def __init__(self, monkeypatch) -> None:
        self.trail = Mock(spec=["log_api_access"])
        self.judged: list[str] = []
        monkeypatch.setattr("kiro_crew.sel.sel", lambda: self.trail)

        async def _row(_request: web.Request, _user: str, error: str, _path: str) -> None:
            if error:
                self.judged.append(error)

        monkeypatch.setattr(crew_api_auth, "_audit_app_credential", _row)

    def denied(self) -> list[str]:
        own = [
            call.kwargs["error"]
            for call in self.trail.log_api_access.call_args_list
            if call.kwargs["outcome"] == "denied"
        ]
        return own + self.judged


def _pause(store, grant_id: str) -> None:
    assert store.update(grant_id, pause=True, bots=None, caller=OWNER) is not None


def _revoke(store, grant_id: str) -> None:
    assert store.revoke_grant(grant_id, caller=OWNER)


def _narrower(app: str, left: list[str]) -> Any:
    def _narrow(store, _grant_id: str) -> None:
        installed.narrow(store, app, left, caller="app_lifecycle")

    return _narrow


#: Each change, and what the request is told. The scope goes with the entitlement it
#: carries, which the refusal order names first.
CHANGES = {
    "paused": (_pause, 403, "grant_paused"),
    "revoked": (_revoke, 401, "token_revoked"),
    "scope removed": (_narrower(APP_A, ["responses:write"]), 403, "entitlement_required"),
}


async def _served(tmp_path, request: web.Request) -> tuple[int, Any]:
    response = await registered(tmp_path)[gh_route.ROUTE_KEY](request)
    assert response.headers["Crew-API-Version"] == "1.0"
    return response.status, json.loads(response.body)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", list(CHANGES))
async def test_a_command_changed_while_its_bad_body_arrived_is_told_the_change(
    tmp_path, store, clock, world, monkeypatch, change
) -> None:
    world.manifests[APP_A]["crewApi"] = ["responses:write", "github:run"]
    token = _installed_token(store, APP_A)
    # A field the body may not name: its own answer is 400 unsupported_parameter.
    bad = {"args": ["api", "user"], "env": {}}
    request = _as_app(_request(USER, bad, token), store, token)
    grant_id = request[CREDENTIAL_KEY].grant_id
    rows = _Rows(monkeypatch)
    make, status, code = CHANGES[change]
    read_body = gh_route._read_body

    async def _arrives(request: web.Request) -> Any:
        make(store, grant_id)
        return await read_body(request)

    monkeypatch.setattr(gh_route, "_read_body", _arrives)
    got, body = await _served(tmp_path, request)
    assert (got, body["error"]["code"]) == (status, code), body
    assert len(rows.denied()) == 1, rows.denied()
    assert world.calls == []


@pytest.mark.asyncio
async def test_a_bad_body_of_a_credential_that_holds_keeps_its_own_400_and_row(
    tmp_path, store, clock, world, monkeypatch
) -> None:
    token = _installed_token(store, APP_A)
    request = _as_app(_request(USER, {"args": ["api", "user"], "env": {}}, token), store, token)
    rows = _Rows(monkeypatch)
    got, body = await _served(tmp_path, request)
    assert (got, body["error"]["code"]) == (400, "unsupported_parameter")
    assert rows.denied() == ["unsupported_parameter"]


@pytest.mark.asyncio
async def test_an_answer_the_handler_judged_is_not_judged_again(
    tmp_path, store, clock, world, monkeypatch
) -> None:
    """The command's own 400 passed the handler's ``judged_answer``: the shell leaves it."""
    token = _installed_token(store, APP_A)
    request = _as_app(_request(USER, {"args": ["api", "repos/o/r"]}, token), store, token)
    rows = _Rows(monkeypatch)
    asked: list[tuple[str, str]] = []
    judge = crew_api_owner.route_refusal_now

    async def _counted(request: web.Request, key: tuple[str, str], **kwargs: Any) -> Any:
        asked.append(key)
        return await judge(request, key, **kwargs)

    monkeypatch.setattr(crew_api_owner, "route_refusal_now", _counted)
    got, body = await _served(tmp_path, request)
    assert (got, body["error"]["code"]) == (400, "invalid_request"), body
    # Once when the body was read, once by the handler's own judgement: not a third time.
    assert len(asked) == 2, asked
    # The gh code's own row of the refused arguments, and no judgement's.
    assert rows.denied() == ["invalid_arguments"]


@pytest.mark.asyncio
async def test_a_refusal_already_judged_is_not_judged_again_nor_written_twice(
    tmp_path, store, clock, world, monkeypatch
) -> None:
    """Revoked after the body was read: the handler's own judgement refuses, marked, and
    the shell writes no second row."""
    token = _installed_token(store, APP_A)
    request = _as_app(_request(USER, {"args": ["api", "user"]}, token), store, token)
    grant_id = request[CREDENTIAL_KEY].grant_id
    rows = _Rows(monkeypatch)
    read_body = gh_route._read_body

    async def _then_revoked(request: web.Request) -> Any:
        fields = await read_body(request)
        _revoke(store, grant_id)
        return fields

    monkeypatch.setattr(gh_route, "_read_body", _then_revoked)
    got, body = await _served(tmp_path, request)
    assert (got, body["error"]["code"]) == (401, "token_revoked"), body
    assert len(rows.denied()) == 1, rows.denied()
