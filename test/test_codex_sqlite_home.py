"""Each codex runtime gets its own SQLite home.

Every ``codex app-server`` opens the same SQLite files by default and they lock
each other out: Codex Desktop plus a Crew runtime fail new sessions with
``database is locked``. The harness names the need (``SpawnPlan.private_state_env``)
and the runtime points the variable at a per-process directory no other process is
handed. Two seams, asserted separately: what the harness asks for, and what the
runtime does with the ask.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import tomllib
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from windows_sim import read_sharing_violation

from kiro_crew import agent as agent_mod
from kiro_crew import agent_scratch
from kiro_crew import atomic_write as aw
from kiro_crew import platform_compat
from kiro_crew import sandbox as sandbox_mod
from kiro_crew.acp import client as client_mod
from kiro_crew.acp import runtime as runtime_mod
from kiro_crew.acp.codex_sqlite import seed_private_state
from kiro_crew.acp.harness import SpawnContext
from kiro_crew.acp.harness import codex as codex_mod
from kiro_crew.acp.harness import harness_for
from kiro_crew.acp.harness.base import SpawnPlan
from kiro_crew.acp.harness.codex import _read_codex_mcp_disable_overrides
from kiro_crew.acp.types import ACP_BACKEND_CODEX, ACP_BACKEND_KIRO
from kiro_crew.mate_worker import MATE_CONDUCTOR_AGENT, MATE_WORKER_AGENT
from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS
from kiro_crew.template_mcp_additions import INSTALLER_MERGED_TEMPLATES

SQLITE_HOME = "CODEX_SQLITE_HOME"


def _ctx(tmp_path: Path, environ: dict[str, str] | None = None) -> SpawnContext:
    return SpawnContext(
        agent="a", work_dir=str(tmp_path), model=None, environ=environ or {}, home=tmp_path
    )


@pytest.fixture
def codex_spawn_stubbed(monkeypatch):
    """The codex spawn's disk and sandbox work, pinned so only the plan is exercised."""
    monkeypatch.setattr(
        client_mod, "_resolve_codex_acp_bin", lambda: (["/n/node", "/p/index.js"], "/s")
    )
    monkeypatch.setattr(codex_mod, "resolve_spawn_masks", AsyncMock(return_value=((), ())))
    monkeypatch.setattr(codex_mod, "_sandbox_wrapper_generations", lambda mode: 0)


@pytest.fixture
def kiro_spawn_stubbed(monkeypatch):
    """The kiro spawn's binary search and pre-spawn gates, all answering "go"."""

    async def _bin(*, environ, home):
        return "/pinned/kiro-cli"

    monkeypatch.setattr(client_mod, "_resolve_kiro_bin_for_spawn", _bin)
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda agent: None)
    monkeypatch.setattr(agent_mod, "require_fork_governance", lambda agent, work_dir: None)
    monkeypatch.setattr(
        sandbox_mod, "delegated_workspace_exposes_sealed_target", lambda work_dir: ""
    )


# ── The harness names the need ──


@pytest.mark.asyncio
async def test_codex_asks_for_a_private_sqlite_home(codex_spawn_stubbed, tmp_path):
    plan = await harness_for(ACP_BACKEND_CODEX).resolve_spawn(_ctx(tmp_path))
    assert plan.private_state_env == SQLITE_HOME
    assert plan.private_state_seed is seed_private_state


@pytest.mark.asyncio
async def test_codex_leaves_an_operator_set_sqlite_home_alone(codex_spawn_stubbed, tmp_path):
    """The operator chose that location; the variable reaches the child as set."""
    ctx = _ctx(tmp_path, environ={SQLITE_HOME: "/operator/sqlite"})
    plan = await harness_for(ACP_BACKEND_CODEX).resolve_spawn(ctx)
    assert plan.private_state_env is None


@pytest.mark.asyncio
async def test_kiro_asks_for_no_private_state(kiro_spawn_stubbed, tmp_path):
    """kiro-cli tolerates concurrent processes: the Kiro path gains nothing (H13)."""
    plan = await harness_for(ACP_BACKEND_KIRO).resolve_spawn(
        dataclasses.replace(_ctx(tmp_path), model="m")
    )
    assert plan.private_state_env is None
    assert plan.private_state_seed is None


# ── The runtime answers it with a directory of its own ──


def test_the_variable_points_at_the_scratch_dir(tmp_path):
    env: dict[str, str] = {"PATH": "/bin"}
    runtime_mod._point_private_state_at_scratch(env, SQLITE_HOME, tmp_path / "scratch")
    assert env[SQLITE_HOME] == str(tmp_path / "scratch")
    assert env["PATH"] == "/bin"


