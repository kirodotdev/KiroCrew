"""The backup component table: names, kinds, fences, and what never ships."""

from __future__ import annotations

import pytest

from kiro_crew.backup_components import (
    NEVER_SHIP_PATHS,
    BackupComponent,
    backup_components,
    is_never_shipped,
)
from kiro_crew.snapshot_components import COMPONENTS

EXPECTED = {
    "memory",
    "sessions",
    "layer-b",
    "config",
    "cron-scripts",
    "member-records",
    "crew-teams",
    "members",
    "workflows",
    "artifact-folders",
    "agent-templates",
    "skills",
    "apps",
}


def test_the_table_names_exactly_the_agreed_components() -> None:
    assert set(backup_components()) == EXPECTED


def test_every_component_has_a_known_kind() -> None:
    for name, spec in backup_components().items():
        assert isinstance(spec, BackupComponent), name
        assert spec.name == name
        assert spec.kind in {"sqlite", "jsonl", "json", "dir"}, name


def test_the_fenced_components_are_the_four_that_need_a_per_component_yes() -> None:
    fenced = {n for n, s in backup_components().items() if s.fenced}
    assert fenced == {"config", "member-records", "crew-teams", "members"}


def test_layer_b_is_opt_in_and_the_rest_are_default() -> None:
    opt_in = {n for n, s in backup_components().items() if s.opt_in}
    assert opt_in == {"layer-b"}


def test_the_table_is_a_copy_a_caller_cannot_corrupt() -> None:
    table = backup_components()
    table.pop("memory")
    assert "memory" in backup_components()


def test_sessions_carry_their_archive_segments_in_one_tree() -> None:
    spec = backup_components()["sessions"]
    assert spec.paths == ("sessions",)
    assert spec.kind == "jsonl"


def test_memory_reuses_the_snapshot_table_and_never_ships_the_derived_index() -> None:
    spec = backup_components()["memory"]
    snapshot = COMPONENTS["memory"]
    assert "memory.db" in spec.paths
    assert set(snapshot.trees) <= set(spec.paths)
    assert "memory_index.db" not in spec.paths
    assert "memory_index.db" in spec.never_ship


def test_config_leaves_out_the_host_local_files_the_snapshot_table_names() -> None:
    spec = backup_components()["config"]
    for host_local in COMPONENTS["config"].host_local:
        assert host_local not in spec.paths
    assert "config.json" in spec.paths


def test_every_snapshot_tree_a_backup_component_reuses_is_still_in_the_snapshot_table() -> None:
    for name in ("skills", "crew-teams", "members"):
        assert set(COMPONENTS[name].trees) <= set(backup_components()[name].paths)


@pytest.mark.parametrize(
    "rel",
    [
        "backup-staging/run_1/memory.db",
        "restore-staging/run_1/config.json",
        "backup-state.json",
        "restore-journal.json",
        "restore-pending.json",
        "sel_hmac.key",
        "memory_stores/.member-api-key",
        "memory_stores/alice/backups/b.tar",
    ],
)
def test_internal_state_and_keys_never_ship(rel: str) -> None:
    assert is_never_shipped(rel)


@pytest.mark.parametrize(
    "rel", ["memory.db", "sessions/a.jsonl", "config.json", "skills/x/SKILL.md"]
)
def test_ordinary_files_ship(rel: str) -> None:
    assert not is_never_shipped(rel)


def test_staging_names_are_in_the_never_ship_list() -> None:
    assert {"backup-staging", "restore-staging", "backup-state.json"} <= set(NEVER_SHIP_PATHS)


def test_unresolved_paths_are_marked_not_guessed() -> None:
    table = backup_components()
    for name in ("cron-scripts", "agent-templates", "workflows", "apps", "layer-b"):
        assert table[name].paths_confirmed is False, name
        assert table[name].paths == ()
    for name in ("memory", "sessions", "config", "skills", "members", "artifact-folders"):
        assert table[name].paths_confirmed is True, name
