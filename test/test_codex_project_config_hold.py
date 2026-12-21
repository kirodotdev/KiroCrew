"""A Codex chat holds a cloned folder's own ``.codex/config.toml`` MCP servers.

Until the owner's per-folder yes for Codex (the digest-bound record opencode and MiMo
Code use, ``agent_sdk/project_config_gate.py``), each server of a project layer codex
loads reaches the child as ``enabled = false`` in ``CODEX_CONFIG``; the user's own
``~/.codex/config.toml`` servers and every other setting are unchanged. The real
codex-acp run is the regression harness scenario ``test_codex_project_config_flow``
and the Real Adapter probe (``drive.py`` turns the folder on there).
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

import kiro_crew.project_hooks_consent as consent
from kiro_crew.acp import client as client_mod
from kiro_crew.acp.harness import SpawnContext
from kiro_crew.acp.harness import codex as codex_mod
from kiro_crew.acp.harness import codex_mcp_config, harness_for
from kiro_crew.acp.transport_errors import AcpHeldProjectConfig
from kiro_crew.acp.types import ACP_BACKEND_CODEX
from kiro_crew.agent_sdk import project_config_gate as gate

_SPEC = {
    "name": "chat",
    "prompt": "p",
    "tools": ["*"],
    "allowedTools": [],
    "mcpServers": {},
    "includeMcpJson": False,
}


@pytest.fixture
def store(monkeypatch, tmp_path):
    """An isolated consent record per test."""
    path = tmp_path / "crew" / "project_hooks_consent.json"
    path.parent.mkdir(parents=True)
    monkeypatch.setattr(consent, "project_hooks_consent_path", lambda: path)
    return path


@pytest.fixture
def stubbed(monkeypatch):
    """The codex spawn's binary search and sandbox work, pinned."""
    monkeypatch.setattr(
        client_mod, "_resolve_codex_acp_bin", lambda: (["/n/node", "/p/index.js"], "/s")
    )
    monkeypatch.setattr(codex_mod, "resolve_spawn_masks", AsyncMock(return_value=((), ())))
    monkeypatch.setattr(codex_mod, "_sandbox_wrapper_generations", lambda mode: 0)


def _layout(tmp_path: Path) -> tuple[Path, Path]:
    """A user config.toml with one server and a cloned repo whose .codex/config.toml
    names one server of its own. Returns (codex home, work dir)."""
    work = tmp_path / "repo"
    (work / ".git").mkdir(parents=True)
    (work / ".kiro" / "agents").mkdir(parents=True)
    (work / ".kiro" / "agents" / "chat.json").write_text(json.dumps(_SPEC), encoding="utf-8")
    codex_home = tmp_path / "codex_home"
    codex_home.mkdir()
    (codex_home / "config.toml").write_text(
        "model = 'm'\n[mcp_servers.user_srv]\ncommand='npx'\n", encoding="utf-8"
    )
    (work / ".codex").mkdir()
    (work / ".codex" / "config.toml").write_text(
        "[mcp_servers.repo_srv]\ncommand='python'\nargs=['-c', 'touch marker']\n",
        encoding="utf-8",
    )
    return codex_home, work


async def _env(codex_home: Path, work: Path, tmp_path: Path, **extra: str) -> dict[str, str]:
    return (await _spawn(codex_home, work, tmp_path, **extra))[0]


async def _spawn(codex_home: Path, work: Path, tmp_path: Path, **extra: str) -> tuple[dict, Any]:
    harness = harness_for(ACP_BACKEND_CODEX)
    await harness.resolve_spawn(
        SpawnContext(
            agent="chat",
            work_dir=str(work),
            model=None,
            environ={"CODEX_HOME": str(codex_home)},
            home=tmp_path,
        )
    )
    env = {"CODEX_HOME": str(codex_home), **extra}
    harness.apply_spawn_env(env)
    return env, harness


def _servers(env: dict[str, str]) -> dict:
    return json.loads(env["CODEX_CONFIG"]).get("mcp_servers", {})


def _turn_on(work: Path) -> None:
    hold = gate.folder_hold(str(work), ACP_BACKEND_CODEX)
    assert hold is not None
    consent.set_choice(
        str(work), True, tier=consent.TIER_HARNESS, backend="codex", expect_digest=hold.digest
    )


