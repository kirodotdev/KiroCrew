"""The record All on reads: which MCP servers the list switched off while they ran.

The MCP Servers tab's All on switches a row back on only when it needs no confirming.
A registry install or a custom add lands ``disabled: true`` in Kiro Crew's own store, and
switching it on in the list is where the user confirms it, so a plain store mute cannot
say whether a row is safe to switch on. The batch apply's switch-off of a server the store
did not mute records that entry's launch digest in a top-level map of the store, beside
``mcpServers``; a row counts while its entry is muted and still has that launch.

Every filesystem seam is redirected into ``tmp_path`` by the shared ``sandbox`` fixture.
"""

from __future__ import annotations

import json
import re
from types import SimpleNamespace
from typing import Any

import pytest
from handlers_mcp_coverage_helpers import (  # noqa: F401
    _payload,
    _request,
    _write_global,
    sandbox_fixture,
)

from kiro_crew.dashboard.handlers import mcp as mcp_mod


def _store() -> dict[str, Any]:
    data = json.loads(mcp_mod._kirocrew_mcp_json().read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _write_store(data: dict[str, Any]) -> None:
    path = mcp_mod._kirocrew_mcp_json()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


async def _switch_off(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    # The agent spec rebuild is not under test and must not write the host's.
    monkeypatch.setattr(mcp_mod, "rebuild_agent_config_reporting", lambda: (None, True))
    change = {"name": name, "kirocrew": False, "kiroGlobal": True}
    resp = await mcp_mod.api_mcp_apply(_request({"changes": [change]}))
    assert resp.status == 200, _payload(resp)


@pytest.mark.asyncio
async def test_apply_records_the_launch_of_a_server_it_switches_off_while_running(
    sandbox: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mcp_mod, "_app_owned_mcp_servers", dict)
    _write_global(sandbox, {"weather": {"command": "wx", "args": ["--serve"]}})

    await _switch_off(monkeypatch, "weather")

    store = _store()
    entry = store["mcpServers"]["weather"]
    assert entry == {"command": "wx", "args": ["--serve"], "disabled": True}
    record = store[mcp_mod._SWITCHED_OFF_KEY]
    assert list(record) == ["weather"]
    assert re.fullmatch(r"[0-9a-f]{64}", record["weather"])
    assert mcp_mod._kirocrew_switched_off_names() == frozenset({"weather"})


_PLAYWRIGHT = {"command": "npx", "args": ["@playwright/mcp"]}


@pytest.mark.parametrize(
    "store, shared, name, edited",
    [
        # The store entry has no env, so the rebuild launches it with the shared one.
        pytest.param(
            {},
            {"weather": {"command": "wx", "args": ["--serve"]}},
            "weather",
            {"weather": {"command": "wx", "args": ["--serve"], "env": {"K": "v"}}},
            id="env-added",
        ),
        # The rebuild merges the raw store key onto the shared entry under that same key,
        # not onto the tool toggle's stub under the row name.
        pytest.param(
            {"npm:@playwright/mcp": _PLAYWRIGHT},
            {"playwright-mcp": {"disabledTools": ["x"]}},
            "playwright-mcp",
            {
                "playwright-mcp": {"disabledTools": ["x"]},
                "npm:@playwright/mcp": {**_PLAYWRIGHT, "env": {"K": "v"}},
            },
            id="raw-key-added",
        ),
    ],
)
def test_a_shared_config_edit_the_store_entry_inherits_ends_the_record(
    sandbox: SimpleNamespace,
    store: dict[str, Any],
    shared: dict[str, Any],
    name: str,
    edited: dict[str, Any],
) -> None:
    _write_store({"mcpServers": store})
    _write_global(sandbox, shared)
    mcp_mod._set_kirocrew_entry(name, enabled=False, record_switch_off=True)
    assert mcp_mod._kirocrew_switched_off_names() == frozenset({name})

    _write_global(sandbox, edited)

    assert mcp_mod._kirocrew_switched_off_names() == frozenset()


@pytest.mark.asyncio
async def test_an_installed_apps_server_is_switched_off_without_a_record(
    sandbox: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mcp_mod, "_app_owned_mcp_servers", lambda: {"notes:notes": "notes"})
    _write_global(sandbox, {"notes:notes": {"command": "n"}})

    await _switch_off(monkeypatch, "notes:notes")

    store = _store()
    assert store["mcpServers"]["notes:notes"]["disabled"] is True
    assert mcp_mod._SWITCHED_OFF_KEY not in store


@pytest.mark.parametrize(
    "before, spec",
    [
        pytest.param({}, {"command": "reg"}, id="registry-install"),
        pytest.param({"fresh": {"command": "c", "disabled": True}}, None, id="already-off"),
        pytest.param({"fresh": {"command": "c", "disabled": "false"}}, None, id="invalid-off"),
    ],
)
def test_a_server_that_was_not_running_is_never_recorded(
    sandbox: SimpleNamespace, before: dict[str, Any], spec: dict[str, Any] | None
) -> None:
    _write_store({"mcpServers": before})

    mcp_mod._set_kirocrew_entry("fresh", enabled=False, spec=spec, record_switch_off=True)

    store = _store()
    assert store["mcpServers"]["fresh"]["disabled"] is True
    assert mcp_mod._SWITCHED_OFF_KEY not in store
    assert mcp_mod._kirocrew_switched_off_names() == frozenset()


def test_a_changed_launch_or_a_switch_on_ends_the_record(sandbox: SimpleNamespace) -> None:
    _write_store({"mcpServers": {"a": {"command": "a"}, "b": {"command": "b"}}})
    for name in ("a", "b"):
        mcp_mod._set_kirocrew_entry(name, enabled=False, record_switch_off=True)
    assert mcp_mod._kirocrew_switched_off_names() == frozenset({"a", "b"})

    assert mcp_mod._replace_kirocrew_spec("a", {"command": "a2"})
    mcp_mod._set_kirocrew_entry("b", enabled=True)

    assert mcp_mod._kirocrew_switched_off_names() == frozenset()
    assert list(_store()[mcp_mod._SWITCHED_OFF_KEY]) == ["a"]


def test_an_auto_approve_edit_keeps_the_record(sandbox: SimpleNamespace) -> None:
    # autoApprove counts for a project approval, never for the launch All on compares.
    _write_store({"mcpServers": {"a": {"command": "a", "autoApprove": ["read"]}}})
    mcp_mod._set_kirocrew_entry("a", enabled=False, record_switch_off=True)
    store = _store()
    store["mcpServers"]["a"]["autoApprove"] = ["*"]
    _write_store(store)

    assert mcp_mod._kirocrew_switched_off_names() == frozenset({"a"})


def test_an_uninstall_drops_the_record_so_a_reinstall_needs_its_own_switch(
    sandbox: SimpleNamespace,
) -> None:
    _write_store({"mcpServers": {"reg": {"command": "r"}}})
    mcp_mod._set_kirocrew_entry("reg", enabled=False, record_switch_off=True)
    assert mcp_mod._kirocrew_switched_off_names() == frozenset({"reg"})

    assert mcp_mod._remove_kirocrew_entry("reg") == "removed"
    mcp_mod._set_kirocrew_entry("reg", enabled=False, spec={"command": "r"})

    assert _store()[mcp_mod._SWITCHED_OFF_KEY] == {}
    assert mcp_mod._kirocrew_switched_off_names() == frozenset()


def test_the_row_carries_the_record_only_while_the_store_mutes_it() -> None:
    store = {
        "weather": {"command": "wx", "disabled": True},
        "fresh": {"command": "f", "disabled": True},
    }
    rows = {name: {"name": name} for name in ("weather", "fresh", "live")}
    switched_off = frozenset({"weather", "live"})

    for row in rows.values():
        mcp_mod._stamp_config_state(row, {}, store, switched_off=switched_off)

    assert [n for n, row in rows.items() if row["switchedOffWhileOn"]] == ["weather"]
    assert rows["fresh"]["disabledIn"] == "kirocrew"
