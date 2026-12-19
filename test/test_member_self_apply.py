"""A Bot's own goal and milestones applied without a card, when its owner lists them.

``agents.<name>.self_apply`` (``dashboard.handlers.member_self_apply``):

* empty, the default, proposes the card exactly as before and writes nothing;
* a listed request is applied for the Bot's own thread: one critical audit row
  first, the write through the owner's goal writer, the card stored ``applied``
  with ``self_applied`` and the Undo the owner presses in the chat;
* an audit row that cannot be written, a policy that turns it off or a refused
  write leaves the card for the owner;
* only the machine owner's own session reads or sets the list: an App token, an
  agent's internal call and a teammate cannot, and no card or ``kirocrew-mate``
  request names it.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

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
from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache
from kiro_crew.config.sections_agent_fields import SELF_APPLY_REQUESTS, clean_self_apply
from kiro_crew.dashboard.handlers import member_self as self_routes
from kiro_crew.dashboard.handlers import member_self_apply as sa

GOAL_ASK = {"request": "goal", "params": {"long_term": "Ship the release notes"}}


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


def _propose(state: _State, ask: dict[str, Any], *, user_sent: bool = False) -> tuple[int, dict]:
    slot = _thread(state, ORDINARY, user_sent=user_sent)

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
    assert _goal(member_goals.read_goals(_slug(ORDINARY), ORDINARY)) == ""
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
            "params": {"member": ORDINARY, "long_term": "Ship the release notes"},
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
    assert _goal(member_goals.read_goals(slug, ORDINARY)) == ""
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


def test_the_bot_hears_the_change_is_made(tmp_path: Path, audit: _Sel, _floor_monkeypatch) -> None:
    _seed()
    _allow("goal")
    state = _State(tmp_path)
    slot = _thread(state, ORDINARY, user_sent=False)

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
    out = json.loads(mcp_mate._call_tool("set_goal", {"long_term": "Ship it"}))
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
    assert _goal(member_goals.read_goals(_slug(ORDINARY), ORDINARY)) == ""


def test_a_policy_that_turns_it_off_leaves_the_card(
    tmp_path: Path, audit: _Sel, _floor_monkeypatch
) -> None:
    _seed()
    _allow("goal")
    _floor_monkeypatch.setattr(sa, "policy_permits", lambda *_a: False)
    state = _State(tmp_path)
    _status, body = _propose(state, GOAL_ASK)
    assert body["status"] == "pending"
    assert _goal(member_goals.read_goals(_slug(ORDINARY), ORDINARY)) == ""


def test_the_policy_row_is_on_unless_a_policy_names_it() -> None:
    from kiro_crew.platform.governance_parts.catalog import SCOPE_CATALOG

    assert SCOPE_CATALOG[sa.POLICY_SCOPE].capability_default is True
    assert sa.policy_permits() is True


def test_a_policy_answer_is_a_governance_row(_floor_monkeypatch) -> None:
    rows: list[dict[str, Any]] = []

    class _Log:
        def log_governance_decision(self, **kw: Any) -> None:
            rows.append(kw)

    _floor_monkeypatch.setattr("kiro_crew.sel.sel", lambda: _Log())
    assert sa.policy_permits("dashboard:x", ORDINARY) is True
    assert [(r["tool_name"], r["scope"], r["outcome"]) for r in rows] == [
        (sa.OP_SELF_APPLY, sa.POLICY_SCOPE, "allowed")
    ]


def test_a_non_utf8_local_overlay_refuses_the_change(audit: _Sel) -> None:
    from kiro_crew.config.loader_locations import config_local_path

    _seed()
    config_local_path().write_bytes(b"\xff\xfe{")
    _invalidate_config_cache()
    status, body = _set("owner", {"member": ORDINARY, "self_apply": ["goal"]})
    assert (status, body["code"]) == (409, "set_in_local_config")


def test_a_refused_write_leaves_the_card_pending(
    tmp_path: Path, audit: _Sel, _floor_monkeypatch
) -> None:
    _seed()
    _allow("goal")

    def refused(*_a: Any, **_kw: Any) -> Any:
        raise member_goals.GoalError("changed_meanwhile", "the goals were changed")

    _floor_monkeypatch.setattr(member_goals, "set_goal", refused)
    state = _State(tmp_path)
    _status, body = _propose(state, GOAL_ASK)
    assert body["status"] == "pending"
    assert state._change_card_store.get(body["id"])["status"] == "pending"
    declined = [r for r in audit.rows if r.get("outcome") == "self_apply_declined"]
    assert declined and declined[0]["metadata"]["left_to_owner"] == "changed_meanwhile"


# ── who sets it ──

SELF_APPLY_ROUTES = [
    ("GET", "/api/members/{slug}/self-apply", sa.api_member_self_apply_get),
    ("PUT", "/api/members/{slug}/self-apply", sa.api_member_self_apply_put),
]


def _set(auth: str, body: dict[str, Any], method: str = "PUT") -> tuple[int, dict]:
    slug = _slug(ORDINARY)
    path = f"/api/members/{slug}/self-apply"

    async def go(c):
        headers = {"X-Test-Auth": auth}
        if auth == "internal":
            headers["X-Session-Key"] = "dashboard:x"
        if method == "GET":
            r = await c.request("GET", path, params={"member": ORDINARY}, headers=headers)
        else:
            r = await c.request("PUT", path, json=body, headers=headers)
        return r.status, await r.json()

    return run_guide_app(go, FakeState(), extra_routes=SELF_APPLY_ROUTES)


def test_the_owner_sets_and_reads_the_list(audit: _Sel) -> None:
    _seed()
    status, body = _set("owner", {"member": ORDINARY, "self_apply": ["key_results", "goal"]})
    assert status == 200, body
    assert body["self_apply"] == ["goal", "key_results"]
    assert KiroCrewConfig.load().agents[ORDINARY].self_apply == ["goal", "key_results"]
    audit.rows.clear()
    status, body = _set("owner", {}, method="GET")
    assert (status, body["self_apply"]) == (200, ["goal", "key_results"])
    # The read is logged, without the list it returned.
    (read,) = [r for r in audit.rows if r.get("operation") == "members.self_apply.read"]
    assert read["outcome"] == "ok" and "goal" not in read["resources"]
    status, body = _set("owner", {"member": ORDINARY, "self_apply": []})
    assert (status, body["self_apply"]) == (200, [])
    _invalidate_config_cache()
    assert KiroCrewConfig.load().agents[ORDINARY].self_apply == []


@pytest.mark.parametrize(
    "value", [["goal", "approval_mode"], ["model"], ["capabilities"], "goal", None, [1]]
)
def test_the_owner_cannot_list_anything_else(value: Any, audit: _Sel) -> None:
    _seed()
    status, body = _set("owner", {"member": ORDINARY, "self_apply": value})
    assert (status, body["code"]) == (400, "invalid_self_apply")
    assert KiroCrewConfig.load().agents[ORDINARY].self_apply == []


@pytest.mark.parametrize("method", ["GET", "PUT"])
def test_an_app_token_cannot_read_or_write_it(method: str, audit: _Sel) -> None:
    _seed()
    status, _ = _set("app", {"member": ORDINARY, "self_apply": ["goal"]}, method=method)
    assert status == 404
    assert KiroCrewConfig.load().agents[ORDINARY].self_apply == []


@pytest.mark.parametrize("method", ["GET", "PUT"])
def test_a_bots_internal_call_cannot_read_or_write_it(method: str, audit: _Sel) -> None:
    _seed()
    status, body = _set("internal", {"member": ORDINARY, "self_apply": ["goal"]}, method=method)
    assert (status, body["code"]) == (403, "owner_only")
    assert KiroCrewConfig.load().agents[ORDINARY].self_apply == []


def test_a_teammate_cannot_write_it(audit: _Sel, _floor_monkeypatch) -> None:
    # A Shared Crew teammate passes the ordinary owner gate, not the host owner's.
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda request: True,
    )
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_host_owner_dashboard_request",
        lambda request: False,
    )
    _seed()
    status, body = _set("owner", {"member": ORDINARY, "self_apply": ["goal"]})
    assert (status, body["code"]) == (403, "owner_only")
    assert KiroCrewConfig.load().agents[ORDINARY].self_apply == []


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
    assert _goal(member_goals.read_goals(_slug(ORDINARY), ORDINARY)) == ""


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
    assert _goal(member_goals.read_goals(_slug(ORDINARY), ORDINARY)) == ""
    declined = [r for r in audit.rows if r.get("outcome") == "self_apply_declined"]
    assert [r["metadata"]["left_to_owner"] for r in declined] == ["not_allowed_now"]


def test_an_unreadable_config_file_is_no_permission() -> None:
    _seed()
    _allow("goal")
    cfg = KiroCrewConfig.load()
    assert sa.listed(cfg, ORDINARY, "goal") is True
    cfg._overlay_unreadable = True
    assert sa.listed(cfg, ORDINARY, "goal") is False


def test_a_change_the_local_overlay_would_hide_is_refused_and_not_written(audit: _Sel) -> None:
    from kiro_crew.config.loader_locations import config_local_path

    _seed()
    config_local_path().write_text(json.dumps({"agents": {ORDINARY: {"self_apply": []}}}))
    _invalidate_config_cache()
    status, body = _set("owner", {"member": ORDINARY, "self_apply": ["goal"]})
    assert (status, body["code"]) == (409, "set_in_local_config")
    from kiro_crew.config.loader import config_path

    stored = json.loads(config_path().read_text())["agents"][ORDINARY]
    assert stored.get("self_apply", []) == []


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
    assert _goal(member_goals.read_goals(_slug(ORDINARY), ORDINARY)) == ""


def test_every_policy_read_names_the_bots_own_session(
    tmp_path: Path, audit: _Sel, _floor_monkeypatch
) -> None:
    seen: list[tuple[str, str]] = []

    def record(session_key: str = "", agent: str = "") -> bool:
        seen.append((session_key, agent))
        return True

    _floor_monkeypatch.setattr(sa, "policy_permits", record)
    _seed()
    _allow("goal")
    state = _State(tmp_path)
    _status, body = _propose(state, GOAL_ASK)
    assert body["self_applied"] is True
    # Before the card, before the write, and under the goal lock: one caller.
    assert len(seen) == 3 and len(set(seen)) == 1 and seen[0][0].startswith("dashboard:")


# ── owner actions meanwhile ──


def test_a_blank_local_overlay_refuses_the_change(audit: _Sel) -> None:
    from kiro_crew.config.loader_locations import config_local_path

    _seed()
    config_local_path().write_text("")
    _invalidate_config_cache()
    status, body = _set("owner", {"member": ORDINARY, "self_apply": ["goal"]})
    assert (status, body["code"]) == (409, "set_in_local_config")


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
    assert _goal(member_goals.read_goals(_slug(ORDINARY), ORDINARY)) == ""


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


def test_the_owner_s_save_waits_for_the_bot_s_goal_lock(audit: _Sel, _floor_monkeypatch) -> None:
    from kiro_crew.dashboard.handlers import member_goals as goal_routes

    taken: list[str] = []
    real = goal_routes._schedule_lock

    def watched(slug: str):
        taken.append(slug)
        return real(slug)

    _floor_monkeypatch.setattr(goal_routes, "_schedule_lock", watched)
    _seed()
    status, body = _set("owner", {"member": ORDINARY, "self_apply": ["goal"]})
    assert (status, body["self_apply"]) == (200, ["goal"])
    assert taken == [_slug(ORDINARY)]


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
    assert _goal(member_goals.read_goals(_slug(ORDINARY), ORDINARY)) == ""
    declined = [r for r in rec.rows if r.get("outcome") == "self_apply_declined"]
    assert declined[0]["metadata"]["left_to_owner"] == "owner_acted"


def _fail_handback_write(monkeypatch, on_write=None) -> None:
    """The handback's own disk write fails (disk full); every other save works."""
    from kiro_crew.dashboard import change_cards as store_mod

    real_save, real_write = store_mod.CardStore.save_restored, store_mod._write_locked
    during = {"on": False}

    async def save_restored(self, rec, snapshot):
        during["on"] = True
        try:
            return await real_save(self, rec, snapshot)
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
    assert _goal(member_goals.read_goals(_slug(ORDINARY), ORDINARY)) == ""


