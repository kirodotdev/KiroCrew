"""Identity guards for binding-only updates and avatar staging."""

import pytest
from aiohttp import FormData, web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
from kiro_crew.dashboard.handlers.undo_identity_guard import (
    REQ_CARD_UNDO_CREWMATE_EXPECT,
    UNDO_IDENTITY_CHANGED_CODE,
    UNDO_IDENTITY_CHANGED_MESSAGE,
)

_MEMBER_ID = "live-member"
_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64 + b"\x00\x00\x00\x00IEND\xaeB`\x82"
_CASES = [
    pytest.param(_MEMBER_ID, 200, id="matching"),
    pytest.param("previous-member", 409, id="mismatch"),
    pytest.param(None, 200, id="absent"),
    pytest.param("", 200, id="empty"),
]


@pytest.fixture(autouse=True)
def _seed_owner(_floor_monkeypatch):
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda request: True,
    )
    cfg = KiroCrewConfig.load()
    cfg.agents["existing"] = KiroCrewAgentConfig(kiro_agent="kirocrew", member_id=_MEMBER_ID)
    cfg.default_agent = "existing"
    cfg.save()


def _app(expected):
    from kiro_crew.dashboard.handlers import (
        api_kirocrew_agent_avatar_upload,
        api_kirocrew_agent_update,
    )

    @web.middleware
    async def arm_identity(request, handler):
        if expected is not None:
            request[REQ_CARD_UNDO_CREWMATE_EXPECT] = expected
        return await handler(request)

    app = web.Application(middlewares=[arm_identity])
    app.router.add_put("/api/agents/{name}", api_kirocrew_agent_update)
    app.router.add_post("/api/agents/{name}/avatar", api_kirocrew_agent_avatar_upload)
    return app


@pytest.mark.asyncio
@pytest.mark.parametrize("expected,status", _CASES)
async def test_binding_identity_guard(expected, status):
    async with TestClient(TestServer(_app(expected))) as client:
        response = await client.put("/api/agents/existing", json={"kiro_agent": "oncall"})
        assert response.status == status, await response.text()
        body = await response.json()
    if status == 409:
        assert body == {
            "error": UNDO_IDENTITY_CHANGED_MESSAGE,
            "code": UNDO_IDENTITY_CHANGED_CODE,
        }
    else:
        assert body["ok"] is True
    saved = KiroCrewConfig.load().agents["existing"]
    assert saved.kiro_agent == ("kirocrew" if status == 409 else "oncall")
    assert saved.member_id == _MEMBER_ID


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "expected,status",
    [
        pytest.param(_MEMBER_ID, 409, id="armed"),
        pytest.param(None, 200, id="absent"),
        pytest.param("", 200, id="empty"),
    ],
)
async def test_binding_identity_is_checked_under_the_rebind_lock(monkeypatch, expected, status):
    """A crew recreated under the same name after the handler's own checks, but
    before the rebind takes its cross-process lock, is refused, not rebound."""
    from kiro_crew.dashboard.handlers import agents as facade

    original = facade._rebind_crew_locked

    def recreated_first(*args, **kwargs):
        cfg = KiroCrewConfig.load()
        cfg.agents["existing"] = KiroCrewAgentConfig(kiro_agent="kirocrew", member_id="replacement")
        cfg.save()
        return original(*args, **kwargs)

    monkeypatch.setattr(facade, "_rebind_crew_locked", recreated_first)
    async with TestClient(TestServer(_app(expected))) as client:
        response = await client.put("/api/agents/existing", json={"kiro_agent": "oncall"})
        assert response.status == status, await response.text()
        body = await response.json()
    if status == 409:
        assert body == {
            "error": UNDO_IDENTITY_CHANGED_MESSAGE,
            "code": UNDO_IDENTITY_CHANGED_CODE,
        }
    saved = KiroCrewConfig.load().agents["existing"]
    assert saved.kiro_agent == ("kirocrew" if status == 409 else "oncall")
    assert saved.member_id == "replacement"


