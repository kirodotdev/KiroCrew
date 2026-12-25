"""A request on an ``app_route`` route writes at most one ``denied`` row, and only the
shell lets it out.

One test per cell of the table in ``tests-local/open-request-scopes/audit-rows.md``: what
the owner takes away (a pause, a revoke, the route's scope) and when (before the body,
while the command itself runs, at the last check), with the exact count of ``denied``
rows and the final answer; the Bot create's cells are in
``test_crew_api_one_denied_row_bots.py``. Also: a held row leaves on an unexpected error, a row
of what really happened stays, a judged answer is not judged twice, and ``refused_again``
judges the credential itself.
"""

from __future__ import annotations

import json
import subprocess
from typing import Any

import pytest
import test_crew_api_app_credential as kit
from aiohttp import web
from test_crew_api_app_route_shell import CHANGES as GH_CHANGES
from test_crew_api_app_route_shell import _pause, _Rows, registered
from test_crew_api_github_commands import APP_A, USER, _as_app, _asks_for_a_review
from test_crew_api_github_commands import _installed_token as _gh_token
from test_crew_api_github_commands import _pull
from test_crew_api_github_commands import _request as _gh_request
from test_crew_api_github_commands import world
from token_auth_helpers import clear_nonces  # noqa: F401 -- autouse fixture

from kiro_crew import github_runner
from kiro_crew.apps import github_cli_sdk
from kiro_crew.dashboard import crew_api_auth
from kiro_crew.dashboard import crew_api_github_commands as gh_route
from kiro_crew.dashboard import crew_api_owner
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY

audit, clock, store = kit.audit, kit.clock, kit.store
__all__ = ["world"]

pytestmark = pytest.mark.asyncio


async def _served(tmp_path, key: tuple[str, str], request: web.Request) -> tuple[int, Any]:
    response = await registered(tmp_path)[key](request)
    assert response.headers["Crew-API-Version"] == "1.0"
    return response.status, json.loads(response.body)


def _gh(store, command_id: str, body: Any) -> web.Request:
    token = _gh_token(store, APP_A)
    return _as_app(_gh_request(command_id, body, token), store, token)


def _gh_world(world) -> None:
    """App A holds a second scope, so removing ``github:run`` leaves it a grant."""
    world.manifests[APP_A]["crewApi"] = ["responses:write", "github:run"]


# ── gh command: before the body ───────────────────────────────────────────────


@pytest.mark.parametrize("change", list(GH_CHANGES))
async def test_a_command_changed_before_its_body_is_told_the_change_once(
    tmp_path, store, clock, world, monkeypatch, change
) -> None:
    _gh_world(world)
    request = _gh(store, USER, {"args": ["api", "user"]})
    make, status, code = GH_CHANGES[change]
    make(store, request[CREDENTIAL_KEY].grant_id)
    rows = _Rows(monkeypatch)
    got, body = await _served(tmp_path, gh_route.ROUTE_KEY, request)
    assert (got, body["error"]["code"], world.calls) == (status, code, [])
    assert len(rows.denied()) == 1, rows.denied()


# ── gh command: while the command itself runs ─────────────────────────────────


@pytest.mark.parametrize("change", list(GH_CHANGES))
async def test_a_command_refused_while_it_ran_writes_one_row(
    tmp_path, store, clock, world, monkeypatch, change
) -> None:
    """The gateway's own read of the pull request runs, the owner takes access away, and
    the gh code refuses: its row is held, and the judgement's one row stands."""
    _gh_world(world)
    request = _asks_for_a_review(store, world, monkeypatch)
    grant_id = request[CREDENTIAL_KEY].grant_id
    make, status, code = GH_CHANGES[change]
    rows = _Rows(monkeypatch)

    def _read_then_changed(argv, **kw):
        world.calls.append((list(argv), kw))
        make(store, grant_id)
        return _pull("bot/fix")

    monkeypatch.setattr(github_runner, "run_gh", _read_then_changed)
    got, body = await _served(tmp_path, gh_route.ROUTE_KEY, request)
    assert (got, body["error"]["code"], len(world.calls)) == (status, code, 1), body
    assert len(rows.denied()) == 1, rows.denied()


