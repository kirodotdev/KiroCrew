"""Change cards: the reader helpers behind an MCP, crewmate or schedule card's rows.

What a card shows and checks comes from the gateway's own reads of the current state.
These pin the small readers the card routes otherwise reach only through stubs: the
global MCP entry a server row reads (and its fallback to the discovered servers), an
MCP config saved with a byte-order mark reading as the same file without one, a
scope file that cannot be decoded reading as unreadable, the registry facts an MCP
install card displays, the server names an MCP undo plan removes, a crewmate's display
label, a schedule's editable fields, and the preview of a cron expression that never
runs.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import change_card_catalog as catalog
from kiro_crew import mcp_discovery
from kiro_crew.agent_files import ASSISTANT_DEFAULT_DISPLAY_NAME, ASSISTANT_MEMBER_NAME
from kiro_crew.config import loader
from kiro_crew.cron_service import schedule
from kiro_crew.dashboard import change_cards as cards
from kiro_crew.dashboard.handlers import mcp as mcp_handlers
from kiro_crew.dashboard.handlers import mcp_discover


def _discovered(monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
    servers = [SimpleNamespace(name=name) for name in names]
    monkeypatch.setattr(mcp_discovery, "list_servers", lambda: servers)


def _global_mcp_json(monkeypatch: pytest.MonkeyPatch, path: Any) -> None:
    monkeypatch.setattr(mcp_handlers, "_GLOBAL_MCP_JSON", path)


# ── the global MCP entry a server row reads ──


def test_a_server_in_the_global_mcp_json_is_read_from_there(tmp_path, monkeypatch):
    path = tmp_path / "mcp.json"
    entry = {"command": "uvx", "args": ["alpha-mcp"]}
    path.write_text(json.dumps({"mcpServers": {"alpha": entry}}), encoding="utf-8")
    _global_mcp_json(monkeypatch, path)
    _discovered(monkeypatch)

    assert cards._mcp_global_entry("alpha") == (True, entry)


def test_a_server_missing_from_the_file_exists_only_when_discovery_lists_it(tmp_path, monkeypatch):
    _global_mcp_json(monkeypatch, tmp_path / "absent.json")
    _discovered(monkeypatch, "beta")

    assert cards._mcp_global_entry("beta") == (True, None)
    assert cards._mcp_global_entry("gamma") == (False, None)


@pytest.mark.parametrize("text", ["{not json", "[1, 2]", '{"mcpServers": ["alpha"]}'])
def test_an_unreadable_global_file_falls_back_to_the_discovered_servers(
    tmp_path, monkeypatch, text
):
    path = tmp_path / "mcp.json"
    path.write_text(text, encoding="utf-8")
    _global_mcp_json(monkeypatch, path)
    _discovered(monkeypatch, "alpha")

    assert cards._mcp_global_entry("alpha") == (True, None)


def test_an_ambiguous_server_key_falls_back_to_the_discovered_servers(tmp_path, monkeypatch):
    path = tmp_path / "mcp.json"
    path.write_text(json.dumps({"mcpServers": {"alpha": {"command": "x"}}}), encoding="utf-8")
    _global_mcp_json(monkeypatch, path)
    _discovered(monkeypatch)

    def ambiguous(servers: Any, name: str) -> str:
        raise ValueError(f"{name} names two keys")

    monkeypatch.setattr(mcp_handlers, "_config_key_for", ambiguous)

    assert cards._mcp_global_entry("alpha") == (False, None)


def test_an_mcp_json_saved_with_a_byte_order_mark_reads_as_the_same_file(tmp_path, monkeypatch):
    # PowerShell 5.1's Set-Content -Encoding UTF8 writes U+FEFF before the text.
    entry = {"command": "x", "disabled": True}
    text = json.dumps({"mcpServers": {"alpha": entry}})
    marked, plain = tmp_path / "marked.json", tmp_path / "plain.json"
    marked.write_text("\ufeff" + text, encoding="utf-8")
    plain.write_text(text, encoding="utf-8")
    _global_mcp_json(monkeypatch, marked)
    _discovered(monkeypatch, "alpha")
    monkeypatch.setattr(
        mcp_handlers,
        "_uninstall_scope_files",
        lambda: [("kiroGlobal", marked), ("kirocrew", plain)],
    )
    monkeypatch.setattr(cards, "_mcp_value_key", lambda: b"k" * 32)

    assert cards._mcp_global_entry("alpha") == (True, entry)
    scopes = cards._mcp_scopes("alpha")
    assert scopes["kiroGlobal"] == scopes["kirocrew"] != "unreadable"


def test_a_server_exists_when_any_scope_holds_its_spec(monkeypatch):
    specs = {"alpha": {"command": "x"}}
    monkeypatch.setattr(mcp_handlers, "_find_server_spec_anywhere", specs.get)

    assert cards._mcp_exists("alpha") is True
    assert cards._mcp_exists("beta") is False


def test_a_scope_file_that_is_not_utf8_is_unreadable_not_an_error(tmp_path, monkeypatch):
    # A hand-edited mcp.json saved in a legacy code page: the 0xe9 is a
    # latin-1 "é" that UTF-8 cannot decode.
    legacy, readable = tmp_path / "legacy.json", tmp_path / "readable.json"
    legacy.write_bytes(b'{"mcpServers": {"srv": {"command": "caf\xe9"}}}')
    readable.write_text(json.dumps({"mcpServers": {"srv": {"command": "x"}}}), encoding="utf-8")
    monkeypatch.setattr(
        mcp_handlers,
        "_uninstall_scope_files",
        lambda: [("kiroGlobal", legacy), ("kirocrew", readable)],
    )
    monkeypatch.setattr(cards, "_mcp_value_key", lambda: b"k" * 32)

    try:
        scopes = cards._mcp_scopes("srv")
    except UnicodeDecodeError as exc:
        pytest.fail(f"an undecodable scope raised instead of reading as unreadable: {exc}")

    assert scopes["kiroGlobal"] == "unreadable"
    assert scopes["kirocrew"] not in ("", "unreadable")


# ── the enabled bit a server-level mcp.toggle card reads ──


def _toggle_files(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    global_servers: dict[str, Any],
    store_servers: dict[str, Any],
) -> None:
    global_path, store_path = tmp_path / "global.json", tmp_path / "store.json"
    global_path.write_text(json.dumps({"mcpServers": global_servers}), encoding="utf-8")
    store_path.write_text(json.dumps({"mcpServers": store_servers}), encoding="utf-8")
    _global_mcp_json(monkeypatch, global_path)
    monkeypatch.setattr(mcp_handlers, "_KIROCREW_MCP_JSON", store_path)
    _discovered(monkeypatch, "ccms")


def _toggle_snapshot(*, enabled: bool = True, tool: str | None = None) -> dict[str, Any]:
    params: dict[str, Any] = {"enabled": enabled}
    if tool is None:
        params["name"] = "ccms"
    else:
        params["server"], params["tool"] = "ccms", tool
    return cards._sync_read_state(catalog.KIND_MCP_TOGGLE, params, [])


def test_a_store_only_disabled_server_reads_off(tmp_path, monkeypatch):
    _toggle_files(monkeypatch, tmp_path, {}, {"ccms": {"command": "bash", "disabled": True}})

    assert _toggle_snapshot() == {"exists": True, "enabled": False}


def test_a_store_mute_behind_an_enabled_global_entry_reads_off(tmp_path, monkeypatch):
    _toggle_files(
        monkeypatch,
        tmp_path,
        {"ccms": {"command": "bash"}},
        {"ccms": {"command": "bash", "disabled": True}},
    )

    assert _toggle_snapshot() == {"exists": True, "enabled": False}


def test_a_non_boolean_global_disabled_reads_off(tmp_path, monkeypatch):
    _toggle_files(monkeypatch, tmp_path, {"ccms": {"command": "bash", "disabled": None}}, {})

    assert _toggle_snapshot() == {"exists": True, "enabled": False}


def test_a_store_disabled_string_reads_off(tmp_path, monkeypatch):
    _toggle_files(monkeypatch, tmp_path, {}, {"ccms": {"command": "bash", "disabled": "false"}})

    assert _toggle_snapshot() == {"exists": True, "enabled": False}


def test_a_store_only_enabled_server_stays_on(tmp_path, monkeypatch):
    _toggle_files(monkeypatch, tmp_path, {}, {"ccms": {"command": "bash"}})

    assert _toggle_snapshot() == {"exists": True, "enabled": True}


def test_a_global_disabled_true_stays_off(tmp_path, monkeypatch):
    _toggle_files(monkeypatch, tmp_path, {"ccms": {"command": "bash", "disabled": True}}, {})

    assert _toggle_snapshot() == {"exists": True, "enabled": False}


def test_a_tool_toggle_ignores_store_disabled_tools(tmp_path, monkeypatch):
    _toggle_files(
        monkeypatch,
        tmp_path,
        {"ccms": {"command": "bash"}},
        {"ccms": {"command": "bash", "disabledTools": ["echo"]}},
    )

    assert _toggle_snapshot(enabled=False, tool="echo") == {"exists": True, "enabled": True}


def test_a_store_disable_reads_back_off(tmp_path, monkeypatch):
    _toggle_files(monkeypatch, tmp_path, {}, {"ccms": {"command": "bash"}})

    assert mcp_handlers._set_kirocrew_entry("ccms", enabled=False, existing_only=True) == "disabled"
    snap = _toggle_snapshot(enabled=False)
    assert snap == {"exists": True, "enabled": False}
    assert (
        cards.after_shows_the_write(
            catalog.KIND_MCP_TOGGLE, {"name": "ccms", "enabled": False}, snap, []
        )
        is True
    )


# ── the server names an MCP undo plan removes ──


def test_the_undo_names_are_every_named_change_in_the_undo_steps():
    rec = {
        "plan": {
            "undo": [
                {"body": {"changes": [{"name": "alpha"}, {"name": 7}, "beta"]}},
                {"body": {}},
                {},
                {"body": {"changes": [{"name": "gamma"}]}},
            ]
        }
    }

    assert cards._mcp_undo_names(rec) == ["alpha", "gamma"]
    assert cards._mcp_undo_names({}) == []
    assert cards._mcp_undo_names({"plan": None}) == []


# ── the registry facts an MCP install card displays ──


class _Registry:
    def __init__(self, provider: Any) -> None:
        self._provider = provider

    def get(self, name: str) -> Any:
        return self._provider if name == "hub" else None


class _Provider:
    def __init__(self, detail: Any, *, available: bool = True) -> None:
        self._detail = detail
        self._available = available

    def is_available(self) -> bool:
        return self._available

    async def fetch_detail(self, server_id: str) -> Any:
        return self._detail


def _registry(monkeypatch: pytest.MonkeyPatch, provider: Any) -> None:
    monkeypatch.setattr(mcp_discover, "_get_registry", lambda: _Registry(provider))


def _detail(spec: Any, **facts: Any) -> SimpleNamespace:
    return SimpleNamespace(install_plan=SimpleNamespace(spec=spec), **facts)


def test_an_install_detail_shows_the_command_and_its_arguments(monkeypatch):
    detail = _detail(
        {"command": "npx", "args": ["-y", "@scope/server", 3]},
        version="1.2.3",
        repo_url="https://example.com/" + "r" * 300,
    )
    _registry(monkeypatch, _Provider(detail))

    out = asyncio.run(cards._mcp_detail({"provider": "hub", "id": "scope/server"}))

    assert out["command"] == "npx -y @scope/server 3"
    assert out["version"] == "1.2.3"
    assert out["repo_url"] == ("https://example.com/" + "r" * 300)[:200]


def test_an_install_detail_shows_a_remote_server_by_its_url(monkeypatch):
    detail = _detail({"url": "https://mcp.example.com/sse", "command": "ignored"}, version="")
    _registry(monkeypatch, _Provider(detail))

    out = asyncio.run(cards._mcp_detail({"provider": "hub", "id": "remote"}))

    assert out == {"command": "https://mcp.example.com/sse"}


def test_an_install_detail_without_a_spec_shows_only_its_facts(monkeypatch):
    detail = SimpleNamespace(install_plan=None, version="2.0", repo_url=None)
    _registry(monkeypatch, _Provider(detail))

    assert asyncio.run(cards._mcp_detail({"provider": "hub", "id": "plain"})) == {"version": "2.0"}


@pytest.mark.parametrize("provider_name", ["hub", "other"])
def test_an_unreachable_registry_shows_nothing(monkeypatch, provider_name):
    _registry(monkeypatch, _Provider(_detail({"command": "x"}), available=False))

    out = asyncio.run(cards._mcp_detail({"provider": provider_name, "id": "x"}))

    assert out == {}


def test_a_registry_that_fails_to_load_shows_nothing(monkeypatch):
    def broken() -> Any:
        raise OSError("registry offline")

    monkeypatch.setattr(mcp_discover, "_get_registry", broken)

    assert asyncio.run(cards._mcp_detail({"provider": "hub", "id": "x"})) == {}


def test_a_server_the_registry_does_not_know_is_refused(monkeypatch):
    _registry(monkeypatch, _Provider(None))

    with pytest.raises(catalog.CardCatalogError) as caught:
        asyncio.run(cards._mcp_detail({"provider": "hub", "id": "missing"}))

    assert caught.value.code == "not_found"
    assert "missing" in caught.value.message


# ── a crewmate's label and a schedule's fields ──


def test_a_crewmate_is_labelled_by_its_display_name_else_its_key(monkeypatch):
    agents = {
        "ada": SimpleNamespace(display_name="  Ada Lovelace  "),
        "bob": SimpleNamespace(display_name="   "),
        "cy": SimpleNamespace(display_name=None),
    }
    monkeypatch.setattr(loader.KiroCrewConfig, "load", lambda: SimpleNamespace(agents=agents))

    assert cards._crewmate_label("ada") == "Ada Lovelace"
    assert cards._crewmate_label("bob") == "bob"
    assert cards._crewmate_label("cy") == "cy"
    assert cards._crewmate_label("zed") == "zed"


@pytest.mark.parametrize("display_name", ["", "   ", None])
def test_an_unnamed_first_crewmate_is_labelled_bot_not_its_key(monkeypatch, display_name):
    # The first crewmate's key is an internal id nobody chose, so it is the one
    # key a card must never show: every other surface reads the default label.
    agents = {ASSISTANT_MEMBER_NAME: SimpleNamespace(display_name=display_name)}
    monkeypatch.setattr(loader.KiroCrewConfig, "load", lambda: SimpleNamespace(agents=agents))

    assert cards._crewmate_label(ASSISTANT_MEMBER_NAME) == ASSISTANT_DEFAULT_DISPLAY_NAME


def test_a_named_first_crewmate_keeps_its_name_and_others_keep_their_key(monkeypatch):
    agents = {
        ASSISTANT_MEMBER_NAME: SimpleNamespace(display_name="Scout"),
        "ada": SimpleNamespace(display_name=""),
    }
    monkeypatch.setattr(loader.KiroCrewConfig, "load", lambda: SimpleNamespace(agents=agents))

    assert cards._crewmate_label(ASSISTANT_MEMBER_NAME) == "Scout"
    assert cards._crewmate_label("ada") == "ada"


def test_a_first_crewmate_missing_from_the_config_still_reads_bot(monkeypatch):
    monkeypatch.setattr(loader.KiroCrewConfig, "load", lambda: SimpleNamespace(agents={}))

    assert cards._crewmate_label(ASSISTANT_MEMBER_NAME) == ASSISTANT_DEFAULT_DISPLAY_NAME
    assert cards._crewmate_label("zed") == "zed"


def test_a_schedule_card_reads_the_fields_a_person_edits():
    job = SimpleNamespace(
        name="nightly",
        message="summarize",
        schedule=SimpleNamespace(cron_expr="0 3 * * *"),
        timezone=None,
    )

    assert cards._cron_job_fields(job) == {
        "name": "nightly",
        "message": "summarize",
        "cron_expr": "0 3 * * *",
        "timezone": "",
    }
    assert cards._cron_job_fields(SimpleNamespace()) == {
        "name": None,
        "message": None,
        "cron_expr": None,
        "timezone": "",
    }


def test_a_cron_expression_whose_next_run_cannot_be_computed_previews_none(monkeypatch):
    def never(job: Any) -> float:
        raise ValueError(f"{job.schedule.cron_expr} never runs")

    monkeypatch.setattr(schedule, "compute_next_run_ts", never)

    assert cards.next_run_at("0 0 31 2 *", "UTC") is None
