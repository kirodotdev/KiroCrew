"""The census of the ``.kiro`` trees the agent engine watches, and what it reports.

On macOS the engine holds one descriptor per watched entry, so a build tree under
a watched directory leaves it unable to start any MCP server (``spawn EBADF``).
These tests pin the count, the named directory, the startup hint and the doctor row.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import kas_watch_census
from kiro_crew.acp import session_handle_mcp
from kiro_crew.doctor_checks import resources
from kiro_crew.kas_watch_census import WatchedTree, census_tree, describe, heavy_trees

EBADF_FAILURE = "kirocrew-core: failed (spawn EBADF)"


def _fill(directory: Path, count: int) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for i in range(count):
        (directory / f"f{i}.js").write_bytes(b"")


@pytest.fixture
def kiro_dir(tmp_path: Path) -> Path:
    root = tmp_path / ".kiro"
    _fill(root / "prompts", 3)
    _fill(root / "steering", 2)
    return root


def test_the_census_counts_every_file_and_directory_under_a_tree(kiro_dir: Path) -> None:
    _fill(kiro_dir / "prompts" / "refs" / "viewer", 4)

    tree = census_tree(kiro_dir / "prompts")

    assert tree is not None
    # 3 files + refs/ ; refs/ holds viewer/ ; viewer/ holds 4 files.
    assert (tree.entries, tree.truncated) == (3 + 1 + 1 + 4, False)


def test_the_heaviest_directory_stops_at_node_modules(kiro_dir: Path) -> None:
    project = kiro_dir / "prompts" / "refs" / "viewer"
    _fill(project / "node_modules" / "react" / "lib", 40)
    _fill(project / "node_modules" / "other", 2)

    tree = census_tree(kiro_dir / "prompts")

    assert tree is not None
    assert tree.heaviest == project / "node_modules"


def test_the_heaviest_directory_is_the_tree_itself_when_nothing_dominates(kiro_dir: Path) -> None:
    _fill(kiro_dir / "prompts" / "a", 2)
    _fill(kiro_dir / "prompts" / "b", 2)

    tree = census_tree(kiro_dir / "prompts")

    assert tree is not None
    assert tree.heaviest == kiro_dir / "prompts"


def test_the_named_directory_must_hold_a_majority_of_the_root(tmp_path: Path) -> None:
    root = tmp_path / "prompts"
    _fill(root / "dominant" / "inner", 40)
    _fill(root / "dominant", 20)
    _fill(root / "other", 45)

    tree = census_tree(root)

    assert tree is not None
    assert tree.heaviest == root / "dominant"
    assert "most of them under" in describe(tree)


def test_an_unreadable_sibling_suppresses_the_majority_claim(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "prompts"
    readable = root / "readable"
    blocked = root / "blocked"
    _fill(readable, 6)
    blocked.mkdir()
    real_scandir = kas_watch_census.os.scandir

    def scandir(path: os.PathLike[str] | str):
        if Path(path) == blocked:
            raise PermissionError("blocked for test")
        return real_scandir(path)

    monkeypatch.setattr(kas_watch_census, "os", SimpleNamespace(scandir=scandir))

    tree = census_tree(root)

    assert tree is not None
    assert tree.unreadable == blocked
    assert tree.heaviest == root
    assert "most of them under" not in describe(tree)


def test_a_tree_past_the_cap_is_a_floor(kiro_dir: Path) -> None:
    _fill(kiro_dir / "prompts" / "big", 30)

    tree = census_tree(kiro_dir / "prompts", cap=10)

    assert tree is not None
    assert tree.truncated
    assert tree.entries == 10
    assert tree.heaviest == kiro_dir / "prompts"
    assert describe(tree).startswith(f"{kiro_dir / 'prompts'} holds 10+ files")
    assert "most of them" not in describe(tree)


def test_a_flat_directory_is_consumed_only_to_the_cap(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "prompts"
    root.mkdir()

    class FlatScan:
        def __init__(self) -> None:
            self.yielded = 0

        def __enter__(self) -> FlatScan:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def __iter__(self) -> FlatScan:
            return self

        def __next__(self) -> SimpleNamespace:
            self.yielded += 1
            if self.yielded > 6:
                raise AssertionError("the census consumed entries past its cap")
            return SimpleNamespace(
                name=f"f{self.yielded}",
                path=str(root / f"f{self.yielded}"),
                is_dir=lambda *, follow_symlinks: False,
            )

    scan = FlatScan()
    monkeypatch.setattr(kas_watch_census, "os", SimpleNamespace(scandir=lambda _path: scan))

    tree = census_tree(root, cap=5)

    assert tree is not None
    assert (tree.entries, tree.truncated, scan.yielded) == (5, True, 6)


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
def test_a_symlink_is_counted_and_not_followed(kiro_dir: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    _fill(outside, 20)
    try:
        (kiro_dir / "prompts" / "link").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks not permitted here")

    tree = census_tree(kiro_dir / "prompts")

    assert tree is not None
    assert tree.entries == 3 + 1


def test_only_watched_trees_over_the_bar_are_heavy_largest_first(kiro_dir: Path) -> None:
    _fill(kiro_dir / "steering" / "dump", 12)
    _fill(kiro_dir / "prompts" / "dump", 20)
    _fill(kiro_dir / "sessions" / "dump", 50)  # not a watched directory

    heavy = heavy_trees([kiro_dir], warn=10)

    assert [t.path.name for t in heavy] == ["prompts", "steering"]


def test_a_missing_kiro_directory_has_no_heavy_tree(tmp_path: Path) -> None:
    assert heavy_trees([tmp_path / "nope"], warn=1) == []


def test_only_regular_own_copies_in_the_boot_janitor_directory_are_excluded(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home" / ".kiro"
    workspace = tmp_path / "workspace" / ".kiro"
    home_agents = home / "agents"
    workspace_agents = workspace / "agents"
    home_agents.mkdir(parents=True)
    workspace_agents.mkdir(parents=True)
    (home_agents / "kirocrew.json.bak.1").write_bytes(b"")
    (home_agents / "kirocrew.json.bak.2").mkdir()
    (workspace_agents / "kirocrew.json.bak.3").write_bytes(b"")

    trees = kas_watch_census.watched_trees([home, workspace], janitor_agents_dir=home_agents)
    counts = {tree.path: tree.entries for tree in trees}

    assert counts[home_agents] == 1
    assert counts[workspace_agents] == 1


def test_excluded_own_copies_can_only_hide_a_subtree_as_inconclusive(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    agents = tmp_path / ".kiro" / "agents"
    agents.mkdir(parents=True)
    for number in range(5):
        (agents / f"kirocrew.json.bak.{number}").write_bytes(b"")
    _fill(agents / "project", 10)

    tree = census_tree(agents, cap=5, janitor_agents_dir=agents)

    assert tree is not None
    assert tree.truncated
    assert tree.entries < 10
    assert tree.heaviest == agents
    monkeypatch.setattr(resources, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(kas_watch_census, "watched_trees", lambda *_args, **_kwargs: [tree])

    resources._doctor_kas_watched_trees()

    out = capsys.readouterr().out
    assert f"stopped after {tree.entries}+ watched entries" in out
    assert "incomplete" in out
    assert "✅" not in out


def test_numbered_owned_agent_copies_do_not_replace_restart_advice(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    kiro_dir = tmp_path / ".kiro"
    agents = kiro_dir / "agents"
    agents.mkdir(parents=True)
    for number in range(30):
        (agents / f"kirocrew.json.bak.{number}").write_bytes(b"")
    monkeypatch.setattr(session_handle_mcp, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(session_handle_mcp, "kiro_home", lambda: kiro_dir)
    monkeypatch.setattr("kiro_crew.config.paths.kiro_agents_dir", lambda: agents)
    monkeypatch.setattr(kas_watch_census, "WATCH_ENTRY_WARN", 10)

    heavy = session_handle_mcp._heavy_watched_trees(SimpleNamespace(_bound_cwd=""))

    assert heavy == []
    assert (
        session_handle_mcp._spawn_ebadf_hint(EBADF_FAILURE, heavy)
        == ". Restart Kiro Crew, then try again."
    )


def test_the_ebadf_hint_names_the_heavy_directory_instead_of_a_restart(
    monkeypatch: pytest.MonkeyPatch, kiro_dir: Path
) -> None:
    project = kiro_dir / "prompts" / "viewer"
    _fill(project / "node_modules" / "pkg", 30)
    monkeypatch.setattr(session_handle_mcp, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(session_handle_mcp, "kiro_home", lambda: kiro_dir)
    monkeypatch.setattr(kas_watch_census, "WATCH_ENTRY_WARN", 10)

    heavy = session_handle_mcp._heavy_watched_trees(SimpleNamespace(_bound_cwd=""))
    hint = session_handle_mcp._spawn_ebadf_hint(EBADF_FAILURE, heavy)

    assert str(project / "node_modules") in hint
    assert "Restart" not in hint
    assert session_handle_mcp._spawn_ebadf_hint("x: failed (read EBADF)", heavy) == ""


def test_a_root_only_result_never_advises_moving_the_watched_root(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    settings = tmp_path / ".kiro" / "settings"
    tree = WatchedTree(
        path=settings,
        entries=50_000,
        truncated=True,
        unreadable=None,
        heaviest=settings,
    )
    monkeypatch.setattr(session_handle_mcp, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(resources, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(kas_watch_census, "watched_trees", lambda *_args, **_kwargs: [tree])

    hint = session_handle_mcp._spawn_ebadf_hint(EBADF_FAILURE, [tree])
    resources._doctor_kas_watched_trees()

    assert f"inspect {settings}" in hint
    assert "move only unrelated files inside it" in hint
    assert "never move the watched directory itself" in hint
    assert f"move {settings} out" not in hint
    out = capsys.readouterr().out
    assert "never move the watched root itself" in out


def test_the_ebadf_hint_counts_the_session_cwds_own_kiro_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    workspace = tmp_path / "ws"
    _fill(workspace / ".kiro" / "skills" / "vendor", 30)
    monkeypatch.setattr(session_handle_mcp, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(session_handle_mcp, "kiro_home", lambda: tmp_path / "home" / ".kiro")
    monkeypatch.setattr(kas_watch_census, "WATCH_ENTRY_WARN", 10)

    heavy = session_handle_mcp._heavy_watched_trees(SimpleNamespace(_bound_cwd=str(workspace)))

    assert [t.path for t in heavy] == [workspace / ".kiro" / "skills"]


def test_without_a_heavy_directory_the_ebadf_hint_still_says_restart() -> None:
    assert (
        session_handle_mcp._spawn_ebadf_hint(EBADF_FAILURE, [])
        == ". Restart Kiro Crew, then try again."
    )


def test_non_macos_keeps_restart_advice_and_skips_the_descriptor_diagnosis(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    kiro_dir: Path,
) -> None:
    tree = census_tree(kiro_dir / "prompts")
    assert tree is not None
    monkeypatch.setattr(session_handle_mcp, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(resources, "sys", SimpleNamespace(platform="linux"))

    assert session_handle_mcp._heavy_watched_trees(SimpleNamespace(_bound_cwd="")) == []
    assert (
        session_handle_mcp._spawn_ebadf_hint(EBADF_FAILURE, [tree])
        == ". Restart Kiro Crew, then try again."
    )
    resources._doctor_kas_watched_trees()

    out = capsys.readouterr().out
    assert "not measured" in out
    assert "spawn EBADF" not in out
    assert "move" not in out


def test_the_doctor_names_a_heavy_directory(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], kiro_dir: Path
) -> None:
    _fill(kiro_dir / "prompts" / "viewer" / "node_modules", 30)
    monkeypatch.setattr(resources, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr("kiro_crew.config.paths.kiro_home", lambda: kiro_dir)
    monkeypatch.setattr(kas_watch_census, "WATCH_ENTRY_WARN", 10)

    resources._doctor_kas_watched_trees()

    out = capsys.readouterr().out
    assert "⚠" in out
    assert repr(str(kiro_dir / "prompts" / "viewer" / "node_modules")) in out
    assert "spawn EBADF" in out


def test_the_doctor_reports_an_unreadable_tree_instead_of_an_all_clear(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], kiro_dir: Path
) -> None:
    blocked = kiro_dir / "prompts"
    real_scandir = kas_watch_census.os.scandir

    def scandir(path: os.PathLike[str] | str):
        if Path(path) == blocked:
            raise PermissionError("blocked for test")
        return real_scandir(path)

    monkeypatch.setattr(resources, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr("kiro_crew.config.paths.kiro_home", lambda: kiro_dir)
    monkeypatch.setattr(kas_watch_census, "os", SimpleNamespace(scandir=scandir))

    tree = census_tree(blocked)
    resources._doctor_kas_watched_trees()

    assert tree is not None
    assert tree.unreadable == blocked
    out = capsys.readouterr().out
    assert "⚠" in out
    assert repr(str(blocked)) in out
    assert "incomplete" in out
    assert "✅" not in out


def test_the_doctor_all_clear_is_limited_to_the_kiro_home(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], kiro_dir: Path
) -> None:
    monkeypatch.setattr(resources, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr("kiro_crew.config.paths.kiro_home", lambda: kiro_dir)

    resources._doctor_kas_watched_trees()

    out = capsys.readouterr().out
    assert "✅" in out
    assert "kiro-home .kiro directory" in out