@pytest.mark.parametrize("change", list(GH_CHANGES))
async def test_a_command_that_ran_keeps_its_row_and_writes_one_denied_row(
    tmp_path, store, clock, world, monkeypatch, change
) -> None:
    """The command ran, then access went: it is told it ran, its row of the run stays, and
    the judgement writes the one ``denied`` row."""
    _gh_world(world)
    request = _gh(store, USER, {"args": ["api", "user"]})
    grant_id = request[CREDENTIAL_KEY].grant_id
    make, _status, _code = GH_CHANGES[change]
    rows = _Rows(monkeypatch)

    def _ran_then_changed(argv, **kw):
        world.calls.append((list(argv), kw))
        # The run's own row, as github_runner writes it.
        rows.trail.log_api_access(caller="app:x", outcome="allowed", error="")
        make(store, grant_id)
        return subprocess.CompletedProcess([], 0, stdout="printed", stderr="")

    monkeypatch.setattr(github_runner, "run_gh", _ran_then_changed)
    got, body = await _served(tmp_path, gh_route.ROUTE_KEY, request)
    assert (got, body["exit_code"], body["stdout"]) == (200, 0, ""), body
    outcomes = [c.kwargs["outcome"] for c in rows.trail.log_api_access.call_args_list]
    assert outcomes.count("allowed") == 1, outcomes
    assert len(rows.denied()) == 1, rows.denied()


@pytest.mark.parametrize("change", list(GH_CHANGES))
async def test_gh_that_cannot_start_is_told_so_with_one_row(
    tmp_path, store, clock, world, monkeypatch, change
) -> None:
    """Nothing ran: the 503 stands, with the gh code's one row and no judgement's."""
    _gh_world(world)
    request = _gh(store, USER, {"args": ["api", "user"]})
    grant_id = request[CREDENTIAL_KEY].grant_id
    make, _status, _code = GH_CHANGES[change]
    rows = _Rows(monkeypatch)

    def _missing(**_kw):
        make(store, grant_id)
        raise github_runner.SetupError("no gh")

    monkeypatch.setattr(github_runner, "resolve_gh", _missing)
    got, body = await _served(tmp_path, gh_route.ROUTE_KEY, request)
    assert (got, body["error"]["code"]) == (503, "instance_unavailable"), body
    assert rows.denied() == [github_cli_sdk.GH_UNAVAILABLE]


# ── gh command: at the last check ─────────────────────────────────────────────


@pytest.mark.parametrize("change", list(GH_CHANGES))
async def test_a_refused_command_whose_access_went_at_the_last_check_writes_one_row(
    tmp_path, store, clock, world, monkeypatch, change
) -> None:
    """A command App A does not declare is refused; access goes as the last check asks
    again why: the answer is that check's, with its one row, and the gh code's is dropped."""
    _gh_world(world)
    foreign = "GET repos/{owner}/{repo}"  # App B's command
    request = _gh(store, foreign, {"args": ["api", "repos/o/r"]})
    grant_id = request[CREDENTIAL_KEY].grant_id
    make, _status, _code = GH_CHANGES[change]
    rows = _Rows(monkeypatch)
    since = github_cli_sdk.GithubCliSDK._refusal_since

    def _changed_then_asked(sdk: Any, *args: Any, **kwargs: Any) -> str:
        make(store, grant_id)
        return since(sdk, *args, **kwargs)

    monkeypatch.setattr(github_cli_sdk.GithubCliSDK, "_refusal_since", _changed_then_asked)
    judge = crew_api_owner.route_refusal_now
    judged: list[int] = []

    async def _holds_until_the_last_check(request: web.Request, key: Any, **kw: Any) -> Any:
        # The body read and the answer's judgement pass; the last check finds the change.
        judged.append(1)
        return None if len(judged) <= 2 else await judge(request, key, **kw)

    monkeypatch.setattr(crew_api_owner, "route_refusal_now", _holds_until_the_last_check)
    got, body = await _served(tmp_path, gh_route.ROUTE_KEY, request)
    assert (got, body["error"]["code"]) == (403, gh_route.COMMAND_REFUSED), body
    assert body["error"]["reason"] == github_cli_sdk.NOT_ENABLED
    assert rows.denied() == [github_cli_sdk.NOT_ENABLED]


