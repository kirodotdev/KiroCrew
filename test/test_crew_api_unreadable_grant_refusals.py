"""An app's open read whose grant record cannot be read again, or is gone, is refused
with one ``denied`` row, as every other refusal of an open request is."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
import test_crew_api_installed_grant_routes as _routes
import test_crew_api_open_request_scopes as _scopes
from aiohttp import web
from test_crew_api_app_credential import _bearer
from test_crew_api_installed_grant_routes import _tok

from kiro_crew.dashboard import crew_api_grant_self, crew_api_owner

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


def _denied(audit) -> list[dict[str, Any]]:
    seen = [call.kwargs for call in audit.log_api_access.call_args_list]
    return [row for row in seen if row["outcome"] == "denied"]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/v1/models", "/v1/crew/capabilities", "/v1/crew/bots"])
async def test_a_list_of_bots_whose_grant_cannot_be_read_again_leaves_one_denied_row(
    real, store, audit, monkeypatch, grant_id, path
) -> None:
    from test_crew_api_bots import _bot, _cfg

    from kiro_crew.dashboard import crew_api_bots

    roster = _cfg(alpha=_bot("alpha"))
    monkeypatch.setattr(crew_api_bots, "KiroCrewConfig", SimpleNamespace(load=lambda: roster))
    monkeypatch.setattr(crew_api_bots, "_bot_identities", lambda _cfg: dict(_routes.ROSTER))
    access, reads = crew_api_owner._access_now, []

    async def _then_unreadable(request: web.Request) -> object:
        reads.append(1)
        return await access(request) if len(reads) == 1 else None

    monkeypatch.setattr(crew_api_owner, "_access_now", _then_unreadable)
    audit.log_api_access.reset_mock()
    answer = await real.get(path, headers=_bearer(_tok(store)))
    body = await answer.json()
    assert (answer.status, body["error"]["code"]) == (503, "instance_unavailable"), body
    assert [row["error"] for row in _denied(audit)] == ["instance_unavailable"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "found, status, code", [("raises", 503, "instance_unavailable"), ("gone", 404, "not_found")]
)
async def test_a_grant_that_cannot_be_read_last_leaves_one_denied_row(
    real, store, audit, monkeypatch, grant_id, found, status, code
) -> None:
    judge = crew_api_grant_self.route_refusal_now

    def _unreadable(_grant_id: str) -> Any:
        if found == "raises":
            raise OSError("the record cannot be read")
        return None

    async def _judged_then_lost(*args: Any, **kwargs: Any) -> web.Response | None:
        denied = await judge(*args, **kwargs)
        monkeypatch.setattr(store, "grant", _unreadable)
        return denied

    monkeypatch.setattr(crew_api_grant_self, "route_refusal_now", _judged_then_lost)
    audit.log_api_access.reset_mock()
    answer = await real.get("/v1/crew/grant", headers=_bearer(_tok(store)))
    body = await answer.json()
    assert (answer.status, body["error"]["code"]) == (status, code), body
    assert [row["error"] for row in _denied(audit)] == [code]


def _broken(*_args: Any, **_kwargs: Any) -> Any:
    raise OSError("the record cannot be read")


async def _holds(**_kwargs: Any) -> None:
    return None


@pytest.mark.asyncio
@pytest.mark.parametrize("which", ["wake", "goals"])
async def test_a_bot_check_that_cannot_read_its_record_leaves_one_denied_row(
    monkeypatch, which
) -> None:
    """A Bot route's last check, asked again before the answer, refuses an unreadable roster
    or grant record through the same exit as a Bot taken away."""
    from aiohttp.test_utils import make_mocked_request

    from kiro_crew.dashboard import crew_api_auth, crew_api_bot_goals, crew_api_bot_wake
    from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY, JUDGE_AGAIN_KEY

    rows: list[tuple[Any, ...]] = []

    async def _row(*args: Any) -> None:
        rows.append(args)

    monkeypatch.setattr(crew_api_auth, "_audit_app_credential", _row)
    request = make_mocked_request("GET", "/v1/crew/bots/alpha")
    request[CREDENTIAL_KEY] = SimpleNamespace(grant_id="grt_x")
    # The judgement the shell leaves on the request: the credential holds.
    request[JUDGE_AGAIN_KEY] = _holds
    if which == "wake":
        monkeypatch.setattr(crew_api_bot_wake, "_admit", _broken)
        answer = await crew_api_bot_wake._bot_refusal(request, "grt_x", "alpha")
    else:
        monkeypatch.setattr(crew_api_bot_goals, "KiroCrewConfig", SimpleNamespace(load=_broken))
        answer = await crew_api_bot_goals._bot_refusal(request, "grt_x", "alpha", "goals")
    assert answer is not None and answer.status == 503
    assert [row[2] for row in rows] == ["instance_unavailable"]


@pytest.mark.asyncio
async def test_a_read_whose_scope_went_while_it_was_answered_leaves_one_denied_row(
    real, store, audit, monkeypatch, grant_id
) -> None:
    left = [scope for scope in _routes.ALL if scope != "conversations:read"]
    _scopes._withdraw_while_answering(monkeypatch, lambda: _scopes._narrow(store, grant_id, left))
    audit.log_api_access.reset_mock()
    answer = await real.get("/v1/conversations", headers=_bearer(_tok(store)))
    body = await answer.json()
    assert (answer.status, body["error"]["code"]) == (403, "insufficient_scope"), body
    assert len(_denied(audit)) == 1


@pytest.mark.asyncio
async def test_a_change_whose_scope_went_while_its_body_came_leaves_one_denied_row(
    real, store, audit, monkeypatch, grant_id
) -> None:
    import asyncio

    from test_crew_api_response_withdrawal import _withdraw

    from kiro_crew.testing.wait import await_until

    body = b'{"metadata": {"k": "new"}}'
    let_in = asyncio.Event()
    verify, loop = store.verify, asyncio.get_running_loop()

    def _verify(*args: Any, **kwargs: Any) -> Any:
        found = verify(*args, **kwargs)
        loop.call_soon_threadsafe(let_in.set)
        return found

    monkeypatch.setattr(store, "verify", _verify)

    async def _slowly():
        yield body[:5]
        await await_until(let_in, what="the request to be let in")
        await _withdraw("responses_write", monkeypatch, store, grant_id)
        yield body[5:]

    headers = {
        **_bearer(_tok(store)),
        "Content-Type": "application/json",
        "Content-Length": str(len(body)),
    }
    audit.log_api_access.reset_mock()
    answer = await real.post("/v1/conversations", headers=headers, data=_slowly())
    said = await answer.json()
    assert (answer.status, said["error"]["code"]) == (403, "insufficient_scope"), said
    assert len(_denied(audit)) == 1


@pytest.mark.asyncio
async def test_a_grant_record_unreadable_at_the_later_check_leaves_one_denied_row(
    real, store, audit, monkeypatch, grant_id
) -> None:
    """Let in, then the record cannot be read when the open read is judged again."""
    verify, broken = store.verify, []

    def _verify(*args: Any, **kwargs: Any) -> Any:
        if broken:
            raise OSError("the record cannot be read")
        return verify(*args, **kwargs)

    monkeypatch.setattr(store, "verify", _verify)
    _scopes._withdraw_while_answering(monkeypatch, lambda: broken.append(1))
    audit.log_api_access.reset_mock()
    answer = await real.get("/v1/conversations", headers=_bearer(_tok(store)))
    body = await answer.json()
    assert (answer.status, body["error"]["code"]) == (401, "invalid_token"), body
    assert [row["error"] for row in _denied(audit)] == ["token-invalid"]
