"""Every exit of an open app request through ``refused_again`` judges the credential first.

Each route that calls ``refused_again`` is an ``owner_route``, which leaves the route's
own judgement on the request (``JUDGE_AGAIN_KEY``) before the handler runs. So whatever
the exit's own reason (a Bot or a folder taken away, a record that cannot be read), a
credential that changed meanwhile is answered first, with one ``denied`` row: revoked
``401 token_revoked``, a scope taken ``403 insufficient_scope``, paused ``403
grant_paused``. A token that only ran out refuses nothing (``expired_ok``): the exit's
own answer stands.
"""

from __future__ import annotations

import asyncio
import functools
import json
from types import SimpleNamespace
from typing import Any

import pytest
import test_crew_api_installed_grant_routes as _routes
import test_crew_api_open_request_scopes as _scopes
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from test_crew_api_installed_grant_routes import ALL, APP, _tok

from kiro_crew import session_mounts
from kiro_crew.dashboard import (
    crew_api_auth,
    crew_api_bot_goals,
    crew_api_bot_wake,
    crew_api_conversations,
    crew_api_grant_turn,
    crew_api_schedules,
    crew_api_turn_withdrawal,
    crew_api_workflows,
)
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import local_authorization_installed as installed
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY, JUDGE_AGAIN_KEY

_hermetic_home = _routes._hermetic_home
_a_real_install_of_each_app = _routes._a_real_install_of_each_app
audit = _routes.audit
clear_nonces = _routes.clear_nonces
clock = _routes.clock
enabled = _routes.enabled
real = _routes.real
rows = _routes.rows
store = _routes.store
grant_id = _scopes.grant_id

#: The route row the request is judged by: ``owner_route`` binds each route's own.
_KEY = ("POST", "/v1/responses")


def _broken(*_args: Any, **_kwargs: Any) -> Any:
    raise OSError("the record cannot be read")


def _refuse(status: int, code: str) -> Any:
    def _raise(*_args: Any, **_kwargs: Any) -> Any:
        raise crew_api_grant_turn.TurnRefused(status, code, "refused")

    return _raise


async def _folder(monkeypatch, request: web.Request) -> web.Response | None:
    def _not_given(*_args: Any) -> Any:
        raise session_mounts.WorkspaceRefused("workspace_not_granted", "not given")

    monkeypatch.setattr(crew_api_conversations, "workspace_requested", _not_given)
    return await crew_api_conversations._folder_refusal(request, None)


async def _schedule(monkeypatch, request: web.Request) -> web.Response | None:
    monkeypatch.setattr(crew_api_grant_turn, "admit", _refuse(404, "model_not_found"))
    who = crew_api_schedules._Who(request[CREDENTIAL_KEY].grant_id, request[CREDENTIAL_KEY])
    return await crew_api_schedules._bot_refusal(request, "create", who, "m-alpha")


async def _workflow_unreadable(monkeypatch, request: web.Request) -> web.Response | None:
    monkeypatch.setattr(crew_api_workflows, "_grant_works", _broken)
    return await crew_api_workflows._start_refusal(request, request[CREDENTIAL_KEY].grant_id)


async def _workflow_stopped(monkeypatch, request: web.Request) -> web.Response | None:
    monkeypatch.setattr(crew_api_workflows, "_grant_works", lambda _gid: False)
    return await crew_api_workflows._start_refusal(request, request[CREDENTIAL_KEY].grant_id)


async def _goals_unreadable(monkeypatch, request: web.Request) -> web.Response | None:
    monkeypatch.setattr(crew_api_bot_goals, "KiroCrewConfig", SimpleNamespace(load=_broken))
    gid = request[CREDENTIAL_KEY].grant_id
    return await crew_api_bot_goals._bot_refusal(request, gid, "alpha", "goals")


async def _goals_taken(monkeypatch, request: web.Request) -> web.Response | None:
    monkeypatch.setattr(crew_api_bot_goals, "bot_names", lambda _cfg, _gid: [])
    monkeypatch.setattr(crew_api_bot_goals, "KiroCrewConfig", SimpleNamespace(load=lambda: None))
    gid = request[CREDENTIAL_KEY].grant_id
    return await crew_api_bot_goals._bot_refusal(request, gid, "alpha", "goals")


async def _wake_unreadable(monkeypatch, request: web.Request) -> web.Response | None:
    monkeypatch.setattr(crew_api_bot_wake, "_admit", _broken)
    return await crew_api_bot_wake._bot_refusal(request, request[CREDENTIAL_KEY].grant_id, "alpha")


