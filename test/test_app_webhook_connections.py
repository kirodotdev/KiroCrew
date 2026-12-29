"""``ctx.webhook_connections`` (App Kit level 112): an app connects programs to its own places only.

An app declares ``permissions.webhookConnections`` as the literal ``true``, a staged flag
grant an install approves and an update that adds it holds back. These cases pin that
declaration and where it is shown, that every call reads the grant again, which chats and
Bots a connection may go to, that an app sees and changes only the connections it made, the
limit and the expiry, the audit rows, and that an uninstall removes them.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import webhook_connections, webhook_sources, webhooks
from kiro_crew.apps import backend_sdk, flag_grant, host_exec_grants, manager, point_grants
from kiro_crew.apps import webhook_connections_grant as grant
from kiro_crew.apps import webhook_connections_sdk as seam
from kiro_crew.apps.builtin_adoption_baseline import GrantBaseline
from kiro_crew.apps.builtin_adoption_checks import widening_refusal
from kiro_crew.apps.context import build_app_context
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.apps.manifest_sections import Permissions
from kiro_crew.apps.official_catalog import _disclosed_permissions_manifest
from kiro_crew.apps.permissions import format_permissions_summary
from kiro_crew.apps.update_consent import widened_permissions
from kiro_crew.apps.webhook_connections_sdk import (
    AppWebhookConnectionRefused,
    AppWebhookConnectionsSDK,
)
from kiro_crew.config import loader
from kiro_crew.config.resolution import reset_degraded_observations
from kiro_crew.dashboard import goal_reminder

APP = "wired-app"
OTHER = "other-app"
CHAT = f"{APP}-job-1"
#: Names a hang only; every awaited call here finishes on its own.
_BOUND = 60.0
_ORIGIN = "http://127.0.0.1:7777"


@pytest.fixture(autouse=True, name="_home")
def home_fixture(tmp_path, _floor_monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(home))
    agents = {
        "Builder": {"source": APP, "member_id": "builder"},
        "Mine": {"source": "kirocrew", "member_id": "mine"},
        "Theirs": {"source": OTHER, "member_id": "theirs"},
    }
    config = {"agent": {"apps_allow_third_party": True}, "agents": agents}
    (home / "config.json").write_text(json.dumps(config), encoding="utf-8")
    reset_degraded_observations()
    yield home
    reset_degraded_observations()


@pytest.fixture(name="rows")
def rows_fixture(monkeypatch) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []
    sink = SimpleNamespace(log_api_access=lambda **row: seen.append(row))
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sink)
    return seen


@pytest.fixture(name="granted")
def granted_fixture(monkeypatch) -> dict[str, Any]:
    """Both apps hold the grant; each part of it can be dropped."""
    state: dict[str, Any] = {"declares": True, "approved": True, "enabled": True}

    def _live(name: str) -> AppManifest:
        perms = {"members": True, "webhookConnections": state["declares"]}
        return AppManifest.from_dict({"name": name, "version": "1.0.0", "permissions": perms})

    monkeypatch.setattr(manager, "get_app_manifest", _live)
    monkeypatch.setattr(
        manager, "staged_app_grants", lambda _n, _f, read: list(read()) if state["approved"] else []
    )
    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda _n: state["enabled"])
    monkeypatch.setattr(webhook_sources, "source_refusal", lambda _s: "")
    monkeypatch.setattr("kiro_crew.apps.gateway_origin.loopback_gateway_origin", lambda: _ORIGIN)

    async def _loaded(_state: Any, _key: str) -> str:
        return ""

    monkeypatch.setattr(goal_reminder, "_load_thread", _loaded)
    return state


class _State:
    """The dashboard state's slot lookup, over chats held in memory."""

    def __init__(self, *slots: tuple[str, str]) -> None:
        self.conversation_log = None
        self.slots = {
            key: SimpleNamespace(key=key, _app=app, title="Job one", is_closing=False)
            for key, app in slots
        }

    def get_slot(self, key: str) -> Any:
        return self.slots.get(key)


def _sdk(app: str = APP, *slots: tuple[str, str]) -> AppWebhookConnectionsSDK:
    state = _State(*(slots or ((CHAT, APP), ("chat-7", ""), (f"{OTHER}-1", OTHER))))
    return AppWebhookConnectionsSDK(app, http_app={"state": state})


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, _BOUND))


