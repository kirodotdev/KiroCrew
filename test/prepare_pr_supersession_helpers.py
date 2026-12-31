"""Shared paths and head shas for the supersession test split.

Both ``test_prepare_pr_supersession.py`` (the reader's own cases) and
``test_prepare_pr_supersession_gate.py`` (the readiness gate and its workflow step)
resolve the two skill scripts under test and the canonical head shas from here.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = (
    ROOT
    / "src"
    / "kiro_crew"
    / "builtin_skills"
    / "kirocrew-dev"
    / "kirocrew-prepare-pr"
    / "scripts"
    / "_review_contract.py"
)
STATUS = CONTRACT.with_name("pr_status.py")

HEAD = "a" * 40
OTHER_HEAD = "b" * 40
