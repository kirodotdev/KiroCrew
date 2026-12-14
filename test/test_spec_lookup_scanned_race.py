"""A declared name kept by ``_scanned_name`` (``agent_parts.spec_lookup``) and dropped by another
thread's full-table clear between the membership check and the read is read again."""

from __future__ import annotations

import json
import os

import kiro_crew.agent as agent_mod


class _ClearedMeanwhile(dict):
    """Answers a membership check as held, then another thread clears the table."""

    def __contains__(self, key):
        held = super().__contains__(key)
        self.clear()
        return held


def test_a_name_cleared_between_check_and_read_is_read_again(
    tmp_path, _floor_monkeypatch, runtime_fabric_on
):
    spec = tmp_path / "a.json"
    spec.write_text(json.dumps({"name": "a"}), encoding="utf-8")
    os.utime(spec, (1_000_000_000, 1_000_000_000))
    st = spec.lstat()
    identity = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    table = _ClearedMeanwhile({(str(spec), identity): ("a",)})
    _floor_monkeypatch.setattr(agent_mod, "_SCANNED_NAMES", table)
    assert agent_mod._scanned_name(spec) == ("a",)