def _refused(coro: Any) -> str:
    with pytest.raises(AppWebhookConnectionRefused) as caught:
        _run(coro)
    return caught.value.code


def _manifest(**perms: Any) -> AppManifest:
    return AppManifest.from_dict({"name": APP, "version": "1.0.0", "permissions": perms})


# ── the declaration ─────────────────────────────────────────────────────────


def test_only_the_literal_true_declares_it(tmp_path: Path) -> None:
    for loose in ("true", 1, [], None, False):
        assert Permissions.from_dict({"webhookConnections": loose}).webhookConnections is False
        ctx = build_app_context(APP, tmp_path, permissions={"webhookConnections": loose})
        assert ctx.webhook_connections is None
    declared = Permissions.from_dict({"webhookConnections": True})
    assert declared.to_dict() == {"webhookConnections": True}
    ctx = build_app_context(APP, tmp_path, permissions=declared.to_dict())
    assert isinstance(ctx.webhook_connections, AppWebhookConnectionsSDK)
    assert ctx.webhook_connections.app_name == APP
    # Its own permission: neither webhook grant carries the other.
    assert ctx.webhook_source is None
    only_source = build_app_context(APP, tmp_path, permissions={"webhookSource": True})
    assert only_source.webhook_connections is None


def test_it_is_an_explicit_only_staged_family_shown_before_an_install() -> None:
    family = grant.GRANT_FAMILY
    assert family == seam.PERMISSION == "webhookConnections"
    assert family in point_grants.explicit_only_grant_families()
    assert grant.webhook_connections_grant_entries({family: True}) == {family: ["ownTargets"]}
    assert grant.webhook_connections_grant_entries({family: "true"}) == {family: []}
    assert grant.webhook_connections_grant_row(APP, {"permissions": {}}) == {}
    disclosed = _disclosed_permissions_manifest({"permissions": {family: True}})
    assert disclosed == {"permissions": {family: True}}
    summary = format_permissions_summary(_manifest(webhookConnections=True))
    assert "Webhook connections:" in summary and "never to another chat" in summary
    assert "Webhook connections:" not in format_permissions_summary(_manifest())
    assert family in widened_permissions({}, {family: True})
    assert family not in widened_permissions({family: True}, {family: True})


def test_an_adopted_copy_may_declare_it_only_where_the_wheel_copy_does() -> None:
    def _baseline(**perms: Any) -> GrantBaseline:
        return GrantBaseline(permissions=Permissions.from_dict(perms), grants=None, approved=None)

    adopted = _manifest(webhookConnections=True)
    assert widening_refusal(adopted, _baseline()) == "permission_widening"
    assert widening_refusal(adopted, _baseline(webhookConnections=True)) is None


def test_the_backend_sdk_names_nothing_of_it() -> None:
    names = {name.lower() for name in backend_sdk.__all__} | set(backend_sdk._EXPORT_LEVELS)
    assert not [name for name in names if "webhook" in name.lower()]


@pytest.mark.parametrize(
    ("dropped", "code"),
    [
        ("declares", flag_grant.NOT_DECLARED),
        ("approved", flag_grant.NOT_APPROVED),
        ("enabled", flag_grant.NOT_ENABLED),
    ],
)
def test_every_call_reads_the_grant_again(granted, rows, dropped, code) -> None:
    sdk = _sdk()
    made = _run(sdk.create("Build", chat=CHAT))
    token_id = made["connection"]["id"]
    rows.clear()
    granted[dropped] = False
    assert _refused(sdk.create("Build", chat=CHAT)) == code
    assert _refused(sdk.list()) == code
    assert _refused(sdk.rotate(token_id)) == code
    assert _refused(sdk.remove(token_id)) == code
    assert [(r["operation"], r["outcome"], r["error"]) for r in rows] == [
        (seam.OP_CREATE, "denied", code),
        (seam.OP_LIST, "denied", code),
        (seam.OP_ROTATE, "denied", code),
        (seam.OP_REMOVE, "denied", code),
    ]
    assert webhooks.token_store().verify(made["token"]) == token_id


