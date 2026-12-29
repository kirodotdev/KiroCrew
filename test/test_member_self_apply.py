"""A Bot's own goal and milestones applied without a card, when its owner lists them.

``agents.<name>.self_apply`` (``dashboard.handlers.member_self_apply``):

* empty, the default, proposes the card exactly as before and writes nothing;
* a listed request is applied for the Bot's own thread: one critical audit row
  first, the write through the owner's goal writer, the card stored ``applied``
  with ``self_applied`` and the Undo the owner presses in the chat;
* an audit row that cannot be written, a policy that turns it off or a refused
  write leaves the card for the owner;
* no card or ``kirocrew-mate`` request names the list, and the general config
  view leaves it out.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from guide_route_helpers import FakeState, agent, run_guide_app
from member_goals_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    ORDINARY,
    PROPOSE,
    _Crons,
    _gid,
    _goal,
    _owner_ok,
    _quiet_sel,
    _seed,
    _slug,
    _thread,
)

from kiro_crew import mcp_mate, member_goals
from kiro_crew import members as members_mod
from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache
from kiro_crew.config.sections_agent_fields import SELF_APPLY_REQUESTS, clean_self_apply
from kiro_crew.dashboard.handlers import member_self as self_routes
from kiro_crew.dashboard.handlers import member_self_apply as sa

GOAL_ASK = {"request": "goal", "params": {"long_term": "Ship the release notes"}}
#: The goal the owner set before the Bot's change: only new text for a goal the Bot
#: already has is applied without a card, so ``GOAL_ASK`` names this goal's id.
OLD_GOAL = "Draft the release notes"


class _State(FakeState):
    """A dashboard state with a real card store and a real cron store."""

    def __init__(self, tmp_path: Path) -> None:
        super().__init__()
        from kiro_crew.dashboard.change_cards import CardStore

        self._change_card_store = CardStore(tmp_path / "cards.json")
        self.crons = _Crons(tmp_path / "crons")

    def broadcast_ws(self, kind: str, payload: dict[str, Any]) -> None:
        self.frames.append((kind, payload))

    def push_refresh(self, kind: str) -> None:
        self.frames.append(("refresh", {"kind": kind}))


class _Sel:
    """Records the audit rows; ``fail`` makes a critical row fail as a full disk does."""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self.fail = False

    def log_tool_invocation(self, **kw: Any) -> None:
        if kw.get("critical") and self.fail:
            raise OSError("disk full")
        self.rows.append(kw)

    def log_api_access(self, **kw: Any) -> None:
        self.rows.append(kw)


@pytest.fixture
def audit(_floor_monkeypatch) -> _Sel:
    rec = _Sel()
    _floor_monkeypatch.setattr("kiro_crew.sel.sel", lambda: rec)
    return rec


def _allow(*requests: str) -> None:
    cfg = KiroCrewConfig.load()
    cfg.agents[ORDINARY].self_apply = list(requests)
    cfg.save()
    _invalidate_config_cache()


def _propose(
    state: _State,
    ask: dict[str, Any],
    *,
    user_sent: bool = False,
    checkin: bool | None = None,
    steered: str = "",
    owner_steer: bool = False,
) -> tuple[int, dict]:
    """POST *ask* from the Bot's thread. By default a turn nobody sent is one of the
    Bot's own check-ins (``slot._turn_goal_checkin``); *checkin* False makes it any
    other unattended turn, and *steered* names the slot mark other text steered in sets.
    *owner_steer* steers the owner's own text into the turn through the real
    ``chat_delivery.steer_into_running_turn`` first.
    """
    if ask is GOAL_ASK:
        # New text for the Bot's first goal, which the owner sets here when it has none.
        slug = _slug(ORDINARY)
        if not member_goals.read_goals(slug, ORDINARY)["goals"]:
            member_goals.set_goal(slug, ORDINARY, OLD_GOAL, by="user")
        params = {"goal_id": _gid(slug, ORDINARY), **GOAL_ASK["params"]}
        ask = {"request": "goal", "params": params}
    slot = _thread(state, ORDINARY, user_sent=user_sent)
    slot._turn_goal_checkin = (not user_sent) if checkin is None else checkin
    if steered:
        setattr(slot, steered, True)
    if owner_steer:
        from kiro_crew.dashboard import chat_delivery

        client = MagicMock(supports_steer=True, steer_needs_loss_recovery=False)
        client.steer = AsyncMock(return_value=None)
        slot._acp_client = client
        asyncio.run(
            chat_delivery.steer_into_running_turn(
                MagicMock(),
                slot,
                "also mention the beta",
                user_origin=True,
                owner_origin=True,
            )
        )
        client.steer.assert_awaited()

    async def go(c):
        r = await c.request("POST", PROPOSE[1], json=ask, headers=agent(f"dashboard:{slot.key}"))
        return r.status, await r.json()

    return run_guide_app(go, state, extra_routes=[PROPOSE])


@web.middleware
async def _owner_auth(request: web.Request, handler: Any) -> web.StreamResponse:
    request["user"] = "local-app"
    request["app"] = ""
    return await handler(request)


def _run_plan(state: _State, card_id: str, op: str) -> list[int]:
    """Send a card's *op* plan through the real card hook, as the owner's tab does."""
    from kiro_crew.dashboard.handlers import change_cards as card_routes
    from kiro_crew.dashboard.handlers import member_goals as goal_routes

    store = state._change_card_store
    card = store.public(store.get(card_id))

    async def main() -> list[int]:
        app = web.Application(middlewares=[_owner_auth, card_routes.change_card_middleware])
        app["state"] = state
        for path, handler in (
            ("long-term", goal_routes.api_member_goals_long_term),
            ("key-results", goal_routes.api_member_goals_key_results),
            ("schedules", goal_routes.api_member_goals_schedules),
        ):
            app.router.add_put(f"/api/members/{{slug}}/goals/{path}", handler)
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            out = []
            for i, step in enumerate(card["plan"][op]):
                r = await client.request(
                    step["method"],
                    step["path"],
                    json=step["body"],
                    headers={
                        "X-Card-Id": card["id"],
                        "X-Card-Revision": str(card["revision"]),
                        "X-Card-Op": op,
                        "X-Card-Step": str(i),
                    },
                )
                out.append(r.status)
                if r.status >= 400:
                    break
            if card_routes._BACKGROUND:
                await asyncio.gather(*list(card_routes._BACKGROUND))
            return out
        finally:
            await client.close()

    return asyncio.run(main())


@pytest.fixture
def owner_browser(_floor_monkeypatch):
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda request: True,
    )


# ── the setting as the gateway reads it ──


def test_only_goal_and_key_results_can_skip_the_card() -> None:
    assert SELF_APPLY_REQUESTS == ("goal", "key_results")
    kept, dropped = clean_self_apply(
        ["key_results", "approval_mode", "model", "capabilities", "memory", 3, "goal", "goal"]
    )
    assert kept == ["goal", "key_results"]
    assert dropped == ["approval_mode", "model", "capabilities", "memory", "3"]
    assert clean_self_apply("goal") == ([], ["'goal'"])
    assert clean_self_apply(None) == ([], [])


def test_a_forbidden_value_in_config_is_left_out_with_a_warning(caplog) -> None:
    _seed()
    from kiro_crew.config.loader import config_path

    data = json.loads(config_path().read_text())
    data["agents"][ORDINARY]["self_apply"] = ["goal", "approval_mode", "capabilities"]
    config_path().write_text(json.dumps(data))
    _invalidate_config_cache()
    with caplog.at_level(logging.WARNING):
        cfg = KiroCrewConfig.load()
    assert cfg.agents[ORDINARY].self_apply == ["goal"]
    assert "approval_mode, capabilities left out" in caplog.text


def test_the_setting_is_nothing_a_bot_can_ask_for_or_write() -> None:
    from kiro_crew import change_card_catalog as catalog
    from kiro_crew.dashboard.handlers.core_config_schema import _editable_config_spec

    # No kirocrew-mate request and no card kind names it...
    assert "self_apply" not in self_routes.SELF_PROPOSALS
    assert not any("self_apply" in kind or "self-apply" in kind for kind in catalog.KINDS)
    # ...and a setting.change card cannot reach it: the config PATCH refuses the path.
    assert _editable_config_spec(f"agents.{ORDINARY}.self_apply") is None


# ── empty: exactly as before ──


def test_with_nothing_listed_the_goal_is_a_card_and_nothing_is_written(
    tmp_path: Path, audit: _Sel
) -> None:
    _seed()
    state = _State(tmp_path)
    status, body = _propose(state, GOAL_ASK)
    assert status == 200, body
    assert body["status"] == "pending"
    assert "self_applied" not in body
    assert _goal(member_goals.read_goals(_slug(ORDINARY), ORDINARY)) == OLD_GOAL
    assert not [r for r in audit.rows if r.get("tool_name") == sa.OP_SELF_APPLY]


def test_with_nothing_listed_the_card_route_gets_the_same_call(_floor_monkeypatch) -> None:
    from kiro_crew.dashboard.handlers import change_cards as card_routes

    seen: list[dict[str, Any]] = []

    async def capture(_request, _slot_key, _sk, *, kind, params, reason):
        seen.append({"kind": kind, "params": params, "reason": reason})
        return web.json_response({"ok": True})

    _floor_monkeypatch.setattr(card_routes, "propose_for_caller", capture)
    _seed()
    _allow("key_results")  # listed, but not the goal
    status, _ = _propose(FakeState(), GOAL_ASK)
    assert status == 200
    assert seen == [
        {
            "kind": "crewmate.goal",
            "params": {
                "member": ORDINARY,
                "goal_id": _gid(_slug(ORDINARY), ORDINARY),
                "long_term": "Ship the release notes",
            },
            "reason": None,
        }
    ]


# ── listed: applied, audited, undone by the owner ──


def test_a_listed_goal_from_a_heartbeat_turn_is_made_and_the_owner_can_undo_it(
    tmp_path: Path, audit: _Sel, owner_browser
) -> None:
    _seed()
    _allow("goal")
    slug = _slug(ORDINARY)
    state = _State(tmp_path)
    status, body = _propose(state, GOAL_ASK, user_sent=False)
    assert status == 200, body
    assert body["self_applied"] is True and body["status"] == "applied"
    assert body["next"].startswith(sa.APPLIED_NEXT)
    rec = member_goals.read_goals(slug, ORDINARY)
    assert _goal(rec) == "Ship the release notes"
    assert rec["goals"][0]["updated_by"] == member_goals.BY_CREWMATE
    # The Heartbeat step on the goal card is the owner's: never run, never answered.
    assert rec["schedules"]["heartbeat"] is False
    assert rec.get("heartbeat_offer") is None
    # The audit row came first, critical, naming the Bot, the card and the change.
    row, done = [r for r in audit.rows if r.get("tool_name") == sa.OP_SELF_APPLY]
    assert row["critical"] is True and row["outcome"] == "self_apply_started"
    assert done["outcome"] == "self_applied" and not done.get("critical")
    assert row["metadata"]["card_id"] == body["id"]
    assert row["metadata"]["turn"] == "unattended"
    assert row["metadata"]["changes"][0]["after"] == "Ship the release notes"
    # The Heartbeat row of the card is not in the record of what the Bot changed.
    assert [c.get("field") for c in row["metadata"]["changes"]] == ["goal"]
    stored = state._change_card_store.get(body["id"])
    assert stored["self_applied"] is True and stored["plan"]["undo"]
    # The card's Heartbeat checkbox is unticked, so its plan is the goal write alone.
    assert len(stored["plan"]["apply"]) == 1 and len(stored["evidence"]) == 1
    (hb_row,) = [c for c in stored["changes"] if c.get("field") == "heartbeat_offer"]
    assert hb_row["after"] is False
    # The owner's Undo from the chat takes it back through the card hook.
    assert _run_plan(state, body["id"], "undo") == [200]
    assert _goal(member_goals.read_goals(slug, ORDINARY)) == OLD_GOAL
    assert state._change_card_store.get(body["id"])["status"] == "undone"


def test_a_self_applied_card_and_its_undo_survive_a_restart(
    tmp_path: Path, audit: _Sel, owner_browser
) -> None:
    from kiro_crew.dashboard.change_cards import CardStore

    _seed()
    _allow("goal")
    state = _State(tmp_path)
    _status, body = _propose(state, GOAL_ASK)
    reloaded = CardStore(tmp_path / "cards.json")
    rec = reloaded.get(body["id"])
    assert rec["status"] == "applied" and rec["self_applied"] is True
    assert rec["plan"]["undo"] == state._change_card_store.get(body["id"])["plan"]["undo"]


def test_listed_key_results_are_made_and_undo_restores_the_old_set(
    tmp_path: Path, audit: _Sel, owner_browser
) -> None:
    _seed()
    _allow("key_results")
    slug = _slug(ORDINARY)
    member_goals.set_goal(slug, ORDINARY, "Ship", by="user")
    member_goals.set_key_results(slug, ORDINARY, [{"text": "Old", "target": "1"}])
    state = _State(tmp_path)
    ask = {
        "request": "key_results",
        "params": {
            "items": [{"text": "Demo runs", "target": "3/3", "goal_ids": [_gid(slug, ORDINARY)]}]
        },
    }
    status, body = _propose(state, ask)
    assert status == 200, body
    assert body["self_applied"] is True
    krs = member_goals.read_goals(slug, ORDINARY)["key_results"]
    assert [k["text"] for k in krs] == ["Demo runs"]
    assert _run_plan(state, body["id"], "undo") == [200]
    krs = member_goals.read_goals(slug, ORDINARY)["key_results"]
    assert [k["text"] for k in krs] == ["Old"]


def test_listed_key_results_wait_while_the_owner_can_undo_a_removal(
    tmp_path: Path, audit: _Sel
) -> None:
    # Any write to the milestones ends the owner's Undo of one they removed, so the
    # Bot's change waits on the card and the removal can still be put back.
    _seed()
    _allow("key_results")
    slug = _slug(ORDINARY)
    member_goals.set_goal(slug, ORDINARY, "Ship", by="user")
    member_goals.set_key_results(
        slug, ORDINARY, [{"text": "Old", "target": "1"}, {"text": "Gone", "target": "2"}]
    )
    gone = next(
        k["id"]
        for k in member_goals.read_goals(slug, ORDINARY)["key_results"]
        if k["text"] == "Gone"
    )
    member_goals.remove_key_result(slug, ORDINARY, gone)
    ask = {
        "request": "key_results",
        "params": {
            "items": [
                {"text": "Old", "target": "1"},
                {"text": "Demo runs", "target": "3/3", "goal_ids": [_gid(slug, ORDINARY)]},
            ]
        },
    }
    status, body = _propose(_State(tmp_path), ask)
    assert status == 200, body
    assert body["status"] == "pending" and "self_applied" not in body
    assert [k["text"] for k in member_goals.read_goals(slug, ORDINARY)["key_results"]] == ["Old"]
    member_goals.restore_key_result(slug, ORDINARY, gone)
    krs = member_goals.read_goals(slug, ORDINARY)["key_results"]
    assert sorted(k["text"] for k in krs) == ["Gone", "Old"]


@pytest.mark.parametrize("removed_text", [GOAL_ASK["params"]["long_term"], "Write the guide"])
def test_a_listed_goal_waits_only_when_it_would_spoil_the_undo_of_a_removed_goal(
    tmp_path: Path, audit: _Sel, removed_text: str
) -> None:
    # A goal given the removed goal's text makes its Undo stale (``restore_goal``), so
    # only that text waits on the card; any other text is applied and the Undo works.
    _seed()
    _allow("goal")
    slug = _slug(ORDINARY)
    member_goals.set_goal(slug, ORDINARY, OLD_GOAL, by="user")
    gone = member_goals.set_goal(slug, ORDINARY, removed_text, by="user")["goal_id"]
    member_goals.remove_goal(slug, ORDINARY, gone)
    spoils = removed_text == GOAL_ASK["params"]["long_term"]
    status, body = _propose(_State(tmp_path), GOAL_ASK)
    assert status == 200, body
    if spoils:
        assert body["status"] == "pending" and "self_applied" not in body
        assert _goal(member_goals.read_goals(slug, ORDINARY)) == OLD_GOAL
    else:
        assert body["self_applied"] is True
        assert _goal(member_goals.read_goals(slug, ORDINARY)) == GOAL_ASK["params"]["long_term"]
    member_goals.restore_goal(slug, ORDINARY, gone)
    texts = [g["text"] for g in member_goals.read_goals(slug, ORDINARY)["goals"]]
    assert removed_text in texts


@pytest.mark.parametrize("keep_linked", [False, True], ids=["drops-linked", "keeps-linked"])
def test_listed_key_results_wait_only_when_they_drop_a_removed_goals_milestone(
    tmp_path: Path, audit: _Sel, keep_linked: bool
) -> None:
    # A removed goal's Undo links it back to the milestones it served that are still
    # in the set. A write that drops one waits on the card; one that keeps it applies.
    _seed()
    _allow("key_results")
    slug = _slug(ORDINARY)
    member_goals.set_goal(slug, ORDINARY, OLD_GOAL, by="user")
    keep_gid = _gid(slug, ORDINARY)
    gone = member_goals.set_goal(slug, ORDINARY, "Write the guide", by="user")["goal_id"]
    member_goals.set_key_results(
        slug,
        ORDINARY,
        [
            {"text": "Old", "target": "1", "goal_ids": [keep_gid]},
            {"text": "Guide", "target": "1", "goal_ids": [gone]},
        ],
    )
    member_goals.remove_goal(slug, ORDINARY, gone)
    items = [{"text": "Old", "target": "1"}, {"text": "Demo runs", "target": "3/3"}]
    if keep_linked:
        items.append({"text": "Guide", "target": "1"})
    for item in items:
        item["goal_ids"] = [keep_gid]
    status, body = _propose(
        _State(tmp_path), {"request": "key_results", "params": {"items": items}}
    )
    assert status == 200, body
    texts = sorted(k["text"] for k in member_goals.read_goals(slug, ORDINARY)["key_results"])
    if keep_linked:
        assert body["self_applied"] is True
        assert texts == ["Demo runs", "Guide", "Old"]
        member_goals.restore_goal(slug, ORDINARY, gone)
        guide = next(
            k
            for k in member_goals.read_goals(slug, ORDINARY)["key_results"]
            if k["text"] == "Guide"
        )
        assert gone in guide["goal_ids"]
    else:
        assert body["status"] == "pending" and "self_applied" not in body
        assert texts == ["Guide", "Old"]


@pytest.mark.parametrize("tight", [True, False], ids=["would-prune", "fits"])
@pytest.mark.parametrize("request_name", ["goal", "key_results"])
def test_a_listed_change_waits_when_saving_it_would_drop_old_readings(
    tmp_path: Path, audit: _Sel, monkeypatch: pytest.MonkeyPatch, request_name: str, tight: bool
) -> None:
    # The size fit drops the oldest readings to make room, and the card's Undo never
    # brings one back, so a Bot's own change that needs room waits for the owner.
    _seed()
    _allow(request_name)
    slug = _slug(ORDINARY)
    member_goals.set_goal(slug, ORDINARY, OLD_GOAL, by="user")
    gid = _gid(slug, ORDINARY)
    member_goals.set_key_results(
        slug, ORDINARY, [{"text": "Old", "target": "3", "goal_ids": [gid]}]
    )
    kr_id = member_goals.read_goals(slug, ORDINARY)["key_results"][0]["id"]
    values = [str(n) for n in range(12)]
    for value in values:
        member_goals.record_key_result(slug, ORDINARY, kr_id, value)
    longer = "for version 2.4, in every language our users read"
    if request_name == "goal":
        ask = {"request": "goal", "params": {"goal_id": gid, "long_term": f"{OLD_GOAL} {longer}"}}
    else:
        items = [
            {"text": "Old", "target": "3", "goal_ids": [gid]},
            {"text": f"Demo runs {longer}", "target": "3/3", "goal_ids": [gid]},
        ]
        ask = {"request": "key_results", "params": {"items": items}}
    if tight:
        now = member_goals._normalize(member_goals._read_raw(slug))
        size = len(member_goals._payload(slug, ORDINARY, now).encode("utf-8"))
        monkeypatch.setattr(member_goals, "_RECORD_MAX_BYTES", size + 8)
    status, body = _propose(_State(tmp_path), ask)
    assert status == 200, body
    rec = member_goals.read_goals(slug, ORDINARY)
    if tight:
        assert body["status"] == "pending" and "self_applied" not in body
        assert _goal(rec) == OLD_GOAL and len(rec["key_results"]) == 1
    else:
        assert body["self_applied"] is True
    old = next(k for k in rec["key_results"] if k["text"] == "Old")
    assert [r["value"] for r in old["readings"]] == values


def test_the_bot_hears_the_change_is_made(tmp_path: Path, audit: _Sel, _floor_monkeypatch) -> None:
    _seed()
    _allow("goal")
    state = _State(tmp_path)
    slot = _thread(state, ORDINARY, user_sent=False)
    slot._turn_goal_checkin = True

    def post(_path, body, session_key):
        async def go(c):
            r = await c.request(
                "POST", PROPOSE[1], json=body, headers=agent(f"dashboard:{slot.key}")
            )
            return await r.json()

        return run_guide_app(go, state, extra_routes=[PROPOSE])

    _floor_monkeypatch.setattr(mcp_mate, "_post", post)
    _floor_monkeypatch.setattr(
        mcp_mate, "_strict_session_key", lambda: (f"dashboard:{slot.key}", "")
    )
    member_goals.set_goal(_slug(ORDINARY), ORDINARY, OLD_GOAL, by="user")
    gid = _gid(_slug(ORDINARY), ORDINARY)
    out = json.loads(mcp_mate._call_tool("set_goal", {"goal_id": gid, "long_term": "Ship it"}))
    assert out["self_applied"] is True
    assert out["next"].startswith(sa.APPLIED_NEXT)


# ── falls back to the owner's card ──


def test_an_audit_row_that_cannot_be_written_leaves_the_card(tmp_path: Path, audit: _Sel) -> None:
    _seed()
    _allow("goal")
    audit.fail = True
    state = _State(tmp_path)
    status, body = _propose(state, GOAL_ASK)
    assert status == 200 and body["status"] == "pending"
    assert "self_applied" not in body
    assert _goal(member_goals.read_goals(_slug(ORDINARY), ORDINARY)) == OLD_GOAL


def test_a_policy_that_turns_it_off_leaves_the_card(
    tmp_path: Path, audit: _Sel, _floor_monkeypatch
) -> None:
    _seed()
    _allow("goal")
    _floor_monkeypatch.setattr(sa, "policy_allows_self_apply", lambda *_a: False)
    state = _State(tmp_path)
    _status, body = _propose(state, GOAL_ASK)
    assert body["status"] == "pending"
    assert _goal(member_goals.read_goals(_slug(ORDINARY), ORDINARY)) == OLD_GOAL


def test_the_policy_row_is_on_unless_a_policy_names_it() -> None:
    from kiro_crew.platform.governance_parts.catalog import SCOPE_CATALOG

    assert SCOPE_CATALOG[sa.POLICY_SCOPE].capability_default is True
    assert sa.policy_allows_self_apply() is True


def test_a_policy_answer_is_a_governance_row(_floor_monkeypatch) -> None:
    rows: list[dict[str, Any]] = []

    class _Log:
        def log_governance_decision(self, **kw: Any) -> None:
            rows.append(kw)

    _floor_monkeypatch.setattr("kiro_crew.sel.sel", lambda: _Log())
    assert sa.policy_allows_self_apply("dashboard:x", ORDINARY) is True
    assert [(r["tool_name"], r["scope"], r["outcome"]) for r in rows] == [
        (sa.OP_SELF_APPLY, sa.POLICY_SCOPE, "allowed")
    ]


def test_a_denying_policy_or_a_failed_read_is_no_permission(_floor_monkeypatch) -> None:
    from types import SimpleNamespace

    from kiro_crew.platform import governance_profiles

    _floor_monkeypatch.setattr(
        governance_profiles, "vet_and_audit", lambda *_a, **_k: SimpleNamespace(permitted=False)
    )
    assert sa.policy_allows_self_apply("dashboard:x", ORDINARY) is False

    def boom(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("policy unreadable")

    _floor_monkeypatch.setattr(governance_profiles, "vet_and_audit", boom)
    assert sa.policy_allows_self_apply("dashboard:x", ORDINARY) is False


def test_a_refused_write_leaves_the_card_pending(
    tmp_path: Path, audit: _Sel, _floor_monkeypatch
) -> None:
    _seed()
    _allow("goal")

    def refused(*_a: Any, **_kw: Any) -> Any:
        raise member_goals.GoalError("changed_meanwhile", "the goals were changed")

    member_goals.set_goal(_slug(ORDINARY), ORDINARY, OLD_GOAL, by="user")
    _floor_monkeypatch.setattr(member_goals, "set_goal", refused)
    state = _State(tmp_path)
    _status, body = _propose(state, GOAL_ASK)
    assert body["status"] == "pending"
    assert state._change_card_store.get(body["id"])["status"] == "pending"
    declined = [r for r in audit.rows if r.get("outcome") == "self_apply_declined"]
    assert declined and declined[0]["metadata"]["left_to_owner"] == "changed_meanwhile"


# ── races and the overlay ──


def test_an_owner_edit_of_the_card_since_it_was_raised_keeps_it_the_owners(
    tmp_path: Path, audit: _Sel, _floor_monkeypatch
) -> None:
    from kiro_crew.dashboard.handlers import change_cards_propose

    real = change_cards_propose.propose_in_slot

    async def then_edited(state, *a, **kw):
        public = await real(state, *a, **kw)
        # The owner re-previews the card (a new revision) before the Bot's apply runs.
        state._change_card_store.get(public["id"])["revision"] += 1
        return public

    _floor_monkeypatch.setattr(change_cards_propose, "propose_in_slot", then_edited)
    _seed()
    _allow("goal")
    state = _State(tmp_path)
    _status, body = _propose(state, GOAL_ASK)
    assert "self_applied" not in body
    assert _goal(member_goals.read_goals(_slug(ORDINARY), ORDINARY)) == OLD_GOAL


def test_a_permission_taken_back_before_the_write_leaves_the_card(
    tmp_path: Path, audit: _Sel, _floor_monkeypatch
) -> None:
    _seed()
    _allow("goal")
    # The owner's PUT lands after the first read and before the write.
    _floor_monkeypatch.setattr(sa, "_listed_now", lambda *_a: False)
    state = _State(tmp_path)
    _status, body = _propose(state, GOAL_ASK)
    assert body["status"] == "pending"
    assert _goal(member_goals.read_goals(_slug(ORDINARY), ORDINARY)) == OLD_GOAL
    declined = [r for r in audit.rows if r.get("outcome") == "self_apply_declined"]
    assert [r["metadata"]["left_to_owner"] for r in declined] == ["not_allowed_now"]


def test_an_unreadable_config_file_is_no_permission() -> None:
    _seed()
    _allow("goal")
    cfg = KiroCrewConfig.load()
    assert sa.listed(cfg, ORDINARY, "goal") is True
    cfg._overlay_unreadable = True
    assert sa.listed(cfg, ORDINARY, "goal") is False


def test_a_change_made_whose_card_cannot_be_saved_says_it_has_no_undo(
    tmp_path: Path, audit: _Sel, _floor_monkeypatch
) -> None:
    from kiro_crew.dashboard.change_cards import CardError
    from kiro_crew.dashboard.handlers import change_cards as card_routes

    async def unsaved(_request, _rec):
        return CardError(503, "checkpoint_failed", "not saved")

    _floor_monkeypatch.setattr(card_routes, "_publish_committed", unsaved)
    _seed()
    _allow("goal")
    state = _State(tmp_path)
    _status, body = _propose(state, GOAL_ASK)
    assert body["self_applied"] is True and body["next"].startswith(sa.UNRECORDED_NEXT)
    assert _goal(member_goals.read_goals(_slug(ORDINARY), ORDINARY)) == "Ship the release notes"


def test_a_permission_taken_back_under_the_goal_lock_leaves_the_card(
    tmp_path: Path, audit: _Sel, _floor_monkeypatch
) -> None:
    _seed()
    _allow("goal")
    reads = iter([True, False])  # allowed before the lock, taken back under it
    _floor_monkeypatch.setattr(sa, "_listed_now", lambda *_a: next(reads))
    state = _State(tmp_path)
    _status, body = _propose(state, GOAL_ASK)
    assert body["status"] == "pending"
    assert _goal(member_goals.read_goals(_slug(ORDINARY), ORDINARY)) == OLD_GOAL


def test_every_policy_read_names_the_bots_own_session(
    tmp_path: Path, audit: _Sel, _floor_monkeypatch
) -> None:
    seen: list[tuple[str, str]] = []

    def record(session_key: str = "", agent: str = "") -> bool:
        seen.append((session_key, agent))
        return True

    _floor_monkeypatch.setattr(sa, "policy_allows_self_apply", record)
    _seed()
    _allow("goal")
    state = _State(tmp_path)
    _status, body = _propose(state, GOAL_ASK)
    assert body["self_applied"] is True
    # Before the card, before the write, and under the goal lock: one caller.
    assert len(seen) == 3 and len(set(seen)) == 1 and seen[0][0].startswith("dashboard:")


# ── owner actions meanwhile ──


def test_an_owner_decline_meanwhile_is_what_the_bot_hears(
    tmp_path: Path, audit: _Sel, _floor_monkeypatch
) -> None:
    from kiro_crew.dashboard import change_cards as cards

    real_begin = cards.CardStore.begin_step

    def declined_first(self, rec, **kw):
        # The owner presses Decline while the audit row is written.
        self.cancel(rec, rec["revision"])
        return real_begin(self, rec, **kw)

    _floor_monkeypatch.setattr(cards.CardStore, "begin_step", declined_first)
    _seed()
    _allow("goal")
    state = _State(tmp_path)
    _status, body = _propose(state, GOAL_ASK)
    assert body["status"] == "cancelled"
    assert _goal(member_goals.read_goals(_slug(ORDINARY), ORDINARY)) == OLD_GOAL


def test_a_change_the_owner_overwrote_at_once_says_it_has_no_undo(
    tmp_path: Path, audit: _Sel, _floor_monkeypatch
) -> None:
    from kiro_crew.dashboard import change_cards as cards

    _floor_monkeypatch.setattr(cards, "after_shows_the_write", lambda *_a, **_k: False)
    _seed()
    _allow("goal")
    state = _State(tmp_path)
    _status, body = _propose(state, GOAL_ASK)
    assert body["self_applied"] is True and body["next"].startswith(sa.NO_UNDO_NEXT)


def test_a_card_handed_back_to_the_owner_is_published_as_pending(
    tmp_path: Path, audit: _Sel, _floor_monkeypatch
) -> None:
    from kiro_crew.dashboard.handlers import change_cards as card_routes

    sent: list[str] = []

    async def capture(_state, public):
        sent.append(public["status"])
        return 1

    _floor_monkeypatch.setattr(card_routes, "send_card_update", capture)
    _floor_monkeypatch.setattr(sa, "_listed_now", lambda *_a: False)
    _seed()
    _allow("goal")
    state = _State(tmp_path)
    _status, body = _propose(state, GOAL_ASK)
    assert body["status"] == "pending"
    # Told it runs, then told it waits for the owner again.
    assert sent[-2:] == ["applying", "pending"]


def test_a_self_applied_card_is_recorded_and_completed_with_no_save_between(
    tmp_path: Path, audit: _Sel, _floor_monkeypatch
) -> None:
    from kiro_crew.dashboard.change_cards import CardStore

    seen: list[str] = []
    real_flush = CardStore.flush

    async def flush(self, *, strict: bool = False):
        for rec in self._cards.values():
            seen.append((rec["status"], bool(rec.get("inflight")), bool(rec.get("evidence"))))
        return await real_flush(self, strict=strict)

    _floor_monkeypatch.setattr(CardStore, "flush", flush)
    _seed()
    _allow("goal")
    state = _State(tmp_path)
    _status, body = _propose(state, GOAL_ASK)
    assert body["status"] == "applied"
    # Saved while pending or running, then applied: never an applying record whose
    # step is recorded but whose card is not complete.
    assert ("applying", False, True) not in seen
    assert seen[-1] == ("applied", False, True)


def test_a_lost_reply_to_a_goal_change_is_an_unknown_outcome(_floor_monkeypatch) -> None:
    _floor_monkeypatch.setattr(
        mcp_mate,
        "_post",
        lambda *_a, **_k: {"error": "read timed out", "transport_error": True},
    )
    _floor_monkeypatch.setattr(mcp_mate, "_strict_session_key", lambda: ("dashboard:x", ""))
    text = mcp_mate._call_tool("set_goal", {"long_term": "Ship it"})
    assert "outcome is unknown" in text and "No card was shown" not in text
    assert "goal_read" in text


@pytest.mark.parametrize("name", ["set_goal", "set_key_results"])
def test_an_owner_apply_that_failed_meanwhile_is_not_called_no_card(
    name: str, _floor_monkeypatch
) -> None:
    card = {
        "id": "c1",
        "status": "failed",
        "error": {"code": "duplicate_goal", "message": "another goal already says this"},
    }
    _floor_monkeypatch.setattr(mcp_mate, "_post", lambda *_a, **_k: card)
    _floor_monkeypatch.setattr(mcp_mate, "_strict_session_key", lambda: ("dashboard:x", ""))
    args = {"long_term": "Ship it"} if name == "set_goal" else {"items": []}
    text = mcp_mate._call_tool(name, args)
    assert "No card was shown" not in text
    assert "pressed Apply" in text and "another goal already says this" in text


def test_an_owner_apply_during_the_audit_write_keeps_the_card_theirs(
    tmp_path: Path, _floor_monkeypatch
) -> None:
    state = _State(tmp_path)
    rec = _Sel()

    def owner_applies_meanwhile(**kw: Any) -> None:
        if kw.get("critical"):
            # The owner's press lands while the first audit row is written.
            for card in state._change_card_store._cards.values():
                card["status"] = "applied"
        rec.rows.append(kw)

    rec.log_tool_invocation = owner_applies_meanwhile  # type: ignore[method-assign]
    _floor_monkeypatch.setattr("kiro_crew.sel.sel", lambda: rec)
    _seed()
    _allow("goal")
    _status, body = _propose(state, GOAL_ASK)
    assert "self_applied" not in body and body["status"] == "applied"
    # Nothing restored over the owner's card, and the Bot wrote nothing.
    assert _goal(member_goals.read_goals(_slug(ORDINARY), ORDINARY)) == OLD_GOAL
    declined = [r for r in rec.rows if r.get("outcome") == "self_apply_declined"]
    assert declined[0]["metadata"]["left_to_owner"] == "owner_acted"


def _fail_handback_write(monkeypatch, on_write=None) -> None:
    """The handback's own disk write fails (disk full); every other save works."""
    from kiro_crew.dashboard import change_cards as store_mod

    real_save, real_write = store_mod.CardStore.save_restored, store_mod._write_locked
    during = {"on": False}

    async def save_restored(self, rec, snapshot, mark):
        during["on"] = True
        try:
            return await real_save(self, rec, snapshot, mark)
        finally:
            during["on"] = False

    def write(path, payload):
        if during["on"]:
            if on_write is not None:
                on_write()
            raise OSError("disk full")
        return real_write(path, payload)

    monkeypatch.setattr(store_mod.CardStore, "save_restored", save_restored)
    monkeypatch.setattr(store_mod, "_write_locked", write)


