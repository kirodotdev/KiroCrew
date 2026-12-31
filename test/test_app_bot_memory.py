"""The Bot memory the owner gives an installed App, on a real grant record.

An install of an App whose grant holds ``bots:chat`` stores ``read``, and the bot
messaging routes refuse it (``crew_api_bot_messaging_app``: they need ``read_write``).
The owner's ``read_write`` pick on the install approval or the App's page
(``PUT /api/apps/{name}/bot-memory``) is stored and the routes serve the App; setting
it back to ``read`` refuses it again. Only the owner may change it.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from chat_test_helpers import _make_state
from test_crew_api_app_credential import audit as _audit_fixture  # noqa: F401
from test_crew_api_app_credential import clock as _clock_fixture  # noqa: F401
from test_crew_api_app_credential import store as _store_fixture  # noqa: F401

from kiro_crew.apps import manager_records
from kiro_crew.apps.manager_records import InstalledApp
from kiro_crew.apps.routes_bot_memory import handle_bot_memory
from kiro_crew.dashboard import crew_api_bot_messaging_app as app_gate
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import local_authorization_installed as installed

APP = "notes-app"
OWNER = "U_OWNER"

store = _store_fixture
clock = _clock_fixture
audit = _audit_fixture


@pytest.fixture
def grant(store, monkeypatch) -> str:
    """A live installed grant of *APP* that holds ``bots:chat``, as the owner's enable makes."""
    monkeypatch.setattr(installed, "sel", lambda: Mock(spec=["log_api_access"]))
    manager_records.app_dir(APP).mkdir(parents=True, exist_ok=True)
    manager_records._write_installed(
        APP,
        InstalledApp(name=APP, version="1.0.0", enabled=True, installedAt="2026-12-31T00:00:00Z"),
    )
    terms = installed.InstalledTerms("Notes", ["responses:write", "bots:chat"], "install-1")
    grant_id = installed.turn_on(store, APP, terms, caller="app_enable")
    assert grant_id is not None
    return grant_id


def _gate(store: la.LocalAuthorization, grant_id: str, monkeypatch) -> object:
    """What the bot messaging routes resolve for the App's credential, or their refusal."""
    from kiro_crew.channel_host import bot_messaging
    from kiro_crew.dashboard import crew_api_grant_turn

    monkeypatch.setattr("kiro_crew.config.loader.KiroCrewConfig.load", lambda: None)
    monkeypatch.setattr(crew_api_grant_turn, "bots_of", lambda credential, cfg=None: ["Momo"])
    monkeypatch.setattr(bot_messaging, "bots_of", lambda cfg: {"momo": "Momo"})
    credential = SimpleNamespace(kind=la.KIND_INSTALLED, app=APP, grant_id=grant_id)
    try:
        return app_gate._resolve_now(credential)
    except app_gate.AppRefused as refused:
        return refused.code


def _request(tmp_path, method, body=None, *, app_claim=""):
    state = _make_state(tmp_path)
    state.owner_id = OWNER
    app = web.Application()
    app["state"] = state
    req = make_mocked_request(
        method, f"/api/apps/{APP}/bot-memory", app=app, match_info={"name": APP}
    )
    req["app"] = app_claim
    req["user"] = OWNER if not app_claim else app_claim

    async def _json():
        return body

    req.json = _json  # type: ignore[method-assign]
    return req


async def _call(req):
    resp = await handle_bot_memory(req)
    return resp.status, json.loads(resp.body)


def test_a_default_install_is_read_and_the_bot_messaging_routes_refuse_it(
    store, grant, monkeypatch
):
    assert store.memory_setting(grant) == "read"
    assert _gate(store, grant, monkeypatch) == "memory_setting_refused"


@pytest.mark.asyncio
async def test_the_owners_read_write_pick_is_stored_and_serves_the_app_until_set_back(
    tmp_path, store, grant, monkeypatch
):
    assert await _call(_request(tmp_path, "GET")) == (200, {"memory": "read"})
    assert await _call(_request(tmp_path, "PUT", {"memory": "read_write"})) == (
        200,
        {"memory": "read_write"},
    )
    assert store.memory_setting(grant) == "read_write"
    served = _gate(store, grant, monkeypatch)
    assert isinstance(served, app_gate.App) and served.name == APP
    assert await _call(_request(tmp_path, "PUT", {"memory": "read"})) == (200, {"memory": "read"})
    assert _gate(store, grant, monkeypatch) == "memory_setting_refused"


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{"memory": "none"}, {"memory": "write"}, {}, None, []])
async def test_a_choice_that_is_not_read_or_read_write_is_refused(tmp_path, store, grant, body):
    status, answer = await _call(_request(tmp_path, "PUT", body))
    assert (status, answer["code"]) == (400, "invalid_bot_memory")
    assert store.memory_setting(grant) == "read"


@pytest.mark.asyncio
async def test_the_app_itself_cannot_widen_its_memory(tmp_path, store, grant):
    resp = await handle_bot_memory(
        _request(tmp_path, "PUT", {"memory": "read_write"}, app_claim=APP)
    )
    assert resp.status == 403
    assert store.memory_setting(grant) == "read"


