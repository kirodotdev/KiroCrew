"""``permissions.browserReadOnly``: an app's agent may open and read pages, and act on none.

Pinned here, one test per path of the K1 safety table: every op that is not class
``read`` is refused ``read_only_app`` at the op route for the app's own slot, before
any card, under an answered card and for the app's own ``ctx.browser`` caller, and
the tool gate refuses it before a grant or an operator auto-approve; the person's
takeover routes (claim, input, open-in-browser, reopen) and the media route refuse the
slot; recipes are refused at validation and never run; the flag is a restriction
(any value but ``false`` keeps it on); and an approval or an owner-added site given
while the app was read-only is stored in that mode, so an update or a live edit that
drops the flag holds every site for the owner again. The bare context (no seed, no
refresh, downloads denied, dialogs dismissed, new context each turn) is pinned in
``test_browser_session_contexts.py`` and ``test_browser_harness_credentials.py``.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew.apps import browser_recipes, browser_sites, execution, update_consent
from kiro_crew.apps.manager import (
    APP_MANIFEST_FILENAME,
    _read_installed,
    _write_installed,
    app_dir,
    enable_app,
    get_app,
    install_app,
    update_app,
)
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.browser_harness import live_hub as hub_mod
from kiro_crew.browser_harness.relay import CdpRelay
from kiro_crew.dashboard.handlers import browser_live, browser_media
from kiro_crew.dashboard.handlers import browser_ops as ops_route
from kiro_crew.hooks import TOOL_ALLOW, TOOL_DENY, HookManager, HooksConfig, ToolCall

SITES = ["https://www.example.com/product/*", "https://shop.example.org/p/*"]
APP = "shop"
SLOT = "app-shop-1"

#: Every op the K1 table names as refused, with args a real call would carry.
REFUSED_OPS: list[tuple[str, dict[str, Any]]] = [
    ("click", {"ref": "e3"}),
    ("type", {"ref": "e3", "text": "4111 1111 1111 1111"}),
    ("fill", {"ref": "e3", "value": "me@example.com"}),
    ("select_option", {"ref": "e3", "value": "US"}),
    ("press_key", {"key": "Enter"}),
    ("dispatch_key", {"key": "Enter"}),
    ("paste", {"ref": "e3", "text": "x"}),
    ("drag", {"from_ref": "e1", "to_ref": "e2"}),
    ("hover", {"ref": "e3"}),
    ("upload", {"ref": "e3", "path": "/home/u/id.png"}),
    ("dialog", {"action": "accept"}),
    ("back", {}),
    ("tabs", {"action": "switch", "target_id": "T2"}),
    ("tabs", {"action": "close", "target_id": "T2"}),
    ("js", {"expression": "document.forms[0].submit()"}),
    ("js", {"expression": "1", "target_id": "F-other"}),
    ("cdp", {"method": "Storage.getCookies"}),
    ("http_get", {"url": "https://www.example.com/product/1"}),
    ("ask", {"question": "sign in for me"}),
    ("reflex", {"steps": []}),
    ("iframe_target", {}),
]
#: The ops a read-only slot still runs.
READ_OPS: list[tuple[str, dict[str, Any]]] = [
    ("navigate", {"url": "https://www.example.com/product/1"}),
    ("snapshot", {}),
    ("read", {}),
    ("screenshot", {}),
    ("scroll", {"dy": 400}),
    ("wait_for", {"text": "In stock"}),
    ("tabs", {"action": "list"}),
    ("tabs", {"action": "new", "url": "https://shop.example.org/p/2"}),
]


@pytest.fixture(autouse=True)
def _world(_floor_monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    hub_mod.reset_live_hub()
    _floor_monkeypatch.setattr(browser_sites, "_granted", {})
    _floor_monkeypatch.setattr(ops_route, "_sel", lambda: MagicMock())
    yield
    hub_mod.reset_live_hub()


@pytest.fixture
def read_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """*APP* is read-only and holds *SITES*; every other app holds them and may act."""
    monkeypatch.setattr(
        browser_sites, "app_browser_mode", lambda app: "read_only" if app == APP else "act"
    )
    monkeypatch.setattr(browser_sites, "app_browser_sites", lambda app: tuple(SITES))
    monkeypatch.setattr(ops_route, "app_browser_sites", lambda app: tuple(SITES))


# --- the op route: every caller, after every approval ------------------------------


def _state(slot_app: str = APP) -> SimpleNamespace:
    return SimpleNamespace(_slots={SLOT: SimpleNamespace(_app=slot_app)}, get_slot=lambda _n: None)


def _op_request(body: dict[str, Any], slot_app: str = APP) -> Any:
    app = web.Application()
    app["state"] = _state(slot_app)
    key = body.get("session_key")
    headers = {"X-Session-Key": key} if key else {}
    req = make_mocked_request("POST", "/api/browser/op", app=app, headers=headers)
    req["internal_auth"] = True
    req._read_bytes = json.dumps(body).encode()
    return req


def _no_browser(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The browser never starts; a call that gets that far is recorded instead."""
    reached: list[str] = []

    async def supervisor(*_a: Any) -> Any:
        reached.append("supervisor")
        return None

    monkeypatch.setattr(ops_route, "_supervisor", supervisor)
    return reached


