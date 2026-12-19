"""Each deny rule's scope stop: the ladder, the keystone field and its write route.

``security/deny_scope.py`` reads a rule's stop from ``denied_commands.json``;
``dashboard/handlers/deny_scope_route.py`` writes it and adds it to the
snapshot. Which mode answers a card at a given stop is pinned in
``test_grant_answers.py``. Every file write lands under ``tmp_path``.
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
    denied_edit_problem,
)
from kiro_crew.security import deny_scope
from kiro_crew.security.deny_scope import applies_in, default_stop, stop_in_state

_CHMOD = "local-destructive-chmod-777"
_MKFS = "local-destructive-mkfs"
_CRED = "credential-exfil-echo-aws-secret"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    return tmp_path


@pytest.fixture(autouse=True)
def _quiet_sel():
    with patch("kiro_crew.dashboard.handlers.security._sel") as m:
        m.return_value = MagicMock()
        yield


def _seed(home: Path, state: dict) -> None:
    (home / "denied_commands.json").write_text(json.dumps(state), encoding="utf-8")


def _read(home: Path) -> dict:
    return json.loads((home / "denied_commands.json").read_text(encoding="utf-8"))


def _client(state=None) -> TestClient:
    app = web.Application()
    if state is not None:
        app["state"] = state
    app.router.add_get("/api/security/denied-commands", api_denied_commands_list)
    app.router.add_patch("/api/security/denied-commands/scope", api_denied_commands_scope)
    return TestClient(TestServer(as_owner(app)))


def _row(snap: dict, rid: str) -> dict:
    return next(r for r in snap["builtins"] + snap["user_added"] if r["id"] == rid)


# ── the ladder ──


@pytest.mark.parametrize(
    ("stop", "applies"),
    [
        ("normal", {"normal", "trust_reads"}),
        ("approve_for_me", {"normal", "trust_reads", "approve_for_me"}),
        ("trust", {"normal", "trust_reads", "approve_for_me", "trust"}),
        ("yolo", {"normal", "trust_reads", "approve_for_me", "trust", "yolo"}),
        # An unknown stop reads as the tightest.
        ("bogus", {"normal", "trust_reads", "approve_for_me", "trust", "yolo"}),
    ],
)
def test_a_rule_applies_from_normal_up_to_its_stop(stop, applies):
    modes = {"normal", "trust_reads", "approve_for_me", "trust", "yolo"}
    assert {m for m in modes if applies_in(stop, m)} == applies


def test_every_rule_turned_on_with_no_stop_stops_at_trust():
    assert default_stop(_CHMOD) == "trust"
    assert default_stop(_MKFS) == "trust"
    assert default_stop("my-own-pattern") == "trust"


def test_the_stop_is_read_by_rule_id_by_pattern_and_by_custom_rule_id():
    from kiro_crew.security import BUILTIN_DENIED_RULES

    pattern = next(r.pattern for r in BUILTIN_DENIED_RULES if r.id == _CHMOD)
    state = {
        "enabled_ids": [_CHMOD],
        "scope": {_CHMOD: "normal", "user-1": "yolo", "user-2": "nonsense"},
        "user_added": [
            {"id": "user-1", "pattern": "frob.*", "enabled": True},
            {"id": "user-2", "pattern": "zap.*", "enabled": True},
        ],
    }
    assert stop_in_state(state, _CHMOD) == "normal"
    assert stop_in_state(state, pattern) == "normal"
    assert stop_in_state(state, "frob.*") == "yolo"
    # A malformed stop is ignored: the default.
    assert stop_in_state(state, "zap.*") == "trust"
    assert stop_in_state({"scope": "all"}, _CHMOD) == "trust"


def test_every_rule_a_refusal_can_name_counts_and_the_strictest_stop_wins():
    """Equal patterns are one entry at the gate, so the strictest of their stops holds."""
    from types import SimpleNamespace

    state = {
        "enabled_ids": ["edition-x"],
        "scope": {"user-1": "normal", "user-2": "yolo", "edition-x": "yolo"},
        "user_added": [
            {"id": "user-1", "pattern": "frob.*", "enabled": True},
            {"id": "user-2", "pattern": "frob.*", "enabled": True},
        ],
    }
    assert stop_in_state(state, "frob.*") == "yolo"
    edition = [SimpleNamespace(id="edition-x", pattern="zap.*")]
    assert stop_in_state(state, "zap.*", edition) == "yolo"
    assert stop_in_state(state, "zap.*") == "trust"
    # A lower saved stop is read as saved: the pattern adds no identity of its own.
    one = {"scope": {"user-1": "normal"}, "user_added": state["user_added"][:1]}
    assert stop_in_state(one, "frob.*") == "normal"
    on = {"enabled_ids": ["edition-x"], "scope": {"edition-x": "approve_for_me"}}
    assert stop_in_state(on, "zap.*", edition) == "approve_for_me"
    # A rule that is off does not count: here the YOLO copy is turned off.
    off = {
        "scope": {"user-1": "normal"},
        "user_added": [
            {"id": "user-1", "pattern": "frob.*", "enabled": True},
            {"id": "user-2", "pattern": "frob.*", "enabled": False},
        ],
    }
    assert stop_in_state(off, "frob.*") == "normal"


def test_a_malformed_stop_value_is_dropped_not_raised(home):
    _seed(home, {"enabled_ids": [_CHMOD], "scope": {_CHMOD: [], "other": {}}})
    assert deny_scope.scope_map(_read(home)) == {}
    assert _row(build_denied_commands_snapshot(), _CHMOD)["scope"] == "trust"
    assert denied_edit_problem({}, {"scope": {_CHMOD: []}}) is not None


def test_a_stop_survives_a_restart_and_a_failed_read(home, monkeypatch):
    """The stop is in the keystone, so a new process reads it; a read that raises
    serves the last good state's stops, so a YOLO stop never drops to Trust."""
    from kiro_crew.config import loosening_provenance
    from kiro_crew.hook_runtime import denied_commands

    _seed(home, {"enabled_ids": [_CHMOD], "scope": {_CHMOD: "yolo"}})
    assert deny_scope.rule_stop(_CHMOD) == "yolo"

    def _raise(*_a, **_k):
        raise OSError("sharing violation")

    monkeypatch.setattr(loosening_provenance, "reconciled_bytes", _raise)
    assert denied_commands.load_denied_commands_state().get("scope") == {_CHMOD: "yolo"}
    assert deny_scope.rule_stop(_CHMOD) == "yolo"


