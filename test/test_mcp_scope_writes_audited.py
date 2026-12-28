"""An MCP apply keeps every omitted scope, and each flag write is audited.

``POST /api/mcp/apply`` read an omitted ``kiroGlobal`` as ``false`` and removed the
server from ``~/.kiro/settings/mcp.json``, while every companion scope key kept its
current presence. ``POST /api/mcp/toggle`` and ``/api/mcp/toggle-all`` set the
``disabled`` flag with no security event that names the server, and the apply's
``mcp_scope_apply`` event gave only each scope's new state.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from handlers_mcp_coverage_helpers import sandbox_fixture  # noqa: F401
from handlers_mcp_coverage_helpers import _payload, _read_global, _request, _write_global

from kiro_crew.dashboard.handlers import mcp as mcp_mod
from kiro_crew.platform.interfaces import McpScope

pytestmark = pytest.mark.asyncio


def _rows(sandbox: SimpleNamespace, operation: str) -> list[str]:
    return [
        c.kwargs["resources"]
        for c in sandbox.sel.log_api_access.call_args_list
        if c.kwargs.get("operation") == operation
    ]


async def test_an_omitted_kiro_global_keeps_the_server_and_false_removes_it(
    sandbox: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mcp_mod, "rebuild_agent_config_reporting", lambda: (Path(), True))
    _write_global(sandbox, {"a": {"command": "a"}, "b": {"command": "b"}})

    resp = await mcp_mod.api_mcp_apply(_request({"changes": [{"name": "a", "kirocrew": True}]}))
    assert resp.status == 200, _payload(resp)
    assert set(_read_global(sandbox)) == {"a", "b"}
    assert _rows(sandbox, "mcp_scope_apply") == ["a mc=on(noop) kiro=on(noop)"]

    change = {"name": "a", "kirocrew": True, "kiroGlobal": False}
    resp = await mcp_mod.api_mcp_apply(_request({"changes": [change]}))
    assert resp.status == 200, _payload(resp)
    assert set(_read_global(sandbox)) == {"b"}
    assert _rows(sandbox, "mcp_scope_apply")[-1] == "a mc=on(added) kiro=off(removed)"


def _write_store(tmp_path: Path, servers: dict) -> Path:
    store = tmp_path / "crew" / "mcp.json"
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    return store


def _read_store(store: Path) -> dict:
    return json.loads(store.read_text(encoding="utf-8"))["mcpServers"]


async def test_an_omitted_kirocrew_keeps_a_server_that_is_off_in_kiro_crew(
    sandbox: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another scope, and a tool, change without turning the server back on."""
    monkeypatch.setattr(mcp_mod, "rebuild_agent_config_reporting", lambda: (Path(), True))
    _write_global(sandbox, {})
    store = _write_store(tmp_path, {"a": {"command": "a", "disabled": True}})

    resp = await mcp_mod.api_mcp_apply(_request({"changes": [{"name": "a", "kiroGlobal": True}]}))
    assert resp.status == 200, _payload(resp)
    assert _read_store(store)["a"] == {"command": "a", "disabled": True}
    assert set(_read_global(sandbox)) == {"a"}
    assert _rows(sandbox, "mcp_scope_apply") == ["a mc=off(noop) kiro=on(added)"]

    change = {"name": "a", "toolOverrides": {"search": False}}
    resp = await mcp_mod.api_mcp_apply(_request({"changes": [change]}))
    assert resp.status == 200, _payload(resp)
    assert _read_store(store)["a"]["disabled"] is True
    assert _read_store(store)["a"]["disabledTools"] == ["search"]


@pytest.mark.parametrize("muted", [False, True])
async def test_removing_the_last_shared_entry_keeps_the_omitted_kirocrew_state(
    sandbox: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, muted: bool
) -> None:
    monkeypatch.setattr(mcp_mod, "rebuild_agent_config_reporting", lambda: (Path(), True))
    entry = {"command": "a", **({"disabled": True} if muted else {})}
    _write_global(sandbox, {"a": entry})

    resp = await mcp_mod.api_mcp_apply(_request({"changes": [{"name": "a", "kiroGlobal": False}]}))
    assert resp.status == 200, _payload(resp)
    assert _read_global(sandbox) == {}
    assert _read_store(tmp_path / "crew" / "mcp.json")["a"] == entry
    state = "off" if muted else "on"
    assert _rows(sandbox, "mcp_scope_apply")[0].startswith(f"a mc={state}(")


