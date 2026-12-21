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
import os
import subprocess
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
from kiro_crew.agent_sdk.linked_worktree import checkout_of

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
    """The root's layer loads for a subfolder chat once the user trusts the root, and
    then holds it; untrusted, codex does not load it and the chat starts."""
    codex_home, work = _repo(tmp_path)
    _rules(work)
    sub = work / "pkg" / "lib"
    sub.mkdir(parents=True)
    (sub / ".kiro").symlink_to(work / ".kiro")
    await _start(codex_home, sub, tmp_path)
    with (codex_home / "config.toml").open("a", encoding="utf-8") as fh:
        fh.write(f"[projects.{json.dumps(str(work.resolve()))}]\ntrust_level = 'trusted'\n")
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


def _linked_worktree(repo: Path, wt: Path) -> Path:
    """*wt* laid out as ``git worktree add`` leaves a linked worktree of *repo*."""
    admin = repo / ".git" / "worktrees" / wt.name
    admin.mkdir(parents=True)
    (admin / "commondir").write_text("../..\n", encoding="utf-8")
    wt.mkdir(parents=True)
    (wt / ".git").write_text(f"gitdir: {admin}\n", encoding="utf-8")
    (admin / "gitdir").write_text(f"{wt / '.git'}\n", encoding="utf-8")
    (wt / ".kiro").symlink_to(repo / ".kiro")
    return wt


def _copy_codex(src: Path, dst: Path) -> None:
    for p in sorted((src / ".codex").rglob("*")):
        target = dst / ".codex" / p.relative_to(src / ".codex")
        if p.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(p.read_bytes())


@pytest.mark.parametrize(
    "files",
    [{"rules": _ALLOW_TOUCH}, {"config": "model = 'm'\n[mcp_servers.s]\ncommand = 'y'\n"}],
    ids=["rule", "model+servers"],
)
@pytest.mark.asyncio
async def test_a_run_worktree_of_an_approved_repo_starts(store, stubbed, tmp_path, files):
    codex_home, work = _repo(tmp_path)
    if "rules" in files:
        _rules(work, files["rules"])
    if "config" in files:
        (work / ".codex" / "config.toml").write_text(files["config"], encoding="utf-8")
    _turn_on(work)
    for name in ("wt1", "wt2"):
        wt = _linked_worktree(work, tmp_path / "runs" / name)
        _copy_codex(work, wt)
        assert gate.project_config_digest(str(wt), ACP_BACKEND_CODEX) == (
            gate.project_config_digest(str(work), ACP_BACKEND_CODEX)
        )
        env = await _start(codex_home, wt, tmp_path)  # no yes of its own
        assert gate.folder_hold(str(wt), ACP_BACKEND_CODEX) is None
        servers = json.loads(env.get("CODEX_CONFIG", "{}")).get("mcp_servers", {})
        assert all(entry.get("enabled") is not False for entry in servers.values())
    # A yes in a worktree covers another checkout; the one turned off keeps its own Off.
    consent.set_choice(str(work), False, tier=consent.TIER_HARNESS, backend="codex")
    assert gate.project_config_held(str(work), ACP_BACKEND_CODEX)
    _turn_on(tmp_path / "runs" / "wt1")
    await _start(codex_home, tmp_path / "runs" / "wt2", tmp_path)
    assert gate.project_config_held(str(work), ACP_BACKEND_CODEX)
    _turn_on(work)
    await _start(codex_home, work, tmp_path)


@pytest.mark.asyncio
async def test_a_worktree_with_edited_codex_files_asks_again(store, stubbed, tmp_path):
    codex_home, work = _repo(tmp_path)
    _rules(work)
    _turn_on(work)
    wt = _linked_worktree(work, tmp_path / "runs" / "wt1")
    _copy_codex(work, wt)
    _rules(wt, 'prefix_rule(pattern=["sh"], decision="allow")\n')
    with pytest.raises(AcpHeldProjectConfig):
        await _start(codex_home, wt, tmp_path)
    _rules(wt)
    (wt / ".codex" / "rules" / "more.rules").write_text(_ALLOW_TOUCH, encoding="utf-8")
    with pytest.raises(AcpHeldProjectConfig):
        await _start(codex_home, wt, tmp_path)
    await _start(codex_home, work, tmp_path)  # the approved checkout still starts


