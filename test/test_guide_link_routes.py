"""Guide links: ``POST /api/guide/open`` and ``GET /go/{kind}/{target}``.

Rules B1-B7 of ``docs/request-for-change/rfc-guide-links.md``, the gateway's
half. In-process aiohttp app over a temp home; the auth layer is replaced by
the guide tests' tiny middleware (``guide_route_helpers``), plus the actor the
real middleware publishes, so every refusal here is the route's own check.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from guide_route_helpers import FakeState, _fake_auth

from kiro_crew import guide_catalog
from kiro_crew import guide_link_policy as policy
from kiro_crew.dashboard import guide_runs
from kiro_crew.dashboard.guide_runs import guide_store_for
from kiro_crew.dashboard.guide_tab import WS_GUIDE_TAB_KEY, clean_socket_tab
from kiro_crew.dashboard.handlers import guide as guide_routes
from kiro_crew.dashboard.handlers import guide_link
from kiro_crew.shared_crew.contracts import ACTOR_REQUEST_KEY, ActorContext, Transport
from kiro_crew.shared_crew.identity import local_operator_principal

REPO = Path(__file__).resolve().parents[1]
REGISTRY = REPO / "src/kiro_crew/docs/settings-registry.generated.json"

OWNER = {"X-Test-Auth": "owner", "X-Test-Person": "local-app"}


@pytest.fixture(autouse=True)
def _quiet_sel(_floor_monkeypatch):
    class _Null:
        def log_api_access(self, **_kw):
            return None

    _floor_monkeypatch.setattr(guide_routes, "sel", lambda: _Null())


def _actor(person: str) -> ActorContext:
    return ActorContext(
        principal=local_operator_principal(person), request_id="r", transport=Transport.HTTP
    )


@web.middleware
async def _publish_actor(request: web.Request, handler):
    person = request.headers.get("X-Test-Person", "")
    if person:
        request[ACTOR_REQUEST_KEY] = _actor(person)
    return await handler(request)


class FakeSocket:
    """An owner socket as ``ws.py`` labels it: its tab and its actor."""

    def __init__(self, tab: str, person: str = "local-app") -> None:
        self.closed = False
        self._d = {WS_GUIDE_TAB_KEY: tab, "_shared_crew_actor": _actor(person)}

    def get(self, key: str, default: Any = None) -> Any:
        return self._d.get(key, default)


class LinkState(FakeState):
    def __init__(self) -> None:
        super().__init__()
        self._owner_ws_clients: set[FakeSocket] = set()

    def open_tab(self, tab: str, person: str = "local-app") -> None:
        self._owner_ws_clients.add(FakeSocket(tab, person))


def _run(coro_fn, state: LinkState):
    async def _main():
        app = web.Application(middlewares=[_fake_auth, _publish_actor])
        app["state"] = state
        guide_routes.register_guide_routes(app)
        app.router.add_get("/go/{kind}/{target}", guide_link.go_page)
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            return await coro_fn(client)
        finally:
            await client.close()

    return asyncio.run(_main())


def _registry() -> list[dict[str, Any]]:
    return json.loads(REGISTRY.read_text(encoding="utf-8"))["settings"]


def _a_guidable_setting() -> str:
    return next(e["id"] for e in _registry() if e["guidable"] and e["tab"] == "browser")


def _setting(sid: str) -> list[dict[str, Any]]:
    return [{"id": "settings.show", "params": {"setting_id": sid}}]


def _open(c, actions, tab="t1", headers=OWNER, placements=None):
    body = {"tab_id": tab, "actions": actions}
    if placements is not None:
        body["placements"] = placements
    return c.post("/api/guide/open", json=body, headers=headers)


async def _answer(resp) -> tuple[int, dict[str, Any]]:
    return resp.status, await resp.json()


# ── the press: one step, the presser's own tab ──


def test_a_press_opens_the_guide_already_claimed_by_that_tab():
    state = LinkState()
    state.open_tab("t1")
    sid = _a_guidable_setting()

    async def go(c):
        return await _answer(await _open(c, _setting(sid), placements=[None]))

    status, guide = _run(go, state)
    assert status == 200, guide
    assert guide["owner_tab"] == "t1"
    assert guide["status"] == "active"
    assert guide["slot_key"] == guide_runs.LINK_SLOT_PREFIX + "t1"
    assert guide["actions"][0]["params"] == {"setting_id": sid}


def test_a_press_replaces_the_guide_that_tab_was_walking():
    state = LinkState()
    state.open_tab("t1")
    sid = _a_guidable_setting()
    store = guide_store_for(state)
    state.open_slot("chat-1")
    earlier = store.start(slot_key="chat-1", session_key="sk", actions=_setting(sid))
    store.claim(guide_id=earlier["guide_id"], tab_id="t1", revision=earlier["revision"])

    async def go(c):
        return await _answer(await _open(c, _setting(sid), placements=[None]))

    status, _guide = _run(go, state)
    assert status == 200
    old = store._guides[earlier["guide_id"]]
    assert (old.status, old.reason) == ("cancelled", guide_runs.REASON_SUPERSEDED)


# ── B1, B2: only a show, and only of a curated place ──


@pytest.mark.parametrize(
    "actions",
    [
        [{"id": "crewmate.create", "params": {"name": "Scout"}}],
        [{"id": "mcp.open_add", "params": {}}],
        [{"id": "ui.find", "params": {"label": "Delete", "route": "/settings"}}],
        [{"id": "ui.show", "params": {"location_id": "agents.add", "pick": "Helper"}}],
        [{"id": "ui.show", "params": {"location_id": "auto:anything"}}],
        [{"id": "settings.show", "params": {"setting_id": "x", "extra": 1}}],
        "not a list",
    ],
)
def test_a_link_only_shows_a_setting_or_a_curated_place(actions):
    state = LinkState()
    state.open_tab("t1")

    async def go(c):
        return await _answer(await _open(c, actions))

    status, body = _run(go, state)
    assert (status, body["code"]) == (403, policy.LINK_REFUSED)
    assert not guide_store_for(state)._guides


def test_two_actions_are_refused_even_when_each_is_a_show():
    sid = _a_guidable_setting()
    with pytest.raises(policy.GuideLinkError) as exc:
        policy.check_link_actions(_setting(sid) * 2)
    assert exc.value.code == policy.LINK_REFUSED


# ── B3: never the agent's own ceiling ──


def test_the_registry_flag_is_the_gateways_own_rule_for_every_setting():
    """The tab reads ``guidable``; the gateway decides by ``guidable_settings()``.
    Equal for every entry, so a tab whose gateway is older still cannot open a
    setting the gateway's rule leaves out."""
    allowed = set(guide_catalog.guidable_settings())
    entries = _registry()
    assert entries
    assert all(isinstance(e.get("guidable"), bool) for e in entries)
    assert [e["id"] for e in entries if e["guidable"] != (e["id"] in allowed)] == []


