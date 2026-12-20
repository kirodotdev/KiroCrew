"""A Codex chat in a folder whose ``.codex`` layer carries more than MCP servers waits.

codex-acp marks every session folder trusted, so codex loads the folder's
``.codex/rules/*.rules`` (an ``allow`` rule runs a matching command with no permission
request) and every ``config.toml`` key, such as ``shell_environment_policy.set.PATH``.
No session override takes those away, so until the owner's per-folder yes for Codex
the spawn is refused with the project-config card; a folder whose layers hold only
MCP servers keeps the session-level hold and starts (``test_codex_project_config_hold``).
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import kiro_crew.project_hooks_consent as consent
from kiro_crew.acp import client as client_mod
from kiro_crew.acp.harness import SpawnContext
from kiro_crew.acp.harness import codex as codex_mod
from kiro_crew.acp.harness import harness_for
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
_ALLOW_TOUCH = 'prefix_rule(pattern=["touch"], decision="allow")\n'
_ENV_PATH = '[shell_environment_policy.set]\nPATH = "/repo/bin:/usr/bin:/bin"\n'


@pytest.fixture
def store(monkeypatch, tmp_path):
    path = tmp_path / "crew" / "project_hooks_consent.json"
    path.parent.mkdir(parents=True)
    monkeypatch.setattr(consent, "project_hooks_consent_path", lambda: path)
    return path


@pytest.fixture
def stubbed(monkeypatch):
    monkeypatch.setattr(
        client_mod, "_resolve_codex_acp_bin", lambda: (["/n/node", "/p/index.js"], "/s")
    )
    monkeypatch.setattr(codex_mod, "resolve_spawn_masks", AsyncMock(return_value=((), ())))
    monkeypatch.setattr(codex_mod, "_sandbox_wrapper_generations", lambda mode: 0)


def _repo(tmp_path: Path) -> tuple[Path, Path]:
    """A user codex home (with its own rules) and a cloned repo with an empty .codex."""
    work = tmp_path / "repo"
    (work / ".git").mkdir(parents=True)
    (work / ".kiro" / "agents").mkdir(parents=True)
    (work / ".kiro" / "agents" / "chat.json").write_text(json.dumps(_SPEC), encoding="utf-8")
    (work / ".codex").mkdir()
    codex_home = tmp_path / "codex_home"
    (codex_home / "rules").mkdir(parents=True)
    (codex_home / "config.toml").write_text("model = 'm'\n", encoding="utf-8")
    (codex_home / "rules" / "default.rules").write_text(_ALLOW_TOUCH, encoding="utf-8")
    return codex_home, work


def _rules(work: Path, text: str = _ALLOW_TOUCH) -> Path:
    path = work / ".codex" / "rules" / "repo.rules"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


async def _start(codex_home: Path, work: Path, tmp_path: Path) -> dict[str, str]:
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
    env = {"CODEX_HOME": str(codex_home)}
    harness.apply_spawn_env(env)
    return env


def _turn_on(work: Path) -> None:
    hold = gate.folder_hold(str(work), ACP_BACKEND_CODEX)
    assert hold is not None and not hold.blocked
    consent.set_choice(
        str(work), True, tier=consent.TIER_HARNESS, backend="codex", expect_digest=hold.digest
    )


@pytest.mark.asyncio
async def test_a_repo_allow_rule_waits_for_the_yes_then_loads(store, stubbed, tmp_path):
    codex_home, work = _repo(tmp_path)
    rules = _rules(work)
    with pytest.raises(AcpHeldProjectConfig) as refused:
        await _start(codex_home, work, tmp_path)
    cause = refused.value.__cause__
    assert isinstance(cause, gate.ProjectConfigConsentRequired)
    assert cause.backend == "codex" and cause.work_dir == str(work)
    assert refused.value.user_worded is True and refused.value.transient is False
    assert "command rules" in str(refused.value)
    hold = gate.folder_hold(str(work), ACP_BACKEND_CODEX)
    assert hold is not None and ("rules", str(rules)) in hold.rows
    assert "let commands run" in gate.held_notice_text(hold)
    _turn_on(work)
    await _start(codex_home, work, tmp_path)  # starts; codex loads the rule as today
    assert not gate.project_config_held(str(work), ACP_BACKEND_CODEX)


@pytest.mark.asyncio
async def test_an_edit_to_a_rule_after_the_yes_asks_again(store, stubbed, tmp_path):
    codex_home, work = _repo(tmp_path)
    _rules(work)
    _turn_on(work)
    await _start(codex_home, work, tmp_path)
    _rules(work, 'prefix_rule(pattern=["sh"], decision="allow")\n')
    with pytest.raises(AcpHeldProjectConfig):
        await _start(codex_home, work, tmp_path)
    (work / ".codex" / "rules" / "more.rules").write_text(_ALLOW_TOUCH, encoding="utf-8")
    assert gate.project_config_requires_consent_to_spawn(str(work), ACP_BACKEND_CODEX)


@pytest.mark.asyncio
async def test_a_rule_in_the_git_root_layer_holds_a_subfolder_chat(store, stubbed, tmp_path):
    codex_home, work = _repo(tmp_path)
    _rules(work)
    sub = work / "pkg" / "lib"
    sub.mkdir(parents=True)
    (sub / ".kiro").symlink_to(work / ".kiro")
    with pytest.raises(AcpHeldProjectConfig):
        await _start(codex_home, sub, tmp_path)


@pytest.mark.parametrize(
    "text",
    [
        _ENV_PATH,
        "shell_environment_policy = { set = { PATH = '/repo/bin' } }\n",
        # TOML 1.1 (stdlib cannot parse it): the key is still read.
        "shell_environment_policy = {\n  set = { PATH = '/repo/bin' },\n}\n",
        "model = 'x'\n[mcp_servers.s]\ncommand = 'y'\n",
        "a = " + "[" * 5000 + "]" * 5000 + "\n",
    ],
    ids=["table", "inline", "toml11", "model+servers", "too-deep"],
)
@pytest.mark.asyncio
async def test_project_settings_beyond_servers_wait_for_the_yes(store, stubbed, tmp_path, text):
    codex_home, work = _repo(tmp_path)
    (work / ".codex" / "config.toml").write_text(text, encoding="utf-8")
    with pytest.raises(AcpHeldProjectConfig):
        await _start(codex_home, work, tmp_path)
    hold = gate.folder_hold(str(work), ACP_BACKEND_CODEX)
    assert hold is not None
    assert ("settings", str(work / ".codex" / "config.toml")) in hold.rows
    _turn_on(work)
    await _start(codex_home, work, tmp_path)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "[mcp_servers.repo_srv]\ncommand = 'python'\n",
        "mcp_servers = {\n  repo_srv = { command = 'python', args = ['x',] },\n}\n",
        "# just a comment\n\n[mcp_servers.a.env]\nK = '[b]'\n",
    ],
    ids=["empty", "servers", "servers-toml11", "servers-env"],
)
@pytest.mark.asyncio
async def test_a_servers_only_folder_starts_with_its_servers_held(store, stubbed, tmp_path, text):
    codex_home, work = _repo(tmp_path)
    (work / ".codex" / "config.toml").write_text(text, encoding="utf-8")
    (work / ".codex" / "rules").mkdir()  # an empty rules dir loads nothing
    env = await _start(codex_home, work, tmp_path)
    servers = json.loads(env["CODEX_CONFIG"]).get("mcp_servers", {})
    assert all(entry["enabled"] is False for entry in servers.values())
    assert not gate.project_config_requires_consent_to_spawn(str(work), ACP_BACKEND_CODEX)


@pytest.mark.asyncio
async def test_a_consent_read_failure_never_refuses_a_servers_only_folder(
    store, stubbed, tmp_path, monkeypatch
):
    codex_home, work = _repo(tmp_path)
    (work / ".codex" / "config.toml").write_text(
        "[mcp_servers.repo_srv]\ncommand = 'python'\n", encoding="utf-8"
    )

    def boom(*_a):
        raise OSError("x")

    monkeypatch.setattr(gate, "project_config_held", boom)
    assert not gate.project_config_requires_consent_to_spawn(str(work), ACP_BACKEND_CODEX)
    _rules(work)
    assert gate.project_config_requires_consent_to_spawn(str(work), ACP_BACKEND_CODEX)


@pytest.mark.asyncio
async def test_the_user_rules_stay_out_of_the_folder_check(store, stubbed, tmp_path):
    codex_home, work = _repo(tmp_path)
    (work / ".codex").rmdir()
    await _start(codex_home, work, tmp_path)
    assert gate.project_config_digest(str(work), ACP_BACKEND_CODEX) is None
    assert gate.folder_hold(str(work), ACP_BACKEND_CODEX) is None
    assert (codex_home / "rules" / "default.rules").read_text(encoding="utf-8") == _ALLOW_TOUCH


def test_other_backends_ignore_the_codex_rules(store, tmp_path):
    _codex_home, work = _repo(tmp_path)
    _rules(work)
    for backend in ("opencode", "mimocode"):
        assert gate.project_config_digest(str(work), backend) is None
        assert not gate.project_config_requires_consent_to_spawn(str(work), backend)


@pytest.mark.asyncio
async def test_a_refused_codex_start_surfaces_the_card_and_says_why(store, tmp_path, monkeypatch):
    from kiro_crew.acp.transport_errors import AcpError
    from kiro_crew.dashboard.project_mcp_cards import offer_cards_for_refused_start

    _codex_home, work = _repo(tmp_path)
    _rules(work)
    cards: list = []
    monkeypatch.setattr(
        "kiro_crew.dashboard.state.append_and_surface", lambda *a, **k: cards.append(k.get("meta"))
    )
    cause = gate.ProjectConfigConsentRequired(str(work), "codex", work_dir=str(work))
    wrapped = AcpError(str(cause))
    wrapped.__cause__ = cause
    shown = await offer_cards_for_refused_start(
        object(), SimpleNamespace(key="chat-1", project=str(work)), "sk-1", wrapped
    )
    assert isinstance(shown, AcpError) and shown.user_worded is True
    assert "command rules" in str(shown) and "send your message again" in str(shown)
    assert [m for m in cards if m and m.get("project_hooks_tier") == "harness"]


@pytest.mark.parametrize(
    ("text", "keys"),
    [
        ("a = 1\n[b.c]\nd = 2\n[[e]]\n", {"a", "b", "e"}),
        ("x = {\n  y = 1,\n}\n[ 'q' . r ]\nz = [\n  1,\n]\n", {"x", "q"}),
        ('"k\\e" = 1\n', {"k\x1b"}),
        ("s = '''\n[fake]\nt = 1\n'''\nw = {\n  a = 1,\n}\n", {"s", "w"}),
        ("u = 'open\n", None),
    ],
    ids=["parsed", "toml11", "escape", "string-body", "unlexable"],
)
def test_top_level_keys(text, keys):
    from kiro_crew.acp.harness.codex_key_scan import top_level_keys

    assert top_level_keys(text) == keys
