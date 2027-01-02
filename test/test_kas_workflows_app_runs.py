"""An app reaches the Kiro Workflows runs of the chats it owns, and nothing else."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew.apps import permissions as app_permissions
from kiro_crew.dashboard import slot_ownership, tab_waits
from kiro_crew.dashboard.handlers import kas_workflows as handlers
from kiro_crew.kas_workflows import router as router_mod

APP = "spec-app"
APP_CHAT = "app-chat"
OTHER_APP_CHAT = "other-app-chat"
OWNER_CHAT = "owner-chat"
RUN = "wf_00000001"
OTHER_APP_RUN = "wf_00000002"
OWNER_RUN = "wf_00000003"
CHAT_OF_RUN = {RUN: APP_CHAT, OTHER_APP_RUN: OTHER_APP_CHAT, OWNER_RUN: OWNER_CHAT}

ONCE = {"optionId": "once", "kind": "allow_once"}
ALWAYS = {"optionId": "always", "kind": "allow_always"}
REJECT = {"optionId": "reject", "kind": "reject_once"}


class _Router:
    def __init__(self) -> None:
        self._pending: dict[str, Any] = {}
        self._questions: dict[str, Any] = {}
        self.revision = 7
        self.answered: list[tuple[str, str, bool]] = []
        self.questions_answered: list[str] = []
        self.controlled: list[tuple[str, str]] = []

    def hold(self, key: str, workflow_id: str, *, is_plan: bool = False) -> None:
        self._pending[key] = SimpleNamespace(
            workflow_id=workflow_id, is_plan=is_plan, options=(ONCE, ALWAYS, REJECT)
        )

    def ask(self, key: str, workflow_id: str) -> None:
        self._questions[key] = SimpleNamespace(workflow_id=workflow_id)

    def slot_of(self, workflow_id: str) -> str | None:
        return CHAT_OF_RUN.get(workflow_id)

    async def chat_of_run(self, workflow_id: str) -> str | None:
        return self.slot_of(workflow_id)

    def holds_run(self, workflow_id: str) -> bool:
        return workflow_id in CHAT_OF_RUN

    async def chat_runs(self, slot_key: str) -> list[dict[str, Any]]:
        return [{"workflowId": w} for w, chat in CHAT_OF_RUN.items() if chat == slot_key]

    def approvals(self) -> list[dict[str, Any]]:
        return [{"key": k, "workflowId": a.workflow_id} for k, a in self._pending.items()]

    def questions(self) -> list[dict[str, Any]]:
        return [{"key": k, "workflowId": q.workflow_id} for k, q in self._questions.items()]

    async def answer(self, key, option_id, *, standing=True, still=None) -> None:
        self.answered.append((key, option_id, standing))

    async def answer_question(self, key, answers, *, dismiss, owners, still) -> None:
        self.questions_answered.append(key)

    async def control(self, workflow_id, action, reason, *, owners) -> None:
        self.controlled.append((workflow_id, action))

    def run_row(self, workflow_id: str) -> dict[str, Any]:
        return {"workflowId": workflow_id}


class _State:
    def __init__(self) -> None:
        self._slots = {
            APP_CHAT: SimpleNamespace(key=APP_CHAT, _app=APP, linked_session_key=""),
            OTHER_APP_CHAT: SimpleNamespace(
                key=OTHER_APP_CHAT, _app="other-app", linked_session_key=""
            ),
            OWNER_CHAT: SimpleNamespace(key=OWNER_CHAT, _app="", linked_session_key=""),
        }

    def get_slot(self, name: str) -> Any:
        return self._slots.get(name)


@pytest.fixture
def world(monkeypatch):
    router = _Router()
    audited: list[tuple[str, str]] = []
    grant = {"granted": True}
    monkeypatch.setattr(router_mod, "_ROUTER", router)
    monkeypatch.setattr(
        "kiro_crew.config.KiroCrewConfig.load",
        staticmethod(
            lambda: SimpleNamespace(agent=SimpleNamespace(acp_backend="kas", kas_workflows=True))
        ),
    )

    async def _owner_ok(_request, _operation):
        return None

    async def _no_wait(_request, *_keys, **_kw):
        return None

    async def _grant(_app):
        return app_permissions.SessionControlGrant(grant["granted"], False)

    async def _noted(_request, _workflow_id="", _slot_key=""):
        return None

    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers._shared.require_owner_dashboard_request", _owner_ok
    )
    monkeypatch.setattr(tab_waits, "hold_for_chat", _no_wait)
    monkeypatch.setattr(slot_ownership, "read_session_control_grant", _grant)
    monkeypatch.setattr(
        app_permissions,
        "session_approval_denial_cause",
        lambda _app: app_permissions.SESSION_APPROVAL_NOT_DECLARED,
    )
    monkeypatch.setattr(handlers, "_noted", _noted)
    monkeypatch.setattr(handlers, "_keeps_its_mode", lambda _request: False)
    monkeypatch.setattr(
        handlers,
        "_audit_authorization",
        lambda _request, operation, outcome, **_kw: audited.append((operation, outcome)),
    )
    return SimpleNamespace(router=router, audited=audited, grant=grant, state=_State())


def _request(world, monkeypatch, method, path, match_info, *, app=APP, body=None):
    application = web.Application()
    application["state"] = world.state
    request = make_mocked_request(method, path, match_info=match_info, app=application)
    request["app"] = app

    async def _body(_request):
        return body

    monkeypatch.setattr(handlers, "_body", _body)
    return request


def _payload(resp: web.Response) -> dict[str, Any]:
    return json.loads(resp.text)


def _refused_as_before(resp: web.Response) -> bool:
    return resp.status == 403 and _payload(resp)["code"] == "dashboard_user_required"


async def _slot_runs(world, monkeypatch, slot, *, app=APP):
    request = _request(
        world, monkeypatch, "GET", f"/api/workflows/kas/slots/{slot}/runs", {"slot": slot}, app=app
    )
    return await handlers.api_kas_slot_runs(request)


@pytest.mark.asyncio
async def test_an_app_reads_its_own_chats_runs_with_only_that_chats_asks(world, monkeypatch):
    world.router.hold("a-own", RUN)
    world.router.hold("a-owner", OWNER_RUN)
    world.router.ask("q-own", RUN)
    world.router.ask("q-other", OTHER_APP_RUN)

    resp = await _slot_runs(world, monkeypatch, APP_CHAT)

    body = _payload(resp)
    assert resp.status == 200
    assert body["runs"] == [{"workflowId": RUN}]
    assert [a["key"] for a in body["approvals"]] == ["a-own"]
    assert [q["key"] for q in body["questions"]] == ["q-own"]


@pytest.mark.asyncio
@pytest.mark.parametrize("slot", [OTHER_APP_CHAT, OWNER_CHAT, "no-such-chat"])
async def test_an_app_cannot_read_another_chats_runs(world, monkeypatch, slot):
    resp = await _slot_runs(world, monkeypatch, slot)

    assert _refused_as_before(resp)
    assert world.audited == [("workflow.kas.slot_runs", "denied")]


@pytest.mark.asyncio
async def test_the_owner_still_reads_every_ask_on_a_chats_runs(world, monkeypatch):
    world.router.hold("a-own", RUN)
    world.router.hold("a-owner", OWNER_RUN)

    resp = await _slot_runs(world, monkeypatch, OWNER_CHAT, app="")

    assert resp.status == 200
    assert [a["key"] for a in _payload(resp)["approvals"]] == ["a-own", "a-owner"]


@pytest.mark.asyncio
async def test_an_app_waiting_on_its_chat_after_a_restart_is_told_to_ask_again(world, monkeypatch):
    async def _loading(_request, *_keys, **_kw):
        return tab_waits.session_loading()

    monkeypatch.setattr(tab_waits, "hold_for_chat", _loading)

    resp = await _slot_runs(world, monkeypatch, APP_CHAT)

    assert resp.status == 409
    assert _payload(resp)["code"] == "session_loading"


async def _question(world, monkeypatch, key, *, app=APP):
    request = _request(
        world,
        monkeypatch,
        "POST",
        f"/api/workflows/kas/questions/{key}",
        {"key": key},
        app=app,
        body={"dismiss": True},
    )
    return await handlers.api_kas_question_answer(request)


@pytest.mark.asyncio
async def test_an_app_answers_a_question_of_its_own_chats_run(world, monkeypatch):
    world.router.ask("q-own", RUN)

    resp = await _question(world, monkeypatch, "q-own")

    assert resp.status == 200
    assert world.router.questions_answered == ["q-own"]
    assert world.audited == [("workflow.kas.question", "dismissed")]


@pytest.mark.asyncio
@pytest.mark.parametrize("run", [OTHER_APP_RUN, OWNER_RUN])
async def test_an_app_cannot_answer_another_chats_question(world, monkeypatch, run):
    world.router.ask("q", run)

    resp = await _question(world, monkeypatch, "q")

    assert _refused_as_before(resp)
    assert world.router.questions_answered == []


@pytest.mark.asyncio
async def test_the_owner_still_answers_any_question(world, monkeypatch):
    world.router.ask("q", OTHER_APP_RUN)

    resp = await _question(world, monkeypatch, "q", app="")

    assert resp.status == 200
    assert world.router.questions_answered == ["q"]


async def _control(world, monkeypatch, run, action, *, app=APP):
    request = _request(
        world,
        monkeypatch,
        "POST",
        f"/api/workflows/kas/runs/{run}/{action}",
        {"workflow_id": run, "action": action},
        app=app,
        body={},
    )
    return await handlers.api_kas_run_control(request)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["resume", "cancel"])
async def test_an_app_resumes_or_stops_its_own_chats_run(world, monkeypatch, action):
    resp = await _control(world, monkeypatch, RUN, action)

    assert resp.status == 200
    assert world.router.controlled == [(RUN, action)]
    assert world.audited == [(f"workflow.kas.{action}", "allowed")]


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["pause", "delete"])
async def test_an_app_cannot_pause_or_delete_even_its_own_run(world, monkeypatch, action):
    resp = await _control(world, monkeypatch, RUN, action)

    assert _refused_as_before(resp)
    assert world.router.controlled == []


@pytest.mark.asyncio
@pytest.mark.parametrize("run", [OTHER_APP_RUN, OWNER_RUN, "wf_unknown"])
async def test_an_app_cannot_control_another_chats_run(world, monkeypatch, run):
    resp = await _control(world, monkeypatch, run, "resume")

    assert _refused_as_before(resp)
    assert world.router.controlled == []


@pytest.mark.asyncio
async def test_the_owner_still_pauses_any_run(world, monkeypatch):
    resp = await _control(world, monkeypatch, OTHER_APP_RUN, "pause", app="")

    assert resp.status == 200
    assert world.router.controlled == [(OTHER_APP_RUN, "pause")]


async def _approve(world, monkeypatch, key, option_id, *, app=APP):
    request = _request(
        world,
        monkeypatch,
        "POST",
        f"/api/workflows/kas/approvals/{key}",
        {"key": key},
        app=app,
        body={"optionId": option_id},
    )
    return await handlers.api_kas_approval_answer(request)


@pytest.mark.asyncio
@pytest.mark.parametrize("option", [ONCE, REJECT])
async def test_an_app_with_the_grant_answers_its_own_step_once(world, monkeypatch, option):
    world.router.hold("a", RUN)

    resp = await _approve(world, monkeypatch, "a", option["optionId"])

    assert resp.status == 200
    assert world.router.answered == [("a", option["optionId"], False)]


@pytest.mark.asyncio
async def test_an_app_without_the_grant_gets_the_session_approval_refusal(world, monkeypatch):
    world.router.hold("a", RUN)
    world.grant["granted"] = False

    resp = await _approve(world, monkeypatch, "a", "once")

    assert resp.status == 403
    assert _payload(resp)["code"] == "session_approval_not_granted"
    assert world.router.answered == []


@pytest.mark.asyncio
async def test_an_app_cannot_give_a_standing_answer(world, monkeypatch):
    world.router.hold("a", RUN)

    resp = await _approve(world, monkeypatch, "a", "always")

    assert resp.status == 403
    assert _payload(resp)["code"] == "app_answers_once_only"
    assert world.router.answered == []


@pytest.mark.asyncio
async def test_an_app_cannot_answer_a_plan_handoff(world, monkeypatch):
    world.router.hold("plan", RUN, is_plan=True)

    resp = await _approve(world, monkeypatch, "plan", "once")

    assert _refused_as_before(resp)
    assert world.router.answered == []


@pytest.mark.asyncio
@pytest.mark.parametrize("run", [OTHER_APP_RUN, OWNER_RUN])
async def test_an_app_cannot_answer_another_chats_step(world, monkeypatch, run):
    world.router.hold("a", run)

    resp = await _approve(world, monkeypatch, "a", "once")

    assert _refused_as_before(resp)
    assert world.router.answered == []


@pytest.mark.asyncio
async def test_the_owners_answer_still_keeps_its_standing(world, monkeypatch):
    world.router.hold("a", OTHER_APP_RUN)
    monkeypatch.setattr(
        "kiro_crew.dashboard.session_approvals.owners_press", lambda _request, **_kw: True
    )

    resp = await _approve(world, monkeypatch, "a", "always", app="")

    assert resp.status == 200
    assert world.router.answered == [("a", "always", True)]
