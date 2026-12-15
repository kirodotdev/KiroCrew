"""An older install gets its host-exec grant only from the owner's yes.

The record (``apps/dev-fleet/installed.json``) says Dev Fleet is on but no grant
exists. An agent's pod tool call then asks the gateway, through the App Kit context's
``ctx.lifecycle.request_host_exec_grant`` (``grant_card``), and the gateway raises one
person-only approval card in the dashboard. These pin the security line: only the
owner's own answer, given through the dashboard's decide route, writes the grant; a
decline, an unanswered card, a forged record, an answer no person gave (the bulk
resolver a Trust/YOLO sweep or a channel button uses) and a teammate's answer write
nothing. Every test drives the real pod tool route, the context core's own factory
builds for this app (``gateway_ctx``) and a real ``DashboardState``. The seam's own
gates, for any app, are pinned by ``test_app_host_exec_grant_card.py``.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from dev_fleet_host_fixtures import audit_rows_fixture  # noqa: F401 - fixture
from dev_fleet_host_fixtures import gateway_ctx_fixture  # noqa: F401 - fixture

from kiro_crew.apps import host_exec_grant_card as card_seam
from kiro_crew.apps.builtins.dev_fleet import _host, agent_pod_api, agent_tools, grant_card
from kiro_crew.apps.host_exec_grants import host_exec_granted
from kiro_crew.dashboard.handlers.sessions import api_approval_resolve
from kiro_crew.shared_crew.contracts import (
    ACTOR_REQUEST_KEY,
    ActorContext,
    Principal,
    PrincipalKind,
    Transport,
)
from kiro_crew.shared_crew.owner import owner_principal
from kiro_crew.testing.wait import async_wait_until

SLOT = "dashboard:selected"
OPERATION = "dev-fleet.host_exec_grant"


@pytest.fixture(autouse=True)
def _hermetic_home(tmp_path, _floor_monkeypatch):
    """The data home the record and the grant live in; the suite conftest forgets the
    seam's open cards and remembered no's around every test."""
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    st = _make_state(tmp_path)
    st.broadcast_ws = MagicMock()
    st.push_slots_update = MagicMock()
    st.owner_id = ""
    return st


@pytest.fixture
def enabled_record(tmp_path) -> None:
    """``installed.json`` says enabled -- what an older install and a forger both have."""
    from kiro_crew.apps.manager import is_app_enabled

    app = tmp_path / "apps" / "dev-fleet"
    app.mkdir(parents=True)
    (app / "installed.json").write_text(
        '{"name":"dev-fleet","version":"1","enabled":true,"origin":"builtin"}',
        encoding="utf-8",
    )
    assert is_app_enabled("dev-fleet") is True
    assert host_exec_granted("dev-fleet") is False


@pytest.fixture
def pod_work(monkeypatch) -> list[Any]:
    """The pod verb, recorded: it runs only once the gate passes."""
    calls: list[Any] = []

    async def _down(body: Any) -> web.Response:
        calls.append(body)
        return web.json_response({"ok": True})

    monkeypatch.setattr(agent_pod_api, "pod_down_response", _down)
    return calls


class _App(dict):
    pass


class _ToolReq:
    """``POST /api/apps/dev-fleet/agent-tools`` as the registry hands it to the route."""

    def __init__(self, state: Any, tool: str = "pod_down") -> None:
        self.remote = "127.0.0.1"
        self._data = {"internal_auth": True}
        self._body = {"tool": tool, "arguments": {"worktree": "w"}}
        self.can_read_body = True
        self.query: dict[str, str] = {}
        self.path = "/api/apps/dev-fleet/agent-tools"
        self.transport = None
        self.headers = {"X-Session-Key": SLOT}
        self.app = _App(state=state)

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    async def json(self) -> Any:
        return self._body


def _text(resp: web.Response) -> str:
    return json.loads(resp.body.decode())["text"]


def _cards(state: Any) -> list[dict[str, Any]]:
    prefix = f"{card_seam.APPROVAL_ID_PREFIX}dev-fleet-"
    return [r for aid, r in state._pending_approvals.items() if aid.startswith(prefix)]


async def _card(state: Any) -> dict[str, Any]:
    await async_wait_until(lambda: _cards(state), describe=lambda: "no grant card was raised")
    return _cards(state)[0]


def _decide_app(state: Any, principal: Principal, internal: bool = False) -> web.Application:
    @web.middleware
    async def _person(request: web.Request, handler: Any) -> web.StreamResponse:
        if internal:
            request["internal_auth"] = True
        else:
            request["app"] = ""
            request["user"] = "local-app"
        request[ACTOR_REQUEST_KEY] = ActorContext(
            principal=principal, request_id="r", transport=Transport.HTTP
        )
        return await handler(request)

    app = web.Application(middlewares=[_person])
    app["state"] = state
    app.router.add_post("/api/approvals/{id}/{action}", api_approval_resolve)
    return app


async def _decide(
    state: Any, card: dict[str, Any], action: str, principal: Principal, internal: bool = False
) -> int:
    async with TestClient(TestServer(_decide_app(state, principal, internal))) as client:
        resp = await client.post(
            f"/api/approvals/{card['id']}/{action}",
            params={"origin": "coordinator", "slot": card["slot"], "instance": card["instance"]},
            json={},
        )
        return resp.status


async def _call(state: Any) -> "asyncio.Task[web.Response]":
    return asyncio.get_running_loop().create_task(agent_tools.handle_agent_tool(_ToolReq(state)))  # type: ignore[arg-type]


def _teammate() -> dict[str, Any]:
    teammate = Principal(id="p_teammate", kind=PrincipalKind.HUMAN)
    return {
        ACTOR_REQUEST_KEY: ActorContext(
            principal=teammate, request_id="t", transport=Transport.HTTP
        )
    }


def _card_rows(rows: list[dict]) -> list[tuple[str, str]]:
    return [(r["outcome"], r.get("error", "")) for r in rows if r["operation"] == OPERATION]


@pytest.mark.asyncio
async def test_the_owners_yes_writes_the_grant_and_the_call_proceeds(
    state, enabled_record, pod_work
) -> None:
    task = await _call(state)
    card = await _card(state)
    assert card["person_only"] is True
    assert card["slot"] == "selected"
    assert card["source"] == "dev-fleet"
    assert card["id"].startswith(f"{card_seam.APPROVAL_ID_PREFIX}dev-fleet-")
    # The gateway writes the title and closes the detail line; the app writes the rest.
    assert card["tool"] == card_seam.CARD_TITLE.format(app="dev-fleet")
    assert card["tool_input"] == grant_card.CARD_TEXT
    assert card["tool_purpose"] == (
        f"{grant_card.CARD_PURPOSE} {card_seam.CARD_GUARD.format(app='dev-fleet')}"
    )

    assert await _decide(state, card, "approve", owner_principal()) == 200
    resp = await task

    assert host_exec_granted("dev-fleet") is True
    assert pod_work == [{"worktree": "w"}]
    assert _text(resp) == "Pod `w` is stopped and its data directory reclaimed."


@pytest.mark.asyncio
async def test_the_owners_no_writes_nothing_and_is_not_asked_again(
    state, enabled_record, pod_work
) -> None:
    task = await _call(state)
    card = await _card(state)
    assert await _decide(state, card, "reject", owner_principal()) == 200
    text = _text(await task)

    assert host_exec_granted("dev-fleet") is False
    assert pod_work == []
    assert text.startswith("Error: pod down 'w' failed [app_not_enabled]: Turn the Dev Fleet app")

    # A looping agent does not raise a second card after the person's no.
    text = _text(await agent_tools.handle_agent_tool(_ToolReq(state)))  # type: ignore[arg-type]
    assert "[app_not_enabled]" in text
    assert _cards(state) == []


@pytest.mark.asyncio
async def test_a_teammates_no_keeps_nothing(state, enabled_record, pod_work) -> None:
    """Only the owner's no is kept: after a teammate's, the next call asks the owner
    again, and the owner's yes on that card writes the grant."""
    from kiro_crew.shared_crew import decisions as shared_decisions

    task = await _call(state)
    card = await _card(state)
    shared_decisions.resolve_state_approval(state, _teammate(), card["id"], False, "rejected", "t1")
    await task
    assert host_exec_granted("dev-fleet") is False

    second = await _call(state)
    again = await _card(state)
    assert again["id"] != card["id"]
    assert await _decide(state, again, "approve", owner_principal()) == 200
    await second

    assert host_exec_granted("dev-fleet") is True
    assert pod_work == [{"worktree": "w"}]