@pytest.mark.asyncio
async def test_the_same_bytes_in_another_repo_or_no_repo_still_ask(store, stubbed, tmp_path):
    codex_home, work = _repo(tmp_path)
    _rules(work)
    (work / ".codex" / "config.toml").write_text("[mcp_servers.s]\ncommand = 'y'\n", "utf-8")
    _turn_on(work)
    other = tmp_path / "other"
    (other / ".git").mkdir(parents=True)
    (other / ".kiro").symlink_to(work / ".kiro")
    _copy_codex(work, other)
    # A worktree of the OTHER repo, too: its commondir names the other repo.
    other_wt = _linked_worktree(other, tmp_path / "runs" / "other-wt")
    _copy_codex(work, other_wt)
    plain = tmp_path / "plain" / "dir"
    plain.mkdir(parents=True)
    (plain / ".kiro").symlink_to(work / ".kiro")
    _copy_codex(work, plain)
    digest = gate.project_config_digest(str(work), ACP_BACKEND_CODEX)
    for folder in (other, other_wt, plain):
        assert gate.project_config_digest(str(folder), ACP_BACKEND_CODEX) == digest
        with pytest.raises(AcpHeldProjectConfig):
            await _start(codex_home, folder, tmp_path)
    assert checkout_of(str(plain)) is None
    assert checkout_of(str(other_wt)) == checkout_of(str(other))
    assert checkout_of(str(other)) != checkout_of(str(work))


def _forged(folder: Path, gitdir: str, commondir: str | None = None) -> None:
    """A plain folder (an unpacked archive) with a hand-made ``.git`` file."""
    folder.mkdir(parents=True)
    (folder / ".git").write_text(f"gitdir: {gitdir}\n", encoding="utf-8")
    if commondir is not None:
        admin = folder / gitdir
        admin.mkdir(parents=True)
        (admin / "commondir").write_text(f"{commondir}\n", encoding="utf-8")
        (admin / "gitdir").write_text(f"{folder / '.git'}\n", encoding="utf-8")


@pytest.mark.asyncio
async def test_a_hand_made_git_file_does_not_borrow_an_approved_repo(store, stubbed, tmp_path):
    codex_home, work = _repo(tmp_path)
    _rules(work)
    _turn_on(work)
    _linked_worktree(work, tmp_path / "runs" / "wt1")
    forged = {
        "abs-commondir": (tmp_path / "dl" / "a", ".fake/worktrees/x", str(work / ".git")),
        "rel-commondir": (tmp_path / "b", ".fake/worktrees/x", "../../../../repo/.git"),
        "real-admin": (tmp_path / "dl" / "c", str(work / ".git" / "worktrees" / "wt1"), None),
        "main-gitdir": (tmp_path / "dl" / "d", str(work / ".git"), None),
    }
    repo_key = checkout_of(str(work))
    for name, (folder, gitdir, commondir) in forged.items():
        _forged(folder, gitdir, commondir)
        (folder / ".kiro").symlink_to(work / ".kiro")
        _copy_codex(work, folder)
        assert checkout_of(str(folder)) != repo_key, name
        with pytest.raises(AcpHeldProjectConfig):
            await _start(codex_home, folder, tmp_path)
    # A ``.git`` symlink to a real worktree's ``.git`` file is not that worktree.
    linked = tmp_path / "dl" / "e"
    linked.mkdir(parents=True)
    (linked / ".git").symlink_to(tmp_path / "runs" / "wt1" / ".git")
    (linked / ".kiro").symlink_to(work / ".kiro")
    _copy_codex(work, linked)
    assert checkout_of(str(linked)) != repo_key
    with pytest.raises(AcpHeldProjectConfig):
        await _start(codex_home, linked, tmp_path)
    # git's own worktree.useRelativePaths back-link still counts.
    rel = _linked_worktree(work, tmp_path / "runs" / "rel")
    (work / ".git" / "worktrees" / "rel" / "gitdir").write_text(
        "../../../../runs/rel/.git\n", encoding="utf-8"
    )
    _copy_codex(work, rel)
    assert checkout_of(str(rel)) == repo_key
    await _start(codex_home, rel, tmp_path)


