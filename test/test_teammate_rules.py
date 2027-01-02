"""What only the Crew's owner may do: ``shared_crew.teammate_rules``, applied to requests.

The table is held against the live router, so a row cannot name a route that moved. The
gate (``teammate_gate``) is driven in front of a handler that checks nothing, because a
row has to hold whatever its route's own handler asks.
"""

from __future__ import annotations

import inspect
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from change_cards_helpers import FakeState
from chat_test_helpers import _make_state
from knowledge_helpers import store_fixture  # noqa: F401 -- requested as ``store``
from shared_crew_host_isolation import host_isolation  # noqa: F401
from test_shared_crew_teammate_owner_access import OWNER, TEAMMATES, _publish
from yarl import URL

from kiro_crew import change_card_catalog as catalog
from kiro_crew.config.loader import config_dir
from kiro_crew.cron import CronService
from kiro_crew.dashboard import change_cards as cards
from kiro_crew.dashboard import change_cards_readers
from kiro_crew.dashboard import config_all_settings as settings
from kiro_crew.dashboard.change_cards import CardStore
from kiro_crew.dashboard.core_config_schema import _EDITABLE_CONFIG
from kiro_crew.dashboard.handlers import change_cards as card_routes
from kiro_crew.dashboard.handlers import cron, knowledge
from kiro_crew.dashboard.handlers.source_providers import is_owner_dashboard_request
from kiro_crew.dashboard.handlers.undo_identity_guard import REQ_CARD_UNDO_CREWMATE_EXPECT
from kiro_crew.shared_crew import owner, teammate_gate
from kiro_crew.shared_crew.contracts import (
    ACTOR_REQUEST_KEY,
    SESSION_ATTRIBUTION_META_KEY,
    AttributionAvailability,
    SessionAttribution,
)
from kiro_crew.shared_crew.identity import ssm_principal
from kiro_crew.shared_crew.teammate_access import (
    is_owner_only_for_teammates,
    teammate_may_run_plan,
)
from kiro_crew.shared_crew.teammate_rules import (
    ANY,
    OWNER_RULES,
    WRITES,
    Reason,
    owner_only_actions,
    owner_rule_for,
    owner_rule_for_config_key,
)

pytestmark = pytest.mark.usefixtures("host_isolation")

#: One request per action the gate itself refuses.
REFUSED = {
    "remote_control.write": ("PUT", "/api/remote-control"),
    "slack_access.write": ("POST", "/api/slack/owner-claim/start"),
    "connected_computers.write": ("POST", "/api/connected-computers/local/off"),
    "connected_computers.devices": ("DELETE", "/api/connected-computers/devices/d1"),
    "channels.connect": ("PUT", "/api/telegram/config"),
    "bot_channels.connect": ("PUT", "/api/members/scout/channels/slack"),
    "webhooks.switch": ("PUT", "/api/webhooks/switch"),
    "webhooks.connections": ("DELETE", "/api/webhooks/tokens/t1"),
    "security_policy.write": ("PATCH", "/api/security/denied-commands/scope"),
    "config_pending.resolve": ("POST", "/api/security/config-pending/config.json/apply"),
    "bots_missing.resolve": ("POST", "/api/security/bots-missing/put-back"),
    "computer_use.write": ("PUT", "/api/computer-use/config"),
    "data_sharing.consent": ("PUT", "/api/decisions/consent"),
    "project_code.trust": ("POST", "/api/skills/-/trust"),
    "app_bot_grants.write": ("PUT", "/api/apps/notes/bot-grants"),
    "owner_credentials.consent": ("POST", "/api/aws/consent"),
    "saved_credentials.write": ("PUT", "/api/aws/project-profile"),
    "cron_secrets.grant": ("GET", "/api/crons/j1/secrets"),
    "start_now.use": ("POST", "/api/chat/slots/tab-1/start-now"),
    "crew_backup.transfer": ("GET", "/api/portability/export"),
    "web_push.subscribe": ("POST", "/api/notifications/push/subscribe"),
    "terminal.use": ("POST", "/api/terminal/sessions"),
    "managed_environments.use": ("GET", "/api/managed-environments/list"),
    "hosts.attach": ("GET", "/api/hosts/attached"),
    "gateway.cutover": ("POST", "/api/gateway/live-target/cutover"),
    "desktop.watch": ("POST", "/api/computer-use/live/visibility"),
    "kiro_memory.read": ("GET", "/api/memory/kiro"),
    "session.delete": ("DELETE", "/api/sessions/dashboard:owners-chat"),
    "sessions.clear": ("DELETE", "/api/sessions"),
    "session_trash.empty": ("POST", "/api/system/session-storage/empty"),
    "bot.delete": ("DELETE", "/api/agents/scout"),
    "artifact.delete": ("DELETE", "/api/artifacts/report"),
    "artifact_folder.delete_contents": (
        "DELETE",
        "/api/artifact-folders/f1?delete_contents=true",
    ),
    "library.delete": ("DELETE", "/api/prompts/review"),
    "remote_crew.delete": ("DELETE", "/api/cloud/kc-0a1b2c"),
}