@pytest.mark.asyncio
async def test_an_unanswered_card_writes_nothing_and_only_one_card_is_open(
    state, enabled_record, pod_work, monkeypatch
) -> None:
    monkeypatch.setattr(grant_card, "ANSWER_WAIT_SECS", 0)  # the owner never answers: no wait
    first = _text(await agent_tools.handle_agent_tool(_ToolReq(state)))  # type: ignore[arg-type]
    second = _text(await agent_tools.handle_agent_tool(_ToolReq(state)))  # type: ignore[arg-type]

    assert grant_card.ASKED_TEXT in first and grant_card.ASKED_TEXT in second
    card = await _card(state)
    assert len(_cards(state)) == 1
    assert host_exec_granted("dev-fleet") is False
    assert pod_work == []

    # The card expires unanswered: still nothing written.
    pending = card_seam._pending["dev-fleet"]
    state.resolve_state_approval(card["id"], False)
    assert await pending is False
    assert host_exec_granted("dev-fleet") is False


@pytest.mark.asyncio
async def test_a_yes_no_person_gave_writes_nothing(state, enabled_record, pod_work) -> None:
    """The bare resolver a Trust/YOLO sweep, auto-approval or a channel button uses
    settles the card with no verified person behind it: no grant."""
    task = await _call(state)
    card = await _card(state)
    assert state.resolve_approval(card["id"], True) is True
    text = _text(await task)

    assert host_exec_granted("dev-fleet") is False
    assert pod_work == []
    assert "[app_not_enabled]" in text


