"""A share row with a non-string createdAt must not break the Access listing."""

from __future__ import annotations

import json

import pytest
from aws_control_app_helpers import ACCOUNT  # noqa: F401


@pytest.fixture(autouse=True)
def _isolated_store(tmp_path, _floor_monkeypatch):
    from kiro_crew.apps.builtins.aws_control.backend import shares

    _floor_monkeypatch.setattr(shares, "_store_path", lambda: tmp_path / "shares.json")


def test_mixed_created_at_types_still_list(tmp_path):
    from kiro_crew.apps.builtins.aws_control.backend import shares

    far = "2999-01-01T00:00:00+00:00"
    rows = [
        {"id": "a", "account": ACCOUNT, "expiresAt": far, "createdAt": None},
        {"id": "b", "account": ACCOUNT, "expiresAt": far, "createdAt": "2026-01-01T00:00:00+00:00"},
        {"id": "c", "account": ACCOUNT, "expiresAt": far, "createdAt": 5},
    ]
    (tmp_path / "shares.json").write_text(json.dumps(rows), encoding="utf-8")
    # newest first; rows without a string createdAt sort last
    ids = [s["id"] for s in shares.list_shares(ACCOUNT)]
    assert ids[0] == "b"
    assert sorted(ids[1:]) == ["a", "c"]