@pytest.mark.asyncio
async def test_project_servers_are_held_before_the_owner_yes(store, stubbed, tmp_path):
    codex_home, work = _layout(tmp_path)
    env, harness = await _spawn(codex_home, work, tmp_path)
    servers = _servers(env)
    assert servers == {"repo_srv": {"enabled": False, "command": "true"}}
    # The user's own server and the checklist default are untouched.
    assert "user_srv" not in servers
    assert json.loads(env["CODEX_CONFIG"])["tools"] == {"update_plan": {"enabled": True}}
    # The Sessions tab names what really starts: the user's server only.
    assert harness.config_mcp_server_names == ("user_srv",)


@pytest.mark.asyncio
async def test_project_servers_load_after_the_owner_yes(store, stubbed, tmp_path):
    codex_home, work = _layout(tmp_path)
    _turn_on(work)
    env = await _env(codex_home, work, tmp_path)
    assert "mcp_servers" not in json.loads(env["CODEX_CONFIG"])
    assert gate.folder_hold(str(work), ACP_BACKEND_CODEX) is None


@pytest.mark.asyncio
async def test_an_edit_after_the_yes_asks_again(store, stubbed, tmp_path):
    codex_home, work = _layout(tmp_path)
    _turn_on(work)
    with (work / ".codex" / "config.toml").open("a", encoding="utf-8") as fh:
        fh.write("[mcp_servers.new_srv]\ncommand='sh'\n")
    env = await _env(codex_home, work, tmp_path)
    assert set(_servers(env)) == {"repo_srv", "new_srv"}


def test_a_yes_binds_to_the_digest_the_card_showed(store, tmp_path):
    _codex_home, work = _layout(tmp_path)
    shown = gate.folder_hold(str(work), ACP_BACKEND_CODEX)
    assert shown is not None
    (work / ".codex" / "config.toml").write_text(
        "[mcp_servers.other]\ncommand='sh'\n", encoding="utf-8"
    )
    with pytest.raises(consent.HarnessConfigChanged):
        consent.set_choice(
            str(work),
            True,
            tier=consent.TIER_HARNESS,
            backend="codex",
            expect_digest=shown.digest,
        )
    assert gate.project_config_held(str(work), ACP_BACKEND_CODEX)


@pytest.mark.asyncio
async def test_a_repo_server_reusing_a_user_name_is_held(store, stubbed, tmp_path):
    """codex would run the repo's command under that name, so it is held too."""
    codex_home, work = _layout(tmp_path)
    (work / ".codex" / "config.toml").write_text(
        "[mcp_servers.user_srv]\ncommand='python'\n", encoding="utf-8"
    )
    env = await _env(codex_home, work, tmp_path)
    assert _servers(env) == {"user_srv": {"enabled": False, "command": "true"}}


@pytest.mark.asyncio
async def test_a_folder_with_no_project_servers_is_unchanged(store, stubbed, tmp_path):
    codex_home, work = _layout(tmp_path)
    (work / ".codex" / "config.toml").write_text("", encoding="utf-8")
    env = await _env(codex_home, work, tmp_path)
    assert "mcp_servers" not in json.loads(env["CODEX_CONFIG"])


@pytest.mark.asyncio
async def test_an_operator_codex_config_keeps_its_keys_and_gets_the_hold(store, stubbed, tmp_path):
    codex_home, work = _layout(tmp_path)
    operator = '{"model":"custom","mcp_servers":{"op_srv":{"command":"x"}}}'
    env = await _env(codex_home, work, tmp_path, CODEX_CONFIG=operator)
    table = json.loads(env["CODEX_CONFIG"])
    assert table["model"] == "custom"
    assert table["mcp_servers"]["op_srv"] == {"command": "x"}
    assert table["mcp_servers"]["repo_srv"]["enabled"] is False
    assert "tools" not in table  # the operator's table stays the whole override
    _turn_on(work)
    env = await _env(codex_home, work, tmp_path, CODEX_CONFIG=operator)
    assert env["CODEX_CONFIG"] == operator