@pytest.mark.asyncio
async def test_a_teammates_yes_writes_nothing(state, enabled_record, pod_work) -> None:
    from kiro_crew.shared_crew import decisions as shared_decisions

    task = await _call(state)
    card = await _card(state)
    reply = shared_decisions.resolve_state_approval(
        state, _teammate(), card["id"], True, "approved", "t1"
    )
    assert reply is not None and reply[0] == 200
    await task

    assert host_exec_granted("dev-fleet") is False
    assert pod_work == []


@pytest.mark.asyncio
async def test_an_internal_secret_callers_yes_writes_nothing(
    state, enabled_record, pod_work
) -> None:
    """A local process holding the internal secret (an MCP server an agent drives)
    answers as the system principal, never the owner, even with the card's target."""
    from kiro_crew.shared_crew.identity import INTERNAL_COMPONENT

    task = await _call(state)
    card = await _card(state)
    await _decide(state, card, "approve", Principal.system(INTERNAL_COMPONENT), internal=True)
    await task

    assert host_exec_granted("dev-fleet") is False
    assert pod_work == []


@pytest.mark.asyncio
async def test_a_disable_before_the_answer_wins(state, enabled_record, pod_work, tmp_path) -> None:
    task = await _call(state)
    card = await _card(state)
    (tmp_path / "apps" / "dev-fleet" / "installed.json").write_text(
        '{"name":"dev-fleet","version":"1","enabled":false,"origin":"builtin"}',
        encoding="utf-8",
    )
    assert await _decide(state, card, "approve", owner_principal()) == 200
    await task

    assert host_exec_granted("dev-fleet") is False
    assert pod_work == []


def test_the_grant_is_written_under_the_record_lock(
    enabled_record, audit_rows, monkeypatch
) -> None:
    """``disable_app`` holds the same lock, so it cannot land between check and write."""
    from kiro_crew.apps import host_exec_grants, manager_records

    held: list[int] = []

    def _grant(name: str) -> bool:
        held.append(getattr(manager_records._record_lock_state, "held", {}).get(name, 0))
        return True

    monkeypatch.setattr(host_exec_grants, "grant_host_exec", _grant)
    assert card_seam._grant_if_still_allowed("dev-fleet", "approval=x") == ("allowed", "")
    assert held == [1]


@pytest.mark.asyncio
async def test_a_policy_that_denies_dev_fleet_raises_no_card_and_writes_nothing(
    state, enabled_record, pod_work, monkeypatch, audit_rows
) -> None:
    """The governance check ``enable_app`` applies holds for the card too."""
    from kiro_crew.apps import manager

    monkeypatch.setattr(manager, "_app_activation_denied", lambda _n: "denied by policy")
    text = _text(await agent_tools.handle_agent_tool(_ToolReq(state)))  # type: ignore[arg-type]
    assert "[app_not_enabled]" in text
    assert _cards(state) == []
    assert _card_rows(audit_rows) == [("denied", card_seam.GOVERNANCE_DENIED)]
    assert card_seam._grant_if_still_allowed("dev-fleet", "approval=x") == (
        "denied",
        card_seam.GOVERNANCE_DENIED,
    )
    assert host_exec_granted("dev-fleet") is False
    assert pod_work == []


@pytest.mark.asyncio
async def test_a_no_given_while_a_call_waits_on_its_lookup_raises_no_second_card(
    state, enabled_record, pod_work, monkeypatch
) -> None:
    """The remembered no is read again after the lookup's await."""

    def _owner_says_no_meanwhile(app: str) -> str:
        card_seam._declined.add(app)
        return ""

    monkeypatch.setattr(card_seam, "_refusal", _owner_says_no_meanwhile)
    text = _text(await agent_tools.handle_agent_tool(_ToolReq(state)))  # type: ignore[arg-type]
    assert "[app_not_enabled]" in text
    assert _cards(state) == []
    assert pod_work == []


