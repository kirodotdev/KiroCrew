"""The owner action executor (``owner_actions/executor.py``) and the page routes that call it.

What is pinned: every owner page route (attach, check, detach, forget, the launch sign-in
code, the pod sign-in save and remove) runs its action through ``perform`` with a page
actor, so a page click and a chat's yes run one function; an action's audit row ends with
the actor's ``via= session= app= tool=`` words; and an unknown kind is refused.
"""

from __future__ import annotations

import asyncio
import sys
from typing import Any

import pytest
import test_hosts_attach_routes as attach_tests
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew.dashboard import handlers_hosts_attach as routes
from kiro_crew.owner_actions import executor
from kiro_crew.owner_actions.model import VIA_CARD, VIA_PAGE, Actor, Answerer, session_digest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the attach lane is POSIX")

world = attach_tests.world
APP = attach_tests.APP
_attach_body = attach_tests._attach_body
_call = attach_tests._call
_ops = attach_tests._ops


def _recorder(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict, Actor]]:
    calls: list[tuple[str, dict, Actor]] = []

    async def fake(state: Any, kind: str, args: dict, actor: Actor) -> tuple[int, dict]:
        calls.append((kind, dict(args), actor))
        return 200, {"ok": True}

    monkeypatch.setattr(executor, "perform", fake)
    return calls


@pytest.mark.asyncio
async def test_the_attach_routes_run_their_kinds_as_a_page_click(world, monkeypatch) -> None:
    calls = _recorder(monkeypatch)
    await _call(world, "owner", "POST", routes.ATTACHED_PATH, _attach_body(acknowledged=True))
    await _call(world, "owner", "POST", "/api/hosts/attached/abc/check", {"app": APP})
    await _call(world, "owner", "POST", "/api/hosts/attached/abc/detach", {"app": APP})
    assert [c[0] for c in calls] == ["host.attach", "host.check", "host.detach"]
    assert all(c[2].via == VIA_PAGE for c in calls)
    assert calls[0][1]["destination"] == "builder@box.example.test"
    assert calls[1][1]["job_id"] == calls[2][1]["job_id"] == "abc"
    assert calls[0][2].page_app == "hosts-manager"


@pytest.mark.asyncio
async def test_a_refused_page_caller_never_reaches_the_executor(world, monkeypatch) -> None:
    calls = _recorder(monkeypatch)
    status, body = await _call(world, "app", "POST", routes.ATTACHED_PATH, _attach_body())
    assert status == 403 and body["code"] == "app_token" and calls == []


def _owner_request(app: web.Application, path: str, match: dict) -> web.Request:
    request = make_mocked_request("POST", path, match_info=match, app=app)
    request["user"] = "owner-subject"
    return request


@pytest.mark.asyncio
async def test_the_launch_owner_routes_run_forget_and_the_sign_in_code(monkeypatch) -> None:
    from types import SimpleNamespace

    from kiro_crew.dashboard import handlers_cloud as hc
    from kiro_crew.dashboard import handlers_cloud_launch_close as close_route

    calls = _recorder(monkeypatch)
    job = SimpleNamespace(id="job12345678a", provider_id="aws_ec2")
    store = SimpleNamespace(get=lambda _id: job)

    async def astore(_state: Any) -> Any:
        return store

    for module in (hc, close_route):
        monkeypatch.setattr(module, "_guard", lambda *a, **k: None)
        monkeypatch.setattr(module, "_lane_owner_refusal", lambda *a, **k: None)
        monkeypatch.setattr(module, "_astore", astore)
    app = web.Application()
    app["state"] = SimpleNamespace()
    for handler, path in (
        (close_route.api_cloud_launch_forget, "/api/cloud/launch/job12345678a/forget"),
        (hc.api_cloud_launch_signin, "/api/cloud/launch/job12345678a/signin"),
    ):
        resp = await handler(_owner_request(app, path, {"id": job.id}))
        assert resp.status == 200
    assert [(c[0], c[1]["job_id"], c[2].via) for c in calls] == [
        ("host.forget", job.id, VIA_PAGE),
        ("host.sign_in_code", job.id, VIA_PAGE),
    ]


@pytest.mark.asyncio
async def test_the_pod_sign_in_routes_run_their_kinds_for_their_caller(monkeypatch) -> None:
    from types import SimpleNamespace

    from kiro_crew.dashboard.handlers import kas_login, pod_sign_in

    calls = _recorder(monkeypatch)

    async def owner(_request: Any, _operation: str) -> tuple[Answerer, None]:
        return Answerer(caller="local-app", host_owner=True), None

    monkeypatch.setattr(pod_sign_in, "_caller", owner)
    app = web.Application()
    app["state"] = SimpleNamespace()
    for handler, body in (
        (pod_sign_in.api_pod_sign_in_save, {"mode": "host"}),
        (pod_sign_in.api_pod_sign_in_save, {"mode": "api_key", "key": "x"}),
        (pod_sign_in.api_pod_sign_in_remove, {}),
    ):

        async def read_json(_request: Any, _body: Any = body) -> Any:
            return _body

        monkeypatch.setattr(kas_login, "_read_json", read_json)
        resp = await handler(_owner_request(app, "/api/pods/sign-in", {}))
        assert resp.status == 200
    assert [(c[0], c[2].via, c[2].caller, c[2].host_owner) for c in calls] == [
        ("pod_sign_in.set_mode", VIA_PAGE, "local-app", True),
        ("pod_sign_in.set_key", VIA_PAGE, "local-app", True),
        ("pod_sign_in.remove_key", VIA_PAGE, "local-app", True),
    ]


@pytest.mark.asyncio
async def test_a_page_attach_row_says_it_came_from_the_page(world) -> None:
    status, _body = await _call(
        world, "owner", "POST", routes.ATTACHED_PATH, _attach_body(acknowledged=True)
    )
    assert status == 201
    (row,) = [r for r in _ops(world, routes.ATTACH_OPERATION) if r["outcome"] == "allowed"]
    assert row["resources"].endswith("via=page session=- app=- tool=-")


def test_a_card_attach_row_names_the_chat_the_app_and_the_tool(world) -> None:
    actor = Actor(
        via=VIA_CARD, app=APP, tool="pod_host_attach", session=session_digest("dashboard:s1")
    )
    status, body = asyncio.run(
        executor.perform(world.state, "host.attach", _attach_body(acknowledged=True), actor)
    )
    assert status == 201, body
    (row,) = [r for r in _ops(world, routes.ATTACH_OPERATION) if r["outcome"] == "allowed"]
    digest = session_digest("dashboard:s1")
    assert row["resources"].endswith(f"via=card session={digest} app={APP} tool=pod_host_attach")
    assert "dashboard:s1" not in row["resources"] and len(digest) == 12


def test_an_unknown_kind_is_refused() -> None:
    status, body = asyncio.run(executor.perform(None, "host.nothing", {}, Actor(via=VIA_PAGE)))
    assert status == 400 and body["code"] == executor.UNKNOWN_KIND


def test_every_core_kind_names_a_function_that_exists() -> None:
    for kind in executor.CORE_KINDS.values():
        assert asyncio.iscoroutinefunction(kind.run()), kind.name