async def test_removing_a_shared_entry_keeps_what_only_it_said(
    sandbox: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The launch, the switched-off state and the switched-off tools move to the store."""
    monkeypatch.setattr(mcp_mod, "rebuild_agent_config_reporting", lambda: (Path(), True))
    _write_global(
        sandbox,
        {
            "tuned": {"command": "t", "args": ["-x"]},
            "off": {"command": "o", "disabled": True},
            "tools": {"command": "s", "disabledTools": ["wipe"]},
        },
    )
    store = _write_store(
        tmp_path,
        {
            "tuned": {"disabledTools": ["search"]},
            "off": {"command": "o"},
            "tools": {"command": "s", "disabledTools": ["search"]},
        },
    )
    changes = [{"name": n, "kiroGlobal": False} for n in ("tuned", "off", "tools")]

    resp = await mcp_mod.api_mcp_apply(_request({"changes": changes}))
    assert resp.status == 200, _payload(resp)
    assert _read_global(sandbox) == {}
    assert _read_store(store) == {
        "tuned": {"command": "t", "args": ["-x"], "disabledTools": ["search"]},
        "off": {"command": "o", "disabled": True},
        "tools": {"command": "s", "disabledTools": ["search", "wipe"]},
    }


@pytest.mark.parametrize(
    ("shared", "own", "kept"),
    [
        # Crew's own fields win; the ones only the shared entry has come along.
        (
            {"command": "node", "args": ["srv.js"], "env": {"A": "1"}, "timeout": 5},
            {"command": "node", "env": {"A": "2"}},
            {"command": "node", "args": ["srv.js"], "env": {"A": "2"}, "timeout": 5},
        ),
        ({"type": "registry"}, None, {"type": "registry"}),
        ({"type": "registry"}, {"timeout": 5}, {"type": "registry", "timeout": 5}),
        # A program and an address are two servers: neither gets the other's launch.
        (
            {"command": "node", "args": ["srv.js"], "timeout": 5},
            {"url": "https://mcp.example.com/mcp"},
            {"url": "https://mcp.example.com/mcp", "timeout": 5},
        ),
        ({"command": "node", "args": ["srv.js"]}, {"type": "registry"}, {"type": "registry"}),
    ],
)
async def test_removing_the_last_shared_entry_leaves_a_whole_server_in_the_store(
    sandbox: SimpleNamespace,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    shared: dict,
    own: dict | None,
    kept: dict,
) -> None:
    monkeypatch.setattr(mcp_mod, "rebuild_agent_config_reporting", lambda: (Path(), True))
    _write_global(sandbox, {"a": shared})
    store = _write_store(tmp_path, {} if own is None else {"a": own})

    resp = await mcp_mod.api_mcp_apply(_request({"changes": [{"name": "a", "kiroGlobal": False}]}))
    assert resp.status == 200, _payload(resp)
    assert _read_global(sandbox) == {}
    assert _read_store(store) == {"a": kept}


async def test_a_pointer_to_the_admins_catalog_moves_to_another_shared_file(
    sandbox: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mcp_mod, "rebuild_agent_config_reporting", lambda: (Path(), True))
    cc_path = tmp_path / "cc.json"
    cc_path.write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")
    monkeypatch.setattr(mcp_mod, "_extra_mcp_scopes", lambda: [McpScope("cc", cc_path, None)])
    _write_global(sandbox, {"a": {"type": "registry"}})
    store = _write_store(tmp_path, {})

    change = {"name": "a", "kiroGlobal": False, "ccGlobal": True}
    resp = await mcp_mod.api_mcp_apply(_request({"changes": [change]}))
    assert resp.status == 200, _payload(resp)
    assert _read_global(sandbox) == {} and _read_store(store) == {}
    assert json.loads(cc_path.read_text(encoding="utf-8"))["mcpServers"] == {
        "a": {"type": "registry"}
    }


@pytest.mark.parametrize("answer", ["raises", "ambiguous", "missing_spec", "corrupt"])
async def test_a_server_that_cannot_reach_its_new_file_stays_in_the_old_one(
    sandbox: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    monkeypatch.setattr(mcp_mod, "rebuild_agent_config_reporting", lambda: (Path(), True))
    cc_path = tmp_path / "cc.json"
    cc_path.write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")
    monkeypatch.setattr(mcp_mod, "_extra_mcp_scopes", lambda: [McpScope("cc", cc_path, None)])
    pointer = {"type": "registry"}
    _write_global(sandbox, {"a": pointer})
    _write_store(tmp_path, {})
    write = mcp_mod._set_scope_entry

    def set_scope_entry(path: Path, name: str, **kwargs: object) -> str:
        if path != cc_path:
            return write(path, name, **kwargs)
        if answer == "raises":
            raise OSError("read-only file system")
        return answer

    monkeypatch.setattr(mcp_mod, "_set_scope_entry", set_scope_entry)
    request = _request({"changes": [{"name": "a", "kiroGlobal": False, "ccGlobal": True}]})
    if answer == "raises":
        with pytest.raises(OSError, match="read-only"):
            await mcp_mod.api_mcp_apply(request)
    else:
        resp = await mcp_mod.api_mcp_apply(request)
        assert resp.status == (500 if answer == "corrupt" else 409), _payload(resp)
    assert _read_global(sandbox) == {"a": pointer}


async def test_a_removal_that_a_file_does_not_take_is_refused(
    sandbox: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another program renames the entry between the check of the names and the write."""
    monkeypatch.setattr(mcp_mod, "rebuild_agent_config_reporting", lambda: (Path(), True))
    _write_global(sandbox, {"team-foo": {"command": "a"}})
    _write_store(tmp_path, {})
    by_now = {"team/foo": {"command": "a"}, "other:team/foo": {"command": "b"}}
    write = mcp_mod._set_scope_entry

    def set_scope_entry(path: Path, name: str, **kwargs: object) -> str:
        _write_global(sandbox, by_now)
        return write(path, name, **kwargs)

    monkeypatch.setattr(mcp_mod, "_set_scope_entry", set_scope_entry)
    outcomes: list[str] = []
    monkeypatch.setattr(
        mcp_mod,
        "sel",
        lambda: SimpleNamespace(log_api_access=lambda **k: outcomes.append(k["outcome"])),
    )

    change = {"name": "team-foo", "kiroGlobal": False}
    resp = await mcp_mod.api_mcp_apply(_request({"changes": [change]}))
    assert (resp.status, _payload(resp)["code"]) == (409, "mcp_change_refused")
    assert _read_global(sandbox) == by_now
    assert outcomes == ["error"]


async def test_an_entry_that_only_lists_tools_does_not_stand_in_for_the_server(
    sandbox: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The provider file still names the server, but nothing in it launches one."""
    monkeypatch.setattr(mcp_mod, "rebuild_agent_config_reporting", lambda: (Path(), True))
    cc_path = tmp_path / "cc.json"
    cc_path.write_text(json.dumps({"mcpServers": {"a": {"disabledTools": ["x"]}}}), "utf-8")
    monkeypatch.setattr(mcp_mod, "_extra_mcp_scopes", lambda: [McpScope("cc", cc_path, None)])
    pointer = {"type": "registry"}
    _write_global(sandbox, {"a": pointer})
    store = _write_store(tmp_path, {})

    for on, in_global in ((False, {}), (True, {"a": pointer})):
        change = {"name": "a", "kiroGlobal": on}
        resp = await mcp_mod.api_mcp_apply(_request({"changes": [change]}))
        assert resp.status == 200, _payload(resp)
        assert _read_global(sandbox) == in_global
        assert _read_store(store) == {"a": pointer}


async def test_a_server_no_file_holds_any_more_is_refused_and_the_rest_is_saved(
    sandbox: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Uninstalled in another tab, then shared from the list that still shows it."""
    monkeypatch.setattr(mcp_mod, "rebuild_agent_config_reporting", lambda: (Path(), True))
    _write_global(sandbox, {})
    store = _write_store(tmp_path, {"b": {"command": "b"}})
    rows: list[tuple[str, str]] = []
    monkeypatch.setattr(
        mcp_mod,
        "sel",
        lambda: SimpleNamespace(
            log_api_access=lambda **k: rows.append((k["resources"].split()[0], k["outcome"]))
        ),
    )

    gone = {"name": "gone", "kiroGlobal": True, "toolOverrides": {"x": False}}
    changes = [gone, {"name": "b", "kiroGlobal": True}]
    resp = await mcp_mod.api_mcp_apply(_request({"changes": changes}))
    body = _payload(resp)
    assert (resp.status, body["code"]) == (409, "mcp_change_refused")
    assert "gone" in body["error"] and " b" not in body["error"].split(":")[0]
    assert _read_global(sandbox) == {"b": {"command": "b"}}
    assert _read_store(store) == {"b": {"command": "b"}}
    assert rows == [("gone", "error"), ("b", "ok")]


async def test_a_pointer_to_the_admins_catalog_can_be_shared_again(
    sandbox: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Off in Kiro CLI, Kiro Crew's store holds the only pointer. The files are read off
    the event loop, and a change that adds the server to none of them needs no spec."""
    monkeypatch.setattr(mcp_mod, "rebuild_agent_config_reporting", lambda: (Path(), True))
    pointer = {"type": "registry", "timeout": 5}
    _write_global(sandbox, {"a": pointer})
    store = _write_store(tmp_path, {})
    loop_thread = threading.get_ident()
    asked: list[str] = []
    find = mcp_mod._spec_for_another_scope

    def spec_for_another_scope(name: str) -> dict | None:
        assert threading.get_ident() != loop_thread
        asked.append(name)
        return find(name)

    monkeypatch.setattr(mcp_mod, "_spec_for_another_scope", spec_for_another_scope)

    async def share(on: bool) -> None:
        resp = await mcp_mod.api_mcp_apply(_request({"changes": [{"name": "a", "kiroGlobal": on}]}))
        assert resp.status == 200, _payload(resp)

    await share(False)
    assert _read_global(sandbox) == {} and _read_store(store) == {"a": pointer}
    assert asked == []
    await share(True)
    assert _read_global(sandbox) == {"a": pointer}
    assert asked == ["a"]


async def test_removing_a_shared_entry_goes_by_the_store_and_not_by_the_agent_file(
    sandbox: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent file still shows the last rebuild, where the tool is off already."""
    monkeypatch.setattr(mcp_mod, "rebuild_agent_config_reporting", lambda: (Path(), True))
    cc_path = tmp_path / "cc.json"
    cc_path.write_text(json.dumps({"mcpServers": {"a": {"command": "a"}}}), encoding="utf-8")
    monkeypatch.setattr(mcp_mod, "_extra_mcp_scopes", lambda: [McpScope("cc", cc_path, None)])
    entry = {"command": "a", "disabledTools": ["wipe"]}
    _write_global(sandbox, {"a": entry})
    monkeypatch.setattr(mcp_mod, "_read_agent_spec", lambda *a, **k: {"mcpServers": {"a": entry}})
    store = _write_store(tmp_path, {})

    resp = await mcp_mod.api_mcp_apply(_request({"changes": [{"name": "a", "kiroGlobal": False}]}))
    assert resp.status == 200, _payload(resp)
    assert _read_global(sandbox) == {}
    assert _read_store(store) == {"a": {"disabledTools": ["wipe"]}}


@pytest.mark.parametrize(
    ("own", "change", "kept"),
    [
        (None, {}, {"disabledTools": ["export", "wipe"]}),
        ({"timeout": 5}, {}, {"timeout": 5, "disabledTools": ["export", "wipe"]}),
        # A list the store has already, and a file that goes too, hold nothing to carry.
        ({"disabledTools": ["search"]}, {}, {"disabledTools": ["search", "wipe"]}),
        (None, {"ccGlobal": False}, {"command": "a", "disabledTools": ["wipe"]}),
    ],
)
async def test_removing_a_shared_entry_keeps_the_tools_the_next_file_switches_off(
    sandbox: SimpleNamespace,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    own: dict | None,
    change: dict,
    kept: dict,
) -> None:
    """The provider file mounts next, and a list in the store would replace its list."""
    monkeypatch.setattr(mcp_mod, "rebuild_agent_config_reporting", lambda: (Path(), True))
    cc_path = tmp_path / "cc.json"
    cc = {"mcpServers": {"a": {"command": "a", "disabledTools": ["export"]}}}
    cc_path.write_text(json.dumps(cc), encoding="utf-8")
    monkeypatch.setattr(mcp_mod, "_extra_mcp_scopes", lambda: [McpScope("cc", cc_path, None)])
    _write_global(sandbox, {"a": {"command": "a", "disabledTools": ["wipe"]}})
    store = _write_store(tmp_path, {} if own is None else {"a": own})

    changes = [{"name": "a", "kiroGlobal": False, **change}]
    resp = await mcp_mod.api_mcp_apply(_request({"changes": changes}))
    assert resp.status == 200, _payload(resp)
    assert _read_global(sandbox) == {}
    assert _read_store(store) == {"a": kept}


@pytest.mark.parametrize("answer", ["raises", "unreadable", "corrupt", "ambiguous"])
async def test_a_shared_entry_stays_when_the_store_cannot_take_over_what_it_says(
    sandbox: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    monkeypatch.setattr(mcp_mod, "rebuild_agent_config_reporting", lambda: (Path(), True))
    entry = {"command": "a", "disabledTools": ["wipe"]}
    _write_global(sandbox, {"a": entry})
    store = _write_store(tmp_path, {"a": {"command": "a"}})

    def cannot_write(path: Path, _data: object) -> None:
        assert path == store, "a shared file was written first"
        raise OSError("read-only file system")

    request = _request({"changes": [{"name": "a", "kiroGlobal": False}]})
    if answer == "raises":
        monkeypatch.setattr(mcp_mod, "_atomic_write", cannot_write)
        with pytest.raises(OSError, match="read-only"):
            await mcp_mod.api_mcp_apply(request)
    else:
        monkeypatch.setattr(mcp_mod, "_keep_what_leaves", lambda *_args: answer)
        resp = await mcp_mod.api_mcp_apply(request)
        assert resp.status == (409 if answer == "ambiguous" else 500), _payload(resp)
    assert _read_global(sandbox) == {"a": entry}
    assert _read_store(store) == {"a": {"command": "a"}}


async def test_turning_a_switched_off_shared_entry_on_leaves_kiro_crew_off(
    sandbox: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mcp_mod, "rebuild_agent_config_reporting", lambda: (Path(), True))
    _write_global(sandbox, {"a": {"command": "a", "disabled": True}})
    store = _write_store(tmp_path, {"a": {"command": "a"}})

    resp = await mcp_mod.api_mcp_apply(_request({"changes": [{"name": "a", "kiroGlobal": True}]}))
    assert resp.status == 200, _payload(resp)
    assert _read_global(sandbox) == {"a": {"command": "a"}}
    assert _read_store(store) == {"a": {"command": "a", "disabled": True}}

    resp = await mcp_mod.api_mcp_apply(_request({"changes": [{"name": "a", "kirocrew": True}]}))
    assert resp.status == 200, _payload(resp)
    assert _read_store(store) == {"a": {"command": "a"}}


async def test_a_tool_change_keeps_the_other_tools_a_provider_file_switches_off(
    sandbox: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The store's list replaces a provider file's, so it starts from that one."""
    monkeypatch.setattr(mcp_mod, "rebuild_agent_config_reporting", lambda: (Path(), True))
    cc_path = tmp_path / "cc.json"
    cc = {"mcpServers": {"a": {"command": "a", "disabledTools": ["wipe"]}}}
    cc_path.write_text(json.dumps(cc), encoding="utf-8")
    monkeypatch.setattr(mcp_mod, "_extra_mcp_scopes", lambda: [McpScope("cc", cc_path, None)])
    _write_global(sandbox, {})
    store = _write_store(tmp_path, {"a": {"command": "a"}})

    async def tools_after(**overrides: bool) -> list[str]:
        change = {"name": "a", "toolOverrides": overrides}
        resp = await mcp_mod.api_mcp_apply(_request({"changes": [change]}))
        assert resp.status == 200, _payload(resp)
        return _read_store(store)["a"]["disabledTools"]

    assert await tools_after(search=False) == ["wipe", "search"]
    assert await tools_after(search=True, wipe=True) == []

    _write_store(tmp_path, {"a": {"command": "a"}})
    change = {"name": "a", "ccGlobal": False}
    resp = await mcp_mod.api_mcp_apply(_request({"changes": [change]}))
    assert resp.status == 200, _payload(resp)
    assert _read_store(store) == {"a": {"command": "a", "disabledTools": ["wipe"]}}


async def test_a_tool_change_takes_nothing_from_a_file_that_does_not_apply(
    sandbox: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Kiro global holds the server, so a provider file's list never applies."""
    monkeypatch.setattr(mcp_mod, "rebuild_agent_config_reporting", lambda: (Path(), True))
    cc_path = tmp_path / "cc.json"
    cc = {"mcpServers": {"a": {"command": "a", "disabledTools": ["export"]}}}
    cc_path.write_text(json.dumps(cc), encoding="utf-8")
    monkeypatch.setattr(mcp_mod, "_extra_mcp_scopes", lambda: [McpScope("cc", cc_path, None)])
    _write_global(sandbox, {"a": {"command": "a"}})
    store = _write_store(tmp_path, {"a": {"command": "a"}})

    change = {"name": "a", "toolOverrides": {"search": False}}
    resp = await mcp_mod.api_mcp_apply(_request({"changes": [change]}))
    assert resp.status == 200, _payload(resp)
    assert _read_store(store)["a"]["disabledTools"] == ["search"]


async def test_a_toggle_names_the_server_the_file_and_the_state_change(
    sandbox: SimpleNamespace, tmp_path: Path
) -> None:
    _write_global(sandbox, {"b": {"command": "b"}})
    resp = await mcp_mod.api_mcp_toggle(_request({"name": "b", "enabled": False}))
    assert resp.status == 200, _payload(resp)
    assert _rows(sandbox, "mcp_toggle") == [f"b file={sandbox.global_json} enabled=true->false"]

    # A server only Kiro Crew's own store holds has its flag, and its event, there.
    store = tmp_path / "crew" / "mcp.json"
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text(json.dumps({"mcpServers": {"own": {"command": "o"}}}), encoding="utf-8")
    resp = await mcp_mod.api_mcp_toggle(_request({"name": "own", "enabled": False}))
    assert resp.status == 200, _payload(resp)
    assert _rows(sandbox, "mcp_toggle")[-1] == f"own file={store} enabled=true->false"


async def test_toggle_all_logs_each_server_with_its_state_before(
    sandbox: SimpleNamespace,
) -> None:
    _write_global(sandbox, {"a": {"command": "a"}, "b": {"command": "b", "disabled": True}})
    resp = await mcp_mod.api_mcp_toggle_all(_request({"enabled": True}))
    assert resp.status == 200, _payload(resp)
    assert sorted(_rows(sandbox, "mcp_toggle_all")) == [
        f"a file={sandbox.global_json} enabled=true->true",
        f"b file={sandbox.global_json} enabled=false->true",
    ]


async def test_an_omitted_scope_keeps_a_muted_server_muted(
    sandbox: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(mcp_mod, "rebuild_agent_config_reporting", lambda: (Path(), True))
    cc_path = tmp_path / "cc.json"
    cc_path.write_text(
        json.dumps({"mcpServers": {"a": {"command": "a", "disabled": True}}}), encoding="utf-8"
    )
    monkeypatch.setattr(mcp_mod, "_extra_mcp_scopes", lambda: [McpScope("cc", cc_path, None)])
    _write_global(sandbox, {"a": {"command": "a", "disabled": True}})

    resp = await mcp_mod.api_mcp_apply(_request({"changes": [{"name": "a", "kirocrew": False}]}))
    assert resp.status == 200, _payload(resp)
    assert _read_global(sandbox) == {"a": {"command": "a", "disabled": True}}
    cc = json.loads(cc_path.read_text(encoding="utf-8"))["mcpServers"]
    assert cc == {"a": {"command": "a", "disabled": True}}