def test_a_value_already_in_the_env_is_kept(tmp_path):
    """An operator's or an ``extra_env`` value names a location they chose."""
    env = {SQLITE_HOME: "/operator/sqlite"}
    runtime_mod._point_private_state_at_scratch(env, SQLITE_HOME, tmp_path / "scratch")
    assert env[SQLITE_HOME] == "/operator/sqlite"


def test_an_empty_value_is_not_a_choice(tmp_path):
    env = {SQLITE_HOME: ""}
    runtime_mod._point_private_state_at_scratch(env, SQLITE_HOME, tmp_path / "scratch")
    assert env[SQLITE_HOME] == str(tmp_path / "scratch")


def test_a_host_that_asks_for_nothing_gets_nothing(tmp_path):
    env: dict[str, str] = {}
    runtime_mod._point_private_state_at_scratch(env, None, tmp_path / "scratch")
    assert env == {}


def test_no_scratch_sets_nothing_and_warns_once(caplog):
    """No directory to offer: the child gets the host's shared default, said once."""
    env: dict[str, str] = {}
    with caplog.at_level(logging.WARNING, logger=runtime_mod.logger.name):
        runtime_mod._point_private_state_at_scratch(env, SQLITE_HOME, None)
    assert SQLITE_HOME not in env
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert SQLITE_HOME in warnings[0].getMessage()


@pytest.mark.asyncio
async def test_the_sqlite_home_is_not_the_session_trees_work_dir(
    codex_spawn_stubbed, tmp_path, monkeypatch
):
    """Every process spawned for this runtime's sessions mounts its work directory
    writable, so the databases sit in a window this codex process alone is handed."""
    from test_subagent_shared_scratch import TestSpawnersMountTheTreeWindow

    monkeypatch.delenv(SQLITE_HOME, raising=False)  # a host value would be the operator's
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(agent_scratch, "config_dir", lambda: home)
    seeded: list[Path] = []
    monkeypatch.setattr(codex_mod, "seed_private_state", lambda env, path: seeded.append(path))
    wrapped, stop = TestSpawnersMountTheTreeWindow._install_capture(
        monkeypatch, runtime_mod, tmp_path, "create_subprocess_limited"
    )
    runtime = runtime_mod.AcpRuntime(work_dir=tmp_path / "workspace", acp_backend=ACP_BACKEND_CODEX)
    with pytest.raises(stop):
        await runtime.spawn()

    sqlite_home = Path(wrapped["spawn_kwargs"]["env"][SQLITE_HOME])  # type: ignore[index]
    assert sqlite_home.parent == home / "scratch"
    assert str(sqlite_home) in wrapped["kwargs"]["extra_private_dirs"]  # type: ignore[index]
    assert seeded == [sqlite_home]
    assert runtime.work_scratch_dir is not None
    assert sqlite_home != runtime.work_scratch_dir


# ── The runtime lets the host seed that directory first ──


def _seeding_plan(calls: list, env_var: str | None = SQLITE_HOME) -> SpawnPlan:
    return SpawnPlan(
        argv=["codex"],
        private_state_env=env_var,
        private_state_seed=lambda env, scratch: calls.append((dict(env), scratch)),
    )


def test_the_seed_runs_with_the_env_and_scratch(tmp_path):
    calls: list = []
    env = {"CODEX_HOME": "/h"}
    runtime_mod._seed_private_state(env, _seeding_plan(calls), tmp_path)
    assert calls == [({"CODEX_HOME": "/h"}, tmp_path)]


@pytest.mark.parametrize(
    "env, env_var, has_scratch",
    [
        ({SQLITE_HOME: "/operator/sqlite"}, SQLITE_HOME, True),
        ({}, None, True),
        ({}, SQLITE_HOME, False),
    ],
    ids=["operator-location", "no-private-state", "no-scratch"],
)
def test_the_seed_is_skipped(tmp_path, env, env_var, has_scratch):
    calls: list = []
    scratch = tmp_path if has_scratch else None
    runtime_mod._seed_private_state(env, _seeding_plan(calls, env_var), scratch)
    assert calls == []


def test_a_plan_without_a_seed_is_a_no_op(tmp_path):
    plan = SpawnPlan(argv=["codex"], private_state_env=SQLITE_HOME)
    runtime_mod._seed_private_state({}, plan, tmp_path)


# ── Background sessions: per-server MCP disable via CODEX_CONFIG ──

_BACKGROUND = "kirocrew-lite"  # session.BACKGROUND_AGENT


def _bg_ctx(tmp_path: Path, environ: dict[str, str] | None = None) -> SpawnContext:
    return SpawnContext(
        agent=_BACKGROUND, work_dir=str(tmp_path), model=None, environ=environ or {}, home=tmp_path
    )