def test_a_card_that_cannot_be_saved_back_is_reported_not_called_pending(
    tmp_path: Path, audit: _Sel, _floor_monkeypatch
) -> None:
    _fail_handback_write(_floor_monkeypatch)
    _floor_monkeypatch.setattr(sa, "_listed_now", lambda *_a: False)
    _seed()
    _allow("goal")
    state = _State(tmp_path)
    status, body = _propose(state, GOAL_ASK)
    assert (status, body["code"]) == (503, "card_not_returned")
    # In memory the card stays as disk holds it: never read as pending.
    (card,) = state._change_card_store._cards.values()
    assert card["status"] == "applying" and card["inflight"]
    assert _goal(member_goals.read_goals(_slug(ORDINARY), ORDINARY)) == OLD_GOAL


def test_a_self_applied_goal_asks_about_the_heartbeat_in_the_same_turn(
    tmp_path: Path, audit: _Sel, _floor_monkeypatch
) -> None:
    from kiro_crew.dashboard import goal_setup

    nudged: list[Any] = []
    _floor_monkeypatch.setattr(goal_setup, "schedule_nudge", lambda *a: nudged.append(a))
    _seed()
    _allow("goal")
    _status, body = _propose(_State(tmp_path), GOAL_ASK)
    assert body["self_applied"] is True
    assert body["next"] == sa.APPLIED_NEXT + sa.HEARTBEAT_ASK  # exact
    # No extra turn is queued: a chain of self-applied goal turns cannot start.
    assert nudged == []