# ── the "already judged" mark ─────────────────────────────────────────────────


async def test_an_answer_the_handler_judged_is_not_refused_by_a_second_judgement(
    tmp_path, store, clock, world, monkeypatch
) -> None:
    """The handler's own ``judged_answer`` let the 400 stand: the shell does not judge it a
    second time, which would refuse it and write a second judgement's row."""
    request = _gh(store, USER, {"args": ["api", "repos/o/r"]})
    grant_id = request[CREDENTIAL_KEY].grant_id
    rows = _Rows(monkeypatch)
    judge = crew_api_owner.route_refusal_now
    judged: list[int] = []

    async def _paused_after_the_handler(request: web.Request, key: Any, **kw: Any) -> Any:
        # Once as the body is read, once by the handler's ``judged_answer``; a third
        # judgement finds the grant paused.
        judged.append(1)
        if len(judged) == 3:
            _pause(store, grant_id)
        return await judge(request, key, **kw)

    monkeypatch.setattr(crew_api_owner, "route_refusal_now", _paused_after_the_handler)
    got, body = await _served(tmp_path, gh_route.ROUTE_KEY, request)
    assert (got, body["error"]["code"]) == (400, "invalid_request"), body
    assert rows.denied() == [github_cli_sdk.INVALID_ARGUMENTS]


# ── an unexpected exit of the handler ─────────────────────────────────────────


def _shelled(raised: BaseException) -> Any:
    async def _handler(request: web.Request) -> web.StreamResponse:
        crew_api_owner.denied_row(request, lambda: _write(request))
        raise raised

    def _write(_request: web.Request) -> None:
        from kiro_crew.sel import sel

        sel().log_api_access(caller="app:x", outcome="denied", error="held")

    return crew_api_owner.app_route(_handler, gh_route.ROUTE_KEY)


async def test_an_http_error_out_of_the_handler_is_a_contract_error_with_its_row(
    store, clock, world, monkeypatch
) -> None:
    request = _gh(store, USER, {"args": ["api", "user"]})
    rows = _Rows(monkeypatch)
    response = await _shelled(web.HTTPConflict())(request)
    body = json.loads(response.body)
    assert response.status == 409 and body["error"]["request_id"].startswith("req_"), body
    assert rows.denied() == ["held"]


async def test_an_unexpected_error_out_of_the_handler_still_lets_its_row_out(
    store, clock, world, monkeypatch
) -> None:
    request = _gh(store, USER, {"args": ["api", "user"]})
    rows = _Rows(monkeypatch)
    with pytest.raises(RuntimeError):
        await _shelled(RuntimeError("boom"))(request)
    assert rows.denied() == ["held"]


# ── refused_again judges the credential itself ────────────────────────────────


@pytest.mark.parametrize("paused", [False, True])
async def test_refused_again_judges_the_credential_first_by_itself(
    store, clock, world, monkeypatch, paused
) -> None:
    """No judgement left on the request: the row of the route it matched is asked."""
    request = _gh(store, USER, {"args": ["api", "user"]})
    if paused:
        _pause(store, request[CREDENTIAL_KEY].grant_id)
    rows = _Rows(monkeypatch)
    answer = await crew_api_auth.refused_again(request, 404, "not_found", "gone")
    want = (403, "grant_paused") if paused else (404, "not_found")
    assert (answer.status, json.loads(answer.body)["error"]["code"]) == want
    assert len(rows.denied()) == 1, rows.denied()
