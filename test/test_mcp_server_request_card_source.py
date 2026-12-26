"""A ``change`` card for a server outside the Kiro Crew store names where it lives.

The card writes only the Kiro Crew store, so a server declared anywhere else is
refused; the refusal names the file (or the app) that holds the entry, since the
MCP page has no edit for such a row. The reason codes stay ``not_editable`` and
``not_found``. The fixtures and request helpers are the main card suite's
(``test_mcp_server_request_card.py``).
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_mcp_server_request_card import (  # noqa: F401 -- ``env_fixture`` is ``env``
    ENTRY,
    _ask,
    _run,
    _write_store,
    env_fixture,
)

from kiro_crew.dashboard.change_cards import CardStore
from kiro_crew.dashboard.handlers import mcp as mcp_mod

KIRO_CLI = "kiro-cli's settings/mcp.json"
#: Values the refusal must never carry: the entry's command, an arg and an env value.
ENTRY_VALUES = ("npx", "@acme/weather-mcp", "Paris")


def _servers(path: Path, servers: dict | str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = servers if isinstance(servers, str) else json.dumps({"mcpServers": servers})
    path.write_text(text, encoding="utf-8")


def _change(tmp_path: Path, env) -> tuple[int, dict]:
    async def go(c):
        return await _ask(
            c, {"action": "change", "server": "weather", "entry": {**ENTRY, "args": ["new"]}}
        )

    return _run(CardStore(tmp_path / "c.json"), env, go)


@pytest.mark.parametrize(
    "plant, code, names",
    [
        ("cli", "not_editable", KIRO_CLI),
        ("cli_commented", "not_editable", f"{KIRO_CLI} in the Kiro home folder could not be read"),
        ("app", "not_editable", "installed app"),
        (
            "app_cli_unreadable",
            "not_editable",
            f"{KIRO_CLI} in the Kiro home folder could not be read",
        ),
        ("cli_unreadable", "not_found", f"{KIRO_CLI} in the Kiro home folder could not be read"),
        ("unknown", "not_found", "was found"),
        ("store_unreadable_cli", "not_editable", "Kiro Crew's own mcp.json, the only file"),
        ("cli_placeholder", "not_found", f"{KIRO_CLI} in the Kiro home folder has an entry"),
        ("app_cli_stub", "not_editable", "may hold only its tool or switch settings"),
        ("cli_registry", "not_found", f"{KIRO_CLI} in the Kiro home folder has an entry"),
    ],
)
def test_a_change_outside_the_store_names_where_the_entry_lives(env, tmp_path, plant, code, names):
    cli = tmp_path / "kiro.mcp.json"
    if plant == "cli":
        _servers(cli, {"weather": ENTRY})
    elif plant == "cli_commented":
        # kiro-cli reads its file as JSONC; the scope reader reads plain JSON.
        _servers(cli, "// added by hand\n" + json.dumps({"mcpServers": {"weather": ENTRY}}))
    elif plant == "cli_placeholder":
        # A tool-off record alone: no launch line anywhere.
        _servers(cli, {"weather": {"disabledTools": ["forecast"]}})
    elif plant == "cli_registry":
        # A pointer to an administrator's registry: listed, with no launch line here.
        _servers(cli, {"weather": {"type": "registry"}})
    elif plant == "cli_unreadable":
        _servers(cli, "{")
    elif plant == "store_unreadable_cli":
        _servers(env["path"], "{")
        _servers(cli, {"weather": ENTRY})
    elif plant.startswith("app"):
        # The rendered agent spec alone: an app's or Kiro Crew's own server.
        _servers(tmp_path / "agents" / "kirocrew.json", {"weather": ENTRY})
        if plant == "app_cli_unreadable":
            _servers(cli, "{")
        elif plant == "app_cli_stub":
            # One tool of the app's server turned off on the MCP page.
            _servers(cli, {"weather": {"disabledTools": ["forecast"]}})
    status, out = _change(tmp_path, env)
    assert status in (400, 404, 409), out
    assert out["code"] == code
    message = out["error"]
    assert names in message, message
    assert "MCP page" not in message
    if plant in ("app_cli_unreadable", "app_cli_stub"):
        assert "installed app or Kiro Crew's own agent setup" in message, message
    if plant == "unknown":
        assert message == "no MCP server 'weather' was found", message
    if plant in ("cli_placeholder", "cli_registry"):
        # A file holds an entry, so the server is never said to be missing.
        assert "no MCP server" not in message and "registry" in message, message
    if plant == "store_unreadable_cli":
        # A store that cannot be read is never said to lack the server.
        assert KIRO_CLI in message and "is not in Kiro Crew's own store" not in message
    assert not [v for v in ENTRY_VALUES if v in message], message


def test_a_store_server_also_in_kiro_clis_file_still_gets_its_card(env, tmp_path):
    _write_store(env, {"weather": dict(ENTRY)})
    _servers(tmp_path / "kiro.mcp.json", {"weather": ENTRY})
    status, card = _change(tmp_path, env)
    assert status == 200, card


def test_an_editions_provider_file_is_named(env, tmp_path, monkeypatch):
    path = tmp_path / "provider.json"
    _servers(path, {"weather": ENTRY})
    scope = SimpleNamespace(id="cc", label="Claude", global_json=path, agent_mcp_file=None)
    monkeypatch.setattr(mcp_mod, "_extra_mcp_scopes", lambda: [scope])
    status, out = _change(tmp_path, env)
    assert out["code"] == "not_editable", out
    assert "another tool's MCP settings file" in out["error"]


def test_every_file_that_declares_the_server_is_named_once():
    from kiro_crew.change_card_mcp_server import _not_editable_reason

    snapshot = {"exists": True, "scopes": {"kiroGlobal": "d1", "ccGlobal": "d2", "xGlobal": "d3"}}
    message = _not_editable_reason("weather", snapshot)
    assert message.count(KIRO_CLI) == 1
    assert message.count("another tool's MCP settings file") == 1
