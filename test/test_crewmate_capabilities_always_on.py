# SPDX-License-Identifier: Apache-2.0
"""Every Bot can find capabilities for its worker and ask for them on a card.

No switch holds the Bot-driven capability path: ``find_capabilities`` answers
the full catalog, the first ``request_capabilities`` raises the
``crewmate.capabilities`` card at once, the hand-off carries the capability
summary, an applied card nudges the Bot, and its prompts name
``find_capabilities``. Each capability still lands only when the user presses
its card. A config that still carries the old per-Bot
``dynamic_capabilities`` key loads, and the key is not read.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from aiohttp import web
from guide_route_helpers import FakeState
from member_goals_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    ORDINARY,
    PROPOSE,
    _call,
    _owner_ok,
    _quiet_sel,
    _seed,
    _thread,
)

from kiro_crew import change_card_catalog as catalog
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig

DRAFT = {"operations": [{"section": "skills", "id": "triage", "action": "set", "value": True}]}
REQUEST = {"request": "capabilities", "params": {"draft": DRAFT}, "reason": "the task triages"}


# ── the retired key ──


@pytest.mark.parametrize("stored", [True, False, "yes"])
def test_a_config_with_the_retired_key_loads_and_the_key_is_not_read(tmp_path, monkeypatch, stored):
    from kiro_crew.config import loader

    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "agents": {
                    "Atlas": {
                        "member_id": "atlas",
                        "kiro_agent": "Atlas",
                        "dynamic_capabilities": stored,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(loader, "config_path", lambda: path)
    loader._invalidate_config_cache()
    try:
        atlas = loader.KiroCrewConfig.load().agents["Atlas"]
        assert atlas.member_id == "atlas"
        assert not hasattr(atlas, "dynamic_capabilities")
    finally:
        loader._invalidate_config_cache()
    assert not hasattr(KiroCrewAgentConfig(), "dynamic_capabilities")


# ── request_capabilities: the capabilities card, first time ──


@pytest.fixture
def proposals(_floor_monkeypatch):
    """Capture each card proposed."""
    from kiro_crew.dashboard.handlers import change_cards as card_routes

    seen: list[dict] = []

    async def fake_propose(_request, slot_key, sk, *, kind, params, reason):
        card_id = f"c{len(seen) + 1:08d}"
        seen.append({"kind": kind, "params": params, "id": card_id, "slot": slot_key})
        return web.json_response({"id": card_id, "status": "pending", "kind": kind})

    _floor_monkeypatch.setattr(card_routes, "propose_for_caller", fake_propose)
    return seen


@pytest.mark.parametrize("user_sent", [True, False], ids=["user_turn", "worker_report"])
def test_the_first_request_raises_the_capabilities_card(proposals, user_sent):
    _seed()
    state = FakeState()
    slot = _thread(state, ORDINARY, user_sent=user_sent)
    status, body = _call(state, PROPOSE, REQUEST, slot.key)
    if not user_sent:
        # A turn the user did not send may raise only a gateway-servers draft:
        # that refusal is the turn's, not a switch's.
        assert (status, body["code"]) == (403, "not_user_turn")
        assert proposals == []
        return
    assert status == 200 and "opt_in" not in body
    assert [c["kind"] for c in proposals] == [catalog.KIND_CREWMATE_CAPABILITIES]
    assert proposals[0]["params"] == {"member": ORDINARY, "draft": DRAFT}


# ── find_capabilities: the full catalog ──


@pytest.fixture
def routes(monkeypatch):
    from guide_route_helpers import agent, run_guide_app

    from kiro_crew import members as members_mod
    from kiro_crew.dashboard.handlers import guide as guide_routes
    from kiro_crew.dashboard.handlers import member_capability_catalog as catalog_routes

    class _Null:
        def log_api_access(self, **_kw):
            return None

    monkeypatch.setattr(guide_routes, "sel", lambda: _Null())
    state = FakeState()
    slot = state.open_slot("member-pixel")
    slot.mode = members_mod.DM_SLOT_MODE
    slot.agent = "pixel"
    path = "/api/member/self/capabilities"

    def post(body):
        async def go(c):
            r = await c.post(path, json=body, headers=agent("dashboard:member-pixel"))
            return r.status, await r.json()

        return run_guide_app(
            go,
            state,
            extra_routes=[("POST", path, catalog_routes.api_member_self_capabilities)],
        )

    return post


def test_find_capabilities_goes_past_the_short_read(routes, monkeypatch):
    """No switch answers the short read: the next gate is the Bot's own file."""
    from kiro_crew import mate_capability_catalog as catalog_mod
    from kiro_crew.dashboard.handlers import member_capability_catalog as catalog_routes

    monkeypatch.setattr(catalog_routes, "_is_mate", lambda _m: False)
    monkeypatch.setattr(catalog_mod, "worker_spec", lambda _m: {"mcpServers": {"notes": {}}})
    status, body = routes({})
    assert (status, body.get("code")) == (409, "no_crewmate_file")