@pytest.mark.asyncio
@pytest.mark.parametrize("expected,status", _CASES)
async def test_avatar_identity_guard(expected, status):
    from kiro_crew.dashboard.handlers.agents import _pending_avatar_path

    form = FormData()
    form.add_field("file", _PNG, filename="face.png", content_type="image/png")
    async with TestClient(TestServer(_app(expected))) as client:
        response = await client.post("/api/agents/existing/avatar", data=form)
        assert response.status == status, await response.text()
        body = await response.json()
    pending = _pending_avatar_path("existing")
    if status == 409:
        assert body == {
            "error": UNDO_IDENTITY_CHANGED_MESSAGE,
            "code": UNDO_IDENTITY_CHANGED_CODE,
        }
        assert pending is None
    else:
        assert body["ok"] is True and body["staged"] is True
        assert pending is not None
        assert pending.read_bytes() == _PNG
    saved = KiroCrewConfig.load().agents["existing"]
    assert saved.avatar == {}
    assert saved.member_id == _MEMBER_ID


@pytest.mark.asyncio
@pytest.mark.parametrize("armed,status", [(True, 409), (False, 200)])
async def test_masked_starters_refusal_is_armed_only_by_the_owner_route(armed, status):
    from member_goals_helpers import TOKEN

    from kiro_crew.dashboard.handlers import api_kirocrew_agent_update
    from kiro_crew.dashboard.handlers.update_request_keys import REQ_REFUSE_MASKED_STARTERS

    masked = f"Use {TOKEN}"
    cfg = KiroCrewConfig.load()
    cfg.agents["existing"].starters = ["Plan my day", masked]
    cfg.save()

    @web.middleware
    async def arm(request, handler):
        if armed:
            request[REQ_REFUSE_MASKED_STARTERS] = True
        return await handler(request)

    app = web.Application(middlewares=[arm])
    app.router.add_put("/api/agents/{name}", api_kirocrew_agent_update)
    async with TestClient(TestServer(app)) as client:
        response = await client.put("/api/agents/existing", json={"starters": ["Next"]})
        assert response.status == status, await response.text()
        body = await response.json()
    saved = KiroCrewConfig.load().agents["existing"].starters
    if armed:
        assert body["code"] == "starters_masked"
        assert saved == ["Plan my day", masked]
    else:
        assert saved == ["Next"]