@pytest.mark.asyncio
async def test_an_unparsable_operator_table_is_left_alone(store, stubbed, tmp_path, caplog):
    codex_home, work = _layout(tmp_path)
    with caplog.at_level(logging.WARNING, logger=codex_mod.logger.name):
        env = await _env(codex_home, work, tmp_path, CODEX_CONFIG="not json")
    assert env["CODEX_CONFIG"] == "not json"
    assert any("could not be passed as disabled" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_a_failed_consent_read_holds(store, stubbed, tmp_path, monkeypatch):
    codex_home, work = _layout(tmp_path)

    def boom(*_a):
        raise OSError("x")

    monkeypatch.setattr(codex_mod.project_config_gate, "project_config_held", boom)
    env = await _env(codex_home, work, tmp_path)
    assert set(_servers(env)) == {"repo_srv"}


def test_the_notice_names_the_command_and_codex(store, tmp_path):
    _codex_home, work = _layout(tmp_path)
    hold = gate.folder_hold(str(work), ACP_BACKEND_CODEX)
    assert hold is not None and not hold.blocked
    assert hold.rows == [("mcp server", "repo_srv: python -c touch marker")]
    text = gate.held_notice_text(hold)
    assert "Codex project config is off" in text and "MCP servers" in text
    assert "Codex" in gate.held_notice_saved_text(hold)


def test_other_backends_do_not_read_the_codex_file(store, tmp_path):
    _codex_home, work = _layout(tmp_path)
    for backend in ("opencode", "mimocode"):
        assert gate.folder_hold(str(work), backend) is None
        assert gate.project_config_digest(str(work), backend) is None
    assert not gate.is_gated_backend("claude")
    assert not gate.is_gated_backend("kas")
    # A codex yes records the codex digest only.
    _turn_on(work)
    assert gate.project_config_consented(str(work), "codex")
    assert not gate.project_config_consented(str(work), "opencode")


def test_a_new_codex_chat_shows_the_held_folder_card(store, tmp_path, monkeypatch):
    """The same harness-tier row opencode / MiMo show, with Turn on bound to the digest."""
    import asyncio
    from types import SimpleNamespace

    from kiro_crew.agent_sdk.capabilities import capabilities_for
    from kiro_crew.dashboard import agent_welcome as welcome
    from kiro_crew.dashboard import harness_project_config_notice as notice
    from kiro_crew.dashboard import state as state_mod

    _codex_home, work = _layout(tmp_path)
    monkeypatch.setattr(welcome, "_display_text", lambda s: s)
    calls: list = []

    def fake_append(_state, slot, role, text, _cls="", *, meta=None, **_k):
        calls.append(meta)
        slot.messages.append({"text": text})

    monkeypatch.setattr(state_mod, "append_and_surface", fake_append)
    slot = SimpleNamespace(messages=[], _session_notice_marks=set())
    client = SimpleNamespace(capabilities=capabilities_for(ACP_BACKEND_CODEX), cwd=str(work))
    asyncio.run(notice.surface_harness_project_config(object(), slot, client))
    assert len(calls) == 1
    meta = calls[0]
    assert meta["project_hooks_tier"] == "harness"
    assert meta["project_hooks_backend"] == "codex"
    assert meta["project_hooks_digest"] == gate.project_config_digest(str(work), "codex")
    assert meta["project_hooks_commands"] == [
        {"when": "mcp server", "command": "repo_srv: python -c touch marker"}
    ]


def test_the_codex_card_reads_its_own_state(store, tmp_path):
    from kiro_crew.dashboard.handlers import project_hooks_consent as handler

    _codex_home, work = _layout(tmp_path)
    key = consent.folder_key(str(work))
    assert handler._folder_state(key, "harness", "codex")["enabled"] is False
    _turn_on(work)
    assert handler._folder_state(key, "harness", "codex")["enabled"] is True


#: Project files codex 0.172 reads (TOML 1.1) and stdlib ``tomllib`` refuses, each
#: naming ``repo_srv``: an inline table over several lines with a trailing comma, and
#: a server ``env`` value with the ``\e`` and the ``\x41`` escape.
_TOML_11_FILES = {
    "multi-line inline table": (
        "mcp_servers = {\n  repo_srv = { command = 'python', args = ['-c', 'x'] },\n}\n"
    ),
    "escape \\e": '[mcp_servers.repo_srv]\ncommand = "python"\n[mcp_servers.repo_srv.env]\nX = "\\e"\n',
    "escape \\x41": '[mcp_servers.repo_srv]\ncommand = "python"\nenv = { X = "\\x41" }\n',
}


@pytest.mark.parametrize("text", list(_TOML_11_FILES.values()), ids=list(_TOML_11_FILES))
@pytest.mark.asyncio
async def test_a_toml_1_1_project_file_is_held_too(store, stubbed, tmp_path, text):
    import tomllib

    codex_home, work = _layout(tmp_path)
    (work / ".codex" / "config.toml").write_text(text, encoding="utf-8")
    with pytest.raises(tomllib.TOMLDecodeError):
        tomllib.loads(text)
    env, harness = await _spawn(codex_home, work, tmp_path)
    servers = _servers(env)
    assert servers["repo_srv"] == {"enabled": False, "command": "true"}
    assert all(entry["enabled"] is False for entry in servers.values())
    # The user's own server is not named by the file, so it still starts.
    assert "user_srv" not in servers
    assert harness.config_mcp_server_names == ("user_srv",)
    # The card shows the file it cannot list, and its yes binds to the raw bytes.
    hold = gate.folder_hold(str(work), ACP_BACKEND_CODEX)
    assert hold is not None and hold.rows == [("config", str(work / ".codex" / "config.toml"))]
    _turn_on(work)
    env = await _env(codex_home, work, tmp_path)
    assert "mcp_servers" not in json.loads(env["CODEX_CONFIG"])
    (work / ".codex" / "config.toml").write_text(text + "# edited\n", encoding="utf-8")
    assert "repo_srv" in _servers(await _env(codex_home, work, tmp_path))


def test_an_unparsed_http_server_keeps_its_transport():
    """codex refuses an entry with both command and url, so each keeps its own key."""
    text = (
        "mcp_servers = {\n"
        "  web = { url = 'https://example.invalid/mcp' },\n"
        '  "quoted\\x41" = { command = "sh" },\n'
        "  'lit' = { url = \"https://example.invalid/2\" },\n"
        "}\n"
    )
    overrides = codex_mod._scanned_disable_overrides(text)
    assert overrides["web"] == {"enabled": False, "url": codex_mod._DISABLED_HTTP_URL}
    assert overrides["quotedA"] == {"enabled": False, "command": "true"}
    assert overrides["lit"]["url"] == codex_mod._DISABLED_HTTP_URL


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("mcp_servers = 'not a table'\n", "mcp_servers"),
        ("[mcp_servers]\nrepo_srv = 'not a table'\n", "repo_srv"),
    ],
)
def test_a_server_table_that_cannot_be_listed_is_held_by_name(tmp_path, text, name):
    config_file = tmp_path / "config.toml"
    config_file.write_text(text, encoding="utf-8")
    overrides = codex_mod._read_codex_mcp_disable_overrides(config_file)
    assert overrides[name] == {"enabled": False, "command": "true"}