def test_a_hand_edit_with_a_bad_stop_is_refused():
    assert denied_edit_problem({}, {"scope": {_CHMOD: "off"}}) is not None
    assert denied_edit_problem({}, {"scope": [_CHMOD]}) is not None
    assert denied_edit_problem({}, {"scope": {_CHMOD: "normal"}}) is None


def test_scope_is_listed_first_in_the_hand_edit_review():
    from kiro_crew.config import loosening_provenance as lp

    assert "scope" in lp._SECURITY_KEYS[lp.LEAF_DENIED_COMMANDS]


# ── the snapshot ──


def test_a_rule_already_on_reads_as_the_default_stop_and_an_off_one_as_off(home):
    _seed(home, {"enabled_ids": [_CHMOD]})
    snap = build_denied_commands_snapshot()
    assert _row(snap, _CHMOD)["scope"] == "trust"
    assert _row(snap, _CHMOD)["scope_fixed"] is False
    assert _row(snap, _MKFS)["scope"] == "off"


def test_a_rule_with_no_override_card_has_no_stop(home):
    from kiro_crew.security import floor_enforced_builtin_command_ids

    floor = sorted(floor_enforced_builtin_command_ids())[0]
    _seed(home, {"enabled_ids": [_CRED]})
    snap = build_denied_commands_snapshot()
    assert _row(snap, _CRED)["scope_fixed"] is True
    assert _row(snap, _CRED)["scope"] == "yolo"
    assert _row(snap, floor)["scope_fixed"] is True


# ── the write route ──


