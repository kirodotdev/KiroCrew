"""A Shared Crew teammate and an ``owner_remote`` credential gain nothing from each other.

Both are admitted by the owner gate (``require_owner_dashboard_request``), each by its own
check. These requests are held against both checks at once.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from shared_crew_host_isolation import host_isolation  # noqa: F401
from test_crew_api_owner_remote import CREDENTIAL
from test_shared_crew_teammate_owner_access import OWNER, TEAMMATES, _publish
from test_teammate_rules import _created_by, _Log

from kiro_crew.dashboard.crew_api_entry_grants import renew_grant
from kiro_crew.dashboard.crew_api_owner_remote import REMOTE_KEY, admitted
from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
from kiro_crew.shared_crew import owner
from kiro_crew.shared_crew.contracts import ACTOR_REQUEST_KEY
from kiro_crew.shared_crew.teammate_access import (
    is_shared_crew_teammate,
    owner_rule_of,
    teammate_owns_target,
)

pytestmark = pytest.mark.usefixtures("host_isolation")


@pytest.fixture(autouse=True)
def _shared_crew(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    owner.set_owner_subject(OWNER)


def _request(who: str, method: str, path: str, **match_info: str) -> Any:
    app = web.Application()
    app["state"] = SimpleNamespace(owner_id=OWNER, conversation_log=None, knowledge_store=None)
    request = make_mocked_request(method, path, app=app, match_info=match_info)
    _publish(request, who)
    return request


@pytest.mark.asyncio
@pytest.mark.parametrize("who", TEAMMATES)
async def test_a_remote_credential_gets_nothing_from_the_teammate_door(who: str) -> None:
    request = _request(who, "DELETE", "/api/sessions/s1", key="s1")
    request.app["state"].conversation_log = _Log(_created_by(request[ACTOR_REQUEST_KEY].principal))
    assert await require_owner_dashboard_request(request, "session.delete") is None

    # The same request under a remote credential, the teammate's marks left on it.
    request["app"] = request["user"] = f"owner-remote:{CREDENTIAL.grant_id}"
    request[REMOTE_KEY] = CREDENTIAL

    assert not is_shared_crew_teammate(request)
    assert not await teammate_owns_target(request)
    refused = await require_owner_dashboard_request(request, "session.delete")
    assert refused is not None and refused.status == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("who", TEAMMATES)
async def test_a_teammate_gets_nothing_from_the_remote_credential_door(who: str) -> None:
    # A route on the credential's list that the teammate table keeps for the owner.
    delete = _request(who, "DELETE", "/v1/crew/owner/bots/scout", slug="scout")
    assert admitted(delete) is None
    refused = await require_owner_dashboard_request(delete, "bot.delete")
    assert refused is not None and refused.status == 403

    # A new route the table leaves to its handler: the handler refuses the teammate.
    renew = _request(who, "POST", "/v1/crew/owner/grants/g1/renew", grant_id="g1")
    rule = owner_rule_of(renew)
    assert rule is not None and rule.held_in
    answer = await renew_grant(renew)
    assert answer.status == 403
    # The host-owner check's own words: a later refusal also says ``owner_only``.
    assert json.loads(answer.body) == {
        "error": "host owner authorization required",
        "code": "owner_only",
    }
