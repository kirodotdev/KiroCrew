"""``ctx.turns.run_oneshot(on_behalf_of=request)``: a one-shot a person's click waits on.

Seam level 26. A former built-in's AI route charged its one-shot to the person who
clicked and opened the session at that person's priority, by private name. The seam
reads both from the request the app's route is answering, by the gateway's own rules
(``admission_gate.actor_budget`` and ``request_priority.owner_start_priority``), so the
app chooses neither. What is pinned: without a request nothing changes (Crew
automation, the default background start); with one the person's budget is charged and
the dashboard's priority for that request is the start's; the spawn ceiling, the tool
rejection and the destroy still hold; and anything but an aiohttp request is refused
before a session is touched.

Every manager here is a recorder; no real session, provider or gate runs.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp.test_utils import make_mocked_request

from kiro_crew import llm_helpers
from kiro_crew.apps import agent_turn_sdk
from kiro_crew.apps.agent_turn_sdk import AgentTurnRefused, AgentTurnSDK
from kiro_crew.dashboard.handlers import source_providers
from kiro_crew.platform import governance_profiles
from kiro_crew.shared_crew import admission_gate, turn_gate
from kiro_crew.shared_crew.admission import OperationKind
from kiro_crew.shared_crew.contracts import Principal
from kiro_crew.start_priority import StartPriority

APP = "turn-probe"
#: Names a hang only; every awaited turn here finishes on its own signal.
_BOUND = 30.0


class _Manager:
    """Records each call, with the keywords ``get_or_create`` was given."""

    def __init__(self) -> None:
        self.events: list[tuple[Any, ...]] = []
        self.opened: list[dict[str, Any]] = []
        self.agents: dict[str, str] = {}

    async def get_or_create(self, key: str, agent: str | None = None, **kwargs: Any):
        self.events.append(("get_or_create", key))
        self.opened.append(dict(kwargs))
        self.agents[key] = agent or ""
        return object(), True, False

    def get_agent(self, key: str) -> str:
        return self.agents.get(key, "")

    def release(self, key: str) -> None:
        self.events.append(("release", key))

    async def destroy(self, key: str) -> None:
        self.events.append(("destroy", key))


@pytest.fixture(autouse=True)
def _host_default(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(agent_turn_sdk, "_default_agent", lambda: "host-default")


@pytest.fixture
def streamed(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    async def _stream(provider: Any, message: str, **kwargs: Any) -> str:
        calls.append({"message": message, **kwargs})
        return "reply"

    monkeypatch.setattr(llm_helpers, "stream_and_collect", _stream)
    return calls


@pytest.fixture
def admitted(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    async def _admit(work: Any, **kwargs: Any) -> Any:
        calls.append(kwargs)
        return await work

    monkeypatch.setattr(turn_gate, "run_admitted_or_raise", _admit)
    return calls


def _owner(monkeypatch: pytest.MonkeyPatch, *, is_owner: bool) -> list[Any]:
    """Answer the dashboard's owner gate with *is_owner*; record the requests it read."""
    asked: list[Any] = []

    def _gate(request: Any) -> bool:
        asked.append(request)
        return is_owner

    monkeypatch.setattr(source_providers, "is_owner_dashboard_request", _gate)
    return asked


def _request() -> Any:
    return make_mocked_request("POST", f"/api/apps/{APP}/issue-ai")


def _oneshot(manager: _Manager, **kwargs: Any) -> str:
    sdk = AgentTurnSDK(APP, lambda: manager)
    return asyncio.run(asyncio.wait_for(sdk.run_oneshot("p", label="triage", **kwargs), _BOUND))


def test_control_without_a_request_the_oneshot_stays_crew_automation(streamed, admitted):
    manager = _Manager()
    assert _oneshot(manager) == "reply"

    (admission,) = admitted
    assert admission["budget_key"] == ""
    assert admission["automation"] is True
    assert admission["operation"] is OperationKind.BACKGROUND
    assert manager.opened == [{"crew_agent": ""}]


def test_the_oneshot_is_charged_to_the_person_who_made_the_request(monkeypatch, streamed, admitted):
    _owner(monkeypatch, is_owner=False)
    charged: list[Any] = []

    def _budget(request: Any, **kwargs: Any) -> str:
        charged.append((request, kwargs))
        return "principal:person-1"

    monkeypatch.setattr(admission_gate, "actor_budget", _budget)
    request = _request()
    assert _oneshot(_Manager(), on_behalf_of=request) == "reply"

    assert charged == [(request, {})]
    (admission,) = admitted
    assert admission["budget_key"] == "principal:person-1"
    # The admission class and the tool rule are the seam's, not the request's.
    assert admission["operation"] is OperationKind.BACKGROUND
    assert streamed[0]["approval_policy"] is llm_helpers.ToolApprovalPolicy.REJECT_ALL


def test_a_request_that_names_no_person_is_charged_to_the_bounded_unknown_bucket(
    monkeypatch, streamed, admitted
):
    _owner(monkeypatch, is_owner=False)
    _oneshot(_Manager(), on_behalf_of=_request())
    assert admitted[0]["budget_key"] == Principal.unknown().id


@pytest.mark.parametrize(
    ("is_owner", "priority"),
    [(True, StartPriority.FOREGROUND), (False, StartPriority.BACKGROUND)],
)
def test_the_start_takes_the_priority_the_dashboard_gives_that_request(
    monkeypatch, streamed, admitted, is_owner, priority
):
    asked = _owner(monkeypatch, is_owner=is_owner)
    request = _request()
    manager = _Manager()
    _oneshot(manager, on_behalf_of=request)

    assert asked == [request]
    assert manager.opened == [{"crew_agent": "", "start_priority": priority}]
    key = admitted[0]["session_key"]
    assert manager.events == [("get_or_create", key), ("release", key), ("destroy", key)]


@pytest.mark.parametrize(
    "not_a_request",
    [{"app": "x"}, "request", SimpleNamespace(headers={}), 42],
)
def test_anything_but_a_request_is_refused_before_a_session_is_touched(
    monkeypatch, streamed, admitted, not_a_request
):
    asked = _owner(monkeypatch, is_owner=True)
    manager = _Manager()
    with pytest.raises(TypeError, match="on_behalf_of"):
        _oneshot(manager, on_behalf_of=not_a_request)
    assert manager.events == [] and admitted == [] and streamed == [] and asked == []


def test_the_spawn_ceiling_still_refuses_a_oneshot_made_for_a_person(
    monkeypatch, streamed, admitted
):
    _owner(monkeypatch, is_owner=True)

    def _permits(scope: str, item: str = "", **kwargs: Any) -> Any:
        return SimpleNamespace(permitted=False, reason="denies spawn")

    monkeypatch.setattr(governance_profiles, "governance_permits", _permits)
    manager = _Manager()
    with pytest.raises(AgentTurnRefused, match="spawn policy"):
        _oneshot(manager, on_behalf_of=_request())
    assert manager.events == [] and admitted == [] and streamed == []