# ── where a connection may go ───────────────────────────────────────────────


def test_a_connection_to_its_own_chat(granted, rows) -> None:
    made = _run(_sdk().create(" Build ", chat=CHAT, instruction=" Say why. "))
    assert set(made) == {"url", "token", "connection"}
    assert made["url"] == f"{_ORIGIN}/api/hooks/send"
    row = made["connection"]
    assert row["target"] == {"kind": "chat", "id": CHAT, "label": "Job one"}
    assert (row["label"], row["instruction"], row["expires_at"]) == ("Build", "Say why.", None)
    (stored,) = webhooks.token_store().public_entries()
    assert stored["created_by"] == f"app:{APP}"
    assert webhooks.token_store().verify(made["token"]) == row["id"]
    (audited,) = rows
    assert (audited["caller"], audited["source"]) == (f"app:{APP}", "app_context")
    assert (audited["operation"], audited["outcome"]) == (seam.OP_CREATE, "success")
    assert made["token"] not in json.dumps(rows) and row["id"] in audited["resources"]


def test_a_connection_to_its_own_bot(granted, rows) -> None:
    made = _run(_sdk().create("Build", bot="builder", require_signature=True))
    assert made["connection"]["target"]["kind"] == "bot"
    assert made["connection"]["target"]["id"] == "builder"
    assert made["connection"]["target"]["label"] == "Builder"
    assert made["signing_secret"]


@pytest.mark.parametrize(
    "target",
    [
        {"chat": "chat-7"},  # a person's chat
        {"chat": f"{OTHER}-1"},  # another app's chat
        {"chat": f"{APP}-gone"},  # its own key, but no such chat
        {"bot": "mine"},  # a Bot a person made
        {"bot": "theirs"},  # another app's Bot
        {"bot": "nobody"},
        {"bot": "../mine"},
    ],
)
def test_what_is_not_its_own_is_refused_like_what_does_not_exist(granted, rows, target) -> None:
    assert _refused(_sdk().create("Build", **target)) == seam.NOT_OWNED
    assert webhooks.token_store().count() == 0
    assert [(r["outcome"], r["error"]) for r in rows] == [("denied", seam.NOT_OWNED)]


def test_a_persons_chat_under_the_apps_key_is_not_the_apps(granted) -> None:
    assert _refused(_sdk(APP, (CHAT, "")).create("Build", chat=CHAT)) == seam.NOT_OWNED


def test_its_bots_id_on_a_persons_bot_is_not_its_own(granted, _home) -> None:
    assert seam.bot_refusal(APP, "builder") == ""
    config = json.loads((_home / "config.json").read_text(encoding="utf-8"))
    config["agents"]["Builder"]["source"] = "kirocrew"
    (_home / "config.json").write_text(json.dumps(config), encoding="utf-8")
    loader._invalidate_config_cache()
    assert seam.bot_refusal(APP, "builder") == seam.NOT_OWNED
    assert seam.bot_refusal(APP, "nobody") == seam.NOT_OWNED


def test_an_app_named_like_a_core_source_owns_no_bot(granted) -> None:
    assert _refused(_sdk("kirocrew").create("Build", bot="mine")) == seam.NOT_OWNED


def test_a_chat_that_changes_hands_while_it_is_described_is_refused(granted, monkeypatch) -> None:
    sdk = _sdk()

    async def _swapped(state: Any, key: str) -> str:
        state.slots[key]._app = OTHER
        return ""

    monkeypatch.setattr(goal_reminder, "_load_thread", _swapped)
    assert _refused(sdk.create("Build", chat=CHAT)) == seam.NOT_OWNED
    assert webhooks.token_store().count() == 0