@pytest.mark.asyncio
@pytest.mark.usefixtures("read_only")
@pytest.mark.parametrize(("op", "args"), REFUSED_OPS)
async def test_the_route_refuses_every_op_that_is_not_a_read(
    op: str, args: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    reached = _no_browser(monkeypatch)
    resp = await ops_route.api_browser_op(
        _op_request({"op": op, "args": args, "session_key": f"dashboard:{SLOT}"})
    )
    body = json.loads(resp.body)
    assert (body["ok"], body["code"]) == (False, "read_only_app")
    assert reached == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("read_only")
@pytest.mark.parametrize("approval", ["card-123", "trust:www.example.com"])
async def test_an_answered_card_does_not_lift_it(
    approval: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    reached = _no_browser(monkeypatch)
    body = {
        "op": "click",
        "args": {"ref": "e3"},
        "session_key": f"dashboard:{SLOT}",
        "approval": approval,
    }
    resp = await ops_route.api_browser_op(_op_request(body))
    assert json.loads(resp.body)["code"] == "read_only_app" and reached == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("read_only")
async def test_the_apps_own_ctx_browser_caller_is_refused_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``ctx.browser``'s ``act`` verb goes through the same door (``PagePort``)."""
    reached = _no_browser(monkeypatch)
    caller = ops_route.GatewayCaller(f"app:{APP}")
    for op, args in (("click", {"ref": "e3"}), ("type", {"ref": "e3", "text": "x"})):
        answer, status = await ops_route.run_browser_op(
            f"dashboard:{SLOT}", op, args, state=_state(), caller=caller
        )
        assert (status, answer["code"]) == (200, "read_only_app")
    # Its read ops pass the check (and then meet the browser, absent here).
    for op, args in (("pick", {"x": 1, "y": 2}), ("locate", {"texts": ["Buy"]})):
        answer, _status = await ops_route.run_browser_op(
            f"dashboard:{SLOT}", op, args, state=_state(), caller=caller
        )
        assert answer["code"] == "not_installed"
    assert reached == ["supervisor", "supervisor"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("read_only")
@pytest.mark.parametrize(("slot_app", "marked"), [(APP, True), ("other-app", False)])
async def test_the_live_card_is_told_the_chat_is_read_only(
    slot_app: str, marked: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The card hides every control that hands the tab over, from the first event."""
    _no_browser(monkeypatch)
    await ops_route.api_browser_op(
        _op_request({"op": "snapshot", "args": {}, "session_key": f"dashboard:{SLOT}"}, slot_app)
    )
    sess = hub_mod.get_live_hub().get(SLOT)
    assert sess is not None and sess.read_only is marked
    assert hub_mod.live_event(sess).get("read_only", False) is marked


@pytest.mark.asyncio
@pytest.mark.usefixtures("read_only")
@pytest.mark.parametrize(("op", "args"), READ_OPS)
async def test_read_ops_pass_the_check(
    op: str, args: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    reached = _no_browser(monkeypatch)
    resp = await ops_route.api_browser_op(
        _op_request({"op": op, "args": args, "session_key": f"dashboard:{SLOT}"})
    )
    assert json.loads(resp.body)["code"] == "not_installed"
    assert reached == ["supervisor"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("read_only")
@pytest.mark.parametrize("slot_app", ["other-app", ""])
async def test_another_apps_slot_and_a_persons_chat_are_not_read_only(
    slot_app: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The check is keyed on the slot's own app, never on any other app's flag."""
    reached = _no_browser(monkeypatch)
    resp = await ops_route.api_browser_op(
        _op_request(
            {"op": "click", "args": {"ref": "e3"}, "session_key": f"dashboard:{SLOT}"},
            slot_app,
        )
    )
    assert json.loads(resp.body)["code"] != "read_only_app" and reached == ["supervisor"]


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", [True, False])
async def test_unknown_mode_refuses_snapshot_before_browser_start(
    monkeypatch: pytest.MonkeyPatch, missing: bool
) -> None:
    from kiro_crew.apps import manager

    reader = MagicMock(return_value=None) if missing else MagicMock(side_effect=OSError)
    monkeypatch.setattr(manager, "get_app_manifest", reader)
    reached = _no_browser(monkeypatch)
    resp = await ops_route.api_browser_op(
        _op_request({"op": "snapshot", "args": {}, "session_key": f"dashboard:{SLOT}"})
    )
    body = json.loads(resp.body)
    assert body["code"] == "read_only_app" and "could not be read; try again" in body["error"]
    assert not reached


def test_a_manifest_that_cannot_be_read_is_read_only_even_on_first_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.apps import manager

    manifest = AppManifest.from_dict(
        {"name": APP, "version": "1.0.0", "permissions": {"browserReadOnly": True}}
    )
    monkeypatch.setattr(manager, "get_app_manifest", lambda app: manifest)
    assert browser_sites.app_browser_read_only(APP) is True
    monkeypatch.setattr(manager, "get_app_manifest", lambda app: None)
    assert browser_sites.app_browser_read_only(APP) is True
    assert browser_sites.app_browser_read_only("never-seen") is True
    monkeypatch.setattr(manager, "get_app_manifest", MagicMock(side_effect=OSError))
    assert browser_sites.app_browser_read_only("another-app") is True
    assert browser_sites.app_browser_read_only("") is False


# --- the tool gate ------------------------------------------------------------------


def _browser_call(op: str, **args: Any) -> ToolCall:
    return ToolCall(
        title="Running: @kirocrew-core/browser",
        mcp_server="kirocrew-core",
        mcp_tool="browser",
        identity_trusted=True,
        raw_params={"op": op, "args": args},
    )


def _judge(call: ToolCall, app: str = APP, session_key: str = f"dashboard:{SLOT}", **cfg: Any):
    return HookManager(HooksConfig(**cfg)).judge(call, app=app, session_key=session_key)


@pytest.mark.usefixtures("read_only")
@pytest.mark.parametrize(("op", "args"), REFUSED_OPS)
def test_the_gate_refuses_before_any_card(op: str, args: dict[str, Any]) -> None:
    verdict = _judge(_browser_call(op, **args))
    assert (verdict.action, verdict.tier) == (TOOL_DENY, "app-browser-read-only")
    assert "read_only_app" in verdict.reason


@pytest.mark.usefixtures("read_only")
def test_the_gate_refusal_wins_over_an_operator_auto_approve_and_reaches_subagents() -> None:
    call = _browser_call("click", ref="e3")
    verdict = _judge(call, auto_approve_tools=["@kirocrew-core/browser", "Running: *"])
    assert (verdict.action, verdict.tier) == (TOOL_DENY, "app-browser-read-only")
    # A session the app spawned carries the app but no slot: refused too.
    assert _judge(call, session_key="subagent:abc").tier == "app-browser-read-only"
    unreadable = ToolCall(
        title="Running: @kirocrew-core/browser",
        mcp_server="kirocrew-core",
        mcp_tool="browser",
        identity_trusted=True,
        raw_params=None,
    )
    assert _judge(unreadable).tier == "app-browser-read-only"


@pytest.mark.usefixtures("read_only")
def test_the_gate_lets_a_read_through_to_the_site_grant() -> None:
    verdict = _judge(_browser_call("navigate", url="https://www.example.com/product/1"))
    assert verdict.tier == "app-browser-sites"
    assert _judge(_browser_call("click", ref="e3"), app="other-app").tier == "app-browser-sites"
    assert _judge(_browser_call("click", ref="e3"), app="").action == TOOL_ALLOW


# --- takeover and the media route -----------------------------------------------------


def _live_request(path: str, body: dict[str, Any], slot_app: str = APP) -> Any:
    app = web.Application()
    app["state"] = _state(slot_app)
    req = make_mocked_request("POST", path, app=app)
    req["user"], req["app"] = "local-app", ""
    req["_test_body"] = body
    return req


@pytest.fixture
def live_routes(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The owner and policy gates pass; the hub records what reached it."""
    reached: list[str] = []

    async def passes(*_a: Any, **_k: Any) -> None:
        return None

    async def body_of(request: Any, **_k: Any) -> tuple[dict[str, Any], None]:
        return request["_test_body"], None

    monkeypatch.setattr(browser_live, "_owner_gate", passes)
    monkeypatch.setattr(browser_live, "browse_refusal", passes)
    monkeypatch.setattr(browser_live, "read_bounded_json", body_of)
    monkeypatch.setattr(browser_live, "_turned_off_app", lambda app: "")
    monkeypatch.setattr(browser_live, "_sel", lambda: MagicMock())
    hub = hub_mod.get_live_hub()

    async def claim(key: str) -> bool:
        reached.append(f"claim:{key}")
        return True

    async def selected_text(key: str, *, cutting: bool) -> tuple[str, str]:
        reached.append(f"selection:{key}")
        return "", ""

    async def open_in_browser(key: str) -> bool:
        reached.append(f"open:{key}")
        return True

    async def input_event(key: str, event: Any) -> bool:
        reached.append(f"input:{key}")
        return True

    async def reopen(key: str, relay: Any) -> str:
        reached.append(f"reopen:{key}")
        return "live"

    monkeypatch.setattr(hub, "claim", claim)
    monkeypatch.setattr(hub, "open_in_browser", open_in_browser)
    monkeypatch.setattr(hub, "selected_text", selected_text)
    monkeypatch.setattr(hub, "input_event", input_event)
    monkeypatch.setattr(hub, "reopen", reopen)
    monkeypatch.setattr(browser_live, "_current_relay", lambda: None)
    return reached


_TAKEOVER = [
    (browser_live.api_browser_input_claim, "/api/browser/input/claim", {}),
    (
        browser_live.api_browser_input_event,
        "/api/browser/input/event",
        {"event": {"type": "key", "action": "down", "key": "Enter"}},
    ),
    (browser_live.api_browser_input_selection, "/api/browser/input/selection", {}),
    (browser_live.api_browser_live_open_in_browser, "/api/browser/live/open-in-browser", {}),
]


@pytest.mark.asyncio
@pytest.mark.usefixtures("read_only")
@pytest.mark.parametrize(("handler", "path", "extra"), _TAKEOVER)
async def test_no_takeover_path_reaches_a_read_only_chat(
    handler: Any, path: str, extra: dict[str, Any], live_routes: list[str]
) -> None:
    resp = await handler(_live_request(path, {"session_key": SLOT, **extra}))
    assert resp.status == 403 and json.loads(resp.body)["code"] == "read_only_app"
    assert live_routes == []
    # The same route still serves a chat whose app may act.
    resp = await handler(_live_request(path, {"session_key": SLOT, **extra}, "other-app"))
    assert resp.status != 403 and len(live_routes) == 1


@pytest.mark.asyncio
@pytest.mark.usefixtures("read_only")
async def test_reopen_is_refused_for_a_read_only_chat(live_routes: list[str]) -> None:
    hub = hub_mod.get_live_hub()
    hub.turn_started(SLOT, "turn-1")
    resp = await browser_live.api_browser_live_reopen(
        _live_request("/api/browser/live/reopen", {"session_key": SLOT, "turn_id": "turn-1"})
    )
    assert resp.status == 403 and json.loads(resp.body)["code"] == "read_only_app"
    assert live_routes == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("read_only")
async def test_the_media_route_acts_on_no_read_only_tab(monkeypatch: pytest.MonkeyPatch) -> None:
    async def passes(*_a: Any, **_k: Any) -> None:
        return None

    async def body_of(request: Any, **_k: Any) -> tuple[dict[str, Any], None]:
        return request["_test_body"], None

    monkeypatch.setattr(browser_media.browser_live, "_owner_gate", passes)
    monkeypatch.setattr(browser_media, "browse_refusal", passes)
    monkeypatch.setattr(browser_media, "read_bounded_json", body_of)

    def must_not(*_a: Any) -> Any:
        raise AssertionError("a read-only tab is never driven")

    monkeypatch.setattr(browser_media, "_running_supervisor", must_not)
    for action in ("play", "pause"):
        resp = await browser_media.api_browser_media(
            _live_request("/api/browser/media", {"session_key": SLOT, "action": action})
        )
        assert resp.status == 403 and json.loads(resp.body)["code"] == "read_only_app"


# --- the manifest -------------------------------------------------------------------


def _manifest(**permissions: Any) -> AppManifest:
    return AppManifest.from_dict(
        {
            "name": APP,
            "version": "1.0.0",
            "displayName": "Shop",
            "description": "d",
            "permissions": permissions,
        }
    )


def test_the_flag_validates_round_trips_and_is_refused_with_recipes() -> None:
    manifest = _manifest(browserSites=SITES, browserReadOnly=True)
    assert manifest.validate() == []
    assert manifest.to_dict()["permissions"]["browserReadOnly"] is True
    recipe = {
        "name": "buy",
        "site": SITES[0],
        "steps": [{"click": "button.buy-now"}],
    }
    with_recipe = _manifest(browserSites=SITES, browserReadOnly=True, browserRecipes=[recipe])
    assert any(
        "cannot be declared with permissions.browserReadOnly" in e for e in with_recipe.validate()
    )
    assert not any(
        "browserReadOnly" in e
        for e in _manifest(browserSites=SITES, browserRecipes=[recipe]).validate()
    )


@pytest.mark.parametrize("value", ["false", 0, 1, None, "yes", [], {}])
def test_a_flag_that_is_not_a_boolean_is_refused_and_still_on(value: Any) -> None:
    manifest = _manifest(browserSites=SITES, browserReadOnly=value)
    assert "permissions.browserReadOnly must be a boolean" in manifest.validate()
    assert browser_sites.read_only_declared(manifest.permissions) is True
    assert browser_sites.read_only_declared({"browserReadOnly": value}) is True
    assert browser_sites.read_only_declared({"browserReadOnly": False}) is False
    assert browser_sites.read_only_declared({}) is False


def test_a_read_only_app_runs_no_recipe_even_one_approved_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.apps import manager

    raw = {"name": "play", "site": SITES[0], "steps": [{"click": "button.play"}]}
    manifest = AppManifest.from_dict(
        {
            "name": APP,
            "version": "1.0.0",
            "permissions": {
                "browserSites": SITES,
                "browserReadOnly": True,
                "browserRecipes": [raw],
            },
        }
    )
    monkeypatch.setattr(browser_recipes, "preview_on", lambda: True)
    monkeypatch.setattr(manager, "is_app_enabled", lambda app: True)
    monkeypatch.setattr(manager, "get_app_manifest", lambda app: manifest)
    monkeypatch.setattr(browser_recipes, "_approved", lambda app, declared, *_a: declared)
    assert browser_recipes.app_browser_recipes(APP) == ()
    assert browser_recipes.app_watch_recipes(APP) == ()


def test_dropping_the_flag_is_a_widening_an_automatic_update_waits_on() -> None:
    old = _manifest(browserSites=SITES, browserReadOnly=True).permissions
    new = _manifest(browserSites=SITES).permissions
    assert "browserReadOnly" in update_consent.widened_permissions(old, new)
    assert "browserReadOnly" not in update_consent.widened_permissions(new, old)
    assert "browserReadOnly" not in update_consent.widened_permissions(old, old)


# --- M2: an approval is stored with its mode ------------------------------------------


@pytest.fixture
def trusted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    home = tmp_path / "kirocrew-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    (home / "config.json").write_text(
        json.dumps({"agent": {"apps_allow_third_party": True}}), encoding="utf-8"
    )
    monkeypatch.setattr(execution, "third_party_ceiling_closed", lambda name: None)
    yield


def _source(tmp_path: Path, version: str, **permissions: Any) -> Path:
    source = tmp_path / f"source-{version}" / APP
    source.mkdir(parents=True)
    manifest = {
        "name": APP,
        "version": version,
        "displayName": APP,
        "description": "reads store pages",
        "permissions": permissions,
    }
    (source / APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    return source


def _install_read_only(tmp_path: Path) -> None:
    assert install_app(_source(tmp_path, "1.0.0", browserSites=SITES, browserReadOnly=True)).ok
    meta = _read_installed(APP)
    assert meta is not None
    meta.enabled = True
    _write_installed(APP, meta)
    shown = get_app(APP)["browserSitesGrant"]["staged"]
    assert shown == [f"read-only:{site}" for site in SITES]
    assert enable_app(APP, grants_consent={"browserSites": shown}).ok
    assert browser_sites.app_browser_sites(APP) == tuple(SITES)
    assert get_app(APP)["browserSitesGrant"] == {
        "approved": shown,
        "staged": [],
        "readOnly": True,
    }


@pytest.mark.usefixtures("trusted")
def test_an_update_that_drops_the_flag_holds_every_site_for_the_owner(tmp_path: Path) -> None:
    _install_read_only(tmp_path)
    assert browser_sites.app_browser_read_only(APP) is True
    assert update_app(_source(tmp_path, "1.1.0", browserSites=SITES)).ok
    assert browser_sites.app_browser_read_only(APP) is False
    assert browser_sites.app_browser_sites(APP) == ()
    assert get_app(APP)["browserSitesGrant"] == {"approved": [], "staged": SITES}
    # The owner's new approval is a plain one, for an app that may act.
    assert enable_app(APP, grants_consent={"browserSites": SITES}).ok
    assert browser_sites.app_browser_sites(APP) == tuple(SITES)


@pytest.mark.usefixtures("trusted")
def test_declared_approval_is_independent_of_other_mode_owner_entry(tmp_path: Path) -> None:
    _install_read_only(tmp_path)
    site = "https://added.example.net/*"
    browser_sites.site_change(APP, "add", site)
    assert update_app(_source(tmp_path, "1.1.0", browserSites=[site])).ok
    assert get_app(APP)["browserSitesGrant"]["staged"] == [site]
    assert browser_sites.app_browser_sites(APP) == ()
    assert enable_app(APP, grants_consent={"browserSites": [site]}).ok
    assert browser_sites.app_browser_sites(APP) == (site,)
    assert browser_sites.app_site_rows(APP) == [
        {"site": site, "source": "app", "status": "approved"}
    ]


@pytest.mark.usefixtures("trusted")
def test_a_live_edit_that_drops_the_flag_holds_the_sites_and_the_owners_own(
    tmp_path: Path,
) -> None:
    _install_read_only(tmp_path)
    added = "https://deals.example.net/item/*"
    browser_sites.site_change(APP, "add", added)
    assert added in browser_sites.app_browser_sites(APP)
    path = app_dir(APP) / APP_MANIFEST_FILENAME
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["permissions"]["browserReadOnly"]
    path.write_text(json.dumps(data), encoding="utf-8")
    assert browser_sites.app_browser_sites(APP) == ()
    assert get_app(APP)["browserSitesGrant"]["staged"] == SITES
    rows = {r["site"]: r["status"] for r in browser_sites.app_site_rows(APP) or []}
    assert rows.pop(added) == "disabled" and set(rows.values()) == {"pending"}
    # Put back, the read-only approvals and the owner's site hold again.
    data["permissions"]["browserReadOnly"] = True
    path.write_text(json.dumps(data), encoding="utf-8")
    assert browser_sites.app_browser_sites(APP) == (*SITES, added)
    # Removing the owner's site takes away the read-only form it was stored in.
    browser_sites.site_change(APP, "remove", added)
    assert browser_sites.app_browser_sites(APP) == tuple(SITES)


@pytest.mark.usefixtures("trusted")
def test_owner_can_remove_inactive_site_without_turning_it_on(tmp_path: Path) -> None:
    _install_read_only(tmp_path)
    site = "https://added.example.net/*"
    browser_sites.site_change(APP, "add", site)
    path = app_dir(APP) / APP_MANIFEST_FILENAME
    original = path.read_text(encoding="utf-8")
    data = json.loads(original)
    data["permissions"]["browserReadOnly"] = False
    path.write_text(json.dumps(data), encoding="utf-8")
    row = {"site": site, "source": "owner", "status": "disabled"}
    assert row in (browser_sites.app_site_rows(APP) or [])
    before = browser_sites._owner_record(APP)
    assert row in browser_sites.site_change(APP, "disable", site)
    assert browser_sites._owner_record(APP) == before
    assert site not in browser_sites.app_browser_sites(APP)
    assert all(r["site"] != site for r in browser_sites.site_change(APP, "remove", site))
    assert browser_sites._owner_record(APP)["added"] == []
    path.write_text(original, encoding="utf-8")
    assert browser_sites.app_browser_sites(APP) == tuple(SITES)


# --- L6: dialogs in a bare context ------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "accept"),
    [("confirm", False), ("alert", False), ("prompt", False), ("beforeunload", True)],
)
async def test_the_relay_dismisses_a_dialog_in_a_bare_context_only(
    kind: str, accept: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    relay = CdpRelay()
    sent: list[tuple[str, Any, Any]] = []

    async def send(method: str, params: Any = None, session_id: Any = None, **_k: Any) -> Any:
        sent.append((method, params, session_id))
        return {}

    monkeypatch.setattr(relay, "send", send)
    relay._target_contexts.update({"T1": "CTX-ro", "T2": "CTX-other"})
    relay._adopted.update({"T1": "S1", "T2": "S2"})
    relay.bare_contexts["CTX-ro"] = ""
    event = {"method": "Page.javascriptDialogOpening", "params": {"type": kind}}
    await relay._tab_events("T1")(event)
    await relay._tab_events("T2")(event)
    await asyncio.gather(*list(relay._callbacks))
    assert sent == [("Page.handleJavaScriptDialog", {"accept": accept}, "S1")]


@pytest.mark.asyncio
@pytest.mark.usefixtures("read_only")
@pytest.mark.parametrize("continued", [False, True])
async def test_child_read_denied_by_spawning_app(
    monkeypatch: pytest.MonkeyPatch, continued: bool
) -> None:
    reached = _no_browser(monkeypatch)
    req = _op_request({"op": "snapshot", "args": {}, "session_key": "subagent:first"})
    run = SimpleNamespace(
        id="next" if continued else "first",
        agent="worker",
        app=APP,
        done=False,
        conversation_key="subagent:first",
    )
    req.app["state"].subagents = SimpleNamespace(_agents={run.id: run})
    resp = await ops_route.api_browser_op(req)
    assert json.loads(resp.body)["code"] == "read_only_app" and not reached


@pytest.mark.asyncio
@pytest.mark.usefixtures("read_only")
async def test_no_approved_sites_admit_no_navigation(monkeypatch: pytest.MonkeyPatch) -> None:
    reached = _no_browser(monkeypatch)
    monkeypatch.setattr(ops_route, "app_browser_sites", lambda app: ())
    resp = await ops_route.api_browser_op(
        _op_request(
            {
                "op": "navigate",
                "args": {"url": "https://www.example.com/product/a"},
                "session_key": f"dashboard:{SLOT}",
            }
        )
    )
    assert json.loads(resp.body)["code"] == "site_not_allowed" and not reached


@pytest.mark.usefixtures("trusted")
def test_stale_read_only_consent_cannot_approve_acting_sites(tmp_path: Path) -> None:
    assert install_app(_source(tmp_path, "1.0.0", browserSites=SITES, browserReadOnly=True)).ok
    shown = get_app(APP)["browserSitesGrant"]["staged"]
    assert shown == [f"read-only:{site}" for site in SITES]
    assert update_app(_source(tmp_path, "1.1.0", browserSites=SITES)).ok
    assert enable_app(APP, grants_consent={"browserSites": shown}).ok
    assert get_app(APP)["browserSitesGrant"] == {"approved": [], "staged": SITES}


@pytest.mark.usefixtures("trusted")
def test_update_to_read_only_preserves_approved_sites_only(tmp_path: Path) -> None:
    assert install_app(_source(tmp_path, "1.0.0", browserSites=SITES)).ok
    assert enable_app(APP, grants_consent={"browserSites": SITES[:1]}).ok
    assert update_app(_source(tmp_path, "1.1.0", browserSites=SITES, browserReadOnly=True)).ok
    assert get_app(APP)["browserSitesGrant"] == {
        "approved": [f"read-only:{SITES[0]}"],
        "staged": [f"read-only:{SITES[1]}"],
        "readOnly": True,
    }


@pytest.mark.usefixtures("trusted")
def test_reenabling_site_replaces_old_mode_even_at_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_read_only(tmp_path)
    path = app_dir(APP) / APP_MANIFEST_FILENAME
    data = json.loads(path.read_text())

    def mode(on: bool) -> None:
        data["permissions"]["browserReadOnly"] = on
        path.write_text(json.dumps(data))

    monkeypatch.setattr(browser_sites, "MAX_OWNER_SITES", 1)
    site = "https://added.example.net/*"
    mode(False)
    browser_sites.site_change(APP, "add", site)
    browser_sites.site_change(APP, "disable", site)
    mode(True)
    browser_sites.site_change(APP, "add", site)
    assert browser_sites._owner_record(APP)["added"] == [f"read-only:{site}"]
    mode(False)
    assert site not in browser_sites.app_browser_sites(APP)
    assert {"site": site, "source": "owner", "status": "disabled"} in (
        browser_sites.app_site_rows(APP) or []
    )
    other = "https://other.example.net/*"
    browser_sites.site_change(APP, "add", other)
    with pytest.raises(browser_sites.SiteChangeError, match="at most"):
        browser_sites.site_change(APP, "add", site)
    browser_sites.site_change(APP, "remove", other)
    browser_sites.site_change(APP, "add", site)
    assert browser_sites._owner_record(APP)["added"] == [site]
    assert site in browser_sites.app_browser_sites(APP)


# --- every session of the app, not only its slots (live check LOW-2) -------------------


@pytest.fixture
def installed_names(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.apps import manager

    monkeypatch.setattr(
        manager, "installed_app_names", lambda: [APP, "shop-reports", "sh", "other-app"]
    )


@pytest.mark.asyncio
@pytest.mark.usefixtures("read_only", "installed_names")
async def test_a_session_under_the_apps_prefix_that_is_no_slot_gets_the_same_rules(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``ctx.turns`` or cron session (``shop-sched``) is the app's, not a person's."""
    reached = _no_browser(monkeypatch)
    click = await ops_route.api_browser_op(
        _op_request({"op": "click", "args": {"ref": "e1"}, "session_key": "shop-sched"})
    )
    assert json.loads(click.body)["code"] == "read_only_app"
    off_list = await ops_route.api_browser_op(
        _op_request(
            {"op": "navigate", "args": {"url": "https://example.net/"}, "session_key": "shop-sched"}
        )
    )
    assert json.loads(off_list.body)["code"] == "site_not_allowed"
    assert reached == []
    read = await ops_route.api_browser_op(
        _op_request({"op": "snapshot", "args": {}, "session_key": "shop-sched"})
    )
    assert json.loads(read.body)["code"] == "not_installed" and reached == ["supervisor"]
    sess = hub_mod.get_live_hub().get("shop-sched")
    assert sess is not None and sess.read_only is True


@pytest.mark.asyncio
@pytest.mark.usefixtures("read_only", "installed_names")
@pytest.mark.parametrize("transport", ["", "dashboard:"], ids=["bare", "dashboard"])
async def test_long_session_uses_its_recorded_app_at_the_route(
    transport: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    full_key = "shop-reports-" + "x" * 300
    session_key = transport + full_key
    assert len(ops_route.live_session_key(session_key)) < len(full_key)
    req = _op_request({"op": "click", "args": {"ref": "e1"}, "session_key": session_key})
    owners = {full_key: APP}
    req.app["state"].sessions = SimpleNamespace(_session_map=SimpleNamespace(app_owner=owners.get))
    reached = _no_browser(monkeypatch)
    resp = await ops_route.api_browser_op(req)
    assert json.loads(resp.body)["code"] == "read_only_app"
    assert reached == []


@pytest.mark.usefixtures("read_only", "installed_names")
def test_the_prefix_owner_is_the_longest_name_and_a_slot_is_never_read_by_prefix() -> None:
    from kiro_crew.dashboard.handlers.browser_session_app import prefix_app

    state = _state()
    owners = {
        "shop-reports-daily": APP,
        "shop-reports-legacy": "",
        "shop-old": "removed",
        SLOT: APP,
    }
    state.sessions = SimpleNamespace(_session_map=SimpleNamespace(app_owner=owners.get))
    for session_key, expected in (
        ("shop-reports-daily", APP),
        ("shop-reports-new", "shop-reports"),
        ("shop-reports-legacy", "shop-reports"),
        ("shop-old", "removed"),
        ("shop-sched", APP),
        ("sh-x", "sh"),
        (f"dashboard:{SLOT}", ""),  # a slot: its stamp decides
        ("dashboard_shop-reports-new", ""),  # not a runtime transport prefix
        ("cron:job-1", ""),
        ("shopper-1", ""),
    ):
        assert prefix_app(state, ops_route.live_session_key(session_key), session_key) == expected


@pytest.mark.usefixtures("read_only", "installed_names")
@pytest.mark.parametrize("pending", [False, True], ids=["unreadable", "pending"])
def test_uncertain_owner_keeps_the_read_only_prefix(pending: bool) -> None:
    from kiro_crew.dashboard.handlers.browser_session_app import prefix_app
    from kiro_crew.session_map_selection import PENDING_OWNER

    def app_owner(key: str) -> str:
        if pending:
            return PENDING_OWNER
        raise OSError("session map unavailable")

    state = SimpleNamespace(
        sessions=SimpleNamespace(_session_map=SimpleNamespace(app_owner=app_owner))
    )
    assert prefix_app(state, "shop-reports-daily", "shop-reports-daily") == APP
    assert prefix_app(state, "other-app-daily", "other-app-daily") == "other-app"


# --- the app's own ctx.browser after a live edit drops the flag (live check LOW-3) ------


@pytest.mark.usefixtures("trusted")
def test_ctx_browser_act_is_never_approved_while_read_only_and_waits_after_the_drop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.apps import browser_sdk

    monkeypatch.setattr(browser_sdk, "preview_on", lambda cfg=None: True)
    source = _source(
        tmp_path, "1.0.0", browserSites=SITES, browserReadOnly=True, browser=["view", "read", "act"]
    )
    assert install_app(source).ok
    meta = _read_installed(APP)
    assert meta is not None
    meta.enabled = True
    _write_installed(APP, meta)
    row = get_app(APP)["browserGrant"]
    assert row["staged"] == ["view", "read"]
    # Even a consent that names act approves only what read-only mode declares.
    assert enable_app(APP, grants_consent={"browser": ["view", "read", "act"]}).ok
    assert browser_sdk.app_browser_verbs(APP) == ("view", "read")
    path = app_dir(APP) / APP_MANIFEST_FILENAME
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["permissions"]["browserReadOnly"]
    path.write_text(json.dumps(data), encoding="utf-8")
    assert browser_sdk.app_browser_verbs(APP) == ("view", "read")
    assert get_app(APP)["browserGrant"]["staged"] == ["act"]
