"""Who keeps the Shared Crew work list and work cancel, caller by caller.

``test_shared_crew_work_owner_gate.py`` pins the owner on loopback, an SSM and a relay
teammate, a caller with no app claim, an app token, the allow-list link and a pre-owner
session. This file pins more ways a person reaches the two routes, so a later change that
takes them from one of these callers, or gives them to one refused here, turns a row red:

* a Tailscale collaborator, on the direct listener and on the ``tailscale serve`` path;
* the owner over a widened tailnet bind, with no owner id set, through the pane relay,
  behind a proxy, on the direct listener and on the serve path;
* the owner through the trusted front, and the owner as the Kiro relay's caller;
* the owner's credential for another machine, which never reaches the handlers;
* sessions the gate refuses: the link, a widened-bind peer who is not the owner, and
  teammate claims that lack their path's own proof or arrive with the preview off.

The handlers, the owner gate and the admission service are real. Every caller but the
remote credential is built from hand-set claims; no tailnet, relay, front or pane is
run. The remote credential is a real grant and a real token through the two-port gateway of
``test_crew_api_owner_remote.py``, with the two work routes added to it here.
"""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace
from typing import Callable
from unittest.mock import MagicMock

import pytest
import test_crew_api_owner_remote as remote_tests
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from teammate_caller import publish_relay_teammate, publish_teammate
from test_shared_crew_entry_points import ALICE
from test_shared_crew_entry_points import service as _service

from kiro_crew.shared_crew import routes_admission
from kiro_crew.shared_crew.admission import OperationKind, OperationState
from kiro_crew.shared_crew.contracts import (
    ACTOR_REQUEST_KEY,
    ActorContext,
    DisplaySnapshot,
    Principal,
    PrincipalKind,
    Provenance,
    Transport,
    principal_id_for,
)
from kiro_crew.shared_crew.identity import (
    local_operator_principal,
    relay_principal,
    ssm_principal,
    trusted_front_principal,
)

service = _service
audit, clock, store, gateway = (
    remote_tests.audit,
    remote_tests.clock,
    remote_tests.store,
    remote_tests.gateway,
)

_OWNER = "owner-joe"
_LINK = "4242"
_PEER = "tailnet:uid:42"  # the subject the direct listener gives a peer who is not the owner
_SESSION = "dashboard:owner-tab"
_MISSING = "w_" + "0" * 32
_PANE_HEADER = "X-Kirocrew-Pane-Relay"


def _person(
    request: web.Request,
    subject: str,
    principal: Principal | None = None,
    transport: Transport = Transport.HTTP,
) -> None:
    request["app"], request["user"], request["is_dashboard_user"] = "", subject, True
    request[ACTOR_REQUEST_KEY] = ActorContext(
        principal=principal or local_operator_principal(subject),
        request_id="req",
        transport=transport,
    )


def _tailnet(
    request: web.Request, provenance: Provenance, *, mark: bool | None, user: str = _PEER
) -> None:
    """A tailnet person, as ``test_shared_crew_teammate_owner_access.py`` publishes one."""
    principal = Principal(
        id=principal_id_for("tailscale", "tailnet", "carol@example.test"),
        kind=PrincipalKind.HUMAN,
        provider="tailscale",
        issuer="tailnet",
        subject="carol@example.test",
        provenance=provenance,
        display=DisplaySnapshot(name="Carol", login="carol@example.test"),
    )
    _person(request, user, principal)
    if mark is not None:
        request["auth_tailnet_direct"] = mark


def _owner_whois(request: web.Request, subject: str) -> None:
    # The direct listener's owner: ``tailnet_owner.admit_owner`` keeps the owner's subject.
    from kiro_crew.dashboard import tailnet_owner

    _tailnet(request, Provenance.TAILSCALE_LISTENER, mark=True, user=subject)
    request[tailnet_owner.OWNER_WHOIS_REQUEST_KEY] = True