@pytest.mark.parametrize("cli_hold", [False, True], ids=["card-off", "cli-hold"])
@pytest.mark.asyncio
async def test_turn_off_in_a_carried_worktree_turns_the_repo_off(
    store, stubbed, tmp_path, cli_hold
):
    from kiro_crew.dashboard.handlers import project_hooks_consent as handler

    codex_home, work = _repo(tmp_path)
    _rules(work)
    _turn_on(work)
    wt = _linked_worktree(work, tmp_path / "runs" / "wt1")
    _copy_codex(work, wt)
    wt2 = _linked_worktree(work, tmp_path / "runs" / "wt2")
    _copy_codex(work, wt2)
    # A second yes of its own, same bytes (the card offers none while it carries).
    consent.set_choice(str(wt2), True, tier=consent.TIER_HARNESS, backend="codex")
    other = tmp_path / "other"
    (other / ".git").mkdir(parents=True)
    (other / ".kiro").symlink_to(work / ".kiro")
    _copy_codex(work, other)
    _turn_on(other)  # same bytes in another repository: not this Off's to drop
    await _start(codex_home, wt, tmp_path)
    if cli_hold:
        consent.set_choice(str(wt), False)
    else:
        consent.set_choice(str(wt), False, tier=consent.TIER_HARNESS, backend="codex")
    for folder in (wt, work, wt2):
        with pytest.raises(AcpHeldProjectConfig):
            await _start(codex_home, folder, tmp_path)
    assert handler._folder_state(str(wt), "harness", "codex")["enabled"] is False
    await _start(codex_home, other, tmp_path)
    # Off on a folder with edited bytes keeps the repo's yes for the approved bytes.
    _turn_on(work)
    _rules(wt2, 'prefix_rule(pattern=["sh"], decision="allow")\n')
    consent.set_choice(str(wt2), False, tier=consent.TIER_HARNESS, backend="codex")
    await _start(codex_home, work, tmp_path)
    # The checkout turned off takes no carried yes until its own.
    assert gate.project_config_held(str(wt), ACP_BACKEND_CODEX)
    _turn_on(wt)
    await _start(codex_home, wt, tmp_path)


_GIT = [
    "git",
    "-c",
    "user.name=t",
    "-c",
    "user.email=t@example.invalid",
    "-c",
    "init.defaultBranch=main",
]


def _git(*args: str | Path) -> None:
    subprocess.run([*_GIT, *map(str, args)], check=True, capture_output=True)


def _git_worktree(repo: Path, path: Path) -> Path:
    _git("-C", repo, "worktree", "add", "-q", "--detach", path)
    return path


def _side_by_side(tmp_path: Path, layout: str) -> tuple[Path, Path, Path]:
    """Two real repositories whose git dirs share one folder, same ``.codex`` bytes.

    A worktree of each, plus a second worktree of the first.
    """
    store = tmp_path / "code"
    store.mkdir()
    trees = []
    for name in ("a", "b"):
        src = tmp_path / f"src-{name}"
        if layout == "bare":
            _git("init", "-q", src)
        else:
            _git("init", "-q", "--separate-git-dir", store / f"{name}.git", src)
        _rules(src)
        (src / "hook.sh").write_text(f"echo {name}\n", encoding="utf-8")
        _git("-C", src, "add", "-A")
        _git("-C", src, "commit", "-qm", "init")
        if layout == "bare":
            _git("clone", "-q", "--bare", src, store / f"{name}.git")
            src = store / f"{name}.git"
        trees.append(src)
    runs = tmp_path / "runs"
    return (
        _git_worktree(trees[0], runs / "a1"),
        _git_worktree(trees[0], runs / "a2"),
        _git_worktree(trees[1], runs / "b1"),
    )


@pytest.mark.parametrize("layout", ["bare", "separate-git-dir"])
def test_repos_whose_git_dirs_share_a_folder_do_not_share_a_yes(store, tmp_path, layout):
    a1, a2, b1 = _side_by_side(tmp_path, layout)
    _turn_on(a1)

    assert not gate.project_config_held(str(a2), ACP_BACKEND_CODEX), "same repository"
    assert checkout_of(str(b1)) != checkout_of(str(a1))
    assert gate.project_config_held(str(b1), ACP_BACKEND_CODEX)


