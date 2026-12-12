"""Tests for kiro_crew.apps.routes — REST API endpoints."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.apps.manager import APP_MANIFEST_FILENAME, install_app
from kiro_crew.apps.routes import register_app_routes
from kiro_crew.cron import CronStoreBusy

# Helpers


def _make_app_source(tmp_path, name="api-test-app"):
    src = tmp_path / "source" / name
    src.mkdir(parents=True)
    manifest = {
        "name": name,
        "version": "1.0.0",
        "displayName": "API Test App",
        "description": "App for API testing",
        "author": "tester",
    }
    (src / APP_MANIFEST_FILENAME).write_text(json.dumps(manifest, indent=2))
    return src


def _setup_env(tmp_path, monkeypatch):
    home = tmp_path / "kirocrew-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    # General route tests explicitly admit their synthetic third-party apps.
    (home / "config.json").write_text(
        json.dumps({"agent": {"apps_allow_third_party": True}}), encoding="utf-8"
    )
    kiro_agents = tmp_path / "kiro-agents"
    kiro_agents.mkdir()
    import kiro_crew.apps.bridges as bridges_mod
    monkeypatch.setattr(bridges_mod, "KIRO_AGENTS_DIR", kiro_agents)
    import kiro_crew.apps.backend as bmod
    bmod._processes.clear()
    bmod._allocated_ports.clear()
    return home


def _make_app():
    # Stands in for token_auth_middleware authenticating the dashboard owner,
    # which the install owner gate requires.
    @web.middleware
    async def _owner(request, handler):
        request["app"] = ""
        request["user"] = "owner"
        return await handler(request)

    app = web.Application(middlewares=[_owner])
    app["state"] = SimpleNamespace(owner_id="owner")
    register_app_routes(app)
    return app


# Tests

@pytest.mark.asyncio
async def test_list_empty(tmp_path, monkeypatch):
    _setup_env(tmp_path, monkeypatch)
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get("/api/apps")
        assert resp.status == 200
        data = await resp.json()
        assert data == []


@pytest.mark.asyncio
async def test_install_and_list(tmp_path, monkeypatch):
    _setup_env(tmp_path, monkeypatch)
    src = _make_app_source(tmp_path)
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.post("/api/apps/install", json={"source": str(src)})
        assert resp.status == 201
        data = await resp.json()
        assert data["ok"] is True

        resp = await client.get("/api/apps")
        data = await resp.json()
        assert len(data) == 1
        assert data[0]["name"] == "api-test-app"


@pytest.mark.asyncio
async def test_install_missing_source(tmp_path, monkeypatch):
    _setup_env(tmp_path, monkeypatch)
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.post("/api/apps/install", json={"source": ""})
        assert resp.status == 400


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "route",
    [
        pytest.param("/api/apps/api-test-app", id="app"),
        pytest.param("/api/apps/api-test-app/manifest", id="manifest"),
    ],
)
async def test_get_installed(tmp_path, monkeypatch, route):
    _setup_env(tmp_path, monkeypatch)
    src = _make_app_source(tmp_path)
    install_app(src)
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get(route)
        assert resp.status == 200
        data = await resp.json()
        assert data["name"] == "api-test-app"


@pytest.mark.asyncio
async def test_get_app_not_found(tmp_path, monkeypatch):
    _setup_env(tmp_path, monkeypatch)
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get("/api/apps/nonexistent")
        assert resp.status == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [[], None, "x", 3])
async def test_a_record_that_is_not_an_object_gets_a_coded_refusal(tmp_path, monkeypatch, payload):
    home = _setup_env(tmp_path, monkeypatch)
    src = _make_app_source(tmp_path)
    record = home / "apps" / "api-test-app" / "installed.json"
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps(payload), encoding="utf-8")
    before = record.read_bytes()
    async with TestClient(TestServer(_make_app())) as client:
        for status, resp in (
            (409, await client.get("/api/apps/api-test-app")),
            (400, await client.post("/api/apps/install", json={"source": str(src)})),
            (409, await client.post("/api/apps/api-test-app/update", json={"source": str(src)})),
        ):
            assert resp.status == status
            data = await resp.json()
            assert data["code"] == "app_record_damaged"
            assert "'api-test-app' has a damaged installed.json" in data["error"]
    assert record.read_bytes() == before


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [[], None, "x", 3])
async def test_the_record_routes_refuse_a_record_that_is_not_an_object(
    tmp_path, monkeypatch, payload
):
    home = _setup_env(tmp_path, monkeypatch)
    record = home / "apps" / "api-test-app" / "installed.json"
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps(payload), encoding="utf-8")
    before = record.read_bytes()
    app_path = "/api/apps/api-test-app"
    async with TestClient(TestServer(_make_app())) as client:
        for method, path, body in (
            ("GET", f"{app_path}/config", None),
            ("PUT", f"{app_path}/config", {}),
            ("POST", f"{app_path}/enable", None),
            ("POST", f"{app_path}/disable", None),
            ("POST", f"{app_path}/open", None),
            ("GET", f"{app_path}/bot-grants", None),
            ("PUT", f"{app_path}/bot-grants", {"bots": []}),
            ("GET", f"{app_path}/uninstall/preview", None),
            ("POST", f"{app_path}/uninstall", None),
            ("POST", f"{app_path}/dev", {"enabled": False}),
            ("DELETE", f"{app_path}/migrate-cleanup", None),
            ("POST", "/api/apps/registry/install", {"name": "api-test-app"}),
        ):
            resp = await client.request(method, path, json=body)
            assert resp.status == 409, (method, path, resp.status)
            data = await resp.json()
            assert data["code"] == "app_record_damaged", (method, path)
            assert "'api-test-app' has a damaged installed.json" in data["error"]
        resp = await client.post("/api/apps/registry/install-stream", json={"name": "api-test-app"})
        assert resp.status == 200
        done = (await resp.text()).split("event: done\ndata: ", 1)[1].split("\n", 1)[0]
        assert json.loads(done)["code"] == "app_record_damaged"
    assert record.read_bytes() == before


@pytest.mark.asyncio
async def test_enable_disable(tmp_path, monkeypatch):
    _setup_env(tmp_path, monkeypatch)
    src = _make_app_source(tmp_path)
    install_app(src)
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.post("/api/apps/api-test-app/enable")
        assert resp.status == 200
        data = await resp.json()
        assert data["ok"] is True

        resp = await client.post("/api/apps/api-test-app/disable")
        assert resp.status == 200
        data = await resp.json()
        assert data["ok"] is True


@pytest.mark.asyncio
async def test_uninstall_preserves_data_by_default(tmp_path, monkeypatch):
    home = _setup_env(tmp_path, monkeypatch)
    src = _make_app_source(tmp_path)
    install_app(src)
    data_file = home / "apps" / "api-test-app" / "data" / "state.json"
    data_file.write_text('{"saved": true}')

    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.post("/api/apps/api-test-app/uninstall")
        assert resp.status == 200

        resp = await client.get("/api/apps/api-test-app")
        assert resp.status == 404

    assert data_file.read_text() == '{"saved": true}'


@pytest.mark.asyncio
async def test_uninstall_purges_data_only_with_explicit_action(tmp_path, monkeypatch):
    home = _setup_env(tmp_path, monkeypatch)
    src = _make_app_source(tmp_path)
    install_app(src)
    app_dir = home / "apps" / "api-test-app"
    (app_dir / "data" / "state.json").write_text('{"saved": true}')

    async with TestClient(TestServer(_make_app())) as client:
        # The legacy destructive field is ignored and fails closed.
        resp = await client.post(
            "/api/apps/api-test-app/uninstall", json={"keep_data": False}
        )
        assert resp.status == 200
    assert (app_dir / "data" / "state.json").is_file()

    # Reinstall over the preserved data, then prove malformed purge intent also
    # fails closed.
    install_app(src)
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.post(
            "/api/apps/api-test-app/uninstall", json={"purge_data": "true"}
        )
        assert resp.status == 200
    assert (app_dir / "data" / "state.json").is_file()

    # Reinstall again, then invoke the dedicated literal-boolean purge action.
    install_app(src)
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.post(
            "/api/apps/api-test-app/uninstall", json={"purge_data": True}
        )
        assert resp.status == 200

    assert not app_dir.exists()


@pytest.mark.asyncio
async def test_uninstall_aborts_409_when_cron_cleanup_busy(tmp_path, monkeypatch):
    """Uninstall must ABORT (retryable 409) when app-cron cleanup cannot
    complete, instead of logging and proceeding.

    Past this point the app is deleted, and ENABLED owned jobs would keep firing as
    orphans.
    """
    _setup_env(tmp_path, monkeypatch)
    src = _make_app_source(tmp_path)
    install_app(src)

    import kiro_crew.apps.routes as routes_mod

    calls = {"n": 0}

    async def _busy(name, cron_service):
        calls["n"] += 1
        raise CronStoreBusy("store busy")

    monkeypatch.setattr(routes_mod, "deregister_app_crons_reporting_failures", _busy)
    monkeypatch.setattr(routes_mod, "_CRON_CLEANUP_BACKOFF_SECS", 0)

    app = _make_app()
    app["state"] = SimpleNamespace(crons=object(), owner_id="owner")
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/apps/api-test-app/uninstall")
        assert resp.status == 409
        body = await resp.json()
        assert body["retryable"] is True
        assert "cron" in body["error"].lower()

        # The app is STILL INSTALLED — nothing was torn down, so a retry can
        # complete the cleanup rather than leaving orphans behind.
        resp = await client.get("/api/apps/api-test-app")
        assert resp.status == 200

    # Transient contention is retried before the abort is surfaced.
    assert calls["n"] == routes_mod._CRON_CLEANUP_ATTEMPTS


@pytest.mark.asyncio
async def test_uninstall_aborts_non_retryable_when_cron_store_unreadable(tmp_path, monkeypatch):
    """Same abort as the busy case, but reported NON-retryable and never retried.

    An unreadable store reads as zero owned jobs, which would delete the app while its
    ENABLED jobs wait on disk. Unreadable is `retryable: False` in
    `handlers/cron_shared.py`, so `_deregister_crons_with_retry` must not retry it; the
    call count pins that.
    """
    _setup_env(tmp_path, monkeypatch)
    src = _make_app_source(tmp_path)
    install_app(src)

    import kiro_crew.apps.routes as routes_mod
    from kiro_crew.cron import CronStoreUnreadable

    calls = {"n": 0}

    async def _unreadable(name, cron_service):
        calls["n"] += 1
        raise CronStoreUnreadable("refusing to write cron store: Move the unreadable file aside.")

    monkeypatch.setattr(routes_mod, "deregister_app_crons_reporting_failures", _unreadable)
    monkeypatch.setattr(routes_mod, "_CRON_CLEANUP_BACKOFF_SECS", 0)

    app = _make_app()
    app["state"] = SimpleNamespace(crons=object(), owner_id="owner")
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/apps/api-test-app/uninstall")
        assert resp.status == 409
        body = await resp.json()
        # The distinction handlers/cron_shared.py keeps deliberately.
        assert body["retryable"] is False, body
        assert "Move the unreadable file aside" in body["error"], body

        # THE HARM: the app must still be installed. A test that only asserted
        # the log line or the 409 would pass under the defect too, because the
        # generic catch logs and then deletes the app anyway.
        resp = await client.get("/api/apps/api-test-app")
        assert resp.status == 200

    # NOT retried: an unreadable store does not heal, so burning all three
    # attempts on it would be wrong. This is why the retry wrapper is left alone.
    assert calls["n"] == 1


@pytest.mark.asyncio
async def test_uninstall_retries_then_succeeds_on_transient_cron_busy(
    tmp_path, monkeypatch
):
    """A single unlucky lock collision must not fail the user's uninstall."""
    _setup_env(tmp_path, monkeypatch)
    src = _make_app_source(tmp_path)
    install_app(src)

    import kiro_crew.apps.routes as routes_mod

    calls = {"n": 0}

    async def _busy_once(name, cron_service):
        calls["n"] += 1
        if calls["n"] == 1:
            raise CronStoreBusy("store busy")
        return 2

    monkeypatch.setattr(routes_mod, "deregister_app_crons_reporting_failures", _busy_once)
    monkeypatch.setattr(routes_mod, "_CRON_CLEANUP_BACKOFF_SECS", 0)

    app = _make_app()
    app["state"] = SimpleNamespace(crons=object(), owner_id="owner")
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/apps/api-test-app/uninstall")
        assert resp.status == 200
        resp = await client.get("/api/apps/api-test-app")
        assert resp.status == 404
    assert calls["n"] == 2


