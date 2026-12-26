"""The standing grant cards (``owner.grant``, ``owner.revoke``) and the owner action
routes' refusals: what each card shows and sends, and what each route answers for a body,
a caller or an app it does not take."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import change_card_owner_action_grant as grant_card
from kiro_crew import change_card_owner_kinds as kinds
from kiro_crew.change_card_catalog_kinds import CardCatalogError
from kiro_crew.dashboard.handlers import owner_actions as route
from kiro_crew.owner_actions import grants

APP = "fleet-app"
KEY = b"k" * 32


# ── the grant and revoke cards ──


def test_a_grant_card_keeps_its_terms_and_refuses_a_bad_app_or_scope() -> None:
    p = {"app": APP, "kind": "host.attach", "scope": {"destination": "*.lab"}, "days": 7}
    clean = kinds.clean(kinds.KIND_GRANT, {**p, "uses": 2})
    assert clean == {**p, "uses": 2}
    assert "uses" not in kinds.clean(kinds.KIND_GRANT, p)
    with pytest.raises(CardCatalogError):
        kinds.clean(kinds.KIND_GRANT, {**p, "app": "Not An App!"})
    with pytest.raises(CardCatalogError):
        kinds.clean(kinds.KIND_GRANT, {**p, "days": 9999})


def test_a_revoke_card_names_a_kind_a_grant_can_cover() -> None:
    assert kinds.clean(kinds.KIND_REVOKE, {"app": APP, "kind": "host.attach"}) == {
        "app": APP,
        "kind": "host.attach",
    }
    with pytest.raises(CardCatalogError):
        kinds.clean(kinds.KIND_REVOKE, {"app": APP, "kind": "gateway.restart"})


def test_a_snapshot_reads_the_apps_label_and_its_live_grants(monkeypatch, tmp_path) -> None:
    store = grants.GrantStore(tmp_path / grants.STORE_NAME, key_source=lambda: KEY)
    store.add(APP, "host.attach", {"destination": "*.lab"}, 30, None)
    store.add("other", "host.attach", {"destination": "*.lab"}, 30, None)
    monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: tmp_path)
    monkeypatch.setattr(grants.GrantStore, "_key", lambda self: KEY, raising=False)
    monkeypatch.setattr(
        "kiro_crew.apps.manager.get_app_manifest",
        lambda name: SimpleNamespace(displayName="Fleet") if name == APP else None,
    )
    monkeypatch.setattr(
        grants,
        "GrantStore",
        lambda path, **kw: store,
    )
    snap = kinds.snapshot(kinds.KIND_REVOKE, {"app": APP, "kind": "host.attach"})
    assert snap["installed"] is True and snap["label"] == "Fleet"
    assert [g["app"] for g in snap["grants"]] == [APP]
    assert kinds.snapshot(kinds.KIND_OWNER_ACTION, {}) == {}


@pytest.mark.parametrize(
    "kind, scope, words",
    [
        (
            "host.attach",
            {"destination": "*.lab", "for_app": "other"},
            "attach machines matching *.lab for other",
        ),
        ("host.detach", {"destination": "*.lab", "clean": True}, "deleting their host-pods folder"),
        ("pod_sign_in.set_mode", {"modes": ["host", "api_key"]}, "switch pods to host or api_key"),
    ],
)
def test_a_grant_card_says_what_it_allows_and_for_how_long(kind, scope, words) -> None:
    out: dict[str, Any] = {}
    p = {"app": APP, "kind": kind, "scope": scope, "days": 3, "uses": 5}
    kinds.build_preview(kinds.KIND_GRANT, p, {"installed": True, "label": "Fleet"}, out)
    assert words in out["title"] and "for 3 days, at most 5 times" in out["title"]
    assert out["apply"][0]["body"]["uses"] == 5
    with pytest.raises(CardCatalogError):
        kinds.build_preview(kinds.KIND_GRANT, p, {"installed": False, "label": APP}, {})


def test_a_revoke_card_lists_what_stops_and_refuses_when_nothing_stands() -> None:
    out: dict[str, Any] = {}
    p = {"app": APP, "kind": "host.detach"}
    live = [{"scope": {"destination": "*.lab"}}]
    kinds.build_preview(kinds.KIND_REVOKE, p, {"label": "Fleet", "grants": live}, out)
    assert out["title"].startswith("Stop letting Fleet detach machines")
    assert out["apply"][0]["path"] == grant_card.REVOKE_ROUTE
    with pytest.raises(CardCatalogError):
        kinds.build_preview(kinds.KIND_REVOKE, p, {"label": "Fleet", "grants": []}, {})


# ── the routes ──


async def _call(
    monkeypatch, route_handler: Any, path: str, body: Any, **attrs: Any
) -> tuple[int, dict]:
    @web.middleware
    async def mark(request: web.Request, handler: Any) -> web.StreamResponse:
        for name, value in attrs.items():
            request[name] = value
        return await handler(request)

    app = web.Application(middlewares=[mark])
    app["state"] = SimpleNamespace()
    app.router.add_post(path, route_handler)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            path,
            data=body if isinstance(body, bytes) else None,
            json=None if isinstance(body, bytes) else body,
        )
        return resp.status, await resp.json()


@pytest.mark.asyncio
async def test_the_request_route_refuses_every_caller_but_core_and_a_bad_body(monkeypatch) -> None:
    from kiro_crew.owner_actions import callers

    async def chat(_request: Any) -> Any:
        return None

    monkeypatch.setattr(callers, "asking_chat", chat)
    monkeypatch.setattr(callers, "turn_sender", lambda state, chat: None)
    status, body = await _call(monkeypatch, route.api_owner_action_request, route.REQUEST_PATH, {})
    assert (status, body["code"]) == (403, "loopback_only")
    for bad in (
        b"[1]",
        {"tool": 1, "request": {}},
        {"tool": "t", "request": {"kind": "k"}, "wait_secs": True},
    ):
        status, body = await _call(
            monkeypatch, route.api_owner_action_request, route.REQUEST_PATH, bad, internal_auth=True
        )
        assert (status, body["code"]) == (400, "invalid_json")
    ok = {"tool": "t", "request": {"kind": "host.check"}, "wait_secs": 1}
    monkeypatch.setattr(route, "_tool_app", lambda name: ("", False))
    status, body = await _call(
        monkeypatch, route.api_owner_action_request, route.REQUEST_PATH, ok, internal_auth=True
    )
    assert (status, body["code"]) == (404, "unknown_tool")
    monkeypatch.setattr(route, "_tool_app", lambda name: (APP, False))
    status, body = await _call(
        monkeypatch, route.api_owner_action_request, route.REQUEST_PATH, ok, internal_auth=True
    )
    assert (status, body["code"]) == (403, "app_not_enabled")


def test_an_unread_config_waits_the_default(monkeypatch) -> None:
    def broken() -> Any:
        raise OSError("unreadable")

    monkeypatch.setattr("kiro_crew.config.loader.KiroCrewConfig.load", broken)
    assert route.approval_wait_limit() == route._DEFAULT_APPROVAL_SECS


@pytest.mark.asyncio
async def test_the_grant_and_revoke_routes_refuse_a_bad_body(monkeypatch, tmp_path) -> None:
    from kiro_crew.dashboard.handlers import change_cards as card_route

    store = grants.GrantStore(tmp_path / grants.STORE_NAME, key_source=lambda: KEY)
    monkeypatch.setattr(grants, "store_for", lambda state: store)
    monkeypatch.setattr(card_route, "is_admitted_card_step", lambda request: True)
    status, body = await _call(monkeypatch, route.api_owner_action_grant, route.GRANTS_PATH, b"[")
    assert (status, body["code"]) == (400, "invalid_json")
    bad_scope = {"app": APP, "kind": "host.attach", "scope": {}, "days": 3}
    status, body = await _call(
        monkeypatch, route.api_owner_action_grant, route.GRANTS_PATH, bad_scope
    )
    assert status == 400 and store.live() == []
    status, body = await _call(monkeypatch, route.api_owner_action_revoke, route.REVOKE_PATH, b"[")
    assert (status, body["code"]) == (400, "invalid_json")
    status, body = await _call(
        monkeypatch, route.api_owner_action_revoke, route.REVOKE_PATH, {"app": APP}
    )
    assert (status, body["code"]) == (400, "invalid_json")
