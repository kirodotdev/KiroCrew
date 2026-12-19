"""``work_dispatch`` states the tool gate's path bound for a batch.

The always-on param-paths tier refuses a call whose ``target_paths`` walk is
truncated. A conductor learns how large one batch call may be only from the
``items`` description, so the figure it states must be the gate's own constant,
and a batch built to that figure must pass the real walk. ``items`` is the runtime
fabric's argument: only the list advertised with the fabric on carries it.
"""

from __future__ import annotations

import re

import pytest

from kiro_crew.mcp_dashboard_tool_list import _list_tools
from kiro_crew.platform import tool_paths
from kiro_crew.platform.tool_paths import target_paths

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")  # the fabric's batch argument


def _stated_bound() -> int:
    dispatch = next(t for t in _list_tools() if t["name"] == "work_dispatch")
    text = dispatch["inputSchema"]["properties"]["items"]["description"]
    found = re.search(r"under (\d+) paths in all", text)
    assert found, text
    return int(found.group(1))


def test_the_stated_bound_is_the_gates_constant():
    assert _stated_bound() == tool_paths._TARGET_PATH_MAX_PATHS


def _one_path_and_the_acceptance_template(paths: int) -> dict:
    """The fleet harness's shape: each item a folder and a result path, the
    acceptance a ``file`` check on ``{{path}}``. ``folder`` is not a path key, so
    each item names one path and the acceptance template one more."""
    return {
        "title": "{{title}}",
        "acceptance": {"kind": "file", "path": "{{path}}"},
        "agent": "kirocrew-worker",
        "seed": "In {{folder}}: follow {{folder}}/TASK.md. Report done with artifact {{path}}.",
        "items": [
            {"title": f"w{k}", "folder": f"/p/w{k}", "path": f"/p/w{k}/result.txt"}
            for k in range(paths - 1)
        ],
    }


def _two_nested_paths_an_item(paths: int) -> dict:
    """Each item carries its acceptance as a values object (a lone placeholder
    keeps its type) plus a ``file_path``; the top-level acceptance names none."""
    assert paths % 2 == 0
    return {
        "title": "{{title}}",
        "acceptance": "{{acc}}",
        "agent": "kirocrew-worker",
        "seed": "Write {{file_path}}.",
        "items": [
            {
                "title": f"w{k}",
                "acc": {"kind": "file", "path": f"/p/w{k}/done.txt"},
                "file_path": f"/p/w{k}/out.txt",
            }
            for k in range(paths // 2)
        ],
    }


@pytest.mark.parametrize(
    "build, step",
    [(_one_path_and_the_acceptance_template, 1), (_two_nested_paths_an_item, 2)],
)
def test_a_batch_at_the_stated_bound_passes_the_walk_and_one_more_does_not(build, step):
    bound = _stated_bound()
    largest = bound - 1 if step == 1 else bound - 2
    at_bound = target_paths(build(largest))
    assert len(at_bound) == largest
    assert not at_bound.truncated
    assert target_paths(build(largest + step)).truncated
