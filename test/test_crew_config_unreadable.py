"""A ``config.json`` that is there but cannot be read never becomes "no settings" in a spec.

Every raw reader of the crew's ``config.json`` is a row of :data:`READERS` with what it
does when the file cannot be read (``EACCES``, a folder on the way unsearchable, a
directory in its place):

* ``fails-closed``: the reader's answer is written into an agent spec, so it raises
  :class:`kiro_crew.agent.CrewConfigUnreadable` and nothing is written. Read as absent,
  the spec would lose the user's ``agent.kiro_hooks``, the scripts autoimported from
  ``agent.kiro_hooks_dir`` and the operator's OAuth clients.
* ``default``: the reader answers its documented default. Each such answer turns a
  feature off, shows nothing, or keeps a preference at its default; none of them is
  written into a spec or decides a permission.

Each row has a test that makes the file unreadable with a real ``chmod`` and checks the
answer, with a readable control. :func:`test_every_raw_config_reader_is_on_the_table`
fails when a new raw reader appears, or a row's reader is gone.
"""

from __future__ import annotations

import ast
import json
import os
import sys
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from unittest.mock import patch

import pytest
from agent_helpers import _pinned_kiro_cli_version  # noqa: F401
from hook_root_helpers import admitted_tmp_path_fixture, hook_plant_root_fixture  # noqa: F401
from mcp_merge_helpers import DEFAULT_MANAGED_MCPS as _DEFAULT_MANAGED_MCPS
from mcp_merge_helpers import bundled_defaults as _bundled_defaults

_REPO = Path(__file__).resolve().parents[1]

pytestmark = [
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes"),
    pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores modes"),
]

#: ``(module under src/kiro_crew, function)`` -> what it does with an unreadable file.
READERS = {
    ("agent_parts/spec_build.py", "build_agent_config"): "fails-closed",
    ("agent.py", "_refresh_dynamic_fields"): "fails-closed",
    (
        "agent_materialization/default_spec_commit.py",
        "_apply_operator_oauth_client",
    ): "fails-closed",
    ("agent.py", "resolved_kiro_hooks_dir"): "default",
    ("auth/bridge.py", "container_api_key_verdict"): "default",
    ("agent_materialization/kiro_hooks.py", "unsent_kiro_hook_rows"): "default",
    ("agent_materialization/managed_mcp.py", "_read_mcp_registry_mode"): "default",
    ("agent_materialization/mcp_aliases.py", "_connection_tool_aliases_enabled"): "default",
    ("agent_parts/spec_upgrades.py", "_global_agent_model"): "default",
    ("cli_commands_security.py", "_security"): "default",
    ("dashboard/state_parts/dashboard_services.py", "effective_max_background_turns"): "default",
    ("dashboard/handlers/tailnet_mobile.py", "_overlay_overrides"): "default",
    ("dashboard/handlers/knowledge_lifecycle.py", "_create_embedder"): "default",
    ("dashboard/handlers_channel.py", "_load_presets"): "default",
    ("dashboard/handlers/terminal_session.py", "_read_terminal_config"): "default",
    ("embeddings_settings.py", "_read_memory_config"): "default",
    ("knowledge/llm_pool.py", "_read_config"): "default",
    ("mcp_core.py", "_get_knowledge_search"): "default",
    ("mcp_gateway/pool.py", "_resolve_spill_threshold"): "default",
    ("mcp_gateway/read_limits.py", "config_read_buffer_limit"): "default",
    ("metrics/inventory_gauges.py", "read_voice_providers"): "default",
    ("resource_status.py", "_xdist_cap_config"): "default",
    ("sandbox_seals.py", "_configured_kiro_hooks_dirs"): "default",
    ("security/paths.py", "_configured_kiro_hooks_targets"): "default",
    ("slack/handler_runtime/commands.py", "_bang_voice"): "default",
    ("slack/handler_runtime/voice.py", "load_voice_reply_config"): "default",
    ("slack/handler_runtime/voice.py", "apply_voice_reply_change"): "default",
    ("slack/handler_runtime/voice.py", "_apply"): "default",
    ("whatsapp/transport_dispatch.py", "_speak_reply"): "default",
    ("windows_background_qos.py", "enabled_in_config"): "default",
}