def test_the_bot_hears_a_card_not_handed_back_was_shown(_floor_monkeypatch) -> None:
    _floor_monkeypatch.setattr(
        mcp_mate,
        "_post",
        lambda *_a, **_k: {"error": "could not hand it back.", "code": "card_not_returned"},
    )
    _floor_monkeypatch.setattr(mcp_mate, "_strict_session_key", lambda: ("dashboard:x", ""))
    text = mcp_mate._call_tool("set_goal", {"long_term": "Ship it"})
    assert "No card was shown" not in text and "do not propose it again" in text


def test_a_goal_the_bot_adds_stays_a_card(tmp_path: Path, audit: _Sel) -> None:
    # Undoing an added goal deletes it, which unlinks every milestone linked to it
    # since, so only new text for a goal the Bot already has skips the card.
    _seed()
    slug = _slug(ORDINARY)
    member_goals.set_goal(slug, ORDINARY, OLD_GOAL, by="user")
    _allow("goal")
    added = {"request": "goal", "params": {"long_term": "Ship the release notes"}}
    status, body = _propose(_State(tmp_path), added)
    assert status == 200, body
    assert body["status"] == "pending" and "self_applied" not in body
    assert [g["text"] for g in member_goals.read_goals(slug, ORDINARY)["goals"]] == [OLD_GOAL]
    assert not [r for r in audit.rows if r.get("tool_name") == sa.OP_SELF_APPLY]