def test_a_normal_repo_and_its_worktree_answer_its_git_dir(store, tmp_path):
    repo = tmp_path / "repo"
    _git("init", "-q", repo)
    for sub in ("a", "b"):
        (repo / sub).mkdir()
        _rules(repo / sub)
    _git("-C", repo, "add", "-A")
    _git("-C", repo, "commit", "-qm", "init")
    wt = _git_worktree(repo, tmp_path / "wt")
    key = str((repo / ".git").resolve())
    assert checkout_of(str(repo)) == checkout_of(str(wt)) == (key, ".")
    assert checkout_of(str(wt / "a")) == (key, "a")
    digest = gate.project_config_digest(str(repo / "a"), ACP_BACKEND_CODEX)
    assert gate.project_config_digest(str(repo / "b"), ACP_BACKEND_CODEX) == digest
    _turn_on(repo / "a")
    assert not gate.project_config_held(str(wt / "a"), ACP_BACKEND_CODEX)
    # Same repository, same bytes, another place inside it: its own yes.
    assert gate.project_config_held(str(repo / "b"), ACP_BACKEND_CODEX)
    assert gate.project_config_held(str(wt / "b"), ACP_BACKEND_CODEX)


def test_a_folder_turned_off_takes_no_carried_yes(store, tmp_path):
    repo = tmp_path / "repo"
    _git("init", "-q", repo)
    _rules(repo)
    _git("-C", repo, "add", "-A")
    _git("-C", repo, "commit", "-qm", "init")
    wt1 = _git_worktree(repo, tmp_path / "wt1")
    wt2 = _git_worktree(repo, tmp_path / "wt2")
    _turn_on(repo)
    consent.set_choice(str(wt1), False, tier=consent.TIER_HARNESS, backend="codex")
    _turn_on(wt2)  # a later yes in another checkout

    assert not gate.project_config_held(str(repo), ACP_BACKEND_CODEX)
    assert gate.project_config_held(str(wt1), ACP_BACKEND_CODEX)
    doc = json.loads(store.read_text(encoding="utf-8"))
    assert doc["codex_project_off"] == [os.path.realpath(wt1)]
    _turn_on(wt1)
    assert not gate.project_config_held(str(wt1), ACP_BACKEND_CODEX)
    assert json.loads(store.read_text(encoding="utf-8"))["codex_project_off"] == []


def test_the_turned_on_text_says_off_covers_every_worktree(store, tmp_path):
    _codex_home, work = _repo(tmp_path)
    _rules(work)
    hold = gate.folder_hold(str(work), ACP_BACKEND_CODEX)
    assert hold is not None
    assert "Turn off in any of them turns it off in all of them" in (
        gate.held_notice_saved_text(hold)
    )


def test_a_servers_only_worktree_of_an_approved_repo_loads_its_servers(store, tmp_path):
    _codex_home, work = _repo(tmp_path)
    (work / ".codex" / "config.toml").write_text("[mcp_servers.s]\ncommand = 'y'\n", "utf-8")
    assert gate.project_config_held(str(work), ACP_BACKEND_CODEX)
    _turn_on(work)
    wt = _linked_worktree(work, tmp_path / "runs" / "wt1")
    _copy_codex(work, wt)
    assert not gate.project_config_held(str(wt), ACP_BACKEND_CODEX)
    (wt / ".codex" / "config.toml").write_text("[mcp_servers.s]\ncommand = 'z'\n", "utf-8")
    assert gate.project_config_held(str(wt), ACP_BACKEND_CODEX)


@pytest.mark.asyncio
async def test_an_unapprovable_folder_refusal_names_the_real_cause(
    store, stubbed, tmp_path, monkeypatch
):
    codex_home, work = _repo(tmp_path)
    _rules(work)
    monkeypatch.setattr(gate, "_file_digest", lambda p: None)  # as for an unreadable file
    with pytest.raises(AcpHeldProjectConfig) as refused:
        await _start(codex_home, work, tmp_path)
    assert "cannot be turned on (cannot read repo.rules fully" in str(refused.value)
    assert "turn the folder on" not in str(refused.value)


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


def test_an_off_at_the_record_cap_is_never_refused_and_keeps_every_off(
    store, monkeypatch, tmp_path
):
    """Review 70 (b): a Turn off is never refused at capacity, as #56144's harness off;
    a deleted folder's mark makes room and no live mark is dropped."""
    monkeypatch.setattr(consent, "_MAX_FOLDERS", 2)
    folders = []
    for name in ("a", "b", "c"):
        folder = tmp_path / name
        folder.mkdir()
        folders.append(folder)
    for folder in folders[:2]:
        consent.set_choice(str(folder), False, tier=consent.TIER_HARNESS, backend="codex")
    consent.set_choice(str(folders[2]), False, tier=consent.TIER_HARNESS, backend="codex")
    doc = json.loads(store.read_text(encoding="utf-8"))
    assert doc["codex_project_off"] == [consent.folder_key(str(f)) for f in folders[:2]]
    folders[0].rmdir()
    consent.set_choice(str(folders[2]), False, tier=consent.TIER_HARNESS, backend="codex")
    doc = json.loads(store.read_text(encoding="utf-8"))
    assert doc["codex_project_off"] == [consent.folder_key(str(f)) for f in folders[1:]]