def test_an_unreadable_worker_kit_is_named(routes, monkeypatch):
    from kiro_crew import mate_capability_catalog as catalog_mod
    from kiro_crew.dashboard.handlers import member_capability_catalog as catalog_routes
    from kiro_crew.mate_worker import WorkerKitUnreadable

    def unreadable(_member):
        raise WorkerKitUnreadable("held limits unreadable at /secret/path")

    class _Service:
        def _mate_catalog(self, _member):
            return {}

    monkeypatch.setattr(catalog_routes, "_is_mate", lambda _m: True)
    monkeypatch.setattr(catalog_routes, "_service", lambda _app: _Service())
    monkeypatch.setattr(catalog_mod, "worker_spec", unreadable)
    status, body = routes({})
    assert (status, body["code"]) == (409, "worker_kit_unreadable")
    assert "/secret/path" not in body["error"]


def test_an_unreadable_worker_kit_refuses_additions_with_a_code(monkeypatch):
    from kiro_crew import mate_capability_catalog as catalog_mod
    from kiro_crew.dashboard.handlers import member_capability_catalog as catalog_routes
    from kiro_crew.mate_worker import WorkerKitUnreadable

    def unreadable(_member):
        raise WorkerKitUnreadable("held limits unreadable")

    class _Service:
        def _mate_catalog(self, _member):
            return {}

    monkeypatch.setattr(catalog_routes, "_is_mate", lambda _m: True)
    monkeypatch.setattr(catalog_routes, "_service", lambda _app: _Service())
    monkeypatch.setattr(catalog_mod, "worker_spec", unreadable)
    draft = {"additions": [{"skill": "kiro-user/release"}]}
    with pytest.raises(catalog_mod.AdditionError) as caught:
        asyncio.run(catalog_routes.additions_to_draft(object(), "pixel", draft))
    assert caught.value.code == "worker_kit_unreadable"


# ── the nudge, the hand-off summary and the prompts ──


def test_an_applied_capabilities_card_nudges_its_bot(monkeypatch):
    from kiro_crew.dashboard import goal_setup
    from kiro_crew.dashboard.handlers import change_cards

    nudged: list[str] = []
    store = SimpleNamespace(complete_apply=lambda rec, **kw: None)
    monkeypatch.setattr(change_cards, "card_store_for", lambda state: store)

    async def read_state(*a, **k):
        return {}

    monkeypatch.setattr(change_cards.cards, "read_state", read_state)
    monkeypatch.setattr(change_cards.cards, "after_shows_the_write", lambda *a: True)
    monkeypatch.setattr(catalog, "applied_write_count", lambda *a: 1)
    monkeypatch.setattr(catalog, "build_undo", lambda *a: (None, "x"))
    monkeypatch.setattr(
        goal_setup, "schedule_capabilities_nudge", lambda s, k, t, *, card_member: nudged.append(t)
    )
    rec = {
        "id": "c1",
        "kind": catalog.KIND_CREWMATE_CAPABILITIES,
        "params": {"member": "pixel"},
        "before": {},
        "evidence": [],
        "plan": {"apply": []},
        "slot_key": "member-pixel",
        "title": "Add jira to Pixel's worker",
    }
    request = SimpleNamespace(app={"state": SimpleNamespace()})
    asyncio.run(change_cards._complete(request, rec, partial=False))
    assert nudged == ["Add jira to Pixel's worker"]


def test_the_hand_off_carries_the_capability_summary(monkeypatch):
    from kiro_crew import execution_context, mate_capabilities
    from kiro_crew import mate_capability_catalog as catalog_mod
    from kiro_crew import mate_worker
    from kiro_crew.dashboard import change_cards as cards_mod
    from kiro_crew.dashboard import crewmate_approval, crewmate_dispatch_capabilities

    rec = SimpleNamespace(
        selection_kind="template", template_id=mate_worker.MATE_WORKER_AGENT, member_id="m"
    )
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls, *a, **k: KiroCrewConfig()))
    monkeypatch.setattr(execution_context, "read_session_execution", lambda key: rec)
    monkeypatch.setattr(mate_worker, "is_conductor_execution", lambda e, config=None: True)
    monkeypatch.setattr(mate_capabilities, "binding_is_mate", lambda m: True)
    monkeypatch.setattr(
        cards_mod, "_capability_service", lambda app: SimpleNamespace(_mate_catalog=lambda m: {})
    )
    monkeypatch.setattr(catalog_mod, "worker_spec", lambda m: {})
    monkeypatch.setattr(
        catalog_mod, "dispatch_summary", lambda spec, cat, report, member="": "worker has: jira"
    )
    monkeypatch.setattr(crewmate_approval, "crewmate_name_for", lambda cfg, e: "Atlas")
    assert crewmate_dispatch_capabilities._note(None, "c", "t", None) == "worker has: jira"


