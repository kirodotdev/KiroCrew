"""The store's warning for an invalid profile names whether a bind was recovered.

With no bind recovered the deny-all fallback is unbound, so the warning must not
claim its surface falls back to deny-all. A recovered bind keeps that wording.
"""

from __future__ import annotations

import json
import logging

import pytest

from kiro_crew.platform import governance_profiles as gp


@pytest.fixture
def profiles_dir(tmp_path, monkeypatch):
    d = tmp_path / "profiles"
    d.mkdir()
    monkeypatch.setattr(gp, "_PROFILES_DIR", d)
    gp.reset_store()
    yield d
    gp.reset_store()


def _write(d, name, body):
    (d / f"{name}.json").write_text(json.dumps(body), encoding="utf-8")


def _profile_warnings(caplog, name):
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == "kiro_crew.platform.governance_profiles" and name in r.getMessage()
    ]


def test_an_invalid_profile_with_no_recoverable_bind_logs_unbound(profiles_dir, caplog):
    # With no bind recovered the warning must not claim the surface falls back to deny-all.
    (profiles_dir / "t.json").write_text("{not json", encoding="utf-8")
    gp.reset_store()
    with caplog.at_level(logging.WARNING, logger="kiro_crew.platform.governance_profiles"):
        assert "t.json" in gp._STORE.unrecoverable_files()
    msgs = _profile_warnings(caplog, "t.json")
    assert any("no bind was recovered on this load" in m for m in msgs), msgs
    assert not any("deny-all" in m for m in msgs), msgs


def test_an_invalid_profile_with_a_salvaged_bind_still_logs_deny_all(profiles_dir, caplog):
    # Pin: a bind that is recovered keeps the old deny-all wording and cause.
    _write(
        profiles_dir,
        "t",
        {"name": "t", "bind": {"type": "surface", "id": "cron"}, "tools": {"mode": "x"}},
    )
    gp.reset_store()
    with caplog.at_level(logging.WARNING, logger="kiro_crew.platform.governance_profiles"):
        assert "t.json" not in gp._STORE.unrecoverable_files()
    msgs = _profile_warnings(caplog, "t.json")
    assert any("falling back to deny-all" in m for m in msgs), msgs
    assert not any("unbound" in m for m in msgs), msgs
