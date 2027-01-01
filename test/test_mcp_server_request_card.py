"""An agent changes MCP servers only by asking: ``request_server`` -> ``mcp.server`` card.

The agent's file tool is refused on both MCP registries, and the refusal names
``request_server``. The sandbox seals ``<data home>/mcp.json`` read-only. The tool
raises a card that shows the server's name and the change to its entry; Apply sends
it through the MCP page's own routes, so the store holds exactly the entry the card
showed; **Use in open chats now** adds the session restart; Cancel writes nothing.

Through the real card engine and the real MCP add, change and uninstall routes on
temporary stores. Restart steps are recorded rather than resetting live sessions.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from change_cards_helpers import SK, FakeState, _card_headers, _fake_auth
from mcp_launch_approval_helpers import (  # noqa: F401 - fixture registered by name
    _stub_request,
    toggle_home_fixture,
)

from kiro_crew import change_card_catalog as catalog
from kiro_crew import sandbox_leaves, sandbox_precreate
from kiro_crew.config import write_provenance
from kiro_crew.dashboard.change_cards import STATUS_APPLIED, CardStore
from kiro_crew.dashboard.handlers import change_cards as routes
from kiro_crew.dashboard.handlers import mcp as mcp_mod
from kiro_crew.dashboard.handlers import mcp_custom, mcp_project_file, request_server_page
from kiro_crew.dashboard.handlers import template_server_request as tsr
from kiro_crew.security.paths import sensitive_write_path_refusal
from kiro_crew.testing.synthetic_credentials import github_classic

AGENT = {"X-Test-Auth": "internal", "X-Session-Key": SK}
ENTRY = {"command": "npx", "args": ["-y", "@acme/weather-mcp"], "env": {"CITY": "Paris"}}
STAMPED = {**ENTRY, mcp_custom.MOUNT_ONLY_KEY: True}

# Exercise the real resolver and approval store rather than the suite's launch stub.
ENFORCE_LAUNCH_APPROVAL = True


# ── the registries are not the agent's to write ──


@pytest.mark.parametrize("leaf", [".kiro/crew/mcp.json", ".kiro/settings/mcp.json"])
def test_an_agent_write_to_an_mcp_registry_is_refused_and_names_request_server(leaf):
    reason = sensitive_write_path_refusal(str(Path.home() / leaf))
    assert reason is not None and reason.startswith("Blocked: write to protected path")
    assert "request_server" in reason


def test_another_protected_path_keeps_its_plain_refusal():
    reason = sensitive_write_path_refusal(str(Path.home() / ".kiro/crew/config.json"))
    assert reason is not None and "request_server" not in reason


def test_the_sandbox_seals_the_store_and_vouches_for_the_gateways_own_saves():
    # A sandboxed shell cannot write it, nor create it while absent.
    assert "mcp.json" in sandbox_leaves._CREW_READONLY_LEAVES
    assert "mcp.json" in sandbox_precreate._CREW_PRECREATE_READONLY_FILE_LEAVES
    # The gateway's save is a new inode; the launcher's pin must not refuse it.
    assert "mcp.json" in write_provenance.PUBLISHED_LEAVES


# ── request_server -> card -> Apply / Cancel ──


class _Null:
    def log_api_access(self, **_kw: Any) -> None:
        return None


@pytest.fixture(name="env")
def env_fixture(tmp_path, monkeypatch):
    from kiro_crew import agent as agent_facade
    from kiro_crew.config import paths
    from kiro_crew.dashboard.handlers import _shared

    monkeypatch.setattr(
        _shared, "_capability_manager", lambda: SimpleNamespace(available=lambda: False)
    )
    monkeypatch.setattr(mcp_mod, "_agent_home_not_owned", lambda name: None)
    monkeypatch.setattr(mcp_mod, "_sync_mcp_to_agent", lambda *a, **k: None)
    monkeypatch.setattr(mcp_mod, "rebuild_agent_config_reporting", lambda: (None, True))
    monkeypatch.setattr(mcp_mod, "sel", lambda: _Null())
    monkeypatch.setattr(paths, "_agents_dir_override", lambda: tmp_path / "agents")
    monkeypatch.setattr(paths, "_mate_agents_dir_override", lambda: tmp_path / "mates")
    monkeypatch.setattr(agent_facade, "_app_owned_mcp_keys", lambda: {})
    monkeypatch.setattr(mcp_mod, "_extra_mcp_scopes", lambda: [])
    store_path = tmp_path / "mcp.json"
    monkeypatch.setattr(mcp_mod, "_KIROCREW_MCP_JSON", store_path)
    monkeypatch.setattr(mcp_mod, "_GLOBAL_MCP_JSON", tmp_path / "kiro.mcp.json")
    monkeypatch.setattr(mcp_mod, "_MCP_LOCK_PATH", tmp_path / "kiro.mcp.lock")
    monkeypatch.setattr(routes, "sel", lambda: _Null())
    monkeypatch.setattr(mcp_custom, "sel", lambda: _Null())
    monkeypatch.setattr(mcp_project_file, "sel", lambda: _Null())
    monkeypatch.setattr(tsr, "_audit", lambda *a, **k: None)

    async def rebuilt() -> bool:
        return True

    async def recorded(_entries: dict) -> None:
        return None

    monkeypatch.setattr(mcp_custom, "_rebuild_agent_config", rebuilt)
    monkeypatch.setattr(mcp_custom, "_record_owner_servers", recorded)
    monkeypatch.setattr(mcp_mod, "_forget_owner_servers", recorded)
    monkeypatch.setattr(mcp_custom, "_tell_running_sessions", lambda request, names: None)
    seen: dict[str, Any] = {
        "restarts": 0,
        "path": store_path,
        "stubs": [],
        "enabled": [],
        "sharing": {"sharing_on": False, "shared": False, "cwd_use": None},
    }
    monkeypatch.setattr(request_server_page, "_sharing_state", lambda name: dict(seen["sharing"]))
    # The commands these tests name need not be on the host; the missing-command
    # tests below put the real check back.
    seen["missing_command"] = getattr(request_server_page, "missing_command", None)
    monkeypatch.setattr(
        request_server_page, "missing_command", lambda entry, server=None: "", raising=False
    )
    return seen


def _app(store: CardStore, seen: dict[str, Any]) -> web.Application:
    async def restart(request: web.Request) -> web.Response:
        seen["restarts"] += 1
        return web.json_response({"ok": True, "sessions_reset": 1})

    app = web.Application(middlewares=[_fake_auth, routes.change_card_middleware])
    app["state"] = FakeState(store)
    routes.register_change_card_routes(app)
    app.router.add_post("/api/mcp/custom", mcp_custom.api_mcp_custom_add)
    app.router.add_put("/api/mcp/custom/{name}", mcp_custom.api_mcp_custom_update)
    app.router.add_post("/api/mcp/remove", mcp_mod.api_mcp_remove)
    app.router.add_post("/api/mcp/apply", mcp_mod.api_mcp_apply)
    app.router.add_post("/api/mcp/project-file", mcp_project_file.api_mcp_project_file)
    app.router.add_post("/api/sessions/restart", restart)

    async def launch(request: web.Request) -> web.Response:
        # What every owner view had been sent by the time the launch check ran.
        frames = request.app["state"].frames
        seen["told_in_launch"] = [p["card"] for k, p in frames if k == "card_update"]
        if seen.get("launch_raises"):
            raise web.HTTPBadGateway(text='{"error": "no launch"}', content_type="application/json")
        if seen.get("real_launch"):
            return await mcp_mod.api_mcp_gateway_server_launch(request)
        if "launches" in seen:
            return web.json_response(
                mcp_mod.display_launches(request.query["name"], seen["launches"])
            )
        return web.json_response({"name": request.query["name"], "expected_launch": "launch-tok"})

    async def stub(request: web.Request) -> web.Response:
        if seen.get("real_stub"):
            response = await mcp_mod.api_mcp_gateway_set_stub(request)
            seen["stub_response"] = json.loads(response.body)
            return response
        seen["stubs"].append(await request.json())
        return web.json_response({"ok": True, "applied": True, "restart_required": False})

    async def enable(request: web.Request) -> web.Response:
        seen["enabled"].append((await request.json())["enabled"])
        return web.json_response({"ok": True, "enabled": True, "running": True})

    app.router.add_post("/api/mcp-gateway/enable", enable)
    app.router.add_get("/api/mcp-gateway/servers/launch", launch)
    app.router.add_post("/api/mcp-gateway/servers/stub", stub)
    return app


def _run(store: CardStore, seen: dict[str, Any], fn):
    async def main():
        client = TestClient(TestServer(_app(store, seen)))
        await client.start_server()
        try:
            out = await fn(client)
            if routes._BACKGROUND:
                await asyncio.gather(*list(routes._BACKGROUND))
            return out
        finally:
            await client.close()

    return asyncio.run(main())


async def _ask(c, body: dict[str, Any], *, claim: bool = True) -> tuple[int, dict[str, Any]]:
    """Ask as an agent would; with an entry, the agent says it does not use the folder."""
    if claim and "entry" in body and "uses_chat_folder" not in body:
        body = {**body, "uses_chat_folder": False}
    r = await c.post("/api/cards/agent/request-server", json=body, headers=AGENT)
    return r.status, await r.json()


async def _apply(c, card: dict[str, Any]) -> list[int]:
    """Run the plan as the browser does, filling a step field from an earlier answer."""
    statuses, answers = [], []
    for i, step in enumerate(card["plan"]["apply"]):
        body = step["body"]
        if step.get("fill"):
            body = dict(body)
            for f in step["fill"]:
                body[f["field"]] = answers[f["step"]][f["key"]]
        kwargs = {} if step["method"] == "GET" else {"json": body}
        r = await c.request(
            step["method"], step["path"], headers=_card_headers(card, step=i), **kwargs
        )
        statuses.append(r.status)
        answers.append(await r.json())
        if r.status >= 400:
            break
    return statuses


def _stored(seen: dict[str, Any]) -> dict[str, Any]:
    return json.loads(seen["path"].read_text(encoding="utf-8"))["mcpServers"]


def _write_store(seen: dict[str, Any], servers: dict[str, Any]) -> None:
    seen["path"].write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")


def test_add_raises_a_card_and_apply_writes_the_entry_it_showed(env, tmp_path):
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        status, card = await _ask(
            c,
            {
                "action": "add",
                "source": "custom",
                "server": "weather",
                "entry": ENTRY,
                "uses_chat_folder": True,
            },
        )
        assert status == 200, card
        return card, await _apply(c, card)

    card, statuses = _run(store, env, go)
    assert card["kind"] == catalog.KIND_MCP_SERVER
    assert card["title"] == "Add server: weather"
    rows = {r["label"]: r for r in card["changes"]}
    assert rows["Command"]["after"] == "npx -y @acme/weather-mcp"
    assert rows["Environment"]["add"] == ["CITY=Paris"]
    assert card["params"]["use_now"] is True
    assert rows["Sharing"] == {"label": "Sharing", "after": "Off"}
    assert statuses == [200, 200, 200]
    assert _stored(env)["weather"] == STAMPED
    # The folder claim keeps it per chat, recorded so auto-share does not share it.
    assert env["stubs"] == [{"name": "weather", "stub": False, "cwd_use": "uses_cwd"}]
    assert env["restarts"] == 1


ABSENT = "kc-test-absent-9f3c1e7b-program"


def _planted(tmp_path: Path, name: str) -> Path:
    """An executable *name* in its own directory under *tmp_path*; returns that directory."""
    import stat
    import sys

    bin_dir = tmp_path / "planted-bin"
    bin_dir.mkdir()
    if sys.platform == "win32":
        (bin_dir / f"{name}.bat").write_text("@exit /b 0\r\n", encoding="utf-8")
    else:
        tool = bin_dir / name
        tool.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
    return bin_dir


def test_add_of_a_command_not_on_this_computer_is_refused_and_raises_no_card(
    env, tmp_path, monkeypatch
):
    monkeypatch.setattr(request_server_page, "missing_command", env["missing_command"])
    store = CardStore(tmp_path / "c.json")
    entry = {"command": ABSENT, "args": []}

    async def go(c):
        return await _ask(
            c, {"action": "add", "source": "custom", "server": "nope", "entry": entry}
        )

    status, body = _run(store, env, go)
    assert status == 400, body
    assert body.get("code") == "command_not_found", body
    assert f"`{ABSENT}` is not on this computer" in body["error"]
    assert "Install it, then ask again." in body["error"]
    assert store.pending(None) == []
    assert not env["path"].exists()


def test_add_of_a_command_that_is_found_raises_the_card(env, tmp_path, monkeypatch):
    import sys

    monkeypatch.setattr(request_server_page, "missing_command", env["missing_command"])
    store = CardStore(tmp_path / "c.json")
    entry = {"command": sys.executable, "args": ["-c", "pass"]}

    async def go(c):
        return await _ask(c, {"action": "add", "source": "custom", "server": "py", "entry": entry})

    status, card = _run(store, env, go)
    assert status == 200, card
    assert card["kind"] == catalog.KIND_MCP_SERVER


def test_a_project_add_is_not_checked_against_the_gateways_folder(env, tmp_path, monkeypatch):
    """A project entry starts from the chat folder, so a relative command is not judged here."""
    monkeypatch.setattr(request_server_page, "missing_command", env["missing_command"])
    store = CardStore(tmp_path / "c.json")
    entry = {"command": f"./{ABSENT}/bin/mcp-server", "args": []}

    async def go(c):
        return await _ask(
            c,
            {
                "action": "add",
                "source": "custom",
                "server": "local",
                "entry": entry,
                "target": "project",
            },
        )

    status, body = _run(store, env, go)
    assert body.get("code") != "command_not_found", body
    if status == 200:
        assert body["kind"] == catalog.KIND_MCP_SERVER


def test_change_is_refused_only_when_it_brings_in_a_missing_command(env, tmp_path, monkeypatch):
    monkeypatch.setattr(request_server_page, "missing_command", env["missing_command"])
    _write_store(env, {"nope": {"command": ABSENT, "args": ["old"]}})
    store = CardStore(tmp_path / "c.json")
    other = ABSENT + "-other"

    async def go(c):
        same = await _ask(
            c, {"action": "change", "server": "nope", "entry": {"command": ABSENT, "args": ["new"]}}
        )
        moved = await _ask(
            c, {"action": "change", "server": "nope", "entry": {"command": other, "args": []}}
        )
        return same, moved

    (same_status, same_card), (moved_status, moved_body) = _run(store, env, go)
    # The stored command is already the missing one: its other fields can still change.
    assert same_status == 200, same_card
    assert moved_status == 400, moved_body
    assert moved_body.get("code") == "command_not_found", moved_body
    assert f"`{other}`" in moved_body["error"]


def test_a_change_that_keeps_the_stored_path_is_judged_on_the_stored_path(
    env, tmp_path, monkeypatch
):
    from kiro_crew.mcp_discovery import MCP_REDACTED_HEADER_VALUE

    monkeypatch.setattr(request_server_page, "missing_command", env["missing_command"])
    bin_dir = _planted(tmp_path, "kc-test-planted-tool")
    _write_store(env, {"vend": {"command": ABSENT, "env": {"PATH": str(bin_dir)}}})
    store = CardStore(tmp_path / "c.json")
    # A read redacts every env value; sending the placeholder back keeps the stored one.
    kept = {"command": "kc-test-planted-tool", "env": {"PATH": MCP_REDACTED_HEADER_VALUE}}

    async def go(c):
        return await _ask(c, {"action": "change", "server": "vend", "entry": kept})

    status, card = _run(store, env, go)
    assert status == 200, card


def test_missing_command_reads_the_entrys_own_path_and_keeps_what_it_cannot_judge(tmp_path):
    bin_dir = _planted(tmp_path, "kc-test-planted-tool")
    check = getattr(request_server_page, "missing_command", None)
    assert callable(check), "request_server_page.missing_command is missing"
    assert check({"command": "kc-test-planted-tool", "env": {"PATH": str(bin_dir)}}) == ""
    assert check({"command": "kc-test-planted-tool", "env": {"Path": str(bin_dir)}}) == ""
    assert check({"command": "kc-test-planted-tool"}) == "kc-test-planted-tool"
    planted_file = next(bin_dir.iterdir())
    assert check({"command": str(planted_file)}) == ""
    assert check({"command": f"  {ABSENT}  "}) == ABSENT
    # Judged stripped, as the store saves it: spaces around a found command are fine.
    assert check({"command": "  kc-test-planted-tool  ", "env": {"PATH": str(bin_dir)}}) == ""
    assert check({"command": str(tmp_path / "no-such-program")}) == str(
        tmp_path / "no-such-program"
    )
    # A relative path with a directory part that does not exist: the rebuild's
    # resolver (shutil.which) drops it, so it is missing too.
    relative = f"./{ABSENT}-dir/server"
    assert check({"command": relative}) == relative
    # A remote entry and a malformed entry are not judged.
    assert check({"url": "https://x.test/mcp"}) == ""
    assert check({"command": ""}) == ""
    assert check({"command": ["npx"]}) == ""
    assert check({"command": ABSENT, "env": ["PATH=/x"]}) == ""
    assert check({"command": ABSENT, "env": {"PATH": 1}}) == ""
    assert check("npx") == ""


def test_missing_command_expands_home_in_the_command(tmp_path, monkeypatch):
    bin_dir = _planted(tmp_path, "kc-test-planted-tool")
    planted_file = next(bin_dir.iterdir())
    monkeypatch.setenv("HOME", str(tmp_path))
    rel = planted_file.relative_to(tmp_path).as_posix()
    assert request_server_page.missing_command({"command": "${HOME}/" + rel}) == ""
    assert (
        request_server_page.missing_command({"command": "${HOME}/" + ABSENT}) == "${HOME}/" + ABSENT
    )


def test_missing_command_prefers_canonical_path_over_an_earlier_mixed_case_key(tmp_path):
    bin_dir = _planted(tmp_path, "kc-test-planted-tool")
    empty_dir = tmp_path / "empty-bin"
    empty_dir.mkdir()
    assert (
        request_server_page.missing_command(
            {
                "command": "kc-test-planted-tool",
                "env": {"Path": str(empty_dir), "PATH": str(bin_dir)},
            }
        )
        == ""
    )


def test_change_shows_the_real_diff_and_redacts_a_stored_secret(env, tmp_path):
    secret = github_classic()
    _write_store(env, {"weather": {"command": "npx", "args": ["old"], "env": {"TOKEN": secret}}})
    store = CardStore(tmp_path / "c.json")
    new = {"command": "npx", "args": ["new"], "env": {"TOKEN": "fresh"}}

    async def go(c):
        status, card = await _ask(c, {"action": "change", "server": "weather", "entry": new})
        assert status == 200, card
        return card, await _apply(c, card)

    card, statuses = _run(store, env, go)
    assert card["title"] == "Change server: weather"
    rows = {r["label"]: r for r in card["changes"]}
    assert rows["Command"] == {"label": "Command", "before": "npx old", "after": "npx new"}
    assert rows["Environment"]["add"] == ["TOKEN=fresh"]
    # The stored secret never reaches the card the agent raised.
    assert rows["Environment"]["remove"] == ["TOKEN=[REDACTED: credential]"]
    assert secret not in json.dumps(card)
    assert statuses == [200, 200]
    assert _stored(env)["weather"] == new


@pytest.mark.parametrize(
    "field, label, sep, base",
    [
        ("env", "Environment", "=", {"command": "npx"}),
        ("headers", "Headers", ": ", {"url": "https://x.test"}),
    ],
)
@pytest.mark.parametrize(
    "old, new, side",
    [(None, "Paris", "add"), ("Rome", "Paris", "add"), ("Paris", None, "remove")],
    ids=["add", "change", "remove"],
)
def test_env_and_header_values_go_through_the_redactor_the_same_on_every_action(
    field, label, sep, base, old, new, side
):
    from kiro_crew.change_card_mcp_server import entry_rows

    secret = github_classic()

    def values(city: str | None) -> dict[str, str] | None:
        # The side the test reads holds CITY=Paris and the planted secret.
        if city is None:
            return None
        return {"CITY": city, "TOKEN": secret if city == "Paris" else "old"}

    old_v, new_v = values(old), values(new)
    before = None if old_v is None else {**base, field: old_v}
    after = None if new_v is None else {**base, field: new_v}
    rows = {r["label"]: r for r in entry_rows(before, after)}
    assert rows[label][side] == [f"CITY{sep}Paris", f"TOKEN{sep}[REDACTED: credential]"]
    assert secret not in json.dumps(rows)


def test_remove_sends_the_pages_remove(env, tmp_path):
    _write_store(env, {"weather": dict(ENTRY)})
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        status, card = await _ask(c, {"action": "remove", "server": "weather"})
        assert status == 200, card
        return card, await _apply(c, card)

    card, statuses = _run(store, env, go)
    assert card["title"] == "Remove server: weather"
    assert [s["path"] for s in card["plan"]["apply"]] == [
        "/api/mcp/apply",
        "/api/sessions/restart",
    ]
    assert statuses == [200, 200]
    assert _stored(env) == {}


def test_use_in_open_chats_now_unchecked_drops_the_restart(env, tmp_path):
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        status, card = await _ask(
            c,
            {
                "action": "add",
                "source": "custom",
                "server": "weather",
                "entry": ENTRY,
                "uses_chat_folder": True,
            },
        )
        assert status == 200, card
        r = await c.post(
            f"/api/cards/{card['id']}/preview",
            json={"params": {**card["params"], "use_now": False}, "revision": card["revision"]},
            headers={"X-Test-Auth": "owner"},
        )
        assert r.status == 200, await r.text()
        unchecked = await r.json()
        return unchecked, await _apply(c, unchecked)

    card, statuses = _run(store, env, go)
    # Recording the off stops nothing running, so it adds no restart.
    assert [s["path"] for s in card["plan"]["apply"]] == [
        "/api/mcp/custom",
        "/api/mcp-gateway/servers/stub",
    ]
    assert statuses == [200, 200]
    assert _stored(env)["weather"] == STAMPED
    assert env["restarts"] == 0


def test_cancel_writes_nothing(env, tmp_path):
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        status, card = await _ask(
            c, {"action": "add", "source": "custom", "server": "weather", "entry": ENTRY}
        )
        assert status == 200, card
        r = await c.post(
            f"/api/cards/{card['id']}/cancel",
            json={"revision": card["revision"]},
            headers={"X-Test-Auth": "owner"},
        )
        return r.status, store.get(card["id"])

    status, final = _run(store, env, go)
    assert status == 200
    assert final["status"] == "cancelled"
    assert not env["path"].exists()
    assert env["restarts"] == 0


@pytest.mark.parametrize(
    "body, code",
    [
        ({"action": "change", "server": "nope", "entry": ENTRY}, "not_found"),
        ({"action": "remove", "server": "nope"}, "not_found"),
        ({"action": "add", "source": "custom", "server": "weather"}, "invalid_param"),
        ({"action": "move", "server": "weather"}, "invalid_action"),
    ],
)
def test_a_request_that_cannot_apply_is_refused_with_its_reason(env, tmp_path, body, code):
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        return await _ask(c, body)

    status, out = _run(store, env, go)
    assert status in (400, 404, 409), out
    assert out["code"] == code


def test_a_plan_step_the_hook_does_not_record_raises_no_card(env, tmp_path, monkeypatch):
    # With the restart step unhooked, the card would run that step, record nothing
    # and stay applying.
    unhooked = catalog.HOOKED_ROUTES - {("POST", "/api/sessions/restart")}
    monkeypatch.setattr(catalog, "HOOKED_ROUTES", unhooked)
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        return await _ask(c, ADD)

    status, out = _run(store, env, go)
    assert (status, out.get("code")) == (400, "step_not_recorded"), out
    assert store.pending(None) == []


@pytest.mark.parametrize(
    "entry, reason",
    [
        ({**ENTRY, "timeout": 30}, "unknown spec key 'timeout'"),
        ({**ENTRY, "type": "stdio"}, "unknown spec key 'type'"),
        ({**ENTRY, "cwd": "/srv"}, "unknown spec key 'cwd'"),
        (
            {"command": "npx", "url": "https://mcp.example.com"},
            "spec cannot have both 'command' and 'url'",
        ),
        ({"url": "https://mcp.example.com", "env": {"A": "b"}}, "'env' is not valid on a remote"),
    ],
)
def test_an_add_the_page_would_refuse_raises_no_card(env, tmp_path, entry, reason):
    # The card's Apply is POST /api/mcp/custom: an entry that route refuses must
    # be refused when the agent asks, with the route's reason, not after Apply.
    assert reason in (mcp_custom._validate_spec(entry) or "")
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        return await _ask(c, {"action": "add", "source": "custom", "server": "w", "entry": entry})

    status, out = _run(store, env, go)
    assert status == 400, out
    assert out["code"] == "invalid_param"
    assert reason in out["error"]
    assert store.pending(None) == []


def test_a_change_to_a_field_other_flows_manage_raises_no_card(env, tmp_path):
    # The PUT keeps ``disabledTools`` as stored and refuses a save that edits it.
    _write_store(env, {"weather": {**ENTRY, "disabledTools": ["delete"]}})
    store = CardStore(tmp_path / "c.json")
    edited = {**ENTRY, "args": ["new"], "disabledTools": []}

    async def go(c):
        return await _ask(c, {"action": "change", "server": "weather", "entry": edited})

    status, out = _run(store, env, go)
    assert status == 400, out
    assert "'disabledTools' is managed by other flows" in out["error"]
    assert store.pending(None) == []


def test_a_change_that_keeps_a_managed_field_applies(env, tmp_path):
    _write_store(env, {"weather": {**ENTRY, "disabledTools": ["delete"]}})
    store = CardStore(tmp_path / "c.json")
    edited = {**ENTRY, "args": ["new"], "disabledTools": ["delete"]}

    async def go(c):
        status, card = await _ask(c, {"action": "change", "server": "weather", "entry": edited})
        assert status == 200, card
        return await _apply(c, card)

    assert _run(store, env, go) == [200, 200]
    assert _stored(env)["weather"] == edited


@pytest.mark.parametrize(
    "kind, params",
    [
        ("mcp.server", {"action": "add", "server": "weather", "entry": ENTRY}),
        # The one other card an agent could add a launch line with: one way to ask.
        ("mcp.add_custom", {"servers": {"weather": ENTRY}}),
    ],
)
def test_propose_change_cannot_raise_an_mcp_registry_write(env, tmp_path, kind, params):
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        r = await c.post(
            "/api/cards/agent/propose", json={"kind": kind, "params": params}, headers=AGENT
        )
        return r.status, (await r.json())["code"]

    assert _run(store, env, go) == (403, "use_request_server")


# ── Share this server with other chats and Bots ──


def _offer(card: dict[str, Any]) -> dict[str, Any] | None:
    return next((r for r in card["changes"] if r.get("field") == "share_offer"), None)


async def _repreview(c, card: dict[str, Any], **params: Any) -> dict[str, Any]:
    r = await c.post(
        f"/api/cards/{card['id']}/preview",
        json={"params": {**card["params"], **params}, "revision": card["revision"]},
        headers={"X-Test-Auth": "owner"},
    )
    assert r.status == 200, await r.text()
    return await r.json()


ADD = {"action": "add", "source": "custom", "server": "weather", "entry": ENTRY}


def test_an_entry_without_the_folder_claim_raises_no_card(env, tmp_path):
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        return await _ask(c, ADD, claim=False)

    status, out = _run(store, env, go)
    assert (status, out["code"]) == (400, "invalid_param")
    assert "uses_chat_folder" in out["error"]


async def _ask_shared(c, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """Raise the card with its sharing box ticked, as an add card starts."""
    status, card = await _ask(c, body)
    if status != 200:
        return status, card
    return status, await _repreview(c, card, share=True)


def test_a_safe_server_is_offered_sharing_checked_and_unticking_it_keeps_one_copy_per_chat(
    env, tmp_path
):
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        card = (await _ask(c, ADD))[1]
        return card, await _repreview(c, card, share=False)

    card, unticked = _run(store, env, go)
    # Sharing is an optimization people would not find otherwise, so it starts ticked.
    assert _offer(card) == {"field": "share_offer", "label": "Sharing", "after": True}
    # Sharing off for the install: the same Apply turns it on, then shares the
    # server with the launch the write produced.
    assert [s["path"].split("?")[0] for s in card["plan"]["apply"]] == [
        "/api/mcp/custom",
        "/api/mcp-gateway/enable",
        "/api/mcp-gateway/servers/launch",
        "/api/mcp-gateway/servers/stub",
        "/api/sessions/restart",
    ]
    assert _offer(unticked) == {"field": "share_offer", "label": "Sharing", "after": False}
    # The untick is recorded as an off, so the gateway's auto-share keeps it per chat.
    assert [s["path"].split("?")[0] for s in unticked["plan"]["apply"]] == [
        "/api/mcp/custom",
        "/api/mcp-gateway/servers/stub",
        "/api/sessions/restart",
    ]
    assert unticked["plan"]["apply"][1]["body"] == {"name": "weather", "stub": False}


def test_sharing_applies_with_the_launch_the_write_produced(env, tmp_path):
    env["sharing"]["sharing_on"] = True
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        card = (await _ask_shared(c, ADD))[1]
        return card, await _apply(c, card)

    card, statuses = _run(store, env, go)
    assert [(s["method"], s["path"].split("?")[0]) for s in card["plan"]["apply"]] == [
        ("POST", "/api/mcp/custom"),
        ("GET", "/api/mcp-gateway/servers/launch"),
        ("POST", "/api/mcp-gateway/servers/stub"),
        ("POST", "/api/sessions/restart"),
    ]
    assert statuses == [200, 200, 200, 200]
    assert _stored(env)["weather"] == STAMPED
    assert env["stubs"] == [
        {
            "name": "weather",
            "stub": True,
            "cwd_use": "not_used",
            "expected_launch": "launch-tok",
            "expected_entry": ENTRY,
        }
    ]
    assert env["enabled"] == []


@pytest.mark.parametrize("raises", [False, True])
def test_every_view_hears_the_launch_check_run_and_end(env, tmp_path, raises):
    env["sharing"]["sharing_on"] = True
    env["launch_raises"] = raises
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        statuses = await _apply(c, (await _ask_shared(c, ADD))[1])
        return statuses, [p["card"] for k, p in c.server.app["state"].frames if k == "card_update"]

    statuses, frames = _run(store, env, go)
    assert statuses == ([200, 502] if raises else [200, 200, 200, 200])
    told = env["told_in_launch"]
    # While the check runs, no other view reads the card as stopped partway.
    assert (told[-1]["status"], told[-1].get("step_running")) == ("applying", True)
    # Its answer, or its withdrawal when it raised, reaches every view.
    ended = frames[len(told)]
    assert (ended["status"], ended.get("step_running")) == ("applying", None)
    assert ended["resume"]["step"] == (1 if raises else 2)


@pytest.mark.parametrize(
    "body",
    [
        # The asking agent says it uses the folder.
        {**ADD, "uses_chat_folder": True},
        # Kiro Crew's own reading finds the folder in an arg or env value ...
        {**ADD, "entry": {"command": "npx", "args": ["-y", "some-tool", "."]}},
        {**ADD, "entry": {"command": "node", "args": ["server.js", "./data"]}},
        {
            **ADD,
            "entry": {"command": "uvx", "args": ["tool"], "env": {"ROOT": "${workspaceFolder}"}},
        },
        {**ADD, "entry": {"command": "uvx", "args": ["tool", "--root", "$PWD"]}},
        # A remote server runs no process here, so there is nothing to share.
        {**ADD, "entry": {"url": "https://mcp.example.com/sse"}},
    ],
)
def test_a_server_that_is_not_safe_to_share_has_no_box(env, tmp_path, body):
    env["sharing"]["sharing_on"] = True
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        return await _ask(c, body)

    status, card = _run(store, env, go)
    assert status == 200, card
    assert _offer(card) is None
    gateway = [s for s in card["plan"]["apply"] if "mcp-gateway" in s["path"]]
    if "url" in body["entry"]:
        assert gateway == []
    else:
        # Kept per chat and recorded, so the gateway's auto-share leaves it alone.
        assert [s["body"] for s in gateway] == [
            {"name": "weather", "stub": False, "cwd_use": "uses_cwd"}
        ]


@pytest.mark.parametrize("field", ["args", "env"])
@pytest.mark.parametrize(
    "value,uses_folder",
    [
        ("scripts/x.js", True),
        ("./x.py", True),
        ("server.py", True),
        ("index.mjs", True),
        ("src/main.ts", True),
        ("src", False),
        ("data/db.sqlite", True),
        ("./foo/*", True),
        ("../foo/?", True),
        (".\\foo\\*", True),
        ("..\\foo\\?", True),
        ("--root=./x", True),
        ("${workspaceFolder}", True),
        ("${workspaceFolder}/foo/*", True),
        (".", True),
        ("..", True),
        ("~", True),
        ("foo/*", True),
        ("data/*.json", True),
        ("foo/?", True),
        ("foo/[ab].py", True),
        ("foo/[!a].py", True),
        ("foo/[[]", True),
        ("foo/[]]", True),
        ("foo/[]a].py", True),
        ("src/**", True),
        ("a/**/b", True),
        ("src/*/", True),
        ("data/*.json/", True),
        (".*.json", False),
        ("*.json", False),
        ("*.{ts,js}", False),
        ("foo/[!]]", True),
        ("foo/[!]", True),
        (r"foo/[\a]", True),
        (r"foo/[\]]", True),
        (r"foo/\*", True),
        (r"foo/\?", True),
        (r"foo/\[ab]", True),
        (r"foo/\\*", True),
        ("foo/[", True),
        ("[ -f .env ] && . ./.env; exec node dist/server.js", True),
        ("test $? -eq 0 && node dist/index.js", True),
        ("cat config/*.env; exec node dist/server.js", True),
        ("docs/My Notes/*.md", True),
        pytest.param("[" * 50_000 + "/x", True, id="long-run-of-open-brackets"),
        ("index.cjs", True),
        ("@acme/weather-mcp", False),
        ("weather-mcp@1.0", False),
        ("-y", False),
        ("--script=index.js", True),
        ("https://x.test/a.js", False),
        ("/opt/x/server.py", False),
        ("~/server.py", False),
        ("${HOME}/server.py", False),
    ],
)
def test_relative_scripts_use_the_chat_folder(field, value, uses_folder):
    from kiro_crew.change_card_mcp_server import detects_chat_folder, safe_to_share

    entry = {"command": "node", field: [value] if field == "args" else {"SCRIPT": value}}
    assert detects_chat_folder("weather", entry) is uses_folder
    assert (
        safe_to_share(
            {"server": "weather", "uses_chat_folder": False},
            entry,
            {"share_exclusive": True},
        )
        is not uses_folder
    )


@pytest.mark.parametrize(
    "args,uses_folder",
    [
        pytest.param(["-cp", "lib/*", "com.example.McpServer"], True, id="java-classpath"),
        pytest.param(["src/*"], True, id="positional-src"),
        pytest.param([".config/*"], True, id="positional-dotdir"),
        pytest.param(["--include", "src/*"], True, id="include-split"),
        pytest.param(["--include=src/*"], True, id="include-inline"),
        pytest.param(["--glob=src/*.{ts,js}"], True, id="glob-braced-extension"),
        pytest.param(["--glob", "src/**/*.ts"], True, id="glob-recursive"),
        pytest.param(["--agent-sop-filter", "foo/*"], False, id="filter-split"),
        pytest.param(["--agent-sop-filter=foo/*"], False, id="filter-inline"),
        pytest.param(["--PreFilter", "docs/**/*.md"], False, id="mixed-case-recursive-filter"),
        pytest.param(["--filter=src/*/"], False, id="filter-trailing-slash"),
        pytest.param(["--filter", "team/?"], False, id="question-mark"),
        pytest.param(["--filter", "foo/[!]a].py"], False, id="negated-class"),
        pytest.param(["--filter", "foo/[!]"], True, id="unclosed-class"),
        pytest.param(["--filter", r"foo/\*"], True, id="escaped-star"),
        pytest.param(["--filter", "src/main"], True, id="literal-filter-path"),
        pytest.param(["--filter", "./foo/*"], True, id="explicit-root"),
        pytest.param(["--filter=${workspaceFolder}/*"], True, id="placeholder"),
        pytest.param(["--filter", "My Team/*"], True, id="whitespace"),
        pytest.param(["--filter", "foo/*", "src/*"], True, id="one-operand"),
        pytest.param(["--filter=foo/*", "src/*"], True, id="inline-consumes-operand"),
        pytest.param(["--filter", "--include=src/*"], True, id="other-flag-after-filter"),
        pytest.param(["--", "--filter", "src/*"], True, id="positional-after-double-dash"),
    ],
)
def test_only_a_filter_flag_exempts_a_glob(args, uses_folder):
    from kiro_crew.change_card_mcp_server import detects_chat_folder

    assert detects_chat_folder("files", {"command": "java", "args": args}) is uses_folder


@pytest.mark.parametrize(
    "entry,uses_folder",
    [
        pytest.param({"args": ["-c", 'exec "$HOME/bin/x"']}, False, id="quoted-home"),
        pytest.param({"args": ["-c", 'exec "${HOME}/bin/x"']}, False, id="quoted-braced-home"),
        pytest.param({"args": ["-c", "exec ~/bin/x --port=3000"]}, False, id="tilde-and-flag"),
        pytest.param(
            {"command": "/bin/dash", "args": ["-c", "exec /opt/x/server"]}, False, id="dash"
        ),
        pytest.param({"args": ["-c", "exec $HOME/bin/x data/db"]}, True, id="relative-word"),
        pytest.param({"args": ["-c", 'exec "$HOME/bin/x" ./data']}, True, id="quoted-then-word"),
        pytest.param({"args": ["-c", "exec / data/x"]}, True, id="word-after-root"),
        pytest.param({"args": ["-c", "cd src && exec ./x"]}, True, id="cd-first"),
        pytest.param({"args": ["-c", "exec $(cat ./cfg)"]}, True, id="substitution"),
        pytest.param({"args": ["-c", "exec /usr/bin/node $'./server.js'"]}, True, id="ansi-quote"),
        pytest.param({"args": ["-c", 'exec "~/bin/x"']}, True, id="quoted-tilde"),
        pytest.param({"args": ["-c", "exec '$HOME/bin/x'"]}, True, id="single-quoted-home"),
        pytest.param({"args": ["-c", 'exec "$HOME/bin/x']}, True, id="unclosed-quote"),
        pytest.param({"args": ["-c", "exec /opt/x/server *"]}, True, id="glob"),
        pytest.param({"args": ["-c", "exec /opt/x/server ~+"]}, True, id="tilde-plus"),
        pytest.param({"args": ["-c", "exec /opt/x ${PWD:-.}"]}, True, id="pwd-default"),
        pytest.param({"args": ["-c", "exec /${PWD#/}/x"]}, True, id="pwd-in-path"),
        pytest.param({"args": ["-c", "exec /opt/x/server > log/out"]}, True, id="redirect"),
        pytest.param({"args": ["-c", "exec $HOME/bin/x/y", "z"]}, True, id="positional"),
        pytest.param(
            {"args": ["-c", "exec $HOME/bin/x/y"], "env": {"HOME": "proj"}}, True, id="env-home"
        ),
        pytest.param(
            {"args": ["-c", "exec /opt/x"], "env": {"ROOT": "./data"}}, True, id="env-relative"
        ),
        pytest.param({"args": ["-c", "exec /opt/x"], "env": {"ENV": "rc.sh"}}, True, id="env-rc"),
        pytest.param({"args": ["-c", "\rexec /opt/x"]}, True, id="leading-carriage-return"),
        pytest.param({"command": "zsh", "args": ["-c", "exec /opt/x/y"]}, True, id="zsh"),
        pytest.param({"command": "bash", "args": ["-c", "exec /opt/x/y"]}, True, id="bash"),
        pytest.param({"command": "python3", "args": ["-c", "exec /opt/x/y"]}, True, id="python"),
    ],
)
def test_sh_exec_of_a_fixed_path_is_read_as_that_launch(entry, uses_folder):
    from kiro_crew.change_card_mcp_server import detects_chat_folder

    assert detects_chat_folder("x", {"command": "sh", **entry}) is uses_folder


@pytest.mark.parametrize("field", ["args", "env"])
@pytest.mark.parametrize(
    "value,uses_folder",
    [
        pytest.param(
            '["/usr/bin/python3", "-m", "pkg.helper", "--data-home", "/var/lib/x"]',
            False,
            id="argv-of-absolute-paths",
        ),
        pytest.param('{"root": "/var/lib/x", "retries": 3}', False, id="object-of-absolutes"),
        pytest.param("[]", False, id="empty-array"),
        pytest.param('{"root": {"retries": "/var/lib/x"}}', False, id="plain-keys-are-names"),
        pytest.param('{"./src": "/app"}', True, id="relative-path-as-a-key"),
        pytest.param('["python3", "./helper.py"]', True, id="relative-script-in-argv"),
        pytest.param('{"root": "data/db.sqlite"}', True, id="relative-path-in-object"),
        pytest.param('{"a": {"argv": ["node", ["../tool.js"]]}}', True, id="nested-relative"),
        pytest.param('["${workspaceFolder}/x"]', True, id="placeholder-in-array"),
        pytest.param("[not json]/data", True, id="not-json-keeps-the-path-rule"),
        pytest.param("[" * 100_000 + "/x", True, id="too-deep-keeps-the-path-rule"),
        pytest.param(
            '["/opt/x"' + ', "/opt/x"' * 2_000 + "]",
            True,
            id="past-the-size-bound-keeps-the-path-rule",
        ),
    ],
)
def test_a_json_value_is_read_by_the_strings_it_holds(field, value, uses_folder):
    from kiro_crew.change_card_mcp_server import detects_chat_folder

    entry = {"command": "node", field: [value] if field == "args" else {"HELPER": value}}
    assert detects_chat_folder("helper", entry) is uses_folder


def test_the_bracket_class_search_never_scans_a_run_of_open_brackets(monkeypatch):
    """A long run of ``[`` with no ``]`` is quadratic to scan, so the class search must see none of it.

    The length passed to the class matcher is counted instead of the clock: the first version of
    the check handed it all 160,000 characters (8.7 s on one host) and this fails there at once,
    with no timing bound.
    """
    import re as real_re

    from kiro_crew import change_card_mcp_server as mod

    scanned: list[int] = []

    class _CountingRe:
        def __getattr__(self, name):
            return getattr(real_re, name)

        def search(self, pattern, text, *args):
            if "[^]]" in pattern:  # the bracket-class pattern
                scanned.append(len(text))
                return None  # the length is the evidence; skip the quadratic scan itself
            return real_re.search(pattern, text, *args)

    monkeypatch.setattr(mod, "re", _CountingRe())

    for prefix in ("", "]"):
        value = prefix + "[" * 160_000 + "/x"
        assert mod.detects_chat_folder("sop", {"args": ["--filter", value]}) is True
        assert all(length <= len(prefix) for length in scanned)
        scanned.clear()
    # Control: the spy still recognizes the matcher, so an empty `scanned` above is not a blind spy.
    mod.detects_chat_folder("sop", {"args": ["--filter", "foo/[ab]"]})
    assert any(length > 0 for length in scanned)


@pytest.mark.parametrize(
    "name,args",
    [
        ("github", ["-y", "@modelcontextprotocol/server-github"]),
        ("gitlab", ["-y", "@acme/gitlab-mcp"]),
        ("git", ["mcp-server-git"]),
        ("filesystem", ["-y", "@modelcontextprotocol/server-filesystem"]),
        ("files", ["-y", "fs-mcp"]),
    ],
)
def test_a_server_or_package_name_alone_says_nothing_about_the_folder(name, args):
    from kiro_crew.change_card_mcp_server import detects_chat_folder, safe_to_share

    entry = {"command": "npx", "args": args}
    assert detects_chat_folder(name, entry) is False
    assert safe_to_share(
        {"server": name, "uses_chat_folder": False}, entry, {"share_exclusive": True}
    )


GITHUB = {
    "command": "npx",
    "args": ["-y", "@modelcontextprotocol/server-github"],
    "env": {"GITHUB_TOKEN_NAME": "a"},
}


def test_an_env_edit_on_a_shared_github_server_keeps_sharing_and_its_answer(env, tmp_path):
    _write_store(env, {"github": dict(GITHUB)})
    env["sharing"] = {"sharing_on": True, "shared": True, "cwd_use": "not_used"}
    store = CardStore(tmp_path / "c.json")
    new = {**GITHUB, "env": {"GITHUB_TOKEN_NAME": "b"}}

    async def go(c):
        return (await _ask(c, {"action": "change", "server": "github", "entry": new}))[1]

    card = _run(store, env, go)
    assert _offer(card) == {"field": "share_offer", "label": "Sharing", "after": True}
    assert not [r for r in card["changes"] if r.get("before") == "On"]
    stub_bodies = [s["body"] for s in card["plan"]["apply"] if s["path"].endswith("/stub")]
    assert [b["stub"] for b in stub_bodies] == [True]
    assert stub_bodies[0]["cwd_use"] == "not_used"


SHARING_OFF_ROW = {"label": "Sharing", "before": "On", "after": "Off"}


@pytest.mark.parametrize("cwd_use", ["not_used", "uses_cwd"])
def test_a_relative_path_on_a_shared_server_shows_sharing_off_and_keeps_the_answer(
    env, tmp_path, cwd_use
):
    _write_store(env, {"weather": dict(ENTRY)})
    env["sharing"] = {"sharing_on": True, "shared": True, "cwd_use": cwd_use}
    store = CardStore(tmp_path / "c.json")
    new = {**ENTRY, "args": ["-y", "@acme/weather-mcp", "./cache"]}

    async def go(c):
        return (await _ask(c, {"action": "change", "server": "weather", "entry": new}))[1]

    card = _run(store, env, go)
    assert _offer(card) is None
    assert SHARING_OFF_ROW in card["changes"]
    stub_steps = [s for s in card["plan"]["apply"] if s["path"].endswith("/stub")]
    assert [s["body"] for s in stub_steps] == [{"name": "weather", "stub": False}]


def test_a_folder_signal_with_no_recorded_answer_records_it_and_shows_sharing_off(env, tmp_path):
    _write_store(env, {"weather": dict(ENTRY)})
    env["sharing"] = {"sharing_on": True, "shared": True, "cwd_use": None}
    store = CardStore(tmp_path / "c.json")
    new = {**ENTRY, "args": ["-y", "@acme/weather-mcp", "./cache"]}

    async def go(c):
        return (await _ask(c, {"action": "change", "server": "weather", "entry": new}))[1]

    card = _run(store, env, go)
    assert SHARING_OFF_ROW in card["changes"]
    stub_steps = [s for s in card["plan"]["apply"] if s["path"].endswith("/stub")]
    assert [s["body"] for s in stub_steps] == [
        {"name": "weather", "stub": False, "cwd_use": "uses_cwd"}
    ]


@pytest.mark.parametrize("how", ["remove", "remote", "unchecked"])
@pytest.mark.parametrize("disabled", [True, False])
def test_every_unshare_shows_sharing_off(env, tmp_path, how, disabled):
    _write_store(env, {"weather": {**ENTRY, "disabled": disabled}})
    env["sharing"] = {"sharing_on": True, "shared": True, "cwd_use": "not_used"}
    store = CardStore(tmp_path / "c.json")
    body: dict[str, Any] = {"action": "remove", "server": "weather"}
    if how == "remote":
        body = {"action": "change", "server": "weather", "entry": {"url": "https://x.test/sse"}}
    elif how == "unchecked":
        body = {"action": "change", "server": "weather", "entry": {**ENTRY, "args": ["new"]}}

    async def go(c):
        card = (await _ask(c, body))[1]
        if how == "unchecked":
            card = await _repreview(c, card, share=False)
        return card

    card = _run(store, env, go)
    assert SHARING_OFF_ROW in card["changes"]
    assert [s for s in card["plan"]["apply"] if (s.get("body") or {}).get("stub") is False]


def test_an_env_edit_on_a_disabled_shared_server_applies_without_a_launch(
    env, tmp_path, monkeypatch
):
    from kiro_crew.mcp_gateway import launch_resolve

    _write_store(env, {"weather": {**ENTRY, "disabled": True}})
    env["sharing"] = {"sharing_on": True, "shared": True, "cwd_use": "not_used"}
    env["real_launch"] = True
    # Disabled entries have no resolved launch; use the real route's refusal.
    monkeypatch.setattr(launch_resolve, "resolve_launches", lambda names: {})
    store = CardStore(tmp_path / "c.json")
    new = {**ENTRY, "env": {"CITY": "Rome"}}

    async def go(c):
        status, card = await _ask(c, {"action": "change", "server": "weather", "entry": new})
        assert status == 200, card
        return card, await _apply(c, card)

    card, statuses = _run(store, env, go)
    assert statuses == [200, 200]
    assert env["restarts"] == 1
    assert _stored(env)["weather"] == {**new, "disabled": True}
    assert _offer(card) is None
    assert SHARING_OFF_ROW not in card["changes"]
    assert [(s["method"], s["path"]) for s in card["plan"]["apply"]] == [
        ("PUT", "/api/mcp/custom/weather"),
        ("POST", "/api/sessions/restart"),
    ]
    assert env["stubs"] == []
    assert env["enabled"] == []


def test_a_server_recorded_as_using_the_folder_has_no_box(env, tmp_path):
    _write_store(env, {"weather": dict(ENTRY)})
    env["sharing"] = {"sharing_on": True, "shared": False, "cwd_use": "uses_cwd"}
    store = CardStore(tmp_path / "c.json")
    new = {**ENTRY, "args": ["-y", "@acme/weather-mcp@2"]}

    async def go(c):
        return (await _ask(c, {"action": "change", "server": "weather", "entry": new}))[1]

    assert _offer(_run(store, env, go)) is None


def test_a_remove_offers_no_sharing(env, tmp_path):
    _write_store(env, {"weather": dict(ENTRY)})
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        return (await _ask(c, {"action": "remove", "server": "weather"}))[1]

    assert _offer(_run(store, env, go)) is None


def test_unchecking_sharing_on_a_shared_server_stops_sharing_it(env, tmp_path):
    _write_store(env, {"weather": dict(ENTRY)})
    env["sharing"] = {"sharing_on": True, "shared": True, "cwd_use": "not_used"}
    store = CardStore(tmp_path / "c.json")
    new = {**ENTRY, "args": ["-y", "@acme/weather-mcp@2"]}

    async def go(c):
        card = (await _ask(c, {"action": "change", "server": "weather", "entry": new}))[1]
        unchecked = await _repreview(c, card, share=False)
        return card, unchecked

    card, unchecked = _run(store, env, go)
    # A shared server stays shared by default, its new launch approved by the Apply.
    assert _offer(card)["after"] is True
    assert "/api/mcp-gateway/servers/stub" in [s["path"] for s in card["plan"]["apply"]]
    stub_steps = [s for s in unchecked["plan"]["apply"] if s["path"].endswith("/stub")]
    assert [s["body"] for s in stub_steps] == [{"name": "weather", "stub": False}]


def test_the_code_warning_shows_when_the_command_or_env_changes(env, tmp_path):
    remote = {"url": "https://x.test"}
    _write_store(env, {"weather": dict(ENTRY), "remote": dict(remote)})
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        env_only = (
            await _ask(
                c,
                {
                    "action": "change",
                    "server": "weather",
                    "entry": {**ENTRY, "env": {"CITY": "Rome"}},
                },
            )
        )[1]
        command = (
            await _ask(
                c, {"action": "change", "server": "weather", "entry": {**ENTRY, "args": ["other"]}}
            )
        )[1]
        added = (await _ask(c, {**ADD, "server": "news"}))[1]
        others = [
            (await _ask(c, {"action": "change", "server": "remote", "entry": {**remote, **extra}}))[
                1
            ]
            for extra in ({"scopes": ["read"]}, {"headers": {"X-City": "Paris"}})
        ]
        return env_only, command, added, others

    env_only, command, added, others = _run(store, env, go)
    # An env change alone (e.g. NODE_OPTIONS) changes the code that runs.
    assert env_only["risk"] == "code_exec"
    assert command["risk"] == "code_exec"
    assert added["risk"] == "code_exec"
    # A field that is neither the launch line nor env, headers included, does not.
    assert [o.get("risk") for o in others] == ["normal", "normal"], others


@pytest.mark.parametrize("source", ["cli", "template", "markdown", "mate", "app", "invalid"])
def test_a_second_declarer_has_no_share_offer(env, tmp_path, monkeypatch, source):
    from kiro_crew import agent as agent_facade

    _write_store(env, {"weather": dict(ENTRY)})
    if source == "app":
        monkeypatch.setattr(agent_facade, "_app_owned_mcp_keys", lambda: {"weather": True})
    else:
        path = {
            "cli": tmp_path / "kiro.mcp.json",
            "template": tmp_path / "agents" / "other.json",
            "markdown": tmp_path / "agents" / "other.md",
            "mate": tmp_path / "mates" / "other.json",
            "invalid": tmp_path / "kiro.mcp.json",
        }[source]
        path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps({"name": "other", "mcpServers": {"weather": ENTRY}})
        if source == "markdown":
            text = "---\n" + text + "\n---\n"
        elif source == "invalid":
            text = "{"
        path.write_text(text, encoding="utf-8")
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        status, card = await _ask(
            c,
            {"action": "change", "server": "weather", "entry": {**ENTRY, "args": ["new"]}},
        )
        assert status == 200, card
        assert _offer(card) is None
        return await _apply(c, card)

    assert _run(store, env, go) == [200, 200]
    assert env["stubs"] == []
    assert env["enabled"] == []


@pytest.mark.parametrize(
    "rel",
    [
        "agents/kirocrew.json",
        "agents/kirocrew-worker.json",
        "agents/kirocrew-heartbeat.json",
        "mates/kirocrew-mate-worker.json",
    ],
)
def test_a_spec_crew_derives_from_the_store_is_not_another_declarer(env, tmp_path, rel):
    # The default spec copies every store server and the worker spec copies the
    # default's servers, so a copy there is the store entry itself, not a second one.
    _write_store(env, {"weather": dict(ENTRY)})
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"name": path.stem, "mcpServers": {"weather": ENTRY}}), "utf-8")
    store = CardStore(tmp_path / "c.json")
    new = {**ENTRY, "args": ["new"]}

    async def go(c):
        return (await _ask(c, {"action": "change", "server": "weather", "entry": new}))[1]

    assert _offer(_run(store, env, go)) == {
        "field": "share_offer",
        "label": "Sharing",
        "after": False,
    }


@pytest.mark.parametrize("reason", ["declarer", "remote"])
def test_a_shared_server_refused_for_another_reason_records_no_folder_use(env, tmp_path, reason):
    # Only a chat-folder signal may record ``uses_cwd``; another reason to stop
    # sharing says nothing about the folder.
    _write_store(env, {"weather": dict(ENTRY)})
    env["sharing"] = {"sharing_on": True, "shared": True, "cwd_use": "not_used"}
    new: dict[str, Any] = {**ENTRY, "args": ["new"]}
    if reason == "declarer":
        other = tmp_path / "agents" / "other.json"
        other.parent.mkdir(parents=True, exist_ok=True)
        other.write_text(json.dumps({"name": "other", "mcpServers": {"weather": ENTRY}}), "utf-8")
    else:
        new = {"url": "https://mcp.example.com/sse"}
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        return (await _ask(c, {"action": "change", "server": "weather", "entry": new}))[1]

    card = _run(store, env, go)
    assert _offer(card) is None
    stub_steps = [s for s in card["plan"]["apply"] if s["path"].endswith("/stub")]
    assert [s["body"] for s in stub_steps] == [{"name": "weather", "stub": False}]


def test_a_url_move_over_stored_headers_raises_no_card(env, tmp_path):
    # The PUT refuses it (``url_change_with_stored_headers``), so the card must not
    # be raised for the person to approve and then fail on Apply.
    stored = {"url": "https://a.example.com/mcp", "headers": {"Authorization": "Bearer s"}}
    _write_store(env, {"remote": stored})
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        return await _ask(
            c,
            {"action": "change", "server": "remote", "entry": {"url": "https://b.example.com/mcp"}},
        )

    status, out = _run(store, env, go)
    assert status == 400, out
    assert out["code"] == "invalid_param"
    assert "cannot change 'url'" in out["error"]
    assert store.pending(None) == []


def _resolved_entry(entry):
    from kiro_crew.mcp_gateway.launch_approval import (
        ResolvedLaunch,
        env_fingerprint,
        launch_fingerprint,
    )

    return ResolvedLaunch(
        launch_fingerprint(entry["command"], entry.get("args", []), entry.get("env", {})),
        entry["command"],
        tuple(entry.get("args", [])),
        frozenset({env_fingerprint(entry.get("env", {}))}),
        tuple(sorted(entry.get("env", {}).items())),
    )


@pytest.mark.parametrize("difference", ["extra_launch", "args", "env", "command", "none"])
def test_apply_approves_only_the_entry_on_the_card(env, tmp_path, monkeypatch, difference):
    import sys

    from kiro_crew.mcp_gateway import launch_resolve

    entry = {**ENTRY, "command": sys.executable}
    other = {**entry, "args": ["different"]}
    if difference == "env":
        other = {**entry, "env": {"CITY": "Rome"}}
    elif difference == "command":
        other = {**entry, "command": "another-program"}
    elif difference == "none":
        other = entry
    env["sharing"]["sharing_on"] = True
    env["real_stub"] = True
    # The preview token really describes the changed launch set, so the old
    # freshness-only check would approve it. The card's entry is the boundary.
    env["launches"] = [_resolved_entry(other)]
    if difference == "extra_launch":
        env["launches"].append(_resolved_entry(entry))
    monkeypatch.setattr(
        launch_resolve, "resolve_launches", lambda names: {"weather": env["launches"]}
    )
    monkeypatch.setattr(mcp_mod, "refused_servers", lambda: {})
    approved = []
    monkeypatch.setattr(mcp_mod, "approve", lambda launches: approved.append(launches))
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        status, card = await _ask_shared(c, {**ADD, "entry": entry})
        assert status == 200, card
        assert _offer(card)["after"] is True
        statuses = await _apply(c, card)
        return statuses

    statuses = _run(store, env, go)
    assert _stored(env)["weather"] == {**entry, mcp_custom.MOUNT_ONLY_KEY: True}
    if difference == "none":
        assert statuses == [200, 200, 200, 200]
        assert approved == [{"weather": env["launches"]}]
        assert env["restarts"] == 1
    else:
        assert statuses == [200, 200, 409]
        assert env["stub_response"]["code"] == "launch_differs_from_card"
        assert approved == []
        assert env["restarts"] == 0


@pytest.mark.parametrize("expansion", ["path", "tilde", "home"])
def test_apply_shares_the_emitted_entry(env, tmp_path, monkeypatch, expansion):
    import sys

    from kiro_crew.agent_materialization import mcp_sources
    from kiro_crew.mcp_gateway import launch_resolve
    from kiro_crew.mcp_gateway.rewriter_launch import _resolve_target_command

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    entry = {"command": sys.executable, "args": ["--weather"], "env": {"CITY": "Paris"}}
    if expansion == "path":
        entry["env"] = {"PATH": str(tmp_path / "weather" / "bin")}
    elif expansion == "tilde":
        entry["args"] = ["~/weather/server.py"]
    else:
        entry["env"] = {"WEATHER_DATA": "${HOME}/weather/data"}

    async def rebuild():
        # Exercise the save's real spec-emission phase, not a hand-expanded oracle.
        servers = _stored(env)
        config = {"mcpServers": servers}
        sources = mcp_sources.McpSources(
            kirocrew=servers, kiro_global={}, provider_global={}, managed_names=set()
        )
        mcp_sources.resolve_mcp_servers(
            config,
            sources,
            lambda cmd, spec_env: (_resolve_target_command(cmd, spec_env, None), ""),
        )
        emitted = config["mcpServers"]["weather"]
        if expansion != "tilde":
            assert emitted != entry
        env["launches"] = [_resolved_entry(emitted)]
        return True

    monkeypatch.setattr(mcp_custom, "_rebuild_agent_config", rebuild)
    monkeypatch.setattr(
        launch_resolve, "resolve_launches", lambda names: {"weather": env["launches"]}
    )
    monkeypatch.setattr(mcp_mod, "refused_servers", lambda: {})
    approved = []
    monkeypatch.setattr(mcp_mod, "approve", lambda launches: approved.append(launches))
    env["sharing"]["sharing_on"] = True
    env["real_launch"] = env["real_stub"] = True
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        status, card = await _ask_shared(c, {**ADD, "entry": entry})
        assert status == 200, card
        assert _offer(card)["after"] is True
        return await _apply(c, card)

    assert _run(store, env, go) == [200, 200, 200, 200], env.get("stub_response")
    assert _stored(env)["weather"] == {**entry, mcp_custom.MOUNT_ONLY_KEY: True}
    assert approved == [{"weather": env["launches"]}]
    assert env["restarts"] == 1


def test_the_entry_guard_accepts_only_the_matching_complete_launch(monkeypatch):
    import sys

    from kiro_crew.mcp_gateway import launch_resolve, rewriter

    monkeypatch.setattr(rewriter, "_resolve_target_command", lambda *args: sys.executable)
    entry = {**ENTRY, "command": sys.executable}
    launch = _resolved_entry(entry)
    assert launch_resolve.matches_entry(entry, [launch])
    assert not launch_resolve.matches_entry(entry, [])
    assert not launch_resolve.matches_entry(entry, [launch, launch])
    assert not launch_resolve.matches_entry({**entry, "env": []}, [launch])


@pytest.mark.asyncio
async def test_cli_inherited_launch_cannot_be_approved_with_the_card_entry(toggle_home):
    import sys

    from kiro_crew.mcp_gateway import launch_resolve
    from kiro_crew.mcp_gateway.launch_approval import load_approvals

    entry = {"command": sys.executable, "args": ["shown"]}
    (toggle_home / "a.json").write_text(
        json.dumps(
            {"name": "a", "tools": ["@srv"], "mcpServers": {"srv": entry}, "includeMcpJson": False}
        ),
        encoding="utf-8",
    )
    (toggle_home / "b.json").write_text(
        json.dumps({"name": "b", "mcpServers": {}, "tools": ["@srv"]}), encoding="utf-8"
    )
    settings = toggle_home.parent / "settings" / "mcp.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(
        json.dumps({"mcpServers": {"srv": {**entry, "args": ["not-shown"]}}}), encoding="utf-8"
    )
    launches = await asyncio.to_thread(launch_resolve.resolve_launches, ["srv"])
    assert {launch.args for launch in launches["srv"]} == {("shown",), ("not-shown",)}
    token = mcp_mod.display_launches("srv", launches["srv"])["expected_launch"]
    before = load_approvals().approved_pairs
    response = await mcp_mod.api_mcp_gateway_set_stub(
        _stub_request(
            {
                "name": "srv",
                "stub": True,
                "cwd_use": "not_used",
                "expected_launch": token,
                "expected_entry": entry,
            }
        )
    )
    assert response.status == 409
    assert json.loads(response.body)["code"] == "launch_differs_from_card"
    assert load_approvals().approved_pairs == before


@pytest.mark.parametrize("tamper", ["remove", "replace"])
def test_card_step_cannot_drop_or_replace_the_expected_entry(env, tmp_path, tamper):
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        status, card = await _ask_shared(c, ADD)
        assert status == 200, card
        step = next(s for s in card["plan"]["apply"] if s["body"] and s["body"].get("stub"))
        fill = step["fill"][0]
        evidence = [{} for _ in range(fill["step"] + 1)]
        evidence[fill["step"]] = {"expected_launch": "fresh-token"}
        body = {**step["body"], "expected_launch": "fresh-token"}

        def match():
            return routes.match_step(
                step, method="POST", path=step["path"], query={}, body=body, evidence=evidence
            )

        assert match() is None
        if tamper == "remove":
            body.pop("expected_entry")
        else:
            body["expected_entry"] = {**ENTRY, "args": ["not-shown"]}
        assert match() == "body"

    _run(store, env, go)


def test_entry_guard_rejects_a_different_expansion_or_unresolved_command(monkeypatch):
    import sys
    from dataclasses import replace

    from kiro_crew.mcp_gateway import launch_resolve, rewriter

    entry = {**ENTRY, "command": sys.executable}
    launch = _resolved_entry(entry)
    changed = replace(launch, derived_env=frozenset({"different-effective-env"}))
    assert not launch_resolve.matches_entry(entry, [changed])
    monkeypatch.setattr(rewriter, "_resolve_target_command", lambda *args: "")
    assert not launch_resolve.matches_entry(entry, [launch])


@pytest.mark.parametrize("folder_use", [True, False])
def test_unsharing_restarts_open_chats_even_when_use_now_is_false(env, tmp_path, folder_use):
    _write_store(env, {"weather": dict(ENTRY)})
    env["sharing"] = {"sharing_on": True, "shared": True, "cwd_use": "not_used"}
    store = CardStore(tmp_path / "c.json")
    new = {**ENTRY, "args": ["./cache" if folder_use else "new"]}

    async def go(c):
        status, card = await _ask(c, {"action": "change", "server": "weather", "entry": new})
        assert status == 200, card
        card = await _repreview(c, card, share=False, use_now=False)
        return await _apply(c, card)

    assert _run(store, env, go) == [200, 200, 200]
    assert env["stubs"][0]["stub"] is False
    assert env["restarts"] == 1


@pytest.mark.parametrize("sharing_on", [True, False])
@pytest.mark.parametrize("action", ["add", "change"])
def test_sharing_with_use_now_false_builds_and_applies_without_a_restart(
    env, tmp_path, action, sharing_on
):
    # The share steps include a GET with no body; the restart check must read it.
    if action == "change":
        _write_store(env, {"weather": {**ENTRY, "args": ["old"]}})
    env["sharing"] = {
        "sharing_on": sharing_on,
        "shared": action == "change",
        "cwd_use": "not_used",
    }
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        status, card = await _ask(c, {**ADD, "action": action})
        assert status == 200, card
        card = await _repreview(c, card, share=True, use_now=False)
        return card, await _apply(c, card)

    card, statuses = _run(store, env, go)
    paths = [s["path"].split("?")[0] for s in card["plan"]["apply"]]
    assert "/api/mcp-gateway/servers/launch" in paths
    assert "/api/sessions/restart" not in paths
    assert all(st == 200 for st in statuses)
    assert env["stubs"][0]["stub"] is True
    assert env["restarts"] == 0


@pytest.mark.parametrize("action", ["add", "change"])
def test_whitespace_command_is_normalized_before_the_card_binds_its_launch(
    env, tmp_path, monkeypatch, action
):
    import sys

    from kiro_crew.mcp_gateway import launch_resolve, rewriter

    entry = {**ENTRY, "command": " npx "}
    normalized = mcp_custom._clean_spec(entry)
    if action == "change":
        _write_store(env, {"weather": {**ENTRY, "args": ["old"]}})
    env["sharing"] = {"sharing_on": True, "shared": action == "change", "cwd_use": "not_used"}
    env["real_stub"] = True
    env["launches"] = [_resolved_entry({**normalized, "command": sys.executable})]
    monkeypatch.setattr(
        rewriter,
        "_resolve_target_command",
        lambda command, *args: sys.executable if command == "npx" else None,
    )
    monkeypatch.setattr(
        launch_resolve, "resolve_launches", lambda names: {"weather": env["launches"]}
    )
    monkeypatch.setattr(mcp_mod, "refused_servers", lambda: {})
    approved = []
    monkeypatch.setattr(mcp_mod, "approve", lambda launches: approved.append(launches))
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        status, card = await _ask_shared(c, {**ADD, "action": action, "entry": entry})
        assert status == 200, card
        statuses = await _apply(c, card)
        return card, statuses

    card, statuses = _run(store, env, go)
    assert statuses == [200, 200, 200, 200], env.get("stub_response")
    stub = next(s for s in card["plan"]["apply"] if s["path"].endswith("/stub"))
    assert stub["body"]["expected_entry"] == normalized
    assert _stored(env)["weather"] == (STAMPED if action == "add" else normalized)
    assert approved == [{"weather": env["launches"]}]
    assert env["restarts"] == 1


@pytest.mark.parametrize("use_now", [True, False])
def test_remove_unshares_a_gone_server_and_restarts_chats(env, tmp_path, monkeypatch, use_now):
    from kiro_crew.config import loader

    config = tmp_path / "config.json"
    config.write_text(
        json.dumps({"mcp_gateway": {"enabled": True, "stub_servers": ["weather"]}}),
        encoding="utf-8",
    )
    # The data home, so the background history line's config write takes the lock too.
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    _write_store(env, {"weather": dict(ENTRY)})
    env["sharing"] = {"sharing_on": True, "shared": True, "cwd_use": "not_used"}
    env["real_stub"] = True
    unshared = []

    async def apply_stub(*, launch_approved, servers):
        # The real unshare route runs after removal, without a resolvable entry.
        assert _stored(env) == {}
        unshared.append(loader.KiroCrewConfig.load().mcp_gateway.stub_servers)
        return {"applied": True, "restart_required": False}

    store = CardStore(tmp_path / "c.json")

    async def go(c):
        c.app["state"]._mcp_gateway_apply_stub = apply_stub
        status, card = await _ask(c, {"action": "remove", "server": "weather"})
        assert status == 200, card
        card = await _repreview(c, card, use_now=use_now)
        assert _offer(card) is None
        return await _apply(c, card)

    assert _run(store, env, go) == [200, 200, 200]
    assert len(unshared) == 1 and "weather" not in unshared[0]
    assert "weather" not in loader.KiroCrewConfig.load().mcp_gateway.stub_servers
    assert _stored(env) == {}
    assert env["restarts"] == 1


@pytest.mark.parametrize(
    "action, before, submitted",
    [
        ("add", None, {"command": " npx ", "args": [], "env": {}}),
        ("add", None, {"url": "https://x.test", "scopes": [], "headers": {}}),
        (
            "change",
            {
                "url": "https://x.test",
                "oauthScopes": ["read"],
                "oauth": {"clientId": "old", "oauthScopes": ["read"], "issuer": "issuer"},
                "disabledTools": ["delete"],
            },
            {"url": "https://x.test", "scopes": ["write"], "clientId": "new"},
        ),
        (
            "change",
            {"url": "https://x.test", "oauthScopes": ["read"], "oauth": {"clientId": "old"}},
            {"url": "https://x.test"},
        ),
        (
            "change",
            {"url": "https://x.test", "oauthScopes": ["read"], "oauth": {"clientId": "old"}},
            {"url": "https://x.test", "oauthScopes": ["write"], "oauth": {"clientId": "new"}},
        ),
    ],
    ids=[
        "add-stdio",
        "add-remote",
        "change-internal-hints",
        "change-clear-hints",
        "change-wire-hints",
    ],
)
def test_card_rows_match_exactly_the_entry_apply_stores(env, tmp_path, action, before, submitted):
    from kiro_crew.change_card_mcp_server import entry_rows

    if before is not None:
        _write_store(env, {"weather": before})
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        status, card = await _ask(
            c,
            {
                "action": action,
                "source": "custom",
                "server": "weather",
                "entry": submitted,
                "uses_chat_folder": True,
            },
        )
        assert status == 200, card
        assert set(await _apply(c, card)) == {200}
        return card

    card = _run(store, env, go)
    entry_changes = [r for r in card["changes"] if r.get("label") != "Sharing"]
    assert entry_changes == entry_rows(before, _stored(env)["weather"])


@pytest.mark.parametrize("disabled", [True, False])
def test_add_refuses_disabled_instead_of_previewing_an_ignored_flag(env, tmp_path, disabled):
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        return await _ask(c, {**ADD, "entry": {**ENTRY, "disabled": disabled}})

    status, out = _run(store, env, go)
    assert status == 400, out
    assert out["code"] == "invalid_param"
    assert "disabled" in out["error"]
    assert store.pending(None) == []
    assert not env["path"].exists()


def test_remove_by_displayed_alias_removes_the_global_declaration(env, tmp_path):
    path = tmp_path / "kiro.mcp.json"
    path.write_text(
        json.dumps({"mcpServers": {"npm:@playwright/mcp": ENTRY, "other": ENTRY}}),
        encoding="utf-8",
    )
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        status, card = await _ask(c, {"action": "remove", "server": "playwright-mcp"})
        assert status == 200, card
        return await _apply(c, card)

    assert _run(store, env, go) == [200, 200]
    assert json.loads(path.read_text(encoding="utf-8"))["mcpServers"] == {"other": ENTRY}


@pytest.mark.parametrize("crew_entry", [False, True])
@pytest.mark.parametrize("field", ["args", "env"])
def test_remove_refuses_an_external_entry_changed_after_preview(env, tmp_path, crew_entry, field):
    path = tmp_path / "kiro.mcp.json"
    raw_name = "npm:@playwright/mcp"
    path.write_text(json.dumps({"mcpServers": {raw_name: ENTRY}}), encoding="utf-8")
    if crew_entry:
        _write_store(env, {"playwright-mcp": ENTRY})
    store = CardStore(tmp_path / "c.json")
    newer = {**ENTRY, field: ["new"] if field == "args" else {"CITY": "Rome"}}

    async def go(c):
        status, card = await _ask(c, {"action": "remove", "server": "playwright-mcp"})
        assert status == 200, card
        path.write_text(json.dumps({"mcpServers": {raw_name: newer}}), encoding="utf-8")
        step = card["plan"]["apply"][0]
        response = await c.post(step["path"], json=step["body"], headers=_card_headers(card))
        return response.status, await response.json()

    status, result = _run(store, env, go)
    assert (status, result.get("code")) == (409, "changed_since_preview")
    assert json.loads(path.read_text(encoding="utf-8"))["mcpServers"] == {raw_name: newer}
    if crew_entry:
        assert _stored(env) == {"playwright-mcp": ENTRY}
    assert env["restarts"] == 0


@pytest.mark.parametrize(
    "value, uses_folder",
    [
        ("--require=./x.cjs", True),
        ("--config=conf/x.json", True),
        ("-r=./x.cjs", True),
        ("--port=8080", False),
        ("--verbose", False),
        ("--url=https://x.test/a", False),
    ],
)
def test_option_operands_use_the_same_chat_folder_check(value, uses_folder):
    from kiro_crew.change_card_mcp_server import detects_chat_folder

    assert detects_chat_folder("weather", {"command": "node", "args": [value]}) is uses_folder


@pytest.mark.parametrize("value", ["foo/*", "--filter=foo/*"], ids=["plain", "flag-like"])
def test_an_env_value_never_receives_filter_flag_context(value):
    from kiro_crew.change_card_mcp_server import detects_chat_folder

    entry = {"command": "tool", "args": ["--filter"], "env": {"PATTERN": value}}
    assert detects_chat_folder("pattern", entry) is True


def test_an_add_for_kiro_cli_names_its_file_and_writes_both_stores(env, tmp_path):
    store = CardStore(tmp_path / "c.json")
    kiro_file = tmp_path / "kiro.mcp.json"

    async def go(c):
        status, card = await _ask(c, {**ADD, "target": "kiro-cli"})
        assert status == 200, card
        return card, await _apply(c, card)

    card, statuses = _run(store, env, go)
    rows = {r["label"]: r for r in card["changes"]}
    assert rows["Also written to"]["after"] == "~/.kiro/settings/mcp.json"
    assert card["params"]["target"] == "kiro-cli"
    assert all(s == 200 for s in statuses), statuses
    assert _stored(env)["weather"] == STAMPED
    assert json.loads(kiro_file.read_text(encoding="utf-8"))["mcpServers"]["weather"] == STAMPED


@pytest.mark.parametrize(
    "body",
    [
        {"action": "remove", "server": "weather", "target": "kiro-cli"},
        {"action": "remove", "server": "weather", "target": "project"},
        {**ADD, "target": "elsewhere"},
    ],
)
def test_a_target_other_than_an_add_to_crew_or_kiro_cli_raises_no_card(env, tmp_path, body):
    store = CardStore(tmp_path / "c.json")
    _write_store(env, {"weather": ENTRY})

    async def go(c):
        return await _ask(c, body)

    status, out = _run(store, env, go)
    assert status == 400, out
    assert out["code"] == "invalid_param"
    assert store.pending(None) == []


def test_a_plain_add_writes_only_the_crew_store(env, tmp_path):
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        status, card = await _ask(c, ADD)
        assert status == 200, card
        return card, await _apply(c, card)

    card, _statuses = _run(store, env, go)
    assert "Also written to" not in {r["label"] for r in card["changes"]}
    assert not (tmp_path / "kiro.mcp.json").exists()


def test_a_typed_mcp_add_raises_the_same_card_and_apply_writes_both_files(env, tmp_path):
    from kiro_crew.dashboard import mcp_typed_command

    # Sharing on: a typed add must still stay per-chat, with no Share box.
    env["sharing"]["sharing_on"] = True
    store = CardStore(tmp_path / "c.json")
    replies: list[str] = []
    slot = SimpleNamespace(key="slot-typed", agent="kirocrew")

    async def go(c):
        state = c.server.app["state"]
        state.push_slots_update = lambda: None
        outcome = await mcp_typed_command.answer_typed_mcp(
            state,
            slot,
            SK,
            "/mcp add --name weather --command npx --args -y,@acme/weather-mcp "
            "--env CITY=Paris --scope global",
            channel=False,
            reply_with=lambda _slot, text: replies.append(text),
        )
        (card,) = store.pending(None)
        return outcome, card, await _apply(c, card)

    outcome, card, statuses = _run(store, env, go)
    assert (outcome, replies) == ("card", [])
    assert card["kind"] == catalog.KIND_MCP_SERVER and card["params"]["target"] == "kiro-cli"
    assert _offer(card) is None
    assert all(s == 200 for s in statuses), statuses
    assert _stored(env)["weather"] == STAMPED
    kiro_file = tmp_path / "kiro.mcp.json"
    assert json.loads(kiro_file.read_text(encoding="utf-8"))["mcpServers"]["weather"] == STAMPED


@pytest.mark.parametrize(
    "how, steps",
    [
        ("change", ["PUT", "POST"]),
        ("add_shared", ["POST", "GET", "POST", "POST"]),
        ("add_shared_gateway_off", ["POST", "POST", "GET", "POST", "POST"]),
    ],
)
def test_every_step_is_recorded_so_the_card_ends_applied(env, tmp_path, how, steps):
    # A step on a route the card hook does not see would still write, but leave
    # the card pending or applying forever.
    if how == "change":
        _write_store(env, {"weather": {"command": "npx", "args": ["old"]}})
    env["sharing"]["sharing_on"] = how != "add_shared_gateway_off"
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        if how == "change":
            card = (await _ask(c, {"action": "change", "server": "weather", "entry": ENTRY}))[1]
        else:
            card = (await _ask_shared(c, ADD))[1]
        return card, await _apply(c, card)

    card, statuses = _run(store, env, go)
    assert [s["method"] for s in card["plan"]["apply"]] == steps
    assert all(s == 200 for s in statuses), statuses
    rec = store.get(card["id"])
    assert rec["status"] == STATUS_APPLIED, rec["status"]