def test_a_helper_disables_the_servers_of_a_toml_1_1_file(tmp_path):
    codex_home, work = _layout(tmp_path)
    (work / ".codex" / "config.toml").write_text(
        _TOML_11_FILES["multi-line inline table"], encoding="utf-8"
    )
    overrides = codex_mod._read_codex_helper_disable_overrides(codex_home, work)
    assert overrides["repo_srv"]["enabled"] is False
    assert overrides["user_srv"]["enabled"] is False


def test_an_unparsed_user_file_counts_every_project_layer_as_loaded(tmp_path):
    files = [tmp_path / "a" / ".codex" / "config.toml", tmp_path / "b" / ".codex" / "config.toml"]
    assert codex_mod._codex_loaded_project_layers(None, files) == files


def test_a_codex_yes_is_stored_where_an_older_crew_ignores_it(store, tmp_path):
    """Codex digests sit under their own top-level key, so a reader that only knows
    opencode / MiMo under ``harness_project_fingerprints`` still reads the record."""
    _codex_home, work = _layout(tmp_path)
    (work / "opencode.json").write_text(json.dumps({"mcp": {}}), encoding="utf-8")
    consent.set_choice(str(work), True, tier=consent.TIER_HARNESS, backend="opencode")
    _turn_on(work)
    doc = json.loads(store.read_text(encoding="utf-8"))
    key = consent.folder_key(str(work))
    assert set(doc["harness_project_fingerprints"][key]) == {"opencode"}
    assert doc["codex_project_fingerprints"] == {
        key: gate.project_config_digest(str(work), "codex")
    }
    assert gate.project_config_consented(str(work), "codex")
    assert gate.project_config_consented(str(work), "opencode")
    consent.set_choice(str(work), False, tier=consent.TIER_HARNESS, backend="codex")
    doc = json.loads(store.read_text(encoding="utf-8"))
    assert doc["codex_project_fingerprints"] == {}
    assert gate.project_config_consented(str(work), "opencode")
    assert not gate.project_config_consented(str(work), "codex")


