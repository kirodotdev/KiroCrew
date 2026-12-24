"""A policy's minimum deny-rule stop (``deny_rule_min_stop``): load, fold, read, write.

The policy names a built-in rule id, or ``*`` for every rule, and the lowest stop
a rule that is on may sit at. ``security/deny_scope.py`` raises each rule's stop
to it, past the Trust an ordinary rule's own stop ends at; ``dashboard/handlers/deny_scope_route.py`` refuses a lower stop and raises
Set all rules to it. Every file write lands under ``tmp_path``.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from kiro_crew.dashboard.handlers.deny_scope_route import api_denied_commands_scope
from kiro_crew.dashboard.handlers.security import (
    api_denied_commands_list,
    build_denied_commands_snapshot,
)
from kiro_crew.platform import context as platform_context
from kiro_crew.platform import governance
from kiro_crew.platform.context import PlatformCompositionError
from kiro_crew.platform.governance_parts.parsing import DENY_RULE_MIN_STOPS
from kiro_crew.platform.governance_parts.tiers import _intersect_ceilings
from kiro_crew.security import BUILTIN_DENIED_RULES, deny_scope

_CHMOD = "local-destructive-chmod-777"
_RESET = "local-destructive-git-reset-hard"
#: Held for a person: its stop is YOLO whatever the file and the policy say.
_MKFS = "local-destructive-mkfs"
_BOOT = {"fail_closed": True}


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    return tmp_path


@pytest.fixture(autouse=True)
def _quiet_sel():
    with patch("kiro_crew.dashboard.handlers.security._sel") as m:
        m.return_value = MagicMock()
        yield


def _policy(monkeypatch: pytest.MonkeyPatch, mins: dict) -> None:
    ceiling = governance.parse_policy({"version": 1, "boot": _BOOT, "deny_rule_min_stop": mins})
    monkeypatch.setattr(
        platform_context, "current_context", lambda: SimpleNamespace(governance=ceiling)
    )


def _seed(home: Path, state: dict) -> None:
    (home / "denied_commands.json").write_text(json.dumps(state), encoding="utf-8")


def _read(home: Path) -> dict:
    return json.loads((home / "denied_commands.json").read_text(encoding="utf-8"))


def _row(snap: dict, rid: str) -> dict:
    return next(r for r in snap["builtins"] + snap["user_added"] if r["id"] == rid)


def _client() -> TestClient:
    app = web.Application()
    app.router.add_get("/api/security/denied-commands", api_denied_commands_list)
    app.router.add_patch("/api/security/denied-commands/scope", api_denied_commands_scope)
    return TestClient(TestServer(as_owner(app)))


# ── load ──


def test_the_stops_are_the_deny_scope_ladder_without_off():
    assert DENY_RULE_MIN_STOPS == deny_scope.STOPS[1:]


def test_a_policy_minimum_loads_by_rule_id_and_for_every_rule():
    ceiling = governance.parse_policy(
        {"version": 1, "boot": _BOOT, "deny_rule_min_stop": {"*": "trust", _CHMOD: "yolo"}}
    )
    assert ceiling.deny_rule_min_stop == {"*": "trust", _CHMOD: "yolo"}
    assert governance.parse_policy({"version": 1, "boot": _BOOT}).deny_rule_min_stop == {}


@pytest.mark.parametrize(
    "raw",
    [
        {"no-such-rule": "yolo"},
        {_CHMOD: "off"},
        {_CHMOD: "everywhere"},
        {"*": 3},
        ["*"],
        "yolo",
        None,
    ],
)
def test_an_unknown_rule_or_stop_is_refused_at_load(raw):
    with pytest.raises(PlatformCompositionError):
        governance.parse_policy({"version": 1, "boot": _BOOT, "deny_rule_min_stop": raw})


def test_a_profile_may_not_set_it():
    with pytest.raises(PlatformCompositionError):
        governance.parse_profile({"name": "p", "deny_rule_min_stop": {"*": "yolo"}})


def test_two_tiers_fold_each_rule_to_the_higher_stop():
    authority = governance.parse_policy(
        {
            "version": 1,
            "boot": _BOOT,
            "deny_rule_min_stop": {"*": "trust", _CHMOD: "approve_for_me"},
        }
    )
    lower = governance.parse_policy(
        {
            "version": 1,
            "boot": _BOOT,
            "deny_rule_min_stop": {"*": "normal", _CHMOD: "yolo", _MKFS: "trust"},
        }
    )
    folded = _intersect_ceilings(authority, lower)
    assert folded.deny_rule_min_stop == {"*": "trust", _CHMOD: "yolo", _MKFS: "trust"}


# ── read ──


def test_a_custom_rule_the_minimum_raises_through_a_built_in_shows_that_stop(home, monkeypatch):
    """One pattern, two rules: the gate reads the stricter stop, and so does the slider."""
    _policy(monkeypatch, {_CHMOD: "yolo"})
    pattern = next(r.pattern for r in BUILTIN_DENIED_RULES if r.id == _CHMOD)
    custom = {"id": "user-1", "pattern": pattern, "enabled": True}
    _seed(home, {"enabled_ids": [_CHMOD], "user_added": [custom]})
    row = _row(build_denied_commands_snapshot(), "user-1")
    assert (row["scope"], row["scope_max"]) == ("yolo", "yolo")
    _seed(home, {"enabled_ids": [], "user_added": [custom]})
    row = _row(build_denied_commands_snapshot(), "user-1")
    assert (row["scope"], row["scope_max"]) == ("trust", "trust")


def test_the_minimum_raises_a_rule_that_is_on_and_leaves_one_that_is_off(home, monkeypatch):
    _policy(monkeypatch, {"*": "approve_for_me", _CHMOD: "yolo"})
    state = {
        "enabled_ids": [_CHMOD, _RESET, _MKFS],
        "scope": {_CHMOD: "normal", _RESET: "normal", _MKFS: "normal", "user-1": "trust"},
        "user_added": [{"id": "user-1", "pattern": "frob.*", "enabled": True}],
    }
    # Only a policy holds an ordinary rule at YOLO.
    assert deny_scope.stop_in_state(state, _CHMOD) == "yolo"
    assert deny_scope.stop_in_state(state, _RESET) == "approve_for_me"
    # A minimum below a held rule's own stop does not lower it.
    assert deny_scope.stop_in_state(state, _MKFS) == "yolo"
    # A stop above the minimum is kept.
    assert deny_scope.stop_in_state(state, "frob.*") == "trust"
    _seed(home, {"enabled_ids": [_CHMOD], "scope": {_CHMOD: "normal"}})
    assert deny_scope.rule_stop(_CHMOD) == "yolo"
    assert deny_scope.applies_under_yolo(_CHMOD)
    snap = build_denied_commands_snapshot()
    assert (_row(snap, _CHMOD)["scope"], _row(snap, _CHMOD)["scope_min"]) == ("yolo", "yolo")
    # The slider ends at Trust, or at the minimum when the policy asks for more; such a
    # row is held by the policy, not for a person.
    assert [_row(snap, r)["scope_max"] for r in (_CHMOD, _RESET)] == ["yolo", "trust"]
    assert [_row(snap, r)["scope_held"] for r in (_CHMOD, _RESET, _MKFS)] == [False, False, True]
    # The minimum never turns a rule on.
    assert (_row(snap, _RESET)["scope"], _row(snap, _RESET)["scope_min"]) == (
        "off",
        "approve_for_me",
    )
    assert (_row(snap, _MKFS)["scope"], _row(snap, _MKFS)["scope_min"]) == ("off", "yolo")


def test_a_custom_pattern_spelling_a_rule_id_cannot_hide_its_minimum(monkeypatch):
    """A refusal key that is a rule id (a git-publish tag) keeps that rule's minimum
    even when a custom rule's pattern is the same text."""
    gid = "git-publish-push-protected-branch-name"
    _policy(monkeypatch, {gid: "yolo"})
    state = {
        "enabled_ids": [gid],
        "scope": {gid: "normal", "user-1": "normal"},
        "user_added": [{"id": "user-1", "pattern": gid, "enabled": True}],
    }
    assert deny_scope.stop_in_state(state, gid) == "yolo"


