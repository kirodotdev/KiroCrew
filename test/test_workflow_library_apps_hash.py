"""The owner's apps tick holds only for the source the owner ticked (P600323552).

``apps_may_run`` compared the tick with the record's ``revision`` alone, so a hand
edit of the saved file that kept the revision number ran new source under the old
tick. It now also needs ``content_hash`` to match the source.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew.workflows.library import (
    APPS_ALLOWED_KEY,
    WorkflowDefinitionLibrary,
    apps_may_run,
)

_SOURCE = 'META = {"name": "Nightly"}\n\nasync def workflow(ctx):\n    return 1\n'
_EDITED = 'META = {"name": "Nightly"}\n\nasync def workflow(ctx):\n    return 2\n'


def _ticked(tmp_path: Path) -> tuple[WorkflowDefinitionLibrary, str, Path]:
    library = WorkflowDefinitionLibrary(tmp_path)
    created = library.create(source=_SOURCE, name="Nightly")
    library.set_apps_allowed(created["id"], True)
    (path,) = library.library_dir.glob("*.json")
    return library, created["id"], path


def _rewrite(path: Path, **changes: object) -> None:
    record = json.loads(path.read_text(encoding="utf-8"))
    record.update(changes)
    path.write_text(json.dumps(record), encoding="utf-8")


def test_an_untouched_ticked_workflow_may_run(tmp_path: Path) -> None:
    library, workflow_id, _ = _ticked(tmp_path)
    definition = library.get(workflow_id)
    assert definition is not None and definition[APPS_ALLOWED_KEY] == 1
    assert apps_may_run(definition)


def test_a_hand_edited_source_that_keeps_the_revision_may_not_run(tmp_path: Path) -> None:
    library, workflow_id, path = _ticked(tmp_path)
    _rewrite(path, source=_EDITED)
    definition = library.get(workflow_id)
    assert definition is not None
    assert definition["revision"] == definition[APPS_ALLOWED_KEY] == 1
    assert definition["source"] == _EDITED
    assert not apps_may_run(definition)


def test_a_record_without_a_content_hash_may_not_run(tmp_path: Path) -> None:
    library, workflow_id, path = _ticked(tmp_path)
    record = json.loads(path.read_text(encoding="utf-8"))
    record.pop("content_hash")
    path.write_text(json.dumps(record), encoding="utf-8")
    definition = library.get(workflow_id)
    assert definition is not None and "content_hash" not in definition
    assert not apps_may_run(definition)
    # A non-string hash is no hash.
    _rewrite(path, content_hash=None)
    assert not apps_may_run(library.get(workflow_id))


def test_a_hand_edited_source_cannot_be_ticked_until_saved_as_a_revision(
    tmp_path: Path,
) -> None:
    library, workflow_id, path = _ticked(tmp_path)
    _rewrite(path, source=_EDITED)
    # The tick is refused (the owner route answers 400), not stored as a dead tick.
    with pytest.raises(ValueError, match="new revision"):
        library.set_apps_allowed(workflow_id, True)
    # Stopping apps still works.
    stopped = library.set_apps_allowed(workflow_id, False)
    assert stopped is not None and APPS_ALLOWED_KEY not in stopped
    # Saved as a new revision, it goes through the save path and can be ticked.
    library.update(workflow_id, source=_EDITED, expected_revision=1)
    ticked = library.set_apps_allowed(workflow_id, True)
    assert ticked is not None and ticked[APPS_ALLOWED_KEY] == 2
    assert apps_may_run(library.get(workflow_id))


def test_a_source_that_is_not_utf8_is_denied_not_raised() -> None:
    definition = {
        "format": "python",
        "revision": 1,
        APPS_ALLOWED_KEY: 1,
        "source": "\ud800",
        "content_hash": "0" * 64,
    }
    assert apps_may_run(definition) is False