def test_a_goal_asked_for_in_a_turn_the_owner_sent_stays_a_card(
    tmp_path: Path, audit: _Sel
) -> None:
    # "Create a goal" asks the Bot, in a turn the owner sent, for a goal to approve.
    _seed()
    _allow("goal")
    status, body = _propose(_State(tmp_path), GOAL_ASK, user_sent=True)
    assert status == 200, body
    assert body["status"] == "pending" and "self_applied" not in body
    assert _goal(member_goals.read_goals(_slug(ORDINARY), ORDINARY)) == OLD_GOAL
    assert not [r for r in audit.rows if r.get("tool_name") == sa.OP_SELF_APPLY]


def test_a_listed_goal_from_a_turn_that_is_not_a_check_in_stays_a_card(
    tmp_path: Path, audit: _Sel
) -> None:
    # A sub-agent's result, a goal-setup nudge or an app's wake also runs in the
    # Bot's own thread with nobody's message, but only its own check-in skips the card.
    _seed()
    _allow("goal", "key_results")
    status, body = _propose(_State(tmp_path), GOAL_ASK, checkin=False)
    assert status == 200, body
    assert body["status"] == "pending" and "self_applied" not in body
    assert _goal(member_goals.read_goals(_slug(ORDINARY), ORDINARY)) == OLD_GOAL
    assert not [r for r in audit.rows if r.get("tool_name") == sa.OP_SELF_APPLY]