#: Changes that look owner-only and are not: each can be undone, or protects nothing.
OPEN = (
    ("PATCH", "/api/config/kirocrew"),
    ("POST", "/api/restart"),
    ("POST", "/api/update"),
    ("POST", "/api/apps/install"),
    ("PUT", "/api/agents/scout"),
    ("DELETE", "/api/crons/j1"),
    ("DELETE", "/api/chat/folders/f1"),
    ("POST", "/api/system/session-storage/trash"),
    ("POST", "/api/members/scout/channels/restart"),
    ("GET", "/api/slack/config"),
    ("GET", "/api/webhooks"),
    ("GET", "/api/security/denied-commands"),
    ("GET", "/api/mcp/sources"),
    ("POST", "/api/mcp/discover/install"),
    ("POST", "/api/connections/github/mint"),
    ("GET", "/api/artifacts/report"),
    ("DELETE", "/api/artifacts/report/comments/c1"),
    ("DELETE", "/api/artifact-folders/f1"),
    ("DELETE", "/api/artifact-folders/f1?delete_contents=false"),
    ("GET", "/api/skills/-/trust"),
    ("GET", "/api/computer-use/config"),
    ("POST", "/api/decisions/feedback"),
    ("POST", "/api/memory/provider/items"),
    ("POST", "/api/computer-use/frame"),
    ("PUT", "/api/prompts/review"),
    ("DELETE", "/api/cloud/launch/job-1"),
    # A tool grant: a teammate writes it for the whole machine (a maintainer's ruling).
    ("POST", "/api/security/tool-grants"),
    ("POST", "/api/security/tool-grants/remove"),
    # A steer stays open; only the steered run's chat mode is the owner's (its row).
    ("POST", "/api/spawn/run-1/steer"),
    # Web Push: storing a subscription is the owner's (its row); these two are not.
    ("GET", "/api/notifications/push/vapid-public-key"),
    ("POST", "/api/notifications/push/unsubscribe"),
)


@pytest.fixture(autouse=True)
def _shared_crew(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    owner.set_owner_subject(OWNER)


class _Log:
    """The conversation log's metadata read, for one session."""

    def __init__(self, meta: dict[str, Any], readable: bool = True) -> None:
        self._answer = (meta, readable)

    def get_metadata_status(self, key: str) -> tuple[dict[str, Any], bool]:
        return self._answer


def _created_by(principal: Any) -> dict[str, Any]:
    attribution = SessionAttribution(
        creator=principal, availability=AttributionAvailability.RECORDED
    )
    return {SESSION_ATTRIBUTION_META_KEY: attribution.to_dict()}


async def _send(
    who: str, method: str, path: str, *, log: Any = None, undo: str = "", knowledge: Any = None
) -> tuple[int, dict[str, Any]]:
    """*who*'s request through the gate to a handler that lets everyone in."""

    @web.middleware
    async def as_who(request: web.Request, handler: Any) -> web.StreamResponse:
        _publish(request, who)
        if undo:
            request[REQ_CARD_UNDO_CREWMATE_EXPECT] = undo
        return await handler(request)

    async def reached(_request: web.Request) -> web.Response:
        return web.json_response({"reached": True})

    app = web.Application(middlewares=[as_who])
    app["state"] = SimpleNamespace(owner_id=OWNER, conversation_log=log, knowledge_store=knowledge)
    teammate_gate.install(app)
    app.router.add_delete("/api/sessions/{key}", reached)
    app.router.add_delete("/api/knowledge/sources/{id}", reached)
    app.router.add_route("*", "/{tail:.*}", reached)
    async with TestClient(TestServer(app)) as client:
        response = await client.request(method, path)
        return response.status, await response.json()


# -- the table ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_every_row_names_registered_routes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_dashboard_server_startup_coverage import _dashboard

    from kiro_crew.dashboard import server

    monkeypatch.setattr(server, "_DIST_DIR", tmp_path / "no-dist")
    async with _dashboard(tmp_path, monkeypatch) as (runner, _state, _spies):
        routes = {
            (route.method, route.resource.canonical)
            for route in runner.app.router.routes()
            if route.resource is not None
        }
    unmatched = [
        (rule.action, path)
        for rule in OWNER_RULES
        for path, pattern in zip(rule.paths, rule._patterns)
        if not any(
            pattern.match(canonical) and rule.covers(method, canonical)
            for method, canonical in routes
        )
    ]
    assert unmatched == []


def test_the_actions_are_unique_and_each_row_covers_something() -> None:
    actions = owner_only_actions()
    assert len(actions) == len(set(actions)) == len(OWNER_RULES)
    # A row no path decides names the handler that holds it.
    assert all(rule.paths or rule.config_roots or rule.held_in for rule in OWNER_RULES)
    assert {rule.reason for rule in OWNER_RULES} == set(Reason)


def test_every_row_the_gate_refuses_has_its_own_case_here() -> None:
    gated = {rule.action for rule in OWNER_RULES if rule.paths and not rule.held_in}
    assert gated == set(REFUSED)
    for action, (method, target) in REFUSED.items():
        url = URL(target)
        rule = owner_rule_for(method, url.path, query=url.query)
        assert rule is not None and rule.action == action


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/v1/crew/owner/questions"),
        ("HEAD", "/v1/crew/owner/questions"),
        ("GET", "/v1/crew/owner/questions/que_1"),
        ("HEAD", "/v1/crew/owner/questions/que_1"),
        ("POST", "/v1/crew/owner/questions/que_1/answer"),
    ],
)
def test_the_questions_of_a_chat_have_a_row_their_handler_holds(method: str, path: str) -> None:
    """The refusal itself: ``test_crew_api_questions.py``, for every kind of teammate."""
    rule = owner_rule_for(method, path)
    assert rule is not None and rule.action == "chat_questions.answer"
    assert rule.held_in == "kiro_crew.dashboard.crew_api_questions"
    assert rule.action in owner_only_actions()


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/v1/crew/owner/decision-cards"),
        ("HEAD", "/v1/crew/owner/decision-cards"),
        ("GET", "/v1/crew/owner/decision-cards/c1"),
        ("HEAD", "/v1/crew/owner/decision-cards/c1"),
        ("GET", "/v1/crew/owner/decision-cards/c1/pictures/p.webp"),
        ("POST", "/v1/crew/owner/decision-cards/c1/answer"),
    ],
)
def test_the_decision_cards_of_the_crew_api_have_a_row_their_handler_holds(
    method: str, path: str
) -> None:
    """The refusal itself: ``test_crew_api_decision_cards.py``."""
    rule = owner_rule_for(method, path)
    assert rule is not None and rule.action == "decision_cards_api.answer"
    assert rule.held_in == "kiro_crew.dashboard.crew_api_decision_cards"
    assert rule.action in owner_only_actions()


