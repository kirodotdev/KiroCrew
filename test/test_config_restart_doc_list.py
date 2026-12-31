"""The config spec's list of restart-marked settings is the schema's, exactly.

``docs/system-specs/modules/config.md`` ("``restart=True`` is the single source of
restart truth") states which settings a running gateway cannot adopt. A reader
decides from that list whether a setting needs a restart, so a list that drifts
from ``config.schema._RESTART_PATHS`` tells them the wrong thing in both
directions: a dropped mark still reads as a restart, and a new mark reads as live.
"""

from __future__ import annotations

import re
from pathlib import Path

from kiro_crew.config import schema

_SPEC = Path(__file__).resolve().parents[1] / "docs" / "system-specs" / "modules" / "config.md"
_HEADING = "### `restart=True` is the single source of restart truth"
_LIST_START = "Regenerated from that call, every marked path:"
_LIST_END = "When the two disagree, the schema wins."
_PATH = re.compile(r"`([a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+)`")


def _documented_paths() -> set[str]:
    text = _SPEC.read_text(encoding="utf-8")
    section = text.split(_HEADING, 1)[1].split("\n### ", 1)[0]
    assert _LIST_START in section, f"config.md lost the sentence {_LIST_START!r}"
    block = section.split(_LIST_START, 1)[1]
    assert _LIST_END in block, f"config.md lost the sentence {_LIST_END!r}"
    return set(_PATH.findall(block.split(_LIST_END, 1)[0]))


def test_the_config_spec_lists_exactly_the_restart_paths() -> None:
    documented = _documented_paths()
    marked = set(schema._RESTART_PATHS)
    assert documented == marked, (
        "config.md's restart list and the schema disagree. "
        f"Listed but not marked: {sorted(documented - marked)}. "
        f"Marked but not listed: {sorted(marked - documented)}."
    )
