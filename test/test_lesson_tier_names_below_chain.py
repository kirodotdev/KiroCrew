"""The lesson tier names load without the lesson validation chain.

A tool server that a gateway answers imports the shared wire module, and so the input
bounds, before it relays its tool list. The bounds read the tier names to build one
frozenset; the chain behind ``kiro_crew.lesson_validation`` (injection receipts, memory
routing and the memory config sections) is not needed by that reply.
"""

from __future__ import annotations

import importlib
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest
from test_mcp_slim_entry import _child_env

from kiro_crew import lesson_validation
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS
from kiro_crew.validation_parts import input_bounds

#: What a relayed reply never needs, and what loads only through ``lesson_validation``.
LESSON_CHAIN = (
    "kiro_crew.lesson_validation",
    "kiro_crew.injection_receipts",
    "kiro_crew.memory_kind_routing",
    "kiro_crew.config.memory_sections",
)

_MARK = "MODULES-AFTER-RELAY "


def _leaf() -> ModuleType:
    """The leaf module, read when a test runs so a tree without it fails at an assertion."""
    return importlib.import_module("kiro_crew.lesson_tiers")


#: The entry's own step that asks a gateway for the list. With no gateway named in the
#: environment it imports the shared wire module and the relay, finds nothing to ask, and
#: returns, so what it loaded is what a relayed reply loads before it fetches.
_PROBE = f"""
import json, sys
from kiro_crew import mcp_entry

assert mcp_entry._relay_before_boot("mcp-work") is None
sys.stderr.write({_MARK!r} + json.dumps(sorted(sys.modules)) + "\\n")
"""


def test_a_relayed_reply_loads_none_of_the_lesson_validation_chain(tmp_path: Path) -> None:
    (tmp_path / "home").mkdir()
    done = subprocess.run(
        [sys.executable, "-c", _PROBE],
        env=_child_env(tmp_path, KIROCREW_PROJECT_DIR=str(tmp_path)),
        cwd=str(tmp_path),
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
        **UTF8_TEXT,
    )
    marked = [line for line in done.stderr.splitlines() if line.startswith(_MARK)]
    assert done.returncode == 0 and marked, done.stderr[-4000:]
    loaded = set(json.loads(marked[-1][len(_MARK) :]))
    assert {"kiro_crew.mcp_shared_wire", "kiro_crew.validation_parts.input_bounds"} <= loaded
    assert sorted(set(LESSON_CHAIN) & loaded) == []


@pytest.mark.parametrize(
    "name",
    [
        "LESSON_APPLIES_ALWAYS",
        "LESSON_APPLIES_ON_TOPIC",
        "LESSON_APPLIES_UNSTATED",
        "LESSON_APPLIES_VALUES",
    ],
)
def test_lesson_validation_serves_the_object_the_leaf_defines(name: str) -> None:
    assert getattr(lesson_validation, name) is getattr(_leaf(), name)


def test_the_input_bounds_read_the_tier_values_the_leaf_defines() -> None:
    leaf = _leaf()
    assert input_bounds.ALLOWED_LESSON_APPLIES == frozenset(leaf.LESSON_APPLIES_VALUES)
    assert leaf.LESSON_APPLIES_VALUES == ("always", "on_topic")
    assert leaf.LESSON_APPLIES_UNSTATED == "unstated"
