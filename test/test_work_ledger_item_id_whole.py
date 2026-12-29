"""A work item id is judged whole: a trailing newline is not part of an id.

``_ITEM_ID_RE`` ends in ``$``, which also matches just before a final newline, so
every check of it uses ``fullmatch``, as ``work_ledger.py`` already did.
"""

from __future__ import annotations

import json

import pytest
import work_ledger_helpers
from work_ledger_helpers import CONDUCTOR, WORKER

from kiro_crew import work_ledger as wl

# The shared fixture, bound here by name so pytest registers it for this module.
_isolated_home = work_ledger_helpers._isolated_home

NEWLINE_ID = "it_1a2b3c4d" + chr(10)


def test_an_item_id_with_a_trailing_newline_reaches_no_path():
    with pytest.raises(wl.WorkLedgerError) as caught:
        wl.item_path(CONDUCTOR, NEWLINE_ID)
    assert caught.value.code == wl.CODE_INVALID_VALUE


def test_a_binding_naming_an_item_id_with_a_trailing_newline_reads_as_none():
    path = wl.binding_path(WORKER)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"conductor_slot_key": CONDUCTOR, "item_id": "it_1a2b3c4d"}))
    assert wl.read_binding(WORKER) == (CONDUCTOR, "it_1a2b3c4d")
    path.write_text(json.dumps({"conductor_slot_key": CONDUCTOR, "item_id": NEWLINE_ID}))
    assert wl.read_binding(WORKER) is None