@pytest.mark.parametrize("owner_turn", [False, True], ids=["check-in", "owner-turn"])
def test_a_listed_goal_from_a_steered_turn_stays_a_card(
    tmp_path: Path, audit: _Sel, owner_turn: bool
) -> None:
    # Text from someone else steered into a check-in, or into a turn the owner sent
    # (which then reads as one nobody sent, ``chat_delivery``): the card stays. A
    # channel's steer is refused before this route (``channel_caller``).
    _seed()
    _allow("goal")
    status, body = _propose(
        _State(tmp_path),
        GOAL_ASK,
        user_sent=False,
        checkin=not owner_turn,
        steered="_turn_foreign_steered",
    )
    assert status == 200, body
    assert body["status"] == "pending" and "self_applied" not in body
    assert _goal(member_goals.read_goals(_slug(ORDINARY), ORDINARY)) == OLD_GOAL
    assert not [r for r in audit.rows if r.get("tool_name") == sa.OP_SELF_APPLY]


def test_a_listed_goal_from_a_check_in_the_owner_steered_into_stays_a_card(
    tmp_path: Path, audit: _Sel
) -> None:
    # The owner's own text steered into the Heartbeat also ends "the Bot's own
    # check-in": the change it leads to is the owner's to approve on the card.
    _seed()
    _allow("goal")
    status, body = _propose(_State(tmp_path), GOAL_ASK, owner_steer=True)
    assert status == 200, body
    assert body["status"] == "pending" and "self_applied" not in body
    assert _goal(member_goals.read_goals(_slug(ORDINARY), ORDINARY)) == OLD_GOAL
    assert not [r for r in audit.rows if r.get("tool_name") == sa.OP_SELF_APPLY]


