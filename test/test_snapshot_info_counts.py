"""The restore's snapshot info counts what the bundle holds, not what its manifest claims.

A hand-built or edited bundle's ``MANIFEST.json`` can carry any number. The printout
counts the extracted tree with the rule the export writes its manifest by.
"""

from __future__ import annotations

import json
from pathlib import Path

from kiro_crew import snapshot as snap
from kiro_crew.memory_stores import MEMORY_STORES_DIR_NAME
from kiro_crew.snapshot_archive import _count_bundle_trees


def _bundle(root: Path, contents: dict[str, int]) -> Path:
    payload = root / "kirocrew-snapshot-test"
    for rel in (
        "workspace/a.md",
        "workspace/sub/b.md",
        "plan_memory/p.md",
        "skills/one/SKILL.md",
        "skills/two/SKILL.md",
        f"{MEMORY_STORES_DIR_NAME}/store-a/memory.db",
    ):
        path = payload / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")
    (payload / "MANIFEST.json").write_text(
        json.dumps({"version": 3, "contents": contents}), encoding="utf-8"
    )
    return payload


def _info_lines(capsys) -> set[str]:
    return {line.strip() for line in capsys.readouterr().out.splitlines()}


def test_manifest_claiming_zero_prints_what_the_bundle_holds(tmp_path, capsys):
    zeros = {
        "workspace_files": 0,
        "plan_memory_files": 0,
        "skill_count": 0,
        "memory_store_count": 0,
    }
    snap._print_manifest(_bundle(tmp_path, zeros))
    lines = _info_lines(capsys)
    assert "Workspace files: 2" in lines, lines
    assert "Skills: 2" in lines, lines
    assert "Plan memory files: 1" in lines, lines
    assert "Named memory stores: 1" in lines, lines


def test_manifest_overcount_is_not_printed(tmp_path, capsys):
    claims = {"workspace_files": 99, "plan_memory_files": 99, "skill_count": 99}
    snap._print_manifest(_bundle(tmp_path, claims))
    lines = _info_lines(capsys)
    assert "Workspace files: 2" in lines, lines
    assert "Skills: 2" in lines, lines
    assert "Plan memory files: 1" in lines, lines
    # Shown although the manifest does not name it, since the bundle carries a store.
    assert "Named memory stores: 1" in lines, lines


def test_export_manifest_counts_use_the_same_rule(tmp_path):
    payload = _bundle(tmp_path, {})
    assert _count_bundle_trees(payload) == {
        "workspace_files": 2,
        "plan_memory_files": 1,
        "skill_count": 2,
        "memory_store_count": 1,
    }