def test_a_bot_made_again_under_the_same_name_gets_nothing(audit: _Sel, _floor_monkeypatch) -> None:
    from kiro_crew.dashboard.handlers import member_goals as goal_routes

    real = goal_routes._schedule_lock

    def replaced_meanwhile(slug: str):
        # While the PUT waits for the lock, the Bot is deleted and made again.
        cfg = KiroCrewConfig.load()
        cfg.agents[ORDINARY].member_id = "m-replacement"
        cfg.save()
        _invalidate_config_cache()
        return real(slug)

    _floor_monkeypatch.setattr(goal_routes, "_schedule_lock", replaced_meanwhile)
    _seed()
    cfg = KiroCrewConfig.load()
    cfg.agents[ORDINARY].member_id = "m-original"
    cfg.save()
    _invalidate_config_cache()
    status, body = _set("owner", {"member": ORDINARY, "self_apply": ["goal"]})
    assert (status, body["code"]) == (409, "member_changed")
    _invalidate_config_cache()
    assert KiroCrewConfig.load().agents[ORDINARY].self_apply == []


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


def test_a_goal_asked_for_in_a_turn_the_owner_sent_stays_a_card(
    tmp_path: Path, audit: _Sel
) -> None:
    # "Create a goal" asks the Bot, in a turn the owner sent, for a goal to approve.
    _seed()
    _allow("goal")
    status, body = _propose(_State(tmp_path), GOAL_ASK, user_sent=True)
    assert status == 200, body
    assert body["status"] == "pending" and "self_applied" not in body
    assert _goal(member_goals.read_goals(_slug(ORDINARY), ORDINARY)) == ""
    assert not [r for r in audit.rows if r.get("tool_name") == sa.OP_SELF_APPLY]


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
    # Teammates and pane relays read this view; the owner-only route is its one read.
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

    def edit_under_lock(*_a) -> bool:
        calls.append(1)
        if len(calls) == 2:
            # The owner saves a new hidden part between the preview check and the write.
            member_goals.set_goal(slug, ORDINARY, owner_edit, by="user", goal_id=gid)
        return True

    _floor_monkeypatch.setattr(sa, "_listed_now", edit_under_lock)
    state = _State(tmp_path)
    ask = {"request": "goal", "params": {"goal_id": gid, "long_term": "Ship the release notes"}}
    _status, body = _propose(state, ask)
    assert len(calls) == 2
    assert body["status"] == "pending"
    assert _goal(member_goals.read_goals(slug, ORDINARY)) == owner_edit