@pytest.mark.parametrize("request_name", ["goal", "key_results"])
def test_a_steer_landing_before_the_write_hands_the_card_back(
    tmp_path: Path, audit: _Sel, _floor_monkeypatch, request_name: str
) -> None:
    # The request's own check-in mark is read once, when the request arrives. A steer
    # that lands in the awaits before the write clears the slot's mark
    # (``chat_delivery``), and the check under the goal writer's lock reads it there.
    _seed()
    slug = _slug(ORDINARY)
    member_goals.set_goal(slug, ORDINARY, OLD_GOAL, by="user")
    gid = _gid(slug, ORDINARY)
    member_goals.set_key_results(slug, ORDINARY, [{"text": "Old", "target": "1"}])
    _allow(request_name)
    state = _State(tmp_path)
    calls: list[int] = []

    def steer_before_the_lock(*_a) -> bool:
        calls.append(1)
        if len(calls) == 1:
            # The owner's text is steered into the check-in after it sent the request.
            slot = state.get_slot(members_mod.DM_SLOT_KEY_PREFIX + slug)
            slot._turn_goal_checkin = False
        return True

    _floor_monkeypatch.setattr(sa, "_listed_now", steer_before_the_lock)
    if request_name == "goal":
        ask = {"request": "goal", "params": {"goal_id": gid, "long_term": "Ship the notes"}}
    else:
        ask = {
            "request": "key_results",
            "params": {"items": [{"text": "Demo runs", "target": "3/3", "goal_ids": [gid]}]},
        }
    status, body = _propose(state, ask)
    assert status == 200, body
    assert len(calls) == 2
    assert body["status"] == "pending" and "self_applied" not in body
    goals = member_goals.read_goals(slug, ORDINARY)
    assert _goal(goals) == OLD_GOAL
    assert [k["text"] for k in goals["key_results"]] == ["Old"]


def test_no_owner_press_acts_on_a_handback_that_is_not_saved(
    tmp_path: Path, audit: _Sel, _floor_monkeypatch
) -> None:
    from kiro_crew.dashboard.change_cards import CardError

    state = _State(tmp_path)
    refused: list[str] = []

    def decline() -> None:
        # The owner presses Decline while the handback is being written.
        store = state._change_card_store
        (rec,) = store._cards.values()
        try:
            store.cancel(rec, rec["revision"])
        except CardError as exc:
            refused.append(exc.code)

    _fail_handback_write(_floor_monkeypatch, on_write=decline)
    _floor_monkeypatch.setattr(sa, "_listed_now", lambda *_a: False)
    _seed()
    _allow("goal")
    status, body = _propose(state, GOAL_ASK)
    assert (status, body["code"]) == (503, "card_not_returned")
    assert refused == ["card_applying"]
    (card,) = state._change_card_store._cards.values()
    assert card["status"] == "applying" and card["inflight"]


def test_a_saved_goal_whose_check_ins_cannot_be_removed_is_still_saved(
    _floor_monkeypatch,
) -> None:
    from kiro_crew.dashboard.handlers import member_goals as goal_routes

    async def busy(*_a):
        raise TimeoutError("cron store busy")  # CronStoreBusy is an OSError

    _floor_monkeypatch.setattr(goal_routes, "_sync_reminder", busy)
    _floor_monkeypatch.setattr(goal_routes.member_goals, "has_goal", lambda _r: False)
    rec = {"goals": []}
    got = asyncio.run(
        goal_routes.locked_goal_write(object(), "s", "m", KiroCrewConfig(), lambda *_a: rec)
    )
    assert got is rec


def test_the_general_config_view_never_shows_the_grant() -> None:
    from kiro_crew.dashboard.handlers.core_config_view import _masked_config_dict

    _seed()
    _allow("goal")
    cfg = KiroCrewConfig.load()
    assert cfg.agents[ORDINARY].self_apply == ["goal"]
    # Teammates and pane relays read this view.
    assert "self_apply" not in _masked_config_dict(cfg)["agents"][ORDINARY]