@pytest.mark.parametrize("method", ["GET", "PATCH"])
def test_the_gateway_settings_have_a_row_their_handler_holds(method: str) -> None:
    """The refusal itself: ``test_crew_api_owner_settings.py``, for every kind of teammate."""
    rule = owner_rule_for(method, "/v1/crew/owner/settings")
    assert rule is not None and rule.action == "gateway_settings.access"
    assert rule.held_in == "kiro_crew.dashboard.crew_api_owner_settings"
    assert rule.action in owner_only_actions()


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/memory/cloud-restore/instances"),
        ("POST", "/api/memory/cloud-sync/erase"),
        ("POST", "/api/instances/i1/memory-erase"),
    ],
)
def test_the_account_memory_routes_have_a_row_their_handler_holds(method: str, path: str) -> None:
    """The refusal itself: ``test_launch_source_routes.py``, for a teammate's session."""
    rule = owner_rule_for(method, path)
    assert rule is not None and rule.action == "account_memory.manage"
    assert rule.held_in == "kiro_crew.dashboard.handlers.launch_sources"
    assert rule.action in owner_only_actions()


def test_a_launchs_memory_source_has_a_row_its_handler_holds() -> None:
    """The refusal itself: ``test_cloud_launch_memory_flow.py``, for a teammate's session."""
    rule = owner_rule_for("POST", "/api/cloud/launch")
    assert rule is not None and rule.action == "account_memory.launch_source"
    assert rule.reason is Reason.SECURITY
    assert rule.held_in == "kiro_crew.dashboard.handlers_cloud"
    assert rule.action in owner_only_actions()
    # The row is the body field's: a job's own routes and the list stay a teammate's.
    assert owner_rule_for("GET", "/api/cloud/launch") is None
    assert owner_rule_for("DELETE", "/api/cloud/launch/job-1") is None


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/api/connections/github/access-token"),
        ("DELETE", "/api/connections/github/access-token"),
        ("POST", "/api/mcp/sources"),
        ("PATCH", "/api/mcp/sources/custom-1"),
        ("DELETE", "/api/mcp/sources/custom-1"),
    ],
)
def test_the_routes_that_save_a_token_or_a_source_key_are_the_owners(
    method: str, path: str
) -> None:
    rule = owner_rule_for(method, path)
    assert rule is not None and rule.action == "saved_credentials.write"


def test_a_method_nobody_registered_is_a_write() -> None:
    rule = owner_rule_for("PURGE", "/api/webhooks/switch")
    assert rule is not None and rule.methods == WRITES
    assert owner_rule_for("GET", "/api/webhooks/switch") is None
    assert owner_rule_for("HEAD", "/api/webhooks/switch") is None


def test_the_matched_route_finds_the_row_when_the_path_does_not() -> None:
    """A key holding an encoded slash decodes to more than one path segment."""
    path = "/api/sessions/dashboard:a/b"
    assert owner_rule_for("DELETE", path) is None
    rule = owner_rule_for("DELETE", path, "/api/sessions/{key}")
    assert rule is not None and rule.action == "session.delete"
    rule = owner_rule_for("DELETE", "/api/skills/team/review", "/api/skills/{name}")
    assert rule is not None and rule.action == "library.delete"


def test_a_similar_path_is_not_covered() -> None:
    assert owner_rule_for("POST", "/api/terminals") is None
    assert owner_rule_for("DELETE", "/api/agents") is None
    assert all(
        owner_rule_for("GET", "/api/terminal" + rest) is not None for rest in ("", "/", "/x/y")
    )
    assert next(r for r in OWNER_RULES if r.action == "terminal.use").methods == ANY