def test_an_owner_edit_of_only_a_hidden_part_of_a_milestone_keeps_the_card(
    tmp_path: Path, audit: _Sel, _floor_monkeypatch
) -> None:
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

    def edit_under_lock(*_a) -> bool:
        calls.append(1)
        if len(calls) == 2:
            (kr,) = member_goals.read_goals(slug, ORDINARY)["key_results"]
            member_goals.set_key_results(
                slug,
                ORDINARY,
                [{"id": kr["id"], "text": owner_edit, "target": "1", "goal_ids": [gid]}],
            )
        return True

    _floor_monkeypatch.setattr(sa, "_listed_now", edit_under_lock)
    state = _State(tmp_path)
    ask = {
        "request": "key_results",
        "params": {"items": [{"text": "Ship notes", "target": "1", "goal_ids": [gid]}]},
    }
    _status, body = _propose(state, ask)
    assert len(calls) == 2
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
    _status, body = _propose(state, {"request": "goal", "params": {"long_term": made}})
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

    real_state, real_allowed = cards._goal_state, sa._still_allowed
    locked: list[bool] = []

    def allowed_under_lock(*a):
        locked.append(True)
        return real_allowed(*a)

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
    _floor_monkeypatch.setattr(sa, "_still_allowed", allowed_under_lock)
    state = _State(tmp_path)
    ask = (
        {"request": "goal", "params": {"long_term": "Ship the release notes"}}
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
