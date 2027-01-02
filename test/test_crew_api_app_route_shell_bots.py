"""The ``app_route`` shell on ``POST /v1/crew/bots`` and ``GET /v1/crew/grant``, as the
real route table serves them (``test_crew_api_app_route_shell`` has the guard).

A Bot create whose credential is paused, revoked or narrowed while its bad body arrives is
told that, not the body's own 400, with one ``denied`` row. The grant read's answer is
judged once more before it leaves, and a refusal already judged is not judged again.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
import test_crew_api_app_credential as kit
from aiohttp import web
from test_crew_api_app_route_shell import _pause, _revoke, _Rows, registered
from test_crew_api_bot_create import APP_A, _as_app, _installed_token, _request, world
from test_crew_api_grant_self import _asks
from token_auth_helpers import clear_nonces  # noqa: F401 -- autouse fixture

from kiro_crew.dashboard import crew_api_bot_create as bot_route
from kiro_crew.dashboard import crew_api_grant_self as grant_route
from kiro_crew.dashboard import crew_api_owner
from kiro_crew.dashboard import local_authorization_installed as installed
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY

audit, clock, store = kit.audit, kit.clock, kit.store
__all__ = ["world"]


def _narrow(store, _grant_id: str) -> None:
    installed.narrow(store, APP_A, ["bots:read"], caller="app_lifecycle")


#: Each change, and what the request is told. The scope goes with the entitlement it
#: carries, which the refusal order names first.
CHANGES = {
    "paused": (_pause, 403, "grant_paused"),
    "revoked": (_revoke, 401, "token_revoked"),
    "scope removed": (_narrow, 403, "entitlement_required"),
}


async def _served(tmp_path, key: tuple[str, str], request: web.Request) -> tuple[int, Any]:
    response = await registered(tmp_path)[key](request)
    assert response.headers["Crew-API-Version"] == "1.0"
    return response.status, json.loads(response.body)


def _counted(monkeypatch) -> list[tuple[str, str]]:
    """The judgements the shell itself asks for."""
    asked: list[tuple[str, str]] = []
    judge = crew_api_owner.route_refusal_now

    async def _judge(request: web.Request, key: tuple[str, str], **kwargs: Any) -> Any:
        asked.append(key)
        return await judge(request, key, **kwargs)

    monkeypatch.setattr(crew_api_owner, "route_refusal_now", _judge)
    return asked


@pytest.mark.asyncio
@pytest.mark.parametrize("change", list(CHANGES))
async def test_a_create_changed_while_its_bad_body_arrived_is_told_the_change(
    tmp_path, store, clock, world, monkeypatch, change
) -> None:
    token = _installed_token(store, APP_A)
    # A name too long: its own answer is 400 invalid_request.
    request = _as_app(_request({"template": "triager", "name": "n" * 81}, token), store, token)
    grant_id = request[CREDENTIAL_KEY].grant_id
    rows = _Rows(monkeypatch)
    make, status, code = CHANGES[change]
    read_body = bot_route._read_body

    async def _arrives(request: web.Request) -> Any:
        make(store, grant_id)
        return await read_body(request)

    monkeypatch.setattr(bot_route, "_read_body", _arrives)
    got, body = await _served(tmp_path, bot_route.ROUTE_KEY, request)
    assert (got, body["error"]["code"]) == (status, code), body
    assert len(rows.denied()) == 1, rows.denied()
    assert world.creates == []


@pytest.mark.asyncio
async def test_a_bad_create_of_a_credential_that_holds_keeps_its_own_400_and_row(
    tmp_path, store, clock, world, monkeypatch
) -> None:
    token = _installed_token(store, APP_A)
    request = _as_app(_request({"template": "triager", "name": "n" * 81}, token), store, token)
    rows = _Rows(monkeypatch)
    got, body = await _served(tmp_path, bot_route.ROUTE_KEY, request)
    assert (got, body["error"]["code"]) == (400, "invalid_request")
    assert rows.denied() == ["invalid_request"]


@pytest.mark.asyncio
async def test_a_refusal_of_the_make_the_handler_judged_is_not_judged_again(
    tmp_path, store, clock, world, monkeypatch
) -> None:
    world.refuse = "name_taken"
    token = _installed_token(store, APP_A)
    request = _as_app(_request({"template": "triager", "name": "Triage"}, token), store, token)
    rows = _Rows(monkeypatch)
    asked = _counted(monkeypatch)
    got, body = await _served(tmp_path, bot_route.ROUTE_KEY, request)
    assert (got, body["error"]["code"]) == (409, "name_taken"), body
    # The handler's own ``judged_answer`` only, and the SDK's one row of its refusal.
    assert asked == [bot_route.ROUTE_KEY]
    assert rows.denied() == ["name_taken"]


@pytest.mark.asyncio
async def test_a_grant_revoked_after_its_answer_was_made_is_told_so(
    tmp_path, store, clock, monkeypatch
) -> None:
    tokens = kit._grant(store, clock)
    request = _asks(store, tokens)
    rows = _Rows(monkeypatch)
    made = grant_route.grant_self

    def _then_revoked(*args: Any, **kwargs: Any) -> Any:
        answer = made(*args, **kwargs)
        _revoke(store, tokens["grant_id"])
        return answer

    monkeypatch.setattr(grant_route, "grant_self", _then_revoked)
    got, body = await _served(tmp_path, grant_route.ROUTE_KEY, request)
    assert (got, body["error"]["code"]) == (401, "token_revoked"), body
    assert len(rows.denied()) == 1, rows.denied()


@pytest.mark.asyncio
async def test_a_grant_read_refused_last_is_judged_once_and_written_once(
    tmp_path, store, clock, monkeypatch
) -> None:
    """The record is gone when read last: the handler's own judgement refuses, and neither
    its ``judged_answer`` nor the shell judges that refusal again."""
    tokens = kit._grant(store, clock)
    request = _asks(store, tokens)
    rows = _Rows(monkeypatch)
    asked = _counted(monkeypatch)
    read = store.grant

    def _revoked_first(grant_id: str) -> Any:
        _revoke(store, grant_id)
        return read(grant_id)

    monkeypatch.setattr(store, "grant", _revoked_first)
    got, body = await _served(tmp_path, grant_route.ROUTE_KEY, request)
    assert (got, body["error"]["code"]) == (401, "token_revoked"), body
    assert asked == []
    assert len(rows.denied()) == 1, rows.denied()


@pytest.mark.asyncio
async def test_a_grant_read_that_holds_is_judged_once_more_and_writes_no_row(
    tmp_path, store, clock, monkeypatch
) -> None:
    tokens = kit._grant(store, clock)
    request = _asks(store, tokens)
    rows = _Rows(monkeypatch)
    asked = _counted(monkeypatch)
    got, body = await _served(tmp_path, grant_route.ROUTE_KEY, request)
    assert (got, body["id"]) == (200, tokens["grant_id"])
    assert asked == [grant_route.ROUTE_KEY]
    assert rows.denied() == []