@pytest.mark.parametrize(
    ("key", "action"),
    [
        ("dashboard.shared_crew.ssm", "config.access"),
        ("memory.cloud_sync_enabled", "data_sharing.consent"),
        ("memory.cloud_sync_enabled_later", None),
        ("instances", "config.access"),
        ("tunnel.relay_enabled", "config.access"),
        ("slack.allowed_users", "config.access"),
        ("telegram.dm_policy", "config.access"),
        ("agent.sandbox", "config.security"),
        ("agent.sandbox_allow_no_isolation", "config.security"),
        ("security.safety_switches", "config.security"),
        ("browser.credentials.enabled", "config.security"),
        ("browser.local_network_access", "config.security"),
        ("browser.choice", "config.security"),
        ("browser.isolation", "config.security"),
        ("dashboard.browser_local_origins", "config.security"),
        ("dashboard.feature_previews.pod_host_sign_in", "config.security"),
        ("agent.deepseek_env", "config.security"),
        ("agent.strands_env", "config.security"),
        ("agent.strands_providers", "config.security"),
        ("channel_servers.webhook_wake_inbox", "config.security"),
        ("channel_servers.missed_minute_at_start", "config.security"),
        ("telemetry.enabled", "data_sharing.consent"),
        ("telemetry.beacon_enabled", "data_sharing.consent"),
        ("dashboard.feature_previews.workflows", None),
        ("agent.strands_provider", None),
        ("agent.model", None),
        ("agent.approval_mode", None),
        ("instances_label", None),
        ("", None),
    ],
)
def test_the_config_keys_a_row_covers(key: str, action: str | None) -> None:
    rule = owner_rule_for_config_key(key)
    assert (rule.action if rule else None) == action


# -- the gate -------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("action", sorted(REFUSED))
@pytest.mark.parametrize("who", TEAMMATES)
async def test_a_teammate_is_refused_and_the_owner_is_not(who: str, action: str) -> None:
    method, path = REFUSED[action]
    status, body = await _send(who, method, path)
    assert (status, body["code"]) == (403, "owner_only")
    assert await _send("owner", method, path) == (200, {"reached": True})


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "path"), OPEN)
async def test_a_teammate_does_everything_else(method: str, path: str) -> None:
    assert await _send("ssm", method, path) == (200, {"reached": True})


@pytest.mark.asyncio
async def test_the_terminal_probe_reaches_its_handler() -> None:
    """The handler answers a teammate's tab that the Terminal is off."""
    assert (await _send("ssm", "GET", "/api/terminal/sessions"))[0] == 200


@pytest.mark.asyncio
async def test_the_crew_api_refusal_keeps_its_contract_shape() -> None:
    status, body = await _send("ssm", "DELETE", "/v1/crew/artifacts/a1")
    assert status == 403
    assert body["error"]["code"] == "owner_only"


@pytest.mark.asyncio
@pytest.mark.parametrize("who", TEAMMATES)
async def test_a_teammate_deletes_the_session_they_started(who: str) -> None:
    probe = make_mocked_request("GET", "/")
    _publish(probe, who)
    mine = _Log(_created_by(probe[ACTOR_REQUEST_KEY].principal))
    assert (await _send(who, "DELETE", "/api/sessions/s1", log=mine))[0] == 200


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "log",
    [
        None,
        _Log({}),
        _Log(_created_by(ssm_principal("ffffffffffff", "Lee"))),
        _Log(_created_by(ssm_principal("b0ae764d1587", "Sam")), readable=False),
    ],
    ids=["no-log", "no-creator", "someone-else", "unreadable"],
)
async def test_a_teammate_never_deletes_another_persons_session(log: Any) -> None:
    status, body = await _send("ssm", "DELETE", "/api/sessions/s1", log=log)
    assert (status, body["code"]) == (403, "owner_only")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "items", "answer"),
    [("pending_confirmation", 0, 200), ("pending_confirmation", 1, 403), ("active", 0, 403)],
)
async def test_a_teammate_takes_back_a_source_that_was_never_scanned(
    status: str, items: int, answer: int, store: Any
) -> None:
    """The add dialog's Cancel deletes the source it just added; nothing else is theirs."""
    source = store.add_source(
        name="notes",
        source_type="local_folder",
        uri="/notes",
        properties={"sync_status": status},
    )
    for index in range(items):
        store.add_item(f"item {index}", "text", "note", source_id=source)
    path = f"/api/knowledge/sources/{source}"
    assert (await _send("ssm", "DELETE", path, knowledge=store))[0] == answer
    assert (await _send("ssm", "DELETE", "/api/knowledge/sources/none", knowledge=store))[0] == 403
    assert (await _send("ssm", "DELETE", path))[0] == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("confirmed", [False, True], ids=["still-unscanned", "confirmed-meanwhile"])
