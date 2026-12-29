"""Name patterns match the whole name: a trailing newline is not part of one."""

from __future__ import annotations

from kiro_crew.session_storage_parts.store_layout import _UNIT_ID_RE
from kiro_crew.session_work_dir import DERIVED_NAME_RE


def test_unit_id_pattern_refuses_a_trailing_newline():
    assert _UNIT_ID_RE.match("abc-1")
    assert not _UNIT_ID_RE.match("abc-1\n")


def test_run_dir_name_pattern_refuses_a_trailing_newline():
    name = "subagent_" + "a" * 16
    assert DERIVED_NAME_RE.match(name)
    assert not DERIVED_NAME_RE.match(name + "\n")