@pytest.mark.asyncio
async def test_moving_one_rule_turns_it_on_and_records_its_stop(home):
    _seed(home, {"disabled_ids": [_CHMOD]})
    async with _client() as client:
        resp = await client.patch(
            "/api/security/denied-commands/scope", json={"scope": "normal", "ids": [_CHMOD]}
        )
        assert resp.status == 200
        assert _row(await resp.json(), _CHMOD)["scope"] == "normal"
    state = _read(home)
    assert state["enabled_ids"] == [_CHMOD]
    assert state["disabled_ids"] == []
    assert state["scope"] == {_CHMOD: "normal"}
    assert deny_scope.rule_stop(_CHMOD) == "normal"

    async with _client() as client:
        resp = await client.patch(
            "/api/security/denied-commands/scope", json={"scope": "off", "ids": [_CHMOD]}
        )
        assert resp.status == 200
    state = _read(home)
    assert state["enabled_ids"] == []
    assert "scope" not in state


@pytest.mark.asyncio
async def test_set_all_moves_only_rules_that_are_on_and_skips_the_rest(home):
    """Set all rules leaves a rule the owner kept off as it is, and never gives a
    rule with no override card a stop."""
    _seed(
        home,
        {
            "enabled_ids": [_CRED, _CHMOD],
            "user_added": [
                {"id": "user-1", "pattern": "frob.*", "enabled": False},
                {"id": "user-2", "pattern": "zap.*", "enabled": True},
            ],
        },
    )
    async with _client() as client:
        resp = await client.patch("/api/security/denied-commands/scope", json={"scope": "yolo"})
        assert resp.status == 200
        snap = await resp.json()
    state = _read(home)
    assert sorted(state["enabled_ids"]) == sorted([_CRED, _CHMOD])
    assert state["user_added"][0]["enabled"] is False
    assert state["scope"] == {_CHMOD: "yolo", "user-2": "yolo"}
    fixed = [r["id"] for r in snap["builtins"] if r["scope_fixed"]]
    assert _CRED in fixed

    async with _client() as client:
        resp = await client.patch("/api/security/denied-commands/scope", json={"scope": "off"})
        assert resp.status == 200
    state = _read(home)
    assert state["enabled_ids"] == [_CRED]
    assert [r["enabled"] for r in state["user_added"]] == [False, False]
    assert "scope" not in state


@pytest.mark.asyncio
async def test_set_all_leaves_a_rule_another_tab_turned_off_off(home, monkeypatch):
    """GPT F3 on 6415a807: the targets come from the file under the write lock."""
    from kiro_crew.dashboard.handlers import security as sec

    _seed(
        home,
        {
            "enabled_ids": [_CHMOD],
            "user_added": [
                {"id": "user-2", "pattern": "zap.*", "enabled": True},
                {"id": "user-3", "pattern": "frob.*", "enabled": True},
            ],
        },
    )
    real = sec.build_denied_commands_snapshot_async

    async def _snapshot_then_disable():
        snap = await real()
        monkeypatch.setattr(sec, "build_denied_commands_snapshot_async", real)
        # Another tab turns chmod and the custom rule off after this request read them.
        _seed(
            home,
            {
                "enabled_ids": [],
                "user_added": [
                    {"id": "user-2", "pattern": "zap.*", "enabled": False},
                    {"id": "user-3", "pattern": "frob.*", "enabled": True},
                ],
            },
        )
        return snap

    monkeypatch.setattr(sec, "build_denied_commands_snapshot_async", _snapshot_then_disable)
    async with _client() as client:
        resp = await client.patch("/api/security/denied-commands/scope", json={"scope": "yolo"})
        assert resp.status == 200
    state = _read(home)
    assert state["enabled_ids"] == []
    assert [r["enabled"] for r in state["user_added"]] == [False, True]
    assert state["scope"] == {"user-3": "yolo"}


@pytest.mark.asyncio
async def test_a_stop_is_synced_before_it_is_answered(home, monkeypatch):
    """GPT F4 sweep on eb2663d1: the keystone file and its directory are synced."""
    from kiro_crew import atomic_write

    _seed(home, {"enabled_ids": [_CHMOD]})
    synced: list[str] = []
    real = atomic_write.fsync_dir

    def _sync(path, **kwargs):
        synced.append(str(path))
        return real(path, **kwargs)

    monkeypatch.setattr(atomic_write, "fsync_dir", _sync)
    async with _client() as client:
        resp = await client.patch(
            "/api/security/denied-commands/scope", json={"scope": "normal", "ids": [_CHMOD]}
        )
        assert resp.status == 200
    assert str(home) in synced