def test_no_policy_keeps_every_stop_and_an_unreadable_one_reads_as_yolo(monkeypatch):
    state = {"enabled_ids": [_CHMOD], "scope": {_CHMOD: "normal"}}
    monkeypatch.setattr(
        platform_context, "current_context", lambda: SimpleNamespace(governance=None)
    )
    assert deny_scope.policy_min_stop(_CHMOD) == "normal"
    assert deny_scope.stop_in_state(state, _CHMOD) == "normal"

    def _broken():
        raise PlatformCompositionError("no context")

    monkeypatch.setattr(platform_context, "current_context", _broken)
    assert deny_scope.policy_min_stop(_CHMOD) == "yolo"
    assert deny_scope.stop_in_state(state, _CHMOD) == "yolo"


# ── write ──


@pytest.mark.asyncio
async def test_a_stop_below_the_minimum_is_refused_and_writes_nothing(home, monkeypatch):
    _policy(monkeypatch, {_CHMOD: "trust"})
    _seed(home, {"enabled_ids": [_CHMOD], "scope": {_CHMOD: "trust"}})
    before = _read(home)
    async with _client() as client:
        resp = await client.patch(
            "/api/security/denied-commands/scope", json={"scope": "normal", "ids": [_CHMOD]}
        )
        assert resp.status == 409
        body = await resp.json()
    assert body["code"] == "policy_min_stop"
    assert "trust or higher" in body["error"]
    assert _read(home) == before


