"""The owner's attach routes (``dashboard/handlers_hosts_attach.py``).

What is pinned: only the machine owner's own session reaches them (an app token, a
teammate, an internal caller and another dashboard session are refused, nothing created);
an attach without ``acknowledged: true`` is refused ``not_acknowledged`` and answers the
remote user and the one sentence a page shows first; the target app must be installed and
granted hosts; a per-host call names the app the host is for and is refused
``not_this_app`` for another's; detach takes ``clean`` in its body; every call writes one
audit row naming the target app and the page app; and the three page entries admit those
routes and nothing else under ``/api/hosts/``, with the gateway's and the page's matcher.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from fake_pod_lane import FakeHost
from fake_ssh import install

from kiro_crew.apps import hosts_sdk as hosts
from kiro_crew.cloud import launch_job as lj
from kiro_crew.cloud import ssh_pod_transport as st
from kiro_crew.dashboard import handlers_hosts_attach as routes
from kiro_crew.dashboard.token_auth_app_scope import _api_pattern_matches
from kiro_crew.shared_crew.teammate_access import is_owner_only_for_teammates

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the attach lane is POSIX")

OWNER = "owner-subject"
APP = "fleet-app"
OTHER = "other-app"
PAGE = "hosts-manager"


class _Rows:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def log_api_access(self, **kwargs: Any) -> None:
        self.rows.append(kwargs)


@pytest.fixture()
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "crew-home"))
    (tmp_path / "crew-home").mkdir()
    host = FakeHost(tmp_path / "host", tmp_path / "unused.git")
    install(tmp_path / "bin")
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{os.environ.get('PATH', '/usr/bin:/bin')}")
    monkeypatch.setenv("FAKE_SSH_HOME", str(host.home))
    monkeypatch.setenv("KIROCREW_POD_BACKEND", "detached")
    monkeypatch.setenv("PYTHONPATH", str(host.site))
    for name in ("FAKE_SSH_FAIL", "FAKE_SSH_FAIL_SHARED", "FAKE_SSH_G", "FAKE_SSH_LOG"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(st, "control_path", lambda: None)
    sink = _Rows()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sink)
    granted = {APP: "", OTHER: ""}
    monkeypatch.setattr(
        "kiro_crew.owner_actions.kinds_hosts.app_refusal",
        lambda app: ("", "") if app in granted else (routes.UNKNOWN_APP, "x"),
    )
    monkeypatch.setattr("kiro_crew.apps.hosts_attach.app_is_gone", lambda app: app not in granted)
    monkeypatch.setattr("kiro_crew.apps.hosts_attach.current_install", lambda app: f"one-{app}")
    monkeypatch.setattr(hosts, "grant_refusal", lambda app: "")
    limits = SimpleNamespace(
        max_live_per_app=2, lifetime_hours=4, sizes=["light"], max_attached_per_app=3
    )
    monkeypatch.setattr(hosts, "_limits", lambda: limits)
    state = SimpleNamespace(
        owner_id=OWNER,
        cloud_launch_sync=True,
        cloud_launch_store=lj.LaunchJobStore(root=tmp_path / "launch-jobs"),
    )
    yield SimpleNamespace(state=state, rows=sink.rows, host=host)
    host.stop_all()


def _claims(request: web.Request, identity: str) -> None:
    if identity == "owner":
        request["app"] = ""
        request["user"] = OWNER
        request["is_dashboard_user"] = True
    elif identity == "app":
        request["app"] = APP
        request["user"] = f"app:{APP}"
    elif identity == "internal":
        request["internal_auth"] = True
        request["user"] = "internal"
    elif identity == "other-session":
        request["app"] = ""
        request["user"] = "slack:U0123"
        request["is_dashboard_user"] = True


async def _call(world: Any, identity: str, method: str, path: str, body: Any = None) -> Any:
    @web.middleware
    async def auth(request: web.Request, handler: Any) -> web.StreamResponse:
        _claims(request, identity)
        return await handler(request)

    app = web.Application(middlewares=[auth])
    app["state"] = world.state
    routes.register(app)
    async with TestClient(TestServer(app)) as client:
        resp = await client.request(method, path, json=body)
        return resp.status, await resp.json()


def _attach_body(**over: Any) -> dict:
    body = {"app": APP, "destination": "builder@box.example.test", "page_app": PAGE}
    body.update(over)
    return body


def _ops(world: Any, op: str) -> list[dict]:
    return [r for r in world.rows if r["operation"] == op]


@pytest.mark.asyncio
async def test_an_attach_first_answers_what_attaching_means(world) -> None:
    status, body = await _call(world, "owner", "POST", routes.ATTACHED_PATH, _attach_body())
    assert status == 400 and body["code"] == routes.NOT_ACKNOWLEDGED
    assert body["remote_user"] == "fakeuser" and "runs as fakeuser" in body["notice"]
    assert "read and change" in body["notice"] and world.state.cloud_launch_store.list() == []
    (row,) = _ops(world, routes.ATTACH_OPERATION)
    assert row["outcome"] == "denied" and row["error"] == routes.NOT_ACKNOWLEDGED
    assert "port=config" in row["resources"]


@pytest.mark.asyncio
async def test_an_account_the_calls_cannot_name_is_refused_before_a_record(
    world, monkeypatch
) -> None:
    """A user or host name from ``ssh -G`` that the calls cannot pin answers 400 and
    makes no record, so no later check or detach of it fails."""
    monkeypatch.setenv(
        "FAKE_SSH_G",
        "user CORP\\\\alice\nhostname box.example.test\nport 22\nstricthostkeychecking ask\n",
    )
    status, body = await _call(
        world, "owner", "POST", routes.ATTACHED_PATH, _attach_body(acknowledged=True)
    )
    assert status == 400 and body["code"] == "invalid_destination"
    assert world.state.cloud_launch_store.list() == []


@pytest.mark.asyncio
async def test_an_acknowledged_attach_records_the_host_and_its_preflight(world) -> None:
    status, body = await _call(
        world, "owner", "POST", routes.ATTACHED_PATH, _attach_body(acknowledged=True, port=2222)
    )
    assert status == 201, body
    assert body["host"]["provider_id"] == "ssh_attach" and body["remote_user"] == "fakeuser"
    assert body["preflight"]["driver"] == "installed"
    job = world.state.cloud_launch_store.get(body["job_id"])
    assert job.launched_by == APP and job.attach["port"] == 2222
    assert job.attach["acknowledged"] is True and job.attach["page_app"] == PAGE
    (row,) = _ops(world, routes.ATTACH_OPERATION)
    resources = row["resources"]
    assert row["outcome"] == "allowed" and f"for={APP}" in resources
    assert f"page={PAGE}" in resources and "acknowledged=yes user=fakeuser" in resources
    assert "builder@" not in resources and "box.example.test" in resources
    assert "port=2222" in resources


@pytest.mark.asyncio
async def test_the_apps_lock_is_held_from_the_look_to_the_record(world, monkeypatch) -> None:
    """An app that another of its name replaces in between would get the machine."""
    from kiro_crew.apps import hosts_attach
    from kiro_crew.apps.manager import app_lifecycle_lock

    held: list[bool] = []
    create, preflight = hosts_attach.create, hosts_attach.preflight

    async def made(*args: Any, **kwargs: Any) -> Any:
        held.append(app_lifecycle_lock(APP).locked())
        return await create(*args, **kwargs)

    async def checked(job: Any) -> Any:
        held.append(app_lifecycle_lock(APP).locked())
        return await preflight(job)

    monkeypatch.setattr(hosts_attach, "create", made)
    monkeypatch.setattr(hosts_attach, "preflight", checked)
    body = _attach_body(acknowledged=True)
    status, _answer = await _call(world, "owner", "POST", routes.ATTACHED_PATH, body)
    assert status == 201 and held == [True, False], "the slow check of the machine holds nothing"


@pytest.mark.asyncio
async def test_a_name_that_is_no_app_keeps_no_lock(world) -> None:
    from kiro_crew.apps import manager_install

    body = _attach_body(acknowledged=True, app="no-such-app")
    status, answer = await _call(world, "owner", "POST", routes.ATTACHED_PATH, body)
    assert (status, answer["code"]) == (400, routes.UNKNOWN_APP)
    assert "no-such-app" not in manager_install._LIFECYCLE_LOCKS


@pytest.mark.asyncio
async def test_an_app_that_goes_before_the_record_is_unknown(world, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.apps.hosts_attach.app_is_gone", lambda _app: True)
    body = _attach_body(acknowledged=True)
    status, answer = await _call(world, "owner", "POST", routes.ATTACHED_PATH, body)
    assert (status, answer["code"]) == (400, routes.UNKNOWN_APP)


@pytest.mark.asyncio
@pytest.mark.parametrize("identity", ["app", "internal", "other-session"])
async def test_every_caller_but_the_machine_owner_is_refused(world, identity) -> None:
    for method, path, body in (
        ("POST", routes.ATTACHED_PATH, _attach_body(acknowledged=True)),
        ("GET", routes.ATTACHED_PATH, None),
        ("POST", "/api/hosts/attached/abcdef012345/check", {"app": APP}),
        ("POST", "/api/hosts/attached/abcdef012345/detach", {"app": APP}),
    ):
        status, _answer = await _call(world, identity, method, path, body)
        assert status == 403, (identity, path)
    assert world.state.cloud_launch_store.list() == []


@pytest.mark.asyncio
async def test_an_attach_is_refused_where_the_attach_lane_is_not_offered(
    world, monkeypatch
) -> None:
    from kiro_crew.apps import host_pods_sdk
    from kiro_crew.cloud.attach_engine import ATTACH_PROVISIONER_ID

    # A gateway that cannot run a POSIX-only lane, as Windows: the providers list drops
    # the attach lane, so the route refuses it before ssh and pods read none for it.
    monkeypatch.setattr(hosts, "runs_here", lambda lane: not getattr(lane, "posix_only", True))
    assert all(r.id != ATTACH_PROVISIONER_ID for r in hosts.offered_lanes())
    status, body = await _call(
        world, "owner", "POST", routes.ATTACHED_PATH, _attach_body(acknowledged=True)
    )
    assert status == 400 and body["code"] == hosts.UNKNOWN_PROVIDER
    assert world.state.cloud_launch_store.list() == []
    assert host_pods_sdk.lane_pod_parts(ATTACH_PROVISIONER_ID) == ()


def test_a_teammate_does_not_get_the_routes_as_the_owner_does() -> None:
    for method, path in (
        ("POST", routes.ATTACHED_PATH),
        ("GET", routes.ATTACHED_PATH),
        ("POST", "/api/hosts/attached/x/detach"),
    ):
        assert is_owner_only_for_teammates(SimpleNamespace(path=path, method=method))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("over", "status", "code"),
    [
        ({"app": "nobody"}, 400, routes.UNKNOWN_APP),
        ({"destination": "-oProxyCommand=x"}, 400, "invalid_destination"),
        ({"port": "22"}, 400, "invalid_port"),
    ],
)
async def test_an_attach_off_the_rules_is_refused_with_nothing_made(world, over, status, code):
    answer = await _call(
        world, "owner", "POST", routes.ATTACHED_PATH, _attach_body(acknowledged=True, **over)
    )
    assert answer[0] == status and answer[1]["code"] == code
    assert world.state.cloud_launch_store.list() == []


def test_the_target_must_be_granted_hosts(monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.apps.manager.get_app_manifest", lambda app: object())
    monkeypatch.setattr(hosts, "grant_refusal", lambda app: "not_approved")
    code, sentence = routes._app_refusal(APP)
    assert code == routes.TARGET_NOT_GRANTED and "not_approved" in sentence
    monkeypatch.setattr("kiro_crew.apps.manager.get_app_manifest", lambda app: None)
    assert routes._app_refusal(APP)[0] == routes.UNKNOWN_APP


async def _attached(world: Any) -> str:
    status, body = await _call(
        world, "owner", "POST", routes.ATTACHED_PATH, _attach_body(acknowledged=True)
    )
    assert status == 201, body
    return body["job_id"]


@pytest.mark.asyncio
async def test_a_page_acts_only_on_a_host_attached_for_the_app_it_names(world) -> None:
    jid = await _attached(world)
    for action in ("check", "detach"):
        status, body = await _call(
            world, "owner", "POST", f"/api/hosts/attached/{jid}/{action}", {"app": OTHER}
        )
        assert status == 403 and body["code"] == routes.NOT_THIS_APP
    assert not world.state.cloud_launch_store.get(jid).removed_at
    status, body = await _call(
        world, "owner", "POST", f"/api/hosts/attached/{jid}/check", {"app": APP}
    )
    assert status == 200 and body["preflight"]["driver"] == "installed"


@pytest.mark.asyncio
async def test_the_list_names_each_hosts_app(world) -> None:
    jid = await _attached(world)
    status, body = await _call(world, "owner", "GET", routes.ATTACHED_PATH)
    assert status == 200 and [(h["job_id"], h["app"]) for h in body["hosts"]] == [(jid, APP)]


@pytest.mark.asyncio
async def test_detach_takes_clean_in_its_body_and_forgets_the_host(world) -> None:
    jid = await _attached(world)
    path = f"/api/hosts/attached/{jid}/detach"
    status, body = await _call(world, "owner", "POST", path, {"app": APP, "clean": "yes"})
    assert status == 400 and body["code"] == "invalid_argument"
    status, body = await _call(
        world, "owner", "POST", path, {"app": APP, "clean": True, "page_app": PAGE}
    )
    assert status == 200 and body["detached"] is True and body["cleaned"] is True
    assert world.state.cloud_launch_store.get(jid).removed_at > 0
    (row,) = [r for r in _ops(world, routes.DETACH_OPERATION) if r["outcome"] == "allowed"]
    assert f"for={APP}" in row["resources"] and f"page={PAGE}" in row["resources"]
    status, body = await _call(world, "owner", "POST", path, {"app": APP})
    assert status == 404 and body["code"] == "unknown_host"


@pytest.mark.asyncio
async def test_a_detach_that_an_up_outlasts_is_refused_and_keeps_the_host(
    world, monkeypatch
) -> None:
    from kiro_crew.apps import host_pods_sdk as hp
    from kiro_crew.apps import hosts_attach as ha

    monkeypatch.setattr(ha, "UP_SETTLE_SECS", 0)
    jid = await _attached(world)
    hp._pending_names(world.state).add((jid, "p1"))
    path = f"/api/hosts/attached/{jid}/detach"
    status, body = await _call(world, "owner", "POST", path, {"app": APP})
    assert status == 409 and body["code"] == hp.POD_BUSY and body["error"] == ha.STILL_BUSY_TEXT
    status, body = await _call(world, "owner", "POST", path, {"app": APP, "clean": True})
    assert status == 409 and body["error"].endswith("~/kirocrew-host-pods stays on it.")
    assert not world.state.cloud_launch_store.get(jid).removed_at
    said = [(r["outcome"], r["error"]) for r in _ops(world, routes.DETACH_OPERATION)]
    assert said == [("denied", hp.POD_BUSY)] * 2


def test_no_route_ends_in_a_host_id() -> None:
    app = web.Application()
    routes.register(app)
    paths = {r.resource.canonical for r in app.router.routes()}
    assert paths == {
        routes.ATTACHED_PATH,
        routes.CHECK_PATH,
        routes.DETACH_PATH,
    }
    assert not any(p.endswith("{job_id}") for p in paths)


# ── the page entries admit these routes and nothing else under /api/hosts/ ──

ADMITTED = (
    "/api/hosts/attached",
    "/api/hosts/attached/abcdef012345/check",
    "/api/hosts/attached/abcdef012345/detach",
)
REFUSED = (
    "/api/hosts",
    "/api/hosts/",
    "/api/hosts/attached/",
    "/api/hosts/attachedx",
    "/api/hosts/attached/abcdef012345",
    "/api/hosts/attached/abcdef012345/forget",
    "/api/hosts/attached/a/b/check",
    "/api/hosts/attached//check",
    "/api/hosts/attached/check",
    "/api/hosts/other",
    "/api/hosts/other/abcdef012345/check",
)


def _admits(path: str, raw: Any = None) -> bool:
    return any(_api_pattern_matches(entry, path, raw) for entry in routes.PAGE_ENTRIES)


@pytest.mark.parametrize("path", ADMITTED)
def test_the_page_entries_admit_the_attach_routes(path) -> None:
    assert _admits(path, path)


@pytest.mark.parametrize("path", REFUSED)
def test_the_page_entries_admit_nothing_else_under_hosts(path) -> None:
    assert not _admits(path, path)


#: A bare-prefix entry admits a path below it, so the matcher passes these; the
#: router has no route there, which the live-router test below proves.
BELOW = (
    "/api/hosts/attached/abcdef012345/check/x",
    "/api/hosts/attached/abcdef012345/detach/x",
)


def _sample(canonical: str) -> str:
    import re

    return re.sub(r"\{[^}]+\}", "abcdef012345", canonical)


@pytest.mark.asyncio
async def test_on_the_live_router_the_entries_reach_the_three_routes_only(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Every route a full startup registers: the page entries reach these three and
    no other, under /api/hosts/ or anywhere else, and nothing routes below them."""
    from test_dashboard_server_startup_coverage import _dashboard

    from kiro_crew.dashboard import server

    monkeypatch.delenv("KIROCREW_DEV_MODE", raising=False)
    monkeypatch.setattr(server, "_DIST_DIR", tmp_path / "no-dist")
    async with _dashboard(tmp_path, monkeypatch) as (runner, _state, _spies):
        canon = {r.resource.canonical for r in runner.app.router.routes() if r.resource is not None}
        below = []
        for path in BELOW:
            request = make_mocked_request("POST", path, app=runner.app)
            info = await runner.app.router.resolve(request)
            below.append(info.http_exception is not None)
    reached = {c for c in canon if _admits(_sample(c), _sample(c))}
    assert reached == {routes.ATTACHED_PATH, routes.CHECK_PATH, routes.DETACH_PATH}
    assert {c for c in canon if c.startswith("/api/hosts")} >= reached
    assert all(_admits(p, p) for p in BELOW) and all(below)


def test_an_escaped_slash_in_the_id_is_refused() -> None:
    decoded = "/api/hosts/attached/a/b/check"
    assert not _admits(decoded, "/api/hosts/attached/a%2Fb/check")