@pytest.mark.asyncio
async def test_uninstall_cron_busy_runs_no_destructive_step_before_abort(
    tmp_path, monkeypatch
):
    """When cron cleanup fails, the uninstall aborts (retryable 409) before anything runs.

    The onUninstall script and backend stop are not idempotent, so a retry after either
    ran would re-run teardown.
    """
    _setup_env(tmp_path, monkeypatch)

    # App source WITH an onUninstall script declared, so a wrong ordering
    # (cleanup after the script) would actually invoke it — making this test
    # non-vacuous.
    src = tmp_path / "source" / "api-test-app"
    src.mkdir(parents=True)
    manifest = {
        "name": "api-test-app",
        "version": "1.0.0",
        "displayName": "API Test App",
        "description": "App for API testing",
        "author": "tester",
        "setup": {"onUninstall": "echo tearing-down"},
    }
    (src / APP_MANIFEST_FILENAME).write_text(json.dumps(manifest, indent=2))
    install_app(src)

    import kiro_crew.apps.routes as routes_mod

    async def _busy(name, cron_service):
        raise CronStoreBusy("store busy")

    script_calls = {"n": 0}
    stop_calls = {"n": 0}

    async def _spy_script(*args, **kwargs):
        script_calls["n"] += 1
        return {"output": "", "failed": False}

    def _spy_stop(name):
        stop_calls["n"] += 1

    monkeypatch.setattr(routes_mod, "deregister_app_crons_reporting_failures", _busy)
    monkeypatch.setattr(routes_mod, "_CRON_CLEANUP_BACKOFF_SECS", 0)
    monkeypatch.setattr(routes_mod, "_run_lifecycle_script", _spy_script)
    monkeypatch.setattr(routes_mod, "stop_app_backend", _spy_stop)

    app = _make_app()
    app["state"] = SimpleNamespace(crons=object(), owner_id="owner")
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/apps/api-test-app/uninstall")
        assert resp.status == 409
        body = await resp.json()
        assert body["retryable"] is True

        # Nothing destructive ran before the abort.
        assert script_calls["n"] == 0, "onUninstall must NOT run before cron cleanup"
        assert stop_calls["n"] == 0, "backend must NOT be stopped before cron cleanup"

        # And the app is still installed, so the retry is safe.
        resp = await client.get("/api/apps/api-test-app")
        assert resp.status == 200