async def _wake_taken(monkeypatch, request: web.Request) -> web.Response | None:
    monkeypatch.setattr(crew_api_bot_wake, "_admit", lambda _gid, _bot: None)
    return await crew_api_bot_wake._bot_refusal(request, request[CREDENTIAL_KEY].grant_id, "alpha")


async def _turn_bot_gone(monkeypatch, request: web.Request) -> web.Response | None:
    # The Bot list said no and the scopes still hold: the Bot's own refusal is next.
    monkeypatch.setattr(crew_api_turn_withdrawal.backgrounds, "told_once_settled", _told_no)
    monkeypatch.setattr(crew_api_grant_turn, "judge_again", _refuse(404, "model_not_found"))
    turn = SimpleNamespace(grant_id=request[CREDENTIAL_KEY].grant_id)
    return await crew_api_turn_withdrawal.turn_refusal(request, turn)  # type: ignore[arg-type]


def _told_no(holds: Any, _grant_id: str) -> bool:
    return bool(holds())


async def _last_check(monkeypatch, request: web.Request) -> web.Response | None:
    # The partial ``admitted`` and the Bot list of ``owner_route`` leave: refused_again itself.
    return await crew_api_auth.refused_again(request, 503, "instance_unavailable", "gone")


#: Each exit, and the answer it gives of its own while the credential holds.
EXITS = {
    "conversation folder": (_folder, 403, "workspace_not_granted"),
    "schedule bot": (_schedule, 404, "model_not_found"),
    "workflow grant unreadable": (_workflow_unreadable, 503, "instance_unavailable"),
    "workflow grant stopped": (_workflow_stopped, 401, "token_revoked"),
    "goals record unreadable": (_goals_unreadable, 503, "instance_unavailable"),
    "goals bot taken": (_goals_taken, 404, "not_found"),
    "wake record unreadable": (_wake_unreadable, 503, "instance_unavailable"),
    "wake bot taken": (_wake_taken, 404, "not_found"),
    "turn bot gone": (_turn_bot_gone, 404, "model_not_found"),
    "owner and turn last checks": (_last_check, 503, "instance_unavailable"),
}


def _revoke(store, gid: str, _clock: Any) -> None:
    assert store.revoke_grant(gid, caller="owner")


def _expire(_store, _gid: str, clock: Any) -> None:
    clock.now += la.ACCESS_TTL_SECS + 1


def _take_scope(store, gid: str, _clock: Any) -> None:
    _scopes._narrow(store, gid, [scope for scope in ALL if scope != "responses:write"])


def _pause(store, gid: str, _clock: Any) -> None:
    assert installed.turn_off(store, APP, caller="app_disable") == gid


#: Each credential state, and the answer it gives (``None``: the exit's own).
STATES = {
    "holds": (None, None),
    "revoked": (_revoke, (401, "token_revoked")),
    "expired": (_expire, None),
    "scope taken": (_take_scope, (403, "insufficient_scope")),
    "paused": (_pause, (403, "grant_paused")),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("state", list(STATES))
@pytest.mark.parametrize("exit_", list(EXITS))
async def test_each_refused_again_exit_answers_the_credential_first_with_one_row(
    real, store, clock, monkeypatch, grant_id, exit_, state
) -> None:
    token = _tok(store)
    request = make_mocked_request("POST", _KEY[1], headers={"Authorization": f"Bearer {token}"})
    request[CREDENTIAL_KEY] = store.verify(token)
    assert request[CREDENTIAL_KEY] is not None
    request[JUDGE_AGAIN_KEY] = functools.partial(crew_api_auth.route_refusal_now, request, _KEY)
    written: list[str] = []

    async def _row(_request: web.Request, _user: str, error: str, _path: str) -> None:
        written.append(error)

    monkeypatch.setattr(crew_api_auth, "_audit_app_credential", _row)
    # The mocked request has no peer: it stands for a direct loopback call, as on ``real``.
    monkeypatch.setattr(crew_api_auth, "is_direct_local_request", lambda _request: True)
    change, expected = STATES[state]
    run, own_status, own_code = EXITS[exit_]
    if change is not None:
        # Off the loop, as the owner's own change is made: the record's lock is waited for.
        await asyncio.to_thread(change, store, grant_id, clock)
    answer = await run(monkeypatch, request)
    assert answer is not None
    said = json.loads(answer.body)  # type: ignore[union-attr,arg-type]
    status, code = expected or (own_status, own_code)
    assert (answer.status, said["error"]["code"]) == (status, code), said
    assert len(written) == 1, written