@pytest.mark.parametrize(
    "reply",
    [
        "MISSING CAPABILITY: the jira server -- the task reads tickets\nDid the rest.",
        "Step 2: blocked on jira (no jira tool)",
    ],
)
def test_a_worker_gap_points_at_find_capabilities(reply):
    from kiro_crew.dashboard import mate_thread_wakes

    prompt = mate_thread_wakes.report_prompt(
        [{"turns": 1, "title": "t", "key": "k", "reply": reply}]
    )
    assert "request_capabilities" in prompt and "find_capabilities" in prompt


def test_the_conductor_prompt_names_find_capabilities(monkeypatch, tmp_path):
    from kiro_crew import context as ctx
    from kiro_crew import member_mate_tools
    from kiro_crew.context_assembly import member

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    cfg = ctx.KiroCrewConfig()
    cfg.agents["Atlas"] = SimpleNamespace(
        description="", triggers="", kiro_agent="", workspace="", member_id=""
    )
    monkeypatch.setattr(ctx.KiroCrewConfig, "load", staticmethod(lambda *a, **k: cfg))
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls, *a, **k: cfg))
    monkeypatch.setattr(member_mate_tools, "binding_has_mate_tools", lambda *a, **k: True)
    monkeypatch.setattr(member, "binding_has_mate_tools", lambda *a, **k: True, raising=False)
    section = member.build_member_section("Atlas")
    assert "find_capabilities" in section and "request_capabilities" in section


# ── the owner route ignores the retired field ──


class TestTheRetiredFieldOnTheOwnerRoute:
    """``PUT /api/agents/{name}`` with the old field is a 200 that writes nothing for it."""

    @pytest.fixture(autouse=True)
    def _owner_caller(self, _floor_monkeypatch):
        _floor_monkeypatch.setattr(
            "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
            lambda request: True,
        )

    @pytest.mark.asyncio
    async def test_the_field_is_ignored(self):
        from aiohttp.test_utils import TestClient, TestServer

        from kiro_crew.dashboard.handlers import api_kirocrew_agent_update

        cfg = KiroCrewConfig.load()
        cfg.agents["Atlas"] = KiroCrewAgentConfig(
            kiro_agent="kirocrew", workspace="default", memory_store="default"
        )
        cfg.save()
        app = web.Application()
        app.router.add_put("/api/agents/{name}", api_kirocrew_agent_update)
        async with TestClient(TestServer(app)) as client:
            for value in (True, "true"):
                resp = await client.put("/api/agents/Atlas", json={"dynamic_capabilities": value})
                assert resp.status == 200, await resp.text()
        assert not hasattr(KiroCrewConfig.load().agents["Atlas"], "dynamic_capabilities")


# ── an opt-in card an older build left pending ──


@pytest.mark.parametrize("retired", [True, False], ids=["opt_in", "untouched_card"])
def test_a_pending_opt_in_card_from_an_older_build_is_dropped_at_load(tmp_path, retired):
    """Its field is gone, so the store drops it: no button is left to press, nothing is
    written, and the chat row draws its quiet one-line record. An authentic card stays."""
    from change_cards_helpers import _propose

    from kiro_crew.dashboard.change_cards import CardError, CardStore

    path = tmp_path / "change_cards.json"
    store = CardStore(path)
    card = _propose(store)
    asyncio.run(store.flush())
    if retired:
        data = json.loads(path.read_text(encoding="utf-8"))
        # What a build with the switch wrote, signed by this store.
        old = {k: v for k, v in data["cards"][0].items() if k != "mac"}
        old["kind"] = catalog.KIND_CREWMATE_UPDATE
        old["params"] = {"name": "scout", "fields": {"dynamic_capabilities": True}}
        old["before"] = {"dynamic_capabilities": False}
        data["cards"][0] = {**old, "mac": CardStore._mac(store._store_key(), old)}
        path.write_text(json.dumps(data), encoding="utf-8")

    again = CardStore(path)
    asyncio.run(again.warm())
    if retired:
        with pytest.raises(CardError):
            again.get(card["id"])
        # Dropped for its field: the load re-validates the params, and the field is gone.
        with pytest.raises(catalog.CardCatalogError):
            catalog.validate_params(
                catalog.KIND_CREWMATE_UPDATE,
                {"name": "scout", "fields": {"dynamic_capabilities": True}},
            )
    else:
        assert again.get(card["id"])["status"] == "pending"
