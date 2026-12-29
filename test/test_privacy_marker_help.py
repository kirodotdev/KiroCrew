"""The privacy marker keys' help matches what the code does with them.

No first-run Privacy chapter exists and no acknowledgement gates the
heartbeat or the Kiro telemetry export (``beacon.should_send``,
``metrics/kiro_export.py``). The three stored markers still load; only
``privacy_ack_version`` is read, to skip the start-up disclosure line
(``metrics/notice.py``). Their help must not promise a gate that is gone.
"""

from __future__ import annotations

import pytest

from kiro_crew.config.sections_dashboard import DashboardConfig

_MARKERS = ("privacy_acked", "privacy_ack_version", "kiro_telemetry_ack_version")


def _help(key: str) -> str:
    return str(DashboardConfig.__dataclass_fields__[key].metadata["help"])


@pytest.mark.parametrize("key", _MARKERS)
def test_marker_help_names_no_gate_that_was_removed(key: str) -> None:
    text = _help(key).lower()
    assert "privacy chapter" not in text
    assert "first heartbeat" not in text
    assert "only once" not in text
    assert "legacy" in text


def test_ack_version_help_names_the_start_up_line_it_still_decides() -> None:
    assert "start-up" in _help("privacy_ack_version")