@pytest.mark.asyncio
async def test_a_refused_directory_sync_still_answers_the_stop_it_set(home, monkeypatch):
    """GPT F3 on 4d310845: the stop is in force, so the answer says so."""
    from kiro_crew import atomic_write

    _seed(home, {"enabled_ids": [_CHMOD]})
    real = atomic_write.fsync_dir

    def _refused(path, *, best_effort=False):
        if not best_effort:
            raise OSError("sync refused")
        return None

    monkeypatch.setattr(atomic_write, "fsync_dir", _refused)
    async with _client() as client:
        resp = await client.patch(
            "/api/security/denied-commands/scope", json={"scope": "normal", "ids": [_CHMOD]}
        )
        assert resp.status == 200
    assert _read(home)["scope"] == {_CHMOD: "normal"}
    del real


@pytest.mark.asyncio
@pytest.mark.parametrize("refused", [True, False], ids=["refused", "synced"])
async def test_a_refused_directory_sync_shows_the_not_saved_notice(home, monkeypatch, refused):
    """https://github.com/kirodotdev/KiroCrew/issues/55136, item 2: the stop is in
    force and answered 200, and the owner is told it may not survive a power loss."""
    from kiro_crew import atomic_write
    from kiro_crew.kept_grants import NOT_SAVED

    _seed(home, {"enabled_ids": [_CHMOD]})

    def _sync(_path, *, best_effort=False):
        if refused and not best_effort:
            raise OSError("sync refused")

    monkeypatch.setattr(atomic_write, "fsync_dir", _sync)
    notify = MagicMock()
    async with _client(SimpleNamespace(notify=notify)) as client:
        resp = await client.patch(
            "/api/security/denied-commands/scope", json={"scope": "normal", "ids": [_CHMOD]}
        )
        assert resp.status == 200
    assert _read(home)["scope"] == {_CHMOD: "normal"}
    notices = [c for c in notify.call_args_list if c.args and c.args[0] == "safety"]
    if refused:
        assert [c.args[2] for c in notices] == [NOT_SAVED]
    else:
        assert notices == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "extra",
    [
        {"disabled_ids": [{}, ["x"], 7]},
        {"user_added": [{"id": {}, "pattern": "p", "enabled": True}, {"id": ["y"]}]},
    ],
    ids=["disabled-ids", "user-added-id"],
)
async def test_a_non_string_id_is_kept_and_the_edit_saves(home, extra):
    """https://github.com/kirodotdev/KiroCrew/issues/55136, item 3: a hand-edited
    entry that is not a string names no rule; it stays in the file as it was."""
    _seed(home, {"enabled_ids": [_CHMOD], **extra})
    async with _client() as client:
        resp = await client.patch(
            "/api/security/denied-commands/scope", json={"scope": "normal", "ids": [_CHMOD]}
        )
        assert resp.status == 200
    saved = _read(home)
    assert saved["scope"] == {_CHMOD: "normal"}
    for field, value in extra.items():
        assert saved[field] == value


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({"scope": "everywhere"}, 400),
        ({"scope": "trust", "ids": "all"}, 400),
        ({"scope": "trust", "ids": ["no-such-rule"]}, 404),
        ({"scope": "normal", "ids": [_CRED]}, 409),
    ],
)
async def test_a_bad_request_writes_nothing(home, body, status):
    _seed(home, {"enabled_ids": [_CRED]})
    before = _read(home)
    async with _client() as client:
        resp = await client.patch("/api/security/denied-commands/scope", json=body)
        assert resp.status == status
    assert _read(home) == before


@pytest.mark.asyncio
async def test_a_built_in_stop_under_disable_all_is_refused(home):
    _seed(home, {"disable_all": True})
    before = _read(home)
    async with _client() as client:
        resp = await client.patch(
            "/api/security/denied-commands/scope", json={"scope": "trust", "ids": [_CHMOD]}
        )
        assert resp.status == 409
        assert (await resp.json())["code"] == "disable_all"
    assert _read(home) == before