def _owner_trusted_front(request: web.Request) -> None:
    # ``trusted_front.admit`` publishes the owner's subject and an empty app claim, the
    # front's mark is set on the request before it, and the actor is the owner's
    # ``trusted_front_principal`` over the remote transport (``identity``).
    from kiro_crew.dashboard.origin import TRUSTED_FRONT_REQUEST_KEY

    _person(request, _OWNER, trusted_front_principal(_OWNER), Transport.REMOTE)
    request[TRUSTED_FRONT_REQUEST_KEY] = True


def _owner_relay_caller(request: web.Request) -> None:
    # The relay ingress's owner of a personal Crew: the owner's subject, a relay caller
    # of kind owner, and the owner's own principal with ``kiro_relay`` provenance over
    # the remote transport.
    from kiro_crew.dashboard.kiro_relay.caller import (
        RELAY_CALLER_KEY,
        RelayCaller,
        RelayCallerKind,
    )

    caller = RelayCaller(kiro_user_id="kiro-user.owner-joe-0001", kind=RelayCallerKind.OWNER)
    _person(request, _OWNER, relay_principal(caller, _OWNER), Transport.REMOTE)
    request[RELAY_CALLER_KEY] = caller


def _relay_teammate_without_the_ingress_caller(request: web.Request) -> None:
    from kiro_crew.dashboard.kiro_relay.caller import RELAY_CALLER_KEY

    publish_relay_teammate(request)
    del request[RELAY_CALLER_KEY]


def _ssm_guest_with_another_invites_actor(request: web.Request) -> None:
    publish_teammate(request)
    request[ACTOR_REQUEST_KEY] = dataclasses.replace(
        request[ACTOR_REQUEST_KEY], principal=ssm_principal("ffffffffffff", "Eve")
    )


@dataclasses.dataclass(frozen=True)
class _Row:
    publish: Callable[[web.Request], None]
    owner_id: str = _OWNER  # the owner id the dashboard state holds; "" = none set
    preview: bool = True  # the Shared Crew preview switch
    headers: tuple[tuple[str, str], ...] = ()


_DIRECT, _LISTENER, _SERVE = (
    Provenance.TAILSCALE_DIRECT,
    Provenance.TAILSCALE_LISTENER,
    Provenance.TAILSCALE_SERVE,
)

#: Callers who list and cancel any work today.
_KEEPS = {
    "tailnet_collaborator_listener": _Row(lambda r: _tailnet(r, _LISTENER, mark=True)),
    "tailnet_collaborator_serve": _Row(lambda r: _tailnet(r, _SERVE, mark=None)),
    "owner_widened_bind": _Row(lambda r: _tailnet(r, _DIRECT, mark=None, user=_OWNER)),
    "owner_widened_bind_local_app": _Row(
        lambda r: _tailnet(r, _DIRECT, mark=None, user="local-app"), owner_id=""
    ),
    "owner_widened_bind_local_startup": _Row(
        lambda r: _tailnet(r, _DIRECT, mark=None, user="local-startup"), owner_id=""
    ),
    "owner_no_owner_id_local_app": _Row(lambda r: _person(r, "local-app"), owner_id=""),
    "owner_no_owner_id_local_startup": _Row(lambda r: _person(r, "local-startup"), owner_id=""),
    "owner_through_pane_relay": _Row(lambda r: _person(r, _OWNER), headers=((_PANE_HEADER, "1"),)),
    "owner_behind_a_proxy": _Row(lambda r: _person(r, _OWNER, Principal.unknown())),
    "owner_direct_listener": _Row(lambda r: _owner_whois(r, _OWNER)),
    "owner_direct_listener_local_app": _Row(lambda r: _owner_whois(r, "local-app"), owner_id=""),
    "owner_serve_path": _Row(lambda r: _tailnet(r, _SERVE, mark=None, user=_OWNER)),
    "owner_preview_off": _Row(lambda r: _person(r, _OWNER), preview=False),
    "owner_trusted_front": _Row(_owner_trusted_front),
    "owner_relay_caller": _Row(_owner_relay_caller),
}

