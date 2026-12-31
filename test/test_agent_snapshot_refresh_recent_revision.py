"""On Windows the agent snapshot refresh's memo hit opens no spec.

There ``agents_dir_revision`` pins every entry on a digest of its bytes, so a hit
that walked would read every spec. ``recent_agents_dir_revision`` reuses the latest
walk's revision for a short window while the listing still matches it. These tests
turn that platform's rules on here and run the real refresh over tmp directories,
counting the scans and the spec digests.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import agent_discovery
from kiro_crew.agent_discovery_parts import dir_revision, spec_reads
from kiro_crew.config import loader, loader_snapshots

SPECS = 30
# Fixed and far in the past, so every entry is older than the racy window.
_OLD_NS = 1_700_000_000 * 1_000_000_000


def _write_spec(directory: Path, name: str, declared: str | None = None) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}.json"
    path.write_text(json.dumps({"name": declared or name, "description": "d"}), encoding="utf-8")
    return path


def _age(path: Path, mtime_ns: int = _OLD_NS) -> None:
    os.utime(path, ns=(mtime_ns, mtime_ns))


@pytest.fixture
def home(monkeypatch, tmp_path):
    """Both agents folders, old specs, the Windows rules on, a frozen window clock."""
    monkeypatch.setattr(agent_discovery, "AGENTS_DIR_MEMO_ENABLED", True)
    monkeypatch.setattr(agent_discovery, "_PIN_EVERY_ENTRY_ON_BYTES", True)
    monkeypatch.setattr(
        agent_discovery,
        "_RECENT_REVISION_WINDOW_S",
        0.5,  # flake-ok: read only against the frozen clock below, never a real wait
    )
    clock = [100.0]
    monkeypatch.setattr(agent_discovery, "_recent_revision_clock", lambda: clock[0])
    user_dir = tmp_path / "kiro" / "agents"
    mate_dir = tmp_path / "kiro" / "mates" / "agents"
    for i in range(SPECS):
        _age(_write_spec(user_dir, f"agent-{i:03d}"))
    monkeypatch.setattr(loader, "kiro_agents_dir", lambda: user_dir)
    monkeypatch.setattr(loader, "mate_agents_dir", lambda: mate_dir)
    scans: list[Path] = []
    real_scan = loader_snapshots._scan_materialized_index

    def counted_scan(agents_dir: Path):
        scans.append(Path(agents_dir))
        return real_scan(agents_dir)

    monkeypatch.setattr(loader, "_scan_materialized_index", counted_scan)
    digests: list[str] = []
    real_digest = dir_revision._young_entry_digest

    def counted_digest(path, st, limit):
        digests.append(path)
        return real_digest(path, st, limit)

    monkeypatch.setattr(agent_discovery, "_young_entry_digest", counted_digest)
    return SimpleNamespace(
        user_dir=user_dir,
        clock=clock,
        digests=digests,
        refreshes=lambda: sum(1 for d in scans if d == user_dir),
    )


def test_unchanged_refreshes_reuse_the_snapshot_and_open_no_spec(home):
    hits = loader_snapshots._MATERIALIZED_SCAN_COUNTS["hits"]
    assert loader.refresh_materialized_agents() is True
    assert len(home.digests) >= SPECS
    home.digests.clear()
    assert [loader.refresh_materialized_agents() for _ in range(10)] == [True] * 10
    assert home.digests == []
    assert home.refreshes() == 1
    assert loader_snapshots._MATERIALIZED_SCAN_COUNTS["hits"] == hits + 10


@pytest.mark.parametrize("change", ["rewrite", "add", "remove", "generation"])
def test_a_change_the_listing_shows_rescans_on_the_next_refresh(home, change):
    loader.refresh_materialized_agents()
    if change == "rewrite":
        _age(_write_spec(home.user_dir, "agent-000", declared="renamed"), _OLD_NS + 10**9)
    elif change == "add":
        _age(_write_spec(home.user_dir, "planner"))
    elif change == "remove":
        (home.user_dir / "agent-000.json").unlink()
    else:
        agent_discovery.clear_list_agents_cache()
    loader.refresh_materialized_agents()
    loader.refresh_materialized_agents()
    assert home.refreshes() == 2
    if change == "rewrite":
        assert "renamed" in loader_snapshots._MATERIALIZED_AGENTS


def test_a_rewrite_with_its_mtime_set_back_is_seen_when_the_window_ends(home):
    loader.refresh_materialized_agents()
    path = home.user_dir / "agent-000.json"
    before = agent_discovery.agents_dir_revision(home.user_dir)
    # Same size, same mtime: only the bytes moved.
    _age(_write_spec(home.user_dir, "agent-000", declared="agent-00X"))
    assert path.stat().st_mtime_ns == _OLD_NS
    assert agent_discovery.agents_dir_revision(home.user_dir) != before
    loader.refresh_materialized_agents()
    assert home.refreshes() == 1
    home.clock[0] += 0.5
    loader.refresh_materialized_agents()
    assert home.refreshes() == 2
    assert "agent-00X" in loader_snapshots._MATERIALIZED_AGENTS


def test_a_young_entry_is_walked_on_every_refresh(home):
    # An mtime after the walk's start is never older than the racy window.
    _age(_write_spec(home.user_dir, "fresh"), _OLD_NS * 2)
    loader.refresh_materialized_agents()
    home.digests.clear()
    loader.refresh_materialized_agents()
    assert len(home.digests) >= SPECS
    assert home.refreshes() == 1


def test_a_write_during_the_scan_is_not_memoized(home, monkeypatch):
    real_scan = loader._scan_materialized_index
    wrote: list[None] = []

    def scan_then_write(agents_dir: Path):
        result = real_scan(agents_dir)
        if agents_dir == home.user_dir and not wrote:
            wrote.append(None)
            _age(_write_spec(home.user_dir, "agent-001", declared="moved"), _OLD_NS + 10**9)
        return result

    monkeypatch.setattr(loader, "_scan_materialized_index", scan_then_write)
    loader.refresh_materialized_agents()
    assert loader_snapshots._MATERIALIZED_MEMO is not None
    assert loader_snapshots._MATERIALIZED_MEMO[1] is None
    loader.refresh_materialized_agents()
    assert home.refreshes() == 2
    assert "moved" in loader_snapshots._MATERIALIZED_AGENTS
    loader.refresh_materialized_agents()
    assert home.refreshes() == 2


def test_with_the_window_off_every_hit_walks(home, monkeypatch):
    monkeypatch.setattr(agent_discovery, "_RECENT_REVISION_WINDOW_S", 0.0)
    loader.refresh_materialized_agents()
    home.digests.clear()
    loader.refresh_materialized_agents()
    assert len(home.digests) >= SPECS
    assert home.refreshes() == 1


def test_the_window_is_on_only_where_every_entry_is_pinned_on_its_bytes():
    assert dir_revision._RECENT_REVISION_WINDOW_S == (0.5 if spec_reads._WINDOWS else 0.0)


def test_a_missing_folder_lists_as_an_empty_one(tmp_path):
    assert dir_revision._listed_metadata(tmp_path / "absent") == ()
    assert dir_revision._listed_metadata(tmp_path / "missing" / "agents") == ()


@pytest.mark.parametrize("failure", ["symlink", "listing"])
def test_a_symlinked_spec_or_failed_listing_has_no_listed_metadata(tmp_path, monkeypatch, failure):
    # The listing is stubbed, so every host runs both branches without making a link.
    def entries(_agents_dir):
        if failure == "listing":
            raise PermissionError("denied")
        return [SimpleNamespace(name="link.json", is_symlink=lambda: True)]

    monkeypatch.setattr(agent_discovery, "_iter_spec_entries", entries)
    assert dir_revision._listed_metadata(tmp_path) is None