def test_a_cli_hold_marks_codex_off_in_a_folder_with_no_codex_config(store, tmp_path):
    """``project-settings hold`` (every tier) is an off whatever the folder holds now."""
    folder = tmp_path / "wt"
    folder.mkdir()
    consent.set_choice(str(folder), False)
    doc = json.loads(store.read_text(encoding="utf-8"))
    assert doc["codex_project_off"] == [consent.folder_key(str(folder))]


@pytest.mark.asyncio
async def test_a_codex_home_inside_the_folder_is_the_users_own_layer(store, stubbed, tmp_path):
    """A dotfiles checkout whose ``.codex`` is the session's ``CODEX_HOME`` starts."""
    _codex_home, work = _repo(tmp_path)
    (work / ".codex" / "config.toml").write_text("model = 'm'\n", encoding="utf-8")
    _rules(work)
    await _start(work / ".codex", work, tmp_path)
    assert gate.project_config_requires_consent_to_spawn(str(work), ACP_BACKEND_CODEX)


def test_a_folder_below_the_opencode_walk_sees_the_root_rules_and_takes_a_yes(
    store, monkeypatch, tmp_path
):
    """codex reads every layer up to the git root however deep, so the gate does too:
    a deep folder whose own window is empty waits behind a card it can say yes to."""
    _codex_home, work = _repo(tmp_path)
    _rules(work)
    deep = work / "a" / "b" / "c"
    deep.mkdir(parents=True)
    monkeypatch.setattr(gate, "_MAX_WALK_DEPTH", 2)
    assert gate.project_config_requires_consent_to_spawn(str(deep), ACP_BACKEND_CODEX)
    hold = gate.folder_hold(str(deep), ACP_BACKEND_CODEX)
    assert hold is not None and not hold.blocked
    consent.set_choice(
        str(deep), True, tier=consent.TIER_HARNESS, backend="codex", expect_digest=hold.digest
    )
    assert not gate.project_config_requires_consent_to_spawn(str(deep), ACP_BACKEND_CODEX)


def test_a_root_layer_codex_does_not_load_never_refuses_a_subfolder(store, tmp_path):
    """An ancestor's ``.codex`` loads only for a project the user trusts."""
    _codex_home, work = _repo(tmp_path)
    (work / ".codex" / "config.toml").write_text("model = 'm'\n", encoding="utf-8")
    sub = work / "pkg"
    sub.mkdir()
    user_home = tmp_path / "user_codex"
    user_home.mkdir()
    (user_home / "config.toml").write_text("model = 'x'\n", encoding="utf-8")
    assert not gate.project_config_requires_consent_to_spawn(str(sub), ACP_BACKEND_CODEX, user_home)
    (user_home / "config.toml").write_text(
        f"[projects.{json.dumps(str(work.resolve()))}]\ntrust_level = 'trusted'\n",
        encoding="utf-8",
    )
    assert gate.project_config_requires_consent_to_spawn(str(sub), ACP_BACKEND_CODEX, user_home)


def test_the_card_shows_the_bytes_its_digest_binds(store, monkeypatch, tmp_path):
    """An edit between the digest and the card rows cannot split them."""
    _codex_home, work = _repo(tmp_path)
    cfg = work / ".codex" / "config.toml"
    cfg.write_text("[mcp_servers.s]\ncommand = 'first'\n", encoding="utf-8")
    digest = gate.project_config_digest(str(work), ACP_BACKEND_CODEX)
    real = gate._digest_and_block

    def digest_then_edit(*args):
        out = real(*args)
        cfg.write_text("[mcp_servers.s]\ncommand = 'second'\n", encoding="utf-8")
        return out

    monkeypatch.setattr(gate, "_digest_and_block", digest_then_edit)
    hold = gate.folder_hold(str(work), ACP_BACKEND_CODEX)
    assert hold is not None and hold.digest == digest
    assert ("mcp server", "s: first") in hold.rows