def test_every_setting_the_gateway_leaves_out_is_refused_and_has_no_fallback():
    left_out = [e for e in _registry() if not e["guidable"]]
    assert {e["tab"] for e in left_out} >= {"security", "secrets", "computer-use"}
    assert any("who" in e["id"] or "allowed" in e["id"] for e in left_out)
    for entry in left_out:
        with pytest.raises(policy.GuideLinkError) as exc:
            policy.link_action("setting", entry["id"])
        assert exc.value.code == policy.LINK_REFUSED, entry["id"]
        assert policy.fallback_route("setting", entry["id"]) is None


def test_a_link_with_a_former_setting_id_opens_the_row_it_became():
    """The rules judge the id the row has now: a former id of a control a link may not
    open has no fallback either."""
    now = policy.fallback_route("setting", "voice.show-words-while-i-speak")
    assert now and now.startswith("/settings/voice")
    assert policy.fallback_route("setting", "voice.streaming") == now
    shown = [{"id": "settings.show", "params": {"setting_id": "voice.streaming"}}]
    assert policy.check_link_actions(shown) == ("setting", "voice.show-words-while-i-speak")
    assert guide_catalog.validate_actions(shown) == guide_catalog.validate_actions(
        [{"id": "settings.show", "params": {"setting_id": "voice.show-words-while-i-speak"}}]
    )
    slash = policy.fallback_route("setting", "channels.slash-command-slack")
    assert slash and policy.fallback_route("setting", "slack.slash-command") == slash
    assert "computer-use.attach-screenshots" in guide_catalog._former_setting_ids()
    assert policy.fallback_route("setting", "computer-use.attach-screenshots") is None
    ids = {e["id"] for e in _registry()}
    assert set(guide_catalog._former_setting_ids().values()) <= ids
    assert not set(guide_catalog._former_setting_ids()) & ids