def _raw_config_readers() -> set[tuple[str, str]]:
    """Every function in ``src`` reading ``config.json`` in a way that can read it as absent.

    That is ``_load_json`` of the crew's config path, and ``read_merged_config_files``
    without ``strict=True``. ``_load_crew_config``, the reader that raises, is the fix.
    """
    found: set[tuple[str, str]] = set()
    for path in sorted((_REPO / "src" / "kiro_crew").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        rel = path.relative_to(_REPO / "src" / "kiro_crew").as_posix()
        for function in ast.walk(tree):
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(function):
                if not isinstance(node, ast.Call):
                    continue
                name = ast.unparse(node.func).rsplit(".", 1)[-1]
                text = ast.unparse(node)
                if name == "_load_json" and "_mc_config_path" in text:
                    found.add((rel, function.name))
                if name == "read_merged_config_files" and not any(
                    k.arg == "strict" and ast.unparse(k.value) == "True" for k in node.keywords
                ):
                    found.add((rel, function.name))
    return found


@pytest.mark.xdist_group(name="tree_scan_crew_config_unreadable")
def test_every_raw_config_reader_is_on_the_table() -> None:
    found = _raw_config_readers()
    fails_closed = {key for key, kind in READERS.items() if kind == "fails-closed"}
    assert found - set(READERS) == set(), "add each new raw reader to READERS with its kind"
    assert set(READERS) - fails_closed - found == set(), "remove each row whose reader is gone"
    assert not found & fails_closed, "a fails-closed reader reads through a fallback again"


@contextmanager
def _unreadable(path: Path) -> Iterator[None]:
    path.chmod(0)
    try:
        yield
    finally:
        path.chmod(0o600)


def _write(path: Path, document: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


@contextmanager
def _agent_env(tmp_path: Path, document: dict) -> Iterator[Path]:
    """The ``kiro_crew.agent`` spec builders pointed at a throwaway config and agents tree."""
    cfg_dir = _bundled_defaults(tmp_path)
    kiro_dir = tmp_path / "kiro_agents"
    kiro_dir.mkdir(exist_ok=True)
    config = _write(tmp_path / "mc_config.json", document)
    home = tmp_path / "home"
    patches = [
        patch.multiple(
            "kiro_crew.agent",
            KIRO_AGENTS_DIR=kiro_dir,
            _BUNDLED_CFG_DIR=cfg_dir,
            _KIROCREW_BIN="/usr/bin/kirocrew",
            _MANAGED_MCP_SERVERS=_DEFAULT_MANAGED_MCPS,
            _KIRO_MCP_JSON=tmp_path / "fake_kiro_mcp.json",
            _CC_MCP_JSON=tmp_path / "fake_cc_mcp.json",
            _DEFAULT_KIRO_HOOKS_DIR=home / ".kiro" / "hooks",
        ),
        patch("kiro_crew.agent._user_dir", lambda: tmp_path / "kirocrew_home"),
        patch("kiro_crew.agent._prompt_path", return_value=cfg_dir / "prompt.md"),
        patch("kiro_crew.agent._shipped_defaults", return_value=cfg_dir / "defaults.json"),
        patch("kiro_crew.agent._project_dir", return_value=None),
        patch("kiro_crew.agent._aim_skill_paths", return_value=[]),
        patch("kiro_crew.agent.shutil.which", side_effect=lambda c, **kw: c),
        patch("kiro_crew.agent._mc_config_path", return_value=config),
    ]
    with ExitStack() as stack:
        for each in patches:
            stack.enter_context(each)
        yield config


def _guard(tmp_path: Path) -> Path:
    guard = tmp_path / "bin" / "explicit-guard.sh"
    guard.parent.mkdir(parents=True, exist_ok=True)
    guard.write_text("#!/bin/sh\nexit 2\n", encoding="utf-8")
    guard.chmod(0o700)
    return guard


def _hook_commands(spec: dict) -> list[str]:
    return [
        str(entry.get("command"))
        for entries in (spec.get("hooks") or {}).values()
        if isinstance(entries, list)
        for entry in entries
        if isinstance(entry, dict)
    ]


def test_a_spec_build_fails_rather_than_dropping_the_users_hooks(tmp_path: Path) -> None:
    import kiro_crew.agent as agent_mod

    guard = _guard(tmp_path)
    document = {"agent": {"kiro_hooks": {"preToolUse": [{"command": str(guard)}]}}}
    with _agent_env(tmp_path, document) as config:
        assert str(guard) in _hook_commands(agent_mod.build_agent_config())
        with _unreadable(config), pytest.raises(agent_mod.CrewConfigUnreadable):
            agent_mod.build_agent_config()


def test_a_spec_refresh_fails_rather_than_dropping_the_users_hooks(tmp_path: Path) -> None:
    import kiro_crew.agent as agent_mod

    guard = _guard(tmp_path)
    document = {"agent": {"kiro_hooks": {"preToolUse": [{"command": str(guard)}]}}}
    with _agent_env(tmp_path, document) as config:
        refreshed = {"name": "kirocrew", "prompt": "p", "mcpServers": {}, "hooks": {}}
        agent_mod._refresh_dynamic_fields(refreshed)
        assert str(guard) in _hook_commands(refreshed)
        with _unreadable(config), pytest.raises(agent_mod.CrewConfigUnreadable):
            agent_mod._refresh_dynamic_fields(
                {"name": "kirocrew", "prompt": "p", "mcpServers": {}, "hooks": {}}
            )


def test_a_rebuild_under_an_unreadable_config_keeps_the_hooks_and_narrows_the_grants(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held_flag
) -> None:
    """The kept specs keep the user's hooks and still go through a tightened ceiling.

    That is ``kirocrew.json`` and every service spec whose installer fails without the
    config (here ``kirocrew-research.json``).

    Mutation pin: letting ``CrewConfigUnreadable`` escape ``rebuild_agent_config`` before
    the sibling pass (or skipping the in-place re-filter of the kept spec) leaves the
    withheld grant on disk.
    """
    from agent_helpers import _run_install

    from kiro_crew.platform import governance

    cfg_dir = _bundled_defaults(tmp_path)
    guard = _guard(tmp_path)
    config = _write(
        tmp_path / "empty_mc_config.json",
        {
            "agent": {
                "kiro_hooks_autoimport": False,
                "kiro_hooks": {"preToolUse": [{"command": str(guard)}]},
            }
        },
    )
    spec = _run_install(tmp_path, cfg_dir)
    kept = json.loads(spec.read_text(encoding="utf-8"))
    assert str(guard) in _hook_commands(kept)
    # A grant an earlier, looser ceiling left on the spec.
    kept["allowedTools"].append("@kirocrew-core/learn_list")
    spec.write_text(json.dumps(kept), encoding="utf-8")
    # The same grant on a service spec whose installer derives from a fresh build.
    research = spec.parent / "kirocrew-research.json"
    sibling = json.loads(research.read_text(encoding="utf-8"))
    sibling["allowedTools"].append("@kirocrew-core/learn_list")
    research.write_text(json.dumps(sibling), encoding="utf-8")
    still_allowed = [ref for ref in kept["allowedTools"] if not ref.startswith("@kirocrew-core")]
    assert still_allowed

    def _ceiling(ref: str) -> bool:
        return not ref.startswith("@kirocrew-core")

    monkeypatch.setattr(held_flag, "_may_auto_approve", _ceiling)
    monkeypatch.setattr(governance, "may_skip_gate_now", _ceiling)
    # The dashboard-author install, derived from a fresh build, fails too, and that
    # fails the rebuild after the other passes ran, so the ceiling stays pending.
    with _unreadable(config), pytest.raises(held_flag.CrewConfigUnreadable):
        _run_install(tmp_path, cfg_dir)

    after = json.loads(spec.read_text(encoding="utf-8"))
    assert "@kirocrew-core/learn_list" not in after["allowedTools"]
    assert all(ref in after["allowedTools"] for ref in still_allowed)
    assert str(guard) in _hook_commands(after)
    sibling_after = json.loads(research.read_text(encoding="utf-8"))
    assert "@kirocrew-core/learn_list" not in sibling_after["allowedTools"]
    assert held_flag._main_spec_unreadable is True


@pytest.mark.parametrize("readable", [True, False], ids=["control", "config-unreadable"])
def test_a_fork_refresh_under_an_unreadable_config_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, readable: bool
) -> None:
    import kiro_crew.agent as agent_mod
    from kiro_crew import agent_state
    from kiro_crew.agent_materialization import fork_refresh
    from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig

    guard = _guard(tmp_path)
    document = {"agent": {"kiro_hooks": {"preToolUse": [{"command": str(guard)}]}}}
    with _agent_env(tmp_path, document) as config:
        spec = tmp_path / "kiro_agents" / "my-crew.json"
        spec.write_text(
            json.dumps({"name": "my-crew", "prompt": "p", "mcpServers": {}, "hooks": {}}),
            encoding="utf-8",
        )
        before = spec.read_bytes()
        agent_state.set_fork_info("my-crew", forked_from="kirocrew", private_to="my-crew")
        crew = KiroCrewConfig()
        crew.agents = {"my-crew": KiroCrewAgentConfig(kiro_agent="my-crew")}
        crew.save()
        if readable:
            agent_mod._refresh_forked_templates(gated_off=frozenset())
        else:
            with _unreadable(config):
                agent_mod._refresh_forked_templates(gated_off=frozenset())
        failed = set(fork_refresh._fork_refresh_failed)
    if readable:
        assert "my-crew" not in failed
        assert str(guard) in spec.read_text(encoding="utf-8")
    else:
        assert "my-crew" in failed
        assert spec.read_bytes() == before


def test_an_oauth_client_is_not_resolved_from_an_unreadable_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import kiro_crew.agent as agent_mod
    from kiro_crew.agent_materialization import default_spec_commit
    from kiro_crew.connections import crew_oauth, oauth_clients

    resolved: list[dict] = []
    provider = {"slug": "acme"}
    monkeypatch.setattr(oauth_clients, "keeps_user_client", lambda _name: False)
    monkeypatch.setattr(oauth_clients, "provider_for_server", lambda _n, _e: provider)
    monkeypatch.setattr(crew_oauth, "strips_spec_secret", lambda _slug: False)
    monkeypatch.setattr("kiro_crew.connections.get_provider", lambda _name: None)

    def resolve(_provider: dict, *, config: dict, vault: object) -> None:
        resolved.append(config)
        return None

    monkeypatch.setattr(oauth_clients, "resolve_oauth_client", resolve)
    with _agent_env(tmp_path, {"connections": {"acme": {}}}) as config:
        default_spec_commit._apply_operator_oauth_client("acme", {"url": "x"}, managed=True)
        assert resolved == [{"connections": {"acme": {}}}]
        with _unreadable(config), pytest.raises(agent_mod.CrewConfigUnreadable):
            default_spec_commit._apply_operator_oauth_client("acme", {"url": "x"}, managed=True)
    assert len(resolved) == 1


def test_the_turns_hooks_folder_reads_as_the_default_from_an_unreadable_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import kiro_crew.agent as agent_mod

    home = (tmp_path / "home").resolve()
    (home / "my" / "hooks").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    with _agent_env(tmp_path, {"agent": {"kiro_hooks_dir": "~/my/hooks"}}) as config:
        monkeypatch.setattr(agent_mod, "_DEFAULT_KIRO_HOOKS_DIR", home / ".kiro" / "hooks")
        assert agent_mod.resolved_kiro_hooks_dir() == home / "my" / "hooks"
        with _unreadable(config):
            assert agent_mod.resolved_kiro_hooks_dir() == home / ".kiro" / "hooks"


def test_the_hooks_pages_unsent_rows_are_empty_from_an_unreadable_config(
    tmp_path: Path,
) -> None:
    from kiro_crew.agent_materialization import kiro_hooks

    with _agent_env(tmp_path, {"agent": {"kiro_hooks": []}}) as config:
        assert kiro_hooks.unsent_kiro_hook_rows() == []
        with _unreadable(config):
            assert kiro_hooks.unsent_kiro_hook_rows() == []


def test_the_registry_mode_fallback_is_off_from_an_unreadable_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.agent_materialization import managed_mcp
    from kiro_crew.config import loader

    def broken() -> object:
        raise RuntimeError("the effective config could not be loaded")

    monkeypatch.setattr(loader.KiroCrewConfig, "load", staticmethod(broken))
    with _agent_env(tmp_path, {"agent": {"mcp_registry_mode": True}}) as config:
        assert managed_mcp._mcp_registry_mode() is True
        with _unreadable(config):
            assert managed_mcp._mcp_registry_mode() is False


def test_the_tool_alias_gate_is_off_from_an_unreadable_config(tmp_path: Path) -> None:
    from kiro_crew.agent_materialization import mcp_aliases

    with _agent_env(tmp_path, {"connections": {"tool_aliases": True}}) as config:
        assert mcp_aliases._connection_tool_aliases_enabled() is True
        with _unreadable(config):
            assert mcp_aliases._connection_tool_aliases_enabled() is False


def test_no_model_ownership_is_claimed_from_an_unreadable_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import agent_state
    from kiro_crew.agent_parts import spec_upgrades

    claimed: list[str] = []
    monkeypatch.setattr(agent_state, "claim_model_managed_if_unset", claimed.append)
    with _agent_env(tmp_path, {"agent": {"model": "model-a"}}) as config:
        spec_upgrades._claim_propagated_model({"model": "model-a"}, "kirocrew")
        assert claimed == ["kirocrew"]
        with _unreadable(config):
            spec_upgrades._claim_propagated_model({"model": "model-a"}, "kirocrew")
    assert claimed == ["kirocrew"]


def _crew_config(document: dict) -> Path:
    from kiro_crew.config import config_path

    return _write(config_path(), document)


def test_the_terminal_settings_read_as_none_from_an_unreadable_config() -> None:
    from kiro_crew.dashboard.handlers import terminal_session

    config = _crew_config({"dashboard": {"terminal": {"enabled": False}}})
    assert terminal_session._read_terminal_config() == {"enabled": False}
    with _unreadable(config):
        assert terminal_session._read_terminal_config() == {}


def test_windows_background_qos_is_off_from_an_unreadable_config() -> None:
    from kiro_crew import windows_background_qos

    config = _crew_config({"agent": {"windows_background_qos": True}})
    assert windows_background_qos.enabled_in_config() is True
    with _unreadable(config):
        assert windows_background_qos.enabled_in_config() is False


def test_the_memory_settings_read_as_none_from_an_unreadable_config() -> None:
    from kiro_crew import embeddings_settings

    config = _crew_config({"memory": {"embedding_idle_evict_secs": 7}})
    assert embeddings_settings._read_memory_config() == {"embedding_idle_evict_secs": 7}
    with _unreadable(config):
        assert embeddings_settings._read_memory_config() == {}


def test_the_knowledge_pool_settings_read_as_none_from_an_unreadable_config() -> None:
    from kiro_crew.knowledge import llm_pool

    config = _crew_config({"knowledge": {"marker": 1}})
    assert llm_pool._read_config()["knowledge"] == {"marker": 1}
    with _unreadable(config):
        assert llm_pool._read_config() == {}


def test_the_knowledge_embedders_take_the_built_in_budget_from_an_unreadable_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew import mcp_core
    from kiro_crew.config import config_dir
    from kiro_crew.dashboard.handlers import knowledge_lifecycle
    from kiro_crew.knowledge.embedder import InProcessEmbedder

    def budgets() -> tuple[int, int]:
        db_path = config_dir() / "workspace" / "knowledge" / "knowledge.db"
        db_path.parent.mkdir(parents=True, exist_ok=True)
        store, search = mcp_core._get_knowledge_search(db_path, config_dir() / "config.json")
        store.close()
        return knowledge_lifecycle._create_embedder(None).content_budget, search.content_budget

    monkeypatch.setattr(mcp_core, "_KNOWLEDGE_CACHE", None)
    config = _crew_config({"knowledge": {"embed_content_budget": 1234}})
    assert budgets() == (1234, 1234)
    # The cached search pair is not reset in between: the mode change alone rebuilds it.
    with _unreadable(config):
        assert budgets() == (InProcessEmbedder().content_budget,) * 2
    assert budgets() == (1234, 1234)


def test_the_container_key_switch_reads_off_from_an_unreadable_config() -> None:
    from kiro_crew.auth.bridge import container_api_key_verdict

    config = _crew_config({"agent": {"kas_api_key_sign_in": True}})
    assert container_api_key_verdict({}) == "nokey on base"
    with _unreadable(config):
        assert container_api_key_verdict({}) == "nokey off unreadable"


def test_the_container_key_verdict_raises_on_an_unreadable_env_file() -> None:
    from kiro_crew.auth.bridge import container_api_key_verdict
    from kiro_crew.config.loader_credentials import env_path

    env_file = env_path()
    env_file.parent.mkdir(parents=True, exist_ok=True)
    env_file.write_text("KIRO_API_KEY=test-key\n", encoding="utf-8")
    assert container_api_key_verdict({}).startswith("key ")
    with _unreadable(env_file):
        with pytest.raises(OSError):
            container_api_key_verdict({})
        assert container_api_key_verdict({"KIRO_API_KEY": "k"}).startswith("key ")
    env_file.unlink()
    assert container_api_key_verdict({}).startswith("nokey ")


def test_the_overlay_rows_are_empty_from_an_unreadable_config() -> None:
    from kiro_crew.config import config_local_path
    from kiro_crew.dashboard.handlers import tailnet_mobile

    config = _crew_config({"a": {"b": 2}})
    _write(config_local_path(), {"a": {"b": 1}})
    assert tailnet_mobile._overlay_overrides(["a.b"]) == [
        {"field": "a.b", "local": 1, "applies": 2}
    ]
    with _unreadable(config):
        assert tailnet_mobile._overlay_overrides(["a.b"]) == []


def test_the_import_reads_an_unreadable_overlay_as_absent(tmp_path: Path) -> None:
    """The onboarding import's overlay check: unreadable, it shadows nothing, as on load."""
    from kiro_crew import onboarding_apply

    overlay = _write(tmp_path / "config.local.json", {"timezone": "Europe/Berlin"})
    assert onboarding_apply._overlay_document(tmp_path) == {"timezone": "Europe/Berlin"}
    with _unreadable(overlay):
        assert onboarding_apply._overlay_document(tmp_path) == {}


def test_the_channel_presets_are_the_built_ins_from_an_unreadable_config() -> None:
    from kiro_crew.dashboard import handlers_channel

    presets = [{"id": "team", "label": "Team", "agents": [{"role": "lead"}]}]
    config = _crew_config({"channel_presets": presets})
    assert handlers_channel._load_presets() == presets
    with _unreadable(config):
        assert handlers_channel._load_presets() == handlers_channel._DEFAULT_PRESETS


def test_the_shared_merged_reader_reads_an_unreadable_file_as_absent_unless_strict() -> None:
    """The reader every ``read_merged_config_files`` row goes through.

    The rows with no test of their own (the security CLI listing, the voice-provider
    gauge, the Slack ``!voice`` command and voice settings, the WhatsApp spoken reply)
    take its answer as "nothing configured" and keep their defaults; none is written
    into a spec or decides a permission. ``strict=True`` raises instead.
    """
    from kiro_crew.config import config_local_path, config_path
    from kiro_crew.config.loader_locations import read_merged_config_files

    config = _crew_config({"voice_reply": {"enabled": True}})
    _write(config_local_path(), {"voice_reply": {"provider": "polly"}})
    with _unreadable(config):
        assert read_merged_config_files(config_path(), config_local_path()) == {
            "voice_reply": {"provider": "polly"}
        }
        with pytest.raises(PermissionError):
            read_merged_config_files(config_path(), strict=True)


_WITHHELD = "@kirocrew-core/learn_list"
_OPERATOR_DENY = {"capability": "shell", "effect": "deny"}


def _withhold_core_grants(monkeypatch: pytest.MonkeyPatch) -> None:
    """A ceiling that withholds every ``@kirocrew-core`` grant, with KAS blocks written."""
    import kiro_crew.agent as agent_mod
    from kiro_crew.agent_materialization import auto_approve
    from kiro_crew.platform import governance

    def _ceiling(ref: str) -> bool:
        return not ref.startswith("@kirocrew-core")

    monkeypatch.setattr(agent_mod, "_may_auto_approve", _ceiling)
    monkeypatch.setattr(governance, "may_skip_gate_now", _ceiling)
    monkeypatch.setattr(auto_approve, "_spec_permissions_accepted", lambda: True)


def test_the_kept_research_spec_keeps_the_operators_deny_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its installer writes it with ``kas_policy="inherit_narrowing"``, and so does the re-filter.

    Mutation pin: deriving the block from the filtered grants alone, as for a spec
    Kiro Crew generates, drops the deny, so KAS asks where the operator forbade.
    """
    import kiro_crew.agent as agent_mod

    _withhold_core_grants(monkeypatch)
    with _agent_env(tmp_path, {}):
        research = _write(
            tmp_path / "kiro_agents" / "kirocrew-research.json",
            {
                "name": "kirocrew-research",
                "prompt": "p",
                "tools": ["fs_read"],
                "allowedTools": ["fs_read", _WITHHELD],
                "permissions": {"rules": [_OPERATOR_DENY]},
            },
        )
        assert agent_mod._refilter_kept_owned_specs() is True

    after = json.loads(research.read_text(encoding="utf-8"))
    assert after["allowedTools"] == ["fs_read"]
    assert after["permissions"]["rules"][0] == _OPERATOR_DENY


@pytest.mark.parametrize("filename", ["kirocrew-mate-conductor.json", "kirocrew-mate-worker.json"])
def test_a_kept_user_level_mate_copy_is_not_rewritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, filename: str
) -> None:
    """A mate spec in the agents directory is an operator's kept copy, never re-filtered.

    Mutation pin: re-filtering it derives its ``permissions`` block from the filtered
    grants, which erases the operator's ``deny`` rule in a file no installer writes.
    """
    import kiro_crew.agent as agent_mod

    _withhold_core_grants(monkeypatch)
    with _agent_env(tmp_path, {}):
        path = _write(
            tmp_path / "kiro_agents" / filename,
            {
                "name": filename.removesuffix(".json"),
                "description": "my own mate",
                "prompt": "p",
                "tools": ["fs_read"],
                "allowedTools": ["fs_read", _WITHHELD],
                "permissions": {"rules": [_OPERATOR_DENY]},
            },
        )
        before = path.read_bytes()
        assert agent_mod._refilter_kept_owned_specs() is True

    assert path.read_bytes() == before


@pytest.mark.parametrize("managed", [True, False], ids=["managed", "user-file"])
def test_the_kept_dashboard_author_spec_stays_its_installers_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, managed: bool
) -> None:
    """The managed spec is re-filtered with its ownership digest; a user's file is not touched.

    Mutation pin: writing the managed spec without ``begin_managed_write`` and
    ``finalize_managed_write`` leaves bytes the recorded digest does not reproduce,
    so its installer refuses it as foreign on every later rebuild.
    """
    import kiro_crew.agent as agent_mod
    from kiro_crew import agent_state
    from kiro_crew.agent_materialization import worker_agent

    _withhold_core_grants(monkeypatch)
    spec = {
        "name": "kirocrew-dashboard-author",
        "prompt": "p",
        "tools": ["fs_read"],
        "allowedTools": ["fs_read", _WITHHELD],
    }
    with _agent_env(tmp_path, {}):
        path = _write(tmp_path / "kiro_agents" / "kirocrew-dashboard-author.json", spec)
        before = path.read_bytes()
        if managed:
            agent_state.set_managed_digest(
                worker_agent._MANAGED_OWNED_NAME,
                worker_agent.dashboard_author_ownership_digest(spec),
            )
        assert agent_mod._refilter_kept_owned_specs() is True
        after = json.loads(path.read_text(encoding="utf-8"))
        confirmed = worker_agent._is_confirmed_managed_dashboard_author(after)

    if managed:
        assert after["allowedTools"] == ["fs_read"]
        assert confirmed
    else:
        assert path.read_bytes() == before
        assert not confirmed