def test_a_bot_cannot_remove_a_goal_and_undo_restores_removed_milestones_whole(
    tmp_path: Path, audit: _Sel, owner_browser
) -> None:
    _seed()
    slug = _slug(ORDINARY)
    member_goals.set_goal(slug, ORDINARY, "Ship", by="user")
    gid = _gid(slug, ORDINARY)
    member_goals.set_key_results(
        slug,
        ORDINARY,
        [
            {"text": "A", "target": "3", "current": "1", "goal_ids": [gid]},
            {"text": "B", "target": "2", "goal_ids": [gid]},
        ],
    )
    a, b = member_goals.read_goals(slug, ORDINARY)["key_results"]
    keep = ("text", "target", "goal_ids")
    member_goals.set_key_results(
        slug,
        ORDINARY,
        [{**{k: a[k] for k in keep}, "current": "2"}, {k: b[k] for k in keep}],
    )
    before = member_goals.read_goals(slug, ORDINARY)
    _allow("goal", "key_results")
    state = _State(tmp_path)
    # A goal is never removed this way: an empty goal text is refused.
    gone = {"request": "goal", "params": {"goal_id": gid, "long_term": ""}}
    status, body = _propose(state, gone)
    assert (status, body["code"]) == (400, "invalid_param")
    assert member_goals.read_goals(slug, ORDINARY)["goals"] == before["goals"]
    # Milestones can be removed; the owner's Undo puts each back whole: id, readings, links.
    ask = {"request": "key_results", "params": {"items": [{k: b[k] for k in keep}]}}
    status, body = _propose(state, ask)
    assert body["self_applied"] is True
    assert [k["text"] for k in member_goals.read_goals(slug, ORDINARY)["key_results"]] == ["B"]
    assert _run_plan(state, body["id"], "undo") == [200]
    assert member_goals.read_goals(slug, ORDINARY)["key_results"] == before["key_results"]


def test_an_owner_edit_of_only_a_hidden_part_under_the_goal_lock_keeps_the_card(
    tmp_path: Path, audit: _Sel, _floor_monkeypatch
) -> None:
    from kiro_crew.dashboard.handlers import change_cards_goal_guard
    from kiro_crew.testing.synthetic_credentials import github_classic

    _seed()
    slug = _slug(ORDINARY)
    shown_before = "Rotate " + github_classic(seed=1)
    owner_edit = "Rotate " + github_classic(seed=2)
    assert member_goals.scrub_text(shown_before) == member_goals.scrub_text(owner_edit)
    member_goals.set_goal(slug, ORDINARY, shown_before, by="user")
    gid = _gid(slug, ORDINARY)
    _allow("goal")
    calls: list[int] = []
    real_check = change_cards_goal_guard.refuse_changed_since_preview

    def edit_under_lock(*a, **kw) -> None:
        calls.append(1)
        if len(calls) == 1:
            # The owner saves a new hidden part between the preview check and the write.
            member_goals.set_goal(slug, ORDINARY, owner_edit, by="user", goal_id=gid)
        real_check(*a, **kw)

    _floor_monkeypatch.setattr(
        change_cards_goal_guard, "refuse_changed_since_preview", edit_under_lock
    )
    state = _State(tmp_path)
    ask = {"request": "goal", "params": {"goal_id": gid, "long_term": "Ship the release notes"}}
    _status, body = _propose(state, ask)
    assert calls == [1]
    assert body["status"] == "pending"
    assert _goal(member_goals.read_goals(slug, ORDINARY)) == owner_edit


def test_an_owner_edit_of_only_a_hidden_part_of_a_milestone_keeps_the_card(
    tmp_path: Path, audit: _Sel, _floor_monkeypatch
) -> None:
    from kiro_crew.dashboard.handlers import change_cards_goal_guard
    from kiro_crew.testing.synthetic_credentials import github_classic

    _seed()
    slug = _slug(ORDINARY)
    member_goals.set_goal(slug, ORDINARY, "Ship", by="user")
    gid = _gid(slug, ORDINARY)
    first = "Rotate " + github_classic(seed=1)
    owner_edit = "Rotate " + github_classic(seed=2)
    member_goals.set_key_results(
        slug, ORDINARY, [{"text": first, "target": "1", "goal_ids": [gid]}]
    )
    _allow("key_results")
    calls: list[int] = []
    real_check = change_cards_goal_guard.refuse_changed_since_preview

    def edit_under_lock(*a, **kw) -> None:
        calls.append(1)
        if len(calls) == 1:
            (kr,) = member_goals.read_goals(slug, ORDINARY)["key_results"]
            member_goals.set_key_results(
                slug,
                ORDINARY,
                [{"id": kr["id"], "text": owner_edit, "target": "1", "goal_ids": [gid]}],
            )
        real_check(*a, **kw)

    _floor_monkeypatch.setattr(
        change_cards_goal_guard, "refuse_changed_since_preview", edit_under_lock
    )
    state = _State(tmp_path)
    ask = {
        "request": "key_results",
        "params": {"items": [{"text": "Ship notes", "target": "1", "goal_ids": [gid]}]},
    }
    _status, body = _propose(state, ask)
    assert calls == [1]
    assert body["status"] == "pending"
    assert [k["text"] for k in member_goals.read_goals(slug, ORDINARY)["key_results"]] == [
        owner_edit
    ]


def test_an_owner_edit_saved_just_after_a_self_applied_goal_is_not_undone(
    tmp_path: Path, audit: _Sel, _floor_monkeypatch, owner_browser
) -> None:
    from kiro_crew.dashboard.handlers import member_goals as goal_routes
    from kiro_crew.testing.synthetic_credentials import github_classic

    _seed()
    slug = _slug(ORDINARY)
    owner_edit = "Rotate " + github_classic(seed=2)
    # The Bot writes the text an owner page shows for the owner's later edit.
    made = member_goals.scrub_text(owner_edit)
    real_write = goal_routes.locked_goal_write

    async def owner_saves_after_the_lock(state, s, m, cfg, fn):
        rec = await real_write(state, s, m, cfg, fn)
        # The owner saves a new hidden part once the lock is free, before completion.
        member_goals.set_goal(s, m, owner_edit, by="user", goal_id=_gid(s, m))
        return rec

    _floor_monkeypatch.setattr(goal_routes, "locked_goal_write", owner_saves_after_the_lock)
    _allow("goal")
    state = _State(tmp_path)
    member_goals.set_goal(slug, ORDINARY, OLD_GOAL, by="user")
    ask = {"request": "goal", "params": {"goal_id": _gid(slug, ORDINARY), "long_term": made}}
    _status, body = _propose(state, ask)
    assert body.get("self_applied") is True, body
    _floor_monkeypatch.setattr(goal_routes, "locked_goal_write", real_write)
    assert _run_plan(state, body["id"], "undo") == [409]
    assert _goal(member_goals.read_goals(slug, ORDINARY)) == owner_edit


def test_an_owner_edit_saved_just_after_a_self_applied_milestone_is_not_undone(
    tmp_path: Path, audit: _Sel, _floor_monkeypatch, owner_browser
) -> None:
    from kiro_crew.dashboard.handlers import member_goals as goal_routes
    from kiro_crew.testing.synthetic_credentials import github_classic

    _seed()
    slug = _slug(ORDINARY)
    member_goals.set_goal(slug, ORDINARY, "Ship", by="user")
    gid = _gid(slug, ORDINARY)
    owner_edit = "Rotate " + github_classic(seed=2)
    made = member_goals.scrub_text(owner_edit)
    real_write = goal_routes.locked_goal_write

    async def owner_saves_after_the_lock(state, s, m, cfg, fn):
        rec = await real_write(state, s, m, cfg, fn)
        (kr,) = member_goals.read_goals(s, m)["key_results"]
        member_goals.set_key_results(
            s, m, [{"id": kr["id"], "text": owner_edit, "target": "1", "goal_ids": [gid]}]
        )
        return rec

    _floor_monkeypatch.setattr(goal_routes, "locked_goal_write", owner_saves_after_the_lock)
    _allow("key_results")
    state = _State(tmp_path)
    ask = {
        "request": "key_results",
        "params": {"items": [{"text": made, "target": "1", "goal_ids": [gid]}]},
    }
    _status, body = _propose(state, ask)
    assert body.get("self_applied") is True, body
    _floor_monkeypatch.setattr(goal_routes, "locked_goal_write", real_write)
    assert _run_plan(state, body["id"], "undo") == [409]
    assert [k["text"] for k in member_goals.read_goals(slug, ORDINARY)["key_results"]] == [
        owner_edit
    ]


