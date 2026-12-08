"""A notebook cell edit (MiMo Code ``notebook_edit``, claude ``NotebookEdit``) gets a card.

The live MiMo Code 0.1.15 capture is replayed through the real ``session/update``
parser and every tool event goes to ``_snapshot_tool_writes``, as the dashboard's
two tool-call handlers send it. The ``notebook_edit`` frame arrives before the
call's permission request, so the notebook on disk still holds its pre-write
text: the snapshot must name that notebook, and the turn-end flush must build its
card. claude's ``NotebookEdit`` sends the same argument names (Claude Code's tool
schema); it is driven with the frames claude streams for its other edits: the
path alone first (how a Read starts too), then the whole input.
"""

from __future__ import annotations

import json
from pathlib import Path

from test_file_change_harness_shapes import _event, _replay

from kiro_crew.dashboard.chat_runner import _snapshot_tool_writes
from kiro_crew.dashboard.chat_turn.file_changes import _prepare_file_changes

_BEFORE = json.dumps(
    {
        "cells": [{"cell_type": "code", "id": "c1", "metadata": {}, "source": ["print('old')"]}],
        "metadata": {},
        "nbformat": 4,
        "nbformat_minor": 5,
    },
    indent=1,
)
_AFTER = _BEFORE.replace("print('old')", "print('nb-ok')")


def _card(snap: dict, notebook: Path) -> list[tuple[Path, str, str]]:
    notebook.write_text(_AFTER)
    meta, _demoted, _dropped = _prepare_file_changes([snap])
    return [(Path(c["path"]), c["before"], c["after"]) for c in meta.get("file_changes") or []]


def test_mimocode_notebook_edit_snapshots_the_notebook(tmp_path: Path) -> None:
    notebook = tmp_path / "nb.ipynb"
    notebook.write_text(_BEFORE)
    snaps = _replay("mimocode/notebook-edit-live.jsonl", "~/mimo-proj", tmp_path, str(tmp_path))
    # The read of the notebook (call-1) is not a write; the notebook_edit (call-2) is.
    assert {call_id for call_id, _ in snaps} == {"call-2"}, "notebook_edit recorded no snapshot"
    first = snaps[0][1]
    assert Path(first["path"]) == notebook
    assert first["content"] == _BEFORE
    assert _card(first, notebook) == [(notebook, _BEFORE, _AFTER)]


def test_claude_notebook_edit_snapshots_the_notebook(tmp_path: Path) -> None:
    notebook = tmp_path / "nb.ipynb"
    notebook.write_text(_BEFORE)
    # The path alone is also how a Read starts, so it records nothing.
    path_only = _event(raw_tool_params={"notebook_path": str(notebook)}, tool_kind="edit")
    assert _snapshot_tool_writes(path_only) == []
    full = {
        "notebook_path": str(notebook),
        "cell_id": "c1",
        "new_source": "print('nb-ok')",
        "cell_type": "code",
        "edit_mode": "replace",
    }
    snaps = _snapshot_tool_writes(_event(raw_tool_params=full, tool_kind="edit"))
    assert len(snaps) == 1, "NotebookEdit recorded no snapshot"
    assert Path(snaps[0]["path"]) == notebook and snaps[0]["content"] == _BEFORE
    assert _card(snaps[0], notebook) == [(notebook, _BEFORE, _AFTER)]