#: Sessions the owner gate refuses on both routes today.
_REFUSED = {
    "link": _Row(lambda r: _person(r, _LINK)),
    # Over a widened bind the subject is the presented token's: here the link's.
    "widened_bind_peer": _Row(lambda r: _tailnet(r, _DIRECT, mark=None, user=_LINK)),
    "listener_principal_without_the_listeners_mark": _Row(
        lambda r: _tailnet(r, _LISTENER, mark=False)
    ),
    "relay_teammate_without_the_ingress_caller": _Row(_relay_teammate_without_the_ingress_caller),
    "ssm_guest_with_another_invites_actor": _Row(_ssm_guest_with_another_invites_actor),
    "tailnet_collaborator_listener_preview_off": _Row(
        lambda r: _tailnet(r, _LISTENER, mark=True), preview=False
    ),
    "tailnet_collaborator_serve_preview_off": _Row(
        lambda r: _tailnet(r, _SERVE, mark=None), preview=False
    ),
    "ssm_guest_preview_off": _Row(publish_teammate, preview=False),
}
_ROWS = {**_KEEPS, **_REFUSED}


@pytest.fixture
def crew(service, monkeypatch, request):
    """The two routes behind a stand-in for token auth's claims, one row's state set."""
    from kiro_crew import sel as sel_mod

    row = _ROWS[request.node.callspec.params["caller"]]
    log = MagicMock()
    monkeypatch.setattr(sel_mod, "sel", lambda: log)
    monkeypatch.setattr(sel_mod, "sel_is_warm", lambda: True)
    if row.preview:
        monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    else:
        monkeypatch.delenv("KIROCREW_SHARED_CREW_PREVIEW", raising=False)

    @web.middleware
    async def _claims(req, handler):
        row.publish(req)
        return await handler(req)

    reads: list[str] = []
    current = routes_admission.admission_gate.current_service

    async def _counted():
        reads.append("read")
        return await current()

    monkeypatch.setattr(routes_admission.admission_gate, "current_service", _counted)
    app = web.Application(middlewares=[_claims])
    app["state"] = SimpleNamespace(owner_id=row.owner_id, _slots={})
    routes_admission.register(app)
    return SimpleNamespace(
        app=app, service=service, audit=log, service_reads=reads, headers=dict(row.headers)
    )


async def _work(service, operation: OperationKind):
    admission = await service.admit(
        budget_key=ALICE,
        session_key=_SESSION,
        operation=operation,
        idempotency_key="caller-rows-0001",
    )
    assert admission.work is not None
    return admission.work


