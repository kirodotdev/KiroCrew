"""``info_past_default_gate`` writes an INFO line only past the default WARNING gate."""

from __future__ import annotations

import logging
from collections.abc import Iterator

import pytest

from kiro_crew.log_gate import info_past_default_gate


class _ListHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@pytest.fixture
def gated() -> Iterator[tuple[logging.Logger, _ListHandler]]:
    logger = logging.Logger("kiro_crew.test_log_gate")
    handler = _ListHandler()
    logger.addHandler(handler)
    yield logger, handler
    logger.removeHandler(handler)


def test_writes_info_at_warning_level_with_formatted_args(gated) -> None:
    logger, handler = gated
    logger.setLevel(logging.WARNING)
    info_past_default_gate(logger, "relay %s up %d", "a", 3)
    assert [(r.levelno, r.getMessage()) for r in handler.records] == [
        (logging.INFO, "relay a up 3")
    ]


def test_writes_once_when_the_gate_is_already_open(gated) -> None:
    logger, handler = gated
    logger.setLevel(logging.DEBUG)
    info_past_default_gate(logger, "hello")
    assert len(handler.records) == 1


def test_dropped_when_the_operator_raises_the_gate_above_warning(gated) -> None:
    logger, handler = gated
    logger.setLevel(logging.ERROR)
    info_past_default_gate(logger, "hello")
    assert handler.records == []


def test_dropped_when_the_logger_is_disabled_for_info(
    gated, monkeypatch: pytest.MonkeyPatch
) -> None:
    logger, handler = gated
    logger.setLevel(logging.WARNING)
    monkeypatch.setattr(logger.manager, "disable", logging.INFO)
    info_past_default_gate(logger, "hello")
    assert handler.records == []


def test_logger_filters_still_apply(gated) -> None:
    logger, handler = gated
    logger.setLevel(logging.WARNING)
    logger.addFilter(lambda record: False)
    info_past_default_gate(logger, "hello")
    assert handler.records == []
