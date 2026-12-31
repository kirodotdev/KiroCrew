"""A steer's client probes are True only on the client's plain answer.

``_engine_has_no_prompt`` and ``_native_turn_running`` read False whenever the client
gives any other answer, has no probe, or its probe raises.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Callable

import pytest

from kiro_crew.dashboard.chat_delivery_turn_probes import (
    _engine_has_no_prompt,
    _native_turn_running,
)


@pytest.mark.parametrize(
    ("probe", "method", "plain_answer"),
    [
        (_engine_has_no_prompt, "has_active_turn", False),
        (_native_turn_running, "native_turn_running", True),
    ],
    ids=["engine_has_no_prompt", "native_turn_running"],
)
def test_probe_is_true_only_on_the_plain_answer(
    probe: Callable[[Any], bool], method: str, plain_answer: bool
) -> None:
    def broken() -> bool:
        raise RuntimeError("probe failed")

    assert probe(SimpleNamespace(**{method: lambda: plain_answer})) is True
    not_plain = {
        "other answer": SimpleNamespace(**{method: lambda: not plain_answer}),
        "no answer": SimpleNamespace(**{method: lambda: None}),
        "no probe": object(),
        "probe not callable": SimpleNamespace(**{method: None}),
        "probe raises": SimpleNamespace(**{method: broken}),
    }
    for case, client in not_plain.items():
        assert probe(client) is False, case
