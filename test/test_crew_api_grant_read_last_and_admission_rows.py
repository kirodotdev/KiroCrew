"""The grant read answers the grant as it is when the answer leaves, and a Bot admission
answered ``503`` writes its one ``denied`` row.

A pause after the grant's last read is told, not the ``active`` of that read; a revoke
after it is refused. A turn whose grant record cannot be read is refused with one row
that carries no text of the record; a refusal for a missing Bot or a pause stays one row.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest
import test_crew_api_malformed_grant_record as malformed
from test_crew_api_grant_turn import ASK, PATH, _hermetic_home  # noqa: F401
from test_local_authorization import SUBJECT

from kiro_crew.dashboard import crew_api_grant_self

app = malformed.app
client = malformed.client
clock = malformed.clock
folders = malformed.folders
grants = malformed.grants
_real_token_auth = malformed._real_token_auth
_owner_or_app = malformed._owner_or_app
_denied = malformed._denied
_audited = malformed._audited
SENTINEL = malformed.SENTINEL


def _after_the_last_read(monkeypatch, grants, change) -> None:
    """*change* the grant once, right after the read the grant page is built from."""
    judge, read = crew_api_grant_self.route_refusal_now, grants.grant
    armed: list[bool] = []

    async def _judged(*args: Any, **kwargs: Any) -> Any:
        armed.append(True)
        return await judge(*args, **kwargs)

    def _read_then_changed(grant_id: str) -> Any:
        view = read(grant_id)
        if armed == [True]:
            armed.append(False)
            change(grant_id)
        return view

    monkeypatch.setattr(crew_api_grant_self, "route_refusal_now", _judged)
    monkeypatch.setattr(grants, "grant", _read_then_changed)


@pytest.mark.asyncio
async def test_a_pause_after_the_last_read_is_told_and_not_the_active_of_that_read(
    client, app, grants, monkeypatch
) -> None:
    _audited(monkeypatch, client)
    _after_the_last_read(
        monkeypatch,
        grants,
        lambda grant_id: grants.update(grant_id, pause=True, bots=None, caller=SUBJECT),
    )
    answer = await client.get("/v1/crew/grant", headers=app.headers)
    body = await answer.json()
    assert answer.status == 200, body
    assert body["status"] == "paused"
    assert body["pause"] is not None
    assert _denied(client) == []


@pytest.mark.asyncio
async def test_a_revoke_after_the_last_read_is_refused_with_one_denied_row(
    client, app, grants, monkeypatch
) -> None:
    _audited(monkeypatch, client)
    _after_the_last_read(
        monkeypatch, grants, lambda grant_id: grants.revoke_grant(grant_id, caller=SUBJECT)
    )
    client.audit.log_api_access.reset_mock()
    answer = await client.get("/v1/crew/grant", headers=app.headers)
    body = await answer.json()
    assert (answer.status, body["error"]["code"]) == (401, "token_revoked"), body
    assert len(_denied(client)) == 1


@pytest.mark.asyncio
async def test_a_turn_whose_grant_record_cannot_be_read_leaves_one_denied_row(
    client, app, grants, monkeypatch, caplog
) -> None:
    _audited(monkeypatch, client)

    def _unreadable(_grant_id: str) -> Any:
        raise OSError(SENTINEL)

    monkeypatch.setattr(grants, "memory_setting", _unreadable)
    client.audit.log_api_access.reset_mock()
    caplog.set_level(logging.DEBUG)
    answer = await client.post(PATH, json=ASK, headers=app.headers)
    text = await answer.text()
    assert (answer.status, json.loads(text)["error"]["code"]) == (503, "instance_unavailable")
    assert [row["error"] for row in _denied(client)] == ["instance_unavailable"]
    assert SENTINEL not in text + caplog.text
    assert SENTINEL not in str(client.audit.log_api_access.call_args_list)


@pytest.mark.asyncio
async def test_a_turn_for_a_bot_outside_the_grant_stays_one_denied_row(
    client, app, monkeypatch
) -> None:
    _audited(monkeypatch, client)
    client.audit.log_api_access.reset_mock()
    answer = await client.post(PATH, json={**ASK, "model": "no-such-bot"}, headers=app.headers)
    body = await answer.json()
    assert (answer.status, body["error"]["code"]) == (404, "model_not_found"), body
    assert [row["error"] for row in _denied(client)] == ["model_not_found"]


@pytest.mark.asyncio
async def test_a_turn_of_a_paused_grant_stays_one_denied_row(
    client, app, grants, monkeypatch
) -> None:
    _audited(monkeypatch, client)
    grants.update(app.grant_id, pause=True, bots=None, caller=SUBJECT)
    client.audit.log_api_access.reset_mock()
    answer = await client.post(PATH, json=ASK, headers=app.headers)
    body = await answer.json()
    assert (answer.status, body["error"]["code"]) == (403, "grant_paused"), body
    assert len(_denied(client)) == 1
