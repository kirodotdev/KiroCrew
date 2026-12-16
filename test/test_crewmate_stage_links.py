"""A link planted at an import record's name is never read as that record.

This runs wherever the runner can create a link, Windows included, where the
plain no-follow open flag does not exist.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import requires_symlinks
from kiro_crew import crewmate_stage


@requires_symlinks
def test_a_record_named_link_to_a_copy_of_it_is_never_read(tmp_path: Path) -> None:
    crewmate_stage.write_ledger("m1", {"member": "mate"})
    assert crewmate_stage.read_ledger("m1") == {"member": "mate"}
    record = crewmate_stage.stage_dir() / "written" / "m1.json"
    elsewhere = tmp_path / "elsewhere.json"
    elsewhere.write_bytes(record.read_bytes())
    record.unlink()
    record.symlink_to(elsewhere)

    with pytest.raises(crewmate_stage.StageError) as refused:
        crewmate_stage.read_ledger("m1")
    assert refused.value.code == "staged_copy_unreadable"
