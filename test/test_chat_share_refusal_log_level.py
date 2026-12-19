"""At which level a chat-sharing refusal is logged.

Sharing is on by default, so a chat on a harness that does not share meets the
harness refusal on every start: that line is INFO. It is a WARNING when the operator
turned the preview on by hand, and every other refusal stays a WARNING.
"""

from __future__ import annotations

import logging

import pytest
import test_chat_runtime_sharing_cleanup as cleanup
from chat_runtime_sharing_helpers import _PlacementProvider

from kiro_crew.acp_backends import ACP_BACKEND_CODEX, ACP_BACKEND_KAS, ACP_BACKEND_KIRO

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_LOGGER = "kiro_crew.providers.chat_share"


def _refusal_records(monkeypatch, caplog, previews, backend, **kw) -> list[logging.LogRecord]:
    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        placement, _reads = cleanup.TestResolveChatShare()._resolve(
            monkeypatch, previews, _PlacementProvider(backend=backend), **kw
        )
    assert placement is None
    return [r for r in caplog.records if "chat-runtime-sharing ineligible" in r.getMessage()]


@pytest.mark.parametrize(
    ("backend", "reason"),
    [
        (ACP_BACKEND_CODEX, "harness_switched_off"),
        (ACP_BACKEND_KIRO, "backend_not_chat_shareable"),
    ],
)
def test_a_harness_refusal_is_info_under_the_default(monkeypatch, caplog, backend, reason):
    records = _refusal_records(monkeypatch, caplog, {}, backend)
    assert [(r.levelno, f"reason={reason}" in r.getMessage()) for r in records] == [
        (logging.INFO, True)
    ]
    assert not [r for r in caplog.records if r.name == _LOGGER and r.levelno >= logging.WARNING]


def test_another_refusal_is_a_warning_under_the_default(monkeypatch, caplog):
    records = _refusal_records(
        monkeypatch, caplog, {}, ACP_BACKEND_KAS, kas_ready=True, remote=True
    )
    assert [(r.levelno, "reason=session_environment" in r.getMessage()) for r in records] == [
        (logging.WARNING, True)
    ]