def test_its_own_closed_chat_cannot_take_messages(granted, monkeypatch) -> None:
    async def _closed(_state: Any, _key: str) -> str:
        return "closed"

    monkeypatch.setattr(goal_reminder, "_load_thread", _closed)
    assert _refused(_sdk().create("Build", chat=CHAT)) == seam.TARGET_UNAVAILABLE


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"chat": CHAT, "bot": "builder"},
        {"chat": ""},
        {"chat": 7},
        {"chat": CHAT, "instruction": 7},
        {"chat": CHAT, "instruction": "x" * (webhook_connections.INSTRUCTION_MAX_LEN + 1)},
        {"chat": CHAT, "expires_in_hours": 0},
        {"chat": CHAT, "expires_in_hours": 721},
        {"chat": CHAT, "expires_in_hours": True},
        {"chat": CHAT, "require_signature": "yes"},
    ],
)
def test_an_argument_that_is_not_one_is_refused(granted, bad) -> None:
    assert _refused(_sdk().create("Build", **bad)) == seam.INVALID_ARGUMENT
    assert webhooks.token_store().count() == 0


def test_a_policy_and_a_missing_dashboard_refuse_a_create(granted, monkeypatch) -> None:
    no_dashboard = AppWebhookConnectionsSDK(APP, http_app=None)
    assert _refused(no_dashboard.create("Build", chat=CHAT)) == seam.UNAVAILABLE
    monkeypatch.setattr(webhook_sources, "source_refusal", lambda _s: "off")
    assert _refused(_sdk().create("Build", chat=CHAT)) == seam.LOCKED_BY_POLICY


def test_an_unreadable_store_is_an_answer_not_a_crash(granted, rows) -> None:
    path = webhooks.token_store().path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not json", encoding="utf-8")
    assert _refused(_sdk().list()) == seam.UNAVAILABLE
    assert _refused(_sdk().create("Build", chat=CHAT)) == seam.UNAVAILABLE
    assert path.read_text(encoding="utf-8") == "not json"


# ── the limit, the expiry, and its own connections only ─────────────────────


def test_the_limit_is_a_sessions_and_counts_only_its_own(granted) -> None:
    sdk = _sdk()
    webhooks.token_store().create("Owner's", target={"kind": "chat", "id": "chat-7"})
    made = [
        _run(sdk.create(f"Build {n}", chat=CHAT))
        for n in range(webhook_connections.MAX_PER_SESSION)
    ]
    assert _refused(sdk.create("One more", chat=CHAT)) == seam.LIMIT_REACHED
    _run(sdk.remove(made[0]["connection"]["id"]))
    _run(sdk.create("One more", chat=CHAT))


def test_an_expiry_is_kept_when_the_app_sets_one(granted) -> None:
    before = time.time()
    made = _run(_sdk().create("Build", chat=CHAT, expires_in_hours=2))
    assert before + 7200 <= made["connection"]["expires_at"] <= time.time() + 7200


def test_an_expired_connection_is_refused_as_expired(granted, monkeypatch) -> None:
    made = _run(_sdk().create("Build", chat=CHAT, expires_in_hours=1))
    later = time.time() + 3601
    monkeypatch.setattr(webhooks, "time", SimpleNamespace(time=lambda: later))
    assert _refused(_sdk().rotate(made["connection"]["id"])) == seam.EXPIRED


def test_an_app_lists_rotates_and_removes_only_its_own(granted, rows) -> None:
    store = webhooks.token_store()
    _, _, owners = store.create("Owner's", target={"kind": "chat", "id": "chat-7"})
    mine = _run(_sdk().create("Mine", chat=CHAT))
    theirs = _run(_sdk(OTHER).create("Theirs", chat=f"{OTHER}-1"))
    sdk = _sdk()
    assert [row["id"] for row in _run(sdk.list())] == [mine["connection"]["id"]]
    assert mine["token"] not in json.dumps(_run(sdk.list()))
    for foreign in (owners["id"], theirs["connection"]["id"], "wht_none", "", None):
        assert _refused(sdk.rotate(foreign)) == seam.UNKNOWN_CONNECTION
        assert _refused(sdk.remove(foreign)) == seam.UNKNOWN_CONNECTION
    assert store.verify(theirs["token"]) == theirs["connection"]["id"]

    for overlap in (-1, 3601, True, "5"):
        assert (
            _refused(sdk.rotate(mine["connection"]["id"], overlap_seconds=overlap))
            == seam.INVALID_ARGUMENT
        )
    rotated = _run(sdk.rotate(mine["connection"]["id"]))
    assert rotated["connection"]["id"] == mine["connection"]["id"]
    assert not store.verify(mine["token"])
    assert store.verify(rotated["token"]) == mine["connection"]["id"]
    _run(sdk.remove(mine["connection"]["id"]))
    assert not store.verify(rotated["token"])
    assert _run(sdk.list()) == []
    assert store.count() == 2