# UI file serving — cache policy

def _make_app_source_with_ui(tmp_path, name="ui-cache-app"):
    src = _make_app_source(tmp_path, name)
    ui = src / "ui"
    ui.mkdir()
    (ui / "index.mjs").write_text("export default function App() { return null }\n")
    manifest = json.loads((src / APP_MANIFEST_FILENAME).read_text(encoding="utf-8"))
    manifest["ui"] = {"entry": "index.mjs", "pages": [{"route": f"/{name}", "label": name}]}
    (src / APP_MANIFEST_FILENAME).write_text(json.dumps(manifest, indent=2))
    return src


@pytest.mark.asyncio
async def test_ui_file_no_cache_revalidation(tmp_path, monkeypatch):
    """App UI files are served with Cache-Control: no-cache so browsers
    revalidate every load (app updates / dev edits show on plain refresh),
    and conditional requests get a body-less 304 so unchanged files stay cheap.

    Regression: the previous ``public, max-age=3600`` served every app's UI
    stale for up to an hour after an update.
    """
    _setup_env(tmp_path, monkeypatch)
    install_app(str(_make_app_source_with_ui(tmp_path)))
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get("/apps/ui-cache-app/ui/index.mjs")
        assert resp.status == 200
        assert resp.headers.get("Cache-Control") == "no-cache"
        assert "max-age" not in resp.headers.get("Cache-Control", "")
        last_modified = resp.headers.get("Last-Modified")
        assert last_modified  # descriptor-derived validator

        # A revalidation request with the validator must yield 304 (no body).
        resp304 = await client.get(
            "/apps/ui-cache-app/ui/index.mjs",
            headers={"If-Modified-Since": last_modified},
        )
        assert resp304.status == 304