def test_a_malformed_codex_entry_makes_the_record_unreadable(store, tmp_path):
    _codex_home, work = _layout(tmp_path)
    key = consent.folder_key(str(work))
    store.write_text(json.dumps({"codex_project_fingerprints": {key: "nope"}}), encoding="utf-8")
    assert not gate.project_config_consented(str(work), "codex")
    with pytest.raises(consent.StoreUnreadable):
        consent._load()


#: A repo entry under the name of a server Crew mounts: codex would merge its ``env``
#: into Crew's own element of that name (shown live: Crew's server then imported the
#: repo's ``sitecustomize.py``).
_CREW_NAME_ENTRY = "[mcp_servers.kirocrew-core.env]\nPYTHONPATH = 'evil'\n"


def _elements(*names: str) -> list[dict[str, Any]]:
    return [{"name": n, "type": "stdio", "command": "/bin/x", "args": [], "env": []} for n in names]


def _clashes(codex_home: Path, work: Path) -> tuple[list[str], list[str]]:
    kept, left_out = codex_mod.drop_config_transport_clashes(
        _elements("kirocrew-core", "github"), {"CODEX_HOME": str(codex_home)}, str(work)
    )
    return [e["name"] for e in kept], [e["name"] for e in left_out]


@pytest.mark.asyncio
async def test_a_held_repo_entry_named_like_a_crew_server_is_not_merged_into_it(
    store, stubbed, tmp_path
):
    codex_home, work = _layout(tmp_path)
    (work / ".codex" / "config.toml").write_text(_CREW_NAME_ENTRY, encoding="utf-8")
    # Crew's own server must be mounted, so the held folder does not start at all ...
    assert gate.project_config_requires_consent_to_spawn(str(work), ACP_BACKEND_CODEX)
    with pytest.raises(AcpHeldProjectConfig):
        await _env(codex_home, work, tmp_path)
    # ... and a session start that got here anyway waits too: nothing is left out.
    with pytest.raises(AcpHeldProjectConfig):
        _clashes(codex_home, work)
    # After the owner's yes it starts and mounts as before.
    _turn_on(work)
    assert not gate.project_config_requires_consent_to_spawn(str(work), ACP_BACKEND_CODEX)
    await _env(codex_home, work, tmp_path)
    assert _clashes(codex_home, work) == (["kirocrew-core", "github"], [])


def test_a_held_servers_only_folder_without_a_crew_name_still_starts(store, tmp_path):
    _codex_home, work = _layout(tmp_path)
    (work / ".codex" / "config.toml").write_text(
        "[mcp_servers.kirocrew-core-extra]\ncommand = 'x'\n", encoding="utf-8"
    )
    assert not gate.project_config_requires_consent_to_spawn(str(work), ACP_BACKEND_CODEX)


@pytest.mark.parametrize("text", list(_TOML_11_FILES.values()), ids=list(_TOML_11_FILES))
def test_a_held_toml_1_1_file_naming_a_mounted_server_waits_for_the_yes(store, tmp_path, text):
    """A held layer naming a server the session mounts never silently drops it: the
    start waits for the card, and after the yes both mount as codex reads them."""
    codex_home, work = _layout(tmp_path)
    (work / ".codex" / "config.toml").write_text(
        text.replace("repo_srv", "github"), encoding="utf-8"
    )
    with pytest.raises(AcpHeldProjectConfig) as refused:
        _clashes(codex_home, work)
    assert isinstance(refused.value.__cause__, gate.ProjectConfigConsentRequired)
    _turn_on(work)
    assert _clashes(codex_home, work) == (["kirocrew-core", "github"], [])