# ── uninstall ───────────────────────────────────────────────────────────────


def test_forgetting_an_app_removes_only_its_connections(granted) -> None:
    store = webhooks.token_store()
    assert seam.forget_app(APP) == 0
    assert not store.path.exists()
    store.create("Owner's", target={"kind": "chat", "id": "chat-7"})
    store.set_switch(False)
    _run(_sdk().create("Mine", chat=CHAT))
    _run(_sdk().create("Mine too", bot="builder"))
    _run(_sdk(OTHER).create("Theirs", chat=f"{OTHER}-1"))
    assert seam.forget_app(APP) == 2
    assert [e["label"] for e in store.public_entries()] == ["Owner's", "Theirs"]
    assert store.is_switch_on() is False
    assert store.delete_by_creator("") == 0


def test_a_create_that_lands_after_the_uninstall_leaves_nothing(granted, monkeypatch) -> None:
    create = webhooks.WebhookTokenStore.create

    def _then_uninstalled(self: Any, *args: Any, **kwargs: Any) -> Any:
        minted = create(self, *args, **kwargs)
        granted["declares"] = False
        return minted

    monkeypatch.setattr(webhooks.WebhookTokenStore, "create", _then_uninstalled)
    assert _refused(_sdk().create("Late", chat=CHAT)) == seam.NOT_DECLARED
    assert webhooks.token_store().count() == 0


def _app_source(tmp_path: Path, sub: str, *, version: str, declares: bool) -> Path:
    src = tmp_path / sub / APP
    src.mkdir(parents=True)
    permissions: dict[str, Any] = {"storage": True}
    if declares:
        permissions["webhookConnections"] = True
    manifest = {
        "name": APP,
        "version": version,
        "displayName": "Wired app",
        "description": "connects a build job",
        "author": "tester",
        "permissions": permissions,
    }
    (src / "app.json").write_text(json.dumps(manifest), encoding="utf-8")
    return src


@pytest.fixture(name="installs")
def installs_fixture(monkeypatch) -> None:
    from kiro_crew.apps import execution

    monkeypatch.setattr(execution, "third_party_execution_allowed", lambda: True)
    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda _n: True)


def test_an_update_that_adds_it_waits_for_the_owner(tmp_path, installs) -> None:
    assert manager.install_app(_app_source(tmp_path, "v1", version="1.0.0", declares=False)).ok
    assert manager.enable_app(APP).ok
    assert "webhookConnectionsGrant" not in (manager.get_app(APP) or {})
    assert manager.update_app(_app_source(tmp_path, "v2", version="2.0.0", declares=True)).ok
    row = manager.get_app(APP)
    assert row is not None
    assert row["webhookConnectionsGrant"] == {"approved": False, "staged": True}
    # The context keeps the declared flag, so the owner's approval needs no restart.
    assert manager.approved_manifest_permissions(row)["webhookConnections"] is True
    assert seam.grant_refusal(APP) == flag_grant.NOT_APPROVED
    consent = {grant.GRANT_FAMILY: [grant.GRANT_ENTRY]}
    assert manager.enable_app(APP, grants_consent=consent).ok
    assert seam.grant_refusal(APP) == ""


@pytest.mark.parametrize("keep_data", [True, False])
def test_an_uninstall_removes_the_apps_connections(tmp_path, installs, keep_data) -> None:
    assert manager.install_app(_app_source(tmp_path, "v1", version="1.0.0", declares=True)).ok
    row = manager.get_app(APP)
    assert row is not None
    assert row["webhookConnectionsGrant"] == {"approved": True, "staged": False}
    store = webhooks.token_store()
    target = {"kind": "chat", "id": CHAT}
    store.create("Mine", target=target, created_by=seam.creator_of(APP))
    store.create("Owner's", target=target)
    removed = manager.uninstall_app(APP, keep_data=keep_data)
    assert removed.ok, removed.error
    assert [e["label"] for e in store.public_entries()] == ["Owner's"]