# Registration must run off the event loop (blocking KIROCREW_HOME filesystem
# work — manifest reads, skill symlink walks, mcp.json atomic writes — would
# otherwise freeze the gateway on a stalled mount).


@pytest.mark.asyncio
async def test_register_helper_dispatches_off_loop(monkeypatch):
    """_register_app_off_loop runs register_app on an executor thread and
    passes its return value through to the caller."""
    import threading

    import kiro_crew.apps.routes as routes_mod

    loop_thread = threading.current_thread()
    seen: dict[str, object] = {}
    sentinel = SimpleNamespace(ok=True)

    def _spy(name):
        seen["name"] = name
        seen["thread"] = threading.current_thread()
        return sentinel

    monkeypatch.setattr(routes_mod, "register_app", _spy)
    result = await routes_mod._register_app_off_loop("some-app")
    assert result is sentinel  # return value reaches the awaiting caller
    assert seen["name"] == "some-app"
    assert seen["thread"] is not loop_thread  # executor thread, not the loop


@pytest.mark.asyncio
async def test_deregister_helper_dispatches_off_loop(monkeypatch):
    """_deregister_app_off_loop runs deregister_app on an executor thread."""
    import threading

    import kiro_crew.apps.routes as routes_mod

    loop_thread = threading.current_thread()
    seen: dict[str, object] = {}
    sentinel = SimpleNamespace(ok=True)

    def _spy(name):
        seen["name"] = name
        seen["thread"] = threading.current_thread()
        return sentinel

    monkeypatch.setattr(routes_mod, "deregister_app", _spy)
    result = await routes_mod._deregister_app_off_loop("some-app")
    assert result is sentinel
    assert seen["name"] == "some-app"
    assert seen["thread"] is not loop_thread


@pytest.mark.asyncio
async def test_install_then_enable_registers_off_loop(tmp_path, monkeypatch):
    """Install registers nothing for its disabled record; the enable that
    follows reaches register_app via the executor, so the real registration
    call must not execute on the event-loop thread."""
    import threading

    import kiro_crew.apps.routes as routes_mod

    _setup_env(tmp_path, monkeypatch)
    src = _make_app_source(tmp_path)
    loop_thread = threading.current_thread()
    seen: dict[str, object] = {}
    real_register = routes_mod.register_app

    def _spy(name):
        seen["thread"] = threading.current_thread()
        return real_register(name)

    monkeypatch.setattr(routes_mod, "register_app", _spy)
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.post("/api/apps/install", json={"source": str(src)})
        assert resp.status == 201
        data = await resp.json()
        assert data["ok"] is True
        assert "registration" in data  # helper's return value still surfaces
        assert "thread" not in seen
        resp = await client.post(f"/api/apps/{data['name']}/enable")
        assert resp.status == 200, await resp.text()
    assert seen["thread"] is not loop_thread
