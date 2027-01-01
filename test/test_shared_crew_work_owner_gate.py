"""Who may read the Shared Crew work list and cancel work.

``GET /api/shared-crew/work`` names work ids and revisions, which is all
``POST /api/shared-crew/work/{id}/cancel`` needs. A dashboard session that is
neither the owner's nor a Shared Crew teammate's (a messaging allow-list link, or a
bootstrap session from before an owner id was set) is refused both, for every kind
of work, as the chat's own ``/stop`` refuses it. The owner, a teammate and a caller
with no app claim keep both; an app token keeps its own list and its own refusal.

The handlers, the owner gate and the admission service are real. The claims the
token middleware would publish come from ``_claims`` below.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from teammate_caller import enable_teammates, publish_relay_teammate, publish_teammate
from test_shared_crew_entry_points import ALICE
from test_shared_crew_entry_points import service as _service

from kiro_crew.shared_crew import routes_admission
from kiro_crew.shared_crew.admission import OperationKind, OperationState
from kiro_crew.shared_crew.contracts import (
    ACTOR_REQUEST_KEY,
    ActorContext,
    Principal,
    Transport,
)
from kiro_crew.shared_crew.identity import INTERNAL_COMPONENT, local_operator_principal

service = _service

_OWNER = "owner-joe"
# What a Telegram dashboard link carries for an allow-listed sender who is not the owner.
_LINK = "4242"
_SESSION = "dashboard:owner-tab"
_MISSING = "w_" + "0" * 32


def _person(request: web.Request, subject: str, principal: Principal | None = None) -> None:
    request["app"], request["user"], request["is_dashboard_user"] = "", subject, True
    request[ACTOR_REQUEST_KEY] = ActorContext(
        principal=principal or local_operator_principal(subject),
        request_id="req",
        transport=Transport.HTTP,
    )


def _internal(request: web.Request) -> None:
    # ``X-Internal-Secret`` with no derived app: token auth leaves the app claim absent.
    request["internal_auth"] = True
    request[ACTOR_REQUEST_KEY] = ActorContext(
        principal=Principal.system(INTERNAL_COMPONENT),
        request_id="req",
        transport=Transport.INTERNAL,
    )


def _app_token(request: web.Request) -> None:
    request["app"], request["user"], request["is_dashboard_user"] = "demo", _OWNER, False


_CALLERS = {
    "owner": lambda request: _person(request, _OWNER),
    "ssm_teammate": publish_teammate,
    "relay_teammate": publish_relay_teammate,
    "internal": _internal,
    "app": _app_token,
    # Over loopback identity gives the link's subject a local principal; through a
    # proxy its actor is Unknown.
    "link": lambda request: _person(request, _LINK),
    "link_proxied": lambda request: _person(request, _LINK, Principal.unknown()),
    # A bootstrap subject once an owner id is configured.
    "pre_owner": lambda request: _person(request, "local-app"),
}
_ADMITTED = ("owner", "ssm_teammate", "relay_teammate", "internal")
_REFUSED = {
    "link": (403, "owner_only"),
    "link_proxied": (403, "owner_only"),
    "pre_owner": (401, "stale_session_reauth"),
}


@pytest.fixture
def audit(monkeypatch):
    from kiro_crew import sel as sel_mod

    log = MagicMock()
    monkeypatch.setattr(sel_mod, "sel", lambda: log)
    monkeypatch.setattr(sel_mod, "sel_is_warm", lambda: True)
    return log


@pytest.fixture
def crew(service, monkeypatch, audit):
    """The two routes behind a stand-in for token auth's claims, with an owner set."""
    enable_teammates(monkeypatch)

    @web.middleware
    async def _claims(request, handler):
        _CALLERS[request.headers["X-As"]](request)
        return await handler(request)

    # Every read of the admission service the handlers make. It takes a lock, can
    # re-read the config and open the store, and can raise.
    reads: list[str] = []
    current = routes_admission.admission_gate.current_service

    async def _counted():
        reads.append("read")
        return await current()

    monkeypatch.setattr(routes_admission.admission_gate, "current_service", _counted)
    app = web.Application(middlewares=[_claims])
    app["state"] = SimpleNamespace(owner_id=_OWNER, _slots={})
    routes_admission.register(app)
    return SimpleNamespace(app=app, service=service, audit=audit, service_reads=reads)