@pytest.mark.asyncio
async def test_the_minimum_and_above_and_off_are_accepted(home, monkeypatch):
    _policy(monkeypatch, {_CHMOD: "approve_for_me"})
    _seed(home, {"enabled_ids": [_CHMOD], "scope": {_CHMOD: "trust"}})
    async with _client() as client:
        for stop in ("approve_for_me", "trust", "yolo", "off"):
            resp = await client.patch(
                "/api/security/denied-commands/scope", json={"scope": stop, "ids": [_CHMOD]}
            )
            assert resp.status == 200, stop
    state = _read(home)
    assert state["enabled_ids"] == []
    assert "scope" not in state


@pytest.mark.asyncio
async def test_set_all_raises_each_rule_to_its_minimum(home, monkeypatch):
    _policy(monkeypatch, {"*": "approve_for_me", _CHMOD: "yolo"})
    _seed(
        home,
        {
            "enabled_ids": [_CHMOD, _RESET, _MKFS],
            "user_added": [{"id": "user-1", "pattern": "frob.*", "enabled": True}],
        },
    )
    async with _client() as client:
        resp = await client.patch("/api/security/denied-commands/scope", json={"scope": "normal"})
        assert resp.status == 200
        snap = await resp.json()
    raised = {_CHMOD: "yolo", _RESET: "approve_for_me", "user-1": "approve_for_me"}
    saved = _read(home)["scope"]
    assert {rid: saved[rid] for rid in raised} == raised
    shown = {rid: _row(snap, rid)["scope"] for rid in (*raised, _MKFS)}
    assert shown == {**raised, _MKFS: "yolo"}


def test_set_all_previews_the_stop_a_shared_pattern_shows(home, monkeypatch):
    # The issue's case: a built-in held at YOLO and a custom rule with its pattern.
    _policy(monkeypatch, {"*": "trust", _CHMOD: "yolo"})
    _seed(
        home,
        {
            "enabled_ids": [_CHMOD],
            "user_added": [{"id": "user-1", "pattern": "chmod 777.*", "enabled": True}],
        },
    )
    snap = build_denied_commands_snapshot()
    custom = _row(snap, "user-1")
    assert (custom["scope"], custom["scope_min"]) == ("yolo", "trust")
    # Set all to Normal writes Trust for the custom rule, which still shows YOLO.
    assert custom["scope_after"]["normal"] == "yolo"
    assert _row(snap, _CHMOD)["scope_after"]["normal"] == "yolo"
    assert custom["scope_after"]["off"] == "off"
    # A rule left off stays off at every stop but Off.
    assert _row(snap, _MKFS)["scope_after"] == {s: "off" for s in deny_scope.STOPS}


