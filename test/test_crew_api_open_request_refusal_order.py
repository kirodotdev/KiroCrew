"""An open request is refused for the same reason as a fresh one.

When the owner pauses a grant and takes a scope away in one change while a read is open,
the open read and the app's next request give one answer: what the credential lacks
first, the pause last (dashboard-token-auth.md, the order ``refusal_for`` reads).
"""

from __future__ import annotations

from typing import Any

import pytest
import test_crew_api_open_request_scopes as _open
from aiohttp import web
from test_crew_api_app_credential import _bearer
from test_crew_api_installed_grant_routes import ALL, APP, _tok

from kiro_crew.dashboard import local_authorization_installed as installed

_hermetic_home = _open._hermetic_home
_a_real_install_of_each_app = _open._a_real_install_of_each_app
audit = _open.audit
clear_nonces = _open.clear_nonces
clock = _open.clock
enabled = _open.enabled
real = _open.real
rows = _open.rows
store = _open.store
grant_id = _open.grant_id


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/v1/conversations", "/v1/conversations/{conv}"])
async def test_a_pause_and_a_lost_scope_in_one_change_answer_as_a_fresh_request(
    real, store, monkeypatch, grant_id, path
) -> None:
    things = await _open._things(real, store)
    headers = _bearer(_tok(store))

    def _paused_and_narrowed() -> None:
        _open._narrow(store, grant_id, [s for s in ALL if s != "conversations:read"])
        assert installed.turn_off(store, APP, caller="app_disable") == grant_id

    build = web.json_response
    _open._withdraw_while_answering(monkeypatch, _paused_and_narrowed)
    answer = await real.get(path.format(**things), headers=headers)
    body: Any = await answer.json()
    monkeypatch.setattr(web, "json_response", build)
    retry = await real.get(path.format(**things), headers=headers)
    again: Any = await retry.json()
    assert (answer.status, body["error"]["code"]) == (403, "insufficient_scope"), body
    assert (retry.status, again["error"]["code"]) == (403, "insufficient_scope"), again