async def test_taking_a_source_back_removes_that_source_alone(
    confirmed: bool, store: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another person's entity stays, and so does a source confirmed after the gate asked."""
    source = store.add_source(
        name="notes",
        source_type="local_folder",
        uri="/notes",
        properties={"sync_status": "pending_confirmation"},
    )
    entity = store.add_entity("Payments", "service")
    audited: list[str] = []
    monkeypatch.setattr(knowledge, "_sel_log", lambda event, **_fields: audited.append(event))

    @web.middleware
    async def as_teammate(request: web.Request, handler: Any) -> web.StreamResponse:
        _publish(request, "ssm")
        return await handler(request)

    def row_then_confirm(*_args: Any) -> dict[str, str]:
        """The handler's first read, past both gates; someone confirms right after it."""
        if confirmed:
            store.db.execute("UPDATE sources SET sync_status = 'active' WHERE id = ?", (source,))
            store.db.commit()
        return {"source_type": "local_folder"}

    monkeypatch.setattr(knowledge, "_source_row", row_then_confirm)
    app = web.Application(middlewares=[as_teammate])
    app["state"] = SimpleNamespace(owner_id=OWNER, conversation_log=None, knowledge_store=store)
    teammate_gate.install(app)
    app.router.add_delete("/api/knowledge/sources/{id}", knowledge.delete_source)
    async with TestClient(TestServer(app)) as client:
        response = await client.delete(f"/api/knowledge/sources/{source}")
        body = await response.json()
    kept = store.db.execute("SELECT 1 FROM sources WHERE id = ?", (source,)).fetchone()
    if confirmed:
        assert (response.status, body["code"], audited) == (409, "source_changed", [])
        assert kept is not None
    else:
        assert (response.status, audited) == (200, ["source.delete"])
        assert kept is None
    assert store.db.execute("SELECT 1 FROM entities WHERE id = ?", (entity,)).fetchone()


@pytest.mark.asyncio
async def test_a_teammates_card_undo_removes_the_bot_it_made() -> None:
    """The gateway arms the key only on a card's Undo, with that Bot's own id."""
    assert (await _send("ssm", "DELETE", "/api/agents/scout", undo="m-1"))[0] == 200
    assert (await _send("ssm", "DELETE", "/api/artifacts/report", undo="m-1"))[0] == 403


def _bot_card(store: Any, applied_by: str) -> dict[str, Any]:
    """A card *applied_by* applied that made the Bot ``scout``, as its apply leaves it."""
    before = {"exists": False, "inherited_auto_approve": []}
    kind = catalog.KIND_CREWMATE_CREATE
    params = catalog.validate_params(kind, {"name": "scout", "goal": "watch prod"})
    record = store.propose(
        slot_key="chat-1",
        session_key="dashboard:chat-1",
        kind=kind,
        params=params,
        reason="make scout",
        preview=catalog.build_preview(kind, params, before, {}),
        before=before,
        context={},
    )
    for index, evidence in enumerate(({"name": "scout", "member_id": "m-1"}, {})):
        store.begin_step(
            record,
            revision=record["revision"],
            op="apply",
            index=index,
            principal_id=applied_by if index == 0 else "",
        )
        store.record_success(record, op="apply", index=index, evidence=evidence)
    undo, reason = catalog.build_undo(
        kind,
        params,
        before,
        record["evidence"],
        catalog.applied_write_count(record["plan"]["apply"], len(record["evidence"])),
        {},
    )
    assert undo is not None, reason
    store.complete_apply(record, after=_MADE, undo=undo, undo_reason=reason)
    return store.public(record)


#: The teammate these requests come from, and another one.
SAM = ssm_principal("b0ae764d1587", "Sam").id
LEE = ssm_principal("ffffffffffff", "Lee").id
_MADE = {"exists": True, "member_id": "m-1", "revision": "r1"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("op", "path", "applied_by", "status"),
    [
        ("undo", "/api/agents/scout", SAM, 200),
        ("undo", "/api/agents/other", SAM, 409),
        ("apply", "/api/agents/scout", SAM, 403),
        ("undo", "/api/agents/scout", LEE, 403),
        ("undo", "/api/agents/scout", "", 403),
    ],
    ids=["own-card", "another-bot", "apply", "someone-elses-card", "applied-by-nobody-known"],
)
async def test_a_teammates_undo_reaches_the_bot_through_the_card_step(
    op: str,
    path: str,
    applied_by: str,
    status: int,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The card step admits the Undo, names the Bot, and the gate then lets it through."""
    store = CardStore(tmp_path / "cards.json")
    card = _bot_card(store, applied_by)
    assert "applied_by" not in card
    deleted: list[str] = []

    async def read_state(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return dict(_MADE)

    async def before_value(*_args: Any) -> None:
        return None

    @web.middleware
    async def as_teammate(request: web.Request, handler: Any) -> web.StreamResponse:
        _publish(request, "ssm")
        return await handler(request)

    async def delete(request: web.Request) -> web.Response:
        deleted.append(request[REQ_CARD_UNDO_CREWMATE_EXPECT])
        return web.json_response({"ok": True})

    monkeypatch.setattr(cards, "read_state", read_state)
    monkeypatch.setattr(card_routes, "_before_value", before_value)
    monkeypatch.setattr(card_routes, "_audit", lambda *_args: None)
    app = web.Application(middlewares=[as_teammate, card_routes.change_card_middleware])
    state = FakeState(store)
    state.owner_id = OWNER
    app["state"] = state
    teammate_gate.install(app)
    app.router.add_delete("/api/agents/{name}", delete)
    headers = {
        "X-Card-Id": card["id"],
        "X-Card-Revision": str(card["revision"]),
        "X-Card-Op": op,
        "X-Card-Step": "0",
    }
    async with TestClient(TestServer(app)) as client:
        response = await client.delete(path, headers=headers)
        assert response.status == status, await response.text()
    assert deleted == (["m-1"] if status == 200 else [])


@pytest.mark.parametrize(
    ("op", "own_card", "allowed"),
    [("undo", True, True), ("undo", False, False), ("apply", True, False)],
)
def test_a_card_plan_is_judged_whole_before_its_first_step(
    op: str, own_card: bool, allowed: bool
) -> None:
    """The Undo of a scheduled Bot deletes the schedule first; the Bot decides both."""
    schedule = {"method": "DELETE", "path": "/api/crons/j1"}
    bot = {"method": "DELETE", "path": "/api/agents/scout"}
    assert teammate_may_run_plan([schedule, bot], op, own_card=own_card) is allowed
    assert teammate_may_run_plan([schedule], op, own_card=own_card)
    folder = {"method": "DELETE", "path": "/api/artifact-folders/f1?delete_contents=true"}
    assert not teammate_may_run_plan([schedule, folder], op, own_card=own_card)


def test_a_teammate_answers_and_ends_an_owner_action_but_makes_no_standing_grant() -> None:
    def may(path: str) -> bool:
        return teammate_may_run_plan([{"method": "POST", "path": path}], "apply", own_card=False)

    assert may("/api/owner-actions/perform") and may("/api/owner-actions/grants/revoke")
    assert not may("/api/owner-actions/grants")
    assert owner_rule_for("GET", "/api/owner-actions/grants") is None


@pytest.mark.asyncio
async def test_someone_elses_scheduled_bot_undo_stops_before_the_schedule_goes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = CardStore(tmp_path / "cards.json")
    card = _bot_card(store, LEE)
    record = store.get(card["id"])
    record["plan"]["undo"].insert(0, {"method": "DELETE", "path": "/api/crons/j1", "body": None})
    monkeypatch.setattr(card_routes, "_audit", lambda *_args: None)
    reached: list[str] = []

    @web.middleware
    async def as_teammate(request: web.Request, handler: Any) -> web.StreamResponse:
        _publish(request, "ssm")
        return await handler(request)

    async def delete(request: web.Request) -> web.Response:
        reached.append(request.path)
        return web.json_response({"ok": True})

    app = web.Application(middlewares=[as_teammate, card_routes.change_card_middleware])
    state = FakeState(store)
    state.owner_id = OWNER
    app["state"] = state
    teammate_gate.install(app)
    app.router.add_delete("/api/crons/{job_id}", delete)
    headers = {
        "X-Card-Id": card["id"],
        "X-Card-Revision": str(card["revision"]),
        "X-Card-Op": "undo",
        "X-Card-Step": "0",
    }
    async with TestClient(TestServer(app)) as client:
        response = await client.delete("/api/crons/j1", headers=headers)
        assert response.status == 403
        assert (await response.json())["code"] == "owner_only"
    assert reached == []


def test_every_editable_safety_key_is_the_owners() -> None:
    """The settings page names why it holds a key back; a safety reason is an owner's one."""
    safety = {
        settings.WHY_SAFETY,
        settings.WHY_SIGN_IN,
        settings.WHY_REACH,
        settings.WHY_SHARE,
    }
    editable = {key for key, why in settings.READONLY_REASONS.items() if why in safety} & set(
        _EDITABLE_CONFIG
    )
    assert "skills.approval_required" in editable
    assert {key for key in editable if owner_rule_for_config_key(key) is None} == set()


def test_the_loops_on_schedule_switch_is_the_owners() -> None:
    """Off, new loops arm on the old engine, whose wakes take the chat's mode: which
    rights the Crew's wakes run with is the owner's to choose."""
    rule = owner_rule_for_config_key("channel_servers.loops_on_schedule")
    assert rule is not None and rule.action == "config.security"


def test_the_wake_policy_at_claim_switch_is_the_owners() -> None:
    """When a schedule's wake is judged against policy is the owner's to choose."""
    rule = owner_rule_for_config_key("channel_servers.wake_policy_at_claim")
    assert rule is not None and rule.action == "config.security"


def test_the_missed_minute_at_start_switch_is_the_owners() -> None:
    """Whether a schedule missed just before a start still wakes its chat is the owner's."""
    rule = owner_rule_for_config_key("channel_servers.missed_minute_at_start")
    assert rule is not None and rule.action == "config.security"


def test_the_patrol_wake_outbox_switch_is_the_owners() -> None:
    """Whether a conductor's patrol wake waits on disk and is sent after a restart."""
    rule = owner_rule_for_config_key("channel_servers.patrol_wake_outbox")
    assert rule is not None and rule.action == "config.security"


def test_a_row_its_handler_holds_still_passes_the_owner_gate() -> None:
    """The handler also admits this machine's own tailnet user, which a path cannot tell."""
    request = make_mocked_request(
        "POST", "/api/shared-crew/ssm/invites", app={"state": SimpleNamespace(owner_id=OWNER)}
    )
    _publish(request, "ssm")
    assert not is_owner_only_for_teammates(request)
    assert is_owner_dashboard_request(request)


def test_every_action_the_dashboard_asks_about_is_a_row() -> None:
    """A misspelt action is on no list, so its control would never be held."""
    src = Path(__file__).resolve().parents[1] / "website" / "src"
    asked = {
        action
        for path in src.rglob("*.ts*")
        if ".test." not in path.name
        for action in re.findall(
            r"""(?:useOwnerOnlyAction\('|<OwnerOnly action=")([a-z_.]+)""",
            path.read_text(encoding="utf-8"),
        )
    }
    assert asked, "the dashboard asks about no action: has the hook been renamed?"
    assert asked <= set(owner_only_actions())


def test_a_teammates_steer_ends_the_runs_chat_mode_because_its_row_says_so() -> None:
    """``subagent.steer_keeps_chat_mode`` is the one place this is held back: the steer
    route stays open, and ``deny_override.asked_work_follows`` asks the row. Without the
    row a teammate's steer would keep the mode, as the owner's does."""
    from kiro_crew.dashboard.deny_override import steer_keeps_following
    from kiro_crew.shared_crew import teammate_rules

    rule = owner_rule_for("POST", "/api/spawn/run-1/steer")
    assert rule is not None and rule.action == teammate_rules.STEER_KEEPS_CHAT_MODE
    assert rule.reason is Reason.SECURITY
    assert rule.held_in == "kiro_crew.dashboard.deny_override"

    def steer(who: str) -> bool:
        request = make_mocked_request(
            "POST", "/api/spawn/run-1/steer", app={"state": SimpleNamespace(owner_id=OWNER)}
        )
        _publish(request, who)
        return steer_keeps_following(request, request.app["state"])

    assert steer("owner") is True
    assert steer("ssm") is False
    without = {
        k: v
        for k, v in teammate_rules._BY_ACTION.items()
        if k != teammate_rules.STEER_KEEPS_CHAT_MODE
    }
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(teammate_rules, "_BY_ACTION", without)
        assert steer("ssm") is True
        assert steer("owner") is True


#: What a teammate asks of a job: the request, and whether a routine keeps it for the owner.
_JOB_ASKS = {
    "trust": ("PATCH", "", {"approval_mode": "trust"}, True),
    "run": ("POST", "/run", {}, True),
    "resume": ("POST", "/enable", {"enabled": True}, True),
    "off trust": ("PATCH", "", {"approval_mode": ""}, False),
    "rename": ("PATCH", "", {"name": "Morning notes"}, False),
    "pause": ("POST", "/enable", {"enabled": False}, False),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("asks", list(_JOB_ASKS))
@pytest.mark.parametrize("who", ["owner", *TEAMMATES])
@pytest.mark.parametrize("routine", [True, False])
async def test_a_routine_is_the_owners_to_start_and_to_trust(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asks: str, who: str, routine: bool
) -> None:
    """``routines.start``: a routine works in the owner's apps. Another job stays open."""
    method, path, body, owners = _JOB_ASKS[asks]
    app, job = _crons(tmp_path, monkeypatch, who, routine)
    rule = owner_rule_for(method, f"/api/crons/{job.id}{path}")
    assert rule is not None and rule.action == "routines.start"
    assert rule.reason is Reason.SECURITY
    app["state"].crons.enable_job(job.id, enabled=asks != "resume")
    async with TestClient(TestServer(app)) as client:
        response = await client.request(method, f"/api/crons/{job.id}{path}", json=body)
        answer = await response.json()
    if routine and owners and who != "owner":
        assert (response.status, answer["code"]) == (403, "owner_only")
        assert not app["state"].crons.trigger_run.called
        kept = app["state"].crons.get_job(job.id)
        assert (kept.approval_mode, kept.enabled) == ("", asks != "resume")
    else:
        assert response.status == 200, answer


def test_of_a_cards_steps_only_those_on_a_job_are_left_to_their_handler() -> None:
    def may(method: str, path: str, op: str = "apply") -> bool:
        return teammate_may_run_plan([{"method": method, "path": path}], op, own_card=False)

    assert may("PATCH", "/api/crons/j1") and may("POST", "/api/crons/j1/run")
    assert may("POST", "/api/crons/j1/enable") and may("DELETE", "/api/crons/j1", "undo")
    # A row of a job that is no routine's, and every other row its own handler holds.
    assert not may("PUT", "/api/crons/j1/secrets") and not may("PUT", "/api/crons/j1/deny-rules")
    for rule in OWNER_RULES:
        if rule.held_in and rule.paths and rule.action != "routines.start":
            method = next(
                m for m in ("POST", "PUT", "DELETE", "GET") if rule.covers(m, rule.paths[0])
            )
            assert not may(method, rule.paths[0]), rule.action


@pytest.mark.asyncio
@pytest.mark.parametrize("who", ["owner", *TEAMMATES])
@pytest.mark.parametrize(
    ("routine", "extra", "applies"),
    [
        (False, {}, True),
        # Other words on a card end a routine, also as the owner presses it: an agent wrote them.
        (True, {}, True),
        (True, {"approval_mode": "trust"}, False),
        (False, {"approval_mode": "trust"}, True),
    ],
)
async def test_an_update_card_reaches_the_job_as_the_teammate_who_pressed_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    who: str,
    routine: bool,
    extra: Any,
    applies: bool,
) -> None:
    """The step is the teammate's own request, so the job's handler sees who asks."""
    app, job = _crons(tmp_path, monkeypatch, who, routine)
    app.middlewares.append(card_routes.change_card_middleware)
    store = CardStore(tmp_path / "cards.json")
    app["state"]._change_card_store = store
    monkeypatch.setattr(card_routes, "_audit", lambda *_args: None)
    kind = catalog.KIND_SCHEDULE_UPDATE
    params = catalog.validate_params(kind, {"id": job.id, "fields": {"message": "Read it."}})
    before = await change_cards_readers.read_state(kind, params, [], state=app["state"], app=app)
    card = store.propose(
        slot_key="chat-1",
        session_key="dashboard:chat-1",
        kind=kind,
        params=params,
        reason="new words",
        preview=catalog.build_preview(kind, params, before, {}),
        before=before,
        context={},
    )
    step = card["plan"]["apply"][0]
    # No card can carry an approval mode; the handler would refuse it there as well.
    step["body"].update(extra)
    headers = {
        "X-Card-Id": card["id"],
        "X-Card-Revision": str(card["revision"]),
        "X-Card-Op": "apply",
        "X-Card-Step": "0",
    }
    async with TestClient(TestServer(app)) as client:
        response = await client.patch(step["path"], json=step["body"], headers=headers)
        answer = await response.json()
    now = app["state"].crons.get_job(job.id)
    if applies or who == "owner":
        assert response.status == 200, answer
        assert now.message == "Read it." and not now.works_in_apps
    else:
        assert (response.status, answer["code"]) == (403, "owner_only")
        assert now.message == "Write it." and now.works_in_apps and not now.approval_mode


@pytest.mark.asyncio
@pytest.mark.parametrize("asks", ["run", "resume"])
@pytest.mark.parametrize("wrote", ["the owner", "a teammate"])
async def test_an_agent_starts_no_routine_on_a_teammates_words(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asks: str, wrote: str
) -> None:
    """``cron_trigger`` reaches the run route, and ``cron_resume`` the tools route."""
    app, job = _crons(tmp_path, monkeypatch, "agent", True)
    app["state"].crons.enable_job(job.id, enabled=asks == "run")
    slot = SimpleNamespace(
        key="chat-1",
        running=True,
        _turn_teammate_sent=wrote == "a teammate",
        _turn_teammate_who=("tailscale:42",),
        _turn_contributors=(),
    )
    app["state"].get_slot = lambda key: slot if key == "chat-1" else None
    headers = {"X-Session-Key": "dashboard:chat-1"}
    async with TestClient(TestServer(app)) as client:
        if asks == "run":
            response = await client.post(f"/api/crons/{job.id}/run", headers=headers)
            assert response.status == (200 if wrote == "the owner" else 403), await response.text()
        else:
            # As a tool takes an id, with what its own check strips.
            tool = {"name": "cron_resume", "arguments": {"job_id": f" {job.id}\u200b"}}
            response = await client.post("/api/crons/tools", json=tool, headers=headers)
            said = (await response.json())["result"]
            assert ("only the owner" in said) is (wrote == "a teammate")
            assert CronService(base_dir=config_dir()).get_job(job.id).enabled is (
                wrote == "the owner"
            )


def _crons(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, who: str, routine: bool) -> Any:
    """The job routes over a real store with one job, paused for a resume, for *who*."""
    from kiro_crew import member_memory_auth

    async def store(_request: Any, _state: Any, _operation: str) -> Any:
        return "", None

    @web.middleware
    async def as_who(request: web.Request, handler: Any) -> web.StreamResponse:
        if who == "agent":
            request["internal_auth"] = True
        else:
            _publish(request, who)
        return await handler(request)

    monkeypatch.setattr(cron, "resolve_lesson_memory_store", store)
    monkeypatch.setattr(
        member_memory_auth, "memory_request_identity", lambda _r: ("dashboard:chat-1", True)
    )
    crons = CronService(base_dir=config_dir())
    job = crons.add_job(
        "Notes",
        "Write it.",
        cron_expr="0 9 * * *",
        works_in_apps=routine,
        session_key="dashboard:chat-1",
    )
    crons.trigger_run = MagicMock(return_value=True)  # type: ignore[method-assign]
    app = web.Application(middlewares=[as_who])
    app["state"] = _make_state(tmp_path / "log")
    app["state"].crons, app["state"].owner_id = crons, OWNER
    teammate_gate.install(app)
    app.router.add_patch("/api/crons/{job_id}", cron.api_cron_update)
    app.router.add_post("/api/crons/tools", cron.api_cron_tools)
    # Past the guard for a Bot's private memory, which this caller has none of.
    app.router.add_post("/api/crons/{job_id}/run", inspect.unwrap(cron.api_cron_run))
    app.router.add_post("/api/crons/{job_id}/enable", cron.api_cron_enable)
    return app, job