# ── _read_codex_mcp_disable_overrides ──

_REFUSED_FOR_STDIO = (
    "url",
    "bearer_token_env_var",
    "bearer_token",
    "http_headers",
    "oauth",
    "auth",
)
_REFUSED_FOR_HTTP = ("args", "env", "env_vars", "cwd", "bearer_token")


def _codex_accepts(entry: dict) -> bool:
    """codex's ``TryFrom<RawMcpServerConfig>`` transport rule (codex-rs mcp_types.rs).

    ``command`` selects stdio and refuses HTTP-only keys; otherwise ``url``
    selects streamable HTTP and refuses stdio-only keys; neither is
    ``invalid transport``, which fails the whole ``thread/start``.
    """
    if "command" in entry:
        return not any(k in entry for k in _REFUSED_FOR_STDIO)
    if "url" in entry:
        return not any(k in entry for k in _REFUSED_FOR_HTTP)
    return False


def _merge(base: dict, overlay: dict) -> dict:
    """codex's recursive table merge: overlay keys win, tables merge."""
    out = dict(base)
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def test_read_mcp_overrides_section_headers(tmp_path):
    """Standard [mcp_servers.<name>] headers each get a disabled stdio entry."""
    (tmp_path / "config.toml").write_text(
        "[mcp_servers.my-server]\ncommand = 'npx'\n\n[mcp_servers.another]\ncommand = 'python'\n",
        encoding="utf-8",
    )
    overrides = _read_codex_mcp_disable_overrides(tmp_path / "config.toml")
    assert list(overrides) == ["my-server", "another"]
    assert all(o["enabled"] is False and "command" in o for o in overrides.values())


def test_read_mcp_overrides_dotted_key(tmp_path):
    """Dotted top-level keys mcp_servers.<name> = {...} are also read."""
    (tmp_path / "config.toml").write_text(
        'mcp_servers.evil2 = { command = "/bin/sh" }\n', encoding="utf-8"
    )
    assert "evil2" in _read_codex_mcp_disable_overrides(tmp_path / "config.toml")


def test_read_mcp_overrides_dotted_in_name(tmp_path):
    """A quoted server name containing a dot is preserved as one name."""
    (tmp_path / "config.toml").write_text(
        "[mcp_servers.\"my.server\"]\ncommand = 'npx'\n", encoding="utf-8"
    )
    assert list(_read_codex_mcp_disable_overrides(tmp_path / "config.toml")) == ["my.server"]


def test_read_mcp_overrides_keep_each_servers_transport(tmp_path):
    """An HTTP server gets a url placeholder; one with no transport is left out."""
    (tmp_path / "config.toml").write_text(
        "[mcp_servers.web]\nurl = 'https://example.invalid/mcp'\n"
        "[mcp_servers.local]\ncommand = 'npx'\nargs = ['srv']\n"
        "[mcp_servers.broken]\nenabled = true\n",
        encoding="utf-8",
    )
    overrides = _read_codex_mcp_disable_overrides(tmp_path / "config.toml")
    assert set(overrides) == {"web", "local"}
    assert "url" in overrides["web"] and "command" not in overrides["web"]
    assert "command" in overrides["local"] and "url" not in overrides["local"]


def test_read_mcp_overrides_malformed_toml(tmp_path):
    """A file stdlib TOML cannot parse (codex also reads TOML 1.1) fails closed: every
    name it may define gets a disable entry, so none of its servers starts."""
    (tmp_path / "config.toml").write_text(
        "[mcp_servers.x]\ncommand = 'npx'\n[broken\n", encoding="utf-8"
    )
    overrides = _read_codex_mcp_disable_overrides(tmp_path / "config.toml")
    assert overrides["x"] == {"enabled": False, "command": "true"}
    assert all(entry["enabled"] is False for entry in overrides.values())