def _cancel(work_id: str) -> str:
    return routes_admission.CANCEL_PATH.replace("{work_id}", work_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", [OperationKind.CHAT_TURN, OperationKind.TASK])
@pytest.mark.parametrize("caller", list(_KEEPS))
async def test_a_caller_who_has_the_work_routes_keeps_them(crew, caller, operation):
    """Mutation guard: refuse this caller in the owner gate and its row answers 403.

    The owner on the direct listener and on the serve path also carries a collaborator's
    actor, so those rows stay green when the gate refuses the owner alone or the
    teammate alone.
    """
    work = await _work(crew.service, operation)
    async with TestClient(TestServer(crew.app)) as client:
        own = await client.get(routes_admission.WORK_PATH, headers=crew.headers)
        assert own.status == 200 and (await own.json())["items"] == []
        listed = await client.get(
            routes_admission.WORK_PATH, params={"session_key": _SESSION}, headers=crew.headers
        )
        assert listed.status == 200
        assert [item["work_id"] for item in (await listed.json())["items"]] == [work.work_id]
        missing = await client.post(
            _cancel(_MISSING), json={"expected_revision": 1}, headers=crew.headers
        )
        assert missing.status == 404
        cancelled = await client.post(
            _cancel(work.work_id), json={"expected_revision": work.revision}, headers=crew.headers
        )
        assert cancelled.status == 200
        assert (await cancelled.json())["state"] == OperationState.CANCELLED.value
    assert (await crew.service.current_work(work.work_id)).state is OperationState.CANCELLED
    crew.audit.log_api_access.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", [OperationKind.CHAT_TURN, OperationKind.TASK])
@pytest.mark.parametrize("caller", list(_REFUSED))
async def test_a_session_the_owner_gate_refuses_gets_neither_route(crew, caller, operation):
    """Mutation guard: drop the gate from the list, or from the cancel, and a row here is 200."""
    work = await _work(crew.service, operation)
    async with TestClient(TestServer(crew.app)) as client:
        lists = [
            await client.get(routes_admission.WORK_PATH, headers=crew.headers),
            await client.get(
                routes_admission.WORK_PATH, params={"session_key": _SESSION}, headers=crew.headers
            ),
        ]
        for resp in lists:
            assert (resp.status, (await resp.json())["code"]) == (403, "owner_only"), "list"
        cancels = [
            await client.post(
                _cancel(work.work_id),
                json={"expected_revision": work.revision},
                headers=crew.headers,
            ),
            await client.post(
                _cancel(_MISSING), json={"expected_revision": 1}, headers=crew.headers
            ),
        ]
        for resp in cancels:
            assert (resp.status, (await resp.json())["code"]) == (403, "owner_only"), "cancel"
    assert crew.service_reads == [], "a refused caller reached the admission service"
    after = await crew.service.current_work(work.work_id)
    assert (after.state, after.revision) == (work.state, work.revision)
    rows = [c.kwargs for c in crew.audit.log_api_access.call_args_list]
    assert [row["operation"] for row in rows] == [
        "shared_crew.work_list",
        "shared_crew.work_list",
        "shared_crew.work_cancel",
        "shared_crew.work_cancel",
    ]


@pytest.fixture
def work_routes_on_the_gateway(monkeypatch):
    """Add the two work routes to the two-port gateway, which registers neither of them.

    Returns the list that records every entry into either handler.
    """
    import test_entry_gate

    reached: list[str] = []
    real = test_entry_gate.crew_api.register

    def _counting(name: str, handler):
        async def _handler(request: web.Request) -> web.StreamResponse:
            reached.append(name)
            return await handler(request)

        return _handler

    def _both(app: web.Application) -> None:
        real(app)
        app.router.add_get(routes_admission.WORK_PATH, _counting("list", routes_admission.api_work))
        app.router.add_post(
            routes_admission.CANCEL_PATH, _counting("cancel", routes_admission.api_work_cancel)
        )

    monkeypatch.setattr(test_entry_gate.crew_api, "register", _both)
    return reached


@pytest.mark.asyncio
async def test_the_owners_remote_credential_never_reaches_the_work_routes(
    work_routes_on_the_gateway, gateway
) -> None:
    """A real grant and token: 404 at the entry port, 403 at the dashboard port, no handler.

    Mutation guard: let the entry port serve the two work paths and its 404 is another
    answer. Listing the two routes for this credential changes nothing by itself.
    """
    reached = work_routes_on_the_gateway
    registered = {
        (route.method, route.resource.canonical)
        for route in gateway.client.app.router.routes()
        if route.resource is not None
    }
    assert ("GET", routes_admission.WORK_PATH) in registered
    assert ("POST", routes_admission.CANCEL_PATH) in registered
    token = await remote_tests._token(gateway, await remote_tests._made(gateway))
    requests = [
        ("GET", routes_admission.WORK_PATH),
        ("GET", routes_admission.WORK_PATH + "?session_key=" + _SESSION),
        ("POST", _cancel(_MISSING)),
    ]
    for method, path in requests:
        for at_entry, status in ((True, 404), (False, 403)):
            for serve in (False, True):
                headers = {"Content-Type": "application/json"}
                if serve:  # the gateway fixture's header that lets a handler run if let in
                    headers["X-Test-Serve"] = "1"
                resp = await remote_tests._send(
                    gateway,
                    method,
                    path,
                    at_entry=at_entry,
                    token=token,
                    headers=headers,
                    data='{"expected_revision": 1}' if method == "POST" else None,
                )
                assert resp.status == status, (method, path, at_entry, await resp.text())
    assert reached == []
    # The control: the same token is let in on a route its list holds.
    listed = await remote_tests._send(gateway, "GET", "/v1/models", at_entry=True, token=token)
    assert listed.status == 200