@pytest.mark.parametrize("request_name", ["goal", "key_results"])
def test_a_goal_record_unreadable_under_the_lock_hands_the_card_back(
    tmp_path: Path, audit: _Sel, _floor_monkeypatch, request_name: str
) -> None:
    from kiro_crew import change_card_catalog as catalog
    from kiro_crew.dashboard import change_cards as cards
    from kiro_crew.dashboard.handlers import change_cards_goal_guard

    real_state = cards._goal_state
    real_check = change_cards_goal_guard.refuse_changed_since_preview
    locked: list[bool] = []

    def check_under_lock(*a, **kw):
        locked.append(True)
        return real_check(*a, **kw)

    def unreadable(*a):
        if locked:
            raise catalog.CardCatalogError("goals_unreadable", "the goal record cannot be read")
        return real_state(*a)

    _seed()
    slug = _slug(ORDINARY)
    member_goals.set_goal(slug, ORDINARY, "Ship", by="user")
    gid = _gid(slug, ORDINARY)
    _allow(request_name)
    # Only the read under the goal writer's lock fails; the earlier preview check works.
    _floor_monkeypatch.setattr(cards, "_goal_state", unreadable)
    _floor_monkeypatch.setattr(
        change_cards_goal_guard, "refuse_changed_since_preview", check_under_lock
    )
    state = _State(tmp_path)
    ask = (
        {"request": "goal", "params": {"goal_id": gid, "long_term": "Ship the release notes"}}
        if request_name == "goal"
        else {
            "request": "key_results",
            "params": {"items": [{"text": "Notes out", "target": "1", "goal_ids": [gid]}]},
        }
    )
    _status, body = _propose(state, ask)
    assert locked and body["status"] == "pending", body
    rec = member_goals.read_goals(slug, ORDINARY)
    assert [g["text"] for g in rec["goals"]] == ["Ship"] and rec["key_results"] == []


@pytest.mark.parametrize("tight", [True, False], ids=["would-prune", "fits"])
def test_the_undo_of_a_self_applied_card_never_drops_old_readings(
    tmp_path: Path, audit: _Sel, monkeypatch: pytest.MonkeyPatch, tight: bool
) -> None:
    # The Bot drops a milestone, then records readings on the one it kept. Undo puts
    # the dropped one back with its readings; if that does not fit, the size fit
    # would drop the oldest readings nobody chose to lose, so the Undo is refused.
    _seed()
    _allow("key_results")
    slug = _slug(ORDINARY)
    member_goals.set_goal(slug, ORDINARY, OLD_GOAL, by="user")
    gid = _gid(slug, ORDINARY)
    member_goals.set_key_results(
        slug,
        ORDINARY,
        [
            {"text": "Old", "target": "9", "goal_ids": [gid]},
            {"text": "Gone", "target": "9", "goal_ids": [gid]},
        ],
    )
    by_text = {k["text"]: k["id"] for k in member_goals.read_goals(slug, ORDINARY)["key_results"]}
    for n in range(12):
        member_goals.record_key_result(slug, ORDINARY, by_text["Gone"], str(n))
    state = _State(tmp_path)
    items = [{"text": "Old", "target": "9", "goal_ids": [gid]}]
    status, body = _propose(state, {"request": "key_results", "params": {"items": items}})
    assert status == 200 and body["self_applied"] is True, body
    for n in range(12):
        member_goals.record_key_result(slug, ORDINARY, by_text["Old"], str(n))
    if tight:
        now = member_goals._normalize(member_goals._read_raw(slug))
        size = len(member_goals._payload(slug, ORDINARY, now).encode("utf-8"))
        monkeypatch.setattr(member_goals, "_RECORD_MAX_BYTES", size + 8)
    statuses = _run_plan(state, body["id"], "undo")
    krs = {k["text"]: k for k in member_goals.read_goals(slug, ORDINARY)["key_results"]}
    assert [r["value"] for r in krs["Old"]["readings"]] == [str(n) for n in range(12)]
    if tight:
        assert statuses[-1] == 413 and sorted(krs) == ["Old"]
    else:
        assert statuses == [200] and sorted(krs) == ["Gone", "Old"]
        assert len(krs["Gone"]["readings"]) == 12


@pytest.mark.parametrize("read", [True, False], ids=["with-reading", "no-reading"])
def test_the_undo_of_a_self_applied_card_keeps_a_new_milestone_that_has_readings(
    tmp_path: Path, audit: _Sel, read: bool
) -> None:
    # The Bot adds a milestone, then records a reading on it. Undo would delete the
    # milestone and that reading with it, so the Undo is refused and both stay.
    _seed()
    _allow("key_results")
    slug = _slug(ORDINARY)
    member_goals.set_goal(slug, ORDINARY, OLD_GOAL, by="user")
    gid = _gid(slug, ORDINARY)
    member_goals.set_key_results(
        slug, ORDINARY, [{"text": "Old", "target": "9", "goal_ids": [gid]}]
    )
    state = _State(tmp_path)
    items = [
        {"text": "Old", "target": "9", "goal_ids": [gid]},
        {"text": "New", "target": "3", "goal_ids": [gid]},
    ]
    status, body = _propose(state, {"request": "key_results", "params": {"items": items}})
    assert status == 200 and body["self_applied"] is True, body
    by_text = {k["text"]: k["id"] for k in member_goals.read_goals(slug, ORDINARY)["key_results"]}
    if read:
        member_goals.record_key_result(slug, ORDINARY, by_text["New"], "1")
    statuses = _run_plan(state, body["id"], "undo")
    krs = {k["text"]: k for k in member_goals.read_goals(slug, ORDINARY)["key_results"]}
    if read:
        assert statuses[-1] == 409 and sorted(krs) == ["New", "Old"]
        assert [r["value"] for r in krs["New"]["readings"]] == ["1"]
    else:
        assert statuses == [200] and sorted(krs) == ["Old"]


@pytest.mark.parametrize("full", [True, False], ids=["store-full", "room"])
def test_a_listed_change_waits_when_its_card_would_not_fit_the_store(
    tmp_path: Path, audit: _Sel, monkeypatch: pytest.MonkeyPatch, full: bool
) -> None:
    # The completed card carries its after state and Undo plan; a store saved past
    # what the gateway reads back would lose every card, so the change waits.
    from kiro_crew.dashboard.handlers import member_self_apply

    _seed()
    _allow("goal")
    if full:
        monkeypatch.setattr(member_self_apply, "_store_cap", lambda: 1)
    status, body = _propose(_State(tmp_path), GOAL_ASK)
    assert status == 200, body
    rec = member_goals.read_goals(_slug(ORDINARY), ORDINARY)
    if full:
        assert body["status"] == "pending" and "self_applied" not in body
        assert _goal(rec) == OLD_GOAL
    else:
        assert body["self_applied"] is True and _goal(rec) != OLD_GOAL


def test_the_card_store_is_never_written_past_what_it_reads_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard import change_cards

    path = tmp_path / "cards.json"
    monkeypatch.setattr(change_cards, "STORE_FILE_MAX", 8)
    change_cards._write_locked(path, "12345678")
    with pytest.raises(OSError):
        change_cards._write_locked(path, "123456789")
    assert change_cards._read_store(path) == "12345678"