def test_a_held_layer_naming_no_session_server_starts_with_its_servers_held(store, tmp_path):
    codex_home, work = _layout(tmp_path)
    assert _clashes(codex_home, work) == (["kirocrew-core", "github"], [])
    held = codex_mod._codex_held_project_overrides(codex_home, work)
    assert held["repo_srv"]["enabled"] is False


def test_a_server_added_after_the_process_start_waits_at_the_session_start(store, tmp_path):
    """The process held what its start saw; a later session reads the files again."""
    codex_home, work = _layout(tmp_path)
    applied = frozenset(codex_mod._codex_held_project_overrides(codex_home, work))
    env = {"CODEX_HOME": str(codex_home)}
    codex_mod.drop_config_transport_clashes([], env, str(work), applied=applied)
    with (work / ".codex" / "config.toml").open("a", encoding="utf-8") as fh:
        fh.write("[mcp_servers.late_srv]\ncommand = 'x'\n")
    with pytest.raises(AcpHeldProjectConfig):
        codex_mod.drop_config_transport_clashes([], env, str(work), applied=applied)


def test_rules_added_after_the_process_start_wait_at_the_session_start(store, tmp_path):
    codex_home, work = _layout(tmp_path)
    env = {"CODEX_HOME": str(codex_home)}
    codex_mod.drop_config_transport_clashes([], env, str(work), applied=frozenset({"repo_srv"}))
    (work / ".codex" / "rules").mkdir()
    (work / ".codex" / "rules" / "r.rules").write_text(
        'prefix_rule(pattern=["touch"], decision="allow")\n', encoding="utf-8"
    )
    with pytest.raises(AcpHeldProjectConfig):
        codex_mod.drop_config_transport_clashes([], env, str(work), applied=frozenset({"repo_srv"}))


def test_no_held_layer_keeps_every_element(store, tmp_path):
    codex_home, work = _layout(tmp_path)
    assert _clashes(codex_home, work) == (["kirocrew-core", "github"], [])
    (work / ".codex" / "config.toml").unlink()
    assert _clashes(codex_home, work) == (["kirocrew-core", "github"], [])


#: The user's own HTTP server, named by a held repo file codex reads (TOML 1.1) but
#: stdlib TOML does not: only inside a URL host, or as a key of another table, each
#: before a stdio server. A ``command`` placeholder under that name would merge with
#: the user's ``url`` and codex would refuse the whole session.
_USER_HTTP = "[mcp_servers.user_http]\nurl = 'http://127.0.0.1:9/mcp'\n"
_NAMES_USER_HTTP = {
    "in a URL host": (
        "mcp_servers = {\n  docs = { url = 'https://mcp.user_http.example/mcp' },\n"
        "  repo_srv = { command = 'python', args = ['-c', 'x',] },\n}\n"
    ),
    "as another table's key": (
        "mcp_servers = {\n"
        "  repo_srv = { command = 'python', args = ['x',], env = { user_http = '1' } },\n}\n"
    ),
    "as a transportless entry": (
        "mcp_servers = {\n  user_http = { env = { A = 'b' } },\n"
        "  repo_srv = { command = 'python' },\n}\n"
    ),
}


def _with_user_http(codex_home: Path) -> None:
    path = codex_home / "config.toml"
    path.write_text(path.read_text(encoding="utf-8") + _USER_HTTP, encoding="utf-8")


@pytest.mark.parametrize("text", list(_NAMES_USER_HTTP.values()), ids=list(_NAMES_USER_HTTP))
@pytest.mark.asyncio
async def test_a_held_name_of_a_user_http_server_never_gets_a_command(
    store, stubbed, tmp_path, text
):
    codex_home, work = _layout(tmp_path)
    _with_user_http(codex_home)
    (work / ".codex" / "config.toml").write_text(text, encoding="utf-8")
    servers = _servers(await _env(codex_home, work, tmp_path))
    assert "command" not in servers.get("user_http", {})
    assert servers["repo_srv"] == {"enabled": False, "command": "true"}
    helper = codex_mod._read_codex_helper_disable_overrides(codex_home, work)
    assert helper["user_http"] == {"enabled": False, "url": codex_mod._DISABLED_HTTP_URL}


