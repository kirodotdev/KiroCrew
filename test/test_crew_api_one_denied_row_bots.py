"""The Bot create's cells of ``tests-local/open-request-scopes/audit-rows.md``: access
taken away while the create itself runs and at the last check leaves one ``denied`` row
(``test_crew_api_one_denied_row.py`` has the ``gh`` command's)."""

from __future__ import annotations

import json
from typing import Any

import pytest
import test_crew_api_app_credential as kit
from aiohttp import web
from test_crew_api_app_route_shell import _Rows, registered
from test_crew_api_app_route_shell_bots import CHANGES
from test_crew_api_bot_create import APP_A, _as_app, _installed_token, _request, world
from token_auth_helpers import clear_nonces  # noqa: F401 -- autouse fixture

from kiro_crew.dashboard import crew_api_bot_create as bot_route
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY

audit, clock, store = kit.audit, kit.clock, kit.store
__all__ = ["world"]

pytestmark = pytest.mark.asyncio


async def _served(tmp_path, key: tuple[str, str], request: web.Request) -> tuple[int, Any]:
    response = await registered(tmp_path)[key](request)
    assert response.headers["Crew-API-Version"] == "1.0"
    return response.status, json.loads(response.body)


def _creates(store) -> web.Request:
    token = _installed_token(store, APP_A)
    return _as_app(_request({"template": "triager", "name": "Triage"}, token), store, token)


@pytest.mark.parametrize("change", list(CHANGES))
async def test_a_create_refused_while_access_went_writes_one_row(
    tmp_path, store, clock, world, monkeypatch, change
) -> None:
    """The make itself is refused (a taken name) while the owner takes access away: the
    SDK's row is held and the judgement's one row stands."""
    request = _creates(store)
    make, status, code = CHANGES[change]
    world.refuse = "name_taken"
    world.during_refused = lambda: make(store, request[CREDENTIAL_KEY].grant_id)
    rows = _Rows(monkeypatch)
    got, body = await _served(tmp_path, bot_route.ROUTE_KEY, request)
    assert (got, body["error"]["code"]) == (status, code), body
    assert len(rows.denied()) == 1, rows.denied()


@pytest.mark.parametrize("change", list(CHANGES))
async def test_a_bot_made_while_access_went_is_undone_with_one_row(
    tmp_path, store, clock, world, monkeypatch, change
) -> None:
    request = _creates(store)
    make, status, code = CHANGES[change]
    world.during_create = lambda: make(store, request[CREDENTIAL_KEY].grant_id)
    rows = _Rows(monkeypatch)
    got, body = await _served(tmp_path, bot_route.ROUTE_KEY, request)
    assert (got, body["error"]["code"]) == (status, code), body
    assert len(world.undone) == 1
    assert len(rows.denied()) == 1, rows.denied()


async def test_a_bot_made_while_its_members_grant_went_is_undone_with_one_row(
    tmp_path, store, clock, world, monkeypatch
) -> None:
    request = _creates(store)
    world.during_create = lambda: world.enabled.discard(APP_A)
    rows = _Rows(monkeypatch)
    got, body = await _served(tmp_path, bot_route.ROUTE_KEY, request)
    assert got == 403, body
    assert len(world.undone) == 1
    assert len(rows.denied()) == 1, rows.denied()


async def test_a_refused_create_whose_members_grant_went_at_the_last_check_writes_one_row(
    tmp_path, store, clock, world, monkeypatch
) -> None:
    request = _creates(store)
    world.refuse = "name_taken"
    world.during_refused = lambda: world.enabled.discard(APP_A)
    rows = _Rows(monkeypatch)
    got, body = await _served(tmp_path, bot_route.ROUTE_KEY, request)
    assert got == 403 and body["error"]["code"] != "name_taken", body
    assert len(rows.denied()) == 1, rows.denied()