@pytest.mark.asyncio
@pytest.mark.parametrize("asked", [True, False])
async def test_changes_are_reported_only_when_the_owner_route_asks(asked):
    from kiro_crew.dashboard.handlers import api_kirocrew_agent_update
    from kiro_crew.dashboard.handlers.update_request_keys import REQ_CAPTURE_CHANGES, REQ_CHANGES

    seen: dict = {}

    @web.middleware
    async def ask(request, handler):
        if asked:
            request[REQ_CAPTURE_CHANGES] = True
        response = await handler(request)
        seen["changes"] = request.get(REQ_CHANGES)
        return response

    app = web.Application(middlewares=[ask])
    app.router.add_put("/api/agents/{name}", api_kirocrew_agent_update)
    async with TestClient(TestServer(app)) as client:
        response = await client.put(
            "/api/agents/existing", json={"description": "d", "max_workers": 2}
        )
        assert response.status == 200, await response.text()
        body = await response.json()
    assert "changes" not in body
    if asked:
        assert seen["changes"]["description"] == ("", "d")
        assert seen["changes"]["max_workers"][1] == 2
    else:
        assert seen["changes"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("asked", [True, False])
async def test_a_write_from_another_process_is_the_before_the_owner_route_reports(
    monkeypatch, asked
):
    # Another process writes the description after the handler read the record and
    # before the save takes the cross-process lock. Both saves keep last write wins;
    # the Owner route's changes name the value the save replaced on disk.
    from kiro_crew.dashboard.handlers import agents as facade
    from kiro_crew.dashboard.handlers import api_kirocrew_agent_update
    from kiro_crew.dashboard.handlers.update_request_keys import REQ_CAPTURE_CHANGES, REQ_CHANGES

    # The handler runs with the facade's globals, so its persist is the facade's.
    persist = facade.persist_member_config

    def another_process_writes_first(*args, **kwargs):
        cfg = KiroCrewConfig.load()
        cfg.agents["existing"].description = "written by the CLI"
        cfg.save()
        persist(*args, **kwargs)

    monkeypatch.setattr(facade, "persist_member_config", another_process_writes_first)
    seen: dict = {}

    @web.middleware
    async def ask(request, handler):
        if asked:
            request[REQ_CAPTURE_CHANGES] = True
        response = await handler(request)
        seen["changes"] = request.get(REQ_CHANGES)
        return response

    app = web.Application(middlewares=[ask])
    app.router.add_put("/api/agents/{name}", api_kirocrew_agent_update)
    async with TestClient(TestServer(app)) as client:
        response = await client.put("/api/agents/existing", json={"description": "sent"})
        body = await response.json()
    from kiro_crew.config.loader import _invalidate_config_cache

    _invalidate_config_cache()
    assert response.status == 200, body
    assert KiroCrewConfig.load().agents["existing"].description == "sent"
    if asked:
        assert seen["changes"]["description"] == ("written by the CLI", "sent")
    else:
        assert seen["changes"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("armed,status", [(True, 409), (False, 200)])
async def test_a_masked_starter_another_process_saves_before_the_write_is_kept(
    monkeypatch, armed, status
):
    # Another process saves a starter the Owner route would mask after the handler's
    # own check and before the save takes the cross-process lock: the armed write
    # refuses on the record on disk instead of deleting that starter.
    from member_goals_helpers import TOKEN

    from kiro_crew.config.loader import _invalidate_config_cache
    from kiro_crew.dashboard.handlers import agents as facade
    from kiro_crew.dashboard.handlers import api_kirocrew_agent_update
    from kiro_crew.dashboard.handlers.update_request_keys import REQ_REFUSE_MASKED_STARTERS

    masked = f"Use {TOKEN}"
    persist = facade.persist_member_config

    def another_process_writes_first(*args, **kwargs):
        cfg = KiroCrewConfig.load()
        cfg.agents["existing"].starters = ["Plan my day", masked]
        cfg.save()
        persist(*args, **kwargs)

    monkeypatch.setattr(facade, "persist_member_config", another_process_writes_first)

    @web.middleware
    async def arm(request, handler):
        if armed:
            request[REQ_REFUSE_MASKED_STARTERS] = True
        return await handler(request)

    app = web.Application(middlewares=[arm])
    app.router.add_put("/api/agents/{name}", api_kirocrew_agent_update)
    async with TestClient(TestServer(app)) as client:
        response = await client.put("/api/agents/existing", json={"starters": ["Next"]})
        assert response.status == status, await response.text()
        body = await response.json()
    _invalidate_config_cache()
    saved = KiroCrewConfig.load().agents["existing"].starters
    if armed:
        assert body["code"] == "starters_masked"
        assert saved == ["Plan my day", masked]
    else:
        assert saved == ["Next"]


@pytest.mark.asyncio
async def test_a_refused_save_keeps_the_staged_avatar_for_a_retry(monkeypatch):
    # The save promotes the staged picture, then persist refuses it (another process
    # saved a masked starter). The upload stays staged, so the same token commits it
    # once the conflict is gone.
    from member_goals_helpers import TOKEN

    from kiro_crew.config.loader import _invalidate_config_cache
    from kiro_crew.dashboard.handlers import agents as facade
    from kiro_crew.dashboard.handlers import (
        api_kirocrew_agent_avatar_upload,
        api_kirocrew_agent_update,
    )
    from kiro_crew.dashboard.handlers.agents import _pending_avatar_path
    from kiro_crew.dashboard.handlers.update_request_keys import REQ_REFUSE_MASKED_STARTERS

    persist = facade.persist_member_config
    races = [True]

    def another_process_writes_first(*args, **kwargs):
        if races:
            races.pop()
            cfg = KiroCrewConfig.load()
            cfg.agents["existing"].starters = ["Plan my day", f"Use {TOKEN}"]
            cfg.save()
        persist(*args, **kwargs)

    monkeypatch.setattr(facade, "persist_member_config", another_process_writes_first)

    @web.middleware
    async def arm(request, handler):
        request[REQ_REFUSE_MASKED_STARTERS] = True
        return await handler(request)

    app = web.Application(middlewares=[arm])
    app.router.add_put("/api/agents/{name}", api_kirocrew_agent_update)
    app.router.add_post("/api/agents/{name}/avatar", api_kirocrew_agent_avatar_upload)
    form = FormData()
    form.add_field("file", _PNG, filename="face.png", content_type="image/png")
    async with TestClient(TestServer(app)) as client:
        staged = await (await client.post("/api/agents/existing/avatar", data=form)).json()
        save = {
            "starters": ["Next"],
            "avatar": {"kind": "image", "promote": True, "token": staged["token"]},
        }
        refused = await client.put("/api/agents/existing", json=save)
        assert refused.status == 409, await refused.text()
        assert (await refused.json())["code"] == "starters_masked"
        pending = _pending_avatar_path("existing")
        assert pending is not None and pending.read_bytes() == _PNG
        _invalidate_config_cache()
        cfg = KiroCrewConfig.load()
        cfg.agents["existing"].starters = []
        cfg.save()
        retried = await client.put("/api/agents/existing", json=save)
        assert retried.status == 200, await retried.text()
    _invalidate_config_cache()
    saved = KiroCrewConfig.load().agents["existing"]
    assert saved.avatar["kind"] == "image"
    assert saved.avatar["file"].startswith(staged["token"])
    assert _pending_avatar_path("existing") is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "expected,status",
    [
        pytest.param(_MEMBER_ID, 409, id="armed"),
        pytest.param(None, 200, id="absent"),
    ],
)
async def test_avatar_identity_is_checked_again_right_before_staging(monkeypatch, expected, status):
    """A Bot deleted and re-made under the same name by another process after the
    handler's own check, but before staging, does not get the old Bot's picture."""
    from kiro_crew.dashboard.handlers import agents as facade
    from kiro_crew.dashboard.handlers.agents import _pending_avatar_path

    drained = facade._drained_to_thread

    async def recreated_first(fn, *args, **kwargs):
        cfg = KiroCrewConfig.load()
        cfg.agents["existing"] = KiroCrewAgentConfig(kiro_agent="kirocrew", member_id="replacement")
        cfg.save()
        return await drained(fn, *args, **kwargs)

    monkeypatch.setattr(facade, "_drained_to_thread", recreated_first)
    form = FormData()
    form.add_field("file", _PNG, filename="face.png", content_type="image/png")
    async with TestClient(TestServer(_app(expected))) as client:
        response = await client.post("/api/agents/existing/avatar", data=form)
        assert response.status == status, await response.text()
        body = await response.json()
    pending = _pending_avatar_path("existing")
    if status == 409:
        assert body["code"] == UNDO_IDENTITY_CHANGED_CODE
        assert pending is None
    else:
        assert body["staged"] is True and pending is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("stored", [["Plan my day", 42], "Plan my day"])
async def test_a_stored_starter_the_loader_drops_does_not_refuse_the_write(stored):
    # The read shows what the loader keeps, so an entry it drops (not text, or a
    # value that is not a list) is not masked there: the armed write must not
    # refuse on it either, or no starters list could ever be saved again.
    from kiro_crew.config.loader import _invalidate_config_cache, update_config_locked
    from kiro_crew.dashboard.handlers import api_kirocrew_agent_update
    from kiro_crew.dashboard.handlers.update_request_keys import REQ_REFUSE_MASKED_STARTERS

    def write_raw(data: dict) -> dict:
        data["agents"]["existing"]["starters"] = stored
        return data

    update_config_locked(mutate=write_raw)
    _invalidate_config_cache()

    @web.middleware
    async def arm(request, handler):
        request[REQ_REFUSE_MASKED_STARTERS] = True
        return await handler(request)

    app = web.Application(middlewares=[arm])
    app.router.add_put("/api/agents/{name}", api_kirocrew_agent_update)
    async with TestClient(TestServer(app)) as client:
        response = await client.put("/api/agents/existing", json={"starters": ["Next"]})
        assert response.status == 200, await response.text()
    _invalidate_config_cache()
    assert KiroCrewConfig.load().agents["existing"].starters == ["Next"]