@pytest.mark.asyncio
async def test_a_grant_written_while_a_call_waits_raises_no_second_card(
    state, enabled_record, pod_work, monkeypatch
) -> None:
    """A yes on an earlier card lands while this call awaits its checks: no new card."""
    from kiro_crew.apps.host_exec_grants import grant_host_exec

    def _owner_said_yes_meanwhile(app: str) -> str:
        grant_host_exec(app)
        return ""

    monkeypatch.setattr(card_seam, "_refusal", _owner_said_yes_meanwhile)
    resp = await agent_tools.handle_agent_tool(_ToolReq(state))  # type: ignore[arg-type]
    assert _cards(state) == []
    assert pod_work == [{"worktree": "w"}]
    assert _text(resp) == "Pod `w` is stopped and its data directory reclaimed."


@pytest.mark.asyncio
async def test_an_app_never_enabled_raises_no_card(state, pod_work) -> None:
    """A fresh install with Dev Fleet off keeps today's refusal, and nobody is asked."""
    text = _text(await agent_tools.handle_agent_tool(_ToolReq(state)))  # type: ignore[arg-type]
    assert "[app_not_enabled]" in text
    assert _cards(state) == []
    assert pod_work == []


# The ask is the bound context's own


@pytest.mark.asyncio
async def test_the_card_is_asked_through_the_contexts_lifecycle(
    state, enabled_record, pod_work, gateway_ctx, monkeypatch
) -> None:
    """The ask is the bound context's own, with the app's two lines and its wait."""
    asked: list[tuple[Any, ...]] = []

    async def _ask(request: Any, *, text: str, purpose: str, wait_secs: float) -> str:
        asked.append((request, text, purpose, wait_secs))
        return "asked"

    monkeypatch.setattr(gateway_ctx.lifecycle, "request_host_exec_grant", _ask)
    request = _ToolReq(state)
    text = _text(await agent_tools.handle_agent_tool(request))  # type: ignore[arg-type]

    assert asked == [
        (request, grant_card.CARD_TEXT, grant_card.CARD_PURPOSE, grant_card.ANSWER_WAIT_SECS)
    ]
    assert grant_card.ASKED_TEXT in text
    assert _cards(state) == []
    assert pod_work == []


@pytest.mark.asyncio
@pytest.mark.parametrize("bound", ["none", "level 73"])
async def test_no_card_without_a_context_at_level_74(
    state, enabled_record, gateway_ctx, monkeypatch, bound
) -> None:
    """With no context bound, or one older than the seam, nobody is asked."""
    if bound == "none":
        monkeypatch.setattr(_host, "_ctx", None)
    else:
        monkeypatch.setattr(gateway_ctx, "sdk_level", 73)
    assert await grant_card.ask_owner_for_grant(_ToolReq(state)) == ""
    assert _cards(state) == []
    assert host_exec_granted("dev-fleet") is False


@pytest.mark.asyncio
async def test_a_seam_that_raises_asks_nobody(
    state, enabled_record, pod_work, gateway_ctx, monkeypatch
) -> None:
    async def _boom(*_a: Any, **_k: Any) -> str:
        raise RuntimeError("seam failed")

    monkeypatch.setattr(gateway_ctx.lifecycle, "request_host_exec_grant", _boom)
    resp = await agent_tools.handle_agent_tool(_ToolReq(state))  # type: ignore[arg-type]
    assert resp.status == 200
    assert "[app_not_enabled]" in _text(resp)
    assert _cards(state) == []
    assert pod_work == []


@pytest.mark.asyncio
async def test_the_card_rows_are_the_contexts(state, enabled_record, pod_work, audit_rows) -> None:
    """Every decision is a row core writes for this app, the allowed one fail-closed."""
    task = await _call(state)
    card = await _card(state)
    assert await _decide(state, card, "approve", owner_principal()) == 200
    await task

    rows = [r for r in audit_rows if r["operation"] == OPERATION]
    assert _card_rows(rows) == [("asked", ""), ("allowed", "")]
    assert {(r["caller"], r["source"]) for r in rows} == {("app:dev-fleet", "app")}
    assert rows[0]["resources"] == f"approval={card['id']} slot=selected"
    assert rows[1]["resources"] == f"approval={card['id']}"
    assert rows[1]["critical"] is True


def test_the_card_lines_fit_the_gateways_limits() -> None:
    """The gateway takes both lines as they are, so the ask never raises on them."""
    assert card_seam.card_text(grant_card.CARD_TEXT, "text") == grant_card.CARD_TEXT
    assert card_seam.card_text(grant_card.CARD_PURPOSE, "purpose") == grant_card.CARD_PURPOSE
    assert card_seam.bounded_wait(grant_card.ANSWER_WAIT_SECS) == grant_card.ANSWER_WAIT_SECS