@pytest.mark.asyncio
async def test_a_choice_made_before_the_app_is_on_is_the_one_its_grant_gets(
    tmp_path, store, monkeypatch
):
    """The install approval runs before the App is turned on, so there is no grant yet."""
    from kiro_crew.apps import crew_api_grant

    monkeypatch.setattr(installed, "sel", lambda: Mock(spec=["log_api_access"]))
    manager_records.app_dir(APP).mkdir(parents=True, exist_ok=True)
    manager_records._write_installed(
        APP,
        InstalledApp(name=APP, version="1.0.0", enabled=False, installedAt="2026-12-31T00:00:00Z"),
    )
    assert crew_api_grant._bot_memory(APP) == "read"
    assert await _call(_request(tmp_path, "PUT", {"memory": "read_write"})) == (
        200,
        {"memory": "read_write"},
    )
    terms = installed.InstalledTerms(
        "Notes", ["responses:write", "bots:chat"], "i", crew_api_grant._bot_memory(APP)
    )
    grant_id = installed.turn_on(store, APP, terms, caller="app_enable")
    assert store.memory_setting(grant_id) == "read_write"
    # A reinstall is a new install record: it starts at read again.
    manager_records._write_installed(
        APP,
        InstalledApp(name=APP, version="1.0.0", enabled=False, installedAt="2027-01-01T00:00:00Z"),
    )
    assert crew_api_grant._bot_memory(APP) == "read"


@pytest.mark.asyncio
async def test_the_page_shows_what_the_live_grant_enforces(tmp_path, store, grant):
    """The live grant is what the routes read, so it is what the page reads too."""
    installed.set_memory(store, APP, "read_write", caller="owner")
    assert await _call(_request(tmp_path, "GET")) == (200, {"memory": "read_write"})


@pytest.mark.asyncio
async def test_a_grant_write_that_fails_changes_neither_setting(
    tmp_path, store, grant, monkeypatch
):
    from kiro_crew.apps import bot_grants

    installed.set_memory(store, APP, "read_write", caller="owner")
    bot_grants.set_app_bot_memory(APP, "read_write")

    def busy(*_a, **_k):
        raise la.RecordBusy("the grant record is in use")

    monkeypatch.setattr(installed, "set_memory", busy)
    status, answer = await _call(_request(tmp_path, "PUT", {"memory": "read"}))
    assert (status, answer["code"]) == (500, "bot_memory_not_saved")
    assert store.memory_setting(grant) == "read_write"
    assert bot_grants.read_app_bot_memory(APP) == "read_write"
    assert await _call(_request(tmp_path, "GET")) == (200, {"memory": "read_write"})


@pytest.mark.asyncio
async def test_narrowing_to_read_ends_the_grants_running_turns(tmp_path, store, grant, monkeypatch):
    from unittest.mock import AsyncMock

    from kiro_crew.dashboard import crew_api_response_cancel

    stop = AsyncMock(return_value=1)
    monkeypatch.setattr(crew_api_response_cancel, "stop_turns_of_grant", stop)
    await _call(_request(tmp_path, "PUT", {"memory": "read"}))
    stop.assert_not_awaited()  # it was read already: nothing narrowed
    await _call(_request(tmp_path, "PUT", {"memory": "read_write"}))
    stop.assert_not_awaited()
    await _call(_request(tmp_path, "PUT", {"memory": "read"}))
    stop.assert_awaited_once()
    assert stop.await_args.args[1] == grant


def test_a_record_that_does_not_parse_is_replaced_by_the_owners_write(store, grant):
    from kiro_crew.apps import bot_grant_store, bot_grants

    path = bot_grant_store.grants_path(APP)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError):
        bot_grants.read_app_bot_memory(APP)
    assert bot_grants.set_app_bot_memory(APP, "read_write") == "read_write"
    assert bot_grants.read_app_bot_memory(APP) == "read_write"
    path.write_text("{not json", encoding="utf-8")
    assert bot_grants.set_app_granted_bots(APP, []) == []
    assert bot_grants.read_app_bot_memory(APP) == "read"


@pytest.mark.asyncio
async def test_a_narrowing_left_half_done_is_finished_and_its_turns_end(
    tmp_path, store, grant, monkeypatch
):
    """The live grant took read but the stored choice did not: the retry ends the turns."""
    from unittest.mock import AsyncMock

    from kiro_crew.apps import bot_grants
    from kiro_crew.dashboard import crew_api_response_cancel

    bot_grants.set_app_bot_memory(APP, "read_write")
    stop = AsyncMock(return_value=1)
    monkeypatch.setattr(crew_api_response_cancel, "stop_turns_of_grant", stop)
    assert store.memory_setting(grant) == "read"
    assert await _call(_request(tmp_path, "PUT", {"memory": "read"})) == (200, {"memory": "read"})
    stop.assert_awaited_once()
    assert bot_grants.read_app_bot_memory(APP) == "read"


@pytest.mark.asyncio
async def test_a_widening_the_live_grant_refuses_is_not_kept_for_the_next_enable(
    tmp_path, store, grant, monkeypatch
):
    from kiro_crew.apps import bot_grants, crew_api_grant

    def busy(*_a, **_k):
        raise la.RecordBusy("the grant record is in use")

    monkeypatch.setattr(installed, "set_memory", busy)
    status, answer = await _call(_request(tmp_path, "PUT", {"memory": "read_write"}))
    assert (status, answer["code"]) == (500, "bot_memory_not_saved")
    assert store.memory_setting(grant) == "read"
    assert bot_grants.read_app_bot_memory(APP) == "read"
    assert crew_api_grant._bot_memory(APP) == "read"