def test_the_former_ids_are_read_in_the_worker_that_warms_the_catalogs(monkeypatch):
    """A guide start checks a setting id on the event loop: by then the table is read."""
    guide_catalog.warm_catalogs()
    monkeypatch.setattr(guide_catalog.json, "loads", lambda *a, **k: pytest.fail("a cold read"))
    assert guide_catalog.current_setting_id("voice.streaming") == "voice.show-words-while-i-speak"


def test_no_place_a_link_opens_is_on_the_ceiling_or_a_removal():
    cautions = guide_catalog.ui_find_cautions()
    opened = 0
    for lid, plan in guide_catalog.ui_show_plans().items():
        try:
            policy.link_action("place", lid)
        except policy.GuideLinkError as exc:
            assert exc.code == policy.LINK_REFUSED, lid
            continue
        opened += 1
        assert not guide_catalog.is_trust_root(lid), lid
        assert lid not in cautions, lid
        for placement in plan["placements"]:
            for step in placement["steps"]:
                assert step.get("caution") is not True, lid
                assert not guide_catalog.is_trust_root(step.get("location") or ""), lid
    assert opened > 0


def test_a_removal_place_is_refused():
    lid = next(iter(set(guide_catalog.ui_show_plans()) & guide_catalog.ui_find_cautions()))
    with pytest.raises(policy.GuideLinkError) as exc:
        policy.link_action("place", lid)
    assert exc.value.code == policy.LINK_REFUSED


def test_an_unknown_id_is_unknown_not_refused():
    state = LinkState()
    state.open_tab("t1")

    async def go(c):
        return await _answer(await _open(c, _setting("browser.no-such-setting")))

    status, body = _run(go, state)
    assert (status, body["code"]) == (404, policy.LINK_UNKNOWN)


# ── B5: a direct load starts a guide only for the person's own navigation ──


def test_a_load_without_the_persons_mark_is_redirected_with_no_guide():
    state = LinkState()
    sid = _a_guidable_setting()
    refused = next(e["id"] for e in _registry() if not e["guidable"])

    async def go(c):
        plain = await c.get(f"/go/setting/{sid}", allow_redirects=False)
        ceiling = await c.get(f"/go/setting/{refused}", allow_redirects=False)
        unknown = await c.get("/go/setting/nope.nope", allow_redirects=False)
        return [(r.status, r.headers.get("Location")) for r in (plain, ceiling, unknown)]

    plain, ceiling, unknown = _run(go, state)
    # aiohttp writes the Location decoded; the same address either way.
    assert (plain[0], unquote(plain[1])) == (
        302,
        unquote(guide_catalog.guidable_settings()[sid]["route"]),
    )
    assert ceiling == (302, "/")
    assert unknown == (302, "/")
    assert not guide_store_for(state)._guides


def test_the_persons_own_navigation_gets_the_shell(_floor_monkeypatch):
    from kiro_crew.dashboard.handlers import core

    async def shell(_request):
        return web.Response(text="<!doctype html>shell", content_type="text/html")

    _floor_monkeypatch.setattr(core, "index", shell)
    state = LinkState()

    async def go(c):
        r = await c.get(
            f"/go/setting/{_a_guidable_setting()}",
            headers={"Sec-Fetch-User": "?1"},
            allow_redirects=False,
        )
        return r.status, await r.text()

    assert _run(go, state) == (200, "<!doctype html>shell")


# ── B6: only the presser's own tab, never an agent ──