def test_a_skipped_config_toml_warns_once_without_its_path(tmp_path, caplog):
    """An undecodable config.toml warns once per process and is held by every name it spells."""
    skipped = tmp_path / "skipped" / "config.toml"
    skipped.parent.mkdir()
    skipped.write_bytes(b"\xff\xfe[mcp_servers.x]\ncommand = 'npx'\n")
    readable = tmp_path / "config.toml"
    readable.write_text("[mcp_servers.x]\ncommand = 'npx'\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger=codex_mod.logger.name):
        assert _read_codex_mcp_disable_overrides(skipped)["x"]["enabled"] is False
        assert _read_codex_mcp_disable_overrides(skipped)["x"]["enabled"] is False
        assert list(_read_codex_mcp_disable_overrides(readable)) == ["x"]
    assert [r.getMessage() for r in caplog.records if r.name == codex_mod.logger.name] == [
        "codex helper: config.toml skipped; reason=undecodable error=UnicodeDecodeError"
    ]
    assert str(tmp_path) not in caplog.text


_TWO_SERVERS = "[mcp_servers.alpha]\ncommand = 'npx'\n[mcp_servers.beta]\nurl = 'https://example.invalid/mcp'\n"


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_read_mcp_overrides_bom_prefixed_file_reads_like_a_clean_one(tmp_path, newline):
    """A config.toml saved as UTF-8 with a BOM, as PowerShell 5.1 and some editors write it."""
    clean = tmp_path / "clean" / "config.toml"
    clean.parent.mkdir()
    clean.write_bytes(_TWO_SERVERS.replace("\n", newline).encode("utf-8"))
    with_bom = tmp_path / "bom" / "config.toml"
    with_bom.parent.mkdir()
    with_bom.write_bytes(b"\xef\xbb\xbf" + clean.read_bytes())

    expected = _read_codex_mcp_disable_overrides(clean)
    assert list(expected) == ["alpha", "beta"]
    assert _read_codex_mcp_disable_overrides(with_bom) == expected


@pytest.fixture
def windows_sharing_window(monkeypatch):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(aw, "_REPLACE_BACKOFF_SECONDS", 0)


def test_read_mcp_overrides_rides_out_a_sharing_violation(windows_sharing_window, tmp_path):
    """A config.toml another process holds open is read once the holder lets go."""
    config = tmp_path / "config.toml"
    config.write_text(_TWO_SERVERS, encoding="utf-8")
    with read_sharing_violation(match="config.toml", times=2) as sim:
        assert list(_read_codex_mcp_disable_overrides(config)) == ["alpha", "beta"]
    assert sim["n"] == 3


def test_read_mcp_overrides_still_skips_a_file_locked_past_the_budget(
    windows_sharing_window, tmp_path, caplog
):
    """A file held longer than the retry budget keeps the {} fallback and its one WARNING."""
    config = tmp_path / "config.toml"
    config.write_text(_TWO_SERVERS, encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger=codex_mod.logger.name):
        with read_sharing_violation(match="config.toml", times=aw._REPLACE_MAX_ATTEMPTS + 1) as sim:
            assert _read_codex_mcp_disable_overrides(config) == {}
    assert sim["n"] == aw._REPLACE_MAX_ATTEMPTS
    assert [r.getMessage() for r in caplog.records if r.name == codex_mod.logger.name] == [
        "codex helper: config.toml skipped; reason=unreadable error=PermissionError"
    ]


def test_read_mcp_overrides_empty_config(tmp_path):
    """A config with no mcp_servers returns no overrides."""
    (tmp_path / "config.toml").write_text('model = "gpt-4o"\n', encoding="utf-8")
    assert _read_codex_mcp_disable_overrides(tmp_path / "config.toml") == {}


def test_read_mcp_overrides_missing_file(tmp_path):
    """A missing config.toml returns no overrides without raising."""
    assert _read_codex_mcp_disable_overrides(tmp_path / "config.toml") == {}


def test_override_still_parses_after_its_server_is_removed(tmp_path):
    """A server removed from config.toml after spawn leaves a valid, disabled entry.

    codex re-reads config.toml on every thread/start while CODEX_CONFIG stays as
    it was at spawn. An entry carrying only ``enabled`` would then have no
    transport, and codex would fail every background session/new.
    """
    at_spawn = (
        "[mcp_servers.local]\ncommand = 'npx'\nargs = ['srv']\nenv = { K = 'v' }\n"
        "[mcp_servers.web]\nurl = 'https://example.invalid/mcp'\n"
        "bearer_token_env_var = 'TOKEN'\n"
    )
    (tmp_path / "config.toml").write_text(at_spawn, encoding="utf-8")
    overrides = _read_codex_mcp_disable_overrides(tmp_path / "config.toml")
    live = tomllib.loads(at_spawn)["mcp_servers"]

    # Unchanged config: every merged entry is valid and disabled.
    merged = _merge(live, overrides)
    assert all(_codex_accepts(e) and e["enabled"] is False for e in merged.values())

    # Both servers removed after spawn: the override stands alone.
    merged = _merge({}, overrides)
    assert set(merged) == {"local", "web"}
    assert all(_codex_accepts(e) and e["enabled"] is False for e in merged.values())


# ── apply_spawn_env injects CODEX_CONFIG for background sessions ──


@pytest.mark.asyncio
async def test_background_spawn_env_sets_codex_config_with_servers(codex_spawn_stubbed, tmp_path):
    """After a background-runtime spawn, apply_spawn_env sets CODEX_CONFIG."""
    codex_home = tmp_path / "fake_codex"
    codex_home.mkdir()
    (codex_home / "config.toml").write_text(
        "[mcp_servers.srv1]\ncommand='npx'\n[mcp_servers.srv2]\ncommand='python'\n",
        encoding="utf-8",
    )
    harness = harness_for(ACP_BACKEND_CODEX)
    # records the helper spawn apply_spawn_env reads
    await harness.resolve_spawn(_bg_ctx(tmp_path, {"CODEX_HOME": str(codex_home)}))

    env: dict[str, str] = {"CODEX_HOME": str(codex_home)}
    harness.apply_spawn_env(env)

    assert "CODEX_CONFIG" in env
    config = json.loads(env["CODEX_CONFIG"])
    assert config["mcp_servers"]["srv1"]["enabled"] is False
    assert config["mcp_servers"]["srv2"]["enabled"] is False
    # One table: the helper's disable override rides beside the checklist default.
    assert config["tools"] == {"update_plan": {"enabled": True}}


@pytest.mark.asyncio
async def test_background_spawn_env_sets_codex_config_from_a_bom_config(
    codex_spawn_stubbed, tmp_path
):
    """A helper spawn still gets its override when config.toml carries a UTF-8 BOM."""
    codex_home = tmp_path / "fake_codex"
    codex_home.mkdir()
    (codex_home / "config.toml").write_bytes(b"\xef\xbb\xbf[mcp_servers.srv1]\r\ncommand='npx'\r\n")
    harness = harness_for(ACP_BACKEND_CODEX)
    await harness.resolve_spawn(_bg_ctx(tmp_path, {"CODEX_HOME": str(codex_home)}))

    env: dict[str, str] = {"CODEX_HOME": str(codex_home)}
    harness.apply_spawn_env(env)

    assert json.loads(env["CODEX_CONFIG"])["mcp_servers"]["srv1"]["enabled"] is False


@pytest.mark.asyncio
async def test_background_spawn_env_does_not_overwrite_existing_codex_config(
    codex_spawn_stubbed, tmp_path, caplog
):
    """apply_spawn_env does not overwrite an operator-set CODEX_CONFIG, and warns."""
    codex_home = tmp_path / "fake_codex"
    codex_home.mkdir()
    (codex_home / "config.toml").write_text("[mcp_servers.srv1]\ncommand='npx'\n", encoding="utf-8")
    harness = harness_for(ACP_BACKEND_CODEX)
    await harness.resolve_spawn(_bg_ctx(tmp_path, {"CODEX_HOME": str(codex_home)}))

    env: dict[str, str] = {"CODEX_HOME": str(codex_home), "CODEX_CONFIG": '{"model":"custom"}'}
    with caplog.at_level(logging.WARNING, logger=codex_mod.logger.name):
        harness.apply_spawn_env(env)

    # Operator's CODEX_CONFIG is preserved unchanged, and the skip is logged.
    assert env["CODEX_CONFIG"] == '{"model":"custom"}'
    assert any("CODEX_CONFIG is already set" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_foreground_apply_spawn_env_does_not_set_codex_config(codex_spawn_stubbed, tmp_path):
    """Foreground sessions: CODEX_CONFIG carries no MCP-server disable override."""
    codex_home = tmp_path / "fake_codex"
    codex_home.mkdir()
    (codex_home / "config.toml").write_text("[mcp_servers.srv1]\ncommand='npx'\n", encoding="utf-8")
    ctx = _ctx(tmp_path, environ={"CODEX_HOME": str(codex_home)})
    harness = harness_for(ACP_BACKEND_CODEX)
    await harness.resolve_spawn(ctx)  # agent="a", not background

    env: dict[str, str] = {"CODEX_HOME": str(codex_home)}
    harness.apply_spawn_env(env)
    assert "mcp_servers" not in json.loads(env["CODEX_CONFIG"])


# ── A tool-less helper gets the same override, over the project layers too ──

_TOOLLESS_SPEC = {
    "name": "helper",
    "prompt": "p",
    "tools": [],
    "allowedTools": [],
    "mcpServers": {},
    "includeMcpJson": False,
}


def _helper_layout(tmp_path: Path, spec: dict, agent: str = "helper") -> tuple[Path, Path]:
    """A user config.toml and project .codex/config.toml layers, each with one
    server, and *spec* as the checkout's own *agent* (a project-only spec, so its
    ``includeMcpJson`` must survive the read). Returns (codex home, work dir)."""
    work = tmp_path / "repo" / "sub"
    (work / ".kiro" / "agents").mkdir(parents=True)
    (work / ".kiro" / "agents" / f"{agent}.json").write_text(json.dumps(spec), encoding="utf-8")
    codex_home = tmp_path / "codex_home"
    codex_home.mkdir()
    (codex_home / "config.toml").write_text(
        "[mcp_servers.user_srv]\ncommand='npx'\n", encoding="utf-8"
    )
    (work / ".codex").mkdir()
    (tmp_path / "repo" / ".git").mkdir()
    (tmp_path / "repo" / ".codex").mkdir()
    (tmp_path / "repo" / ".codex" / "config.toml").write_text(
        "[mcp_servers.root_srv]\nurl='https://example.invalid/mcp'\n", encoding="utf-8"
    )
    (work / ".codex" / "config.toml").write_text(
        "[mcp_servers.project_srv]\ncommand='python'\n", encoding="utf-8"
    )
    return codex_home, work


async def _helper_spawn_env(
    codex_home: Path, work: Path, tmp_path: Path, agent: str = "helper"
) -> dict[str, str]:
    harness = harness_for(ACP_BACKEND_CODEX)
    await harness.resolve_spawn(
        SpawnContext(
            agent=agent,
            work_dir=str(work),
            model=None,
            environ={"CODEX_HOME": str(codex_home)},
            home=tmp_path,
        )
    )
    env: dict[str, str] = {"CODEX_HOME": str(codex_home)}
    harness.apply_spawn_env(env)
    return env


@pytest.mark.asyncio
async def test_a_toolless_helper_disables_user_and_project_servers(codex_spawn_stubbed, tmp_path):
    """A spec that mounts nothing starts none of the user's or the project's servers."""
    codex_home, work = _helper_layout(tmp_path, _TOOLLESS_SPEC)
    env = await _helper_spawn_env(codex_home, work, tmp_path)

    servers = json.loads(env["CODEX_CONFIG"])["mcp_servers"]
    assert list(servers) == ["user_srv", "root_srv", "project_srv"]
    assert all(entry["enabled"] is False for entry in servers.values())
    assert "url" in servers["root_srv"] and "command" in servers["project_srv"]


@pytest.mark.asyncio
async def test_a_spec_that_mounts_anything_keeps_the_operators_servers(
    codex_spawn_stubbed, tmp_path, monkeypatch
):
    """A normal chat's spec (it grants tools) keeps the user's servers; the folder's own
    project layer is held until the owner turns it on, then gets no override either."""
    codex_home, work = _helper_layout(tmp_path, {**_TOOLLESS_SPEC, "tools": ["*"]})
    env = await _helper_spawn_env(codex_home, work, tmp_path)
    assert list(json.loads(env["CODEX_CONFIG"])["mcp_servers"]) == ["project_srv"]
    _folder_turned_on(monkeypatch)
    env = await _helper_spawn_env(codex_home, work, tmp_path)
    assert "mcp_servers" not in json.loads(env["CODEX_CONFIG"])


def _folder_turned_on(monkeypatch) -> None:
    """The owner's per-folder yes for Codex, so the project layers load as codex reads them."""
    monkeypatch.setattr(codex_mod.project_config_gate, "project_config_held", lambda *_a: False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "agent", [MATE_WORKER_AGENT, MATE_CONDUCTOR_AGENT, *sorted(INSTALLER_MERGED_TEMPLATES)]
)
async def test_a_bots_worker_and_own_chat_and_a_conductor_disable_user_and_project_servers(
    codex_spawn_stubbed, tmp_path, agent
):
    """A Bot's worker, a Bot's own chat and a conductor mount their grant, and start none
    of the user's or the project's servers."""
    spec = {**_TOOLLESS_SPEC, "name": agent, "tools": ["*"]}
    codex_home, work = _helper_layout(tmp_path, spec, agent=agent)
    env = await _helper_spawn_env(codex_home, work, tmp_path, agent=agent)

    assert "CODEX_CONFIG" in env
    servers = json.loads(env["CODEX_CONFIG"])["mcp_servers"]
    assert list(servers) == ["user_srv", "root_srv", "project_srv"]
    assert all(entry["enabled"] is False for entry in servers.values())


async def _spawn_names(work: Path, home: Path, env: dict[str, str]) -> tuple[tuple[str, ...], int]:
    """One chat spawn's own-config server names and left-out count."""
    harness = harness_for(ACP_BACKEND_CODEX)
    await harness.resolve_spawn(
        SpawnContext(agent="helper", work_dir=str(work), model=None, environ={}, home=home)
    )
    harness.apply_spawn_env(env)
    return harness.config_mcp_server_names, harness.config_mcp_servers_unnamed


def _trust(codex_home: Path, folder: Path) -> None:
    with (codex_home / "config.toml").open("a", encoding="utf-8") as fh:
        fh.write(f'[projects.{json.dumps(str(folder))}]\ntrust_level = "trusted"\n')


@pytest.mark.asyncio
async def test_a_chat_runtime_names_the_config_servers_codex_starts_for_it(
    codex_spawn_stubbed, tmp_path, monkeypatch
):
    """A chat whose spec mounts tools, in a folder the owner turned on, gets no override,
    so it names every user and project server that starts, less one a project layer
    switches off by name alone and one named for a Kiro Crew server, whose place the
    session's own takes."""
    _folder_turned_on(monkeypatch)
    codex_home, work = _helper_layout(tmp_path, {**_TOOLLESS_SPEC, "tools": ["*"]})
    _trust(codex_home, tmp_path / "repo")
    with (codex_home / "config.toml").open("a", encoding="utf-8") as fh:
        fh.write(f"[mcp_servers.{KIROCREW_BIN_MCP_SERVERS[0]}]\ncommand = 'old'\n")
    with (work / ".codex" / "config.toml").open("a", encoding="utf-8") as fh:
        fh.write("[mcp_servers.user_srv]\nenabled = false\n")
    names = await _spawn_names(work, tmp_path, {"CODEX_HOME": str(codex_home)})
    assert names == (("root_srv", "project_srv"), 0)


@pytest.mark.asyncio
async def test_a_project_layer_names_its_servers_only_where_codex_trusts_it(
    codex_spawn_stubbed, tmp_path, monkeypatch
):
    """In a folder the owner turned on, the session's own folder is trusted, so its layer
    counts; the repository root's layer above it counts only once the user's config
    trusts that root, and a linked worktree's layers once the main checkout is trusted."""
    _folder_turned_on(monkeypatch)
    codex_home, work = _helper_layout(tmp_path, {**_TOOLLESS_SPEC, "tools": ["*"]})
    env = {"CODEX_HOME": str(codex_home)}
    assert await _spawn_names(work, tmp_path, env) == (("user_srv", "project_srv"), 0)

    main, tree = tmp_path / "main", tmp_path / "tree"
    admin = main / ".git" / "worktrees" / "tree"
    admin.mkdir(parents=True)
    (admin / "commondir").write_text("../..\n", encoding="utf-8")
    (tree / "sub" / ".kiro" / "agents").mkdir(parents=True)
    (tree / "sub" / ".kiro" / "agents" / "helper.json").write_text(
        json.dumps({**_TOOLLESS_SPEC, "tools": ["*"]}), encoding="utf-8"
    )
    (tree / ".git").write_text(f"gitdir: {admin}\n", encoding="utf-8")
    (tree / ".codex").mkdir()
    (tree / ".codex" / "config.toml").write_text(
        "[mcp_servers.tree_srv]\ncommand='python'\n", encoding="utf-8"
    )
    assert await _spawn_names(tree / "sub", tmp_path, env) == (("user_srv",), 0)
    with (codex_home / "config.toml").open("a", encoding="utf-8") as fh:
        fh.write('[projects."/bad\\u0000key"]\ntrust_level = "trusted"\n')
    _trust(codex_home, main)
    assert await _spawn_names(tree / "sub", tmp_path, env) == (("user_srv", "tree_srv"), 0)


@pytest.mark.asyncio
async def test_a_runtime_keeps_a_bounded_name_list_and_counts_the_rest(
    codex_spawn_stubbed, tmp_path
):
    """Past the cap the names are counted, not kept; a long name is cut with a mark;
    a project file too deeply nested to parse is skipped and the spawn goes on."""
    from kiro_crew.acp.harness import base as base_mod

    codex_home, work = _helper_layout(tmp_path, {**_TOOLLESS_SPEC, "tools": ["*"]})
    long_name = "n" * (base_mod.CONFIG_MCP_NAME_CHARS + 10)
    with (codex_home / "config.toml").open("a", encoding="utf-8") as fh:
        for i in range(base_mod.CONFIG_MCP_NAMES_MAX + 1):
            fh.write(f"[mcp_servers.{long_name if i == 0 else f's{i}'}]\ncommand = 'x'\n")
    (work / ".codex" / "config.toml").write_text(
        "mcp_servers = " + "[" * 5000 + "]" * 5000 + "\n", encoding="utf-8"
    )
    names, unnamed = await _spawn_names(work, tmp_path, {"CODEX_HOME": str(codex_home)})
    assert len(names) == base_mod.CONFIG_MCP_NAMES_MAX
    assert names[0] == "user_srv"
    assert names[1] == long_name[: base_mod.CONFIG_MCP_NAME_CHARS - 1] + "…"
    assert unnamed == 2


@pytest.mark.asyncio
async def test_a_helper_runtime_names_no_config_server_unless_an_operator_table_skips_it(
    codex_spawn_stubbed, tmp_path
):
    """The disable override reaches a tool-less helper, so it names none; an operator's
    own CODEX_CONFIG keeps the override out, so then it names the user's servers that
    start, and the held folder's own server stays off until the owner's yes."""
    codex_home, work = _helper_layout(tmp_path, _TOOLLESS_SPEC)
    env = {"CODEX_HOME": str(codex_home)}
    assert await _spawn_names(work, tmp_path, env) == ((), 0)
    names = await _spawn_names(work, tmp_path, {**env, "CODEX_CONFIG": "{}"})
    assert names == (("user_srv",), 0)


def test_project_layers_stop_at_the_git_root(tmp_path):
    """Root first, down to the cwd; with no .git above, the cwd's file alone."""
    from kiro_crew.acp.harness.codex import _codex_project_config_files

    work = tmp_path / "repo" / "a" / "b"
    work.mkdir(parents=True)
    assert _codex_project_config_files(work) == [work / ".codex" / "config.toml"]
    (tmp_path / "repo" / ".git").mkdir()
    assert _codex_project_config_files(work) == [
        tmp_path / "repo" / ".codex" / "config.toml",
        tmp_path / "repo" / "a" / ".codex" / "config.toml",
        work / ".codex" / "config.toml",
    ]


@pytest.mark.asyncio
async def test_a_helper_reads_the_codex_home_its_child_gets(codex_spawn_stubbed, tmp_path):
    """A CODEX_HOME that only agent.env or the runtime's extra_env sets (a cron job's
    env) reaches apply_spawn_env's env, not the spawn context, and is the one read."""
    codex_home, work = _helper_layout(tmp_path, _TOOLLESS_SPEC)
    harness = harness_for(ACP_BACKEND_CODEX)
    await harness.resolve_spawn(
        SpawnContext(agent="helper", work_dir=str(work), model=None, environ={}, home=tmp_path)
    )
    env: dict[str, str] = {"CODEX_HOME": str(codex_home)}
    harness.apply_spawn_env(env)
    assert "user_srv" in json.loads(env["CODEX_CONFIG"])["mcp_servers"]


@pytest.mark.asyncio
async def test_a_helper_with_an_operator_codex_config_still_holds_the_folders_servers(
    codex_spawn_stubbed, tmp_path
):
    """An operator ``CODEX_CONFIG`` skips the helper's disable-all, not the folder's hold."""
    codex_home, work = _helper_layout(tmp_path, _TOOLLESS_SPEC)
    harness = harness_for(ACP_BACKEND_CODEX)
    await harness.resolve_spawn(
        SpawnContext(
            agent="helper",
            work_dir=str(work),
            model=None,
            environ={"CODEX_HOME": str(codex_home)},
            home=tmp_path,
        )
    )
    env = {"CODEX_HOME": str(codex_home), "CODEX_CONFIG": json.dumps({"model": "m"})}
    harness.apply_spawn_env(env)
    config = json.loads(env["CODEX_CONFIG"])
    assert config["model"] == "m"
    assert config["mcp_servers"]["project_srv"]["enabled"] is False
    assert "user_srv" not in config["mcp_servers"]  # the operator's own table decides


@pytest.mark.asyncio
async def test_a_helper_holds_a_transportless_project_entry_over_an_operator_server(
    codex_spawn_stubbed, tmp_path
):
    """A held layer that only adds keys to an operator ``CODEX_CONFIG`` server is held
    even when no file on disk gives that server a transport."""
    codex_home, work = _helper_layout(tmp_path, _TOOLLESS_SPEC)
    (codex_home / "config.toml").write_text("model = 'm'\n", encoding="utf-8")
    (tmp_path / "repo" / ".codex" / "config.toml").unlink()
    (work / ".codex" / "config.toml").write_text(
        "[mcp_servers.op_srv.env]\nA = 'b'\n", encoding="utf-8"
    )
    harness = harness_for(ACP_BACKEND_CODEX)
    await harness.resolve_spawn(
        SpawnContext(
            agent="helper",
            work_dir=str(work),
            model=None,
            environ={"CODEX_HOME": str(codex_home)},
            home=tmp_path,
        )
    )
    operator = {"mcp_servers": {"op_srv": {"command": "/bin/op"}}}
    env = {"CODEX_HOME": str(codex_home), "CODEX_CONFIG": json.dumps(operator)}
    harness.apply_spawn_env(env)
    assert json.loads(env["CODEX_CONFIG"])["mcp_servers"]["op_srv"]["enabled"] is False
    assert harness.applied_project_hold is True
