"""A batch ``work_dispatch`` refuses a report file in a scratch folder, as one item does.

Pins rfc-work-dispatch.md, ``acceptance_path_in_scratch``: no worker can write in its
conductor's scratch folder, so an item with such a ``file`` bar never passes. The batch
refuses that item alone and names a place that works.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_batch_dispatch_guidance import CONDUCTOR, _gateway, _post  # noqa: F401

from kiro_crew import agent_scratch
from kiro_crew import work_ledger as wl
from kiro_crew.config.loader_locations import workspace_root

#: The batch route exists only with the runtime fabric on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


def test_only_the_item_whose_report_is_in_a_scratch_folder_is_refused() -> None:
    assert _post("/api/work-ledger/record", {"action": "goal", "goal": "g"})[0] == 200
    folders = [str(agent_scratch.scratch_root() / "ab12cd34"), str(workspace_root(create=False))]
    body: dict[str, Any] = {
        "title": "w {{n}}",
        "acceptance": {"kind": "file", "path": "{{folder}}/report-{{n}}.md"},
        "agent": "kirocrew-worker",
        "seed": "write {{folder}}/report-{{n}}.md",
        "items": [{"n": str(n), "folder": folder} for n, folder in enumerate(folders)],
    }

    status, answer = _post("/api/work-ledger/dispatch", body)

    assert (status, answer["created"]) == (200, 1), answer
    (refused,) = answer["not_created"]
    assert (refused["index"], refused["code"]) == (0, "acceptance_path_in_scratch")
    assert f"{folders[0]}/report-0.md" in refused["error"]
    assert f"or under {folders[1]} when" in refused["error"]
    assert [item.title for item in wl.list_work_items(CONDUCTOR)] == ["w 1"]