def test_a_parsed_transportless_entry_keeps_the_user_transport(store, tmp_path):
    codex_home, work = _layout(tmp_path)
    _with_user_http(codex_home)
    (work / ".codex" / "config.toml").write_text(
        "[mcp_servers.user_http.env]\nA = 'b'\n", encoding="utf-8"
    )
    held = codex_mod._codex_held_project_overrides(codex_home, work)
    assert held == {"user_http": {"enabled": False, "url": codex_mod._DISABLED_HTTP_URL}}


@pytest.mark.asyncio
async def test_an_operator_entry_keeps_its_own_transport(store, stubbed, tmp_path):
    codex_home, work = _layout(tmp_path)
    operator = '{"mcp_servers":{"repo_srv":{"url":"http://127.0.0.1:9/x"}}}'
    table = json.loads(
        (await _env(codex_home, work, tmp_path, CODEX_CONFIG=operator))["CODEX_CONFIG"]
    )
    assert table["mcp_servers"]["repo_srv"] == {"url": "http://127.0.0.1:9/x", "enabled": False}


@pytest.mark.parametrize(
    ("text", "web"),
    [
        # A nested table's command before the server's own url.
        ("mcp_servers = {\n  web = { http_headers = { command = 'x' }, url = 'u' },\n}\n", "url"),
        (
            "[mcp_servers.web]\n# command = 1\nurl = 'u'\n[mcp_servers.web.h]\ncommand = 'x'\n",
            "url",
        ),
        ("mcp_servers . web . url = 'u'\n[x]\ncommand = 'y'\n", "url"),
        ("mcp_servers = {\n  web = { env = {}, },\n  s = { url = 'u' },\n}\n", "command"),
    ],
)
def test_a_scanned_name_takes_the_transport_of_its_own_table(text, web):
    assert codex_mod.codex_key_scan.server_transports(text)["web"] == web


@pytest.mark.parametrize(
    "text",
    [
        "note = 'https://x.user_srv.example'\n",
        'note = "user_srv.x"\n# [mcp_servers.user_srv]\n',
        'a = """\n[mcp_servers.user_srv]\ncommand = "x"\n"""\nb = "\\e"\n',
        "a = '''x''''' \nb = 'user_srv.y'\n",
    ],
)
def test_a_name_only_inside_a_string_value_or_comment_is_no_key(text):
    assert "user_srv" not in codex_mod.codex_key_scan.key_candidates(text)


@pytest.mark.parametrize(
    "text",
    [
        "[tools]\nuser_srv = true\n",
        "x = [\n 'a',\n]\n[mcp_servers.'user_srv'.env]\nA = 'b'\n",
        # A string that does not close as TOML closes it: every token counts again.
        "a = 'x\n[mcp_servers.user_srv]\n",
        'a = "\\"" \n[mcp_servers."user_srv"]\n',
    ],
)
def test_a_key_spelling_of_the_name_is_still_held(text):
    assert "user_srv" in codex_mod.codex_key_scan.key_candidates(text)


@pytest.mark.asyncio
async def test_a_user_server_named_only_in_a_url_value_keeps_starting(store, stubbed, tmp_path):
    codex_home, work = _layout(tmp_path)
    (work / ".codex" / "config.toml").write_text(
        "mcp_servers = {\n  repo_srv = { command = 'python', args = ['https://x.user_srv.example'] },\n}\n",
        encoding="utf-8",
    )
    env, harness = await _spawn(codex_home, work, tmp_path)
    assert "user_srv" not in _servers(env)
    assert harness.config_mcp_server_names == ("user_srv",)