def test_set_all_previews_only_the_row_the_patch_moves_for_a_shared_id(home, monkeypatch):
    # A hand edit gave a disabled custom rule a built-in's id: the PATCH reads the
    # custom row for that id, so Set all to Normal moves neither of them.
    _policy(monkeypatch, {})
    _seed(
        home,
        {
            "enabled_ids": [_CHMOD],
            "scope": {_CHMOD: "trust"},
            "user_added": [{"id": _CHMOD, "pattern": "chmod 777.*", "enabled": False}],
        },
    )
    snap = build_denied_commands_snapshot()
    builtin = next(r for r in snap["builtins"] if r["id"] == _CHMOD)
    custom = next(r for r in snap["user_added"] if r["id"] == _CHMOD)
    assert builtin["scope_after"]["normal"] == "trust"
    assert custom["scope_after"]["normal"] == "off"


def test_set_all_off_previews_every_custom_row_with_the_chosen_id(home, monkeypatch):
    _policy(monkeypatch, {})
    _seed(
        home,
        {
            "user_added": [
                {"id": "dup", "pattern": "frob.*", "enabled": True},
                {"id": "dup", "pattern": "blarg.*", "enabled": True},
            ],
        },
    )
    snap = build_denied_commands_snapshot()
    rows = [r for r in snap["user_added"] if r["id"] == "dup"]
    # Off turns every custom entry with that id off, so both rows preview Off.
    assert [r["scope_after"]["off"] for r in rows] == ["off", "off"]


def test_set_all_off_previews_a_custom_rule_the_patch_cannot_name_as_kept(home, monkeypatch):
    # A hand-written numeric id: the PATCH matches string ids only, so Off leaves
    # the rule on, and the preview says so.
    _policy(monkeypatch, {})
    _seed(home, {"user_added": [{"id": 5, "pattern": "frob.*", "enabled": True}]})
    snap = build_denied_commands_snapshot()
    row = next(r for r in snap["user_added"] if r["pattern"] == "frob.*")
    assert row["scope"] != "off"
    assert row["scope_after"]["off"] == row["scope"]


def test_set_all_previews_a_custom_rule_spelling_a_built_in_id_as_held(home, monkeypatch):
    # The built-in at Trust with an Approve for me minimum, and a custom rule whose
    # pattern is its id: the gate reads both rows through the built-in, so both are held.
    _policy(monkeypatch, {_CHMOD: "approve_for_me"})
    _seed(
        home,
        {
            "enabled_ids": [_CHMOD],
            "scope": {_CHMOD: "trust", "user-1": "normal"},
            "user_added": [{"id": "user-1", "pattern": _CHMOD, "enabled": True}],
        },
    )
    snap = build_denied_commands_snapshot()
    rows = [_row(snap, _CHMOD), _row(snap, "user-1")]
    assert [(r["scope"], r["scope_min"]) for r in rows] == [
        ("trust", "approve_for_me"),
        ("trust", "normal"),
    ]
    assert [r["scope_after"]["normal"] for r in rows] == ["approve_for_me", "approve_for_me"]
    # Held where the minimum sets the shown stop; Trust and up is the rows' own pick.
    held = {"off": False, "normal": True, "approve_for_me": True, "trust": False, "yolo": False}
    assert [r["scope_after_held"] for r in rows] == [held, held]


def test_set_all_previews_a_custom_rule_with_an_empty_id_as_not_held(home, monkeypatch):
    # No policy minimum: a hand-edited custom rule with an empty id shares the
    # built-in's pattern, and its stop has no key, so the gate reads its default.
    _policy(monkeypatch, {})
    pattern = next(r.pattern for r in BUILTIN_DENIED_RULES if r.id == _CHMOD)
    _seed(
        home,
        {
            "enabled_ids": [_CHMOD],
            "scope": {_CHMOD: "approve_for_me"},
            "user_added": [{"id": "", "pattern": pattern, "enabled": True}],
        },
    )
    snap = build_denied_commands_snapshot()
    rows = [_row(snap, _CHMOD), _row(snap, "")]
    assert [r["scope_after"]["normal"] for r in rows] == ["trust", "trust"]
    # Trust is the rule's default, not a policy minimum, so no stop is held.
    assert [r["scope_after_held"] for r in rows] == [dict.fromkeys(deny_scope.STOPS, False)] * 2
