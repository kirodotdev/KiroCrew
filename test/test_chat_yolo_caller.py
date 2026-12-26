"""Whose press a chat's YOLO audit names: a teammate's in a session is their own."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from test_chat_yolo import SESSION, _boot, home  # noqa: F401 -- the fixture is used by name

from kiro_crew import safety_override as so
from kiro_crew.dashboard import chat_yolo


def test_the_arm_audit_names_its_caller(
    home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811 -- the fixture
) -> None:
    _boot()
    chat_yolo.set_available(True)
    calls: list[dict] = []
    audit = MagicMock()
    audit.log_api_access.side_effect = lambda **kw: calls.append(kw)
    monkeypatch.setattr(so, "sel", lambda: audit)
    assert chat_yolo.arm(SESSION, "chat-1-a", caller="dashboard:chat_yolo:ssm:abc")
    assert [c["caller"] for c in calls if c["outcome"] == "enabled"] == [
        "dashboard:chat_yolo:ssm:abc"
    ]