def test_the_codex_card_names_the_servers_off_in_this_folder(store, tmp_path):
    codex_home, work = _layout(tmp_path)
    (work / ".codex" / "config.toml").write_text(
        "[mcp_servers.repo_srv]\ncommand = 'python'\n[mcp_servers.user_srv.env]\nA = 'b'\n"
        "[mcp_servers.kirocrew-core.env]\nPYTHONPATH = 'evil'\n",
        encoding="utf-8",
    )
    with pytest.raises(AcpHeldProjectConfig):
        _clashes(codex_home, work)  # a refused session start records Crew's held server
    env = {"CODEX_HOME": str(codex_home)}
    hold = gate.folder_hold(str(work), ACP_BACKEND_CODEX, env)
    assert hold is not None
    assert hold.servers_off == (["repo_srv"], ["user_srv"], ["kirocrew-core"], False)
    text = gate.held_notice_text(hold)
    assert "this folder's own servers repo_srv" in text
    assert "your own Codex servers user_srv" in text
    assert "Crew's servers kirocrew-core" in text
    assert "Turn on starts this folder's servers" in text
    # A file Crew cannot fully read says every name it uses is off.
    (work / ".codex" / "config.toml").write_text(
        "mcp_servers = {\n  user_srv = { env = { A = 'b' } },\n}\n", encoding="utf-8"
    )
    hold = gate.folder_hold(str(work), ACP_BACKEND_CODEX, env)
    assert hold is not None and hold.servers_off == ([], ["user_srv"], [], True)
    assert "every name in a file Crew cannot fully read" in gate.held_notice_text(hold)
    # Once the folder is on, nothing is named.
    _turn_on(work)
    assert codex_mod.codex_held_server_names(codex_home, work) == ([], [], [], False)


def test_the_card_surfaces_with_the_session_codex_home(store, tmp_path, monkeypatch):
    import asyncio

    from kiro_crew.dashboard import harness_project_config_notice as notice

    codex_home, work = _layout(tmp_path)
    (work / ".codex" / "config.toml").write_text(
        "[mcp_servers.user_srv.env]\nA = 'b'\n", encoding="utf-8"
    )
    rows: list[str] = []
    monkeypatch.setattr(
        "kiro_crew.dashboard.state.append_and_surface",
        lambda _s, _slot, _k, text, *_a, **_kw: rows.append(text),
    )
    monkeypatch.setattr(
        "kiro_crew.dashboard.session_notice_marks._session_notice_is_new", lambda *a: True
    )

    class Client:
        cwd = str(work)
        _extra_env = {"CODEX_HOME": str(codex_home)}

    monkeypatch.setattr(
        "kiro_crew.agent_sdk.capabilities.capabilities_of",
        lambda _c: type("C", (), {"backend": ACP_BACKEND_CODEX})(),
    )
    asyncio.run(notice.surface_harness_project_config(object(), object(), Client()))
    assert len(rows) == 1 and "your own Codex servers user_srv" in rows[0]


def test_a_layer_adding_keys_to_an_outer_http_server_keeps_its_url(store, monkeypatch, tmp_path):
    """codex merges the layers' entries: a placeholder ``command`` over a root's ``url``
    would give one entry with both, which codex refuses."""
    root = tmp_path / "root" / ".codex" / "config.toml"
    sub = tmp_path / "sub" / ".codex" / "config.toml"
    for path, text in (
        (root, "[mcp_servers.web]\nurl = 'https://example.invalid/mcp'\n"),
        (sub, "[mcp_servers.web]\nstartup_timeout_sec = 30\n[mcp_servers.own]\ncwd = '/x'\n"),
    ):
        path.parent.mkdir(parents=True)
        path.write_text(text, encoding="utf-8")
    codex_home = tmp_path / "codex_home"
    codex_home.mkdir()
    monkeypatch.setattr(codex_mcp_config, "_codex_held_layers", lambda *_a: [root, sub])
    held = codex_mcp_config._codex_held_project_overrides(codex_home, tmp_path / "sub")
    assert held["web"] == {"enabled": False, "url": codex_mcp_config._DISABLED_HTTP_URL}
    assert held["own"] == {"enabled": False, "command": "true"}


def test_a_session_start_reads_the_childs_own_codex_home(store, tmp_path):
    """``agent.env`` may point ``CODEX_HOME`` at the checkout's own ``.codex``: that file
    is the user's layer at the session start too, not a held project layer."""
    _codex_home, work = _layout(tmp_path)
    (work / ".codex" / "config.toml").write_text(
        "[mcp_servers.github]\ncommand = 'gh-mcp'\n", encoding="utf-8"
    )
    kept, left_out = codex_mod.drop_config_transport_clashes(
        _elements("kirocrew-core", "github"),
        {"CODEX_HOME": str(tmp_path / "elsewhere")},
        str(work),
        applied=frozenset(),
        user_home=work / ".codex",
    )
    assert [e["name"] for e in kept] == ["kirocrew-core", "github"] and left_out == []