async def _work(service, operation: OperationKind):
    admission = await service.admit(
        budget_key=ALICE,
        session_key=_SESSION,
        operation=operation,
        idempotency_key="owner-gate-0001",
    )
    assert admission.work is not None
    return admission.work


def _cancel(work_id: str) -> str:
    return routes_admission.CANCEL_PATH.replace("{work_id}", work_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", list(OperationKind))
@pytest.mark.parametrize("caller", list(_REFUSED))
async def test_a_session_that_is_neither_owner_nor_teammate_lists_and_cancels_nothing(
    crew, caller, operation
):
    """Mutation guard: drop either gate call and a row here answers 200.

    Read the admission service ahead of either gate call and its count is not empty.
    """
    work = await _work(crew.service, operation)
    refusal = _REFUSED[caller]
    headers = {"X-As": caller}
    async with TestClient(TestServer(crew.app)) as client:
        lists = [
            await client.get(routes_admission.WORK_PATH, headers=headers),
            await client.get(
                routes_admission.WORK_PATH, params={"session_key": _SESSION}, headers=headers
            ),
        ]
        assert crew.service_reads == [], "a refused list reached the admission service"
        cancels = [
            await client.post(
                _cancel(work.work_id), json={"expected_revision": work.revision}, headers=headers
            ),
            # Refused before the id or the body is read: no answer tells whether work exists.
            await client.post(_cancel(_MISSING), json={"expected_revision": 1}, headers=headers),
            await client.post(_cancel(work.work_id), data=b"not json", headers=headers),
        ]
        assert crew.service_reads == [], "a refused cancel reached the admission service"
        for resp in lists + cancels:
            body = await resp.json()
            assert (resp.status, body["code"]) == refusal
            assert "items" not in body and "work_id" not in body
    after = await crew.service.current_work(work.work_id)
    assert (after.state, after.revision) == (work.state, work.revision)
    rows = [c.kwargs for c in crew.audit.log_api_access.call_args_list]
    assert [row["operation"] for row in rows] == [
        "shared_crew.work_list",
        "shared_crew.work_list",
        "shared_crew.work_cancel",
        "shared_crew.work_cancel",
        "shared_crew.work_cancel",
    ]
    assert {(row["outcome"], row["resources"]) for row in rows} == {("denied", "non_owner_block")}


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", list(OperationKind))
@pytest.mark.parametrize("caller", _ADMITTED)
async def test_the_owner_a_teammate_and_an_internal_caller_list_and_cancel_any_work(
    crew, caller, operation
):
    work = await _work(crew.service, operation)
    headers = {"X-As": caller}
    async with TestClient(TestServer(crew.app)) as client:
        own = await client.get(routes_admission.WORK_PATH, headers=headers)
        assert own.status == 200 and (await own.json())["items"] == []
        listed = await client.get(
            routes_admission.WORK_PATH, params={"session_key": _SESSION}, headers=headers
        )
        assert listed.status == 200
        assert [item["work_id"] for item in (await listed.json())["items"]] == [work.work_id]
        missing = await client.post(
            _cancel(_MISSING), json={"expected_revision": 1}, headers=headers
        )
        assert missing.status == 404
        cancelled = await client.post(
            _cancel(work.work_id), json={"expected_revision": work.revision}, headers=headers
        )
        assert cancelled.status == 200
        assert (await cancelled.json())["state"] == OperationState.CANCELLED.value
    # Two lists and two cancels, each past the gate: the count the refused rows keep empty.
    assert crew.service_reads == ["read"] * 4
    crew.audit.log_api_access.assert_not_called()


@pytest.mark.asyncio
async def test_an_app_token_keeps_its_own_list_and_its_own_refusal(crew):
    work = await _work(crew.service, OperationKind.CHAT_TURN)
    headers = {"X-As": "app"}
    async with TestClient(TestServer(crew.app)) as client:
        own = await client.get(routes_admission.WORK_PATH, headers=headers)
        assert own.status == 200 and (await own.json())["items"] == []
        for resp in (
            await client.get(
                routes_admission.WORK_PATH, params={"session_key": _SESSION}, headers=headers
            ),
            await client.post(
                _cancel(work.work_id), json={"expected_revision": work.revision}, headers=headers
            ),
        ):
            assert resp.status == 403
            assert (await resp.json())["code"] == "app_token_not_allowed"
    assert (await crew.service.current_work(work.work_id)).state is work.state
    crew.audit.log_api_access.assert_not_called()