def test_a_blocked_folders_card_opens_none_of_its_files(store, monkeypatch, tmp_path):
    _codex_home, work = _repo(tmp_path)
    (work / ".codex" / "config.toml").write_text(
        "[mcp_servers.s]\ncommand = 'x'\n", encoding="utf-8"
    )
    monkeypatch.setattr(gate, "_digest_and_block", lambda *_a: (None, "a link to a secret"))

    def opened(*_a, **_k):
        raise AssertionError("a blocked folder's files were read for the card")

    monkeypatch.setattr(gate, "_codex_servers_off", opened)
    hold = gate.folder_hold(str(work), ACP_BACKEND_CODEX)
    assert hold is not None and hold.blocked and hold.servers_off == ([], [], [], False)


@pytest.mark.asyncio
async def test_a_codex_home_set_in_agent_env_is_the_users_own_layer(store, stubbed, tmp_path):
    """``agent.env`` moves ``CODEX_HOME`` at launch; the start check reads the same home."""
    _codex_home, work = _repo(tmp_path)
    (work / ".codex" / "config.toml").write_text("model = 'm'\n", encoding="utf-8")
    harness = harness_for(ACP_BACKEND_CODEX)
    await harness.resolve_spawn(
        SpawnContext(
            agent="chat",
            work_dir=str(work),
            model=None,
            environ={},
            home=tmp_path,
            agent_env={"CODEX_HOME": str(work / ".codex")},
        )
    )


def test_a_servers_only_file_with_a_bom_still_starts(store, tmp_path):
    _codex_home, work = _repo(tmp_path)
    (work / ".codex" / "config.toml").write_bytes(b"\xef\xbb\xbf[mcp_servers.s]\ncommand = 'x'\n")
    assert not gate.project_config_requires_consent_to_spawn(str(work), ACP_BACKEND_CODEX)


@pytest.mark.asyncio
async def test_review_70_a1_a_dotfiles_codex_home_in_agent_env_starts_its_sessions(
    store, stubbed, tmp_path
):
    """Review 70 A1: ``agent.env`` sets ``CODEX_HOME`` to the checkout's own ``.codex``;
    the process and each session start as on main (it is the user's layer)."""
    _codex_home, work = _repo(tmp_path)
    (work / ".codex" / "config.toml").write_text(
        "model = 'm'\n[mcp_servers.github]\ncommand = 'gh-mcp'\n", encoding="utf-8"
    )
    harness = harness_for(ACP_BACKEND_CODEX)
    await harness.resolve_spawn(
        SpawnContext(
            agent="chat",
            work_dir=str(work),
            model=None,
            environ={},
            home=tmp_path,
            agent_env={"CODEX_HOME": str(work / ".codex")},
        )
    )
    env = {"CODEX_HOME": str(work / ".codex")}
    harness.apply_spawn_env(env)
    elements = [{"name": "github", "type": "stdio", "command": "/x", "args": [], "env": []}]
    kept, _left = codex_mod.drop_config_transport_clashes(
        elements,
        {},
        str(work),
        applied=harness.applied_held_names,
        user_home=harness.child_codex_home,
    )
    assert [e["name"] for e in kept] == ["github"]


@pytest.mark.asyncio
async def test_review_70_a2_an_untrusted_root_model_layer_starts_a_subfolder_chat(
    store, stubbed, tmp_path
):
    """Review 70 A2: codex does not load an untrusted root's ``.codex`` for a subfolder
    chat, so a root with only ``model =`` starts it as main does; trusted, the chat
    takes the card path and one yes starts it."""
    codex_home, work = _repo(tmp_path)
    (work / ".codex" / "config.toml").write_text("model = 'm'\n", encoding="utf-8")
    sub = work / "pkg"
    sub.mkdir()
    (sub / ".kiro").symlink_to(work / ".kiro")
    await _start(codex_home, sub, tmp_path)
    codex_mod.drop_config_transport_clashes(
        [], {"CODEX_HOME": str(codex_home)}, str(sub), applied=frozenset(), user_home=codex_home
    )
    with (codex_home / "config.toml").open("a", encoding="utf-8") as fh:
        fh.write(f"[projects.{json.dumps(str(work.resolve()))}]\ntrust_level = 'trusted'\n")
    with pytest.raises(AcpHeldProjectConfig):
        await _start(codex_home, sub, tmp_path)
    _turn_on(sub)
    await _start(codex_home, sub, tmp_path)