@pytest.mark.parametrize(
    "headers",
    [
        {"X-Test-Auth": "internal", "X-Session-Key": "dashboard:chat-1"},
        {"X-Test-Auth": "app", "X-Test-Person": "local-app"},
    ],
)
def test_an_agent_or_app_caller_is_refused(headers):
    state = LinkState()
    state.open_tab("t1")

    async def go(c):
        return await _answer(await _open(c, _setting(_a_guidable_setting()), headers=headers))

    status, body = _run(go, state)
    assert (status, body["code"]) == (403, "agent_caller")
    assert not guide_store_for(state)._guides


def test_the_dashboards_own_session_header_is_not_an_agent():
    """The dashboard transport sends ``X-Session-Key`` on every request."""
    state = LinkState()
    state.open_tab("t1")

    async def go(c):
        headers = {**OWNER, "X-Session-Key": "dashboard:ui"}
        return (
            await _open(c, _setting(_a_guidable_setting()), headers=headers, placements=[None])
        ).status

    assert _run(go, state) == 200


def test_only_a_live_socket_of_the_same_person_names_a_tab():
    state = LinkState()
    state.open_tab("teammate-tab", person="teammate")
    sid = _a_guidable_setting()

    async def go(c):
        theirs = await _answer(await _open(c, _setting(sid), tab="teammate-tab"))
        missing = await _answer(await _open(c, _setting(sid), tab="no-such-tab"))
        return theirs, missing

    (s1, b1), (s2, b2) = _run(go, state)
    assert (s1, b1["code"]) == (403, "not_own_tab")
    assert (s2, b2["code"]) == (403, "not_own_tab")
    assert not guide_store_for(state)._guides


def test_without_the_owner_cookie_nothing_opens():
    state = LinkState()
    state.open_tab("t1")

    async def go(c):
        return (await _open(c, _setting(_a_guidable_setting()), headers={})).status

    assert _run(go, state) in (401, 403)


def test_a_signed_out_load_gets_the_shell_only_for_the_persons_own_navigation():
    """The cold-start shell boots the SPA, whose ``/go`` page would start the
    guide after its sign-in refresh, so a load without the person's mark gets
    no shell there either (B5)."""
    from aiohttp.test_utils import make_mocked_request

    from kiro_crew.dashboard.token_auth_paths import _is_spa_shell_request

    path = f"/go/setting/{_a_guidable_setting()}"
    pressed = make_mocked_request("GET", path, headers={"Sec-Fetch-User": "?1"})
    scripted = make_mocked_request("GET", path)
    assert _is_spa_shell_request(pressed)
    assert not _is_spa_shell_request(scripted)
    assert _is_spa_shell_request(make_mocked_request("GET", "/settings/browser"))


def test_a_tab_id_another_person_also_holds_is_refused():
    """A teammate who copies a tab id onto a socket of their own cannot use it."""
    state = LinkState()
    state.open_tab("shared-tab", person="local-app")
    state.open_tab("shared-tab", person="teammate")

    async def go(c):
        return await _answer(await _open(c, _setting(_a_guidable_setting()), tab="shared-tab"))

    status, body = _run(go, state)
    assert (status, body["code"]) == (403, "not_own_tab")
    assert not guide_store_for(state)._guides


def test_the_open_route_keeps_the_csrf_origin_check():
    from kiro_crew.dashboard.token_auth_paths import is_csrf_exempt

    assert not is_csrf_exempt("/api/guide/open", "POST")


def test_a_socket_tab_id_is_bounded_and_printable():
    assert clean_socket_tab("abc-123") == "abc-123"
    for bad in ("", None, "a b", "x" * 129, "a\nb"):
        assert clean_socket_tab(bad) == ""


# ── the link's guide belongs to its tab, not to a conversation ──


def test_a_link_guide_is_not_retired_as_a_closed_conversation_and_ends_with_its_tab():
    now = [1000.0]
    store = guide_runs.GuideStore(clock=lambda: now[0])
    guide, _ = store.open_for_tab(tab_id="t1", actions=_setting(_a_guidable_setting()))
    assert store.retire_closed_slots(lambda _key: False) == []
    now[0] += guide_runs.TAB_LEASE_SECONDS + 1
    store.sweep()
    g = store._guides[guide["guide_id"]]
    assert (g.status, g.reason) == ("cancelled", "lease_lapsed")
